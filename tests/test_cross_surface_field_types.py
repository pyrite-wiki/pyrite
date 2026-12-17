"""Cross-surface declared field type matrix (#2073, item 3).

One table of declared field type (``text``, ``number`` int/float, ``boolean``
true/false, ``date``, ``list``, ``enum``) x write surface (CLI ``-f``, MCP
``kb_create``, REST ``POST /api/entries``, and on-disk Markdown file + index)
x read surface (CLI ``get --format json``, MCP ``kb_get``, REST
``GET /api/entries/{id}``, and index-backed REST ``GET /api/entries``), with
expected JSON values written by hand.

Every cell asserts exact JSON type identity (``type(actual) is type(expected)``)
as well as value equality, so ``"8"`` for ``8``, ``1`` for ``True``, ``0`` for
``False``, ``1.1`` for ``"1.10"``, or a leaked ``datetime.date`` fails
immediately.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import pytest

from pyrite.config import KBConfig
from tests._world import World, build_world

KB = "type-matrix"

KB_YAML = """\
name: type-matrix
types:
  note:
    description: Entry carrying one field of every declared type
    fields:
      version:
        type: text
      score:
        type: number
      ratio:
        type: number
      published:
        type: checkbox
      due_date:
        type: date
      reviewers:
        type: list
      severity:
        type: select
        options: [low, medium, high]
"""


@dataclass(frozen=True)
class FieldCase:
    """One declared field type row in the cross-surface matrix."""

    kind: str
    field: str
    cli_value: str
    json_value: Any
    file_yaml_line: str
    expected: Any


# Expected JSON values are written by hand from the declared field type contract.
FIELD_CASES: tuple[FieldCase, ...] = (
    FieldCase(
        kind="text",
        field="version",
        cli_value="1.10",
        json_value="1.10",
        file_yaml_line='version: "1.10"',
        expected="1.10",
    ),
    FieldCase(
        kind="number_int",
        field="score",
        cli_value="8",
        json_value=8,
        file_yaml_line="score: 8",
        expected=8,
    ),
    FieldCase(
        kind="number_float",
        field="ratio",
        cli_value="3.5",
        json_value=3.5,
        file_yaml_line="ratio: 3.5",
        expected=3.5,
    ),
    FieldCase(
        kind="boolean_true",
        field="published",
        cli_value="true",
        json_value=True,
        file_yaml_line="published: true",
        expected=True,
    ),
    FieldCase(
        kind="boolean_false",
        field="published",
        cli_value="false",
        json_value=False,
        file_yaml_line="published: false",
        expected=False,
    ),
    FieldCase(
        kind="date",
        field="due_date",
        cli_value="2026-11-17",
        json_value="2026-11-17",
        # Unquoted YAML date: PyYAML loads datetime.date; readers must emit JSON str.
        file_yaml_line="due_date: 2026-11-17",
        expected="2026-11-17",
    ),
    FieldCase(
        kind="list",
        field="reviewers",
        cli_value='["ada", "grace"]',
        json_value=["ada", "grace"],
        file_yaml_line='reviewers:\n  - "ada"\n  - "grace"',
        expected=["ada", "grace"],
    ),
    FieldCase(
        kind="enum",
        field="severity",
        cli_value="high",
        json_value="high",
        file_yaml_line="severity: high",
        expected="high",
    ),
)

WRITE_SURFACES: tuple[str, ...] = ("cli", "mcp", "rest", "file")
READ_SURFACES: tuple[str, ...] = ("cli", "mcp", "rest", "rest_list")


def _assert_json_value(actual: Any, expected: Any, *, context: str) -> None:
    """Assert exact JSON value and exact type (``bool`` != ``int``, ``int`` != ``str``)."""
    assert type(actual) is type(expected), (
        f"{context}: expected {type(expected).__name__} {expected!r}, "
        f"got {type(actual).__name__} {actual!r}"
    )
    if isinstance(expected, list):
        assert len(actual) == len(expected), (
            f"{context}: expected length {len(expected)} ({expected!r}), "
            f"got {len(actual)} ({actual!r})"
        )
        for idx, (a_item, e_item) in enumerate(zip(actual, expected, strict=True)):
            _assert_json_value(a_item, e_item, context=f"{context}[{idx}]")
    else:
        assert actual == expected, f"{context}: expected {expected!r}, got {actual!r}"


def _write_entry(world: World, case: FieldCase, write_surface: str) -> str:
    """Write an entry carrying ``case`` through ``write_surface`` and return its id."""
    title = f"matrix-{case.kind}-{write_surface}".replace("_", "-")
    if write_surface == "cli":
        res = world.cli(
            "create",
            "-k",
            KB,
            "-t",
            "note",
            "--title",
            title,
            "-f",
            f"{case.field}={case.cli_value}",
            "--format",
            "json",
        )
        assert res.exit_code == 0, f"CLI create failed for {title}: {res.output}"
        return json.loads(res.output)["entry_id"]

    if write_surface == "mcp":
        res = world.mcp("admin")._dispatch_tool(
            "kb_create",
            {
                "kb_name": KB,
                "entry_type": "note",
                "title": title,
                case.field: case.json_value,
            },
        )
        assert "error" not in res, f"MCP kb_create failed for {title}: {res!r}"
        return res["entry_id"]

    if write_surface == "rest":
        resp = world.client.post(
            "/api/entries",
            headers={"host": "localhost"},
            json={
                "kb": KB,
                "entry_type": "note",
                "title": title,
                "metadata": {case.field: case.json_value},
            },
        )
        assert resp.status_code == 200, f"REST POST failed for {title}: {resp.text}"
        return resp.json()["id"]

    if write_surface == "file":
        entry_id = title
        content = (
            f"---\n"
            f"id: {entry_id}\n"
            f"title: {title}\n"
            f"type: note\n"
            f"{case.file_yaml_line}\n"
            f"---\n\n"
            f"Written directly on disk for {case.kind}.\n"
        )
        entry_path = world.kb_path(KB) / "notes" / f"{entry_id}.md"
        entry_path.parent.mkdir(parents=True, exist_ok=True)
        entry_path.write_text(content, encoding="utf-8")
        return entry_id

    raise ValueError(f"Unknown write surface: {write_surface!r}")


def _extract_field(payload: dict[str, Any], field_name: str) -> Any:
    """Read ``field_name`` from an entry response (top-level or ``metadata``)."""
    if field_name in payload and payload[field_name] is not None:
        return payload[field_name]
    metadata = payload.get("metadata") or {}
    assert field_name in metadata, (
        f"Field {field_name!r} absent from entry payload keys={sorted(payload)} "
        f"and metadata keys={sorted(metadata)}"
    )
    return metadata[field_name]


def _read_entry_field(world: World, entry_id: str, field_name: str, read_surface: str) -> Any:
    """Read ``field_name`` of ``entry_id`` through ``read_surface`` as JSON-serializable data."""
    if read_surface == "cli":
        res = world.cli("get", entry_id, "-k", KB, "--format", "json")
        assert res.exit_code == 0, f"CLI get {entry_id!r} failed: {res.output}"
        payload = json.loads(res.output)
        return _extract_field(payload, field_name)

    if read_surface == "mcp":
        res = world.mcp("read")._dispatch_tool("kb_get", {"kb_name": KB, "entry_id": entry_id})
        assert "error" not in res, f"MCP kb_get {entry_id!r} failed: {res!r}"
        # Must be strictly JSON-serializable without fallback encoders (catches raw date objects).
        json.dumps(res)
        entry = res.get("entry") if isinstance(res.get("entry"), dict) else res
        return _extract_field(entry, field_name)

    if read_surface == "rest":
        resp = world.client.get(
            f"/api/entries/{entry_id}",
            params={"kb": KB},
            headers={"host": "localhost"},
        )
        assert resp.status_code == 200, f"REST GET {entry_id!r} failed: {resp.text}"
        return _extract_field(resp.json(), field_name)

    if read_surface == "rest_list":
        resp = world.client.get(
            "/api/entries",
            params={"kb": KB, "limit": 200},
            headers={"host": "localhost"},
        )
        assert resp.status_code == 200, f"REST list failed: {resp.text}"
        entries = resp.json()["entries"]
        row = next((e for e in entries if e["id"] == entry_id), None)
        assert row is not None, f"Entry {entry_id!r} missing from REST list"
        return _extract_field(row, field_name)

    raise ValueError(f"Unknown read surface: {read_surface!r}")


@pytest.fixture(scope="module")
def matrix_env(tmp_path_factory: pytest.TempPathFactory):
    """One real world with one entry per (declared field type, write surface)."""
    root = tmp_path_factory.mktemp("cross-surface-type-matrix")
    kb_path = root / KB
    kb_path.mkdir(parents=True, exist_ok=True)
    (kb_path / "kb.yaml").write_text(KB_YAML, encoding="utf-8")

    world = build_world(root / "world", kbs=[KBConfig(name=KB, path=kb_path)], rest=True)
    try:
        entry_ids: dict[tuple[str, str], str] = {}
        for case in FIELD_CASES:
            for write_surface in WRITE_SURFACES:
                entry_ids[(case.kind, write_surface)] = _write_entry(world, case, write_surface)
        world.index(KB)
        yield world, entry_ids
    finally:
        world.close()


_MATRIX_CELLS = [
    pytest.param(
        case,
        write_surface,
        read_surface,
        id=f"{case.kind}-write:{write_surface}-read:{read_surface}",
    )
    for case in FIELD_CASES
    for write_surface in WRITE_SURFACES
    for read_surface in READ_SURFACES
]


@pytest.mark.parametrize(("case", "write_surface", "read_surface"), _MATRIX_CELLS)
def test_declared_field_keeps_its_json_type_across_surfaces(
    matrix_env: tuple[World, dict[tuple[str, str], str]],
    case: FieldCase,
    write_surface: str,
    read_surface: str,
):
    """A value written through any surface reads back as the exact expected JSON type on any other."""
    world, entry_ids = matrix_env
    entry_id = entry_ids[(case.kind, write_surface)]
    actual = _read_entry_field(world, entry_id, case.field, read_surface)
    _assert_json_value(
        actual,
        case.expected,
        context=f"{case.kind} ({case.field}) write={write_surface} read={read_surface}",
    )


def test_type_drift_checker_rejects_wrong_json_types():
    """A reader returning ``"8"`` for an integer (or ``1``/``0`` for a bool, or ``1.1`` for text) fails."""
    with pytest.raises(AssertionError, match="expected int 8, got str '8'"):
        _assert_json_value("8", 8, context="number reader drift")

    with pytest.raises(AssertionError, match="expected bool True, got int 1"):
        _assert_json_value(1, True, context="boolean true reader drift")

    with pytest.raises(AssertionError, match="expected bool False, got int 0"):
        _assert_json_value(0, False, context="boolean false reader drift")

    with pytest.raises(AssertionError, match="expected str '1.10', got float 1.1"):
        _assert_json_value(1.1, "1.10", context="text reader drift")
