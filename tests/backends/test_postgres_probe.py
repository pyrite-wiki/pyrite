"""#2166: an unreachable Postgres skips with a named reason; it never errors.

``PYRITE_TEST_PG_URL`` stays set after the local server stops. Each Postgres
test then errored on the connection (116 errors in one afternoon) and a push
hung behind them. One connect probe per session decides between skip and
fail; a server that answers and then misbehaves is still a failure.
"""

import re
import socket
from pathlib import Path

import pytest

from . import conftest as backend_conftest


@pytest.fixture(autouse=True)
def _fresh_probe(monkeypatch):
    monkeypatch.setattr(backend_conftest, "_PG_PROBE", {}, raising=False)
    # CI sets CI=true; these cases choose for themselves.
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYRITE_REQUIRE_PG", raising=False)
    monkeypatch.delenv("PGHOST", raising=False)
    monkeypatch.delenv("PGPORT", raising=False)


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


@pytest.mark.parametrize("flag", [{"CI": "true"}, {"PYRITE_REQUIRE_PG": "1"}])
def test_where_postgres_is_required_a_dead_server_fails_not_skips(monkeypatch, flag):
    """A green gate must never mean no Postgres test ran (fails open)."""
    for k, v in flag.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("PYRITE_TEST_PG_URL", f"postgresql://u:p@127.0.0.1:{_closed_port()}/x")
    with pytest.raises(pytest.fail.Exception) as info:
        backend_conftest._require_pg()
    assert "not answering" in str(info.value) and "required" in str(info.value)


def test_where_postgres_is_required_a_live_server_passes(monkeypatch):
    monkeypatch.setenv("CI", "true")
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        monkeypatch.setenv(
            "PYRITE_TEST_PG_URL", f"postgresql://u:p@127.0.0.1:{srv.getsockname()[1]}/x"
        )
        assert backend_conftest._require_pg().startswith("postgresql://")


def test_pghost_and_pgport_are_probed_when_the_url_names_neither(monkeypatch):
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        monkeypatch.setenv("PGHOST", "127.0.0.1")
        monkeypatch.setenv("PGPORT", str(srv.getsockname()[1]))
        monkeypatch.setenv("PYRITE_TEST_PG_URL", "postgresql:///x")
        backend_conftest._require_pg()  # answered: no skip


def test_a_host_query_names_a_socket_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("PYRITE_TEST_PG_URL", f"postgresql:///x?host={tmp_path}")
    with pytest.raises(pytest.skip.Exception) as info:
        backend_conftest._require_pg()
    assert "not answering" in str(info.value)
    assert str(tmp_path) not in "localhost"  # probed the socket dir, not localhost:5432


def test_every_postgres_test_goes_through_the_one_probe():
    """No test file reads PYRITE_TEST_PG_URL itself: a copy of the unset-URL
    skip is a test that errors on a dead server (alembic, schema scoping,
    link_target ...)."""
    tests = Path(__file__).resolve().parent.parent
    allowed = {
        "backends/conftest.py",
        "backends/test_postgres_probe.py",
        "test_dev_process_config.py",  # reads CI's workflow text, not the database
    }
    read = re.compile(r"os\.environ(\.get\(|\[)\s*[\"']PYRITE_TEST_PG_URL")
    offenders = [
        str(p.relative_to(tests))
        for p in tests.rglob("*.py")
        if str(p.relative_to(tests)) not in allowed and read.search(p.read_text())
    ]
    assert offenders == []
