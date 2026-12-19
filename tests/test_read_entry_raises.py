"""One raising read of an entry: ``KBService.read_entry`` (#2403 core, goal state 2).

The service hands a surface an entry or raises ``EntryNotFoundError``
(``ENTRY_NOT_FOUND``); it never hands it ``None`` to turn into a refusal of
its own. ``get_entry`` is its ``None``-returning wrapper, for internal
callers that only ask "is it there".

CLI ``get``, MCP ``kb_get`` and ``kb_read_body`` call ``read_entry`` and
answer, for an id that is not there, exactly what they answered before:
the literals below were recorded from ``dev`` before the change. Changing
the entry code's spelling is #610's, not this file's.
"""

from __future__ import annotations

import json

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.exceptions import AmbiguousEntryError, EntryNotFoundError, KBUnreadableError
from pyrite.models import NoteEntry
from pyrite.services.access_policy import UNSCOPED
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository
from tests.characterization.world import READABLE, build_world
from tests.test_kb_walk_cli import _run, cli_files, cli_world  # noqa: F401 (fixtures)


@pytest.fixture
def svc(tmp_path):
    kbs = []
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        kbs.append(KBConfig(name=name, path=tmp_path / name, kb_type="generic"))
    config = PyriteConfig(knowledge_bases=kbs, settings=Settings(index_path=tmp_path / "i.db"))
    db = PyriteDB(config.settings.index_path)
    KBRepository(kbs[0]).save(NoteEntry(id="only-one", title="Only one", body="b"))
    for kb in kbs:
        KBRepository(kb).save(NoteEntry(id="both", title="Both", body="b"))
        IndexManager(db, config).sync_kb(kb)
    try:
        yield KBService(config, db)
    finally:
        db.close()


class TestReadEntry:
    def test_an_entry_that_is_there_is_returned(self, svc):
        assert svc.read_entry("only-one", "one", readable_kbs=UNSCOPED)["id"] == "only-one"
        assert svc.read_entry("only-one", readable_kbs=UNSCOPED)["kb_name"] == "one"

    @pytest.mark.parametrize("kb", ["one", None], ids=["named", "unnamed"])
    def test_an_absent_id_raises_entry_not_found(self, svc, kb):
        with pytest.raises(EntryNotFoundError) as e:
            svc.read_entry("no-such-entry", kb, readable_kbs=UNSCOPED)
        assert e.value.error_code == "ENTRY_NOT_FOUND"
        assert str(e.value) == "Entry 'no-such-entry' not found"

    def test_an_entry_outside_the_readable_set_is_not_found(self, svc):
        with pytest.raises(EntryNotFoundError):
            svc.read_entry("only-one", "one", readable_kbs={"two"})
        with pytest.raises(EntryNotFoundError):
            svc.read_entry("only-one", readable_kbs={"two"})

    def test_an_ambiguous_id_passes_through(self, svc):
        with pytest.raises(AmbiguousEntryError):
            svc.read_entry("both", readable_kbs=UNSCOPED)

    def test_an_unreadable_kb_passes_through(self, svc, monkeypatch):
        """A KB whose files cannot be read is never "not found" (#1542):
        read_entry, and get_entry with it, let the refusal through."""
        from pyrite.utils.kb_files import KBFilesUnreadableError

        def refuse(*_a, **_kw):
            raise KBFilesUnreadableError()

        monkeypatch.setattr(KBService, "_read_entry", refuse)
        with pytest.raises(KBUnreadableError):
            svc.read_entry("only-one", "one", readable_kbs=UNSCOPED)
        with pytest.raises(KBUnreadableError):
            svc.get_entry("only-one", "one", readable_kbs=UNSCOPED)

    def test_get_entry_is_its_none_returning_wrapper(self, svc, monkeypatch):
        calls = []
        real = KBService.read_entry

        def spy(self, *a, **kw):
            calls.append((a, kw))
            return real(self, *a, **kw)

        monkeypatch.setattr(KBService, "read_entry", spy)
        assert svc.get_entry("no-such-entry", "one", readable_kbs=UNSCOPED) is None
        assert svc.get_entry("only-one", "one", readable_kbs=UNSCOPED)["id"] == "only-one"
        assert len(calls) == 2


# ---------------------------------------------------------------------------
# The surfaces call it, and answer what they answered before
# ---------------------------------------------------------------------------

#: CLI `pyrite get` for an absent id, recorded on dev before #2403.
CLI_ABSENT_JSON = {
    "error": "Entry 'no-such-entry' not found",
    "error_code": "NOT_FOUND",
    "retryable": False,
}
CLI_ABSENT_RICH = "ERROR [NOT_FOUND]: Entry 'no-such-entry' not found\n"
#: MCP `kb_get` and `kb_read_body` for an absent id, recorded on dev before #2403.
MCP_ABSENT = {
    "error": "Entry 'no-such-entry' not found",
    "error_code": "ENTRY_NOT_FOUND",
    "legacy_error_code": "NOT_FOUND",
    "retryable": False,
    "suggestion": "Use kb_list_entries or kb_search to find entries",
}


@pytest.fixture
def read_entry_calls(monkeypatch):
    calls: list[str] = []
    real = KBService.read_entry

    def spy(self, entry_id, *a, **kw):
        calls.append(entry_id)
        return real(self, entry_id, *a, **kw)

    monkeypatch.setattr(KBService, "read_entry", spy)
    return calls


@pytest.mark.parametrize("kb_args", [["-k", "demo"], []], ids=["named", "unnamed"])
def test_cli_get_reads_through_read_entry_and_answers_as_before(
    cli_world,  # noqa: F811 (the fixture imported above)
    read_entry_calls,
    kb_args,
):
    result = _run("pyrite", ["get", "no-such-entry", *kb_args, "--format", "json"])
    assert result.exit_code == 1, result.output
    assert json.loads(result.output) == CLI_ABSENT_JSON
    assert "no-such-entry" in read_entry_calls
    rich = _run("pyrite", ["get", "no-such-entry", *kb_args, "--format", "rich"])
    assert (rich.exit_code, rich.output) == (1, CLI_ABSENT_RICH)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = build_world(tmp_path_factory, label="read-entry")
    try:
        yield w
    finally:
        w.close()


@pytest.mark.parametrize("tool", ["kb_get", "kb_read_body"])
@pytest.mark.parametrize("kb", [READABLE, None], ids=["named", "unnamed"])
@pytest.mark.parametrize("scoped", [False, True], ids=["unscoped", "scoped"])
def test_mcp_reads_through_read_entry_and_answers_as_before(
    world, read_entry_calls, tool, kb, scoped
):
    args = {"entry_id": "no-such-entry", **({"kb_name": kb} if kb else {})}
    scope = {READABLE} if scoped else None
    out = world.dispatch_tool(
        tool, args, client_id=f"read-entry-{tool}", readable_kbs=scope, writable_kbs=scope
    )
    assert out == MCP_ABSENT
    assert "no-such-entry" in read_entry_calls
