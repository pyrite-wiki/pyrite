"""Reading `.kb/meta/` changes nothing for a KB that has not opted in (#2569).

ADR-0055 recorded decision 29 and acceptance 12: on a copy of each
conformance fixture with every ``meta_fields`` removed from its ``kb.yaml``,
every read on the CLI, MCP and REST answers word for word as ``dev`` did
before #2569, although the typed fixture keeps its ``.kb/meta/`` ledger
(another tool wrote it). Nothing is written under ``.kb/`` and ``git status``
stays clean. ``index health``'s one-line report of a ``.kb/meta/`` on such a
KB is decision 1's named exception and is tested in
``tests/test_kb_meta_read.py``, not here.

The golden was recorded by this file on ``dev`` (``origin/dev`` at e4b602c,
the branch's base) before any #2569 code, and recorded there again when MCP
``kb_search``, REST search and the MCP entry resource were added. Regenerate only on ``dev``:
``PYRITE_KB_META_INVARIANT_REGENERATE=1 .venv/bin/pytest tests/test_kb_meta_read_invariant.py``.
One key was added by hand since: ``bindings``, in the four orient answers, when a
type's schema began to say which protocol slots its fields fill (ADR-0056).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from pyrite.config import KBConfig
from tests._world import build_world

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "conformance" / "fixtures"
GOLDEN = Path(__file__).parent / "golden_kb_meta_read_invariant.json"
REGENERATE = os.environ.get("PYRITE_KB_META_INVARIANT_REGENERATE") == "1"

_ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(\+00:00|Z)?")
_MS = re.compile(r'"(duration_ms|elapsed_ms|took_ms)": [0-9.]+')


def strip_meta_fields(kb_yaml: str) -> str:
    """``kb_yaml`` with every ``meta_fields`` key and its block removed."""
    out: list[str] = []
    skip_deeper_than: int | None = None
    for line in kb_yaml.splitlines(keepends=True):
        indent = len(line) - len(line.lstrip(" "))
        if skip_deeper_than is not None:
            if line.strip() and (indent > skip_deeper_than or line.lstrip().startswith("- ")):
                if indent >= skip_deeper_than:
                    continue
            skip_deeper_than = None
        if line.lstrip().startswith("meta_fields:"):
            skip_deeper_than = indent
            continue
        out.append(line)
    return "".join(out)


def _normal(value: Any, root: str) -> Any:
    text = json.dumps(value, sort_keys=True, default=str).replace(root, "<root>")
    text = _ISO.sub(lambda m: m.group(0) if m.group(0).startswith("2026-0") else "<now>", text)
    text = _MS.sub(lambda m: f'"{m.group(1)}": 0', text)
    return json.loads(text)


def _tree(path: Path) -> dict[str, str]:
    return {
        p.relative_to(path).as_posix(): p.read_bytes().hex()
        for p in sorted(path.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(path).parts
    }


def _git(kb: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", *args],
        cwd=kb,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout


def _fixture_kb(tmp_path: Path, name: str) -> Path:
    kb = tmp_path / name
    shutil.copytree(FIXTURES / name, kb)
    kb_yaml = kb / "kb.yaml"
    if kb_yaml.exists():
        kb_yaml.write_text(strip_meta_fields(kb_yaml.read_text()))
    _git(kb, "init", "--quiet")
    _git(kb, "add", "--all")
    _git(kb, "commit", "--quiet", "-m", "fixture")
    return kb


def _cli(world, *args: str) -> dict:
    result = world.cli(*args, "--format", "json")
    text = result.stdout or result.output
    try:
        out: Any = json.loads(text)
    except json.JSONDecodeError:
        out = text
    return {"exit": result.exit_code, "out": out}


def _run(tmp_path: Path) -> dict[str, Any]:
    kbs = {name: _fixture_kb(tmp_path, name) for name in ("typed", "hand-written")}
    before = {name: _tree(path) for name, path in kbs.items()}
    world = build_world(
        tmp_path / "world", kbs=[KBConfig(name=name, path=path) for name, path in kbs.items()]
    )
    out: dict[str, Any] = {}
    try:
        server = world.mcp()
        for name in kbs:
            listing = _cli(world, "list-entries", "-k", name)
            out[f"{name} cli list-entries"] = listing
            ids = sorted(e["id"] for e in listing["out"]["entries"])
            for entry_id in ids:
                out[f"{name} cli get {entry_id}"] = _cli(world, "get", entry_id, "-k", name)
                out[f"{name} mcp kb_get {entry_id}"] = server._dispatch_tool(
                    "kb_get", {"kb_name": name, "entry_id": entry_id}
                )
                out[f"{name} rest get {entry_id}"] = {
                    "status": (r := world.client.get(f"/api/entries/{entry_id}?kb={name}")).status_code,
                    "body": r.json(),
                }  # fmt: skip
                out[f"{name} mcp resource {entry_id}"] = server._read_resource(
                    f"pyrite://kbs/{name}/entries/{entry_id}", readable_kbs=None
                )
            out[f"{name} mcp kb_batch_read"] = server._dispatch_tool(
                "kb_batch_read", {"entries": [{"entry_id": i, "kb_name": name} for i in ids]}
            )
            out[f"{name} mcp kb_list_entries"] = server._dispatch_tool(
                "kb_list_entries", {"kb_name": name}
            )
            out[f"{name} rest list"] = world.client.get(f"/api/entries?kb={name}").json()
            out[f"{name} cli search"] = _cli(world, "search", "survey", "-k", name)
            out[f"{name} mcp kb_search"] = server._dispatch_tool(
                "kb_search", {"query": "survey", "kb_name": name}
            )
            out[f"{name} rest search"] = world.client.get(
                "/api/search", params={"q": "survey", "kb": name}
            ).json()
            out[f"{name} mcp kb_orient"] = server._dispatch_tool("kb_orient", {"kb_name": name})
            out[f"{name} cli orient"] = _cli(world, "orient", "-k", name)
            out[f"{name} cli kb schema show"] = _cli(world, "kb", "schema", "show", name)
    finally:
        world.close()
    for name, path in kbs.items():
        # Opening is not writing (ADR-0055 6.3), `.kb/` included.
        assert _tree(path) == before[name], name
        assert _git(path, "status", "--porcelain", "--untracked-files=all") == "", name
    return _normal(out, str(tmp_path))


@pytest.mark.control(
    reason="checks this file's own fixture helper, which runs the same without #2569"
)
def test_strip_meta_fields_removes_the_declaration_only():
    text = (FIXTURES / "typed" / "kb.yaml").read_text()
    stripped = strip_meta_fields(text)
    assert "meta_fields" in text and "meta_fields" not in stripped
    assert "sources[]" not in stripped and "rating:" in stripped and "role:" in stripped


@pytest.mark.control(reason="the opt-in invariant: its golden was made on dev before #2569")
def test_a_kb_with_no_meta_fields_and_a_ledger_reads_as_dev(tmp_path):
    got = _run(tmp_path)
    if REGENERATE:
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
        pytest.skip("golden regenerated")
    want = json.loads(GOLDEN.read_text())
    assert got.keys() == want.keys()
    for key in want:
        assert got[key] == want[key], key
