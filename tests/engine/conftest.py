"""One world for the engine tests: two KBs, one of them out of the peer's reach."""

from __future__ import annotations

import pytest

from pyrite.config import KBConfig
from pyrite.engine import Caller, Session
from pyrite.engine.native import NativeEngine
from pyrite.utils.yaml import dump_yaml
from tests._world import build_world
from tests.protocols import world

READ, WRITE = frozenset({"read"}), frozenset({"read", "write", "claim", "meta-append"})


def write(root, entry_id: str, entry_type: str, body: str = "text", **fields) -> None:
    front = {"id": entry_id, "type": entry_type, "title": f"Title {entry_id}", **fields}
    (root / f"{entry_id}.md").write_text(f"---\n{dump_yaml(front).strip()}\n---\n{body}\n")


@pytest.fixture
def kbs(tmp_path):
    for kb in ("open", "secret"):
        root = tmp_path / kb
        root.mkdir()
        (root / "kb.yaml").write_text(dump_yaml({**world.SCHEMA, "name": kb}))
    o, s = tmp_path / "open", tmp_path / "secret"
    write(o, "d1", "deal", "See [[o1]].", amount=10.5, currency="USD", buyer="o1", seller="o2")
    write(o, "d2", "deal", "Falcon.", amount=1, currency="EUR", signed="2024-06", tags=["x"])
    write(o, "o1", "org", aka=["One"], tags=["x", "y"], importance=8)
    write(o, "o2", "org", "Falcon.")
    write(o, "t1", "task", status="open", priority="high")
    write(s, "s1", "deal", "Falcon [[open:o1]].", amount=900, currency="USD", buyer="open:o1")
    return {"open": o, "secret": s}


@pytest.fixture
def engine(tmp_path, kbs):
    made = build_world(
        tmp_path,
        kbs=[KBConfig(name=n, path=p, kb_type="generic") for n, p in kbs.items()],
        settings={"auto_embed": False},
        rest=False,
    )
    yield NativeEngine(made.config, made.db)
    made.close()


@pytest.fixture
def operator(engine) -> Session:
    return Session(engine, Caller.operator())


@pytest.fixture
def peer(engine) -> Session:
    return Session(engine, Caller(acting="user:peer", grants={"open": READ}))
