"""The `.kb/meta/` ledger, read by the shared vectors (#2569, ADR-0055 3.2, 3a.4, 8.7).

Every case here is a file under ``conformance/meta/filename/``, ``parse/`` or
``rebuild/``: language-neutral JSON written by hand from ADR-0055, which any
other implementation reads the same way. This file only maps Pyrite's answer
onto the vector's ``expected``; it computes no expected value itself.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pyrite.schema import meta_ledger
from pyrite.schema.kb_schema import KBSchema
from pyrite.schema.meta_fields import meta_spec_for
from pyrite.utils.frontmatter import load_frontmatter

META = Path(__file__).resolve().parent.parent / "conformance" / "meta"


def _vectors(kind: str) -> list[str]:
    return sorted(p.stem for p in (META / kind).glob("*.json"))


def _load(kind: str, name: str) -> dict:
    return json.loads((META / kind / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", _vectors("filename"))
def test_each_filename_vector(name):
    vector = _load("filename", name)
    given, want = vector["input"], vector["expected"]
    if "id" in given:
        assert meta_ledger.ledger_name(given["id"]) == want["name"]
        # Every name a writer spells is read back as itself.
        read = meta_ledger.read_ledger_name(want["name"])
        if read.kind == "direct":
            assert read.entry_id == given["id"]
        else:
            assert read.kind == "hashed"
    elif "name" in given:
        read = meta_ledger.read_ledger_name(given["name"])
        if "id" in want:
            assert (read.kind, read.entry_id) == ("direct", want["id"])
        elif "hashed" in want:
            assert read.kind == "hashed"
        else:
            assert want == {"refuse": "not_a_ledger_name"}
            assert read.kind == "refused"
    else:
        a, b = given["ids"]
        same = meta_ledger.ledger_key(a) == meta_ledger.ledger_key(b)
        assert same is want["same_ledger"]


def test_the_filename_vectors_cover_every_case_adr_0055_names():
    """8.7: both forms, 180 and 181 bytes, % and /, non-ASCII, the --h shape,
    a %2f name that is not read, a case-only pair."""
    names = set(_vectors("filename"))
    for needed in (
        "plain-id",
        "slash",
        "percent",
        "non-ascii",
        "id-180-bytes",
        "id-181-bytes",
        "direct-form-shaped-like-a-hash",
        "decode-lowercase-escape-refused",
        "case-only-pair",
    ):
        assert needed in names


def test_fnv1a_128_matches_the_published_values():
    # FNV-1a 128 of "" is the offset basis; of "a", the published test value.
    assert meta_ledger.fnv1a_128(b"") == "6c62272e07bb014262b821756295c58d"
    assert meta_ledger.fnv1a_128(b"a") == "d228cb696f1a8caf78912b704e4a8964"


@pytest.mark.parametrize("name", _vectors("parse"))
def test_each_parse_vector(name):
    vector = _load("parse", name)
    records, skipped = meta_ledger.parse_ledger(vector["input"]["text"])
    assert [r["id"] for r in records] == vector["expected"]["records"]
    assert [s["line"] for s in skipped] == vector["expected"]["skipped"]


def _spec(entry_type: str, declared: list[str]):
    schema = KBSchema.from_dict({"types": {entry_type: {"meta_fields": declared}}})
    spec = meta_spec_for(schema, entry_type)
    assert spec is not None, declared
    return spec


def _as_vector(rebuilt: dict) -> dict:
    """Pyrite's ``kb_meta`` in the vector's terms: ids per class."""
    records = rebuilt["records"]
    return {
        "fields": rebuilt["fields"],
        "unknown": rebuilt["unknown"],
        "current": [r["id"] for r in records if r["status"] == "current"],
        "history": [r["id"] for r in records if r["status"] == "history"],
        "stale": [r["id"] for r in rebuilt["stale"]],
        "orphaned": [r["id"] for r in rebuilt["orphaned"]],
        "duplicates": [i for d in rebuilt["duplicates"] for i in d["records"]],
        "both": rebuilt["both"],
    }


@pytest.mark.parametrize("name", _vectors("rebuild"))
def test_each_rebuild_vector(name):
    vector = _load("rebuild", name)
    given = vector["input"]
    fields, body = load_frontmatter(given["entry"])
    records, skipped = meta_ledger.parse_ledger(given["ledger"])
    assert not skipped
    rebuilt = meta_ledger.rebuild(
        fields,
        body,
        _spec(fields["type"], given["declared"]),
        records,
        ledger={"name": "x.jsonl", "read": True},
    )
    assert _as_vector(rebuilt) == vector["expected"]


def test_the_rebuild_vectors_cover_every_case_adr_0055_names():
    """8.7: records to field values, ordering, orphans, stale records, one URL
    cited twice, the deletion boundary, a merge after it, a hand delete."""
    names = set(_vectors("rebuild"))
    for needed in (
        "later-line-wins",
        "orphaned-key",
        "stale-claim-value-edited",
        "one-url-cited-twice",
        "deletion-boundary",
        "merge-after-boundary",
        "hand-delete-no-boundary",
        "duplicates-attach-to-neither",
        "no-ledger",
    ):
        assert needed in names


def test_the_surface_tests_copies_of_the_rebuild_vectors_are_the_vectors():
    """``tests/_kb_meta_inputs.py`` holds literal copies so the surface tests
    collect without this change (verify-red); they must stay the vectors."""
    from tests._kb_meta_inputs import INPUTS

    for name, copy in INPUTS.items():
        vector = _load("rebuild", name)
        assert copy == {**vector["input"], "both": vector["expected"]["both"]}, name


def test_every_link_into_kb_format_names_a_heading_it_has():
    """A `kb-format.md#anchor` link in the docs lands on a heading (GitHub's
    slug: lower case, punctuation but `-` and `_` dropped, spaces as `-`)."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    page = (root / "docs" / "kb-format.md").read_text(encoding="utf-8")
    slugs = {
        re.sub(r"[^\w\- ]", "", m.group(1).strip().lower()).replace(" ", "-")
        for m in re.finditer(r"^#{1,6} +(.+)$", page, re.MULTILINE)
    }
    links = {
        (doc.name, anchor)
        for doc in (root / "docs").rglob("*.md")
        for anchor in re.findall(r"kb-format\.md#([\w\-]+)", doc.read_text(encoding="utf-8"))
    }
    assert links, "no link into kb-format.md to check"
    assert {(d, a) for d, a in links if a not in slugs} == set()


def _case_insensitive_stat(monkeypatch, directory):
    """Make ``os.stat`` in ``meta_ledger`` answer as a case-insensitive disk
    (the macOS default) does for ``directory``: any spelling that folds equal
    to a stored name stats as that file. ``os.listdir`` stays real, and shows
    each name as stored, as it does on that disk."""
    import os as real_os

    stored = {n.casefold(): n for n in real_os.listdir(directory)}
    real_stat = real_os.stat

    def stat(path, *a, **k):
        path = Path(path)
        if path.parent == directory and path.name.casefold() in stored:
            path = directory / stored[path.name.casefold()]
        return real_stat(path, *a, **k)

    monkeypatch.setattr(meta_ledger.os, "stat", stat)


def test_a_ledger_named_in_another_case_is_not_this_ids_on_a_case_insensitive_disk(
    tmp_path, monkeypatch
):
    """ADR-0055 3.2 keeps case in the name: on a case-insensitive disk the
    name ``river-survey.jsonl`` opens ``River-Survey.jsonl``, which is not
    this id's ledger. The read looks the name up without listing
    ``.kb/meta/`` (``named_exactly``), and lists it only on such a disk."""
    directory = tmp_path / ".kb" / "meta"
    directory.mkdir(parents=True)
    (directory / "River-Survey.jsonl").write_text("")
    _case_insensitive_stat(monkeypatch, directory)
    assert meta_ledger.named_exactly(tmp_path, "River-Survey.jsonl") is True
    assert meta_ledger.named_exactly(tmp_path, "river-survey.jsonl") is False


def test_a_case_sensitive_disk_needs_no_listing_to_know_the_name(tmp_path, monkeypatch):
    probe_lower = tmp_path / ".case-probe"
    probe_upper = tmp_path / ".CASE-PROBE"
    probe_lower.write_text("", encoding="utf-8")
    try:
        if probe_upper.exists() and os.path.samestat(os.stat(probe_lower), os.stat(probe_upper)):
            pytest.skip("requires a case-sensitive filesystem")
    finally:
        probe_lower.unlink(missing_ok=True)

    directory = tmp_path / ".kb" / "meta"
    directory.mkdir(parents=True)
    (directory / "river-survey.jsonl").write_text("")

    def no_listing(*_a, **_k):
        raise AssertionError("listed .kb/meta/")

    monkeypatch.setattr(meta_ledger.os, "listdir", no_listing)
    assert meta_ledger.named_exactly(tmp_path, "river-survey.jsonl") is True


def test_the_kept_listing_follows_the_directory_on_a_case_insensitive_disk(tmp_path, monkeypatch):
    """``named_exactly`` lists ``.kb/meta/`` once and keeps the listing while
    the directory's stat is unchanged; a rename moves its mtime, so the next
    answer sees the new name. A directory changed within the last two seconds
    is listed again each time (a change in the same clock tick would not move
    a coarse mtime)."""
    import os as real_os
    import sys
    import time

    directory = tmp_path / ".kb" / "meta"
    directory.mkdir(parents=True)
    (directory / "River-Survey.jsonl").write_text("")
    old = time.time() - 3600
    real_os.utime(directory, (old, old))
    calls: list[int] = []
    real_listdir = real_os.listdir

    def listdir(path, *a, **k):
        # Counted when the meta reader lists, not when the simulated disk does.
        if Path(path) == directory and sys._getframe(1).f_code.co_filename == meta_ledger.__file__:
            calls.append(1)
        return real_listdir(path, *a, **k)

    monkeypatch.setattr(meta_ledger.os, "listdir", listdir)

    real_stat = real_os.stat

    def stat(path, *a, **k):
        # A case-insensitive disk, as stored now (the helper above snapshots).
        p = Path(path)
        if p.parent == directory:
            stored = {n.casefold(): n for n in real_listdir(directory)}
            p = directory / stored.get(p.name.casefold(), p.name)
        return real_stat(p, *a, **k)

    monkeypatch.setattr(meta_ledger.os, "stat", stat)

    def answer(name: str) -> bool:
        return meta_ledger.named_exactly(tmp_path, name)

    assert [answer("river-survey.jsonl") for _ in range(3)] == [False] * 3
    assert len(calls) == 1, "kept while the directory is unchanged"
    (directory / "River-Survey.jsonl").rename(directory / "river-survey.jsonl")
    assert answer("river-survey.jsonl") is True  # mtime moved: listed again
    assert answer("River-Survey.jsonl") is False
    assert len(calls) == 3, "a directory changed this second is not kept"
