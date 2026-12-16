"""An id-less file whose type refuses some fields still holds its derived id (#1857).

ADR-0038 decision 1 makes ``read_entry_id`` the single answer to "which id does
this file hold": lookup, ``create``'s exists check, ``delete`` and git history
all ask it. ADR-0042 decision 8a point 5 promises that a file whose declared
type cannot load some fields is read partially rather than answered "not found",
and never written.

When a file has no ``id:`` line, is not named like its derived id, and carries a
field its type's loader refuses, ``read_entry_id`` isolates the refused fields
with the same rule ``load_for_read`` uses (``_refused_fields`` / ``_without``)
and derives the id through the type's own loader. When no field explains the
refusal (a base field like ``title: [a, b]``, or a loader that rejects the base
keys alone per #1855), no id can be derived and callers answer as before.
"""

from __future__ import annotations

import contextlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.exceptions import EntryExistsError, EntryLoadError
from pyrite.models.core_types import PersonEntry, entry_id_from_markdown, read_entry_id
from pyrite.services import id_pin_service
from pyrite.services.kb_service import _holds_id
from pyrite.storage.repository import KBRepository
from tests.test_refused_fields_stay_absent import OK, _entry
from tests.test_unloadable_file_is_never_written import (  # noqa: F401 - autouse fixture
    SHAPES,
    Shape,
    _loaders_that_refuse,
    _svc,
)


@dataclass(frozen=True)
class IdLessCase:
    rel: str
    entry_type: str
    title: str
    extra: str
    expected_id: str | None
    refused_field: str | None
    loader: str
    explicit_id: str | None = None
    extra_frontmatter: str = ""

    def text(self, body: str = "Zebra body.\n") -> str:
        id_line = f"id: {self.explicit_id}\n" if self.explicit_id else ""
        status = "" if "status:" in self.extra or self.entry_type == "person" else "status: open\n"
        return (
            f"---\n"
            f"type: {self.entry_type}\n"
            f"{id_line}"
            f"title: {self.title}\n"
            f"{self.extra_frontmatter}"
            f"{status}"
            f"{self.extra}"
            f"---\n\n{body}"
        )


# Five shapes from #1857 (first four backed by SHAPES in
# test_unloadable_file_is_never_written.py; fifth is a person deriving id from
# `name` with a refused field).
ISOLATED_SHAPES: dict[str, IdLessCase] = {
    "plugin-int": IdLessCase(
        rel="items/somefile.md",
        entry_type="backlog_item",
        title="Probe Item",
        extra=SHAPES["plugin-int"]["backlog_item"].extra,
        expected_id="probe-item",
        refused_field="rank",
        loader=SHAPES["plugin-int"]["backlog_item"].loader,
    ),
    "metadata-key": IdLessCase(
        rel="items/somefile.md",
        entry_type="backlog_item",
        title="Probe Item",
        extra=SHAPES["metadata-key"]["backlog_item"].extra,
        expected_id="probe-item",
        refused_field="metadata.rank",
        loader=SHAPES["metadata-key"]["backlog_item"].loader,
    ),
    "metadata-whole": IdLessCase(
        rel="items/somefile.md",
        entry_type="task",
        title="Probe Task",
        extra=SHAPES["metadata-whole"]["task"].extra,
        expected_id="probe-task",
        refused_field="metadata",
        loader=SHAPES["metadata-whole"]["task"].loader,
    ),
    "person-name": IdLessCase(
        rel="people/someone.md",
        entry_type="person",
        title="Pioneer Profile",
        extra="metadata: abc\n",
        extra_frontmatter="name: Ada Lovelace\n",
        expected_id="lovelace-ada",
        refused_field="metadata",
        loader="not a mapping",
    ),
}

UNISOLATED_SHAPE = IdLessCase(
    rel="items/somefile.md",
    entry_type="backlog_item",
    title=SHAPES["unisolated"]["backlog_item"].title,
    extra="",
    expected_id=None,
    refused_field=None,
    loader=SHAPES["unisolated"]["backlog_item"].loader,
)

CONTROLS: dict[str, IdLessCase] = {
    "explicit-id": IdLessCase(
        rel="items/other.md",
        entry_type="backlog_item",
        title="Explicit Item",
        extra=SHAPES["metadata-key"]["backlog_item"].extra,
        expected_id="has-id",
        refused_field="metadata.rank",
        loader=SHAPES["metadata-key"]["backlog_item"].loader,
        explicit_id="has-id",
    ),
    "named-like-id": IdLessCase(
        rel="items/named-item.md",
        entry_type="backlog_item",
        title="Named Item",
        extra=SHAPES["metadata-key"]["backlog_item"].extra,
        expected_id="named-item",
        refused_field="metadata.rank",
        loader=SHAPES["metadata-key"]["backlog_item"].loader,
    ),
    "id-less-valid": IdLessCase(
        rel="items/somefile.md",
        entry_type="backlog_item",
        title="Valid Item",
        extra="",
        expected_id="valid-item",
        refused_field=None,
        loader="",
    ),
}


@pytest.fixture(autouse=True)
def _person_loader_with_name_id_and_refusal(monkeypatch):
    """Give ``PersonEntry.from_frontmatter`` a name-derived id (different from
    ``slug(title)``) and the ``metadata: abc`` refusal, so shape 5 proves
    ``read_entry_id`` asks the type's own loader rather than slugifying ``title``."""
    original = PersonEntry.from_frontmatter.__func__

    def from_frontmatter(klass, meta, body=""):
        if isinstance(meta.get("metadata"), str):
            raise TypeError("'str' object is not a mapping")
        entry = original(klass, meta, body)
        if not meta.get("id") and meta.get("name"):
            parts = str(meta["name"]).split()
            derived = (
                f"{parts[-1].lower()}-{'-'.join(parts[:-1]).lower()}"
                if len(parts) >= 2
                else str(meta["name"]).lower()
            )
            entry.id = re.sub(r"[^a-z0-9-]+", "", derived)
        return entry

    monkeypatch.setattr(PersonEntry, "from_frontmatter", classmethod(from_frontmatter))


@pytest.fixture
def make_world(tmp_path):
    from tests._world import build_world

    stack = contextlib.ExitStack()
    count = {"n": 0}

    def make(rel: str, text: str):
        count["n"] += 1
        kb = tmp_path / f"sw{count['n']}"
        (kb / rel).parent.mkdir(parents=True, exist_ok=True)
        (kb / rel).write_text(text, encoding="utf-8")
        w = build_world(
            tmp_path / f"w{count['n']}", kbs=[KBConfig(name="sw", path=kb, kb_type="software")]
        )
        stack.callback(w.close)
        stack.enter_context(w.pointed())
        return w

    with stack:
        yield make


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _cli_get(world, entry_id: str):
    result = world.cli("get", entry_id, "-k", "sw", "--format", "json")
    return result.exit_code, result.stdout + (getattr(result, "stderr", "") or "")


def _read_cli_get(world, entry_id: str):
    from pyrite.read_cli import app as read_app

    result = world.cli("get", entry_id, "-k", "sw", "--format", "json", app=read_app)
    return result.exit_code, result.stdout + (getattr(result, "stderr", "") or "")


def _rest_get(world, entry_id: str):
    resp = world.client.get(f"/api/entries/{entry_id}", params={"kb": "sw"})
    return resp.status_code, resp.text


def _mcp_get(world, entry_id: str):
    res = world.mcp()._dispatch_tool("kb_get", {"entry_id": entry_id, "kb_name": "sw"})
    return (0 if "entry" in res else 1), json.dumps(res, default=str)


SURFACES = {"cli": _cli_get, "pyrite-read": _read_cli_get, "rest": _rest_get, "mcp": _mcp_get}


# -- get: partial read across all four surfaces --------------------------------


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("shape_name", sorted(ISOLATED_SHAPES))
def test_get_finds_id_less_unloadable_file_by_derived_id_on_every_surface(
    make_world, shape_name, surface
):
    case = ISOLATED_SHAPES[shape_name]
    assert case.expected_id is not None
    world = make_world(case.rel, case.text())

    status, text = SURFACES[surface](world, case.expected_id)

    assert status == OK[surface], text
    data = _entry(surface, text)
    assert data["id"] == case.expected_id
    assert data["entry_type"] == case.entry_type
    assert "Zebra body." in data["body"]
    assert [p["field"] for p in data["load_problems"]] == [case.refused_field]
    field = case.refused_field.removeprefix("metadata.")
    assert data.get(field) is None, data
    if field != "metadata":
        assert field not in (data.get("metadata") or {})


@pytest.mark.control(reason="controls already pass on dev: explicit id, named file, valid file")
@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("control_name", sorted(CONTROLS))
def test_get_controls_keep_their_existing_behaviour(make_world, control_name, surface):
    case = CONTROLS[control_name]
    assert case.expected_id is not None
    world = make_world(case.rel, case.text())

    status, text = SURFACES[surface](world, case.expected_id)

    assert status == OK[surface], text
    data = _entry(surface, text)
    assert data["id"] == case.expected_id
    assert data["entry_type"] == case.entry_type
    if case.refused_field is None:
        assert "load_problems" not in data
    else:
        assert [p["field"] for p in data["load_problems"]] == [case.refused_field]


@pytest.mark.control(reason="an unisolated base-field refusal derives no id on dev or after fix")
@pytest.mark.parametrize("surface", SURFACES)
def test_get_of_id_less_file_with_unisolated_title_refusal_answers_not_found(make_world, surface):
    world = make_world(UNISOLATED_SHAPE.rel, UNISOLATED_SHAPE.text())

    status, text = SURFACES[surface](world, "somefile")

    assert status != OK[surface], text
    if surface == "rest":
        assert status == 404, text
    assert "NOT_FOUND" in text or "not found" in text.lower(), text


# -- create: exists check refuses duplicate derived id -------------------------


@pytest.mark.parametrize("shape_name", sorted(ISOLATED_SHAPES))
def test_create_refuses_entry_exists_for_id_less_unloadable_file(make_world, shape_name):
    case = ISOLATED_SHAPES[shape_name]
    assert case.expected_id is not None
    world = make_world(case.rel, case.text())
    root = world.kb_path("sw")
    before = _snapshot(root)
    spec: dict[str, str] = {
        "entry_type": case.entry_type,
        "title": case.title,
        "body": "Duplicate.\n",
    }
    if shape_name == "person-name":
        spec["id"] = case.expected_id

    with pytest.raises(EntryExistsError) as caught:
        _svc(world).create("sw", spec)

    assert caught.value.error_code == "ENTRY_EXISTS"
    assert _snapshot(root) == before


@pytest.mark.parametrize(
    "control_name",
    [
        pytest.param(
            name,
            marks=()
            if name == "named-like-id"
            else pytest.mark.control(reason="explicit-id and valid files already refuse on dev"),
        )
        for name in sorted(CONTROLS)
    ],
)
def test_create_controls_refuse_entry_exists(make_world, control_name):
    case = CONTROLS[control_name]
    assert case.expected_id is not None
    world = make_world(case.rel, case.text())
    root = world.kb_path("sw")
    before = _snapshot(root)
    spec: dict[str, str] = {
        "entry_type": case.entry_type,
        "title": case.title,
        "body": "Duplicate.\n",
    }
    if case.explicit_id:
        spec["id"] = case.explicit_id

    with pytest.raises(EntryExistsError) as caught:
        _svc(world).create("sw", spec)

    assert caught.value.error_code == "ENTRY_EXISTS"
    assert _snapshot(root) == before


@pytest.mark.control(reason="unisolated id-less file derives no id, so create of another id works")
def test_create_beside_id_less_unisolated_file_leaves_it_untouched(make_world):
    world = make_world(UNISOLATED_SHAPE.rel, UNISOLATED_SHAPE.text())
    root = world.kb_path("sw")
    original = (root / UNISOLATED_SHAPE.rel).read_bytes()

    created = _svc(world).create(
        "sw",
        {"entry_type": "backlog_item", "title": "Other Item", "body": "Fresh.\n"},
    )

    assert created.entry.id == "other-item"
    assert (root / UNISOLATED_SHAPE.rel).read_bytes() == original


# -- delete: refuses ENTRY_UNREADABLE and leaves file untouched ----------------


@pytest.mark.parametrize("shape_name", sorted(ISOLATED_SHAPES))
def test_delete_refuses_entry_unreadable_and_leaves_id_less_unloadable_file_unchanged(
    make_world, shape_name
):
    case = ISOLATED_SHAPES[shape_name]
    assert case.expected_id is not None
    world = make_world(case.rel, case.text())
    root = world.kb_path("sw")
    before = _snapshot(root)

    with pytest.raises(EntryLoadError) as caught:
        _svc(world).delete_entry(case.expected_id, "sw", readable_kbs={"sw"})

    assert caught.value.error_code == "ENTRY_UNREADABLE"
    assert _snapshot(root) == before


@pytest.mark.parametrize(
    "control_name",
    [
        pytest.param(
            name,
            marks=()
            if name == "named-like-id"
            else pytest.mark.control(reason="explicit-id and valid files already pass on dev"),
        )
        for name in sorted(CONTROLS)
    ],
)
def test_delete_controls_keep_their_existing_behaviour(make_world, control_name):
    case = CONTROLS[control_name]
    assert case.expected_id is not None
    world = make_world(case.rel, case.text())
    root = world.kb_path("sw")
    before = _snapshot(root)

    if case.refused_field is None:
        result = _svc(world).delete_entry(case.expected_id, "sw", readable_kbs={"sw"})
        assert result.deleted is True
        assert not (root / case.rel).exists()
    else:
        with pytest.raises(EntryLoadError) as caught:
            _svc(world).delete_entry(case.expected_id, "sw", readable_kbs={"sw"})
        assert caught.value.error_code == "ENTRY_UNREADABLE"
        assert _snapshot(root) == before


@pytest.mark.parametrize("shape_name", sorted(ISOLATED_SHAPES))
def test_cli_delete_refuses_entry_unreadable_for_id_less_unloadable_file(make_world, shape_name):
    case = ISOLATED_SHAPES[shape_name]
    assert case.expected_id is not None
    world = make_world(case.rel, case.text())
    root = world.kb_path("sw")
    before = _snapshot(root)

    result = world.cli("delete", case.expected_id, "-k", "sw", "--force", "--format", "json")
    output = (result.stdout or "") + (getattr(result, "stderr", "") or "")

    assert result.exit_code == 1, output
    assert "ENTRY_UNREADABLE" in output, output
    assert "NOT_FOUND" not in output, output
    assert _snapshot(root) == before


@pytest.mark.control(reason="unisolated id-less file derives no id, so delete answers NOT_FOUND")
def test_delete_of_id_less_file_with_unisolated_refusal_answers_not_found(make_world):
    world = make_world(UNISOLATED_SHAPE.rel, UNISOLATED_SHAPE.text())
    root = world.kb_path("sw")
    before = _snapshot(root)

    result = world.cli("delete", "somefile", "-k", "sw", "--force", "--format", "json")
    output = (result.stdout or "") + (getattr(result, "stderr", "") or "")

    assert result.exit_code == 1, output
    assert "NOT_FOUND" in output, output
    assert _snapshot(root) == before


# -- direct callers of read_entry_id & #1855/#1874 base-keys regime ------------


@pytest.mark.parametrize("shape_name", sorted(ISOLATED_SHAPES))
def test_every_direct_caller_of_read_entry_id_agrees_on_derived_id(make_world, shape_name):
    case = ISOLATED_SHAPES[shape_name]
    assert case.expected_id is not None
    text = case.text()
    world = make_world(case.rel, text)
    path = world.kb_path("sw") / case.rel
    repo = KBRepository(KBConfig(name="sw", path=world.kb_path("sw"), kb_type="software"))

    assert read_entry_id(text) == case.expected_id
    assert repo.read_id(path) == (case.expected_id, None)
    assert _holds_id(text.encode("utf-8"), case.expected_id) is True
    assert entry_id_from_markdown(text) == case.expected_id


@pytest.mark.control(
    reason="ADR-0042 decision 8a: ids pin skips id-less unloadable files on dev and after #1857"
)
@pytest.mark.parametrize("shape_name", sorted(ISOLATED_SHAPES))
def test_ids_pin_skips_id_less_unloadable_file_and_leaves_it_unchanged(make_world, shape_name):
    """ADR-0042 decision 8a: `ids pin` must not write into an id-less file whose
    type refuses a field, even though `read_entry_id` derives its read-side id."""
    case = ISOLATED_SHAPES[shape_name]
    assert case.expected_id is not None
    world = make_world(case.rel, case.text())
    root = world.kb_path("sw")
    original = (root / case.rel).read_bytes()
    before = _snapshot(root)
    kb_cfg = KBConfig(name="sw", path=root, kb_type="software")

    found = id_pin_service.scan(kb_cfg)
    assert found.missing == []
    assert [row["path"] for row in found.skipped] == [case.rel]

    planned = id_pin_service.plan(found, {})
    assert planned["pinned"] == []
    applied = id_pin_service.apply(found, planned)
    assert applied["pinned"] == []
    assert [row["path"] for row in applied["skipped"]] == [case.rel]
    assert (root / case.rel).read_bytes() == original
    assert _snapshot(root) == before

    cli_result = world.cli("ids", "pin", "-k", "sw", "--format", "json")
    assert cli_result.exit_code == 3, cli_result.stdout + (getattr(cli_result, "stderr", "") or "")
    payload = json.loads(cli_result.stdout)
    assert payload["pinned"] == []
    assert [row["path"] for row in payload["skipped"]] == [case.rel]
    assert (root / case.rel).read_bytes() == original
    assert _snapshot(root) == before


@pytest.mark.control(reason="loader rejecting base keys alone derives no id on dev or after fix")
def test_loader_requiring_more_than_base_keys_derives_no_id(make_world, monkeypatch):
    """Contract from #1855: a loader that refuses ``{type, id, title}`` alone
    cannot have refused fields isolated, so ``read_entry_id`` raises and ``get``
    answers ``NOT_FOUND`` rather than guessing an id."""
    from pyrite_software_kb.entry_types import BacklogItemEntry

    original = BacklogItemEntry.from_frontmatter.__func__

    def needs_extra_key(klass, meta, body=""):
        if "mandatory_extra" not in meta:
            raise KeyError("mandatory_extra")
        if meta.get("status") == "weird":
            raise ValueError("status must be one of: open, done")
        return original(klass, meta, body)

    monkeypatch.setattr(BacklogItemEntry, "from_frontmatter", classmethod(needs_extra_key))
    text = (
        "---\n"
        "type: backlog_item\n"
        "title: Needs Extra\n"
        "mandatory_extra: yes\n"
        "status: weird\n"
        "---\n\nBody.\n"
    )
    world = make_world("items/somefile.md", text)

    with pytest.raises(ValueError, match="status must be one of"):
        read_entry_id(text)
    assert entry_id_from_markdown(text) is None
    assert _holds_id(text.encode("utf-8"), "needs-extra") is False

    status, out = _cli_get(world, "needs-extra")
    assert status == 1, out
    assert "NOT_FOUND" in out, out
