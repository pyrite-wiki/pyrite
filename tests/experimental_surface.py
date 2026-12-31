"""Which tests are experimental: the one mapping (#657).

Source of truth for what is experimental: kb/designs/alpha-supported-surface.md
(approved by the maintainer, 2026-10-02). Each `Surface` below names a row of
that list and the tests that test it. The root conftest.py marks every
collected test whose node id matches here with ``@pytest.mark.experimental``;
nothing else applies the marker, and no test file carries it by hand.

What the marker means: the gating CI job (`test`, which `gate` needs) runs
``-m "not experimental"``; the `experimental` job runs the rest on every PR and
on `dev`, and fails only on a failure that is not in
tests/experimental_known_failures.txt. On `dev` a new failure files an
`experimental-broken` issue. The pre-push hook runs the gating set only.

Rules for this file:

- A test is experimental by **what it tests**, not by the surface it goes
  through. `test_write_surface_parity.py` drives REST, but tests the one
  write pipeline, so it is core.
- **Security properties are never experimental** (acceptance 2 of #657):
  authorization, read scoping, containment of paths and names inside their
  root, credential handling, the characterization oracle, and output
  escaping / request forgery defences. `NEVER_EXPERIMENTAL` lists every test
  of one, found by reading the files (docstrings and test bodies), and wins
  over any experimental pattern. A mixed file is split here, by node id: the
  feature cases are experimental, its security cases are listed below.
- When unsure, leave a test core: wrongly core costs a red merge, which is
  today's behaviour; wrongly experimental loses the gate.
- ``@pytest.mark.core`` tests (scripts/test-affected's smoke set) are never
  experimental.

Patterns: a pattern without ``::`` matches a test file path; one with ``::``
matches the whole node id. ``*`` is the only wildcard (brackets are literal,
so ``[postgres]`` matches a parameter id). tests/test_experimental_surface.py
checks every pattern still matches a collected test.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache, cache

SURFACE_LIST = "kb/designs/alpha-supported-surface.md"


@dataclass(frozen=True)
class Surface:
    name: str
    section: str  # where the surface list places it
    paths: tuple[str, ...]


EXPERIMENTAL: tuple[Surface, ...] = (
    # -- Section 5 and 2: extensions ---------------------------------------
    Surface(
        "Extensions: software-kb, journalism-investigation, social, encyclopedia, zettelkasten",
        "5, 2 (`sw`, `investigation`, `social`, `wiki`, `zettel`)",
        (
            "extensions/*/tests/*",
            # Core-tree tests whose subject is an extension's behaviour.
            "tests/test_ji_edge_type_integration.py",
            "tests/test_orient_software.py",
            "tests/test_gates.py",  # software-kb's Definition of Ready / Done
        ),
    ),
    # -- Section 2 and 3: tasks --------------------------------------------
    Surface(
        "Tasks: `task` CLI group and `task_*` MCP tools",
        "2, 3",
        ("tests/test_task.py", "tests/test_task_*.py"),
    ),
    # -- Section 4: REST and the web UI -------------------------------------
    Surface(
        "REST (135 operations) and the web UI it serves",
        "4",
        (
            "tests/test_api_wikilinks.py",
            "tests/test_blocks_api.py",
            "tests/test_branding_endpoints.py",
            "tests/test_branding_service.py",
            "tests/test_endpoint_errors.py",
            "tests/test_entries_batch_read.py",
            "tests/test_link_discovery_endpoints.py",
            "tests/test_plugin_endpoints.py",
            "tests/test_qa_api.py",
            "tests/test_rest_put_echo.py",
            "tests/test_review_endpoints.py",
            "tests/test_server_write_embedding_debt.py",
            "tests/test_starred_entries.py",
            "tests/test_static_routes_with_a_built_dist.py",
            "tests/test_type_schemas_declared.py",
            "tests/test_web_clipper.py",
            "tests/test_settings.py::TestSettingsAPI::*",
            "tests/test_kb_commit.py::TestRESTCommitEndpoints::*",
            # test_rest_api.py's core-marked classes (TestKBEndpoints,
            # TestEntryEndpoints) are the app-factory smoke set and stay core.
            "tests/test_rest_api.py::TestCentralExceptionHandler::*",
            "tests/test_rest_api.py::TestSearchEndpoints::*",
            "tests/test_rest_api.py::TestTimelineEndpoints::*",
            "tests/test_rest_api.py::TestTagsAndActors::*",
            "tests/test_rest_api.py::TestAdminEndpoints::*",
        ),
    ),
    Surface(
        "Web UI, multi-user parts: collaboration, changes and review, usage tiers",
        "4",
        (
            "tests/test_collaboration_integration.py",
            "tests/test_collaboration_models.py",
            "tests/test_pending_changes.py",
            "tests/test_personal_kb.py",
            "tests/test_quota_service.py",
        ),
    ),
    Surface(
        "AI endpoints (`/api/ai/*`) and the LLM service behind them",
        "4",
        (
            "tests/test_ai_endpoints.py",
            "tests/test_ai_quota_enforcement.py",
            "tests/test_llm_service.py",
            "tests/test_llm_usage_service.py",
            "tests/test_llm_usage_endpoints.py",
            "tests/test_llm_rubric_evaluator.py",
        ),
    ),
    Surface(
        "Live updates (`/ws`)",
        "4",
        ("tests/test_websocket_delivery.py",),
    ),
    # -- Section 3: MCP beyond the small core --------------------------------
    Surface(
        "MCP prompts and resources",
        "3",
        ("tests/test_mcp_prompts.py", "tests/test_mcp_resources_session.py"),
    ),
    Surface(
        "MCP tools outside the core 15: finders, QA, bulk create, vocabulary, admin",
        "3",
        (
            "tests/test_mcp_finders.py",
            "tests/test_mcp_list_edge_types.py",
            "tests/test_kb_bulk_create_description.py",
            "tests/test_mcp_server.py::TestMCPQATools::*",
            "tests/test_mcp_server.py::TestKBRegistryAddDuplicateName::*",
            "tests/test_kb_commit.py::TestMCPCommitTools::*",
        ),
    ),
    # -- Section 5: backends and deployment ---------------------------------
    Surface(
        "Postgres backend",
        "5",
        (
            "tests/backends/test_postgres_*.py",
            "tests/backends/test_backend_conformance.py::*[postgres]",
        ),
    ),
    Surface(
        "Overlay backend and worktrees (ADR-0024, ADR-0044)",
        "5",
        ("tests/test_overlay_backend.py", "tests/test_worktree_service.py"),
    ),
    Surface(
        "Docker and one-click deploys (the demo's seed)",
        "5",
        ("tests/test_demo_seed_public_kbs.py",),
    ),
    # `.claude-plugin/plugin.json`: no test reads it.
    Surface("Claude Code plugin", "5", ()),
    # -- Section 2: experimental CLI groups ---------------------------------
    Surface(
        "`repo` CLI group and the repo service",
        "2",
        (
            "tests/test_repo_service.py",
            "tests/test_repo_endpoints.py",
            "tests/test_admin_cli.py::TestRepo*",
            "tests/test_cli_json_output.py::test_repo_*",
        ),
    ),
    Surface(
        "`auth` CLI group",
        "2",
        ("tests/test_cli_json_output.py::test_auth_*",),
    ),
    Surface(
        "`extension` CLI group",
        "2",
        ("tests/test_extension_commands.py", "tests/test_admin_cli.py::TestExtension*"),
    ),
    Surface(
        "`export` CLI group and the renderers",
        "2",
        (
            "tests/test_export_service.py",
            "tests/test_export_to_repo.py",
            "tests/test_collection_export.py",
            "tests/test_quartz_renderer.py",
            "tests/test_notebooklm_renderer.py",
            "tests/test_import_export.py::TestExportRoundTrip::*",
        ),
    ),
    Surface(
        "`collections` CLI group",
        "2",
        (
            "tests/test_collections.py",
            "tests/test_collection_query.py",
            "tests/test_collection_views.py",
            "tests/test_collections_plugin.py",
        ),
    ),
    # The protocol *type system* (tests/test_protocol*.py) is core (principle
    # 6); only the `protocol` CLI group is experimental, and no test drives it.
    Surface("`protocol` CLI group", "2", ()),
    Surface("`mcp-setup` (experimental until #582)", "2", ()),
)


# The kinds of security property acceptance 2 names, plus the output and
# request defences that are security properties by the same reasoning.
SECURITY_PROPERTIES = (
    "authorization",
    "read scoping",
    "containment",
    "credential handling",
    "characterization oracle",
    "output escaping and request forgery",
)
AUTHZ, SCOPE, CONTAIN, CRED, ORACLE, ESCAPE = SECURITY_PROPERTIES

# Every test of a security property, found by reading the files. Whole files
# first, then the security cases inside files that are otherwise experimental.
NEVER_EXPERIMENTAL: dict[str, str] = {
    # -- the characterization oracle (ADR-0037 theme 0) --
    "tests/characterization/*": ORACLE,
    # -- authorization --
    "tests/test_access_policy.py": AUTHZ,
    "tests/test_task_dependency_tools.py::test_dependency_tools_do_not_read_other_kb_without_access": AUTHZ,
    "tests/test_task_dependency_tools.py::test_blockers_match_dispatchable_scope[readable]": AUTHZ,
    "tests/test_task_dependency_tools.py::test_blockers_match_dispatchable_scope[unreadable]": AUTHZ,
    "tests/test_anonymous_and_missing_kb_writes.py": AUTHZ,
    "tests/test_api_authorization_coverage.py": AUTHZ,
    "tests/test_api_key_role_with_auth_enabled.py": AUTHZ,
    "tests/test_api_security.py": AUTHZ,
    "tests/test_api_tiers.py": AUTHZ,
    "tests/test_auth_bootstrap.py": AUTHZ,
    "tests/test_auth_user_management.py": AUTHZ,
    "tests/test_authz_authorize.py": AUTHZ,
    "tests/test_daily_endpoints.py": AUTHZ,  # a read-tier view never writes
    "tests/test_default_role_change_takes_effect.py": AUTHZ,
    "tests/test_deploy_templates_require_auth.py": AUTHZ,
    "tests/test_every_entry_point_passes_the_policy.py": AUTHZ,
    "tests/test_kb_access_control.py": AUTHZ,
    "tests/test_kb_permissions.py": AUTHZ,
    "tests/test_kb_policy_availability.py": AUTHZ,
    "tests/test_kb_scoped_writes.py": AUTHZ,
    "tests/test_kb_write_guard_body.py": AUTHZ,
    "tests/test_kb_write_guard_is_structural.py": AUTHZ,
    "tests/test_local_container_loopback.py": AUTHZ,
    "tests/test_mcp_routes.py": AUTHZ,  # SSE transport authentication
    "tests/test_mcp_tiers.py": AUTHZ,
    "tests/test_mcp_write_scoping.py": AUTHZ,
    "tests/test_read_cli.py": AUTHZ,  # pyrite-read exposes no write
    "tests/test_repo_kb_authorization.py": AUTHZ,
    "tests/test_repo_subscribe_never_adopts_existing_kb.py": AUTHZ,
    "tests/test_request_guard.py": AUTHZ,
    "tests/test_role_ladder_has_one_home.py": AUTHZ,
    "tests/test_settings_secret_authz.py": AUTHZ,
    "tests/test_untrusted_local_config.py": AUTHZ,
    "tests/test_task_claim_concurrency.py::*test_the_holder_rule_reads_the_file*": AUTHZ,
    "tests/test_repo_endpoints.py::*requires_github_token*": AUTHZ,
    "tests/test_repo_endpoints.py::*requires_token*": AUTHZ,
    "extensions/journalism-investigation/tests/test_mcp_tools.py::*no_tools_for_invalid_tier*": AUTHZ,
    # A read-only KB refuses a write, on every path that writes.
    "extensions/journalism-investigation/tests/test_promote_claim.py::*read_only_kb_refused*": AUTHZ,
    # A read-only KB takes no write from the investigation tools, MCP or CLI.
    "extensions/journalism-investigation/tests/test_bulk_tools_write_through_the_pipeline.py::*read_only*": AUTHZ,
    "extensions/journalism-investigation/tests/test_cli_writes_through_the_pipeline.py::TestAReadOnlyKBIsRefusedAndNothingIsWritten::*": AUTHZ,
    "tests/test_kb_bulk_create_description.py::*unavailable_kb_still_rejects_whole_batch*": AUTHZ,
    # finish requires the caller to hold the task; operators have an explicit override
    "tests/test_task_finish_walk.py::*hold*": AUTHZ,
    "tests/test_task_finish_walk.py::*override*": AUTHZ,
    # a cross-KB task dependency resolves only through the caller's read
    "tests/test_task_dispatchable.py::*cross_kb*": AUTHZ,
    "tests/test_task_dispatchable.py::*without_read*": AUTHZ,
    "tests/test_task_dispatchable.py::*readable_set*": AUTHZ,
    "tests/test_task_dispatchable.py::*registered_while*": AUTHZ,
    "tests/test_task_dispatchable.py::*colliding*": AUTHZ,
    "tests/test_task_dispatchable.py::*full_name_wins*": AUTHZ,
    "tests/test_task_dispatchable.py::*may_not_read*": AUTHZ,
    "tests/test_task_dispatchable.py::test_counts_cover_every_task_in_scope": AUTHZ,
    # park and unpark follow the holder rule task finish follows (#1688)
    "tests/test_task_park.py::*hold*": AUTHZ,
    "tests/test_task_park.py::*override*": AUTHZ,
    # A tier's tool list is what an HTTP MCP credential of that tier may call.
    "extensions/software-kb/tests/test_software_kb.py::*read_tier_no_write_tools*": AUTHZ,
    "extensions/software-kb/tests/test_software_kb.py::*read_tier_does_not_have*": AUTHZ,
    "extensions/software-kb/tests/test_software_kb.py::TestCreateBacklogItemRefusals::*": AUTHZ,
    "extensions/journalism-investigation/tests/test_mcp_tools.py::*read_tier_tools_registered*": AUTHZ,
    # The social extension's author-only edit rule.
    "extensions/social/tests/test_social.py::*blocks_non_author*": AUTHZ,
    "extensions/*/tests/test_*_on_engine.py::*": AUTHZ,
    "extensions/social/tests/test_social.py::*abort_on_permission_error*": AUTHZ,
    # A refusal keeps its status when the error class is not listed.
    "tests/test_rest_api.py::*falls_back_to_the_base_status*": AUTHZ,
    # -- read scoping --
    "tests/test_blank_kb_name_is_no_kb.py": SCOPE,
    "tests/test_entry_type_routes_read_scoped.py": SCOPE,
    "tests/test_ephemeral_kb_privacy_persists.py": SCOPE,
    "tests/test_kb_export_read_scoping.py": SCOPE,
    "tests/test_link_read_scope_mcp.py": SCOPE,
    "tests/test_link_read_scope_plugins.py": SCOPE,
    "tests/test_link_read_scope_rest.py": SCOPE,
    "tests/test_link_read_scope_storage.py": SCOPE,
    "tests/test_link_reads_pass_a_scope.py": SCOPE,
    # The overlay's `resolved` never names a KB the caller cannot read (#64).
    "tests/test_overlay_backend.py::TestOverlayResolved::test_other_kbs_holding_the_id_are_named_from_both_halves_and_only_readable_ones": SCOPE,
    "tests/test_overlay_backend.py::TestOverlayResolved::test_a_target_in_an_unreadable_kb_stays_unresolved_whichever_half_holds_it": SCOPE,
    # The overlay's list/count honor kb_names on both halves (#1373): entries
    # outside the caller's readable set must not leak through either half.
    "tests/test_overlay_backend.py::TestOverlayListEntries::test_kb_names_filters_both_halves": SCOPE,
    "tests/test_overlay_backend.py::TestOverlayCountEntries::test_kb_names_filters_count": SCOPE,
    "tests/test_mcp_read_scoping.py": SCOPE,
    "tests/test_mcp_sse_kb_policy.py": SCOPE,
    "tests/test_mcp_tool_registry_is_scoped.py": SCOPE,
    "tests/test_plugin_kb_scoping.py": SCOPE,
    "tests/test_private_kb_read_scoping.py": SCOPE,
    "tests/test_read_scope_queries.py": SCOPE,
    "tests/test_read_scoping_is_structural.py": SCOPE,
    "tests/test_stats_read_scoping.py": SCOPE,
    "tests/test_websocket_kb_policy_lifetime.py": SCOPE,
    "tests/test_websocket_scoping.py": SCOPE,
    "tests/test_websocket_delivery.py::*private_entry_reaches_granted_socket_only*": SCOPE,
    "tests/test_websocket_delivery.py::*reaches_unscoped_sockets_only*": SCOPE,
    "tests/test_llm_usage_service.py::*scopes_to_requested_user_only*": SCOPE,
    "extensions/journalism-investigation/tests/test_cross_kb_readable_set.py": SCOPE,
    "extensions/journalism-investigation/tests/test_single_kb_readable_set.py": SCOPE,
    "extensions/journalism-investigation/tests/test_dedup.py::*readable*": SCOPE,
    "extensions/software-kb/tests/test_software_kb.py::TestBacklogDependencies::test_unreadable_blocker_remains_unknown_and_unresolved": SCOPE,
    "extensions/software-kb/tests/test_sw_readable_set.py": SCOPE,
    "extensions/software-kb/tests/test_adr_listing.py::test_mcp_adrs_are_numbered_and_show_standing_relations": SCOPE,
    "extensions/software-kb/tests/test_adr_listing.py::test_mcp_adrs_do_not_reveal_unreadable_link_sources": SCOPE,
    "extensions/encyclopedia/tests/test_encyclopedia.py::TestWikiListsNarrowToTheReadableSet::*": SCOPE,
    "extensions/social/tests/test_social.py::TestReadableSetFiltering::*": SCOPE,
    "extensions/zettelkasten/tests/test_zettelkasten.py::TestInboxNarrowsToTheReadableSet::*": SCOPE,
    "tests/test_mcp_resources_session.py::TestResourcesAreScopedOverARealSession::*": SCOPE,
    # Restricted sources stay out of a public export; a demo upgrade never
    # makes a KB public that its kb.yaml or operator made private.
    "tests/test_notebooklm_renderer.py::*restricted_sources*": SCOPE,
    "tests/test_collection_export.py::*source_redaction*": SCOPE,
    "tests/test_collection_export.py::*source_public*": SCOPE,
    "extensions/journalism-investigation/tests/test_export_pack.py::*test_source_redaction*": SCOPE,
    "extensions/journalism-investigation/tests/test_export_pack.py::*redacted_sources*": SCOPE,
    "tests/test_demo_seed_public_kbs.py::*default_role_wins*": SCOPE,
    # -- containment of paths and names inside their root --
    "tests/test_config_isolation.py": CONTAIN,
    "tests/test_entry_id_path_safety.py": CONTAIN,
    "tests/test_entry_version_integrity.py": CONTAIN,
    "tests/test_ephemeral_kb_name_is_not_a_path.py": CONTAIN,
    "tests/test_find_file_stays_inside_the_kb.py": CONTAIN,
    "tests/test_git_ref_arguments.py": CONTAIN,  # a caller's name is never a git option
    "tests/test_version_service.py": CONTAIN,  # commit ids validated, foreign commits refused
    "tests/test_export_service.py::TestPathTraversalPrevention::*": CONTAIN,
    "tests/test_export_service.py::*does_not_inject_fields*": CONTAIN,
    "tests/test_quartz_renderer.py::*traversal*": CONTAIN,
    "tests/test_quartz_renderer.py::*absolute_path*": CONTAIN,
    "tests/test_quartz_renderer.py::*index_links_each_section_to_the_folder_actually_written*": CONTAIN,
    "tests/test_notebooklm_renderer.py::*traversal*": CONTAIN,
    "tests/test_notebooklm_renderer.py::*absolute_path*": CONTAIN,
    # Git acts on the repository it was told to, not one a parent process leaked.
    "tests/test_worktree_service.py::TestGitServiceEnvIsolation::*": CONTAIN,
    "tests/test_branding_endpoints.py::*traversal*": CONTAIN,
    "tests/test_branding_endpoints.py::TestBrokenBrandingDoesNotLeakOnPublicRoutes::*": ESCAPE,
    "tests/test_branding_service.py::*traversal*": CONTAIN,
    # Publish and the pending-changes read never take a failed or unreadable
    # repository or status for a clean tree, see every changed name, and
    # report what a publish left out: the KB's git state answered as it is.
    "tests/test_pending_changes.py::TestAStatusFailureIsNeverACleanTree::*": CONTAIN,
    "tests/test_pending_changes.py::TestAListingThatCannotBeReadIsNeverClean::*": CONTAIN,
    "tests/test_pending_changes.py::TestAChangeIsSeenWhateverItsName::*": CONTAIN,
    "tests/test_pending_changes.py::TestAPublishReportsWhatItLeftOut::*": CONTAIN,
    "tests/test_pending_changes.py::TestARepositoryCheckThatFailsIsNeverClean::*": CONTAIN,
    "tests/test_pending_changes.py::test_an_unparseable_record_fails_*": CONTAIN,
    "tests/test_pending_changes.py::test_rest_*": CONTAIN,
    "tests/test_pending_changes.py::test_a_folder_outside_git_has_no_changes": CONTAIN,
    "tests/test_pending_changes.py::test_publish_outside_git_raises_the_commit_s_refusal": CONTAIN,
    "tests/test_pending_changes.py::test_no_changes_is_never_built_from_an_unread_status": CONTAIN,
    "tests/test_pending_changes.py::test_get_status_counts_a_nested_repository_*": CONTAIN,
    "tests/test_pending_changes.py::test_in_repository_answers_three_ways": CONTAIN,
    # -- credential handling --
    "tests/test_auth_endpoints.py": CRED,
    "tests/test_auth_service.py": CRED,
    "tests/test_auth_service_oauth.py": CRED,
    "tests/test_github_token_storage.py": CRED,
    "tests/test_mcp_sse_session.py": CRED,
    "tests/test_oauth_providers.py": CRED,
    "tests/test_oauth_state_binding.py": CRED,
    "tests/test_save_config_keeps_environment_out.py": CRED,
    "tests/test_security_ip_privacy.py": CRED,
    "tests/test_security_token_encryption.py": CRED,
    "tests/test_session_cap_concurrency.py": CRED,
    "tests/test_user_service.py": CRED,
    "tests/test_websocket_credential_lifetime.py": CRED,
    "tests/test_branding_service.py::*omits_secrets*": CRED,
    # -- output escaping and request forgery --
    "tests/test_clipper.py": ESCAPE,  # SSRF defence for the web clipper
    "tests/test_repo_error_disclosure.py": ESCAPE,  # no git stderr or server paths
    "tests/test_git_error_disclosure.py": ESCAPE,  # GitService stderr sanitisation & classification
    "tests/test_spa_csp_headers.py": ESCAPE,
    "tests/test_web_clipper.py::*strips_scripts*": ESCAPE,
    # An error body carries the public message, never the raw exception.
    "tests/test_rest_api.py::*public_message_replaces_str_exc*": ESCAPE,
    "extensions/social/tests/test_social.py::*public_message_not_the_raw_detail*": ESCAPE,
    "tests/test_rest_api.py::*domain_error_maps_to_status_and_shape*": ESCAPE,  # no traceback
    "tests/test_mcp_prompts.py::*broken_branding_yaml_is_a_refusal*": ESCAPE,  # no server path
}


# -- The gate decides, not a name (#657 review) --------------------------------
#
# Name patterns rescue the security cases we found; they cannot rescue one
# written tomorrow in an experimental file. So the default is the gate's:
# tests/test_experimental_surface.py fails when an experimental test's body
# touches this vocabulary and the test is in neither NEVER_EXPERIMENTAL nor
# REVIEWED_EXPERIMENTAL below. (Listing the experimental cases of every mixed
# file instead would not cover a file that becomes mixed later.)
SECURITY_VOCABULARY = re.compile(
    r"is_relative_to|is_absolute|absolute.path|outside|private|read_only|readable"
    r"|redact|restricted|travers|\.\./|\b40[13]\b|forbidden|unauthori[sz]|permission"
    r"|secret|password|credential|bearer|github_token|xss|<script|javascript:"
    r"|injection|leak|default_role|read_tier|requires_kb_tier|escape",
    re.IGNORECASE,
)
# Plumbing that names the vocabulary without testing it: an explicitly
# unscoped read, a test helper that injects a mock.
_NOT_VOCABULARY = re.compile(r"readable_kbs=UNSCOPED|_inject_llm")


def touches_security(source: str) -> bool:
    return SECURITY_VOCABULARY.search(_NOT_VOCABULARY.sub("", source)) is not None


# Experimental tests that touch the vocabulary and are not security tests,
# each with the reason. Patterns as above (node ids without parameters).
_FIXTURE_LEAK = "journalism data about a leak (a document classification), not a disclosure check"
_PUBLIC_FIXTURE = "builds a public KB (default_role: read) as fixture; tests rendering, not access"
_IN_READ_TIER = "asserts a tool IS offered at the read tier (feature), not that one is withheld"
_JSONLD = "parses the page's JSON-LD block for SEO fields; escaping is TestXSSPrevention"
# A MagicMock KB config is truthy everywhere, read_only included: the mock
# says read_only = False so the export runs at all.
_WRITABLE_MOCK = (
    "a mock KB config marked read_only = False so the operation runs; no security property"
)

REVIEWED_EXPERIMENTAL: dict[str, str] = {
    "tests/test_task_dependency_tools.py::test_blockers_match_dispatchable_scope": (
        "The missing, resolved and cycle cases check graph parity in one KB. "
        "The readable and unreadable cases are individually gated under AUTHZ."
    ),
    "tests/test_task_dag.py::TestGetBlockedBy::test_returns_transitive_dependencies": (
        "single-KB scope is required setup, child-2 includes direct blockers and transitive dep-c"
    ),
    "tests/test_task_dag.py::TestGetBlockedBy::test_no_dependencies": (
        "single-KB scope is required setup, dep-c has no blockers"
    ),
    "tests/test_task_dag.py::TestGetBlockedBy::test_single_dependency": (
        "single-KB scope is required setup, child-1 has only dep-a as a blocker"
    ),
    "tests/test_task_dag.py::TestCriticalPath::test_finds_longest_blocking_chain": (
        "single-KB scope is required setup, the longer branch includes dep-b and dep-c"
    ),
    "tests/test_task_dag.py::TestCriticalPath::test_no_path_for_leaf": (
        "single-KB scope is required setup, leaf dep-c has an empty critical path"
    ),
    "tests/test_task_dag.py::TestCriticalPath::test_handles_cycle_gracefully": (
        "single-KB scope is required setup, the dep-b / dep-c cycle terminates and returns a list"
    ),
    "tests/test_export_service.py::TestExportKBToDirectory::*": _WRITABLE_MOCK,
    "tests/test_export_service.py::TestCommitKB::*": _WRITABLE_MOCK,
    "tests/test_export_service.py::TestPushKB::*": _WRITABLE_MOCK,
    "extensions/journalism-investigation/tests/test_claim_entry.py::TestClaimEntry::test_round_trip": _FIXTURE_LEAK,
    "extensions/journalism-investigation/tests/test_entity_types.py::TestDocumentSourceEntry::test_round_trip": _FIXTURE_LEAK,
    "extensions/journalism-investigation/tests/test_entity_types.py::TestDocumentSourceEntry::test_classification_values": _FIXTURE_LEAK,
    "extensions/journalism-investigation/tests/test_event_types.py::TestInvestigationEventEntry::*": _FIXTURE_LEAK,
    "extensions/journalism-investigation/tests/test_evidence_entry.py::TestEvidenceEntry::test_round_trip": _FIXTURE_LEAK,
    "extensions/journalism-investigation/tests/test_mcp_write_integration.py::TestLogSourceRoundTrip::test_log_source_and_query": _FIXTURE_LEAK,
    "extensions/journalism-investigation/tests/test_mcp_write_integration.py::TestEvidenceChainRoundTrip::test_full_evidence_chain": _FIXTURE_LEAK,
    "extensions/journalism-investigation/tests/test_export_pack.py::TestBuildInvestigationPack::test_source_no_redaction": "redaction switched off shows sources: the feature's default, the redaction itself is in the gate",
    "extensions/journalism-investigation/tests/test_ownership_chains.py::TestMaxDepthLimit::test_depth_limit_stops_traversal": "graph traversal depth, not a path leaving a root",
    "extensions/journalism-investigation/tests/test_promote_claim.py::TestDryRunMatchesRealRunRefusal::test_invalid_enum_endpoint_field_refused_the_same_way_by_both": "an enum value 'outside' the schema; dry-run parity of a schema refusal",
    "extensions/software-kb/tests/test_software_kb.py::TestFlowToolRegistration::test_read_tier_has_*": _IN_READ_TIER,
    "extensions/software-kb/tests/test_software_kb.py::TestContextForItemCLI::test_rich_output_format": "'human-readable' output format",
    "extensions/software-kb/tests/test_software_kb.py::TestBacklogSortAndFilter::test_filter_by_epic": "an item titled 'Outside Epic'; a filter",
    "extensions/zettelkasten/tests/test_zettelkasten.py::TestPreset::test_preset_structure": "the preset's declared policies; KB policy enforcement is tested in the gate",
    "tests/backends/test_postgres_engine_driver.py::test_*": "a database URL's password survives driver normalization: URL parsing, no secret is exposed or stored",
    "tests/test_gates.py::test_*_in_read_tier": _IN_READ_TIER,
    "tests/test_kb_commit.py::TestRESTCommitEndpoints::test_commit_endpoint_records_readable_version": "a commit records a version that can be read back; not access",
    "tests/test_pending_changes.py::TestPublishChanges::test_publish_records_a_readable_version": "a publish records a version that can be read back; not access",
    "tests/test_pending_changes.py::TestPublishChanges::test_publish_no_remote_reports_real_git_error": "redaction must NOT hide an ordinary git error: precision of messages, the disclosure guard is test_repo_error_disclosure",
    "tests/test_mcp_resources_session.py::TestResourcesReadOverARealSession::test_kbs_list": "an unscoped session lists every KB by design; the scoped session is TestResourcesAreScopedOverARealSession",
    "tests/test_notebooklm_renderer.py::TestSourceRendering::test_full_mode_renders_all_sources": "full mode is the operator's explicit choice to include all sources; public and redact modes are in the gate",
    "tests/test_personal_kb.py::TestUsageTierConfig::*": "usage-tier config defaults (allow_private_repos); a quota, not access",
    "tests/test_personal_kb.py::TestMigrationV10::test_migration_adds_usage_tier_column": "a migration's table DDL names password_hash; tests the new column",
    "tests/test_repo_endpoints.py::TestFork::test_fork_success": "a stub token is set to reach the success path",
    "tests/test_repo_endpoints.py::TestCreatePR::test_pr_success": "a stub token is set to reach the success path",
    "tests/test_static_routes_with_a_built_dist.py::test_a_reserved_prefix_and_everything_under_it_is_404_never_the_spa": "routing: a reserved prefix is a 404, with or without a credential; no access decision",
    "tests/test_demo_seed_public_kbs.py::test_seeded_kbs_are_public": "the demo seed opens its KBs on purpose; which KBs a deploy opens is the operator's choice, read back through the policy, not the policy itself",
    "tests/test_task_cli_create_fields.py::test_conductor_desk_recipe_creates_a_task_in_one_step": "a tag named 'outside'",
    "tests/test_task_service.py::TestListTasks::test_list_preserves_priority": "'readable' in a docstring; priority round-trip",
    "tests/test_task_start.py::test_start_refuses_a_file_its_type_cannot_load_before_the_compare_and_set": "an unloadable file (ADR-0042 8a), a data-integrity refusal; no access decision. tests/test_unloadable_file_is_never_written.py pins it for task start too",
    "tests/test_task_priority_type.py::test_a_row_holding_a_string_a_word_or_nothing_reads_as_an_int": "passes readable_kbs=None (unscoped) on direct service calls; the test checks priority typing, no access decision",
    "extensions/encyclopedia/tests/test_protect_assess_write.py::test_protect_writes_the_level_to_the_file_and_index": (
        "asserts a protect write lands on disk and in the index; readable_kbs scopes the read-back to the one test KB, an argument the call must pass, not an access decision"
    ),
    "tests/test_repo_service.py::TestSync::test_sync_subpath_matches_whole_path_components": "the GitHub token is mocked to None so the sync runs offline; the test checks subpath matching, not credentials",
}


def reviewed_reason(nodeid: str) -> str | None:
    base = nodeid.split("[", 1)[0]
    for pattern, reason in REVIEWED_EXPERIMENTAL.items():
        if matches(base, pattern):
            return reason
    return None


def wholly_experimental_file(path: str) -> bool:
    """Every test in ``path`` is experimental, by the mapping alone: a
    file-level experimental pattern matches it and no security entry names
    it or a case inside it. Only such a file may fail to collect without
    stopping the core (conftest.py)."""
    if not any(matches(path, p) for s in EXPERIMENTAL for p in s.paths if "::" not in p):
        return False
    return not any(matches(path, p.split("::", 1)[0]) for p in NEVER_EXPERIMENTAL)


@cache
def _compile(pattern: str) -> re.Pattern[str]:
    return re.compile(".*".join(re.escape(part) for part in pattern.split("*")) + r"\Z")


def matches(nodeid: str, pattern: str) -> bool:
    """Does ``pattern`` select the test ``nodeid``? See the module docstring."""
    subject = nodeid if "::" in pattern else nodeid.split("::", 1)[0]
    return _compile(pattern).match(subject) is not None


@cache
def _patterns_for(path: str, security: bool) -> tuple[str, ...]:
    """The patterns of ``NEVER_EXPERIMENTAL`` or ``EXPERIMENTAL`` that can select a test of the file ``path``.

    Asked once per file and not once per test: the root conftest classifies
    every collected test in every worker, and trying every pattern on each took
    2 s of each worker's start (#2695)."""
    patterns = NEVER_EXPERIMENTAL if security else [p for s in EXPERIMENTAL for p in s.paths]
    return tuple(p for p in patterns if matches(path, p.split("::", 1)[0]))


def is_security(nodeid: str) -> bool:
    return any(matches(nodeid, p) for p in _patterns_for(nodeid.split("::", 1)[0], True))


def is_experimental(nodeid: str) -> bool:
    """The one decision the root conftest applies to every collected test."""
    if is_security(nodeid):
        return False
    return any(matches(nodeid, p) for p in _patterns_for(nodeid.split("::", 1)[0], False))
