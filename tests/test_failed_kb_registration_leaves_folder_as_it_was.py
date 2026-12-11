"""A KB registration that fails at any step leaves the folder as it was.

Registering a folder (``pyrite kb add --type``, ``pyrite kb create``, REST
``POST /api/kbs``, MCP ``kb_registry_add``) is one unit from the first folder
it makes to the registry row. When any step fails, whether a check refuses, a
write meets a concurrent change, the disk faults, or the registry write fails,
the registration removes what it created before it answers: no ``kb.yaml``, no
preset folder or template, no folder it made to hold the KB, no registry row.
What the operator had there (their files, a preset folder that was already a
folder) stays. The next attempt applies the preset in full.

A refusal carries one code for its class on every surface: a link out of the
folder ``OUTSIDE_KB_ROOT``, a folder the OS will not look into
``KB_UNREADABLE``, a write that met a change ``CONFLICT`` (retryable), and a
preset path that is not a folder ``PATH_EXISTS``, including a file reached
through a link and a link loop.

The expected listings are read from the disk (names, kinds, bytes), before
against after, and the "in full" listing from a clean registration of an empty
folder, never from the preset code under test. Faults are injected at
``KBFiles`` (the one writer into the KB) and at the config's in-memory
registry, both outside the services the surfaces drive.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from pyrite.config import PyriteConfig
from pyrite.services.access_policy import Principal
from pyrite.utils.kb_files import KBFiles
from tests._world import build_world
from tests.test_refused_kb_registration_writes_nothing import (
    KB_NAME,
    SQUATTER,
    _listing,
    _registered,
    _shipped_presets,
)

#: The steps after the first write where a registration can fail.
POSITIONS = [
    "second-folder",
    "first-template",
    pytest.param(
        "kb-yaml",
        marks=pytest.mark.control(
            reason="dev writes kb.yaml first, so a fault there wrote nothing; kept for "
            "the order where kb.yaml comes last"
        ),
    ),
    "registry",
]


class DiskFaultError(OSError):
    """The disk failing on cue."""


def _fault_for(kind: str) -> BaseException:
    if kind == "concurrent":
        return FileExistsError(errno.EEXIST, "made by someone else meanwhile")
    return DiskFaultError(errno.EIO, "Input/output error")


@pytest.fixture
def inject(monkeypatch):
    """``inject(position, kind, after=False)``: the registration fails at that
    step, once; with ``after``, the real step runs to completion first and
    then raises (a fault after the file is published, say a folder fsync)."""

    def arm(position: str, kind: str = "disk", *, after: bool = False) -> None:
        exc = _fault_for(kind)
        fired = []
        if position == "second-folder":
            real = KBFiles.make_dirs
            calls = []

            def make_dirs(self, path, **kw):
                calls.append(path)
                if len(calls) == 2 and not fired:
                    fired.append(path)
                    if after:
                        real(self, path, **kw)
                    raise exc
                return real(self, path, **kw)

            monkeypatch.setattr(KBFiles, "make_dirs", make_dirs)
        elif position in ("first-template", "kb-yaml"):
            real_write = KBFiles.write_bytes

            def write_bytes(self, path, *a, **k):
                is_yaml = Path(path).name == "kb.yaml"
                if not fired and is_yaml == (position == "kb-yaml"):
                    fired.append(path)
                    if after:
                        real_write(self, path, *a, **k)
                    raise exc
                return real_write(self, path, *a, **k)

            monkeypatch.setattr(KBFiles, "write_bytes", write_bytes)
        else:
            assert position == "registry"

            real_register = PyriteConfig.register_db_kbs

            def register_db_kbs(self, db_kbs):
                if not fired:
                    fired.append(db_kbs)
                    raise exc
                return real_register(self, db_kbs)

            monkeypatch.setattr(PyriteConfig, "register_db_kbs", register_db_kbs)

    yield arm
    monkeypatch.undo()


@pytest.fixture
def world(tmp_path):
    """``world(rest=...)``: a world whose network callers may register under
    ``roots``; returned with ``roots``."""
    made = []
    roots = (tmp_path / "roots").resolve()
    roots.mkdir(parents=True)

    def make(rest: bool = False):
        w = build_world(tmp_path / "w", kbs=[], settings={"kb_roots": [str(roots)]}, rest=rest)
        made.append(w)
        return w, roots

    yield make
    for w in made:
        w.close()


def _clean_listing(tmp_path: Path, preset: str) -> list:
    """What registering an empty folder with ``preset`` gives, with no fault."""
    clean = tmp_path / "clean" / KB_NAME
    clean.mkdir(parents=True)
    ref = build_world(tmp_path / "clean-w", kbs=[], rest=False)
    try:
        ok = ref.cli("kb", "add", str(clean), "--name", KB_NAME, "--type", preset)
        assert ok.exit_code == 0, ok.output
    finally:
        ref.close()
    return _listing(clean)


def _cli_add(w, kb: Path, preset: str):
    r = w.cli("kb", "add", str(kb), "--name", KB_NAME, "--type", preset)
    return r.exit_code, r.output


# -- L2: a fault after any write leaves the folder as it was ----------------------


@pytest.mark.parametrize("position", POSITIONS)
@pytest.mark.parametrize("preset", list(_shipped_presets()))
def test_a_fault_after_a_write_leaves_the_folder_as_it_was(
    world, inject, tmp_path, preset, position
):
    w, roots = world()
    kb = roots / KB_NAME
    kb.mkdir()
    before = _listing(kb)

    inject(position)
    code, output = _cli_add(w, kb, preset)

    assert code != 0, output
    assert _listing(kb) == before, f"the failed registration left files ({position})"
    assert not _registered(w), "a registry row was left"
    assert w.config.get_kb(KB_NAME) is None

    # The next attempt applies the preset in full.
    code, output = _cli_add(w, kb, preset)
    assert code == 0, output
    assert _registered(w)
    assert _listing(kb) == _clean_listing(tmp_path, preset)


@pytest.mark.parametrize("position", ["second-folder", "first-template", "kb-yaml"])
@pytest.mark.parametrize("preset", list(_shipped_presets()))
def test_a_step_that_completes_and_then_raises_is_unwound_too(
    world, inject, tmp_path, preset, position
):
    """What a step creates is recorded before the step can raise: a folder
    made, or a file published, by a call that then fails is removed too."""
    w, roots = world()
    kb = roots / KB_NAME
    kb.mkdir()
    before = _listing(kb)

    inject(position, after=True)
    code, output = _cli_add(w, kb, preset)

    assert code != 0, output
    assert _listing(kb) == before, f"the step's own creation was left ({position})"
    assert not _registered(w)

    code, output = _cli_add(w, kb, preset)
    assert code == 0, output
    assert _listing(kb) == _clean_listing(tmp_path, preset)


# -- a create that loses the race claims nothing ------------------------------------
#
# Another writer makes the very name the registration is about to create, with
# the very bytes it would write (or an empty folder), between the check and the
# create. The exclusive create is refused, or the folder is found there; either
# way the call did not create it, so no later failure may remove it.


def _then_fail_at_kb_yaml(monkeypatch, before_write=None):
    """Fail the registration at its last write (kb.yaml), after ``before_write``
    (called with the path and bytes of every other write) has run."""
    real_write = KBFiles.write_bytes

    def write_bytes(self, path, data, *a, **k):
        if Path(path).name == "kb.yaml":
            raise DiskFaultError(errno.EIO, "Input/output error")
        if before_write is not None:
            before_write(Path(path), data)
        return real_write(self, path, data, *a, **k)

    monkeypatch.setattr(KBFiles, "write_bytes", write_bytes)


def test_an_identical_kb_yaml_made_meanwhile_survives(world, monkeypatch):
    w, roots = world()
    kb = roots / KB_NAME
    kb.mkdir()
    real_write = KBFiles.write_bytes
    theirs = []

    def write_bytes(self, path, data, *a, **k):
        if Path(path).name == "kb.yaml":
            Path(path).write_bytes(data)  # the same bytes, by another writer
            theirs.append(data)
        return real_write(self, path, data, *a, **k)

    monkeypatch.setattr(KBFiles, "write_bytes", write_bytes)
    code, output = _cli_add(w, kb, "task")

    assert code != 0, output
    assert "CONFLICT" in output, output
    assert (kb / "kb.yaml").read_bytes() == theirs[0], "another writer's kb.yaml was removed"
    assert not _registered(w)


def test_an_identical_template_made_meanwhile_survives(world, monkeypatch):
    w, roots = world()
    kb = roots / KB_NAME
    kb.mkdir()
    real_write = KBFiles.write_bytes
    theirs = {}

    def write_bytes(self, path, data, *a, **k):
        if Path(path).parent.name == "_templates" and not theirs:
            Path(path).write_bytes(data)  # the same bytes, by another writer
            theirs[Path(path)] = data
        return real_write(self, path, data, *a, **k)

    monkeypatch.setattr(KBFiles, "write_bytes", write_bytes)
    code, output = _cli_add(w, kb, "task")

    assert code != 0, output
    assert "CONFLICT" in output, output
    [(path, data)] = theirs.items()
    assert path.read_bytes() == data, "another writer's template was removed"
    assert not _registered(w)


def test_an_empty_folder_made_meanwhile_survives(world, monkeypatch):
    w, roots = world()
    kb = roots / KB_NAME
    kb.mkdir()
    real = KBFiles.make_dirs
    theirs = []

    def make_dirs(self, path, **kw):
        if not theirs:
            Path(path).mkdir()  # an empty folder, by another writer
            theirs.append(Path(path))
        return real(self, path, **kw)

    monkeypatch.setattr(KBFiles, "make_dirs", make_dirs)
    _then_fail_at_kb_yaml(monkeypatch)
    code, output = _cli_add(w, kb, "software")

    assert code != 0, output
    assert theirs[0].is_dir(), "another writer's empty folder was removed"
    assert sorted(p.name for p in kb.iterdir()) == [theirs[0].name]
    assert not _registered(w)


@pytest.mark.control(
    reason="dev never removed a KB folder; red against the round-2 head f5d8bd5, "
    "which recorded the folder before its mkdir"
)
def test_a_kb_folder_made_meanwhile_survives(world, monkeypatch):
    """The folder to hold the KB, made by another writer between the check and
    the registration's own mkdir, is not the registration's to remove."""
    w, roots = world()
    kb = roots / "a" / "b" / KB_NAME
    real_mkdir = Path.mkdir
    theirs = []

    def mkdir(self, *a, **k):
        if self == kb and not theirs:
            real_mkdir(self, parents=True)  # by another writer, empty
            theirs.append(self)
        return real_mkdir(self, *a, **k)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    _then_fail_at_kb_yaml(monkeypatch)
    r = w.cli("kb", "create", "--name", KB_NAME, "--path", str(kb), "--type", "task")

    assert r.exit_code != 0, r.output
    assert theirs and kb.is_dir(), "another writer's KB folder was removed"
    assert list(kb.iterdir()) == [], "the registration's own files were left"
    assert not _registered(w)


def test_a_file_made_meanwhile_at_a_recorded_name_is_kept(world, monkeypatch):
    """Recording before the write never takes someone else's file: a kb.yaml
    that appears between the check and the write refuses the write
    (``CONFLICT``) and stays as its writer left it."""
    w, roots = world()
    kb = roots / KB_NAME
    kb.mkdir()
    real_write = KBFiles.write_bytes

    def write_bytes(self, path, *a, **k):
        if Path(path).name == "kb.yaml":
            Path(path).write_bytes(SQUATTER)
        return real_write(self, path, *a, **k)

    monkeypatch.setattr(KBFiles, "write_bytes", write_bytes)
    code, output = _cli_add(w, kb, "task")

    assert code != 0, output
    assert "CONFLICT" in output, output
    assert _listing(kb) == [("kb.yaml", "file", SQUATTER)]
    assert not _registered(w)


def test_operator_files_and_folders_already_there_survive_the_unwind(world, inject):
    """Only what the registration created is removed: a preset folder that was
    already a folder, and the operator's files in it and beside it, stay."""
    w, roots = world()
    kb = roots / KB_NAME
    (kb / "adrs").mkdir(parents=True)
    (kb / "adrs" / "0001.md").write_bytes(SQUATTER)
    (kb / "notes.txt").write_bytes(SQUATTER)
    (kb / "designs").mkdir()  # an empty folder of the operator's
    before = _listing(kb)

    inject("first-template")
    code, output = _cli_add(w, kb, "software")

    assert code != 0, output
    assert _listing(kb) == before
    assert not _registered(w)


def test_a_template_changed_since_it_was_written_is_kept(world, monkeypatch):
    """The unwind removes a file only if its bytes are still the ones written
    (ADR-0042): a template someone rewrote meanwhile stays."""
    w, roots = world()
    kb = roots / KB_NAME
    kb.mkdir()
    real_write = KBFiles.write_bytes
    written = []

    def write_bytes(self, path, data, *a, **k):
        if Path(path).name == "kb.yaml":
            # Someone rewrites the first template, then the last write faults.
            written[0].write_bytes(b"the operator's edit\n")
            raise DiskFaultError(errno.EIO, "Input/output error")
        out = real_write(self, path, data, *a, **k)
        written.append(Path(path))
        return out

    monkeypatch.setattr(KBFiles, "write_bytes", write_bytes)
    code, output = _cli_add(w, kb, "task")

    assert code != 0, output
    assert written, "no template was written before the fault"
    assert written[0].read_bytes() == b"the operator's edit\n"
    assert not (kb / "kb.yaml").exists()
    assert not _registered(w)


# -- L3: a folder the registration made is removed on failure --------------------


@pytest.mark.parametrize("surface", ["cli-create", "rest", "mcp"])
@pytest.mark.parametrize("position", ["second-folder", "registry"])
def test_a_folder_made_for_the_kb_is_removed_when_a_later_step_fails(
    world, inject, surface, position
):
    """Registering a path that did not exist (two folders missing above it)
    and failing later leaves none of them; the parent that existed stays."""
    w, roots = world(rest=surface == "rest")
    (roots / "keep.txt").write_bytes(SQUATTER)
    kb = roots / "a" / "b" / KB_NAME
    before = _listing(roots)

    # A concurrent change, so every surface answers a stated code (a raw disk
    # fault is a server error, whose REST answer the test client re-raises).
    inject(position, "concurrent")
    if surface == "cli-create":
        r = w.cli("kb", "create", "--name", KB_NAME, "--path", str(kb), "--type", "task")
        assert r.exit_code != 0, r.output
    elif surface == "rest":
        r = w.client.post("/api/kbs", json={"name": KB_NAME, "path": str(kb), "kb_type": "task"})
        assert r.status_code >= 400, r.text
    else:
        r = w.mcp("admin")._dispatch_tool(
            "kb_registry_add",
            {"name": KB_NAME, "path": str(kb), "kb_type": "task"},
            client_kind="local",
            client_id="c",
            principal=Principal.local(),
        )
        assert "error_code" in r, r

    assert _listing(roots) == before, "folders the registration made were left"
    assert not _registered(w)


@pytest.mark.parametrize("why", ["reserved", "already-registered"])
def test_kb_create_refused_on_the_name_makes_no_folder(world, why):
    """``pyrite kb create`` makes its folder inside the registration, so a
    refusal on the name leaves no folder."""
    w, roots = world()
    name = KB_NAME
    if why == "already-registered":
        other = roots / "other"
        other.mkdir()
        assert w.cli("kb", "add", str(other), "--name", KB_NAME).exit_code == 0
    else:
        from pyrite.services.kb_names import RESERVED_KB_NAMES

        name = sorted(RESERVED_KB_NAMES)[0]
    before = _listing(roots)

    kb = roots / "a" / "new"
    r = w.cli("kb", "create", "--name", name, "--path", str(kb))

    assert r.exit_code != 0, r.output
    assert _listing(roots) == before


@pytest.mark.control(reason="a gap test: kb create --type succeeding end to end, right on dev")
def test_kb_create_with_a_type_applies_the_preset_end_to_end(world, tmp_path):
    w, roots = world()
    kb = roots / "a" / KB_NAME
    r = w.cli("kb", "create", "--name", KB_NAME, "--path", str(kb), "--type", "software")
    assert r.exit_code == 0, r.output
    assert _registered(w)
    assert _listing(kb) == _clean_listing(tmp_path, "software")


# -- write faults: one code on every surface ---------------------------------------


def _register(w, surface: str, kb: Path, preset: str) -> tuple[str | None, str]:
    """The code and message ``surface`` answers for registering ``kb``."""
    if surface == "cli":
        import re

        code, output = _cli_add(w, kb, preset)
        assert code != 0, output
        found = re.search(r"ERROR \[([A-Z_]+)\]:", output)
        return (found.group(1) if found else None), output
    if surface == "rest":
        r = w.client.post("/api/kbs", json={"name": KB_NAME, "path": str(kb), "kb_type": preset})
        assert r.status_code >= 400, r.text
        detail = r.json().get("detail") or r.json()
        if isinstance(detail, dict):
            return detail.get("code"), r.text
        return None, r.text
    principal = Principal.user(1, "admin") if surface == "mcp-network" else Principal.local()
    r = w.mcp("admin")._dispatch_tool(
        "kb_registry_add",
        {"name": KB_NAME, "path": str(kb), "kb_type": preset},
        client_kind=principal.kind,
        client_id="c",
        principal=principal,
    )
    return r.get("error_code"), repr(r)


SURFACES = ["cli", "rest", "mcp-network", "mcp-local"]


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("position", ["second-folder", "kb-yaml"])
def test_a_write_that_met_a_change_answers_conflict_everywhere(world, inject, surface, position):
    w, roots = world(rest=surface == "rest")
    kb = roots / KB_NAME
    kb.mkdir()
    before = _listing(kb)

    inject(position, "concurrent")
    code, message = _register(w, surface, kb, "software")

    assert code == "CONFLICT", (code, message)
    assert str(roots) not in message, "the answer names a server path"
    assert _listing(kb) == before
    assert not _registered(w)


# -- L1: the other preset refusals carry their class's code on every surface -------


@pytest.fixture
def unreadable(monkeypatch):
    """The OS refuses to look up ``adrs`` in any KB folder (a folder this
    process cannot search); root ignores permission bits, so the refusal is
    made at the stat."""
    from pyrite.utils import kb_files

    real_stat = os.stat

    def stat(path, *a, **k):
        if Path(os.fspath(path)).name == "adrs":
            raise PermissionError(errno.EACCES, "Permission denied", os.fspath(path))
        return real_stat(path, *a, **k)

    def arm() -> None:
        monkeypatch.setattr(kb_files.os, "stat", stat)

    yield arm
    monkeypatch.undo()


def _refusal_cases() -> list:
    """``(refusal, surface)``; the CLI and REST already answered by class."""
    return [
        pytest.param(
            refusal,
            surface,
            marks=[pytest.mark.control(reason="the CLI and REST answer by class on dev")]
            if surface in ("cli", "rest")
            else [],
        )
        for refusal in ["OUTSIDE_KB_ROOT", "KB_UNREADABLE"]
        for surface in SURFACES
    ]


@pytest.mark.parametrize(("refusal", "surface"), _refusal_cases())
def test_a_preset_refusal_carries_its_class_code_on_every_surface(
    world, unreadable, tmp_path, surface, refusal
):
    w, roots = world(rest=surface == "rest")
    kb = roots / KB_NAME
    kb.mkdir()
    if refusal == "OUTSIDE_KB_ROOT":
        outside = tmp_path / "outside"
        outside.mkdir()
        (kb / "_templates").symlink_to(outside, target_is_directory=True)
    else:
        unreadable()
    before = _listing(kb)

    code, message = _register(w, surface, kb, "software")

    assert code == refusal, (code, message)
    assert str(roots) not in message, "the answer names a server path"
    assert _listing(kb) == before
    assert not _registered(w)
    if surface.startswith("mcp"):
        assert "'legacy_error_code': 'CONFLICT'" in message, message


# -- L4: a preset path that is not a folder, however reached, is PATH_EXISTS --------


def _point(kb: Path, form: str) -> None:
    """Make ``adrs`` in ``kb`` a name that is not a folder, in ``form``."""
    if form == "link-to-file":
        (kb / "file").write_bytes(SQUATTER)
        (kb / "adrs").symlink_to(kb / "file")
    elif form == "link-through-file":
        (kb / "file").write_bytes(SQUATTER)
        (kb / "adrs").symlink_to(kb / "file" / "below")
    else:
        assert form == "link-loop"
        (kb / "adrs").symlink_to(kb / "loop")
        (kb / "loop").symlink_to(kb / "adrs")


def _form_cases() -> list:
    """``(form, surface)``; a link to a file was already PATH_EXISTS (a gap test)."""
    return [
        pytest.param(
            form,
            surface,
            marks=[pytest.mark.control(reason="gap test: a link inside to a file, right on dev")]
            if form == "link-to-file"
            else [],
        )
        for form in ["link-to-file", "link-through-file", "link-loop"]
        for surface in SURFACES
    ]


@pytest.mark.parametrize(("form", "surface"), _form_cases())
def test_a_preset_folder_reached_as_no_folder_is_path_exists(world, surface, form):
    w, roots = world(rest=surface == "rest")
    kb = roots / KB_NAME
    kb.mkdir()
    _point(kb, form)
    before = _listing(kb)

    code, message = _register(w, surface, kb, "software")

    assert code == "PATH_EXISTS", (code, message)
    assert "'adrs'" in message, message
    assert str(roots) not in message, "the answer names a server path"
    assert _listing(kb) == before
    assert not _registered(w)


def test_not_a_folder_names_a_link_through_a_file_and_a_loop(tmp_path):
    """ENOTDIR (a link whose target passes through a file) and ELOOP (a link
    loop) name the link; ENAMETOOLONG is absent, as for ``present``."""
    kb = tmp_path / "kb"
    kb.mkdir()
    _point(kb, "link-through-file")
    (kb / "loop-a").symlink_to(kb / "loop-b")
    (kb / "loop-b").symlink_to(kb / "loop-a")
    inside = KBFiles(kb)

    assert inside.not_a_folder(kb / "adrs") == "adrs"
    assert inside.not_a_folder(kb / "adrs" / "deeper") == "adrs"
    assert inside.not_a_folder(kb / "loop-a") == "loop-a"
    assert inside.not_a_folder(kb / ("x" * 300)) is None


def test_on_create_reports_only_what_the_call_itself_created(tmp_path):
    """``KBFiles``' report of what a write created, which the unwind trusts:
    a folder already there and a name the exclusive create found taken are
    never reported; what the call made is, as it is made."""
    from pyrite.utils.atomic_write import ABSENT

    kb = tmp_path / "kb"
    (kb / "there").mkdir(parents=True)
    (kb / "taken.md").write_bytes(SQUATTER)
    inside = KBFiles(kb)
    seen: list[tuple[str, str]] = []

    def on_create(path, kind):
        seen.append((path.relative_to(kb).as_posix(), kind))

    inside.make_dirs(kb / "there", on_create=on_create)
    inside.make_dirs(kb / "there" / "new" / "deeper", on_create=on_create)
    with pytest.raises(FileExistsError):
        inside.write_bytes(kb / "taken.md", SQUATTER, expect=ABSENT, on_create=on_create)
    inside.write_bytes(kb / "made" / "new.md", b"x", expect=ABSENT, on_create=on_create)

    assert seen == [
        ("there/new", "folder"),
        ("there/new/deeper", "folder"),
        ("made", "folder"),
        ("made/new.md", "file"),
    ]
    assert (kb / "taken.md").read_bytes() == SQUATTER
