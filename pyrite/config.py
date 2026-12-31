"""
Multi-KB Configuration System

Manages configuration for multiple knowledge bases with different types (events, research).
Configuration is loaded from:
1. ~/.pyrite/config.yaml (global)
2. Environment variables (overrides)
3. Individual kb.yaml files in each KB root
"""

import contextlib
import copy
import difflib
import errno
import logging
import os
import re
import sys
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pyrite.exceptions import (
    ConfigError,
    ConfigFileUnreadableError,
    ConfigSaveRefusedError,
    ValidationError,
)
from pyrite.utils.private_files import create_private_file
from pyrite.utils.terminal_text import inert
from pyrite.utils.yaml import dump_yaml_file, load_yaml_file, read_kb_yaml

logger = logging.getLogger(__name__)

# No ``.env`` is read. Operator settings come only from the operator's
# environment, the trusted config dir or explicit flags: a ``.env`` found by
# walking up from the install or the working directory may belong to an
# untrusted checkout, and its PYRITE_* keys would land as trusted overrides
# (_apply_env_overrides) that _restrict_untrusted refuses from that same tree.


class KBType(StrEnum):
    """Knowledge Base type (legacy compat — prefer string kb_type)."""

    EVENTS = "events"
    RESEARCH = "research"
    GENERIC = "generic"


# Where a non-operator's write to a KB lands (ADR-0044 §1). `canonical`: on the
# KB's own files, as every write does today. `review`: in that user's change
# set, reaching the canonical files only by review. Set by the operator in the
# config file only (ADR-0039 decision 1) -- never in kb.yaml, never by a surface.
LANDINGS = ("canonical", "review")

#: The values a KB's ``default_role`` may hold. None (absent) is the instance
#: default; "none" closes the KB to every caller without a grant.
KB_DEFAULT_ROLES = ("none", "read", "write")


def validate_kb_default_role(value: Any, where: str) -> str | None:
    """The one check of a KB's ``default_role``, for every source.

    The config file, the file the environment names, ``KBConfig`` built in
    code, the index's registry row, the registry service and the REST admin
    endpoint all ask here. Returns the value (None for absent) or raises
    ``ConfigError`` naming `where`. Exact spellings only: the role check
    hands a KB's default_role to every user with global access as their
    role (``access_policy.kb_role`` step 3), so a value outside these is
    never carried through, and no case or blank is guessed at.
    """
    if value is None or (isinstance(value, str) and value in KB_DEFAULT_ROLES):
        return value
    raise ConfigError(
        f"{where}: default_role must be 'none', 'read' or 'write' (or absent for the "
        f"instance default), not {value!r}"
    )


@dataclass
class KBConfig:
    """Configuration for a single knowledge base."""

    name: str
    path: Path
    kb_type: str = "generic"  # Free-form string: "events", "research", "generic", etc.
    description: str = ""
    read_only: bool = False
    remote: str | None = None  # Git remote URL
    shortname: str | None = None  # Short alias for cross-KB links (e.g. "dev", "ops")
    ephemeral: bool = False  # Marks KB as temporary
    ttl: int | None = None  # TTL in seconds for ephemeral KBs
    created_at_ts: float | None = None  # Creation timestamp for TTL calculation
    default_role: str | None = None  # None=use global role, "read"=public, "none"=private
    landing: str = "canonical"  # one of LANDINGS; see AccessPolicy.lands_in

    # Repository reference (for multi-KB repos)
    repo: str | None = None  # Name of parent repo (if KB is inside a repo)
    repo_subpath: str = ""  # Relative path within repo (e.g., "timeline/events")

    # Loaded from kb.yaml if present
    schema: dict[str, Any] | None = None
    types: dict[str, Any] | None = None
    policies: dict[str, Any] | None = None

    # Internal cache — not serialized. ``_schema_stamp`` is the identity of
    # the kb.yaml the cached schema was read from (``_kb_yaml_stamp``): a
    # cache is served only while the file is still that file (#1547).
    _schema_cache: Any = field(default=None, init=False, repr=False)
    _schema_stamp: Any = field(default=None, init=False, repr=False)
    # The kb.yaml identity whose load failure this process has logged, so
    # the parser's words reach its log once per file, not once per read.
    _logged_stamp: Any = field(default=None, init=False, repr=False)

    def __post_init__(self):
        self.path = Path(self.path).expanduser().resolve()
        # Accept enum or string
        if hasattr(self.kb_type, "value"):
            self.kb_type = self.kb_type.value
        self._schema_cache = None
        self.default_role = validate_kb_default_role(self.default_role, f"KB '{self.name}'")
        # A misspelt landing must not quietly mean canonical: it fails at load.
        if self.landing not in LANDINGS:
            raise ConfigError(
                f"KB '{self.name}': landing must be one of {', '.join(LANDINGS)}, "
                f"not {self.landing!r}"
            )
        # An ephemeral KB has no history to hold a change set (ADR-0029): its
        # writes land on its own files, always.
        if self.ephemeral and self.landing != "canonical":
            raise ConfigError(f"KB '{self.name}': an ephemeral KB's landing is canonical")

    @property
    def is_read_only(self) -> bool:
        """Whether this KB is read-only from the registry or its ``kb.yaml``.

        ``kb.yaml`` may only add a restriction (ADR-0055 7.8): ``read_only: true``
        there makes the KB read-only even when the registry has ``false``;
        ``read_only: false`` in ``kb.yaml`` never lifts the registry's ``true``.
        """
        if self.read_only:
            return True
        if not self.kb_yaml_present:
            return False
        return bool(self.kb_schema.read_only)

    def refuse_writes(self) -> None:
        """Raise `KBReadOnlyError` if this KB is marked ``read_only``.

        The one check every writer of a KB's files asks before it writes:
        `KBService` (every entry write), `SchemaService`, `ExportService`'s
        commit and push, `pyrite ids pin`, `sw migrate-standards`, `pyrite
        readme --write`, the MCP dispatcher for a tool above the read tier,
        and, since a read-only KB takes no change set, the making of a
        user's change set (`WorktreeService.ensure_worktree`, which every
        review-landing write reaches), its submission and its admin merge.
        `tests/test_read_only_kb_refuses_every_writer.py` drives each;
        `tests/test_kb_repository_writes_pass_the_read_only_guard.py` keeps
        every GitService commit, push, merge and worktree-add behind it.
        """
        if self.is_read_only:
            from pyrite.exceptions import KBReadOnlyError

            raise KBReadOnlyError(f"KB is read-only: {self.name}")

    @property
    def kb_yaml_path(self) -> Path:
        """Path to kb.yaml config file."""
        return self.path / "kb.yaml"

    @property
    def kb_yaml_present(self) -> bool:
        """Whether this KB has a kb.yaml, as the KB answers it
        (``KBFiles.present``): a kb.yaml that is a link out of the KB is there
        whatever it points at, and the read refuses it (``OUTSIDE_KB_ROOT``),
        so no answer depends on whether a file outside the KB exists."""
        from .utils.kb_files import KBFiles

        return KBFiles(self.path).present(self.kb_yaml_path)

    @property
    def kb_schema(self) -> "Any":
        """Lazily load and cache the KBSchema object for this KB.

        From ``read_kb_yaml``: a kb.yaml that cannot be loaded raises
        ``KBConfigInvalidError`` (never cached), so this KB is never read
        as having no schema (#1547). The cache is kept only while kb.yaml is
        the file it was read from (``_kb_yaml_stamp``): a long-running
        process (a server) whose kb.yaml is edited, broken or repaired after
        it loaded answers what the file is now, as a fresh process does."""
        stamp = self._kb_yaml_stamp()
        cached = self._schema_cache
        if cached is not None and stamp == self._schema_stamp:
            return cached
        from .exceptions import KBConfigInvalidError
        from .schema import KBSchema

        try:
            schema = KBSchema.from_dict(read_kb_yaml(self.path))
        except KBConfigInvalidError as e:
            self._schema_cache = None
            self.log_config_invalid(e, stamp)
            raise
        # Built here and returned from here: another thread replacing the
        # attribute meanwhile cannot make this call answer None.
        self._schema_cache, self._schema_stamp = schema, stamp
        return schema

    def log_config_invalid(self, error: Any, stamp: Any = None) -> None:
        """Write why this KB's kb.yaml does not load to this process's own log,
        once per kb.yaml identity: the fixed text and the parser's words.

        The log is the operator's, whatever the process (a CLI, ``pyrite-read``,
        ``pyrite-server``), so the words are shown in full here
        (``outside_text(local=True)``); no response carries them (ADR-0052 N3).
        Called at config load (``load_kb_yaml``) and when ``kb_schema`` finds
        the file broken later."""
        from .exceptions import outside_text, public_text

        if stamp is None:
            stamp = self._kb_yaml_stamp()
        if stamp is not None and stamp == self._logged_stamp:
            return
        self._logged_stamp = stamp
        logger.warning(
            "KB %s: %s The parser said: %s",
            self.name,
            public_text(error, already_logged=True),
            outside_text(error.__cause__ or error, local=True, already_logged=True),
        )

    def _kb_yaml_stamp(self) -> tuple[int, ...] | None:
        """The identity of kb.yaml now, for the schema cache only: inode,
        size, and modification and change times in nanoseconds (an atomic
        replace is a new inode; an in-place edit moves the times). None when
        nothing can be stat'ed there. It decides only whether to read again;
        what the KB answers is ``read_kb_yaml``'s."""
        import os

        try:
            st = os.stat(self.kb_yaml_path)
        except OSError:
            return None
        return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def invalidate_schema_cache(self) -> None:
        """Clear cached KBSchema — call after kb.yaml changes."""
        self._schema_cache = None
        self._schema_stamp = None

    def readability_error(self) -> Any:
        """The refusal this KB's files answer now (``KB_YAML_REFUSALS``), or
        None: ``check_readable``, asked live. ``KBFilesUnreadableError``
        (``KB_UNREADABLE``), ``KBConfigInvalidError`` (``KB_CONFIG_INVALID``,
        its parser's error as ``__cause__``) or ``KBFileReadOutsideRootError``
        (``OUTSIDE_KB_ROOT``). Read by ``pyrite kb list`` and ``unreadable``."""
        from .utils.kb_files import KB_YAML_REFUSALS

        try:
            self.check_readable()
        except KB_YAML_REFUSALS as e:
            return e
        return None

    @property
    def unreadable(self) -> str | None:
        """The fixed text of ``readability_error()``, or None: asked now, so a
        KB repaired or broken after the config loaded answers what its files
        are (#1547). Logged by ``load_kb_yaml``; read by ``pyrite kb list``."""
        from .exceptions import public_text

        error = self.readability_error()
        return None if error is None else public_text(error, already_logged=True)

    @property
    def local_db_path(self) -> Path:
        """Path to local SQLite index for this KB."""
        pyrite_dir = self.path / ".pyrite"
        pyrite_dir.mkdir(exist_ok=True)
        return pyrite_dir / "index.db"

    def require_folder(self) -> None:
        """The one presence check for this KB's folder (#2403): return when
        the path is a folder, else raise ``KBFolderMissingError``
        (``KB_UNREADABLE``) when it is missing, is a file, or is a symbolic
        link to nothing, and ``KBFilesUnreadableError`` (``KB_UNREADABLE``
        too) when the OS will not say (a parent Pyrite may not search).

        Asked live, never cached: a long-running server whose KB's folder
        vanishes, or comes back, answers what is on disk now. Only the
        folder itself: a folder it may not list passes here and is refused by
        ``check_readable``; a folder with no kb.yaml is not gone.

        ``kb_resolver.resolve_kb`` asks it after the scope check; the commands
        that report on or remove a KB opt out there (``require_folder=False``).
        ``tests/test_kb_folder_is_asked_once.py`` lists every other place
        that asks whether a KB's folder is there.
        """
        import os
        import stat

        from .exceptions import KBFolderMissingError
        from .utils.kb_files import KBFilesUnreadableError

        try:
            mode = os.stat(self.path).st_mode  # follows a link: a dangling one is missing
        except (FileNotFoundError, NotADirectoryError):
            raise KBFolderMissingError(self.name) from None
        except OSError as e:
            raise KBFilesUnreadableError() from e
        if not stat.S_ISDIR(mode):
            raise KBFolderMissingError(self.name)

    def check_readable(self) -> None:
        """Raise ``KBFilesUnreadableError`` (``KB_UNREADABLE``) when this KB's
        files cannot be read: its folder cannot be listed, whether it has a
        kb.yaml cannot be told, or its kb.yaml is there and cannot be read.
        A missing folder (or a path that is not one) is not this answer:
        ``require_folder`` is (#2403). A kb.yaml that leads outside the KB (a
        link out, a second hard link) raises ``KBFileReadOutsideRootError``
        (``OUTSIDE_KB_ROOT``), as ``kb_schema`` does: the reconcile would
        otherwise read every file against a schema it cannot have and
        retire every row (#1547). Callers catch ``KB_YAML_REFUSALS``.

        The gate in front of anything that would read the KB's absence of
        files as a fact: the reconcile asks it before it may remove a row
        (#1542), so a KB the process cannot read keeps its index rows.

        A kb.yaml that can be read and cannot be loaded as a mapping raises
        ``KBConfigInvalidError`` (``KB_CONFIG_INVALID``) here too, through
        the one loader (``read_kb_yaml``): otherwise every file would parse
        against no schema and the removal pass would retire every row
        (#1547).
        """
        self._read_kb_yaml_or_raise()

    def _read_kb_yaml_or_raise(self) -> dict[str, Any] | None:
        """``check_readable``'s work, returning the kb.yaml mapping it loaded
        (``{}`` with none), or None when the KB's folder is missing (or is
        not a folder). A kb.yaml that leads outside the KB raises
        ``KBFileOutsideRootError``, for the caller to decide."""
        import os

        from .utils.kb_files import KBFilesUnreadableError

        try:
            with os.scandir(self.path) as listing:
                next(listing, None)
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError as e:
            raise KBFilesUnreadableError() from e
        return read_kb_yaml(self.path)  # KBPresenceUnknownError when it cannot tell

    def load_kb_yaml(self) -> bool:
        """Load kb.yaml if it exists. Returns True if loaded.

        Read only inside the KB (``load_yaml_file(kb_root=...)``): a kb.yaml
        that is a link out of the KB, or has more than one hard link, is not
        the KB's, and is left unloaded with a warning here, where every
        registered KB is loaded at once. ``kb_schema`` refuses it
        (``OUTSIDE_KB_ROOT``) for the operations that need it.

        Every registered KB is loaded here at once, so a KB whose files this
        process cannot read (``check_readable``: a folder it may not list or
        search, a kb.yaml it may not open) is logged by name; it never stops
        the load, or one such KB would stop every command on every other KB
        (#1542). Every operation on this KB that needs its files then stops
        with ``KBFilesUnreadableError``.

        A kb.yaml that can be read and cannot be loaded as a mapping is the
        same at this point (#1547): logged by name with the parser's words,
        and the load goes on. Nothing is recorded: ``unreadable``,
        ``readability_error``, ``kb_schema`` and index health ask the file
        again, so a KB broken or repaired later answers what it is now."""
        from .exceptions import KBConfigInvalidError, KBUnreadableError, public_text
        from .utils.kb_files import KBFileOutsideRootError

        # Snapshots of kb.yaml, read by nothing in Pyrite today (kb_schema is
        # the reader); never left holding an earlier file's values.
        self.schema = self.types = self.policies = None
        try:
            data = self._read_kb_yaml_or_raise()
        except KBFileOutsideRootError:
            logger.warning(
                "KB %s: kb.yaml may lead outside the KB's folder (a symbolic link out "
                "of it, or a file with more than one hard link); not read",
                self.name,
            )
            return False
        except KBConfigInvalidError as e:
            self.log_config_invalid(e)  # the parser's words, in this process's log
            return False
        except KBUnreadableError as e:
            logger.warning(
                "KB %s is unreadable: %s", self.name, public_text(e, already_logged=True)
            )
            return False
        if data is None or (not data and not self.kb_yaml_present):
            return False  # no folder, or no kb.yaml
        self.schema = data.get("schema")
        self.types = data.get("types")
        self.policies = data.get("policies")
        return True

    def validate(self) -> list[str]:
        """Validate KB configuration. Returns list of errors."""
        errors = []
        if not self.path.exists():
            errors.append(f"KB path does not exist: {self.path}")
        elif not self.path.is_dir():
            errors.append(f"KB path is not a directory: {self.path}")
        return errors


@dataclass
class Repository:
    """
    Configuration for a git repository that may contain one or more KBs.

    Supports both local and remote repos, with optional GitHub OAuth for private repos.
    """

    name: str  # Unique identifier for this repo
    path: Path  # Local path where repo is/will be cloned
    remote: str | None = None  # Git remote URL (https or ssh)
    branch: str = "main"
    auto_sync: bool = True
    sync_interval: int = 3600  # seconds

    # Authentication
    auth_method: Literal["none", "ssh", "github_oauth", "token"] = "none"
    github_app_id: str | None = None  # For GitHub App auth

    # KBs defined within this repo (populated after discovery)
    kb_paths: list[str] = field(default_factory=list)  # Relative paths to KBs

    def __post_init__(self):
        self.path = Path(self.path).expanduser().resolve()

    @property
    def is_github(self) -> bool:
        """Check if this is a GitHub repo."""
        if not self.remote:
            return False
        return "github.com" in self.remote

    def validate(self) -> list[str]:
        """Validate repository configuration."""
        errors = []
        if not self.path.exists() and not self.remote:
            errors.append(f"Repository path does not exist and no remote specified: {self.path}")
        if self.auth_method == "github_oauth" and not self.is_github:
            errors.append("GitHub OAuth auth method requires a GitHub remote URL")
        return errors


@dataclass
class GitHubAuth:
    """
    GitHub OAuth configuration for accessing private repositories.

    Supports both OAuth App flow and GitHub App installation tokens.
    """

    # OAuth App credentials (for user authentication)
    client_id: str | None = None
    client_secret: str | None = None
    access_token: str | None = None
    refresh_token: str | None = None
    token_expiry: str | None = None  # ISO datetime

    # GitHub App credentials (for app-based auth)
    app_id: str | None = None
    private_key_path: Path | None = None
    installation_id: str | None = None

    # Scopes requested
    scopes: list[str] = field(default_factory=lambda: ["repo", "read:user"])

    def __post_init__(self):
        if self.private_key_path:
            self.private_key_path = Path(self.private_key_path).expanduser().resolve()

    @property
    def has_oauth_credentials(self) -> bool:
        """Check if OAuth credentials are configured."""
        return bool(self.client_id and self.client_secret)

    @property
    def has_valid_token(self) -> bool:
        """Check if we have a valid access token."""
        if not self.access_token:
            return False
        if self.token_expiry:
            from datetime import datetime

            try:
                expiry = datetime.fromisoformat(self.token_expiry.replace("Z", "+00:00"))
                if datetime.now(expiry.tzinfo) >= expiry:
                    return False
            except Exception:
                logger.warning("Failed to parse token expiry: %s", self.token_expiry, exc_info=True)
        return True

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary (excluding secrets for display)."""
        return {
            "client_id": self.client_id,
            "has_access_token": bool(self.access_token),
            "token_expiry": self.token_expiry,
            "app_id": self.app_id,
            "has_private_key": bool(self.private_key_path and self.private_key_path.exists()),
            "installation_id": self.installation_id,
            "scopes": self.scopes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GitHubAuth":
        """Create from dictionary."""
        return cls(
            client_id=data.get("client_id"),
            client_secret=data.get("client_secret"),
            access_token=data.get("access_token"),
            refresh_token=data.get("refresh_token"),
            token_expiry=data.get("token_expiry"),
            app_id=data.get("app_id"),
            private_key_path=Path(data["private_key_path"])
            if data.get("private_key_path")
            else None,
            installation_id=data.get("installation_id"),
            scopes=data.get("scopes", ["repo", "read:user"]),
        )


@dataclass
class Subscription:
    """Configuration for a subscribed remote KB."""

    url: str
    local_path: Path
    auto_sync: bool = True
    sync_interval: int = 3600  # seconds
    repo: str | None = None  # Reference to parent Repository name

    def __post_init__(self):
        self.local_path = Path(self.local_path).expanduser().resolve()


@dataclass
class OAuthProviderConfig:
    """Configuration for a single OAuth provider (e.g. GitHub)."""

    client_id: str = ""
    client_secret: str = ""
    allowed_orgs: list[str] = field(default_factory=list)  # empty = allow all
    org_tier_map: dict[str, str] = field(default_factory=dict)  # org → role
    default_tier: str = "read"


@dataclass
class UsageTierConfig:
    """Resource limits for a usage tier (e.g. free, pro)."""

    max_personal_kbs: int = 1
    max_entries_per_kb: int = 500
    max_storage_mb: int = 50
    allow_private_repos: bool = False
    rate_limit_read: str = "100/minute"
    rate_limit_write: str = "30/minute"
    # llm-usage-tracking-and-quotas: per-kind daily LLM request limit.
    # None (the default) means unlimited -- self-hosted instances don't
    # get a quota unless the operator opts in by setting this.
    daily_llm_requests: int | None = None


ANONYMOUS_TIERS = ("read", "write")


def normalize_anonymous_tier(value: str | None, source: str = "auth.anonymous_tier") -> str | None:
    """The validated `anonymous_tier`: None, "read" or "write".

    "none" (any case) is accepted as None -- no anonymous access -- because
    shipped deploy configs set `PYRITE_AUTH_ANONYMOUS_TIER=none`. Anything
    else is refused: an unknown string used to be carried through as the
    visitor's role, and `admin` would have made every visitor an admin.
    """
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if normalized in ("", "none"):
        return None
    if normalized in ANONYMOUS_TIERS:
        return normalized
    raise ValueError(
        f"{source} must be one of 'read', 'write' or 'none' (no anonymous access), "
        f"got {value!r}. Anonymous visitors can never be given 'admin'."
    )


@dataclass
class AuthConfig:
    """Authentication configuration."""

    enabled: bool = False
    anonymous_tier: str | None = None
    session_ttl_hours: int = 168
    max_sessions_per_user: int = 5
    allow_registration: bool = True
    require_invite_code: bool = False
    # Rate limits on the unauthenticated auth endpoints, in the `limits`
    # syntax slowapi uses ("5/minute", several joined by ";"). Login is
    # limited per client (every attempt) and per username (failed attempts);
    # registration per client.
    login_rate_limit: str = "20/minute;200/hour"
    login_rate_limit_per_username: str = "5/minute;30/hour"
    register_rate_limit: str = "5/minute;20/hour"
    providers: dict[str, OAuthProviderConfig] = field(default_factory=dict)
    ephemeral_min_tier: str = "write"
    ephemeral_max_per_user: int = 1
    ephemeral_default_ttl: int = 86400
    ephemeral_max_ttl: int = 604800
    usage_tiers: dict[str, UsageTierConfig] = field(default_factory=dict)

    def __post_init__(self):
        self.anonymous_tier = normalize_anonymous_tier(self.anonymous_tier)


DEFAULT_MAX_REQUEST_BODY_BYTES = 32 * 1024 * 1024  # 32 MiB


def _positive_int(value: object, name: str) -> int:
    """``value`` as a positive int, or a ValueError naming the setting."""
    try:
        number: int = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        raise ValueError(f"settings.{name} must be a positive integer, got {value!r}") from None
    if isinstance(value, bool) or number <= 0 or str(number) != str(value).strip():
        raise ValueError(f"settings.{name} must be a positive integer, got {value!r}")
    return number


DEFAULT_GIT_ALLOWED_HOSTS = ("github.com",)


# A bare host name (or IPv4 address), optionally with :port. Nothing else can
# ever equal the host of an https URL, so anything else is refused at load
# rather than silently allowing nothing.
_GIT_HOST_ENTRY_RE = re.compile(
    r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*(?::(\d{1,5}))?"
)


#: The one accepted spelling of a host, said in every refusal of one: a host
#: compares in one form, so an internationalised name is accepted only as its
#: punycode A-label, never mapped from Unicode (no table that could disagree
#: with git's, curl's or ssh's own).
_ASCII_HOST_FORM = (
    "hosts are written in ASCII; an internationalised name is written in its "
    "punycode xn-- form, for example xn--bcher-kva.example"
)


def _kind_of(value: Any) -> str:
    """A YAML reader's word for a value's shape (ruamel's own type names,
    such as CommentedMap, mean nothing to the person editing the file)."""
    if value is None:
        return "an empty value"
    if isinstance(value, bool):
        return "true/false"
    if isinstance(value, (int, float)):
        return f"the number {value}"
    if isinstance(value, dict):
        return "a mapping"
    if isinstance(value, (list, tuple)):
        return "a nested list"
    return type(value).__name__


def normalize_kb_roots(value: Any, source: str = "settings.kb_roots") -> list[Path]:
    """The validated ``kb_roots``: each a folder, fully resolved (``~``
    expanded, symbolic links and ``..`` followed), so a path is compared with
    what the root really is. A list (config.yaml) or an ``os.pathsep``-separated
    string (the environment); an empty entry or a relative one raises
    ValueError naming the setting."""
    if value is None:
        return []
    if isinstance(value, str):
        items: list[Any] = [v for v in value.split(os.pathsep) if v.strip()]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ValueError(f"{source} must be a list of folders, not {_kind_of(value)}")
    roots: list[Path] = []
    for item in items:
        if not isinstance(item, (str, os.PathLike)) or not str(item).strip():
            raise ValueError(f"{source}: {item!r} is not a folder path")
        path = Path(str(item).strip()).expanduser()
        if not path.is_absolute():
            raise ValueError(f"{source}: {str(item)!r} is not an absolute path")
        roots.append(path.resolve())
    return roots


def _host_entry_fault(entry: str) -> str | None:
    """Why a stripped `git_allowed_hosts` / `host` entry is not a host name or
    host:port, or None. The ASCII form (punycode) is named only when the entry
    has no other fault, and the ASCII check runs before any lower-casing,
    which folds some non-ASCII letters into ASCII ("\u212a" to "k")."""
    not_host = "is not a host name or host:port"
    if "/" in entry or "@" in entry:
        return f"{not_host} (write the host alone, without a scheme, user or path: github.com)"
    if "*" in entry:
        return f"{not_host} (wildcards are not supported: list each host)"
    if any(c.isspace() for c in entry):
        return f"{not_host} (one host per entry; no spaces)"
    _name, colon, port = entry.rpartition(":")
    if colon and port.isascii() and port.isdigit() and not 0 < int(port) < 65536:
        return f"{not_host} (the port must be a number from 1 to 65535)"
    if not entry.isascii():
        return f"is not an ASCII host name ({_ASCII_HOST_FORM})"
    if not _GIT_HOST_ENTRY_RE.fullmatch(entry.lower()):
        return f"{not_host} ({_ASCII_HOST_FORM})"
    return None


def normalize_git_allowed_hosts(
    value: Any, source: str = "settings.git_allowed_hosts"
) -> list[str]:
    """The validated `git_allowed_hosts`: lower-case `host` / `host:port` entries.

    A list (from config.yaml) or a comma-separated string (from the
    environment). Anything else, or an entry that is not a bare host name,
    raises ValueError naming the setting and the entry, so a typo is one clear
    error at load instead of a host that can never match. `[]` is valid and
    allows no host.
    """
    if isinstance(value, str):
        items: list[Any] = value.split(",")
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ValueError(
            f"{source} must be a list of host names (for example [github.com]), "
            f"got {_kind_of(value)}"
        )
    hosts: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError(f"{source} entries must be host names, got {_kind_of(item)}")
        # ASCII whitespace only: str.strip() would also drop Unicode spaces,
        # letting a non-ASCII spelling of the entry load as the ASCII one.
        entry = item.strip(" \t\r\n\f\v")
        if not entry and isinstance(value, str):
            continue  # "a.example, b.example," from the environment
        fault = _host_entry_fault(entry)
        if fault is not None:
            raise ValueError(f"{source} entry {item!r} {fault}")
        entry = entry.lower()
        if entry not in hosts:
            hosts.append(entry)
    return hosts


@dataclass(frozen=True)
class GitCredential:
    """One credential the operator grants network git (``git_credentials``).

    It is offered to a network caller's git command only (the local CLI uses
    the operator's own git setup and never reads these), for a remote on
    `host` (``host`` or ``host:port``, as in ``git_allowed_hosts``) over the
    entry's own transport (https for a token, ssh for a key), and, when `kb`
    is set, only for that KB.

    Scope (D-U1): an entry serves remotes already configured in a registered
    KB's repository (the push of a KB, the sync of a subscribed clone). A URL
    a caller names (subscribe, fork, export to a URL) gets the entry only
    when one of `url_prefixes` covers it.

    Exactly one source: `token_env` (the name of an environment variable
    holding a token), `token_file` (a file holding one), or `ssh_key` (a
    private key file, with `known_hosts` naming the host keys to trust; the
    key must have no passphrase). A credential never allows a host: the host
    must also be in ``git_allowed_hosts``.
    """

    host: str
    kb: str | None = None
    token_env: str | None = None
    token_file: Path | None = None
    ssh_key: Path | None = None
    known_hosts: Path | None = None
    username: str = "oauth2"
    #: Repository URLs a caller may name that this entry still serves: each a
    #: URL on `host` over the entry's transport, matched by whole path
    #: segments (``https://host/team/`` covers ``https://host/team/r.git``,
    #: never ``https://host/team-x/r`` or ``https://host/team``).
    url_prefixes: tuple[str, ...] = ()

    @property
    def transport(self) -> str:
        """``ssh`` for a key, ``https`` for a token."""
        return "ssh" if self.ssh_key is not None else "https"

    def token(self) -> str | None:
        """The token, read when used (never kept), or None for an ssh key or a
        source that holds nothing."""
        if self.token_env:
            value = os.environ.get(self.token_env, "").strip()
            return value or None
        if self.token_file:
            try:
                value = Path(self.token_file).read_text(encoding="utf-8").strip()
            except OSError:
                logger.warning("git_credentials: cannot read the token_file for %s", self.host)
                return None
            return value or None
        return None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"host": self.host}
        if self.kb:
            out["kb"] = self.kb
        for name in ("token_env", "token_file", "ssh_key", "known_hosts"):
            value = getattr(self, name)
            if value:
                out[name] = str(value)
        if self.username != "oauth2":
            out["username"] = self.username
        if self.url_prefixes:
            out["url_prefixes"] = list(self.url_prefixes)
        return out


_GIT_USERNAME_RE = re.compile(r"[A-Za-z0-9._-]+")


def _credential_path(item: dict, key: str, where: str) -> Path | None:
    raw = item.get(key)
    if raw is None:
        return None
    resolved = Path(str(raw)).expanduser()
    if not resolved.is_absolute():
        raise ValueError(f"{where}.{key} must be an absolute path")
    return resolved


_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _url_authority(prefix: str) -> str:
    """The ``user@host:port`` part of a URL prefix (scp-style: before the
    first ":"), split on plain characters, never decoded or lower-cased."""
    if "://" in prefix:
        return prefix.partition("://")[2].partition("/")[0]
    return prefix.partition(":")[0]


def _url_prefix_host(prefix: str, transport: str) -> str | None:
    """The ``host``/``host:port`` a `git_credentials` URL prefix names over
    `transport`, or None when it is not a plain URL of that transport."""
    if any(c.isspace() or ord(c) < 32 or c in "\\?#" for c in prefix):
        return None
    # Any prefix with "://" is a URL and takes the URL branch, which refuses
    # a scheme other than `transport` before reading a host; only a prefix
    # without one is read scp-style. So the host is always read from the
    # text `_url_authority` returns, and the ASCII check covers exactly it.
    is_url = "://" in prefix
    if not _url_authority(prefix).isascii():
        # Before any lower-casing (urlsplit's hostname included), which folds
        # some non-ASCII letters into ASCII: a host has one spelling.
        return None
    if is_url or transport == "https":  # https has no scp-style form
        try:
            parts = urlsplit(prefix)
            port = parts.port
        except ValueError:
            return None
        if parts.scheme != transport or not parts.hostname or parts.password is not None:
            return None
        if transport == "https" and parts.username is not None:
            return None
        if port in (None, 22) and transport == "ssh":
            port = None
        host = parts.hostname.lower()
        return host if port is None else f"{host}:{port}"
    login, sep, _path = prefix.partition(":")
    if not sep or "/" in login or "[" in login:
        return None
    host = login.rpartition("@")[2].lower()
    return host or None


#: The printable ASCII characters a plain URL path may not hold: "%", a
#: backslash and ";" (`url_path_is_plain`). A plain path is compared exactly
#: as written.
_URL_PATH_REREAD = "%\\;"


def _unplain_url_path_char(path: str) -> str | None:
    """The first character of `path` that is not plain ASCII meaning itself
    (`url_path_is_plain`), or None."""
    return next((c for c in path if not " " <= c <= "~" or c in _URL_PATH_REREAD), None)


def url_path_is_plain(path: str) -> bool:
    """Whether a remote URL's path is plain: only printable ASCII, with no
    "%", backslash or ";". Only a plain path is compared against a
    credential's url_prefixes, exactly as written. Used at config load
    (`_url_prefixes`) and when a credential is matched
    (`GitService._under_prefix`)."""
    return _unplain_url_path_char(path) is None


def _url_prefixes(item: dict, host: str, transport: str, where: str) -> tuple[str, ...]:
    raw = item.get("url_prefixes")
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)) or not all(isinstance(p, str) for p in raw):
        raise ValueError(f"{where}.url_prefixes must be a list of repository URLs")
    for prefix in raw:
        try:
            path = urlsplit(prefix).path if "://" in prefix else prefix.partition(":")[2]
        except ValueError:
            path = ""  # not a URL: the host rule below names it
        if "%" in path:
            raise ValueError(
                f"{where}.url_prefixes: {prefix!r} has a percent-encoded character ('%') "
                "in its path; a prefix's path must be plain ASCII: printable, with no "
                "'%', backslash, ';' or './..' segment"
            )
        bad = _unplain_url_path_char(path)
        if bad is not None:
            raise ValueError(
                f"{where}.url_prefixes: {prefix!r} has {bad!r} in its path; a prefix's "
                "path must be plain ASCII: printable, with no '%', backslash, ';' or "
                "'./..' segment"
            )
        # After the path checks: the path is plain ASCII. Say whether a
        # non-ASCII character is in the host or the user before it; one
        # anywhere else (the scheme) gets the host rule's message below.
        user, _at, authority_host = _url_authority(prefix).rpartition("@")
        if not authority_host.isascii():
            raise ValueError(
                f"{where}.url_prefixes: {prefix!r} has a non-ASCII character in its host; "
                f"{_ASCII_HOST_FORM}"
            )
        if not user.isascii():
            raise ValueError(
                f"{where}.url_prefixes: {prefix!r} has a non-ASCII character in its user "
                "part (before the '@'); write the user name in ASCII"
            )
        # The host rule also refuses a backslash, and the operator is told
        # which character to change.
        if _url_prefix_host(prefix, transport) != host:
            raise ValueError(
                f"{where}.url_prefixes: {prefix!r} is not an {transport} URL on {host} "
                "(an entry's prefixes name its own host and transport)"
            )
        segments = [s for s in path.split("/") if s]
        if any(s in (".", "..") for s in segments):
            raise ValueError(f"{where}.url_prefixes: {prefix!r} has a '.' or '..' dot segment")
        if not segments:
            raise ValueError(
                f"{where}.url_prefixes: {prefix!r} names no repository path, so it would "
                "cover nothing. Name a path (for example https://host/team/), or omit "
                "url_prefixes so the entry serves only remotes configured in a KB's repository"
            )
    return tuple(raw)


def normalize_git_credentials(
    value: Any, source: str = "settings.git_credentials"
) -> list[GitCredential]:
    """The validated ``git_credentials``: a list of mappings (config.yaml) or
    `GitCredential` objects. A mistake is one error at load naming the entry,
    never a credential that silently matches nothing."""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{source} must be a list of entries, got {_kind_of(value)}")
    out: list[GitCredential] = []
    for i, item in enumerate(value):
        where = f"{source}[{i}]"
        if isinstance(item, GitCredential):
            item = item.to_dict()
        if not isinstance(item, dict):
            raise ValueError(f"{where} must be a mapping, got {_kind_of(item)}")
        unknown = set(item) - {
            "host",
            "kb",
            "token_env",
            "token_file",
            "ssh_key",
            "known_hosts",
            "username",
            "url_prefixes",
        }
        if unknown:
            raise ValueError(f"{where} has unknown keys: {', '.join(sorted(unknown))}")
        [host] = normalize_git_allowed_hosts([item.get("host")], f"{where}.host") or [None]
        sources = [k for k in ("token_env", "token_file", "ssh_key") if item.get(k)]
        if len(sources) != 1:
            raise ValueError(f"{where} needs exactly one of token_env, token_file, ssh_key")
        kb = item.get("kb")
        if kb is not None and (not isinstance(kb, str) or not kb.strip()):
            raise ValueError(f"{where}.kb must be a KB name")
        token_env = item.get("token_env")
        if token_env is not None and not (
            isinstance(token_env, str) and _ENV_NAME_RE.fullmatch(token_env)
        ):
            raise ValueError(f"{where}.token_env must be an environment variable name")
        username = item.get("username", "oauth2")
        if not isinstance(username, str) or not _GIT_USERNAME_RE.fullmatch(username):
            raise ValueError(f"{where}.username must be a plain user name")

        ssh_key, known_hosts = (
            _credential_path(item, "ssh_key", where),
            _credential_path(item, "known_hosts", where),
        )
        if ssh_key is not None and known_hosts is None:
            raise ValueError(
                f"{where}: an ssh_key needs known_hosts, the file of host keys to trust"
            )
        if ssh_key is None and known_hosts is not None:
            raise ValueError(f"{where}: known_hosts is only for an ssh_key")
        out.append(
            GitCredential(
                host=host,
                kb=kb.strip() if kb else None,
                token_env=token_env,
                token_file=_credential_path(item, "token_file", where),
                ssh_key=ssh_key,
                known_hosts=known_hosts,
                username=username,
                url_prefixes=_url_prefixes(
                    item, host, "ssh" if ssh_key is not None else "https", where
                ),
            )
        )
    return out


def normalize_git_proxy(value: Any, source: str = "settings.git_proxy") -> str | None:
    """``git_proxy``: an ``http://`` or ``https://`` proxy URL (a grant: it
    may carry the proxy's own credential), or None for no proxy."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise ValueError(f"{source} must be a proxy URL, got {_kind_of(value)}")
    text = value.strip()
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 (a bad port raises here)
    except ValueError:
        parts = None
    if (
        parts is None
        or parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or any(c.isspace() for c in text)
    ):
        raise ValueError(f"{source} must be an http:// or https:// proxy URL (host[:port])")
    return text


@dataclass(frozen=True)
class GitIdentity:
    """``git_identity``: the name and email Pyrite's commits for a network
    caller are made as (worktree commits, exports, merges)."""

    name: str
    email: str


def normalize_git_identity(value: Any, source: str = "settings.git_identity") -> GitIdentity | None:
    if value is None or isinstance(value, GitIdentity):
        return value
    if not isinstance(value, dict) or set(value) != {"name", "email"}:
        raise ValueError(f"{source} must be a mapping with name and email")
    name, email = value["name"], value["email"]
    for key, text in (("name", name), ("email", email)):
        if not isinstance(text, str) or not text.strip() or any(ord(c) < 32 for c in text):
            raise ValueError(f"{source}.{key} must be one line of text")
    return GitIdentity(name=name.strip(), email=email.strip())


@dataclass
class Settings:
    """Global application settings."""

    default_editor: str = field(default_factory=lambda: os.environ.get("EDITOR", "vim"))
    ai_provider: Literal[
        "anthropic", "openai", "gemini", "openrouter", "ollama", "local", "stub", "none"
    ] = "stub"
    ai_model: str = "claude-sonnet-4-20250514"
    ai_api_key: str = ""
    ai_api_base: str = ""
    summary_length: int = 280
    enable_mcp: bool = True
    # Defaults live beside the config file this process resolved (#377): under
    # PYRITE_CONFIG_DIR or a repo-local .pyrite/ they are no longer ~/.pyrite.
    index_path: Path = field(default_factory=lambda: default_data_dir() / "index.db")
    host: str = "127.0.0.1"
    port: int = 8088
    # Security
    cors_origins: list[str] = field(
        default_factory=lambda: [
            "http://localhost:3000",
            "http://localhost:5173",
            "http://localhost:8088",
        ]
    )
    # Extra hostnames a credential-free server answers (auth disabled with no
    # API keys, or anonymous_tier "write"), beyond localhost, 127.0.0.1, ::1
    # and a non-wildcard `host`. Requests addressed to any other Host get 421
    # (pyrite/server/request_guard.py).
    allowed_hosts: list[str] = field(default_factory=list)
    # Hosts a git clone or push Pyrite runs for a caller may reach: export to
    # repo, repo subscribe and fork, from the server and the CLI alike. https
    # only; an entry is a hostname, or host:port for a non-default port.
    # Env: PYRITE_GIT_ALLOWED_HOSTS (comma-separated).
    git_allowed_hosts: list[str] = field(default_factory=lambda: list(DEFAULT_GIT_ALLOWED_HOSTS))
    # Credentials the operator grants network git, by host (and optionally
    # KB): the only credential a git command run for a network caller gets
    # besides that caller's own GitHub token. Never read from the account's
    # helpers, agent, netrc or global config (ADR-0052 N2). See GitCredential.
    git_credentials: list[GitCredential] = field(default_factory=list)
    # The identity commits made for a network caller carry. Unset: the
    # account's global user.name/user.email, until 0.28.0 removes that
    # fallback.
    git_identity: GitIdentity | None = None
    # The proxy network git and the GitHub API calls made for a network caller
    # go through (an operator grant). Unset: no proxy; the account's proxy
    # variables never apply to a network caller. Env: PYRITE_GIT_PROXY.
    git_proxy: str | None = None
    api_key: str = ""  # Empty = auth disabled (backwards-compatible)
    api_keys: list[dict[str, str]] = field(default_factory=list)  # [{key_hash, role, label}]
    auth: AuthConfig = field(default_factory=AuthConfig)
    rate_limit_read: str = "100/minute"
    rate_limit_write: str = "30/minute"
    rate_limit_admin: str = "10/minute"
    # The most bytes any one request body may carry: an import upload, a JSON
    # body, an /mcp call. One byte over is answered 413 PAYLOAD_TOO_LARGE before
    # the rest is read (pyrite/server/body_limit.py). Env:
    # PYRITE_MAX_REQUEST_BODY_BYTES
    max_request_body_bytes: int = DEFAULT_MAX_REQUEST_BODY_BYTES
    mcp_rate_limit_exempt_local: bool = True
    embedding_model: str = "all-MiniLM-L6-v2"
    embedding_dimensions: int = 384
    search_mode: str = "keyword"
    search_backend: str = "sqlite"  # "sqlite" or "postgres"
    database_url: str = ""  # PostgreSQL connection string (for postgres backend)
    workspace_path: Path = field(default_factory=lambda: default_data_dir() / "repos")
    # The folders under which a network caller (REST, MCP over HTTP; admin
    # tier) may register a KB path. Empty, the default: no network caller may
    # register a path until the operator lists roots. The local operator (the
    # CLI, stdio MCP) registers any path. Env: PYRITE_KB_ROOTS (paths
    # separated by os.pathsep, as PATH is).
    kb_roots: list[Path] = field(default_factory=list)
    strict_plugins: bool = False  # Raise on plugin load failures (dev/CI mode)
    prewarm_embeddings: bool = False  # Pre-load embedding model on server startup
    # Embed entries on write. Off = keyword search only, no torch import, no
    # model download; `pyrite index embed` can backfill later. Env: PYRITE_AUTO_EMBED
    auto_embed: bool = True
    # Extra Content-Security-Policy sources for the web app's pages, in CSP
    # syntax, appended to the built-in policy (script-src 'self' ...), e.g.
    # "script-src https://plausible.io 'sha256-...'; connect-src https://plausible.io"
    # for a reverse proxy that injects an analytics script. Env: PYRITE_SITE_CSP_EXTRA
    site_csp_extra: str = ""
    # White-label branding folder. None = use built-in Pyrite defaults.
    # Env override: PYRITE_BRANDING_DIR
    branding_dir: Path | None = field(
        default_factory=lambda: (
            Path(os.environ["PYRITE_BRANDING_DIR"]).expanduser().resolve()
            if os.environ.get("PYRITE_BRANDING_DIR")
            else None
        )
    )

    def __post_init__(self):
        self.max_request_body_bytes = _positive_int(
            self.max_request_body_bytes, "max_request_body_bytes"
        )
        self.index_path = Path(self.index_path).expanduser().resolve()
        self.workspace_path = Path(self.workspace_path).expanduser().resolve()
        self.kb_roots = normalize_kb_roots(self.kb_roots)
        self.git_allowed_hosts = normalize_git_allowed_hosts(self.git_allowed_hosts)
        self.git_credentials = normalize_git_credentials(self.git_credentials)
        self.git_identity = normalize_git_identity(self.git_identity)
        self.git_proxy = normalize_git_proxy(self.git_proxy)
        self.cors_origins = cors_origin_list(self.cors_origins)
        if self.branding_dir is not None:
            self.branding_dir = Path(self.branding_dir).expanduser().resolve()
        # Load from environment if not set
        if not self.ai_api_key:
            self.ai_api_key = (
                os.environ.get("OPENAI_API_KEY", "")
                or os.environ.get("ANTHROPIC_API_KEY", "")
                or os.environ.get("GEMINI_API_KEY", "")
            )
        if not self.ai_api_base:
            self.ai_api_base = os.environ.get("OPENAI_API_BASE", "")
        # Default base URL for Gemini's OpenAI-compatible endpoint
        if self.ai_provider == "gemini" and not self.ai_api_base:
            self.ai_api_base = "https://generativelanguage.googleapis.com/v1beta/openai/"


def _refuse_unresolvable(path: Path) -> None:
    """Raise when ``path`` cannot be resolved: an unknown ``~user`` or a symlink loop.

    ``Path.resolve()`` in non-strict mode raised ``RuntimeError`` on a loop
    through Python 3.12 and silently returns the unresolved path from 3.13
    on, so the check resolves strictly. A path that does not exist yet is
    fine; any other ``OSError`` (a permission error, say) is left to the
    ordinary non-strict resolve, as before.
    """
    try:
        path.expanduser().resolve(strict=True)
    except FileNotFoundError:
        return
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise
        return


def _path_in_config(value: Any, base_dir: Path | None) -> Path:
    """A path ``config.yaml`` names, a relative one taken from ``base_dir``.

    ``base_dir`` is the directory that holds the file, so one config names the
    same folders wherever the command runs (#2495). ``~`` is expanded before
    the join, which would otherwise keep it as a folder name. Without a base
    (data that came from no file) the working directory decides.
    """
    path = Path(value).expanduser()
    return path if base_dir is None else base_dir / path


@dataclass
class PyriteConfig:
    """
    Root configuration for pyrite.

    Manages multiple knowledge bases, repositories, subscriptions, and global settings.

    Structure supports:
    - Multiple KBs, each can be standalone or part of a repository
    - Repositories that contain multiple KBs (e.g., CascadeSeries with timeline + research-kb)
    - GitHub OAuth for private repository access
    - Subscriptions to remote KBs
    """

    version: str = "1.0"
    knowledge_bases: list[KBConfig] = field(default_factory=list)
    repositories: list[Repository] = field(default_factory=list)
    subscriptions: list[Subscription] = field(default_factory=list)
    github_auth: GitHubAuth | None = None
    settings: Settings = field(default_factory=Settings)

    _kb_by_name: dict[str, KBConfig] = field(default_factory=dict, repr=False)
    _repo_by_name: dict[str, Repository] = field(default_factory=dict, repr=False)

    def __post_init__(self):
        self._rebuild_index()

    def _rebuild_index(self):
        """Rebuild the lookup indexes."""
        self._kb_by_name = {kb.name: kb for kb in self.knowledge_bases}
        self._repo_by_name = {repo.name: repo for repo in self.repositories}
        for message in self._shortname_collisions():
            logger.warning("%s; the full name wins", message)

    def _shortname_collisions(self) -> list[str]:
        """Shortnames that equal another KB's full name, or each other (#912).

        A registry KB's name counts as a full name too (#949): the registry
        cache is empty when the config is built, so `register_db_kbs` runs
        this again for the rows it adds, and `validate()` sees both.
        """
        found: list[str] = []
        seen: dict[str, str] = {}
        for kb in self.knowledge_bases:
            short = kb.shortname
            if not short:
                continue
            if (short in self._kb_by_name or short in self._db_kb_cache) and short != kb.name:
                found.append(
                    f"KB '{kb.name}' has shortname '{short}', which is KB '{short}'s full name"
                )
            if short in seen and seen[short] != kb.name:
                found.append(f"KBs '{seen[short]}' and '{kb.name}' share shortname '{short}'")
            seen.setdefault(short, kb.name)
        return found

    # Fallback lookup for DB-registered KBs not in config.yaml
    _db_kb_cache: dict[str, KBConfig] = field(default_factory=dict, repr=False)
    # Set by load_config for an untrusted repo-local config: every KB, from
    # the yaml or from the index's registry, must resolve inside this tree.
    _confine_root: Path | None = field(default=None, repr=False)
    # Set by load_config: `to_dict()` as loaded, environment overrides
    # included. `save_config` writes the file's own content plus what
    # changed in memory since, so a value the environment supplied (an API
    # key, an OAuth secret, the port, a data-dir index path) is never
    # persisted (#73).
    _as_loaded: dict[str, Any] | None = field(default=None, repr=False)

    def get_kb(self, name: str) -> KBConfig | None:
        """Get a KB by name (config.yaml first, then DB-registered KBs)."""
        kb = self._kb_by_name.get(name)
        if kb:
            return kb
        return self._db_kb_cache.get(name)

    def require_kb(self, name: str, *, db: Any = None, require_folder: bool = True) -> KBConfig:
        """The KB a request names, or ``KBNotFoundError`` (``KB_NOT_FOUND``).

        For a service read that would otherwise answer an empty result for a
        name that matches no KB, so the caller is told the KB does not exist
        instead of that it holds nothing (#846). The one resolver,
        ``services/kb_resolver.resolve_kb`` (#952), for a caller with no
        scope to apply: a shortname is refused with the full name suggested,
        and with ``db`` a KB registered after this config was loaded is
        found. A blank name names no KB (never "unknown", #846/#528); a
        service that calls this acts on one KB, so a blank is refused as
        ``ValidationError`` (``VALIDATION_FAILED``): the caller named none.
        A KB whose folder is gone is ``KB_UNREADABLE`` unless
        ``require_folder=False`` (``resolve_kb``, #2403).
        """
        from .services.kb_resolver import resolve_kb

        kb = resolve_kb(self, name, readable_kbs=None, db=db, require_folder=require_folder)
        if kb is None:
            raise ValidationError("A knowledge base must be named")
        return kb

    def confined_default_role(self, value: str | None) -> str | None:
        """A default_role as this config may honour it. Under an untrusted
        repo-local config only "none" is kept: anything that opens a KB would
        come from the tree (its yaml or its own index), not from an operator
        of this server. Publishing a KB needs a trusted config."""
        if self._confine_root is not None and value != "none":
            return None
        return value

    def refuse_outside_tree(self, path: Path | str, what: str) -> None:
        """Raise ConfigError when an untrusted config would reach outside its tree."""
        if self._confine_root is None:
            return
        if not Path(path).expanduser().resolve().is_relative_to(self._confine_root):
            raise ConfigError(
                f"Refusing {what}: {path} is outside {self._confine_root}, the tree of the "
                "untrusted repo-local config in use. Point PYRITE_CONFIG_DIR at your own "
                "config to work outside it."
            )

    def kb_config_from_registry_row(self, kb_data: dict) -> KBConfig | None:
        """The one way an index registry row becomes a KBConfig.

        Returns None -- with a warning -- for a row that must not be used: no
        name or path, a path that cannot be resolved, or, under an untrusted
        repo-local config, a path outside that config's tree. Under such a
        config the row's default_role goes through confined_default_role.
        Every caller that turns a registry row into a KBConfig uses this, so a
        row refused at load is not found anywhere else either.
        """
        name = kb_data.get("name", "")
        path = kb_data.get("path", "")
        if not name or not path:
            return None
        default_role = kb_data.get("default_role")
        try:
            _refuse_unresolvable(Path(path))
            if self._confine_root is not None:
                if not Path(path).expanduser().resolve().is_relative_to(self._confine_root):
                    logger.warning(
                        "Not loading registry KB %r: its path is outside the tree of "
                        "the untrusted repo-local config (%s)",
                        name,
                        self._confine_root,
                    )
                    return None
                default_role = self.confined_default_role(default_role)
            return KBConfig(
                name=name,
                path=Path(path),
                kb_type=kb_data.get("kb_type") or "generic",
                description=kb_data.get("description") or "",
                default_role=default_role,
            )
        except ConfigError:
            # A row holding a value the validator refuses (an older version,
            # another tool) is never a role: the KB is left out, and the
            # access policy answers "none" for a KB the load left out.
            logger.warning("Registry KB %r has an invalid default_role; not loading it", name)
            return None
        except (OSError, RuntimeError, ValueError):
            # A registry path that cannot be resolved (an unknown ~user, a
            # symlink loop) must not stop the load -- this runs while every
            # entry point is constructed. The KB is left out: unreachable,
            # never open.
            logger.warning(
                "Registry KB %r has a path that cannot be resolved (%s); not loading it",
                name,
                path,
                exc_info=True,
            )
            return None

    def register_db_kbs(self, db_kbs: list[dict]) -> int:
        """Register DB-added KBs as a fallback lookup (not added to knowledge_bases).

        Config.yaml KBs always take precedence. DB KBs are available via get_kb()
        but don't appear in knowledge_bases (so seed_from_config won't re-register them).

        A row the loader now refuses leaves the lookup. The new lookup is
        built aside and swapped in with one assignment, so a reader on
        another thread sees the old one or the new one -- never a KB missing
        mid-update, never a dict changing size under ``all_kbs()``.

        Args:
            db_kbs: List of dicts with keys: name, path, kb_type, description
        """
        new = dict(self._db_kb_cache)
        added = 0
        for kb_data in db_kbs:
            name = kb_data.get("name", "")
            if not name or name in self._kb_by_name:
                continue
            kb = self.kb_config_from_registry_row(kb_data)
            if kb is None:
                new.pop(name, None)
                continue
            new[name] = kb
            added += 1
        self._db_kb_cache = new
        if added:
            for message in self._shortname_collisions():
                if any(f"KB '{name}'s full name" in message for name in new):
                    logger.warning("%s; the full name wins", message)
        return added

    def forget_db_kb(self, name: str) -> None:
        """Drop a registry KB from the fallback lookup (a removed KB).

        Copy, then swap: see `register_db_kbs`.
        """
        if name in self._db_kb_cache:
            new = dict(self._db_kb_cache)
            del new[name]
            self._db_kb_cache = new

    def yaml_kb(self, name: str) -> KBConfig | None:
        """The config.yaml entry of KB `name` (not a registry KB), or None."""
        return self._kb_by_name.get(name)

    def readable_kb_with_shortname(
        self, name: str, *, readable_kbs: set[str] | None
    ) -> KBConfig | None:
        """The KB among the caller's readable ones whose shortname is `name`.

        Looked up in the readable set only (None: every KB), never in every
        KB and then checked: a private KB sharing the shortname would
        otherwise be the one found, and the caller's answer would change
        with a KB it cannot see (#952, #965). `readable_kbs` is a required
        keyword so that forgetting it is a TypeError, never "see everything".
        The services' spelling is `services/kb_resolver.readable_kb_with_shortname`;
        it lives here so that the index, which may not import services, can
        store the KB a link prefix names (ADR-0049 Q3).
        """
        for kb in self.all_kbs():
            if kb.shortname == name and (readable_kbs is None or kb.name in readable_kbs):
                return kb
        return None

    def readable_kb_named(self, name: str, *, readable_kbs: set[str] | None) -> KBConfig | None:
        """The KB a link prefix (`[[name:id]]`) means for a caller who may read
        `readable_kbs`: the readable KB with that full name, else the readable
        KB with that shortname, else None.

        Both steps consult the readable set only. Existence is never checked
        first: a private KB whose full name is a readable KB's shortname would
        otherwise turn the link into a miss, and the miss would say the
        private name exists (#965 round 3). For the unscoped caller a full
        name wins over another KB's shortname, as `validate` warns it will.
        """
        for kb in self.all_kbs():
            if kb.name == name and (readable_kbs is None or kb.name in readable_kbs):
                return kb
        return self.readable_kb_with_shortname(name, readable_kbs=readable_kbs)

    def link_kb(self, prefix: Any, kb_name: str) -> Any:
        """The KB a link's prefix (``[[prefix:id]]``, a ``links:`` item's
        ``kb:``) resolves to, as the index stores it: the full name of the KB
        the prefix names (by full name, then shortname; unscoped), the owning
        ``kb_name`` when there is no prefix, or the prefix as written when it
        names no KB, so the link counts as broken, which it is (#979). The
        index's row and the write path's duplicate check both ask here, so a
        file's ``kb: ops`` and a request for ``ops-kb`` are one link (#1053
        review)."""
        if not prefix:
            return kb_name
        kb = self.readable_kb_named(prefix, readable_kbs=None)
        return kb.name if kb is not None else prefix

    def list_kbs(self, kb_type: str | None = None) -> list[KBConfig]:
        """List all KBs, optionally filtered by type."""
        if kb_type is None:
            return self.knowledge_bases
        # Accept enum or string
        type_str = kb_type.value if hasattr(kb_type, "value") else kb_type
        return [kb for kb in self.knowledge_bases if kb.kb_type == type_str]

    def all_kbs(self) -> list[KBConfig]:
        """All KBs including DB-registered (``pyrite kb add``) ones.

        ``knowledge_bases`` holds only config.yaml KBs; DB-registered KBs live
        in the fallback cache (resolvable via :meth:`get_kb` but deliberately
        absent from ``knowledge_bases`` so seeding doesn't re-register them).
        Operations that must act on *every* KB — notably indexing — should
        enumerate via this method, not ``knowledge_bases`` directly, or they
        silently skip ``kb add`` KBs. config.yaml KBs take precedence on name.
        """
        seen = {kb.name for kb in self.knowledge_bases}
        extra = [kb for name, kb in self._db_kb_cache.items() if name not in seen]
        return [*self.knowledge_bases, *extra]

    def add_kb(self, kb: KBConfig) -> None:
        """Add a KB to the registry."""
        if kb.name in self._kb_by_name:
            raise ConfigError(f"KB with name '{kb.name}' already exists")
        self.knowledge_bases.append(kb)
        self._kb_by_name[kb.name] = kb

    def remove_kb(self, name: str) -> bool:
        """Remove a KB from the registry. Returns True if removed."""
        if name not in self._kb_by_name:
            return False
        kb = self._kb_by_name.pop(name)
        self.knowledge_bases.remove(kb)
        return True

    # Repository management
    def get_repo(self, name: str) -> Repository | None:
        """Get a repository by name."""
        return self._repo_by_name.get(name)

    def add_repo(self, repo: Repository) -> None:
        """Add a repository to the registry."""
        if repo.name in self._repo_by_name:
            raise ConfigError(f"Repository with name '{repo.name}' already exists")
        self.repositories.append(repo)
        self._repo_by_name[repo.name] = repo

    def remove_repo(self, name: str) -> bool:
        """Remove a repository from the registry. Returns True if removed."""
        if name not in self._repo_by_name:
            return False
        repo = self._repo_by_name.pop(name)
        self.repositories.remove(repo)
        return True

    def get_kbs_in_repo(self, repo_name: str) -> list[KBConfig]:
        """Get all KBs that belong to a repository."""
        return [kb for kb in self.knowledge_bases if kb.repo == repo_name]

    def validate(self) -> dict[str, list[str]]:
        """Validate all KBs and repos. Returns dict of name -> errors."""
        results = {}
        collisions = self._shortname_collisions()
        if collisions:
            results["shortnames"] = collisions
        for kb in self.knowledge_bases:
            errors = kb.validate()
            if errors:
                results[f"kb:{kb.name}"] = errors
        for repo in self.repositories:
            errors = repo.validate()
            if errors:
                results[f"repo:{repo.name}"] = errors
        return results

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for YAML serialization."""
        result: dict[str, Any] = {
            "version": self.version,
            "knowledge_bases": [
                {
                    "name": kb.name,
                    "path": str(kb.path),
                    "kb_type": kb.kb_type,
                    "description": kb.description,
                    "read_only": kb.read_only,
                    **({"remote": kb.remote} if kb.remote else {}),
                    **({"repo": kb.repo} if kb.repo else {}),
                    **({"repo_subpath": kb.repo_subpath} if kb.repo_subpath else {}),
                    **({"shortname": kb.shortname} if kb.shortname else {}),
                    **({"ephemeral": kb.ephemeral} if kb.ephemeral else {}),
                    **({"ttl": kb.ttl} if kb.ttl else {}),
                    **({"created_at_ts": kb.created_at_ts} if kb.created_at_ts else {}),
                    **({"default_role": kb.default_role} if kb.default_role is not None else {}),
                    **({"landing": kb.landing} if kb.landing != "canonical" else {}),
                }
                for kb in self.knowledge_bases
            ],
        }

        if self.repositories:
            result["repositories"] = [
                {
                    "name": repo.name,
                    "path": str(repo.path),
                    "remote": repo.remote,
                    "branch": repo.branch,
                    "auto_sync": repo.auto_sync,
                    "sync_interval": repo.sync_interval,
                    "auth_method": repo.auth_method,
                    **({"github_app_id": repo.github_app_id} if repo.github_app_id else {}),
                    **({"kb_paths": repo.kb_paths} if repo.kb_paths else {}),
                }
                for repo in self.repositories
            ]

        result["subscriptions"] = [
            {
                "url": sub.url,
                "local_path": str(sub.local_path),
                "auto_sync": sub.auto_sync,
                "sync_interval": sub.sync_interval,
                **({"repo": sub.repo} if sub.repo else {}),
            }
            for sub in self.subscriptions
        ]

        # GitHub auth - store in separate secure file, just reference here
        if self.github_auth and self.github_auth.has_oauth_credentials:
            result["github_auth"] = {
                "configured": True,
                "has_valid_token": self.github_auth.has_valid_token,
            }

        result["settings"] = {
            "default_editor": self.settings.default_editor,
            "ai_provider": self.settings.ai_provider,
            "ai_model": self.settings.ai_model,
            "summary_length": self.settings.summary_length,
            "enable_mcp": self.settings.enable_mcp,
            "index_path": str(self.settings.index_path),
            "host": self.settings.host,
            "port": self.settings.port,
            "cors_origins": self.settings.cors_origins,
            **(
                {"allowed_hosts": self.settings.allowed_hosts}
                if self.settings.allowed_hosts
                else {}
            ),
            **(
                {"git_allowed_hosts": self.settings.git_allowed_hosts}
                if self.settings.git_allowed_hosts != list(DEFAULT_GIT_ALLOWED_HOSTS)
                else {}
            ),
            **(
                {"git_credentials": [c.to_dict() for c in self.settings.git_credentials]}
                if self.settings.git_credentials
                else {}
            ),
            **(
                {
                    "git_identity": {
                        "name": self.settings.git_identity.name,
                        "email": self.settings.git_identity.email,
                    }
                }
                if self.settings.git_identity
                else {}
            ),
            **({"git_proxy": self.settings.git_proxy} if self.settings.git_proxy else {}),
            **(
                {"kb_roots": [str(p) for p in self.settings.kb_roots]}
                if self.settings.kb_roots
                else {}
            ),
            **(
                {"site_csp_extra": self.settings.site_csp_extra}
                if self.settings.site_csp_extra
                else {}
            ),
            "api_key": self.settings.api_key,
            **({"api_keys": self.settings.api_keys} if self.settings.api_keys else {}),
            "auth": {
                "enabled": self.settings.auth.enabled,
                "anonymous_tier": self.settings.auth.anonymous_tier,
                "session_ttl_hours": self.settings.auth.session_ttl_hours,
                "max_sessions_per_user": self.settings.auth.max_sessions_per_user,
                "allow_registration": self.settings.auth.allow_registration,
                "require_invite_code": self.settings.auth.require_invite_code,
                "login_rate_limit": self.settings.auth.login_rate_limit,
                "login_rate_limit_per_username": self.settings.auth.login_rate_limit_per_username,
                "register_rate_limit": self.settings.auth.register_rate_limit,
                "ephemeral_min_tier": self.settings.auth.ephemeral_min_tier,
                "ephemeral_max_per_user": self.settings.auth.ephemeral_max_per_user,
                "ephemeral_default_ttl": self.settings.auth.ephemeral_default_ttl,
                "ephemeral_max_ttl": self.settings.auth.ephemeral_max_ttl,
                **(
                    {
                        "providers": {
                            name: {
                                "client_id": p.client_id,
                                "client_secret": p.client_secret,
                                "allowed_orgs": p.allowed_orgs,
                                "org_tier_map": p.org_tier_map,
                                "default_tier": p.default_tier,
                            }
                            for name, p in self.settings.auth.providers.items()
                        }
                    }
                    if self.settings.auth.providers
                    else {}
                ),
            },
            "rate_limit_read": self.settings.rate_limit_read,
            "rate_limit_write": self.settings.rate_limit_write,
            "rate_limit_admin": self.settings.rate_limit_admin,
            **(
                {"max_request_body_bytes": self.settings.max_request_body_bytes}
                if self.settings.max_request_body_bytes != DEFAULT_MAX_REQUEST_BODY_BYTES
                else {}
            ),
            "mcp_rate_limit_exempt_local": self.settings.mcp_rate_limit_exempt_local,
            "embedding_model": self.settings.embedding_model,
            "embedding_dimensions": self.settings.embedding_dimensions,
            "search_mode": self.settings.search_mode,
        }

        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any], base_dir: Path | None = None) -> "PyriteConfig":
        """Create from dictionary (YAML loaded). ``base_dir`` is the directory
        of the file it came from: see :func:`_path_in_config`."""
        knowledge_bases = []
        for kb_data in data.get("knowledge_bases", []):
            knowledge_bases.append(
                KBConfig(
                    name=kb_data["name"],
                    path=_path_in_config(kb_data["path"], base_dir),
                    kb_type=kb_data.get("kb_type", "generic"),
                    description=kb_data.get("description", ""),
                    read_only=kb_data.get("read_only", False),
                    remote=kb_data.get("remote"),
                    repo=kb_data.get("repo"),
                    repo_subpath=kb_data.get("repo_subpath", ""),
                    shortname=kb_data.get("shortname"),
                    ephemeral=kb_data.get("ephemeral", False),
                    ttl=kb_data.get("ttl"),
                    created_at_ts=kb_data.get("created_at_ts"),
                    default_role=kb_data.get("default_role"),
                    # Present but empty or null fails at load, like a typo:
                    # only an absent key means the default.
                    landing=kb_data["landing"] if "landing" in kb_data else "canonical",
                )
            )
            _repair_ephemeral_default_role(knowledge_bases[-1])

        repositories = []
        for repo_data in data.get("repositories", []):
            repositories.append(
                Repository(
                    name=repo_data["name"],
                    path=_path_in_config(repo_data["path"], base_dir),
                    remote=repo_data.get("remote"),
                    branch=repo_data.get("branch", "main"),
                    auto_sync=repo_data.get("auto_sync", True),
                    sync_interval=repo_data.get("sync_interval", 3600),
                    auth_method=repo_data.get("auth_method", "none"),
                    github_app_id=repo_data.get("github_app_id"),
                    kb_paths=repo_data.get("kb_paths", []),
                )
            )

        subscriptions = []
        for sub_data in data.get("subscriptions", []):
            subscriptions.append(
                Subscription(
                    url=sub_data["url"],
                    local_path=_path_in_config(sub_data["local_path"], base_dir),
                    auto_sync=sub_data.get("auto_sync", True),
                    sync_interval=sub_data.get("sync_interval", 3600),
                    repo=sub_data.get("repo"),
                )
            )

        # Load GitHub auth from secure file if referenced
        github_auth = None
        github_auth_file = trusted_config_dir() / "github_auth.yaml"
        if github_auth_file.exists():
            try:
                auth_data = load_yaml_file(github_auth_file)
                github_auth = GitHubAuth.from_dict(auth_data)
            except Exception:
                logger.warning(
                    "Failed to load GitHub auth from %s", github_auth_file, exc_info=True
                )

        settings_data = data.get("settings", {})
        auth_data = settings_data.get("auth", {})

        # Parse OAuth providers
        providers: dict[str, OAuthProviderConfig] = {}
        for pname, pdata in auth_data.get("providers", {}).items():
            providers[pname] = OAuthProviderConfig(
                client_id=pdata.get("client_id", ""),
                client_secret=pdata.get("client_secret", ""),
                allowed_orgs=pdata.get("allowed_orgs", []),
                org_tier_map=pdata.get("org_tier_map", {}),
                default_tier=pdata.get("default_tier", "read"),
            )
        # Env var fallback for GitHub provider
        if "github" not in providers:
            gh_id = os.environ.get("PYRITE_GITHUB_CLIENT_ID", "")
            gh_secret = os.environ.get("PYRITE_GITHUB_CLIENT_SECRET", "")
            if gh_id and gh_secret:
                providers["github"] = OAuthProviderConfig(client_id=gh_id, client_secret=gh_secret)
        else:
            gh = providers["github"]
            if not gh.client_id:
                gh.client_id = os.environ.get("PYRITE_GITHUB_CLIENT_ID", "")
            if not gh.client_secret:
                gh.client_secret = os.environ.get("PYRITE_GITHUB_CLIENT_SECRET", "")

        settings_kwargs: dict[str, Any] = {}
        if settings_data.get("index_path"):
            settings_kwargs["index_path"] = _path_in_config(settings_data["index_path"], base_dir)
        settings = Settings(
            **settings_kwargs,
            default_editor=settings_data.get("default_editor", os.environ.get("EDITOR", "vim")),
            ai_provider=settings_data.get("ai_provider", "stub"),
            ai_model=settings_data.get("ai_model", "claude-sonnet-4-20250514"),
            summary_length=settings_data.get("summary_length", 280),
            enable_mcp=settings_data.get("enable_mcp", True),
            host=settings_data.get("host", "127.0.0.1"),
            port=settings_data.get("port", 8088),
            cors_origins=cors_origin_list(
                settings_data.get(
                    "cors_origins",
                    ["http://localhost:3000", "http://localhost:5173", "http://localhost:8088"],
                )
            ),
            allowed_hosts=list(settings_data.get("allowed_hosts") or []),
            git_allowed_hosts=settings_data.get(
                "git_allowed_hosts", list(DEFAULT_GIT_ALLOWED_HOSTS)
            ),
            git_credentials=settings_data.get("git_credentials") or [],
            git_identity=settings_data.get("git_identity"),
            git_proxy=settings_data.get("git_proxy"),
            kb_roots=settings_data.get("kb_roots") or [],
            api_key=settings_data.get("api_key", ""),
            api_keys=settings_data.get("api_keys", []),
            auth=AuthConfig(
                enabled=auth_data.get("enabled", False),
                anonymous_tier=auth_data.get("anonymous_tier"),
                session_ttl_hours=auth_data.get("session_ttl_hours", 168),
                max_sessions_per_user=auth_data.get("max_sessions_per_user", 5),
                allow_registration=auth_data.get("allow_registration", True),
                require_invite_code=auth_data.get("require_invite_code", False),
                login_rate_limit=auth_data.get("login_rate_limit", AuthConfig.login_rate_limit),
                login_rate_limit_per_username=auth_data.get(
                    "login_rate_limit_per_username", AuthConfig.login_rate_limit_per_username
                ),
                register_rate_limit=auth_data.get(
                    "register_rate_limit", AuthConfig.register_rate_limit
                ),
                providers=providers,
                ephemeral_min_tier=auth_data.get("ephemeral_min_tier", "write"),
                ephemeral_max_per_user=auth_data.get("ephemeral_max_per_user", 1),
                ephemeral_default_ttl=auth_data.get("ephemeral_default_ttl", 86400),
                ephemeral_max_ttl=auth_data.get("ephemeral_max_ttl", 604800),
                usage_tiers={
                    tname: UsageTierConfig(**tdata)
                    for tname, tdata in auth_data.get("usage_tiers", {}).items()
                },
            ),
            rate_limit_read=settings_data.get("rate_limit_read", "100/minute"),
            rate_limit_write=settings_data.get("rate_limit_write", "30/minute"),
            rate_limit_admin=settings_data.get("rate_limit_admin", "10/minute"),
            max_request_body_bytes=settings_data.get(
                "max_request_body_bytes", DEFAULT_MAX_REQUEST_BODY_BYTES
            ),
            mcp_rate_limit_exempt_local=settings_data.get("mcp_rate_limit_exempt_local", True),
            embedding_model=settings_data.get("embedding_model", "all-MiniLM-L6-v2"),
            embedding_dimensions=settings_data.get("embedding_dimensions", 384),
            search_mode=settings_data.get("search_mode", "keyword"),
            auto_embed=settings_data.get("auto_embed", True),
            site_csp_extra=settings_data.get("site_csp_extra", "") or "",
        )

        return cls(
            version=data.get("version", "1.0"),
            knowledge_bases=knowledge_bases,
            repositories=repositories,
            subscriptions=subscriptions,
            github_auth=github_auth,
            settings=settings,
        )


# Global configuration paths
DEFAULT_CONFIG_DIR = Path("~/.pyrite").expanduser().resolve()
LOCAL_CONFIG_DIRNAME = ".pyrite"


def _home_config_dir() -> Path:
    return Path("~/.pyrite").expanduser().resolve()


_warned_config_dir_ignored: bool = False
_CONFIG_DIR_WARN_LOCK = threading.Lock()


def _warn_config_dir_ignored(data_path: Path) -> None:
    """Warn once per process when PYRITE_DATA_DIR overrides PYRITE_CONFIG_DIR (#602)."""
    global _warned_config_dir_ignored
    with _CONFIG_DIR_WARN_LOCK:
        if _warned_config_dir_ignored:
            return
        _warned_config_dir_ignored = True
    err = sys.stderr
    if err is None:
        return  # print(file=None) would send the warning to stdout.
    message = inert(
        f"pyrite: warning: reading config.yaml from {data_path} (PYRITE_DATA_DIR); "
        "PYRITE_CONFIG_DIR was ignored."
    ).replace("\n", "\\n")
    try:
        encoding = getattr(err, "encoding", None)
        if encoding:
            message = message.encode(encoding, "backslashreplace").decode(encoding)
        err.write(message + "\n")
        err.flush()
    except (AttributeError, LookupError, OSError, RuntimeError, TypeError, ValueError):
        # A closed or incompatible stderr must not break config resolution at import.
        return


def resolve_config_source(start: Path | None = None) -> tuple[Path, bool]:
    """Where this process reads its config from, and whether it is trusted.

    1. ``PYRITE_DATA_DIR`` or ``PYRITE_CONFIG_DIR`` when set -- explicit wins,
       and is trusted: the user named it. When both are set and resolve to
       different directories, ``PYRITE_DATA_DIR`` wins and a one-line warning
       is printed to stderr once per process (#602).
    2. A repo-local ``.pyrite/config.yaml``, searched upward from ``start``
       (the cwd). A worktree per session (ADR-0032) needs a KB registry that
       points at *that* checkout's ``kb/``; through ``~/.pyrite`` every
       worker's ``pyrite update`` landed in the main checkout instead.
       **Untrusted**: it may belong to a cloned or downloaded tree, so only
       the keys :func:`_restrict_untrusted` lets through are used.
    3. ``~/.pyrite``, trusted.
    """
    data_dir = os.environ.get("PYRITE_DATA_DIR")
    config_dir = os.environ.get("PYRITE_CONFIG_DIR")
    if data_dir:
        data_path = Path(data_dir).expanduser().resolve()
        if config_dir:
            try:
                config_path = Path(config_dir).expanduser().resolve()
            except (OSError, RuntimeError):
                # The ignored path is only for comparison. It cannot veto the data dir.
                config_path = None
            if config_path != data_path:
                _warn_config_dir_ignored(data_path)
        return data_path, True
    if config_dir:
        return Path(config_dir).expanduser().resolve(), True
    home = _home_config_dir()
    here = (start or Path.cwd()).resolve()
    for candidate in (here, *here.parents):
        local = candidate / LOCAL_CONFIG_DIRNAME
        try:
            if (local / "config.yaml").is_file():
                local = local.resolve()
                return local, local == home
        except OSError:
            continue
    return home, True


def resolve_config_dir(start: Path | None = None) -> Path:
    """The config directory :func:`resolve_config_source` picks."""
    return resolve_config_source(start)[0]


CONFIG_DIR, _import_trusted = resolve_config_source()
CONFIG_FILE = CONFIG_DIR / "config.yaml"
# The repo-local directory CONFIG_DIR was resolved to at import, when it was
# one: a process started inside a tree must not trust that tree's config just
# because the lookup happened early.
_UNTRUSTED_IMPORT_DIR: Path | None = None if _import_trusted else CONFIG_DIR
del _import_trusted


def current_config_source() -> tuple[Path, bool]:
    """The config file for *this call*, and whether it is trusted.

    The module-level CONFIG_DIR is fixed at import. If something pinned it --
    an env var, a repo-local directory found at import, or a test
    monkeypatching it away from ~/.pyrite -- honour that. Otherwise resolve
    again from the cwd, so a process that started elsewhere and `cd`ed into
    a worktree still finds that worktree's `.pyrite/config.yaml`.
    """
    if CONFIG_DIR != _home_config_dir():
        return CONFIG_FILE, CONFIG_DIR != _UNTRUSTED_IMPORT_DIR
    config_dir, trusted = resolve_config_source()
    return config_dir / "config.yaml", trusted


def current_config_file() -> Path:
    """The config file for *this call* (see :func:`current_config_source`)."""
    return current_config_source()[0]


def trusted_config_dir() -> Path:
    """Where credentials live: CONFIG_DIR, unless that is an untrusted
    repo-local directory, in which case ``~/.pyrite``. A tree's
    ``.pyrite/`` neither supplies the user's GitHub credentials nor receives
    them."""
    if CONFIG_DIR == _UNTRUSTED_IMPORT_DIR:
        return _home_config_dir()
    return CONFIG_DIR


def default_data_dir() -> Path:
    """Where the index and workspace live when nothing names them.

    The directory of the config file this call resolves: ``~/.pyrite`` for a
    default install (unchanged), but the ``PYRITE_CONFIG_DIR`` or repo-local
    ``.pyrite/`` directory when one is in effect. Before #377 the index stayed
    at ``~/.pyrite/index.db`` whatever the config dir, so a sandboxed
    ``pyrite kb add`` registered into the user's real index.

    Precedence for ``index_path``: ``PYRITE_DATA_DIR`` > ``settings.index_path``
    in config.yaml > this default.
    """
    return current_config_file().parent


def ensure_config_dir() -> Path:
    """Ensure the config directory exists."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    return CONFIG_DIR


def cors_origin_list(values) -> list[str]:
    """The origins a ``cors_origins`` setting names: each item stripped, and an
    empty one dropped -- it is no origin, and would match an empty ``Origin``.
    Read the same from ``PYRITE_CORS_ORIGINS`` and the config file."""
    return [v.strip() for v in values or [] if isinstance(v, str) and v.strip()]


def _apply_env_overrides(config: PyriteConfig) -> None:
    """Apply PYRITE_* environment variable overrides to config.

    Only overrides values when the env var is set. Does not clobber
    values that were explicitly set in config.yaml (except for env vars
    that are explicitly provided — env vars always win when present).
    """
    env = os.environ.get

    if val := env("PYRITE_HOST"):
        config.settings.host = val
    # Port precedence: PYRITE_PORT > PORT > config/default.
    # PORT is what Railway/Heroku inject; PYRITE_PORT stays the
    # explicit override so a compose file can pin a port even when
    # the platform also sets PORT.
    raw_port = env("PYRITE_PORT") or env("PORT")
    if raw_port:
        try:
            config.settings.port = int(raw_port)
        except ValueError as exc:
            source = "PYRITE_PORT" if env("PYRITE_PORT") else "PORT"
            raise ValueError(f"{source} must be an integer port, got {raw_port!r}") from exc
    if val := env("PYRITE_AUTH_ENABLED"):
        config.settings.auth.enabled = val.lower() in ("true", "1", "yes")
    if val := env("PYRITE_AUTH_ANONYMOUS_TIER"):
        config.settings.auth.anonymous_tier = normalize_anonymous_tier(
            val, "PYRITE_AUTH_ANONYMOUS_TIER"
        )
    if val := env("PYRITE_AUTH_ALLOW_REGISTRATION"):
        config.settings.auth.allow_registration = val.lower() in ("true", "1", "yes")
    if val := env("PYRITE_AUTH_LOGIN_RATE_LIMIT"):
        config.settings.auth.login_rate_limit = val
    if val := env("PYRITE_AUTH_LOGIN_RATE_LIMIT_PER_USERNAME"):
        config.settings.auth.login_rate_limit_per_username = val
    if val := env("PYRITE_AUTH_REGISTER_RATE_LIMIT"):
        config.settings.auth.register_rate_limit = val
    if val := env("PYRITE_CORS_ORIGINS"):
        config.settings.cors_origins = cors_origin_list(val.split(","))
    if val := env("PYRITE_ALLOWED_HOSTS"):
        config.settings.allowed_hosts = [s.strip() for s in val.split(",") if s.strip()]
    if val := env("PYRITE_KB_ROOTS"):
        config.settings.kb_roots = normalize_kb_roots(val, source="PYRITE_KB_ROOTS")
    if val := env("PYRITE_GIT_ALLOWED_HOSTS"):
        config.settings.git_allowed_hosts = normalize_git_allowed_hosts(
            val, source="PYRITE_GIT_ALLOWED_HOSTS"
        )
    if val := env("PYRITE_GIT_PROXY"):
        config.settings.git_proxy = normalize_git_proxy(val, source="PYRITE_GIT_PROXY")
    if val := env("PYRITE_API_KEY"):
        config.settings.api_key = val
    if val := env("PYRITE_AI_PROVIDER"):
        config.settings.ai_provider = val
    if val := env("PYRITE_AI_MODEL"):
        config.settings.ai_model = val
    if val := env("PYRITE_SEARCH_MODE"):
        config.settings.search_mode = val
    if val := env("PYRITE_STRICT_PLUGINS"):
        config.settings.strict_plugins = val.lower() in ("true", "1", "yes")
    if val := env("PYRITE_PREWARM_EMBEDDINGS"):
        config.settings.prewarm_embeddings = val.lower() in ("true", "1", "yes")
    if val := env("PYRITE_AUTO_EMBED"):
        config.settings.auto_embed = val.lower() in ("true", "1", "yes")
    if val := env("PYRITE_SITE_CSP_EXTRA"):
        config.settings.site_csp_extra = val
    if val := env("PYRITE_MAX_REQUEST_BODY_BYTES"):
        config.settings.max_request_body_bytes = _positive_int(val, "max_request_body_bytes")

    # When PYRITE_DATA_DIR is set, derive index_path and workspace_path from it
    data_dir = env("PYRITE_DATA_DIR")
    if data_dir:
        data_path = Path(data_dir).expanduser().resolve()
        config.settings.index_path = data_path / "index.db"
        config.settings.workspace_path = data_path / "repos"


# What a repo-local (untrusted) config may set. Everything
# here stays inside the tree the config came from, or is a harmless switch;
# anything that changes what code runs (the embedding model, the editor, AI
# providers), where Pyrite reads or writes outside the tree, or how a server
# is exposed (host, auth, API keys, CORS) is ignored. Widening this list is a
# security decision.
_UNTRUSTED_TOP_KEYS = frozenset({"version", "knowledge_bases", "settings"})
_UNTRUSTED_KB_KEYS = frozenset({"name", "path", "kb_type", "description", "read_only", "shortname"})
# Every key a `knowledge_bases` row takes: what `PyriteConfig.from_dict` reads.
# A key outside this set is a typo the user cannot see the effect of, so it is
# named in a warning in any config, trusted or not (#2497).
_KB_ROW_KEYS = frozenset(
    {
        "name",
        "path",
        "kb_type",
        "description",
        "read_only",
        "remote",
        "repo",
        "repo_subpath",
        "shortname",
        "ephemeral",
        "ttl",
        "created_at_ts",
        "default_role",
        "landing",
    }
)

# default_role is an exposure setting: from an untrusted source only "none"
# (which can only close a KB) is kept.
_UNTRUSTED_SETTINGS_KEYS = frozenset({"index_path", "auto_embed", "search_mode", "summary_length"})


def _untrusted_settings_defaults() -> dict[str, Any]:
    """Settings as ``to_dict`` writes them for a fresh config: a file Pyrite
    saved back holds these, and holding them changes nothing."""
    return PyriteConfig().to_dict()["settings"]


def _warn_unknown_kb_row_keys(data: Any, config_file: Path) -> None:
    """Name every key on a `knowledge_bases` row that Pyrite does not read,
    and the key it was probably meant to be.

    One path for both config modes: the same row is reported the same way
    whether the config is trusted or repo-local, so the two cannot drift
    (#2497). Called before ``_restrict_untrusted``, which would otherwise drop
    a row's unknown key for its own reason, or silently in a trusted config.
    """
    if not isinstance(data, dict):
        return
    for kb in data.get("knowledge_bases") or []:
        if not isinstance(kb, dict):
            continue
        for key in kb:
            if key in _KB_ROW_KEYS:
                continue
            # ruamel loads `1: x` as an int key, and difflib needs a string:
            # without this, a row key that is not a string raised TypeError
            # where such a file used to load fine.
            close = difflib.get_close_matches(str(key), sorted(_KB_ROW_KEYS), n=1, cutoff=0.6)
            logger.warning(
                "Ignoring knowledge_bases[%s].%s in %s: a knowledge base row has no `%s` key%s",
                kb.get("name"),
                key,
                config_file,
                key,
                f"; did you mean `{close[0]}`?" if close else ".",
            )


def _untrusted_kb_entry(kb: dict[str, Any], ignored: list[str] | None = None) -> dict[str, Any]:
    """A KB entry reduced to what an untrusted config may set."""
    kept = {k: v for k, v in kb.items() if k in _UNTRUSTED_KB_KEYS}
    if kb.get("default_role") == "none":
        kept["default_role"] = "none"
    if ignored is not None:
        for key, value in kb.items():
            # A key no KB row takes is reported by _warn_unknown_kb_row_keys,
            # with the key it was meant to be: not as a security refusal.
            if key in kept or key not in _KB_ROW_KEYS or value in (None, "", False, []):
                continue
            ignored.append(f"knowledge_bases[{kb.get('name')}].{key}")
    return kept


def _restrict_untrusted(data: Any, config_file: Path) -> tuple[dict[str, Any], list[str]]:
    """Keep only the keys an untrusted config may set. Returns the filtered
    data and the names of ignored keys whose value would have changed
    something (a key holding its default is dropped silently)."""
    if not isinstance(data, dict):
        return {}, []
    ignored: list[str] = []
    kept: dict[str, Any] = {}
    for key, value in data.items():
        if key in _UNTRUSTED_TOP_KEYS:
            kept[key] = value
        elif value:
            ignored.append(key)

    kbs = []
    for kb in kept.get("knowledge_bases") or []:
        if not isinstance(kb, dict):
            continue
        kbs.append(_untrusted_kb_entry(kb, ignored))
    if "knowledge_bases" in kept:
        kept["knowledge_bases"] = kbs

    settings = kept.get("settings")
    if isinstance(settings, dict):
        defaults = _untrusted_settings_defaults()
        for key, value in settings.items():
            if key not in _UNTRUSTED_SETTINGS_KEYS and value != defaults.get(key, None):
                ignored.append(f"settings.{key}")
        kept["settings"] = {k: v for k, v in settings.items() if k in _UNTRUSTED_SETTINGS_KEYS}
    elif "settings" in kept:
        kept["settings"] = {}
    return kept, ignored


def _contain_untrusted_paths(config: PyriteConfig, root: Path) -> list[str]:
    """Drop KBs, and reset an index path, that resolve outside ``root``
    (symlinks followed). Returns what was refused."""
    refused: list[str] = []

    def inside(path: Path) -> bool:
        return Path(path).resolve().is_relative_to(root)

    keep = []
    for kb in config.knowledge_bases:
        if inside(kb.path):
            keep.append(kb)
        else:
            refused.append(f"knowledge base {kb.name!r} (path outside {root})")
    if len(keep) != len(config.knowledge_bases):
        config.knowledge_bases = keep
        config._rebuild_index()

    # workspace_path is never read from config.yaml, so it is always the
    # default beside this config file: inside the tree.
    if not inside(config.settings.index_path):
        refused.append("settings.index_path (outside the tree)")
        config.settings.index_path = Settings().index_path
    return refused


def load_config(*, create_dir: bool = True) -> PyriteConfig:
    """
    Load configuration from config.yaml.

    Creates default config if it doesn't exist. A repo-local config is
    untrusted (see :func:`resolve_config_source`): only the keys in
    ``_UNTRUSTED_*_KEYS`` are read from it, and only paths inside its own
    tree; the rest is ignored with a warning.

    ``create_dir=False`` reads without creating the config directory, for a
    command that promises to write nothing (``pyrite ids missing``, ``ids pin
    --dry-run``).
    """
    if create_dir:
        ensure_config_dir()

    config_file, trusted = current_config_source()
    if config_file.exists():
        data = load_yaml_file(config_file)
        # Before the filter below, in every mode: a key on a KB row that
        # Pyrite does not read is a typo, and it is named with its
        # suggestion whether or not the config is trusted (#2497).
        _warn_unknown_kb_row_keys(data, config_file)
        ignored: list[str] = []
        if not trusted:
            data, ignored = _restrict_untrusted(data, config_file)
        config = PyriteConfig.from_dict(data, base_dir=config_file.parent)
        if not trusted:
            root = config_file.parent.parent.resolve()
            config._confine_root = root
            refused = _contain_untrusted_paths(config, root)
            for key in ignored:
                if key.endswith(".landing"):
                    # Loud on its own line: dropping `landing: review` sends
                    # every user's write to that KB's own files.
                    logger.warning(
                        "IGNORED %s in the untrusted repo-local config %s: `landing` "
                        "is the operator's to set. That KB lands every write on its "
                        "own files (canonical), not in a change set for review.",
                        key,
                        config_file,
                    )
            # Two reasons, said apart: a key the sandbox does not allow, and a
            # path that leaves the tree. One message for both told a user with
            # a typo'd key to move PYRITE_CONFIG_DIR (#2497).
            if ignored:
                logger.warning(
                    "Ignoring %s from the untrusted repo-local config %s: not a key a "
                    "repo-local config may set. To trust it in full, point "
                    "PYRITE_CONFIG_DIR at %s.",
                    ", ".join(ignored),
                    config_file,
                    config_file.parent,
                )
            if refused:
                logger.warning(
                    "Ignoring %s from the untrusted repo-local config %s: it names a "
                    "path outside the tree the config came from. To trust it in full, "
                    "point PYRITE_CONFIG_DIR at %s.",
                    ", ".join(refused),
                    config_file,
                    config_file.parent,
                )
    else:
        # Create default config
        config = PyriteConfig()

    # Apply environment variable overrides
    _apply_env_overrides(config)

    # Load kb.yaml for each KB
    for kb in config.knowledge_bases:
        kb.load_kb_yaml()

    config._as_loaded = copy.deepcopy(config.to_dict())
    return config


def _is_loopback_bind(host: str) -> bool:
    """Every spelling of a loopback bind: 127.0.0.0/8 (``127.1`` too), ``::1``
    (bracketed or not), ``localhost`` in any case or with a trailing dot, with or
    without a port. The wildcard and the empty string are not loopback."""
    import ipaddress
    import socket

    from .server.request_guard import _hostname

    name = _hostname(host).rstrip(".")
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        pass
    try:  # short IPv4 forms such as 127.1
        return ipaddress.IPv4Address(socket.inet_aton(name)).is_loopback
    except (OSError, ValueError):
        return False


def _in_container() -> bool:
    """This process runs inside a container.

    Signals: ``/.dockerenv`` (Docker), ``/run/.containerenv`` (Podman), or a
    container runtime named in PID 1's cgroup. A heuristic: a bare host can
    create ``/.dockerenv`` by hand, and a container runtime that leaves none of
    these is missed (the acknowledgement then has no effect, the safe side).
    """
    if os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv"):
        return True
    try:
        with open("/proc/1/cgroup") as f:
            text = f.read()
    except OSError:
        return False
    return any(m in text for m in ("docker", "containerd", "kubepods", "libpod"))


def unauthenticated_bind_warning(config: PyriteConfig, host: str | None = None) -> str | None:
    """The startup warning for a server with no credential bound beyond loopback.

    ``host`` is the address actually bound (``pyrite serve --host`` wins over
    settings); None means ``settings.host``. "No credential" is the guard's own
    definition, ``acts_without_credential``. None when the server needs a
    credential or binds loopback.

    Also None when ``PYRITE_PUBLISHED_ON_LOOPBACK=true`` is set inside a
    container and auth is off: the server cannot see the host side of Docker's
    port mapping, so the compose file that publishes on 127.0.0.1 says so. The
    promise is about the published address only, so it never covers auth that is
    on with anonymous write, and outside a container (where no mapping exists to
    promise about) it has no effect.
    """
    from .server.request_guard import acts_without_credential

    settings = config.settings
    bind = settings.host if host is None else host
    if _is_loopback_bind(bind) or not acts_without_credential(settings):
        return None
    if (
        os.environ.get("PYRITE_PUBLISHED_ON_LOOPBACK") == "true"
        and not settings.auth.enabled
        and _in_container()
    ):
        return None
    shown = bind or "all interfaces"
    return (
        f"This server is bound to {shown} without a credential: anyone who can reach "
        "that address can read and change everything in it. Bind to loopback "
        "(--host 127.0.0.1, or PYRITE_HOST=127.0.0.1; in a container, publish the "
        "port as 127.0.0.1:8088:8088) or turn on auth (PYRITE_AUTH_ENABLED=true, or "
        "settings.auth.enabled: true)."
    )


def open_registration_warning(config: PyriteConfig) -> str | None:
    """The startup warning for an auth-enabled server anyone can sign up to.

    None unless auth is on and registration needs no invite code. A
    self-registered user reads only KBs whose ``default_role`` is read or
    write, so the warning names those: they are what a
    stranger gets by creating an account.
    """
    auth = config.settings.auth
    if not auth.enabled or not auth.allow_registration or auth.require_invite_code:
        return None
    public = sorted(kb.name for kb in config.all_kbs() if kb.default_role in ("read", "write"))
    readable = (
        f"they can read (never write) KBs with default_role read or write: {', '.join(public)}"
        if public
        else "no KB has default_role read or write, so they can read nothing until granted"
    )
    github = any(p.client_id for p in auth.providers.values())
    how = "an account (on the web form or through GitHub sign-in)" if github else "an account"
    advice = "Set settings.auth.allow_registration: false or require_invite_code: true to close it"
    if github:
        advice += (
            "; GitHub sign-up then creates accounts only for members of the provider's "
            "allowed_orgs or of an org in its org_tier_map"
        )
    return (
        "Auth is enabled with open registration: anyone who can reach this server "
        f"can create {how}, and {readable}. {advice}."
    )


def _repair_ephemeral_default_role(kb: KBConfig) -> None:
    """Make an ephemeral KB without an access policy private.

    Versions before this one set a user's ephemeral KB private only in the
    memory of the process that created it, so config.yaml can hold ephemeral
    KBs with no default_role -- readable by every user at their global role.
    Ephemeral KBs are private by default; restore that on every load.
    """
    if kb.ephemeral and kb.default_role is None:
        logger.warning(
            "Ephemeral KB %r has no default_role; treating it as private ('none')", kb.name
        )
        kb.default_role = "none"


def _removed_set(removed: Iterable[str]) -> frozenset[str]:
    if isinstance(removed, str | bytes):
        raise TypeError("removed= takes an iterable of KB names, not a single string")
    return frozenset(str(name) for name in removed)


def _kb_names_on_disk(config_file: Path) -> list[str]:
    """KB names the config file lists; [] when there is no file.

    A file that exists but cannot be read as a registry raises: treating it as
    empty would switch the protection off exactly when it is needed.
    """
    if not config_file.exists():
        return []

    def unreadable(why: str) -> ConfigFileUnreadableError:
        return ConfigFileUnreadableError(
            f"Refusing to overwrite {config_file}: {why}, so this save cannot check "
            "which knowledge bases it would remove. Fix or move that config.yaml; it "
            "was left unchanged. (In code: save_config(config, allow_drop=True) "
            "replaces it.)",
            config_file=config_file,
            dropped=[],
        )

    try:
        data = load_yaml_file(config_file)
    except Exception as e:
        raise unreadable(f"it could not be parsed ({type(e).__name__})") from e
    if not isinstance(data, dict):
        raise unreadable("it is not a YAML mapping")
    # An absent key is an empty registry; a present one must be a list, as
    # from_dict iterates it (null or false would fail to load, #405). An
    # untrusted repo-local file with null still *loads* (_restrict_untrusted
    # reads it as empty); this check deliberately does not branch on trust:
    # refusing to overwrite a malformed registry costs one manual fix.
    kbs = data.get("knowledge_bases", [])
    if not isinstance(kbs, list):
        raise unreadable("its knowledge_bases is not a list")
    names = []
    for kb in kbs:
        if not isinstance(kb, dict) or kb.get("name") is None or str(kb["name"]) == "":
            raise unreadable("a knowledge_bases entry has no name")
        # from_dict reads kb_data["path"]: an entry without one fails to load.
        if kb.get("path") is None:
            raise unreadable(f"the knowledge_bases entry {kb['name']!s} has no path")
        names.append(str(kb["name"]))
    return names


def check_config_save(
    config: PyriteConfig,
    *,
    removed: Iterable[str] = (),
    allow_drop: bool = False,
) -> None:
    """Raise ConfigSaveRefusedError if saving ``config`` would drop a KB the
    caller did not name.

    The one owner of the rule "a save never drops a KB the caller did not name"
    (#377). Every KB the config file lists must either be in ``config`` or be
    named in ``removed``. ``save_config`` always runs it; a service with
    destructive side effects (deleting a clone, unregistering rows) runs it
    first, *before* those side effects, with the KBs it is about to remove
    still in memory -- the result is the same either side of the removal.
    """
    removed_set = _removed_set(removed)
    if allow_drop:
        return
    real_file = current_config_file().resolve()
    # YAML reads `name: 2024` as an int; the file side is compared as str.
    keeping = {str(kb.name) for kb in config.knowledge_bases}
    dropped = [
        name
        for name in _kb_names_on_disk(real_file)
        if name not in keeping and name not in removed_set
    ]
    if dropped:
        shown = ", ".join(dropped[:5]) + (", ..." if len(dropped) > 5 else "")
        raise ConfigSaveRefusedError(
            f"Refusing to overwrite {real_file}: it lists {len(dropped)} knowledge "
            f"base(s) this process does not know about ({shown}). The file changed "
            "since this process loaded it (another command or process edited it), or "
            "this process never loaded it. Restart the server, or re-run the command, "
            "so it reads the current file. (In code: pass the names removed as "
            "removed=[...], or save_config(config, allow_drop=True) to drop them.)",
            config_file=real_file,
            dropped=dropped,
        )


def save_config(
    config: PyriteConfig,
    *,
    removed: Iterable[str] = (),
    allow_drop: bool = False,
) -> None:
    """Save configuration to config.yaml.

    Refuses (ConfigSaveRefusedError) to drop any KB the file lists that the
    caller did not name in ``removed`` -- see check_config_save. #377: a
    config never loaded from the file replaced a ~50-KB registry, silently.
    """
    with CONFIG_WRITE_LOCK:
        check_config_save(config, removed=removed, allow_drop=allow_drop)
        _write_config(config)


def _write_config(config: PyriteConfig) -> None:
    ensure_config_dir()
    config_file = current_config_file()
    config_file.parent.mkdir(parents=True, exist_ok=True)
    real_file = config_file.resolve()
    if real_file != config_file.absolute():
        logger.warning("Writing Pyrite config %s through symlink %s", real_file, config_file)
    trusted = current_config_source()[1]
    with CONFIG_WRITE_LOCK:
        current = config.to_dict()
        if not trusted:
            data = _untrusted_save_data(config, config_file)
        elif config._as_loaded is None:
            # Built in code, never loaded: nothing came from the environment
            # through load_config, and there is no file content to keep.
            data = current
        else:
            data = _file_plus_changes(_read_config_mapping(config_file), config._as_loaded, current)
        # config.yaml holds API keys: a new file is created 0600. An existing
        # file keeps the mode its owner gave it (the atomic write preserves it).
        with contextlib.suppress(OSError):
            create_private_file(config_file, tighten=False)
        dump_yaml_file(data, config_file, atomic=True)
        if config._as_loaded is not None:
            config._as_loaded = copy.deepcopy(current)


#: Held by `save_config`, and by a caller across mutate -> save -> commit of
#: one change, so no other save can write that change to the file while it
#: may still be rolled back.
CONFIG_WRITE_LOCK = threading.RLock()


def _read_config_mapping(config_file: Path) -> dict[str, Any]:
    """The file's own content, or {} when there is none yet."""
    if not config_file.exists():
        return {}
    data = load_yaml_file(config_file)
    return data if isinstance(data, dict) else {}


def _file_plus_changes(
    on_disk: dict[str, Any], as_loaded: dict[str, Any], current: dict[str, Any]
) -> dict[str, Any]:
    """The file's content with only the changes made in memory applied.

    A key whose in-memory value still equals what was loaded -- environment
    overrides included -- keeps the file's value (or stays absent). Nested
    mappings are compared key by key; anything else (a list, a scalar) is
    written whole when it changed, removed when it was dropped.
    """
    out = copy.deepcopy(on_disk)
    for key in set(as_loaded) | set(current):
        if key not in current:
            out.pop(key, None)
            continue
        value = current[key]
        before = as_loaded.get(key, _ABSENT)
        if key == "knowledge_bases" and isinstance(value, list) and isinstance(before, list):
            if before != value:
                out[key] = _kb_entries_plus_changes(out.get(key), before, value)
        elif isinstance(value, dict) and isinstance(before, dict):
            below = out.get(key) if isinstance(out.get(key), dict) else {}
            merged = _file_plus_changes(below, before, value)
            if merged or key in out:
                out[key] = merged
        elif before != value:
            out[key] = copy.deepcopy(value)
    return out


_ABSENT = object()


def _kb_entries_plus_changes(on_disk: Any, as_loaded: list, current: list) -> list:
    """The KB list in memory's order, where every entry memory did not
    change is the file's own entry, verbatim: adding, removing or changing
    one KB rewrites that KB's entry only."""
    disk_by_name = {
        e.get("name"): e
        for e in (on_disk if isinstance(on_disk, list) else [])
        if isinstance(e, dict)
    }
    loaded_by_name = {e.get("name"): e for e in as_loaded if isinstance(e, dict)}
    out = []
    for entry in current:
        name = entry.get("name")
        if loaded_by_name.get(name) == entry and name in disk_by_name:
            out.append(copy.deepcopy(disk_by_name[name]))
        else:
            out.append(copy.deepcopy(entry))
    return out


def _untrusted_save_data(config: PyriteConfig, config_file: Path) -> dict[str, Any]:
    """What may be written back to an untrusted repo-local config.

    The KB registry (allowlisted keys only), and the file's own allowlisted
    settings exactly as they were on disk. Nothing from memory beyond the
    registry: credentials and environment-sourced values are never written.
    """
    on_disk: dict[str, Any] = {}
    if config_file.exists():
        try:
            loaded = load_yaml_file(config_file)
            if isinstance(loaded, dict) and isinstance(loaded.get("settings"), dict):
                on_disk = loaded["settings"]
        except Exception:
            logger.warning("Could not re-read %s; saving no settings", config_file)
    full = config.to_dict()
    data: dict[str, Any] = {
        "version": full.get("version", "1.0"),
        "knowledge_bases": [_untrusted_kb_entry(kb) for kb in full.get("knowledge_bases", [])],
    }
    settings = {k: v for k, v in on_disk.items() if k in _UNTRUSTED_SETTINGS_KEYS}
    if settings:
        data["settings"] = settings
    return data


def auto_discover_kbs(search_paths: list[Path] | None = None) -> list[KBConfig]:
    """
    Auto-discover KBs by looking for kb.yaml files.

    Searches in:
    - Current directory and subdirectories
    - Provided search paths
    """
    if search_paths is None:
        search_paths = [Path.cwd()]

    discovered = []

    for search_path in search_paths:
        search_path = Path(search_path).expanduser().resolve()
        if not search_path.exists():
            continue

        # Look for kb.yaml files by name (``os.walk``): a kb.yaml that is a
        # link is listed whether or not its target exists, on every Python
        # (3.11's ``rglob`` with a literal name checked the target), and a
        # folder that is a link out is not walked into.
        found = (
            Path(dirpath) / "kb.yaml"
            for dirpath, dirnames, filenames in os.walk(search_path)
            if "kb.yaml" in filenames or "kb.yaml" in dirnames
        )
        for kb_yaml in found:
            try:
                # Read inside the folder it names as a KB: a kb.yaml that is
                # a link out of it, or a hard link, is not that KB's (a
                # subscribed repository's files are anyone's). The one kb.yaml
                # loader (#1547): one that does not load is skipped below.
                data = read_kb_yaml(kb_yaml.parent)

                name = data.get("name", kb_yaml.parent.name)
                kb_type_str = data.get("kb_type", "generic")

                kb = KBConfig(
                    name=name,
                    path=kb_yaml.parent,
                    kb_type=kb_type_str,
                    description=data.get("description", ""),
                )
                kb.schema = data.get("schema")
                kb.types = data.get("types")
                kb.policies = data.get("policies")

                discovered.append(kb)
            except Exception as e:
                logger.warning("Could not parse %s: %s", kb_yaml, e)

    return discovered


# Legacy compatibility: expose commonly used values at module level
def get_notes_dir(kb_name: str | None = None) -> Path:
    """Get notes directory for a KB (legacy compatibility)."""
    config = load_config()
    if kb_name:
        kb = config.get_kb(kb_name)
        if kb:
            return kb.path
    # Return first KB or default
    if config.knowledge_bases:
        return config.knowledge_bases[0].path
    return Path("./data/notes").resolve()


def get_db_path(kb_name: str | None = None) -> Path:
    """Get database path for a KB (legacy compatibility)."""
    config = load_config()
    if kb_name:
        kb = config.get_kb(kb_name)
        if kb:
            return kb.local_db_path
    # Return global index
    return config.settings.index_path
