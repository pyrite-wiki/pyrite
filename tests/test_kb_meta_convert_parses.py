"""``pyrite kb meta move`` and ``inline`` parse an entry a fixed number of
times, however many values they convert (#3026).

Bytes and records are the other half of the property: a conversion that
parses once writes what one that parses per value writes.
"""

from __future__ import annotations

import json

import pytest
from ruamel.yaml import YAML

from pyrite.config import KBConfig
from tests._world import build_world

KB_YAML = """name: kb
types:
  note:
    meta_fields:
      - review_note
      - claims[].verified
      - claims[].verified_date
      - provenance.agent_confidence
"""


def _entry(claims: int) -> str:
    items = "".join(
        f"  - id: c{i}\n    verified: true\n    text: Claim {i}\n    verified_date: 2026-01-02\n"
        for i in range(claims)
    )
    return (
        "---\nid: e\ntype: note\ntitle: E\nreview_note: seen\nclaims:\n"
        f"{items}provenance:\n  by: ana\n  agent_confidence: 0.5\n---\nBody.\n"
    )


@pytest.fixture
def world_of(tmp_path):
    made = []

    def make(claims: int):
        kb = tmp_path / f"kb{claims}"
        kb.mkdir()
        (kb / "kb.yaml").write_text(KB_YAML)
        (kb / "e.md").write_text(_entry(claims))
        world = build_world(tmp_path / f"world{claims}", kbs=[KBConfig(name="kb", path=kb)])
        made.append(world)
        return world, kb

    yield make
    for world in made:
        world.close()


def _parses(monkeypatch, world, *args: str) -> tuple[int, dict]:
    """How many times ruamel parsed a document during one command."""
    count = 0
    with monkeypatch.context() as patch:
        for name in ("compose", "load"):
            real = getattr(YAML, name)

            def counted(self, *a, _real=real, **kw):
                nonlocal count
                count += 1
                return _real(self, *a, **kw)

            patch.setattr(YAML, name, counted)
        result = world.cli("kb", "meta", *args, "-k", "kb", "--no-commit", "--format", "json")
    assert result.exit_code == 0, result.output
    return count, json.loads(result.stdout)


@pytest.mark.parametrize("action", ["move", "inline"])
def test_the_number_of_parses_does_not_grow_with_the_values(world_of, monkeypatch, action):
    """The dry run plans everything the real run writes: 2 claims (6 values)
    and 40 claims (82 values) take the same number of parses."""
    counts = {}
    for claims in (2, 40):
        world, kb = world_of(claims)
        before = (kb / "e.md").read_text()
        if action == "inline":
            _parses(monkeypatch, world, "move")
            assert "verified" not in (kb / "e.md").read_text()
        counts[claims], data = _parses(monkeypatch, world, action, "--dry-run")
        assert len(data["entries"][0]["fields"]) == 2 * claims + 2
        if action == "inline":
            _parses(monkeypatch, world, "inline")
            assert (kb / "e.md").read_text() == before
    assert counts[40] == counts[2]
