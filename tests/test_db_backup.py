"""Tests for pyrite db backup and pyrite db restore CLI commands."""

import sqlite3

import pytest

from pyrite.config import KBConfig, KBType
from pyrite.models import EventEntry
from pyrite.storage.repository import KBRepository


@pytest.fixture
def db_env(cli_world, tmp_path):
    """Environment with a populated PyriteDB for backup/restore tests."""
    events_path = tmp_path / "events"
    events_path.mkdir()

    events_kb = KBConfig(
        name="test-events",
        path=events_path,
        kb_type=KBType.EVENTS,
        description="Test events KB",
    )

    # Create sample data
    events_repo = KBRepository(events_kb)
    for i in range(3):
        event = EventEntry.create(
            date=f"2025-01-{10 + i:02d}",
            title=f"Test Event {i}",
            body=f"Body for event {i} about testing.",
            importance=5 + i,
        )
        event.tags = ["test", "backup"]
        events_repo.save(event)

    world = cli_world(kbs=[events_kb])
    world.index()

    return {
        "world": world,
        "config": world.config,
        "tmpdir": tmp_path,
        "db_path": world.config.settings.index_path,
    }


@pytest.mark.cli
class TestDBBackup:
    def test_backup_creates_file(self, db_env):
        """pyrite db backup --output <path> creates a .db file at the specified path."""
        output_path = db_env["tmpdir"] / "my-backup.db"
        result = db_env["world"].cli("db", "backup", "--output", str(output_path))
        assert result.exit_code == 0, result.output
        assert output_path.exists()
        assert output_path.stat().st_size > 0

    def test_backup_default_path(self, db_env):
        """Without --output, creates backup with timestamp in current dir."""
        result = db_env["world"].cli("db", "backup")
        assert result.exit_code == 0, result.output
        assert "pyrite-backup-" in result.output

    def test_backup_file_is_valid_sqlite(self, db_env):
        """Backup file is a valid SQLite database."""
        output_path = db_env["tmpdir"] / "valid-check.db"
        result = db_env["world"].cli("db", "backup", "--output", str(output_path))
        assert result.exit_code == 0, result.output

        # Verify it's a valid SQLite DB by opening and querying
        conn = sqlite3.connect(str(output_path))
        cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [row[0] for row in cursor.fetchall()]
        conn.close()
        assert len(tables) > 0

    def test_backup_includes_all_tables(self, db_env):
        """Backup contains the same tables as the original."""
        output_path = db_env["tmpdir"] / "tables-check.db"
        result = db_env["world"].cli("db", "backup", "--output", str(output_path))
        assert result.exit_code == 0, result.output

        # Get tables from original
        orig_conn = sqlite3.connect(str(db_env["db_path"]))
        orig_tables = {
            row[0]
            for row in orig_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        orig_conn.close()

        # Get tables from backup
        backup_conn = sqlite3.connect(str(output_path))
        backup_tables = {
            row[0]
            for row in backup_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        backup_conn.close()

        assert orig_tables == backup_tables


@pytest.mark.cli
class TestDBRestore:
    def test_restore_from_backup(self, db_env):
        """pyrite db restore <path> --force replaces the current DB."""
        # First create a backup
        backup_path = db_env["tmpdir"] / "restore-test.db"
        result = db_env["world"].cli("db", "backup", "--output", str(backup_path))
        assert result.exit_code == 0, result.output

        # Now restore from it
        result = db_env["world"].cli("db", "restore", str(backup_path), "--force")
        assert result.exit_code == 0, result.output
        assert "Restored" in result.output or "restored" in result.output

        # Verify the DB is valid after restore
        conn = sqlite3.connect(str(db_env["db_path"]))
        cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [row[0] for row in cursor.fetchall()]
        conn.close()
        assert len(tables) > 0

    def test_restore_nonexistent_file(self, db_env):
        """Restore with a bad path gives a clear error and exit 1."""
        result = db_env["world"].cli("db", "restore", "/tmp/nonexistent-backup-xyz.db", "--force")
        assert result.exit_code == 1
        assert "not found" in result.output.lower() or "does not exist" in result.output.lower()

    def test_restore_invalid_file(self, db_env):
        """Restore with a non-SQLite file gives a clear error."""
        bad_file = db_env["tmpdir"] / "not-a-db.txt"
        bad_file.write_text("this is not a sqlite database")
        result = db_env["world"].cli("db", "restore", str(bad_file), "--force")
        assert result.exit_code == 1
        assert "not a valid" in result.output.lower() or "invalid" in result.output.lower()

    def test_restore_without_force(self, db_env):
        """Restore without --force should warn and exit."""
        backup_path = db_env["tmpdir"] / "no-force-test.db"
        db_env["world"].cli("db", "backup", "--output", str(backup_path))
        result = db_env["world"].cli("db", "restore", str(backup_path))
        assert result.exit_code == 1
        assert "force" in result.output.lower()
