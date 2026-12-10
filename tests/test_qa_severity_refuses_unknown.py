"""`qa validate --severity` and `ci --severity` refuse a value outside error,
warning and info (#2301); the three keep the results they had."""

import json

import pytest

from pyrite.config import KBConfig


@pytest.fixture
def world(cli_world, tmp_path):
    world = cli_world(kbs=[KBConfig(name="n", path=tmp_path / "n", kb_type="research")])
    # No error: an empty body is a warning, a note nothing links to is info.
    for entry_id, body in (("empty", ""), ("lonely", "Nothing links here.")):
        world.add_entry("n", f"---\nid: {entry_id}\ntype: note\ntitle: {entry_id}\n---\n{body}\n")
    return world


@pytest.mark.cli
@pytest.mark.parametrize("value", ["bogus", "ERROR", ""])
@pytest.mark.parametrize(
    "args",
    [
        ("qa", "validate", "n", "--format", "json", "--severity"),
        ("qa", "validate", "n", "--format", "json", "-s"),
        ("qa", "validate", "n", "--format", "rich", "--severity"),
        ("ci", "--kb", "n", "--format", "json", "--severity"),
        ("ci", "--kb", "n", "--format", "text", "--severity"),
    ],
    ids=["qa-json", "qa-json-short", "qa-rich", "ci-json", "ci-text"],
)
def test_an_unknown_severity_is_a_usage_error(world, args, value):
    result = world.cli(*args, value)

    assert result.exit_code == 2, result.output
    if "rich" in args:
        message = " ".join(result.stdout.split())
        assert "USAGE_ERROR" in message
    else:  # json, and ci's text, which has no error form of its own: a JSON document
        error = json.loads(result.stdout)
        assert error["error_code"] == "USAGE_ERROR"
        message = error["error"]
    assert "--severity" in message
    assert "error, warning, info" in message


def _json(world, *args):
    result = world.cli(*args, "--format", "json")
    return result.exit_code, json.loads(result.stdout)


@pytest.mark.cli
@pytest.mark.control(reason="qa validate already filtered by error, warning and info this way")
def test_qa_validate_keeps_what_each_severity_reports(world):
    code, everything = _json(world, "qa", "validate", "n")
    assert code == 0
    assert {i["severity"] for i in everything["issues"]} == {"warning", "info"}
    for severity, kept in (
        ("error", set()),
        ("warning", {"warning"}),
        ("info", {"warning", "info"}),
    ):
        code, body = _json(world, "qa", "validate", "n", "--severity", severity)
        assert code == 0
        assert body["issues"] == [i for i in everything["issues"] if i["severity"] in kept]


@pytest.mark.cli
@pytest.mark.control(reason="ci already decided and listed this way for each severity")
@pytest.mark.parametrize(
    ("args", "exit_code", "listed"),
    [
        ((), 1, {"warning"}),
        (("--severity", "error"), 0, set()),
        (("--severity", "warning"), 1, {"warning"}),
        (("--severity", "info"), 1, {"warning", "info"}),
    ],
    ids=["default", "error", "warning", "info"],
)
def test_ci_keeps_each_severitys_verdict(world, args, exit_code, listed):
    code, body = _json(world, "ci", "--kb", "n", *args)
    assert (code, body["result"]) == (exit_code, "fail" if exit_code else "pass")
    assert {i["severity"] for kb in body["kbs"] for i in kb["issues"]} == listed
