"""
QA Service — structural validation and assessment for knowledge bases.

Orchestrates QA operations by delegating to focused services:
- Validation and assessment: handled directly (tightly coupled)
- Auto-fix: delegated to QAFixService
- Gap analysis / staleness: delegated to QAAnalyticsService
"""

from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path, PureWindowsPath
from typing import Any

from ..config import PyriteConfig
from ..exceptions import (
    AINotConfiguredError,
    EntryNotFoundError,
    EvaluationFailedError,
    InvalidQATierError,
    KBConfigInvalidError,
    KBUnreadableError,
    PyriteError,
    ValidationError,
    json_safe_value,
    public_attribute,
    public_text,
)
from ..models import Entry
from ..models.base import _is_blank_title, lifecycle_validation_error
from ..plugins.registry import get_registry
from ..schema import validate_date, validate_importance
from ..schema.core_types import SYSTEM_INTENT, resolve_type_metadata, settled_statuses
from ..schema.schema_version import schema_version_problem
from ..schema.validators import metadata_shape_warning
from ..storage import effective_status
from ..storage.backends.base_backend import kb_names_clause
from ..storage.database import PyriteDB
from ..utils.kb_files import (
    KB_YAML_REFUSALS,
    KBFileOutsideRootError,
    KBFileReadOutsideRootError,
    KBFiles,
    KBFilesUnreadableError,
    location_for_caller,
)
from ..utils.metadata import parse_metadata
from ..utils.parse import parse_utc
from .importance_reading import row_importance_warning
from .qa_records import content_only, is_qa_record, records_only

logger = logging.getLogger(__name__)

#: ``_kb_folder_problem``'s answer for a kb.yaml that does not load (#1547).
_KB_CONFIG_INVALID_PROBLEM = "its kb.yaml could not be loaded (KB_CONFIG_INVALID)"
#: ... and for a kb.yaml that leads outside the KB (#1547).
_KB_YAML_OUTSIDE_PROBLEM = "its kb.yaml leads outside the KB (OUTSIDE_KB_ROOT)"

#: The tiers QA runs: 1 = structural and deterministic rubric checks, 2 = tier
#: 1 plus the model-judged rubric. Every surface that takes a tier refuses any
#: other value (``InvalidQATierError``): a record never names a tier no check
#: stands behind (#795). `qa_assessment`'s schema mentions a tier 3 that
#: nothing implements.
QA_TIERS = (1, 2)


def require_qa_tier(tier: int, *, llm_available: Callable[[], bool]) -> None:
    """Validate before opening an index; only tier2 consults model availability."""
    if isinstance(tier, bool) or tier not in QA_TIERS:
        raise InvalidQATierError(
            f"QA tier {tier!r} does not exist; choose one of {', '.join(str(t) for t in QA_TIERS)}"
        )
    if tier >= 2 and not llm_available():
        raise AINotConfiguredError(
            "QA tier 2 runs the model-judged rubric and no model is configured; "
            "nothing was assessed"
        )


_WORD_SPLIT = re.compile(r"[\W_]+")


def _fold(value: str) -> str:
    """Casefold, then drop accents: NFKD, remove the marks with a non-zero combining class, recompose (NFC).

    ``Élection`` and ``election`` agree. Supported: scripts whose words are runs
    of letters (Latin, Cyrillic, Greek, CJK ideographs, Hangul). Not supported:
    scripts that write vowels or voicing as combining marks (Devanagari, Thai,
    the kana voicing marks). Removed: marks with a non-zero combining class
    (accents, kana voicing: ``が`` folds to ``か``). Kept: marks of class 0, which then
    split the word at the tokeniser. Some Devanagari and Thai marks are kept
    (DEVANAGARI VOWEL SIGN AA, THAI SARA I) and some are removed (DEVANAGARI
    VIRAMA and NUKTA, THAI SARA U, the Thai tone marks).
    Either way two different words can fold alike or break apart. A proper tokeniser for them is a follow-up.
    """
    decomposed = unicodedata.normalize("NFKD", (value or "").casefold())
    kept = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return unicodedata.normalize("NFC", kept)


def _duplicate_tokens(value: str, prefixes: tuple[str, ...] = ()) -> set[str]:
    """Word tokens (see ``_fold`` for the scripts supported), with at most one matching
    id prefix removed. A word is a run of Unicode word characters; text in a
    script written without spaces is one token per run."""
    text = _fold(value)
    for prefix in prefixes:
        folded = _fold(prefix)
        if folded and text.startswith(folded):
            text = text[len(folded) :]
            break
    return {token for token in _WORD_SPLIT.split(text) if token}


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    union = left | right
    return len(left & right) / len(union)


def _shown(root: Path, file_path: Path) -> str | Path:
    """A QA issue's ``path``: the file relative to its KB root, as every
    check has always shown it. A file whose path does not start with the
    root's spelling (a root registered through a link) is placed by
    ``kb_files.location_for_caller``: absolute for the local process,
    KB-relative or "" (nothing to name) for a network caller."""
    try:
        return file_path.relative_to(root)
    except ValueError:
        location = location_for_caller(root, file_path)
        return location if location is not None else ""


class QAService:
    """Structural quality assurance for knowledge bases."""

    def __init__(self, config: PyriteConfig, db: PyriteDB, llm_service=None, kb_svc=None):
        self.config = config
        self.db = db
        self._llm_service = llm_service
        self._llm_evaluator = None
        self._fix_service = None
        self._analytics_service = None
        self._kb_svc_injected = kb_svc

    @property
    def _fix_svc(self):
        """Lazy-init QAFixService."""
        if getattr(self, "_fix_service", None) is None:
            from .qa_fix_service import QAFixService

            self._fix_service = QAFixService(
                getattr(self, "config", None), getattr(self, "db", None)
            )
        return self._fix_service

    @property
    def _analytics_svc(self):
        """Lazy-init QAAnalyticsService."""
        if getattr(self, "_analytics_service", None) is None:
            from .qa_analytics_service import QAAnalyticsService

            self._analytics_service = QAAnalyticsService(
                getattr(self, "config", None), getattr(self, "db", None)
            )
        return self._analytics_service

    @property
    def llm_evaluator(self):
        """Lazy-init LLM rubric evaluator."""
        if self._llm_evaluator is None and self._llm_service is not None:
            from .llm_rubric_evaluator import LLMRubricEvaluator

            self._llm_evaluator = LLMRubricEvaluator(self._llm_service)
        return self._llm_evaluator

    @property
    def llm_available(self) -> bool:
        """Whether LLM evaluation is available."""
        return self.llm_evaluator is not None and self.llm_evaluator.is_available()

    # =========================================================================
    # Public API
    # =========================================================================

    def validate_entry(
        self, entry_id: str, kb_name: str, *, readable_kbs: set[str] | None
    ) -> dict[str, Any]:
        """Validate a single entry. Returns {entry_id, kb_name, issues: [...]}.

        ``readable_kbs`` is the caller's ``ReadScope`` set (``None``:
        unscoped): link checks then treat a target the caller cannot read
        exactly as a missing one (P-R5).
        """
        issues: list[dict[str, Any]] = []

        # The whole row: the rubric's checkers see every field column
        # (`checker_entry`, #1587); the other checks read the columns they
        # always read (below).
        rows = self.db.execute_sql(
            "SELECT * FROM entry WHERE id = :entry_id AND kb_name = :kb_name",
            {"entry_id": entry_id, "kb_name": kb_name},
        )

        if not rows:
            issues.append(
                {
                    "entry_id": entry_id,
                    "kb_name": kb_name,
                    "rule": "entry_not_found",
                    "severity": "error",
                    "field": "id",
                    "message": f"Entry '{entry_id}' not found in KB '{kb_name}'",
                }
            )
            # A file whose frontmatter Pyrite cannot model never reaches the
            # index (a tagged or complex key is no JSON key), so the one
            # check that explains why reads its file (#760 (b)).
            if self._kb_folder_problem(kb_name) is None:
                self._check_unmodellable_frontmatter(issues, kb_name, entry_id=entry_id)
            return {"entry_id": entry_id, "kb_name": kb_name, "issues": issues}

        row = rows[0]
        # The columns the field and schema checks have always read: the
        # schema check validates every key it is handed (`_validation_fields`).
        entry = {
            k: row[k]
            for k in (
                "id",
                "kb_name",
                "entry_type",
                "title",
                "date",
                "importance",
                "body",
                "status",
                "metadata",
            )
        }
        self._check_entry_fields(entry, issues)
        # The same file-value judgment as the KB-wide sweep (#1761): it replaces
        # the column-based finding `_check_entry_fields` gave for this entry.
        if range_issue := self._importance_range_issue(row):
            issues[:] = [i for i in issues if i.get("rule") != "importance_range"]
            issues.append(range_issue)
        self._check_entry_links(entry_id, kb_name, issues, readable_kbs=readable_kbs)
        # The checks below read the KB's folder (its files, its kb.yaml).
        if not self._report_unreadable_kb(issues, kb_name):
            self._check_unmodellable_frontmatter(issues, kb_name, entry_id=entry_id)
            sources = self._check_file_values(issues, kb_name, entry_id=entry_id)
            self._check_schema_validation(entry, issues, sources.get(entry_id))
            self._check_rubric_evaluation(row, issues)

        return {"entry_id": entry_id, "kb_name": kb_name, "issues": issues}

    def validate_kb(
        self,
        kb_name: str,
        check_staleness: bool = False,
        staleness_days: int = 90,
        *,
        readable_kbs: set[str] | None,
        tier: int = 1,
    ) -> dict[str, Any]:
        """Validate all entries in a KB. Returns {kb_name, total, checked, issues: [...]}.

        ``readable_kbs`` bounds the link checks (P-R4, P-R5): a target the
        caller cannot read is reported as a missing one, and a link from a
        source it cannot read does not stop an entry being an orphan.

        ``tier`` 2 adds the model-judged rubric, one model call per entry
        whose type has judgment items, through the evaluator `assess_entry`
        uses (#795). Refused with no model configured; an entry the model did
        not answer for is an ``evaluation_failed`` error, never a pass.
        """
        self.require_tier(tier)
        issues: list[dict[str, Any]] = []

        # Count content entries: a QA record is not one (#1752)
        total_rows = self.db.execute_sql(
            f"SELECT COUNT(*) as cnt FROM entry WHERE kb_name = :kb_name AND {content_only()}",
            {"kb_name": kb_name},
        )
        total = total_rows[0]["cnt"] if total_rows else 0

        # Bulk SQL pass — fast structural checks
        self._check_missing_titles(issues, kb_name)
        self._check_empty_bodies(issues, kb_name)
        self._check_events_missing_dates(issues, kb_name)
        self._check_invalid_dates(issues, kb_name)
        self._check_importance_range(issues, kb_name)
        self._check_broken_links(issues, kb_name, readable_kbs=readable_kbs)
        self._check_task_references(issues, kb_name, readable_kbs=readable_kbs)
        self._check_orphans(issues, kb_name, readable_kbs=readable_kbs)

        # Rubric evaluation pass (index only)
        self._check_rubric_all(issues, kb_name)

        # Everything below reads the KB's folder: its files, its kb.yaml. A
        # folder that is missing or unreadable is one error for the KB, and
        # those checks are skipped, never passed or crashed (#950 round 2).
        if not self._report_unreadable_kb(issues, kb_name, tier=tier):
            from ..storage.index import IndexManager

            health = IndexManager(self.db, self.config).check_health(kb_name)
            self._report_index_out_of_date(issues, kb_name, health=health)
            kb = self.config.get_kb(kb_name)
            if kb is not None:
                for row in health.get("malformed_frontmatter", []):
                    path = str(Path(row["path"]).relative_to(kb.path))
                    issues.append(
                        {
                            "entry_id": "",
                            "kb_name": kb_name,
                            "rule": "malformed_frontmatter",
                            "severity": "error",
                            "field": "frontmatter",
                            "path": path,
                            "message": f"{path}: {row['error']}",
                        }
                    )
            # Files whose frontmatter Pyrite cannot model (#760 (b)): no write
            # reaches them, so say so here with the line, as index health does.
            self._check_unmodellable_frontmatter(issues, kb_name)
            # Per-file pass: what the index cannot show, because it keeps only
            # Pyrite's reading -- reserved keys the KB uses for fields of its own
            # (#557), a task priority read from a word (#554)
            sources = self._check_file_values(issues, kb_name)

            # Per-entry schema pass (only if kb.yaml exists): the kb.yaml itself,
            # then each entry, its typed attributes read from its file
            self._check_rubric_action_config(issues, kb_name)
            self._check_settled_statuses_config(issues, kb_name)
            self._check_schema_retypes_core_fields(issues, kb_name)
            self._check_schema_all(issues, kb_name, sources)

            # The bulk SQL checks above do not know a KB's named rubric (#956).
            self._check_named_rubric_all(issues, kb_name)

            if tier >= 2:
                self._check_llm_rubric_all(issues, kb_name)

        # Optional staleness check (delegated to analytics service)
        if check_staleness:
            self._analytics_svc._check_staleness(issues, kb_name, staleness_days)

        return {
            "kb_name": kb_name,
            "total": total,
            "checked": total,
            "issues": issues,
        }

    def find_duplicates(
        self,
        entry_type: str,
        *,
        readable_kbs: set[str] | None,
        statuses: set[str] | None = None,
        threshold: float = 0.62,
        strip_prefixes: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Candidate near-duplicate entries of one type; never merges (#934).

        Two signals are scored over word tokens: the id slug (after removing
        a matching ``strip_prefixes`` entry) and the title. A pair is a
        candidate when either score reaches ``threshold``; ``score`` is the
        higher of the two and ``signal`` names every signal that matched.

        With ``statuses`` the scan keeps only those statuses. Without it, an
        entry is live while its lifecycle is ``active`` and its effective status is not
        one the type declares settled (``core_types.settled_statuses``: the
        type's ``settled_statuses`` metadata, kb.yaml over plugin over core). A type that declares none, or has no
        status at all, has every entry live.
        Tasks completed by their children use the shared derived-status rule;
        reading duplicate candidates never rewrites their files.

        Candidate pairs come from an inverted token index. Tokens shared by
        more than ``max(64, entries // 25)`` entries are not broadly expanded;
        ``skipped_tokens`` reports their count, so callers know that near-match
        coverage is incomplete. Exact nonempty id/title token sets always pair,
        including large duplicate clusters. Those clusters necessarily produce
        quadratic output; a common word alone does not expand every pair.
        Returned pairs are sorted by score and identity, so two runs agree.
        """
        if (
            isinstance(threshold, bool)
            or not isinstance(threshold, int | float)
            or not (0.0 <= threshold <= 1.0)  # also false for NaN
        ):
            raise ValidationError(f"threshold must be a number from 0 to 1, got {threshold!r}")
        params: dict[str, Any] = {"entry_type": entry_type}
        scope = kb_names_clause("kb_name", readable_kbs, params)
        keys = (
            effective_status.derived_done_keys(self.db.session, kb_names=readable_kbs)
            if entry_type == "task"
            else []
        )
        status_expr = effective_status.status_sql("", keys, params)
        sql = (
            f"SELECT id, kb_name, title, {status_expr} AS status, lifecycle "
            "FROM entry WHERE entry_type = :entry_type"
        )
        if scope:
            sql += f" AND {scope}"
        rows = self.db.execute_sql(sql, params)
        # A KB's kb.yaml may declare the type's settled statuses, so the set is
        # read per KB. If the registry cannot be read the resolver logs it and
        # the set is empty: a report that lists more candidates, never fewer
        # pairs than exist, and it writes nothing.
        settled_by_kb: dict[str, frozenset[str]] = {}
        # A KB whose kb.yaml does not load (#1547), or whose files cannot be
        # read (#1542), has no answer for "settled": its entries are left out
        # and it is named, as a sync names it; the other KBs are compared.
        unreadable_kbs: dict[str, dict[str, str]] = {}

        entries: list[dict[str, Any]] = []
        for row in rows:
            # The file's spelling minus the spaces round it, as the settled set and
            # `--status` are compared (#1572): `status: " done "` is `done`.
            status = (row["status"] or "").strip().lower()
            lifecycle = (row["lifecycle"] or "active").lower()
            if row["kb_name"] in unreadable_kbs:
                continue
            # Every KB's schema is read, with --status too: a KB whose
            # kb.yaml is refused is left out and named either way (#1547).
            if row["kb_name"] not in settled_by_kb:
                kb_config = self.config.get_kb(row["kb_name"])
                try:
                    schema = kb_config.kb_schema if kb_config else None
                except KB_YAML_REFUSALS as e:
                    unreadable_kbs[row["kb_name"]] = {
                        "kb": row["kb_name"],
                        "error": public_text(e, already_logged=True),
                        "error_code": e.error_code,
                    }
                    continue
                settled_by_kb[row["kb_name"]] = settled_statuses(entry_type, schema)
            if statuses is not None:
                if status not in statuses:
                    continue
            elif lifecycle != "active" or status in settled_by_kb[row["kb_name"]]:
                continue
            entries.append(
                {
                    "id": row["id"],
                    "kb_name": row["kb_name"],
                    "title": row["title"] or "",
                    "id_tokens": _duplicate_tokens(row["id"], strip_prefixes),
                    "title_tokens": _duplicate_tokens(row["title"] or ""),
                }
            )

        positions: dict[str, list[int]] = {}
        for position, entry in enumerate(entries):
            for token in entry["id_tokens"] | entry["title_tokens"]:
                positions.setdefault(token, []).append(position)

        max_shared = max(64, len(entries) // 25)
        candidates: set[tuple[int, int]] = set()
        skipped_tokens = 0
        for shared in positions.values():
            if len(shared) > max_shared:
                skipped_tokens += 1
                continue
            candidates.update(combinations(shared, 2))

        exact_groups: dict[tuple[str, frozenset[str]], list[int]] = {}
        for position, entry in enumerate(entries):
            for signal in ("id_tokens", "title_tokens"):
                tokens = frozenset(entry[signal])
                if tokens:
                    exact_groups.setdefault((signal, tokens), []).append(position)
        for group in exact_groups.values():
            candidates.update(combinations(group, 2))

        pairs: list[dict[str, Any]] = []
        for left, right in candidates:
            first, second = entries[left], entries[right]
            id_score = _jaccard(first["id_tokens"], second["id_tokens"])
            title_score = _jaccard(first["title_tokens"], second["title_tokens"])
            matched = [
                (name, score)
                for name, score in (("id", id_score), ("title", title_score))
                if score >= threshold
            ]
            if not matched:
                continue
            if (first["kb_name"], first["id"]) > (second["kb_name"], second["id"]):
                first, second = second, first
            pairs.append(
                {
                    "a": {
                        "id": first["id"],
                        "kb_name": first["kb_name"],
                        "title": first["title"],
                    },
                    "b": {
                        "id": second["id"],
                        "kb_name": second["kb_name"],
                        "title": second["title"],
                    },
                    "score": round(max(score for _, score in matched), 4),
                    "signal": "+".join(name for name, _ in matched),
                }
            )
        pairs.sort(
            key=lambda pair: (
                -pair["score"],
                pair["a"]["kb_name"],
                pair["a"]["id"],
                pair["b"]["kb_name"],
                pair["b"]["id"],
            )
        )
        result: dict[str, Any] = {
            "entry_type": entry_type,
            "threshold": threshold,
            "skipped_tokens": skipped_tokens,
            "count": len(pairs),
            "pairs": pairs,
        }
        if unreadable_kbs:
            # Left out and named (#1547): ``{kb, error, error_code}`` each;
            # present only then, so a whole report keeps its shape.
            result["unreadable_kbs"] = sorted(unreadable_kbs.values(), key=lambda r: r["kb"])
        return result

    def _report_unreadable_kb(
        self, issues: list[dict[str, Any]], kb_name: str, *, tier: int = 1
    ) -> bool:
        """Add one ``kb_unreadable`` error when the KB's folder cannot be read.

        Returns True when it did: the caller then skips every check that
        reads the folder. A KB that resolves to no config is not judged here
        (#959).
        """
        problem = self._kb_folder_problem(kb_name)
        if problem is None:
            return False
        skipped = "file, schema and kb.yaml checks" + (
            " and the tier 2 rubric" if tier >= 2 else ""
        )
        issues.append(
            {
                "entry_id": "",
                "kb_name": kb_name,
                "rule": "kb_unreadable",
                "severity": "error",
                "field": "path",
                "message": f"KB '{kb_name}': {problem}, so its {skipped} did not run",
            }
        )
        return True

    def _report_index_out_of_date(
        self, issues: list[dict[str, Any]], kb_name: str, *, health: dict[str, Any] | None = None
    ) -> None:
        """Add one ``index_out_of_date`` error when the index misses the files.

        Every check above the folder pass reads the index. An unindexed KB
        (`kb add` without `index sync`) or a stale one would pass having
        validated nothing of what is on disk, so say so with the remedy
        (#960 item 15, review of #1061).
        """
        from ..storage.index import IndexManager
        from .index_health import health_verdict

        if self.config.get_kb(kb_name) is None:
            return
        if health is None:
            health = IndexManager(self.db, self.config).check_health(kb_name)
        # The same verdict every other reader of this report uses (#1119):
        # this check used to look only at unindexed/stale/missing, so an index
        # whose only defect was orphaned entries (or duplicates) passed.
        if not health_verdict(health)["is_unhealthy"]:
            return
        off_list_errors = [
            row for row in health.get("off_list_values") or [] if row.get("severity") == "error"
        ]
        counts = {
            "unindexed": len(health["unindexed_files"]),
            "stale": len(health["stale_entries"]) + len(health["content_changed"]),
            "missing": len(health["missing_files"]),
            "unreadable": len(health["unreadable_files"]),
            "orphaned": len(health["orphaned_entries"]),
            "duplicate": len(health["duplicates"]),
            "off-list": len(off_list_errors),
        }
        if off_list_errors and not any(n for key, n in counts.items() if key != "off-list"):
            issues.append(
                {
                    "entry_id": "",
                    "kb_name": kb_name,
                    "rule": "index_unhealthy",
                    "severity": "error",
                    "field": "index",
                    "message": (
                        f"KB '{kb_name}': {len(off_list_errors)} enforced enum value(s) are invalid; "
                        "run `pyrite index health`, correct the reported values in their files, "
                        f"then run `pyrite index sync -k {kb_name}`"
                    ),
                }
            )
            return
        found = ", ".join(f"{n} {what}" for what, n in counts.items() if n)
        issues.append(
            {
                "entry_id": "",
                "kb_name": kb_name,
                "rule": "index_out_of_date",
                "severity": "error",
                "field": "index",
                "message": (
                    f"KB '{kb_name}': the index does not match its files ({found}), so "
                    f"its checks read entries that are not what is on disk; "
                    f"run `pyrite index sync -k {kb_name}`"
                ),
            }
        )

    def _require_readable_kb(self, kb_name: str) -> None:
        """Refuse to assess a KB whose folder cannot be read (``KB_UNREADABLE``).

        An assessment is a record written into the KB: a folder that is not
        there, or cannot be read, can hold none, and writing one would
        recreate a missing folder (#950 round 2).
        """
        problem = self._kb_folder_problem(kb_name)
        if problem == _KB_CONFIG_INVALID_PROBLEM:
            # Its own code, the same as every other operation on this KB (#1547).
            raise KBConfigInvalidError()
        if problem == _KB_YAML_OUTSIDE_PROBLEM:
            raise KBFileReadOutsideRootError()
        if problem is not None:
            raise KBUnreadableError(f"KB '{kb_name}': {problem}; nothing was assessed")

    def _kb_folder_problem(self, kb_name: str) -> str | None:
        """Why the KB's folder cannot be read, or None when it can.

        Names no path: the message can reach an MCP or REST caller.
        """

        kb_config = self.config.get_kb(kb_name)
        if kb_config is None:
            return None
        path = Path(kb_config.path)
        if not path.exists():
            return "its folder is missing"
        if not path.is_dir():
            return "its path is not a folder"
        # The KB's one readability check (``KBConfig.check_readable``): its
        # folder listed, its kb.yaml probed and read inside the KB (a link
        # out is not opened here; ``kb_schema`` refuses it, OUTSIDE_KB_ROOT).
        # One fixed reason whatever the OS refused, since this text can reach
        # an MCP or REST caller (#1542).
        try:
            kb_config.check_readable()
        except KBFilesUnreadableError:
            return "its files cannot be read (the operating system refused)"
        except KBConfigInvalidError:
            # Read, and not loadable as a mapping (#1547): reported, never
            # the end of a QA run over every KB.
            return _KB_CONFIG_INVALID_PROBLEM
        except KBFileOutsideRootError:
            # A kb.yaml that leads outside the KB (a link out, a second hard
            # link): the same, with its own code (#1547).
            return _KB_YAML_OUTSIDE_PROBLEM
        return None

    def validate_all(
        self,
        kb_names: set[str] | list[str] | None = None,
        *,
        readable_kbs: set[str] | None,
        tier: int = 1,
    ) -> dict[str, Any]:
        """Validate all KBs. Returns {kbs: [{kb_name, total, checked, issues}]}.

        ``kb_names`` restricts the sweep to those KBs -- the caller's
        readable set. A KB left out contributes neither issues nor its
        name, so the aggregate totals in ``get_status`` are computed over
        readable rows only. ``readable_kbs`` bounds each KB's link checks
        (see `validate_kb`, which also says what ``tier`` does).
        """
        self.require_tier(tier)
        kbs = []
        for kb in self.config.all_kbs():
            if kb_names is not None and kb.name not in kb_names:
                continue
            result = self.validate_kb(kb.name, readable_kbs=readable_kbs, tier=tier)
            kbs.append(result)
        return {"kbs": kbs}

    def get_status(
        self,
        kb_name: str | None = None,
        kb_names: set[str] | list[str] | None = None,
        *,
        readable_kbs: set[str] | None,
    ) -> dict[str, Any]:
        """Get QA status dashboard; ``readable_kbs`` bounds the link checks."""
        if kb_name:
            result = self.validate_kb(kb_name, readable_kbs=readable_kbs)
            issues = result["issues"]
            total_entries = result["total"]
        else:
            all_result = self.validate_all(kb_names=kb_names, readable_kbs=readable_kbs)
            issues = []
            total_entries = 0
            for kb in all_result["kbs"]:
                issues.extend(kb["issues"])
                total_entries += kb["total"]

        # Aggregate
        issues_by_severity: dict[str, int] = {}
        issues_by_rule: dict[str, int] = {}
        for issue in issues:
            sev = issue.get("severity", "info")
            rule = issue.get("rule", "unknown")
            issues_by_severity[sev] = issues_by_severity.get(sev, 0) + 1
            issues_by_rule[rule] = issues_by_rule.get(rule, 0) + 1

        return {
            "total_entries": total_entries,
            "total_issues": len(issues),
            "issues_by_severity": issues_by_severity,
            "issues_by_rule": issues_by_rule,
        }

    def require_tier(self, tier: int) -> None:
        """Refuse a tier QA does not run, or tier 2 with no model to run it.

        Called before anything is checked or written, so a refused tier
        leaves no record (#795, maintainer decision 2026-10-15).
        """
        require_qa_tier(tier, llm_available=lambda: self.llm_available)

    # =========================================================================
    # Assessment API
    # =========================================================================

    def _get_kb_service(self):
        """Lazy-load KBService for creating assessment entries."""
        if self._kb_svc_injected is not None:
            return self._kb_svc_injected
        if not hasattr(self, "_kb_svc"):
            from .kb_service import KBService

            self._kb_svc = KBService(self.config, self.db)
        return self._kb_svc

    def assess_entry(
        self,
        entry_id: str,
        kb_name: str,
        tier: int = 1,
        create_task_on_fail: bool = False,
        *,
        readable_kbs: set[str] | None,
    ) -> dict[str, Any]:
        """Assess a single entry and create a qa_assessment entry.

        ``readable_kbs`` bounds the link checks, as in `validate_entry`.
        A KB outside it reads as a miss: the entry is answered exactly as
        a missing one, so a caller who cannot read the KB cannot write an
        assessment into it (#1499 acceptance 2).

        Returns dict with assessment_id, qa_status, issues_found, issues,
        llm_available.

        Tier 1: structural validation + deterministic rubric checks.
        Tier 2: tier 1 + LLM judgment rubric evaluation.

        A tier that does not run writes no record (#795): an unknown tier
        raises ``InvalidQATierError``, tier 2 with no model
        ``AINotConfiguredError``, and a model that did not answer
        ``EvaluationFailedError``, each before anything is written. With
        ``create_task_on_fail``, a task that could not be created comes back
        as ``task_failed: {entry_id, reason}``.
        """
        self.require_tier(tier)
        self._require_readable_kb(kb_name)
        if readable_kbs is not None and kb_name not in readable_kbs:
            raise EntryNotFoundError(f"Entry '{entry_id}' not found in KB '{kb_name}'")
        result = self.validate_entry(entry_id, kb_name, readable_kbs=readable_kbs)
        issues = result["issues"]
        # Only the first message is carried: entry_not_found is appended
        # before any unmodellable-frontmatter note validate_entry adds, so
        # the error stays the plain not-found message.
        for issue in issues:
            if issue.get("rule") == "entry_not_found":
                raise EntryNotFoundError(issue["message"])

        # Tier 2: LLM rubric evaluation, before anything is written
        if tier >= 2:
            llm_issues = self._evaluate_llm_rubric(entry_id, kb_name)
            issues.extend(llm_issues)

        errors = [i for i in issues if i.get("severity") == "error"]
        warnings = [i for i in issues if i.get("severity") == "warning"]

        if errors:
            qa_status = "fail"
        elif warnings:
            qa_status = "warn"
        else:
            qa_status = "pass"

        now = datetime.now(UTC).isoformat()
        ms_ts = int(time.time() * 1000)
        assessment_id = f"qa-{entry_id}-{ms_ts}"[:80]

        body = self._format_assessment_body(entry_id, kb_name, qa_status, issues)

        svc = self._get_kb_service()
        svc.create_entry(
            kb_name=kb_name,
            entry_id=assessment_id,
            title=f"QA: {entry_id}",
            entry_type="qa_assessment",
            body=body,
            target_entry=entry_id,
            target_kb=kb_name,
            tier=tier,
            qa_status=qa_status,
            issues=issues,
            issues_found=len(issues),
            issues_resolved=0,
            assessed_at=now,
            tags=["qa", f"qa-{qa_status}"],
        )

        task_failed = None
        if create_task_on_fail and qa_status == "fail":
            task_failed = self._maybe_create_task(entry_id, kb_name, assessment_id, issues)

        out = {
            "assessment_id": assessment_id,
            "target_entry": entry_id,
            "kb_name": kb_name,
            "qa_status": qa_status,
            "issues_found": len(issues),
            "issues": issues,
            "llm_available": self.llm_available,
        }
        if task_failed is not None:
            out["task_failed"] = task_failed
        return out

    def assess_kb(
        self,
        kb_name: str,
        tier: int = 1,
        max_age_hours: int = 24,
        create_task_on_fail: bool = False,
        *,
        readable_kbs: set[str] | None,
    ) -> dict[str, Any]:
        """Assess all entries in a KB (skipping QA records and recently assessed).

        ``readable_kbs`` bounds each entry's link checks, as in `validate_entry`.

        Returns dict with kb_name, assessed count, skipped count, results list,
        ``failed`` (each entry that was not assessed: ``{entry_id, error_code,
        reason}``; it has no record) and ``tasks_failed`` (tasks
        ``create_task_on_fail`` could not create). One failed entry does not
        stop the rest. A tier refused outright (unknown, or 2 with no model)
        raises before any entry is touched.
        """
        self.require_tier(tier)
        self._require_readable_kb(kb_name)
        rows = self.db.execute_sql(
            "SELECT id, entry_type FROM entry WHERE kb_name = :kb_name",
            {"kb_name": kb_name},
        )

        results = []
        failed: list[dict[str, Any]] = []
        tasks_failed: list[dict[str, Any]] = []
        skipped = 0

        for row in rows:
            eid = row["id"]
            etype = row["entry_type"]

            # Skip assessment entries themselves
            if is_qa_record(etype):
                skipped += 1
                continue

            # Skip recently assessed
            if max_age_hours > 0 and self._is_recently_assessed(eid, kb_name, max_age_hours):
                skipped += 1
                continue

            try:
                result = self.assess_entry(
                    eid,
                    kb_name,
                    tier=tier,
                    create_task_on_fail=create_task_on_fail,
                    readable_kbs=readable_kbs,
                )
            except Exception as exc:
                # A model that did not answer (EvaluationFailedError, with its
                # reason) or a record whose write raised: the entry has no
                # record, so it is listed, never dropped.
                logger.warning("Assessment of %s failed", eid, exc_info=True)
                failed.append(
                    {
                        "entry_id": eid,
                        "error_code": getattr(exc, "error_code", "INTERNAL_ERROR"),
                        # A Pyrite error's reason (EvaluationFailedError's);
                        # the same name on another exception is not Pyrite's.
                        "reason": public_attribute(exc, "reason")
                        or public_text(exc, already_logged=True),
                    }
                )
                continue
            results.append(result)
            if "task_failed" in result:
                tasks_failed.append(result["task_failed"])

        return {
            "kb_name": kb_name,
            "assessed": len(results),
            "skipped": skipped,
            "results": results,
            "failed": failed,
            "tasks_failed": tasks_failed,
        }

    def _format_assessment_body(
        self, entry_id: str, kb_name: str, qa_status: str, issues: list[dict]
    ) -> str:
        """Format assessment body as markdown."""
        lines = [f"Assessment of `{entry_id}` in `{kb_name}`: **{qa_status}**\n"]
        if not issues:
            lines.append("No issues found.")
            return "\n".join(lines)

        lines.append("| Severity | Rule | Field | Message |")
        lines.append("|----------|------|-------|---------|")
        for issue in issues:
            sev = issue.get("severity", "info")
            rule = issue.get("rule", "")
            fld = issue.get("field", "") or ""
            msg = issue.get("message", "")
            lines.append(f"| {sev} | {rule} | {fld} | {msg} |")

        return "\n".join(lines)

    def _is_recently_assessed(self, entry_id: str, kb_name: str, max_age_hours: int) -> bool:
        """Check if entry was assessed within max_age_hours."""
        rows = self.db.execute_sql(
            "SELECT json_extract(metadata, '$.assessed_at') as assessed_at "
            f"FROM entry WHERE kb_name = :kb_name AND {records_only()} "
            "AND json_extract(metadata, '$.target_entry') = :entry_id "
            "ORDER BY json_extract(metadata, '$.assessed_at') DESC LIMIT 1",
            {"kb_name": kb_name, "entry_id": entry_id},
        )

        if not rows or not rows[0]["assessed_at"]:
            return False

        assessed = parse_utc(rows[0]["assessed_at"])
        if assessed is None:
            return False
        age_hours = (datetime.now(UTC) - assessed).total_seconds() / 3600
        return age_hours < max_age_hours

    def _maybe_create_task(
        self, entry_id: str, kb_name: str, assessment_id: str, issues: list[dict]
    ) -> dict[str, Any] | None:
        """Create a task for failed assessment.

        Returns ``None`` when the task was created, else ``{entry_id,
        reason}``: a task that was not created is reported, never only
        logged (#788).
        """
        try:
            from .task_service import TaskService

            task_svc = TaskService(self.config, self.db)
            error_count = sum(1 for i in issues if i.get("severity") == "error")
            task_svc.create_task(
                kb_name=kb_name,
                title=f"Fix QA issues: {entry_id}",
                body=f"Assessment `{assessment_id}` found {error_count} error(s).\n\nSee assessment entry for details.",
                priority=8,
                tags=["qa", "auto-generated"],
            )
        except Exception as e:
            logger.warning("Task creation failed for %s: %s", entry_id, e, exc_info=True)
            return {
                "entry_id": entry_id,
                "reason": public_text(e, already_logged=True),
            }
        return None

    # =========================================================================
    # Query API
    # =========================================================================

    def get_assessments(
        self,
        kb_name: str,
        target_entry: str | None = None,
        qa_status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Query assessment entries with optional filters."""
        sql = (
            "SELECT id, title, body, metadata FROM entry "
            f"WHERE kb_name = :kb_name AND {records_only()}"
        )
        params: dict[str, Any] = {"kb_name": kb_name}

        if target_entry:
            sql += " AND json_extract(metadata, '$.target_entry') = :target_entry"
            params["target_entry"] = target_entry
        if qa_status:
            sql += " AND json_extract(metadata, '$.qa_status') = :qa_status"
            params["qa_status"] = qa_status

        sql += " ORDER BY json_extract(metadata, '$.assessed_at') DESC LIMIT :limit"
        params["limit"] = limit

        rows = self.db.execute_sql(sql, params)
        results = []
        for row in rows:
            meta = parse_metadata(row["metadata"])
            results.append(
                {
                    "id": row["id"],
                    "title": row["title"],
                    "target_entry": meta.get("target_entry", ""),
                    "target_kb": meta.get("target_kb", ""),
                    "qa_status": meta.get("qa_status", "pass"),
                    "tier": meta.get("tier", 1),
                    "issues_found": meta.get("issues_found", 0),
                    "assessed_at": meta.get("assessed_at", ""),
                }
            )
        return results

    def get_unassessed(self, kb_name: str) -> list[dict[str, Any]]:
        """Get entries that have no assessment."""
        rows = self.db.execute_sql(
            "SELECT e.id, e.entry_type, e.title FROM entry e "
            f"WHERE e.kb_name = :kb_name AND {content_only('e')} "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM entry a WHERE a.kb_name = :kb_name2 "
            f"  AND {records_only('a')} "
            "  AND json_extract(a.metadata, '$.target_entry') = e.id"
            ")",
            {"kb_name": kb_name, "kb_name2": kb_name},
        )
        return [
            {"id": row["id"], "entry_type": row["entry_type"], "title": row["title"]}
            for row in rows
        ]

    def get_coverage(self, kb_name: str) -> dict[str, Any]:
        """Get assessment coverage stats for a KB."""
        # Total non-assessment entries
        total_rows = self.db.execute_sql(
            f"SELECT COUNT(*) as cnt FROM entry WHERE kb_name = :kb_name AND {content_only()}",
            {"kb_name": kb_name},
        )
        total = total_rows[0]["cnt"] if total_rows else 0

        # Entries with at least one assessment
        assessed_rows = self.db.execute_sql(
            "SELECT COUNT(DISTINCT json_extract(metadata, '$.target_entry')) as cnt "
            f"FROM entry WHERE kb_name = :kb_name AND {records_only()}",
            {"kb_name": kb_name},
        )
        assessed = assessed_rows[0]["cnt"] if assessed_rows else 0

        unassessed = total - assessed

        # Status counts from latest assessments
        by_status: dict[str, int] = {}
        rows = self.db.execute_sql(
            "SELECT json_extract(metadata, '$.qa_status') as qs, COUNT(*) as cnt "
            f"FROM entry WHERE kb_name = :kb_name AND {records_only()} "
            "GROUP BY qs",
            {"kb_name": kb_name},
        )
        for row in rows:
            status = row["qs"] or "pass"
            by_status[status] = row["cnt"]

        coverage_pct = round((assessed / total * 100), 1) if total > 0 else 0.0

        return {
            "total": total,
            "assessed": assessed,
            "unassessed": unassessed,
            "coverage_pct": coverage_pct,
            "by_status": by_status,
        }

    # =========================================================================
    # Bulk SQL checks
    # =========================================================================

    def _check_missing_titles(
        self, issues: list[dict[str, Any]], kb_name: str | None = None
    ) -> None:
        # The decision is Python's, so the whole-KB run and the single-entry
        # run share one predicate: SQL's TRIM takes an explicit character set
        # and would disagree with `str.strip()` on other Unicode whitespace
        # (#2192).
        sql = f"SELECT id, kb_name, entry_type, title FROM entry WHERE {content_only()}"
        params: dict[str, Any] = {}
        if kb_name:
            sql += " AND kb_name = :kb_name"
            params["kb_name"] = kb_name

        for row in self.db.execute_sql(sql, params):
            if not _is_blank_title(row["title"]):
                continue
            issues.append(
                {
                    "entry_id": row["id"],
                    "kb_name": row["kb_name"],
                    "rule": "missing_title",
                    "severity": "error",
                    "field": "title",
                    "message": f"Entry '{row['id']}' has no title",
                }
            )

    def _check_empty_bodies(self, issues: list[dict[str, Any]], kb_name: str | None = None) -> None:
        sql = (
            "SELECT id, kb_name, entry_type, title FROM entry "
            "WHERE (body IS NULL OR body = '') "
            f"AND entry_type NOT IN ('collection', 'relationship') AND {content_only()}"
        )
        params: dict[str, Any] = {}
        if kb_name:
            sql += " AND kb_name = :kb_name"
            params["kb_name"] = kb_name

        for row in self.db.execute_sql(sql, params):
            issues.append(
                {
                    "entry_id": row["id"],
                    "kb_name": row["kb_name"],
                    "rule": "empty_body",
                    "severity": "warning",
                    "field": "body",
                    "message": f"Entry '{row['id']}' ({row['entry_type']}) has no body",
                }
            )

    def _check_events_missing_dates(
        self, issues: list[dict[str, Any]], kb_name: str | None = None
    ) -> None:
        sql = (
            "SELECT id, kb_name, title FROM entry "
            "WHERE entry_type = 'event' AND (date IS NULL OR date = '')"
        )
        params: dict[str, Any] = {}
        if kb_name:
            sql += " AND kb_name = :kb_name"
            params["kb_name"] = kb_name

        for row in self.db.execute_sql(sql, params):
            issues.append(
                {
                    "entry_id": row["id"],
                    "kb_name": row["kb_name"],
                    "rule": "event_missing_date",
                    "severity": "error",
                    "field": "date",
                    "message": f"Event '{row['id']}' has no date",
                }
            )

    def _check_invalid_dates(
        self, issues: list[dict[str, Any]], kb_name: str | None = None
    ) -> None:
        sql = (
            "SELECT id, kb_name, entry_type, date FROM entry "
            f"WHERE date IS NOT NULL AND date != '' AND {content_only()}"
        )
        params: dict[str, Any] = {}
        if kb_name:
            sql += " AND kb_name = :kb_name"
            params["kb_name"] = kb_name

        for row in self.db.execute_sql(sql, params):
            if not validate_date(row["date"]):
                issues.append(
                    {
                        "entry_id": row["id"],
                        "kb_name": row["kb_name"],
                        "rule": "invalid_date",
                        "severity": "error",
                        "field": "date",
                        "message": f"Entry '{row['id']}' has invalid date: '{row['date']}'",
                    }
                )

    def _check_importance_range(
        self, issues: list[dict[str, Any]], kb_name: str | None = None
    ) -> None:
        sql = (
            "SELECT id, kb_name, entry_type, importance, file_path FROM entry "
            f"WHERE importance IS NOT NULL AND {content_only()}"
        )
        params: dict[str, Any] = {}
        if kb_name:
            sql += " AND kb_name = :kb_name"
            params["kb_name"] = kb_name

        roots: dict[str, Any] = {}
        for row in self.db.execute_sql(sql, params):
            if issue := self._importance_range_issue(row, roots):
                issues.append(issue)

    def _importance_range_issue(
        self, row: dict[str, Any], roots: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """The `importance_range` finding for an index row, or None.

        The file's value, not the index column: the column holds the legacy
        reading of a refused value (7.5 -> 7) and never fires (#1761). The
        column still judges a row with no readable file.
        """
        refused = row_importance_warning(self.db, row["kb_name"], row.get("file_path"), roots)
        if refused is not None:
            message = f"Entry '{row['id']}': {refused}"
        elif not validate_importance(row["importance"]):
            message = f"Entry '{row['id']}' has importance {row['importance']} (must be 1-10)"
        else:
            return None
        return {
            "entry_id": row["id"],
            "kb_name": row["kb_name"],
            "rule": "importance_range",
            "severity": "warning",
            "field": "importance",
            "message": message,
        }

    @staticmethod
    def _check_asset_embeds(
        issues: list[dict[str, Any]], kb_name: str, entry: Entry, file_path: Path, files: KBFiles
    ) -> None:
        from ..storage.index import asset_embeds

        for target in dict.fromkeys(asset_embeds(entry.body or "")):
            path = Path(target)
            try:
                folder = file_path.parent.relative_to(files.root)
                candidates = dict.fromkeys((folder / path, path))
                windows = PureWindowsPath(target)
                if windows.anchor or ".." in windows.parts:
                    raise KBFileOutsideRootError()
                if any(files.asset_exists(candidate) for candidate in candidates):
                    continue
            except KBFileOutsideRootError:
                rule = "asset_outside_kb"
                message = f"Asset path outside the KB: {target}"
            except (OSError, ValueError):
                rule = "missing_asset"
                message = f"Cannot check asset: {target}"
            else:
                rule = "missing_asset"
                message = "Asset not found. Searched " + ", ".join(p.as_posix() for p in candidates)
            issues.append(
                {
                    "entry_id": entry.id,
                    "kb_name": kb_name,
                    "rule": rule,
                    "severity": "warning",
                    "field": "links",
                    "message": message,
                }
            )

    def _check_broken_links(
        self,
        issues: list[dict[str, Any]],
        kb_name: str | None = None,
        *,
        readable_kbs: set[str] | None,
    ) -> None:
        # A target the caller cannot read joins to nothing, so it is
        # reported exactly as a missing one (P-R5).
        params: dict[str, Any] = {}
        scope = kb_names_clause("e.kb_name", readable_kbs, params)
        sql = (
            "SELECT l.source_id, l.source_kb, l.target_id, l.target_kb, l.relation "
            "FROM link l LEFT JOIN entry e ON l.target_id = e.id AND l.target_kb = e.kb_name "
            "AND COALESCE(l.target_resolved, 1) = 1 "
            + (f"AND {scope} " if scope else "")
            + "WHERE e.id IS NULL"
        )
        if kb_name:
            sql += " AND l.source_kb = :kb_name"
            params["kb_name"] = kb_name

        for row in self.db.execute_sql(sql, params):
            issues.append(
                {
                    "entry_id": row["source_id"],
                    "kb_name": row["source_kb"],
                    "rule": "broken_link",
                    # Wiki-style "wanted pages" — targets that don't exist
                    # yet are an expected state in a growing KB, not data
                    # corruption. Surface them as warnings so `pyrite qa
                    # validate` (which exits 1 only on errors) doesn't
                    # treat intentional forward references as failures.
                    "severity": "warning",
                    "field": "links",
                    "message": (
                        f"Entry '{row['source_id']}' links to non-existent "
                        f"'{row['target_id']}' in '{row['target_kb']}' ({row['relation']})"
                    ),
                }
            )

    def _check_task_references(
        self,
        issues: list[dict[str, Any]],
        kb_name: str,
        *,
        readable_kbs: set[str] | None,
    ) -> None:
        """Check a task's ``dependencies`` and deliverable references (#935).

        The deliverable is ``produces`` or ``deliverable`` in the task's
        fields, a string or a list. A reference is a bare id in the task's KB
        or ``kb:id``, resolved like a wikilink: the readable KB with that full
        name, then the readable KB with that shortname (P-R5). A reference
        that does not resolve is an ``error``. A deliverable that resolves to
        an entry which is not itself a task, while the task is still open, is
        a ``warning``: the work may be done. A task that names itself as its
        deliverable is ignored.
        """
        rows = self.db.execute_sql(
            "SELECT id, status, metadata FROM entry "
            "WHERE kb_name = :kb_name AND entry_type = 'task'",
            {"kb_name": kb_name},
        )

        # (task id, field, raw reference, target KB, target id, resolvable)
        refs: list[tuple[str, str, str, str, str, bool]] = []
        for row in rows:
            metadata = row["metadata"] or {}
            if isinstance(metadata, str):
                try:
                    metadata = json.loads(metadata)
                except (TypeError, ValueError):
                    metadata = {}
            if not isinstance(metadata, dict):
                metadata = {}
            status = row["status"] or metadata.get("status") or "open"
            if status != "open":
                continue
            for field in ("dependencies", "produces", "deliverable"):
                value = metadata.get(field)
                values = value if isinstance(value, list) else [value]
                for raw in values:
                    if not isinstance(raw, str) or not raw.strip():
                        continue
                    raw = raw.strip()
                    prefix, sep, rest = raw.partition(":")
                    if sep:
                        target = self.config.readable_kb_named(prefix, readable_kbs=readable_kbs)
                        if target is None:
                            target_kb, target_id, resolvable = prefix, rest, False
                        else:
                            target_kb, target_id, resolvable = target.name, rest, True
                    else:
                        target_kb, target_id, resolvable = kb_name, raw, True
                    if (
                        field in ("produces", "deliverable")
                        and target_kb == kb_name
                        and target_id == row["id"]
                    ):
                        continue
                    refs.append((row["id"], field, raw, target_kb, target_id, resolvable))

        if not refs:
            return

        # One lookup per target KB, not one per reference.
        wanted: dict[str, set[str]] = {}
        for _, _, _, target_kb, target_id, resolvable in refs:
            if resolvable:
                wanted.setdefault(target_kb, set()).add(target_id)
        existing: dict[tuple[str, str], str] = {}
        for target_kb, ids in wanted.items():
            params: dict[str, Any] = {"kb": target_kb}
            placeholders = []
            for index, target_id in enumerate(sorted(ids)):
                key = f"id_{index}"
                params[key] = target_id
                placeholders.append(f":{key}")
            for row in self.db.execute_sql(
                "SELECT id, entry_type FROM entry "
                f"WHERE kb_name = :kb AND id IN ({', '.join(placeholders)})",
                params,
            ):
                existing[(target_kb, row["id"])] = row["entry_type"]

        for task_id, field, raw, target_kb, target_id, resolvable in refs:
            entry_type = existing.get((target_kb, target_id)) if resolvable else None
            if entry_type is None:
                issues.append(
                    {
                        "entry_id": task_id,
                        "kb_name": kb_name,
                        "rule": "task_references",
                        "severity": "error",
                        "field": field,
                        "message": (
                            f"Task '{task_id}' is open, but its {field} '{raw}' "
                            "resolves to no entry"
                        ),
                    }
                )
            elif field in ("produces", "deliverable") and entry_type != "task":
                issues.append(
                    {
                        "entry_id": task_id,
                        "kb_name": kb_name,
                        "rule": "task_references",
                        "severity": "warning",
                        "field": field,
                        "message": (
                            f"Task '{task_id}' is open, but its {field} '{raw}' "
                            f"already exists ({entry_type}); the work may be done"
                        ),
                    }
                )

    def _check_orphans(
        self,
        issues: list[dict[str, Any]],
        kb_name: str | None = None,
        *,
        readable_kbs: set[str] | None,
    ) -> None:
        orphans = self.db.get_orphans(kb_name=kb_name, readable_kbs=readable_kbs)
        for entry in orphans:
            if is_qa_record(entry.get("entry_type")):
                continue
            issues.append(
                {
                    "entry_id": entry["id"],
                    "kb_name": entry["kb_name"],
                    "rule": "orphan_entry",
                    "severity": "info",
                    "field": None,
                    "message": f"Entry '{entry['id']}' has no links in either direction",
                }
            )

    # =========================================================================
    # Per-entry checks
    # =========================================================================

    def _check_entry_fields(self, entry: dict[str, Any], issues: list[dict[str, Any]]) -> None:
        """Check individual entry field validity."""
        entry_id = entry["id"]
        kb_name = entry["kb_name"]
        entry_type = entry.get("entry_type", "")

        # Missing title
        if _is_blank_title(entry.get("title")):
            issues.append(
                {
                    "entry_id": entry_id,
                    "kb_name": kb_name,
                    "rule": "missing_title",
                    "severity": "error",
                    "field": "title",
                    "message": f"Entry '{entry_id}' has no title",
                }
            )

        # Empty body (skip collections and relationships)
        if entry_type not in ("collection", "relationship") and not entry.get("body"):
            issues.append(
                {
                    "entry_id": entry_id,
                    "kb_name": kb_name,
                    "rule": "empty_body",
                    "severity": "warning",
                    "field": "body",
                    "message": f"Entry '{entry_id}' ({entry_type}) has no body",
                }
            )

        # Event missing date
        if entry_type == "event" and not entry.get("date"):
            issues.append(
                {
                    "entry_id": entry_id,
                    "kb_name": kb_name,
                    "rule": "event_missing_date",
                    "severity": "error",
                    "field": "date",
                    "message": f"Event '{entry_id}' has no date",
                }
            )

        # Invalid date
        date_val = entry.get("date")
        if date_val and not validate_date(str(date_val)):
            issues.append(
                {
                    "entry_id": entry_id,
                    "kb_name": kb_name,
                    "rule": "invalid_date",
                    "severity": "error",
                    "field": "date",
                    "message": f"Entry '{entry_id}' has invalid date: '{date_val}'",
                }
            )

        # Importance range
        importance = entry.get("importance")
        if importance is not None and not validate_importance(importance):
            issues.append(
                {
                    "entry_id": entry_id,
                    "kb_name": kb_name,
                    "rule": "importance_range",
                    "severity": "warning",
                    "field": "importance",
                    "message": f"Entry '{entry_id}' has importance {importance} (must be 1-10)",
                }
            )

    def _check_entry_links(
        self,
        entry_id: str,
        kb_name: str,
        issues: list[dict[str, Any]],
        *,
        readable_kbs: set[str] | None,
    ) -> None:
        """Check links from a single entry for broken targets.

        An unreadable target comes back with a null title, like a missing
        one, so both are reported the same way (P-R5).
        """
        outlinks = self.db.get_outlinks(entry_id, kb_name, readable_kbs=readable_kbs)
        for link in outlinks:
            if link.get("title") is None:
                # LEFT JOIN returned NULL title = target doesn't exist.
                # Treated as wiki-style wanted page — see _check_broken_links.
                issues.append(
                    {
                        "entry_id": entry_id,
                        "kb_name": kb_name,
                        "rule": "broken_link",
                        "severity": "warning",
                        "field": "links",
                        "message": (
                            f"Entry '{entry_id}' links to non-existent "
                            f"'{link['id']}' in '{link['kb_name']}' ({link.get('relation', 'related_to')})"
                        ),
                    }
                )

    def _check_schema_validation(
        self,
        entry: dict[str, Any],
        issues: list[dict[str, Any]],
        source: dict[str, Any] | None = None,
    ) -> None:
        """Run KBSchema.validate_entry() on a single entry.

        ``source`` is the entry file's own frontmatter (see `_validation_fields`).
        """
        kb_name = entry["kb_name"]
        kb_config = self.config.get_kb(kb_name)
        if not kb_config:
            return

        if not kb_config.kb_yaml_present:
            return

        schema = kb_config.kb_schema
        entry_type = entry.get("entry_type", "")

        fields, schema_version, version_problem = _validation_fields(entry, source)
        if version_problem:
            issues.append(_schema_version_issue(entry["id"], kb_name, version_problem))

        result = schema.validate_entry(
            entry_type,
            fields,
            context={
                "kb_type": kb_config.kb_type,
                "_schema_version": schema_version,
                "kb_path": str(kb_config.path),
            },
        )

        for err in result.get("errors", []):
            issues.append(_schema_violation_issue(entry["id"], kb_name, "error", err))

        for warn in result.get("warnings", []):
            issues.append(_schema_violation_issue(entry["id"], kb_name, "warning", warn))

    # =========================================================================
    # Reserved-key pass (reads the files)
    # =========================================================================

    def _check_unmodellable_frontmatter(
        self, issues: list[dict[str, Any]], kb_name: str, *, entry_id: str | None = None
    ) -> None:
        """One issue per file whose frontmatter ``apply()`` cannot model (a
        tagged, complex or duplicate key), with the line and the reason: the
        same walk ``index health`` reports (``storage.index.unmodellable_files``),
        on every file of the KB or on ``entry_id``'s file alone. A warning,
        as it is to ``index health``: the file reads; no write reaches it.

        For one id the cost is what the index allows, as for a read by id:
        the file the index holds for it, else only the files the index may
        have missed (``kb_service.files_the_index_may_miss``: no row, or a
        changed stat; at most ``MISS_SCAN_MAX_FILES``, newest first). A file
        no lookup can read (a duplicate key) never has a row, so it is among
        them, and is listed under its stem as the KB walk lists it."""
        from ..storage.index import unmodellable_files
        from ..storage.repository import KBRepository
        from .kb_service import files_the_index_may_miss

        def named(row: dict[str, Any]) -> str:
            """The name an issue goes under: a file with no readable id is
            asked for by its stem here (``index health`` gives it no id)."""
            return row["id"] or Path(row["path"]).stem

        kb_config = self.config.get_kb(kb_name)
        if kb_config is None:
            return
        if entry_id is None:
            rows = unmodellable_files(kb_config)
        else:
            row = self.db.get_entry(entry_id, kb_name)
            indexed = row.get("file_path") if row else None
            if indexed:
                rows = unmodellable_files(kb_config, [Path(indexed)])
            else:
                repo = KBRepository(kb_config)
                may_miss = sorted(files_the_index_may_miss(self.db, repo))
                rows = [r for r in unmodellable_files(kb_config, may_miss) if named(r) == entry_id]
        for row in rows:
            issues.append(
                {
                    "entry_id": named(row),
                    "kb_name": kb_name,
                    "rule": "frontmatter_unmodellable",
                    "severity": "warning",
                    "field": "frontmatter",
                    # As the caller may see it: absolute for the local
                    # process, as before; inside its KB for a network caller
                    # (the walk never reached here before).
                    "path": location_for_caller(kb_config.path, row["path"]) or "",
                    "line": row["line"],
                    "message": (
                        f"frontmatter Pyrite cannot model at line {row['line']}: "
                        f"{row['reason']}. No update reaches this file; fix the key by hand."
                    ),
                }
            )

    @staticmethod
    def _check_double_spellings(
        issues: list[dict[str, Any]], kb_name: str, entry: Any, shown: Any
    ) -> None:
        """One issue per field the file spells twice (`k:` and `metadata.k`,
        or a field and its alias): the reader believes the top-level spelling
        and no update reaches the field until one spelling is removed
        (Andon #994, decision A: `metadata.k` is a second spelling of `k`)."""
        from ..schema.field_aliases import double_spellings

        source = getattr(entry, "_source_frontmatter", None)
        if not isinstance(source, dict):
            return
        for field_name, paths in double_spellings(source, type(entry), entry.entry_type).items():
            spelled = ", ".join("`" + ".".join(p) + "`" for p in paths)
            issues.append(
                {
                    "entry_id": entry.id,
                    "kb_name": kb_name,
                    "rule": "field_spelled_twice",
                    "severity": "warning",
                    "field": field_name,
                    "path": str(shown),
                    "message": (
                        f"Entry '{entry.id}' spells '{field_name}' twice ({spelled}); the "
                        "top-level spelling is read and no update reaches the field. "
                        "Remove one spelling by hand."
                    ),
                }
            )

    def _check_file_values(
        self, issues: list[dict[str, Any]], kb_name: str, *, entry_id: str | None = None
    ) -> dict[str, dict[str, Any]]:
        """Checks that need the file's own values, not the index's reading.

        Loads each file once (one entry with ``entry_id``) and runs the
        reserved-key check (#557) and the task-priority check (#554) on it.
        Returns each loaded entry's own frontmatter by id, for the schema
        pass to read typed attributes as the file wrote them.
        """

        from ..storage.repository import KBRepository
        from ..utils.frontmatter import leaked_frontmatter_line

        sources: dict[str, dict[str, Any]] = {}
        kb_config = self.config.get_kb(kb_name)
        if kb_config is None:
            return sources
        repo = KBRepository(kb_config)
        files = KBFiles(kb_config.path)
        if entry_id is None:
            entries = repo.list_entries()
        else:
            row = self.db.get_entry(entry_id, kb_name)
            path = row.get("file_path") if row else None
            # The KB's own probe: a link out is there, and refused by the
            # load below, whatever it points at.
            if not path or not files.present(path):
                return sources
            try:
                entries = [(repo.load_entry_from_file(Path(path)), Path(path))]
            except Exception as exc:
                # The file-value checks cannot run on a file that will not
                # load: say so, rather than return as if they found nothing
                # (#795).
                logger.debug("file-value checks: cannot load %s", path, exc_info=True)
                issues.append(
                    {
                        "entry_id": entry_id,
                        "kb_name": kb_name,
                        "rule": "file_unloadable",
                        "severity": "error",
                        "field": "file",
                        "message": (
                            f"Entry '{entry_id}': its file could not be loaded, so the "
                            f"checks that read it did not run: {public_text(exc, log=logger)}"
                        ),
                    }
                )
                return sources

        for entry, file_path in entries:
            self._check_asset_embeds(issues, kb_name, entry, file_path, files)
            shown = _shown(kb_config.path, file_path)
            self._check_reserved_key_collisions(issues, kb_name, entry, shown)
            self._check_task_priority(issues, kb_name, entry, shown)
            self._check_task_park(issues, kb_name, entry, shown)
            self._check_number_as_text(issues, kb_name, kb_config, entry, file_path, shown)
            self._check_double_spellings(issues, kb_name, entry, shown)
            if problem := lifecycle_validation_error(entry.lifecycle):
                issues.append(
                    {
                        **problem,
                        "entry_id": entry.id,
                        "kb_name": kb_name,
                        # QA groups findings by issue category; writes name
                        # the failed constraint (enum). Both identify the
                        # same field for callers filtering across surfaces.
                        "rule": "invalid_lifecycle",
                        "severity": "error",
                        "message": f"{shown}: {problem['message']}",
                    }
                )
            if entry._source_frontmatter is not None:
                if warning := metadata_shape_warning(entry._source_frontmatter.get("metadata")):
                    issues.append(
                        {
                            **warning,
                            "entry_id": entry.id,
                            "kb_name": kb_name,
                            "message": f"{shown}: {warning['message']}",
                        }
                    )
                leaked = leaked_frontmatter_line(entry._source_frontmatter, entry.body or "")
                if leaked is not None:
                    key, line = leaked
                    issues.append(
                        {
                            "entry_id": entry.id,
                            "kb_name": kb_name,
                            "rule": "frontmatter_line_in_body",
                            "severity": "warning",
                            "field": key,
                            "message": (
                                f"Entry '{entry.id}' body starts with {line!r}, "
                                "which repeats a frontmatter field; inspect the file "
                                "for a migrated frontmatter leak."
                            ),
                        }
                    )
                sources[entry.id] = entry._source_frontmatter
        if entry_id is None:
            # The single-entry path looks up the file through the index, which
            # never holds a row for a file that cannot load; only the KB-wide
            # pass reads every file and can see it.
            self._check_non_string_titles(issues, kb_name, repo, kb_config)
        return sources

    def _check_schema_retypes_core_fields(self, issues: list[dict[str, Any]], kb_name: str) -> None:
        """Report, once, a kb.yaml that retypes a core type's typed field.

        A task's `priority` is an integer from 1 to 10 in Pyrite's model; a
        kb.yaml declaring it a select of words (#554) contradicts that, and
        every task then gets either a schema finding or a task_priority one.
        Naming the kb.yaml and the field says where to fix it.
        """
        kb_config = self.config.get_kb(kb_name)
        if not kb_config or not kb_config.kb_yaml_present:
            return
        self._check_ignored_declarations(issues, kb_name, kb_config)
        for type_name, field_name, expected in _CORE_TYPED_FIELDS:
            type_schema = kb_config.kb_schema.types.get(type_name)
            field_schema = type_schema.fields.get(field_name) if type_schema else None
            if field_schema is None or _keeps_integer_type(field_schema):
                continue
            declared = field_schema.field_type
            if field_schema.options:
                declared += f" of {', '.join(str(o) for o in field_schema.options)}"
            issues.append(
                {
                    "entry_id": "",
                    "kb_name": kb_name,
                    "rule": "schema_retypes_core_field",
                    "severity": "error",
                    "field": field_name,
                    "message": (
                        f"{kb_config.kb_yaml_path.name}: types.{type_name}.fields."
                        f"{field_name} is declared {declared}, but a {type_name}'s "
                        f"{field_name} is {expected} in Pyrite's model. Remove the "
                        f"field from kb.yaml or declare it a number."
                    ),
                }
            )

    def _check_ignored_declarations(
        self, issues: list[dict[str, Any]], kb_name: str, kb_config: Any
    ) -> None:
        """Report any declarations in kb.yaml that Pyrite does not honour because they use reserved names."""
        schema = kb_config.kb_schema if kb_config else None
        if schema is None or not getattr(schema, "ignored_declarations", None):
            return
        for decl in schema.ignored_declarations:
            issues.append(
                {
                    "entry_id": "",
                    "kb_name": kb_name,
                    "rule": "ignored_declaration",
                    "severity": "error",
                    "field": decl["field"],
                    "message": decl["reason"],
                }
            )

    @staticmethod
    def _check_task_priority(
        issues: list[dict[str, Any]], kb_name: str, entry: Any, shown: Any
    ) -> None:
        """Report a task whose file ``priority`` is not an integer from 1 to 10.

        The task model reads a word (`medium`) or any other non-integer as a
        number so that one bad value cannot fail a listing (#554); the index
        then holds that number, so only the file shows what was written.
        """
        from ..models.task import task_priority_problem

        if entry.entry_type != "task":
            return
        source = entry._source_frontmatter or {}
        if "priority" not in source:
            return
        value = source["priority"]
        problem = task_priority_problem(value)
        if problem is None:
            return
        issues.append(
            {
                "entry_id": entry.id,
                "kb_name": kb_name,
                "rule": "task_priority",
                "severity": "error",
                "field": "priority",
                "message": (
                    f"{shown}: task priority {value!r} {problem}; a task's priority "
                    f"is an integer from 1 to 10 (higher is more urgent). Pyrite "
                    f"reads it as {getattr(entry, 'priority', '')}."
                ),
            }
        )

    @staticmethod
    def _check_task_park(
        issues: list[dict[str, Any]], kb_name: str, entry: Any, shown: Any
    ) -> None:
        """Report a task park the views read conservatively (#1688), from the
        file's own values; nothing is rewritten.

        - a ``park_kind`` other than ``person`` or ``external``: read as
          ``person``, so the task never returns to agents by date;
        - a ``retest_after`` that names no date: the task stays parked;
        - a ``retest_after`` with no ``parked_awaiting``: parked until the
          date, but nothing says why.
        """
        from ..models.task_queue import PARK_KINDS, is_parked, park_fields, retest_date

        if entry.entry_type != "task":
            return
        # Top level, else under `metadata:`, as the views read it.
        source = park_fields(entry._source_frontmatter or {})

        def finding(field: str, message: str) -> None:
            issues.append(
                {
                    "entry_id": entry.id,
                    "kb_name": kb_name,
                    "rule": "task_park",
                    "severity": "warning",
                    "field": field,
                    "message": f"{shown}: {message}",
                }
            )

        kind = source.get("park_kind")
        if kind not in (None, "") and str(kind).strip().lower() not in PARK_KINDS:
            finding(
                "park_kind",
                f"park_kind {kind!r} is not one of {', '.join(PARK_KINDS)}; Pyrite reads "
                "it as person, so the task never returns to agents by date.",
            )
        retest = source.get("retest_after")
        if retest in (None, "") or (isinstance(retest, str) and not retest.strip()):
            return
        if retest_date(retest) is None:
            finding(
                "retest_after",
                f"retest_after {retest!r} is not a date (YYYY-MM-DD); the task stays "
                "parked until it is unparked.",
            )
        if not is_parked(source.get("parked_awaiting")):
            finding(
                "parked_awaiting",
                "retest_after is set but parked_awaiting is not; the task is parked "
                "until that date with no reason given (`pyrite task park` sets both).",
            )

    def _check_number_as_text(
        self,
        issues: list[dict[str, Any]],
        kb_name: str,
        kb_config: Any,
        entry: Any,
        file_path: Path,
        shown: Any,
    ) -> None:
        """Report a field the type declares a number whose file value is text.

        The message says what Pyrite reads it as, taken from the reader
        itself (`IndexManager.read_fields`, the single read every surface
        uses), never from a description of the rule: a kb.yaml number's
        ``"7"`` reads 7 and ``"007"`` reads as text, but a task's ``"007"``
        reads 7, because a task's priority is the model's integer
        (`coerce_task_priority`). A read's field is the file's own value
        (#2376), so the reading is taken from its `derived` (#2402), the
        value lists, search and sorting use. Text that is no number at all
        (``high``) is the schema pass's ``field_number`` and the
        task-priority check's, not reported twice here.
        """
        from ..exceptions import KBConfigInvalidError

        source = entry._source_frontmatter or {}
        try:
            declared = kb_config.kb_schema.type_fields(entry.entry_type)
        except KBConfigInvalidError:
            return
        texts = {}
        for name, field_schema in declared.items():
            value = source.get(name)
            if field_schema.field_type != "number" or not isinstance(value, str):
                continue
            try:
                float(value)
            except ValueError:
                continue
            texts[name] = value
        if not texts:
            return
        from ..schema.field_aliases import DERIVED_KEY
        from ..storage.index import IndexManager

        read = IndexManager(self.db, self.config).read_fields(
            entry, kb_name, file_path, content_hash="", row=None
        )
        derived = read.get(DERIVED_KEY) or {}
        for name, value in texts.items():
            # A reading that differs from the file's value is under `derived`;
            # a key with none there reads as the file's value.
            got = derived.get(name, read.get(name))
            reading = (
                f"Pyrite reads it as the number {got} (a read shows it under `derived`), "
                f"and lists, search and sorting use {got}"
                if isinstance(got, int | float) and not isinstance(got, bool)
                else "Pyrite reads it as that text"
            )
            issues.append(
                {
                    "entry_id": entry.id,
                    "kb_name": kb_name,
                    "rule": "number_as_text",
                    "severity": "warning",
                    "field": name,
                    "message": (
                        f"{shown}: {name} is the text {value!r} in a field declared a "
                        f"number; {reading}. Write it as a plain number to keep one form."
                    ),
                }
            )

    @staticmethod
    def _check_non_string_titles(
        issues: list[dict[str, Any]], kb_name: str, repo: Any, kb_config: Any
    ) -> None:
        """Report a file whose ``title`` is a list, a mapping or NaN (#711).

        The loader refuses such a title before an id can be derived, so the
        entry pass above never sees these files: this reads each file's own
        frontmatter directly. A scalar title (``title: 2024``) is stringified
        at load (#704) and is not reported here. The path in the message is the
        handle to use: no index row exists for such a file.
        """
        from ..storage.repository import _is_regular_file, _text_of
        from ..utils.frontmatter import Frontmatter, split_frontmatter
        from ..utils.yaml import load_yaml

        for file_path in repo.list_files():
            if not _is_regular_file(file_path):
                continue  # a FIFO would block the read (#972; the dev-to-arch merge, #1026)
            try:
                # Only inside the KB, one name: what QA reports may quote it.
                text = _text_of(repo._read_inside(file_path))
            except (OSError, UnicodeDecodeError, KBFileOutsideRootError):
                continue
            split = split_frontmatter(text)
            if not isinstance(split, Frontmatter):
                continue
            try:
                fm = load_yaml(split.text)
            except Exception:  # noqa: BLE001 - every way a document fails to load
                # Frontmatter that will not parse or construct (`title: [a, b`,
                # a `2024-02-30:` key, `!!float abc`, 800 nested brackets) has
                # no title to judge, and the reader's malformed-file row already
                # reports it (#760). `load_yaml` turns a YAML error into a
                # `FrontmatterError`, but a constructor failure is a
                # `ValueError`, a `TypeError` or a `RecursionError`; left
                # unhandled any of them aborts the whole KB-wide pass over one
                # bad file, so the rest of the KB goes unreported (#1026).
                logger.debug("non-string title check: skipping %s", file_path, exc_info=True)
                continue
            if not isinstance(fm, dict) or "title" not in fm:
                continue
            title = fm["title"]
            if isinstance(title, (list, tuple, dict)):
                kind = "a mapping" if isinstance(title, dict) else "a list"
            elif isinstance(title, float) and title != title:
                kind = "NaN"
            else:
                continue
            shown = _shown(kb_config.path, file_path)
            issues.append(
                {
                    "entry_id": "",
                    "kb_name": kb_name,
                    "rule": "non_string_title",
                    "severity": "error",
                    "field": "title",
                    "message": (
                        f"{shown}: title is {kind}, not a string; pyrite "
                        f"cannot index it. Quote it as a single line (#711)."
                    ),
                }
            )

    @staticmethod
    def _check_reserved_key_collisions(
        issues: list[dict[str, Any]], kb_name: str, entry: Any, shown: Any
    ) -> None:
        """Report a file that uses a Pyrite-reserved key for a field of its own.

        `provenance`, `sources`, `importance`... are read into Pyrite's own
        model. A file whose value under one of those names does not fit that
        model (`provenance: {source: ..}`, `importance: high`) is kept as it
        is on every update (#557), but Pyrite reads it wrongly: the index,
        search and the API see Pyrite's reading, not the file's. The rule
        names the file and the key so the KB can rename it. A value Pyrite
        only normalizes, losing nothing (`links: [a, b]`, `tags: Foo`), is
        not reported.

        Reads files, not the index: the index keeps only Pyrite's reading.
        """
        from ..schema.reserved import RESERVED_FIELD_NAMES

        kept = entry.unrepresented_frontmatter()
        if not kept:
            return
        emitted = entry.to_frontmatter()
        for key, value in kept.items():
            if key not in RESERVED_FIELD_NAMES:
                continue
            if key == "importance" and not isinstance(value, (dict, list, tuple, set)):
                # A scalar importance has its own rule, `importance_range`
                # (#1761); a mapping or list is a key used for something
                # else, and keeps the rename advice.
                continue
            # A key the model leaves out at its default (`lifecycle:
            # active`) is read, not lost: fall back to the attribute.
            read_as = emitted[key] if key in emitted else getattr(entry, key, None)
            lost = _leaves(value) - _leaves(read_as)
            if not lost:
                continue
            issues.append(
                {
                    "entry_id": entry.id,
                    "kb_name": kb_name,
                    "rule": "reserved_key_collision",
                    "severity": "warning",
                    "field": key,
                    "message": (
                        f"{shown}: '{key}' is a key Pyrite reserves, and this "
                        f"file's value does not fit it (Pyrite cannot read "
                        f"{', '.join(sorted(lost)[:3])}). Updates keep the "
                        f"file's value, but search and the API see Pyrite's "
                        f"reading. Rename the key (for example "
                        f"'{entry.entry_type}_{key.lstrip('_')}')."
                    ),
                }
            )

    # =========================================================================
    # Schema pass (all entries)
    # =========================================================================

    def _check_schema_all(
        self,
        issues: list[dict[str, Any]],
        kb_name: str,
        sources: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """Run schema validation on all entries in a KB (only if kb.yaml exists).

        ``sources`` maps an entry id to its file's own frontmatter (see
        `_validation_fields`).
        """
        sources = sources or {}
        kb_config = self.config.get_kb(kb_name)
        if not kb_config:
            return

        if not kb_config.kb_yaml_present:
            return

        schema = kb_config.kb_schema

        rows = self.db.execute_sql(
            "SELECT id, kb_name, entry_type, title, date, importance, status, metadata "
            f"FROM entry WHERE kb_name = :kb_name AND {content_only()}",
            {"kb_name": kb_name},
        )

        for row in rows:
            entry = dict(row)
            entry_type = entry.get("entry_type", "")
            fields, schema_version, version_problem = _validation_fields(
                entry, sources.get(entry["id"])
            )
            if version_problem:
                issues.append(_schema_version_issue(entry["id"], kb_name, version_problem))

            result = schema.validate_entry(
                entry_type,
                fields,
                context={"kb_type": kb_config.kb_type, "_schema_version": schema_version},
            )

            for err in result.get("errors", []):
                issues.append(_schema_violation_issue(entry["id"], kb_name, "error", err))

            for warn in result.get("warnings", []):
                issues.append(_schema_violation_issue(entry["id"], kb_name, "warning", warn))

    # =========================================================================
    # Rubric evaluation
    # =========================================================================

    def _get_rubric_items(self, entry_type: str, kb_name: str) -> list[str | dict[str, Any]]:
        """Collect rubric items applicable to an entry type.

        Merges system-level rubric, type-level rubric (from CORE_TYPE_METADATA
        or KB overrides), and KB-level rubric from kb.yaml.

        Items can be plain strings (judgment-only or legacy regex-matched) or
        dicts with {text, checker, params} or {text, covered_by}.
        Deduplication keys on text content. A later layer's dict replaces the
        earlier item with the same text, so a type or kb.yaml can retire a
        system item with ``{text, covered_by: "<reason>"}``.
        """
        items: list[str | dict[str, Any]] = []
        seen: dict[str, int] = {}  # text -> index in items list

        def _text_key(item: str | dict[str, Any]) -> str:
            if isinstance(item, dict):
                return item.get("text", "")
            return item

        def _add_item(item: str | dict[str, Any]) -> None:
            key = _text_key(item)
            if not key:
                return
            if key in seen:
                # A later dict replaces the earlier item with the same text
                if isinstance(item, dict):
                    items[seen[key]] = item
                return
            seen[key] = len(items)
            items.append(item)

        # System-level rubric (always applies)
        for item in SYSTEM_INTENT.get("evaluation_rubric", []):
            _add_item(item)

        # Type-level rubric (resolved through 4-layer precedence)
        kb_config = self.config.get_kb(kb_name)
        kb_schema = kb_config.kb_schema if kb_config else None
        type_meta = resolve_type_metadata(entry_type, kb_schema)
        for item in type_meta.get("evaluation_rubric", []):
            _add_item(item)

        # KB-level rubric from kb.yaml
        if kb_schema:
            for item in kb_schema.evaluation_rubric:
                _add_item(item)

        return items

    def _check_named_rubric_all(self, issues: list[dict[str, Any]], kb_name: str) -> None:
        """Run the single-entry deterministic rubric without repeating SQL findings."""
        by_entry: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for issue in issues:
            key = (issue.get("entry_id", ""), issue.get("kb_name", ""))
            by_entry.setdefault(key, []).append(issue)
        rows = self.db.execute_sql(
            f"SELECT * FROM entry WHERE kb_name = :kb_name AND {content_only()} ORDER BY id",
            {"kb_name": kb_name},
        )
        for row in rows:
            findings: list[dict[str, Any]] = []
            self._check_rubric_evaluation(row, findings)
            existing = by_entry.setdefault((row["id"], row["kb_name"]), [])
            for finding in findings:
                comparable = {k: v for k, v in finding.items() if k != "rubric_action"}
                if not any(
                    comparable == {k: v for k, v in old.items() if k != "rubric_action"}
                    for old in existing
                ):
                    issues.append(finding)
                    existing.append(finding)

    def _check_rubric_action_config(self, issues: list[dict[str, Any]], kb_name: str) -> None:
        config = self.config.get_kb(kb_name)
        schema = config.kb_schema if config else None
        if schema is None:
            return
        settings = [("rubric_action", schema.rubric_action)]
        rubrics = [("evaluation_rubric", schema.evaluation_rubric)]
        rubrics.extend(
            (f"types.{name}.evaluation_rubric", kind.evaluation_rubric)
            for name, kind in schema.types.items()
        )
        for path, items in rubrics:
            for index, item in enumerate(items):
                if isinstance(item, dict) and "action" in item:
                    settings.append((f"{path}[{index}].action", item["action"]))
        for key, value in settings:
            if not isinstance(value, str) or value not in ("warn", "fail"):
                issues.append(
                    {
                        "entry_id": "",
                        "kb_name": kb_name,
                        "rule": "config_error",
                        "severity": "error",
                        "field": key,
                        "message": f"kb.yaml {key} must be warn or fail; got {value!r}",
                    }
                )

    def _check_settled_statuses_config(self, issues: list[dict[str, Any]], kb_name: str) -> None:
        """kb.yaml ``types.<name>.settled_statuses``: a list of status names, each
        in the type's own ``status`` options when kb.yaml declares them (#934)."""
        from ..schema.core_types import valid_status_list

        config = self.config.get_kb(kb_name)
        schema = config.kb_schema if config else None
        if schema is None:
            return
        for name, kind in schema.types.items():
            raw = kind.settled_statuses
            if raw is None:
                continue
            path = f"types.{name}.settled_statuses"
            declared = valid_status_list(raw)
            if declared is None:
                issues.append(
                    {
                        "entry_id": "",
                        "kb_name": kb_name,
                        "rule": "config_error",
                        "severity": "error",
                        "field": path,
                        "message": f"kb.yaml {path} must be a list of status names; got {raw!r}",
                    }
                )
                continue
            status_field = kind.fields.get("status")
            options = [str(o) for o in (status_field.options or [])] if status_field else []
            if not options:
                continue
            known = {o.strip().lower() for o in options}
            unknown = [status for status in declared if status.strip().lower() not in known]
            if not unknown:
                continue
            # One warning for the path, not one per name: a list of thousands of
            # unknown names is one finding (#1572). The first ten are named.
            shown = ", ".join(repr(status) for status in unknown[:10])
            if len(unknown) > 10:
                shown += f" ... and {len(unknown) - 10} more"
            issues.append(
                {
                    "entry_id": "",
                    "kb_name": kb_name,
                    "rule": "config_error",
                    "severity": "warning",
                    "field": path,
                    "message": (
                        f"kb.yaml {path} names {shown}, which "
                        f"{'is' if len(unknown) == 1 else 'are'} not in the type's "
                        f"status options ({', '.join(options)})"
                    ),
                }
            )

    def _get_rubric_action(self, kb_name: str, item: dict[str, Any] | None = None) -> str:
        """Only a named item action overrides the KB's rubric_action (#1166)."""
        if item is not None and "action" in item:
            action = item["action"]
            return action if isinstance(action, str) and action in ("warn", "fail") else "fail"
        kb_config = self.config.get_kb(kb_name)
        try:
            schema = kb_config.kb_schema if kb_config else None
        except OSError:
            return "fail"  # The file checks report unreadability.
        action = schema.rubric_action if schema else "fail"
        return action if isinstance(action, str) and action in ("warn", "fail") else "fail"

    def _check_rubric_evaluation(self, entry: dict[str, Any], issues: list[dict[str, Any]]) -> None:
        """Run rubric checks on a single entry: ``entry`` is its whole index
        row (``SELECT *``), from which ``checker_entry`` builds what the
        checkers see, as a gate builds it (#1587)."""
        entry_id = entry["id"]
        kb_name = entry["kb_name"]
        entry_type = entry.get("entry_type", "")

        rubric_items = self._get_rubric_items(entry_type, kb_name)
        if not rubric_items:
            return

        from .checker_entry import checker_entry

        enriched = checker_entry(self.db, entry)

        kb_config = self.config.get_kb(kb_name)
        kb_schema = kb_config.kb_schema if kb_config else None

        # Cache named checkers once for all items
        named_checkers = get_registry().get_all_rubric_checkers()

        for item in rubric_items:
            if isinstance(item, str):
                # Plain strings are judgment-only, handled by LLM evaluation
                continue

            # Dict rubric item
            if item.get("covered_by"):
                continue

            checker_name = item.get("checker")
            if not checker_name:
                # Judgment-only dict (has text but no checker)
                logger.debug("Rubric item has no checker (judgment_only): %s", item.get("text", ""))
                continue

            fn = named_checkers.get(checker_name)
            if fn is None:
                issues.append(
                    {
                        "entry_id": entry_id,
                        "kb_name": kb_name,
                        "rule": "config_error",
                        "severity": "warning",
                        "field": "evaluation_rubric",
                        "message": f"Unknown checker '{checker_name}' in rubric for type '{entry_type}'",
                    }
                )
                continue

            params = dict(item.get("params", {}) or {})
            params["rubric_text"] = item.get("text", "")
            try:
                issue = fn(enriched, kb_schema, params)
                if issue is not None:
                    issue["rubric_action"] = self._get_rubric_action(kb_name, item)
                    issues.append(issue)
            except Exception as exc:
                # The item was not checked: report it, like an unknown checker
                # above, rather than let the entry pass it (#795).
                logger.warning("Named rubric checker '%s' failed", checker_name, exc_info=True)
                issues.append(
                    {
                        "entry_id": entry_id,
                        "kb_name": kb_name,
                        "rule": "checker_failed",
                        "severity": "warning",
                        "field": "evaluation_rubric",
                        "message": (
                            f"Rubric checker '{checker_name}' failed on this entry, so "
                            f"'{item.get('text', '')}' was not checked: "
                            f"{public_text(exc, already_logged=True)}"
                        ),
                    }
                )

    def _collect_judgment_items(self, entry_type: str, kb_name: str) -> list[str]:
        """Filter rubric items to judgment-only (no deterministic checker, not schema-covered)."""
        all_items = self._get_rubric_items(entry_type, kb_name)
        result: list[str] = []
        for item in all_items:
            if isinstance(item, str):
                result.append(item)
            elif isinstance(item, dict):
                if item.get("covered_by") or item.get("checker"):
                    continue
                text = item.get("text", "")
                if text:
                    result.append(text)
        return result

    def _evaluate_llm_rubric(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        """Run LLM rubric evaluation on a single entry. Returns list of issues.

        ``[]`` only when the model answered every judgment item and passed
        them, or the type has none. No model raises ``AINotConfiguredError``,
        an entry not in the index ``EntryNotFoundError``, and a model that did
        not answer ``EvaluationFailedError`` (#795).
        """
        if not self.llm_available:
            raise AINotConfiguredError(
                "QA tier 2 runs the model-judged rubric and no model is configured"
            )

        # Fetch entry row
        rows = self.db.execute_sql(
            "SELECT id, kb_name, entry_type, title, date, importance, body, status, metadata "
            "FROM entry WHERE id = :entry_id AND kb_name = :kb_name",
            {"entry_id": entry_id, "kb_name": kb_name},
        )
        if not rows:
            raise EntryNotFoundError(
                f"Entry '{entry_id}' is not in the index of KB '{kb_name}'; "
                "tier 2 has nothing to evaluate"
            )
        return self._evaluate_llm_rubric_row(rows[0])

    def _evaluate_llm_rubric_row(self, entry: dict[str, Any]) -> list[dict[str, Any]]:
        """The model-judged rubric for one index row (see `_evaluate_llm_rubric`)."""
        kb_name = entry["kb_name"]
        entry_type = entry.get("entry_type", "")
        judgment_items = self._collect_judgment_items(entry_type, kb_name)
        if not judgment_items:
            return []  # nothing for the model to judge: a legitimate empty

        # Get guidelines for context
        kb_config = self.config.get_kb(kb_name)
        kb_schema = kb_config.kb_schema if kb_config else None
        type_meta = resolve_type_metadata(entry_type, kb_schema)
        guidelines = type_meta.get("guidelines", "")

        try:
            return self._run_evaluator(entry, judgment_items, guidelines)
        except PyriteError:
            raise
        except Exception as exc:
            # Whatever the evaluator did not expect is still a check that did
            # not run: name it for this entry, never end the caller's run.
            logger.warning("Tier 2 evaluation of %s failed", entry["id"], exc_info=True)
            raise EvaluationFailedError(entry["id"], public_text(exc, already_logged=True)) from exc

    def _run_evaluator(
        self, entry: dict[str, Any], judgment_items: list[str], guidelines: str
    ) -> list[dict[str, Any]]:
        """Run the async evaluator from sync code, in or out of an event loop."""
        import asyncio

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                import concurrent.futures

                with concurrent.futures.ThreadPoolExecutor() as pool:
                    result = pool.submit(
                        asyncio.run,
                        self.llm_evaluator.evaluate(dict(entry), judgment_items, guidelines),
                    ).result()
                return result
            else:
                return loop.run_until_complete(
                    self.llm_evaluator.evaluate(dict(entry), judgment_items, guidelines)
                )
        except RuntimeError:
            return asyncio.run(self.llm_evaluator.evaluate(dict(entry), judgment_items, guidelines))

    def _check_llm_rubric_all(self, issues: list[dict[str, Any]], kb_name: str) -> None:
        """Tier 2 of `validate_kb`: the model-judged rubric over every entry.

        Skips QA records, as `assess_kb` does. A model finding
        is an issue as `assess_entry` records it; an entry the model did not
        answer for is an ``evaluation_failed`` error naming the reason, so
        `ci` can never pass a check that did not run (#795).
        """
        rows = self.db.execute_sql(
            "SELECT id, kb_name, entry_type, title, date, importance, body, status, metadata "
            f"FROM entry WHERE kb_name = :kb_name AND {content_only()} ORDER BY id",
            {"kb_name": kb_name},
        )
        for row in rows:
            try:
                issues.extend(self._evaluate_llm_rubric_row(row))
            # Second layer: `_evaluate_llm_rubric_row` already turns any error
            # into EvaluationFailedError; this catch keeps the run going if a
            # future path does not.
            except Exception as exc:  # one entry's failure never ends the run
                issues.append(
                    {
                        "entry_id": row["id"],
                        "kb_name": kb_name,
                        "rule": "evaluation_failed",
                        "severity": "error",
                        "field": "evaluation_rubric",
                        "message": f"Tier 2 did not run for '{row['id']}': "
                        + (public_attribute(exc, "reason") or public_text(exc, log=logger)),
                    }
                )

    def _check_rubric_all(self, issues: list[dict[str, Any]], kb_name: str) -> None:
        """Bulk SQL rubric checks across all entries in a KB.

        The tag and outlink checks run only for the entry types whose resolved
        rubric (``_get_rubric_items``) still holds the item, so a type that
        retires one is not warned about it (#2363).
        """
        resolved: dict[str, dict[str, str]] = {}

        def live_item(entry_type: str, checker: str) -> str | None:
            """Text of the type's live rubric item bound to ``checker``, or None."""
            if entry_type not in resolved:
                by_checker: dict[str, str] = {}
                try:
                    rubric = self._get_rubric_items(entry_type, kb_name)
                except KB_YAML_REFUSALS:
                    # kb.yaml is refused (unreadable, invalid, outside the
                    # root), which validate_kb reports as kb_unreadable; there
                    # is no rubric to check against, and none is guessed.
                    rubric = []
                for item in rubric:
                    if (
                        isinstance(item, dict)
                        and item.get("checker")
                        and not item.get("covered_by")
                    ):
                        by_checker.setdefault(item["checker"], item.get("text", ""))
                resolved[entry_type] = by_checker
            return resolved[entry_type].get(checker)

        # 1. Missing tags
        no_tag_rows = self.db.execute_sql(
            "SELECT e.id, e.kb_name, e.entry_type, e.title FROM entry e "
            "LEFT JOIN entry_tag et ON e.id = et.entry_id AND e.kb_name = et.kb_name "
            f"WHERE e.kb_name = :kb_name AND et.entry_id IS NULL AND {content_only('e')}",
            {"kb_name": kb_name},
        )
        for row in no_tag_rows:
            text = live_item(row.get("entry_type") or "", "has_tags")
            if text is None:
                continue
            issues.append(
                {
                    "entry_id": row["id"],
                    "kb_name": row["kb_name"],
                    "rule": "rubric_violation",
                    "severity": "warning",
                    "field": "tags",
                    "message": f"Entry '{row['id']}' has no tags",
                    "rubric_item": text,
                }
            )

        # 2. Missing outlinks (excluding stubs)
        no_link_rows = self.db.execute_sql(
            "SELECT e.id, e.kb_name, e.entry_type, e.title, e.body FROM entry e "
            f"WHERE e.kb_name = :kb_name AND {content_only('e')} "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM link l WHERE l.source_id = e.id AND l.source_kb = e.kb_name"
            ")",
            {"kb_name": kb_name},
        )
        for row in no_link_rows:
            body = row.get("body", "") or ""
            text = live_item(row.get("entry_type") or "", "has_outlinks")
            if text is not None and "stub" not in body.lower():
                issues.append(
                    {
                        "entry_id": row["id"],
                        "kb_name": row["kb_name"],
                        "rule": "rubric_violation",
                        "severity": "warning",
                        "field": "links",
                        "message": f"Entry '{row['id']}' has no outgoing links",
                        "rubric_item": text,
                    }
                )

        # 3. Generic titles
        rows = self.db.execute_sql(
            "SELECT id, kb_name, title FROM entry WHERE kb_name = :kb_name "
            f"AND title IS NOT NULL AND title != '' AND {content_only()}",
            {"kb_name": kb_name},
        )
        from .rubric_checkers import GENERIC_TITLES

        for row in rows:
            title = (row.get("title") or "").strip().lower()
            if title in GENERIC_TITLES:
                issues.append(
                    {
                        "entry_id": row["id"],
                        "kb_name": row["kb_name"],
                        "rule": "rubric_violation",
                        "severity": "warning",
                        "field": "title",
                        "message": f"Entry '{row['id']}' has a generic title: '{row['title']}'",
                        "rubric_item": "Entry has a descriptive title",
                    }
                )

        # 4. Type-specific metadata checks (person/role, document/url|author, document/document_type)
        self._check_rubric_type_metadata(issues, kb_name)

    def _check_rubric_type_metadata(self, issues: list[dict[str, Any]], kb_name: str) -> None:
        """Bulk check type-specific metadata fields from rubric."""
        # Person: role
        person_rows = self.db.execute_sql(
            "SELECT id, kb_name, metadata FROM entry "
            "WHERE kb_name = :kb_name AND entry_type = 'person' "
            "AND (metadata IS NULL OR json_extract(metadata, '$.role') IS NULL "
            "OR json_extract(metadata, '$.role') = '')",
            {"kb_name": kb_name},
        )
        for row in person_rows:
            issues.append(
                {
                    "entry_id": row["id"],
                    "kb_name": row["kb_name"],
                    "rule": "rubric_violation",
                    "severity": "warning",
                    "field": "metadata.role",
                    "message": f"Entry '{row['id']}' is missing 'role' in metadata",
                    "rubric_item": "Person has a role or position described",
                }
            )

        # Document: url or author
        doc_rows = self.db.execute_sql(
            "SELECT id, kb_name, metadata FROM entry "
            "WHERE kb_name = :kb_name AND entry_type = 'document' "
            "AND (metadata IS NULL OR ("
            "  (json_extract(metadata, '$.url') IS NULL OR json_extract(metadata, '$.url') = '') "
            "  AND (json_extract(metadata, '$.author') IS NULL OR json_extract(metadata, '$.author') = '')"
            "))",
            {"kb_name": kb_name},
        )
        for row in doc_rows:
            issues.append(
                {
                    "entry_id": row["id"],
                    "kb_name": row["kb_name"],
                    "rule": "rubric_violation",
                    "severity": "warning",
                    "field": "metadata",
                    "message": f"Entry '{row['id']}' is missing url or author in metadata",
                    "rubric_item": "Document has a source URL or author",
                }
            )

        # Document: document_type
        doc_type_rows = self.db.execute_sql(
            "SELECT id, kb_name, metadata FROM entry "
            "WHERE kb_name = :kb_name AND entry_type = 'document' "
            "AND (metadata IS NULL OR json_extract(metadata, '$.document_type') IS NULL "
            "OR json_extract(metadata, '$.document_type') = '')",
            {"kb_name": kb_name},
        )
        for row in doc_type_rows:
            issues.append(
                {
                    "entry_id": row["id"],
                    "kb_name": row["kb_name"],
                    "rule": "rubric_violation",
                    "severity": "warning",
                    "field": "metadata.document_type",
                    "message": f"Entry '{row['id']}' is missing 'document_type' in metadata",
                    "rubric_item": "Document has a document_type classification",
                }
            )

    # =========================================================================
    # Delegated: Auto-fix API (QAFixService)
    # =========================================================================

    # Expose FIXABLE_RULES for backward compatibility
    @property
    def FIXABLE_RULES(self):
        from .qa_fix_service import QAFixService

        return QAFixService.FIXABLE_RULES

    def fix_kb(
        self,
        kb_name: str,
        *,
        dry_run: bool = True,
        fix_rules: list[str] | None = None,
        readable_kbs: set[str] | None,
    ) -> dict[str, Any]:
        """Auto-fix safe structural issues in a KB. Delegates to QAFixService.

        The validation that finds the issues runs within ``readable_kbs``,
        as `validate_kb` does.
        """
        return self._fix_svc.fix_kb(
            kb_name,
            dry_run=dry_run,
            fix_rules=fix_rules,
            validate_kb_fn=lambda kb: self.validate_kb(kb, readable_kbs=readable_kbs),
        )

    def _get_all_entry_ids(self, kb_name: str) -> list[str]:
        """Delegate to QAFixService."""
        return self._fix_svc._get_all_entry_ids(kb_name)

    @staticmethod
    def _normalise_date(raw: str) -> str | None:
        """Delegate to QAFixService."""
        from .qa_fix_service import QAFixService

        return QAFixService._normalise_date(raw)

    def _fix_invalid_date(self, issue: dict[str, Any]) -> dict[str, Any] | None:
        """Delegate to QAFixService."""
        return self._fix_svc._fix_invalid_date(issue)

    @staticmethod
    def _edit_distance(a: str, b: str) -> int:
        """Delegate to QAFixService."""
        from .qa_fix_service import QAFixService

        return QAFixService._edit_distance(a, b)

    def _fix_broken_link(
        self,
        issue: dict[str, Any],
        all_entry_ids: list[str],
    ) -> dict[str, Any] | None:
        """Delegate to QAFixService."""
        return self._fix_svc._fix_broken_link(issue, all_entry_ids)

    def _apply_link_fix(self, entry_id, kb_name, old_target, new_target, kb_svc):
        """Delegate to QAFixService."""
        return self._fix_svc._apply_link_fix(entry_id, kb_name, old_target, new_target, kb_svc)

    def _find_tag_normalisation_fixes(self, kb_name: str) -> list[dict[str, Any]]:
        """Delegate to QAFixService."""
        return self._fix_svc._find_tag_normalisation_fixes(kb_name)

    def _apply_tag_normalisation(self, entry_id, kb_name, old_tag, new_tag, kb_svc):
        """Delegate to QAFixService."""
        return self._fix_svc._apply_tag_normalisation(entry_id, kb_name, old_tag, new_tag, kb_svc)

    # =========================================================================
    # Delegated: Analytics API (QAAnalyticsService)
    # =========================================================================

    # Expose _STALENESS_EXEMPT_TYPES for backward compatibility
    @property
    def _STALENESS_EXEMPT_TYPES(self):
        return self._analytics_svc._STALENESS_EXEMPT_TYPES

    def _check_staleness(
        self, issues: list[dict[str, Any]], kb_name: str, max_age_days: int = 90
    ) -> None:
        """Delegate to QAAnalyticsService."""
        return self._analytics_svc._check_staleness(issues, kb_name, max_age_days)

    def find_stale(self, kb_name: str, max_age_days: int = 90) -> list[dict[str, Any]]:
        """Delegate to QAAnalyticsService."""
        return self._analytics_svc.find_stale(kb_name, max_age_days)

    def find_archival_candidates(
        self, kb_name: str, min_age_days: int = 90
    ) -> list[dict[str, Any]]:
        """Delegate to QAAnalyticsService."""
        return self._analytics_svc.find_archival_candidates(kb_name, min_age_days)

    def analyze_gaps(
        self,
        kb_name: str,
        threshold: int = 3,
    ) -> dict[str, Any]:
        """Delegate to QAAnalyticsService."""
        return self._analytics_svc.analyze_gaps(kb_name, threshold)

    @staticmethod
    def _extract_tags_from_schema(kb_schema) -> set[str]:
        """Delegate to QAAnalyticsService."""
        from .qa_analytics_service import QAAnalyticsService

        return QAAnalyticsService._extract_tags_from_schema(kb_schema)

    @staticmethod
    def _days_since(iso_str: str, now: datetime) -> int:
        """Delegate to QAAnalyticsService."""
        from .qa_analytics_service import QAAnalyticsService

        return QAAnalyticsService._days_since(iso_str, now)


#: Fields a core entry keeps as typed attributes outside `metadata` (a task's
#: `priority`, `assignee`, `due_date`...), in index columns of their own. The
#: schema passes read them from the entry's file, not the column (which holds
#: Pyrite's reading), so a kb.yaml rule on one of them sees the file's value:
#: reading neither, `required: [priority]` reported every task as "got None",
#: `priority: 5` included (#554).
_TYPED_COLUMNS = (
    "location",
    "assignee",
    "assigned_at",
    "priority",
    "due_date",
    "start_date",
    "end_date",
    "coordinates",
)

#: Core-type fields whose type Pyrite's model fixes: (type, field, what it is).
_CORE_TYPED_FIELDS = (("task", "priority", "an integer from 1 to 10"),)


def _keeps_integer_type(field_schema: Any) -> bool:
    """Whether a kb.yaml field declaration still holds an integer."""
    if field_schema.field_type == "number":
        return True
    if field_schema.field_type == "select" and field_schema.options:
        return all(isinstance(o, int) for o in field_schema.options)
    return False


def _schema_rule(item: dict[str, Any]) -> dict[str, str]:
    """``{"schema_rule": <rule>}`` for a schema error or warning that names its
    rule (``required``, ``enum``, ...), else ``{}``: a caller tells a required
    field from the issue's data, never from its message (#958). A plugin
    validator that gives no rule adds no key."""
    rule = item.get("rule")
    return {"schema_rule": rule} if rule else {}


def _schema_violation_issue(
    entry_id: str, kb_name: str, severity: str, item: dict[str, Any]
) -> dict[str, Any]:
    """Build one QA ``schema_violation`` issue using the validator's message and suggestion."""
    field = item.get("field", "")
    prefix = "Schema error" if severity == "error" else "Schema warning"
    item_msg = item.get("message")
    if item_msg:
        message = (
            f"{prefix} on '{entry_id}': field '{field}' — {item_msg}"
            if field
            else f"{prefix} on '{entry_id}': {item_msg}"
        )
    else:
        got = json_safe_value(item.get("got", ""))
        message = (
            f"{prefix} on '{entry_id}': "
            f"field '{field}' — {item.get('rule', '')} "
            f"(expected {item.get('expected', '')}, got {got})"
        )
    issue: dict[str, Any] = {
        "entry_id": entry_id,
        "kb_name": kb_name,
        "rule": "schema_violation",
        "severity": severity,
        "field": field,
        **_schema_rule(item),
        "message": message,
    }
    if item.get("suggestion"):
        issue["suggestion"] = item["suggestion"]
    return issue


def _schema_version_issue(entry_id: str, kb_name: str, problem: str) -> dict[str, Any]:
    """One QA ``schema_violation`` error for an entry whose ``_schema_version`` is not an int."""
    return _schema_violation_issue(
        entry_id,
        kb_name,
        "error",
        {
            "field": "_schema_version",
            "rule": "schema_version",
            "message": f"{problem} (it must be an integer)",
        },
    )


def _validation_fields(
    entry: dict[str, Any], source: dict[str, Any] | None = None
) -> tuple[dict[str, Any], int, str | None]:
    """The fields a schema validates for an index row, its schema version, and
    the problem with that version, if the file's ``_schema_version`` is not an int
    (the version is then 0; see ``schema_version_problem``). Without ``source``
    there is no problem to report.

    The row's own columns, then the custom fields kept in the metadata JSON
    (writing_type, source_type...), which the validator needs to check
    required fields. The typed columns (`_TYPED_COLUMNS`) are not selected:
    a kb.yaml type with `protocols:` keeps the file's value in metadata (the
    column holds a lossy copy, `[Paris, Lyon]` as a str), and a core type
    that keeps the field as an attribute (a task's `priority`) puts Pyrite's
    reading in the column -- the model's default (5) for a file with no
    priority, its coercion (5) for `medium`. Such a field is taken from
    ``source``, the file's own frontmatter, as the file wrote it, and is
    absent when the file lacks it (round-2 review of #566). Without
    ``source`` (the file did not load) it is left out, never validated as
    Pyrite's reading.
    """
    meta_dict = parse_metadata(entry.get("metadata"))
    fields = {k: v for k, v in entry.items() if v is not None and k not in ("id", "kb_name")}
    for k in _TYPED_COLUMNS:
        if source is not None and source.get(k) is not None:
            fields[k] = source[k]
    version_problem: str | None = None
    if source is None:
        # The file did not load: only the index's reading is left, and that is
        # already an int, so this rule has nothing to report.
        indexed_version = meta_dict.get("_schema_version", 0)
        schema_version = indexed_version if schema_version_problem(indexed_version) is None else 0
    else:
        # The index coerces the value ("2" -> 2, "abc" -> 0), so the check reads
        # the file's own frontmatter, as `schema migrate` does.
        raw_version = source.get("_schema_version", 0)
        version_problem = schema_version_problem(raw_version)
        schema_version = 0 if version_problem else raw_version
    for k, v in meta_dict.items():
        if k not in fields and k != "_schema_version" and v is not None:
            fields[k] = v
    return fields, schema_version, version_problem


def _leaves(value: Any) -> set[str]:
    """Every mapping key and non-empty scalar in ``value``, as strings.

    Used to ask whether Pyrite's reading of a reserved key kept everything
    the file said: a leaf of the file's value missing from the reading's
    leaves is information Pyrite does not represent.
    """
    if isinstance(value, dict) or hasattr(value, "items"):
        out: set[str] = set()
        for k, v in value.items():
            out.add(str(k))
            out |= _leaves(v)
        return out
    if isinstance(value, (list, tuple)):
        out = set()
        for v in value:
            out |= _leaves(v)
        return out
    if value is None or value == "":
        return set()
    return {str(value)}
