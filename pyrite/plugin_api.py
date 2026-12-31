"""What an extension imports, and all it needs to (ADR-0060 decision 7).

A plugin is handed a ``Call`` for each call into it: ``call.session`` (the
caller's engine session, narrowed to the verbs the plugin declares in
``engine_verbs``), ``call.index`` (queries and aggregates over it),
``call.state`` (its own tables, held to the caller), ``call.acting``,
``call.kb`` and ``call.operation``. There is no database, config or path here.
"""

from .engine.host import Call, IndexPort
from .engine.session import Session
from .exceptions import (
    AmbiguousEntryError,
    ConflictError,
    EntryNotFoundError,
    Forbidden,
    InvalidParameterError,
    PyriteError,
    ValidationError,
)
from .models.base import Entry
from .models.core_types import DocumentEntry, EventEntry, NoteEntry, PersonEntry
from .plugins.capabilities import Capability
from .services.checker_entry import checker_entry_of

#: Grows by addition; a name leaves after a release that warned.
API_VERSION = "0"

__all__ = [
    "API_VERSION",
    "AmbiguousEntryError",
    "Call",
    "Capability",
    "ConflictError",
    "DocumentEntry",
    "Entry",
    "EntryNotFoundError",
    "EventEntry",
    "Forbidden",
    "IndexPort",
    "InvalidParameterError",
    "NoteEntry",
    "PersonEntry",
    "PyriteError",
    "Session",
    "ValidationError",
    "checker_entry_of",
]
