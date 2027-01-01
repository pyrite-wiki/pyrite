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


def test_a_file_its_type_cannot_load_is_reported_and_never_written(make):
    """YAML that parses and a type that refuses it: the index reads no link there."""
    text = entry("host", "[[foo]]").replace("title: T host", "title: [a, b]")
    world = make({"a/host.md": text, "kbb/foo.md": entry("foo")})
    answer = run(world, "--apply")
    assert [row["path"] for row in answer["unreadable"]] == ["host.md"]
    assert answer["files"] == []
    assert (world.kbs / "a/host.md").read_text() == text


def test_a_folder_of_the_kb_that_cannot_be_listed_stops_every_guess(make, monkeypatch):
    """Its files may hold any target. (A root test process ignores chmod.)"""
    from pyrite.storage.repository import KBRepository

    text = entry("host", "[[foo]]")
    world = make({"a/host.md": text, "a/shut/foo.md": entry("foo"), "kbb/foo.md": entry("foo")})
    real = KBRepository.walk_files

    def walk(self, *args, unreadable=None, **kw):
        for path, target in real(self, *args, unreadable=unreadable, **kw):
            if path.parent.name != "shut":
                yield path, target
        if unreadable is not None and self.path.name == "a":
            unreadable.append("shut")

    monkeypatch.setattr(KBRepository, "walk_files", walk)
    answer = run(world, "--apply", code=3)
    assert left(answer) == [("[[foo]]", "ambiguous")]
    assert "shut" in answer["files"][0]["left"][0]["detail"]
    assert (world.kbs / "a/host.md").read_text() == text


def test_a_target_whose_only_file_its_type_refuses_is_ambiguous(make):
    """The index holds what loads, so the qualified link would be missing too;
    but kbb may hold it, so it is not missing everywhere either."""
    refused = entry("foo").replace("title: T foo", "title: [a, b]")
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": refused})
    answer = run(world, code=3)
    assert left(answer) == [("[[foo]]", "ambiguous")]
    assert answer["files"][0]["left"][0]["kbs"] == ["kbb"]
    assert "foo.md" in answer["files"][0]["left"][0]["detail"]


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


# --- what could not be read --------------------------------------------------
#
# A prefix is written only when no unread place could hold the target. Expected
# answers are written by hand; none is computed from what the service says.


@pytest.fixture
def deny(monkeypatch, request):
    """``deny(path)``: this process may not open the file or list the folder.
    Root ignores the mode, so for root the system call itself refuses the name
    (``times``: only so often)."""
    real_open, real_scandir = os.open, os.scandir
    refused: dict[str, float] = {}

    def check(path):
        name = os.path.basename(os.fspath(path)) if not isinstance(path, int) else ""
        if refused.get(name, 0) > 0:
            refused[name] -= 1
            raise PermissionError(13, "Permission denied", name)

    def open_(path, *args, **kw):
        check(path)
        return real_open(path, *args, **kw)

    def scandir(path="."):
        check(path)
        return real_scandir(path)

    def _deny(path: Path, times: float = float("inf")):
        if os.geteuid() != 0 and times == float("inf"):
            mode = path.stat().st_mode
            request.addfinalizer(lambda: path.chmod(mode))
            path.chmod(0)
            return
        refused[path.name] = times
        monkeypatch.setattr(os, "open", open_)
        monkeypatch.setattr(os, "scandir", scandir)

    return _deny


def _front(text: str) -> bytes:
    return f"---\n{text}\n---\n\nx\n".encode()


#: name -> (path, bytes, the reason reported): files whose bytes do not load.
#: Each could be the file that holds `foo`, whatever a line in it suggests.
BROKEN = {
    "title-gives-the-id": ("n1.md", _front("type: note\ntitle: foo\nx: ["), "invalid_yaml"),
    "names-another-id": ("n1.md", _front("id: other\ntitle: ["), "invalid_yaml"),
    "quoted-key": ("n1.md", _front('"id": foo\ntitle: ['), "invalid_yaml"),
    "flow-mapping": ("n1.md", _front("{id: foo, title: T"), "invalid_yaml"),
    "id-on-the-next-line": ("n1.md", _front("id:\n  foo\ntitle: ["), "invalid_yaml"),
    "duplicate-key": ("n1.md", _front("id: other\ntitle: a\ntitle: b"), "duplicate_key"),
    "not-a-mapping": ("n1.md", _front("- foo"), "not_a_mapping"),
    "unclosed": ("n1.md", b"---\nid: other\ntitle: T\n", "unclosed_frontmatter"),
    "not-utf8": ("n1.md", b"---\ntitle: f\xffoo\n---\n", "not_utf8"),
    "utf-16": ("n1.md", "---\nid: foo\ntitle: T\n---\n".encode("utf-16"), "utf_16"),
    "utf-16-no-bom": ("n1.md", "---\nid: foo\n---\n".encode("utf-16-le"), "no_frontmatter"),
    "id-is-a-list": ("n1.md", _front("id: [foo]\ntitle: T"), "id_not_text"),
    "id-is-a-mapping": ("n1.md", _front("id: {a: foo}\ntitle: T"), "id_not_text"),
    "too-nested": ("n1.md", _front("title: " + "[" * 3000 + "]" * 3000), "yaml_over_limit"),
    "collection": ("sub/__collection.yaml", b"title: C\nx: [\n", "invalid_yaml"),
    "collection-not-utf8": ("sub/__collection.yaml", b"title: \xff\n", "not_utf8"),
    "collection-refused": ("sub/__collection.yaml", b"title: C\nid: [foo]\n", "id_not_text"),
    "collection-id-is-a-mapping": (
        "sub/__collection.yaml",
        b"title: C\nid: {a: foo}\n",
        "id_not_text",
    ),
    "collection-utf-16": ("sub/__collection.yaml", "title: C\n".encode("utf-16"), "utf_16"),
    "collection-too-nested": (
        "sub/__collection.yaml",
        b"title: " + b"[" * 3000 + b"]" * 3000,
        "yaml_over_limit",
    ),
}
#: The system, or Pyrite's own rule, refuses these.
REFUSED = {
    "no-permission": ("n1.md", "file_unreadable"),
    "collection-no-permission": ("sub/__collection.yaml", "file_unreadable"),
    "hard-link": ("n1.md", "outside_kb"),
    "link-out": ("n1.md", "outside_kb"),
    "link-out-to-nothing": ("n1.md", "outside_kb"),
    "link-loop": ("n1.md", "outside_kb"),
    "folder-named-md": ("n1.md", "not_a_file"),
    "pipe": ("n1.md", "not_a_file"),
    "collection-hard-link": ("sub/__collection.yaml", "outside_kb"),
    "folder": ("shut", "folder_unreadable"),
}


def spoil(kind: str, kb: Path, deny) -> tuple[str, str]:
    """Put the unread file or folder in ``kb``: its path there, and the reason."""
    if kind in BROKEN:
        rel, raw, reason = BROKEN[kind]
    else:
        (rel, reason), raw = REFUSED[kind], entry("foo").encode()
    path, outside = kb / rel, kb.parent.parent / "outside.md"
    path.parent.mkdir(exist_ok=True)
    if kind == "folder":
        path.mkdir()
        (path / "foo.md").write_bytes(raw)
        deny(path)
    elif kind == "folder-named-md":
        path.mkdir()
    elif kind == "pipe":
        os.mkfifo(path)
    elif kind == "link-loop":
        path.symlink_to(path.name)
    elif kind == "link-out-to-nothing":
        path.symlink_to(outside)
    elif kind == "link-out":
        outside.write_bytes(raw)
        path.symlink_to(outside)
    elif kind.endswith("hard-link"):
        outside.write_bytes(raw)
        os.link(outside, path)
    else:
        path.write_bytes(raw)
        if kind.endswith("no-permission"):
            deny(path)
    return rel, reason


unread_kinds = pytest.mark.parametrize("kind", [*BROKEN, *REFUSED])
posix_only = pytest.mark.skipif(os.name == "nt", reason="modes, pipes and links")


@posix_only
@unread_kinds
@pytest.mark.parametrize(("where", "kbs"), [("a", ["a", "kbb"]), ("kbc", ["kbb", "kbc"])])
def test_an_unread_place_that_may_hold_the_target_leaves_the_link(make, deny, kind, where, kbs):
    """In this KB `foo` may be here after all; in a third KB two may hold it."""
    text = entry("host", "[[foo]]")
    world = make({"a/host.md": text, "kbb/foo.md": entry("foo"), "kbc/c.md": entry("c")})
    rel, reason = spoil(kind, world.kbs / where, deny)
    head = git(world.kbs / "a", "rev-parse", "HEAD")

    answer = run(world, "--apply", code=3)
    assert changed(answer) == []
    [row] = answer["files"][0]["left"]
    assert (row["from"], row["reason"], row["kbs"]) == ("[[foo]]", "ambiguous", kbs)
    assert rel in row["detail"] and f"pyrite ids unreadable -k {where}" in row["detail"]
    [unread] = answer["unreadable"]
    assert (unread["kb"], unread["path"], unread["reason"]) == (where, rel, reason)
    assert rel in unread["fix"]
    assert (world.kbs / "a/host.md").read_text() == text
    assert answer["commit"] is None and git(world.kbs / "a", "rev-parse", "HEAD") == head

    # What it says to run names the same file.
    listed = json.loads(world.cli("ids", "unreadable", "-k", where).stdout)["unreadable"]
    assert rel in [r["path"] for r in listed]
    shown = world.cli("links", "qualify", "-k", "a", "--format", "text")
    assert shown.exit_code == 3 and rel in shown.output and where in shown.output


@posix_only
@unread_kinds
def test_an_unread_place_in_the_kb_that_holds_the_target_leaves_no_doubt(make, deny, kind):
    """kbb holds `foo` in a file that was read. Whatever the unread one holds,
    a second `foo` included, `foo` is in kbb and in no other KB: the prefix
    names the KB, so it is right. The file is still named."""
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    rel, reason = spoil(kind, world.kbs / "kbb", deny)
    answer = run(world, "--apply")
    assert changed(answer) == [("[[foo]]", "[[kbb:foo]]")]
    assert [(r["kb"], r["path"], r["reason"]) for r in answer["unreadable"]] == [
        ("kbb", rel, reason)
    ]
    assert (world.kbs / "a/host.md").read_text() == entry("host", "[[kbb:foo]]")


@pytest.mark.parametrize("where", ["a", "kbb", "kbc"])
def test_a_target_no_kb_is_seen_to_hold_is_not_called_missing_while_a_file_is_unread(make, where):
    """`foo` may be in that file, so `missing_everywhere` would be a guess too."""
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbc/c.md": entry("c")})
    (world.kbs / where / "n1.md").write_text("---\ntitle: [\n---\n")
    [row] = run(world, code=3)["files"][0]["left"]
    assert (row["reason"], row["kbs"]) == ("ambiguous", [where])
    assert "n1.md" in row["detail"]


@pytest.mark.parametrize("where", ["a", "kbc"])
def test_a_file_that_does_not_load_rules_itself_out_when_its_id_is_known(make, where):
    """It parses, so it states its id; only its type refuses it."""
    refused = entry("bar").replace("title: T bar", "title: [a, b]")
    world = make(
        {
            "a/host.md": entry("host", "[[foo]] [[bar]]"),
            "kbb/foo.md": entry("foo"),
            "kbb/bar.md": entry("bar"),
            f"{where}/n1.md": refused,
            f"{where}/plain.md": "no frontmatter, so no entry\n",
        }
    )
    answer = run(world, "--apply", code=3)
    assert changed(answer) == [("[[foo]]", "[[kbb:foo]]")]
    [row] = answer["files"][0]["left"]
    assert (row["from"], row["reason"]) == ("[[bar]]", "ambiguous")
    assert "n1.md" in row["detail"] and "plain.md" not in row["detail"]
    # All of this KB's; of another KB only what may hold a target asked about.
    listed = ["n1.md", "plain.md"] if where == "a" else ["n1.md"]
    assert [r["path"] for r in answer["unreadable"]] == listed


@pytest.mark.parametrize("where", ["a", "kbb", "kbc"])
def test_a_collection_the_index_cannot_read_rules_out_only_its_own_id(make, where):
    """It loads, and the index refuses its `body:`, which is no text."""
    world = make(
        {
            "a/host.md": entry("host", "[[foo]] [[col]]"),
            "kbb/foo.md": entry("foo"),
            "kbb/col.md": entry("other") if where == "kbb" else entry("col"),
            "kbc/c.md": entry("c"),
        }
    )
    (world.kbs / where / "sub").mkdir()
    (world.kbs / where / "sub/__collection.yaml").write_text("id: col\ntitle: C\nbody: 3\n")
    answer = run(world, "--apply", code=3)
    assert changed(answer) == [("[[foo]]", "[[kbb:foo]]")]
    [row] = answer["files"][0]["left"]
    assert (row["from"], row["reason"]) == ("[[col]]", "ambiguous")
    assert "sub/__collection.yaml" in row["detail"]
    assert [r["path"] for r in answer["unreadable"]] == ["sub/__collection.yaml"]


@posix_only
@pytest.mark.parametrize("holder", [True, False], ids=["the-holder", "a-third-kb"])
def test_a_kb_whose_folder_cannot_be_listed_may_hold_any_target(make, deny, holder):
    """It is there, and what it holds is not known."""
    where = "kbb" if holder else "kbc"
    world = make(
        {"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo"), "kbc/c.md": entry("c")}
    )
    deny(world.kbs / where)
    answer = run(world, code=3)
    [row] = answer["files"][0]["left"]
    assert row["reason"] == "ambiguous"
    assert row["kbs"] == (["kbb"] if holder else ["kbb", "kbc"])
    assert f"pyrite kb validate {where}" in row["detail"]
    [unread] = answer["unreadable"]
    assert (unread["kb"], unread["path"], unread["reason"]) == (where, ".", "folder_unreadable")
    assert "permission" in unread["fix"]


@posix_only
def test_a_linked_folder_is_no_place_of_the_kb(make):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    outside = world.kbs.parent / "outside"
    outside.mkdir()
    (outside / "n1.md").write_text("---\ntitle: [\n---\n")
    (world.kbs / "a/linked").symlink_to(outside, target_is_directory=True)
    assert changed(run(world, "--apply")) == [("[[foo]]", "[[kbb:foo]]")]


@posix_only
def test_a_link_inside_the_kb_that_leads_to_no_file_holds_nothing(make):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    (world.kbs / "a/gone.md").symlink_to("nothing.md")
    assert changed(run(world, "--apply")) == [("[[foo]]", "[[kbb:foo]]")]


@posix_only
@pytest.mark.parametrize("where", ["a", "kbc"])
def test_a_file_that_is_readable_again_a_moment_later_was_still_not_read(make, deny, where):
    """The first open is refused and the next is not: what it held is not known."""
    world = make(
        {"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo"), "kbc/c.md": entry("c")}
    )
    (world.kbs / where / "n1.md").write_text(entry("foo"))
    deny(world.kbs / where / "n1.md", times=1)
    answer = run(world, code=3)
    assert left(answer) == [("[[foo]]", "ambiguous")]
    assert [r["path"] for r in answer["unreadable"]] == ["n1.md"]


@pytest.mark.parametrize("holder", [True, False], ids=["the-holder", "a-third-kb"])
@pytest.mark.parametrize("fault", ["broken", "no-permission", "link-out"])
def test_a_kb_whose_kb_yaml_does_not_load_may_hold_any_target(make, deny, holder, fault):
    where = "kbb" if holder else "kbc"
    world = make(
        {"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo"), "kbc/c.md": entry("c")}
    )
    (world.kbs / "a/kb.yaml").unlink()  # `deny` goes by the name
    path = world.kbs / where / "kb.yaml"
    if fault == "link-out":
        path.symlink_to(world.kbs.parent / "elsewhere.yaml")
    else:
        path.write_text("name: [\n" if fault == "broken" else f"name: {where}\n")
    if fault == "no-permission":
        deny(path)
    answer = run(world, "--apply", code=3)
    [row] = answer["files"][0]["left"]
    assert row["reason"] == "ambiguous"
    assert row["kbs"] == (["kbb"] if holder else ["kbb", "kbc"])
    assert "kb.yaml" in row["detail"] and f"pyrite kb validate {where}" in row["detail"]
    assert [(r["kb"], r["path"]) for r in answer["unreadable"]] == [(where, "kb.yaml")]


def test_two_holders_are_not_explained_by_a_broken_file(make):
    world = make(
        {
            "a/host.md": entry("host", "[[foo]]"),
            "kbb/foo.md": entry("foo"),
            "kbc/foo.md": entry("foo"),
        }
    )
    (world.kbs / "kbb/n1.md").write_text("---\ntitle: [\n---\n")
    [row] = run(world, code=3)["files"][0]["left"]
    assert row["kbs"] == ["kbb", "kbc"] and "detail" not in row


def test_an_unreadable_file_of_a_kb_the_caller_may_not_read_is_not_named(make):
    from pyrite.services.link_qualify_service import plan_qualify as plan

    world = make(
        {
            "a/host.md": entry("host", "[[foo]]"),
            "kbb/foo.md": entry("foo"),
            "secret-kb/n1.md": "---\ntitle: [\n---\n",
        }
    )
    seen = plan(world.config, world.config.get_kb("a"), readable_kbs={"a", "kbb"}).to_dict()
    assert changed(seen) == [("[[foo]]", "[[kbb:foo]]")]
    assert "secret" not in json.dumps(seen) and seen["unreadable"] == []


def test_a_long_list_of_causes_is_counted_not_printed_on_every_link(make):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    for n in range(1, 7):
        (world.kbs / f"a/n{n}.md").write_text("---\ntitle: [\n---\n")
    answer = run(world, code=3)
    detail = answer["files"][0]["left"][0]["detail"]
    assert "n1.md, n2.md, n3.md and 3 more" in detail
    assert len(answer["unreadable"]) == 6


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
    hook = world.kbs / "a/.git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    answer = run(world, "--apply", code=1)
    assert answer["error_code"] == "COMMIT_FAILED", answer
    assert "host.md" in answer["error"]
    assert missing(world) == set()  # written, and the index follows the files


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


@pytest.mark.parametrize(
    ("body", "read"),
    [
        ("```\n[[foo]]\n```", False),
        ("~~~\n[[foo]]\n~~~", False),
        ("`[[foo]]` ``[[foo]]``", False),
        ("`a\n[[foo]]`", True),
        ("````\n[[foo]]\n````", True),
        ("- x\n\n  ```\n  [[foo]]\n  ```", True),
        ("    [[foo]]", True),
    ],
)
def test_code_is_what_docs_links_says_the_index_recognises(make, body, read):
    """The grammar is the index's (#3052); this holds the page to it."""
    world = make({"a/host.md": entry("host", body), "kbb/foo.md": entry("foo")})
    assert bool(changed(run(world))) == read


# --- what the user is told once files are written ----------------------------


def refuse_commits(world) -> None:
    hook = world.kbs / "a/.git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)


@pytest.fixture
def lock_the_index(monkeypatch):
    """``lock_the_index(world)``: once the first file is written, another
    connection holds the index's write lock until the test ends."""
    import sqlite3

    from pyrite.services import link_qualify_service as service
    from pyrite.storage import connection

    held = []

    def _lock(world):
        monkeypatch.setattr(connection, "SQLITE_BUSY_TIMEOUT_MS", 50)
        real = service.publish_entry_text

        def writes(*args, **kw):
            done = real(*args, **kw)
            if not held:
                held.append(sqlite3.connect(world.config.settings.index_path))
                held[0].execute("BEGIN IMMEDIATE")
            return done

        monkeypatch.setattr(service, "publish_entry_text", writes)

    yield _lock
    for conn in held:
        conn.close()


@pytest.mark.parametrize("synced", [True, False], ids=["sync-ok", "sync-fails"])
@pytest.mark.parametrize("committed", [True, False], ids=["commit-ok", "commit-fails"])
def test_the_answer_says_what_was_written_and_whether_it_was_committed(
    make, lock_the_index, committed, synced
):
    text = entry("host", "[[foo]]")
    world = make(
        {"a/host.md": text, "a/other.md": entry("other", "[[nowhere]]"), "kbb/foo.md": entry("foo")}
    )
    a = world.kbs / "a"
    if not committed:
        refuse_commits(world)
    if not synced:
        lock_the_index(world)
    answer = run(world, "--apply", code=3 if committed else 1)

    assert (a / "host.md").read_text() == entry("host", "[[kbb:foo]]")
    uncommitted = git(a, "status", "--porcelain").split()  # staged or not
    assert uncommitted == ([] if committed else ["M", "host.md"])
    if committed:
        assert answer["commit"] == git(a, "rev-parse", "HEAD").strip()
        assert changed(answer) == [("[[foo]]", "[[kbb:foo]]")]
        assert answer["outcome"] == "partial"  # `[[nowhere]]` is left
        assert left(answer) == [("[[nowhere]]", "missing_everywhere")]
    else:
        assert answer["error_code"] == "COMMIT_FAILED"
        assert "host.md" in answer["error"] and "not committed" in answer["error"]
        assert "[[nowhere]] in other.md (missing_everywhere)" in answer["error"]
    if synced:
        assert "indexing_error" not in answer
        assert "index sync" not in json.dumps(answer)
    elif committed:
        assert "storage operation failed" in answer["indexing_error"]
        assert "pyrite index sync -k a" in answer["indexing_error"]
        assert "pyrite index sync -k kbb" in answer["indexing_error"]
    else:
        assert "pyrite index sync -k a" in answer["suggestion"]


@pytest.mark.parametrize("locked", [False, True])
def test_a_run_that_leaves_no_link_is_done_only_when_the_index_is_too(make, lock_the_index, locked):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    if locked:
        lock_the_index(world)
    answer = run(world, "--apply", code=3 if locked else 0)
    assert answer["outcome"] == ("partial" if locked else "done")
    assert ("indexing_error" in answer) == locked and answer["links_left"] == 0
    assert answer["commit"] == git(world.kbs / "a", "rev-parse", "HEAD").strip()


def test_a_sync_that_fails_is_told_in_text_and_with_no_commit(make, lock_the_index):
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    lock_the_index(world)
    shown = world.cli("links", "qualify", "-k", "a", "--apply", "--no-commit", "--format", "text")
    assert shown.exit_code == 3
    assert "[[kbb:foo]]" in shown.output and "Not committed" in shown.output
    assert "pyrite index sync -k a" in " ".join(shown.output.split())


def test_a_sync_pyrite_refuses_names_the_one_kb_behind(make, monkeypatch):
    """kbb's kb.yaml stops loading once the link to it is written."""
    from pyrite.services import link_qualify_service as service

    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    real = service.publish_entry_text

    def writes(*args, **kw):
        (world.kbs / "kbb/kb.yaml").write_text("name: [\n")
        return real(*args, **kw)

    monkeypatch.setattr(service, "publish_entry_text", writes)
    answer = run(world, "--apply", code=3)
    assert answer["commit"] == git(world.kbs / "a", "rev-parse", "HEAD").strip()
    assert "pyrite index sync -k kbb" in answer["indexing_error"]
    assert "-k a`" not in answer["indexing_error"]


@pytest.mark.parametrize("after", ["half", "gone"])
def test_a_write_that_fails_partway_is_not_told_as_no_write(make, monkeypatch, after):
    """A file written in place (its folder takes no new file) can be left changed."""
    from pyrite.services import link_qualify_service as service

    def partway(path, text, **_kw):
        Path(path).write_text(text[:20])
        if after == "gone":
            Path(path).unlink()
        raise OSError(28, "No space left on device")

    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    monkeypatch.setattr(service, "publish_entry_text", partway)
    answer = run(world, "--apply", code=3)
    assert left(answer) == [("[[foo]]", "write_refused")] and answer["commit"] is None
    detail = answer["files"][0]["left"][0]["detail"]
    assert "No space left" in detail and "changed" in detail


@pytest.mark.parametrize("fault", ["sync", "commit"])
def test_a_write_that_failed_partway_is_told_in_every_answer_after_it(
    make, monkeypatch, lock_the_index, fault
):
    """`two.md` is left half written; `one.md` is whole, and what follows fails."""
    from pyrite.services import link_qualify_service as service

    real = service.publish_entry_text

    def partway(path, text, **kw):
        if Path(path).name == "two.md":
            Path(path).write_text(text[:20])
            raise OSError(28, "No space left on device")
        return real(path, text, **kw)

    world = make(
        {
            "a/one.md": entry("one", "[[foo]]"),
            "a/two.md": entry("two", "[[foo]]"),
            "kbb/foo.md": entry("foo"),
        }
    )
    monkeypatch.setattr(service, "publish_entry_text", partway)
    if fault == "commit":
        refuse_commits(world)
        said = run(world, "--apply", code=1)["error"]
        assert "Files written: one.md" in said and "two.md (write_refused" in said
    else:
        lock_the_index(world)
        answer = run(world, "--apply", code=3)
        assert "indexing_error" in answer
        said = next(f for f in answer["files"] if f["path"] == "two.md")["left"][0]["detail"]
    assert "the file was changed" in said


def test_a_commit_that_raises_is_still_a_commit_that_failed(make, monkeypatch):
    from pyrite.services.export_service import ExportService

    def full(*_a, **_kw):
        raise OSError(28, "No space left on device")

    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    monkeypatch.setattr(ExportService, "commit_kb", full)
    answer = run(world, "--apply", code=1)
    assert answer["error_code"] == "COMMIT_FAILED"
    assert "host.md" in answer["error"] and "No space left" in answer["error"]


def test_a_commit_git_made_is_not_reported_as_failed(make, monkeypatch):
    """git answers a failure after the commit exists (a slow post-commit hook
    runs into the time limit): the files say that they are committed."""
    from pyrite.services.export_service import ExportService

    real = ExportService.commit_kb

    def timed_out(self, *args, **kw):
        assert real(self, *args, **kw)["success"]
        return {"success": False, "error": "Commit timed out", "error_code": "COMMIT_FAILED"}

    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    monkeypatch.setattr(ExportService, "commit_kb", timed_out)
    answer = run(world, "--apply")
    assert answer["commit"] == git(world.kbs / "a", "rev-parse", "HEAD").strip()


@posix_only
@pytest.mark.parametrize("then", ["sleep 5", "echo more >> host.md"], ids=["slow", "edits"])
def test_a_slow_post_commit_hook_does_not_make_the_commit_unmade(make, monkeypatch, then):
    """A real hook and a real time limit, cut to one second. The second hook
    also changes the file again, so git lists it as changed."""
    from pyrite.services import git_service

    real = git_service.run_git

    def quick(argv, **kw):
        return real(argv, **({**kw, "timeout": 1} if "commit" in argv else kw))

    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    a = world.kbs / "a"
    before = git(a, "rev-parse", "HEAD").strip()
    hook = a / ".git/hooks/post-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{then}\nsleep 5\n")
    hook.chmod(0o755)
    monkeypatch.setattr(git_service, "run_git", quick)
    answer = run(world, "--apply")
    head = git(a, "rev-parse", "HEAD").strip()
    assert head != before and answer["commit"] == head


def test_a_commit_whose_hash_cannot_be_read_is_a_commit(make, monkeypatch):
    from pyrite.services.git_service import GitService

    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    monkeypatch.setattr(GitService, "get_head_commit", staticmethod(lambda _path: ""))
    answer = run(world, "--apply")
    assert answer["commit"] == "HEAD"
    assert "[[kbb:foo]]" in git(world.kbs / "a", "show", "HEAD:host.md")


def test_a_commit_git_does_not_answer_for_is_not_called_unmade(make, monkeypatch):
    """It timed out and its hash cannot be read: neither answer is known."""
    from pyrite.services.export_service import ExportService
    from pyrite.services.git_service import GitService

    failed = {"success": False, "error": "Commit timed out"}
    world = make({"a/host.md": entry("host", "[[foo]]"), "kbb/foo.md": entry("foo")})
    monkeypatch.setattr(ExportService, "commit_kb", lambda *_a, **_kw: failed)
    monkeypatch.setattr(GitService, "get_head_commit", staticmethod(lambda _path: ""))
    answer = run(world, "--apply", code=1)
    assert answer["error_code"] == "COMMIT_FAILED" and "host.md" in answer["error"]
    assert "did not say" in answer["error"] and "not committed" not in answer["error"]


@pytest.mark.parametrize("told", [True, False], ids=["history-read", "history-silent"])
def test_a_commit_that_left_a_file_out_names_that_file(make, monkeypatch, told):
    """`two.md` gains a second hard link between its write and the commit."""
    from pyrite.services.export_service import ExportService
    from pyrite.services.git_service import GitService

    if not told:
        monkeypatch.setattr(GitService, "show", staticmethod(lambda *_a, **_kw: None))
    world = make(
        {
            "a/one.md": entry("one", "[[foo]]"),
            "a/two.md": entry("two", "[[foo]]"),
            "kbb/foo.md": entry("foo"),
        }
    )
    a, real = world.kbs / "a", ExportService.commit_kb

    def linked(self, *args, **kw):
        os.link(a / "two.md", world.kbs / "second-name")
        return real(self, *args, **kw)

    monkeypatch.setattr(ExportService, "commit_kb", linked)
    answer = run(world, "--apply", code=1)
    assert git(a, "show", "--name-only", "--format=", "HEAD").split() == ["one.md"]
    assert answer["error_code"] == "COMMIT_FAILED"
    said = answer["error"]
    assert "one.md" in said and "two.md" in said
    assert ("Not committed: two.md" if told else "committed as") in said
    assert git(a, "rev-parse", "HEAD").strip()[:8] in said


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
