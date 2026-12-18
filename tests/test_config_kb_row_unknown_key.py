"""A `knowledge_bases` row's unknown key is named, with the key it meant.

Issue #2497: a row written with `type:` instead of `kb_type:` registered as
`generic`. A trusted config said nothing at all, and a repo-local
`.pyrite/config.yaml` warned with the allowlist's "paths inside its own tree"
reason -- a security refusal the key never earned. One path now reports it, in
both modes, and the two untrusted reasons are said apart.
"""

import logging
from pathlib import Path

import pytest
import yaml

import pyrite.config as config_module


def _load_trusted(tmp_path, monkeypatch, data: dict):
    """A config the user named: read whole, warnings and all."""
    config_dir = tmp_path / "mine" / ".pyrite"
    config_dir.mkdir(parents=True)
    (config_dir / "config.yaml").write_text(yaml.safe_dump(data))
    monkeypatch.setattr(config_module, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(config_module, "CONFIG_FILE", config_dir / "config.yaml")
    return config_module.load_config()


def _load_repo_local(tmp_path, monkeypatch, data: dict):
    """A config found by walking up from the cwd: sandboxed."""
    home = tmp_path / "home"
    (home / ".pyrite").mkdir(parents=True)
    (home / ".pyrite" / "config.yaml").write_text("knowledge_bases: []\n")
    tree = tmp_path / "cloned"
    (tree / ".pyrite").mkdir(parents=True)
    (tree / "notes").mkdir()
    (tree / ".pyrite" / "config.yaml").write_text(yaml.safe_dump(data))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("PYRITE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("PYRITE_DATA_DIR", raising=False)
    monkeypatch.setattr(config_module, "CONFIG_DIR", home / ".pyrite")
    monkeypatch.setattr(config_module, "CONFIG_FILE", home / ".pyrite" / "config.yaml")
    monkeypatch.setattr(config_module, "_UNTRUSTED_IMPORT_DIR", None, raising=False)
    monkeypatch.chdir(tree)
    return config_module.load_config(), tree


ROW = {"name": "cascade-timeline", "type": "journalism-investigation"}


class TestAnUnknownKbRowKeyIsReported:
    @pytest.mark.parametrize("mode", ["trusted", "repo-local"])
    def test_type_is_named_once_with_kb_type_suggested(self, tmp_path, monkeypatch, caplog, mode):
        if mode == "trusted":
            data = {"knowledge_bases": [{**ROW, "path": str(tmp_path / "notes")}]}
            loader = lambda: _load_trusted(tmp_path, monkeypatch, data)  # noqa: E731
        else:
            data = {"knowledge_bases": [{**ROW, "path": "./notes"}]}
            loader = lambda: _load_repo_local(tmp_path, monkeypatch, data)[0]  # noqa: E731

        with caplog.at_level(logging.WARNING, logger="pyrite.config"):
            cfg = loader()

        # Nothing changes about what is registered: it is still `generic` ...
        assert cfg.knowledge_bases[0].kb_type == "generic"
        # ... but the key no longer vanishes (both modes) and is said once.
        warned = caplog.text
        assert warned.count("knowledge_bases[cascade-timeline].type") == 1, warned
        assert "did you mean `kb_type`?" in warned
        assert "paths inside its own tree" not in warned
        assert "not a key a repo-local config may set" not in warned


class TestTheTwoUntrustedReasonsAreSaidApart:
    def test_an_allowlisted_out_key_gets_the_allowlist_reason(self, tmp_path, monkeypatch, caplog):
        data = {
            "knowledge_bases": [{"name": "inside", "path": "./notes"}],
            "settings": {"host": "0.0.0.0"},
        }
        with caplog.at_level(logging.WARNING, logger="pyrite.config"):
            _load_repo_local(tmp_path, monkeypatch, data)
        assert "settings.host" in caplog.text
        assert "not a key a repo-local config may set" in caplog.text
        assert "path outside the tree" not in caplog.text

    def test_a_kb_path_out_of_the_tree_keeps_the_containment_reason(
        self, tmp_path, monkeypatch, caplog
    ):
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        data = {"knowledge_bases": [{"name": "far", "path": str(outside)}]}
        with caplog.at_level(logging.WARNING, logger="pyrite.config"):
            cfg, _ = _load_repo_local(tmp_path, monkeypatch, data)
        assert cfg.knowledge_bases == []
        assert "knowledge base 'far'" in caplog.text
        assert "path outside the tree" in caplog.text
        assert "not a key a repo-local config may set" not in caplog.text


@pytest.mark.control(reason="`kb_type` was read before this change too")
def test_a_kb_type_row_loads_its_type_and_warns_about_nothing(tmp_path, monkeypatch, caplog):
    """A row spelling `kb_type` correctly is untouched: it keeps its type and
    the new warning does not fire on a key the row really has.

    Passes without the fix as well -- the noise this would add is the risk.
    """
    data = {
        "knowledge_bases": [
            {"name": "cascade-timeline", "path": str(tmp_path / "notes"), "kb_type": "events"}
        ]
    }
    with caplog.at_level(logging.WARNING, logger="pyrite.config"):
        cfg = _load_trusted(tmp_path, monkeypatch, data)
    assert cfg.knowledge_bases[0].kb_type == "events"
    assert "knowledge_bases[cascade-timeline]" not in caplog.text
    assert Path(cfg.knowledge_bases[0].path) == (tmp_path / "notes").resolve()


def test_a_row_key_that_is_not_a_string_is_named_not_raised(tmp_path, monkeypatch, caplog):
    """ruamel loads `1: x` as an int key. Matching it against the known keys
    needs a string, or `difflib.get_close_matches` raises TypeError on a file
    that loaded fine before this change.
    """
    data = {"knowledge_bases": [{**ROW, "path": str(tmp_path / "notes"), 1: "x"}]}
    with caplog.at_level(logging.WARNING, logger="pyrite.config"):
        cfg = _load_trusted(tmp_path, monkeypatch, data)
    assert cfg.knowledge_bases[0].name == "cascade-timeline"
    assert "knowledge_bases[cascade-timeline].1" in caplog.text


def test_the_row_key_set_matches_the_keys_from_dict_reads():
    """A warning list is only safe if it is the list it comes from.

    REVIEW.md asks that a lookup keyed by a fixed set of values has a test that
    its keys match their source. Here the source is `PyriteConfig.from_dict`,
    which reads a fixed set of keys off each `knowledge_bases` row: a key added
    there and not here would make a working key draw a "has no `x` key" warning,
    and a key left here would go unreported if `from_dict` stopped reading it.
    The recording row is that list, so the two cannot drift apart silently.
    """
    read: set[str] = set()

    class Recording(dict):
        def __getitem__(self, key):
            read.add(key)
            return super().__getitem__(key)

        def get(self, key, default=None):
            read.add(key)
            return super().get(key, default)

        def __contains__(self, key):
            read.add(key)
            return super().__contains__(key)

    config_module.PyriteConfig.from_dict(
        {"knowledge_bases": [Recording({**ROW, "path": "/tmp/notes"})]}
    )
    assert read == set(config_module._KB_ROW_KEYS)
