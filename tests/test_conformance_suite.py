"""The KB format conformance suite, L0 and pin (#2593, #2609, ADR-0055 decision 8).

`conformance/run.py` is the suite: stdlib only, run by any tool through an
adapter. These tests run it against Pyrite's adapter and against the stub, show
it fails when a manifest or an answer is wrong, and pin what it must never
import. Expected values are written here by hand from ADR-0055, never computed
by the runner under test.
"""

from __future__ import annotations

import ast
import hashlib
import datetime as dt
import importlib.util
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from ruamel.yaml import YAML
from ruamel.yaml.constructor import DuplicateKeyError

ROOT = Path(__file__).resolve().parent.parent
SUITE = ROOT / "conformance"
RUN = SUITE / "run.py"

# The last line of each pin, written out independently of the adapter and the runner.
PIN_LINES = {
    "2026.md": b"id: '2026'\n",
    "Mixed-Case.md": b"id: Mixed-Case\n",
    "crlf-note.md": b"id: crlf-note\r\n",
    "no-title.md": b"id: no-title\n",
    "notes/untitled-idea.md": b"id: 'notes/untitled-idea'\n",
}
PIN_REFUSALS = {"empty-id.md": "empty_id", "no-frontmatter.md": "no_frontmatter"}


def _load_runner():
    spec = importlib.util.spec_from_file_location("conformance_run", RUN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pyrite_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    env["PYRITE_CONFORMANCE_CLI"] = str(Path(sys.executable).parent / "pyrite")
    return env


def _run(
    args: list[str], *, cwd: Path = ROOT, env: dict[str, str] | None = None, timeout: int = 300
):
    return subprocess.run(
        args,
        cwd=cwd,
        env=env if env is not None else _pyrite_env(),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _suite_copy(tmp_path: Path) -> Path:
    copy = tmp_path / "suite" / "conformance"
    shutil.copytree(SUITE, copy, ignore=shutil.ignore_patterns("__pycache__"))
    return copy


def _stub_run(copy: Path, *extra: str, env_extra: dict[str, str] | None = None, level="L0"):
    env = {"PATH": os.environ.get("PATH", ""), **(env_extra or {})}
    stub = f"{sys.executable} -I -S {copy / 'adapters' / 'stub'}"
    return _run(
        [
            sys.executable,
            "-I",
            "-S",
            str(copy / "run.py"),
            "--adapter",
            stub,
            "--level",
            level,
            *extra,
        ],
        cwd=copy.parent,
        env=env,
    )


def _edit_json(path: Path, edit) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    edit(data)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _case_lines(output: str, status: str) -> set[str]:
    return {line.split()[1] for line in output.splitlines() if line.startswith(status + " ")}


# --------------------------------------------------------------------------
# Pyrite passes L0, with its known gaps (acceptance 1, 2)
# --------------------------------------------------------------------------


def _pyrite_gaps():
    return {
        line.split()[0]
        for line in (SUITE / "known-gaps" / "pyrite.txt").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    }


@pytest.mark.timeout(300)  # Two independent indexes and a real CLI get per entry on each KB.
def test_pyrite_passes_l0_on_both_fixtures_with_every_failure_a_known_gap():
    proc = _run(
        [
            sys.executable,
            str(RUN),
            "--adapter",
            f"{sys.executable} {SUITE / 'adapters' / 'pyrite'}",
            "--level",
            "L0",
            "-v",
        ]
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    passed = _case_lines(proc.stdout, "PASS")
    gaps = _case_lines(proc.stdout, "GAP")
    # Both fixtures ran, and the deleted-.kb/meta/ pass is reported as its own case.
    assert {"hand-written/meta-deleted", "typed/meta-deleted"} <= passed
    assert {"typed/manifest", "typed/declarations", "hand-written/list", "typed/list"} <= passed
    # The ids, types, bodies and links of every typed entry are Pyrite's own reading.
    for path in ("notes/river-survey.md", "notes/second-survey.md", "people/ada-example.md"):
        assert {f"typed/{path}:{a}" for a in ("id", "type", "body", "links")} <= passed
    # Every GAP is a line of the known-gaps file, each beside an issue.
    assert not any("/pin/" in case for case in passed | gaps)
    assert gaps == {case for case in _pyrite_gaps() if "/pin/" not in case}


@pytest.mark.timeout(300)  # A real CLI pin and every entry read on both sides of it.
@pytest.mark.parametrize("name", ["hand-written", "typed"])
def test_pyrite_pin_matches_its_reader_and_only_known_values_differ(tmp_path, name):
    # L0+ runs all of L0 above, then this operation. Drive it directly so we
    # don't register, index and read the same four L0 copies a second time.
    runner = _load_runner()
    manifest = json.loads((SUITE / "expected" / name / "read.json").read_text())
    entries = {e["path"]: e for e in manifest["entries"]}
    adapter = [sys.executable, str(SUITE / "adapters" / "pyrite")]
    env = {**_pyrite_env(), "CONFORMANCE_FIXTURE": name}
    results = runner.run_pin(name, SUITE, adapter, entries, tmp_path, env)

    prefix = f"{name}/pin/"
    expected = {prefix + "reads", prefix + "files"}
    if name == "hand-written":
        expected.update(f"{prefix}{p}:{a}" for p in PIN_LINES for a in ("line", "value"))
        expected.update(f"{prefix}{p}:refuse" for p in PIN_REFUSALS)
    assert {case for case, _ in results} == expected, results
    failed = {case: error for case, error in results if error is not None}
    assert all(case.endswith(":value") for case in failed), failed
    assert failed.keys() == {case for case in _pyrite_gaps() if case.startswith(prefix)}, failed


def test_a_reader_that_does_not_know_meta_fields_reads_the_typed_fixture_the_same(tmp_path):
    """The `typed` fixture's sub-key declarations change no content answer (moved
    here from #2568). Since #2569 an opted-in type's read also answers `meta`,
    its declared meta rebuilt from `.kb/meta/`; the rest is the same."""
    adapter = [sys.executable, str(SUITE / "adapters" / "pyrite")]
    answers = {}
    for label in ("declared", "undeclared"):
        kb = tmp_path / label / "kb"
        shutil.copytree(SUITE / "fixtures" / "typed", kb)
        if label == "undeclared":
            text = (kb / "kb.yaml").read_text()
            head, _, _ = text.partition("    meta_fields:\n")
            (kb / "kb.yaml").write_text(head)
            assert "meta_fields" not in (kb / "kb.yaml").read_text()
        env = {**_pyrite_env(), "CONFORMANCE_SCRATCH": str(kb.parent)}
        proc = _run([*adapter, "read", str(kb), "notes/river-survey.md"], env=env)
        assert proc.returncode == 0, proc.stderr
        answer = json.loads(proc.stdout)
        for volatile in ("created_at", "updated_at"):  # index times (#2402)
            answer["frontmatter"].pop(volatile, None)
        answers[label] = answer
    assert "meta" not in answers["undeclared"]
    assert answers["declared"].pop("meta")["current"] == ["r-0002"]
    assert answers["declared"] == answers["undeclared"]
    assert answers["declared"]["frontmatter"]["claims"][0]["outcome"] == "supported"


def test_a_rewrite_of_kb_yaml_keeps_the_meta_fields_declaration(tmp_path):
    """`kb schema add-type` rewrites kb.yaml; the `meta_fields` it does not know survive."""
    kb = tmp_path / "kb"
    shutil.copytree(SUITE / "fixtures" / "typed", kb)
    env = {
        **_pyrite_env(),
        "HOME": str(tmp_path / "home"),
        "PYRITE_DATA_DIR": str(tmp_path / "data"),
        "PYRITE_AUTO_EMBED": "0",
    }
    cli = env["PYRITE_CONFORMANCE_CLI"]
    for args in (
        ["kb", "add", str(kb), "--name", "typed"],
        ["kb", "schema", "add-type", "typed", "--type", "visit"],
    ):
        proc = _run([cli, *args], cwd=tmp_path, env=env)
        assert proc.returncode == 0, proc.stdout + proc.stderr
    rewritten = YAML(typ="safe").load((kb / "kb.yaml").read_text())
    assert "visit" in rewritten["types"], "the rewrite did not happen, so this test proves nothing"
    assert rewritten["types"]["source_note"]["meta_fields"] == [
        "sources[].verified",
        "sources[].verified_date",
        "claims[].outcome",
        "provenance.agent_confidence",
    ]


# --------------------------------------------------------------------------
# The suite needs nothing of Pyrite's (acceptance: stub, AST)
# --------------------------------------------------------------------------


def test_the_stub_passes_l0_from_a_copy_outside_the_repository_with_only_the_stdlib(tmp_path):
    copy = _suite_copy(tmp_path)
    proc = _stub_run(copy, "--no-known-gaps")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert " 0 failed" in proc.stdout and " 0 known gaps" in proc.stdout


def test_pin_goldens_add_only_the_last_line_and_both_yaml_readers_get_the_manifest_id():
    fixture = SUITE / "fixtures" / "hand-written"
    expected = SUITE / "expected" / "hand-written"
    pin = expected / "pin"
    manifest = json.loads((expected / "read.json").read_text())
    entries = {e["path"]: e for e in manifest["entries"] if "id" not in e["frontmatter"]}
    assert set(entries) == set(PIN_LINES)
    assert {"sub/README.md", "_templates/x.md"} <= set(manifest["not_entries"])
    assert {p.relative_to(pin).as_posix() for p in pin.rglob("*.md")} == set(PIN_LINES)
    for rel, line in PIN_LINES.items():
        original = (fixture / rel).read_bytes()
        pinned = (pin / rel).read_bytes()
        at = original.index(b"\n---") + 1
        assert pinned == original[:at] + line + original[at:], rel
        body = original[at + 3 :].strip()
        assert hashlib.sha256(body).hexdigest() == entries[rel]["body_sha256"], rel
        if rel == "crlf-note.md":
            assert b"\n" not in original.replace(b"\r\n", b"")
        for version in ((1, 1), (1, 2)):
            reader = YAML(typ="safe", pure=True)
            reader.version = version
            assert reader.load(line.decode()) == {"id": entries[rel]["id"]}, rel
    cases = json.loads((pin / "refusals.json").read_text())
    assert {p: row["expected"] for p, row in cases.items()} == {
        p: {"refuse": reason} for p, reason in PIN_REFUSALS.items()
    }
    assert "\nid:\n" in cases["empty-id.md"]["input"]
    assert "---" not in cases["no-frontmatter.md"]["input"]


def test_pin_passes_outside_the_repository_and_typed_needs_no_writes(tmp_path):
    copy = _suite_copy(tmp_path)
    proc = _stub_run(copy, "--no-known-gaps", "-v", level="L0+")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    passed = _case_lines(proc.stdout, "PASS")
    assert {"hand-written/pin/reads", "hand-written/pin/files"} <= passed
    typed = {c for c in passed if c.startswith("typed/pin/")}
    assert typed == {"typed/pin/reads", "typed/pin/files"}
    assert {f"hand-written/pin/{p}:{a}" for p in PIN_LINES for a in ("line", "value")} <= passed
    assert {f"hand-written/pin/{p}:refuse" for p in PIN_REFUSALS} <= passed


@pytest.mark.parametrize(
    ("path", "old", "new", "point"),
    [
        ("Mixed-Case.md", b"Mixed-Case", b"mixedcase", "value"),
        ("Mixed-Case.md", b"Mixed-Case", b"Mixed-Case-2", "collision"),
        ("2026.md", b"id: '2026'", b"id: 2026", "line"),
        ("crlf-note.md", b"\r\n", b"\n", "line"),
        ("notes/untitled-idea.md", b"A file", b"An edited file", "line"),
        ("sub/README.md", b"\n---", b"\nid: readme\n---", "file set"),
        ("_templates/x.md", b"\n---", b"\nid: x\n---", "file set"),
        ("empty-id.md", b"id:\n", b"id: filled\n", "file set"),
        ("no-frontmatter.md", b"This entry", b"---\nid: added\n---\nThis entry", "file set"),
    ],
)
def test_a_bad_pin_names_the_file_and_point_even_with_a_value_gap(tmp_path, path, old, new, point):
    copy = _suite_copy(tmp_path)
    truth = tmp_path / "truth"
    shutil.copytree(SUITE / "expected", truth)
    pin = truth / "hand-written" / "pin"
    target = pin / path
    if path in PIN_REFUSALS:
        original = json.loads((pin / "refusals.json").read_text())[path]["input"].encode()
    elif path in PIN_LINES:
        original = target.read_bytes()
    else:
        original = (SUITE / "fixtures" / "hand-written" / path).read_bytes()
    target.parent.mkdir(parents=True, exist_ok=True)
    assert old in original
    target.write_bytes(original.replace(old, new))
    gaps = tmp_path / "gaps.txt"
    if path in PIN_LINES:
        gaps.write_text(f"hand-written/pin/{path}:value  #2579\n")
    proc = _stub_run(
        copy,
        "--fixture",
        "hand-written",
        "--known-gaps",
        str(gaps),
        env_extra={"STUB_MANIFESTS": str(truth)},
        level="L0+",
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    case = f"{path}:line" if path in PIN_LINES else "files"
    assert _case_lines(proc.stdout, "FAIL") == {f"hand-written/pin/{case}"}, proc.stdout
    failure = next(line for line in proc.stdout.splitlines() if line.startswith("FAIL "))
    assert path in failure and point in failure, failure


def test_a_pin_matching_the_golden_still_fails_if_the_reader_reported_a_different_id(tmp_path):
    copy = _suite_copy(tmp_path)
    truth = tmp_path / "truth"
    shutil.copytree(SUITE / "expected", truth)

    def change_read(manifest):
        entry = next(e for e in manifest["entries"] if e["path"] == "Mixed-Case.md")
        entry["id"] = "untitled-idea"

    _edit_json(truth / "hand-written" / "read.json", change_read)
    gaps = tmp_path / "gaps.txt"
    gaps.write_text("hand-written/Mixed-Case.md:id  #2579\n")
    proc = _stub_run(
        copy,
        "--fixture",
        "hand-written",
        "--known-gaps",
        str(gaps),
        "-v",
        env_extra={"STUB_MANIFESTS": str(truth)},
        level="L0+",
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "hand-written/pin/Mixed-Case.md:value" in _case_lines(proc.stdout, "PASS")
    assert _case_lines(proc.stdout, "FAIL") == {"hand-written/pin/Mixed-Case.md:line"}, proc.stdout
    assert "reader's value 'untitled-idea'" in proc.stdout


def test_pin_grades_both_refusal_reasons(tmp_path):
    def change_reasons(cases):
        for row in cases.values():
            row["expected"] = {"refuse": "other"}

    copy = _suite_copy(tmp_path)
    refusals = copy / "expected" / "hand-written" / "pin" / "refusals.json"
    _edit_json(refusals, change_reasons)
    proc = _stub_run(
        copy,
        "--fixture",
        "hand-written",
        level="L0+",
        env_extra={"STUB_MANIFESTS": str(SUITE / "expected")},
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    failed = _case_lines(proc.stdout, "FAIL")
    assert failed == {f"hand-written/pin/{p}:refuse" for p in PIN_REFUSALS}


def test_pin_compares_the_actual_reads_even_for_an_entry_it_did_not_write(tmp_path):
    copy = _suite_copy(tmp_path)
    stub = copy / "adapters" / "stub"
    real = stub.with_name("real-stub")
    stub.rename(real)
    stub.write_text(
        "import json, subprocess, sys\n"
        "from pathlib import Path\n"
        f"out = subprocess.check_output([sys.executable, '-I', '-S', {str(real)!r}, "
        "*sys.argv[1:]], timeout=30)\n"
        "answer = json.loads(out)\n"
        "note = Path(sys.argv[2]) / 'Mixed-Case.md'\n"
        "if sys.argv[1] == 'read' and b'id: Mixed-Case' in note.read_bytes():\n"
        "    if sys.argv[3] == 'Mixed-Case.md': answer['id'] = 'changed'\n"
        "    if sys.argv[3] == 'welcome.md': answer['links'] = []\n"
        "print(json.dumps(answer))\n"
    )
    gaps = tmp_path / "gaps.txt"
    gaps.write_text("hand-written/pin/reads  #2579\n")
    proc = _stub_run(copy, "--fixture", "hand-written", "--known-gaps", str(gaps), level="L0+")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _case_lines(proc.stdout, "FAIL") == {"hand-written/pin/reads"}, proc.stdout
    assert "Mixed-Case.md:id" in proc.stdout and "welcome.md:links" in proc.stdout


@pytest.mark.parametrize(
    "change",
    [
        "drop-field",
        "omit-defaults",
        pytest.param(
            "equivalent",
            marks=pytest.mark.control(reason="order and repeats do not change a set of names"),
        ),
    ],
)
def test_pin_compares_defaults_as_sets_per_type(tmp_path, change):
    """Only the declarations response after pin differs, and only in its defaults."""
    copy = _suite_copy(tmp_path)
    real = SUITE / "adapters" / "stub"
    (copy / "adapters" / "stub").write_text(
        "import json, os, subprocess, sys\n"
        "from pathlib import Path\n"
        f"out = subprocess.check_output([sys.executable, '-I', '-S', {str(real)!r}, "
        "*sys.argv[1:]], timeout=30)\n"
        "answer = json.loads(out)\n"
        "pinned = Path(os.environ['CONFORMANCE_SCRATCH']) / 'pinned'\n"
        "if sys.argv[1] == 'pin': pinned.touch()\n"
        "if sys.argv[1] == 'declarations' and pinned.exists():\n"
        f"    change = {change!r}\n"
        "    names = answer['defaults']['person']\n"
        "    if change == 'drop-field': names.remove('reviews')\n"
        "    if change == 'omit-defaults': del answer['defaults']\n"
        "    if change == 'equivalent': names[:] = [*reversed(names), 'reviews']\n"
        "print(json.dumps(answer))\n",
        encoding="utf-8",
    )
    proc = _stub_run(copy, "--fixture", "defaults", "--no-known-gaps", "-v", level="L0+")
    if change == "equivalent":
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "defaults/pin/reads" in _case_lines(proc.stdout, "PASS")
    else:
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert _case_lines(proc.stdout, "FAIL") == {"defaults/pin/reads"}, proc.stdout
        assert "pin changed reads: ['defaults']" in proc.stdout


@pytest.mark.parametrize("script", ["run.py", "adapters/stub"])
def test_the_suite_imports_only_the_standard_library(script):
    tree = ast.parse((SUITE / script).read_text(encoding="utf-8"))
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{script} has a relative import"
            modules.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") in {
            "import_module",
            "__import__",
        }:
            pytest.fail(f"{script} imports dynamically")
    assert "pyrite" not in modules
    assert modules - sys.stdlib_module_names <= {"__future__"}, modules - sys.stdlib_module_names


def test_meta_lists_json_is_adr_0055s_lists():
    """3a.2 and 3a.3, written out by hand: the file is the one machine-readable copy."""
    assert json.loads((SUITE / "meta-lists.json").read_text()) == {
        "never_meta": [
            "id", "type", "title", "body", "links", "tags", "date", "status", "summary",
            "sources", "claims", "corrections", "aliases", "assignee", "assigned_at",
            "lifecycle", "_schema_version",
        ],
        "split_lists": {
            "sources": ["verified", "verified_date", "verified_by", "archive_url", "confidence"],
            "claims": ["outcome", "checked", "read", "found_by", "verified_by"],
        },
        # 3.2, rule 9: no mapping's sub-key may be declared under one of these (#3029).
        "reserved_sub_keys": ["source_key", "restore", "moved"],
        # 3a.1: what `meta_fields: defaults` expands to, core's (a plugin adds its own).
        "defaults": {
            "every_type": ["created_at", "updated_at", "reviews", "qa_assessments"],
            "types": {"task": ["status_change_log", "agent_context", "evidence", "checkpoints"]},
            "writer_names": ["checkpoints", "reviews", "qa_assessments"],
            "sub_keys": {},
        },
    }  # fmt: skip


# --------------------------------------------------------------------------
# Red cases: a wrong manifest or a wrong answer fails the run (acceptance 3, 6)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "declaration",
    [
        "status",
        "sources[].url",
        "metadata.status",
        "sources[0].verified",
        "claims.outcome",
        "links[].relation",
        "provenance.moved",
    ],
)
def test_a_manifest_that_accepts_what_the_contract_refuses_fails_and_no_gap_excuses_it(
    tmp_path, declaration
):
    copy = _suite_copy(tmp_path)
    _edit_json(
        copy / "expected" / "typed" / "declarations.json",
        lambda d: d["declarations"].append(
            {"scope": "types.source_note", "declaration": declaration, "expected": "accepted"}
        ),
    )
    gaps = tmp_path / "gaps.txt"
    gaps.write_text("typed/manifest  #2593\n")
    proc = _stub_run(copy, "--known-gaps", str(gaps))
    assert proc.returncode == 1, proc.stdout
    assert _case_lines(proc.stdout, "FAIL") == {"typed/manifest"}, proc.stdout
    assert declaration in proc.stdout


def test_a_declaration_the_manifest_refuses_passes_when_refused_and_fails_when_accepted(tmp_path):
    copy = _suite_copy(tmp_path)
    _edit_json(
        copy / "expected" / "typed" / "declarations.json",
        lambda d: d["declarations"].append(
            {
                "scope": "types.source_note",
                "declaration": "status",
                "expected": {"refused": "never_meta"},
            }
        ),
    )
    honest = _stub_run(copy, "--no-known-gaps")
    assert honest.returncode == 0, honest.stdout
    accepting = _stub_run(copy, "--no-known-gaps", env_extra={"STUB_ACCEPT_ALL": "1"})
    assert accepting.returncode == 1
    assert _case_lines(accepting.stdout, "FAIL") == {"typed/declarations:types.source_note:status"}


def test_a_tool_whose_defaults_expand_to_other_fields_fails_each_type_it_expands(tmp_path):
    """3a.1: `meta_fields: defaults` expands to meta-lists.json's list, per type.
    A tool that adds a field (an interop test found one adding `revision_log`
    and every split sub-key) fails `<fixture>/defaults:<type>`, and only those."""
    copy = _suite_copy(tmp_path)
    honest = _stub_run(copy, "--no-known-gaps")
    assert honest.returncode == 0, honest.stdout
    wider = _stub_run(
        copy, "--no-known-gaps", env_extra={"STUB_EXPAND_EXTRA": "revision_log,claims[].read"}
    )
    assert wider.returncode == 1
    assert _case_lines(wider.stdout, "FAIL") == {
        "defaults/defaults:person",
        "defaults/defaults:task",
    }
    assert "revision_log" in wider.stdout


def test_a_tool_whose_defaults_expand_to_less_fails_and_names_the_missing_writer(tmp_path):
    """The other direction: a tool that drops `reviews` (a writer name) and
    `created_at` fails each type, and the message names the writer name apart."""
    copy = _suite_copy(tmp_path)
    narrower = _stub_run(
        copy, "--no-known-gaps", env_extra={"STUB_EXPAND_DROP": "reviews,created_at"}
    )
    assert narrower.returncode == 1
    assert _case_lines(narrower.stdout, "FAIL") == {
        "defaults/defaults:person",
        "defaults/defaults:task",
    }
    assert "missing ['created_at', 'reviews']" in narrower.stdout
    assert "writer names missing: ['reviews']" in narrower.stdout


def test_a_tool_that_reports_no_defaults_fails_each_type_with_the_no_list_message(tmp_path):
    """The likely first state of another engine: the answer has no `defaults`."""
    copy = _suite_copy(tmp_path)
    silent = _stub_run(copy, "--no-known-gaps", env_extra={"STUB_OMIT_DEFAULTS": "1"})
    assert silent.returncode == 1
    assert _case_lines(silent.stdout, "FAIL") == {
        "defaults/defaults:person",
        "defaults/defaults:task",
    }
    assert "the answer has no `defaults` list for this type" in silent.stdout


def test_the_runner_refuses_a_lists_file_with_a_bad_defaults_block(tmp_path):
    """`sub_keys` must be present and empty, `writer_names` a list the lists carry."""
    runner = _load_runner()
    good = json.loads((SUITE / "meta-lists.json").read_text(encoding="utf-8"))

    def load(mutate):
        data = json.loads(json.dumps(good))
        mutate(data["defaults"])
        path = tmp_path / "meta-lists.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return runner.load_defaults(path)

    assert load(lambda d: None)["writer_names"] == ["checkpoints", "qa_assessments", "reviews"]
    with pytest.raises(ValueError, match="sub_keys is missing"):
        load(lambda d: d.pop("sub_keys"))
    with pytest.raises(ValueError, match="sub_keys must be empty"):
        load(lambda d: d.update(sub_keys={"claims": ["read"]}))
    with pytest.raises(ValueError, match="sub_keys must be an object"):
        load(lambda d: d.update(sub_keys=[]))
    with pytest.raises(ValueError, match="writer_names is missing"):
        load(lambda d: d.pop("writer_names"))
    with pytest.raises(ValueError, match="writer_names name a field no default list has"):
        load(lambda d: d.update(writer_names=["checkpoints", "nowhere"]))


def test_the_runner_expands_defaults_from_the_lists_file():
    """Checks the runner's union and sort only: the list itself is pinned to the
    models by the drift tests in test_meta_fields_defaults.py, which this
    hand-written expectation would not catch if both drifted together."""
    runner = _load_runner()
    defaults = runner.load_defaults(SUITE / "meta-lists.json")
    assert runner.expand_defaults(defaults, "person") == [
        "created_at",
        "qa_assessments",
        "reviews",
        "updated_at",
    ]
    assert runner.expand_defaults(defaults, "task") == [
        "agent_context",
        "checkpoints",
        "created_at",
        "evidence",
        "qa_assessments",
        "reviews",
        "status_change_log",
        "updated_at",
    ]


@pytest.mark.parametrize(
    ("field", "edit", "case"),
    [
        ("id", lambda e: e.__setitem__("id", "river-survey-2"), "typed/notes/river-survey.md:id"),
        (
            "type",
            lambda e: e.__setitem__("type", "source-note"),
            "typed/notes/river-survey.md:type",
        ),
        (
            "key",
            lambda e: e["frontmatter"].__setitem__("rating", 3.0),
            "typed/notes/river-survey.md:frontmatter",
        ),
        (
            "body",
            lambda e: e.__setitem__("body_sha256", "0" * 64),
            "typed/notes/river-survey.md:body",
        ),
    ],
)
def test_an_expected_file_edited_to_a_wrong_answer_fails_the_run(tmp_path, field, edit, case):
    """The stub answers from an untouched copy, as a correct reader would."""
    copy = _suite_copy(tmp_path)
    truth = tmp_path / "truth"
    shutil.copytree(SUITE / "expected", truth)

    def wrong(data):
        edit(next(e for e in data["entries"] if e["path"] == "notes/river-survey.md"))

    _edit_json(copy / "expected" / "typed" / "read.json", wrong)
    proc = _stub_run(copy, "--no-known-gaps", env_extra={"STUB_MANIFESTS": str(truth)})
    assert proc.returncode == 1, proc.stdout
    assert _case_lines(proc.stdout, "FAIL") == {case}, proc.stdout


def test_a_known_gap_that_passes_fails_the_run_so_the_list_shrinks(tmp_path):
    copy = _suite_copy(tmp_path)
    gaps = tmp_path / "gaps.txt"
    gaps.write_text("typed/notes/river-survey.md:id  #2593\nhand-written/no-such.md:id  #2593\n")
    proc = _stub_run(copy, "--known-gaps", str(gaps))
    assert proc.returncode == 1
    assert _case_lines(proc.stdout, "FAIL") == {
        "typed/notes/river-survey.md:id",
        "hand-written/no-such.md:id",
    }


def test_deleting_kb_meta_is_graded_as_its_own_case(tmp_path):
    """An adapter whose reading changes when .kb/meta/ is gone fails `<fixture>/meta-deleted`."""
    copy = _suite_copy(tmp_path)
    shim = tmp_path / "meta_sensitive_adapter.py"
    shim.write_text(
        "import json, os, subprocess, sys\n"
        "from pathlib import Path\n"
        f"out = subprocess.run([sys.executable, '-I', '-S', {str(copy / 'adapters' / 'stub')!r}, *sys.argv[1:]],"
        " capture_output=True, text=True, check=True).stdout\n"
        "answer = json.loads(out)\n"
        "if sys.argv[1] == 'read' and not (Path(sys.argv[2]) / '.kb' / 'meta').exists():\n"
        "    answer['frontmatter'] = dict(answer['frontmatter'], meta_was_here=False)\n"
        "print(json.dumps(answer))\n"
    )
    env = {"PATH": os.environ.get("PATH", "")}
    proc = _run(
        [sys.executable, "-I", "-S", str(copy / "run.py"), "--adapter", f"{sys.executable} -I -S {shim}",
         "--level", "L0", "--no-known-gaps", "--fixture", "typed"],
        cwd=tmp_path, env=env,
    )  # fmt: skip
    assert proc.returncode == 1
    assert _case_lines(proc.stdout, "FAIL") == {"typed/meta-deleted"}, proc.stdout


def test_no_known_gaps_line_excuses_meta_deleted(tmp_path):
    """Decision 1's invariant is never a known gap, like `<fixture>/manifest` (nit 4)."""
    copy = _suite_copy(tmp_path)
    shim = tmp_path / "meta_sensitive_adapter.py"
    shim.write_text(
        "import json, subprocess, sys\n"
        "from pathlib import Path\n"
        f"out = subprocess.run([sys.executable, '-I', '-S', {str(copy / 'adapters' / 'stub')!r}, *sys.argv[1:]],"
        " capture_output=True, text=True, check=True).stdout\n"
        "answer = json.loads(out)\n"
        "if sys.argv[1] == 'read' and not (Path(sys.argv[2]) / '.kb' / 'meta').exists():\n"
        "    answer['frontmatter'] = dict(answer['frontmatter'], meta_was_here=False)\n"
        "print(json.dumps(answer))\n"
    )
    gaps = tmp_path / "gaps.txt"
    gaps.write_text("typed/meta-deleted  #2593\n")
    proc = _run(
        [sys.executable, "-I", "-S", str(copy / "run.py"), "--adapter", f"{sys.executable} -I -S {shim}",
         "--level", "L0", "--known-gaps", str(gaps), "--fixture", "typed"],
        cwd=tmp_path, env={"PATH": os.environ.get("PATH", "")},
    )  # fmt: skip
    assert proc.returncode == 1, proc.stdout
    assert _case_lines(proc.stdout, "FAIL") == {"typed/meta-deleted"}, proc.stdout
    assert not _case_lines(proc.stdout, "GAP"), proc.stdout


@pytest.mark.parametrize("name", [".DS_Store", ".notes.json", "._river.json"])
def test_a_dotfile_in_hash_is_not_graded(tmp_path, name):
    """Finder's `.DS_Store` and other dotfiles in `meta/hash/` are skipped (nit 5)."""
    copy = _suite_copy(tmp_path)
    (copy / "meta" / "hash" / name).write_bytes(b"\x00\x05Bud1 not a vector")
    proc = _stub_run(copy, "--no-known-gaps")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not any(name in line for line in proc.stdout.splitlines()), proc.stdout


def _meta_shim(tmp_path: Path, copy: Path, gap: str, leak: str) -> Path:
    """An adapter: the stub, with ``gap`` applied to one read always and ``leak`` while .kb/meta/ exists."""
    shim = tmp_path / "meta_leaking_adapter.py"
    shim.write_text(
        "import json, subprocess, sys\n"
        "from pathlib import Path\n"
        f"out = subprocess.run([sys.executable, '-I', '-S', {str(copy / 'adapters' / 'stub')!r}, *sys.argv[1:]],"
        " capture_output=True, text=True, check=True).stdout\n"
        "answer = json.loads(out)\n"
        "if sys.argv[1] == 'read' and sys.argv[3] == 'notes/river-survey.md':\n"
        f"    {gap}\n"
        "    if (Path(sys.argv[2]) / '.kb' / 'meta').exists():\n"
        f"        {leak}\n"
        "print(json.dumps(answer))\n"
    )
    return shim


@pytest.mark.parametrize(
    ("aspect", "gap", "leak"),
    [
        # The gap: an index time the file does not hold (#2402). The leak: a key
        # read from the ledger into the entry's fields (decision 1's invariant).
        ("frontmatter", "answer['frontmatter']['created_at'] = '2026-01-01T00:00:00Z'",
         "answer['frontmatter']['verified_by_ledger'] = True"),
        # The same gap; the leak: a value the ledger overwrites.
        ("frontmatter", "answer['frontmatter']['created_at'] = '2026-01-01T00:00:00Z'",
         "answer['frontmatter']['rating'] = 4"),
        ("body", "answer.pop('body_sha256'); answer['body'] = 'Trimmed another way.'",
         "answer['body'] = 'The ledger says otherwise.'"),
        ("links", "answer['links'] = [l for l in answer['links'] if l['via'] == 'links']",
         "answer['links'].append({'via': 'links', 'target': 'checker', 'kb': None, 'relation': 'checked_by'})"),
        ("type", "answer['type'] = 'note'", "answer['type'] = 'verified_note'"),
        ("id", "answer['id'] = 'notes/river-survey'", "answer['id'] = 'r-0001'"),
    ],
)  # fmt: skip
def test_an_answer_that_changes_only_while_kb_meta_exists_fails_even_when_its_aspect_is_a_known_gap(
    tmp_path, aspect, gap, leak
):
    """ADR-0055 8.2: the content answers with .kb/meta/ deleted EQUAL those with it.

    The aspect fails against the manifest in both passes, and the known-gaps
    file excuses that; it must not hide that the two passes answer differently.
    """
    copy = _suite_copy(tmp_path)
    shim = _meta_shim(tmp_path, copy, gap, leak)
    gaps = tmp_path / "gaps.txt"
    gaps.write_text(f"typed/notes/river-survey.md:{aspect}  #2402\n")
    proc = _run(
        [sys.executable, "-I", "-S", str(copy / "run.py"), "--adapter", f"{sys.executable} -I -S {shim}",
         "--level", "L0", "--known-gaps", str(gaps), "--fixture", "typed"],
        cwd=tmp_path, env={"PATH": os.environ.get("PATH", "")},
    )  # fmt: skip
    assert _case_lines(proc.stdout, "GAP") == {f"typed/notes/river-survey.md:{aspect}"}, proc.stdout
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _case_lines(proc.stdout, "FAIL") == {"typed/meta-deleted"}, proc.stdout
    assert f"notes/river-survey.md:{aspect}" in proc.stdout.split("FAIL typed/meta-deleted", 1)[1]


@pytest.mark.control(reason="a gap the same in both passes is the gap's business, not .kb/meta/'s")
def test_a_known_gap_that_answers_the_same_in_both_passes_leaves_meta_deleted_passing(tmp_path):
    copy = _suite_copy(tmp_path)
    shim = _meta_shim(
        tmp_path, copy, "answer['frontmatter']['created_at'] = '2026-01-01T00:00:00Z'", "pass"
    )
    gaps = tmp_path / "gaps.txt"
    gaps.write_text("typed/notes/river-survey.md:frontmatter  #2402\n")
    proc = _run(
        [sys.executable, "-I", "-S", str(copy / "run.py"), "--adapter", f"{sys.executable} -I -S {shim}",
         "--level", "L0", "--known-gaps", str(gaps), "--fixture", "typed"],
        cwd=tmp_path, env={"PATH": os.environ.get("PATH", "")},
    )  # fmt: skip
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_a_manifest_naming_a_non_entry_the_fixture_lacks_fails_manifest(tmp_path):
    copy = _suite_copy(tmp_path)
    _edit_json(
        copy / "expected" / "hand-written" / "read.json",
        lambda d: d["not_entries"].append("notes/no-such-file.md"),
    )
    gaps = tmp_path / "gaps.txt"
    gaps.write_text("hand-written/manifest  #2593\n")
    proc = _stub_run(copy, "--known-gaps", str(gaps))
    assert proc.returncode == 1, proc.stdout
    assert _case_lines(proc.stdout, "FAIL") == {"hand-written/manifest"}, proc.stdout
    assert "notes/no-such-file.md" in proc.stdout


def test_a_tool_that_lists_a_non_entry_fails_list_and_names_it_as_one(tmp_path):
    copy = _suite_copy(tmp_path)
    truth = tmp_path / "truth"
    shutil.copytree(SUITE / "expected", truth)
    # The stub lists what its manifest's entries say: give it README.md as an entry.
    _edit_json(
        truth / "hand-written" / "read.json",
        lambda d: d["entries"].append({**d["entries"][0], "path": "README.md"}),
    )
    proc = _stub_run(copy, "--no-known-gaps", env_extra={"STUB_MANIFESTS": str(truth)})
    assert proc.returncode == 1, proc.stdout
    assert _case_lines(proc.stdout, "FAIL") == {"hand-written/list"}, proc.stdout
    assert "the manifest says are not entries: ['README.md']" in proc.stdout


@pytest.mark.parametrize(
    ("level", "message"),
    [
        ("L1", "is not in this suite yet (#2580)"),
        ("L4", "unknown level 'L4'"),
        ("l0", "unknown level 'l0'"),
    ],
)
def test_a_level_the_suite_does_not_run_is_a_usage_error(level, message):
    proc = _run(
        [sys.executable, str(RUN), "--adapter", "true", "--level", level], env=dict(os.environ)
    )
    assert proc.returncode == 2
    assert message in proc.stderr


# --------------------------------------------------------------------------
# The declaration check, case by case (ADR-0055 3a.2, 3a.3, 3a.5)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [
        ("sources[].verified", None),
        ("sources[].verified_date", None),
        ("sources[].archive_url", None),
        ("claims[].found_by", None),
        ("provenance.agent_confidence", None),  # not a never-meta field: the author decides
        ("agent_context", None),
        ("defaults", None),
        ("status", "never_meta"),
        ("body", "never_meta"),
        ("_schema_version", "never_meta"),
        ("sources", "never_meta"),
        ("sources[]", "never_meta"),
        ("metadata.status", "never_meta"),  # folded to its canonical key
        ("sources[].url", "not_on_split_list"),
        ("sources[].key_facts_confirmed", "not_on_split_list"),
        ("corrections[].why", "not_on_split_list"),
        ("corrections[].found_by", "not_on_split_list"),
        ("links[].relation", "not_on_split_list"),
        ("tags[]", "never_meta"),
        ("claims[].outcome.detail", "not_on_split_list"),
        ("sources[0].verified", "indexed_path"),
        ("claims.outcome", "needs_brackets"),
        ("sources[].verified!", "unparsable"),
        # A field name is any identifier, not only ASCII (the contract does not restrict it).
        ("provenance.confiança", None),
        ("título", None),
        # A list with no split list, never-meta or not (3a.3, #3021).
        ("évaluation[].note", "not_on_split_list"),
        ("steps[].done", "not_on_split_list"),
        ("metadata.steps[].done", "not_on_split_list"),
        ("steps[0].done", "indexed_path"),
        ("steps", None),
        ("sources[].vérifié", "not_on_split_list"),
        # A list below the top level is still a list; nothing deeper than
        # `field[].key` or `field.key` is a declaration (round 2 of #3022).
        ("review.steps[].done", "not_on_split_list"),
        ("metadata.review.steps[].done", "not_on_split_list"),
        ("steps[]", "not_a_declaration"),
        ("metadata.steps[]", "not_a_declaration"),
        ("review.steps[]", "not_a_declaration"),
        ("review.agent.note", "not_a_declaration"),
        # `metadata` is the bag of custom fields, not a field (one prefix folds).
        ("metadata.metadata.steps[].done", "not_a_declaration"),
        ("metadata.metadata.steps", "not_a_declaration"),
        ("metadata", "not_a_declaration"),
        ("metadata[].note", "not_a_declaration"),
        ("2nd_pass", "unparsable"),
    ],
)
def test_the_runner_refuses_declarations_as_adr_0055_does(declaration, expected):
    runner = _load_runner()
    never, splits = runner.load_meta_lists(SUITE / "meta-lists.json")
    assert runner.declaration_refusal(declaration, never, splits) == expected


def _lists_file(tmp_path, **split_lists):
    data = json.loads((SUITE / "meta-lists.json").read_text(encoding="utf-8"))
    data["split_lists"].update(split_lists)
    path = tmp_path / "meta-lists.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [
        ("findings[].note", None),
        ("metadata.findings[].note", None),
        ("findings", None),  # whole: its own rule (3a.2), split list or not
        ("findings[].text", "not_on_split_list"),
        ("findings[].note.detail", "not_on_split_list"),
        ("findings[0].note", "indexed_path"),
        ("findings.note", "needs_brackets"),
        ("findings[]", "not_a_declaration"),
        ("steps[].note", "not_on_split_list"),  # another list gains nothing
        ("sources[].verified", None),
        ("sources[].note", "not_on_split_list"),
    ],
)
def test_the_runner_takes_a_split_list_for_a_list_that_is_not_never_meta(
    tmp_path, declaration, expected
):
    """A plugin may define a split list for any list in its own types, never-meta
    or not (3a.3, the maintainer's decision on #3022), so the runner reads one."""
    runner = _load_runner()
    never, splits = runner.load_meta_lists(_lists_file(tmp_path, findings=["note"]))
    assert runner.declaration_refusal(declaration, never, splits) == expected


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [
        ("review.source_key", "reserved_sub_key"),
        ("review.restore", "reserved_sub_key"),
        ("review.moved", "reserved_sub_key"),
        ("metadata.review.moved", "reserved_sub_key"),
        ("review[0].moved", "indexed_path"),
        ("review[].moved", "not_on_split_list"),
        ("links.moved", "not_on_split_list"),
        ("claims.moved", "needs_brackets"),
        ("review.moved.by", "not_a_declaration"),
        ("review.Moved", None),  # letter case is not folded
        ("review.moved_by", None),
        ("moved", None),  # a whole field keeps its value in `data.value`
        ("review.agent", None),
    ],
)
def test_the_runner_refuses_a_reserved_name_as_a_mappings_sub_key(declaration, expected):
    """ADR-0055 3.2, rule 9 (#3029), from the one list in ``meta-lists.json``."""
    runner = _load_runner()
    path = SUITE / "meta-lists.json"
    never, splits = runner.load_meta_lists(path)
    reserved = runner.load_reserved_sub_keys(path)
    assert runner.declaration_refusal(declaration, never, splits, reserved) == expected


@pytest.mark.parametrize("keys", ["moved", [1], None])
def test_the_runner_refuses_a_malformed_reserved_list(tmp_path, keys):
    data = json.loads((SUITE / "meta-lists.json").read_text(encoding="utf-8"))
    path = tmp_path / "meta-lists.json"
    path.write_text(json.dumps({**data, "reserved_sub_keys": keys}), encoding="utf-8")
    with pytest.raises(ValueError, match="reserved_sub_keys must be a list of strings"):
        _load_runner().load_reserved_sub_keys(path)


@pytest.mark.parametrize("keys", ["note", [1], None])
def test_the_runner_still_refuses_a_malformed_split_list(tmp_path, keys):
    with pytest.raises(ValueError, match="split_lists.findings must be a list of strings"):
        _load_runner().load_meta_lists(_lists_file(tmp_path, findings=keys))


def test_every_fixture_has_both_manifests_and_every_manifest_a_fixture():
    fixtures = {p.name for p in (SUITE / "fixtures").iterdir() if p.is_dir()}
    expected = {p.name for p in (SUITE / "expected").iterdir() if p.is_dir()}
    assert fixtures == expected == {"defaults", "hand-written", "typed"}
    for name in fixtures:
        files = {"read.json", "declarations.json"}
        if name == "hand-written":
            files.add("pin")
        assert {p.name for p in (SUITE / "expected" / name).iterdir()} == files


# --------------------------------------------------------------------------
# hash/ vectors: the YAML side against a YAML 1.2 reader (ADR-0055 3.2, 8.7)
# --------------------------------------------------------------------------

HASH_DIR = SUITE / "meta" / "hash"
# ADR-0055 3a.2 and 3a.3, by hand (test_meta_lists_json_is_adr_0055s_lists pins the file to them).
_SPLIT_LISTS = {
    "sources": ["verified", "verified_date", "verified_by", "archive_url", "confidence"],
    "claims": ["outcome", "checked", "read", "found_by", "verified_by"],
}
_NEVER_META = [
    "id", "type", "title", "body", "links", "tags", "date", "status", "summary", "sources",
    "claims", "corrections", "aliases", "assignee", "assigned_at", "lifecycle", "_schema_version",
]  # fmt: skip
# Every vector, by name, so a missing file fails its own test rather than vanishing.
VECTORS = (
    "anchors-expanded",
    "bool-on-is-a-string",
    "bool-true",
    "bool-yes-is-a-string",
    "claim-item-bare",
    "claim-item-value-edited",
    "claim-item-with-split-keys",
    "date",
    "date-quoted",
    "datetime-offset",
    "datetime-utc-no-fraction",
    "datetime-without-offset",
    "entry-content",
    "entry-content-body-changed",
    "entry-content-check-recorded",
    "entry-content-status-changed",
    "float-exponent",
    "float-fraction",
    "float-huge",
    "float-inf",
    "float-large-integral",
    "float-nan",
    "float-negative-inf",
    "float-negative-zero",
    "float-one",
    "float-small",
    "float-tiny",
    "int-2-pow-53",
    "int-hex",
    "int-leading-zero",
    "int-max-safe",
    "int-octal",
    "key-boolean",
    "key-duplicate",
    "key-integer",
    "key-null",
    "key-order-utf16",
    "null-empty",
    "null-tilde",
    "source-item-bare",
    "source-item-declared",
    "source-item-other-passage",
    "source-item-with-split-keys",
    "string-escapes",
)
_NOT_IN_ENTRY_HASH = {"status", "assignee", "assigned_at", "lifecycle", "_schema_version"}


class UnhashableError(Exception):
    pass


def _to_json(value):
    """ADR-0055 3.2's mapping from a YAML 1.2 core-schema value to JSON."""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int):
        if abs(value) > 2**53 - 1:
            raise UnhashableError("integer_out_of_range")
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise UnhashableError("non_finite")
        return int(value) if value.is_integer() else value
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            raise UnhashableError("datetime_without_offset")
        text = value.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%f").rstrip("0").rstrip(".")
        return text + "Z"
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, list):
        return [_to_json(v) for v in value]
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise UnhashableError("non_string_key")
        return {k: _to_json(v) for k, v in value.items()}
    raise TypeError(type(value))


def _checked_value(vector):
    inp = vector["input"]
    if "entry" in inp:
        _, fm, body = inp["entry"].split("---\n", 2)
        fields = YAML(typ="safe").load(fm)
        kept = {}
        for key, value in fields.items():
            if key in _NEVER_META and key not in _NOT_IN_ENTRY_HASH:
                if key in _SPLIT_LISTS and isinstance(value, list):
                    value = [
                        {k: v for k, v in item.items() if k not in _SPLIT_LISTS[key]}
                        for item in value
                    ]
                kept[key] = value
        return {"body": body.strip(), "fields": _to_json(kept)}
    try:
        loaded = YAML(typ="safe").load(inp["yaml"])
    except DuplicateKeyError as exc:  # the YAML 1.2 reader refuses it before any mapping exists
        raise UnhashableError("duplicate_key") from exc
    value = _to_json(loaded["value"])
    if "item_of" in inp:
        value = {k: v for k, v in value.items() if k not in _SPLIT_LISTS[inp["item_of"]]}
    return value


def _same_json(a, b) -> bool:
    """Equal as JSON values: a number is a number (1000 and 1e3 are one), true is not 1."""
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same_json(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same_json(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


@pytest.mark.parametrize("name", VECTORS)
def test_each_hash_vector_reads_from_yaml_1_2_as_its_json_says(name):
    vector = json.loads((HASH_DIR / f"{name}.json").read_text(encoding="utf-8"))
    expected = vector["expected"]
    if "refuse" in expected:
        with pytest.raises(UnhashableError) as raised:
            _checked_value(vector)
        assert str(raised.value) == expected["refuse"]
    else:
        assert _same_json(_checked_value(vector), expected["json"])


def test_the_hash_vectors_cover_every_case_adr_0055_names():
    names = {p.stem for p in HASH_DIR.glob("*.json")}
    assert names == set(VECTORS), "a vector file was added or removed: list it in VECTORS"
    assert {
        "int-leading-zero", "int-octal", "int-hex", "float-exponent", "float-one", "float-negative-zero",
        "bool-yes-is-a-string", "null-tilde", "date", "datetime-offset", "date-quoted", "key-order-utf16",
        "string-escapes", "int-2-pow-53", "float-inf", "float-nan", "datetime-without-offset", "key-integer",
        "key-boolean", "key-null", "key-duplicate", "source-item-with-split-keys", "source-item-declared", "entry-content-status-changed",
        "entry-content-body-changed",
    } <= names  # fmt: skip


@pytest.mark.parametrize(
    ("value", "jcs"),
    [
        (1e-7, "1e-7"),
        (1e21, "1e+21"),
        (1e20, "100000000000000000000"),
        (0.000001, "0.000001"),
        (123.456, "123.456"),
        (-0.5, "-0.5"),
        (5e-324, "5e-324"),
        (1.7976931348623157e308, "1.7976931348623157e+308"),
        ({"b": [True, None], "a": "\u2028"}, '{"a":"\u2028","b":[true,null]}'),
    ],
)
def test_the_runners_jcs_writes_ecmascript_forms(value, jcs):
    """Values from RFC 8785's appendix and ECMAScript Number::toString, written by hand."""
    assert _load_runner().jcs(value) == jcs


def _set(path: list, value):
    def edit(data):
        for key in path[:-1]:
            data = data[key]
        data[path[-1]] = value

    return edit


def test_the_typed_fixtures_ledger_records_hash_what_their_target_names():
    """3.2: a `field:<name>` record's value_hash is the field's value, split keys left out."""
    fixture = SUITE / "fixtures" / "typed"
    _, fm, _ = (fixture / "notes" / "river-survey.md").read_text(encoding="utf-8").split("---\n", 2)
    fields = YAML(typ="safe").load(fm)
    records = [
        json.loads(line)
        for line in (fixture / ".kb" / "meta" / "river-survey.jsonl").read_text().splitlines()
    ]
    about_fields = [r for r in records if r["target"].startswith("field:")]
    assert about_fields, "the fixture has no field record, so this test proves nothing"
    for record in about_fields:
        name = record["target"].removeprefix("field:")
        value = _to_json(fields[name])
        if name in _SPLIT_LISTS:
            value = [
                {k: v for k, v in item.items() if k not in _SPLIT_LISTS[name]} for item in value
            ]
        # ASCII strings and no numbers: json.dumps with sorted keys is the JCS form here.
        canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        assert record["value_hash"] == "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
        assert "source_ref" not in record and "data" not in record, (
            "an item's key on a field record"
        )


@pytest.mark.parametrize(
    ("vector", "edit", "says"),
    [
        ("float-one", _set(["expected", "value_hash"], "sha256:" + "0" * 64), "value_hash is sha256:000"),
        ("float-one", _set(["expected", "jcs"], "1.0"), "JCS of expected.json is '1'"),
        ("key-order-utf16", _set(["expected", "jcs"], '{"\uff61":1,"\U0001f600":2}'), "JCS of expected.json"),
        ("float-one", _set(["expected", "json"], 2), "JCS of expected.json is '2'"),
        ("source-item-declared", _set(["same_hash_as"], "source-item-other-passage"), "value_hash differs from source-item-other-passage's"),
        ("entry-content-body-changed", _set(["differs_from"], "entry-content-body-changed"), "value_hash equals entry-content-body-changed's"),
        ("source-item-declared", _set(["same_hash_as"], "no-such-vector"), "names 'no-such-vector', which is not a vector"),
        ("float-nan", _set(["expected", "refuse"], 1), "expected.refuse must name a reason class"),
    ],
)  # fmt: skip
@pytest.mark.control(reason="round-1 cold read 4: the hash/ checks had no red test; this is it")
def test_a_wrong_hash_vector_fails_its_own_case_and_no_gap_excuses_it(tmp_path, vector, edit, says):
    copy = _suite_copy(tmp_path)
    _edit_json(copy / "meta" / "hash" / f"{vector}.json", edit)
    gaps = tmp_path / "gaps.txt"
    gaps.write_text(f"hash/{vector}  #2593\n")
    proc = _stub_run(copy, "--known-gaps", str(gaps))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _case_lines(proc.stdout, "FAIL") == {f"hash/{vector}"}, proc.stdout
    assert says in proc.stdout


# #2601's first shape for the vectors, one file of cases: not this suite's format.
_A_LIST_OF_CASES = {"about": "value_hash vectors", "cases": [{"yaml": "1", "canonical": "1"}]}


@pytest.mark.parametrize(
    ("name", "content", "case"),
    [
        ("vectors.json", json.dumps(_A_LIST_OF_CASES), "hash/vectors"),
        ("broken.json", "{not json", "hash/broken"),
        ("list.json", "[]", "hash/list"),
        ("no-expected.json", json.dumps({"description": "x", "input": {"yaml": "value: 1\n"}}), "hash/no-expected"),
        ("extra-key.json", json.dumps({"description": "x", "input": {"yaml": "value: 1\n"},
                                       "expected": {"json": 1, "jcs": "1", "value_hash": "sha256:" + "0" * 64},
                                       "canonical": "1"}), "hash/extra-key"),
        ("README.md", "# notes\n", "hash/README.md"),
    ],
)  # fmt: skip
def test_a_file_in_hash_that_is_not_a_vector_is_reported_not_a_crash(tmp_path, name, content, case):
    copy = _suite_copy(tmp_path)
    (copy / "meta" / "hash" / name).write_text(content, encoding="utf-8")
    proc = _stub_run(copy, "--no-known-gaps")
    assert "Traceback" not in proc.stderr, proc.stderr
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _case_lines(proc.stdout, "FAIL") == {case}, proc.stdout
    assert "not a vector" in proc.stdout


@pytest.mark.control(reason="the README's vector contract, shown to be enough to add a passing one")
def test_a_vector_written_as_the_readme_says_passes(tmp_path):
    """The README's contract for adding a vector is enough to add one."""
    copy = _suite_copy(tmp_path)
    vector = {
        "description": "A plain string.",
        "input": {"yaml": "value: river\n"},
        "expected": {
            "json": "river",
            "jcs": '"river"',
            # 3.2: sha256 over the JCS bytes, the 7 bytes "river" with its quotes.
            "value_hash": "sha256:" + hashlib.sha256(b'"river"').hexdigest(),
        },
    }
    (copy / "meta" / "hash" / "string-plain.json").write_text(json.dumps(vector), encoding="utf-8")
    proc = _stub_run(copy, "--no-known-gaps", "-v")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "hash/string-plain" in _case_lines(proc.stdout, "PASS")


# --------------------------------------------------------------------------
# Pyrite's adapter asks Pyrite (should-fix 3 of the round-1 cold read)
# --------------------------------------------------------------------------

_FAKE_PYRITE = """#!{python}
import json, sys
args = sys.argv[1:]
if args[:2] == ["kb", "schema"]:
    print(json.dumps({{"types": {{"source_note": {{"meta_fields": {declared!r}}}}}}}))
elif args[:2] == ["schema", "validate"]:
    print("<type:source_note>:")
    for line in {findings!r}:
        print("  " + line)
    print("3 files, 1 errors, 0 warnings")
    sys.exit(1 if any(l.startswith("x ") for l in {findings!r}) else 0)
"""


def _pyrite_adapter():
    from importlib.machinery import SourceFileLoader

    loader = SourceFileLoader("pyrite_adapter", str(SUITE / "adapters" / "pyrite"))
    spec = importlib.util.spec_from_loader("pyrite_adapter", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


_A_READ = {
    "id": "an-untitled-idea",
    "entry_type": "note",
    "title": "An untitled idea",
    "created_at": "2026-12-18T03:48:17.470130+00:00",
    "updated_at": "2026-12-18T03:48:17.470136+00:00",
    "verified_by_ledger": True,
    "kb_name": "conformance",
    "body": "x",
    "links": [],
}


def test_the_pyrite_adapter_answers_frontmatter_without_what_the_read_fills_in():
    """No default `type`, slug `id` or index time the file does not hold (ADAPTER.md)."""
    fields = _pyrite_adapter().frontmatter_of(_A_READ, {"title"})
    assert "created_at" not in fields and "updated_at" not in fields
    assert "id" not in fields and "type" not in fields
    assert fields["title"] == "An untitled idea"


# What `pyrite get --format json` returns on dev for `typed/notes/river-survey.md`
# (trimmed of nothing the adapter reads), with one key the file does not hold,
# `verified_by_ledger`, read from `.kb/meta/`. Pyrite's read rule (`split_derived`,
# #2402) shows such a key at the top level AND names it under `derived`, as it
# does `importance` and `sources` (round-3 delta cold read, blocking 2).
_RIVER_SURVEY_READ = {
    "id": "river-survey",
    "kb_name": "conformance",
    "entry_type": "source_note",
    "title": "River survey",
    "summary": "",
    "file_path": "/kb/notes/river-survey.md",
    "date": None,
    "importance": 5,
    "status": "draft",
    "lifecycle": "active",
    "metadata": {
        "status": "draft",
        "rating": 3,
        "claims": [
            {"id": "c1", "assertion": "The gauge read 7.", "value": 7, "outcome": "supported"}
        ],
    },
    "aliases": [],
    "created_at": "2026-12-18T05:01:20.493947+00:00",
    "updated_at": "2026-12-18T05:01:20.493954+00:00",
    "indexed_at": "2026-12-18T05:01:20.512745+00:00",
    "tags": ["river", "survey"],
    "sources": [{"id": 1, "entry_id": "river-survey", "title": "Field report", "verified": 1}],
    "links": [
        {
            "target_id": "ada-example",
            "target_kb": "conformance",
            "relation": "authored_by",
            "note": "",
        },
        {
            "target_id": "ada-example",
            "target_kb": "conformance",
            "relation": "wikilink",
            "note": "",
        },
    ],
    "content_hash": "a43eed3b",
    "derived": {
        "importance": 5,
        "lifecycle": "active",
        "sources": [{"id": 1, "entry_id": "river-survey", "title": "Field report", "verified": 1}],
    },
    "outlinks": [],
    "backlinks": [],
    "body": "The river rose in March, as [[ada-example]] recorded.\n",
}
_RIVER_SURVEY_FILE_KEYS = {
    "id",
    "type",
    "title",
    "status",
    "tags",
    "rating",
    "links",
    "sources",
    "claims",
}


def _with_a_ledger_key(read: dict) -> dict:
    leaked = json.loads(json.dumps(read))
    leaked["verified_by_ledger"] = True
    leaked["derived"]["verified_by_ledger"] = True
    return leaked


def test_the_pyrite_adapter_shows_a_key_read_only_from_the_ledger_in_pyrites_real_read_shape():
    """A key present only while `.kb/meta/` exists is in the answer, though `derived` names it.

    Without `.kb/meta/` the read lacks it, so `<fixture>/meta-deleted` sees the two
    answers differ (ADR-0055 decision 1).
    """
    adapter = _pyrite_adapter()
    given = adapter.frontmatter_of(_with_a_ledger_key(_RIVER_SURVEY_READ), _RIVER_SURVEY_FILE_KEYS)
    deleted = adapter.frontmatter_of(_RIVER_SURVEY_READ, _RIVER_SURVEY_FILE_KEYS)
    assert given["verified_by_ledger"] is True
    assert "verified_by_ledger" not in deleted
    assert given != deleted
    # `sources` is always under `derived` (FIELDS_SHOWN_AS_READ): it still shows,
    # so a ledger-driven change to it would too.
    assert given["sources"] == _RIVER_SURVEY_READ["sources"]


_LEAKING_PYRITE = """#!{python}
# The real `pyrite`, except that `get` adds a key read from `.kb/meta/` when the
# KB has one, in the shape dev's read rule gives it (top level and `derived`).
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
real = subprocess.run([{real!r}, *args], capture_output=True, text=True)
if args[:2] == ["kb", "add"]:
    Path("kb-path").write_text(args[2])
if args[:1] == ["get"] and real.returncode == 0:
    read = json.loads(real.stdout)
    if (Path(Path("kb-path").read_text()) / ".kb" / "meta").is_dir():
        read["verified_by_ledger"] = True
        read.setdefault("derived", {{}})["verified_by_ledger"] = True
    print(json.dumps(read))
else:
    sys.stdout.write(real.stdout)
sys.stderr.write(real.stderr)
sys.exit(real.returncode)
"""


def test_meta_deleted_fails_when_pyrite_reads_a_key_only_from_the_ledger(tmp_path):
    """Decision 1's invariant, run end to end: run.py -> Pyrite's adapter -> real `pyrite get`."""
    real = _pyrite_env()["PYRITE_CONFORMANCE_CLI"]
    cli = tmp_path / "bin" / "pyrite"
    cli.parent.mkdir()
    cli.write_text(_LEAKING_PYRITE.format(python=sys.executable, real=real))
    cli.chmod(0o755)
    env = {**_pyrite_env(), "PYRITE_CONFORMANCE_CLI": str(cli)}
    proc = _run(
        [
            sys.executable,
            str(RUN),
            "--adapter",
            f"{sys.executable} {SUITE / 'adapters' / 'pyrite'}",
            "--level",
            "L0",
            "--fixture",
            "typed",
        ],
        env=env,
    )
    assert "typed/meta-deleted" in _case_lines(proc.stdout, "FAIL"), proc.stdout + proc.stderr
    line = next(x for x in proc.stdout.splitlines() if x.startswith("FAIL typed/meta-deleted"))
    assert "verified_by_ledger" in line, line


def test_the_pyrite_adapter_reads_the_files_keys_with_pyrites_reader(tmp_path, monkeypatch):
    entry = tmp_path / "a.md"
    entry.write_text("---\ntitle: A\ncreated_at: 2026-01-02\nmetadata:\n  mood: calm\n---\nbody\n")
    monkeypatch.setenv("PYRITE_CONFORMANCE_CLI", _pyrite_env()["PYRITE_CONFORMANCE_CLI"])
    assert _pyrite_adapter().file_keys(tmp_path, "a.md") == {
        "title",
        "created_at",
        "metadata",
        "mood",
    }


def test_the_pyrite_adapter_answers_a_declaration_from_pyrites_own_check(tmp_path):
    """A declaration Pyrite's `schema validate` refuses is answered refused, not `accepted`.

    The fake CLI prints #2601's finding shape; this Pyrite has no such check,
    so the adapter must not answer for it.
    """
    declared = [
        "sources[].verified",
        "sources[].url",
        "metadata.status",
        "provenance.agent_confidence",
    ]
    findings = [
        "x [schema_meta_fields] Type 'source_note': meta_fields: `sources[].url`: `url` is not on "
        "the split list of `sources`; ignored",
        "x [schema_meta_fields] Type 'source_note': meta_fields: `status` is never meta; ignored",
        "! [schema_meta_fields] Type 'source_note': meta_fields: `provenance.agent_confidence` "
        "is read as a mapping key",
        "x [protocol_field_type] Type 'source_note': `sources[].verified` should be a bool",
    ]
    cli = tmp_path / "pyrite"
    cli.write_text(_FAKE_PYRITE.format(python=sys.executable, declared=declared, findings=findings))
    cli.chmod(0o755)
    kb = tmp_path / "kb"
    kb.mkdir()
    env = {
        **_pyrite_env(),
        "PYRITE_CONFORMANCE_CLI": str(cli),
        "CONFORMANCE_SCRATCH": str(tmp_path),
    }
    proc = _run(
        [sys.executable, str(SUITE / "adapters" / "pyrite"), "declarations", str(kb)], env=env
    )
    assert proc.returncode == 0, proc.stderr
    answers = {d["declaration"]: d["answer"] for d in json.loads(proc.stdout)["declarations"]}
    assert answers["sources[].verified"] == "accepted"  # another check's error is not this one's
    assert answers["provenance.agent_confidence"] == "accepted"  # a warning is not a refusal
    assert "not on the split list" in answers["sources[].url"]["refused"]
    assert "never meta" in answers["metadata.status"]["refused"]  # judged on the folded key


def _declarations_from(tmp_path, declared, findings):
    cli = tmp_path / "pyrite"
    cli.write_text(_FAKE_PYRITE.format(python=sys.executable, declared=declared, findings=findings))
    cli.chmod(0o755)
    kb = tmp_path / "kb"
    kb.mkdir()
    env = {
        **_pyrite_env(),
        "PYRITE_CONFORMANCE_CLI": str(cli),
        "CONFORMANCE_SCRATCH": str(tmp_path),
    }
    proc = _run(
        [sys.executable, str(SUITE / "adapters" / "pyrite"), "declarations", str(kb)], env=env
    )
    assert proc.returncode == 0, proc.stderr
    return {d["declaration"]: d["answer"] for d in json.loads(proc.stdout)["declarations"]}


def test_a_legal_declaration_named_in_another_ones_refusal_is_accepted(tmp_path):
    """#2601's real refusal of `sources[].url` lists the split keys, `confidence` among them.

    The text is #2601's (`pyrite/schema/meta_fields.py` `_parse` at 595a8211),
    as `schema validate` prints it; a whole-field `confidence` beside it is legal.
    """
    declared = ["confidence", "sources[].url", "sources[].verified"]
    findings = [
        "x [schema_meta_fields] Type 'source_note': meta_fields: `sources[].url` cannot be "
        "declared meta: `sources` is never meta, and only the keys on its split list may be: "
        "`verified`, `verified_date`, `verified_by`, `archive_url`, `confidence`; ignored",
    ]
    answers = _declarations_from(tmp_path, declared, findings)
    assert answers["confidence"] == "accepted"
    assert answers["sources[].verified"] == "accepted"
    assert "split list" in answers["sources[].url"]["refused"]


@pytest.mark.control(
    reason="the old match also answered this shape; pins it under the anchored one"
)
def test_an_unreadable_path_refuses_only_that_declaration(tmp_path):
    """#2601's other refusal shape names the path after its opening words."""
    declared = ["confidence", "claims[.outcome"]
    findings = [
        "x [schema_meta_fields] Type 'source_note': meta_fields: cannot read the path "
        "`claims[.outcome`; ignored",
    ]
    answers = _declarations_from(tmp_path, declared, findings)
    assert answers["confidence"] == "accepted"
    assert "cannot read" in answers["claims[.outcome"]["refused"]


# --------------------------------------------------------------------------
# The CI job (acceptance: format-conformance on every pull request)
# --------------------------------------------------------------------------


def _ci() -> dict:
    return YAML(typ="safe").load((ROOT / ".github" / "workflows" / "ci.yml").read_text())


def test_the_ci_job_runs_l0_for_pyrite_and_the_stub_on_every_pull_request():
    ci = _ci()
    job = ci["jobs"]["format-conformance"]
    assert "if" not in job, "format-conformance must not be path-filtered out of a pull request"
    runs = [str(s.get("run", "")) for s in job["steps"]]
    assert any(
        "conformance/run.py --adapter conformance/adapters/pyrite --level L0" in r for r in runs
    )
    stub = next(r for r in runs if "adapters/stub" in r)
    assert "-I -S conformance/run.py" in stub and "--level L0" in stub


def test_a_change_under_conformance_runs_the_backend_jobs():
    steps = _ci()["jobs"]["changes"]["steps"]
    filters = next(
        str(s["with"]["filters"]) for s in steps if "paths-filter" in str(s.get("uses", ""))
    )
    backend = filters.split("backend:", 1)[1].split("web:", 1)[0]
    assert "'conformance/**'" in backend


# --------------------------------------------------------------------------
# meta/filename/, parse/, rebuild/ (#2569; ADR-0055 3.2, 8.7)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "vector", "edit", "says"),
    [
        ("filename", "slash", _set(["expected", "name"], "notes%2fintro.jsonl"), "ledger name is 'notes%2Fintro.jsonl'"),
        ("filename", "id-181-bytes", _set(["expected", "name"], "a" * 181 + ".jsonl"), "ledger name is"),
        ("filename", "decode-lowercase-escape-refused", _set(["expected"], {"id": "notes/intro"}), "reads as {'refuse'"),
        ("filename", "case-only-pair", _set(["expected", "same_ledger"], False), "same_ledger is True"),
        ("rebuild", "no-ledger", _set(["expected", "extra"], 1), "not a vector"),
        ("parse", "blank-lines", _set(["input", "lines"], []), "not a vector"),
    ],
)  # fmt: skip
def test_a_wrong_meta_vector_fails_its_own_case_and_no_gap_excuses_it(
    tmp_path, kind, vector, edit, says
):
    copy = _suite_copy(tmp_path)
    _edit_json(copy / "meta" / kind / f"{vector}.json", edit)
    gaps = tmp_path / "gaps.txt"
    gaps.write_text(f"{kind}/{vector}  #2569\n")
    proc = _stub_run(copy, "--known-gaps", str(gaps))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _case_lines(proc.stdout, "FAIL") == {f"{kind}/{vector}"}, proc.stdout
    assert says in proc.stdout


@pytest.mark.parametrize("kind", ["filename", "parse", "rebuild"])
def test_every_meta_vector_passes_the_runner(kind):
    runner = _load_runner()
    directory = SUITE / "meta" / kind
    results = (
        runner.check_filename_vectors(directory)
        if kind == "filename"
        else runner.check_tool_vectors(directory, kind)
    )
    assert results and all(problem is None for _, problem in results), results


# --------------------------------------------------------------------------
# Declared meta read from `.kb/meta/` (#2569): the optional `meta` aspect
# --------------------------------------------------------------------------

_SECOND = "notes/second-survey.md"


def _edit_entry(copy: Path, path: str, edit) -> None:
    def apply(data):
        edit(next(e for e in data["entries"] if e["path"] == path))

    _edit_json(copy / "expected" / "typed" / "read.json", apply)


@pytest.mark.parametrize(
    ("key", "case"),
    [
        ("meta", f"typed/{_SECOND}:meta"),
        ("meta_deleted", f"typed/meta-deleted/{_SECOND}:meta"),
    ],
)
def test_a_wrong_meta_answer_fails_its_own_case(tmp_path, key, case):
    """The stub answers from an untouched copy; the runner grades the edited one."""
    copy = _suite_copy(tmp_path)
    truth = tmp_path / "truth"
    shutil.copytree(SUITE / "expected", truth)
    _edit_entry(copy, _SECOND, lambda e: e[key].__setitem__("orphaned", ["s-9999"]))
    proc = _stub_run(copy, "--no-known-gaps", env_extra={"STUB_MANIFESTS": str(truth)})
    assert proc.returncode == 1, proc.stdout
    assert _case_lines(proc.stdout, "FAIL") == {case}, proc.stdout


def test_a_tool_that_reads_no_meta_fails_only_the_meta_cases(tmp_path):
    """An adapter that answers no `meta` fails `:meta` in both passes and nothing
    else: `meta` is never part of the answer-to-answer `meta-deleted` compare."""
    copy = _suite_copy(tmp_path)
    shim = tmp_path / "no_meta_adapter.py"
    shim.write_text(
        "import json, subprocess, sys\n"
        f"out = subprocess.run([sys.executable, '-I', '-S', {str(copy / 'adapters' / 'stub')!r}, *sys.argv[1:]],"
        " capture_output=True, text=True, check=True).stdout\n"
        "answer = json.loads(out)\n"
        "answer.pop('meta', None)\n"
        "print(json.dumps(answer))\n"
    )
    proc = _run(
        [sys.executable, "-I", "-S", str(copy / "run.py"), "--adapter", f"{sys.executable} -I -S {shim}",
         "--level", "L0", "--no-known-gaps", "--fixture", "typed"],
        cwd=tmp_path, env={"PATH": os.environ.get("PATH", "")},
    )  # fmt: skip
    assert proc.returncode == 1
    assert _case_lines(proc.stdout, "FAIL") == {
        "typed/notes/river-survey.md:meta",
        f"typed/{_SECOND}:meta",
        "typed/meta-deleted/notes/river-survey.md:meta",
        f"typed/meta-deleted/{_SECOND}:meta",
    }, proc.stdout


def test_meta_lists_compare_as_sets_and_fields_exactly():
    run = _load_runner()
    want = {"fields": {"sources": [{"verified": True}, {}]}, "unknown": ["a", "b"],
            "current": [], "history": [], "stale": [], "orphaned": [], "duplicates": [],
            "both": []}  # fmt: skip
    assert run.compare_meta(want, {**want, "unknown": ["b", "a"]}) is None
    assert run.compare_meta(want, {**want, "fields": {"sources": [{}, {"verified": True}]}})
    assert run.compare_meta(want, {**want, "unknown": ["a"]})
    assert run.compare_meta(want, None)


def test_the_typed_fixtures_item_records_hash_the_item_they_key():
    """3.2: a record keyed to a list item (`source_ref`) hashes that item, its split
    keys left out; the orphaned one keys a URL no source in the file has."""
    fixture = SUITE / "fixtures" / "typed"
    _, fm, _ = (
        (fixture / "notes" / "second-survey.md").read_text(encoding="utf-8").split("---\n", 2)
    )
    sources = YAML(typ="safe").load(fm)["sources"]
    by_url = {s.get("url"): s for s in sources}
    records = [
        json.loads(line)
        for line in (fixture / ".kb" / "meta" / "second-survey.jsonl").read_text().splitlines()
    ]
    assert [r["source_ref"] in by_url for r in records] == [True, False]
    item = {
        k: v
        for k, v in by_url[records[0]["source_ref"]].items()
        if k not in _SPLIT_LISTS["sources"]
    }
    canonical = json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert records[0]["value_hash"] == "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def test_the_pyrite_adapter_answers_kb_meta_as_meta_never_as_frontmatter():
    kb_meta = {
        "ledger": {"name": "second-survey.jsonl", "read": True},
        "fields": {"sources": [{"verified": True}, {}]},
        "unknown": ["sources[1].verified"],
        "records": [
            {"id": "r-1", "status": "current"},
            {"id": "r-2", "status": "history"},
        ],
        "stale": [{"id": "r-3"}],
        "orphaned": [{"id": "r-4"}],
        # Pyrite's real shape: groups of record ids, never records (#2651).
        "duplicates": [{"field": "sources", "key": "https://example.org/a", "records": ["r-5"]}],
        "both": ["sources[0].verified"],
        "skipped": [],
    }
    adapter = _pyrite_adapter()
    assert "kb_meta" not in adapter.frontmatter_of(
        {**_RIVER_SURVEY_READ, "kb_meta": kb_meta}, _RIVER_SURVEY_FILE_KEYS
    )
    assert adapter.meta_of(kb_meta) == {
        "fields": {"sources": [{"verified": True}, {}]},
        "unknown": ["sources[1].verified"],
        "current": ["r-1"],
        "history": ["r-2"],
        "stale": ["r-3"],
        "orphaned": ["r-4"],
        "duplicates": ["r-5"],
        "both": ["sources[0].verified"],
    }


# --------------------------------------------------------------------------
# Duplicate meta records in the adapter (#2651), rebuild/ graded by value (#2652)
# --------------------------------------------------------------------------


def test_the_pyrite_adapter_reports_duplicate_meta_records_as_a_flat_list_of_ids():
    """Pyrite's `kb_meta.duplicates` is groups `{field, key, records: [id, ...]}`;
    ADAPTER.md's `duplicates` is record ids, like `stale` (#2651)."""
    kb_meta = {
        "fields": {},
        "unknown": ["sources[0].verified", "sources[1].verified"],
        "records": [],
        "stale": [],
        "orphaned": [],
        "both": [],
        "duplicates": [
            {"field": "sources", "key": "https://example.org/a", "records": ["r-1", "r-3"]},
            {"field": "claims", "key": "c1", "records": ["r-2"]},
        ],
    }
    assert _pyrite_adapter().meta_of(kb_meta)["duplicates"] == ["r-1", "r-3", "r-2"]


def _rebuild_vector_stub_run(tmp_path: Path, name: str, edit):
    """The stub answers from untouched vectors; the runner's copy of one is edited."""
    copy = _suite_copy(tmp_path)
    truth = tmp_path / "truth"
    shutil.copytree(SUITE / "meta" / "rebuild", truth)
    _edit_json(copy / "meta" / "rebuild" / f"{name}.json", edit)
    return _stub_run(copy, "--no-known-gaps", env_extra={"STUB_VECTORS": str(truth)})


@pytest.mark.parametrize(
    ("name", "edit"),
    [
        ("stale-and-current", lambda v: v["expected"].__setitem__("stale", [])),
        ("stale-and-current", lambda v: v["expected"]["fields"]["claims"][0].update(outcome="refuted")),
        ("orphaned-key", lambda v: v["expected"].__setitem__("orphaned", ["r-9"])),
        ("anchored-records-are-history", lambda v: v["expected"].__setitem__("history", [])),
        ("duplicates-attach-to-neither", lambda v: v["expected"].__setitem__("duplicates", [])),
        ("file-null-wins", lambda v: v["expected"].__setitem__("both", [])),
    ],
)  # fmt: skip
def test_a_rebuild_vector_is_graded_by_its_values_not_only_its_shape(tmp_path, name, edit):
    proc = _rebuild_vector_stub_run(tmp_path, name, edit)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _case_lines(proc.stdout, "FAIL") == {f"rebuild/{name}:meta"}, proc.stdout


def test_a_rebuild_vector_a_tool_has_a_known_gap_on_is_a_gap_not_a_failure(tmp_path):
    copy = _suite_copy(tmp_path)
    truth = tmp_path / "truth"
    shutil.copytree(SUITE / "meta" / "rebuild", truth)
    _edit_json(
        copy / "meta" / "rebuild" / "orphaned-key.json",
        lambda v: v["expected"].__setitem__("orphaned", ["r-9"]),
    )
    gaps = tmp_path / "gaps.txt"
    gaps.write_text("rebuild/orphaned-key:meta  #2652\n")
    proc = _stub_run(copy, "--known-gaps", str(gaps), env_extra={"STUB_VECTORS": str(truth)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _case_lines(proc.stdout, "GAP") == {"rebuild/orphaned-key:meta"}, proc.stdout
