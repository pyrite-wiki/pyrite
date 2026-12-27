"""Link syntax shared by the index and writers that change a target in place."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..config import PyriteConfig


# Matches wikilinks: [[target]], [[kb:target]], [[target#heading]], [[target^block-id]], [[target|display]]
# Groups: (1) kb prefix, (2) target, (3) heading, (4) block-id, (5) display text
_WIKILINK_RE = re.compile(
    r"\[\[(?:([a-z0-9-]+):)?([^\]|#^]+?)(?:#([^\]|^]+?))?(?:\^([^\]|]+?))?(?:\|([^\]]+?))?\]\]"
)

# Embeds have the same target and decorations, preceded by a bang.
_TRANSCLUSION_RE = re.compile("!" + _WIKILINK_RE.pattern)

# Matches fenced code blocks (``` ... ```, ~~~ ... ~~~) including the fence lines.
# Non-greedy so adjacent blocks don't collapse. DOTALL so . matches newlines.
_FENCED_CODE_RE = re.compile(r"^(```|~~~).*?^\1\s*$", re.MULTILINE | re.DOTALL)

# Matches inline code spans: `...` or ``...`` (spans that could contain a literal backtick).
# Matches the shorter form only on a single line to avoid eating multi-paragraph text.
_INLINE_CODE_RE = re.compile(r"``[^`\n]+?``|`[^`\n]+?`")


# A `prefix:` naming another KB at the front of a reference value, the shape
# the wikilink grammar (`_WIKILINK_RE` group 1) accepts.
_REF_PREFIX_RE = re.compile(r"^([a-z0-9-]+):(.+)$", re.DOTALL)


def _strip_wikilink_brackets(value: str) -> str:
    """``[[target]]`` -> ``target``, once, trimming space inside and outside the
    brackets; any other text is returned trimmed. Shared by every frontmatter
    value that names an entry (object-ref fields, edge endpoints), so a value
    spelled ``x`` and ``[[x]]`` is one id. An empty ``[[]]`` returns ``""``."""
    text = value.strip()
    if text.startswith("[[") and text.endswith("]]"):
        text = text[2:-2].strip()
    return text


def _strip_code_regions(text: str) -> str:
    """Blank out fenced code blocks and inline code spans before link extraction.

    Wikilink/transclusion syntax appearing inside code is documentation (e.g.
    "write `[[entry-id]]` to link"), not a real reference. Stripping code
    regions before regex scans avoids false-positive broken-link reports.
    Replaces matches with same-length whitespace so any future position-based
    logic stays aligned.
    """

    def _blank(m: re.Match) -> str:
        return re.sub(r"[^\n]", " ", m.group(0))

    stripped = _FENCED_CODE_RE.sub(_blank, text)
    stripped = _INLINE_CODE_RE.sub(_blank, stripped)
    return stripped


def _is_valid_link_target(target: str) -> bool:
    """Reject targets that can't be valid entry IDs.

    Entry IDs are path-safe slugs — no slashes, whitespace, or backticks.
    This filters extractor false positives like `[[jan6/witnesses]]` where
    the `/` makes it structurally impossible to resolve to an entry.
    """
    if not target:
        return False
    return not any(ch in target for ch in "/\\`\n\r\t")


def object_ref_target(config: PyriteConfig, value: str, kb_name: str) -> tuple[str, str]:
    """The entry an object-ref value names, as ``(id, kb)``: brackets
    stripped, and a ``prefix:`` read as a KB only when it names a registered
    KB (by full name, then shortname: the check ``resolve_entry`` makes), so
    ``x``, ``[[x]]``, ``other:x`` and ``[[other:x]]`` index as the id they
    name (#1693). Any other value is the whole id in this KB, as it was
    before and as ``resolve_entry`` reads it: a colon is legal in an entry
    id, so ``doi:10.1000-x`` and ``https://ex.org/x`` name entries of those
    ids, not the KBs ``doi`` and ``https``. The id is ``""`` when the value
    names nothing (``[[]]``)."""
    text = _strip_wikilink_brackets(value)
    match = _REF_PREFIX_RE.match(text)
    if match is not None:
        kb = config.readable_kb_named(match.group(1), readable_kbs=None)
        rest = match.group(2).strip()
        if kb is not None and rest:
            return rest, kb.name
    return text, kb_name


def reference_parts(value: object) -> tuple[str | None, str]:
    """Return the written prefix and id of one references: item."""
    text = str(value).strip()
    if ":" in text and not text.startswith("http"):
        prefix, target = text.split(":", 1)
        return prefix, target
    return None, text


def rewrite_targets(
    text: str, old_id: str, new_id: str, kb_name: str, config: PyriteConfig
) -> tuple[str, int]:
    """Splice just the target into the original text, once per link or embed."""
    pieces: list[str] = []
    start = count = 0
    for match in _WIKILINK_RE.finditer(_strip_code_regions(text)):
        raw = match.group(2)
        target = raw.strip()
        if target != old_id or not _is_valid_link_target(target):
            continue
        if config.link_kb(match.group(1), kb_name) != kb_name:
            continue
        pos = match.start(2) + len(raw) - len(raw.lstrip())
        pieces.extend((text[start:pos], new_id))
        start = pos + len(target)
        count += 1
    pieces.append(text[start:])
    return "".join(pieces), count
