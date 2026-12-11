import json

import pytest

from pyrite.exceptions import ValidationError
from pyrite.services.kb_service import KBService
from pyrite.utils.frontmatter import load_frontmatter


@pytest.mark.parametrize("name", ["", " ", "\t"])
def test_cli_create_refuses_a_blank_field_before_writing(cli_world, name):
    world = cli_world()
    result = world.cli("create", "-k", "test-kb", "-t", "note", "--title", "New", "-f", f"{name}=v")
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["error_code"] == "VALIDATION_FAILED"
    assert not list(world.kb_path("test-kb").rglob("*.md"))


@pytest.mark.parametrize(
    ("flag", "argument"),
    [("-f", " =v"), ("--append", " =v"), ("--remove", " =v"), ("--unset", " ")],
)
def test_cli_update_refuses_a_blank_field_before_writing(cli_world, flag, argument):
    world = cli_world()
    path = world.add_entry("test-kb", "---\nid: a\ntitle: A\ntype: note\n---\n\nBody.\n")
    before = path.read_bytes()
    result = world.cli("update", "a", "-k", "test-kb", flag, argument)
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["error_code"] == "VALIDATION_FAILED"
    assert path.read_bytes() == before


@pytest.mark.parametrize("fields", [{"": "v"}, {" ": "v"}, {"\t": "v"}, {"metadata": {" ": "v"}}])
def test_service_create_refuses_a_blank_field_before_writing(cli_world, fields):
    world = cli_world()
    svc = KBService(world.config, world.db)
    with pytest.raises(ValidationError):
        svc.create("test-kb", {"title": "New", "entry_type": "note", **fields})
    assert not list(world.kb_path("test-kb").rglob("*.md"))


@pytest.mark.control(reason="spaces inside a nonblank field name are valid")
def test_a_field_with_an_inner_space_round_trips(cli_world):
    world = cli_world()
    created = world.cli("create", "-k", "test-kb", "-t", "note", "--title", "A", "-f", "my key=v")
    assert created.exit_code == 0, created.output
    (path,) = world.kb_path("test-kb").rglob("a.md")
    fields, _ = load_frontmatter(path.read_text())
    assert fields["metadata"]["my key"] == "v"

    updated = world.cli("update", "a", "-k", "test-kb", "-f", "my key=z")
    assert updated.exit_code == 0, updated.output
    fields, _ = load_frontmatter(path.read_text())
    assert fields["metadata"]["my key"] == "z"
