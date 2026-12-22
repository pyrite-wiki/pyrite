# ruff: noqa: B007, B023, E402, UP031 -- spike measurement script
"""Aggregate CI junit XML by leg, file, test function. args: junit files."""

import re
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict

F = defaultdict(lambda: [0, 0.0])
G = defaultdict(lambda: [0, 0.0])
tot = n = 0
T = []
for p in sys.argv[1:]:
    r = ET.parse(p).getroot()
    s = r.find("testsuite") if r.tag == "testsuites" else r
    c = [
        (
            t.get("file") or t.get("classname"),
            t.get("classname"),
            t.get("name"),
            float(t.get("time")),
        )
        for t in s.iter("testcase")
    ]
    q = sum(x[3] for x in c)
    print(p.split("/")[-1], len(c), "tests", round(q), "worker-s; session wall", s.get("time"))
    for f, cl, nm, t in c:
        tot += t
        n += 1
        F[f][0] += 1
        F[f][1] += t
        k = cl + "::" + re.sub(r"\[.*", "", nm)
        G[k][0] += 1
        G[k][1] += t
        T.append(t)
print("TOTAL", n, round(tot), "mean", tot / n)
T.sort(reverse=True)
for lim in (5, 1, 0.5, 0.25, 0.1, 0.05, 0.01):
    print(">", lim, sum(t > lim for t in T), round(sum(t for t in T if t > lim)))
for name, D in (("FILES", F), ("FUNCS", G)):
    print("--", name, len(D))
    a = 0
    for i, (k, (c, t)) in enumerate(sorted(D.items(), key=lambda x: -x[1][1])[:30]):
        a += t
        print(f"{t:7.0f}s {t / tot:5.1%} cum{a / tot:5.0%} n={c:5} {t / c:.3f} {k}")
