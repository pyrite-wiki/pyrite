"""Contract tests keeping white-labeling docs aligned with branding code (#2507)."""

from __future__ import annotations

import re
from pathlib import Path

from pyrite.services.branding_service import BrandingConfig, BrandingService

REPO_ROOT = Path(__file__).resolve().parent.parent
DOC_PATH = REPO_ROOT / "docs" / "deployment" / "white-labeling.md"
EXAMPLE_YAML = REPO_ROOT / "deploy" / "branding-examples" / "default" / "branding.yaml"
WEB_SRC = REPO_ROOT / "web" / "src"


def _svelte_sources_text() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in sorted(WEB_SRC.rglob("*.svelte")))


def test_white_labeling_doc_distinguishes_unwired_and_reserved_fields():
    """#2507: white-labeling.md must match /config/branding serialization and web/src/ usage."""
    doc = DOC_PATH.read_text(encoding="utf-8")
    public_keys = set(BrandingConfig().to_public_dict().keys())

    # 1. Theme logo/wordmark variants are parsed-only and omitted from /config/branding.
    for variant_field in ("logo_light", "logo_dark", "wordmark_light", "wordmark_dark"):
        assert variant_field not in public_keys
        assert f"`{variant_field}`" in doc or variant_field in doc
    assert "The frontend picks the variant matching the active theme" not in doc

    # 2. Favicon has no fallback to logo, and apple_touch_icon is omitted from /config/branding.
    assert BrandingConfig(logo="logo.png").favicon_url() is None
    assert "apple_touch_icon" not in public_keys
    assert "apple_touch_icon_url" not in public_keys
    assert "derived from logo if absent" not in doc
    assert "favicon source" not in doc

    # 3. tagline, support_url, and favicon_url are serialized by /config/branding
    #    but not rendered by any Svelte component under web/src/.
    svelte_code = _svelte_sources_text()
    for store_prop in ("tagline", "support_url", "favicon_url"):
        assert store_prop in public_keys
        assert f"brandStore.{store_prop}" not in svelte_code

    assert "Surfaced on the landing page" not in doc
    assert "shown in the UI" not in doc

    # The field table must explicitly classify serialized-only and parsed-only/reserved fields.
    for field_name in ("tagline", "support_url", "favicon"):
        row_match = re.search(rf"^\|\s*`{field_name}`\s*\|([^\n]+)\|$", doc, re.M)
        assert row_match is not None, f"Missing table row for `{field_name}` in {DOC_PATH}"
        row = row_match.group(1).lower()
        assert "serialized only" in row or (
            "not" in row and ("rendered" in row or "wired" in row)
        ), (
            f"Row for `{field_name}` should note it is serialized only / not rendered in the web UI: {row!r}"
        )

    apple_row = re.search(r"^\|\s*`apple_touch_icon`\s*\|([^\n]+)\|$", doc, re.M)
    assert apple_row is not None
    apple_text = apple_row.group(1).lower()
    assert "parsed-only" in apple_text or "reserved" in apple_text

    variants_row = re.search(
        r"^\|\s*`logo_light`[^|\n]+\|([^\n]+)\|$",
        doc,
        re.M,
    )
    assert variants_row is not None
    variants_text = variants_row.group(1).lower()
    assert "parsed-only" in variants_text or "reserved" in variants_text


def test_default_branding_example_matches_wiring_and_parses():
    """#2507: deploy/branding-examples/default/branding.yaml parses and makes no unwired UI claims."""
    example = EXAMPLE_YAML.read_text(encoding="utf-8")
    assert "shown in the UI" not in example
    assert "favicon source" not in example
    assert "(login, register, home)" not in example
    assert "system prompt" not in example.lower()
    assert "`user` message" in example
    assert "`pyrite-{tier}`" in example

    cfg = BrandingService(EXAMPLE_YAML.parent).get()
    assert cfg.name == "Pyrite"
    assert cfg.favicon_url() is None


def test_white_labeling_doc_matches_mcp_prompt_role_and_handshake_name(tmp_path):
    """#2507: white-labeling.md accurately describes the MCP user message and pyrite-{tier} name."""
    from pyrite.config import PyriteConfig, Settings
    from pyrite.server.mcp_server import PyriteMCPServer

    doc = DOC_PATH.read_text(encoding="utf-8")
    assert "system prompt" not in doc.lower()
    assert "`user` message" in doc
    assert "`pyrite-{tier}`" in doc

    mcp_src = (REPO_ROOT / "pyrite" / "server" / "mcp_server.py").read_text(encoding="utf-8")
    assert 'f"pyrite-{self.tier}"' in mcp_src

    config = PyriteConfig(
        knowledge_bases=[],
        settings=Settings(index_path=tmp_path / "index.db"),
    )
    server = PyriteMCPServer(config=config, tier="read")
    try:
        result = server._get_prompt("research_topic", {"topic": "anything"})
        assert result["messages"][0]["role"] == "user"
    finally:
        server.db.close()
