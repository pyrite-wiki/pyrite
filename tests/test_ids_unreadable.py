"""`pyrite ids unreadable`: every file Pyrite cannot load, once, with the ids it may hold (#2688).

The property: each file the walk lists that Pyrite cannot load as an entry is
in the listing exactly once, with a reason code, the line and column where
known, the ids it may hold (a list, or null when they cannot be determined:
ADR-0057, frontmatter that does not parse never proves an id) and a one-line
fix. A file that loads is not in it. Nothing is written.

Medium: hand-written files and modes in a real folder, through the CLI entry
point. Every expected value is written here by hand, never read from the code.
Mode 000 does not stop root: those cases skip for a user it does not stop.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from pyrite.cli import app  # noqa: F401 - the surface under test, loaded before any chmod
from tests._world import build_world

KB = "notes"
REPO = Path(__file__).resolve().parent.parent
CONTRACTS = REPO / "docs" / "json-contracts.md"

GOOD = "---\nid: good\ntype: note\ntitle: Good\n---\nText.\n"


def _put(rel: str, content: str | bytes) -> Callable[[Path], None]:
    def build(root: Path) -> None:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))

    return build


def _shut(rel: str) -> Callable[[Path], None]:
    def build(root: Path) -> None:
        (root / rel).chmod(0o000)
        if os.access(root / rel, os.R_OK):
            pytest.skip(f"mode 000 does not stop uid {os.getuid()}")

    return build


def _link_out(root: Path) -> None:
    outside = root.parent / "outside.md"
    outside.write_text("---\nid: secret-outside-id\ntitle: O\n---\n", encoding="utf-8")
    (root / "out.md").symlink_to(outside)


def _hard_link(root: Path) -> None:
    outside = root.parent / "outside.md"
    outside.write_text("---\nid: secret-outside-id\ntitle: O\n---\n", encoding="utf-8")
    os.link(outside, root / "hard.md")


@dataclass(frozen=True)
class Shape:
    build: tuple[Callable[[Path], None], ...]
    path: str
    reason: str
    ids: list[str] | None = None
    at: tuple[int | None, int | None] = (None, None)
    #: the `index health` family that names it
    family: str = "malformed_frontmatter"


SHAPES: dict[str, Shape] = {
    # -- the groom's ten ----------------------------------------------------
    "yaml-states-an-id": Shape(
        (_put("a/x.md", "---\nid: x\ntitle: a: b\n---\n"),), "a/x.md", "invalid_yaml", at=(3, 9)
    ),
    "yaml-states-no-id": Shape(
        (_put("x.md", "---\ntitle: a: b\n---\n"),), "x.md", "invalid_yaml", at=(2, 9)
    ),
    "invalid-utf-8": Shape(
        (_put("x.md", b"---\nid: x\ntitle: caf\xe9\n---\n"),),
        "x.md",
        "not_utf8",
        at=(3, 11),
        family="unreadable_files",
    ),
    "no-read-permission": Shape(
        (_put("x.md", GOOD), _shut("x.md")), "x.md", "file_unreadable", family="unreadable_files"
    ),
    "collection-yaml": Shape(
        (_put("c/__collection.yaml", "id: c\ntitle: a: b\n"),),
        "c/__collection.yaml",
        "invalid_yaml",
        at=(2, 9),
    ),
    "duplicate-id-key": Shape(
        (_put("dupkey.md", "---\nid: dup\nid: dup2\ntitle: D\n---\n"),),
        "dupkey.md",
        "duplicate_key",
        at=(3, None),
    ),
    "id-is-a-list": Shape(
        (_put("x.md", "---\ntype: note\nid: [a, b]\ntitle: L\n---\n"),),
        "x.md",
        "id_not_text",
        at=(3, 1),
        family="undetermined_ids",
    ),
    "id-is-a-map": Shape(
        (_put("x.md", "---\nid:\n  a: b\ntitle: M\n---\n"),),
        "x.md",
        "id_not_text",
        at=(2, 1),
        family="undetermined_ids",
    ),
    "unlistable-folder": Shape(
        (_put("shut/in.md", GOOD), _shut("shut")),
        "shut",
        "folder_unreadable",
        family="unreadable_folders",
    ),
    "a-folder-named-md": Shape(
        (lambda root: (root / "x.md").mkdir(),), "x.md", "not_a_file", family="unreadable_files"
    ),
    "a-fifo": Shape(
        (lambda root: os.mkfifo(root / "x.md"),), "x.md", "not_a_file", family="unreadable_files"
    ),
    "link-out-of-the-kb": Shape((_link_out,), "out.md", "outside_kb", family="unreadable_files"),
    "a-second-hard-link": Shape((_hard_link,), "hard.md", "outside_kb", family="unreadable_files"),
    # -- the other reasons the code has ---------------------------------------
    "a-link-to-itself": Shape(
        (lambda root: (root / "x.md").symlink_to("x.md"),),
        "x.md",
        "outside_kb",
        family="unreadable_files",
    ),
    "in-an-unsearchable-folder": Shape(
        (
            _put("sub/x.md", GOOD),
            lambda root: (root / "sub").chmod(0o600),
            lambda root: (
                pytest.skip("mode 600 does not stop this user")
                if os.access(root / "sub", os.X_OK)
                else None
            ),
        ),
        "sub/x.md",
        "file_unreadable",
        family="unreadable_files",
    ),
    "utf-16": Shape(
        (_put("x.md", GOOD.encode("utf-16")),), "x.md", "utf_16", ids=[], family="unreadable_files"
    ),
    "not-utf-8-and-no-frontmatter": Shape(
        (_put("x.md", b"plain\r\ncaf\xe9\n"),),
        "x.md",
        "not_utf8",
        ids=[],
        at=(2, 4),
        family="unreadable_files",
    ),
    # Past the decoder's first chunk: the place is the file's, not the chunk's.
    "not-utf-8-far-into-the-body": Shape(
        (_put("x.md", GOOD.encode() + b"twelve bytes\r\n" * 2000 + b"ab\xff\n"),),
        "x.md",
        "not_utf8",
        at=(2007, 3),
        family="unreadable_files",
    ),
    "yaml-with-no-known-place": Shape(
        (_put("x.md", "---\nid: x\ntitle: *nowhere\n---\n"),), "x.md", "invalid_yaml"
    ),
    "no-frontmatter": Shape((_put("x.md", "# Just text\n"),), "x.md", "no_frontmatter", ids=[]),
    "an-empty-file": Shape((_put("x.md", ""),), "x.md", "no_frontmatter", ids=[]),
    "no-closing-line": Shape(
        (_put("x.md", "---\nid: x\ntitle: T\n"),), "x.md", "unclosed_frontmatter"
    ),
    "a-line-that-almost-closes": Shape(
        (_put("x.md", "---\nid: x\n----\ntext\n"),), "x.md", "bad_delimiter", at=(3, None)
    ),
    "toml": Shape((_put("x.md", '+++\nid = "x"\n+++\n'),), "x.md", "unsupported_frontmatter"),
    "root-is-a-list": Shape(
        (_put("x.md", "---\n- a\n- b\n---\n"),), "x.md", "not_a_mapping", at=(2, None)
    ),
    "collection-is-a-list": Shape(
        (_put("c/__collection.yaml", "- a\n- b\n"),),
        "c/__collection.yaml",
        "not_a_mapping",
        at=(1, None),
    ),
    "collection-duplicate-key": Shape(
        (_put("c/__collection.yaml", "id: c\ntitle: A\ntitle: B\n"),),
        "c/__collection.yaml",
        "duplicate_key",
        at=(3, None),
    ),
    "collection-id-is-a-list": Shape(
        (_put("c/__collection.yaml", "title: C\nid: [a]\n"),),
        "c/__collection.yaml",
        "id_not_text",
        at=(2, 1),
        family="undetermined_ids",
    ),
    "nested-past-the-limit": Shape(
        (_put("x.md", "---\nid: x\ndeep: " + "[" * 500 + "]" * 500 + "\n---\n"),),
        "x.md",
        "yaml_over_limit",
    ),
    # With no `type:` line too: the loader fails sorting the keys it did not know.
    "a-tagged-key-the-loader-fails-on": Shape(
        (_put("x.md", "---\nid: t\ntitle: T\n!foo k: 1\n---\n"),),
        "x.md",
        "unmodellable_key",
        ids=["t"],
        at=(4, None),
    ),
    "its-type-refuses-a-value": Shape(
        (_put("x.md", "---\nid: stated\ntype: note\ntitle: [a, b]\n---\n"),),
        "x.md",
        "refused_by_type",
        ids=["stated"],
    ),
    "its-type-refuses-a-value-and-no-id": Shape(
        (_put("x.md", "---\ntype: note\ntitle: [a, b]\n---\n"),), "x.md", "refused_by_type"
    ),
}

#: Files that load: never listed.
CLEAN: dict[str, tuple[str, str]] = {
    "states-an-id": ("ok.md", GOOD),
    "no-id": ("ok.md", "---\ntype: note\ntitle: No id here\n---\n"),
    "an-empty-id": ("ok.md", "---\nid:\ntype: note\ntitle: Empty\n---\n"),
    "explicit-key": ("ok.md", "---\n? id\n: weird\ntitle: E\n---\n"),
    "a-number": ("ok.md", "---\nid: 2024\ntitle: N\n---\n"),
    "a-tagged-key": ("ok.md", "---\nid: t\ntype: note\ntitle: T\n!foo k: 1\n---\n"),
    "a-collection": ("c/__collection.yaml", "title: C\n"),
}


@pytest.fixture
def world(tmp_path):
    root = tmp_path / KB
    root.mkdir()
    from pyrite.config import KBConfig

    made = build_world(
        tmp_path / "world", kbs=[KBConfig(name=KB, path=root, kb_type="generic")], rest=False
    )
    made.root = root
    try:
        yield made
    finally:
        for dirpath, dirnames, _names in os.walk(root):
            for name in dirnames:
                if not (Path(dirpath) / name).is_symlink():
                    (Path(dirpath) / name).chmod(0o755)
        made.close()


def _listing(world, *args: str) -> tuple[int, dict]:
    result = world.cli("ids", "unreadable", "-k", KB, *args)
    return result.exit_code, json.loads(result.stdout)


def _build(world, shape: Shape) -> None:
    for step in shape.build:
        step(world.root)


@pytest.mark.parametrize("name", SHAPES)
def test_a_file_pyrite_cannot_load_is_listed_once(world, name):
    shape = SHAPES[name]
    _put("good.md", GOOD)(world.root)
    _build(world, shape)

    code, data = _listing(world)

    assert code == 1, data
    assert data["kb"] == KB and data["count"] == 1 and data["outcome"] == "nothing", data
    [row] = data["unreadable"]
    fix = row.pop("fix")
    assert row == {
        "path": shape.path,
        "reason": shape.reason,
        "line": shape.at[0],
        "column": shape.at[1],
        "ids": shape.ids,
    }
    assert shape.path in fix and str(world.root) not in fix, fix
    assert "\n" not in fix and fix.endswith("then run `pyrite index sync`."), fix
    if shape.at[0] is not None:
        assert f"line {shape.at[0]}" in fix, fix
    assert "secret-outside-id" not in json.dumps(data)


@pytest.mark.parametrize("name", CLEAN)
def test_a_file_that_loads_is_not_listed(world, name):
    rel, text = CLEAN[name]
    _put(rel, text)(world.root)
    assert _listing(world) == (0, {"kb": KB, "unreadable": [], "count": 0, "outcome": "done"})


def test_an_empty_kb_lists_nothing(world):
    assert _listing(world) == (0, {"kb": KB, "unreadable": [], "count": 0, "outcome": "done"})


def test_what_the_walk_reads_at_another_name_or_not_at_all_is_not_listed(world):
    """An in-KB link to an entry is that entry's; a link to nothing holds no
    file (``index health`` names it under ``dangling_links``); a README is not
    an entry file."""
    _put("good.md", GOOD)(world.root)
    _put("README.md", "# Read me\n")(world.root)
    (world.root / "alias.md").symlink_to("good.md")
    (world.root / "dangling.md").symlink_to("nothing.md")
    assert _listing(world)[1]["unreadable"] == []


def test_a_broken_file_with_a_second_name_in_the_kb_is_listed_once(world):
    _put("x.md", "---\nid: x\ntitle: a: b\n---\n")(world.root)
    (world.root / "alias.md").symlink_to("x.md")
    assert [r["path"] for r in _listing(world)[1]["unreadable"]] == ["x.md"]


def test_many_files_are_each_listed_once_sorted_by_path(world):
    shapes = {
        n: s
        for n, s in SHAPES.items()
        if len(s.build) == 1 and n not in ("link-out-of-the-kb", "a-second-hard-link")
    }
    wanted = []
    for name, shape in shapes.items():
        (world.root / name).mkdir()
        shape.build[0](world.root / name)
        wanted.append((f"{name}/{shape.path}", shape.reason))
    _code, data = _listing(world)
    assert [(r["path"], r["reason"]) for r in data["unreadable"]] == sorted(wanted)


def test_text_output_shows_path_place_ids_and_fix(world):
    _put("a.md", "---\nid: x\ntitle: a: b\n---\n")(world.root)
    _put("b.md", "---\nid: stated\ntype: note\ntitle: [a, b]\n---\n")(world.root)
    _put("c.md", "text\n")(world.root)
    result = world.cli("ids", "unreadable", "-k", KB, "--format", "rich")
    assert result.exit_code == 1
    out = result.stdout
    assert "3 file(s)" in out
    assert "a.md:3:9  invalid_yaml" in out
    assert "ids: cannot be determined" in out
    assert "ids: stated" in out
    assert "ids: none" in out
    assert "Fix the YAML at line 3, column 9 of a.md, then run `pyrite index sync`." in out


def test_text_output_of_a_clean_kb_says_so(world):
    result = world.cli("ids", "unreadable", "-k", KB, "--format", "rich")
    assert result.exit_code == 0
    assert f"Pyrite can load every entry file in '{KB}'." in result.stdout


@pytest.mark.parametrize("name", ["no-such-kb", "", "  "])
def test_a_kb_that_does_not_resolve_is_an_error_not_an_empty_list(world, name):
    result = world.cli("ids", "unreadable", "-k", name)
    data = json.loads(result.stdout)
    assert result.exit_code == 1
    assert data["error_code"] == "KB_NOT_FOUND"
    assert "unreadable" not in data


@pytest.mark.parametrize(
    ("kb_yaml", "error_code"),
    [("types: [\n", "KB_CONFIG_INVALID")],
)
def test_a_kb_whose_kb_yaml_cannot_be_used_is_an_error(world, kb_yaml, error_code):
    (world.root / "kb.yaml").write_text(kb_yaml, encoding="utf-8")
    result = world.cli("ids", "unreadable", "-k", KB)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error_code"] == error_code


def _tree(top: Path) -> dict[str, tuple[int, int]]:
    out = {}
    for dirpath, dirnames, filenames in os.walk(top):
        for name in dirnames + filenames:
            st = os.lstat(Path(dirpath) / name)
            out[os.path.join(dirpath, name)] = (st.st_size, st.st_mtime_ns)
    return out


def test_it_needs_no_index_and_writes_nothing(tmp_path):
    root = tmp_path / KB
    _put("x.md", "---\nid: x\ntitle: a: b\n---\n")(root)
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (tmp_path / "home").mkdir()
    (cfg / "config.yaml").write_text(
        f"knowledge_bases:\n- name: {KB}\n  path: {root}\n"
        f"settings:\n  index_path: {tmp_path / 'idx' / 'index.db'}\n  auto_embed: false\n"
    )
    before = _tree(tmp_path)
    run = subprocess.run(
        [str(REPO / ".venv/bin/pyrite"), "ids", "unreadable", "-k", KB]
        if (REPO / ".venv/bin/pyrite").exists()
        else ["pyrite", "ids", "unreadable", "-k", KB],
        cwd=tmp_path,
        env={**os.environ, "HOME": str(tmp_path / "home"), "PYRITE_CONFIG_DIR": str(cfg)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert run.returncode == 1, run.stderr
    assert [r["path"] for r in json.loads(run.stdout)["unreadable"]] == ["x.md"]
    assert _tree(tmp_path) == before


def test_a_file_is_judged_by_the_bytes_of_one_read(world, monkeypatch):
    """The file changes right after it is read: the row says what was read."""
    from pyrite.utils.kb_files import KBFiles

    path = world.root / "x.md"
    path.write_text("---\nid: x\ntitle: a: b\n---\n", encoding="utf-8")
    real, reads = KBFiles.read_bytes, []

    def read_then_fix(self, p, **kwargs):
        raw = real(self, p, **kwargs)
        if Path(p) == path:
            reads.append(p)
            path.write_text(GOOD, encoding="utf-8")
        return raw

    monkeypatch.setattr(KBFiles, "read_bytes", read_then_fix)
    _code, data = _listing(world)
    assert [r["reason"] for r in data["unreadable"]] == ["invalid_yaml"]
    assert len(reads) == 1


def test_a_file_removed_during_the_walk_is_not_listed(world, monkeypatch):
    from pyrite.utils.kb_files import KBFiles

    path = world.root / "x.md"
    path.write_text(GOOD, encoding="utf-8")
    real = KBFiles.read_bytes

    def gone(self, p, **kwargs):
        if Path(p) == path:
            path.unlink(missing_ok=True)
        return real(self, p, **kwargs)

    monkeypatch.setattr(KBFiles, "read_bytes", gone)
    assert _listing(world)[1]["unreadable"] == []


# --- the other surfaces take ids and fix from the same function -----------------


@pytest.mark.parametrize("name", SHAPES)
def test_index_health_gives_the_same_ids_and_fix(world, name):
    shape = SHAPES[name]
    _build(world, shape)
    [listed] = _listing(world)[1]["unreadable"]

    health = json.loads(world.cli("index", "health", "-k", KB).stdout)

    rows = [
        r
        for r in health[shape.family]
        if os.path.join(world.root, r["path"]) == str(world.root / shape.path)
    ]
    assert [(r["ids"], r["fix"]) for r in rows] == [(shape.ids, listed["fix"])]


def test_index_health_never_gives_a_duplicate_key_file_its_filename_as_id(world):
    _build(world, SHAPES["duplicate-id-key"])
    health = json.loads(world.cli("index", "health", "-k", KB).stdout)
    [parse] = health["malformed_frontmatter"]  # both families stay
    [model] = health["unmodellable_frontmatter"]
    assert model["id"] is None
    assert model["ids"] is None and parse["ids"] is None
    assert model["fix"] == parse["fix"]


def test_index_health_gives_a_file_that_loads_but_takes_no_edit_its_own_id(world):
    _put("x.md", "---\nid: tagged\ntype: note\ntitle: T\n!foo k: 1\n---\n")(world.root)
    [row] = json.loads(world.cli("index", "health", "-k", KB).stdout)["unmodellable_frontmatter"]
    assert (row["id"], row["ids"]) == ("tagged", ["tagged"])
    assert "line 5 of x.md" in row["fix"]


def test_index_health_warns_of_an_id_that_is_not_text(world):
    _build(world, SHAPES["id-is-a-list"])
    world.index()
    result = world.cli("index", "health", "-k", KB)
    health = json.loads(result.stdout)
    assert (health["status"], result.exit_code) == ("warning", 0)
    [row] = health["undetermined_ids"]
    assert (row["kb"], row["line"]) == (KB, 3)
    text = world.cli("index", "health", "-k", KB, "--format", "rich").stdout
    assert "x.md" in "".join(text.split())


def test_ids_missing_points_to_the_listing_when_it_skipped_a_file(world):
    _put("x.md", "---\nid: x\ntitle: a: b\n---\n")(world.root)
    out = world.cli("ids", "missing", "-k", KB, "--format", "text").stdout
    assert f"pyrite ids unreadable -k {KB}" in out


def test_kb_meta_move_refusal_names_the_command(world):
    (world.root / "kb.yaml").write_text(
        f"name: {KB}\nkb_type: generic\ntypes:\n  note:\n    meta_fields:\n      - review_note\n",
        encoding="utf-8",
    )
    _put("ok.md", "---\nid: ok\ntype: note\ntitle: Ok\nreview_note: seen\n---\n")(world.root)
    _put("x.md", "---\nid: x\ntitle: a: b\n---\n")(world.root)
    result = world.cli("kb", "meta", "move", "-k", KB, "--dry-run")
    data = json.loads(result.stdout)
    [refused] = [s for s in data["skipped"] if s["reason"] == "undetermined_id"]
    assert f"`pyrite ids unreadable -k {KB}`" in refused["message"]


# --- the contract ---------------------------------------------------------------


def _section() -> str:
    text = CONTRACTS.read_text(encoding="utf-8")
    return text.split("## `ids unreadable`", 1)[1].split("\n## ", 1)[0]


def test_the_documented_reasons_and_fields_are_the_commands(world):
    section = _section()
    documented_fields = set(re.findall(r"^\| `([a-z0-9_]+)` \|", section, re.M))
    documented_reasons = set(re.findall(r"^\| [^`|][^|]* \| `([a-z0-9_]+)` \|", section, re.M))
    fields = {"path", "reason", "line", "column", "ids", "fix"}
    reasons = {shape.reason for shape in SHAPES.values()}
    assert documented_fields == fields
    assert documented_reasons == reasons

    from pyrite.storage.unloadable import FIXES

    assert set(FIXES) == reasons, "a reason with no shape here, or no row in the docs"

    _put("x.md", "---\ntitle: a: b\n---\n")(world.root)
    [row] = _listing(world)[1]["unreadable"]
    assert set(row) == fields


def test_the_documented_example_is_what_the_command_prints(world):
    """Principle 9: the page's example runs. Its file, then its answer."""
    section = _section()
    source = re.search(r"```markdown\n(.*?)```", section, re.S).group(1)
    answer = json.loads(re.search(r"```json\n(.*?)```", section, re.S).group(1))
    assert f"pyrite ids unreadable -k {KB}" in section
    _put("people/ada.md", source)(world.root)
    assert _listing(world) == (1, answer)
