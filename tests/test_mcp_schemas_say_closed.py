"""Published MCP schemas say which tools refuse undeclared keys (#1779).

Since #1774 (#1758) the dispatcher refuses an undeclared argument key on
a write tool and reports it on a read tool, driven by the tool's own
``inputSchema``. But in JSON Schema a missing ``additionalProperties``
means extra keys are allowed, so a client reading ``tools/list`` could
not tell which tools are closed.

The invariant under test: what ``tools/list`` says matches what the
dispatcher does, for every registered tool (core and plugin, admin tier):

- a tool the dispatcher checks publishes ``"additionalProperties": false``;
- a free-form tool, one that takes any top-level key (``FREE_FORM``, the
  table ``tests/test_mcp_unknown_arguments.py`` pins for #1758),
  publishes anything but false (``true`` today);
- every argument the dispatcher accepts for a tool is either declared in
  that tool's ``properties`` or on the dispatcher-owned list documented in
  ``docs/json-contracts.md`` (#1966).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pyrite.server.mcp_server import KB_ARGUMENT_NAMES
from pyrite.services.body_bounds import MARKER_KEYS
from tests._world import mcp_server as _make_mcp_server
from tests.mcp_seed import STANDARD_KB_DEFS
from tests.test_mcp_unknown_arguments import FREE_FORM


def _dispatcher_owned_arguments() -> frozenset[str]:
    """#1966: the KB argument names the dispatcher reads itself, read from
    the documented list in `docs/json-contracts.md` ("Unknown MCP
    arguments"), so the doc and the test cannot drift apart. A name the
    dispatcher accepts that is neither declared in a tool's own
    `properties` nor on this list fails the test below. Written here as a
    reader, never as a hand-kept copy and never derived from the
    dispatcher's own tables."""
    doc = (Path(__file__).resolve().parents[1] / "docs" / "json-contracts.md").read_text()
    section = doc.split("## Unknown MCP arguments", 1)[1].split("\n## ", 1)[0]
    match = re.search(r"the KB argument names\s+\(([^)]*)\)", section)
    assert match, "dispatcher-owned KB argument list missing from docs/json-contracts.md"
    names = frozenset(re.findall(r"`([a-z_0-9]+)`", match.group(1)))
    assert names, "dispatcher-owned KB argument list is empty in docs/json-contracts.md"
    return names


@pytest.fixture(scope="module")
def server():
    with _make_mcp_server(STANDARD_KB_DEFS, tier="admin") as env:
        yield env["server"]


@pytest.mark.control(reason="guards against a vacuous pass")
def test_the_surface_is_the_full_one(server):
    """Guard against a vacuous pass: core write and read tools and plugin tools."""
    assert len(server.tools) > 80, len(server.tools)
    assert {"task_create", "task_claim", "kb_search", "sw_claim"} <= set(server.tools)


def test_the_doc_lists_every_kb_argument_name_the_dispatcher_knows():
    """#1966 review item 3: the documented dispatcher-owned list must name
    every KB argument name the dispatcher accepts. The probe above only
    sends names it knows about, so a name added to `KB_ARGUMENT_NAMES`
    without adding it to the doc would otherwise pass silently."""
    assert set(KB_ARGUMENT_NAMES) <= _dispatcher_owned_arguments(), (
        "KB argument names the dispatcher knows but the doc omits: "
        f"{sorted(set(KB_ARGUMENT_NAMES) - _dispatcher_owned_arguments())}"
    )


def test_every_published_schema_says_whether_the_tool_is_closed(server):
    published = {tool["name"]: tool["inputSchema"] for tool in server.get_tools_list()}
    assert set(published) == set(server.tools)
    wrong: list[str] = []
    for name, schema in sorted(published.items()):
        declared = schema.get("additionalProperties")
        if name in FREE_FORM:
            if declared is False:
                wrong.append(f"{name}: free-form but publishes additionalProperties: false")
        elif declared is not False:
            wrong.append(
                f"{name}: publishes additionalProperties {declared!r}, "
                "but the dispatcher refuses or reports undeclared keys"
            )
    assert not wrong, "\n  ".join(["published schema disagrees with the dispatcher:", *wrong])

    # #1966, same test, not a second one: what the dispatcher accepts for
    # a tool is either declared in that tool's `properties` or on the
    # documented dispatcher-owned list. The probe carries every
    # dispatcher-owned name, every ADR-0034 marker and one bogus key; a
    # bogus key accepted anywhere fails the test, so a vacuous
    # `_unknown_arguments` cannot pass it. `KB_ARGUMENT_NAMES` joins the
    # probe (not the owned list, which stays read from the doc): a name
    # the dispatcher knows but the doc omits is actually sent, so it fails
    # here as accepted-but-unowned instead of passing silently. Free-form
    # tools take any key by design and are covered by the check above, not
    # this one.
    owned = _dispatcher_owned_arguments()
    probe = dict.fromkeys(
        sorted(owned | frozenset(MARKER_KEYS) | frozenset(KB_ARGUMENT_NAMES)),
        "probe-1966",
    )
    probe["zz_not_an_argument_1966"] = "probe-1966"
    wrong = []
    for name in sorted(server.tools):
        if name in FREE_FORM:
            continue
        declared = set((server.tools[name].get("inputSchema") or {}).get("properties") or {})
        unknown = set(server._unknown_arguments(name, probe))
        accepted = set(probe) - unknown
        extra = sorted(accepted - declared - owned)
        if extra:
            wrong.append(f"{name}: dispatcher accepts {extra} without declaring them")
    assert not wrong, "\n  ".join(
        ["an accepted argument is neither declared nor dispatcher-owned:", *wrong]
    )
