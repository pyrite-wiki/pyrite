"""A storage-failed bulk link spec carries its ``error_code`` (#2315).

``KBService.add_links`` returns one result record per spec, and every
failed record carries an ``error_code`` -- except, before #2315, the
``except StorageError`` record for a source that cannot be read. A caller
reading ``pyrite links bulk-create --format json`` had to parse the
message to tell that failure apart, against ``docs/json-contracts.md``.

Service-level on purpose: the fault is ``_load_link_source`` raising
``StorageError``, which a seeded world cannot produce on cue (a
hard-linked source is answered not-found before the read, maintainer
decision 2026-11-10), so this file drives no entry point and patches
that one function, as the issue prescribes. The record must take the
exception's own code -- a subclass's included -- and the safe public
message, never ``str(e)``; the rest of the batch goes on.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.exceptions import StorageError
from pyrite.services import kb_service
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB

KB = "kb"


def _service(tmp_path: Path) -> tuple[KBService, PyriteDB]:
    kb_path = tmp_path / "kb"
    kb_path.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=kb_path, check=True, capture_output=True, timeout=30)
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name=KB, path=kb_path, kb_type="generic")],
        settings=Settings(index_path=tmp_path / "index.db", auto_embed=False),
    )
    db = PyriteDB(config.settings.index_path)
    svc = KBService(config, db)
    svc.create_entry(KB, "a", "A", "note", "body")
    svc.create_entry(KB, "b", "B", "note", "body")
    return svc, db


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("code", ["STORAGE_ERROR", "EXAMPLE_STORAGE_CODE"])
def test_add_links_storage_failure_carries_the_error_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool, code: str
):
    class _CodedStorageError(StorageError):
        error_code = code

    svc, db = _service(tmp_path)
    original = kb_service._load_link_source

    def refuse_first(repo: Any, source_id: str) -> Any:
        if source_id == "a":
            raise _CodedStorageError("disk said no at /secret/path")
        return original(repo, source_id)

    monkeypatch.setattr(kb_service, "_load_link_source", refuse_first)
    specs = [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}]
    try:
        results = svc.add_links(KB, specs, dry_run=dry_run)
    finally:
        db.close()

    assert results[0]["status"] == "failed", results
    assert results[0]["error_code"] == code, results
    assert "/secret/path" not in results[0]["error"], results
    assert results[1] == {"status": "created"}, results
