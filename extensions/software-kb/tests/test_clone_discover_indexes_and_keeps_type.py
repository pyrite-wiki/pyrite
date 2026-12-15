"""A cloned repo's committed software KB works after `kb discover --add` (#1861).

The registry and the index are per machine; kb.yaml is in git. So:

- `init -t software` writes the KB's type into kb.yaml (the file decides,
  ADR-0039 amendment of 2026-11-16), where `auto_discover_kbs` reads it;
- `kb discover --add` registers *and* indexes what it found;
- a `sw` read whose answer is empty, on a KB whose index has not seen the
  files on disk, says so and names `pyrite index sync` instead of a bare `[]`;
  a KB with no files still answers `[]` quietly.

Every machine here is a fresh HOME, PYRITE_CONFIG_DIR and PYRITE_DATA_DIR.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from pyrite.cli import app

runner = CliRunner()

ADR = """\
---
id: adr-0001
type: adr
title: Keep decisions in files
adr_number: 1
status: accepted
date: '2026-01-01'
---

We keep decisions in files.
"""


def _machine(root: Path, monkeypatch) -> Path:
    """Point every config and data location at a new, empty machine."""
    import pyrite.config as config_module

    home = root / "home"
    config_dir = root / "config"
    data_dir = root / "data"
    for d in (home, config_dir, data_dir):
        d.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PYRITE_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("PYRITE_DATA_DIR", str(data_dir))
    monkeypatch.setattr(config_module, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(config_module, "CONFIG_FILE", config_dir / "config.yaml")
    (config_dir / "config.yaml").write_text("knowledge_bases: []\n", encoding="utf-8")
    return config_dir


def _ok(args: list[str]):
    result = runner.invoke(app, args)
    assert result.exit_code == 0, (args, result.output)
    return result


def _kb_rows(output: str) -> list[dict]:
    payload = json.loads(output)
    return payload["kbs"] if isinstance(payload, dict) else payload


def _software_kb(path: Path, *, with_adr: bool) -> Path:
    """A committed software KB as `init -t software` writes it today."""
    path.mkdir(parents=True)
    (path / "kb.yaml").write_text(
        "name: kb\nkb_type: software\ndescription: Project KB\n", encoding="utf-8"
    )
    (path / "adrs").mkdir()
    if with_adr:
        (path / "adrs" / "0001-keep-decisions-in-files.md").write_text(ADR, encoding="utf-8")
    return path


def test_init_software_writes_kb_type_into_kb_yaml(tmp_path, monkeypatch):
    """(d) The type is in the committed file, not only in this machine's registry."""
    _machine(tmp_path / "m", monkeypatch)
    kb = tmp_path / "repo" / "kb"
    _ok(["init", "-t", "software", "--path", str(kb)])
    data = yaml.safe_load((kb / "kb.yaml").read_text(encoding="utf-8"))
    assert data["kb_type"] == "software"


def test_clone_discover_add_registers_software_indexes_and_lists_the_adr(tmp_path, monkeypatch):
    """(a) First machine runs init; a clone with an empty registry runs discover --add."""
    _machine(tmp_path / "original", monkeypatch)
    repo = tmp_path / "repo"
    kb = repo / "kb"
    _ok(["init", "-t", "software", "--path", str(kb)])
    (kb / "adrs" / "0001-keep-decisions-in-files.md").write_text(ADR, encoding="utf-8")

    # The clone: same files, nothing registered, no index.
    _machine(tmp_path / "clone", monkeypatch)
    monkeypatch.chdir(repo)
    discovered = _ok(["kb", "discover", "--add"])
    row = json.loads(discovered.output)["discovered"][0]
    assert row["type"] == "software"
    assert row["entries_indexed"] >= 1

    rows = {r["name"]: r for r in _kb_rows(_ok(["kb", "list", "--format", "json"]).output)}
    assert rows["kb"]["type"] == "software"
    assert rows["kb"]["indexed"] is True
    assert rows["kb"]["entries"] > 0

    adrs = json.loads(_ok(["sw", "adrs", "-k", "kb"]).output)
    assert [a["id"] for a in adrs] == ["adr-0001"]


def test_discover_add_already_registered_only_when_this_machine_holds_the_kb(tmp_path, monkeypatch):
    """#2204: on a machine whose config and data dir never registered the KB,
    discover --add in the clone answers already_registered false and indexes;
    it answers true only once this machine's own registry holds the KB. A KB
    that sits in the working directory is not "registered" by being there."""
    _machine(tmp_path / "original", monkeypatch)
    repo = tmp_path / "repo"
    _ok(["init", "-t", "software", "--path", str(repo / "kb")])

    _machine(tmp_path / "teammate", monkeypatch)
    monkeypatch.chdir(repo)
    first = json.loads(_ok(["kb", "discover", "--add"]).output)["discovered"][0]
    assert first["already_registered"] is False
    assert "entries_indexed" in first

    again = json.loads(_ok(["kb", "discover", "--add"]).output)["discovered"][0]
    assert again["already_registered"] is True
    assert "entries_indexed" not in again


def test_discover_add_rich_reports_what_it_indexed(tmp_path, monkeypatch):
    _machine(tmp_path / "clone", monkeypatch)
    repo = tmp_path / "repo"
    _software_kb(repo / "kb", with_adr=True)
    result = _ok(["kb", "discover", str(repo), "--add", "--format", "rich"])
    assert "Added 1 KB(s)" in result.output
    assert "Indexed kb: 1 entries" in result.output


def _registered_unindexed(tmp_path, monkeypatch, *, with_adr: bool) -> None:
    _machine(tmp_path / "clone", monkeypatch)
    kb = _software_kb(tmp_path / "repo" / "kb", with_adr=with_adr)
    # `kb add` registers and does not index: the state a clone is left in.
    _ok(["kb", "add", str(kb), "--name", "kb", "--type", "software"])


def test_sw_adrs_on_unindexed_kb_with_files_warns_instead_of_bare_empty(tmp_path, monkeypatch):
    """(b) stdout keeps its shape (`[]`); stderr names `pyrite index sync` (#2158, option B)."""
    _registered_unindexed(tmp_path, monkeypatch, with_adr=True)
    result = _ok(["sw", "adrs", "-k", "kb"])
    assert json.loads(result.stdout) == []
    assert "index may be stale for: kb" in result.stderr
    assert "pyrite index sync" in result.stderr


def test_sw_adrs_rich_on_unindexed_kb_with_files_names_index_sync(tmp_path, monkeypatch):
    _registered_unindexed(tmp_path, monkeypatch, with_adr=True)
    result = _ok(["sw", "adrs", "-k", "kb", "--format", "rich"])
    assert "No ADRs found." in result.stdout
    assert "pyrite index sync" in result.stderr


def test_sw_adrs_without_k_warns_for_a_stale_software_kb(tmp_path, monkeypatch):
    """Without -k the read covers every KB that holds ADRs, so the warning does too."""
    _registered_unindexed(tmp_path, monkeypatch, with_adr=True)
    result = _ok(["sw", "adrs"])
    assert json.loads(result.stdout) == []
    assert "index may be stale for: kb" in result.stderr


def test_sw_adrs_without_k_ignores_a_stale_kb_that_holds_no_adrs(tmp_path, monkeypatch):
    """A stale notes KB the read never covered adds no warning to an empty answer."""
    _machine(tmp_path / "clone", monkeypatch)
    notes = tmp_path / "repo" / "notes"
    notes.mkdir(parents=True)
    (notes / "kb.yaml").write_text(
        "name: notes\nkb_type: generic\ntypes:\n  note: {}\n", encoding="utf-8"
    )
    (notes / "a.md").write_text("---\nid: a\ntype: note\ntitle: A\n---\n\nA.\n", encoding="utf-8")
    _ok(["kb", "add", str(notes), "--name", "notes"])
    result = _ok(["sw", "adrs"])
    assert json.loads(result.stdout) == []
    assert "index sync" not in result.stderr


@pytest.mark.control(reason="A KB with no entry files already answers [] quietly")
def test_sw_adrs_on_kb_with_no_files_answers_empty_quietly(tmp_path, monkeypatch):
    """(c) Nothing on disk: `[]` is the true answer, with no warning."""
    _registered_unindexed(tmp_path, monkeypatch, with_adr=False)
    result = _ok(["sw", "adrs", "-k", "kb"])
    assert json.loads(result.stdout) == []
    assert "index sync" not in result.output
    assert "index sync" not in result.stderr


def test_every_sw_empty_list_answer_goes_through_answer_none():
    """Principle 8: the empty-answer check lives in `_answer_none`; a verb that
    prints `[]` or its own "No ... found." line goes around it."""
    import ast

    import pyrite_software_kb.cli as sw_cli

    tree = ast.parse(Path(sw_cli.__file__).read_text(encoding="utf-8"))
    offenders = []
    for func in ast.walk(tree):
        # migrate-standards is a write: "nothing to migrate" is not a read's answer.
        if not isinstance(func, ast.FunctionDef) or func.name in {
            "_answer_none",
            "sw_migrate_standards",
        }:
            continue
        for node in ast.walk(func):
            if not isinstance(node, ast.Call) or not isinstance(
                node.func, ast.Name | ast.Attribute
            ):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else node.func.attr
            args = node.args
            if (
                name == "_json_output"
                and args
                and isinstance(args[0], ast.List)
                and not args[0].elts
            ):
                offenders.append(f"{func.name}: _json_output([])")
            if (
                name == "print"
                and args
                and isinstance(args[0], ast.Constant)
                and isinstance(args[0].value, str)
                and args[0].value.startswith("[dim]No ")
            ):
                offenders.append(f"{func.name}: {args[0].value}")
    assert offenders == []
