"""#2166: an unreachable Postgres skips with a named reason; it never errors.

``PYRITE_TEST_PG_URL`` stays set after the local server stops. Each Postgres
test then errored on the connection (116 errors in one afternoon) and a push
hung behind them. One connect probe per session decides between skip and
fail; a server that answers and then misbehaves is still a failure.
"""

import socket

import pytest

from . import conftest as backend_conftest


@pytest.fixture(autouse=True)
def _fresh_probe(monkeypatch):
    monkeypatch.setattr(backend_conftest, "_PG_PROBE", {}, raising=False)


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_unreachable_server_skips_with_a_named_reason(monkeypatch):
    port = _closed_port()
    monkeypatch.setenv("PYRITE_TEST_PG_URL", f"postgresql://u:p@127.0.0.1:{port}/x")
    with pytest.raises(pytest.skip.Exception) as info:
        backend_conftest._require_pg()
    reason = str(info.value)
    assert "PYRITE_TEST_PG_URL" in reason and "not answering" in reason


def test_unset_url_still_skips_as_not_configured(monkeypatch):
    monkeypatch.delenv("PYRITE_TEST_PG_URL", raising=False)
    with pytest.raises(pytest.skip.Exception) as info:
        backend_conftest._require_pg()
    assert "not set" in str(info.value)


def test_a_server_that_answers_is_not_skipped(monkeypatch):
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        monkeypatch.setenv("PYRITE_TEST_PG_URL", f"postgresql://u:p@127.0.0.1:{port}/x")
        backend_conftest._require_pg()  # returns: misbehaviour later is a failure


def test_the_probe_runs_once_per_session(monkeypatch):
    calls = []
    monkeypatch.setenv("PYRITE_TEST_PG_URL", "postgresql://u:p@127.0.0.1:1/x")
    real = socket.create_connection

    def spy(*a, **k):
        calls.append(a)
        return real(*a, **k)

    monkeypatch.setattr(socket, "create_connection", spy)
    for _ in range(3):
        with pytest.raises(pytest.skip.Exception):
            backend_conftest._require_pg()
    assert len(calls) == 1
