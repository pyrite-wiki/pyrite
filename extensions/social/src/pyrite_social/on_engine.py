"""The social extension on the engine interface alone.

Everything here goes through the ``Call`` a plugin is handed: entries through
``call.session`` and ``call.index``, votes and the reputation log through
``call.state``. It imports nothing of Pyrite but ``pyrite.plugin_api``, so it
runs on any engine. ``plugin.py`` is the same extension on the database;
``tests/test_social_on_engine.py`` holds the two to the same answers.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

from pyrite.plugin_api import Call, Capability, Entry, Forbidden, ValidationError

from .entry_types import UserProfileEntry, WriteupEntry
from .preset import SOCIAL_PRESET
from .tables import SOCIAL_TABLES
from .validators import validate_social

_LOG = (
    "INSERT INTO social_reputation_log (user_id, delta, reason, entry_id, kb_name, created_at) "
    "VALUES (?, ?, ?, ?, ?, ?)"
)
_DAYS = {"week": 7, "month": 30}


class SocialOnEngine:
    name = "social"
    capabilities: ClassVar[set[Capability]] = {
        Capability.SCHEMA,
        Capability.STORAGE,
        Capability.SURFACE,
    }
    engine_verbs: ClassVar[set[str]] = {"read", "write"}

    def get_entry_types(self) -> dict[str, type]:
        return {"writeup": WriteupEntry, "user_profile": UserProfileEntry}

    def get_kb_types(self) -> list[str]:
        return ["social"]

    def get_kb_presets(self) -> dict[str, dict]:
        return {"social": SOCIAL_PRESET}

    def get_validators(self) -> list[Callable]:
        return [validate_social]

    def get_db_tables(self) -> list[dict]:
        return SOCIAL_TABLES

    def get_hooks(self) -> dict[str, list[Callable]]:
        return {
            "before_save": [only_the_author],
            "after_save": [log_a_new_writeup],
            "after_delete": [take_back_the_votes],
        }

    def get_mcp_tools(self, tier: str) -> dict[str, dict]:
        """Each handler is ``handler(call, **arguments)``."""
        tools: dict[str, dict] = {
            "social_top": {"handler": top, "verb": "read"},
            "social_newest": {"handler": newest, "verb": "read"},
            "social_reputation": {"handler": reputation, "verb": "read"},
        }
        if tier in ("write", "admin"):
            tools["social_vote"] = {"handler": vote, "verb": "write"}
            tools["social_post"] = {"handler": post, "verb": "write"}
        return tools


# -- tools --------------------------------------------------------------------


def top(
    call: Call, *, kb_name: str | None = None, period: str = "all", limit: int = 10
) -> dict[str, Any]:
    """Highest-voted writeups. Without a period, those without a vote count too."""
    sql, params = "SELECT kb_name, entry_id, SUM(value) AS score FROM social_vote", []
    if period in _DAYS:
        sql += " WHERE created_at >= ?"
        params.append((datetime.now(UTC) - timedelta(days=_DAYS[period])).isoformat())
    scores = {
        (r["kb_name"], r["entry_id"]): r["score"]
        for r in call.state.execute(sql + " GROUP BY kb_name, entry_id", params)
    }
    # The join of votes to entries, which was one SQL statement when both were
    # in one database. The votes are ours; the entries are the engine's.
    found = [
        {
            "id": hit["id"],
            "title": hit["title"],
            "kb_name": hit["kb"],
            "score": scores.get((hit["kb"], hit["id"]), 0),
            "author_id": hit["fields"].get("author_id", ""),
        }
        for hit in _writeups(call, kb_name)
        if period not in _DAYS or (hit["kb"], hit["id"]) in scores
    ]
    found.sort(key=lambda row: (-row["score"], row["id"], row["kb_name"]))
    return {"count": len(found[:limit]), "top": found[:limit]}


def newest(call: Call, *, kb_name: str | None = None, limit: int = 10) -> dict[str, Any]:
    hits = call.index.query(
        types=["writeup"], kb=kb_name, sort="created", limit=limit, include=["fields"]
    )["hits"]
    rows = [
        {
            "id": hit["id"],
            "title": hit["title"],
            "kb_name": hit["kb"],
            "author_id": hit["fields"].get("author_id", ""),
            "writeup_type": hit["fields"].get("writeup_type", "essay"),
            "created_at": hit.get("created_at") or "",
        }
        for hit in hits
    ]
    return {"count": len(rows), "newest": rows}


def reputation(call: Call, *, user_id: str) -> dict[str, Any]:
    """Votes on the user's writeups and logged adjustments, over what the caller reads."""
    by_them = {"path": "author_id", "op": "=", "value": user_id}
    theirs = {(hit["kb"], hit["id"]) for hit in _writeups(call, where=[by_them])}
    votes = call.state.execute("SELECT kb_name, entry_id, value FROM social_vote")
    from_votes = sum(v["value"] for v in votes if (v["kb_name"], v["entry_id"]) in theirs)
    logged = call.state.execute(
        "SELECT COALESCE(SUM(delta), 0) AS total FROM social_reputation_log WHERE user_id = ?",
        (user_id,),
    )[0]["total"]
    return {
        "user_id": user_id,
        "reputation": from_votes + logged,
        "from_votes": from_votes,
        "from_adjustments": logged,
    }


def vote(call: Call, *, kb_name: str, entry_id: str, value: int) -> dict[str, Any]:
    """One vote per account per writeup; the voter is who is calling."""
    held = call.session.call("entry.get", kb=kb_name, id=entry_id)["entry"]
    if held["type"] != "writeup":
        raise ValidationError(f"'{entry_id}' is a {held['type']}, not a writeup")
    if value not in (1, -1):
        raise ValidationError("A vote is 1 or -1")
    call.state.upsert(
        "social_vote",
        {"entry_id": entry_id, "kb_name": kb_name, "user_id": _person(call)},
        {"value": value, "created_at": _now()},
    )
    return {"voted": True, "entry_id": entry_id, "value": value}


def post(
    call: Call,
    *,
    kb_name: str,
    title: str,
    body: str,
    writeup_type: str = "essay",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    fields = {"title": title, "author_id": _person(call), "writeup_type": writeup_type}
    if tags:
        fields["tags"] = tags
    made = call.session.call("entry.create", kb=kb_name, type="writeup", fields=fields, body=body)[
        "entry"
    ]
    return {"created": True, "entry_id": made["id"], "path": made["path"]}


# -- hooks --------------------------------------------------------------------


def only_the_author(entry: Entry, call: Call) -> Entry:
    if entry.entry_type != "writeup":
        return entry
    author = getattr(entry, "author_id", "")
    if call.operation == "create" and not author and call.acting:
        entry.author_id = call.acting
    elif call.operation == "update" and call.acting and author not in ("", call.acting):
        raise Forbidden(f"Only its author, '{author}', edits writeup '{entry.id}'")
    return entry


def log_a_new_writeup(entry: Entry, call: Call) -> None:
    author = getattr(entry, "author_id", "")
    if entry.entry_type == "writeup" and author and call.operation == "create":
        reason = f"writeup_created:{entry.id}"
        call.state.execute(_LOG, (author, 1, reason, entry.id, call.kb, _now()))


def take_back_the_votes(entry: Entry, call: Call) -> None:
    author = getattr(entry, "author_id", "")
    if entry.entry_type != "writeup" or not author:
        return
    total = call.state.execute(
        "SELECT COALESCE(SUM(value), 0) AS total FROM social_vote WHERE entry_id = ? AND kb_name = ?",
        (entry.id, call.kb),
    )[0]["total"]
    if total:
        reason = f"writeup_deleted:{entry.id}"
        call.state.execute(_LOG, (author, -total, reason, entry.id, call.kb, _now()))


def _writeups(call: Call, kb: str | None = None, where: Any = None) -> Any:
    return call.index.every(where, types=["writeup"], kb=kb, include=["fields"])


def _person(call: Call) -> str:
    return call.acting or "local"


def _now() -> str:
    return datetime.now(UTC).isoformat()
