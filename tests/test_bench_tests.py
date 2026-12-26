"""scripts/bench-tests: what it times and when it refuses a claim (#2695)."""

import json
import subprocess
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parent.parent / "scripts" / "bench-tests"


def _bench(*args, cwd):
    return subprocess.run(
        [sys.executable, str(BENCH), *map(str, args)],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _runs(path, *walls, cpu=100.0, passed=10, status=0):
    path.write_text(
        json.dumps(
            [{"wall": w, "cpu": cpu, "status": status, "counts": {"passed": passed}} for w in walls]
        )
    )
    return path


def test_cpu_counts_the_processes_a_command_starts(tmp_path):
    burn = "import time\nwhile time.process_time() < 0.6: pass"
    child = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {burn!r}])"
    out = tmp_path / "out.json"
    for _ in range(2):
        assert (
            _bench("measure", out, "--", sys.executable, "-c", child, cwd=tmp_path).returncode == 0
        )
    runs = json.loads(out.read_text())
    assert len(runs) == 2 and all(r["cpu"] >= 0.6 for r in runs)


def test_measure_keeps_the_commands_status_output_and_counts(tmp_path):
    says = "print('=== 1 failed, 7 passed, 2 skipped in 3.10s ==='); raise SystemExit(1)"
    got = _bench("measure", "out.json", "--", sys.executable, "-c", says, cwd=tmp_path)
    assert got.returncode == 1 and "1 failed, 7 passed" in got.stdout
    (run,) = json.loads((tmp_path / "out.json").read_text())
    assert run["counts"] == {"failed": 1, "passed": 7, "skipped": 2}


def test_compare_divides_medians(tmp_path):
    before = _runs(tmp_path / "b.json", 100, 120, 300)
    after = _runs(tmp_path / "a.json", 60, 40, 30, cpu=50.0)
    got = _bench("compare", before, after, cwd=tmp_path)
    assert got.returncode == 0
    assert "| wall s | 120 (100-300, n=3) | 40 (30-60, n=3) | 3.00x |" in got.stdout
    assert "| 2.00x |" in got.stdout


def test_a_suite_that_ran_less_or_failed_is_not_a_speedup(tmp_path):
    before = _runs(tmp_path / "b.json", 100)
    for worse in ({"passed": 9}, {"status": 1}):
        after = _runs(tmp_path / "a.json", 50, **worse)
        got = _bench("compare", before, after, cwd=tmp_path)
        assert got.returncode == 1 and "no speedup to claim" in got.stderr
