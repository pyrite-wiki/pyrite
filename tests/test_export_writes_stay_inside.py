"""Every file an export writes lands inside the folder the operator chose.

The exports (``pyrite export collection``, ``pyrite export site`` and its
``--init`` scaffold, the KB export behind export-to-repo) and ``pyrite init``'s
``kb.yaml`` write through one writer, ``pyrite.utils.no_follow.NoFollowWriter``.
An existing link at an output path -- the file itself (a symbolic link,
dangling or not, or a file with more than one hard link) or any folder between
the chosen folder and the file -- is refused with ``UNSAFE_DESTINATION``, and
the link's target is unchanged. The chosen folder may itself be a link: that
choice is the operator's and is followed.

Each refusal cell asserts on the outside target's bytes (before == after) and,
for a dangling link, that the target was not created.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
import typer
from typer.testing import CliRunner

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.exceptions import UnsafeDestinationError
from pyrite.models.core_types import NoteEntry
from pyrite.renderers.quartz import export_site, scaffold_quartz_project
from pyrite.services.export_service import ExportService
from tests._world import build_world

REPO = Path(__file__).resolve().parent.parent
VICTIM_TEXT = "outside the chosen folder: unchanged\n"


def _victim(tmp_path: Path, name: str = "victim.txt") -> Path:
    outside = tmp_path / "outside"
    outside.mkdir(exist_ok=True)
    target = outside / name
    target.write_text(VICTIM_TEXT)
    return target


def _outside_dir(tmp_path: Path) -> Path:
    d = tmp_path / "outside-dir"
    d.mkdir()
    return d


def _plant(at: Path, kind: str, tmp_path: Path) -> Path:
    """Put a link of `kind` at `at`; return the outside path it reaches."""
    at.parent.mkdir(parents=True, exist_ok=True)
    if kind == "symlink":
        target = _victim(tmp_path)
        at.symlink_to(target)
    elif kind == "dangling":
        target = tmp_path / "outside" / "not-there.txt"
        target.parent.mkdir(exist_ok=True)
        at.symlink_to(target)
    elif kind == "hardlink":
        target = _victim(tmp_path)
        os.link(target, at)
    else:  # pragma: no cover
        raise AssertionError(kind)
    return target


def _assert_untouched(target: Path, kind: str) -> None:
    if kind == "dangling":
        assert not target.exists(), "a dangling link was followed"
    else:
        assert target.read_text() == VICTIM_TEXT


def _entries():
    return [
        NoteEntry(id="a", title="A", body="A body"),
        NoteEntry(id="b", title="B", body="B body"),
    ]


def _tree(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()[:16]
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


LINK_KINDS = ["symlink", "dangling", "hardlink"]


# ---------------------------------------------------------------------------
# Collection export
# ---------------------------------------------------------------------------


class TestCollectionExport:
    @pytest.mark.parametrize("kind", LINK_KINDS)
    @pytest.mark.parametrize("name", ["a.md", "_manifest.md"])
    def test_a_link_at_an_output_file_is_refused(self, tmp_path, kind, name):
        out = tmp_path / "out"
        target = _plant(out / name, kind, tmp_path)
        with pytest.raises(UnsafeDestinationError):
            ExportService.export_collection_entries(_entries(), out)
        _assert_untouched(target, kind)

    @pytest.mark.control(reason="the chosen folder may be a link: the operator's choice")
    def test_a_chosen_folder_that_is_a_link_is_followed(self, tmp_path):
        real = tmp_path / "real"
        real.mkdir()
        (tmp_path / "chosen").symlink_to(real, target_is_directory=True)
        ExportService.export_collection_entries(_entries(), tmp_path / "chosen")
        assert (real / "_manifest.md").is_file()


# ---------------------------------------------------------------------------
# Site export and its scaffold
# ---------------------------------------------------------------------------


class TestSiteExport:
    @pytest.mark.parametrize("kind", LINK_KINDS)
    @pytest.mark.parametrize("rel", ["note/a.md", "note/index.md", "index.md"])
    def test_a_link_at_an_output_file_is_refused(self, tmp_path, kind, rel):
        out = tmp_path / "out"
        target = _plant(out / rel, kind, tmp_path)
        with pytest.raises(UnsafeDestinationError):
            export_site(_entries(), out, kb_name="k")
        _assert_untouched(target, kind)

    def test_a_link_at_an_entry_type_folder_is_refused(self, tmp_path):
        out = tmp_path / "out"
        out.mkdir()
        outside = _outside_dir(tmp_path)
        (out / "note").symlink_to(outside, target_is_directory=True)
        with pytest.raises(UnsafeDestinationError):
            export_site(_entries(), out, kb_name="k")
        assert list(outside.iterdir()) == []

    def test_a_link_at_the_content_folder_under_the_chosen_folder_is_refused(self, tmp_path):
        chosen = tmp_path / "site"
        chosen.mkdir()
        outside = _outside_dir(tmp_path)
        (chosen / "content").symlink_to(outside, target_is_directory=True)
        with pytest.raises(UnsafeDestinationError):
            export_site(_entries(), chosen / "content", kb_name="k", inside=chosen)
        assert list(outside.iterdir()) == []


class TestScaffold:
    @pytest.mark.parametrize("kind", LINK_KINDS)
    @pytest.mark.parametrize(
        "rel",
        ["package.json", "quartz.config.ts", "quartz.layout.ts", ".github/workflows/deploy.yml"],
    )
    def test_a_link_at_a_scaffold_file_is_refused(self, tmp_path, kind, rel):
        out = tmp_path / "out"
        target = _plant(out / rel, kind, tmp_path)
        with pytest.raises(UnsafeDestinationError):
            scaffold_quartz_project(out, kb_name="k")
        _assert_untouched(target, kind)

    @pytest.mark.parametrize("folder", [".github", ".github/workflows"])
    def test_a_link_at_a_scaffold_folder_is_refused(self, tmp_path, folder):
        out = tmp_path / "out"
        (out / folder).parent.mkdir(parents=True, exist_ok=True)
        outside = _outside_dir(tmp_path)
        (out / folder).symlink_to(outside, target_is_directory=True)
        with pytest.raises(UnsafeDestinationError):
            scaffold_quartz_project(out, kb_name="k")
        assert list(outside.rglob("*")) == []


class TestExportCli:
    @pytest.fixture
    def world(self, tmp_path):
        kb = tmp_path / "kb"
        (kb / "notes").mkdir(parents=True)
        (kb / "notes" / "a.md").write_text("---\nid: a\ntitle: A\ntype: note\n---\nA body\n")
        world = build_world(tmp_path / "world", kbs=[KBConfig(name="k", path=kb)], rest=False)
        try:
            yield world
        finally:
            world.close()

    @pytest.mark.parametrize("init", [True, False])
    def test_a_content_folder_that_is_a_link_is_refused(self, world, tmp_path, init):
        site = tmp_path / "site"
        site.mkdir()
        if not init:
            (site / "quartz.config.ts").write_text("// existing project\n")
        outside = _outside_dir(tmp_path)
        (site / "content").symlink_to(outside, target_is_directory=True)
        args = ["export", "site", "-k", "k", "-o", str(site)] + (["--init"] if init else [])
        result = world.cli(*args)
        assert result.exit_code != 0, result.output
        assert "link" in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert list(outside.iterdir()) == []

    def test_a_link_at_a_collection_file_is_refused_on_the_cli(self, world, tmp_path):
        out = tmp_path / "coll"
        target = _plant(out / "a.md", "symlink", tmp_path)
        result = world.cli("export", "collection", "q:type:note", "-k", "k", "-o", str(out))
        assert result.exit_code != 0, result.output
        assert "link" in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)
        _assert_untouched(target, "symlink")


# ---------------------------------------------------------------------------
# KB export (export_kb_to_directory)
# ---------------------------------------------------------------------------


class TestKBExport:
    @pytest.fixture
    def world(self, tmp_path):
        kb = tmp_path / "kb"
        (kb / "notes").mkdir(parents=True)
        (kb / "kb.yaml").write_text("name: k\n")
        (kb / "notes" / "a.md").write_text("---\nid: a\ntitle: A\ntype: note\n---\nA body\n")
        world = build_world(tmp_path / "world", kbs=[KBConfig(name="k", path=kb)], rest=False)
        try:
            yield world
        finally:
            world.close()

    def _export(self, world, target):
        return ExportService(world.config, world.db).export_kb_to_directory("k", target)

    @pytest.mark.parametrize(
        "kind",
        [
            pytest.param("symlink", marks=pytest.mark.control(reason="held before this change")),
            pytest.param("dangling", marks=pytest.mark.control(reason="held before this change")),
            "hardlink",
        ],
    )
    @pytest.mark.parametrize("rel", ["note/a.md", "kb.yaml"])
    def test_a_link_at_an_output_file_is_refused(self, world, tmp_path, kind, rel):
        out = tmp_path / "out"
        target = _plant(out / rel, kind, tmp_path)
        with pytest.raises(UnsafeDestinationError):
            self._export(world, out)
        _assert_untouched(target, kind)

    @pytest.mark.control(reason="held before this change; kept as the KB export's folder cell")
    def test_a_link_at_an_entry_type_folder_is_refused(self, world, tmp_path):
        out = tmp_path / "out"
        out.mkdir()
        outside = _outside_dir(tmp_path)
        (out / "note").symlink_to(outside, target_is_directory=True)
        with pytest.raises(UnsafeDestinationError):
            self._export(world, out)
        assert list(outside.iterdir()) == []


# ---------------------------------------------------------------------------
# pyrite init: kb.yaml
# ---------------------------------------------------------------------------


@pytest.mark.cli
class TestInitKbYaml:
    @pytest.fixture
    def run_init(self, tmp_path):
        world = build_world(tmp_path / "world", kbs=[], rest=False)

        def run(kb_path: Path, *extra: str):
            return world.cli("init", "--template", "empty", "--path", str(kb_path), *extra)

        try:
            yield run
        finally:
            world.close()

    @pytest.mark.parametrize("kind", ["symlink", "dangling"])
    def test_a_link_at_kb_yaml_is_refused(self, run_init, tmp_path, kind):
        kb_path = tmp_path / "newkb"
        target = _plant(kb_path / "kb.yaml", kind, tmp_path)
        result = run_init(kb_path, "--format", "json")
        assert result.exit_code != 0, result.output
        assert json.loads(result.output)["error_code"] == "UNSAFE_DESTINATION"
        _assert_untouched(target, kind)

    @pytest.mark.control(reason="a plain existing kb.yaml stays the idempotent no-op")
    def test_an_existing_kb_yaml_is_still_left_alone(self, run_init, tmp_path):
        kb_path = tmp_path / "kb"
        kb_path.mkdir()
        (kb_path / "kb.yaml").write_text("name: existing\n")
        result = run_init(kb_path)
        assert result.exit_code == 0
        assert (kb_path / "kb.yaml").read_text() == "name: existing\n"


# ---------------------------------------------------------------------------
# Normal output is unchanged (digests recorded from the base before this change)
# ---------------------------------------------------------------------------


class TestNormalOutputUnchanged:
    @pytest.mark.control(reason="golden: output bytes recorded on the base")
    def test_collection_export_output(self, tmp_path):
        ExportService.export_collection_entries(_entries(), tmp_path / "out", title="T")
        assert _tree(tmp_path / "out") == GOLDEN_COLLECTION

    @pytest.mark.control(reason="golden: output bytes recorded on the base")
    def test_site_export_and_scaffold_output(self, tmp_path):
        out = tmp_path / "site"
        scaffold_quartz_project(out, kb_name="k")
        export_site(_entries(), out / "content", kb_name="k", kb_description="d")
        assert _tree(out) == GOLDEN_SITE

    @pytest.mark.control(reason="golden: output bytes recorded on the base")
    def test_init_kb_yaml_output(self, tmp_path):
        world = build_world(tmp_path / "world", kbs=[], rest=False)
        try:
            result = world.cli(
                "init", "--template", "software", "--path", str(tmp_path / "kb"), "--name", "g"
            )
        finally:
            world.close()
        assert result.exit_code == 0, result.output
        assert _tree(tmp_path / "kb") == GOLDEN_INIT


# sha256[:16] of each file, recorded by running these exports on the base
# before the writer changed (plain Path.write_text / dump_yaml_file).
GOLDEN_COLLECTION = {
    "_manifest.md": "e2d712fca85c3218",
    "a.md": "d3954deac44ce1dd",
    "b.md": "4f5a90c53e4bda2f",
}
GOLDEN_SITE = {
    ".github/workflows/deploy.yml": "44317d86a1f738c2",
    "content/index.md": "41a293bde44f98c3",
    "content/note/a.md": "f646f7516b045c35",
    "content/note/b.md": "5c192c57eac75bbb",
    "content/note/index.md": "800b13a2d95fc5dc",
    "package.json": "936bcd4f69bb0702",
    "quartz.config.ts": "063f3cf461e09b58",
    "quartz.layout.ts": "00bb81d0ee1cf469",
}
# #1861 added `kb_type: software` after `name:` (base hash 1572cd5af6c6370b).
# #669 adds `protocol` after `docs` in component kinds (previous hash 72c252ed79cc26c8).
GOLDEN_INIT = {"kb.yaml": "edc61c85b3dd1933"}


# ---------------------------------------------------------------------------
# Structure: the three files write only through the shared writer
# ---------------------------------------------------------------------------

WRITER_FILES = [
    "pyrite/services/export_service.py",
    "pyrite/renderers/quartz.py",
    "pyrite/cli/init_command.py",
]
FORBIDDEN_CALLS = {
    "open",
    "write_text",
    "write_bytes",
    "dump_yaml_file",
    "copy",
    "copy2",
    "copyfile",
    "copytree",
}
# `pyrite init` makes the KB's own folders with mkdir (a new KB's layout, not
# an export's output); kb.yaml, the one file it writes, goes through the writer.
MKDIR_ALLOWED = {"pyrite/cli/init_command.py"}


def _calls(path: str) -> list[tuple[str, int]]:
    tree = ast.parse((REPO / path).read_text(), filename=path)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = (
                f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            )
            found.append((name, node.lineno))
    return found


@pytest.mark.parametrize("path", WRITER_FILES)
def test_no_plain_writer_outside_the_shared_one(path):
    bad = [(n, ln) for n, ln in _calls(path) if n in FORBIDDEN_CALLS]
    if path not in MKDIR_ALLOWED:
        bad += [(n, ln) for n, ln in _calls(path) if n == "mkdir"]
    assert bad == [], f"{path} writes outside NoFollowWriter: {bad}"


# ---------------------------------------------------------------------------
# The writer itself
# ---------------------------------------------------------------------------


class TestNoFollowWriter:
    @pytest.mark.parametrize("rel", ["../escape.txt", "a/../../escape.txt", "/abs.txt"])
    def test_a_name_leading_out_of_the_folder_is_refused(self, tmp_path, rel):
        from pyrite.utils.no_follow import NoFollowWriter

        (tmp_path / "chosen").mkdir()
        with pytest.raises(UnsafeDestinationError):
            NoFollowWriter(tmp_path / "chosen").put_text(rel, "x")
        assert not (tmp_path / "escape.txt").exists()
        assert not Path("/abs.txt").exists()

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX only")
    def test_a_fifo_at_the_name_is_refused_without_blocking(self, tmp_path):
        from pyrite.utils.no_follow import NoFollowWriter

        (tmp_path / "chosen").mkdir()
        os.mkfifo(tmp_path / "chosen" / "f.md")
        with pytest.raises(UnsafeDestinationError):
            NoFollowWriter(tmp_path / "chosen").put_text("f.md", "x")

    @pytest.mark.control(reason="a re-export over its own files replaces their bytes")
    def test_an_existing_regular_file_is_overwritten(self, tmp_path):
        from pyrite.utils.no_follow import NoFollowWriter

        (tmp_path / "chosen").mkdir()
        (tmp_path / "chosen" / "a.md").write_text("old and longer content")
        NoFollowWriter(tmp_path / "chosen").put_text("a.md", "new")
        assert (tmp_path / "chosen" / "a.md").read_text() == "new"

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX only")
    def test_a_fifo_with_a_reader_is_refused(self, tmp_path):
        from pyrite.utils.no_follow import NoFollowWriter

        (tmp_path / "chosen").mkdir()
        fifo = tmp_path / "chosen" / "f.md"
        os.mkfifo(fifo)
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        try:
            with pytest.raises(UnsafeDestinationError):
                NoFollowWriter(tmp_path / "chosen").put_text("f.md", "x")
            assert os.read(reader, 10) == b""
        finally:
            os.close(reader)
