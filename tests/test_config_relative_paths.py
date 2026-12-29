"""A relative path in `config.yaml` starts at the directory that holds the file.

Issue #2495: it was resolved against the working directory, so one config
named a different folder depending on where the command ran. From one folder
down, a repo-local `.pyrite/config.yaml` lost its KB and opened another index.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import pyrite.config as config_module

ENTRY = "---\nid: hello\ntitle: Hello\ntype: note\n---\n\nA body about watergate.\n"


def _pyrite(cwd: Path, home: Path, *args: str, **env: str) -> str:
    """What the CLI prints, run as its own process in `cwd`."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("PYRITE_")}
    result = subprocess.run(
        [sys.executable, "-c", "from pyrite.cli import main; main()", *args],
        cwd=cwd,
        env={**clean, "HOME": str(home), "USERPROFILE": str(home), **env},
        capture_output=True,
        text=True,
        timeout=100,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def _json(cwd: Path, home: Path, *args: str, **env: str) -> dict:
    return json.loads(_pyrite(cwd, home, *args, "--format", "json", **env))


@pytest.fixture
def clone(tmp_path):
    """A cloned repository that ships its own registry, and a HOME beside it."""
    home = tmp_path / "home"
    home.mkdir()
    root = (tmp_path / "clone").resolve()
    (root / "kb" / "notes").mkdir(parents=True)
    (root / "kb" / "notes" / "hello.md").write_text(ENTRY)
    (root / "docs" / "deep").mkdir(parents=True)
    (root / ".pyrite").mkdir()
    (root / ".pyrite" / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "knowledge_bases": [{"name": "demo", "path": "../kb"}],
                "settings": {"index_path": "./index/demo.db", "auto_embed": False},
            }
        )
    )
    return root, home


@pytest.mark.parametrize(
    ("written", "folder"), [("./kb", ".pyrite/kb"), ("../kb", "kb")], ids=["beside", "above"]
)
def test_a_repo_local_kb_is_the_same_folder_from_every_directory(clone, written, folder):
    root, home = clone
    (root / folder).mkdir(exist_ok=True)
    (root / ".pyrite" / "config.yaml").write_text(
        yaml.safe_dump({"knowledge_bases": [{"name": "demo", "path": written}]})
    )
    config_dir = {"PYRITE_CONFIG_DIR": str(root / ".pyrite")}
    runs = {
        "the root": (root, {}),
        "the KB": (root / "kb", {}),
        "a subfolder": (root / "docs" / "deep", {}),
        "/, by PYRITE_CONFIG_DIR": (Path(root.anchor), config_dir),
    }
    paths = {
        where: [kb["path"] for kb in _json(cwd, home, "kb", "list", **env)["kbs"]]
        for where, (cwd, env) in runs.items()
    }
    assert paths == dict.fromkeys(runs, [str(root / folder)])


def test_an_index_built_in_a_subfolder_is_the_one_searched_from_the_root(clone):
    root, home = clone
    synced = _json(root / "docs" / "deep", home, "index", "sync", "--no-embed")
    assert synced["synced_kbs"] == ["demo"]
    found = _json(root, home, "search", "watergate", "-k", "demo")
    assert [row["id"] for row in found["results"]] == ["hello"]
    assert list(root.rglob("*.db")) == [root / ".pyrite" / "index" / "demo.db"]


@pytest.mark.control(reason="a path typed on the command line already meant the working directory")
def test_a_path_on_the_command_line_still_starts_at_the_working_directory(clone):
    root, home = clone
    here = root / "docs" / "deep"
    (here / "more").mkdir()
    _pyrite(here, home, "kb", "add", "./more", "--name", "more")
    paths = {kb["name"]: kb["path"] for kb in _json(here, home, "kb", "list")["kbs"]}
    assert paths["more"] == str(here / "more")


def _load(config_dir: Path, monkeypatch, data: dict):
    """`load_config` on a config the user named, from an unrelated directory."""
    config_dir.mkdir(parents=True)
    (config_dir / "config.yaml").write_text(yaml.safe_dump(data))
    elsewhere = config_dir.parent / "some" / "where"
    elsewhere.mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("PYRITE_DATA_DIR", raising=False)
    monkeypatch.setattr(config_module, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(config_module, "CONFIG_FILE", config_dir / "config.yaml")
    return config_module.load_config()


def _every_path(value: str) -> dict:
    """A config that writes `value` at each key `from_dict` reads a path from."""
    return {
        "knowledge_bases": [{"name": "demo", "path": value}],
        "repositories": [{"name": "repo", "path": value}],
        "subscriptions": [{"url": "https://example.com/kb.git", "local_path": value}],
        "settings": {"index_path": value},
    }


def _loaded_paths(cfg) -> dict[str, Path]:
    return {
        "knowledge_bases[].path": cfg.knowledge_bases[0].path,
        "repositories[].path": cfg.repositories[0].path,
        "subscriptions[].local_path": cfg.subscriptions[0].local_path,
        "settings.index_path": cfg.settings.index_path,
    }


KEYS = [
    "knowledge_bases[].path",
    "repositories[].path",
    "subscriptions[].local_path",
    "settings.index_path",
]


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("value", ["data/x", "../data/x"])
def test_each_relative_path_starts_beside_config_yaml(tmp_path, monkeypatch, key, value):
    cfg = _load(tmp_path / "conf", monkeypatch, _every_path(value))
    assert _loaded_paths(cfg)[key] == (tmp_path / "conf" / value).resolve()


@pytest.mark.control(reason="absolute and ~ paths never depended on the working directory")
@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("spelling", ["absolute", "~"])
def test_an_absolute_or_home_path_is_unchanged(tmp_path, monkeypatch, key, spelling):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    value = str(tmp_path / "data") if spelling == "absolute" else "~/data"
    cfg = _load(tmp_path / "conf", monkeypatch, _every_path(value))
    assert _loaded_paths(cfg)[key] == (tmp_path / "data").resolve()


def test_a_repo_local_path_out_of_the_tree_is_refused_from_every_directory(clone, monkeypatch):
    """`../../kb` leaves the tree from `.pyrite/`. Read from a deep enough
    folder it stayed inside, so the refusal came and went with the cwd."""
    root, home = clone
    data = {"knowledge_bases": [{"name": "far", "path": "../../kb"}]}
    (root / ".pyrite" / "config.yaml").write_text(yaml.safe_dump(data))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("PYRITE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("PYRITE_DATA_DIR", raising=False)
    # The conftest isolation pins CONFIG_DIR; the default lets the cwd decide.
    monkeypatch.setattr(config_module, "CONFIG_DIR", home / ".pyrite")
    monkeypatch.setattr(config_module, "CONFIG_FILE", home / ".pyrite" / "config.yaml")
    loaded = {}
    for cwd in (root, root / "docs" / "deep"):
        monkeypatch.chdir(cwd)
        loaded[cwd] = [str(kb.path) for kb in config_module.load_config().knowledge_bases]
    assert loaded == {root: [], root / "docs" / "deep": []}
