"""The holder rule judges the bytes each attempt replaces, not the first read.

``KBService._update`` reads the file, computes the result and publishes it
with compare-and-replace. When another write lands in between, the update
re-reads the file and runs again, and the holder rule is judged again on the
new bytes. A caller who held the task at the first read and does not hold it
at the retry is refused, and the other write's bytes stay as they are.

The caller here is a signed-in account (``user:<id>``), not the operator, so
the rule is not skipped. Its own file because it injects the other write at
the publish step, which ``tests/test_tests_drive_the_surface_not_the_mock.py``
forbids in a file that drives an entry point; the race is the service's.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.exceptions import Forbidden
from pyrite.services.acting import acting_as
from tests._world import build_world

KB = "work"
ALICE, BOB = "user:1", "user:2"


def _task(assignee: str, extra: str = "") -> str:
    return (
        f"---\ntype: task\nid: t\ntitle: T\nstatus: in_progress\nassignee: {assignee}\n"
        f"{extra}---\n\nWork.\n"
    )


@pytest.fixture
def world(tmp_path):
    w = build_world(
        tmp_path, kbs=[KBConfig(name=KB, path=tmp_path / "kb", kb_type="generic")], rest=False
    )
    try:
        yield w
    finally:
        w.close()


def _race(monkeypatch, other: str):
    """The first publish finds `other` written over the file; later ones run."""
    import pyrite.services.kb_service as kb_service
    from pyrite.utils.atomic_write import FileChanged

    real = kb_service.publish_entry_text
    calls = {"n": 0}

    def racing(target, text, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            Path(target).write_text(other)  # the other write lands first
            raise FileChanged(str(target), other.encode())
        return real(target, text, **kw)

    monkeypatch.setattr(kb_service, "publish_entry_text", racing)
    return calls


@pytest.mark.parametrize(
    ("change", "unset"),
    [
        ({"status": "done"}, None),
        ({"parked_awaiting": "a reply"}, None),
        ({}, ["parked_awaiting"]),
    ],
    ids=["complete", "park", "unpark"],
)
@pytest.mark.parametrize("new_holder", [BOB, "agent:w"], ids=["account", "label"])
def test_a_holder_who_lost_the_task_before_the_publish_is_refused(
    world, monkeypatch, change, unset, new_holder
):
    from pyrite.services.kb_service import KBService

    extra = "parked_awaiting: a person\n" if unset else ""
    path = world.add_entry(KB, _task(ALICE, extra))
    other = _task(new_holder, extra)  # handed on between alice's read and her publish
    calls = _race(monkeypatch, other)

    with acting_as(ALICE), pytest.raises(Forbidden):
        KBService(world.config, world.db).update("t", KB, change, unset=unset)
    assert calls["n"] == 1, "the retry published"
    assert path.read_text() == other


@pytest.mark.control(reason="a holder who still holds the task at the retry is not refused")
def test_a_holder_who_still_holds_the_task_at_the_retry_completes_it(world, monkeypatch):
    from pyrite.services.kb_service import KBService

    path = world.add_entry(KB, _task(ALICE))
    other = _task(ALICE, "priority: 2\n")  # another field changed in between
    calls = _race(monkeypatch, other)

    with acting_as(ALICE):
        KBService(world.config, world.db).update("t", KB, {"status": "done"})
    assert calls["n"] == 2
    text = path.read_text()
    assert "status: done" in text and "priority: 2" in text
