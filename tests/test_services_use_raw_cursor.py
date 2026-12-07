"""Services reach SQLite through ``_raw_cursor()``, not ``_raw_conn`` directly (#2144).

``ConnectionMixin._raw_cursor()`` (``pyrite/storage/connection.py``) takes
``_raw_lock`` and hands out a private cursor so concurrent threads cannot
interleave statements or commits on the shared ``_raw_conn`` (#131).

Two existing ratchets already cover the rest of the repository outside
``pyrite/storage/``:

- ``tests/test_layer_boundaries.py`` forbids ``_raw_conn`` in every module under
  ``pyrite/`` outside ``pyrite/services/`` and ``pyrite/storage/``.
- ``tests/test_extension_boundary.py`` pins every ``_raw_conn`` access under
  ``extensions/*/src/``.

This file closes the remaining gap in ``pyrite/services/``. Every attribute
access ``._raw_conn`` and every ``getattr(..., "_raw_conn", ...)`` call under
``pyrite/services/`` is counted per file. Existing call sites are pinned in
``BASELINE`` (shrink-only, registered in
``scripts/check_ratchets_only_shrink.py``); adding a new caller or raising an
existing file's count fails CI. ``pyrite/services/embedding_worker.py`` was
migrated in #2144 and is absent from ``BASELINE`` (0 allowed).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests._ratchet import report_slack

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVICES_DIR = REPO_ROOT / "pyrite" / "services"

# path -> (count, reason). Shrink-only: never add a file or raise a count.
BASELINE: dict[str, tuple[int, str]] = {
    "pyrite/services/index_worker.py": (
        15,
        "3 commits inside _raw_cursor() + 12 calls on per-thread PyriteDB (#1222)",
    ),
    "pyrite/services/kb_service.py": (
        2,
        "WorktreeDB vs main connection identity check (not SQL execution)",
    ),
    "pyrite/services/user_service.py": (
        1,
        "legacy direct _raw_conn.execute caller (#1222)",
    ),
    "pyrite/services/worktree_service.py": (
        19,
        "legacy direct _raw_conn.execute / .commit callers (#1222)",
    ),
}

_SELF_TEST = pytest.mark.control(
    reason="tests the ratchet's own AST scanner and baseline bookkeeping: "
    "true on either side of the change"
)


def count_raw_conn_accesses(source: str) -> int:
    """Count direct ``._raw_conn`` attribute reads and ``getattr(..., '_raw_conn', ...)`` calls."""
    tree = ast.parse(source)
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "_raw_conn":
            count += 1
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "_raw_conn"
        ):
            count += 1
    return count


def scan_services() -> dict[str, int]:
    """Map repo-relative ``pyrite/services/**/*.py`` path -> ``_raw_conn`` count (non-zero only)."""
    found: dict[str, int] = {}
    for path in sorted(SERVICES_DIR.rglob("*.py")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        n = count_raw_conn_accesses(path.read_text(encoding="utf-8"))
        if n:
            found[rel] = n
    return found


def test_no_new_direct_raw_conn_in_services():
    """No service module may add a new direct ``_raw_conn`` access or exceed its baseline."""
    found = scan_services()
    violations: list[str] = []
    for rel, count in sorted(found.items()):
        allowed = BASELINE[rel][0] if rel in BASELINE else 0
        if count > allowed:
            violations.append(f"{rel}: allowed {allowed}, found {count}")
    assert not violations, (
        "direct `_raw_conn` access in pyrite/services/ grew — use `with db._raw_cursor() as cur:` "
        "(and `cur.connection.commit()` inside the block) instead of touching `_raw_conn` directly "
        "(#131, #2144):\n  " + "\n  ".join(violations)
    )


@pytest.mark.ratchet_slack
def test_services_raw_conn_slack_goes_to_tighten_job():
    """A service file whose `_raw_conn` count fell reports slack to the weekly tighten job."""
    found = scan_services()
    report_slack(
        "tests/test_services_use_raw_cursor.py",
        "BASELINE",
        {
            rel: found.get(rel, 0)
            for rel, (allowed, _) in sorted(BASELINE.items())
            if found.get(rel, 0) < allowed
        },
    )


@_SELF_TEST
def test_baseline_entries_point_to_existing_service_files():
    missing = [rel for rel in BASELINE if not (REPO_ROOT / rel).is_file()]
    assert not missing, f"BASELINE names missing file(s): {missing}"
    for rel, (count, reason) in BASELINE.items():
        assert rel.startswith("pyrite/services/"), rel
        assert count > 0 and reason.strip()


@_SELF_TEST
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("def f(db):\n    db._raw_conn.execute('SELECT 1')\n", 1),
        ("def f(db):\n    db._raw_conn.execute('SELECT 1')\n    db._raw_conn.commit()\n", 2),
        ("def f(db):\n    return getattr(db, '_raw_conn', None)\n", 1),
        ("def f(db):\n    with db._raw_cursor() as cur:\n        cur.execute('SELECT 1')\n", 0),
        ("x = '_raw_conn'\n", 0),
    ],
)
def test_raw_conn_scanner_counts_attribute_and_getattr(source, expected):
    assert count_raw_conn_accesses(source) == expected
