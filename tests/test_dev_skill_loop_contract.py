"""The ``pyrite-dev`` skill serves two readers (#2129, Theme A).

An outside contributor with only a GitHub issue, and the maintainer's loop,
which runs outside this repository, dispatches workers that load this same
skill and cites its sections and report fields by name. A contributor cannot
see those citations, so this file pins them: the sections, anchors and field
names the loop relies on stay, and every loop term a contributor may meet is
defined in the skill's glossary.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SKILL = REPO / ".claude" / "skills" / "pyrite-dev" / "SKILL.md"
HISTORY = REPO / ".claude" / "skills" / "pyrite-dev" / "history.md"


def _text() -> str:
    return SKILL.read_text(encoding="utf-8")


def _section(title: str) -> str:
    text = _text()
    start = text.index(f"\n## {title}\n")
    nxt = text.find("\n## ", start + 1)
    return text[start : nxt if nxt != -1 else len(text)]


def _slugs() -> set[str]:
    slugs = set()
    for line in _text().splitlines():
        if line.startswith("## "):
            slug = re.sub(r"[^\w\s-]", "", line[3:].strip().lower())
            slugs.add(re.sub(r"\s", "-", slug))
    return slugs


@pytest.mark.control(reason="pins sections that existed before #2129")
@pytest.mark.parametrize(
    "anchor",
    [
        "before-you-build",
        "verification",
        "finishing-the-report",
        "capture-what-you-learned",
        "test-driven-development",
    ],
)
def test_the_anchors_other_docs_link_still_resolve(anchor):
    assert anchor in _slugs()


@pytest.mark.control(reason="pins field names that existed before #2129")
@pytest.mark.parametrize(
    "field",
    [
        "Evidence:",
        "Covers:",
        "Learned:",
        "Captured in:",
        "Tokens:",
        "Unsure:",
        "Changed:",
        "Worktree:",
        "Pushed:",
        "Closes:",
        "Guards:",
        "Left:",
    ],
)
def test_every_report_field_the_loop_reads_is_kept(field):
    report = _section("Finishing: the report")
    # Anywhere on a line: the old report put `Worktree:` after `Branch:`.
    assert re.search(rf"(^|\s){re.escape(field)}", report, re.M), field


@pytest.mark.control(reason="pins wording that existed before #2129")
def test_before_you_build_keeps_the_groom_steps_the_loop_cites():
    before = _section("Before you build")
    for phrase in (
        "test the groom's riskiest assumption",
        '"this groom is wrong',
        "mission brief (a goal state and invariants, not",
        "groom's open questions",
        'When the property says "every" or "all"',
        "Run the tests before you change anything.",
    ):
        # Wrapped and case-folded: the steps became conditional, so a
        # sentence may now start mid-line ("If ..., test the groom's ...").
        assert phrase.lower() in re.sub(r"\s+", " ", before).lower(), phrase
    assert HISTORY.exists()


def test_the_report_splits_core_from_the_dispatched_block():
    report = _section("Finishing: the report")
    blocks = re.findall(r"```\n(.*?)```", report, re.S)
    assert len(blocks) == 2, "a core block and a dispatched block"
    core, dispatched = blocks
    for field in ("Worktree:", "Pushed:", "Changed:", "Tokens:"):
        assert field in dispatched and field not in core, field
    for field in ("Evidence:", "Covers:", "Learned:", "Captured in:", "Unsure:", "Left:"):
        assert field in core, field


def test_every_loop_term_is_in_the_glossary():
    glossary = _section("Glossary")
    for term in ("Groom", "Mission brief", "Cold read", "Andon", "Tick", "verify-red"):
        assert f"**{term}**" in glossary, term


def test_the_history_rewrite_is_optional_and_the_pr_does_not_stay_a_draft():
    text = _text()
    assert "Clean the history (optional)" in text
    assert "The PR stays a draft" not in text
