"""Real-wiring tests: `cli_registry_context` commands report storage faults cleanly (#2167).

Per the maintainer decision on #2167 (Option A), the four KB registry CLI
commands (`kb list`, `kb add`, `kb discover --add`, `kb create`) are driven
through `CliRunner` against real SQLite faults — a read-only index file
(`chmod 0o444`) and an exclusive lock held by a second `sqlite3` connection —
with zero mocks.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

from pyrite.config import KBConfig
from pyrite.storage import connection
from tests._world import build_world


def _skip_if_root_or_windows() -> None:
    if sys.platform == "win32":
        pytest.skip("POSIX file permissions are not enforced on Windows")
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root bypasses read-only file mode bits")


def _parse_error_json(output: str) -> dict[str, Any]:
    """Extract the canonical JSON error object printed by PyriteCLIGroup."""
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            parsed = json.loads(line)
            if isinstance(parsed, dict) and "error_code" in parsed:
                return parsed
    raise AssertionError(f"Expected a JSON error object with error_code, got:\n{output}")


def _setup_world(tmp_path: Path):
    """Build a real HOME with one seeded KB and one unregistered KB folder."""
    seeded_kb = tmp_path / "seeded-kb"
    seeded_kb.mkdir()
    (seeded_kb / "kb.yaml").write_text("name: seeded\nkb_type: generic\n", encoding="utf-8")
    (seeded_kb / "note.md").write_text(
        "---\nid: n1\ntitle: Note 1\ntype: note\n---\nHello.\n",
        encoding="utf-8",
    )

    extra_kb = tmp_path / "extra-kb"
    extra_kb.mkdir()
    (extra_kb / "kb.yaml").write_text("name: extra\nkb_type: generic\n", encoding="utf-8")
    (extra_kb / "extra.md").write_text(
        "---\nid: e1\ntitle: Extra 1\ntype: note\n---\nExtra.\n",
        encoding="utf-8",
    )

    new_kb_path = tmp_path / "brand-new-kb"

    world = build_world(
        tmp_path / "home",
        kbs=[KBConfig(name="seeded", path=seeded_kb, kb_type="generic")],
        rest=False,
    )
    # Close the harness DB before syncing so SQLite removes WAL/SHM sidecars cleanly.
    world.db.close()
    sync = world.cli("index", "sync")
    assert sync.exit_code == 0, sync.output
    return world, extra_kb, new_kb_path


def _argv_for(command: str, extra_kb: Path, new_kb_path: Path) -> list[str]:
    if command == "kb list":
        return ["kb", "list", "--format", "json"]
    if command == "kb add":
        return ["kb", "add", str(extra_kb), "--name", "extra"]
    if command == "kb discover --add":
        return ["kb", "discover", "--add", str(extra_kb), "--format", "json"]
    if command == "kb create":
        return ["kb", "create", "--name", "brand-new", "--path", str(new_kb_path)]
    raise ValueError(command)


COMMANDS = ("kb list", "kb add", "kb discover --add", "kb create")


@pytest.mark.parametrize("command", COMMANDS)
def test_registry_commands_report_readonly_index_without_traceback(tmp_path: Path, command: str):
    """With a read-only index file, every `cli_registry_context` command exits
    non-zero with a typed STORAGE_ERROR JSON error and suggestion, never a traceback."""
    _skip_if_root_or_windows()
    world, extra_kb, new_kb_path = _setup_world(tmp_path)
    index_path = world.config.settings.index_path
    locked_files = sorted(index_path.parent.glob(f"{index_path.name}*"))
    assert index_path in locked_files
    for p in locked_files:
        os.chmod(p, 0o444)
    try:
        res = world.cli(*_argv_for(command, extra_kb, new_kb_path))
        assert res.exit_code != 0, res.output
        assert isinstance(res.exception, SystemExit), repr(res.exception)
        assert "Traceback (most recent call last)" not in res.output, res.output
        err = _parse_error_json(res.output)
        assert err["error_code"] == "STORAGE_ERROR", err
        assert err.get("retryable") is False, err
        assert err.get("suggestion"), err
    finally:
        for p in locked_files:
            if p.exists():
                os.chmod(p, 0o644)
        world.close()


@pytest.mark.parametrize("command", COMMANDS)
def test_registry_commands_report_locked_index_as_retryable_busy(
    tmp_path: Path, command: str, monkeypatch: pytest.MonkeyPatch
):
    """With an exclusive SQLite lock held by a second connection, every
    `cli_registry_context` command exits non-zero with STORAGE_BUSY (`retryable: true`)
    and no traceback."""
    # ALL_CAPS tunable constant: shorten the 5s busy timeout so the test is fast.
    monkeypatch.setattr(connection, "SQLITE_BUSY_TIMEOUT_MS", 50)
    world, extra_kb, new_kb_path = _setup_world(tmp_path)
    index_path = world.config.settings.index_path
    locker = sqlite3.connect(str(index_path), isolation_level=None)
    try:
        locker.execute("BEGIN EXCLUSIVE")
        res = world.cli(*_argv_for(command, extra_kb, new_kb_path))
        assert res.exit_code != 0, res.output
        assert isinstance(res.exception, SystemExit), repr(res.exception)
        assert "Traceback (most recent call last)" not in res.output, res.output
        err = _parse_error_json(res.output)
        assert err["error_code"] == "STORAGE_ERROR", err
        assert err.get("retryable") is True, err
        assert "wait" in (err.get("suggestion") or "").lower(), err
    finally:
        try:
            locker.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        locker.close()
        world.close()
