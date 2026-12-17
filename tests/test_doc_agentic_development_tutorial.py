"""Grammar, directive, and skill-sync tests for docs/tutorials/agentic-development.md (#1894, #1895)."""

import json
import os
import re
import shlex
import subprocess
import sys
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


_ELIDED_OBJECT = {"__elided__": True}


def _parse_elided_json_excerpt(block: str) -> dict:
    """Parse a JSON output excerpt that uses `{ ... }` and standalone `...` lines."""
    cleaned = re.sub(r"\{\s*\.\.\.\s*\}", json.dumps(_ELIDED_OBJECT), block)
    cleaned = re.sub(r"^\s*\.\.\.\s*,?\s*$", "", cleaned, flags=re.M)
    cleaned = re.sub(r",(\s*[}\]])", r"\1", cleaned)
    parsed = json.loads(cleaned)
    assert isinstance(parsed, dict)
    return parsed


def _assert_excerpt_matches(shown: dict, actual: dict, path: str = "") -> None:
    for key, value in shown.items():
        dotted = f"{path}.{key}" if path else key
        assert key in actual, f"tutorial excerpt key {dotted!r} is not printed by orient"
        if value == _ELIDED_OBJECT:
            assert isinstance(actual[key], dict), (
                f"tutorial excerpt shows {dotted!r} as an object, got {type(actual[key]).__name__}"
            )
        elif isinstance(value, dict):
            assert isinstance(actual[key], dict), (
                f"tutorial excerpt shows {dotted!r} as an object, got {type(actual[key]).__name__}"
            )
            _assert_excerpt_matches(value, actual[key], dotted)
        else:
            assert actual[key] == value, (
                f"tutorial excerpt {dotted!r} is {value!r}, real orient printed {actual[key]!r}"
            )


def test_act_1_orient_excerpt_and_directives_match_real_output(tmp_path):
    """#2367: Act 1 step 4's orient excerpt and expect-text phrases match real orient output."""
    tutorial_text = TUTORIAL.read_text(encoding="utf-8")
    step_4 = tutorial_text.split("### 4. Let the KB explain itself", 1)[1].split("### 5.", 1)[0]

    phrases = [
        m.group(1).strip()
        for m in re.finditer(r"<!--\s*runner:\s*expect-text\s+(.*?)\s*-->", step_4)
    ]
    assert phrases, "Act 1 step 4 has no runner: expect-text directives"

    json_match = re.search(r"```json\n(.*?)```", step_4, re.S)
    assert json_match, "Act 1 step 4 has no JSON excerpt block"
    shown = _parse_elided_json_excerpt(json_match.group(1))

    # Run in a fresh subprocess with a throwaway HOME so plugin state from
    # earlier in-process tests cannot mask the software-kb orient supplement.
    home = tmp_path / "home"
    home.mkdir()
    pyrite_dir = home / ".pyrite"
    env = {
        **os.environ,
        "HOME": str(home),
        "PYRITE_CONFIG_DIR": str(pyrite_dir),
        "PYRITE_DATA_DIR": str(pyrite_dir),
    }
    pyrite_bin = str(Path(sys.executable).with_name("pyrite"))
    kb_path = tmp_path / "itsdangerous" / "kb"
    kb_path.parent.mkdir()

    init_res = subprocess.run(
        [pyrite_bin, "init", "-t", "software", "-p", str(kb_path), "--name", "itsdangerous"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert init_res.returncode == 0, init_res.stdout + init_res.stderr

    orient_res = subprocess.run(
        [pyrite_bin, "orient", "-k", "itsdangerous", "--detail", "brief"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert orient_res.returncode == 0, orient_res.stdout + orient_res.stderr

    real_output = orient_res.stdout
    real_data = json.loads(real_output)

    for phrase in phrases:
        assert phrase in real_output, (
            f"expect-text phrase {phrase!r} is not a verbatim substring of orient output"
        )
    _assert_excerpt_matches(shown, real_data)
