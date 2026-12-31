"""
Pyrite Exception Hierarchy

Typed exceptions for distinct error conditions, replacing generic ValueError/PermissionError.

ADR-0037 theme 2: **codes live on exception classes.** Every ``PyriteError``
subclass carries a class-level ``error_code`` -- a plain string, inherited
from its parent unless it narrows the code itself -- so a transport maps a
code from the class alone, with no external table keyed by type to keep in
sync. Where REST and MCP used to disagree (``NOT_FOUND`` vs
``ENTRY_NOT_FOUND``/``KB_NOT_FOUND``, ``READ_ONLY`` vs ``KB_READ_ONLY``,
``CONFIG_ERROR`` vs ``CONFIG_CONFLICT``), the maintainer's decision
(2026-09-25) is that REST's more specific code is the one on the class; MCP
keeps emitting its old code until 0.28 in a transitional
``legacy_error_code`` field it builds itself (see
``server/mcp_server._refusal``), never on the class.

**The base ``ValidationError`` is the one exception, by conductor decision
(fix round 1, cold read of #501):** REST itself used two different spellings
for the same class before this theme -- the central handler's table said
``VALIDATION_ERROR``, but the write pipeline (`server/endpoints/write_refusal.py`,
`services/kb_service.py`'s bulk per-item results) has always answered
``VALIDATION_FAILED``, and that second spelling is the one
`docs/json-contracts.md` ("Write refusals"), `docs/agent-write-path.md` and
#378 document as the agent-facing contract. Applying "REST's more specific
code wins" here means the *documented, write-pipeline* code wins over the
central handler's less-visited one, not the reverse -- so the base code is
``VALIDATION_FAILED``, and it is the central handler's own answer for a bare
``ValidationError`` that changes (previously ``VALIDATION_ERROR``, an
under-used path few things exercise directly). MCP already said
``VALIDATION_FAILED`` too, so this is the one base class where REST, MCP and
the CLI all already agreed, and continue to agree -- no ``legacy_error_code``
for it.

**Messages are public or private by construction.** ``public_message`` is
``None`` by default -- every transport's ``public_text(exc)`` (which returns
``exc.public_message`` when set, else ``str(exc)``, and logs the real text at
WARNING when it substitutes; #848) then falls back to ``str(exc)``, which
every refusal family here whose message is *always* written to be safe to
show (not-found, read-only, the ``ValidationError`` family, query errors)
relies on. **A class *can* carry server-side detail in ``str(exc)`` at some
raise site sets a fixed, safe ``public_message`` on the whole class instead**
-- not per raise site, since a class cannot tell which site built a given
instance and a future raise site is not guaranteed to stay safe either:
``ConfigSaveRefusedError``/``ConfigFileUnreadableError`` (#377),
``BrandingInvalidError`` (#445, #408), and, since ADR-0037 theme 2 fix round
1 (conductor cold read of #501), the three base classes whose raise sites
are a genuine mix of safe and unsafe messages: ``StorageError``,
``PluginError`` and ``ConfigError`` (a database driver's text, a plugin's
traceback fragment, a confined-root path -- alongside sites that already
phrase themselves safely, which is exactly the trap: a class-level
``public_message=None`` looked correct until the next raise site embedded a
path).

**An exception that is not a ``PyriteError`` shows nothing of its own.** Its
text was written for the operator -- an ``OSError`` names a path, a provider
SDK names its endpoint, a stdlib ``ValueError`` quotes its input -- so
``public_text`` answers ``INTERNAL_PUBLIC_MESSAGE`` for it and logs the real
text, on every transport. Only the local operator's own process (the CLI,
``local=True``) is shown it.
"""

import datetime
import logging
import math
import shlex

logger = logging.getLogger(__name__)


#: What a response shows for a fault that is not a ``PyriteError``: the
#: exception's own text (a server path, a provider's or driver's message) is
#: the operator's and goes to the log.
INTERNAL_PUBLIC_MESSAGE = "Internal error; the server log has the details."


def public_text(
    exc: BaseException,
    *,
    already_logged: bool = False,
    log: logging.Logger | None = None,
    local: bool | None = None,
) -> str:
    """The text a response may show for ``exc``, and the one place that decides it.

    An exception that is not a ``PyriteError`` -- an ``OSError`` naming a
    path, a provider SDK's error, a ``ValueError`` quoting its input -- shows
    ``INTERNAL_PUBLIC_MESSAGE``: its text was not written for a caller. The
    real text is logged at WARNING unless ``already_logged``. ``local``: the
    caller is the operator's own process (the CLI), to whom the text belongs;
    it is shown as it is. None, the default, asks ``acting.is_local_process``:
    the CLI and stdio MCP get the text, a REST request or an MCP call over
    HTTP the fixed message.

    For a ``PyriteError``: ``exc.public_message`` when the class sets one, else ``str(exc)``.
    When it substitutes, the real ``str(exc)`` is logged at WARNING (#848), so
    the cause stays findable server-side -- on the CLI, stderr at the default
    level. A class that leaves ``public_message`` unset shows ``str(exc)`` and
    logs nothing extra. A caller that has already logged the exception (REST
    at 5xx, a handler with its own ``logger.error(..., exc_info=...)`` line)
    passes ``already_logged=True`` so the cause is not logged twice. ``log`` is
    the caller's logger, so the record names the surface that masked the error
    (``pyrite.server.errors``, ``pyrite.server.mcp_server``, ``pyrite.utils.errors``);
    it defaults to this module's.

    Every reader of ``.public_message`` goes through here;
    ``tests/test_public_message_logged_once.py`` fails on one that does not.
    ``exc`` need not be a ``PyriteError`` (some call sites catch
    ``ValueError`` too), hence ``getattr``.
    """
    if not isinstance(exc, PyriteError):
        if local is None:
            from .services.acting import is_local_process

            local = is_local_process()
        if local or _the_callers(exc):
            return str(exc)
        if not already_logged:
            (log or logger).warning("%s: %s", type(exc).__name__, exc)
        return INTERNAL_PUBLIC_MESSAGE
    public = getattr(exc, "public_message", None)
    if public is None:
        return str(exc)
    if not already_logged:
        (log or logger).warning("%s: %s", type(exc).__name__, exc)
    return str(public)


#: What a Pyrite message carries, for a network caller, in place of the text
#: of an exception from outside Pyrite that it would otherwise name
#: (``outside_text``).
OUTSIDE_TEXT_WITHHELD = "the server log has the details"


def outside_text(
    exc: BaseException,
    *,
    already_logged: bool = False,
    local: bool | None = None,
    caller_marks: bool = True,
) -> str:
    """The text of ``exc`` for placing *inside* a Pyrite message (ADR-0052 N3).

    ``public_text`` answers for a whole response; this is for a message
    Pyrite writes around a cause (``f"Invalid YAML frontmatter: {...}"``).
    The local process (``acting.is_local_process``: the CLI, stdio MCP) gets
    the exception's own text, as it always did. A network caller gets a
    ``PyriteError``'s ``public_text``, and for anything else
    ``OUTSIDE_TEXT_WITHHELD``: an OS error, a library's or a provider's
    message, a parser's quote of file content were not written for a caller.
    The real text is logged at WARNING (on ``pyrite.exceptions``) unless
    ``already_logged``. ``tests/test_response_text_is_pyrites.py`` holds
    every message built in an ``except`` body to this or ``public_text``.
    """
    if isinstance(exc, PyriteError):
        return public_text(exc, already_logged=already_logged)
    if local is None:
        from .services.acting import is_local_process

        local = is_local_process()
    if local or _the_callers(exc, caller_marks=caller_marks):
        return str(exc)
    if not already_logged:
        logger.warning("%s: %s", type(exc).__name__, exc)
    return OUTSIDE_TEXT_WITHHELD


# -- provenance: where text that is not Pyrite's came from (ADR-0052 N3) ------
#
# Text from outside Pyrite is the operator's by default. Two origins are the
# caller's to see, and each is marked where the text is made -- at the parser
# call, never at a distant catch:
#
# - caller-request (``caller_owned``): detail about the caller's own request,
#   a parse error quoting their YAML, JSON or query. The parser is
#   given only bytes, never a filename, so its text can quote only bytes.
# - KB(name) (``kb_owned``): bytes of a KB, shown to a caller who holds a read
#   grant on that KB (maintainer decision D4). Holds because N1 reads KB bytes
#   only through ``KBFiles``, inside the KB root.
#
# ``outside_text`` and ``public_text`` show a marked exception's text to the
# caller it belongs to and nothing else. Marking never unmasks a PyriteError
# class that fixes its ``public_message``. Every mark outside this module is
# listed, with its reason, in ``tests/test_response_text_is_pyrites.py``.

#: The origin of text that is detail about the caller's own request.
CALLER_REQUEST = "caller-request"
_ORIGIN = "_pyrite_text_origin"


def caller_owned(exc: BaseException) -> BaseException:
    """Mark ``exc``'s text as detail about the caller's own request; return it."""
    try:
        setattr(exc, _ORIGIN, CALLER_REQUEST)
    except AttributeError:  # an exception type that takes no attributes stays the operator's
        pass
    return exc


def kb_owned(exc: BaseException, kb_name: str) -> BaseException:
    """Mark ``exc``'s text as quoting bytes of KB ``kb_name``; return it."""
    try:
        setattr(exc, _ORIGIN, ("kb", kb_name))
    except AttributeError:
        pass
    return exc


#: An origin a parser is told: None (the operator's, the default),
#: ``CALLER_REQUEST``, or ``kb_origin(name)``.
TextOrigin = str | tuple[str, str] | None


def kb_origin(kb_name: str) -> tuple[str, str]:
    """The origin of bytes read from KB ``kb_name`` (see ``kb_owned``)."""
    return ("kb", kb_name)


def with_origin(exc: BaseException, origin: TextOrigin) -> BaseException:
    """Mark ``exc`` with ``origin`` (a parser's ``origin=`` argument); return it.
    None leaves it the operator's."""
    if origin == CALLER_REQUEST:
        return caller_owned(exc)
    if isinstance(origin, tuple) and len(origin) == 2 and origin[0] == "kb":
        return kb_owned(exc, origin[1])
    return exc


def _the_callers(exc: BaseException, *, caller_marks: bool = True) -> bool:
    """Whether ``exc``'s text belongs to the acting caller (see above).

    ``caller_marks=False`` ignores a caller-request mark: it names the caller
    of the request the text was made in, which a text shown later (a
    ``HeldFault``) may not be. A KB mark is asked of the grant bound now, so it
    holds whenever it is shown."""
    origin = getattr(exc, _ORIGIN, None)
    if origin == CALLER_REQUEST:
        return caller_marks
    if isinstance(origin, tuple) and len(origin) == 2 and origin[0] == "kb":
        from .services.acting import may_read_kb

        return may_read_kb(origin[1])
    return False


class HeldFault:
    """An exception kept for a message built later (an attribute a warning
    reads on every search). Its text is decided each time it is shown, by
    ``outside_text`` for whoever is acting then; only its class name is fixed.
    The exception itself is not handed out."""

    __slots__ = ("_exc", "type_name")

    def __init__(self, exc: BaseException) -> None:
        self._exc = exc
        self.type_name = type(exc).__name__

    def matches(self, predicate) -> bool:
        """``predicate(exc)``, for a decision Pyrite makes from the exception
        (a class, a code), never for its text."""
        return bool(predicate(self._exc))

    def text(self, *, local: bool | None = None) -> str:
        """The text for whoever is acting (``local``: as ``outside_text``).

        A caller-request mark is not honoured: it named the caller of the
        request the exception was made in, and this text is shown later,
        perhaps to another. A KB mark is asked of the grant bound now."""
        return outside_text(self._exc, already_logged=True, local=local, caller_marks=False)

    def __str__(self) -> str:
        return self.text()

    def __repr__(self) -> str:
        return f"HeldFault({self.type_name})"


def held_fault(exc: BaseException) -> HeldFault:
    """Keep ``exc`` for a later message (see ``HeldFault``)."""
    return HeldFault(exc)


#: Attributes a ``PyriteError`` carries for a caller, public by construction.
#: The same name on any other exception is not Pyrite's (``UnicodeDecodeError.reason``,
#: an HTTP library's ``reason``), so it is not read.
PUBLIC_ATTRIBUTES: tuple[str, ...] = ("suggestion", "declared_types", "reason")


def public_attribute(exc: BaseException, name: str):
    """``exc.<name>`` when ``exc`` is a ``PyriteError`` and the attribute is public, else None."""
    if name not in PUBLIC_ATTRIBUTES and name not in REFUSAL_FIELDS:
        raise ValueError(f"{name!r} is not a public attribute")
    if not isinstance(exc, PyriteError):
        return None
    return getattr(exc, name, None)


def os_reason(exc: BaseException) -> str:
    """The C library's text for ``exc``'s errno ("Permission denied"), else its
    class name. Never the exception's own ``strerror``, which an ``OSError``
    can be built with any text in (D5); the text for a code is the same for
    every file and names none."""
    import os

    code = getattr(exc, "errno", None)
    if isinstance(code, int):
        return os.strerror(code)
    return type(exc).__name__


class PyriteError(Exception):
    """Base exception for all Pyrite errors.

    ``error_code`` is the fallback for any domain error that reaches a
    transport without a more specific class -- REST's central handler and
    MCP's ``_refusal`` both map an unrecognised ``PyriteError`` to
    ``INTERNAL_ERROR`` today; this makes that the same string as a class
    attribute instead of a magic literal duplicated at each site.
    """

    error_code: str = "INTERNAL_ERROR"
    #: Safe to show over HTTP/MCP/CLI. ``None`` means "str(exc) is safe" --
    #: see the module docstring. A subclass whose own text can carry
    #: server-side detail (a path, a traceback fragment) sets a fixed string.
    public_message: str | None = None


class EntryNotFoundError(PyriteError):
    """Raised when an entry cannot be found."""

    error_code = "ENTRY_NOT_FOUND"


class AmbiguousEntryError(PyriteError):
    """An entry id given without a KB names more than one KB the caller can read (#528).

    Never resolved by config order: the caller names the KB. ``candidate_kbs``
    lists only KBs the caller can read -- the raise site counts matches over
    the readable set, so a private KB holding the same id is neither listed
    nor a cause of the refusal (ADR-0037 section 4). The list is public by
    construction; every transport copies it into its body through
    ``refusal_fields`` (REST ``server/errors.py``, MCP ``_refusal``, the CLI's
    ``utils/errors.py``).
    """

    error_code = "AMBIGUOUS"
    suggestion = (
        "Name one of these KBs: -k on the CLI, kb on REST, kb_name on MCP "
        "(or a pyrite://kbs/<kb>/entries/<id> resource)."
    )

    def __init__(self, entry_id: str, candidate_kbs: list[str]):
        self.entry_id = entry_id
        self.candidate_kbs = list(candidate_kbs)
        super().__init__(f"Entry '{entry_id}' exists in multiple KBs: {', '.join(candidate_kbs)}")


#: Attributes a refusal carries beside its code, message and suggestion, each
#: public by construction. Every transport copies those an exception has into
#: its error body under the same key, through ``refusal_fields``, so a class
#: that adds one (#777's unreadable candidates) is mapped on REST, MCP and the
#: CLI by naming it here. ``errors`` (#1284) is the structured half of a
#: validation refusal -- one row per refused field -- and reaches the same
#: three surfaces by being named here. ``skipped`` is a refused worktree
#: submission's changes left out (``[{path, reason}]``, KB-relative). Not every
#: extra goes through it yet:
#: ``UndeclaredTypeError.declared_types`` is still copied by MCP's ``_refusal``
#: and REST's write-refusal path themselves, with their own suggestion text.
REFUSAL_FIELDS: tuple[str, ...] = (
    "candidate_kbs",
    "did_you_mean",
    "errors",
    "skipped",
    "candidates",
)


def refusal_fields(exc: BaseException) -> dict:
    """The ``REFUSAL_FIELDS`` ``exc`` carries, keyed by name (absent ones left out).

    Only a ``PyriteError``'s: the same name on another exception is not Pyrite's."""
    out: dict = {}
    if not isinstance(exc, PyriteError):
        return out
    for name in REFUSAL_FIELDS:
        value = getattr(exc, name, None)
        if value is not None:
            out[name] = value
    return out


def json_safe_value(value):
    """A JSON-serialisable stand-in for a refused value (#1381 review).

    A row's ``got`` is whatever the caller wrote, and the row travels as JSON:
    a ``yaml`` date used to make the answer unrenderable on the CLI
    (``NO_OUTCOME``) and an ``Infinity`` in a request body used to raise
    ``ValueError: Out of range float values are not JSON compliant`` while
    serialising a 400. A date becomes its ISO string and a non-finite float its
    text, so the refusal still says what was refused.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)  # 'inf', '-inf', 'nan'
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    if isinstance(value, (set, frozenset)):
        return sorted((json_safe_value(item) for item in value), key=repr)
    if isinstance(value, (list, tuple)):
        return [json_safe_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): json_safe_value(item) for key, item in value.items()}
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return str(value)


#: The row keys whose values are the caller's own, and so the ones that can
#: carry a date or a non-finite float into a JSON body.
_VALUE_KEYS = ("got", "expected")


def json_safe_row(row: dict) -> dict:
    """``row`` with its refused values made JSON-safe, everything else untouched."""
    safe = dict(row)
    for key in _VALUE_KEYS:
        if key in safe:
            safe[key] = json_safe_value(safe[key])
    return safe


def refusal_row_text(row: dict | str) -> str:
    """One sentence for a refusal row: its ``message``, else ``field: rule`` and the values.

    ``pyrite add --validate-only`` joins rows into ``str(exc)``, and a row built
    from a KB schema carries no ``message`` -- joining the dict printed
    ``{'field': 'org_type', ...}`` where the sentence belonged (#1381 review).
    """
    if isinstance(row, str):
        return row
    message = row.get("message")
    if message:
        return str(message)
    field = row.get("field") or "?"
    rule = row.get("rule")
    head = f"{field}: {rule}" if rule else str(field)
    details = [f"{name} {row[name]!r}" for name in ("expected", "got") if row.get(name) is not None]
    return f"{head} ({', '.join(details)})" if details else head


class KBNotFoundError(PyriteError):
    """Raised when a knowledge base cannot be found.

    The one refusal for a KB name that is unknown, that the caller may not
    read (the same answer, ADR-0037 §4), or that is a shortname outside link
    syntax (#952). ``services/kb_resolver.py`` raises it with a
    ``suggestion`` and ``did_you_mean`` (near matches from the KBs the caller
    may read; the full name for a readable KB's shortname), which every
    transport copies into its body through ``refusal_fields``. Raised bare
    (message only) elsewhere, it carries neither.
    """

    error_code = "KB_NOT_FOUND"
    suggestion: str | None = None
    did_you_mean: list[str] | None = None

    def __init__(
        self,
        message: str,
        *,
        suggestion: str | None = None,
        did_you_mean: list[str] | None = None,
    ):
        super().__init__(message)
        if suggestion is not None:
            self.suggestion = suggestion
        if did_you_mean is not None:
            self.did_you_mean = list(did_you_mean)


class KBReadOnlyError(PyriteError):
    """Raised when attempting to write to a read-only KB."""

    error_code = "KB_READ_ONLY"


class ValidationError(PyriteError):
    """Raised when entry data fails validation.

    Every write refusal is a ValidationError, and carries a stable
    ``error_code`` that REST, MCP and the CLI all report unchanged (#378).
    Subclasses below narrow the code; the base code is ``VALIDATION_FAILED``
    -- the write pipeline's long-documented spelling
    (``docs/json-contracts.md``, ``docs/agent-write-path.md``), which REST's
    write routes, MCP and the CLI all already agreed on before this theme.
    The central handler's table used to say ``VALIDATION_ERROR`` for this
    one case (an under-visited path: a bare ``ValidationError`` reaching the
    handler unmapped, rather than through the write pipeline); that
    disagreement is resolved in favour of the documented code, not the
    handler's, so no transport's ``legacy_error_code`` needs to carry
    ``VALIDATION_FAILED`` -- it was never legacy.
    ``suggestion`` is an optional surface-neutral fix hint.
    """

    error_code = "VALIDATION_FAILED"
    suggestion: str | None = None

    def __init__(
        self, message: str, *, errors: list[dict] | None = None, suggestion: str | None = None
    ):
        super().__init__(message)
        #: One row per refused field, ``{field, rule, message, expected?, got?}``
        #: (#1284). A transport copies it through ``refusal_fields``, so REST,
        #: MCP and the CLI answer the same shape. ``None`` -- the key is then
        #: absent from every body, never an empty list -- when the refusal is
        #: not about a field (a truncated body, a stale id).
        self.errors: list[dict] | None = [json_safe_row(row) for row in errors] if errors else None
        if suggestion is not None:
            self.suggestion = suggestion


class UndeclaredTypeError(ValidationError):
    """A create named a type the KB's kb.yaml does not declare (#197).

    Raised only when the KB declares types at all. Core types are not
    exempt: a KB that declares a schema declares its vocabulary.
    """

    error_code = "UNDECLARED_TYPE"

    def __init__(self, message: str, declared_types: list[str]):
        super().__init__(message)
        self.declared_types = declared_types


class EntryExistsError(ValidationError):
    """A create resolved to an id that already exists. Create never replaces."""

    error_code = "ENTRY_EXISTS"


class SchemaViolationError(ValidationError):
    """The KB schema or a plugin validator rejected the entry (enum, required, range...).

    Its rows are the schema path's own, ``{field, rule, expected, got?, message?}``
    (``pyrite/schema``), so they carry the same ``field`` and ``rule`` the entry
    model's rows do. Construction goes through :class:`ValidationError`, which
    leaves ``errors`` ``None`` when there are no rows -- the key is then absent
    from every body, never an empty list -- so a refusal that is not about a
    field answers the same shape on REST, MCP and the CLI.
    """

    error_code = "SCHEMA_VIOLATION"

    def __init__(
        self,
        message: str,
        errors: list[dict] | None = None,
        *,
        suggestion: str | None = None,
    ):
        # Positional, because `services/kb_service.py` raises it that way; the
        # base class keeps ``None`` for "not about a field".
        super().__init__(message, errors=errors, suggestion=suggestion)


class MetaItemUnmatchedError(ValidationError):
    """A whole-field update would lose a declared meta sub-key (#2568, ADR-0055 3a.12).

    An existing item carries sub-keys the KB's ``meta_fields`` declares
    (``claims[].outcome``) and the update either has no item that matches it
    by record key and ``item_match_hash``, or changes its value while leaving those
    sub-keys beside the new one. Nothing is written. Each ``errors`` row names
    the ``field``, the item's ``key``, the ``sub_keys`` that would be lost, a
    ``reason`` (``key_not_in_update``, ``key_ambiguous``, ``value_changed``)
    and a ``suggestion``; a ``key_not_in_update`` row also carries ``remove``,
    the MCP/REST ``remove`` argument that drops the item. A
    ``VALIDATION_FAILED``-category refusal with its own code."""

    error_code = "META_ITEM_UNMATCHED"


class TruncatedBodyError(ValidationError):
    """ADR-0034 rule 2: a write carried a body marked ``body_truncated``.

    Keeps the base ``VALIDATION_FAILED`` code, which docs/json-contracts.md
    documents for this refusal.
    """

    def __init__(self, message: str, suggestion: str | None = None):
        super().__init__(message)
        self.suggestion = suggestion


class NotAGitRepoError(ValidationError):
    """A git operation was asked of a KB whose directory is not in a git
    repository (#2054). ``pyrite init`` does not run ``git init``, so a new
    user reaches this on the tutorial's commit step.

    Carries ``error_code`` ``NOT_A_GIT_REPO`` (the code push already documents)
    and a ``suggestion`` naming ``git init`` and the KB by name, so REST, MCP
    and the CLI answer the same code and fix. The suggestion carries no path:
    REST and MCP return it verbatim to a network caller, who is never given a
    server path. ``local_suggestion`` adds the KB's path for the local CLI,
    which is not a ``PUBLIC_ATTRIBUTES`` member and so never leaves the
    process by the network. Never retryable.

    ``path`` is the KB's location as the current caller may be told it
    (``kb_files.location_for_caller``): the real path for the local process,
    ``None`` for a network caller, so this class never holds a server path it
    could leak.
    """

    error_code = "NOT_A_GIT_REPO"
    retryable = False

    def __init__(self, kb_name: str, path: object | None):
        super().__init__(
            f"KB '{kb_name}' is not in a git repository",
            suggestion=(
                f"Ask the operator to run `git init` in the directory of KB '{kb_name}' "
                "(`pyrite kb list` shows it), or to point the KB at a path inside an "
                "existing repository."
            ),
        )
        where = f" {shlex.quote(str(path))}" if path else ""
        self.local_suggestion = (
            f"Run `git init{where}` to make the KB directory a repository, "
            "or point the KB at a path inside an existing repository."
        )


class InvalidGitRefError(ValidationError):
    """A caller-supplied git remote, branch or commit id is not acceptable.

    A remote must be one of the repository's configured remotes (never a URL
    or a path); a branch must be a valid branch name that does not begin
    with "-"; a commit id must be 4-64 hex characters (checked before git
    runs) and must name a commit, not a tree or blob (an annotated tag peels
    to its commit). Carries ``error_code`` ``INVALID_REF``.
    """

    error_code = "INVALID_REF"


class RemoteNotAllowedError(ValidationError):
    """A git remote Pyrite would clone from or push to for a caller is not an
    https:// URL on a host in the operator's ``git_allowed_hosts`` setting.
    The message names the setting and never echoes the URL (which can carry
    credentials). Carries ``error_code`` ``REMOTE_NOT_ALLOWED``.
    """

    error_code = "REMOTE_NOT_ALLOWED"


class UnknownTemplateError(ValidationError):
    """``pyrite init --template`` named a template that does not exist.

    Carries ``error_code`` ``UNKNOWN_TEMPLATE`` and a ``suggestion`` listing
    the available templates, so the CLI answers the same code in text and
    JSON output. Never retryable.
    """

    error_code = "UNKNOWN_TEMPLATE"
    retryable = False

    def __init__(self, template: str, available: list[str]):
        super().__init__(
            f"Unknown template '{template}'.",
            suggestion=f"Available templates: {', '.join(available)}",
        )


class RegistrationIncompleteError(PyriteError):
    """A subscribe or fork was refused or failed, and undoing what it had
    created did not finish: ``left_behind`` names what remains by repository,
    KB and ``owner/repo``, never by a server path. Not retryable: a retry
    meets the remains (a repository row still claims the name) until they are
    removed. Carries ``error_code`` ``REGISTRATION_INCOMPLETE``.
    """

    error_code = "REGISTRATION_INCOMPLETE"
    retryable = False

    def __init__(self, name: str, left_behind: list[str]):
        self.left_behind = list(left_behind)
        super().__init__(
            f"The registration of '{name}' failed and could not be fully undone; still "
            f"present: {', '.join(self.left_behind)}. Remove these before trying again"
        )


class UnsafeDestinationError(ValidationError):
    """A path Pyrite would create or write does not resolve inside the
    directory Pyrite chose for it (a link, or a name leading out of it).
    Nothing is written. Carries ``error_code`` ``UNSAFE_DESTINATION``.
    """

    error_code = "UNSAFE_DESTINATION"


class LandingRefusedError(ValidationError):
    """A write with no place to land under its KB's `landing` (ADR-0044 §1):
    refused, and nothing is written. Carries ``error_code`` ``LANDING_REFUSED``."""

    error_code = "LANDING_REFUSED"


class ChangeSetRecordRefusedError(LandingRefusedError):
    """A database-only record (a review verdict, a raw SQL write) asked of a
    change set. The change set's index is discarded when it merges, so the
    record would be lost: refused, before anything is written."""


class FrontmatterError(ValidationError):
    """Raised when YAML frontmatter is malformed or not a mapping.

    A ValidationError subclass so existing ``except ValidationError`` handlers
    continue to catch it, while callers that care specifically about parse
    failures can catch this narrower type. Its own code, not the base
    ``VALIDATION_FAILED``: REST has always answered 422 ``INVALID_FRONTMATTER``
    for this specific case.
    """

    error_code = "INVALID_FRONTMATTER"


class EntryUnreadableError(FrontmatterError):
    """One or more files that may hold an entry id exist on disk but cannot
    be read or parsed (#777, maintainer decisions 2026-10-14 and 2026-10-23).

    ``ENTRY_UNREADABLE`` (HTTP 422) is the single public code for every case
    where a file exists on disk but cannot be read: broken YAML, non-UTF-8
    bytes, unreadable permissions, duplicate keys, non-mapping roots,
    unparseable ``__collection.yaml``, and (via subclass ``EntryLoadError``)
    files whose declared type's loader refuses them. Never subclasses
    ``EntryNotFoundError``.

    ``candidates`` carries one public dict per unreadable candidate file:
    KB-relative ``path``, ``reason`` (in ``index health``'s vocabulary:
    ``malformed_frontmatter``, ``unreadable_files``, or
    ``unmodellable_frontmatter``), ``matched_by`` (``"id_line"`` or
    ``"filename"``), and optional ``line`` / ``column`` integers. Every
    transport copies ``candidates`` via ``REFUSAL_FIELDS`` when set.
    """

    error_code = "ENTRY_UNREADABLE"

    def __init__(
        self,
        message: str,
        *,
        entry_id: str | None = None,
        candidates: list[dict[str, object]] | None = None,
    ):
        super().__init__(message)
        self.entry_id = entry_id
        self.candidates: list[dict[str, object]] | None = (
            list(candidates) if candidates is not None else None
        )


class EntryLoadError(EntryUnreadableError):
    """A file whose frontmatter parses to a mapping that the type it declares
    cannot load: its loader raised (a value it will not convert, a shape it
    will not hold, a plugin loader's own check). ADR-0042 decision 8a.

    The file is never another type (#1261). Pyrite reads it partially (the
    single-entry read, ``KBRepository.load_for_read``) and writes it not at
    all: every writer loads strictly, so this reaches the caller before any
    operation, validator or hook runs, and nothing is written. The reconcile
    lists the file under ``malformed`` and indexes no row for it, as for any
    other ``FrontmatterError``.

    Shares ``ENTRY_UNREADABLE`` (HTTP 422) with :class:`EntryUnreadableError`
    (#777, maintainer decision 2026-10-14). The message names the file by its
    path relative to the KB (ADR-0037 section 3), the declared type, the
    refused fields when the refusal is isolated to fields, and the loader's
    message. ``path`` is the absolute path (for the server's own use, never a
    message), ``fields`` maps each refused file key (``rank``,
    ``metadata.rank``) to the loader's message for it, empty when no field
    alone explains the refusal, and the loader's exception is the
    ``__cause__``.
    """

    error_code = "ENTRY_UNREADABLE"

    def __init__(
        self,
        message: str,
        *,
        path=None,
        entry_type: str | None = None,
        rel_path: str | None = None,
        fields: dict[str, str] | None = None,
        loader_message: str = "",
    ):
        super().__init__(message)
        self.path = path
        self.entry_type = entry_type
        self.rel_path = rel_path
        self.fields = dict(fields or {})
        self.loader_message = loader_message


class UpdateWouldNotLoadError(ValidationError):
    """The proposed update failed to load before it could be written.

    The cause's loader message and field messages must already be text for
    the caller; this constructor does not filter outside text.
    """

    def __init__(self, entry_id: str, cause: EntryLoadError):
        # The repository already filters loader details for network callers.
        errors = [
            {
                "field": field,
                "rule": "entry_load",
                "message": (
                    "The entry type refused this field."
                    if message == OUTSIDE_TEXT_WITHHELD
                    else message
                ),
            }
            for field, message in cause.fields.items()
        ]
        reason = cause.loader_message
        if cause.fields:
            reason = f"{', '.join(cause.fields)} ({reason})"
        super().__init__(
            f"Cannot update '{entry_id}': the result would not load ({reason}), "
            "so nothing was written. The file is unchanged.",
            errors=errors,
        )


class YamlLimitError(FrontmatterError):
    """A YAML document has a recursive alias or exceeds a loader bound.

    Raised at load, before an entry is built, by ``pyrite.utils.yaml``. Only
    the local operator sees the filename and key of a recursive alias.
    """


class PluginError(PyriteError):
    """Raised when a plugin operation fails.

    ``str()`` can carry server-side detail depending on the raise site --
    a plugin's import traceback fragment, a real filesystem path to the
    failing plugin module (``plugins/registry.py``), a driver's own error
    text (``llm_service.py``). A class cannot tell which raise site built
    it, so ADR-0037 §3 gives the whole class a fixed, safe
    ``public_message`` rather than trusting every existing and future raise
    site to phrase itself safely; the real detail still reaches the server
    log (5xx: with a traceback; sub-500: a plain ``logger.warning`` line --
    see ``server/errors.py``/``mcp_server._refusal``).
    """

    error_code = "PLUGIN_ERROR"
    public_message = (
        "A plugin operation failed. An administrator needs to check the server "
        "log for which plugin and why."
    )


class DroppedHookRefusedError(PluginError):
    """`hook_runner.py` refused a write because a plugin's `before_*` hook
    for this KB type was dropped at registration for not matching the
    `(entry, ctx)` contract (#506, narrowing #501's fixed
    `PluginError.public_message`).

    The message names only the hook name and the KB type -- both
    caller/plugin-registration values, never server-side detail (no
    traceback fragment, no real path) -- so it is safe by construction,
    unlike the base `PluginError`, which also covers raise sites that do
    carry unsafe detail.
    """

    #: Overrides the base PluginError's fixed sentence -- this class's own
    #: message is always safe, so str(exc) should reach every transport.
    public_message = None


class MissingOptionalDependencyError(PluginError):
    """A provider client needed an optional dependency that is not
    installed (`llm_service.py`'s Anthropic/OpenAI SDK checks, #506,
    narrowing #501's fixed `PluginError.public_message`).

    The message is a fixed, safe `pip install` hint naming the package --
    never server-side detail -- so it is safe by construction.
    """

    #: Overrides the base PluginError's fixed sentence -- this class's own
    #: message is always safe, so str(exc) should reach every transport.
    public_message = None


class StorageError(PyriteError):
    """Raised when a storage operation fails.

    ``retryable`` says whether the same call could succeed if made again. It is
    False here: schema drift, a missing table and a corrupt file fail the same
    way every time. Only ``StorageBusyError`` sets it.

    ``str()`` can carry server-side detail depending on the raise site -- a
    database driver's own error text, a real filesystem path
    (``kb_service.py``'s reindex-after-rename messages, ``worktree_service.py``).
    Same reasoning as ``PluginError`` above: ADR-0037 §3 gives the whole class
    a fixed, safe ``public_message``; the real detail still reaches the
    server log.
    """

    error_code = "STORAGE_ERROR"
    public_message = (
        "A storage operation failed. An administrator needs to check the server "
        "log for the underlying error."
    )
    retryable: bool = False
    suggestion: str | None = None


class IndexSyncRecoveryHintError(StorageError):
    """A rename's file operation on disk succeeded, but the index sync that
    should follow it failed or left the new id unresolved (`kb_service.py`'s
    `rename_entry`, #506, narrowing #501's fixed `StorageError.public_message`).

    The message names only the two entry ids -- never a real filesystem path
    or driver detail -- so it is safe by construction; the recovery hint
    ("Run `pyrite index sync`") is real and actionable, unlike the base
    `StorageError`'s generic "check the server log" (written for raise sites
    that genuinely can't say more). The caught exception that triggered this
    (an OSError naming a real path, a driver's own error text -- NOT
    guaranteed safe) is deliberately never interpolated into the message; it
    is logged instead (#509 round 1 cold read caught an earlier version that
    did interpolate it).
    """

    #: Overrides the base StorageError's fixed sentence -- this class's own
    #: message is always safe, so str(exc) should reach every transport.
    public_message = None


class IndexSchemaRefusedError(StorageError):
    """The index on disk cannot be brought to this build's schema, so it is
    not opened (#1260).

    Raised by the repair step that runs on every open
    (`pyrite/storage/schema_repair.py`): a model column SQLite cannot add in
    place (``NOT NULL`` with no default, a key), or a migration or repair the
    file refused (read-only, out of space). Every command that opens the index
    gets this one refusal instead of a raw ``OperationalError`` later.

    The message names only schema versions and ``table.column`` names -- never
    a path or the driver's own text, which is logged instead -- so it is safe
    by construction and shown as is, like `IndexSyncRecoveryHintError`. The
    base class's fixed sentence would hide the one thing the user needs.
    """

    public_message = None  # type: ignore[assignment]  # the base pins str; None shows str(exc)


class PostgresSchemaShadowedError(StorageError):
    """A Postgres startup that would hide an existing instance is refused (#718).

    The connection's own schema (``current_schema()``) holds no Pyrite tables,
    but a schema later on its ``search_path`` does: the default ``"$user",
    public`` with a newly created, empty ``"$user"`` schema in front of an
    instance in ``public`` is the usual way to get here. Upgrading would build
    a new, empty instance in the first schema, and every query would then read
    it instead of the real one: nothing deleted, but the data no longer
    visible. So `alembic_chain.upgrade_to_head` refuses before anything is
    written, unless ``PYRITE_POSTGRES_ALLOW_NEW_INSTANCE`` asks for a new
    instance there on purpose (maintainer decision on #1820, option b).

    The message names only schema names (operator configuration, never a path
    or the driver's text), so it is shown as is, like `IndexSchemaRefusedError`.
    """

    error_code = "POSTGRES_SCHEMA_SHADOWED"
    public_message = None  # type: ignore[assignment]  # the base pins str; None shows str(exc)


class StorageBusyError(StorageError):
    """A transient storage fault: the database was locked or busy (#431).

    The one ``StorageError`` a caller may retry: another connection held a
    lock, and the same call can succeed once it is released. REST still maps
    it to ``STORAGE_ERROR`` 500; MCP reports it with ``retryable: true``.
    """

    retryable = True


class ConflictError(PyriteError):
    """A write lost the race for its file and nothing was written (ADR-0042
    decision 10, #955).

    The update re-reads the file and re-applies its operations when the file
    changed between its read and its replace (``FileChanged``), at most five
    times; a file that keeps changing is this. Safe to show: the message
    names the entry and the KB, never a path. REST answers 409 (the
    ``CONFLICT`` row), MCP ``CONFLICT`` with ``retryable``, the CLI its
    refusal shape with the same code.
    """

    error_code = "CONFLICT"
    retryable = True


class KBProtectedError(PyriteError):
    """Raised when attempting to modify/remove a config-protected KB."""

    error_code = "KB_PROTECTED"


class ConfigError(PyriteError):
    """Raised when configuration is invalid.

    ``str()`` can carry server-side detail depending on the raise site -- a
    real filesystem path (``config.py::refuse_outside_tree``'s confined-root
    check), the raw name/value of an environment variable
    (``body_bounds.py``, already safe, but not every future raise site is
    guaranteed to stay that way). Same reasoning as ``PluginError`` and
    ``StorageError`` above: ADR-0037 §3 gives the whole class a fixed, safe
    ``public_message``; the real detail still reaches the server log.
    Subclasses that already set their own (``ConfigSaveRefusedError`` #377,
    ``ConfigFileUnreadableError``) are unaffected -- their own class
    attribute wins over this base default.
    """

    error_code = "CONFIG_CONFLICT"
    public_message = (
        "The configuration is invalid. An administrator needs to check the "
        "server log for the file and the problem."
    )


class BrandingInvalidError(PyriteError):
    """Raised when ``branding.yaml`` exists but cannot be parsed, or it or
    one of its nested mappings (``meta``, ``mcp``) is not a mapping (#408).

    ``str()`` names the real branding.yaml path and the parser's own text --
    useful in the server log, not safe to return over HTTP or MCP: every
    caller of ``BrandingService`` runs on an anonymous or always-public
    path (``/config/branding``, the MCP ``research_topic`` prompt, the KB
    README footer), with no admin in the loop (#445's cold read).
    ``public_message`` is safe to show; it names neither.
    """

    error_code = "BRANDING_INVALID"
    public_message = (
        "The server's branding configuration is invalid and could not be loaded. "
        "An administrator needs to fix branding.yaml; the server log names the "
        "file and the problem."
    )


class KBNameReservedError(ConfigError):
    """A new KB's name is one an API route uses (``kb_names.RESERVED_KB_NAMES``).

    The message names only the caller's own KB name, so it is shown on every
    transport, unlike the base ``ConfigError``'s fixed sentence; the code
    stays the base's.
    """

    public_message = None


class InvalidKBNameError(ConfigError):
    """A new KB's name is not a plain name (#2244, finding 2).

    ``KBRegistryService.add_kb`` refuses a name ``is_plain_kb_name`` rejects
    with ``kb_names.refuse_non_plain_kb_name``, before the registry lookup
    and before anything touches the disk. The paths that write ``config.yaml``
    directly (``pyrite init``, ``repo add --discover`` and ``pyrite-admin``)
    call the same helper at their own site. Only new registrations are checked:
    KBs already written by hand in ``config.yaml`` keep their names.

    The message names only the caller's own KB name and the plain-name rule,
    so it is shown on every transport, unlike the base ``ConfigError``'s
    fixed sentence; the code stays the base's, like ``KBNameReservedError``.
    """

    public_message = None


class KBAlreadyExistsError(ConfigError):
    """`KBRegistryService.add_kb` refused: a KB with this name is already
    registered (#506, narrowing #501's fixed `ConfigError.public_message`).

    The message names only the KB's own name -- caller-supplied, never
    server-side detail -- so it is safe by construction; unlike the base
    `ConfigError`, which also covers raise sites that DO carry unsafe detail
    (a confined-root path, a driver's own text), this one never does. REST's
    own `except ConfigError` catch at this call (`admin.py`) already answers
    ``{"code": "CONFLICT", "message": str(e)}`` by hand; giving MCP the same
    code and an unmasked message here is what makes both transports agree.
    """

    error_code = "CONFLICT"
    #: Overrides the base ConfigError's fixed sentence -- this class's own
    #: message is always safe, so str(exc) should reach every transport.
    public_message = None


class KBDefinedInConfigError(ConfigError):
    """`KBRegistryService.update_kb` refused to change a KB an operator defined
    by hand in config.yaml.

    That entry is the KB's source of truth: the access policy reads its
    ``default_role`` before the registry row, and every entry save and sync
    rewrites the row's metadata from the file. The server rewrites config.yaml
    entries only for KBs it wrote there itself (ephemeral and
    repo-subscribed ones, on evidence only the server writes); an operator's
    own entry is theirs to edit, followed by a restart.

    The message names the KB (caller-supplied), the fields asked for, and the
    config file by its basename, never its path, so it is safe to show.
    """

    error_code = "KB_DEFINED_IN_CONFIG"
    public_message = None


class ConfigSaveRefusedError(ConfigError):
    """A config save was refused: it would drop KBs the caller did not name,
    or the file on disk could not be read to check (#377).

    ``str()`` is the operator's message: it names the real config file and the
    KBs. ``public_message`` is safe to return over HTTP.
    """

    error_code = "CONFIG_SAVE_REFUSED"
    public_message = (
        "The configuration was not saved: the config file changed since the server "
        "loaded it. Restart the server so it reads the current file, then re-run the "
        "request; the server log names the file and the knowledge bases."
    )

    def __init__(self, message: str, *, config_file=None, dropped: list[str] | None = None):
        super().__init__(message)
        self.config_file = config_file
        self.dropped = list(dropped or [])


class ConfigFileUnreadableError(ConfigSaveRefusedError):
    """The config file on disk could not be read as a registry (unparseable,
    not a mapping, an entry with no name), so a save cannot check what it
    would drop. Restarting does not help -- the server would fail to load the
    same file -- so the advice is to fix or move it.
    """

    public_message = (
        "The configuration was not saved: the config file on the server could not "
        "be read. An administrator needs to fix or move config.yaml; the server log "
        "names the file and the problem."
    )


class QuerySyntaxError(PyriteError):
    """Raised for a blank search query or one the backend cannot parse.

    Deterministic and not retryable — the query needs to change, retrying
    unchanged will fail identically. Carries an ``error_code`` attribute
    (``QUERY_SYNTAX``) so REST/MCP/CLI handlers can surface a stable
    identifier instead of falling through to a generic internal error.
    """

    error_code = "QUERY_SYNTAX"
    quoting_suggestion = (
        "quote tokens containing - : . yourself when your query uses AND/OR/NOT or phrase quotes"
    )

    def __init__(self, message: str, *, suggestion: str | None = None) -> None:
        super().__init__(message)
        self.suggestion = suggestion


class QueryTooLongError(ValidationError):
    """A search query is longer than the fixed maximum length.

    Raised before any sanitizing or searching runs, on every surface, so the
    cost of preparing a query is bounded by the cap. A query is never silently
    truncated. Carries ``error_code`` ``QUERY_TOO_LONG``; REST maps it to 422.
    """

    error_code = "QUERY_TOO_LONG"


class QueryClauseError(ValidationError):
    """A ``where`` clause or an aggregate that cannot be read or answered (ADR-0056).

    One code for every fault: bad syntax, an unknown protocol, attribute or
    operator, a value of the wrong type, a reserved word. ``position`` is the
    offset of the fault in ``clause``, counted in characters from 0.
    """

    error_code = "QUERY_CLAUSE"

    def __init__(self, message: str, *, clause: str = "", position: int = 0) -> None:
        super().__init__(
            f"{message} (at character {position} of `{clause}`)" if clause else message
        )
        self.reason = message
        self.clause = clause
        self.position = position


class EngineUnsupportedError(PyriteError):
    """The engine behind the interface does not offer what was asked
    (``pyrite.engine``). Never a pass and never an empty answer: a caller can
    tell "cannot say" from "nothing there". Deterministic, not retryable.
    """

    error_code = "ENGINE_UNSUPPORTED"


class InvalidParameterError(ValidationError):
    """A tool argument's value cannot be read as its declared type.

    Raised by the MCP dispatcher when a declared-boolean argument is
    neither a JSON bool nor the string "true"/"false" (#1744). MCP
    answered this refusal with the ``INVALID_PARAMETER`` literal at each
    handler before the class existed; the class carries that same code,
    so the answer a client sees is unchanged. It bases on
    ``ValidationError``, not ``PyriteError``, so REST maps it to 422, not
    500: the caller's argument is wrong, not the server. Deterministic
    and not retryable: the value needs to change, retrying unchanged
    will fail identically.
    """

    error_code = "INVALID_PARAMETER"


class ClipperBlockedHostError(PyriteError):
    """Raised when the web clipper refuses to fetch a URL because the
    resolved host is on the SSRF blocklist (loopback, link-local,
    RFC1918 private, reserved IPv4/IPv6 ranges) or because the URL uses
    a non-http(s) scheme.

    Carries an ``error_code`` attribute (``CLIPPER_BLOCKED_HOST``) so
    REST/MCP handlers can surface a stable identifier.
    """

    error_code = "CLIPPER_BLOCKED_HOST"


class ClipperTooLargeError(PyriteError):
    """Raised when a page the web clipper fetches is larger than the byte cap,
    counted after decompression. The message is Pyrite's own and safe to show."""

    error_code = "CLIP_TOO_LARGE"


class LastAdminError(ValidationError):
    """AuthService.set_role refused to demote the last global admin (#416).

    A ValidationError subclass so any generic ``except ValidationError``
    handler still catches it, but with its own ``error_code`` so a route
    that wants to label *this specific* refusal (409 LAST_ADMIN) does not
    also mislabel every other validation failure from the same call the
    same way.
    """

    error_code = "LAST_ADMIN"


class AccessDenied(PyriteError):  # noqa: N818 -- named "AccessDenied" verbatim by ADR-0037 §3
    """ADR-0037 §3: a denial is an exception in the same hierarchy, not a
    bespoke ``HTTPException`` or MCP refusal dict a surface builds by hand.

    Not raised by any surface yet -- theme 1 (the policy point, #383) and
    theme 3b/3c (REST's write and instance routes) are what raises these.
    This theme only needs the classes and their codes to exist, so those
    later themes, and this theme's transports, have something to map.

    A concealment denial is deliberately **not** a subclass here: an
    unreadable KB raises the not-found exception itself
    (``KBNotFoundError``/``EntryNotFoundError``), so no transport can tell a
    private KB apart from a missing one, even by accident (ADR-0037 §4).
    """


class NotAuthenticated(AccessDenied):
    """No principal at all -- the caller sent no credential, or an invalid
    one. REST's 401; MCP and the CLI report the same code.
    """

    error_code = "UNAUTHENTICATED"


class Forbidden(AccessDenied):
    """A principal exists but lacks the action on the resource. REST's 403;
    MCP and the CLI report the same code.
    """

    error_code = "FORBIDDEN"


class EntryValueError(ValidationError, ValueError):
    """An entry value Pyrite cannot store or index, said in Pyrite's words for
    the caller (``metadata cannot be stored as JSON``, ``date is a list, not a
    value the index can store``). A ``ValueError`` too, so code that caught
    the built-in keeps working; a ``ValidationError`` so every surface shows
    its text (``public_text``)."""


class RefusedValueError(ValidationError, ValueError):
    """A value Pyrite refuses, said in Pyrite's words for the caller (a field
    path that names no field, a sign-up refused, a KB name that is not
    allowed). A ``ValueError`` too, so code that caught the built-in keeps
    working; a ``ValidationError`` so ``public_text`` shows its text to a
    network caller, where a plain ``ValueError``'s text -- which may come
    from anywhere -- is withheld (ADR-0052 N3)."""


class EntryTypeError(ValidationError, TypeError):
    """An entry value of a type Pyrite cannot use (``title must be a string,
    got a list``; ``cannot derive an id: title is a list``). A ``TypeError``
    too, so code that caught the built-in keeps working."""


class KBNotInConfigError(KBNotFoundError, ValueError):
    """``KB_NOT_FOUND`` from code that raised a ``ValueError`` before: the
    message names only the KB the caller asked for."""


class KBPathNotAllowedError(Forbidden):
    """A network caller asked to register a KB at a path outside the
    configured ``settings.kb_roots`` (``KBRegistryService.add_kb``). The local
    operator registers any path; over the network (REST, MCP with a
    principal) only a folder under a root. The message is fixed text naming
    no root and no other server path: it is only ever raised to a network
    caller, and no network caller receives a server path.
    """

    error_code = "KB_PATH_NOT_ALLOWED"


class KBPresetPathTakenError(PyriteError):
    """Registering a KB with a preset found a name that is not a folder (a
    file, a link to one or through one, a link loop) where the preset makes a
    folder (one of its directories, or ``_templates``); nothing was written:
    no ``kb.yaml``, no folder, no template, no registry row
    (``KBRegistryService._apply_preset``). The message names the
    KB-relative path only, never a server path.
    """

    error_code = "PATH_EXISTS"

    def __init__(self, kb_type: str, rel_path: str) -> None:
        super().__init__(
            f"Cannot apply the '{kb_type}' preset: '{rel_path}' in the KB's folder is "
            "not a folder (a file, or a link that leads to no folder), where the preset "
            "makes a folder; nothing was written"
        )
        self.suggestion = "move, rename or replace that name, then register the KB again"


class InvalidQATierError(ValidationError):
    """A QA tier that does not exist was asked for (#795).

    ``QA_TIERS`` in ``services/qa_service.py`` lists the tiers QA runs. Any
    other value is refused before anything is checked or recorded, so a
    record never names a tier no check stands behind.
    """

    error_code = "INVALID_TIER"


class AINotConfiguredError(PyriteError):
    """A QA tier needs a model and none is configured (#795).

    The same code REST's AI routes answer (``endpoints/ai_ep.py``). Refused
    before anything is recorded: a tier that cannot run writes no record and
    is never reported as a pass.
    """

    error_code = "AI_NOT_CONFIGURED"
    suggestion = "Set ai_provider, ai_api_key and ai_model in the config, or use tier 1."


class EvaluationFailedError(PyriteError):
    """A model-judged check did not run to an answer (#795).

    The model call raised, or its reply was empty, not JSON, not a list, or
    did not answer every rubric item it was asked. ``reason`` says which.
    Not an empty finding list: a check that did not answer is not a pass.
    """

    error_code = "EVALUATION_FAILED"

    def __init__(self, entry_id: str, reason: str):
        self.entry_id = entry_id
        self.reason = reason
        super().__init__(f"Tier 2 evaluation of '{entry_id}' did not run: {reason}")


class KBUnreadableError(PyriteError):
    """A KB's folder is missing or cannot be read (#950).

    QA refuses to assess it: no record could be read back from, or written
    to, a folder that is not there, and writing one would recreate a missing
    folder. The message names the KB and the reason, never the path.
    """

    error_code = "KB_UNREADABLE"


class KBFolderMissingError(KBUnreadableError):
    """A registered KB whose folder is not there (#2403, #2123): the path is
    missing, is a file, or is a symbolic link to nothing.

    Raised by ``KBConfig.require_folder``, which ``kb_resolver.resolve_kb``
    asks after the scope check, so a caller who may not read the KB is told
    ``KB_NOT_FOUND`` first, whatever its folder holds (ADR-0037 §4). A place
    Pyrite could not look is never an empty answer (``kb/design.md``
    principle 2): every command on that KB refuses, and its index rows are
    kept (#1542). Never retryable. One fixed text that names the KB, which
    the caller named and may read, and never the path (ADR-0052 N3).
    """

    retryable = False
    suggestion = (
        "Restore the KB's folder, then retry. To stop using the KB, remove it "
        "(`pyrite kb remove <name>`, or its entry in config.yaml)."
    )

    def __init__(self, kb_name: str) -> None:
        self.kb_name = kb_name
        super().__init__(
            f"KB '{kb_name}' has no folder: its path is missing or is not a "
            "folder, so Pyrite cannot read it. Its index rows are kept."
        )


class KBConfigInvalidError(KBUnreadableError):
    """A KB's ``kb.yaml`` can be read and cannot be loaded as a mapping (#1547):
    bytes that are not UTF-8, a YAML syntax error, a duplicate key, a document
    over the YAML limits, or a top level that is not a mapping.

    Not ``KB_UNREADABLE``: the OS let Pyrite read the file, and the fix is to
    correct the file, not its permissions. A subclass of ``KBUnreadableError``
    so every catch site #1542 added passes it on with its own code, never
    retryable.

    One text everywhere: ``str()`` and ``public_message`` are the same fixed
    sentence, which names no KB, no path and nothing the parser said, so any
    print site (``pyrite-read``, an extension's own ``str(e)``) shows it; the
    constructor takes no text. The parser's exception is ``__cause__``: only
    the local process is shown its words, through ``outside_text``
    (``pyrite kb list``'s ``error_detail``, index health, the load's log
    line), since they quote the operator's file (ADR-0052 N3). A KB in this
    state is never read as having no schema: whatever needs its schema stops
    with this error, and the reconcile refuses before it plans, so no row is
    removed.
    Raised by ``pyrite.utils.yaml.read_kb_yaml``.
    """

    error_code = "KB_CONFIG_INVALID"
    MESSAGE = (
        "This knowledge base's kb.yaml could not be loaded (it is not valid UTF-8 "
        "YAML holding a mapping); the operator needs to correct the file."
    )
    # Equal to str(): set so no reader can fall back to a text quoting the
    # file. Nothing is masked; tests/test_public_message_logged_once.py
    # reviews it as a fixed-text class.
    public_message = MESSAGE
    retryable = False

    def __init__(self) -> None:
        super().__init__(self.MESSAGE)
