"""Every `pyrite <command>` named in docs/ resolves against the CLI tree (#2267)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import typer.main

from pyrite.cli import app

REPO = Path(__file__).resolve().parent.parent
DOCS = REPO / "docs"

# Names intentionally present in docs/ that do not resolve in the current CLI tree.
# Each entry must match at least once in its file; stale rows fail the test.
ALLOWED_UNRESOLVED: dict[tuple[str, str], str] = {
    ("docs/upgrading.md", "cascade"): "a removed command, named on purpose",
    ("docs/json-contracts.md", "index embed-status"): "#2261, still open",
}

_FENCE_RE = re.compile(r"^```[^\n]*\n(.*?)^```", re.M | re.S)
_BACKTICK_RE = re.compile(r"`([^`]+)`")
_CMD_PREFIX_RE = re.compile(r"^(?:\$\s+)?(?:\.venv/bin/)?pyrite\s+(.*)")
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9-]*")


def _extract_command_mentions(text: str) -> list[tuple[int, list[str]]]:
    """Return ``(line_number, words)`` for every ``pyrite <word>...`` mention."""
    mentions: list[tuple[int, list[str]]] = []

    def _collect_backticks(chunk: str, base_offset: int) -> None:
        for m in _BACKTICK_RE.finditer(chunk):
            inner = " ".join(m.group(1).split())
            cmd_match = _CMD_PREFIX_RE.match(inner)
            if cmd_match:
                line = text.count("\n", 0, base_offset + m.start()) + 1
                mentions.append((line, cmd_match.group(1).split()))

    pos = 0
    for fence in _FENCE_RE.finditer(text):
        _collect_backticks(text[pos : fence.start()], pos)
        body_start = fence.start(1)
        base_line = text.count("\n", 0, body_start) + 1
        for offset, line_str in enumerate(fence.group(1).splitlines()):
            cmd_match = _CMD_PREFIX_RE.match(line_str.lstrip())
            if cmd_match:
                mentions.append((base_line + offset, cmd_match.group(1).split()))
        pos = fence.end()
    _collect_backticks(text[pos:], pos)
    return mentions


def _resolve_command(root, words: list[str]) -> str | None:
    """Walk the Typer command tree one word at a time.

    Returns the failing command prefix (space-joined) if a word that should be
    a subcommand of a group is not one, or ``None`` if it resolves.
    """
    cmd = root
    matched: list[str] = []
    for word in words:
        if word.startswith("-") or word.startswith("<") or not _WORD_RE.fullmatch(word):
            break
        subcommands = getattr(cmd, "commands", None)
        if subcommands is None:
            break
        if word in subcommands:
            matched.append(word)
            cmd = subcommands[word]
        else:
            return " ".join([*matched, word])
    return None


def _find_doc_command_problems(
    docs_dir: Path,
    allowed: dict[tuple[str, str], str],
    repo_root: Path = REPO,
) -> tuple[list[str], set[tuple[str, str]]]:
    root = typer.main.get_command(app)
    failures: list[str] = []
    seen_allowed: set[tuple[str, str]] = set()

    for path in sorted(docs_dir.rglob("*.md")):
        rel = path.relative_to(repo_root).as_posix()
        text = path.read_text(encoding="utf-8")
        for line, words in _extract_command_mentions(text):
            bad = _resolve_command(root, words)
            if bad is None:
                continue
            key = (rel, bad)
            if key in allowed:
                seen_allowed.add(key)
            else:
                failures.append(f"{rel}:{line}: unknown command `pyrite {bad}`")

    stale = set(allowed) - seen_allowed
    return failures, stale


def test_docs_name_real_commands():
    failures, stale = _find_doc_command_problems(DOCS, ALLOWED_UNRESOLVED)
    assert not failures, "Docs name unknown pyrite commands:\n" + "\n".join(failures)
    assert not stale, f"Stale entries in ALLOWED_UNRESOLVED (no longer in docs): {sorted(stale)}"


def test_stale_allowed_entry_fails(tmp_path):
    doc = tmp_path / "docs" / "sample.md"
    doc.parent.mkdir()
    doc.write_text("Run `pyrite kb list`.\n", encoding="utf-8")
    stale_allowed = {("docs/sample.md", "nonexistent"): "stale"}
    failures, stale = _find_doc_command_problems(doc.parent, stale_allowed, repo_root=tmp_path)
    assert not failures
    assert stale == {("docs/sample.md", "nonexistent")}
