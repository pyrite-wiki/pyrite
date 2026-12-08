"""A new KB registration needs a plain name (#2244, finding 2).

``KBRegistryService.add_kb`` is the one place every surface registers a new
KB: CLI ``kb add``/``kb create``/``kb discover --add``, MCP
``kb_registry_add`` and REST ``POST /api/kbs``. It now refuses a name that
``is_plain_kb_name`` rejects, with the rule in the message, before the
registry lookup and before anything touches the disk.

KBs already hand-written in ``config.yaml`` are left alone: nothing reads or
rewrites their names, and only new registrations are checked.
"""

from __future__ import annotations

import re

import pytest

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
