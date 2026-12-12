"""The link writers append one item through ``apply()`` (#955, B6 P4).

ADR-0042 decision 12: one write path. Until P4, ``KBService.add_link`` and
``add_links`` loaded the source, appended a ``Link`` to the model and saved
the whole model (``DocumentManager.save_entry`` → ``Entry.save``): every
other key was re-emitted from the model's reading, so a hand-written
comment, a legacy link item's ``since: 2020`` and the file's own spellings
were lost on the first ``pyrite link``. Now each new link is one
``Append("links", item)`` through ``KBService.apply_operations``: the file's
other bytes are untouched, the item is checked as a link, and the write is
compare-and-replace under the momentary lock like any update.

The surfaces: ``KBService.add_link`` and ``add_links``, the CLI's ``link``
and ``links bulk-create``, MCP ``kb_link``. The oracle is bytes outside the
appended item's span (``file_operations_oracle``).
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from pyrite.cli import app as cli_app
from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.exceptions import ValidationError
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB
from pyrite.storage.file_operations import Append, FrontmatterSpan, Set
from pyrite.storage.index import IndexManager
from pyrite.utils.frontmatter import Frontmatter, split_frontmatter
from pyrite.utils.yaml import load_yaml
from tests.file_operations_oracle import op_spans, outside_identical

KB = "ops"
ID = "ops-entry"
TARGET = "ops-target"

LEGACY_ITEM = (
    "- to: foo          # legacy spelling, hand written\r\n  type: related\r\n  since: 2020\r\n"
)

NOTE = (
    "---\n"
    "# kept by hand\n"
    f"id: {ID}\n"
    "title: Ops   # keep\n"
    "type: note\n"
    "tags: [alpha, beta]  # trailing\n"
    "links:\n"
    "- to: foo          # legacy spelling, hand written\n"
    "  type: related\n"
    "  since: 2020\n"
    "extra: 1\n"
    "---\n"
    "\n"
    "Text.\n"
)

TARGET_NOTE = f"---\nid: {TARGET}\ntitle: Target\ntype: note\n---\n\nTarget.\n"


def _build(tmp_path: Path, text: str = NOTE, *, crlf: bool = True):
    kb_path = tmp_path / "kb"
    (kb_path / "notes").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=kb_path, check=True, capture_output=True, timeout=30)
    path = kb_path / "notes" / f"{ID}.md"
    path.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    (kb_path / "notes" / f"{TARGET}.md").write_text(TARGET_NOTE, encoding="utf-8")
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name=KB, path=kb_path, kb_type="generic")],
        settings=Settings(index_path=tmp_path / "index.db", auto_embed=False),
    )
    db = PyriteDB(config.settings.index_path)
    try:
        IndexManager(db, config).index_all()
    finally:
        db.close()
    return config, path


def _text(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def _span(text: str) -> FrontmatterSpan:
    split = split_frontmatter(text)
    assert isinstance(split, Frontmatter), split
    return FrontmatterSpan(split.yaml_start, split.close_start, split.close_end)


def _links_of(text: str) -> list[dict[str, Any]]:
    split = split_frontmatter(text)
    assert isinstance(split, Frontmatter), split
    return list(load_yaml(split.text)["links"])


def assert_only_changed(before: str, after: str, ops: list[Any]) -> None:
    span = _span(before)
    spans: list[tuple[int, int]] = []
    for op in ops:
        spans += op_spans(before, span, op)
    assert outside_identical(before, after, spans), f"--- before\n{before!r}\n--- after\n{after!r}"
    if "\r\n" in before:
        assert after.count("\r\n") == after.count("\n"), "a bare LF was written into a CRLF file"


def _with_service(config: PyriteConfig, fn: Callable[[KBService], Any]) -> Any:
    db = PyriteDB(config.settings.index_path)
    try:
        return fn(KBService(config, db))
    finally:
        db.close()


# --------------------------------------------------------------------------
# The surfaces: each adds one ``related_to`` link from ``ID`` to ``TARGET``
# with a note, and raises on a refusal
# --------------------------------------------------------------------------

#: The item as `add_link` has always written it: `kb:` is the target KB even
#: when it is the source's own (the spelling is unchanged by P4).
NEW_ITEM = {"target": TARGET, "relation": "related_to", "note": "why", "kb": KB}


def _service(config):
    return _with_service(config, lambda svc: svc.add_link(ID, KB, TARGET, "related_to", note="why"))


def _bulk(config):
    spec = {"source": ID, "target": TARGET, "relation": "related_to", "note": "why"}
    results = _with_service(config, lambda svc: svc.add_links(KB, [spec]))
    if results[0]["status"] != "created":
        raise ValidationError(str(results))
    return results


def _cli(config):
    args = ["link", ID, TARGET, "-k", KB, "--note", "why", "--format", "json"]
    with (
        patch("pyrite.cli.load_config", return_value=config),
        patch("pyrite.cli.context.load_config", return_value=config),
    ):
        result = CliRunner().invoke(cli_app, args)
    if result.exit_code != 0:
        raise ValidationError(result.output)
    return result.output


def _cli_bulk(config):
    specs = config.knowledge_bases[0].path.parent / "links.yaml"
    specs.write_text(
        f"- source: {ID}\n  target: {TARGET}\n  relation: related_to\n  note: why\n",
        encoding="utf-8",
    )
    args = ["links", "bulk-create", str(specs), "-k", KB, "--format", "json"]
    with (
        patch("pyrite.cli.load_config", return_value=config),
        patch("pyrite.cli.context.load_config", return_value=config),
    ):
        result = CliRunner().invoke(cli_app, args)
    if result.exit_code != 0:
        raise ValidationError(result.output)
    return result.output


def _mcp(config):
    from pyrite.server.mcp_server import PyriteMCPServer

    args = {
        "source_id": ID,
        "source_kb": KB,
        "target_id": TARGET,
        "relation": "related_to",
        "note": "why",
    }
    server = PyriteMCPServer(config, tier="write")
    try:
        result = server._dispatch_tool("kb_link", args)
    finally:
        server.close()
    if result.get("error") or result.get("isError"):
        raise ValidationError(str(result))
    return result


SURFACES = {
    "service": _service,
    "service.bulk": _bulk,
    "cli.link": _cli,
    "cli.links.bulk-create": _cli_bulk,
    "mcp.kb_link": _mcp,
}


@pytest.mark.parametrize("surface", sorted(SURFACES))
def test_a_link_is_one_appended_item_and_the_rest_keeps_its_bytes(tmp_path: Path, surface: str):
    config, path = _build(tmp_path)
    before = _text(path)

    SURFACES[surface](config)

    after = _text(path)
    assert LEGACY_ITEM in after, after
    assert "tags: [alpha, beta]  # trailing" in after, after
    assert _links_of(after)[-1] == NEW_ITEM, after
    assert_only_changed(before, after, [Append("links", NEW_ITEM), Set("updated_at", "x")])


@pytest.mark.control(
    reason="the model's save re-indexed the source too; the control pins that the operation write still indexes the appended link"
)
@pytest.mark.parametrize("surface", sorted(SURFACES))
def test_the_link_is_indexed_as_an_outgoing_link(tmp_path: Path, surface: str):
    config, _path = _build(tmp_path)

    SURFACES[surface](config)

    db = PyriteDB(config.settings.index_path)
    try:
        targets = {(l["id"], l["relation"]) for l in db.get_outlinks(ID, KB, readable_kbs=None)}
    finally:
        db.close()
    assert (TARGET, "related_to") in targets, targets


def test_add_links_appends_each_new_item_to_its_source_once(tmp_path: Path):
    """Two new links on one source are two ``Append`` operations in one write;
    a link the file already records (under ``_norm_relation``, the legacy
    ``related`` is ``related_to``) is skipped and writes nothing."""
    config, path = _build(tmp_path)
    before = _text(path)
    specs = [
        {"source": ID, "target": TARGET},
        {"source": ID, "target": "foo"},  # already there, as `to: foo` / `type: related`
        {"source": ID, "target": "later", "relation": "cites", "note": "n"},
    ]

    results = _with_service(config, lambda svc: svc.add_links(KB, specs))

    assert [r["status"] for r in results] == ["created", "skipped", "created"], results
    after = _text(path)
    assert LEGACY_ITEM in after, after
    first = {"target": TARGET, "relation": "related_to", "kb": KB}
    second = {"target": "later", "relation": "cites", "note": "n", "kb": KB}
    assert _links_of(after)[1:] == [first, second], after
    assert_only_changed(
        before, after, [Append("links", first), Append("links", second), Set("updated_at", "x")]
    )


@pytest.mark.control(
    reason="a three-key file has nothing the model's re-emit could lose, so the bytes were right before; the control pins that Append creates the links: key"
)
def test_a_link_on_a_file_without_a_links_key_adds_one(tmp_path: Path):
    config, path = _build(tmp_path, TARGET_NOTE.replace(TARGET, ID), crlf=False)
    before = _text(path)

    _service(config)

    after = _text(path)
    assert _links_of(after) == [NEW_ITEM], after
    assert_only_changed(before, after, [Append("links", NEW_ITEM)])


@pytest.mark.control(
    reason="the model's save already wrote nothing for a duplicate (add_link returned before it); the control pins the no-op while the write changes"
)
def test_a_duplicate_link_writes_nothing(tmp_path: Path):
    config, path = _build(tmp_path)
    before = path.read_bytes()

    result = _with_service(config, lambda svc: svc.add_link(ID, KB, "foo", "related_to"))

    assert result == {"resolved": False, "created": False, "relation": "related"}, result
    assert path.read_bytes() == before


@pytest.mark.control(
    reason="touch_updated_at never invented the key and Entry.save re-emitted it only where the file had it; the control pins decision 7's bookkeeping while the stamp moves to the update's own rule"
)
def test_a_link_stamps_updated_at_only_where_the_file_carries_it(tmp_path: Path):
    config, path = _build(tmp_path)
    _service(config)
    assert "updated_at" not in _text(path)

    stamped = NOTE.replace("extra: 1\n", "extra: 1\nupdated_at: '2020-01-01T00:00:00Z'\n")
    config, path = _build(tmp_path / "stamped", stamped)
    _service(config)
    after = _text(path)
    assert "updated_at: '2020-01-01T00:00:00Z'" not in after, after
    assert "\r\nupdated_at: '20" in after and "T" in after.split("updated_at: '")[1][:20], after


@pytest.mark.control(
    reason="the stack already sends a link through the one update, whose stamp keeps the spelling since #971 fix round 1; the control pins #990's check on this path"
)
def test_a_links_stamp_keeps_the_files_own_spelling(tmp_path: Path):
    """#990: `add_link` goes through the one update, so its `updated_at`
    stamp keeps the file's spelling (a bare `T…Z` stays `T…Z`, #971 fix
    round 1), where the model's save wrote the house form over it."""
    stamped = NOTE.replace("extra: 1\n", "extra: 1\nupdated_at: 2020-01-01T00:00:00Z\n")
    config, path = _build(tmp_path, stamped, crlf=False)

    _service(config)

    line = next(l for l in _text(path).splitlines() if l.startswith("updated_at:"))
    assert re.fullmatch(r"updated_at: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", line), line
    assert line != "updated_at: 2020-01-01T00:00:00Z", "the stamp did not move"


def test_a_link_refused_by_the_file_writes_nothing_and_names_the_reason(tmp_path: Path):
    """A file whose frontmatter ``apply()`` cannot model (#760 (b)) refuses
    the link with the reason; the model's save used to rewrite it. (A
    duplicate key never loads, so the tagged key is the shape that reaches
    the write.)"""
    broken = NOTE.replace("extra: 1\n", "extra: 1\n!!str flag: 1\n")
    config, path = _build(tmp_path, broken)
    before = path.read_bytes()

    with pytest.raises(ValidationError, match="tagged key"):
        _service(config)

    assert path.read_bytes() == before


# --------------------------------------------------------------------------
# #975 cold read (2026-10-19): the writer, the duplicate check and the reader
# agree on where the file spells `links`; a refused write names its reason
# --------------------------------------------------------------------------

#: `links` spelled under `metadata:` and nowhere else: ADR-0051 makes it a
#: spelling of `links`; the model and the index read it there (#1025), so
#: the writer appends there.
NESTED_NOTE = (
    "---\n"
    f"id: {ID}\n"
    "title: Ops\n"
    "type: note\n"
    "metadata:\n"
    "  links:\n"
    "  - target: foo\n"
    "    relation: related_to\n"
    "extra: 1\n"
    "---\n"
    "\n"
    "Text.\n"
)


def _spellings_of_links() -> list[tuple[str, ...]]:
    from pyrite.models.core_types import get_entry_class
    from pyrite.schema.field_aliases import spellings_of

    return spellings_of(get_entry_class("note"), "note", "links")


def _create_with_link(config: PyriteConfig, new_id: str) -> None:
    args = [
        "create",
        "-k",
        KB,
        "--type",
        "note",
        "--title",
        "Made",
        "-f",
        f"id={new_id}",
        "--link",
        TARGET,
        "--format",
        "json",
    ]
    with (
        patch("pyrite.cli.load_config", return_value=config),
        patch("pyrite.cli.context.load_config", return_value=config),
    ):
        result = CliRunner().invoke(cli_app, args)
    if result.exit_code != 0:
        raise ValidationError(result.output)


def _outlinks(config: PyriteConfig, source: str) -> set[tuple[str, str]]:
    db = PyriteDB(config.settings.index_path)
    try:
        return {(l["id"], l["relation"]) for l in db.get_outlinks(source, KB, readable_kbs=None)}
    finally:
        db.close()


def _link_once(svc: KBService, entry_point: str, source: str) -> Any:
    if entry_point == "add_links":
        return svc.add_links(KB, [{"source": source, "target": TARGET}])
    return svc.add_link(source, KB, TARGET, "related_to")


@pytest.mark.parametrize("entry_point", ["add_link", "add_links", "create --link"])
@pytest.mark.parametrize(
    "spelling",
    [
        pytest.param(
            s,
            id=".".join(s),
            marks=pytest.mark.control(
                reason="the top-level spelling is where the writer always appended and the "
                "reader always read; pinned so the grid states the property for every "
                "spelling `spellings_of` gives, and the nested one is the evidence"
            ),
        )
        if s[0] != "metadata"
        else pytest.param(s, id=".".join(s))
        for s in _spellings_of_links()
    ],
)
def test_the_writer_the_dedupe_and_the_reader_agree_on_where_links_is_spelled(
    tmp_path: Path, spelling: tuple[str, ...], entry_point: str
):
    """The property (ADR-0051: `metadata.links` is a spelling of `links`): a
    link is appended where the file spells `links`, which is where the reader
    indexes it and the duplicate check sees it. At either spelling, the item
    lands on that list and nowhere else, is an outgoing link in the index,
    and a repeat is a no-op. Until #1025 the model and the index read the top
    level alone, so the writer refused the nested spelling (an item written
    there was indexed by nothing and every retry appended another copy, the
    #975 cold read's reproduction); the reader reads it now, and the refusal
    is gone."""
    nested = spelling[0] == "metadata"
    if entry_point == "create --link":
        if nested:
            pytest.skip("a create writes a new file, which spells links at the top level (n/a)")
        config, _path = _build(tmp_path, crlf=False)
        source = "made-1"
        _create_with_link(config, source)
        path = config.knowledge_bases[0].path / "notes" / f"{source}.md"
    else:
        config, path = _build(tmp_path, NESTED_NOTE if nested else NOTE, crlf=False)
        source = ID
        _with_service(config, lambda svc: _link_once(svc, entry_point, source))

    split = split_frontmatter(path.read_text(encoding="utf-8"))
    assert isinstance(split, Frontmatter), split
    fm = load_yaml(split.text)
    holder = (fm.get("metadata") or {}) if nested else fm
    other = fm if nested else (fm.get("metadata") or {})
    assert any(item.get("target") == TARGET for item in holder["links"]), fm
    assert "links" not in other, f"a second spelling of links was added: {fm}"
    assert (TARGET, "related_to") in _outlinks(config, source)

    before = path.read_bytes()
    repeat = _with_service(config, lambda svc: _link_once(svc, entry_point, source))
    if entry_point == "add_links":
        assert repeat[0]["status"] == "skipped", repeat
    else:
        assert repeat["created"] is False, repeat
    assert path.read_bytes() == before, "a duplicate wrote"


def test_a_write_the_filesystem_refuses_names_its_reason_without_the_path(tmp_path: Path):
    """The review's Unsure item: a hard-linked file and an unusable lock
    directory are the two faults a caller can act on, so their public
    message names the reason; the path stays in the log (ADR-0037 §3)."""
    import os
    import shutil

    from pyrite.exceptions import StorageError, public_text

    from pyrite.exceptions import EntryNotFoundError

    config, path = _build(tmp_path)
    os.link(path, tmp_path / "twin.md")
    # A file with two names is not the KB's: a by-id write never matches it
    # (maintainer decision 2026-11-10), and the answer names no path.
    with pytest.raises(EntryNotFoundError) as info:
        _service(config)
    assert str(tmp_path) not in public_text(info.value)

    config, path = _build(tmp_path / "lockdir")
    shutil.rmtree(config.knowledge_bases[0].path / ".git")
    (config.knowledge_bases[0].path / ".git").write_text(
        "gitdir: /nowhere/secret-dir\n", encoding="utf-8"
    )
    with pytest.raises(StorageError) as info:
        _service(config)
    shown = public_text(info.value)
    assert "lock directory" in shown and "secret-dir" not in shown, shown


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("code", ["STORAGE_ERROR", "EXAMPLE_STORAGE_CODE"])
def test_add_links_storage_failure_carries_the_error_code(tmp_path: Path, dry_run: bool, code: str):
    """A source that cannot be read for storage reasons fails its own spec
    with the exception's ``error_code`` (#2315), the way the neighbouring
    ``EntryLoadError`` record already does; the rest of the batch goes on.
    The record takes a subclass's own code, and the message stays the safe
    public one, never ``str(e)``."""
    from pyrite.exceptions import StorageError
    from pyrite.services import kb_service

    class _CodedStorageError(StorageError):
        error_code = code

    config, _path = _build(tmp_path)
    original = kb_service._load_link_source

    def refuse_first(repo: Any, source_id: str) -> Any:
        if source_id == ID:
            raise _CodedStorageError("disk said no at /secret/path")
        return original(repo, source_id)

    specs = [
        {"source": ID, "target": TARGET},
        {"source": TARGET, "target": ID},
    ]
    with patch.object(kb_service, "_load_link_source", refuse_first):
        results = _with_service(config, lambda svc: svc.add_links(KB, specs, dry_run=dry_run))

    assert results[0]["status"] == "failed", results
    assert results[0]["error_code"] == code, results
    assert "/secret/path" not in results[0]["error"], results
    assert results[1] == {"status": "created"}, results
