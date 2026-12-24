"""Task entry type and workflow definitions."""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar

from .core_types import NoteEntry
from .protocols import Assignable, Parentable, Prioritizable, Statusable, Temporal

logger = logging.getLogger(__name__)

# Frontmatter keys TaskEntry knows how to round-trip explicitly (base Entry
# fields + task-specific fields below). Anything else present in a task
# file's frontmatter — e.g. the `parked_awaiting:` convention used by the
# conductor/dispatch pipeline, which is not (and should not have to be) a
# schema field — is preserved via `metadata` instead of silently dropped on
# load/save. Mirrors the same pattern already used by GenericEntry for
# kb.yaml custom types (see models/generic.py::_KNOWN_KEYS); TaskEntry is a
# core type with its own dataclass, so it needs its own copy of the pattern.
# See: issue-pyrite-task-update-strips-non-schema-frontmatter-fields-silently-unparks-monitors
_TASK_KNOWN_KEYS = {
    "id",
    "title",
    "type",
    "body",
    "summary",
    "tags",
    "aliases",
    "sources",
    "links",
    "provenance",
    "metadata",
    "created_at",
    "updated_at",
    "_schema_version",
    "file_path",
    "importance",
    "lifecycle",
    "status",
    "status_reason",
    "parked_awaiting",
    "park_kind",
    "retest_after",
    "assignee",
    "parent",
    "parent_task",
    "dependencies",
    "evidence",
    "priority",
    "due_date",
    "date",
    "start_date",
    "end_date",
    "assigned_at",
    "agent_context",
    "status_change_log",
}

TASK_STATUSES = (
    "open",
    "claimed",
    "in_progress",
    "blocked",
    "review",
    "done",
    "failed",
    "cancelled",
)
TASK_PRIORITIES = tuple(range(1, 11))  # 1-10
DEFAULT_TASK_PRIORITY = 5

#: The words a task's `priority` is sometimes written in (the backlog's scale,
#: or a KB schema that retyped the field, #554), on the task's 1-10 scale:
#: higher is more urgent, `medium` is the default.
TASK_PRIORITY_WORDS = {"low": 3, "medium": 5, "high": 7, "critical": 9}


def _whole_number(value: Any) -> int | None:
    """``value`` as an int when it is a whole number (`7`, `'7'`, `7.0`,
    `'7.0'`), else None. A bool is not a number here."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    try:
        return int(text)
    except ValueError:
        pass
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if number.is_integer() else None


def coerce_task_priority(value: Any, entry_id: str = "") -> int:
    """A task's ``priority`` as the integer the task model and services use.

    The one reading of the field, for the file (``TaskEntry.from_frontmatter``)
    and for an index row written before this reading existed
    (``TaskService.list_tasks``). One task's bad value must never fail a
    listing of all of them (#554): a priority word is read on the 1-10 scale,
    anything else that is not an integer falls back to the default, and both
    log a warning naming the task. An integer outside 1-10 is kept as it is;
    ``qa validate`` reports it, and every other non-integer, naming the file.
    """
    if value is None or value == "":
        return DEFAULT_TASK_PRIORITY
    number = _whole_number(value)
    if number is not None:
        return number
    word = TASK_PRIORITY_WORDS.get(str(value).strip().lower())
    if word is not None:
        logger.warning(
            "task %r: priority %r is a word; read as %d (1-10, higher is more urgent)",
            entry_id,
            value,
            word,
        )
        return word
    logger.warning(
        "task %r: priority %r is not an integer from 1 to 10; read as %d",
        entry_id,
        value,
        DEFAULT_TASK_PRIORITY,
    )
    return DEFAULT_TASK_PRIORITY


def task_priority_problem(value: Any) -> str | None:
    """Why a task file's ``priority`` value is not an integer 1-10, or None.

    ``None`` for a missing key (the default applies) and for a whole number
    in range, however written (``7``, ``'7'``, ``7.0``).
    """
    if value is None:
        return None
    number = _whole_number(value)
    if number is None:
        return "is not an integer"
    if number not in TASK_PRIORITIES:
        return "is out of range"
    return None


# Terminal states that mean "resolved, no further work expected" — both for
# parent rollup and dependency unblocking. `failed` is intentionally excluded:
# a failed task is not resolved (it can be reopened), so it should not roll up a
# parent or unblock dependents.
TASK_RESOLVED_STATUSES = ("done", "cancelled")

#: The task type's metadata as `resolve_type_metadata` reads it: what ends a
#: task's live work is what resolves it (one definition; #934). ``fields``
#: is what `KBSchema.type_fields` declares for a task, spelled as
#: `CORE_TYPES` spells a field: a task's `priority` is a number, so every
#: reader of the index returns it as one (#1503, decision (a) of 2026-11-17).
#: No default is declared, so a create adds nothing to the file.
TASK_TYPE_METADATA: dict[str, Any] = {
    "settled_statuses": list(TASK_RESOLVED_STATUSES),
    "fields": {"priority": "int"},
}

# =========================================================================
# Workflow
# =========================================================================

TASK_WORKFLOW = {
    "states": [
        "open",
        "claimed",
        "in_progress",
        "blocked",
        "review",
        "done",
        "failed",
        "cancelled",
    ],
    "initial": "open",
    "field": "status",
    "transitions": [
        {
            "from": "open",
            "to": "claimed",
            "requires": "write",
            "description": "Claim a task for work",
        },
        {
            "from": "claimed",
            "to": "in_progress",
            "requires": "write",
            "description": "Start working on the task",
        },
        {
            "from": "in_progress",
            "to": "blocked",
            "requires": "write",
            "description": "Mark task as blocked",
        },
        {
            "from": "in_progress",
            "to": "review",
            "requires": "write",
            "description": "Submit task for review",
        },
        {
            "from": "in_progress",
            "to": "done",
            "requires": "write",
            "description": "Mark task as done",
        },
        {
            "from": "in_progress",
            "to": "failed",
            "requires": "write",
            "description": "Mark task as failed",
        },
        {
            "from": "blocked",
            "to": "in_progress",
            "requires": "write",
            "description": "Resume blocked task",
        },
        {
            "from": "review",
            "to": "done",
            "requires": "write",
            "description": "Approve and complete task",
        },
        {
            "from": "review",
            "to": "in_progress",
            "requires": "write",
            "description": "Send task back for more work",
        },
        {
            "from": "failed",
            "to": "open",
            "requires": "write",
            "requires_reason": True,
            "description": "Reopen a failed task",
        },
        # Cancel an obsolete task from any non-terminal state. Closes in one
        # call and reads honestly: no work was claimed or performed.
        {
            "from": "open",
            "to": "cancelled",
            "requires": "write",
            "description": "Cancel an obsolete, never-worked task",
        },
        {
            "from": "claimed",
            "to": "cancelled",
            "requires": "write",
            "description": "Cancel a claimed but obsolete task",
        },
        {
            "from": "in_progress",
            "to": "cancelled",
            "requires": "write",
            "description": "Cancel a task recognized as obsolete mid-work",
        },
        {
            "from": "blocked",
            "to": "cancelled",
            "requires": "write",
            "description": "Cancel a blocked, no-longer-needed task",
        },
        {
            "from": "review",
            "to": "cancelled",
            "requires": "write",
            "description": "Cancel a task in review that's no longer needed",
        },
        # Privileged stale-claim recovery: release a claim back to open when a
        # worker crashed/aged out. Requires a reason for the audit trail. This
        # is the conductor/operator path (see TaskService.reset_task), not a
        # normal worker transition.
        {
            "from": "in_progress",
            "to": "open",
            "requires": "write",
            "requires_reason": True,
            "description": "Reset a stale in_progress claim back to open",
        },
        {
            "from": "blocked",
            "to": "open",
            "requires": "write",
            "requires_reason": True,
            "description": "Reset a stale blocked claim back to open",
        },
    ],
}


def get_allowed_transitions(workflow: dict, current_state: str, user_role: str = "") -> list[dict]:
    """Get allowed transitions from the current state for the given role."""
    allowed = []
    for t in workflow["transitions"]:
        if t["from"] != current_state:
            continue
        required = t.get("requires", "")
        if not required:
            allowed.append(t)
        elif required == "write" and user_role in ("write", "reviewer", "admin"):
            allowed.append(t)
        elif required == "reviewer" and user_role in ("reviewer", "admin"):
            allowed.append(t)
        elif required == "admin" and user_role == "admin":
            allowed.append(t)
    return allowed


def can_transition(
    workflow: dict, current_state: str, target_state: str, user_role: str = ""
) -> bool:
    """Check if a specific transition is allowed."""
    for t in get_allowed_transitions(workflow, current_state, user_role):
        if t["to"] == target_state:
            return True
    return False


def requires_reason(workflow: dict, current_state: str, target_state: str) -> bool:
    """Check if a transition requires a reason."""
    for t in workflow["transitions"]:
        if t["from"] == current_state and t["to"] == target_state:
            return t.get("requires_reason", False)
    return False


def resolve_workflow_for_type(entry_type: str, kb_schema: Any) -> dict:
    """Return the workflow dict that should govern transitions for entries
    of ``entry_type``.

    The locked design (Tier A r1175, Reading C):

      - For the core ``task`` type or any type whose TypeSchema does not
        carry a ``state_machine`` block: return ``TASK_WORKFLOW``
        (preserves all existing behavior).
      - For a type whose TypeSchema carries a ``state_machine`` dict
        (e.g. a plugin's ``sw_ticket`` that opts into relaxed mode):
        return that dict. Plugin can override ``enforce_transitions``,
        ``require_reason_on_transition``, ``states``, ``transitions``
        independently.

    Args:
        entry_type: The entry's type name (e.g. ``"task"``, ``"sw_ticket"``).
        kb_schema: The KB's ``KBSchema`` instance, or None if unavailable.

    Returns:
        A workflow dict in the same shape as ``TASK_WORKFLOW``.
    """
    if kb_schema is None:
        return TASK_WORKFLOW
    get_type_schema = getattr(kb_schema, "get_type_schema", None)
    if get_type_schema is None:
        return TASK_WORKFLOW
    type_schema = get_type_schema(entry_type)
    if type_schema is None:
        return TASK_WORKFLOW
    state_machine = getattr(type_schema, "state_machine", None)
    if state_machine:
        return state_machine
    return TASK_WORKFLOW


def status_walk(workflow: dict, from_status: str, to_status: str) -> list[str] | None:
    """The shortest path of states from ``from_status`` to ``to_status``.

    ``[from_status, ..., to_status]``, or None when the workflow has no path.
    A strict workflow's edges are its declared transitions (for the write
    role); a relaxed one's are any move to a declared state, so its walk is
    the direct edge. Structure only: a reason an edge requires is not judged
    here. The walk is an input to ``validate_status_change``, which judges
    every edge of it on the write (``_task_validate_transition``); computing
    a path never permits one. Ties go to the table's order.
    """
    if from_status == to_status:
        return [from_status]
    if workflow.get("enforce_transitions", True):

        def nexts(state: str) -> list[str]:
            return [t["to"] for t in get_allowed_transitions(workflow, state, "write")]
    else:
        states = list(workflow.get("states", []))

        def nexts(state: str) -> list[str]:
            return [s for s in states if s != state]

    previous: dict[str, str] = {}
    frontier = [from_status]
    seen = {from_status}
    while frontier:
        following: list[str] = []
        for state in frontier:
            for nxt in nexts(state):
                if nxt in seen:
                    continue
                seen.add(nxt)
                previous[nxt] = state
                if nxt == to_status:
                    path = [nxt]
                    while path[-1] != from_status:
                        path.append(previous[path[-1]])
                    return path[::-1]
                following.append(nxt)
        frontier = following
    return None


def validate_status_change(
    workflow: dict,
    old_status: str,
    new_status: str,
    status_reason: str = "",
    user_role: str = "write",
) -> tuple[bool, str]:
    """Validate a status transition under either the strict or relaxed regime.

    Dispatches based on the workflow's ``enforce_transitions`` flag (Tier A
    r1175 per-entity-type relaxed-mode design):

      - **strict** (``enforce_transitions=True``, default): the transition
        must appear in the workflow's ``transitions`` table. Reason is
        only required when the matching transition declares
        ``requires_reason: True`` (matches pre-existing behavior).
      - **relaxed** (``enforce_transitions=False``): any ``new_status``
        that's a member of ``workflow["states"]`` is accepted, IFF
        ``status_reason`` is non-empty (when
        ``require_reason_on_transition=True``; the one exception is
        ``open → claimed``, which never needs a reason). Loosens transitions but NOT state membership — typos in
        status still fail, which keeps the index queryable.

    The atomic ``open→claimed`` invariant lives at the repo/db
    compare-and-swap layer, not here. This function never blocks
    ``open→claimed`` under either mode (strict has it declared; relaxed
    accepts it as a member of ``states`` with reason).

    Args:
        workflow: Workflow dict (see ``TASK_WORKFLOW`` for shape). May
            carry ``enforce_transitions`` and
            ``require_reason_on_transition`` keys; defaults preserve
            back-compat (strict, reason optional).
        old_status: Current task status.
        new_status: Target status.
        status_reason: Free-string reason for the transition (v1; entry-ref
            shape is a future enrichment per ticket design).
        user_role: Role of the caller; only consulted in strict mode.

    Returns:
        ``(ok, error_message)``. ``ok=True`` with empty message on
        success; ``ok=False`` with a one-line human-readable message
        otherwise.
    """
    enforce = workflow.get("enforce_transitions", True)
    require_reason = workflow.get("require_reason_on_transition", False)

    if enforce:
        # Strict path: existing behavior. Transition must be in the
        # declared table; reason is required only for transitions that
        # opt in via `requires_reason: True`.
        if not can_transition(workflow, old_status, new_status, user_role):
            allowed = [t["to"] for t in get_allowed_transitions(workflow, old_status, user_role)]
            allowed_msg = ", ".join(allowed) if allowed else "(none — terminal state)"
            return (
                False,
                f"Cannot move from '{old_status}' to '{new_status}'. Allowed next: {allowed_msg}.",
            )
        if requires_reason(workflow, old_status, new_status) and not status_reason.strip():
            return (
                False,
                f"Transition '{old_status}' → '{new_status}' requires a reason "
                f"(set --reason / status_reason).",
            )
        return True, ""

    # Relaxed path: any member of `states` accepted, with reason gating.
    states = workflow.get("states", [])
    if new_status not in states:
        return (
            False,
            f"Status '{new_status}' is not in the declared state set "
            f"({', '.join(states) or '(empty)'}). Relaxed mode loosens "
            f"transitions, not state membership — check for typos.",
        )
    # `open -> claimed` is exempt from the reason rule (maintainer decision on
    # #1709): `task claim` passes no reason, and a claim keeps working in a
    # relaxed reasons-required KB as it did before a declared machine applied.
    claim_edge = old_status == "open" and new_status == "claimed"
    if require_reason and not claim_edge and not status_reason.strip():
        return (
            False,
            f"Relaxed-mode transition '{old_status}' → '{new_status}' "
            f"requires a non-empty status_reason (set --reason).",
        )
    return True, ""


# =========================================================================
# KB Preset
# =========================================================================

TASK_KB_PRESET: dict[str, Any] = {
    "name": "task-board",
    "description": "Agent-oriented task tracking with workflow state machine",
    "types": {
        "task": {
            "description": "Agent-oriented task with workflow state machine",
            "required": ["title"],
            "optional": [
                "status",
                "assignee",
                "parent",
                "dependencies",
                "evidence",
                "priority",
                "due_date",
                "agent_context",
            ],
            "subdirectory": "tasks/",
        },
    },
    "policies": {
        "enforce_workflow": True,
    },
    "validation": {
        "enforce": True,
        "rules": [
            {
                "field": "status",
                "enum": list(TASK_STATUSES),
            },
            {"field": "priority", "range": [1, 10]},
        ],
    },
    "directories": ["tasks"],
}


# =========================================================================
# Entry type
# =========================================================================


@dataclass
class TaskEntry(Assignable, Temporal, Statusable, Prioritizable, Parentable, NoteEntry):
    """Agent-oriented task with workflow state machine."""

    status: str = "open"  # overrides Statusable default
    status_reason: str = ""  # Free-string reason for the current status (Tier A r1175)
    # Why a task is parked (the conductor's parked-monitor convention; the
    # human worklist board groups by it). A declared field since #1025: a
    # read spells only a declared field at the top level, and
    # `TaskService.list_tasks` and the web UI read it there.
    parked_awaiting: str = ""
    # The rest of a park (#1688): who must act (`person` keeps it from agents;
    # absent or `external` gives it back on its date) and the date it is
    # rechecked. Declared fields, kept as written: `retest_after` may be a
    # YAML date, a quoted date or anything a hand edit left, and is never
    # rewritten on load. `task_queue.parked_state` is the one reading of the
    # three; `task park` / `task unpark` write and remove them.
    park_kind: str = ""
    retest_after: Any = ""
    parent: str = ""  # overrides Parentable default
    dependencies: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    priority: int = 5  # overrides Prioritizable default
    agent_context: dict[str, Any] = field(default_factory=dict)
    # Structured audit trail of status transitions: each entry is
    # {date, from, to, by, comment}. Appended on status change when a comment
    # is supplied, so the *why* of a transition lives with the task rather than
    # only in git history.
    status_change_log: list[dict[str, Any]] = field(default_factory=list)
    # The nested value of a key the source spells twice (`rank: 1` and
    # `metadata: {rank: 2}`): read at the top level, kept here, written back
    # under `metadata:` so a save loses nothing (#1001, decision 4).
    _shadowed_nested: dict[str, Any] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    # A non-mapping value read from the file, kept outside the modeled bag.
    _raw_metadata: Any = field(default=None, init=False, repr=False, compare=False)

    #: Written by TaskService (claim, checkpoint, transitions), never by a
    #: caller's field update: the audit trail must say what really happened.
    managed_fields: ClassVar[frozenset[str]] = frozenset(
        {"status_change_log", "evidence", "agent_context", "assigned_at"}
    )
    #: ADR-0055 3a.1: the bookkeeping a task's automation writes, and the
    #: checkpoint section its body gains (`checkpoints`, a writer name). Not
    #: `assigned_at`: it is part of the claim and stays in the file
    #: (recorded decision 11).
    meta_field_defaults: ClassVar[frozenset[str]] = NoteEntry.meta_field_defaults | frozenset(
        {"status_change_log", "agent_context", "evidence", "checkpoints"}
    )

    @property
    def entry_type(self) -> str:
        return "task"

    def to_frontmatter(self) -> dict[str, Any]:
        meta = super().to_frontmatter()
        meta["type"] = "task"
        meta["status"] = self.status
        if self.status_reason:
            meta["status_reason"] = self.status_reason
        if self.parked_awaiting:
            meta["parked_awaiting"] = self.parked_awaiting
        if self.park_kind:
            meta["park_kind"] = self.park_kind
        if self.retest_after not in ("", None):
            meta["retest_after"] = self.retest_after
        if self.assignee:
            meta["assignee"] = self.assignee
        if self.assigned_at:
            meta["assigned_at"] = self.assigned_at
        if self.parent:
            meta["parent"] = self.parent
        if self.dependencies:
            meta["dependencies"] = self.dependencies
        if self.evidence:
            meta["evidence"] = self.evidence
        meta["priority"] = self.priority
        if self.date:
            meta["date"] = self.date
        if self.start_date:
            meta["start_date"] = self.start_date
        if self.end_date:
            meta["end_date"] = self.end_date
        if self.due_date:
            meta["due_date"] = self.due_date
        if self.agent_context:
            meta["agent_context"] = self.agent_context
        if self.status_change_log:
            meta["status_change_log"] = self.status_change_log
        # Round-trip any unrecognized frontmatter keys (e.g. parked_awaiting)
        # collected into self.metadata at load time. Promoted to top-level
        # keys — not left nested under a `metadata:` block — so the on-disk
        # shape matches what was written and what the conductor's dispatch
        # classifier greps for (`^parked_awaiting:` in the file body).
        # super().to_frontmatter() may have already emitted a nested
        # `metadata:` block (base Entry behavior); drop it once its contents
        # are promoted to top level to avoid writing the same data twice.
        for key, value in self.metadata.items():
            if key not in meta:
                meta[key] = value
        meta.pop("metadata", None)
        if self._shadowed_nested:
            # A key the source spelled twice: its nested value stays nested
            # beside the promoted top-level one (decision 4: lose nothing).
            meta["metadata"] = dict(self._shadowed_nested)
        elif self._raw_metadata is not None:
            meta["metadata"] = self._raw_metadata
        return meta

    @classmethod
    def from_frontmatter(cls, meta: dict[str, Any], body: str) -> "TaskEntry":
        kwargs = cls._base_kwargs(meta, body)
        # Accept both "parent" and legacy "parent_task"
        parent = meta.get("parent", "") or meta.get("parent_task", "")
        # Collect any top-level frontmatter keys this schema doesn't know
        # about into metadata, so a round-trip load->save doesn't drop them.
        # `metadata.k` is a second spelling of field `k` (Andon #994, decision
        # A), so on a collision the field's own name wins, as it does for a
        # declared field; the double spelling is reported by `index health`
        # and `qa validate`, and an update of that field is refused.
        raw_metadata = meta.get("metadata")
        explicit_metadata = raw_metadata if isinstance(raw_metadata, Mapping) else {}
        extra_metadata = {k: v for k, v in meta.items() if k not in _TASK_KNOWN_KEYS}
        kwargs["metadata"] = {**explicit_metadata, **extra_metadata}
        # The nested value of a key spelled twice is kept, so a save loses
        # nothing (#1001, decision 4); `to_frontmatter` writes it back nested.
        shadowed = {k: v for k, v in explicit_metadata.items() if k in extra_metadata}
        entry = cls(
            **kwargs,
            status=meta.get("status", "open"),
            status_reason=meta.get("status_reason", "") or "",
            parked_awaiting=meta.get("parked_awaiting", "") or "",
            park_kind=meta.get("park_kind", "") or "",
            retest_after=meta.get("retest_after", "") or "",
            assignee=meta.get("assignee", ""),
            assigned_at=meta.get("assigned_at", "") or "",
            parent=parent,
            dependencies=meta.get("dependencies", []) or [],
            evidence=meta.get("evidence", []) or [],
            priority=coerce_task_priority(meta.get("priority"), kwargs["id"]),
            date=meta.get("date", "") or "",
            start_date=meta.get("start_date", "") or "",
            end_date=meta.get("end_date", "") or "",
            due_date=meta.get("due_date", ""),
            agent_context=meta.get("agent_context", {}) or {},
            status_change_log=meta.get("status_change_log", []) or [],
        )
        entry._shadowed_nested = shadowed
        if not isinstance(raw_metadata, Mapping):
            entry._raw_metadata = raw_metadata
        return entry
