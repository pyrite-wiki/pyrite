"""Updating an entry with an explicit updated_at operation must not auto-stamp (#2132).

Principle 3 (kb/design.md): a write does what was asked. When a request names
`updated_at` — via `-f updated_at=...`, `--unset updated_at`, or `Set`/`Unset`
operations through `apply_operations` — `KBService._update` must leave the file
with what the caller asked for rather than appending or overwriting a fresh
`updated_at` timestamp.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.services.kb_service import KBService
from pyrite.storage.file_operations import Set, Unset
from tests._world import build_world

KB = "t5"
ID = "n1"
OLD_STAMP = "2020-01-01T00:00:00Z"
EXPLICIT_STAMP = "2025-06-15T12:00:00Z"

BEFORE = (
    "---\n"
    f"id: {ID}\n"
    "title: Note one\n"
    "type: note\n"
    "status: a\n"
    f"updated_at: {OLD_STAMP}\n"
    "---\n"
    "\n"
    "Body.\n"
)


def _make_world(tmp_path: Path):
    kb_path = tmp_path / KB
    (kb_path / "notes").mkdir(parents=True)
    entry_path = kb_path / "notes" / f"{ID}.md"
    entry_path.write_bytes(BEFORE.encode("utf-8"))
    world = build_world(
        tmp_path,
        kbs=[KBConfig(name=KB, path=kb_path, kb_type="generic")],
        rest=False,
    )
    return world, entry_path


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        pytest.param(
            "field_set",
            BEFORE.replace("status: a\n", "status: b\n").replace(OLD_STAMP, EXPLICIT_STAMP),
            id="field-set-updated-at",
            marks=pytest.mark.control(
                reason="Explicit updated_at in updates dict already skips auto-stamp; pins no regression"
            ),
        ),
        pytest.param(
            "unset_with_field",
            BEFORE.replace("status: a\n", "status: b\n").replace(f"updated_at: {OLD_STAMP}\n", ""),
            id="unset-updated-at-with-field",
        ),
        pytest.param(
            "unset_alone",
            BEFORE.replace(f"updated_at: {OLD_STAMP}\n", ""),
            id="unset-updated-at-alone",
        ),
        pytest.param(
            "apply_ops_set",
            BEFORE.replace("status: a\n", "status: b\n").replace(OLD_STAMP, EXPLICIT_STAMP),
            id="apply-operations-set-updated-at",
        ),
        pytest.param(
            "apply_ops_set_same_instant",
            BEFORE.replace("status: a\n", "status: b\n"),
            id="apply-operations-set-same-instant",
        ),
        pytest.param(
            "apply_ops_unset",
            BEFORE.replace("status: a\n", "status: b\n").replace(f"updated_at: {OLD_STAMP}\n", ""),
            id="apply-operations-unset-updated-at",
        ),
        pytest.param(
            "control",
            None,
            id="control-unmentioned-updated-at-bumps",
            marks=pytest.mark.control(
                reason="Control: an update that does not name updated_at still bumps it"
            ),
        ),
    ],
)
def test_explicit_updated_at_is_not_overwritten_by_auto_stamp(
    tmp_path: Path, case: str, expected: str | None
) -> None:
    world, entry_path = _make_world(tmp_path)
    try:
        svc = KBService(world.config, world.db)
        if case == "field_set":
            svc.update(ID, KB, {"status": "b", "updated_at": EXPLICIT_STAMP})
        elif case == "unset_with_field":
            svc.update(ID, KB, {"status": "b"}, unset=["updated_at"])
        elif case == "unset_alone":
            svc.update(ID, KB, {}, unset=["updated_at"])
        elif case == "apply_ops_set":
            svc.apply_operations(ID, KB, [Set("status", "b"), Set("updated_at", EXPLICIT_STAMP)])
        elif case == "apply_ops_set_same_instant":
            svc.apply_operations(ID, KB, [Set("status", "b"), Set("updated_at", OLD_STAMP)])
        elif case == "apply_ops_unset":
            svc.apply_operations(ID, KB, [Set("status", "b"), Unset("updated_at")])
        elif case == "control":
            svc.update(ID, KB, {"status": "b"})
        else:
            raise AssertionError(f"Unknown case {case!r}")

        after_bytes = entry_path.read_bytes()
        if expected is not None:
            assert after_bytes == expected.encode("utf-8")
        else:
            after = after_bytes.decode("utf-8")
            match = re.search(r"^updated_at: (.+)$", after, re.MULTILINE)
            assert match is not None
            bumped = match.group(1)
            assert bumped != OLD_STAMP
            expected_control = BEFORE.replace("status: a\n", "status: b\n").replace(
                OLD_STAMP, bumped
            )
            assert after_bytes == expected_control.encode("utf-8")
    finally:
        world.close()


def test_cli_update_unset_updated_at_does_not_readd_stamp(tmp_path: Path) -> None:
    world, entry_path = _make_world(tmp_path)
    try:
        result = world.cli("update", ID, "-k", KB, "--unset", "updated_at", "-f", "status=b")
        assert result.exit_code == 0, result.output
        expected = BEFORE.replace("status: a\n", "status: b\n").replace(
            f"updated_at: {OLD_STAMP}\n", ""
        )
        assert entry_path.read_bytes() == expected.encode("utf-8")
    finally:
        world.close()
