"""`sw migrate-standards` without `--apply` is a dry run, not a migration (#2750)."""

from __future__ import annotations

from pyrite.config import KBConfig
from tests._world import build_world


def test_migrate_standards_without_apply_leaves_files_untouched(tmp_path):
    world = build_world(
        tmp_path,
        kbs=[KBConfig(name="s", path=tmp_path / "s", kb_type="software")],
        rest=False,
    )
    try:
        path = world.add_entry(
            "s",
            "---\nid: std-one\ntype: standard\ntitle: One\ncategory: coding\nenforced: false\n"
            "---\n\nBody.\n",
            filename="standards/one.md",
        )
        before = path.read_bytes()

        result = world.cli("sw", "migrate-standards", "-k", "s")

        assert result.exit_code == 0, result.output
        assert "Dry run" in result.output
        assert path.read_bytes() == before
        assert not (tmp_path / "s" / "conventions").exists()
    finally:
        world.close()
