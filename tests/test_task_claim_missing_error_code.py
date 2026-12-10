"""Missing-task claim and start carry ENTRY_NOT_FOUND on both claim paths (#2332)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.services.kb_service import KBService
from pyrite.services.task_service import TaskService
from pyrite.storage.backends.overlay_backend import WorktreeDB
from pyrite.storage.database import PyriteDB
from tests._world import build_world

KB = "work"


@pytest.fixture
def world(tmp_path: Path):
    w = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name=KB, path=tmp_path / "kb", kb_type="generic")],
        rest=False,
    )
    with w.pointed():
        yield w, tmp_path
    w.close()


def test_missing_task_claim_and_start_carry_entry_not_found_on_main_path(world):
    w, _ = world
    svc = KBService(w.config, w.db)
    claim_res = svc.claim_entry("no-such", KB, "agent:a")
    assert claim_res == {
        "claimed": False,
        "error": f"Entry 'no-such' not found in KB '{KB}'",
        "error_code": "ENTRY_NOT_FOUND",
    }

    start_res = TaskService(w.config, w.db, kb_svc=svc).start_task("no-such", KB, "agent:a")
    assert start_res == {
        "claimed": False,
        "error": f"Entry 'no-such' not found in KB '{KB}'",
        "error_code": "ENTRY_NOT_FOUND",
    }


def test_missing_task_claim_and_start_carry_entry_not_found_on_change_set_path(world):
    w, tmp_path = world
    diff_db = PyriteDB(tmp_path / "diff.db")
    try:
        wt_db = WorktreeDB(w.db, diff_db)
        wt_svc = KBService(w.config, wt_db)

        claim_res = wt_svc.claim_entry("no-such", KB, "agent:a")
        assert claim_res == {
            "claimed": False,
            "error": f"Entry 'no-such' not found in KB '{KB}'",
            "error_code": "ENTRY_NOT_FOUND",
        }

        start_res = TaskService(w.config, wt_db, kb_svc=wt_svc).start_task("no-such", KB, "agent:a")
        assert start_res == {
            "claimed": False,
            "error": f"Entry 'no-such' not found in KB '{KB}'",
            "error_code": "ENTRY_NOT_FOUND",
        }
    finally:
        diff_db.close()
