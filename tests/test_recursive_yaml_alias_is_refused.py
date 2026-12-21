"""A YAML reference back to an open collection refuses the document (#1602)."""

import json

import pytest
from yaml.composer import ComposerError

from pyrite.config import KBConfig
from pyrite.exceptions import KBConfigInvalidError, YamlLimitError
from pyrite.services.acting import local_process
from pyrite.utils.yaml import (
    load_yaml,
    load_yaml_document,
    load_yaml_file,
    read_kb_yaml,
    safe_load_bounded,
)
from tests._world import build_world

READERS = (load_yaml, load_yaml_document, load_yaml_file, safe_load_bounded, read_kb_yaml)
CYCLES = {
    "mapping": "extra: &loop {self: *loop}\n",
    "sequence": "extra: &loop [x, *loop]\n",
    "merge": "extra: &loop {<<: *loop}\n",
    "two-step": "extra: &loop [&inner [*loop]]\n",
}
REDEFINED = "first: &loop 1\nbefore: *loop\nextra: &loop [*loop]\n"


def _read(reader, tmp_path, text):
    if reader in (load_yaml_file, read_kb_yaml):
        path = tmp_path / "kb.yaml"
        path.write_text(text, encoding="utf-8")
        return reader(tmp_path if reader is read_kb_yaml else path)
    return reader(text)


def _refusal(reader, tmp_path, text):
    if reader is read_kb_yaml:
        with pytest.raises(KBConfigInvalidError) as caught:
            _read(reader, tmp_path, text)
        assert caught.value.error_code == "KB_CONFIG_INVALID"
        error = caught.value.__cause__
        assert isinstance(error, YamlLimitError)
        return error
    with pytest.raises(YamlLimitError) as caught:
        _read(reader, tmp_path, text)
    return caught.value


@pytest.mark.parametrize("reader", READERS, ids=lambda r: r.__name__)
@pytest.mark.parametrize("shape", CYCLES)
def test_a_recursive_alias_is_refused_before_construction(tmp_path, reader, shape):
    with local_process():
        error = _refusal(reader, tmp_path, CYCLES[shape])
    assert error.error_code == "INVALID_FRONTMATTER"
    message = str(error)
    assert "recursive alias" in message and "extra" in message
    assert "loop" not in message
    if reader in (load_yaml_file, read_kb_yaml):
        assert "kb.yaml" in message


@pytest.mark.parametrize("reader", READERS, ids=lambda r: r.__name__)
def test_a_local_refusal_names_the_aliased_scalar_key(tmp_path, reader):
    text = "field: &key extra\n? *key\n: &a [*a]\n"
    with local_process():
        error = _refusal(reader, tmp_path, text)
    assert "at key 'extra'" in str(error)


@pytest.mark.parametrize(
    "reader",
    [load_yaml, load_yaml_document, load_yaml_file, read_kb_yaml],
    ids=lambda r: r.__name__,
)
def test_only_the_alias_inside_the_new_definition_is_recursive(tmp_path, reader):
    with local_process():
        error = _refusal(reader, tmp_path, REDEFINED)
    assert "recursive alias" in str(error) and "line 3, column 15" in str(error)


@pytest.mark.control(reason="PyYAML rejects a duplicate anchor before resolving its aliases")
@pytest.mark.parametrize("text", [REDEFINED, "outer: &x [&x [*x]]\n"])
def test_pyyaml_keeps_its_duplicate_anchor_error(text):
    with pytest.raises(ComposerError, match="duplicate anchor"):
        safe_load_bounded(text)


@pytest.mark.control(reason="completed collections can be shared and merged repeatedly")
@pytest.mark.parametrize("reader", READERS, ids=lambda r: r.__name__)
def test_ordinary_aliases_keep_their_values(tmp_path, reader):
    text = (
        "base: &defaults {color: red, size: 3}\n"
        "first: {<<: *defaults, size: 4}\n"
        "second: {<<: *defaults}\n"
        "items: &items [x, y]\n"
        "copy: *items\n"
    )
    assert _read(reader, tmp_path, text) == {
        "base": {"color": "red", "size": 3},
        "first": {"color": "red", "size": 4},
        "second": {"color": "red", "size": 3},
        "items": ["x", "y"],
        "copy": ["x", "y"],
    }


@pytest.mark.control(reason="ruamel resolves an alias to the most recent anchor")
def test_a_scalar_can_shadow_an_open_collection_without_recursing():
    assert load_yaml("outer: &x [ &x 1, *x ]\n") == {"outer": [1, 1]}


@pytest.mark.control(reason="the alias count alone already refuses this document")
@pytest.mark.parametrize("reader", READERS, ids=lambda r: r.__name__)
def test_a_cycle_and_too_many_aliases_still_give_a_limit_error(tmp_path, reader):
    refs = ", ".join(["*item"] * 1000)
    text = f"item: &item 1\nrefs: [{refs}]\nextra: &loop [*loop]\n"
    assert _refusal(reader, tmp_path, text).error_code == "INVALID_FRONTMATTER"


def test_an_operator_key_and_filename_are_private(tmp_path):
    path = tmp_path / "private-file.yaml"
    path.write_text("private_key: &private_anchor [*private_anchor]\n", encoding="utf-8")
    with local_process(False), pytest.raises(YamlLimitError) as caught:
        load_yaml_file(path)
    assert str(caught.value) == "YAML document refused: recursive alias"


def test_index_health_names_the_entry_and_key_with_the_recursive_alias(tmp_path):
    world = build_world(
        tmp_path / "world", kbs=[KBConfig(name="notes", path=tmp_path / "kb")], rest=False
    )
    try:
        path = world.kb_path("notes") / "example.md"
        text = (
            "---\nid: example\ntype: note\ntitle: Example\nextra: &loop {self: *loop}\n---\nBody.\n"
        )
        path.write_text(text, encoding="utf-8")
        health = world.cli("index", "health", "-k", "notes", "--format", "json")
        assert health.exit_code == 0, health.output
        report = json.loads(health.stdout)
        assert report["status"] == "warning"
        assert report["unreadable_files"] == []
        [row] = report["malformed_frontmatter"]
        assert row["kb"] == "notes"
        assert row["path"] == str(path)
        assert "recursive alias at key 'extra.self'" in row["error"]
        assert path.read_text(encoding="utf-8") == text
    finally:
        world.close()
