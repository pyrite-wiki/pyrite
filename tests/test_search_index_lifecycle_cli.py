"""`pyrite search` builds an empty index and warns on a stale one (#380).

Both paths used to be reached through ``IndexManager`` in the command; they now
go through ``KBService``. These tests drive the CLI against a real KB and a real
index, with nothing mocked, so a regression in either shows in the output.
"""

import json
import os
import time

import pytest

from pyrite.config import KBConfig


def _world(cli_world, tmp_path):
    kb_path = tmp_path / "kb"
    # Build the world while the KB directory is empty so build_world()'s initial
    # index leaves the index empty; then drop the markdown file on disk.
    world = cli_world(kbs=[KBConfig(name="kb", path=kb_path, kb_type="generic")])
    (kb_path / "a.md").write_text("---\nid: a\ntitle: Needle\ntype: note\n---\nneedle body\n")
    return kb_path, world


@pytest.mark.control(
    reason="characterization: a refactor keeps this behaviour; the layer-boundary ratchet is the red"
)
def test_search_on_an_empty_index_builds_it_and_finds_the_entry(cli_world, tmp_path):
    _, world = _world(cli_world, tmp_path)
    result = world.cli("search", "needle", "--format", "json")
    assert result.exit_code == 0, result.exception or result.output
    assert "Index is empty. Building index..." in result.stderr
    assert "Index is empty" not in result.stdout
    assert [r["id"] for r in json.loads(result.stdout)["results"]] == ["a"]


@pytest.mark.control(
    reason="characterization: a refactor keeps this behaviour; the layer-boundary ratchet is the red"
)
def test_search_warns_on_stderr_when_a_file_is_newer_than_the_index(cli_world, tmp_path):
    kb_path, world = _world(cli_world, tmp_path)
    first = world.cli("search", "needle", "--format", "json")
    assert first.exit_code == 0, first.exception or first.output
    assert "stale" not in first.stderr
    later = time.time() + 60
    os.utime(kb_path / "a.md", (later, later))
    result = world.cli("search", "needle", "--format", "json")
    assert result.exit_code == 0, result.exception or result.output
    assert "index may be stale for: kb" in result.stderr
    assert "stale" not in result.stdout
    assert json.loads(result.stdout)["count"] == 1
