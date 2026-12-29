"""The example KB and answer in `docs/kb-format.md` and `docs/json-contracts.md`
are what Pyrite does with them."""

from __future__ import annotations

import json
import re
from pathlib import Path

from pyrite.config import KBConfig
from tests._world import build_world

DOCS = Path(__file__).parents[2] / "docs"


def block(name: str, language: str, holding: str) -> str:
    text = (DOCS / name).read_text(encoding="utf-8")
    found = [b for b in re.findall(rf"```{language}\n(.*?)```", text, re.S) if holding in b]
    assert len(found) == 1, (name, holding, len(found))
    return found[0]


def test_the_documented_slots_give_the_documented_aggregate(tmp_path):
    root = tmp_path / "k"
    root.mkdir()
    (root / "kb.yaml").write_text("name: k\n" + block("kb-format.md", "yaml", "slots:"))
    world = build_world(
        tmp_path,
        kbs=[KBConfig(name="k", path=root, kb_type="generic")],
        settings={"auto_embed": False},
        rest=False,
    )
    try:
        for i, (amount, unit) in enumerate([("100.25", "USD"), ("50", "USD"), ("40", "EUR")]):
            fields = f"-f amount={amount} -f currency={unit} -f signed=2024-01-0{i + 1}".split()
            done = world.cli("create", "-k", "k", "-t", "deal", "--title", f"D{i}", *fields)
            assert done.exit_code == 0, done.output
        done = world.cli("list-entries", "-k", "k", "--agg", "sum(quantifiable.value) by type")
        assert done.exit_code == 0, done.output
    finally:
        world.close()
    assert json.loads(done.output) == json.loads(
        block("json-contracts.md", "json", '"quantifiable.value"')
    )
