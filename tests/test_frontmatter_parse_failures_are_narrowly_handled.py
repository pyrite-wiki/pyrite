from pathlib import Path

import pytest

from pyrite.config import KBConfig, KBType, PyriteConfig, Settings
from pyrite.exceptions import FrontmatterError
from pyrite.models.core_types import explicit_entry_id
from pyrite.services.qa_fix_service import QAFixService


BAD_ID_FRONTMATTER = [
    "---\nid: [x\n---\n",
    "---\nid: *nope\n---\n",
    "---\n- a\n---\n",
    "---\nid: 1\nid: 2\n---\n",
    "---\nx: !!binary zz\n---\n",
    "---\nid: 2024-02-30\n---\n",
    "---\nx: 2026-13-01\n---\n",
]


@pytest.mark.parametrize("text", BAD_ID_FRONTMATTER)
def test_explicit_entry_id_returns_none_for_frontmatter_parse_failures(text):
    assert explicit_entry_id(text) is None


def test_explicit_entry_id_returns_well_formed_id():
    assert explicit_entry_id("---\nid: wanted-entry\ntitle: Wanted\n---\n") == "wanted-entry"


@pytest.mark.parametrize("index", range(len(BAD_ID_FRONTMATTER) + 1))
def test_file_value_returns_none_for_frontmatter_parse_failures(tmp_path: Path, index: int):
    kb_path = tmp_path / "kb"
    kb_path.mkdir()
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name="test-kb", path=kb_path, kb_type=KBType.GENERIC)],
        settings=Settings(index_path=tmp_path / "index.db"),
    )
    entry_path = kb_path / "malformed.md"
    if index == len(BAD_ID_FRONTMATTER):
        entry_path.write_bytes(b"---\ntags: [broken\n---\n\xff")
    else:
        entry_path.write_text(BAD_ID_FRONTMATTER[index], encoding="utf-8")

    service = QAFixService(config, db=None)
    assert service._file_value("malformed", "test-kb", "tags") is None
