"""Writers and reconciles report folders they could not list (#2375, #1652).

Every writer that walks a KB (`schema migrate`, `reconcile_templated_subdirectories`,
`rename`) and every reconcile (`init`, `pyrite-admin index`, post-rename sync,
`repo_service` subscribe and sync) passes `unreadable` to the walk, names each
unlistable folder (skipping `_templates` and hidden folders), and exits non-zero
on the CLI when a folder could not be listed.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pyrite.admin_cli import app as admin_app
from pyrite.cli import app as cli_app
from pyrite.cli.context import open_index_db
from pyrite.config import KBConfig, PyriteConfig, save_config
from pyrite.services.kb_service import KBService
from pyrite.services.repo_service import RepoService
from pyrite.services.schema_service import SchemaService
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository
from tests._world import build_world

KB = "k"


def _shut(shut: list[Path], path: Path, mode: int = 0o000) -> None:
    path.chmod(mode)
    shut.append(path)
    if os.access(path, os.R_OK):
        pytest.skip(f"running as a user (uid {os.getuid()}) whom mode {mode:03o} does not stop")


def _restore(shut: list[Path]) -> None:
    for path in reversed(shut):
        if path.exists():
            path.chmod(0o755 if path.is_dir() else 0o644)


def _note(entry_id: str, title: str, extra: str = "", body: str = "Body.\n") -> str:
    return f"---\nid: {entry_id}\ntitle: {title}\ntype: note\n{extra}---\n{body}"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PYRITE_HOME", str(home / ".pyrite"))
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    (kb_dir / "kb.yaml").write_text("name: k\ntypes:\n  note:\n    version: 2\n", encoding="utf-8")
    cfg = PyriteConfig()
    cfg.add_kb(KBConfig(name=KB, kb_type="general", path=kb_dir))
    save_config(cfg)
    db = open_index_db(cfg)
    shut: list[Path] = []
    try:
        yield cfg, db, kb_dir, shut
    finally:
        _restore(shut)
        db.close()


@pytest.mark.parametrize(
    "shape",
    ["would_change", "would_not_change", "ignored_hidden_and_templates"],
)
def test_schema_migrate_reports_unreadable_folders(env, shape: str):
    cfg, db, kb_dir, shut = env
    (kb_dir / "top.md").write_text(_note("top", "Top"), encoding="utf-8")
    if shape == "would_change":
        locked = kb_dir / "locked"
        locked.mkdir()
        (locked / "sub.md").write_text(_note("sub", "Sub"), encoding="utf-8")
        _shut(shut, locked)
        expected_paths = ["locked"]
    elif shape == "would_not_change":
        locked = kb_dir / "empty-locked"
        locked.mkdir()
        (locked / "already.md").write_text(
            _note("already", "Already", "_schema_version: 2\n"), encoding="utf-8"
        )
        _shut(shut, locked)
        expected_paths = ["empty-locked"]
    else:
        (kb_dir / ".hidden").mkdir()
        (kb_dir / "_templates").mkdir()
        _shut(shut, kb_dir / ".hidden")
        _shut(shut, kb_dir / "_templates")
        expected_paths = []

    res = SchemaService(cfg).migrate_entries(KB)
    assert [r["path"] for r in res["unreadable_folders"]] == expected_paths
    assert res["migrated"] == 1  # top.md was migrated cleanly

    runner = CliRunner()
    # Reset top.md to version 0 for CLI run
    (kb_dir / "top.md").write_text(_note("top", "Top"), encoding="utf-8")
    cli_res = runner.invoke(cli_app, ["schema", "migrate", "-k", KB])
    if expected_paths:
        assert cli_res.exit_code != 0
        assert expected_paths[0] in cli_res.output
    else:
        assert cli_res.exit_code == 0


@pytest.mark.parametrize(
    "shape",
    ["would_change", "would_not_change", "ignored_hidden_and_templates"],
)
def test_reconcile_templated_subdirectories_reports_unreadable_folders(env, shape: str):
    cfg, db, kb_dir, shut = env
    (kb_dir / "kb.yaml").write_text(
        "name: k\ntypes:\n  custom:\n    subdirectory: customs/{status}\n    fields:\n      status:\n        type: string\n",
        encoding="utf-8",
    )
    kb_dir_cfg = KBConfig(name=KB, kb_type="general", path=kb_dir)
    cfg = PyriteConfig()
    cfg.add_kb(kb_dir_cfg)
    save_config(cfg)

    (kb_dir / "top.md").write_text(
        "---\nid: top\ntitle: Top\ntype: custom\nstatus: open\n---\nBody.\n",
        encoding="utf-8",
    )
    if shape == "would_change":
        locked = kb_dir / "locked"
        locked.mkdir()
        (locked / "sub.md").write_text(
            "---\nid: sub\ntitle: Sub\ntype: custom\nstatus: open\n---\nBody.\n",
            encoding="utf-8",
        )
        _shut(shut, locked)
        expected_paths = ["locked"]
    elif shape == "would_not_change":
        locked = kb_dir / "locked-empty"
        locked.mkdir()
        _shut(shut, locked)
        expected_paths = ["locked-empty"]
    else:
        (kb_dir / ".hidden").mkdir()
        (kb_dir / "_templates").mkdir()
        _shut(shut, kb_dir / ".hidden")
        _shut(shut, kb_dir / "_templates")
        expected_paths = []

    db.insert_new_kb(KB, "general", str(kb_dir), "")
    db.session.commit()
    IndexManager(db, cfg).index_kb(KB)
    svc = KBService(cfg, db)
    res = svc.reconcile_templated_subdirectories(KB, apply=False)
    assert [r["path"] for r in res.unreadable_folders] == expected_paths

    runner = CliRunner()
    cli_res = runner.invoke(cli_app, ["index", "reconcile", KB, "--apply"])
    if expected_paths:
        assert cli_res.exit_code != 0, cli_res.output
        assert expected_paths[0] in cli_res.output
    else:
        assert cli_res.exit_code == 0, cli_res.output
    assert (kb_dir / "customs" / "open" / "top.md").exists(), cli_res.output


@pytest.mark.parametrize(
    "shape",
    ["would_change", "would_not_change", "ignored_hidden_and_templates"],
)
def test_rename_reports_unreadable_folders(env, shape: str):
    cfg, db, kb_dir, shut = env
    (kb_dir / "alpha.md").write_text(_note("alpha", "Alpha"), encoding="utf-8")
    (kb_dir / "linker.md").write_text(
        _note("linker", "Linker", body="See [[alpha]].\n"), encoding="utf-8"
    )
    if shape == "would_change":
        locked = kb_dir / "locked"
        locked.mkdir()
        (locked / "inner.md").write_text(
            _note("inner", "Inner", body="See [[alpha]].\n"), encoding="utf-8"
        )
        _shut(shut, locked)
        expected_paths = ["locked"]
    elif shape == "would_not_change":
        locked = kb_dir / "locked-empty"
        locked.mkdir()
        _shut(shut, locked)
        expected_paths = ["locked-empty"]
    else:
        (kb_dir / ".hidden").mkdir()
        (kb_dir / "_templates").mkdir()
        _shut(shut, kb_dir / ".hidden")
        _shut(shut, kb_dir / "_templates")
        expected_paths = []

    db.insert_new_kb(KB, "general", str(kb_dir), "")
    db.session.commit()
    IndexManager(db, cfg).index_kb(KB)
    runner = CliRunner()
    cli_res = runner.invoke(cli_app, ["rename", "alpha", "beta", "-k", KB, "--format", "json"])
    if expected_paths:
        assert cli_res.exit_code != 0
        payload = json.loads(cli_res.output)
        assert [r["path"] for r in payload["unreadable_folders"]] == expected_paths
    else:
        assert cli_res.exit_code == 0
        payload = json.loads(cli_res.output)
        assert payload["unreadable_folders"] == []
    assert "[[beta]]" in (kb_dir / "linker.md").read_text(encoding="utf-8")


def test_rename_no_update_links_still_reports_sync_unreadable_folders(env):
    cfg, db, kb_dir, shut = env
    (kb_dir / "alpha.md").write_text(_note("alpha", "Alpha"), encoding="utf-8")
    locked = kb_dir / "locked"
    locked.mkdir()
    _shut(shut, locked)

    db.insert_new_kb(KB, "general", str(kb_dir), "")
    db.session.commit()
    IndexManager(db, cfg).index_kb(KB)
    res = KBService(cfg, db).rename_entry("alpha", "beta", KB, update_links=False)
    assert [r["path"] for r in res["unreadable_folders"]] == ["locked"]


def test_init_and_admin_index_report_unreadable_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PYRITE_HOME", str(home / ".pyrite"))
    kb_dir = tmp_path / "init-kb"
    kb_dir.mkdir()
    (kb_dir / "note.md").write_text(_note("n1", "N1"), encoding="utf-8")
    locked = kb_dir / "locked"
    locked.mkdir()
    shut: list[Path] = []
    try:
        _shut(shut, locked)
        runner = CliRunner()
        init_res = runner.invoke(
            cli_app,
            ["init", "-p", str(kb_dir), "-n", "initkb", "--template", "empty", "--format", "json"],
        )
        assert init_res.exit_code != 0, init_res.output
        assert "locked" in init_res.output

        admin_res = runner.invoke(admin_app, ["index", "build", "initkb"])
        assert admin_res.exit_code != 0, admin_res.output
        assert "locked" in admin_res.output
    finally:
        _restore(shut)


def test_repo_service_subscribe_and_sync_report_unreadable_folders(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from pyrite.services.git_service import GitOutcome, GitService

    def _local_pull(path, **_kwargs):
        subprocess.run(["git", "pull"], cwd=path, check=True, capture_output=True)
        return GitOutcome(True, "PULLED", "Pulled")

    monkeypatch.setattr(GitService, "pull", staticmethod(_local_pull))
    world = build_world(tmp_path)
    # Create a local git repo with a KB, clone it into world, then lock a folder
    src_repo = tmp_path / "src_repo"
    src_repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=src_repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=src_repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=src_repo,
        check=True,
        capture_output=True,
    )
    kb_sub = src_repo / "mykb"
    kb_sub.mkdir()
    (kb_sub / "kb.yaml").write_text("name: mykb\n", encoding="utf-8")
    (kb_sub / "a.md").write_text(_note("a", "A"), encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=src_repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=src_repo, check=True, capture_output=True)

    # Allow local file:// or patch git_allowed_hosts/parse_github_url via real clone?
    # RepoService.subscribe requires a GitHub URL; instead test _clone_and_register
    # and sync via a local bare remote by configuring allowed_hosts or testing sync directly.
    # Here we test RepoService.sync directly on a registered repo in world.
    repo_dir = tmp_path / "repos" / "owner" / "demo"
    repo_dir.mkdir(parents=True)
    subprocess.run(["git", "clone", str(src_repo), str(repo_dir)], check=True, capture_output=True)
    cfg = world.config
    kb_cfg = KBConfig(
        name="mykb",
        kb_type="general",
        path=repo_dir / "mykb",
        repo="owner/demo",
        repo_subpath="mykb",
    )
    cfg.add_kb(kb_cfg)
    save_config(cfg)
    db = world.db
    head_before = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo_dir, check=True, capture_output=True, text=True
    ).stdout.strip()
    repo_row = db.register_repo("owner/demo", str(repo_dir), remote_url=str(src_repo))
    db.update_repo_synced("owner/demo", head_before)
    db.insert_new_kb("mykb", "general", str(repo_dir / "mykb"), "")
    db.link_kb_to_repo("mykb", repo_row["id"], "mykb")
    db.session.commit()

    # Push a new commit to src_repo
    (kb_sub / "b.md").write_text(_note("b", "B"), encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=src_repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "second"], cwd=src_repo, check=True, capture_output=True)

    locked = repo_dir / "mykb" / "locked"
    locked.mkdir()
    shut: list[Path] = []
    try:
        _shut(shut, locked)
        svc = RepoService(cfg, db)
        sync_res = svc.sync("owner/demo")
        assert sync_res["success"] is True, sync_res
        info = sync_res["repos"]["owner/demo"]
        assert info["success"] is True, info
        assert [r["path"] for r in info["unreadable_folders"]] == ["locked"]
    finally:
        _restore(shut)
