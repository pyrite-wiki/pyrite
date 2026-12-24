"""What to do about an entry file Pyrite cannot load: one reason, one fix (#2688).

``KBRepository.unloadable_file`` reads one file and names its reason; this
module holds the reasons and the fix each one gets, so that ``pyrite ids
unreadable`` and ``index health`` say the same thing about the same file.
``docs/json-contracts.md``, "`ids unreadable`", describes each reason
(``tests/test_ids_unreadable.py`` compares the two).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..utils.kb_files import location_for_caller

_THEN = ", then run `pyrite index sync`."

#: reason -> its fix: one imperative line. ``{path}`` is KB-relative, never
#: absolute; ``{where}`` is the line and column as far as they are known;
#: ``{detail}`` is the one fact the reason alone does not carry.
FIXES: dict[str, str] = {
    "folder_unreadable": "Give your user permission to list the folder {path}",
    "file_unreadable": "Give your user permission to read {path} ({detail})",
    "outside_kb": (
        "Replace {path} with a regular file of its own inside the KB (it is a symbolic link "
        "that leads out of the KB or to itself, or a file with more than one hard link)"
    ),
    "not_a_file": (
        "Rename, move or remove {path} (it is a folder, a pipe or a device, not a regular file)"
    ),
    "utf_16": "Convert {path} from UTF-16 to UTF-8",
    "not_utf8": "Save {path} as UTF-8 (the first byte that is not UTF-8 is at {where})",
    "no_frontmatter": (
        "Start {path} with a `---` line, its `title:` and `type:` lines and a closing `---` "
        "line, or move it out of the KB"
    ),
    "unclosed_frontmatter": "Add a closing `---` line after the frontmatter of {path}",
    "bad_delimiter": (
        "Change {where} of {path} (it starts with `---` but is not a `---` line on its own)"
    ),
    "unsupported_frontmatter": (
        "Rewrite the frontmatter of {path} as YAML between two `---` lines ({detail})"
    ),
    "invalid_yaml": "Fix the YAML at {where} of {path}",
    "yaml_over_limit": "Make the YAML of {path} smaller or less nested ({detail})",
    "duplicate_key": "Remove the repeated key at {where} of {path}",
    "not_a_mapping": "Rewrite the YAML at {where} of {path} as `key: value` lines",
    "unmodellable_key": "Rewrite {where} of {path} as plain `key: value` YAML",
    "refused_by_type": "Correct what its type refuses in {path} ({detail})",
    "id_not_text": ("Give {path} one text value for the `id:` at {where}, not a list or a mapping"),
}


def one_line(text: str) -> str:
    """``text`` on one line: a ruamel message spans several."""
    return " ".join(text.split())


def unloadable_row(
    root: Path,
    path: str,
    reason: str,
    ids: Sequence[str] | None,
    *,
    line: int | None = None,
    column: int | None = None,
    detail: str = "",
) -> dict[str, Any]:
    """The listing's row for one file. ``path``: relative to the KB's ``root``. ``ids``: what
    ``KBRepository.ids_file_may_hold`` answered, None when undetermined."""
    if line is None:
        where = "the top"
    elif column is None:
        where = f"line {line}"
    else:
        where = f"line {line}, column {column}"
    return {
        "path": location_for_caller(root, path),
        "reason": reason,
        "line": line,
        "column": column,
        "ids": None if ids is None else list(ids),
        "fix": FIXES[reason].format(path=path, where=where, detail=one_line(detail)) + _THEN,
    }


def uneditable_fix(path: str, line: int) -> str:
    """The fix for a file that loads but takes no edit (``unmodellable_files``:
    a tagged or complex key, a set, a ``{...}`` root): ``unmodellable_key``'s."""
    return FIXES["unmodellable_key"].format(path=path, where=f"line {line}") + _THEN


def reread_fix(path: str) -> str:
    """For a file that was reported and is not unloadable when asked again: it
    changed, or went, while the report ran. Its ids are not known."""
    return f"Run `pyrite index health` again: {path} changed while the report ran."
