"""Grammar, directive, and skill-sync tests for docs/tutorials/agentic-development.md (#1894, #1895)."""

import re
import shlex
from pathlib import Path

from tests.test_doc_kb_lifecycle_skill import (
    _typers_click_exception,
    commands,
    parse_command,
)

REPO = Path(__file__).resolve().parents[1]
TUTORIAL = REPO / "docs" / "tutorials" / "agentic-development.md"
SKILLS_DIR = REPO / "extensions" / "software-kb" / "skills"
FIXTURE_KB = REPO / "tests" / "fixtures" / "tutorials" / "agentic-development" / "kb"


def test_every_pyrite_command_on_agentic_development_tutorial_parses():
    errors = []
    count = 0
    for example in commands(TUTORIAL.read_text(encoding="utf-8")):
        count += 1
        try:
            parse_command(example)
        except _typers_click_exception() as exc:
            errors.append(f"{example}: {exc.format_message()}")
    assert count >= 25, f"Expected at least 25 pyrite commands on the page, found {count}"
    assert not errors, "\n".join(errors)


def _fixture_link_relations() -> set[str]:
    """Every `relation:` value under a `links:` row in the tutorial's fixture KB."""
    relations: set[str] = set()
    for path in FIXTURE_KB.rglob("*.md"):
        relations.update(
            re.findall(r"^\s+relation:\s*(\S+)\s*$", path.read_text(encoding="utf-8"), re.M)
        )
    return relations


def test_act_2_prompt_and_bootstrap_skill_request_every_fixture_relation():
    """#2369: the seed fixture is what following Act 2's prompt produces.

    Every link the fixture carries must be one the prompt asks for, or a reader
    who follows the prompt word for word gets a KB the later acts do not show.
    """
    tutorial_text = TUTORIAL.read_text(encoding="utf-8")
    act_2 = tutorial_text.split("## Act 2:", 1)[1].split("## Act 3:", 1)[0]
    prompt_match = re.search(r"```text\n(.*?)```", act_2, re.S)
    assert prompt_match, "the Act 2 prompt block is missing"
    prompt = prompt_match.group(1)
    bootstrap = (SKILLS_DIR / "project-memory-bootstrap" / "SKILL.md").read_text(encoding="utf-8")
    relations = _fixture_link_relations()
    assert "related_to" in relations, "the fixture no longer exercises the item-to-component link"
    missing = sorted(
        relation for relation in relations if relation not in prompt and relation not in bootstrap
    )
    assert not missing, (
        "fixture relations neither the Act 2 prompt nor the bootstrap skill asks for: "
        + ", ".join(missing)
    )


def _sw_session_verbs(markdown_text: str) -> list[str]:
    """Ordered `pyrite sw <verb>` workflow verbs in a section or skill pair.

    Collapses only consecutive duplicate invocations (e.g. a second `claim`
    demonstrating refusal) without masking reordered steps across phases.
    """
    verbs: list[str] = []
    session_set = {
        "board",
        "backlog",
        "pull-next",
        "transition",
        "context-for-item",
        "claim",
        "log",
        "submit",
    }
    for cmd in commands(markdown_text):
        parts = shlex.split(cmd)
        if len(parts) >= 3 and parts[0] == "pyrite" and parts[1] == "sw":
            verb = parts[2]
            if verb in session_set and (not verbs or verbs[-1] != verb):
                verbs.append(verb)
    return verbs


def _is_subsequence(needle: list[str], haystack: list[str]) -> bool:
    it = iter(haystack)
    return all(item in it for item in needle)


def test_hand_cycle_and_session_skills_follow_documented_sw_verb_sequences():
    """#1895 acceptance 4: the page's Act 3 hand cycle and the session-start +
    session-wrap skills share the documented `pyrite sw` workflow backbone in
    order (`board`, `backlog`, `pull-next`, `transition`, `context-for-item`,
    `claim`, `log`, `submit`) while preserving each sequence's step order."""
    tutorial_text = TUTORIAL.read_text(encoding="utf-8")
    act3_text = tutorial_text.split("## Act 3:")[1].split("## Act 4:")[0]
    # Strip the introductory prompt block so we measure the deterministic hand cycle blocks.
    hand_cycle_text = re.sub(r"```text\n.*?```", "", act3_text, flags=re.S)

    start_steps = (SKILLS_DIR / "session-start" / "SKILL.md").read_text(encoding="utf-8")
    wrap_text = (SKILLS_DIR / "session-wrap" / "SKILL.md").read_text(encoding="utf-8")
    # In session-wrap, Step 0 only notes pull-next/claim as a recovery fallback; Steps 1–5 are the wrap sequence.
    wrap_main = wrap_text.split("### 1. Log the work session", 1)[1]

    backbone = [
        "board",
        "backlog",
        "pull-next",
        "transition",
        "context-for-item",
        "claim",
        "log",
        "submit",
    ]
    hand_cycle = _sw_session_verbs(hand_cycle_text)
    skill_flow = _sw_session_verbs(start_steps) + _sw_session_verbs(wrap_main)

    assert _is_subsequence(backbone, hand_cycle)
    assert _is_subsequence(backbone, skill_flow)
    assert hand_cycle == [
        "board",
        "backlog",
        "pull-next",
        "transition",
        "pull-next",
        "context-for-item",
        "claim",
        "log",
        "submit",
    ]
    assert skill_flow == [
        "board",
        "backlog",
        "pull-next",
        "backlog",
        "transition",
        "context-for-item",
        "claim",
        "pull-next",
        "log",
        "submit",
    ]
