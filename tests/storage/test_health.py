"""Tests for health checks over index entries."""

import logging
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.models import EventEntry
from pyrite.models.core_types import PersonEntry
from pyrite.services.access_policy import UNSCOPED
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository

pytestmark = pytest.mark.core  # the local smoke set; see scripts/test-affected

class TestUndeclaredTypesInHealth:
    """`check_health` must surface entries whose `entry_type` is not declared
    in the KB's `kb.yaml` types section.

    Context: `pyrite index build` silently accepts entries with any `type:`
    value. An entry with `type: timeline_event` indexes fine even if the KB's
    `kb.yaml` only declares `type: event`. This is how cascade-timeline drift
    went undetected for weeks. See ticket
    `kb/backlog/warn-on-undeclared-entry-type.md`.

    `check_health()` returns an `undeclared_types` list aggregated per
    `(kb, type)` with a count. Core types (note, event, person, ...) and
    all types declared in `kb.yaml` are treated as declared. If a KB has
    no `kb.yaml` at all, nothing is reported for it — we can't enforce
    what isn't configured.
    """

    def _make_config(self, tmpdir: Path, kb_path: Path) -> tuple[PyriteDB, PyriteConfig]:
        db_path = tmpdir / "index.db"
        db = PyriteDB(db_path)
        # Register the KB so upsert_entry's FK constraint is satisfied.
        db.register_kb(kb_path.name, "generic", str(kb_path), "")
        kb_config = KBConfig(
            name=kb_path.name, path=kb_path, kb_type="generic", description="Test KB"
        )
        config = PyriteConfig(knowledge_bases=[kb_config], settings=Settings(index_path=db_path))
        return db, config

    def test_undeclared_type_flagged(self):
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            kb_path = tmp / "cascade-timeline"
            kb_path.mkdir()
            # kb.yaml declares only the "event" type.
            (kb_path / "kb.yaml").write_text(
                "name: cascade-timeline\n"
                "kb_type: events\n"
                "types:\n"
                "  event:\n"
                "    description: A thing that happened\n"
                "    subdirectory: events\n"
            )

            db, config = self._make_config(tmp, kb_path)
            try:
                # Entry with an undeclared `timeline_event` type — not in
                # kb.yaml and not in CORE_TYPES.
                db.upsert_entry(
                    {
                        "id": "tl-1",
                        "kb_name": kb_path.name,
                        "entry_type": "timeline_event",
                        "title": "Undeclared",
                        "body": "body",
                        "file_path": str(kb_path / "tl-1.md"),
                    }
                )
                # Entry whose type IS declared — must NOT be reported.
                db.upsert_entry(
                    {
                        "id": "ev-1",
                        "kb_name": kb_path.name,
                        "entry_type": "event",
                        "title": "Declared",
                        "body": "body",
                        "file_path": str(kb_path / "ev-1.md"),
                    }
                )

                index_mgr = IndexManager(db, config)
                health = index_mgr.check_health()

                assert "undeclared_types" in health, (
                    "check_health must expose an 'undeclared_types' field"
                )
                undeclared = health["undeclared_types"]
                assert {
                    "kb": kb_path.name,
                    "type": "timeline_event",
                    "count": 1,
                } in undeclared, f"expected timeline_event row, got {undeclared}"
                # The declared type must not appear as undeclared.
                for row in undeclared:
                    assert row["type"] != "event", (
                        f"declared type 'event' must not be flagged: {row}"
                    )
            finally:
                db.close()

    def test_core_types_require_declaration(self):
        """Core types are reported when a typed KB does not declare them."""
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            kb_path = tmp / "core-kb"
            kb_path.mkdir()
            (kb_path / "kb.yaml").write_text(
                "name: core-kb\nkb_type: generic\ntypes:\n  event:\n    description: A thing\n"
            )

            db, config = self._make_config(tmp, kb_path)
            try:
                db.upsert_entry(
                    {
                        "id": "n-1",
                        "kb_name": kb_path.name,
                        "entry_type": "note",
                        "title": "Core note",
                        "body": "body",
                        "file_path": str(kb_path / "n-1.md"),
                    }
                )

                index_mgr = IndexManager(db, config)
                health = index_mgr.check_health()
                assert {"kb": kb_path.name, "type": "note", "count": 1} in health[
                    "undeclared_types"
                ]
            finally:
                db.close()

    def test_kb_without_kb_yaml_not_warned(self):
        """A KB with no kb.yaml has no declared-type list to enforce —
        we must not emit warnings for it."""
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            kb_path = tmp / "no-yaml-kb"
            kb_path.mkdir()
            # NOTE: no kb.yaml written here.

            db, config = self._make_config(tmp, kb_path)
            try:
                db.upsert_entry(
                    {
                        "id": "x-1",
                        "kb_name": kb_path.name,
                        "entry_type": "utterly_made_up_type",
                        "title": "Weird",
                        "body": "body",
                        "file_path": str(kb_path / "x-1.md"),
                    }
                )

                index_mgr = IndexManager(db, config)
                health = index_mgr.check_health()
                undeclared = health.get("undeclared_types", [])
                for row in undeclared:
                    assert row["kb"] != kb_path.name, (
                        f"KB without kb.yaml must not be flagged: {row}"
                    )
            finally:
                db.close()



class TestInvalidStatusInHealth:
    """`check_health` must surface backlog entries whose `status` is not in the
    type's declared enum, reusing the registered plugin validators rather than
    hardcoding the enum in core.

    Context: 75 backlog items drifted onto an off-enum `completed` status that
    nothing caught until a manual grooming pass, silently breaking epic-progress
    rollups. See ticket
    `kb/backlog/enforce-backlog-status-enum-at-index-time.md`.
    """

    def _make_software_config(self, tmpdir: Path, kb_path: Path) -> tuple[PyriteDB, PyriteConfig]:
        db_path = tmpdir / "index.db"
        db = PyriteDB(db_path)
        db.register_kb(kb_path.name, "software", str(kb_path), "")
        kb_config = KBConfig(
            name=kb_path.name, path=kb_path, kb_type="software", description="Test KB"
        )
        config = PyriteConfig(knowledge_bases=[kb_config], settings=Settings(index_path=db_path))
        return db, config

    def test_invalid_status_flagged(self):
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            kb_path = tmp / "sw-kb"
            kb_path.mkdir()
            (kb_path / "kb.yaml").write_text(
                "name: sw-kb\n"
                "kb_type: software\n"
                "types:\n"
                "  backlog_item:\n"
                "    description: A work item\n"
            )

            db, config = self._make_software_config(tmp, kb_path)
            try:
                # Off-enum status — must be flagged.
                db.upsert_entry(
                    {
                        "id": "bad-1",
                        "kb_name": kb_path.name,
                        "entry_type": "backlog_item",
                        "title": "Bad status",
                        "body": "body",
                        "status": "completed",  # not in BACKLOG_STATUSES
                        "file_path": str(kb_path / "bad-1.md"),
                    }
                )
                # Valid status — must NOT be flagged.
                db.upsert_entry(
                    {
                        "id": "ok-1",
                        "kb_name": kb_path.name,
                        "entry_type": "backlog_item",
                        "title": "Good status",
                        "body": "body",
                        "status": "done",
                        "file_path": str(kb_path / "ok-1.md"),
                    }
                )

                index_mgr = IndexManager(db, config)
                health = index_mgr.check_health()

                assert "invalid_statuses" in health, (
                    "check_health must expose an 'invalid_statuses' field"
                )
                invalid = health["invalid_statuses"]
                bad_ids = {row["id"] for row in invalid}
                assert "bad-1" in bad_ids, f"expected bad-1 flagged, got {invalid}"
                assert "ok-1" not in bad_ids, f"valid status must not be flagged: {invalid}"
                bad_row = next(r for r in invalid if r["id"] == "bad-1")
                assert bad_row["status"] == "completed"
                assert "done" in bad_row["allowed"]
            finally:
                db.close()

    def test_superseded_status_accepted(self):
        """`superseded` was added to BACKLOG_STATUSES; it must not be flagged."""
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            kb_path = tmp / "sw-kb2"
            kb_path.mkdir()
            (kb_path / "kb.yaml").write_text(
                "name: sw-kb2\nkb_type: software\ntypes:\n  backlog_item:\n"
                "    description: A work item\n"
            )

            db, config = self._make_software_config(tmp, kb_path)
            try:
                db.upsert_entry(
                    {
                        "id": "sup-1",
                        "kb_name": kb_path.name,
                        "entry_type": "backlog_item",
                        "title": "Superseded item",
                        "body": "body",
                        "status": "superseded",
                        "file_path": str(kb_path / "sup-1.md"),
                    }
                )
                index_mgr = IndexManager(db, config)
                health = index_mgr.check_health()
                bad_ids = {row["id"] for row in health.get("invalid_statuses", [])}
                assert "sup-1" not in bad_ids, "superseded must be an accepted status"
            finally:
                db.close()

    def test_validator_lookup_failure_logs_warning_not_silent(self, caplog):
        """fail-open-exception-sweep site #2a: index.py's `get_validators_for_kb`
        call was wrapped in a bare `except Exception: kb_validators = []` with
        no log line -- a lookup failure silently disables the invalid-status
        check for the whole KB, and the drift detector built after the
        75-entry `completed` incident can turn itself off without a trace."""

        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            kb_path = tmp / "sw-kb3"
            kb_path.mkdir()
            (kb_path / "kb.yaml").write_text(
                "name: sw-kb3\nkb_type: software\ntypes:\n  backlog_item:\n"
                "    description: A work item\n"
            )

            db, config = self._make_software_config(tmp, kb_path)
            try:
                db.upsert_entry(
                    {
                        "id": "bad-2",
                        "kb_name": kb_path.name,
                        "entry_type": "backlog_item",
                        "title": "Bad status",
                        "body": "body",
                        "status": "completed",
                        "file_path": str(kb_path / "bad-2.md"),
                    }
                )
                index_mgr = IndexManager(db, config)

                with patch(
                    "pyrite.plugins.get_registry",
                    side_effect=RuntimeError("simulated registry failure"),
                ):
                    with caplog.at_level(logging.WARNING, logger="pyrite.storage.index"):
                        health = index_mgr.check_health()

                warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
                assert warnings, (
                    "expected a warning-level log when validator lookup fails; "
                    f"got {[(r.levelname, r.getMessage()) for r in caplog.records]}"
                )
                # The check degrades (no validators -> nothing flagged this
                # pass), but it must be visible in logs, not silent.
                assert health.get("invalid_statuses", []) == []
            finally:
                db.close()

    def test_broken_validator_logs_warning_not_silent(self, caplog):
        """fail-open-exception-sweep site #2b: a buggy/raising validator must
        not be silently skipped -- there must be a log line revealing that
        the check is degraded for that entry. The degrade-per-validator
        try/except now lives in `PluginRegistry.run_validators` (#379, the
        single call site both kb_schema.py and index.py use), so this test
        exercises the real registry with one conforming plugin plus one
        broken validator patched into its aggregation, rather than mocking
        `get_registry` wholesale (which would bypass `run_validators`
        entirely and prove nothing about the real degrade path)."""

        from pyrite.plugins.registry import PluginRegistry

        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            kb_path = tmp / "sw-kb4"
            kb_path.mkdir()
            (kb_path / "kb.yaml").write_text(
                "name: sw-kb4\nkb_type: software\ntypes:\n  backlog_item:\n"
                "    description: A work item\n"
            )

            db, config = self._make_software_config(tmp, kb_path)
            try:
                db.upsert_entry(
                    {
                        "id": "bad-3",
                        "kb_name": kb_path.name,
                        "entry_type": "backlog_item",
                        "title": "Bad status",
                        "body": "body",
                        "status": "completed",
                        "file_path": str(kb_path / "bad-3.md"),
                    }
                )
                index_mgr = IndexManager(db, config)

                def _broken_validator(entry_type, fields, ctx=None):
                    raise RuntimeError("simulated validator crash")

                broken_registry = PluginRegistry()
                broken_registry.get_validators_for_kb = lambda kb_type="": [_broken_validator]

                with patch("pyrite.plugins.get_registry", return_value=broken_registry):
                    with caplog.at_level(logging.WARNING, logger="pyrite.plugins.registry"):
                        health = index_mgr.check_health()

                warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
                assert warnings, (
                    "expected a warning-level log when a validator raises; "
                    f"got {[(r.levelname, r.getMessage()) for r in caplog.records]}"
                )
                assert health.get("invalid_statuses", []) == []
            finally:
                db.close()

    def test_validators_looked_up_once_per_kb_not_once_per_row(self):
        """Coordinator blocker 3: _check_invalid_status must build the
        validator list once per KB, not call get_validators_for_kb for
        every row. A KB with N entries used to mean N lookups (and N log
        lines from a broken validator, since PluginRegistry.run_validators
        warns every time it degrades) -- this pins the call count to one
        per KB regardless of entry count."""
        from pyrite.plugins.registry import PluginRegistry

        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            kb_path = tmp / "sw-kb5"
            kb_path.mkdir()
            (kb_path / "kb.yaml").write_text(
                "name: sw-kb5\nkb_type: software\ntypes:\n  backlog_item:\n"
                "    description: A work item\n"
            )

            db, config = self._make_software_config(tmp, kb_path)
            try:
                for i in range(5):
                    db.upsert_entry(
                        {
                            "id": f"row-{i}",
                            "kb_name": kb_path.name,
                            "entry_type": "backlog_item",
                            "title": f"Row {i}",
                            "body": "body",
                            "status": "completed",
                            "file_path": str(kb_path / f"row-{i}.md"),
                        }
                    )
                index_mgr = IndexManager(db, config)

                call_count = 0
                real_registry = PluginRegistry()
                real_get_validators_for_kb = real_registry.get_validators_for_kb

                def _counting_get_validators_for_kb(kb_type=""):
                    nonlocal call_count
                    call_count += 1
                    return real_get_validators_for_kb(kb_type)

                real_registry.get_validators_for_kb = _counting_get_validators_for_kb

                with patch("pyrite.plugins.get_registry", return_value=real_registry):
                    index_mgr.check_health()

                assert call_count == 1, (
                    f"expected get_validators_for_kb called once per KB (5 rows), "
                    f"got {call_count} calls"
                )
            finally:
                db.close()

    def test_no_validators_short_circuits_without_calling_run_validators(self):
        """Coordinator blocker 3: restore the no-validators short-circuit --
        a KB whose kb_type has no registered validators must skip the
        per-row status check entirely, not call run_validators (and log
        nothing) for every row."""
        from pyrite.plugins.registry import PluginRegistry

        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            kb_path = tmp / "sw-kb6"
            kb_path.mkdir()
            (kb_path / "kb.yaml").write_text(
                "name: sw-kb6\nkb_type: software\ntypes:\n  backlog_item:\n"
                "    description: A work item\n"
            )

            db, config = self._make_software_config(tmp, kb_path)
            try:
                db.upsert_entry(
                    {
                        "id": "row-0",
                        "kb_name": kb_path.name,
                        "entry_type": "backlog_item",
                        "title": "Row 0",
                        "body": "body",
                        "status": "completed",
                        "file_path": str(kb_path / "row-0.md"),
                    }
                )
                index_mgr = IndexManager(db, config)

                empty_registry = PluginRegistry()
                empty_registry._discovered = True  # no validators at all

                run_validators_called = False
                real_run_validators = empty_registry.run_validators

                def _spy_run_validators(*args, **kwargs):
                    nonlocal run_validators_called
                    run_validators_called = True
                    return real_run_validators(*args, **kwargs)

                empty_registry.run_validators = _spy_run_validators

                with patch("pyrite.plugins.get_registry", return_value=empty_registry):
                    health = index_mgr.check_health()

                assert not run_validators_called, (
                    "expected the no-validators short-circuit to skip run_validators entirely"
                )
                assert health.get("invalid_statuses", []) == []
            finally:
                db.close()



class TestRequiredFieldValidationInHealth:
    """`check_health` must surface entries whose kb.yaml `required:` fields
    are missing or empty.

    See ticket `kb/backlog/schema-required-field-validation.md`. The index
    silently accepts `type: timeline_event` entries missing `date:` even when
    kb.yaml declares `required: [date, title]`. Surface per-entry issues so
    drift can be fixed without waiting for query-time symptoms.
    """

    def _make_config(self, tmpdir: Path, kb_path: Path) -> tuple[PyriteDB, PyriteConfig]:
        db_path = tmpdir / "index.db"
        db = PyriteDB(db_path)
        db.register_kb(kb_path.name, "generic", str(kb_path), "")
        kb_config = KBConfig(
            name=kb_path.name, path=kb_path, kb_type="generic", description="Test KB"
        )
        config = PyriteConfig(knowledge_bases=[kb_config], settings=Settings(index_path=db_path))
        return db, config

    def test_missing_required_field_surfaces_in_health(self):
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            kb_path = tmp / "cascade-timeline"
            kb_path.mkdir()
            (kb_path / "kb.yaml").write_text(
                "name: cascade-timeline\n"
                "kb_type: events\n"
                "types:\n"
                "  timeline_event:\n"
                "    description: Event\n"
                "    required: [date, title]\n"
            )

            db, config = self._make_config(tmp, kb_path)
            try:
                # Missing `date`
                db.upsert_entry(
                    {
                        "id": "tl-missing-date",
                        "kb_name": kb_path.name,
                        "entry_type": "timeline_event",
                        "title": "Has title but no date",
                        "body": "body",
                        "file_path": str(kb_path / "tl-missing-date.md"),
                    }
                )
                # Has both — must NOT be reported.
                db.upsert_entry(
                    {
                        "id": "tl-ok",
                        "kb_name": kb_path.name,
                        "entry_type": "timeline_event",
                        "title": "Complete",
                        "body": "body",
                        "date": "2026-04-24",
                        "file_path": str(kb_path / "tl-ok.md"),
                    }
                )

                index_mgr = IndexManager(db, config)
                health = index_mgr.check_health()

                assert "missing_required_fields" in health, (
                    "check_health must expose a 'missing_required_fields' field"
                )
                missing = health["missing_required_fields"]
                flagged = [m for m in missing if m["id"] == "tl-missing-date"]
                assert len(flagged) == 1, (
                    f"expected tl-missing-date to be flagged once, got {missing}"
                )
                row = flagged[0]
                assert row["kb"] == kb_path.name
                assert row["type"] == "timeline_event"
                assert "date" in row["missing"]
                # Complete entry must not appear.
                assert not any(m["id"] == "tl-ok" for m in missing), (
                    f"complete entry must not be flagged: {missing}"
                )
            finally:
                db.close()

    def test_default_required_title_only(self):
        """Types without explicit `required:` default to ['title']. An entry
        with an empty title on such a type should be flagged; entries with
        titles should not."""
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            kb_path = tmp / "default-req-kb"
            kb_path.mkdir()
            (kb_path / "kb.yaml").write_text(
                "name: default-req-kb\n"
                "kb_type: generic\n"
                "types:\n"
                "  custom_type:\n"
                "    description: no required declared\n"
            )

            db, config = self._make_config(tmp, kb_path)
            try:
                db.upsert_entry(
                    {
                        "id": "no-title",
                        "kb_name": kb_path.name,
                        "entry_type": "custom_type",
                        "title": "",
                        "body": "body",
                        "file_path": str(kb_path / "no-title.md"),
                    }
                )

                index_mgr = IndexManager(db, config)
                health = index_mgr.check_health()

                missing = health.get("missing_required_fields", [])
                flagged = [m for m in missing if m["id"] == "no-title"]
                assert len(flagged) == 1
                assert "title" in flagged[0]["missing"]
            finally:
                db.close()

    def test_kb_without_kb_yaml_not_validated(self):
        """Required-field enforcement is a no-op for KBs without kb.yaml."""
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            kb_path = tmp / "no-yaml-kb"
            kb_path.mkdir()
            # No kb.yaml.

            db, config = self._make_config(tmp, kb_path)
            try:
                db.upsert_entry(
                    {
                        "id": "empty-everything",
                        "kb_name": kb_path.name,
                        "entry_type": "note",
                        "title": "",
                        "body": "",
                        "file_path": str(kb_path / "x.md"),
                    }
                )

                index_mgr = IndexManager(db, config)
                health = index_mgr.check_health()

                missing = health.get("missing_required_fields", [])
                assert not any(m["kb"] == kb_path.name for m in missing), (
                    f"KB without kb.yaml must not be validated: {missing}"
                )
            finally:
                db.close()


