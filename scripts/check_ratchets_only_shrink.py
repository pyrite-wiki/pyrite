#!/usr/bin/env python3
"""Refuse a pull request that adds a row to a ratchet list (#1608).

A ratchet is a hand-written list that may only shrink. Removing rows needs no
other edit, so two pull requests that remove different rows never touch the
same line. Adding a row is a reviewed decision: it fails this check unless a
commit in BASE..HEAD carries a trailer in its final paragraph:

    Ratchet-raise: <list name> <reason>

Usage: ``check_ratchets_only_shrink.py --range BASE HEAD`` (exit 0 pass, 1 a
row was added without the trailer or a list could not be read, 2 usage).

For each ``(path, name)`` in REGISTRY the script reads the file at BASE and at
HEAD with ``git show``, parses it with ``ast`` (it never imports the file),
finds the module-level assignment to ``name`` and reads its rows with
``ast.literal_eval``: a set, list or tuple gives its elements, a dict its keys (values may be
named constants: they are not rows). A dict value is also read for the allowance it
carries, an int or the first item of a tuple or list (``(count, reason)``); like a
text baseline's count, it may fall but a rise is an added row.
A set, list or tuple may be wrapped in one ``frozenset(...)``, ``set(...)``,
``tuple(...)`` or ``list(...)`` call around a single literal. A list absent at
BASE counts as empty there. A file or name missing at HEAD, or a value that is
not a literal, FAILS: the check never passes by not being able to look.

A text baseline (a ``.txt`` file named in TEXT_BASELINES) is read line by line:
blank lines and ``#`` comments are skipped, every other line must match one of
the file's patterns, whose named groups are the row's key, except ``count`` (the
pinned number) and ``reason`` (free text). A row is added when its key is new or
its count rose; lowering a count or deleting a line passes. A line no pattern
reads FAILS.

The trailer names a list by NAME when no other registry entry shares it, else
by ``<path>:<NAME>`` (always accepted). For a text baseline NAME is the file's
base name. Stdlib only.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

# (path, name) of every shrink-only list guarded by the range check (#1608).
# tests/test_ratchet_lists_are_registered.py fails when a test file defines a
# shrink-only list that is neither here nor in its small exemption table.
REGISTRY: list[tuple[str, str]] = [
    ("tests/test_argument_bounds_have_one_source.py", "ALLOWLIST"),
    ("tests/test_cli_numeric_options_declare_a_range.py", "NOT_YET"),
    ("tests/test_cli_startup_budget.py", "ALLOWLIST"),
    ("tests/test_cli_startup_budget.py", "BASELINE"),
    ("tests/test_entry_file_writers_are_one_function.py", "ENTRY_FILE_WRITERS_NOT_YET_CONVERTED"),
    ("tests/test_every_entry_point_passes_the_policy.py", "PUBLIC_ENTRY_POINTS"),
    ("tests/test_every_entry_point_passes_the_policy.py", "PUBLIC_API_OPERATIONS"),
    ("tests/test_every_entry_point_passes_the_policy.py", "REST_NOT_YET_MIGRATED"),
    ("tests/test_every_entry_point_passes_the_policy.py", "REST_WRITE_TIER_NOT_YET_MIGRATED"),
    ("tests/test_every_entry_point_passes_the_policy.py", "MCP_NOT_YET_MIGRATED"),
    ("tests/test_extension_boundary.py", "BASELINE"),
    ("tests/test_extension_storage_imports.py", "ALLOWLIST"),
    ("tests/test_git_argv_values_follow_end_of_options.py", "ALLOWLIST"),
    ("tests/test_index_rows_have_one_shape.py", "STRUCTURAL_ALLOWLIST"),
    ("tests/test_kb_folder_is_asked_once.py", "OWED"),
    ("tests/test_kb_names_resolve_once.py", "BASELINE"),
    ("tests/test_layer_boundaries.py", "ALLOWLIST"),
    ("tests/test_network_calls_borrow_nothing.py", "KNOWN_LEAKS"),
    ("tests/test_network_calls_borrow_nothing.py", "KNOWN_LIMITS"),
    ("tests/test_no_surface_reads_none_for_an_entry.py", "OWED"),
    ("tests/test_program_output_is_logged_not_returned.py", "NOT_CONVERTED"),
    ("tests/test_reader_reads_where_the_writer_writes.py", "UNREAD"),
    ("tests/test_read_scoping_is_structural.py", "ALLOWLIST"),
    ("tests/test_response_text_is_pyrites.py", "ALLOWED"),
    ("tests/test_services_use_raw_cursor.py", "BASELINE"),
    ("tests/test_storage_never_imports_services.py", "ALLOWLIST"),
    ("tests/test_tests_drive_the_surface_not_the_mock.py", "ALLOWLIST"),
    ("tests/test_undo_is_one_rule.py", "NOT_YET"),
    ("tests/failure_shapes_baseline.txt", "failure_shapes_baseline.txt"),
    ("tests/production_wiring_baseline.txt", "production_wiring_baseline.txt"),
    ("conformance/known-gaps/pyrite.txt", "pyrite.txt"),
]

# Text baselines: path -> patterns, one per line shape. Named groups form the
# row's key, except ``count`` and ``reason``.
TEXT_BASELINES: dict[str, tuple[re.Pattern, ...]] = {
    "tests/failure_shapes_baseline.txt": (
        re.compile(
            r"(?P<kind>http_exception|error_dict|unknown_code) \| (?P<count>\d+) \| (?P<path>\S+)"
        ),
        re.compile(
            r"(?P<kind>broad_except) \| (?P<path>[^|]+?) \| (?P<function>[^|]+?) \| "
            r"(?P<klass>[^|]+?) \| (?P<count>\d+) \|(?P<reason>.*)"
        ),
    ),
    "tests/production_wiring_baseline.txt": (
        re.compile(r"(?P<kind>get_db|load_config) (?P<count>\d+) (?P<path>\S+)"),
    ),
    # A conformance case Pyrite does not pass yet, and the issue that closes it
    # (ADR-0055 8.5). No count: a row is the case, so the list shrinks by lines.
    "conformance/known-gaps/pyrite.txt": (re.compile(r"(?P<case>\S+)\s+(?P<reason>#\d+.*)"),),
}

TRAILER_KEY = "Ratchet-raise"


class RatchetReadError(Exception):
    """The list cannot be read as a literal; the message says why."""


_WRAPPERS = {"frozenset", "set", "tuple", "list"}


def _unwrap(node: ast.expr) -> ast.expr:
    """``frozenset({...})`` and its kin: the literal inside one such call."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _WRAPPERS
        and len(node.args) == 1
        and not node.keywords
        and isinstance(node.args[0], (ast.Set, ast.List, ast.Tuple))
    ):
        return node.args[0]
    return node


def read_text_rows(source: str, patterns) -> dict[tuple, int]:
    """key -> count for each line of a text baseline; raises on a line no pattern reads."""
    rows: dict[tuple, int] = {}
    for number, line in enumerate(source.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        for pattern in patterns:
            match = pattern.fullmatch(line.rstrip())
            if match:
                groups = match.groupdict()
                key = tuple(v for k, v in groups.items() if k not in ("count", "reason"))
                rows[key] = int(groups.get("count") or 0)  # a list with no counts
                break
        else:
            raise RatchetReadError(f"line {number} is in no shape the format reads: {line!r}")
    return rows


def _count_of(node: ast.expr) -> int:
    """The allowance a dict value carries: an int, or the first item of a tuple or list."""
    if isinstance(node, (ast.Tuple, ast.List)) and node.elts:
        node = node.elts[0]
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    return 0


def _dict_counts(node: ast.Dict, name: str) -> dict:
    # The rows of a dict are its keys, so only the keys must be literals; a value
    # (a reason built from a named constant) is read only for the count it carries.
    try:
        if any(k is None for k in node.keys):
            raise ValueError("a ** spread")
        return {
            ast.literal_eval(k): _count_of(v) for k, v in zip(node.keys, node.values, strict=True)
        }
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError) as exc:
        raise RatchetReadError(
            f"a key of {name} is not a literal (every key of a dict ratchet must be one)"
        ) from exc


def _parse_list(source: str, name: str) -> ast.expr:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise RatchetReadError(f"the file does not parse ({exc.msg}, line {exc.lineno})") from exc
    value = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
                value = node.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == name and node.value:
                value = node.value
    if value is None:
        raise RatchetReadError(f"no module-level assignment to {name}")
    return _unwrap(value)


def read_counts(source: str, name: str) -> dict:
    """row -> allowance: a dict's value count (0 when it carries none), else 0 per row."""
    value = _parse_list(source, name)
    if isinstance(value, ast.Dict):
        return _dict_counts(value, name)
    return dict.fromkeys(read_rows(source, name), 0)


def read_rows(source: str, name: str) -> set:
    """The rows of the module-level literal ``name`` in ``source``.

    Raises RatchetReadError when the name is not assigned at module level or
    its value is not a literal set, list, tuple or dict (a dict needs literal keys only).
    """
    value = _parse_list(source, name)
    if isinstance(value, ast.Dict):
        return set(_dict_counts(value, name))
    try:
        literal = ast.literal_eval(value)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError) as exc:
        raise RatchetReadError(
            f"the value of {name} is not a literal (a set, list, tuple or dict of literals)"
        ) from exc
    if isinstance(literal, dict):
        return set(literal.keys())
    if isinstance(literal, (set, frozenset, list, tuple)):
        return set(literal)
    raise RatchetReadError(f"{name} is a {type(literal).__name__}, not a set, list, tuple or dict")


def _git(args: list[str], cwd) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def _show(rev: str, path: str, cwd) -> str | None:
    """File contents at ``rev``, None when the path does not exist there.

    An unknown revision raises CalledProcessError (git's own error).
    """
    _git_ok(["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"], cwd)
    result = _git(["cat-file", "-e", f"{rev}:{path}"], cwd)
    if result.returncode != 0:
        return None
    return _git_ok(["show", f"{rev}:{path}"], cwd).stdout


def _git_ok(args: list[str], cwd) -> subprocess.CompletedProcess:
    result = _git(args, cwd)
    if result.returncode != 0:
        raise subprocess.CalledProcessError(
            result.returncode, ["git", *args], output=result.stdout, stderr=result.stderr
        )
    return result


def raised_lists(base: str, head: str, cwd=None) -> set[str]:
    """Names with a non-empty-reason ``Ratchet-raise`` trailer in base..head."""
    out = _git_ok(
        [
            "log",
            f"--format=%x01%(trailers:key={TRAILER_KEY},valueonly,unfold)",
            f"{base}..{head}",
        ],
        cwd,
    ).stdout
    names: set[str] = set()
    for line in out.replace("\x01", "\n").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[1].strip():
            names.add(parts[0])
    return names


def _rows(source: str, path: str, name: str, text_formats) -> dict:
    """row -> allowance (a text count or a dict value's count; 0 where none)."""
    if path in text_formats:
        return read_text_rows(source, text_formats[path])
    return read_counts(source, name)


def check_range(base: str, head: str, registry=None, cwd=None, text_formats=None) -> int:
    """0 if no registered list gained a row without its trailer, else 1."""
    registry = REGISTRY if registry is None else registry
    text_formats = TEXT_BASELINES if text_formats is None else text_formats
    raised = raised_lists(base, head, cwd)
    name_counts: dict[str, int] = {}
    for _, name in registry:
        name_counts[name] = name_counts.get(name, 0) + 1
    failed = False
    for path, name in registry:
        head_src = _show(head, path, cwd)
        if head_src is None:
            print(
                f"ERROR: {path} does not exist at {head}, so ratchet list {name} cannot be read.\n"
                "  Renaming or moving a ratchet needs its registry entry in "
                "scripts/check_ratchets_only_shrink.py updated in the same change.",
                file=sys.stderr,
            )
            failed = True
            continue
        try:
            head_rows = _rows(head_src, path, name, text_formats)
        except RatchetReadError as exc:
            print(
                f"ERROR: cannot read ratchet list {name} in {path} at {head}: {exc}.\n"
                "  Keep it a literal, or update scripts/check_ratchets_only_shrink.py.",
                file=sys.stderr,
            )
            failed = True
            continue
        base_src = _show(base, path, cwd)
        base_rows: dict = {}
        if base_src is not None:
            try:
                base_rows = _rows(base_src, path, name, text_formats)
            except RatchetReadError:
                base_rows = {}  # not a readable list at BASE: counts as empty there
        added = sorted(
            (
                row
                for row, count in head_rows.items()
                if row not in base_rows or count > base_rows[row]
            ),
            key=repr,
        )
        # A bare name works only when no other registered list shares it.
        trailer_name = name if name_counts[name] == 1 else f"{path}:{name}"
        if not added or trailer_name in raised or f"{path}:{name}" in raised:
            continue
        failed = True
        print(
            f"ERROR: ratchet list {name} in {path} gained {len(added)} row(s) "
            f"between {base} and {head}:",
            file=sys.stderr,
        )
        for row in added:
            was = base_rows.get(row)
            note = f" (count {head_rows[row]}, was {was})" if was is not None else ""
            print(f"  {row!r}{note}", file=sys.stderr)
        print(
            "  A ratchet list only shrinks. Remove the rows, or if adding them is deliberate, "
            "put this line in the final paragraph of a commit message in the range:\n"
            f"    {TRAILER_KEY}: {trailer_name} <reason>",
            file=sys.stderr,
        )
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 3 or argv[0] != "--range":
        print("usage: check_ratchets_only_shrink.py --range BASE HEAD", file=sys.stderr)
        return 2
    try:
        return check_range(argv[1], argv[2], cwd=Path.cwd())
    except subprocess.CalledProcessError as exc:
        print(f"ERROR: {' '.join(exc.cmd)} failed:\n{exc.stderr}", file=sys.stderr)
        return exc.returncode or 1


if __name__ == "__main__":
    sys.exit(main())
