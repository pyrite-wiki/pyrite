"""Contract tests keeping .claude/skills/kb/SKILL.md aligned with live code (#2536)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pyrite_software_kb.entry_types import (
    ADR_STATUSES,
    BACKLOG_EFFORTS,
    BACKLOG_KINDS,
    BACKLOG_PRIORITIES,
    BACKLOG_STATUSES,
)
from pyrite_software_kb.plugin import SoftwareKBPlugin
from typer.main import get_command

from pyrite.cli import app
from pyrite.models import ENTRY_TYPE_REGISTRY
from pyrite.services.search_service import SearchService
from tests.test_doc_kb_lifecycle_skill import (
    _typers_click_exception,
    commands,
    parse_command,
)

REPO = Path(__file__).resolve().parents[1]
KB_SKILL = REPO / ".claude" / "skills" / "kb" / "SKILL.md"


def _section(text: str, heading: str) -> str:
    """Return the markdown body under ``heading`` up to the next heading of same/higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    pattern = re.compile(
        rf"^{re.escape(heading)}\s*$\n(.*?)(?=^#{{1,{level}}}\s|\Z)",
        re.M | re.S,
    )
    match = pattern.search(text)
    assert match is not None, f"Heading {heading!r} not found in {KB_SKILL}"
    return match.group(1)


def _backtick_tokens(line: str) -> set[str]:
    return set(re.findall(r"`([^`]+)`", line))


def _yaml_pipe_values(block: str, key: str) -> set[str]:
    match = re.search(rf"^{re.escape(key)}:\s*(.+)$", block, re.M)
    assert match is not None, f"YAML key {key!r} not found in backlog item format block"
    return {part.strip() for part in match.group(1).split("|") if part.strip()}


def test_kb_skill_fts5_exclusion_uses_not_not_bare_hyphen():
    """#2536 item 1: FTS5 exclusion uses NOT, never a bare -word token."""
    text = KB_SKILL.read_text(encoding="utf-8")
    search_section = _section(text, "### Search")

    # No inline FTS5 snippet or search example may teach a bare `-word` exclusion.
    bare_hyphen_exclusions = re.findall(r"`[^`\n]*\b\w+\s+-\w+[^`\n]*`", search_section)
    assert not bare_hyphen_exclusions, (
        f"Search section teaches bare -word exclusion (auto-quoted as literal): "
        f"{bare_hyphen_exclusions}"
    )
    for line in search_section.splitlines():
        if line.strip().startswith("pyrite search "):
            query_match = re.search(r'pyrite search\s+"([^"]+)"', line)
            if query_match:
                assert not re.search(r"\b\w+\s+-\w+", query_match.group(1)), line

    assert "NOT" in search_section
    assert "storage NOT legacy" in search_section

    # Pin the live sanitizer contract that makes NOT required and keeps hyphenated literals quoted.
    assert SearchService.sanitize_fts_query("storage -legacy") == 'storage "-legacy"'
    assert SearchService.sanitize_fts_query("storage NOT legacy") == "storage NOT legacy"
    assert SearchService.sanitize_fts_query("cross-link") == '"cross-link"'
    assert SearchService.sanitize_fts_query('"cross-link"') == '"cross-link"'


def test_kb_skill_list_default_format_matches_cli():
    """#2536 item 2: `pyrite list` defaults to JSON; `--format rich` prints a table."""
    list_cmd = get_command(app).commands["list"]
    format_param = next(p for p in list_cmd.params if "--format" in p.opts)
    assert format_param.default == "json"

    text = KB_SKILL.read_text(encoding="utf-8")
    assert "# Table of KBs" not in text

    list_lines = [line for line in text.splitlines() if re.match(r"^\s*pyrite list(?:\s|$)", line)]
    assert list_lines, "Expected at least one `pyrite list` example in SKILL.md"
    for line in list_lines:
        assert "json" in line.lower(), f"`pyrite list` line omits JSON default: {line}"
        assert "--format rich" in line, f"`pyrite list` line omits `--format rich`: {line}"


def test_kb_skill_lists_every_core_entry_type():
    """#2536 item 3: Core types list matches ENTRY_TYPE_REGISTRY."""
    text = KB_SKILL.read_text(encoding="utf-8")
    match = re.search(r"^Core types also available:(.+)$", text, re.M)
    assert match is not None, "Core types line not found in SKILL.md"

    documented = _backtick_tokens(match.group(1))
    registered = set(ENTRY_TYPE_REGISTRY.keys())
    assert documented == registered


def test_kb_skill_sw_backlog_does_not_claim_direct_frontmatter_reads():
    """#2536 item 4: `pyrite sw backlog` queries the SQLite index, not frontmatter directly."""
    text = KB_SKILL.read_text(encoding="utf-8")
    normalized = re.sub(r"\s+", " ", text).lower()

    assert "reads frontmatter directly" not in normalized
    backlog_section = re.sub(r"\s+", " ", _section(text, "### Backlog Management")).lower()
    assert "sqlite" in backlog_section or "index" in backlog_section
    assert "`pyrite sw backlog`" in _section(text, "### Backlog Management")


def test_kb_skill_software_kb_type_table_and_enums_match_plugin():
    """#2536 item 5: software-kb type table and status/priority/effort enums match entry_types.py."""
    text = KB_SKILL.read_text(encoding="utf-8")

    # Entry types table covers every type registered by SoftwareKBPlugin.
    types_section = _section(text, "### Entry types and fields")
    table_types = set(re.findall(r"^\|\s*`([a-z_]+)`\s*\|", types_section, re.M))
    registered_sw_types = set(SoftwareKBPlugin().get_entry_types().keys())
    assert table_types == registered_sw_types

    # Status enums section lists every ADR status, backlog status, priority, and effort.
    enums_section = _section(text, "### Status enums")
    adr_line = re.search(r"^- \*\*ADR\*\*:(.+)$", enums_section, re.M)
    backlog_line = re.search(r"^- \*\*Backlog\*\*:(.+)$", enums_section, re.M)
    priority_line = re.search(r"^- \*\*Backlog priority\*\*:(.+)$", enums_section, re.M)
    effort_line = re.search(r"^- \*\*Backlog effort\*\*:(.+)$", enums_section, re.M)
    assert adr_line and backlog_line and priority_line and effort_line

    assert set(ADR_STATUSES) <= _backtick_tokens(adr_line.group(1))
    assert set(BACKLOG_STATUSES) <= _backtick_tokens(backlog_line.group(1))
    assert set(BACKLOG_PRIORITIES) <= _backtick_tokens(priority_line.group(1))
    assert set(BACKLOG_EFFORTS) <= _backtick_tokens(effort_line.group(1))

    # Backlog item file format YAML block agrees with entry_types.py constants.
    format_section = _section(text, "### Backlog item file format:")
    yaml_match = re.search(r"```yaml\n(.*?)```", format_section, re.S)
    assert yaml_match is not None
    yaml_block = yaml_match.group(1)

    assert _yaml_pipe_values(yaml_block, "kind") == set(BACKLOG_KINDS)
    assert _yaml_pipe_values(yaml_block, "status") == set(BACKLOG_STATUSES)
    assert _yaml_pipe_values(yaml_block, "priority") == set(BACKLOG_PRIORITIES)
    assert _yaml_pipe_values(yaml_block, "effort") == set(BACKLOG_EFFORTS)


@pytest.mark.control(
    reason="Every pyrite command example in .claude/skills/kb/SKILL.md already parses cleanly on dev."
)
def test_kb_skill_all_commands_parse():
    """All `pyrite` command examples in SKILL.md parse cleanly against the live Typer CLI."""
    text = KB_SKILL.read_text(encoding="utf-8")
    joined = re.sub(r"\\\n\s*", " ", text)
    errors: list[str] = []
    count = 0
    for example in commands(joined):
        clean = re.split(r"\s+#\s|\s+\|\s*#", example)[0].strip()
        count += 1
        try:
            parse_command(clean)
        except _typers_click_exception() as exc:
            errors.append(f"{clean}: {exc.format_message()}")
    assert count >= 50, f"Expected at least 50 pyrite commands in SKILL.md, found {count}"
    assert not errors, "\n".join(errors)
