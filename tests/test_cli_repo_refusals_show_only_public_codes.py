"""The CLI shows a subscribe or fork refusal's code only from REST's public set.

Property: ``refuse_registration`` (``pyrite repo`` and ``pyrite-admin repo``
subscribe and fork) answers the service's code exactly when REST's
``_error_detail`` would, and the command's default otherwise, so the CLI and
REST answer the same code by construction, whatever a service result names.

Small tests of the two rendering functions with hand-written results.
"""

import pytest
import typer

from pyrite.cli.repo_commands import refuse_registration
from pyrite.server.endpoints.repos import _error_detail


def _cli_code(capsys, result: dict, default: str) -> str:
    with pytest.raises(typer.Exit):
        refuse_registration(result, default)
    out = capsys.readouterr().out
    return out.split("ERROR [", 1)[1].split("]", 1)[0]


@pytest.mark.parametrize(
    "code", ["REPO_NAME_CONFLICT", "CLONE_TIMEOUT", "REMOTE_ADD_FAILED", "INVALID_KB_NAME"]
)
@pytest.mark.parametrize("default", ["SUBSCRIBE_FAILED", "FORK_FAILED"])
def test_a_public_code_is_shown_on_the_cli_as_on_rest(capsys, code, default):
    result = {"success": False, "error_code": code, "error": "refused"}
    assert _cli_code(capsys, result, default) == code
    assert _error_detail(result, default)["code"] == code


@pytest.mark.parametrize("code", ["INTERNAL_STEP_7", "INVALID_REMOTE", None])
@pytest.mark.parametrize("default", ["SUBSCRIBE_FAILED", "FORK_FAILED"])
def test_a_code_rest_would_not_show_is_the_commands_default_on_both(capsys, code, default):
    result = {"success": False, "error_code": code, "error": "refused"}
    assert _cli_code(capsys, result, default) == default
    assert _error_detail(result, default)["code"] == default


def test_left_behind_reaches_the_cli(capsys):
    result = {
        "success": False,
        "error_code": "REGISTRATION_INCOMPLETE",
        "retryable": False,
        "error": "still present: repository someone/notes",
        "left_behind": ["repository someone/notes"],
    }
    with pytest.raises(typer.Exit):
        refuse_registration(result, "SUBSCRIBE_FAILED")
    out = capsys.readouterr().out
    assert "ERROR [REGISTRATION_INCOMPLETE]" in out
    assert "repository someone/notes" in out
