"""`meta_fields`: the declaration, its checks and `value_hash` (#2568, ADR-0055).

The never-meta and split lists come from `conformance/meta-lists.json`, the
one machine-readable copy (ADR-0055 3a.3); the code's lists are pinned
against it here, never against the ADR's Markdown. The `value_hash` vectors
below carry hand-written canonical JSON, and the expected hash is `hashlib`
over that text, so a case checks the code, not the other way round.

These cases are this PR's unit tests of `value_hash` behaviour, not a second
copy of the conformance vectors: #2597 owns `conformance/meta/hash/` (one
file per vector). Each name starts `unit-` so it is never mistaken for, or
"synced" with, the conformance vector of a similar name.

TODO(#2604): once #2597 is on `dev`, run `value_hash` against
`conformance/meta/hash/*.json`. Two of its vectors need more than this code
has: `key-duplicate` expects `refuse: duplicate_key` (here the YAML loader
refuses the file first, `test_a_duplicate_key_never_reaches_the_hash`), and
the `entry-content*` vectors need an entry hash that does not exist yet.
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
    item_match_hash,
    meta_fields_findings,
    meta_spec_for,
    unhashable_reason,
    value_hash,
)
from pyrite.utils.yaml import load_yaml

ROOT = Path(__file__).resolve().parents[1]
LISTS = json.loads((ROOT / "conformance" / "meta-lists.json").read_text("utf-8"))


# --- the lists ---------------------------------------------------------------


def test_never_meta_is_the_conformance_list():
    assert NEVER_META == frozenset(LISTS["never_meta"])


def test_split_lists_are_the_conformance_lists():
    assert {k: tuple(v) for k, v in LISTS["split_lists"].items()} == SPLIT_LISTS


def test_every_split_list_field_is_never_meta():
    assert set(LISTS["split_lists"]) <= set(LISTS["never_meta"])


# --- value_hash --------------------------------------------------------------

#: ``(name, field, yaml, canonical JSON written by hand)``.
HASHABLE = [
    ("unit-int-leading-zero", "claims", "id: k1\nvalue: 012\n", '{"id":"k1","value":12}'),
    ("unit-int-octal-hex", "claims", "id: k1\na: 0o7\nb: 0x1F\n", '{"a":7,"b":31,"id":"k1"}'),
    ("unit-float-exponent", "claims", "id: k1\nvalue: 1e3\n", '{"id":"k1","value":1000}'),
    ("unit-float-integral", "claims", "id: k1\nvalue: 1.0\n", '{"id":"k1","value":1}'),
    ("unit-float-negative-zero", "claims", "id: k1\nvalue: -0.0\n", '{"id":"k1","value":0}'),
    (
        "unit-float-fraction",
        "claims",
        "id: k1\na: 0.1\nb: 1.5e-7\nc: 1e21\n",
        '{"a":0.1,"b":1.5e-7,"c":1e+21,"id":"k1"}',
    ),
    ("unit-yes-is-a-string", "claims", "id: k1\nvalue: yes\n", '{"id":"k1","value":"yes"}'),
    (
        "unit-booleans-and-null",
        "claims",
        "id: k1\na: true\nb: false\nc: ~\nd:\n",
        '{"a":true,"b":false,"c":null,"d":null,"id":"k1"}',
    ),
    ("unit-date", "claims", "id: k1\nwhen: 2026-12-01\n", '{"id":"k1","when":"2026-12-01"}'),
    (
        "unit-quoted-date-hashes-as-the-date",
        "claims",
        'id: k1\nwhen: "2026-12-01"\n',
        '{"id":"k1","when":"2026-12-01"}',
    ),
    (
        "unit-datetime-with-offset-is-utc",
        "claims",
        "id: k1\nat: 2026-12-01T10:00:00.500+02:00\n",
        '{"at":"2026-12-01T08:00:00.5Z","id":"k1"}',
    ),
    (
        "unit-utf16-key-order",
        "claims",
        'id: k1\n"\\uE000": a\n"\\U0001F600": b\n',
        '{"id":"k1","😀":"b","\ue000":"a"}',
    ),
    (
        "unit-string-escapes",
        "claims",
        'id: k1\nvalue: "a\\"b\\\\c\\nd\\u0001"\n',
        '{"id":"k1","value":"a\\"b\\\\c\\nd\\u0001"}',
    ),
    (
        "unit-nested",
        "claims",
        "id: k1\nvalue: {z: [1, two], a: null}\n",
        '{"id":"k1","value":{"a":null,"z":[1,"two"]}}',
    ),
    (
        "unit-claim-split-keys-left-out",
        "claims",
        'id: k1\ntype: number\nvalue: "7"\noutcome: verified\nchecked: "2026-12-01"\nread: true\nfound_by: a\nverified_by: b\n',
        '{"id":"k1","type":"number","value":"7"}',
    ),
    (
        "unit-claim-without-split-keys",
        "claims",
        'id: k1\ntype: number\nvalue: "7"\n',
        '{"id":"k1","type":"number","value":"7"}',
    ),
    (
        "unit-source-split-keys-left-out",
        "sources",
        "url: https://example.org/a\ntitle: A\nverified: true\nverified_date: 2026-12-01\nverified_by: b\narchive_url: https://archive.example/a\nconfidence: high\n",
        '{"title":"A","url":"https://example.org/a"}',
    ),
]

#: ``(name, field, yaml, reason)``: no canonical JSON.
REFUSED = [
    ("unit-refused-inf", "claims", "id: k1\nvalue: .inf\n", "non_finite"),
    ("unit-refused-nan", "claims", "id: k1\nvalue: .nan\n", "non_finite"),
    ("unit-refused-big-int", "claims", "id: k1\nvalue: 9007199254740992\n", "integer_out_of_range"),
    (
        "unit-refused-naive-datetime",
        "claims",
        "id: k1\nat: 2026-12-01T10:00:00\n",
        "datetime_without_offset",
    ),
    ("unit-refused-non-string-key", "claims", "id: k1\nvalue: {1: x}\n", "non_string_key"),
]


def test_cases_cover_the_issue_cases():
    names = {c[0].removeprefix("unit-") for c in HASHABLE + REFUSED}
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


@pytest.mark.parametrize(
    ("name", "field", "text", "canonical"), HASHABLE, ids=[c[0] for c in HASHABLE]
)
def test_value_hash_is_sha256_of_the_hand_written_canonical_json(name, field, text, canonical):
    item = load_yaml(text)
    want = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert value_hash(field, item) == want
    assert unhashable_reason(item) is None


@pytest.mark.parametrize(("name", "field", "text", "reason"), REFUSED, ids=[c[0] for c in REFUSED])
def test_value_hash_refuses_a_value_with_no_canonical_json(name, field, text, reason):
    item = load_yaml(text)
    with pytest.raises(UnhashableValueError) as info:
        value_hash(field, item)
    assert info.value.reason == reason
    # The write path's check names the same reason without raising.
    assert unhashable_reason(item) == reason


def test_a_lone_surrogate_is_refused_not_raised():
    """N4: JCS writes UTF-8; a lone surrogate has none, so it is a refusal."""
    for item in ({"id": "k1", "value": "\ud800"}, {"id": "k1", "\ud800": "x"}):
        with pytest.raises(UnhashableValueError) as info:
            value_hash("claims", item)
        assert info.value.reason == "invalid_string"
        assert unhashable_reason(item) == "invalid_string"


def test_a_duplicate_key_never_reaches_the_hash():
    """ADR-0055 3.2 refuses a duplicate key: the YAML loader refuses the whole
    file first, so no value with one is ever read, hashed or written back."""
    with pytest.raises(Exception, match="Invalid YAML"):
        load_yaml("id: k1\nid: k2\n")


def test_split_keys_do_not_change_the_hash():
    with_keys = {"id": "k1", "value": "7", "outcome": "verified", "checked": "2026-12-01"}
    without = {"id": "k1", "value": "7"}
    assert value_hash("claims", with_keys) == value_hash("claims", without)


def test_a_value_change_changes_the_hash():
    assert value_hash("claims", {"id": "k1", "value": "7"}) != value_hash(
        "claims", {"id": "k1", "value": "8"}
    )


def _sha(canonical: str) -> str:
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_value_hash_ignores_kb_yaml_declarations():
    """ADR-0055 3.2 and recorded decision 23: `value_hash` leaves out only the
    closed split-list keys, fixed by the contract, never by `kb.yaml`. It
    takes no list of keys to leave out (round 3, S2: the maintainer's
    decision to rename the write-back comparison instead)."""
    import inspect

    assert list(inspect.signature(value_hash).parameters) == ["field_name", "item"]
    finding = {"id": "f1", "text": "x", "note": "n"}
    assert value_hash("findings", finding) == _sha('{"id":"f1","note":"n","text":"x"}')
    review = {"score": 3, "agent_note": "ok"}
    assert value_hash("review", review) == _sha('{"agent_note":"ok","score":3}')


def test_item_match_hash_leaves_out_the_declared_sub_keys_too():
    """The write-back comparison (`item_match_hash`) leaves out the closed
    split list and the type's declared sub-keys: on a field with no split
    list it differs from `value_hash`, on `claims` it is the same."""
    spec = meta_spec_for(
        _schema(
            ["findings[].note", "review.agent_note", "claims[].outcome"],
            fields={"findings": {"type": "list"}},
        ),
        "claim_note",
    )
    assert spec is not None
    assert spec.item_match_keys("findings") == ("note",)
    finding = {"id": "f1", "text": "x", "note": "n"}
    assert item_match_hash(finding, spec.item_match_keys("findings")) == _sha(
        '{"id":"f1","text":"x"}'
    )
    review = {"score": 3, "agent_note": "ok"}
    assert item_match_hash(review, spec.map_match_keys("review")) == _sha('{"score":3}')
    claim = {"id": "k1", "value": "7", "outcome": "verified", "checked": "2026-12-01"}
    assert item_match_hash(claim, spec.item_match_keys("claims")) == value_hash("claims", claim)


def test_value_hash_leaves_out_only_the_closed_split_lists():
    """ADR-0055 3.2 and recorded decision 23: the keys `value_hash` leaves
    out are fixed by the contract, never by `kb.yaml` (maintainer decision on
    #2601, 2026-12-18). A declared sub-key of a field with no split list is
    part of its value_hash. (From the parallel round-3 push d2cbf43.)"""
    assert value_hash("review", {"score": 3, "agent_note": "x"}) != value_hash(
        "review", {"score": 3}
    )
    with pytest.raises(TypeError):
        value_hash("claims", {"id": "k1"}, ("outcome",))  # type: ignore[call-arg]  # no override


def test_the_write_back_match_has_its_own_name():
    """The write-back comparison leaves the declared sub-keys out too: that
    is `item_match_hash`, never published as `value_hash`."""
    assert item_match_hash({"score": 3, "agent_note": "x"}, ("agent_note",)) == (
        item_match_hash({"score": 3}, ("agent_note",))
    )
    assert item_match_hash({"id": "k1", "value": "7"}, ()) == value_hash(
        "revision_log", {"id": "k1", "value": "7"}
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


def test_a_mapping_sub_key_on_an_undeclared_field_is_reported():
    """N5: `checks.score` on a field the type does not declare is read per entry."""
    schema = _schema(["checks.score"])
    spec = meta_spec_for(schema, "claim_note")
    assert spec is not None and spec.map_subkeys == {"checks": ("score",)}
    (warning,) = [f for f in meta_fields_findings(schema) if f["severity"] == "warning"]
    assert "`checks.score`" in warning["message"] and "`checks[].score`" in warning["message"]
    declared = _schema(["checks.score"], fields={"checks": {"type": "object"}})
    assert not meta_fields_findings(declared)


# --- `pyrite schema validate`, through its own surface (S8) ----------------------


def test_schema_validate_reports_meta_fields_on_the_cli(tmp_path):
    from pyrite.config import KBConfig
    from tests._world import build_world

    kb = tmp_path / "claims"
    kb.mkdir()
    (kb / "kb.yaml").write_text(
        "name: claims\n"
        "meta_fields: defaults\n"
        "types:\n"
        "  claim_note:\n"
        "    meta_fields:\n"
        "    - title\n"
        "    - claims[0].outcome\n"
        "    - claims[].outcome\n"
    )
    (kb / "c1.md").write_text("---\nid: c1\ntype: claim_note\ntitle: C\n---\nBody.\n")
    world = build_world(tmp_path, kbs=[KBConfig(name="claims", path=kb)])
    try:
        result = world.cli("schema", "validate", "-k", "claims")
    finally:
        world.close()
    out = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert "[schema_meta_fields]" in out
    assert "`title` cannot be declared meta" in out
    assert "declare it as `claims[].outcome`" in out
    assert "`defaults` is defined from 0.28" in out
    assert "2 errors, 1 warnings" in out


@pytest.mark.parametrize("path", ["metadata", "metadata[].x", " metadata "])
def test_the_custom_field_bag_is_not_a_declaration(path):
    """N3 (delta read of 66ba8cf9): `metadata` is the bag every custom field
    lives in, not a field; declaring it whole would strip every custom field
    from every bounded read. A field in it is declared by name."""
    schema = _schema([path])
    assert meta_spec_for(schema, "claim_note") is None
    (error,) = [f for f in meta_fields_findings(schema) if f["severity"] == "error"]
    assert "`metadata` is the bag of custom fields" in error["message"]
    assert meta_spec_for(_schema(["metadata.review.agent_note"]), "claim_note") is not None


@pytest.mark.parametrize("path", ["claims[abc].outcome", "claims[1.5].outcome", "claims[x]"])
def test_a_bracket_that_is_not_an_index_cannot_be_read(path):
    """N4: `[abc]` is not an index, so the path is unreadable, not "one item"."""
    (error,) = [f for f in meta_fields_findings(_schema([path])) if f["severity"] == "error"]
    assert f"cannot read the path `{path}`" in error["message"]


@pytest.mark.parametrize(
    "path", ["claims[0].outcome", "claims[ -1 ].outcome", "claims[+0].outcome"]
)
def test_an_index_in_any_spelling_names_one_item(path):
    (error,) = [f for f in meta_fields_findings(_schema([path])) if f["severity"] == "error"]
    assert "names one item, not every item" in error["message"]


class _LateRegistry:
    def __init__(self) -> None:
        self.fields: dict = {}
        self.names: list[str] = []

    def get_all_field_schemas(self) -> dict:
        return self.fields

    def list_plugins(self) -> list[str]:
        return list(self.names)


def test_a_plugin_registered_after_the_first_read_is_seen(monkeypatch):
    """N6: the cached declaration is keyed on the registered plugins, so a
    plugin that makes `findings` a list after the first read turns
    `findings.note` into the refusal it is for a list."""
    reg = _LateRegistry()
    monkeypatch.setattr("pyrite.plugins.get_registry", lambda: reg)
    schema = _schema(["findings.note"])
    first = meta_spec_for(schema, "claim_note")
    assert first is not None and first.map_subkeys == {"findings": ("note",)}
    reg.fields = {"claim_note": {"findings": {"type": "list"}}}
    reg.names = ["late"]
    assert meta_spec_for(schema, "claim_note") is None


@pytest.mark.parametrize("path", ["review.agent.note", "claims[].a.b", "review[].x[].y"])
def test_a_nested_declaration_is_refused(path):
    """The enumeration (#2601): a declaration is a whole field, `list[].key` or
    `mapping.key`; anything deeper is refused, so nothing deeper is stripped."""
    schema = _schema([path])
    assert meta_spec_for(schema, "claim_note") is None
    (error,) = [f for f in meta_fields_findings(schema) if f["severity"] == "error"]
    assert path in error["message"]


def test_a_mapping_sub_key_is_read():
    spec = meta_spec_for(_schema(["review.agent_note"]), "claim_note")
    assert spec is not None and spec.map_subkeys == {"review": ("agent_note",)}
    assert spec.map_match_keys("review") == ("agent_note",)
