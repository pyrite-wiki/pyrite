"""A type can retire a system rubric item, in bulk and per entry (#2363).

One software KB on disk (the agentic-development tutorial's), one real
``pyrite sw log``, then ``qa validate`` through the CLI and through
``QAService``, on both paths: the whole KB and ``--entry``.
"""

import json
import shutil
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.services.access_policy import UNSCOPED
from pyrite.services.qa_service import QAService
from pyrite.storage.database import PyriteDB

FIXTURE = Path(__file__).parent / "fixtures" / "tutorials" / "agentic-development" / "kb"
TAGS = "Entry has at least one tag"
LINKS = "Entry links to at least one related entry (unless a stub)"
ADRS = ["adr-0001", "adr-0002"]


@pytest.fixture
def software_kb(tmp_path, cli_world):
    folder = tmp_path / "proj"
    shutil.copytree(FIXTURE, folder)
    (folder / "loose-note.md").write_text(
        "---\nid: loose-note\ntype: note\ntitle: Harbour field survey\n---\nA short note.\n",
        encoding="utf-8",
    )
    world = cli_world(kbs=[KBConfig(name="proj", path=folder, kb_type="software")])
    logged = world.cli(
        "sw",
        "log",
        "fallback-signer-verification",
        "-k",
        "proj",
        "-s",
        "Verified key rotation order",
    )
    assert logged.exit_code == 0, logged.output
    world.reindex = lambda: world.cli("index", "sync", "proj")
    return world


def _rubric_items(issues, entry_id):
    return {i["rubric_item"] for i in issues if i["entry_id"] == entry_id and "rubric_item" in i}


def _work_log_id(world):
    db = PyriteDB(world.config.settings.index_path)
    try:
        rows = db.execute_sql(
            "SELECT id FROM entry WHERE kb_name = 'proj' AND entry_type = 'work_log'"
        )
    finally:
        db.close()
    assert len(rows) == 1
    return rows[0]["id"]


def _cli_issues(world, *args):
    result = world.cli("qa", "validate", "proj", *args, "--format", "json")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    if "issues" in data:
        return data["issues"]
    return [i for entry in data.get("results", []) for i in entry["issues"]]


@pytest.mark.parametrize("path", ["bulk", "entry"])
@pytest.mark.parametrize("surface", ["cli", "service"])
def test_work_log_and_adrs_are_not_warned_but_a_note_still_is(software_kb, path, surface):
    world = software_kb
    log_id = _work_log_id(world)

    def issues_for(entry_id):
        if surface == "service":
            db = PyriteDB(world.config.settings.index_path)
            try:
                qa = QAService(world.config, db)
                if path == "bulk":
                    return qa.validate_kb("proj", readable_kbs=UNSCOPED)["issues"]
                return qa.validate_entry(entry_id, "proj", readable_kbs=UNSCOPED)["issues"]
            finally:
                db.close()
        if path == "bulk":
            return _cli_issues(world)
        return _cli_issues(world, "--entry", entry_id)

    assert TAGS not in _rubric_items(issues_for(log_id), log_id)
    for adr in ADRS:
        assert LINKS not in _rubric_items(issues_for(adr), adr)
    # The default stays for a type that does not retire it.
    note = _rubric_items(issues_for("loose-note"), "loose-note")
    assert {TAGS, LINKS} <= note


def test_bulk_rubric_reports_only_items_the_type_resolves(software_kb):
    world = software_kb
    db = PyriteDB(world.config.settings.index_path)
    try:
        qa = QAService(world.config, db)
        issues = qa.validate_kb("proj", readable_kbs=UNSCOPED)["issues"]
        types = {
            r["id"]: r["entry_type"]
            for r in db.execute_sql("SELECT id, entry_type FROM entry WHERE kb_name = 'proj'")
        }
        for issue in issues:
            text = issue.get("rubric_item")
            if not text or issue.get("rule") != "rubric_violation":
                continue
            resolved = qa._get_rubric_items(types[issue["entry_id"]], "proj")
            live = {
                i.get("text") if isinstance(i, dict) else i
                for i in resolved
                if not (isinstance(i, dict) and i.get("covered_by"))
            }
            assert text in live, issue
    finally:
        db.close()


def test_qa_checkers_lists_retired_items_with_their_reason(software_kb):
    result = software_kb.cli("qa", "checkers", "--kb", "proj")
    assert result.exit_code == 0, result.output
    assert "reached through its backlog item" in result.output
    assert "components and items link to an ADR" in result.output


def test_later_layer_replaces_an_item_with_the_same_text(software_kb):
    db = PyriteDB(software_kb.config.settings.index_path)
    try:
        qa = QAService(software_kb.config, db)
        by_text = {
            i["text"]: i for i in qa._get_rubric_items("work_log", "proj") if isinstance(i, dict)
        }
        assert by_text[TAGS].get("covered_by")
        assert not by_text[LINKS].get("covered_by")
    finally:
        db.close()


@pytest.mark.parametrize("path", ["bulk", "entry"])
def test_kb_yaml_type_retires_a_system_item_and_other_types_keep_it(tmp_path, cli_world, path):
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "kb.yaml").write_text(
        json.dumps(
            {
                "name": "plain",
                "types": {
                    "note": {
                        "evaluation_rubric": [{"text": TAGS, "covered_by": "tagged elsewhere"}]
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    for entry_id, entry_type in (("a-note", "note"), ("a-doc", "document")):
        (folder / f"{entry_id}.md").write_text(
            f"---\nid: {entry_id}\ntype: {entry_type}\ntitle: Harbour field survey\n---\nBody text.\n",
            encoding="utf-8",
        )
    world = cli_world(kbs=[KBConfig(name="plain", path=folder, kb_type="generic")])
    db = PyriteDB(world.config.settings.index_path)
    try:
        qa = QAService(world.config, db)

        def items(entry_id):
            if path == "bulk":
                found = qa.validate_kb("plain", readable_kbs=UNSCOPED)["issues"]
            else:
                found = qa.validate_entry(entry_id, "plain", readable_kbs=UNSCOPED)["issues"]
            return _rubric_items(found, entry_id)

        assert TAGS not in items("a-note")
        assert TAGS in items("a-doc")
    finally:
        db.close()
