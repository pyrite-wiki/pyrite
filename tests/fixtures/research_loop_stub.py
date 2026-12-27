#!/usr/bin/env python3
"""Stub conductor + worker agent for loop.sh CI smoke tests (#1668).

Invoked by `.claude/skills/kb-research-conductor/loop.sh` via `AGENT_CMD`.
Parses the worker tick commands directly from
`.claude/skills/kb-research-worker/SKILL.md` (`## The tick`) and draws
sourced prose from `#1666`'s `tests/fixtures/tutorials/a-wiki-in-20-minutes/`
fixtures so the stub and the skills cannot drift.

Environment controls for smoke regimes:
- `STUB_LOG`: JSONL file recording every conductor tick and worker outcome.
- `STUB_FAIL_TICKET`: ticket id whose worker claims it (`task start`) and
  exits 1 without finishing, leaving it `in_progress`.
- `STUB_TOUCH_STOP_AFTER_TICK`: tick number after which the conductor creates
  the stop file (simulating a user running `touch .research-stop` mid-run).
- `STUB_STOP_FILE`: override path for the stop file touched above (defaults to
  the stop file named in the conductor prompt, else `.research-stop`).
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import functools
import importlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import traceback

REPO = Path(__file__).resolve().parents[2]
WORKER_SKILL = REPO / ".claude" / "skills" / "kb-research-worker" / "SKILL.md"
TUTORIAL_FIXTURES = REPO / "tests" / "fixtures" / "tutorials" / "a-wiki-in-20-minutes"
SOURCE_FIXTURE = (
    TUTORIAL_FIXTURES / "agent-tick" / "cunningham" / "sources" / "oopsla-87-report-on-c2.md"
)
WRITING_FIXTURE = (
    TUTORIAL_FIXTURES
    / "agent-tick"
    / "cunningham"
    / "writings"
    / "using-pattern-languages-for-object-oriented-programs.md"
)


def _strip_frontmatter(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    parts = text.split("---", 2)
    return parts[2].strip() if len(parts) == 3 else text.strip()


def _worker_tick_lines() -> list[str]:
    """Return every executable command line in `## The tick` of kb-research-worker."""
    text = WORKER_SKILL.read_text(encoding="utf-8")
    match = re.search(r"^## The tick\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not match:
        raise RuntimeError(f"Missing '## The tick' section in {WORKER_SKILL}")
    lines: list[str] = []
    for block in re.findall(r"```bash\n(.*?)```", match.group(1), re.S):
        for raw in block.splitlines():
            line = raw.strip()
            if line and not line.startswith("#"):
                lines.append(line)
    return lines


#: Seconds one forked `pyrite` command may run before SIGALRM ends it.
COMMAND_DEADLINE = 120

#: Modules every stub command imports lazily (measured for #2605): the
#: storage stack and the services the CLI context opens.
_COMMAND_MODULES = (
    "pyrite.storage.database",
    "pyrite.services.kb_service",
    "pyrite.services.kb_registry_service",
    "pyrite.services.task_service",
)


@functools.cache
def _preimport_command_modules() -> None:
    """Import, once, the modules each command would import for itself.

    Imports only: no command code runs here, so a forked child starts as a
    fresh `pyrite` process would after its imports. (Importing `pyrite.cli`
    already discovers the plugins, in the stub as in the real entry point.)
    Each plugin's entry-point module and its `cli` submodule are imported by
    name.
    """
    from importlib.metadata import entry_points

    from pyrite.plugins.registry import PluginRegistry

    names = list(_COMMAND_MODULES)
    for ep in entry_points(group=PluginRegistry.ENTRY_POINT_GROUP):
        package = ep.module.split(".", 1)[0]
        names += [ep.module, f"{package}.cli"]
    for name in names:
        try:
            importlib.import_module(name)
        except ImportError:
            pass  # a module this install lacks is imported by no command either


def _run_pyrite(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run one `pyrite ...` command line in its own process, forked, not exec'd.

    A cold `pyrite` process spends about 0.9 CPU-seconds before and around
    its work, most of it importing. The 3-tick smoke runs about 90 of these
    commands, so its wall time scaled with the CI shard's load and crossed
    the 120 s ceiling (#2605). This stub imports `pyrite.cli` once, then
    forks a child per command that runs the real entry point
    (`pyrite.cli:main`) and exits. Each command still gets a fresh process
    with no state left by the one before, as an agent's shell gives it: one
    in-process attempt shared caches between commands and failed on CI.
    The stub is single-threaded when it forks; the conductor's worker
    threads have been joined by then.
    """
    if not args or args[0] != "pyrite":
        raise ValueError(f"stub runs only pyrite commands, got {args!r}")
    import pyrite.cli

    _preimport_command_modules()
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        sys.stdout.flush()
        sys.stderr.flush()
        pid = os.fork()
        if pid == 0:  # the child: run the command, never return
            code = 1
            try:
                signal.alarm(COMMAND_DEADLINE)
                os.dup2(out.fileno(), 1)
                os.dup2(err.fileno(), 2)
                sys.argv = ["pyrite", *args[1:]]
                pyrite.cli.main()
                code = 0
            except SystemExit as exc:
                if exc.code is None:
                    code = 0
                elif isinstance(exc.code, int):
                    code = exc.code
                else:
                    print(exc.code, file=sys.stderr)
            except BaseException:  # noqa: BLE001 - reported on stderr, exits 1
                traceback.print_exc()
            finally:
                sys.stdout.flush()
                sys.stderr.flush()
                os._exit(code)
        _, wait_status = os.waitpid(pid, 0)
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(
            args,
            os.waitstatus_to_exitcode(wait_status),
            out.read().decode("utf-8", "replace"),
            err.read().decode("utf-8", "replace"),
        )


def qa_blocks_worker(report: str, own_ids: set[str]) -> bool:
    """Whether a non-zero `pyrite qa validate` fails the worker's step 6.

    The worker skill's rule: `qa validate` "must show no issue for your ids".
    Workers run in parallel on one KB, so a KB-wide issue with no entry id
    (`index_out_of_date` while the other worker's `create` is between its
    file and its index row, #2729) is not this worker's. An issue on one of
    its own ids fails it, and so does a reply that is not the JSON report.
    """
    try:
        issues = json.loads(report)["issues"]
    except (ValueError, KeyError, TypeError):
        return True
    return any(isinstance(i, dict) and i.get("entry_id") in own_ids for i in issues)


def run_worker(queue: str, kb: str, ticket_id: str, agent_name: str) -> int:
    """Execute one kb-research-worker tick for `ticket_id`."""
    source_prose = _strip_frontmatter(SOURCE_FIXTURE)
    writing_prose = _strip_frontmatter(WRITING_FIXTURE)

    with tempfile.TemporaryDirectory(prefix=f"stub-{agent_name}-") as scratch:
        scratch_dir = Path(scratch)
        source_body = scratch_dir / "source.md"
        source_body.write_text(f"{source_prose}\n\nTicket: {ticket_id}\n", encoding="utf-8")
        entry_body = scratch_dir / "entry.md"

        source_title = f"Source for {ticket_id}"
        entry_title = f"Finding for {ticket_id}"
        source_id = f"source-for-{ticket_id}"
        entry_id = f"finding-for-{ticket_id}"
        entry_body.write_text(
            f"{writing_prose}\n\nResearch for {ticket_id}; see [[{source_id}]].\n",
            encoding="utf-8",
        )

        values = {
            "<kb>": kb,
            "<queue>": queue,
            "<id>": ticket_id,
            "<agent>": agent_name,
            "<query>": "Cunningham",
            "<source-type>": "source",
            "<source-title>": source_title,
            "<source-body-file>": str(source_body),
            "<url>": "http://c2.com/doc/oopsla87.html",
            "<source-id>": source_id,
            "<type>": "concept",
            "<title>": entry_title,
            "<body-file>": str(entry_body),
            "<entry-id>": entry_id,
            "<finding>": f"Sourced finding for {ticket_id}",
            "<confidence>": "0.8",
            "<follow-up-question>": f"Follow-up question for {ticket_id}",
            "<priority>": "3",
        }

        for template in _worker_tick_lines():
            # Step 2 (Pick): "Given <id>, skip to step 3."
            if template.startswith("pyrite task list "):
                continue

            rendered = template
            for placeholder, replacement in values.items():
                rendered = rendered.replace(placeholder, replacement)
            if "<" in rendered:
                print(f"stub-worker: unfilled placeholder in {rendered}", file=sys.stderr)
                return 2

            argv = shlex.split(rendered)
            if argv[:3] == ["pyrite", "index", "sync"] and "--no-embed" not in argv:
                argv.insert(3, "--no-embed")
            if argv[:2] == ["pyrite", "create"] and "-t" in argv:
                t_idx = argv.index("-t") + 1
                if t_idx < len(argv) and argv[t_idx] == "source":
                    # Satisfy cunningham/kb.yaml required fields on `source`.
                    argv.extend(["-f", "source_type=paper", "-f", "date=2026-12-02"])

            proc = _run_pyrite(argv)
            if (
                proc.returncode != 0
                and argv[:3] == ["pyrite", "qa", "validate"]
                and not qa_blocks_worker(proc.stdout, {values["<source-id>"], values["<entry-id>"]})
            ):
                continue
            if proc.returncode != 0:
                print(
                    f"stub-worker({agent_name}, {ticket_id}): command failed ({proc.returncode}): "
                    f"{' '.join(argv)}\n{proc.stdout}\n{proc.stderr}",
                    file=sys.stderr,
                )
                return proc.returncode

            if argv[:3] == ["pyrite", "task", "start"]:
                if os.environ.get("STUB_FAIL_TICKET") == ticket_id:
                    print(
                        f"stub-worker({agent_name}): simulated failure on {ticket_id} "
                        "after claiming (left in_progress)",
                        file=sys.stderr,
                    )
                    return 1

            if argv[:2] == ["pyrite", "create"]:
                payload = json.loads(proc.stdout)
                created_id = payload.get("entry_id") or payload.get("id")
                if created_id:
                    if "-t" in argv and argv[argv.index("-t") + 1] == "source":
                        values["<source-id>"] = created_id
                        entry_body.write_text(
                            f"{writing_prose}\n\nResearch for {ticket_id}; see [[{created_id}]].\n",
                            encoding="utf-8",
                        )
                    else:
                        values["<entry-id>"] = created_id

    return 0


def _parse_prompt(prompt: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    m_main = re.search(
        r"on queue (\S+) for KB (\S+) with at most (\d+) workers\. This is tick (\d+) of (\d+)\.",
        prompt,
    )
    if not m_main:
        raise ValueError(f"Could not parse loop.sh prompt: {prompt!r}")
    parsed["queue"], parsed["kb"], parsed["workers"], parsed["tick"], parsed["ticks"] = (
        m_main.groups()
    )
    m_git = re.search(
        r"Write the commit message to (\S+), then run exactly: (git -C .+?) ; then: (git -C .+?)(?=\s+(?:Stop file:|Never push))",
        prompt,
    )
    if m_git:
        parsed["msg_file"], parsed["add_cmd"], parsed["commit_cmd"] = m_git.groups()
    m_stop = re.search(r"Stop file: (\S+)\.", prompt)
    if m_stop:
        parsed["stop_file"] = m_stop.group(1)
    return parsed


def _append_log(record: dict[str, object]) -> None:
    log_path = os.environ.get("STUB_LOG")
    if not log_path:
        return
    with Path(log_path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def run_conductor(prompt: str, extra_args: list[str]) -> int:
    info = _parse_prompt(prompt)
    queue = info["queue"]
    kb = info["kb"]
    max_workers = int(info["workers"])
    tick = int(info["tick"])

    listed = _run_pyrite(
        [
            "pyrite",
            "task",
            "list",
            "-k",
            queue,
            "--dispatchable",
            "--fields",
            "id,title,priority",
            "--format",
            "json",
        ]
    )
    if listed.returncode != 0:
        print(
            f"stub-conductor: task list failed ({listed.returncode}): "
            f"{listed.stdout}\n{listed.stderr}",
            file=sys.stderr,
        )
        return listed.returncode

    tasks = json.loads(listed.stdout).get("tasks", [])
    chosen = [t["id"] for t in tasks[:max_workers]]
    if not chosen:
        print("stub-conductor: queue empty")
        return 0

    def _spawn(pair: tuple[int, str]) -> tuple[str, int, str, str]:
        idx, tid = pair
        proc = subprocess.run(
            [
                sys.executable,
                __file__,
                "--worker",
                "--queue",
                queue,
                "--kb",
                kb,
                "--ticket",
                tid,
                "--agent",
                f"w{idx}",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
        return tid, proc.returncode, proc.stdout, proc.stderr

    with ThreadPoolExecutor(max_workers=len(chosen)) as pool:
        outcomes = list(pool.map(_spawn, enumerate(chosen, start=1)))

    closed: list[str] = []
    failed: list[dict[str, object]] = []
    for tid, code, _out, err in outcomes:
        if code == 0:
            closed.append(tid)
        else:
            failed.append({"ticket": tid, "exit_code": code, "stderr": err.strip()})
            print(
                f"stub-conductor: tick {tick}: worker failed on {tid} "
                f"(exit {code}; ticket left in_progress)"
            )

    sync = _run_pyrite(["pyrite", "index", "sync", "-k", kb, "--no-embed"])
    if sync.returncode != 0:
        print(
            f"stub-conductor: index sync failed ({sync.returncode}): {sync.stdout}\n{sync.stderr}",
            file=sys.stderr,
        )
        return sync.returncode

    qa = _run_pyrite(["pyrite", "qa", "validate", kb, "--severity", "error"])
    committed = False
    if qa.returncode == 0 and closed and "add_cmd" in info and "commit_cmd" in info:
        Path(info["msg_file"]).write_text(
            f"research tick {tick}: closed {', '.join(closed)}\n",
            encoding="utf-8",
        )
        add_res = subprocess.run(
            shlex.split(info["add_cmd"]), capture_output=True, text=True, check=False, timeout=60
        )
        if add_res.returncode != 0:
            print(f"stub-conductor: git add failed: {add_res.stderr}", file=sys.stderr)
            return add_res.returncode
        commit_res = subprocess.run(
            shlex.split(info["commit_cmd"]), capture_output=True, text=True, check=False, timeout=60
        )
        if commit_res.returncode != 0:
            print(f"stub-conductor: git commit failed: {commit_res.stderr}", file=sys.stderr)
            return commit_res.returncode
        committed = True

    touch_after = os.environ.get("STUB_TOUCH_STOP_AFTER_TICK")
    if touch_after and int(touch_after) == tick:
        stop_path = Path(
            os.environ.get("STUB_STOP_FILE") or info.get("stop_file") or ".research-stop"
        )
        stop_path.write_text("stopped after tick\n", encoding="utf-8")

    _append_log(
        {
            "tick": tick,
            "chosen": chosen,
            "closed": closed,
            "failed": failed,
            "qa_exit": qa.returncode,
            "committed": committed,
            "extra_args": extra_args,
        }
    )
    print(f"stub-conductor: tick {tick} closed={closed} failed={[f['ticket'] for f in failed]}")
    return 0


def main(argv: list[str]) -> int:
    if argv and argv[0] == "--worker":
        parser = argparse.ArgumentParser()
        parser.add_argument("--worker", action="store_true")
        parser.add_argument("--queue", required=True)
        parser.add_argument("--kb", required=True)
        parser.add_argument("--ticket", required=True)
        parser.add_argument("--agent", required=True)
        ns = parser.parse_args(argv)
        return run_worker(ns.queue, ns.kb, ns.ticket, ns.agent)

    if not argv:
        print("stub-conductor: missing prompt", file=sys.stderr)
        return 2
    return run_conductor(argv[0], argv[1:])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
