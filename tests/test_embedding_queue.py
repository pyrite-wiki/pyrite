"""
Tests for the background embedding pipeline: queue table, worker, status endpoint.

Tests cover:
- embed_queue table creation and operations
- EmbeddingWorker queue processing with retry logic
- _auto_embed is queue-based, always (ADR-0035): a write records the debt and
  returns; it never loads the embedding model. The old "fall back to a
  synchronous embed when no worker is set" branch was #13 -- nothing in
  production ever set the worker, so that fall-back was the only path taken.
- Status endpoint /api/index/embed-status
- CLI `pyrite index embed --status`
"""

import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.storage.database import PyriteDB


@pytest.fixture
def tmp_db():
    """Create a temporary database with entries for testing."""
    with tempfile.TemporaryDirectory() as d:
        db_path = Path(d) / "index.db"
        kb_path = Path(d) / "kb"
        kb_path.mkdir()

        db = PyriteDB(db_path)
        db.register_kb(name="test-kb", kb_type="generic", path=str(kb_path))

        # Insert some test entries directly
        db._raw_conn.execute(
            "INSERT INTO entry (id, kb_name, title, body, entry_type, file_path, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))",
            (
                "entry-1",
                "test-kb",
                "Test Entry 1",
                "Some content here",
                "note",
                str(kb_path / "entry-1.md"),
            ),
        )
        db._raw_conn.execute(
            "INSERT INTO entry (id, kb_name, title, body, entry_type, file_path, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))",
            (
                "entry-2",
                "test-kb",
                "Test Entry 2",
                "More content here",
                "note",
                str(kb_path / "entry-2.md"),
            ),
        )
        db._raw_conn.commit()

        config = PyriteConfig(
            knowledge_bases=[KBConfig(name="test-kb", path=kb_path)],
            settings=Settings(index_path=db_path),
        )
        yield db, config, Path(d)
        db.close()


# =============================================================================
# Queue table tests
# =============================================================================


class TestEmbedQueueTable:
    """Test embed_queue table creation and operations."""

    def test_queue_table_exists(self, tmp_db):
        """embed_queue table should be created when EmbeddingWorker initializes."""
        from pyrite.services.embedding_worker import EmbeddingWorker

        db, config, _ = tmp_db
        worker = EmbeddingWorker(db)
        tables = [
            r[0]
            for r in db._raw_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        ]
        assert "embed_queue" in tables

    def test_enqueue_entry(self, tmp_db):
        """enqueue() should add an entry to the queue."""
        from pyrite.services.embedding_worker import EmbeddingWorker

        db, config, _ = tmp_db
        worker = EmbeddingWorker(db)
        worker.enqueue("entry-1", "test-kb")

        rows = db._raw_conn.execute("SELECT entry_id, kb_name, status FROM embed_queue").fetchall()
        assert len(rows) == 1
        assert rows[0][0] == "entry-1"
        assert rows[0][1] == "test-kb"
        assert rows[0][2] == "pending"

    def test_enqueue_idempotent(self, tmp_db):
        """Enqueueing the same entry twice should not create duplicates."""
        from pyrite.services.embedding_worker import EmbeddingWorker

        db, config, _ = tmp_db
        worker = EmbeddingWorker(db)
        worker.enqueue("entry-1", "test-kb")
        worker.enqueue("entry-1", "test-kb")

        count = db._raw_conn.execute(
            "SELECT COUNT(*) FROM embed_queue WHERE entry_id = 'entry-1'"
        ).fetchone()[0]
        assert count == 1

    def test_queue_status(self, tmp_db):
        """get_status() should return queue depth and counts."""
        from pyrite.services.embedding_worker import EmbeddingWorker

        db, config, _ = tmp_db
        worker = EmbeddingWorker(db)
        worker.enqueue("entry-1", "test-kb")
        worker.enqueue("entry-2", "test-kb")

        status = worker.get_status()
        assert status["pending"] == 2
        assert status["processing"] == 0
        assert status["failed"] == 0


# =============================================================================
# Worker processing tests
# =============================================================================


class TestEmbeddingWorkerProcessing:
    """Test the worker's process_batch method."""

    def test_process_batch_embeds_entries(self, tmp_db):
        """process_batch should mark entries as done on success."""
        from pyrite.services.embedding_worker import EmbeddingWorker

        db, config, _ = tmp_db
        worker = EmbeddingWorker(db)
        worker.enqueue("entry-1", "test-kb")

        # Mock the embedding service
        mock_svc = MagicMock()
        mock_svc.embed_entry.return_value = True
        worker._embedding_svc = mock_svc

        processed = worker.process_batch(batch_size=10)
        assert processed == 1
        mock_svc.embed_entry.assert_called_once_with("entry-1", "test-kb")

        status = worker.get_status()
        assert status["pending"] == 0

    def test_process_batch_handles_failure(self, tmp_db):
        """process_batch should increment attempts on failure, not mark as done."""
        from pyrite.services.embedding_worker import EmbeddingWorker

        db, config, _ = tmp_db
        worker = EmbeddingWorker(db)
        worker.enqueue("entry-1", "test-kb")

        mock_svc = MagicMock()
        mock_svc.embed_entry.side_effect = RuntimeError("Model not loaded")
        worker._embedding_svc = mock_svc

        processed = worker.process_batch(batch_size=10)
        assert processed == 0

        row = db._raw_conn.execute(
            "SELECT attempts, status, error FROM embed_queue WHERE entry_id = 'entry-1'"
        ).fetchone()
        assert row[0] == 1  # attempts incremented
        assert row[1] == "pending"  # still pending, not failed yet
        assert "Model not loaded" in row[2]

    def test_process_batch_marks_failed_after_max_attempts(self, tmp_db):
        """After max attempts, entry should be marked as failed."""
        from pyrite.services.embedding_worker import EmbeddingWorker

        db, config, _ = tmp_db
        worker = EmbeddingWorker(db, max_attempts=3)
        worker.enqueue("entry-1", "test-kb")

        mock_svc = MagicMock()
        mock_svc.embed_entry.side_effect = RuntimeError("fail")
        worker._embedding_svc = mock_svc

        # Process 3 times (max_attempts)
        for _ in range(3):
            worker.process_batch(batch_size=10)

        row = db._raw_conn.execute(
            "SELECT status, attempts FROM embed_queue WHERE entry_id = 'entry-1'"
        ).fetchone()
        assert row[0] == "failed"
        assert row[1] == 3

    def test_process_batch_respects_batch_size(self, tmp_db):
        """process_batch should only process up to batch_size entries."""
        from pyrite.services.embedding_worker import EmbeddingWorker

        db, config, _ = tmp_db
        worker = EmbeddingWorker(db)
        worker.enqueue("entry-1", "test-kb")
        worker.enqueue("entry-2", "test-kb")

        mock_svc = MagicMock()
        mock_svc.embed_entry.return_value = True
        worker._embedding_svc = mock_svc

        processed = worker.process_batch(batch_size=1)
        assert processed == 1
        assert worker.get_status()["pending"] == 1


# =============================================================================
# KBService integration
# =============================================================================


class TestKBServiceQueueIntegration:
    """Test that KBService uses queue when worker is available."""

    def test_auto_embed_uses_queue_when_worker_set(self, tmp_db):
        """When _embedding_worker is set, _auto_embed should enqueue instead of sync embed."""
        from pyrite.services.embedding_worker import EmbeddingWorker
        from pyrite.services.kb_service import KBService

        db, config, _ = tmp_db
        svc = KBService(config, db)

        worker = EmbeddingWorker(db)
        svc._embedding_worker = worker

        # Call _auto_embed
        svc._auto_embed("entry-1", "test-kb")

        # Should be in queue
        count = db._raw_conn.execute(
            "SELECT COUNT(*) FROM embed_queue WHERE entry_id = 'entry-1'"
        ).fetchone()[0]
        assert count == 1

    def test_auto_embed_builds_its_own_worker_when_none_was_injected(self, tmp_db):
        """No worker set is no longer a fall-back to synchronous embedding.

        It used to be, and that was #13: `_embedding_worker` existed but
        nothing in production ever assigned it, so *every* write on *every*
        surface took the synchronous branch and the first write on a fresh
        install spent over a minute downloading a ~90 MB model inside the
        request. ADR-0035 made enqueueing the only behaviour, which means
        KBService has to be able to produce a worker itself rather than
        waiting to be handed one.
        """
        from pyrite.services.kb_service import KBService

        db, config, _ = tmp_db
        svc = KBService(config, db)

        # An embedding service is available and would work -- it still must
        # not be called, because a write does not embed.
        mock_embed_svc = MagicMock()
        svc._embedding_svc = mock_embed_svc
        svc._embedding_checked = True
        assert svc._embedding_worker is None

        svc._auto_embed("entry-1", "test-kb")

        mock_embed_svc.embed_entry.assert_not_called()
        count = db._raw_conn.execute(
            "SELECT COUNT(*) FROM embed_queue WHERE entry_id = 'entry-1' AND status = 'pending'"
        ).fetchone()[0]
        assert count == 1

    def test_auto_embed_does_nothing_at_all_when_the_setting_is_off(self, tmp_db):
        """ADR-0035 §4: `auto_embed: false` keeps its exact present meaning."""
        import dataclasses

        from pyrite.services.kb_service import KBService

        db, config, _ = tmp_db
        config = dataclasses.replace(
            config, settings=dataclasses.replace(config.settings, auto_embed=False)
        )
        svc = KBService(config, db)
        mock_embed_svc = MagicMock()
        svc._embedding_svc = mock_embed_svc
        svc._embedding_checked = True

        svc._auto_embed("entry-1", "test-kb")

        mock_embed_svc.embed_entry.assert_not_called()
        rows = db._raw_conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='embed_queue'"
        ).fetchone()[0]
        if rows:  # the table may exist from another test on this db
            assert db._raw_conn.execute("SELECT COUNT(*) FROM embed_queue").fetchone()[0] == 0

    def test_a_queue_failure_is_logged_and_never_fails_the_write(self, tmp_db, caplog):
        """The entry is on disk and indexed either way; losing the queue row
        costs semantic freshness, not the write. It must still be visible --
        a silent drop is how "why can't semantic search find this" starts."""
        import logging

        from pyrite.services.kb_service import KBService

        db, config, _ = tmp_db
        svc = KBService(config, db)
        svc._embedding_worker = MagicMock(
            **{"enqueue.side_effect": RuntimeError("queue table is read-only")}
        )

        with caplog.at_level(logging.WARNING):
            svc._auto_embed("entry-1", "test-kb")  # must not raise

        assert any(
            record.levelno >= logging.WARNING and "entry-1" in record.message
            for record in caplog.records
        )


# =============================================================================
# REST API status endpoint
# =============================================================================


class TestEmbedStatusEndpoint:
    """Test GET /api/index/embed-status."""

    def test_embed_status_returns_queue_info(self, tmp_db):
        """Endpoint should return queue depth and processing info."""
        fastapi = pytest.importorskip("fastapi")
        from fastapi.testclient import TestClient

        from pyrite.server.api import create_app, get_config, get_db

        db, config, _ = tmp_db
        app = create_app(config=config)
        app.dependency_overrides[get_config] = lambda: config
        app.dependency_overrides[get_db] = lambda: db

        client = TestClient(app)
        resp = client.get("/api/index/embed-status")
        assert resp.status_code == 200
        data = resp.json()
        assert "pending" in data
        assert "failed" in data
        assert "processing" in data


class TestOfflineEmbeddingModel:
    def test_unavailable_model_does_not_consume_entry_attempts(self, tmp_db):
        from pyrite.services.embedding_service import EmbeddingService
        from pyrite.services.embedding_worker import EmbeddingWorker

        db, _, _ = tmp_db
        db.backend.vec_available = True
        worker = EmbeddingWorker(db)
        worker.enqueue("entry-1", "test-kb")
        service = EmbeddingService(db, model_name="offline-test-model")
        worker._embedding_svc = service

        assert db.get_entry("entry-1", "test-kb") is not None

        with (
            patch("pyrite.services.embedding_service.is_available", return_value=True),
            patch(
                "pyrite.services.embedding_service._load_model",
                side_effect=OSError("model unavailable offline"),
            ) as load_model,
        ):
            for _ in range(3):
                worker.drain(batch_size=10)

        row = db._raw_conn.execute(
            "SELECT attempts, status, error FROM embed_queue "
            "WHERE entry_id = 'entry-1' AND kb_name = 'test-kb'"
        ).fetchone()
        assert tuple(row) == (0, "pending", None)
        assert load_model.call_count == 3

    def test_model_unavailable_names_the_workers_configured_model(self, tmp_db):
        from pyrite.services.embedding_worker import EmbeddingWorker

        db, _, _ = tmp_db
        db.backend.vec_available = True
        worker = EmbeddingWorker(db, model_name="configured-offline-model")

        with (
            patch("pyrite.services.embedding_service.is_available", return_value=True),
            patch(
                "pyrite.services.embedding_service._load_model",
                side_effect=OSError("model unavailable offline"),
            ),
        ):
            reason = worker.model_unavailable()

        assert reason is not None
        assert "'configured-offline-model'" in reason

    def test_model_unavailable_is_none_when_the_model_loads(self, tmp_db):
        from pyrite.services.embedding_worker import EmbeddingWorker

        db, _, _ = tmp_db
        db.backend.vec_available = True
        worker = EmbeddingWorker(db, model_name="loadable-model")

        with (
            patch("pyrite.services.embedding_service.is_available", return_value=True),
            patch("pyrite.services.embedding_service._load_model", return_value=MagicMock()),
        ):
            assert worker.model_unavailable() is None


# =============================================================================
# Raw-connection locking & per-row commit semantics (#2144)
# =============================================================================


class TestEmbeddingWorkerRawLock:
    """EmbeddingWorker serializes every raw SQLite call through `_raw_cursor()`
    and commits each row's queue change deliberately after its vector write."""

    @pytest.mark.parametrize(
        "operation",
        ["enqueue", "get_status", "has_pending", "queued_ids", "process_batch"],
    )
    def test_worker_operations_wait_for_raw_lock(self, tmp_db, monkeypatch, operation):
        """Every EmbeddingWorker SQL call must block while another thread holds `_raw_lock`."""
        import threading

        from pyrite.services.embedding_worker import EmbeddingWorker
        from tests.search_verdict_seed import install_fake_model

        install_fake_model(monkeypatch)
        db, _, _ = tmp_db
        worker = EmbeddingWorker(db)
        # Keep the queue empty for process_batch so it hits only its own
        # SELECT on embed_queue without reaching upsert_embedding (which
        # already takes _raw_lock).
        if operation != "process_batch":
            worker.enqueue("entry-1", "test-kb")

        started = threading.Event()
        finished = threading.Event()
        errors: list[BaseException] = []

        def _run():
            started.set()
            try:
                if operation == "enqueue":
                    worker.enqueue("entry-2", "test-kb")
                elif operation == "get_status":
                    worker.get_status()
                elif operation == "has_pending":
                    worker.has_pending()
                elif operation == "queued_ids":
                    worker.queued_ids("test-kb")
                elif operation == "process_batch":
                    worker.process_batch(batch_size=1)
            except BaseException as exc:  # pragma: no cover - surfaced in assertion
                errors.append(exc)
            finally:
                finished.set()

        # Hold `_raw_lock` on this thread via the canonical `_raw_cursor()` path.
        with db._raw_cursor():
            t = threading.Thread(target=_run, daemon=True)
            t.start()
            assert started.wait(timeout=5.0)
            # While `_raw_lock` is held, the worker must NOT execute on `_raw_conn`.
            assert not finished.wait(timeout=0.15), (
                f"EmbeddingWorker.{operation}() completed while another thread held "
                "_raw_lock — it bypassed _raw_cursor()"
            )

        assert finished.wait(timeout=5.0), f"EmbeddingWorker.{operation}() did not finish"
        t.join(timeout=5.0)
        assert not errors, f"Unexpected errors during {operation}: {errors}"

    def test_process_batch_commits_each_row_after_its_vector_write(self, tmp_path, monkeypatch):
        """Each row's queue delete commits immediately after its own vector write,
        never before and never deferred until a later row or end-of-batch."""
        import sqlite3

        from pyrite.services.embedding_worker import EmbeddingWorker
        from tests.search_verdict_seed import FakeModel, add_entry, install_fake_model, make_db

        db = make_db(tmp_path)
        try:
            db.register_kb(name="test-kb", kb_type="generic", path=str(tmp_path / "kb"))
            add_entry(db, "entry-1", kb="test-kb", title="Alpha", body="First body")
            add_entry(db, "entry-2", kb="test-kb", title="Beta", body="Second body")

            worker = EmbeddingWorker(db)
            worker.enqueue("entry-1", "test-kb")
            worker.enqueue("entry-2", "test-kb")

            observations: list[tuple[str, set[str], int]] = []

            class ObservingModel(FakeModel):
                def encode(self, text, **kwargs):
                    if isinstance(text, str):
                        # Separate WAL reader connection sees only *committed* queue rows.
                        reader = sqlite3.connect(str(db.db_path))
                        try:
                            queued = {
                                r[0]
                                for r in reader.execute(
                                    "SELECT entry_id FROM embed_queue WHERE kb_name = 'test-kb'"
                                ).fetchall()
                            }
                        finally:
                            reader.close()
                        vec_count = len(db.backend.get_embedded_rowids())
                        observations.append((text, queued, vec_count))
                    return super().encode(text, **kwargs)

            install_fake_model(monkeypatch, model=ObservingModel())

            processed = worker.process_batch(batch_size=10)
            assert processed == 2
            assert len(observations) == 2

            # While encoding entry-1: neither row has been deleted or embedded yet.
            _, queued_during_1, vecs_during_1 = observations[0]
            assert queued_during_1 == {"entry-1", "entry-2"}
            assert vecs_during_1 == 0

            # By the time entry-2 starts encoding: entry-1's vector write AND its
            # queue deletion must BOTH already be committed (visible to WAL readers).
            _, queued_during_2, vecs_during_2 = observations[1]
            assert vecs_during_2 == 1
            assert queued_during_2 == {"entry-2"}, (
                f"Expected entry-1 to be committed-deleted before entry-2 started, "
                f"but WAL reader still saw {queued_during_2}"
            )
            assert worker.get_status()["total"] == 0
        finally:
            db.close()

    def test_concurrent_process_batch_enqueue_and_get_status(self, tmp_path, monkeypatch):
        """Running process_batch in one thread while another enqueues and polls
        get_status in a loop produces no sqlite3 errors and no lost or duplicate rows."""
        import threading

        from pyrite.services.embedding_worker import EmbeddingWorker
        from tests.search_verdict_seed import FakeModel, add_entry, install_fake_model, make_db

        db = make_db(tmp_path)
        try:
            db.register_kb(name="test-kb", kb_type="generic", path=str(tmp_path / "kb"))
            total_entries = 120
            initial_queued = 60
            for i in range(total_entries):
                add_entry(
                    db,
                    f"entry-{i:03d}",
                    kb="test-kb",
                    title=f"Entry {i:03d}",
                    body=f"Unique content {i:03d}",
                )

            worker = EmbeddingWorker(db)
            for i in range(initial_queued):
                worker.enqueue(f"entry-{i:03d}", "test-kb")

            encoded_lock = threading.Lock()
            encoded_texts: list[str] = []

            class CountingModel(FakeModel):
                def encode(self, text, **kwargs):
                    if isinstance(text, str):
                        with encoded_lock:
                            encoded_texts.append(text)
                    return super().encode(text, **kwargs)

            install_fake_model(monkeypatch, model=CountingModel())
            assert worker.model_unavailable() is None

            start_gate = threading.Barrier(2, timeout=5.0)
            errors: list[tuple[str, BaseException]] = []
            writer_done = threading.Event()
            statuses_seen: list[dict] = []

            def writer():
                try:
                    start_gate.wait()
                    for i in range(initial_queued, total_entries):
                        worker.enqueue(f"entry-{i:03d}", "test-kb")
                        statuses_seen.append(worker.get_status())
                    for _ in range(40):
                        statuses_seen.append(worker.get_status())
                except BaseException as exc:
                    errors.append(("writer", exc))
                finally:
                    writer_done.set()

            def processor():
                try:
                    start_gate.wait()
                    while not writer_done.is_set() or worker.has_pending():
                        worker.process_batch(batch_size=5)
                except BaseException as exc:
                    errors.append(("processor", exc))

            t_proc = threading.Thread(target=processor, daemon=True)
            t_write = threading.Thread(target=writer, daemon=True)
            t_proc.start()
            t_write.start()
            t_write.join(timeout=15.0)
            t_proc.join(timeout=15.0)

            assert not t_write.is_alive(), "writer thread timed out"
            assert not t_proc.is_alive(), "processor thread timed out"
            assert not errors, f"Concurrent sqlite3/worker errors: {errors}"

            # Every enqueued entry was embedded once and removed from the queue.
            assert worker.get_status() == {
                "pending": 0,
                "processing": 0,
                "failed": 0,
                "total": 0,
            }
            assert len(db.backend.get_embedded_rowids()) == total_entries
            assert len(encoded_texts) == total_entries
            assert len(set(encoded_texts)) == total_entries
            assert all(
                s["total"] == s["pending"] + s["processing"] + s["failed"] for s in statuses_seen
            )
        finally:
            db.close()
