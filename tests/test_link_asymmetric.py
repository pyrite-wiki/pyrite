"""Tests for pyrite links asymmetric command."""

import json
from click import unstyle
import pytest
from typer.testing import CliRunner

from pyrite.cli import app
from pyrite.cli.link_commands import _find_asymmetric_links
from pyrite.config import KBConfig, KBType
from pyrite.services.kb_service import KBService
from tests._world import build_world

runner = CliRunner()


@pytest.fixture
def asym_env(tmp_path):
    """Two KBs with asymmetric cross-KB links."""
    kb_a_path = tmp_path / "kb-a"
    kb_a_path.mkdir()
    kb_b_path = tmp_path / "kb-b"
    kb_b_path.mkdir()

    kb_a = KBConfig(name="kb-a", path=kb_a_path, kb_type=KBType.GENERIC)
    kb_b = KBConfig(name="kb-b", path=kb_b_path, kb_type=KBType.GENERIC)

    world = build_world(tmp_path / "world", kbs=[kb_a, kb_b], rest=False)
    config = world.config
    db = world.db
    svc = KBService(config, db)

    # Create entries in both KBs
    svc.create_entry(
        "kb-a",
        "trust-a",
        "Trust in Organizations",
        body="Trust enables coordination.",
        entry_type="concept",
        tags=["trust"],
    )
    svc.create_entry(
        "kb-b",
        "trust-b",
        "Building Trust in Teams",
        body="Trust and psychological safety in teams.",
        entry_type="concept",
        tags=["trust"],
    )

    svc.create_entry(
        "kb-a",
        "feedback-a",
        "Feedback Loops",
        body="Feedback loops in systems.",
        entry_type="concept",
        tags=["systems"],
    )
    svc.create_entry(
        "kb-b",
        "feedback-b",
        "System Dynamics",
        body="System dynamics and feedback.",
        entry_type="concept",
        tags=["systems"],
    )

    # Bidirectional link (should NOT appear as asymmetric)
    svc.add_link("trust-a", "kb-a", "trust-b", target_kb="kb-b", relation="related_to")
    svc.add_link("trust-b", "kb-b", "trust-a", target_kb="kb-a", relation="related_to")

    # One-directional link A→B only (SHOULD appear as asymmetric)
    svc.add_link("feedback-a", "kb-a", "feedback-b", target_kb="kb-b", relation="related_to")

    # Intra-KB links exercise the single-KB mode: one missing backlink and
    # one pair that is already bidirectional.
    svc.create_entry(
        "kb-a",
        "hub",
        "Hub",
        body="Links to a spoke.",
        entry_type="concept",
        tags=["links"],
    )
    svc.create_entry(
        "kb-a",
        "spoke",
        "Spoke",
        body="No backlink.",
        entry_type="concept",
        tags=["links"],
    )
    svc.create_entry(
        "kb-a",
        "pair-a",
        "Pair A",
        body="Bidirectional pair.",
        entry_type="concept",
        tags=["links"],
    )
    svc.create_entry(
        "kb-a",
        "pair-b",
        "Pair B",
        body="Bidirectional pair.",
        entry_type="concept",
        tags=["links"],
    )
    svc.add_link("hub", "kb-a", "spoke", target_kb="kb-a", relation="wikilink")
    svc.add_link("pair-a", "kb-a", "pair-b", target_kb="kb-a", relation="wikilink")
    svc.add_link("pair-b", "kb-a", "pair-a", target_kb="kb-a", relation="wikilink")

    try:
        with world.pointed():
            yield {"config": config, "db": db, "svc": svc}
    finally:
        world.close()


class TestFindAsymmetricLinks:
    def test_finds_one_directional_links(self, asym_env):
        results = _find_asymmetric_links(
            kb_a="kb-a",
            kb_b="kb-b",
            config=asym_env["config"],
            db=asym_env["db"],
        )
        # feedback-a → feedback-b exists, but feedback-b → feedback-a does not
        pairs = [(r["source_id"], r["target_id"]) for r in results]
        assert ("feedback-a", "feedback-b") in pairs

    def test_excludes_bidirectional_links(self, asym_env):
        results = _find_asymmetric_links(
            kb_a="kb-a",
            kb_b="kb-b",
            config=asym_env["config"],
            db=asym_env["db"],
        )
        pairs = [(r["source_id"], r["target_id"]) for r in results]
        # trust-a ↔ trust-b is bidirectional, should NOT appear
        assert ("trust-a", "trust-b") not in pairs
        assert ("trust-b", "trust-a") not in pairs

    def test_results_have_required_fields(self, asym_env):
        results = _find_asymmetric_links(
            kb_a="kb-a",
            kb_b="kb-b",
            config=asym_env["config"],
            db=asym_env["db"],
        )
        if results:
            r = results[0]
            assert "source_id" in r
            assert "source_kb" in r
            assert "target_id" in r
            assert "target_kb" in r
            assert "direction" in r
            assert "relation" in r

    def test_empty_when_all_bidirectional(self, asym_env):
        """If we only look at trust entries (both bidirectional), no asymmetries."""
        # This test verifies the general behavior — all asymmetric results
        # should only come from one-directional links
        results = _find_asymmetric_links(
            kb_a="kb-a",
            kb_b="kb-b",
            config=asym_env["config"],
            db=asym_env["db"],
        )
        for r in results:
            assert r["source_id"] != "trust-a" or r["target_id"] != "trust-b"

    def test_same_kb_reports_each_missing_backlink_once(self, asym_env):
        results = _find_asymmetric_links(
            kb_a="kb-a",
            kb_b="kb-a",
            config=asym_env["config"],
            db=asym_env["db"],
        )

        assert [
            (r["source_id"], r["target_id"], r["direction"], r["relation"]) for r in results
        ] == [("hub", "spoke", "kb-a → kb-a", "wikilink")]


class TestAsymmetricCLI:
    def _invoke(self, _asym_env, _monkeypatch, args):
        return runner.invoke(app, ["links", "asymmetric", *args, "--format", "json"])

    def test_cli_json_output(self, asym_env, monkeypatch):
        result = self._invoke(asym_env, monkeypatch, ["--kb-a", "kb-a", "--kb-b", "kb-b"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "asymmetric_links" in data
        assert data["kb_a"] == "kb-a"
        assert data["kb_b"] == "kb-b"

    def test_single_kb_and_same_kb_pair_return_the_same_json(self, asym_env, monkeypatch):
        single = self._invoke(asym_env, monkeypatch, ["-k", "kb-a"])
        assert single.exit_code == 0, single.output
        single_data = json.loads(single.output)

        pair = self._invoke(asym_env, monkeypatch, ["--kb-a", "kb-a", "--kb-b", "kb-a"])
        assert pair.exit_code == 0, pair.output
        pair_data = json.loads(pair.output)

        assert single_data == pair_data
        assert single_data["kb_a"] == single_data["kb_b"] == "kb-a"
        assert single_data["count"] == 1
        assert len(single_data["asymmetric_links"]) == 1
        assert single_data["asymmetric_links"][0]["source_id"] == "hub"
        assert single_data["asymmetric_links"][0]["target_id"] == "spoke"

    @pytest.mark.parametrize(
        "args",
        [
            [],
            ["-k", "kb-a", "--kb-a", "kb-a"],
            ["-k", "kb-a", "--kb-b", "kb-a"],
            ["-k", "kb-a", "--kb-a", "kb-a", "--kb-b", "kb-a"],
            ["--kb-a", "kb-a"],
            ["--kb-b", "kb-a"],
        ],
    )
    def test_cli_rejects_conflicting_or_incomplete_kb_options(self, asym_env, monkeypatch, args):
        result = self._invoke(asym_env, monkeypatch, args)

        assert result.exit_code != 0
        message = result.output.strip()
        assert "Use" in message
        assert "-k/--kb" in message
        assert "--kb-a" in message and "--kb-b" in message
        assert "\n" not in message

    def test_help_shows_single_kb_example(self):
        result = runner.invoke(app, ["links", "asymmetric", "--help"])

        assert result.exit_code == 0
        help_text = unstyle(result.output)
        assert "-k" in help_text
        assert "--kb linkkb" in help_text
