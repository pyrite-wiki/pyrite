"""`--tags` must never write an empty-string tag (#2183).

`create`, `update` and `task create` split the `--tags` value on commas and
stripped each item, but never dropped the empty ones. A doubled comma, a
trailing comma, a blank item or an empty value wrote an empty-string tag
(`""`) into the file, and `list-entries --tag ""` then listed those entries.

An empty item is not a tag: it is dropped at the CLI, on all three commands.
"""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pyrite.cli import app
from pyrite.config import KBConfig, KBType
from pyrite.utils.yaml import load_yaml
from tests._world import build_world

runner = CliRunner()
MISSING_TAGS = object()

KB_YAML = """name: notes
kb_type: generic
types:
  note:
    description: A note
"""


def _make_env(tmp_path: Path) -> tuple[object, Path]:
    kb_path = tmp_path / "kb"
    kb_path.mkdir(parents=True)
    (kb_path / "kb.yaml").write_text(KB_YAML, encoding="utf-8")
    kb = KBConfig(name="notes", path=kb_path, kb_type=KBType.GENERIC)
    world = build_world(tmp_path / "world", kbs=[kb], rest=False)
    return world, kb_path


def _invoke(world, args: list[str]):
    with world.pointed():
        return runner.invoke(app, args)


def _json_payload(result) -> dict:
    text = result.output.strip()
    return json.loads(text[text.index("{") :])


def _file_tags(kb_path: Path) -> object:
    files = list(kb_path.rglob("*.md"))
    assert len(files) == 1, files
    frontmatter = files[0].read_text(encoding="utf-8").split("---", 2)[1]
    return load_yaml(frontmatter).get("tags", MISSING_TAGS)


def _entry_id(kb_path: Path) -> str:
    files = list(kb_path.rglob("*.md"))
    assert len(files) == 1, files
    return files[0].stem


def _create_note(world, tags: str | None = None) -> None:
    args = ["create", "-k", "notes", "-t", "note", "--title", "Tag probe", "-b", "body"]
    if tags is not None:
        args += ["--tags", tags]
    result = _invoke(world, args + ["--format", "json"])
    assert result.exit_code == 0, result.output


def test_create_drops_empty_tag_items(tmp_path):
    world, kb_path = _make_env(tmp_path)
    _create_note(world, tags="a,,b")
    assert _file_tags(kb_path) == ["a", "b"]


def test_create_with_only_blank_items_writes_no_tags(tmp_path):
    world, kb_path = _make_env(tmp_path)
    _create_note(world, tags=" , ")
    assert _file_tags(kb_path) is MISSING_TAGS


def test_update_drops_empty_tag_items(tmp_path):
    world, kb_path = _make_env(tmp_path)
    _create_note(world, tags="alpha,beta")
    entry_id = _entry_id(kb_path)

    result = _invoke(
        world, ["update", entry_id, "-k", "notes", "--tags", "x, ,y", "--format", "json"]
    )
    assert result.exit_code == 0, result.output
    assert _file_tags(kb_path) == ["x", "y"]


def test_update_with_empty_tags_value_writes_an_empty_list(tmp_path):
    world, kb_path = _make_env(tmp_path)
    _create_note(world, tags="alpha,beta")
    entry_id = _entry_id(kb_path)

    result = _invoke(world, ["update", entry_id, "-k", "notes", "--tags", "", "--format", "json"])
    assert result.exit_code == 0, result.output

    payload = _json_payload(_invoke(world, ["get", entry_id, "-k", "notes", "--format", "json"]))
    assert payload["tags"] == [], payload
    assert _file_tags(kb_path) == []


def test_task_create_drops_empty_tag_items(tmp_path):
    world, kb_path = _make_env(tmp_path)
    result = _invoke(
        world, ["task", "create", "Tag task", "-k", "notes", "--tags", " ,z", "--format", "json"]
    )
    assert result.exit_code == 0, result.output
    assert _file_tags(kb_path) == ["z"]


def test_task_create_with_only_blank_items_writes_no_tags(tmp_path):
    world, kb_path = _make_env(tmp_path)
    result = _invoke(
        world, ["task", "create", "Tag task", "-k", "notes", "--tags", " , ", "--format", "json"]
    )
    assert result.exit_code == 0, result.output
    assert _file_tags(kb_path) is MISSING_TAGS


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("a,", ["a"], id="trailing-comma"),
        pytest.param(",a", ["a"], id="leading-comma"),
        pytest.param("a, ,b", ["a", "b"], id="space-only-item"),
        pytest.param("a,\t,b", ["a", "b"], id="tab-only-item"),
        pytest.param(",,", MISSING_TAGS, id="commas-only"),
        pytest.param("alpha,beta", ["alpha", "beta"], id="no-empty-items"),
    ],
)
def test_tags_edge_regimes(tmp_path, value, expected):
    world, kb_path = _make_env(tmp_path)
    _create_note(world, tags=value)
    assert _file_tags(kb_path) == expected
