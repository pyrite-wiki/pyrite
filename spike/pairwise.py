# ruff: noqa: B007, B023, E402, UP031 -- spike measurement script
"""Spike prototype B as a plugin: keep a t-wise covering array of the matrices
in tests/test_importance_range_on_every_type.py; every other test is kept.

  SPIKE_T=2|3 PYTHONPATH=spike pytest -p pairwise tests/test_importance_range_on_every_type.py
"""

import os
from collections import defaultdict

from covering import rows

FILE = "test_importance_range_on_every_type.py"
T = int(os.environ.get("SPIKE_T", "2"))


def pytest_collection_modifyitems(config, items):
    groups = defaultdict(list)
    print("pairwise: hook, items", len(items), "T", T)
    for item in items:
        cs = getattr(item, "callspec", None)
        if item.path.name == FILE and cs and len(cs.params) > T:
            groups[item.originalname].append(item)
    drop = set()
    for its in groups.values():
        names = sorted(its[0].callspec.params)
        # The value, by repr (`indices` counts cells, not values, on pytest 9).
        key = lambda it: tuple(repr(it.callspec.params[n]) for n in names)  # noqa: E731
        keep = set(rows(sorted({key(i) for i in its}), T))
        drop |= {i for i in its if key(i) not in keep}
    print("pairwise: groups", len(groups), "dropped", len(drop))
    items[:] = [i for i in items if i not in drop]
    config.hook.pytest_deselected(items=list(drop))
