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
        ({**WORK, "value_hash": "sha256:00"}, "64 lowercase hex digits"),
        ({**WORK, "value_hash": "sha256:" + "A" * 64}, "64 lowercase hex digits"),
        # `data.value` exempts only a whole-field record (S1): about the
        # entry, a kind that does not judge, naming its field.
        ({**WORK, "kind": "review", "data": {"value": 1}}, "carries `value_hash`"),
        ({**WORK, "target": "field:title", "data": {"value": "x"}}, "carries `value_hash`"),
        (
            {**WORK, "target": "field:title", "data": {"source_key": "title", "value": "x"}},
            "carries `value_hash`",
        ),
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
    # The barrier lines the four first appends up, so they race to make
    # .kb, .kb/meta and the ledger itself (#2663: on macOS the losers of the
    # ledger's create used to fail with ENOENT, in every run).
    start = threading.Barrier(4, timeout=30)
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        start.wait()
        try:
            for i in range(25):
                append_records(tmp_path, SCHEMA, "t1", [{**WORK, "id": f"r-{n}-{i}"}] * 1)
        except BaseException as e:  # reported below, not lost in the thread
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    assert errors == []
    records, skipped = parse_ledger(_ledger(tmp_path).read_text(encoding="utf-8"))
    assert skipped == []
    assert sorted(r["id"] for r in records) == sorted(
        f"r-{n}-{i}" for n in range(4) for i in range(25)
    )


def test_a_ledger_another_writer_creates_first_still_takes_this_append(tmp_path, monkeypatch):
    """#2663: two writers making one entry's first append race to create its
    ledger. On macOS (APFS), a non-exclusive ``O_CREAT`` open through a
    folder descriptor that loses that race fails with ENOENT, though the
    file now exists (checked 2026-12-21: 4 threads or 4 processes, every
    trial; never with ``O_EXCL``, never for a file that already exists).
    This test plays the kernel on any OS: whenever the append asks to
    create the ledger, another writer has just made it, and a
    non-exclusive create fails as macOS fails it. The append must still
    land, whole, after the other writer's line."""
    append_records(tmp_path, SCHEMA, "t0", [WORK])  # .kb/meta exists already
    real_open = os.open
    other = json.dumps({**WORK, "id": "r-other", "ts": "2026-12-21T00:00:00Z"}) + "\n"

    def losing_the_race(path, flags, *a, **kw):
        if str(path).endswith("t1.jsonl") and flags & os.O_CREAT:
            if not _ledger(tmp_path).exists():
                _ledger(tmp_path).write_text(other, encoding="utf-8")
                if not flags & os.O_EXCL:
                    raise FileNotFoundError(2, "No such file or directory", str(path))
        return real_open(path, flags, *a, **kw)

    monkeypatch.setattr(os, "open", losing_the_race)
    append_records(tmp_path, SCHEMA, "t1", [{**WORK, "id": "r-mine"}])
    monkeypatch.undo()
    records, skipped = parse_ledger(_ledger(tmp_path).read_text(encoding="utf-8"))
    assert skipped == []
    assert [r["id"] for r in records] == ["r-other", "r-mine"]


# --- the guard: append_records is the only writer under .kb/meta/ -------------------

#: Modules that may name the ledger directory at all: the reader (which
#: writes nothing; checked below), the writer, and ``KBFiles``, which names it
#: only to refuse every other write there (the runtime guard, tested below).
_MAY_NAME_THE_DIR = {
    "pyrite/schema/meta_ledger.py",
    "pyrite/storage/meta_append.py",
    "pyrite/utils/kb_files.py",
}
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


def _path_constants(node: ast.AST) -> list[str]:
    """The string constants of a ``/`` chain (``root / ".kb" / "meta"``) or a
    ``+`` chain, in order."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div | ast.Add):
        return _path_constants(node.left) + _path_constants(node.right)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    return []


def _names_the_meta_dir(tree: ast.AST) -> bool:
    """A string ``".kb/meta"``, the pair ``".kb", "meta"`` in one call,
    tuple or ``/`` chain, an f-string that builds ``.kb/meta``, or a use of
    ``META_DIR`` / ``ledger_dir``."""
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp):
            texts = [t.strip("/\\") for t in _path_constants(node)]
            if ".kb" in texts and "meta" in texts:
                return True
            if any(t.startswith((".kb/meta", ".kb\\meta")) for t in texts):
                return True
        if isinstance(node, ast.JoinedStr):
            literal = "".join(
                v.value
                for v in node.values
                if isinstance(v, ast.Constant) and isinstance(v.value, str)
            )
            if "/.kb/meta" in literal or literal.startswith(".kb/meta"):
                return True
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


@pytest.mark.parametrize(
    "source",
    [
        'p = root / ".kb" / "meta" / name',
        'p = root / ".kb/meta" / name',
        'p = os.path.join(root, ".kb", "meta", name)',
        'p = Path(root, ".kb", "meta")',
        'p = f"{root}/.kb/meta/{name}"',
        'p = root + "/.kb" + "/meta"',
        'p = (".kb", "meta")',
    ],
)
def test_the_source_guard_catches_each_spelling(source):
    """S3: every ordinary way to build a path into the ledger folder."""
    assert _names_the_meta_dir(ast.parse(source))


def test_no_module_but_the_writer_passes_ledger_true():
    """``KBFiles.folder(..., ledger=True)`` is the runtime guard's one way
    through; only the ledger writer takes it."""
    offenders = []
    for path in _sources():
        rel = path.relative_to(REPO).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and any(k.arg == "ledger" for k in node.keywords):
                fn = node.func
                if isinstance(fn, ast.Attribute) and fn.attr == "folder":
                    offenders.append(rel)
    assert offenders == ["pyrite/storage/meta_append.py"]


@pytest.mark.parametrize(
    "spell",
    [
        lambda kb: kb / ".kb" / "meta" / "t1.jsonl",
        lambda kb: os.path.join(str(kb), ".kb", "meta", "t1.jsonl"),
        lambda kb: ".kb/meta/t1.jsonl",
        lambda kb: kb / ".kb" / "alias" / "t1.jsonl",  # a folder linked to meta
        lambda kb: kb / ".kb" / "meta" / ".." / "meta" / "t1.jsonl",
    ],
)
def test_kb_files_refuses_every_write_that_resolves_under_the_ledger_dir(tmp_path, spell):
    """S3, the guard on the resolved path: a write through ``KBFiles`` that
    lands under ``.kb/meta/`` is refused, however the path was spelled."""
    from pyrite.utils.kb_files import ABSENT, KBFiles, KBLedgerDirWriteError

    append_records(tmp_path, SCHEMA, "t1", [WORK])
    os.symlink("meta", tmp_path / ".kb" / "alias")
    before = _ledger(tmp_path).read_bytes()
    files = KBFiles(tmp_path)
    path = spell(tmp_path)
    for attempt in (
        lambda: files.write_bytes(path, b"x", expect=before),
        lambda: files.write_bytes(Path(str(path)).with_name("new.jsonl"), b"x", expect=ABSENT),
        lambda: files.unlink(path),
        lambda: files.require_writable(path),
        lambda: files.require_removable(path),
        lambda: files.make_dirs(Path(str(path)).parent / "sub"),
        lambda: files.move(path, tmp_path / "out.jsonl"),
        lambda: files.move(tmp_path / ".kb" / "nothing", path),
    ):
        with pytest.raises(KBLedgerDirWriteError):
            attempt()
    assert _ledger(tmp_path).read_bytes() == before
    assert not (tmp_path / "out.jsonl").exists()


@pytest.mark.control(reason="reads and writes beside the ledger folder stay allowed")
def test_kb_files_still_reads_the_ledger_and_writes_beside_it(tmp_path):
    from pyrite.utils.kb_files import ABSENT, KBFiles

    append_records(tmp_path, SCHEMA, "t1", [WORK])
    files = KBFiles(tmp_path)
    assert files.read_bytes(_ledger(tmp_path)) == _ledger(tmp_path).read_bytes()
    files.write_bytes(tmp_path / ".kb" / "other.txt", b"x", expect=ABSENT)
    assert (tmp_path / ".kb" / "other.txt").read_bytes() == b"x"


def test_an_append_opens_the_ledger_once(tmp_path, monkeypatch):
    """N2: the torn-line check reads through the descriptor the append
    writes through, so no other file can be swapped in between."""
    append_records(tmp_path, SCHEMA, "t1", [WORK])
    real_open = os.open
    opened: list[str] = []

    def counting(path, *a, **kw):
        if str(path).endswith("t1.jsonl"):
            opened.append(str(path))
        return real_open(path, *a, **kw)

    monkeypatch.setattr(os, "open", counting)
    append_records(tmp_path, SCHEMA, "t1", [WORK])
    assert len(opened) == 1


def test_a_new_ledger_folder_is_synced_into_its_parent(tmp_path, monkeypatch):
    """N3: when the append makes ``.kb`` and ``.kb/meta``, each new folder's
    parent is fsynced too, so the folders survive a crash."""
    real_fsync = os.fsync
    synced: list[str] = []

    def recording(fd):
        synced.append(os.path.realpath(f"/proc/self/fd/{fd}"))
        return real_fsync(fd)

    if not os.path.isdir("/proc/self/fd"):
        pytest.skip("needs /proc to name a descriptor")
    monkeypatch.setattr(os, "fsync", recording)
    append_records(tmp_path, SCHEMA, "t1", [WORK])
    root = os.path.realpath(tmp_path)
    assert root in synced
    assert os.path.join(root, ".kb") in synced
    assert os.path.join(root, ".kb", "meta") in synced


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
