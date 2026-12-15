"""Regression tests: `pyrite schema validate <files>` and `--changed` must
detect the schema for a KB registered only in SQLite (`pyrite kb add`,
not listed in `config.yaml`'s `knowledge_bases`).

Runs against a real SQLite-registered KB via `cli_world` (no `load_config`
patch, no `_db_kb_cache` mutation) so the actual CLI config-loading and
registry-merge path is exercised.
"""

import subprocess
from pathlib import Path

from tests.test_worktree_service import _clean_git_env


def _write_kb_yaml_with_required_field(kb_path: Path) -> None:
    (kb_path / "kb.yaml").write_text(
        "name: db-only-kb\nkb_type: generic\ntypes:\n  note:\n    required: [title, owner]\n",
        encoding="utf-8",
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        env=_clean_git_env(),
        capture_output=True,
        check=True,
        timeout=60,
    )


def test_schema_validate_detects_schema_for_db_only_kb(cli_world, tmp_path):
    kb_path = tmp_path / "db-only-kb"
    kb_path.mkdir()
    _write_kb_yaml_with_required_field(kb_path)

    entry_path = kb_path / "entry.md"
    # Missing the required 'owner' field.
    entry_path.write_text("---\ntype: note\ntitle: Entry\n---\nBody\n", encoding="utf-8")

    world = cli_world(kbs=[])
    world.db.register_kb(
        name="db-only-kb",
        kb_type="generic",
        path=str(kb_path),
        description="Registered via CLI",
        source="user",
    )

    result = world.cli("schema", "validate", str(entry_path))

    assert result.exit_code != 0, (
        f"expected the missing required 'owner' field to fail validation; "
        f"got exit_code=0. Output: {result.output}"
    )
    assert "owner" in result.output, (
        f"expected the required-field error to name 'owner'. Output: {result.output}"
    )


def test_schema_validate_changed_detects_schema_for_db_only_kb(cli_world, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("# repo\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")

    kb_path = repo / "db-only-kb"
    kb_path.mkdir()
    _write_kb_yaml_with_required_field(kb_path)
    (kb_path / "entry.md").write_text(
        "---\ntype: note\ntitle: Entry\n---\nBody\n", encoding="utf-8"
    )

    world = cli_world(kbs=[])
    world.db.register_kb(
        name="db-only-kb",
        kb_type="generic",
        path=str(kb_path),
        description="Registered via CLI",
        source="user",
    )

    monkeypatch.chdir(repo)
    result = world.cli("schema", "validate", "--changed")

    assert result.exit_code != 0, (
        f"expected --changed to validate the DB-registered KB entry and fail on missing 'owner'; "
        f"got exit_code=0. Output: {result.output}"
    )
    assert "owner" in result.output, (
        f"expected the required-field error to name 'owner'. Output: {result.output}"
    )
