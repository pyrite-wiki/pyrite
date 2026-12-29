"""Operations on an entry file's text: ADR-0042 decisions 1, 2, 3 and 6.

``apply(text, ops, span)`` applies field operations (set, append, remove,
unset, replace the body, add a sub-key) to the file's own text and returns the
new text and a report. It is a pure function. It touches no file. The
update path calls it (``KBService._update`` → ``apply`` →
``entry_writer.publish_entry_text``), so does a create's text
(``repository.new_entry_text``, ``apply`` onto a skeleton), and so do rename,
``schema migrate`` and the extensions' migrations.

**The model: a value-level patch.** Pyrite patches a file the way git does,
but at the level of the values it knows the types of. The result of ``apply``
differs from its input only inside the *spans* of the values the operations
name. Every other byte is identical: comments, blank lines, other keys, the
delimiters, the BOM and the body.

**Who owns which bytes** (the span rule). For a value named by a set, an
append, a remove or an add-sub-key:

=====================================================  ==========================
bytes                                                  owner
=====================================================  ==========================
key, ``:`` and the indentation of the key line         the pair (unset only)
the separator after ``:`` and an inline value          the value
(scalar or flow), with the spaces/tabs after it
a comment after an inline value, or on a key line      the pair: kept by a set,
before a block value, or on a block scalar's header    removed by an unset
a block scalar's indicators and its content lines      the value
(a ``|+`` scalar's trailing blank lines are content)
a block collection's lines, from the end of its key    the value
line to its last content line, comments between its
items included
blank and comment-only lines after a value's last      outside every span
content line, before the next key or item
lines before the first key, after the last key         outside every span
delimiters, BOM; the body                              outside; the body is
                                                       ReplaceBody's
=====================================================  ==========================

An unset owns its pair's or item's own lines: from the start of the key (or
dash) line to the end of the last content line, comments on those lines
included. A pair that shares a list item's dash line (``- target: x``) also
owns the indentation of the next key's line when nothing but spaces lies
between them. Unsetting the only key of a mapping, or the only item of a list,
is a set of that collection to ``{}`` or ``[]``, so it owns that collection's
span. A new top-level key is written at the end of the frontmatter; a new
nested key at the end of its mapping's span.

**How an edit is made.** Each operation is a splice inside those spans.
Spans come from ruamel.yaml's composer, the YAML 1.2 parser that reads use
(amendment A4). Existing bytes are never re-emitted through a serializer. Only
the bytes of a new value are written, by the small emitter below. A new list
item copies its neighbour's indent and quoting; a replaced scalar keeps its
quote style; a trailing comment keeps its bytes, and its column when the new
value fits before it; new lines use the file's line ending. A string a YAML
1.1 reader would misread is quoted.

**The post-check (decision 2) runs after every operation.** It computes the
allowed spans *by its own rule* (``_named_spans``: a node's ``end_mark``
walked back over blank and comment-only lines), not with the code that made
the edit (``_end``, which recurses into the last child). It then checks that
the bytes outside those spans are identical, before against after, and that
the result parses to exactly the operation applied. A narrow edit that fails
is widened item-wise, rebuilding the named top-level value and copying each
unchanged item's bytes. If that fails too, the call raises
``OperationRefusedError``. The whole call is checked once more at the end,
through the reader's own split (``load_frontmatter``).

**Keys.** A path segment names the key whose loaded value it equals, the
segment read as a YAML scalar: ``"true"`` names ``true:`` (a bool) and
``"true":`` (a string); both in one mapping is refused as ambiguous. A new key
is always written as a string. ``_key_matches`` is the one rule; ``_walk``
(the nodes) and ``_lookup`` (the values) both use it.

**Where the frontmatter is** comes from the caller, as a ``FrontmatterSpan``.
This module has no frontmatter splitter: ``split_frontmatter``
(``pyrite.utils.frontmatter``, #744) supplies the span, and the final check
reads the result with ``load_frontmatter``.

**Limits, refused or restyled, each pinned by a test** (the ``test_limit_*``
tests in ``tests/test_file_operations.py``):

- A block scalar without keep chomping (``|``, ``|-``) set to a value with two
  or more trailing newlines is written double-quoted: switching it to ``|+``
  would make any blank lines after it content
  (``test_limit_keep_chomping_on_a_clip_scalar_is_written_double_quoted``).
- A folded (``>``) value with a line that starts with a space is written in
  literal (``|``) style
  (``test_limit_a_folded_value_with_an_indented_line_is_written_literal``); a
  block-scalar value with a control character is written double-quoted.
- A list item laid out as ``- - x`` (a list directly in a list item) is not
  edited in place. Refused
  (``test_limit_a_list_written_directly_in_a_list_item_is_refused``).
- A line inside a scalar that looks like a comment (``# x`` in a literal
  block scalar, or on a continuation line of a multi-line quoted scalar),
  when it is the last line of a collection, ends that collection's span early
  for the check: an insertion after it is refused, never wrongly accepted
  (``test_limit_a_comment_looking_last_line_refuses_an_insertion_after_it``).
- L3: operations on different top-level keys in one call are spliced against
  one parse, so newly emitted lines follow the file's indentation conventions
  as they were before the call; applied one call at a time, a later
  operation sees the conventions the earlier one left. The values are the
  same; the indentation of new lines may differ
  (``test_limit_a_batch_indents_new_lines_by_the_conventions_before_it``).
- L6 (cosmetic): unsetting the first pair on a dash line (``- target: x``)
  whose next line is a comment leaves ``-   # comment``: the comment line,
  indentation included, is outside the unset's span
  (``test_limit_unset_of_a_dash_line_pair_before_a_comment_leaves_the_dash_alone``).
- When a widen runs, the top-level value is rebuilt item-wise: every
  unchanged pair or item keeps its bytes, and so do the comment lines between
  them. Only a *changed* pair (a map) or item (a list) is written fresh, so
  the comments inside it go with it and its indentation can change
  (``test_the_widen_of_a_map_keeps_the_files_order_and_its_comments``,
  ``test_the_widen_of_a_nested_operation_rebuilds_its_top_level_value``). No
  natural input reached a widen in the #732 cold reads; it is a backstop.
- NaN (#749): ``.nan`` equals ``.nan`` here (``_scalar_eq``), as a key, a
  value or a list item, so a file holding one stays editable, an unchanged one
  is "unchanged", and one can be written (``.nan``). ruamel's NaN is never
  equal to itself; that is the loader's, not a property Pyrite relies on.
- Tagged keys (#749): a key with an explicit tag (``!foo a: 1``,
  ``!!str a: 1``, ``!!float 1: a``, ``!!binary aGk=: a``) anywhere in the
  frontmatter refuses every operation, ``ReplaceBody`` included, with the
  reason "tagged key ... Pyrite cannot model, so it edits nothing in this
  file". ruamel loads it as a ``TaggedScalar`` (or as a different type than
  the key reads plain), which no path names. Two checks, each per key node
  and judged by the document, never by the key alone (#972 round 2): the
  node's written tag against its plain reading (``_retyped_key_node``:
  ``!!float 1``), and what the document's own construction made of the node
  (``_tagged_scalar_key_node``: ``!!str x``, a ``TaggedScalar``; a plain
  ``=`` is the string ``'='`` to the document though it constructs alone as
  a ``TaggedScalar``; a plain ``2024-02-30`` key fails the whole document,
  which is "does not parse", not "tagged"). Every container a key can be
  written in is walked and has a case in ``_KEY_CONTAINERS``: a mapping
  (``CommentedMap``, ``!!omap``), a set (``CommentedSet``, an ``abc.Set``
  not a ``set``; its members are the keys), the ``(key, value)`` tuples of
  ``!!pairs``, a tagged collection, and any of them nested in lists or each
  other (each case is checked against ruamel's loader by
  ``test_every_key_container_case_loads_a_tagged_scalar_key``). The tagged
  check runs before the duplicate-key refusal, so ``!!str a: 1`` beside
  ``a: 2`` is refused as tagged. A tag inside the *value* of a ``!!set``
  member (``s: !!set {? a: {!!str k: 1}}``) is constructed (then discarded
  from the set) by ruamel, so the document's map shows it and it is refused
  too (a stated limit of the loaded-document walk until #972 round 1).
  Body-only writes on a file whose frontmatter Pyrite cannot model are
  refused too; allowing them is a separate change. ``frontmatter_refusal``
  is the one rule for these whole-file refusals; ``unmodellable_reason``
  reports the same reason at the same line for ``index health`` and
  ``qa validate`` (#760 (b)).
- Unicode normalisation (#749): no normalisation. A path segment or new
  sub-key that differs from an existing *key* only by NFC canonical
  equivalence (NFD against NFC) is refused (``_lookup``): ruamel keeps the
  file's spelling, and an added look-alike would sit beside it. Not caught:
  compatibility look-alikes (full-width, ligatures), case, other scripts
  (Cyrillic ``a``), zero-width characters, and any list *value* (a
  ``Remove``/``Append`` compares strings exactly). The file's own spelling,
  and a file holding both spellings, are edited exactly
  (``test_a_key_in_another_unicode_normalisation_is_refused_not_added_beside_it``).
- Unsetting a list's last item keeps the comment lines between its items.
  #749 reported otherwise; it did not reproduce on ~16000 generated layouts
  and is pinned
  (``test_unsetting_a_lists_last_item_keeps_the_comment_lines_between_its_items``).

Fixed in round 2, each with a test: a second operation on the same key in
one call (L1: each operation is checked against the text it applied to); a
value shared within one call, ``[d, d]`` (L2: ``_unshare``); a tagged value
anywhere (L4: ``_plain`` and ``values_equal`` compare it); a new key spelled
like a document marker (L5: quoted); a complex key (refused with a reason).

Trap, measured on ruamel 0.19.1 (#732): a node's ``end_mark`` is not where its
bytes end. A block sequence or mapping ends after the comment line that
follows it; a block scalar ends after the blank lines that follow it. An alias
composes to the *same node object* as its anchor, so its span is the anchor's
bytes. The anchor refusal covers aliases.
"""

from __future__ import annotations

import bisect
import functools
import math
import threading
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, cast

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from ..exceptions import (
    RefusedValueError,
    TextOrigin,
    ValidationError,
    outside_text,
    with_origin,
)
from ..utils.frontmatter import (
    Frontmatter,
    Malformed,
    Unsupported,
    Unterminated,
    describe,
    split_frontmatter,
)
from ..utils.yaml import _is_yaml11_ambiguous, check_yaml_limits

# --- the public surface -----------------------------------------------------


class OperationRefusedError(ValidationError):
    """The operation cannot be applied as asked, and nothing was changed.

    ``reason`` says why, in words a caller can show to a person: a Pyrite
    refusal (``VALIDATION_FAILED``), so every surface shows it.
    """

    def __init__(self, reason: str, op: Any = None):
        super().__init__(reason)
        self.reason = reason
        self.op = op


@dataclass(frozen=True)
class FrontmatterSpan:
    """Offsets into a file's text: ``start`` is the first character of the
    YAML (after the opening ``---`` line), ``end`` the first character of the
    closing ``---`` line, and ``body`` the first character after that line."""

    start: int
    end: int
    body: int


class TimestampText(str):
    """A YAML timestamp spelled as given (``2026-10-02T12:00:00Z``), to be
    written bare where it reads back as a timestamp, in the caller's or the
    file's own separator, zone form and fraction digits (#955, the review of
    P3a: a ``datetime`` value is written in the house spelling, which respelled
    a value the request did not ask to change). Where the scalar it replaces
    was quoted it stays quoted, as any string does."""

    __slots__ = ()


class QuotedText(str):
    """A string to be written quoted whatever the plain rule says: an id a
    YAML 1.1 reader takes for a boolean by the spec (``y``, ``Y``, ``n``,
    ``N``; PyYAML's own tables let them through, so ``_plain_ok`` does), which
    a create or a rename spells as the string it is (#974 ride-along, the
    delta review of #978). Where the scalar it replaces was single-quoted it
    stays single-quoted."""

    __slots__ = ()


@dataclass(frozen=True)
class Set:
    """Set a key to a value. ``path`` names a top-level key (``"title"``) or a
    nested one (``"links[0].relation"``, ``"params.social.x"``, or a tuple of
    segments: strings for keys, ints for list indexes). A missing key is
    added; missing parent mappings are created."""

    path: Any
    value: Any


@dataclass(frozen=True)
class Append:
    """Append one item to the list at ``path`` (created if absent)."""

    path: Any
    value: Any


@dataclass(frozen=True)
class Remove:
    """Remove the first item equal (decision 3) to ``value`` from a list."""

    path: Any
    value: Any


@dataclass(frozen=True)
class Unset:
    """Remove the key (or list item) at ``path``, with its own lines."""

    path: Any


@dataclass(frozen=True)
class ReplaceBody:
    """Replace the Markdown body. The file's leading blank lines and trailing
    whitespace are kept, and a body equal to the old one after ``strip()``
    (the form a read returns) changes nothing."""

    body: str


@dataclass(frozen=True)
class AddSubkey:
    """Add ``key: value`` to the mapping at ``path`` (``links[0]``): one line
    inserted at the item's indent. Already there with an equal value: no
    change. Already there with another value: refused (use ``Set``)."""

    path: Any
    key: str
    value: Any


@dataclass(frozen=True)
class OpResult:
    op: Any
    outcome: str  # "changed" | "unchanged"


@dataclass(frozen=True)
class Report:
    results: tuple[OpResult, ...] = ()
    # top-level keys whose narrow edit failed the post-check and were rebuilt
    widened: tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        return any(r.outcome == "changed" for r in self.results)


def apply(
    text: str, ops: list[Any], span: FrontmatterSpan | None, *, origin: TextOrigin = None
) -> tuple[str, Report]:
    """Apply ``ops`` in order to ``text``; return the new text and a report.

    A call that changes nothing returns ``text`` itself. Raises
    ``OperationRefusedError`` (and changes nothing) when an operation cannot be
    applied as asked.

    ``origin``: whose bytes ``text`` is (``exceptions.kb_origin(name)`` for a
    KB's file). The YAML parser's words about them (``_parse`` before any
    edit, ``_final_check`` after) are shown to whoever that origin lets see
    them; None, the default, keeps them the operator's.
    """
    ops = list(ops)
    if not ops:
        return text, Report()
    if span is None:
        raise OperationRefusedError(_why_no_frontmatter(text))
    for op in ops:
        _check_op(op)
    original = _parse(text, span, origin=origin)
    current = original
    results: list[OpResult] = []
    widened: list[str] = []
    expected = original.data
    for op in ops:
        expected = _model_apply(expected, op)
    i = 0
    while i < len(ops):
        batch = _batch(current, ops, i)
        if len(batch) > 1:
            done = _apply_batch(current, batch)
            if done is not None:
                current, outcomes = done
                results += [OpResult(op, out) for op, out in zip(batch, outcomes, strict=True)]
                i += len(batch)
                continue
        # each operation is checked against the text it applies to, so a
        # second operation on the same key is checked where the first left it
        current, outcome, was_widened = _apply_one(current, ops[i])
        results.append(OpResult(ops[i], outcome))
        if was_widened:
            widened.append(str(_top_key(ops[i])))
        i += 1
    report = Report(tuple(results), tuple(widened))
    if current.text == text:
        return text, report
    problem = _final_check(current, expected, origin=origin)
    if problem:
        raise OperationRefusedError(f"the result failed the post-check: {problem}")
    return current.text, report


def mapping_layout(
    text: str, span: FrontmatterSpan, path: Any = ()
) -> tuple[list[tuple[Any, int]], int] | None:
    """Where the pairs of the block mapping at ``path`` (``()`` the root) sit
    in ``text``: ``([(loaded key, offset of the key's first character)],
    offset where a new pair would go at its end)``, the end being where
    ``Set`` (the root) or ``AddSubkey`` (a nested mapping) adds one. None
    when there is no such block mapping (absent, a list, a flow mapping) or
    the frontmatter cannot be parsed. Read only: ``pyrite kb meta inline``
    (#2571) uses it to put a key back where ``move`` took it from, and then
    checks the result parses to exactly what it meant."""
    return mapping_layouts(text, span, [path])[0]


def mapping_layouts(
    text: str, span: FrontmatterSpan, paths: Iterable[Any]
) -> list[tuple[list[tuple[Any, int]], int] | None]:
    """:func:`mapping_layout` of each of ``paths``, for one parse."""
    try:
        doc = _parse(text, span)
    except OperationRefusedError:
        return [None for _ in paths]
    return [_layout(doc, path) for path in paths]


def _layout(doc: _Doc, path: Any) -> tuple[list[tuple[Any, int]], int] | None:
    try:
        segs = _segments(path) if path not in ((), "", None) else []
    except OperationRefusedError:
        return None
    node: Any = doc.root
    if segs:
        trail, found = _walk(doc, segs)
        if found < len(segs):
            return None
        node = trail[-1][2]
    if not isinstance(node, MappingNode) or node.flow_style:
        return None
    keys = [(loaded, doc.s(k)) for k, _v in node.value if (loaded := _node_key(k)) is not _MISSING]
    if node is doc.root:
        end = doc.span.end
    elif node.value:
        end = _own_end(doc, _pair_end(doc, *node.value[-1]))
    else:
        return None
    return keys, end


# --- decision 3: equality ---------------------------------------------------


def values_equal(a: Any, b: Any) -> bool:
    """ADR-0042 decision 3. A string equals a date or timestamp when it is
    that value's ISO form or the same instant; int and float compare by value;
    a bool never equals an int; mappings compare unordered; lists in order."""
    if type(a) is type(b) and type(a) in (str, int):
        return bool(a == b)
    a, b = _plain(a), _plain(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, int | float) and isinstance(b, int | float):
        return _scalar_eq(a, b)
    if isinstance(a, str) and isinstance(b, date):
        a, b = b, a
    if isinstance(a, date):
        if isinstance(b, str):
            return _temporal_equals_text(a, b)
        if isinstance(b, date):
            if isinstance(a, datetime) != isinstance(b, datetime):
                return False
            if isinstance(a, datetime) and (a.tzinfo is None) != (b.tzinfo is None):
                return False
            return a == b
        return False
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        if len(a) != len(b):
            return False
        for k, v in a.items():
            other = _exact(b, k)
            if other is _MISSING or not values_equal(v, b[other]):
                return False
        return True
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(values_equal(x, y) for x, y in zip(a, b, strict=True))
    if type(a) is not type(b):
        return False
    if isinstance(a, frozenset):  # a !!set: its members compare as values (NaN too)
        return len(a) == len(b) and all(any(values_equal(x, y) for y in b) for x in a)
    return bool(a == b)  # bytes


def _scalar_eq(a: Any, b: Any) -> bool:
    """``a == b``, except that NaN equals NaN. ruamel loads ``.nan`` as a float
    that is never equal to itself, so a file holding one would fail the
    post-check on every edit, including of other keys (#749)."""
    return a == b or (isinstance(a, float) and isinstance(b, float) and a != a and b != b)


def _temporal_equals_text(value: date, text: str) -> bool:
    if value.isoformat() == text:
        return True
    if not isinstance(value, datetime):
        return False
    if value.isoformat(" ") == text:
        return True
    other: Any = None
    try:
        other = datetime.fromisoformat(text)
    except ValueError:
        # Not ISO 8601 as Python reads it, yet maybe YAML's timestamp (`+5`,
        # `+5:30`, a one-digit day, several spaces before the time): the
        # loader's reading is the one that counts for a bare value (#991).
        if "\n" in text or "\r" in text or "#" in text:
            return False
        try:
            loaded = _yaml().load(f"k: {text}")
        except YAMLError:
            return False
        if not isinstance(loaded, Mapping) or list(loaded) != ["k"]:
            return False
        other = loaded["k"]
        if not isinstance(other, datetime):
            return False
    if (value.tzinfo is None) != (other.tzinfo is None):
        return False
    return bool(value == other)


def _plain(value: Any) -> Any:
    """ruamel's round-trip types as plain Python values. A value with a
    custom tag (``!custom 1``) becomes ``("!tag", tag, value)`` and a
    ``!!set`` a frozenset, so an untouched one compares equal to itself after
    a reparse (round 2: they made every edit of the file refuse)."""
    if type(value).__name__ == "TaggedScalar":
        tag = getattr(value.tag, "value", value.tag)
        return ("!tag", str(tag), _plain(value.value))
    if isinstance(value, set | frozenset):
        return frozenset(_plain(v) for v in value)
    if isinstance(value, Mapping):
        return {_plain(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if type(value).__name__ == "ScalarBoolean":
        return bool(value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, str):
        return str(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, datetime) and type(value) is not datetime:
        # ruamel's TimeStamp drops its tzinfo under copy.deepcopy (0.19.1):
        # 09:30-05:00 would come back as a naive 09:30. A plain datetime.
        return datetime(
            value.year,
            value.month,
            value.day,
            value.hour,
            value.minute,
            value.second,
            value.microsecond,
            tzinfo=value.tzinfo,
        )
    return value


def _same(got: Any, expected: Any) -> bool:
    """Equal under decision 3, with the top-level key order kept."""
    if not values_equal(got, expected):
        return False
    return _same_keys(got, expected)


def _same_keys(got: Mapping, expected: Mapping) -> bool:
    """The two mappings' keys are equal one by one, in order (NaN equals NaN)."""
    a, b = [_plain(k) for k in got], [_plain(k) for k in expected]
    return len(a) == len(b) and all(_scalar_eq(x, y) for x, y in zip(a, b, strict=True))


# --- keys: the one lookup rule ------------------------------------------------

_MISSING = object()
_LOCAL = threading.local()


def _yaml() -> YAML:
    """One YAML instance per thread, reused: building one per parse was a
    third of the cost of 500 operations (#732 round 1).

    ruamel appends a ``DocInfo`` to ``doc_infos`` on every ``load`` and
    ``compose`` and never removes one, and reads only the last (the current
    document's). Emptying the list each time the instance is handed out keeps
    one record per thread instead of one per parse (#2939). The list arrived
    in ruamel.yaml 0.18.4; the versions before it that ``pyproject.toml``
    still allows have nothing to empty."""
    y = getattr(_LOCAL, "yaml", None)
    if y is None:
        y = _LOCAL.yaml = YAML()
    doc_infos = getattr(y, "doc_infos", None)
    if doc_infos:
        doc_infos.clear()
    return y


@functools.lru_cache(maxsize=4096)
def _scalar_of(text: str) -> Any:
    """What ``text`` reads as when written bare as a YAML 1.2 scalar key.

    A probe (``tests/test_untrusted_yaml_is_bounded.py``): one line, read as
    one key, and only a scalar key is taken. A collection key (a flow
    sequence, which may hold anchors and aliases) is never converted
    (``_plain`` would walk every alias), so the segment is its own text."""
    if not text or not _printable(text):
        return text
    try:
        value = YAML().load(f"{text}: 0")
    except Exception:  # YAMLError; ValueError for ``2024-02-30``, a date that is none
        return text
    if isinstance(value, Mapping) and len(value) == 1:
        key = next(iter(value))
        if isinstance(key, Mapping | list | tuple | set | frozenset):
            return text
        return _plain(key)
    return text


def _key_matches(seg: Any, key: Any) -> bool:
    """THE rule for which key a path segment names. A string segment names a
    string key spelled the same, or a non-string key (``true``, ``null``,
    ``1``, a date) that the segment reads as. An int segment never names a
    mapping key; it is a list index."""
    if isinstance(seg, str) and isinstance(key, str):
        return seg == key
    if not isinstance(seg, str) or isinstance(key, str):
        return False
    target = _scalar_of(seg)
    if isinstance(target, str):
        return False
    key = _plain(key)
    return type(target) is type(key) and _scalar_eq(target, key)


def _lookup(mapping: Mapping, seg: Any) -> Any:
    """The key of ``mapping`` that path segment ``seg`` names (``_key_matches``),
    or ``_MISSING``. Two keys named by one segment: refused as ambiguous."""
    hits = [k for k in mapping if _key_matches(seg, k)]
    if len(hits) > 1:
        raise OperationRefusedError(f"{seg!r} names two keys here ({hits!r}); edit it by hand")
    if not hits and isinstance(seg, str):
        # Choice (#749): no Unicode normalisation. ruamel keeps the file's
        # spelling, so a key in NFD is not the NFC string it looks like, and
        # adding the NFC one would put a look-alike beside it. Refuse; edit it
        # by hand, or use the file's own spelling.
        form = unicodedata.normalize("NFC", seg)
        for k in mapping:
            if isinstance(k, str) and k != seg and unicodedata.normalize("NFC", k) == form:
                raise OperationRefusedError(
                    f"{seg!r} is spelled in a different Unicode normalisation than the "
                    f"key {k!r} here; use the file's spelling, or edit it by hand"
                )
    return hits[0] if hits else _MISSING


def _exact(mapping: Mapping, key: Any) -> Any:
    """The key of ``mapping`` equal to ``key`` with the same type (``True`` is
    not ``1``), or ``_MISSING``."""
    if type(key) is str:
        return key if key in mapping else _MISSING
    plain = _plain(key)
    for k in mapping:
        if type(k) is not str and type(_plain(k)) is type(plain) and _scalar_eq(_plain(k), plain):
            return k
    return _MISSING


def _node_key(node: Node) -> Any:
    """A key node's loaded value: a string, or what its plain text reads as."""
    if not isinstance(node, ScalarNode):
        return _MISSING  # a complex key (``? [a, b]``): no path names it
    if node.tag.endswith(":str"):
        return node.value
    return _scalar_of(node.value)


# --- the parsed document ----------------------------------------------------


@dataclass
class _Doc:
    text: str
    span: FrontmatterSpan
    root: MappingNode | None
    data: dict
    eol: str
    # key nodes of top-level pairs that define or use an anchor, found before
    # construction: constructing a merge (``<<: *b``) removes that pair from
    # the node, so it cannot be found afterwards
    anchored: frozenset = frozenset()

    def s(self, node: Node) -> int:
        return node.start_mark.index + self.span.start

    def e(self, node: Node) -> int:
        return node.end_mark.index + self.span.start

    @property
    def body(self) -> str:
        return self.text[self.span.body :]


def _why_no_frontmatter(text: str) -> str:
    result = split_frontmatter(text)
    if isinstance(result, (Malformed, Unterminated)):
        return describe(result)
    if isinstance(result, Unsupported):
        marker = "+++" if result.format == "toml" else "{"
        return (
            f"{result.format.upper()} frontmatter ({marker}) is not edited: "
            "Pyrite edits YAML frontmatter only"
        )
    return "the file has no YAML frontmatter"


def unmodellable_reason(text: str, span: FrontmatterSpan) -> tuple[str, int] | None:
    """Why ``apply()`` would refuse every operation on this file's frontmatter,
    and the 1-based line (in ``text``) of the key it cannot model; None when
    the frontmatter can be modelled.

    The rule is ``frontmatter_refusal``, the one ``_parse`` raises from, so a
    file is listed exactly when ``apply()`` refuses it, for the same reason,
    at the line of the node the reason names (the root for a non-mapping or
    flow-style root; the first line of the frontmatter when no node is
    named). The one exception is frontmatter that does not parse (compose
    or construct): ``apply()`` refuses it, the reader already lists it as
    malformed, and this listing does not repeat it. ``index health`` and
    ``qa validate`` list these files with the line (maintainer, 2026-10-15:
    option (b) on #760).
    """
    if not (0 <= span.start <= span.end <= span.body <= len(text)):
        return None
    y = _yaml()
    try:
        check_yaml_limits(text[span.start : span.end])  # an alias bomb is not walked
        root = y.compose(text[span.start : span.end])
    except Exception:  # YAMLError; RecursionError on deep nesting (#972 round 1)
        return None
    refusal, _loaded = frontmatter_refusal(root, y)
    if refusal is None:
        return None
    reason, node = refusal
    if reason.startswith(_DOES_NOT_PARSE):
        return None
    base_line = text.count("\n", 0, span.start) + 1
    return reason, base_line + (int(node.start_mark.line) if node is not None else 0)


_DOES_NOT_PARSE = "the frontmatter does not parse: "


def frontmatter_refusal(
    root: Node | None, y: YAML, *, origin: TextOrigin = None
) -> tuple[tuple[str, Node | None] | None, Any]:
    """THE rule for a frontmatter ``apply()`` refuses whole, the body write
    included, as ``(refusal, loaded)``: ``refusal`` is ``(reason, node)`` --
    the node the reason names (a key, or the root), or None when it names
    the whole text -- or None when the frontmatter can be modelled, and
    ``loaded`` is then the document constructed from ``root`` (an empty dict
    for an empty frontmatter). ``_parse`` raises the reason and
    ``unmodellable_reason`` reports it with the node's line, so the two
    surfaces cannot disagree on what is refused, why, or where (#972 round 1).

    The order, each a reason of its own: not a mapping; one flow-style
    mapping; a complex key; a key whose written tag changes its reading
    (``_retyped_key_node``: ``!!float 1``, ``!foo a``); the document does not
    construct (a duplicate key, which ruamel refuses, is named as one;
    anything else -- ``!!float abc``, a plain ``2024-02-30`` key that is no
    date, nesting past the recursion limit -- as "does not parse"); a key
    the document holds as a ``TaggedScalar`` (``_tagged_scalar_key_node``:
    ``!!str a``, found before its plain twin makes it a duplicate, #769); a
    duplicate key ruamel accepted.

    Every key is judged by the document, never alone (#972 round 2): a plain
    ``=`` resolves to the value tag and constructs alone as a
    ``TaggedScalar``, but the document reads it as the string ``'='``; a
    plain ``2024-02-30`` fails to construct alone and would be called
    "tagged", but the document fails, which is "does not parse". So the
    tagged-scalar check reads what the document's own construction made of
    each key node (``_construct`` keeps that map).
    """
    if root is None:
        return None, {}
    if not isinstance(root, MappingNode):
        return (f"the frontmatter is not a mapping{_BODY_TOO}", root), None
    if root.flow_style:
        return (
            f"the frontmatter is one flow-style mapping ({{...}}); not edited{_BODY_TOO}",
            root,
        ), None
    complex_key = _complex_key_node(root)
    if complex_key is not None:
        return (
            f"the frontmatter has a complex key (? [a, b] or ? {{a: 1}}); not edited{_BODY_TOO}",
            complex_key,
        ), None
    retyped = _retyped_key_node(root, y)
    if retyped is not None:
        return (_TAGGED_KEY, retyped), None
    # Before the construction: constructing a merge (``<<: *b``) removes that
    # pair from its node, and a duplicate is what ruamel refuses next.
    duplicate = _duplicate_key_node(root, set())
    try:
        loaded, made = _construct(root, y)
    except (YAMLError, ValueError, RecursionError) as e:  # the constructors, on the bytes
        if duplicate is not None:
            return (_DUPLICATE.format(duplicate.value), duplicate), None
        # The constructors are given only the text's bytes, so their words
        # belong to whoever owns those bytes (``origin``: a KB's file).
        return (
            f"{_DOES_NOT_PARSE}{outside_text(with_origin(e, origin))}{_BODY_TOO}",
            None,
        ), None
    except Exception as e:
        if duplicate is not None:
            return (_DUPLICATE.format(duplicate.value), duplicate), None
        return (f"{_DOES_NOT_PARSE}{outside_text(e)}{_BODY_TOO}", None), None
    tagged = _tagged_scalar_key_node(root, made)
    if tagged is not None:
        return (_TAGGED_KEY, tagged), None
    if duplicate is not None:
        return (_DUPLICATE.format(duplicate.value), duplicate), None
    return None, loaded


def reason_for_read(reason: str) -> str:
    """A refusal's reason worded for a read: the same fact without the
    edit-side tail ("not edited", "the body is not written either", "so it
    edits nothing in this file"), which says nothing true of a ``get``."""
    for tail in (f"; not edited{_BODY_TOO}", _BODY_TOO, "; not edited"):
        reason = reason.replace(tail, "")
    return reason.replace(
        " that Pyrite cannot model, so it edits nothing in this file, body included",
        ", which Pyrite cannot model",
    )


def unmodellable_in_text(text: str) -> tuple[str, int] | None:
    """``unmodellable_reason`` for a whole file's text: ``(reason, line)``, or
    None when the file has no YAML frontmatter or it can be modelled. The one
    call every reader of a file's bytes makes (``unmodellable_files``, the
    service's read and update), so they name the same file for the same
    reason at the same line (#1035)."""
    split = split_frontmatter(text)
    if not isinstance(split, Frontmatter):
        return None
    return unmodellable_reason(
        text, FrontmatterSpan(split.yaml_start, split.close_start, split.close_end)
    )


def may_be_unmodellable(loaded: Any) -> bool:
    """Whether a frontmatter the reader loaded could be one ``frontmatter_refusal``
    refuses, from the loaded mapping alone: the cheap gate ``check_health``
    puts before parsing a file a second time (#990). False only when no
    refusal can apply: a block-style root (``fa.flow_style()``), every key
    anywhere a plain string (a ``TaggedScalar``, a tuple, an int or float
    key is not), and no set (ruamel discards a set member's value, so a key
    inside it shows only in the document's own construction). A mapping
    that is not ruamel's (``fa`` missing: a migration rebuilt it) is True. A
    file that does not load at all never reaches this: the caller parses it
    again (a duplicate key is refused; the rest is "does not parse").
    """
    fa = getattr(loaded, "fa", None)
    if not isinstance(loaded, Mapping) or fa is None or fa.flow_style():
        return True
    return _holds_odd_key(loaded, set())


def _holds_odd_key(value: Any, seen: set[int]) -> bool:
    if id(value) in seen:
        return False
    seen.add(id(value))
    if isinstance(value, Mapping):
        return any(not isinstance(k, str) or _holds_odd_key(v, seen) for k, v in value.items())
    if isinstance(value, AbstractSet):
        return True
    if isinstance(value, list | tuple):
        return any(_holds_odd_key(v, seen) for v in value)
    return False


def _construct(root: Node, y: YAML) -> tuple[Any, dict[Node, Any]]:
    """ruamel's ``construct_document`` (its four steps, in its order), also
    returning the constructor's node → object map, which ``construct_document``
    clears before it returns: the one record of what the document made of
    each key node (a ``TaggedScalar`` for ``!!str a``; the string ``'='``
    for a plain ``=``; nothing for a merge key, which the construction
    consumed). The constructor is the thread's reused one, so its state is
    cleared whether the construction returned or raised."""
    c = y.constructor
    try:
        data = c.construct_object(root)
        while c.state_generators:
            generators = c.state_generators
            c.state_generators = []
            for generator in generators:
                for _ in generator:
                    pass
        made = dict(c.constructed_objects)
    finally:
        c.constructed_objects = {}
        c.recursive_objects = {}
        c.deep_construct = False
    return data, made


def _parse(text: str, span: FrontmatterSpan, *, origin: TextOrigin = None) -> _Doc:
    """Compose once and construct the values from the same nodes."""
    if not (0 <= span.start <= span.end <= span.body <= len(text)):
        raise OperationRefusedError(f"the frontmatter span {span} does not fit the text")
    yaml_text = text[span.start : span.end]
    y = _yaml()
    try:
        check_yaml_limits(yaml_text)  # an alias bomb is refused, not walked
        root = y.compose(yaml_text)
    except (YAMLError, RecursionError) as e:  # the parser, given only the bytes
        # The file as it is on disk, before any edit: its bytes are the
        # origin's (a KB's file: shown to a reader of that KB, D4).
        raise OperationRefusedError(
            f"{_DOES_NOT_PARSE}{outside_text(with_origin(e, origin))}{_BODY_TOO}"
        ) from e
    except Exception as e:
        raise OperationRefusedError(f"{_DOES_NOT_PARSE}{outside_text(e)}{_BODY_TOO}") from e
    # Before construction: constructing a merge (``<<: *b``) removes that pair
    # from the node, so it cannot be found afterwards.
    anchored = frozenset(
        id(k)
        for k, v in (root.value if isinstance(root, MappingNode) else [])
        if _has_anchor(k, set()) or _has_anchor(v, set())
    )
    refusal, loaded = frontmatter_refusal(root, y, origin=origin)
    if refusal is not None:
        raise OperationRefusedError(refusal[0])
    eol = "\r\n" if text[max(0, span.start - 2) : span.start] == "\r\n" else "\n"
    return _Doc(text, span, cast(MappingNode | None, root), _plain(loaded or {}), eol, anchored)


def _first_key(
    node: Node, pred: Callable[[Node], bool], seen: set[int] | None = None
) -> Node | None:
    """The first mapping key anywhere in the document, in document order,
    for which ``pred`` holds, or None. Walks every container a key can be
    written in: a mapping, a ``!!set`` (its members are keys), an ``!!omap``
    or ``!!pairs`` item, a tagged collection, nested in lists or each other,
    and the value of a set member (``_KEY_CONTAINERS`` has a case for each)."""
    seen = set() if seen is None else seen
    if id(node) in seen:
        return None
    seen.add(id(node))
    if isinstance(node, MappingNode):
        for k, v in node.value:
            if pred(k):
                return cast(Node, k)
            found = _first_key(v, pred, seen)
            if found is not None:
                return found
    elif isinstance(node, SequenceNode):
        for item in node.value:
            found = _first_key(item, pred, seen)
            if found is not None:
                return found
    return None


def _complex_key_node(node: Node) -> Node | None:
    """The first mapping key that is itself a list or a mapping (Python
    cannot hold it as a dict key, and no path can name it), or None."""
    return _first_key(node, lambda k: not isinstance(k, ScalarNode))


# Every frontmatter-shape refusal also refuses ``ReplaceBody``: a body-only
# write on a file whose frontmatter Pyrite cannot model is refused (#760 may
# allow it), so each reason says so (#769).
_BODY_TOO = "; the body is not written either"
_DUPLICATE = "the frontmatter has a duplicate key {!r}; not edited" + _BODY_TOO

_TAGGED_KEY = (
    "the frontmatter has a tagged key (!foo a: 1, !!str a: 1) that Pyrite cannot model, "
    "so it edits nothing in this file, body included"
)


def _retyped_key_node(node: Node, y: YAML) -> Node | None:
    """The first key whose written tag differs from the one its text would
    resolve to plain (or quoted), or None: ``!!float 1: a`` (float 1.0;
    plain: int 1), ``!!int "1"``, ``!foo a``, ``!!binary aGk=``. The
    document reads such a key as something no path names (``_key_matches``
    goes by the plain reading), or as a ``TaggedScalar`` (#749). A node-level
    comparison of tags: nothing is constructed here."""

    def retyped(k: Node) -> bool:
        if not isinstance(k, ScalarNode):
            return False
        implicit = (True, False) if k.style is None else (False, True)
        return bool(k.tag != y.resolver.resolve(ScalarNode, k.value, implicit))

    return _first_key(node, retyped)


def _tagged_scalar_key_node(node: Node, made: Mapping[Node, Any]) -> Node | None:
    """The first key the document's own construction made a ``TaggedScalar``
    of (``!!str a``, whose written tag is the one ``a`` resolves to anyway,
    so only the construction shows it was written), or None. ``made`` is
    ``_construct``'s node → object map, so a key is judged as the document
    read it: a plain ``=`` is the string ``'='`` there (alone it would be a
    ``TaggedScalar``), a consumed merge key is absent. Neither ``_plain``
    nor a path can handle a ``TaggedScalar`` key (#749)."""
    return _first_key(node, lambda k: type(made.get(k)).__name__ == "TaggedScalar")


def _duplicate_key_node(node: Node, seen: set[int]) -> ScalarNode | None:
    """The second occurrence of the first key that appears twice in one
    mapping, by loaded value (as the loader compares them: ``1`` and ``1.0``
    collide), or None."""
    if id(node) in seen:
        return None
    seen.add(id(node))
    if isinstance(node, MappingNode):
        keys: dict[Any, str] = {}
        for k, v in node.value:
            value = _node_key(k)
            if value is not _MISSING and not (isinstance(k, ScalarNode) and k.value == "<<"):
                try:
                    if value in keys:
                        return cast(ScalarNode, k)
                    keys[value] = k.value
                except TypeError:
                    pass
            found = _duplicate_key_node(v, seen)
            if found is not None:
                return found
    elif isinstance(node, SequenceNode):
        for item in node.value:
            found = _duplicate_key_node(item, seen)
            if found is not None:
                return found
    return None


def _refuse_anchors(doc: _Doc, top: Any, op: Any) -> None:
    """Decision 6: a key that defines or uses an anchor is refused for change.

    An alias composes to the anchor's own node object, so checking the touched
    subtree for any node with an anchor catches the anchor, every alias to it
    and a merge key (``<<: *b``)."""
    if doc.root is None:
        return
    idx = _key_index(doc.root, top)
    if idx is None:
        return
    if id(doc.root.value[idx][0]) in doc.anchored:
        raise OperationRefusedError(
            f"{top!r} defines or uses a YAML anchor or alias; edit it by hand", op
        )


def _has_anchor(node: Node, seen: set[int]) -> bool:
    if id(node) in seen:
        return True  # reached twice: an alias
    seen.add(id(node))
    if getattr(node, "anchor", None):
        return True
    if isinstance(node, MappingNode):
        return any(_has_anchor(k, seen) or _has_anchor(v, seen) for k, v in node.value)
    if isinstance(node, SequenceNode):
        return any(_has_anchor(item, seen) for item in node.value)
    return False


# --- text positions ---------------------------------------------------------


def _line_start(text: str, pos: int) -> int:
    return text.rfind("\n", 0, pos) + 1


def _line_end(text: str, pos: int) -> int:
    """Just past the line ending of the line holding ``pos``."""
    nl = text.find("\n", pos)
    return len(text) if nl < 0 else nl + 1


def _content_end_of_line(text: str, pos: int) -> int:
    """The end of the line holding ``pos``, before its line ending."""
    nl = text.find("\n", pos)
    if nl < 0:
        return len(text)
    return nl - 1 if nl > 0 and text[nl - 1] == "\r" else nl


def _skip_blanks(text: str, pos: int) -> int:
    while pos < len(text) and text[pos] in " \t":
        pos += 1
    return pos


def _col(doc: _Doc, node: Node) -> int:
    at = doc.s(node)
    return at - _line_start(doc.text, at)


def _is_empty(node: Node) -> bool:
    return isinstance(node, ScalarNode) and node.start_mark.index == node.end_mark.index


def _is_null(node: Node) -> bool:
    return isinstance(node, ScalarNode) and node.tag.endswith(":null")


def _is_block(node: Node) -> bool:
    return isinstance(node, MappingNode | SequenceNode) and not node.flow_style


def _is_block_scalar(node: Node) -> bool:
    return isinstance(node, ScalarNode) and node.style in ("|", ">")


def _header_end(doc: _Doc, node: ScalarNode) -> int:
    """Past a block scalar's indicators (``|``, ``>-``, ``|2+``)."""
    pos = doc.s(node) + 1
    while pos < len(doc.text) and doc.text[pos] in "+-0123456789":
        pos += 1
    return pos


def _header(doc: _Doc, node: ScalarNode) -> str:
    return doc.text[doc.s(node) : _header_end(doc, node)]


def _keeps(doc: _Doc, node: Node) -> bool:
    """A block scalar with keep chomping: its trailing blank lines are content."""
    return _is_block_scalar(node) and "+" in _header(doc, node)


def _colon_end(doc: _Doc, key: Node) -> int:
    return doc.text.index(":", doc.e(key)) + 1


def _end(doc: _Doc, node: Node) -> int:
    """For the edits: just past the last character of ``node``'s own text.
    Not ``end_mark``: see the module docstring. A keep (``|+``) scalar ends
    after its blank lines, which are its content."""
    if isinstance(node, ScalarNode):
        start, end = doc.s(node), doc.e(node)
        if _is_block_scalar(node) and not _keeps(doc, node):
            # back over the blank lines after it; a literal's trailing spaces
            # on its last line are content and stay inside
            while end > start + 1:
                line = _line_start(doc.text, end - 1)
                if line <= start or doc.text[line:end].strip():
                    break
                end = line
            end = _content_end_of_line(doc.text, end - 1)
        return end
    if node.flow_style or not node.value:
        return doc.e(node)
    if isinstance(node, MappingNode):
        k, v = node.value[-1]
        return _pair_end(doc, k, v)
    return _end(doc, node.value[-1])


def _pair_end(doc: _Doc, key: Node, value: Node) -> int:
    if _is_empty(value):
        return _colon_end(doc, key)
    if doc.s(value) < doc.e(key):  # an alias: its own text is `*name`
        pos = _skip_blanks(doc.text, _colon_end(doc, key))
        while pos < len(doc.text) and doc.text[pos] not in " \t\r\n,]}":
            pos += 1
        return pos
    return _end(doc, value)


def _own_end(doc: _Doc, end: int) -> int:
    """Past the line ending of the line holding the character before ``end``."""
    return _line_end(doc.text, end - 1)


def _dash(doc: _Doc, seq: SequenceNode, i: int) -> int:
    """The position of item ``i``'s ``-``: the first line at or after the end of
    the previous item whose first non-space character is a ``-``."""
    text = doc.text
    pos = doc.s(seq) if i == 0 else _own_end(doc, _end(doc, seq.value[i - 1]))
    pos = _line_start(text, pos) if i == 0 else pos
    while pos < doc.s(seq.value[i]):
        first = _skip_blanks(text, pos)
        if text[first : first + 1] == "-":
            return first
        pos = _line_end(text, pos)
    raise OperationRefusedError("cannot find this list item's dash")


def _item_range(doc: _Doc, seq: SequenceNode, i: int) -> tuple[int, int]:
    """A block sequence item's own lines, from its dash line."""
    item = seq.value[i]
    dash = _dash(doc, seq, i)
    if (
        isinstance(item, SequenceNode)
        and not item.flow_style
        and doc.s(item) < _line_end(doc.text, dash)
    ):
        raise OperationRefusedError("a list written directly in a list item (- - x) is not edited")
    return _line_start(doc.text, dash), _own_end(doc, _end(doc, item))


def _item_cols(doc: _Doc, seq: SequenceNode, i: int) -> tuple[int, int]:
    dash = _dash(doc, seq, i)
    dash_col = dash - _line_start(doc.text, dash)
    return dash_col, max(_col(doc, seq.value[i]), dash_col + 2)


# --- paths ------------------------------------------------------------------


def parse_path(path: Any, op: Any = None) -> list[str | int]:
    """A path as ``apply()`` reads it: a string through the one parser,
    ``utils.field_path.parse_field_path`` (``.`` between keys, ``[i]`` an
    index); a tuple or list already parsed and only checked, a string
    segment in it a literal key. The request boundary and
    ``schema.field_aliases.path_segments`` read through that same parser,
    so the path a refusal is decided on is the path that is written (#1001
    review). Refusals are ``OperationRefusedError``."""
    return _segments(path, op)


def _segments(path: Any, op: Any = None) -> list[str | int]:
    """A path as segments: strings name keys, ints index lists. Refused when
    it cannot be read: an empty path or segment (``a..b``), a bracket that is
    not an index, a segment that is neither."""
    from ..utils.field_path import check_segments, parse_field_path

    segs: list[str | int]
    try:
        if isinstance(path, tuple | list):
            segs = check_segments(path)
        elif isinstance(path, str):
            segs = parse_field_path(path)
        else:
            raise RefusedValueError(f"a path is a string or a tuple, not {type(path).__name__}")
    except ValueError as e:
        # The parser's own refusals are RefusedValueError, shown as Pyrite's
        # text; any other ValueError is the operator's (ADR-0052 N3).
        raise OperationRefusedError(outside_text(e), op) from None
    if not segs and not isinstance(op, AddSubkey):
        raise OperationRefusedError(f"the path {path!r} is empty", op)
    if segs and isinstance(segs[0], int):
        raise OperationRefusedError(f"the path {path!r} starts with a list index", op)
    return segs


def _show(segs: list) -> str:
    out = ""
    for seg in segs:
        out += f"[{seg}]" if isinstance(seg, int) else (f".{seg}" if out else str(seg))
    return out or "(the frontmatter)"


def _top_key(op: Any) -> Any:
    if isinstance(op, ReplaceBody):
        return None
    segs = _segments(op.path, op)
    if not segs and isinstance(op, AddSubkey):
        return op.key
    return segs[0]


def _key_index(node: MappingNode, seg: Any) -> int | None:
    hits = [i for i, (k, _) in enumerate(node.value) if _key_matches_node(seg, k)]
    if len(hits) > 1:
        raise OperationRefusedError(f"{seg!r} names two keys here; edit it by hand")
    return hits[0] if hits else None


def _key_matches_node(seg: Any, key: Node) -> bool:
    value = _node_key(key)
    return value is not _MISSING and _key_matches(seg, value)


def _walk(doc: _Doc, segs: list) -> tuple[list[tuple[Node, int, Node]], int]:
    """(container, index, child) for each segment the file has; and how many."""
    trail: list[tuple[Node, int, Node]] = []
    node: Node | None = doc.root
    for i, seg in enumerate(segs):
        if isinstance(node, MappingNode) and isinstance(seg, str):
            idx = _key_index(node, seg)
            if idx is None:
                return trail, i
            child = node.value[idx][1]
        elif isinstance(node, SequenceNode) and isinstance(seg, int):
            j = seg + len(node.value) if seg < 0 else seg
            if not 0 <= j < len(node.value):
                return trail, i
            idx, child = j, node.value[j]
        else:
            return trail, i
        trail.append((node, idx, child))
        node = child
    return trail, len(segs)


def _data_at(data: Any, segs: list) -> Any:
    for seg in segs:
        if isinstance(data, Mapping):
            data = data[_lookup(data, seg)]
        else:
            data = data[seg]
    return data


# --- the model: what the operation means on the parsed value ------------------


def _model_apply(data: dict, op: Any) -> dict:
    """The operation applied to the parsed value: what the post-check expects.
    Copies only the touched top-level value."""
    if isinstance(op, ReplaceBody):
        return data
    segs = _segments(op.path, op)
    if isinstance(op, AddSubkey):
        segs = [*segs, op.key]
    result = dict(data)
    top = _lookup(result, segs[0])
    if top is not _MISSING:
        # the one copy: every later operation in the call edits this, so a
        # value shared within it ([d, d], an alias) must not stay shared
        result[top] = _unshare(result[top])
    where = _show(segs)
    parent: Any = result
    for depth, seg in enumerate(segs[:-1]):
        if isinstance(parent, Mapping):
            found = _lookup(parent, seg)
            if found is _MISSING or parent[found] is None:
                if isinstance(op, Unset | Remove):
                    return data
                if isinstance(segs[depth + 1], int):
                    raise OperationRefusedError(
                        f"{where}: there is no list at {_show(segs[: depth + 1])}", op
                    )
                found = seg if found is _MISSING else found
                parent[found] = {}
            parent = parent[found]
        elif (
            isinstance(parent, list) and isinstance(seg, int) and -len(parent) <= seg < len(parent)
        ):
            parent = parent[seg]
        else:
            if isinstance(op, Unset | Remove):
                return data
            if isinstance(parent, list) and isinstance(seg, int):
                raise OperationRefusedError(
                    f"{where}: index {seg} is out of range ({_show(segs[:depth])} has {len(parent)} items)",
                    op,
                )
            if isinstance(parent, list):
                raise OperationRefusedError(
                    f"{where}: {_show(segs[:depth])} is a list; name an item by index", op
                )
            raise OperationRefusedError(
                f"{where}: {_show(segs[:depth])} is not a mapping or list", op
            )
    last = segs[-1]
    if isinstance(parent, list):
        if not isinstance(last, int):
            if isinstance(op, Unset | Remove):
                return data
            raise OperationRefusedError(
                f"{where}: {_show(segs[:-1])} is a list; name an item by index", op
            )
        if not -len(parent) <= last < len(parent):
            if isinstance(op, Unset | Remove):
                return data
            raise OperationRefusedError(
                f"{where}: index {last} is out of range (the list has {len(parent)} items)", op
            )
        if isinstance(op, Unset):
            del parent[last]
            return result
        if isinstance(op, Set):
            if values_equal(parent[last], op.value):
                return data
            parent[last] = op.value
            return result
        target, holder, key = parent[last], parent, last
    elif isinstance(parent, Mapping):
        if isinstance(last, int):
            if isinstance(op, Unset | Remove):
                return data
            raise OperationRefusedError(f"{where}: {_show(segs[:-1])} is a mapping, not a list", op)
        key = _lookup(parent, last)
        target, holder = (None if key is _MISSING else parent[key]), parent
    else:
        if isinstance(op, Unset | Remove):
            return data
        raise OperationRefusedError(f"{where}: {_show(segs[:-1])} is not a mapping or list", op)
    if isinstance(op, Set | AddSubkey):
        if key is not _MISSING and values_equal(target, op.value):
            return data
        if isinstance(op, AddSubkey) and key is not _MISSING:
            raise OperationRefusedError(
                f"{_show(segs[:-1])} already has {op.key!r}; use set to change it", op
            )
        holder[last if key is _MISSING else key] = op.value
    elif isinstance(op, Unset):
        if key is _MISSING:
            return data
        del holder[key]
    elif isinstance(op, Append):
        if key is _MISSING or target is None:
            holder[last if key is _MISSING else key] = [op.value]
        elif isinstance(target, list):
            target.append(op.value)
        else:
            raise OperationRefusedError(f"{where} is not a list; cannot append to it", op)
    elif isinstance(op, Remove):
        if target is None:
            return data
        if not isinstance(target, list):
            raise OperationRefusedError(f"{where} is not a list; cannot remove from it", op)
        for i, item in enumerate(target):
            if values_equal(item, op.value):
                del target[i]
                return result
        return data
    return result


def _unshare(value: Any) -> Any:
    """A copy that shares no list or mapping with anything: ``deepcopy``
    keeps the sharing in ``[d, d]`` (and an alias's), so a change to one item
    would change both in the model, and not in the file."""
    if isinstance(value, Mapping):
        return {k: _unshare(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_unshare(v) for v in value]
    return value


def _expected_body(doc: _Doc, op: Any) -> str:
    if isinstance(op, ReplaceBody):
        written = _written_body(doc, op.body)
        if written is not None:
            return written
    return doc.body


# --- a batch: operations on different top-level keys, one parse ---------------


def _top_identity(doc: _Doc, op: Any) -> Any:
    """Which top-level value ``op`` touches: the body, a key of the file (by
    position), or a key it does not have yet (by name)."""
    if isinstance(op, ReplaceBody):
        return "body"
    top = _top_key(op)
    idx = _key_index(doc.root, top) if doc.root is not None else None
    return ("key", idx) if idx is not None else ("new", top)


def _batch(doc: _Doc, ops: list, start: int) -> list:
    """The longest run from ``start`` whose operations touch different
    top-level values: their edits cannot interact, so they are spliced
    against one parse and checked once (500 sets on 500 keys: one parse, not
    500; #732 round 1)."""
    seen: set = set()
    batch = []
    for op in ops[start:]:
        identity = _top_identity(doc, op)
        if identity in seen:
            break
        seen.add(identity)
        batch.append(op)
    return batch


def _apply_batch(doc: _Doc, batch: list) -> tuple[_Doc, list[str]] | None:
    """The batch spliced at once and checked as one patch: the bytes outside
    every operation's spans, the values, the body. None when any step fails,
    and the caller goes one operation at a time (where a failed narrow edit
    can widen)."""
    expected = doc.data
    expected_body = doc.body
    outcomes: list[str] = []
    edits: list = []
    spans: list = []
    try:
        for op in batch:
            top = _top_key(op)
            if top is not None:
                _refuse_anchors(doc, top, op)
            after = _model_apply(expected, op)
            body = _expected_body(doc, op)
            if after is expected and body == expected_body:
                outcomes.append("unchanged")
                continue
            expected, expected_body = after, body
            outcomes.append("changed")
            spans += _named_spans(doc, op)
            edits += _narrow_edits(doc, op)
    except OperationRefusedError:
        return None
    if not edits:
        return (doc, outcomes) if "changed" not in outcomes else None
    new_doc, _ = _try(doc, edits, spans, expected, expected_body)
    return None if new_doc is None else (new_doc, outcomes)


# --- many unsets in turn, one parse ------------------------------------------


@dataclass(frozen=True)
class Cut:
    """One unset of :func:`unset_in_turn`, in the offsets of the text as the
    unsets before it left it: ``length`` characters from ``start`` go.
    ``before`` is the key that follows the pair in its mapping, None at the
    mapping's end, and ``anchor`` where that key (or that end, as
    ``mapping_layout`` gives it) is once the pair is gone. ``value`` is the
    value removed."""

    start: int
    length: int
    before: str | None
    anchor: int
    value: Any


def unset_in_turn(
    text: str, paths: list[tuple[Any, ...]], span: FrontmatterSpan
) -> tuple[str, list[Cut]] | None:
    """What ``apply(text, [Unset(path)], ...)`` once per path gives, each on
    the text the one before it left, for two parses in all: the last text,
    and each step's cut. None when this cannot show the answer is the same
    one, a refusal included: the caller then makes the calls one by one.

    **Why no step needs its own parse.** Each step takes out one pair of a
    block mapping that keeps another pair, as whole lines, or from a dash to
    the next key on a list item's first line. Every other node keeps its own
    bytes, so its place is its place in the one parse less what was cut
    before it. What a cut could change is how the node *before* it reads the
    lines *after* it, and only a block scalar takes in lines it does not
    already own (blank ones with spaces, or a comment: ``_cut_pair`` looks at
    them). None is returned for the rest: an anchor anywhere (its limits are
    counted over the whole document), a scalar that keeps its trailing blank
    lines, a flow mapping, a mapping's only pair, a pair whose lines the span
    rule and the edit rule read differently, line breaks YAML and this module
    split differently. The last text is parsed and checked as ``apply`` does."""
    try:
        doc = _parse(text, span)
        cutter = _Cutter(doc)
        if doc.root is None or doc.anchored or not cutter.readable():
            return None
        cuts = []
        for path in paths:
            cut = cutter.cut(path)
            if cut is None:
                return None
            cuts.append(cut)
        if not cuts:
            return text, cuts
        gone = cutter.gone
        end = FrontmatterSpan(span.start, span.end - gone, span.body - gone)
        after = _parse(cutter.text, end)
    except OperationRefusedError:
        return None
    if not _same(after.data, cutter.data) or after.body != doc.body:
        return None
    if _final_check(after, cutter.data):
        return None
    return cutter.text, cuts


@dataclass
class _Pairs:
    """A block mapping under :class:`_Cutter`: the pairs it still has."""

    pairs: list[tuple[Node, Node]]
    on_dash: bool  # the first of them shares its line with a list item's dash
    root: bool
    data: dict


def _at_or_missing(data: Any, path: tuple[Any, ...]) -> Any:
    try:
        for seg in path:
            data = data[seg]
    except (KeyError, IndexError, TypeError):
        return _MISSING
    return data


class _Cutter:
    """The state of :func:`unset_in_turn`: the text now, the values now, and
    which characters of the parsed text are gone (disjoint ranges)."""

    def __init__(self, doc: _Doc):
        self.doc = doc
        self.text = doc.text
        self.data = dict(doc.data)
        self.gone = 0
        self._starts: list[int] = []
        self._lengths: list[int] = []
        self._own: set[Any] = set()  # top-level keys whose value is copied
        self._mappings: dict[tuple[Any, ...], _Pairs | None] = {}
        self._block_scalars = False

    def readable(self) -> bool:
        """Whether every line break is one ``\\n`` ends, and no scalar keeps
        the blank lines after it. Notes whether there is a block scalar."""
        doc = self.doc
        yaml_text = doc.text[doc.span.start : doc.span.end]
        if yaml_text.count("\r") != yaml_text.count("\r\n"):
            return False
        if any(c in yaml_text for c in "\x85\u2028\u2029"):
            return False
        nodes: list[Node] = [doc.root] if doc.root is not None else []
        while nodes:
            node = nodes.pop()
            if isinstance(node, MappingNode):
                nodes += [n for pair in node.value for n in pair]
            elif isinstance(node, SequenceNode):
                nodes += node.value
            elif _is_block_scalar(node):
                self._block_scalars = True
                if _keeps(doc, node):
                    return False
        return True

    def _now(self, pos: int) -> int:
        """Where the parsed text's offset ``pos`` is in the text now."""
        i = bisect.bisect_left(self._starts, pos)
        return pos - self.gone + sum(self._lengths[i:])

    def _mapping(self, path: tuple[Any, ...]) -> _Pairs | None:
        if path not in self._mappings:
            self._mappings[path] = self._find(path)
        return self._mappings[path]

    def _find(self, path: tuple[Any, ...]) -> _Pairs | None:
        doc = self.doc
        trail, found = _walk(doc, list(path))
        node = trail[-1][2] if trail else doc.root
        if found < len(path) or not isinstance(node, MappingNode) or node.flow_style:
            return None
        if path and path[0] not in self._own:
            if path[0] not in self.data:
                return None
            self.data[path[0]] = _unshare(self.data[path[0]])
            self._own.add(path[0])
        data = _at_or_missing(self.data, path)
        if not isinstance(data, dict) or not node.value:
            return None
        first = doc.s(node.value[0][0])
        lead = doc.text[_line_start(doc.text, first) : first]
        on_dash = bool(lead.strip(" "))
        if on_dash and (lead.strip(" ") != "-" or lead[-1] != " "):
            return None
        return _Pairs(list(node.value), on_dash, node is doc.root, data)

    def cut(self, path: tuple[Any, ...]) -> Cut | None:
        parent, key = path[:-1], path[-1]
        if len(path) == 1 and key in self._own:
            return None  # a pair of its value was cut before it
        mapping = self._mapping(parent)
        if mapping is None or len(mapping.pairs) < 2 or not isinstance(key, str):
            return None
        names = [_node_key(k) for k, _v in mapping.pairs]
        if names.count(key) != 1 or key not in mapping.data:
            return None
        at = names.index(key)
        before = names[at + 1] if at + 1 < len(names) else None
        if before is not None and not isinstance(before, str):
            return None
        where = self._cut_pair(mapping, at)
        if where is None:
            return None
        start, length = where
        del mapping.pairs[at]
        if before is not None:
            anchor = self._now(self.doc.s(mapping.pairs[at][0]))
        elif mapping.root:
            anchor = self._now(self.doc.span.end)
        else:
            anchor = self._now(_own_end(self.doc, _pair_end(self.doc, *mapping.pairs[-1])))
        return Cut(start, length, before, anchor, mapping.data.pop(key))

    def _cut_pair(self, mapping: _Pairs, at: int) -> tuple[int, int] | None:
        """Cut pair ``at`` out of the text as ``_unset`` does: ``(start,
        length)`` in the text now, or None."""
        doc, (key, value) = self.doc, mapping.pairs[at]
        line, key_at = _line_start(doc.text, doc.s(key)), doc.s(key)
        end = _own_end(doc, _pair_end(doc, key, value))
        # where the span rule reads the pair's end (`_unset_spans`)
        named = (
            _line_end(doc.text, _colon_end(doc, key))
            if _is_empty(value)
            else _check_last_line_end(doc, value)
        )
        if named < end:
            return None
        if at == 0 and mapping.on_dash:
            # it is, or the cuts before left it, on the item's first line
            following = doc.s(mapping.pairs[1][0])
            start, stop = self._now(key_at), self._now(following)
            if self.text[self._now(end) : stop].strip(" "):
                return None  # a comment or a blank line between them
            self._take(key_at, following, start, stop)
            return start, stop - start
        if doc.text[line:key_at].strip(" "):
            return None
        start = self._now(line)
        stop = start + end - line
        if not self._lines_after_are_nobodys(stop):
            return None
        self._take(line, end, start, stop)
        return start, stop - start

    def _lines_after_are_nobodys(self, pos: int) -> bool:
        """Whether the blank and comment lines at ``pos`` read the same after
        any node: a block scalar would take in a comment or a line of spaces
        indented past it, so with one in the document only empty lines do."""
        text, close = self.text, self.doc.span.end - self.gone
        while pos < close:
            end = _line_end(text, pos)
            line = text[pos:end].rstrip("\r\n")
            if line.strip(" ") and not line.lstrip(" ").startswith("#"):
                return "\t" not in line[: len(line) - len(line.lstrip())]
            if line and self._block_scalars:
                return False
            pos = end
        return True

    def _take(self, start: int, stop: int, now_start: int, now_stop: int) -> None:
        """Characters ``start`` to ``stop`` of the parsed text (some of them
        gone already) are gone: ``now_start`` to ``now_stop`` of the text now."""
        self.text = self.text[:now_start] + self.text[now_stop:]
        i = bisect.bisect_left(self._starts, start)
        j = bisect.bisect_left(self._starts, stop)
        self._starts[i:j] = [start]
        self._lengths[i:j] = [stop - start]
        self.gone += now_stop - now_start


# --- one operation: narrow, verify, widen -------------------------------------


def _apply_one(doc: _Doc, op: Any) -> tuple[_Doc, str, bool]:
    top = _top_key(op)
    if top is not None:
        _refuse_anchors(doc, top, op)
    expected = _model_apply(doc.data, op)
    expected_body = _expected_body(doc, op)
    if expected is doc.data and expected_body == doc.body:
        return doc, "unchanged", False  # decision 3: asked for what is there
    allowed = _named_spans(doc, op)
    edits = _narrow_edits(doc, op)
    problem = "the narrow edit changed nothing"
    if edits:
        after, problem = _try(doc, edits, allowed, expected, expected_body)
        if after is not None:
            return after, "changed", False
    edits = _widen_edits(doc, op, expected)
    if edits is None:
        raise OperationRefusedError(f"{problem}, and this operation cannot be widened", op)
    # decision 2: a widen owns the whole top-level value it rebuilds
    wide = _slot_spans(doc, *_walk(doc, [top]))
    after, second = _try(doc, edits, wide, expected, expected_body)
    if after is None:
        raise OperationRefusedError(f"{problem}; widened item-wise, {second}", op)
    return after, "changed", True


def _try(doc, edits, allowed, expected, expected_body) -> tuple[_Doc | None, str | None]:
    """Splice, parse and check; the new doc, or None and why not."""
    try:
        text, span = _splice(doc, edits)
    except OperationRefusedError as e:
        return None, e.reason
    problem = _outside_changed(doc.text, text, allowed)
    if problem:
        return None, problem
    try:
        after = _parse(text, span)
    except OperationRefusedError as e:
        return None, f"the result does not parse ({e.reason})"
    if not _same(after.data, expected):
        return None, "the result does not parse to the operation applied"
    if after.body != expected_body:
        return None, "the body is not what was asked"
    return after, None


_SCALARS = (str, int, float, bool, date, type(None))


def _check_op(op: Any) -> None:
    if not isinstance(op, Set | Append | Remove | Unset | ReplaceBody | AddSubkey):
        raise OperationRefusedError(f"not an operation: {op!r}", op)
    if isinstance(op, ReplaceBody):
        if not isinstance(op.body, str):
            raise OperationRefusedError("a body is a string", op)
        return
    _segments(op.path, op)
    if isinstance(op, AddSubkey) and (not isinstance(op.key, str) or not op.key):
        raise OperationRefusedError(f"a key to add is a non-empty string, not {op.key!r}", op)
    if hasattr(op, "value"):
        _check_value(op.value, op)


def _check_value(value: Any, op: Any) -> None:
    if isinstance(value, Mapping):
        for k, v in value.items():
            if isinstance(k, Mapping | list | tuple):
                raise OperationRefusedError(f"cannot write a {type(k).__name__} as a key", op)
            _check_value(k, op)
            _check_value(v, op)
    elif isinstance(value, list | tuple):
        for v in value:
            _check_value(v, op)
    elif not isinstance(value, _SCALARS):
        raise OperationRefusedError(f"cannot write a {type(value).__name__} value", op)


def _splice(doc: _Doc, edits: list[tuple[int, int, str]]) -> tuple[str, FrontmatterSpan]:
    """Apply (start, end, replacement) edits given in ``doc.text``'s offsets.

    At one offset, a range is replaced before an insertion is made, and
    insertions keep the order they were listed in."""
    order = sorted(
        enumerate(edits),
        key=lambda ie: (ie[1][0], 1 if ie[1][1] > ie[1][0] else 0, ie[0]),
        reverse=True,
    )
    pieces: list[str] = []
    bound = len(doc.text)
    delta = 0
    for _, (start, end, new) in order:
        if end > bound or start > end:
            raise OperationRefusedError("internal: overlapping edits")
        pieces.append(doc.text[end:bound])
        pieces.append(new)
        bound = start
        if start >= doc.span.start and end <= doc.span.end:
            delta += len(new) - (end - start)
    pieces.append(doc.text[:bound])
    text = "".join(reversed(pieces))
    span = FrontmatterSpan(doc.span.start, doc.span.end + delta, doc.span.body + delta)
    return text, span


# --- the post-check: the bytes outside the named spans -------------------------


def _outside_changed(before: str, after: str, spans: list[tuple[int, int]]) -> str | None:
    """None when ``after`` is ``before`` with only the bytes inside ``spans``
    changed: the pieces between the spans appear in ``after``, in order, the
    first as a prefix and the last as a suffix."""
    merged: list[list[int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    pieces, at = [], 0
    for start, end in merged:
        pieces.append(before[at:start])
        at = end
    pieces.append(before[at:])
    if len(pieces) == 1:
        return None if after == before else "bytes changed with no span to change"
    first, *middle, last = pieces
    if not after.startswith(first):
        return f"bytes before the edited span changed (near offset {len(first)})"
    pos = len(first)
    for piece in middle:
        found = after.find(piece, pos)
        if found < 0:
            return f"bytes between edited spans changed: {piece[:60]!r}"
        pos = found + len(piece)
    if len(after) - len(last) < pos or not after.endswith(last):
        return f"bytes after the edited span changed: {last[:60]!r}"
    return None


def _check_last_line_end(doc: _Doc, node: Node) -> int:
    """For the check: past the line ending of ``node``'s last content line.
    Its own rule, not ``_end``'s: ``end_mark`` walked back over blank lines
    and, for a collection, comment-only lines; a keep (``|+``) scalar at the
    very end owns its blank lines."""
    text = doc.text
    if isinstance(node, ScalarNode):
        end = doc.e(node)
        if _is_block_scalar(node):
            if _keeps(doc, node):
                return end
            lines = text[doc.s(node) : end].splitlines(keepends=True)
            while len(lines) > 1 and not lines[-1].strip():
                end -= len(lines.pop())
        return _line_end(text, end - 1)
    if node.flow_style:
        return _line_end(text, doc.e(node) - 1)
    last = node
    while isinstance(last, MappingNode | SequenceNode) and not last.flow_style and last.value:
        last = last.value[-1][1] if isinstance(last, MappingNode) else last.value[-1]
    pos = doc.e(node)
    while pos > doc.s(node):
        start = _line_start(text, pos - 1)
        line = text[start:pos].strip()
        if line and not line.startswith("#"):
            break
        pos = start
    if _keeps(doc, last):  # its blank lines are content
        pos = max(pos, doc.e(last))
    return pos


def _value_spans(doc: _Doc, container: Node | None, idx: int, node: Node) -> list[tuple[int, int]]:
    """The span a value owns (see the table in the module docstring)."""
    text = doc.text
    if container is None:  # the root mapping: new keys go at the end
        return [(doc.span.end, doc.span.end)]
    if container.flow_style:
        return [(doc.s(node), doc.e(node))]
    in_map = isinstance(container, MappingNode)
    start = _colon_end(doc, container.value[idx][0]) if in_map else doc.s(node)
    if _is_empty(node):
        return [
            (start, start),
            (_content_end_of_line(text, start), _content_end_of_line(text, start)),
        ]
    if _is_block(node):
        if in_map:
            return [
                (start, start),
                (_content_end_of_line(text, start), _check_last_line_end(doc, node)),
            ]
        return [(start, _check_last_line_end(doc, node))]
    if _is_block_scalar(node):
        last = _check_last_line_end(doc, node)
        last = _content_end_of_line(text, last - 1) if last > 0 else last
        return [(start, _header_end(doc, node)), (_content_end_of_line(text, doc.s(node)), last)]
    end = _skip_blanks(text, doc.e(node))
    line_end = _content_end_of_line(text, doc.e(node))
    return [(start, end), (line_end, line_end)]


def _slot_spans(doc: _Doc, trail: list, depth: int) -> list[tuple[int, int]]:
    """The value spans of the node ``trail`` reaches at ``depth`` (0: root)."""
    if depth == 0 or doc.root is None:
        return _value_spans(doc, None, 0, doc.root)
    container, idx, node = trail[depth - 1]
    return _value_spans(doc, container, idx, node)


def _named_spans(doc: _Doc, op: Any) -> list[tuple[int, int]]:
    """Where ``op`` may change bytes, by the span rule alone."""
    if isinstance(op, ReplaceBody):
        return [(doc.span.body, len(doc.text))]
    segs = _segments(op.path, op)
    trail, found = _walk(doc, segs)
    if isinstance(op, Unset):
        return _unset_spans(doc, trail) if found == len(segs) else []
    return _slot_spans(doc, trail, found)


def _unset_spans(doc: _Doc, trail: list) -> list[tuple[int, int]]:
    text = doc.text
    container, idx, node = trail[-1]
    parent_depth = len(trail) - 1
    if container.flow_style:
        items = container.value
        start = doc.s(items[idx][0] if isinstance(container, MappingNode) else items[idx])
        end = doc.e(items[idx][1] if isinstance(container, MappingNode) else items[idx])
        if idx + 1 < len(items):
            nxt = items[idx + 1]
            return [(start, doc.s(nxt[0] if isinstance(container, MappingNode) else nxt))]
        if idx > 0:
            prev = items[idx - 1]
            return [(doc.e(prev[1] if isinstance(container, MappingNode) else prev), end)]
        return [(start, end)]
    if len(container.value) == 1 and container is not doc.root:
        return _slot_spans(doc, trail, parent_depth)
    if isinstance(container, SequenceNode):
        dash_line = _line_start(text, doc.s(node))
        while text[_skip_blanks(text, dash_line) : _skip_blanks(text, dash_line) + 1] != "-":
            dash_line = _line_start(text, dash_line - 1)
        return [(dash_line, _check_last_line_end(doc, node))]
    key = container.value[idx][0]
    if _is_empty(node):
        last = _line_end(text, _colon_end(doc, key))
    elif doc.s(node) < doc.e(key):  # an alias
        last = _line_end(text, _colon_end(doc, key))
    else:
        last = _check_last_line_end(doc, node)
    line = _line_start(text, doc.s(key))
    if not text[line : doc.s(key)].strip():
        return [(line, last)]
    # the first pair on a list item's dash line
    end = last
    if idx + 1 < len(container.value):
        nxt = doc.s(container.value[idx + 1][0])
        if not text[last:nxt].strip(" \t"):
            end = nxt
    return [(doc.s(key), end)]


def _final_check(current: _Doc, expected: dict, *, origin: TextOrigin = None) -> str | None:
    """Once per call, a second line behind the per-operation check: the
    values and the body through the reader's own split (``load_frontmatter``),
    compared here without ``_same``. The bytes were checked per operation,
    each against the text it applied to."""
    from ..utils.frontmatter import load_frontmatter

    try:
        # The file with the caller's edit applied: a KB's bytes, with the
        # caller's own among them (``origin``).
        parsed = load_frontmatter(current.text, origin=origin)
    except Exception as e:  # FrontmatterError: the edit broke the YAML
        return f"the reader cannot parse the result ({outside_text(e)})"
    if parsed is None:
        return "the reader finds no frontmatter in the result"
    meta, body = parsed
    got = _plain(meta)
    if not values_equal(got, expected) or not _same_keys(got, expected):
        return "the reader does not read the operations applied"
    if body != current.body.strip():
        return "the reader's body is not what was asked"
    return None


# --- the narrow edit ----------------------------------------------------------


@dataclass(frozen=True)
class _Conv:
    """How this file indents what Pyrite adds: a nested mapping's indent and a
    block list's dash offset, both relative to the parent key."""

    map_indent: int = 2
    seq_offset: int = 0


def _conventions(doc: _Doc) -> _Conv:
    map_indent = seq_offset = None
    for k, v in doc.root.value if doc.root is not None else []:
        if not _is_block(v) or not v.value or doc.s(v) < doc.e(k):
            continue
        if isinstance(v, MappingNode) and map_indent is None:
            map_indent = _col(doc, v.value[0][0]) - _col(doc, k)
        if isinstance(v, SequenceNode) and seq_offset is None:
            try:
                seq_offset = _item_cols(doc, v, 0)[0] - _col(doc, k)
            except OperationRefusedError:
                continue
        if map_indent is not None and seq_offset is not None:
            break
    return _Conv(
        map_indent if map_indent and map_indent > 0 else 2,
        seq_offset if seq_offset is not None and seq_offset >= 0 else 0,
    )


def _narrow_edits(doc: _Doc, op: Any) -> list[tuple[int, int, str]]:
    """The smallest splice that applies ``op``: offsets into ``doc.text``."""
    if isinstance(op, ReplaceBody):
        written = _written_body(doc, op.body)
        return [] if written is None else [(doc.span.body, len(doc.text), written)]
    conv = _conventions(doc)
    segs = _segments(op.path, op)
    if isinstance(op, Set):
        return _set_path(doc, segs, op.value, conv, op)
    if isinstance(op, AddSubkey):
        return _add_subkey(doc, segs, op, conv)
    if isinstance(op, Append):
        return _append(doc, segs, op, conv)
    if isinstance(op, Remove):
        return _remove(doc, segs, op, conv)
    return _unset(doc, segs, op, conv)


def _set_path(doc: _Doc, segs: list, value: Any, conv: _Conv, op: Any) -> list:
    trail, found = _walk(doc, segs)
    if found == len(segs):
        container, idx, node = trail[-1]
        return _set_node(doc, container, idx, node, _data_at(doc.data, segs), value, conv)
    rest = segs[found:]
    if any(isinstance(seg, int) for seg in rest):
        raise OperationRefusedError(
            f"{_show(segs)}: no list item at {_show(segs[: found + 1])}", op
        )
    nested = value
    for seg in reversed(rest[1:]):
        nested = {seg: nested}
    if found == 0:
        return _add_root_key(doc, rest[0], nested, conv)
    container, idx, parent = trail[found - 1]
    if isinstance(parent, MappingNode):
        return _add_pairs(doc, parent, [(rest[0], nested)], conv)
    if _is_null(parent):
        return _set_node(doc, container, idx, parent, None, {rest[0]: nested}, conv)
    raise OperationRefusedError(f"{_show(segs)}: {_show(segs[:found])} is not a mapping", op)


def _add_subkey(doc: _Doc, segs: list, op: AddSubkey, conv: _Conv) -> list:
    if not segs:
        return _set_path(doc, [op.key], op.value, conv, op)
    trail, found = _walk(doc, segs)
    if found < len(segs) or not isinstance(trail[-1][2], MappingNode):
        raise OperationRefusedError(f"no mapping at {_show(segs)} to add {op.key!r} to", op)
    current = _data_at(doc.data, segs)
    if _lookup(current, op.key) is not _MISSING:
        return []  # equal: the model said unchanged; different: the model refused
    return _add_pairs(doc, trail[-1][2], [(op.key, op.value)], conv)


def _append(doc: _Doc, segs: list, op: Append, conv: _Conv) -> list:
    trail, found = _walk(doc, segs)
    if found < len(segs):
        return _set_path(doc, segs, [op.value], conv, op)
    container, idx, node = trail[-1]
    if _is_null(node):
        return _set_node(doc, container, idx, node, None, [op.value], conv)
    if not isinstance(node, SequenceNode):
        raise OperationRefusedError(f"{_show(segs)} is not a list; cannot append to it", op)
    items = node.value
    if node.flow_style:
        hint = _style_tree(items[-1]) if items else None
        new = _emit_flow(op.value, hint)
        if not items:
            return [(doc.s(node) + 1, doc.s(node) + 1, new)]
        end = _end(doc, items[-1])
        return [(end, end, ", " + new)]
    last = len(items) - 1
    dash_col, content_col = _item_cols(doc, node, last)
    lines = _emit_item_lines(op.value, dash_col, content_col, _style_tree(items[last]), conv)
    pos = _item_range(doc, node, last)[1]
    return [(pos, pos, "".join(line + doc.eol for line in lines))]


def _remove(doc: _Doc, segs: list, op: Remove, conv: _Conv) -> list:
    trail, found = _walk(doc, segs)
    if found < len(segs):
        return []
    container, idx, node = trail[-1]
    if not isinstance(node, SequenceNode):
        return []  # the model refused a non-list or found nothing to remove
    current = _data_at(doc.data, segs)
    for i, item in enumerate(current):
        if values_equal(item, op.value):
            return _remove_index(doc, container, idx, node, i, conv)
    return []


def _remove_index(doc: _Doc, container: Node, idx: int, seq: SequenceNode, i: int, conv) -> list:
    if seq.flow_style:
        return _flow_delete(doc, seq.value, [i], _end)
    if len(seq.value) == 1:
        return _replace_fresh(doc, container, idx, seq, [], conv)
    start, end = _item_range(doc, seq, i)
    return [(start, end, "")]


def _unset(doc: _Doc, segs: list, op: Unset, conv: _Conv) -> list:
    trail, found = _walk(doc, segs)
    if found < len(segs):
        return []
    container, idx, _ = trail[-1]
    if isinstance(container, SequenceNode):
        parent, pidx, _ = trail[-2]
        return _remove_index(doc, parent, pidx, container, idx, conv)
    if container is doc.root:
        k, v = container.value[idx]
        start = _line_start(doc.text, doc.s(k))
        return [(start, _own_end(doc, _pair_end(doc, k, v)), "")]
    if container.flow_style:
        return _flow_delete(doc, container.value, [idx], lambda d, p: _pair_end(d, *p))
    if len(container.value) == 1:
        parent, pidx, _ = trail[-2]
        return _replace_fresh(doc, parent, pidx, container, {}, conv)
    return _delete_pairs(doc, container, {idx})


# --- setting a node to a value ------------------------------------------------


def _set_node(doc: _Doc, container: Node, idx: int, node: Node, cur: Any, new: Any, conv) -> list:
    if values_equal(cur, new):
        return []
    if isinstance(new, tuple):
        new = list(new)
    collection = isinstance(new, Mapping | list)
    if isinstance(node, ScalarNode) and not collection and not _is_empty(node):
        return _replace_scalar(doc, node, new, bool(container.flow_style))
    if isinstance(node, MappingNode) and isinstance(new, Mapping) and new:
        return _edit_map(doc, container, idx, node, cur, new, conv)
    if isinstance(node, SequenceNode) and isinstance(new, list) and new:
        return _edit_seq(doc, container, idx, node, cur, new, conv)
    if isinstance(node, MappingNode | SequenceNode) and node.flow_style and collection:
        return [(doc.s(node), doc.e(node), _emit_flow(new, None))]
    return _replace_fresh(doc, container, idx, node, new, conv)


def _style(node: Node) -> str | None:
    return node.style if isinstance(node, ScalarNode) else None


def _style_tree(node: Node) -> Any:
    """The quoting styles a neighbour item was written with, in its shape.

    A scalar's style; a mapping's styles by key; a sequence's by position. An
    appended item is spelled like the item beside it (ADR-0042 decision 2),
    and that used to stop at the item's own node: `_style` answers ``None``
    for a mapping, so `- target: "foo"` got a bare `- target: bar` (#1023).
    A key the neighbour does not have, or a value whose spelling would not
    read back, falls to the emitter's own rule (`_emit_scalar`).
    """
    if isinstance(node, ScalarNode):
        return node.style
    if isinstance(node, MappingNode):
        # keyed by the loaded key (`1`, not the text "1"): emitters look values up by it
        return {
            loaded: _style_tree(value)
            for key, value in node.value
            if (loaded := _node_key(key)) is not _MISSING
        }
    if isinstance(node, SequenceNode):
        return [_style_tree(value) for value in node.value]
    return None


def _scalar_edit(doc: _Doc, node: Node, new_text: str, flow: bool) -> list:
    """Replace an inline scalar's text. A trailing comment keeps its bytes; it
    keeps its column when the new value fits before it, and otherwise its gap."""
    start, end = doc.s(node), _end(doc, node)
    text = doc.text
    if not flow and "\n" not in text[start:end] and "\n" not in new_text:
        rest = text[end : _content_end_of_line(text, end)]
        comment = rest.lstrip(" ")
        if comment.startswith("#") and len(rest) > len(comment):
            gap = len(rest) - len(comment)
            line = _line_start(text, start)
            comment_col = end - line + gap
            new_end_col = start - line + len(new_text)
            new_gap = comment_col - new_end_col if new_end_col + 1 <= comment_col else gap
            return [(start, end + gap, new_text + " " * new_gap)]
    return [(start, end, new_text)]


def _block_body_range(doc: _Doc, node: ScalarNode) -> tuple[int, int]:
    """A block scalar's content: from the end of its header line (the header's
    line ending included) to the end of its last content line (a keep
    scalar's last blank line), before that line's ending."""
    text = doc.text
    start = _content_end_of_line(text, doc.s(node))
    end = _end(doc, node)
    if _keeps(doc, node):
        end = _content_end_of_line(text, end - 1) if end > start else start
    return start, max(start, end)


def _replace_scalar(doc: _Doc, node: ScalarNode, new: Any, flow: bool) -> list:
    if not _is_block_scalar(node):
        # An empty string can only be spelled quoted (`""`, `''`): its quotes
        # were forced, not the author's choice, so the value filling it
        # follows the plain rule (#86: a create writes a declared field left
        # empty as `""`). A non-empty quoted scalar keeps its quotes.
        style = None if node.style in ("'", '"') and node.value == "" else node.style
        return _scalar_edit(doc, node, _emit_scalar(new, style, node.tag, flow), flow)
    body_start, body_end = _block_body_range(doc, node)
    header = (doc.s(node), _header_end(doc, node))
    if isinstance(new, str):
        indent, parent = _block_indents(doc, node)
        explicit = any(ch.isdigit() for ch in _header(doc, node))
        for style in (node.style, "|"):
            block = _emit_block_scalar(
                new, style, indent, parent, explicit, doc.eol, _keeps(doc, node)
            )
            if block is not None:
                head, body = block
                return [(header[0], header[1], head), (body_start, body_end, body)]
    return [
        (header[0], header[1], _emit_scalar(new, None, None, flow)),
        (body_start, body_end, ""),
    ]


def _block_indents(doc: _Doc, node: ScalarNode) -> tuple[int, int]:
    """(content indent, parent indent) of a block scalar."""
    text = doc.text
    line = _line_start(text, doc.s(node))
    head = text[line : doc.s(node)]
    parent = len(head) - len(head.lstrip(" "))
    if head.strip().startswith("-"):  # an item: the content sits past the dash
        parent = head.index("-")
    digits = "".join(ch for ch in _header(doc, node) if ch.isdigit())
    if digits:
        return parent + int(digits), parent
    pos = _line_end(text, doc.s(node))
    end = doc.e(node)
    while pos < end:
        line_end = _line_end(text, pos)
        content = text[pos:line_end]
        if content.strip():
            return len(content) - len(content.lstrip(" ")), parent
        pos = line_end
    return parent + 2, parent


def _edit_map(doc, container, idx, node: MappingNode, cur: Mapping, new: Mapping, conv) -> list:
    """Set a mapping to a new mapping key by key: the file's keys the new
    value keeps are set in place, the others are deleted, new keys are added
    at the end. A key of the new value names the file's key it equals with
    the same type (a string ``"true"`` is not the bool ``true``)."""
    edits: list = []
    deleted: set[int] = set()
    kept: dict = {}
    for i, (k, v) in enumerate(node.value):
        key = _node_key(k)
        hit = _MISSING if key is _MISSING else _exact(new, key)
        if hit is _MISSING:
            deleted.add(i)
            continue
        kept[hit] = None
        edits += _set_node(doc, node, i, v, cur[_exact(cur, key)], new[hit], conv)
    if len(deleted) == len(node.value):
        if node.flow_style:
            return [(doc.s(node), doc.e(node), _emit_flow(new, None))]
        return _replace_fresh(doc, container, idx, node, new, conv)
    if deleted:
        if node.flow_style:
            edits += _flow_delete(doc, node.value, sorted(deleted), lambda d, p: _pair_end(d, *p))
        else:
            edits += _delete_pairs(doc, node, deleted)
    # a new key is one the file does not have, compared by value under the
    # key rule; never by identity (round 2: only one-character strings are
    # interned, so ``id`` made every longer key look new and duplicated it)
    added = [(k, v) for k, v in new.items() if _exact(kept, k) is _MISSING]
    if added:
        edits += _add_pairs(doc, node, added, conv)
    return edits


def _delete_pairs(doc: _Doc, node: MappingNode, deleted: set[int]) -> list:
    """Each deleted pair's own lines. A first pair that shares its line with a
    list dash (``- target: x``) is cut from its key to the end of its last line,
    and through the next key's indentation when only spaces lie between, so
    that a comment line between it and the next key stays."""
    text = doc.text
    ranges = []
    pairs = node.value
    for i in sorted(deleted):
        k, v = pairs[i]
        line = _line_start(text, doc.s(k))
        end = _own_end(doc, _pair_end(doc, k, v))
        if text[line : doc.s(k)].strip():
            start = doc.s(k)
            if i + 1 < len(pairs) and not text[end : doc.s(pairs[i + 1][0])].strip(" \t"):
                end = doc.s(pairs[i + 1][0])
        else:
            start = line
        ranges.append([start, end])
    merged: list[list[int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end, "") for start, end in merged]


def _add_pairs(doc: _Doc, node: MappingNode, pairs: list, conv: _Conv) -> list:
    if node is doc.root:
        return [e for key, value in pairs for e in _add_root_key(doc, key, value, conv)]
    if node.flow_style:
        new = ", ".join(f"{_emit_key(k, True)}: {_emit_flow(v, None)}" for k, v in pairs)
        if not node.value:
            return [(doc.s(node) + 1, doc.s(node) + 1, new)]
        end = _pair_end(doc, *node.value[-1])
        return [(end, end, ", " + new)]
    col = _col(doc, node.value[0][0])
    pos = _own_end(doc, _pair_end(doc, *node.value[-1]))
    lines = [line for k, v in pairs for line in _emit_pair_lines(k, v, col, conv)]
    return [(pos, pos, "".join(line + doc.eol for line in lines))]


def _add_root_key(doc: _Doc, key: Any, value: Any, conv: _Conv) -> list:
    """A new top-level key goes on the last line of the frontmatter."""
    pos = doc.span.end
    lines = _emit_pair_lines(key, value, 0, conv)
    return [(pos, pos, "".join(line + doc.eol for line in lines))]


def _edit_seq(doc, container, idx, node: SequenceNode, cur: list, new: list, conv) -> list:
    """Reduce a set of a whole list to item edits: items equal in order are
    kept byte for byte (an LCS under decision 3 equality, after the common
    head and tail); paired items of the same kind are set in place; the rest
    are deleted or inserted."""
    items = node.value
    plan = _plan(cur, new)
    if plan is None:  # nothing kept: write the list afresh, in its own style
        if node.flow_style:
            # a fresh rewrite copies nothing from a neighbour: `_style_tree` of
            # item 0 would be the styles one level down; keep only the scalar style
            hint = _style(items[0]) if items else None
            return [(doc.s(node), doc.e(node), _emit_flow(new, hint))]
        return _replace_fresh(doc, container, idx, node, new, conv)
    replaces, deletes, inserts, first_kept = plan
    edits: list = []
    for i, j in replaces.items():
        edits += _set_node(doc, node, i, items[i], cur[i], new[j], conv)
    if node.flow_style:
        edits += _flow_delete(doc, items, deletes, _end)
        for anchor, js in inserts:
            ref = items[first_kept if anchor is None else anchor]
            text = ", ".join(_emit_flow(new[j], _style_tree(ref)) for j in js)
            if anchor is None:
                edits.append((doc.s(ref), doc.s(ref), text + ", "))
            else:
                end = _end(doc, ref)
                edits.append((end, end, ", " + text))
        return edits
    for i in deletes:
        start, end = _item_range(doc, node, i)
        edits.append((start, end, ""))
    for anchor, js in inserts:
        ref = first_kept if anchor is None else anchor
        start, end = _item_range(doc, node, ref)
        dash_col, content_col = _item_cols(doc, node, ref)
        lines = [
            line
            for j in js
            for line in _emit_item_lines(
                new[j], dash_col, content_col, _style_tree(items[ref]), conv
            )
        ]
        pos = start if anchor is None else end
        edits.append((pos, pos, "".join(line + doc.eol for line in lines)))
    return edits


def _plan(old: list, new: list):
    """(replaces {old: new}, deletes [old], inserts [(anchor old or None, [new])],
    first kept old index), or None when no old item is kept."""
    n, m = len(old), len(new)
    head = 0
    while head < min(n, m) and values_equal(old[head], new[head]):
        head += 1
    tail = 0
    while tail < min(n, m) - head and values_equal(old[n - 1 - tail], new[m - 1 - tail]):
        tail += 1
    mid_old, mid_new = old[head : n - tail], new[head : m - tail]
    matches = [(i, i) for i in range(head)]
    matches += [(head + i, head + j) for i, j in _lcs(mid_old, mid_new)]
    matches += [(n - tail + i, m - tail + i) for i in range(tail)]
    replaces: dict[int, int] = {}
    deletes: list[int] = []
    inserts: list[tuple[int | None, list[int]]] = []
    last_kept: int | None = None
    pi = pj = -1
    for mi, mj in [*matches, (n, m)]:
        olds, news = list(range(pi + 1, mi)), list(range(pj + 1, mj))
        k = 0
        while k < min(len(olds), len(news)) and _same_kind(old[olds[k]], new[news[k]]):
            replaces[olds[k]] = news[k]
            last_kept = olds[k]
            k += 1
        deletes += olds[k:]
        if news[k:]:
            inserts.append((last_kept, news[k:]))
        if mi < n:
            last_kept = mi
        pi, pj = mi, mj
    kept = sorted(set(replaces) | {mi for mi, _ in matches})
    if not kept:
        return None
    return replaces, deletes, inserts, kept[0]


def _lcs(old: list, new: list) -> list[tuple[int, int]]:
    n, m = len(old), len(new)
    if not n or not m:
        return []
    lcs = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if values_equal(old[i], new[j]):
                lcs[i][j] = lcs[i + 1][j + 1] + 1
            else:
                lcs[i][j] = max(lcs[i + 1][j], lcs[i][j + 1])
    matches = []
    i = j = 0
    while i < n and j < m:
        if values_equal(old[i], new[j]) and lcs[i][j] == lcs[i + 1][j + 1] + 1:
            matches.append((i, j))
            i, j = i + 1, j + 1
        elif lcs[i + 1][j] >= lcs[i][j + 1]:
            i += 1
        else:
            j += 1
    return matches


def _same_kind(a: Any, b: Any) -> bool:
    if isinstance(a, Mapping) or isinstance(b, Mapping):
        return isinstance(a, Mapping) and isinstance(b, Mapping)
    if isinstance(a, list) or isinstance(b, list):
        return False
    return True


def _flow_delete(doc: _Doc, items: list, deletes: list[int], end_of) -> list:
    """Delete runs of items from a flow collection with one separator each."""
    edits = []
    n = len(items)

    def start_of(item):
        return doc.s(item[0]) if isinstance(item, tuple) else doc.s(item)

    def stop_of(item):
        return end_of(doc, item)

    runs: list[list[int]] = []
    for i in sorted(deletes):
        if runs and runs[-1][-1] == i - 1:
            runs[-1].append(i)
        else:
            runs.append([i])
    for run in runs:
        a, b = run[0], run[-1]
        if b + 1 < n:
            edits.append((start_of(items[a]), start_of(items[b + 1]), ""))
        elif a > 0:
            edits.append((stop_of(items[a - 1]), stop_of(items[b]), ""))
        else:
            edits.append((start_of(items[a]), stop_of(items[b]), ""))
    return edits


def _replace_fresh(doc: _Doc, container: Node, idx: int, node: Node, new: Any, conv) -> list:
    """Write a value whose shape changed (a scalar becomes a list, a list
    becomes empty) afresh at the node's place. Only the value's own bytes
    change: its key line, and a comment on it, stay."""
    text, eol = doc.text, doc.eol
    if container.flow_style:
        return [(doc.s(node), _end(doc, node), _emit_flow(new, None))]
    inline = _is_inline(new)
    old_block = _is_block(node)
    if isinstance(container, MappingNode):
        key = container.value[idx][0]
        colon = _colon_end(doc, key)
        key_line_end = _content_end_of_line(text, colon)
        step = conv.map_indent if isinstance(new, Mapping) else conv.seq_offset
        if _is_block_scalar(node):
            body_start, body_end = _block_body_range(doc, node)
            head = (doc.s(node), _header_end(doc, node))
            if inline:
                return [(head[0], head[1], _emit_inline(new, None)), (body_start, body_end, "")]
            lines = _emit_block(new, _col(doc, key) + step, conv)
            return [(colon, head[1], ""), (body_start, body_end, eol + eol.join(lines))]
        if inline:
            value = _emit_inline(new, _style(node))
            if _is_empty(node):
                return [(colon, colon, " " + value)]
            if old_block:
                # the new value goes after the colon; the key line, and a
                # comment on it, stay; the old lines go
                return [
                    (colon, colon, " " + value),
                    (_line_end(text, colon), _own_end(doc, _end(doc, node)), ""),
                ]
            return _scalar_edit(doc, node, value, False)
        lines = _emit_block(new, _col(doc, key) + step, conv)
        if old_block:
            first = _line_start(text, doc.s(node))
            return [(first, _own_end(doc, _end(doc, node)), "".join(x + eol for x in lines))]
        if _is_empty(node):
            return [(key_line_end, key_line_end, eol + eol.join(lines))]
        end = _end(doc, node)
        at = _content_end_of_line(text, end)
        return [(colon, end, ""), (at, at, eol + eol.join(lines))]
    # an item of a block sequence
    col = _col(doc, node)
    if _is_block_scalar(node):
        body_start, body_end = _block_body_range(doc, node)
        head = (doc.s(node), _header_end(doc, node))
        if inline:
            return [(head[0], head[1], _emit_inline(new, None)), (body_start, body_end, "")]
        lines = _emit_block(new, col, conv)
        first = lines[0][col:] + "".join(eol + x for x in lines[1:])
        return [(head[0], head[1], first), (body_start, body_end, "")]
    end = _content_end_of_line(text, _end(doc, node) - 1) if old_block else _end(doc, node)
    if inline:
        return [(doc.s(node), end, _emit_inline(new, _style(node)))]
    lines = _emit_block(new, col, conv)
    return [(doc.s(node), end, lines[0][col:] + "".join(eol + x for x in lines[1:]))]


# --- the widen (decision 2): rebuild one top-level key item-wise ---------------


def _widen_edits(doc: _Doc, op: Any, expected: dict) -> list | None:
    """Rebuild the touched top-level value, copying every unchanged item's
    bytes from the file and emitting only what changed. None when there is no
    item-wise form (a new key, an unset key, a scalar, the body)."""
    top = _top_key(op)
    if top is None or doc.root is None:
        return None
    idx = _key_index(doc.root, top)
    new_key = _lookup(expected, top)
    old_key = _lookup(doc.data, top)
    if idx is None or new_key is _MISSING or old_key is _MISSING:
        return None
    _, node = doc.root.value[idx]
    if not isinstance(node, MappingNode | SequenceNode):
        return None
    old, new = doc.data[old_key], expected[new_key]
    conv = _conventions(doc)
    text = doc.text
    if node.flow_style and isinstance(node, SequenceNode) and isinstance(new, list):
        kept, used = {}, 0  # new index -> old index, copied by bytes
        for j, item in enumerate(new):
            for i in range(used, len(node.value)):
                if values_equal(old[i], item):
                    kept[j] = i
                    used = i + 1
                    break
        pieces = []
        for j, item in enumerate(new):
            if j in kept:
                pieces.append(text[doc.s(node.value[kept[j]]) : _end(doc, node.value[kept[j]])])
                continue
            # a new item is spelled like the kept item before it (else after it),
            # as the narrow path does; with none kept the list is fresh: no style
            before = [kept[k] for k in kept if k < j]
            after = [kept[k] for k in kept if k > j]
            near = before[-1] if before else after[0] if after else None
            style = None if near is None else _style_tree(node.value[near])
            pieces.append(_emit_flow(item, style))
        return [(doc.s(node), doc.e(node), "[" + ", ".join(pieces) + "]")]
    if not _is_block(node) or not new or not isinstance(new, Mapping | list):
        return None
    if isinstance(node, SequenceNode) and isinstance(new, list):
        return _widen_seq(doc, node, old, new, conv)
    if isinstance(node, MappingNode) and isinstance(new, Mapping):
        return _widen_map(doc, node, old, new, conv)
    return None


def _widen_map(doc: _Doc, node: MappingNode, old: Mapping, new: Mapping, conv) -> list:
    """The mapping rebuilt in the file's order: each kept pair's bytes, and
    the lines between pairs, copied; a changed pair emitted; new keys last."""
    text, eol = doc.text, doc.eol
    col = _col(doc, node.value[0][0])
    region_start = _line_start(text, doc.s(node.value[0][0]))
    chunks: list[str] = []
    kept: dict = {}
    prev = region_start
    for k, v in node.value:
        start = _line_start(text, doc.s(k))
        end = _own_end(doc, _pair_end(doc, k, v))
        chunks.append(text[prev:start])  # the lines between pairs stay
        prev = end
        key = _node_key(k)
        hit = _MISSING if key is _MISSING else _exact(new, key)
        if hit is _MISSING:
            continue  # deleted
        kept[hit] = None
        if values_equal(old[_exact(old, key)], new[hit]):
            chunks.append(text[start:end])
        else:
            chunks.append("".join(x + eol for x in _emit_pair_lines(hit, new[hit], col, conv)))
    for k, v in new.items():
        if _exact(kept, k) is _MISSING:
            chunks.append("".join(x + eol for x in _emit_pair_lines(k, v, col, conv)))
    return [(region_start, prev, "".join(chunks))]


def _widen_seq(doc: _Doc, node: SequenceNode, old: list, new: list, conv) -> list:
    """The list rebuilt in the file's order: each kept item's bytes, and the
    lines between items, copied; a changed or new item emitted where the
    alignment of old and new (``_plan``) puts it."""
    text, eol = doc.text, doc.eol
    items = node.value
    region_start = _item_range(doc, node, 0)[0]
    dash_col, content_col = _item_cols(doc, node, 0)

    def emit(values: list, ref: int | None) -> str:
        # the item the new ones go beside, as `_edit_seq` spells them (#1023);
        # None for a fresh rewrite, which has no neighbour
        style = None if ref is None else _style_tree(items[ref])
        return "".join(
            x + eol for v in values for x in _emit_item_lines(v, dash_col, content_col, style, conv)
        )

    plan = _plan(old, new)
    if plan is None:
        end = _item_range(doc, node, len(items) - 1)[1]
        return [(region_start, end, emit(new, None))]
    replaces, deletes, inserts, first_kept = plan
    after = dict(inserts)
    chunks: list[str] = []
    prev = region_start
    for i in range(len(items)):
        start, end = _item_range(doc, node, i)
        chunks.append(text[prev:start])  # the lines between items stay
        prev = end
        if i == first_kept and None in after:
            chunks.append(emit([new[j] for j in after[None]], first_kept))
        if i in replaces:
            chunks.append(emit([new[replaces[i]]], i))
        elif i not in deletes:
            chunks.append(text[start:end])
        if i in after:
            chunks.append(emit([new[j] for j in after[i]], i))
    return [(region_start, prev, "".join(chunks))]


# --- the emitter: bytes for new values only -----------------------------------


def _is_inline(value: Any) -> bool:
    return not isinstance(value, Mapping | list | tuple) or not value


def _emit_inline(value: Any, style: str | None) -> str:
    if isinstance(value, Mapping):
        return "{}"
    if isinstance(value, list | tuple):
        return "[]"
    return _emit_scalar(value, style, None, False)


def _emit_pair_lines(key: Any, value: Any, col: int, conv: _Conv, style: Any = None) -> list[str]:
    pad = " " * col
    name = _emit_key(key, False)
    if _is_inline(value):
        return [f"{pad}{name}: {_emit_inline(value, style)}"]
    step = conv.map_indent if isinstance(value, Mapping) else conv.seq_offset
    return [f"{pad}{name}:", *_emit_block(value, col + step, conv, style)]


def _emit_block(value: Any, col: int, conv: _Conv, style: Any = None) -> list[str]:
    """A non-empty mapping or list in block style, its first line at ``col``.

    ``style`` is a neighbour's `_style_tree`, matched by key or position: its
    quoting is copied where the value can carry it (#1023).
    """
    if isinstance(value, Mapping):
        return [
            line
            for key, item in value.items()
            for line in _emit_pair_lines(
                key, item, col, conv, style.get(key) if isinstance(style, Mapping) else None
            )
        ]
    return [
        line
        for i, item in enumerate(value)
        for line in _emit_item_lines(
            item,
            col,
            col + 2,
            style[i] if isinstance(style, list) and i < len(style) else None,
            conv,
        )
    ]


def _emit_item_lines(item: Any, dash_col: int, content_col: int, style, conv) -> list[str]:
    lead = " " * dash_col + "-" + " " * max(1, content_col - dash_col - 1)
    if _is_inline(item):
        return [lead + _emit_inline(item, style)]
    lines = _emit_block(item, content_col, conv, style)
    return [lead + lines[0][content_col:], *lines[1:]]


def _flow_item_style(style: Any, i: int) -> Any:
    """The style for item ``i`` of a flow list: a neighbour's tree is matched by
    position; a plain scalar style applies to every item, as it always has."""
    if isinstance(style, list):
        return style[i] if i < len(style) else None
    return style if isinstance(style, str) else None


def _emit_flow(value: Any, style: Any) -> str:
    if isinstance(value, Mapping):
        inner = ", ".join(
            f"{_emit_key(k, True)}: "
            f"{_emit_flow(v, style.get(k) if isinstance(style, Mapping) else None)}"
            for k, v in value.items()
        )
        return "{" + inner + "}"
    if isinstance(value, list | tuple):
        return (
            "["
            + ", ".join(_emit_flow(v, _flow_item_style(style, i)) for i, v in enumerate(value))
            + "]"
        )
    return _emit_scalar(value, style if isinstance(style, str) else None, None, True)


def _emit_key(key: Any, flow: bool) -> str:
    """A key as written. A string key is always written so that it loads as
    that string: ``true``, ``null`` or ``1`` as a new key is quoted."""
    if not isinstance(key, str):
        return _emit_scalar(key, None, None, flow)
    # a key at column 0 spelled like a document marker would end the
    # frontmatter for a tool that splits on a line starting with --- or ...
    marker = key.startswith(("---", "..."))
    if (
        key
        and not marker
        and key == key.strip()
        and _printable(key)
        and not _is_yaml11_ambiguous(key)
    ):
        probe = f"{{{key}: 0}}" if flow else f"{key}: 0"
        try:
            loaded = _yaml().load(probe)
        except YAMLError:
            loaded = None
        if isinstance(loaded, Mapping) and len(loaded) == 1:
            got = next(iter(loaded))
            if type(got) is str and got == key:
                return key
    return _double(key)


def _emit_scalar(value: Any, style: str | None, tag: str | None, flow: bool) -> str:
    """One scalar, in ``style`` where it can be. A string a YAML 1.1 reader
    would misread is never written bare (decision 6)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(int(value))
    if isinstance(value, float):
        return _emit_float(value)
    if isinstance(value, datetime):
        # The house spelling of a timestamp the model made (a create's
        # ``created_at``): a space before the time, as ruamel's dumper wrote
        # it. A timestamp that replaces one, or that a caller spelled, comes
        # as ``TimestampText`` and keeps that spelling. Both forms read as one
        # YAML timestamp; the index row holds ``isoformat()`` whatever the
        # file says (``crud.temporal_text``).
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, TimestampText):
        if style in ("'", '"'):
            return _emit_scalar(str(value), style, tag, flow)
        if _plain_ok(value, flow, timestamp=True):
            return str(value)
        return _double(value)
    if isinstance(value, QuotedText) and style != "'":
        return _double(value)
    if style == "'" and _single_ok(value):
        return "'" + value.replace("'", "''") + "'"
    if style == '"' or style == "'":
        return _double(value)
    if _plain_ok(value, flow, timestamp=bool(tag and tag.endswith(":timestamp"))):
        return value
    return _double(value)


def _emit_float(value: float) -> str:
    """A float both YAML 1.2 and YAML 1.1 read as a float: 1.1 needs a dot
    (``1e+20`` is a string there), so ``1.0e+20``."""
    if math.isnan(value):
        return ".nan"  # NaN equals NaN here (_scalar_eq), so it can be written (#749)
    if math.isinf(value):
        return ".inf" if value > 0 else "-.inf"
    text = repr(float(value))
    if "e" in text and "." not in text:
        mantissa, exponent = text.split("e")
        text = f"{mantissa}.0e{exponent}"
    return text


def _printable(value: str) -> bool:
    """No character a YAML reader would not take bare: control characters,
    NEL, the line and paragraph separators, a BOM."""
    return not any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F or ch in "  ﻿" for ch in value)


def _plain_ok(value: str, flow: bool, timestamp: bool) -> bool:
    """Does ``value`` written bare read back as itself under YAML 1.2, and not
    as anything else under YAML 1.1? A string written over a date may stay
    bare when it reads back as that same date (decision 3)."""
    if not value or value != value.strip() or not _printable(value):
        return False
    if _is_yaml11_ambiguous(value):
        return False
    try:
        loaded = _yaml().load(f"k: [{value}]" if flow else f"k: {value}")
    except (YAMLError, ValueError):
        return False
    if not isinstance(loaded, Mapping) or list(loaded) != ["k"]:
        return False
    got = loaded["k"]
    if flow:
        if not isinstance(got, list) or len(got) != 1:
            return False
        got = got[0]
    if isinstance(got, str):
        return type(got) is str and got == value
    if not (timestamp and isinstance(got, date)):
        return False
    # A caller's own spelling of a timestamp (`TimestampText`) is bare whenever
    # the loader reads it as one: `+5`, `+5:30` or a one-digit day are YAML's
    # timestamp too, though not `fromisoformat`'s (#991). A plain string
    # written over a date stays bare only when it reads back as that same
    # instant (decision 3).
    return isinstance(value, TimestampText) or values_equal(got, value)


def _single_ok(value: str) -> bool:
    return _printable(value)


_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\t": "\\t", "\r": "\\r", "\0": "\\0"}


def _double(value: str) -> str:
    out = []
    for ch in value:
        if ch in _ESCAPES:
            out.append(_ESCAPES[ch])
        elif ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F or ch in "  ﻿":
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _emit_block_scalar(
    value: str, style: str, indent: int, parent: int, explicit: bool, eol: str, was_keep: bool
) -> tuple[str, str] | None:
    """``value`` as a literal (``|``) or folded (``>``) block scalar whose
    content lines sit at ``indent``: (the header, the body that replaces the
    old content). None when it needs a form this does not write: a control
    character, a folded line that starts with a space, keep chomping where the
    old scalar did not keep (blank lines after it would become content)."""
    if not _printable(value.replace("\n", "").replace("\t", "")):
        return None
    stripped = value.rstrip("\n")
    trailing = len(value) - len(stripped)
    if trailing > 1 and not was_keep:
        return None
    chomp = "-" if trailing == 0 else ("" if trailing == 1 else "+")
    if not stripped:
        return None
    parts = stripped.split("\n")
    needs_indicator = parts[0][:1] in (" ", "\t")
    if parts[0][:1] == "\t":
        return None
    if style == ">":
        if any(p[:1] in (" ", "\t") for p in parts) or not parts[0]:
            return None
        lines = [parts[0]]
        empties = 0
        for part in parts[1:]:
            if not part:
                empties += 1
                continue
            lines += [""] * (empties + 1) + [part]
            empties = 0
        parts = lines
    if was_keep and trailing <= 1:
        pass  # the old trailing blank lines are inside the replaced range
    parts = parts + [""] * max(0, trailing - 1)
    indicator = ""
    if needs_indicator or explicit:
        step = indent - parent
        if not 1 <= step <= 9:
            return None
        indicator = str(step)
    body = eol + eol.join((" " * indent + p) if p else "" for p in parts)
    return f"{style}{indicator}{chomp}", body


def _written_body(doc: _Doc, new: str) -> str | None:
    """The body text a ReplaceBody writes, or None when it changes nothing."""
    old = doc.body
    new_n = new.replace("\r\n", "\n")
    if new_n.strip() == old.replace("\r\n", "\n").strip():
        return None
    pos = 0
    while True:
        nl = old.find("\n", pos)
        if nl < 0 or old[pos:nl].strip():
            break
        pos = nl + 1
    lead = old[:pos]
    lines = new_n.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    core = "\n".join(lines).rstrip()
    if doc.eol == "\r\n":
        core = core.replace("\n", "\r\n")
    trail = old[len(old.rstrip()) :] if old.strip() else doc.eol
    return lead + core + trail
