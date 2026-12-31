#!/usr/bin/env python3
"""Run the KB format conformance suite against one tool's adapter (ADR-0055 decision 8).

    python3 conformance/run.py --adapter <executable> --level L0|L0+ [--fixture NAME]
                               [--known-gaps FILE] [--json FILE] [--verbose]
    python3 conformance/run.py --adapter <executable> --level L2,Q,O3,O4 [--vector CASE]

Stdlib only. It imports nothing from Pyrite and parses no YAML: it compares the
adapter's answers and the bytes it writes with the goldens under ``expected/``.
``ADAPTER.md`` specifies the adapter protocol and ``README.md`` the layout.

L0 (read), per fixture:

* ``<fixture>/manifest``: every declaration the manifest marks ``accepted``
  keeps to ``meta-lists.json`` (the never-meta list, ADR-0055 3a.2, and the
  closed split lists, 3a.3). A known-gaps line cannot excuse this case: a
  fixture may not rely on a declaration the contract refuses.
* ``<fixture>/list``: the entry files the tool lists are the manifest's, and
  none of its ``not_entries`` (which ``<fixture>/manifest`` checks exist in
  the fixture and are not also entries).
* ``<fixture>/<path>:id|type|frontmatter|body|links`` (or ``:refuse``): the
  tool's read of each entry file against the manifest.
* ``<fixture>/meta-deleted``: the same reads with ``.kb/meta/`` deleted are
  equal to the reads with it present (ADR-0055 decision 1's invariant, 8.2):
  answer against answer, aspect by aspect, so a known gap in an aspect does
  not hide a difference between the two passes.
* ``<fixture>/declarations`` and ``<fixture>/declarations:<scope>:<path>``:
  the tool reports the declarations the manifest lists, and answers each as
  the manifest expects. ``<fixture>/defaults:<type>``: for each type the
  manifest lists in ``defaults_types``, the tool expands ``meta_fields:
  defaults`` to exactly ``meta-lists.json``'s ``defaults`` for that type
  (3a.1).

L0+ also runs pin on a fresh copy. Only the pinned bytes against the manifest
(:value) can be a gap. Writing the reader's own id as one last line, preserving
all reads, and leaving every other file alone are unconditional.

And once per run, ``hash/<vector>``: each ``meta/hash/`` vector's JCS bytes are
the canonical form of its JSON value and its ``value_hash`` is their SHA-256;
``filename/<vector>``: each ``meta/filename/`` vector's answer is the one
ADR-0055 3.2's naming rule gives; ``parse/<vector>``, ``convert/<vector>`` and
``inline/<vector>``: a vector in README.md's shape (a tool's own tests read
it); ``rebuild/<vector>``: the same, and ``rebuild/<vector>:meta``: the tool's
``meta`` for a one-entry KB built from the vector (its entry, a ``kb.yaml``
declaring its ``declared`` list, its ledger under ``.kb/meta/``) equals the
vector's ``expected``, ``fields`` exactly and the lists as sets (ADR-0055 3a.9,
#2652). A file there that is not a vector fails as its own case; a dotfile
there (``.DS_Store``) is skipped. None of these, nor ``<fixture>/manifest`` nor
``<fixture>/meta-deleted``, can be a known gap, except
``rebuild/<vector>:meta``: a tool's disagreement with a vector's values.

The operation levels (ADR-0061) ask a running engine instead: L2 (writes), Q
(protocol queries), O3 (refusals) and O4 (authorization), each a folder of
vectors under ``operations/``. A vector is a list of requests, each with its
caller, the answer it must get and, for every file of the KBs, the bytes it must
leave. ``<level>/<vector>`` is its case; a row of the authorization matrix is
``O4/<vector>/<operation>``. A request the tool answers "not supported" makes
its case UNSUP: a gap, counted apart, never a pass.

A failing case named in the known-gaps file (``<case>  #<issue>``) is reported
as GAP and does not fail the run; a listed case that passes, or that no longer
exists, fails it, so the list only shrinks.

Exit status: 0 when no case fails, 1 when one does, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import decimal
import functools
import hashlib
import json
import math
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
LEVELS_HERE = ("L0", "L0+")
LEVELS_LATER = {"L1": "#2580", "L3": "#2582"}
ADAPTER_TIMEOUT = 120  # seconds, per adapter call
REBUILD_WORKERS = 4  # rebuild/ vectors read at once (#2652)
READ_ASPECTS = ("id", "type", "frontmatter", "body", "links")
#: A read's optional ``meta`` answer (ADAPTER.md): graded where the manifest
#: has ``meta`` (and, for the ``meta-deleted`` pass, ``meta_deleted``).
META_KEYS = ("fields", "unknown", "current", "history", "stale", "orphaned", "duplicates", "both")
#: The vector classes under ``meta/``: graded once per run, never a known gap.
VECTOR_CLASSES = ("hash/", "filename/", "parse/", "rebuild/", "convert/", "inline/")
GAP_LINE = re.compile(r"(?P<case>\S+)\s+(?P<issue>#\d+)(?:\s.*)?")
# A field name is an identifier in any script (a letter or `_`, then letters,
# digits, `_` or `-`): the contract does not restrict field names to ASCII.
_SEGMENT = re.compile(r"(?P<name>[^\W\d][\w-]*)(?P<brackets>\[(?P<index>\d*)\])?")


class AdapterError(Exception):
    """The adapter failed: a non-zero exit, no JSON, or a timeout."""


# --------------------------------------------------------------------------
# meta-lists.json and the declaration check (ADR-0055 3a.2, 3a.3, 3a.5)
# --------------------------------------------------------------------------


def load_meta_lists(path: Path) -> tuple[frozenset[str], dict[str, frozenset[str]]]:
    """The never-meta keys and the split lists. A split list may be for any
    list, never-meta or not: core has two, and a plugin may define one for any
    list in its own types, never for core's (3a.3)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    never = data["never_meta"]
    splits = data["split_lists"]
    if not isinstance(never, list) or not all(isinstance(k, str) for k in never):
        raise ValueError(f"{path}: never_meta must be a list of strings")
    if not isinstance(splits, dict):
        raise ValueError(f"{path}: split_lists must be an object")
    for field, keys in splits.items():
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise ValueError(f"{path}: split_lists.{field} must be a list of strings")
    return frozenset(never), {f: frozenset(k) for f, k in splits.items()}


def load_defaults(path: Path) -> dict:
    """``meta_fields: defaults`` expanded per type, from ``meta-lists.json``
    (ADR-0055 3a.1): a function of the type name, every type's list plus the
    type's own additions. Returns ``{"every_type": [...], "types": {t: [...]},
    "writer_names": [...]}`` with sorted lists; :func:`expand_defaults` answers
    for one type. A file whose ``defaults`` is malformed raises ``ValueError``."""
    data = json.loads(path.read_text(encoding="utf-8"))["defaults"]
    for key in ("every_type", "types", "writer_names", "sub_keys"):
        if key not in data:
            raise ValueError(f"{path}: defaults.{key} is missing")
    every, types, writers = data["every_type"], data["types"], data["writer_names"]
    named = (
        ("every_type", every),
        ("writer_names", writers),
        *((f"types.{t}", k) for t, k in types.items()),
    )
    for name, keys in named:
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise ValueError(f"{path}: defaults.{name} must be a list of strings")
    sub_keys = data["sub_keys"]
    if not isinstance(sub_keys, dict):
        raise ValueError(f"{path}: defaults.sub_keys must be an object")
    if sub_keys:
        raise ValueError(
            f"{path}: defaults.sub_keys must be empty (core defaults name no sub-key),"
            f" got {sorted(sub_keys)}"
        )
    out = {"every_type": sorted(every), "types": {t: sorted(k) for t, k in types.items()}}
    out["writer_names"] = sorted(writers)
    # A writer name is a whole field some default list carries.
    if not set(writers) <= set(every) | {n for k in types.values() for n in k}:
        raise ValueError(f"{path}: defaults.writer_names name a field no default list has")
    return out


def expand_defaults(defaults: dict, entry_type: str) -> list[str]:
    """What ``meta_fields: defaults`` takes for ``entry_type``, sorted."""
    return sorted(set(defaults["every_type"]) | set(defaults["types"].get(entry_type, ())))


def declaration_refusal(
    declaration: str, never_meta: frozenset[str], split_lists: dict[str, frozenset[str]]
) -> str | None:
    """The reason class the contract refuses ``declaration`` for, or None if it allows it.

    Judged on the canonical key: a leading ``metadata.`` names the field it
    spells (3a.5). Field aliases are declared in kb.yaml, which the runner does
    not read; a fixture that declares through an alias records the folded key.
    """
    path = declaration
    if path.startswith("metadata."):
        path = path[len("metadata.") :]
    segments = []
    for part in path.split("."):
        match = _SEGMENT.fullmatch(part)
        if match is None:
            return "unparsable"
        segments.append(match)
    if any(m.group("index") for m in segments):
        return "indexed_path"  # sources[0].verified names one item, not every item
    name, rest = segments[0].group("name"), segments[1:]
    each = bool(segments[0].group("brackets"))
    if name == "metadata":
        return "not_a_declaration"  # the bag of custom fields, not a field
    if name in never_meta and not rest:
        return "never_meta"  # a never-meta key whole (with or without [])
    if not rest:
        return "not_a_declaration" if each else None  # steps[] is no field; steps is one
    split = split_lists.get(name, frozenset())
    if not each and split:
        return "needs_brackets"  # claims.outcome: a key of a list read as a mapping
    if any(m.group("brackets") for m in segments[:-1]):  # a key of a list's items
        if each and len(rest) == 1 and not rest[0].group("brackets") and rest[0]["name"] in split:
            return None
        return "not_on_split_list"  # sources[].url, steps[].done, review.steps[].done
    if name in never_meta:
        return "not_on_split_list"  # links.relation: a never-meta field's key
    if len(rest) > 1 or rest[0].group("brackets"):
        return "not_a_declaration"  # nothing deeper than field[].key or field.key
    return None  # a mapping's key: the author's declaration is trusted


# --------------------------------------------------------------------------
# JCS (RFC 8785) for the hash/ vectors
# --------------------------------------------------------------------------

MAX_SAFE = 2**53 - 1


def _jcs_number(value: int | float) -> str:
    if isinstance(value, bool):
        raise TypeError("bool is not a number")
    if isinstance(value, int):
        if abs(value) > MAX_SAFE:
            raise ValueError("integer outside +-(2^53 - 1)")
        return str(value)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    if value == 0:
        return "0"
    # ECMAScript Number::toString over the shortest round-trip digits.
    sign = "-" if value < 0 else ""
    mantissa, _, exp = repr(abs(value)).partition("e")
    whole, _, frac = mantissa.partition(".")
    digits = (whole + frac).lstrip("0")
    point = len(whole) + (int(exp) if exp else 0)  # decimal point after this many digits
    point -= len(whole + frac) - len((whole + frac).lstrip("0"))
    digits = digits.rstrip("0") or "0"
    k, n = len(digits), point
    if k <= n <= 21:
        text = digits + "0" * (n - k)
    elif 0 < n <= 21:
        text = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        text = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        text = (
            digits[0]
            + ("." + digits[1:] if k > 1 else "")
            + "e"
            + ("+" if e >= 0 else "-")
            + str(abs(e))
        )
    return sign + text


def jcs(value) -> str:
    """RFC 8785 canonical JSON of a JSON value (as the json module reads it)."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return _jcs_number(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ",".join(jcs(v) for v in value) + "]"
    if isinstance(value, dict):
        keys = sorted(value, key=lambda k: k.encode("utf-16-be"))
        return (
            "{"
            + ",".join(json.dumps(k, ensure_ascii=False) + ":" + jcs(value[k]) for k in keys)
            + "}"
        )
    raise TypeError(f"not a JSON value: {type(value).__name__}")


VECTOR_KEYS = {"description", "input", "expected", "same_hash_as", "differs_from"}
INPUT_KEYS = {"yaml", "entry", "item_of", "declared"}


def vector_shape_problem(vector) -> str | None:
    """Why ``vector`` is not a vector in README.md's format, or None when it is one."""
    if not isinstance(vector, dict):
        return f"a JSON {type(vector).__name__}, not an object"
    unknown = sorted(set(vector) - VECTOR_KEYS)
    if unknown:
        return f"unknown keys {unknown}"
    if not isinstance(vector.get("description"), str):
        return "no `description` string"
    inp, expected = vector.get("input"), vector.get("expected")
    if not isinstance(inp, dict) or set(inp) - INPUT_KEYS:
        return f"`input` must be an object with keys from {sorted(INPUT_KEYS)}"
    if ("yaml" in inp) == ("entry" in inp) or not isinstance(
        inp.get("yaml", inp.get("entry")), str
    ):
        return "`input` needs exactly one of `yaml` or `entry`, a string"
    if "item_of" in inp and not isinstance(inp["item_of"], str):
        return "`input.item_of` must be a string"
    if "declared" in inp and not (
        isinstance(inp["declared"], list) and all(isinstance(d, str) for d in inp["declared"])
    ):
        return "`input.declared` must be a list of strings"
    if not isinstance(expected, dict):
        return "no `expected` object"
    if set(expected) == {"refuse"}:
        if not isinstance(expected["refuse"], str):
            return "expected.refuse must name a reason class"
    elif set(expected) != {"json", "jcs", "value_hash"}:
        return "`expected` must be {json, jcs, value_hash} or {refuse}"
    elif not isinstance(expected["jcs"], str) or not isinstance(expected["value_hash"], str):
        return "expected.jcs and expected.value_hash must be strings"
    for rel in ("same_hash_as", "differs_from"):
        if rel in vector and not isinstance(vector[rel], str):
            return f"`{rel}` must name a vector"
    return None


def check_hash_vectors(directory: Path) -> list[tuple[str, str | None]]:
    """(case, failure-or-None) per file under ``meta/hash/``.

    Every file there but a dotfile (``.DS_Store``, skipped) is a vector,
    ``<name>.json`` in README.md's format, and is graded as ``hash/<name>``. A JSON file in another shape fails as
    ``hash/<name>``, any other file or a directory as ``hash/<file name>``: reported, never a
    crash, since a second copy of the vectors in another shape is a second
    copy of the rules (ADR-0055 8.7).
    """
    results: list[tuple[str, str | None]] = []
    vectors: dict[str, dict] = {}
    for path in sorted(directory.iterdir()) if directory.is_dir() else []:
        if path.name.startswith("."):
            continue  # `.DS_Store` and other dotfiles: an OS's or editor's, not a vector
        if path.suffix != ".json" or not path.is_file():
            results.append((f"hash/{path.name}", "not a vector: a vector is a `<name>.json` file"))
            continue
        try:
            vector = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            results.append((f"hash/{path.stem}", f"not a vector: not a JSON document ({exc})"))
            continue
        shape = vector_shape_problem(vector)
        if shape:
            results.append((f"hash/{path.stem}", f"not a vector: {shape}"))
            continue
        vectors[path.stem] = vector
    for name, vector in vectors.items():
        expected = vector["expected"]
        problem = None
        if "refuse" not in expected:
            try:
                got = jcs(expected["json"])
            except (TypeError, ValueError) as exc:
                problem = f"expected.json has no canonical form: {exc}"
            else:
                want_hash = "sha256:" + hashlib.sha256(got.encode("utf-8")).hexdigest()
                if got != expected["jcs"]:
                    problem = (
                        f"JCS of expected.json is {got!r}, the vector says {expected['jcs']!r}"
                    )
                elif want_hash != expected["value_hash"]:
                    problem = (
                        f"value_hash is {expected['value_hash']}, the JCS bytes hash to {want_hash}"
                    )
        for rel, equal in (("same_hash_as", True), ("differs_from", False)):
            other = vector.get(rel)
            if problem or other is None:
                continue
            if other not in vectors:
                problem = f"{rel} names {other!r}, which is not a vector"
            elif (
                vectors[other]["expected"].get("value_hash") == expected.get("value_hash")
            ) != equal:
                problem = f"value_hash {'differs from' if equal else 'equals'} {other}'s"
        results.append((f"hash/{name}", problem))
    return results


# --------------------------------------------------------------------------
# filename/, parse/, rebuild/, convert/ and inline/ (ADR-0055 3.2, 3a.4, 3a.7, 8.7)
# --------------------------------------------------------------------------

_FNV_OFFSET = 0x6C62272E07BB014262B821756295C58D
_FNV_PRIME = 0x0000000001000000000000000000013B
_HASHED_TAIL = re.compile(r"--h[0-9a-fA-F]{32}$")


def fnv1a_128(data: bytes) -> str:
    h = _FNV_OFFSET
    for byte in data:
        h = ((h ^ byte) * _FNV_PRIME) % (1 << 128)
    return format(h, "032x")


def ledger_name(entry_id: str) -> str:
    """ADR-0055 3.2: an id's ledger name under ``.kb/meta/``."""
    direct = entry_id.replace("%", "%25").replace("/", "%2F")
    if (
        len(entry_id.encode("utf-8")) <= 180
        and len((direct + ".jsonl").encode("utf-8")) <= 240
        and not _HASHED_TAIL.search(direct)
    ):
        return direct + ".jsonl"
    prefix = re.sub(r"[^A-Za-z0-9._-]", "", entry_id[:96].replace("/", "-")).rstrip("-.")
    return f"{prefix or 'entry'}--h{fnv1a_128(entry_id.encode('utf-8'))}.jsonl"


def read_ledger_name(name: str) -> dict:
    """``{"id": ...}``, ``{"hashed": True}`` or ``{"refuse": "not_a_ledger_name"}``."""
    refused = {"refuse": "not_a_ledger_name"}
    if not name.endswith(".jsonl") or name == ".jsonl":
        return refused
    stem = name[: -len(".jsonl")]
    if _HASHED_TAIL.search(stem):
        return {"hashed": True}
    if re.search(r"%(?!25|2F)", stem) or "/" in stem:
        return refused
    entry_id = stem.replace("%2F", "/").replace("%25", "%")
    return {"id": entry_id} if ledger_name(entry_id) == name else refused


def _vector_files(directory: Path, kind: str, results: list) -> dict[str, dict]:
    vectors: dict[str, dict] = {}
    for path in sorted(directory.iterdir()) if directory.is_dir() else []:
        if path.name.startswith("."):
            continue
        if path.suffix != ".json" or not path.is_file():
            results.append(
                (f"{kind}/{path.name}", "not a vector: a vector is a `<name>.json` file")
            )
            continue
        try:
            vector = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            results.append((f"{kind}/{path.stem}", f"not a vector: not a JSON document ({exc})"))
            continue
        if not (
            isinstance(vector, dict)
            and set(vector) == {"description", "input", "expected"}
            and isinstance(vector["description"], str)
            and isinstance(vector["input"], dict)
            and isinstance(vector["expected"], dict)
        ):
            results.append(
                (f"{kind}/{path.stem}", "not a vector: needs exactly description, input, expected")
            )
            continue
        vectors[path.stem] = vector
    return vectors


def check_filename_vectors(directory: Path) -> list[tuple[str, str | None]]:
    """(case, failure-or-None) per ``meta/filename/`` vector: its answer is the
    one ADR-0055 3.2's rule gives (the runner's own stdlib reading of it)."""
    results: list[tuple[str, str | None]] = []
    for name, vector in _vector_files(directory, "filename", results).items():
        given, want = vector["input"], vector["expected"]
        problem = None
        if set(given) == {"id"} and set(want) == {"name"}:
            got = ledger_name(given["id"])
            if got != want["name"]:
                problem = f"the id's ledger name is {got!r}, the vector says {want['name']!r}"
        elif set(given) == {"name"} and len(want) == 1 and set(want) <= {"id", "hashed", "refuse"}:
            got = read_ledger_name(given["name"])
            if got != want:
                problem = f"the name reads as {got}, the vector says {want}"
        elif (
            set(given) == {"ids"}
            and isinstance(given["ids"], list)
            and len(given["ids"]) == 2
            and set(want) == {"same_ledger"}
        ):
            a, b = (ledger_name(i).casefold() for i in given["ids"])
            if (a == b) is not want["same_ledger"]:
                problem = f"same_ledger is {a == b}, the vector says {want['same_ledger']}"
        else:
            problem = "not a vector: input/expected is none of id/name, name/{id|hashed|refuse}, ids/same_ledger"
        results.append((f"filename/{name}", problem))
    return results


def check_tool_vectors(directory: Path, kind: str) -> list[tuple[str, str | None]]:
    """``parse/``, ``rebuild/``, ``convert/`` and ``inline/``: the runner reads
    no YAML and parses no ledger, so it checks each vector's shape; each
    tool's own tests read them."""
    results: list[tuple[str, str | None]] = []
    wanted = {
        "parse": ({"text"}, {"records", "skipped"}),
        "rebuild": (
            {"entry", "declared", "ledger"},
            {"fields", "unknown", "current", "history", "stale", "orphaned", "duplicates", "both"},
        ),
        "convert": ({"entry", "declared", "ledger"}, {"file", "records", "skipped", "kept"}),
        "inline": (
            {"entry", "declared", "ledger"},
            {"file", "frontmatter", "inlined", "both", "stale", "orphaned"},
        ),
    }[kind]
    for name, vector in _vector_files(directory, kind, results).items():
        ok = set(vector["input"]) == wanted[0] and set(vector["expected"]) == wanted[1]
        results.append(
            (
                f"{kind}/{name}",
                None
                if ok
                else f"not a vector: input needs {sorted(wanted[0])}, expected {sorted(wanted[1])}",
            )
        )
    return results


# --------------------------------------------------------------------------
# The adapter
# --------------------------------------------------------------------------


_ENTRY_KEY = re.compile(r"^(id|type):[ \t]*(.*?)[ \t]*$", re.MULTILINE)


def _plain_scalar(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def rebuild_kb(vector: dict, kb_dir: Path) -> str:
    """Write ``vector``'s one-entry KB to ``kb_dir`` and return the entry's path.

    The runner parses no YAML: the entry's ``id`` and ``type`` are its first
    ``id:`` and ``type:`` lines, and ``kb.yaml`` is written as JSON, which YAML
    reads. The ledger is written under ``.kb/meta/`` when the vector has one."""
    given = vector["input"]
    head = given["entry"].split("\n---", 1)[0]
    keys = {k: _plain_scalar(v) for k, v in reversed(_ENTRY_KEY.findall(head))}
    entry_id, entry_type = keys["id"], keys.get("type", "note")
    path = f"entries/{entry_id.replace('/', '-')}.md"
    (kb_dir / "entries").mkdir(parents=True)
    (kb_dir / path).write_text(given["entry"], encoding="utf-8")
    spec = {
        "name": "rebuild",
        "description": "A one-entry KB built from a meta/rebuild/ vector (synthetic).",
        "types": {entry_type: {"meta_fields": given["declared"]}},
    }
    (kb_dir / "kb.yaml").write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    if given["ledger"]:
        (kb_dir / ".kb" / "meta").mkdir(parents=True)
        (kb_dir / ".kb" / "meta" / ledger_name(entry_id)).write_text(
            given["ledger"], encoding="utf-8"
        )
    return path


def _rebuild_value_case(
    name: str, vector: dict, adapter: list[str], scratch: Path, env_base: dict[str, str]
) -> tuple[str, str | None]:
    case = f"rebuild/{name}:meta"
    kb_dir = scratch / "rebuild-vectors" / name / "kb"
    try:
        path = rebuild_kb(vector, kb_dir)
        _copy_git(kb_dir)
    except (KeyError, TypeError, OSError, subprocess.SubprocessError):
        return case, "cannot build a KB from this vector"
    env = dict(
        env_base, CONFORMANCE_FIXTURE=f"rebuild/{name}", CONFORMANCE_SCRATCH=str(kb_dir.parent)
    )
    try:
        answer = call_adapter(adapter, ["read", str(kb_dir), path], env)
    except AdapterError as exc:
        return case, str(exc)
    return case, compare_meta(vector["expected"], answer.get("meta"))


def check_rebuild_values(
    directory: Path, adapter: list[str], scratch: Path, env_base: dict[str, str]
) -> list[tuple[str, str | None]]:
    """``rebuild/<vector>:meta``: ask the adapter to read a KB built from each
    well-formed vector and compare its ``meta`` with the vector's ``expected``
    (ADR-0055 3a.9: every tool rebuilds the same value; the vectors are the
    test). A vector that is not in README.md's shape is graded for shape only.
    The vectors are independent KBs, so a few are read at once: a tool that
    starts slowly (Pyrite's CLI indexes each KB) would otherwise take minutes."""
    graded = {
        name: vector
        for name, vector in _vector_files(directory, "rebuild", []).items()
        if set(vector["input"]) == {"entry", "declared", "ledger"}
        and set(vector["expected"]) == set(META_KEYS)
    }
    workers = max(1, min(REBUILD_WORKERS, len(graded)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return list(
            pool.map(
                lambda item: _rebuild_value_case(item[0], item[1], adapter, scratch, env_base),
                graded.items(),
            )
        )


def call_adapter(adapter: list[str], args: list[str], env: dict[str, str]) -> dict:
    try:
        proc = subprocess.run(
            [*adapter, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=ADAPTER_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise AdapterError(f"`{' '.join(args[:1])}` timed out after {ADAPTER_TIMEOUT}s") from exc
    except OSError as exc:
        raise AdapterError(f"could not run the adapter: {exc}") from exc
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-5:]
        raise AdapterError(f"`{args[0]}` exited {proc.returncode}: " + " | ".join(tail))
    try:
        answer = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise AdapterError(f"`{args[0]}` printed no JSON document: {exc}") from exc
    if not isinstance(answer, dict):
        raise AdapterError(f"`{args[0]}` printed {type(answer).__name__}, not a JSON object")
    return answer


def _canonical(value) -> str:
    """One string per JSON value: 1, 1.0 and true stay three readings."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _links_key(links) -> list[str]:
    """Links compare as a set: order and repeats are not part of the reading."""
    if not isinstance(links, list):
        return [_canonical(links)]
    out = []
    for link in links:
        if isinstance(link, dict):
            link = {
                "via": link.get("via"),
                "target": link.get("target"),
                "kb": link.get("kb"),
                "relation": link.get("relation"),
            }
        out.append(_canonical(link))
    return sorted(set(out))


def compare_read(expected: dict, answer: dict) -> dict[str, str | None]:
    """aspect -> failure-or-None for one entry file."""
    if "refuse" in expected:
        if "refuse" in answer:
            return {"refuse": None}
        return {
            "refuse": f"the tool read the file; the manifest expects a refusal ({expected['refuse']})"
        }
    if "refuse" in answer:
        if expected.get("may_refuse"):
            return {"refuse": None}
        aspects = READ_ASPECTS + (("meta",) if "meta" in expected else ())
        return dict.fromkeys(aspects, f"the tool refused the file: {answer['refuse']!r}")
    results: dict[str, str | None] = {}
    for aspect in ("id", "type"):
        got, want = answer.get(aspect), expected[aspect]
        results[aspect] = None if got == want else f"got {got!r}, expected {want!r}"
    got_fm, want_fm = answer.get("frontmatter"), expected["frontmatter"]
    if _canonical(got_fm) == _canonical(want_fm):
        results["frontmatter"] = None
    elif not isinstance(got_fm, dict):
        results["frontmatter"] = f"got {type(got_fm).__name__}, expected a mapping"
    else:
        diffs = []
        for key in sorted(set(got_fm) | set(want_fm)):
            if key not in got_fm:
                diffs.append(f"{key}: missing")
            elif key not in want_fm:
                diffs.append(f"{key}: not in the file ({_canonical(got_fm[key])})")
            elif _canonical(got_fm[key]) != _canonical(want_fm[key]):
                diffs.append(
                    f"{key}: got {_canonical(got_fm[key])}, expected {_canonical(want_fm[key])}"
                )
        results["frontmatter"] = "; ".join(diffs)
    body = answer.get("body")
    want_sha = expected["body_sha256"]
    if body is None and isinstance(answer.get("body_sha256"), str):
        got_sha = answer["body_sha256"]  # an adapter may answer the hash instead of the text
        results["body"] = (
            None if got_sha == want_sha else f"body sha256 {got_sha}, expected {want_sha}"
        )
    elif not isinstance(body, str):
        results["body"] = f"got {type(body).__name__}, expected a string"
    else:
        got_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
        results["body"] = (
            None if got_sha == want_sha else f"body sha256 {got_sha}, expected {want_sha}"
        )
    got_links, want_links = _links_key(answer.get("links")), _links_key(expected["links"])
    results["links"] = (
        None if got_links == want_links else f"got {got_links}, expected {want_links}"
    )
    if "meta" in expected:
        results["meta"] = compare_meta(expected["meta"], answer.get("meta"))
    return results


def compare_meta(want: dict, got) -> str | None:
    """``got``, a read's ``meta`` answer, against the manifest's ``want``.
    ``fields`` compare exactly (an item's position is its identity); every
    other key is a list of record ids or paths that compares as a set."""
    if not isinstance(got, dict):
        return f"got {_canonical(got)}, expected a `meta` mapping"
    diffs = []
    for key in META_KEYS:
        have, need = got.get(key), want.get(key, {} if key == "fields" else [])
        if key == "fields":
            same = _canonical(have) == _canonical(need)
        else:
            same = isinstance(have, list) and sorted(map(_canonical, have)) == sorted(
                map(_canonical, need)
            )
        if not same:
            diffs.append(f"{key}: got {_canonical(have)}, expected {_canonical(need)}")
    return "; ".join(diffs) or None


def answer_aspects(answer: dict) -> dict[str, str]:
    """aspect -> one comparable string, for comparing two answers to each other."""
    if "refuse" in answer:
        return {"refuse": _canonical(answer["refuse"])}
    body = answer.get("body")
    if isinstance(body, str):
        body_key = hashlib.sha256(body.encode("utf-8")).hexdigest()
    else:
        body_key = _canonical(answer.get("body_sha256", body))
    return {
        "id": _canonical(answer.get("id")),
        "type": _canonical(answer.get("type")),
        "frontmatter": _canonical(answer.get("frontmatter")),
        "body": "sha256 " + body_key,
        "links": _canonical(_links_key(answer.get("links"))),
    }


# --------------------------------------------------------------------------
# A fixture
# --------------------------------------------------------------------------


def _copy_fixture(src: Path, dest: Path, *, without_meta: bool, refusals=None) -> None:
    shutil.copytree(src, dest, symlinks=True)
    if without_meta:
        shutil.rmtree(dest / ".kb" / "meta", ignore_errors=True)
    for rel, case in (refusals or {}).items():
        if Path(rel).name != rel or not rel.endswith(".md"):
            raise ValueError(f"expected a Markdown file name for a pin refusal, got {rel!r}")
        with (dest / rel).open("xb") as f:
            f.write(case["input"].encode("utf-8"))
    _copy_git(dest)


def _copy_git(dest: Path) -> None:
    """``git init`` ``dest`` and commit what is in it."""
    git = [
        "git",
        "-c",
        "user.name=conformance",
        "-c",
        "user.email=conformance@invalid",
        "-c",
        "commit.gpgsign=false",
    ]
    for argv in (
        [*git, "init", "--quiet"],
        [*git, "add", "--all"],
        [*git, "commit", "--quiet", "--allow-empty", "-m", "fixture"],
    ):
        subprocess.run(argv, cwd=dest, check=True, capture_output=True, timeout=60)


def _read_all(adapter, kb_dir: Path, paths: list[str], env) -> tuple[dict, dict[str, dict]]:
    listing = call_adapter(adapter, ["list", str(kb_dir)], env)
    reads = {}
    for rel in paths:
        try:
            reads[rel] = call_adapter(adapter, ["read", str(kb_dir), rel], env)
        except AdapterError as exc:
            reads[rel] = {"_adapter_error": str(exc)}
    return listing, reads


def _files(kb: Path) -> dict[str, bytes]:
    """All KB bytes, including files the adapter doesn't list."""
    files = {}
    for path in kb.rglob("*"):
        rel = path.relative_to(kb)
        if rel.parts[0] == ".git":
            continue
        if path.is_symlink():
            raise ValueError(f"{rel}: unexpected symlink in the pin fixture")
        if path.is_file():
            files[rel.as_posix()] = path.read_bytes()
    return files


def _pinned(original: bytes, entry_id: str) -> bytes:
    """The one allowed insertion in these block-frontmatter fixtures. No YAML reader."""
    at = original.index(b"\n---") + 1
    eol = b"\r\n" if original[:at].endswith(b"\r\n") else b"\n"
    words = {"y", "n", "yes", "no", "on", "off", "true", "false", "null"}
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]*", entry_id) or entry_id.lower() in words:
        entry_id = "'" + entry_id.replace("'", "''") + "'"
    return original[:at] + b"id: " + entry_id.encode() + eol + original[at:]


def _pin_line_problem(original: bytes, data: bytes, entry_id) -> str | None:
    if not isinstance(entry_id, str) or entry_id.splitlines() != [entry_id]:
        return "no single-line id from the pre-pin read"
    if data == _pinned(original, entry_id):
        return None
    if re.search(rb"(?m)^id: '?" + re.escape(entry_id.encode()) + rb"-\d+'?\r?$", data):
        return "collision: pin must not add a numeric suffix"
    return f"expected only one last id line with the reader's value {entry_id!r}"


def _pin_defaults(answer: dict) -> dict[str, set[str]] | None:
    """Compare each type's names as a set, keeping an omitted answer distinct."""
    if "defaults" not in answer:
        return None
    defaults = answer["defaults"]
    if not isinstance(defaults, dict):
        raise AdapterError("declarations must return defaults as an object")
    by_type = {}
    for entry_type, names in defaults.items():
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise AdapterError(f"defaults for {entry_type} must be a list of strings")
        by_type[entry_type] = set(names)
    return by_type


def _pin_reads(adapter, kb, paths, env):
    listing, reads = _read_all(adapter, kb, paths, env)
    listed = listing.get("paths")
    if not isinstance(listed, list) or not all(isinstance(p, str) for p in listed):
        raise AdapterError("list must return a list of paths")
    answer = call_adapter(adapter, ["declarations", str(kb)], env)
    decls = answer.get("declarations")
    if not isinstance(decls, list):
        raise AdapterError("declarations must return a list of declarations")
    return set(listed), reads, sorted(map(_canonical, decls)), _pin_defaults(answer)


def run_pin(name, root, adapter, entries, scratch, env) -> list[tuple[str, str | None]]:
    """Grade the tool against its own reader and independently against the byte goldens."""
    prefix = f"{name}/pin"
    expected = root / "expected" / name / "pin"
    kb = scratch / name / "pin" / "kb"
    env = dict(env, CONFORMANCE_SCRATCH=str(kb.parent))
    targets = {
        rel: e["id"]
        for rel, e in entries.items()
        if "frontmatter" in e and "id" not in e["frontmatter"]
    }
    try:
        vectors = expected / "refusals.json"
        refusals = json.loads(vectors.read_text(encoding="utf-8")) if vectors.exists() else {}
        _copy_fixture(root / "fixtures" / name, kb, without_meta=False, refusals=refusals)
        before = _files(kb)
        goldens = {
            p.relative_to(expected).as_posix(): p.read_bytes() for p in expected.rglob("*.md")
        }
        missing_or_extra = goldens.keys() ^ targets.keys()
        if missing_or_extra:
            raise ValueError(f"pin goldens differ from id-less entries: {sorted(missing_or_extra)}")
        for rel, entry_id in targets.items():
            if goldens[rel] != _pinned(before[rel], entry_id):
                raise ValueError(f"{rel}: golden must add only the last line for {entry_id!r}")
    except (OSError, ValueError, KeyError) as exc:
        return [(f"{prefix}/manifest", str(exc))]

    paths = sorted(entries.keys() | refusals.keys())
    try:
        listed, reads, decls, defaults = _pin_reads(adapter, kb, paths, env)
        refused = call_adapter(adapter, ["pin", str(kb)], env)
        after = _files(kb)
        new_listing, rereads, new_decls, new_defaults = _pin_reads(adapter, kb, paths, env)
    except (AdapterError, OSError, ValueError) as exc:
        return [(f"{prefix}/adapter", str(exc))]

    # A refusal, an existing id and a non-entry all mean no write. Inspect
    # the tree, not the adapter's account of which files it changed.
    changed = {rel for rel in before.keys() | after.keys() if before.get(rel) != after.get(rel)}
    wrong = (changed ^ targets.keys()) | (before.keys() ^ after.keys())
    wrong |= (entries.keys() - listed) | (listed - set(paths)) | (refused.keys() - refusals.keys())
    results = [(f"{prefix}/files", f"wrong file set: {sorted(wrong)}" if wrong else None)]
    for rel, case in refusals.items():
        want, got = case["expected"], refused.get(rel)
        problem = None if got == want else f"got {got!r}, expected {want!r}"
        results.append((f"{prefix}/{rel}:refuse", problem))

    differ = []
    if listed != new_listing:
        differ.append(f"list: {sorted(listed ^ new_listing)}")
    if decls != new_decls:
        differ.append("declarations")
    if defaults != new_defaults:
        differ.append("defaults")
    for rel in paths:
        old, new = reads[rel], rereads[rel]
        if "_adapter_error" in old or "_adapter_error" in new:
            differ.append(f"{rel}: {old.get('_adapter_error') or new.get('_adapter_error')}")
            continue
        if rel in targets:
            data = after.get(rel, b"")
            entry_id = old.get("id")
            problem = _pin_line_problem(before[rel], data, entry_id)
            results.append((f"{prefix}/{rel}:line", problem))
            mismatch = None if data == goldens[rel] else f"expected the pin for {targets[rel]!r}"
            results.append((f"{prefix}/{rel}:value", mismatch))
            # Only the explicit id is new. Compare every other answer to
            # this tool's own pre-pin answer, even for a known manifest gap.
            fm = old.get("frontmatter")
            if not isinstance(fm, dict) or "id" in fm:
                differ.append(f"{rel}:frontmatter before pin")
            else:
                old = dict(old, frontmatter={**fm, "id": entry_id})
        left, right = answer_aspects(old), answer_aspects(new)
        for key in sorted(left.keys() | right.keys()):
            if left.get(key) != right.get(key):
                differ.append(f"{rel}:{key}")
        if "meta" in old or "meta" in new:
            if not isinstance(old.get("meta"), dict) or compare_meta(old["meta"], new.get("meta")):
                differ.append(f"{rel}:meta")
    results.append((f"{prefix}/reads", f"pin changed reads: {differ}" if differ else None))
    return results


def run_fixture(
    name: str, root: Path, adapter: list[str], lists, scratch: Path, env_base, *, pin=False
) -> list[tuple[str, str | None]]:
    results: list[tuple[str, str | None]] = []
    manifest = json.loads((root / "expected" / name / "read.json").read_text(encoding="utf-8"))
    decl_manifest = json.loads(
        (root / "expected" / name / "declarations.json").read_text(encoding="utf-8")
    )
    never_meta, split_lists = lists

    # Declarations the manifest accepts must keep to the contract's lists.
    bad = []
    for decl in decl_manifest["declarations"]:
        if decl["expected"] == "accepted":
            reason = declaration_refusal(decl["declaration"], never_meta, split_lists)
            if reason:
                bad.append(
                    f"{decl['scope']}: {decl['declaration']} is marked accepted, the contract refuses it ({reason})"
                )
    entries = {e["path"]: e for e in manifest["entries"]}
    not_entries = sorted(manifest.get("not_entries", []))
    fixture_dir = root / "fixtures" / name
    for rel in not_entries:
        if rel in entries:
            bad.append(f"{rel} is listed both as an entry and as not an entry")
        elif not (fixture_dir / rel).is_file():
            bad.append(f"not_entries names {rel}, which the fixture does not have")
    results.append((f"{name}/manifest", "; ".join(bad) or None))

    paths = sorted(entries)
    env = dict(env_base, CONFORMANCE_FIXTURE=name)
    passes = {}
    for label, without_meta in (("given", False), ("meta-deleted", True)):
        kb_dir = scratch / name / label / "kb"
        kb_dir.parent.mkdir(parents=True)
        _copy_fixture(root / "fixtures" / name, kb_dir, without_meta=without_meta)
        pass_env = dict(env, CONFORMANCE_SCRATCH=str(kb_dir.parent))
        try:
            passes[label] = _read_all(adapter, kb_dir, paths, pass_env)
        except AdapterError as exc:
            passes[label] = ({"_adapter_error": str(exc)}, {})
        if label == "given":
            try:
                passes["declarations"] = call_adapter(
                    adapter, ["declarations", str(kb_dir)], pass_env
                )
            except AdapterError as exc:
                passes["declarations"] = {"_adapter_error": str(exc)}

    listing, reads = passes["given"]
    if "_adapter_error" in listing:
        results.append((f"{name}/list", listing["_adapter_error"]))
    else:
        got = listing.get("paths")
        if not isinstance(got, list):
            results.append((f"{name}/list", "the answer has no `paths` list"))
        else:
            missing, extra = sorted(set(paths) - set(got)), sorted(set(got) - set(paths))
            named = [p for p in extra if p in not_entries]
            other = [p for p in extra if p not in not_entries]
            problem = "; ".join(
                part
                for part in (
                    f"not listed: {missing}" if missing else "",
                    f"lists files the manifest says are not entries: {named}" if named else "",
                    f"not entries: {other}" if other else "",
                )
                if part
            )
            results.append((f"{name}/list", problem or None))
    for rel in paths:
        answer = reads.get(rel, {"_adapter_error": "not read"})
        if "_adapter_error" in answer:
            aspects = ("refuse",) if "refuse" in entries[rel] else READ_ASPECTS
            aspects += ("meta",) if "meta" in entries[rel] else ()
            results.extend((f"{name}/{rel}:{a}", answer["_adapter_error"]) for a in aspects)
            continue
        for aspect, problem in compare_read(entries[rel], answer).items():
            results.append((f"{name}/{rel}:{aspect}", problem))

    # Decision 1's invariant: deleting .kb/meta/ changes no content answer.
    deleted_listing, deleted_reads = passes["meta-deleted"]
    differ = []
    if _canonical(sorted(listing.get("paths") or [])) != _canonical(
        sorted(deleted_listing.get("paths") or [])
    ):
        differ.append("list")
    if "_adapter_error" in deleted_listing:
        differ.append(f"list: {deleted_listing['_adapter_error']}")
    # Compared answer to answer, aspect by aspect, never by pass/fail against the
    # manifest: an aspect that is a known gap fails in both passes, and a key
    # read from the ledger must still show (ADR-0055 8.2: the answers are equal).
    for rel in paths:
        given, deleted = reads.get(rel, {}), deleted_reads.get(rel, {})
        if "_adapter_error" in given or "_adapter_error" in deleted:
            if _canonical(given) != _canonical(deleted):
                differ.append(
                    f"{rel}: {deleted.get('_adapter_error') or given.get('_adapter_error')}"
                )
            continue
        before, after = answer_aspects(given), answer_aspects(deleted)
        for aspect in sorted(set(before) | set(after)):
            if before.get(aspect) != after.get(aspect):
                differ.append(
                    f"{rel}:{aspect}: {before.get(aspect)} with it, {after.get(aspect)} without"
                )
    results.append(
        (
            f"{name}/meta-deleted",
            f"answers differ with .kb/meta/ deleted: {differ}" if differ else None,
        )
    )
    # The one aspect that may differ between the passes: declared meta read
    # from `.kb/meta/`, graded in each pass against the manifest (#2569).
    # Without the ledgers it reads as unknown, never as false.
    for rel in paths:
        if "meta_deleted" not in entries[rel]:
            continue
        deleted = deleted_reads.get(rel, {"_adapter_error": "not read"})
        results.append(
            (
                f"{name}/meta-deleted/{rel}:meta",
                deleted.get("_adapter_error")
                or compare_meta(entries[rel]["meta_deleted"], deleted.get("meta")),
            )
        )

    if pin:
        results.extend(run_pin(name, root, adapter, entries, scratch, env))

    # Declarations: the tool reports the manifest's, and answers each as expected.
    answer = passes["declarations"]
    if "_adapter_error" in answer:
        results.append((f"{name}/declarations", answer["_adapter_error"]))
        return results
    got_decls = answer.get("declarations")
    if not isinstance(got_decls, list):
        results.append((f"{name}/declarations", "the answer has no `declarations` list"))
        return results
    by_key = {(d.get("scope"), d.get("declaration")): d for d in got_decls if isinstance(d, dict)}
    want_keys = [(d["scope"], d["declaration"]) for d in decl_manifest["declarations"]]
    missing = [k for k in want_keys if k not in by_key]
    extra = [k for k in by_key if k not in want_keys]
    problem = "; ".join(
        part
        for part in (
            f"the tool does not report {missing}" if missing else "",
            f"the manifest does not list {extra}" if extra else "",
        )
        if part
    )
    results.append((f"{name}/declarations", problem or None))
    results.extend(_check_defaults(name, root, decl_manifest, answer))
    for decl in decl_manifest["declarations"]:
        case = f"{name}/declarations:{decl['scope']}:{decl['declaration']}"
        got = by_key.get((decl["scope"], decl["declaration"]))
        if got is None:
            results.append((case, "not reported by the tool"))
            continue
        got_answer = got.get("answer")
        refused = isinstance(got_answer, dict) and "refused" in got_answer
        if decl["expected"] == "accepted":
            ok = got_answer == "accepted"
        else:
            ok = refused
        results.append(
            (
                case,
                None
                if ok
                else f"the tool answered {_canonical(got_answer)}, expected {_canonical(decl['expected'])}",
            )
        )
    return results


def _check_defaults(
    name: str, root: Path, decl_manifest: dict, answer: dict
) -> list[tuple[str, str | None]]:
    """``<fixture>/defaults:<type>``: for each type the manifest names, the
    tool expands ``meta_fields: defaults`` to exactly ``meta-lists.json``'s
    list (ADR-0055 3a.1). The answer's ``defaults`` is ``{type: [names]}``."""
    types = decl_manifest.get("defaults_types")
    if not types:
        return []
    defaults = load_defaults(root / "meta-lists.json")
    got_all = answer.get("defaults")
    results: list[tuple[str, str | None]] = []
    for entry_type in types:
        case = f"{name}/defaults:{entry_type}"
        got = got_all.get(entry_type) if isinstance(got_all, dict) else None
        want = expand_defaults(defaults, entry_type)
        if not isinstance(got, list) or not all(isinstance(k, str) for k in got):
            results.append((case, "the answer has no `defaults` list for this type"))
        elif sorted(got) != want:
            missing, extra = sorted(set(want) - set(got)), sorted(set(got) - set(want))
            note = ""
            # The writer names (automation's three ledgers) are the fields a
            # tool most often drops: name them apart from the rest.
            lost = [n for n in defaults["writer_names"] if n in missing]
            if lost:
                note = f"; writer names missing: {lost}"
            results.append(
                (
                    case,
                    f"`defaults` expands to {sorted(got)}, expected {want}"
                    f" (missing {missing}, extra {extra}{note})",
                )
            )
        else:
            results.append((case, None))
    return results


# --------------------------------------------------------------------------
# Operation levels: requests to a running engine (ADR-0061)
# --------------------------------------------------------------------------

#: The levels whose vectors are requests, under ``operations/<level>/``.
OPERATION_LEVELS = ("L2", "Q", "O3", "O4")
ANSWER_TIMEOUT = 60  # seconds, per request
EX_USAGE = 64  # an adapter's exit status for a subcommand it does not have
VECTOR_FIELDS = {"why", "fixture", "files", "alone", "tool_files", "requests"}
MATRIX_FIELDS = {"why", "fixture", "files", "kbs", "callers", "unreadable", "missing", "rows"}
STEP_FIELDS = {"op", "params", "as", "caller", "expect", "after", "creates", "never", "alike"}
ROW_FIELDS = {"params", "keys", "ok", "forbidden", "not_found", "writes", "files"}
OPERATORS = {
    "$exactly", "$ordered", "$unordered", "$contains", "$by", "$decimal", "$mentions",
    "$absent", "$nonempty", "$sha256_of", "$one_of",
}  # fmt: skip
VERDICTS = {
    "ok": None,
    "forbidden": {"refused": "FORBIDDEN", "exit": 1},
    "not_found": {"refused": "KB_NOT_FOUND", "exit": 1},
}


class NotOffered(str):
    """A case the tool says it does not support: a gap, never a pass."""


class EngineEndedError(Exception):
    """The adapter's process ended, or stopped answering, with a request open."""


class Vector:
    """One case: a name, the fixture and files it needs, and how it is graded."""

    def __init__(self, case: str, spec: dict, files: dict, grade):
        self.case, self.level = case, case.partition("/")[0]
        self.why, self.fixture = spec["why"], spec["fixture"]
        self.alone = bool(spec.get("alone"))
        self.files, self.grade = files, grade


# -- a vector's shape -------------------------------------------------------


def text_of(value) -> bytes:
    """A file's bytes as a vector writes them: a string, or strings that follow
    each other. Each carries its own line end, so CRLF and a missing last
    newline are seen and never implied."""
    return ("".join(value) if isinstance(value, list) else value).encode("utf-8")


def _is_text(value) -> bool:
    return isinstance(value, str) or (
        isinstance(value, list) and bool(value) and all(isinstance(v, str) for v in value)
    )


def pattern_problem(pattern) -> str | None:
    """Why ``pattern`` is no pattern. A bare list is one: it does not say
    whether order counts."""
    if isinstance(pattern, list):
        return "a bare list: say $ordered, $unordered, $contains or $exactly"
    if not isinstance(pattern, dict):
        return None
    marks = {k for k in pattern if k.startswith("$")}
    if not marks:
        return next((p for v in pattern.values() if (p := pattern_problem(v))), None)
    if marks != set(pattern) or marks - OPERATORS or len(marks - {"$by"}) != 1:
        return f"not one known operator (and $by): {sorted(pattern)}"
    if "$exactly" in marks:
        return None
    for mark in marks & {"$ordered", "$unordered", "$contains", "$one_of"}:
        if not isinstance(pattern[mark], list):
            return f"{mark} takes a list"
        if "$by" in marks:
            continue  # the values themselves, compared exactly
        return next((p for v in pattern[mark] if (p := pattern_problem(v))), None)
    return None


def _after_problem(after) -> str | None:
    if not isinstance(after, dict):
        return "`after` must map paths to files"
    for path, want in after.items():
        choices = want.get("$any_of") if isinstance(want, dict) else [want]
        if want is None or want == {"$changed": True}:
            continue
        if not isinstance(choices, list) or not choices or not all(map(_is_text, choices)):
            return f"after {path}: a whole file, null, $any_of whole files or $changed"
    return None


def operation_vector_problem(vector, callers: dict) -> str | None:
    """Why ``vector`` is not one in README.md's format, or None when it is."""
    if not isinstance(vector, dict):
        return f"a JSON {type(vector).__name__}, not an object"
    matrix = "rows" in vector
    if unknown := sorted(set(vector) - (MATRIX_FIELDS if matrix else VECTOR_FIELDS)):
        return f"unknown keys {unknown}"
    if not isinstance(vector.get("why"), str) or not vector["why"].strip():
        return "no `why`"
    if not isinstance(vector.get("fixture"), str):
        return "no `fixture`"
    if not all(map(_is_text, vector.get("files", {}).values())):
        return "`files` maps paths to text"
    if matrix:
        return _matrix_problem(vector, callers)
    steps = vector.get("requests")
    if not isinstance(steps, list) or not steps:
        return "no `requests`"
    for number, step in enumerate(steps):
        if problem := _step_problem(step, number, callers):
            return f"request {number}: {problem}"
    return None


def _step_problem(step, number: int, callers: dict) -> str | None:
    if not isinstance(step, dict):
        return "not an object"
    if set(step) == {"by_hand"}:
        return None if step["by_hand"] else "`by_hand` changes nothing"
    if unknown := sorted(set(step) - STEP_FIELDS):
        return f"unknown keys {unknown}"
    if not isinstance(step.get("op"), str):
        return "no `op`"
    if "as" in step and step["as"] not in callers:
        return f"no caller {step['as']!r} in operations/callers.json"
    expect = step.get("expect")
    if not isinstance(expect, dict) or len(set(expect) & {"result", "refused"}) != 1:
        return "`expect` needs exactly one of `result` and `refused`"
    if "refused" in expect:
        if set(expect) - {"refused", "exit", "retryable", "mentions"} or "exit" not in expect:
            return "a refusal is {refused, exit} and optionally retryable, mentions"
    elif problem := pattern_problem(expect["result"]):
        return problem
    if "alike" in step and not 0 <= step["alike"].get("request", -1) < number:
        return "`alike` names an earlier request"
    return _after_problem(step.get("after", {}))


def _matrix_problem(vector: dict, callers: dict) -> str | None:
    names = vector.get("callers")
    if not isinstance(names, list) or not set(names) <= set(callers):
        return "`callers` must name callers of operations/callers.json"
    if set(vector.get("kbs", {})) != {"readable", "unreadable", "missing"}:
        return "`kbs` names a readable, an unreadable and a missing KB"
    rows = {**vector["rows"], "unreadable": vector.get("unreadable"), "missing": vector["missing"]}
    for name, row in rows.items():
        if not isinstance(row, dict) or set(row) - ROW_FIELDS:
            return f"row {name}: keys from {sorted(ROW_FIELDS)}"
        said = [c for verdict in VERDICTS for c in row.get(verdict, [])]
        if sorted(said) != sorted(names):
            return f"row {name}: each caller must have exactly one verdict, got {sorted(said)}"
    return None


# -- an answer against a pattern --------------------------------------------


def _says(text: str, word: str) -> bool:
    """``word`` is in ``text`` as a whole word, in any case."""
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.I) is not None


def _project(item, by):
    if not isinstance(item, dict):
        return item
    return [item.get(k) for k in by] if isinstance(by, list) else item.get(by)


def _pairs(patterns: list, items: list, disk: dict) -> int:
    """How many of ``patterns`` can each have an item of its own."""
    fits = [[not mismatches(p, i, "", disk) for i in items] for p in patterns]
    owner: dict[int, int] = {}

    def place(n: int, tried: set[int]) -> bool:
        for i, fit in enumerate(fits[n]):
            if fit and i not in tried:
                tried.add(i)
                if i not in owner or place(owner[i], tried):
                    owner[i] = n
                    return True
        return False

    return sum(place(n, set()) for n in range(len(patterns)))


def mismatches(pattern, got, at: str, disk: dict[str, bytes]) -> list[str]:
    """Where ``got`` differs from ``pattern`` (README.md, "Patterns").

    An object lists the keys that must match and is silent about the rest; a
    scalar must be equal and of the same JSON kind; a list always says how its
    order counts. ``disk`` is what the KBs' files hold after the request.
    """
    where = at or "the result"
    if not isinstance(pattern, dict):
        same = _canonical(pattern) == _canonical(got)
        return [] if same else [f"{where} is {_short(got)}, expected {_short(pattern)}"]
    mark = next((k for k in pattern if k.startswith("$") and k != "$by"), None)
    if mark is None:
        if not isinstance(got, dict):
            return [f"{where} is {_short(got)}, expected an object"]
        out = []
        for key, want in pattern.items():
            inner = f"{at}.{key}" if at else key
            if isinstance(want, dict) and "$absent" in want:
                if key in got:
                    out.append(f"{inner} is {_short(got[key])}, expected no such key")
            elif key not in got:
                out.append(f"{inner} is missing")
            else:
                out += mismatches(want, got[key], inner, disk)
        return out
    want = pattern[mark]
    if mark == "$exactly":
        ok = _canonical(want) == _canonical(got)
    elif mark in ("$ordered", "$unordered", "$contains"):
        if not isinstance(got, list):
            return [f"{where} is {_short(got)}, expected a list"]
        by = pattern.get("$by")
        items = got if by is None else [_project(i, by) for i in got]
        wanted = want if by is None else [{"$exactly": w} for w in want]
        if mark == "$ordered":
            ok = len(items) == len(want) and not any(
                mismatches(w, i, "", disk) for w, i in zip(wanted, items, strict=True)
            )
        else:
            fits = mark == "$contains" or len(items) == len(want)
            ok = fits and _pairs(wanted, items, disk) == len(want)
        got = items
    elif mark == "$decimal":
        # Text, never a JSON number: a reader may hold that as a double.
        try:
            ok = isinstance(got, str) and decimal.Decimal(got) == decimal.Decimal(want)
        except decimal.InvalidOperation:
            ok = False
    elif mark == "$mentions":
        texts = got if isinstance(got, list) else [got]
        words = [want] if isinstance(want, str) else want
        ok = any(isinstance(t, str) and all(_says(t, w) for w in words) for t in texts)
    elif mark == "$nonempty":
        ok = bool(got) is want
    elif mark == "$sha256_of":
        ok = want in disk and got == hashlib.sha256(disk[want]).hexdigest()
    else:
        ok = mark == "$one_of" and any(not mismatches(w, got, "", disk) for w in want)
    shown = _short(want) + (f" by {pattern['$by']}" if "$by" in pattern else "")
    return [] if ok else [f"{where} is {_short(got)}, expected {mark} {shown}"]


def _short(value, most: int = 300) -> str:
    text = _canonical(value)
    return text if len(text) <= most else text[: most - 3] + "..."


# -- files ------------------------------------------------------------------


def is_tool_file(rel: str) -> bool:
    """Under a KB's ``.kb/``, outside ``.kb/meta/``: what a tool keeps for itself."""
    return re.match(r"[^/]+/\.kb/(?!meta/)", rel) is not None


def snapshot(root: Path, tool_files: bool = False) -> dict[str, bytes]:
    """Every file under ``root`` but git's own, by path. A tool's own are left
    out unless asked for: one vector grades them, so that no other fails for it."""
    out = {}
    for folder, folders, names in os.walk(root):
        folders[:] = [f for f in folders if f != ".git"]
        for name in names:
            path = Path(folder) / name
            rel = path.relative_to(root).as_posix()
            if tool_files or not is_tool_file(rel):
                out[rel] = path.read_bytes()
    return out


def _line(line: bytes | None) -> str:
    return "the end of the file" if line is None else repr(line.decode("utf-8", "replace"))


def _first_difference(want: bytes, got: bytes) -> str:
    a, b = want.splitlines(keepends=True), got.splitlines(keepends=True)
    for n in range(max(len(a), len(b))):
        x, y = (lines[n] if n < len(lines) else None for lines in (a, b))
        if x != y:
            return f"line {n + 1} is {_line(y)}, expected {_line(x)}"
    return "no difference"


def disk_problems(before: dict, after: dict, wanted: dict, creates: str | None) -> list[str]:
    """What the files hold against what the vector says. A path it does not
    name must be byte for byte as it was."""
    out = []
    new = [p for p in after if p not in before and p not in wanted]
    if creates is not None:
        mine = [p for p in new if p.startswith(f"{creates}/") and p.endswith(".md")]
        if len(mine) != 1:
            out.append(f"expected one new file in {creates}, got {sorted(mine)}")
        new = [p for p in new if p not in mine]
    out += [f"{p} appeared" for p in sorted(new)]
    for path in sorted(set(before) - set(wanted)):
        if path not in after:
            out.append(f"{path} is gone")
        elif after[path] != before[path]:
            out.append(f"{path} changed: {_first_difference(before[path], after[path])}")
    for path, want in wanted.items():
        got = after.get(path)
        if want == {"$changed": True}:
            if got is None or got == before.get(path):
                out.append(f"{path} did not change")
            continue
        if want is None:
            out += [f"{path} is still there"] if got is not None else []
            continue
        choices = [text_of(w) for w in (want["$any_of"] if isinstance(want, dict) else [want])]
        if got is None:
            out.append(f"{path} is gone")
        elif got not in choices:
            out.append(f"{path}: {_first_difference(choices[0], got)}")
    return out


# -- the engine's process ---------------------------------------------------


class Engine:
    """``<adapter> request <kbs-dir>`` over a fresh copy of a fixture: a line
    in, a line out (ADAPTER.md)."""

    def __init__(self, adapter: list[str], source: Path, files: dict, room: Path, env: dict):
        self.kbs = room / "kbs"
        shutil.copytree(source, self.kbs)
        for rel, text in files.items():
            path = self.kbs / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text_of(text))
        _copy_git(self.kbs)
        self.given = snapshot(self.kbs, tool_files=True)
        (room / "scratch").mkdir()
        self.errors = (room / "stderr").open("w+", encoding="utf-8", errors="replace")
        self.answered = 0
        self.lines: queue.Queue[str | None] = queue.Queue()
        try:
            self.process = subprocess.Popen(
                [*adapter, "request", str(self.kbs)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self.errors,
                encoding="utf-8",
                errors="replace",
                env={**env, "CONFORMANCE_SCRATCH": str(room / "scratch")},
            )
        except OSError as exc:
            raise EngineEndedError(f"could not run the adapter: {exc}") from exc
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        for line in self.process.stdout:
            self.lines.put(line.rstrip("\n"))
        self.lines.put(None)

    def ask(self, request: dict, at: str = "") -> str:
        """The raw line that answers ``request``; ``at`` names it in a failure."""
        try:
            self.process.stdin.write(json.dumps(request) + "\n")
            self.process.stdin.flush()
        except OSError:
            pass  # it ended: the queue says so, and its exit status why
        try:
            line = self.lines.get(timeout=ANSWER_TIMEOUT)
        except queue.Empty:
            raise EngineEndedError(f"{at}no answer in {ANSWER_TIMEOUT}s") from None
        if line is None:
            code = self.process.wait()
            self.errors.seek(0)
            said = self.errors.read().strip().splitlines()[-1:]
            raise EngineEndedError(
                " ".join([f"{at}the adapter ended (exit {code}) unanswered:", *said])
            )
        self.answered += 1
        return line

    def close(self) -> None:
        for step in (self.process.stdin.close, lambda: self.process.wait(timeout=10)):
            try:
                step()
            except (OSError, subprocess.TimeoutExpired):
                self.process.kill()
        self.process.wait()
        self.errors.close()


def _parsed(raw: str) -> tuple[dict, list[str]]:
    """The answer, and what is wrong with its envelope."""
    try:
        answer = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {}, [f"the answer is no JSON document ({exc}): {raw[:200]!r}"]
    if isinstance(answer, dict) and set(answer) == {"unsupported"}:
        return answer, []
    if not isinstance(answer, dict) or not isinstance(answer.get("ok"), bool):
        return {}, [f"the answer has no `ok`: {_short(answer)}"]
    code = answer.get("exit")
    if not isinstance(code, int) or isinstance(code, bool) or (code == 0) is not answer["ok"]:
        return answer, [f"`exit` is {_short(code)} beside `ok` {_short(answer['ok'])}"]
    if answer["ok"]:
        held = isinstance(answer.get("result"), dict)
        return answer, [] if held else ["a success with no `result` object"]
    out = []
    for key in ("error", "error_code"):
        if not isinstance(answer.get(key), str) or not answer[key]:
            out.append(f"a refusal with no `{key}`")
    if not isinstance(answer.get("retryable"), bool):
        out.append("a refusal with no `retryable`")
    return answer, out + (["a refusal that carries a `result`"] if "result" in answer else [])


def _not_offered(answer: dict, expect: dict) -> str | None:
    """The reason when ``answer`` says the tool does not do what was asked. Who
    may ask is settled before that, so it is no answer to a caller who may not."""
    if "unsupported" in answer:
        return str(answer["unsupported"])
    code = answer.get("error_code")
    settled = {code, "KB_NOT_FOUND", "FORBIDDEN"}
    if code == "ENGINE_UNSUPPORTED" and expect.get("refused") not in settled:
        return str(answer.get("error"))
    return None


def expectation_problems(expect: dict, answer: dict, disk: dict) -> list[str]:
    """An answer whose envelope is sound against ``expect``."""
    if "result" in expect:
        if not answer["ok"]:
            return [f"refused with {answer['error_code']}: {answer['error']}"]
        return mismatches(expect["result"], answer["result"], "", disk)
    if answer["ok"]:
        return [f"answered {_short(answer['result'])}, expected {expect['refused']}"]
    want, out = expect["refused"], []
    if answer["error_code"] != want:
        out.append(f"refused with {answer['error_code']} ({answer['error']}), expected {want}")
    elif answer["exit"] != expect["exit"]:
        out.append(f"exit {answer['exit']}, expected {expect['exit']}")
    if answer["retryable"] is not expect.get("retryable", answer["retryable"]):
        out.append(f"retryable is {answer['retryable']}")
    for word in expect.get("mentions", []):
        if not _says(answer["error"], word):
            out.append(f"the message does not mention {word!r}: {answer['error']!r}")
    return out


# -- grading ----------------------------------------------------------------


def _filled(value, answers: list[dict]):
    """``params`` with ``{"$answer": [request, key, ...]}`` read from an earlier result."""
    if isinstance(value, dict):
        if set(value) == {"$answer"}:
            number, *keys = value["$answer"]
            found = answers[number].get("result")
            for key in keys:
                found = found[key]
            return found
        return {k: _filled(v, answers) for k, v in value.items()}
    return [_filled(v, answers) for v in value] if isinstance(value, list) else value


def _request(step: dict, callers: dict, answers: list[dict]) -> dict:
    request = {"op": step["op"], "params": _filled(step.get("params", {}), answers)}
    caller = step["caller"] if "caller" in step else callers[step.get("as", "operator")]
    return request if caller is None else {**request, "caller": caller}


def grade_requests(
    steps: list[dict], callers: dict, tool_files: bool, engine: Engine
) -> str | None:
    """Each request in turn: its answer, then every file's bytes. One that is
    not supported does not hide the next, unless it was to change a file."""
    answers: list[dict] = []
    raws: list[str | None] = []
    lacking: NotOffered | None = None
    for number, step in enumerate(steps):
        answers.append({})
        raws.append(None)
        if "by_hand" in step:
            for rel, text in step["by_hand"].items():
                if text is None:
                    (engine.kbs / rel).unlink()
                else:
                    (engine.kbs / rel).write_bytes(text_of(text))
            continue
        at = f"request {number} ({step['op']}): "
        try:
            request = _request(step, callers, answers)
        except (KeyError, IndexError, TypeError):
            if lacking:
                continue
            return f"{at}an earlier answer lacks what it needs"
        # What opening the KBs left of the tool's own is the first request's.
        start = tool_files and number == 0
        before = engine.given if start else snapshot(engine.kbs, tool_files)
        raw = engine.ask(request, at)
        after = snapshot(engine.kbs, tool_files)
        answer, problems = _parsed(raw)
        if reason := _not_offered(answer, step["expect"]):
            if wrote := disk_problems(before, after, {}, None):
                return at + "; ".join(wrote)
            lacking = lacking or NotOffered(at + reason)
            if "after" in step or "creates" in step:
                return lacking
            continue
        if not problems:
            problems = expectation_problems(step["expect"], answer, after)
        problems += disk_problems(before, after, step.get("after", {}), step.get("creates"))
        problems += [f"the answer shows {w!r}" for w in step.get("never", []) if w in raw]
        other = raws[step["alike"]["request"]] if "alike" in step else None
        if other is not None:
            names = step["alike"].get("but_for", [])
            if _anonymous(raw, names) != _anonymous(other, names):
                nth = step["alike"]["request"]
                problems.append(f"differs from the answer to request {nth}: {raw[:300]}")
        if problems:
            return at + "; ".join(problems)
        answers[-1], raws[-1] = answer, raw
    return lacking


def _anonymous(raw: str, names: list[str]) -> str:
    for name in names:
        raw = raw.replace(name, "\x00")
    return raw


def _spelled(value, op: str, caller: str):
    """A matrix row's params or files with ``{op}`` and ``{caller}`` filled."""
    if isinstance(value, dict):
        return {_spelled(k, op, caller): _spelled(v, op, caller) for k, v in value.items()}
    if isinstance(value, list):
        return [_spelled(v, op, caller) for v in value]
    if isinstance(value, str):
        return value.replace("{op}", op.replace(".", "-")).replace("{caller}", caller)
    return value


def grade_row(op: str, vector: dict, callers: dict, engine: Engine) -> str | None:
    """One operation of the authorization matrix, for every caller and KB."""
    row, kbs = vector["rows"][op], vector["kbs"]
    problems: list[str] = []
    missing_support: str | None = None
    said: dict[tuple[str, str], str] = {}
    for state, kb in kbs.items():
        table = row if state == "readable" else vector[state]
        for caller in vector["callers"]:
            verdict = next(v for v in VERDICTS if caller in table.get(v, []))
            request = {
                "op": op,
                "params": {**_spelled(row["params"], op, caller), "kb": kb},
                "caller": callers[caller],
            }
            before = snapshot(engine.kbs)
            raw = said[state, caller] = engine.ask(request, f"{caller} on {state}: ")
            after = snapshot(engine.kbs)
            answer, wrong = _parsed(raw)
            expect = VERDICTS[verdict] or {"result": dict.fromkeys(row["keys"], {})}
            if reason := _not_offered(answer, expect):
                missing_support = f"{caller} on {state}: {reason}"
            elif not wrong and verdict == "ok" and answer["ok"]:
                lost = [k for k in row["keys"] if k not in answer["result"]]
                wrong += [f"no {lost} in the result"] if lost else []
            elif not wrong:
                wrong += expectation_problems(expect, answer, after)
            changed = [p for p in {*before, *after} if before.get(p) != after.get(p)]
            allowed = verdict == "ok" and row.get("writes") and missing_support is None
            stray = [p for p in changed if not allowed or not p.startswith(f"{kb}/")]
            wrong += [f"changed {sorted(stray)}"] if stray else []
            wrong += ["nothing was written"] if allowed and not changed else []
            problems += [f"{caller} on {state}: {w}" for w in wrong]
    for caller in vector["callers"]:
        if caller in vector["unreadable"].get("not_found", []):
            pair = [
                _anonymous(said[state, caller], [kbs[state]]) for state in ("unreadable", "missing")
            ]
            if pair[0] != pair[1]:
                problems.append(f"{caller} can tell an unreadable KB from a missing one: {pair}")
    if problems:
        return "; ".join(problems)
    return NotOffered(missing_support) if missing_support else None


# -- the run ----------------------------------------------------------------


def load_vectors(root: Path, levels: list[str]) -> tuple[list[Vector], list[tuple[str, str]]]:
    """The vectors of ``levels``, and the files there that are not one."""
    callers = json.loads((root / "callers.json").read_text(encoding="utf-8"))
    vectors: list[Vector] = []
    bad: list[tuple[str, str]] = []
    for path in (p for level in levels for p in sorted((root / level).iterdir())):
        case = f"{path.parent.name}/{path.stem}"
        if path.name.startswith("."):
            continue
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
            problem = operation_vector_problem(spec, callers)
            if problem is None and not (root / "fixtures" / spec["fixture"]).is_dir():
                problem = f"no fixture {spec['fixture']!r}"
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            problem = str(exc)
        if problem:
            bad.append((case, f"not a vector: {problem}"))
        elif "rows" in spec:
            for op, row in spec["rows"].items():
                files = {}
                for caller in spec["callers"] if row.get("files") else ():
                    files.update(_spelled(spec["files"], op, caller))
                grade = functools.partial(grade_row, op, spec, callers)
                vectors.append(Vector(f"{case}/{op}", spec, files, grade))
        else:
            strict = bool(spec.get("tool_files"))
            grade = functools.partial(grade_requests, spec["requests"], callers, strict)
            vectors.append(Vector(case, spec, spec.get("files", {}), grade))
    return vectors, bad


def run_vectors(
    vectors: list[Vector], source: Path, adapter: list[str], room: Path, env: dict
) -> dict[str, str | None]:
    """The vectors of one fixture, in one process. When a request ends that
    process, its vector fails and the rest go on against a fresh copy."""
    results: dict[str, str | None] = {}
    waiting = list(vectors)
    for attempt in range(len(vectors)):
        if not waiting:
            break
        files: dict = {}
        for vector in list(waiting):
            if shared := sorted(set(files) & set(vector.files)):
                results[vector.case] = f"not a vector: another one of its fixture has {shared}"
                waiting.remove(vector)
            else:
                files.update(vector.files)
        place = room / str(attempt)
        place.mkdir(parents=True)
        engine = None
        try:
            engine = Engine(adapter, source, files, place, env)
            engine.ask({"op": "kb.list", "params": {}, "caller": OPERATOR})
            given = {p: b for p, b in engine.given.items() if not is_tool_file(p)}
            if wrote := disk_problems(given, snapshot(engine.kbs), {}, None):
                raise EngineEndedError("opening the KBs changed them: " + "; ".join(wrote))
        except EngineEndedError as exc:
            lacks = engine is not None and engine.process.poll() == EX_USAGE
            why = NotOffered("the adapter has no `request`") if lacks else str(exc)
            results.update({v.case: why for v in waiting})
            waiting = []
        while waiting:
            vector = waiting.pop(0)
            try:
                results[vector.case] = vector.grade(engine)
            except EngineEndedError as exc:
                results[vector.case] = str(exc)
                break
        if engine is not None:
            engine.close()
    return results


OPERATOR = {"acting": None, "reach": "local", "grants": None}


def run_operation_levels(
    levels: list[str], adapter: list[str], env: dict, only: list[str], fixtures: list[str]
) -> tuple[list[tuple[str, str | None]], dict[str, str]]:
    """``(case, problem)`` for each case of ``levels``, and each case's ``why``."""
    root = HERE / "operations"
    vectors, bad = load_vectors(root, levels)
    chosen = [
        v
        for v in vectors
        if (not only or any(v.case == o or v.case.startswith(o + "/") for o in only))
        and (not fixtures or v.fixture in fixtures)
    ]
    groups: dict[tuple[str, str], list[Vector]] = {}
    for vector in chosen:
        groups.setdefault((vector.fixture, vector.case if vector.alone else ""), []).append(vector)
    results: dict[str, str | None] = dict(bad)
    with tempfile.TemporaryDirectory(prefix="kb-conformance-") as tmp:
        for number, ((fixture, _), group) in enumerate(groups.items()):
            source = root / "fixtures" / fixture
            results |= run_vectors(group, source, adapter, Path(tmp) / str(number), env)
    order = [case for case, _ in bad] + [v.case for v in chosen]
    return [(case, results[case]) for case in order], {v.case: v.why for v in chosen}


# --------------------------------------------------------------------------
# Known gaps, reporting, main
# --------------------------------------------------------------------------


def read_known_gaps(path: Path | None) -> dict[str, str]:
    if path is None or not path.exists():
        return {}
    gaps: dict[str, str] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        match = GAP_LINE.fullmatch(line.rstrip())
        if match is None:
            raise ValueError(f"{path}:{number}: not `<case>  #<issue>`: {line!r}")
        gaps[match.group("case")] = match.group("issue")
    return gaps


def format_case_excusable(case: str) -> bool:
    """Whether a known-gaps line may excuse this case of L0 or L0+."""
    if case.partition("/")[2].startswith("pin/"):
        return case.endswith(":value")
    return not case.endswith(("/manifest", "/meta-deleted")) and (
        not case.startswith(VECTOR_CLASSES)
        or (case.startswith("rebuild/") and case.endswith(":meta"))
    )


def judged(
    results: list[tuple[str, str | None]], gaps: dict[str, str], excusable
) -> list[tuple[str, str, str]]:
    """``(case, status, note)``: PASS, FAIL, GAP (a failure the list names) or
    UNSUP (the tool says it does not support what was asked)."""
    out = []
    for case, problem in results:
        if problem is None and case in gaps:
            note = f"passes but is on the known-gaps list ({gaps[case]}): remove the line"
            out.append((case, "FAIL", note))
        elif problem is None:
            out.append((case, "PASS", ""))
        elif case in gaps and excusable(case):
            out.append((case, "GAP", f"{gaps[case]}: {problem}"))
        else:
            out.append((case, "UNSUP" if isinstance(problem, NotOffered) else "FAIL", problem))
    return out


def write_json(path: str, adapter: list[str], level_of, cases, whys: dict[str, str]) -> None:
    """The run as data, for ``side_by_side.py``. No times: two runs compare equal."""
    rows = []
    for case, status, note in cases:
        row = {"case": case, "level": level_of(case), "status": status}
        rows.append({**row, **({"note": note} if note else {}), "why": whys.get(case, "")})
    answer = {"tool": Path(adapter[-1]).name, "adapter": adapter, "cases": rows}
    Path(path).write_text(json.dumps(answer, indent=1, ensure_ascii=False) + "\n", "utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="KB format conformance runner (ADR-0055 decision 8, ADR-0061)."
    )
    parser.add_argument(
        "--adapter", required=True, help="the adapter executable, with any arguments (shell-split)"
    )
    parser.add_argument(
        "--level",
        required=True,
        help="L0 (read), L0+ (read and pin), or one or more of L2 (writes), Q (protocol "
        "queries), O3 (refusals), O4 (authorization), separated by commas",
    )
    parser.add_argument("--fixture", action="append", help="run only this fixture (repeatable)")
    parser.add_argument(
        "--vector",
        action="append",
        help="run only this operation case, such as Q/graph-cycle (repeatable)",
    )
    parser.add_argument(
        "--known-gaps",
        help="the adapter's known-gaps file (default: known-gaps/<last word of --adapter>.txt beside this script, if it exists)",
    )
    parser.add_argument(
        "--no-known-gaps", action="store_true", help="report every failing case as FAIL"
    )
    parser.add_argument("--json", metavar="FILE", help="also write every case's result to FILE")
    parser.add_argument("--verbose", "-v", action="store_true", help="print passing cases too")
    args = parser.parse_args(argv)

    levels = args.level.split(",")
    operations = set(levels) <= set(OPERATION_LEVELS)
    if later := [level for level in levels if level in LEVELS_LATER]:
        print(
            f"level {later[0]} is not in this suite yet ({LEVELS_LATER[later[0]]})",
            file=sys.stderr,
        )
        return 2
    if not operations and args.level not in LEVELS_HERE:
        print(
            f"unknown level {args.level!r}; this suite runs {', '.join(LEVELS_HERE)}, or any of "
            f"{','.join(OPERATION_LEVELS)} together",
            file=sys.stderr,
        )
        return 2
    adapter = shlex.split(args.adapter)
    if not adapter:
        print("--adapter is empty", file=sys.stderr)
        return 2

    root = HERE
    home = root / "operations" / "fixtures" if operations else root / "fixtures"
    fixtures = sorted(p.name for p in home.iterdir() if p.is_dir())
    if args.fixture:
        unknown = sorted(set(args.fixture) - set(fixtures))
        if unknown:
            print(
                f"no such fixture: {', '.join(unknown)} (have: {', '.join(fixtures)})",
                file=sys.stderr,
            )
            return 2
        fixtures = [f for f in fixtures if f in args.fixture]

    if args.no_known_gaps:
        gaps_path = None
    elif args.known_gaps:
        gaps_path = Path(args.known_gaps)
    else:
        gaps_path = root / "known-gaps" / (Path(adapter[-1]).name + ".txt")
    try:
        gaps = read_known_gaps(gaps_path)
        lists = load_meta_lists(root / "meta-lists.json")
    except (ValueError, KeyError, OSError) as exc:
        print(f"cannot start: {exc}", file=sys.stderr)
        return 2

    env_base = {k: v for k, v in os.environ.items() if not k.startswith("CONFORMANCE_")}
    if operations:
        only = args.vector or []
        found, whys = run_operation_levels(levels, adapter, env_base, only, args.fixture or [])
        if not found:
            print(f"no such case: {', '.join(only)}", file=sys.stderr)
            return 2
        bad = {c for c, problem in found if str(problem).startswith("not a vector")}
        cases = judged(found, gaps, lambda case: case not in bad)
        whole = not only and not args.fixture
        due = [g for g in gaps if whole and g.partition("/")[0] in levels]
        level_of = lambda case: case.partition("/")[0]  # noqa: E731
    else:
        pin, whys = args.level == "L0+", {}
        results = run_format_level(root, fixtures, adapter, lists, env_base, pin, not args.fixture)
        cases = judged(results, gaps, format_case_excusable)
        selected = tuple(f"{f}/" for f in fixtures)
        due = [
            g
            for g in gaps
            if (pin or not g.partition("/")[2].startswith("pin/"))
            and (g.startswith(selected) or (not args.fixture and g.startswith(VECTOR_CLASSES)))
        ]
        level_of = lambda case: args.level  # noqa: E731
    seen = {case for case, _, _ in cases}
    for case in sorted(set(due) - seen):
        note = f"on the known-gaps list ({gaps[case]}) but no such case: remove the line"
        cases.append((case, "FAIL", note))
    for case, status, note in cases:
        if status != "PASS" or args.verbose:
            print(f"{status:4} {case}" + (f"  -- {note}" if note else ""))
    if args.json:
        write_json(args.json, adapter, level_of, cases, whys)
    for level in levels:
        counts = dict.fromkeys(("PASS", "FAIL", "GAP", "UNSUP"), 0)
        for case, status, _ in cases:
            counts[status] += level_of(case) == level
        unsupported = f", {counts['UNSUP']} unsupported" if operations else ""
        over = "" if operations else f"{len(fixtures)} fixtures; "
        print(
            f"{level}: {counts['PASS']} passed, {counts['GAP']} known gaps, {counts['FAIL']} failed"
            f"{unsupported} ({over}adapter {' '.join(adapter)})"
        )
    return 1 if any(status == "FAIL" for _, status, _ in cases) else 0


def run_format_level(
    root: Path, fixtures: list[str], adapter: list[str], lists, env_base: dict, pin: bool, whole
) -> list[tuple[str, str | None]]:
    """Every case of L0, or of L0+ with ``pin``."""
    results = check_hash_vectors(root / "meta" / "hash")
    results += check_filename_vectors(root / "meta" / "filename")
    results += check_tool_vectors(root / "meta" / "parse", "parse")
    results += check_tool_vectors(root / "meta" / "rebuild", "rebuild")
    results += check_tool_vectors(root / "meta" / "convert", "convert")
    results += check_tool_vectors(root / "meta" / "inline", "inline")
    with tempfile.TemporaryDirectory(prefix="kb-conformance-") as tmp:
        for name in fixtures:
            results.extend(run_fixture(name, root, adapter, lists, Path(tmp), env_base, pin=pin))
        if whole:
            results += check_rebuild_values(root / "meta" / "rebuild", adapter, Path(tmp), env_base)
    return results


if __name__ == "__main__":
    sys.exit(main())
