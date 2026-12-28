"""The software KB vocabulary accepts protocol components (#669)."""

import json
from contextlib import closing

from pyrite.utils.frontmatter import load_frontmatter
from tests._world import build_world


def test_create_protocol_component(tmp_path):
    kb = tmp_path / "software"
    with closing(build_world(tmp_path, rest=False)) as world:
        init = world.cli("init", "-t", "software", "--path", str(kb))
        assert init.exit_code == 0, init.output

        create = ("create", "-k", "software", "-t", "component", "--title")
        refused = world.cli(*create, "Unknown kind", "-f", "kind=bogus")
        assert refused.exit_code == 1, refused.output
        assert json.loads(refused.stdout)["error_code"] == "SCHEMA_VIOLATION"
        assert not list(kb.rglob("*.md"))

        created = world.cli(*create, "Plugin protocol", "-f", "kind=protocol")
        assert created.exit_code == 0, created.output
        (entry,) = kb.rglob("*.md")
        parsed = load_frontmatter(entry.read_text(encoding="utf-8"))
        assert parsed is not None
        assert parsed[0]["kind"] == "protocol"
