#!/usr/bin/env python3
"""Two conformance runs beside each other.

    python3 conformance/side_by_side.py native.json fes.json [--all]

Each file is what ``run.py --json FILE`` wrote. The table counts each level for
both tools. Under it is every case on which they differ, or, with ``--all``,
every case that either does not pass. Exit status: 0 when they agree on every
case, 1 when they differ, 2 when a file is not such a result. Standard library
only.
"""

import argparse
import json
import sys
from pathlib import Path

STATUSES = ("PASS", "GAP", "FAIL", "UNSUP")
ABSENT = "-"


def load(path):
    """``(tool, {case: row})`` of one result file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return data["tool"], {row["case"]: row for row in data["cases"]}


def table(rows):
    """Lines with every column as wide as its widest cell."""
    widths = [max(len(row[n]) for row in rows) for n in range(len(rows[0]))]
    return [
        "  ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)).rstrip() for row in rows
    ]


def counts(level, cases):
    """``passed/asked`` and, when there are any, what the rest are."""
    found = [row["status"] for row in cases.values() if row["level"] == level]
    rest = [f"{found.count(s)} {s}" for s in STATUSES[1:] if s in found]
    return f"{found.count('PASS')}/{len(found)}" + (f" ({', '.join(rest)})" if rest else "")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("left")
    parser.add_argument("right")
    parser.add_argument("--all", action="store_true", help="also list what both do not pass")
    args = parser.parse_args(argv)
    try:
        (one, left), (two, right) = load(args.left), load(args.right)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"not a result of run.py --json: {exc!r}", file=sys.stderr)
        return 2
    if one == two:
        one, two = Path(args.left).stem, Path(args.right).stem

    both = {**right, **left}
    levels = list(dict.fromkeys(row["level"] for row in both.values()))
    print(
        "\n".join(
            table([("level", one, two)] + [(v, counts(v, left), counts(v, right)) for v in levels])
        )
    )

    says = {c: [side.get(c, {}).get("status", ABSENT) for side in (left, right)] for c in both}
    differing = [case for case, (a, b) in says.items() if a != b]
    listed = [c for c, pair in says.items() if pair != ["PASS", "PASS"]] if args.all else differing
    print(f"\n{len(differing)} of {len(both)} cases differ")
    if listed:
        print()
        print("\n".join(table([("case", one, two)] + [(c, *says[c]) for c in listed])))
    for case in listed:
        print(f"\n{case}: {both[case]['why']}")
        for tool, side in ((one, left), (two, right)):
            if note := side.get(case, {}).get("note"):
                print(f"  {tool}: {note}")
    return 1 if differing else 0


if __name__ == "__main__":
    sys.exit(main())
