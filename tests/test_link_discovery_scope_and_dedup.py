"""Link discovery: readable-KB pushdown, KB-qualified dedup, and DB-only KBs (#2470).

Properties pinned here through real files, a real SQLite FTS5 index, and the
real REST/service wiring (no service mocks):

1. ``discover_neighbors`` passes ``kb_names=readable_kbs`` into
   ``SearchService.search`` so matching entries in unreadable KBs never starve
   matches in KBs the caller can read.
2. ``suggest_links``, ``discover_neighbors``, and ``batch_suggest`` qualify
   linked targets and deduplication keys by ``(kb_name, entry_id)`` rather than
   bare ``entry_id``, so two KBs sharing an entry id never suppress each other.
3. ``_require_kbs`` passes ``db=self.db`` to ``PyriteConfig.require_kb`` so
   DB-only KBs (registered in SQLite without a ``config.yaml`` entry) work.
"""

from __future__ import annotations

import contextlib

import pytest

from pyrite.config import AuthConfig, KBConfig
from pyrite.services.access_policy import UNSCOPED
from pyrite.services.link_discovery_service import LinkDiscoveryService
from tests.auth_seed import SESSION_COOKIE, seed_user, sign_in


def _md(entry_id: str, title: str, body: str = "Shared research body.", extra: str = "") -> str:
    return f"---\nid: {entry_id}\ntype: note\ntitle: {title}\n{extra}---\n\n{body}\n"


@pytest.fixture
def make_world(tmp_path):
    from tests._world import build_world

    stack = contextlib.ExitStack()
    count = {"n": 0}

    def make(
        kbs_files: dict[str, dict[str, str]],
        *,
        private_kbs: set[str] = frozenset(),
        auth_enabled: bool = False,
    ):
        count["n"] += 1
        kb_configs = []
        for kb_name, files in kbs_files.items():
            kb_dir = tmp_path / f"kb_{count['n']}_{kb_name}"
            kb_dir.mkdir(parents=True, exist_ok=True)
            for rel, text in files.items():
                target = kb_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            kb_configs.append(
                KBConfig(
                    name=kb_name,
                    path=kb_dir,
                    kb_type="generic",
                    default_role="none" if kb_name in private_kbs else "read",
                )
            )
        kwargs = (
            {"settings": {"auth": AuthConfig(enabled=True, allow_registration=True)}}
            if auth_enabled
            else {}
        )
        w = build_world(tmp_path / f"w{count['n']}", kbs=kb_configs, **kwargs)
        stack.callback(w.close)
        stack.enter_context(w.pointed())
        return w

    with stack:
        yield make


def test_discover_neighbors_not_starved_by_unreadable_kb_matches(make_world):
    """45 stronger-ranking matches in an unreadable KB must not crowd out a
    readable match from the caller's KB (both service and REST)."""
    priv_files = {
        f"p{i:02d}.md": _md(
            f"priv-{i:02d}",
            f"Zephyr Quasar Telemetry {i:02d}",
            "Zephyr quasar telemetry calibration notes. " * 4,
        )
        for i in range(45)
    }
    pub_files = {
        "src.md": _md("src", "Zephyr Quasar Telemetry", "Source note on zephyr telemetry."),
        "pub-match.md": _md("pub-match", "Quasar Overview", "Notes mentioning quasar."),
    }
    world = make_world(
        {"pub": pub_files, "priv": priv_files},
        private_kbs={"priv"},
        auth_enabled=True,
    )

    svc = LinkDiscoveryService(world.config, world.db)
    results = svc.discover_neighbors(
        entry_id="src",
        kb_name="pub",
        limit=5,
        mode="keyword",
        readable_kbs={"pub"},
    )
    assert [(r["kb_name"], r["id"]) for r in results] == [("pub", "pub-match")]

    seed_user(world.db, "reader", role="read")
    token = sign_in(world.app, "reader")
    resp = world.client.get(
        "/api/links/discover-neighbors",
        params={"entry_id": "src", "kb": "pub", "limit": 5, "mode": "keyword"},
        cookies={SESSION_COOKIE: token},
    )
    assert resp.status_code == 200, resp.text
    discoveries = resp.json()["discoveries"]
    assert [(n["kb_name"], n["id"]) for n in discoveries] == [("pub", "pub-match")]


def test_discover_neighbors_and_suggest_links_qualify_existing_targets_by_kb(make_world):
    """An existing outlink or backlink to/from `shared` or `back` in `kb-a`
    suppresses `(kb-a, shared)` / `(kb-a, back)` without hiding unlinked
    entries with the same IDs in `kb-b`."""
    world = make_world(
        {
            "kb-a": {
                "src.md": _md(
                    "src",
                    "Cobalt Neutron Reactor",
                    "Links to [[shared]] in kb-a.",
                ),
                "shared.md": _md("shared", "Cobalt Neutron Reactor A", "Already linked in kb-a."),
                "back.md": _md("back", "Cobalt Neutron Backlink A", "Links back to [[src]]."),
            },
            "kb-b": {
                "shared.md": _md("shared", "Cobalt Neutron Reactor B", "Unlinked in kb-b."),
                "back.md": _md("back", "Cobalt Neutron Backlink B", "Unlinked in kb-b."),
            },
        }
    )

    svc = LinkDiscoveryService(world.config, world.db)
    neighbors = svc.discover_neighbors(
        entry_id="src",
        kb_name="kb-a",
        mode="keyword",
        readable_kbs=UNSCOPED,
    )
    neighbor_pairs = {(n["kb_name"], n["id"]) for n in neighbors}
    assert ("kb-a", "shared") not in neighbor_pairs
    assert ("kb-a", "back") not in neighbor_pairs
    assert ("kb-b", "shared") in neighbor_pairs
    assert ("kb-b", "back") in neighbor_pairs

    suggested = svc.suggest_links(entry_id="src", kb_name="kb-a", target_kb="kb-b")
    assert ("kb-b", "shared") in {(s["kb_name"], s["id"]) for s in suggested}


def test_batch_suggest_qualifies_dedup_pairs_by_kb(make_world):
    """Cross-KB pairs `(kb-a:alpha -> kb-b:beta)` and `(kb-a:beta -> kb-b:alpha)`
    involve distinct entries and must not deduplicate each other away."""
    world = make_world(
        {
            "kb-a": {
                "alpha.md": _md("alpha", "Obsidian Prism Optics", "Optics notes in kb-a alpha."),
                "beta.md": _md("beta", "Obsidian Prism Optics", "Optics notes in kb-a beta."),
            },
            "kb-b": {
                "alpha.md": _md("alpha", "Obsidian Prism Optics", "Optics notes in kb-b alpha."),
                "beta.md": _md("beta", "Obsidian Prism Optics", "Optics notes in kb-b beta."),
            },
        }
    )

    svc = LinkDiscoveryService(world.config, world.db)
    pairs = svc.batch_suggest(
        source_kb="kb-a",
        target_kb="kb-b",
        limit_per_entry=5,
        mode="keyword",
        readable_kbs=UNSCOPED,
    )
    found = {(p["source_id"], p["target_id"]) for p in pairs}
    assert ("alpha", "beta") in found, pairs
    assert ("beta", "alpha") in found, pairs


@pytest.mark.control(reason="same-KB bidirectional dedup already holds on dev")
def test_batch_suggest_still_deduplicates_same_kb_bidirectional_pairs(make_world):
    world = make_world(
        {
            "kb-a": {
                "alpha.md": _md("alpha", "Obsidian Prism Optics", "Optics notes alpha."),
                "beta.md": _md("beta", "Obsidian Prism Optics", "Optics notes beta."),
            }
        }
    )

    svc = LinkDiscoveryService(world.config, world.db)
    pairs = svc.batch_suggest(
        source_kb="kb-a",
        target_kb="kb-a",
        limit_per_entry=5,
        mode="keyword",
        readable_kbs=UNSCOPED,
    )
    assert len(pairs) == 1
    assert {pairs[0]["source_id"], pairs[0]["target_id"]} == {"alpha", "beta"}


def test_link_discovery_accepts_db_only_registered_kb(make_world, tmp_path):
    """A KB registered only in SQLite (absent from config.yaml) must not fail
    with KBNotFoundError in LinkDiscoveryService."""
    world = make_world(
        {
            "cfg-kb": {
                "src.md": _md("src", "Beryllium Mirror Optics", "Source entry in config KB."),
            }
        }
    )
    db_only_dir = tmp_path / "db_only_kb"
    db_only_dir.mkdir()
    target_file = db_only_dir / "peer.md"
    target_file.write_text(
        _md("peer", "Beryllium Mirror Optics", "Entry in DB-only KB."),
        encoding="utf-8",
    )
    world.db.register_kb("db-only", "generic", str(db_only_dir))
    world.db.upsert_entry(
        {
            "id": "peer",
            "kb_name": "db-only",
            "entry_type": "note",
            "title": "Beryllium Mirror Optics",
            "body": "Entry in DB-only KB.",
            "file_path": str(target_file),
        }
    )

    svc = LinkDiscoveryService(world.config, world.db)
    neighbors = svc.discover_neighbors(
        entry_id="src",
        kb_name="cfg-kb",
        target_kb="db-only",
        mode="keyword",
        readable_kbs=UNSCOPED,
    )
    assert [(n["kb_name"], n["id"]) for n in neighbors] == [("db-only", "peer")]

    suggested = svc.suggest_links(entry_id="src", kb_name="cfg-kb", target_kb="db-only")
    assert [(s["kb_name"], s["id"]) for s in suggested] == [("db-only", "peer")]

    batch = svc.batch_suggest(
        source_kb="cfg-kb",
        target_kb="db-only",
        mode="keyword",
        readable_kbs=UNSCOPED,
    )
    assert [(p["source_id"], p["target_id"]) for p in batch] == [("src", "peer")]
