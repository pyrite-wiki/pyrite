"""Tests for the Template Service."""

import tempfile
from pathlib import Path

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.exceptions import KBNotFoundError
from pyrite.services.template_service import FrontmatterError, TemplateService


@pytest.fixture
def kb_dir():
    """Create a temporary KB directory with sample templates."""
    with tempfile.TemporaryDirectory() as tmpdir:
        kb_path = Path(tmpdir) / "test-kb"
        kb_path.mkdir()
        tpl_dir = kb_path / "_templates"
        tpl_dir.mkdir()

        # meeting-note template
        (tpl_dir / "meeting-note.md").write_text(
            "---\n"
            'template_name: "Meeting Note"\n'
            'template_description: "Template for meeting notes"\n'
            "entry_type: meeting\n"
            "tags: [meeting]\n"
            "---\n"
            "## Attendees\n"
            "- {{attendees}}\n"
            "\n"
            "## Date: {{date}}\n"
            "\n"
            "## Notes\n"
            "{{notes}}\n"
        )

        # research-brief template
        (tpl_dir / "research-brief.md").write_text(
            "---\n"
            'template_name: "Research Brief"\n'
            'template_description: "Quick research summary"\n'
            "entry_type: note\n"
            "tags: [research]\n"
            "---\n"
            "# {{title}}\n"
            "\n"
            "**KB:** {{kb}}\n"
            "**Author:** {{author}}\n"
            "**Date:** {{date}}\n"
            "\n"
            "## Summary\n"
        )

        yield kb_path


@pytest.fixture
def empty_kb_dir():
    """Create a KB directory with no _templates folder."""
    with tempfile.TemporaryDirectory() as tmpdir:
        kb_path = Path(tmpdir) / "empty-kb"
        kb_path.mkdir()
        yield kb_path


@pytest.fixture
def config(kb_dir):
    """PyriteConfig with a single test KB."""
    return PyriteConfig(
        knowledge_bases=[
            KBConfig(name="test-kb", path=kb_dir, kb_type="generic"),
        ],
        settings=Settings(),
    )


@pytest.fixture
def config_empty(empty_kb_dir):
    """PyriteConfig with an empty KB (no _templates dir)."""
    return PyriteConfig(
        knowledge_bases=[
            KBConfig(name="empty-kb", path=empty_kb_dir, kb_type="generic"),
        ],
        settings=Settings(),
    )


@pytest.fixture
def svc(config):
    return TemplateService(config)


@pytest.fixture
def svc_empty(config_empty):
    return TemplateService(config_empty)


# ---- Listing tests ----


class TestListTemplates:
    def test_lists_templates_with_names_and_descriptions(self, svc):
        templates = svc.list_templates("test-kb")
        assert len(templates) == 2
        names = {t["name"] for t in templates}
        assert "Meeting Note" in names
        assert "Research Brief" in names

    def test_includes_entry_type(self, svc):
        templates = svc.list_templates("test-kb")
        by_name = {t["name"]: t for t in templates}
        assert by_name["Meeting Note"]["entry_type"] == "meeting"
        assert by_name["Research Brief"]["entry_type"] == "note"

    def test_empty_template_directory(self, svc_empty):
        templates = svc_empty.list_templates("empty-kb")
        assert templates == []

    def test_missing_kb_raises(self, svc):
        with pytest.raises(KBNotFoundError, match="not found"):
            svc.list_templates("nonexistent-kb")


# ---- Get template tests ----


class TestGetTemplate:
    def test_get_existing_template(self, svc):
        tpl = svc.get_template("test-kb", "meeting-note")
        assert tpl["name"] == "Meeting Note"
        assert tpl["description"] == "Template for meeting notes"
        assert tpl["entry_type"] == "meeting"
        assert "{{attendees}}" in tpl["body"]
        assert "tags" in tpl["frontmatter"]
        assert tpl["frontmatter"]["tags"] == ["meeting"]

    def test_frontmatter_excludes_template_meta_fields(self, svc):
        tpl = svc.get_template("test-kb", "meeting-note")
        assert "template_name" not in tpl["frontmatter"]
        assert "template_description" not in tpl["frontmatter"]

    def test_missing_template_raises(self, svc):
        with pytest.raises(FileNotFoundError, match="not found"):
            svc.get_template("test-kb", "nonexistent")

    def test_missing_kb_raises(self, svc):
        with pytest.raises(KBNotFoundError, match="not found"):
            svc.get_template("no-kb", "meeting-note")

    @pytest.mark.parametrize(
        "bad_name",
        [
            "../README",
            "../.hidden/secret",
            "sub/nested",
            "meeting-note\x00",
        ],
    )
    def test_traversal_or_separator_name_is_refused(self, svc, kb_dir, bad_name):
        """Template lookup stays inside _templates/: path separators, parent
        references, and NUL bytes never read files outside _templates/."""
        (kb_dir / "README.md").write_text("---\ntitle: Root Readme\n---\nSECRET_ROOT\n")
        hidden = kb_dir / ".hidden"
        hidden.mkdir(exist_ok=True)
        (hidden / "secret.md").write_text("---\ntitle: Secret\n---\nSECRET_HIDDEN\n")
        sub = kb_dir / "_templates" / "sub"
        sub.mkdir(exist_ok=True)
        (sub / "nested.md").write_text("---\ntitle: Nested\n---\nNESTED\n")

        with pytest.raises(FileNotFoundError):
            svc.get_template("test-kb", bad_name)

    @pytest.mark.control(
        reason="Negative control: empty, dot, and backslash names must also raise FileNotFoundError."
    )
    @pytest.mark.parametrize("bad_name", ["", ".", "..", "..\\.hidden\\secret"])
    def test_invalid_stem_names_raise_not_found(self, svc, bad_name):
        with pytest.raises(FileNotFoundError):
            svc.get_template("test-kb", bad_name)

    def test_symlink_from_templates_to_kb_root_file_is_refused(self, svc, kb_dir):
        """A symlink inside _templates/ pointing to a non-template file inside
        the same KB is refused rather than served as a template."""
        from pyrite.utils.kb_files import KBFileOutsideRootError

        hidden = kb_dir / ".hidden"
        hidden.mkdir(exist_ok=True)
        secret_file = hidden / "secret.md"
        secret_file.write_text("---\ntitle: Secret\n---\nSECRET_HIDDEN\n")
        link = kb_dir / "_templates" / "escape.md"
        link.symlink_to(secret_file)

        with pytest.raises(KBFileOutsideRootError):
            svc.get_template("test-kb", "escape")
        # list_templates also skips intra-KB symlinks escaping _templates/
        names = [t["name"] for t in svc.list_templates("test-kb")]
        assert "Secret" not in names and "escape" not in names

    def test_templates_dir_symlink_inside_kb_still_works_and_confines_escapes(self, tmp_path):
        """A hand-maintained KB whose `_templates` symlinks to another directory
        inside the same KB (e.g. `shared/templates/`) continues to list and serve
        templates there, while symlinks escaping that target folder are refused."""
        from pyrite.utils.kb_files import KBFileOutsideRootError

        kb = tmp_path / "linked-kb"
        shared = kb / "shared" / "templates"
        shared.mkdir(parents=True)
        (shared / "standup.md").write_text(
            "---\ntemplate_name: Standup\nentry_type: note\n---\nDaily standup\n"
        )
        hidden = kb / ".hidden"
        hidden.mkdir()
        secret = hidden / "secret.md"
        secret.write_text("---\ntitle: Secret\n---\nSECRET\n")
        (shared / "escape.md").symlink_to(secret)
        (kb / "_templates").symlink_to(shared)

        cfg = PyriteConfig(
            knowledge_bases=[KBConfig(name="linked-kb", path=kb, kb_type="generic")],
            settings=Settings(),
        )
        linked_svc = TemplateService(cfg)

        listed = linked_svc.list_templates("linked-kb")
        assert [t["name"] for t in listed] == ["Standup"]
        tpl = linked_svc.get_template("linked-kb", "standup")
        assert tpl["body"] == "Daily standup\n"

        with pytest.raises(KBFileOutsideRootError):
            linked_svc.get_template("linked-kb", "escape")

    def test_templates_dir_symlink_to_kb_root_is_refused(self, tmp_path):
        """A `_templates` symlink pointing to the KB root itself must not expose
        top-level files (such as README.md) as templates."""
        from pyrite.utils.kb_files import KBFileOutsideRootError

        kb = tmp_path / "rootlink-kb"
        kb.mkdir()
        (kb / "README.md").write_text("---\ntitle: Root Readme\n---\nTOP_SECRET\n")
        (kb / "_templates").symlink_to(kb)

        cfg = PyriteConfig(
            knowledge_bases=[KBConfig(name="rootlink-kb", path=kb, kb_type="generic")],
            settings=Settings(),
        )
        rootlink_svc = TemplateService(cfg)

        assert rootlink_svc.list_templates("rootlink-kb") == []
        with pytest.raises(KBFileOutsideRootError):
            rootlink_svc.get_template("rootlink-kb", "README")


# ---- Render tests ----


class TestRenderTemplate:
    def test_renders_builtin_date_variable(self, svc):
        result = svc.render_template("test-kb", "meeting-note", {})
        # Should contain today's date in YYYY-MM-DD format, not {{date}}
        assert "{{date}}" not in result["body"]
        import re

        assert re.search(r"\d{4}-\d{2}-\d{2}", result["body"])

    def test_renders_title_and_kb_variables(self, svc):
        result = svc.render_template(
            "test-kb",
            "research-brief",
            {"title": "My Research", "author": "Jane"},
        )
        assert "# My Research" in result["body"]
        assert "**KB:** test-kb" in result["body"]
        assert "**Author:** Jane" in result["body"]

    def test_leaves_custom_placeholders_intact(self, svc):
        result = svc.render_template("test-kb", "meeting-note", {})
        # {{attendees}} and {{notes}} are custom — should remain
        assert "{{attendees}}" in result["body"]
        assert "{{notes}}" in result["body"]

    def test_custom_variable_gets_replaced(self, svc):
        result = svc.render_template(
            "test-kb",
            "meeting-note",
            {"attendees": "Alice, Bob"},
        )
        assert "Alice, Bob" in result["body"]
        assert "{{attendees}}" not in result["body"]

    def test_returns_entry_type(self, svc):
        result = svc.render_template("test-kb", "meeting-note", {})
        assert result["entry_type"] == "meeting"

    def test_returns_frontmatter(self, svc):
        result = svc.render_template("test-kb", "meeting-note", {})
        assert result["frontmatter"]["tags"] == ["meeting"]

    def test_missing_template_raises(self, svc):
        with pytest.raises(FileNotFoundError):
            svc.render_template("test-kb", "nonexistent", {})

    def test_missing_kb_raises(self, svc):
        with pytest.raises(KBNotFoundError):
            svc.render_template("no-kb", "meeting-note", {})

    def test_invalid_date_or_deep_nesting_does_not_hide_other_templates(self, svc):
        kb_dir = svc._kb_path("test-kb") / "_templates"
        (kb_dir / "bad-date.md").write_text(
            "---\ncreated: 2024-02-30\n---\nBody\n", encoding="utf-8"
        )
        deep = "a:\n" + "".join("  " * i + "b:\n" for i in range(1, 210)) + "  " * 210 + "c: 1\n"
        (kb_dir / "deep.md").write_text(f"---\n{deep}---\nBody\n", encoding="utf-8")
        names = [t["name"] for t in svc.list_templates("test-kb")]
        assert "Meeting Note" in names
        assert "bad-date" not in names
        assert "deep" not in names
        with pytest.raises(FrontmatterError):
            svc.get_template("test-kb", "bad-date")
        with pytest.raises(FrontmatterError):
            svc.get_template("test-kb", "deep")
