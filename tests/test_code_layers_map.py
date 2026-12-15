"""Every package and top-level module under pyrite/ is on the layer map (#2036).

The map is ``kb/maps/code-layers.md``. This checks completeness only: it does
not pin which package imports which, because the map describes those relations
and only two import rules are enforced (``tests/test_layer_boundaries.py``,
``tests/test_storage_never_imports_services.py``).
"""

from __future__ import annotations

import re

import pytest

from tests._surface_inventory import REPO_ROOT

PACKAGE = REPO_ROOT / "pyrite"
MAP = REPO_ROOT / "kb" / "maps" / "code-layers.md"


def members() -> list[str]:
    """Top-level packages (directories with Python) and modules, ``__pycache__`` ignored."""
    names = []
    for path in sorted(PACKAGE.iterdir()):
        if path.name.startswith(".") or path.name == "__pycache__":
            continue
        if path.is_dir():
            if any(path.rglob("*.py")):
                names.append(f"pyrite/{path.name}")
        elif path.suffix == ".py":
            names.append(f"pyrite/{path.name}")
    return names


def mapped_rows(text: str) -> list[str]:
    """First-column entries of the map's table rows."""
    return re.findall(r"^\|\s*`(pyrite/[^`]+)`\s*\|", text, flags=re.M)


def missing(names: list[str], text: str) -> list[str]:
    rows = mapped_rows(text)
    return [n for n in names if n not in rows]


def test_the_walk_sees_the_package():
    names = members()
    assert "pyrite/storage" in names and "pyrite/config.py" in names
    assert "pyrite/__pycache__" not in names


@pytest.mark.parametrize("name", members())
def test_every_package_and_module_has_a_row(name):
    text = MAP.read_text(encoding="utf-8")
    assert not missing([name], text), (
        f"{name} is not on kb/maps/code-layers.md: add a row with its layer, "
        "purpose and the rule that applies"
    )


def test_each_member_has_exactly_one_row():
    rows = mapped_rows(MAP.read_text(encoding="utf-8"))
    dupes = sorted({r for r in rows if rows.count(r) > 1})
    assert not dupes, f"listed more than once: {dupes}"
    stale = sorted(set(rows) - set(members()))
    assert not stale, f"rows with no such package or module: {stale}"


def test_a_deleted_row_is_reported():
    text = MAP.read_text(encoding="utf-8")
    cut = "\n".join(l for l in text.splitlines() if not l.startswith("| `pyrite/utils`"))
    assert missing(members(), cut) == ["pyrite/utils"]
