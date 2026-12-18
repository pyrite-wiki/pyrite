"""Tests for scripts/check_ratchets_only_shrink.py (#1608, slice 1).

The property: a registered ratchet list only shrinks. Removing rows passes
(and two pull requests removing different rows never touch the same line);
adding a row fails unless a commit in BASE..HEAD carries the trailer
``Ratchet-raise: <list> <reason>``. Every case builds a throwaway git
repository in ``tmp_path``; the real repository is never touched.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_ratchets_only_shrink.py"
sys.path.insert(0, str(SCRIPT.parent))

import check_ratchets_only_shrink as crs  # noqa: E402

FILE = "ratchet.py"
NAME = "NOT_YET"
REG = [(FILE, NAME)]


class Repo:
    def __init__(self, path: Path):
        self.path = path
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=self.path,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout.strip()

    def write(self, text: str, path: str = FILE) -> None:
        (self.path / path).write_text(text)

    def commit(self, message: str = "change") -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def run(self, base: str, head: str = "HEAD", registry=REG) -> int:
        return crs.check_range(base, head, registry=registry, cwd=self.path)


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


def literal(rows, form="set", annotated=False, name=NAME):
    body = ", ".join(repr(r) for r in rows)
    if form == "set":
        value = "{" + body + "}" if rows else "set()"
    elif form == "list":
        value = "[" + body + "]"
    elif form == "tuple":
        value = "(" + body + ("," if len(rows) == 1 else "") + ")"
    elif form == "dict":
        value = "{" + ", ".join(f"{r!r}: 'why'" for r in rows) + "}"
    else:
        raise AssertionError(form)
    ann = ": object" if annotated else ""
    return f"{name}{ann} = {value}\n"


def two_commits(repo, before, after, message="change"):
    repo.write(before)
    base = repo.commit("base")
    repo.write(after)
    repo.commit(message)
    return base


ROWS = [("a x", "limit"), ("b y", "limit"), ("c z", "offset")]


@pytest.mark.parametrize(
    "kept",
    [ROWS[:2], ROWS[1:], [ROWS[0]], []],
    ids=["one-removed", "one-removed-other", "several-removed", "all-removed"],
)
def test_removing_rows_passes(repo, kept):
    base = two_commits(repo, literal(ROWS), literal(kept))
    assert repo.run(base) == 0


def test_adding_a_row_without_trailer_fails_and_names_the_row_and_list(repo, capsys):
    base = two_commits(repo, literal(ROWS), literal(ROWS + [("d w", "limit")]))
    assert repo.run(base) == 1
    err = capsys.readouterr().err
    assert NAME in err and FILE in err
    assert "('d w', 'limit')" in err
    assert "Ratchet-raise: NOT_YET <reason>" in err


def test_each_added_row_is_printed_on_its_own_line(repo, capsys):
    base = two_commits(repo, literal(ROWS), literal(ROWS + [("d w", "limit"), ("e v", "limit")]))
    assert repo.run(base) == 1
    lines = capsys.readouterr().err.splitlines()
    assert sum("('d w', 'limit')" in ln for ln in lines) == 1
    assert sum("('e v', 'limit')" in ln for ln in lines) == 1
    assert not any("('d w', 'limit')" in ln and "('e v', 'limit')" in ln for ln in lines)


GROWN = ROWS + [("d w", "limit")]


def test_trailer_on_the_adding_commit_passes(repo):
    base = two_commits(
        repo,
        literal(ROWS),
        literal(GROWN),
        "change\n\nwhy\n\nRatchet-raise: NOT_YET a new command ships unbounded for now",
    )
    assert repo.run(base) == 0


def test_trailer_on_a_different_commit_of_the_range_passes(repo):
    repo.write(literal(ROWS))
    base = repo.commit("base")
    repo.write(literal(GROWN))
    repo.commit("adds the row")
    repo.commit("later\n\nbody\n\nRatchet-raise: NOT_YET the row is deliberate")
    assert repo.run(base) == 0


@pytest.mark.parametrize(
    "message",
    [
        "change\n\nbody\n\nRatchet-raise: OTHER_LIST a reason",
        "change\n\nbody\n\nRatchet-raise: NOT_YET",
        "change\n\nbody\n\nRatchet-raise: NOT_YET    ",
        "change\n\nRatchet-raise: NOT_YET a reason\n\nand then more prose after it",
        "change\n\nNote: Ratchet-raise: NOT_YET a reason, said in prose",
        "Ratchet-raise: NOT_YET a reason in the subject",
        "change",
    ],
    ids=[
        "other-list",
        "no-reason",
        "blank-reason",
        "not-the-final-paragraph",
        "inside-prose",
        "in-subject",
        "no-trailer",
    ],
)
def test_a_trailer_that_does_not_count_fails(repo, message):
    base = two_commits(repo, literal(ROWS), literal(GROWN), message)
    assert repo.run(base) == 1


def test_one_removed_and_a_different_one_added_fails(repo, capsys):
    swapped = [ROWS[0], ROWS[1], ("d w", "limit")]
    assert len(swapped) == len(ROWS)
    base = two_commits(repo, literal(ROWS), literal(swapped))
    assert repo.run(base) == 1
    assert "('d w', 'limit')" in capsys.readouterr().err


def test_reordering_and_comment_changes_pass(repo):
    before = "# first\n" + literal(ROWS)
    after = "# a different comment\n" + literal(list(reversed(ROWS))).replace(
        "{", "{\n    # note\n", 1
    )
    base = two_commits(repo, before, after)
    assert repo.run(base) == 0


@pytest.mark.parametrize("annotated", [False, True], ids=["plain", "annotated"])
@pytest.mark.parametrize("form", ["set", "list", "tuple", "dict"])
def test_every_container_form_is_read(repo, form, annotated):
    before = literal(ROWS, form, annotated)
    after = literal(GROWN, form, annotated)
    base = two_commits(repo, before, after)
    assert repo.run(base) == 1  # the added row was seen
    assert crs.read_rows(after, NAME) == set(GROWN)
    assert crs.read_rows(before, NAME) == set(ROWS)
    repo.write(literal(ROWS[:1], form, annotated))
    repo.commit("shrink")
    assert repo.run(base) == 0


def test_the_name_missing_at_head_fails_named(repo, capsys):
    base = two_commits(repo, literal(ROWS), literal(ROWS, name="RENAMED"))
    assert repo.run(base) == 1
    err = capsys.readouterr().err
    assert FILE in err and NAME in err


def test_the_file_missing_at_head_fails_named(repo, capsys):
    repo.write(literal(ROWS))
    base = repo.commit("base")
    repo.write("x = 1\n", "other.py")
    repo.git("rm", "-q", FILE)
    repo.commit("removes the file")
    assert repo.run(base) == 1
    err = capsys.readouterr().err
    assert FILE in err and NAME in err


def test_a_value_that_is_not_a_literal_fails_named(repo, capsys):
    base = two_commits(repo, literal(ROWS), "x = [1]\nNOT_YET = set(x)\n")
    assert repo.run(base) == 1
    err = capsys.readouterr().err
    assert FILE in err and NAME in err


def test_a_syntax_error_at_head_fails_named(repo, capsys):
    base = two_commits(repo, literal(ROWS), "NOT_YET = {\n")
    assert repo.run(base) == 1
    assert NAME in capsys.readouterr().err


def test_a_list_missing_at_base_needs_the_trailer(repo):
    repo.write("x = 1\n")
    base = repo.commit("base")
    repo.write(literal(ROWS))
    head = repo.commit("introduces the list")
    assert repo.run(base, head) == 1
    repo.commit("more\n\nbody\n\nRatchet-raise: NOT_YET a seeded list of existing rows")
    assert repo.run(base) == 0


def test_a_file_missing_at_base_counts_as_empty(repo):
    repo.write("x = 1\n", "other.py")
    base = repo.commit("base")
    repo.write(literal(ROWS))
    repo.commit("adds the file")
    assert repo.run(base) == 1


def test_a_merge_commit_that_brings_no_new_row_passes(repo):
    repo.write(literal(ROWS))
    base = repo.commit("base")
    repo.git("checkout", "-q", "-b", "topic")
    repo.write(literal(ROWS[1:]))
    repo.commit("topic removes a row")
    repo.git("checkout", "-q", "main")
    repo.write(literal(ROWS) + "# dev moved\n", "notes.py")
    repo.commit("dev moves on")
    repo.git("checkout", "-q", "topic")
    repo.git("merge", "-q", "--no-edit", "main")
    assert len(repo.git("rev-list", "--merges", f"{base}..HEAD").splitlines()) == 1
    assert repo.run(base) == 0


def test_an_unknown_revision_fails_with_gits_error(repo):
    repo.write(literal(ROWS))
    repo.commit("base")
    with pytest.raises(subprocess.CalledProcessError):
        repo.run("no-such-revision")


def test_the_trailer_must_name_the_list_exactly(repo):
    base = two_commits(
        repo, literal(ROWS), literal(GROWN), "c\n\nb\n\nRatchet-raise: NOT_YET_MORE a reason"
    )
    assert repo.run(base) == 1


# ---- the script itself --------------------------------------------------


def run_script(repo, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=repo.path,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_the_script_exits_2_on_usage_error(repo):
    for args in ([], ["--range"], ["--range", "a"], ["--bogus", "a", "b"]):
        r = run_script(repo, *args)
        assert r.returncode == 2, args


def test_the_script_with_the_real_registry_fails_when_its_files_are_missing(repo):
    """Run in a repository that has none of the registered files: each is named."""
    repo.write("x = 1\n", "other.py")
    base = repo.commit("base")
    repo.commit("empty")
    r = run_script(repo, "--range", base, "HEAD")
    assert r.returncode == 1
    for path, name in crs.REGISTRY:
        assert path in r.stderr and name in r.stderr


def test_the_script_with_an_unknown_revision_exits_non_zero(repo):
    repo.write("x = 1\n")
    repo.commit("base")
    r = run_script(repo, "--range", "nope", "HEAD")
    assert r.returncode not in (0, 2)
    assert "nope" in r.stderr


# ---- the registry -------------------------------------------------------


def test_every_registered_list_exists_in_the_working_tree_and_is_readable():
    root = SCRIPT.parent.parent
    assert crs.REGISTRY, "the registry is empty"
    for path, name in crs.REGISTRY:
        source = (root / path).read_text()
        if path in crs.TEXT_BASELINES:
            rows = crs.read_text_rows(source, crs.TEXT_BASELINES[path])
        else:
            # An empty list (a target of 0) is registered on purpose: growth from
            # zero is the case a ratchet exists to catch.
            rows = crs.read_rows(source, name)
        assert isinstance(rows, (set, dict)), f"{path}:{name}"


def test_no_two_registry_entries_share_a_path_and_name():
    assert len(set(crs.REGISTRY)) == len(crs.REGISTRY)


# ---- slice 2: every kind of list, text baselines, shared names ----------


def text(rows, header="# a baseline\n"):
    return header + "".join(f"{kind} {count} {path}\n" for kind, count, path in rows)


TEXT_FORMATS = {
    "base.txt": (re.compile(r"(?P<kind>\w+) (?P<count>\d+) (?P<path>\S+)"),),
}
TROWS = [("get_db", 2, "tests/a.py"), ("get_db", 1, "tests/b.py"), ("load_config", 3, "tests/c.py")]


def run_text(repo, base, head="HEAD", name="base.txt"):
    return crs.check_range(
        base, head, registry=[("base.txt", name)], cwd=repo.path, text_formats=TEXT_FORMATS
    )


def two_text(repo, before, after, message="change"):
    repo.write(before, "base.txt")
    base = repo.commit("base")
    repo.write(after, "base.txt")
    repo.commit(message)
    return base


def test_one_registry_holds_a_dict_a_set_a_list_a_tuple_and_a_text_baseline(repo):
    """Add a row to each kind: exit 1 without the trailer, 0 with it; remove one: 0."""
    forms = {"A_DICT": "dict", "A_SET": "set", "A_LIST": "list", "A_TUPLE": "tuple"}

    def files(rows, tcount):
        return {
            "lists.py": "".join(literal(rows, f, name=n) for n, f in forms.items()),
            "base.txt": text([("get_db", tcount, "tests/a.py")]),
        }

    registry = [("lists.py", n) for n in forms] + [("base.txt", "base.txt")]

    def run(base):
        return crs.check_range(
            base, "HEAD", registry=registry, cwd=repo.path, text_formats=TEXT_FORMATS
        )

    for rel, body in files(ROWS, 1).items():
        repo.write(body, rel)
    base = repo.commit("base")
    for rel, body in files(ROWS[:2], 1).items():
        repo.write(body, rel)
    repo.commit("remove a row from each")
    assert run(base) == 0
    for rel, body in files(GROWN, 1).items():
        repo.write(body, rel)
    repo.commit("add a row to each, and a text row")
    repo.write(text([("get_db", 1, "tests/a.py"), ("get_db", 1, "tests/new.py")]), "base.txt")
    repo.commit("a new text row")
    assert run(base) == 1
    trailers = "\n".join(f"Ratchet-raise: {n} a reason" for n in [*forms, "base.txt"])
    repo.commit(f"deliberate\n\nbody\n\n{trailers}")
    assert run(base) == 0


def test_removing_a_text_row_and_lowering_a_count_pass(repo):
    base = two_text(repo, text(TROWS), text([TROWS[0], ("load_config", 2, "tests/c.py")]))
    assert run_text(repo, base) == 0


def test_adding_a_text_row_fails_and_names_it(repo, capsys):
    base = two_text(repo, text(TROWS), text(TROWS + [("get_db", 1, "tests/new.py")]))
    assert run_text(repo, base) == 1
    err = capsys.readouterr().err
    assert "base.txt" in err and "tests/new.py" in err
    assert "Ratchet-raise: base.txt <reason>" in err


def test_raising_a_text_count_fails(repo, capsys):
    base = two_text(repo, text(TROWS), text([("get_db", 3, "tests/a.py"), *TROWS[1:]]))
    assert run_text(repo, base) == 1
    assert "tests/a.py" in capsys.readouterr().err


def test_a_trailer_passes_a_text_row(repo):
    base = two_text(
        repo,
        text(TROWS),
        text(TROWS + [("get_db", 1, "tests/new.py")]),
        "c\n\nb\n\nRatchet-raise: base.txt moves onto the world later",
    )
    assert run_text(repo, base) == 0


def test_text_comments_blank_lines_and_order_do_not_count(repo):
    after = text(list(reversed(TROWS)), header="# another comment\n\n") + "\n# tail\n"
    base = two_text(repo, text(TROWS), after)
    assert run_text(repo, base) == 0


def test_a_text_line_the_format_does_not_read_fails_named(repo, capsys):
    base = two_text(repo, text(TROWS), text(TROWS) + "this is not a row\n")
    assert run_text(repo, base) == 1
    err = capsys.readouterr().err
    assert "base.txt" in err and "this is not a row" in err


def test_a_text_line_the_format_does_not_read_at_base_counts_as_empty(repo):
    base = two_text(repo, "garbage\n", text(TROWS))
    assert run_text(repo, base) == 1


def test_a_text_baseline_missing_at_head_fails_named(repo, capsys):
    repo.write(text(TROWS), "base.txt")
    base = repo.commit("base")
    repo.git("rm", "-q", "base.txt")
    repo.commit("gone")
    assert run_text(repo, base) == 1
    assert "base.txt" in capsys.readouterr().err


def test_the_text_row_key_leaves_out_the_reason(repo):
    patterns = (re.compile(r"(?P<path>\S+) \| (?P<count>\d+) \|(?P<reason>.*)"),)
    rows = crs.read_text_rows("# c\ntests/a.py | 2 | because\n", patterns)
    assert rows == {("tests/a.py",): 2}


def test_an_empty_list_that_grows_needs_the_trailer(repo):
    base = two_commits(repo, "NOT_YET = {}\n", literal(ROWS[:1], "dict"))
    assert repo.run(base) == 1


@pytest.mark.parametrize("wrapper", ["frozenset", "set", "tuple", "list"])
def test_a_wrapped_literal_is_read(wrapper):
    src = (
        f"NOT_YET = {wrapper}({{'a', 'b'}})\n"
        if wrapper in ("frozenset", "set")
        else (f"NOT_YET = {wrapper}(['a', 'b'])\n")
    )
    assert crs.read_rows(src, "NOT_YET") == {"a", "b"}


@pytest.mark.parametrize(
    "src",
    [
        "NOT_YET = frozenset(x)\n",
        "NOT_YET = set(a, b)\n",
        "NOT_YET = frozenset(x for x in 'ab')\n",
        "NOT_YET = frozenset(['a'], key=1)\n",
        "NOT_YET = sorted(['a'])\n",
    ],
)
def test_a_wrapper_around_something_else_is_still_refused(src):
    with pytest.raises(crs.RatchetReadError):
        crs.read_rows(src, "NOT_YET")


TWO = [("a.py", "ALLOWLIST"), ("b.py", "ALLOWLIST")]


def two_lists(repo, a_rows, b_rows, message="change"):
    repo.write(literal(ROWS, name="ALLOWLIST"), "a.py")
    repo.write(literal(ROWS, name="ALLOWLIST"), "b.py")
    base = repo.commit("base")
    repo.write(literal(a_rows, name="ALLOWLIST"), "a.py")
    repo.write(literal(b_rows, name="ALLOWLIST"), "b.py")
    repo.commit(message)
    return base


def test_a_bare_trailer_for_a_name_two_files_share_is_refused(repo, capsys):
    base = two_lists(repo, GROWN, ROWS, "c\n\nb\n\nRatchet-raise: ALLOWLIST a reason")
    assert crs.check_range(base, "HEAD", registry=TWO, cwd=repo.path) == 1
    assert "Ratchet-raise: a.py:ALLOWLIST <reason>" in capsys.readouterr().err


def test_a_path_qualified_trailer_raises_only_that_file(repo):
    base = two_lists(repo, GROWN, ROWS, "c\n\nb\n\nRatchet-raise: a.py:ALLOWLIST a reason")
    assert crs.check_range(base, "HEAD", registry=TWO, cwd=repo.path) == 0
    base = two_lists(repo, GROWN, GROWN, "c\n\nb\n\nRatchet-raise: a.py:ALLOWLIST a reason")
    assert crs.check_range(base, "HEAD", registry=TWO, cwd=repo.path) == 1


def test_a_bare_trailer_still_works_for_a_unique_name(repo):
    base = two_commits(
        repo, literal(ROWS), literal(GROWN), "c\n\nb\n\nRatchet-raise: NOT_YET a reason"
    )
    assert repo.run(base) == 0


# ---- the real registry against the real files ---------------------------


def test_the_real_text_baselines_are_read_line_for_line():
    root = SCRIPT.parent.parent
    for path, patterns in crs.TEXT_BASELINES.items():
        body = (root / path).read_text()
        lines = [ln for ln in body.splitlines() if ln.strip() and not ln.startswith("#")]
        rows = crs.read_text_rows(body, patterns)
        assert len(rows) == len(lines), f"{path}: two lines share a key, or a line was dropped"
    wiring = crs.read_text_rows(
        (root / "tests/production_wiring_baseline.txt").read_text(),
        crs.TEXT_BASELINES["tests/production_wiring_baseline.txt"],
    )
    assert wiring[("get_db", "tests/test_ai_endpoints.py")] == 1
    shapes = crs.read_text_rows(
        (root / "tests/failure_shapes_baseline.txt").read_text(),
        crs.TEXT_BASELINES["tests/failure_shapes_baseline.txt"],
    )
    ftm = (
        "broad_except",
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/ftm.py",
        "import_ftm",
        "boundary-backstop",
    )
    assert shapes[ftm] == 1


def test_every_real_registry_entry_is_a_list_that_exists():
    root = SCRIPT.parent.parent
    for path, name in crs.REGISTRY:
        assert (root / path).is_file(), path
        if path not in crs.TEXT_BASELINES:
            assert re.search(rf"^{name}\b", (root / path).read_text(), re.M), (path, name)


def test_a_dict_is_read_by_its_keys_so_a_value_may_be_a_named_reason():
    src = "R = 'why'\nNOT_YET = {('a', 'x'): R, ('b', 'y'): f'{R}!', ('c', 'z'): (1, R)}\n"
    assert crs.read_rows(src, "NOT_YET") == {("a", "x"), ("b", "y"), ("c", "z")}


@pytest.mark.parametrize(
    "src",
    [
        "A = 'p'\nNOT_YET = {(A, 'x'): 'why'}\n",
        "A = 'p'\nNOT_YET = {f'{A}::x': 'why'}\n",
        "NOT_YET = {**OTHER, 'k': 'why'}\n",
    ],
    ids=["named-key", "fstring-key", "spread"],
)
def test_a_dict_key_that_is_not_a_literal_is_still_refused(src):
    with pytest.raises(crs.RatchetReadError):
        crs.read_rows(src, "NOT_YET")


def test_the_ci_step_runs_the_script_with_its_own_registry():
    """The workflow passes no registry, so every REGISTRY entry is covered."""
    ci = (SCRIPT.parent.parent / ".github" / "workflows" / "ci.yml").read_text()
    step = re.search(r"python scripts/check_ratchets_only_shrink\.py --range\s+(\S+) (\S+)", ci)
    assert step and step.groups() == ("HEAD^1", "HEAD"), "the CI range check is missing or changed"
    assert "pull_request" in ci[ci.rindex('name: "Check ratchet lists', 0, step.start()) :][:200]


# ---- a count stored in a dict value is an allowance too ------------------

COUNTED = {"a.py": 15, "b.py": 3}
PAIRS = "R = 'why'\nNOT_YET = {('x', 'f'): (4, R), ('y', 'g'): (2, 'why'), ('z', 'h'): 'text'}\n"


def counted(values, form="int"):
    if form == "int":
        return "NOT_YET = {" + ", ".join(f"{k!r}: {v}" for k, v in values.items()) + "}\n"
    return (
        "R = 'why'\nNOT_YET = {" + ", ".join(f"{k!r}: ({v}, R)" for k, v in values.items()) + "}\n"
    )


@pytest.mark.parametrize("form", ["int", "pair"])
def test_raising_a_count_in_a_dict_value_fails_and_names_the_row(repo, capsys, form):
    base = two_commits(repo, counted(COUNTED, form), counted({**COUNTED, "a.py": 99}, form))
    assert repo.run(base) == 1
    err = capsys.readouterr().err
    assert "'a.py'" in err and "99" in err and "15" in err
    assert "b.py" not in err


@pytest.mark.parametrize("form", ["int", "pair"])
def test_lowering_a_count_in_a_dict_value_passes(repo, form):
    base = two_commits(repo, counted(COUNTED, form), counted({**COUNTED, "a.py": 14}, form))
    assert repo.run(base) == 0


@pytest.mark.parametrize("form", ["int", "pair"])
def test_a_trailer_passes_a_raised_dict_count(repo, form):
    base = two_commits(
        repo,
        counted(COUNTED, form),
        counted({**COUNTED, "a.py": 16}, form),
        "c\n\nb\n\nRatchet-raise: NOT_YET one more call, reviewed",
    )
    assert repo.run(base) == 0


def test_a_raised_count_and_a_removed_row_in_one_change_fails(repo):
    base = two_commits(repo, counted(COUNTED), counted({"a.py": 16}))
    assert repo.run(base) == 1


def test_the_value_count_is_read_from_an_int_or_the_first_item_of_a_pair():
    counts = crs.read_counts(PAIRS, "NOT_YET")
    assert counts == {("x", "f"): 4, ("y", "g"): 2, ("z", "h"): 0}
    assert crs.read_counts(counted(COUNTED), "NOT_YET") == COUNTED


def test_a_bool_or_a_negative_or_a_float_is_no_count():
    src = "NOT_YET = {'a': True, 'b': 1.5, 'c': (False, 'x')}\n"
    assert crs.read_counts(src, "NOT_YET") == {"a": 0, "b": 0, "c": 0}


def test_the_real_dict_counts_are_read():
    root = SCRIPT.parent.parent
    layer = crs.read_counts((root / "tests/test_layer_boundaries.py").read_text(), "ALLOWLIST")
    assert layer[("pyrite/server/api.py::get_llm_service", "db.")] == 4
    names = crs.read_counts((root / "tests/test_kb_names_resolve_once.py").read_text(), "BASELINE")
    assert names["pyrite/services/qa_service.py"] == 15
