"""A rename follows the links this KB indexes, including the source's own text (#684)."""

import inspect
import re
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.exceptions import IndexSyncRecoveryHintError
from pyrite.services.kb_service import KBService
from pyrite.storage import index, repository
from pyrite.storage.repository import KBRepository
from tests._world import build_world


def _entry(key, body="", fields="", kind="note"):
    return f"---\nid: {key}\ntitle: Keep alpha\ntype: {kind}\n{fields}---\n\n{body}"


@pytest.fixture
def kb(tmp_path):
    return KBConfig(name="scratch", shortname="sc", path=tmp_path, kb_type="generic")


@pytest.mark.parametrize(
    ("line", "expected", "count"),
    [
        (
            "[[alpha]] [[scratch:alpha]] [[alpha#H]] [[alpha^blk]] ![[alpha]] [[other:alpha]]",
            "[[gamma]] [[scratch:gamma]] [[gamma#H]] [[gamma^blk]] ![[gamma]] [[other:alpha]]",
            5,
        ),
        (
            "[[alpha|shown]] [[sc:alpha#H|alpha]] ![[scratch:alpha^blk|x]] [[ alpha ]]",
            "[[gamma|shown]] [[sc:gamma#H|alpha]] ![[scratch:gamma^blk|x]] [[ gamma ]]",
            4,
        ),
        (
            "`[[alpha]]` ``![[alpha]]``\n```md\n[[alpha]]\n```\n~~~\n[[alpha]]\n~~~\n[[alpha]]",
            "`[[alpha]]` ``![[alpha]]``\n```md\n[[alpha]]\n```\n~~~\n[[alpha]]\n~~~\n[[gamma]]",
            1,
        ),
    ],
)
def test_only_the_target_changes(kb, line, expected, count):
    (kb.path / "alpha.md").write_text(_entry("alpha"), encoding="utf-8")
    path = kb.path / "beta.md"

    def encoded(body):
        return ("\ufeff" + _entry("beta", body, "# [[alpha]]\n")).replace("\n", "\r\n").encode()

    path.write_bytes(encoded(line))
    repo = KBRepository(kb)
    plan = repo.rename("alpha", "gamma", dry_run=True)
    assert path.read_bytes() == encoded(line)
    result = repo.rename("alpha", "gamma")
    assert path.read_bytes() == encoded(expected)
    assert result["links_rewritten"] == plan["links_rewritten"] == count


def test_self_links_and_literal_ids_are_rewritten_once(kb):
    source = kb.path / "source.md"
    source.write_bytes(_entry("a.2", "[[a.2]] ![[a.2#H]] [[aX2]] [[a.22]]").encode())
    repo = KBRepository(kb)
    plan = repo.rename("a.2", "gamma", dry_run=True)
    assert source.read_bytes().startswith(b"---\nid: a.2\n")
    result = repo.rename("a.2", "gamma")
    assert (
        source.read_bytes() == _entry("gamma", "[[gamma]] ![[gamma#H]] [[aX2]] [[a.22]]").encode()
    )
    assert plan["links_rewritten"] == result["links_rewritten"] == 2


@pytest.mark.parametrize(
    ("fields", "count"),
    [
        (
            "links:\n- target: % # keep\n  relation: cites\n- to: %\n- {kb: other, target: alpha}\n",
            2,
        ),
        ("links: [{target: %, kb: sc}, {kb: scratch, target: %}, %]\n", 3),
        ("links: [{kb: other, to: %}, {kb: other, target: alpha}]\n", 1),
        ("metadata:\n  links:\n  - target: %\n    relation: cites\n", 1),
        ("references: [%, 'scratch:%', 'sc:%', 'other:alpha', 'alpha-2']\n", 3),
        ("summary: '[[%]] and [[sc:%|shown]]' # [[alpha]]\n", 2),
    ],
)
def test_frontmatter_changes_only_the_matching_values(kb, fields, count):
    (kb.path / "alpha.md").write_bytes(_entry("alpha").encode())
    linker = kb.path / "b.md"
    template = _entry("b", "alpha", fields)
    linker.write_bytes(template.replace("%", "alpha").encode())
    repo = KBRepository(kb)
    plan = repo.rename("alpha", "gamma", dry_run=True)
    assert linker.read_bytes() == template.replace("%", "alpha").encode()
    result = repo.rename("alpha", "gamma")
    assert linker.read_bytes() == template.replace("%", "gamma").encode()
    assert result["links_rewritten"] == plan["links_rewritten"] == count


def test_implicit_note_uses_its_object_ref_fields(kb):
    (kb.path / "kb.yaml").write_text(
        "name: scratch\ntypes:\n  note:\n    fields:\n      linked: {type: object-ref}\n",
        encoding="utf-8",
    )
    (kb.path / "a.md").write_bytes(_entry("alpha").encode())
    linker = kb.path / "b.md"
    linker.write_bytes(b"---\nid: b\ntitle: alpha\nlinked: alpha\n---\n")
    result = KBRepository(kb).rename("alpha", "gamma")
    assert linker.read_bytes() == b"---\nid: b\ntitle: alpha\nlinked: gamma\n---\n"
    assert result["links_rewritten"] == 1


def test_index_and_rename_share_the_code_filter(tmp_path, monkeypatch):
    folder = tmp_path / "main"
    folder.mkdir()
    kb = KBConfig(name="main", path=folder, kb_type="generic")
    # Change what the index sees as code. A second parser would still rewrite the example.
    grammar = inspect.getmodule(index._strip_code_regions)
    assert grammar is not None
    monkeypatch.setattr(grammar, "_INLINE_CODE_RE", re.compile(re.escape("[[alpha]]")))
    (kb.path / "a.md").write_bytes(_entry("alpha").encode())
    example = _entry("b", "[[alpha]]")
    linker = kb.path / "b.md"
    linker.write_bytes(example.encode())
    world = build_world(tmp_path, kbs=[kb], rest=False, settings={"auto_embed": False})
    try:
        world.index()
        assert not world.db.get_backlinks("alpha", "main", readable_kbs=None)
        result = KBRepository(kb).rename("alpha", "gamma")
    finally:
        world.close()
    assert linker.read_bytes() == example.encode()
    assert result["links_rewritten"] == 0


def test_index_and_rename_follow_the_same_link_pattern(tmp_path, monkeypatch):
    folder = tmp_path / "main"
    folder.mkdir()
    kb = KBConfig(name="main", path=folder, kb_type="generic")
    # Accept ((id)) instead of [[id]]. A copied pattern would read the other link.
    pattern = re.compile(r"\(\((?:([a-z]+):)?(\w+)(#\w+)?(\^\w+)?\)\)")
    grammar = inspect.getmodule(index._strip_code_regions)
    assert grammar is not None
    monkeypatch.setattr(grammar, "_WIKILINK_RE", pattern)
    (folder / "a.md").write_bytes(_entry("alpha").encode())
    linker = folder / "b.md"
    linker.write_bytes(_entry("b", "((alpha)) [[other]]").encode())
    world = build_world(tmp_path, kbs=[kb], rest=False, settings={"auto_embed": False})
    try:
        world.index()
        assert world.db.get_backlinks("alpha", "main", readable_kbs=None)
        assert not world.db.get_backlinks("other", "main", readable_kbs=None)
        result = KBRepository(kb).rename("alpha", "gamma")
        assert linker.read_bytes() == _entry("b", "((gamma)) [[other]]").encode()
        assert result["links_rewritten"] == 1
    finally:
        world.close()


@pytest.mark.parametrize(
    "fields",
    [
        "color: [broken\n",
        "color: red\ncolor: blue\n",
        "color: red\ncolor: blue\nwhen: 2020-02-31\n",
    ],
)
def test_unreadable_frontmatter_with_an_unrelated_id_is_left_alone(kb, fields):
    (kb.path / "a.md").write_bytes(_entry("a").encode())
    unrelated = kb.path / "bad.md"
    before = _entry("bad", "plain text", fields).encode()
    unrelated.write_bytes(before)
    linker = kb.path / "b.md"
    linker.write_bytes(_entry("b", "[[a#H]]").encode())
    repo = KBRepository(kb)
    for dry_run in (True, False):
        result = repo.rename("a", "gamma", dry_run=dry_run)
        assert not result["files_partial"] and not result["files_skipped"]
        assert unrelated.read_bytes() == before
        assert linker.read_bytes() == _entry("b", "[[a#H]]" if dry_run else "[[gamma#H]]").encode()


def test_a_changed_linker_is_replanned_with_the_same_grammar(kb, monkeypatch):
    (kb.path / "a.md").write_bytes(_entry("alpha").encode())
    linker = kb.path / "b.md"
    linker.write_bytes(_entry("b", "[[alpha]]").encode())
    publish = repository.publish_entry_text
    concurrent = _entry("b", "new [[sc:alpha#H]] and `[[alpha]]`", "references: [alpha]\n")

    def edit_first(path, text, **kw):
        if path == linker and linker.read_bytes() != concurrent.encode():
            linker.write_bytes(concurrent.encode())
        return publish(path, text, **kw)

    monkeypatch.setattr(repository, "publish_entry_text", edit_first)
    result = KBRepository(kb).rename("alpha", "gamma")
    assert (
        linker.read_bytes()
        == _entry("b", "new [[sc:gamma#H]] and `[[alpha]]`", "references: [gamma]\n").encode()
    )
    assert result["links_rewritten"] == 2


def test_the_new_id_resolving_does_not_prove_the_linkers_synced(tmp_path):
    folder = tmp_path / "kb"
    folder.mkdir()
    (folder / "a.md").write_bytes(_entry("alpha").encode())
    linker = folder / "b.md"
    linker.write_bytes(_entry("b", "[[alpha]]").encode())
    kb = KBConfig(name="scratch", path=folder, kb_type="generic")
    world = build_world(tmp_path, kbs=[kb], rest=False, settings={"auto_embed": False})
    try:
        world.index()
        service = KBService(world.config, world.db)
        sync = service._index_mgr.sync_incremental

        def restore_link_before_sync(name):
            linker.write_bytes(_entry("b", "concurrent [[alpha]]").encode())
            return sync(name)

        service._index_mgr.sync_incremental = restore_link_before_sync
        with pytest.raises(IndexSyncRecoveryHintError, match="still has links"):
            service.rename_entry("alpha", "gamma", "scratch")
        assert world.db.get_entry("gamma", "scratch")
        assert linker.read_bytes() == _entry("b", "concurrent [[alpha]]").encode()
    finally:
        world.close()


@pytest.mark.parametrize(
    "fields",
    [
        "links:\n- target: &shared alpha\ncopy: *shared\n",
        "links:\n- target: alpha\n  target: beta\n",
    ],
)
def test_a_refused_structured_target_is_reported(kb, fields):
    (kb.path / "a.md").write_bytes(_entry("alpha").encode())
    bad = _entry("b", "[[alpha#H]]", fields)
    linker = kb.path / "b.md"
    linker.write_bytes(bad.encode())
    repo = KBRepository(kb)
    plan = repo.rename("alpha", "gamma", dry_run=True)
    result = repo.rename("alpha", "gamma")
    assert [f["path"] for f in result["files_partial"]] == ["b.md"]
    assert result["files_partial"] == plan["files_partial"]
    assert result["links_rewritten"] == plan["links_rewritten"] == 1
    assert linker.read_bytes() == bad.replace("[[alpha#H]]", "[[gamma#H]]").encode()


def test_renamed_links_and_object_refs_resolve_in_the_index(tmp_path: Path):
    main = tmp_path / "main"
    other = tmp_path / "other"
    for folder in (main, other):
        folder.mkdir()
        (folder / "kb.yaml").write_text(
            f"name: {folder.name}\ntypes:\n  finding:\n    fields:\n      hubs: {{type: object-ref}}\n"
            "  relation:\n    edge_type: true\n    endpoints:\n"
            "      source: {field: from_ref, accepts: [note]}\n"
            "      target: {field: to_ref, accepts: [note]}\n",
            encoding="utf-8",
        )
        (folder / "a.md").write_bytes(_entry("alpha").encode())
    template = _entry(
        "b",
        "[[m:%#H]] ![[%^blk]] [[other:alpha]] [file](a.md)",
        "hubs: [%, '[[ m:% ]]', 'oth:alpha']\nreferences: [main:%, 'other:alpha']\n",
        "finding",
    )
    edge = main / "edge.md"
    edge_template = _entry("edge", "", "from_ref: m:%\nto_ref: oth:alpha\n", "relation")
    edge.write_bytes(edge_template.replace("%", "alpha").encode())
    linker = main / "b.md"
    linker.write_bytes(template.replace("%", "alpha").encode())
    distant = other / "remote.md"
    distant.write_bytes(_entry("remote", "[[main:alpha]]").encode())
    kbs = [
        KBConfig(name="main", path=main, shortname="m", kb_type="generic"),
        KBConfig(name="other", path=other, shortname="oth", kb_type="generic"),
    ]
    world = build_world(tmp_path, kbs=kbs, rest=False, settings={"auto_embed": False})
    try:
        db = world.db
        index.IndexManager(db, world.config).index_all()
        assert db.get_refs_to("alpha", "main")
        result = KBService(world.config, db).rename_entry("alpha", "gamma", "main")
        assert linker.read_bytes() == template.replace("%", "gamma").encode()
        assert distant.read_bytes() == _entry("remote", "[[main:alpha]]").encode()
        assert edge.read_bytes() == edge_template.replace("%", "gamma").encode()
        assert {r["id"] for r in db.get_edges_by_endpoint("gamma", "main")} == {"edge"}
        assert {r["id"] for r in db.get_edges_by_endpoint("alpha", "other")} == {"edge"}
        assert result["links_rewritten"] == 6
        assert result["index_verified"]
        assert not db.get_backlinks("alpha", "main", readable_kbs={"main"})
        assert not db.get_refs_to("alpha", "main")
        assert {r["id"] for r in db.get_refs_to("gamma", "main")} == {"b"}
        assert {r["id"] for r in db.get_refs_to("alpha", "other")} == {"b"}
        assert {r["id"] for r in db.get_backlinks("gamma", "main", readable_kbs={"main"})} == {"b"}
    finally:
        world.close()
