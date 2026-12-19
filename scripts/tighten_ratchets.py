#!/usr/bin/env python3
"""Tighten ratchet lists to the tree: delete rows, lower counts, nothing else (ADR-0054).

Usage: ``tighten_ratchets.py SLACK.jsonl [--root DIR]`` (exit 0 done or nothing
to do, 1 a record was refused and nothing was written, 2 usage).

SLACK.jsonl is what the ``@pytest.mark.ratchet_slack`` tests write when run
with ``PYRITE_RATCHET_TIGHTEN=SLACK.jsonl`` (``tests/_ratchet.py``): one
``{"path", "name", "key", "count"}`` per row, where ``count`` is the allowance
the tree needs now and 0 deletes the row. Only lists in the REGISTRY of
``scripts/check_ratchets_only_shrink.py`` are edited, and they are read the way
that check reads them:

* a text baseline (``TEXT_BASELINES``): the line whose key matches is deleted,
  or its ``count`` group is rewritten;
* a Python literal: the element's lines (a dict key through its value) are
  deleted, or the int that is the value (or the value's first item) is
  rewritten in place. An element that shares a line with another is refused,
  not reflowed.

A record that would keep or raise a count, names a row the list does not hold,
gives a count to a row that carries none, or names an unregistered list is
refused, and then no file is written. After editing, each list is read again
and must be a subset of what it was with no count higher. The job's pull
request is reviewed like any other; ``check_ratchets_only_shrink.py`` runs on it.
Prints one summary line per row (the pull request body). Stdlib only.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_ratchets_only_shrink as check  # noqa: E402


class TightenError(Exception):
    """A record the job must not apply; the message says why."""


def _norm(value):
    """JSON arrays back to tuples, so a key compares equal to the literal's."""
    if isinstance(value, list):
        return tuple(_norm(v) for v in value)
    return value


def _text_edits(source: str, patterns, wanted: dict) -> tuple[str, dict]:
    lines = source.splitlines(keepends=True)
    current = check.read_text_rows(source, patterns)
    for key, count in wanted.items():
        if key not in current:
            raise TightenError(f"no row {key!r}")
        if count >= current[key]:
            raise TightenError(f"{key!r}: {count} is not below the listed {current[key]}")
    out = []
    for line in lines:
        body = line.rstrip("\r\n")
        match = None
        if body.strip() and not body.startswith("#"):
            match = next(
                (m for p in patterns if (m := p.fullmatch(body.rstrip())) is not None), None
            )
        if match is not None:
            groups = match.groupdict()
            key = tuple(v for k, v in groups.items() if k not in ("count", "reason"))
            if key in wanted:
                if wanted[key] == 0:
                    continue
                start, end = match.span("count")
                line = body[:start] + str(wanted[key]) + body[end:] + line[len(body) :]
        out.append(line)
    return "".join(out), current


_TAIL = re.compile(r"\s*,?\s*(#.*)?")


def _py_edits(source: str, name: str, wanted: dict) -> tuple[str, dict]:
    current = check.read_counts(source, name)
    node = check._parse_list(source, name)
    if isinstance(node, ast.Dict):
        pairs = list(zip(node.keys, node.values, strict=True))
    elif isinstance(node, (ast.Set, ast.List, ast.Tuple)):
        pairs = [(e, None) for e in node.elts]
    else:
        raise TightenError(f"{name} is not a dict, set, list or tuple literal")
    by_key = {ast.literal_eval(k): (k, v) for k, v in pairs}
    lines = source.splitlines(keepends=True)
    spans = [(k.lineno, (v or k).end_lineno) for k, v in pairs]
    edits = []  # (line index, kind, payload) applied bottom-up
    for key, count in wanted.items():
        if key not in by_key:
            raise TightenError(f"no row {key!r}")
        k, v = by_key[key]
        if v is None and count:
            raise TightenError(f"{key!r} carries no count, so it can only be deleted (count 0)")
        if v is not None and count >= current[key]:
            raise TightenError(f"{key!r}: {count} is not below the listed {current[key]}")
        first, last = k.lineno, (v or k).end_lineno
        if count == 0:
            others = [s for s in spans if s != (first, last) and s[0] <= last and s[1] >= first]
            head = lines[first - 1][: k.col_offset]
            tail = lines[last - 1].rstrip("\r\n")[(v or k).end_col_offset :]
            if others or head.strip() or not _TAIL.fullmatch(tail):
                raise TightenError(f"{key!r} shares a line with other code; delete it by hand")
            edits.append((first, "delete", last))
        else:
            target = v.elts[0] if isinstance(v, (ast.Tuple, ast.List)) else v
            if not (isinstance(target, ast.Constant) and type(target.value) is int):
                raise TightenError(f"{key!r}: the count is not an int literal")
            edits.append((target.lineno, "set", (target.col_offset, target.end_col_offset, count)))
    for line_no, kind, payload in sorted(edits, key=lambda e: e[0], reverse=True):
        if kind == "delete":
            del lines[line_no - 1 : payload]
        else:
            start, end, count = payload
            text = lines[line_no - 1]
            lines[line_no - 1] = text[:start] + str(count) + text[end:]
    return "".join(lines), current


def tighten(root: Path, records: list[dict], registry=None, text_formats=None) -> list[str]:
    """Apply every record or none; return one summary line per row."""
    registry = check.REGISTRY if registry is None else registry
    text_formats = check.TEXT_BASELINES if text_formats is None else text_formats
    grouped: dict[tuple[str, str], dict] = defaultdict(dict)
    for record in records:
        list_id = (record["path"], record["name"])
        if list_id not in registry:
            raise TightenError(f"{list_id[0]}:{list_id[1]} is not registered in the ratchet check")
        count = record["count"]
        if type(count) is not int or count < 0:
            raise TightenError(f"{record!r}: count must be an int >= 0")
        grouped[list_id][_norm(record["key"])] = count
    written: dict[Path, str] = {}
    summary: list[str] = []
    for (path, name), wanted in sorted(grouped.items()):
        file = root / path
        source = written.get(file) or file.read_text(encoding="utf-8")
        try:
            if path in text_formats:
                new, before = _text_edits(source, text_formats[path], wanted)
                after = check.read_text_rows(new, text_formats[path])
            else:
                new, before = _py_edits(source, name, wanted)
                after = check.read_counts(new, name)
        except check.RatchetReadError as exc:
            raise TightenError(f"{path}:{name}: {exc}") from exc
        except TightenError as exc:
            raise TightenError(f"{path}:{name}: {exc}") from exc
        expected = {k: c for k, c in before.items() if k not in wanted}
        expected.update({k: c for k, c in wanted.items() if c})
        if after != expected:
            raise TightenError(f"{path}:{name}: the edited list does not read back as intended")
        written[file] = new
        for key, count in sorted(wanted.items(), key=repr):
            action = "deleted" if count == 0 else f"lowered {before[key]} -> {count}"
            summary.append(f"- `{path}` `{name}`: `{key!r}` {action}")
    for file, text in written.items():
        file.write_text(text, encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    root = Path.cwd()
    if len(argv) == 3 and argv[1] == "--root":
        root = Path(argv[2])
    elif len(argv) != 1:
        print("usage: tighten_ratchets.py SLACK.jsonl [--root DIR]", file=sys.stderr)
        return 2
    text = Path(argv[0]).read_text(encoding="utf-8")
    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    try:
        summary = tighten(root, records)
    except TightenError as exc:
        print(f"ERROR: {exc}. Nothing was written.", file=sys.stderr)
        return 1
    print("\n".join(summary) if summary else "No ratchet list has slack.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
