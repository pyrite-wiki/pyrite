"""Every shrink-only list in a test file is registered with the ratchet check (#1608).

``scripts/check_ratchets_only_shrink.py`` refuses a pull request that adds a
row to a list in its REGISTRY unless a commit carries ``Ratchet-raise:``. A
list the REGISTRY does not name is unguarded, so this test finds the lists by
a naming rule and fails on one that is neither registered nor exempt.

The rule: a module-level container (a dict, set, list or tuple literal, or one
``frozenset``/``set``/``dict``/``tuple``/``list`` call) in a ``.py`` file under
``tests/`` or ``extensions/*/tests/`` is a shrink-only list when

* its name is ``ALLOWLIST``, ``STRUCTURAL_ALLOWLIST``, ``BASELINE``, contains
  ``NOT_YET`` or ``NOT_CONVERTED``, is ``KNOWN_LEAKS`` or ``KNOWN_LIMITS``, or
  ends in ``_EXEMPT``; or
* the same file assigns ``<NAME>_SIZE`` (a pinned length, the convention for a
  list that may only shrink).

EXEMPT names the few such lists that are not shrink-only, each with why. Name a
new shrink-only list by this rule, or give it a ``_SIZE``, and register it;
exempt one only when it is a table that legitimately grows with the code.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_ratchets_only_shrink as crs  # noqa: E402

NAME_RULE = re.compile(
    r"(STRUCTURAL_)?ALLOWLIST|BASELINE|\w*NOT_YET\w*|\w*NOT_CONVERTED\w*"
    r"|KNOWN_LEAKS|KNOWN_LIMITS|\w+_EXEMPT"
)
CONTAINER_CALLS = {"frozenset", "set", "dict", "tuple", "list"}

#: (path, name) -> why it is not shrink-only. Keep it small: a list that only
#: shrinks is registered, not exempted.
EXEMPT: dict[tuple[str, str], str] = {
    ("tests/test_layer_boundaries.py", "COMPOSITION_ROOTS"): (
        "the places a surface wires its services (#382), a design decision, not debt that "
        "falls. It IS a second way past the layer allowance: _listed() merges it with "
        "ALLOWLIST, so a row or a higher count here lets a reach pass. Acceptable only "
        "because COMPOSITION_ROOTS_SIZE pins its length, so a new root is a visible edit "
        "to a number a reviewer sees, and the test refuses a key in both lists. A raised "
        "count in a root is NOT seen by the range check; register it if that gap matters"
    ),
    ("tests/test_server_paths_are_placed_by_one_constructor.py", "CLASSIFIED"): (
        "the census of every site that puts a location in a result, each with "
        "its reason; new code adds rows once classified. Pinned by CLASSIFIED_SIZE"
    ),
    ("tests/test_every_entry_point_passes_the_policy.py", "REST_READS_OVER_POST"): (
        "POST routes that only read (a request body, no change). It IS a second way past "
        "check_write_tiers, beside REST_WRITE_TIER_NOT_YET_MIGRATED: an operation listed "
        "here needs no write declaration. Acceptable only because REST_READS_OVER_POST_SIZE "
        'pins its length ("a new entry is a reviewed diff"), each row carries its reason, '
        "and an entry whose route stops being read-only fails as stale; a POST that "
        "writes but declares only a read could still hide here, so a reviewer must read "
        "any new row"
    ),
    ("tests/test_server_paths_are_placed_by_one_constructor.py", "SCOPE_EXEMPT"): (
        "planted source snippets for the scanner's own self-test, not a ratchet"
    ),
}
EXEMPT_CEILING = 6


def _container(node: ast.expr) -> bool:
    if isinstance(node, (ast.Dict, ast.Set, ast.List, ast.Tuple)):
        return True
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in CONTAINER_CALLS
    )


def shrink_only_lists(source: str) -> set[str]:
    """Names in ``source`` that the rule calls shrink-only lists."""
    assigned: dict[str, ast.expr] = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        else:
            continue
        if isinstance(target, ast.Name):
            assigned[target.id] = value
    return {
        name
        for name, value in assigned.items()
        if _container(value) and (NAME_RULE.fullmatch(name) or f"{name}_SIZE" in assigned)
    }


def _test_files() -> list[Path]:
    return sorted([*ROOT.glob("tests/**/*.py"), *ROOT.glob("extensions/*/tests/**/*.py")])


def found_lists() -> set[tuple[str, str]]:
    found = set()
    for path in _test_files():
        rel = path.relative_to(ROOT).as_posix()
        for name in shrink_only_lists(path.read_text(encoding="utf-8")):
            found.add((rel, name))
    return found


def test_every_shrink_only_list_is_registered_or_exempt():
    missing = sorted(found_lists() - set(crs.REGISTRY) - set(EXEMPT))
    assert not missing, (
        "a shrink-only list is not in REGISTRY in scripts/check_ratchets_only_shrink.py, so "
        "a pull request can add a row to it unchecked. Register it (path, name); exempt it "
        "here only if it is not shrink-only, with the reason:\n  "
        + "\n  ".join(f"{path}: {name}" for path, name in missing)
    )


def test_the_exemptions_are_few_current_and_not_also_registered():
    assert len(EXEMPT) <= EXEMPT_CEILING, "the exemption table is for the few; register the rest"
    found = found_lists()
    assert not set(EXEMPT) - found, "an exemption names a list the rule no longer finds"
    assert not set(EXEMPT) & set(crs.REGISTRY), "a list is both registered and exempt"
    assert all(reason.strip() for reason in EXEMPT.values())


def test_every_registry_entry_is_a_list_that_exists():
    for path, name in crs.REGISTRY:
        if path in crs.TEXT_BASELINES:
            continue
        source = (ROOT / path).read_text(encoding="utf-8")
        assert re.search(rf"^{re.escape(name)}\b", source, re.M), f"{path} has no {name}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("ALLOWLIST = {}\n", {"ALLOWLIST"}),
        ("ALLOWLIST: dict[str, str] = {'a': 'b'}\n", {"ALLOWLIST"}),
        ("BASELINE = {}\n", {"BASELINE"}),
        ("STRUCTURAL_ALLOWLIST = {1}\n", {"STRUCTURAL_ALLOWLIST"}),
        ("NOT_YET_MIGRATED = frozenset({'a'})\n", {"NOT_YET_MIGRATED"}),
        ("REST_NOT_YET_MIGRATED = {}\n", {"REST_NOT_YET_MIGRATED"}),
        ("NOT_CONVERTED = ()\n", {"NOT_CONVERTED"}),
        ("KNOWN_LEAKS = {}\nKNOWN_LIMITS = {}\n", {"KNOWN_LEAKS", "KNOWN_LIMITS"}),
        ("SCOPE_EXEMPT = {}\n", {"SCOPE_EXEMPT"}),
        ("PINNED = {'a': 1}\nPINNED_SIZE = 1\n", {"PINNED"}),
        ("SOMETHING = {'a'}\n", set()),
        ("ALLOWLIST_SIZE = 3\n", set()),  # a number is not a list
        ("ALLOWLIST = load()\n", set()),  # built by code: not a container the rule reads
        ("def f():\n    ALLOWLIST = {}\n", set()),  # not module level
        ("PINNED_COUNT = 5\n", set()),  # the characterization counts stay hand-edited
    ],
)
def test_the_naming_rule_finds_a_list_and_only_a_list(source, expected):
    assert shrink_only_lists(source) == expected


def test_an_unregistered_list_in_a_planted_test_file_is_found(tmp_path, monkeypatch):
    planted = tmp_path / "tests" / "test_planted.py"
    planted.parent.mkdir()
    planted.write_text("ALLOWLIST = {'a': 'why'}\n")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert found_lists() == {("tests/test_planted.py", "ALLOWLIST")}
    assert found_lists() - set(crs.REGISTRY) - set(EXEMPT)  # so the structural test fails on it
