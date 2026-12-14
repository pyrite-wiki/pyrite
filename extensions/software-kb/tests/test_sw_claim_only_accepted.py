"""A claim takes an item off the Ready lane, and nothing else (#2364).

`sw claim` and the MCP `sw_claim` asked only whether the item may move to
`in_progress`. The workflow has two such edges, `accepted` ("start work") and
`review` ("send back for rework", with a reason), so a claim also pulled an item
out of review and replaced its assignee. A claim starts from `accepted`; the
rework edge belongs to `sw review -o changes_requested` and `sw transition`.

Both surfaces run against a real KB on disk and its index: the CLI through
`CliRunner`, the handler through `SoftwareKBPlugin` with no injected context, as
the CLI-less caller builds it.
"""

from __future__ import annotations

import pytest
from pyrite_software_kb.plugin import SoftwareKBPlugin
from pyrite_software_kb.workflows import BACKLOG_WORKFLOW

from pyrite.config import KBConfig
from tests._world import build_world

STATES = list(BACKLOG_WORKFLOW["states"])
# `superseded` is a valid `status` for an ADR that `pyrite update` sets by hand;
# no backlog move leads to it.
UNKNOWN = "superseded"
ITEM = "fallback-signer"


def _entry(status: str, assignee: str | None = None) -> str:
    owner = f"assignee: {assignee}\n" if assignee else ""
    return (
        f"---\nid: {ITEM}\ntype: backlog_item\ntitle: Fallback Signer\nkind: feature\n"
        f"priority: medium\nstatus: {status}\n{owner}---\n\nWork.\n"
    )


@pytest.fixture
def world(tmp_path):
    result = build_world(
        tmp_path,
        kbs=[KBConfig(name="s", path=tmp_path / "s", kb_type="software")],
        rest=False,
    )
    try:
        yield result
    finally:
        result.close()


def _seed(world, status: str, assignee: str | None = None):
    path = world.add_entry("s", _entry(status, assignee))
    return path, path.read_bytes()


def _cli_claim(world, who: str = "agent:dev-2"):
    return world.cli("sw", "claim", ITEM, "-k", "s", "-a", who)


def _handler_claim(world, who: str = "agent:dev-3"):
    with world.pointed():
        return SoftwareKBPlugin()._mcp_claim({"item_id": ITEM, "kb_name": "s", "assignee": who})


@pytest.mark.cli
@pytest.mark.parametrize("status", STATES + [UNKNOWN])
def test_cli_claim_starts_only_from_accepted(world, status):
    path, before = _seed(world, status, assignee="agent:dev-1" if status != "accepted" else None)

    result = _cli_claim(world)

    if status == "accepted":
        assert result.exit_code == 0, result.output
        text = path.read_text()
        assert "status: in_progress" in text
        assert "assignee: agent:dev-2" in text
    else:
        assert result.exit_code == 1, result.output
        assert f"'{status}'" in result.output
        assert path.read_bytes() == before


@pytest.mark.parametrize("status", STATES + [UNKNOWN])
def test_handler_claim_starts_only_from_accepted(world, status):
    path, before = _seed(world, status, assignee="agent:dev-1" if status != "accepted" else None)

    result = _handler_claim(world)

    if status == "accepted":
        assert result["claimed"] is True, result
        text = path.read_text()
        assert "status: in_progress" in text
        assert "assignee: agent:dev-3" in text
    else:
        assert result["claimed"] is False
        assert result["current_status"] == status
        assert f"'{status}'" in result["error"]
        assert "error_code" not in result
        assert path.read_bytes() == before


@pytest.mark.cli
def test_the_refusal_for_review_names_the_way_back(world):
    _seed(world, "review", assignee="agent:dev-1")

    refused = _handler_claim(world)["error"]

    assert "sw review -o changes_requested" in refused
    assert "sw transition <id> in_progress --reason" in refused


@pytest.mark.cli
def test_review_changes_requested_still_sends_the_item_back_to_its_author(world):
    path, _ = _seed(world, "review", assignee="agent:dev-1")

    result = world.cli(
        "sw",
        "review",
        ITEM,
        "-k",
        "s",
        "-o",
        "changes_requested",
        "--reviewer",
        "agent:rev-1",
        "--feedback",
        "Handle the empty signer",
    )

    assert result.exit_code == 0, result.output
    text = path.read_text()
    assert "status: in_progress" in text
    assert "assignee: agent:dev-1" in text
    assert "agent:dev-2" not in text


def test_a_refusal_does_not_list_in_progress_among_the_allowed_moves(world):
    _seed(world, "review", assignee="agent:dev-1")

    refused = _handler_claim(world)

    assert refused["allowed_transitions"] == ["done"]
    assert "in_progress" not in refused["allowed_transitions"]
