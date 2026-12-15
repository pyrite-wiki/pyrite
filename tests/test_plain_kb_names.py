"""A new KB registration needs a plain name (#2244, finding 2).

``KBRegistryService.add_kb`` is where the CLI ``kb add``/``kb create``/
``kb discover --add``, MCP ``kb_registry_add`` and REST ``POST /api/kbs``
register a new KB. It refuses a name that ``is_plain_kb_name`` rejects, with
the rule in the message, before the registry lookup.

``pyrite init``, ``repo add --discover`` and ``pyrite-admin`` write
``config.yaml`` through ``PyriteConfig.add_kb`` instead, so each applies the
same rule at its own call site (the follow-up to #2287). They refuse the name
or skip the discovered KB before ``config.add_kb``; the check does not move
into ``PyriteConfig.add_kb``, because a KB already written by hand in
``config.yaml`` must keep loading and working.

KBs already hand-written in ``config.yaml`` are left alone: nothing reads or
rewrites their names, and only new registrations are checked.
"""

from __future__ import annotations

import json
import re

import pytest
import yaml

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.exceptions import InvalidKBNameError
from pyrite.services.access_policy import Principal
from pyrite.services.kb_names import PLAIN_KB_NAME_RULE
from pyrite.services.kb_registry_service import KBRegistryService
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from tests._world import build_world
from tests.cli_help import plain


@pytest.fixture(autouse=True)
def _as_the_local_operator():
    """These tests call ``KBRegistryService.add_kb`` directly, as the
    operator's own process does; see ``tests/test_reserved_kb_names.py``."""
    from pyrite.services.acting import local_process

    with local_process(True):
        yield


@pytest.fixture
def env(tmp_path):
    config = PyriteConfig(
        knowledge_bases=[],
        settings=Settings(index_path=tmp_path / "i.db", workspace_path=tmp_path / "ws"),
    )
    db = PyriteDB(config.settings.index_path)
    try:
        yield config, db, tmp_path
    finally:
        db.close()


@pytest.fixture
def world(tmp_path):
    w = build_world(tmp_path / "world")
    try:
        yield w
    finally:
        w.close()


def _registered(world, name: str) -> bool:
    return bool(world.db.execute_sql("SELECT 1 FROM kb WHERE name = :name", {"name": name}))


@pytest.mark.parametrize(
    "name",
    ["", "  ", "a/b", "..", "-x", "k" * 65],
    ids=["blank", "spaces", "slash", "dotdot", "leading-dash", "too-long"],
)
def test_add_kb_refuses_a_non_plain_name_before_creating_directory(env, name):
    config, db, root = env
    target = root / "target"
    svc = KBRegistryService(config, db, IndexManager(db, config))
    with pytest.raises(InvalidKBNameError, match=re.escape(PLAIN_KB_NAME_RULE)):
        svc.add_kb(name, str(target))
    assert not target.exists()
    assert not db.execute_sql("SELECT name FROM kb WHERE name = :name", {"name": name})


@pytest.mark.parametrize("name", ["notes", "my-kb", "kb_2", "A1"])
def test_add_kb_accepts_a_plain_name(env, name):
    config, db, root = env
    result = KBRegistryService(config, db, IndexManager(db, config)).add_kb(name, str(root / name))
    assert result["name"] == name


def test_a_hand_written_config_name_is_not_rejected(tmp_path):
    """Only new registrations are checked: an existing entry keeps working,
    and the same non-plain spelling stays refused for a new registration."""
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name="My Notes", path=tmp_path / "notes")],
        settings=Settings(index_path=tmp_path / "i.db", workspace_path=tmp_path / "ws"),
    )
    db = PyriteDB(config.settings.index_path)
    try:
        assert config.get_kb("My Notes") is not None
        svc = KBRegistryService(config, db, IndexManager(db, config))
        with pytest.raises(InvalidKBNameError):
            svc.add_kb("My Notes", str(tmp_path / "another"))
        assert config.get_kb("My Notes") is not None
    finally:
        db.close()


def test_a_real_config_yaml_with_a_non_plain_name_loads_and_seeds(tmp_path, monkeypatch):
    """The file the promise is about: ``load_config`` reads ``My Notes`` and
    ``seed_from_config`` registers it, with the row and ``get_kb`` resolving."""
    import pyrite.config as config_module
    from pyrite.config import load_config

    notes = tmp_path / "notes"
    notes.mkdir()
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        yaml.safe_dump(
            {
                "knowledge_bases": [{"name": "My Notes", "path": str(notes), "kb_type": "generic"}],
                "settings": {"index_path": str(tmp_path / "index.db")},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", config_file)

    config = load_config()
    assert config.get_kb("My Notes") is not None
    db = PyriteDB(config.settings.index_path)
    try:
        registry = KBRegistryService(config, db, IndexManager(db, config))
        assert registry.seed_from_config() == 1
        assert registry.is_registered("My Notes")
        assert registry.get_kb("My Notes")["name"] == "My Notes"
    finally:
        db.close()


def test_cli_kb_discover_add_skips_a_non_plain_name_and_registers_the_rest(world):
    """One discovered KB the registry refuses must not abort the run."""
    root = world.root / "discover"
    good = root / "good"
    bad = root / "My Notes"
    good.mkdir(parents=True)
    bad.mkdir(parents=True)
    (good / "kb.yaml").write_text("name: good\nkb_type: generic\n", encoding="utf-8")
    (bad / "kb.yaml").write_text("name: My Notes\nkb_type: generic\n", encoding="utf-8")

    result = world.cli("kb", "discover", str(root), "--add")
    assert result.exit_code == 0, result.output
    rows = {row["name"]: row for row in json.loads(result.stdout)["discovered"]}
    assert rows["good"]["entries_indexed"] == 0
    assert "registration_error" not in rows["good"]
    assert PLAIN_KB_NAME_RULE in rows["My Notes"]["registration_error"]
    assert "My Notes" in result.stderr
    assert _registered(world, "good")
    assert not _registered(world, "My Notes")


def test_cli_kb_add_refuses_a_non_plain_name_with_the_hint(world):
    target = world.root / "target"
    target.mkdir()
    result = world.cli("kb", "add", str(target), "--name", "a/b")
    assert result.exit_code != 0, result.output
    assert PLAIN_KB_NAME_RULE in result.output
    assert "--name" in plain(result.output)
    assert "Traceback" not in result.output
    assert not _registered(world, "a/b")


def test_rest_kb_add_refuses_a_non_plain_name(world):
    target = world.root / "target"
    target.mkdir()
    response = world.client.post("/api/kbs", json={"name": "a/b", "path": str(target)})
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "CONFLICT"
    assert PLAIN_KB_NAME_RULE in detail["message"]
    assert not _registered(world, "a/b")


def test_mcp_kb_registry_add_refuses_a_non_plain_name(world):
    target = world.root / "target"
    target.mkdir()
    result = world.mcp("admin")._dispatch_tool(
        "kb_registry_add",
        {"name": "a/b", "path": str(target)},
        client_kind="local",
        principal=Principal.local(),
    )
    assert result["error_code"] == "CONFLICT"
    assert PLAIN_KB_NAME_RULE in result["error"]
    assert not _registered(world, "a/b")


def _config(world):
    """The config file the CLI just wrote, reloaded."""
    from pyrite.config import load_config

    with world.pointed():
        return load_config()


def test_cli_init_refuses_a_non_plain_name(world):
    """`pyrite init` registered `--name a/b`; the directory was never made."""
    target = world.root / "init-target"

    result = world.cli("init", "--path", str(target), "--template", "empty", "--name", "a/b")

    assert result.exit_code != 0, result.output
    assert "INVALID_KB_NAME" in plain(result.output)
    assert PLAIN_KB_NAME_RULE in plain(result.output)
    assert not target.exists()
    assert _config(world).get_kb("a/b") is None


def test_cli_init_rerun_on_an_existing_non_plain_named_kb_reports_exists(tmp_path):
    """A KB hand-written as `My Notes` keeps answering `exists` (#2287).

    The name check runs after the `kb.yaml` early return, so re-running init
    on an existing KB never turns a working KB into `INVALID_KB_NAME`.
    """
    kb_path = tmp_path / "My Notes"
    world = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name="My Notes", path=kb_path, kb_type="generic")],
        rest=False,
    )
    try:
        (kb_path / "kb.yaml").write_text("name: My Notes\nkb_type: generic\n", encoding="utf-8")
        result = world.cli("init", "--path", str(kb_path), "--template", "empty")
    finally:
        world.close()

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == "exists"
    assert payload["name"] == "My Notes"
    assert "INVALID_KB_NAME" not in result.output


def test_cli_init_non_plain_name_with_json_format_refuses_as_json(world):
    """`--format json` must format the refusal, not fall back to rich."""
    target = world.root / "json-target"

    result = world.cli(
        "init",
        "--path",
        str(target),
        "--template",
        "empty",
        "--name",
        "a/b",
        "--format",
        "json",
    )

    assert result.exit_code != 0, result.output
    payload = json.loads(result.stdout)
    assert payload["error_code"] == "INVALID_KB_NAME"
    assert PLAIN_KB_NAME_RULE in payload["error"]
    assert not target.exists()


def _discoverable(root):
    """A repository holding one plain KB and one named `My Notes`."""
    good = root / "good"
    bad = root / "notes"
    good.mkdir(parents=True)
    bad.mkdir()
    (good / "kb.yaml").write_text("name: good\nkb_type: generic\n", encoding="utf-8")
    (bad / "kb.yaml").write_text("name: My Notes\nkb_type: generic\n", encoding="utf-8")
    return good, bad


def test_cli_repo_add_discover_skips_a_non_plain_name(world):
    """`repo add --discover` registered the KB a kb.yaml named `My Notes`."""
    repo = world.root / "repo-discover"
    _discoverable(repo)

    result = world.cli("repo", "add", str(repo), "--name", "discover-repo")

    assert result.exit_code == 0, result.output
    config = _config(world)
    assert config.get_repo("discover-repo") is not None
    assert config.get_kb("good") is not None
    assert config.get_kb("My Notes") is None
    assert "My Notes" in plain(result.stderr)
    assert PLAIN_KB_NAME_RULE in plain(result.stderr)


def test_admin_kb_add_refuses_a_non_plain_name(world):
    """`pyrite-admin kb add --name a/b` registered the name."""
    from pyrite.admin_cli import app as admin_app

    target = world.root / "admin-target"
    target.mkdir()

    result = world.cli("kb", "add", str(target), "--name", "a/b", app=admin_app)

    assert result.exit_code == 1, result.output
    assert PLAIN_KB_NAME_RULE in plain(result.output)
    assert _config(world).get_kb("a/b") is None


def test_admin_kb_discover_skips_a_non_plain_name(world):
    """`pyrite-admin kb discover` registered the KB named `My Notes`."""
    from pyrite.admin_cli import app as admin_app

    root = world.root / "admin-discover"
    _discoverable(root)

    result = world.cli("kb", "discover", str(root), app=admin_app)

    assert result.exit_code == 0, result.output
    config = _config(world)
    assert config.get_kb("good") is not None
    assert config.get_kb("My Notes") is None
    assert "My Notes" in plain(result.output)
    assert PLAIN_KB_NAME_RULE in plain(result.output)


def test_admin_repo_add_discover_skips_a_non_plain_name(world):
    """`pyrite-admin repo add` registered the KB named `My Notes`."""
    from pyrite.admin_cli import app as admin_app

    repo = world.root / "admin-repo"
    _discoverable(repo)

    result = world.cli("repo", "add", str(repo), "--name", "admin-repo", app=admin_app)

    assert result.exit_code == 0, result.output
    config = _config(world)
    assert config.get_repo("admin-repo") is not None
    assert config.get_kb("good") is not None
    assert config.get_kb("My Notes") is None
    assert "My Notes" in plain(result.output)
    assert PLAIN_KB_NAME_RULE in plain(result.output)
