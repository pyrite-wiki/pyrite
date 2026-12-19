from pathlib import Path

import pytest

from pyrite.config import KBConfig, KBType, PyriteConfig, Settings
from pyrite.models import core_types
from pyrite.models.core_types import explicit_entry_id
from pyrite.services.qa_fix_service import QAFixService
from pyrite.storage.repository import KBRepository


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


def test_explicit_entry_id_does_not_swallow_unexpected_errors(monkeypatch):
    def fail(_text):
        raise TypeError("unexpected parser bug")

    monkeypatch.setattr(core_types, "load_frontmatter", fail)
    with pytest.raises(TypeError, match="unexpected parser bug"):
        explicit_entry_id("---\nid: entry\n---\n")


@pytest.mark.parametrize("index", range(len(BAD_ID_FRONTMATTER) + 1))
def test_file_value_returns_none_for_frontmatter_parse_failures(
    tmp_path: Path, index: int, monkeypatch
):
    kb_path = tmp_path / "kb"
    kb_path.mkdir()
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name="test-kb", path=kb_path, kb_type=KBType.GENERIC)],
        settings=Settings(index_path=tmp_path / "index.db"),
    )
    entry_path = kb_path / "malformed.md"
    if index == len(BAD_ID_FRONTMATTER):
        entry_path.write_bytes(b"---\ntags: [one]\n---\n\xff")
    else:
        entry_path.write_text(BAD_ID_FRONTMATTER[index], encoding="utf-8")

    monkeypatch.setattr(
        KBRepository,
        "read_for_write",
        lambda _repo, _entry_id: (entry_path, entry_path.read_bytes()),
    )
    service = QAFixService(config, db=None)
    assert service._file_value("malformed", "test-kb", "tags") is None


def test_file_value_does_not_swallow_unexpected_errors(tmp_path: Path, monkeypatch):
    kb_path = tmp_path / "kb"
    kb_path.mkdir()
    entry_path = kb_path / "entry.md"
    entry_path.write_text("---\nid: entry\ntags: [one]\n---\n", encoding="utf-8")
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name="test-kb", path=kb_path, kb_type=KBType.GENERIC)],
        settings=Settings(index_path=tmp_path / "index.db"),
    )

    # The real repository lookup rejects malformed frontmatter before this
    # helper can read it. Return this real file's bytes to exercise the helper's
    # parse boundary directly.
    monkeypatch.setattr(
        KBRepository,
        "read_for_write",
        lambda _repo, _entry_id: (entry_path, entry_path.read_bytes()),
    )
    monkeypatch.setattr(
        "pyrite.utils.frontmatter.load_frontmatter",
        lambda _text: (_ for _ in ()).throw(TypeError("unexpected parser bug")),
    )

    service = QAFixService(config, db=None)
    with pytest.raises(TypeError, match="unexpected parser bug"):
        service._file_value("entry", "test-kb", "tags")
