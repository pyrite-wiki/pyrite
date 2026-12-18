"""The CLI characterization golden: every command of ``pyrite``, ``pyrite-admin``
and ``pyrite-read``, recorded in one walk (test architecture review
2026-12-03, item 4).

Regenerate: ``PYRITE_CHARACTERIZATION_REGENERATE=1 .venv/bin/pytest
tests/characterization/test_cli_matrix.py`` (serial, no ``-n``), then review
the diff to ``tests/characterization/goldens/cli.json`` and commit it as its own
reviewed change. Never set in CI or the pre-push hook.

What a row holds is in ``cli_calls.py``'s docstring. Two kinds of test use it:

- ``test_the_cli_golden_is_the_live_tree`` walks the tree once and compares
  every row, and the set of commands, with the golden. It is the only test
  here that invokes a command. A changed option, range, refusal shape or
  command shows as one diff to ``cli.json``.
- Property tests read the golden and assert over every row, as
  ``test_error_bodies.py`` does over its table. They walk nothing: the first
  test is what makes the table the live tree. A test elsewhere that used to
  walk the tree for one property reads ``load_cli_golden()`` instead
  (``test_cli_usage_error_plain.py`` is the first; the review lists the rest).
"""

from __future__ import annotations

import pytest

from tests._surface_inventory import cli_commands
from tests.characterization.cli_calls import (
    GOLDEN_NAME,
    SCENARIO_COMMANDS,
    SCENARIO_ENTRY,
    SCENARIO_GOLDEN_NAME,
    cli_walk,  # noqa: F401  (a fixture: the walk, once for this module)
    load_cli_golden,
    walk_scenarios,
)
from tests.characterization.golden_io import MismatchCollector, load, regenerating, save

# Not @pytest.mark.core, as test_mcp_matrix.py: core is a pinned smoke set.


def test_the_cli_golden_is_the_live_tree(cli_walk):  # noqa: F811  (the imported fixture)
    live = cli_walk
    if regenerating():
        save(GOLDEN_NAME, live)
        return
    golden = load(GOLDEN_NAME)
    collector = MismatchCollector()
    for key in sorted(live):
        collector.check(GOLDEN_NAME, key, live[key], golden)
    for key in sorted(set(golden) - set(live)):
        collector.failures.append(
            f"{key!r} is in the golden but no longer a command: removed or renamed? "
            "Regenerate and review the diff."
        )
    collector.assert_clean()


@pytest.mark.control(
    reason="guards the golden itself: a near-empty table makes the properties vacuous"
)
def test_the_golden_holds_every_root():
    golden = load_cli_golden()
    assert len(golden) > 100
    assert {key.split(" ", 1)[0] for key in golden} == {"pyrite", "pyrite-admin", "pyrite-read"}


@pytest.mark.control(
    reason="cheap: the command set alone, no invocation; names a drift before the walk"
)
def test_the_golden_names_the_live_commands():
    """No command is invoked: a new or removed command is named here even when
    only this test is selected. The live set is the shared surface inventory's
    (``tests/_surface_inventory.cli_commands``), so the golden and the
    structural tests enumerate the CLI the same way."""
    golden, live = set(load_cli_golden()), {e.name for e in cli_commands()}
    assert not live - golden, f"commands with no golden row: {sorted(live - golden)}"
    assert not golden - live, f"golden rows for no command: {sorted(golden - live)}"


# -- the scenario axis (#2115 spike: ten commands, three families) -----------


@pytest.fixture(scope="module")
def scenario_world(tmp_path_factory):
    """KB ``notes`` with entry ``alpha``; KB ``gone`` registered, its directory
    removed. Read-only: every scenario command reads."""
    import shutil

    from pyrite.config import KBConfig
    from tests._world import build_world

    root = tmp_path_factory.mktemp("cli-scenarios")
    w = build_world(
        root,
        kbs=[
            KBConfig(name="notes", path=root / "notes", kb_type="generic"),
            KBConfig(name="gone", path=root / "gone", kb_type="generic"),
        ],
        rest=False,
    )
    try:
        w.add_entry("notes", SCENARIO_ENTRY)
        shutil.rmtree(root / "gone")
        yield w
    finally:
        w.close()


def test_the_scenario_golden_is_the_live_answer(scenario_world):
    live = walk_scenarios(scenario_world)
    if regenerating():
        save(SCENARIO_GOLDEN_NAME, live)
        return
    golden = load(SCENARIO_GOLDEN_NAME)
    collector = MismatchCollector()
    for key in sorted(live):
        collector.check(SCENARIO_GOLDEN_NAME, key, live[key], golden)
    for key in sorted(set(golden) - set(live)):
        collector.failures.append(f"{key!r} is in the golden but no longer walked")
    collector.assert_clean()


def test_scenario_commands_are_commands():
    """A renamed command leaves the scenario table naming nothing; say so."""
    assert set(SCENARIO_COMMANDS) <= set(load_cli_golden())


def test_an_unknown_kb_is_kb_not_found_on_every_scenario_command():
    """Property over the table: the same question gets the same answer
    (docs/json-contracts.md, #610): exit 1, ``KB_NOT_FOUND`` on stdout."""
    golden = load(SCENARIO_GOLDEN_NAME)
    rows = {k: v for k, v in golden.items() if k.endswith(" | kb_not_found")}
    assert len(rows) == len(SCENARIO_COMMANDS)
    wrong = {
        k: v
        for k, v in rows.items()
        if v["exit_code"] != 1
        or not isinstance(v["stdout"], dict)
        or v["stdout"]["error_code"] != "KB_NOT_FOUND"
    }
    assert not wrong, wrong
