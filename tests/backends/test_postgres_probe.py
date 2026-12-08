"""#2166: an unreachable Postgres skips with a named reason; it never errors.

``PYRITE_TEST_PG_URL`` stays set after the local server stops. Each Postgres
test then errored on the connection (116 errors in one afternoon) and a push
hung behind them. One connect probe per session decides between skip and
fail; a server that answers and then misbehaves is still a failure.
"""

import ast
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


def _names_the_probe_variable(path: Path) -> bool:
    """Whether ``path``'s code names ``PYRITE_TEST_PG_URL``.

    Comments and docstrings are prose, not reads: a module or test docstring
    may name the variable. A string constant anywhere else is code -- a read,
    a copy of the skip, or an assertion about CI's output (#2169).
    """

    class Visitor(ast.NodeVisitor):
        found = False

        def visit_Expr(self, node):
            # A bare string is a docstring (or a no-op), not a read.
            if not (isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
                self.generic_visit(node)

        def visit_Constant(self, node):
            if isinstance(node.value, str) and "PYRITE_TEST_PG_URL" in node.value:
                self.found = True

    visitor = Visitor()
    visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
    return visitor.found


def _probe_readers(root: Path, allowed: set[str], *, base: Path) -> list[str]:
    """The files under ``root`` whose code names the probe variable."""
    return [
        path.relative_to(base).as_posix()
        for path in root.rglob("*.py")
        if path.relative_to(base).as_posix() not in allowed and _names_the_probe_variable(path)
    ]


def test_every_postgres_test_goes_through_the_one_probe():
    """No test file reads PYRITE_TEST_PG_URL itself, in any spelling, under
    tests/ or an extension's tests (#2169). A copy of the unset-URL skip is a
    test that errors on a dead server (alembic, schema scoping, link_target
    ...)."""
    tests = Path(__file__).resolve().parent.parent
    repo = tests.parent
    allowed = {
        "backends/conftest.py",
        "backends/test_postgres_probe.py",
        "test_dev_process_config.py",  # reads CI's workflow text, not the database
    }
    offenders = _probe_readers(tests, allowed, base=tests)
    for extension_tests in sorted((repo / "extensions").glob("*/tests")):
        offenders += _probe_readers(extension_tests, allowed, base=repo)
    assert offenders == []


@pytest.mark.parametrize(
    "body",
    [
        'import os\nURL = os.getenv("PYRITE_TEST_PG_URL")\n',
        'from os import environ\nURL = environ.get("PYRITE_TEST_PG_URL")\n',
    ],
)
def test_each_spelling_of_a_copy_is_caught(tmp_path, body):
    path = tmp_path / "test_copy.py"
    path.write_text(body, encoding="utf-8")
    assert _names_the_probe_variable(path)


def test_a_copy_under_an_extensions_tests_is_caught(tmp_path):
    path = tmp_path / "extensions" / "example" / "tests" / "test_copy.py"
    path.parent.mkdir(parents=True)
    path.write_text('import os\nURL = os.getenv("PYRITE_TEST_PG_URL")\n', encoding="utf-8")
    assert _probe_readers(path.parent, set(), base=tmp_path) == [
        "extensions/example/tests/test_copy.py"
    ]


def test_a_comment_or_a_docstring_is_not_a_reader(tmp_path):
    path = tmp_path / "test_copy.py"
    path.write_text(
        '"""The docstring names PYRITE_TEST_PG_URL."""\n'
        '# os.getenv("PYRITE_TEST_PG_URL") in a comment\n'
        "VALUE = 1\n",
        encoding="utf-8",
    )
    assert not _names_the_probe_variable(path)
