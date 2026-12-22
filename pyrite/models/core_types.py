"""
Core Entry Types

Pyrite ships these ~8 base types that any KB can use out of the box.
Every field is optional except title.
"""

import functools
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from ..exceptions import FrontmatterError, YamlLimitError, outside_text
from ..schema import (
    EventStatus,
    ResearchStatus,
    generate_entry_id,
    generate_event_id,
    validate_date,
)
from ..utils.frontmatter import load_frontmatter, yaml_start
from ..utils.parse import safe_int
from .base import Entry, capture_extra_frontmatter
from .collection import CollectionEntry
from .protocols import Locatable, Statusable, Temporal

logger = logging.getLogger(__name__)


@dataclass
class NoteEntry(Entry):
    """General-purpose knowledge note."""

    @property
    def entry_type(self) -> str:
        return "note"

    def to_frontmatter(self) -> dict[str, Any]:
        meta = self._base_frontmatter()
        if self.summary:
            meta["summary"] = self.summary
        return meta

    @classmethod
    def from_frontmatter(cls, meta: dict[str, Any], body: str) -> "NoteEntry":
        return cls(**cls._base_kwargs(meta, body))


@dataclass
class PersonEntry(Locatable, Entry):
    """An individual — person profile."""

    role: str = ""
    affiliations: list[str] = field(default_factory=list)
    research_status: ResearchStatus = ResearchStatus.STUB

    @property
    def entry_type(self) -> str:
        return "person"

    def to_frontmatter(self) -> dict[str, Any]:
        meta = self._base_frontmatter()
        if self.role:
            meta["role"] = self.role
        if self.affiliations:
            meta["affiliations"] = self.affiliations
        meta["research_status"] = self.research_status.value
        if self.summary:
            meta["summary"] = self.summary
        return meta

    @classmethod
    def from_frontmatter(cls, meta: dict[str, Any], body: str) -> "PersonEntry":
        kw = cls._base_kwargs(meta, body)
        status_str = meta.get("research_status", "stub")
        try:
            kw["research_status"] = ResearchStatus(status_str)
        except ValueError:
            kw["research_status"] = ResearchStatus.STUB
        kw["role"] = meta.get("role", "")
        kw["affiliations"] = meta.get("affiliations", []) or []
        return cls(**kw)

    @classmethod
    def create(cls, name: str, **kwargs) -> "PersonEntry":
        """Create a new person entry with auto-generated ID."""
        parts = name.split()
        if len(parts) >= 2:
            entry_id = f"{parts[-1].lower()}-{'-'.join(parts[:-1]).lower()}"
        else:
            entry_id = name.lower()
        entry_id = re.sub(r"[^a-z0-9-]+", "", entry_id)
        return cls(id=entry_id, title=name, **kwargs)


@dataclass
class OrganizationEntry(Locatable, Entry):
    """A group, company, institution."""

    org_type: str = ""  # gov, ngo, corp, etc.
    jurisdiction: str = ""
    founded: str = ""
    research_status: ResearchStatus = ResearchStatus.STUB

    @property
    def entry_type(self) -> str:
        return "organization"

    def to_frontmatter(self) -> dict[str, Any]:
        meta = self._base_frontmatter()
        if self.org_type:
            meta["org_type"] = self.org_type
        if self.jurisdiction:
            meta["jurisdiction"] = self.jurisdiction
        if self.founded:
            meta["founded"] = self.founded
        meta["research_status"] = self.research_status.value
        if self.summary:
            meta["summary"] = self.summary
        return meta

    @classmethod
    def from_frontmatter(cls, meta: dict[str, Any], body: str) -> "OrganizationEntry":
        kw = cls._base_kwargs(meta, body)
        kw["org_type"] = meta.get("org_type", "")
        kw["jurisdiction"] = meta.get("jurisdiction", "")
        kw["founded"] = meta.get("founded", "")
        status_str = meta.get("research_status", "stub")
        try:
            kw["research_status"] = ResearchStatus(status_str)
        except ValueError:
            kw["research_status"] = ResearchStatus.STUB
        return cls(**kw)

    @classmethod
    def create(cls, name: str, **kwargs) -> "OrganizationEntry":
        """Create a new organization entry with auto-generated ID."""
        entry_id = generate_entry_id(name)
        return cls(id=entry_id, title=name, **kwargs)


@dataclass
class EventEntry(Temporal, Locatable, Statusable, Entry):
    """Something that happened — timeline event with canonical date."""

    status: EventStatus = EventStatus.CONFIRMED  # overrides Statusable.status with enum
    participants: list[str] = field(default_factory=list)
    notes: str = ""

    @property
    def entry_type(self) -> str:
        return "event"

    def to_frontmatter(self) -> dict[str, Any]:
        meta = self._base_frontmatter()
        if self.date:
            meta["date"] = self.date
        meta["status"] = self.status.value
        if self.location:
            meta["location"] = self.location
        if self.participants:
            # Serialize as `actors` — the timeline convention used by the
            # existing corpora and CONTRIBUTING.md. The internal property
            # stays `participants`; only the frontmatter key is `actors`.
            meta["actors"] = self.participants
        if self.notes:
            meta["notes"] = self.notes
        if self.summary:
            meta["summary"] = self.summary
        return meta

    @classmethod
    def from_frontmatter(cls, meta: dict[str, Any], body: str) -> "EventEntry":
        kw = cls._base_kwargs(meta, body)
        kw["date"] = meta.get("date", "")
        kw["location"] = meta.get("location", "")
        # Read `actors` (the written convention); accept legacy `participants`
        # for files written before the rename.
        kw["participants"] = meta.get("actors", meta.get("participants", [])) or []
        kw["notes"] = meta.get("notes", "")
        status_str = meta.get("status", "confirmed")
        try:
            kw["status"] = EventStatus(status_str)
        except ValueError:
            logger.warning(
                "Unknown event status '%s' for entry '%s', defaulting to 'confirmed'. "
                "Valid values: %s",
                status_str,
                meta.get("id", "?"),
                ", ".join(e.value for e in EventStatus),
            )
            kw["status"] = EventStatus.CONFIRMED
        return cls(**kw)

    def validation_errors(self) -> list[dict[str, Any]]:
        """Event rules as structured rows (#1284), each naming its field."""
        errors = super().validation_errors()
        date_rows: list[dict[str, Any]] = []

        if not self.date:
            date_rows.append(
                {
                    "field": "date",
                    "rule": "required",
                    "message": "Event must have a date",
                    "expected": "YYYY-MM-DD",
                }
            )
        elif not validate_date(self.date):
            date_rows.append(
                {
                    "field": "date",
                    "rule": "format",
                    "message": f"Invalid date format: {self.date} (expected YYYY-MM-DD)",
                    "expected": "YYYY-MM-DD",
                }
            )

        # The date row sits before the base class's importance row (#1537), the
        # order an event's refusal has always had.
        at = next((i for i, e in enumerate(errors) if e.get("field") == "importance"), len(errors))
        errors[at:at] = date_rows
        return errors

    @classmethod
    def create(cls, date: str, title: str, body: str = "", **kwargs) -> "EventEntry":
        """Create a new event with auto-generated ID."""
        event_id = generate_event_id(date, title)
        return cls(id=event_id, title=title, body=body, date=date, **kwargs)


@dataclass
class DocumentEntry(Temporal, Entry):
    """A reference document."""

    author: str = ""
    document_type: str = ""
    url: str = ""

    @property
    def entry_type(self) -> str:
        return "document"

    def to_frontmatter(self) -> dict[str, Any]:
        meta = self._base_frontmatter()
        if self.date:
            meta["date"] = self.date
        if self.author:
            meta["author"] = self.author
        if self.document_type:
            meta["document_type"] = self.document_type
        if self.url:
            meta["url"] = self.url
        if self.summary:
            meta["summary"] = self.summary
        return meta

    @classmethod
    def from_frontmatter(cls, meta: dict[str, Any], body: str) -> "DocumentEntry":
        kw = cls._base_kwargs(meta, body)
        kw["date"] = meta.get("date", "")
        kw["author"] = meta.get("author", "")
        kw["document_type"] = meta.get("document_type", "")
        kw["url"] = meta.get("url", "")
        return cls(**kw)

    @classmethod
    def create(cls, title: str, **kwargs) -> "DocumentEntry":
        """Create a new document entry."""
        entry_id = generate_entry_id(title)
        return cls(id=entry_id, title=title, **kwargs)


@dataclass
class TopicEntry(Entry):
    """A theme, subject area, or concept."""

    @property
    def entry_type(self) -> str:
        return "topic"

    def to_frontmatter(self) -> dict[str, Any]:
        meta = self._base_frontmatter()
        if self.summary:
            meta["summary"] = self.summary
        return meta

    @classmethod
    def from_frontmatter(cls, meta: dict[str, Any], body: str) -> "TopicEntry":
        return cls(**cls._base_kwargs(meta, body))


@dataclass
class RelationshipEntry(Entry):
    """A connection between entities — reified relationship."""

    source_entity: str = ""
    target_entity: str = ""
    relationship_type: str = ""

    @property
    def entry_type(self) -> str:
        return "relationship"

    def to_frontmatter(self) -> dict[str, Any]:
        meta = self._base_frontmatter()
        meta["source_entity"] = self.source_entity
        meta["target_entity"] = self.target_entity
        if self.relationship_type:
            meta["relationship_type"] = self.relationship_type
        if self.summary:
            meta["summary"] = self.summary
        return meta

    @classmethod
    def from_frontmatter(cls, meta: dict[str, Any], body: str) -> "RelationshipEntry":
        kw = cls._base_kwargs(meta, body)
        kw["source_entity"] = meta.get("source_entity", meta.get("source", ""))
        kw["target_entity"] = meta.get("target_entity", meta.get("target", ""))
        kw["relationship_type"] = meta.get("relationship_type", "")
        return cls(**kw)


@dataclass
class QAAssessmentEntry(Entry):
    """A QA assessment result — quality check on another entry."""

    target_entry: str = ""
    target_kb: str = ""
    tier: int = 1  # 1=structural, 2=semantic, 3=factual
    qa_status: str = "pass"  # pass/warn/fail
    issues: list[dict] = field(default_factory=list)
    issues_found: int = 0
    issues_resolved: int = 0
    assessed_at: str = ""  # ISO timestamp

    @property
    def entry_type(self) -> str:
        return "qa_assessment"

    def to_frontmatter(self) -> dict[str, Any]:
        meta = self._base_frontmatter()
        if self.target_entry:
            meta["target_entry"] = self.target_entry
        if self.target_kb:
            meta["target_kb"] = self.target_kb
        meta["tier"] = self.tier
        meta["qa_status"] = self.qa_status
        if self.issues:
            meta["issues"] = self.issues
        meta["issues_found"] = self.issues_found
        meta["issues_resolved"] = self.issues_resolved
        if self.assessed_at:
            meta["assessed_at"] = self.assessed_at
        if self.summary:
            meta["summary"] = self.summary
        return meta

    @classmethod
    def from_frontmatter(cls, meta: dict[str, Any], body: str) -> "QAAssessmentEntry":
        kw = cls._base_kwargs(meta, body)
        kw["target_entry"] = meta.get("target_entry", "")
        kw["target_kb"] = meta.get("target_kb", "")
        kw["tier"] = safe_int(meta.get("tier"), 1)
        kw["qa_status"] = meta.get("qa_status", "pass")
        kw["issues"] = meta.get("issues", []) or []
        kw["issues_found"] = safe_int(meta.get("issues_found"), 0)
        kw["issues_resolved"] = safe_int(meta.get("issues_resolved"), 0)
        kw["assessed_at"] = meta.get("assessed_at", "")
        return cls(**kw)


@dataclass
class TimelineEntry(Entry):
    """An ordered sequence of events."""

    date_range: str = ""

    @property
    def entry_type(self) -> str:
        return "timeline"

    def to_frontmatter(self) -> dict[str, Any]:
        meta = self._base_frontmatter()
        if self.date_range:
            meta["date_range"] = self.date_range
        if self.summary:
            meta["summary"] = self.summary
        return meta

    @classmethod
    def from_frontmatter(cls, meta: dict[str, Any], body: str) -> "TimelineEntry":
        kw = cls._base_kwargs(meta, body)
        kw["date_range"] = meta.get("date_range", "")
        return cls(**kw)


# Type registry: maps type name string to entry class
ENTRY_TYPE_REGISTRY: dict[str, type[Entry]] = {
    "note": NoteEntry,
    "person": PersonEntry,
    "organization": OrganizationEntry,
    "event": EventEntry,
    "document": DocumentEntry,
    "topic": TopicEntry,
    "relationship": RelationshipEntry,
    "timeline": TimelineEntry,
    "collection": CollectionEntry,
    "qa_assessment": QAAssessmentEntry,
}


def get_entry_class(entry_type: str) -> type[Entry]:
    """Get the entry class for a type name.

    Checks core types first, then plugin registry, then falls back to GenericEntry.
    """
    if entry_type in ENTRY_TYPE_REGISTRY:
        return ENTRY_TYPE_REGISTRY[entry_type]

    # Check plugin registry for custom entry types
    try:
        from ..plugins import get_registry

        plugin_types = get_registry().get_all_entry_types()
        if entry_type in plugin_types:
            return plugin_types[entry_type]
    except Exception:
        logger.warning("Plugin type lookup failed for %s", entry_type, exc_info=True)

    from .generic import GenericEntry

    return GenericEntry


def entry_from_frontmatter(meta: dict[str, Any], body: str) -> Entry:
    """Create an entry from frontmatter, auto-detecting the type."""
    if not meta.get("type"):
        # Silent fallback historically hid misclassifications (see
        # epic-normalization-and-data-cleanup). Surface it as a structured
        # warning so loaders can spot missing `type:` fields. File path is
        # not available at this layer; callers that know the path should
        # log additional context themselves.
        logger.warning(
            "Entry frontmatter missing 'type:' — falling back to 'note' "
            "(id=%s, title=%s, available_keys=%s)",
            meta.get("id", "?"),
            meta.get("title", "?"),
            sorted(meta.keys()),
        )
        entry_type = "note"
    else:
        entry_type = meta["type"]
    cls = get_entry_class(entry_type)
    # The one lift (#1025, ADR-0051): a field the file spells only under
    # `metadata:` is read as if spelled at the top level. The class reads the
    # view; the bookkeeping below keeps the raw mapping, as the file has it.
    from ..schema.field_aliases import read_view

    view = read_view(meta, cls, entry_type)
    entry = cls.from_frontmatter(view, body)
    # Restore lifecycle from frontmatter (base field, not in subclass constructors)
    entry.lifecycle = view.get("lifecycle", "active")
    capture_extra_frontmatter(entry, meta)
    return entry


def id_text(value: Any) -> str | None:
    """An entry id as text, the one way the index stores it and lookup
    compares it. A YAML scalar id (``id: true``, ``id: 123``, ``id: 1.50``,
    ``id: 2026-01-01``) loads as a bool, number or date; this spells it as
    SQLite's TEXT column always did (``true`` -> ``'1'``), so an id read from
    a file matches its index row. None for no id."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, datetime):
        return value.isoformat(" ")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def as_stored_text(value: Any) -> Any:
    """A link field as the TEXT its index column holds: the one conversion
    the link sync key, the link rows and the write path's duplicate check
    share, so a link the write path calls "already there" is the row the
    index holds (#1022). A scalar is ``id_text``, the text an entry id is
    stored as, so ``target: true`` is ``'1'`` and resolves to ``id: true``,
    and a ruamel timestamp ``2024-01-01T10:00:00`` is spelled with a space
    as its entry's id is (``str()`` kept the ``T``, a broken link).

    ``None`` and collections pass through unchanged, because both are refused
    by the write rather than stored: a ``target:`` that YAML read as null, and
    a ``relation:`` or ``kb:`` that is a list or a mapping. Stringifying either
    would make it storable, which is the opposite of what the index already
    does with them. ``""`` stays ``""`` (a missing key is storable)."""
    if value is None or isinstance(value, (str, list, tuple, dict)):
        return value
    return id_text(value)


def _probe_entry(fm: dict[str, Any], body: str = "") -> tuple[Entry | None, Exception | None]:
    """Run ``entry_from_frontmatter`` and return ``(entry, None)`` or ``(None, exc)``."""
    try:
        return entry_from_frontmatter(fm, body), None
    except Exception as e:  # noqa: BLE001 - a probe of the type's own loader
        return None, e


def _loader_refuses(fm: dict[str, Any], body: str = "") -> str | None:
    """The loader's message when the type ``fm`` declares refuses it, else None."""
    _, err = _probe_entry(fm, body)
    if err is None:
        return None
    # A loader's text (a plugin's, a library's) reaches the refusal's
    # message and its fields: a network caller gets Pyrite's own text
    # (ADR-0052 N3, `outside_text`); the CLI and stdio MCP get the loader's.
    return outside_text(err, already_logged=True) or type(err).__name__


def _without(fm: dict[str, Any], refused: Mapping[str, str]) -> dict[str, Any]:
    """``fm`` without the refused keys (``rank``, or ``metadata.rank`` inside
    a ``metadata:`` mapping). Shared with ``KBRepository.load_for_read``."""
    kept = dict(fm)
    nested = dict(kept["metadata"]) if isinstance(kept.get("metadata"), dict) else None
    for key in refused:
        head, _, sub = key.partition(".")
        if sub and head == "metadata" and nested is not None:
            nested.pop(sub, None)
        else:
            kept.pop(key, None)
    if nested is not None and "metadata" in kept:
        kept["metadata"] = nested
    return kept


def _refused_fields(fm: dict[str, Any], body: str) -> dict[str, str]:
    """``{file key: loader message}`` for each key the declared type's loader
    refuses with the other kept fields present, or ``{}`` for an unisolated error.

    Shared with ``KBRepository.load_for_read`` and ``read_entry_id`` so partial
    reads and id derivation apply one isolation rule.

    A key is a candidate when the loader raises on the base keys (``type``,
    ``id``, ``title``) plus that key alone; a ``metadata:`` mapping is probed
    key by key, so ``metadata.rank`` is named as such. If the base and the file
    without the candidates both load, put back any candidate that loads in
    context, one at a time and in file order. Runs only for a file that
    already failed to load.
    """
    base: dict[str, Any] = {k: fm[k] for k in ("type", "id", "title") if k in fm}
    if _loader_refuses(base) is not None:
        return {}
    refused: dict[str, str] = {}
    for key, value in fm.items():
        if key in base:
            continue
        whole = _loader_refuses({**base, key: value})
        if whole is None:
            continue
        if key == "metadata" and isinstance(value, dict):
            subs = {
                f"metadata.{sub}": msg
                for sub, sub_value in value.items()
                if (msg := _loader_refuses({**base, "metadata": {sub: sub_value}})) is not None
            }
            if subs:
                refused.update(subs)
                continue
        refused[str(key)] = whole
    if not refused:
        return {}
    if _loader_refuses(_without(fm, refused), body) is not None:
        return {}

    # Restoring a field can make an earlier candidate load on the next pass.
    # Each successful pass shrinks the set, in deterministic file order.
    while refused:
        count = len(refused)
        for key in tuple(refused):
            remaining = refused.copy()
            del remaining[key]
            if _loader_refuses(_without(fm, remaining), body) is not None:
                continue
            refused = remaining
        if len(refused) == count:
            break
    return refused


def read_entry_id(
    text: str, migrate: Callable[[dict[str, Any]], dict[str, Any]] | None = None
) -> str | None:
    """The id an entry file's text holds: THE answer to "which id does this
    file hold" (ADR-0038 decision 1). Lookup (``KBRepository.find_file``,
    and through it create's exists check and delete) and history
    (``entry_id_from_markdown``) all ask it.

    It is the loader's rule: the frontmatter split as ``Entry.from_markdown``
    splits it (the closing ``---`` must be a line of its own, not the first
    ``---`` anywhere), the type dispatched as ``entry_from_frontmatter``
    dispatches it, so the id is an explicit ``id:`` or, when there is none,
    the one the type derives from the title. When the file has no ``id:`` and
    the type's loader refuses specific fields (isolated by ``_refused_fields``,
    the same rule ``KBRepository.load_for_read`` uses), the id is derived from
    the accepted fields through the type's own loader (#1857). ``migrate`` is
    the repository's schema migration, applied to the frontmatter before the
    id is read, as the loader applies it.

    None when the text has no frontmatter; raises what the loader would
    raise on malformed frontmatter or an unisolated loader refusal.
    """
    parsed = load_frontmatter(text)
    if parsed is None:
        return None
    meta, body = parsed
    if migrate is not None:
        meta = migrate(meta)
    if meta.get("id"):
        # Every entry class takes a truthy `id:` as is (`Entry._base_kwargs`),
        # so building the entry only to read it back costs a KB walk its
        # largest share for nothing.
        return id_text(meta["id"])
    entry, err = _probe_entry(meta, body)
    if entry is not None:
        return id_text(entry.id)
    assert err is not None
    refused = _refused_fields(meta, body)
    if refused:
        return id_text(entry_from_frontmatter(_without(meta, refused), body).id)
    raise err


# ``could_hold_id``'s line shapes. Neither may hold a lone CR or a Unicode line
# break before its end: YAML would break the line there, and what follows
# could open a value the scan cannot see (``# c\rtitle: "abc``).
_LINE_TEXT = "[^\r\n\x85\u2028\u2029]"
# A plain key other than ``id``, then nothing or a plain scalar that starts with
# a letter, digit or ``_``: it opens no quoted, flow or block value, so the
# next line at column 0 starts a new key.
_PLAIN_KEY_LINE = re.compile(rf"(?!id:)[A-Za-z_][A-Za-z0-9_-]*:(?: +[A-Za-z0-9_]{_LINE_TEXT}*)?\r?")
_COMMENT_OR_BLANK_LINE = re.compile(rf"(?:#{_LINE_TEXT}*|[ \t]*)\r?")
_PLAIN_ID_LINE = re.compile(rf"id: +([A-Za-z0-9_][A-Za-z0-9_.-]*)(?: +#{_LINE_TEXT}*)? *\r?")


@functools.lru_cache(maxsize=1 << 16)
def _resolves_to_str(value: str) -> bool:
    """A plain scalar ``value`` loads as that string, not as a bool, number,
    date or null (``true``, ``0x1A``, ``2026-01-01``): the resolver of the
    YAML 1.2 loader ``load_yaml`` uses. Cached: every scan of a KB asks it
    about the same ids."""
    from ruamel.yaml.nodes import ScalarNode

    tag: str = _resolver().resolve(ScalarNode, value, (True, False))
    return tag == "tag:yaml.org,2002:str"


@functools.cache
def _resolver() -> Any:
    from ruamel.yaml.resolver import VersionedResolver

    return VersionedResolver()


def could_hold_id(text: str, entry_id: str) -> bool:
    """False only when ``read_entry_id(text)`` cannot be ``entry_id`` (#135).

    A lookup by id parses only the files this lets through. It reads the raw
    text, no YAML: a file with no frontmatter (or a refused one) holds no id,
    and a file whose frontmatter opens with plain ``key: value`` lines (and
    comments) up to a plain ``id: <token>`` line holds that token. That needs
    no parse when the lines before it cannot open a multi-line value, the
    token loads as the same string, and the next line starts at column 0 (the
    token cannot continue on it). A duplicate ``id`` key later makes the file
    unreadable, which holds no id either. Anything else -- no ``id:`` line (a
    derived id), a quoted, escaped, aliased or scalar id, a quoted or block
    value before it -- answers True, and the caller parses.

    It knows nothing of schema migrations, which run before the id is read
    and may set it: a caller in a KB with migrations to apply must not use it
    (``KBRepository._files_holding``).
    """
    start = yaml_start(text)
    if start is None:
        return False  # read_entry_id returns None, or raises: no id
    # The scan stops at the id line, and every line before it is a key, a
    # comment or blank, none a ``---`` line: the frontmatter closes after it,
    # or never (no id), or on a malformed line (refused, no id). So where it
    # closes need not be found; a ``---`` line before an id line answers True.
    while start < len(text):
        end = text.find("\n", start)
        line = text[start:] if end < 0 else text[start:end]
        found = _PLAIN_ID_LINE.fullmatch(line)
        if found:
            token = found.group(1)
            following = "" if end < 0 else text[end + 1 : end + 2]
            if following.isspace() or not _resolves_to_str(token):
                return True  # the token may continue, or load as no string
            return token == entry_id
        if not (_PLAIN_KEY_LINE.fullmatch(line) or _COMMENT_OR_BLANK_LINE.fullmatch(line)):
            return True
        if end < 0:
            break
        start = end + 1
    return True


def entry_id_from_markdown(text: str) -> str | None:
    """``read_entry_id``, with None for text that is not an entry.

    Used to tell a rename of one entry from a replacement by another: git
    pairs files by content similarity, and entries share frontmatter
    boilerplate, so similarity alone links unrelated entries (#432).
    Comparing ids assumes an id is unique within a KB, which the index
    already relies on.
    """
    try:
        return read_entry_id(text)
    except Exception:
        return None


_RAW_ID_LINE = re.compile(r"^id:[ \t]+(.+?)[ \t]*\r?$")


def _scan_raw_id_lines(block: str) -> tuple[str, ...]:
    """Top-level ``id: <scalar>`` values in raw YAML lines, without parsing YAML.

    Used only when normal YAML parsing or UTF-8 decoding failed (#777): tells
    whether an unreadable file explicitly states an id (taking precedence over
    its filename) or states none (falling back to filename stem).
    """
    found: list[str] = []
    for line in block.splitlines():
        m = _RAW_ID_LINE.match(line)
        if not m:
            continue
        raw_val = m.group(1).strip()
        if not raw_val or raw_val[0] in "[{>|&*!%":
            continue
        if len(raw_val) >= 2 and raw_val[0] in ("'", '"'):
            quote = raw_val[0]
            end_q = raw_val.find(quote, 1)
            if end_q < 0:
                continue
            val = raw_val[1:end_q].strip()
        else:
            # Strip inline YAML comment (` # ...`) on unquoted plain scalar.
            comment = re.search(r"[ \t]+#", raw_val)
            val = raw_val[: comment.start()].strip() if comment else raw_val
        if not val or "\ufffd" in val:
            continue
        if val not in found:
            found.append(val)
    return tuple(found)


def raw_frontmatter_ids(text: str) -> tuple[str, ...]:
    """Explicit top-level ``id:`` values inside a markdown file's frontmatter
    fence, read without YAML parsing (#777). Empty when there is no opening
    fence or no readable ``id:`` line."""
    from ..utils.frontmatter import next_delimiter

    start = yaml_start(text)
    if start is None:
        return ()
    closing = next_delimiter(text, start)
    end = closing[0] if closing is not None else len(text)
    return _scan_raw_id_lines(text[start:end])


#: A line that starts a top-level ``key: value``, its key spelled as it reads.
_KEY_LINE = re.compile(r"([A-Za-z_][A-Za-z0-9_-]*):(?=\s|$)")


def provable_frontmatter_ids(text: str) -> tuple[str, ...] | None:
    """The ids that frontmatter which does not parse provably states, or None
    when it states none, or may state one that is not read here (#2682).

    ``raw_frontmatter_ids`` gives the ``id:`` lines and says nothing of the
    rest, which is enough to name a file in a message. This one is for a
    caller that acts on "no other id", so it accepts only what is read:

    - everything up to and including the first ``id:`` line's value parses, so
      that line is a top-level key and not the inside of an open value;
    - below it, each further run of lines under a ``key:`` line either parses
      on its own (so its keys are known, however they are spelled), or is that
      one line alone, whose key is plain to see (``title: [a``).

    Anything else is None. Do not add spellings of ``id`` here: YAML has more
    than any list, and a run that is not understood is already refused.
    """
    from ..utils.frontmatter import next_delimiter
    from ..utils.yaml import load_yaml

    start = yaml_start(text)
    if start is None:
        return None
    closing = next_delimiter(text, start)
    block = text[start : closing[0] if closing is not None else len(text)]
    # Runs of lines, each from one key line to the next; the first run is
    # everything through the first ``id:``.
    runs: list[list[str]] = [[]]
    seen_id = False
    for line in block.splitlines(keepends=True):
        key = _KEY_LINE.match(line)
        if key and seen_id:
            runs.append([])
        seen_id = seen_id or (key is not None and key.group(1) == "id")
        runs[-1].append(line)
    found: list[str] = []
    for n, run in enumerate(runs):
        states_id = n == 0 or run[0].startswith("id:")
        if not states_id and not any(ln.strip() and ln[0] != "#" for ln in run[1:]):
            continue  # one line, and its key is not `id`
        try:
            keys = load_yaml("".join(run))
        except (FrontmatterError, YamlLimitError, RecursionError, ValueError, TypeError):
            return None
        if not states_id:
            if "id" in keys:
                return None
            continue
        value = keys.get("id")
        stated = None if isinstance(value, (list, dict)) else id_text(value)
        if stated is None or "\ufffd" in stated:
            return None
        if stated not in found:
            found.append(stated)
    return tuple(found)


def raw_yaml_ids(text: str) -> tuple[str, ...]:
    """Explicit top-level ``id:`` values in a standalone YAML file such as
    ``__collection.yaml``, read without YAML parsing (#777)."""
    return _scan_raw_id_lines(text)


def explicit_entry_id(text: str) -> str | None:
    """The ``id:`` an entry file's frontmatter states, or None when it
    states none (the id is then derived from the title, which may have
    changed between versions of the same entry)."""
    try:
        parsed = load_frontmatter(text)
        if parsed is None:
            return None
        return id_text(parsed[0].get("id"))
    except (FrontmatterError, ValueError):
        return None
