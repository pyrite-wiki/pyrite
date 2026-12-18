"""`meta_fields`: the declaration, its checks and `value_hash` (#2568, ADR-0055).

The never-meta and split lists come from `conformance/meta-lists.json`, the
one machine-readable copy (ADR-0055 3a.3); the code's lists are pinned
against it here, never against the ADR's Markdown. The `value_hash` vectors
under `conformance/meta/hash/` carry hand-written canonical JSON; their
hashes are `hashlib` over that text, so a vector checks the code, not the
other way round.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from pyrite.schema.kb_schema import KBSchema
from pyrite.schema.meta_fields import (
    NEVER_META,
    SPLIT_LISTS,
    UnhashableValueError,
    canonical_json,
    meta_fields_findings,
    meta_spec_for,
    unhashable_reason,
    value_hash,
)
from pyrite.utils.yaml import load_yaml

ROOT = Path(__file__).resolve().parents[1]
LISTS = json.loads((ROOT / "conformance" / "meta-lists.json").read_text("utf-8"))
VECTORS = json.loads((ROOT / "conformance" / "meta" / "hash" / "vectors.json").read_text("utf-8"))


# --- the lists ---------------------------------------------------------------


def test_never_meta_is_the_conformance_list():
    assert NEVER_META == frozenset(LISTS["never_meta"])


def test_split_lists_are_the_conformance_lists():
    assert {k: tuple(v) for k, v in LISTS["split_lists"].items()} == SPLIT_LISTS


def test_every_split_list_field_is_never_meta():
    assert set(LISTS["split_lists"]) <= set(LISTS["never_meta"])


# --- value_hash --------------------------------------------------------------

HASHABLE = [c for c in VECTORS["cases"] if "error" not in c]
REFUSED = [c for c in VECTORS["cases"] if "error" in c]


def test_vectors_cover_the_issue_cases():
    names = {c["name"] for c in VECTORS["cases"]}
    for needed in (
        "int-leading-zero",
        "float-exponent",
        "float-integral",
        "yes-is-a-string",
        "date",
        "utf16-key-order",
        "refused-inf",
        "claim-split-keys-left-out",
        "claim-without-split-keys",
    ):
        assert needed in names


@pytest.mark.parametrize("case", HASHABLE, ids=[c["name"] for c in HASHABLE])
def test_vector_hash(case):
    item = load_yaml(case["yaml"])
    # The file's own hash is hashlib over its hand-written canonical text.
    assert (
        case["value_hash"]
        == "sha256:" + hashlib.sha256(case["canonical"].encode("utf-8")).hexdigest()
    )
    assert value_hash(case["field"], item) == case["value_hash"]


@pytest.mark.parametrize("case", REFUSED, ids=[c["name"] for c in REFUSED])
def test_vector_refused(case):
    item = load_yaml(case["yaml"])
    with pytest.raises(UnhashableValueError) as info:
        value_hash(case["field"], item)
    assert info.value.reason == case["error"]
    # The write path's check names the same reason without raising.
    assert unhashable_reason(item) == case["error"]


@pytest.mark.parametrize("case", HASHABLE, ids=[c["name"] for c in HASHABLE])
def test_hashable_vectors_have_no_reason(case):
    assert unhashable_reason(load_yaml(case["yaml"])) is None


def test_split_keys_do_not_change_the_hash():
    with_keys = {"id": "k1", "value": "7", "outcome": "verified", "checked": "2026-12-01"}
    without = {"id": "k1", "value": "7"}
    assert value_hash("claims", with_keys) == value_hash("claims", without)


def test_a_value_change_changes_the_hash():
    assert value_hash("claims", {"id": "k1", "value": "7"}) != value_hash(
        "claims", {"id": "k1", "value": "8"}
    )


def test_canonical_json_keeps_non_split_keys():
    assert canonical_json({"b": 1, "a": [True, None]}) == '{"a":[true,null],"b":1}'


# --- the declaration ---------------------------------------------------------


def _schema(meta_fields, *, top=None, fields=None, aliases=None) -> KBSchema:
    t: dict = {"meta_fields": meta_fields}
    if fields:
        t["fields"] = fields
    if aliases:
        t["field_aliases"] = aliases
    data: dict = {"types": {"claim_note": t}}
    if top is not None:
        data["meta_fields"] = top
    return KBSchema.from_dict(data)


def test_no_meta_fields_is_not_opted_in():
    assert meta_spec_for(KBSchema.from_dict({"types": {"claim_note": {}}}), "claim_note") is None
    assert meta_spec_for(KBSchema.from_dict({}), "note") is None


def test_an_empty_list_takes_the_type_out():
    assert meta_spec_for(_schema([]), "claim_note") is None


def test_defaults_opts_in_to_nothing_in_this_release():
    schema = _schema("defaults", top="defaults")
    assert meta_spec_for(schema, "claim_note") is None
    findings = meta_fields_findings(schema)
    assert any("defaults" in f["message"] and f["severity"] == "warning" for f in findings)


def test_whole_fields_and_split_sub_keys_are_read():
    spec = meta_spec_for(
        _schema(["revision_log", "claims[].outcome", "claims[].checked", "sources[].verified"]),
        "claim_note",
    )
    assert spec is not None
    assert spec.whole == frozenset({"revision_log"})
    assert spec.item_subkeys == {"claims": ("outcome", "checked"), "sources": ("verified",)}


@pytest.mark.parametrize("key", sorted(LISTS["never_meta"]))
def test_a_never_meta_key_is_refused_whole(key):
    schema = _schema([key, "revision_log"])
    spec = meta_spec_for(schema, "claim_note")
    assert spec is not None and key not in spec.whole and "revision_log" in spec.whole
    errors = [f for f in meta_fields_findings(schema) if f["severity"] == "error"]
    assert len(errors) == 1 and f"`{key}`" in errors[0]["message"]


@pytest.mark.parametrize(
    "path", ["sources[].url", "claims[].value", "links[].relation", "corrections[].why", "tags[]"]
)
def test_a_sub_key_off_the_split_list_is_refused(path):
    schema = _schema([path])
    assert meta_spec_for(schema, "claim_note") is None
    (error,) = [f for f in meta_fields_findings(schema) if f["severity"] == "error"]
    assert path in error["message"]
    field = path.split("[")[0]
    for allowed in LISTS["split_lists"].get(field, []):
        assert allowed in error["message"]
    if field not in LISTS["split_lists"]:
        assert "none" in error["message"]


@pytest.mark.parametrize(
    ("path", "spelling"),
    [
        ("sources[0].verified", "sources[].verified"),
        ("claims.outcome", "claims[].outcome"),
        # Any index the path parser reads is one item (cold read S2).
        ("claims[-1].outcome", "claims[].outcome"),
        ("claims[ 0 ].outcome", "claims[].outcome"),
    ],
)
def test_an_index_or_a_missing_brackets_is_refused_with_the_bracket_spelling(path, spelling):
    schema = _schema([path])
    assert meta_spec_for(schema, "claim_note") is None
    (error,) = [f for f in meta_fields_findings(schema) if f["severity"] == "error"]
    assert path in error["message"] and spelling in error["message"]


def test_checks_run_on_the_canonical_key():
    schema = _schema(["metadata.status", "headline"], aliases={"headline": "title"})
    assert meta_spec_for(schema, "claim_note") is None
    messages = " ".join(f["message"] for f in meta_fields_findings(schema))
    assert "`status`" in messages and "`title`" in messages


def test_a_declaration_that_is_not_a_list_is_reported():
    schema = _schema("revision_log")
    assert meta_spec_for(schema, "claim_note") is None
    assert any(f["severity"] == "error" for f in meta_fields_findings(schema))


def test_a_lone_surrogate_is_refused_not_raised():
    """Cold read N4: a string with no UTF-8 form has no canonical JSON."""
    assert unhashable_reason({"value": "\ud800"}) == "unsupported_value"
    assert unhashable_reason({"\ud800": 1}) == "unsupported_value"
    with pytest.raises(UnhashableValueError) as caught:
        value_hash("claims", {"value": "\ud800"})
    assert caught.value.reason == "unsupported_value"


def test_schema_validate_reports_declarations_through_the_cli(tmp_path):
    """Cold read S8: `pyrite schema validate` (check `schema_meta_fields`)
    reports a refused declaration as an error and `defaults` as a warning."""
    from pyrite.config import KBConfig
    from tests._world import build_world

    kb = tmp_path / "decl"
    kb.mkdir()
    (kb / "kb.yaml").write_text(
        "name: decl\nmeta_fields: defaults\ntypes:\n  note:\n    meta_fields:\n"
        "    - title\n    - claims[].outcome\n"
    )
    (kb / "n1.md").write_text("---\nid: n1\ntype: note\ntitle: N\n---\nB.\n")
    world = build_world(tmp_path, kbs=[KBConfig(name="decl", path=kb)])
    try:
        result = world.cli("schema", "validate", str(kb))
    finally:
        world.close()
    out = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert "x [schema_meta_fields]" in out and "`title` cannot be declared meta" in out
    assert "! [schema_meta_fields]" in out and "`defaults` is defined from 0.28" in out
    assert "1 errors, 1 warnings" in out
