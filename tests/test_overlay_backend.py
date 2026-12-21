"""Tests for OverlaySearchBackend and WorktreeDB."""

import tempfile
from pathlib import Path

import pytest

from pyrite.services.access_policy import UNSCOPED
from pyrite.storage.backends.overlay_backend import OverlaySearchBackend, WorktreeDB
from pyrite.storage.database import PyriteDB


def test_all_pages_drops_rows_repeated_by_a_tie():
    from pyrite.storage.backends.overlay_backend import _MERGE_PAGE_SIZE

    first = [{"id": f"e{i}", "kb_name": "kb"} for i in range(_MERGE_PAGE_SIZE)]

    def fetch(_limit: int, offset: int):
        if offset == 0:
            return first
        return first[-100:] if offset == _MERGE_PAGE_SIZE else []

    rows = OverlaySearchBackend._all_pages(fetch)
    assert rows == first


def test_all_pages_keeps_rows_distinct_on_the_given_key():
    rows = [
        {"id": "e", "kb_name": "kb", "forward_relation": "r", "prefix": "a"},
        {"id": "e", "kb_name": "kb", "forward_relation": "r", "prefix": "b"},
    ]

    got = OverlaySearchBackend._all_pages(
        lambda _limit, _offset: rows, key_fields=("id", "kb_name", "forward_relation", "prefix")
    )
    assert got == rows


def _make_db(path: Path) -> PyriteDB:
    """Create a PyriteDB at the given path."""
    return PyriteDB(path)


def _ensure_kb(db: PyriteDB, kb_name: str) -> None:
    """Register a KB if not already present."""
    db._raw_conn.execute(
        "INSERT OR IGNORE INTO kb (name, path, kb_type) VALUES (?, ?, ?)",
        (kb_name, f"/test/{kb_name}", "generic"),
    )
    db._raw_conn.commit()


def _insert_entry(db: PyriteDB, entry_id: str, kb_name: str, title: str, **extra):
    """Insert an entry directly into the backend."""
    _ensure_kb(db, kb_name)
    entry_data = {
        "id": entry_id,
        "kb_name": kb_name,
        "entry_type": extra.get("entry_type", "note"),
        "title": title,
        "body": extra.get("body", ""),
        "summary": "",
        "file_path": extra.get("file_path", f"/test/{entry_id}.md"),
        "date": extra.get("date"),
        "importance": extra.get("importance", 5),
        "status": extra.get("status"),
        "location": None,
        "assignee": None,
        "assigned_at": None,
        "priority": None,
        "due_date": None,
        "start_date": None,
        "end_date": None,
        "coordinates": None,
        "lifecycle": "active",
        "metadata": extra.get("metadata", "{}"),
        "tags": extra.get("tags", []),
        "sources": [],
        "links": [],
        "entry_refs": [],
        "blocks": [],
        "edge_endpoints": [],
        "created_at": extra.get("created_at", "2026-01-01T00:00:00"),
        "updated_at": extra.get("updated_at", "2026-01-01T00:00:00"),
        "created_by": None,
        "modified_by": None,
        "meta_state": extra.get("meta_state"),
    }
    db._backend.upsert_entry(entry_data)


class TestOverlayGetEntry:
    def test_diff_wins_on_collision(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "e1", "test", "Main Version")
            _insert_entry(diff_db, "e1", "test", "Diff Version")

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            entry = overlay.get_entry("e1", "test")
            assert entry is not None
            assert entry["title"] == "Diff Version"
        finally:
            main_db.close()
            diff_db.close()

    def test_falls_back_to_main(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "e1", "test", "Main Only")

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            entry = overlay.get_entry("e1", "test")
            assert entry is not None
            assert entry["title"] == "Main Only"
        finally:
            main_db.close()
            diff_db.close()

    def test_diff_only_entry(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(diff_db, "new-e", "test", "New in Diff")

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            entry = overlay.get_entry("new-e", "test")
            assert entry is not None
            assert entry["title"] == "New in Diff"
        finally:
            main_db.close()
            diff_db.close()

    def test_not_found(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            assert overlay.get_entry("nonexistent", "test") is None
        finally:
            main_db.close()
            diff_db.close()


class TestOverlayListEntries:
    def test_merge_with_diff_override(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "e1", "test", "Main E1")
            _insert_entry(main_db, "e2", "test", "Main E2")
            _insert_entry(diff_db, "e1", "test", "Diff E1")  # override
            _insert_entry(diff_db, "e3", "test", "Diff E3")  # new

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            results = overlay.list_entries(kb_name="test", limit=10000)

            titles = {r["title"] for r in results}
            assert "Diff E1" in titles  # diff wins
            assert "Main E1" not in titles  # overridden
            assert "Main E2" in titles  # from main
            assert "Diff E3" in titles  # new in diff
            assert len(results) == 3
        finally:
            main_db.close()
            diff_db.close()

    def test_kb_names_filters_both_halves(self, tmp_path):
        # Regression for #1373: the entries route passes kb_names (the
        # caller's readable set) and the overlay rejected the argument.
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "e1", "kb-a", "Main A")
            _insert_entry(main_db, "e2", "kb-b", "Main B")
            _insert_entry(diff_db, "e3", "kb-a", "Diff A")
            _insert_entry(diff_db, "e4", "kb-b", "Diff B")

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            results = overlay.list_entries(kb_names={"kb-a"}, limit=10000)

            assert {r["id"] for r in results} == {"e1", "e3"}
            assert all(r["kb_name"] == "kb-a" for r in results)
        finally:
            main_db.close()
            diff_db.close()


class TestOverlayCountEntries:
    def test_count_includes_new_diff_entries(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            main_db._raw_conn.execute(
                "INSERT OR IGNORE INTO kb (name, path, kb_type) VALUES (?, ?, ?)",
                ("test", "/test", "generic"),
            )
            main_db._raw_conn.commit()
            diff_db._raw_conn.execute(
                "INSERT OR IGNORE INTO kb (name, path, kb_type) VALUES (?, ?, ?)",
                ("test", "/test", "generic"),
            )
            diff_db._raw_conn.commit()

            _insert_entry(main_db, "e1", "test", "Main E1")
            _insert_entry(main_db, "e2", "test", "Main E2")
            _insert_entry(diff_db, "e3", "test", "Diff E3")  # new

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            count = overlay.count_entries(kb_name="test")
            assert count == 3
        finally:
            main_db.close()
            diff_db.close()

    def test_kb_names_filters_count(self, tmp_path):
        # Same #1373 gap in count_entries: the route calls it with
        # kb_names right after list_entries.
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "e1", "kb-a", "Main A")
            _insert_entry(main_db, "e2", "kb-b", "Main B")
            _insert_entry(diff_db, "e3", "kb-a", "Diff A")

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            assert overlay.count_entries(kb_names={"kb-a"}) == 2
            assert overlay.count_entries(kb_names={"kb-b"}) == 1
        finally:
            main_db.close()
            diff_db.close()


class TestOverlaySearch:
    def test_search_merges_results(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            main_db._raw_conn.execute(
                "INSERT OR IGNORE INTO kb (name, path, kb_type) VALUES (?, ?, ?)",
                ("test", "/test", "generic"),
            )
            main_db._raw_conn.commit()
            diff_db._raw_conn.execute(
                "INSERT OR IGNORE INTO kb (name, path, kb_type) VALUES (?, ?, ?)",
                ("test", "/test", "generic"),
            )
            diff_db._raw_conn.commit()

            _insert_entry(
                main_db, "e1", "test", "Research on climate", body="Climate research entry"
            )
            _insert_entry(diff_db, "e2", "test", "Research on energy", body="Energy research entry")

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            results = overlay.search("research", kb_name="test")
            ids = {r["id"] for r in results}
            assert "e1" in ids
            assert "e2" in ids
        finally:
            main_db.close()
            diff_db.close()


class TestOverlayWrite:
    def test_upsert_goes_to_diff_only(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _ensure_kb(diff_db, "test")
            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            overlay.upsert_entry(
                {
                    "id": "new",
                    "kb_name": "test",
                    "entry_type": "note",
                    "title": "Written via overlay",
                    "body": "",
                    "summary": "",
                    "file_path": "/test/new.md",
                    "date": None,
                    "importance": 5,
                    "status": None,
                    "location": None,
                    "assignee": None,
                    "assigned_at": None,
                    "priority": None,
                    "due_date": None,
                    "start_date": None,
                    "end_date": None,
                    "coordinates": None,
                    "lifecycle": "active",
                    "metadata": "{}",
                    "tags": [],
                    "sources": [],
                    "links": [],
                    "entry_refs": [],
                    "blocks": [],
                    "edge_endpoints": [],
                    "created_at": "2026-01-01",
                    "updated_at": "2026-01-01",
                    "created_by": None,
                    "modified_by": None,
                }
            )

            # Should be in diff
            assert diff_db._backend.get_entry("new", "test") is not None
            # Should NOT be in main
            assert main_db._backend.get_entry("new", "test") is None
            # Should be visible through overlay
            assert overlay.get_entry("new", "test") is not None
        finally:
            main_db.close()
            diff_db.close()


class TestOverlayLinks:
    def test_two_prefixes_of_one_link_survive_the_merge(self, tmp_path):
        """#1062: the index keeps one row per written link (#1009), so the
        overlay's merge must not collapse `[[ops:x]]` and `[[ops-kb:x]]`."""
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            for db, title in [(main_db, "Main"), (diff_db, "Overlay")]:
                _insert_entry(db, "source", "test", f"{title} source")
                _insert_entry(db, "target", "test", f"{title} target")

            main_db._backend._sync_links(
                "source",
                "test",
                [{"target": "target", "kb": "test", "relation": "x", "prefix": "ops", "note": "m"}],
            )
            main_db.session.commit()
            diff_db._backend._sync_links(
                "source",
                "test",
                [
                    {
                        "target": "target",
                        "kb": "test",
                        "relation": "x",
                        "prefix": "ops-kb",
                        "note": "o",
                    }
                ],
            )
            diff_db.session.commit()

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            back = overlay.get_backlinks("target", "test", readable_kbs=UNSCOPED)
            out = overlay.get_outlinks("source", "test", readable_kbs=UNSCOPED)

            assert sorted(row["prefix"] for row in back) == ["ops", "ops-kb"]
            assert sorted(row["note"] for row in back) == ["m", "o"]
            assert sorted(row["prefix"] for row in out) == ["ops", "ops-kb"]
        finally:
            main_db.close()
            diff_db.close()

    @pytest.mark.parametrize("direction", ["backlinks", "outlinks"])
    @pytest.mark.parametrize(
        "relations",
        [("supports", "contradicts"), ("custom_one", "custom_two")],
    )
    @pytest.mark.parametrize(
        ("main_relations", "diff_relations", "expected"),
        [
            pytest.param(
                (0, 1),
                (),
                (0, 1),
                marks=pytest.mark.control(reason="An empty overlay already preserves main rows"),
                id="main-only",
            ),
            pytest.param((0,), (1,), (0, 1), id="split-between-stores"),
            pytest.param((), (0, 1), (0, 1), id="both-in-overlay"),
            pytest.param(
                (0,),
                (0,),
                (0,),
                marks=pytest.mark.control(reason="The same link already uses the overlay row"),
                id="same-link-diff-wins",
            ),
            pytest.param(
                (0,),
                (),
                (0,),
                marks=pytest.mark.control(
                    reason="Overlay reads do not hide links removed from diff"
                ),
                id="removed-from-overlay",
            ),
        ],
    )
    def test_relation_identity(
        self, tmp_path, direction, relations, main_relations, diff_relations, expected
    ):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            for db, title in [(main_db, "Main"), (diff_db, "Overlay")]:
                _insert_entry(db, "source", "test", f"{title} source")
                _insert_entry(db, "target", "test", f"{title} target")

            for db, indices, note in [
                (main_db, main_relations, "main"),
                (diff_db, diff_relations, "overlay"),
            ]:
                db._backend._sync_links(
                    "source",
                    "test",
                    [{"target": "target", "relation": relations[i], "note": note} for i in indices],
                )
                db.session.commit()

            if not diff_relations:
                # Model a removal in the diff: it has the edited entry but no link.
                diff_db._backend._sync_links(
                    "source", "test", [{"target": "target", "relation": relations[0]}]
                )
                diff_db.session.commit()
                diff_db._backend._sync_links("source", "test", [])
                diff_db.session.commit()

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            if direction == "backlinks":
                rows = overlay.get_backlinks("target", "test", readable_kbs=UNSCOPED)
                relation_field = "forward_relation"
                other_end = "source"
            else:
                rows = overlay.get_outlinks("source", "test", readable_kbs=UNSCOPED)
                relation_field = "relation"
                other_end = "target"

            assert len(rows) == len(expected)
            assert {row[relation_field] for row in rows} == {relations[i] for i in expected}
            assert {(row["id"], row["kb_name"]) for row in rows} == {(other_end, "test")}
            for row in rows:
                index = relations.index(row[relation_field])
                assert row["note"] == ("overlay" if index in diff_relations else "main")
        finally:
            main_db.close()
            diff_db.close()


class TestOverlayResolved:
    """``resolved`` is the overlay reader's answer, not either half's (#64).

    An entry exists in the overlay when the diff or main holds it
    (``OverlaySearchBackend.get_entry``); each half computes ``resolved``
    against its own ``entry`` table, so the merge must settle it again.
    """

    @staticmethod
    def _link(db, source, kb, target, target_kb):
        db._backend._sync_links(
            source,
            kb,
            [{"target": target, "kb": target_kb, "relation": "x", "prefix": None, "note": ""}],
        )
        db.session.commit()

    @staticmethod
    def _row(overlay, target, readable_kbs=UNSCOPED):
        rows = overlay.get_outlinks("source", "test", readable_kbs=readable_kbs)
        return next(r for r in rows if r["id"] == target)

    @pytest.fixture
    def dbs(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        _insert_entry(main_db, "source", "test", "Source")
        yield main_db, diff_db
        main_db.close()
        diff_db.close()

    def test_a_target_created_in_the_diff_resolves_a_link_held_by_main(self, dbs):
        main_db, diff_db = dbs
        self._link(main_db, "source", "test", "newone", "test")
        _insert_entry(diff_db, "newone", "test", "New one", entry_type="event")
        overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)

        assert overlay.get_entry("newone", "test") is not None
        row = self._row(overlay, "newone")
        assert row["resolved"] is True
        assert (row["title"], row["entry_type"]) == ("New one", "event")
        assert "resolved_in_kbs" not in row

    def test_a_target_held_only_by_main_resolves_a_link_held_by_the_diff(self, dbs):
        main_db, diff_db = dbs
        _insert_entry(main_db, "oldone", "test", "Old one")
        _insert_entry(diff_db, "source", "test", "Source, edited")
        self._link(diff_db, "source", "test", "oldone", "test")
        overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)

        assert overlay.get_entry("oldone", "test") is not None
        assert self._row(overlay, "oldone")["resolved"] is True

    def test_a_target_the_diff_created_and_deleted_is_unresolved_again(self, dbs):
        """A target held by main and deleted in the diff still resolves: the
        overlay has no tombstones, and `get_entry` still finds it."""
        main_db, diff_db = dbs
        self._link(main_db, "source", "test", "newone", "test")
        _insert_entry(diff_db, "newone", "test", "New one")
        overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
        assert self._row(overlay, "newone")["resolved"] is True

        overlay.delete_entry("newone", "test")

        assert overlay.get_entry("newone", "test") is None
        row = self._row(overlay, "newone")
        assert row["resolved"] is False and row["resolved_in_kbs"] == []

    def test_a_tombstoned_main_target_is_unresolved(self, dbs):
        main_db, diff_db = dbs
        _insert_entry(main_db, "oldone", "test", "Old one")
        self._link(main_db, "source", "test", "oldone", "test")
        overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
        assert self._row(overlay, "oldone")["resolved"] is True

        overlay.delete_entry("oldone", "test")

        row = self._row(overlay, "oldone")
        assert row["resolved"] is False
        assert row["title"] is None and row["entry_type"] is None
        assert row["resolved_in_kbs"] == []

    def test_other_kbs_holding_the_id_are_named_from_both_halves_and_only_readable_ones(self, dbs):
        main_db, diff_db = dbs
        self._link(main_db, "source", "test", "widget", "test")
        _insert_entry(main_db, "widget", "ops", "Widget in ops")
        _insert_entry(diff_db, "widget", "research", "Widget in research")
        _insert_entry(diff_db, "widget", "secret", "Widget in secret")
        overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)

        row = self._row(overlay, "widget", readable_kbs={"test", "ops", "research"})
        assert row["resolved"] is False
        assert row["resolved_in_kbs"] == ["ops", "research"]
        row = self._row(overlay, "widget", readable_kbs={"test"})
        assert row["resolved"] is False and row["resolved_in_kbs"] == []

    def test_a_target_in_an_unreadable_kb_stays_unresolved_whichever_half_holds_it(self, dbs):
        main_db, diff_db = dbs
        self._link(main_db, "source", "test", "widget", "secret")
        _insert_entry(diff_db, "widget", "secret", "Widget in secret")
        overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)

        row = self._row(overlay, "widget", readable_kbs={"test"})
        assert row["resolved"] is False
        assert row["resolved_in_kbs"] == [] and row["title"] is None
        assert self._row(overlay, "widget", readable_kbs=UNSCOPED)["resolved"] is True


class TestOverlayMergeHelper:
    def test_empty_diff_returns_main(self):
        main = [{"id": "a", "kb_name": "t", "title": "A"}]
        result = OverlaySearchBackend._merge_entry_lists(main, [])
        assert result == main

    def test_diff_wins_on_id(self):
        main = [{"id": "a", "kb_name": "t", "title": "Main A"}]
        diff = [{"id": "a", "kb_name": "t", "title": "Diff A"}]
        result = OverlaySearchBackend._merge_entry_lists(main, diff)
        assert len(result) == 1
        assert result[0]["title"] == "Diff A"

    def test_new_diff_entries_appended(self):
        main = [{"id": "a", "kb_name": "t", "title": "A"}]
        diff = [{"id": "b", "kb_name": "t", "title": "B"}]
        result = OverlaySearchBackend._merge_entry_lists(main, diff)
        assert len(result) == 2
        ids = {r["id"] for r in result}
        assert ids == {"a", "b"}


class TestWorktreeDB:
    def test_get_entry_uses_overlay(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "e1", "test", "Main")
            _insert_entry(diff_db, "e1", "test", "Diff")

            wt_db = WorktreeDB(main_db, diff_db)
            entry = wt_db.get_entry("e1", "test")
            assert entry["title"] == "Diff"
        finally:
            main_db.close()
            diff_db.close()

    def test_getattr_delegates_to_main(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            wt_db = WorktreeDB(main_db, diff_db)
            # db_path is on the main DB
            assert wt_db.db_path == main_db.db_path
        finally:
            main_db.close()
            diff_db.close()

    def test_vec_available_from_main(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            wt_db = WorktreeDB(main_db, diff_db)
            assert wt_db.vec_available == main_db.vec_available
            assert wt_db.backend.vec_available == main_db.backend.vec_available
        finally:
            main_db.close()
            diff_db.close()


def _upsert_full(db: PyriteDB, entry_id: str, kb_name: str, title: str, **extra) -> None:
    """Upsert a complete entry row, with any derived rows in ``extra``
    (``_refs``, ``_edge_endpoints``), the way a write through a backend
    carries them."""
    _ensure_kb(db, kb_name)
    entry_data = {
        "id": entry_id,
        "kb_name": kb_name,
        "entry_type": extra.get("entry_type", "note"),
        "title": title,
        "body": "",
        "summary": "",
        "file_path": f"/test/{entry_id}.md",
        "date": None,
        "importance": 5,
        "status": None,
        "location": None,
        "assignee": None,
        "assigned_at": None,
        "priority": None,
        "due_date": None,
        "start_date": None,
        "end_date": None,
        "coordinates": None,
        "lifecycle": "active",
        "metadata": {},
        "tags": [],
        "sources": [],
        "links": [],
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        "created_by": None,
        "modified_by": None,
    }
    entry_data.update(extra)
    db._backend.upsert_entry(entry_data)


_REF = {"target_id": "t1", "target_kb": "test", "field_name": "related"}
_ENDPOINTS = [
    {
        "role": "source",
        "field_name": "employee",
        "endpoint_id": "person-1",
        "endpoint_kb": "test",
        "edge_type": "employment",
    },
    {
        "role": "target",
        "field_name": "employer",
        "endpoint_id": "company-1",
        "endpoint_kb": "test",
        "edge_type": "employment",
    },
]


class TestOverlayRefsAndEdges:
    """Derived rows (entry_ref, edge_endpoint) are written only to the diff,
    so the overlay's reads answer from the diff for an entry the diff holds
    (#1733): a ref written through the overlay is visible, and one the diff
    removed does not reappear from main."""

    def test_ref_written_to_diff_is_read_back(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "t1", "test", "Target in Main")
            _upsert_full(diff_db, "s1", "test", "Source in Diff", _refs=[_REF])

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            rows = overlay.get_refs_from("s1", "test")
            assert [(r["id"], r["kb_name"]) for r in rows] == [("t1", "test")]
            # The target exists only in main: its title is filled from main,
            # where the diff's own join found no row.
            assert rows[0]["title"] == "Target in Main"
            assert [r["id"] for r in overlay.get_refs_to("t1", "test")] == ["s1"]
        finally:
            main_db.close()
            diff_db.close()

    def test_ref_removed_in_diff_is_not_resurrected_from_main(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "t1", "test", "Target in Main")
            _upsert_full(main_db, "s1", "test", "Source", _refs=[_REF])
            # The diff holds the entry with the ref removed.
            _upsert_full(diff_db, "s1", "test", "Source Edited", _refs=[])

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            assert overlay.get_refs_from("s1", "test") == []
            assert overlay.get_refs_to("t1", "test") == []
        finally:
            main_db.close()
            diff_db.close()

    def test_main_ref_reads_unchanged_when_diff_holds_nothing(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "t1", "test", "Target in Main")
            _upsert_full(main_db, "s1", "test", "Source", _refs=[_REF])

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            assert [r["id"] for r in overlay.get_refs_from("s1", "test")] == ["t1"]
            assert [r["id"] for r in overlay.get_refs_to("t1", "test")] == ["s1"]
        finally:
            main_db.close()
            diff_db.close()

    def test_edge_written_to_diff_is_read_back(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "person-1", "test", "Person One")
            _insert_entry(main_db, "company-1", "test", "Company One")
            _upsert_full(
                diff_db,
                "edge-1",
                "test",
                "Edge in Diff",
                entry_type="employment",
                _edge_endpoints=_ENDPOINTS,
            )

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            rows = overlay.get_edge_endpoints("edge-1", "test")
            assert {(r["role"], r["endpoint_id"]) for r in rows} == {
                ("source", "person-1"),
                ("target", "company-1"),
            }
            # Endpoints exist only in main: titles filled from main.
            assert {r["endpoint_id"]: r["title"] for r in rows} == {
                "person-1": "Person One",
                "company-1": "Company One",
            }
            assert [r["id"] for r in overlay.get_edges_by_endpoint("person-1", "test")] == [
                "edge-1"
            ]
            assert [
                r["id"] for r in overlay.get_edges_between("person-1", "company-1", "test")
            ] == ["edge-1"]
        finally:
            main_db.close()
            diff_db.close()

    def test_edge_removed_in_diff_is_not_resurrected_from_main(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "person-1", "test", "Person One")
            _insert_entry(main_db, "company-1", "test", "Company One")
            _upsert_full(
                main_db,
                "edge-1",
                "test",
                "Edge",
                entry_type="employment",
                _edge_endpoints=_ENDPOINTS,
            )
            _upsert_full(
                diff_db,
                "edge-1",
                "test",
                "Edge Edited",
                entry_type="employment",
                _edge_endpoints=[],
            )

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            assert overlay.get_edge_endpoints("edge-1", "test") == []
            assert overlay.get_edges_by_endpoint("person-1", "test") == []
            assert overlay.get_edges_between("person-1", "company-1", "test") == []
        finally:
            main_db.close()
            diff_db.close()

    def test_worktree_db_reads_refs_through_the_overlay(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "t1", "test", "Target in Main")
            _upsert_full(diff_db, "s1", "test", "Source in Diff", _refs=[_REF])

            wdb = WorktreeDB(main_db, diff_db)
            assert [r["id"] for r in wdb.get_refs_from("s1", "test")] == ["t1"]
            assert [r["id"] for r in wdb.get_refs_to("t1", "test")] == ["s1"]
        finally:
            main_db.close()
            diff_db.close()

    @staticmethod
    def _upsert_overlay(
        overlay: OverlaySearchBackend,
        diff_db: PyriteDB,
        entry_id: str,
        kb_name: str,
        title: str,
        **extra,
    ) -> None:
        _ensure_kb(diff_db, kb_name)
        entry_data = {
            "id": entry_id,
            "kb_name": kb_name,
            "entry_type": extra.get("entry_type", "note"),
            "title": title,
            "body": "",
            "summary": "",
            "file_path": f"/test/{entry_id}.md",
            "date": None,
            "importance": 5,
            "status": None,
            "location": None,
            "assignee": None,
            "assigned_at": None,
            "priority": None,
            "due_date": None,
            "start_date": None,
            "end_date": None,
            "coordinates": None,
            "lifecycle": "active",
            "metadata": {},
            "tags": [],
            "sources": [],
            "links": [],
            "created_at": "2026-01-01T00:00:00",
            "updated_at": "2026-01-01T00:00:00",
            "created_by": None,
            "modified_by": None,
        }
        entry_data.update(extra)
        overlay.upsert_entry(entry_data)

    def test_deleted_main_source_is_hidden_from_ref_reads(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        ref_t2 = {"target_id": "t2", "target_kb": "test", "field_name": "related"}
        try:
            _insert_entry(main_db, "t1", "test", "Target in Main")
            _insert_entry(main_db, "t2", "test", "Second Target")
            _upsert_full(main_db, "s1", "test", "Source One", _refs=[_REF])
            _upsert_full(main_db, "s_keep_1", "test", "Keep One", _refs=[ref_t2])
            _upsert_full(main_db, "s_drop", "test", "Drop Source", _refs=[ref_t2])
            _upsert_full(main_db, "s_keep_2", "test", "Keep Two", _refs=[ref_t2])
            _upsert_full(diff_db, "s_diff", "test", "Diff Source", _refs=[ref_t2])

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            assert overlay.delete_entry("s1", "test") is True
            assert overlay.delete_entry("s_drop", "test") is True

            assert overlay.get_refs_from("s1", "test") == []
            assert overlay.get_refs_to("t1", "test") == []
            expected_t2_main = [
                r["id"] for r in main_db._backend.get_refs_to("t2", "test") if r["id"] != "s_drop"
            ]
            expected_t2 = [*expected_t2_main, "s_diff"]
            assert [r["id"] for r in overlay.get_refs_to("t2", "test")] == expected_t2

            wdb = WorktreeDB(main_db, diff_db)
            assert wdb.get_refs_from("s1", "test") == []
            assert wdb.get_refs_to("t1", "test") == []
            assert [r["id"] for r in wdb.get_refs_to("t2", "test")] == expected_t2

            # Non-overlay main reads stay untouched.
            assert [r["id"] for r in main_db._backend.get_refs_from("s1", "test")] == ["t1"]
            assert [r["id"] for r in main_db._backend.get_refs_to("t1", "test")] == ["s1"]
        finally:
            main_db.close()
            diff_db.close()

    def test_tombstoned_target_clears_title_and_type_in_ref_reads(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        ref_t2 = {"target_id": "t2", "target_kb": "test", "field_name": "related"}
        try:
            _insert_entry(main_db, "t1", "test", "Target in Main", entry_type="note")
            _insert_entry(main_db, "t2", "test", "Kept Target", entry_type="article")
            _upsert_full(diff_db, "s2", "test", "Diff Source", _refs=[_REF, ref_t2])
            _upsert_full(main_db, "s3", "test", "Main Source", _refs=[_REF, ref_t2])

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            assert overlay.delete_entry("t1", "test") is True

            expected = [("t1", None, None), ("t2", "Kept Target", "article")]
            diff_rows = overlay.get_refs_from("s2", "test")
            assert [(r["id"], r["title"], r["entry_type"]) for r in diff_rows] == expected

            main_rows = overlay.get_refs_from("s3", "test")
            assert [(r["id"], r["title"], r["entry_type"]) for r in main_rows] == expected

            wdb = WorktreeDB(main_db, diff_db)
            wdb_diff_rows = wdb.get_refs_from("s2", "test")
            assert [(r["id"], r["title"], r["entry_type"]) for r in wdb_diff_rows] == expected
            wdb_main_rows = wdb.get_refs_from("s3", "test")
            assert [(r["id"], r["title"], r["entry_type"]) for r in wdb_main_rows] == expected

            # Non-overlay main reads still resolve main's own target metadata.
            raw_main_rows = main_db._backend.get_refs_from("s3", "test")
            assert [(r["id"], r["title"], r["entry_type"]) for r in raw_main_rows] == [
                ("t1", "Target in Main", "note"),
                ("t2", "Kept Target", "article"),
            ]
        finally:
            main_db.close()
            diff_db.close()

    def test_recreated_source_and_target_in_diff_override_tombstones(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        ref_t2 = {"target_id": "t2", "target_kb": "test", "field_name": "related"}
        try:
            _insert_entry(main_db, "t1", "test", "Target in Main", entry_type="note")
            _insert_entry(main_db, "t2", "test", "Second Target", entry_type="note")
            _upsert_full(main_db, "s1", "test", "Source One", _refs=[_REF])
            _upsert_full(main_db, "s3", "test", "Source Three", _refs=[_REF])

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            assert overlay.delete_entry("s1", "test") is True
            assert overlay.get_refs_from("s1", "test") == []
            assert [r["id"] for r in overlay.get_refs_to("t1", "test")] == ["s3"]

            self._upsert_overlay(
                overlay,
                diff_db,
                "s1",
                "test",
                "Source Reborn",
                _refs=[ref_t2],
            )
            assert ("s1", "test") not in overlay._tombstones()
            s1_refs = overlay.get_refs_from("s1", "test")
            assert [(r["id"], r["title"]) for r in s1_refs] == [("t2", "Second Target")]
            assert [r["id"] for r in overlay.get_refs_to("t1", "test")] == ["s3"]
            assert [r["id"] for r in overlay.get_refs_to("t2", "test")] == ["s1"]

            assert overlay.delete_entry("t1", "test") is True
            s3_deleted_rows = overlay.get_refs_from("s3", "test")
            assert [(r["id"], r["title"], r["entry_type"]) for r in s3_deleted_rows] == [
                ("t1", None, None),
            ]

            self._upsert_overlay(
                overlay,
                diff_db,
                "t1",
                "test",
                "Target Reborn",
                entry_type="article",
            )
            assert ("t1", "test") not in overlay._tombstones()
            s3_reborn_rows = overlay.get_refs_from("s3", "test")
            assert [(r["id"], r["title"], r["entry_type"]) for r in s3_reborn_rows] == [
                ("t1", "Target Reborn", "article"),
            ]
        finally:
            main_db.close()
            diff_db.close()

    @pytest.mark.control(reason="diff DB without overlay_tombstone reads refs cleanly")
    def test_ref_reads_without_tombstone_table_leave_table_absent(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        try:
            _insert_entry(main_db, "t1", "test", "Target in Main")
            _upsert_full(main_db, "s1", "test", "Main Source", _refs=[_REF])
            _upsert_full(diff_db, "s2", "test", "Diff Source", _refs=[_REF])

            with diff_db._backend._raw_cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS overlay_tombstone")

            overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
            s1_rows = overlay.get_refs_from("s1", "test")
            assert [(r["id"], r["title"]) for r in s1_rows] == [("t1", "Target in Main")]
            s2_rows = overlay.get_refs_from("s2", "test")
            assert [(r["id"], r["title"]) for r in s2_rows] == [("t1", "Target in Main")]
            assert [r["id"] for r in overlay.get_refs_to("t1", "test")] == ["s1", "s2"]

            with diff_db._backend._raw_cursor() as cur:
                tables = cur.execute(
                    "SELECT 1 FROM sqlite_master WHERE name = 'overlay_tombstone'"
                ).fetchall()
            assert tables == []
        finally:
            main_db.close()
            diff_db.close()


class TestOverlayCountMatchesList:
    """count_entries equals len(list_entries) under every filter (#2150)."""

    @pytest.fixture
    def overlay_dbs(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        _insert_entry(main_db, "m-open", "test", "Open", status="open", importance=8)
        _insert_entry(main_db, "m-done", "test", "Done", status="done", importance=2)
        _insert_entry(main_db, "m-low", "test", "Low", status="open", importance=1)
        # The diff edits a main entry (same id) and adds a new one.
        _insert_entry(diff_db, "m-open", "test", "Open edited", status="open", importance=8)
        _insert_entry(diff_db, "d-new", "test", "New", status="open", importance=9)
        # The diff moves a main entry into the filtered set.
        _insert_entry(diff_db, "m-done", "test", "Reopened", status="open", importance=7)
        yield main_db, diff_db, OverlaySearchBackend(main_db._backend, diff_db._backend)
        main_db.close()
        diff_db.close()

    @pytest.mark.parametrize(
        "filters",
        [
            {},
            {"status": "open"},
            {"status": "done"},
            {"min_importance": 5},
            {"status": "open", "min_importance": 5},
            {"include_archived": True},
        ],
    )
    def test_count_equals_list_length(self, overlay_dbs, filters):
        _main_db, _diff_db, overlay = overlay_dbs
        listed = overlay.list_entries(kb_name="test", limit=0, **filters)
        assert overlay.count_entries(kb_name="test", **filters) == len(listed)

    def test_filtered_count_value(self, overlay_dbs):
        _main_db, _diff_db, overlay = overlay_dbs
        # m-open, d-new and the reopened m-done; m-low is below the floor.
        assert overlay.count_entries(kb_name="test", min_importance=5) == 3
        assert overlay.count_entries(kb_name="test", status="open") == 4


class TestOverlayDeleteTombstone:
    """Deleting a main entry in the change set hides it everywhere (#2150)."""

    @pytest.fixture
    def dbs(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        _insert_entry(main_db, "keep", "test", "Keep", tags=["shared"])
        _insert_entry(main_db, "gone", "test", "Gone", tags=["shared"], body="zebra")
        overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
        yield main_db, diff_db, overlay
        main_db.close()
        diff_db.close()

    def test_deleted_main_entry_is_hidden_from_every_read(self, dbs):
        main_db, _diff_db, overlay = dbs
        assert overlay.delete_entry("gone", "test") is True

        assert overlay.get_entry("gone", "test") is None
        assert overlay.get_entries([("gone", "test"), ("keep", "test")])[0]["id"] == "keep"
        assert [e["id"] for e in overlay.list_entries(kb_name="test", limit=0)] == ["keep"]
        assert overlay.count_entries(kb_name="test") == 1
        assert overlay.search("zebra", kb_name="test") == []
        assert [e["id"] for e in overlay.search_by_tag("shared", "test")] == ["keep"]
        # Main is untouched.
        assert main_db._backend.get_entry("gone", "test") is not None

    def test_ids_folding_like_sees_the_diff_and_not_a_tombstoned_main_id(self, dbs):
        """ADR-0055 3.2's live ids (#2569): main's, less the tombstoned, plus the diff's."""
        main_db, diff_db, overlay = dbs
        _insert_entry(main_db, "GONE", "test", "Gone upper")
        _insert_entry(diff_db, "Gone", "test", "Gone in the change set")
        overlay.delete_entry("gone", "test")
        assert overlay.entry_ids_folding_like("gone", "test") == ["GONE", "Gone"]

    def test_meta_states_are_the_diffs_and_never_a_tombstoned_main_rows(self, dbs):
        """#2569: a row the change set holds answers with its own state (or
        none), main's for the rest, and a tombstoned main row has none."""
        main_db, diff_db, overlay = dbs
        _insert_entry(main_db, "kept", "test", "Kept", meta_state="main-kept")
        _insert_entry(main_db, "edited", "test", "Edited", meta_state="main-edited")
        _insert_entry(diff_db, "edited", "test", "Edited in the change set")
        _insert_entry(main_db, "dropped", "test", "Dropped", meta_state="main-dropped")
        _insert_entry(diff_db, "added", "test", "Added", meta_state="diff-added")
        overlay.delete_entry("dropped", "test")
        ids = [(i, "test") for i in ("kept", "edited", "dropped", "added", "nope")]
        assert overlay.entry_meta_states(ids) == {
            ("kept", "test"): "main-kept",
            ("added", "test"): "diff-added",
        }

    def test_tombstone_survives_a_new_overlay_over_the_same_diff(self, dbs):
        main_db, diff_db, overlay = dbs
        overlay.delete_entry("gone", "test")
        again = OverlaySearchBackend(main_db._backend, diff_db._backend)
        assert again.get_entry("gone", "test") is None

    def test_reupsert_clears_the_tombstone(self, dbs):
        _main_db, diff_db, overlay = dbs
        overlay.delete_entry("gone", "test")
        _insert_entry(diff_db, "gone", "test", "Back again")
        assert overlay.get_entry("gone", "test")["title"] == "Back again"
        assert overlay.count_entries(kb_name="test") == 2
        # Deleting the diff's copy hides it again rather than exposing main's.
        overlay.delete_entry("gone", "test")
        assert overlay.get_entry("gone", "test") is None

    def test_deleting_an_unknown_entry_returns_false(self, dbs):
        _main_db, _diff_db, overlay = dbs
        assert overlay.delete_entry("nope", "test") is False
        assert overlay.count_entries(kb_name="test") == 2

    def test_delete_through_worktree_db_hides_the_entry(self, dbs):
        main_db, diff_db, _overlay = dbs
        wt = WorktreeDB(main_db, diff_db)
        wt.delete_entry("gone", "test")
        assert wt.get_entry("gone", "test") is None

    def test_diff_database_without_the_table_reads_as_no_tombstones(self, dbs):
        _main_db, diff_db, overlay = dbs
        with diff_db._backend._raw_cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS overlay_tombstone")
            tables = cur.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'overlay_tombstone'"
            ).fetchall()
        assert tables == []
        assert overlay._tombstones() == set()
        assert overlay.get_entry("gone", "test") is not None
        assert overlay.count_entries(kb_name="test") == 2
        # Clearing a tombstone that was never recorded must not create the table.
        # The first delete creates the table; a second overlay re-creating it is harmless.
        overlay.delete_entry("gone", "test")
        OverlaySearchBackend(_main_db._backend, diff_db._backend).delete_entry("keep", "test")
        assert overlay._tombstones() == {("gone", "test"), ("keep", "test")}

    def test_orphans_and_most_linked_hide_tombstoned_entries(self, dbs):
        _main_db, _diff_db, overlay = dbs
        assert {o["id"] for o in overlay.get_orphans("test", readable_kbs=UNSCOPED)} == {
            "keep",
            "gone",
        }
        overlay.delete_entry("gone", "test")
        assert {o["id"] for o in overlay.get_orphans("test", readable_kbs=UNSCOPED)} == {"keep"}
        assert [r["id"] for r in overlay.get_most_linked("test", limit=1)] == ["keep"]


class TestOverlayMergeIsNotCapped:
    """The merge reads every row, not a fixed window (#2150)."""

    @pytest.fixture
    def dbs(self, tmp_path, monkeypatch):
        from pyrite.storage.backends import overlay_backend

        monkeypatch.setattr(overlay_backend, "_MERGE_PAGE_SIZE", 4)
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        yield main_db, diff_db
        main_db.close()
        diff_db.close()

    def test_rows_beyond_one_page_are_all_merged(self, dbs):
        main_db, diff_db = dbs
        for i in range(11):
            _insert_entry(main_db, f"m{i:02d}", "test", f"Main {i}", body="needle")
        for i in range(6):
            _insert_entry(diff_db, f"d{i:02d}", "test", f"Diff {i}", body="needle")
        _insert_entry(diff_db, "m00", "test", "Main 0 edited", body="needle")

        overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
        assert len(overlay.list_entries(kb_name="test", limit=0)) == 17
        assert overlay.count_entries(kb_name="test") == 17
        assert len(overlay.search("needle", kb_name="test", limit=0)) == 17
        assert len(overlay.list_entries(kb_name="test", limit=5, offset=14)) == 3


class TestOverlayDiffOverridesBeyondLimit:
    """A main hit whose edit lies past the diff's limit is not stale (#2150)."""

    @pytest.fixture
    def overlay_dbs(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        yield main_db, diff_db
        main_db.close()
        diff_db.close()

    def test_edited_main_entry_wins_in_tag_searches(self, overlay_dbs):
        main_db, diff_db = overlay_dbs
        _insert_entry(main_db, "m-edit", "test", "Old title", tags=["shared/x"])
        for i in range(5):
            _insert_entry(diff_db, f"d{i}", "test", f"Diff {i}", tags=["shared/x"])
        _insert_entry(diff_db, "m-edit", "test", "New title", tags=["shared/x"])
        overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)

        for rows in (
            overlay.search_by_tag("shared/x", "test", limit=1),
            overlay.search_by_tag_prefix("shared", "test", limit=1),
        ):
            assert [r["title"] for r in rows] == ["New title"]


class TestOverlaySemanticTombstones:
    """Semantic search drops tombstoned main entries (#2150)."""

    def test_tombstoned_entry_is_filtered_and_window_widened(self, tmp_path):
        diff_db = _make_db(tmp_path / "diff.db")

        class FakeMain:
            def __init__(self):
                self.limits = []

            def search_semantic(self, embedding, kb_name, limit, *args, **kwargs):
                self.limits.append(limit)
                rows = [{"id": "gone", "kb_name": "test"}, {"id": "keep", "kb_name": "test"}]
                return rows[:limit]

        main = FakeMain()
        try:
            overlay = OverlaySearchBackend(main, diff_db._backend)
            overlay._add_tombstone("gone", "test")
            rows = overlay.search_semantic([0.0], kb_name="test", limit=1)
            assert [r["id"] for r in rows] == ["keep"]
            assert main.limits == [2]
        finally:
            diff_db.close()

    def test_capped_flag_survives_tombstone_filtering(self, tmp_path):
        from pyrite.storage.backends.protocol import SemanticRows

        diff_db = _make_db(tmp_path / "diff.db")

        class FakeMain:
            def search_semantic(self, embedding, kb_name, limit, *args, **kwargs):
                rows = SemanticRows(
                    [{"id": "gone", "kb_name": "test"}, {"id": "k", "kb_name": "test"}]
                )
                rows.capped = True
                return rows

        try:
            overlay = OverlaySearchBackend(FakeMain(), diff_db._backend)
            overlay._add_tombstone("gone", "test")
            rows = overlay.search_semantic([0.0], kb_name="test", limit=1)
            assert isinstance(rows, SemanticRows) and rows.capped is True
            assert [r["id"] for r in rows] == ["k"]
        finally:
            diff_db.close()


class TestOverlayTags:
    """`get_tags_for_entries` follows the rule `get_entries` does (#1986): the
    diff's entry wins, tags included; any other key reads main; a tombstoned
    main entry has none."""

    @pytest.fixture
    def dbs(self, tmp_path):
        main_db = _make_db(tmp_path / "main.db")
        diff_db = _make_db(tmp_path / "diff.db")
        _insert_entry(main_db, "both", "test", "Main", tags=["from-main"])
        _insert_entry(main_db, "stripped", "test", "Main", tags=["from-main"])
        _insert_entry(main_db, "main-only", "test", "Main", tags=["m1", "m2"])
        _insert_entry(main_db, "gone", "test", "Gone", tags=["from-main"])
        _insert_entry(diff_db, "both", "test", "Diff", tags=["from-diff"])
        _insert_entry(diff_db, "stripped", "test", "Diff", tags=[])
        _insert_entry(diff_db, "diff-only", "test", "Diff", tags=["d1"])
        overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
        yield main_db, diff_db, overlay
        main_db.close()
        diff_db.close()

    def test_diff_tags_win_main_fills_the_rest(self, dbs):
        _main, _diff, overlay = dbs
        keys = [
            ("both", "test"),
            ("main-only", "test"),
            ("diff-only", "test"),
            ("ghost", "test"),
        ]
        tags = overlay.get_tags_for_entries(keys)
        assert set(tags) == set(keys)
        assert tags[("both", "test")] == ["from-diff"]
        assert sorted(tags[("main-only", "test")]) == ["m1", "m2"]
        assert tags[("diff-only", "test")] == ["d1"]
        assert tags[("ghost", "test")] == []

    def test_an_entry_whose_tags_were_all_removed_in_the_diff_has_none(self, dbs):
        _main, _diff, overlay = dbs
        assert overlay.get_tags_for_entries([("stripped", "test")]) == {("stripped", "test"): []}
        # The same rule `get_entries` follows: the diff's row is the entry.
        row = overlay.get_entries([("stripped", "test")])[0]
        assert row["title"] == "Diff"

    def test_a_tombstoned_main_entry_has_no_tags(self, dbs):
        _main, _diff, overlay = dbs
        overlay.delete_entry("gone", "test")
        assert overlay.get_entries([("gone", "test")]) == []
        assert overlay.get_tags_for_entries([("gone", "test")]) == {("gone", "test"): []}

    def test_a_reupserted_entry_is_not_tombstoned(self, dbs):
        _main, diff, overlay = dbs
        overlay.delete_entry("gone", "test")
        _insert_entry(diff, "gone", "test", "Back", tags=["back"])
        assert overlay.get_tags_for_entries([("gone", "test")]) == {("gone", "test"): ["back"]}

    def test_no_keys(self, dbs):
        assert dbs[2].get_tags_for_entries([]) == {}
