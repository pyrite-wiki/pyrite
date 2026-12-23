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
edits the wide file itself, a test helper it imports, or product code its
`WIDE_WALKS` row names, #2733). Nothing else writes either marker by hand.

On `pull_request` (when `changes.outputs.infra != 'true'`), `collect`, `pins`,
and `test` append `and not (wide and not pins and not wide_selected)` so:
- untouched wide walks skip on pull requests;
- wide files edited directly or affected by a changed test helper still run;
- a wide file whose product code the PR changes runs (`WIDE_WALKS`); product
  code in `EVERY_WALK`, or that no row, `EVERY_WALK` or `NO_WIDE_WALK` places,
  runs every wide file;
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
from functools import cache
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

# Which product code each wide walk exercises (#2733). A pull request that
# changes a path matched here runs that walk; one that changes product code no
# row and no `NO_WIDE_WALK` glob places runs every walk (when in doubt, run the
# walk). `*` stays inside one directory, `**` crosses directories.
#
# A row names what the walk is about and the surfaces it drives, not every file
# it passes through: a hub such as `pyrite/services/kb_service.py` brings back
# the write and read walks, not the walks that only start a CLI or a server
# through it. Drawn from a recording of which product functions each wide test
# enters (`scripts/coverage_map.py`, 2026-12-23 on e30fae4) and checked against
# the queue failures of 2026-12-13..23 (`tests/test_wide_surface.py`,
# `QUEUE_INCIDENTS`). Source scans that any change can fail are pins (#2680),
# not rows here.
_CLI = (
    "pyrite/cli/**",
    "pyrite/read_cli.py",
    "pyrite/admin_cli.py",
    "pyrite/arguments.py",
    "extensions/*/src/*/cli.py",
)
_MCP = (
    "pyrite/server/mcp_*.py",
    "pyrite/server/tool_schemas.py",
    "pyrite/server/arguments.py",
)
_REST = (
    "pyrite/server/__init__.py",
    "pyrite/server/api.py",
    "pyrite/server/endpoints/**",
    "pyrite/server/schemas.py",
    "pyrite/server/errors.py",
    "pyrite/server/body_limit.py",
    "pyrite/server/request_guard.py",
    "pyrite/server/static.py",
    "pyrite/server/websocket.py",
    "pyrite/server/branding_endpoints.py",
)
_AUTH = (
    "pyrite/server/auth*.py",
    "pyrite/server/client_key.py",
    "pyrite/server/credentials.py",
    "pyrite/server/worktree_resolver.py",
    "pyrite/services/access_policy.py",
    "pyrite/services/acting.py",
    "pyrite/services/auth_service.py",
    "pyrite/services/credential_events.py",
    "pyrite/services/oauth_providers.py",
    "pyrite/services/user_service.py",
    "pyrite/plugins/scoping.py",
    "pyrite/storage/user_ops.py",
    "pyrite/utils/hashing.py",
)
# Services only routes and tools reach (the REST and MCP walks enter them).
_ROUTE_SERVICES = (
    "pyrite/services/block_service.py",
    "pyrite/services/branding_service.py",
    "pyrite/services/ephemeral_service.py",
    "pyrite/services/settings_service.py",
    "pyrite/services/starred_service.py",
    "pyrite/services/template_service.py",
    "pyrite/services/version_service.py",
)
_KB_YAML = (
    "pyrite/config.py",
    "pyrite/utils/yaml.py",
    "pyrite/utils/kb_files.py",
    "pyrite/utils/no_follow.py",
    "pyrite/schema/kb_schema.py",
    "pyrite/services/kb_registry_service.py",
    "pyrite/services/kb_resolver.py",
    "pyrite/services/kb_names.py",
    "pyrite/services/schema_service.py",
)
_WRITE = (
    "pyrite/services/kb_service.py",
    "pyrite/services/write_target.py",
    "pyrite/services/hook_runner.py",
    "pyrite/services/meta_writes.py",
    "pyrite/services/undo_log.py",
    "pyrite/storage/repository.py",
    "pyrite/storage/entry_writer.py",
    "pyrite/storage/entry_paths.py",
    "pyrite/storage/file_operations.py",
    "pyrite/utils/atomic_write.py",
    "pyrite/utils/frontmatter.py",
    "pyrite/utils/field_path.py",
)
_READ = (
    "pyrite/services/read_shaping.py",
    "pyrite/services/meta_reads.py",
    "pyrite/services/search_service.py",
    "pyrite/services/collection_query.py",
    "pyrite/storage/index.py",
    "pyrite/storage/queries.py",
    "pyrite/storage/kb_ops.py",
)
_SCHEMA = ("pyrite/schema/**", "pyrite/models/**")
_PLUGINS = ("extensions/*/src/**", "extensions/*/pyproject.toml", "pyrite/plugins/**")
_ENTRY_SURFACES = (
    "pyrite/cli/entry_commands.py",
    "pyrite/server/endpoints/entries.py",
    "pyrite/server/schemas.py",
    *_MCP,
)
_BACKENDS = (
    "pyrite/storage/backends/**",
    "pyrite/storage/alembic/**",
    "pyrite/storage/alembic.ini",
    "pyrite/storage/alembic_chain.py",
    "pyrite/storage/migrations.py",
    "pyrite/storage/database.py",
    "pyrite/storage/connection.py",
    "pyrite/storage/models.py",
    "pyrite/storage/virtual_tables.py",
    "pyrite/storage/index.py",
    "pyrite/storage/queries.py",
    "pyrite/storage/crud.py",
    "pyrite/migrations.py",
)

WIDE_WALKS: dict[str, tuple[str, ...]] = {
    # Every route and MCP tool as a network caller, and each network sink.
    "tests/test_network_calls_borrow_nothing.py": (
        *_REST,
        *_MCP,
        *_AUTH,
        *_ROUTE_SERVICES,
        *_PLUGINS,
        "pyrite/github_auth.py",
        "pyrite/utils/egress.py",
        "pyrite/utils/public_destination.py",
        "pyrite/utils/git_hardening.py",
        "pyrite/utils/private_files.py",
        "pyrite/services/git_service.py",
        "pyrite/services/repo_service.py",
        "pyrite/services/llm_*.py",
        "pyrite/services/url_checker.py",
        "pyrite/services/embedding_*.py",
        "pyrite/services/clipper.py",
    ),
    # Every read route and tool for a user with no grant on a private KB.
    "tests/test_private_kb_read_scoping.py": (
        *_REST,
        *_MCP,
        *_AUTH,
        *_ROUTE_SERVICES,
        *_READ,
        "pyrite/services/graph_service.py",
        "pyrite/services/link_discovery_service.py",
        "pyrite/services/wikilink_service.py",
    ),
    # Every answer to a caller without a read grant, errors included.
    "tests/test_no_kb_text_without_a_read_grant.py": (
        *_REST,
        *_MCP,
        *_AUTH,
        *_ROUTE_SERVICES,
        *_READ,
        *_PLUGINS,
        "pyrite/exceptions.py",
        "pyrite/services/graph_service.py",
        "pyrite/services/link_discovery_service.py",
        "pyrite/services/wikilink_service.py",
    ),
    # Every CLI command and every kb.yaml reader, whatever the path is.
    "tests/test_a_kb_yaml_answers_the_same_everywhere.py": (
        *_CLI,
        *_KB_YAML,
        "pyrite/exceptions.py",
        "pyrite/services/id_pin_service.py",
        "pyrite/services/index_backup.py",
        "pyrite/services/meta_propose.py",
    ),
    # Every plugin MCP tool that takes an entry id.
    "tests/test_plugin_mcp_tools_locate_ids.py": (
        *_PLUGINS,
        "pyrite/server/mcp_server.py",
        "pyrite/server/tool_schemas.py",
        "pyrite/services/kb_resolver.py",
    ),
    # Every CLI leaf's outcome and exit code (much of it in child processes).
    "tests/test_cli_outcome.py": (
        *_CLI,
        "pyrite/exceptions.py",
        "pyrite/formats/**",
        "pyrite/utils/terminal_text.py",
    ),
    # A kb.yaml that does not load, on every surface and both servers.
    "tests/test_a_kb_yaml_that_does_not_load.py": (
        *_KB_YAML,
        *_CLI,
        *_MCP,
        "pyrite/server/api.py",
        "pyrite/server/endpoints/kbs.py",
        "pyrite/services/index_worker.py",
        "pyrite/services/qa_service.py",
    ),
    # A software KB's board.yaml, read by its CLI and tools.
    "tests/test_board_config_refuses.py": (
        "extensions/software-kb/**",
        "pyrite/utils/kb_files.py",
        "pyrite/utils/yaml.py",
        "pyrite/plugins/**",
    ),
    # kb_authored for every YAML shape, on MCP, REST and the CLI.
    "tests/test_orient_kb_authored_shapes.py": (
        *_KB_YAML,
        "pyrite/server/mcp_server.py",
        "pyrite/server/endpoints/kbs.py",
        "pyrite/cli/browse_commands.py",
    ),
    # Every type, every surface: importance is stored as read or refused.
    "tests/test_importance_range_on_every_type.py": (
        *_SCHEMA,
        *_WRITE,
        *_ENTRY_SURFACES,
        "pyrite/services/importance_reading.py",
        "pyrite/formats/**",
        "extensions/*/src/*/entry_types.py",
        "extensions/*/src/*/validators.py",
    ),
    # metadata.k is a second spelling of k, on every write surface.
    "tests/test_metadata_is_a_spelling_not_a_field.py": (
        *_SCHEMA,
        *_WRITE,
        *_READ,
        *_ENTRY_SURFACES,
        "pyrite/services/qa_fix_service.py",
        "pyrite/utils/metadata.py",
        "pyrite/utils/json_utils.py",
    ),
    # No write lands on a file its type cannot load (behaviour; the call-site
    # scan is a pin, #2680).
    "tests/test_unloadable_file_is_never_written.py": (
        *_SCHEMA,
        *_WRITE,
        "pyrite/storage/meta_append.py",
        "pyrite/services/kb_meta_convert.py",
        "pyrite/services/qa_fix_service.py",
        "pyrite/services/task_service.py",
        "pyrite/services/task_holder_rule.py",
        "extensions/*/src/*/hooks.py",
        "extensions/*/src/*/validators.py",
    ),
    # Every reader reads a field where the writer writes it.
    "tests/test_reader_reads_where_the_writer_writes.py": (
        *_SCHEMA,
        *_READ,
        *_ENTRY_SURFACES,
        "pyrite/services/kb_service.py",
        "pyrite/storage/repository.py",
        "pyrite/cli/link_commands.py",
        "pyrite/services/qa_service.py",
        "pyrite/services/index_health.py",
        "pyrite/server/endpoints/collections.py",
    ),
    # A non-admin user's write lands in that user's worktree, on every transport.
    "tests/test_writes_land_in_the_users_worktree.py": (
        *_REST,
        *_MCP,
        *_AUTH,
        *_ROUTE_SERVICES,
        *_WRITE,
        *_PLUGINS,
        "pyrite/services/worktree_service.py",
        "pyrite/services/git_service.py",
        "pyrite/services/repo_service.py",
    ),
    # Every question about a task's completion gets one answer.
    "tests/test_derived_task_completion.py": (
        "pyrite/models/task*.py",
        "pyrite/services/task_service.py",
        "pyrite/services/task_holder_rule.py",
        "pyrite/storage/effective_status.py",
        "pyrite/storage/queries.py",
        "pyrite/server/endpoints/tasks.py",
        "pyrite/cli/task_commands.py",
        "extensions/software-kb/src/**",
        *_MCP,
    ),
    # A read-tier call's cost is bounded by the index and changes no state.
    "tests/test_read_route_cost.py": (
        "pyrite/services/qa_*.py",
        "pyrite/services/index_health.py",
        "pyrite/storage/index.py",
        "pyrite/server/endpoints/qa.py",
        "pyrite/server/endpoints/kbs.py",
        *_MCP,
    ),
    # Every search backend against one conformance suite.
    "tests/backends/test_backend_conformance.py": (
        *_BACKENDS,
        "pyrite/services/search_service.py",
        "pyrite/services/index_confirm.py",
    ),
    # pyrite mcp-setup.
    "tests/test_mcp_setup_reads_back.py": (
        "pyrite/cli/mcp_setup_command.py",
        "pyrite/cli/outcome.py",
        "pyrite/cli/output.py",
    ),
}

# Product code nearly every walk passes through, or whose import-time code no
# recording can see: a change here runs every walk, as an unplaced path does.
# Each was entered by 7 or more of the 18 wide files, or is a package's
# `__init__.py`.
EVERY_WALK: tuple[str, ...] = (
    "pyrite/__init__.py",
    "pyrite/logging.py",
    "pyrite/services/__init__.py",
    "pyrite/storage/__init__.py",
    "pyrite/utils/__init__.py",
    "pyrite/storage/errors.py",
    "pyrite/utils/errors.py",
    "pyrite/services/body_bounds.py",
    "pyrite/services/checker_entry.py",
    "pyrite/services/export_service.py",
    "pyrite/services/review_service.py",
    "pyrite/services/rubric_checkers.py",
    "pyrite/storage/document_manager.py",
    "pyrite/storage/markdown_links.py",
    "pyrite/storage/review_ops.py",
    "pyrite/storage/schema_repair.py",
    "pyrite/utils/file_lock.py",
    "pyrite/utils/markdown_blocks.py",
    "pyrite/utils/parse.py",
)

# Product code no wide walk is about: a change here alone runs no walk. No wide
# test entered a function in any of these in the recording above.
NO_WIDE_WALK: tuple[str, ...] = (
    "pyrite/renderers/**",
    "pyrite/services/file_search.py",
    "pyrite/services/query_expansion_service.py",
    "pyrite/services/quota_service.py",
    "pyrite/utils/containment.py",
    "pyrite/utils/install_hints.py",
    "pyrite/utils/sanitize.py",
)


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


@cache
def _glob_regex(glob: str) -> re.Pattern[str]:
    out: list[str] = []
    i = 0
    while i < len(glob):
        if glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def glob_match(glob: str, path: str) -> bool:
    """True when repo-relative `path` matches `glob` (`*` within a directory, `**` across)."""
    return _glob_regex(glob).match(_norm(path)) is not None


def is_product_path(path: str) -> bool:
    """Product code a wide walk can exercise: `pyrite/`, and an extension outside its tests and docs."""
    p = _norm(path)
    if p.startswith("pyrite/"):
        return True
    parts = p.split("/")
    return (
        len(parts) >= 3
        and parts[0] == "extensions"
        and parts[2] != "tests"
        and not p.endswith(".md")
    )


def walks_for(path: str) -> frozenset[str]:
    """Wide files whose `WIDE_WALKS` row matches product `path`."""
    return frozenset(
        wide for wide, globs in WIDE_WALKS.items() if any(glob_match(g, path) for g in globs)
    )


def is_placed(path: str) -> bool:
    """True when a `WIDE_WALKS` row, `EVERY_WALK` or `NO_WIDE_WALK` names product `path`."""
    return bool(walks_for(path)) or any(glob_match(g, path) for g in (*EVERY_WALK, *NO_WIDE_WALK))


def wide_reasons(
    changed_paths: Iterable[str],
    repo_root: Path | None = None,
) -> dict[str, list[str]]:
    """Each wide file a change brings back, with the changed paths that bring it back.

    A wide file runs when the change edits it, edits a test helper it imports,
    or changes product code its `WIDE_WALKS` row names. Product code in
    `EVERY_WALK`, or that nothing places, runs every walk.
    """
    root = repo_root or Path(__file__).resolve().parent.parent
    normalized = sorted({_norm(p) for p in changed_paths if p and p.strip()})
    reasons: dict[str, list[str]] = {}

    def add(wide: str, why: str) -> None:
        reasons.setdefault(wide, []).append(why)

    for path in normalized:
        if path in WIDE_TESTS_SET:
            add(path, path)
    changed_test_py = {p for p in normalized if p.startswith("tests/") and p.endswith(".py")}
    if changed_test_py:
        for wide_file in WIDE_TESTS:
            for helper in sorted(_transitive_test_imports(wide_file, root) & changed_test_py):
                add(wide_file, helper)
    for path in normalized:
        if not is_product_path(path):
            continue
        walks = walks_for(path)
        if any(glob_match(g, path) for g in EVERY_WALK):
            for wide_file in WIDE_TESTS:
                add(wide_file, f"{path} (EVERY_WALK)")
        elif walks:
            for wide_file in sorted(walks):
                add(wide_file, path)
        elif not any(glob_match(g, path) for g in NO_WIDE_WALK):
            for wide_file in WIDE_TESTS:
                add(wide_file, f"{path} (placed in no row: every walk runs)")
    return reasons


def affected_wide_files(
    changed_paths: Iterable[str],
    repo_root: Path | None = None,
) -> tuple[str, ...]:
    """Wide test files a change brings back (`wide_reasons`), sorted."""
    return tuple(sorted(wide_reasons(changed_paths, repo_root)))


def _main(argv: list[str]) -> int:
    if argv == ["--changed-files"]:
        changed = [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]
        reasons = wide_reasons(changed)
        for wide_file in sorted(reasons):
            for why in reasons[wide_file]:
                sys.stderr.write(f"{wide_file} <- {why}\n")
        print(",".join(sorted(reasons)))
        return 0
    sys.stderr.write("usage: python3 tests/wide_surface.py --changed-files < changed.txt\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
