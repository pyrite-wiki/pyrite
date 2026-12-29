"""``origin`` on the reads that existed before the edge table (ADR-0056 D19).

``wikilink`` is the answer those reads always gave, and the default. ``all``
adds the edges the protocols derive and says where each came from.
"""

from __future__ import annotations

import pytest

from pyrite.exceptions import InvalidParameterError
from tests.engine.conftest import engine, kbs, write  # noqa: F401 - fixtures

KBS = {"open", "secret"}


@pytest.fixture
def db(engine):  # noqa: F811
    return engine._db


def ends(rows) -> set[tuple[str, str]]:
    return {(r["id"], r.get("origin", "wikilink")) for r in rows}


def test_the_default_is_the_old_answer_byte_for_byte(db):
    for entry_id in ("d1", "o1", "o2"):
        for read in (db.get_backlinks, db.get_outlinks):
            old = read(entry_id, "open", readable_kbs=None)
            assert read(entry_id, "open", readable_kbs=None, link_origin="wikilink") == old
            assert all("origin" not in row for row in old)


def test_all_adds_the_derived_edges_and_names_their_origin(db):
    assert ends(db.get_backlinks("o1", "open", readable_kbs=None)) == {
        ("d1", "wikilink"), ("s1", "wikilink"),
    }  # fmt: skip
    every = db.get_backlinks("o1", "open", readable_kbs=None, link_origin="all")
    # `buyer: o1` is a reference field on a deal; a sale is also an edge o1 -> o2.
    assert ends(every) >= {("d1", "wikilink"), ("d1", "reference")}
    paid = db.get_backlinks("o2", "open", readable_kbs=None, link_origin="all")
    assert ("o1", "relationship") in ends(paid)


def test_a_backlink_out_of_reach_is_not_there(db):
    """Neither its source nor the entry that asserts it may be hidden."""
    for origin in ("wikilink", "all"):
        seen = db.get_backlinks("o1", "open", readable_kbs={"open"}, link_origin=origin)
        assert "s1" not in {r["id"] for r in seen}


def test_an_edge_asserted_out_of_reach_is_not_there(engine, kbs):  # noqa: F811
    """A secret deal between two open orgs: both ends are readable, the fact is not."""
    write(kbs["secret"], "s2", "deal", buyer="open:o2", seller="open:o1")
    engine._svc.sync_index("secret")
    db = engine._db

    def seen(readable):
        back = db.get_backlinks("o1", "open", readable_kbs=readable, link_origin="all")
        out = db.get_outlinks("o2", "open", readable_kbs=readable, link_origin="all")
        graph = db.get_graph_data(readable_kbs=readable, link_origin="all")["edges"]
        around = db.get_graph_data("o1", "open", readable_kbs=readable, link_origin="all")["edges"]
        edges = {(e["source_id"], e["target_id"]) for e in graph}
        near = {(e["source_id"], e["target_id"]) for e in around}
        return [
            "o2" in {r["id"] for r in back},
            "o1" in {r["id"] for r in out},
            ("o2", "o1") in edges,
            ("o2", "o1") in near,
        ]

    assert seen(None) == [True] * 4
    assert seen({"open"}) == [False] * 4


def test_the_graph_and_orphans_take_it_too(db):
    pairs = lambda **kw: {  # noqa: E731
        (e["source_id"], e["target_id"])
        for e in db.get_graph_data(readable_kbs=None, **kw)["edges"]
    }
    assert ("o1", "o2") not in pairs()
    assert ("o1", "o2") in pairs(link_origin="all")
    orphans = lambda **kw: {  # noqa: E731
        r["id"] for r in db.get_orphans("open", readable_kbs=None, **kw)
    }
    assert "o2" in orphans()
    assert "o2" not in orphans(link_origin="all")


def test_an_unknown_origin_is_refused(db):
    with pytest.raises(InvalidParameterError):
        db.get_backlinks("o1", "open", readable_kbs=None, link_origin="reference")


def test_the_command_warns_only_where_the_default_will_change_the_answer(kbs, tmp_path):  # noqa: F811
    """ADR-0056 D19: `all` becomes the default, and who is not affected is not told."""
    import json

    from typer.testing import CliRunner

    from pyrite.cli import app

    env = {"PYRITE_DATA_DIR": str(tmp_path / "data")}
    runner = CliRunner()
    for name in ("open", "secret"):
        assert runner.invoke(app, ["kb", "add", str(kbs[name]), "--name", name], env=env)
    runner.invoke(app, ["index", "sync"], env=env)

    def ask(entry_id, *more):
        got = runner.invoke(app, ["backlinks", entry_id, "-k", "open", *more], env=env)
        assert got.exit_code == 0, got.output
        return json.loads(got.stdout)["total"], got.stderr

    old, said = ask("o1")
    assert "is the default from 0.30" in said
    assert ask("o1", "--origin", "wikilink") == (old, "")
    every, silent = ask("o1", "--origin", "all")
    assert every > old and silent == ""
    assert "Warning" not in ask("d1")[1]
