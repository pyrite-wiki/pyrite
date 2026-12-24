"""Pure unit tests for search query building, classification and response contracts (#431, #668).

Split out of `tests/test_search_contract.py` so service/FTS/schema unit tests stay
in a non-driver module while surface driver tests (CLI, REST, MCP) remain in
`tests/test_search_contract.py` with production wiring.

Parsing and classification claims run against real SQLite FTS5 and real
sqlite3 exception instances (with their ``sqlite_errorcode``), not strings in
a mock.
"""

from __future__ import annotations

import sqlite3
from unittest.mock import patch

import pytest

from pyrite.exceptions import QuerySyntaxError, StorageError
from pyrite.services.access_policy import UNSCOPED
from pyrite.services.link_discovery_service import LinkDiscoveryService
from pyrite.services.search_service import MAX_SEARCH_QUERY_LENGTH, SearchService

ENGLISH = "how do pre-push hooks and CI interact?"


# ---------------------------------------------------------------------------
# Real sqlite3 errors, raised by SQLite itself
# ---------------------------------------------------------------------------


def _real_locked_error(tmp_path) -> sqlite3.OperationalError:
    """SQLITE_BUSY: a read while another connection holds an exclusive lock."""
    path = tmp_path / "locked.db"
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("CREATE TABLE t (x)")
    holder.execute("BEGIN EXCLUSIVE")
    reader = sqlite3.connect(path, timeout=0)
    try:
        reader.execute("SELECT * FROM t").fetchall()
    except sqlite3.OperationalError as exc:
        return exc
    finally:
        reader.close()
        holder.execute("ROLLBACK")
        holder.close()
    raise AssertionError("the read was not blocked")


def _real_not_a_database_error(tmp_path) -> sqlite3.DatabaseError:
    """SQLITE_NOTADB: what a corrupt index file raises."""
    path = tmp_path / "corrupt.db"
    path.write_bytes(b"this is not a sqlite database" * 64)
    con = sqlite3.connect(path)
    try:
        with pytest.raises(sqlite3.DatabaseError) as excinfo:
            con.execute("SELECT 1 FROM sqlite_master").fetchall()
    finally:
        con.close()
    # The base type, not OperationalError: the case _db_search used to miss.
    assert type(excinfo.value) is sqlite3.DatabaseError
    return excinfo.value


def _real_missing_table_error() -> sqlite3.OperationalError:
    con = sqlite3.connect(":memory:")
    try:
        con.execute("SELECT * FROM vec_entries").fetchall()
    except sqlite3.OperationalError as exc:
        return exc
    finally:
        con.close()
    raise AssertionError("the table exists")


def _fts_accepts(query: str) -> None:
    """Run ``query`` through a real FTS5 MATCH; raise if it does not parse."""
    con = sqlite3.connect(":memory:")
    try:
        con.execute("CREATE VIRTUAL TABLE t USING fts5(title, body)")
        con.execute("SELECT * FROM t WHERE t MATCH ?", (query,)).fetchall()
    finally:
        con.close()


def _raise(exc):
    def _raiser(*args, **kwargs):
        raise exc

    return _raiser


@pytest.fixture
def fake_embeddings(monkeypatch):
    """Let the semantic leg run without a model: record what it is asked for."""
    import pyrite.services.embedding_service as es
    from pyrite.services.embedding_service import EmbeddingService

    calls: list[str] = []

    def _search_similar(self, query, **kwargs):
        calls.append(query)
        return []

    monkeypatch.setattr(es, "is_available", lambda: True)
    monkeypatch.setattr(EmbeddingService, "has_embeddings", lambda self, *a, **k: True)
    monkeypatch.setattr(EmbeddingService, "search_similar", _search_similar)
    return calls


# ---------------------------------------------------------------------------
# 1. Lowercase and/or/not are plain words
# ---------------------------------------------------------------------------


class TestLowercaseOperatorsArePlainWords:
    def test_sanitized_english_parses_in_fts5(self):
        _fts_accepts(SearchService.sanitize_fts_query(ENGLISH))

    @pytest.mark.parametrize("word", ["and", "or", "not"])
    def test_a_lowercase_operator_word_does_not_switch_off_quoting(self, word):
        sanitized = SearchService.sanitize_fts_query(f"pre-push {word} ci")
        assert '"pre-push"' in sanitized
        _fts_accepts(sanitized)

    @pytest.mark.control(
        reason="uppercase operators pass through on dev too; pins that the case-sensitive check keeps them"
    )
    @pytest.mark.parametrize("op", ["AND", "OR", "NOT"])
    def test_an_uppercase_operator_still_passes_through(self, op):
        query = f'alex {op} "not-here"'
        assert SearchService.sanitize_fts_query(query) == query

    @pytest.mark.parametrize("word", ["and", "or", "not"])
    def test_relax_to_or_quotes_terms_next_to_a_lowercase_operator_word(self, word):
        relaxed = SearchService._relax_to_or(f"pre-push {word} ci")
        assert relaxed is not None
        assert '"pre-push"' in relaxed
        _fts_accepts(relaxed)

    def test_the_service_runs_it_against_the_real_index(self, indexed_test_env):
        assert isinstance(SearchService(indexed_test_env["db"]).search(ENGLISH), list)


# ---------------------------------------------------------------------------
# 2. Derived queries: short words, stop words
# ---------------------------------------------------------------------------


class TestBuildSuggestQuery:
    def test_two_letter_words_are_kept(self):
        query = LinkDiscoveryService.build_suggest_query({"title": "AI UX notes"})
        assert '"AI"' in query
        assert '"UX"' in query

    def test_lowercase_stop_words_are_dropped(self):
        query = LinkDiscoveryService.build_suggest_query({"title": "the state of it and AI"})
        assert query == '"state" OR "AI"'

    def test_an_all_caps_stop_word_is_an_acronym_and_kept(self):
        query = LinkDiscoveryService.build_suggest_query({"title": "US IT policy"})
        assert query == '"US" OR "IT" OR "policy"'

    @pytest.mark.control(
        reason="unchanged behaviour: single characters were already dropped (by the old <=2 rule)"
    )
    def test_a_nul_in_a_tag_cannot_break_the_query(self):
        """FTS5 ends a quoted string at a NUL, so a NUL inside a quoted tag is
        "unterminated string" (#437 cold read)."""
        query = LinkDiscoveryService.build_suggest_query({"title": "", "tags": ["a\x00b"]})
        assert "\x00" not in query
        _fts_accepts(query)

    def test_a_tag_that_is_only_nul_adds_nothing(self):
        assert LinkDiscoveryService.build_suggest_query({"title": "", "tags": ["\x00"]}) == ""

    def test_single_letters_are_still_dropped(self):
        assert LinkDiscoveryService.build_suggest_query({"title": "Q&A"}) == ""


# ---------------------------------------------------------------------------
# 3. The semantic leg is given the text, not the OR query (service unit cases)
# ---------------------------------------------------------------------------


class TestSemanticLegText:
    def test_search_passes_semantic_query_to_the_vector_leg(
        self, indexed_test_env, fake_embeddings
    ):
        svc = SearchService(indexed_test_env["db"])
        svc.search('"border" OR "policy"', semantic_query="border policy", mode="hybrid")
        assert fake_embeddings == ["border policy"]

    def test_semantic_mode_uses_it_too(self, indexed_test_env, fake_embeddings):
        svc = SearchService(indexed_test_env["db"])
        svc.search('"border" OR "policy"', semantic_query="border policy", mode="semantic")
        assert fake_embeddings == ["border policy"]

    @pytest.mark.control(
        reason="the default is unchanged: without semantic_query both legs get the query, as on dev"
    )
    def test_without_it_both_legs_get_the_query(self, indexed_test_env, fake_embeddings):
        SearchService(indexed_test_env["db"]).search("border policy", mode="hybrid")
        assert fake_embeddings == ["border policy"]

    def test_an_over_long_semantic_query_is_refused(self, indexed_test_env):
        from pyrite.exceptions import QueryTooLongError

        with pytest.raises(QueryTooLongError):
            SearchService(indexed_test_env["db"]).search(
                "x", semantic_query="y" * (MAX_SEARCH_QUERY_LENGTH + 1), mode="hybrid"
            )

    @pytest.mark.control(
        reason="semantic mode already embedded title+summary on dev; pins that the keyword/semantic split keeps it (mutation G11b)"
    )
    def test_discover_neighbors_semantic_embeds_title_and_summary(
        self, indexed_test_env, fake_embeddings
    ):
        from pyrite.services.kb_service import KBService

        config, db = indexed_test_env["config"], indexed_test_env["db"]
        KBService(config, db).create_entry(
            "test-events", "sem", "Border (policy", "note", body="x", summary="A summary"
        )
        LinkDiscoveryService(config, db).discover_neighbors(
            "sem", "test-events", mode="semantic", readable_kbs=UNSCOPED
        )
        assert fake_embeddings == ["Border (policy A summary"]

    def test_discover_neighbors_embeds_tags_as_text_when_there_is_no_title(
        self, indexed_test_env, fake_embeddings
    ):
        """An indexed entry with no title (create_entry refuses one, a file on
        disk need not) still has tags: the semantic leg embeds them as words,
        not as the OR-joined keyword query."""
        from pyrite.services.kb_service import KBService

        config, db = indexed_test_env["config"], indexed_test_env["db"]
        entry = {"id": "tagged", "title": "", "summary": "", "tags": ["border", "asylum-policy"]}
        with patch.object(KBService, "get_entry", return_value=entry):
            LinkDiscoveryService(config, db).discover_neighbors(
                "tagged", "test-events", mode="hybrid", readable_kbs=UNSCOPED
            )
        assert fake_embeddings == ["border asylum-policy"]

    def test_discover_neighbors_hybrid_parses_and_embeds_the_title(
        self, indexed_test_env, fake_embeddings
    ):
        from pyrite.services.kb_service import KBService

        config, db = indexed_test_env["config"], indexed_test_env["db"]
        title = 'The "Big Lie and e-mail'
        KBService(config, db).create_entry("test-events", "big-lie", title, "note", body="x")
        LinkDiscoveryService(config, db).discover_neighbors(
            "big-lie", "test-events", mode="hybrid", readable_kbs=UNSCOPED
        )
        assert fake_embeddings == [title]


# ---------------------------------------------------------------------------
# 4. Classification: whose fault, and is it retryable (service unit cases)
# ---------------------------------------------------------------------------


class TestClassification:
    def test_a_quoted_dotted_column_filter_is_the_callers_fault(self, indexed_test_env):
        with pytest.raises(QuerySyntaxError):
            SearchService(indexed_test_env["db"]).search('x AND "a.b":y')

    def test_a_missing_column_the_query_does_not_name_is_storage(self):
        from pyrite.services.search_service import _looks_like_query_syntax_error

        assert not _looks_like_query_syntax_error("no such column: e.fips", "fips AND x")
        assert not _looks_like_query_syntax_error("no such column: fips", "hello AND x")
        assert _looks_like_query_syntax_error("no such column: party", "a AND third-party")
        # A whole token or a separator-delimited piece, not any substring.
        assert not _looks_like_query_syntax_error("no such column: fips", "fipsy AND x")
        assert not _looks_like_query_syntax_error("no such column: fips", "e.fips AND x")
        # An empty name would match between any two separators.
        assert not _looks_like_query_syntax_error("no such column: ", "a  b")

    def test_corruption_is_a_storage_error(self, indexed_test_env, tmp_path, monkeypatch):
        db = indexed_test_env["db"]
        monkeypatch.setattr(db, "search", _raise(_real_not_a_database_error(tmp_path)))
        with pytest.raises(StorageError) as excinfo:
            SearchService(db).search("hello")
        assert excinfo.value.retryable is False

    def test_a_semantic_leg_failure_is_a_storage_error(self, indexed_test_env, monkeypatch):
        import pyrite.services.embedding_service as es
        from pyrite.services.embedding_service import EmbeddingService

        monkeypatch.setattr(es, "is_available", lambda: True)
        monkeypatch.setattr(EmbeddingService, "has_embeddings", lambda self, *a, **k: True)
        monkeypatch.setattr(EmbeddingService, "search_similar", _raise(_real_missing_table_error()))
        with pytest.raises(StorageError):
            SearchService(indexed_test_env["db"]).search("hello", mode="semantic")

    def test_a_semantic_leg_lock_is_retryable(self, indexed_test_env, tmp_path, monkeypatch):
        import pyrite.services.embedding_service as es
        from pyrite.services.embedding_service import EmbeddingService

        monkeypatch.setattr(es, "is_available", lambda: True)
        monkeypatch.setattr(
            EmbeddingService, "has_embeddings", _raise(_real_locked_error(tmp_path))
        )
        with pytest.raises(StorageError) as excinfo:
            SearchService(indexed_test_env["db"]).search("hello", mode="hybrid")
        assert "database is locked" in str(excinfo.value)
        assert excinfo.value.retryable is True


# ---------------------------------------------------------------------------
# 5. Search response assembler and schema (service/model unit cases)
# ---------------------------------------------------------------------------


class TestResponseShape:
    def test_match_is_one_of_three_values(self, indexed_test_env):
        svc = SearchService(indexed_test_env["db"])
        seen = {
            svc.search_response(query, mode="keyword")["match"]
            for query in ("immigration", "immigration zzzabsent", "zzzabsent qqqabsent")
        }
        assert seen == {"strong", "weak", "none"}

    def test_the_rest_schema_declares_every_key_the_assembler_returns(self, indexed_test_env):
        """`SearchResponse` forbids undeclared keys: a key added to the
        assembler and not to the schema fails the request, it is not dropped."""
        from pyrite.server.schemas import SearchResponse, SearchResult

        response = SearchService(indexed_test_env["db"]).search_response(
            "immigration zzzabsent", mode="hybrid"
        )
        assert set(response) == {
            "results",
            "has_more",
            "match",
            "match_basis",
            "legs_run",
            "searched",
            "keyword_match",
            "warnings",
        }
        assert set(response) <= set(SearchResponse.model_fields)
        assert SearchResponse.model_config.get("extra") == "forbid"
        assert {"similarity", "legs"} <= set(SearchResult.model_fields)
        with pytest.raises(ValueError):
            SearchResponse(
                query="q",
                count=0,
                results=[],
                match="none",
                match_basis="",
                legs_run=[],
                searched=[],
                new_key=1,
            )

    @pytest.mark.control(reason="search() keeps its return type for the internal callers")
    def test_search_itself_still_returns_a_list_of_rows(self, indexed_test_env):
        """The internal callers (chat retrieval, link suggestions, the UI,
        plugins) read rows; the verdict is `search_response`'s."""
        rows = SearchService(indexed_test_env["db"]).search("immigration")
        assert isinstance(rows, list) and rows and "match" not in rows[0]

    def test_link_discovery_scores_a_vector_row_by_its_similarity(
        self, indexed_test_env, monkeypatch
    ):
        """It read `1 - distance / 2`, which is neither backend's cosine."""
        import pyrite.services.embedding_service as es
        from pyrite.services.embedding_service import EmbeddingService

        row = {
            "id": "event-1",
            "kb_name": "test-events",
            "title": "t",
            "entry_type": "event",
            "snippet": "s",
            "distance": 1.077,
            "similarity": 0.42,
        }
        monkeypatch.setattr(es, "is_available", lambda: True)
        monkeypatch.setattr(EmbeddingService, "has_embeddings", lambda self, *a, **k: True)
        monkeypatch.setattr(EmbeddingService, "search_similar", lambda self, q, **kw: [dict(row)])
        config, db = indexed_test_env["config"], indexed_test_env["db"]
        from pyrite.services.kb_service import KBService

        KBService(config, db).create_entry("test-events", "probe", "Probe title", "note", body="x")
        found = LinkDiscoveryService(config, db).discover_neighbors(
            "probe", "test-events", mode="semantic", readable_kbs=UNSCOPED
        )
        assert [(c["id"], c["score"]) for c in found] == [("event-1", 0.42)]
