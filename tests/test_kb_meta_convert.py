"""``pyrite kb meta move`` and ``pyrite kb meta inline`` (#2571, ADR-0055 3a.7).

Each test drives the CLI against a KB in its own git repository. Expected
values are written by hand from the entry below: what moves is what kb.yaml
declares, and "back as it was" is the original file's bytes.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from tests._world import build_world

ENTRY = """---
id: river-survey
type: source_note
title: River survey
created_at: 2026-01-02T03:04:05Z
review_note: 'checked twice'
status_change_log:
  - at: '2026-01-02T03:04:05Z'
    to: draft
sources:
  - url: https://example.org/report
    title: Field report
    verified: true  # by hand
    verified_date: 2026-02-01
  - title: Notebook
    verified: false
provenance:
  by: ana
  agent_confidence: 0.8
claims:
  - id: k1
    value: high
    outcome: verified
summary: kept here
---
The river rose.
"""

#: What moves, by hand: the declared fields the file carries, timestamps left.
MOVED = [
    "review_note",
    "status_change_log",
    "sources[0].verified",
    "sources[0].verified_date",
    "sources[1].verified",
    "provenance.agent_confidence",
    "claims[0].outcome",
]

DECLARING = """name: kb
types:
  source_note:
    meta_fields:
      - created_at
      - review_note
      - status_change_log
      - sources[].verified
      - sources[].verified_date
      - provenance.agent_confidence
      - claims[].outcome
"""

#: The file after a move, by hand: every declared key gone but created_at.
AFTER_MOVE = """---
id: river-survey
type: source_note
title: River survey
created_at: 2026-01-02T03:04:05Z
sources:
  - url: https://example.org/report
    title: Field report
  - title: Notebook
provenance:
  by: ana
claims:
  - id: k1
    value: high
summary: kept here
---
The river rose.
"""


def _git(kb: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
        cwd=kb,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return out.stdout


@pytest.fixture
def kb_world(tmp_path, monkeypatch):
    for var, value in {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.org",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.org",
    }.items():
        monkeypatch.setenv(var, value)

    def make(*, kb_yaml: str = DECLARING, entry: str = ENTRY, git: bool = True, **kb_kw):
        kb = tmp_path / "kb"
        kb.mkdir()
        (kb / "kb.yaml").write_text(kb_yaml)
        (kb / "river-survey.md").write_text(entry)
        if git:
            _git(kb, "init", "-q")
            _git(kb, "add", "kb.yaml", "river-survey.md")
            _git(kb, "commit", "-q", "-m", "start")
        world = build_world(tmp_path / "world", kbs=[KBConfig(name="kb", path=kb, **kb_kw)])
        made.append(world)
        return world, kb

    made: list = []
    yield make
    for world in made:
        world.close()


def _run(world, *args: str):
    result = world.cli("kb", "meta", *args, "-k", "kb", "--format", "json")
    data = json.loads(result.stdout) if result.stdout.strip() else None
    return result, data


def _ledger(kb: Path) -> list[dict]:
    path = kb / ".kb" / "meta" / "river-survey.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _commits(kb: Path) -> int:
    return int(_git(kb, "rev-list", "--count", "HEAD").strip())


# --- move --------------------------------------------------------------------


def test_a_dry_run_reports_the_move_and_writes_nothing(kb_world):
    world, kb = kb_world()
    result, data = _run(world, "move", "--dry-run")
    assert result.exit_code == 0, result.output
    assert data["dry_run"] is True
    assert sorted(data["entries"][0]["fields"]) == sorted(MOVED)
    assert data["fields"]["sources[].verified"] == {"entries": 1, "values": 2}
    assert data["fields"]["review_note"] == {"entries": 1, "values": 1}
    assert (kb / "river-survey.md").read_text() == ENTRY
    assert not (kb / ".kb").exists()
    assert _commits(kb) == 1
    assert data["committed"] is None


def test_move_takes_the_declared_meta_out_of_the_file_as_one_commit(kb_world):
    world, kb = kb_world()
    result, data = _run(world, "move")
    assert result.exit_code == 0, result.output
    assert (kb / "river-survey.md").read_text() == AFTER_MOVE
    assert _commits(kb) == 2
    assert _git(kb, "status", "--porcelain") == ""
    assert sorted(_git(kb, "show", "--name-only", "--format=", "HEAD").split()) == [
        ".kb/meta/river-survey.jsonl",
        "river-survey.md",
    ]
    assert data["committed"]["commit"]
    records = _ledger(kb)
    by_key = {r["data"]["source_key"]: r for r in records if "source_ref" not in r}
    assert by_key["review_note"]["data"]["value"] == "checked twice"
    assert by_key["review_note"]["data"]["shape"] == "value"
    # A list is one record per item, with no shape (ADR-0055 3.2, ruling 1).
    assert by_key["status_change_log"]["data"]["value"] == {
        "at": "2026-01-02T03:04:05Z",
        "to": "draft",
    }
    assert "shape" not in by_key["status_change_log"]["data"]
    sources = [r for r in records if r.get("source_ref")]
    assert [(r["source_ref"], r["data"]["verified"]) for r in sources] == [
        ("https://example.org/report", True),
        ("Notebook", False),
    ]


def test_after_a_move_a_read_gives_the_moved_values(kb_world):
    world, kb = kb_world()
    _run(world, "move")
    got = world.cli("get", "river-survey", "-k", "kb", "--format", "json")
    assert got.exit_code == 0, got.output
    meta = json.loads(got.stdout)["kb_meta"]
    fields = meta["fields"]
    assert fields["review_note"] == "checked twice"
    assert fields["status_change_log"] == [{"at": "2026-01-02T03:04:05Z", "to": "draft"}]
    assert fields["sources"] == [
        {"verified": True, "verified_date": "2026-02-01"},
        {"verified": False},
    ]
    assert fields["provenance"] == {"agent_confidence": 0.8}
    assert fields["claims"] == [{"outcome": "verified"}]
    assert meta["stale"] == [] and meta["orphaned"] == [] and meta["both"] == []


TASK_KB = """name: kb
types:
  task:
    meta_fields:
      - status_change_log
      - evidence
      - agent_context
"""

TASK_ENTRY = """---
id: river-survey
type: task
title: Survey the river
status: done
status_change_log:
  - from: todo
    to: in_progress
    at: '2026-01-02T03:04:05Z'
  - from: in_progress  # picked up
    to: done
    at: '2026-01-03T03:04:05Z'
evidence: []
agent_context:
  model: m-1
---
Done.
"""


def test_a_list_field_moves_one_record_per_item_and_inlines_in_order(kb_world):
    """Ruling 1 (2026-12-20) and S-4: a task's status_change_log is written
    one work_log record per transition, the shape ADR-0055 3.2 and decision 10
    give it and #2570 appends, never one record holding the list. A value
    that is not a list keeps `shape: "value"`. An empty list has no items and
    stays in the file, `kept`. Inline restores the transitions in order, byte
    for byte."""
    world, kb = kb_world(kb_yaml=TASK_KB, entry=TASK_ENTRY)
    result, data = _run(world, "move")
    assert result.exit_code == 0, result.output
    assert [(k["field"], k["reason"]) for k in data["kept"]] == [("evidence", "empty_list")]
    log = [r for r in _ledger(kb) if r["data"]["source_key"] == "status_change_log"]
    assert [r["data"]["value"] for r in log] == [
        {"from": "todo", "to": "in_progress", "at": "2026-01-02T03:04:05Z"},
        {"from": "in_progress", "to": "done", "at": "2026-01-03T03:04:05Z"},
    ]
    assert all(r["kind"] == "work_log" and r["target"] == "entry" for r in log)
    assert all("shape" not in r["data"] and "value_hash" not in r for r in log)
    (context,) = [r for r in _ledger(kb) if r["data"]["source_key"] == "agent_context"]
    assert context["data"]["shape"] == "value"
    assert context["data"]["value"] == {"model": "m-1"}
    fm = _frontmatter(kb)
    assert "status_change_log" not in fm and "agent_context" not in fm
    assert fm["evidence"] == []
    meta = _read_meta(world)
    assert [t["to"] for t in meta["fields"]["status_change_log"]] == ["in_progress", "done"]
    result, data = _run(world, "inline")
    assert result.exit_code == 0, result.output
    assert data["stale"] == [] and data["skipped"] == []
    assert (kb / "river-survey.md").read_text() == TASK_ENTRY
    marker = _ledger(kb)[-1]
    assert marker["data"]["inlined"] == [r["id"] for r in _ledger(kb)[:-1]]


def test_a_timestamp_stays_in_the_file_and_is_reported_kept(kb_world):
    world, kb = kb_world()
    _result, data = _run(world, "move")
    assert [(k["field"], k["reason"]) for k in data["kept"]] == [("created_at", "timestamp")]
    assert "created_at: 2026-01-02T03:04:05Z" in (kb / "river-survey.md").read_text()


def test_a_kb_with_no_meta_fields_is_refused_and_named_the_opt_in(kb_world):
    world, kb = kb_world(kb_yaml="name: kb\n")
    result, data = _run(world, "move", "--dry-run")
    assert result.exit_code == 1
    assert "meta_fields: defaults" in data["suggestion"]
    assert data["error_code"] == "VALIDATION_FAILED"
    assert (kb / "river-survey.md").read_text() == ENTRY
    assert not (kb / ".kb").exists()


def test_an_unknown_meta_format_version_is_refused(kb_world):
    world, kb = kb_world(kb_yaml=DECLARING + "meta_format_version: 2\n")
    result, _data = _run(world, "move")
    assert result.exit_code == 1
    assert (kb / "river-survey.md").read_text() == ENTRY


def test_a_read_only_kb_is_refused(kb_world):
    world, kb = kb_world(read_only=True)
    result, data = _run(world, "move")
    assert result.exit_code == 1
    assert data["error_code"] == "KB_READ_ONLY"
    assert (kb / "river-survey.md").read_text() == ENTRY


def test_a_file_with_uncommitted_changes_refuses_the_run(kb_world):
    world, kb = kb_world()
    dirty = ENTRY.replace("The river rose.", "The river rose again.")
    (kb / "river-survey.md").write_text(dirty)
    result, data = _run(world, "move")
    assert result.exit_code == 1
    assert data["error_code"] == "VALIDATION_FAILED"
    assert "river-survey.md" in data["error"]
    assert (kb / "river-survey.md").read_text() == dirty
    assert not (kb / ".kb").exists()
    assert _commits(kb) == 1


def test_a_dry_run_refuses_as_the_real_run_would(kb_world):
    world, kb = kb_world()
    (kb / "river-survey.md").write_text(ENTRY + "\nMore.\n")
    result, data = _run(world, "move", "--dry-run")
    assert result.exit_code == 1
    assert data["error_code"] == "VALIDATION_FAILED"


def test_a_dirty_ledger_refuses_the_run(kb_world):
    world, kb = kb_world()
    _run(world, "move")
    with (kb / ".kb" / "meta" / "river-survey.jsonl").open("a") as f:
        f.write("\n")
    result, data = _run(world, "inline")
    assert result.exit_code == 1
    assert ".kb/meta/river-survey.jsonl" in data["error"]
    assert (kb / "river-survey.md").read_text() == AFTER_MOVE


def test_no_commit_writes_the_files_and_leaves_them_to_commit(kb_world):
    world, kb = kb_world()
    result, data = _run(world, "move", "--no-commit")
    assert result.exit_code == 0, result.output
    assert data["committed"] is None
    assert (kb / "river-survey.md").read_text() == AFTER_MOVE
    assert _commits(kb) == 1
    assert sorted(_git(kb, "status", "--porcelain", "--untracked-files=all").splitlines()) == [
        " M river-survey.md",
        "?? .kb/meta/river-survey.jsonl",
    ]


def test_outside_git_a_commit_is_refused_and_no_commit_runs(kb_world):
    world, kb = kb_world(git=False)
    result, data = _run(world, "move")
    assert result.exit_code == 1
    assert data["error_code"] == "NOT_A_GIT_REPO"
    assert "--no-commit" in data["suggestion"]
    assert (kb / "river-survey.md").read_text() == ENTRY
    result, _data = _run(world, "move", "--no-commit")
    assert result.exit_code == 0, result.output
    assert (kb / "river-survey.md").read_text() == AFTER_MOVE


def test_an_item_with_no_key_or_a_twin_is_skipped_and_reported(kb_world):
    entry = ENTRY.replace(
        "  - title: Notebook\n    verified: false\n",
        "  - quote: no key at all\n    verified: false\n"
        "  - url: https://example.org/twin\n    verified: true\n"
        "  - url: https://example.org/twin\n    verified: true\n",
    )
    world, kb = kb_world(entry=entry)
    result, data = _run(world, "move")
    assert result.exit_code == 3, result.output  # some moved, some skipped
    reasons = sorted((s["field"], s["reason"]) for s in data["skipped"])
    assert reasons == [
        ("sources[1]", "no_key"),
        ("sources[2]", "duplicate"),
        ("sources[3]", "duplicate"),
    ]
    text = (kb / "river-survey.md").read_text()
    assert text.count("verified: true") == 2 and "verified: false" in text


def test_type_and_field_filters_narrow_the_move(kb_world):
    world, kb = kb_world()
    _result, data = _run(world, "move", "--field", "sources[].verified", "--dry-run")
    assert data["entries"][0]["fields"] == ["sources[0].verified", "sources[1].verified"]
    _result, data = _run(world, "move", "--type", "other_type", "--dry-run")
    assert data["entries"] == []


def test_a_second_move_moves_nothing(kb_world):
    world, kb = kb_world()
    _run(world, "move")
    result, data = _run(world, "move")
    assert result.exit_code == 0, result.output
    assert data["entries"] == [] and data["committed"] is None
    assert _commits(kb) == 2


# --- inline ------------------------------------------------------------------


def test_move_then_inline_gives_the_file_back_byte_for_byte(kb_world):
    world, kb = kb_world()
    _run(world, "move")
    result, data = _run(world, "inline")
    assert result.exit_code == 0, result.output
    assert (kb / "river-survey.md").read_bytes() == ENTRY.encode()
    assert _commits(kb) == 3
    assert _git(kb, "status", "--porcelain") == ""
    marker = _ledger(kb)[-1]
    assert marker["verdict"] == "inlined" and marker["kind"] == "work_log"
    moved_ids = [r["id"] for r in _ledger(kb)[:-1]]
    assert marker["data"]["inlined"] == moved_ids
    assert sorted(data["entries"][0]["fields"]) == sorted(MOVED)


def test_after_inline_the_records_read_as_history(kb_world):
    world, kb = kb_world()
    _run(world, "move")
    _run(world, "inline")
    got = world.cli("get", "river-survey", "-k", "kb", "--format", "json")
    meta = json.loads(got.stdout)["kb_meta"]
    assert meta["fields"] == {}
    assert meta["both"] == []
    inlined = [r for r in meta["records"] if r.get("inlined_by")]
    assert len(inlined) == 6  # 2 whole fields, 2 sources, 1 step, 1 mapping
    # And a move after an inline moves them again.
    result, data = _run(world, "move")
    assert result.exit_code == 0, result.output
    assert (kb / "river-survey.md").read_text() == AFTER_MOVE


def test_inline_after_an_edit_puts_the_values_back_by_value(kb_world):
    world, kb = kb_world()
    _run(world, "move")
    edited = AFTER_MOVE.replace("summary: kept here\n", "")
    (kb / "river-survey.md").write_text(edited)
    _git(kb, "commit", "-qam", "edit")
    result, _data = _run(world, "inline")
    assert result.exit_code == 0, result.output
    got = world.cli("get", "river-survey", "-k", "kb", "--format", "json")
    entry = json.loads(got.stdout)
    assert entry["metadata"].get("review_note", entry.get("review_note")) == "checked twice"
    text = (kb / "river-survey.md").read_text()
    assert "verified: true  # by hand" in text
    assert "agent_confidence: 0.8" in text
    assert "summary" not in text


def test_stale_and_orphaned_records_are_reported_not_inlined(kb_world):
    world, kb = kb_world()
    _run(world, "move")
    # The first source's text changes (its record goes stale); the claim goes
    # (its record is orphaned).
    edited = AFTER_MOVE.replace("title: Field report", "title: Field report, v2").replace(
        "claims:\n  - id: k1\n    value: high\n", ""
    )
    (kb / "river-survey.md").write_text(edited)
    _git(kb, "commit", "-qam", "edit")
    result, data = _run(world, "inline")
    assert result.exit_code == 3, result.output
    assert [(s["field"], s["key"]) for s in data["stale"]] == [
        ("sources", "https://example.org/report")
    ]
    assert [(o["field"], o["key"]) for o in data["orphaned"]] == [("claims", "k1")]
    text = (kb / "river-survey.md").read_text()
    assert "verified: true" not in text and "verified: false" in text
    retired = set(_ledger(kb)[-1]["data"]["inlined"])
    by_ref = {r.get("source_ref") or r["data"].get("item_id"): r["id"] for r in _ledger(kb)}
    assert by_ref["https://example.org/report"] not in retired
    assert by_ref["k1"] not in retired


def test_an_explicit_null_in_the_file_stays_under_inline(kb_world):
    world, kb = kb_world()
    _run(world, "move")
    edited = AFTER_MOVE.replace(
        "    title: Field report\n", "    title: Field report\n    verified: null\n"
    )
    (kb / "river-survey.md").write_text(edited)
    _git(kb, "commit", "-qam", "null")
    result, data = _run(world, "inline")
    assert result.exit_code == 3, result.output
    assert [(s["field"], s["reason"]) for s in data["skipped"]] == [("sources[0].verified", "both")]
    text = (kb / "river-survey.md").read_text()
    assert "    verified: null\n" in text
    assert "verified_date: 2026-02-01" in text  # the record's other sub-key is written


def test_an_inline_dry_run_writes_nothing(kb_world):
    world, kb = kb_world()
    _run(world, "move")
    before = (kb / ".kb" / "meta" / "river-survey.jsonl").read_bytes()
    result, data = _run(world, "inline", "--dry-run")
    assert result.exit_code == 0, result.output
    assert sorted(data["entries"][0]["fields"]) == sorted(MOVED)
    assert (kb / "river-survey.md").read_text() == AFTER_MOVE
    assert (kb / ".kb" / "meta" / "river-survey.jsonl").read_bytes() == before
    assert _commits(kb) == 2


def test_an_id_that_shares_its_ledger_by_case_is_skipped(kb_world):
    world, kb = kb_world()
    twin = ENTRY.replace("id: river-survey", "id: River-Survey")
    (kb / "twin.md").write_text(twin)
    _git(kb, "add", "twin.md")
    _git(kb, "commit", "-qm", "twin")
    world.cli("index", "sync", "-k", "kb", "--no-embed")
    result, data = _run(world, "move")
    assert result.exit_code == 1, result.output  # nothing moved, both skipped
    assert sorted((s["id"], s["reason"]) for s in data["skipped"]) == [
        ("River-Survey", "shared_by_case"),
        ("river-survey", "shared_by_case"),
    ]
    assert (kb / "river-survey.md").read_text() == ENTRY
    assert not (kb / ".kb").exists()


def test_a_field_filter_narrows_what_inline_reports(kb_world):
    world, kb = kb_world()
    _run(world, "move")
    edited = AFTER_MOVE.replace("claims:\n  - id: k1\n    value: high\n", "")
    (kb / "river-survey.md").write_text(edited)
    _git(kb, "commit", "-qam", "edit")
    _result, data = _run(world, "inline", "--field", "review_note", "--dry-run")
    assert data["entries"][0]["fields"] == ["review_note"]
    assert data["orphaned"] == []
    _result, data = _run(world, "inline", "--field", "claims[].outcome", "--dry-run")
    assert [o["key"] for o in data["orphaned"]] == ["k1"]


# --- round 2: an ignored ledger, partial inlines, repeated moves, nulls ----


def _read_meta(world) -> dict:
    got = world.cli("get", "river-survey", "-k", "kb", "--format", "json")
    assert got.exit_code == 0, got.output
    return json.loads(got.stdout)["kb_meta"]


def _frontmatter(kb: Path) -> dict:
    from pyrite.utils.frontmatter import load_frontmatter

    return load_frontmatter((kb / "river-survey.md").read_text())[0]


def test_a_gitignored_ledger_is_left_out_of_the_commit(kb_world):
    """ADR-0055 3.3: ignoring `.kb/meta/` is the owner's choice and Pyrite
    works either way. The commit holds the entry file alone; the ignored
    ledger is written, named in the answer, and never blocks the commit."""
    world, kb = kb_world()
    (kb / ".gitignore").write_text(".kb/meta/\n")
    _git(kb, "add", ".gitignore")
    _git(kb, "commit", "-qm", "ignore meta")
    result, data = _run(world, "move")
    assert result.exit_code == 0, result.output
    assert data["committed"]["commit"]
    assert _git(kb, "show", "--name-only", "--format=", "HEAD").split() == ["river-survey.md"]
    assert _git(kb, "status", "--porcelain") == ""
    assert data["not_committed"] == [".kb/meta/river-survey.jsonl"]
    assert (kb / "river-survey.md").read_text() == AFTER_MOVE
    assert _read_meta(world)["fields"]["review_note"] == "checked twice"
    # inline appends its marker to the same ignored ledger, and commits too.
    result, data = _run(world, "inline")
    assert result.exit_code == 0, result.output
    assert (kb / "river-survey.md").read_bytes() == ENTRY.encode()
    assert _git(kb, "status", "--porcelain") == ""
    assert data["not_committed"] == [".kb/meta/river-survey.jsonl"]


def test_a_commit_git_cannot_make_is_refused_before_any_write(kb_world):
    """A refused commit never leaves files changed: what would refuse it is
    checked before the first write (here, a merge in progress)."""
    world, kb = kb_world()
    git_dir = kb / ".git"
    (git_dir / "MERGE_HEAD").write_text(_git(kb, "rev-parse", "HEAD"))
    result, data = _run(world, "move")
    assert result.exit_code == 1, result.output
    assert "merge" in data["error"].lower()
    assert (kb / "river-survey.md").read_text() == ENTRY
    assert not (kb / ".kb").exists()
    assert _commits(kb) == 1


def test_a_partial_inline_keeps_the_other_sub_keys_and_a_full_inline_restores_them(kb_world):
    """`inline --field sources[].verified` writes back `verified` only: the
    record's `verified_date` still reads from the ledger, and a later full
    inline writes it back too (B2)."""
    world, kb = kb_world()
    _run(world, "move")
    result, _data = _run(world, "inline", "--field", "sources[].verified")
    assert result.exit_code == 0, result.output
    fm = _frontmatter(kb)
    assert [s.get("verified") for s in fm["sources"]] == [True, False]
    assert "verified_date" not in fm["sources"][0]
    meta = _read_meta(world)
    assert meta["fields"]["sources"] == [{"verified_date": "2026-02-01"}, {}]
    assert meta["stale"] == [] and meta["both"] == []
    # Ruling 2 (2026-12-20): the inline record names whole records by plain
    # id, and the sub-key left is restated in a record that supersedes it.
    ledger = _ledger(kb)
    first = next(r for r in ledger if r.get("source_ref") == "https://example.org/report")
    marker = ledger[-2]
    assert marker["verdict"] == "inlined"
    assert all(isinstance(i, str) for i in marker["data"]["inlined"])
    assert first["id"] in marker["data"]["inlined"]
    again = ledger[-1]
    assert again["supersedes"] == first["id"]
    assert again["author"] == first["author"]
    assert {k for k in again["data"] if k in ("verified", "verified_date")} == {"verified_date"}
    result, _data = _run(world, "inline")
    assert result.exit_code == 0, result.output
    original, _ = __import__("pyrite.utils.frontmatter", fromlist=["x"]).load_frontmatter(ENTRY)
    from pyrite.storage.file_operations import values_equal

    assert values_equal(_frontmatter(kb), original)
    meta = _read_meta(world)
    assert meta["fields"] == {} and meta["both"] == [] and meta["stale"] == []


SUB_KEYS_KB = """name: kb
types:
  source_note:
    meta_fields:
      - claims[].outcome
      - claims[].found_by
      - provenance.agent_confidence
      - provenance.reviewer
"""

SUB_KEYS_ENTRY = """---
id: river-survey
type: source_note
title: River survey
provenance:
  by: ana
  agent_confidence: 0.8
  reviewer: bo
claims:
  - id: k1
    value: high
    outcome: verified
    found_by: ana
---
The river rose.
"""


def test_a_second_move_of_other_sub_keys_keeps_the_first_moves_records_current(kb_world):
    """A mapping has no split list, so its hash changes when a second sub-key
    moves; the second move re-appends the first move's values with the new
    hash, superseding the old record, so nothing goes stale and inline
    restores every value (B3, maintainer option (b)). A claim's hash leaves
    its split list out, so nothing about it is restated (#3021)."""
    world, kb = kb_world(kb_yaml=SUB_KEYS_KB, entry=SUB_KEYS_ENTRY)
    result, _data = _run(
        world, "move", "--field", "claims[].outcome", "--field", "provenance.agent_confidence"
    )
    assert result.exit_code == 0, result.output
    result, _data = _run(
        world, "move", "--field", "claims[].found_by", "--field", "provenance.reviewer"
    )
    assert result.exit_code == 0, result.output
    fm = _frontmatter(kb)
    assert fm["claims"] == [{"id": "k1", "value": "high"}]
    assert fm["provenance"] == {"by": "ana"}
    meta = _read_meta(world)
    assert meta["stale"] == [], meta["stale"]
    assert meta["fields"]["claims"] == [{"outcome": "verified", "found_by": "ana"}]
    assert meta["fields"]["provenance"] == {"agent_confidence": 0.8, "reviewer": "bo"}
    superseded = {r["id"] for r in meta["records"] if r.get("superseded_by")}
    # The first move's mapping record, and not its claim record.
    assert [r["target"] for r in _ledger(kb) if r["id"] in superseded] == ["field:provenance"]
    result, data = _run(world, "inline")
    assert result.exit_code == 0, result.output
    assert data["stale"] == [] and data["skipped"] == []
    assert (kb / "river-survey.md").read_text() == SUB_KEYS_ENTRY
    meta = _read_meta(world)
    assert meta["fields"] == {} and meta["stale"] == []


@pytest.mark.parametrize(
    ("declared", "values", "restated"),
    [
        # A mapping's hash covers every key: each later move restates.
        ("provenance.", {"agent_confidence": 0.8, "reviewer": "bo", "method": "wet"}, True),
        # A claim's leaves its split list out: no move restates (#3021).
        ("claims[].", {"outcome": "verified", "found_by": "ana", "read": "wet"}, False),
    ],
    ids=["mapping", "claim"],
)
def test_a_third_move_after_two_keeps_every_record_current(kb_world, declared, values, restated):
    """Moving one sub-key at a time, three times over, never stales."""
    first, second, third = values
    kb_yaml = SUB_KEYS_KB + "      - provenance.method\n      - claims[].read\n"
    entry = SUB_KEYS_ENTRY.replace("  reviewer: bo\n", "  reviewer: bo\n  method: wet\n").replace(
        "    found_by: ana\n", "    found_by: ana\n    read: wet\n"
    )
    name = declared.rstrip("[].")

    def given(meta: dict):
        got = meta["fields"][name]
        return got[0] if isinstance(got, list) else got

    world, kb = kb_world(kb_yaml=kb_yaml, entry=entry)
    for sub in values:
        result, _data = _run(world, "move", "--field", f"{declared}{sub}")
        assert result.exit_code == 0, result.output
    meta = _read_meta(world)
    assert meta["stale"] == []
    assert given(meta) == values
    assert any(r.get("supersedes") for r in _ledger(kb)) is restated
    result, data = _run(world, "inline", "--field", f"{declared}{first}")
    assert result.exit_code == 0, result.output
    assert data["stale"] == [] and data["skipped"] == []
    meta = _read_meta(world)
    assert meta["stale"] == []
    assert given(meta) == {second: values[second], third: values[third]}
    result, data = _run(world, "inline")
    assert result.exit_code == 0, result.output
    assert data["stale"] == [] and data["skipped"] == []
    assert (kb / "river-survey.md").read_text() == entry
    assert _read_meta(world)["fields"] == {}


STEPS_KB = """name: kb
types:
  source_note:
    meta_fields:
      - steps[].done
      - review_note
"""

STEPS_ENTRY = """---
id: river-survey
type: source_note
title: River survey
review_note: checked twice
steps:
  - id: s1
    text: Measure
    done: true
---
The river rose.
"""


def test_a_sub_key_of_a_list_without_a_split_list_reads_and_converts_as_undeclared(kb_world):
    """#3021: `steps[].done` is refused, so it is content: the read names it
    neither unknown nor meta, `move` leaves it in the file, and nothing fails.
    The type's other declaration stands."""
    world, kb = kb_world(kb_yaml=STEPS_KB, entry=STEPS_ENTRY)
    meta = _read_meta(world)
    assert meta["unknown"] == [] and meta["fields"] == {}
    result, data = _run(world, "move")
    assert result.exit_code == 0, result.output
    assert data["entries"][0]["fields"] == ["review_note"]
    assert (kb / "river-survey.md").read_text() == STEPS_ENTRY.replace(
        "review_note: checked twice\n", ""
    )
    wrote = world.cli("update", "river-survey", "-k", "kb", "-f", "steps[0].done=false")
    assert wrote.exit_code == 0, wrote.output
    assert _frontmatter(kb)["steps"] == [{"id": "s1", "text": "Measure", "done": False}]


@pytest.mark.control(reason="a plugin's split list is accepted before and after #3021")
def test_a_plugins_split_list_converts_and_comes_back(kb_world, monkeypatch):
    """A list a plugin adds a split list for keeps its declared sub-keys
    (ADR-0055 3a.3), keyed by `id:` and placed by `data.item_index` (3a.4)."""
    from pyrite.schema.meta_fields import SPLIT_LISTS

    monkeypatch.setitem(SPLIT_LISTS, "steps", ("done",))
    world, kb = kb_world(kb_yaml=STEPS_KB, entry=STEPS_ENTRY)
    result, _data = _run(world, "move")
    assert result.exit_code == 0, result.output
    assert _read_meta(world)["fields"]["steps"] == [{"done": True}]
    (record,) = [r for r in _ledger(kb) if r["target"] == "field:steps"]
    assert (record["data"]["item_id"], record["data"]["item_index"]) == ("s1", 0)
    result, _data = _run(world, "inline")
    assert result.exit_code == 0, result.output
    assert (kb / "river-survey.md").read_text() == STEPS_ENTRY


def test_a_partial_inline_of_a_mapping_restates_the_other_sub_key(kb_world):
    """`inline --field provenance.reviewer` puts `reviewer` back: the mapping's
    hash changes, so the record that still gives `agent_confidence` is
    restated under it, superseding the one it copies, and nothing is stale
    (ruling 2; review N5)."""
    world, kb = kb_world(kb_yaml=SUB_KEYS_KB, entry=SUB_KEYS_ENTRY)
    result, _data = _run(world, "move", "--field", "provenance.agent_confidence")
    assert result.exit_code == 0, result.output
    result, _data = _run(world, "move", "--field", "provenance.reviewer")
    assert result.exit_code == 0, result.output
    assert _frontmatter(kb)["provenance"] == {"by": "ana"}
    result, data = _run(world, "inline", "--field", "provenance.reviewer")
    assert result.exit_code == 0, result.output
    assert data["stale"] == [] and data["skipped"] == []
    assert _frontmatter(kb)["provenance"] == {"by": "ana", "reviewer": "bo"}
    meta = _read_meta(world)
    assert meta["stale"] == [] and meta["both"] == []
    assert meta["fields"]["provenance"] == {"agent_confidence": 0.8}
    result, data = _run(world, "inline")
    assert result.exit_code == 0, result.output
    assert (kb / "river-survey.md").read_text() == SUB_KEYS_ENTRY
    assert _read_meta(world)["fields"] == {}


def _kill_the_append(monkeypatch):
    """Make the next ledger append fail as a full disk would; return the undo."""
    from pyrite.storage import meta_append

    real = meta_append.append_records

    def dies(*_a, **_kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(meta_append, "append_records", dies)
    return lambda: monkeypatch.setattr(meta_append, "append_records", real)


@pytest.mark.parametrize(
    ("kb_yaml", "entry", "fields", "left", "bytes_back"),
    [
        # A mapping (no split list): writing `reviewer` back changes its
        # hash, so the record that gave it reads as stale on the re-run.
        (
            SUB_KEYS_KB,
            SUB_KEYS_ENTRY,
            ("claims[].found_by", "provenance.reviewer"),
            {"claims": [{"outcome": "verified"}], "provenance": {"agent_confidence": 0.8}},
            True,
        ),
        # A closed split list: the hash leaves `verified` out, so the record
        # still attaches; the file's `verified` overrides its own.
        (
            DECLARING,
            ENTRY,
            ("sources[].verified",),
            {"sources": [{"verified_date": "2026-02-01"}, {}]},
            # `verified` went back before `verified_date`, the key its
            # restore hint names, so it was written by value (docs/kb-format.md,
            # "Round trip"): the values come back, not the comment.
            False,
        ),
    ],
    ids=["mapping-and-claim", "split-list"],
)
def test_a_partial_inline_killed_before_its_record_is_finished_by_a_rerun(
    kb_world, monkeypatch, kb_yaml, entry, fields, left, bytes_back
):
    """S-1: inline rewrites the file, then appends. A run that dies between
    the two names the file; once it is committed, the same command finishes:
    the inline record names what is back, the sub-keys left are restated, and
    they read as before, nothing stale. A full inline then gives the original
    file back byte for byte."""
    world, kb = kb_world(kb_yaml=kb_yaml, entry=entry)
    result, _data = _run(world, "move")
    assert result.exit_code == 0, result.output
    args = [a for f in fields for a in ("--field", f)]
    revive = _kill_the_append(monkeypatch)
    result, data = _run(world, "inline", *args)
    assert result.exit_code != 0
    assert "river-survey.md" in data["error"], data["error"]
    assert ".kb/meta/" not in data["error"], data["error"]
    revive()
    before = len(_ledger(kb))
    _git(kb, "add", "river-survey.md")
    _git(kb, "commit", "-qm", "half")
    result, data = _run(world, "inline", *args)
    assert result.exit_code == 0, result.output
    assert data["stale"] == [] and data["skipped"] == [], data
    written = _ledger(kb)[before:]
    assert written[0]["verdict"] == "inlined"
    assert all(isinstance(i, str) for i in written[0]["data"]["inlined"])
    assert all(r.get("supersedes") for r in written[1:]) and written[1:]
    meta = _read_meta(world)
    assert meta["stale"] == [] and meta["both"] == []
    assert {k: meta["fields"].get(k) for k in left} == left
    result, data = _run(world, "inline")
    assert result.exit_code == 0, result.output
    assert data["stale"] == [] and data["skipped"] == []
    if bytes_back:
        assert (kb / "river-survey.md").read_text() == entry
    else:
        from pyrite.storage.file_operations import values_equal
        from pyrite.utils.frontmatter import load_frontmatter

        assert values_equal(_frontmatter(kb), load_frontmatter(entry)[0])
    assert _read_meta(world)["fields"] == {}


def test_an_explicit_null_is_never_moved_as_a_value(kb_world):
    """The file wins, null included (maintainer 2026-12-19): a null is the
    file's own statement, so `move` leaves it in the file and reports it,
    and no record presents a check that never happened (B4)."""
    entry = (
        ENTRY.replace("    verified: false\n", "    verified: null\n")
        .replace("review_note: 'checked twice'\n", "review_note: ~\n")
        .replace("  agent_confidence: 0.8\n", "  agent_confidence:\n")
    )
    world, kb = kb_world(entry=entry)
    result, data = _run(world, "move")
    assert result.exit_code == 0, result.output
    kept = sorted((k["field"], k["reason"]) for k in data["kept"])
    assert kept == [
        ("created_at", "timestamp"),
        ("provenance.agent_confidence", "explicit_null"),
        ("review_note", "explicit_null"),
        ("sources[1].verified", "explicit_null"),
    ]
    fm = _frontmatter(kb)
    assert fm["review_note"] is None
    assert fm["sources"][1] == {"title": "Notebook", "verified": None}
    assert fm["provenance"] == {"by": "ana", "agent_confidence": None}
    for record in _ledger(kb):
        data_ = record["data"]
        assert data_["source_key"] not in ("review_note", "provenance")
        assert record.get("source_ref") != "Notebook"
    meta = _read_meta(world)
    assert "review_note" not in meta["fields"]
    assert meta["both"] == []


def test_a_run_killed_midway_is_finished_by_a_rerun_after_commit(kb_world, monkeypatch):
    """S4: a run that dies after its first file names what it wrote; once
    those files are committed, the same command finishes the job and every
    value reads as before."""
    second = ENTRY.replace("id: river-survey", "id: second-survey")
    world, kb = kb_world()
    (kb / "second-survey.md").write_text(second)
    _git(kb, "add", "second-survey.md")
    _git(kb, "commit", "-qm", "second")
    world.cli("index", "sync", "-k", "kb", "--no-embed")

    from pyrite.storage import entry_writer

    real = entry_writer.publish_entry_text
    calls = {"n": 0}

    def dies_on_the_second(path, *a, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError(28, "No space left on device")
        return real(path, *a, **kw)

    monkeypatch.setattr(entry_writer, "publish_entry_text", dies_on_the_second)
    result, data = _run(world, "move")
    assert result.exit_code != 0
    for name in (".kb/meta/river-survey.jsonl", "river-survey.md", ".kb/meta/second-survey.jsonl"):
        assert name in data["error"], data["error"]
    monkeypatch.setattr(entry_writer, "publish_entry_text", real)
    _git(kb, "add", "-A")
    _git(kb, "commit", "-qm", "half")
    result, data = _run(world, "move")
    assert result.exit_code == 0, result.output
    assert (kb / "river-survey.md").read_text() == AFTER_MOVE
    assert (kb / "second-survey.md").read_text() == AFTER_MOVE.replace(
        "id: river-survey", "id: second-survey"
    )
    assert _git(kb, "status", "--porcelain") == ""
    got = world.cli("get", "second-survey", "-k", "kb", "--format", "json")
    meta = json.loads(got.stdout)["kb_meta"]
    assert meta["fields"]["review_note"] == "checked twice"
    assert meta["both"] == [] and meta["stale"] == []
    # And the round trip still comes back byte for byte.
    _run(world, "inline")
    assert (kb / "second-survey.md").read_bytes() == second.encode()


def test_ignored_paths_asks_real_git_for_every_kind_of_name(tmp_path):
    """``GitService.ignored_paths`` against the real binary: plain names, a
    name git would quote, one with a space at its start, a tracked file the
    rules match (never ignored), and a name that does not exist yet."""
    from pyrite.services.git_service import GitService

    kb = tmp_path / "kb"
    kb.mkdir()
    _git(kb, "init", "-q")
    (kb / ".gitignore").write_text(".kb/meta/\n*.tmp\n")
    (kb / "tracked.tmp").write_text("x")
    _git(kb, "add", "-f", ".gitignore", "tracked.tmp")
    _git(kb, "commit", "-qm", "start")
    names = [
        "a.md",
        ".kb/meta/new.jsonl",
        'odd"name.tmp',
        " leading.tmp",
        "tracked.tmp",
        "kept.md",
    ]
    assert GitService.ignored_paths(kb, names) == [
        ".kb/meta/new.jsonl",
        'odd"name.tmp',
        " leading.tmp",
    ]
    assert GitService.ignored_paths(kb, ["a.md"]) == []


#: #2640's conservative `meta_fields: defaults` list (conformance/meta-lists.json
#: "defaults" at a3620c1e, open when this was written): every type's, and the
#: task extras. Written by hand, so move and #2640 cannot drift apart.
DEFAULTS_EVERY_TYPE = ["created_at", "updated_at", "reviews", "qa_assessments"]
DEFAULTS_TASK_EXTRAS = ["status_change_log", "agent_context", "evidence", "checkpoints"]

DEFAULTS_NOTE = """---
id: river-survey
type: source_note
title: River survey
created_at: 2026-01-02T03:04:05Z
updated_at: 2026-01-03T03:04:05Z
reviews:
  - by: ana
    verdict: ok
qa_assessments:
  - score: 3
revision_log:
  - at: '2026-01-02'
    what: first draft
status_change_log:
  - to: draft
sources:
  - url: https://example.org/report
    verified: true
    verified_date: 2026-02-01
provenance:
  by: ana
  agent_confidence: 0.8
summary: kept here
---
The river rose.
"""

DEFAULTS_TASK = """---
id: survey-task
type: task
title: Survey the river
status: done
created_at: 2026-01-02T03:04:05Z
status_change_log:
  - from: todo
    to: done
agent_context:
  model: m-1
evidence:
  - river-survey
checkpoints:
  - at: '2026-01-02'
    note: halfway
reviews:
  - by: bo
    verdict: ok
revision_log:
  - at: '2026-01-02'
sources:
  - url: https://example.org/report
    verified: true
---
Done.
"""


def test_move_under_meta_fields_defaults_moves_exactly_the_conservative_list(kb_world):
    """S-3: with `meta_fields: defaults`, move moves exactly #2640's list,
    less what is no frontmatter key: on a task `status_change_log`,
    `agent_context` and `evidence`; `created_at` and `updated_at` are
    declared but stay (decision 14). The writer names (`reviews`,
    `qa_assessments`, `checkpoints`) name a writer's records, never a file
    key, so a file's own key of that name stays as content (N6, #2653;
    round 3 moved them). No split sub-key (`sources[].verified`), no
    `revision_log`, and not a task extra on another type, moves."""
    from pyrite.schema.meta_fields import merged_defaults
    from pyrite.utils.frontmatter import load_frontmatter

    # The reader's own expansion is #2640's list (until #2640 merges and
    # publishes it in conformance/meta-lists.json, this is the check).
    assert merged_defaults(None, "source_note") == sorted(DEFAULTS_EVERY_TYPE)
    assert merged_defaults(None, "task") == sorted(DEFAULTS_EVERY_TYPE + DEFAULTS_TASK_EXTRAS)

    world, kb = kb_world(kb_yaml="name: kb\nmeta_fields: defaults\n", entry=DEFAULTS_NOTE)
    (kb / "survey-task.md").write_text(DEFAULTS_TASK)
    _git(kb, "add", "survey-task.md")
    _git(kb, "commit", "-qm", "task")
    result, data = _run(world, "move")
    assert result.exit_code == 0, result.output
    moved = {e["id"]: sorted(e["fields"]) for e in data["entries"]}
    assert moved == {"survey-task": ["agent_context", "evidence", "status_change_log"]}
    kept = sorted((k["id"], k["field"], k["reason"]) for k in data["kept"])
    assert kept == [
        ("river-survey", "created_at", "timestamp"),
        ("river-survey", "updated_at", "timestamp"),
        ("survey-task", "created_at", "timestamp"),
    ]
    assert data["skipped"] == []
    note = _frontmatter(kb)
    assert note["revision_log"] and note["status_change_log"] == [{"to": "draft"}]
    assert note["sources"][0]["verified"] is True
    assert note["provenance"] == {"by": "ana", "agent_confidence": 0.8}
    assert note["reviews"] == [{"by": "ana", "verdict": "ok"}]
    assert note["qa_assessments"] == [{"score": 3}]
    task = load_frontmatter((kb / "survey-task.md").read_text())[0]
    assert task["checkpoints"] and task["reviews"] == [{"by": "bo", "verdict": "ok"}]


# --- Round 4: the maintainer's rulings on #2653 (N4, N5, N6) ------------------

NUMBERS_YAML = """name: kb
types:
  source_note:
    meta_fields:
      - count
      - confidence
      - code
      - provenance.agent_confidence
"""

NUMBERS = """---
id: river-survey
type: source_note
title: River survey
count: 2
confidence: 1.0
code: '1.0'
provenance:
  by: ana
  agent_confidence: 1.0
---
The river rose.
"""


def _ledger_text(kb: Path) -> str:
    return (kb / ".kb" / "meta" / "river-survey.jsonl").read_text()


def test_n4_move_keeps_the_yaml_number_kind_in_data_value(kb_world):
    """N4: an int is written without a fraction, a float with one, and a
    numeric-looking string as a string. Read from the ledger's own text, as
    JSON: Python's `1 == 1.0` cannot tell them apart."""
    world, kb = kb_world(kb_yaml=NUMBERS_YAML, entry=NUMBERS)
    result, _data = _run(world, "move")
    assert result.exit_code == 0, result.output
    text = _ledger_text(kb)
    assert re.search(r'"source_key":"count","shape":"value","value":2[,}]', text)
    assert re.search(r'"source_key":"confidence","shape":"value","value":1\.0[,}]', text)
    assert re.search(r'"source_key":"code","shape":"value","value":"1\.0"[,}]', text)
    assert re.search(r'"agent_confidence":1\.0[,}]', text)
    values = {r["data"]["source_key"]: r["data"] for r in _ledger(kb)}
    assert type(values["count"]["value"]) is int
    assert type(values["confidence"]["value"]) is float
    assert type(values["code"]["value"]) is str
    assert type(values["provenance"]["agent_confidence"]) is float


@pytest.mark.control(reason="N4 leaves value_hash as it was: this passes before and after")
def test_n4_value_hash_is_unchanged_by_the_number_kind(kb_world):
    """N4: value_hash stays JCS, so the mapping's hash is the one a `1`
    would give: the kind lives in data, never in the hash."""
    from pyrite.schema.meta_fields import value_hash

    world, kb = kb_world(kb_yaml=NUMBERS_YAML, entry=NUMBERS)
    _run(world, "move")
    (record,) = [r for r in _ledger(kb) if r["data"]["source_key"] == "provenance"]
    assert record["value_hash"] == value_hash("provenance", {"by": "ana"})


@pytest.mark.parametrize(
    "keep_hint",
    [
        pytest.param(
            True, marks=pytest.mark.control(reason="data.restore gave the bytes back before N4")
        ),
        False,
    ],
)
def test_n4_move_then_inline_gives_back_each_number_kind(kb_world, keep_hint):
    """N4's round trip: int, float and a numeric-looking string come back as
    the same YAML value, type included (ADR-0051's `values_identical`), with
    Pyrite's byte hint and without it (a ledger another tool wrote)."""
    from pyrite.schema.field_aliases import values_identical
    from pyrite.utils.frontmatter import load_frontmatter

    world, kb = kb_world(kb_yaml=NUMBERS_YAML, entry=NUMBERS)
    _run(world, "move")
    if not keep_hint:
        lines = []
        for record in _ledger(kb):
            record["data"].pop("restore", None)
            lines.append(json.dumps(record, separators=(",", ":")) + "\n")
        (kb / ".kb" / "meta" / "river-survey.jsonl").write_text("".join(lines))
        _git(kb, "commit", "-qam", "no hints")
    result, _data = _run(world, "inline")
    assert result.exit_code == 0, result.output
    if keep_hint:
        assert (kb / "river-survey.md").read_text() == NUMBERS
    got = _frontmatter(kb)
    original = load_frontmatter(NUMBERS)[0]
    for name in ("count", "confidence", "code", "provenance"):
        assert values_identical(got[name], original[name]), (name, got[name])


SPELLED_TWICE_YAML = """name: kb
types:
  source_note:
    meta_fields:
      - review_note
      - status_change_log
      - sources[].verified
"""

SPELLED_TWICE = """---
id: river-survey
type: source_note
title: River survey
review_note: new
status_change_log:
  - to: draft
sources:
  - url: https://example.org/report
    verified: true
metadata:
  review_note: old
  sources:
    - url: https://example.org/report
      verified: false
---
The river rose.
"""

#: By hand: only status_change_log leaves; both doubly spelled fields stay.
SPELLED_TWICE_AFTER = """---
id: river-survey
type: source_note
title: River survey
review_note: new
sources:
  - url: https://example.org/report
    verified: true
metadata:
  review_note: old
  sources:
    - url: https://example.org/report
      verified: false
---
The river rose.
"""


def test_n5_a_field_spelled_twice_is_skipped_and_the_others_still_move(kb_world):
    """N5: a declared field the file spells at top level and under
    `metadata:` is ADR-0051's double spelling. `move` writes no record for
    it, leaves both spellings as they were, reports `spelled_twice` with the
    file and field and points to `qa fix`; the file's other fields move."""
    world, kb = kb_world(kb_yaml=SPELLED_TWICE_YAML, entry=SPELLED_TWICE)
    result, data = _run(world, "move")
    assert result.exit_code == 3, result.output  # some moved, some skipped
    assert (kb / "river-survey.md").read_text() == SPELLED_TWICE_AFTER
    assert [r["data"]["source_key"] for r in _ledger(kb)] == ["status_change_log"]
    twice = sorted(
        (s["id"], s["path"], s["field"]) for s in data["skipped"] if s["reason"] == "spelled_twice"
    )
    assert twice == [
        ("river-survey", "river-survey.md", "review_note"),
        ("river-survey", "river-survey.md", "sources"),
    ]
    for row in data["skipped"]:
        assert "qa fix" in row["suggestion"] and "field_spelled_twice" in row["suggestion"]
    assert data["entries"][0]["fields"] == ["status_change_log"]


def test_n5_a_dry_run_reports_spelled_twice_the_same_way(kb_world):
    world, kb = kb_world(kb_yaml=SPELLED_TWICE_YAML, entry=SPELLED_TWICE)
    _result, data = _run(world, "move", "--dry-run")
    assert {s["field"] for s in data["skipped"] if s["reason"] == "spelled_twice"} == {
        "review_note",
        "sources",
    }
    assert (kb / "river-survey.md").read_text() == SPELLED_TWICE


WRITER_YAML = """name: kb
types:
  source_note:
    meta_fields:
      - reviews
      - review_note
"""

WRITER_ENTRY = """---
id: river-survey
type: source_note
title: River survey
reviews:
  - other-piece-a
  - other-piece-b
review_note: checked
---
The river rose.
"""


def test_n6_a_writer_name_never_matches_a_frontmatter_key(kb_world):
    """N6: `reviews` in meta_fields names the review writer's records, not
    the file's `reviews:` key. The key is content: move leaves it, writes no
    record for it, and a read shows it in the file's fields; the declared
    field beside it still moves."""
    world, kb = kb_world(kb_yaml=WRITER_YAML, entry=WRITER_ENTRY)
    result, data = _run(world, "move")
    assert result.exit_code == 0, result.output
    assert [r["data"]["source_key"] for r in _ledger(kb)] == ["review_note"]
    assert (kb / "river-survey.md").read_text() == WRITER_ENTRY.replace(
        "review_note: checked\n", ""
    )
    assert data["skipped"] == []
    got = json.loads(world.cli("get", "river-survey", "-k", "kb", "--format", "json").stdout)
    assert got["metadata"]["reviews"] == ["other-piece-a", "other-piece-b"]
    assert "reviews" not in got.get("omitted", [])
    assert "reviews" not in got["kb_meta"]["fields"]
