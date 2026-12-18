"""`pyrite collections query` on an empty page (#1968).

An empty result is an ordinary result: the machine formats print the same
envelope as a non-empty answer, with an empty list. Only ``--format rich``
prints the "No entries matched the query." sentence.
"""

from __future__ import annotations

import json

import pytest
import yaml

KB = "test-kb"


@pytest.fixture
def query_world(cli_world):
    world = cli_world()
    for number in range(3):
        world.add_entry(
            "test-kb",
            f"---\nid: note-{number}\ntype: note\ntitle: Note {number}\n---\nBody.\n",
        )
    return world


def _run(world, *args: str):
    result = world.cli("collections", "query", *args)
    assert result.exit_code == 0, result.output
    return result.stdout


def test_empty_query_json_prints_empty_envelope(query_world):
    assert json.loads(_run(query_world, "type:nosuch", "-k", KB, "--format", "json")) == {
        "entries": [],
        "total": 0,
        "query": "type:nosuch",
    }


def test_empty_query_default_format_is_json(query_world):
    assert json.loads(_run(query_world, "type:nosuch", "-k", KB)) == {
        "entries": [],
        "total": 0,
        "query": "type:nosuch",
    }


def test_empty_query_yaml_prints_empty_envelope(query_world):
    assert yaml.safe_load(_run(query_world, "type:nosuch", "-k", KB, "--format", "yaml")) == {
        "entries": [],
        "total": 0,
        "query": "type:nosuch",
    }


def test_page_past_end_keeps_total(query_world):
    assert json.loads(_run(query_world, "type:note offset:10", "-k", KB, "--format", "json")) == {
        "entries": [],
        "total": 3,
        "query": "type:note offset:10",
    }


def test_empty_query_rich_keeps_sentence(query_world):
    assert "No entries matched the query." in _run(
        query_world, "type:nosuch", "-k", KB, "--format", "rich"
    )


def test_empty_query_csv_and_markdown_do_not_crash(query_world):
    for fmt in ("csv", "markdown"):
        out = _run(query_world, "type:nosuch", "-k", KB, "--format", fmt)
        assert "No entries matched the query." not in out
