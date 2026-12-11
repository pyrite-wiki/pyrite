"""A KB registration that is refused writes nothing into the operator's folder.

Registering a folder with a preset (``pyrite kb add --type``, REST
``POST /api/kbs``, MCP ``kb_registry_add``) either applies the whole preset or
leaves the folder exactly as it was: no ``kb.yaml``, no folders, no templates,
no registry row. The case here is a regular file standing where the preset
puts a folder (one of its directories, or ``_templates``): the registration
is refused before the first write, with a code that names a path conflict
(``PATH_EXISTS``, not ``OUTSIDE_KB_ROOT``: nothing leads outside) and a
message that names the KB-relative path. The CLI, REST and MCP give the same
code. Once the file is gone, registering again applies the preset in full.

The expected listings are taken from the disk itself, before against after
(names, kinds, bytes), and the "in full" listing from a clean registration of
an empty folder, never from the preset code under test.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from pyrite.plugins import get_registry
from pyrite.services.access_policy import Principal
from tests._world import build_world

KB_NAME = "newkb"
#: Bytes of the operator's file at the contested name; checked unchanged.
SQUATTER = b"the operator's own file\n"


def _shipped_presets() -> dict[str, dict]:
    return dict(sorted(get_registry().get_all_kb_presets().items()))


def _cases() -> list[tuple[str, str]]:
    """``(preset, folder)``: every folder each shipped preset makes."""
    return [
        (name, folder)
        for name, preset in _shipped_presets().items()
        for folder in [*preset.get("directories", []), "_templates"]
    ]


def _listing(root: Path) -> list[tuple[str, str, bytes | None]]:
    """Every name under ``root`` with its kind and, for a file, its bytes; no
    link followed."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in [*dirnames, *filenames]:
            p = Path(dirpath, name)
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                out.append((rel, "link", os.readlink(p).encode()))
            elif p.is_dir():
                out.append((rel, "dir", None))
            else:
                out.append((rel, "file", p.read_bytes()))
    return sorted(out)


def _registered(w, name: str = KB_NAME) -> bool:
    return bool(w.db.execute_sql("SELECT name FROM kb WHERE name = :n", {"n": name}))


@pytest.fixture
def world(tmp_path):
    """A world whose network callers may register under ``roots``, and the
    operator's folder there with a file at ``folder``."""
    made = []
    roots = (tmp_path / "roots").resolve()

    def make(folder: str | None = None):
        kb = roots / KB_NAME
        kb.mkdir(parents=True)
        if folder is not None:
            (kb / folder).parent.mkdir(parents=True, exist_ok=True)
            (kb / folder).write_bytes(SQUATTER)
        w = build_world(tmp_path / "w", kbs=[], settings={"kb_roots": [str(roots)]})
        made.append(w)
        return w, kb

    yield make
    for w in made:
        w.close()


def _cli_add(w, kb: Path, preset: str):
    r = w.cli("kb", "add", str(kb), "--name", KB_NAME, "--type", preset)
    return r.exit_code, r.output


def _assert_refused_naming(output: str, folder: str) -> None:
    assert "PATH_EXISTS" in output, output
    assert "OUTSIDE_KB_ROOT" not in output, output
    assert f"'{folder}'" in output, output


@pytest.mark.parametrize(("preset", "folder"), _cases())
def test_a_file_where_the_preset_puts_a_folder_refuses_and_writes_nothing(world, preset, folder):
    w, kb = world(folder)
    before = _listing(kb)

    code, output = _cli_add(w, kb, preset)

    assert code != 0, output
    _assert_refused_naming(output, folder)
    assert _listing(kb) == before, "the refused registration wrote into the folder"
    assert not _registered(w), "a registry row was written"


def _rest_add(w, kb: Path, preset: str) -> tuple[str, str, int]:
    r = w.client.post("/api/kbs", json={"name": KB_NAME, "path": str(kb), "kb_type": preset})
    detail = r.json().get("detail") or {}
    return detail.get("code"), detail.get("message", r.text), r.status_code


def _mcp_add(w, kb: Path, preset: str, principal: Principal) -> tuple[str, str]:
    """The MCP code and message; the old spelling travels as every MCP code
    transition does (``legacy_error_code``, docs/json-contracts.md)."""
    r = w.mcp("admin")._dispatch_tool(
        "kb_registry_add",
        {"name": KB_NAME, "path": str(kb), "kb_type": preset},
        client_kind=principal.kind,
        client_id="c",
        principal=principal,
    )
    assert r.get("legacy_error_code") == "CONFLICT", r
    return r.get("error_code"), r.get("error", repr(r))


@pytest.mark.parametrize(("preset", "folder"), [("software", "adrs"), ("task", "_templates")])
@pytest.mark.parametrize("surface", ["rest", "mcp-network", "mcp-local"])
def test_rest_and_mcp_refuse_with_the_same_code_and_write_nothing(world, surface, preset, folder):
    w, kb = world(folder)
    before = _listing(kb)

    if surface == "rest":
        code, message, status = _rest_add(w, kb, preset)
        assert status == 409, (status, code, message)
    elif surface == "mcp-network":
        code, message = _mcp_add(w, kb, preset, Principal.user(1, "admin"))
    else:
        code, message = _mcp_add(w, kb, preset, Principal.local())

    assert code == "PATH_EXISTS", (code, message)
    assert f"'{folder}'" in message, message
    assert str(kb) not in message, "the refusal names a server path"
    assert _listing(kb) == before, "the refused registration wrote into the folder"
    assert not _registered(w), "a registry row was written"


@pytest.mark.parametrize("preset", list(_shipped_presets()))
def test_a_retry_after_removing_the_file_applies_the_preset_in_full(world, tmp_path, preset):
    """The refusal leaves nothing behind that makes the next attempt register
    the folder without its preset: once the file is gone, the result is what
    a clean registration of an empty folder gives."""
    folder = _shipped_presets()[preset].get("directories", ["_templates"])[0]
    w, kb = world(folder)
    code, output = _cli_add(w, kb, preset)
    assert code != 0, output

    (kb / folder).unlink()
    code, output = _cli_add(w, kb, preset)
    assert code == 0, output
    assert _registered(w)

    clean = tmp_path / "clean" / "roots" / KB_NAME
    clean.mkdir(parents=True)
    ref = build_world(tmp_path / "clean" / "w", kbs=[], rest=False)
    try:
        ok = ref.cli("kb", "add", str(clean), "--name", KB_NAME, "--type", preset)
        assert ok.exit_code == 0, ok.output
    finally:
        ref.close()
    assert _listing(kb) == _listing(clean)
    assert (kb / "kb.yaml").is_file()


# -- the kind decision itself ----------------------------------------------------


def test_not_a_folder_names_the_first_name_on_the_way_that_is_not_a_folder(tmp_path):
    """What ``make_dirs`` would fail on, before anything is written: absent
    and folder names are fine (a link inside to a folder, or a dangling one,
    is written through); a file, or a link inside to a file, is named."""
    from pyrite.utils.kb_files import KBFiles

    kb = tmp_path / "kb"
    (kb / "dir").mkdir(parents=True)
    (kb / "file").write_bytes(SQUATTER)
    (kb / "to-dir").symlink_to(kb / "dir", target_is_directory=True)
    (kb / "to-file").symlink_to(kb / "file")
    (kb / "dangling").symlink_to(kb / "nothing-here")
    inside = KBFiles(kb)

    assert inside.not_a_folder(kb / "absent") is None
    assert inside.not_a_folder(kb / "dir") is None
    assert inside.not_a_folder(kb / "dir" / "absent" / "deeper") is None
    assert inside.not_a_folder(kb / "to-dir") is None
    assert inside.not_a_folder(kb / "dangling") is None
    assert inside.not_a_folder(kb / "file") == "file"
    assert inside.not_a_folder(kb / "file" / "below") == "file"
    assert inside.not_a_folder(kb / "to-file") == "to-file"
    assert inside.not_a_folder("dir/file") is None


def test_not_a_folder_says_so_when_the_os_will_not(tmp_path, monkeypatch):
    """A name the OS will not look up (a folder this process cannot search,
    an I/O error) is not "absent": the answer is ``KB_UNREADABLE``, as for
    ``present``."""
    import errno

    from pyrite.utils import kb_files
    from pyrite.utils.kb_files import KBFiles, KBPresenceUnknownError

    kb = tmp_path / "kb"
    kb.mkdir()

    def refuse(path, *a, **k):
        raise PermissionError(errno.EACCES, "Permission denied", str(path))

    monkeypatch.setattr(kb_files.os, "stat", refuse)
    with pytest.raises(KBPresenceUnknownError):
        KBFiles(kb).not_a_folder(kb / "locked")
