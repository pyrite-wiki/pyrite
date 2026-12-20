"""Asset embeds are checked against the KB's files, outside the entry graph."""

import os
import sqlite3
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from pyrite.services.access_policy import UNSCOPED
from pyrite.services.qa_service import QAService
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.utils import kb_files

LINK_RULES = {"asset_outside_kb", "missing_asset", "broken_link"}


@pytest.fixture
def kb(kb_configs, pyrite_config, pyrite_db, index_mgr):
    config = kb_configs["research_kb"]
    return config.path, config.name, index_mgr, QAService(pyrite_config, pyrite_db)


def write_note(path, body):
    path.write_text(
        f"---\nid: {path.stem}\ntitle: Note\ntype: note\n---\n{body}\n", encoding="utf-8"
    )


def test_asset_embeds_do_not_create_entry_links(kb, pyrite_db):
    root, name, index, qa = kb
    assets = root / "assets"
    assets.mkdir()
    (assets / "diagram.png").touch()
    write_note(assets / "local.md", "![[diagram.png]] ![[some-entry#heading]]")
    write_note(root / "some-entry.md", "# heading")
    write_note(
        root / "actors/source.md",
        "![[assets/diagram.png|200]] ![[missing.png]] ![[some-entry]] [[missing-entry]] "
        "`![[example.png]]`\n```\n![[sample.pdf]]\n```",
    )
    index.index_all()

    rows = pyrite_db.execute_sql("SELECT source_id, target_id, relation, note FROM link")
    assert sorted((r["source_id"], r["target_id"], r["relation"], r["note"]) for r in rows) == [
        ("local", "some-entry", "transclusion", "#heading"),
        ("source", "missing-entry", "wikilink", ""),
        ("source", "some-entry", "transclusion", ""),
    ]
    assert index.check_health(name)["broken_links"] == 1
    for result in (
        qa.validate_kb(name, readable_kbs=UNSCOPED),
        qa.validate_entry("source", name, readable_kbs=UNSCOPED),
    ):
        links = [i for i in result["issues"] if i["rule"] in LINK_RULES]
        broken, missing = sorted(links, key=lambda i: i["rule"])
        assert broken["rule"] == "broken_link" and "missing-entry" in broken["message"]
        assert missing["rule"] == "missing_asset"
        assert missing["severity"] == "warning"
        assert "actors/missing.png, missing.png" in missing["message"]


def test_first_open_marks_old_asset_links_for_one_plain_sync(kb_configs, pyrite_config):
    config = kb_configs["research_kb"]
    name = config.name
    path = pyrite_config.settings.index_path
    write_note(config.path / "source.md", "![[diagram.png]] ![[other]]")
    write_note(config.path / "other.md", "Other")
    with PyriteDB(path) as db:
        IndexManager(db, pyrite_config).index_all()

    # Recreate the v31 link without changing the file, its hash or its stat.
    with sqlite3.connect(path) as conn:
        conn.execute("DELETE FROM schema_version WHERE version > 31")
        conn.execute(
            "INSERT INTO link (source_id, source_kb, target_id, target_kb,"
            " relation, inverse_relation)"
            " VALUES ('source', ?, 'diagram.png', ?, 'transclusion', '')",
            (name, name),
        )
    conn.close()

    with PyriteDB(path) as db:
        index = IndexManager(db, pyrite_config)
        assert [e["id"] for e in index.check_health(name)["stale_entries"]] == ["source"]
        result = index.sync_incremental(name)
        assert (result["added"], result["updated"], result["removed"]) == (0, 0, 0)
        rows = db.execute_sql("SELECT target_id FROM link WHERE source_id = 'source'")
        assert [row["target_id"] for row in rows] == ["other"]

    with PyriteDB(path) as db:
        assert IndexManager(db, pyrite_config).check_health(name)["stale_entries"] == []


@pytest.mark.parametrize("target", ["../outside.png", "/outside.png", "C:/outside.png"])
def test_unsafe_asset_paths(kb, target):
    root, name, index, qa = kb
    write_note(root / "actors/source.md", f"![[{target}]]")
    index.index_all()
    issues = qa.validate_kb(name, readable_kbs=UNSCOPED)["issues"]
    assert [(i["rule"], i["severity"]) for i in issues if i["rule"] in LINK_RULES] == [
        ("asset_outside_kb", "warning")
    ]


@pytest.mark.skipif(os.name == "nt", reason="symlinks are not reliable on Windows")
def test_asset_symlink_cannot_leave_kb(kb):
    root, name, index, qa = kb
    (root / "inside.png").symlink_to("actors/real.png")
    (root / "actors/real.png").touch()
    (root / "images").symlink_to(root.parent, target_is_directory=True)
    write_note(root / "source.md", "![[inside.png]] ![[images/outside.png]]")
    index.index_all()
    for exists in (False, True):
        if exists:
            (root.parent / "outside.png").touch()
        issues = qa.validate_entry("source", name, readable_kbs=UNSCOPED)["issues"]
        assert [i["rule"] for i in issues if i["rule"] in LINK_RULES] == ["asset_outside_kb"]


def test_kb_prefix_is_part_of_the_local_asset_name(kb):
    root, name, index, qa = kb
    (root / "diagram.png").touch()
    write_note(root / "source.md", "![[otherkb:diagram.png]]")
    index.index_all()

    assert index.check_health(name)["broken_links"] == 0
    issues = qa.validate_kb(name, readable_kbs=UNSCOPED)["issues"]
    assert [(i["rule"], i["message"]) for i in issues if i["rule"] in LINK_RULES] == [
        ("missing_asset", "Asset not found. Searched otherkb:diagram.png")
    ]


def test_asset_check_warns_when_entry_path_uses_another_root(tmp_path):
    files = kb_files.KBFiles(tmp_path.resolve())
    entry = SimpleNamespace(id="source", body="![[diagram.png]]")
    issues = []
    QAService._check_asset_embeds(issues, "test", entry, Path("source.md"), files)
    assert [(i["rule"], i["severity"], i["message"]) for i in issues] == [
        ("missing_asset", "warning", "Cannot check asset: diagram.png")
    ]


def test_missing_asset_with_path_and_markdown_transclusion(kb):
    root, name, index, qa = kb
    write_note(root / "source.md", "![[assets/manual.pdf#page=3]] ![[missing.md]]")
    index.index_all()
    issues = qa.validate_entry("source", name, readable_kbs=UNSCOPED)["issues"]
    links = {i["rule"]: i["message"] for i in issues if i["rule"] in LINK_RULES}
    assert "missing.md" in links["broken_link"]
    assert "assets/manual.pdf" in links["missing_asset"]
    (root / "assets").mkdir()
    (root / "assets/manual.pdf").touch()
    issues = qa.validate_entry("source", name, readable_kbs=UNSCOPED)["issues"]
    assert [i["rule"] for i in issues if i["rule"] in LINK_RULES] == ["broken_link"]


@pytest.mark.parametrize("component", ["images", "images/photo.png"])
def test_asset_path_fallback_rejects_reparse_points(tmp_path, monkeypatch, component):
    monkeypatch.setattr(kb_files, "_HAS_DIR_FD", False)
    monkeypatch.setattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400, raising=False)
    root = tmp_path.resolve()
    (root / "images").mkdir()
    asset = Path("images/photo.png")
    (root / asset).touch()
    files = kb_files.KBFiles(root)
    assert files.asset_exists(asset)
    assert not files.asset_exists(Path("images/missing.png"))
    lstat = os.lstat

    def reparse_lstat(path, **kwargs):
        info = lstat(path, **kwargs)
        if Path(path) == root / component:
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
        return info

    monkeypatch.setattr(os, "lstat", reparse_lstat)
    with pytest.raises(kb_files.KBFileOutsideRootError):
        files.asset_exists(asset)


@pytest.mark.skipif(os.name == "nt", reason="requires directory symlinks")
@pytest.mark.parametrize("swap_after", ["images", "images/photo.png"])
def test_asset_path_fallback_rechecks_after_swap(tmp_path, monkeypatch, swap_after):
    monkeypatch.setattr(kb_files, "_HAS_DIR_FD", False)
    root = tmp_path.resolve() / "kb"
    images = root / "images"
    images.mkdir(parents=True)
    (images / "photo.png").touch()
    (tmp_path / "photo.png").touch()
    files = kb_files.KBFiles(root)
    assert files.asset_exists(Path("images/photo.png"))
    lstat = os.lstat
    swapped = False

    def swap_lstat(path, **kwargs):
        nonlocal swapped
        info = lstat(path, **kwargs)
        if not swapped and Path(path) == root / swap_after:
            swapped = True
            images.rename(root / "old")
            images.symlink_to(tmp_path, target_is_directory=True)
        return info

    monkeypatch.setattr(os, "lstat", swap_lstat)
    with pytest.raises(kb_files.KBFileOutsideRootError):
        files.asset_exists(Path("images/photo.png"))
    assert swapped
