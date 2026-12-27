"""Task service — operative task operations wrapping KBService."""

from __future__ import annotations

import datetime as _dt
import logging
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ..config import PyriteConfig
from ..exceptions import (
    AmbiguousEntryError,
    EntryNotFoundError,
    EntryUnreadableError,
    KBNotFoundError,
    PyriteError,
    ValidationError,
    public_text,
)
from ..models.task import TASK_RESOLVED_STATUSES, coerce_task_priority
from ..models.task_completion import derive_completion, no_derived
from ..models.task_queue import (
    PARK_KINDS,
    classify_tasks,
    count_reasons,
    dependency_ids,
    dependency_resolved,
    dependency_target,
    due_rechecks,
    is_parked,
    park_fields,
    park_reason,
    parked_state,
    retest_date,
)
from ..storage.backends.base_backend import kb_names_clause
from ..storage.database import PyriteDB
from ..utils.metadata import parse_metadata
from .access_policy import UNSCOPED, named_kb
from .read_shaping import project_fields
from .task_holder_rule import holder_rule as _holder_rule  # its old import path (REST finish)

if TYPE_CHECKING:
    from ..models import Entry
    from .hook_runner import HookRunner

logger = logging.getLogger(__name__)

#: The three keys of a park (#1688), in the order `task unpark` reports them.
PARK_FIELDS: tuple[str, ...] = ("parked_awaiting", "park_kind", "retest_after")


def _today() -> _dt.date:
    """Today's date: the one clock read behind every park view (#1688).

    ``parked_state`` takes today as an argument and never reads the clock;
    the listing asks here once per call. Tests replace this function to put
    every surface on the same day."""
    return _dt.date.today()


def _park_extra(source: dict[str, Any]) -> dict[str, str]:
    """``park_kind`` and ``retest_after`` as a listing row carries them, from
    one source (an index row's metadata, or an entry read from its file):
    text, ``""`` when absent."""
    kind = source.get("park_kind")
    return {
        "park_kind": "" if kind is None else str(kind),
        "retest_after": _retest_text(source.get("retest_after")),
    }


def _retest_text(value: Any) -> str:
    """A ``retest_after`` value as a listing returns it: a date as
    ``YYYY-MM-DD``, a datetime in ISO form, anything else as text, and
    ``""`` when absent."""
    if value is None:
        return ""
    if isinstance(value, _dt.date):
        return value.isoformat()
    return str(value)


class TaskService:
    """Service for task-specific operations.

    Wraps KBService for standard CRUD and adds task-specific
    atomic operations: claim, decompose, checkpoint. A parent's completion
    is derived from its children (``derived_completion``), never written.
    """

    def __init__(self, config: PyriteConfig, db: PyriteDB, kb_svc=None):
        self.config = config
        self.db = db
        self._kb_svc = kb_svc

    @property
    def kb_svc(self):
        if self._kb_svc is None:
            from .kb_service import KBService

            self._kb_svc = KBService(self.config, self.db)
        return self._kb_svc

    def _query(self, sql: str, params: dict | None = None) -> list[dict]:
        """Execute SQL through session connection for consistency with ORM writes."""
        return self.db.execute_sql(sql, params)

    def create_task(
        self,
        kb_name: str,
        title: str,
        body: str = "",
        parent: str = "",
        priority: int = 5,
        assignee: str = "",
        dependencies: list[str] | None = None,
        tags: list[str] | None = None,
        fields: dict[str, Any] | None = None,
        due_date: str = "",
        links: list[Any] | None = None,
        *,
        # Legacy alias
        parent_task: str = "",
    ) -> dict[str, Any]:
        """Create a new task entry.

        ``fields`` carries any additional key a KB's schema requires or
        allows for ``task`` beyond the parameters above (#397) -- e.g. the
        desk schema's ``project``/``kind``, without which a KB requiring
        them refuses every task this command tries to create. The CLI and
        MCP refuse a key that already has its own parameter. A field the
        task manages (`TaskEntry.managed_fields`: the audit trail) or Pyrite
        manages is refused here too, at every spelling, by `KBService.create`
        (#1010); a caller cannot set it through `fields`.

        Returns:
            Dict with created=True and entry details.
        """
        from ..schema import generate_entry_id

        # Support legacy parent_task parameter
        parent = parent or parent_task

        if due_date is not None and due_date != "":
            from ..schema.validators import validate_date

            if not isinstance(due_date, str) or not validate_date(due_date):
                message = f"Invalid due_date '{due_date}': must be YYYY-MM-DD"
                raise ValidationError(
                    message,
                    errors=[
                        {
                            "field": "due_date",
                            "rule": "format",
                            "expected": "YYYY-MM-DD",
                            "got": due_date,
                        }
                    ],
                )

        parsed_links = []
        if links is not None:
            if not isinstance(links, list):
                raise ValidationError(
                    "links must be a list of {target, relation} objects",
                    errors=[{"field": "links", "rule": "type", "expected": "list"}],
                )
            from .kb_service import check_link_spec

            allowed_keys = {"target", "relation"}
            for idx, link_item in enumerate(links):
                if not isinstance(link_item, dict):
                    raise ValidationError(
                        f"links[{idx}] must be a dictionary, got {type(link_item).__name__}",
                        errors=[{"field": f"links[{idx}]", "rule": "type", "expected": "dict"}],
                    )
                extra = set(link_item.keys()) - allowed_keys
                if extra:
                    invalid_key = sorted(extra)[0]
                    raise ValidationError(
                        f"links[{idx}] has undeclared key '{invalid_key}': only 'target' and 'relation' are accepted",
                        errors=[
                            {
                                "field": f"links[{idx}].{invalid_key}",
                                "rule": "undeclared",
                                "message": f"undeclared key '{invalid_key}'",
                            }
                        ],
                    )
                t = link_item.get("target")
                rel = link_item.get("relation")
                target, relation, _ = check_link_spec(t, rel)
                parsed_links.append({"target": target, "relation": relation})

        entry_id = generate_entry_id(title)
        kwargs: dict[str, Any] = {"status": "open", "priority": priority}
        if parent:
            kwargs["parent"] = parent
        if assignee:
            kwargs["assignee"] = assignee
        if dependencies:
            kwargs["dependencies"] = dependencies
        if tags:
            kwargs["tags"] = tags
        if due_date:
            kwargs["due_date"] = due_date
        if fields:
            kwargs.update(fields)

        # `create`, not `create_entry`: the write's schema warnings (an
        # off-list value in a KB with `enforce_enums: false`, #555) are part
        # of the answer, not dropped.
        written = self.kb_svc.create(
            kb_name,
            {**kwargs, "id": entry_id, "title": title, "entry_type": "task", "body": body},
        )
        entry = written.entry

        linked: list[dict[str, Any]] = []
        failed_links: list[dict[str, Any]] = []
        link_warnings: list[dict[str, Any]] = []
        for l in parsed_links:
            target = l["target"]
            relation = l["relation"]
            try:
                link_result = self.kb_svc.add_link(
                    entry.id,
                    kb_name,
                    target,
                    relation=relation,
                )
                # A relation nobody declared is reported, not refused (#1274):
                # it joins the write's own warnings below.
                link_warnings.extend(link_result.get("warnings", []))
                linked.append({"target": target, "relation": relation})
            except (PyriteError, ValueError) as e:
                failed_links.append(
                    {
                        "target": target,
                        "relation": relation,
                        "error": public_text(e),
                        # #2286: a caller tells failures apart by code, not by English.
                        "error_code": getattr(e, "error_code", None) or "VALIDATION_FAILED",
                    }
                )

        result: dict[str, Any] = {
            "created": True,
            "entry_id": entry.id,
            "title": entry.title,
            "status": getattr(entry, "status", "open"),
            "priority": getattr(entry, "priority", 5),
            "parent": getattr(entry, "parent", ""),
            "assignee": getattr(entry, "assignee", ""),
            "kb_name": kb_name,
        }
        if getattr(entry, "due_date", ""):
            result["due_date"] = entry.due_date
        if links is not None:
            result["linked"] = linked
            result["failed_links"] = failed_links
        if written.warnings or link_warnings:
            result["warnings"] = list(written.warnings) + link_warnings
        return result

    def update_task(
        self, task_id: str, kb_name: str, *, acting: str | None = None, **updates
    ) -> dict[str, Any]:
        """Update task fields.

        The holder rule (``task_holder_rule``) is judged by the write
        (``KBService._update``) on every surface: a held task's completion,
        park keys and assignee change only through its holder or the
        operator. ``acting`` is accepted for the MCP dispatcher's keyword and
        not consulted: the write reads the caller from ``acting()``.

        A ``comment`` (and optional ``by``) records *why* a status transition
        happened: when this update changes ``status`` and a comment is supplied,
        a structured entry is appended to the task's ``status_change_log``
        (audit trail lives with the task, not only in git history). A comment on
        a non-status update is ignored — no phantom transition is logged.

        Returns:
            Dict with updated=True and entry details.
        """
        comment = updates.pop("comment", "") or ""
        by = updates.pop("by", "") or ""

        # Capture the prior status so we can record the transition.
        old_status = ""
        audit: dict[str, Any] | None = None
        if comment and "status" in updates:
            from ..storage.repository import KBRepository

            kb_config = self.config.get_kb(kb_name)
            if kb_config:
                existing = KBRepository(kb_config).load(task_id)
                old_status = getattr(existing, "status", "") if existing else ""
                new_status = updates["status"]
                if old_status != new_status:
                    audit = {
                        "date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "from": old_status,
                        "to": new_status,
                        "by": by or "operator",
                        "comment": comment,
                    }

        if audit is not None:
            # The audit entry is appended as one item; the earlier entries and
            # every other key keep their bytes (ADR-0042 decision 1; #955 P3b).
            from ..storage.file_operations import Append, ReplaceBody, Set

            ops: list[Any] = [Set(k, v) for k, v in updates.items() if k != "body"]
            if "body" in updates:
                ops.append(ReplaceBody(updates["body"]))
            ops.append(Append("status_change_log", audit))
            entry = self.kb_svc.apply_operations(task_id, kb_name, ops).entry
        else:
            entry = self.kb_svc.update_entry(task_id, kb_name, **updates)
        return {
            "updated": True,
            "task_id": entry.id,
            "title": entry.title,
            "status": getattr(entry, "status", "open"),
            "priority": getattr(entry, "priority", 5),
            "assignee": getattr(entry, "assignee", ""),
            "updates": updates,
        }

    def migrate_relaxed_mode(self, kb_name: str, dry_run: bool = False) -> dict[str, Any]:
        """Backfill status_reason='pre-relaxed-mode' for tasks of types
        that have opted into relaxed mode.

        Walks every task in ``kb_name``, resolves each one's workflow
        via the KB schema, and stamps ``status_reason='pre-relaxed-mode'``
        on any task whose type declares
        ``require_reason_on_transition=true`` AND that lacks a
        ``status_reason``.

        Idempotent: a task with an existing reason is skipped.

        Tier A r1175 — provides a migration path so existing tasks
        don't fail validation the next time their status changes.

        Args:
            kb_name: KB to migrate.
            dry_run: When True, return the plan without writing.

        Returns:
            ``{"kb_name", "scanned", "migrated", "skipped", "dry_run"}``.
        """
        from ..models.task import resolve_workflow_for_type

        kb_config = self.config.require_kb(kb_name, db=self.db)

        kb_schema = getattr(kb_config, "kb_schema", None)

        # Pull every task in this KB. The migration is per-KB so we
        # don't have to worry about cross-KB schema resolution.
        rows = self._query(
            "SELECT id, entry_type FROM entry WHERE kb_name = :kb AND entry_type = 'task'",
            {"kb": kb_name},
        )

        scanned = len(rows)
        migrated = 0
        skipped = 0
        migrated_ids: list[str] = []

        for row in rows:
            entry_type = row.get("entry_type") or "task"
            workflow = resolve_workflow_for_type(entry_type, kb_schema)
            if not workflow.get("require_reason_on_transition", False):
                # Type isn't in relaxed-reason mode — nothing to do.
                skipped += 1
                continue

            # Load the entry to check the reason field.
            entry = self.kb_svc.get_entry(row["id"], kb_name, readable_kbs=UNSCOPED)
            if entry is None:
                skipped += 1
                continue
            existing = (entry.get("status_reason") or "").strip()
            if existing:
                # Already has a reason — idempotency.
                skipped += 1
                continue

            migrated += 1
            migrated_ids.append(row["id"])
            if not dry_run:
                self.kb_svc.update_entry(row["id"], kb_name, status_reason="pre-relaxed-mode")

        return {
            "kb_name": kb_name,
            "scanned": scanned,
            "migrated": migrated,
            "skipped": skipped,
            "migrated_ids": migrated_ids,
            "dry_run": dry_run,
        }

    def get_task(
        self, task_id: str, kb_name: str | None = None, *, readable_kbs: set[str] | None
    ) -> dict[str, Any] | None:
        """Get task details from the index.

        Reads via the SAME fresh SQL path as :meth:`list_tasks` rather than
        the ORM ``session.get`` used by ``KBService.get_entry``. Task claims
        mutate the row through a raw SQL UPDATE; routing the single-item read
        through identity-mapped ``session.get`` risked returning stale/empty
        data that diverged from the list view (the read-after-write window
        documented in the task-status read-inconsistency bug). Using one SQL
        read path for both makes that divergence structurally impossible.

        ``readable_kbs`` (required; ``UNSCOPED`` for none) bounds the lookup:
        without ``kb_name`` (or with a blank one) it reads the readable KBs
        only, so a task in a KB the caller cannot read neither answers nor
        hides a readable task with the same id (P-R5). A task id held by more
        than one readable KB is refused with ``AmbiguousEntryError`` (#528),
        never answered by whichever row SQLite returns first; the candidates
        are listed in config order, readable KBs only.

        The row returned is shaped by :meth:`task_view` (#1759).
        """
        sql = (
            "SELECT id, title, kb_name, status, assignee, priority, due_date, metadata "
            "FROM entry WHERE entry_type = 'task' AND id = :id"
        )
        params: dict[str, Any] = {"id": task_id}
        kb_name = named_kb(kb_name)
        if kb_name:
            sql += " AND kb_name = :kb_name"
            params["kb_name"] = kb_name
        scope = kb_names_clause("kb_name", readable_kbs, params)
        if scope:
            sql += f" AND {scope}"

        rows = self._query(sql, params)
        if not rows:
            return None
        if len(rows) > 1:
            held = {row["kb_name"] for row in rows}
            order = [kb.name for kb in self.config.all_kbs()]
            candidates = [n for n in order if n in held] + sorted(held - set(order))
            raise AmbiguousEntryError(task_id, candidates)
        return self.task_view(rows[0])

    def get_task_detail(
        self,
        task_id: str,
        kb_name: str | None = None,
        *,
        readable_kbs: set[str] | None,
    ) -> dict[str, Any] | None:
        """Get full task details including body, children and derived completion.

        The single builder for CLI `task get` and MCP `task_status` (#1681).
        Reads fields from the fresh index row and body from the file on disk.
        If either the index row or the underlying file is missing, returns None.
        """
        task = self.get_task(task_id, kb_name, readable_kbs=readable_kbs)
        if not task:
            return None

        task_kb = task.get("kb_name", kb_name or "")
        entry = self.kb_svc.get_entry(task_id, kb_name=task_kb, readable_kbs=readable_kbs)
        if not entry:
            return None

        meta = parse_metadata(task.get("metadata"))

        children_list = self.list_tasks(
            kb_name=task_kb,
            kb_names=None if kb_name else readable_kbs,
            parent=task_id,
        )
        children = [
            {"id": c["id"], "title": c["title"], "status": c["status"], "derived": c["derived"]}
            for c in children_list
        ]

        return {
            "id": task["id"],
            "title": task["title"],
            "status": task.get("status") or meta.get("status", "open"),
            "assignee": task.get("assignee") or meta.get("assignee", ""),
            # Shaped by `task_view` in `get_task` (#1759): already the int.
            "priority": task["priority"],
            "parent": meta.get("parent", ""),
            "dependencies": meta.get("dependencies", []),
            "evidence": meta.get("evidence", []),
            "due_date": task.get("due_date") or meta.get("due_date", ""),
            "agent_context": meta.get("agent_context", {}),
            "children": children,
            "kb_name": task_kb,
            "derived": self.derived_for(task_kb, task["id"]),
            "body": entry.get("body", "") or "",
        }

    def derived_completion(self, kb_name: str) -> dict[str, dict[str, Any]]:
        """Every task's derived completion in ``kb_name``, keyed by task id.

        One index read of the KB's rows, then :func:`derive_completion`.
        Readers attach the value under the ``derived`` key, beside the
        file's fields and never among them (ADR-0042 decision 9).
        """
        rows = self._query(
            "SELECT id, entry_type, "
            "COALESCE(status, json_extract(metadata, '$.status')) AS status, "
            "json_extract(metadata, '$.parent') AS parent "
            "FROM entry WHERE kb_name = :kb_name",
            {"kb_name": kb_name},
        )
        return derive_completion(rows)

    def derived_for(self, kb_name: str, task_id: str) -> dict[str, Any]:
        """One task's derived value; a task missing from the index derives nothing."""
        return self.derived_completion(kb_name).get(task_id) or no_derived()

    @staticmethod
    def task_view(row: dict[str, Any]) -> dict[str, Any]:
        """One raw index row of a task, shaped for its readers (#1759).

        The one shaping of a task row: ``get_task`` returns it,
        ``get_task_detail`` builds on it and ``list_tasks`` reads its
        ``priority`` from it, so no caller shapes a row of its own. The
        row's ``priority`` column is a string, and a row written before
        the model's reading existed can hold a word (``medium``) or
        nothing; the shaped row carries the integer
        :func:`coerce_task_priority` reads (the model's reading, not
        ``int()``: one row holding `medium` ended a whole listing,
        #554). Every other key is the row's own, unchanged.
        """
        meta = parse_metadata(row.get("metadata"))
        return {
            **row,
            "priority": coerce_task_priority(
                row.get("priority") or meta.get("priority"), row.get("id", "")
            ),
        }

    def list_tasks(
        self,
        kb_name: str | None = None,
        status: str | None = None,
        assignee: str | None = None,
        parent: str | None = None,
        kb_names: set[str] | list[str] | None = None,
        priority: int | None = None,
        *,
        with_park: bool = False,
    ) -> list[dict[str, Any]]:
        """List tasks with optional filters.

        ``with_park`` adds ``park_kind`` and ``retest_after`` to each row,
        read from the same source as its ``parked_awaiting``: the index row,
        or -- in the assignee hydration pass, for a row the index holds no
        park for -- the file, all three keys together (#1688 round 1), so a
        park is never assembled from two sources.

        ``kb_names`` restricts the result to the caller's readable KBs;
        ``None`` means unrestricted, an empty set means no rows.

        Each row carries ``derived`` (:func:`derive_completion`) beside the
        file's own ``status``. Every ``status`` filter matches
        ``derived.effective_status``: a task whose children are all resolved
        counts as ``done``, so it is not listed as ``open`` or
        ``in_progress`` and is listed as ``done`` (ADR-0042's acceptance; the
        drain check and the web worklist read the ``open`` filter).
        """
        query = "SELECT id, title, kb_name, status, assignee, priority, metadata, updated_at FROM entry WHERE entry_type = 'task'"
        params: dict[str, Any] = {}
        if kb_name:
            query += " AND kb_name = :kb_name"
            params["kb_name"] = kb_name
        if kb_names is not None:
            names = list(kb_names)
            if not names:
                # "may read nothing" must match no rows; IN () is not SQL.
                query += " AND 1 = 0"
            else:
                keys = []
                for i, name in enumerate(names):
                    params[f"kbn_{i}"] = name
                    keys.append(f":kbn_{i}")
                query += f" AND kb_name IN ({', '.join(keys)})"
        # No SQL clause for `status`: the filter matches the effective status
        # (derive_completion), which only the whole KB's rows can decide.
        if assignee:
            query += " AND assignee = :assignee"
            params["assignee"] = assignee
        if priority is not None:
            query += " AND priority = :priority"
            params["priority"] = priority
        if parent:
            query += " AND json_extract(metadata, '$.parent') = :parent"
            params["parent"] = parent
        query += " ORDER BY created_at DESC"

        rows = self._query(query, params)
        tasks = []
        for row in rows:
            meta = parse_metadata(row.get("metadata"))
            tasks.append(
                {
                    "id": row["id"],
                    "title": row["title"],
                    "status": row.get("status") or meta.get("status", "open"),
                    "assignee": row.get("assignee") or meta.get("assignee", ""),
                    # The one shaping of a task row (#1759, #554).
                    "priority": self.task_view(row)["priority"],
                    "parent": meta.get("parent", ""),
                    "kb_name": row["kb_name"],
                    # Why a task is parked. Drives the human worklist board's
                    # columns; see kb/scripts/human-worklist-migrate.py for the
                    # vocabulary (browser-session / decision / foia-response /
                    # outreach / external-clock).
                    #
                    # TaskEntry now preserves unknown top-level frontmatter
                    # keys (like this one) into entry.metadata on load/save,
                    # so this reads correctly off the raw DB row for tasks
                    # saved since that fix. Older rows saved before the fix
                    # (or entries whose metadata JSON predates a reindex)
                    # still fall through to the hydration pass below, which
                    # reads the file directly and stays as a safety net.
                    # See: issue-pyrite-task-update-strips-non-schema-frontmatter-fields-silently-unparks-monitors
                    #
                    # Read through `park_reason`, as the hydration pass is:
                    # whitespace, '' and null are no reason on every path
                    # (#1688).
                    "parked_awaiting": park_reason(meta.get("parked_awaiting")),
                    "updated_at": row.get("updated_at") or "",
                    **(_park_extra(meta) if with_park else {}),
                }
            )

        derived_by_kb: dict[str, dict[str, dict[str, Any]]] = {}
        for t in tasks:
            kb = t["kb_name"]
            if kb not in derived_by_kb:
                derived_by_kb[kb] = self.derived_completion(kb)
            t["derived"] = derived_by_kb[kb].get(t["id"]) or no_derived()
        if status:
            tasks = [t for t in tasks if t["derived"]["effective_status"] == status]

        # Hydrate parked_awaiting from the entries themselves. Only done when
        # a caller is looking at a bounded set (a specific assignee, e.g. the
        # human worklist) -- an unfiltered listing would turn this into an
        # N+1 across the whole backlog for a field it doesn't use.
        #
        # A park is read whole from one source (#1688 round 1): a row whose
        # index entry holds any park key keeps the index's three; otherwise
        # all three come from the file.
        if assignee:
            for t in tasks:
                if t["parked_awaiting"] or (with_park and (t["park_kind"] or t["retest_after"])):
                    continue
                try:
                    entry = self.kb_svc.get_entry(t["id"], t["kb_name"], readable_kbs=UNSCOPED)
                except Exception:
                    continue
                if entry:
                    # Declared fields of a task (#1025, #1688), read at their own names.
                    t["parked_awaiting"] = park_reason(entry.get("parked_awaiting"))
                    if with_park:
                        t.update(_park_extra(entry))

        return tasks

    #: Every key a `list_tasks` row carries. `task list --fields` names on
    #: stderr a requested field that is none of these and that no returned row
    #: carries, as search does with its own row's keys; nothing is refused.
    TASK_ROW_FIELDS: tuple[str, ...] = (
        "id", "title", "status", "assignee", "priority", "parent", "kb_name",
        "parked_awaiting", "updated_at", "derived",
    )  # fmt: skip

    def task_listing(
        self,
        kb_name: str | None = None,
        status: str | None = None,
        assignee: str | None = None,
        parent: str | None = None,
        priority: int | None = None,
        *,
        readable_kbs: set[str] | None,
        dispatchable: bool = False,
        parked: bool | None = None,
        fields: list[str] | None = None,
    ) -> dict[str, Any]:
        """The body of `task list` on every surface: ``{"count", "tasks"}``.

        The CLI ``task list``, the MCP ``task_list`` tool and REST ``GET
        /tasks`` return this and nothing else. Without ``dispatchable``,
        ``parked`` and ``fields`` it is exactly :meth:`list_tasks` under
        ``tasks``, as before #1686.

        ``readable_kbs`` (required; ``UNSCOPED`` for none) is the caller's
        read scope, passed whether or not a KB is named: without ``kb_name``
        the listing spans those KBs, and with ``dispatchable`` it is the only
        thing that decides which other KB a ``kb:id`` dependency may be
        resolved in (:meth:`_classify_for_dispatch`).

        ``dispatchable`` keeps only the tasks a worker can take now -- each
        one a task ``claim_task`` accepts now -- as
        :func:`~pyrite.models.task_queue.classify_tasks` decides (the one
        place that is decided), in its order: priority highest first, then
        oldest. It adds ``counts`` (every task the other filters matched, per
        reason, ``dispatchable`` included), ``excluded`` (each open task
        left out, with its one reason, in the same order) and
        ``due_rechecks`` (#1688: every other live task whose park has come
        due). A listed task whose park is due carries ``recheck: true``.
        Nothing is written.

        ``parked`` (#1688) keeps the tasks whose park state
        (:func:`~pyrite.models.task_queue.parked_state`) is anything but
        ``none`` (true) or exactly ``none`` (false), and each row gains
        ``park_kind``, ``retest_after`` and ``park_state``. Today is read
        once, from :func:`_today`.

        ``fields`` projects each ``tasks`` row through
        :func:`~pyrite.services.read_shaping.project_fields`.
        """
        wants_park = dispatchable or parked is not None
        tasks = self.list_tasks(
            kb_name=kb_name,
            status=status,
            assignee=assignee,
            parent=parent,
            # Always the caller's readable set, named KB or not: a named KB
            # outside it then matches no row, which is exactly what a KB that
            # is not registered matches, so the whole answer is the same. The
            # surfaces refuse such a name first; this is the rule in the one
            # place every listing passes through, so a caller that skips that
            # refusal still cannot list the KB.
            kb_names=readable_kbs,
            priority=priority,
            with_park=wants_park,
        )
        out: dict[str, Any] = {}
        if wants_park:
            today = _today()
            # Each row's park, as list_tasks read it from one source; the rows
            # go back out in today's shape, the park keys added only where a
            # view below says so.
            park = {
                _key(t): {"park_kind": t.pop("park_kind"), "retest_after": t.pop("retest_after")}
                for t in tasks
            }
            extra = self._index_extras(tasks)
            if parked is not None:
                kept = []
                for t in tasks:
                    row = {**t, **park.get(_key(t), _NO_PARK)}
                    state = parked_state(row, today)
                    if (state != "none") == parked:
                        kept.append({**row, "park_state": state})
                tasks = kept
            if dispatchable:
                classified = self._classify_for_dispatch(
                    tasks, readable_kbs=readable_kbs, extra=extra, park=park, today=today
                )
                listed = []
                for row, reason in classified:
                    if reason is not None:
                        continue
                    fields_of_park = park.get(_key(row), _NO_PARK)
                    if parked_state({**row, **fields_of_park}, today) == "due":
                        row = {**row, **fields_of_park, "recheck": True}
                    listed.append(row)
                tasks = listed
                out["counts"] = count_reasons(classified)
                out["excluded"] = [
                    {"id": row["id"], "kb_name": row["kb_name"], "reason": reason}
                    for row, reason in classified
                    if reason not in (None, "not_open")
                ]
                out["due_rechecks"] = [
                    {
                        "id": row["id"],
                        "kb_name": row["kb_name"],
                        "status": row["status"],
                        "priority": row["priority"],
                        "assignee": row["assignee"],
                        "parked_awaiting": row["parked_awaiting"],
                        **park.get(_key(row), _NO_PARK),
                    }
                    for row in due_rechecks(
                        [({**r, **park.get(_key(r), _NO_PARK)}, why) for r, why in classified],
                        today=today,
                    )
                ]
        if fields:
            tasks = [project_fields(row, fields) for row in tasks]
        return {"count": len(tasks), "tasks": tasks, **out}

    def _dependency_kb(self, prefix: str, readable_kbs: set[str] | None) -> str | None:
        """The KB a dependency's ``kb:`` prefix names for a caller who may read
        ``readable_kbs``, or None.

        A prefix is link syntax (ADR-0049 decision 4), so it means what a link
        prefix means: the KB with that full name, through the one resolver
        (which also finds a KB registered after this process loaded its
        config), else the readable KB with that shortname. Both steps consult
        the readable set only: an unknown KB and one the caller may not read
        give the same None, so the dependency stays unresolved either way.
        """
        from .kb_resolver import readable_kb_with_shortname, resolve_kb

        try:
            # A link prefix names a KB; it does not read it (#2403).
            kb = resolve_kb(
                self.config, prefix, readable_kbs=readable_kbs, db=self.db, require_folder=False
            )
        except KBNotFoundError:
            kb = readable_kb_with_shortname(self.config, prefix, readable_kbs)
        return kb.name if kb is not None else None

    def _index_extras(self, tasks: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
        """One index read of what a ``list_tasks`` row leaves out, for each
        KB the rows name: ``status`` (the column itself), ``created_at``,
        ``file_path`` and ``metadata``, by ``(kb_name, id)``."""
        if not tasks:
            return {}
        listed_kbs = sorted({t["kb_name"] for t in tasks})
        params: dict[str, Any] = {}
        in_listed = kb_names_clause("kb_name", listed_kbs, params)
        rows = self._query(
            "SELECT kb_name, id, status, created_at, file_path, metadata FROM entry "
            f"WHERE entry_type = 'task' AND {in_listed}",
            params,
        )
        return {(r["kb_name"], r["id"]): r for r in rows}

    def _classify_for_dispatch(
        self,
        tasks: list[dict[str, Any]],
        *,
        readable_kbs: set[str] | None,
        extra: dict[tuple[str, str], dict[str, Any]],
        park: dict[tuple[str, str], dict[str, Any]],
        today: _dt.date,
    ) -> list[tuple[dict[str, Any], str | None]]:
        """Gather what :func:`classify_tasks` reads beyond a ``list_tasks``
        row, ask it, and hand back the rows as ``list_tasks`` shaped them.

        The I/O is here, so the classifier stays pure: the index read of
        each row's ``created_at``, ``file_path`` and ``dependencies``
        (``extra``) and its park fields (``park``), a stat of the file of
        each task whose effective status is open, a load through the claim's
        loader of each task every other check lists, and the derived
        completion of a KB a ``kb:id`` dependency names -- only when that
        prefix names a KB the caller may read (:meth:`_dependency_kb`), so a
        dependency on a KB the caller may not read stays unresolved
        (blocked) and the answer is the one an unregistered KB gives.

        That same load is where a park written into the file after the last
        index is seen (#1743). ``parked_state`` stays the only rule, at the
        same ``today``, over the file's three park keys taken together (one
        source, #1688): a file park whose ``retest_after`` has come is due,
        not parked, as the index's would be. A row the index already calls
        parked never reaches the load, so a stale parked index row stays
        ``parked`` until ``index sync``.
        """
        if not tasks:
            return []
        listed_kbs = sorted({t["kb_name"] for t in tasks})

        # Keyed by KB name for each listed KB, and by each `kb:` prefix as
        # written for a prefix that names a KB the caller may read: the
        # classifier looks a dependency up by its prefix, and finds nothing
        # for a prefix the caller may not resolve. A listed KB is readable:
        # `task_listing` narrows every listing, named KB or not, to
        # `readable_kbs` before it asks here. So a listed KB's name, as a
        # prefix, resolves to itself.
        derived = {kb: self.derived_completion(kb) for kb in listed_kbs}
        prefixes: dict[str, str | None] = {}
        inputs = []
        for task in tasks:
            row = extra.get(_key(task), {})
            deps = parse_metadata(row.get("metadata")).get("dependencies")
            open_now = task["derived"]["effective_status"] == "open"
            presence = self._file_present(task, row) if open_now else True
            inputs.append(
                {
                    **task,
                    **park.get(_key(task), _NO_PARK),
                    # The column the claim's compare-and-swap reads, not the
                    # row's `status` (which reads an empty one as `open`).
                    "index_status": row.get("status"),
                    "created_at": row.get("created_at") or "",
                    "dependencies": deps,
                    "file_present": presence is not False,
                    # The OS would not say whether the file is there: the task
                    # is not offered as claimable (#1741).
                    "presence_unknown": presence is None,
                }
            )
            for dep in dependency_ids(deps):
                prefix, sep, _ = dep.partition(":")
                if not sep or prefix in prefixes:
                    continue
                prefixes[prefix] = target = self._dependency_kb(prefix, readable_kbs)
                if target is not None and prefix not in derived:
                    derived[prefix] = derived.get(target) or self.derived_completion(target)

        # The one check that reads a file runs last and only on the rows every
        # other check lists, so its cost is the listed set: does the claim's
        # own loader load the file? A row it does not is `unreadable`. The
        # same load applies a park that is in the file but not yet in the
        # index (#1743); it never clears a park the index already recorded.
        for row, reason in classify_tasks(inputs, derived, today=today):
            if reason is None:
                loaded = self._claim_loaded_entry(row)
                if loaded is self._UNCONFIGURED_KB:
                    row["file_loads"] = True
                elif loaded is None:
                    row["file_loads"] = False
                else:
                    row["file_loads"] = True
                    # The file's park, all three keys from the file (top
                    # level, else under `metadata:`), judged as the index's is.
                    file_park = park_fields(getattr(loaded, "_source_frontmatter", None) or {})
                    if parked_state(file_park, today) in ("parked", "person"):
                        row.update(
                            {
                                "parked_awaiting": "",
                                "park_kind": "",
                                "retest_after": "",
                                **file_park,
                            }
                        )

        by_key = {_key(t): t for t in tasks}
        return [
            (by_key[_key(row)], reason)
            for row, reason in classify_tasks(inputs, derived, today=today)
        ]

    def _row_kb(self, kb_name: str):
        """The configured KB an index row names, through the one resolver
        (``kb_resolver.resolve_kb``, #1530), or None when no configured KB
        has that name any more: a row's KB is not a caller's request, so a
        KB no longer configured is skipped by the listing, never refused."""
        from .kb_resolver import resolve_kb

        try:
            # A walk over index rows, not a caller's request: a KB whose
            # folder is gone keeps its rows in the listing. Reads with no -k
            # across every KB are outside #2403's core slice (its groom, "Out
            # of scope"), which closes #2123.
            return resolve_kb(self.config, kb_name, readable_kbs=None, require_folder=False)
        except KBNotFoundError:
            return None

    #: Returned by :meth:`_claim_loaded_entry` when the row names a KB that
    #: is no longer configured. The claim does not load it, and the listing
    #: does not call it unreadable.
    _UNCONFIGURED_KB: Any = object()

    def _claim_loaded_entry(self, task: dict[str, Any]) -> Any:
        """The entry ``KBRepository.load`` returns for this task.

        That is the claim's own load, so the list never promises a task the
        claim then refuses. ``None`` when no file holds the id, the file's
        YAML broke, or the type refuses it. :attr:`_UNCONFIGURED_KB` when the
        row's KB is gone: not loaded, and not judged here. A park on the
        loaded entry is what ``task list --dispatchable`` trusts when the
        index row is older than the file (#1743)."""
        from ..storage.repository import KBRepository

        kb = self._row_kb(task["kb_name"])
        if kb is None:
            return self._UNCONFIGURED_KB
        try:
            return KBRepository(kb).load(task["id"])
        except EntryUnreadableError:  # the claim's load refuses this file: leave it out
            return None

    def _file_present(self, task: dict[str, Any], row: dict[str, Any]) -> bool | None:
        """Whether the task's file is still there, as its KB answers it
        (``KBFiles.present``). ``None`` when the OS will not say (a folder it
        cannot search, an I/O error): the listing does not call that task
        orphaned, and does not offer it either (#1741). A row that records no
        path, or a KB no longer configured, cannot be checked and is not
        judged here: ``True``, so a listing never fails on it."""
        from ..utils.kb_files import KBFiles, KBPresenceUnknownError

        file_path = row.get("file_path")
        kb = self._row_kb(task["kb_name"])
        if not file_path or kb is None:
            return True
        try:
            return KBFiles(kb.path).present(file_path)
        except KBPresenceUnknownError:
            return None

    # -- Protocol finders (ADR-0017) -------------------------------------
    # Cross-type queries over the protocol columns. The MCP `kb_find_*`
    # tools call these (#380). `kb_names` narrows in SQL, before LIMIT.

    def _located(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Index rows as the caller may see them: each ``file_path`` made by
        ``kb_files.location_for_caller`` (KB-relative for a network caller).
        ``_file_present`` and the claim read the index row, never these."""
        from ..utils.kb_files import config_roots, entries_for_caller

        return entries_for_caller(rows, config_roots(self.config))

    def find_by_assignee(
        self,
        assignee: str,
        kb_name: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
        kb_names: set[str] | list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Entries of any type assigned to ``assignee``, newest first."""
        return self._located(
            self.db.find_by_assignee(
                assignee=assignee,
                kb_name=kb_name,
                status=status,
                limit=limit,
                offset=offset,
                kb_names=kb_names,
            )
        )

    def find_overdue(
        self,
        as_of: str | None = None,
        kb_name: str | None = None,
        limit: int = 50,
        offset: int = 0,
        kb_names: set[str] | list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Entries not done or failed whose ``due_date`` is before ``as_of`` (default today)."""
        return self._located(
            self.db.find_overdue(
                as_of=as_of, kb_name=kb_name, limit=limit, offset=offset, kb_names=kb_names
            )
        )

    def find_by_status(
        self,
        status: str,
        kb_name: str | None = None,
        entry_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
        kb_names: set[str] | list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Entries of any type with ``status``, newest first."""
        return self._located(
            self.db.find_by_status(
                status=status,
                kb_name=kb_name,
                entry_type=entry_type,
                limit=limit,
                offset=offset,
                kb_names=kb_names,
            )
        )

    def find_by_location(
        self,
        location: str,
        kb_name: str | None = None,
        limit: int = 50,
        offset: int = 0,
        kb_names: set[str] | list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Entries of any type whose ``location`` contains ``location``, newest first."""
        return self._located(
            self.db.find_by_location(
                location=location, kb_name=kb_name, limit=limit, offset=offset, kb_names=kb_names
            )
        )

    def claim_task(self, task_id: str, kb_name: str, assignee: str) -> dict[str, Any]:
        """Atomically claim an open task. Delegates to KBService.claim_entry()."""
        return self.kb_svc.claim_entry(task_id, kb_name, assignee)

    def start_task(self, task_id: str, kb_name: str, assignee: str) -> dict[str, Any]:
        """Claim and start an open task in one write (#1685).

        The decision is ``claim_entry``'s compare-and-set, the one `task
        claim` runs, from ``open`` straight to ``in_progress``; the file write
        passes through ``claimed`` (both edges judged by the workflow) and
        appends one ``status_change_log`` item per edge. A task the same
        assignee already holds as ``claimed`` (a worker that died between
        claim and start) is moved on to ``in_progress`` by the same
        compare-and-set from ``claimed``. Anything else is claim's lost
        claim, unchanged: ``claimed: False``, ``error``, ``current_status``.

        On success the result adds ``task`` (the single-entry read, with its
        body) and ``parent`` (``{id, title, body}`` or None), their bodies
        bounded together by the response budget (json-contracts, "Body
        truncation").
        """
        self._refuse_not_a_task(task_id, kb_name)

        def edge(old: str, new: str):
            return _log_item(old, new, assignee)

        result: dict[str, Any] = self.kb_svc.claim_entry(
            task_id,
            kb_name,
            assignee,
            from_status="open",
            to_status="in_progress",
            via=("claimed",),
            ops=[edge("open", "claimed"), edge("claimed", "in_progress")],
        )
        if not result.get("claimed") and result.get("current_status") == "claimed":
            holder = self._query(
                "SELECT assignee FROM entry WHERE id = :id AND kb_name = :kb_name",
                {"id": task_id, "kb_name": kb_name},
            )
            if holder and (holder[0].get("assignee") or "") == assignee:
                result = self.kb_svc.claim_entry(
                    task_id,
                    kb_name,
                    assignee,
                    from_status="claimed",
                    to_status="in_progress",
                    ops=[edge("claimed", "in_progress")],
                    # Only the holder read above moves it on: every check
                    # the claim passes matches it, so a claim taken in
                    # between is refused, never replaced.
                    holder=assignee,
                )
        if not result.get("claimed"):
            return result
        return {**result, **self._started_context(task_id, kb_name)}

    def _refuse_not_a_task(self, task_id: str, kb_name: str) -> None:
        rows = self._query(
            "SELECT entry_type FROM entry WHERE id = :id AND kb_name = :kb_name",
            {"id": task_id, "kb_name": kb_name},
        )
        if rows and rows[0].get("entry_type") != "task":
            raise ValidationError(
                f"'{task_id}' is a {rows[0].get('entry_type')!r}, not a task: "
                "`task start` and `task finish` move tasks only."
            )

    def _started_context(self, task_id: str, kb_name: str) -> dict[str, Any]:
        """The started task and its parent, as a worker needs them to begin."""
        from .body_bounds import load_body_bounds

        task = self.kb_svc.get_entry(task_id, kb_name, readable_kbs=UNSCOPED) or {}
        parent_id = task.get("parent") or ""
        parent = None
        if parent_id:
            found = self.kb_svc.get_entry(parent_id, kb_name, readable_kbs=UNSCOPED)
            if found:
                parent = {
                    "id": found.get("id"),
                    "title": found.get("title"),
                    "body": found.get("body") or "",
                }
        bounded = load_body_bounds().fill_budget([task, *([parent] if parent else [])])
        return {"task": bounded[0], "parent": bounded[1] if parent else None}

    def finish_task(
        self,
        task_id: str,
        kb_name: str,
        *,
        walk: bool = False,
        reason: str = "",
        by: str = "",
        operator_override: bool = False,
    ) -> dict[str, Any]:
        """Move a held task to ``done`` in one write (#1685).

        Finish requires the caller to hold the task; operators have an
        explicit override. The caller is ``by`` (the surface sets it: the
        signed-in account, or the label a caller with no account names), and
        must be the task's current assignee. A caller who is not, or no caller
        at all, is refused (``Forbidden``) before any write. With
        ``operator_override`` the operator (``acting() is OPERATOR``: the local
        process, an operator key) finishes a task it does not hold; the log
        items record ``by: operator`` and ``override: true``. The override is
        never implied, and anyone but the operator asking for it is refused.
        The write rechecks the holder in the bytes it replaces.

        The path is the workflow's shortest declared one (``status_walk``);
        without ``walk`` only a direct edge is taken and the refusal names
        the path ``walk`` would take. One write sets ``status``,
        ``status_reason`` (when ``reason`` is given) and appends one
        ``status_change_log`` item per edge; the ``before_save`` workflow hook
        judges every edge and refuses unless the path starts at the status
        the file holds when the write reads it. A task nothing holds (the path
        passes through the workflow's initial state) is refused: ``cancelled``
        retires one.
        """
        from ..models.task import resolve_workflow_for_type, status_walk
        from ..storage.file_operations import Set
        from ..storage.repository import KBRepository

        kb_config = self.config.require_kb(kb_name, db=self.db)
        entry = KBRepository(kb_config).load(task_id)
        if not entry:
            raise EntryNotFoundError(f"Task '{task_id}' not found in KB '{kb_name}'")
        if entry.entry_type != "task":
            raise ValidationError(
                f"'{task_id}' is a {entry.entry_type!r}, not a task: "
                "`task finish` moves tasks only."
            )
        holder = getattr(entry, "assignee", "") or ""
        who, override = _finisher(task_id, holder, by, operator_override)
        workflow = resolve_workflow_for_type("task", getattr(kb_config, "kb_schema", None))
        initial = workflow.get("initial", "open")
        target = "done"
        current = getattr(entry, "status", "") or initial
        if current == target:
            raise ValidationError(f"Task '{task_id}' is already '{target}'; nothing to finish.")
        path = status_walk(workflow, current, target)
        if path is None:
            raise ValidationError(
                f"Cannot finish task '{task_id}': its workflow has no path from "
                f"'{current}' to '{target}'."
            )
        if initial in path:
            raise ValidationError(
                f"Cannot finish task '{task_id}' from '{current}': nothing holds it "
                f"(the path to '{target}' passes through '{initial}'). Start it with "
                f"`pyrite task start`, or retire it with `task update --status cancelled`."
            )
        if len(path) > 2 and not walk:
            raise ValidationError(
                f"Cannot move task '{task_id}' from '{current}' to '{target}' in one step. "
                f"`--walk` (MCP `walk: true`) would pass through: {' → '.join(path)}."
            )
        ops: list[Any] = [Set("status", target)]
        if reason:
            ops.append(Set("status_reason", reason))
        ops.extend(
            _log_item(old, new, who, reason, override=override)
            for old, new in zip(path, path[1:], strict=False)
        )
        written = self.kb_svc.apply_operations(
            task_id,
            kb_name,
            ops,
            status_path=path,
            expect_holder=holder,
            operator_override=operator_override,
        )
        return {
            "finished": True,
            "task_id": task_id,
            "status": getattr(written.entry, "status", target),
            "path": path,
            "status_reason": getattr(written.entry, "status_reason", "") or "",
            "by": who,
            "override": override,
        }

    def _load_task_for_park(self, task_id: str, kb_name: str, verb: str) -> Any:
        """The task file, loaded as a write would load it; refuses a missing
        entry and one that is not a task."""
        from ..storage.repository import KBRepository

        kb_config = self.config.require_kb(kb_name, db=self.db)
        entry = KBRepository(kb_config).load(task_id)
        if not entry:
            raise EntryNotFoundError(f"Task '{task_id}' not found in KB '{kb_name}'")
        if entry.entry_type != "task":
            raise ValidationError(
                f"'{task_id}' is a {entry.entry_type!r}, not a task: `task {verb}` "
                "parks tasks only."
            )
        return entry

    def park_task(
        self,
        task_id: str,
        kb_name: str,
        reason: str,
        kind: str | None = None,
        retest_after: str | None = None,
        *,
        by: str = "",
        operator_override: bool = False,
    ) -> dict[str, Any]:
        """Park a task (#1688): why it waits, who must act, when to recheck.

        Park follows the holder rule task finish follows (:func:`_holder_rule`):
        a task another caller holds is refused (``Forbidden``) unless ``by`` is
        its holder or the operator passes ``operator_override``; a task no one
        holds may be parked by anyone. A task whose status is done or cancelled
        is refused. The write rechecks the holder in the bytes it replaces.

        One write (``apply_operations``): ``parked_awaiting`` is set, and
        ``park_kind`` and ``retest_after`` are set when given and removed
        when not -- a park replaces the previous one whole. The status does
        not change. Refused, writing nothing: a reason that is empty or only
        whitespace or quote marks, a kind other than ``person`` or
        ``external``, a ``retest_after`` that is not a ``YYYY-MM-DD`` date,
        an entry that is not a task.
        """
        from ..storage.file_operations import Set, Unset

        if not is_parked(reason):
            raise ValidationError("`task park` needs a reason: say what the task waits on.")
        reason = reason.strip()
        if kind is not None and kind not in PARK_KINDS:
            raise ValidationError(
                f"Park kind {kind!r} is not one of {', '.join(PARK_KINDS)}: `person` keeps "
                "the task from agents; `external` gives it back on its retest date."
            )
        day = None
        if retest_after is not None:
            day = retest_date(retest_after) if _ISO_DAY.fullmatch(retest_after) else None
            if day is None:
                raise ValidationError(
                    f"retest_after {retest_after!r} is not a date: give YYYY-MM-DD."
                )
        entry = self._load_task_for_park(task_id, kb_name, "park")
        status = getattr(entry, "status", "") or ""
        if status in TASK_RESOLVED_STATUSES:
            raise ValidationError(
                f"Task '{task_id}' is {status}: a {status} task is not parked. Nothing was written."
            )
        holder = getattr(entry, "assignee", "") or ""
        _holder_rule(task_id, holder, by, operator_override, verb="park", unheld_is_open=True)
        present = _park_keys_present(entry)
        ops: list[Any] = [Set("parked_awaiting", reason)]
        for key, value in (("park_kind", kind), ("retest_after", day)):
            if value is not None:
                ops.append(Set(key, value))
            elif key in present:
                ops.append(Unset(key))
        written = self.kb_svc.apply_operations(
            task_id,
            kb_name,
            ops,
            expect_holder=holder,
            refuse_statuses=TASK_RESOLVED_STATUSES,
            operator_override=operator_override,
        ).entry
        result = {
            "task_id": task_id,
            "kb_name": kb_name,
            "status": getattr(written, "status", ""),
            "parked_awaiting": reason,
            "park_kind": kind or "",
            "retest_after": day.isoformat() if day else "",
        }
        result["park_state"] = parked_state(result, _today())
        return result

    def unpark_task(
        self, task_id: str, kb_name: str, *, by: str = "", operator_override: bool = False
    ) -> dict[str, Any]:
        """Unpark a task (#1688): remove ``parked_awaiting``, ``park_kind``
        and ``retest_after`` -- the keys, never an empty value -- in one
        write. The status does not change. A task with none of them is left
        as it is (``removed`` is empty). Unpark follows the holder rule park
        follows; a done or cancelled task may be unparked (a stale park is
        cleared)."""
        from ..storage.file_operations import Unset

        entry = self._load_task_for_park(task_id, kb_name, "unpark")
        holder = getattr(entry, "assignee", "") or ""
        _holder_rule(task_id, holder, by, operator_override, verb="unpark", unheld_is_open=True)
        removed = [key for key in PARK_FIELDS if key in _park_keys_present(entry)]
        status = getattr(entry, "status", "")
        if removed:
            # Keys spelled under `metadata:` are cleared to nothing: a block
            # that held only park keys goes with them, never left as
            # `metadata: {}` (#1688 round 1).
            written = self.kb_svc.apply_operations(
                task_id,
                kb_name,
                [Unset(key) for key in removed],
                drop_emptied_metadata=True,
                expect_holder=holder,
                operator_override=operator_override,
            ).entry
            status = getattr(written, "status", status)
        return {"task_id": task_id, "kb_name": kb_name, "status": status, "removed": removed}

    def reset_task(
        self,
        task_id: str,
        kb_name: str,
        reason: str = "",
        operator: str = "operator",
    ) -> dict[str, Any]:
        """Release a stale claim back to `open` (privileged recovery path).

        For tasks stuck `in_progress` or `blocked` because a worker crashed,
        was killed, or finished without updating status. Returns the task to
        `open` so the conductor can re-dispatch it, clears the assignee, and
        appends a work-log entry for the audit trail. Refuses tasks that aren't
        `in_progress`/`blocked` (there's nothing to release).
        """
        from ..storage.repository import KBRepository

        kb_config = self.config.require_kb(kb_name, db=self.db)

        repo = KBRepository(kb_config)
        entry = repo.load(task_id)
        if not entry:
            raise EntryNotFoundError(f"Task '{task_id}' not found in KB '{kb_name}'")

        prior_status = getattr(entry, "status", "")
        if prior_status not in ("in_progress", "blocked"):
            raise ValidationError(
                f"Cannot reset task in status '{prior_status}'. Reset only "
                f"releases a stale 'in_progress' or 'blocked' claim back to "
                f"'open'."
            )

        timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        why = reason or "stale-claim recovery"
        log_line = (
            f"\n\n## Reset {timestamp}\n\n"
            f"Reset from {prior_status} by {operator} on {timestamp}. "
            f"Reason: {why}."
        )
        new_body = (entry.body or "") + log_line

        self.kb_svc.update_entry(
            task_id,
            kb_name,
            status="open",
            assignee="",
            status_reason=why,
            body=new_body,
        )
        return {
            "reset": True,
            "task_id": task_id,
            "status": "open",
            "prior_status": prior_status,
            "reason": why,
        }

    def decompose_task(
        self, parent_id: str, kb_name: str, children: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Decompose a parent task into child tasks."""
        parent = self.kb_svc.get_entry(parent_id, kb_name, readable_kbs=UNSCOPED)
        if not parent:
            raise EntryNotFoundError(f"Parent task '{parent_id}' not found in KB '{kb_name}'")

        specs = []
        for child in children:
            spec = {
                "entry_type": "task",
                "title": child["title"],
                "body": child.get("body", ""),
                "parent": parent_id,
                "status": "open",
                "priority": child.get("priority", 5),
            }
            if child.get("assignee"):
                spec["assignee"] = child["assignee"]
            specs.append(spec)

        return self.kb_svc.bulk_create_entries(kb_name, specs)

    def checkpoint_task(
        self,
        task_id: str,
        kb_name: str,
        message: str,
        confidence: float | None = None,
        partial_evidence: list[str] | None = None,
    ) -> dict[str, Any]:
        """Append a timestamped checkpoint to a task."""
        from ..storage.repository import KBRepository

        kb_config = self.config.require_kb(kb_name, db=self.db)

        repo = KBRepository(kb_config)
        entry = repo.load(task_id)
        if not entry:
            raise EntryNotFoundError(f"Task '{task_id}' not found in KB '{kb_name}'")

        timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Build checkpoint section
        section = f"\n\n## Checkpoint {timestamp}\n\n{message}"
        if confidence is not None:
            section += f"\n\n**Confidence**: {int(confidence * 100)}%"
        if partial_evidence:
            evidence_str = ", ".join(f"`{e}`" for e in partial_evidence)
            section += f"\n\n**Evidence**: {evidence_str}"

        new_body = (entry.body or "") + section

        # Update agent_context
        agent_ctx = dict(getattr(entry, "agent_context", {}) or {})
        agent_ctx["last_checkpoint"] = timestamp
        agent_ctx["last_message"] = message
        if confidence is not None:
            agent_ctx["confidence"] = confidence
        if partial_evidence:
            existing = agent_ctx.get("evidence", [])
            agent_ctx["evidence"] = list(set(existing + partial_evidence))

        updates: dict[str, Any] = {"body": new_body, "agent_context": agent_ctx}
        if partial_evidence:
            existing_evidence = list(getattr(entry, "evidence", []) or [])
            merged = list(set(existing_evidence + partial_evidence))
            updates["evidence"] = merged

        self.kb_svc.update_entry(task_id, kb_name, **updates)

        return {
            "checkpointed": True,
            "task_id": task_id,
            "timestamp": timestamp,
            "message": message,
            "confidence": confidence,
            "evidence": partial_evidence or [],
        }

    def list_entries_needing_qa(self, kb_name: str | None = None) -> list[dict[str, Any]]:
        """Find entries that have open/unclaimed QA validation tasks.

        Returns entries (not tasks) that need QA review.
        """
        from ..storage import effective_status

        params: dict[str, Any] = {}
        # The QA task's effective status: one done by its children is not open.
        keys = effective_status.derived_done_keys(self.db.session, kb_name)
        t_status = effective_status.status_sql("t.", keys, params)
        query = f"""SELECT DISTINCT e.id, e.title, e.kb_name, e.entry_type
                   FROM entry t
                   JOIN entry e ON json_extract(t.metadata, '$.target_entry') = e.id
                                AND t.kb_name = e.kb_name
                   WHERE t.entry_type = 'task'
                   AND {t_status} IN ('open', NULL)
                   AND (t.assignee IS NULL OR t.assignee = '')
                   AND json_extract(t.metadata, '$.task_type') = 'qa_validation'"""
        if kb_name:
            query += " AND t.kb_name = :kb_name"
            params["kb_name"] = kb_name
        query += " ORDER BY e.updated_at DESC"

        return self._query(query, params)

    def link_qa_assessment(self, task_id: str, assessment_id: str, kb_name: str) -> dict[str, Any]:
        """Link a QA assessment entry as evidence on a QA task.

        When a QA agent creates an assessment entry, this links it
        to the corresponding task for traceability.
        """
        task = self.get_task(task_id, kb_name, readable_kbs=UNSCOPED)
        if not task:
            return {"linked": False, "error": "Task not found"}

        meta = parse_metadata(task.get("metadata") or {})
        evidence = meta.get("evidence", []) or task.get("evidence", []) or []

        if assessment_id not in evidence:
            from ..storage.file_operations import Append

            evidence.append(assessment_id)
            # One appended item; the other items keep their bytes (#955 P3b).
            self.kb_svc.apply_operations(task_id, kb_name, [Append("evidence", assessment_id)])

        return {
            "linked": True,
            "task_id": task_id,
            "assessment_id": assessment_id,
            "total_evidence": len(evidence),
        }

    # ── DAG traversal methods ──────────────────────────────────────

    def get_subtree(self, task_id: str, kb_name: str) -> list[dict[str, Any]]:
        """Get all descendants of a task (children, grandchildren, etc.)."""
        result: list[dict[str, Any]] = []
        visited: set[str] = set()

        def _children(parent_id: str) -> list[dict[str, Any]]:
            return self._query(
                """SELECT id, title, status, entry_type,
                          json_extract(metadata, '$.parent') as parent,
                          json_extract(metadata, '$.assignee') as assignee,
                          priority
                   FROM entry
                   WHERE kb_name = :kb_name AND entry_type = 'task'
                   AND json_extract(metadata, '$.parent') = :parent_id""",
                {"kb_name": kb_name, "parent_id": parent_id},
            )

        # Depth-first pre-order (the order the recursive version returned)
        # with an explicit stack: any depth of chain is a valid KB shape and
        # must not raise RecursionError.
        stack = list(reversed(_children(task_id)))
        while stack:
            child = stack.pop()
            cid = child["id"]
            if cid in visited:
                continue
            visited.add(cid)
            child["priority"] = coerce_task_priority(child.get("priority"), cid)
            result.append(child)
            stack.extend(reversed(_children(cid)))
        self._attach_derived(result, kb_name)
        return result

    def get_ancestors(self, task_id: str, kb_name: str) -> list[dict[str, Any]]:
        """Get parent chain from task to root. Returns [parent, grandparent, ...]."""
        result: list[dict[str, Any]] = []
        visited: set[str] = set()
        current_id = task_id

        while True:
            if current_id in visited:
                break
            visited.add(current_id)

            task = self.get_task(current_id, kb_name, readable_kbs=UNSCOPED)
            if not task:
                break

            meta = parse_metadata(task.get("metadata") or {})
            parent_id = meta.get("parent") or task.get("parent", "")
            if not parent_id:
                break

            parent = self.get_task(parent_id, kb_name, readable_kbs=UNSCOPED)
            if not parent:
                break

            result.append(
                {
                    "id": parent["id"],
                    "title": parent.get("title", ""),
                    "status": parent.get("status", ""),
                    "entry_type": parent.get("entry_type", "task"),
                }
            )
            current_id = parent_id

        self._attach_derived(result, kb_name)
        return result

    def _attach_derived(self, nodes: list[dict[str, Any]], kb_name: str) -> None:
        if not nodes:
            return
        derived = self.derived_completion(kb_name)
        for node in nodes:
            node["derived"] = derived.get(node["id"]) or no_derived()

    def _dependency_root(
        self, task_id: str, kb_name: str, *, readable_kbs: set[str] | None
    ) -> tuple[dict[str, Any], dict[str, dict[str, dict[str, Any]]], dict[str, str | None]] | None:
        """Return an unresolved root and seed the walk's completion and prefix caches."""
        if readable_kbs is not None and kb_name not in readable_kbs:
            return None
        derived = self.derived_completion(kb_name)
        root = self.get_task(task_id, kb_name, readable_kbs=readable_kbs)
        if not root or _effective_status(task_id, derived) in TASK_RESOLVED_STATUSES:
            return None
        return root, {kb_name: derived}, {kb_name: kb_name}

    def get_blocked_by(
        self, task_id: str, kb_name: str, *, readable_kbs: set[str] | None
    ) -> list[dict[str, Any]]:
        """Get unresolved tasks in the transitive dependency chain."""
        start = self._dependency_root(task_id, kb_name, readable_kbs=readable_kbs)
        if start is None:
            return []
        root, derived_by_kb, prefixes = start

        result: list[dict[str, Any]] = []
        visited = {(kb_name, task_id)}
        stack = [(kb_name, root, iter(_task_dependency_ids(root)))]

        # Explicit iterator frames preserve the recursive pre-order while
        # keeping both the call stack and dependency queries bounded by depth.
        while stack:
            current_kb, current, dependencies = stack[-1]
            try:
                dep_id = next(dependencies)
            except StopIteration:
                stack.pop()
                continue

            dep_kb, target_id, dep_derived = self._resolve_dependency(
                dep_id,
                current_kb,
                derived_by_kb,
                prefixes,
                readable_kbs=readable_kbs,
            )
            key = (dep_kb, target_id)
            if key in visited:
                continue
            visited.add(key)
            if dependency_resolved(dep_id, current_kb, derived_by_kb):
                continue
            dep = (
                self.get_task(target_id, dep_kb, readable_kbs=readable_kbs) if dep_derived else None
            )
            if dep is None:
                result.append({"id": dep_id, "dangling": True})
                continue
            result.append(_task_dependency_summary(dep, derived_by_kb[dep_kb]))
            stack.append((dep_kb, dep, iter(_task_dependency_ids(dep))))

        return result

    def critical_path(
        self, task_id: str, kb_name: str, *, readable_kbs: set[str] | None
    ) -> list[dict[str, Any]]:
        """Find the longest chain of unresolved dependencies iteratively.

        Returns dependency tasks in order, excluding resolved tasks. A
        post-order DFS with memoization preserves the longest path through a
        shared DAG, while active-path detection bounds cycles.
        """
        start = self._dependency_root(task_id, kb_name, readable_kbs=readable_kbs)
        if start is None:
            return []
        root, derived_by_kb, prefixes = start

        root_key = (kb_name, task_id)
        tasks = {root_key: root}
        dependencies_by_task = {root_key: _task_dependency_ids(root)}
        longest_length: dict[tuple[str, str], int] = {}
        next_dependency: dict[tuple[str, str], tuple[str, str] | None] = {}
        active = {root_key}
        frames = [(root_key, iter(dependencies_by_task[root_key]))]

        while frames:
            current_key, dependencies = frames[-1]
            try:
                dep_id = next(dependencies)
            except StopIteration:
                best_id = None
                best_length = 0
                for candidate in dependencies_by_task[current_key]:
                    candidate_kb, candidate_id, _ = self._resolve_dependency(
                        candidate,
                        current_key[0],
                        derived_by_kb,
                        prefixes,
                        readable_kbs=readable_kbs,
                    )
                    candidate_key = (candidate_kb, candidate_id)
                    if candidate_key not in longest_length or dependency_resolved(
                        candidate, current_key[0], derived_by_kb
                    ):
                        continue
                    candidate_length = 1 + longest_length[candidate_key]
                    if candidate_length > best_length:
                        best_id = candidate_key
                        best_length = candidate_length
                longest_length[current_key] = best_length
                next_dependency[current_key] = best_id
                active.remove(current_key)
                frames.pop()
                continue

            dep_kb, target_id, dep_derived = self._resolve_dependency(
                dep_id,
                current_key[0],
                derived_by_kb,
                prefixes,
                readable_kbs=readable_kbs,
            )
            dep_key = (dep_kb, target_id)
            if (
                dep_key in active
                or dep_key in longest_length
                or dependency_resolved(dep_id, current_key[0], derived_by_kb)
            ):
                continue

            dep = (
                self.get_task(target_id, dep_kb, readable_kbs=readable_kbs) if dep_derived else None
            )
            if dep is None:
                tasks[dep_key] = {"id": dep_id, "dangling": True}
                dependencies_by_task[dep_key] = []
                longest_length[dep_key] = 0
                next_dependency[dep_key] = None
                continue
            tasks[dep_key] = dep
            dependencies_by_task[dep_key] = _task_dependency_ids(dep)
            active.add(dep_key)
            frames.append((dep_key, iter(dependencies_by_task[dep_key])))

        result: list[dict[str, Any]] = []
        next_id = next_dependency[root_key]
        while next_id is not None:
            task = tasks[next_id]
            result.append(
                task
                if task.get("dangling")
                else _task_dependency_summary(task, derived_by_kb[next_id[0]])
            )
            next_id = next_dependency[next_id]
        return result

    def _resolve_dependency(
        self,
        dependency: str,
        own_kb: str,
        derived: dict[str, dict[str, dict[str, Any]]],
        prefixes: dict[str, str | None],
        *,
        readable_kbs: set[str] | None,
    ) -> tuple[str, str, dict[str, Any] | None]:
        """Resolve each prefix within this caller's scope and walk by canonical KB."""
        if dependency not in derived[own_kb] and ":" in dependency:
            prefix = dependency.partition(":")[0]
            if prefix not in prefixes:
                target = self._dependency_kb(prefix, readable_kbs=readable_kbs)
                prefixes[prefix] = target
                if target is not None:
                    if target not in derived:
                        derived[target] = self.derived_completion(target)
                    derived[prefix] = derived[target]
        kb, task_id, row = dependency_target(dependency, own_kb, derived)
        return prefixes.get(kb) or kb, task_id, row


#: The one spelling `task park --retest-after` takes.
_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _park_keys_present(entry: Any) -> set[str]:
    """The park keys the task's file spells, at the top level or nested
    under ``metadata:``, whatever their value (an empty one included)."""
    source = getattr(entry, "_source_frontmatter", None) or {}
    bag = source.get("metadata")
    nested: dict[str, Any] = bag if isinstance(bag, dict) else {}
    return {key for key in PARK_FIELDS if key in source or key in nested}


#: The park fields of a task no index row was found for: no park.
_NO_PARK: dict[str, Any] = {"park_kind": "", "retest_after": ""}


def _key(row: dict[str, Any]) -> tuple[str, str]:
    return (row["kb_name"], row["id"])


def _finisher(task_id: str, holder: str, by: str, operator_override: bool) -> tuple[str, bool]:
    """Who finishes the task and whether by override: finish requires the
    caller to hold the task; operators have an explicit override."""
    return _holder_rule(task_id, holder, by, operator_override, verb="finish")


def _log_item(old: str, new: str, by: str, comment: str = "", *, override: bool = False):
    """One ``status_change_log`` item for the edge ``old`` -> ``new``, as an
    ``Append`` (the earlier items keep their bytes). ``comment`` only when
    there is one: nothing is written that was not asked for."""
    from ..storage.file_operations import Append

    item: dict[str, Any] = {
        "date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "from": old,
        "to": new,
        "by": by,
    }
    if comment:
        item["comment"] = comment
    if override:
        item["override"] = True
    return Append("status_change_log", item)


def _task_dependency_ids(task: dict[str, Any]) -> list[str]:
    """Return a task's dependency IDs in their stored order."""
    metadata = parse_metadata(task.get("metadata") or {})
    dependencies = metadata.get("dependencies") or task.get("dependencies") or []
    return dependency_ids(dependencies)


def _effective_status(task_id: str, derived: dict[str, dict[str, Any]]) -> str:
    """Return the status task readers should use for dependency decisions."""
    return str((derived.get(task_id) or no_derived()).get("effective_status", "open"))


def _task_dependency_summary(
    task: dict[str, Any], derived: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Build the read-only row returned by dependency tools."""
    task_id = task["id"]
    return {
        "id": task_id,
        "title": task.get("title", ""),
        "status": task.get("status", ""),
        "entry_type": task.get("entry_type", "task"),
        "derived": derived.get(task_id) or no_derived(),
    }


# =============================================================================
# Core hook — moved from kb_service.py in extract-hookrunner-from-kb-service
# step 3. A platform-level lifecycle hook specific to tasks (transition
# validation). It lives here because it belongs with task semantics, not with
# generic CRUD. KBService registers it on its HookRunner at startup via
# register_task_hooks().
#
# It only refuses (kb/design.md principle 4: a hook may refuse a write, it may
# not change one). The parent rollup that used to sit beside it wrote the
# parent's file; it is replaced by derive_completion
# (pyrite/models/task_completion.py).
# =============================================================================


def _task_validate_transition(entry: Entry, context: dict) -> Entry:
    """Validate status transitions against the type's workflow on update.

    Dispatches through ``validate_status_change`` (Tier A r1175), which
    chooses strict vs relaxed mode based on the workflow's
    ``enforce_transitions`` flag. The core ``TASK_WORKFLOW`` defaults
    to strict so every existing task keeps its pre-r1175 behavior; a
    plugin's entry type opts into relaxed mode by declaring a
    ``state_machine`` block on its TypeSchema with
    ``enforce_transitions=false`` (and typically
    ``require_reason_on_transition=true``).

    Per-entity-type workflow resolution (Tier A r1175 fire 3): the
    hook now calls ``resolve_workflow_for_type`` which reads the
    entry-type's ``state_machine`` from the KB schema when present,
    falling back to ``TASK_WORKFLOW`` for the ``task`` type. The hook
    fires for any entry whose type has a state_machine override OR is
    the core ``task`` type — so plugins that want this workflow on
    their own types (e.g. ``sw_ticket``) just declare a state_machine.
    """
    if context.get("operation") != "update":
        return entry
    if not hasattr(entry, "entry_type"):
        return entry

    from ..models.task import TASK_WORKFLOW, resolve_workflow_for_type

    # Resolve the workflow for this entry-type. If we're not the core
    # `task` type AND no state_machine is declared, the resolver falls
    # back to TASK_WORKFLOW; gate on whether this is the task type or
    # the type has explicit state_machine config to avoid firing on
    # arbitrary types that happen to have a `status` field.
    kb_schema = context.get("kb_schema")
    workflow = resolve_workflow_for_type(entry.entry_type, kb_schema)
    is_task_or_opted_in = (
        entry.entry_type == "task"
        or (workflow is not TASK_WORKFLOW)  # type opted in via state_machine
    )
    if not is_task_or_opted_in:
        return entry

    old_status = context.get("old_status")
    new_status = getattr(entry, "status", None)
    status_path = context.get("status_path")
    if status_path is not None:
        # A multi-step change (`task start`, `task finish --walk`; #1685):
        # every edge of the path is judged below, as one change each, and the
        # path must start at the status the file holds now (the file decides,
        # ADR-0042 decision 10) and end at the one written. No fail-open here.
        path = list(status_path)
        if len(path) < 2 or path[0] != old_status or path[-1] != new_status:
            raise ValidationError(
                f"Cannot move '{entry.id}' along {' → '.join(map(str, path))}: "
                f"the file's status is '{old_status}', and this write sets '{new_status}'. "
                "Nothing was written; read the task again and retry."
            )
        for before, after in zip(path, path[1:], strict=False):
            _judge_status_edge(entry, context, workflow, before, after)
        return entry
    # Fails OPEN on a missing old status. That is safe only because every
    # update hands this hook the old status of a fully loaded file: a file its
    # type cannot load is refused before any hook (ADR-0042 8a), never given
    # a context without one (#1311 round 2 did, and `open -> done` landed).
    # tests/test_unloadable_file_is_never_written.py pins it.
    if not old_status or not new_status or old_status == new_status:
        return entry

    # A task already complete by its children can record that fact explicitly.
    # Keep this out of TASK_WORKFLOW: plugin types also fall back to that table.
    if entry.entry_type == "task" and old_status == "open" and new_status == "done":
        completion = TaskService(context["config"], context["db"]).derived_for(
            context["kb_name"], entry.id
        )["completion"]
        if completion.get("complete") is True and completion.get("basis") == "children":
            return entry

    _judge_status_edge(entry, context, workflow, old_status, new_status)
    return entry


def _judge_status_edge(
    entry: Entry, context: dict, workflow: dict, old_status: str, new_status: str
) -> None:
    """Refuse one status edge ``old_status`` -> ``new_status`` that ``workflow``
    does not allow, through ``validate_status_change`` (the one judge)."""
    from ..models.task import validate_status_change

    # The reason field carries through frontmatter as `status_reason`; an
    # absent attribute is treated as empty string.
    status_reason = getattr(entry, "status_reason", "") or ""

    ok, err = validate_status_change(
        workflow,
        old_status=old_status,
        new_status=new_status,
        status_reason=status_reason,
        user_role="write",
    )
    if not ok:
        # Under strict mode, preserve the task-specific guidance suffix
        # (empirically helpful in conductor logs). Under relaxed mode,
        # the validator's message is already specific to the rejection
        # cause (missing reason, status not in states); don't pile on.
        if workflow.get("enforce_transitions", True):
            # Strip the "Cannot move from..." prefix from validate_status_change
            # so we can substitute the task-specific one.
            allowed_msg = (
                err.split("Allowed next:", 1)[-1].strip() if "Allowed next:" in err else ""
            )
            refusal = ValidationError(
                f"Cannot move task from '{old_status}' to '{new_status}'. "
                f"Allowed next: {allowed_msg} "
                f"Tasks follow open → claimed → in_progress → done/failed/blocked/review; "
                f"walk through the intermediate states rather than skipping "
                f"(or use 'cancelled' to retire an obsolete task from any unfinished state)."
            )
            if (
                entry.entry_type == "task"
                and new_status == "open"
                and old_status in {"in_progress", "blocked"}
            ):
                refusal.suggestion = (
                    "Use `pyrite task reset` to release a stale claim with an audit trail."
                )
            raise refusal
        raise ValidationError(err)


def register_task_hooks(runner: HookRunner) -> None:
    """Register the task-system core hooks on a HookRunner.

    Called by KBService at construction time. Keeping the registration
    explicit (rather than auto-registering at module import) means tests can
    build a clean HookRunner and opt into task hooks deliberately, and the
    next-extracted service has a worked example to follow.
    """
    runner.register_core_hook("before_save", _task_validate_transition)
    # No after_save hook: a parent's completion is derived at read time
    # (derive_completion), never written into the parent's file (ADR-0042
    # decision 4). tests/test_after_save_hooks_write_no_other_entry.py fails
    # if any after_save hook writes another entry.
