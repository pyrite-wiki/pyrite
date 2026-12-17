"""Real-wiring tests for #1548 Theme B: background index sync jobs report
``unreadable_kbs``, ``unreadable_folders``, and ``unreadable_files`` across
``IndexWorker.get_job``, REST ``GET /api/index/jobs/{job_id}``, and MCP
``kb_index_job_status``, and upgrade pre-existing ``index_job`` tables in place.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.services.index_worker import IndexWorker
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB
from tests._world import build_world

_IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


def _make_world(tmp_path: Path, kb_names: tuple[str, ...] = ("good", "other")):
    kbs = []
    for name in kb_names:
        p = tmp_path / name
        p.mkdir(parents=True, exist_ok=True)
        kbs.append(KBConfig(name=name, path=p, kb_type="generic"))
    return build_world(tmp_path / "world", kbs=kbs, rest=True)


def _wait_for_rest_job(world, job_id: str) -> dict:
    """Wait for the server's IndexWorker to finish and return the REST job dict."""
    from pyrite.server.api import get_index_worker

    override = world.app.dependency_overrides.get(get_index_worker)
    if override is not None:
        override().wait_for_idle(timeout=10)
    resp = world.client.get(f"/api/index/jobs/{job_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_background_sync_reports_unreadable_kb_on_all_surfaces_and_keeps_rows(tmp_path: Path):
    """Mode-000 KB folder skipped by background all-KB sync is named in
    `unreadable_kbs` on `get_job`, REST job status, and MCP `kb_index_job_status`,
    with its existing index rows kept and no server path leaked."""
    if _IS_ROOT:
        pytest.skip("root can read mode-000 directories")

    world = _make_world(tmp_path, ("good", "locked"))
    locked_dir = world.kb_path("locked")
    try:
        svc = KBService(world.config, world.db)
        svc.create_entry("good", "good-note", "Good Note", "note", body="ok")
        svc.create_entry("locked", "locked-note", "Locked Note", "note", body="keep me")

        locked_dir.chmod(0o000)
        try:
            # 1. Submit via REST (default wait=false -> background)
            resp = world.client.post("/api/index/sync")
            assert resp.status_code == 200, resp.text
            job_id = resp.json()["job_id"]
            rest_data = _wait_for_rest_job(world, job_id)

            # 2. Direct IndexWorker.get_job
            direct = IndexWorker(world.db, world.config).get_job(job_id)
            assert direct is not None
            assert direct["status"] == "completed"
            assert len(direct["unreadable_kbs"]) == 1, direct
            ukb = direct["unreadable_kbs"][0]
            assert ukb["kb"] == "locked"
            assert ukb["error_code"] == "KB_UNREADABLE"
            assert str(locked_dir) not in ukb["error"]
            assert direct["unreadable_folders"] == 0
            assert direct["unreadable_files"] == 0

            # 3. REST GET /api/index/jobs/{job_id}
            assert rest_data["unreadable_kbs"] == direct["unreadable_kbs"]
            assert rest_data["unreadable_folders"] == 0
            assert rest_data["unreadable_files"] == 0

            # 4. MCP kb_index_job_status (admin tier)
            mcp = world.mcp(tier="admin")
            mcp_job = mcp._dispatch_tool("kb_index_job_status", {"job_id": job_id})
            assert "error_code" not in mcp_job and mcp_job.get("error") is None, mcp_job
            assert mcp_job["unreadable_kbs"] == direct["unreadable_kbs"]
            assert mcp_job["unreadable_folders"] == 0
            assert mcp_job["unreadable_files"] == 0

            # Existing row in the unreadable KB was kept
            assert world.db.get_entry("locked-note", "locked") is not None
        finally:
            locked_dir.chmod(0o755)
    finally:
        world.close()


def test_background_sync_reports_kb_config_invalid_on_all_surfaces(tmp_path: Path):
    """A KB with broken `kb.yaml` is reported in `unreadable_kbs` with
    `error_code == 'KB_CONFIG_INVALID'` across `get_job`, REST, and MCP."""
    world = _make_world(tmp_path, ("good", "badcfg"))
    try:
        svc = KBService(world.config, world.db)
        svc.create_entry("good", "good-note", "Good Note", "note", body="ok")
        (world.kb_path("badcfg") / "kb.yaml").write_text(
            "name: badcfg\ntypes: [unclosed\n", encoding="utf-8"
        )

        mcp = world.mcp(tier="admin")
        submitted = mcp._dispatch_tool("kb_index_sync", {"background": True})
        assert submitted.get("submitted") is True, submitted
        job_id = submitted["job_id"]
        mcp._get_index_worker().wait_for_idle(timeout=10)

        mcp_job = mcp._dispatch_tool("kb_index_job_status", {"job_id": job_id})
        assert mcp_job["status"] == "completed", mcp_job
        assert len(mcp_job["unreadable_kbs"]) == 1, mcp_job
        assert mcp_job["unreadable_kbs"][0]["kb"] == "badcfg"
        assert mcp_job["unreadable_kbs"][0]["error_code"] == "KB_CONFIG_INVALID"
        assert str(world.kb_path("badcfg")) not in mcp_job["unreadable_kbs"][0]["error"]

        rest_job = world.client.get(f"/api/index/jobs/{job_id}")
        assert rest_job.status_code == 200, rest_job.text
        assert rest_job.json()["unreadable_kbs"] == mcp_job["unreadable_kbs"]
    finally:
        world.close()


def test_background_sync_reports_unreadable_folder_count_without_leaking_paths(tmp_path: Path):
    """A mode-000 subfolder inside a readable KB is reported as integer count
    `unreadable_folders == 1` (never a server path) with its rows kept."""
    if _IS_ROOT:
        pytest.skip("root can read mode-000 directories")

    world = _make_world(tmp_path, ("good",))
    secret_dir = world.kb_path("good") / "locked-sub"
    try:
        secret_dir.mkdir()
        (secret_dir / "inside.md").write_text(
            "---\nid: inside\ntitle: Inside\ntype: note\n---\nbody\n", encoding="utf-8"
        )
        # Index while readable first
        worker = IndexWorker(world.db, world.config)
        j0 = worker.submit_sync(None)
        worker.wait_for_idle(timeout=10)
        assert worker.get_job(j0)["added"] == 1
        assert worker.get_job(j0)["unreadable_folders"] == 0
        assert worker.get_job(j0)["unreadable_files"] == 0

        secret_dir.chmod(0o000)
        try:
            j1 = worker.submit_sync(None)
            worker.wait_for_idle(timeout=10)
            job = worker.get_job(j1)
            assert job is not None
            assert job["status"] == "completed"
            assert job["unreadable_kbs"] == []
            assert job["unreadable_folders"] == 1
            assert isinstance(job["unreadable_files"], int)
            assert str(secret_dir) not in json.dumps(job)
            # Row inside unreadable folder was kept
            assert world.db.get_entry("inside", "good") is not None
        finally:
            secret_dir.chmod(0o755)
    finally:
        world.close()


def test_healthy_background_sync_carries_empty_unreadable_fields(tmp_path: Path):
    """When all KBs are readable, `unreadable_kbs` is `[]` and counts are `0`."""
    world = _make_world(tmp_path, ("good",))
    try:
        svc = KBService(world.config, world.db)
        svc.create_entry("good", "hello", "Hello", "note", body="hi")

        worker = IndexWorker(world.db, world.config)
        job_id = worker.submit_sync(None)
        worker.wait_for_idle(timeout=10)

        job = worker.get_job(job_id)
        assert job is not None
        assert job["status"] == "completed"
        assert job["unreadable_kbs"] == []
        assert job["unreadable_folders"] == 0
        assert job["unreadable_files"] == 0
    finally:
        world.close()


def test_legacy_index_job_table_upgraded_in_place_and_tuple_fallback_agrees(tmp_path: Path):
    """A database created with the old 12-column `index_job` schema is upgraded
    in place by `IndexWorker._ensure_table()`, pre-existing rows read as `[]`/0,
    and `_row_to_dict` produces identical dicts for Row and tuple inputs."""
    world = _make_world(tmp_path, ("good",))
    db_path = tmp_path / "legacy.db"
    db = PyriteDB(db_path)
    try:
        with db._raw_cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS index_job")
            cur.execute(
                """
                CREATE TABLE index_job (
                    job_id TEXT PRIMARY KEY,
                    kb_name TEXT,
                    operation TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    progress_current INTEGER DEFAULT 0,
                    progress_total INTEGER DEFAULT 0,
                    added INTEGER DEFAULT 0,
                    updated INTEGER DEFAULT 0,
                    removed INTEGER DEFAULT 0,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    completed_at TEXT
                )
                """
            )
            cur.execute(
                """
                INSERT INTO index_job (
                    job_id, kb_name, operation, status, added, updated, removed,
                    created_at, completed_at
                ) VALUES (?, ?, 'sync', 'completed', 2, 1, 0, '2026-01-01T00:00:00+00:00',
                          '2026-01-01T00:00:01+00:00')
                """,
                ("legacy-job-1", None),
            )
            db._raw_conn.commit()

        worker = IndexWorker(db, world.config)
        legacy = worker.get_job("legacy-job-1")
        assert legacy is not None
        assert legacy["unreadable_kbs"] == []
        assert legacy["unreadable_folders"] == 0
        assert legacy["unreadable_files"] == 0

        # Insert a row with JSON unreadable_kbs and verify Row vs tuple fallback agree
        sample = [{"kb": "bad", "error": "Cannot read KB 'bad'", "error_code": "KB_UNREADABLE"}]
        with db._raw_cursor() as cur:
            cur.execute(
                """
                INSERT INTO index_job (
                    job_id, kb_name, operation, status, added, updated, removed,
                    unreadable_kbs, unreadable_folders, unreadable_files,
                    created_at, completed_at
                ) VALUES (?, ?, 'sync', 'completed', 1, 0, 0, ?, 2, 3,
                          '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:01+00:00')
                """,
                ("json-job-2", None, json.dumps(sample)),
            )
            db._raw_conn.commit()
            row = cur.execute(
                "SELECT * FROM index_job WHERE job_id = ?", ("json-job-2",)
            ).fetchone()

        from_row = IndexWorker._row_to_dict(row)
        from_tuple = IndexWorker._row_to_dict(tuple(row))
        assert from_row == from_tuple
        assert from_row["unreadable_kbs"] == sample
        assert from_row["unreadable_folders"] == 2
        assert from_row["unreadable_files"] == 3
    finally:
        db.close()
        world.close()


@pytest.mark.control(reason="foreground sync already names unreadable_kbs before #1548 Theme B")
def test_control_foreground_sync_still_reports_unreadable_kbs(tmp_path: Path):
    world = _make_world(tmp_path, ("good", "badcfg"))
    try:
        (world.kb_path("badcfg") / "kb.yaml").write_text(
            "name: badcfg\ntypes: [unclosed\n", encoding="utf-8"
        )
        resp = world.client.post("/api/index/sync?wait=true")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert len(data["unreadable_kbs"]) == 1
        assert data["unreadable_kbs"][0]["kb"] == "badcfg"
    finally:
        world.close()
