"""The row write after an update re-reads the file at the path it published
to, not by locating the id again (#2074, fix round 3).

``KBService._index_published_row`` re-reads the published file under the
index lock to decide which row to store. Locating the id a second time parsed
the file twice (``tests/test_find_file_prefilter.py``), so it reads at the
path ``_update`` holds. That path is then judged on what it holds: when the
bytes there have changed and now hold another id, they are not this entry's
file, and this update's row is stored, as when the file cannot be indexed.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import content_hash

KB = "iprkb"


def _kb(tmp_path: Path):
    kb_path = tmp_path / KB
    kb_path.mkdir()
    (kb_path / "n-1.md").write_text("---\nid: n-1\ntitle: Note 1\ntype: note\n---\n\nx\n")
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name=KB, path=kb_path, kb_type="generic")],
        settings=Settings(index_path=tmp_path / "i.db", auto_embed=False),
    )
    db = PyriteDB(tmp_path / "i.db")
    return kb_path, KBService(config, db), db


def _row(db, entry_id: str):
    return db.session.execute(
        text("SELECT title, content_hash FROM entry WHERE id = :i AND kb_name = :k"),
        {"i": entry_id, "k": KB},
    ).first()


def test_the_row_write_reads_at_the_published_path(tmp_path, monkeypatch):
    kb_path, svc, db = _kb(tmp_path)
    seen: list[Path | None] = []
    import pyrite.storage.repository as repo_mod

    real = repo_mod.KBRepository.read_for_write

    def spy(self, entry_id, at=None):
        seen.append(at)
        return real(self, entry_id, at=at)

    monkeypatch.setattr(repo_mod.KBRepository, "read_for_write", spy)
    try:
        svc.update_entry("n-1", KB, body="changed")
        # The update's own read locates the id; the row write reads at the path.
        assert seen == [None, kb_path / "n-1.md"]
        published = (kb_path / "n-1.md").read_bytes()
        assert _row(db, "n-1")[1] == content_hash(published)
    finally:
        db.close()


@pytest.mark.control(
    reason="the old by-id re-read found no file for the id and stored the published row too"
)
def test_a_published_path_that_now_holds_another_id_stores_the_published_row(tmp_path, monkeypatch):
    kb_path, svc, db = _kb(tmp_path)
    real = KBService._index_published_row
    published: list[bytes] = []

    def replaced_by_hand(self, repo, kb_name, row, path, new_bytes):
        published.append(new_bytes)
        path.write_text("---\nid: other\ntitle: Someone Else\ntype: note\n---\n\ny\n")
        return real(self, repo, kb_name, row, path, new_bytes)

    monkeypatch.setattr(KBService, "_index_published_row", replaced_by_hand)
    try:
        svc.update_entry("n-1", KB, body="changed")
        title, stored_hash = _row(db, "n-1")
        assert (title, stored_hash) == ("Note 1", content_hash(published[0]))
    finally:
        db.close()
