"""A create omits optional fields the caller did not set (#2378).

Tests:
- `pyrite init --template research` + `pyrite create -k k --type person --title "Bob"`
  writes no `role` or `affiliations` line.
- `pyrite create -k k --type organization --title "Org"` writes no `org_type`,
  `jurisdiction`, or `founded` line.
- `pyrite create -k k --type person --title "Ada" -f role=Mathematician` still
  writes `role: Mathematician`.
- `pyrite create --template` still lists optional fields.
- Every core type and every in-tree plugin type created with only a title
  matches `to_frontmatter()`'s keys.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

import pyrite.models  # noqa: F401
from pyrite.cli import app as cli_app
from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.models.core_types import ENTRY_TYPE_REGISTRY
from pyrite.models.factory import build_entry
from pyrite.plugins import get_registry
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB
from pyrite.utils.frontmatter import load_frontmatter

NEEDS: dict[str, dict[str, str]] = {
    "event": {"date": "2026-01-01"},
    "daily": {"date": "2026-01-01"},
}


@pytest.fixture
def research_kb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    home.mkdir()
    for var in ("HOME", "PYRITE_CONFIG_DIR", "PYRITE_DATA_DIR"):
        monkeypatch.setenv(var, str(home))
    runner = CliRunner()
    kb_path = tmp_path / "research_kb"
    res = runner.invoke(cli_app, ["init", "--template", "research", "-p", str(kb_path), "-n", "k"])
    assert res.exit_code == 0, res.output
    return kb_path, runner


def _frontmatter(path: Path) -> dict:
    parsed = load_frontmatter(path.read_text(encoding="utf-8"))
    assert parsed is not None
    return dict(parsed[0])


def test_research_person_and_org_omit_unset_optional_fields(research_kb):
    kb_path, runner = research_kb

    res = runner.invoke(cli_app, ["create", "-k", "k", "--type", "person", "--title", "Bob"])
    assert res.exit_code == 0, res.output
    bob = _frontmatter(kb_path / "people" / "bob.md")
    assert "role" not in bob
    assert "affiliations" not in bob

    res = runner.invoke(cli_app, ["create", "-k", "k", "--type", "organization", "--title", "Org"])
    assert res.exit_code == 0, res.output
    org = _frontmatter(kb_path / "organizations" / "org.md")
    assert "org_type" not in org
    assert "jurisdiction" not in org
    assert "founded" not in org


def test_person_explicit_role_is_written(research_kb):
    kb_path, runner = research_kb
    res = runner.invoke(
        cli_app,
        [
            "create",
            "-k",
            "k",
            "--type",
            "person",
            "--title",
            "Ada",
            "-f",
            "role=Mathematician",
        ],
    )
    assert res.exit_code == 0, res.output
    ada = _frontmatter(kb_path / "people" / "ada.md")
    assert ada["role"] == "Mathematician"
    assert "affiliations" not in ada


def test_create_template_still_lists_optional_fields(research_kb):
    _kb_path, runner = research_kb
    res = runner.invoke(cli_app, ["create", "-k", "k", "--type", "person", "--template"])
    assert res.exit_code == 0, res.output
    assert "role:" in res.output
    assert "affiliations:" in res.output


def _all_registered_types() -> list[str]:
    get_registry()
    return sorted(ENTRY_TYPE_REGISTRY)


@pytest.mark.parametrize("entry_type", _all_registered_types())
def test_every_registered_type_title_only_create_matches_to_frontmatter_keys(
    tmp_path: Path, entry_type: str
):
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    (kb_dir / "kb.yaml").write_text("name: k\nkb_type: generic\n", encoding="utf-8")
    cfg = PyriteConfig(
        knowledge_bases=[KBConfig(name="k", kb_type="generic", path=kb_dir)],
        settings=Settings(index_path=tmp_path / "index.db", auto_embed=False),
    )
    needs = NEEDS.get(entry_type, {})
    db = PyriteDB(cfg.settings.index_path)
    try:
        db.insert_new_kb("k", "generic", str(kb_dir), "")
        svc = KBService(cfg, db)
        written = svc.create("k", {"entry_type": entry_type, "title": "Probe", **needs})
    finally:
        db.close()

    got = _frontmatter(written.entry.file_path)
    expected = build_entry(
        entry_type, entry_id=written.entry.id, title="Probe", **needs
    ).to_frontmatter()
    assert set(got.keys()) == set(expected.keys()), (
        f"{entry_type}: file keys {sorted(got.keys())} != to_frontmatter keys {sorted(expected.keys())}"
    )
