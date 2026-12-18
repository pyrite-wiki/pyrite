"""``schema migrate`` refuses a file whose migrated result would not load (#1852).

ADR-0042 decision 8a, point 4: a repair operation's result must load
completely. A migration that turns a loadable file into one its type's loader
refuses is refused for that file: the file keeps its bytes, the refusal is an
``errors`` row naming the KB-relative path and the loader's message, and the
other files still migrate. A dry run reports the same row, so it predicts the
real run.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.migrations import Migration, get_migration_registry
from pyrite.services.schema_service import SchemaService

KB = "sw"


def _entry(entry_type: str, entry_id: str, *, title: str | None = None) -> str:
    title = f"T {entry_id}" if title is None else title
    return f"---\ntype: {entry_type}\nid: {entry_id}\ntitle: {title}\nstatus: open\n---\n\nBody\n"


def _kb_yaml(entry_type: str) -> str:
    return f"name: sw\nkb_type: software\ntypes:\n  {entry_type}:\n    version: 2\n"


def _world(tmp_path: Path, entry_type: str, files: dict[str, str]) -> tuple[PyriteConfig, Path]:
    kb_path = tmp_path / "kb"
    kb_path.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=kb_path, check=True, capture_output=True, timeout=30)
    (kb_path / "kb.yaml").write_text(_kb_yaml(entry_type), encoding="utf-8")
    for rel, text in files.items():
        (kb_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (kb_path / rel).write_text(text, encoding="utf-8")
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name=KB, path=kb_path, kb_type="software")],
        settings=Settings(index_path=tmp_path / "index.db", auto_embed=False),
    )
    return config, kb_path


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(root).parts
    }


@pytest.fixture
def migrations():
    """Register migrations for one type; removed afterwards."""
    registry = get_migration_registry()
    added: list[str] = []

    def register(entry_type: str, *steps) -> None:
        for from_version, to_version, fn in steps:
            registry.add(Migration(entry_type, from_version, to_version, fn, "test"))
        added.append(entry_type)

    yield register
    for entry_type in added:
        registry._migrations.pop(entry_type, None)


def _only_for_x(refuse):
    """A migration step that applies ``refuse`` to the entry whose id is ``bad``."""

    def step(data: dict) -> dict:
        data = dict(data)
        if data.get("id") == "bad":
            refuse(data)
        else:
            data["migrated"] = True
        return data

    return step


def _set_title_list(data: dict) -> None:
    data["title"] = ["not", "a", "string"]


def _set_infinite_rank(data: dict) -> None:
    data["metadata"] = {"rank": float("inf")}


def _stamp_only(data: dict) -> dict:
    return data


CASES = {
    "core-task-title-list": ("task", _set_title_list, "title must be a string, got a list"),
    "plugin-backlog-item-rank": ("backlog_item", _set_infinite_rank, "refused: metadata.rank"),
}


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry-run"])
@pytest.mark.parametrize("case", CASES)
def test_a_migration_whose_result_would_not_load_is_refused_for_that_file(
    tmp_path, migrations, case, dry_run
):
    entry_type, refuse, loader_text = CASES[case]
    migrations(entry_type, (0, 2, _only_for_x(refuse)))
    config, kb_path = _world(
        tmp_path,
        entry_type,
        {"items/bad.md": _entry(entry_type, "bad"), "items/good.md": _entry(entry_type, "good")},
    )
    before = _snapshot(kb_path)

    out = SchemaService(config).migrate_entries(KB, dry_run=dry_run)

    after = _snapshot(kb_path)
    assert after["items/bad.md"] == before["items/bad.md"]
    assert [e["path"] for e in out["errors"]] == ["items/bad.md"], out
    assert loader_text in out["errors"][0]["error"], out
    assert out["migrated"] == 1 and out["checked"] == 1, out
    if dry_run:
        assert after == before
    else:
        assert b"_schema_version: 2" in after["items/good.md"]
        assert b"migrated: true" in after["items/good.md"]


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry-run"])
def test_a_migration_that_only_stamps_the_version_still_succeeds(tmp_path, migrations, dry_run):
    migrations("task", (0, 2, _stamp_only))
    config, kb_path = _world(tmp_path, "task", {"items/a.md": _entry("task", "a")})

    out = SchemaService(config).migrate_entries(KB, dry_run=dry_run)

    assert out["errors"] == [] and out["migrated"] == 1 and out["checked"] == 1, out
    assert (b"_schema_version: 2" in (kb_path / "items/a.md").read_bytes()) is (not dry_run)


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry-run"])
def test_a_chain_whose_second_step_refuses_leaves_the_file_as_it_was(tmp_path, migrations, dry_run):
    def first(data: dict) -> dict:
        return {**data, "step_one": True}

    migrations("task", (0, 1, first), (1, 2, _only_for_x(_set_title_list)))
    config, kb_path = _world(tmp_path, "task", {"items/bad.md": _entry("task", "bad")})
    before = _snapshot(kb_path)

    out = SchemaService(config).migrate_entries(KB, dry_run=dry_run)

    assert _snapshot(kb_path) == before
    assert [e["path"] for e in out["errors"]] == ["items/bad.md"], out
    assert "title must be a string, got a list" in out["errors"][0]["error"], out
    assert out["migrated"] == 0, out


def test_a_file_that_did_not_load_before_the_migration_is_refused_not_stamped(tmp_path, migrations):
    migrations("task", (0, 2, _stamp_only))
    broken = _entry("task", "broken", title="[not, a, string]")
    config, kb_path = _world(tmp_path, "task", {"items/broken.md": broken})

    out = SchemaService(config).migrate_entries(KB)

    assert (kb_path / "items/broken.md").read_bytes() == broken.encode("utf-8")
    assert out["migrated"] == 0, out
    assert [e["path"] for e in out["errors"]] == ["items/broken.md"], out
    assert "title must be a string, got a list" in out["errors"][0]["error"], out


def test_migrate_entries_refuses_downgrade_and_invalid_schema_version(tmp_path, migrations):
    """#2530: entries newer than the target schema version or with a boolean /
    non-integer `_schema_version` are reported in `errors` and never overwritten."""
    migrations("task", (0, 2, _stamp_only))
    newer = (
        "---\nid: newer\ntype: task\ntitle: newer\nstatus: open\n_schema_version: 3\n---\n\nbody\n"
    )
    bool_sv = (
        "---\n"
        "id: bool-sv\n"
        "type: task\n"
        "title: bool-sv\n"
        "status: open\n"
        "_schema_version: true\n"
        "---\n\nbody\n"
    )
    config, kb_path = _world(
        tmp_path,
        "task",
        {"items/newer.md": newer, "items/bool-sv.md": bool_sv},
    )
    before = _snapshot(kb_path)

    out = SchemaService(config).migrate_entries(KB)

    assert _snapshot(kb_path) == before
    assert out["migrated"] == 0, out
    assert sorted(e["path"] for e in out["errors"]) == ["items/bool-sv.md", "items/newer.md"], out


@pytest.mark.parametrize("raw", ['"2"', "2.0", "1.5", '"abc"', "[1]"], ids=str)
def test_migrate_entries_reports_non_integer_schema_version_untouched(tmp_path, migrations, raw):
    """#2530: a quoted, float or list `_schema_version` is a per-file error, never coerced."""
    migrations("task", (0, 2, _stamp_only))
    text = (
        f"---\nid: odd\ntype: task\ntitle: odd\nstatus: open\n_schema_version: {raw}\n---\n\nbody\n"
    )
    config, kb_path = _world(tmp_path, "task", {"items/odd.md": text})
    before = _snapshot(kb_path)

    out = SchemaService(config).migrate_entries(KB)

    assert _snapshot(kb_path) == before
    assert out["migrated"] == 0, out
    assert [e["path"] for e in out["errors"]] == ["items/odd.md"], out
