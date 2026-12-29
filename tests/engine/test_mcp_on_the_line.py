"""Pyrite's MCP tools, their bodies unchanged, on the engine interface.

A server says who may read what with `readable_kbs=` on every call to a service.
On the line that becomes the call's session, so one place decides, below the
tool. Each request is asked of a server on the services and of one on the line,
over the same KBs, for a caller who reads everything and for one who does not.
"""

from __future__ import annotations

import json
import re

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.engine.surface import VARIABLE
from pyrite.exceptions import PyriteError
from pyrite.server.mcp_server import PyriteMCPServer
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager

KB = """name: {name}
types:
  paper:
    fields:
      stage: {{type: select, options: [draft, sent], default: draft}}
      pages: {{type: number}}
"""

FILES = {
    "open/one.md": "type: paper\ntitle: One\npages: 3\ntags: [green]\ndate: 2024-01-02\n---\ngardens",
    "open/two.md": "type: paper\ntitle: Two\npages: 9\ntags: [green]\n---\nsee [[one]] gardens",
    "open/three.md": "type: paper\ntitle: Three\n---\nsee [[hidden:secret]]",
    "hidden/secret.md": (
        "type: paper\ntitle: Secret\npages: 7\ntags: [covert]\ndate: 2024-01-03\n---\n"
        "gardens, see [[open:one]]"
    ),
}

ASKED = [
    ("kb_get", {"entry_id": "one", "kb_name": "open"}),
    ("kb_get", {"entry_id": "one"}),
    ("kb_get", {"entry_id": "secret", "kb_name": "hidden"}),
    ("kb_get", {"entry_id": "secret"}),
    ("kb_get", {"entry_id": "three", "kb_name": "open", "fields": ["id", "title"]}),
    ("kb_read_body", {"entry_id": "two", "kb_name": "open", "body_limit": 5}),
    (
        "kb_batch_read",
        {"entries": [{"entry_id": i, "kb_name": k} for i, k in [("one", "open"), ("secret", "hidden"), ("no", "open")]]},
    ),
    ("kb_list_entries", {"sort_by": "title", "sort_order": "asc"}),
    ("kb_list_entries", {"where": ["pages > 5"], "sort_by": "title"}),
    ("kb_list_entries", {"agg": "count(*) by type"}),
    ("kb_list_entries", {"where": ["pages ~ 5"]}),
    ("kb_search", {"query": "gardens", "mode": "keyword"}),
    ("kb_search", {"query": "gardens", "mode": "keyword", "where": ["pages > 5"]}),
    ("kb_backlinks", {"entry_id": "one", "kb_name": "open"}),
    ("kb_backlinks", {"entry_id": "one", "kb_name": "open", "origin": "all"}),
    ("kb_tags", {}),
    ("kb_timeline", {}),
    ("kb_recent", {}),
    ("kb_orient", {}),
    ("kb_orient", {"kb_name": "open"}),
    ("kb_orient", {"kb_name": "hidden", "detail": "brief"}),
]  # fmt: skip

#: A link row says one thing more on the line: the word the source wrote.
MORE = {"forward_relation"}


def plain(value, root):
    if isinstance(value, dict):
        return {k: plain(v, root) for k, v in value.items() if k not in MORE}
    if isinstance(value, list):
        return [plain(v, root) for v in value]
    if isinstance(value, str):
        value = value.replace(str(root), "ROOT")
        return re.sub(r"20\d\d-\d\d-\d\d[T ]\d\d:\d\d:[\d.]+(\+00:00|Z)?", "TIME", value)
    return value


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    base = tmp_path_factory.mktemp("mcp")
    for name in ("open", "hidden"):
        (base / name).mkdir()
        (base / name / "kb.yaml").write_text(KB.format(name=name))
    for path, text in FILES.items():
        entry_id = path.split("/")[1][:-3]
        (base / path).write_text(f"---\nid: {entry_id}\n{text}\n")
    config = PyriteConfig(
        knowledge_bases=[
            KBConfig(name=n, path=base / n, kb_type="generic") for n in ("open", "hidden")
        ],
        settings=Settings(index_path=base / "index.db", auto_embed=False),
    )
    db = PyriteDB(config.settings.index_path)
    IndexManager(db, config).index_all()
    with pytest.MonkeyPatch.context() as env:
        env.delenv(VARIABLE, raising=False)
        services = PyriteMCPServer(config, tier="read", db=db)
        env.setenv(VARIABLE, "native")
        line = PyriteMCPServer(config, tier="read", db=db)
    yield base, services, line
    db.close()


@pytest.mark.parametrize("readable", [None, {"open"}, set()], ids=["all", "open", "none"])
@pytest.mark.parametrize(
    ("tool", "args"), ASKED, ids=[f"{i}-{t}" for i, (t, _) in enumerate(ASKED)]
)
def test_a_tool_answers_the_same(world, tool, args, readable):
    base, services, line = world
    one, two = (
        plain(server._dispatch_tool(tool, dict(args), readable_kbs=readable), base)
        for server in (services, line)
    )
    assert one == two
    if readable is not None:
        said = json.dumps(two)
        assert "covert" not in said and "Secret" not in said


@pytest.mark.parametrize(
    "said",
    [{}, {"kb_names": "open"}, {"readable_kbs": {"open": 1}}, {"readable_kbs": True}],
    ids=["nothing", "text", "map", "true"],
)
def test_a_call_that_does_not_say_who_may_read_what_is_a_fault(world, said):
    """`None` is said out loud: a caller who may read all."""
    svc = world[2].svc
    with pytest.raises(TypeError):
        svc.list_entries(**said)
    assert {row["kb_name"] for row in svc.list_entries(readable_kbs=None)} == {"open", "hidden"}


def test_what_both_names_say_holds_together(world):
    svc = world[2].svc
    assert len(svc.list_entries(readable_kbs={"open", "hidden"}, kb_names=["open"])) == 3
    assert len(svc.list_entries(readable_kbs=None, kb_names=["open"])) == 3
    assert svc.list_entries(readable_kbs={"open"}, kb_names=["hidden"]) == []
    assert (
        svc.within({"open"}).get_entries([("one", "open"), ("secret", "hidden")])[0]["id"] == "one"
    )


@pytest.mark.parametrize("readable", [None, {"open"}], ids=["all", "open"])
def test_a_write_is_the_kb_s_that_the_server_admitted(tmp_path, monkeypatch, readable):
    for name in ("open", "hidden"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "kb.yaml").write_text(KB.format(name=name))
    config = PyriteConfig(
        knowledge_bases=[
            KBConfig(name=n, path=tmp_path / n, kb_type="generic") for n in ("open", "hidden")
        ],
        settings=Settings(index_path=tmp_path / "index.db", auto_embed=False),
    )
    monkeypatch.setenv(VARIABLE, "native")
    with PyriteDB(config.settings.index_path) as db:
        line = PyriteMCPServer(config, tier="write", db=db)

        def ask(tool, **args):
            return line._dispatch_tool(tool, args, readable_kbs=readable, writable_kbs=readable)

        for title in ("One", "Two"):
            made = ask("kb_create", kb_name="open", entry_type="paper", title=title)
            assert made.get("created"), made
        link = {"source_id": "one", "source_kb": "open", "target_id": "two"}
        assert ask("kb_link", **link)["linked"]
        (one,) = (tmp_path / "open").rglob("one.md")
        assert "target: two" in one.read_text()
        assert ask("kb_delete", kb_name="open", entry_id="two")["deleted"]
        assert not list((tmp_path / "open").rglob("two.md"))
        there = line._read_resource("pyrite://kbs/open/entries", readable_kbs=readable)
        assert [e["id"] for e in json.loads(there["contents"][0]["text"])] == ["one"]
        # The session holds the set too, whatever the tool has checked.
        for svc in (line._svc_within({"open"}), line._svc_within({"open"}, writes="hidden")):
            with pytest.raises(PyriteError):
                svc.delete_entry("one", "open")
