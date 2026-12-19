"""The one writer under ``.kb/meta/``: ``storage.meta_append`` (#2571, ADR-0055 3.2).

Expected values are written by hand from the ADR: one compact JSON object per
line, appended, never rewritten; the envelope's six required keys; the
refusals (unknown layout version, ids that share a ledger by case, a record
the format does not allow, a ledger that is not a regular file inside the
KB). The last test reads the source tree: nothing else in Pyrite opens a file
under ``.kb/meta/`` for writing.
"""

from __future__ import annotations

import ast
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from pyrite.schema.meta_ledger import parse_ledger
from pyrite.storage.meta_append import MetaWriteRefusedError, append_records

REPO = Path(__file__).resolve().parents[1]
SCHEMA = SimpleNamespace(meta_format_version=None)
WORK = {
    "author": "pyrite",
    "kind": "work_log",
    "target": "entry",
    "note": "moved",
    "data": {"source_key": "status_change_log", "value": {"to": "done"}},
}


def _ledger(kb: Path, name: str = "t1.jsonl") -> Path:
    return kb / ".kb" / "meta" / name


def test_records_are_appended_as_compact_lines_with_id_and_ts_filled(tmp_path):
    written = append_records(tmp_path, SCHEMA, "t1", [WORK, {**WORK, "id": "r-own"}])
    text = _ledger(tmp_path).read_text(encoding="utf-8")
    lines = text.split("\n")
    assert lines[-1] == "" and len(lines) == 3
    first = json.loads(lines[0])
    assert first["id"].startswith("r-") and first["ts"].endswith("Z")
    assert json.loads(lines[1])["id"] == "r-own"
    assert lines[0] == json.dumps(first, ensure_ascii=False, separators=(",", ":"))
    assert [r["id"] for r in written] == [first["id"], "r-own"]


def test_a_second_append_keeps_every_byte_already_there(tmp_path):
    append_records(tmp_path, SCHEMA, "t1", [WORK])
    before = _ledger(tmp_path).read_bytes()
    append_records(tmp_path, SCHEMA, "t1", [{**WORK, "note": "é"}])
    after = _ledger(tmp_path).read_bytes()
    assert after.startswith(before) and len(after) > len(before)
    assert "é".encode() in after  # UTF-8, not \\u escapes


def test_a_torn_last_line_is_closed_before_the_new_record(tmp_path):
    """A crash mid-write leaves a line with no newline. The next append never
    glues its record onto it: the torn line is skipped by a reader, the new
    record reads."""
    ledger = _ledger(tmp_path)
    ledger.parent.mkdir(parents=True)
    ledger.write_bytes(b'{"id":"r-torn","ts":"2026')
    append_records(tmp_path, SCHEMA, "t1", [{**WORK, "id": "r-new"}])
    data = ledger.read_bytes()
    assert data.startswith(b'{"id":"r-torn","ts":"2026\n')
    records, skipped = parse_ledger(data.decode())
    assert [r["id"] for r in records] == ["r-new"]
    assert skipped == [{"line": 1, "reason": "not_json"}]


def test_the_ledger_name_is_the_encoded_id(tmp_path):
    append_records(tmp_path, SCHEMA, "notes/100%", [WORK])
    assert _ledger(tmp_path, "notes%2F100%25.jsonl").is_file()


def test_nothing_to_append_makes_no_file(tmp_path):
    assert append_records(tmp_path, SCHEMA, "t1", []) == []
    assert not (tmp_path / ".kb").exists()


@pytest.mark.parametrize("version", [2, "1", 1.0, True])
def test_an_unknown_meta_format_version_is_refused_and_nothing_is_written(tmp_path, version):
    with pytest.raises(MetaWriteRefusedError) as e:
        append_records(tmp_path, SimpleNamespace(meta_format_version=version), "t1", [WORK])
    assert e.value.reason == "unknown_meta_format_version"
    assert not (tmp_path / ".kb").exists()


def test_ids_that_share_a_ledger_by_case_are_refused(tmp_path):
    with pytest.raises(MetaWriteRefusedError) as e:
        append_records(tmp_path, SCHEMA, "River", [WORK], live_ids=["River", "river", "other"])
    assert e.value.reason == "shared_by_case"
    assert "river" in str(e.value)
    assert not (tmp_path / ".kb").exists()


@pytest.mark.control(reason="the entry's own id among the live ids is not a twin")
def test_the_entry_itself_among_the_live_ids_is_not_a_twin(tmp_path):
    append_records(tmp_path, SCHEMA, "river", [WORK], live_ids=["river"])
    assert _ledger(tmp_path, "river.jsonl").is_file()


@pytest.mark.parametrize(
    ("record", "words"),
    [
        ({k: v for k, v in WORK.items() if k != "note"}, "`note` is required"),
        ({**WORK, "author": 3}, "`author` is required"),
        ({**WORK, "extra": 1}, "not an envelope key: extra"),
        ({**WORK, "kind": "gossip"}, "`kind`"),
        ({**WORK, "target": "somewhere"}, "`target`"),
        ({**WORK, "data": [1]}, "`data` must be an object"),
        (
            {**WORK, "target": "field:sources", "data": {"source_key": "sources"}},
            "carries `value_hash`",
        ),
        (
            {**WORK, "source_ref": "https://x", "data": {"source_key": "sources", "verified": 1}},
            "carries `value_hash`",
        ),
        ({**WORK, "kind": "review", "data": {}}, "carries `value_hash`"),
        ({**WORK, "value_hash": "md5:00"}, "`sha256:`"),
        ({**WORK, "data": {"x": float("nan")}}, "not JSON"),
    ],
)
def test_a_record_the_format_does_not_allow_is_refused_and_nothing_is_written(
    tmp_path, record, words
):
    with pytest.raises(MetaWriteRefusedError) as e:
        append_records(tmp_path, SCHEMA, "t1", [WORK, record])
    assert e.value.reason == "bad_record"
    assert words in str(e.value)
    assert not (tmp_path / ".kb").exists()  # the good first record was not written either


def test_a_meta_dir_linked_out_of_the_kb_is_refused(tmp_path):
    kb, outside = tmp_path / "kb", tmp_path / "outside"
    (kb / ".kb").mkdir(parents=True)
    outside.mkdir()
    os.symlink(outside, kb / ".kb" / "meta")
    with pytest.raises(MetaWriteRefusedError) as e:
        append_records(kb, SCHEMA, "t1", [WORK])
    assert e.value.reason == "not_a_ledger_file"
    assert list(outside.iterdir()) == []


def test_a_ledger_that_is_a_link_is_refused(tmp_path):
    target = tmp_path / "elsewhere.jsonl"
    target.write_text("")
    ledger = _ledger(tmp_path)
    ledger.parent.mkdir(parents=True)
    os.symlink(target, ledger)
    with pytest.raises(MetaWriteRefusedError):
        append_records(tmp_path, SCHEMA, "t1", [WORK])
    assert target.read_text() == ""


def test_a_ledger_with_a_second_hard_link_is_refused(tmp_path):
    ledger = _ledger(tmp_path)
    ledger.parent.mkdir(parents=True)
    ledger.write_text("")
    os.link(ledger, tmp_path / "other-name")
    with pytest.raises(MetaWriteRefusedError) as e:
        append_records(tmp_path, SCHEMA, "t1", [WORK])
    assert e.value.reason == "not_a_ledger_file"
    assert ledger.read_text() == ""


def test_appends_from_many_threads_all_land_as_whole_lines(tmp_path):
    def worker(n: int) -> None:
        for i in range(25):
            append_records(tmp_path, SCHEMA, "t1", [{**WORK, "id": f"r-{n}-{i}"}] * 1)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    records, skipped = parse_ledger(_ledger(tmp_path).read_text(encoding="utf-8"))
    assert skipped == []
    assert sorted(r["id"] for r in records) == sorted(
        f"r-{n}-{i}" for n in range(4) for i in range(25)
    )


# --- the guard: append_records is the only writer under .kb/meta/ -------------------

#: Modules that may name the ledger directory at all: the reader (which
#: writes nothing; checked below) and the writer.
_MAY_NAME_THE_DIR = {"pyrite/schema/meta_ledger.py", "pyrite/storage/meta_append.py"}
_WRITE_CALLS = {
    "write_text",
    "write_bytes",
    "write",
    "mkdir",
    "makedirs",
    "touch",
    "unlink",
    "rmtree",
    "symlink",
    "truncate",
    "make_dirs",
    "atomic_write_text",
}


def _sources() -> list[Path]:
    out = sorted((REPO / "pyrite").rglob("*.py"))
    for ext in sorted((REPO / "extensions").glob("*/src")):
        out += sorted(ext.rglob("*.py"))
    return out


def _names_the_meta_dir(tree: ast.AST) -> bool:
    """A string ``".kb/meta"``, the pair ``".kb", "meta"`` in one call or
    tuple, or a use of ``META_DIR`` / ``ledger_dir``."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            # a path built from it, not prose that mentions it
            if node.value.startswith((".kb/meta", ".kb\\meta")):
                return True
        if isinstance(node, ast.Name | ast.Attribute):
            name = node.id if isinstance(node, ast.Name) else node.attr
            if name in ("META_DIR", "ledger_dir"):
                return True
        if isinstance(node, ast.Call | ast.Tuple | ast.List):
            parts = node.args if isinstance(node, ast.Call) else node.elts
            texts = [p.value for p in parts if isinstance(p, ast.Constant)]
            if ".kb" in texts and "meta" in texts:
                return True
    return False


def test_no_other_module_names_the_meta_dir():
    """Docstrings and comments aside, only the reader and the writer name
    ``.kb/meta``: any other module that builds a path into it is a second
    writer in the making."""
    offenders = []
    for path in _sources():
        rel = path.relative_to(REPO).as_posix()
        if rel in _MAY_NAME_THE_DIR:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):  # docstrings are not paths
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                node.value = ast.Constant(value=None)
        if _names_the_meta_dir(tree):
            offenders.append(rel)
    assert offenders == [], f"only storage/meta_append.py writes under .kb/meta/: {offenders}"


def test_the_reader_writes_nothing():
    """``schema/meta_ledger.py`` names the directory to read it; it calls no
    write, open-for-write or directory-making function."""
    tree = ast.parse((REPO / "pyrite/schema/meta_ledger.py").read_text(encoding="utf-8"))
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            if name in _WRITE_CALLS:
                calls.append(name)
            owner = getattr(fn.value, "id", None) if isinstance(fn, ast.Attribute) else None
            if owner in ("os", "shutil") and name in ("rename", "replace", "remove", "link"):
                calls.append(f"{owner}.{name}")
            if name in ("open", "fdopen") and any(
                isinstance(a, ast.Constant)
                and isinstance(a.value, str)
                and set(a.value) & set("wax+")
                for a in node.args[1:2]
            ):
                calls.append("open for writing")
            if (
                isinstance(fn, ast.Attribute)
                and fn.attr == "open"
                and any(
                    isinstance(a, ast.Attribute) and a.attr in ("O_WRONLY", "O_RDWR", "O_CREAT")
                    for a in ast.walk(node)
                )
            ):
                calls.append("os.open for writing")
    assert calls == []
