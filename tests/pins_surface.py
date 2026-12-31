"""Which tests and baselines are protected and form the `pins` layer (#2120, #2113).

`AGENTS.md` ("Before you change a public surface") and
`.claude/skills/pyrite-dev/SKILL.md` ("Changing a public surface") tell
contributors and agents to stop at a protected test rather than weaken it.
This module is the single source of truth for which tests and baseline files
those are, grouped by kind, with the edit rule each kind allows.

Root `conftest.py` applies `@pytest.mark.pins` to every collected test whose
node id matches `is_pin()` — nothing else writes the marker by hand. CI runs
`-m "... and pins"` in the dedicated `pins` job (and `-m "... and not pins"` in
the 3-shard `test` matrix, with `shard-report` proving the union matches the
unsplit collection); locally `scripts/test-affected` (the pre-push hook) and
`scripts/pr-preflight` run the same pins layer.

Classification criterion across the four kinds:
- `guards`: every `@pytest.mark.guard` file scanning test sources.
- `ratchet_tables`: every test carrying a shrink-only allowlist/baseline
  registered in `scripts/check_ratchets_only_shrink.py::REGISTRY` (plus
  `test_experimental_ratchet.py` and `test_a_failure_is_never_a_success.py`).
  For mixed files that combine static ratchets with heavy behavioral or
  Postgres tests (`test_index_rows_have_one_shape.py`,
  `test_network_calls_borrow_nothing.py`,
  `test_reader_reads_where_the_writer_writes.py`), only the ratchet/structural
  node ids are listed so the behavioral and Postgres tests stay in `test`.
- `goldens`: every characterization golden test under `tests/characterization/`,
  `tests/test_characterization_regenerate_refusal.py`,
  `tests/test_mcp_schema_snapshots.py`, and the format conformance suite's
  manifests, lists and vectors under `conformance/` with the tests that run
  them (ADR-0055 8.8).
- `source_reading`: static source-, workflow-, hook-, packaging-, and
  doc-contract tests that inspect repository files rather than driving full
  runtime suites or testing `scripts/` utilities (which belong to `tooling`).

Patterns in `paths`: a pattern without `::` names a test file path; one with
`::` matches a pytest node id (`*` is the only wildcard, brackets are literal).
`data_paths` lists non-test baseline or golden data files/directories governed
by the same rule. `tests/test_pins_surface.py` checks that every listed path
exists, every pattern matches at least one collected test, no test writes
`@pytest.mark.pins` by hand, `guards` matches every `@pytest.mark.guard` file
exactly, every entry in `scripts/check_ratchets_only_shrink.py`'s `REGISTRY`
is under `ratchet_tables`, and every characterization test is under `goldens`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

# Single-source pytest `-m` expression for the CI `pins` job and `scripts/pr-preflight` (#2113).
PINS_MARKER_EXPR = "not slow and not e2e and not experimental and pins"


@dataclass(frozen=True)
class PinKind:
    """One category of protected tests/baselines and the edits it permits."""

    name: str
    title: str
    rule: str
    paths: tuple[str, ...]
    data_paths: tuple[str, ...] = ()


GUARDS = PinKind(
    name="guards",
    title="Guards (@pytest.mark.guard)",
    rule=(
        "Never weaken; fix the code or the test that trips it. If a guard blocks "
        "a deliberate change, stop and ask on the PR."
    ),
    paths=(
        "tests/test_changelog_fragments.py",
        "tests/test_cli_duplicate_names_guard.py",
        "tests/test_cli_help_assertions_are_plain.py",
        "tests/test_experimental_surface.py",
        "tests/test_production_wiring_guard.py",
        "tests/test_test_rules.py",
        "tests/test_tests_drive_the_surface_not_the_mock.py",
    ),
)

RATCHET_TABLES = PinKind(
    name="ratchet_tables",
    title="Ratchet tables and shrink-only baselines",
    rule=(
        "Rows may only be removed and counts only lowered (ADR-0054: a PR is "
        "held to the upper bound and the weekly tighten job trims slack). "
        "For lists and text baselines in scripts/check_ratchets_only_shrink.py::REGISTRY, "
        "adding a row or raising a bound requires a `Ratchet-raise:` trailer; "
        "do not add rows to shrink-only baselines (such as "
        "tests/experimental_known_failures.txt) without review."
    ),
    paths=(
        "tests/test_a_failure_is_never_a_success.py",
        "tests/test_argument_bounds_have_one_source.py",
        "tests/test_cli_numeric_options_declare_a_range.py",
        "tests/test_cli_startup_budget.py",
        "tests/test_entry_file_writers_are_one_function.py",
        "tests/test_every_entry_point_passes_the_policy.py",
        "tests/test_experimental_ratchet.py",
        "tests/test_extension_boundary.py",
        "tests/test_extension_storage_imports.py",
        "tests/test_git_argv_values_follow_end_of_options.py",
        # Mixed file (ratchet + behavioral + Postgres): pin only the static
        # STRUCTURAL_ALLOWLIST / shaper guards so Postgres & behavioral tests
        # stay in the sharded `test` job.
        "tests/test_index_rows_have_one_shape.py::test_every_storage_reader_of_entry_rows_returns_through_the_shaper",
        "tests/test_index_rows_have_one_shape.py::test_the_shaper_guard_fails_a_reader_that_returns_something_else",
        "tests/test_index_rows_have_one_shape.py::test_every_services_reader_of_entry_rows_is_listed_with_a_reason",
        "tests/test_kb_folder_is_asked_once.py",
        "tests/test_kb_names_resolve_once.py",
        "tests/test_layer_boundaries.py",
        # Mixed file (KNOWN_LEAKS / KNOWN_LIMITS ratchets + 80 full REST/MCP
        # behavioral walks taking ~4 min): pin only the static ratchet/census
        # checks so the heavy behavioral walks stay in the sharded `test` job.
        "tests/test_network_calls_borrow_nothing.py::test_every_git_subcommand_in_the_code_is_floored_or_unreached",
        "tests/test_network_calls_borrow_nothing.py::test_every_channel_is_floored_or_unreached",
        "tests/test_network_calls_borrow_nothing.py::test_known_leaks_is_empty",
        "tests/test_network_calls_borrow_nothing.py::test_known_limits_each_name_their_adr",
        "tests/test_no_surface_reads_none_for_an_entry.py",
        "tests/test_production_wiring_guard.py",
        "tests/test_program_output_is_logged_not_returned.py",
        "tests/test_read_scoping_is_structural.py",
        # Mixed file (UNREAD ratchet + 650+ behavioral tests): pin only the
        # UNREAD / lift-site structural pins so the heavy behavioral matrix
        # stays in the sharded `test` job.
        "tests/test_reader_reads_where_the_writer_writes.py::test_the_unread_fields_are_exactly_these*",
        "tests/test_reader_reads_where_the_writer_writes.py::test_the_hand_written_list_of_lifted_keys_is_gone",
        "tests/test_reader_reads_where_the_writer_writes.py::test_every_from_frontmatter_call_in_production_code_is_a_lift_site",
        "tests/test_response_text_is_pyrites.py",
        "tests/test_services_use_raw_cursor.py",
        "tests/test_storage_never_imports_services.py",
        "tests/test_tests_drive_the_surface_not_the_mock.py",
        # Mixed file (the undo-site census + UndoLog contract and fault-injection
        # cases): pin only the static census checks so the behavioural
        # registration walks stay in the sharded `test` job.
        "tests/test_undo_is_one_rule.py::test_every_site_is_in_exactly_one_list_with_its_counts",
        "tests/test_undo_is_one_rule.py::test_each_list_size_is_pinned",
        "tests/test_undo_is_one_rule.py::test_the_helper_is_the_only_undo_log_entry",
    ),
    data_paths=(
        "tests/experimental_known_failures.txt",
        "tests/failure_shapes_baseline.txt",
        "tests/production_wiring_baseline.txt",
        "conformance/known-gaps/pyrite.txt",
    ),
)

GOLDENS = PinKind(
    name="goldens",
    title="Goldens and schema snapshots",
    rule=(
        "Regenerate only in a PR that intentionally changes the public contract, "
        "never in a migration (ADR-0037). See CONTRIBUTING, 'Regenerating goldens'."
    ),
    paths=(
        "tests/characterization/test_access_deciding_routes.py",
        "tests/characterization/test_cli_matrix.py",
        "tests/characterization/test_error_bodies.py",
        "tests/characterization/test_global_access.py",
        "tests/characterization/test_mcp_matrix.py",
        "tests/characterization/test_mcp_transport_auth.py",
        "tests/characterization/test_rest_matrix.py",
        "tests/characterization/test_surface_completeness.py",
        "tests/characterization/test_unscoped_calls.py",
        "tests/test_characterization_regenerate_refusal.py",
        "tests/test_mcp_schema_snapshots.py",
        # Mixed file: the runs of the format conformance suite against its
        # manifests, and the lists' snapshot; the red cases stay in `test`.
        "tests/test_conformance_suite.py::test_pyrite_passes_l0_on_both_fixtures_with_every_failure_a_known_gap",
        "tests/test_conformance_suite.py::test_pyrite_pin_matches_its_reader_and_only_known_values_differ[*]",
        "tests/test_conformance_suite.py::test_the_stub_passes_l0_from_a_copy_outside_the_repository_with_only_the_stdlib",
        "tests/test_conformance_suite.py::test_pin_passes_outside_the_repository_and_typed_needs_no_writes",
        "tests/test_conformance_suite.py::test_pin_goldens_add_only_the_last_line_and_both_yaml_readers_get_the_manifest_id",
        "tests/test_conformance_suite.py::test_meta_lists_json_is_adr_0055s_lists",
    ),
    data_paths=(
        "tests/characterization/goldens",
        "tests/characterization/mcp-input-schemas.md",
        # A manifest changes only with a format change, in the same PR (ADR-0055 8.8).
        "conformance/expected",
        "conformance/expected/hand-written/pin",
        "conformance/meta-lists.json",
        "conformance/meta/hash",
        "conformance/meta/filename",
        "conformance/meta/parse",
        "conformance/meta/rebuild",
    ),
)

SOURCE_READING = PinKind(
    name="source_reading",
    title="Source-reading contract tests",
    rule=(
        "Never weaken; these pin structural, packaging, workflow, hook, "
        "documentation, and process contracts by reading the repository source. "
        "If one blocks a deliberate change, stop and ask on the PR."
    ),
    paths=(
        "tests/test_agent_path_guards.py",
        "tests/test_auth_routes_decide_through_the_one_resolver.py",
        "tests/test_board_config_is_read_by_one_function.py",
        "tests/test_changelog_fragment_check.py",
        "tests/test_ci_workflow_triggers.py",
        "tests/test_cli_import_typer_keywords.py",
        "tests/test_code_layers_map.py",
        "tests/test_component_paths.py",
        "tests/test_contributor_guard_links.py",
        "tests/test_core_imports_without_server_extra.py",
        "tests/test_dependency_lock.py",
        "tests/test_deploy_templates_require_auth.py",
        "tests/test_dev_process_config.py",
        "tests/test_dev_skill_loop_contract.py",
        "tests/test_dev_skill_names_live_symbols.py",
        "tests/test_doc_agentic_development_tutorial.py",
        "tests/test_doc_contributor_claims.py",
        "tests/test_doc_white_labeling.py",
        "tests/test_doc_wiki_in_20_minutes_tutorial.py",
        "tests/test_docs_index.py",
        "tests/test_docs_reference_drift.py",
        "tests/test_frontmatter_splitter.py",
        "tests/test_http_clients_borrow_nothing.py",
        "tests/test_import_cycles.py",
        "tests/test_kb_reads_are_one_function.py",
        "tests/test_kb_repo_git_commands_are_hardened.py",
        "tests/test_kb_repository_writes_pass_the_read_only_guard.py",
        "tests/test_known_cloud_failures.py",
        "tests/test_one_predicate_decides_what_the_walk_lists.py",
        "tests/test_one_reconcile_structure.py",
        "tests/test_pins_surface.py",
        "tests/test_plugin_handlers_use_the_servers_config.py",
        "tests/test_postgres_extra_dependencies.py",
        "tests/test_public_message_logged_once.py",
        "tests/test_public_text_names_no_private_issue.py",
        "tests/test_publish_workflow_separation.py",
        "tests/test_pyrite_mcp_install.py",
        "tests/test_ratchet_lists_are_registered.py",
        "tests/test_readme_facts.py",
        "tests/test_readme_install_tag.py",
        "tests/test_readme_mcp_tool_table.py",
        "tests/test_role_ladder_has_one_home.py",
        "tests/test_schema_validate_hook.py",
        "tests/test_server_paths_are_placed_by_one_constructor.py",
        "tests/test_stdlib_hook_python.py",
        "tests/test_task_file_writes_pass_the_holder_rule.py",
        "tests/test_tooling_surface.py",
        "tests/test_untrusted_yaml_is_bounded.py",
        "tests/test_version_consistency.py",
        "tests/test_wide_surface.py",
        "tests/test_workflow_actions_pinned.py",
    ),
)

KINDS: tuple[PinKind, ...] = (
    GUARDS,
    RATCHET_TABLES,
    GOLDENS,
    SOURCE_READING,
)


@cache
def _compile(pattern: str) -> re.Pattern[str]:
    """Literal pattern with `*` as the only wildcard (matches experimental_surface.py)."""
    return re.compile("^" + ".*".join(re.escape(part) for part in pattern.split("*")) + "$")


def matches(nodeid: str, pattern: str) -> bool:
    """True when `nodeid` matches a file path or node-id pattern."""
    target = nodeid if "::" in pattern else nodeid.split("::", 1)[0]
    return _compile(pattern).match(target) is not None


def path_part(entry: str) -> str:
    """The filesystem path portion of a `paths` or `data_paths` entry."""
    return entry.split("::", 1)[0]


def all_test_patterns() -> tuple[str, ...]:
    """Every unique test pattern listed across all kinds, in declaration order."""
    seen: set[str] = set()
    ordered: list[str] = []
    for kind in KINDS:
        for pattern in kind.paths:
            if pattern not in seen:
                seen.add(pattern)
                ordered.append(pattern)
    return tuple(ordered)


def all_protected_paths() -> tuple[str, ...]:
    """Every unique repository path (test or data file/dir) listed across all kinds."""
    seen: set[str] = set()
    ordered: list[str] = []
    for kind in KINDS:
        for entry in (*kind.paths, *kind.data_paths):
            path = path_part(entry)
            if path not in seen:
                seen.add(path)
                ordered.append(path)
    return tuple(ordered)


@cache
def _patterns_for(path: str) -> tuple[str, ...]:
    """The patterns of ``KINDS`` that can select a test of the file ``path``.

    Asked once per file and not once per test: the root conftest classifies
    every collected test in every worker, and trying every pattern on each took
    1 s of each worker's start (#2695)."""
    return tuple(p for p in all_test_patterns() if matches(path, path_part(p)))


def is_pin(nodeid: str) -> bool:
    """True when `nodeid` matches any test pattern in `KINDS`."""
    return any(matches(nodeid, p) for p in _patterns_for(nodeid.split("::", 1)[0]))


def kinds_for_path(rel_path: str) -> tuple[PinKind, ...]:
    """Every `PinKind` that covers `rel_path` (a repo-relative POSIX path)."""
    found: list[PinKind] = []
    for kind in KINDS:
        if any(matches(rel_path, pattern) for pattern in kind.paths) or any(
            rel_path == data or rel_path.startswith(data.rstrip("/") + "/")
            for data in kind.data_paths
        ):
            found.append(kind)
    return tuple(found)


def missing_paths(root: Path, kinds: tuple[PinKind, ...] = KINDS) -> list[tuple[str, str]]:
    """Return `(kind.name, entry)` for every listed path that does not exist under `root`."""
    missing: list[tuple[str, str]] = []
    for kind in kinds:
        for entry in (*kind.paths, *kind.data_paths):
            rel = path_part(entry)
            if "*" in rel:
                if not list(root.glob(rel)):
                    missing.append((kind.name, entry))
            elif not (root / rel).exists():
                missing.append((kind.name, entry))
    return missing
