"""Stub-agent CI smoke and executable how-to checks for the research queue loop (#1668).

Runs `.claude/skills/kb-research-conductor/loop.sh` end-to-end with a stub
conductor/worker (`tests/fixtures/research_loop_stub.py`) driven by the worker
skill's tick blocks and `#1666`'s `cunningham` fixtures, and verifies the
how-to (`docs/research-queue-loop.md`) and tutorial step 11 link.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

import pytest
import yaml

from pyrite.config import KBConfig

REPO = Path(__file__).resolve().parents[1]
LOOP = REPO / ".claude" / "skills" / "kb-research-conductor" / "loop.sh"
STUB = REPO / "tests" / "fixtures" / "research_loop_stub.py"
HOWTO = REPO / "docs" / "research-queue-loop.md"
DOCS_README = REPO / "docs" / "README.md"
TUTORIAL = REPO / "docs" / "tutorials" / "a-wiki-in-20-minutes.md"
SCHEMA_FIXTURE = (
    REPO / "tests" / "fixtures" / "tutorials" / "a-wiki-in-20-minutes" / "schema" / "kb.yaml"
)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.org",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.org",
        },
    ).stdout


def _read_frontmatter(path: Path) -> dict:
    parts = path.read_text(encoding="utf-8").split("---", 2)
    return yaml.safe_load(parts[1]) or {}


@pytest.fixture
def loop_fixture_repo(cli_world, tmp_path):
    """A git repo with a `cunningham` KB (from #1666's schema), a
    `cunningham-queue` research queue seeded with 5 open tickets, and an
    unrelated bystander file that commits must never touch."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "bystander.txt").write_text("untouched\n", encoding="utf-8")

    kb_dir = repo / "cunningham"
    kb_dir.mkdir()
    shutil.copy2(SCHEMA_FIXTURE, kb_dir / "kb.yaml")

    world = cli_world(kbs=[KBConfig(name="cunningham", path=kb_dir)])
    res = world.cli(
        "init",
        "-t",
        "research-queue",
        "-p",
        str(repo / "cunningham-queue"),
        "--name",
        "cunningham-queue",
    )
    assert res.exit_code == 0, res.output
    world.cli("kb", "add", str(repo / "cunningham-queue"), "--name", "cunningham-queue")

    questions = [
        ("Question alpha", "9"),
        ("Question beta", "8"),
        ("Question gamma", "7"),
        ("Question delta", "6"),
        ("Question epsilon", "5"),
    ]
    ticket_ids: list[str] = []
    for title, priority in questions:
        created = world.cli(
            "task",
            "create",
            title,
            "-k",
            "cunningham-queue",
            "--priority",
            priority,
            "--field",
            "target_kb=cunningham",
        )
        assert created.exit_code == 0, created.output
        payload = json.loads(created.stdout)
        ticket_ids.append(payload.get("entry_id") or payload.get("id"))

    _git(repo, "add", "bystander.txt", "cunningham", "cunningham-queue")
    _git(repo, "commit", "-q", "-m", "initial fixture state")
    return world, repo, ticket_ids


def _run_stub_loop(
    repo: Path,
    *args: str,
    extra_env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[dict]]:
    log_path = repo.parent / "stub-runs.jsonl"
    if log_path.exists():
        log_path.unlink()
    env = {
        **os.environ,
        "HF_HUB_OFFLINE": "1",
        "AGENT_CMD": f"{sys.executable} {STUB}",
        "STUB_LOG": str(log_path),
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.org",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.org",
    }
    if extra_env:
        env.update(extra_env)
    result = subprocess.run(
        [str(LOOP), "--queue", "cunningham-queue", "--kb", "cunningham", *args],
        capture_output=True,
        text=True,
        cwd=repo,
        env=env,
        timeout=300,
    )
    records = (
        [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line]
        if log_path.exists()
        else []
    )
    return result, records


# --- Stub-agent CI smoke regimes (#1668) ------------------------------------


@pytest.mark.control(
    reason="end-to-end stub-agent smoke for loop.sh shipped in #1665; pins #1668 tick/worker cap"
)
def test_stub_loop_stops_at_tick_cap_never_works_a_ticket_twice_and_opens_followups(
    loop_fixture_repo,
):
    world, repo, _ticket_ids = loop_fixture_repo
    result, records = _run_stub_loop(repo, "--ticks", "3", "--workers", "2")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "tick cap (3) reached" in result.stdout
    assert len(records) == 3, records

    queue_dir = repo / "cunningham-queue"
    task_files = sorted(queue_dir.rglob("*.md"))
    done_tasks = []
    follow_ups = []
    for path in task_files:
        meta = _read_frontmatter(path)
        if meta.get("type") != "task":
            continue
        transitions = [
            item
            for item in (meta.get("status_change_log") or [])
            if item.get("from") == "in_progress" and item.get("to") == "done"
        ]
        assert len(transitions) <= 1, f"{path.name} worked more than once: {transitions}"
        if meta.get("status") == "done":
            done_tasks.append(meta["id"])
            assert len(transitions) == 1
        elif any(
            isinstance(link, dict) and link.get("relation") == "follows"
            for link in (meta.get("links") or [])
        ):
            follow_ups.append(meta)

    assert len(done_tasks) == 6, (done_tasks, records, result.stdout, result.stderr)
    assert follow_ups, "expected stub workers to open follow-up tickets"
    for follow in follow_ups:
        assert follow["status"] == "open"
        parents = [
            link["target"]
            for link in (follow.get("links") or [])
            if isinstance(link, dict) and link.get("relation") == "follows"
        ]
        assert parents and parents[0] in done_tasks

    # Each tick made one commit touching only cunningham/ and cunningham-queue/.
    commits = _git(repo, "log", "--format=%s").splitlines()
    assert len(commits) == 4, commits  # initial + 3 ticks
    assert (repo / "bystander.txt").read_text(encoding="utf-8") == "untouched\n"
    qa = subprocess.run(
        [
            str(Path(sys.executable).parent / "pyrite"),
            "qa",
            "validate",
            "cunningham",
            "--severity",
            "error",
        ],
        capture_output=True,
        text=True,
        cwd=repo,
        timeout=60,
    )
    assert qa.returncode == 0, (qa.stdout, qa.stderr)


@pytest.mark.control(
    reason="end-to-end stub-agent smoke for loop.sh shipped in #1665; pins #1668 mid-run stop file"
)
def test_stub_loop_stops_after_tick_1_when_stop_file_appears_before_tick_2(loop_fixture_repo):
    _world, repo, _ticket_ids = loop_fixture_repo
    result, records = _run_stub_loop(
        repo,
        "--ticks",
        "3",
        "--workers",
        "2",
        extra_env={"STUB_TOUCH_STOP_AFTER_TICK": "1"},
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert len(records) == 1, records
    assert "stop file" in result.stdout
    assert (repo / ".research-stop").exists()


@pytest.mark.control(
    reason="end-to-end stub-agent smoke for loop.sh shipped in #1665; pins #1668 failing worker"
)
def test_stub_loop_failing_worker_leaves_ticket_in_progress_and_loop_continues(loop_fixture_repo):
    _world, repo, ticket_ids = loop_fixture_repo
    failing_id = ticket_ids[0]
    result, records = _run_stub_loop(
        repo,
        "--ticks",
        "2",
        "--workers",
        "2",
        extra_env={"STUB_FAIL_TICKET": failing_id},
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert len(records) == 2, records
    assert failing_id in result.stdout
    assert "in_progress" in result.stdout

    # Failing ticket stays in_progress and is never dispatched again in tick 2.
    assert failing_id not in records[1]["chosen"]
    failing_path = next((repo / "cunningham-queue").rglob(f"{failing_id}.md"))
    failing_meta = _read_frontmatter(failing_path)
    assert failing_meta["status"] == "in_progress"
    assert len(records[0]["closed"]) == 1
    assert len(records[1]["closed"]) == 2


_STUB_RUNNER_PROBE = """
import importlib.util, json, os, subprocess, sys

spec = importlib.util.spec_from_file_location("stub", sys.argv[1])
stub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stub)

def _no_new_interpreter(*args, **kwargs):
    raise AssertionError(f"the stub started a new interpreter: {args!r}")

subprocess.Popen = _no_new_interpreter
subprocess.run = _no_new_interpreter
forks = []
real_fork = os.fork
def _counting_fork():
    pid = real_fork()
    if pid:
        forks.append(pid)
    return pid
os.fork = _counting_fork

runs = [stub._run_pyrite(["pyrite", "--version"]) for _ in range(2)]
print(json.dumps({
    "codes": [r.returncode for r in runs],
    "stdout": [r.stdout.strip() for r in runs],
    "stderr": [r.stderr for r in runs],
    "forks": len(set(forks)),
    "parent": os.getpid(),
}))
"""


def test_stub_forks_one_fresh_process_per_pyrite_command_without_reimporting():
    """Each stub command runs in its own forked process; none execs a new interpreter.

    A cold `pyrite` process costs about 0.9 CPU-seconds, mostly imports, so
    one exec per command made the 3-tick smoke about 100 CPU-seconds and its
    wall time a function of the shard's load: it crossed the 120 s ceiling on
    CI (#2605). Forking from an interpreter that has imported `pyrite` pays
    the import once; a process per command keeps commands from sharing state,
    as they would not under an agent. Bounded by process count, not a clock
    (#1649). Run in a child interpreter: the pytest worker has threads and
    must not fork.
    """
    probe = subprocess.run(
        [sys.executable, "-c", _STUB_RUNNER_PROBE, str(STUB)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert probe.returncode == 0, (probe.stdout, probe.stderr)
    seen = json.loads(probe.stdout.splitlines()[-1])
    assert seen["codes"] == [0, 0], seen
    assert all(seen["stdout"]), seen
    assert seen["forks"] == 2, seen


def _load_stub():
    import importlib.util

    spec = importlib.util.spec_from_file_location("research_loop_stub", STUB)
    stub = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stub)
    return stub


def test_stub_worker_fails_its_verify_only_on_an_issue_for_its_own_ids():
    """Step 6 of the worker skill: `qa validate` "must show no issue for your
    ids". With two workers in one KB, the other one's write in flight shows as
    a KB-wide `index_out_of_date` (no entry id), and that is not this worker's
    to fail on (#2729). An issue on one of its own ids, or output that is not
    the JSON report, still fails it."""
    stub = _load_stub()
    mine = {"source-for-t", "finding-for-t"}
    kb_wide = json.dumps(
        {
            "issues": [
                {"entry_id": "", "kb_name": "k", "rule": "index_out_of_date", "severity": "error"}
            ],
            "count": 1,
        }
    )
    others = json.dumps(
        {"issues": [{"entry_id": "finding-for-other", "rule": "x", "severity": "error"}]}
    )
    own = json.dumps({"issues": [{"entry_id": "finding-for-t", "rule": "x", "severity": "error"}]})
    assert stub.qa_blocks_worker(kb_wide, mine) is False
    assert stub.qa_blocks_worker(others, mine) is False
    assert stub.qa_blocks_worker(own, mine) is True
    assert stub.qa_blocks_worker("Traceback (most recent call last):", mine) is True
    assert stub.qa_blocks_worker(json.dumps({"error": "boom"}), mine) is True


# --- loop.sh stop-file permission rule fix ----------------------------------


def _record_loop_invocation(tmp_path: Path, *extra_args: str) -> list[str]:
    calls = tmp_path / "calls.log"
    if calls.exists():
        calls.unlink()
    recorder = tmp_path / "recorder"
    recorder.write_text(
        "#!/usr/bin/env bash\n{ printf '%s\\037' \"$@\"; printf '\\n'; } >> "
        + shlex.quote(str(calls))
        + "\n",
        encoding="utf-8",
    )
    recorder.chmod(0o755)
    env = {
        **os.environ,
        "AGENT_CMD": str(recorder),
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
    }
    res = subprocess.run(
        [str(LOOP), "--queue", "cunningham-queue", "--kb", "cunningham", *extra_args],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
        timeout=120,
    )
    assert res.returncode == 0, (res.stdout, res.stderr)
    lines = calls.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    return lines[0].rstrip("\x1f").split("\x1f")


def test_loop_allows_exact_touch_stop_file_and_names_it_in_prompt(loop_fixture_repo, tmp_path):
    _world, _repo, _ids = loop_fixture_repo
    argv = _record_loop_invocation(tmp_path, "--stop-file", "custom.stop")
    allowed = argv[argv.index("--allowedTools") + 1 :]
    touch_rules = [t for t in allowed if t.startswith("Bash(touch")]
    assert touch_rules == ["Bash(touch custom.stop)"]
    assert "Stop file: custom.stop." in argv[0]

    # Unsafe stop-file paths (spaces) must not be added to --allowedTools.
    argv_unsafe = _record_loop_invocation(tmp_path, "--stop-file", "bad stop")
    allowed_unsafe = argv_unsafe[argv_unsafe.index("--allowedTools") + 1 :]
    assert not [t for t in allowed_unsafe if t.startswith("Bash(touch")]


# --- How-to page & tutorial step 11 link (#1668) ----------------------------


def test_howto_states_bounds_before_first_command_and_is_indexed():
    assert HOWTO.is_file(), f"missing {HOWTO}"
    text = HOWTO.read_text(encoding="utf-8")
    first_fence = text.index("```")
    before_first_command = text[:first_fence]
    for required in (
        "--ticks",
        "--workers",
        "--max-budget-usd",
        "--max-minutes",
        "--stop-file",
        "touch",
        "closes nothing",
    ):
        assert required in before_first_command, (
            f"Expected bound {required!r} stated before the first command in {HOWTO.name}"
        )
    assert "cron" in text.lower()
    assert "budget" in text.split("## ", 1)[1].lower()
    assert "PATH=" in text
    assert "flock" in text and "lockf" in text
    assert "pyrite task reset" in text

    readme = DOCS_README.read_text(encoding="utf-8")
    organize = re.search(r"^## Organize work\n(.*?)(?=^## |\Z)", readme, re.M | re.S)
    assert organize and "(research-queue-loop.md)" in organize.group(1)


def test_howto_non_agent_commands_run_on_dev(loop_fixture_repo):
    """Every non-agent command documented in docs/research-queue-loop.md runs on dev."""
    world, repo, _ids = loop_fixture_repo
    text = HOWTO.read_text(encoding="utf-8")
    blocks = re.findall(r"```bash\n(.*?)```", text, re.S)
    assert blocks, "expected fenced bash blocks in docs/research-queue-loop.md"

    ran = 0
    for block in blocks:
        for raw in block.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "loop.sh" in line or line.startswith("watch "):
                continue
            cmd = (
                line.replace("<queue>", "cunningham-queue")
                .replace("<kb>", "cunningham")
                .replace("<stop-file>", ".research-stop")
            )
            parts = shlex.split(cmd)
            if parts[0] == "pyrite":
                res = world.cli(*parts[1:])
                assert res.exit_code == 0, (cmd, res.output)
                ran += 1
            elif parts[0] == "git":
                out = subprocess.run(parts, cwd=repo, capture_output=True, text=True, timeout=60)
                assert out.returncode == 0, (cmd, out.stderr)
                ran += 1
            elif parts[0] in ("touch", "rm"):
                out = subprocess.run(parts, cwd=repo, capture_output=True, text=True, timeout=60)
                assert out.returncode == 0, (cmd, out.stderr)
                ran += 1
    assert ran >= 6, f"expected at least 6 runnable non-agent commands in {HOWTO.name}, ran {ran}"


def test_tutorial_step_11_links_to_howto_without_restating_loop():
    text = TUTORIAL.read_text(encoding="utf-8")
    match = re.search(r"^### 3\. Run it in a loop\n(.*?)(?=^---|\Z)", text, re.M | re.S)
    assert match, "missing Act 5 step 3 ('Run it in a loop') in tutorial"
    step = match.group(1)
    assert "Prompt placeholder" not in step
    assert "#1667" not in step and "#1668" not in step
    assert "../research-queue-loop.md" in step
    assert "--budget" in step
    assert "loop.sh: tick 1 of 3" in step
    assert "127" in step
    assert "separate git repositories" in step
    assert len(step.splitlines()) <= 25, f"step 11 should link, not restate the loop:\n{step}"
