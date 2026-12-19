"""Which tests check the repository's own process tooling (#2066).

These tests read ``scripts/``, ``.github/``, hooks and test configuration, not
the application, so a change to ``pyrite/`` cannot break them. The root
conftest.py marks every collected test whose node id matches
``TOOLING_TESTS`` with ``@pytest.mark.tooling``; nothing else applies the
marker. The gating CI job deselects them on a pull request that changes none
of ``TOOLING_PATHS`` (see the `changes` job in .github/workflows/ci.yml); the
merge queue, the push to dev and every local run keep them.

Patterns: ``*`` is the only wildcard. A pattern matches a test file path.
tests/test_tooling_surface.py pins this list against ci.yml's filter.
"""

from __future__ import annotations

import re
from functools import cache

# The process-tooling test files. Globs, so a new test_ci_*.py is marked
# without anyone remembering to list it.
TOOLING_TESTS: tuple[str, ...] = (
    "tests/test_test_rules.py",
    "tests/test_experimental_surface.py",
    "tests/test_experimental_ratchet.py",
    "tests/test_release_*.py",
    "tests/test_verify_red_ci.py",
    "tests/test_test_affected*.py",
    "tests/test_check_ratchets_only_shrink.py",
    "tests/test_check_import_cycles.py",
    "tests/test_ratchet_lists_are_registered.py",
    "tests/test_mypy_ratchet.py",
    "tests/test_shard_union.py",
    "tests/test_ci_*.py",
    "tests/test_workflow_actions_pinned.py",
    "tests/test_publish_workflow_separation.py",
    "tests/test_tooling_surface.py",
)

# Paths that, when a pull request changes one, make it run the tooling tests.
# ci.yml's `changes` job lists exactly these (plus TOOLING_TESTS).
TOOLING_PATHS: tuple[str, ...] = (
    "scripts/**",
    ".github/**",
    ".pre-commit-config.yaml",
    "conftest.py",
    "tests/conftest.py",
    "tests/**/conftest.py",
    "tests/experimental_surface.py",
    "tests/pins_surface.py",
    "tests/tooling_surface.py",
    "tests/wide_surface.py",
    "tests/experimental_known_failures.txt",
    "tests/*_baseline.txt",
    ".mypy-baseline.json",
    "kb/designs/alpha-supported-surface.md",
    "pyproject.toml",
    "uv.lock",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "docs/testing.md",
)


@cache
def _compile(pattern: str) -> re.Pattern[str]:
    return re.compile("".join(".*" if c == "*" else re.escape(c) for c in pattern) + r"\Z")


def matches(path: str, pattern: str) -> bool:
    return _compile(pattern).match(path) is not None


def is_tooling(nodeid: str) -> bool:
    """The one decision the root conftest applies to every collected test."""
    path = nodeid.split("::", 1)[0]
    return any(matches(path, p) for p in TOOLING_TESTS)
