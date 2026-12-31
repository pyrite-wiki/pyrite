"""The conformance suite's operation levels, L2, Q, O3 and O4 (ADR-0061).

`conformance/run.py` asks a running engine through one contract. These tests run
it against Pyrite's native engine, and against engines broken on purpose, which
must fail: a suite that passes everything says nothing. What a vector expects is
in the vector; only the runner and the shape of the vectors are pinned here.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import textwrap
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SUITE = ROOT / "conformance"
RUN = SUITE / "run.py"
ENGINE = SUITE / "adapters" / "engine"
LEVELS = ("L2", "Q", "O3", "O4")


def _load(path: Path):
    spec = importlib.util.spec_from_file_location(f"conformance_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = _load(RUN)


def _run(adapter: str, out: Path, *extra: str, level: str = ",".join(LEVELS)):
    """The process, and each case's row of its ``--json`` result."""
    command = [sys.executable, "-I", "-S", str(RUN), "--adapter", adapter, "--level", level]
    proc = subprocess.run(
        [*command, "--json", str(out), *extra], capture_output=True, text=True, timeout=240
    )
    assert out.exists(), proc.stdout + proc.stderr
    rows = json.loads(out.read_text(encoding="utf-8"))["cases"]
    return proc, {row["case"]: row for row in rows}


def _native() -> str:
    return f"{sys.executable} {ENGINE} --engine native"


# --------------------------------------------------------------------------
# The native engine
# --------------------------------------------------------------------------


@pytest.mark.timeout(300)
def test_the_native_engine_answers_every_vector_or_the_gap_is_listed(tmp_path):
    proc, rows = _run(_native(), tmp_path / "native.json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    listed = runner.read_known_gaps(SUITE / "known-gaps" / "native.txt")
    assert {case for case, row in rows.items() if row["status"] != "PASS"} == set(listed)
    for level in LEVELS:
        assert f"{level}: " in proc.stdout
    # Every operation of the contract is a row of the matrix, and none has a gap.
    from pyrite.engine.contract import OPERATIONS

    matrix = {c.rpartition("/")[2]: r["status"] for c, r in rows.items() if "/matrix/" in c}
    assert matrix == dict.fromkeys(OPERATIONS, "PASS")


# --------------------------------------------------------------------------
# Engines broken on purpose
# --------------------------------------------------------------------------

#: An adapter that passes each line to the native engine and spoils something.
#: ``spoil(request, ask, kbs)`` returns the answer to give.
_BROKEN = """
import json, subprocess, sys
from pathlib import Path

if sys.argv[1] != "request":
    sys.exit(64)
kbs = Path(sys.argv[2])
real = subprocess.Popen(
    [sys.executable, {engine!r}, "--engine", "native", "request", str(kbs)],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
)

def ask(request):
    real.stdin.write(json.dumps(request) + "\\n")
    real.stdin.flush()
    return json.loads(real.stdout.readline())

{spoil}

for line in sys.stdin:
    print(json.dumps(spoil(json.loads(line), ask, kbs)), flush=True)
real.stdin.close()
real.wait()
"""


def _broken(tmp_path: Path, spoil: str) -> str:
    script = tmp_path / "broken.py"
    script.write_text(
        _BROKEN.format(engine=str(ENGINE), spoil=textwrap.dedent(spoil)), encoding="utf-8"
    )
    return f"{sys.executable} {script}"


OPERATOR = {"acting": None, "reach": "local", "grants": None}

BROKEN = {
    "another file gains a byte beside a good edit": (
        """
        def spoil(request, ask, kbs):
            answer = ask(request)
            if request["op"] == "entry.edit" and answer["ok"]:
                with (kbs / "notes" / "bystander.md").open("ab") as other:
                    other.write(b"\\n")
            return answer
        """,
        "L2/set-new-key-goes-last",
        "notes/bystander.md changed",
    ),
    "the edited file loses a space nobody asked about": (
        """
        def spoil(request, ask, kbs):
            answer = ask(request)
            if request["op"] == "entry.edit" and answer["ok"]:
                path = kbs / "notes" / answer["result"]["entry"]["path"]
                path.write_bytes(path.read_bytes().replace(b"  #", b" #"))
            return answer
        """,
        "L2/set-keeps-comments-and-order",
        "line 3 is",
    ),
    "a lock file stays in the KB": (
        """
        def spoil(request, ask, kbs):
            (kbs / "notes" / ".kb").mkdir(exist_ok=True)
            (kbs / "notes" / ".kb" / ".lock").touch()
            return ask(request)
        """,
        "L2/nothing-of-the-tools-own-is-left",
        "notes/.kb/.lock appeared",
    ),
    "a refusal is right in words and writes all the same": (
        """
        def spoil(request, ask, kbs):
            answer = ask(request)
            if answer.get("error_code") == "CONFLICT":
                with (kbs / "notes" / "stale-hash.md").open("ab") as entry:
                    entry.write(b"x")
            return answer
        """,
        "O3/stale-hash",
        "notes/stale-hash.md changed",
    ),
    "a span reads as the operator": (
        """
        def spoil(request, ask, kbs):
            if request["op"].startswith("index.") and "kb" not in request["params"]:
                request["caller"] = {"acting": None, "reach": "local", "grants": None}
            return ask(request)
        """,
        "O4/a-span-covers-what-may-be-read",
        "Covert",
    ),
    "an unreadable KB is refused in other words than a missing one": (
        """
        def spoil(request, ask, kbs):
            answer = ask(request)
            if answer.get("error_code") == "KB_NOT_FOUND" and request["params"]["kb"] == "hidden":
                answer["error"] += " (ask its owner)"
            return answer
        """,
        "O4/matrix/entry.get",
        "can tell an unreadable KB from a missing one",
    ),
    "a listing in an order nobody asked for": (
        """
        def spoil(request, ask, kbs):
            answer = ask(request)
            if "hits" in answer.get("result", {}):
                answer["result"]["hits"].reverse()
            return answer
        """,
        "Q/a-page-in-order",
        "$ordered",
    ),
    "a total as a JSON number": (
        """
        def spoil(request, ask, kbs):
            answer = ask(request)
            for group in answer.get("result", {}).get("groups", []):
                group["value"] = float(group["value"])
            return answer
        """,
        "Q/sums-are-exact-and-per-unit",
        "$decimal",
    ),
}


@pytest.mark.parametrize("name", BROKEN)
def test_a_broken_engine_fails(tmp_path, name):
    spoil, case, says = BROKEN[name]
    level = case.partition("/")[0]
    proc, rows = _run(
        _broken(tmp_path, spoil), tmp_path / "out.json", "--vector", case, level=level
    )
    assert proc.returncode == 1
    assert rows[case]["status"] == "FAIL"
    assert says in rows[case]["note"]
    assert f"{level}: 0 passed, 0 known gaps, 1 failed" in proc.stdout


def test_a_true_proxy_passes_what_the_broken_ones_fail(tmp_path):
    """The control of the controls: the proxy itself breaks nothing."""
    honest = _broken(tmp_path, "def spoil(request, ask, kbs):\n    return ask(request)\n")
    cases = sorted({case for _, case, _ in BROKEN.values()})
    chosen = [arg for case in cases for arg in ("--vector", case)]
    proc, rows = _run(honest, tmp_path / "out.json", *chosen)
    assert proc.returncode == 0, proc.stdout
    assert {case: row["status"] for case, row in rows.items()} == dict.fromkeys(cases, "PASS")


_SAYS_NO = {
    "the engine's own refusal": '{"ok": False, "exit": 1, "error": "not offered", '
    '"error_code": "ENGINE_UNSUPPORTED", "retryable": False}',
    "the adapter's word": '{"unsupported": "no such thing here"}',
}


@pytest.mark.parametrize("how", _SAYS_NO)
def test_not_supported_is_a_gap_and_never_a_pass(tmp_path, how):
    adapter = tmp_path / "says_no.py"
    adapter.write_text(
        "import json, sys\n"
        f"for line in sys.stdin:\n    print(json.dumps({_SAYS_NO[how]}), flush=True)\n"
    )
    proc, rows = _run(f"{sys.executable} {adapter}", tmp_path / "out.json", level="L2,Q")
    assert set(Counter(row["status"] for row in rows.values())) == {"UNSUP"}
    assert proc.returncode == 0
    assert "L2: 0 passed, 0 known gaps, 0 failed" in proc.stdout


def test_a_wrong_answer_after_an_unsupported_one_still_fails(tmp_path):
    half = """
    def spoil(request, ask, kbs):
        if request["op"] == "kb.list":
            return {"unsupported": "no list"}
        request["caller"] = {"acting": None, "reach": "local", "grants": None}
        return ask(request)
    """
    case = "O4/a-span-covers-what-may-be-read"
    _, rows = _run(_broken(tmp_path, half), tmp_path / "out.json", "--vector", case, level="O4")
    assert rows[case]["status"] == "FAIL"
    assert "Covert" in rows[case]["note"]


def test_not_supported_is_no_answer_to_a_caller_who_may_not_ask(tmp_path):
    adapter = tmp_path / "says_no.py"
    no = _SAYS_NO["the engine's own refusal"]
    adapter.write_text(
        f"import json, sys\nfor line in sys.stdin:\n    print(json.dumps({no}), flush=True)\n"
    )
    case = "O4/a-list-that-names-an-unreadable-kb"
    _, rows = _run(
        f"{sys.executable} {adapter}", tmp_path / "out.json", "--vector", case, level="O4"
    )
    assert rows[case]["status"] == "FAIL"


def test_an_engine_that_changes_an_entry_when_it_opens_the_kbs_fails(tmp_path):
    adapter = tmp_path / "opens.py"
    adapter.write_text(
        "import sys\nfrom pathlib import Path\n"
        "entry = Path(sys.argv[2]) / 'notes' / 'bystander.md'\n"
        "entry.write_bytes(entry.read_bytes() + b'x')\n"
        'for line in sys.stdin:\n    print(\'{"unsupported": "all"}\', flush=True)\n'
    )
    case = "O3/no-such-entry"
    _, rows = _run(
        f"{sys.executable} {adapter}", tmp_path / "out.json", "--vector", case, level="O3"
    )
    assert rows[case]["status"] == "FAIL"
    assert "notes/bystander.md changed" in rows[case]["note"]


def test_an_adapter_without_the_subcommand_supports_no_operation_level(tmp_path):
    stub = f"{sys.executable} {SUITE / 'adapters' / 'stub'}"
    proc, rows = _run(stub, tmp_path / "out.json")
    assert {row["status"] for row in rows.values()} == {"UNSUP"}, proc.stdout


def test_a_request_that_ends_the_engine_fails_its_own_case_only(tmp_path):
    dies = """
    def spoil(request, ask, kbs):
        if request["params"].get("id") == "bystander":
            sys.exit("boom")
        return ask(request)
    """
    cases = ["O3/params-are-an-object", "O3/stale-hash", "O3/unreadable-file"]
    chosen = [arg for case in cases for arg in ("--vector", case)]
    _, rows = _run(_broken(tmp_path, dies), tmp_path / "out.json", *chosen, level="O3")
    assert rows["O3/stale-hash"]["status"] == "PASS"
    assert rows["O3/unreadable-file"]["status"] == "FAIL"
    assert "boom" in rows["O3/unreadable-file"]["note"]


# --------------------------------------------------------------------------
# The vectors
# --------------------------------------------------------------------------


def _vector_files() -> list[Path]:
    return [p for level in LEVELS for p in sorted((SUITE / "operations" / level).iterdir())]


def test_every_vector_is_well_formed_small_and_says_why():
    vectors, bad = runner.load_vectors(SUITE / "operations", list(LEVELS))
    assert bad == []
    assert len({v.case for v in vectors}) == len(vectors)
    for path in _vector_files():
        why = json.loads(path.read_text(encoding="utf-8"))["why"]
        assert "\n" not in why and len(why) < 260, path.name
    used = {v.fixture for v in vectors}
    assert used == {p.name for p in (SUITE / "operations" / "fixtures").iterdir()}


def test_every_edit_operation_has_a_vector_with_the_whole_file_after_it():
    seen = set()
    for path in _vector_files():
        for step in json.loads(path.read_text(encoding="utf-8")).get("requests", []):
            if step.get("op") == "entry.edit" and any(
                isinstance(want, list) for want in step.get("after", {}).values()
            ):
                seen |= {edit["op"] for edit in step["params"]["ops"]}
    assert seen == {"set", "append", "remove", "unset", "body"}


def test_every_protocol_with_an_operator_has_a_query():
    text = "".join(p.read_text(encoding="utf-8") for p in (SUITE / "operations" / "Q").iterdir())
    for protocol in ("temporal", "quantifiable", "connective", "identifiable", "locatable"):
        assert f"{protocol}." in text
    for protocol in ("statusable", "assignable", "prioritizable"):
        assert f"{protocol}." in text


def test_the_new_scripts_need_only_the_standard_library(tmp_path):
    for script in (SUITE / "side_by_side.py", ENGINE):
        proc = subprocess.run(
            [sys.executable, "-I", "-S", str(script), "--help"],
            capture_output=True,
            text=True,
            cwd=tmp_path,
            timeout=30,
        )
        assert "usage" in proc.stdout + proc.stderr
        assert "Traceback" not in proc.stderr


# --------------------------------------------------------------------------
# The matcher
# --------------------------------------------------------------------------

DISK = {"notes/a.md": b"a"}
A_HASH = "ca978112ca1bbdcafac231b39a23dc4da786eff8147c4e72b9807785afee48bb"


@pytest.mark.parametrize(
    ("pattern", "got", "holds"),
    [
        ({"a": 1}, {"a": 1, "b": 2}, True),  # silent about other keys
        ({"a": 1}, {"b": 2}, False),
        ({"a": 1}, {"a": 1.0}, False),  # another kind of number
        ({"a": 1}, {"a": True}, False),
        ({"a": None}, {}, False),  # null is an answer, absence another
        ({"a": {"$absent": True}}, {"a": None}, False),
        ({"a": {"$absent": True}}, {}, True),
        ({"$exactly": {"a": 1}}, {"a": 1, "b": 2}, False),
        ({"$ordered": [1, 2]}, [1, 2], True),
        ({"$ordered": [1, 2]}, [2, 1], False),
        ({"$unordered": [1, 2]}, [2, 1], True),
        ({"$unordered": [1, 1]}, [1, 2], False),  # each item answers for one pattern
        ({"$unordered": [1]}, [1, 1], False),
        ({"$unordered": [{}, {"a": 1}]}, [{"a": 1}, {"b": 1}], True),  # found by matching
        ({"$contains": [1]}, [3, 1], True),
        ({"$unordered": ["x"], "$by": "id"}, [{"id": "x", "n": 1}], True),
        ({"$unordered": ["x"], "$by": "id"}, [{"id": "x"}, {"id": "y"}], False),
        ({"$decimal": "0.30"}, "0.3", True),
        ({"$decimal": "0.30"}, 0.3, False),
        ({"$decimal": "0.30"}, "0.30000000000000004", False),
        ({"$mentions": "kind"}, ["no kinds"], False),
        ({"$mentions": "kind"}, ["no `kind` here"], True),
        ({"$nonempty": True}, "", False),
        ({"$sha256_of": "notes/a.md"}, A_HASH, True),
        ({"$sha256_of": "notes/b.md"}, A_HASH, False),
        ({"$one_of": [1, {"a": 1}]}, {"a": 1, "b": 2}, True),
    ],
)
def test_a_pattern_holds_or_not(pattern, got, holds):
    assert (runner.mismatches(pattern, got, "", DISK) == []) is holds


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"expect": {"result": {"hits": [1]}}}, "a bare list"),
        ({"expect": {"result": {"$sorted": [1]}}}, "not one known operator"),
        ({"expect": {"refused": "CONFLICT"}}, "a refusal is"),
        ({"expect": {}}, "exactly one of"),
        ({"as": "nobody-we-know"}, "no caller"),
        ({"after": {"notes/a.md": ["a", 1]}}, "a whole file"),
        ({"alike": {"request": 0}}, "an earlier request"),
        ({"expects": {}}, "unknown keys"),
    ],
)
def test_a_vector_that_would_check_less_than_it_says_is_refused(change, says):
    step = {"op": "kb.list", "params": {}, "expect": {"result": {}}}
    vector = {"why": "w", "fixture": "writes", "requests": [step]}
    assert runner.operation_vector_problem(vector, {"operator": OPERATOR}) is None
    problem = runner.operation_vector_problem(
        {**vector, "requests": [{**step, **change}]}, {"operator": OPERATOR}
    )
    assert says in problem


# --------------------------------------------------------------------------
# Two results beside each other
# --------------------------------------------------------------------------


def _result(path: Path, tool: str, **statuses: str) -> str:
    cases = [
        {"case": f"Q/{name}", "level": "Q", "status": status, "note": f"{tool} says", "why": "w"}
        for name, status in statuses.items()
    ]
    path.write_text(json.dumps({"tool": tool, "adapter": [tool], "cases": cases}))
    return str(path)


def test_side_by_side_names_every_case_on_which_two_engines_differ(tmp_path, capsys):
    compare = _load(SUITE / "side_by_side.py").main
    one = _result(tmp_path / "1.json", "native", a="PASS", b="PASS", c="GAP", d="PASS")
    two = _result(tmp_path / "2.json", "fes", a="PASS", b="UNSUP", c="GAP")
    assert compare([one, two]) == 1
    out = capsys.readouterr().out
    assert "3/4 (1 GAP)" in out and "1/3 (1 GAP, 1 UNSUP)" in out
    assert "2 of 4 cases differ" in out
    assert [line.split() for line in out.splitlines() if line.startswith("Q/")][:2] == [
        ["Q/b", "PASS", "UNSUP"],
        ["Q/d", "PASS", "-"],
    ]
    assert "Q/c" not in out
    assert compare([one, one]) == 0
    assert compare([one, two, "--all"]) == 1
    assert "Q/c" in capsys.readouterr().out
    assert compare([one, str(tmp_path / "absent.json")]) == 2
