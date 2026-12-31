"""Pyrite's own CLI commands, their bodies unchanged, on the engine interface alone.

`PYRITE_ENGINE=native` gives a command a service that knows only a `Session` and
a database that refuses every call. Each command runs twice on equal KBs, and
what it prints and leaves on disk is compared.
"""

from __future__ import annotations

import json
import re

import pytest

from pyrite.config import KBConfig
from pyrite.engine.surface import VARIABLE, EngineService, absent
from tests._world import build_world

KB = """name: k
types:
  paper:
    fields:
      stage: {type: select, options: [draft, sent], default: draft}
      pages: {type: number, required: true}
"""

#: A link row says one thing more on the line: the word the source wrote.
MORE = {"forward_relation"}

SCRIPT = [
    "create -k k -t paper --title One -b gardens -f pages=3 --tags green,plants",
    "create -k k -t paper --title Two -b see_[[one]]_gardens -f pages=9 --link one:related_to",
    "create -k k -t paper --title Three -b x",
    "create -k k -t paper --title One -b again -f pages=1",
    "create -k k -t nosuch --title Four -b x",
    "get one -k k --format json",
    "get two -k k --format json",
    "get none -k k --format json",
    "list-entries -k k --sort-by title --sort-order asc",
    "list-entries -k k --where pages>5 --fields id,title",
    "list-entries -k k --agg count(*)",
    "search gardens -k k --agg count(*)",
    "search gardens -k k --agg count(*) --type paper --mode keyword",
    "list-entries -k k --where stage~x",
    "search gardens -k k --mode keyword",
    "search gardens -k k --mode keyword --where pages>5",
    "tags -k k",
    "backlinks one -k k",
    "timeline -k k",
    "recent -k k",
    "orient",
    "orient -k k",
    "orient -k k --detail brief --recent 1",
    "update one -k k -f stage=sent",
    "update one -k k -f stage=lost",
    "update one -k k --append tags=new",
    "update one -k k --unset stage",
    "link one two -k k -r related_to",
    "link one two -k k -r related_to",
    "link one two -k k -r related",
    "link one two -k k -r cites_nothing_declared",
    "link one two -k k -r cites_nothing_declared",
    "link one nowhere -k k -r related_to",
    "link one nowhere -k k -r related_to --allow-dangling",
    "link one nowhere -k k -r related_to",
    "link two one -k k --target-kb j -r related_to",
    "create -k j -t paper --title One -b see_[[k:one]]_ -f pages=1",
    "link two one -k k -r wikilink",
    "rename two deux -k k --format json",
    "delete one -k k --force --format json",
    "delete one -k k --force --format json",
]


def plain(value, root):
    if isinstance(value, dict):
        return {k: plain(v, root) for k, v in value.items() if k not in MORE}
    if isinstance(value, list):
        return [plain(v, root) for v in value]
    if isinstance(value, str):
        value = value.replace(str(root), "ROOT")
        return re.sub(r"^20\d\d-\d\d-\d\dT[\d:.+Z]+$", "TIME", value)
    return value


def played(tmp_path, monkeypatch, engine):
    base = tmp_path / (engine or "services")
    root, other = base / "k", base / "j"
    for at in (root, other):
        at.mkdir(parents=True)
        (at / "kb.yaml").write_text(KB.replace("name: k", f"name: {at.name}"))
    (root / "also.md").symlink_to("one.md")
    kbs = [KBConfig(name=at.name, path=at, kb_type="generic") for at in (root, other)]
    world = build_world(base, kbs=kbs, settings={"auto_embed": False}, rest=False)
    if engine:
        monkeypatch.setenv(VARIABLE, engine)
    else:
        monkeypatch.delenv(VARIABLE, raising=False)
    said = []
    try:
        for line in SCRIPT:
            args = [a.replace("_[[", " [[").replace("]]_", "]] ") for a in line.split(" ")]
            done = world.cli(*args)
            printed, _ = json.JSONDecoder().raw_decode(done.output[done.output.index("{") :])
            said.append((line, done.exit_code, plain(printed, root)))
    finally:
        world.close()
    left = [p for p in base.rglob("*.md") if p.is_file()]
    return said, {p.relative_to(base).as_posix(): p.read_bytes() for p in left}


def test_every_core_command_says_the_same_and_writes_the_same_bytes(tmp_path, monkeypatch):
    services, files = played(tmp_path, monkeypatch, None)
    line, line_files = played(tmp_path, monkeypatch, "native")
    for one, two in zip(services, line, strict=True):
        assert one == two
    assert files == line_files
    assert {code for _, code, _ in services} == {0, 1}
    said = json.dumps(services)
    for word in ('"locked": false', "UNDECLARED_RELATION", '"links_left": [{', '"created": false'):
        assert word in said, word
    assert {"id": "one", "kb_name": "j", "relation": "wikilink"} in services[-2][2]["inbound_links"]


@pytest.mark.parametrize(
    "args",
    [
        ["tags", "-k", "k", "--prefix", "a"],
        ["search", "x", "-k", "k", "--from", "2020-01-01", "--format", "json"],
        # These two write files themselves and are not on the line: refused before they do.
        ["ids", "pin", "-k", "k"],
        ["kb", "meta", "move", "-k", "k", "--no-commit"],
    ],
)
def test_what_the_interface_has_no_word_for_is_refused_by_name(tmp_path, monkeypatch, args):
    root = tmp_path / "k"
    root.mkdir()
    (root / "kb.yaml").write_text(KB)
    note = b"---\ntype: note\ntitle: A\nupdated_at: '2026-01-02'\n---\n\nx\n"
    (root / "a.md").write_bytes(note)
    kbs = [KBConfig(name="k", path=root, kb_type="generic")]
    world = build_world(tmp_path, kbs=kbs, settings={"auto_embed": False}, rest=False)
    monkeypatch.setenv(VARIABLE, "native")
    try:
        done = world.cli(*args)
        assert done.exit_code == 1
        assert "engine interface has no operation" in " ".join(
            (done.output + str(done.exception)).split()
        )
        assert "INTERNAL_ERROR" not in done.output
        if args[:2] in (["tags", "-k"], ["search", "x"]):
            assert json.loads(done.stdout.splitlines()[0])["error_code"] == "ENGINE_UNSUPPORTED"
        assert (root / "a.md").read_bytes() == note
    finally:
        world.close()


@pytest.mark.parametrize(
    "asked",
    ["search gardens --mode keyword", "list-entries", "tags", "timeline", "recent", "get a"],
)
def test_a_kb_only_the_registry_knows_is_read_when_no_kb_is_named(tmp_path, monkeypatch, asked):
    """`kb add` writes the registry and not config.yaml. Found by following the
    report's own instructions: a search answered that there was nothing."""
    root = tmp_path / "k"
    root.mkdir()
    (root / "kb.yaml").write_text(KB)
    (root / "a.md").write_text(
        "---\nid: a\ntype: event\ntitle: A\ndate: 2024-01-02\ntags: [t]\n---\n\ngardens\n"
    )
    world = build_world(tmp_path, kbs=[], settings={"auto_embed": False}, rest=False)
    try:
        monkeypatch.delenv(VARIABLE, raising=False)
        for line in (["kb", "add", str(root), "--name", "k"], ["index", "sync", "--no-embed"]):
            assert world.cli(*line).exit_code == 0
        services = world.cli(*asked.split())
        monkeypatch.setenv(VARIABLE, "native")
        line = world.cli(*asked.split())
    finally:
        world.close()
    said = [plain(json.loads(done.stdout), root) for done in (services, line)]
    assert said[0] == said[1]
    assert '"a"' in json.dumps(said[0]) or '"t"' in json.dumps(said[0])


def test_an_engine_without_derived_edges_still_answers_backlinks(tmp_path, monkeypatch):
    """The word about the coming default asks for every edge. An engine that
    refuses that question has not refused the one the caller asked."""
    root = tmp_path / "k"
    root.mkdir()
    (root / "kb.yaml").write_text(KB)
    for name, body in (("a", "x"), ("b", "see [[a]]")):
        (root / f"{name}.md").write_text(
            f"---\nid: {name}\ntype: note\ntitle: {name}\n---\n{body}\n"
        )
    asked = EngineService.get_backlinks

    def without(self, *args, link_origin="wikilink", **more):
        if link_origin == "all":
            raise absent("all")
        return asked(self, *args, link_origin=link_origin, **more)

    monkeypatch.setattr(EngineService, "get_backlinks", without)
    monkeypatch.setenv(VARIABLE, "native")
    kbs = [KBConfig(name="k", path=root, kb_type="generic")]
    world = build_world(tmp_path, kbs=kbs, settings={"auto_embed": False}, rest=False)
    try:
        done = world.cli("backlinks", "a", "-k", "k")
    finally:
        world.close()
    assert [e["id"] for e in json.loads(done.stdout)["entries"]] == ["b"], done.output
