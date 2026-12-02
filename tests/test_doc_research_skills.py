"""The research worker and conductor skills are executable docs (#1665).

The worker's tick is run block by block against a scratch queue and KB; every
`pyrite` command in both skills and in `loop.sh` parses; `loop.sh` stops at its
bounds without starting an agent; and the skills point only at this repository
or at github.com/pyrite-wiki.
"""

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from pyrite.config import KBConfig
from tests.test_doc_kb_lifecycle_skill import (
    _typers_click_exception,
    commands,
    parse_command,
)

REPO = Path(__file__).resolve().parents[1]
SKILLS = REPO / ".claude" / "skills"
WORKER = SKILLS / "kb-research-worker" / "SKILL.md"
CONDUCTOR = SKILLS / "kb-research-conductor" / "SKILL.md"
LOOP = SKILLS / "kb-research-conductor" / "loop.sh"
SURFACE = REPO / "kb" / "designs" / "alpha-supported-surface.md"


def _text(path):
    return path.read_text(encoding="utf-8")


def _section(text, heading):
    """The body of a `## heading` section, up to the next `## ` heading."""
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert match, f"section '## {heading}' not found"
    return match.group(1)


def _shell_command(line):
    """A `pyrite ...` line from loop.sh, cut at its first pipe or redirect."""
    return re.split(r"\s+(?:\||>|2>|&&|\|\|)\s*", line.strip())[0]


def _all_commands():
    found = []
    for path in (WORKER, CONDUCTOR):
        found += [(path, c) for c in commands(_text(path))]
    for line in _text(LOOP).splitlines():
        if line.strip().startswith("pyrite "):
            found.append((LOOP, _shell_command(line)))
    return found


# --- Shape of the files ----------------------------------------------------


def test_skills_exist_with_matching_names():
    for path in (WORKER, CONDUCTOR):
        front = yaml.safe_load(_text(path).split("---")[1])
        assert front["name"] == path.parent.name
        assert front["description"]
        assert len(_text(path).splitlines()) <= 200, f"{path.parent.name} should stay compact"
    assert os.access(LOOP, os.X_OK), "loop.sh must be executable"


def test_every_command_in_both_skills_and_loop_parses():
    errors = []
    found = _all_commands()
    for path, example in found:
        try:
            parse_command(example)
        except _typers_click_exception() as exc:
            errors.append(f"{path.relative_to(REPO)}: {example}: {exc.format_message()}")
    assert len(found) >= 25, f"The extractor found only {len(found)} commands"
    assert any(path == LOOP for path, _ in found), "No pyrite command found in loop.sh"
    assert not errors, "\n".join(errors)


def test_no_step_sorts_by_hand_or_waits_on_old_tickets():
    for path in (WORKER, CONDUCTOR, LOOP):
        text = _text(path)
        for banned in ("#933", "slice 3", "task claim", "sort "):
            assert banned not in text, f"{path.name} mentions {banned!r}"
        assert not re.search(r"\buntil\b", text, re.I), f"{path.name} says 'until'"


# --- The worker's tick, run as written --------------------------------------


def _tick_lines(text):
    """Each command line of each fenced bash block in '## The tick', in order."""
    tick = _section(text, "The tick")
    lines = []
    for block in re.findall(r"```bash\n(.*?)```", tick, re.S):
        lines += [ln for ln in block.splitlines() if ln.strip() and not ln.startswith("#")]
    return lines


def test_the_worker_tick_runs_task_subcommands_in_the_page_order():
    # #1666's hand tick mirrors this order; change both together.
    subcommands = [
        shlex.split(line)[2]
        for line in _tick_lines(_text(WORKER))
        if line.startswith("pyrite task ")
    ]
    assert subcommands == ["list", "start", "checkpoint", "finish", "create", "get"]


@pytest.fixture
def research_world(cli_world, tmp_path):
    """A scratch repository with a research queue, a target KB and a bystander KB."""
    repo = tmp_path / "repo"
    (repo / "kb").mkdir(parents=True)
    (repo / "kb" / "kb.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "kb",
                "types": {
                    "source": {"fields": {"url": {"type": "text"}}},
                    "concept": {
                        "fields": {
                            "research_status": {
                                "type": "select",
                                "options": ["draft", "stub", "verified"],
                            }
                        }
                    },
                },
            }
        )
    )
    (repo / "other").mkdir()
    (repo / "README.md").write_text("Not a KB.\n")
    world = cli_world(
        kbs=[
            KBConfig(name="kb", path=repo / "kb"),
            KBConfig(name="other", path=repo / "other"),
        ]
    )
    result = world.cli("init", "-t", "research-queue", "-p", str(repo / "q"), "--name", "q")
    assert result.exit_code == 0, result.output
    result = world.cli("kb", "add", str(repo / "q"), "--name", "q")
    assert result.exit_code in (0, 1), result.output  # init may already register it
    result = world.cli("create", "-k", "other", "-t", "note", "--title", "Bystander", "-b", "x")
    assert result.exit_code == 0, result.output
    for title, priority in [("Who coined X?", "9"), ("A later question", "2")]:
        result = world.cli(
            "task", "create", title, "-k", "q", "--priority", priority, "--field", "target_kb=kb"
        )
        assert result.exit_code == 0, result.output
    return world, repo


def _snapshot(root, skip):
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not any(p.is_relative_to(s) for s in skip)
    }


def _task(repo, task_id):
    path = next((repo / "q").rglob(f"{task_id}.md"))
    return yaml.safe_load(path.read_text().split("---")[1])


def test_the_worker_tick_as_written_reaches_the_promised_end_state(research_world, tmp_path):
    world, repo = research_world
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    source_body = scratch / "source.md"
    source_body.write_text("The report says X was coined by Y.\n")
    entry_body = scratch / "entry.md"
    entry_body.write_text("X was coined by Y [[example-source]].\n")
    values = {
        "<kb>": "kb",
        "<queue>": "q",
        "<id>": "who-coined-x",
        "<agent>": "w1",
        "<query>": "coined",
        "<source-type>": "source",
        "<source-title>": "Example source",
        "<source-body-file>": str(source_body),
        "<url>": "https://example.org/report",
        "<source-id>": "example-source",
        "<type>": "concept",
        "<title>": "X",
        "<body-file>": str(entry_body),
        "<entry-id>": "x",
        "<finding>": "X was coined by Y, per one source",
        "<confidence>": "0.8",
        "<follow-up-question>": "Who used X first?",
        "<priority>": "5",
    }
    before = _snapshot(repo, skip=[repo / "kb", repo / "q"])
    lines = _tick_lines(_text(WORKER))
    assert len(lines) >= 10
    for line in lines:
        for old, new in values.items():
            line = line.replace(old, new)  # values with spaces sit inside quotes
        assert "<" not in line, f"unfilled placeholder in: {line}"
        args = shlex.split(line)[1:]
        if args[:2] == ["index", "sync"]:
            args.insert(2, "--no-embed")  # no model download in tests
        result = world.cli(*args)
        assert result.exit_code == 0, f"{line}\n{result.output}"
        if args[:2] == ["task", "list"]:
            # Given no id, the worker takes the first row: the highest priority.
            assert '"id": "who-coined-x"' in result.output.split('"id": "a-later-question"')[0]

    task = _task(repo, "who-coined-x")
    assert task["status"] == "done"
    assert "kb:x" in task["evidence"]
    follow_ups = [
        p
        for p in (repo / "q").rglob("*.md")
        if "who-coined-x" in p.read_text() and p.stem != "who-coined-x"
    ]
    assert len(follow_ups) == 1
    follow = yaml.safe_load(follow_ups[0].read_text().split("---")[1])
    assert follow["status"] == "open"
    assert {"target": "who-coined-x", "relation": "follows", "kb": "q"} in follow["links"]
    result = world.cli(
        "index", "sync", "-k", "kb", "--no-embed", "--confirm", "x", "example-source"
    )
    assert result.exit_code == 0, result.output
    # Nothing outside the target KB and the queue changed: not the bystander KB,
    # not the repository's other files.
    assert _snapshot(repo, skip=[repo / "kb", repo / "q"]) == before


# --- Failure shapes: each has a written next step, and the codes are real ----

SHAPES = {
    "lost claim": "exits 1",
    "schema refusal": "SCHEMA_VIOLATION",
    "id collision": "ENTRY_EXISTS",
    "no source": "No source",
    "empty queue": "empty",
}


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_each_failure_shape_has_a_next_step(shape):
    table = _section(_text(WORKER), "When a step fails")
    rows = [r for r in table.splitlines() if r.startswith("|") and SHAPES[shape] in r]
    assert rows, f"no row for {shape}"
    cells = [c.strip() for c in rows[0].strip("|").split("|")]
    assert len(cells) == 2 and cells[1], f"{shape} row has no next step"


def test_no_source_ends_blocked_never_done(research_world):
    world, repo = research_world
    table = _section(_text(WORKER), "When a step fails")
    row = next(r for r in table.splitlines() if "No source" in r)
    assert "never `done`" in row
    example = next(c for c in commands(row) if "--status blocked" in c)
    assert world.cli("task", "start", "who-coined-x", "-k", "q", "-a", "agent:w1").exit_code == 0
    for old, new in {"<id>": "who-coined-x", "<queue>": "q", "<agent>": "w1"}.items():
        example = example.replace(old, new)
    example = re.sub(r'"<[^>]+>"', '"no key-free source found"', example)
    result = world.cli(*shlex.split(example)[1:])
    assert result.exit_code == 0, result.output
    assert _task(repo, "who-coined-x")["status"] == "blocked"


@pytest.mark.control(
    reason="pins the CLI behaviour the worker's failure table relies on; true before the skill"
)
def test_the_codes_the_worker_names_are_what_the_cli_returns(research_world, tmp_path):
    world, _ = research_world
    body = tmp_path / "b.md"
    body.write_text("text\n")
    start = ["task", "start", "who-coined-x", "-k", "q", "-a"]
    assert world.cli(*start, "agent:w1").exit_code == 0
    assert world.cli(*start, "agent:w2").exit_code == 1  # the lost claim the skill names
    create = ["create", "-k", "kb", "-t", "concept", "--title", "X", "--body-file", str(body)]
    refused = world.cli(*create, "-f", "research_status=finished")
    assert refused.exit_code == 1 and "SCHEMA_VIOLATION" in refused.output
    assert world.cli(*create, "-f", "research_status=draft").exit_code == 0
    collision = world.cli(*create, "-f", "research_status=draft")
    assert collision.exit_code == 1 and "ENTRY_EXISTS" in collision.output


# --- Git: the worker never touches it; the conductor stages explicit paths ---


def test_the_worker_never_runs_git():
    text = _text(WORKER)
    for block in re.findall(r"```bash\n(.*?)```", text, re.S):
        assert not re.search(r"^\s*git ", block, re.M), "a worker block runs git"
    never = next(line for line in text.splitlines() if line.startswith("- **Never"))
    for verb in ("git add", "git commit", "git push"):
        assert verb in never


def test_the_conductor_stages_explicit_paths_only():
    # loop.sh grants the agent `Bash(git add:*)` as a permission rule; that is
    # not a command, so it is left out of the scan.
    loop = _text(LOOP).replace("Bash(git add:*)", "")
    adds = re.findall(r"git add[^`\n]*", _text(CONDUCTOR) + loop)
    assert adds, "the conductor must show its git add"
    for add in adds:
        args = add.split()[2:]
        assert args, add
        assert not {"-A", "-u", ".", "--all", "--update"} & set(args), add
        assert all(a.startswith("<") for a in args), f"stage named paths only: {add}"
    assert "git add" not in loop, "loop.sh never stages: the conductor agent does"


# --- loop.sh: bounds enforced before any agent starts -----------------------


def _bounds_from_help():
    out = subprocess.run(
        [str(LOOP), "--help"], capture_output=True, text=True, check=True, timeout=60
    ).stdout
    return dict(re.findall(r"^\s+(--[a-z-]+)\s.*\(default: ([^)]+)\)", out, re.M))


def test_bounds_are_at_the_top_of_the_conductor_and_match_loop_help():
    defaults = _bounds_from_help()
    for flag in ("--ticks", "--workers", "--budget", "--max-minutes", "--stop-file"):
        assert flag in defaults, f"loop.sh --help does not print a default for {flag}"
    text = _text(CONDUCTOR)
    first = text.split("\n## ", 2)[1]
    assert first.startswith("Bounds"), "the bounds must be the conductor's first section"
    for flag, default in defaults.items():
        row = next((r for r in first.splitlines() if f"`{flag}`" in r), None)
        assert row and f"`{default}`" in row, f"Bounds row for {flag} must show `{default}`"


def _run_loop(tmp_path, *args, closes=False):
    calls = tmp_path / "calls.log"
    stub = tmp_path / "stub-agent"
    close = (
        "id=$(pyrite task list -k q --dispatchable --fields id --format json"
        ' | grep -o \'"id": "[^"]*"\' | head -1 | cut -d\'"\' -f4)\n'
        'pyrite task start "$id" -k q -a agent:stub >/dev/null\n'
        'pyrite task finish "$id" -k q --by agent:stub >/dev/null\n'
    )
    stub.write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> '
        + shlex.quote(str(calls))
        + "\n"
        + (close if closes else "")
    )
    stub.chmod(0o755)
    env = {
        **os.environ,
        "AGENT_CMD": str(stub),
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
    }
    result = subprocess.run(
        [str(LOOP), "--queue", "q", "--kb", "kb", *args],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
        timeout=300,
    )
    made = calls.read_text().splitlines() if calls.exists() else []
    return result, made


@pytest.fixture
def empty_queue(cli_world, tmp_path):
    (tmp_path / "kb").mkdir()
    world = cli_world(kbs=[KBConfig(name="kb", path=tmp_path / "kb")])
    assert (
        world.cli(
            "init", "-t", "research-queue", "-p", str(tmp_path / "q"), "--name", "q"
        ).exit_code
        == 0
    )
    world.cli("kb", "add", str(tmp_path / "q"), "--name", "q")
    return world


def _seed(world, n):
    for i in range(n):
        result = world.cli("task", "create", f"Question {i}", "-k", "q", "--field", "target_kb=kb")
        assert result.exit_code == 0, result.output


def test_loop_with_an_empty_queue_starts_no_agent(empty_queue, tmp_path):
    result, calls = _run_loop(tmp_path)
    assert result.returncode == 0, result.stderr
    assert calls == []
    assert "empty" in result.stdout


def test_loop_with_a_stop_file_starts_no_agent(empty_queue, tmp_path):
    _seed(empty_queue, 1)
    (tmp_path / ".research-stop").write_text("")
    result, calls = _run_loop(tmp_path)
    assert result.returncode == 0, result.stderr
    assert calls == []
    assert "stop file" in result.stdout


def test_loop_with_no_time_left_starts_no_agent(empty_queue, tmp_path):
    _seed(empty_queue, 1)
    result, calls = _run_loop(tmp_path, "--max-minutes", "0")
    assert result.returncode == 0, result.stderr
    assert calls == []


def test_loop_passes_budget_and_tools_and_stops_on_a_tick_that_closes_nothing(
    empty_queue, tmp_path
):
    _seed(empty_queue, 2)
    result, calls = _run_loop(tmp_path, "--ticks", "3", "--budget", "0.5")
    assert result.returncode == 0, result.stderr
    assert len(calls) == 1, calls
    assert "--max-budget-usd 0.5" in calls[0]
    assert "--allowedTools" in calls[0]
    assert "kb-research-conductor" in calls[0]
    assert "closed nothing" in result.stdout


def test_loop_stops_at_the_tick_cap(empty_queue, tmp_path):
    _seed(empty_queue, 3)
    result, calls = _run_loop(tmp_path, "--ticks", "2", closes=True)
    assert result.returncode == 0, result.stderr
    assert len(calls) == 2, calls
    assert "tick cap" in result.stdout


@pytest.mark.parametrize("bad", [["--ticks", "x"], ["--workers", "0"], ["--nope"], []])
def test_loop_refuses_bad_arguments_before_starting(tmp_path, bad):
    # [] means --queue and --kb are missing.
    env = {**os.environ, "AGENT_CMD": "false"}
    cmd = [str(LOOP), "--queue", "q", "--kb", "kb", *bad] if bad else [str(LOOP)]
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=tmp_path, env=env, timeout=60)
    assert result.returncode == 2, (result.stdout, result.stderr)


# --- Public material only ----------------------------------------------------

LINK = re.compile(r"\]\(([^)\s]+)\)")
URL = re.compile(r"https?://[^\s)`'\"<>]+")


@pytest.mark.parametrize("path", [WORKER, CONDUCTOR, LOOP], ids=lambda p: p.name)
def test_links_resolve_inside_this_repo_or_under_pyrite_wiki(path):
    text = _text(path)
    bad = []
    for url in URL.findall(text):
        if not url.startswith("https://github.com/pyrite-wiki/"):
            bad.append(url)
    for target in LINK.findall(text):
        if target.startswith(("http://", "https://")):
            continue  # checked above
        local = (path.parent / target.split("#")[0]).resolve()
        if not local.is_relative_to(REPO) or not local.exists():
            bad.append(target)
    for token in re.findall(r"`([^`\s]+)`", text):
        if token.startswith(("/", "~")):
            bad.append(token)
    assert not bad, f"{path.name} points outside this repository: {bad}"


# --- Where the skills are listed ---------------------------------------------


def test_kb_and_kb_lifecycle_link_to_the_research_skills():
    kb = _text(SKILLS / "kb" / "SKILL.md")
    assert "../kb-research-worker/SKILL.md" in kb
    lifecycle = _text(SKILLS / "kb-lifecycle" / "SKILL.md").split("### Related Skills")[1]
    assert "../kb-research-worker/SKILL.md" in lifecycle
    assert "../kb-research-conductor/SKILL.md" in lifecycle
    assert "planned" not in lifecycle


def test_the_supported_surface_lists_every_shipped_skill():
    text = _text(SURFACE)
    section = _section(text, "6. Skills (examples)")
    names = [p.name for p in SKILLS.iterdir() if p.is_dir()]
    names += [
        p.name for p in (REPO / "extensions" / "software-kb" / "skills").iterdir() if p.is_dir()
    ]
    missing = [n for n in names if f"`{n}`" not in section]
    assert not missing, f"skills not classified in alpha-supported-surface: {missing}"
    for name in ("kb-research-worker", "kb-research-conductor"):
        row = next(r for r in section.splitlines() if f"`{name}`" in r)
        assert "experimental" in row
