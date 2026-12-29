#!/usr/bin/env python3
"""Run the KB format conformance suite against one tool's adapter (ADR-0055 decision 8).

    python3 conformance/run.py --adapter <executable> --level L0|L0+ [--fixture NAME]
                               [--known-gaps FILE] [--verbose]

Stdlib only. It imports nothing from Pyrite and parses no YAML: it compares the
adapter's answers and the bytes it writes with the goldens under ``expected/``.
``ADAPTER.md`` specifies the adapter protocol and ``README.md`` the layout.

L0 (read), per fixture:

* ``<fixture>/manifest``: every declaration the manifest marks ``accepted``
  keeps to ``meta-lists.json`` (the never-meta list, ADR-0055 3a.2, and the
  closed split lists, 3a.3, and the reserved sub-key names, 3.2). A known-gaps line cannot excuse this case: a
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

A failing case named in the known-gaps file (``<case>  #<issue>``) is reported
as GAP and does not fail the run; a listed case that passes, or that no longer
exists, fails it, so the list only shrinks.

Exit status: 0 when no case fails, 1 when one does, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LEVELS_HERE = ("L0", "L0+")
LEVELS_LATER = {"L1": "#2580", "L2": "#2581", "L3": "#2582"}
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


def load_reserved_sub_keys(path: Path) -> frozenset[str]:
    """The names no mapping's sub-key may be declared under: a record keeps
    them for itself in ``data``, beside the sub-keys it holds (3.2, rule 9)."""
    names = json.loads(path.read_text(encoding="utf-8")).get("reserved_sub_keys")
    if not isinstance(names, list) or not all(isinstance(k, str) for k in names):
        raise ValueError(f"{path}: reserved_sub_keys must be a list of strings")
    return frozenset(names)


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
    declaration: str,
    never_meta: frozenset[str],
    split_lists: dict[str, frozenset[str]],
    reserved: frozenset[str] = frozenset(),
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
    if rest[0]["name"] in reserved:
        return "reserved_sub_key"  # review.moved: a key the record keeps for itself
    return None  # any other key of a mapping: the author's declaration is trusted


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
    never_meta, split_lists, reserved = lists

    # Declarations the manifest accepts must keep to the contract's lists.
    bad = []
    for decl in decl_manifest["declarations"]:
        if decl["expected"] == "accepted":
            reason = declaration_refusal(decl["declaration"], never_meta, split_lists, reserved)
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="KB format conformance runner (ADR-0055 decision 8)."
    )
    parser.add_argument(
        "--adapter", required=True, help="the adapter executable, with any arguments (shell-split)"
    )
    parser.add_argument("--level", required=True, help="L0 (read) or L0+ (read and pin)")
    parser.add_argument("--fixture", action="append", help="run only this fixture (repeatable)")
    parser.add_argument(
        "--known-gaps",
        help="the adapter's known-gaps file (default: known-gaps/<adapter file name>.txt beside this script, if it exists)",
    )
    parser.add_argument(
        "--no-known-gaps", action="store_true", help="report every failing case as FAIL"
    )
    parser.add_argument("--verbose", "-v", action="store_true", help="print passing cases too")
    args = parser.parse_args(argv)

    if args.level in LEVELS_LATER:
        print(
            f"level {args.level} is not in this suite yet ({LEVELS_LATER[args.level]})",
            file=sys.stderr,
        )
        return 2
    if args.level not in LEVELS_HERE:
        print(
            f"unknown level {args.level!r}; this suite runs {', '.join(LEVELS_HERE)}",
            file=sys.stderr,
        )
        return 2
    adapter = shlex.split(args.adapter)
    if not adapter:
        print("--adapter is empty", file=sys.stderr)
        return 2

    root = HERE
    fixtures = sorted(p.name for p in (root / "fixtures").iterdir() if p.is_dir())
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
        lists = (
            *load_meta_lists(root / "meta-lists.json"),
            load_reserved_sub_keys(root / "meta-lists.json"),
        )
    except (ValueError, KeyError, OSError) as exc:
        print(f"cannot start: {exc}", file=sys.stderr)
        return 2

    env_base = {k: v for k, v in os.environ.items() if not k.startswith("CONFORMANCE_")}
    results = check_hash_vectors(root / "meta" / "hash")
    results += check_filename_vectors(root / "meta" / "filename")
    results += check_tool_vectors(root / "meta" / "parse", "parse")
    results += check_tool_vectors(root / "meta" / "rebuild", "rebuild")
    results += check_tool_vectors(root / "meta" / "convert", "convert")
    results += check_tool_vectors(root / "meta" / "inline", "inline")
    pin = args.level == "L0+"
    with tempfile.TemporaryDirectory(prefix="kb-conformance-") as tmp:
        for name in fixtures:
            results.extend(run_fixture(name, root, adapter, lists, Path(tmp), env_base, pin=pin))
        if args.fixture is None:
            results += check_rebuild_values(root / "meta" / "rebuild", adapter, Path(tmp), env_base)

    counts = {"PASS": 0, "FAIL": 0, "GAP": 0}
    seen = set()
    for case, problem in results:
        seen.add(case)
        excusable = not case.endswith(("/manifest", "/meta-deleted")) and (
            not case.startswith(VECTOR_CLASSES)
            or case.startswith("rebuild/")
            and case.endswith(":meta")
        )
        if case.partition("/")[2].startswith("pin/"):
            excusable = case.endswith(":value")
        if problem is None and case in gaps:
            status, note = (
                "FAIL",
                f"passes but is on the known-gaps list ({gaps[case]}): remove the line",
            )
        elif problem is None:
            status, note = "PASS", ""
        elif case in gaps and excusable:
            status, note = "GAP", f"{gaps[case]}: {problem}"
        else:
            status, note = "FAIL", problem
        counts[status] += 1
        if status != "PASS" or args.verbose:
            print(f"{status:4} {case}" + (f"  -- {note}" if note else ""))
    selected = tuple(f"{f}/" for f in fixtures)
    for case in sorted(gaps):
        if not pin and case.partition("/")[2].startswith("pin/"):
            continue
        in_scope = case.startswith(selected) or (
            args.fixture is None and case.startswith(VECTOR_CLASSES)
        )
        if case not in seen and in_scope:
            counts["FAIL"] += 1
            print(
                f"FAIL {case}  -- on the known-gaps list ({gaps[case]}) but no such case: remove the line"
            )
    print(
        f"{args.level}: {counts['PASS']} passed, {counts['GAP']} known gaps, {counts['FAIL']} failed "
        f"({len(fixtures)} fixtures; adapter {' '.join(adapter)})"
    )
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
