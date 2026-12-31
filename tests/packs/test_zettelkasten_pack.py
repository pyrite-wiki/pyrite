"""zettelkasten as files only (`packs/zettelkasten`), against the Python extension.

Every world here is made twice: once with the extension's classes, once from the
pack with no zettelkasten plugin registered at all. ADR-0056's ticket asks that
the two agree on the rows they index, on what they refuse, and on every report.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.engine import Caller, Session
from pyrite.engine.native import NativeEngine
from pyrite.plugins import registry as registry_module
from pyrite.plugins.registry import PluginRegistry
from pyrite.utils.yaml import dump_yaml, load_yaml_file
from tests._world import build_world

zettelkasten = pytest.importorskip("pyrite_zettelkasten")

PACK = Path(__file__).parents[2] / "packs" / "zettelkasten"


@pytest.fixture(params=["classes", "pack"])
def world(request, tmp_path, monkeypatch):
    with World(request.param, tmp_path, monkeypatch) as made:
        yield made


class World:
    def __init__(self, kind, tmp_path, monkeypatch):
        plugins = PluginRegistry()
        plugins._discovered = True
        root = tmp_path / kind / "notes"
        if kind == "classes":
            from pyrite_zettelkasten.plugin import ZettelkastenPlugin
            from pyrite_zettelkasten.preset import ZETTELKASTEN_PRESET

            plugins.register(ZettelkastenPlugin())
            root.mkdir(parents=True)
            preset = {**ZETTELKASTEN_PRESET, "name": "notes", "kb_type": "zettelkasten"}
            (root / "kb.yaml").write_text(dump_yaml(preset))
        else:
            shutil.copytree(PACK, root)  # "installs by copy"
        monkeypatch.setattr(registry_module, "_registry", plugins)
        self.kind = kind
        self.world = build_world(
            tmp_path / kind,
            kbs=[KBConfig(name="notes", path=root, kb_type="generic")]
            if kind == "pack"
            else [KBConfig(name="notes", path=root, kb_type="zettelkasten")],
            settings={"auto_embed": False},
            rest=False,
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.world.close()

    def cli(self, *args):
        return self.world.cli(*args)

    def data(self, *args):
        done = self.cli(*args)
        assert done.exit_code == 0, done.output
        return json.loads(done.stdout)

    def create(self, entry_id, entry_type, *fields, links=()):
        args = ["create", "-k", "notes", "-t", entry_type, "--title", entry_id]
        args += ["-b", "text"]
        for item in fields:
            args += ["-f", item]
        for target in links:
            args += ["-l", target]
        return self.cli(*args)


def ids(answer, key="entries"):
    return {e["id"] for e in answer[key] if e.get("entry_type") != "collection"}


# -- the extension's validator tests, through the CLI ------------------------

#: From extensions/zettelkasten/tests/test_zettelkasten.py, TestValidators.
CASES = [
    ("fleeting needs a stage", "zettel", ["zettel_type=fleeting"], False),
    ("the default kind is fleeting", "zettel", [], False),
    ("with a stage", "zettel", ["zettel_type=fleeting", "processing_stage=capture"], True),
    ("literature needs its source", "literature_note", ["author=Ann"], False),
    ("literature with a source", "literature_note", ["source_work=A Book"], True),
    ("a permanent note may have no links", "zettel", ["zettel_type=permanent"], True),
    ("a hub with no links", "zettel", ["zettel_type=hub"], False),
    ("no such kind", "zettel", ["zettel_type=wrong", "processing_stage=capture"], False),
    ("no such maturity", "zettel", ["maturity=old", "processing_stage=capture"], False),
    ("no such stage", "zettel", ["processing_stage=sleep"], False),
    ("a type the KB does not declare", "note", [], False),
]


@pytest.mark.parametrize(("case", "entry_type", "fields", "accepted"), CASES)
def test_what_is_refused(world, case, entry_type, fields, accepted):
    done = world.create("x", entry_type, *fields)
    assert (done.exit_code == 0) == accepted, (world.kind, case, done.output)


# -- rows ---------------------------------------------------------------------

FILES = {
    "a": {"type": "zettel", "zettel_type": "fleeting", "processing_stage": "capture"},
    "b": {"type": "zettel", "zettel_type": "fleeting", "processing_stage": "connect"},
    "c": {
        "type": "zettel",
        "zettel_type": "permanent",
        "maturity": "evergreen",
        "source_ref": "A Book, p. 3",
        "tags": ["garden"],
        "links": [{"target": "a", "relation": "elaborates"}],
    },
    "d": {
        "type": "literature_note",
        "source_work": "A Book",
        "author": "Ann",
        "page_refs": ["3", "4-7"],
    },
    "bare": {"type": "zettel"},
    "lone": {"type": "zettel", "maturity": "sapling", "zettel_type": "permanent"},
}


def fill(world):
    root = world.world.kb_path("notes")
    for entry_id, front in FILES.items():
        text = dump_yaml({"id": entry_id, "title": entry_id.upper(), **front})
        (root / f"{entry_id}.md").write_text(f"---\n{text.strip()}\n---\n\nSome text.\n")
    world.world.index()


#: What a file leaves out. The class puts its default in the row, so a query
#: sees it; a default declared in kb.yaml is written by `create` and is not
#: seen for a file that leaves the field out.
DEFAULTS = {"zettel": {"zettel_type": "fleeting", "maturity": "seed"}}


TIMED = {"indexed_at", "file_mtime_ns", "file_path", "file", "created_at", "updated_at", "rowid"}


def with_defaults(row, values):
    for name, default in DEFAULTS.get(row["entry_type"], {}).items():
        if values.get(name) is None:
            values[name] = default


def rows(world):
    """The index's own rows, then the engine's record of each, then the links."""
    fill(world)
    session = Session(NativeEngine(world.world.config, world.world.db), Caller.operator())
    stored, records = {}, {}
    for raw in world.world.db.execute_sql("SELECT * FROM entry WHERE entry_type <> 'collection'"):
        row = {k: v for k, v in dict(raw).items() if k not in TIMED}
        row["metadata"] = json.loads(row["metadata"] or "{}")
        with_defaults(row, row["metadata"])
        stored[row["id"]] = row
        record = session.call("entry.get", kb="notes", id=row["id"])["entry"]
        records[row["id"]] = {k: v for k, v in record.items() if k != "native"}
    links = world.world.db.execute_sql(
        "SELECT source_id, target_id, relation, inverse_relation FROM link ORDER BY 1, 2"
    )
    return stored, records, [tuple(dict(r).values()) for r in links]


def apart(one, two):
    """Each value that differs, by entry and key."""
    assert one.keys() == two.keys()
    return {
        (entry_id, key): (row.get(key), two[entry_id].get(key))
        for entry_id, row in one.items()
        for key in row.keys() | two[entry_id].keys()
        if row.get(key) != two[entry_id].get(key)
    }


def test_the_rows_are_the_same_but_for_declared_defaults(tmp_path, monkeypatch):
    with World("classes", tmp_path, monkeypatch) as one:
        classes, class_records, class_links = rows(one)
    with World("pack", tmp_path, monkeypatch) as two:
        pack, pack_records, pack_links = rows(two)
    assert apart(classes, pack) == {}
    assert apart(class_records, pack_records) == {}
    # `pyrite get` prints a class's fields at the top and a pack's under
    # `metadata`: the record above is one shape for both.
    # The stored inverse comes from core and the plugins, never from kb.yaml.
    assert class_links == [("c", "a", "elaborates", "elaborated_by")]
    assert pack_links == [("c", "a", "elaborates", "related_to")]


def listed(output):
    """The first column of a printed table."""
    return set(re.findall(r"^│ (\S+)", output, re.M))


def test_the_reports_as_saved_views_and_clauses(tmp_path, monkeypatch):
    with World("classes", tmp_path, monkeypatch) as one:
        fill(one)
        inbox = listed(one.cli("zettel", "inbox").output)
        maturity = one.cli("zettel", "maturity").output
    with World("pack", tmp_path, monkeypatch) as two:
        fill(two)
        # `bare` leaves its kind out: see DEFAULTS.
        assert ids(two.data("collections", "entries", "inbox", "-k", "notes")) == inbox - {"bare"}
        by = ["-k", "notes", "-t", "zettel", "--agg", "count(*) by maturity"]
        counts = {g["key"]["maturity"]: g["value"] for g in two.data("list-entries", *by)["groups"]}
        counts["seed"] = counts.get("seed", 0) + counts.pop(None)
        for level, count in counts.items():
            assert re.search(rf"{level}\s+\S\s+{count}\s", maturity), (level, count, maturity)


def test_a_new_note_through_the_ordinary_create(tmp_path, monkeypatch):
    """`zettel new` is `create` with two defaults."""
    with World("pack", tmp_path, monkeypatch) as two:
        assert two.create("n", "zettel", "processing_stage=capture").exit_code == 0
        assert (two.world.kb_path("notes") / "zettels" / "n.md").exists()
        assert ids(two.data("collections", "entries", "inbox", "-k", "notes")) == {"n"}


def test_the_pack_knows_its_own_relations(tmp_path, monkeypatch):
    with World("pack", tmp_path, monkeypatch) as two:
        fill(two)
        linked = two.data("link", "d", "a", "-k", "notes", "-r", "elaborates")
        assert "warnings" not in linked
        found = two.data(
            "list-entries",
            "-k",
            "notes",
            "--where",
            "connective.linked_from(c, relation=elaborates)",
        )
        assert ids(found) == {"a"}


def test_the_pack_is_only_files():
    assert {p.suffix for p in PACK.rglob("*") if p.is_file()} <= {".md", ".yaml"}
    assert load_yaml_file(PACK / "kb.yaml")["types"].keys() == {
        "zettel",
        "literature_note",
        "collection",
    }
