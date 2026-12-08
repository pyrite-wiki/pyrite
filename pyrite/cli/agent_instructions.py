"""Canonical `AGENTS.md` project-memory block printed by `pyrite init -t software` (#1867).

Single source of truth shared by ``pyrite init -t software`` and
``docs/agent-instructions.md`` (pinned equal by
``tests/test_init_agents_block.py``).
"""

from __future__ import annotations

from pathlib import Path

AGENT_INSTRUCTIONS_DOCS_PATH = "docs/agent-instructions.md"
AGENT_INSTRUCTIONS_DOCS_URL = (
    "https://github.com/pyrite-wiki/pyrite/blob/dev/docs/agent-instructions.md"
)

SOFTWARE_AGENT_INSTRUCTIONS_TEMPLATE = """\
## Project memory (Pyrite)

- The KB `<kb>` lives in `<kb-dir>`. It needs the pyrite-software-kb extension for `pyrite sw`.
- First session on a fresh clone: `pyrite kb discover --add` (it registers and indexes the KB).
- Start each session with the session-start skill, or: `pyrite orient -k <kb> --detail brief`, then `pyrite sw board -k <kb>`.
- Before editing a module: `pyrite get <component> -k <kb>` and `pyrite backlinks <component> -k <kb>`; read every linked ADR.
- Close work with the session-wrap skill: `pyrite sw log <id> -k <kb> -s "<summary>"`, link the item to its ADRs, `pyrite sw submit <id> -k <kb>`.
- An empty list can mean "not indexed": run `pyrite index sync` and retry before concluding.
- Never hand-edit frontmatter; use `pyrite create`, `pyrite update` and `pyrite link`."""


def render_software_agent_instructions(
    kb_name: str,
    kb_path: Path,
    *,
    cwd: Path | None = None,
) -> str:
    """Render the software project-memory block with the KB's name and directory."""
    base = (cwd if cwd is not None else Path.cwd()).resolve()
    resolved = kb_path.resolve()
    if resolved == base:
        kb_dir = "."
    elif resolved.is_relative_to(base):
        kb_dir = resolved.relative_to(base).as_posix()
    else:
        kb_dir = str(resolved)
    return SOFTWARE_AGENT_INSTRUCTIONS_TEMPLATE.replace("<kb>", kb_name).replace("<kb-dir>", kb_dir)
