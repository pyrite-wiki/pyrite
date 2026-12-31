"""`pyrite links qualify` writes the KB prefix a bare link needs, and nothing else (#2607).

The property (ADR-0049 section 4, Q2): a bare link means the host KB. Where the
host does not hold the target and exactly one other readable KB does,
``--apply`` makes the link resolve there; every other byte of every file is as
it was, and every link left alone is reported with its reason.

Medium tests: hand-written files, a real ``config.yaml`` and index
(``cli_world``), real git, driven through the CLI. Expected bytes are written
by hand, never computed with the module's own grammar.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.storage import index

HOST_YAML = (
    "name: a\n"
    "types:\n"
    "  note:\n"
    "    fields:\n"
    "      owner: {type: object-ref}\n"
    "      peers: {type: list}\n"
    "  tie:\n"
    "    edge_type: true\n"
    "    endpoints:\n"
    "      source: {field: from_entry, accepts: [note]}\n"
    "      target: {field: to_entry, accepts: [note]}\n"
)


def entry(key: str | None, body: str = "", fields: str = "", kind: str = "note") -> str:
    ident = f"id: {key}\n" if key else ""
    return f"---\n{ident}type: {kind}\ntitle: T {key}\n{fields}---\n\n{body}\n"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, timeout=60
    ).stdout.decode()


def commit_all(root: Path) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "fixtures")


@pytest.fixture
def make(tmp_path, cli_world):
    """``make({"a/host.md": text, ...})``: the KBs named by the first path
    part, on disk, in config.yaml and in the index. KB ``a`` is under git."""

    def _make(files, *, short=(), read_only=(), in_git=True):
        root = tmp_path / "kbs"
        names = list(dict.fromkeys(["a", "kbb", *(rel.split("/")[0] for rel in files)]))
        for name in names:
            (root / name).mkdir(parents=True)
        (root / "a" / "kb.yaml").write_text(HOST_YAML)
        for rel, text in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())
        if in_git:
            git(root / "a", "init", "-q")
            git(root / "a", "config", "user.email", "t@example.com")
            git(root / "a", "config", "user.name", "t")
            git(root / "a", "config", "core.autocrlf", "false")
            commit_all(root / "a")
        short = dict(short)
        world = cli_world(
            kbs=[
                KBConfig(
                    name=n,
                    path=root / n,
                    kb_type="generic",
                    shortname=short.get(n),
                    read_only=n in read_only,
                )
                for n in names
            ],
            settings={"auto_embed": False},
        )
        world.kbs = root
        return world

    return _make


def run(world, *args, code=0):
    result = world.cli("links", "qualify", "-k", "a", *args)
    assert result.exit_code == code, result.output
    return json.loads(result.stdout)


def left(answer) -> list[tuple[str, str]]:
    return [(row["from"], row["reason"]) for f in answer["files"] for row in f["left"]]


def changed(answer) -> list[tuple[str, str]]:
    return [(row["from"], row["to"]) for f in answer["files"] for row in f["changed"]]


def tree(root: Path) -> dict[str, tuple[int, bytes]]:
    return {
        str(p.relative_to(root)): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else b"")
        for p in sorted(root.rglob("*"))
    }


def missing(world) -> set[str]:
    out = json.loads(world.cli("links", "check", "-k", "a").stdout)
    return {row["target_id"] for row in out["targets"]}


# (frontmatter fields, body) before and after. `foo` is held by kbb alone, `here` by a.
SHAPES = {
    "bare": ("", "x [[foo]] y", "", "x [[kbb:foo]] y"),
    "display": ("", "[[foo|shown foo]]", "", "[[kbb:foo|shown foo]]"),
    "heading": ("", "[[foo#H|x]]", "", "[[kbb:foo#H|x]]"),
    "block": ("", "[[foo^b1]]", "", "[[kbb:foo^b1]]"),
    "embed": ("", "![[foo]] ![[foo#H]]", "", "![[kbb:foo]] ![[kbb:foo#H]]"),
    "spaced": ("", "[[ foo ]]", "", "[[kbb: foo ]]"),  # the grammar reads no prefix after a space
    "twice": ("", "[[foo]] [[here]] [[foo]]", "", "[[kbb:foo]] [[here]] [[kbb:foo]]"),
    "links-item": (
        "links:\n- target: foo # why\n  relation: cites\n\n# next\n- target: here\n",
        "",
        "links:\n- target: foo # why\n  relation: cites\n  kb: kbb\n\n# next\n- target: here\n",
        "",
    ),
    "links-flow": (
        "links: [{target: foo, relation: cites}]\n",
        "",
        "links: [{target: foo, relation: cites, kb: kbb}]\n",
        "",
    ),
    "references": (
        "references: [here, foo, 'foo'] # r\n",
        "",
        "references: [here, kbb:foo, 'kbb:foo'] # r\n",
        "",
    ),
    "object-ref": ("owner: foo # o\n", "", "owner: kbb:foo # o\n", ""),
    "object-ref-brackets": ("owner: '[[foo]]'\n", "", "owner: '[[kbb:foo]]'\n", ""),
    "object-ref-list": ("owner:\n- here\n- foo\n", "", "owner:\n- here\n- kbb:foo\n", ""),
    "metadata": (  # the index reads links and references there, no object-ref
        "metadata:\n  owner: foo\n  references: [foo]\n  links:\n  - target: foo\nowner: foo\n",
        "",
        "metadata:\n  owner: foo\n  references: [kbb:foo]\n  links:\n  - target: foo\n"
        "    kb: kbb\nowner: kbb:foo\n",
        "",
    ),
    "all": (
        "owner: foo\nreferences:\n- foo\n",
        "[[foo]]",
        "owner: kbb:foo\nreferences:\n- kbb:foo\n",
        "[[kbb:foo]]",
    ),
}


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("shape", SHAPES)
def test_each_shape_gains_its_prefix_and_no_other_byte(make, shape, eol):
    fields, body, new_fields, new_body = SHAPES[shape]
    # The index reads none of these, or reads them as another KB's.
    inert = (
        "\n\n`[[foo]]` ``![[foo]]``\n```md\n[[foo]]\n```\n~~~\n![[foo]]\n~~~\n"
        "![[foo.png]] [f](foo.png) [[kbb:foo]] [[x/foo]] foo"
    )
    before = "\ufeff" + entry("host", body + inert, "# [[foo]]\n" + fields)
    after = "\ufeff" + entry("host", new_body + inert, "# [[foo]]\n" + new_fields)
    other = entry("here", "nothing").encode()
    world = make(
        {
            "a/host.md": before.replace("\n", eol).encode(),
            "a/here.md": other,
            "kbb/foo.md": entry("foo"),
        }
    )
    host = world.kbs / "a" / "host.md"
    assert "foo" in missing(world) or shape.startswith("object")

    plan = run(world)
    assert host.read_bytes() == before.replace("\n", eol).encode()
    done = run(world, "--apply")
    assert host.read_bytes() == after.replace("\n", eol).encode()
    assert (world.kbs / "a" / "here.md").read_bytes() == other
    assert changed(plan) == changed(done) != []
    assert "foo" not in missing(world)

    head = git(world.kbs / "a", "rev-parse", "HEAD")
    again = run(world, "--apply")
    assert (again["links_changed"], again["links_left"], again["commit"]) == (0, 0, None)
    assert git(world.kbs / "a", "rev-parse", "HEAD") == head


def test_object_ref_and_endpoint_rows_name_the_other_kb(make):
    """The value stays text, the entry still validates, and the index's typed rows follow."""
    world = make(
        {
            "a/host.md": entry("host", fields="owner: foo\n"),
            "a/tie.md": entry("tie", fields="from_entry: foo\nto_entry: host\n", kind="tie"),
            "kbb/foo.md": entry("foo"),
        }
    )
    run(world, "--apply")
    assert b"from_entry: kbb:foo\nto_entry: host\n" in (world.kbs / "a/tie.md").read_bytes()
    refs = world.db.execute_sql("SELECT target_id, target_kb FROM entry_ref", {})
    ends = world.db.execute_sql("SELECT endpoint_id, endpoint_kb FROM edge_endpoint", {})
    assert [tuple(r.values()) for r in refs] == [("foo", "kbb")]
    assert sorted(tuple(r.values()) for r in ends) == [("foo", "kbb"), ("host", "a")]
    checked = world.cli("qa", "validate", "-k", "a")
    assert "owner" not in checked.output


def test_a_collection_files_links_are_qualified(make):
    text = "id: col\ntitle: C\nbody: |\n  See [[foo]] and [[foo|f]].\nlinks:\n- target: foo\n"
    world = make({"a/sub/__collection.yaml": text, "kbb/foo.md": entry("foo")})
    run(world, "--apply")
    assert (world.kbs / "a/sub/__collection.yaml").read_text() == (
        "id: col\ntitle: C\nbody: |\n  See [[kbb:foo]] and [[kbb:foo|f]].\n"
        "links:\n- target: foo\n  kb: kbb\n"
    )
    assert missing(world) == set()


def test_the_dry_run_prints_the_plan_and_writes_nothing_anywhere(make, tmp_path):
    world = make(
        {
            "a/host.md": entry("host", "[[foo#H|x]] [[nope]]", "links:\n- target: foo\n"),
            "kbb/foo.md": entry("foo"),
        }
    )
    world.db.close()
    before = tree(tmp_path)
    answer = run(world, code=3)
    text = world.cli("links", "qualify", "-k", "a", "--format", "text")
    assert tree(tmp_path) == before

    assert answer["dry_run"] is True and answer["commit"] is None
    [row] = answer["files"]
    assert row["path"] == "host.md"
    assert ("[[foo#H|x]]", "[[kbb:foo#H|x]]") in changed(answer)
    assert ("foo", "kbb:foo") in changed(answer)
    assert left(answer) == [("[[nope]]", "missing_everywhere")]
    assert text.exit_code == 3
    for part in ("host.md", "[[foo#H|x]]", "[[kbb:foo#H|x]]", "[[nope]]", "missing_everywhere"):
        assert part in text.output


def test_the_dry_run_creates_no_index_or_config(make, tmp_path):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    world.db.close()
    for path in tmp_path.rglob("index.db*"):
        path.unlink()
    before = tree(tmp_path)
    assert run(world)["links_changed"] == 1
    assert tree(tmp_path) == before


def test_a_kb_registered_with_kb_add_is_seen_by_the_dry_run(make, tmp_path):
    world = make({"a/host.md": entry("host", "[[far]]")})
    extra = tmp_path / "far-kb"
    extra.mkdir()
    (extra / "far.md").write_text(entry("far"))
    added = world.cli("kb", "add", str(extra), "--name", "far-kb")
    assert added.exit_code == 0, added.output
    world.db.close()
    assert changed(run(world)) == [("[[far]]", "[[far-kb:far]]")]
    assert changed(run(world, "--apply")) == [("[[far]]", "[[far-kb:far]]")]


# --- what is left ------------------------------------------------------------


def test_links_that_would_be_a_guess_are_left_with_the_reason(make):
    body = "[[two]] [[none]] [[foo]] [[Foo]] [[idless]]"
    world = make(
        {
            "a/host.md": entry("host", body),
            "kbb/foo.md": entry("foo"),
            "kbb/two.md": entry("two"),
            "kbc/two.md": entry("two"),
            "kbb/idless.md": "---\ntype: note\ntitle: idless\n---\n\nx\n",
        }
    )
    answer = run(world, "--apply", code=3)
    assert left(answer) == [
        ("[[two]]", "ambiguous"),
        ("[[none]]", "missing_everywhere"),
        ("[[Foo]]", "missing_everywhere"),
        ("[[idless]]", "target_not_pinned"),
    ]
    rows = answer["files"][0]["left"]
    assert rows[0]["kbs"] == ["kbb", "kbc"]
    assert "pyrite ids pin -k kbb" in rows[3]["detail"]
    assert (world.kbs / "a/host.md").read_text() == entry(
        "host", "[[two]] [[none]] [[kbb:foo]] [[Foo]] [[idless]]"
    )
    # Only links left: nothing to write, and still 3, never 1.
    head = git(world.kbs / "a", "rev-parse", "HEAD")
    assert run(world, "--apply", code=3)["commit"] is None
    assert git(world.kbs / "a", "rev-parse", "HEAD") == head

    pinned = world.cli("ids", "pin", "-k", "kbb")
    assert pinned.exit_code == 0, pinned.output
    assert ("[[idless]]", "[[kbb:idless]]") in changed(run(world, code=3))


@pytest.mark.parametrize("name", ["My_KB", "http-notes"])
def test_a_name_the_grammar_does_not_read_back_is_never_written(make, name):
    """`[[My_KB:foo]]` is no prefix in a body and `http-notes:foo` is none in
    `references:`; a `kb:` key takes any name."""
    fields = "references: [foo]\nlinks:\n- target: foo\n"
    files = {
        "a/host.md": entry("host", "[[foo]]", fields),
        f"{name}/foo.md": entry("foo"),
    }
    world = make(files)
    answer = run(world, "--apply", code=3)
    text = (world.kbs / "a/host.md").read_text()
    assert f"  kb: {name}\n" in text
    if name == "My_KB":
        assert left(answer) == [("[[foo]]", "no_link_prefix")]
        assert "[[foo]]" in text and "references: [My_KB:foo]" in text
    else:
        assert left(answer) == [("foo", "no_link_prefix")]
        assert "[[http-notes:foo]]" in text and "references: [foo]" in text
    assert missing(world) == {"foo"}


def test_the_shortname_is_used_when_the_name_is_no_prefix(make):
    world = make(
        {"a/host.md": entry("host", "[[foo]]"), "My_KB/foo.md": entry("foo")},
        short={"My_KB": "mk"},
    )
    assert changed(run(world, "--apply")) == [("[[foo]]", "[[mk:foo]]")]
    assert missing(world) == set()


def test_a_shortname_that_is_another_kbs_name_is_not_written(make):
    world = make(
        {
            "a/host.md": entry("host", "[[foo]]"),
            "My_KB/foo.md": entry("foo"),
            "mk/other.md": entry("other"),
        },
        short={"My_KB": "mk"},
    )
    assert left(run(world, code=3)) == [("[[foo]]", "no_link_prefix")]


def test_frontmatter_that_cannot_take_the_change_is_left_and_the_rest_is_written(make):
    fields = (
        "owner: &o foo\nalso: *o\nreferences:\n- foo\n"
        "links:\n- foo\n- to: foo\n  type: cites\n- target: foo\n"
    )
    world = make({"a/host.md": entry("host", "[[foo]]", fields), "kbb/foo.md": entry("foo")})
    answer = run(world, "--apply", code=3)
    assert left(answer) == [("foo", "unpatchable_frontmatter")] * 3
    assert [r["field"] for r in answer["files"][0]["left"]] == ["owner", "links[0]", "links[1]"]
    after = (
        "owner: &o foo\nalso: *o\nreferences:\n- kbb:foo\n"
        "links:\n- foo\n- to: foo\n  type: cites\n- target: foo\n  kb: kbb\n"
    )
    assert (world.kbs / "a/host.md").read_text() == entry("host", "[[kbb:foo]]", after)


def test_a_link_that_names_its_own_kb_is_neither_changed_nor_reported(make):
    """`a:foo` says where it means: it is a broken link, not a bare one."""
    text = entry(
        "host",
        "[[a:foo]] ![[a:foo]]",
        "owner: [a:foo]\nreferences: [a:foo]\nlinks:\n- target: foo\n  kb: a\n",
    )
    world = make({"a/host.md": text, "kbb/foo.md": entry("foo")})
    assert run(world, "--apply")["files"] == []
    assert (world.kbs / "a/host.md").read_text() == text


def test_a_value_the_editor_would_respell_is_left(make):
    """`"f\\u006fo"` is `foo`; setting it anew would rewrite the escape too."""
    text = entry("host", fields='owner: "f\\u006fo"\n')
    world = make({"a/host.md": text, "kbb/foo.md": entry("foo")})
    assert left(run(world, "--apply", code=3)) == [("foo", "unpatchable_frontmatter")]
    assert (world.kbs / "a/host.md").read_text() == text


def test_a_text_that_does_not_read_back_as_planned_is_not_written(make, monkeypatch):
    from pyrite.services import link_qualify_service as service

    text = entry("host", "[[foo]] [[here]]")
    world = make({"a/host.md": text, "a/here.md": entry("here"), "kbb/foo.md": entry("foo")})
    real = service.links_read

    def loses_one(*args):
        links = real(*args)
        return links[:1] if any(r.kb == "kbb" for r in links) else links

    monkeypatch.setattr(service, "links_read", loses_one)
    assert left(run(world, "--apply", code=3)) == [("[[foo]]", "unpatchable_frontmatter")]
    assert (world.kbs / "a/host.md").read_text() == text


def test_a_link_read_from_no_value_in_the_file_is_still_reported(make, monkeypatch):
    """A type can build a link its file does not spell out."""
    from pyrite.services import link_qualify_service as service

    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    real = service.links_read
    built = index.ReadLink("references", "foo", "a")
    monkeypatch.setattr(service, "links_read", lambda *args: [*real(*args), built])
    answer = run(world, "--apply", code=3)
    assert changed(answer) == [("[[foo]]", "[[kbb:foo]]")]
    assert left(answer) == [("foo", "unpatchable_frontmatter")]


def test_a_file_changed_between_the_plan_and_the_write_is_left(make, monkeypatch):
    from pyrite.services import link_qualify_service as service

    world = make(
        {
            "a/one.md": entry("one", "[[foo]]"),
            "a/two.md": entry("two", "[[foo]]"),
            "kbb/foo.md": entry("foo"),
        }
    )
    real, edited = service.publish_entry_text, entry("one", "[[foo]] mine")

    def racing(path, text, **kw):
        if Path(path).name == "one.md":
            Path(path).write_text(edited)
        return real(path, text, **kw)

    monkeypatch.setattr(service, "publish_entry_text", racing)
    answer = run(world, "--apply", code=3)
    assert (world.kbs / "a/one.md").read_text() == edited
    assert left(answer) == [("[[foo]]", "changed_since_read")]
    assert answer["links_changed"] == 1
    assert git(world.kbs / "a", "show", "--name-only", "--format=", "HEAD").split() == ["two.md"]


def test_an_entry_the_kb_holds_but_cannot_load_is_not_replaced_by_another_kbs(make):
    """`foo` is red only because a's own foo.md is broken YAML."""
    world = make(
        {
            "a/host.md": entry("host", "[[foo]]"),
            "a/foo.md": "---\nid: foo\ntitle: [\n---\n",
            "kbb/foo.md": entry("foo"),
        }
    )
    answer = run(world, "--apply", code=3)
    assert left(answer) == [("[[foo]]", "ambiguous")]
    assert [row["path"] for row in answer["unreadable"]] == ["foo.md"]
    assert (world.kbs / "a/host.md").read_text() == entry("host", "[[foo]]")


#: A file that holds `foo` once it is repaired. No reader can tell that now
#: (ADR-0057): a scan for `id:` lines sees none of these.
UNTOLD = {
    "id-from-the-title": b"---\ntype: note\ntitle: foo\nbad: [\n---\n",
    "quoted-key": b'---\n"id": foo\ntitle: T\nbad: [\n---\n',
    "flow-mapping": b"---\n{id: foo, title: T, bad: [}\n---\n",
    "id-on-the-next-line": b"---\nid:\n  foo\ntitle: T\nbad: [\n---\n",
    "not-utf-8": b"---\ntitle: foo\nx: \xff\n---\n",
}


def put_untold(world, shape: str, path: Path) -> None:
    """A file at ``path`` whose id cannot be told: by its bytes, or because
    Pyrite does not read it (its other name may be outside the KB)."""
    outside = world.kbs.parent / "outside.md"
    if shape in UNTOLD:
        path.write_bytes(UNTOLD[shape])
        return
    outside.write_text(entry("foo"))
    if shape == "hard-link":
        os.link(outside, path)
    else:
        path.symlink_to(outside)


@pytest.mark.parametrize("shape", [*UNTOLD, "hard-link", "link-out"])
@pytest.mark.parametrize("where", ["a", "kbc"])
def test_a_file_whose_id_cannot_be_told_may_hold_any_target(make, shape, where):
    """In this KB the link may mean its entry; in a third KB it may be a second
    holder. Both are a guess, and the answer names the file."""
    text = entry("host", "[[foo]] [[here]]")
    files = {"a/host.md": text, "a/here.md": entry("here"), "kbb/foo.md": entry("foo")}
    world = make({**files, "kbc/x.md": entry("x")}, in_git=False)
    put_untold(world, shape, world.kbs / where / "n1.md")
    answer = run(world, "--apply", code=3)
    assert left(answer) == [("[[foo]]", "ambiguous")]
    [row] = answer["files"][0]["left"]
    assert "n1.md" in row["detail"] and where in row["kbs"]
    assert [u["path"] for u in answer["unreadable"]] == (["n1.md"] if where == "a" else [])
    assert (world.kbs / "a/host.md").read_text() == text


def test_a_broken_file_beside_the_holder_does_not_hide_it(make):
    """Whatever `n1.md` holds, `foo` is in kbb and in no other KB."""
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    put_untold(world, "id-from-the-title", world.kbs / "kbb/n1.md")
    assert changed(run(world, "--apply")) == [("[[foo]]", "[[kbb:foo]]")]


def test_two_holders_are_not_explained_by_a_broken_file(make):
    files = {"kbb/foo.md": entry("foo"), "kbc/foo.md": entry("foo")}
    world = make({"a/host.md": entry("host", "[[foo]]"), **files})
    put_untold(world, "id-from-the-title", world.kbs / "kbb/n1.md")
    [row] = run(world, code=3)["files"][0]["left"]
    assert row["kbs"] == ["kbb", "kbc"] and "detail" not in row


def test_a_link_to_nothing_holds_no_id(make):
    files = {"kbb/foo.md": entry("foo"), "kbc/x.md": entry("x")}
    world = make({"a/host.md": entry("host", "[[foo]]"), **files})
    for kb in ("a", "kbc"):
        (world.kbs / kb / "gone.md").symlink_to("nowhere.md")
    assert changed(run(world)) == [("[[foo]]", "[[kbb:foo]]")]


def test_a_file_its_type_cannot_load_is_reported_and_never_written(make):
    """YAML that parses and a type that refuses it: the index reads no link there."""
    text = entry("host", "[[foo]]").replace("title: T host", "title: [a, b]")
    world = make({"a/host.md": text, "kbb/foo.md": entry("foo")})
    answer = run(world, "--apply")
    assert [row["path"] for row in answer["unreadable"]] == ["host.md"]
    assert answer["files"] == []
    assert (world.kbs / "a/host.md").read_text() == text


@pytest.mark.parametrize("where", ["a", "kbc"])
def test_a_folder_that_cannot_be_listed_may_hold_any_target(make, monkeypatch, where):
    """(A root test process ignores chmod.)"""
    from pyrite.storage.repository import KBRepository

    text = entry("host", "[[foo]]")
    world = make(
        {"a/host.md": text, "kbb/foo.md": entry("foo"), f"{where}/shut/foo.md": entry("foo")}
    )
    real = KBRepository.walk_files

    def walk(self, *args, unreadable=None, **kw):
        for path, target in real(self, *args, unreadable=unreadable, **kw):
            if path.parent.name != "shut":
                yield path, target
        if unreadable is not None and self.path.name == where:
            unreadable.append("shut")

    monkeypatch.setattr(KBRepository, "walk_files", walk)
    answer = run(world, "--apply", code=3)
    assert left(answer) == [("[[foo]]", "ambiguous")]
    [row] = answer["files"][0]["left"]
    assert "shut" in row["detail"] and where in row["kbs"]
    assert (world.kbs / "a/host.md").read_text() == text


def test_a_target_whose_only_file_its_type_refuses_is_held_by_no_kb(make):
    """The index holds what loads, so the qualified link would be missing too."""
    refused = entry("foo").replace("title: T foo", "title: [a, b]")
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": refused})
    answer = run(world, code=3)
    assert left(answer) == [("[[foo]]", "missing_everywhere")]
    assert "kbb" in answer["files"][0]["left"][0]["detail"]


def test_a_target_another_kbs_unloadable_file_may_hold_is_ambiguous(make):
    world = make(
        {
            "a/host.md": entry("host", "[[foo]]"),
            "kbb/foo.md": entry("foo"),
            "kbc/x.md": "---\nid: foo\ntitle: [\n---\n",
        }
    )
    answer = run(world, "--apply", code=3)
    assert left(answer) == [("[[foo]]", "ambiguous")]
    assert "kbc" in answer["files"][0]["left"][0]["detail"]


def test_a_write_the_system_refuses_is_a_link_left_with_the_cause(make, monkeypatch):
    from pyrite.services import link_qualify_service as service

    def refuse(*_a, **_kw):
        raise PermissionError(13, "Permission denied")

    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    monkeypatch.setattr(service, "publish_entry_text", refuse)
    answer = run(world, "--apply", code=3)
    assert left(answer) == [("[[foo]]", "write_refused")]
    assert "Permission denied" in answer["files"][0]["left"][0]["detail"]
    assert answer["commit"] is None and answer["links_changed"] == 0


# --- who may read, who may write ---------------------------------------------


def test_an_unreadable_kb_counts_as_absent_and_is_not_named(make):
    from pyrite.services.link_qualify_service import plan_qualify as plan

    files = {
        "a/host.md": entry("host", "[[both]] [[hidden]]"),
        "kbb/both.md": entry("both"),
        "secret-kb/both.md": entry("both"),
        "secret-kb/hidden.md": entry("hidden"),
    }
    world = make(files)
    kb = world.config.get_kb("a")
    seen = plan(world.config, kb, readable_kbs={"a", "kbb"}).to_dict()
    assert changed(seen) == [("[[both]]", "[[kbb:both]]")]
    assert left(seen) == [("[[hidden]]", "missing_everywhere")]
    assert "secret" not in json.dumps(seen)
    everyone = plan(world.config, kb, readable_kbs=None).to_dict()
    assert left(everyone) == [("[[both]]", "ambiguous")]

    # Through the CLI: a KB whose folder is gone.
    (world.kbs / "secret-kb").rename(world.kbs / "moved")
    result = world.cli("links", "qualify", "-k", "a")
    assert changed(json.loads(result.stdout)) == [("[[both]]", "[[kbb:both]]")]
    assert "secret" not in result.stdout


@pytest.mark.parametrize("args", [(), ("--apply",)])
def test_a_read_only_kb_is_refused(make, args):
    text = entry("host", "[[foo]]")
    world = make({"a/host.md": text, "kbb/foo.md": entry("foo")}, read_only=["a"])
    assert run(world, *args, code=1)["error_code"] == "KB_READ_ONLY"
    assert (world.kbs / "a/host.md").read_text() == text


def test_an_unknown_kb_is_an_error(make):
    world = make({"a/host.md": entry("host")})
    for extra in ([], ["--apply"]):
        result = world.cli("links", "qualify", "-k", "nope", *extra)
        assert result.exit_code == 1
        assert json.loads(result.stdout)["error_code"] == "KB_NOT_FOUND"


def test_a_kb_with_no_links_exits_zero(make):
    world = make({"a/host.md": entry("host", "text")})
    assert run(world)["files"] == run(world, "--apply")["files"] == []


# --- the commit --------------------------------------------------------------


def test_apply_makes_one_commit_of_exactly_the_files_it_wrote(make):
    world = make(
        {
            "a/one.md": entry("one", "[[foo]] [[foo]]"),
            "a/sub/two.md": entry("two", "[[foo]]"),
            "a/three.md": entry("three", "mine"),
            "a/four.md": entry("four", "mine"),
            "kbb/foo.md": entry("foo"),
        }
    )
    a = world.kbs / "a"
    (a / "three.md").write_text(entry("three", "staged edit"))
    git(a, "add", "three.md")
    (a / "four.md").write_text(entry("four", "unstaged edit"))
    answer = run(world, "--apply")

    assert git(a, "rev-list", "--count", "HEAD").strip() == "2"
    assert answer["commit"] == git(a, "rev-parse", "HEAD").strip()
    shown = git(a, "show", "--name-only", "--format=", "HEAD").split()
    assert sorted(shown) == ["one.md", "sub/two.md"]
    message = git(a, "log", "-1", "--format=%B")
    assert "pyrite links qualify" in message
    assert "3 links" in message and "2 files" in message
    assert git(a, "status", "--porcelain").splitlines() == [" M four.md", "M  three.md"]


@pytest.mark.parametrize("state", ["unstaged", "staged", "untracked", "untracked-folder"])
@pytest.mark.parametrize("flags", [(), ("--no-commit",)])
def test_apply_refuses_a_file_with_uncommitted_changes(make, state, flags):
    world = make(
        {
            "a/clean.md": entry("clean", "[[foo]]"),
            "a/dirty.md": entry("dirty", "[[foo]]"),
            "kbb/foo.md": entry("foo"),
        }
    )
    a = world.kbs / "a"
    if state.startswith("untracked"):
        git(a, "rm", "-q", "--cached", "dirty.md")
        git(a, "commit", "-q", "-m", "untrack")
        if state == "untracked-folder":  # git may name the folder alone
            (a / "new").mkdir()
            (a / "dirty.md").rename(a / "new" / "dirty.md")
    else:
        (a / "dirty.md").write_text(entry("dirty", "[[foo]] edit"))
        if state == "staged":
            git(a, "add", "dirty.md")
    before = {p.name: p.read_bytes() for p in a.rglob("*.md")}
    head = git(a, "rev-parse", "HEAD")
    answer = run(world, "--apply", *flags, code=1)
    assert "dirty.md" in answer["error"] and "clean.md" not in answer["error"]
    assert {p.name: p.read_bytes() for p in a.rglob("*.md")} == before
    assert git(a, "rev-parse", "HEAD") == head


def test_a_file_git_ignores_is_refused_before_writing_unless_no_commit(make):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    a = world.kbs / "a"
    git(a, "rm", "-q", "--cached", "host.md")
    (a / ".gitignore").write_text("host.md\n")
    git(a, "add", ".gitignore")
    git(a, "commit", "-q", "-m", "ignore")
    assert "host.md" in run(world, "--apply", code=1)["error"]
    assert (a / "host.md").read_text() == entry("host", "[[foo]]")
    run(world, "--apply", "--no-commit")
    assert (a / "host.md").read_text() == entry("host", "[[kbb:foo]]")


def test_a_commit_git_refuses_is_an_error_that_names_the_written_files(make):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    refuse_commits(world.kbs / "a")
    answer = run(world, "--apply", code=1)
    assert answer["error_code"] == "COMMIT_FAILED", answer
    assert "host.md" in answer["error"]
    assert missing(world) == set()  # written, and the index follows the files


@pytest.fixture
def sync_fails(monkeypatch):
    """The index is locked by the time the links are written."""
    from pyrite.services.kb_service import KBService

    def locked(self, kb_name=None):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(KBService, "sync_index", locked)


def refuse_commits(root: Path) -> None:
    hook = root / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)


def test_a_failed_sync_does_not_hide_a_failed_commit(make, sync_fails):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    refuse_commits(world.kbs / "a")
    answer = run(world, "--apply", code=1)
    assert answer["error_code"] == "COMMIT_FAILED"
    assert "host.md" in answer["error"] and "pyrite index sync" in answer["error"]


@pytest.mark.parametrize("flags", [(), ("--no-commit",)])
def test_a_failed_sync_names_the_commit_and_the_files(make, sync_fails, flags):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    answer = run(world, "--apply", *flags, code=1)
    assert answer["error_code"] == "STORAGE_ERROR"
    assert "host.md" in answer["error"] and "pyrite index sync" in answer["error"]
    head = git(world.kbs / "a", "rev-parse", "HEAD").strip()
    assert (head in answer["error"]) == (not flags)
    assert (world.kbs / "a/host.md").read_text() == entry("host", "[[kbb:foo]]")


def test_a_commit_that_raises_still_names_the_written_files(make, monkeypatch):
    from pyrite.exceptions import PyriteError
    from pyrite.services.export_service import ExportService

    def raises(*_a, **_kw):
        raise PyriteError("git could not start")

    monkeypatch.setattr(ExportService, "commit_kb", raises)
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    answer = run(world, "--apply", code=1)
    assert answer["error_code"] == "COMMIT_FAILED"
    assert "host.md" in answer["error"] and "git could not start" in answer["error"]


def test_a_commit_that_left_a_file_out_is_named_as_made(make, monkeypatch):
    from pyrite.services.export_service import ExportService

    done = {"success": True, "commit_hash": "abc123", "skipped": [{"path": "host.md"}]}
    monkeypatch.setattr(ExportService, "commit_kb", lambda *_a, **_kw: done)
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    answer = run(world, "--apply", code=1)
    assert "abc123" in answer["error"] and "host.md" in answer["error"]


def test_no_commit_writes_and_leaves_the_commit_to_the_owner(make):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    a = world.kbs / "a"
    assert run(world, "--apply", "--no-commit")["commit"] is None
    assert git(a, "status", "--porcelain").splitlines() == [" M host.md"]
    assert git(a, "rev-list", "--count", "HEAD").strip() == "1"


def test_a_kb_outside_git_is_written_with_no_commit(make):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")}, in_git=False)
    answer = run(world, "--apply")
    assert answer["commit"] is None and answer["links_changed"] == 1
    assert (world.kbs / "a/host.md").read_text() == entry("host", "[[kbb:foo]]")


def test_no_commit_without_apply_is_refused(make):
    world = make({"a/host.md": entry("host")})
    assert "--apply" in run(world, "--no-commit", code=1)["error"]


# --- one rule ----------------------------------------------------------------


def test_the_files_decide_when_the_index_is_behind(make):
    """`foo` was added to kbb, and the link to a, after the last sync."""
    world = make({"a/host.md": entry("host")}, in_git=False)
    (world.kbs / "a/host.md").write_text(entry("host", "[[late]]"))
    (world.kbs / "kbb/late.md").write_text(entry("late"))
    assert changed(run(world, "--apply")) == [("[[late]]", "[[kbb:late]]")]
    assert missing(world) == set()


def test_qualify_reads_links_with_the_indexs_own_grammar(make, monkeypatch):
    """Teach the shared grammar `((id))`; a copied pattern would still read `[[id]]`."""
    pattern = re.compile(r"\(\((?:([a-z]+):)?(\w+)(#\w+)?(\^\w+)?\)\)")
    grammar = inspect.getmodule(index._strip_code_regions)
    monkeypatch.setattr(grammar, "_WIKILINK_RE", pattern)
    world = make(
        {
            "a/host.md": entry("host", "((foo)) [[foo]]"),
            "kbb/foo.md": entry("foo"),
        }
    )
    run(world, "--apply")
    assert (world.kbs / "a/host.md").read_text() == entry("host", "((kbb:foo)) [[foo]]")


@pytest.mark.skipif(os.name == "nt", reason="symbolic links")
def test_an_alias_of_an_entry_file_is_not_a_second_write(make):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    (world.kbs / "a/alias.md").symlink_to("host.md")
    answer = run(world, "--apply")
    assert [f["path"] for f in answer["files"]] == ["host.md"]
    assert (world.kbs / "a/alias.md").is_symlink()
