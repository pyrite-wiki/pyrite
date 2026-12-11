"""docs/tutorials/a-wiki-in-20-minutes.md: what the page owes its reader (#1666).

The runner (scripts/run_tutorial.py, run by CI and scripts/release.py) proves
the commands. These tests pin what the runner cannot see: the page's shape
(one block or prompt per step, an "if yours differs" line), that its hand
tick is the worker skill's tick in the worker's order, and the shapes the
groom names (pinned clone placeholder, refusals, seeds, health scope).
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PAGE = REPO / "docs" / "tutorials" / "a-wiki-in-20-minutes.md"
WORKER = REPO / ".claude" / "skills" / "kb-research-worker" / "SKILL.md"

FENCE = re.compile(r"^```(\w*)[^\n]*\n(.*?)^```", re.S | re.M)


def _text() -> str:
    return PAGE.read_text(encoding="utf-8")


def _section(text: str, start: str, end: str) -> str:
    return text.split(start, 1)[1].split(end, 1)[0]


def _steps(text: str) -> list[tuple[str, str]]:
    """(heading, body) for every `### ` step under an `## Act` heading."""
    steps = []
    for act in re.split(r"^## ", text, flags=re.M)[1:]:
        if not act.startswith("Act "):
            continue
        for chunk in re.split(r"^### ", act, flags=re.M)[1:]:
            heading, _, body = chunk.partition("\n")
            steps.append((heading.strip(), body))
    return steps


def _task_verbs(markdown: str) -> list[str]:
    """Ordered `pyrite task <verb>` in the fenced bash blocks, consecutive
    repeats collapsed (the page's refused second `start` is one step)."""
    verbs: list[str] = []
    for lang, body in FENCE.findall(markdown):
        if lang != "bash":
            continue
        for line in body.splitlines():
            line = line.strip()
            if not line.startswith("pyrite task "):
                continue
            verb = shlex.split(line)[2]
            if not verbs or verbs[-1] != verb:
                verbs.append(verb)
    return verbs


class TestEachStep:
    def test_the_page_has_steps(self):
        assert len(_steps(_text())) >= 20

    def test_each_step_is_one_block_or_one_prompt(self):
        """A step is one copy-pasteable bash block, or one prompt to an agent."""
        wrong = []
        for heading, body in _steps(_text()):
            bash = [b for lang, b in FENCE.findall(body) if lang == "bash"]
            prompts = body.count("**Ask your agent:**")
            if (len(bash), prompts) not in ((1, 0), (0, 1)):
                wrong.append(f"{heading}: {len(bash)} bash block(s), {prompts} prompt(s)")
        assert not wrong, wrong

    def test_each_step_says_what_to_do_if_yours_differs(self):
        missing = [
            heading
            for heading, body in _steps(_text())
            if not re.search(r"(^|[.:)] )If ", FENCE.sub("", body), re.M)
        ]
        assert not missing, missing

    def test_each_agent_step_is_stood_in_for_by_a_seed_or_is_the_loop(self):
        """Everything after an agent step is still checked: a `seed` stands in
        for each one except the loop, which nothing after it depends on."""
        unseeded = [
            heading
            for heading, body in _steps(_text())
            if "**Ask your agent:**" in body
            and "runner: seed " not in body
            and "loop" not in heading
        ]
        assert not unseeded, unseeded


class TestTheHandTickIsTheWorkersTick:
    def test_the_page_runs_the_worker_skills_task_verbs_in_its_order(self):
        """#1666 acceptance 3: the page's hand tick mirrors kb-research-worker."""
        page = _task_verbs(_section(_text(), "## Act 4:", "## Act 5:"))
        worker = _task_verbs(_section(WORKER.read_text(encoding="utf-8"), "## The tick", "## When"))
        assert page == worker

    def test_that_order_is_start_checkpoint_finish_create(self):
        page = _task_verbs(_section(_text(), "## Act 4:", "## Act 5:"))
        assert [v for v in page if v in {"start", "checkpoint", "finish", "create"}] == [
            "start",
            "checkpoint",
            "finish",
            "create",
        ]

    def test_the_tracker_is_a_research_queue(self):
        assert "pyrite init -t research-queue -p cunningham-queue" in _text()

    def test_a_ticket_body_comes_from_a_file(self):
        assert re.search(r"^pyrite task create .*--body-file ", _text(), re.M)


class TestTheShapes:
    """The shapes the 2026-12-02 groom names, counted on the page."""

    def test_install_is_the_readme_tag_line_and_no_editable_clone(self):
        text = _text()
        assert re.search(
            r'^pip install "pyrite\[cli\] @ git\+https://github\.com/pyrite-wiki/pyrite@v',
            text,
            re.M,
        )
        assert "pip install -e" not in text

    def test_the_demo_clone_has_a_marked_place_for_its_pin(self):
        """Swapped for `--branch <tag>` once the demo is tagged (#1670)."""
        text = _text()
        assert "git clone https://github.com/pyrite-wiki/pyrite-kb-demo.git" in text
        assert "--branch <tag>" in text

    def test_the_hand_edit_is_portable_and_restored(self):
        text = _text()
        assert "sed -i" not in text
        assert re.search(r"^echo .*>> pyrite-kb-demo/agile/people/ward-cunningham\.md$", text, re.M)
        assert "git -C pyrite-kb-demo restore agile/people/ward-cunningham.md" in text

    def test_the_marker_word_is_only_in_the_hand_edit(self):
        """The marker is new to the collection, so search finds it only after
        the sync; the fixtures this page seeds do not contain it."""
        fixtures = REPO / "tests" / "fixtures" / "tutorials" / "a-wiki-in-20-minutes"
        for path in fixtures.rglob("*"):
            if path.is_file():
                assert "handnote" not in path.read_text(encoding="utf-8").lower(), path

    def test_two_refusals_each_expect_exit_1(self):
        assert _text().count("<!-- runner: expect-exit 1 -->") == 2

    def test_at_least_three_seeds_stand_in_for_agent_steps(self):
        assert len(re.findall(r"<!-- runner: seed ", _text())) >= 3

    def test_every_index_health_is_scoped_to_the_figure(self):
        """Until #1670 the demo's own KBs are unhealthy; the page shows only
        the figure's health, and the runner checks only the figure's rows."""
        text = _text()
        lines = [ln for ln in text.splitlines() if ln.startswith("pyrite index health")]
        assert lines and all(ln == "pyrite index health -k cunningham" for ln in lines)
        assert "<!-- runner: health-kb cunningham -->" in text

    def test_each_seed_fixture_entry_has_a_public_source(self):
        """Every entry the page seeds is sourced: it carries an http(s) `url`,
        or links to an entry that does."""
        fixtures = REPO / "tests" / "fixtures" / "tutorials" / "a-wiki-in-20-minutes"
        entries = {
            re.search(r"^id: (\S+)$", p.read_text(encoding="utf-8"), re.M).group(1): p.read_text(
                encoding="utf-8"
            )
            for p in fixtures.rglob("*.md")
            if "cunningham-queue" not in p.parts
        }
        assert 10 <= len(entries) <= 20
        sourced = {i for i, text in entries.items() if re.search(r"^url: https?://", text, re.M)}
        unsourced = [
            i
            for i, text in entries.items()
            if i not in sourced and not any(f"[[{s}]]" in text for s in sourced)
        ]
        assert not unsourced, unsourced


# --- The agent half (#1667) -------------------------------------------------

SKILLS = REPO / ".claude" / "skills"
SEED = re.compile(r"<!-- runner: seed (\S+) (\S+) -->")
DEMO_KBS = {"agile", "poppendiecks", "weinberg"}
PAGE_KBS = {"cunningham", "cunningham-queue"}


def _agent_steps() -> list[tuple[str, str, str]]:
    """(heading, prompt, body) for each step with an `Ask your agent` prompt
    that is a real prompt, not the loop step's placeholder."""
    out = []
    for heading, body in _steps(_text()):
        if "**Ask your agent:**" not in body or "Prompt placeholder" in body:
            continue
        texts = [b for lang, b in FENCE.findall(body) if lang == "text"]
        out.append((heading, texts[0], body))
    return out


class TestTheAgentPrompts:
    def test_three_steps_have_a_prompt(self):
        assert len(_agent_steps()) == 3

    def test_every_prompt_forbids_commit_and_push(self):
        weak = [h for h, prompt, _ in _agent_steps() if "Do not commit, do not push" not in prompt]
        assert not weak, weak

    def test_every_prompt_stays_out_of_the_demo(self):
        """No prompt lets the agent write outside the figure's folders."""
        loose = [
            h
            for h, prompt, _ in _agent_steps()
            if "Write only" not in prompt and "Edit only" not in prompt
        ]
        assert not loose, loose

    def test_a_named_skill_exists(self):
        for heading, prompt, _ in _agent_steps():
            for name in re.findall(r"\b(kb-[a-z-]+) skill", prompt):
                assert (SKILLS / name / "SKILL.md").is_file(), (heading, name)

    def test_the_populate_prompt_names_the_first_pass_that_the_skill_has(self):
        prompt = next(p for h, p, _ in _agent_steps() if "kb-lifecycle" in p)
        assert '"First pass"' in prompt
        assert "## First pass" in (SKILLS / "kb-lifecycle" / "SKILL.md").read_text(encoding="utf-8")

    def test_the_tick_prompt_names_the_workers_verbs(self):
        prompt = next(p for h, p, _ in _agent_steps() if "kb-research-worker" in p)
        worker = WORKER.read_text(encoding="utf-8")
        for verb in ("pyrite task start", "pyrite task list"):
            assert verb in prompt and verb in worker

    def test_the_populate_prompt_is_bounded_and_sourced(self):
        prompt = next(p for h, p, _ in _agent_steps() if "kb-lifecycle" in p)
        assert "at most 15 entries" in prompt
        assert "`source` entry for every factual claim" in prompt
        assert '"unverified"' in prompt

    def test_named_kbs_are_the_pages_or_the_demos(self):
        """`-k <name>` and `[[kb:...]]` in a prompt, and the sibling names it
        links into, are KBs the page creates or the demo ships."""
        for heading, prompt, _ in _agent_steps():
            named = set(re.findall(r"-k ([a-z-]+)", prompt)) | set(
                re.findall(r"\[\[([a-z-]+):", prompt)
            )
            assert named <= DEMO_KBS | PAGE_KBS, (heading, named)


class TestTheFixturePathShownIsTheSeededPath:
    """Invariant (#1667 groom): for each agent step, the path a reader without
    an agent is told to copy is the path CI seeds."""

    def test_every_agent_step_shows_the_cp_of_its_seed(self):
        for heading, _, body in _agent_steps():
            seeds = SEED.findall(body)
            assert len(seeds) == 1, heading
            fixture, target = seeds[0]
            assert (REPO / fixture).is_dir(), (heading, fixture)
            shown = [
                line
                for lang, block in FENCE.findall(body)
                if lang == "text"
                for line in block.splitlines()
                if line.startswith("cp ")
            ]
            dest = target if target == "." else f"{target}/"
            assert shown == [f"cp -r pyrite/{fixture}/. {dest}"], (heading, shown)

    def test_the_shown_cp_is_in_a_text_block_so_the_runner_never_runs_it(self):
        for heading, _, body in _agent_steps():
            bash = "\n".join(b for lang, b in FENCE.findall(body) if lang == "bash")
            assert "cp -r pyrite/tests/fixtures" not in bash, heading
