"""`index health`, `orient` and `kb_orient` on `.kb/meta/` (#2569, ADR-0055 3a.1, 3a.4, 3a.7).

Pure reports: no row here changes the health status or the exit code. A KB
that has not opted in says one new thing, once, and only when a `.kb/meta/`
is there; everything else about it is unchanged.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from tests._kb_meta_inputs import INPUTS
from tests._world import build_world


def _vector(name: str) -> dict:
    """A rebuild vector's input, from its copy in ``tests/_kb_meta_inputs.py``."""
    return INPUTS[name]


def _kb(tmp_path: Path, kb_yaml: str, files: dict[str, str], ledgers: dict[str, str] | None):
    kb = tmp_path / "kb"
    kb.mkdir(parents=True)
    (kb / "kb.yaml").write_text(kb_yaml)
    for name, text in files.items():
        (kb / name).write_text(text)
    if ledgers is not None:
        (kb / ".kb" / "meta").mkdir(parents=True)
        for name, text in ledgers.items():
            (kb / ".kb" / "meta" / name).write_text(text)
    return kb


def _health(tmp_path: Path, kb: Path) -> tuple[int, dict]:
    world = build_world(tmp_path / "world", kbs=[KBConfig(name="kb", path=kb)])
    try:
        world.cli("index", "sync", "-k", "kb", "--no-embed")
        result = world.cli("index", "health", "-k", "kb", "--format", "json")
    finally:
        world.close()
    return result.exit_code, json.loads(result.stdout)


def _rows(report: dict, finding: str) -> list[dict]:
    return [r for r in report["checks"].get("kb_meta", []) if r["finding"] == finding]


SOURCE = _vector("source-attaches-by-url-and-hash")


@pytest.mark.control(reason="a KB with neither meta_fields nor .kb/meta/ reports as before")
def test_a_kb_with_no_meta_and_no_meta_dir_has_no_kb_meta_in_health(tmp_path):
    kb = _kb(tmp_path, "name: kb\n", {"river-survey.md": SOURCE["entry"]}, None)
    _, report = _health(tmp_path, kb)
    assert "kb_meta" not in report["checks"]


def test_a_meta_dir_on_a_kb_that_has_not_opted_in_is_said_once_and_changes_no_status(tmp_path):
    files = {"river-survey.md": SOURCE["entry"]}
    without = _kb(tmp_path / "a", "name: kb\n", files, None)
    with_it = _kb(tmp_path / "b", "name: kb\n", files, {"river-survey.jsonl": SOURCE["ledger"]})
    exit_a, a = _health(tmp_path / "a", without)
    exit_b, b = _health(tmp_path / "b", with_it)
    (row,) = b["checks"]["kb_meta"]
    assert row["finding"] == "not_opted_in" and row["files"] == 1
    assert exit_a == exit_b and a["status"] == b["status"]


def _opted(declared: list[str], extra: str = "") -> str:
    lines = "".join(f"      - {d}\n" for d in declared)
    return f"name: kb\n{extra}types:\n  source_note:\n    meta_fields:\n{lines}"


@pytest.mark.parametrize(
    ("vector", "finding", "ids"),
    [
        ("stale-claim-value-edited", "stale", ["r-1"]),
        ("orphaned-key", "orphaned", ["r-1"]),
        ("file-carries-the-sub-key", "both", None),
        ("file-null-wins", "both", None),
    ],
)
def test_health_reports_each_record_that_is_not_current_once(tmp_path, vector, finding, ids):
    given = _vector(vector)
    kb = _kb(
        tmp_path,
        _opted(given["declared"]),
        {"river-survey.md": given["entry"]},
        {"river-survey.jsonl": given["ledger"]},
    )
    code, report = _health(tmp_path, kb)
    (row,) = _rows(report, finding)
    assert row["id"] == "river-survey"
    if ids is not None:
        assert [r["id"] for r in row["items"]] == ids
    else:
        assert row["items"] == given["both"]


def test_a_kb_yaml_health_cannot_read_still_ends_in_a_report_with_the_other_kbs_meta(tmp_path):
    """A kb.yaml that is a socket raises KBUnreadableError, not
    KBConfigInvalidError. The kb_meta check reuses the schema health loaded
    once, so the report still prints and the opted-in KB's rows are in it."""
    given = _vector("orphaned-key")
    opted = _kb(
        tmp_path / "a",
        _opted(given["declared"]),
        {"river-survey.md": given["entry"]},
        {"river-survey.jsonl": given["ledger"]},
    )
    other = tmp_path / "b"
    other.mkdir()
    (other / "note.md").write_text("---\ntitle: Note\n---\nbody\n")
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("this platform has no Unix sockets")
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.bind(str(other / "kb.yaml"))
    except OSError as e:  # a path longer than sun_path holds
        pytest.skip(f"cannot bind a Unix socket at this path: {e}")
    finally:
        sock.close()
    world = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name="kb", path=opted), KBConfig(name="other", path=other)],
    )
    try:
        world.cli("index", "sync", "-k", "kb", "--no-embed")
        result = world.cli("index", "health", "--format", "json")
    finally:
        world.close()
    report = json.loads(result.stdout)
    assert [r["kb"] for r in _rows(report, "orphaned")] == ["kb"]


def test_health_reports_names_that_are_not_ledgers_and_ledgers_with_no_entry(tmp_path):
    boundary = (
        '{"id":"b","ts":"2026-02-01T09:00:00Z","author":"a","kind":"work_log",'
        '"target":"entry","note":"entry deleted","verdict":"deleted"}\n'
    )
    kb = _kb(
        tmp_path,
        _opted(["sources[].verified"]),
        {"river-survey.md": SOURCE["entry"]},
        {
            "river-survey.jsonl": SOURCE["ledger"],
            "notes%2fintro.jsonl": SOURCE["ledger"],
            "gone.jsonl": SOURCE["ledger"],
            "deleted.jsonl": SOURCE["ledger"] + boundary,
        },
    )
    code, report = _health(tmp_path, kb)
    assert [r["name"] for r in _rows(report, "not_a_ledger_name")] == ["notes%2fintro.jsonl"]
    # A deleted entry's ledger ends with its boundary: not reported (4.3).
    assert [r["name"] for r in _rows(report, "ledger_without_entry")] == ["gone.jsonl"]


def test_an_unknown_meta_format_version_is_reported_once(tmp_path):
    kb = _kb(
        tmp_path,
        _opted(["sources[].verified"], "meta_format_version: 7\n"),
        {"river-survey.md": SOURCE["entry"]},
        {"river-survey.jsonl": SOURCE["ledger"]},
    )
    _, report = _health(tmp_path, kb)
    (row,) = _rows(report, "unknown_meta_format_version")
    assert row["meta_format_version"] == 7


TASK = "---\nid: t1\ntype: task\ntitle: T\nstatus: open\n---\nDo it.\n"


def test_orient_kb_orient_and_health_name_the_list_in_effect_and_the_defaults_left_out(tmp_path):
    kb = _kb(
        tmp_path,
        "name: kb\nmeta_fields: defaults\ntypes:\n  task:\n    meta_fields:\n"
        "      - status_change_log\n      - revision_log\n  note: {}\n",
        {"t1.md": TASK, "n1.md": "---\nid: n1\ntype: note\ntitle: N\n---\nBody.\n"},
        None,
    )
    world = build_world(tmp_path / "world", kbs=[KBConfig(name="kb", path=kb)])
    try:
        world.cli("index", "sync", "-k", "kb", "--no-embed")
        cli = json.loads(world.cli("orient", "-k", "kb", "--format", "json").stdout)
        mcp = world.mcp()._dispatch_tool("kb_orient", {"kb_name": "kb"})
        health = json.loads(world.cli("index", "health", "-k", "kb", "--format", "json").stdout)
    finally:
        world.close()
    want_task = {
        "in_effect": ["revision_log", "status_change_log"],
        # ADR-0055 3a.1's task defaults less the two the list keeps, by hand.
        "defaults_left_out": [
            "agent_context",
            "checkpoints",
            "created_at",
            "evidence",
            "qa_assessments",
            "reviews",
            "updated_at",
        ],
    }
    want_note = {
        "in_effect": ["created_at", "qa_assessments", "reviews", "updated_at"],
        "defaults_left_out": [],
    }
    (row,) = _rows(health, "meta_fields")
    for shown in (cli["meta_fields"], mcp["meta_fields"], row["types"]):
        assert shown["task"] == want_task
        assert shown["note"] == want_note


def test_a_writer_name_a_type_list_keeps_is_in_effect_and_not_left_out(tmp_path):
    # #2628 delta read B1: after N6 writer names live in MetaSpec.writers, not
    # MetaSpec.whole; a kept writer name must not also be named as left out.
    kb = _kb(
        tmp_path,
        "name: kb\nmeta_fields: defaults\ntypes:\n  task:\n    meta_fields:\n"
        "      - status_change_log\n      - reviews\n",
        {"t1.md": TASK},
        None,
    )
    world = build_world(tmp_path / "world", kbs=[KBConfig(name="kb", path=kb)])
    try:
        world.cli("index", "sync", "-k", "kb", "--no-embed")
        cli = json.loads(world.cli("orient", "-k", "kb", "--format", "json").stdout)
        mcp = world.mcp()._dispatch_tool("kb_orient", {"kb_name": "kb"})
        health = json.loads(world.cli("index", "health", "-k", "kb", "--format", "json").stdout)
    finally:
        world.close()
    (row,) = _rows(health, "meta_fields")
    for shown in (cli["meta_fields"], mcp["meta_fields"], row["types"]):
        task = shown["task"]
        assert task["in_effect"] == ["reviews", "status_change_log"]
        assert "reviews" not in task["defaults_left_out"]
        assert "status_change_log" not in task["defaults_left_out"]


@pytest.mark.control(reason="orient on a KB that has not opted in shows nothing new")
def test_orient_on_a_kb_that_has_not_opted_in_has_no_meta_fields(tmp_path):
    kb = _kb(tmp_path, "name: kb\n", {"t1.md": TASK}, None)
    world = build_world(tmp_path / "world", kbs=[KBConfig(name="kb", path=kb)])
    try:
        cli = json.loads(world.cli("orient", "-k", "kb", "--format", "json").stdout)
    finally:
        world.close()
    assert "meta_fields" not in cli
