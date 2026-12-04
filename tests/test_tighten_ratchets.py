"""scripts/tighten_ratchets.py: the weekly job only deletes rows and lowers counts (ADR-0054)."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


tighten = _load("tighten_ratchets")

PY = "tests/test_guard.py"
TXT = "tests/some_baseline.txt"
REGISTRY = [(PY, "BASELINE"), (PY, "ALLOWLIST"), (TXT, "some_baseline.txt")]
TEXT = {TXT: (re.compile(r"(?P<kind>get_db|load_config) (?P<count>\d+) (?P<path>\S+)"),)}

PY_SOURCE = '''\
"""A guard."""

#: per-file counts
BASELINE: dict[str, int] = {
    # group one
    "pyrite/a.py": 3,
    "pyrite/b.py": 1,
    "pyrite/c.py": (
        2,
        "a reason long enough to wrap",
    ),
}

ALLOWLIST = frozenset(
    {
        ("x.py", "f"),
        ("y.py", "g"),
    }
)
'''

TXT_SOURCE = """\
# header
get_db 2 tests/test_a.py
get_db 1 tests/test_b.py
load_config 3 tests/test_a.py
"""


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / "tests").mkdir()
    (tmp_path / PY).write_text(PY_SOURCE, encoding="utf-8")
    (tmp_path / TXT).write_text(TXT_SOURCE, encoding="utf-8")
    return tmp_path


def _run(tree: Path, records: list[dict]) -> list[str]:
    return tighten.tighten(tree, records, registry=REGISTRY, text_formats=TEXT)


def test_a_dict_row_at_zero_is_deleted_with_all_its_lines(tree):
    _run(tree, [{"path": PY, "name": "BASELINE", "key": "pyrite/c.py", "count": 0}])
    text = (tree / PY).read_text(encoding="utf-8")
    assert "pyrite/c.py" not in text and "a reason long enough" not in text
    assert '    "pyrite/b.py": 1,\n}\n' in text


def test_a_dict_count_is_lowered_in_place(tree):
    _run(tree, [{"path": PY, "name": "BASELINE", "key": "pyrite/a.py", "count": 1}])
    _run(tree, [{"path": PY, "name": "BASELINE", "key": "pyrite/c.py", "count": 1}])
    text = (tree / PY).read_text(encoding="utf-8")
    assert '"pyrite/a.py": 1,' in text
    assert '        1,\n        "a reason long enough to wrap",' in text
    assert "# group one" in text  # comments stay


def test_a_tuple_key_in_a_wrapped_set_is_deleted(tree):
    _run(tree, [{"path": PY, "name": "ALLOWLIST", "key": ["y.py", "g"], "count": 0}])
    text = (tree / PY).read_text(encoding="utf-8")
    assert '("y.py", "g")' not in text and '("x.py", "f")' in text


def test_a_text_line_is_lowered_or_deleted(tree):
    _run(
        tree,
        [
            {
                "path": TXT,
                "name": "some_baseline.txt",
                "key": ["get_db", "tests/test_a.py"],
                "count": 1,
            },
            {
                "path": TXT,
                "name": "some_baseline.txt",
                "key": ["get_db", "tests/test_b.py"],
                "count": 0,
            },
        ],
    )
    assert (tree / TXT).read_text(encoding="utf-8") == (
        "# header\nget_db 1 tests/test_a.py\nload_config 3 tests/test_a.py\n"
    )


@pytest.mark.parametrize(
    ("record", "message"),
    [
        ({"path": PY, "name": "BASELINE", "key": "pyrite/a.py", "count": 3}, "not below"),
        ({"path": PY, "name": "BASELINE", "key": "pyrite/a.py", "count": 4}, "not below"),
        ({"path": PY, "name": "BASELINE", "key": "pyrite/z.py", "count": 0}, "no row"),
        ({"path": PY, "name": "ALLOWLIST", "key": ["x.py", "f"], "count": 1}, "only be deleted"),
        ({"path": "tests/other.py", "name": "X", "key": "k", "count": 0}, "not registered"),
    ],
)
def test_anything_but_a_lowering_is_refused_and_nothing_is_written(tree, record, message):
    with pytest.raises(tighten.TightenError, match=message):
        _run(tree, [record])
    assert (tree / PY).read_text(encoding="utf-8") == PY_SOURCE


def test_a_row_sharing_a_line_with_another_is_refused(tree):
    (tree / PY).write_text('BASELINE = {"a": 1, "b": 2}\nALLOWLIST = set()\n', encoding="utf-8")
    with pytest.raises(tighten.TightenError, match="shares a line"):
        _run(tree, [{"path": PY, "name": "BASELINE", "key": "a", "count": 0}])


def test_the_summary_names_each_row(tree):
    lines = _run(
        tree,
        [
            {"path": PY, "name": "BASELINE", "key": "pyrite/a.py", "count": 0},
            {"path": PY, "name": "BASELINE", "key": "pyrite/b.py", "count": 0},
        ],
    )
    assert any("pyrite/a.py" in line and "deleted" in line for line in lines)


def test_main_reads_jsonl_and_an_empty_file_changes_nothing(tree, capsys):
    slack = tree / "slack.jsonl"
    slack.write_text("", encoding="utf-8")
    assert tighten.main([str(slack), "--root", str(tree)]) == 0
    assert (tree / PY).read_text(encoding="utf-8") == PY_SOURCE
    record = {"path": "tests/production_wiring_baseline.txt", "name": "x", "key": [], "count": 0}
    slack.write_text(json.dumps(record) + "\n", encoding="utf-8")
    assert tighten.main([str(slack), "--root", str(tree)]) == 1
