# ruff: noqa: B007, B023, E402, UP031 -- spike measurement script
"""Replay recent dev commits: how much of the profiled shard would each selection run?

args: covmap dir, then commits. Compares function-level recorded coverage with
the import graph of scripts/test-affected --affected. A change outside any
function (a constant, a class body, an import) selects every test that ran
anything in that file. Tests that start a non-git child process always run.
"""

import ast
import glob
import json
import os
import re
import subprocess
import sys
from collections import defaultdict


def sh(*a):
    return subprocess.run(a, capture_output=True, text=True).stdout


by_fn, by_file, dur, always = defaultdict(set), defaultdict(set), {}, set()
for p in glob.glob(sys.argv[1] + "/cov-*.json"):
    d = json.load(open(p))
    names = {v: k for k, v in d["ids"].items()}
    for t, (s, child, fns) in d["tests"].items():
        dur[t] = s
        if child:
            always.add(t)
        for i in fns:
            f, _, q = names[i].split(":", 2)
            by_fn[f, q].add(t)
            by_file[f].add(t)
N, S = len(dur), sum(dur.values())


def spans(src):
    out = []

    def walk(n, pre):
        for c in ast.iter_child_nodes(n):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)):
                q = pre + c.name
                out.append((c.lineno, c.end_lineno, q))
                walk(c, q + ".<locals>.")
            elif isinstance(c, ast.ClassDef):
                walk(c, pre + c.name + ".")
            else:
                walk(c, pre)

    walk(ast.parse(src), "")
    return out


print(
    f"shard {N} tests {S:.0f}s; always (child process) {len(always)} tests {sum(dur[t] for t in always) / S:.0%} of time"
)
rows = []
for c in sys.argv[2:]:
    files = sh("git", "diff-tree", "--no-commit-id", "--name-only", "-r", c).split()
    prod = [f for f in files if re.match(r"(pyrite|extensions/[^/]*/src)/.*\.py$", f)]
    sel, mod = set(always), 0
    for f in prod:
        src = sh("git", "show", f"{c}:{f}")
        if not src:
            sel |= by_file[f]
            continue
        sp = spans(src)
        for m in re.finditer(
            r"^@@ .*\+(\d+)(?:,(\d+))? @@", sh("git", "diff", "-U0", f"{c}^", c, "--", f), re.M
        ):
            a = int(m[1])
            b = a + max(int(m[2] or 1), 1) - 1
            for ln in range(a, b + 1):
                hit = [x for x in sp if x[0] <= ln <= x[1]]
                if hit:
                    sel |= by_fn[f, max(hit)[2]]
                elif src.splitlines()[ln - 1 : ln] and src.splitlines()[ln - 1].strip():
                    mod = 1
                    sel |= by_file[f]
    sel |= {t for t in dur if t.split("::")[0] in files}
    own = sel - always
    rest = sum(v for t, v in dur.items() if t not in always)
    print(
        c,
        len(prod),
        "files",
        "module" if mod else "fn    ",
        f"without child-process tests: tests {len(own) / (N - len(always)):.1%} time {sum(dur[t] for t in own) / rest:.1%}",
    )
    if os.environ.get("NO_IMPORT"):
        rows.append([len(own) / (N - len(always)), sum(dur[t] for t in own) / rest] * 2)
        continue
    imp = set(
        sh(
            sys.executable, "scripts/test-affected", "--list", "--affected", "--files", *files
        ).split()
    )
    im = {t for t in dur if t in imp or t.split("::")[0] in imp}
    r = [len(sel) / N, sum(dur[t] for t in sel) / S, len(im) / N, sum(dur[t] for t in im) / S]
    rows.append(r)
    print(
        c,
        len(prod),
        "files",
        "module-level" if mod else "functions   ",
        "cov: tests %.0f%% time %.0f%% | import: tests %.0f%% time %.0f%%"
        % tuple(100 * x for x in r),
    )
for q, nm in ((0.25, "p25"), (0.5, "median"), (0.75, "p75")):
    print(
        nm,
        *(
            "%.0f%%" % (100 * sorted(r[i] for r in rows)[int(q * (len(rows) - 1))])
            for i in range(4)
        ),
    )
