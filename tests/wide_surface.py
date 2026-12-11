"""Which test files form the `wide` surface-walk tier (#2114).

Wide tests are the costliest "every-command / every-tool / every-type /
every-write-path / read-scoping" walks that rebuild worlds across large
parametrisations and rarely fire on ordinary pull requests (chosen from the
test architecture review of 2026-12-03, merge-queue run 47115370293, and
confirmed against 80 failed pull-request runs from 2026-12-01..2026-12-10;
`test_experimental_surface.py` and `test_requested_effect_exit_code.py` are
kept off this list because they fired repeatedly, and
`test_experimental_surface.py` already runs in `pins`/`tooling`).

**Wide is NOT experimental.** Wide tests still gate every merge in the merge
queue (`merge_group`) and run again on `dev` pushes and `infra` pull requests.
That is why security and read-scoping walks belong here without weakening
`tests/experimental_surface.py`'s rule that security tests are never
experimental.

Root `conftest.py` applies `@pytest.mark.wide` to every collected test whose
file is in `WIDE_TESTS`, and `@pytest.mark.wide_selected` when that file is
listed in `PYRITE_WIDE_INCLUDE` (set by CI's `changes` job when a pull request
edits the wide file itself or a test helper it imports). Nothing else writes
either marker by hand.

On `pull_request` (when `changes.outputs.infra != 'true'`), `collect`, `pins`,
and `test` append `and not (wide and not pins and not wide_selected)` so:
- untouched wide walks skip on pull requests;
- wide files edited directly or affected by a changed test helper still run;
- `@pytest.mark.pins` tests inside mixed files (`test_network_calls_borrow_nothing.py`,
  `test_reader_reads_where_the_writer_writes.py`) never drop from `pins`;
- `pins` plus the 3 `test` shards always equal `collect` (`shard-report`).

On `merge_group`, pushes to `dev`/`main`, `workflow_dispatch`, `infra` pull
requests, and local runs (`pytest`, `scripts/test-affected --full`), every wide
test runs.
"""

from __future__ import annotations

import ast
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path

WIDE_INCLUDE_ENV = "PYRITE_WIDE_INCLUDE"
WIDE_PR_DESELECT = "wide and not pins and not wide_selected"

# The 18 wide surface-walk test files (20 costliest from merge-queue run
# 47115370293 minus the 2 that fired in red PR runs:
# `tests/test_experimental_surface.py` and `tests/test_requested_effect_exit_code.py`).
WIDE_TESTS: tuple[str, ...] = (
    # Security and read-scoping walks (still gate in the merge queue and on dev).
    # Static ratchet tests in `test_network_calls_borrow_nothing.py` carry `pins`
    # and stay on every PR in the `pins` job.
    "tests/test_network_calls_borrow_nothing.py",
    "tests/test_private_kb_read_scoping.py",
    "tests/test_no_kb_text_without_a_read_grant.py",
    # Every-command and every-tool walks.
    "tests/test_a_kb_yaml_answers_the_same_everywhere.py",
    "tests/test_plugin_mcp_tools_locate_ids.py",
    "tests/test_cli_outcome.py",
    "tests/test_a_kb_yaml_that_does_not_load.py",
    "tests/test_board_config_refuses.py",
    "tests/test_orient_kb_authored_shapes.py",
    # Every-type and every-write-path walks.
    # Static ratchet tests in `test_reader_reads_where_the_writer_writes.py` carry
    # `pins` and stay on every PR in the `pins` job.
    "tests/test_importance_range_on_every_type.py",
    "tests/test_metadata_is_a_spelling_not_a_field.py",
    "tests/test_unloadable_file_is_never_written.py",
    "tests/test_reader_reads_where_the_writer_writes.py",
    "tests/test_writes_land_in_the_users_worktree.py",
    "tests/test_derived_task_completion.py",
    "tests/test_read_route_cost.py",
    # Backend conformance matrix (Postgres half also runs in the `postgres` job).
    "tests/backends/test_backend_conformance.py",
    # MCP setup read-back walk.
    "tests/test_mcp_setup_reads_back.py",
)

WIDE_TESTS_SET: frozenset[str] = frozenset(WIDE_TESTS)


def _norm(path: str) -> str:
    return path.strip().replace("\\", "/").removeprefix("./")


def is_wide(nodeid: str) -> bool:
    """True when `nodeid` belongs to a file in `WIDE_TESTS`."""
    return _norm(nodeid.split("::", 1)[0]) in WIDE_TESTS_SET


def wide_selected_files(env_value: str | None = None) -> frozenset[str]:
    """Repo-relative wide test paths explicitly re-included via `PYRITE_WIDE_INCLUDE`."""
    raw = os.environ.get(WIDE_INCLUDE_ENV, "") if env_value is None else env_value
    if not raw.strip():
        return frozenset()
    tokens = (_norm(tok) for tok in re.split(r"[\s,]+", raw) if tok.strip())
    return frozenset(tok for tok in tokens if tok in WIDE_TESTS_SET)


def _resolve_test_module(module: str, repo_root: Path) -> str | None:
    if not module.startswith("tests."):
        return None
    parts = module.split(".")
    as_file = Path(*parts).with_suffix(".py")
    if (repo_root / as_file).is_file():
        return as_file.as_posix()
    as_pkg = Path(*parts) / "__init__.py"
    if (repo_root / as_pkg).is_file():
        return as_pkg.as_posix()
    return None


def _direct_test_imports(rel_path: str, repo_root: Path) -> set[str]:
    full = repo_root / rel_path
    if not full.is_file():
        return set()
    try:
        tree = ast.parse(full.read_text(encoding="utf-8"), filename=rel_path)
    except SyntaxError:
        return set()

    pkg_parts = list(Path(rel_path).parent.parts)
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                resolved = _resolve_test_module(alias.name, repo_root)
                if resolved:
                    imports.add(resolved)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base_parts = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                mod_parts = [*base_parts, *(node.module.split(".") if node.module else [])]
                base_mod = ".".join(mod_parts)
            else:
                base_mod = node.module or ""
            if not base_mod.startswith("tests"):
                continue
            resolved = _resolve_test_module(base_mod, repo_root)
            if resolved:
                imports.add(resolved)
            for alias in node.names:
                if alias.name == "*":
                    continue
                sub = _resolve_test_module(f"{base_mod}.{alias.name}", repo_root)
                if sub:
                    imports.add(sub)
    return imports


def _transitive_test_imports(rel_path: str, repo_root: Path) -> set[str]:
    seen: set[str] = set()
    stack = [rel_path]
    while stack:
        cur = stack.pop()
        for dep in _direct_test_imports(cur, repo_root):
            if dep not in seen:
                seen.add(dep)
                stack.append(dep)
    return seen


def affected_wide_files(
    changed_paths: Iterable[str],
    repo_root: Path | None = None,
) -> tuple[str, ...]:
    """Wide test files touched directly or importing any changed `tests/` file."""
    root = repo_root or Path(__file__).resolve().parent.parent
    normalized = {_norm(p) for p in changed_paths if p and p.strip()}
    if not normalized:
        return ()

    selected: set[str] = normalized & WIDE_TESTS_SET
    changed_test_py = {p for p in normalized if p.startswith("tests/") and p.endswith(".py")}
    if changed_test_py:
        for wide_file in WIDE_TESTS:
            if wide_file in selected:
                continue
            if _transitive_test_imports(wide_file, root) & changed_test_py:
                selected.add(wide_file)
    return tuple(sorted(selected))


def _main(argv: list[str]) -> int:
    if argv == ["--changed-files"]:
        changed = [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]
        print(",".join(affected_wide_files(changed)))
        return 0
    sys.stderr.write("usage: python3 tests/wide_surface.py --changed-files < changed.txt\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
