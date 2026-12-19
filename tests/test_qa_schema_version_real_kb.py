"""`qa validate` reads an entry file's `_schema_version` as `schema migrate` does (#2586).

The index coerces the value (`"2"` -> 2, `2.9` -> 2, `true` -> 1, `"abc"` and `[1]`
-> 0) before `qa validate` sees a row, so the rule has to read the file's own
frontmatter. These tests write entry files, index them and run the QA service on
the indexed KB, the path a user's `pyrite qa validate` takes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pyrite.config import KBConfig, KBType, PyriteConfig, Settings
from pyrite.services.access_policy import UNSCOPED
from pyrite.services.qa_service import QAService
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager

KB = "work"
KB_YAML = "name: work\nkb_type: generic\ntypes:\n  note:\n    description: A note\n    fields: {}\n"


def _entry(entry_id: str, version_line: str) -> str:
    return f"---\nid: {entry_id}\ntitle: Note {entry_id}\ntype: note\n{version_line}---\n\nBody.\n"


def _validate(tmp_path: Path, files: dict[str, str]) -> list[dict]:
    kb_path = tmp_path / "kb"
    kb_path.mkdir()
    (kb_path / "kb.yaml").write_text(KB_YAML, encoding="utf-8")
    for name, text in files.items():
        (kb_path / name).write_text(text, encoding="utf-8")
    db_path = tmp_path / "index.db"
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name=KB, path=kb_path, kb_type=KBType.GENERIC)],
        settings=Settings(index_path=db_path),
    )
    db = PyriteDB(db_path)
    try:
        IndexManager(db, config).index_all()
        return QAService(config, db).validate_kb(KB, readable_kbs=UNSCOPED)["issues"]
    finally:
        db.close()


def _version_findings(issues: list[dict], entry_id: str) -> list[dict]:
    return [
        i
        for i in issues
        if i.get("entry_id") == entry_id
        and i.get("rule") == "schema_violation"
        and i.get("field") == "_schema_version"
    ]


@pytest.mark.parametrize(
    ("yaml_value", "shown"),
    [('"2"', "'2'"), ("2.9", "2.9"), ("true", "True"), ('"abc"', "'abc'"), ("[1]", "[1]")],
)
def test_a_version_that_is_not_an_int_is_reported_on_a_real_kb(tmp_path, yaml_value, shown):
    issues = _validate(tmp_path, {"bad.md": _entry("bad", f"_schema_version: {yaml_value}\n")})
    found = _version_findings(issues, "bad")
    assert len(found) == 1
    assert found[0]["severity"] == "error"
    assert "bad" in found[0]["message"]
    assert shown in found[0]["message"]


def test_an_int_version_or_no_version_is_not_reported(tmp_path):
    issues = _validate(
        tmp_path,
        {
            "two.md": _entry("two", "_schema_version: 2\n"),
            "none.md": _entry("none", ""),
        },
    )
    assert _version_findings(issues, "two") == []
    assert _version_findings(issues, "none") == []


def test_a_file_that_did_not_load_gives_no_version_finding():
    from pyrite.services.qa_service import _validation_fields

    entry = {"id": "x", "kb_name": KB, "metadata": '{"_schema_version": 2}'}
    _, version, problem = _validation_fields(entry, None)
    assert (version, problem) == (2, None)
