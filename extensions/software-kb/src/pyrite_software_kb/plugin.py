"""Software KB plugin — ADRs, design docs, standards, components, backlog, runbooks for pyrite."""

import logging
from collections.abc import Callable
from datetime import UTC
from typing import Any, ClassVar

from pyrite.arguments import SW_BACKLOG_GROUP_BY, SW_BACKLOG_SORT
from pyrite.exceptions import PyriteError, SchemaViolationError, public_text, refusal_fields
from pyrite.plugins.capabilities import Capability
from pyrite.plugins.identity import CALLER, PERSON_ARGUMENTS
from pyrite.plugins.scoping import kb_scope_clause
from pyrite.services.body_bounds import MARKER_SCHEMAS

from .adr_listing import adr_relations, adr_sort_key
from .entry_types import (
    ADR_SETTLED_STATUSES,
    BACKLOG_KINDS,
    BACKLOG_REVIEW_OUTCOMES,
    BACKLOG_SETTLED_STATUSES,
    DESIGN_DOC_SETTLED_STATUSES,
    MILESTONE_SETTLED_STATUSES,
    ADREntry,
    BacklogItemEntry,
    ComponentEntry,
    DesignDocEntry,
    DevelopmentConventionEntry,
    MilestoneEntry,
    ProgrammaticValidationEntry,
    RunbookEntry,
    StandardEntry,
    WorkLogEntry,
)
from .preset import SOFTWARE_KB_PRESET
from .validators import validate_software_kb
from .workflows import ADR_LIFECYCLE, BACKLOG_WORKFLOW

logger = logging.getLogger(__name__)
# Under `pyrite`, where configure_logging puts the handler: a record on this
# module's own logger would fall to the last-resort handler (#848).
_masked_log = logging.getLogger("pyrite.ext.software_kb")


def _safe_error(e: Exception) -> str:
    """The message an MCP tool handler may show for ``e``.

    ADR-0037 theme 2 round 2 (conductor cold read of 5d65caa7, item 1): a
    broad ``except Exception as e: ... str(e)`` catches a
    StorageError/PluginError/ConfigError (or a subclass that doesn't set its
    own) too, and those can carry server-side detail in str(e) -- a real
    path, a driver's own text. public_message, when set, is what every
    other transport already shows; the real detail still reaches the log.
    """
    return public_text(e, log=_masked_log)


def _saved_filename(kb, entry) -> str:
    from pyrite.storage.repository import KBRepository

    repo = KBRepository(kb)
    path = repo._resolve_file_path(entry, repo._infer_subdir(entry))
    return str(path.relative_to(kb.path))


def _normalize_review_date(value: Any) -> str:
    """Format a review date/timestamp (YAML string, date, or datetime) as text."""
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    return str(value)


def _review_record_from_file(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize one frontmatter review dict for `context-for-item` and `review-queue`."""
    date_val = _normalize_review_date(raw.get("date") or raw.get("created_at"))
    outcome = str(raw.get("outcome") or raw.get("result") or "")
    feedback_raw = raw.get("feedback")
    if feedback_raw is None:
        feedback_raw = raw.get("details")
    feedback = "" if feedback_raw is None else str(feedback_raw)
    return {
        "date": date_val,
        "reviewer": str(raw.get("reviewer") or ""),
        "outcome": outcome,
        "feedback": feedback,
        # Back-compat aliases for pre-0.27.1 consumers reading context-for-item.
        "result": outcome,
        "details": feedback or None,
        "created_at": date_val,
    }


def _review_dedup_key(raw: dict[str, Any]) -> tuple[str, str, str, str]:
    """Canonical identity tuple for idempotent legacy review export."""
    rec = _review_record_from_file(raw)
    return (rec["date"], rec["reviewer"], rec["outcome"], rec["feedback"])


def _item_reviews(
    db: Any,
    item_id: str,
    kb_name: str,
    meta: dict[str, Any],
) -> list[dict[str, Any]]:
    """Return review history for a backlog item (#2362, ADR-0029 amendment).

    File-backed frontmatter `reviews` (indexed into `entry.metadata`) are the
    primary source of truth. Any legacy rows in the SQLite `review` table whose
    dedup key is not yet in the file are merged in (labelled `source: "index"`)
    until 0.29 so items with mixed pre- and post-upgrade history keep their
    full trail and `rework_count` until `pyrite sw reviews export` runs. A
    failed DB read propagates so a damaged index never masquerades as empty
    history (#2293).
    """
    raw_file_reviews = meta.get("reviews")
    file_items: list[dict[str, Any]] = (
        [_review_record_from_file(r) for r in raw_file_reviews if isinstance(r, dict)]
        if isinstance(raw_file_reviews, list)
        else []
    )
    file_keys = {_review_dedup_key(r) for r in file_items}

    legacy_rows = db.get_reviews(item_id, kb_name)
    legacy_items: list[dict[str, Any]] = []
    # `get_reviews` returns newest first; present chronological order to match file append order.
    for r in reversed(legacy_rows):
        date_val = _normalize_review_date(r.get("created_at"))
        outcome = str(r.get("result") or "")
        details = r.get("details")
        feedback = "" if details is None else str(details)
        rec = {
            "date": date_val,
            "reviewer": str(r.get("reviewer") or ""),
            "outcome": outcome,
            "feedback": feedback,
            "result": outcome,
            "details": details,
            "created_at": date_val,
            "source": "index",
        }
        if _review_dedup_key(rec) not in file_keys:
            legacy_items.append(rec)
    return legacy_items + file_items


# Default page size for list-shaped sw_* surfaces (#233). These commands are
# advertised as orientation aids ("quick context lookups"), not exhaustive
# dumps, so the default should be sized for a reader skimming to decide what
# to look at next -- not for completeness. 50 matches kb_list_entries's own
# default (mcp_server.py:_kb_list_entries), the established convention for
# "browse with pagination" in this codebase; a caller that wants everything
# passes an explicit --limit/limit=None.
DEFAULT_LIST_LIMIT = 50


class SoftwareKBPlugin:
    """Software KB plugin for pyrite.

    Provides architecture decision records, design docs, coding standards,
    component documentation, backlog tracking, and runbooks.
    """

    name = "software_kb"
    # Tier A r1500 (Option B): declared plugin capabilities.
    capabilities: ClassVar[set[Capability]] = {
        Capability.SCHEMA,
        Capability.STORAGE,
        Capability.SURFACE,
        Capability.DOMAIN,
        Capability.CONTEXT,
    }

    def __init__(self):
        self.ctx = None

    def set_context(self, ctx) -> None:
        """Receive shared dependencies from the plugin infrastructure."""
        self.ctx = ctx

    def _get_db(self):
        """Get DB from injected context, falling back to self-bootstrap."""
        if self.ctx is not None:
            return self.ctx.db, False
        from pyrite.storage.database import PyriteDB

        return PyriteDB(self._get_config().settings.index_path), True

    def _get_config(self):
        """The server's config from the injected context; the process's own
        only when there is no context (the CLI). A handler never loads a
        config of its own: a KB resolved against another config than the
        server's loses the attributes config.yaml gives it (#952)."""
        if self.ctx is not None:
            return self.ctx.config
        from pyrite.config import load_config

        return load_config()

    def get_field_schemas(self) -> dict[str, dict[str, dict]]:
        """The preset's typed fields (#232).

        The same dicts ``SOFTWARE_KB_PRESET`` writes, so the hook and the
        template cannot drift. Core reads them through ``KBSchema.type_fields``
        by type name: a ``backlog_item`` gains ``kind``, ``status``,
        ``priority`` and ``effort``; a ``note`` does not.
        """
        import copy

        out: dict[str, dict[str, dict]] = {}
        for name, spec in SOFTWARE_KB_PRESET["types"].items():
            fields = spec.get("fields") if isinstance(spec, dict) else None
            if isinstance(fields, dict) and fields:
                out[name] = copy.deepcopy(fields)
        return out

    def get_entry_types(self) -> dict[str, type]:
        return {
            "adr": ADREntry,
            "design_doc": DesignDocEntry,
            "standard": StandardEntry,
            "programmatic_validation": ProgrammaticValidationEntry,
            "development_convention": DevelopmentConventionEntry,
            "component": ComponentEntry,
            "backlog_item": BacklogItemEntry,
            "runbook": RunbookEntry,
            "milestone": MilestoneEntry,
            "work_log": WorkLogEntry,
        }

    def get_kb_types(self) -> list[str]:
        return ["software"]

    def get_cli_commands(self) -> list[tuple[str, Any]]:
        from .cli import sw_app

        return [("sw", sw_app)]

    def get_mcp_tools(self, tier: str) -> dict[str, dict]:
        tools = {}

        if tier in ("read", "write", "admin"):
            tools["sw_adrs"] = {
                "description": "List Architecture Decision Records, filter by status. Check before making architectural changes.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                        "status": {
                            "type": "string",
                            "enum": ["proposed", "accepted", "deprecated", "superseded"],
                            "description": "Filter by ADR status",
                        },
                        "limit": {
                            "type": "integer",
                            "description": (
                                "Max ADRs to return (default 50). Pass null for the full, "
                                "unbounded list."
                            ),
                        },
                        "offset": {
                            "type": "integer",
                            "description": "Skip this many ADRs before returning (default 0).",
                        },
                    },
                    "required": [],
                },
                "handler": self._mcp_adrs,
            }
            tools["sw_component"] = {
                "description": "Find component documentation by code path or name",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                        "path": {"type": "string", "description": "Code path to search for"},
                        "name": {"type": "string", "description": "Component name to search for"},
                        "limit": {
                            "type": "integer",
                            "description": (
                                "Max components to return (default 50). Pass null for the "
                                "full, unbounded list."
                            ),
                        },
                        "offset": {
                            "type": "integer",
                            "description": "Skip this many components before returning (default 0).",
                        },
                    },
                    "required": [],
                },
                "handler": self._mcp_component,
            }
            tools["sw_standards"] = {
                "description": "List all standards (includes standard, programmatic_validation, and development_convention types). Check before writing code.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                        "category": {
                            "type": "string",
                            "enum": [
                                "coding",
                                "testing",
                                "api",
                                "git",
                                "documentation",
                                "security",
                                "deployment",
                            ],
                            "description": "Filter by category",
                        },
                        "limit": {
                            "type": "integer",
                            "description": (
                                "Max standards to return (default 50). Pass null for the full, "
                                "unbounded list."
                            ),
                        },
                        "offset": {
                            "type": "integer",
                            "description": "Skip this many standards before returning (default 0).",
                        },
                    },
                    "required": [],
                },
                "handler": self._mcp_standards,
            }
            tools["sw_validations"] = {
                "description": "List programmatic validations (automated checks). These define verifiable pass/fail criteria.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                        "category": {
                            "type": "string",
                            "enum": [
                                "coding",
                                "testing",
                                "api",
                                "git",
                                "documentation",
                                "security",
                                "deployment",
                            ],
                            "description": "Filter by category",
                        },
                    },
                    "required": [],
                },
                "handler": self._mcp_validations,
            }
            tools["sw_conventions"] = {
                "description": "List development conventions (judgment-based guidance). These are carried as context during work.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                        "category": {
                            "type": "string",
                            "enum": [
                                "coding",
                                "testing",
                                "api",
                                "git",
                                "documentation",
                                "security",
                                "deployment",
                            ],
                            "description": "Filter by category",
                        },
                    },
                    "required": [],
                },
                "handler": self._mcp_conventions,
            }
            tools["sw_milestones"] = {
                "description": "List milestones with completion stats from linked backlog items",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                        "status": {
                            "type": "string",
                            "enum": ["open", "closed"],
                            "description": "Filter by milestone status",
                        },
                    },
                    "required": [],
                },
                "handler": self._mcp_milestones,
            }
            tools["sw_board"] = {
                "description": "View kanban board with backlog items grouped into lanes by status",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                        "limit": {
                            "type": "integer",
                            "description": (
                                "Max items to embed per lane (default 50; lane `count` is "
                                "always the true total). Pass null for every item in every lane."
                            ),
                        },
                    },
                    "required": [],
                },
                "handler": self._mcp_board,
            }
            tools["sw_review_queue"] = {
                "description": "View items in review status, sorted by wait time. Shows WIP limit info.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                    },
                    "required": [],
                },
                "handler": self._mcp_review_queue,
            }
            tools["sw_context_for_item"] = {
                "description": (
                    "Assemble full context bundle for a backlog item: direct and component-linked "
                    "ADRs (labelled with via: <component>), components, validations, conventions, "
                    "milestones, reviews, structured work logs (date, decisions, rejected, "
                    "open_questions), and dependencies; shortened previews include body_truncated "
                    "and body_length"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "item_id": {"type": "string", "description": "Backlog item ID"},
                        "kb_name": {"type": "string", "description": "KB name"},
                    },
                    "required": ["item_id", "kb_name"],
                },
                "locates_entry": {"id_args": ["item_id"], "entry_type": "backlog_item"},
                "handler": self._mcp_context_for_item,
            }
            tools["sw_pull_next"] = {
                "description": "Recommend next work item based on priority and WIP limits",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                    },
                    "required": [],
                },
                "handler": self._mcp_pull_next,
            }
            tools["sw_backlog"] = {
                "description": "List backlog items (features, bugs, tech debt), filter by status/priority/kind/epic, sort by rank/priority/created",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                        "status": {
                            "type": "string",
                            "enum": [
                                "proposed",
                                "accepted",
                                "in_progress",
                                "review",
                                "done",
                                "wont_do",
                            ],
                            "description": "Filter by status",
                        },
                        "priority": {
                            "type": "string",
                            "enum": ["critical", "high", "medium", "low"],
                            "description": "Filter by priority",
                        },
                        "kind": {
                            "type": "string",
                            "enum": list(BACKLOG_KINDS),
                            "description": "Filter by kind",
                        },
                        "epic": {
                            "type": "string",
                            "description": "Filter to subtasks of this epic ID",
                        },
                        "sort": {
                            "type": "string",
                            **SW_BACKLOG_SORT.json_schema("mcp"),
                            "description": "Sort order (default: priority)",
                        },
                        "group_by": {
                            "type": "string",
                            **SW_BACKLOG_GROUP_BY.json_schema("mcp"),
                            "description": "Group results by epic",
                        },
                        "limit": {
                            "type": "integer",
                            "description": (
                                "Max items to return (default 50). Pass null for the full, "
                                "unbounded list. Ignored when group_by=epic (groups are "
                                "always complete)."
                            ),
                        },
                        "offset": {
                            "type": "integer",
                            "description": "Skip this many items before returning (default 0)",
                        },
                    },
                    "required": [],
                },
                "handler": self._mcp_backlog,
            }
            tools["sw_epics"] = {
                "description": "List epics with subtask progress rollup (done/total/pct)",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                        "status": {
                            "type": "string",
                            "enum": [
                                "proposed",
                                "planned",
                                "accepted",
                                "in_progress",
                                "done",
                            ],
                            "description": "Filter by epic status",
                        },
                    },
                    "required": [],
                },
                "handler": self._mcp_epics,
            }
            tools["sw_epic_detail"] = {
                "description": "Show an epic's subtasks grouped by status with progress",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "epic_id": {"type": "string", "description": "Epic ID"},
                        "kb_name": {"type": "string", "description": "KB name"},
                    },
                    "required": ["epic_id", "kb_name"],
                },
                "locates_entry": {"id_args": ["epic_id"], "entry_type": "backlog_item"},
                "handler": self._mcp_epic_detail,
            }
            tools["sw_check_ready"] = {
                "description": "Check Definition of Ready for a backlog item without claiming it. Returns gate criteria with pass/fail status.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "item_id": {"type": "string", "description": "Backlog item ID"},
                        "kb_name": {"type": "string", "description": "KB name"},
                    },
                    "required": ["item_id", "kb_name"],
                },
                "locates_entry": {"id_args": ["item_id"], "entry_type": "backlog_item"},
                "handler": self._mcp_check_ready,
            }
            tools["sw_refine"] = {
                "description": "Scan backlog for DoR readiness gaps, sorted by priority. Returns items with gate results.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name"},
                        "status": {
                            "type": "string",
                            "enum": ["proposed", "accepted"],
                            "description": "Filter by status (default: both proposed and accepted)",
                        },
                    },
                    "required": ["kb_name"],
                },
                "handler": self._mcp_refine,
            }

        if tier in ("write", "admin"):
            tools["sw_prioritize"] = {
                "description": "Set explicit rank ordering for backlog items within their priority band",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        **MARKER_SCHEMAS,
                        "kb_name": {"type": "string", "description": "KB name"},
                        "item_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Ordered list of item IDs (highest priority first), assigned ranks 100, 200, 300, ...",
                        },
                        "item_id": {
                            "type": "string",
                            "description": "Single item to reposition (use with after/before)",
                        },
                        "after": {
                            "type": "string",
                            "description": "Place item after this item ID",
                        },
                        "before": {
                            "type": "string",
                            "description": "Place item before this item ID",
                        },
                    },
                    "required": ["kb_name"],
                },
                "locates_entry": {
                    "id_args": ["item_ids", "item_id", "after", "before"],
                    "entry_type": "backlog_item",
                },
                "handler": self._mcp_prioritize,
            }
            tools["sw_create_adr"] = {
                "description": "Create a new ADR with auto-numbered ID and structured body",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        **MARKER_SCHEMAS,
                        "kb_name": {"type": "string", "description": "KB name"},
                        "title": {"type": "string", "description": "ADR title"},
                        "tags": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Tags for the ADR",
                        },
                        "body": {
                            "type": "string",
                            "description": "Full ADR body (under the generated heading)",
                        },
                        "context": {"type": "string", "description": "Context section"},
                        "decision": {"type": "string", "description": "Decision section"},
                        "consequences": {"type": "string", "description": "Consequences section"},
                        "status": {
                            "type": "string",
                            "enum": ["proposed", "accepted"],
                            "description": "Initial status (default: proposed)",
                        },
                        "deciders": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "List of deciders",
                        },
                    },
                    "required": ["title"],
                },
                "handler": self._mcp_create_adr,
                "default_kb": self._default_adr_kb,
            }
            tools["sw_claim"] = {
                "description": "Claim a backlog item: transition to in_progress and set assignee (atomic CAS)",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        **MARKER_SCHEMAS,
                        "item_id": {"type": "string", "description": "Backlog item ID"},
                        "kb_name": {"type": "string", "description": "KB name"},
                        "assignee": {
                            "type": "string",
                            "description": "Who is claiming the item: the signed-in user over a session (leave it out; any other value is refused); required with no signed-in user",
                        },
                    },
                    "required": ["item_id", "kb_name"],
                },
                "locates_entry": {"id_args": ["item_id"], "entry_type": "backlog_item"},
                "handler": self._mcp_claim,
                PERSON_ARGUMENTS: {"assignee": CALLER},
            }
            tools["sw_review"] = {
                "description": "Record review outcome for a backlog item in review status",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        **MARKER_SCHEMAS,
                        "item_id": {"type": "string", "description": "Backlog item ID"},
                        "kb_name": {"type": "string", "description": "KB name"},
                        "outcome": {
                            "type": "string",
                            "enum": ["approved", "changes_requested"],
                            "description": "Review outcome",
                        },
                        "feedback": {"type": "string", "description": "Review notes/feedback"},
                        "reviewer": {
                            "type": "string",
                            "description": "Who is reviewing: the signed-in user over a session (leave it out; any other value is refused); required with no signed-in user",
                        },
                    },
                    "required": ["item_id", "kb_name", "outcome"],
                },
                "locates_entry": {"id_args": ["item_id"], "entry_type": "backlog_item"},
                "handler": self._mcp_review,
                PERSON_ARGUMENTS: {"reviewer": CALLER},
            }
            tools["sw_submit"] = {
                "description": "Submit an in-progress item for review",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        **MARKER_SCHEMAS,
                        "item_id": {"type": "string", "description": "Backlog item ID"},
                        "kb_name": {"type": "string", "description": "KB name"},
                    },
                    "required": ["item_id", "kb_name"],
                },
                "locates_entry": {"id_args": ["item_id"], "entry_type": "backlog_item"},
                "handler": self._mcp_submit,
            }
            tools["sw_create_backlog_item"] = {
                "description": "Create a new backlog item (feature, bug, tech debt). Persists the entry to the KB.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        **MARKER_SCHEMAS,
                        "kb_name": {"type": "string", "description": "KB name"},
                        "title": {"type": "string", "description": "Item title"},
                        "kind": {
                            "type": "string",
                            "enum": list(BACKLOG_KINDS),
                            "description": "Item kind",
                        },
                        "priority": {
                            "type": "string",
                            "enum": ["critical", "high", "medium", "low"],
                            "description": "Priority level",
                        },
                        "body": {"type": "string", "description": "Item description"},
                        "effort": {
                            "type": "string",
                            "enum": ["XS", "S", "M", "L", "XL"],
                            "description": "Effort estimate",
                        },
                        "tags": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Tags for categorization",
                        },
                    },
                    "required": ["title", "kind", "kb_name"],
                },
                "handler": self._mcp_create_backlog_item,
            }
            tools["sw_transition"] = {
                "description": "Transition a backlog item to a new status (validates workflow rules)",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        **MARKER_SCHEMAS,
                        "item_id": {"type": "string", "description": "Backlog item ID"},
                        "kb_name": {"type": "string", "description": "KB name"},
                        "to_status": {"type": "string", "description": "Target status"},
                        "reason": {
                            "type": "string",
                            "description": "Required for some transitions (wont_do, reopen, rework)",
                        },
                    },
                    "required": ["item_id", "kb_name", "to_status"],
                },
                "locates_entry": {"id_args": ["item_id"], "entry_type": "backlog_item"},
                "handler": self._mcp_transition,
            }
            tools["sw_log"] = {
                "description": "Log a work session for a backlog item: decisions, rejected approaches, open questions",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        **MARKER_SCHEMAS,
                        "item_id": {
                            "type": "string",
                            "description": "Backlog item ID this session is for",
                        },
                        "kb_name": {"type": "string", "description": "KB name"},
                        "summary": {
                            "type": "string",
                            "description": "Session summary (becomes the entry body)",
                        },
                        "decisions": {
                            "type": "string",
                            "description": "Design choices made and rationale",
                        },
                        "rejected": {
                            "type": "string",
                            "description": "Approaches tried and abandoned",
                        },
                        "open_questions": {
                            "type": "string",
                            "description": "Unresolved issues for next session",
                        },
                    },
                    "required": ["item_id", "kb_name", "summary"],
                },
                "locates_entry": {"id_args": ["item_id"], "entry_type": "backlog_item"},
                "handler": self._mcp_log,
            }

        return tools

    def get_relationship_types(self) -> dict[str, dict]:
        return {
            "affects": {
                "source_types": ["backlog_item"],
                "target_types": ["component"],
                "inverse": "affected_by",
                "description": "Backlog item affects a component",
            },
            "affected_by": {
                "source_types": ["component"],
                "target_types": ["backlog_item"],
                "inverse": "affects",
                "description": "Component affected by a backlog item",
            },
            "implements": {
                "source_types": ["component"],
                "target_types": ["adr", "design_doc"],
                "inverse": "implemented_by",
                "description": "Component implements an ADR or design doc",
            },
            "implemented_by": {
                "source_types": ["adr", "design_doc"],
                "target_types": ["component"],
                "inverse": "implements",
                "description": "ADR or design doc implemented by a component",
            },
            "amends": {
                "source_types": ["adr"],
                "target_types": ["adr"],
                "inverse": "amended_by",
                "description": "A later ADR amends an earlier one",
            },
            "amended_by": {
                "source_types": ["adr"],
                "target_types": ["adr"],
                "inverse": "amends",
                "description": "An ADR is amended by a later one",
            },
            "supersedes": {
                "source_types": ["adr"],
                "target_types": ["adr"],
                "inverse": "superseded_by",
                "description": "New ADR supersedes an old one",
            },
            "superseded_by": {
                "source_types": ["adr"],
                "target_types": ["adr"],
                "inverse": "supersedes",
                "description": "Old ADR superseded by a new one",
            },
            "documents": {
                "source_types": ["runbook"],
                "target_types": ["component"],
                "inverse": "documented_by",
                "description": "Runbook documents a component",
            },
            "documented_by": {
                "source_types": ["component"],
                "target_types": ["runbook"],
                "inverse": "documents",
                "description": "Component documented by a runbook",
            },
            "depends_on": {
                "source_types": ["component"],
                "target_types": ["component"],
                "inverse": "depended_on_by",
                "description": "Component depends on another component",
            },
            "depended_on_by": {
                "source_types": ["component"],
                "target_types": ["component"],
                "inverse": "depends_on",
                "description": "Component depended on by another",
            },
            "tracks": {
                "source_types": ["backlog_item"],
                "target_types": ["adr", "design_doc"],
                "inverse": "tracked_by",
                "description": "Backlog item tracks an ADR or design doc",
            },
            "tracked_by": {
                "source_types": ["adr", "design_doc"],
                "target_types": ["backlog_item"],
                "inverse": "tracks",
                "description": "ADR/design doc tracked by a backlog item",
            },
            "blocks": {
                "source_types": ["backlog_item"],
                "target_types": ["backlog_item"],
                "inverse": "blocked_by",
                "description": "Backlog item must complete before another can start",
            },
            "blocked_by": {
                "source_types": ["backlog_item"],
                "target_types": ["backlog_item"],
                "inverse": "blocks",
                "description": "Backlog item cannot start until blocker completes",
            },
            "session_for": {
                "source_types": ["work_log"],
                "target_types": ["backlog_item"],
                "inverse": "has_session",
                "description": "Work log records a session for a backlog item",
            },
            "has_session": {
                "source_types": ["backlog_item"],
                "target_types": ["work_log"],
                "inverse": "session_for",
                "description": "Backlog item has a work session log",
            },
            "has_subtask": {
                "source_types": ["backlog_item"],
                "target_types": ["backlog_item"],
                "inverse": "subtask_of",
                "description": "Epic or large item decomposed into subtasks",
            },
            "subtask_of": {
                "source_types": ["backlog_item"],
                "target_types": ["backlog_item"],
                "inverse": "has_subtask",
                "description": "Subtask belonging to a parent epic or large item",
            },
        }

    def get_db_tables(self) -> list[dict]:
        return []

    def get_type_metadata(self) -> dict[str, dict]:
        """Which statuses end a type's live work (read by `qa duplicates`, #934), and
        the system rubric items a type retires (#2363)."""
        return {
            "backlog_item": {"settled_statuses": list(BACKLOG_SETTLED_STATUSES)},
            "adr": {
                "settled_statuses": list(ADR_SETTLED_STATUSES),
                "evaluation_rubric": [
                    {
                        "text": "Entry links to at least one related entry (unless a stub)",
                        "covered_by": "components and items link to an ADR",
                    }
                ],
            },
            "work_log": {
                "evaluation_rubric": [
                    {
                        "text": "Entry has at least one tag",
                        "covered_by": "reached through its backlog item (session_for)",
                    }
                ],
            },
            "milestone": {"settled_statuses": list(MILESTONE_SETTLED_STATUSES)},
            "design_doc": {"settled_statuses": list(DESIGN_DOC_SETTLED_STATUSES)},
        }

    def get_workflows(self) -> dict[str, dict]:
        return {
            "adr_lifecycle": ADR_LIFECYCLE,
            "backlog_workflow": BACKLOG_WORKFLOW,
        }

    def get_validators(self) -> list[Callable]:
        return [validate_software_kb]

    def get_kb_presets(self) -> dict[str, dict]:
        return {"software": SOFTWARE_KB_PRESET}

    # =========================================================================
    # MCP tool handlers
    # =========================================================================

    def _mcp_adrs(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """List ADRs in number order with their visible standing relations."""
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")
        status_filter = args.get("status")
        limit = args.get("limit", DEFAULT_LIST_LIMIT)
        offset = args.get("offset", 0)

        try:
            query = "SELECT * FROM entry WHERE entry_type = 'adr'"
            clause, scope_params = kb_scope_clause("kb_name", kb_name, readable_kbs)
            query += clause
            rows = db._raw_conn.execute(query, list(scope_params)).fetchall()
            adrs = []
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                status = row["status"] or meta.get("status", "proposed")
                if status_filter and status != status_filter:
                    continue
                adrs.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "adr_number": meta.get("adr_number", 0),
                        "status": status,
                        "date": meta.get("date", ""),
                        "kb_name": row["kb_name"],
                    }
                )

            adrs.sort(key=adr_sort_key)
            total = len(adrs)
            page = adrs[offset : offset + limit] if limit is not None else adrs[offset:]
            for adr in page:
                adr["relations"] = adr_relations(db, adr, readable_kbs=readable_kbs)

            return {
                "count": len(page),
                "total": total,
                "limit": limit,
                "offset": offset,
                "has_more": offset + len(page) < total,
                "adrs": page,
            }
        finally:
            if should_close:
                db.close()

    def _mcp_component(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """Find component docs, bounded by `limit`/`offset`.

        `path`/`name` filtering runs first and the bound after it (#233), so a
        page cannot lose a match that sorted past the cut.
        """
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")
        search_path = args.get("path", "")
        search_name = args.get("name", "")
        limit = args.get("limit", DEFAULT_LIST_LIMIT)
        offset = args.get("offset", 0)

        try:
            query = "SELECT * FROM entry WHERE entry_type = 'component'"
            clause, scope_params = kb_scope_clause("kb_name", kb_name, readable_kbs)
            query += clause
            params = list(scope_params)

            rows = db._raw_conn.execute(query, params).fetchall()
            results = []
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                comp_path = meta.get("path", "")
                comp_title = row["title"]

                match = False
                if search_path and comp_path and search_path in comp_path:
                    match = True
                if search_name and search_name.lower() in comp_title.lower():
                    match = True
                if not search_path and not search_name:
                    match = True

                if match:
                    results.append(
                        {
                            "id": row["id"],
                            "title": comp_title,
                            "kind": meta.get("kind", ""),
                            "path": comp_path,
                            "owner": meta.get("owner", ""),
                            "kb_name": row["kb_name"],
                        }
                    )

            total = len(results)
            page = results[offset : offset + limit] if limit is not None else results[offset:]

            return {
                "count": len(page),
                "total": total,
                "limit": limit,
                "offset": offset,
                "has_more": offset + len(page) < total,
                "components": page,
            }
        finally:
            if should_close:
                db.close()

    def _mcp_standards(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """List standards, bounded by `limit`/`offset`.

        The category filter runs first and the bound after it (#233).
        """
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")
        category_filter = args.get("category")
        limit = args.get("limit", DEFAULT_LIST_LIMIT)
        offset = args.get("offset", 0)

        try:
            query = "SELECT * FROM entry WHERE entry_type IN ('standard', 'programmatic_validation', 'development_convention')"
            clause, scope_params = kb_scope_clause("kb_name", kb_name, readable_kbs)
            query += clause
            params = list(scope_params)

            rows = db._raw_conn.execute(query, params).fetchall()
            standards = []
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                category = meta.get("category", "")
                if category_filter and category != category_filter:
                    continue
                standards.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "type": row["entry_type"],
                        "category": category,
                        "enforced": meta.get("enforced", False),
                        "kb_name": row["kb_name"],
                    }
                )

            total = len(standards)
            page = standards[offset : offset + limit] if limit is not None else standards[offset:]

            return {
                "count": len(page),
                "total": total,
                "limit": limit,
                "offset": offset,
                "has_more": offset + len(page) < total,
                "standards": page,
            }
        finally:
            if should_close:
                db.close()

    def _mcp_validations(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """List programmatic validations."""
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")
        category_filter = args.get("category")

        try:
            query = "SELECT * FROM entry WHERE entry_type = 'programmatic_validation'"
            clause, scope_params = kb_scope_clause("kb_name", kb_name, readable_kbs)
            query += clause
            params = list(scope_params)

            rows = db._raw_conn.execute(query, params).fetchall()
            items = []
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                category = meta.get("category", "")
                if category_filter and category != category_filter:
                    continue
                items.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "category": category,
                        "check_command": meta.get("check_command", ""),
                        "pass_criteria": meta.get("pass_criteria", ""),
                        "kb_name": row["kb_name"],
                    }
                )

            return {"count": len(items), "validations": items}
        finally:
            if should_close:
                db.close()

    def _mcp_conventions(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """List development conventions."""
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")
        category_filter = args.get("category")

        try:
            query = "SELECT * FROM entry WHERE entry_type = 'development_convention'"
            clause, scope_params = kb_scope_clause("kb_name", kb_name, readable_kbs)
            query += clause
            params = list(scope_params)

            rows = db._raw_conn.execute(query, params).fetchall()
            items = []
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                category = meta.get("category", "")
                if category_filter and category != category_filter:
                    continue
                items.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "category": category,
                        "kb_name": row["kb_name"],
                    }
                )

            return {"count": len(items), "conventions": items}
        finally:
            if should_close:
                db.close()

    def _mcp_backlog(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """List backlog items with optional sort, epic filter, and grouping.

        `limit`/`offset` bound the returned `items` list. Filtering by
        status/priority/kind/epic happens against the FULL result set before
        the bound is applied (#233) -- limiting first and filtering second
        would silently drop matching items sorted past the cut and return
        the wrong page. `group_by=epic` returns every group unbounded: a
        caller grouping by epic wants the whole board shape, not a slice of
        it cut off mid-epic.
        """
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")
        status_filter = args.get("status")
        priority_filter = args.get("priority")
        kind_filter = args.get("kind")
        epic_filter = args.get("epic")
        sort_by = args.get("sort", "priority")
        group_by = args.get("group_by")
        limit = args.get("limit", DEFAULT_LIST_LIMIT)
        offset = args.get("offset", 0)

        try:
            # If filtering by epic, get the set of subtask IDs
            epic_subtask_ids: set[str] | None = None
            if epic_filter:
                from pyrite.services.kb_service import KBService

                # A locates_entry declaration would require an epic even for ordinary lists.
                kb_name = KBService(self._get_config(), db).locate(
                    epic_filter,
                    kb_name,
                    readable_kbs=readable_kbs,
                    entry_type="backlog_item",
                )
                epic_subtask_ids = set()
                for link in db.get_outlinks(epic_filter, kb_name, readable_kbs=readable_kbs):
                    if link.get("relation") == "has_subtask":
                        epic_subtask_ids.add(link["id"])
                for link in db.get_backlinks(epic_filter, kb_name, readable_kbs=readable_kbs):
                    if link.get("relation") == "has_subtask":
                        epic_subtask_ids.add(link["id"])

            query = "SELECT * FROM entry WHERE entry_type = 'backlog_item'"
            clause, scope_params = kb_scope_clause("kb_name", kb_name, readable_kbs)
            query += clause
            params = list(scope_params)
            query += " ORDER BY created_at DESC"

            rows = db._raw_conn.execute(query, params).fetchall()
            items = []
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                status = row["status"] or meta.get("status", "proposed")
                priority = row["priority"] or meta.get("priority", "medium")
                kind = meta.get("kind", "")
                assignee = row["assignee"] or meta.get("assignee", "")
                rank = int(meta.get("rank", 0))
                if status_filter and status != status_filter:
                    continue
                if priority_filter and priority != priority_filter:
                    continue
                if kind_filter and kind != kind_filter:
                    continue
                if epic_subtask_ids is not None and row["id"] not in epic_subtask_ids:
                    continue
                items.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "kind": kind,
                        "status": status,
                        "priority": priority,
                        "effort": meta.get("effort", ""),
                        "rank": rank,
                        "assignee": assignee,
                        "kb_name": row["kb_name"],
                        # Timestamps: the DB carries these but the projection
                        # used to drop updated_at entirely and only kept
                        # created_at as an internal sort key (_created).
                        # Conductor workflows like "done today" / "opened
                        # today" depend on both being surfaced. See
                        # task-index-timestamp-drift (Tier A rank 1100).
                        "created_at": row["created_at"] or "",
                        "updated_at": row["updated_at"] or "",
                        "_created": row["created_at"] or "",
                    }
                )

            # Sort
            priority_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
            if sort_by == "rank":
                items.sort(
                    key=lambda c: (
                        priority_rank.get(c["priority"], 2),
                        0 if c["rank"] else 1,
                        c["rank"],
                        c["_created"],
                    )
                )
            elif sort_by == "created":
                items.sort(key=lambda c: c["_created"])
            else:  # "priority" default
                items.sort(key=lambda c: (priority_rank.get(c["priority"], 2), c["_created"]))

            # Clean internal fields
            for item in items:
                del item["_created"]

            # Group by epic if requested. Unbounded: the caller wants the
            # whole board shape, not a slice of it.
            if group_by == "epic":
                grouped = self._group_items_by_epic(
                    db, items, kb_name or "", readable_kbs=readable_kbs
                )
                return {"count": len(items), "groups": grouped}

            total = len(items)
            page = items[offset : offset + limit] if limit is not None else items[offset:]

            return {
                "count": len(page),
                "total": total,
                "limit": limit,
                "offset": offset,
                "has_more": offset + len(page) < total,
                "items": page,
            }
        finally:
            if should_close:
                db.close()

    def _group_items_by_epic(
        self,
        db,
        items: list[dict[str, Any]],
        kb_name: str,
        *,
        readable_kbs: set[str] | None,
    ) -> list[dict[str, Any]]:
        """Group backlog items by their parent epic.

        An epic the caller cannot read is titled by its id, exactly as an
        epic that does not exist is (P-R5).
        """
        # Build item_id → epic_id mapping via subtask_of links
        item_to_epic: dict[str, str] = {}
        epic_titles: dict[str, str] = {}
        for item in items:
            for links in (
                db.get_outlinks(
                    item["id"], item.get("kb_name", kb_name), readable_kbs=readable_kbs
                ),
                db.get_backlinks(
                    item["id"], item.get("kb_name", kb_name), readable_kbs=readable_kbs
                ),
            ):
                for link in links:
                    if link.get("relation") == "subtask_of":
                        item_to_epic[item["id"]] = link["id"]
                        if link["id"] not in epic_titles:
                            # `or`: a target with no entry row has the key, as None.
                            epic_titles[link["id"]] = link.get("title") or link["id"]
                        break
                if item["id"] in item_to_epic:
                    break

        # Group items
        groups: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            epic_id = item_to_epic.get(item["id"], "")
            groups.setdefault(epic_id, []).append(item)

        result = []
        # Named epics first, sorted by title
        for epic_id in sorted(
            (eid for eid in groups if eid), key=lambda eid: epic_titles.get(eid, "")
        ):
            result.append(
                {
                    "epic_id": epic_id,
                    "epic_title": epic_titles.get(epic_id, epic_id),
                    "count": len(groups[epic_id]),
                    "items": groups[epic_id],
                }
            )
        # Unassigned last
        if "" in groups:
            result.append(
                {
                    "epic_id": None,
                    "epic_title": "Unassigned",
                    "count": len(groups[""]),
                    "items": groups[""],
                }
            )
        return result

    def _mcp_epics(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """List epics with subtask progress rollup."""
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")
        status_filter = args.get("status")

        try:
            query = "SELECT * FROM entry WHERE entry_type = 'backlog_item'"
            clause, scope_params = kb_scope_clause("kb_name", kb_name, readable_kbs)
            query += clause
            params = list(scope_params)
            query += " ORDER BY created_at DESC"

            rows = db._raw_conn.execute(query, params).fetchall()
            epics = []
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                kind = meta.get("kind", "")
                if kind != "epic":
                    continue
                status = row["status"] or meta.get("status", "proposed")
                if status_filter and status != status_filter:
                    continue

                progress = self._get_epic_progress(
                    db, row["id"], row["kb_name"], readable_kbs=readable_kbs
                )
                epics.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "status": status,
                        "priority": row["priority"] or meta.get("priority", "medium"),
                        "total": progress["total"],
                        "done": progress["done"],
                        "in_progress": progress["in_progress"],
                        "completion_pct": progress["completion_pct"],
                        "kb_name": row["kb_name"],
                    }
                )

            return {"count": len(epics), "epics": epics}
        finally:
            if should_close:
                db.close()

    def _mcp_epic_detail(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """Show an epic's subtasks grouped by status with progress.

        Subtasks in KBs the caller cannot read are not counted (P-R4).
        """
        import json

        db, should_close = self._get_db()
        epic_id = args["epic_id"]
        kb_name = args["kb_name"]

        try:
            query = (
                "SELECT * FROM entry WHERE id = ? AND kb_name = ? AND entry_type = 'backlog_item'"
            )
            row = db._raw_conn.execute(query, (epic_id, kb_name)).fetchone()
            if not row:
                return {
                    "error": f"Epic '{epic_id}' not found in KB '{kb_name}'",
                    "error_code": "ENTRY_NOT_FOUND",
                }

            meta = {}
            if row["metadata"]:
                try:
                    meta = json.loads(row["metadata"])
                except (json.JSONDecodeError, TypeError):
                    pass

            if meta.get("kind") != "epic":
                return {
                    "error": f"Item '{epic_id}' is not an epic (kind: {meta.get('kind', '')})",
                    "error_code": "VALIDATION_FAILED",
                }

            progress = self._get_epic_progress(db, epic_id, kb_name, readable_kbs=readable_kbs)

            return {
                "id": epic_id,
                "title": row["title"],
                "status": row["status"] or meta.get("status", "proposed"),
                "priority": row["priority"] or meta.get("priority", "medium"),
                "total": progress["total"],
                "done": progress["done"],
                "in_progress": progress["in_progress"],
                "completion_pct": progress["completion_pct"],
                "by_status": progress["by_status"],
            }
        finally:
            if should_close:
                db.close()

    def _mcp_prioritize(self, args: dict[str, Any]) -> dict[str, Any]:
        """Set explicit rank ordering for backlog items."""
        import json

        db, should_close = self._get_db()
        kb_name = args["kb_name"]
        item_ids = args.get("item_ids")
        item_id = args.get("item_id")
        after_id = args.get("after")
        before_id = args.get("before")

        try:
            from pyrite.services.kb_service import KBService

            config = self._get_config()
            svc = KBService(config, db)

            if item_ids:
                # Determine starting rank. With --after/--before, anchor to the
                # named item so we don't clobber other items' existing ranks
                # (bug-pyrite-sw-prioritize-renumbers-globally-clobbering-
                # existing-ranks, Tier A 1050). Without an anchor, fall back
                # to the historical 100-step-from-zero behavior.
                start_rank = 0
                if after_id or before_id:
                    anchor_id = after_id or before_id
                    anchor_row = db._raw_conn.execute(
                        "SELECT metadata FROM entry WHERE id = ? AND kb_name = ?",
                        (anchor_id, kb_name),
                    ).fetchone()
                    if not anchor_row:
                        return {
                            "error": (
                                f"Anchor item '{anchor_id}' not found in KB "
                                f"'{kb_name}'. Pass an existing item ID to "
                                f"--after / --before, or omit the flag to "
                                f"use global numbering."
                            )
                        }
                    anchor_meta = {}
                    if anchor_row["metadata"]:
                        try:
                            anchor_meta = json.loads(anchor_row["metadata"])
                        except (json.JSONDecodeError, TypeError):
                            pass
                    anchor_rank = int(anchor_meta.get("rank", 0))
                    # --after: start at anchor + 100. --before: start at
                    # max(1, anchor - 100*N) so the highest item lands just
                    # before the anchor.
                    if after_id:
                        start_rank = anchor_rank
                    else:
                        # For --before with N items, the last (lowest-rank in
                        # the batch) item lands at anchor_rank - 100. The
                        # first item lands at anchor_rank - 100*N.
                        start_rank = anchor_rank - 100 * len(item_ids)
                        if start_rank < 0:
                            return {
                                "error": (
                                    f"--before '{anchor_id}' (rank "
                                    f"{anchor_rank}) leaves no room for "
                                    f"{len(item_ids)} item(s) above it. "
                                    f"Reorder or anchor to a higher-ranked "
                                    f"item."
                                )
                            }

                updated = []
                for i, iid in enumerate(item_ids):
                    rank = start_rank + (i + 1) * 100
                    try:
                        svc.update_entry(iid, kb_name, rank=rank)
                        updated.append({"id": iid, "rank": rank})
                    except Exception as e:
                        updated.append({"id": iid, "error": _safe_error(e)})
                return {"updated": updated, "count": len(updated)}

            elif item_id and (after_id or before_id):
                # Relative positioning mode
                anchor_id = after_id or before_id

                # Get anchor rank
                anchor_row = db._raw_conn.execute(
                    "SELECT metadata FROM entry WHERE id = ? AND kb_name = ?",
                    (anchor_id, kb_name),
                ).fetchone()
                if not anchor_row:
                    return {"error": f"Anchor item '{anchor_id}' not found"}
                anchor_meta = {}
                if anchor_row["metadata"]:
                    try:
                        anchor_meta = json.loads(anchor_row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                anchor_rank = int(anchor_meta.get("rank", 0))

                if after_id:
                    # Place after: new_rank = anchor_rank + 50 (midpoint to next)
                    new_rank = anchor_rank + 50 if anchor_rank else 100
                else:
                    # Place before: new_rank = anchor_rank - 50 (midpoint to prev)
                    new_rank = max(1, anchor_rank - 50) if anchor_rank else 50

                svc.update_entry(item_id, kb_name, rank=new_rank)
                return {
                    "updated": [{"id": item_id, "rank": new_rank}],
                    "count": 1,
                }

            return {"error": "Provide either item_ids (batch) or item_id with after/before"}
        finally:
            if should_close:
                db.close()

    def _mcp_milestones(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """List milestones with completion stats."""
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")
        status_filter = args.get("status")

        try:
            query = "SELECT * FROM entry WHERE entry_type = 'milestone'"
            clause, scope_params = kb_scope_clause("kb_name", kb_name, readable_kbs)
            query += clause
            params = list(scope_params)
            query += " ORDER BY created_at DESC"

            rows = db._raw_conn.execute(query, params).fetchall()
            milestones = []
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                status = row["status"] or meta.get("status", "open")
                if status_filter and status != status_filter:
                    continue

                # Get linked backlog items via outlinks
                linked = db.get_outlinks(row["id"], row["kb_name"], readable_kbs=readable_kbs)
                total = 0
                completed = 0
                for link in linked:
                    if link.get("entry_type") == "backlog_item":
                        total += 1
                        link_meta = {}
                        if link.get("metadata"):
                            try:
                                link_meta = (
                                    json.loads(link["metadata"])
                                    if isinstance(link["metadata"], str)
                                    else link.get("metadata", {})
                                )
                            except (json.JSONDecodeError, TypeError):
                                pass
                        link_status = link.get("status") or link_meta.get("status", "proposed")
                        if link_status == "done":
                            completed += 1

                pct = round(completed / total * 100) if total > 0 else 0
                milestones.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "status": status,
                        "total_items": total,
                        "completed_items": completed,
                        "completion_pct": pct,
                        "kb_name": row["kb_name"],
                    }
                )

            return {"count": len(milestones), "milestones": milestones}
        finally:
            if should_close:
                db.close()

    def get_orient_supplement(self, kb_name: str, kb_type: str) -> dict[str, Any] | None:
        """Return software-specific orient data for software KBs."""
        if kb_type != "software":
            return None

        import json

        from pyrite.exceptions import public_text

        from .board import BoardConfigError

        db, should_close = self._get_db()
        try:
            # Load board config. The one catch of BoardConfigError (#1538): an
            # orient that raised would lose the whole software block, so the
            # first call of a session says what is wrong with the board instead.
            board_error = None
            try:
                lanes = self._board_config(db, kb_name, readable_kbs={kb_name})["lanes"]
            except BoardConfigError as e:
                lanes = []
                board_error = public_text(e)

            # Query all backlog items for this KB
            query = "SELECT * FROM entry WHERE entry_type = 'backlog_item' AND kb_name = ?"
            rows = db._raw_conn.execute(query, [kb_name]).fetchall()

            # Build status→lane mapping
            status_to_lane: dict[str, int] = {}
            for i, lane in enumerate(lanes):
                for s in lane["statuses"]:
                    status_to_lane[s] = i

            # Group items into lanes and collect in_progress/review
            lane_counts: dict[int, int] = dict.fromkeys(range(len(lanes)), 0)
            in_progress_items: list[dict] = []
            review_items: list[dict] = []

            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                status = row["status"] or meta.get("status", "proposed")
                priority = row["priority"] or meta.get("priority", "medium")
                kind = meta.get("kind", "")
                lane_idx = status_to_lane.get(status)
                if lane_idx is not None:
                    lane_counts[lane_idx] = lane_counts.get(lane_idx, 0) + 1

                item_slim = {
                    "id": row["id"],
                    "title": row["title"],
                    "priority": priority,
                    "kind": kind,
                }
                if status == "in_progress":
                    in_progress_items.append(item_slim)
                elif status == "review":
                    review_items.append(item_slim)

            # Board summary (lane name → count + WIP status)
            board_summary = []
            for i, lane_def in enumerate(lanes):
                count = lane_counts.get(i, 0)
                entry = {"name": lane_def["name"], "count": count}
                wip_limit = lane_def.get("wip_limit")
                if wip_limit is not None:
                    entry["wip_limit"] = wip_limit
                    entry["over_limit"] = count > wip_limit
                board_summary.append(entry)

            # Recent ADRs (last 5 accepted)
            adr_query = (
                "SELECT id, title, metadata FROM entry "
                "WHERE entry_type = 'adr' AND kb_name = ? "
                "ORDER BY created_at DESC LIMIT 5"
            )
            adr_rows = db._raw_conn.execute(adr_query, [kb_name]).fetchall()
            recent_adrs = []
            for row in adr_rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                recent_adrs.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "adr_number": meta.get("adr_number"),
                        "date": meta.get("date"),
                    }
                )

            # Top components (up to 10)
            comp_query = (
                "SELECT id, title, metadata FROM entry "
                "WHERE entry_type = 'component' AND kb_name = ? "
                "ORDER BY title ASC LIMIT 10"
            )
            comp_rows = db._raw_conn.execute(comp_query, [kb_name]).fetchall()
            top_components = []
            for row in comp_rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                top_components.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "path": meta.get("path", ""),
                        "kind": meta.get("kind", ""),
                    }
                )

            # Recommended next (reuse pull_next logic). With a board that
            # cannot be loaded there is no WIP limit to honour, so nothing is
            # recommended; the board_error below says why.
            recommended_next = None
            if board_error is None:
                try:
                    pull_result = self._mcp_pull_next({"kb_name": kb_name})
                    rec = pull_result.get("recommendation")
                    recommended_next = (
                        {"id": rec["id"], "title": rec["title"], "priority": rec["priority"]}
                        if rec
                        else None
                    )
                except Exception:
                    recommended_next = None

            # Active epics with progress
            active_epics = []
            try:
                epics_result = self._mcp_epics({"kb_name": kb_name})
                for epic in epics_result.get("epics", []):
                    if epic["status"] not in self._RESOLVED_STATUSES:
                        active_epics.append(
                            {
                                "id": epic["id"],
                                "title": epic["title"],
                                "status": epic["status"],
                                "progress": f"{epic['done']}/{epic['total']} ({epic['completion_pct']}%)",
                            }
                        )
            except Exception:
                pass

            software: dict[str, Any] = {
                "board_summary": board_summary,
                "in_progress": in_progress_items,
                "review_queue": review_items,
                "active_epics": active_epics,
                "recent_adrs": recent_adrs,
                "top_components": top_components,
                "recommended_next": recommended_next,
            }
            if board_error is not None:
                software["board_error"] = board_error
            return {"software": software}
        finally:
            if should_close:
                db.close()

    def _mcp_board(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """View kanban board.

        Each lane's `count` is always the true total in that lane; `items`
        is bounded to `limit` per lane (default DEFAULT_LIST_LIMIT) so a
        lane that grows with the project (#233) doesn't dump its full
        contents unbounded. Pass limit=None (or <= 0 from the CLI) for the
        full per-lane item list.
        """
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")
        limit = args.get("limit", DEFAULT_LIST_LIMIT)

        try:
            # Load board config
            board_config = self._board_config(
                db, kb_name, readable_kbs=readable_kbs, unnamed_gives_defaults=True
            )

            # Query all backlog items
            query = "SELECT * FROM entry WHERE entry_type = 'backlog_item'"
            clause, scope_params = kb_scope_clause("kb_name", kb_name, readable_kbs)
            query += clause
            params = list(scope_params)

            rows = db._raw_conn.execute(query, params).fetchall()

            # Build status→lane mapping
            status_to_lane: dict[str, int] = {}
            for i, lane in enumerate(board_config["lanes"]):
                for s in lane["statuses"]:
                    status_to_lane[s] = i

            # Group items into lanes
            lane_items: dict[int, list] = {i: [] for i in range(len(board_config["lanes"]))}
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                status = row["status"] or meta.get("status", "proposed")
                lane_idx = status_to_lane.get(status)
                if lane_idx is not None:
                    lane_items[lane_idx].append(
                        {
                            "id": row["id"],
                            "title": row["title"],
                            "status": status,
                            "priority": row["priority"] or meta.get("priority", "medium"),
                            "kind": meta.get("kind", ""),
                        }
                    )

            lanes = []
            for i, lane_def in enumerate(board_config["lanes"]):
                items = lane_items.get(i, [])
                wip_limit = lane_def.get("wip_limit")
                page = items if limit is None else items[:limit]
                lane = {
                    "name": lane_def["name"],
                    "count": len(items),
                    "items": page,
                    "has_more": len(page) < len(items),
                }
                if wip_limit is not None:
                    lane["wip_limit"] = wip_limit
                    lane["over_limit"] = len(items) > wip_limit
                lanes.append(lane)

            return {
                "lanes": lanes,
                "wip_policy": board_config.get("wip_policy", "warn"),
            }
        finally:
            if should_close:
                db.close()

    def _default_adr_kb(self, args: dict[str, Any], readable_kbs: set[str] | None) -> str | None:
        """The KB ``sw_create_adr`` writes when the call names none: the one
        ADR KB the caller may read (``resolve_adr_kb``), or None when there is
        no single one. Asked by the MCP dispatcher before its checks (the
        ``default_kb`` declaration), so the handler's ``kb_name``
        is always a KB those checks ran on."""
        from .adr_listing import resolve_adr_kb

        kb_conf = resolve_adr_kb(self._get_config(), None, readable_kbs=readable_kbs)
        return kb_conf.name if kb_conf is not None else None

    def _mcp_create_adr(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """Create a new ADR with auto-numbering from files (#1082, #1175)."""
        from .adr_listing import next_adr_number, resolve_adr_kb

        config = self._get_config()
        kb_name = args.get("kb_name")
        kb_conf = resolve_adr_kb(config, kb_name, readable_kbs=readable_kbs)
        if kb_conf is None:
            return {
                "created": False,
                "error": "No KB resolved for the ADR (pass kb_name).",
                "error_code": "KB_NOT_FOUND" if kb_name else "VALIDATION_FAILED",
            }

        next_num = next_adr_number(kb_conf)
        title = args["title"]
        status = args.get("status", "proposed")

        body_content = args.get("body")
        context = args.get("context") or None
        decision = args.get("decision") or None
        consequences = args.get("consequences") or None
        has_sections = any(s is not None for s in (context, decision, consequences))

        if body_content is not None and has_sections:
            return {
                "created": False,
                "error": "Cannot combine body with section fields (context, decision, consequences).",
                "error_code": "VALIDATION_FAILED",
            }

        if body_content is not None:
            from pyrite.utils.frontmatter import Frontmatter, split_frontmatter

            if isinstance(split_frontmatter(body_content), Frontmatter):
                return {
                    "created": False,
                    "error": "body: the text opens with a frontmatter block, and ADR bodies do not read frontmatter.",
                    "error_code": "VALIDATION_FAILED",
                }

        # Build structured body (#1862)
        from .adr_listing import build_adr_body

        body = build_adr_body(
            next_num,
            title,
            body_content=body_content,
            context=context,
            decision=decision,
            consequences=consequences,
        )

        from datetime import date

        from pyrite.services.kb_service import KBService

        db, should_close = self._get_db()
        try:
            entry = KBService(config, db).create_entry(
                kb_conf.name,
                f"adr-{next_num:04d}",
                title,
                "adr",
                body,
                owns=frozenset({"adr_number"}),
                adr_number=next_num,
                tags=args.get("tags", []),
                status=status,
                date=date.today().isoformat(),
                deciders=args.get("deciders", []),
            )
            return {
                "created": True,
                "id": entry.id,
                "adr_number": next_num,
                "title": title,
                "status": status,
                "filename": _saved_filename(kb_conf, entry),
                "body": body,
                "deciders": args.get("deciders", []),
            }
        except PyriteError as exc:
            return {
                "created": False,
                "error": _safe_error(exc),
                "error_code": exc.error_code,
                **refusal_fields(exc),
            }
        finally:
            if should_close:
                db.close()

    def _mcp_review_queue(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """View items in review status, sorted by wait time."""
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")

        try:
            query = "SELECT * FROM entry WHERE entry_type = 'backlog_item'"
            clause, scope_params = kb_scope_clause("kb_name", kb_name, readable_kbs)
            query += clause
            params = list(scope_params)
            query += " ORDER BY updated_at ASC"

            rows = db._raw_conn.execute(query, params).fetchall()
            items = []
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                status = row["status"] or meta.get("status", "proposed")
                if status != "review":
                    continue

                # Count prior changes_requested reviews for rework count (#2362).
                # Reads from the item's frontmatter `reviews` list first, falling
                # back to legacy index rows until 0.29. A failed fallback read
                # raises so a damaged index never answers 0 (#2293).
                prior_reviews = _item_reviews(db, row["id"], kb_name or row["kb_name"], meta)
                rework_count = sum(1 for r in prior_reviews if r["outcome"] == "changes_requested")

                items.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "kind": meta.get("kind", ""),
                        "priority": row["priority"] or meta.get("priority", "medium"),
                        "assignee": row["assignee"] or meta.get("assignee", ""),
                        "updated_at": row["updated_at"] or "",
                        "rework_count": rework_count,
                    }
                )

            # Load board config for review lane WIP limit
            wip_limit = None
            board_config = self._board_config(
                db, kb_name, readable_kbs=readable_kbs, unnamed_gives_defaults=True
            )
            for lane in board_config["lanes"]:
                if "review" in lane["statuses"]:
                    wip_limit = lane.get("wip_limit")
                    break

            result: dict[str, Any] = {
                "items": items,
                "count": len(items),
            }
            if wip_limit is not None:
                result["wip_limit"] = wip_limit
                result["over_limit"] = len(items) > wip_limit

            return result
        finally:
            if should_close:
                db.close()

    # Drives dependency unblocking and epic progress. Deliberately narrower than
    # BACKLOG_SETTLED_STATUSES (which adds `superseded`, for `qa duplicates`):
    # this set's behaviour is unchanged by #934.
    _RESOLVED_STATUSES = frozenset({"done", "retired", "wont_do"})

    @staticmethod
    def _readable_entry(db, entry_id: str, kb_name: str, readable_kbs: set[str] | None):
        """`db.get_entry`, or None for a KB outside the caller's readable set.

        A link's far end can be in any KB. One the caller cannot read reads
        as a missing entry -- a blocker's status "unknown", a subtask not
        counted -- never as its title and status (P-R4, P-R5).
        """
        if readable_kbs is not None and kb_name not in readable_kbs:
            return None
        return db.get_entry(entry_id, kb_name)

    def _get_dependency_status(
        self, db, item_id: str, kb_name: str, *, readable_kbs: set[str] | None
    ) -> dict[str, Any]:
        """Return dependency info for a backlog item.

        The storage layer reports a relation from the perspective of the
        entry being queried for both outlinks and backlinks. Keep the caller's
        read scope on each lookup: an unreadable blocker is reported without a
        title, with unknown status, and remains unresolved; an unreadable item
        this one blocks is omitted.
        """
        import json

        dependencies: dict[str, dict[tuple[str, str], dict[str, Any]]] = {
            "blocked_by": {},
            "blocks": {},
        }

        for links in (
            db.get_outlinks(item_id, kb_name, readable_kbs=readable_kbs),
            db.get_backlinks(item_id, kb_name, readable_kbs=readable_kbs),
        ):
            for link in links:
                relation = link.get("relation")
                if relation not in dependencies:
                    continue

                dep_kb = link.get("kb_name", kb_name)
                dep_id = link["id"]
                key = (dep_kb, dep_id)
                if key in dependencies[relation]:
                    continue

                dep_entry = self._readable_entry(db, dep_id, dep_kb, readable_kbs=readable_kbs)
                if dep_entry:
                    meta = {}
                    if dep_entry.get("metadata"):
                        try:
                            meta = (
                                json.loads(dep_entry["metadata"])
                                if isinstance(dep_entry["metadata"], str)
                                else dep_entry["metadata"]
                            )
                        except (json.JSONDecodeError, TypeError):
                            pass
                    dep_status = dep_entry.get("status") or meta.get("status", "proposed")
                else:
                    dep_status = "unknown"

                dependency = {
                    "id": dep_id,
                    "title": link.get("title", ""),
                    "status": dep_status,
                }
                if relation == "blocked_by":
                    dependency["resolved"] = dep_status in self._RESOLVED_STATUSES
                dependencies[relation][key] = dependency

        blocked_by = list(dependencies["blocked_by"].values())
        return {
            "blocked_by": blocked_by,
            "blocks": list(dependencies["blocks"].values()),
            "is_blocked": any(not dep["resolved"] for dep in blocked_by),
        }

    def _get_epic_progress(
        self, db, epic_id: str, kb_name: str, *, readable_kbs: set[str] | None
    ) -> dict[str, Any]:
        """Compute progress for an epic from its has_subtask links.

        Returns dict with subtasks list, total, done, in_progress, completion_pct,
        and by_status grouping. A subtask in a KB outside `readable_kbs` is
        not counted, the same as one that does not exist (P-R4).
        """
        import json

        subtasks: list[dict[str, Any]] = []

        for link in db.get_outlinks(epic_id, kb_name, readable_kbs=readable_kbs):
            if link.get("relation") != "has_subtask":
                continue
            target_id = link.get("id", "")
            target_kb = link.get("kb_name", kb_name)
            dep_entry = self._readable_entry(db, target_id, target_kb, readable_kbs=readable_kbs)
            if not dep_entry:
                continue
            if dep_entry.get("entry_type") != "backlog_item":
                continue
            meta = {}
            if dep_entry.get("metadata"):
                try:
                    meta = (
                        json.loads(dep_entry["metadata"])
                        if isinstance(dep_entry["metadata"], str)
                        else dep_entry["metadata"]
                    )
                except (json.JSONDecodeError, TypeError):
                    pass
            status = dep_entry.get("status") or meta.get("status", "proposed")
            subtasks.append(
                {
                    "id": target_id,
                    "title": dep_entry.get("title", ""),
                    "status": status,
                    "priority": meta.get("priority", "medium"),
                    "kind": meta.get("kind", ""),
                    "effort": meta.get("effort", ""),
                    "rank": meta.get("rank", 0),
                }
            )

        # Also check backlinks: items that link to this epic via subtask_of
        # get_backlinks returns the inverse_relation, so we look for "has_subtask"
        for link in db.get_backlinks(epic_id, kb_name, readable_kbs=readable_kbs):
            if link.get("relation") != "has_subtask":
                continue
            target_id = link.get("id", "")
            # Skip if already found via outlinks
            if any(s["id"] == target_id for s in subtasks):
                continue
            target_kb = link.get("kb_name", kb_name)
            dep_entry = self._readable_entry(db, target_id, target_kb, readable_kbs=readable_kbs)
            if not dep_entry:
                continue
            if dep_entry.get("entry_type") != "backlog_item":
                continue
            meta = {}
            if dep_entry.get("metadata"):
                try:
                    meta = (
                        json.loads(dep_entry["metadata"])
                        if isinstance(dep_entry["metadata"], str)
                        else dep_entry["metadata"]
                    )
                except (json.JSONDecodeError, TypeError):
                    pass
            status = dep_entry.get("status") or meta.get("status", "proposed")
            subtasks.append(
                {
                    "id": target_id,
                    "title": dep_entry.get("title", ""),
                    "status": status,
                    "priority": meta.get("priority", "medium"),
                    "kind": meta.get("kind", ""),
                    "effort": meta.get("effort", ""),
                    "rank": meta.get("rank", 0),
                }
            )

        total = len(subtasks)
        done = sum(1 for s in subtasks if s["status"] in self._RESOLVED_STATUSES)
        in_progress = sum(1 for s in subtasks if s["status"] == "in_progress")
        pct = round(done / total * 100) if total > 0 else 0

        by_status: dict[str, list[dict[str, Any]]] = {}
        for s in subtasks:
            by_status.setdefault(s["status"], []).append(s)

        return {
            "subtasks": subtasks,
            "total": total,
            "done": done,
            "in_progress": in_progress,
            "completion_pct": pct,
            "by_status": by_status,
        }

    def _check_no_open_blockers(
        self, db, item_id: str, kb_name: str, *, readable_kbs: set[str] | None
    ) -> dict[str, Any] | None:
        """Return a failure dict if the item has unresolved blockers, else None."""
        dep_status = self._get_dependency_status(db, item_id, kb_name, readable_kbs=readable_kbs)
        if dep_status["is_blocked"]:
            unresolved = [d for d in dep_status["blocked_by"] if not d["resolved"]]
            ids = ", ".join(d["id"] for d in unresolved)
            return {
                "entry_id": item_id,
                "kb_name": kb_name,
                "rule": "rubric_violation",
                "severity": "warning",
                "message": f"Item has unresolved blockers: {ids}",
            }
        return None

    def _evaluate_gate(
        self,
        db,
        board_config: dict[str, Any],
        to_status: str,
        row,
        meta: dict[str, Any],
        *,
        readable_kbs: set[str] | None,
    ) -> dict[str, Any] | None:
        """Evaluate quality gate criteria for a status transition.

        Returns gate result dict or None if no gate is configured for this status.
        `readable_kbs` bounds the blocker check (see `_get_dependency_status`).
        """
        gates = board_config.get("gates", {})
        gate_config = gates.get(to_status)
        if not gate_config:
            return None

        from .board import BoardConfigError, check_criterion, evaluating, gate_checker

        # `board.load_board_config` has validated the config; these checks are
        # the gate's own, so it never records a criterion it could not run as
        # passed, nor reads an unknown policy as `warn` (#1538).
        policy = gate_config.get("policy", "warn")
        if policy not in ("warn", "enforce"):
            raise BoardConfigError("has a gate whose 'policy' is not 'warn' or 'enforce'")

        criteria_results = []
        all_checkers_passed = True
        entry_dict: dict[str, Any] | None = None

        for n, criterion in enumerate(gate_config.get("criteria", []), 1):
            where = f"criterion {n} of the gate for this status"
            check_criterion(where, criterion)
            crit_type = criterion.get("type", "checker")
            text = criterion.get("text", "")
            hint = criterion.get("hint")

            if crit_type in ("judgment", "agent_responsibility"):
                result = {"text": text, "passed": True, "type": crit_type}
                if hint:
                    result["hint"] = hint
                criteria_results.append(result)
                continue

            # Checker-based criterion (check_criterion refused one with none)
            checker_name = criterion["checker"]

            # Special case: no_open_blockers needs DB access
            if checker_name == "no_open_blockers":
                item_id = row["id"] if isinstance(row, dict) else row["id"]
                kb_name = row["kb_name"] if isinstance(row, dict) else row["kb_name"]
                # Not inside `evaluating`: the lookup reads the KB's index, not
                # board.yaml, so a failure of it keeps its own error and
                # `retryable` (as `sw_claim`'s earlier lookup does) and is never
                # reported as a problem in the file (#1585).
                failure = self._check_no_open_blockers(
                    db, item_id, kb_name, readable_kbs=readable_kbs
                )
                passed = failure is None
                result = {"text": text, "passed": passed, "type": "checker"}
                if not passed:
                    result["message"] = failure["message"]
                    all_checkers_passed = False
                criteria_results.append(result)
                continue

            # Standard named checker (check_criterion refused an unknown one)
            checker_fn = gate_checker(checker_name)

            # The entry a checker sees, built as QA builds it (#1587): the
            # item's fields wherever the index keeps them, from the row's own
            # metadata (`meta` is the same bag, parsed by the caller). Not
            # inside `evaluating`: the builder reads the KB's index, not
            # board.yaml, so a failure keeps its own error (#1585).
            if entry_dict is None:
                from pyrite.services.checker_entry import checker_entry

                entry_dict = checker_entry(db, row)

            params = criterion.get("params")
            # Three outcomes: a failure row, None because it holds, or a
            # refusal because it could not be evaluated on this item.
            with evaluating(where):
                failure = checker_fn(entry_dict, None, params)
            passed = failure is None
            result = {"text": text, "passed": passed, "type": "checker"}
            if not passed:
                result["message"] = failure.get("message", "")
                all_checkers_passed = False
            if hint:
                result["hint"] = hint
            criteria_results.append(result)

        return {
            "gate_name": gate_config.get("name", to_status),
            "policy": policy,
            "passed": all_checkers_passed,
            "criteria": criteria_results,
        }

    def _board_config(
        self,
        db,
        kb_name: object,
        *,
        readable_kbs: set[str] | None,
        unnamed_gives_defaults: bool = False,
    ):
        """The board config of the KB ``kb_name`` names: the one path to
        ``board.load_board_config`` (#1538).

        The KB goes through the one resolver (config, the registry, then the
        index's ``kb`` table), so the file read is the resolved KB's own root
        and nowhere else. A name that does not resolve is ``KBNotFoundError``.
        A call naming no KB is refused, except for the cross-KB views
        (``unnamed_gives_defaults``), which answer from the built-in defaults
        and read no file. A ``board.yaml`` that cannot be loaded is
        ``BoardConfigError``; nothing here catches it."""
        from pyrite.exceptions import ValidationError
        from pyrite.services.access_policy import named_kb
        from pyrite.services.kb_resolver import resolve_kb

        from .board import default_board_config, load_board_config

        if named_kb(kb_name) is None:
            if unnamed_gives_defaults:
                return default_board_config()
            raise ValidationError(
                "This tool needs a KB: a board config is read from a KB's own root."
            )
        # The caller's readable set: a KB it may not read is not found, as
        # at dispatch; the resolved KB's root holds its board.yaml.
        kb = resolve_kb(self._get_config(), kb_name, readable_kbs=readable_kbs, db=db)
        return load_board_config(kb)

    def _mcp_check_ready(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """Check Definition of Ready for a backlog item without claiming it."""
        import json

        db, should_close = self._get_db()
        item_id = args["item_id"]
        kb_name = args.get("kb_name")

        try:
            query = (
                "SELECT * FROM entry WHERE id = ? AND kb_name = ? AND entry_type = 'backlog_item'"
            )
            row = db._raw_conn.execute(query, (item_id, kb_name)).fetchone()
            if not row:
                return {
                    "error": f"Backlog item '{item_id}' not found in KB '{kb_name}'",
                    "error_code": "ENTRY_NOT_FOUND",
                }

            meta = {}
            if row["metadata"]:
                try:
                    meta = json.loads(row["metadata"])
                except (json.JSONDecodeError, TypeError):
                    pass

            status = row["status"] or meta.get("status", "proposed")
            priority = row["priority"] or meta.get("priority", "medium")

            board_config = self._board_config(db, kb_name, readable_kbs=readable_kbs)
            gate_result = self._evaluate_gate(
                db, board_config, "in_progress", row, meta, readable_kbs=readable_kbs
            )

            return {
                "item_id": item_id,
                "title": row["title"],
                "status": status,
                "priority": priority,
                "effort": meta.get("effort", ""),
                "ready": gate_result["passed"] if gate_result else True,
                "gate": gate_result,
            }
        finally:
            if should_close:
                db.close()

    def _mcp_refine(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """Scan backlog for DoR readiness gaps, sorted by priority."""
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")
        status_filter = args.get("status")

        try:
            query = "SELECT * FROM entry WHERE entry_type = 'backlog_item' AND kb_name = ?"
            params: list = [kb_name]
            query += " ORDER BY created_at ASC"

            rows = db._raw_conn.execute(query, params).fetchall()

            board_config = self._board_config(db, kb_name, readable_kbs=readable_kbs)
            priority_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}

            not_ready_items: list[dict[str, Any]] = []
            ready_items: list[dict[str, Any]] = []

            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass

                status = row["status"] or meta.get("status", "proposed")

                # Only check proposed/accepted items
                if status not in ("proposed", "accepted"):
                    continue
                if status_filter and status != status_filter:
                    continue

                priority = row["priority"] or meta.get("priority", "medium")
                gate_result = self._evaluate_gate(
                    db, board_config, "in_progress", row, meta, readable_kbs=readable_kbs
                )
                is_ready = gate_result["passed"] if gate_result else True

                item = {
                    "id": row["id"],
                    "title": row["title"],
                    "status": status,
                    "priority": priority,
                    "effort": meta.get("effort", ""),
                    "ready": is_ready,
                    "gate": gate_result,
                    "_rank": priority_rank.get(priority, 2),
                }

                if is_ready:
                    ready_items.append(item)
                else:
                    not_ready_items.append(item)

            # Sort each group by priority rank (already sorted by age from query)
            not_ready_items.sort(key=lambda x: x["_rank"])
            ready_items.sort(key=lambda x: x["_rank"])

            # Strip internal sort key
            for item in not_ready_items + ready_items:
                del item["_rank"]

            all_items = not_ready_items + ready_items
            return {
                "summary": {
                    "total": len(all_items),
                    "ready": len(ready_items),
                    "not_ready": len(not_ready_items),
                },
                "items": all_items,
            }
        finally:
            if should_close:
                db.close()

    _CONTEXT_PREVIEW_LEN = 200

    @staticmethod
    def _context_row(
        link: dict[str, Any],
        entry: dict[str, Any] | None,
        *,
        via: str | None = None,
    ) -> dict[str, Any]:
        """Build one row for a `_context_buckets` bucket (#1863).

        Shortened previews carry ADR-0034 truncation markers (`body_truncated`,
        `body_length`). Work logs include their structured fields whole so a
        reviewer does not need a second `get` per log.
        """
        import json

        entry_type = link.get("entry_type", "")
        body = (entry.get("body", "") or "") if entry else ""
        limit = SoftwareKBPlugin._CONTEXT_PREVIEW_LEN
        row: dict[str, Any] = {
            "id": link.get("id", ""),
            "title": link.get("title", ""),
            "entry_type": entry_type,
            "relation": link.get("relation", ""),
            "body_preview": body[:limit] if body else "",
        }
        if len(body) > limit:
            row["body_truncated"] = True
            row["body_length"] = len(body)
        if via:
            row["via"] = via
        if entry_type == "work_log" and entry:
            meta: dict[str, Any] = {}
            raw_meta = entry.get("metadata")
            if isinstance(raw_meta, dict):
                meta = raw_meta
            elif isinstance(raw_meta, str) and raw_meta:
                try:
                    parsed = json.loads(raw_meta)
                    if isinstance(parsed, dict):
                        meta = parsed
                except (json.JSONDecodeError, TypeError):
                    meta = {}
            date_val = entry.get("date") or meta.get("date")
            if date_val:
                row["date"] = date_val
            for field_name in ("decisions", "rejected", "open_questions"):
                val = meta.get(field_name)
                if val:
                    row[field_name] = val
        return row

    @staticmethod
    def _context_buckets(
        db,
        item_id: str,
        kb_name: str,
        dep_status: dict[str, Any],
        *,
        readable_kbs: set[str] | None,
    ) -> dict[str, list]:
        """Group context for both the full bundle and pull-next's preview.

        Keep both link directions and duplicate links for direct edges,
        excluding the ids already classified as dependencies by the existing
        dependency rules. Then walk one hop from each linked component to
        include ADRs governing that component (labelled `via: <component>`),
        deduplicating against direct ADRs and respecting `readable_kbs` (#1863).
        """
        outlinks = db.get_outlinks(item_id, kb_name, readable_kbs=readable_kbs)
        backlinks = db.get_backlinks(item_id, kb_name, readable_kbs=readable_kbs)
        dep_link_ids = {d["id"] for d in dep_status["blocked_by"]} | {
            d["id"] for d in dep_status["blocks"]
        }

        # Categorize by entry_type
        buckets: dict[str, list] = {
            "adrs": [],
            "components": [],
            "validations": [],
            "conventions": [],
            "milestones": [],
            "work_logs": [],
            "related": [],
        }
        type_to_bucket = {
            "adr": "adrs",
            "component": "components",
            "programmatic_validation": "validations",
            "development_convention": "conventions",
            "milestone": "milestones",
            "work_log": "work_logs",
        }

        seen_adr_keys: set[tuple[str, str]] = set()
        seen_components: set[tuple[str, str]] = set()
        component_refs: list[tuple[str, str]] = []

        for link in outlinks + backlinks:
            # Skip dependency links — they go in the dependencies bucket
            if link.get("id", "") in dep_link_ids:
                continue
            entry_type = link.get("entry_type", "")
            bucket = type_to_bucket.get(entry_type, "related")
            link_kb = link["kb_name"]
            link_id = link["id"]
            entry = SoftwareKBPlugin._readable_entry(
                db, link_id, link_kb, readable_kbs=readable_kbs
            )
            buckets[bucket].append(SoftwareKBPlugin._context_row(link, entry))
            if entry_type == "adr":
                seen_adr_keys.add((link_kb, link_id))
            elif entry_type == "component":
                comp_key = (link_kb, link_id)
                if comp_key not in seen_components:
                    seen_components.add(comp_key)
                    component_refs.append(comp_key)

        # Second hop: ADRs linked (in either direction) to any readable component
        # the item touches. Stops at one hop and respects readable_kbs on every read.
        for comp_kb, comp_id in component_refs:
            if readable_kbs is not None and comp_kb not in readable_kbs:
                continue
            comp_out = db.get_outlinks(comp_id, comp_kb, readable_kbs=readable_kbs)
            comp_back = db.get_backlinks(comp_id, comp_kb, readable_kbs=readable_kbs)
            for adr_link in comp_out + comp_back:
                if adr_link.get("entry_type", "") != "adr":
                    continue
                adr_kb = adr_link["kb_name"]
                adr_id = adr_link["id"]
                adr_key = (adr_kb, adr_id)
                if adr_key in seen_adr_keys:
                    continue
                adr_entry = SoftwareKBPlugin._readable_entry(
                    db, adr_id, adr_kb, readable_kbs=readable_kbs
                )
                if adr_entry is None:
                    continue
                seen_adr_keys.add(adr_key)
                buckets["adrs"].append(
                    SoftwareKBPlugin._context_row(adr_link, adr_entry, via=comp_id)
                )

        return buckets

    def _mcp_context_for_item(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """Assemble full context bundle for a backlog item.

        Its linked entries and dependencies come from any KB, so they are
        read within the caller's readable set (P-R4, P-R5).
        """
        import json

        db, should_close = self._get_db()
        item_id = args["item_id"]
        kb_name = args["kb_name"]

        try:
            # Get the item itself
            entry = db.get_entry(item_id, kb_name)
            if not entry:
                return {
                    "error": f"Entry '{item_id}' not found in KB '{kb_name}'",
                    "error_code": "ENTRY_NOT_FOUND",
                }

            meta = {}
            if entry.get("metadata"):
                try:
                    meta = (
                        json.loads(entry["metadata"])
                        if isinstance(entry["metadata"], str)
                        else entry.get("metadata", {})
                    )
                except (json.JSONDecodeError, TypeError):
                    pass

            item_info = {
                "id": entry["id"],
                "title": entry["title"],
                "status": entry.get("status") or meta.get("status", "proposed"),
                "kind": meta.get("kind", ""),
                "priority": entry.get("priority") or meta.get("priority", "medium"),
                "body": entry.get("body", ""),
            }

            dep_status = self._get_dependency_status(
                db, item_id, kb_name, readable_kbs=readable_kbs
            )
            buckets = self._context_buckets(
                db, item_id, kb_name, dep_status, readable_kbs=readable_kbs
            )

            dependencies = {
                "blocked_by": dep_status["blocked_by"],
                "blocks": dep_status["blocks"],
                "is_blocked": dep_status["is_blocked"],
            }

            # Surface review history from the item's frontmatter `reviews` list
            # (#2362), falling back to legacy index rows (labelled `source: "index"`)
            # until 0.29. A failed fallback read raises so a damaged index does
            # not answer as if the item had no reviews (#2293).
            reviews = _item_reviews(db, item_id, kb_name, meta)

            return {"item": item_info, "dependencies": dependencies, "reviews": reviews, **buckets}
        finally:
            if should_close:
                db.close()

    def _mcp_pull_next(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """Recommend next work item based on priority and WIP limits."""
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")

        try:
            # Load board config for WIP limits
            board_config = self._board_config(
                db, kb_name, readable_kbs=readable_kbs, unnamed_gives_defaults=True
            )

            # Count in_progress items and find WIP limit
            ip_query = "SELECT COUNT(*) as cnt FROM entry WHERE entry_type = 'backlog_item'"
            ip_clause, ip_scope = kb_scope_clause("kb_name", kb_name, readable_kbs)
            ip_query += ip_clause
            ip_params = list(ip_scope)
            ip_query += " AND status = 'in_progress'"
            ip_count = db._raw_conn.execute(ip_query, ip_params).fetchone()["cnt"]

            wip_limit = None
            wip_policy = board_config.get("wip_policy", "warn")
            for lane in board_config["lanes"]:
                if "in_progress" in lane.get("statuses", []):
                    wip_limit = lane.get("wip_limit")
                    break

            wip_status = {
                "current": ip_count,
                "limit": wip_limit,
                "policy": wip_policy,
            }

            # Check if over WIP limit with enforce policy
            if wip_limit is not None and ip_count >= wip_limit and wip_policy == "enforce":
                return {
                    "recommendation": None,
                    "reason": "WIP limit reached",
                    "wip_status": wip_status,
                }

            # Query accepted items, rank by priority then created_at
            query = "SELECT * FROM entry WHERE entry_type = 'backlog_item'"
            clause, scope_params = kb_scope_clause("kb_name", kb_name, readable_kbs)
            query += clause
            params = list(scope_params)
            query += " ORDER BY created_at ASC"

            rows = db._raw_conn.execute(query, params).fetchall()

            priority_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
            candidates = []
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                status = row["status"] or meta.get("status", "proposed")
                if status != "accepted":
                    continue
                priority = row["priority"] or meta.get("priority", "medium")
                item_rank = int(meta.get("rank", 0))
                candidates.append(
                    {
                        "id": row["id"],
                        "kb_name": row["kb_name"],
                        "title": row["title"],
                        "kind": meta.get("kind", ""),
                        "priority": priority,
                        "effort": meta.get("effort", ""),
                        "rank": item_rank,
                        "_rank": priority_rank.get(priority, 2),
                        "_created": row["created_at"] or "",
                    }
                )

            # Sort by priority band, then ranked before unranked, then rank, then created_at
            candidates.sort(
                key=lambda c: (
                    c["_rank"],
                    0 if c["rank"] else 1,
                    c["rank"],
                    c["_created"],
                )
            )

            if not candidates:
                return {
                    "recommendation": None,
                    "reason": "No accepted items available",
                    "wip_status": wip_status,
                }

            # Filter out blocked candidates
            blocked_items = []
            top = None
            for candidate in candidates:
                dep = self._get_dependency_status(
                    db, candidate["id"], candidate["kb_name"], readable_kbs=readable_kbs
                )
                if dep["is_blocked"]:
                    blocked_items.append(
                        {
                            "id": candidate["id"],
                            "title": candidate["title"],
                            "blocked_by": [d["id"] for d in dep["blocked_by"] if not d["resolved"]],
                        }
                    )
                elif top is None:
                    top = candidate
                    top_dependencies = dep

            if top is None:
                return {
                    "recommendation": None,
                    "reason": "All accepted items are blocked by dependencies",
                    "blocked_items": blocked_items,
                    "wip_status": wip_status,
                }

            buckets = self._context_buckets(
                db, top["id"], top["kb_name"], top_dependencies, readable_kbs=readable_kbs
            )

            result = {
                "recommendation": {
                    "id": top["id"],
                    "kb_name": top["kb_name"],
                    "title": top["title"],
                    "kind": top["kind"],
                    "priority": top["priority"],
                    "effort": top["effort"],
                },
                "context_preview": {
                    "adr_count": len(buckets["adrs"]),
                    "component_count": len(buckets["components"]),
                    "validation_count": len(buckets["validations"]),
                },
                "wip_status": wip_status,
            }
            if blocked_items:
                result["blocked_items"] = blocked_items
            return result
        finally:
            if should_close:
                db.close()

    def _mcp_claim(
        self,
        args: dict[str, Any],
        *,
        readable_kbs: set[str] | None = None,
    ) -> dict[str, Any]:
        """Claim a backlog item: transition to in_progress and set the
        assignee, a person argument the dispatcher has set from the session."""
        import json

        from .workflows import BACKLOG_WORKFLOW, claim_refusal, get_allowed_transitions

        assignee = args["assignee"]
        db, should_close = self._get_db()
        item_id = args["item_id"]
        kb_name = args.get("kb_name")

        try:
            # Get current entry
            query = (
                "SELECT * FROM entry WHERE id = ? AND kb_name = ? AND entry_type = 'backlog_item'"
            )
            row = db._raw_conn.execute(query, (item_id, kb_name)).fetchone()
            if not row:
                return {
                    "claimed": False,
                    "error": f"Backlog item '{item_id}' not found in KB '{kb_name}'",
                }

            meta = {}
            if row["metadata"]:
                try:
                    meta = json.loads(row["metadata"])
                except (json.JSONDecodeError, TypeError):
                    pass

            current_status = row["status"] or meta.get("status", "proposed")

            # Check dependencies before allowing claim; a blocker the caller
            # cannot read is unresolved and untitled, as a missing one is.
            dep_status = self._get_dependency_status(
                db, item_id, kb_name, readable_kbs=readable_kbs
            )
            if dep_status["is_blocked"]:
                unresolved = [d for d in dep_status["blocked_by"] if not d["resolved"]]
                return {
                    "claimed": False,
                    "error": "Item has unresolved dependencies",
                    "unresolved_dependencies": [
                        {"id": d["id"], "title": d["title"], "status": d["status"]}
                        for d in unresolved
                    ],
                }

            # Only the Ready lane is claimed; rework is a named transition (#2364)
            refusal = claim_refusal(current_status)
            if refusal:
                return {
                    "claimed": False,
                    "error": refusal,
                    "current_status": current_status,
                    # `in_progress` is a move, not a claim: the message names it
                    "allowed_transitions": [
                        t["to"]
                        for t in get_allowed_transitions(BACKLOG_WORKFLOW, current_status, "write")
                        if t["to"] != "in_progress"
                    ],
                }

            # Evaluate DoR gate
            board_config = self._board_config(db, kb_name, readable_kbs=readable_kbs)
            gate_result = self._evaluate_gate(
                db, board_config, "in_progress", row, meta, readable_kbs=readable_kbs
            )
            if gate_result and not gate_result["passed"] and gate_result["policy"] == "enforce":
                return {"claimed": False, "error": "Gate check failed", "gate": gate_result}

            # Use KBService CAS pattern
            from pyrite.services.kb_service import KBService

            config = self._get_config()
            svc = KBService(config, db)
            result = svc.claim_entry(
                item_id,
                kb_name,
                assignee,
                from_status=current_status,
                to_status="in_progress",
            )
            if gate_result:
                result["gate"] = gate_result
            return result
        finally:
            if should_close:
                db.close()

    def _mcp_submit(self, args: dict[str, Any]) -> dict[str, Any]:
        """Submit an in-progress backlog item for review."""
        import json

        from .workflows import BACKLOG_WORKFLOW, can_transition, get_allowed_transitions

        db, should_close = self._get_db()
        item_id = args["item_id"]
        kb_name = args["kb_name"]

        try:
            # Get current entry
            query = (
                "SELECT * FROM entry WHERE id = ? AND kb_name = ? AND entry_type = 'backlog_item'"
            )
            row = db._raw_conn.execute(query, (item_id, kb_name)).fetchone()
            if not row:
                return {
                    "submitted": False,
                    "error": f"Backlog item '{item_id}' not found in KB '{kb_name}'",
                }

            meta = {}
            if row["metadata"]:
                try:
                    meta = json.loads(row["metadata"])
                except (json.JSONDecodeError, TypeError):
                    pass

            current_status = row["status"] or meta.get("status", "proposed")

            # Validate transition
            if not can_transition(BACKLOG_WORKFLOW, current_status, "review", "write"):
                allowed = get_allowed_transitions(BACKLOG_WORKFLOW, current_status, "write")
                return {
                    "submitted": False,
                    "error": f"Cannot transition from '{current_status}' to 'review'",
                    "current_status": current_status,
                    "allowed_transitions": [t["to"] for t in allowed],
                }

            # Use KBService CAS — preserve current assignee
            from pyrite.services.kb_service import KBService

            config = self._get_config()
            svc = KBService(config, db)
            current_assignee = row["assignee"] or meta.get("assignee", "")
            cas_result = svc.claim_entry(
                item_id,
                kb_name,
                current_assignee,
                from_status=current_status,
                to_status="review",
            )

            if not cas_result.get("claimed"):
                return {
                    "submitted": False,
                    "error": cas_result.get("error", "CAS transition failed"),
                }

            return {
                "submitted": True,
                "id": item_id,
                "new_status": "review",
            }
        finally:
            if should_close:
                db.close()

    def _mcp_transition(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """Transition a backlog item to a new status."""
        import json

        from .workflows import (
            BACKLOG_WORKFLOW,
            can_transition,
            get_allowed_transitions,
            requires_reason,
        )

        db, should_close = self._get_db()
        item_id = args["item_id"]
        kb_name = args.get("kb_name")
        to_status = args["to_status"]
        reason = args.get("reason")

        try:
            query = (
                "SELECT * FROM entry WHERE id = ? AND kb_name = ? AND entry_type = 'backlog_item'"
            )
            row = db._raw_conn.execute(query, (item_id, kb_name)).fetchone()
            if not row:
                return {
                    "transitioned": False,
                    "error": f"Backlog item '{item_id}' not found in KB '{kb_name}'",
                }

            meta = {}
            if row["metadata"]:
                try:
                    meta = json.loads(row["metadata"])
                except (json.JSONDecodeError, TypeError):
                    pass

            current_status = row["status"] or meta.get("status", "proposed")

            # Validate transition
            if not can_transition(BACKLOG_WORKFLOW, current_status, to_status, "write"):
                allowed = get_allowed_transitions(BACKLOG_WORKFLOW, current_status, "write")
                return {
                    "transitioned": False,
                    "error": f"Cannot transition from '{current_status}' to '{to_status}'",
                    "current_status": current_status,
                    "allowed_transitions": [t["to"] for t in allowed],
                }

            # Check if reason is required
            if requires_reason(BACKLOG_WORKFLOW, current_status, to_status) and not reason:
                return {
                    "transitioned": False,
                    "error": f"Reason is required for transition from '{current_status}' to '{to_status}'",
                }

            # Evaluate quality gate
            board_config = self._board_config(db, kb_name, readable_kbs=readable_kbs)
            gate_result = self._evaluate_gate(
                db, board_config, to_status, row, meta, readable_kbs=readable_kbs
            )
            if gate_result and not gate_result["passed"] and gate_result["policy"] == "enforce":
                return {
                    "transitioned": False,
                    "error": "Gate check failed",
                    "gate": gate_result,
                }

            # Use KBService CAS pattern — preserve current assignee
            from pyrite.services.kb_service import KBService

            config = self._get_config()
            svc = KBService(config, db)
            current_assignee = row["assignee"] or meta.get("assignee", "")
            cas_result = svc.claim_entry(
                item_id,
                kb_name,
                current_assignee,
                from_status=current_status,
                to_status=to_status,
            )

            if not cas_result.get("claimed"):
                return {
                    "transitioned": False,
                    "error": cas_result.get("error", "CAS transition failed"),
                }

            result = {
                "transitioned": True,
                "id": item_id,
                "old_status": current_status,
                "new_status": to_status,
                "reason": reason,
            }
            if gate_result:
                result["gate"] = gate_result
            return result
        finally:
            if should_close:
                db.close()

    def _mcp_review(
        self,
        args: dict[str, Any],
        *,
        readable_kbs: set[str] | None = None,
    ) -> dict[str, Any]:
        """Record review outcome for a backlog item in review status. The
        reviewer is a person argument the dispatcher has set from the session."""
        import json

        from .workflows import BACKLOG_WORKFLOW, can_transition, get_allowed_transitions

        reviewer = args["reviewer"]
        db, should_close = self._get_db()
        item_id = args["item_id"]
        kb_name = args.get("kb_name")
        outcome = args["outcome"]
        feedback = args.get("feedback")

        if outcome not in BACKLOG_REVIEW_OUTCOMES:
            allowed_outcomes = ", ".join(BACKLOG_REVIEW_OUTCOMES)
            if should_close:
                db.close()
            return {
                "reviewed": False,
                "error": f"Invalid review outcome '{outcome}': expected one of {allowed_outcomes}",
                "error_code": "VALIDATION_FAILED",
            }

        try:
            # Get current entry
            query = (
                "SELECT * FROM entry WHERE id = ? AND kb_name = ? AND entry_type = 'backlog_item'"
            )
            row = db._raw_conn.execute(query, (item_id, kb_name)).fetchone()
            if not row:
                return {
                    "reviewed": False,
                    "error": f"Backlog item '{item_id}' not found in KB '{kb_name}'",
                }

            meta = {}
            if row["metadata"]:
                try:
                    meta = json.loads(row["metadata"])
                except (json.JSONDecodeError, TypeError):
                    pass

            current_status = row["status"] or meta.get("status", "proposed")

            if current_status != "review":
                return {
                    "reviewed": False,
                    "error": f"Item is in '{current_status}' status, not 'review'",
                    "current_status": current_status,
                }

            # Determine target status
            target = "done" if outcome == "approved" else "in_progress"

            # Validate workflow transition
            if not can_transition(BACKLOG_WORKFLOW, "review", target, "write"):
                allowed = get_allowed_transitions(BACKLOG_WORKFLOW, "review", "write")
                return {
                    "reviewed": False,
                    "error": f"Cannot transition from 'review' to '{target}'",
                    "allowed_transitions": [t["to"] for t in allowed],
                }

            # For changes_requested, feedback is required (workflow requires_reason)
            if outcome == "changes_requested" and not feedback:
                return {
                    "reviewed": False,
                    "error": "Feedback is required when requesting changes",
                }

            # Evaluate DoD gate when approving (transition to done)
            gate_result = None
            if target == "done":
                board_config = self._board_config(db, kb_name, readable_kbs=readable_kbs)
                gate_result = self._evaluate_gate(
                    db, board_config, "done", row, meta, readable_kbs=readable_kbs
                )
                if gate_result and not gate_result["passed"] and gate_result["policy"] == "enforce":
                    return {
                        "reviewed": False,
                        "error": "DoD gate check failed",
                        "gate": gate_result,
                    }

            # Use KBService CAS pattern — pass current assignee to preserve it,
            # and append the review record to frontmatter in the same atomic write
            # (ADR-0029 amendment, #2362).
            from datetime import datetime

            from pyrite.services.kb_service import KBService, append_op

            review_item: dict[str, Any] = {
                "date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "reviewer": reviewer,
                "outcome": outcome,
            }
            if feedback:
                review_item["feedback"] = feedback

            config = self._get_config()
            svc = KBService(config, db)
            current_assignee = row["assignee"] or meta.get("assignee", "")
            cas_result = svc.claim_entry(
                item_id,
                kb_name,
                current_assignee,
                from_status="review",
                to_status=target,
                ops=[append_op("reviews", review_item)],
            )

            if not cas_result.get("claimed"):
                return {
                    "reviewed": False,
                    "error": cas_result.get("error", "CAS transition failed"),
                }

            result: dict[str, Any] = {
                "reviewed": True,
                "id": item_id,
                "outcome": outcome,
                "new_status": target,
                "review": review_item,
                # Deprecated: verdicts live in frontmatter so no DB row id exists.
                # Kept as null until 0.28 (docs/json-contracts.md).
                "review_id": None,
            }
            if gate_result:
                result["gate"] = gate_result
            return result
        finally:
            if should_close:
                db.close()

    def _export_reviews(
        self,
        kb_name: str | None = None,
        *,
        dry_run: bool = False,
        readable_kbs: frozenset[str] | None,
    ) -> dict[str, Any]:
        """Export legacy index-only backlog item reviews into item files (#2362).

        Reads rows from the SQLite `review` table whose entry is a `backlog_item`,
        deduplicates against any reviews already in the item's frontmatter, and
        appends missing entries via `KBService.apply_operations`. Idempotent.
        """
        import json

        from pyrite.services.kb_resolver import resolve_kb
        from pyrite.services.kb_service import KBService, append_op

        db, should_close = self._get_db()
        try:
            config = self._get_config()
            if kb_name:
                resolve_kb(config, kb_name, readable_kbs=readable_kbs, db=db)

            sql = (
                "SELECT r.id, r.entry_id, r.kb_name, r.reviewer, r.result, "
                "r.details, r.created_at, e.metadata "
                "FROM review r "
                "JOIN entry e ON e.id = r.entry_id AND e.kb_name = r.kb_name "
                "WHERE e.entry_type = 'backlog_item'"
            )
            params: dict[str, Any] = {}
            if kb_name:
                sql += " AND r.kb_name = :kb_name"
                params["kb_name"] = kb_name
            sql += " ORDER BY r.created_at ASC, r.id ASC"

            rows = db.execute_sql(sql, params)
            if readable_kbs is not None:
                rows = [r for r in rows if r["kb_name"] in readable_kbs]
            grouped: dict[tuple[str, str], tuple[dict[str, Any], list[dict[str, Any]]]] = {}
            for row in rows:
                key = (row["kb_name"], row["entry_id"])
                if key not in grouped:
                    meta: dict[str, Any] = {}
                    raw_meta = row.get("metadata")
                    if isinstance(raw_meta, dict):
                        meta = raw_meta
                    elif isinstance(raw_meta, str) and raw_meta:
                        try:
                            parsed = json.loads(raw_meta)
                            if isinstance(parsed, dict):
                                meta = parsed
                        except (json.JSONDecodeError, TypeError):
                            meta = {}
                    grouped[key] = (meta, [])
                legacy_item: dict[str, Any] = {
                    "date": _normalize_review_date(row.get("created_at")),
                    "reviewer": str(row.get("reviewer") or ""),
                    "outcome": str(row.get("result") or ""),
                }
                details_val = row.get("details")
                if details_val:
                    legacy_item["feedback"] = str(details_val)
                grouped[key][1].append(legacy_item)

            svc = KBService(config, db)
            exported_items = 0
            exported_reviews = 0
            skipped_items = 0
            item_reports: list[dict[str, Any]] = []
            failed: list[dict[str, Any]] = []

            for (item_kb, item_id), (meta, legacy_items) in grouped.items():
                existing_raw = meta.get("reviews")
                existing_keys = (
                    {_review_dedup_key(r) for r in existing_raw if isinstance(r, dict)}
                    if isinstance(existing_raw, list)
                    else set()
                )
                to_append: list[dict[str, Any]] = []
                seen_keys = set(existing_keys)
                for item in legacy_items:
                    dedup_key = _review_dedup_key(item)
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)
                    to_append.append(item)

                if not to_append:
                    skipped_items += 1
                    item_reports.append(
                        {
                            "kb_name": item_kb,
                            "id": item_id,
                            "reviews_exported": 0,
                            "status": "skipped",
                        }
                    )
                    continue

                if dry_run:
                    exported_items += 1
                    exported_reviews += len(to_append)
                    item_reports.append(
                        {
                            "kb_name": item_kb,
                            "id": item_id,
                            "reviews_exported": len(to_append),
                            "status": "would_export",
                        }
                    )
                    continue

                try:
                    svc.apply_operations(
                        item_id,
                        item_kb,
                        [append_op("reviews", item) for item in to_append],
                    )
                except PyriteError as exc:
                    failed.append(
                        {
                            "kb_name": item_kb,
                            "id": item_id,
                            "error": _safe_error(exc),
                            "error_code": exc.error_code,
                        }
                    )
                    continue

                exported_items += 1
                exported_reviews += len(to_append)
                item_reports.append(
                    {
                        "kb_name": item_kb,
                        "id": item_id,
                        "reviews_exported": len(to_append),
                        "status": "exported",
                    }
                )

            return {
                "dry_run": dry_run,
                "exported_items": exported_items,
                "exported_reviews": exported_reviews,
                "skipped_items": skipped_items,
                "failed_items": len(failed),
                "items": item_reports,
                "failed": failed,
            }
        finally:
            if should_close:
                db.close()

    def _mcp_create_backlog_item(self, args: dict[str, Any]) -> dict[str, Any]:
        """Create a new backlog item and persist it to the KB."""
        import re

        from pyrite.services.kb_service import KBService

        title = args["title"]
        kind = args["kind"]
        kb_name = args["kb_name"]
        priority = args.get("priority", "medium")
        body = args.get("body", "")
        effort = args.get("effort", "")
        tags = args.get("tags", [])

        # Generate slug-based entry ID
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        entry_id = slug

        db, should_close = self._get_db()
        try:
            config = self._get_config()
            svc = KBService(config, db)

            kwargs: dict[str, Any] = {
                "kind": kind,
                "priority": priority,
                "status": "proposed",
            }
            if effort:
                kwargs["effort"] = effort
            if tags:
                kwargs["tags"] = tags

            svc.create_entry(kb_name, entry_id, title, "backlog_item", body, **kwargs)

            return {
                "created": True,
                "id": entry_id,
                "title": title,
                "kind": kind,
                "priority": priority,
                "status": "proposed",
                "effort": effort,
            }
        except Exception as e:
            refused: dict[str, Any] = {"created": False, "error": _safe_error(e)}
            if isinstance(e, PyriteError):
                refused["error_code"] = e.error_code  # KB_NOT_FOUND, KB_READ_ONLY, ...
            return refused
        finally:
            if should_close:
                db.close()

    def _mcp_log(self, args: dict[str, Any]) -> dict[str, Any]:
        """Log a work session for a backlog item."""
        from datetime import datetime

        from pyrite.services.kb_service import KBService

        item_id = args["item_id"]
        kb_name = args["kb_name"]
        summary = args["summary"]
        decisions = args.get("decisions", "")
        rejected = args.get("rejected", "")
        open_questions = args.get("open_questions", "")

        db, should_close = self._get_db()
        try:
            entry = db.get_entry(item_id, kb_name)
            if not entry:
                return {
                    "created": False,
                    "error": f"Backlog item '{item_id}' not found in KB '{kb_name}'",
                }

            now = datetime.now(UTC)
            timestamp = now.strftime("%Y%m%dT%H%M%S")
            log_id = f"{item_id}-log-{timestamp}"
            date = now.strftime("%Y-%m-%d")

            frontmatter = {
                "type": "work_log",
                "item_id": item_id,
                "date": date,
            }
            if decisions:
                frontmatter["decisions"] = decisions
            if rejected:
                frontmatter["rejected"] = rejected
            if open_questions:
                frontmatter["open_questions"] = open_questions

            link = {
                "target": item_id,
                "relation": "session_for",
                "inverse": "has_session",
            }

            config = self._get_config()
            svc = KBService(config, db)
            kb_config = svc.require_kb(kb_name)
            saved = svc.create_entry(
                kb_name,
                log_id,
                f"Work session for {entry['title']}",
                "work_log",
                summary,
                links=[link],
                **{key: value for key, value in frontmatter.items() if key != "type"},
            )

            return {
                "created": True,
                "id": log_id,
                "item_id": item_id,
                "date": date,
                "frontmatter": frontmatter,
                "body": summary,
                "link": link,
                "filename": _saved_filename(kb_config, saved),
            }
        except PyriteError as exc:
            refused = {
                "created": False,
                "error": _safe_error(exc),
                "error_code": exc.error_code,
                **refusal_fields(exc),
            }
            if isinstance(exc, SchemaViolationError):
                schema = kb_config.kb_schema
                if "work_log" not in schema.types:
                    refused["suggestion"] = (
                        "Add work_log under types: in this KB's kb.yaml, with "
                        "subdirectory: work-logs/ and required: [title]."
                    )
            return refused
        finally:
            if should_close:
                db.close()
