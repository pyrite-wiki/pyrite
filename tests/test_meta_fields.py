"""`meta_fields`: the declaration, its checks and `value_hash` (#2568, ADR-0055).

The never-meta and split lists come from `conformance/meta-lists.json`, the
one machine-readable copy (ADR-0055 3a.3); the code's lists are pinned
against it here, never against the ADR's Markdown. The `value_hash` vectors
below carry hand-written canonical JSON, and the expected hash is `hashlib`
over that text, so a case checks the code, not the other way round.

Every `conformance/meta/hash/*.json` vector is run against `value_hash` by
`test_value_hash_agrees_with_every_conformance_vector` (#2604); the
`unit-` cases below are what those vectors do not say.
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
    """Core's own two lists; a plugin may define one for any list in its types."""
    assert set(LISTS["split_lists"]) <= set(LISTS["never_meta"])


# --- value_hash --------------------------------------------------------------

HASH_VECTORS = ROOT / "conformance" / "meta" / "hash"
#: Found by globbing, so a vector added later is run with no code change here.
VECTOR_FILES = sorted(HASH_VECTORS.glob("*.json"))


def _vector_answer(vector: dict) -> str:
    """What Pyrite answers for one vector: a `sha256:` hash, or `refuse:<reason>`."""
    inp = vector["input"]
    try:
        item = load_yaml(inp["yaml"])["value"]
        return value_hash(inp.get("item_of", ""), item)
    except UnhashableValueError as exc:
        return f"refuse:{exc.reason}"
    except Exception as exc:  # the YAML loader refuses a duplicate key before any value exists
        if type(exc.__cause__).__name__ == "DuplicateKeyError":
            return "refuse:duplicate_key"
        raise


def test_the_hash_vectors_are_found():
    assert len(VECTOR_FILES) >= 40, "conformance/meta/hash/ is missing or emptied"


@pytest.mark.parametrize("path", VECTOR_FILES, ids=[p.stem for p in VECTOR_FILES])
def test_value_hash_agrees_with_every_conformance_vector(path):
    """#2604: the shared vectors are the contract (ADR-0055 8.7); Pyrite's
    `value_hash` must give each one's hash, or refuse for its reason class."""
    vector = json.loads(path.read_text("utf-8"))
    expected = vector["expected"]
    if "entry" in vector["input"]:
        pytest.skip("an entry's content hash is not built yet (ADR-0055 3.2 entry form)")
    answer = _vector_answer(vector)
    want = f"refuse:{expected['refuse']}" if "refuse" in expected else expected["value_hash"]
    assert answer == want
    # The write path's check names the same reason without raising.
    reason = None if "refuse" not in expected else expected["refuse"]
    if reason != "duplicate_key":  # the loader refused the file; there is no value to check
        assert unhashable_reason(load_yaml(vector["input"]["yaml"])["value"]) == reason
    for rel, equal in (("same_hash_as", True), ("differs_from", False)):
        if rel in vector:
            other = json.loads((HASH_VECTORS / f"{vector[rel]}.json").read_text("utf-8"))
            if "entry" not in other["input"]:
                assert (answer == _vector_answer(other)) is equal


#: ``(name, field, yaml, canonical JSON written by hand)``: only what
#: `conformance/meta/hash/` does not say. Every other former case here (ints,
#: floats, booleans, dates, key order, escapes, split keys, the refusals) is a
#: vector now and is dropped; the vectors run in
#: `test_value_hash_agrees_with_every_conformance_vector`.
HASHABLE = [
    # No vector mixes 0.1 and 1.5e-7 (shortest round-trip, exponent spelling).
    (
        "unit-float-fraction",
        "claims",
        "id: k1\na: 0.1\nb: 1.5e-7\nc: 1e21\n",
        '{"a":0.1,"b":1.5e-7,"c":1e+21,"id":"k1"}',
    ),
    # `false` has no vector (bool-true only).
    (
        "unit-booleans-and-null",
        "claims",
        "id: k1\na: true\nb: false\nc: ~\nd:\n",
        '{"a":true,"b":false,"c":null,"d":null,"id":"k1"}',
    ),
    # A mapping inside a list inside a mapping: no vector nests that deep.
    (
        "unit-nested",
        "claims",
        "id: k1\nvalue: {z: [1, two], a: null}\n",
        '{"id":"k1","value":{"a":null,"z":[1,"two"]}}',
    ),
]


@pytest.mark.parametrize(
    ("name", "field", "text", "canonical"), HASHABLE, ids=[c[0] for c in HASHABLE]
)
def test_value_hash_is_sha256_of_the_hand_written_canonical_json(name, field, text, canonical):
    item = load_yaml(text)
    want = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert value_hash(field, item) == want
    assert unhashable_reason(item) is None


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


def test_item_match_hash_leaves_out_a_mappings_declared_sub_keys_too():
    """The write-back comparison (`item_match_hash`) leaves out a mapping's
    declared sub-keys, where it differs from `value_hash`; of a list's item
    it leaves out the closed split list, and the two are equal (#3021)."""
    spec = meta_spec_for(
        _schema(["review.agent_note", "claims[].outcome"]),
        "claim_note",
    )
    assert spec is not None
    review = {"score": 3, "agent_note": "ok"}
    assert item_match_hash(review, spec.map_match_keys("review")) == _sha('{"score":3}')
    claim = {"id": "k1", "value": "7", "outcome": "verified", "checked": "2026-12-01"}
    assert item_match_hash(claim, spec.item_match_keys("claims")) == value_hash("claims", claim)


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


def test_defaults_opts_in_to_the_merged_defaults():
    # Until #2569 `defaults` opted in to nothing, with a warning (0.27.2);
    # #2569 defines it: the type's merged core and plugin defaults, no warning
    # (tests/test_meta_fields_defaults.py has the lists).
    schema = _schema("defaults", top="defaults")
    spec = meta_spec_for(schema, "claim_note")
    assert spec is not None and {"created_at", "updated_at"} <= set(spec.whole)
    assert not meta_fields_findings(schema)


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


#: Every spelling of a sub-key of a list that has no split list (#3021), the
#: list declared in `fields` (`steps`, `findings`) or not. An alias
#: (`stages`) and the `metadata.` prefix name the field they spell (3a.5);
#: letter case is not folded, so `Sources` is not `sources`.
NO_SPLIT_LIST = [
    ("steps[].done", "steps"),
    ("findings[].note", "findings"),
    ("undeclared[].note", "undeclared"),
    ("status_change_log[].from", "status_change_log"),
    ("steps[].verified", "steps"),
    ("évaluation[].note", "évaluation"),
    (" steps[].done ", "steps"),
    ("metadata.steps[].done", "steps"),
    ("stages[].done", "steps"),
    ("Steps[].done", "Steps"),
    ("Sources[].verified", "Sources"),
    ("steps[0].done", "steps"),
    ("steps[-1].done", "steps"),
    ("steps[ 0 ].done", "steps"),
    ("stages[0].done", "steps"),
    ("steps.done", "steps"),
    ("stages.done", "steps"),
    ("metadata.steps.done", "steps"),
]


@pytest.mark.parametrize(("path", "field"), NO_SPLIT_LIST)
def test_a_sub_key_of_a_list_without_a_split_list_is_refused(path, field):
    """#3021, ADR-0055 3a.3: a list's sub-key may be declared only on the
    field's split list, so what `kb.yaml` declares never moves a `value_hash`.
    Refused by name and ignored; the type's other declarations stand."""
    schema = _schema(
        [path, "revision_log"],
        fields={"steps": {"type": "list"}, "findings": {"type": "list"}},
        aliases={"stages": "steps"},
    )
    spec = meta_spec_for(schema, "claim_note")
    assert spec is not None
    assert (spec.whole, spec.item_subkeys, spec.map_subkeys) == ({"revision_log"}, {}, {})
    (finding,) = meta_fields_findings(schema)
    assert finding["severity"] == "error"
    message = finding["message"].removeprefix("Type 'claim_note': meta_fields: ")
    assert message.startswith(f"`{path.strip()}`"), message  # the path as written opens it
    assert f"`{field}` has no split list" in message
    assert "declare it" not in message, message  # no spelling of it would be accepted


@pytest.mark.control(reason="whole fields and mapping sub-keys stay as they are (#3021)")
def test_the_whole_list_and_a_mappings_sub_key_stay_declarable():
    schema = _schema(
        ["steps", "review.agent_note"],
        fields={"steps": {"type": "list"}, "review": {"type": "object"}},
    )
    spec = meta_spec_for(schema, "claim_note")
    assert spec is not None and not meta_fields_findings(schema)
    assert (spec.whole, spec.map_subkeys) == ({"steps"}, {"review": ("agent_note",)})


def test_a_plugins_split_list_is_the_one_its_list_is_judged_by(monkeypatch):
    """A split list a plugin defines makes exactly its own keys declarable, for
    a list that is not never-meta too. No plugin hook exists yet, so the test
    patches the constant."""
    monkeypatch.setitem(SPLIT_LISTS, "findings", ("note",))
    schema = _schema(["findings[].note", "findings[].text"], fields={"findings": {"type": "list"}})
    spec = meta_spec_for(schema, "claim_note")
    assert spec is not None and spec.item_subkeys == {"findings": ("note",)}
    (error,) = meta_fields_findings(schema)
    assert "`findings[].text` cannot be declared meta" in error["message"]
    assert error["message"].endswith("on its split list may be: `note`; ignored")
    (spelled,) = meta_fields_findings(_schema(["findings[0].note"]))
    assert "declare it as `findings[].note`" in spelled["message"]
    item = {"id": "f1", "note": "n"}
    assert value_hash("findings", item) == _sha('{"id":"f1"}')
    assert spec.item_match_keys("findings") == ("note",)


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
    assert "`checks[].score` is refused" in warning["message"]  # not offered as the way on (#3021)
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
    # `defaults` is defined from #2569: no longer a warning.
    assert "`defaults`" not in out
    assert "2 errors, 0 warnings" in out


@pytest.mark.parametrize(
    "path",
    [
        "metadata",
        "metadata[].x",
        " metadata ",
        "metadata.metadata",
        "metadata.metadata[].x",
        "metadata.metadata.metadata",
    ],
)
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
