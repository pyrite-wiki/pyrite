#!/usr/bin/env python3
"""Prove the CI test shards ran every test exactly once, and show their balance.

CI splits each interpreter's pytest run into N shards (pytest-split). The
split is a partition by construction, but "by construction" is a claim about
a plugin; this checks the result.

    count FILE            print the number of tests in `pytest --collect-only -qq` output
    check DIR --shards N [--with-pins]
                          per interpreter: no testcase appears twice across the
                          shards' (and, with --with-pins, pins') junit reports,
                          all N shard reports (and pins report) are present, and
                          their testcase total equals the unsplit collection
    balance DIR           shard times (summed testcase seconds) as a markdown table
    cost DIR [--base D]   test ids/seconds added by a PR vs base junit, plus 200+ id functions
    base-run              find the latest successful dev CI run at or before a merge base

DIR holds the downloaded artifacts: `junit-test-<py>-<k>*/junit-test-<py>-<k>.xml`,
`junit-pins-<py>*/junit-pins-<py>.xml`, and `collected-<py>*/collected-<py>.txt`.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path

JUNIT = re.compile(r"junit-test-(?P<py>[\d.]+)-(?P<shard>\d+)\.xml$")
PINS_JUNIT = re.compile(r"junit-pins-(?P<py>[\d.]+)\.xml$")
COLLECTED = re.compile(r"collected-(?P<py>[\d.]+)\.txt$")
SPREAD_WARN = 0.25
LARGE_FUNCTION_THRESHOLD = 200


def count_collected(text: str) -> int:
    """`8143/8200 tests collected (57 deselected)` or `8143 tests collected`."""
    found = re.findall(r"(\d+)(?:/\d+)? tests? collected", text)
    if not found:
        raise ValueError("no `N tests collected` line in the collect-only output")
    return int(found[-1])


def _cases(path: Path) -> list[tuple[str, str, float]]:
    root = ET.parse(path).getroot()
    return [
        (c.get("classname", ""), c.get("name", ""), float(c.get("time", 0) or 0))
        for c in root.iter("testcase")
    ]


def load(directory: Path):
    """({py: {shard: [cases]}}, {py: collected count})."""
    shards: dict[str, dict[int, list]] = defaultdict(dict)
    collected: dict[str, int] = {}
    for path in sorted(directory.rglob("*")):
        if m := JUNIT.search(path.name):
            shards[m["py"]][int(m["shard"])] = _cases(path)
        elif m := COLLECTED.search(path.name):
            collected[m["py"]] = int(path.read_text().strip())
    return shards, collected


def load_pins(directory: Path) -> dict[str, list[tuple[str, str, float]]]:
    """{py: [cases]} from `junit-pins-<py>.xml` artifacts (#2113)."""
    pins: dict[str, list[tuple[str, str, float]]] = {}
    for path in sorted(directory.rglob("*")):
        if m := PINS_JUNIT.search(path.name):
            pins[m["py"]] = _cases(path)
    return pins


def check(
    shards,
    collected,
    expected_shards: int,
    *,
    pins: dict[str, list[tuple[str, str, float]]] | None = None,
    require_pins: bool = False,
) -> list[str]:
    problems = []
    pins = pins or {}
    if not shards:
        problems.append("no shard junit reports found")
    if require_pins and not pins:
        problems.append("no pins junit reports found")
    # An interpreter with a collection count but no shard/pins reports (or the
    # reverse) is a failure, not something to skip.
    interpreters = set(shards) | set(collected) | (set(pins) if require_pins else set())
    for py in sorted(interpreters):
        by_shard = shards.get(py, {})
        missing = set(range(1, expected_shards + 1)) - set(by_shard)
        if missing:
            problems.append(f"{py}: shard(s) {sorted(missing)} produced no junit report")
        if require_pins and py not in pins:
            problems.append(f"{py}: pins job produced no junit report")
        seen: dict[tuple[str, str], str] = {}
        for shard, cases in sorted(by_shard.items()):
            label = f"shard {shard}"
            for cls, name, _ in cases:
                if (cls, name) in seen:
                    problems.append(f"{py}: {cls}::{name} ran in {seen[(cls, name)]} and {label}")
                seen[(cls, name)] = label
        pins_cases = pins.get(py, []) if require_pins else []
        for cls, name, _ in pins_cases:
            if (cls, name) in seen:
                prev = seen[(cls, name)]
                if prev == "pins":
                    problems.append(f"{py}: {cls}::{name} ran twice in pins")
                else:
                    problems.append(f"{py}: {cls}::{name} ran in {prev} and pins")
            seen[(cls, name)] = "pins"
        total = sum(len(c) for c in by_shard.values()) + len(pins_cases)
        if py not in collected:
            problems.append(f"{py}: no unsplit collection count to compare with")
        elif total != collected[py]:
            subject = "the shards + pins" if require_pins else "the shards"
            problems.append(
                f"{py}: {subject} ran {total} tests, the unsplit collection holds {collected[py]}"
            )
    return problems


def balance(shards, *, pins: dict[str, list[tuple[str, str, float]]] | None = None) -> str:
    pins = pins or {}
    out = []
    for py, by_shard in sorted(shards.items()):
        times = {k: sum(t for *_, t in v) for k, v in by_shard.items()}
        if not times:
            continue
        mean = sum(times.values()) / len(times)
        spread = (max(times.values()) - min(times.values())) / mean if mean else 0.0
        out.append(
            f"### Shard balance: Python {py}\n\n| shard | tests | seconds |\n|---:|---:|---:|"
        )
        for k in sorted(times):
            out.append(f"| {k} | {len(by_shard[k])} | {times[k]:.0f} |")
        if py in pins:
            pins_sec = sum(t for *_, t in pins[py])
            out.append(f"| pins | {len(pins[py])} | {pins_sec:.0f} |")
        note = f"spread {spread:.0%} of the mean"
        if spread > SPREAD_WARN:
            note += f" (over {SPREAD_WARN:.0%}: `.test_durations` is stale, refresh it from the `test-durations` artifact)"
        out.append(f"\n{note}\n")
    return "\n".join(out)


def _function_id(classname: str, name: str) -> str:
    """Strip the parameter suffix (`[...]`) from a JUnit testcase name."""
    base_name = name.split("[", 1)[0]
    return f"{classname}::{base_name}" if classname else base_name


def _flatten(
    by_shard: dict[int, list[tuple[str, str, float]]],
    extra: list[tuple[str, str, float]] | None = None,
) -> dict[tuple[str, str], float]:
    cases: dict[tuple[str, str], float] = {}
    for shard_cases in by_shard.values():
        for cls, name, seconds in shard_cases:
            cases[(cls, name)] = seconds
    for cls, name, seconds in extra or ():
        cases[(cls, name)] = seconds
    return cases


def _pick_interpreter(shards: dict[str, dict[int, list]], preferred: str | None) -> str | None:
    if not shards:
        return None
    for candidate in (preferred, "3.12", "3.13"):
        if candidate and candidate in shards:
            return candidate
    return sorted(shards)[0]


def _load_wide_excluded_files(wide_include: str = "") -> frozenset[str]:
    """Return untouched wide files from tests/wide_surface.py (excluding wide_include)."""
    surface_path = Path(__file__).resolve().parent.parent / "tests" / "wide_surface.py"
    if not surface_path.is_file():
        return frozenset()
    spec = importlib.util.spec_from_file_location("_pyrite_wide_surface", surface_path)
    if spec is None or spec.loader is None:
        return frozenset()
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    included = mod.wide_selected_files(wide_include)
    return frozenset(mod.WIDE_TESTS_SET - included)


def _matches_any_module(classname: str, modules: tuple[str, ...]) -> bool:
    return any(classname == m or classname.startswith(m + ".") for m in modules)


def cost(
    head_shards: dict[str, dict[int, list]],
    base_shards: dict[str, dict[int, list]] | None = None,
    *,
    head_pins: dict[str, list[tuple[str, str, float]]] | None = None,
    base_pins: dict[str, list[tuple[str, str, float]]] | None = None,
    python: str = "3.12",
    base_label: str | None = None,
    threshold: int = LARGE_FUNCTION_THRESHOLD,
    exclude_base_files: Iterable[str] = (),
) -> str:
    """Markdown summary of test ids and seconds a PR adds relative to a base junit set."""
    head_py = _pick_interpreter(head_shards, python)
    if head_py is None:
        return "### PR test cost\n\nNo shard junit reports found for this run.\n"

    head_pin_list = (head_pins or {}).get(head_py)
    head_pin_keys = {(c, n) for c, n, _ in (head_pin_list or ())}
    head_cases = _flatten(head_shards[head_py], head_pin_list)
    head_total_ids = len(head_cases)
    head_total_sec = sum(head_cases.values())

    base_py = _pick_interpreter(base_shards, head_py) if base_shards else None
    if base_py is None:
        return (
            f"### PR test cost (Python {head_py})\n\n"
            f"- **PR totals:** {head_total_ids} test ids, {head_total_sec:.1f}s\n"
            "- **Base:** no base `dev` junit artifact was available (expired or no prior run); "
            "showing PR totals only.\n"
        )

    exclude_mods = tuple(
        sorted(
            {
                p.strip().replace("\\", "/").removesuffix(".py").replace("/", ".")
                for p in exclude_base_files
                if p and p.strip()
            }
        )
    )
    excluded_wide_ids = 0
    excluded_wide_sec = 0.0
    if exclude_mods:
        filtered_base_shards: dict[int, list] = {}
        for shard_num, cases in base_shards[base_py].items():
            kept = []
            for c, n, sec in cases:
                if _matches_any_module(c, exclude_mods) and (c, n) not in head_pin_keys:
                    excluded_wide_ids += 1
                    excluded_wide_sec += sec
                else:
                    kept.append((c, n, sec))
            filtered_base_shards[shard_num] = kept
        base_cases = _flatten(filtered_base_shards, (base_pins or {}).get(base_py))
    else:
        base_cases = _flatten(base_shards[base_py], (base_pins or {}).get(base_py))
    base_total_sec = sum(base_cases.values())

    added_keys = set(head_cases) - set(base_cases)
    removed_keys = set(base_cases) - set(head_cases)
    added_sec = sum(head_cases[k] for k in added_keys)
    net_sec = head_total_sec - base_total_sec

    added_by_fn: Counter[str] = Counter(_function_id(c, n) for c, n in added_keys)
    removed_by_fn: Counter[str] = Counter(_function_id(c, n) for c, n in removed_keys)
    renamed_pairs = sum(
        min(added_by_fn[fn], removed_by_fn[fn]) for fn in set(added_by_fn) & set(removed_by_fn)
    )

    head_fn_counts: Counter[str] = Counter()
    head_fn_sec: dict[str, float] = defaultdict(float)
    for (cls, name), sec in head_cases.items():
        fn = _function_id(cls, name)
        head_fn_counts[fn] += 1
        head_fn_sec[fn] += sec
    base_fn_counts: Counter[str] = Counter(_function_id(c, n) for c, n in base_cases)

    large_grown = sorted(
        (
            (fn, base_fn_counts.get(fn, 0), count, head_fn_sec[fn])
            for fn, count in head_fn_counts.items()
            if count > threshold and count > base_fn_counts.get(fn, 0)
        ),
        key=lambda row: (-row[2], row[0]),
    )

    base_desc = base_label or "base junit"
    lines = [
        f"### PR test cost (Python {head_py})",
        "",
        f"- **Base:** {base_desc}"
        + (
            f" (fallback interpreter: Python {base_py} vs PR Python {head_py})"
            if base_py != head_py
            else ""
        ),
        f"- **Test ids:** +{len(added_keys)} added, -{len(removed_keys)} removed "
        f"(total: {head_total_ids}, net {len(added_keys) - len(removed_keys):+d})"
        + (
            f" — {renamed_pairs} renamed parameter id(s) within unchanged functions"
            if renamed_pairs
            else ""
        ),
        f"- **Test seconds:** +{added_sec:.1f}s from added ids, net {net_sec:+.1f}s "
        f"(total: {head_total_sec:.1f}s vs base {base_total_sec:.1f}s)",
    ]
    if excluded_wide_ids:
        lines.append(
            f"- **Wide tier excluded from base:** {excluded_wide_ids} untouched wide test id(s) "
            f"({excluded_wide_sec:.1f}s) skipped on this PR; they gate in the merge queue."
        )
    if large_grown:
        lines.extend(
            [
                "",
                f"#### Functions over {threshold} ids added or grown",
                "",
                "| function | base ids | PR ids | delta | PR seconds |",
                "|---|---:|---:|---:|---:|",
            ]
        )
        for fn, b_cnt, h_cnt, sec in large_grown:
            lines.append(f"| `{fn}` | {b_cnt} | {h_cnt} | +{h_cnt - b_cnt} | {sec:.1f} |")
    else:
        lines.append(f"- **Functions over {threshold} ids added or grown:** none")
    return "\n".join(lines) + "\n"


def select_base_run(
    runs: list[dict],
    *,
    is_ancestor: Callable[[str], bool],
    list_artifacts: Callable[[int], list[dict]],
    branch: str = "dev",
) -> dict | None:
    """Return the newest successful run on ``branch`` at or before the merge base with junit."""
    for run in runs:
        head_branch = (run.get("head_branch") or "").removeprefix("refs/heads/")
        if head_branch != branch:
            continue
        sha = run.get("head_sha")
        if not sha or not is_ancestor(sha):
            continue
        artifacts = list_artifacts(int(run["id"]))
        if any(
            str(a.get("name", "")).startswith("junit-test-") and not a.get("expired", False)
            for a in artifacts
        ):
            return run
    return None


def find_base_run(
    repo: str,
    merge_base: str,
    *,
    branch: str = "dev",
    max_pages: int = 3,
) -> dict | None:
    """Query GitHub Actions for the newest dev push CI run at or before ``merge_base``."""

    def _is_ancestor(sha: str) -> bool:
        proc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", sha, merge_base],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return proc.returncode == 0

    def _list_artifacts(run_id: int) -> list[dict]:
        proc = subprocess.run(
            ["gh", "api", f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            return []
        return json.loads(proc.stdout).get("artifacts", [])

    for page in range(1, max_pages + 1):
        proc = subprocess.run(
            [
                "gh",
                "api",
                f"repos/{repo}/actions/workflows/ci.yml/runs"
                f"?branch={branch}&event=push&status=success&per_page=30&page={page}",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            return None
        runs = json.loads(proc.stdout).get("workflow_runs", [])
        chosen = select_base_run(
            runs,
            is_ancestor=_is_ancestor,
            list_artifacts=_list_artifacts,
            branch=branch,
        )
        if chosen is not None:
            return chosen
        if len(runs) < 30:
            return None
    return None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("count").add_argument("file", type=Path)
    c = sub.add_parser("check")
    c.add_argument("dir", type=Path)
    c.add_argument("--shards", type=int, required=True)
    c.add_argument("--with-pins", action="store_true")
    sub.add_parser("balance").add_argument("dir", type=Path)
    cost_p = sub.add_parser("cost")
    cost_p.add_argument("dir", type=Path)
    cost_p.add_argument("--base", type=Path, default=None)
    cost_p.add_argument("--python", default="3.12")
    cost_p.add_argument("--base-label", default=None)
    cost_p.add_argument("--exclude-wide", action="store_true")
    cost_p.add_argument("--wide-include", default="")
    base_p = sub.add_parser("base-run")
    base_p.add_argument("--repo", required=True)
    base_p.add_argument("--merge-base", required=True)
    base_p.add_argument("--branch", default="dev")
    args = ap.parse_args(argv[1:])

    if args.cmd == "count":
        print(count_collected(args.file.read_text()))
        return 0
    if args.cmd == "base-run":
        found = find_base_run(args.repo, args.merge_base, branch=args.branch)
        if found is not None:
            print(f"{found['id']} {str(found.get('head_sha', ''))[:8]}")
        return 0
    shards, collected = load(args.dir)
    pins = load_pins(args.dir)
    if args.cmd == "balance":
        print(balance(shards, pins=pins))
        return 0
    if args.cmd == "cost":
        base_shards = load(args.base)[0] if args.base and args.base.exists() else None
        base_pins = load_pins(args.base) if args.base and args.base.exists() else None
        exclude_wide = _load_wide_excluded_files(args.wide_include) if args.exclude_wide else ()
        print(
            cost(
                shards,
                base_shards,
                head_pins=pins,
                base_pins=base_pins,
                python=args.python,
                base_label=args.base_label,
                exclude_base_files=exclude_wide,
            )
        )
        return 0
    problems = check(shards, collected, args.shards, pins=pins, require_pins=args.with_pins)
    if problems:
        print("### Shard union check: FAILED\n")
        for p in problems:
            print(f"- {p}")
        return 1
    if args.with_pins:
        rows = ", ".join(
            f"{py}: {sum(len(c) for c in s.values()) + len(pins.get(py, ()))}"
            f" ({len(pins.get(py, ()))} pins + {sum(len(c) for c in s.values())} shards)"
            for py, s in sorted(shards.items())
        )
        print(
            f"### Shard union check\n\nevery collected test ran in exactly one shard or pins ({rows})."
        )
    else:
        rows = ", ".join(
            f"{py}: {sum(len(c) for c in s.values())}" for py, s in sorted(shards.items())
        )
        print(f"### Shard union check\n\nevery collected test ran in exactly one shard ({rows}).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
