"""Frontmatter the export and the preset templates write is YAML that reads back (#2755).

Both built it by hand, so some values changed type on the way back (``-5``,
``0x1F``) and some left a file that did not parse (a title starting ``- ``, a
type description containing ``: ``).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import yaml

from pyrite.services.export_service import ExportService
from pyrite.services.kb_registry_service import KBRegistryService


def _frontmatter(text: str) -> dict:
    return yaml.safe_load(text.split("---\n")[1])


def _exported(tmp_path, entry: dict) -> str:
    config, db = MagicMock(), MagicMock()
    kb = tmp_path / "kb"
    kb.mkdir()
    config.require_kb.return_value.path = kb
    config.require_kb.return_value.kb_yaml_path = kb / "kb.yaml"
    db.list_entries.return_value = [entry]
    ExportService(config, db).export_kb_to_directory("k", tmp_path / "out")
    return (tmp_path / "out" / "note" / "e.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("value", ["-5", "0x1F", "1_000", "- a dash", "? why", "tab\there"])
def test_an_exported_title_and_tag_read_back_as_the_same_string(tmp_path, value):
    entry = {"id": "e", "entry_type": "note", "title": value, "tags": [value], "body": "B\n"}
    text = _exported(tmp_path, entry)

    assert _frontmatter(text) == {"title": value, "type": "note", "tags": [value]}
    assert text.endswith("\n---\nB\n")


def test_a_template_for_a_description_with_a_colon_parses():
    text = KBRegistryService._generate_template(
        "decision", {"description": "choice: what and why", "optional": ["owner", "tags"]}
    )

    assert _frontmatter(text) == {
        "template_name": "decision",
        "template_description": "Create a new choice: what and why",
        "entry_type": "decision",
        "owner": None,
    }
