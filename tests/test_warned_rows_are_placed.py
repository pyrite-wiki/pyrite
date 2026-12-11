"""A refused-importance warning and the row's placement hold together.

Two properties meet on every listed read of ``KBService`` (``get_entries``,
``list_entries``, ``recent``):

- the warning (``entry_warnings``) is read from the entry's file, so it needs
  the stored location: it is attached before the location is shaped;
- a network caller is never told a server path: the row's ``file_path`` is
  the KB-relative path (``location_for_caller``).

A row that lost either one fails here: warnings attached after placement
read a KB-relative path and stay silent; rows returned without placement
carry the absolute path.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.services.acting import local_process
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from tests.test_refused_importance_never_silent import _note

KB = "k"


@pytest.fixture
def svc(tmp_path):
    kb_path = tmp_path / KB
    kb_path.mkdir()
    (kb_path / "n.md").write_text(_note("7.5"))
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name=KB, path=kb_path, kb_type="generic")],
        settings=Settings(index_path=tmp_path / "index.db", auto_embed=False),
    )
    db = PyriteDB(config.settings.index_path)
    IndexManager(db, config).index_kb(KB)
    try:
        yield KBService(config, db), kb_path
    finally:
        db.close()


def _reads(service: KBService) -> dict[str, list[dict]]:
    return {
        "get_entries": service.get_entries([("n", KB)], include_warnings=True),
        "list_entries": service.list_entries(kb_name=KB, include_warnings=True),
        "recent": service.recent(kb_name=KB, include_warnings=True)[0],
    }


def test_a_network_caller_gets_the_warning_and_a_kb_relative_location(svc):
    service, _kb_path = svc
    for name, rows in _reads(service).items():
        assert len(rows) == 1, name
        row = rows[0]
        warnings = row.get("entry_warnings") or []
        assert warnings and "7.5" in warnings[0], (name, row)
        assert row.get("file_path") == "n.md", (name, row.get("file_path"))


@pytest.mark.control(reason="the local process was told the stored path before the merge too")
def test_the_local_process_gets_the_warning_and_the_stored_path(svc):
    service, kb_path = svc
    with local_process(True):
        reads = _reads(service)
    for name, rows in reads.items():
        row = rows[0]
        assert "7.5" in (row.get("entry_warnings") or [""])[0], (name, row)
        assert Path(row["file_path"]) == kb_path / "n.md", (name, row["file_path"])
