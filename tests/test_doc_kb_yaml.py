"""docs/kb-yaml.md, the kb.yaml reference, checked against the code (#1485).

The page owns what each kb.yaml key does, so the tests keep it complete and
true, following the pattern of ``tests/test_readme_facts.py`` (read the page,
compare with the code) and ``tests/test_doc_pinning_entry_ids.py`` (run what
the page says to run):

1. Key coverage. Every key the parsers read from a kb.yaml mapping has
   exactly one row in the page's table for that mapping, and no table has a
   row for a key nothing reads (there is no ``exclude:``, #1300). The keys are
   collected with ``ast`` from the calls that read kb.yaml data only: ``.get``
   on the mapping being parsed (``data``, ``type_data``, ``ep_data``,
   ``self.validation``, a rule, ``self.policies``), ``key in rule`` tests, and
   the constraint keys ``FieldSchema.from_dict`` loops over. Lookups on
   Pyrite's own dicts (findings, metadata, context) are not kb.yaml keys.
2. Field types. The page's field-type table is ``FieldSchema.VALID_TYPES``.
3. Examples load. Every ```yaml block parses through ``KBSchema.from_dict``.
4. The worked example runs. A KB built from the page's ``kb.yaml`` block,
   the page's ``pyrite create`` command run through the CLI, and the file
   exists under the name the page prints (read from the page, not computed).
"""

from __future__ import annotations

import ast
import re
import shlex
from pathlib import Path

import pytest
import yaml

from pyrite.config import KBConfig
from pyrite.schema.field_schema import FieldSchema
from pyrite.schema.kb_schema import KBSchema

REPO = Path(__file__).resolve().parent.parent
DOC = REPO / "docs" / "kb-yaml.md"
SCHEMA_DIR = REPO / "pyrite" / "schema"

ROW = re.compile(r"^\| `([^`]+)` \|", re.M)
FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.S | re.M)
EXAMPLE = re.compile(r"<!-- worked-example: ([\w.]+) -->\n```\w*\n(.*?)^```", re.S | re.M)


def _doc() -> str:
    return DOC.read_text(encoding="utf-8")


def _section(heading: str) -> str:
    """The text under ``heading`` up to the next heading of any level."""
    text = _doc()
    start = text.index(f"\n{heading}\n") + len(heading) + 2
    end = re.search(r"^#{1,6} ", text[start:], re.M)
    return text[start : start + end.start()] if end else text[start:]


def _rows(heading: str) -> list[str]:
    return ROW.findall(_section(heading))


def _function(module: ast.Module, name: str) -> ast.AST:
    for node in ast.walk(module):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"no function {name} in the parsed module")


def _parse(name: str) -> ast.Module:
    return ast.parse((SCHEMA_DIR / name).read_text(encoding="utf-8"))


def _get_keys(tree: ast.AST, receivers: set[str]) -> set[str]:
    """Literal keys of ``<receiver>.get("key", ...)`` where the receiver's source is in ``receivers``."""
    keys = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and ast.unparse(node.func.value) in receivers
        ):
            keys.add(node.args[0].value)
    return keys


def _in_keys(tree: ast.AST, receivers: set[str]) -> set[str]:
    """Literal keys of ``"key" in <receiver>`` tests."""
    keys = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Compare)
            and isinstance(node.left, ast.Constant)
            and isinstance(node.left.value, str)
            and len(node.ops) == 1
            and isinstance(node.ops[0], ast.In)
            and ast.unparse(node.comparators[0]) in receivers
        ):
            keys.add(node.left.value)
    return keys


def _read_keys() -> dict[str, set[str]]:
    """The keys the code reads, by the page heading whose table documents them."""
    kb_schema = _parse("kb_schema.py")
    field_schema = _parse("field_schema.py")
    enum_check = _parse("enum_check.py")

    kb_from_dict = _function(kb_schema, "from_dict")
    field_from_dict = _function(field_schema, "from_dict")
    constraints: set[str] = set()
    for node in ast.walk(field_from_dict):
        if isinstance(node, ast.For) and ast.unparse(node.target) == "key":
            constraints |= {e.value for e in node.iter.elts}  # type: ignore[attr-defined]
    assert constraints, "FieldSchema.from_dict no longer loops over its constraint keys"

    validation = {"self.validation", "kb_schema.validation or {}"}
    rule = {"rule", "rule_def"}
    return {
        "## Top-level keys": _get_keys(kb_from_dict, {"data"}),
        "### Policies": _get_keys(kb_schema, {"self.policies"}),
        "## Type keys": _get_keys(kb_from_dict, {"type_data"}),
        "### Endpoint keys": _get_keys(kb_from_dict, {"ep_data"}),
        "## Field keys": (
            _get_keys(field_from_dict, {"data"})
            | _get_keys(_function(field_schema, "_options_or_values"), {"data"})
            | constraints
        ),
        "## Validation": _get_keys(kb_schema, validation) | _get_keys(enum_check, validation),
        "### Rule keys": (
            _get_keys(kb_schema, rule)
            | _in_keys(kb_schema, rule)
            | _get_keys(enum_check, rule)
            | _in_keys(enum_check, rule)
        ),
    }


@pytest.mark.parametrize("heading", list(_read_keys()))
def test_every_key_the_code_reads_has_exactly_one_row(heading):
    rows = _rows(heading)
    read = _read_keys()[heading]
    assert len(rows) == len(set(rows)), f"{heading}: a key has two rows: {rows}"
    assert set(rows) == read, (
        f"{heading}: keys read but not documented: {sorted(read - set(rows))}; "
        f"rows for keys nothing reads: {sorted(set(rows) - read)}"
    )


def test_the_page_lists_no_exclude_key():
    assert "exclude" not in {key for heading in _read_keys() for key in _rows(heading)}


def test_the_field_type_table_is_the_valid_types():
    assert set(_rows("### Field types")) == set(FieldSchema.VALID_TYPES)
    assert len(_rows("### Field types")) == len(FieldSchema.VALID_TYPES)


def test_every_yaml_example_loads():
    blocks = [body for lang, body in FENCE.findall(_doc()) if lang == "yaml"]
    assert len(blocks) >= 3
    for body in blocks:
        data = yaml.safe_load(body)
        assert isinstance(data, dict), body
        schema = KBSchema.from_dict(data)
        assert schema.name == data["name"], body


def test_the_worked_example_writes_the_file_the_page_names(tmp_path):
    from tests._world import build_world

    example = dict(EXAMPLE.findall(_doc()))
    assert set(example) == {"kb.yaml", "command", "file"}
    kb_yaml = yaml.safe_load(example["kb.yaml"])
    command = shlex.split(example["command"].strip())
    assert command[0] == "pyrite" and command[1] == "create"
    expected = example["file"].strip()

    kb = tmp_path / kb_yaml["name"]
    kb.mkdir()
    (kb / "kb.yaml").write_text(example["kb.yaml"], encoding="utf-8")
    world = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name=kb_yaml["name"], path=kb, kb_type="generic")],
        rest=False,
    )
    try:
        result = world.cli(*command[1:])
    finally:
        world.close()

    assert result.exit_code == 0, result.output
    written = sorted(str(p.relative_to(kb)) for p in kb.rglob("*.md"))
    assert written == [expected], result.output
