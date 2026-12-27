"""A load warning about a file's content names that file (#2498).

Two warnings used to be file-less: ``Ignoring malformed provenance`` (a
``provenance:`` that is not a mapping) and ``Entry frontmatter missing 'type:'``.
Both fire deep in the model layer, where only the parsed frontmatter is in
hand, so the log said something was wrong in a KB of thousands of files and
not which one. The repository loader that read the file now names it, relative
to the KB root. No file is changed, and each file is still indexed as before.
"""

from __future__ import annotations

import logging

from pyrite.config import KBConfig, KBType
from pyrite.storage.repository import KBRepository

BAD_PROV = "---\ntype: note\ntitle: Bad Prov\nprovenance: from a book\n---\nBody.\n"
LIST_PROV = "---\ntype: note\ntitle: List Prov\nprovenance:\n  - one\n  - two\n---\nBody.\n"
NO_TYPE = "---\ntitle: Timeline Events\nstatus: draft\n---\nBody.\n"
CLEAN = "---\ntype: note\ntitle: Clean\n---\nBody.\n"


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def test_load_warnings_name_the_file_relative_to_the_kb_root(tmp_path, caplog):
    kb_path = tmp_path / "kb"
    (kb_path / "notes").mkdir(parents=True)
    files = {
        "bad-prov.md": BAD_PROV,
        "_index.md": NO_TYPE,
        "notes/list-prov.md": LIST_PROV,
        "clean.md": CLEAN,
    }
    for name, text in files.items():
        (kb_path / name).write_text(text, encoding="utf-8")
    before = {name: (kb_path / name).read_bytes() for name in files}
    repo = KBRepository(KBConfig(name="t", path=kb_path, kb_type=KBType.GENERIC))

    with caplog.at_level(logging.WARNING):
        loaded = {
            path.relative_to(kb_path).as_posix(): entry for entry, path in repo.list_entries()
        }

    messages = _warnings(caplog)
    for name, needle in [
        ("bad-prov.md", "malformed provenance"),
        ("_index.md", "missing 'type:'"),
        ("notes/list-prov.md", "malformed provenance"),
    ]:
        named = [m for m in messages if m.startswith(f"{name}: ") and needle in m]
        assert len(named) == 1, (name, messages)
    # The clean file is not named, and no warning is left without a file.
    assert not any("clean.md" in m for m in messages), messages
    assert len(messages) == 3, messages

    # Which files are indexed, and as what type, is unchanged; nothing on disk changed.
    assert set(loaded) == set(files)
    assert {name: type(entry).__name__ for name, entry in loaded.items()} == {
        "bad-prov.md": "NoteEntry",
        "_index.md": "NoteEntry",
        "notes/list-prov.md": "NoteEntry",
        "clean.md": "NoteEntry",
    }
    assert {name: (kb_path / name).read_bytes() for name in files} == before
