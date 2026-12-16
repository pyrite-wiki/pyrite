"""The /repos refusal detail carries what an incomplete unwind left, redacted.

Property: a subscribe or fork result answered ``REGISTRATION_INCOMPLETE``
reaches the REST caller with that code and its ``left_behind`` labels, each
redacted as ``message`` is, so no server path reaches a network caller.

Small tests of the endpoint functions with a service stand-in (the medium
tests through the app are in test_subscribe_fork_refusals_answer_one_code.py).
"""

from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from pyrite.server.endpoints import repos
from pyrite.server.schemas import ForkRequest, SubscribeRequest

URL = "https://github.com/someone/notes"


class _Answers:
    _github_token = "gh-test-token"

    def __init__(self, result: dict):
        self.result = result

    def subscribe(self, *_a, **_k):
        return dict(self.result)

    def fork_and_subscribe(self, *_a, **_k):
        return dict(self.result)


def _detail(op: str, result: dict) -> dict:
    svc = _Answers(result)
    with pytest.raises(HTTPException) as exc:
        if op == "subscribe":
            # The handler under its rate-limit wrapper: the wrapper needs a real Request.
            repos.subscribe_to_repo.__wrapped__(
                SubscribeRequest(remote_url=URL), MagicMock(), svc=svc
            )
        else:
            # The handler under its rate-limit wrapper: the wrapper needs a real Request.
            repos.fork_repo.__wrapped__(ForkRequest(remote_url=URL), MagicMock(), svc=svc)
    assert exc.value.status_code == 400
    return exc.value.detail


def _incomplete(left: list[str]) -> dict:
    return {
        "success": False,
        "error_code": "REGISTRATION_INCOMPLETE",
        "retryable": False,
        "error": "could not be fully undone",
        "left_behind": left,
    }


@pytest.mark.parametrize("op", ["subscribe", "fork"])
def test_rest_answers_incomplete_with_what_remains(op):
    left = ["repository someone/notes", "KB notes (index)"]
    detail = _detail(op, _incomplete(left))
    assert detail["code"] == "REGISTRATION_INCOMPLETE"
    assert detail["left_behind"] == left


def test_a_server_path_in_what_remains_is_redacted():
    detail = _detail("subscribe", _incomplete(["workspace folder /srv/pyrite/ws/someone/notes"]))
    assert len(detail["left_behind"]) == 1
    assert "/srv/pyrite" not in repr(detail)


def test_rest_answers_a_refused_upstream_remote_with_its_code():
    detail = _detail("fork", {"success": False, "error_code": "REMOTE_ADD_FAILED", "error": "x"})
    assert detail["code"] == "REMOTE_ADD_FAILED"
