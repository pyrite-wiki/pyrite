# ruff: noqa: B007, B023, E402, UP031 -- spike measurement script
"""Aggregate speedprof output. arg: directory of prof-*.json"""

import glob
import json
import sys
from collections import defaultdict

P = [json.load(open(p)) for p in sorted(glob.glob(sys.argv[1] + "/prof-*.json"))]
for p in P:
    print(
        p["worker"],
        "startup->first test %.1fs" % p["startup_to_first_test"],
        "session %.1fs" % p["session"],
        len(p["tests"]),
    )
ph = defaultdict(float)
cpu = defaultdict(float)
F = defaultdict(float)
FS = defaultdict(float)
K = defaultdict(lambda: [0, 0.0, 0])
n = 0
for p in P:
    for t, r in p["tests"].items():
        n += 1
        for a in ("setup", "call", "teardown"):
            if a in r:
                ph[a] += r[a][0]
                cpu[a] += r[a][1]
                F[t.split("::")[0]] += r[a][0]
        FS[t.split("::")[0]] += r.get("setup", [0])[0]
        for k, (c, s) in r["kinds"].items():
            K[k][0] += c
            K[k][1] += s
            K[k][2] += 1
T = sum(ph.values())
print("tests", n, "total %.0fs" % T)
for a in ph:
    print(f"{a:9} wall {ph[a]:6.0f}s {ph[a] / T:.1%} cpu {cpu[a]:6.0f}s")
print("-- kinds (exclusive, main thread)")
s = 0
for k, (c, t, m) in sorted(K.items(), key=lambda x: -x[1][1]):
    s += t
    print(f"{k:18}{t:7.0f}s {t / T:5.1%} calls {c:6} avg {1000 * t / c:7.1f}ms tests {m}")
print(f"unattributed {T - s:.0f}s {(T - s) / T:.1%}")
fx = defaultdict(lambda: [0, 0.0])
for p in P:
    for k, (c, t) in p["fixtures"].items():
        fx[k][0] += c
        fx[k][1] += t
print("-- fixtures sum %.0fs" % sum(t for c, t in fx.values()))
for k, (c, t) in sorted(fx.items(), key=lambda x: -x[1][1])[:25]:
    print(f"{t:6.1f}s {t / T:5.1%} n={c:5} {1000 * t / c:7.1f}ms {k}")
print("-- files")
for k, t in sorted(F.items(), key=lambda x: -x[1])[:20]:
    print(f"{t:6.0f}s {t / T:5.1%} setup {FS[k] / t:4.0%} {k}")
