"""A word a CLI command does not know is a usage error, not a plain refusal (#2321).

`wiki review <id> <action>`, `social vote <id> <direction>` and
`export collection --bundle/--sources` each checked their closed set of words by hand
inside the command and answered an unknown word with exit 1. Every other closed-choice
option refuses before the command runs: exit 2, `error_code: USAGE_ERROR`.
"""

from __future__ import annotations

import json

import pytest
from click import unstyle

from pyrite.arguments import EXPORT_BUNDLE, EXPORT_SOURCES
from pyrite.config import KBConfig
from pyrite.renderers.notebooklm import BundleStrategy, SourceMode
from tests._world import build_world


@pytest.fixture
def world(tmp_path):
    result = build_world(
        tmp_path,
        kbs=[KBConfig(name="k", path=tmp_path / "k", kb_type="generic")],
        rest=False,
    )
    try:
        yield result
    finally:
        result.close()


CASES = [
    (("wiki", "review", "some-article", "bogus"), "action", ("approve", "reject", "comment")),
    (("social", "vote", "some-writeup", "sideways"), "direction", ("up", "down")),
    (
        ("export", "collection", "some-coll", "-k", "k", "--bundle", "bogus"),
        "--bundle",
        ("auto", "none", "by-type", "single"),
    ),
    (
        ("export", "collection", "some-coll", "-k", "k", "--sources", "bogus"),
        "--sources",
        ("public", "full", "redact"),
    ),
]


@pytest.mark.cli
@pytest.mark.parametrize(("args", "name", "choices"), CASES)
def test_unknown_word_is_a_usage_error_naming_the_choices(world, tmp_path, args, name, choices):
    result = (
        world.cli(*args, "-o", str(tmp_path / "out")) if args[0] == "export" else world.cli(*args)
    )

    output = unstyle(result.output)
    assert result.exit_code == 2, output
    assert "Traceback" not in output
    document = json.loads(next(line for line in output.splitlines() if line.startswith("{")))
    assert document["error_code"] == "USAGE_ERROR"
    assert ", ".join(choices) in document["error"]
    assert not (tmp_path / "out").exists(), "an export ran before the refusal"


@pytest.mark.control(reason="the declared words are exactly the renderer's enum values")
def test_export_choices_match_the_renderer_enums():
    assert EXPORT_BUNDLE.choices == tuple(member.value for member in BundleStrategy)
    assert EXPORT_SOURCES.choices == tuple(member.value for member in SourceMode)
