"""Service-level tests for raw sqlite3.Error classification in KBService (#2167).

This module calls `KBService` directly without importing any CLI/REST/MCP
surface harness, verifying the defence-in-depth conversion in `index_kb` and
`stale_kbs` per the maintainer decision on #2167 (Option A).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.exceptions import StorageBusyError, StorageError
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB


def _make_service(tmp_path: Path) -> tuple[KBService, PyriteDB]:
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name="demo", path=kb_dir, kb_type="generic")],
        settings=Settings(index_path=tmp_path / "index.db"),
    )
    db = PyriteDB(config.settings.index_path)
    return KBService(config, db), db


def test_index_kb_converts_raw_sqlite3_lock_to_storage_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    svc, db = _make_service(tmp_path)
    try:

        def _raise_busy(_kb_name: str) -> int:
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(svc._index_mgr, "index_kb", _raise_busy)
        with pytest.raises(StorageBusyError) as exc_info:
            svc.index_kb("demo")
        assert exc_info.value.retryable is True
        assert "wait" in (exc_info.value.suggestion or "").lower()
    finally:
        db.close()


def test_index_kb_converts_raw_sqlite3_readonly_to_storage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    svc, db = _make_service(tmp_path)
    try:

        def _raise_readonly(_kb_name: str) -> int:
            raise sqlite3.OperationalError("attempt to write a readonly database")

        monkeypatch.setattr(svc._index_mgr, "index_kb", _raise_readonly)
        with pytest.raises(StorageError) as exc_info:
            svc.index_kb("demo")
        assert not isinstance(exc_info.value, StorageBusyError)
        assert exc_info.value.retryable is False
        assert exc_info.value.suggestion
    finally:
        db.close()


def test_stale_kbs_converts_raw_sqlite3_lock_to_storage_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    svc, db = _make_service(tmp_path)
    try:

        def _raise_busy(_scope: list[str] | None = None) -> list[dict]:
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(svc._index_mgr, "check_staleness", _raise_busy)
        with pytest.raises(StorageBusyError) as exc_info:
            svc.stale_kbs("demo")
        assert exc_info.value.retryable is True
    finally:
        db.close()


def test_stale_kbs_converts_raw_sqlite3_error_to_storage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    svc, db = _make_service(tmp_path)
    try:

        def _raise_err(_scope: list[str] | None = None) -> list[dict]:
            raise sqlite3.DatabaseError("database disk image is malformed")

        monkeypatch.setattr(svc._index_mgr, "check_staleness", _raise_err)
        with pytest.raises(StorageError) as exc_info:
            svc.stale_kbs("demo")
        assert not isinstance(exc_info.value, StorageBusyError)
        assert exc_info.value.retryable is False
    finally:
        db.close()
