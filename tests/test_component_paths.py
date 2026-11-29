"""Every kb/components entry points at a path that exists (#1964).

Each entry in ``kb/components/`` names the module or package it describes in
a ``path:`` frontmatter field, and AGENTS.md tells contributors to read these
entries before changing a shared file. Nothing checked that the paths exist,
so a renamed or deleted module left an entry pointing at nothing and no test
failed. This test fails, naming the entry and the missing path, when any
entry's ``path:`` does not exist in the repository. A path ending in ``/``
must be a directory.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPONENTS_DIR = REPO_ROOT / "kb" / "components"


def _component_entries() -> list[Path]:
    return sorted(COMPONENTS_DIR.glob("*.md"))


def _frontmatter(entry: Path) -> dict:
    lines = entry.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            data = yaml.safe_load("\n".join(lines[1:index])) or {}
            return data if isinstance(data, dict) else {}
    return {}


def _component_path(entry: Path) -> str:
    target = _frontmatter(entry).get("path")
    assert isinstance(target, str) and target, (
        f"{entry.name} has no path: frontmatter field"
    )
    return target


def _assert_component_path(root: Path, entry: Path) -> None:
    target = _component_path(entry)
    candidate = root / target
    if target.endswith("/"):
        assert candidate.is_dir(), (
            f"{entry.name} points at {target}, which is not a directory"
        )
    else:
        assert candidate.exists(), (
            f"{entry.name} points at {target}, which does not exist in the repository"
        )


@pytest.mark.parametrize("entry", _component_entries(), ids=lambda p: p.name)
def test_component_entry_path_exists(entry: Path) -> None:
    _assert_component_path(REPO_ROOT, entry)


def test_component_entries_are_present() -> None:
    assert _component_entries(), "no kb/components entries found"


def _write_entry(tmp_path: Path, target: str) -> Path:
    entry = tmp_path / "planted.md"
    entry.write_text(f"---\npath: {target}\n---\n", encoding="utf-8")
    return entry


def test_missing_file_path_fails(tmp_path: Path) -> None:
    entry = _write_entry(tmp_path, "missing.py")
    with pytest.raises(AssertionError, match="missing.py"):
        _assert_component_path(tmp_path, entry)


def test_missing_directory_path_fails(tmp_path: Path) -> None:
    entry = _write_entry(tmp_path, "missing_dir/")
    with pytest.raises(AssertionError, match="not a directory"):
        _assert_component_path(tmp_path, entry)


def test_trailing_slash_on_file_fails(tmp_path: Path) -> None:
    (tmp_path / "real.py").write_text("", encoding="utf-8")
    entry = _write_entry(tmp_path, "real.py/")
    with pytest.raises(AssertionError, match="not a directory"):
        _assert_component_path(tmp_path, entry)
