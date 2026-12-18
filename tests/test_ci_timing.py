"""scripts/ci_timing.py: how long CI takes, per job and per step (#2420 T1).

The script reads the GitHub Actions REST API through `gh api` and prints, for
recent completed runs of a workflow: each job's queue wait, run time and end
time (from run creation) as median and p90, each step's median duration, the
push-to-`gate` time per run class, and the uv cache size a job restored. It is
the measurement #2420's groom asks every theme to report.

The API is replaced here by a fake `gh` that serves fixed JSON, so the expected
numbers are worked out by hand from the fixtures below, never by the script's
own arithmetic.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "ci_timing.py"


@pytest.fixture(scope="module")
def ct():
    spec = importlib.util.spec_from_file_location("ci_timing", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["ci_timing"] = module
    spec.loader.exec_module(module)
    return module


def _t(seconds: int) -> str:
    """An ISO timestamp `seconds` after 2026-12-14T10:00:00Z."""
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"2026-12-14T{10 + h:02d}:{m:02d}:{s:02d}Z"


def _job(name, created, started, completed, steps=(), conclusion="success", job_id=1):
    return {
        "id": job_id,
        "name": name,
        "created_at": _t(created),
        "started_at": _t(started),
        "completed_at": _t(completed),
        "status": "completed",
        "conclusion": conclusion,
        "steps": [
            {
                "name": n,
                "status": "completed",
                "conclusion": "success",
                "started_at": _t(a),
                "completed_at": _t(b),
            }
            for n, a, b in steps
        ],
    }


def _run(run_id, conclusion="success", status="completed"):
    return {
        "id": run_id,
        "created_at": _t(0),
        "status": status,
        "conclusion": conclusion,
        "head_branch": f"b{run_id}",
        "event": "pull_request",
    }


# Three backend runs on 3.12 only, one infra run (3.11 and 3.12), one docs-only
# run, one cancelled run and one run whose gate never ran.
RUNS = [
    _run(1),
    _run(2),
    _run(3),
    _run(4),
    _run(5),
    _run(6, conclusion="cancelled"),
    _run(7, conclusion="failure"),
]


def _backend_jobs(run: int, gate_end: int, shard_queue: int, setup_uv: int) -> list[dict]:
    b = run * 100  # job ids unique across runs, as on GitHub
    jobs = [
        _job("lint", 0, 3, 13, job_id=b + 10),
        _job(
            "test (3.12, 1)",
            13,
            13 + shard_queue,
            600,
            steps=[("Set up uv", 20, 20 + setup_uv), ("Run tests", 70, 590)],
            job_id=b + 11,
        ),
        _job("test (3.12, 2)", 13, 13 + shard_queue, 580, job_id=b + 12),
        _job("verify-red", 13, 20, 120, job_id=b + 13),
    ]
    if gate_end is not None:
        jobs.append(_job("gate", gate_end - 4, gate_end - 3, gate_end, job_id=b + 14))
    return jobs


JOBS = {
    # gate ends at 700, 800 and 900 s: median 800, p90 (nearest rank) 900.
    # shard queue waits: 5, 7, 9 (two legs each): median 7, p90 9.
    # "Set up uv" on shard 1: 40, 50, 60 s: median 50.
    1: _backend_jobs(1, 700, 5, 40),
    2: _backend_jobs(2, 800, 7, 50),
    3: _backend_jobs(3, 900, 9, 60),
    # Infra: two interpreters. Its gate (1500 s) must not enter the backend median.
    4: [
        _job("test (3.11, 1)", 13, 20, 1400, job_id=40),
        _job("test (3.12, 1)", 13, 20, 1400, job_id=41),
        _job("gate", 1496, 1497, 1500, job_id=42),
    ],
    # Docs only: no test job at all.
    5: [_job("kb", 0, 5, 60, job_id=50), _job("gate", 70, 71, 75, job_id=51)],
    # Cancelled: never counted, so its 9999 s gate must not appear anywhere.
    6: [_job("test (3.12, 1)", 13, 20, 9990, job_id=60), _job("gate", 9995, 9996, 9999, job_id=61)],
    # A backend run with no gate job (the workflow died before it).
    7: [_job("test (3.12, 1)", 13, 20, 400, conclusion="failure", job_id=70)],
}

# A real job log, as setup-uv and pytest write it: ANSI colour codes, even inside
# the line the script parses ("Cache Size: ..."), and an OSC title sequence.
ESC = "\x1b"
LOG = (
    f"2026-12-15T09:28:58.4Z {ESC}[36;1mTrying to restore cache{ESC}[0m from key: k\n"
    f"2026-12-15T09:29:25.1Z {ESC}[1mCache Size: {ESC}[32m~2781 MB{ESC}[0m (2916160790 B)\n"
    f"2026-12-15T09:29:30.0Z {ESC}]0;uv{chr(7)}{ESC}[2K{ESC}[1GCache restored successfully\n"
)
ESCAPE_REFUSAL = (
    "the response contains terminal escape sequences; "
    "pass --allow-escape-sequences to output it anyway"
)
FLAG = "--allow-escape-sequences"


class FakeGh:
    """Serves the fixtures as `gh api` would, page by page.

    `version` is which gh the contributor runs:
    - "new" (gh 2.103+): refuses a response that contains terminal escape bytes
      (exit 1, empty stdout) unless `--allow-escape-sequences` is passed;
    - "old": has no such flag (passing it is an unknown-flag error, exit 1) and
      prints the bytes as they are.
    Job logs carry escape bytes, as real ones do; JSON bodies escape them.
    """

    def __init__(
        self, runs=RUNS, jobs=JOBS, per_page_cap=None, fail=None, logs=None, version="new"
    ):
        self.runs, self.jobs, self.cap, self.fail = runs, jobs, per_page_cap, fail
        self.logs = logs or {}
        self.version = version
        self.calls: list[str] = []
        self.flagged: list[str] = []  # the paths a call passed the flag for

    def __call__(self, cmd, **kwargs):
        assert cmd[:2] == ["gh", "api"], cmd
        assert kwargs.get("timeout"), "every gh call must be bounded by a timeout"
        path, flags = cmd[-1], cmd[2:-1]
        assert set(flags) <= {FLAG}, f"unexpected gh flags {flags}"
        self.calls.append(path)
        if FLAG in flags:
            self.flagged.append(path)
            if self.version == "old":
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr=f"unknown flag: {FLAG}"
                )
        if self.fail == "timeout":
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        if self.fail == "rate":
            return subprocess.CompletedProcess(
                cmd, 1, stdout="", stderr="gh: API rate limit exceeded (HTTP 403)"
            )
        page = int(_query(path).get("page", "1"))
        per_page = int(_query(path).get("per_page", "30"))
        if self.cap:
            per_page = min(per_page, self.cap)
        if "/logs" in path:
            out = self.logs.get(int(path.split("/jobs/")[1].split("/")[0]), LOG)
        elif path.split("?")[0].endswith("/runs"):
            chunk = self.runs[(page - 1) * per_page : page * per_page]
            out = json.dumps({"total_count": len(self.runs), "workflow_runs": chunk})
        elif "/jobs" not in path:
            run_id = int(path.split("?")[0].rsplit("/", 1)[1])
            out = json.dumps(next(r for r in self.runs if r["id"] == run_id))
        else:
            run_id = int(path.split("/runs/")[1].split("/")[0])
            jobs = self.jobs[run_id]
            chunk = jobs[(page - 1) * per_page : page * per_page]
            out = json.dumps({"total_count": len(jobs), "jobs": chunk})
        if self.version == "new" and ESC in out and FLAG not in flags:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=ESCAPE_REFUSAL)
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")


def _query(path: str) -> dict[str, str]:
    if "?" not in path:
        return {}
    return dict(p.split("=", 1) for p in path.split("?", 1)[1].split("&"))


def _main(ct, monkeypatch, capsys, fake, *args):
    monkeypatch.setattr(ct.subprocess, "run", fake)
    code = ct.main(["--repo", "o/r", *args])
    return code, capsys.readouterr()


class TestStatistics:
    def test_median_and_nearest_rank_p90(self, ct):
        assert ct.median([3, 1, 2]) == 2
        assert ct.median([1, 2, 3, 4]) == 2.5
        assert ct.p90(list(range(1, 11))) == 9  # ceil(0.9 * 10) = 9th value
        assert ct.p90([5]) == 5
        assert ct.p90([1, 2, 3]) == 3  # ceil(2.7) = 3rd value

    def test_no_values_is_no_number(self, ct):
        assert ct.median([]) is None
        assert ct.p90([]) is None


class TestRunClass:
    def test_backend_312_only_infra_and_other(self, ct):
        assert ct.run_class(JOBS[1]) == "backend-3.12"
        assert ct.run_class(JOBS[4]) == "backend-infra"
        assert ct.run_class(JOBS[5]) == "other"

    def test_matrix_legs_group_under_one_name(self, ct):
        assert ct.job_group("test (3.12, 2)") == "test (3.12, *)"
        assert ct.job_group("pins (3.12)") == "pins (3.12)"
        assert ct.job_group("gate") == "gate"


class TestTheReport:
    def test_push_to_gate_is_per_class_and_skips_cancelled_runs(self, ct, monkeypatch, capsys):
        code, out = _main(ct, monkeypatch, capsys, FakeGh(), "--limit", "10")
        assert code == 0, out.err
        lines = out.out.splitlines()
        backend = next(ln for ln in lines if ln.startswith("push->gate backend-3.12"))
        # runs 1-3: 700, 800, 900 s. Run 7 has no gate; run 6 is cancelled.
        assert "n=3" in backend and "median=800" in backend and "p90=900" in backend, backend
        infra = next(ln for ln in lines if ln.startswith("push->gate backend-infra"))
        assert "n=1" in infra and "median=1500" in infra, infra
        assert "9999" not in out.out, "a cancelled run was counted"
        assert "6 runs (1 without a gate job)" in out.out, out.out

    def test_per_job_queue_run_and_end(self, ct, monkeypatch, capsys):
        _, out = _main(
            ct, monkeypatch, capsys, FakeGh(), "--limit", "10", "--class", "backend-3.12"
        )
        row = next(ln for ln in out.out.splitlines() if ln.startswith("test (3.12, *)"))
        # Six legs (two per run in runs 1-3, plus run 7's one leg, queue 7 s).
        # queue: 5,5,7,7,9,9,7 -> median 7, p90 9.
        # run: leg 1 = 600 - (13 + q), leg 2 = 580 - (13 + q); run 7: 400 - 20 = 380.
        #   = 582,562,580,560,578,558,380; sorted 380,558,560,562,578,580,582
        #   -> median 562, p90 (7th of 7) 582.
        # end (from run creation): 600,580 x3 and 400 -> median 580, p90 600.
        # Columns: n, queue median, queue p90, run median, run p90, end median, end p90.
        cells = row.split()
        assert cells[-7:] == ["7", "7", "9", "562", "582", "580", "600"], row
        verify = next(ln for ln in out.out.splitlines() if ln.startswith("verify-red"))
        assert verify.split()[-2:] == ["120", "120"], verify  # it ends 120 s after creation

    def test_step_medians(self, ct, monkeypatch, capsys):
        _, out = _main(
            ct,
            monkeypatch,
            capsys,
            FakeGh(),
            "--limit",
            "10",
            "--class",
            "backend-3.12",
            "--steps",
            "--job",
            "test (3.12, *)",
        )
        step = next(ln for ln in out.out.splitlines() if "Set up uv" in ln)
        assert step.split()[-3:] == ["3", "50", "60"], step  # n, median, p90 of 40/50/60
        assert "lint" not in out.out.split("steps")[-1], "--job filters the step table"

    def test_cache_size_is_read_from_the_job_log(self, ct, monkeypatch, capsys):
        fake = FakeGh()
        _, out = _main(
            ct,
            monkeypatch,
            capsys,
            fake,
            "--limit",
            "10",
            "--class",
            "backend-3.12",
            "--cache-size",
            "--job",
            "test (3.12, *)",
        )
        assert "uv cache restored: n=4 median=2781 MB" in out.out, out.out
        # One log per run, from the first matching job, not one per leg.
        assert len({c for c in fake.calls if "/logs" in c}) == 4  # distinct logs, retry aside
        assert "0 legs restored none" in out.out, out.out

    def test_a_leg_that_missed_the_cache_is_counted_not_measured(self, ct, monkeypatch, capsys):
        # On #2451 one shard hit the cache and its sibling missed it in the same run;
        # reading only the first leg reported "no data" for the run.
        miss = (
            "Trying to restore cache from GitHub Actions cache with key: k\n"
            "No GitHub Actions cache found for key: k\n"
        )
        fake = FakeGh(logs={111: miss})  # run 1's first test leg missed
        _, out = _main(
            ct,
            monkeypatch,
            capsys,
            fake,
            "--limit",
            "10",
            "--class",
            "backend-3.12",
            "--cache-size",
            "--job",
            "test (3.12, *)",
        )
        # Run 1 reads its second leg (job 12) as well; runs 2, 3 and 7 stop at the first.
        assert "uv cache restored: n=4 median=2781 MB" in out.out, out.out
        assert "1 legs restored none" in out.out, out.out
        assert len({c for c in fake.calls if "/logs" in c}) == 5

    def test_cache_size_survives_escape_bytes_inside_the_line(self, ct, monkeypatch, capsys):
        # Same size on gh 2.103+ (which refuses the log without the flag) and on a
        # gh that has no such flag, and the colour codes inside "Cache Size:" do
        # not hide it from the parser.
        sizes = {}
        for version in ("new", "old"):
            fake = FakeGh(version=version)
            code, out = _main(
                ct,
                monkeypatch,
                capsys,
                fake,
                "--run",
                "1",
                "--cache-size",
                "--job",
                "test (3.12, *)",
            )
            assert code == 0, (version, out.err)
            sizes[version] = next(ln for ln in out.out.splitlines() if "uv cache" in ln)
            assert "n=1 median=2781 MB" in sizes[version], (version, out.out)
        assert sizes["new"] == sizes["old"]

    def test_the_flag_is_sent_only_after_gh_refuses(self, ct, monkeypatch, capsys):
        # An old gh would fail on the flag, so it must never be sent first.
        old = FakeGh(version="old")
        _main(ct, monkeypatch, capsys, old, "--run", "1", "--cache-size", "--job", "test (3.12, *)")
        assert old.flagged == [], old.flagged
        new = FakeGh(version="new")
        _main(ct, monkeypatch, capsys, new, "--run", "1", "--cache-size", "--job", "test (3.12, *)")
        assert [p for p in new.flagged if "/logs" not in p] == [], "only the log needs the flag"
        assert any("/logs" in p for p in new.flagged), new.calls

    @pytest.mark.control(reason="a refused log was already exit 2 before the retry existed")
    def test_a_gh_that_refuses_the_flag_too_is_a_clear_error(self, ct, monkeypatch, capsys):
        # A gh that refuses escape bytes and also rejects the flag cannot read the log:
        # exit 2, naming the endpoint, not a traceback.
        class Stuck(FakeGh):
            def __call__(self, cmd, **kwargs):
                if "/logs" in cmd[-1]:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=ESCAPE_REFUSAL)
                return super().__call__(cmd, **kwargs)

        code, out = _main(
            ct,
            monkeypatch,
            capsys,
            Stuck(),
            "--run",
            "1",
            "--cache-size",
            "--job",
            "test (3.12, *)",
        )
        assert code == 2 and "/logs" in out.err, out.err

    def test_strip_escapes_removes_csi_osc_and_lone_escapes(self, ct):
        assert ct.strip_escapes(LOG).count(ESC) == 0
        assert ct.strip_escapes(f"a{ESC}[31;1mb{ESC}[0mc") == "abc"
        assert ct.strip_escapes(f"a{ESC}]0;title{chr(7)}b") == "ab"
        assert ct.strip_escapes(f"a{ESC}]8;;http://x{ESC}\\b") == "ab"
        assert ct.strip_escapes(f"a{ESC}7b") == "ab"
        assert ct.strip_escapes("plain\ttext\n") == "plain\ttext\n"

    def test_limit_counts_runs_that_are_not_cancelled(self, ct, monkeypatch, capsys):
        _, out = _main(ct, monkeypatch, capsys, FakeGh(), "--limit", "2")
        assert "2 runs" in out.out
        assert "median=750" in out.out  # runs 1 and 2: 700 and 800

    def test_class_is_applied_before_limit(self, ct, monkeypatch, capsys):
        # Listed newest first: infra, backend, docs, backend, backend. `--limit 2
        # --class backend-3.12` is the two latest backend runs (ids 1 and 2, gates
        # 700 and 800 s), not the backend runs among the two latest.
        runs = [_run(4), _run(1), _run(5), _run(2), _run(3)]
        code, out = _main(
            ct,
            monkeypatch,
            capsys,
            FakeGh(runs=runs),
            "--limit",
            "2",
            "--class",
            "backend-3.12",
        )
        assert code == 0, out.err
        assert "2 runs (0 without a gate job)" in out.out, out.out
        assert "n=2 median=750 p90=800" in out.out, out.out

    def test_run_ids_select_runs_directly(self, ct, monkeypatch, capsys):
        fake = FakeGh()
        _, out = _main(ct, monkeypatch, capsys, fake, "--run", "3", "--run", "1")
        assert "2 runs" in out.out and "median=800" in out.out  # 700 and 900
        assert not any(c.split("?")[0].endswith("/runs") for c in fake.calls)


class TestTheApi:
    def test_pages_until_every_item_is_read(self, ct, monkeypatch, capsys):
        # The server caps pages at 2 items whatever per_page asked for, so a
        # short page is not the end: 7 runs take 4 pages and nothing is lost.
        fake = FakeGh(per_page_cap=2)
        code, out = _main(ct, monkeypatch, capsys, fake, "--limit", "10")
        assert code == 0
        assert "6 runs" in out.out
        pages = [c for c in fake.calls if c.split("?")[0].endswith("/runs")]
        assert len(pages) == 4, pages

    def test_a_failed_call_names_the_endpoint_and_exits_nonzero(self, ct, monkeypatch, capsys):
        code, out = _main(ct, monkeypatch, capsys, FakeGh(fail="rate"), "--limit", "3")
        assert code == 2
        assert "rate limit" in out.err and "actions/workflows/ci.yml/runs" in out.err, out.err

    def test_a_hung_call_times_out_with_a_message(self, ct, monkeypatch, capsys):
        code, out = _main(ct, monkeypatch, capsys, FakeGh(fail="timeout"), "--limit", "3")
        assert code == 2
        assert "timed out" in out.err, out.err
