"""Regression tests for #2148: wiki_protect and wiki_assess_quality.

Both tools used to answer ``{"protected": True}`` / ``{"assessed": True}``
without writing anything and without checking that the entry exists. These
tests pin the write-through behaviour: the entry must exist, the stored
field must change, and a missing entry must raise, not answer success.
"""

import pytest
from pyrite_encyclopedia.plugin import EncyclopediaPlugin

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.exceptions import EntryNotFoundError, ValidationError
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager

KB = "wiki"
KB_YAML = """\
name: wiki
validation:
  enforce: true
types:
  article:
    description: Encyclopedia article
    required: [title]
    optional: [quality, review_status, protection_level, categories]
    subdirectory: articles/
  talk_page:
    description: Discussion page
    required: [title, article_id]
    optional: []
    subdirectory: talk/
policies:
  public: true
"""


@pytest.fixture
def write_env(tmp_path):
    """A KB with encyclopedia's preset, one article, and a live plugin."""
    kb_path = tmp_path / KB
    kb_path.mkdir()
    (kb_path / "kb.yaml").write_text(KB_YAML)
    (kb_path / "articles").mkdir()
    (kb_path / "talk").mkdir()
    db_path = tmp_path / "index.db"
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name=KB, path=kb_path, kb_type="encyclopedia")],
        settings=Settings(index_path=db_path, auto_embed=False),
    )
    db = PyriteDB(db_path)
    IndexManager(db, config).index_all()
    try:
        from pyrite.services.kb_service import KBService

        svc = KBService(config, db)
        svc.create_entry(
            kb_name=KB,
            entry_id="a1",
            title="An article",
            entry_type="article",
            body="Body text.",
            quality="stub",
            review_status="draft",
            protection_level="none",
        )
    finally:
        db.close()
    return {"config": config, "db_path": db_path, "kb_path": kb_path}


def _plugin_with(write_env):
    """A plugin whose handlers write through a KBService over the env."""
    from pyrite.plugins.context import PluginContext

    db = PyriteDB(write_env["db_path"])
    plugin = EncyclopediaPlugin()
    plugin._get_db = lambda: (db, False)
    plugin.set_context(PluginContext(config=write_env["config"], db=db))
    return plugin, db


class TestProtectWrites:
    def test_protect_sets_the_stored_field(self, write_env):
        plugin, db = _plugin_with(write_env)
        try:
            out = plugin._mcp_protect({"entry_id": "a1", "kb_name": KB, "level": "semi"})
            assert out == {"protected": True, "entry_id": "a1", "level": "semi"}

            from pyrite.services.kb_service import KBService

            entry = KBService(write_env["config"], db).get_entry("a1", KB, readable_kbs=None)
            assert entry["protection_level"] == "semi"
        finally:
            db.close()

    def test_protect_without_a_context_refuses(self, write_env):
        # ADR-0040: no load_config() fallback — without a server context the
        # tool refuses instead of building its own service.
        db = PyriteDB(write_env["db_path"])
        plugin = EncyclopediaPlugin()
        plugin._get_db = lambda: (db, True)
        with pytest.raises(ValidationError, match="needs a running server context"):
            plugin._mcp_protect({"entry_id": "a1", "kb_name": KB, "level": "semi"})

        # _get_db reported should_close=True, so the tool closed the db; verify
        # on a fresh connection that nothing was written.
        from pyrite.services.kb_service import KBService

        verify = PyriteDB(write_env["db_path"])
        try:
            entry = KBService(write_env["config"], verify).get_entry("a1", KB, readable_kbs=None)
            assert entry["protection_level"] == "none"
        finally:
            verify.close()

    def test_protect_on_a_missing_entry_raises(self, write_env):
        plugin, db = _plugin_with(write_env)
        try:
            with pytest.raises(EntryNotFoundError):
                plugin._mcp_protect({"entry_id": "ghost", "kb_name": KB, "level": "full"})
        finally:
            db.close()

    def test_protect_still_rejects_an_invalid_level(self, write_env):
        plugin, db = _plugin_with(write_env)
        try:
            out = plugin._mcp_protect({"entry_id": "a1", "kb_name": KB, "level": "wat"})
            assert out == {"error": "Invalid protection level: wat"}
        finally:
            db.close()


class TestAssessQualityWrites:
    def test_assess_sets_the_stored_field(self, write_env):
        plugin, db = _plugin_with(write_env)
        try:
            # 'C' has no minimum-source or minimum-body rule (validators.py),
            # so the write itself is the only thing under test.
            out = plugin._mcp_assess_quality({"entry_id": "a1", "kb_name": KB, "quality": "C"})
            assert out == {"assessed": True, "entry_id": "a1", "quality": "C"}

            from pyrite.services.kb_service import KBService

            entry = KBService(write_env["config"], db).get_entry("a1", KB, readable_kbs=None)
            assert entry["quality"] == "C"
        finally:
            db.close()

    def test_assess_on_a_missing_entry_raises(self, write_env):
        plugin, db = _plugin_with(write_env)
        try:
            with pytest.raises(EntryNotFoundError):
                plugin._mcp_assess_quality({"entry_id": "ghost", "kb_name": KB, "quality": "FA"})
        finally:
            db.close()

    def test_assess_still_rejects_an_invalid_level(self, write_env):
        plugin, db = _plugin_with(write_env)
        try:
            out = plugin._mcp_assess_quality({"entry_id": "a1", "kb_name": KB, "quality": "SP"})
            assert out == {"error": "Invalid quality: SP"}
        finally:
            db.close()

    def test_assess_without_a_context_refuses(self, write_env):
        db = PyriteDB(write_env["db_path"])
        plugin = EncyclopediaPlugin()
        plugin._get_db = lambda: (db, True)
        with pytest.raises(ValidationError, match="needs a running server context"):
            plugin._mcp_assess_quality({"entry_id": "a1", "kb_name": KB, "quality": "C"})

        # _get_db reported should_close=True, so the tool closed the db; verify
        # on a fresh connection that nothing was written.
        from pyrite.services.kb_service import KBService

        verify = PyriteDB(write_env["db_path"])
        try:
            entry = KBService(write_env["config"], verify).get_entry("a1", KB, readable_kbs=None)
            assert entry["quality"] == "stub"
        finally:
            verify.close()
