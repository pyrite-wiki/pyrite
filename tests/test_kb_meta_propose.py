"""`pyrite kb meta propose`: read-only proposal of each type's `meta_fields` (#2610).

ADR-0055 3a.1 to 3a.3 and 3a.5: walk a KB's entry files without writing
anything, fold keys the way a declaration folds them, classify each key by
what Pyrite knows (never by frequency), and emit a `types:` YAML snippet that
`meta_fields_findings` accepts with zero findings.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from pyrite.cli import app
from pyrite.config import KBConfig, PyriteConfig, Settings, save_config
from pyrite.schema.kb_schema import KBSchema
from pyrite.schema.meta_fields import (
    NEVER_META,
    SPLIT_LISTS,
    meta_fields_findings,
)
from pyrite.services.acting import local_process
from pyrite.services.meta_propose import propose
from pyrite.utils.yaml import load_yaml
from tests._world import pointed
from tests.cli_help import plain

REPO_ROOT = Path(__file__).resolve().parents[1]
TYPED_FIXTURE = REPO_ROOT / "conformance" / "fixtures" / "typed"
REPO_KB = REPO_ROOT / "kb"

runner = CliRunner()


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(cwd)},
        timeout=60,
    ).stdout.decode("utf-8")


def _write(root: Path, files: dict[str, bytes | str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


def _invoke(tmp_path: Path, kbs: list[KBConfig], *args: str):
    """Run the real CLI with a real config.yaml on disk and no index DB."""
    config_dir = tmp_path / "config"
    index_path = tmp_path / "never-created-index.db"
    config = PyriteConfig(
        knowledge_bases=kbs,
        settings=Settings(index_path=index_path),
    )
    with pointed(config_dir):
        save_config(config)
        return runner.invoke(app, list(args))


def _propose(tmp_path: Path, root: Path, name: str, *options: str):
    kb = KBConfig(name=name, path=root)
    return _invoke(tmp_path, [kb], "kb", "meta", "propose", "-k", name, *options)


def _json(result) -> dict[str, Any]:
    assert result.output.strip(), result.output
    return json.loads(result.output)


def _assert_split_choices(snippet: str, entry_type: str, expected: list[str]) -> None:
    """Removing just the comment markers must produce the exact, valid opt-in list."""
    enabled = load_yaml(snippet.replace("      # - ", "      - "))
    assert enabled == {"types": {entry_type: {"meta_fields": expected}}}
    assert meta_fields_findings(KBSchema.from_dict(enabled)) == []


def _merge_proposed_yaml(kb_yaml_data: dict[str, Any], proposed_yaml: str) -> dict[str, Any]:
    """Paste `--format yaml` output's `types.<t>.meta_fields` into a kb.yaml dict."""
    snippet = load_yaml(proposed_yaml)
    assert isinstance(snippet, dict) and set(snippet) == {"types"}
    merged = dict(kb_yaml_data)
    types_block = dict(merged.get("types") or {})
    for type_name, proposed_spec in snippet["types"].items():
        assert set(proposed_spec) == {"meta_fields"}
        types_block[type_name] = {**(types_block.get(type_name) or {}), **proposed_spec}
    merged["types"] = types_block
    return merged


# ---------------------------------------------------------------------------
# Read-only contract: writes nothing anywhere
# ---------------------------------------------------------------------------


def test_propose_writes_nothing_leaves_git_clean_and_creates_no_index_or_config(tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _git(root, "config", "core.autocrlf", "false")
    _write(
        root,
        {
            "kb.yaml": "name: notes\ntypes:\n  note: {}\n",
            "a.md": (
                "---\nid: a\ntype: note\ntitle: A\ncreated_at: 2026-01-01T00:00:00Z\n---\nBody.\n"
            ),
        },
    )
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")

    config_dir = tmp_path / "config"
    index_path = tmp_path / "never-created-index.db"
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name="notes", path=root)],
        settings=Settings(index_path=index_path),
    )
    with pointed(config_dir):
        save_config(config)
        before_config = {
            p.relative_to(config_dir).as_posix(): p.read_bytes()
            for p in sorted(config_dir.rglob("*"))
            if p.is_file()
        }
        for fmt in ("json", "text", "yaml"):
            result = runner.invoke(app, ["kb", "meta", "propose", "-k", "notes", "--format", fmt])
            assert result.exit_code == 0, (fmt, result.output)

        after_config = {
            p.relative_to(config_dir).as_posix(): p.read_bytes()
            for p in sorted(config_dir.rglob("*"))
            if p.is_file()
        }

    assert _git(root, "status", "--porcelain") == ""
    assert not index_path.exists()
    assert not (root / ".pyrite").exists()
    assert not (root / ".kb").exists()
    assert after_config == before_config


def test_propose_on_absent_config_dir_creates_nothing(tmp_path):
    absent_config = tmp_path / "absent-config"
    with pointed(absent_config):
        result = runner.invoke(app, ["kb", "meta", "propose", "-k", "missing"])
    assert result.exit_code == 1
    payload = _json(result)
    assert payload["error_code"] == "KB_NOT_FOUND"
    assert not absent_config.exists()


# ---------------------------------------------------------------------------
# Output formats: JSON, YAML, text
# ---------------------------------------------------------------------------


def test_json_output_shape_and_refusal_text(tmp_path):
    root = tmp_path / "kb"
    _write(
        root,
        {
            "kb.yaml": "name: sample\ntypes:\n  note: {}\n",
            "one.md": (
                "---\n"
                "id: one\n"
                "type: note\n"
                "title: One\n"
                "created_at: 2026-01-01T00:00:00Z\n"
                "custom_note: hello\n"
                "sources:\n"
                "  - url: https://example.org/a\n"
                "    verified: true\n"
                "---\nBody.\n"
            ),
            "two.md": ("---\nid: two\ntype: note\ntitle: Two\n---\nBody.\n"),
        },
    )
    result = _propose(tmp_path, root, "sample")
    assert result.exit_code == 0, result.output
    data = _json(result)
    assert data["outcome"] == "done"
    assert data["kb"] == "sample"
    assert data["meta_format_known"] is True
    assert data["entry_count"] == 2
    assert data["skipped"] == []

    note = data["types"]["note"]
    assert note["entry_count"] == 2
    assert note["declared_in_schema"] is True
    keys = note["keys"]

    assert keys["created_at"] == {"group": "default", "count": 1, "share": 0.5}
    assert keys["sources[].verified"] == {"group": "split", "count": 1, "share": 0.5}
    assert keys["custom_note"] == {"group": "undecided", "count": 1, "share": 0.5}

    assert keys["title"]["group"] == "refused"
    assert keys["title"]["count"] == 2
    assert keys["title"]["share"] == 1.0
    assert "never-meta" in keys["title"]["refusal"]

    assert keys["sources[].url"]["group"] == "refused"
    assert "split list" in keys["sources[].url"]["refusal"]

    for group_name in ("default", "split", "refused", "declared", "undecided"):
        assert group_name in note["groups"]
    for key_name, meta in keys.items():
        if meta["group"] != "refused":
            assert "refusal" not in meta, key_name


def test_yaml_output_prints_only_types_block(tmp_path):
    root = tmp_path / "kb"
    _write(
        root,
        {
            "kb.yaml": "name: sample\ntypes:\n  note: {}\n",
            "one.md": (
                "---\n"
                "id: one\n"
                "type: note\n"
                "title: One\n"
                "created_at: 2026-01-01T00:00:00Z\n"
                "custom_note: hello\n"
                "sources:\n"
                "  - url: https://example.org/a\n"
                "    verified: true\n"
                "---\nBody.\n"
            ),
        },
    )
    result = _propose(tmp_path, root, "sample", "--format", "yaml")
    assert result.exit_code == 0, result.output
    assert result.stdout == result.output
    assert load_yaml(result.stdout) == {"types": {"note": {"meta_fields": ["created_at"]}}}
    _assert_split_choices(result.stdout, "note", ["created_at", "sources[].verified"])
    assert "custom_note" not in result.output
    assert "title" not in result.output
    assert "sources[].url" not in result.output


def test_shared_format_default_and_explicit_overrides(tmp_path, monkeypatch):
    root = tmp_path / "kb"
    _write(root, {"a.md": "---\ncreated_at: today\nsources: [{verified: true}]\n---\n"})
    monkeypatch.setenv("PYRITE_FORMAT", "yaml")
    snippet = _propose(tmp_path, root, "sample")
    report = _propose(tmp_path, root, "sample", "--format=json")
    text = _propose(tmp_path, root, "sample", "--format", "text")
    rich = _propose(tmp_path, root, "sample", "--format", "rich")
    for result in (snippet, report, text, rich):
        assert result.exit_code == 0, result.output
    assert snippet.stdout == _json(report)["yaml"]
    _assert_split_choices(snippet.stdout, "note", ["created_at", "sources[].verified"])
    assert text.stdout == rich.stdout
    assert text.stdout.endswith(snippet.stdout)
    assert "entry file(s) scanned" in text.stdout


def test_shared_format_refusals_are_not_snippets(tmp_path):
    args = ("kb", "meta", "propose", "-k", "absent", "--format")
    yaml = _invoke(tmp_path, [], *args, "yaml")
    assert yaml.exit_code == 1, yaml.output
    assert not yaml.stdout.lstrip().startswith("{")
    error = load_yaml(yaml.stdout)
    assert error["outcome"] == "error"
    assert error["error_code"] == "KB_NOT_FOUND"
    assert "types" not in error

    text = _invoke(tmp_path, [], *args, "text")
    assert text.exit_code == 1, text.output
    assert "ERROR [KB_NOT_FOUND]" in plain(text.stdout)


def test_proposal_formats_do_not_change_other_shared_commands():
    from pyrite.cli.outcome import Outcome
    from pyrite.cli.output import declares_shared_format
    from tests.outcome_walk import click_command, planted

    assert declares_shared_format(click_command(app, ("kb", "meta", "propose")))
    path = ("task", "list")
    data = {"yaml": "types: {}\n"}
    with planted(app, path, lambda: Outcome.done(data)):
        ordinary = runner.invoke(app, [*path, "--format", "yaml"])
        invalid = runner.invoke(app, [*path, "--format", "text"])
    assert ordinary.exit_code == 0, ordinary.output
    assert load_yaml(ordinary.stdout) == {**data, "outcome": "done"}
    assert invalid.exit_code == 2, invalid.output


def test_text_output_renders_groups_and_escapes_control_chars(tmp_path):
    root = tmp_path / "kb"
    _write(
        root,
        {
            "kb.yaml": "name: sample\ntypes:\n  note: {}\n",
            "one.md": (
                "---\n"
                "id: one\n"
                "type: note\n"
                "title: One\n"
                "created_at: 2026-01-01T00:00:00Z\n"
                '"bad\\x1b[31mkey": 1\n'
                "---\nBody.\n"
            ),
        },
    )
    result = _propose(tmp_path, root, "sample", "--format", "text")
    assert result.exit_code == 0, result.output
    assert "note" in result.output
    assert "default" in result.output
    assert "created_at" in result.output
    assert "refused" in result.output
    assert "types:" in result.output
    assert "\x1b" not in result.output


# ---------------------------------------------------------------------------
# Schema acceptance: pasting `--format yaml` yields zero meta_fields_findings
# ---------------------------------------------------------------------------


def test_pasting_yaml_into_typed_fixture_gives_zero_meta_fields_findings(tmp_path):
    typed_copy = tmp_path / "typed"
    shutil.copytree(TYPED_FIXTURE, typed_copy)

    json_res = _propose(tmp_path, typed_copy, "typed", "--format", "json")
    assert json_res.exit_code == 0, json_res.output
    data = _json(json_res)
    source_note = data["types"]["source_note"]
    declared = [
        "claims[].outcome",
        "provenance.agent_confidence",
        "sources[].verified",
        "sources[].verified_date",
    ]
    for declared_key in declared:
        assert source_note["keys"][declared_key]["group"] == "declared", declared_key

    yaml_res = _propose(tmp_path, typed_copy, "typed", "--format", "yaml")
    assert yaml_res.exit_code == 0, yaml_res.output
    assert yaml_res.stdout == data["yaml"]
    assert load_yaml(yaml_res.stdout)["types"]["source_note"]["meta_fields"] == declared
    original_kb_yaml = load_yaml((typed_copy / "kb.yaml").read_text(encoding="utf-8"))
    merged = _merge_proposed_yaml(original_kb_yaml, yaml_res.stdout)
    schema = KBSchema.from_dict(merged)
    assert meta_fields_findings(schema) == []


def test_repo_kb_pasting_yaml_zero_findings_and_negative_controls(tmp_path):
    kb_copy = tmp_path / "pyrite-kb"
    shutil.copytree(REPO_KB, kb_copy)

    json_res = _propose(tmp_path, kb_copy, "pyrite", "--format", "json")
    assert json_res.exit_code == 0, json_res.output
    data = _json(json_res)

    backlog_keys = data["types"]["backlog_item"]["keys"]
    for author_key in ("kind", "effort", "priority", "importance", "rank"):
        assert backlog_keys[author_key]["group"] == "undecided", (
            author_key,
            backlog_keys[author_key],
        )

    task_keys = data["types"]["task"]["keys"]
    assert task_keys["status_change_log"]["group"] == "default"

    yaml_res = _propose(tmp_path, kb_copy, "pyrite", "--format", "yaml")
    assert yaml_res.exit_code == 0, yaml_res.output
    assert yaml_res.stdout == data["yaml"]
    parsed_snippet = load_yaml(yaml_res.stdout)
    backlog_proposed = (parsed_snippet["types"].get("backlog_item") or {}).get("meta_fields") or []
    for author_key in ("kind", "effort", "priority", "importance", "rank"):
        assert author_key not in backlog_proposed
        assert author_key not in yaml_res.stdout
    assert "status_change_log" in parsed_snippet["types"]["task"]["meta_fields"]

    original_kb_yaml = load_yaml((kb_copy / "kb.yaml").read_text(encoding="utf-8"))
    merged = _merge_proposed_yaml(original_kb_yaml, yaml_res.stdout)
    schema = KBSchema.from_dict(merged)
    assert meta_fields_findings(schema) == []


# ---------------------------------------------------------------------------
# Negative controls: frequency never decides; no hand-kept key lists
# ---------------------------------------------------------------------------


def test_high_frequency_custom_key_is_never_proposed(tmp_path):
    root = tmp_path / "freq"
    files: dict[str, str] = {"kb.yaml": "name: freq\ntypes:\n  note: {}\n"}
    for idx in range(10):
        files[f"n{idx}.md"] = (
            f"---\nid: n{idx}\ntype: note\ntitle: Note {idx}\n"
            "author_priority: high\ncustom_score: 9\n---\nBody.\n"
        )
    _write(root, files)
    result = _propose(tmp_path, root, "freq")
    assert result.exit_code == 0, result.output
    data = _json(result)
    keys = data["types"]["note"]["keys"]
    assert keys["author_priority"] == {"group": "undecided", "count": 10, "share": 1.0}
    assert keys["custom_score"] == {"group": "undecided", "count": 10, "share": 1.0}
    parsed = load_yaml(data["yaml"])
    assert parsed == {"types": {}}


def test_propose_imports_lists_from_meta_fields_and_defines_neither():
    source_path = REPO_ROOT / "pyrite" / "services" / "meta_propose.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))

    imported_from_meta_fields: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("meta_fields"):
            for alias in node.names:
                imported_from_meta_fields.add(alias.name)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assert target.id not in {"NEVER_META", "SPLIT_LISTS"}
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            assert node.target.id not in {"NEVER_META", "SPLIT_LISTS"}

    assert "NEVER_META" in imported_from_meta_fields
    assert "SPLIT_LISTS" in imported_from_meta_fields

    # No literal list/set/tuple/dict in meta_propose.py holds a hand-kept copy of
    # never-meta keys or split-list sub-keys.
    split_keys = {sub for subs in SPLIT_LISTS.values() for sub in subs}
    forbidden_literals = NEVER_META | split_keys
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
            strings = {
                elt.value
                for elt in node.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            }
            assert not (strings & forbidden_literals), (
                "meta_propose.py defines a literal key collection containing "
                f"{strings & forbidden_literals}"
            )
        if isinstance(node, ast.Dict):
            dict_keys = {
                k.value
                for k in node.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            }
            assert not (dict_keys & set(SPLIT_LISTS)), (
                "meta_propose.py defines a dict literal keyed by split fields "
                f"{dict_keys & set(SPLIT_LISTS)}"
            )


# ---------------------------------------------------------------------------
# Parametrised frontmatter shapes (groom section 3)
# ---------------------------------------------------------------------------


SHAPES = [
    pytest.param(
        "top_level_keys",
        {
            "kb.yaml": "name: s\ntypes:\n  note: {}\n",
            "a.md": (
                "---\nid: a\ntype: note\ntitle: A\n"
                "created_at: 2026-01-01T00:00:00Z\nowner: sam\n---\n"
            ),
        },
        "note",
        {"created_at": "default", "title": "refused", "owner": "undecided"},
        ["created_at"],
        [],
        id="top-level-keys",
    ),
    pytest.param(
        "metadata_mapping_folds",
        {
            "kb.yaml": "name: s\ntypes:\n  note: {}\n",
            "a.md": (
                "---\nid: a\ntype: note\ntitle: A\n"
                "metadata:\n  custom_flag: true\n  status: open\n"
                "  updated_at: 2026-01-02T00:00:00Z\n---\n"
            ),
        },
        "note",
        {"custom_flag": "undecided", "status": "refused", "updated_at": "default"},
        ["updated_at"],
        ["metadata"],
        id="metadata-mapping-folds",
    ),
    pytest.param(
        "single_metadata_prefix",
        {
            "kb.yaml": "name: s\ntypes:\n  note:\n    field_aliases: {logged_at: created_at}\n",
            "a.md": (
                "---\nmetadata:\n  logged_at: yesterday\n  title: Nested\n"
                "  sources:\n    - verified: true\n      url: example\n"
                "metadata.created_at: today\nmetadata.title: Dotted\n---\n"
            ),
        },
        "note",
        {
            "created_at": "default",
            "title": "refused",
            "sources": "refused",
            "sources[].verified": "split",
            "sources[].url": "refused",
        },
        ["created_at"],
        ["metadata", "logged_at", "metadata.created_at", "metadata.title"],
        id="single-prefix-alias-and-never-meta-count-once",
    ),
    pytest.param(
        "declared_field_alias_folds",
        {
            "kb.yaml": (
                "name: s\n"
                "types:\n"
                "  note:\n"
                "    field_aliases:\n"
                "      headline: title\n"
                "      logged_at: created_at\n"
                "      old_owner: owner\n"
            ),
            "a.md": (
                "---\nid: a\ntype: note\nheadline: Alias Title\n"
                "logged_at: 2026-01-01T00:00:00Z\nmetadata.logged_at: 2026-01-01T00:00:00Z\n"
                "old_owner: sam\n---\n"
            ),
        },
        "note",
        {"title": "refused", "created_at": "default", "owner": "undecided"},
        ["created_at"],
        ["headline", "logged_at", "metadata.logged_at", "old_owner"],
        id="declared-field-alias-folds",
    ),
    pytest.param(
        "links_never_meta_empty_split",
        {
            "kb.yaml": "name: s\ntypes:\n  note: {}\n",
            "a.md": (
                "---\nid: a\ntype: note\ntitle: A\n"
                "links:\n  - target: b\n    relation: related\n---\n"
            ),
        },
        "note",
        {"links": "refused", "links[].target": "refused", "links[].relation": "refused"},
        [],
        [],
        id="links-list-refused",
    ),
    pytest.param(
        "task_status_change_log_default",
        {
            "kb.yaml": "name: s\ntypes:\n  task: {}\n",
            "t1.md": (
                "---\nid: t1\ntype: task\ntitle: T1\n"
                "status_change_log:\n  - from: open\n    to: active\n"
                "  - from: active\n    to: done\n---\n"
            ),
        },
        "task",
        {
            "status_change_log": "default",
            "status_change_log[].from": "undecided",
            "status_change_log[].to": "undecided",
        },
        ["status_change_log"],
        [],
        id="task-status-change-log-default",
    ),
    pytest.param(
        "sources_and_claims_split_vs_refused",
        {
            "kb.yaml": "name: s\ntypes:\n  source_note: {}\n",
            "s1.md": (
                "---\nid: s1\ntype: source_note\ntitle: S1\n"
                "sources:\n  - url: https://example.org\n"
                "    verified: true\n    verified_date: 2026-02-01\n"
                "claims:\n  - assertion: X\n    outcome: supported\n---\n"
            ),
        },
        "source_note",
        {
            "sources": "refused",
            "sources[].url": "refused",
            "sources[].verified": "split",
            "sources[].verified_date": "split",
            "claims": "refused",
            "claims[].assertion": "refused",
            "claims[].outcome": "split",
        },
        [],
        [],
        id="sources-and-claims-split",
    ),
    pytest.param(
        "mapping_sub_key_provenance",
        {
            "kb.yaml": "name: s\ntypes:\n  source_note: {}\n",
            "s1.md": (
                "---\nid: s1\ntype: source_note\ntitle: S1\n"
                "provenance:\n  agent_confidence: 0.9\n---\n"
            ),
        },
        "source_note",
        {"provenance": "undecided", "provenance.agent_confidence": "undecided"},
        [],
        [],
        id="mapping-sub-key-provenance",
    ),
    pytest.param(
        "missing_type_counts_as_note",
        {
            "kb.yaml": "name: s\ntypes:\n  note: {}\n",
            "a.md": "---\nid: a\ntitle: Untyped\ncreated_at: 2026-01-01T00:00:00Z\n---\n",
        },
        "note",
        {"created_at": "default", "title": "refused"},
        ["created_at"],
        [],
        id="missing-type-is-note",
    ),
    pytest.param(
        "quoted_yaml_strings",
        {
            "kb.yaml": 'name: s\ntypes:\n  "null":\n    meta_fields: ["true", "audit: #1"]\n',
            "a.md": '---\nid: a\ntype: "null"\n"true": 1\n"audit: #1": 2\n---\n',
        },
        "null",
        {"true": "declared", "audit: #1": "declared"},
        ["audit: #1", "true"],
        [],
        id="quoted-yaml-strings",
    ),
    pytest.param(
        "ambiguous_writer_name_refused",
        {
            "kb.yaml": (
                "name: s\ntypes:\n  note:\n    fields:\n      reviews:\n        type: list\n"
            ),
            "a.md": "---\nid: a\ntype: note\ntitle: A\nreviews:\n  - ok\n---\n",
        },
        "note",
        {"reviews": "refused"},
        [],
        [],
        id="ambiguous-writer-name-refused",
    ),
]


@pytest.mark.parametrize(
    ("name", "files", "entry_type", "expected_groups", "expected_active", "absent_keys"),
    SHAPES,
)
def test_frontmatter_shapes(
    tmp_path, name, files, entry_type, expected_groups, expected_active, absent_keys
):
    root = tmp_path / name
    _write(root, files)
    result = _propose(tmp_path, root, "s")
    assert result.exit_code == 0, result.output
    data = _json(result)
    keys = data["types"][entry_type]["keys"]
    for key_name, expected_group in expected_groups.items():
        assert keys[key_name]["group"] == expected_group, (key_name, keys.get(key_name))
        assert keys[key_name]["count"] == 1
    for absent in absent_keys:
        assert absent not in keys, (absent, keys)

    parsed_yaml = load_yaml(data["yaml"])
    active = (parsed_yaml["types"].get(entry_type) or {}).get("meta_fields") or []
    assert active == expected_active
    choices = sorted(key for key, group in expected_groups.items() if group == "split")
    if choices or expected_active:
        _assert_split_choices(data["yaml"], entry_type, expected_active + choices)
    else:
        assert parsed_yaml == {"types": {}}

    kb_yaml_data = load_yaml((root / "kb.yaml").read_text(encoding="utf-8"))
    schema = KBSchema.from_dict(_merge_proposed_yaml(kb_yaml_data, data["yaml"]))
    assert meta_fields_findings(schema) == []


@pytest.mark.parametrize(
    "frontmatter",
    [
        pytest.param("metadata: {metadata: {created_at: today, title: A}}", id="nested"),
        pytest.param('metadata: {"metadata.created_at": today, "metadata.title": A}', id="mixed"),
        pytest.param('"metadata.metadata": {created_at: today, title: A}', id="dotted-parent"),
        pytest.param(
            '"metadata.metadata.created_at": today\n"metadata.metadata.title": A', id="dotted"
        ),
    ],
)
def test_double_metadata_preserves_the_refused_path(tmp_path, frontmatter):
    root = tmp_path / "kb"
    _write(root, {"a.md": f"---\ntype: note\n{frontmatter}\n---\n"})
    result = _propose(tmp_path, root, "s")
    assert result.exit_code == 0, result.output
    data = _json(result)
    keys = data["types"]["note"]["keys"]
    for field in ("created_at", "title"):
        path = f"metadata.metadata.{field}"
        assert keys[path]["group"] == "refused"
        assert "bag of custom fields" in keys[path]["refusal"]
        assert field not in keys
        assert f"metadata.{field}" not in keys
    assert data["yaml"] == "types: {}\n"


def test_double_metadata_cannot_add_a_split_choice_or_inflate_real_counts(tmp_path):
    root = tmp_path / "kb"
    _write(
        root,
        {
            "a.md": "---\nmetadata: {title: A, created_at: today}\n---\n",
            "b.md": (
                '---\nmetadata:\n  "metadata.sources": [{verified: true}]\n'
                '  "metadata.title": B\n  "metadata.created_at": yesterday\n---\n'
            ),
        },
    )
    result = _propose(tmp_path, root, "s")
    assert result.exit_code == 0, result.output
    data = _json(result)
    keys = data["types"]["note"]["keys"]
    assert keys["created_at"] == {"group": "default", "count": 1, "share": 0.5}
    assert keys["title"]["count"] == 1
    assert "never-meta" in keys["title"]["refusal"]
    assert keys["metadata.metadata.sources[].verified"]["group"] == "refused"
    assert data["types"]["note"]["groups"]["split"] == []
    _assert_split_choices(data["yaml"], "note", ["created_at"])


def test_undeclared_type_is_reported_and_still_counted(tmp_path):
    root = tmp_path / "kb"
    _write(
        root,
        {
            "kb.yaml": "name: s\ntypes:\n  note: {}\n",
            "w.md": (
                "---\nid: w\ntype: widget\ntitle: W\n"
                "created_at: 2026-01-01T00:00:00Z\nsize: 4\n---\n"
            ),
        },
    )
    result = _propose(tmp_path, root, "s")
    assert result.exit_code == 0, result.output
    data = _json(result)
    assert data["undeclared_types"] == ["widget"]
    widget = data["types"]["widget"]
    assert widget["declared_in_schema"] is False
    assert widget["entry_count"] == 1
    assert widget["keys"]["created_at"]["group"] == "default"
    assert widget["keys"]["size"]["group"] == "undecided"


def test_unlisted_files_are_not_walked(tmp_path):
    root = tmp_path / "kb"
    _write(
        root,
        {
            "kb.yaml": "name: s\ntypes:\n  note: {}\n",
            "README.md": "---\nid: r\ntype: note\ntitle: Readme\nreadme_only_key: 1\n---\n",
            "_templates/note.md": "---\nid: t\ntype: note\ntitle: Template\ntpl_only_key: 1\n---\n",
            ".hidden/secret.md": "---\nid: h\ntype: note\ntitle: Hidden\nhidden_only_key: 1\n---\n",
            "real.md": "---\nid: real\ntype: note\ntitle: Real\nreal_key: 1\n---\n",
        },
    )
    result = _propose(tmp_path, root, "s")
    assert result.exit_code == 0, result.output
    data = _json(result)
    assert data["entry_count"] == 1
    keys = data["types"]["note"]["keys"]
    assert "real_key" in keys
    assert "readme_only_key" not in keys
    assert "tpl_only_key" not in keys
    assert "hidden_only_key" not in keys


# ---------------------------------------------------------------------------
# Regimes: empty KB, unreadable files, unknown meta_format_version, opted in,
# --type filter, errors
# ---------------------------------------------------------------------------


def test_empty_kb_exits_zero_with_empty_groups(tmp_path):
    root = tmp_path / "empty"
    _write(root, {"kb.yaml": "name: empty\ntypes:\n  note: {}\n"})
    result = _propose(tmp_path, root, "empty")
    assert result.exit_code == 0, result.output
    data = _json(result)
    assert data["entry_count"] == 0
    assert data["types"] == {}
    assert data["skipped"] == []
    assert load_yaml(data["yaml"]) == {"types": {}}


def test_unreadable_files_are_skipped_with_reason(tmp_path):
    root = tmp_path / "kb"
    outside = tmp_path / "outside.md"
    outside.write_text(
        "---\nid: out\ntype: note\ntitle: Out\nsecret_key: 1\n---\n", encoding="utf-8"
    )
    _write(
        root,
        {
            "kb.yaml": "name: s\ntypes:\n  note: {}\n",
            "ok.md": "---\nid: ok\ntype: note\ntitle: OK\n---\n",
            "bad_yaml.md": "---\ntitle: [unclosed\n---\n",
            "nested/bad_date.md": "---\ncreated_at: 2024-02-30\n---\n",
            "deep.md": "---\nvalue: " + "[" * 250 + "]" * 250 + "\n---\n",
            "no_fm.md": "just plain markdown without frontmatter\n",
            "latin1.md": b"---\ntitle: caf\xe9\n---\n",
        },
    )
    link_created = False
    try:
        (root / "escape.md").symlink_to(outside)
        link_created = True
    except OSError:
        link_created = False

    result = _propose(tmp_path, root, "s")
    assert result.exit_code == 0, result.output
    data = _json(result)
    assert data["entry_count"] == 1
    skipped = {row["path"]: row["reason"] for row in data["skipped"]}
    assert {"bad_yaml.md", "deep.md", "no_fm.md", "latin1.md"} <= set(skipped)
    for name in ("bad_yaml.md", "deep.md", "nested/bad_date.md"):
        assert skipped[name].startswith("invalid frontmatter: ")
    if link_created:
        assert "escape.md" in skipped
        assert "secret_key" not in data["types"]["note"]["keys"]
        with local_process(False):
            rows = propose(KBConfig(name="s", path=root)).skipped
        assert {row["path"] for row in rows if "path" in row} == set(skipped) - {"escape.md"}
        [withheld] = [row for row in rows if "path" not in row]
        assert withheld["reason"].strip()
    for path, reason in skipped.items():
        assert reason.strip(), path

    text = _propose(tmp_path, root, "s", "--format", "text")
    assert text.exit_code == 0, text.output
    assert "  nested/bad_date.md: invalid frontmatter: " in text.stdout


def test_propose_propagates_unexpected_parser_errors(tmp_path, monkeypatch):
    root = tmp_path / "kb"
    _write(root, {"ok.md": "---\ntitle: OK\n---\n"})

    def fail(_text):
        raise TypeError("unexpected parser bug")

    monkeypatch.setattr("pyrite.utils.frontmatter.split_frontmatter", fail)
    with pytest.raises(TypeError, match="unexpected parser bug"):
        propose(KBConfig(name="s", path=root))


@pytest.mark.parametrize("bad_version", ["2", '"1"', "1.0", "true", "2026-01-01"])
def test_unknown_meta_format_version_reports_and_proposes_nothing(tmp_path, bad_version):
    root = tmp_path / "kb"
    _write(
        root,
        {
            "kb.yaml": f"name: s\nmeta_format_version: {bad_version}\ntypes:\n  note: {{}}\n",
            "a.md": "---\nid: a\ntype: note\ntitle: A\ncreated_at: 2026-01-01T00:00:00Z\n---\n",
        },
    )
    result = _propose(tmp_path, root, "s")
    assert result.exit_code == 0, result.output
    data = _json(result)
    assert data["meta_format_known"] is False
    assert data["types"] == {}
    assert data["entry_count"] == 0
    assert data["message"] and "meta_format_version" in data["message"]
    assert load_yaml(data["yaml"]) == {"types": {}}

    text_res = _propose(tmp_path, root, "s", "--format", "text")
    assert text_res.exit_code == 0, text_res.output
    assert "meta_format_version" in text_res.output

    yaml_res = _propose(tmp_path, root, "s", "--format", "yaml")
    assert yaml_res.exit_code == 0, yaml_res.output
    assert yaml_res.stdout == data["yaml"]
    assert "meta_format_version" in yaml_res.stderr


def test_already_opted_in_kb_shows_declared(tmp_path):
    root = tmp_path / "kb"
    _write(
        root,
        {
            "kb.yaml": (
                "name: s\n"
                "types:\n"
                "  note:\n"
                "    meta_fields:\n"
                "      - revision_log\n"
                "      - sources[].verified\n"
            ),
            "a.md": (
                "---\nid: a\ntype: note\ntitle: A\n"
                "revision_log: [v1]\n"
                "created_at: 2026-01-01T00:00:00Z\n"
                "sources:\n  - url: https://example.org\n    verified: true\n    confidence: high\n"
                "---\n"
            ),
        },
    )
    result = _propose(tmp_path, root, "s")
    assert result.exit_code == 0, result.output
    data = _json(result)
    keys = data["types"]["note"]["keys"]
    assert keys["revision_log"]["group"] == "declared"
    assert keys["sources[].verified"]["group"] == "declared"
    assert keys["created_at"]["group"] == "default"
    assert keys["sources[].confidence"]["group"] == "split"

    yaml_res = _propose(tmp_path, root, "s", "--format", "yaml")
    assert yaml_res.exit_code == 0, yaml_res.output
    assert yaml_res.stdout == data["yaml"]
    active = ["created_at", "revision_log", "sources[].verified"]
    assert load_yaml(yaml_res.stdout) == {"types": {"note": {"meta_fields": active}}}
    _assert_split_choices(yaml_res.stdout, "note", [*active, "sources[].confidence"])


def test_type_filter_limits_report_and_yaml(tmp_path):
    root = tmp_path / "kb"
    _write(
        root,
        {
            "kb.yaml": "name: s\ntypes:\n  note: {}\n  task: {}\n",
            "n1.md": "---\nid: n1\ntype: note\ntitle: N1\ncreated_at: 2026-01-01T00:00:00Z\n---\n",
            "t1.md": "---\nid: t1\ntype: task\ntitle: T1\nstatus_change_log: []\n---\n",
        },
    )
    result = _propose(tmp_path, root, "s", "--type", "task")
    assert result.exit_code == 0, result.output
    data = _json(result)
    assert list(data["types"]) == ["task"]
    assert data["entry_count"] == 1
    assert list(load_yaml(data["yaml"])["types"]) == ["task"]

    missing_type = _propose(tmp_path, root, "s", "-t", "nonexistent")
    assert missing_type.exit_code == 0, missing_type.output
    assert _json(missing_type)["types"] == {}


def test_error_exit_codes_for_unknown_kb_missing_folder_and_invalid_kb_yaml(tmp_path):
    missing_dir = tmp_path / "gone"
    bad_yaml_dir = tmp_path / "broken"
    _write(bad_yaml_dir, {"kb.yaml": "types: [unclosed\n"})
    kbs = [
        KBConfig(name="gone", path=missing_dir),
        KBConfig(name="broken", path=bad_yaml_dir),
    ]

    unknown = _invoke(tmp_path, kbs, "kb", "meta", "propose", "-k", "does-not-exist")
    assert unknown.exit_code == 1
    assert _json(unknown)["error_code"] == "KB_NOT_FOUND"
    assert _json(unknown)["outcome"] == "error"

    missing = _invoke(tmp_path, kbs, "kb", "meta", "propose", "-k", "gone")
    assert missing.exit_code == 1
    assert _json(missing)["error_code"] == "KB_UNREADABLE"

    broken = _invoke(tmp_path, kbs, "kb", "meta", "propose", "-k", "broken")
    assert broken.exit_code == 1
    assert _json(broken)["error_code"] == "KB_CONFIG_INVALID"

    bad_fmt = _invoke(tmp_path, kbs, "kb", "meta", "propose", "-k", "broken", "--format", "csv")
    assert bad_fmt.exit_code == 2
    assert json.loads(bad_fmt.stdout)["error_code"] == "USAGE_ERROR"


# ---------------------------------------------------------------------------
# Help and docs
# ---------------------------------------------------------------------------


def test_help_lists_propose_and_options():
    group_help = runner.invoke(app, ["kb", "meta", "--help"])
    assert group_help.exit_code == 0, group_help.output
    assert "propose" in plain(group_help.output)

    cmd_help = runner.invoke(app, ["kb", "meta", "propose", "--help"])
    assert cmd_help.exit_code == 0, cmd_help.output
    help_text = plain(cmd_help.output)
    for flag in ("--kb", "-k", "--type", "-t", "--format"):
        assert flag in help_text, help_text
    assert "yaml" in help_text.lower()


def test_kb_format_doc_documents_kb_meta_propose():
    doc = (REPO_ROOT / "docs" / "kb-format.md").read_text(encoding="utf-8")
    assert "pyrite kb meta propose" in doc
