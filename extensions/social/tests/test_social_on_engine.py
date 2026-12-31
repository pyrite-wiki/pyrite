"""The social extension on the engine interface, held to the one on the database."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pyrite_social import on_engine
from pyrite_social.on_engine import SocialOnEngine
from pyrite_social.plugin import SocialPlugin

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.engine import Caller
from pyrite.engine.host import Host
from pyrite.engine.native import NativeEngine
from pyrite.exceptions import Forbidden, KBNotFoundError
from pyrite.plugins.context import PluginContext
from pyrite.plugins.registry import PluginRegistry
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.storage.plugin_state import PluginState

KB = """\
kb_type: social
types:
  writeup:
    optional: [writeup_type, allow_voting, author_id]
    subdirectory: writeups/
"""
READ, WRITE = frozenset({"read"}), frozenset({"read", "write"})
PEOPLE = ("user:ann", "user:bob", "user:cat")


def _world(root: Path):
    kbs = []
    for name in ("talk", "private"):
        path = root / name
        path.mkdir(parents=True)
        (path / "kb.yaml").write_text(f"name: {name}\n{KB}")
        kbs.append(KBConfig(name=name, path=path, kb_type="social"))
    config = PyriteConfig(
        knowledge_bases=kbs, settings=Settings(index_path=root / "index.db", auto_embed=False)
    )
    db = PyriteDB(root / "index.db")
    IndexManager(db, config).index_all()
    return config, db


@pytest.fixture
def host(tmp_path):
    config, db = _world(tmp_path / "new")
    registry = PluginRegistry()
    registry._discovered = True
    registry.register(SocialOnEngine())
    state = PluginState(tmp_path / "state.db", "social", SocialOnEngine().get_db_tables())
    state.ensure()
    yield Host(NativeEngine(config, db, plugins=False), registry, state={"social": state})
    db.close()


class New:
    """The extension as one caller uses it."""

    def __init__(self, host, caller):
        self.host, self.caller = host, caller

    def __call__(self, tool, **arguments):
        return self.host.tool(self.caller, SocialOnEngine(), tool, **arguments)


@pytest.fixture
def ask(host):
    return lambda who, **grants: New(host, Caller(acting=who, grants=grants or _all(WRITE)))


def _all(verbs):
    return {"talk": verbs, "private": verbs}


SCRIPT = [
    ("post", "user:ann", {"kb_name": "talk", "title": "One", "body": "First."}),
    ("post", "user:bob", {"kb_name": "talk", "title": "Two", "body": "Second.", "tags": ["x"]}),
    ("post", "user:ann", {"kb_name": "private", "title": "Three", "body": "Third."}),
    ("vote", "user:bob", {"kb_name": "talk", "entry_id": "one", "value": 1}),
    ("vote", "user:cat", {"kb_name": "talk", "entry_id": "one", "value": 1}),
    ("vote", "user:cat", {"kb_name": "private", "entry_id": "three", "value": 1}),
    ("vote", "user:ann", {"kb_name": "talk", "entry_id": "two", "value": 1}),
    ("vote", "user:ann", {"kb_name": "talk", "entry_id": "two", "value": -1}),
]


def test_both_extensions_answer_the_same(host, ask, tmp_path):
    """The database one is asked with the readable set the server passes it."""
    config, db = _world(tmp_path / "old")
    old = SocialPlugin()
    old.set_context(PluginContext(config=config, db=db))
    for tool, who, arguments in SCRIPT:
        person = {"author_id" if tool == "post" else "user_id": who}
        assert "error" not in getattr(old, f"_mcp_{tool}")({**arguments, **person})
        ask(who)(f"social_{tool}", **arguments)
    for grants in (_all(READ), {"talk": READ}, {"private": READ}, {"none": READ}):
        new, reads = ask("user:cat", **grants), {"readable_kbs": set(grants)}
        for period in ("all", "week"):
            was = old._mcp_top({"period": period}, **reads)
            now = new("social_top", period=period)
            assert _by_id(now["top"]) == _by_id(was["top"]), (grants, period)
        for person in PEOPLE:
            asked = {"user_id": person}
            assert new("social_reputation", **asked) == old._mcp_reputation(asked, **reads)
        newest = [{**r, "created_at": ""} for r in new("social_newest")["newest"]]
        was = [{**r, "created_at": ""} for r in old._mcp_newest({}, **reads)["newest"]]
        assert _by_id(newest) == _by_id(was)
    db.close()


def _by_id(rows):
    return sorted(rows, key=lambda r: (r["kb_name"], r["id"]))


def test_a_vote_needs_an_entry_the_caller_reads_and_a_kb_it_writes(ask):
    ask("user:ann")("social_post", kb_name="private", title="Three", body="Third.")
    voting = {"kb_name": "private", "entry_id": "three", "value": 1}
    with pytest.raises(KBNotFoundError):
        ask("user:bob", talk=WRITE)("social_vote", **voting)
    with pytest.raises(Forbidden):
        ask("user:bob", talk=WRITE, private=READ)("social_vote", **voting)
    assert ask("user:ann")("social_top")["top"][0]["score"] == 0


def test_only_the_author_edits_and_a_deletion_takes_the_votes_back(host, ask):
    ask("user:ann")("social_post", kb_name="talk", title="One", body="First.")
    ask("user:bob")("social_vote", kb_name="talk", entry_id="one", value=1)
    assert ask("user:cat")("social_reputation", user_id="user:ann")["reputation"] == 2
    body = [{"op": "body", "value": "Mine now."}]
    bob = host.session(Caller(acting="user:bob", grants=_all(WRITE)))
    with pytest.raises(Forbidden, match="Only its author"):
        bob.call("entry.edit", kb="talk", id="one", ops=body)
    ann = host.session(Caller(acting="user:ann", grants=_all(WRITE)))
    assert ann.call("entry.edit", kb="talk", id="one", ops=body)["changed"]
    ann.call("entry.delete", kb="talk", id="one")
    assert ask("user:cat")("social_reputation", user_id="user:ann") == {
        "user_id": "user:ann",
        "reputation": 0,
        "from_votes": 0,
        "from_adjustments": 0,
    }


def test_it_imports_nothing_of_pyrite_but_the_plugin_api():
    tree = ast.parse(Path(on_engine.__file__).read_text())
    named = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and not n.level}
    named |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert {n for n in named if n and n.startswith("pyrite")} == {"pyrite.plugin_api"}
