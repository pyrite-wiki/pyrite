#!/usr/bin/env python3
"""How long CI takes, per job and per step, from the GitHub REST API (#2420).

    scripts/ci_timing.py --event pull_request --limit 30
    scripts/ci_timing.py --branch ci/2420-t1-cheaper-gate --limit 5 --steps --job 'test (3.12, *)'
    scripts/ci_timing.py --run 49505299373 --cache-size --job 'test (3.12, *)'

Reads the latest completed, non-cancelled runs of a workflow (default ci.yml)
through `gh api`, and prints:

- `push->gate <class>`: median and p90 of (gate completed - run created), per
  run class. `backend-3.12` is a run whose `test` matrix ran on 3.12 only (the
  ordinary backend PR); `backend-infra` ran it on more than one interpreter;
  `other` ran no `test` leg (docs, KB). A run with no `gate` job is counted
  and left out of these numbers.
- one row per job, matrix legs grouped (`test (3.12, *)`): queue wait
  (started - created), run time (completed - started) and end time (completed
  - run created), each as median and p90 (nearest rank), in seconds.
- `--steps`: each step's duration, median and p90, for the jobs `--job` matches.
- `--cache-size`: the uv cache a matching job restored, read from the "Cache
  Size:" line setup-uv writes to its log: per run, legs are read until one
  restored a cache, and the legs that restored none are counted.

`--class` keeps one run class, and is applied before `--limit` (`--limit 30 --class
backend-3.12` reads 30 backend runs); `--run ID` (repeatable) reads those runs instead
of listing. Job logs contain terminal escape bytes, which gh 2.103+ refuses to print without
`--allow-escape-sequences` and older gh has no flag for: the flag is sent only once gh
has refused, and the escapes are stripped before a log is parsed. Every `gh` call is
bounded by `--timeout`; a failed or hung call
exits 2 and names the endpoint (a rate limit says so in gh's own message).
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import math
import os
import re
import statistics
import subprocess
import sys
from datetime import datetime

PER_PAGE = 100
_LEG = re.compile(r"^(?P<base>.+ \((?P<py>\d+\.\d+)), \d+\)$")
_CACHE_SIZE = re.compile(r"Cache Size: ~?\d+ MB \((\d+) B\)")
_ESCAPE_FLAG = "--allow-escape-sequences"
# CSI (colours, cursor moves), OSC (titles, links; ended by BEL or ST), then any
# other ESC plus one character.
_ESCAPES = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_0-9=>]"
)


def strip_escapes(text: str) -> str:
    """`text` without terminal escape sequences, so a colour code inside a line
    (setup-uv writes "Cache Size:" amid them) cannot hide it from a regex."""
    return _ESCAPES.sub("", text)


class ApiError(Exception):
    pass


def median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def p90(values: list[float]) -> float | None:
    """The nearest-rank 90th percentile: the ceil(0.9 n)-th smallest value."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[math.ceil(0.9 * len(ordered)) - 1]


def job_group(name: str) -> str:
    """`test (3.12, 2)` -> `test (3.12, *)`; any other name is its own group."""
    m = _LEG.match(name)
    return f"{m['base']}, *)" if m else name


def run_class(jobs: list[dict]) -> str:
    pythons = {
        m["py"] for j in jobs if (m := _LEG.match(j["name"])) and j["name"].startswith("test (")
    }
    if not pythons:
        return "other"
    return "backend-3.12" if pythons == {"3.12"} else "backend-infra"


def _ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _seconds(start: str | None, end: str | None) -> float | None:
    a, b = _ts(start), _ts(end)
    return (b - a).total_seconds() if a and b else None


class Api:
    def __init__(self, repo: str, timeout: float):
        self.repo, self.timeout = repo, timeout
        self._escapes_refused = False

    def _run(self, path: str, flags: list[str]) -> subprocess.CompletedProcess:
        cmd = ["gh", "api", *flags, path]
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            raise ApiError(f"gh api {path}: timed out after {self.timeout:g} s") from None

    def _gh(self, path: str) -> str:
        """One `gh api` GET. gh 2.103+ refuses a response with terminal escape bytes
        (job logs have them) unless `--allow-escape-sequences` is passed; older gh
        has no such flag and prints them. So the flag is sent only after gh said it
        refused, and then on every later call."""
        proc = self._run(path, [_ESCAPE_FLAG] if self._escapes_refused else [])
        if proc.returncode != 0 and "escape sequences" in proc.stderr and not self._escapes_refused:
            self._escapes_refused = True
            proc = self._run(path, [_ESCAPE_FLAG])
        if proc.returncode != 0:
            raise ApiError(f"gh api {path}: {proc.stderr.strip() or f'exit {proc.returncode}'}")
        return proc.stdout

    def get(self, path: str) -> dict:
        return json.loads(self._gh(path))

    def text(self, path: str) -> str:
        return strip_escapes(self._gh(path))

    def iter_pages(self, path: str, key: str):
        """Every item under `key`, page by page, until `total_count` is read.

        Lazy: a caller that stops early fetches no further page. A short page is
        not the end: the server may cap per_page below what was asked.
        """
        sep = "&" if "?" in path else "?"
        seen, page = 0, 1
        while True:
            body = self.get(f"{path}{sep}per_page={PER_PAGE}&page={page}")
            items = body.get(key) or []
            seen += len(items)
            yield from items
            if not items or seen >= body.get("total_count", 0):
                return
            page += 1

    def pages(self, path: str, key: str) -> list[dict]:
        return list(self.iter_pages(path, key))

    def runs(self, workflow: str, event: str | None, branch: str | None):
        """Completed, non-cancelled runs of `workflow`, newest first (lazy)."""
        query = ["status=completed"]
        if event:
            query.append(f"event={event}")
        if branch:
            query.append(f"branch={branch}")
        path = f"repos/{self.repo}/actions/workflows/{workflow}/runs?{'&'.join(query)}"
        return (r for r in self.iter_pages(path, "workflow_runs") if _counted(r))

    def run(self, run_id: int) -> dict:
        return self.get(f"repos/{self.repo}/actions/runs/{run_id}")

    def jobs(self, run_id: int) -> list[dict]:
        return self.pages(f"repos/{self.repo}/actions/runs/{run_id}/jobs", "jobs")

    def cache_size(self, job_id: int) -> int | None:
        m = _CACHE_SIZE.search(self.text(f"repos/{self.repo}/actions/jobs/{job_id}/logs"))
        return int(m.group(1)) if m else None


def _counted(run: dict) -> bool:
    return run.get("status") == "completed" and run.get("conclusion") != "cancelled"


def _fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f}"


def report(runs: list[tuple[dict, list[dict]]], args, api: Api) -> list[str]:
    out = []
    no_gate = 0
    gate_by_class: dict[str, list[float]] = {}
    for run, jobs in runs:
        gate = next((j for j in jobs if j["name"] == "gate"), None)
        end = _seconds(run["created_at"], gate.get("completed_at")) if gate else None
        if end is None:
            no_gate += 1
            continue
        gate_by_class.setdefault(run_class(jobs), []).append(end)
    out.append(f"{len(runs)} runs ({no_gate} without a gate job)")
    for cls in ("backend-3.12", "backend-infra", "other"):
        if cls in gate_by_class:
            v = gate_by_class[cls]
            out.append(f"push->gate {cls}: n={len(v)} median={_fmt(median(v))} p90={_fmt(p90(v))}")

    groups: dict[str, dict[str, list[float]]] = {}
    steps: dict[tuple[str, str], list[float]] = {}
    for run, jobs in runs:
        for job in jobs:
            if job.get("conclusion") in ("skipped", None) or not job.get("started_at"):
                continue
            g = groups.setdefault(job_group(job["name"]), {"queue": [], "run": [], "end": []})
            for key, a, b in (
                ("queue", job.get("created_at"), job.get("started_at")),
                ("run", job.get("started_at"), job.get("completed_at")),
                ("end", run["created_at"], job.get("completed_at")),
            ):
                if (s := _seconds(a, b)) is not None:
                    g[key].append(s)
            if args.steps and _matches(job, args.job):
                for step in job.get("steps") or []:
                    if (
                        s := _seconds(step.get("started_at"), step.get("completed_at"))
                    ) is not None:
                        steps.setdefault((job_group(job["name"]), step["name"]), []).append(s)

    width = max([len(n) for n in groups] + [24])
    out.append("")
    out.append(
        f"{'job':<{width}} {'n':>4} {'queue':>6} {'p90':>6} {'run':>6} {'p90':>6} {'end':>6} {'p90':>6}"
    )
    for name in sorted(groups, key=lambda n: median(groups[n]["end"]) or 0):
        g = groups[name]
        cells = [median(g["queue"]), p90(g["queue"]), median(g["run"]), p90(g["run"])]
        cells += [median(g["end"]), p90(g["end"])]
        out.append(
            f"{name:<{width}} {len(g['run']):>4} " + " ".join(f"{_fmt(c):>6}" for c in cells)
        )

    if args.steps:
        out.append("")
        out.append("== steps (seconds: n, median, p90) ==")
        for (job, step), v in steps.items():
            out.append(f"{job} | {step:<40} {len(v):>4} {_fmt(median(v)):>6} {_fmt(p90(v)):>6}")

    if args.cache_size:
        # Per run, read matching legs until one restored a cache: legs of one run
        # share a key, yet one can miss it (seen on #2451); a miss is counted,
        # not read as "no data".
        sizes, misses = [], 0
        for _run, jobs in runs:
            for job in (j for j in jobs if _matches(j, args.job) and j.get("started_at")):
                size = api.cache_size(job["id"])
                if size is not None:
                    sizes.append(size / 1_048_576)
                    break
                misses += 1
        out.append("")
        out.append(
            f"uv cache restored: n={len(sizes)} median={_fmt(median(sizes))} MB "
            f"p90={_fmt(p90(sizes))} MB; {misses} legs restored none "
            f"(jobs matching {args.job!r})"
        )
    return out


def _matches(job: dict, pattern: str) -> bool:
    return fnmatch.fnmatchcase(job["name"], pattern) or fnmatch.fnmatchcase(
        job_group(job["name"]), pattern
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--repo", default=os.environ.get("GH_REPO", "pyrite-wiki/pyrite"))
    p.add_argument("--workflow", default="ci.yml")
    p.add_argument("--event", default=None, help="pull_request, merge_group, push ...")
    p.add_argument("--branch", default=None)
    p.add_argument("--limit", type=int, default=30, help="completed, non-cancelled runs to read")
    p.add_argument(
        "--run", type=int, action="append", default=[], help="read this run (repeatable)"
    )
    p.add_argument("--class", dest="cls", choices=("backend-3.12", "backend-infra", "other"))
    p.add_argument("--steps", action="store_true", help="per-step durations for --job")
    p.add_argument("--cache-size", action="store_true", help="uv cache size from --job's log")
    p.add_argument("--job", default="test (*", help="job name or group glob (default: 'test (*')")
    p.add_argument("--timeout", type=float, default=60, help="seconds per gh call")
    args = p.parse_args(argv)

    api = Api(args.repo, args.timeout)
    try:
        runs = []
        if args.run:
            candidates = (api.run(r) for r in args.run)
        else:
            candidates = api.runs(args.workflow, args.event, args.branch)
        for r in candidates:
            if not _counted(r):
                continue
            jobs = api.jobs(r["id"])
            # --class first, then --limit: `--limit 30 --class backend-3.12` is 30
            # backend runs, however many other runs sit between them.
            if args.cls and run_class(jobs) != args.cls:
                continue
            runs.append((r, jobs))
            if not args.run and len(runs) >= args.limit:
                break
        print("\n".join(report(runs, args, api)))
    except ApiError as exc:
        print(f"ci_timing: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
