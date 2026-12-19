"""
Embedding queue — a SQLite table, not a background thread.

Decouples write latency from embedding computation (ADR-0035): a write with
``auto_embed: true`` records one ``pending`` row here and returns, instead of
loading a ~90 MB model inside the request (#13). Nothing in this module starts
a thread; ``process_batch``/``drain`` are synchronous methods somebody with
time to spare must call.

``sync_and_settle`` runs the foreground CLI, MCP and REST syncs. They share
the queue drain with server startup, ``pyrite index embed`` and ``index build``.

The embed_queue table is app-state (not in SearchBackend) — it manages
internal processing state, not knowledge-index data.

Usage:
    settle_embed_queue(db)              # the normal way to pay the debt

    worker = EmbeddingWorker(db)        # the pieces, for finer control
    worker.enqueue("entry-id", "kb-name")
    processed = worker.process_batch(batch_size=10)
    status = worker.get_status()
"""

import logging
import sqlite3
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy.exc import SQLAlchemyError

if TYPE_CHECKING:
    from ..storage.index import IndexManager

from ..storage.database import PyriteDB

logger = logging.getLogger(__name__)


class EmbedRefusedError(Exception):
    """`embed_entry` declined an entry without raising, and it may yet succeed.

    Its ``False`` return covers several conditions -- an empty body,
    sqlite-vec not loaded, the model unreachable. Raising turns that into the
    same retry-and-record path as any other failure, so the row stays queued
    and `embed-status` keeps reporting it instead of the queue quietly
    deleting work it never did.

    **Not** raised when the entry no longer exists: see `_entry_is_gone`. A
    row whose entry has been deleted or renamed can never succeed, and
    keeping it would block the queue head forever (rows are drained
    ``ORDER BY queued_at ASC``, and `drain` stops on the first batch that
    embeds nothing). That debt is void, not owed.
    """


def settle_embed_queue(db: PyriteDB, *, label: str = "", model_name: str | None = None) -> int:
    """Pay off whatever ADR-0035 writes left in `embed_queue`. Never raises.

    **The one drain implementation.** The server (startup, `POST
    /api/index/sync`) and the CLI (`pyrite index embed`/`sync`/`build`) both
    call this, because two drain paths that differ in correctness is how a KB
    comes to mean different things depending on which command touched it last
    -- which is exactly what the cold read found: the server drained correctly
    while the CLI retired rows against stale vectors.

    Cheap when there is nothing owed: ``has_pending`` is one indexed COUNT, so
    the common case never constructs an ``EmbeddingService`` and never imports
    torch. That is what makes draining on *every* server startup affordable
    rather than only when ``prewarm_embeddings`` happens to be on -- it
    defaults to False, so gating on it meant a stock install never embedded
    anything at all.

    Returns the number of entries embedded.
    """
    return sum(settle_embed_queue_by_kb(db, label=label, model_name=model_name).values())


def settle_embed_queue_by_kb(
    db: PyriteDB, *, label: str = "", model_name: str | None = None, report: dict | None = None
) -> dict[str, int]:
    """`settle_embed_queue`, returning the entries embedded per KB (``{kb: n}``).

    ``model_name`` is the configured embedding model
    (``config.settings.embedding_model``). Every caller in Pyrite passes it:
    the queue has only a database, and without the name it embeds with the
    default model whatever the config says, while `pyrite index embed` and
    search use the configured one (#668).

    The count is what the worker reports it wrote, not an inference from the
    vector table: `upsert_embedding` reuses an entry's rowid, so a re-embedded
    edit is invisible to a before/after diff, and backends do not share a rowid
    space. `pyrite index embed` needs the per-KB split to credit the drain to
    the KB in scope (#584). Never raises.

    When requested, report pending debt and the reason for a skipped drain.
    """
    try:
        worker = EmbeddingWorker(db, model_name=model_name)
        if report is None and not worker.has_pending():
            return {}
        embedded = worker.drain()
        by_kb = dict(worker.embedded_by_kb)
        if embedded:
            logger.info(
                "Embedded %d queued entr%s%s",
                embedded,
                "y" if embedded == 1 else "ies",
                f" ({label})" if label else "",
            )
        remaining = worker.get_status()
        if remaining["pending"] or remaining["failed"]:
            logger.warning(
                "Embed queue still owes %d pending / %d failed entries; "
                "run `pyrite index embed` once the model is reachable",
                remaining["pending"],
                remaining["failed"],
            )
        if report is not None:
            report["pending"] = remaining["pending"]
            if worker.embedding_skipped:
                report["embedding_skipped"] = worker.embedding_skipped
        return by_kb
    except Exception:
        logger.warning("Embed queue drain failed; entries stay queued", exc_info=True)
        return {}


def sync_and_settle(
    index_mgr: "IndexManager",
    kb_name: str | None,
    *,
    verify: bool = False,
    settle: bool = True,
    embed_changed: bool = True,
    embedding_report: dict | None = None,
) -> dict:
    """Keep CLI file counts separate from the optional MCP embedding totals."""
    results = index_mgr.sync_incremental(kb_name, verify=verify)
    if not settle and embedding_report is None:
        return results

    db = index_mgr.db
    model_name = index_mgr.config.settings.embedding_model
    report = embedding_report if embedding_report is not None else {}
    report.update(embedded=0, pending=None)
    try:
        if not settle:
            report["embedding_skipped"] = "disabled"
            report["pending"] = EmbeddingWorker(db, model_name=model_name).get_status()["pending"]
            return results

        # A write is already indexed. Even a no-change sync can owe vectors,
        # and only the drain replaces stale vectors before embed_all skips them.
        counts = settle_embed_queue_by_kb(db, model_name=model_name, report=embedding_report)
        report["embedded"] = counts.get(kb_name, 0) if kb_name else sum(counts.values())
        if not embed_changed or not (results["added"] or results["updated"]):
            return results

        from .embedding_service import (
            EmbeddingModelUnavailableError,
            EmbeddingService,
            is_available,
        )

        if not is_available() or not db.vec_available:
            report["embedding_skipped"] = "dependency_missing"
        elif "embedding_skipped" not in report:
            service = EmbeddingService(db, model_name=model_name)
            try:
                stats = service.embed_all(kb_name=kb_name)
            except EmbeddingModelUnavailableError:
                report["embedding_skipped"] = "dependency_missing"
                return results
            if stats["embedded"]:
                results["embedded"] = stats["embedded"]
                report["embedded"] += stats["embedded"]
            if (
                embedding_report is not None
                and stats["errors"]
                and not service.prewarm(log_failure=False)
            ):
                report["embedding_skipped"] = "model_unreachable"
    except (sqlite3.Error, SQLAlchemyError):
        logger.warning("Embedding storage unavailable after sync", exc_info=True)
    return results


class EmbeddingWorker:
    """SQLite-backed embedding queue. Despite the name, not a thread.

    Constructing one is a ``CREATE TABLE IF NOT EXISTS`` -- no thread is
    spawned and no torch is imported. ``process_batch``/``drain`` are plain
    synchronous methods somebody else must call; see `settle_embed_queue`
    above for the single entry point every surface uses.
    """

    def __init__(self, db: PyriteDB, max_attempts: int = 3, model_name: str | None = None):
        self.db = db
        self.max_attempts = max_attempts
        #: The model queued entries are embedded with; None is the default.
        self.model_name = model_name
        self._embedding_svc = None
        #: Entries embedded by the last `drain`, per KB (see `settle_embed_queue_by_kb`).
        self.embedded_by_kb: dict[str, int] = {}
        self.embedding_skipped: str | None = None
        self._ensure_table()

    def _ensure_table(self):
        """Create the embed_queue table if it doesn't exist."""
        with self.db._raw_cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS embed_queue (
                    entry_id TEXT NOT NULL,
                    kb_name TEXT NOT NULL,
                    queued_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    error TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (entry_id, kb_name)
                )
            """)
            cur.connection.commit()

    def enqueue(self, entry_id: str, kb_name: str) -> None:
        """Add an entry to the embedding queue. Idempotent — skips if already queued."""
        now = datetime.now(UTC).isoformat()
        with self.db._raw_cursor() as cur:
            cur.execute(
                """
                INSERT OR IGNORE INTO embed_queue (entry_id, kb_name, queued_at, status, attempts)
                VALUES (?, ?, ?, 'pending', 0)
                """,
                (entry_id, kb_name, now),
            )
            cur.connection.commit()

    def process_batch(self, batch_size: int = 10) -> int:
        """Process up to batch_size pending entries. Returns count of successfully embedded.

        A row is deleted only when ``embed_entry`` returns **truthy**. It
        returns ``False`` without raising for several ordinary reasons -- the
        entry is not in this database, the body is empty, sqlite-vec is not
        loaded -- and treating "did not raise" as success deleted the row and
        counted an embedding that never happened. Under ADR-0035 the queue is
        the only record that the work is owed, so a false success is a silent
        data loss rather than a cosmetic miscount.

        Each row's queue change is committed **deliberately after**
        ``embed_entry`` returns, in its own ``_raw_cursor()`` critical section:
        ``SQLiteBackend.upsert_embedding`` already commits the vector write
        under ``_raw_lock``, so committing the queue delete immediately after
        preserves at-least-once semantics (a crash in between only re-embeds
        idempotently), avoids holding ``_raw_lock`` across model inference, and
        prevents uncommitted queue DML from colliding with later rows or
        concurrent ``enqueue()`` calls (#2144).
        """
        with self.db._raw_cursor() as cur:
            rows = cur.execute(
                """
                SELECT entry_id, kb_name, attempts FROM embed_queue
                WHERE status = 'pending' AND attempts < ?
                ORDER BY queued_at ASC
                LIMIT ?
                """,
                (self.max_attempts, batch_size),
            ).fetchall()

        if not rows:
            return 0

        if unavailable := self.model_unavailable():
            logger.warning("%s Leaving %d queued entries pending.", unavailable, len(rows))
            return 0
        svc = self._get_embedding_svc()  # cached by model_unavailable()

        success_count = 0
        retired_count = 0
        for row in rows:
            entry_id, kb_name, attempts = row[0], row[1], row[2]
            try:
                embedded = svc.embed_entry(entry_id, kb_name)
                if not embedded and self._entry_is_gone(entry_id, kb_name):
                    # The debt is void, not owed: nothing will ever embed an
                    # entry that no longer exists. Retire the row rather than
                    # retrying it forever at the head of the queue.
                    logger.debug(
                        "Retiring embed_queue row for %s/%s: the entry no longer exists",
                        kb_name,
                        entry_id,
                    )
                    with self.db._raw_cursor() as cur:
                        cur.execute(
                            "DELETE FROM embed_queue WHERE entry_id = ? AND kb_name = ?",
                            (entry_id, kb_name),
                        )
                        cur.connection.commit()
                    retired_count += 1
                    continue
                if not embedded:
                    raise EmbedRefusedError(
                        f"embed_entry returned {embedded!r} for {kb_name}/{entry_id} "
                        "(empty body, or sqlite-vec unavailable)"
                    )
                # Mark as done — delete from queue and commit immediately after
                # the row's vector write committed in embed_entry().
                with self.db._raw_cursor() as cur:
                    cur.execute(
                        "DELETE FROM embed_queue WHERE entry_id = ? AND kb_name = ?",
                        (entry_id, kb_name),
                    )
                    cur.connection.commit()
                success_count += 1
                self.embedded_by_kb[kb_name] = self.embedded_by_kb.get(kb_name, 0) + 1
            except Exception as e:
                new_attempts = attempts + 1
                new_status = "failed" if new_attempts >= self.max_attempts else "pending"
                with self.db._raw_cursor() as cur:
                    cur.execute(
                        """
                        UPDATE embed_queue
                        SET attempts = ?, status = ?, error = ?
                        WHERE entry_id = ? AND kb_name = ?
                        """,
                        (new_attempts, new_status, str(e), entry_id, kb_name),
                    )
                    cur.connection.commit()
                logger.warning(
                    "Embed failed for %s (attempt %d/%d): %s",
                    entry_id,
                    new_attempts,
                    self.max_attempts,
                    e,
                )

        # Retiring a void row IS progress, even though nothing was embedded:
        # `drain` stops on a batch that returns 0, so a batch of nothing but
        # deleted entries must not read as "no progress" or every live row
        # behind them starves (rows come out ORDER BY queued_at ASC).
        return success_count + retired_count

    def drain(self, batch_size: int = 10, max_batches: int = 1000) -> int:
        """Process pending rows until the queue stops making progress.

        Under ADR-0035 a write only *enqueues*; draining is what turns that
        debt back into embeddings, and it happens on paths that already have a
        caller willing to wait -- server startup prewarm, ``POST
        /api/index/sync``, ``pyrite index embed``/``sync``/``build``. No thread
        is started here, on purpose: #102's unjoined daemon thread holding its
        own index.db connection is the hazard this design exists not to copy.

        Terminates on the first batch that embeds nothing, so the offline case
        (no model, every row failing) costs one batch rather than spinning --
        ``process_batch`` has already recorded the attempt and, at
        ``max_attempts``, flipped the row to ``failed``. ``max_batches`` is a
        belt-and-braces stop for a queue that somehow grows as fast as it
        drains.

        Returns the number of entries successfully embedded.
        """
        total = 0
        self.embedded_by_kb = {}
        for _ in range(max_batches):
            processed = self.process_batch(batch_size=batch_size)
            if processed == 0:
                break
            total += processed
        return total

    def _entry_is_gone(self, entry_id: str, kb_name: str) -> bool:
        """Is this row's entry absent from the index the queue reads?

        Distinguishes a **void** debt from an unpaid one. `embed_entry`
        returns ``False`` for several unrelated reasons, and only this one is
        permanent: an entry that has been deleted or renamed can never be
        embedded, so retrying it forever blocks every newer row behind it.

        `delete_entry` and `rename_entry` do not clean up `embed_queue`, so
        these rows are produced by the most ordinary operations there are --
        deleting a draft, renaming a note. Checking here rather than adding
        dequeue calls to both keeps the queue's invariant in the queue: a row
        leaves when the work is done *or* when the work becomes void.

        Fails **closed** (returns False, so the row is retried and recorded)
        if the lookup itself errors -- a locked or unreadable database must
        not be mistaken for a deleted entry.
        """
        try:
            return self.db.get_entry(entry_id, kb_name) is None
        except Exception:
            logger.debug(
                "Could not confirm whether %s/%s still exists; treating the debt as owed",
                kb_name,
                entry_id,
                exc_info=True,
            )
            return False

    def model_unavailable(self) -> str | None:
        """Why queued entries cannot be embedded right now, or None if they can.

        **The one "can the model load" rule.** `process_batch` and `pyrite
        index embed` both ask this and print what it returns, so the two cannot
        disagree. An unavailable model is not the entry's fault: the caller
        must leave the rows pending without spending an attempt, or three
        offline runs would mark every queued entry failed (#594). The message
        names the model this worker embeds with (the configured one).
        """
        self.embedding_skipped = None
        svc = self._get_embedding_svc()
        if svc is None:
            self.embedding_skipped = "dependency_missing"
            return (
                "The embedding service is unavailable. Check the semantic dependencies "
                "and vector backend; queued entries remain pending without spending attempts."
            )
        if not svc.prewarm(log_failure=False):
            self.embedding_skipped = "model_unreachable"
            return (
                f"Could not load the embedding model {svc.model_name!r}. "
                "Check the configured model and Hugging Face cache/network access. "
                "Queued entries remain pending and no attempts were spent; rerun "
                "pyrite index embed after restoring access."
            )
        return None

    def has_pending(self) -> bool:
        """Is there any debt at all? One indexed COUNT, no embedding stack.

        Lets a caller skip the drain -- and so avoid constructing an
        ``EmbeddingService``, which imports torch -- when there is nothing to
        do. That is what makes it affordable to drain on *every* server
        startup rather than only when ``prewarm_embeddings`` is on.
        """
        try:
            with self.db._raw_cursor() as cur:
                row = cur.execute(
                    "SELECT 1 FROM embed_queue WHERE status = 'pending' LIMIT 1"
                ).fetchone()
            return row is not None
        except Exception:
            logger.debug("embed_queue unreadable", exc_info=True)
            return False

    def queued_ids(self, kb_name: str) -> set[str]:
        """The ids of ``kb_name`` with a queue row, whatever its status: each
        is owed an embedding of its current text (``index sync --confirm``
        reports it as ``queued``, #1691)."""
        with self.db._raw_cursor() as cur:
            rows = cur.execute(
                "SELECT entry_id FROM embed_queue WHERE kb_name = ?", (kb_name,)
            ).fetchall()
        return {r[0] for r in rows}

    def get_status(self, *, kb_names: set[str] | frozenset[str] | None = None) -> dict:
        """Get queue status: counts by status, optionally scoped to ``kb_names``."""
        if kb_names is not None and not kb_names:
            return {"pending": 0, "processing": 0, "failed": 0, "total": 0}
        with self.db._raw_cursor() as cur:
            if kb_names is None:
                rows = cur.execute(
                    "SELECT status, COUNT(*) FROM embed_queue GROUP BY status"
                ).fetchall()
            else:
                ordered = tuple(sorted(kb_names))
                placeholders = ",".join("?" for _ in ordered)
                rows = cur.execute(
                    f"SELECT status, COUNT(*) FROM embed_queue "
                    f"WHERE kb_name IN ({placeholders}) GROUP BY status",
                    ordered,
                ).fetchall()
        counts = {r[0]: r[1] for r in rows}
        return {
            "pending": counts.get("pending", 0),
            "processing": counts.get("processing", 0),
            "failed": counts.get("failed", 0),
            "total": sum(counts.values()),
        }

    def _get_embedding_svc(self):
        """Get or lazy-load embedding service."""
        if self._embedding_svc is not None:
            return self._embedding_svc
        try:
            from .embedding_service import (
                DEFAULT_EMBEDDING_MODEL,
                EmbeddingService,
                is_available,
            )

            if is_available() and self.db.vec_available:
                self._embedding_svc = EmbeddingService(
                    self.db, model_name=self.model_name or DEFAULT_EMBEDDING_MODEL
                )
                return self._embedding_svc
        except Exception:
            logger.warning("Embedding service initialization failed in worker", exc_info=True)
        return None
