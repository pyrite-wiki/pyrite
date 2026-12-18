"""Every MCP tool is scoped to the KBs its caller may read -- structurally.

The REST side has `tests/test_read_scoping_is_structural.py`, which walks the
app's route table and fails on any `/api` route without a scoping dependency.
That walk **cannot see `/mcp`**: it is a `Mount`, a whole sub-application with
no FastAPI `dependant` tree, so it is recorded in that file's
`UNREACHABLE_BY_THIS_WALK` rather than reviewed. This file is the mechanism
that covers it (#201, criterion 8).

**What this gate walks instead: the tool registry.** MCP has no per-tool
dependency graph either. What it does have is `PyriteMCPServer.tools` -- a
registry of every tool, core *and plugin*, with its declared JSON input
schema -- and exactly one runtime chokepoint they all pass through,
`_dispatch_tool`. So the gate reads each tool's schema, collects the
parameters by which a caller can name a KB, and asserts each one is a name
`_dispatch_tool` actually checks.

**The failure this prevents.** A new tool -- or a new plugin's tool -- that
takes its KB under a name nobody added to the chokepoint would serve private
KB content to a scoped caller and every behavioural test would still pass,
because no test names a tool that does not exist yet. That is precisely how
`/mcp` came to be the one KB-content surface with no scoping at all. This is
the MCP counterpart of `KB_PARAM_NAMES` pinning the REST resolver.

**Two halves, as on the REST side.** `KB_BEARING_PARAMETERS` is the set of
parameter names that name a KB; the gate fails if a tool declares a
KB-looking parameter outside it (a *new name* nobody wired up), and fails
if the chokepoint stops checking one that is in it (scoping *removed*).
`CROSS_KB_TOOLS` covers the other shape: a tool that takes no KB parameter
at all spans every KB by construction, so it must filter by the readable
set instead of refusing. Each entry carries a reason, exactly like
`ALLOWLIST` in the REST file -- an entry without one is a hole nobody can
review.
"""

import re
import tempfile
from pathlib import Path

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.server.mcp_server import PyriteMCPServer

TIERS = ("read", "write", "admin")

# Parameter names by which a caller can name a KB. `_dispatch_tool` must
# check **every** value found under these names -- not the first -- so that
# naming a readable KB alongside a private one buys nothing (the
# `_resolve_kb_names` rule from #180).
#
# `kb_names` is plural -- a *list* of KB names, on the
# journalism-investigation plugin's `investigation_search_all` and
# `investigation_find_duplicates`. This gate is what found it: the spike's
# hand inventory classified tools by `kb_name`/`kb` and missed it entirely,
# which is the whole argument for enumerating the registry rather than
# trusting a list.
KB_BEARING_PARAMETERS = {
    "kb_name",
    "kb",
    "source_kb",
    "target_kb",
    "center_kb",
    "kb_names",
    # the find_connections prompt names a KB per entry (#528)
    "kb_a",
    "kb_b",
}

# Parameters whose name contains "kb" but which do not name a KB. Listed so
# the heuristic below stays sharp: without this, the gate either fires on
# them forever or has to be loosened until it stops catching real ones.
NOT_KB_NAMES = {
    "kb_type": "a KB *type* (generic/software/...), not a KB name -- kb_registry_add",
}

# Tools that declare no KB-bearing parameter at all. Each therefore spans
# every KB by construction and cannot be covered by refusing a named KB: it
# must *filter* to the readable set instead. EVERY entry carries a reason,
# and says which of the two it is. A tool that serves KB content and neither
# refuses nor filters does not belong here -- scope it.
CROSS_KB_TOOLS: dict[str, str] = {
    # -- filters: takes the readable set and narrows its own results -------
    "kb_list": (
        "filters. Spans every KB: returns the KB inventory itself, where the "
        "listing *is* the leak -- the spike's live run had it naming "
        "private-kb to a plain read-tier peer."
    ),
    "kb_batch_read": (
        "filters. Names its KBs inside the `entries` array, not by a KB "
        "parameter, so the chokepoint cannot see them. Unreadable pairs are "
        "dropped into the existing not_found list -- an *error* would itself "
        "reveal that the KB exists."
    ),
    "kb_stats": (
        "filters. Spans every KB: per-KB rows and totals (entries, tags, "
        "links, type counts), via IndexManager.get_index_stats(kb_names=...) "
        "-- the same scoping as REST's /api/stats, so a private KB adds "
        "neither its name nor its rows."
    ),
    "social_reputation": (
        "filters. Spans every KB: a user's score is summed from votes on "
        "their entries and per-KB log adjustments, so a private KB's votes "
        "are derived data from it; narrowed with kb_scope_clause, and log "
        "rows with no KB count only for an unscoped caller."
    ),
    "kb_index_job_status": (
        "filters. Spans every KB: active index job listings and single-job "
        "lookups filter to the caller's readable KBs (whole-index jobs with "
        "kb_name=None and private KB jobs are withheld from scoped callers)."
    ),
    # -- serves no KB content ----------------------------------------------
    "kb_registry_add": "serves no KB content: admin-tier KB registration.",
    "kb_registry_remove": "serves no KB content: admin-tier KB registration.",
    # These two read the KB they name (`name`): reindex rebuilds its index from
    # its files, health parses every one. The per-KB check cannot see
    # `name`, so "serves no KB content" holds only for callers it judges: none
    # reaches the admin tier (`test_no_per_kb_principal_is_bound_to_the_admin_tier`).
    "kb_registry_reindex": (
        "serves no KB content to any caller the per-KB check judges: admin tier only, "
        "unscoped callers only. Rebuilds the index of the KB named in `name`."
    ),
    "kb_registry_health": (
        "serves no KB content to any caller the per-KB check judges: admin tier only, "
        "unscoped callers only. Parses every file of the KB named in `name`."
    ),
}

# Tools whose KB parameter is **optional**: they name a KB when given one
# (the chokepoint refuses it if unreadable) but span every KB when it is
# omitted. That second case is not covered by refusing a name, so each must
# either filter or be refused outright for a scoped caller.
#
# `_dispatch_tool` fails closed here: a scoped caller that names no KB and
# reaches a handler which cannot filter is refused, rather than served
# across the whole index. An unscoped caller -- global admin, operator API
# key, local stdio -- is unaffected.
# This list is longer than the spike expected, and that is the finding. The
# spike classified tools by whether they *declare* a KB parameter and
# measured 63 of 70 read-tier tools as "covered by the chokepoint". But 45
# plugin tools declare `kb_name` **without requiring it**, and with it
# omitted they span the whole index: `sw_board` shows every KB's backlog,
# `wiki_stubs` every KB's stubs, `investigation_entities` every KB's
# entities. Declaring a KB parameter is not the same as being scoped by one.
#
# Their handlers live in extensions/, outside this theme's footprint, so
# they are refused rather than filtered. Giving each a readable set is the
# follow-up; refusing is what makes 0.24.2 safe without touching six
# extensions in a security release.
_PLUGIN_REFUSAL = (
    "refused for a scoped caller. Declares `kb_name` but does not require "
    "it, so it spans every KB when omitted, and its handler in {module} "
    "takes no readable set. Filtering it means widening that plugin, which "
    "is outside #201's footprint; refused meanwhile so it cannot serve "
    "across KBs the caller may not read."
)

OPTIONAL_KB_TOOLS: dict[str, str] = {
    "kb_timeline": (
        "filters. Optional kb_names narrows readable KBs; omission uses the caller's "
        "readable set via KBService.get_timeline(kb_names=...)."
    ),
    # -- core, admin tier ---------------------------------------------------
    # Unreachable by a scoped caller in practice: the admin tier is only
    # served to a caller whose global role is "admin", and a global admin is
    # unscoped (readable_kbs is None). Listed because that reasoning is a
    # property of the tier model, which could change, and the gate should
    # notice if it does.
    "kb_index_sync": (
        "refused for a scoped caller. Admin tier, and reachable only by a "
        "global admin, who is unscoped -- so the refusal is unreachable "
        "today. Syncs every KB when kb_name is omitted."
    ),
    "kb_manage": (
        "refused for a scoped caller. Admin tier, same reasoning as "
        "kb_index_sync; its `discover` action lists KBs on disk."
    ),
    # -- plugins ------------------------------------------------------------
    **{
        name: _PLUGIN_REFUSAL.format(module=module)
        for module, names in {
            "extensions/journalism-investigation": (
                # The write-path tools keep the fail-closed listing: a caller
                # who may write a KB can read it, so the tier guard covers the
                # read. The cross-KB and single-KB read tools filter by the
                # readable set now. These declare `default_kb`:
                # with no KB named, the dispatcher names the first
                # investigation KB the caller may read and checks it like a
                # named one; the refusal below is for a caller with none.
                "investigation_bulk_edges",
                "investigation_create_claim",
                "investigation_create_entity",
                "investigation_create_event",
                "investigation_ftm_import",
                "investigation_log_source",
                "investigation_start",
            ),
        }.items()
        for name in names
    },
}


@pytest.fixture(scope="module")
def servers():
    """One real `PyriteMCPServer` per tier, with plugin tools registered.

    Plugins are the reason this gate exists in this form: 40 of 41 read-tier
    plugin tools declare a primary `kb_name`/`kb`, so an extension shipping
    an unscoped tool is a live risk, and only a walk over the real registry
    sees it.
    """
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        (tmp / "gate-kb").mkdir()
        config = PyriteConfig(
            knowledge_bases=[KBConfig(name="gate-kb", path=tmp / "gate-kb", kb_type="generic")],
            settings=Settings(index_path=tmp / "index.db"),
        )
        built = {t: PyriteMCPServer(config=config, tier=t) for t in TIERS}
        try:
            yield built
        finally:
            for s in built.values():
                s.close()


def _declared_parameters(meta):
    return set((meta.get("inputSchema") or {}).get("properties", {}) or {})


def _claiming(kind):
    """Every listed tool whose reason opens with this claim.

    Each entry in either list says which of three things it is -- "filters",
    "serves no KB content", or "refused for a scoped caller" -- and the tests
    below hold it to that claim against the code, so the reason is enforced
    rather than decorative.
    """
    return {
        name
        for name, reason in (*CROSS_KB_TOOLS.items(), *OPTIONAL_KB_TOOLS.items())
        if reason.startswith(kind)
    }


def _optional_kb_tools(servers):
    """Tools whose KB parameter is declared but not required: they span every
    KB when the caller omits it.

    Not a tool that declares ``locates_entry``: its ``kb_name`` is optional so
    the dispatcher can fill it, and the dispatcher never calls its handler
    without a named KB -- the one readable KB that holds the id, or a refusal
    (#1310, ``tests/test_plugin_mcp_tools_locate_ids.py``)."""
    found = {}
    for _tier, name, meta in _all_tools(servers):
        if meta.get("locates_entry"):
            continue
        schema = meta.get("inputSchema") or {}
        props = set(schema.get("properties") or {})
        required = set(schema.get("required") or [])
        if (props & KB_BEARING_PARAMETERS) and not (required & KB_BEARING_PARAMETERS):
            found[name] = meta
    return found


def _all_tools(servers):
    """(tier, tool name, meta) for every tool at every tier."""
    for tier in TIERS:
        for name, meta in servers[tier].tools.items():
            yield tier, name, meta


def test_no_tool_names_a_kb_by_a_parameter_the_chokepoint_ignores(servers):
    """The gate proper: a KB-bearing parameter name nobody wired up.

    A tool taking its KB as, say, `knowledge_base` or `kb_id` would sail
    past `_dispatch_tool`'s check and serve private content. Fails here
    instead of shipping.
    """
    unknown = {}
    for tier, name, meta in _all_tools(servers):
        for param in _declared_parameters(meta):
            if param in KB_BEARING_PARAMETERS or param in NOT_KB_NAMES:
                continue
            if _kb_looking(param):
                unknown.setdefault(param, []).append(f"{tier}:{name}")
    assert not unknown, (
        "tools declare KB-bearing parameters that _dispatch_tool does not "
        f"check: {unknown}. Either add the name to KB_BEARING_PARAMETERS *and* "
        "to pyrite.server.mcp_server.KB_ARGUMENT_NAMES so the chokepoint "
        "enforces it, or record it in NOT_KB_NAMES with a reason if it does "
        "not name a KB."
    )


def test_the_chokepoint_checks_every_name_this_file_claims():
    """`KB_BEARING_PARAMETERS` above is the contract the previous test
    enforces; here it is checked against the chokepoint itself, so the two
    cannot drift apart silently. The REST counterpart is
    `test_the_resolver_reads_every_location_this_file_claims`."""
    from pyrite.server.mcp_server import KB_ARGUMENT_NAMES

    assert set(KB_ARGUMENT_NAMES) == KB_BEARING_PARAMETERS


def test_every_kb_content_tool_either_names_a_kb_or_is_a_listed_cross_kb_tool(servers):
    """A tool with no KB parameter spans every KB, so refusing a named KB
    cannot cover it -- it must filter, and it must be listed here saying so."""
    unlisted = sorted(
        {
            f"{tier}:{name}"
            for tier, name, meta in _all_tools(servers)
            if not (_declared_parameters(meta) & KB_BEARING_PARAMETERS)
            and name not in CROSS_KB_TOOLS
        }
    )
    assert not unlisted, (
        f"tools that name no KB and are not listed as cross-KB tools: {unlisted}. "
        "Such a tool spans every KB by construction: filter it by the readable "
        "set and add it to CROSS_KB_TOOLS with a reason."
    )


CLAIMS = ("filters", "serves no KB content", "refused for a scoped caller")


def test_every_optional_kb_tool_either_filters_or_is_listed_as_refused(servers):
    """The subtle half of this work, and the one a behavioural test misses.

    A tool that *declares* `kb_name` looks scoped -- the chokepoint refuses
    an unreadable value. But the schemas make it optional on 20-odd tools,
    and with it omitted they span the whole index: `kb_get` walked every KB
    in config order, `kb_read_body` served body text from wherever it
    landed, `list_edge_types` named every KB and counted its entries. Each
    must take the readable set, or be listed in OPTIONAL_KB_TOOLS as refused.
    """
    import inspect

    from pyrite.server.mcp_server import READABLE_KBS_KWARG

    server = servers["admin"]
    unhandled = []
    for name in sorted(_optional_kb_tools(servers)):
        if name in OPTIONAL_KB_TOOLS or name in CROSS_KB_TOOLS:
            continue
        params = inspect.signature(server.tools[name]["handler"]).parameters
        if READABLE_KBS_KWARG not in params:
            unhandled.append(name)
    assert not unhandled, (
        f"tools whose KB parameter is optional, so they span every KB when it "
        f"is omitted, and whose handler cannot filter: {unhandled}. Give each a "
        f"`{READABLE_KBS_KWARG}` keyword and apply it, or list it in "
        "OPTIONAL_KB_TOOLS with a reason."
    )


def test_optional_kb_entries_are_not_stale(servers):
    live = set(_optional_kb_tools(servers))
    gone = sorted(n for n in OPTIONAL_KB_TOOLS if n not in live)
    assert not gone, (
        f"listed optional-KB tools that no longer exist or no longer have an "
        f"optional KB parameter: {gone}"
    )


def test_cross_kb_entries_all_carry_a_reason_that_makes_a_checkable_claim():
    """An entry without a reason is a hole nobody can review -- and a reason
    that does not say *which* of the three things the tool is cannot be
    held to anything. Each must open with one of CLAIMS, which the tests
    above then enforce against the code."""
    listed = {**CROSS_KB_TOOLS, **OPTIONAL_KB_TOOLS}
    missing = [name for name, reason in listed.items() if not (reason or "").strip()]
    assert not missing, f"listed tools with no reason: {missing}"

    vague = sorted(name for name, reason in listed.items() if not reason.startswith(CLAIMS))
    assert not vague, (
        f"cross-KB reasons that open with no checkable claim: {vague}. Begin "
        f"each with one of {CLAIMS}."
    )


def test_cross_kb_list_has_no_stale_entries(servers):
    """A listed tool that no longer exists -- or that has since grown a KB
    parameter -- must leave the list, so it stays an honest inventory."""
    live = {}
    for _tier, name, meta in _all_tools(servers):
        live[name] = _declared_parameters(meta)
    gone = sorted(n for n in CROSS_KB_TOOLS if n not in live)
    now_named = sorted(n for n in CROSS_KB_TOOLS if n in live and (live[n] & KB_BEARING_PARAMETERS))
    assert not gone, f"listed cross-KB tools that no longer exist: {gone}"
    assert not now_named, (
        f"listed cross-KB tools that now declare a KB parameter -- remove them: {now_named}"
    )


def test_not_kb_names_entries_all_carry_a_reason_and_still_exist(servers):
    missing = [n for n, reason in NOT_KB_NAMES.items() if not (reason or "").strip()]
    assert not missing, f"NOT_KB_NAMES entries with no reason: {missing}"

    declared = set()
    for _tier, _name, meta in _all_tools(servers):
        declared |= _declared_parameters(meta)
    stale = sorted(n for n in NOT_KB_NAMES if n not in declared)
    assert not stale, (
        f"NOT_KB_NAMES lists parameters no tool declares any more: {stale}. "
        "Remove them, or the exemption outlives what it exempted."
    )


def test_the_cross_kb_filtering_handlers_actually_accept_the_readable_set(servers):
    """A cross-KB tool that *says* it filters must have a handler that can.

    `_dispatch_tool` hands the readable set only to handlers that declare
    they take it. A listed tool whose handler does not accept the keyword is
    silently unfiltered -- the listing above would be a claim with nothing
    behind it.
    """
    import inspect

    from pyrite.server.mcp_server import READABLE_KBS_KWARG

    server = servers["admin"]
    not_wired = []
    for name in sorted(_claiming("filters")):
        handler = server.tools[name]["handler"]
        params = inspect.signature(handler).parameters
        if READABLE_KBS_KWARG not in params:
            not_wired.append(name)
    assert not not_wired, (
        f"cross-KB tools listed as filtering whose handler cannot receive the "
        f"readable set: {not_wired}. Give the handler a "
        f"`{READABLE_KBS_KWARG}: set[str] | None = None` keyword, or change its "
        "reason in CROSS_KB_TOOLS to say why it needs none."
    )


@pytest.mark.control(
    reason="edited for #1758 only to send keys the tool declares; tests its own property"
)
def test_tools_listed_as_refused_are_actually_refused(servers):
    """Fail closed, proven. A tool listed as refused for a scoped caller
    must really be refused -- otherwise the listing is a comment claiming
    safety while the tool serves the whole index."""
    server = servers["admin"]
    for name in sorted(_claiming("refused")):
        # A distinct client per tool: the rate limiter runs before scoping
        # (deliberately -- a probing caller should still be throttled), so a
        # shared client id would exhaust the admin-tier budget partway down
        # this list and report RATE_LIMITED instead of the refusal.
        # Only a declared argument: a write tool refuses one it does not
        # declare before any scoping (#1758), which would hide the refusal
        # this gate exists to prove.
        props = server.tools[name]["inputSchema"].get("properties") or {}
        args = {"query": "zebra"} if "query" in props else {}
        result = server._dispatch_tool(
            name, args, client_id=f"gate-{name}", readable_kbs={"gate-kb"}
        )
        assert result.get("error_code") == "NOT_FOUND", (
            f"{name} is listed as refused for a scoped caller but was not refused: {result}"
        )


def test_tools_listed_as_serving_no_kb_content_are_not_refused(servers):
    """The other direction: a tool declared content-free must still work for
    a scoped caller. Fail-closed that swallows these would be over-blocking
    dressed up as security."""
    from pyrite.server.mcp_server import NON_KB_CONTENT_TOOLS

    declared_free = _claiming("serves no KB content")
    missing = sorted(declared_free - set(NON_KB_CONTENT_TOOLS))
    assert not missing, (
        f"tools listed here as serving no KB content that "
        f"mcp_server.NON_KB_CONTENT_TOOLS does not exempt: {missing}. A scoped "
        "caller is refused them by the fail-closed rule."
    )


def test_the_dispatcher_refuses_an_unreadable_kb_under_every_checked_name(servers):
    """End-to-end over the chokepoint: for each name in the contract, a call
    naming an unreadable KB under that name is refused.

    The behavioural file drives real MCP sessions for a handful of tools;
    this covers the *names* exhaustively, so a name in the contract that the
    chokepoint reads but never acts on is caught here.
    """
    from pyrite.server.mcp_server import PLURAL_KB_ARGUMENTS

    server = servers["admin"]
    for param in sorted(KB_BEARING_PARAMETERS):
        # A plural name takes a list; a string there is refused for its shape
        # before any KB is looked up.
        value = ["unreadable-kb"] if param in PLURAL_KB_ARGUMENTS else "unreadable-kb"
        result = server._dispatch_tool(
            "kb_search",
            {"query": "x", param: value},
            client_id="test",
            readable_kbs={"gate-kb"},
        )
        assert result.get("error_code") == "KB_NOT_FOUND", (
            f"naming an unreadable KB under `{param}` was not refused: {result}"
        )
        assert result["error"] == "KB 'unreadable-kb' not found", (
            f"`{param}`'s refusal is not the standard not-found payload: {result}"
        )


@pytest.mark.control(
    reason="not-over-blocking check; #66 only widened its refusal codes to the new KB_NOT_FOUND"
)
def test_an_unscoped_caller_is_unaffected(servers):
    """`readable_kbs=None` is the unscoped case -- a global admin, an
    operator API key, auth disabled, and local stdio. The chokepoint must
    not touch those calls at all."""
    server = servers["admin"]
    result = server._dispatch_tool(
        "kb_search", {"query": "x", "kb_name": "gate-kb"}, client_id="test"
    )
    assert result.get("error_code") not in ("NOT_FOUND", "KB_NOT_FOUND")


# ---------------------------------------------------------------------------
# The KB a tool acts on is the KB the dispatcher checks.
#
# Property: for every MCP tool above the read tier, the KB the tool acts on is
# a KB the dispatcher's per-KB check sees. A tool that names its KB through an
# argument the dispatcher does not check is reachable only by callers who are
# not per-KB scoped, and a test pins that.
# ---------------------------------------------------------------------------

# Tools above the read tier that act on a KB through an argument outside
# KB_ARGUMENT_NAMES. Each must be admin tier, with the argument and a reason.
# The dispatcher's per-KB write check cannot see these arguments, so the only
# thing keeping a per-KB principal away is that none is ever served the admin
# tier (`test_no_per_kb_principal_is_bound_to_the_admin_tier`).
ADMIN_TOOLS_NAMING_KB_OUTSIDE_THE_CHECK: dict[str, tuple[str, str]] = {
    "kb_registry_add": ("name", "admin tier only, unscoped callers only: registers the KB `name`"),
    "kb_registry_remove": (
        "name",
        "admin tier only, unscoped callers only: unregisters the KB `name`",
    ),
    "kb_registry_reindex": (
        "name",
        "admin tier only, unscoped callers only: rebuilds the index of the KB `name`",
    ),
    "kb_registry_health": (
        "name",
        "admin tier only, unscoped callers only: parses every file of the KB `name`",
    ),
}

# Read-tier tools that name a KB below the top level, where the dispatcher does
# not look. Each is a cross-KB tool that *filters* by the readable set in its
# handler (`CROSS_KB_TOOLS`, claim "filters", held to it by
# `test_the_cross_kb_filtering_handlers_actually_accept_the_readable_set`).
# Never a tool above the read tier: a write would act on a KB no check saw.
NESTED_KB_PATHS_FILTERED_BY_THE_HANDLER: dict[str, dict[str, str]] = {
    "kb_batch_read": {
        "entries[].kb_name": "filters: unreadable pairs are dropped into the not_found list"
    },
}

# Tools above the read tier that name no KB at all (content-free). None today:
# an entry here must say why the tool touches no KB.
NO_KB_ABOVE_READ: dict[str, str] = {}


def _kb_words(key: str) -> list[str]:
    """`key` split into lower-case words at ``_``, ``-`` and camelCase
    boundaries (``targetKb`` -> target, kb; ``kb-name`` -> kb, name;
    ``KBName`` -> kb, name)."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", key)
    return [w for w in re.split(r"[_\-]+", spaced.lower()) if w]


def _kb_looking(key: str) -> bool:
    """Does this argument name look like it names a KB (or several), in any
    spelling?"""
    words = _kb_words(key)
    joined = "_".join(words)
    return (
        key in KB_BEARING_PARAMETERS
        or "kb" in words
        or "kbs" in words
        or "knowledge_base" in joined
        or "knowledgebase" in joined
    )


# JSON-schema keywords whose values are never subschemas, so a KB-naming key
# cannot hide under them. Every other keyword the walk below does not descend
# into is reported as an unwalked path, and the gate fails on it.
_LEAF_KEYWORDS = frozenset(
    {
        "type",
        "title",
        "description",
        "default",
        "examples",
        "enum",
        "const",
        "format",
        "required",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "pattern",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minProperties",
        "maxProperties",
        "readOnly",
        "writeOnly",
        "deprecated",
        "nullable",
        "$comment",
        "$schema",
        "$id",
        "contentMediaType",
        "contentEncoding",
    }
)

# The only keywords a tool schema's root may carry. The dispatcher reads the
# root's `properties`; a combinator, a `$ref` or `patternProperties` there
# could add a parameter no top-level check sees, so any other root keyword is
# reported unwalked (`$defs`/`definitions` hold no parameter: they are read
# only through a `$ref` below the root).
_ROOT_KEYWORDS = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "description",
        "$defs",
        "definitions",
    }
)

# Descended into by the walk (`$defs`/`definitions` only through a `$ref`).
_WALKED_KEYWORDS = frozenset(
    {
        "properties",
        "patternProperties",
        "additionalProperties",
        "items",
        "prefixItems",
        "anyOf",
        "oneOf",
        "allOf",
        "if",
        "then",
        "else",
        "$ref",
        "$defs",
        "definitions",
    }
)

UNWALKED = "<unwalked:"


def _nested_kb_paths(schema: dict) -> list[str]:
    """Every KB-naming key below the top level of a tool's input schema, as a
    path (`links[].target_kb`, `options.kb`, `by_key.*.kb`).

    Walks object `properties`, `patternProperties` and a schema-valued
    `additionalProperties`; array `items` (one schema or a list) and
    `prefixItems`; `anyOf`/`oneOf`/`allOf` and `if`/`then`/`else` branches; and
    local `$ref`s into `$defs`/`definitions`, the shape pydantic generates.

    Fails closed: a keyword it does not descend into and that is not a known
    leaf keyword (`not`, `dependentSchemas`, a non-local `$ref`, anything new)
    is returned as `<path><unwalked:keyword>`, which no dispatcher reads; so
    is any root keyword outside `_ROOT_KEYWORDS` (a root `allOf`, `if`/`then`,
    `patternProperties` or `$ref`), as `<unwalked:keyword>`."""
    root = schema or {}
    found: list[str] = []

    def unwalked(path, what):
        found.append(f"{path}{UNWALKED}{what}>")

    def resolve(ref):
        for prefix in ("#/$defs/", "#/definitions/"):
            if isinstance(ref, str) and ref.startswith(prefix):
                target = root.get(prefix[2:-1], {}).get(ref[len(prefix) :])
                return target if isinstance(target, dict) else None
        return None

    def walk(node, path, depth, refs):
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            unwalked(path, type(node).__name__)
            return
        if node is root:
            for keyword in node:
                if keyword not in _ROOT_KEYWORDS:
                    unwalked(path, keyword)
            node = {k: v for k, v in node.items() if k in _ROOT_KEYWORDS}
        for keyword in node:
            if keyword not in _LEAF_KEYWORDS and keyword not in _WALKED_KEYWORDS:
                unwalked(path, keyword)
        for container, sep in (("properties", "."), ("patternProperties", ".~")):
            for key, sub in (node.get(container) or {}).items():
                here = f"{path}{sep}{key}" if path else key
                if depth > 0 and _kb_looking(key):
                    found.append(here)
                walk(sub, here, depth + 1, refs)
        extra = node.get("additionalProperties")
        if extra is not None:
            walk(extra, f"{path}.*", depth + 1, refs)
        items = node.get("items")
        for sub in [items] if isinstance(items, dict | bool) else items or []:
            walk(sub, f"{path}[]", depth, refs)
        for sub in node.get("prefixItems") or []:
            walk(sub, f"{path}[]", depth, refs)
        for branch in ("anyOf", "oneOf", "allOf"):
            for sub in node.get(branch) or []:
                walk(sub, path, depth, refs)
        for branch in ("if", "then", "else"):
            if branch in node:
                walk(node[branch], path, depth, refs)
        if "$ref" in node:
            ref = node["$ref"]
            target = resolve(ref)
            if target is None:
                unwalked(path, f"$ref {ref}")
            elif ref not in refs:  # a recursive model is walked once per path
                walk(target, path, depth, refs | {ref})

    walk(root, "", 0, frozenset())
    return found


def _probe(path: str, value: str) -> dict:
    """The arguments dict that holds `value` at `path` (`a[].b` -> {a: [{b: v}]})."""
    head, *rest = path.replace("[]", ".[]").split(".")
    node: object = value
    for part in reversed([head, *rest]):
        node = [node] if part == "[]" else {part: node} if part != head else {part: node}
    return node  # type: ignore[return-value]


def _paths_the_dispatcher_does_not_read(tools: dict) -> dict[str, list[str]]:
    """tool -> nested KB-naming paths the dispatcher's `_kbs_named_in` cannot
    see, found by planting a probe value at the path and asking it -- not by
    restating which paths it reads."""
    from pyrite.server.mcp_server import _kbs_named_in

    unread: dict[str, list[str]] = {}
    for name, meta in tools.items():
        for path in _nested_kb_paths(meta.get("inputSchema") or {}):
            if UNWALKED in path or "probe-kb" not in _kbs_named_in(_probe(path, "probe-kb")):
                unread.setdefault(name, []).append(path)
    return unread


def _classify_above_read(server) -> dict[str, str]:
    """tool -> "checked" | "unchecked-admin" | "no-kb" for each tool above the
    read tier, by the arguments that name the KB it acts on.

    "unchecked-admin": takes **any** argument that may name a KB outside the
    ones the dispatcher reads -- a top-level `name`, or a KB-looking name not
    in KB_ARGUMENT_NAMES -- or is a `kb_registry_*` tool, whatever checked
    names it declares beside it: a checked `kb_name` does not make an
    unchecked `name` safe.
    "checked": otherwise declares a top-level argument the dispatcher reads (a
    plugin tool with `default_kb` must declare `kb_name`, which the dispatcher
    fills). "no-kb": names none at all.

    Only the registry tools declare a top-level `name` above the read tier, so
    treating every such `name` as naming a KB has no false positives."""
    out: dict[str, str] = {}
    for name, meta in server.tools.items():
        if server._tool_tiers.get(name, "read") == "read":
            continue
        params = _declared_parameters(meta)
        outside = {
            p
            for p in params
            if p == "name"
            or (_kb_looking(p) and p not in KB_BEARING_PARAMETERS and p not in NOT_KB_NAMES)
        }
        if outside or name.startswith("kb_registry_"):
            out[name] = "unchecked-admin"
        elif params & KB_BEARING_PARAMETERS:
            out[name] = "checked"
        else:
            out[name] = "no-kb"
    return out


def test_every_tool_above_read_is_classified_by_the_arguments_that_name_its_kb(servers):
    server = servers["admin"]
    got = _classify_above_read(server)
    above = {n for n in server.tools if server._tool_tiers.get(n, "read") != "read"}
    assert set(got) == above
    unchecked = {n for n, c in got.items() if c == "unchecked-admin"}
    no_kb = {n for n, c in got.items() if c == "no-kb"}
    assert unchecked == set(ADMIN_TOOLS_NAMING_KB_OUTSIDE_THE_CHECK), (
        f"tools above the read tier that name their KB outside KB_ARGUMENT_NAMES: {sorted(unchecked)}; "
        "each must be admin tier and listed with a reason"
    )
    assert no_kb == set(NO_KB_ABOVE_READ)
    for name in unchecked:
        assert server._tool_tiers[name] == "admin", f"{name} must be admin tier"
        param, reason = ADMIN_TOOLS_NAMING_KB_OUTSIDE_THE_CHECK[name]
        assert param in _declared_parameters(server.tools[name]), f"{name} no longer takes {param}"
        assert reason.startswith("admin tier only, unscoped callers only")


def test_the_classification_covers_each_shape(servers):
    """top-level checked name; another name; a no-KB tool; a plugin default_kb tool."""
    server = servers["admin"]
    got = _classify_above_read(server)
    assert got["kb_create"] == "checked"  # kb_name, top level
    assert got["kb_link"] == "checked"  # source_kb and target_kb
    assert got["kb_commit"] == "checked"  # `kb`
    assert got["kb_registry_health"] == "unchecked-admin"  # `name`
    # a plugin tool whose KB may be omitted: default_kb fills `kb_name`, which
    # the dispatcher then reads like a named one
    plugin = server.tools["investigation_create_event"]
    assert plugin.get("default_kb")
    assert got["investigation_create_event"] == "checked"
    # a content-free tool above the read tier is classified, not skipped
    planted = {"inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}}}}
    server.tools["__planted_no_kb"] = planted
    server._tool_tiers["__planted_no_kb"] = "write"
    try:
        assert _classify_above_read(server)["__planted_no_kb"] == "no-kb"
    finally:
        del server.tools["__planted_no_kb"], server._tool_tiers["__planted_no_kb"]


def test_the_two_registry_reads_of_a_kb_stay_content_free_only_by_the_admin_pin():
    """`kb_registry_health` and `kb_registry_reindex` read the KB they
    name, through `name`. They stay in the content-free set with the reason
    "admin tier only, unscoped callers only", which is true only while
    `test_no_per_kb_principal_is_bound_to_the_admin_tier` holds."""
    from pyrite.server.mcp_server import NON_KB_CONTENT_TOOLS

    for name in ("kb_registry_health", "kb_registry_reindex"):
        assert name in NON_KB_CONTENT_TOOLS
        assert "admin tier only, unscoped callers only" in CROSS_KB_TOOLS[name]
        assert ADMIN_TOOLS_NAMING_KB_OUTSIDE_THE_CHECK[name][0] == "name"


def _nested_gate_failures(servers) -> dict[str, list[str]]:
    """`tier:tool` -> nested KB paths the dispatcher does not read and no
    read-tier handler filter covers: what the gate below fails on."""
    unread = {}
    for tier in TIERS:
        server = servers[tier]
        for name, paths in _paths_the_dispatcher_does_not_read(server.tools).items():
            exempt = NESTED_KB_PATHS_FILTERED_BY_THE_HANDLER.get(name, {})
            if server._tool_tiers.get(name, "read") != "read":
                exempt = {}  # a tool above the read tier is never exempt
            left = [p for p in paths if p not in exempt]
            if left:
                unread[f"{tier}:{name}"] = left
    return unread


def test_no_tool_schema_names_a_kb_below_the_top_level_unless_the_dispatcher_reads_it(servers):
    unread = _nested_gate_failures(servers)
    assert not unread, (
        f"tool schemas name a KB below the top level where the dispatcher does not look: {unread}. "
        "Name it at the top level under KB_ARGUMENT_NAMES, or teach the dispatcher the path."
    )


def test_nested_kb_exemptions_are_live_read_tier_filters(servers):
    server = servers["admin"]
    for name, paths in NESTED_KB_PATHS_FILTERED_BY_THE_HANDLER.items():
        assert server._tool_tiers.get(name, "read") == "read"
        assert CROSS_KB_TOOLS[name].startswith("filters")
        assert set(paths) == set(_nested_kb_paths(server.tools[name]["inputSchema"]))
        assert all(r.startswith("filters") for r in paths.values())


@pytest.mark.parametrize(
    ("schema", "path"),
    [
        (
            {
                "type": "object",
                "properties": {
                    "links": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"target_kb": {"type": "string"}, "target": {}},
                        },
                    }
                },
            },
            "links[].target_kb",
        ),
        (
            {
                "type": "object",
                "properties": {
                    "options": {"type": "object", "properties": {"target_kb": {"type": "string"}}}
                },
            },
            "options.target_kb",
        ),
    ],
    ids=["array-item", "object"],
)
def test_the_gate_fails_on_a_planted_nested_target_kb(servers, schema, path):
    assert _nested_kb_paths(schema) == [path]
    planted = {**servers["write"].tools, "__planted": {"inputSchema": schema}}
    unread = _paths_the_dispatcher_does_not_read(planted)
    assert unread.pop("__planted") == [path]
    assert unread == {"kb_batch_read": ["entries[].kb_name"]}  # the one listed filter


def _obj(**props):
    return {"type": "object", "properties": props}


_STR = {"type": "string"}

# Each schema shape a KB-naming key can hide in, and the path the walk reports.
# Paths containing UNWALKED are keywords the walk does not descend into: it
# fails closed on them rather than reading past.
PLANTED_NESTED_SHAPES = {
    "ref-into-defs": (
        {
            "type": "object",
            "properties": {"options": {"$ref": "#/$defs/Options"}},
            "$defs": {"Options": _obj(target_kb=_STR)},
        },
        ["options.target_kb"],
    ),
    "ref-into-definitions-via-anyof": (
        {
            "type": "object",
            "properties": {"options": {"anyOf": [{"$ref": "#/definitions/Opt"}, {"type": "null"}]}},
            "definitions": {"Opt": _obj(kb=_STR)},
        },
        ["options.kb"],
    ),
    "recursive-ref": (
        {
            "type": "object",
            "properties": {"tree": {"$ref": "#/$defs/Node"}},
            "$defs": {
                "Node": _obj(
                    kb_name=_STR, children={"type": "array", "items": {"$ref": "#/$defs/Node"}}
                )
            },
        },
        ["tree.kb_name"],
    ),
    "pattern-properties": (
        _obj(by_key={"type": "object", "patternProperties": {"^x": _obj(target_kb=_STR)}}),
        ["by_key.~^x.target_kb"],
    ),
    "pattern-property-named-like-a-kb": (
        _obj(by_key={"type": "object", "patternProperties": {"kb": _STR}}),
        ["by_key.~kb"],
    ),
    "additional-properties": (
        _obj(by_key={"type": "object", "additionalProperties": _obj(source_kb=_STR)}),
        ["by_key.*.source_kb"],
    ),
    "nested-kbs": (_obj(options=_obj(kbs={"type": "array", "items": _STR})), ["options.kbs"]),
    "nested-star-kbs": (
        _obj(options=_obj(extra_kbs={"type": "array", "items": _STR})),
        ["options.extra_kbs"],
    ),
    "tuple-items": (
        _obj(pair={"type": "array", "prefixItems": [_STR, _obj(kb=_STR)]}),
        ["pair[].kb"],
    ),
    "list-valued-items": (
        _obj(pair={"type": "array", "items": [_STR, _obj(kb=_STR)]}),
        ["pair[].kb"],
    ),
    "if-then-else": (
        _obj(options={"type": "object", "if": _obj(mode=_STR), "then": _obj(target_kb=_STR)}),
        ["options.target_kb"],
    ),
    "unwalked-not": (
        _obj(options={"type": "object", "not": _obj(target_kb=_STR)}),
        [f"options{UNWALKED}not>"],
    ),
    "unwalked-dependent-schemas": (
        _obj(options={"type": "object", "dependentSchemas": {"a": _obj(kb=_STR)}}),
        [f"options{UNWALKED}dependentSchemas>"],
    ),
    "unwalked-remote-ref": (
        _obj(options={"$ref": "https://example.invalid/options.json"}),
        [f"options{UNWALKED}$ref https://example.invalid/options.json>"],
    ),
    "unwalked-dangling-ref": (
        _obj(options={"$ref": "#/$defs/Missing"}),
        [f"options{UNWALKED}$ref #/$defs/Missing>"],
    ),
    # At the root, where the dispatcher reads `properties` only: a combinator
    # or another keyword there can add a parameter no top-level check sees.
    "root-allof-beside-properties": (
        {"type": "object", "properties": {"kb_name": _STR}, "allOf": [_obj(target_kb=_STR)]},
        [f"{UNWALKED}allOf>"],
    ),
    "root-anyof": (
        {"type": "object", "properties": {"kb_name": _STR}, "anyOf": [_obj(target_kb=_STR)]},
        [f"{UNWALKED}anyOf>"],
    ),
    "root-oneof": (
        {"type": "object", "oneOf": [_obj(target_kb=_STR), _obj(kb=_STR)]},
        [f"{UNWALKED}oneOf>"],
    ),
    "root-if-then": (
        {"type": "object", "if": _obj(mode=_STR), "then": _obj(target_kb=_STR)},
        [f"{UNWALKED}if>", f"{UNWALKED}then>"],
    ),
    "root-pattern-properties": (
        {"type": "object", "patternProperties": {"^target_kb$": _STR}},
        [f"{UNWALKED}patternProperties>"],
    ),
    "root-ref": (
        {"$ref": "#/$defs/Args", "$defs": {"Args": _obj(target_kb=_STR)}},
        [f"{UNWALKED}$ref>"],
    ),
}

# Every spelling of a KB-naming key, below the top level.
for _key in ("kb_name", "target_kb", "targetKb", "kb-name", "KB"):
    PLANTED_NESTED_SHAPES[f"nested-spelling-{_key}"] = (
        _obj(options=_obj(**{_key: _STR})),
        [f"options.{_key}"],
    )


@pytest.mark.control(
    reason="exercises the key test on planted names; the registry gates are the guard"
)
@pytest.mark.parametrize(
    "key", ["kb_name", "target_kb", "targetKb", "kb-name", "KB", "sourceKbs", "knowledgeBase"]
)
def test_every_spelling_of_a_kb_key_looks_like_a_kb(key):
    assert _kb_looking(key)


@pytest.mark.control(
    reason="exercises the key test on planted names; the registry gates are the guard"
)
@pytest.mark.parametrize("key", ["title", "limit", "name", "backend", "okay"])
def test_a_key_that_names_no_kb_does_not_look_like_one(key):
    assert not _kb_looking(key)


@pytest.mark.control(
    reason="exercises the gate on planted schemas; the live-registry gate is the guard"
)
@pytest.mark.parametrize("tier", ["write", "admin"])
@pytest.mark.parametrize("shape", sorted(PLANTED_NESTED_SHAPES))
def test_the_gate_fails_on_a_kb_key_in_every_schema_shape(servers, shape, tier):
    """The gate itself, not only the walk: a tool above the read tier whose
    schema hides a KB-naming key in this shape fails it, and an exemption in
    NESTED_KB_PATHS_FILTERED_BY_THE_HANDLER cannot save it."""
    schema, paths = PLANTED_NESTED_SHAPES[shape]
    assert _nested_kb_paths(schema) == paths
    server = servers[tier]
    server.tools["__planted"] = {"inputSchema": schema}
    server._tool_tiers["__planted"] = tier
    NESTED_KB_PATHS_FILTERED_BY_THE_HANDLER["__planted"] = dict.fromkeys(paths, "filters: planted")
    try:
        assert _nested_gate_failures(servers) == {f"{tier}:__planted": paths}
    finally:
        del server.tools["__planted"], server._tool_tiers["__planted"]
        del NESTED_KB_PATHS_FILTERED_BY_THE_HANDLER["__planted"]


@pytest.mark.parametrize(
    "param", ["kbs", "extra_kbs", "knowledge_base", "kb_id", "targetKb", "kb-name"]
)
@pytest.mark.control(reason="exercises the parameter gate on a planted tool")
def test_a_top_level_kb_name_the_dispatcher_does_not_check_fails_the_gate(servers, param):
    """At the top level too: a tool naming its KB as `kbs`, `*_kbs` or
    `knowledge_base` fails the parameter gate until the dispatcher checks it."""
    server = servers["read"]
    server.tools["__planted"] = {"inputSchema": _obj(**{param: _STR})}
    try:
        with pytest.raises(AssertionError, match=param):
            test_no_tool_names_a_kb_by_a_parameter_the_chokepoint_ignores(servers)
    finally:
        del server.tools["__planted"]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"kb_name", "name"}, "unchecked-admin"),
        ({"kb", "name", "body"}, "unchecked-admin"),
        ({"kb_name", "extra_kbs"}, "unchecked-admin"),
        ({"name"}, "unchecked-admin"),
        ({"kb_name", "title"}, "checked"),
        ({"kb_name", "kb_type"}, "checked"),
    ],
    ids=["kb_name+name", "kb+name", "kb_name+extra_kbs", "name", "kb_name", "kb_name+kb_type"],
)
def test_a_checked_name_does_not_cover_an_unchecked_one(servers, params, expected):
    """Classification does not stop at the first checked name: a tool above
    the read tier that also takes `name` (or another unchecked KB-looking
    argument) needs the admin-only listing, and fails the gate without it."""
    server = servers["admin"]
    server.tools["__planted"] = {"inputSchema": _obj(**dict.fromkeys(params, _STR))}
    server._tool_tiers["__planted"] = "admin"
    try:
        assert _classify_above_read(server)["__planted"] == expected
        if expected == "unchecked-admin":
            with pytest.raises(AssertionError, match="__planted"):
                test_every_tool_above_read_is_classified_by_the_arguments_that_name_its_kb(servers)
    finally:
        del server.tools["__planted"], server._tool_tiers["__planted"]


class _BoundHereError(Exception):
    """Raised by the recording `build_sdk_server` once it has seen what a
    binding passes it, so no live stream is needed."""


def _record_bindings(monkeypatch) -> list[dict]:
    """Patch `PyriteMCPServer.build_sdk_server` to record the tier of the server
    it is called on and the scope it is handed, then raise `_BoundHereError`."""
    calls: list[dict] = []

    def recording(self, **kwargs):
        calls.append(
            {
                "tier": self.tier,
                "readable_kbs": kwargs.get("readable_kbs"),
                "writable_kbs": kwargs.get("writable_kbs"),
                "principal": kwargs.get("principal"),
            }
        )
        raise _BoundHereError

    monkeypatch.setattr(PyriteMCPServer, "build_sdk_server", recording)
    return calls


def _credentials():
    """Every credential shape the /mcp mount resolves, as the credential half
    (`_resolve_credential`) returns it: a session user and an operator key of
    each role, plus a role the mount does not know."""
    from pyrite.services.access_policy import ROLES

    for role in (*ROLES, "an-unknown-role"):
        yield (
            f"user:{role}",
            {
                "role": role,
                "username": "u",
                "user_id": 7,
                "principal_kind": "user",
                "principal_id": "7",
            },
        )
        yield (
            f"key:{role}",
            {
                "role": role,
                "username": "api-key",
                "user_id": None,
                "principal_kind": "api_key",
                "principal_id": "key-hash",
            },
        )


#: The per-KB grants of the scoped user the pin binds (`_granted_world`): one
#: KB granted read, one granted write, one closed to them. Each KB's default
#: role is "none", so only the grant decides.
_GRANTED_READ, _GRANTED_WRITE, _CLOSED = "granted-read-kb", "granted-write-kb", "closed-kb"


def _granted_world(tmp_path, request):
    """A world with `gate-kb` and the three KBs above, and a write-role user
    granted read on one and write on another. Returns (world, the user's
    credential as `_resolve_credential` returns it)."""
    from pyrite.services.access_policy import AccessPolicy
    from tests._world import build_world

    closed = {"kb_type": "generic", "default_role": "none"}
    world = build_world(
        tmp_path,
        kbs=[
            KBConfig(name="gate-kb", path=tmp_path / "kb", kb_type="generic"),
            *(
                KBConfig(name=n, path=tmp_path / n, **closed)
                for n in (_GRANTED_READ, _GRANTED_WRITE, _CLOSED)
            ),
        ],
    )
    request.addfinalizer(world.close)
    auth = AccessPolicy(world.config, world.db).auth_service
    user = auth.create_user("granted", "password123", role="write")
    auth.grant_kb_permission(user["id"], _GRANTED_READ, "read", granted_by=user["id"])
    auth.grant_kb_permission(user["id"], _GRANTED_WRITE, "write", granted_by=user["id"])
    cred = {
        "role": "write",
        "username": "granted",
        "user_id": user["id"],
        "principal_kind": "user",
        "principal_id": str(user["id"]),
    }
    return world, cred


def _check_the_bindings(world, granted, monkeypatch):
    """Bind every credential shape through `GET /mcp/sse` and check the tier
    and the scope it is handed; the assertions of the pin below."""
    from pyrite.server import mcp_routes
    from pyrite.services.access_policy import AccessPolicy

    calls = _record_bindings(monkeypatch)
    policy = AccessPolicy(world.config, world.db)

    seen = {}
    for label, cred in [*_credentials(), ("user:granted", granted)]:
        monkeypatch.setattr(mcp_routes, "_resolve_credential", lambda *a, _c=cred, **k: dict(_c))
        before = len(calls)
        with pytest.raises(_BoundHereError):
            world.client.get("/mcp/sse")
        assert len(calls) == before + 1, f"{label}: /mcp/sse did not reach build_sdk_server"
        bound = calls[-1]
        per_kb = bound["principal"].per_kb
        seen[label] = (per_kb, bound["tier"], bound["readable_kbs"] is None)
        if bound["tier"] == "admin":
            assert bound["readable_kbs"] is None and bound["writable_kbs"] is None, (
                f"{label}: the admin-tier server is bound to a scoped caller: {bound}"
            )
        assert not (per_kb and bound["tier"] == "admin"), (
            f"{label}: a per-KB principal is served the admin tier"
        )
        # the principal handed over is the one the scope was resolved for
        assert per_kb == (bound["readable_kbs"] is not None), (label, bound)
        # and the scope bound is the policy's for that principal, in content
        principal = mcp_routes._principal_of(cred)
        assert bound["readable_kbs"] == policy.read_scope(principal).as_set(), (label, bound)
        assert bound["writable_kbs"] == policy.write_scope(principal).as_set(), (label, bound)

        info_tier = world.client.get("/mcp/info").json()["tier"]
        assert info_tier == bound["tier"], (
            f"{label}: /mcp/info reports tier {info_tier!r}, /mcp/sse serves {bound['tier']!r}"
        )
    granted_bound = calls[-1]

    # not vacuous: scoped and unscoped callers, and the admin tier, were all bound
    assert seen["user:write"] == (True, "write", False)
    assert seen["user:an-unknown-role"] == (True, "read", False)
    assert seen["user:admin"] == (False, "admin", True)
    assert seen["key:admin"] == (False, "admin", True)
    # the grants, by hand: read on one KB, write on another, nothing on the third
    assert seen["user:granted"] == (True, "write", False)
    readable, writable = granted_bound["readable_kbs"], granted_bound["writable_kbs"]
    assert {_GRANTED_READ, _GRANTED_WRITE} <= readable and _CLOSED not in readable, readable
    assert _GRANTED_WRITE in writable, writable
    assert _GRANTED_READ not in writable and _CLOSED not in writable, writable


@pytest.mark.control(reason="pins the /mcp/sse binding's scope; no production change here")
def test_no_per_kb_principal_is_bound_to_the_admin_tier(tmp_path, monkeypatch, request):
    """The pin under the admin exemption above, on the binding that serves
    tools: `GET /mcp/sse` (`mcp_routes.handle_sse`), which picks the tier-cached
    server and calls its `build_sdk_server` with the caller's scope.

    Only the credential half (`_resolve_credential`) is patched; the scope comes
    from the real access policy in `_resolve_bearer_auth`. The recording
    `build_sdk_server` sees what the dispatcher keys on: a server of tier admin
    must be handed `readable_kbs is None` (an unscoped caller), and a per-KB
    principal must never reach it. Every caller's bound `readable_kbs` and
    `writable_kbs` equal the policy's read and write scope for it, and a user
    with per-KB grants is bound exactly those grants.

    `/mcp/info` (`handle_info`) carries its own copy of the role-to-tier line,
    for reporting only; it is pinned below too so the two cannot drift apart.
    The stdio binding is pinned by
    `test_the_stdio_binding_is_unscoped_at_every_tier`."""
    pytest.importorskip("fastapi")
    world, granted = _granted_world(tmp_path, request)
    _check_the_bindings(world, granted, monkeypatch)


def _every_kb_readable(ctx, world):
    if ctx["readable_kbs"] is not None:
        ctx["readable_kbs"] = {kb.name for kb in world.config.all_kbs()}


def _writable_is_readable(ctx, world):
    ctx["writable_kbs"] = ctx["readable_kbs"]


@pytest.mark.control(reason="exercises the pin on a mutated binding; the pin is the guard")
@pytest.mark.parametrize(
    "mutate",
    [_every_kb_readable, _writable_is_readable],
    ids=["scoped caller gets every KB as readable", "writable = readable"],
)
def test_the_pin_fails_on_a_binding_whose_scope_is_wrong(tmp_path, monkeypatch, request, mutate):
    pytest.importorskip("fastapi")
    from pyrite.server import mcp_routes

    world, granted = _granted_world(tmp_path, request)
    real = mcp_routes._resolve_bearer_auth

    def mutated(*args, **kwargs):
        ctx = real(*args, **kwargs)
        mutate(ctx, world)
        return ctx

    monkeypatch.setattr(mcp_routes, "_resolve_bearer_auth", mutated)
    with pytest.raises(AssertionError):
        _check_the_bindings(world, granted, monkeypatch)


@pytest.mark.parametrize("tier", TIERS)
def test_the_stdio_binding_is_unscoped_at_every_tier(servers, monkeypatch, tier):
    """The other binding: `run_stdio`, behind `pyrite mcp`, `pyrite-admin mcp` and
    `pyrite-server`. Its tier is the operator's own flag on their own machine,
    and it must bind as the local principal, unscoped, so the per-KB check is
    never the thing keeping it off a KB."""
    calls = _record_bindings(monkeypatch)
    with pytest.raises(_BoundHereError):
        servers[tier].run_stdio()
    (bound,) = calls
    assert bound["tier"] == tier
    assert bound["readable_kbs"] is None and bound["writable_kbs"] is None
    assert bound["principal"].kind == "local"
    assert not bound["principal"].per_kb
