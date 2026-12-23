#!/usr/bin/env python3
"""Which tests catch regressions in CI, which flake, which never fail.

    scripts/ci_failure_history.py fetch [--since DATE | --days N]   # incremental
    scripts/ci_failure_history.py table [--top N]   # files by failures caught, markdown
    scripts/ci_failure_history.py slow  [--top N]   # slow files that caught nothing
    scripts/ci_failure_history.py files [--out F]   # {test file: runs it caught one in}
    scripts/ci_failure_history.py json  [--out F]   # per test

`scripts/test-affected` runs the files that catch most first: CI puts the output
of `files` in the coverage map (`coverage_map.py merge --failures`), so both are
refreshed by each push to `dev`. A file that never caught anything is a candidate
to be made faster or moved to a later tier. Nothing here is a reason to stop
running a test in the merge queue.

Read-only (`gh api` GETs). `--cache` (default: under the clone's git directory,
shared by its worktrees) holds one JSON file per run that could hold a failure, plus `runs.json`,
an index of every completed run seen. A rerun lists the window again and fetches
only runs that are new or changed (`updated_at`, `run_attempt`). Cached runs are
kept after GitHub drops their logs and artifacts.

What is read: runs that concluded `failure`, runs that concluded `cancelled`
(a job may have failed before the cancel) and runs with more than one attempt;
every attempt's jobs; only jobs that concluded `failure` and that run pytest
(PYTEST_JOBS). `verify-red` is left out: it runs tests that are meant to fail.
Failing node ids come from the job's junit artifact, else from the `FAILED` /
`ERROR` summary lines of its log. For `experimental`, only the ratchet's `new`
failures count: the rest are already known to be broken. Those come from the
`experimental-result` artifact, else from the report the ratchet prints to the log.

Classification. One failure event is (node id without `[...]`, run). Each
failed job observation of it gets one class, checked in this order:

- `mass`: more than MASS_ONE_CAUSE test cases of that job share one normalised
  failure message, or more than MASS_ANY cases failed in the job, in both cases
  spread over at least MASS_MIN_TESTS distinct tests (so one long parametrised
  test is not `mass`); or the entry is a whole file (collection or import error).
- `flaky`: the same head_sha LATER passed it without a code change:
  (a) a later attempt of the same run passed that job, or ran it and did not
      report that test; or
  (b) a run started later on the same head_sha, with the same event or with a
      full-selection event (merge_group, push), passed every leg of that job
      base and interpreter (`test (3.13, *)`), so a reshuffled shard cannot hide
      the test.
- `regression`: everything else.

The event's class over several jobs is: regression if any job says so, else
flaky, else mass.

Limits. "regression" means "not shown to be flaky or mass", not "proved to be a
bug". A flake that was never retried on the same sha (the author pushed again, or
the pull request was queued again, which makes a new sha) is counted as a catch.
Two `pull_request` runs on one head sha can test different merge commits, so (b)
can call a real failure caused by a moved base `flaky`, or the reverse. A pull
request failure is the author's own bug being caught, which is what a catch is;
but one bug pushed five times counts five times, and a broken `dev` makes every
open branch "catch" it (compare the `branches` column). `push` and `pull_request`
runs, and interpreters, are not otherwise compared.

JSON: `caught` counts regression events of all three events; `queue`
(merge_group) and `dev` (push to dev) are subsets of it, the rest are
pull_request. `flaky` counts flaky events. `last` is the last regression or
flaky date. Mass events are not in the per-test counts.
"""

from __future__ import annotations

import argparse
import gzip
import importlib.util
import io
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVENTS = ("pull_request", "merge_group", "push")
FULL_EVENTS = ("merge_group", "push")
PYTEST_JOBS = (
    "test",
    "pins",
    "postgres",
    "experimental",
    "real-kb-walk",
    "smoke",
    "macos",
    "hugo-oracle",
    "collect",
    "coverage",
)
MASS_ONE_CAUSE = 50
MASS_ANY = 200
MASS_MIN_TESTS = 3
WORKERS = 6
PER_PAGE = 100
_ESCAPE_FLAG = "--allow-escape-sequences"
_ESCAPES = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_0-9=>]"
)
_SUMMARY_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT[\d:.]+Z )?(?P<kind>FAILED|ERROR) "
    r"(?P<file>(?:tests|extensions)/[^\s:\[\]]+\.py)(?P<rest>(?:::[^\s\[:]+)*)(?P<tail>.*)$"
)
_JOB = re.compile(r"^(?P<base>[^(]+?)(?: \((?P<args>.*)\))?$")


# --------------------------------------------------------------------------- pure


def strip_escapes(text: str) -> str:
    return _ESCAPES.sub("", text)


def job_base(name: str) -> str:
    m = _JOB.match(name)
    return m["base"] if m else name


def job_family(name: str) -> str:
    """`test (3.13, 2)` -> `test (3.13)`; `pins (3.13)` stays."""
    m = _JOB.match(name)
    if not m or not m["args"]:
        return name
    return f"{m['base']} ({m['args'].split(',')[0].strip()})"


def artifact_name(job_name: str) -> str | None:
    """The artifact that holds this job's junit report, per ci.yml."""
    m = _JOB.match(job_name)
    base, args = (m["base"], m["args"]) if m else (job_name, None)
    parts = [a.strip() for a in args.split(",")] if args else []
    if base == "test" and parts:
        return "junit-test-" + "-".join(parts)
    if base == "pins" and parts:
        return f"junit-pins-{parts[0]}"
    return {
        "real-kb-walk": "junit-real-kb-walk",
        "smoke": "junit-smoke",
        "experimental": "experimental-result",
    }.get(base)


def collapse(nodeid: str) -> str:
    return nodeid.split("[", 1)[0]


def file_of(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


def signature(message: str) -> str:
    """A failure message with the parts that vary between tests removed."""
    line = (message or "").strip().split("\n", 1)[0]
    line = re.sub(r"'[^']*'|\"[^\"]*\"", "'_'", line)
    line = re.sub(r"(?:/[\w.\-]+)+", "/_", line)
    line = re.sub(r"0x[0-9a-fA-F]+|\d+", "N", line)
    return line[:160]


def junit_nodeid(case: ET.Element) -> str | None:
    name, classname, path = case.get("name", ""), case.get("classname", ""), case.get("file")
    if not classname:  # collection error: `name` is the dotted module
        dotted = path or (name.replace(".", "/") + ".py" if name else "")
        return dotted or None
    if not path:
        parts = classname.split(".")
        for i, part in enumerate(parts):
            if part.startswith("test_"):
                path = "/".join(parts[: i + 1]) + ".py"
                break
        if not path:
            return None
    module = path[: -len(".py")].replace("/", ".")
    classes = classname[len(module) :].strip(".") if classname.startswith(module) else ""
    return "::".join([path, *(classes.split(".") if classes else []), name])


def parse_junit(data: bytes) -> list[list[str]]:
    """[[node id, first line of the message]] for each failed or errored case."""
    out = []
    for case in ET.fromstring(data).iter("testcase"):
        bad = case.find("failure")
        if bad is None:
            bad = case.find("error")
        if bad is None:
            continue
        nodeid = junit_nodeid(case)
        if nodeid:
            message = bad.get("message") or (bad.text or "")
            out.append([nodeid, message.strip().split("\n", 1)[0][:300]])
    return out


def parse_log(text: str) -> list[list[str]]:
    found: dict[str, str] = {}
    for line in strip_escapes(text).splitlines():
        m = _SUMMARY_LINE.match(line)
        if not m:
            continue
        tail = m["tail"]
        param = ""
        if tail.startswith("["):
            end = tail.find("] - ")
            end = end + 1 if end >= 0 else tail.rfind("]") + 1
            param, tail = tail[:end], tail[end:]
        message = tail[3:] if tail.startswith(" - ") else ""
        nodeid = m["file"] + m["rest"] + param
        if not found.get(nodeid):
            found[nodeid] = message[:300]
    return [[n, msg] for n, msg in found.items()]


def parse_experimental(members: dict[str, bytes]) -> list[list[str]] | None:
    raw = members.get("experimental-result.json")
    if raw is None:
        return None
    result = json.loads(raw)
    messages = result.get("messages") or {}
    return [[n, str(messages.get(n, ""))[:300]] for n in result.get("new") or []]


def parse_experimental_log(text: str) -> list[list[str]] | None:
    """The ratchet's "New failures" bullets, which it prints to the log. None if
    the log holds no ratchet report."""
    stamp = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")
    lines = [stamp.sub("", x) for x in strip_escapes(text).splitlines()]
    if not any(x.startswith("## Experimental tests") for x in lines):
        return None
    out, inside = [], False
    for line in lines:
        if line.startswith("### "):
            inside = line.startswith("### New failures")
        elif inside and (m := re.match(r"^- `(.+)`$", line)):
            out.append([m[1], ""])
    return out


def mass_flags(failures: list[list[str]]) -> list[bool]:
    """Per failure of one job: is it part of one broad breakage?"""
    sigs = [signature(m) for _, m in failures]
    cases = Counter(sigs)
    tests: dict[str, set[str]] = defaultdict(set)
    for (n, _), s in zip(failures, sigs, strict=True):
        tests[s].add(collapse(n))
    everything = (
        len(failures) > MASS_ANY and len({collapse(n) for n, _ in failures}) >= MASS_MIN_TESTS
    )
    return [
        everything
        or "::" not in n
        or (bool(s) and cases[s] > MASS_ONE_CAUSE and len(tests[s]) >= MASS_MIN_TESTS)
        for (n, _), s in zip(failures, sigs, strict=True)
    ]


def later_passed(job: dict, nodeid: str, run: dict, same_sha: list[dict]) -> bool:
    """Flaky rules (a) and (b). `same_sha` is every known run of `run`'s sha."""
    for other in run.get("jobs", []):
        if other["name"] != job["name"] or other["attempt"] <= job["attempt"]:
            continue
        if other["conclusion"] == "success":
            return True
        if other.get("failures") and nodeid not in {collapse(n) for n, _ in other["failures"]}:
            return True
    family = job_family(job["name"])
    for other_run in same_sha:
        if other_run["id"] == run["id"] or other_run["created_at"] <= run["created_at"]:
            continue
        if other_run["event"] != run["event"] and other_run["event"] not in FULL_EVENTS:
            continue
        legs = [j for j in other_run.get("jobs", []) if job_family(j["name"]) == family]
        if legs:
            last = max(j["attempt"] for j in legs)
            if all(j["conclusion"] == "success" for j in legs if j["attempt"] == last):
                return True
    return False


def branch_key(run: dict) -> str:
    """One key per pull request in the merge queue, else the head branch."""
    m = re.search(r"/pr-(\d+)-", run.get("head_branch") or "")
    return f"pr-{m[1]}" if m else str(run.get("head_branch"))


def counted_event(run: dict) -> bool:
    if run["event"] == "push":
        return run.get("head_branch") == "dev"
    return run["event"] in EVENTS


def classify(runs: list[dict]) -> dict[tuple[str, int], dict]:
    """(collapsed node id, run id) -> {class, event, date, branch}."""
    by_sha: dict[str, list[dict]] = defaultdict(list)
    for run in runs:
        by_sha[run["head_sha"]].append(run)
    rank = {"mass": 0, "flaky": 1, "regression": 2}
    out: dict[tuple[str, int], dict] = {}
    for run in runs:
        if not counted_event(run):
            continue
        for job in run.get("jobs", []):
            failures = job.get("failures") or []
            for (nodeid, _), is_mass in zip(failures, mass_flags(failures), strict=True):
                key = collapse(nodeid)
                if is_mass:
                    cls = "mass"
                elif later_passed(job, key, run, by_sha[run["head_sha"]]):
                    cls = "flaky"
                else:
                    cls = "regression"
                old = out.get((key, run["id"]))
                if old is None or rank[cls] > rank[old["class"]]:
                    out[(key, run["id"])] = {
                        "class": cls,
                        "event": run["event"],
                        "date": run["created_at"][:10],
                        "branch": branch_key(run),
                    }
    return out


def per_test(events: dict) -> dict[str, dict]:
    tests: dict[str, dict] = {}
    for (nodeid, _run), e in events.items():
        if e["class"] == "mass":
            continue
        t = tests.setdefault(
            nodeid,
            {"file": file_of(nodeid), "caught": 0, "queue": 0, "dev": 0, "flaky": 0, "last": ""},
        )
        if e["class"] == "flaky":
            t["flaky"] += 1
        else:
            t["caught"] += 1
            t["queue"] += e["event"] == "merge_group"
            t["dev"] += e["event"] == "push"
        t["last"] = max(t["last"], e["date"])
    return dict(sorted(tests.items()))


def per_file(events: dict) -> dict[str, dict]:
    files: dict[str, dict] = {}
    for (nodeid, run_id), e in events.items():
        f = files.setdefault(
            file_of(nodeid),
            {
                "pull_request": 0,
                "merge_group": 0,
                "push": 0,
                "flaky": 0,
                "mass": 0,
                "runs": set(),
                "branches": set(),
                "last": "",
            },
        )
        if e["class"] == "regression":
            f[e["event"]] += 1
            f["runs"].add(run_id)
            f["branches"].add(e["branch"])
            f["last"] = max(f["last"], e["date"])
        else:
            f[e["class"]] += 1
    for f in files.values():
        f["caught"] = f["pull_request"] + f["merge_group"] + f["push"]
    return files


def seconds_per_file(durations: dict[str, float]) -> dict[str, float]:
    out: dict[str, float] = defaultdict(float)
    for nodeid, seconds in durations.items():
        out[file_of(nodeid)] += seconds
    return dict(out)


# ----------------------------------------------------------------------------- gh


class ApiError(Exception):
    pass


class Api:
    def __init__(self, repo: str, timeout: float):
        self.repo, self.timeout = repo, timeout
        self._escapes_refused = False

    def raw(self, path: str) -> bytes:
        for attempt in (1, 2, 3):
            flags = [_ESCAPE_FLAG] if self._escapes_refused else []
            try:
                proc = subprocess.run(
                    ["gh", "api", *flags, f"repos/{self.repo}/{path}"],
                    capture_output=True,
                    timeout=self.timeout,
                )
            except subprocess.TimeoutExpired:
                error = f"timed out after {self.timeout:g} s"
            else:
                if proc.returncode == 0:
                    return proc.stdout
                error = proc.stderr.decode(errors="replace").strip()
                if "escape sequences" in error and not flags:
                    self._escapes_refused = True
                    continue
                if "HTTP 404" in error or "HTTP 410" in error:
                    break
            if attempt == 3:
                break
        raise ApiError(f"gh api repos/{self.repo}/{path}: {error}")

    def get(self, path: str) -> dict:
        return json.loads(self.raw(path))

    def pages(self, path: str, key: str) -> list[dict]:
        sep = "&" if "?" in path else "?"
        items: list[dict] = []
        page = 1
        while True:
            body = self.get(f"{path}{sep}per_page={PER_PAGE}&page={page}")
            got = body.get(key) or []
            items += got
            if not got or len(items) >= body.get("total_count", 0):
                return items
            page += 1


def list_runs(api: Api, workflow: str, start: datetime, end: datetime) -> list[dict]:
    """Every completed run created in [start, end]; splits past GitHub's 1000 cap."""
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    path = (
        f"actions/workflows/{workflow}/runs?status=completed"
        f"&created={start.strftime(fmt)}..{end.strftime(fmt)}"
    )
    total = api.get(path + "&per_page=1").get("total_count", 0)
    if total > 1000:
        mid = start + (end - start) / 2
        mid = mid.replace(microsecond=0)
        return list_runs(api, workflow, start, mid) + list_runs(
            api, workflow, mid + timedelta(seconds=1), end
        )
    runs = api.pages(path, "workflow_runs") if total else []
    if len(runs) < total:
        raise ApiError(f"{path}: listed {len(runs)} of {total} runs")
    return runs


def slim_run(run: dict) -> dict:
    keys = (
        "id",
        "event",
        "head_branch",
        "head_sha",
        "conclusion",
        "run_attempt",
        "created_at",
        "updated_at",
    )
    return {k: run.get(k) for k in keys}


def needs_jobs(run: dict) -> bool:
    return run["conclusion"] in ("failure", "cancelled") or (run.get("run_attempt") or 1) > 1


def fetch_failures(api: Api, job: dict, artifacts: list[dict]) -> dict:
    """{failures, source, note} for one failed pytest job."""
    wanted = artifact_name(job["name"])
    base = job_base(job["name"])
    note = []
    matching = [
        a
        for a in artifacts
        if a["name"] == wanted and job["started_at"] <= a["created_at"] <= job["completed_at"]
    ]
    if matching and matching[-1]["expired"]:
        note.append("artifact expired")
    elif matching:
        try:
            blob = api.raw(f"actions/artifacts/{matching[-1]['id']}/zip")
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                members = {n: z.read(n) for n in z.namelist() if n.endswith((".xml", ".json"))}
            failures = None
            if base == "experimental":
                failures = parse_experimental(members)
                if failures is not None:
                    return {"failures": failures, "source": "junit", "note": "ratchet new list"}
            else:
                failures = [
                    f for n, d in members.items() if n.endswith(".xml") for f in parse_junit(d)
                ]
            if failures:
                return {"failures": failures, "source": "junit", "note": ""}
            note.append("junit has no failure")
        except (ApiError, zipfile.BadZipFile, ET.ParseError, ValueError) as exc:
            note.append(f"artifact unreadable: {str(exc)[-120:]}")
    else:
        note.append("no artifact")
    try:
        text = api.raw(f"actions/jobs/{job['id']}/logs").decode(errors="replace")
    except ApiError as exc:
        if "HTTP 404" not in str(exc) and "HTTP 410" not in str(exc):
            raise
        return {"failures": [], "source": "none", "note": "; ".join([*note, "log gone"])}
    failures = parse_log(text)
    if base == "experimental" and (new := parse_experimental_log(text)) is not None:
        messages = dict(failures)
        failures = [[n, messages.get(n, "")] for n, _ in new]
        note.append("ratchet new list")
    if not failures:
        note.append("no FAILED/ERROR line in log")
    return {
        "failures": failures,
        "source": "log" if failures else "none",
        "note": "; ".join(note),
    }


def fetch_run(api: Api, run: dict) -> dict:
    jobs = api.pages(f"actions/runs/{run['id']}/jobs?filter=all", "jobs")
    out, seen, artifacts = [], set(), None
    for job in sorted(jobs, key=lambda j: j.get("run_attempt") or 1):
        record = {
            "id": job["id"],
            "name": job["name"],
            "attempt": job.get("run_attempt") or 1,
            "conclusion": job.get("conclusion"),
            "started_at": job.get("started_at"),
            "completed_at": job.get("completed_at"),
        }
        # "re-run failed jobs" repeats the untouched jobs under the new attempt
        stamp = (job["name"], job.get("started_at"), job.get("completed_at"))
        if record["conclusion"] == "failure" and stamp not in seen:
            record["failed_steps"] = [
                s["name"] for s in job.get("steps") or [] if s.get("conclusion") == "failure"
            ]
            if job_base(job["name"]) in PYTEST_JOBS:
                if artifacts is None:
                    artifacts = sorted(
                        api.pages(f"actions/runs/{run['id']}/artifacts", "artifacts"),
                        key=lambda a: a["created_at"],
                    )
                record.update(fetch_failures(api, record, artifacts))
        seen.add(stamp)
        out.append(record)
    return {**run, "jobs": out}


def write_json(path: Path, data: object) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")))
    tmp.replace(path)


def fetch(api: Api, cache: Path, workflow: str, since: date) -> None:
    (cache / "runs").mkdir(parents=True, exist_ok=True)
    index_path = cache / "runs.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {}
    today = datetime.now(UTC).date()
    days = [since + timedelta(days=i) for i in range((today - since).days + 1)]

    def one_day(day: date) -> list[dict]:
        start = datetime(day.year, day.month, day.day, tzinfo=UTC)
        return list_runs(api, workflow, start, start + timedelta(seconds=86399))

    with ThreadPoolExecutor(WORKERS) as pool:
        for runs in pool.map(one_day, days):
            index.update({str(r["id"]): slim_run(r) for r in runs})
    write_json(index_path, index)

    def stale(run: dict) -> bool:
        path = cache / "runs" / f"{run['id']}.json"
        if not path.exists():
            return True
        old = json.loads(path.read_text())
        return (old["updated_at"], old["run_attempt"]) != (run["updated_at"], run["run_attempt"])

    wanted = [
        r
        for r in index.values()
        if r["created_at"][:10] >= since.isoformat() and needs_jobs(r) and stale(r)
    ]
    print(f"{len(index)} runs indexed; fetching {len(wanted)}", file=sys.stderr)

    def one_run(run: dict) -> None:
        write_json(cache / "runs" / f"{run['id']}.json", fetch_run(api, run))

    with ThreadPoolExecutor(WORKERS) as pool:
        for n, _ in enumerate(pool.map(one_run, wanted), 1):
            if n % 50 == 0:
                print(f"  {n}/{len(wanted)}", file=sys.stderr)


# ------------------------------------------------------------------------- report


def load(cache: Path, since: date) -> list[dict]:
    """Every indexed run in the window, with its jobs where they were fetched."""
    index = json.loads((cache / "runs.json").read_text())
    runs = []
    for run in index.values():
        if run["created_at"][:10] < since.isoformat():
            continue
        path = cache / "runs" / f"{run['id']}.json"
        if path.exists():
            run = json.loads(path.read_text())
        elif run["conclusion"] == "success":
            run = {**run, "jobs": []}
        runs.append(run)
    return sorted(runs, key=lambda r: r["created_at"])


def fill_passing_jobs(api: Api, cache: Path, runs: list[dict]) -> int:
    """Fetch jobs of successful runs that share a sha with a failure (rule b)."""
    failed = {
        r["head_sha"]: r["created_at"]
        for r in runs
        if any(j.get("failures") for j in r.get("jobs", []))
    }
    wanted = [
        r
        for r in runs
        if r["head_sha"] in failed
        and not (cache / "runs" / f"{r['id']}.json").exists()
        and r["conclusion"] == "success"
    ]

    def one(run: dict) -> None:
        bare = {k: v for k, v in run.items() if k != "jobs"}
        write_json(cache / "runs" / f"{run['id']}.json", fetch_run(api, bare))

    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(one, wanted))
    return len(wanted)


def load_surfaces(repo_root: Path) -> dict:
    mods = {}
    for name in ("wide_surface", "pins_surface", "experimental_surface"):
        spec = importlib.util.spec_from_file_location(name, repo_root / "tests" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        mods[name] = mod
    return mods


def tier(path: str, nodeids: list[str], surfaces: dict) -> str:
    out = []
    if surfaces["wide_surface"].is_wide(path):
        out.append("wide")
    ids = nodeids or [path]
    for label, check in (
        ("pins", surfaces["pins_surface"].is_pin),
        ("experimental", surfaces["experimental_surface"].is_experimental),
    ):
        n = sum(1 for i in ids if check(i))
        if n:
            out.append(label if n == len(ids) else f"part-{label}")
    return ",".join(out) or "none"


def table(files: dict, seconds: dict, top: int) -> str:
    def row(name, f, secs):
        return (
            f"| {name} | {f['caught']} | {f['pull_request']} | {f['merge_group']} | {f['push']} "
            f"| {f['n_runs']} | {f['n_branches']} | {f['flaky']} | {f['mass']} "
            f"| {f['last'] or '-'} | {secs} |"
        )

    for f in files.values():
        f["n_runs"], f["n_branches"] = len(f["runs"]), len(f["branches"])
    ranked = sorted(files.items(), key=lambda kv: (-kv[1]["n_runs"], -kv[1]["caught"], kv[0]))
    out = [
        "| file | caught | PR | queue | dev | runs | branches | flaky | mass | last catch "
        "| worker-s |",
        "|---|--:|--:|--:|--:|--:|--:|--:|--:|---|--:|",
    ]
    for name, f in ranked[:top]:
        out.append(row(name, f, f"{seconds[name]:.0f}" if name in seconds else "-"))
    keys = ("caught", "pull_request", "merge_group", "push", "flaky", "mass")
    for label, chosen in ((f"total of the top {top}", ranked[:top]), ("total, all files", ranked)):
        total = {k: sum(f[k] for _, f in chosen) for k in keys}
        total["n_runs"] = len(set().union(*[f["runs"] for _, f in chosen]))
        total["n_branches"] = len(set().union(*[f["branches"] for _, f in chosen]))
        total["last"] = max((f["last"] for _, f in chosen), default="")
        secs = sum(seconds.get(n, 0) for n, _ in chosen)
        out.append(row(f"**{label} ({len(chosen)} files)**", total, f"{secs:.0f}"))
    out.append("")
    out.append(
        "caught = (test, run) regression events, parameters collapsed; PR/queue/dev split them. "
        "runs/branches = distinct runs and branches behind them. flaky/mass are not in caught. "
        "worker-s = sum of per-test seconds in `.test_durations.gz`, which covers the `test` "
        "shards only (`-` = not in it)."
    )
    return "\n".join(out) + "\n"


def slow_table(files, seconds, durations, surfaces, root: Path, top: int) -> str:
    ids = defaultdict(list)
    for nodeid in durations:
        ids[file_of(nodeid)].append(nodeid)
    quiet = [
        (s, name)
        for name, s in seconds.items()
        if not files.get(name, {}).get("caught") and (root / name).is_file()
    ]
    total = sum(seconds.values())
    quiet_total = sum(s for s, _ in quiet)
    out = [
        "| file | worker-s | tier | flaky | mass |",
        "|---|--:|---|--:|--:|",
    ]
    for s, name in sorted(quiet, reverse=True)[:top]:
        f = files.get(name, {})
        out.append(
            f"| {name} | {s:.0f} | {tier(name, ids[name], surfaces)} "
            f"| {f.get('flaky', 0)} | {f.get('mass', 0)} |"
        )
    out.append("")
    out.append(
        f"{len(quiet)} files with no catch in the window hold {quiet_total:.0f} of {total:.0f} "
        f"worker-seconds ({100 * quiet_total / total:.0f}%). Seconds come from "
        "`.test_durations.gz`: the `test` shards only (no pins, experimental, postgres, e2e)."
    )
    return "\n".join(out) + "\n"


def default_cache(root: Path) -> Path:
    common = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return Path(common) / "pyrite-ci-failure-history"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("command", choices=("fetch", "table", "slow", "files", "json"))
    p.add_argument("--repo", default="pyrite-wiki/pyrite")
    p.add_argument("--workflow", default="ci.yml")
    p.add_argument("--since", type=date.fromisoformat)
    p.add_argument("--days", type=int, default=56)
    p.add_argument("--cache", type=Path, help="default: <git common dir>/pyrite-ci-failure-history")
    p.add_argument("--repo-root", type=Path, default=ROOT)
    p.add_argument("--durations", type=Path, help="default: <repo-root>/.test_durations.gz")
    p.add_argument("--top", type=int)
    p.add_argument("--out", type=Path)
    p.add_argument("--timeout", type=float, default=120, help="seconds per gh call")
    args = p.parse_args(argv)
    since = args.since or datetime.now(UTC).date() - timedelta(days=args.days)

    cache = args.cache or default_cache(args.repo_root)

    try:
        if args.command == "fetch":
            api = Api(args.repo, args.timeout)
            fetch(api, cache, args.workflow, since)
            extra = fill_passing_jobs(api, cache, load(cache, since))
            print(f"fetched {extra} passing runs that share a sha with a failure", file=sys.stderr)
            return 0
    except ApiError as exc:
        print(f"ci_failure_history: {exc}", file=sys.stderr)
        return 2

    runs = load(cache, since)
    events = classify(runs)
    if args.command == "files":
        caught = {f: len(e["runs"]) for f, e in sorted(per_file(events).items()) if e["runs"]}
        text = json.dumps(caught, indent=0) + "\n"
        if args.out:
            args.out.write_text(text)
        else:
            print(text, end="")
        return 0
    with gzip.open(args.durations or args.repo_root / ".test_durations.gz") as fh:
        durations = json.load(fh)
    seconds = seconds_per_file(durations)
    if args.command == "table":
        text = table(per_file(events), seconds, args.top or 40)
    elif args.command == "slow":
        text = slow_table(
            per_file(events),
            seconds,
            durations,
            load_surfaces(args.repo_root),
            args.repo_root,
            args.top or 25,
        )
    else:
        data = {
            "generated": datetime.now(UTC).date().isoformat(),
            "window": {
                "since": since.isoformat(),
                "until": max(r["created_at"] for r in runs)[:10],
                "workflow": args.workflow,
                "runs": len(runs),
            },
            "tests": per_test(events),
        }
        text = json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n"
    if args.out:
        args.out.write_text(text)
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
