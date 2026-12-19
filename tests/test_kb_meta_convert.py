"""``pyrite kb meta move`` and ``pyrite kb meta inline`` (#2571, ADR-0055 3a.7).

Each test drives the CLI against a KB in its own git repository. Expected
values are written by hand from the entry below: what moves is what kb.yaml
declares, and "back as it was" is the original file's bytes.
"""

from __future__ import annotations

import json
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
steps:
  - id: s1
    text: Measure
    done: true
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
    "steps[0].done",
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
      - steps[].done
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
steps:
  - id: s1
    text: Measure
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
    assert by_key["status_change_log"]["data"]["value"] == [
        {"at": "2026-01-02T03:04:05Z", "to": "draft"}
    ]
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
    assert fields["steps"] == [{"done": True}]
    assert meta["stale"] == [] and meta["orphaned"] == [] and meta["both"] == []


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
    # The first source's text changes (its record goes stale); the step goes
    # (its record is orphaned).
    edited = AFTER_MOVE.replace("title: Field report", "title: Field report, v2").replace(
        "steps:\n  - id: s1\n    text: Measure\n", ""
    )
    (kb / "river-survey.md").write_text(edited)
    _git(kb, "commit", "-qam", "edit")
    result, data = _run(world, "inline")
    assert result.exit_code == 3, result.output
    assert [(s["field"], s["key"]) for s in data["stale"]] == [
        ("sources", "https://example.org/report")
    ]
    assert [(o["field"], o["key"]) for o in data["orphaned"]] == [("steps", "s1")]
    text = (kb / "river-survey.md").read_text()
    assert "verified: true" not in text and "verified: false" in text
    retired = set(_ledger(kb)[-1]["data"]["inlined"])
    by_ref = {r.get("source_ref") or r["data"].get("item_id"): r["id"] for r in _ledger(kb)}
    assert by_ref["https://example.org/report"] not in retired
    assert by_ref["s1"] not in retired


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
    edited = AFTER_MOVE.replace("steps:\n  - id: s1\n    text: Measure\n", "")
    (kb / "river-survey.md").write_text(edited)
    _git(kb, "commit", "-qam", "edit")
    _result, data = _run(world, "inline", "--field", "review_note", "--dry-run")
    assert data["entries"][0]["fields"] == ["review_note"]
    assert data["orphaned"] == []
    _result, data = _run(world, "inline", "--field", "steps[].done", "--dry-run")
    assert [o["key"] for o in data["orphaned"]] == ["s1"]
