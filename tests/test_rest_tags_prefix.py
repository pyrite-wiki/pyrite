"""Tag prefixes and limits through the REST endpoint."""

import pytest

from pyrite.config import KBConfig
from tests._world import build_world


@pytest.fixture
def client(tmp_path):
    kb = KBConfig(name="test-kb", path=tmp_path / "notes", kb_type="generic")
    world = build_world(tmp_path, kbs=[kb])
    try:
        notes = ["common, zebra, ze_literal", "common, zebra, ze%literal", "common, Zebra"]
        for i, tags in enumerate(notes):
            world.add_entry(
                kb.name, f"---\nid: note-{i}\ntype: note\ntitle: Note {i}\ntags: [{tags}]\n---\n"
            )
        yield world.client
    finally:
        world.close()


@pytest.mark.parametrize("kb", [None, "test-kb"])
def test_prefix_filters_before_limit(client, kb):
    params = {"prefix": "ze", "limit": 1}
    if kb:
        params["kb"] = kb
    response = client.get("/api/tags", params=params)

    assert response.status_code == 200
    assert response.json() == {"count": 1, "tags": [{"name": "zebra", "count": 2}]}


@pytest.mark.control(reason="The REST prefix uses literal, case-sensitive matching")
@pytest.mark.parametrize(
    ("prefix", "tag"), [("Ze", "Zebra"), ("ze_", "ze_literal"), ("ze%", "ze%literal")]
)
def test_prefix_keeps_literal_matching(client, prefix, tag):
    response = client.get("/api/tags", params={"prefix": prefix})

    assert response.status_code == 200
    assert response.json() == {"count": 1, "tags": [{"name": tag, "count": 1}]}


@pytest.mark.control(reason="An explicitly empty prefix leaves the results unfiltered")
def test_empty_prefix_still_limits_results(client):
    response = client.get("/api/tags", params={"prefix": "", "limit": 1})

    assert response.status_code == 200
    assert response.json() == {"count": 1, "tags": [{"name": "common", "count": 3}]}
