"""``pyrite kb meta move`` and ``inline`` parse an entry a fixed number of
times, however many values they convert (#3026).

Bytes and records are the other half of the property: a conversion that
parses once writes what one that parses per value writes.
"""

from __future__ import annotations

import json

import pytest
from ruamel.yaml import YAML

from pyrite.config import KBConfig
from pyrite.services import kb_meta_convert as convert
from pyrite.storage import file_operations as fo
from tests._world import build_world

KB_YAML = """name: kb
types:
  note:
    meta_fields:
      - review_note
      - claims[].outcome
      - claims[].found_by
      - provenance.agent_confidence
"""


def _entry(claims: int) -> str:
    items = "".join(
        f"  - id: c{i}\n    outcome: held\n    text: Claim {i}\n    found_by: ana\n"
        for i in range(claims)
    )
    return (
        "---\nid: e\ntype: note\ntitle: E\nreview_note: seen\nclaims:\n"
        f"{items}provenance:\n  by: ana\n  agent_confidence: 0.5\n---\nBody.\n"
    )


@pytest.fixture
def world_of(tmp_path):
    made = []

    def make(claims: int):
        kb = tmp_path / f"kb{claims}"
        kb.mkdir()
        (kb / "kb.yaml").write_text(KB_YAML)
        (kb / "e.md").write_text(_entry(claims))
        world = build_world(tmp_path / f"world{claims}", kbs=[KBConfig(name="kb", path=kb)])
        made.append(world)
        return world, kb

    yield make
    for world in made:
        world.close()


def _parses(monkeypatch, world, *args: str) -> tuple[int, dict]:
    """How many times ruamel parsed a document during one command."""
    count = 0
    with monkeypatch.context() as patch:
        for name in ("compose", "load"):
            real = getattr(YAML, name)

            def counted(self, *a, _real=real, **kw):
                nonlocal count
                count += 1
                return _real(self, *a, **kw)

            patch.setattr(YAML, name, counted)
        result = world.cli("kb", "meta", *args, "-k", "kb", "--no-commit", "--format", "json")
    assert result.exit_code == 0, result.output
    return count, json.loads(result.stdout)


@pytest.mark.parametrize("action", ["move", "inline"])
def test_the_number_of_parses_does_not_grow_with_the_values(world_of, monkeypatch, action):
    """The dry run plans everything the real run writes: 2 claims (6 values)
    and 40 claims (82 values) take the same number of parses."""
    counts = {}
    for claims in (2, 40):
        world, kb = world_of(claims)
        before = (kb / "e.md").read_text()
        if action == "inline":
            _parses(monkeypatch, world, "move")
            assert "outcome" not in (kb / "e.md").read_text()
        counts[claims], data = _parses(monkeypatch, world, action, "--dry-run")
        assert len(data["entries"][0]["fields"]) == 2 * claims + 2
        if action == "inline":
            _parses(monkeypatch, world, "inline")
            assert (kb / "e.md").read_text() == before
    assert counts[40] == counts[2]


CLAIM = "claims:\n  - id: c1\n    outcome: held\n    text: One\n"
NOTE = "review_note: 'seen'  # by hand\n"
NULL_KEYS = {
    "first": "null: x\n" + CLAIM + NOTE,
    "just_after_the_value": CLAIM + NOTE + "null: x\n",
    "after_the_value_and_not_last": NOTE + "null: x\n" + CLAIM,
}


@pytest.mark.parametrize("path", ["fast", "slow"])
@pytest.mark.parametrize("where", NULL_KEYS)
def test_a_null_key_is_not_taken_for_the_end_of_its_mapping(world_of, where, path):
    """A hint's ``before: None`` is "it was last", and also what a hint says
    of a value the null key followed. An anchor sends the entry the slow way."""
    world, kb = world_of(1)
    anchor = "other: &o 1\n" if path == "slow" else ""
    original = f"---\nid: e\ntype: note\ntitle: E\n{anchor}{NULL_KEYS[where]}---\nBody.\n"
    (kb / "e.md").write_text(original)
    for action in ("move", "inline"):
        result = world.cli("kb", "meta", action, "-k", "kb", "--no-commit", "--format", "json")
        assert result.exit_code == 0, result.output
        assert ("# by hand" in (kb / "e.md").read_text()) is (action == "inline")
    assert (kb / "e.md").read_text() == original
    fast = fo.unset_in_turn(original, [("title",)], convert._span(original)) is not None
    assert fast is (path == "fast")


def test_a_long_run_tells_its_progress_on_stderr_only(world_of, monkeypatch):
    """With no wait between lines, every step tells; stdout is still one JSON
    document. As shipped, a run this short tells nothing."""
    from pyrite.cli import kb_meta_commands

    world, _kb = world_of(2)
    args = ("kb", "meta", "move", "-k", "kb", "--no-commit", "--format", "json")
    quiet = world.cli(*args, "--dry-run")
    assert quiet.exit_code == 0 and "of 1 files" not in quiet.stderr
    monkeypatch.setattr(kb_meta_commands, "PROGRESS_SECONDS", 0.0)
    told = world.cli(*args)
    assert told.exit_code == 0, told.output
    assert json.loads(told.stdout)["entries"]
    assert [line for line in told.stderr.splitlines() if line.startswith("kb meta")] == [
        "kb meta move: read 0 of 1 files",
        "kb meta move: planned 0 of 1 files",
        "kb meta move: written 0 of 1 files",
    ]


# --- the same bytes and hints as one edit at a time ---------------------------
#
# One `apply` call and one `mapping_layout` read per value is the reference: it
# is what every conversion did before #3026, and still does for a file
# `unset_in_turn` does not answer for.

ITEMS = """claims:
  - outcome: held
    checked: true
    id: c1
    read: x
    text: One
    found_by: ana
  - id: c2
    outcome: open
"""
C = "claims"

#: name -> (frontmatter, the paths unset in turn, whether one parse answers)
REGIMES: dict[str, tuple[str, list[tuple], bool]] = {
    "one_sub_key": (ITEMS, [(C, 0, "read")], True),
    "every_sub_key_adjacent_first_and_last": (
        ITEMS,
        [(C, 0, k) for k in ("outcome", "checked", "read", "found_by")] + [(C, 1, "outcome")],
        True,
    ),
    "out_of_file_order": (
        ITEMS,
        [(C, 1, "outcome"), (C, 0, "checked"), (C, 0, "found_by"), (C, 0, "outcome")],
        True,
    ),
    "whole_fields_items_and_a_mapping": (
        "a: 1\n" + ITEMS + "p:\n  by: ana\n  s: 0.5\nz: |\n  text\n  more\nzz: 2\n",
        [("a",), (C, 0, "outcome"), (C, 1, "outcome"), ("p", "s"), ("z",)],
        True,
    ),
    "an_item_left_empty": (ITEMS, [(C, 1, "id"), (C, 1, "outcome")], False),
    "flow_style": ("claims: [{id: a, read: x}, {id: b, read: y}]\n", [(C, 0, "read")], False),
    "flow_style_over_lines": (
        "claims:\n  - {\n    id: a,\n    read: x,\n    text: y}\n",
        [(C, 0, "read")],
        False,
    ),
    "a_list_on_a_list_items_line": ("m:\n  - - a: 1\n      b: 2\n", [("m", 0, 0, "a")], False),
    "comments_and_blank_lines": (
        "a: 1  # why\n\n# about b\nb: 2\n\n  # deep\nc: 3\nd: 4\n",
        [("a",), ("b",), ("d",)],
        True,
    ),
    "a_comment_after_a_dash_line_pair": (
        "claims:\n  - outcome: held\n    # why\n    id: c1\n    read: x\n",
        [(C, 0, "outcome"), (C, 0, "read")],
        False,
    ),
    "a_block_scalar": ("a: |\n  x\nb: 1\n\nc: >-\n  y\nd: 2\n", [("b",), ("c",)], True),
    "a_block_scalar_that_would_take_the_comment": (
        "a: |\n  x\nb: 1\n  # b's\nc: 3\n",
        [("b",), ("a",)],
        False,
    ),
    "a_block_scalar_that_keeps_blank_lines": (
        "a: |+\n  x\nb: 1\n\nc: 3\n",
        [("b",), ("a",)],  # the first is refused; the text after both would pass
        False,
    ),
    "a_comment_lookalike_ends_the_value": (
        "p:\n  q:\n    r: |\n      x\n      # y\n  s: 1\n  t: 2\n",
        [("p", "q"), ("p", "s")],
        False,
    ),
    "an_anchor": ("a: &x 1\nb: *x\nc: 3\nd: 4\n", [("c",)], False),
    "an_anchor_in_a_field_unset": ("a: &x 1\nb: *x\nc: 3\n", [("c",), ("a",)], False),
    "non_ascii": ("é: ☃\nü:\n  ñ: ça\n  o: 日本\nz: ß\n", [("é",), ("ü", "ñ"), ("z",)], True),
    "keys_that_share_letters": ("s: 1\nstate: 2\nstatus: 3\nsta: 4\n", [("s",), ("state",)], True),
    "a_key_inside_a_value_and_then_the_value": (
        ITEMS + "# abcdefghij# # the last field\nz: 1\n",
        [(C, 0, "read"), (C,)],
        False,
    ),
    "a_key_that_is_not_a_string_after_it": ("a: 1\nb: 2\ntrue: 3\n", [("b",)], False),
    "an_explicit_key": ("a: 1\n? b\n: 2\nc: 3\n", [("b",)], False),
    "a_line_break_only_yaml_reads": ("a: 'x\x85y'\nb: 2\nc: 3\n", [("b",)], False),
    "a_lone_carriage_return": ("a: 'x\ry'\nb: 2\nc: 3\n", [("b",)], False),
    "a_key_the_file_lacks": (ITEMS, [(C, 0, "read"), (C, 0, "read")], False),
}


def _document(frontmatter: str, form: str) -> str:
    text = f"---\nid: e\n{frontmatter}---\nBody.\n\n---\nend\n"
    if form == "crlf":
        text = text.replace("\n", "\r\n")
    return "\ufeff" + text if form == "bom" else text


def _outcome(call):
    try:
        return call()
    except fo.OperationRefusedError as e:
        return type(e), e.reason


@pytest.mark.parametrize("form", ["lf", "crlf", "bom"])
@pytest.mark.parametrize("regime", REGIMES)
def test_unsets_at_once_give_the_text_and_hints_of_one_at_a_time(regime, form, monkeypatch):
    frontmatter, paths, answered = REGIMES[regime]
    text = _document(frontmatter, form)
    assert (fo.unset_in_turn(text, paths, convert._span(text)) is not None) is answered
    got = _outcome(lambda: convert._unset_each(text, paths))
    monkeypatch.setattr(fo, "unset_in_turn", lambda *_a: None)
    assert got == _outcome(lambda: convert._unset_each(text, paths))


@pytest.mark.parametrize("form", ["lf", "crlf", "bom"])
@pytest.mark.parametrize("regime", [r for r, (_f, _p, answered) in REGIMES.items() if answered])
def test_put_back_at_once_gives_the_text_back(regime, form):
    """The file's own bytes are the expected value; and with a hint or a value
    that is not the file's, what one at a time gives."""
    frontmatter, paths, _answered = REGIMES[regime]
    text = _document(frontmatter, form)
    less, hints = convert._unset_each(text, paths)
    data = convert.load_frontmatter(text)[0]
    puts = []
    for path, hint in zip(paths, hints, strict=True):
        value = data
        for seg in path:
            value = value[seg]
        puts.insert(0, (path[:-1], path[-1], value, hint))
    if None not in hints:
        assert convert._restore_in_turn(less, puts) == text
    assert convert._put_each_back(less, puts) == text


@pytest.mark.parametrize(
    "change",
    [
        {"value": "another"},
        {"hint": None},
        {"text": "    read: x\n    more: y\n"},
        {"text": "    'read': 'x'  # as edited\n"},
        {"text": "    read: [x\n"},
        {"text": "---\n"},
        {"text": "----\n"},
        {"text": "    # c\n    read: x\n"},
        {"before": "id"},
        {"before": None},
        {"before": "absent"},
        {"between": "  "},
        {"between": "xxxx"},
        {"between": "x" * 500},
    ],
    ids=str,
)
def test_a_hint_that_is_not_the_files_is_used_or_not_as_one_at_a_time(change, monkeypatch):
    text = _document(ITEMS, "lf")
    paths = [(C, 0, "outcome"), (C, 0, "read"), (C, 1, "outcome")]
    values = ["held", "x", "open"]
    less, hints = convert._unset_each(text, paths)
    puts = [(p[:-1], p[-1], v, h) for p, v, h in zip(paths, values, hints, strict=True)][::-1]
    parent, key, value, hint = puts[1]
    if "value" in change:
        value = change["value"]
    hint = {**hint, **change} if "hint" not in change else None
    puts[1] = (parent, key, value, hint)
    got = _outcome(lambda: convert._put_each_back(less, puts))
    monkeypatch.setattr(convert, "_restore_in_turn", lambda *_a: None)
    assert got == _outcome(lambda: convert._put_each_back(less, puts))


def test_a_hint_describes_the_text_after_the_removals_before_it():
    """By hand: `checked` is on the dash line once `outcome` has left it."""
    _text, hints = convert._unset_each(
        _document(ITEMS, "lf"), [(C, 0, "outcome"), (C, 0, "checked")]
    )
    assert hints == [
        {"text": "outcome: held\n    ", "before": "checked", "between": ""},
        {"text": "checked: true\n    ", "before": "id", "between": ""},
    ]


def test_a_step_misjudged_is_caught_by_the_check_of_the_last_text(monkeypatch):
    """The rule for the lines after a cut switched off: the comment becomes
    the block scalar's, and the values say so."""
    frontmatter, _paths, _answered = REGIMES["a_block_scalar_that_would_take_the_comment"]
    text = _document(frontmatter, "lf")
    monkeypatch.setattr(fo._Cutter, "_lines_after_are_nobodys", lambda *_a: True)
    assert fo.unset_in_turn(text, [("b",)], convert._span(text)) is None
