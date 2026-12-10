"""`pyrite wiki quality <id> <level>` writes the level it reports (#2322)."""

from __future__ import annotations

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


def _on_disk(world) -> str:
    return (world.kb_path(KB) / "sample-article.md").read_text()


def test_setting_a_level_changes_only_the_quality_line(world):
    before = _on_disk(world).splitlines()

    result = world.cli("wiki", "quality", "sample-article", "C", "-k", KB)

    assert result.exit_code == 0, result.output
    assert "Quality for sample-article set to C" in result.output
    after = _on_disk(world).splitlines()
    assert after == ["quality: C" if line == "quality: stub" else line for line in before]


def test_the_level_that_was_set_is_the_level_that_is_read_back(world):
    world.cli("wiki", "quality", "sample-article", "C", "-k", KB)

    result = world.cli("wiki", "quality", "sample-article", "-k", KB)

    assert result.exit_code == 0, result.output
    assert "Quality: C" in result.output


def test_a_missing_entry_is_not_found_and_nothing_is_written(world):
    before = _on_disk(world)

    result = world.cli("wiki", "quality", "no-such-article", "C", "-k", KB)

    assert result.exit_code == 1, result.output
    assert "NOT_FOUND" in result.output, result.output
    assert "set to" not in result.output
    assert _on_disk(world) == before


def test_an_unknown_level_is_a_usage_error_and_nothing_is_written(world):
    before = _on_disk(world)

    result = world.cli("wiki", "quality", "sample-article", "bogus", "-k", KB)

    assert result.exit_code == 2, result.output
    assert "USAGE_ERROR" in result.output
    for level in ("stub", "start", "C", "B", "GA", "FA"):
        assert level in result.output
    assert _on_disk(world) == before


def test_a_level_the_article_does_not_qualify_for_is_refused_and_nothing_is_written(world):
    before = _on_disk(world)

    result = world.cli("wiki", "quality", "sample-article", "GA", "-k", KB)

    assert result.exit_code == 1, result.output
    assert "SCHEMA_VIOLATION" in result.output
    assert "ga_min_sources" in result.output
    assert "at least 3 sources" in result.output
    assert "set to" not in result.output
    assert _on_disk(world) == before
