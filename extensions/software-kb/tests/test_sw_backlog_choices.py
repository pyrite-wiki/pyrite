"""`pyrite sw backlog` refuses a `--sort` or `--group-by` value outside its set.

Both options were free strings: `--sort bogus` quietly sorted by priority and
`--group-by bogus` quietly returned the flat list, each with exit 0 (#2302).
"""

from __future__ import annotations

import json

import pytest
from click import unstyle

from pyrite.config import KBConfig
from tests._world import build_world


@pytest.fixture
def world(tmp_path):
    result = build_world(
        tmp_path,
        kbs=[KBConfig(name="s", path=tmp_path / "s", kb_type="software")],
        rest=False,
    )
    result.add_entry(
        "s",
        "---\nid: epic\ntype: backlog_item\ntitle: Epic\nkind: epic\npriority: low\n"
        "links:\n  - target: child\n    relation: has_subtask\n---\n\nAn epic.\n",
    )
    result.add_entry(
        "s",
        "---\nid: child\ntype: backlog_item\ntitle: Child\nkind: feature\npriority: high\n"
        "---\n\nWork.\n",
    )
    try:
        yield result
    finally:
        result.close()


def _backlog(world, *args: str):
    return world.cli("sw", "backlog", "-k", "s", *args)


@pytest.mark.cli
@pytest.mark.parametrize("fmt", ["json", "rich"])
@pytest.mark.parametrize(
    ("option", "value", "choices"),
    [
        ("--sort", "bogus", ("priority", "rank", "created")),
        ("--sort", "Rank", ("priority", "rank", "created")),
        ("--group-by", "bogus", ("epic",)),
        ("--group-by", "Epic", ("epic",)),
    ],
)
def test_unknown_value_is_a_usage_error_naming_the_choices(world, fmt, option, value, choices):
    result = _backlog(world, option, value, "--format", fmt)

    output = unstyle(result.output)
    assert result.exit_code == 2, output
    assert "Traceback" not in output
    assert '"title"' not in output, "a listing ran before the refusal"
    option_name = "'--group-by' / '-g'" if option == "--group-by" else "'--sort'"
    message = f"Invalid value for {option_name}: {value!r} is not one of {', '.join(choices)}"
    if fmt == "json":
        document = json.loads(next(line for line in output.splitlines() if line.startswith("{")))
        assert document["error_code"] == "USAGE_ERROR"
        assert document["error"] == message
    else:
        assert f"ERROR [USAGE_ERROR]: {message}" in output


@pytest.mark.cli
@pytest.mark.control(reason="the documented sort values keep listing the backlog")
@pytest.mark.parametrize("sort", ["priority", "rank", "created"])
def test_documented_sort_values_list_the_backlog(world, sort):
    result = _backlog(world, "--sort", sort)

    assert result.exit_code == 0, result.output
    items = json.loads(result.output)
    assert {item["id"] for item in items} == {"epic", "child"}
    if sort != "created":
        assert [item["id"] for item in items] == ["child", "epic"]


@pytest.mark.cli
@pytest.mark.control(reason="the default (no --sort, no --group-by) is a flat priority list")
def test_omitted_options_keep_the_default_listing(world):
    result = _backlog(world)

    assert result.exit_code == 0, result.output
    assert [item["id"] for item in json.loads(result.output)] == ["child", "epic"]


@pytest.mark.cli
@pytest.mark.control(reason="--group-by epic keeps grouping, with and without --limit")
@pytest.mark.parametrize("extra", [(), ("--limit", "1")])
def test_group_by_epic_keeps_grouping(world, extra):
    result = _backlog(world, "--group-by", "epic", *extra)

    assert result.exit_code == 0, result.output
    groups = json.loads(result.output)
    assert [group["epic_title"] for group in groups if group["count"]][0] == "Epic"


def test_mcp_schema_enums_come_from_the_same_arguments():
    from pyrite_software_kb.plugin import SoftwareKBPlugin

    from pyrite.arguments import SW_BACKLOG_GROUP_BY, SW_BACKLOG_SORT

    schema = SoftwareKBPlugin().get_mcp_tools("read")["sw_backlog"]["inputSchema"]["properties"]
    assert schema["sort"]["enum"] == list(SW_BACKLOG_SORT.on("mcp").choices)
    assert schema["group_by"]["enum"] == list(SW_BACKLOG_GROUP_BY.on("mcp").choices)
    assert schema["sort"]["enum"] == ["priority", "rank", "created"]
    assert schema["group_by"]["enum"] == ["epic"]
