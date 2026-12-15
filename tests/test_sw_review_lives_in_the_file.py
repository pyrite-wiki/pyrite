"""Real-wiring tests: sw review verdicts live in the backlog item file (#2362).

Per ADR-0029 (amendment accepted 2026-12-14), `sw review` appends
`{date, reviewer, outcome, feedback}` to the item's frontmatter `reviews` list
in the same compare-and-set write as the status transition. Every read
(`sw context-for-item`, `sw review-queue`) reads from the files so reviews
travel with git and survive a teammate clone / index rebuild. Legacy rows in
the SQLite `review` table are read as a fallback (labelled `source: "index"`)
until 0.29 and exported into item files only by `pyrite sw reviews export`.
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from pyrite_software_kb.preset import SOFTWARE_KB_PRESET

from pyrite.config import KBConfig
from pyrite.exceptions import ValidationError
from pyrite.services.kb_service import KBService
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository
from tests._world import build_world


def _make_software_world(
    tmp_path: Path,
    *,
    read_only: bool = False,
    status: str = "review",
    assignee: str = "agent:dev-1",
    extra_frontmatter: str = "",
):
    root = tmp_path / "kb"
    root.mkdir()
    schema = copy.deepcopy(SOFTWARE_KB_PRESET)
    (root / "kb.yaml").write_text(yaml.safe_dump(schema), encoding="utf-8")
    world = build_world(
        tmp_path,
        kbs=[KBConfig(name="proj", path=root, kb_type="software", read_only=read_only)],
        rest=False,
    )
    world.add_entry(
        "proj",
        (
            "---\n"
            "id: fallback-signer\n"
            "type: backlog_item\n"
            "title: Fallback signer verification\n"
            "kind: feature\n"
            f"status: {status}\n"
            "priority: high\n"
            f"assignee: {assignee}\n"
            f"{extra_frontmatter}"
            "---\n\n"
            "Verify key rotation order.\n"
        ),
        filename="backlog/fallback-signer.md",
    )
    return world


def _parse_frontmatter(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    parts = text.split("---", 2)
    assert len(parts) >= 3, f"expected YAML frontmatter in {path}:\n{text}"
    loaded = yaml.safe_load(parts[1])
    assert isinstance(loaded, dict), loaded
    return loaded


def _run_pyrite(args: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_sw_review_approved_writes_frontmatter_and_survives_fresh_clone(
    tmp_path: Path, surface: str
):
    """#2362 acceptance: sw review appends {date, reviewer, outcome, feedback}
    in the item file (no SQLite review row) and survives copying to a fresh index."""
    world = _make_software_world(tmp_path)
    try:
        feedback = "Matches ADR-0002 key rotation contract; work log is complete."
        if surface == "cli":
            res = world.cli(
                "sw",
                "review",
                "fallback-signer",
                "-k",
                "proj",
                "--outcome",
                "approved",
                "--reviewer",
                "agent:reviewer-1",
                "--feedback",
                feedback,
            )
            assert res.exit_code == 0, res.output
        else:
            out = world.mcp()._dispatch_tool(
                "sw_review",
                {
                    "item_id": "fallback-signer",
                    "kb_name": "proj",
                    "outcome": "approved",
                    "reviewer": "agent:reviewer-1",
                    "feedback": feedback,
                },
            )
            assert out.get("reviewed") is True, out
            assert out.get("new_status") == "done"
            assert "review_id" in out and out["review_id"] is None, out

        item_file = world.kb_path("proj") / "backlog" / "fallback-signer.md"
        fm = _parse_frontmatter(item_file)
        assert fm["status"] == "done"
        assert isinstance(fm.get("reviews"), list) and len(fm["reviews"]) == 1, fm
        rec = fm["reviews"][0]
        assert set(rec.keys()) == {"date", "reviewer", "outcome", "feedback"}
        assert rec["reviewer"] == "agent:reviewer-1"
        assert rec["outcome"] == "approved"
        assert rec["feedback"] == feedback
        assert rec["date"]

        # No database-only review row was created.
        assert world.db.get_reviews("fallback-signer", "proj") == []

        # Copy the KB to a completely fresh HOME/DB and discover+index from files.
        clone_repo = tmp_path / "teammate"
        clone_root = clone_repo / "kb"
        shutil.copytree(world.kb_path("proj"), clone_root)
        teammate_world = build_world(tmp_path / "teammate-home", kbs=[], rest=False)
        try:
            disc = teammate_world.cli("kb", "discover", "--add", str(clone_root))
            assert disc.exit_code == 0, disc.output
            ctx = teammate_world.cli(
                "sw",
                "context-for-item",
                "fallback-signer",
                "-k",
                "my-project",
                "--format",
                "json",
            )
            assert ctx.exit_code == 0, ctx.output
            ctx_data = json.loads(ctx.stdout)
            assert len(ctx_data["reviews"]) == 1, ctx_data
            got = ctx_data["reviews"][0]
            assert got["reviewer"] == "agent:reviewer-1"
            assert got["outcome"] == "approved"
            assert got["feedback"] == feedback
            assert got["result"] == "approved"
            assert got["details"] == feedback
            assert got.get("source") != "index"
        finally:
            teammate_world.close()
    finally:
        world.close()


def test_multi_round_reviews_preserve_order_earlier_bytes_and_rework_count(tmp_path: Path):
    """Multiple review rounds keep order, preserve hand-edited bytes between
    rounds, and drive review-queue rework_count from the file after rebuild."""
    world = _make_software_world(tmp_path)
    try:
        server = world.mcp()
        item_file = world.kb_path("proj") / "backlog" / "fallback-signer.md"

        # Round 1: changes_requested
        r1 = server._dispatch_tool(
            "sw_review",
            {
                "item_id": "fallback-signer",
                "kb_name": "proj",
                "outcome": "changes_requested",
                "reviewer": "agent:r1",
                "feedback": "Round 1: add edge-case tests",
            },
        )
        assert r1["reviewed"] is True and r1["new_status"] == "in_progress", r1

        after_r1 = item_file.read_text(encoding="utf-8")
        assert "Round 1: add edge-case tests" in after_r1
        # Capture the exact YAML lines written for round 1.
        r1_block = after_r1.split("reviews:\n", 1)[1].split("---", 1)[0]

        # Hand-edit body between rounds and re-submit.
        item_file.write_text(after_r1 + "\nAdded edge-case tests.\n", encoding="utf-8")
        IndexManager(world.db, world.config).index_kb("proj")
        sub1 = server._dispatch_tool("sw_submit", {"item_id": "fallback-signer", "kb_name": "proj"})
        assert sub1["submitted"] is True, sub1

        q1 = server._dispatch_tool("sw_review_queue", {"kb_name": "proj"})
        assert q1["count"] == 1
        assert q1["items"][0]["rework_count"] == 1

        # Round 2: another changes_requested
        r2 = server._dispatch_tool(
            "sw_review",
            {
                "item_id": "fallback-signer",
                "kb_name": "proj",
                "outcome": "changes_requested",
                "reviewer": "agent:r2",
                "feedback": "Round 2: document rotation order",
            },
        )
        assert r2["reviewed"] is True and r2["new_status"] == "in_progress", r2

        after_r2 = item_file.read_text(encoding="utf-8")
        # Earlier round-1 bytes are preserved verbatim.
        assert r1_block in after_r2
        assert "Added edge-case tests." in after_r2

        # Re-submit and snapshot the KB in `review` status for a fresh-index rework_count check.
        sub2 = server._dispatch_tool("sw_submit", {"item_id": "fallback-signer", "kb_name": "proj"})
        assert sub2["submitted"] is True, sub2

        clone_root = tmp_path / "clone" / "kb"
        shutil.copytree(world.kb_path("proj"), clone_root)

        # Round 3: approved
        r3 = server._dispatch_tool(
            "sw_review",
            {
                "item_id": "fallback-signer",
                "kb_name": "proj",
                "outcome": "approved",
                "reviewer": "agent:r1",
                "feedback": "LGTM",
            },
        )
        assert r3["reviewed"] is True and r3["new_status"] == "done", r3
        fm = _parse_frontmatter(item_file)
        assert [x["outcome"] for x in fm["reviews"]] == [
            "changes_requested",
            "changes_requested",
            "approved",
        ]
        assert [x["reviewer"] for x in fm["reviews"]] == ["agent:r1", "agent:r2", "agent:r1"]

        # Rebuild the snapshot in a fresh DB and verify review-queue rework_count == 2 from files.
        fresh = build_world(
            tmp_path / "clone-home",
            kbs=[KBConfig(name="proj", path=clone_root, kb_type="software")],
            rest=False,
        )
        try:
            IndexManager(fresh.db, fresh.config).index_kb("proj")
            q2 = fresh.mcp()._dispatch_tool("sw_review_queue", {"kb_name": "proj"})
            assert q2["count"] == 1
            assert q2["items"][0]["rework_count"] == 2
        finally:
            fresh.close()
    finally:
        world.close()


def test_sw_review_rejects_invalid_outcome_on_cli_and_mcp(tmp_path: Path):
    """Unknown outcome values are refused with VALIDATION_FAILED instead of
    silently falling into the changes_requested branch."""
    world = _make_software_world(tmp_path)
    try:
        item_file = world.kb_path("proj") / "backlog" / "fallback-signer.md"
        before = item_file.read_bytes()

        cli_res = world.cli(
            "sw",
            "review",
            "fallback-signer",
            "-k",
            "proj",
            "--outcome",
            "rejected",
            "--reviewer",
            "agent:r1",
            "--feedback",
            "nope",
        )
        assert cli_res.exit_code == 1, cli_res.output
        assert "approved" in cli_res.output and "changes_requested" in cli_res.output
        assert item_file.read_bytes() == before

        mcp_res = world.mcp()._dispatch_tool(
            "sw_review",
            {
                "item_id": "fallback-signer",
                "kb_name": "proj",
                "outcome": "bogus",
                "reviewer": "agent:r1",
                "feedback": "nope",
            },
        )
        assert mcp_res.get("reviewed") is not True
        assert mcp_res.get("error_code") == "VALIDATION_FAILED"
        assert item_file.read_bytes() == before
    finally:
        world.close()


@pytest.mark.control(
    reason="read-only refusal already blocked file writes; kept as invariant guard"
)
def test_failed_review_write_leaves_status_and_reviews_unchanged(tmp_path: Path):
    """If the file write fails (e.g. read-only KB), neither status nor reviews change."""
    world = _make_software_world(tmp_path, read_only=True)
    try:
        item_file = world.kb_path("proj") / "backlog" / "fallback-signer.md"
        before = item_file.read_bytes()

        res = world.cli(
            "sw",
            "review",
            "fallback-signer",
            "-k",
            "proj",
            "--outcome",
            "approved",
            "--reviewer",
            "agent:r1",
            "--feedback",
            "Should not land",
        )
        assert res.exit_code == 1, res.output
        assert item_file.read_bytes() == before
        row = world.db.get_entry("fallback-signer", "proj")
        assert row is not None and row["status"] == "review"
        assert world.db.get_reviews("fallback-signer", "proj") == []
    finally:
        world.close()


def test_reviews_field_is_managed_and_refused_on_direct_update(tmp_path: Path):
    """Callers cannot overwrite `reviews` directly through update / kb_update."""
    world = _make_software_world(tmp_path, status="in_progress")
    try:
        svc = KBService(world.config, world.db)
        with pytest.raises(ValidationError, match="reviews"):
            svc.update(
                "fallback-signer",
                "proj",
                {
                    "reviews": [
                        {
                            "date": "2026-01-01",
                            "reviewer": "x",
                            "outcome": "approved",
                            "feedback": "",
                        }
                    ]
                },
            )
    finally:
        world.close()


def test_legacy_index_reviews_fallback_and_explicit_export(tmp_path: Path):
    """Legacy rows in SQLite `review` table are read as fallback labelled
    `source: 'index'`, exported into item files only by `pyrite sw reviews export`,
    and never duplicated afterward."""
    world = _make_software_world(tmp_path, status="review")
    try:
        world.db.create_review(
            entry_id="fallback-signer",
            kb_name="proj",
            content_hash="",
            reviewer="agent:legacy-1",
            reviewer_type="agent",
            result="changes_requested",
            details="Legacy round 1",
        )
        world.db.create_review(
            entry_id="fallback-signer",
            kb_name="proj",
            content_hash="",
            reviewer="agent:legacy-2",
            reviewer_type="agent",
            result="approved",
            details="Legacy round 2",
        )

        # Fallback read labels legacy rows as coming from the index.
        ctx_before = world.mcp()._dispatch_tool(
            "sw_context_for_item", {"item_id": "fallback-signer", "kb_name": "proj"}
        )
        assert len(ctx_before["reviews"]) == 2, ctx_before
        assert all(r.get("source") == "index" for r in ctx_before["reviews"])
        assert [r["reviewer"] for r in ctx_before["reviews"]] == [
            "agent:legacy-1",
            "agent:legacy-2",
        ]

        # review-queue counts legacy changes_requested too.
        q = world.mcp()._dispatch_tool("sw_review_queue", {"kb_name": "proj"})
        assert q["items"][0]["rework_count"] == 1

        # Rich CLI output indicates fallback source.
        rich_ctx = world.cli(
            "sw", "context-for-item", "fallback-signer", "-k", "proj", "--format", "rich"
        )
        assert rich_ctx.exit_code == 0, rich_ctx.output
        assert "(from index)" in rich_ctx.output

        # Dry-run export reports plan without touching the file.
        item_file = world.kb_path("proj") / "backlog" / "fallback-signer.md"
        before_bytes = item_file.read_bytes()
        dry = world.cli("sw", "reviews", "export", "-k", "proj", "--dry-run", "--format", "json")
        assert dry.exit_code == 0, dry.output
        dry_data = json.loads(dry.stdout)
        assert dry_data["dry_run"] is True
        assert dry_data["exported_items"] == 1
        assert dry_data["exported_reviews"] == 2
        assert item_file.read_bytes() == before_bytes

        # Real export writes legacy reviews into the item's frontmatter.
        exp = world.cli("sw", "reviews", "export", "-k", "proj", "--format", "json")
        assert exp.exit_code == 0, exp.output
        exp_data = json.loads(exp.stdout)
        assert exp_data["exported_items"] == 1
        assert exp_data["exported_reviews"] == 2
        assert exp_data["failed_items"] == 0

        fm = _parse_frontmatter(item_file)
        assert len(fm["reviews"]) == 2
        assert [r["reviewer"] for r in fm["reviews"]] == ["agent:legacy-1", "agent:legacy-2"]
        assert [r["outcome"] for r in fm["reviews"]] == ["changes_requested", "approved"]
        assert [r["feedback"] for r in fm["reviews"]] == ["Legacy round 1", "Legacy round 2"]

        # Context now reads from the file (no `source: "index"`, no duplicates).
        ctx_after = world.mcp()._dispatch_tool(
            "sw_context_for_item", {"item_id": "fallback-signer", "kb_name": "proj"}
        )
        assert len(ctx_after["reviews"]) == 2
        assert all(r.get("source") != "index" for r in ctx_after["reviews"])

        # Second export is idempotent (no duplicate writes).
        after_first_bytes = item_file.read_bytes()
        exp2 = world.cli("sw", "reviews", "export", "-k", "proj", "--format", "json")
        assert exp2.exit_code == 0, exp2.output
        exp2_data = json.loads(exp2.stdout)
        assert exp2_data["exported_items"] == 0
        assert exp2_data["skipped_items"] == 1
        assert item_file.read_bytes() == after_first_bytes
    finally:
        world.close()


def test_reviews_export_exits_nonzero_on_read_only_kb(tmp_path: Path):
    """Exporting into a read-only KB reports the failure and exits 1."""
    world = _make_software_world(tmp_path, read_only=True)
    try:
        world.db.create_review(
            entry_id="fallback-signer",
            kb_name="proj",
            content_hash="",
            reviewer="agent:legacy-1",
            reviewer_type="agent",
            result="approved",
            details="Legacy",
        )
        res = world.cli("sw", "reviews", "export", "-k", "proj", "--format", "json")
        assert res.exit_code == 1, res.output
        data = json.loads(res.stdout)
        assert data["failed_items"] == 1
        assert data["exported_items"] == 0
        assert data["failed"][0]["error_code"] == "KB_READ_ONLY"
    finally:
        world.close()


def test_mixed_legacy_index_and_file_reviews_merge_without_duplicates_and_export_cleanly(
    tmp_path: Path,
):
    """An item with a pre-upgrade index review and a new file-backed review sees
    both in `context-for-item` and `rework_count`, and stays duplicate-free after export."""
    world = _make_software_world(tmp_path)
    try:
        world.db.create_review(
            entry_id="fallback-signer",
            kb_name="proj",
            content_hash="",
            reviewer="agent:legacy-1",
            reviewer_type="agent",
            result="changes_requested",
            details="Legacy pre-upgrade round 1",
        )
        # Post-upgrade review writes to frontmatter and returns item to in_progress.
        r2 = world.mcp()._dispatch_tool(
            "sw_review",
            {
                "item_id": "fallback-signer",
                "kb_name": "proj",
                "outcome": "changes_requested",
                "feedback": "Post-upgrade round 2",
                "reviewer": "agent:reviewer-2",
            },
        )
        assert r2.get("reviewed") is True, r2
        assert "review_id" in r2 and r2["review_id"] is None, r2
        world.mcp()._dispatch_tool("sw_submit", {"item_id": "fallback-signer", "kb_name": "proj"})

        # Before export: both reviews visible; legacy row tagged source="index".
        ctx = world.mcp()._dispatch_tool(
            "sw_context_for_item", {"item_id": "fallback-signer", "kb_name": "proj"}
        )
        assert len(ctx["reviews"]) == 2, ctx["reviews"]
        assert ctx["reviews"][0]["source"] == "index"
        assert ctx["reviews"][0]["feedback"] == "Legacy pre-upgrade round 1"
        assert "source" not in ctx["reviews"][1]
        assert ctx["reviews"][1]["feedback"] == "Post-upgrade round 2"

        queue = world.mcp()._dispatch_tool("sw_review_queue", {"kb_name": "proj"})
        assert queue["items"][0]["rework_count"] == 2

        # After export: only the missing legacy row is appended; zero duplicates.
        exp = world.cli("sw", "reviews", "export", "-k", "proj", "--format", "json")
        assert exp.exit_code == 0, exp.output
        exp_data = json.loads(exp.stdout)
        assert exp_data["exported_items"] == 1
        assert exp_data["exported_reviews"] == 1

        ctx_after = world.mcp()._dispatch_tool(
            "sw_context_for_item", {"item_id": "fallback-signer", "kb_name": "proj"}
        )
        assert len(ctx_after["reviews"]) == 2
        assert all(r.get("source") != "index" for r in ctx_after["reviews"])
        queue_after = world.mcp()._dispatch_tool("sw_review_queue", {"kb_name": "proj"})
        assert queue_after["items"][0]["rework_count"] == 2
    finally:
        world.close()


@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_approved_review_without_feedback_omits_feedback_key(tmp_path: Path, surface: str):
    """A verdict with no feedback omits the `feedback` key from frontmatter and
    the returned `review` record (a write never adds values the caller didn't send)."""
    world = _make_software_world(tmp_path)
    try:
        if surface == "cli":
            res = world.cli(
                "sw",
                "review",
                "fallback-signer",
                "-k",
                "proj",
                "--outcome",
                "approved",
                "--reviewer",
                "agent:rev-1",
            )
            assert res.exit_code == 0, res.output
        else:
            out = world.mcp()._dispatch_tool(
                "sw_review",
                {
                    "item_id": "fallback-signer",
                    "kb_name": "proj",
                    "outcome": "approved",
                    "reviewer": "agent:rev-1",
                },
            )
            assert out.get("reviewed") is True, out
            assert "review_id" in out and out["review_id"] is None, out
            assert "feedback" not in out["review"], out["review"]

        item_file = world.kb_path("proj") / "backlog" / "fallback-signer.md"
        fm = _parse_frontmatter(item_file)
        assert len(fm["reviews"]) == 1
        assert set(fm["reviews"][0].keys()) == {"date", "reviewer", "outcome"}
        assert "feedback:" not in item_file.read_text(encoding="utf-8")
    finally:
        world.close()


def test_backlog_entry_round_trips_reviews_without_mutating_empty_files(tmp_path: Path):
    """BacklogItemEntry loads and serializes `reviews`, omitting the key when empty."""
    world = _make_software_world(tmp_path)
    try:
        repo = KBRepository(world.config.get_kb("proj"))
        entry = repo.load("fallback-signer")
        assert entry is not None
        assert getattr(entry, "reviews", None) == []
        assert "reviews" not in entry.to_frontmatter()
    finally:
        world.close()
