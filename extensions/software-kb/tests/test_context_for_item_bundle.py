"""Real-wiring tests for sw context-for-item and sw pull-next bundles (#1863).

Covers:
(a) Component ADRs reached via one hop carry `"via": <component id>`, across both
    link directions (component -> ADR forward, ADR -> component backlink) and
    both item -> component relations (`related_to`, `affects`), on CLI and MCP.
(b) Direct ADR links keep no `"via"` key and are not duplicated when also reached
    through a component.
(c) Exactly one hop: an ADR linked only to a component's dependency is absent.
(d) Readable-set enforcement: a component (or ADR) in an unreadable KB contributes
    nothing.
(e) `sw pull-next` `context_preview.adr_count` matches `len(context["adrs"])`.
(f) Work logs return structured `decisions`, `rejected`, `open_questions`, and
    `date` fields whole on both CLI and MCP.
(g) Entries whose body exceeds the preview length carry ADR-0034 markers
    `body_truncated: true` and `body_length`; short entries carry neither.
(h) CLI `--format rich` renders `via: <component>` and labelled work-log lines.
"""

from __future__ import annotations

import json

import pytest

from pyrite.config import KBConfig
from pyrite.services.kb_service import KBService
from tests._world import build_world


def _make_software_world(tmp_path, kbs: list[KBConfig]):
    world = build_world(tmp_path, kbs=kbs, rest=False)
    return world


def _seed_base(svc: KBService, kb: str = "proj") -> None:
    svc.create_entry(
        kb,
        "signer",
        "Signer core",
        "component",
        "Core signing module.",
        kind="module",
        path="src/signer.py",
    )
    svc.create_entry(
        kb,
        "adr-0001",
        "Use ordered secret keys",
        "adr",
        "Short ADR body.",
        status="accepted",
    )
    svc.create_entry(
        kb,
        "fix-signer-rotation",
        "Fix signer rotation",
        "backlog_item",
        "Rotate signing keys cleanly.",
        kind="improvement",
        status="accepted",
        priority="high",
        effort="S",
    )


def _call_context(world, item_id: str, kb_name: str, surface: str, *, readable_kbs=None) -> dict:
    if surface == "cli":
        res = world.cli("sw", "context-for-item", item_id, "-k", kb_name, "--format", "json")
        assert res.exit_code == 0, res.output
        return json.loads(res.output)
    server = world.mcp(tier="read")
    try:
        return server._dispatch_tool(
            "sw_context_for_item",
            {"item_id": item_id, "kb_name": kb_name},
            readable_kbs=readable_kbs,
        )
    finally:
        server.close()


def _call_pull_next(world, kb_name: str, surface: str, *, readable_kbs=None) -> dict:
    if surface == "cli":
        res = world.cli("sw", "pull-next", "-k", kb_name, "--format", "json")
        assert res.exit_code == 0, res.output
        return json.loads(res.output)
    server = world.mcp(tier="read")
    try:
        return server._dispatch_tool(
            "sw_pull_next",
            {"kb_name": kb_name},
            readable_kbs=readable_kbs,
        )
    finally:
        server.close()


@pytest.mark.parametrize("surface", ["cli", "mcp"])
@pytest.mark.parametrize("item_relation", ["related_to", "affects"])
@pytest.mark.parametrize("adr_direction", ["forward", "backlink"])
def test_component_adr_included_with_via_and_counted_by_pull_next(
    tmp_path, surface, item_relation, adr_direction
):
    """#1863 (a) & (e): component ADRs appear in context-for-item with via=<component>
    and are counted by pull-next adr_count across both link directions and surfaces."""
    world = _make_software_world(
        tmp_path, [KBConfig(name="proj", path=tmp_path / "kb", kb_type="software")]
    )
    try:
        with world.pointed():
            svc = KBService(world.config, world.db)
            _seed_base(svc)
            svc.add_link("fix-signer-rotation", "proj", "signer", item_relation)
            if adr_direction == "forward":
                svc.add_link("signer", "proj", "adr-0001", "implements")
            else:
                svc.add_link("adr-0001", "proj", "signer", "related_to")

            bundle = _call_context(world, "fix-signer-rotation", "proj", surface)
            assert [c["id"] for c in bundle["components"]] == ["signer"]
            assert len(bundle["adrs"]) == 1
            adr = bundle["adrs"][0]
            assert adr["id"] == "adr-0001"
            assert adr["via"] == "signer"

            pulled = _call_pull_next(world, "proj", surface)
            assert pulled["recommendation"]["id"] == "fix-signer-rotation"
            assert pulled["context_preview"]["adr_count"] == 1
            assert pulled["context_preview"]["component_count"] == 1
    finally:
        world.close()


@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_direct_adr_has_no_via_and_is_not_duplicated_via_component(tmp_path, surface):
    """#1863 (b): direct ADR links keep no via key and are not duplicated when also
    linked through a component."""
    world = _make_software_world(
        tmp_path, [KBConfig(name="proj", path=tmp_path / "kb", kb_type="software")]
    )
    try:
        with world.pointed():
            svc = KBService(world.config, world.db)
            _seed_base(svc)
            svc.create_entry(
                "proj",
                "adr-0002",
                "Component-only ADR",
                "adr",
                "Only reached through signer.",
                status="accepted",
            )
            svc.add_link("fix-signer-rotation", "proj", "adr-0001", "tracks")
            svc.add_link("fix-signer-rotation", "proj", "signer", "related_to")
            svc.add_link("signer", "proj", "adr-0001", "implements")
            svc.add_link("signer", "proj", "adr-0002", "implements")

            bundle = _call_context(world, "fix-signer-rotation", "proj", surface)
            adrs_by_id = {a["id"]: a for a in bundle["adrs"]}
            assert len(bundle["adrs"]) == 2
            assert set(adrs_by_id) == {"adr-0001", "adr-0002"}
            assert "via" not in adrs_by_id["adr-0001"]
            assert adrs_by_id["adr-0002"]["via"] == "signer"

            pulled = _call_pull_next(world, "proj", surface)
            assert pulled["context_preview"]["adr_count"] == 2
    finally:
        world.close()


@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_second_hop_stops_at_one_component_hop(tmp_path, surface):
    """#1863 (c): an ADR linked only to a component's dependency is absent."""
    world = _make_software_world(
        tmp_path, [KBConfig(name="proj", path=tmp_path / "kb", kb_type="software")]
    )
    try:
        with world.pointed():
            svc = KBService(world.config, world.db)
            _seed_base(svc)
            svc.create_entry(
                "proj",
                "crypto-dep",
                "Crypto helper",
                "component",
                "Upstream dependency.",
                kind="module",
                path="src/crypto.py",
            )
            svc.create_entry(
                "proj",
                "adr-0002",
                "Two-hop ADR",
                "adr",
                "Should not leak across two component hops.",
                status="accepted",
            )
            svc.add_link("fix-signer-rotation", "proj", "signer", "affects")
            svc.add_link("signer", "proj", "adr-0001", "implements")
            svc.add_link("signer", "proj", "crypto-dep", "depends_on")
            svc.add_link("crypto-dep", "proj", "adr-0002", "implements")

            bundle = _call_context(world, "fix-signer-rotation", "proj", surface)
            assert [a["id"] for a in bundle["adrs"]] == ["adr-0001"]
            assert bundle["adrs"][0]["via"] == "signer"
    finally:
        world.close()


def test_unreadable_component_or_adr_kb_contributes_nothing(tmp_path):
    """#1863 (d): a component or ADR in an unreadable KB contributes nothing to
    context-for-item or pull-next."""
    world = _make_software_world(
        tmp_path,
        [
            KBConfig(name="public", path=tmp_path / "pub", kb_type="software"),
            KBConfig(name="secret", path=tmp_path / "sec", kb_type="software"),
        ],
    )
    try:
        with world.pointed():
            svc = KBService(world.config, world.db)
            svc.create_entry(
                "public",
                "public-item",
                "Public item",
                "backlog_item",
                "Item in public KB.",
                kind="improvement",
                status="accepted",
                priority="high",
                effort="S",
            )
            svc.create_entry(
                "public",
                "public-comp",
                "Public component",
                "component",
                "Public component.",
                kind="module",
                path="src/pub.py",
            )
            svc.create_entry(
                "secret",
                "secret-comp",
                "Secret component",
                "component",
                "Secret component.",
                kind="module",
                path="src/secret.py",
            )
            svc.create_entry(
                "public",
                "adr-0001",
                "Public ADR linked from secret component",
                "adr",
                "Only reached through secret-comp.",
                status="accepted",
            )
            svc.create_entry(
                "secret",
                "adr-0002",
                "Secret ADR linked from public component",
                "adr",
                "Lives in unreadable secret KB.",
                status="accepted",
            )
            svc.create_entry(
                "public",
                "adr-visible",
                "Public ADR linked from public component",
                "adr",
                "Reached through readable public-comp.",
                status="accepted",
            )
            # Item links to secret-comp (which implements public adr-0001)
            svc.add_link("public-item", "public", "secret-comp", "affects", target_kb="secret")
            svc.add_link("secret-comp", "secret", "adr-0001", "implements", target_kb="public")
            # Item links to public-comp (which implements secret adr-0002 AND public adr-visible)
            svc.add_link("public-item", "public", "public-comp", "affects")
            svc.add_link("public-comp", "public", "adr-0002", "implements", target_kb="secret")
            svc.add_link("public-comp", "public", "adr-visible", "implements")

            bundle = _call_context(world, "public-item", "public", "mcp", readable_kbs={"public"})
            assert [c["id"] for c in bundle["components"]] == ["public-comp"]
            assert [a["id"] for a in bundle["adrs"]] == ["adr-visible"]
            assert bundle["adrs"][0]["via"] == "public-comp"

            pulled = _call_pull_next(world, "public", "mcp", readable_kbs={"public"})
            assert pulled["context_preview"]["adr_count"] == 1
    finally:
        world.close()


@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_work_log_structured_fields_and_body_truncation_markers(tmp_path, surface):
    """#1863 (f) & (g): work_logs carry decisions/rejected/open_questions/date whole;
    rows over 200 chars carry body_truncated=True and body_length, short rows carry neither."""
    world = _make_software_world(
        tmp_path, [KBConfig(name="proj", path=tmp_path / "kb", kb_type="software")]
    )
    try:
        with world.pointed():
            svc = KBService(world.config, world.db)
            _seed_base(svc)
            long_body = "A" * 260
            svc.create_entry(
                "proj",
                "adr-0002",
                "Long ADR",
                "adr",
                long_body,
                status="accepted",
            )
            svc.add_link("fix-signer-rotation", "proj", "signer", "related_to")
            svc.add_link("signer", "proj", "adr-0001", "implements")
            svc.add_link("signer", "proj", "adr-0002", "implements")

            log_res = world.cli(
                "sw",
                "log",
                "fix-signer-rotation",
                "-k",
                "proj",
                "-s",
                "Verified rotation fallback order against tests.",
                "--decisions",
                "Keep oldest key last in fallback_signers",
                "--rejected",
                "Re-signing all tokens on startup",
                "--open-questions",
                "Should expired keys log a warning?",
            )
            assert log_res.exit_code == 0, log_res.output

            bundle = _call_context(world, "fix-signer-rotation", "proj", surface)

            # (f) Structured work-log fields come back whole
            assert len(bundle["work_logs"]) == 1
            wl = bundle["work_logs"][0]
            assert wl["decisions"] == "Keep oldest key last in fallback_signers"
            assert wl["rejected"] == "Re-signing all tokens on startup"
            assert wl["open_questions"] == "Should expired keys log a warning?"
            assert wl["date"]
            assert "body_truncated" not in wl
            assert "body_length" not in wl

            # (g) ADR-0034 truncation markers: present iff len(body) > 200
            adrs = {a["id"]: a for a in bundle["adrs"]}
            short_adr = adrs["adr-0001"]
            assert "body_truncated" not in short_adr
            assert "body_length" not in short_adr

            long_adr = adrs["adr-0002"]
            assert long_adr["body_preview"] == long_body[:200]
            assert long_adr["body_truncated"] is True
            assert long_adr["body_length"] == len(long_body)
    finally:
        world.close()


def test_cli_rich_renders_via_and_work_log_fields(tmp_path):
    """#1863 (h): CLI rich rendering shows via: <component> and labelled work-log lines."""
    world = _make_software_world(
        tmp_path, [KBConfig(name="proj", path=tmp_path / "kb", kb_type="software")]
    )
    try:
        with world.pointed():
            svc = KBService(world.config, world.db)
            _seed_base(svc)
            svc.add_link("fix-signer-rotation", "proj", "signer", "affects")
            svc.add_link("signer", "proj", "adr-0001", "implements")

            log_res = world.cli(
                "sw",
                "log",
                "fix-signer-rotation",
                "-k",
                "proj",
                "-s",
                "Checked fallback order.",
                "--decisions",
                "Try newest key first",
                "--rejected",
                "Drop legacy key",
                "--open-questions",
                "Rotate quarterly?",
            )
            assert log_res.exit_code == 0, log_res.output

            rich_res = world.cli(
                "sw", "context-for-item", "fix-signer-rotation", "-k", "proj", "--format", "rich"
            )
            assert rich_res.exit_code == 0, rich_res.output
            out = rich_res.output
            assert "via: signer" in out
            assert "Date:" in out
            assert "Decisions: Try newest key first" in out
            assert "Rejected: Drop legacy key" in out
            assert "Open questions: Rotate quarterly?" in out
    finally:
        world.close()
