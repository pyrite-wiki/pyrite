"""Text bound for a terminal shows control characters, never sends them.

Content is data, never terminal instructions. ``inert`` is the one rule:
every control character but tab and newline (C0, DEL, C1, ESC) is shown as a
visible ``\\xNN`` escape, never dropped. The CLI's console and ``emit``
(``pyrite/cli/output.py``) and the log formatter (``pyrite/logging.py``) apply
it; it lives here so neither the formatters nor logging import the CLI.
"""

import re

#: C0 but tab and newline, DEL, C1.
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _shown(match: re.Match) -> str:
    return f"\\x{ord(match.group()):02x}"


def inert(text: str) -> str:
    """``text`` with every control character but tab and newline shown as
    ``\\xNN``: visible, never dropped, never acted on by a terminal."""
    return CONTROL.sub(_shown, text)
