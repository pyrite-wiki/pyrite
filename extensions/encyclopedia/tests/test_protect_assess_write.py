"""`wiki_protect` and `wiki_assess_quality` write the field they report (#2148)."""

from __future__ import annotations

import subprocess
import threading

import pytest

from pyrite.config import KBConfig
from tests._world import build_world

KB = "wiki"
ARTICLE = """---
id: sample-article
type: article
title: Sample Article
quality: stub
protection_level: none
---
Body text.
"""


@pytest.fixture
def world(tmp_path):
    w = build_world(
        tmp_path,
        kbs=[KBConfig(name=KB, path=tmp_path / KB, kb_type="encyclopedia")],
        rest=False,
    )
    w.add_entry(KB, ARTICLE, filename="sample-article.md")
    yield w
    w.close()


def _call(world, tool, **args):
    return world.mcp(tier="admin")._dispatch_tool(tool, {"kb_name": KB, **args})


def _on_disk(world) -> str:
    return (world.kb_path(KB) / "sample-article.md").read_text()


def test_protect_writes_the_level_to_the_file_and_index(world):
    result = _call(world, "wiki_protect", entry_id="sample-article", level="full")
    assert "error" not in result, result
    assert result["protected"] is True
    assert "protection_level: full" in _on_disk(world)
    assert "Body text." in _on_disk(world)

    from pyrite.services.kb_service import KBService
    from pyrite.storage.database import PyriteDB

    db = PyriteDB(world.config.settings.index_path)
    world.track_db(db)
    entry = KBService(world.config, db).get_entry("sample-article", KB, readable_kbs={KB})
    assert entry["protection_level"] == "full"


def test_assess_quality_writes_the_quality_to_the_file(world):
    result = _call(world, "wiki_assess_quality", entry_id="sample-article", quality="C")
    assert "error" not in result, result
    assert result["assessed"] is True
    assert result["quality"] == "C"
    assert "quality: C" in _on_disk(world)


def test_assess_quality_the_article_does_not_qualify_for_is_refused(world):
    result = _call(world, "wiki_assess_quality", entry_id="sample-article", quality="GA")
    assert result.get("error"), result
    assert not result.get("assessed")
    assert "quality: stub" in _on_disk(world)


@pytest.mark.parametrize(
    ("tool", "args", "flag"),
    [
        ("wiki_protect", {"level": "full"}, "protected"),
        ("wiki_assess_quality", {"quality": "GA"}, "assessed"),
    ],
)
def test_a_missing_entry_is_an_error_and_not_reported_done(world, tool, args, flag):
    result = _call(world, tool, entry_id="no-such-article", **args)
    assert result.get("error"), result
    assert not result.get(flag)
    assert not (world.kb_path(KB) / "no-such-article.md").exists()


@pytest.mark.parametrize(
    ("tool", "args", "field", "before"),
    [
        ("wiki_protect", {"level": "bogus"}, "protection_level", "none"),
        ("wiki_assess_quality", {"quality": "bogus"}, "quality", "stub"),
    ],
)
def test_an_invalid_value_is_refused_and_changes_nothing(world, tool, args, field, before):
    result = _call(world, tool, entry_id="sample-article", **args)
    assert result.get("error"), result
    assert f"{field}: {before}" in _on_disk(world)


@pytest.mark.parametrize(
    "tool,args",
    [("wiki_protect", {"level": "full"}), ("wiki_assess_quality", {"quality": "C"})],
)
def test_write_refusal_reaches_the_boundary_with_its_code(world, monkeypatch, tool, args):
    """A lock held too long is `StorageBusyError`, `retryable`: the same call
    can succeed once the other writer lets go. The lock is the entry file's
    own, held by another thread (as `tests/test_update_walks_every_surface.py`
    holds it), and the wait is the service's own bound, shortened for the
    test. A write refused this way changes nothing.

    The public text carries no path (`StorageBusyError`'s message is the
    lock's reason); `tests/test_mcp_missing_resource_codes.py` pins that with
    a path-bearing storage fault.
    """
    from pyrite.services import kb_service
    from pyrite.utils.file_lock import file_lock

    # The entry lock lives in the KB repository's git dir, so the KB is one.
    subprocess.run(
        ["git", "init", "-q"],
        cwd=world.kb_path(KB),
        check=True,
        capture_output=True,
        timeout=30,
    )
    entry = world.kb_path(KB) / "sample-article.md"
    before = entry.read_bytes()
    monkeypatch.setattr(kb_service, "_LOCK_TIMEOUT", 0.2)
    held, release = threading.Event(), threading.Event()

    def hold():
        with file_lock(entry):
            held.set()
            release.wait(5)

    other = threading.Thread(target=hold)
    other.start()
    try:
        assert held.wait(5), "the other writer never took the lock"
        result = _call(world, tool, entry_id="sample-article", **args)
    finally:
        release.set()
        other.join(5)

    assert result["retryable"] is True, result
    assert result["error_code"] != "INTERNAL", result
    assert entry.read_bytes() == before, "a refused write changed the file"
