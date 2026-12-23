"""Plant bugs and run the per-test-world file (origin/dev) and the shared-world
file side by side: the same tests must go red. Also checks the guard names each
test that writes, and only those. Restores every file. Needs a clean tracked tree."""

import re
import subprocess
import sys
from pathlib import Path

NEW = "tests/test_private_kb_read_scoping.py"
OLD = "tests/test_tmp_old_scoping.py"
GUARD = "tests/test_tmp_guard_scoping.py"
S = "pyrite/server/endpoints/"
MUTANTS = {
    "none": None,
    "private KB open to signed-in users": (
        "pyrite/services/access_policy.py",
        '            if kb_default_role == "none":\n                return None',
        '            if kb_default_role == "none":\n                return user["role"]',
    ),
    "tags count unscoped": (
        S + "tags.py",
        "kb_names=None if kb else scope.as_set(),",
        "kb_names=None,",
    ),
    "timeline unscoped": (
        S + "timeline.py",
        "kb_names=None if kb else scope.as_set(),",
        "kb_names=None,",
    ),
    "search unscoped": (
        S + "search.py",
        "kb_names=None if kb else scope.as_set(),",
        "kb_names=None,",
    ),
    "QA cache key ignores the caller": (
        "pyrite/services/qa_cache.py",
        "        None if kb_names is None else tuple(sorted(kb_names)),\n"
        "        None if readable is None else tuple(sorted(readable)),\n"
        "        _grant_key(qa, kb_names),\n",
        "",
    ),
    "QA cache serves any caller's report": (
        "pyrite/services/qa_cache.py",
        "        hit = _CACHE.get(key)\n        if hit is not None and hit[1] == fingerprint and",
        "        hit = next((v for k, v in _CACHE.items() if k[:2] == key[:2]), None)\n        if hit is not None and",
    ),
    "grants ignored": (
        "pyrite/services/access_policy.py",
        "        if granted is not None:\n            return granted",
        "        if False:\n            return granted",
    ),
}
WRITERS = """

def test_guard_a_grant(env):
    TestWriteTierNeedsTheTierOnEveryNamedKB()._grant_write_on_public(env)


def test_guard_b_reads(env):
    assert env["peer"].get("/api/kbs").status_code == 200


def test_guard_c_file(env):
    TestOrientKbAuthoredTextFollowsTheReadCheck()._plant(env)


def test_guard_d_entry(env):
    KBService(env["config"], env["db"]).create_entry(PUBLIC, "extra", "Extra", "note", "x")


def test_guard_e_reads(env):
    assert env["peer"].get("/api/kbs").status_code == 200
"""


def run(*args):
    cmd = [
        "scripts/heavy_lock.py",
        "--",
        ".venv/bin/pytest",
        *args,
        "-q",
        "--disable-warnings",
        "--tb=no",
        "-rfE",
    ]
    out = subprocess.run(cmd, capture_output=True, text=True).stdout
    red = {OLD: set(), NEW: set(), GUARD: set()}
    for f, test in re.findall(r"^(?:FAILED|ERROR) ([^:]+)::(.*?)(?: - .*)?$", out, re.M):
        red[f].add(test)
    return red, out.strip().splitlines()[-1]


assert not subprocess.run(["git", "status", "--porcelain", "-uno"], capture_output=True).stdout
try:
    old = subprocess.run(
        ["git", "show", f"origin/dev:{NEW}"], capture_output=True, text=True, check=True
    ).stdout
    Path(OLD).write_text(old)
    Path(GUARD).write_text(Path(NEW).read_text() + WRITERS)
    red, last = run(GUARD, "-k", "test_guard", "-p", "no:randomly")
    print("guard names:", sorted(red[GUARD]), "|", last, flush=True)
    for name, m in MUTANTS.items():
        if sys.argv[1:] and name not in sys.argv[1:]:
            continue
        if m:
            path, a, b = Path(m[0]), m[1], m[2]
            src = path.read_text()
            assert src.count(a) == 1, (name, src.count(a))
            path.write_text(src.replace(a, b))
        try:
            red, last = run(OLD, NEW, "-n", "4")
        finally:
            if m:
                path.write_text(src)
        o, n = red[OLD], red[NEW]
        print(f"{name}: old {len(o)} new {len(n)} same={o == n} | {last}", flush=True)
        for t in sorted(o ^ n)[:6]:
            print("   only", "old" if t in o else "new", t[:150])
finally:
    Path(OLD).unlink(missing_ok=True)
    Path(GUARD).unlink(missing_ok=True)
