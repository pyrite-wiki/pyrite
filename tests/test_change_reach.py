"""What a change can reach, and which of those tests run first (#2695)."""

import importlib.util
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "scripts" / "change_reach.py"
_spec = importlib.util.spec_from_file_location("change_reach", _PATH)
change_reach = importlib.util.module_from_spec(_spec)
sys.modules["change_reach"] = change_reach
_spec.loader.exec_module(change_reach)

BASE = '''"""Doc."""
import os
from a import b

LIMIT = 3

def plain(x, y=1):
    return x + y

def outer():
    def inner():
        return 1
    return inner

class Bare:
    size = 1
    def method(self):
        return self.size

class Child(Bare):
    @property
    def value(self):
        return 2

if LIMIT:
    def guarded():
        return 1
'''


def _changed(old, new, base=BASE):
    assert old in base
    return change_reach.compare(base, base.replace(old, new, 1))


@pytest.mark.parametrize(
    ("old", "new", "functions"),
    [
        ("return x + y", "return x - y", {"plain"}),
        (
            "        return 1\n    return inner",
            "        return 9\n    return inner",
            {"outer.<locals>.inner"},
        ),
        ("return inner", "return inner()", {"outer"}),
        ("return self.size", "return 0", {"Bare.method"}),
        ("return 2", "return 3", {"Child.value"}),
        ("return x + y", "return x + y  # why", set()),
        ("return x + y", "return (\n        x + y\n    )", set()),
        ('"""Doc."""', '"""Other."""', set()),
        ("import os", "import os\nimport sys", set()),
        ("LIMIT = 3", "LIMIT = 3\n\ndef new():\n    return 1", set()),
        ("size = 1", "size = 1\n    def new(self):\n        return 1", set()),
    ],
)
def test_a_change_inside_a_function_names_only_that_function(old, new, functions):
    change = _changed(old, new)
    assert change.functions == functions
    assert not change.outside


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("LIMIT = 3", "LIMIT = 4"),
        ("size = 1", "size = 2"),
        ("y=1", "y=2"),
        ("x, y=1", "x: int, y=1"),
        ("    @property\n", ""),
        ("def plain", "@b\ndef plain"),
        ("def plain", "async def plain"),
        ("import os\n", ""),
        ("from a import b", "from c import b"),
        ("class Child(Bare)", "class Child"),
        ("LIMIT = 3", "LIMIT = 3\n\n@b\ndef new():\n    return 1"),
        # An override: callers of the base's method now get this one.
        ("    @property", "    def method(self):\n        return 0\n    @property"),
        ("def guarded():\n        return 1", "def guarded():\n        return 2"),
        ("class Bare:\n    size = 1\n    def method(self):\n        return self.size\n", ""),
    ],
)
def test_a_change_outside_function_bodies_is_said_to_be_one(old, new):
    assert _changed(old, new).outside


def test_a_removed_function_reaches_its_tests_and_counts_as_outside():
    change = _changed("def plain(x, y=1):\n    return x + y\n", "")
    assert change.functions == {"plain"}
    assert change.outside


def test_a_new_file_reaches_nothing_and_a_deleted_or_broken_one_reaches_everything():
    assert change_reach.compare(None, BASE) == change_reach.Change()
    assert change_reach.compare(BASE, None).outside
    assert change_reach.compare(BASE, "def (").outside


def test_reach_joins_the_change_with_the_map():
    changes = {
        "pyrite/a.py": change_reach.Change(functions={"f", "never_run"}),
        "pyrite/b.py": change_reach.Change(outside=True),
    }
    found = change_reach.reach(
        changes,
        {"pyrite/a.py:f": {"t1"}, "pyrite/a.py:g": {"t2"}, "pyrite/b.py:h": {"t3"}},
        {"pyrite/a.py": {"t1", "t2"}, "pyrite/b.py": {"t3"}},
    )
    assert found.tests == {"t1", "t3"}
    assert found.outside == ["pyrite/b.py"]
    assert found.unmapped == ["pyrite/a.py:never_run"]


def test_every_changed_function_gets_a_test_even_past_the_budget():
    groups = {"f": {"a.py::slow"}, "g": {"b.py::slow", "b.py::slower"}}
    seconds = {"a.py::slow": 50.0, "b.py::slow": 40.0, "b.py::slower": 60.0}
    assert set(change_reach.choose(groups, seconds, {}, budget=1.0)) == {"a.py::slow", "b.py::slow"}


def test_a_file_that_has_caught_failures_runs_first():
    groups = {"f": {"a.py::t", "b.py::t", "c.py::t"}}
    seconds = {"a.py::t": 1.0, "b.py::t": 1.0, "c.py::t": 1.0}
    assert change_reach.choose(groups, seconds, {"c.py": 2}, budget=2.0) == ["c.py::t", "a.py::t"]


def test_an_ample_budget_runs_everything_the_change_reaches():
    groups = {"f": {"a.py::t", "b.py::t"}, "g": {"b.py::t"}}
    seconds = {"a.py::t": 1.0, "b.py::t": 1.0}
    assert change_reach.choose(groups, seconds, {}, budget=60) == ["b.py::t", "a.py::t"]
