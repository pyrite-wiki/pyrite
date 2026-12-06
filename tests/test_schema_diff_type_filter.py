from __future__ import annotations

import os
from pathlib import Path

from pyrite.config import KBConfig, KBType
from tests._world import build_world


_SCHEMA = """\
name: typed
kb_type: generic
types:
  note:
    description: A typed note
    subdirectory: notes
    fields:
      title:
        type: text
  empty:
    description: A type with no fields
    subdirectory: empty
"""


def _world(tmp_path: Path, schema: str = _SCHEMA):
    kb_path = tmp_path / "typed"
    kb_path.mkdir()
    (kb_path / "kb.yaml").write_text(schema, encoding="utf-8")
    prior = os.environ.get("PYRITE_DATA_DIR")
    os.environ["PYRITE_DATA_DIR"] = str(tmp_path)
    try:
        return build_world(
            tmp_path,
            kbs=[KBConfig(name="typed", path=kb_path, kb_type=KBType.GENERIC)],
            settings={"index_path": tmp_path / "index.db"},
            rest=False,
        )
    finally:
        if prior is None:
            os.environ.pop("PYRITE_DATA_DIR", None)
        else:
            os.environ["PYRITE_DATA_DIR"] = prior


def test_schema_diff_declared_type_prints_only_that_type(tmp_path: Path):
    world = _world(tmp_path)
    try:
        result = world.cli("schema", "diff", "--kb", "typed", "--type", "note")
        assert result.exit_code == 0, result.output
        assert "note (v0)" in result.output
        assert "empty (v0)" not in result.output
    finally:
        world.close()


def test_schema_diff_without_type_prints_all_declared_types(tmp_path: Path):
    world = _world(tmp_path)
    try:
        result = world.cli("schema", "diff", "--kb", "typed")
        assert result.exit_code == 0, result.output
        assert "note (v0)" in result.output
        assert "empty (v0)" in result.output
    finally:
        world.close()


def test_schema_diff_unknown_type_refuses_before_printing_schema(tmp_path: Path):
    world = _world(tmp_path)
    try:
        result = world.cli("schema", "diff", "--kb", "typed", "--type", "missing")
        assert result.exit_code == 1
        assert "VALIDATION_FAILED" in result.output
        assert "Type 'missing' not found in KB 'typed'" in result.output
        assert "Declared types: note, empty" in result.output
        assert "Schema for KB" not in result.output
        assert "note (v0)" not in result.output
    finally:
        world.close()


def test_schema_diff_declared_type_without_fields_still_prints_empty_notice(tmp_path: Path):
    world = _world(tmp_path)
    try:
        result = world.cli("schema", "diff", "--kb", "typed", "--type", "empty")
        assert result.exit_code == 0, result.output
        assert "empty (v0)" in result.output
        assert "No typed fields defined" in result.output
        assert "note (v0)" not in result.output
    finally:
        world.close()


def test_schema_diff_unknown_type_names_empty_declaration(tmp_path: Path):
    world = _world(
        tmp_path,
        """\
name: empty
kb_type: generic
types: {}
""",
    )
    try:
        result = world.cli("schema", "diff", "--kb", "typed", "--type", "missing")
        assert result.exit_code == 1
        assert "Type 'missing' not found in KB 'typed'" in result.output
        assert "Declared types: none" in result.output
        assert "Schema for KB" not in result.output
    finally:
        world.close()
