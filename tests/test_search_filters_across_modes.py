"""Filters are honoured on every search leg — the filter x mode matrix (#56, #53).

``kb_search`` defaults to ``mode="hybrid"``. Historically ``entry_type``,
``tags``, ``state`` and ``fips`` were compiled only into the FTS/SQL leg's
``WHERE``; the vector leg was queried with ``kb_name`` alone and the two legs
fused, so a filtered hybrid or semantic search silently returned entries the
filter excluded. These tests pin the contract for every filter in every mode:

* a bogus filter value returns **0** results in keyword, semantic and hybrid;
* a valid filter value returns **only** matching entries in all three modes.

The semantic leg is exercised with a deterministic stub embedder (see
``_StubEmbedder``) rather than sentence-transformers: what is under test is
where the filter predicate is applied, not the quality of the model. The stub
gives every entry a real 384-dim vector, so the sqlite-vec KNN leg runs for
real and returns *every* entry as a candidate — which is exactly the condition
that made the unfiltered vector leg leak wrong-typed entries into the fused set.
"""

import re
import tempfile
import zlib
from pathlib import Path

import pytest
from types import SimpleNamespace

from pyrite.config import KBType
from pyrite.services.search_service import SearchService
from pyrite.storage.database import PyriteDB

MODES = ["keyword", "semantic", "hybrid"]

# Entries share the word "detention" so the FTS leg matches all of them; they
# differ only in the filterable columns. Any leak across a filter is therefore
# a filter bug, never a relevance artefact.
ENTRIES = [
    {
        "id": "mech-bypass",
        "entry_type": "mechanism",
        "title": "Detention oversight bypass",
        "summary": "A detention mechanism entry",
        "body": "detention accountability bypass mechanism",
        "tags": ["oversight", "detention"],
        "state": "MI",
        "fips": "26163",
        "status": "unprocessed",
    },
    {
        "id": "theme-capture",
        "entry_type": "theme",
        "title": "Detention capture theme",
        "summary": "A detention theme entry",
        "body": "detention accountability capture theme",
        "tags": ["capture"],
        "state": "LA",
        "fips": "22071",
        "status": "processed",
    },
    {
        "id": "task-ticket",
        "entry_type": "task",
        "title": "Detention bookkeeping task",
        "summary": "A detention task entry",
        "body": "detention workflow bookkeeping task",
        "tags": ["workflow"],
        "state": None,
        "fips": None,
        "status": "unprocessed",
    },
]

# (filter kwarg, valid value, the entry ids it must return, a bogus value)
FILTER_CASES = [
    ("entry_type", "mechanism", {"mech-bypass"}, "zzz-not-a-real-type"),
    (
        "entry_types",
        ["mechanism", "theme"],
        {"mech-bypass", "theme-capture"},
        ["zzz-not-a-real-type"],
    ),
    ("exclude_types", ["task"], {"mech-bypass", "theme-capture"}, ["mechanism", "theme", "task"]),
    ("tags", ["capture"], {"theme-capture"}, ["zzz-no-such-tag"]),
    ("state", "MI", {"mech-bypass"}, "ZZ"),
    ("fips", "26163", {"mech-bypass"}, "99999"),
    ("status", "processed", {"theme-capture"}, "zzz-bogus-status"),
]


class _StubEmbedder:
    """Deterministic 384-dim embeddings — no model download, no wall clock.

    Every vector is near-identical (a fixed base with a tiny per-text nudge),
    so the KNN leg ranks *all* embedded entries above ``min_similarity``. That
    is deliberate: it makes the vector leg offer every entry as a candidate, so
    a filter that is not applied on that leg shows up immediately as a leak.
    """

    def __init__(self, *args, **kwargs):
        pass

    def embed_text(self, text: str) -> list[float]:
        # crc32, not hash(): str.__hash__ is salted per process by
        # PYTHONHASHSEED, so `hash(text)` gives a different vector on every
        # run -- and under `-n auto` a different one per worker. These tests
        # must be reproducible from their inputs alone.
        vec = [0.05] * 384
        vec[zlib.crc32(text.encode()) % 384] += 0.001
        return vec


def _populate(db):
    """Index ENTRIES into ``db`` and give each a stub embedding."""
    import pyrite.services.embedding_service as es

    embedder = es.EmbeddingService(db)
    for spec in ENTRIES:
        entry = dict(spec)
        entry["kb_name"] = "test-kb"
        entry.setdefault("sources", [])
        entry.setdefault("links", [])
        db.upsert_entry(entry)
        db.backend.upsert_embedding(entry["id"], "test-kb", embedder.embed_text(entry["title"]))
    assert db.backend.has_embeddings(), "fixture must have embeddings for the vector leg"


class _Vec(list):
    def tolist(self):
        return list(self)


class _StubModel:
    """What `_load_model` returns: the real `EmbeddingService` runs on top of it."""

    def __init__(self, error: Exception | None = None):
        self.error = error

    def encode(self, text, **kwargs):
        if isinstance(text, list):  # the warm-up pass at load
            return [_Vec(_StubEmbedder().embed_text(t)) for t in text]
        if self.error:
            raise self.error
        return _Vec(_StubEmbedder().embed_text(text))


def install_model(monkeypatch, model: _StubModel):
    """Put `model` at the process edge: the model load. The service code is real."""
    import pyrite.services.embedding_service as es

    monkeypatch.setattr(es, "is_available", lambda: True)
    monkeypatch.setattr(es, "_load_model", lambda name: model)
    monkeypatch.setattr(es, "_MODEL_CACHE", {})


@pytest.fixture
def stub_embeddings(monkeypatch):
    """Swap sentence-transformers for the deterministic stub."""
    install_model(monkeypatch, _StubModel())


@pytest.fixture
def svc_db(stub_embeddings):
    """A PyriteDB with vec support, the entries above, and stub embeddings."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db = PyriteDB(Path(tmpdir) / "test.db")
        if not db.vec_available:
            db.close()
            pytest.skip("sqlite-vec not available")
        db.register_kb("test-kb", KBType.RESEARCH, "/tmp/test-kb")
        _populate(db)
        yield db
        db.close()


@pytest.fixture
def cli_index(stub_embeddings, tmp_path, monkeypatch):
    """A real on-disk index plus the PyriteConfig the CLI will load for it."""
    from pyrite.config import KBConfig, PyriteConfig, Settings

    kb_path = tmp_path / "test-kb"
    kb_path.mkdir()
    index_path = tmp_path / "index.db"

    db = PyriteDB(index_path)
    if not db.vec_available:
        db.close()
        pytest.skip("sqlite-vec not available")
    db.register_kb("test-kb", KBType.RESEARCH, str(kb_path))
    _populate(db)
    db.close()

    config = PyriteConfig(
        knowledge_bases=[KBConfig(name="test-kb", path=kb_path, kb_type="research")],
        settings=Settings(index_path=index_path),
    )
    # The staleness probe compares the index against files on disk; there are
    # no files here (entries were inserted directly), so silence it.
    monkeypatch.setattr("pyrite.cli.search_commands._warn_if_stale", lambda *a, **kw: None)
    return config, index_path


@pytest.fixture
def svc(svc_db):
    return SearchService(svc_db)


def _ids(results):
    return {r["id"] for r in results}


# =========================================================================
# The matrix: every filter, every mode
# =========================================================================


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("filter_name", "valid", "expected_ids", "bogus"),
    FILTER_CASES,
    ids=[c[0] for c in FILTER_CASES],
)
def test_bogus_filter_value_returns_nothing(svc, mode, filter_name, valid, expected_ids, bogus):
    """A filter value nothing matches must return 0 results in every mode.

    This is the #56/#53 reproduction: in hybrid and semantic these returned a
    full, plausible-looking result set.
    """
    results = svc.search("detention", kb_name="test-kb", mode=mode, **{filter_name: bogus})
    assert results == [], f"{filter_name}={bogus!r} in mode={mode} leaked {_ids(results)}"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("filter_name", "valid", "expected_ids", "bogus"),
    FILTER_CASES,
    ids=[c[0] for c in FILTER_CASES],
)
def test_valid_filter_value_returns_only_matches(
    svc, mode, filter_name, valid, expected_ids, bogus
):
    """A valid filter value must return only matching entries in every mode.

    ``--type theme`` returning a ``mechanism`` proves the leak independently of
    the bogus-value test (#53).
    """
    results = svc.search("detention", kb_name="test-kb", mode=mode, **{filter_name: valid})
    assert _ids(results) == expected_ids, (
        f"{filter_name}={valid!r} in mode={mode} returned {_ids(results)}"
    )


@pytest.mark.parametrize("mode", MODES)
def test_combined_filters_intersect(svc, mode):
    """Two filters together narrow to their intersection, in every mode."""
    results = svc.search(
        "detention", kb_name="test-kb", mode=mode, entry_type="mechanism", state="MI"
    )
    assert _ids(results) == {"mech-bypass"}

    # Contradictory pair — mechanism is MI, not LA — must be empty, not fused.
    results = svc.search(
        "detention", kb_name="test-kb", mode=mode, entry_type="mechanism", state="LA"
    )
    assert results == []


@pytest.mark.parametrize("mode", MODES)
def test_no_filter_returns_everything(svc, mode):
    """Guard against over-filtering: with no filters all three entries match."""
    results = svc.search("detention", kb_name="test-kb", mode=mode, limit=10)
    assert _ids(results) == {"mech-bypass", "theme-capture", "task-ticket"}


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
def test_kb_name_filter_is_applied_before_knn_cap(svc_db, mode, monkeypatch):
    """Other KBs cannot consume the KNN budget before a KB-scoped search."""
    import pyrite.services.embedding_service as es
    from pyrite.storage.backends import sqlite_backend

    monkeypatch.setattr(sqlite_backend, "_SQLITE_VEC_MAX_K", 8)
    svc_db.register_kb("other-kb", KBType.RESEARCH, "/tmp/other-kb")
    embedder = es.EmbeddingService(svc_db)
    # Exact-query vectors from another KB rank ahead of the test-kb entries.
    # Without filtering inside KNN, these unrelated rows consume the cap and
    # the outer KB check returns no result.
    for index in range(20):
        entry_id = f"other-kb-entry-{index}"
        svc_db.upsert_entry(
            {
                "id": entry_id,
                "kb_name": "other-kb",
                "entry_type": "mechanism",
                "title": "detention",
                "summary": "unrelated knowledge base candidate",
                "body": "detention accountability",
                "tags": [],
                "sources": [],
                "links": [],
            }
        )
        svc_db.backend.upsert_embedding(entry_id, "other-kb", embedder.embed_text("detention"))

    # A test-kb entry the keyword leg cannot find ("detention" is nowhere in it)
    # and the vector leg ranks after all 20 other-kb rows: only the semantic
    # leg can return it, so hybrid mode cannot pass on keyword hits alone.
    svc_db.upsert_entry(
        {
            "id": "remote-target",
            "kb_name": "test-kb",
            "entry_type": "mechanism",
            "title": "Remote evidence",
            "summary": "semantic-only",
            "body": "unrelated wording",
            "tags": [],
            "sources": [],
            "links": [],
        }
    )
    far = embedder.embed_text("detention")
    far[0] += 0.3
    svc_db.backend.upsert_embedding("remote-target", "test-kb", far)

    results = SearchService(svc_db).search("detention", kb_name="test-kb", mode=mode, limit=10)
    assert "remote-target" in {r["id"] for r in results}, (
        f"mode={mode} let another KB exhaust the KNN budget"
    )
    assert all(row["kb_name"] == "test-kb" for row in results), f"mode={mode} leaked another KB"


def _fill_cap_with_other_kb(svc_db, count=20):
    """``count`` rows of another KB on the query's exact vector (distance 0)."""
    import pyrite.services.embedding_service as es

    embedder = es.EmbeddingService(svc_db)
    svc_db.register_kb("other-kb", KBType.RESEARCH, "/tmp/other-kb")
    for index in range(count):
        entry_id = f"other-kb-entry-{index}"
        svc_db.upsert_entry(
            {
                "id": entry_id,
                "kb_name": "other-kb",
                "entry_type": "mechanism",
                "title": "detention",
                "summary": "unreadable knowledge base candidate",
                "body": "detention accountability",
                "tags": [],
                "sources": [],
                "links": [],
            }
        )
        svc_db.backend.upsert_embedding(entry_id, "other-kb", embedder.embed_text("detention"))
    return embedder


def _add_far_targets(svc_db, embedder, count=4):
    """``count`` test-kb needles at increasing distance, no keyword overlap with the query."""
    for index in range(count):
        entry_id = f"far-target-{index}"
        svc_db.upsert_entry(
            {
                "id": entry_id,
                "kb_name": "test-kb",
                "entry_type": "needle",
                "title": f"Remote evidence {index}",
                "summary": "semantic-only",
                "body": "unrelated wording",
                "tags": [],
                "sources": [],
                "links": [],
            }
        )
        vec = embedder.embed_text("detention")
        vec[index] += 0.1 * (index + 1)
        svc_db.backend.upsert_embedding(entry_id, "test-kb", vec)


def test_scoped_caller_never_sees_unreadable_rows_and_they_do_not_fill_the_cap(svc_db, monkeypatch):
    """A caller scoped to ``test-kb``: other-kb rows never appear, and (with the KB
    named) they are out of the KNN, so they cannot use up its budget.

    Limit, stated rather than fixed: a scoped caller who names *no* ``kb_name``
    still has the readable-KB check applied after the KNN (``_restrict``), so
    unreadable rows can fill the cap and the search comes back short (#194
    follow-up). The never-appear half holds either way.
    """
    from pyrite.storage.backends import sqlite_backend

    monkeypatch.setattr(sqlite_backend, "_SQLITE_VEC_MAX_K", 8)
    embedder = _fill_cap_with_other_kb(svc_db)
    _add_far_targets(svc_db, embedder)

    for mode in ("semantic", "hybrid"):
        results = SearchService(svc_db).search(
            "detention",
            kb_name="test-kb",
            kb_names={"test-kb"},
            entry_type="needle",
            mode=mode,
            limit=4,
        )
        assert _ids(results) == {f"far-target-{i}" for i in range(4)}, f"mode={mode}"
        assert {r["kb_name"] for r in results} == {"test-kb"}, f"mode={mode} leaked a KB"

    unnamed = SearchService(svc_db).search(
        "detention", kb_names={"test-kb"}, mode="semantic", limit=10
    )
    assert all(r["kb_name"] == "test-kb" for r in unnamed), "an unreadable KB's row appeared"


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
def test_offset_and_limit_page_through_filtered_rows_beyond_the_cap(svc_db, monkeypatch, mode):
    """Pages of a filtered search are disjoint, ordered, and complete past the cap."""
    from pyrite.storage.backends import sqlite_backend

    monkeypatch.setattr(sqlite_backend, "_SQLITE_VEC_MAX_K", 8)
    embedder = _fill_cap_with_other_kb(svc_db)
    _add_far_targets(svc_db, embedder)
    svc = SearchService(svc_db)

    def page(offset):
        return [
            r["id"]
            for r in svc.search(
                "detention",
                kb_name="test-kb",
                entry_type="needle",
                mode=mode,
                limit=2,
                offset=offset,
            )
        ]

    first, second, beyond = page(0), page(2), page(4)
    assert first == ["far-target-0", "far-target-1"]
    assert second == ["far-target-2", "far-target-3"]
    assert beyond == []


def test_semantic_leg_alone_honours_filters(svc_db):
    """The vector leg itself filters — not just the service that fuses it.

    Pinned at the backend boundary so a future caller of ``search_semantic``
    cannot reintroduce the leak by bypassing SearchService.
    """
    embedding = _StubEmbedder().embed_text("detention")
    rows = svc_db.backend.search_semantic(
        embedding, kb_name="test-kb", limit=10, entry_type="mechanism"
    )
    assert {r["id"] for r in rows} == {"mech-bypass"}

    rows = svc_db.backend.search_semantic(
        embedding, kb_name="test-kb", limit=10, entry_type="zzz-not-a-real-type"
    )
    assert rows == []


def test_hybrid_filtered_semantic_leg_fills_limit_past_knn_cap(svc_db, monkeypatch):
    """The filtered vector leg finds matches past nearer keyword distractors."""
    from pyrite.storage.backends import sqlite_backend

    monkeypatch.setattr(sqlite_backend, "_SQLITE_VEC_MAX_K", 8)
    embedder = _StubEmbedder()

    # These rows match the keyword query but not the filter, and occupy the
    # entire initial KNN budget on the unfixed implementation.
    for i in range(20):
        entry_id = f"hybrid-distractor-{i}"
        svc_db.upsert_entry(
            {
                "id": entry_id,
                "kb_name": "test-kb",
                "entry_type": "note",
                "title": f"Detention distractor {i}",
                "summary": "detention keyword result",
                "body": "detention unrelated result",
                "tags": [],
                "sources": [],
                "links": [],
                "metadata": {},
            }
        )
        # Exactly the query's vector: distance 0, ahead of every target. (The
        # stub's per-text nudges would tie with the targets and let them in.)
        svc_db.backend.upsert_embedding(entry_id, "test-kb", embedder.embed_text("detention"))

    # These satisfy the filter and semantic leg, but deliberately do not
    # match the keyword, so only the hybrid semantic leg can return them.
    for i in range(3):
        entry_id = f"hybrid-target-{i}"
        svc_db.upsert_entry(
            {
                "id": entry_id,
                "kb_name": "test-kb",
                "entry_type": "needle",
                "title": f"Remote evidence item {i}",
                "summary": "semantic-only target",
                "body": "semantic target body",
                "tags": [],
                "sources": [],
                "links": [],
                "metadata": {},
            }
        )
        far = embedder.embed_text("detention")
        far[i] += 0.3
        svc_db.backend.upsert_embedding(entry_id, "test-kb", far)

    results = SearchService(svc_db).search(
        "detention", kb_name="test-kb", mode="hybrid", entry_type="needle", limit=2
    )
    assert len(results) == 2
    assert all(row["id"].startswith("hybrid-target-") for row in results)


def _with_backend(db, **overrides):
    """Give ``db`` a backend that is its own, with ``overrides`` as class members.

    A different backend is what these tests model, so they hand the database
    one (a subclass instance sharing the live connection) instead of patching
    the shipped class. Nothing in `pyrite.storage` is patched.
    """
    backend = db.backend
    variant = type(type(backend).__name__ + "Variant", (type(backend),), overrides)
    other = variant.__new__(variant)
    other.__dict__.update(backend.__dict__)
    db._backend = other
    return other


def _undeclare_filtered_semantic(db):
    """Model a backend whose vector leg cannot honour filters.

    The service asks the backend's declared capability set, so that is what a
    stand-in must change. Raising ``TypeError`` from ``search_semantic`` — what
    an earlier draft of these tests did — no longer models anything: it is a
    genuine bug, and the service is now required to let it through.
    """
    from pyrite.storage.backends.capabilities import BackendCapability

    reduced = frozenset(set(type(db.backend).capabilities) - {BackendCapability.FILTERED_SEMANTIC})
    return _with_backend(db, capabilities=reduced)


# =========================================================================
# Warnings: a filter a leg cannot honour is named, never dropped silently
# =========================================================================


def test_no_warnings_when_every_filter_is_honoured(svc):
    """The happy path carries no warnings — warnings mean something was dropped."""
    warnings: list[str] = []
    svc.search(
        "detention", kb_name="test-kb", mode="hybrid", entry_type="mechanism", warnings=warnings
    )
    assert warnings == []


def test_warning_when_a_leg_cannot_honour_a_filter(svc, monkeypatch):
    """A backend whose vector leg cannot filter reports it rather than lying.

    Simulates a backend without filtered-KNN support — one that does not
    declare ``FILTERED_SEMANTIC``: the semantic leg is dropped from the fused
    set and the caller is told which filters caused it.
    """
    _undeclare_filtered_semantic(svc.db)

    warnings: list[str] = []
    results = svc.search(
        "detention", kb_name="test-kb", mode="hybrid", entry_type="mechanism", warnings=warnings
    )
    # Still correct — never entries the filter excluded.
    assert _ids(results) <= {"mech-bypass"}
    assert warnings, "a dropped semantic leg must be reported, not silent"
    assert any("entry_type" in w for w in warnings), warnings


def test_unfilterable_backend_never_leaks_in_semantic_mode(svc, monkeypatch):
    """In pure semantic mode a leg that cannot filter returns nothing, not lies.

    There is no keyword leg to fall back on, so the honest answer is zero
    results plus a warning — never the unfiltered set that caused #56.
    """
    _undeclare_filtered_semantic(svc.db)

    warnings: list[str] = []
    results = svc.search(
        "detention", kb_name="test-kb", mode="semantic", entry_type="mechanism", warnings=warnings
    )
    assert results == []
    assert any("entry_type" in w for w in warnings), warnings


@pytest.mark.parametrize(
    "filters", [{}, {"entry_type": "mechanism"}], ids=["unfiltered", "filtered"]
)
def test_a_backend_type_error_always_propagates(svc, monkeypatch, filters):
    """A ``TypeError`` from the backend is a bug, filter or no filter.

    There is no rescue left to scope: whether the vector leg can filter is a
    declared capability, checked before the call, so an exception out of the
    call itself is never evidence about capabilities. The filtered case is the
    regression — it used to be swallowed and relabelled.
    """

    def _broken(self, embedding, kb_name=None, limit=20, min_similarity=0.155, **kwargs):
        raise TypeError("a real bug in the backend")

    _with_backend(svc.db, search_semantic=_broken)

    with pytest.raises(TypeError, match="a real bug"):
        svc.search("detention", kb_name="test-kb", mode="semantic", **filters)


def test_warnings_reach_the_mcp_response(svc_db, monkeypatch):
    """``kb_search`` carries ``warnings`` when a leg was dropped, and omits the
    key entirely on the happy path (#56 acceptance 4)."""
    from pyrite.server.mcp_server import PyriteMCPServer

    from pyrite.config import PyriteConfig
    from pyrite.services.kb_service import KBService

    server = PyriteMCPServer.__new__(PyriteMCPServer)
    server._service_cache = {"search": SearchService(svc_db)}
    # kb_search reads each row's KB schema for its declared meta (#2568);
    # test-kb is in no config, so its rows come back whole.
    server.svc = KBService(PyriteConfig(knowledge_bases=[]), svc_db)

    clean = server._kb_search({"query": "detention", "kb_name": "test-kb", "mode": "hybrid"})
    assert "warnings" not in clean, clean

    _undeclare_filtered_semantic(svc_db)
    noisy = server._kb_search(
        {
            "query": "detention",
            "kb_name": "test-kb",
            "mode": "hybrid",
            "entry_type": "mechanism",
        }
    )
    assert noisy["warnings"], noisy
    assert any("entry_type" in w for w in noisy["warnings"])


# =========================================================================
# The public entry points reach the same service
# =========================================================================


@pytest.fixture
def rest_client(svc_db):
    """A TestClient whose /api/search reaches the populated index."""
    from fastapi.testclient import TestClient

    from pyrite.server.api import (
        create_app,
        get_kb_service,
        get_read_kb_service,
        get_search_service,
    )

    app = create_app()
    app.dependency_overrides[get_search_service] = lambda: SearchService(svc_db)

    class _StubKBService:
        def count_entries(self, *a, **kw):
            return len(ENTRIES)

        def resolve_kb(self, name, *, readable_kbs, require_folder=True):
            # authz asks the service to resolve the named KB (#952); this
            # stub serves one KB and names it.
            return SimpleNamespace(name=name)

    # The read-scope guard takes the read service (a read never asks the
    # landing rule).
    app.dependency_overrides[get_kb_service] = lambda: _StubKBService()
    app.dependency_overrides[get_read_kb_service] = lambda: _StubKBService()
    return TestClient(app)


def test_rest_search_endpoint_honours_type_filter_in_hybrid(rest_client):
    """GET /api/search with mode=hybrid applies ``type`` (#56 acceptance 3)."""
    client = rest_client
    resp = client.get(
        "/api/search", params={"q": "detention", "kb": "test-kb", "mode": "hybrid", "type": "theme"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert {r["id"] for r in body["results"]} == {"theme-capture"}

    resp = client.get(
        "/api/search",
        params={"q": "detention", "kb": "test-kb", "mode": "hybrid", "type": "zzz-not-a-real-type"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["results"] == []


def test_rest_search_omits_warnings_on_the_happy_path(rest_client):
    """``warnings`` is *absent* — not null — when every filter was applied.

    One convention across the three surfaces: MCP omits the key, the CLI
    prints nothing, and REST must not serialise ``"warnings": null``. The
    sentence that defines it lives in ``SearchService.search``'s docstring;
    a caller tests ``"warnings" in response``, and a null would make that
    true while meaning the opposite.
    """
    resp = rest_client.get(
        "/api/search",
        params={"q": "detention", "kb": "test-kb", "mode": "hybrid", "type": "theme"},
    )
    assert resp.status_code == 200, resp.text
    assert "warnings" not in resp.json(), resp.json()


def test_rest_search_reports_a_dropped_leg_in_warnings(rest_client, svc_db, monkeypatch):
    """A filter a leg cannot honour reaches the REST caller as ``warnings``."""

    _undeclare_filtered_semantic(svc_db)

    resp = rest_client.get(
        "/api/search",
        params={"q": "detention", "kb": "test-kb", "mode": "hybrid", "type": "mechanism"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["warnings"], body
    assert any("entry_type" in w for w in body["warnings"])
    # Correct despite the dropped leg — never an entry the filter excluded.
    assert {r["id"] for r in body["results"]} <= {"mech-bypass"}


def test_cli_search_honours_type_filter_in_hybrid(cli_index, monkeypatch):
    """``pyrite search --type`` applies in hybrid mode (#53 acceptance 3)."""
    import json
    from unittest.mock import patch

    from typer.testing import CliRunner

    from pyrite.cli import app

    config, _index_path = cli_index
    runner = CliRunner()
    with patch("pyrite.cli.search_commands.load_config", return_value=config):
        result = runner.invoke(
            app,
            [
                "search",
                "detention",
                "-k",
                "test-kb",
                "-m",
                "hybrid",
                "--type",
                "theme",
                "--format",
                "json",
            ],
        )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert {r["id"] for r in payload["results"]} == {"theme-capture"}

    with patch("pyrite.cli.search_commands.load_config", return_value=config):
        result = runner.invoke(
            app,
            [
                "search",
                "detention",
                "-k",
                "test-kb",
                "-m",
                "hybrid",
                "--type",
                "zzz-not-a-real-type",
                "--format",
                "json",
            ],
        )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["results"] == []


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
@pytest.mark.parametrize(
    ("type_flags", "expected_ids"),
    [
        (["--type", "mechanism", "--type", "theme"], {"mech-bypass", "theme-capture"}),
        (["--exclude-type", "task"], {"mech-bypass", "theme-capture"}),
        (
            ["--type", "mechanism", "--type", "theme", "--exclude-type", "theme"],
            {"mech-bypass"},
        ),
    ],
    ids=["include", "exclude", "both"],
)
def test_cli_search_honours_repeated_and_excluded_type_filters_across_vector_modes(
    cli_world, stub_embeddings, mode, type_flags, expected_ids
):
    """#627: type filters traverse real config loading and SQLite/vector search."""
    import json

    world = cli_world()
    if not world.db.vec_available:
        pytest.skip("sqlite-vec not available")
    _populate(world.db)
    result = world.cli(
        "search",
        "detention",
        "-k",
        "test-kb",
        "-m",
        mode,
        *type_flags,
        "--format",
        "json",
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert {r["id"] for r in payload["results"]} == expected_ids


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
def test_type_lists_and_exclusions_are_selective_inside_knn_without_kb_name(
    svc_db, monkeypatch, mode
):
    """#627: ``entry_types`` and ``exclude_types`` mark the vector query selective even without ``-k``."""
    import pyrite.services.embedding_service as es
    from pyrite.storage.backends import sqlite_backend

    monkeypatch.setattr(sqlite_backend, "_SQLITE_VEC_MAX_K", 8)
    embedder = es.EmbeddingService(svc_db)
    for index in range(20):
        entry_id = f"type-distractor-{index}"
        svc_db.upsert_entry(
            {
                "id": entry_id,
                "kb_name": "test-kb",
                "entry_type": "note",
                "title": "detention",
                "summary": "unwanted type distractor",
                "body": "unrelated wording",
                "tags": [],
                "sources": [],
                "links": [],
            }
        )
        svc_db.backend.upsert_embedding(entry_id, "test-kb", embedder.embed_text("detention"))

    svc_db.upsert_entry(
        {
            "id": "type-needle",
            "kb_name": "test-kb",
            "entry_type": "needle",
            "title": "Remote evidence",
            "summary": "semantic-only",
            "body": "unrelated wording",
            "tags": [],
            "sources": [],
            "links": [],
        }
    )
    far = embedder.embed_text("detention")
    far[0] += 0.3
    svc_db.backend.upsert_embedding("type-needle", "test-kb", far)

    svc = SearchService(svc_db)
    included = svc.search("detention", mode=mode, entry_types=["needle"], limit=10)
    assert "type-needle" in _ids(included)

    excluded = svc.search(
        "detention",
        mode=mode,
        exclude_types=["note", "mechanism", "theme", "task"],
        limit=10,
    )
    assert "type-needle" in _ids(excluded)


def test_a_bug_inside_the_vector_leg_propagates_even_with_a_filter(svc, monkeypatch):
    """The dropped-leg path must be a declared capability, not a caught TypeError.

    ``_semantic_search`` wrapped the whole of ``search_similar`` — embedding the
    query, the backend call, *and* snippet generation — in ``except TypeError``.
    With a filter active, any genuine ``TypeError`` from any of those turned
    into "this backend cannot filter" and a silently empty semantic leg. Here
    the backend filters perfectly and the bug is in embedding the query: it must
    reach the caller, not be relabelled.
    """
    install_model(monkeypatch, _StubModel(error=TypeError("a real bug in the vector leg")))

    with pytest.raises(TypeError, match="a real bug in the vector leg"):
        svc.search("detention", kb_name="test-kb", mode="semantic", entry_type="mechanism")


def test_backend_without_the_capability_drops_the_leg_with_a_warning(svc, monkeypatch):
    """A backend that does not declare FILTERED_SEMANTIC is checked up front.

    No exception is raised and none is caught: the capability set says the
    vector leg cannot honour the filter, so the leg is dropped before it runs
    and the caller is told which filters cost it.
    """
    _undeclare_filtered_semantic(svc.db)

    warnings: list[str] = []
    results = svc.search(
        "detention", kb_name="test-kb", mode="semantic", entry_type="mechanism", warnings=warnings
    )
    assert results == []
    assert any("entry_type" in w for w in warnings), warnings


def test_sqlite_declares_filtered_semantic(svc):
    """The in-tree backends honour every filter on the vector leg, so they say so."""
    from pyrite.storage.backends.capabilities import BackendCapability

    assert BackendCapability.FILTERED_SEMANTIC in type(svc.db.backend).capabilities


# =========================================================================
# include_archived — the one filter that never left the keyword branch
# =========================================================================


@pytest.fixture
def archived_svc(stub_embeddings):
    """One active and one archived entry, both embedded and both FTS matches.

    ``lifecycle`` is not a column the caller filters by value; it is a default
    exclusion the keyword leg has always applied. If the vector leg does not
    apply it too, an archived entry reaches semantic and hybrid results — which
    contradicts the contract this change writes, that every filter holds on
    every leg.
    """
    import pyrite.services.embedding_service as es

    with tempfile.TemporaryDirectory() as tmpdir:
        db = PyriteDB(Path(tmpdir) / "archived.db")
        if not db.vec_available:
            db.close()
            pytest.skip("sqlite-vec not available")
        db.register_kb("test-kb", KBType.RESEARCH, "/tmp/test-kb")

        embedder = es.EmbeddingService(db)
        for entry_id, lifecycle in (("live-one", "active"), ("gone-one", "archived")):
            db.upsert_entry(
                {
                    "id": entry_id,
                    "kb_name": "test-kb",
                    "entry_type": "note",
                    "title": f"Detention note {entry_id}",
                    "summary": "a detention note",
                    "body": "detention accountability note",
                    "tags": [],
                    "sources": [],
                    "links": [],
                    "lifecycle": lifecycle,
                }
            )
            db.backend.upsert_embedding(entry_id, "test-kb", embedder.embed_text(entry_id))
        assert db.backend.has_embeddings()
        yield SearchService(db)
        db.close()


@pytest.mark.parametrize("mode", MODES)
def test_archived_entries_are_excluded_by_default_in_every_mode(archived_svc, mode):
    """The default exclusion must hold on the vector leg too (#56)."""
    results = archived_svc.search("detention", kb_name="test-kb", mode=mode, limit=10)
    assert _ids(results) == {"live-one"}, f"mode={mode} leaked an archived entry"


@pytest.mark.parametrize("mode", MODES)
def test_include_archived_returns_them_in_every_mode(archived_svc, mode):
    """Guard against over-filtering: asking for archived entries gets them."""
    results = archived_svc.search(
        "detention", kb_name="test-kb", mode=mode, limit=10, include_archived=True
    )
    assert _ids(results) == {"live-one", "gone-one"}, f"mode={mode} dropped an archived entry"


def test_semantic_leg_alone_excludes_archived(archived_svc):
    """Pinned at the backend boundary, like the other filters."""
    backend = archived_svc.db.backend
    embedding = _StubEmbedder().embed_text("detention")

    rows = backend.search_semantic(embedding, kb_name="test-kb", limit=10)
    assert {r["id"] for r in rows} == {"live-one"}

    rows = backend.search_semantic(embedding, kb_name="test-kb", limit=10, include_archived=True)
    assert {r["id"] for r in rows} == {"live-one", "gone-one"}


def test_archived_entries_do_not_consume_the_knn_cap(archived_svc, monkeypatch):
    """The default archive exclusion is applied before the vector candidate cap."""
    import pyrite.services.embedding_service as es
    from pyrite.storage.backends import sqlite_backend

    monkeypatch.setattr(sqlite_backend, "_SQLITE_VEC_MAX_K", 8)
    embedder = es.EmbeddingService(archived_svc.db)
    for index in range(20):
        entry_id = f"archived-distractor-{index}"
        archived_svc.db.upsert_entry(
            {
                "id": entry_id,
                "kb_name": "test-kb",
                "entry_type": "note",
                "title": "detention",
                "summary": "archived semantic distractor",
                "body": "detention accountability note",
                "tags": [],
                "sources": [],
                "links": [],
                "lifecycle": "archived",
            }
        )
        archived_svc.db.backend.upsert_embedding(
            entry_id, "test-kb", embedder.embed_text("detention")
        )

    results = archived_svc.search("detention", kb_name="test-kb", mode="semantic", limit=1)
    assert _ids(results) == {"live-one"}


@pytest.mark.control(
    reason="include_archived=True adds no predicate, so with kb_name alone the KNN was already "
    "unfiltered on dev; this pins that opting in still fills the page after the fix"
)
@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
def test_include_archived_entries_fill_the_knn_cap(archived_svc, monkeypatch, mode):
    """Explicitly included archived entries remain eligible at a small KNN cap."""
    import pyrite.services.embedding_service as es
    from pyrite.storage.backends import sqlite_backend

    monkeypatch.setattr(sqlite_backend, "_SQLITE_VEC_MAX_K", 8)
    embedder = es.EmbeddingService(archived_svc.db)
    for index in range(20):
        entry_id = f"archived-included-{index}"
        archived_svc.db.upsert_entry(
            {
                "id": entry_id,
                "kb_name": "test-kb",
                "entry_type": "note",
                "title": "detention",
                "summary": "archived semantic candidate",
                "body": "detention accountability note",
                "tags": [],
                "sources": [],
                "links": [],
                "lifecycle": "archived",
            }
        )
        archived_svc.db.backend.upsert_embedding(
            entry_id, "test-kb", embedder.embed_text("detention")
        )

    results = archived_svc.search(
        "detention", kb_name="test-kb", mode=mode, limit=8, include_archived=True
    )
    assert len(results) == 8, f"mode={mode} dropped explicitly included archived matches"
    assert any(row["id"] != "live-one" for row in results), f"mode={mode} omitted archived matches"


# =========================================================================
# limit validation at the service boundary
# =========================================================================


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("bad_limit", [None, -1, 0, "ten"], ids=["none", "negative", "zero", "str"])
def test_a_bad_limit_is_rejected_by_name(svc, mode, bad_limit):
    """``limit`` is validated once, at the service boundary, not by whatever
    arithmetic happens to hit it first.

    ``limit=None`` used to reach ``limit * 3`` and raise a bare ``TypeError``
    from deep inside the hybrid leg — which, with a filter active, the
    dropped-leg rescue then mislabelled as "this backend cannot filter".
    ``limit=-1`` reached SQLite and raised ``OperationalError``, surfacing as
    HTTP 400 SEARCH_FAILED. Both are the caller's mistake and should say so,
    naming the value.
    """
    with pytest.raises(ValueError, match=re.escape(repr(bad_limit))):
        svc.search("detention", kb_name="test-kb", mode=mode, limit=bad_limit)


@pytest.mark.parametrize("mode", MODES)
def test_a_good_limit_is_honoured(svc, mode):
    """Guard against over-validation: a normal limit still works everywhere."""
    results = svc.search("detention", kb_name="test-kb", mode=mode, limit=2)
    assert 0 < len(results) <= 2


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
def test_type_filter_paging_past_the_real_vector_cap_returns_an_empty_page(svc, mode):
    from pyrite.storage.backends.sqlite_backend import _SQLITE_VEC_MAX_K

    first_page = svc.search(
        "detention",
        kb_name="test-kb",
        mode=mode,
        entry_types=["mechanism", "theme"],
        exclude_types=["task"],
        limit=2,
        offset=0,
    )
    assert {row["id"] for row in first_page} == {"mech-bypass", "theme-capture"}

    rows = svc.search(
        "detention",
        kb_name="test-kb",
        mode=mode,
        entry_types=["mechanism", "theme"],
        exclude_types=["task"],
        limit=1,
        offset=_SQLITE_VEC_MAX_K + 1,
    )
    assert rows == []
