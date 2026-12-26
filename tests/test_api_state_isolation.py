"""
Tests for API state isolation — app.state replaces module-level globals.

Verifies that each app instance manages its own config/db/services via app.state,
eliminating cross-test contamination from shared module-level singletons.
"""

import tempfile
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi", reason="fastapi not installed")
from fastapi.testclient import TestClient

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.storage.database import PyriteDB

pytestmark = pytest.mark.core  # the local smoke set; see scripts/test-affected


class TestAppStateIsolation:
    """Verify that create_app stores DI state on app.state, not module globals."""

    def test_two_apps_have_independent_state(self):
        """Two apps created with different configs should not share state."""
        from pyrite.server.api import create_app

        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            d1, d2 = Path(d1), Path(d2)

            kb1 = d1 / "kb"
            kb1.mkdir()
            kb2 = d2 / "kb"
            kb2.mkdir()

            config1 = PyriteConfig(
                knowledge_bases=[KBConfig(name="kb-one", path=kb1, kb_type="generic")],
                settings=Settings(index_path=d1 / "index.db"),
            )
            config2 = PyriteConfig(
                knowledge_bases=[KBConfig(name="kb-two", path=kb2, kb_type="generic")],
                settings=Settings(index_path=d2 / "index.db"),
            )

            app1 = create_app(config=config1)
            app2 = create_app(config=config2)

            # Each app should store its own config on app.state
            assert hasattr(app1.state, "pyrite_config")
            assert hasattr(app2.state, "pyrite_config")
            assert app1.state.pyrite_config is config1
            assert app2.state.pyrite_config is config2

    def test_no_module_level_globals_after_create(self):
        """After create_app, module-level _config/_db/_kb_service should not exist."""
        import pyrite.server.api as api_module
        from pyrite.server.api import create_app

        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            kb = d / "kb"
            kb.mkdir()
            config = PyriteConfig(
                knowledge_bases=[KBConfig(name="test", path=kb, kb_type="generic")],
                settings=Settings(index_path=d / "index.db"),
            )
            create_app(config=config)

            # Module globals should not be used for state
            assert not hasattr(api_module, "_config") or api_module._config is None
            assert not hasattr(api_module, "_db") or api_module._db is None
            assert not hasattr(api_module, "_kb_service") or api_module._kb_service is None

    def test_dependencies_use_app_state(self):
        """get_config and get_db read the state of the app being served, with no
        dependency override in between (#2695)."""
        from starlette.requests import HTTPConnection

        from pyrite.server.api import create_app, get_config

        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            kb = d / "kb"
            kb.mkdir()
            config = PyriteConfig(
                knowledge_bases=[KBConfig(name="test", path=kb, kb_type="generic")],
                settings=Settings(index_path=d / "index.db"),
            )
            app = create_app(config=config)

            assert app.dependency_overrides == {}
            connection = HTTPConnection({"type": "http", "app": app})
            assert get_config(connection) is config

            client = TestClient(app)
            # /api/kbs should use the correct config
            resp = client.get("/api/kbs")
            assert resp.status_code == 200
            data = resp.json()
            assert data["total"] == 1
            assert data["kbs"][0]["name"] == "test"

    def test_invalidate_llm_service_uses_app_state(self):
        """app.state should have a pyrite_llm_service attribute."""
        from pyrite.server.api import create_app

        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            kb = d / "kb"
            kb.mkdir()
            config = PyriteConfig(
                knowledge_bases=[KBConfig(name="test", path=kb, kb_type="generic")],
                settings=Settings(index_path=d / "index.db"),
            )
            app = create_app(config=config)
            assert hasattr(app.state, "pyrite_llm_service")

    def test_separate_apps_dont_share_db(self):
        """Each app should get its own DB instance, not a shared module global."""
        from contextlib import contextmanager

        from starlette.requests import HTTPConnection

        from pyrite.server.api import create_app, get_db

        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            d1, d2 = Path(d1), Path(d2)
            for d in (d1, d2):
                (d / "kb").mkdir()

            config1 = PyriteConfig(
                knowledge_bases=[KBConfig(name="kb1", path=d1 / "kb", kb_type="generic")],
                settings=Settings(index_path=d1 / "index.db"),
            )
            config2 = PyriteConfig(
                knowledge_bases=[KBConfig(name="kb2", path=d2 / "kb", kb_type="generic")],
                settings=Settings(index_path=d2 / "index.db"),
            )

            app1 = create_app(config=config1)
            app2 = create_app(config=config2)

            opened = contextmanager(get_db)
            with (
                opened(HTTPConnection({"type": "http", "app": app1})) as db1,
                opened(HTTPConnection({"type": "http", "app": app2})) as db2,
            ):
                assert Path(db1.db_path) == (d1 / "index.db").resolve()
                assert Path(db2.db_path) == (d2 / "index.db").resolve()
