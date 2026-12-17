"""`task list --dispatchable`: a task whose file the OS will not answer for is left out (#1741).

``TaskService._file_present`` could not tell whether a task's file was still
there (a folder the process cannot search) and counted it present, so the
listing could offer a task the claim then fails on. The property: a task
whose presence cannot be determined is never listed as claimable. It is
excluded with the reason ``unreadable``, the listing still succeeds, and CLI,
MCP and REST say the same.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from pyrite.config import KBConfig, KBType

sys.path.insert(0, str(Path(__file__).parent))
from _world import build_world  # noqa: E402
from test_task_dispatchable import SURFACES, _task  # noqa: E402

KB = "work"


def _world(tmp_path):
    """Two open tasks, indexed. ``locked`` sits in its own folder."""
    path = tmp_path / KB
    (path / "locked-dir").mkdir(parents=True)
    (path / "kb.yaml").write_text(f"name: {KB}\nkb_type: generic\n", encoding="utf-8")
    (path / "open.md").write_text(_task("open"), encoding="utf-8")
    (path / "locked-dir" / "locked.md").write_text(_task("locked"), encoding="utf-8")
    return build_world(tmp_path, kbs=[KBConfig(name=KB, path=path, kb_type=KBType.GENERIC)])


def _assert_locked_task_is_left_out(out):
    assert [t["id"] for t in out["tasks"]] == ["open"]
    assert {e["id"]: e["reason"] for e in out["excluded"]} == {"locked": "unreadable"}
    assert out["counts"]["unreadable"] == 1


@pytest.mark.parametrize("surface", list(SURFACES))
def test_a_task_whose_presence_cannot_be_determined_is_never_listed(tmp_path, monkeypatch, surface):
    """The OS will not say whether ``locked``'s file is there (``KBFiles.present``
    raises ``KBPresenceUnknownError`` for the listing's probe), while the
    claim's own loader, which finds the file by id, still loads it: only the
    presence answer decides."""
    from pyrite.utils.kb_files import KBFiles, KBPresenceUnknownError

    world = _world(tmp_path)
    present = KBFiles.present

    def present_unless_locked(self, path):
        # Only the listing's own probe is unanswerable here; the loader's
        # lookups of the same file go through to the real answer.
        if str(path).endswith("locked.md") and sys._getframe(1).f_code.co_name == "_file_present":
            raise KBPresenceUnknownError()
        return present(self, path)

    monkeypatch.setattr(KBFiles, "present", present_unless_locked)
    try:
        out = SURFACES[surface](world)
    finally:
        world.close()
    _assert_locked_task_is_left_out(out)


@pytest.mark.control(
    reason="a folder the process cannot search also stops the claim's loader, which "
    "already leaves the task out as unreadable; pins the real filesystem case"
)
@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="a folder the process cannot search needs a non-root POSIX user",
)
@pytest.mark.parametrize("surface", list(SURFACES))
def test_a_task_in_a_folder_the_process_cannot_search_is_never_listed(tmp_path, surface):
    world = _world(tmp_path)
    locked = tmp_path / KB / "locked-dir"
    mode = stat.S_IMODE(locked.stat().st_mode)
    locked.chmod(0)
    try:
        out = SURFACES[surface](world)
    finally:
        locked.chmod(mode)
        world.close()
    _assert_locked_task_is_left_out(out)
