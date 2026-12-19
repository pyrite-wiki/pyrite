"""Contract tests keeping user-facing docs aligned with live code (#2537)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from pyrite_software_kb.plugin import SoftwareKBPlugin
from pyrite_software_kb.workflows import claim_refusal

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCS = REPO_ROOT / "docs"


def _github_heading_anchor(heading_text: str) -> str:
    """Compute the GitHub-style Markdown anchor slug for a heading."""
    slug = heading_text.strip().lower()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"\s+", "-", slug)
    return slug


def test_agentic_development_tutorial_matches_python_floor_and_claim_refusal():
    """#2537 item 1: agentic-development.md matches pyproject.toml Python floor and claim_refusal."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    requires_python = pyproject["project"]["requires-python"]
    min_version = requires_python.lstrip(">=").strip()

    tutorial = (DOCS / "tutorials" / "agentic-development.md").read_text(encoding="utf-8")
    assert f"Python {min_version}" in tutorial

    expected_refusal = claim_refusal("in_progress")
    assert expected_refusal is not None
    assert f"Error: {expected_refusal}" in tutorial
    assert "`claim_refusal`" in tutorial
    # Act 1 installs v0.27.0 while dev carries #2364; both versions must be labeled.
    # The claim block shows the tag's output and the version note gives dev's.
    # Update both (and these asserts) at the next release, when Act 1 moves tags.
    assert "post-`v0.27.0`" in tutorial
    assert "On the `v0.27.0` tag installed in Act 1" in tutorial


def test_upgrading_format_defaults_anchor_matches_json_contracts_heading():
    """#2537 item 2: upgrading.md links to the exact GitHub anchor in json-contracts.md."""
    upgrading = (DOCS / "upgrading.md").read_text(encoding="utf-8")
    assert "json-contracts.md#format-defaults" not in upgrading
    assert "json-contracts.md#--format-defaults" in upgrading

    contracts = (DOCS / "json-contracts.md").read_text(encoding="utf-8")
    anchors = {
        _github_heading_anchor(match.group(1))
        for match in re.finditer(r"^#{1,6}\s+(.+?)\s*$", contracts, re.M)
    }
    assert "--format-defaults" in anchors


def test_plugins_doc_lists_all_software_kb_relationship_pairs():
    """#2537 item 3: docs/plugins.md lists every relationship pair declared by SoftwareKBPlugin."""
    plugins_doc = (DOCS / "plugins.md").read_text(encoding="utf-8")
    rel_line_match = re.search(r"^- \*\*Relationships:\*\*(.+)$", plugins_doc, re.M)
    assert rel_line_match is not None
    documented = set(re.findall(r"`([a-z_]+)`", rel_line_match.group(1)))

    declared = SoftwareKBPlugin().get_relationship_types()
    pairs: set[frozenset[str]] = set()
    for name, spec in declared.items():
        inverse = spec.get("inverse")
        pairs.add(frozenset({name, inverse}) if inverse else frozenset({name}))

    missing_pairs = [sorted(pair) for pair in pairs if not (pair & documented)]
    assert not missing_pairs, f"docs/plugins.md omits software-kb relation pairs: {missing_pairs}"


def test_tasks_doc_mcp_table_covers_every_registered_task_tool(tmp_path):
    """#2537 item 4: docs/tasks.md MCP table includes every registered task_* tool and tier."""
    from pyrite.config import PyriteConfig, Settings
    from pyrite.server.mcp_server import PyriteMCPServer

    config = PyriteConfig(
        knowledge_bases=[],
        settings=Settings(index_path=tmp_path / "index.db"),
    )
    server = PyriteMCPServer(config, tier="admin")
    try:
        tasks_doc = (DOCS / "tasks.md").read_text(encoding="utf-8")
        documented = dict(
            re.findall(r"^\|[^|]+\|[^|]+\| (task_\w+) \| (read|write) \|", tasks_doc, re.M)
        )

        registered = {
            name: server._tool_tiers[name] for name in server.tools if name.startswith("task_")
        }
        assert "task_ancestors" in registered
        assert "task_subtree" in registered
        assert documented == registered

        # Clarify that task get returns only immediate relationships; full traversal needs MCP or repeated calls.
        assert "repeated `task get` calls" in tasks_doc
        for tool_name in ("task_ancestors", "task_subtree"):
            row = re.search(rf"^\|[^|]+\|([^|]+)\| {tool_name} \| read \|$", tasks_doc, re.M)
            assert row is not None
            cli_col = row.group(1).lower()
            assert "mcp only" in cli_col and "repeat" in cli_col
    finally:
        server.db.close()
