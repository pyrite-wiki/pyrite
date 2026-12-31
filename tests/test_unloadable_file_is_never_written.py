"""A file its declared type cannot load is written not at all (ADR-0042 8a; #1261).

The invariant: no write lands on a file whose declared type cannot load it,
and no validator or hook ever receives an entry its type did not fully load.
It has one enforcement point: every writer loads strictly
(``KBRepository._load_entry``; ``load`` re-raises ``EntryLoadError``), so the
refusal, ``ENTRY_UNREADABLE``, reaches the caller before any operation,
validator or hook runs. The partial read (``load_for_read``) has one caller,
the single-entry read (``tests/test_refused_fields_stay_absent.py``).

Rounds 1 and 2 of #1311 failed this on shapes their tests did not range over:
a hooked type (``task``, whose ``before_save`` workflow gate passes when the
old status is missing) and a ``metadata:`` that is not a mapping. So this file
is a matrix: every shape x every write method x {hooked ``task``, unhooked
``backlog_item``}, with spy ``before_save``/``before_delete`` hooks and a spy
on validation that must never see the entry.

The write methods are not a hand-kept list of the ones somebody remembered:
``test_every_loader_and_writer_call_site_is_classified`` walks the source for
every call that loads an entry or writes an entry file, and fails on one this
file does not classify. A writer is classified by naming the write methods
below that exercise it, so a new writer cannot join without a row in the
matrix.

Those writers take one entry and refuse. A writer over the whole KB (``kb meta
move`` and ``inline``) is a SKIPPER instead: it skips a file that does not
load, reports it as ``unreadable``, leaves its bytes and converts the rest
(the maintainer's decision on #2628). It names its own rows, SKIP_METHODS, and
has its own matrix. The skipped file still counts for its id: a ledger under
``.kb/meta/`` that its id could share by letter case is not written, and when
its id cannot be determined, no ledger is written at all.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.exceptions import OUTSIDE_TEXT_WITHHELD

REPO = Path(__file__).resolve().parents[1]
REL = "items/x.md"  # the file under test, KB-relative: messages name this, never the absolute path


# -- shapes: a file each type's loader refuses ---------------------------------
#
# `extra` is the frontmatter lines after `type`/`id`/`title`; `title` replaces
# the title line. `field` is the refused key a message must name (None: not
# isolated to a field); `loader` a fragment of the loader's own message.
# In-tree triggers are used where they exist; the rest are injected by
# `_loaders_that_refuse` below, as a plugin's loader can refuse.


@dataclass(frozen=True)
class Shape:
    extra: str = ""
    title: str = "T"
    field: str | None = None
    loader: str = ""


SHAPES: dict[str, dict[str, Shape]] = {
    # A scalar field of a hooked type and of an unhooked one (injected: no
    # in-tree loader refuses a status value).
    "scalar": {
        "task": Shape("status: weird\n", field="status", loader="status must be one of"),
        "backlog_item": Shape("status: weird\n", field="status", loader="status must be one of"),
    },
    # The whole `metadata:` is not a mapping: real for `task` (the round-2
    # blocker), injected for `backlog_item`, whose loader keeps it.
    "metadata-whole": {
        "task": Shape("metadata: abc\n", field="metadata", loader="not a mapping"),
        "backlog_item": Shape("metadata: abc\n", field="metadata", loader="not a mapping"),
    },
    # One key under `metadata:`: real for `backlog_item` (`int()` of rank),
    # injected for `task`.
    "metadata-key": {
        "task": Shape("metadata:\n  probe: bad\n", field="metadata.probe", loader="probe"),
        "backlog_item": Shape(
            "metadata:\n  rank: .inf\n", field="metadata.rank", loader="float infinity"
        ),
    },
    # A plugin field the plugin's loader converts with `int()` (until #1263).
    "plugin-int": {
        "backlog_item": Shape("rank: .inf\n", field="rank", loader="float infinity"),
    },
    # A base field: no field alone explains it, so a read cannot be partial.
    "unisolated": {
        "task": Shape(title="[a, b]", loader="title must be a string"),
        "backlog_item": Shape(title="[a, b]", loader="title must be a string"),
    },
}
HOOKED = {"task": True, "backlog_item": False}  # task: the workflow gate (before_save)


def _text(entry_type: str, shape: Shape, entry_id: str = "x", body: str = "Body\n") -> str:
    status = "" if "status:" in shape.extra else "status: open\n"
    return (
        f"---\ntype: {entry_type}\nid: {entry_id}\ntitle: {shape.title}\n{status}"
        f"{shape.extra}---\n\n{body}"
    )


def _refusing(original):
    """A ``from_frontmatter`` that raises on the injected shapes, the way a
    loader raises, and otherwise is ``original``."""

    def from_frontmatter(klass, meta, body=""):
        if meta.get("status") == "weird":
            raise ValueError("status must be one of: open, done")
        nested = meta.get("metadata")
        if isinstance(nested, dict) and nested.get("probe") == "bad":
            raise ValueError("probe: refused by the loader")
        if isinstance(nested, str):
            raise TypeError("'str' object is not a mapping")
        return original(klass, meta, body)

    return classmethod(from_frontmatter)


@pytest.fixture(autouse=True)
def _loaders_that_refuse(monkeypatch):
    """Inject refusals in each loader; a file without those shapes loads normally."""
    from pyrite.models.task import TaskEntry
    from pyrite_software_kb.entry_types import BacklogItemEntry

    task_loader = _refusing(TaskEntry.from_frontmatter.__func__)
    backlog_loader = _refusing(BacklogItemEntry.from_frontmatter.__func__)
    monkeypatch.setattr(TaskEntry, "from_frontmatter", task_loader)
    monkeypatch.setattr(BacklogItemEntry, "from_frontmatter", backlog_loader)


class _SpyPlugin:
    """Seeded into the world's plugin registry (no service is patched): a
    ``before_save``, ``after_save``, ``before_delete`` and ``after_delete``
    hook and a validator, each recording the entry id it was handed."""

    name = "spy_unloadable_1261"

    def __init__(self, calls: list[tuple[str, str]]):
        self.calls = calls

    def get_hooks(self) -> dict:
        def spy(name):
            return lambda entry, context: self.calls.append((name, str(entry.id)))

        names = ("before_save", "after_save", "before_delete", "after_delete")
        return {name: [spy(name)] for name in names}

    def get_validators(self) -> list:
        def validate(entry_type, data, context):
            self.calls.append(("validate", str(data.get("id", ""))))
            return []

        return [validate]


@pytest.fixture
def spies():
    from pyrite.plugins.registry import get_registry

    calls: list[tuple[str, str]] = []
    reg = get_registry()
    reg.discover()
    reg.register(_SpyPlugin(calls))
    yield calls
    reg._plugins.pop(_SpyPlugin.name, None)
    reg._conformance_cache.pop(_SpyPlugin.name, None)


@pytest.fixture
def make_world(tmp_path):
    import contextlib

    from tests._world import build_world

    stack = contextlib.ExitStack()
    count = {"n": 0}

    def make(files: dict[str, str], kb_yaml: str | None = None):
        count["n"] += 1
        kb = tmp_path / f"sw{count['n']}"
        if kb_yaml:
            files = {"kb.yaml": kb_yaml, **files}
        for rel, text in files.items():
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


# -- the write methods, each through its own entry point -----------------------


@dataclass
class Outcome:
    code: str | None  # the error code the surface carries (None: the surface has none)
    message: str
    ok: bool  # the surface reported success
    status: int | None = None  # REST's HTTP status


def _json_or(text: str) -> dict:
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _cli(world, *args) -> Outcome:
    result = world.cli(*args)
    output = (result.stdout or "") + (getattr(result, "stderr", "") or "")
    data = _json_or(result.stdout) or _json_or(getattr(result, "stderr", "") or "")
    error = data.get("error") if isinstance(data.get("error"), dict) else data
    code = error.get("code") or error.get("error_code")
    if code is None:  # the rich form: `ERROR [CODE]: message`
        match = re.search(r"\[([A-Z_]+)\]", output)
        code = match.group(1) if match else None
    if result.exit_code == 0 and code is None:
        return Outcome(None, output, True)
    assert result.exit_code == 1, (result.exit_code, output)
    return Outcome(code, output, False)


def _rest(resp) -> Outcome:
    if resp.status_code < 400:
        return Outcome(None, resp.text, True, resp.status_code)
    detail = resp.json().get("detail") or {}
    return Outcome(detail.get("code"), detail.get("message", ""), False, resp.status_code)


def _mcp(res: dict) -> Outcome:
    if "error" not in res and "error_code" not in res:
        return Outcome(None, json.dumps(res, default=str), True)
    error = res.get("error")
    message = error.get("message", "") if isinstance(error, dict) else str(error)
    code = res.get("error_code") or (error.get("code") if isinstance(error, dict) else None)
    return Outcome(code, message, False)


def _service(call) -> Outcome:
    from pyrite.exceptions import PyriteError

    try:
        call()
    except PyriteError as e:
        return Outcome(e.error_code, str(e), False)
    return Outcome(None, "", True)


def _svc(world):
    from pyrite.services.kb_service import KBService
    from pyrite.storage.database import PyriteDB

    db = PyriteDB(world.config.settings.index_path)
    world.track_db(db)
    return KBService(world.config, db)


def w_rest_patch(world):
    return _rest(
        world.client.patch("/api/entries/x", json={"kb": "sw", "field": "status", "value": "done"})
    )


def w_rest_put_echo(world):
    got = world.client.get("/api/entries/x", params={"kb": "sw"})
    read = got.json() if got.status_code == 200 else {"title": "Y"}
    body = {k: read[k] for k in ("title", "body", "tags", "metadata") if read.get(k) is not None}
    return _rest(world.client.put("/api/entries/x", json={"kb": "sw", **body, "title": "Y"}))


def w_mcp_update_echo(world):
    server = world.mcp()
    got = server._dispatch_tool("kb_get", {"entry_id": "x", "kb_name": "sw"})
    read = got.get("entry") or {"title": "Y"}
    return _mcp(server._dispatch_tool("kb_update", {**read, "entry_id": "x", "kb_name": "sw"}))


def w_cli_update(world):
    return _cli(world, "update", "x", "-k", "sw", "-f", "title=Y", "--format", "json")


def w_cli_delete(world):
    return _cli(world, "delete", "x", "-k", "sw", "--force")


def w_rest_delete(world):
    return _rest(world.client.delete("/api/entries/x", params={"kb": "sw"}))


def w_mcp_delete(world):
    return _mcp(world.mcp()._dispatch_tool("kb_delete", {"entry_id": "x", "kb_name": "sw"}))


def w_cli_link(world):
    return _cli(world, "link", "x", "ok", "-k", "sw", "--format", "json")


def w_mcp_link(world):
    return _mcp(
        world.mcp()._dispatch_tool(
            "kb_link", {"source_id": "x", "source_kb": "sw", "target_id": "ok"}
        )
    )


def w_bulk_link(world):
    # The unreadable source fails its own item; the next item still lands.
    results = _svc(world).add_links(
        "sw", [{"source": "x", "target": "ok"}, {"source": "ok", "target": "ok2"}]
    )
    assert results[1].get("status") not in (None, "failed"), results
    first = results[0]
    if first.get("status") == "failed":
        return Outcome(first.get("error_code"), first.get("error", ""), False)
    return Outcome(None, json.dumps(results), True)


def w_cli_rename(world):
    return _cli(world, "rename", "x", "x2", "-k", "sw", "--format", "json")


def w_cli_task_claim(world):
    return _cli(world, "task", "claim", "x", "-k", "sw", "-a", "agent:a")


def w_mcp_task_claim(world):
    return _mcp(
        world.mcp()._dispatch_tool(
            "task_claim", {"task_id": "x", "kb_name": "sw", "assignee": "agent:a"}
        )
    )


def w_cli_task_start(world):
    return _cli(world, "task", "start", "x", "-k", "sw", "-a", "agent:a")


def w_mcp_task_start(world):
    return _mcp(
        world.mcp()._dispatch_tool(
            "task_start", {"task_id": "x", "kb_name": "sw", "assignee": "agent:a"}
        )
    )


def w_cli_task_finish(world):
    return _cli(world, "task", "finish", "x", "-k", "sw", "--walk", "--reason", "r")


def w_mcp_task_finish(world):
    return _mcp(
        world.mcp()._dispatch_tool(
            "task_finish", {"task_id": "x", "kb_name": "sw", "walk": True, "reason": "r"}
        )
    )


def w_cli_task_park(world):
    return _cli(world, "task", "park", "x", "-k", "sw", "--reason", "r")


def w_mcp_task_park(world):
    return _mcp(
        world.mcp()._dispatch_tool("task_park", {"task_id": "x", "kb_name": "sw", "reason": "r"})
    )


def w_cli_task_unpark(world):
    return _cli(world, "task", "unpark", "x", "-k", "sw")


def w_mcp_task_unpark(world):
    return _mcp(world.mcp()._dispatch_tool("task_unpark", {"task_id": "x", "kb_name": "sw"}))


def w_cli_task_update_audited(world):
    # `--comment` reads the old status first (task_service.update_task).
    return _cli(world, "task", "update", "x", "-k", "sw", "-s", "done", "--comment", "c")


def w_mcp_task_update(world):
    return _mcp(
        world.mcp()._dispatch_tool(
            "task_update", {"task_id": "x", "kb_name": "sw", "status": "done"}
        )
    )


def w_mcp_task_checkpoint(world):
    return _mcp(
        world.mcp()._dispatch_tool(
            "task_checkpoint", {"task_id": "x", "kb_name": "sw", "message": "m"}
        )
    )


def w_cli_task_reset(world):
    return _cli(world, "task", "reset", "x", "-k", "sw")


def w_apply_operations(world):
    # A plugin's write through `ctx.kb_service` (ADR-0042 decision 12).
    from pyrite.storage.file_operations import Set

    return _service(lambda: _svc(world).apply_operations("x", "sw", [Set("title", "Y")]))


def w_update_entry(world):
    return _service(lambda: _svc(world).update_entry("x", "sw", title="Y"))


def _qa_fix(world, issue: dict, bucket: str) -> Outcome:
    from pyrite.services.qa_fix_service import QAFixService

    svc = _svc(world)
    report = QAFixService(world.config, svc.db, kb_svc=svc).fix_kb(
        "sw", dry_run=False, validate_kb_fn=lambda _kb: {"issues": [issue]}
    )
    hit = [f for f in report[bucket] if f.get("entry_id") == "x"]
    if not hit or any(f.get("entry_id") == "x" for f in report["fixed"]):
        return Outcome(None, json.dumps(report, default=str), True)
    reason = str(hit[0].get("reason"))
    code = reason.split(":", 1)[0] if reason.startswith("ENTRY_UNREADABLE") else None
    return Outcome(code, reason, False)


def w_qa_fix_field(world):
    # A field fix is one write inside `attempt()`, which records a failure per
    # write and goes on (the run does not stop on x).
    issue = {"entry_id": "x", "kb_name": "sw", "rule": "invalid_date", "field": "date"}
    issue["message"] = "invalid date: '2026-01'"
    return _qa_fix(world, issue, "failed")


def w_qa_fix_merge(world):
    # The double-spelling merge loads the file OUTSIDE `attempt()`: a raise
    # there would end the whole run; it is a hand fix that names the file.
    issue = {"entry_id": "x", "kb_name": "sw", "rule": "field_spelled_twice", "field": "title"}
    return _qa_fix(world, issue, "manual")


WRITE_METHODS = {
    f.__name__[2:]: f
    for f in (
        w_rest_patch,
        w_rest_put_echo,
        w_mcp_update_echo,
        w_cli_update,
        w_cli_delete,
        w_rest_delete,
        w_mcp_delete,
        w_cli_link,
        w_mcp_link,
        w_bulk_link,
        w_cli_rename,
        w_cli_task_claim,
        w_mcp_task_claim,
        w_cli_task_start,
        w_mcp_task_start,
        w_cli_task_finish,
        w_mcp_task_finish,
        w_cli_task_park,
        w_mcp_task_park,
        w_cli_task_unpark,
        w_mcp_task_unpark,
        w_cli_task_update_audited,
        w_mcp_task_update,
        w_mcp_task_checkpoint,
        w_cli_task_reset,
        w_apply_operations,
        w_update_entry,
        w_qa_fix_field,
        w_qa_fix_merge,
    )
}

#: The surfaces whose refusal carries no code of its own: the message must
#: still say ENTRY_UNREADABLE's facts.
_NO_CODE = {"qa_fix_field"}

MATRIX = [
    pytest.param(shape, method, entry_type, id=f"{shape}-{method}-{entry_type}")
    for shape, per_type in SHAPES.items()
    for entry_type in per_type
    for method in WRITE_METHODS
]


@pytest.mark.parametrize(("shape", "method", "entry_type"), MATRIX)
def test_no_write_lands_and_no_guard_sees_the_entry(make_world, spies, shape, method, entry_type):
    spec = SHAPES[shape][entry_type]
    files = {
        REL: _text(entry_type, spec),
        "ok.md": _text(entry_type, Shape(), "ok"),
        "ok2.md": _text(entry_type, Shape(), "ok2"),
    }
    world = make_world(files)
    root = world.kb_path("sw")
    before = _snapshot(root)
    spies.clear()

    outcome = WRITE_METHODS[method](world)

    assert not outcome.ok, f"{method} reported success: {outcome.message}"
    if method not in _NO_CODE:
        assert outcome.code == "ENTRY_UNREADABLE", outcome
    if outcome.status is not None:
        assert outcome.status == 422, outcome
    message = outcome.message.replace("\n", " ")
    assert REL in message, message
    assert str(root) not in message, "the absolute path leaked"
    assert f"`{entry_type}`" in message, message
    if spec.field:
        assert spec.field in message, message
    _assert_loader_text(spec.loader, message, local=method.startswith("cli_"))
    after = _snapshot(root)
    if method == "bulk_link":
        assert after[REL] == before[REL]
        assert set(after) == set(before)
    else:
        assert after == before, sorted(k for k in after if after.get(k) != before.get(k))
    # A validator handed data with no `id` records "" (the spy records
    # `data.get("id", "")`); it may have run on the refused entry, so an
    # id-less call fails the test the same way a call with the entry's id
    # does. Calls on the companion entries (`ok`, `ok2`) are not the refused
    # entry and stay out.
    seen = [c for c in spies if c[1] in ("x", "")]
    assert seen == [], f"a guard was handed the entry its type did not load: {seen}"


def _assert_loader_text(loader: str, message: str, *, local: bool) -> None:
    """The loader's own text is in the refusal for the local process (the CLI);
    a network caller or a bare service call gets it only when the loader raised
    a PyriteError, else Pyrite's withheld text (ADR-0052 N3, 0.26.2)."""
    if local:
        assert loader in message, message
    else:
        assert loader in message or OUTSIDE_TEXT_WITHHELD in message, message


def test_a_network_refusal_withholds_the_loaders_text_and_the_cli_shows_it(make_world):
    # backlog_item's own loader runs int() on `metadata.rank: .inf`: the text
    # ("cannot convert float infinity to integer") is Python's, not Pyrite's.
    spec = SHAPES["metadata-key"]["backlog_item"]
    world = make_world(
        {REL: _text("backlog_item", spec), "ok.md": _text("backlog_item", Shape(), "ok")}
    )

    rest = w_rest_patch(world)
    cli = w_cli_update(world)

    assert rest.code == "ENTRY_UNREADABLE" and rest.status == 422, rest
    assert "float infinity" not in rest.message, rest.message
    assert OUTSIDE_TEXT_WITHHELD in rest.message, rest.message
    assert REL in rest.message, rest.message
    assert "float infinity" in cli.message, cli.message


@pytest.mark.control(reason="the spies fire on a file that loads: they can see a guard run")
@pytest.mark.parametrize("entry_type", ["task", "backlog_item"])
def test_the_spies_see_every_guard_on_a_file_that_loads(make_world, spies, entry_type):
    # Without this the matrix's "no guard saw the entry" could pass because
    # the spy plugin never runs at all.
    world = make_world({REL: _text(entry_type, Shape())})

    assert w_cli_update(world).ok
    assert w_cli_delete(world).ok

    seen = {name for name, entry_id in spies if entry_id == "x"}
    assert {"validate", "before_save", "after_save", "before_delete"} <= seen, spies


@pytest.mark.control(reason="the same methods on a file that loads: never ENTRY_UNREADABLE")
@pytest.mark.parametrize("entry_type", ["task", "backlog_item"])
def test_a_file_that_loads_is_never_refused_as_unreadable(make_world, entry_type):
    # Guards the matrix itself: the refusal is the file's, not the method's.
    # (A loadable task may still be refused by its gate, open -> done: that is
    # VALIDATION_FAILED, never ENTRY_UNREADABLE.)
    for method, write in WRITE_METHODS.items():
        world = make_world(
            {
                REL: _text(entry_type, Shape()),
                "ok.md": _text(entry_type, Shape(), "ok"),
                "ok2.md": _text(entry_type, Shape(), "ok2"),
            }
        )
        world.index("sw")
        outcome = write(world)
        assert outcome.code != "ENTRY_UNREADABLE", (method, outcome)


def test_rest_patch_never_lands_a_status_the_task_gate_would_refuse(make_world):
    # The groom's red line at 853a74da: 200 with changed:true. `open -> done`
    # is no task transition; round 2 skipped the gate on the partial model.
    world = make_world({"t.md": _text("task", SHAPES["metadata-whole"]["task"], "t")})
    path = world.kb_path("sw") / "t.md"
    before = path.read_bytes()

    resp = world.client.patch(
        "/api/entries/t", json={"kb": "sw", "field": "status", "value": "done"}
    )

    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "ENTRY_UNREADABLE"
    assert path.read_bytes() == before


# -- regimes -------------------------------------------------------------------


def test_a_rename_never_rewrites_a_linking_file_its_type_cannot_load(make_world):
    # Rename rewrites `[[old]]` in every linking file; a linker whose type
    # cannot load keeps its bytes and is listed with the reason.
    shape = SHAPES["plugin-int"]["backlog_item"]
    world = make_world(
        {
            REL: _text("backlog_item", shape, body="See [[ok]].\n"),
            "ok.md": _text("backlog_item", Shape(), "ok"),
            "fine.md": _text("backlog_item", Shape(), "fine", body="See [[ok]].\n"),
        }
    )
    root = world.kb_path("sw")
    before = (root / REL).read_bytes()

    result = world.cli("rename", "ok", "ok-renamed", "-k", "sw", "--format", "json")

    data = json.loads(result.stdout)
    assert result.exit_code == 3 and data["outcome"] == "partial", result.output  # a file skipped
    assert (root / REL).read_bytes() == before
    skipped = {s["path"]: s["reason"] for s in data["files_skipped"]}
    assert REL in skipped and "does not load" in skipped[REL], data
    assert "[[ok-renamed]]" in (root / "fine.md").read_text(encoding="utf-8")


def test_nothing_moves_in_a_templated_subdirectory(make_world, spies):
    # `backlog/{status}`: the round-1 head moved such a file into
    # `backlog/open/` (the model's default status). Every write is refused,
    # so nothing moves and no file appears.
    kb_yaml = "name: sw\ntypes:\n  backlog_item:\n    subdirectory: 'backlog/{status}'\n"
    rel = "backlog/weird/x.md"
    world = make_world({rel: _text("backlog_item", SHAPES["scalar"]["backlog_item"])}, kb_yaml)
    root = world.kb_path("sw")
    before = _snapshot(root)

    for args in (
        ("update", "x", "-k", "sw", "-f", "title=Y"),
        ("update", "x", "-k", "sw", "-f", "status=done"),
    ):
        result = world.cli(*args)
        assert result.exit_code == 1, result.output
        assert rel in result.output.replace("\n", "")

    assert _snapshot(root) == before
    # Same as the matrix: an id-less validator call may have run on the
    # refused entry, so it fails the test too.
    assert [c for c in spies if c[1] in ("x", "")] == []


# -- writers that skip and report instead of refusing (#2571) --------------------
#
# The matrix above is for a write aimed at one entry: refusing it with
# ENTRY_UNREADABLE is the whole answer. `kb meta move` and `kb meta inline`
# convert every entry of the KB in one run, and their shipped contract
# (maintainer's decision on #2628) is to skip a file its type cannot load,
# report it as `unreadable`, leave its bytes, and still convert the rest. A
# refusal would stop the run on one bad file, so these writers get their own
# kind (SKIPPER) and their own test: the same invariant (no write lands on
# the file), a different outcome for the caller.

#: The KB declares one meta field on each type; every file carries it.
_META_KB = (
    "name: sw\ntypes:\n"
    "  task:\n    meta_fields:\n      - review_note\n"
    "  backlog_item:\n    meta_fields:\n      - review_note\n"
)
_NOTE = "review_note: r\n"


def _with_note(spec: Shape) -> Shape:
    return Shape(spec.extra + _NOTE, spec.title, spec.field, spec.loader)


def _meta(world, action: str) -> tuple[int, dict]:
    result = world.cli("kb", "meta", action, "-k", "sw", "--no-commit", "--format", "json")
    return result.exit_code, json.loads(result.stdout)


def s_cli_meta_move(world, entry_type: str, spec: Shape, twin: bool) -> tuple[bytes, int, dict]:
    """The unloadable file's bytes before the run, and the run's exit code and report."""
    # x.md is unloadable and still carries the declared field: a move that
    # reached it would take `review_note` out of it.
    root = world.kb_path("sw")
    if twin:
        (root / TWIN).write_text(_text(entry_type, Shape(_NOTE), "X"), encoding="utf-8")
    (root / REL).write_text(_text(entry_type, _with_note(spec)), encoding="utf-8")
    return ((root / REL).read_bytes(), *_meta(world, "move"))


def s_cli_meta_inline(world, entry_type: str, spec: Shape, twin: bool) -> tuple[bytes, int, dict]:
    # The entry loads for the move, so its note is in its ledger. Without a
    # twin that entry is x.md, and a hand edit then breaks it: an inline that
    # reached it would write the note back. With one it is the twin, and x.md,
    # unloadable, joins the KB afterwards.
    root = world.kb_path("sw")
    rel, entry_id = (TWIN, "X") if twin else (REL, "x")
    (root / rel).write_text(_text(entry_type, Shape(_NOTE), entry_id), encoding="utf-8")
    code, data = _meta(world, "move")
    assert code == 0 and sorted(data["files"]) == sorted(
        [
            ".kb/meta/ok.jsonl",
            ".kb/meta/ok2.jsonl",
            f".kb/meta/{entry_id}.jsonl",
            rel,
            "ok.md",
            "ok2.md",
        ]
    ), data
    (root / REL).write_text(_text(entry_type, spec), encoding="utf-8")
    return ((root / REL).read_bytes(), *_meta(world, "inline"))


TWIN = "twin.md"  # loads, and its id `X` shares x.md's ledger by letter case

SKIP_METHODS = {f.__name__[2:]: f for f in (s_cli_meta_move, s_cli_meta_inline)}

SKIP_MATRIX = [
    pytest.param(
        shape, method, entry_type, twin, id=f"{shape}-{method}-{entry_type}{'-twin' * twin}"
    )
    for shape, per_type in SHAPES.items()
    for entry_type in per_type
    for method in SKIP_METHODS
    for twin in (False, True)
]


def _reasons(data: dict) -> set[tuple[str, str]]:
    return {(s["path"], s["reason"]) for s in data["skipped"]}


@pytest.mark.parametrize(("shape", "method", "entry_type", "twin"), SKIP_MATRIX)
def test_a_kb_wide_conversion_skips_and_reports_the_file_and_converts_the_rest(
    make_world, spies, shape, method, entry_type, twin
):
    spec = SHAPES[shape][entry_type]
    world = make_world(
        {
            "ok.md": _text(entry_type, Shape(_NOTE), "ok"),
            "ok2.md": _text(entry_type, Shape(_NOTE), "ok2"),
        },
        _META_KB,
    )
    root = world.kb_path("sw")
    (root / REL).parent.mkdir(parents=True, exist_ok=True)
    spies.clear()

    before, code, data = SKIP_METHODS[method](world, entry_type, spec, twin)

    # the file is untouched, byte for byte
    assert (root / REL).read_bytes() == before
    assert REL not in data["files"], data
    # the run reports it as unreadable, by its KB-relative name only
    assert (REL, "unreadable") in _reasons(data), data
    assert str(root) not in json.dumps(data), "the absolute path leaked"
    if twin:
        # the entry whose ledger x.md's id shares by case is reported and left:
        # no reader would read that ledger once x.md is fixed
        assert (TWIN, "shared_by_case") in _reasons(data), data
        assert not {TWIN, ".kb/meta/X.jsonl", ".kb/meta/x.jsonl"} & set(data["files"]), data
        moved_before = method == "cli_meta_inline"
        assert (_NOTE in (root / TWIN).read_text(encoding="utf-8")) != moved_before
        ledger = root / ".kb" / "meta" / "X.jsonl"
        assert ledger.exists() == moved_before
        if moved_before:
            assert len(ledger.read_text(encoding="utf-8").splitlines()) == 1  # the move's
    # and the other entries are still converted: some written, some skipped
    assert code == 3, (code, data)
    for rel in ("ok.md", "ok2.md"):
        assert rel in data["files"], data
        has_note = _NOTE in (root / rel).read_text(encoding="utf-8")
        assert has_note == (method == "cli_meta_inline"), (rel, method)
    # meta move/inline call no hooks or validators at all, so this pins that,
    # not that x.md was never reached: the byte-equality check above does that.
    assert spies == []


#: What x.md may be when it does not load, as (path, bytes), beside a loadable
#: entry whose id is `X`. Each states or derives an id that is `X` by case.
_HOLDS_X = {
    # no `id:`, a refused field: the id its title gives (`x`)
    "derived-from-title": (REL, "---\ntype: task\ntitle: x\nstatus: weird\n---\n"),
    # the same, stated
    "states-it": (REL, "---\ntype: task\nid: x\ntitle: T\nstatus: weird\n---\n"),
    # a collection is an entry too: live in the index, never converted here
    "collection-states-it": ("c/__collection.yaml", "id: x\ntitle: C\n"),
}


def _ledger_world(make_world, method: str, twin_id: str = "X", kb_yaml: str = _META_KB):
    """A KB of ``ok`` and ``twin_id``, ready for ``method``: their notes in the
    files for a move, in their ledgers for an inline."""
    world = make_world(
        {
            "ok.md": _text("task", Shape(_NOTE), "ok"),
            TWIN: _text("task", Shape(_NOTE), twin_id),
        },
        kb_yaml,
    )
    if method == "inline":
        code, data = _meta(world, "move")
        assert code == 0, data
    return world


def _put(root: Path, rel: str, data: str | bytes) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(data.encode() if isinstance(data, str) else data)


def _changed(before: dict[str, bytes], after: dict[str, bytes]) -> set[str]:
    return {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}


@pytest.mark.parametrize("method", ["move", "inline"])
@pytest.mark.parametrize("case", _HOLDS_X)
def test_no_ledger_is_written_that_a_skipped_files_id_shares(make_world, case, method):
    world = _ledger_world(make_world, method)
    root = world.kb_path("sw")
    _put(root, *_HOLDS_X[case])
    before = _snapshot(root)

    code, data = _meta(world, method)

    assert code == 3, data
    assert (TWIN, "shared_by_case") in _reasons(data), data
    if _HOLDS_X[case][0] == REL:
        assert (REL, "unreadable") in _reasons(data), data
    assert _changed(before, _snapshot(root)) == {"ok.md", ".kb/meta/ok.jsonl"}


@pytest.mark.control(
    reason="a file that parses keeps the id it states: ADR-0057 changes nothing here"
)
@pytest.mark.parametrize("method", ["move", "inline"])
def test_an_id_counts_when_the_frontmatter_parses_and_its_migration_raises(make_world, method):
    world = _ledger_world(
        make_world, method, kb_yaml=_META_KB.replace("task:", "task:\n    version: 2")
    )
    root = world.kb_path("sw")
    _put(root, REL, "---\ntype: task\nid: x\ntitle: T\n_schema_version: abc\n---\n")
    before = _snapshot(root)

    code, data = _meta(world, method)

    assert code == 3, data
    assert {(REL, "unreadable"), (TWIN, "shared_by_case")} <= _reasons(data), data
    assert _changed(before, _snapshot(root)) == {"ok.md", ".kb/meta/ok.jsonl"}


@pytest.mark.parametrize("method", ["move", "inline"])
def test_a_collection_that_derives_the_id_from_its_folder_counts(make_world, method):
    world = _ledger_world(make_world, method, "Collection-C")
    root = world.kb_path("sw")
    _put(root, "c/__collection.yaml", "title: C\n")  # parses, and states no id
    before = _snapshot(root)

    code, data = _meta(world, method)

    assert code == 3, data
    assert (TWIN, "shared_by_case") in _reasons(data), data
    assert _changed(before, _snapshot(root)) == {"ok.md", ".kb/meta/ok.jsonl"}


#: Ways YAML states an `id` that a scan for `id:` lines does not see. They are
#: samples of an open set: the rule must not know them (#2682).
_STATES_ID_ANOTHER_WAY = {
    "explicit-key": "? id\n: x\n",
    "escaped-key": '"i\\x64": x\n',
    "block-scalar-key": "? >-\n  id\n: x\n",
    "alias-key": "a: &k id\n*k : x\n",
}

#: A file whose id cannot be determined: it may be any entry's, by letter case.
#: Text that does not parse or decode never proves an id, however plainly an
#: `id:` line reads in it (ADR-0057, "The question decided": option (a)).
_NO_ID = {
    "plain-id": "---\nid: a\ntitle: [a\n---\n",
    "plain-id-below-a-key": "---\ntype: task\nid: x\ntitle: [a\n---\n",
    "plain-id-no-closing-fence": "---\ntype: task\nid: x\ntitle: T\n",
    "two-id-lines": "---\ntype: task\nid: other\nid: x\ntitle: T\n---\n",
    "plain-id-title-not-utf-8": b"---\ntype: task\nid: x\ntitle: caf\xe9\n---\n",
    "broken-below-nested-values": (
        "---\ntags:\n- a\nid: x  # note\nsub:\n  id: y\nsummary: >-\n  id: z\n# c\ntitle: [a\n---\n"
    ),
    "quoted-id": "---\nid: 'x'\ntitle: [a\n---\n",
    "escaped-id": '---\nid: "\\x78"\ntitle: [a\n---\n',
    # one line opens a quote that a later line closes: YAML reads `id: x`
    # (the read of c9cdbba7)
    "quotes-open-across-lines": (
        "---\ntype: task\nid: other\nt: \"a\nu: 'b\"\n? id\n: x\nz'\n---\n"
    ),
    # `id: other` is there to read, and is not the only id the text states
    **{
        f"plain-then-{form}": f"---\ntype: task\nid: other\n{text}title: [a\n---\n"
        for form, text in _STATES_ID_ANOTHER_WAY.items()
    },
    **{
        f"{form}-below-a-key": f"---\nid: other\ntype: task\n{text}title: [a\n---\n"
        for form, text in _STATES_ID_ANOTHER_WAY.items()
    },
    "plain-then-merge-key": "---\nid: other\nb: &b {id: x}\n<<: *b\ntitle: [a\n---\n",
    "plain-then-indented": "---\nid: other\ntype: task\n id: x\ntitle: [a\n---\n",
    # an `id:` line that is, or may be, the inside of another value
    "inside-a-string": '---\ntype: task\ntitle: "a\nid: other\nb"\ntags: [a\n---\n',
    "after-an-open-list": "---\ntype: task\ntitle: [a\nid: other\n---\n",
    "broken-yaml-list-id": "---\ntype: task\nid: [x]\ntitle: [a\n---\n",
    "id-does-not-parse": "---\ntype: task\nid: x: y\ntitle: T\n---\n",
    "title-gives-none": "---\ntype: task\ntitle: [a, b]\n---\n",
    "one-id-line-unreadable": '---\ntype: task\nid: other\nid: "x\ntitle: T\n---\n',
    "broken-yaml": "---\ntype: task\ntitle: [a\n---\n",
    "no-closing-fence": "---\ntype: task\ntitle: T\n",
    "id-is-a-list": "---\ntype: task\nid: [x]\ntitle: T\nstatus: weird\n---\n",
    "id-not-utf-8": b"---\ntype: task\nid: caf\xe9\ntitle: T\n---\n",
    "toml": '+++\nid = "x"\n+++\n',
}


#: The same for a collection: one that does not parse, or whose id is no scalar.
_NO_COLLECTION_ID = {
    **{form: f"{text}title: [a\n" for form, text in _STATES_ID_ANOTHER_WAY.items()},
    "plain-id": "id: x\ntitle: [a\n",
    "broken-no-id": "title: [a\n",
    "open-quote": 'id: "x\ntitle: C\n',
    "quoted-key": '"id": x\ntitle: [a\n',
    "flow-mapping": "{id: x, title: C\n",
    "not-utf-8": b"id: caf\xe9\ntitle: C\n",
    "a-list": "id: [x]\ntitle: C\n",
    "indented": "  id: x\n  title: [a\n",
    "multi-line-flow": "{title: [a,\n id: x}\n",
    "merge-key": "b: &b {id: x}\n<<: *b\ntitle: [a\n",
}


def _assert_no_ledger_written(world, method: str, unreadable: str) -> None:
    root = world.kb_path("sw")
    before = _snapshot(root)

    code, data = _meta(world, method)

    assert code == 1, data  # nothing converted, something reported
    assert _reasons(data) == {
        (unreadable, "unreadable"),
        ("ok.md", "undetermined_id"),
        (TWIN, "undetermined_id"),
    }, data
    named = [s["message"] for s in data["skipped"] if s["reason"] == "undetermined_id"]
    assert all(unreadable in message for message in named), named
    assert data["files"] == [] and data["entries"] == [], data
    assert _snapshot(root) == before


@pytest.mark.parametrize("method", ["move", "inline"])
@pytest.mark.parametrize("case", _NO_ID)
def test_no_ledger_is_written_while_a_skipped_files_id_cannot_be_determined(
    make_world, case, method
):
    world = _ledger_world(make_world, method)
    _put(world.kb_path("sw"), REL, _NO_ID[case])
    _assert_no_ledger_written(world, method, REL)


@pytest.mark.parametrize("method", ["move", "inline"])
@pytest.mark.parametrize("case", _NO_COLLECTION_ID)
def test_no_ledger_is_written_while_a_collections_id_cannot_be_read(make_world, case, method):
    world = _ledger_world(make_world, method)
    _put(world.kb_path("sw"), "c/__collection.yaml", _NO_COLLECTION_ID[case])
    _assert_no_ledger_written(world, method, "c/__collection.yaml")


@pytest.mark.parametrize("method", ["move", "inline"])
@pytest.mark.parametrize("rel", [REL, "c/__collection.yaml"])
def test_no_ledger_is_written_while_a_file_pyrite_may_not_open_is_there(
    make_world, tmp_path, rel, method
):
    """A second hard link: refused before a byte is read, so no id is known."""
    world = _ledger_world(make_world, method)
    outside = tmp_path / "outside"
    outside.write_text("id: x\n", encoding="utf-8")
    path = world.kb_path("sw") / rel
    path.parent.mkdir()
    path.hardlink_to(outside)
    _assert_no_ledger_written(world, method, rel)


@pytest.mark.parametrize("method", ["move", "inline"])
def test_no_ledger_is_written_while_a_folder_cannot_be_listed(make_world, monkeypatch, method):
    import os

    world = _ledger_world(make_world, method)
    locked = world.kb_path("sw") / "locked"
    locked.mkdir()
    scandir = os.scandir

    def refusing(path="."):  # the tests may run as root, whom chmod does not lock out
        if path == str(locked):  # the walk passes text; a file descriptor passes through
            raise PermissionError(13, "Permission denied", str(locked))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", refusing)
    _assert_no_ledger_written(world, method, "locked")


@pytest.mark.control(reason="a file with no frontmatter holds no id: it blocks no ledger")
@pytest.mark.parametrize("method", ["move", "inline"])
@pytest.mark.parametrize("text", ["Just prose.\n", b"caf\xe9\n"])
def test_a_file_with_no_frontmatter_is_reported_and_blocks_nothing(make_world, text, method):
    world = _ledger_world(make_world, method)
    root = world.kb_path("sw")
    _put(root, REL, text)
    before = _snapshot(root)

    code, data = _meta(world, method)

    assert code == 3 and _reasons(data) == {(REL, "unreadable")}, data
    assert _changed(before, _snapshot(root)) == {
        "ok.md",
        TWIN,
        ".kb/meta/ok.jsonl",
        ".kb/meta/X.jsonl",
    }


# -- the enumeration: every loader and every entry-file writer -----------------
#
# Each call site that loads an entry (the loader seam's callers) or writes an
# entry file (the byte writers), by "path::qualified function". A writer's
# value names the WRITE_METHODS rows that drive it; a reader's says why it may
# read. A new call site fails the test below until it is classified here, and
# a writer cannot be classified without a row in the matrix. A SKIPPER is a
# writer over the whole KB that skips and reports a file it cannot load rather
# than refusing the run; it names its SKIP_METHODS rows instead.

WRITER = "writer"
READER = "reader"
SAFE = "safe"
NOT_ENTRY = "not an entry file"  # writes kb.yaml, a README or an export, never an entry
SKIPPER = "writer that skips and reports"  # names SKIP_METHODS rows, not WRITE_METHODS

CALL_SITES: dict[str, tuple[str, object]] = {
    # writers: the strict load refuses before anything runs
    "pyrite/services/kb_service.py::KBService._update": (
        WRITER,
        [
            "rest_patch",
            "rest_put_echo",
            "mcp_update_echo",
            "cli_update",
            "apply_operations",
            "update_entry",
            "mcp_task_update",
            "cli_task_update_audited",
            "qa_fix_field",
        ],
    ),
    "pyrite/services/kb_service.py::KBService.delete_entry": (
        WRITER,
        ["cli_delete", "rest_delete", "mcp_delete"],
    ),
    # add_link's and add_links's source read: lets EntryLoadError through
    "pyrite/services/kb_service.py::_load_link_source": (
        WRITER,
        ["cli_link", "mcp_link", "bulk_link"],
    ),
    # claim_entry's strict load, ahead of the index row's compare-and-swap (also
    # the read `_undo_claim_swap` rebuilds the row from; it writes no file)
    "pyrite/services/kb_service.py::KBService._claim_file": (
        WRITER,
        ["cli_task_claim", "mcp_task_claim", "cli_task_start", "mcp_task_start"],
    ),
    "pyrite/services/task_service.py::TaskService.finish_task": (
        WRITER,
        ["cli_task_finish", "mcp_task_finish"],
    ),
    # task park / unpark load the file through KBRepository.load before any
    # write (#1688): the strict load refuses, nothing is written.
    "pyrite/services/task_service.py::TaskService._load_task_for_park": (
        WRITER,
        ["cli_task_park", "mcp_task_park", "cli_task_unpark", "mcp_task_unpark"],
    ),
    "pyrite/services/task_service.py::TaskService.update_task": (
        WRITER,
        ["cli_task_update_audited"],
    ),
    "pyrite/services/task_service.py::TaskService.checkpoint_task": (
        WRITER,
        ["mcp_task_checkpoint"],
    ),
    "pyrite/services/task_service.py::TaskService.reset_task": (WRITER, ["cli_task_reset"]),
    "pyrite/storage/repository.py::KBRepository.rename": (WRITER, ["cli_rename"]),
    "pyrite/services/qa_fix_service.py::QAFixService._fix_double_spelling": (
        WRITER,
        ["qa_fix_merge"],
    ),
    # `kb meta move` / `inline` publish only the entries `_scan` loaded strictly
    # (expect= the bytes it read); a file that did not load is in plan.skipped
    # as `unreadable`, never in plan.entries, and the run goes on (#2571)
    "pyrite/services/kb_meta_convert.py::execute": (
        SKIPPER,
        ["cli_meta_move", "cli_meta_inline"],
    ),
    # `links qualify` publishes only files its plan loaded strictly (expect= the
    # bytes it read); one that does not load is listed under `unreadable` (#2607)
    "pyrite/services/link_qualify_service.py::apply": (
        SAFE,
        "writes the plan's files alone, and plan leaves out a file that does not load "
        "(test_links_qualify.py::test_a_file_its_type_cannot_load_is_reported_and_never_written)",
    ),
    "pyrite/services/link_qualify_service.py::plan_qualify": (
        READER,
        "the plan: loads strictly; a file that does not load is reported, never planned",
    ),
    "pyrite/services/link_qualify_service.py::_holders": (
        READER,
        "which ids another KB's files hold; writes nothing",
    ),
    # the byte writers each writer above reaches
    "pyrite/storage/repository.py::KBRepository.delete": (WRITER, ["cli_delete"]),
    "pyrite/storage/repository.py::KBRepository._publish_rewrite": (
        SAFE,
        "rename's linking files: `_write_refusal` before and on every re-read "
        "(test_a_rename_never_rewrites_a_linking_file_its_type_cannot_load)",
    ),
    "pyrite/storage/repository.py::KBRepository._write_refusal": (
        SAFE,
        "the strict load rename's linking files are checked with",
    ),
    "pyrite/services/kb_service.py::KBService._templated_move": (
        SAFE,
        "runs after _update's strict load, on the fully loaded result "
        "(test_nothing_moves_in_a_templated_subdirectory)",
    ),
    "pyrite/storage/repository.py::KBRepository.save": (SAFE, "a create: the target is absent"),
    "pyrite/services/schema_service.py::SchemaService.migrate_entries": (
        SAFE,
        "an explicit repair command on raw values (ADR-0042 decisions 7, 8a point 4); it loads "
        "strictly (load_entry_from_bytes) before it writes, so a file that does not load is "
        "refused, and it runs no hook",
    ),
    "extensions/software-kb/src/pyrite_software_kb/cli.py::sw_migrate_standards": (
        SAFE,
        "loads each row's file strictly before the move or publish; a row can be older than the file "
        "(test_remaining_writers_write_through_apply.py::"
        "test_migrate_standards_never_writes_a_file_its_type_can_no_longer_load)",
    ),
    # the KBFiles writers: write_bytes, move, move_bytes and unlink on a KBFiles
    # object (ADR-0042 8a point 7). The first three are the classified byte
    # writers' own bodies: every other caller reaches them by name.
    "pyrite/storage/entry_writer.py::create_entry_text": (
        SAFE,
        "a classified byte writer: a create, the target is absent (expect=ABSENT)",
    ),
    "pyrite/storage/entry_writer.py::publish_entry_text": (
        SAFE,
        "a classified byte writer: writes only over the bytes the caller read (expect=), "
        "so its callers' strict load is what refuses",
    ),
    "pyrite/storage/entry_writer.py::move_entry_text": (
        SAFE,
        "a classified byte writer: moves only a source that still holds expect=",
    ),
    "pyrite/storage/entry_writer.py::remove_entry_files": (
        SAFE,
        "a classified byte writer: its callers (delete, rename) load strictly first; "
        "removes only names that still hold the judged state (unlink_unchanged)",
    ),
    "pyrite/services/id_pin_service.py::scan": (
        SAFE,
        "strict-loads each id-less file before listing it for a pin (ADR-0042 decision 8a); "
        "a file whose type refuses a field is skipped, never written",
    ),
    "pyrite/services/id_pin_service.py::_write_pin": (
        SAFE,
        "`pyrite ids pin`: reads the file's bytes and plans an `id:` line on them, not the "
        "loaded entry; writes only over those exact bytes (expect=planned_original), so a "
        "file that changed since the read is refused, and never loads or edits any other field",
    ),
    "pyrite/services/kb_service.py::KBService.reconcile_templated_subdirectories": (
        SAFE,
        "moves the file by name to the folder its loaded entry's template names, content "
        "untouched (nothing is rewritten, so nothing unloadable is changed); an entry that "
        "does not load is not in the plan",
    ),
    "pyrite/storage/document_manager.py::DocumentManager._remove_old_file": (
        SAFE,
        "runs only after _update's strict load, deleting the old path once the new file is "
        "written; a file that did not load never reaches a save",
    ),
    "pyrite/cli/__init__.py::generate_readme_cmd": (NOT_ENTRY, "writes the KB's README.md"),
    "pyrite/cli/agent_instructions.py::_install_pi_skill": (
        NOT_ENTRY,
        "writes the Pi skill's SKILL.md",
    ),
    "pyrite/services/kb_registry_service.py::_Created.write_new": (
        NOT_ENTRY,
        "creates a new KB's kb.yaml and _templates files for _apply_preset (expect=ABSENT)",
    ),
    "pyrite/services/kb_registry_service.py::_Created.undo": (
        NOT_ENTRY,
        "removes the kb.yaml and _templates files this registration created, only while "
        "their bytes are the ones written",
    ),
    "pyrite/services/schema_service.py::SchemaService._save_kb_yaml": (
        NOT_ENTRY,
        "rewrites kb.yaml",
    ),
    # readers: never write
    "pyrite/services/kb_service.py::KBService._entry_file": (
        READER,
        "the one partial read (load_for_read), test_refused_fields_stay_absent.py",
    ),
    "pyrite/services/kb_service.py::KBService.updatable_fields": (
        WRITER,
        ["mcp_update_echo"],  # split_echoed_update's strict load, ahead of the update's
    ),
    "pyrite/services/kb_service.py::KBService.load_entry_from_disk": (
        READER,
        "export and the daily note: propagates or counts",
    ),
    "pyrite/services/qa_fix_service.py::QAFixService._load": (READER, "no callers"),
    "pyrite/services/kb_meta_convert.py::_scan": (
        READER,
        "kb meta move/inline's plan: loads strictly; a file that does not load is reported "
        "as `unreadable` and left out of the plan, so execute never writes it "
        "(test_a_kb_wide_conversion_skips_and_reports_the_file_and_converts_the_rest)",
    ),
    # after an update's publish, the file as it is under the index lock (#2074,
    # fix round 2); it writes no file, and a file it cannot load leaves the
    # published row stored
    "pyrite/services/kb_service.py::KBService._index_published_row": (
        READER,
        "indexes the file as it is now",
    ),
    "pyrite/services/qa_service.py::QAService._check_file_values": (
        READER,
        "qa validation reports the file",
    ),
    "pyrite/services/file_search.py::search_kb_files": (READER, "search skips the file"),
    "pyrite/services/task_service.py::TaskService._claim_loaded_entry": (
        READER,
        "task list --dispatchable leaves an unloadable file out as `unreadable` "
        "and reads a park the index has not caught up with, writes nothing (#1686, #1743)",
    ),
    "pyrite/cli/export_commands.py::_load_entry_with_reason": (
        READER,
        "export: left out with the loader's reason (#1325)",
    ),
    "pyrite/cli/export_commands.py::export_collection": (READER, "export"),
    "pyrite/server/endpoints/daily.py::_load_existing_daily_note": (
        READER,
        "propagates ENTRY_UNREADABLE",
    ),
    "pyrite/storage/index.py::IndexManager.plan_reconcile": (READER, "lists it as malformed"),
    "pyrite/storage/repository.py::KBRepository.unloadable_bytes": (
        READER,
        "`pyrite ids unreadable` and index health: names why a file does not load, writes nothing "
        "(test_ids_unreadable.py::test_it_needs_no_index_and_writes_nothing)",
    ),
    "pyrite/storage/repository.py::KBRepository.list_entries": (READER, "skips it"),
    "pyrite/storage/repository.py::KBRepository.search_files": (READER, "skips it"),
    "pyrite/storage/repository.py::KBRepository.load": (READER, "the strict seam itself"),
    "pyrite/storage/repository.py::KBRepository.load_entry_from_bytes": (READER, "the seam"),
    "pyrite/storage/repository.py::KBRepository.load_entry_from_file": (READER, "the seam"),
    "pyrite/storage/repository.py::KBRepository.load_for_read": (READER, "the partial read"),
    "pyrite/storage/repository.py::MultiKBRepository.load": (READER, "delegates to load"),
}

_LOADERS = {
    "load_entry_from_bytes",
    "load_entry_from_file",
    "_load_entry",
    "load_entry_from_disk",
    "load_for_read",
}
_BYTE_WRITERS = {"publish_entry_text", "create_entry_text", "move_entry_text"}
# What KBFiles itself offers to write, move or delete a file by name.
_KBFILES_WRITERS = {"write_bytes", "move", "move_bytes", "unlink", "unlink_unchanged"}


def _is_repository(node: ast.expr) -> bool:
    """``repo.load``, ``target_repo.load``, ``KBRepository(c).load``: a load
    by id, as against ``json.load`` or an entry point's ``load``."""
    if isinstance(node, ast.Name):
        return "repo" in node.id.lower()
    if isinstance(node, ast.Call):
        func = node.func
        return (func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")) == (
            "KBRepository"
        )
    return False


def _is_kbfiles(node: ast.expr, files_names: set[str]) -> bool:
    """``KBFiles(root).unlink``, ``files.move``, ``inside.write_bytes`` and
    ``self._files.unlink``: a write, move or delete through a ``KBFiles``.

    The receiver is recognised by its spelling, as ``_is_repository`` does: a
    ``KBFiles(...)`` call, a name or attribute containing ``files``, or a name
    this module assigns from a ``KBFiles(...)`` call (``files_names``). It
    cannot see a ``KBFiles`` passed in under another name, returned from a
    call, or kept in a container, and it never sees ``Path.write_bytes``,
    ``Path.unlink`` or ``shutil.move``: those do not go through the root
    checks, so a writer of an entry file that uses them is reviewed, not
    scanned (the non-entry ones are index_backup, worktree_service,
    github_auth and the export's own ``kb.yaml`` copy).
    """
    if isinstance(node, ast.Name):
        return "files" in node.id.lower() or node.id in files_names
    if isinstance(node, ast.Attribute):
        return "files" in node.attr.lower()
    if isinstance(node, ast.Call):
        func = node.func
        return (func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")) == "KBFiles"
    return False


def _kbfiles_names(tree: ast.AST) -> set[str]:
    """Names this module assigns from a ``KBFiles(...)`` call."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and _is_kbfiles(node.value, set()):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return names


def _call_sites(sources: list[Path] | None = None) -> set[str]:
    if sources is None:
        sources = sorted((REPO / "pyrite").rglob("*.py")) + sorted(
            REPO.glob("extensions/*/src/**/*.py")
        )
    found: set[str] = set()
    for src in sources:
        rel = src.relative_to(REPO).as_posix() if src.is_relative_to(REPO) else src.name
        tree = ast.parse(src.read_text(encoding="utf-8"))
        files_names = _kbfiles_names(tree)

        def visit(
            node: ast.AST, scope: list[str], rel: str = rel, files_names: set[str] = files_names
        ) -> None:
            for child in ast.iter_child_nodes(node):
                inner = scope
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    inner = [*scope, child.name]
                if isinstance(child, ast.Call):
                    func = child.func
                    name = (
                        func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
                    )
                    if (
                        name in _LOADERS
                        or name in _BYTE_WRITERS
                        or (
                            name == "load"
                            and isinstance(func, ast.Attribute)
                            and _is_repository(func.value)
                        )
                        or (
                            name in _KBFILES_WRITERS
                            and isinstance(func, ast.Attribute)
                            and _is_kbfiles(func.value, files_names)
                        )
                    ):
                        found.add(f"{rel}::{'.'.join(scope)}")
                visit(child, inner)

        visit(tree, [])
    return found


def test_every_loader_and_writer_call_site_is_classified():
    found = _call_sites()
    unclassified = sorted(found - set(CALL_SITES))
    assert not unclassified, (
        "a new call site loads an entry or writes an entry file; classify it in "
        f"CALL_SITES (a writer names its WRITE_METHODS rows): {unclassified}"
    )
    gone = sorted(set(CALL_SITES) - found)
    assert not gone, f"classified call sites that no longer exist: {gone}"
    for site, (kind, detail) in CALL_SITES.items():
        if kind == WRITER:
            assert detail and set(detail) <= set(WRITE_METHODS), (site, detail)
        if kind == SKIPPER:
            assert detail and set(detail) <= set(SKIP_METHODS), (site, detail)
        if kind in (SAFE, NOT_ENTRY):
            assert isinstance(detail, str) and detail, f"{site} needs the reason it is {kind}"


def test_a_new_kbfiles_writer_is_found_by_the_call_site_scan(tmp_path):
    """The scan sees `write_bytes`, `move`, `unlink` and `unlink_unchanged` on a
    KBFiles, in each shape the code uses, and nothing that is not one."""
    src = tmp_path / "scratch_writer.py"
    src.write_text(
        "import shutil\n"
        "from pathlib import Path\n"
        "from pyrite.utils.kb_files import KBFiles\n"
        "def chained(root, p):\n    KBFiles(root).unlink(p)\n"
        "def variable(root, a, b):\n    box = KBFiles(root)\n    box.move(a, b)\n"
        "def named(files, p, data):\n    files.write_bytes(p, data)\n"
        "class C:\n    def attr(self, p):\n        self._files.unlink(p)\n"
        "    def moved_bytes(self, root, a, b):\n        KBFiles(root).move_bytes(a, b, b, b)\n"
        "    def judged(self, root, expected):\n"
        "        KBFiles(root).unlink_unchanged(expected)\n"
        "def not_one(p, a, b):\n    shutil.move(a, b)\n    Path(p).unlink()\n    p.write_bytes(b'')\n"
    )
    assert _call_sites([src]) == {
        "scratch_writer.py::chained",
        "scratch_writer.py::variable",
        "scratch_writer.py::named",
        "scratch_writer.py::C.attr",
        "scratch_writer.py::C.moved_bytes",
        "scratch_writer.py::C.judged",
    }


# -- where this meets sticky entry paths (#1355; ADR-0038 I6) --------------------
#
# A file's name is a location, so a rename rewrites the id in place and a
# create whose default path is held by a *different* id takes a fresh filename.
# Neither may reach a file its type cannot load: the rename no longer loads the
# model, and `_free_default_path` asks who holds a path with the same loader.


def _default_path(world, entry_type: str) -> str:
    """The KB-relative path a create of id ``x`` gets in an empty KB, asked of
    the service itself so the test does not restate the placement rule."""
    svc = _svc(world)
    created = svc.create_entry("sw", "x", "Probe", entry_type, body="b")
    rel = created.file_path.relative_to(world.kb_path("sw")).as_posix()
    created.file_path.unlink()
    return rel


@pytest.mark.control(
    reason="dev already refuses a create onto an existing path; this keeps the refusal across the #1355 free-path rule"
)
@pytest.mark.parametrize("entry_type", ["task", "backlog_item"])
def test_a_create_is_refused_when_an_unloadable_file_holds_its_own_id_at_the_default_path(
    make_world, entry_type
):
    # The unloadable file *is* entry `x`: the create is a write to it. Refused,
    # the file as it was, and no `x-2.md` beside it.
    world = make_world({})
    rel = _default_path(world, entry_type)
    path = world.kb_path("sw") / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_text(entry_type, SHAPES["metadata-whole"][entry_type]), encoding="utf-8")
    before = _snapshot(world.kb_path("sw"))

    outcome = _service(lambda: _svc(world).create_entry("sw", "x", "New", entry_type, body="n"))

    assert not outcome.ok, outcome
    assert _snapshot(world.kb_path("sw")) == before


@pytest.mark.control(
    reason="dev already takes a fresh filename; this pins that the unloadable file is left alone"
)
@pytest.mark.parametrize("entry_type", ["task", "backlog_item"])
def test_a_create_beside_an_unloadable_file_of_another_id_leaves_that_file_alone(
    make_world, entry_type
):
    # `x.md` holds `other`, which its type cannot load. The id is read without
    # the full loader (ADR-0038 decision 1), so `x` is free: the create takes
    # `x-2.md` (#1355) and the unloadable file keeps its bytes.
    world = make_world({})
    rel = _default_path(world, entry_type)
    path = world.kb_path("sw") / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        _text(entry_type, SHAPES["metadata-whole"][entry_type], "other"), encoding="utf-8"
    )
    before = path.read_bytes()

    created = _svc(world).create_entry("sw", "x", "New", entry_type, body="n")

    assert created.file_path.name == "x-2.md"
    assert path.read_bytes() == before


@pytest.mark.control(reason="a loadable holder of another id still frees the path: <id>-2.md")
def test_a_create_still_takes_a_fresh_filename_beside_a_loadable_holder_of_another_id(make_world):
    world = make_world({})
    rel = _default_path(world, "task")
    path = world.kb_path("sw") / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_text("task", Shape(), "other"), encoding="utf-8")
    before = path.read_bytes()

    created = _svc(world).create_entry("sw", "x", "New", "task", body="n")

    assert created.file_path.name == path.with_name("x-2.md").name
    assert path.read_bytes() == before


@pytest.mark.parametrize("entry_type", ["task", "backlog_item"])
def test_a_dry_run_rename_of_an_unloadable_entry_is_refused_like_the_real_one(
    make_world, entry_type
):
    # The rename rewrites the id in place and loads no model; the strict load
    # sits before the dry-run return, or the plan promises what the run refuses.
    spec = SHAPES["metadata-whole"][entry_type]
    world = make_world({REL: _text(entry_type, spec)})
    before = _snapshot(world.kb_path("sw"))

    outcome = _cli(world, "rename", "x", "x2", "-k", "sw", "--dry-run", "--format", "json")

    assert not outcome.ok and outcome.code == "ENTRY_UNREADABLE", outcome
    assert _snapshot(world.kb_path("sw")) == before


def test_an_entry_renamed_in_place_and_then_made_unloadable_cannot_be_renamed_again(make_world):
    # a.md holds b after rename(a, b) (the file keeps its name). A hand edit
    # then breaks b: the second rename must find the file by id, load it
    # strictly, and refuse, leaving the bytes.
    world = make_world({"a.md": _text("task", Shape(), "a")})
    root = world.kb_path("sw")
    assert _cli(world, "rename", "a", "b", "-k", "sw", "--format", "json").ok
    held = root / "a.md"
    assert "id: b" in held.read_text(encoding="utf-8")
    held.write_text(held.read_text(encoding="utf-8").replace("status: open", "metadata: abc"))
    before = _snapshot(root)

    outcome = _cli(world, "rename", "b", "c", "-k", "sw", "--format", "json")

    assert not outcome.ok and outcome.code == "ENTRY_UNREADABLE", outcome
    assert _snapshot(root) == before


# -- a delete removes every file that holds the id (round 4, B1) --------------------
#
# `KBService.delete_entry` loads one file; `KBRepository.delete` then removes
# every file that holds the id. The files it did not load must be judged too.


@pytest.mark.parametrize("surface", ["cli_delete", "rest_delete", "mcp_delete"])
@pytest.mark.parametrize("bad", ["x.md", "sub/x.md"], ids=["bad-first", "bad-second"])
@pytest.mark.parametrize("entry_type", ["task", "backlog_item"])
def test_a_delete_never_removes_an_unloadable_file_that_shares_the_id(
    make_world, spies, surface, bad, entry_type
):
    good = "sub/x.md" if bad == "x.md" else "x.md"
    world = make_world(
        {
            good: _text(entry_type, Shape()),
            bad: _text(entry_type, SHAPES["metadata-whole"][entry_type]),
        }
    )
    root = world.kb_path("sw")
    before = _snapshot(root)
    spies.clear()

    outcome = WRITE_METHODS[surface](world)

    assert not outcome.ok, outcome
    assert outcome.code == "ENTRY_UNREADABLE", outcome
    assert bad in outcome.message.replace("\n", " "), outcome.message
    assert _snapshot(root) == before
    assert [c for c in spies if c[0] == "after_delete"] == []


@pytest.mark.control(reason="two loadable holders of one id are still both removed")
def test_a_delete_still_removes_every_loadable_holder_of_the_id(make_world):
    world = make_world({"x.md": _text("task", Shape()), "sub/x.md": _text("task", Shape())})

    assert w_cli_delete(world).ok
    assert not list(world.kb_path("sw").rglob("x.md"))
