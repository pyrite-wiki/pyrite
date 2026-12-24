"""Project instructions for coding agents.

The canonical `AGENTS.md` block (#1867) is shared by ``pyrite init -t software`` and
``docs/agent-instructions.md`` (pinned equal by
``tests/test_init_agents_block.py``). ``skill_app`` installs the project-local Pi skill.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Any

import typer

from ..arguments import SKILL_TARGET
from ..exceptions import ConflictError, UnsafeDestinationError, ValidationError, os_reason
from ..utils.atomic_write import ABSENT, atomic_write_text
from ..utils.kb_files import KBFiles
from .arguments import typer_bounds
from .outcome import Outcome
from .output import OUTPUT_FORMAT

AGENT_INSTRUCTIONS_DOCS_PATH = "docs/agent-instructions.md"
AGENT_INSTRUCTIONS_DOCS_URL = (
    "https://github.com/pyrite-wiki/pyrite/blob/dev/docs/agent-instructions.md"
)
AGENT_INSTRUCTIONS_BEGIN = "<!-- pyrite:project-memory:begin -->"
AGENT_INSTRUCTIONS_END = "<!-- pyrite:project-memory:end -->"
_HEADING_RE = re.compile(r"^## Project memory \(Pyrite\)\s*$", re.MULTILINE)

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


def _has_project_memory_block(text: str) -> bool:
    """True if ``text`` already has a Pyrite project-memory block, whether
    delimited by Pyrite's markers or pasted by hand from the docs."""
    normalized = text.replace("\r\n", "\n")
    return AGENT_INSTRUCTIONS_BEGIN in normalized or _HEADING_RE.search(normalized) is not None


def _check_agents_md_replaceable(real: Path) -> str | None:
    """Return a refusal reason if ``real`` cannot be safely atomically replaced,
    following ``kb/standards/pyrite-is-a-guest-in-state-it-does-not-own.md``."""
    try:
        st = os.stat(real)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return "is not a regular file"
    if not stat.S_IMODE(st.st_mode) & 0o222 or not os.access(real, os.W_OK):
        return "is read-only"
    if st.st_nlink > 1:
        return f"has {st.st_nlink} hard links and cannot be replaced atomically under every name"
    if hasattr(os, "geteuid") and os.geteuid() not in (0, st.st_uid):
        return "belongs to another user and cannot be replaced atomically"
    if not os.access(real.parent, os.W_OK | os.X_OK):
        return "is in a directory this user cannot write"
    return None


def write_agents_md_block(target: Path, block: str) -> dict[str, Any]:
    """Append the delimited project-memory block to ``target`` (guest-safe, #1903).

    Preserves every existing byte verbatim (including CRLF line endings and
    UTF-8 BOM), treats either a delimited block or a hand-pasted
    ``## Project memory (Pyrite)`` section as an idempotent no-op, follows
    valid symlinks without replacing the link itself, and raises a
    ``PyriteError`` (``UnsafeDestinationError`` or ``ConflictError``)
    untouched on read-only, dangling-symlink, hard-linked, concurrently
    modified, or non-UTF-8 files.
    """
    is_link = target.is_symlink()
    if is_link and not target.exists():
        raise UnsafeDestinationError(f"{target} is a dangling symbolic link; nothing was written.")

    real = target.resolve() if is_link else target
    marked = f"{AGENT_INSTRUCTIONS_BEGIN}\n{block}\n{AGENT_INSTRUCTIONS_END}"

    if real.exists():
        if not real.is_file():
            raise UnsafeDestinationError(f"{real} is not a regular file; nothing was written.")
        try:
            raw = real.read_bytes()
        except OSError as exc:
            raise UnsafeDestinationError(
                f"Cannot read {real}: {os_reason(exc)}; nothing was written."
            ) from exc
        try:
            decoded = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UnsafeDestinationError(
                f"{real} is not valid UTF-8; nothing was written."
            ) from exc
        if _has_project_memory_block(decoded):
            return {
                "status": "already_present",
                "path": str(target),
                "message": (
                    f"{target.name} already contains a Pyrite project-memory block; left unchanged."
                ),
            }
        why = _check_agents_md_replaceable(real)
        if why is not None:
            raise UnsafeDestinationError(f"{real} {why}; nothing was written.")

        nl = "\r\n" if b"\r\n" in raw else "\n"
        nl_bytes = nl.encode("ascii")
        if raw == b"":
            sep = ""
        elif raw.endswith(nl_bytes + nl_bytes):
            sep = ""
        elif raw.endswith(nl_bytes) or raw.endswith(b"\n"):
            sep = nl
        else:
            sep = nl + nl
        body = marked.replace("\n", nl)
        new_text = decoded + sep + body + nl

        # Re-read immediately before publish so a concurrent edit is not overwritten.
        try:
            current_raw = real.read_bytes()
        except OSError as exc:
            raise UnsafeDestinationError(
                f"Cannot re-read {real}: {os_reason(exc)}; nothing was written."
            ) from exc
        if current_raw != raw:
            raise ConflictError(f"{real} changed while init was running; nothing was written.")
        try:
            atomic_write_text(real, new_text)
        except OSError as exc:
            raise UnsafeDestinationError(
                f"Could not write {real}: {os_reason(exc)}; file left unchanged."
            ) from exc
        out: dict[str, Any] = {
            "status": "appended",
            "path": str(target),
            "message": f"Appended Pyrite project-memory block to {target.name}.",
        }
        if is_link:
            out["written_to"] = str(real)
        return out

    if not real.parent.exists() or not os.access(real.parent, os.W_OK | os.X_OK):
        raise UnsafeDestinationError(
            f"Directory {real.parent} is not writable; nothing was written."
        )
    try:
        atomic_write_text(real, marked + "\n")
    except OSError as exc:
        raise UnsafeDestinationError(f"Could not create {real}: {os_reason(exc)}.") from exc
    return {
        "status": "created",
        "path": str(target),
        "message": f"Created {target.name} with Pyrite project-memory block.",
    }


PI_SKILL = """\
---
name: pyrite
description: Use Pyrite to find, read, edit and validate entries in a local Markdown knowledge base.
---

# Work with a Pyrite knowledge base

Run these commands in Bash. Read JSON from stdout and diagnostics from stderr.
Start with `pyrite orient`. Set `KB` to a listed knowledge base and choose a
`TYPE` from its schema. Supply the quoted shell variables before each step.

```bash
pyrite orient -k "$KB"
pyrite search "$QUERY" -k "$KB"
pyrite get "$ID" -k "$KB"
```

Before writing, check the schema for required fields and search for duplicates.
For an update, use the latest `content_hash` from the entry as `HASH`. If it
changed, read the entry again before merging your edits.

```bash
pyrite create -k "$KB" -t "$TYPE" --title "$TITLE" -b "$BODY"
pyrite update "$ID" -k "$KB" -b "$BODY" --content-hash "$HASH"
pyrite qa validate "$KB"
```

Check the exit code before proceeding.

- `0` means success.
- `1` means a refusal, a failed check or no work done. Inspect the result.
- `2` means invalid usage. Check the command's `--help`.
- `3` means partial success. Identify which changes took effect before retrying.
"""


skill_app = typer.Typer(help="Install project skills for coding agents.", no_args_is_help=True)


def _install_pi_skill(root: Path) -> tuple[Path, str]:
    """Create the project skill exclusively, never replacing a local customization."""
    path = root / ".pi" / "skills" / "pyrite" / "SKILL.md"
    data = PI_SKILL.encode("utf-8")
    files = KBFiles(root)
    try:
        # Give a specific diagnostic here. KBFiles enforces the write boundary.
        current = root
        for part in path.relative_to(root).parts:
            current = current / part
            if current.is_symlink():
                raise UnsafeDestinationError("A link redirects the Pi skill path.")
            if current.exists() and not (
                current.is_file() if current == path else current.is_dir()
            ):
                raise ValidationError("Expected a regular SKILL.md file under .pi/skills/pyrite/.")
        existing = files.read_bytes(path)
        if existing is None:
            files.write_bytes(path, data, expect=ABSENT)
            return path, "created"
        if existing != data:
            raise ValidationError(
                "The existing Pi skill has different content.",
                suggestion="Review .pi/skills/pyrite/SKILL.md and move it aside before reinstalling.",
            )
        return path, "unchanged"
    except OSError as exc:
        raise ValidationError(f"Cannot install the Pi skill ({os_reason(exc)}).") from exc


@skill_app.command("install")
def skill_install(
    target: str = typer.Option(
        ..., "--target", **typer_bounds(SKILL_TARGET), help="Coding agent to configure (pi)."
    ),
    output_format: str = OUTPUT_FORMAT,
) -> Outcome:
    """Install the Pyrite skill in .pi/skills/pyrite/ without overwriting local edits."""
    path, status = _install_pi_skill(Path.cwd())
    return Outcome.done({"target": target, "path": str(path), "status": status})
