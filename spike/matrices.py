"""Spike: how much suite time sits in 3+-axis matrices, and what a pairwise
array would keep. MATRIX_JUNIT=glob of CI junit files (one interpreter).
Single-pass cover, so the kept count is an upper bound."""

import glob
import os
import xml.etree.ElementTree as ET
from collections import defaultdict
from itertools import combinations


def pytest_collection_finish(session):
    dur = {}
    for p in glob.glob(os.environ["MATRIX_JUNIT"]):
        for c in ET.parse(p).getroot().iter("testcase"):
            dur[c.get("classname"), c.get("name")] = float(c.get("time"))
    total, groups = sum(dur.values()), defaultdict(list)
    for it in session.items:
        cs = getattr(it, "callspec", None)
        cls = it.nodeid.split("::")[:-1] if cs is None else it.nodeid.split("[")[0].split("::")[:-1]
        name = ".".join([cls[0].removesuffix(".py").replace("/", "."), *cls[1:]])
        t = dur.get((name, it.name))
        if cs and len(cs.params) >= 3 and t is not None:
            groups[name, it.originalname].append((tuple(map(repr, cs.params.values())), t))
    n = kept = 0
    time = left = 0.0
    top = []
    for key, cells in groups.items():
        seen, k, tl = set(), 0, 0.0
        for cell, t in cells:
            new = {(g, cell[g[0]], cell[g[1]]) for g in combinations(range(len(cell)), 2)} - seen
            if new:
                seen |= new
                k, tl = k + 1, tl + t
        s = sum(t for _, t in cells)
        n, kept, time, left = n + len(cells), kept + k, time + s, left + tl
        top.append((s - tl, k, len(cells), key[1]))
    print(
        f"\nmatched {len(dur)} CI tests {total:.0f}s; 3+ axes: {n} tests {time:.0f}s ({time / total:.0%}); pairwise keeps {kept} tests {left:.0f}s; saves {(time - left) / total:.1%}"
    )
    for s, k, c, name in sorted(top, reverse=True)[:8]:
        print(f"  saves {s:.0f}s {c}->{k} {name}")
