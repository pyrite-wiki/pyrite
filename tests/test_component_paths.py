"""Every kb/components entry points at a path that exists (#1964).

Each entry in ``kb/components/`` names the module or package it describes in
a ``path:`` frontmatter field, and AGENTS.md tells contributors to read these
entries before changing a shared file. Nothing checked that the paths exist,
so a renamed or deleted module left an entry pointing at nothing and no test
failed. This test fails, naming the entry and the missing path, when any
entry's ``path:`` does not exist in the repository.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPONENTS_DIR = REPO_ROOT / "kb" / "components"

_PATH_RE = re.compile(r"^path:\s*(\S+)\s*$", re.MULTILINE)


def _component_entries() -> list[Path]:
    return sorted(COMPONENTS_DIR.glob("*.md"))


@pytest.mark.parametrize(
    "entry", _component_entries(), ids=lambda p: p.name
)
def test_component_entry_path_exists(entry: Path) -> None:
    match = _PATH_RE.search(entry.read_text(encoding="utf-8"))
    assert match is not None, f"{entry.name} has no path: frontmatter field"
    target = match.group(1).strip("'\"")
    assert (REPO_ROOT / target).exists(), (
        f"{entry.name} points at {target}, which does not exist in the repository"
    )


def test_component_entries_are_present() -> None:
    assert _component_entries(), "no kb/components entries found"
