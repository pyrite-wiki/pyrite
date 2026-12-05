"""Where a file's frontmatter starts and ends: the one rule (design.md, principles 1 and 8).

The reference is the convention other tools follow -- Hugo's frontmatter
reader and YAML itself -- not Pyrite's old loader. Every place Pyrite departs
from it is listed under "Departures" below, pinned by a row in
``tests/test_frontmatter_splitter.py`` (``ORACLE``, with Hugo's recorded
answer beside it), and refuses visibly: a typed result that readers turn into
a ``FrontmatterError``, never a quiet change to what the file means. Nothing
else under ``pyrite/`` or ``extensions/`` may carry its own pattern for it
(the same test fails if one does).

The rule:

* A leading UTF-8 BOM and leading blank lines are ignored (Hugo does the same).
* The frontmatter opens with a ``---`` line: ``---``, then spaces, then the line
  end (``\\n`` or ``\\r\\n``). ``--- # comment`` also opens it. A first line that
  starts with ``---`` and is anything else (``----``, ``---x``, ``---`` + a tab or
  NBSP) is ``Malformed``: Hugo and both YAML parsers refuse it, so no reader may
  take it for plain text and read its YAML as body.
* It closes at the first later line that starts with ``---`` in column 0, and
  that line must be a delimiter of the same shape (blanks, or blanks and a
  ``# comment``, then the line end or the end of the file). An indented
  ``---`` (inside a block scalar) or a ``---`` inside a quoted value is not a
  delimiter. ``...`` does not close it.
* The body is everything after the closing line, stripped.

Departures from Hugo (each refused or stated, never silent):

* ``----``, ``---x``, ``---`` + a non-blank such as NBSP, in column 0 before the
  closing line: Hugo closes on the ``---`` prefix and reads the rest as body.
  Here that is ``Malformed``: the file is refused, with its line number.
* ``+++`` (TOML) and a leading ``{`` (JSON) frontmatter: Hugo reads them.
  Here that is ``Unsupported``: refused with a message naming the format.
* The ``# comment`` on a delimiter line belongs to the delimiter; Hugo leaves it
  at the start of the body.
* Leading blank lines before the opening ``---`` are ignored, as Hugo does. That
  reopens Tier A r1030's risk (prose between two body rules read as YAML) for
  files that start with blank lines: such a file is read as frontmatter when the
  text between the rules parses as a mapping, and indexes with an empty title.
  Hugo agrees with this reading; it is a stated limit, not a refusal.

The result carries the span so a writer can edit in place without splitting
again. Offsets index the text exactly as given (BOM and CRLF included)::

    text[open_start:yaml_start]   the opening ``---`` line, with its line end
    text[yaml_start:close_start]  the YAML (== ``.text``)
    text[close_start:close_end]   the closing line: ``---``, any tail, line end
    text[close_end:]              the body, unstripped (``.body`` is this, stripped)

``text[:open_start]`` is the BOM and blank lines, if any. An empty frontmatter
has ``yaml_start == close_start``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from ..exceptions import FrontmatterError, TextOrigin

_BODY_FIELD_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):[ \t]*")

_BOM = "﻿"
_LEADING = re.compile(r"(?:[ \t\r]*\n)*")
# What may follow `---` on a delimiter line: blanks, or blanks and a comment.
_TAIL = r"(?:[ \t]*|[ \t]+#[^\r\n]*)\r?"
# The opening line takes spaces only: YAML parsers raise on `---` + a tab at the
# start of a file, though they accept it on a closing line.
_OPEN_TAIL = r"(?:[ ]*|[ ]+#[^\r\n]*)\r?"
_OPENING = re.compile(r"---" + _OPEN_TAIL + r"\n")
_OPENING_AT_EOF = re.compile(r"---" + _OPEN_TAIL + r"\Z")
_DELIMITER = re.compile(r"---" + _TAIL + r"(?:\n|\Z)")
_FENCE_START = re.compile(r"^---", re.MULTILINE)
_TOML_OPENING = re.compile(r"\+\+\+[ \t]*\r?\n")


@dataclass(frozen=True)
class Frontmatter:
    """A file with frontmatter: its YAML text, body and the span (see the module doc)."""

    text: str
    body: str
    open_start: int
    yaml_start: int
    close_start: int
    close_end: int


@dataclass(frozen=True)
class NoFrontmatter:
    """The file does not open with a ``---`` line: it has no frontmatter."""


@dataclass(frozen=True)
class Unterminated:
    """The file opens with ``---`` but no later line closes it."""


@dataclass(frozen=True)
class Malformed:
    """The opening line, or a line before the closing delimiter, starts with ``---``
    but is not a delimiter."""

    line: int  # 1-based, in the text as given


@dataclass(frozen=True)
class Unsupported:
    """Frontmatter in a format Hugo reads and Pyrite does not (``toml`` or ``json``)."""

    format: str


SplitResult = Frontmatter | NoFrontmatter | Unterminated | Malformed | Unsupported


def next_delimiter(text: str, pos: int = 0) -> tuple[int, int] | None:
    """(start, end) of the first delimiter line at or after ``pos`` (a line start).
    Lines that start with ``---`` but are not delimiters are skipped."""
    for m in _FENCE_START.finditer(text, pos):
        d = _DELIMITER.match(text, m.start())
        if d:
            return d.start(), d.end()
    return None


def _opening(text: str) -> tuple[int, re.Match[str] | None]:
    """Where the content starts (after a BOM and blank lines), and the opening
    ``---`` line there, if the text opens with one."""
    start = 1 if text.startswith(_BOM) else 0
    start = _LEADING.match(text, start).end()
    return start, _OPENING.match(text, start)


def yaml_start(text: str) -> int | None:
    """Where the YAML starts: the end of the opening ``---`` line. None when the
    text does not open with one, so ``split_frontmatter`` returns no
    ``Frontmatter``. Where, and whether, it closes is not looked for: a reader
    that stops at an earlier line (``could_hold_id``) need not find out."""
    opening = _opening(text)[1]
    return opening.end() if opening else None


def split_frontmatter(text: str) -> SplitResult:
    """Split ``text`` into frontmatter and body by the rule in the module doc."""
    start, opening = _opening(text)
    if not opening:
        if _TOML_OPENING.match(text, start):
            return Unsupported("toml")
        if text.startswith("{", start):
            return Unsupported("json")
        if text.startswith("---", start):
            if _OPENING_AT_EOF.match(text, start):
                return Unterminated()
            return Malformed(line=text.count("\n", 0, start) + 1)
        return NoFrontmatter()
    fence = _FENCE_START.search(text, opening.end())
    if fence is None:
        return Unterminated()
    closing = _DELIMITER.match(text, fence.start())
    if closing is None:
        return Malformed(line=text.count("\n", 0, fence.start()) + 1)
    return Frontmatter(
        text=text[opening.end() : closing.start()],
        body=text[closing.end() :].strip(),
        open_start=start,
        yaml_start=opening.end(),
        close_start=closing.start(),
        close_end=closing.end(),
    )


def describe(result: NoFrontmatter | Unterminated | Malformed | Unsupported) -> str:
    """Why a file is not read as having frontmatter, for an error message."""
    if isinstance(result, Unterminated):
        return "missing YAML frontmatter: the opening --- has no closing --- line"
    if isinstance(result, Malformed):
        return (
            f"line {result.line} starts with --- but is not a delimiter "
            "(a closing line is --- alone, or --- then a # comment)"
        )
    if isinstance(result, Unsupported):
        marker = "+++" if result.format == "toml" else "{"
        return (
            f"{result.format.upper()} frontmatter ({marker}) is not supported: "
            "Pyrite reads YAML between --- lines"
        )
    return "missing YAML frontmatter"


def require_frontmatter(text: str) -> Frontmatter:
    """The split of ``text``; raises ``FrontmatterError`` for every other result."""
    split = split_frontmatter(text)
    if not isinstance(split, Frontmatter):
        raise FrontmatterError(f"Invalid entry format: {describe(split)}")
    return split


def load_frontmatter(text: str, *, origin: TextOrigin = None) -> tuple[dict[str, Any], str] | None:
    """(metadata, body) of an entry file's text; None when it has no frontmatter
    or none that closes. A file that is refused (``Malformed``, ``Unsupported``),
    YAML that does not parse and YAML that is not a mapping raise
    ``FrontmatterError``. ``origin``: whose bytes (``yaml.load_yaml_document``)."""
    from .yaml import load_yaml

    split = split_frontmatter(text)
    if isinstance(split, (Malformed, Unsupported)):
        raise FrontmatterError(f"Invalid entry format: {describe(split)}")
    if not isinstance(split, Frontmatter):
        return None
    return load_yaml(split.text, origin=origin), split.body


def leaked_frontmatter_line(frontmatter: dict[str, Any], body: str) -> tuple[str, str] | None:
    """Return a body line that repeats one exact scalar frontmatter field.

    A migration can leave the first frontmatter field rendered as prose.  The
    line is valid body text and must be preserved; this helper only detects and
    reports the shape, so callers can surface it without repairing the file.
    """
    from .yaml import load_yaml

    first = body.splitlines()[0] if body else ""
    match = _BODY_FIELD_LINE.match(first)
    if not match:
        return None
    key = match.group(1)
    value = frontmatter.get(key)
    scalar_types = (str, int, float, bool, date, datetime)
    if key not in frontmatter or not isinstance(value, scalar_types):
        return None
    try:
        raw_value = first[match.end() :].rstrip(" \t")
        parsed = load_yaml(f"{key}: {raw_value}\n")[key]
    except (FrontmatterError, ValueError, KeyError):
        return None
    if isinstance(parsed, date) and isinstance(value, date):
        same_scalar_type = True
    elif isinstance(parsed, bool) or isinstance(value, bool):
        same_scalar_type = isinstance(parsed, bool) and isinstance(value, bool)
    elif isinstance(parsed, (int, float)) or isinstance(value, (int, float)):
        same_scalar_type = isinstance(parsed, (int, float)) and isinstance(value, (int, float))
    else:
        same_scalar_type = isinstance(parsed, str) and isinstance(value, str)
    if same_scalar_type and parsed == value:
        return key, first
    if isinstance(parsed, date) and isinstance(value, str) and parsed.isoformat() == value:
        return key, first
    if isinstance(value, date) and isinstance(parsed, str) and value.isoformat() == parsed:
        return key, first
    return None
