"""Unknown is never false (#2569, ADR-0055 3a.4, recorded decision 26).

For a sub-key a KB declares split, a missing value is unknown: the index's
source ``verified`` column is NULL rather than 0, the JSON read leaves the key
out of the item, ``Source.from_dict`` fills neither ``verified: False`` nor
``confidence: "unverified"``, and the rich read prints ``unknown``. A KB that
does not declare the sub-key keeps today's meaning (0, ``False``).

The input is the vector
``conformance/meta/rebuild/source-attaches-by-url-and-hash.json`` (its copy in
``tests/_kb_meta_inputs.py``): its ledger verifies the first source only.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.schema.provenance import Source
from tests._kb_meta_inputs import INPUTS
from tests._world import build_world

VECTOR = INPUTS["source-attaches-by-url-and-hash"]

DECLARING = (
    "name: kb\ntypes:\n  source_note:\n    meta_fields:\n"
    "      - sources[].verified\n      - sources[].verified_date\n      - claims[].outcome\n"
)


def _world(tmp_path: Path, kb_yaml: str, ledger: bool = True):
    kb = tmp_path / "kb"
    kb.mkdir(parents=True)
    (kb / "kb.yaml").write_text(kb_yaml)
    (kb / "river-survey.md").write_text(VECTOR["entry"])
    if ledger:
        (kb / ".kb" / "meta").mkdir(parents=True)
        (kb / ".kb" / "meta" / "river-survey.jsonl").write_text(VECTOR["ledger"])
    world = build_world(tmp_path / "world", kbs=[KBConfig(name="kb", path=kb)])
    world.cli("index", "sync", "-k", "kb", "--no-embed")
    return world, kb


def _column(world) -> list:
    """The ``verified`` column as the index stores it, read with SQL."""
    rows = world.db._raw_conn.execute(
        "SELECT verified FROM source WHERE entry_id = 'river-survey' AND kb_name = 'kb' ORDER BY id"
    ).fetchall()
    return [r[0] for r in rows]


def test_the_index_column_is_the_rebuilt_value_and_null_when_unknown(tmp_path):
    world, _ = _world(tmp_path, DECLARING)
    try:
        assert _column(world) == [1, None, None]
    finally:
        world.close()


def test_deleting_the_index_and_rebuilding_returns_the_same_meta(tmp_path):
    world, _ = _world(tmp_path, DECLARING)
    try:
        before = json.loads(world.cli("get", "river-survey", "-k", "kb", "--format", "json").stdout)
        world.cli("index", "build", "-k", "kb", "--no-embed")
        after = json.loads(world.cli("get", "river-survey", "-k", "kb", "--format", "json").stdout)
        assert _column(world) == [1, None, None]
    finally:
        world.close()
    assert after["kb_meta"] == before["kb_meta"]
    assert after["sources"] == before["sources"]


@pytest.mark.parametrize("surface", ["cli", "mcp", "rest"])
def test_the_json_read_shows_no_ledger_value_in_the_sources(tmp_path, surface):
    world, _ = _world(tmp_path, DECLARING)
    try:
        if surface == "cli":
            got = json.loads(
                world.cli("get", "river-survey", "-k", "kb", "--format", "json").stdout
            )
        elif surface == "mcp":
            got = world.mcp()._dispatch_tool(
                "kb_get", {"kb_name": "kb", "entry_id": "river-survey", "fields": ["sources"]}
            )["entry"]
        else:
            got = world.client.get("/api/entries/river-survey", params={"kb": "kb"}).json()
    finally:
        world.close()
    # The file says nothing of `verified`: the read's sources say nothing
    # either. The ledger's value is meta, under `kb_meta`, never merged into
    # the fields (#2569 "Reads"); the row id of an unchanged source is kept.
    assert [s.get("verified", "absent") for s in got["sources"]] == ["absent"] * 3
    assert all(s["id"] is not None for s in got["sources"])
    assert got["kb_meta"]["fields"]["sources"][0] == {
        "verified": True,
        "verified_date": "2026-02-01",
    }
    assert "sources[1].verified" in got["kb_meta"]["unknown"]


def test_a_null_verified_in_the_file_is_the_files_value(tmp_path):
    """`verified: ~` is the file's own value, not verified or cleared, and the
    file wins (ADR-0055 3.5, 3a.6; maintainer decision on #2620, 2026-12-19;
    vector `rebuild/file-null-wins`). The ledger's record for that sub-key is
    reported under `both` and supplies nothing: not the read, not the index
    column. A null is never false: it is listed under `unknown`."""
    world, kb = _world(tmp_path, DECLARING)
    text = (
        VECTOR["entry"]
        .replace("    quote: The river rose.\n", "    quote: The river rose.\n    verified: ~\n")
        .replace(
            "    quote: The gauge read 7.\n", "    quote: The gauge read 7.\n    verified: null\n"
        )
    )
    assert text.count("verified") == 2
    (kb / "river-survey.md").write_text(text)
    try:
        world.cli("index", "sync", "-k", "kb", "--no-embed")
        got = json.loads(world.cli("get", "river-survey", "-k", "kb", "--format", "json").stdout)
        mcp = world.mcp()._dispatch_tool(
            "kb_get", {"kb_name": "kb", "entry_id": "river-survey", "fields": ["sources"]}
        )["entry"]
        rest = world.client.get("/api/entries/river-survey", params={"kb": "kb"}).json()
        column = _column(world)
    finally:
        world.close()
    # Before the decision the ledger's `true` filled the column: [1, None, None].
    assert column == [None, None, None]
    for read in (got, mcp, rest):
        assert [s.get("verified", "absent") for s in read["sources"]] == ["absent"] * 3
        assert "verified" not in read["kb_meta"]["fields"]["sources"][0]
        assert read["kb_meta"]["fields"]["sources"][0]["verified_date"] == "2026-02-01"
        assert read["kb_meta"]["both"] == ["sources[0].verified"]
        assert "sources[0].verified" in read["kb_meta"]["unknown"]
        assert "sources[1].verified" in read["kb_meta"]["unknown"]


def test_the_rich_read_prints_unknown_for_an_unknown_verified(tmp_path):
    world, _ = _world(tmp_path, DECLARING)
    try:
        out = world.cli("get", "river-survey", "-k", "kb", "--format", "rich").stdout
    finally:
        world.close()
    lines = [line for line in out.splitlines() if "Notebook" in line]
    assert lines and "unknown" in lines[0]


@pytest.mark.control(reason="a KB that does not declare the sub-key keeps today's 0")
def test_a_kb_that_does_not_declare_it_keeps_zero(tmp_path):
    world, _ = _world(tmp_path, "name: kb\n", ledger=False)
    try:
        assert _column(world) == [0, 0, 0]
        out = world.cli("get", "river-survey", "-k", "kb", "--format", "rich").stdout
    finally:
        world.close()
    assert "unknown" not in out


def test_an_absent_ledger_reads_unknown_never_false(tmp_path):
    world, _ = _world(tmp_path, DECLARING, ledger=False)
    try:
        assert _column(world) == [None, None, None]
    finally:
        world.close()


def test_source_from_dict_fills_neither_false_nor_unverified():
    source = Source.from_dict({"title": "Notebook"})
    assert source.verified is None
    assert source.confidence is None
    # Written back, an unknown is not spelled as a value.
    assert source.to_dict() == {"title": "Notebook", "url": ""}


@pytest.mark.control(reason="a source that says it is verified still is")
def test_source_from_dict_keeps_written_values():
    source = Source.from_dict({"title": "T", "verified": False, "confidence": "unverified"})
    assert source.verified is False
    assert source.confidence == "unverified"


@pytest.mark.control(reason="notebooklm already badges only a set confidence; pinned for None")
def test_a_renderer_shows_no_badge_for_an_unknown_confidence():
    from pyrite.renderers.notebooklm import SourceMode, _render_sources

    (line,) = _render_sources(
        [Source.from_dict({"title": "Notebook", "url": "u"})], SourceMode.PUBLIC
    )
    assert line == '- "Notebook" u'
