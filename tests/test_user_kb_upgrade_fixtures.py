"""On-disk user KB upgrade fixtures keep working across releases (#2073, item 2).

``tests/fixtures/user-kbs/<release-or-shape>/`` holds real ``kb.yaml`` and
Markdown entry files as written by earlier releases or by hand (including the
three oldest release tags' ``kb.yaml`` files and the ``#1498`` non-mapping
``guidelines:`` shapes). Every subdirectory containing a ``kb.yaml`` is
discovered automatically and exercised through the real CLI (``index sync``,
``index health``, ``orient``, ``kb schema show``, ``search``, ``list-entries``,
``get``) and MCP ``kb_schema`` export. Each ``expected.yaml`` pins the indexed
entries and schema that Pyrite reads from those files.

New user-file shape bugs add a fixture directory under
``tests/fixtures/user-kbs/``, not a new test.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from pyrite.config import KBConfig
from tests._world import build_world

USER_KBS_DIR = Path(__file__).resolve().parent / "fixtures" / "user-kbs"

#: Baseline fixtures required by #2073 item 2: the three oldest release tags'
#: kb.yaml files plus the #1498 non-mapping guidelines shapes.
REQUIRED_FIXTURES = frozenset(
    {
        "v0.6.0",
        "v0.21.0",
        "v0.22.0",
        "1498-guidelines-string",
        "1498-guidelines-non-mapping",
    }
)


def _discover_fixture_dirs(root: Path = USER_KBS_DIR) -> list[Path]:
    """Return every immediate subdirectory of ``root`` that contains a ``kb.yaml``."""
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and (p / "kb.yaml").is_file())


def _assert_no_internal_error(payload: Any, *, context: str, top_level: bool = True) -> None:
    """Fail on a top-level error envelope or any nested ``INTERNAL`` error code."""
    if isinstance(payload, dict):
        if top_level and payload.get("error"):
            raise AssertionError(f"{context} returned an error payload: {payload!r}")
        if payload.get("code") == "INTERNAL" or payload.get("error_code") == "INTERNAL":
            raise AssertionError(f"{context} returned INTERNAL error code: {payload!r}")
        for key, value in payload.items():
            _assert_no_internal_error(value, context=f"{context}.{key}", top_level=False)
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            _assert_no_internal_error(item, context=f"{context}[{idx}]", top_level=False)


def _run_json_cli(world, *args: str) -> Any:
    """Run a real CLI command with ``--format json`` and assert exit 0 + no INTERNAL."""
    res = world.cli(*args)
    assert res.exit_code == 0, f"CLI {list(args)!r} exited {res.exit_code}:\n{res.output}"
    try:
        payload = json.loads(res.output)
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"CLI {list(args)!r} did not emit valid JSON ({exc}):\n{res.output}"
        ) from exc
    _assert_no_internal_error(payload, context=f"CLI {list(args)!r}")
    return payload


def _read_kb_identity(fixture_dir: Path, *, fallback_name: str | None = None) -> tuple[str, str]:
    """Read ``(name, kb_type)`` from ``kb.yaml`` without failing on broken YAML."""
    fallback = (fallback_name or fixture_dir.name, "generic")
    try:
        loaded = yaml.safe_load((fixture_dir / "kb.yaml").read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return fallback
    if not isinstance(loaded, dict):
        return fallback
    raw_name = loaded.get("name")
    raw_type = loaded.get("kb_type")
    kb_name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else fallback[0]
    kb_type = raw_type.strip() if isinstance(raw_type, str) and raw_type.strip() else fallback[1]
    return kb_name, kb_type


def _pick_search_term(recent_entries: list[dict[str, Any]]) -> str:
    """Pick a plain alphanumeric search word from the indexed entries' titles."""
    for entry in recent_entries:
        title = str(entry.get("title") or "")
        for token in re.findall(r"[A-Za-z][A-Za-z0-9]{3,}", title):
            return token
    raise AssertionError(f"Could not extract a search word from recent entries: {recent_entries!r}")


def _validate_orient_payload(orient: Any) -> dict[str, Any]:
    """Assert ``orient`` returned indexed entries and a non-empty exported schema.

    Catches #1498-style regressions where ``to_agent_schema()`` raises and
    ``orient`` catches it and silently returns ``"schema": {}``.
    """
    assert isinstance(orient, dict), f"Unexpected orient payload: {orient!r}"
    assert orient.get("total_entries", 0) >= 1, f"Expected indexed entries in {orient!r}"
    schema = orient.get("schema")
    assert isinstance(schema, dict) and schema, (
        f"orient returned empty schema (possible schema export crash): {orient!r}"
    )
    assert isinstance(schema.get("types"), dict) and schema["types"], (
        f"orient schema has no types: {schema!r}"
    )
    assert isinstance(schema.get("guidelines"), dict) and schema["guidelines"], (
        f"orient schema has no guidelines: {schema!r}"
    )
    return orient


def _check_orient(world, kb_name: str) -> dict[str, Any]:
    """Run ``pyrite orient`` through the real CLI and validate its payload."""
    orient = _run_json_cli(world, "orient", "-k", kb_name, "--format", "json")
    return _validate_orient_payload(orient)


def _read_expectations(fixture_dir: Path) -> dict[str, Any]:
    path = fixture_dir / "expected.yaml"
    assert path.is_file(), f"Fixture {fixture_dir.name!r}: add an expected.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _list_entry_ids(world, kb_name: str) -> list[str]:
    ids = []
    offset = 0
    while True:
        page = _run_json_cli(
            world, "list-entries", "-k", kb_name, "--offset", str(offset), "--format", "json"
        )
        ids.extend(entry["id"] for entry in page["entries"])
        if not page["has_more"]:
            return sorted(ids)
        assert page["entries"], f"list-entries returned an empty page at offset {offset}"
        offset += len(page["entries"])


def _exercise_user_kb(fixture_dir: Path, tmp_path: Path) -> None:
    """Exercise a single on-disk user KB fixture through the real CLI and MCP schema export."""
    kb_copy = tmp_path / "kb"
    shutil.copytree(fixture_dir, kb_copy)
    kb_name, kb_type = _read_kb_identity(kb_copy, fallback_name=fixture_dir.name)

    world = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name=kb_name, path=kb_copy, kb_type=kb_type)],
        rest=False,
    )
    try:
        # 1. Index sync from files on disk through the real CLI.
        _run_json_cli(world, "index", "sync", "-k", kb_name, "--format", "json")

        # 2. Index health: exit 0, no INTERNAL, and no unreadable KB errors.
        health = _run_json_cli(world, "index", "health", "-k", kb_name, "--format", "json")
        assert isinstance(health, dict), f"Unexpected index health payload: {health!r}"
        assert health.get("status") != "error", f"index health reported error: {health!r}"
        for kb_health in health.get("kbs", []):
            assert not kb_health.get("unreadable"), f"KB reported unreadable: {kb_health!r}"

        # 3. Orient: exit 0, no INTERNAL, non-empty exported schema.
        orient = _check_orient(world, kb_name)
        expected = _read_expectations(fixture_dir)
        assert orient["total_entries"] == expected["entry_count"], "indexed entry count changed"
        assert sorted(orient["schema"]["types"]) == sorted(expected["types"])
        assert sorted(orient["schema"]["guidelines"]) == sorted(expected["guideline_keys"])

        # 4. Schema export via CLI (`kb schema show`) and MCP (`kb_schema`).
        cli_schema = _run_json_cli(world, "kb", "schema", "show", kb_name, "--format", "json")
        assert isinstance(cli_schema, dict), f"Unexpected kb schema show payload: {cli_schema!r}"

        mcp_schema = world.mcp("read")._dispatch_tool("kb_schema", {"kb_name": kb_name})
        assert isinstance(mcp_schema, dict), f"Unexpected MCP kb_schema payload: {mcp_schema!r}"
        _assert_no_internal_error(mcp_schema, context="MCP kb_schema")
        assert isinstance(mcp_schema.get("types"), dict) and mcp_schema["types"], (
            f"MCP kb_schema returned no types: {mcp_schema!r}"
        )
        assert isinstance(mcp_schema.get("guidelines"), dict) and mcp_schema["guidelines"], (
            f"MCP kb_schema returned no guidelines: {mcp_schema!r}"
        )

        # 5. Search through the real CLI.
        recent = orient.get("recent") or []
        assert recent, f"orient returned no recent entries: {orient!r}"
        term = _pick_search_term(recent)
        search = _run_json_cli(world, "search", term, "-k", kb_name, "--format", "json")
        hits = search.get("results") if isinstance(search, dict) else search
        assert isinstance(hits, list) and len(hits) >= 1, (
            f"search for {term!r} returned no results: {search!r}"
        )

        # 6. List and read every expected entry through the real CLI.
        assert _list_entry_ids(world, kb_name) == sorted(expected["ids"])
        for entry_id in expected["ids"]:
            fetched = _run_json_cli(world, "get", entry_id, "-k", kb_name, "--format", "json")
            assert fetched.get("id") == entry_id, f"get {entry_id!r} returned: {fetched!r}"
            assert fetched.get("title"), f"get {entry_id!r} returned empty title: {fetched!r}"
    finally:
        world.close()


def test_corpus_includes_oldest_releases_and_1498_shapes():
    """The checked-in corpus covers the three oldest releases and the #1498 shapes."""
    found = {p.name: p for p in _discover_fixture_dirs()}
    missing = REQUIRED_FIXTURES - set(found)
    assert not missing, f"Missing required user-kb fixtures: {sorted(missing)}"
    for name, directory in found.items():
        md_files = [p for p in directory.rglob("*.md") if p.name != "README.md"]
        assert md_files, f"Fixture {name!r} has no .md entries"
        assert (directory / "expected.yaml").is_file(), f"Fixture {name!r}: add an expected.yaml"


@pytest.mark.parametrize(
    "fixture_dir",
    _discover_fixture_dirs(),
    ids=lambda p: p.name,
)
def test_user_kb_fixture_works_across_cli_commands(fixture_dir: Path, tmp_path: Path):
    """Every user-KB fixture passes sync, health, orient, schema export, search, and get."""
    _exercise_user_kb(fixture_dir, tmp_path)


def test_removing_a_fixture_entry_turns_the_check_red(tmp_path: Path):
    fixture = tmp_path / "1498-guidelines-non-mapping"
    shutil.copytree(USER_KBS_DIR / fixture.name, fixture)
    (fixture / "notes" / "atomic-note.md").unlink()

    with pytest.raises(AssertionError, match="indexed entry count changed"):
        _exercise_user_kb(fixture, tmp_path / "run")


def test_adding_a_fixture_that_breaks_orient_turns_the_check_red(tmp_path: Path):
    """Adding a fixture directory whose kb.yaml breaks orient is discovered and fails."""
    corpus = tmp_path / "user-kbs"
    bad_dir = corpus / "broken-orient"
    bad_dir.mkdir(parents=True)
    # A non-mapping root in kb.yaml makes orient refuse with KB_CONFIG_INVALID.
    (bad_dir / "kb.yaml").write_text("- not-a-mapping\n", encoding="utf-8")
    (bad_dir / "note.md").write_text(
        "---\nid: sample-note\ntitle: Sample Note\ntype: note\n---\n\nBody.\n",
        encoding="utf-8",
    )

    discovered = _discover_fixture_dirs(corpus)
    assert discovered == [bad_dir]

    with pytest.raises(AssertionError):
        _exercise_user_kb(bad_dir, tmp_path / "run")

    # Verify orient itself also fails directly on the broken fixture.
    world = build_world(
        tmp_path / "orient-only",
        kbs=[KBConfig(name="broken-orient", path=bad_dir, kb_type="generic")],
        rest=False,
    )
    try:
        with pytest.raises(AssertionError, match="orient"):
            _check_orient(world, "broken-orient")
    finally:
        world.close()


def test_empty_orient_schema_is_rejected():
    """A silent schema-export crash (``schema: {}`` as in #1498) turns the check red."""
    with pytest.raises(AssertionError, match="empty schema"):
        _validate_orient_payload(
            {
                "total_entries": 1,
                "schema": {},
                "recent": [{"id": "sample", "title": "Sample"}],
            }
        )
