"""Slack in a ratchet list goes to the tighten job, not the pull request (ADR-0054).

A ratchet guard has two halves. The upper bound (a site the list does not cover
fails) runs on every pull request. The slack check (a row whose site is gone, a
count above what the tree holds) is marked ``@pytest.mark.ratchet_slack``: the
root conftest skips it unless ``PYRITE_RATCHET_TIGHTEN`` names a file. Then the
test calls :func:`report_slack`, which appends one JSON line per row to that
file, and ``scripts/tighten_ratchets.py <file>`` deletes the rows and lowers the
counts. ``.github/workflows/ratchet-tighten.yml`` runs both weekly and opens one
pull request.

A row's ``key`` is what ``scripts/check_ratchets_only_shrink.py`` reads as the
row: a dict key for a Python list (a tuple key becomes a JSON array), or the
tuple of a text baseline pattern's named groups other than ``count`` and
``reason``. ``count`` is the allowance the tree needs now; 0 deletes the row.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

TIGHTEN_ENV = "PYRITE_RATCHET_TIGHTEN"


def tighten_file() -> Path | None:
    """The file slack is written to, or None in a normal (per-PR) run."""
    value = os.environ.get(TIGHTEN_ENV, "").strip()
    return Path(value) if value else None


def report_slack(path: str, name: str, rows: Mapping[object, int]) -> None:
    """Record ``rows`` (key -> the allowance the tree needs, 0 = delete) of list
    ``name`` in ``path`` (repo-relative, as in the check's REGISTRY).

    Only the tighten run reaches this: the marker skips the test otherwise. It
    fails loudly if called without the variable, so a test that lost its marker
    cannot pass by writing nowhere.
    """
    out = tighten_file()
    if out is None:
        raise RuntimeError(
            f"report_slack called without {TIGHTEN_ENV}; mark the test @pytest.mark.ratchet_slack"
        )
    with out.open("a", encoding="utf-8") as fh:
        for key, count in rows.items():
            if count < 0:
                raise ValueError(f"negative allowance {count} for {key!r} in {path}:{name}")
            fh.write(json.dumps({"path": path, "name": name, "key": key, "count": count}) + "\n")
