"""One field-projection rule for every read surface (issue #193).

`?fields=` on the REST routes, `--fields` on the CLI and the MCP `fields`
argument all mean the same thing: return the named fields, always keep the
identity pair, and never invent a key the record does not have. Four spellings
of that rule existed and drifted apart (#179, #192, #134); this is the one
helper they call.

The identity pair is two fields, not four. That matches the MCP contract
`_project_fields` has always implemented, and the REST routes return the
projected payload directly (a `JSONResponse`), so no response model's required
set applies to a projection.
"""

from __future__ import annotations

from typing import Any

from ..schema.field_aliases import DERIVED_KEY
from ..schema.meta_ledger import KB_META_KEY

# Always kept, even when the caller's `fields` omits them: a row without an `id`
# or a `kb_name` cannot be attributed to an entry or to a KB, which is how
# `found` and `not_found` came to disagree and how the CLI dropped both (#134,
# #179, #192).
IDENTITY_FIELDS: tuple[str, ...] = ("id", "kb_name")


def parse_fields_param(fields: str | list[str] | None) -> list[str] | None:
    """Split a comma-separated field list into a clean list, or ``None``.

    A list of strings (the JSON body of ``POST /entries/batch``) is cleaned the
    same way, item by item, so both forms of a request mean the same thing.

    ``None``, ``""``, ``","`` and ``" "`` all mean "no projection". Duplicates
    are dropped while the caller's order is kept.
    """
    if not fields:
        return None
    items = fields if isinstance(fields, list) else fields.split(",")
    parsed = [field.strip() for field in items if field.strip()]
    return list(dict.fromkeys(parsed)) or None


def parse_cli_fields(fields: str | None) -> list[str] | None:
    """`--fields` on the CLI: ``parse_fields_param``, plus ``*`` meaning every field.

    ``*`` anywhere in the list is "no projection" (``None``), the same as not
    passing the flag but explicit, so a caller can override ``PYRITE_SEARCH_FIELDS``.
    Every CLI command that takes ``--fields`` calls this one function (REST and
    MCP keep ``parse_fields_param``, where ``*`` is just an unknown name).
    """
    parsed = parse_fields_param(fields)
    return None if parsed and "*" in parsed else parsed


#: The entry-level warnings an entry read or a search row carries when the file
#: holds a value its reading does not show faithfully (a refused ``importance``,
#: #1761). Not search's page-level ``warnings`` ("a leg was skipped"). A
#: projection keeps it: it is the one key a projection adds, because dropping it
#: would show the legacy reading silently.
ENTRY_WARNINGS_KEY = "entry_warnings"


def project_fields(
    record: dict[str, Any],
    fields: list[str] | None,
    *,
    required: tuple[str, ...] = IDENTITY_FIELDS,
) -> dict[str, Any]:
    """Reduce ``record`` to ``fields`` plus ``required``, in that order.

    A falsy ``fields`` returns the record unchanged, so callers can pass every
    row through the helper without branching. Keys the record does not have are
    skipped rather than materialised as ``None``.

    A single read's ``derived`` (Pyrite's reading, #2402) is kept to the
    projected keys: ``fields=["importance"]`` keeps ``derived.importance``
    and no other reading, and the map is left out when none of its keys was
    asked for. Naming ``derived`` itself keeps the whole map.
    """
    if not fields:
        return record
    keys = dict.fromkeys((*required, *fields, ENTRY_WARNINGS_KEY))
    out = {key: record[key] for key in keys if key in record}
    derived = record.get(DERIVED_KEY)
    if DERIVED_KEY not in fields and isinstance(derived, dict):
        kept = {key: derived[key] for key in keys if key in derived}
        if kept:
            out[DERIVED_KEY] = kept
    rebuilt = record.get(KB_META_KEY)
    if KB_META_KEY not in fields and isinstance(rebuilt, dict):
        # The rebuilt meta (#2569) is kept as `derived` is: its values to the
        # projected fields, its reports (stale, unknown...) whole.
        values = rebuilt.get("fields")
        if isinstance(values, dict):
            rebuilt = {**rebuilt, "fields": {k: v for k, v in values.items() if k in keys}}
        out[KB_META_KEY] = rebuilt
    return out


# --- The CLI search row (#54) -------------------------------------------------

#: Every key a `pyrite search` / `pyrite-read search` result row can carry: the
#: index columns, the body (only with `--include-body` or when asked for), and
#: what the mode measured. It only silences the unknown-name warning: a name in
#: this list that every row on the page lacks (`status`) is not warned about.
#: Nothing is refused.
SEARCH_ROW_FIELDS: tuple[str, ...] = (
    "id", "kb_name", "entry_type", "title", "body", "summary", "file_path", "date",
    "importance", "status", "location", "lifecycle", "metadata", "created_at",
    "updated_at", "indexed_at", "created_by", "modified_by", "snippet", "tags",
    "rank", "rrf_score", "similarity", "distance", "legs",
)  # fmt: skip

#: What a caller needs to choose the next read: which entry (`id` + `kb_name`,
#: since an id alone is ambiguous across KBs), what it is, why it matched, and
#: the score key the mode produced. `project_fields` skips a key a row lacks,
#: so a keyword row carries `rank`, a semantic row `similarity`, a hybrid row
#: `rrf_score` as well. `legs` (hybrid: which legs returned the row) is how an
#: `rrf_score` is read and #668 made it part of the row's contract. `distance`
#: (backend-specific, leaving the response) is not here.
SEARCH_DEFAULT_FIELDS: tuple[str, ...] = (
    "id", "kb_name", "entry_type", "title", "snippet", "rank", "rrf_score", "similarity",
    "legs",
)  # fmt: skip

SEARCH_FIELDS_ENV = "PYRITE_SEARCH_FIELDS"


def resolve_search_fields(
    fields: str | None, env_value: str | None = None, *, include_body: bool = False
) -> list[str] | None:
    """The field list for a search row, or ``None`` for the whole row.

    ``fields`` (``--fields``) wins over ``env_value`` (``PYRITE_SEARCH_FIELDS``),
    which wins over the lean default. ``*`` anywhere in either means the whole
    row. Names are case-sensitive and never refused here: a row can carry keys
    no fixed list knows (semantic rows from a KB's index carry ``fips``,
    ``state``, ``rowid``), so the check is made against the rows actually
    returned, by :func:`unmatched_search_fields`.
    """
    named = parse_cli_fields(fields)
    if fields and parse_fields_param(fields):
        return named
    named = parse_cli_fields(env_value)
    if parse_fields_param(env_value):
        return named
    return list(SEARCH_DEFAULT_FIELDS) + (["body"] if include_body else [])


def unmatched_fields(
    rows: list[dict[str, Any]], named: list[str] | None, known: tuple[str, ...] = SEARCH_ROW_FIELDS
) -> list[str]:
    """Requested names no returned row carries and no known column names.

    The lenient rule every ``--fields`` command shares: a name that is neither a
    known column nor present in any row is a typo or a case slip, skipped and
    named on stderr; nothing is refused. A known name a row merely lacks
    (``status`` on an entry with none) is fine.
    """
    return [f for f in named or () if f not in known and not any(f in r for r in rows)]


def unmatched_search_fields(rows: list[dict[str, Any]], named: list[str] | None) -> list[str]:
    """Requested names no returned row carries and no search row is known to.

    A known name a row lacks (``status`` on an entry with none) is fine: the
    row is simply without it. A name that is neither a known column nor present
    in any row is a typo or a case slip (``Title``), and the caller says so.
    """
    return unmatched_fields(rows, named, SEARCH_ROW_FIELDS)


def missing_fields_warning(missing: list[str], what: str = "result") -> str:
    """The stderr line naming requested fields that no returned row carries."""
    return (
        f"warning: no {what} carries: {', '.join(missing)} "
        "(field names are case-sensitive; '*' returns every field)"
    )
