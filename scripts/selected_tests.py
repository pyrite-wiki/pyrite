"""Pytest plugin: run the tests `scripts/test-affected` chose, in its order (#2695).

``PYRITE_SELECTED_TESTS`` names a JSON file: ``run``, the node ids chosen,
likeliest failure first, and ``skip``, the ids of the same files the coverage map
knows and did not choose. Only an id in ``skip`` is deselected, so a test the map
has never seen (added since, or a new parameter) runs. Ids are matched here and
not passed as arguments because pytest stops at an argument that names no test,
and a parametrised id can go with the very change under test.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

ENV = "PYRITE_SELECTED_TESTS"


def pytest_collection_modifyitems(config, items):
    path = os.environ.get(ENV)
    if not path:
        return
    selection = json.loads(Path(path).read_text(encoding="utf-8"))
    order = {node: place for place, node in enumerate(selection["run"])}
    skip = set(selection["skip"])
    dropped = [item for item in items if item.nodeid in skip]
    kept = [item for item in items if item.nodeid not in skip]
    # Stable: what the map does not know keeps its place, ahead of what it does.
    kept.sort(key=lambda item: order.get(item.nodeid, -1))
    items[:] = kept
    if dropped:
        config.hook.pytest_deselected(items=dropped)


def pytest_terminal_summary(terminalreporter):
    """A chosen test this machine skips (it has no Postgres, say) has not run."""
    path = os.environ.get(ENV)
    if not path:
        return
    chosen = set(json.loads(Path(path).read_text(encoding="utf-8"))["run"])
    skipped = chosen & {report.nodeid for report in terminalreporter.stats.get("skipped", [])}
    if skipped:
        terminalreporter.write_line(
            f"test-affected: {len(skipped)} of the {len(chosen)} tests chosen were skipped on "
            "this machine, so they are left to CI too (-rs says why)"
        )
