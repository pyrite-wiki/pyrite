"""Writing back a bounded read never drops a declared sub-key (#2568, ADR-0055 3a.12).

0.27.2's half (recorded decision 32): nothing is written under `.kb/meta/`.
A whole-field update matches items by record key and `value_hash`:

- an item sent back unchanged keeps its declared sub-keys where they are;
- an item whose value changed while the file carries declared sub-keys on
  it is refused (`META_ITEM_UNMATCHED`, `reason: value_changed`) unless the
  update names those sub-keys itself (`"outcome": null` clears them);
- an item that carries them and that no item of the update matches is
  refused (`key_not_in_update`, `key_ambiguous`), and the suggestion is a
  `remove` by key that works.

Every test drives a real surface (CLI, MCP, REST) through `build_world`, and
every refusal is checked to leave the file byte-identical.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest

from pyrite.config import KBConfig
from tests._world import build_world

SURFACES = ["cli", "mcp", "rest"]

KB_YAML = """\
name: claims
types:
  claim_note:
    meta_fields:
    - revision_log
    - claims[].outcome
    - claims[].checked
"""

ONE_CLAIM = """\
---
id: c1
type: claim_note
title: Claim note
claims:
- id: k1
  type: number
  value: "7"
  outcome: verified
  checked: "2026-12-01"
---
Body.
"""

TWO_CLAIMS = """\
---
id: c1
type: claim_note
title: Claim note
claims:
- id: k1
  type: number
  value: "7"
  outcome: verified
  checked: "2026-12-01"
- id: k2
  type: number
  value: "3"
---
Body.
"""


def _world(tmp_path: Path, text: str, kb_yaml: str = KB_YAML, name: str = "claims"):
    kb = tmp_path / name
    kb.mkdir(parents=True)
    (kb / "kb.yaml").write_text(kb_yaml)
    (kb / "c1.md").write_text(text)
    return build_world(tmp_path, kbs=[KBConfig(name=name, path=kb)])


@pytest.fixture
def make(tmp_path):
    worlds = []

    def build(text: str, kb_yaml: str = KB_YAML, name: str = "claims"):
        world = _world(tmp_path / f"w{len(worlds)}", text, kb_yaml, name)
        worlds.append(world)
        return world

    yield build
    for world in worlds:
        world.close()


def _file(world, name: str = "claims") -> bytes:
    return (world.kb_path(name) / "c1.md").read_bytes()


def _bounded_claims(world, name: str = "claims") -> list[dict]:
    entry = world.mcp()._dispatch_tool("kb_get", {"kb_name": name, "entry_id": "c1"})["entry"]
    assert "claims[].outcome" in entry["omitted"]
    return entry["metadata"]["claims"]


def _answer(raw: Any) -> dict:
    """One shape for every surface: ok, code, errors, suggestion, the result."""
    if isinstance(raw, dict):  # MCP
        ok = "error_code" not in raw and "error" not in raw
        return {
            "ok": ok,
            "code": raw.get("error_code"),
            "errors": raw.get("errors") or [],
            "suggestion": raw.get("suggestion"),
            "result": raw,
            "exit": 0 if ok else 1,
        }
    if hasattr(raw, "status_code"):  # REST
        body = raw.json()
        detail = body.get("detail", body) if isinstance(body, dict) else body
        ok = raw.status_code == 200
        return {
            "ok": ok,
            "code": None if ok else detail.get("code"),
            "errors": [] if ok else detail.get("errors") or [],
            # REST's write refusals carry the suggestion as `hint`.
            "suggestion": None if ok else detail.get("suggestion") or detail.get("hint"),
            "result": body,
            "exit": 0 if ok else 1,
        }
    out = json.loads(raw.stdout or raw.output)  # CLI, --format json
    ok = raw.exit_code == 0
    return {
        "ok": ok,
        "code": out.get("error_code"),
        "errors": out.get("errors") or [],
        "suggestion": out.get("suggestion"),
        "result": out,
        "exit": raw.exit_code,
    }


def _set_claims(world, surface: str, claims: list, name: str = "claims") -> dict:
    if surface == "cli":
        return _answer(
            world.cli(
                "update", "c1", "-k", name, "-f", "claims=" + json.dumps(claims), "--format", "json"
            )
        )
    if surface == "mcp":
        return _answer(
            world.mcp()._dispatch_tool(
                "kb_update", {"kb_name": name, "entry_id": "c1", "claims": claims}
            )
        )
    return _answer(
        world.client.patch(
            "/api/entries/c1", json={"kb": name, "field": "claims", "op": "set", "value": claims}
        )
    )


def _remove(world, surface: str, field: str, item: dict, name: str = "claims") -> dict:
    if surface == "cli":
        return _answer(
            world.cli(
                "update", "c1", "-k", name, "--remove", f"{field}={json.dumps(item)}",
                "--format", "json",
            )
        )  # fmt: skip
    if surface == "mcp":
        return _answer(
            world.mcp()._dispatch_tool(
                "kb_update", {"kb_name": name, "entry_id": "c1", "remove": {field: item}}
            )
        )
    return _answer(
        world.client.patch(
            "/api/entries/c1", json={"kb": name, "field": field, "op": "remove", "value": item}
        )
    )


def _row(answer: dict, reason: str) -> dict:
    assert answer["code"] == "META_ITEM_UNMATCHED", answer
    rows = [r for r in answer["errors"] if r.get("reason") == reason]
    assert rows, answer
    return rows[0]


def _no_ledger(world, name: str = "claims") -> None:
    assert not (world.kb_path(name) / ".kb").exists()


# --- the cold read's probe, adjusted for the refusal (decision 32) -------------


@pytest.mark.parametrize("surface", SURFACES)
def test_probe_a_changed_value_is_refused_then_clearing_succeeds(make, surface):
    world = make(ONE_CLAIM)
    before = _file(world)
    claims = _bounded_claims(world)
    assert claims == [{"id": "k1", "type": "number", "value": "7"}]

    edited = [{**claims[0], "value": "8"}]
    refused = _set_claims(world, surface, edited)
    assert not refused["ok"] and refused["exit"] != 0
    row = _row(refused, "value_changed")
    assert row["field"] == "claims" and row["key"] == {"id": "k1"}
    assert sorted(row["sub_keys"]) == ["checked", "outcome"]
    assert "null" in refused["suggestion"] and "remove" in refused["suggestion"]
    assert _file(world) == before
    _no_ledger(world)

    # Option 1 of the suggestion: clear the checks explicitly.
    cleared = [{**edited[0], "outcome": None, "checked": None}]
    done = _set_claims(world, surface, cleared)
    assert done["ok"], done
    assert _file(world) == before.replace(
        b'  value: "7"\n  outcome: verified\n  checked: "2026-12-01"\n', b'  value: "8"\n'
    )
    _no_ledger(world)


@pytest.mark.parametrize("surface", SURFACES)
def test_unchanged_item_keeps_its_sub_keys_byte_for_byte(make, surface):
    world = make(TWO_CLAIMS)
    before = _file(world)
    k1, k2 = _bounded_claims(world)
    done = _set_claims(world, surface, [k1, {**k2, "value": "4"}])
    assert done["ok"], done
    assert _file(world) == before.replace(b'value: "3"', b'value: "4"')
    _no_ledger(world)


@pytest.mark.parametrize("surface", SURFACES)
def test_an_item_left_out_of_the_update_is_refused(make, surface):
    world = make(TWO_CLAIMS)
    before = _file(world)
    _k1, k2 = _bounded_claims(world)
    refused = _set_claims(world, surface, [{**k2, "value": "8"}])
    row = _row(refused, "key_not_in_update")
    assert row["key"] == {"id": "k1"}
    assert sorted(row["sub_keys"]) == ["checked", "outcome"]
    assert _file(world) == before
    _no_ledger(world)


@pytest.mark.parametrize("surface", SURFACES)
def test_following_the_errors_suggestion_ends_in_success(make, surface):
    """Each command runs once: refused, the suggested remove, the same update."""
    world = make(TWO_CLAIMS)
    _k1, k2 = _bounded_claims(world)
    update = [{**k2, "value": "8"}]

    refused = _set_claims(world, surface, update)
    row = _row(refused, "key_not_in_update")

    if surface == "cli":
        argv = shlex.split(row["suggestion"])
        assert argv[0] == "pyrite"
        removed = _answer(world.cli(*argv[1:], "--format", "json"))
    else:
        ((field, item),) = row["remove"].items()
        removed = _remove(world, surface, field, item)
    assert removed["ok"], removed
    assert removed["result"]["removed"] == [
        {"field": "claims", "key": {"id": "k1"}, "sub_keys": {"outcome": "verified", "checked": "2026-12-01"}}
    ]  # fmt: skip
    assert removed["result"].get("changed", True) is not False

    again = _set_claims(world, surface, update)
    assert again["ok"], again
    text = _file(world).decode()
    assert "k1" not in text and 'value: "8"' in text and "outcome" not in text
    _no_ledger(world)


AMBIGUOUS = """\
---
id: c1
type: claim_note
title: Claim note
claims:
- id: k1
  value: "7"
  outcome: verified
- id: k1
  value: "9"
---
Body.
"""


@pytest.mark.parametrize("surface", SURFACES)
def test_a_shared_key_is_ambiguous(make, surface):
    world = make(AMBIGUOUS)
    before = _file(world)
    refused = _set_claims(world, surface, [{"id": "k1", "value": "8"}, {"id": "k1", "value": "9"}])
    row = _row(refused, "key_ambiguous")
    assert row["key"] == {"id": "k1"}
    assert "--unset 'claims[0]'" in row["suggestion"]
    assert _file(world) == before


@pytest.mark.parametrize("surface", SURFACES)
def test_a_shared_key_matches_the_item_with_the_same_hash(make, surface):
    world = make(AMBIGUOUS)
    before = _file(world)
    claims = _bounded_claims(world)
    done = _set_claims(world, surface, [claims[0], {**claims[1], "value": "10"}])
    assert done["ok"], done
    assert _file(world) == before.replace(b'value: "9"', b'value: "10"')


@pytest.mark.parametrize("surface", SURFACES)
def test_remove_that_finds_nothing_says_so(make, surface):
    world = make(TWO_CLAIMS)
    before = _file(world)
    answer = _remove(world, surface, "claims", {"id": "k9"})
    assert answer["result"]["outcome"] == "nothing"
    assert answer["result"]["not_found"] == [{"field": "claims", "key": {"id": "k9"}}]
    if surface == "cli":
        assert answer["exit"] == 1
    assert _file(world) == before


@pytest.mark.parametrize("surface", SURFACES)
def test_remove_by_key_compares_the_keys_the_caller_sent(make, surface):
    world = make(TWO_CLAIMS)
    before = _file(world)
    # `value` sent and different: not this item.
    miss = _remove(world, surface, "claims", {"id": "k1", "value": "8"})
    assert miss["result"]["outcome"] == "nothing"
    assert _file(world) == before
    hit = _remove(world, surface, "claims", {"id": "k1", "value": "7"})
    assert hit["ok"] and hit["result"]["removed"][0]["key"] == {"id": "k1"}
    assert b"k1" not in _file(world)


UNHASHABLE = """\
---
id: c1
type: claim_note
title: Claim note
claims:
- id: k1
  value: .inf
  outcome: verified
---
Body.
"""


@pytest.mark.parametrize("surface", SURFACES)
def test_an_item_that_cannot_be_hashed_is_refused(make, surface):
    world = make(UNHASHABLE)
    before = _file(world)
    refused = _set_claims(world, surface, [{"id": "k1", "value": 1}])
    assert refused["code"] == "VALIDATION_FAILED", refused
    (row,) = [r for r in refused["errors"] if r.get("rule") == "value_unhashable"]
    assert row["reason"] == "non_finite" and row["key"] == {"id": "k1"}
    assert _file(world) == before


# --- sources -------------------------------------------------------------------

SOURCES_KB = """\
name: sourced
types:
  note:
    meta_fields:
    - sources[].verified
"""

PLAIN_KB = """\
name: sourced
types:
  note: {}
"""

SOURCED = """\
---
id: c1
type: note
title: Sourced
sources:
- url: https://example.org/a
  title: A
  verified: true
- url: https://example.org/b
  title: B
---
Body.
"""


def _sources_refusal(world, surface: str, how: str) -> dict:
    if how == "set":
        value = [{"url": "https://example.org/a", "title": "A"}]
        if surface == "cli":
            raw = world.cli(
                "update", "c1", "-k", "sourced", "-f", "sources=" + json.dumps(value),
                "--format", "json",
            )  # fmt: skip
        elif surface == "mcp":
            raw = world.mcp()._dispatch_tool(
                "kb_update", {"kb_name": "sourced", "entry_id": "c1", "sources": value}
            )
        else:
            raw = world.client.patch(
                "/api/entries/c1",
                json={"kb": "sourced", "field": "sources", "op": "set", "value": value},
            )
    else:
        if surface == "cli":
            raw = world.cli(
                "update", "c1", "-k", "sourced", "--unset", "sources[0]", "--format", "json"
            )
        elif surface == "mcp":
            raw = world.mcp()._dispatch_tool(
                "kb_update", {"kb_name": "sourced", "entry_id": "c1", "unset": ["sources[0]"]}
            )
        else:
            raw = world.client.patch(
                "/api/entries/c1", json={"kb": "sourced", "field": "sources[0]", "op": "unset"}
            )
    return _answer(raw)


@pytest.mark.parametrize(
    ("how", "surface"),
    [
        pytest.param(
            how,
            surface,
            marks=[pytest.mark.control(reason="MCP sets a managed sources aside on dev too")]
            if (how, surface) == ("set", "mcp")
            else [],
        )
        for how in ("set", "unset")
        for surface in SURFACES
    ],
)
def test_sources_stay_managed_and_the_refusal_names_the_item_path(make, surface, how):
    declared = make(SOURCED, SOURCES_KB, "sourced")
    plain = make(SOURCED, PLAIN_KB, "sourced")
    before = _file(declared, "sourced")
    answer = _sources_refusal(declared, surface, how)
    if surface == "mcp" and how == "set":
        # MCP sets a managed key aside (`ignored`), as it does today on any KB.
        assert "sources" in answer["result"]["ignored"]
        assert _file(declared, "sourced") == before
        return
    assert answer["code"] == "VALIDATION_FAILED"
    assert any(r.get("rule") == "managed" for r in answer["errors"])
    assert "--remove 'sources=" in answer["suggestion"]
    assert "--append 'sources=" in answer["suggestion"]
    assert _file(declared, "sourced") == before
    # The opt-in invariant: on a KB that declares no `sources[]` sub-key the
    # refusal is today's, with no suggestion.
    today = _sources_refusal(plain, surface, how)
    assert today["code"] == "VALIDATION_FAILED" and not today["suggestion"]


@pytest.mark.parametrize("surface", SURFACES)
def test_a_source_is_removed_by_key_from_a_bounded_read(make, surface):
    world = make(SOURCED, SOURCES_KB, "sourced")
    entry = world.mcp()._dispatch_tool("kb_get", {"kb_name": "sourced", "entry_id": "c1"})["entry"]
    assert "verified" not in entry["sources"][0]
    answer = _remove(world, surface, "sources", {"url": entry["sources"][0]["url"]}, "sourced")
    assert answer["ok"], answer
    assert answer["result"]["removed"] == [
        {"field": "sources", "key": {"url": "https://example.org/a"}, "sub_keys": {"verified": True}}
    ]  # fmt: skip
    text = _file(world, "sourced").decode()
    assert "example.org/a" not in text and "example.org/b" in text


# --- a declared mapping sub-key (cold read B1) ---------------------------------

MAP_KB = """\
name: reviewed
types:
  note:
    meta_fields:
    - review.agent_note
"""

REVIEWED = """\
---
id: c1
type: note
title: Reviewed
review:
  score: 3
  agent_note: x
---
Body.
"""


def _set_review(world, surface: str, review: Any) -> dict:
    if surface == "cli":
        raw = world.cli(
            "update", "c1", "-k", "reviewed", "-f", "review=" + json.dumps(review),
            "--format", "json",
        )  # fmt: skip
    elif surface == "mcp":
        raw = world.mcp()._dispatch_tool(
            "kb_update", {"kb_name": "reviewed", "entry_id": "c1", "review": review}
        )
    else:
        raw = world.client.patch(
            "/api/entries/c1",
            json={"kb": "reviewed", "field": "review", "op": "set", "value": review},
        )
    return _answer(raw)


def _bounded_review(world) -> dict:
    entry = world.mcp()._dispatch_tool("kb_get", {"kb_name": "reviewed", "entry_id": "c1"})["entry"]
    assert entry["omitted"] == ["review.agent_note"]
    return entry


@pytest.mark.parametrize("surface", ["mcp", "rest"])
def test_a_bounded_read_with_a_map_sub_key_sent_back_writes_nothing(make, surface):
    world = make(REVIEWED, MAP_KB, "reviewed")
    before = _file(world, "reviewed")
    entry = _bounded_review(world)
    if surface == "mcp":
        out = world.mcp()._dispatch_tool("kb_update", {**entry, "entry_id": "c1"})
        assert "error_code" not in out, out
    else:
        body = {"kb": "reviewed", "title": entry["title"], "metadata": entry["metadata"]}
        resp = world.client.put("/api/entries/c1", json=body)
        assert resp.status_code == 200, resp.text
    assert _file(world, "reviewed") == before


@pytest.mark.parametrize("surface", SURFACES)
def test_an_unchanged_mapping_keeps_its_declared_sub_key(make, surface):
    world = make(REVIEWED, MAP_KB, "reviewed")
    before = _file(world, "reviewed")
    review = _bounded_review(world)["metadata"]["review"]
    assert review == {"score": 3}
    done = _set_review(world, surface, review)
    assert done["ok"], done
    assert _file(world, "reviewed") == before


@pytest.mark.parametrize("surface", SURFACES)
def test_a_changed_mapping_is_refused_then_clearing_succeeds(make, surface):
    world = make(REVIEWED, MAP_KB, "reviewed")
    before = _file(world, "reviewed")
    refused = _set_review(world, surface, {"score": 4})
    row = _row(refused, "value_changed")
    assert row["field"] == "review" and row["sub_keys"] == ["agent_note"]
    assert '"agent_note": null' in refused["suggestion"]
    assert _file(world, "reviewed") == before
    done = _set_review(world, surface, {"score": 4, "agent_note": None})
    assert done["ok"], done
    assert _file(world, "reviewed") == before.replace(
        b"  score: 3\n  agent_note: x\n", b"  score: 4\n"
    )
    _no_ledger(world, "reviewed")


# --- a key two items share (cold read S1, N6) ----------------------------------

SHARED = """\
---
id: c1
type: claim_note
title: Claim note
claims:
- id: k1
  value: "7"
  outcome: verified
- id: k1
  value: "9"
  outcome: verified
---
Body.
"""


@pytest.mark.parametrize("surface", SURFACES)
def test_a_shared_key_left_out_is_ambiguous_and_its_remove_works(make, surface):
    """Old [k1 v7, k1 v9], both checked; the update keeps only v7. The v9
    item is `key_ambiguous` (3a.12), not `key_not_in_update`, and its
    suggested remove names the keys that match it alone."""
    world = make(SHARED)
    before = _file(world)
    update = [{"id": "k1", "value": "7"}]
    refused = _set_claims(world, surface, update)
    row = _row(refused, "key_ambiguous")
    assert row["index"] == 1
    assert row["remove"] == {"claims": {"id": "k1", "value": "9"}}
    assert "--unset 'claims[1]'" in row["suggestion"]
    assert _file(world) == before

    ((field, item),) = row["remove"].items()
    removed = _remove(world, surface, field, item)
    assert removed["ok"], removed
    assert removed["result"]["removed"][0]["key"] == {"id": "k1"}
    again = _set_claims(world, surface, update)
    assert again["ok"], again
    text = _file(world).decode()
    assert 'value: "9"' not in text and "outcome: verified" in text


@pytest.mark.parametrize("surface", SURFACES)
def test_a_remove_by_a_shared_key_is_ambiguous_with_a_row_per_item(make, surface):
    world = make(SHARED)
    before = _file(world)
    refused = _remove(world, surface, "claims", {"id": "k1"})
    assert refused["code"] == "META_ITEM_UNMATCHED", refused
    rows = [r for r in refused["errors"] if r.get("reason") == "key_ambiguous"]
    assert [r["index"] for r in rows] == [0, 1]
    assert [r["remove"] for r in rows] == [
        {"claims": {"id": "k1", "value": "7"}},
        {"claims": {"id": "k1", "value": "9"}},
    ]
    assert _file(world) == before


TWINS = """\
---
id: c1
type: claim_note
title: Claim note
claims:
- id: k1
  value: "7"
  outcome: verified
- id: k1
  value: "7"
  outcome: verified
---
Body.
"""


@pytest.mark.parametrize("surface", SURFACES)
def test_equal_duplicates_the_first_goes(make, surface):
    world = make(TWINS)
    done = _remove(world, surface, "claims", {"id": "k1"})
    assert done["ok"], done
    assert _file(world).decode().count("id: k1") == 1


@pytest.mark.parametrize("surface", SURFACES)
def test_a_keyless_remove_that_matches_nothing_says_so(make, surface):
    world = make(TWO_CLAIMS)
    before = _file(world)
    answer = _remove(world, surface, "claims", {"value": "nowhere"})
    assert answer["result"]["outcome"] == "nothing"
    assert answer["result"]["not_found"] == [{"field": "claims", "key": None}]
    assert _file(world) == before


# --- an item with no key (cold read S5) ----------------------------------------

KEYLESS = """\
---
id: c1
type: claim_note
title: Claim note
claims:
- value: "7"
  outcome: verified
---
Body.
"""


@pytest.mark.parametrize("surface", SURFACES)
def test_a_keyless_changed_item_suggests_removing_it_by_index(make, surface):
    world = make(KEYLESS)
    before = _file(world)
    refused = _set_claims(world, surface, [{"value": "8"}])
    row = _row(refused, "value_changed")
    assert "--unset 'claims[0]'" in row["suggestion"]
    assert "claims={}" not in row["suggestion"] and "null}" not in row["suggestion"]
    assert _file(world) == before


# --- a datetime with an offset, sent back as read (cold read S7) ---------------

DATED = """\
---
id: c1
type: claim_note
title: Claim note
claims:
- id: k1
  at: 2026-12-01T10:00:00.5+02:00
  value: "7"
  outcome: verified
---
Body.
"""


@pytest.mark.parametrize("surface", SURFACES)
def test_an_item_holding_a_datetime_sent_back_as_read_is_unchanged(make, surface):
    world = make(DATED)
    claims = _bounded_claims(world)
    assert isinstance(claims[0]["at"], str)
    done = _set_claims(world, surface, claims)
    assert done["ok"], done
    assert "outcome: verified" in _file(world).decode()
