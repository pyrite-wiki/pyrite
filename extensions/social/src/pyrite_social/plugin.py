"""Social KB plugin — Everything2-inspired community knowledge base for pyrite."""

import logging
from collections.abc import Callable
from typing import Any, ClassVar

from pyrite.exceptions import PyriteError, public_text, refusal_fields
from pyrite.plugins.capabilities import Capability
from pyrite.plugins.identity import CALLER, PERSON_ARGUMENTS
from pyrite.plugins.scoping import kb_scope_clause
from pyrite.services.body_bounds import MARKER_SCHEMAS

from .entry_types import UserProfileEntry, WriteupEntry
from .hooks import (
    after_delete_adjust_reputation,
    after_save_update_counts,
    before_save_author_check,
)
from .preset import SOCIAL_PRESET
from .tables import SOCIAL_TABLES
from .validators import validate_social

logger = logging.getLogger(__name__)
# Under `pyrite`, where configure_logging puts the handler: a record on this
# module's own logger would fall to the last-resort handler (#848).
_masked_log = logging.getLogger("pyrite.ext.social")


class SocialPlugin:
    """Social KB plugin for pyrite.

    Provides community-driven knowledge management with user-authored writeups,
    voting, reputation tracking, and author-only editing enforcement.
    """

    name = "social"
    # Tier A r1500 (Option B): declared plugin capabilities.
    capabilities: ClassVar[set[Capability]] = {
        Capability.SCHEMA,
        Capability.STORAGE,
        Capability.SURFACE,
        Capability.CONTEXT,
    }

    def __init__(self):
        self.ctx = None

    def set_context(self, ctx) -> None:
        """Receive shared dependencies from the plugin infrastructure."""
        self.ctx = ctx

    def get_entry_types(self) -> dict[str, type]:
        return {
            "writeup": WriteupEntry,
            "user_profile": UserProfileEntry,
        }

    def get_kb_types(self) -> list[str]:
        return ["social"]

    def get_cli_commands(self) -> list[tuple[str, Any]]:
        from .cli import social_app

        return [("social", social_app)]

    def get_mcp_tools(self, tier: str) -> dict[str, dict]:
        tools = {}

        # Read-tier tools
        if tier in ("read", "write", "admin"):
            tools["social_top"] = {
                "description": "Get highest-voted writeups in a social KB",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                        "period": {
                            "type": "string",
                            "enum": ["week", "month", "all"],
                            "description": "Time period (default: all)",
                        },
                        "limit": {"type": "integer", "description": "Max results (default 10)"},
                    },
                    "required": [],
                },
                "handler": self._mcp_top,
            }
            tools["social_newest"] = {
                "description": "Get most recent writeups in a social KB",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kb_name": {"type": "string", "description": "KB name (optional)"},
                        "limit": {"type": "integer", "description": "Max results (default 10)"},
                    },
                    "required": [],
                },
                "handler": self._mcp_newest,
            }
            tools["social_reputation"] = {
                "description": "Get reputation score for a user",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "user_id": {"type": "string", "description": "User ID"},
                    },
                    "required": ["user_id"],
                },
                "handler": self._mcp_reputation,
            }

        # Write-tier tools
        if tier in ("write", "admin"):
            tools["social_vote"] = {
                "description": "Vote on a writeup (up or down)",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        **MARKER_SCHEMAS,
                        "entry_id": {"type": "string", "description": "Entry ID to vote on"},
                        "kb_name": {"type": "string", "description": "KB name"},
                        "user_id": {
                            "type": "string",
                            "description": "Voter: the signed-in user over a session (leave it out; any other value is refused); required with no signed-in user",
                        },
                        "value": {
                            "type": "integer",
                            "enum": [1, -1],
                            "description": "Vote value: 1 (up) or -1 (down)",
                        },
                    },
                    "required": ["entry_id", "kb_name", "value"],
                },
                "locates_entry": {"id_args": ["entry_id"], "entry_type": "writeup"},
                "handler": self._mcp_vote,
                PERSON_ARGUMENTS: {"user_id": CALLER},
            }
            tools["social_post"] = {
                "annotations": {"destructiveHint": False},
                "description": "Create a new writeup in a social KB",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        **MARKER_SCHEMAS,
                        "kb_name": {"type": "string", "description": "Target KB"},
                        "title": {"type": "string", "description": "Writeup title"},
                        "body": {"type": "string", "description": "Writeup body (markdown)"},
                        "author_id": {
                            "type": "string",
                            "description": "Author: the signed-in user over a session (leave it out; any other value is refused); required with no signed-in user",
                        },
                        "writeup_type": {
                            "type": "string",
                            "enum": ["essay", "story", "review", "howto", "opinion"],
                            "description": "Writeup type (default: essay)",
                        },
                        "tags": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Tags",
                        },
                    },
                    "required": ["kb_name", "title", "body"],
                },
                "handler": self._mcp_post,
                PERSON_ARGUMENTS: {"author_id": CALLER},
            }

        return tools

    def get_db_tables(self) -> list[dict]:
        return SOCIAL_TABLES

    def get_hooks(self) -> dict[str, list[Callable]]:
        return {
            "before_save": [before_save_author_check],
            "after_save": [after_save_update_counts],
            "after_delete": [after_delete_adjust_reputation],
        }

    def get_validators(self) -> list[Callable]:
        return [validate_social]

    def get_kb_presets(self) -> dict[str, dict]:
        return {"social": SOCIAL_PRESET}

    # =========================================================================
    # MCP tool handlers
    # =========================================================================

    def _get_db(self):
        """Get DB from injected context, falling back to self-bootstrap."""
        if self.ctx is not None:
            return self.ctx.db, False  # db, should_close
        from pyrite.storage.database import PyriteDB

        return PyriteDB(self._get_config().settings.index_path), True

    def _get_config(self):
        """The server's config from the injected context; the process's own
        only when there is no context (the CLI). See the software-kb plugin."""
        if self.ctx is not None:
            return self.ctx.config
        from pyrite.config import load_config

        return load_config()

    def _mcp_top(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """Get highest-voted writeups."""
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")
        period = args.get("period", "all")
        limit = args.get("limit", 10)

        try:
            query = """
                SELECT e.id, e.title, e.kb_name, e.metadata,
                       COALESCE(SUM(v.value), 0) as score
                FROM entry e
                LEFT JOIN social_vote v ON e.id = v.entry_id AND e.kb_name = v.kb_name
                WHERE e.entry_type = 'writeup'
            """
            params: list = []
            clause, scope_params = kb_scope_clause("e.kb_name", kb_name, readable_kbs)
            query += clause
            params.extend(scope_params)
            if period == "week":
                query += " AND v.created_at >= datetime('now', '-7 days')"
            elif period == "month":
                query += " AND v.created_at >= datetime('now', '-30 days')"
            query += " GROUP BY e.id, e.kb_name ORDER BY score DESC LIMIT ?"
            params.append(limit)

            rows = db._raw_conn.execute(query, params).fetchall()
            results = []
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                results.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "kb_name": row["kb_name"],
                        "score": row["score"],
                        "author_id": meta.get("author_id", ""),
                    }
                )
            return {"count": len(results), "top": results}
        finally:
            if should_close:
                db.close()

    def _mcp_newest(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """Get most recent writeups."""
        import json

        db, should_close = self._get_db()
        kb_name = args.get("kb_name")
        limit = args.get("limit", 10)

        try:
            query = "SELECT * FROM entry WHERE entry_type = 'writeup'"
            params: list = []
            clause, scope_params = kb_scope_clause("kb_name", kb_name, readable_kbs)
            query += clause
            params.extend(scope_params)
            query += " ORDER BY created_at DESC LIMIT ?"
            params.append(limit)

            rows = db._raw_conn.execute(query, params).fetchall()
            results = []
            for row in rows:
                meta = {}
                if row["metadata"]:
                    try:
                        meta = json.loads(row["metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
                results.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "kb_name": row["kb_name"],
                        "author_id": meta.get("author_id", ""),
                        "writeup_type": meta.get("writeup_type", "essay"),
                        "created_at": str(row["created_at"] or ""),
                    }
                )
            return {"count": len(results), "newest": results}
        finally:
            if should_close:
                db.close()

    def _mcp_reputation(
        self, args: dict[str, Any], *, readable_kbs: set[str] | None = None
    ) -> dict[str, Any]:
        """Get user reputation, summed over the KBs the caller may read.

        Both parts are KB-derived: votes on the user's entries, and log
        adjustments recorded per KB. A scoped caller's sum covers only its
        readable set; log rows recorded without a KB (before the hooks kept
        one) cannot be placed, so they count only for an unscoped caller.
        """
        db, should_close = self._get_db()
        user_id = args["user_id"]

        try:
            vote_scope, vote_params = kb_scope_clause("v.kb_name", None, readable_kbs)
            row = db._raw_conn.execute(
                """SELECT COALESCE(SUM(v.value), 0) as total
                   FROM social_vote v
                   JOIN entry e ON v.entry_id = e.id AND v.kb_name = e.kb_name
                   WHERE json_extract(e.metadata, '$.author_id') = ?"""
                + vote_scope,
                (user_id, *vote_params),
            ).fetchone()
            vote_rep = row["total"] if row else 0

            log_scope, log_params = kb_scope_clause("kb_name", None, readable_kbs)
            log_row = db._raw_conn.execute(
                "SELECT COALESCE(SUM(delta), 0) as total FROM social_reputation_log WHERE user_id = ?"
                + log_scope,
                (user_id, *log_params),
            ).fetchone()
            log_rep = log_row["total"] if log_row else 0

            return {
                "user_id": user_id,
                "reputation": vote_rep + log_rep,
                "from_votes": vote_rep,
                "from_adjustments": log_rep,
            }
        finally:
            if should_close:
                db.close()

    def _mcp_vote(self, args: dict[str, Any]) -> dict[str, Any]:
        """Cast a vote on a writeup. `user_id` is a person argument
        (`PERSON_ARGUMENTS`): the dispatcher has set it from the session --
        ``user:<id>`` for a signed-in voter -- so one account holds one vote
        per entry and no other account's vote can be written."""
        from pyrite.exceptions import ValidationError
        from pyrite.services.access_policy import named_kb

        # The dispatcher resolves the entry's KB (`locates_entry`); a row is
        # never written for a KB named '' (#1310), whoever calls the handler.
        if named_kb(args.get("kb_name")) is None:
            raise ValidationError("kb_name is required: a row names the KB that holds the entry")
        from datetime import UTC, datetime

        voter = args["user_id"]
        db, should_close = self._get_db()

        try:
            now = datetime.now(UTC).isoformat()
            db._raw_conn.execute(
                """INSERT INTO social_vote (entry_id, kb_name, user_id, value, created_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(entry_id, kb_name, user_id)
                   DO UPDATE SET value = ?, created_at = ?""",
                (
                    args["entry_id"],
                    args["kb_name"],
                    voter,
                    args["value"],
                    now,
                    args["value"],
                    now,
                ),
            )
            db._raw_conn.commit()
            return {"voted": True, "entry_id": args["entry_id"], "value": args["value"]}
        finally:
            if should_close:
                db.close()

    def _mcp_post(self, args: dict[str, Any]) -> dict[str, Any]:
        """Create a new writeup through the KBService write pipeline (#391).

        Was: build a WriteupEntry, `KBRepository.save` then
        `IndexManager.index_entry` directly, skipping `KBService._prepare` --
        no exists check (an existing id was silently overwritten), no
        validators, no before/after-save hooks, and error responses carried no
        `error_code`. Now goes through `KBService.create_entry`, the same
        pipeline `software-kb`'s `_mcp_create_backlog_item` uses. `author_id`
        is a person argument the dispatcher has set from the session.
        """
        from pyrite.services.kb_service import KBService

        db, should_close = self._get_db()
        config = self._get_config()

        author = args["author_id"]
        kb_name = args["kb_name"]
        try:
            kb_config = config.require_kb(kb_name)  # the one resolver (#952)
        except PyriteError as e:
            return {"error": public_text(e), "error_code": e.error_code}

        try:
            svc = KBService(config, db)
            entry = svc.create_entry(
                kb_name,
                None,
                args["title"],
                "writeup",
                args["body"],
                author_id=author,
                writeup_type=args.get("writeup_type", "essay"),
                tags=args.get("tags", []),
            )
            from pyrite.storage.repository import KBRepository

            repo = KBRepository(kb_config)
            file_path = repo._resolve_file_path(entry, repo._infer_subdir(entry))
            from pyrite.utils.kb_files import location_for_caller, placed

            # Inside its KB for a network caller, absolute for the local
            # process (``kb_files.location_for_caller``).
            return placed(
                {"created": True, "entry_id": entry.id, "file_path": None},
                "file_path",
                location_for_caller(kb_config.path, file_path),
            )
        except PyriteError as e:
            code = getattr(e, "error_code", None) or "CREATE_FAILED"
            # A StorageError/PluginError/ConfigError (or a subclass that
            # doesn't set its own) can carry server-side detail in str(e) --
            # a real path, a driver's own text. public_message, when set, is
            # what every other transport already shows; the real detail
            # still reaches the log (ADR-0037 theme 2 round 2, item 1).
            message = public_text(e, log=_masked_log)
            return {"error": message, "error_code": code, **refusal_fields(e)}
        finally:
            if should_close:
                db.close()
