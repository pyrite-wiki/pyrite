"""Tests for AI endpoints: summarize, auto-tag, suggest-links, chat.

All tests use a mock LLM service — no real API calls.
Uses shared fixtures from conftest.py.
"""

import asyncio
import json
import time
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from starlette.testclient import TestClient

from pyrite.server.api import create_app, get_config, get_db, get_index_mgr


class MockLLMService:
    """Mock LLM service for testing AI endpoints."""

    def __init__(self, configured=True, complete_response="Mock response", stream_tokens=None):
        self._configured = configured
        self._complete_response = complete_response
        self._stream_tokens = stream_tokens or ["Hello", " world"]

    def status(self):
        return {
            "configured": self._configured,
            "provider": "mock",
            "model": "test-model",
        }

    async def complete(self, prompt, system=None, max_tokens=1024, cache_system=False, kind="chat"):
        return self._complete_response

    async def stream(self, prompt, system=None):
        for token in self._stream_tokens:
            yield token


@pytest.fixture
def ai_env(indexed_test_env):
    """Test environment for AI endpoint tests with mock LLM."""
    config = indexed_test_env["config"]
    db = indexed_test_env["db"]
    index_mgr = indexed_test_env["index_mgr"]

    app = create_app(config)
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_index_mgr] = lambda: index_mgr
    client = TestClient(app)

    return {
        "client": client,
        "app": app,
        "config": config,
        "db": db,
    }


def _inject_llm(app, llm):
    """Override LLM service dependency."""
    from pyrite.server.api import get_llm_service

    app.dependency_overrides[get_llm_service] = lambda: llm


@pytest.fixture
def provider_app(pyrite_config):
    from pyrite.server.api import get_read_kb_service

    app = create_app(pyrite_config)
    app.dependency_overrides[get_read_kb_service] = lambda: SimpleNamespace(
        resolve_kb=lambda *args, **kwargs: None,
        get_entry=lambda *args, **kwargs: {"title": "Test entry", "body": "Summarize this."},
    )
    yield app
    app.state.pyrite_db.close()


def _inject_sync_provider(provider_app, monkeypatch, provider, block, tokens):
    from pyrite.config import Settings
    from pyrite.services.llm_service import LLMService

    llm = LLMService(Settings(ai_provider=provider, ai_model="test-model", ai_api_key="fake"))

    def create(**kwargs):
        block()
        if provider == "anthropic":
            return SimpleNamespace(content=[SimpleNamespace(text="answer")])
        if kwargs.get("stream"):
            response = MagicMock()
            response.__iter__.return_value = (
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=token))])
                for token in tokens()
            )
            response.__enter__.return_value = response
            return response
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="answer"))])

    def stream(**kwargs):
        block()
        return nullcontext(SimpleNamespace(text_stream=tokens()))

    if provider == "anthropic":
        client = SimpleNamespace(messages=SimpleNamespace(create=create, stream=stream))
        monkeypatch.setattr("anthropic.Anthropic", lambda **kwargs: client)
    else:
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr("openai.OpenAI", lambda **kwargs: client)
    _inject_llm(provider_app, llm)


@pytest.mark.api
@pytest.mark.parametrize(
    "provider", ["anthropic", "openai", "gemini", "openrouter", "ollama", "local"]
)
@pytest.mark.parametrize("operation", ["complete", "stream"])
def test_health_responds_during_provider_call(provider_app, monkeypatch, provider, operation):
    async def exercise():
        started = Event()
        health_done = Event()
        provider_done = Event()

        def block():
            started.set()
            deadline = time.monotonic() + 1
            while not health_done.is_set() and time.monotonic() < deadline:
                time.sleep(0.01)
            provider_done.set()

        _inject_sync_provider(provider_app, monkeypatch, provider, block, lambda: iter(["answer"]))
        transport = httpx.ASGITransport(app=provider_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            if operation == "complete":
                path = "/api/ai/summarize"
                payload = {"entry_id": "test-entry", "kb_name": "test-events"}
            else:
                path = "/api/ai/chat"
                payload = {"messages": [{"role": "user", "content": "?"}]}
            request = asyncio.create_task(client.post(path, json=payload))
            try:
                wait_until = time.monotonic() + 5
                while not started.is_set():
                    assert time.monotonic() < wait_until, "provider call never started"
                    await asyncio.sleep(0.01)
                health = await client.get("/health")
                assert health.status_code == 200
                assert not provider_done.is_set()
                assert not request.done()
            finally:
                health_done.set()
                response = await request
            assert response.status_code == 200
            assert "answer" in response.text

    asyncio.run(exercise())


@pytest.mark.api
@pytest.mark.parametrize("provider", ["anthropic", "openai"])
@pytest.mark.control(reason="streaming must keep yielding chunks as they arrive")
def test_chat_sends_sse_tokens_incrementally(provider_app, monkeypatch, provider):
    first_sent = Event()

    def tokens():
        yield "first"
        assert first_sent.is_set()
        yield "second"

    _inject_sync_provider(provider_app, monkeypatch, provider, lambda: None, tokens)

    async def observe_send(scope, receive, send):
        # ASGITransport buffers the body, so observe each SSE frame at ASGI send.
        async def forward(message):
            await send(message)
            if b'"content": "first"' in message.get("body", b""):
                first_sent.set()

        await provider_app(scope, receive, forward)

    async def exercise():
        transport = httpx.ASGITransport(app=observe_send)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post(
                "/api/ai/chat", json={"messages": [{"role": "user", "content": "?"}]}
            )
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        assert events == [
            {"type": "token", "content": "first"},
            {"type": "token", "content": "second"},
            {"type": "done"},
        ]

    asyncio.run(exercise())


@pytest.mark.api
class TestAISummarize:
    def test_summarize_returns_summary(self, ai_env):
        llm = MockLLMService(complete_response="This is a summary of the event.")
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/summarize",
            json={"entry_id": "2025-01-10--test-event-0", "kb_name": "test-events"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["summary"] == "This is a summary of the event."

    def test_summarize_empty_body(self, ai_env):
        """Entry with empty body returns special message."""
        # Create entry with empty body
        from pyrite.services.kb_service import KBService

        svc = KBService(ai_env["config"], ai_env["db"])
        svc.create_entry("test-events", "empty-entry", "Empty Entry", "note", body="")

        llm = MockLLMService()
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/summarize",
            json={"entry_id": "empty-entry", "kb_name": "test-events"},
        )
        assert resp.status_code == 200
        assert resp.json()["summary"] == "(No content to summarize)"

    def test_summarize_entry_not_found(self, ai_env):
        llm = MockLLMService()
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/summarize",
            json={"entry_id": "nonexistent", "kb_name": "test-events"},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"]["code"] == "NOT_FOUND"

    def test_summarize_ai_not_configured(self, ai_env):
        llm = MockLLMService(configured=False)
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/summarize",
            json={"entry_id": "2025-01-10--test-event-0", "kb_name": "test-events"},
        )
        assert resp.status_code == 503
        assert resp.json()["detail"]["code"] == "AI_NOT_CONFIGURED"

    def test_summarize_llm_error(self, ai_env):
        """LLM exception returns 500 with AI_ERROR code."""
        llm = MockLLMService()
        llm.complete = AsyncMock(side_effect=RuntimeError("Provider timeout"))
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/summarize",
            json={"entry_id": "2025-01-10--test-event-0", "kb_name": "test-events"},
        )
        assert resp.status_code == 500
        assert resp.json()["detail"]["code"] == "AI_ERROR"


@pytest.mark.api
class TestAIAutoTag:
    def test_auto_tag_returns_suggestions(self, ai_env):
        tags_json = json.dumps(
            [
                {"name": "policy", "is_new": False, "reason": "Content about policy"},
                {"name": "executive-order", "is_new": True, "reason": "Mentions executive orders"},
            ]
        )
        llm = MockLLMService(complete_response=tags_json)
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/auto-tag",
            json={"entry_id": "2025-01-10--test-event-0", "kb_name": "test-events"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["suggested_tags"]) == 2
        assert data["suggested_tags"][0]["name"] == "policy"
        assert data["suggested_tags"][1]["is_new"] is True

    def test_auto_tag_strips_markdown_code_blocks(self, ai_env):
        """JSON wrapped in ```json ... ``` is parsed correctly."""
        wrapped = '```json\n[{"name": "test", "is_new": false, "reason": "r"}]\n```'
        llm = MockLLMService(complete_response=wrapped)
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/auto-tag",
            json={"entry_id": "2025-01-10--test-event-0", "kb_name": "test-events"},
        )
        assert resp.status_code == 200
        assert len(resp.json()["suggested_tags"]) == 1

    def test_auto_tag_non_json_returns_empty(self, ai_env):
        """Non-JSON LLM response returns empty suggestions."""
        llm = MockLLMService(complete_response="I can't generate tags right now.")
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/auto-tag",
            json={"entry_id": "2025-01-10--test-event-0", "kb_name": "test-events"},
        )
        assert resp.status_code == 200
        assert resp.json()["suggested_tags"] == []

    def test_auto_tag_entry_not_found(self, ai_env):
        llm = MockLLMService()
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/auto-tag",
            json={"entry_id": "nonexistent", "kb_name": "test-events"},
        )
        assert resp.status_code == 404


@pytest.mark.api
class TestAISuggestLinks:
    def test_suggest_links_returns_suggestions(self, ai_env):
        """When search finds related entries, LLM suggestions are returned."""
        from pyrite.server.api import get_search_service

        links_json = json.dumps(
            [
                {
                    "target_id": "2025-01-11--test-event-1",
                    "target_title": "Test Event 1",
                    "reason": "Related event",
                },
            ]
        )
        llm = MockLLMService(complete_response=links_json)
        _inject_llm(ai_env["app"], llm)

        mock_svc = MagicMock()
        mock_svc.search.return_value = [
            {
                "id": "2025-01-11--test-event-1",
                "title": "Test Event 1",
                "entry_type": "event",
                "snippet": "immigration",
            },
            {
                "id": "2025-01-12--test-event-2",
                "title": "Test Event 2",
                "entry_type": "event",
                "snippet": "immigration",
            },
        ]
        ai_env["app"].dependency_overrides[get_search_service] = lambda: mock_svc

        resp = ai_env["client"].post(
            "/api/ai/suggest-links",
            json={"entry_id": "2025-01-10--test-event-0", "kb_name": "test-events"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["suggestions"]) == 1
        assert data["suggestions"][0]["target_id"] == "2025-01-11--test-event-1"
        assert data["suggestions"][0]["target_kb"] == "test-events"

    def test_suggest_links_no_related_returns_empty(self, ai_env):
        """When search finds no related entries, returns empty suggestions."""
        from pyrite.server.api import get_search_service

        llm = MockLLMService()
        _inject_llm(ai_env["app"], llm)

        mock_svc = MagicMock()
        mock_svc.search.return_value = []
        ai_env["app"].dependency_overrides[get_search_service] = lambda: mock_svc

        resp = ai_env["client"].post(
            "/api/ai/suggest-links",
            json={"entry_id": "2025-01-10--test-event-0", "kb_name": "test-events"},
        )
        assert resp.status_code == 200
        assert resp.json()["suggestions"] == []

    def test_suggest_links_non_json_returns_empty(self, ai_env):
        from pyrite.server.api import get_search_service

        llm = MockLLMService(complete_response="Not valid JSON")
        _inject_llm(ai_env["app"], llm)

        mock_svc = MagicMock()
        mock_svc.search.return_value = [
            {
                "id": "2025-01-11--test-event-1",
                "title": "Test Event 1",
                "entry_type": "event",
                "snippet": "x",
            },
        ]
        ai_env["app"].dependency_overrides[get_search_service] = lambda: mock_svc

        resp = ai_env["client"].post(
            "/api/ai/suggest-links",
            json={"entry_id": "2025-01-10--test-event-0", "kb_name": "test-events"},
        )
        assert resp.status_code == 200
        assert resp.json()["suggestions"] == []

    def test_suggest_links_filters_invalid_items(self, ai_env):
        """Items without target_id are filtered out."""
        from pyrite.server.api import get_search_service

        links_json = json.dumps(
            [
                {"target_id": "2025-01-11--test-event-1", "target_title": "Valid", "reason": "ok"},
                {"no_id": True},
                "not a dict",
            ]
        )
        llm = MockLLMService(complete_response=links_json)
        _inject_llm(ai_env["app"], llm)

        mock_svc = MagicMock()
        mock_svc.search.return_value = [
            {
                "id": "2025-01-11--test-event-1",
                "title": "Test Event 1",
                "entry_type": "event",
                "snippet": "x",
            },
        ]
        ai_env["app"].dependency_overrides[get_search_service] = lambda: mock_svc

        resp = ai_env["client"].post(
            "/api/ai/suggest-links",
            json={"entry_id": "2025-01-10--test-event-0", "kb_name": "test-events"},
        )
        assert resp.status_code == 200
        assert len(resp.json()["suggestions"]) == 1

    def test_suggest_links_entry_not_found(self, ai_env):
        llm = MockLLMService()
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/suggest-links",
            json={"entry_id": "nonexistent", "kb_name": "test-events"},
        )
        assert resp.status_code == 404

    @pytest.mark.control(reason="pre-existing; only its docstring changed, for #431's word rule")
    def test_suggest_links_empty_title_skips_search(self, ai_env):
        """A title with no word to search on (build_suggest_query drops single
        characters and lowercase stop words, and drops a whole term that would
        push the OR-joined query over the search cap) has nothing to search --
        an empty query is not "no query", so suggest-links must not run
        search at all, rather than ask the backend to special-case it.
        Covers both the "too short" case and #414's original "title clips to
        empty" case (a title so long a single unbroken token can't fit the
        cap even quoted).
        """
        from pyrite.services.kb_service import KBService
        from pyrite.server.api import get_search_service
        from pyrite.services.search_service import MAX_SEARCH_QUERY_LENGTH

        svc = KBService(ai_env["config"], ai_env["db"])
        long_quoted_title = '"' + "x" * (MAX_SEARCH_QUERY_LENGTH + 100)
        svc.create_entry("test-events", "blank-title-entry", long_quoted_title, "note", body="x")

        llm = MockLLMService()
        _inject_llm(ai_env["app"], llm)

        mock_svc = MagicMock()
        ai_env["app"].dependency_overrides[get_search_service] = lambda: mock_svc

        resp = ai_env["client"].post(
            "/api/ai/suggest-links",
            json={"entry_id": "blank-title-entry", "kb_name": "test-events"},
        )
        assert resp.status_code == 200
        assert resp.json()["suggestions"] == []
        mock_svc.search.assert_not_called()

    @pytest.mark.control(reason="pre-existing; only its docstring changed, for #431's word rule")
    def test_suggest_links_short_title_skips_search(self, ai_env):
        """A title of single characters (dropped by build_suggest_query) also
        has nothing to search.
        """
        from pyrite.services.kb_service import KBService
        from pyrite.server.api import get_search_service

        svc = KBService(ai_env["config"], ai_env["db"])
        svc.create_entry("test-events", "short-title-entry", "Q&A", "note", body="x")

        llm = MockLLMService()
        _inject_llm(ai_env["app"], llm)

        mock_svc = MagicMock()
        ai_env["app"].dependency_overrides[get_search_service] = lambda: mock_svc

        resp = ai_env["client"].post(
            "/api/ai/suggest-links",
            json={"entry_id": "short-title-entry", "kb_name": "test-events"},
        )
        assert resp.status_code == 200
        assert resp.json()["suggestions"] == []
        mock_svc.search.assert_not_called()

    def test_suggest_links_on_an_fts5_unfriendly_title_does_not_500(self, ai_env):
        """A title an ordinary editor would type -- quotes, AND, a hyphen --
        must not make suggest-links fail. This runs the real SearchService
        against real SQLite FTS5 (no mock): the endpoint passes the title
        straight to search() today, and the title's own punctuation is
        exactly what SQLite reads as query syntax it can't parse. See #361
        ("pre-push selection") and the round-2 cold read on #414/#428.
        """
        from pyrite.services.kb_service import KBService

        svc = KBService(ai_env["config"], ai_env["db"])
        svc.create_entry(
            "test-events",
            "big-lie-entry",
            'The "Big Lie" and e-mail',
            "note",
            body="x",
        )

        llm = MockLLMService()
        _inject_llm(ai_env["app"], llm)

        resp = ai_env["client"].post(
            "/api/ai/suggest-links",
            json={"entry_id": "big-lie-entry", "kb_name": "test-events"},
        )
        assert resp.status_code == 200, resp.json()
        assert resp.json()["suggestions"] == []

    def test_suggest_links_query_syntax_error_is_not_500(self, ai_env):
        """A title whose search (hybrid, then the keyword retry) both raise
        QuerySyntaxError must not surface as a raw 500 -- the same syntax
        problem MCP/CLI already report as QUERY_SYNTAX (see #361: a title
        like "pre-push selection" hits this today).
        """
        from pyrite.exceptions import QuerySyntaxError
        from pyrite.server.api import get_search_service

        llm = MockLLMService()
        _inject_llm(ai_env["app"], llm)

        mock_svc = MagicMock()
        mock_svc.search.side_effect = QuerySyntaxError("no such column: push")
        ai_env["app"].dependency_overrides[get_search_service] = lambda: mock_svc

        resp = ai_env["client"].post(
            "/api/ai/suggest-links",
            json={"entry_id": "2025-01-10--test-event-0", "kb_name": "test-events"},
        )
        assert resp.status_code != 500
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "QUERY_SYNTAX"

    def test_suggest_links_query_syntax_error_skips_the_keyword_retry(self, ai_env):
        """A syntax error is deterministic -- the keyword-mode retry the bare
        except clause runs for other failures would fail identically, so it
        must not even be attempted (same rationale as MCP's and the CLI's
        QuerySyntaxError handling). Proven by a mock that would happily
        return results on the retry, if it were called.
        """
        from pyrite.exceptions import QuerySyntaxError
        from pyrite.server.api import get_search_service

        llm = MockLLMService()
        _inject_llm(ai_env["app"], llm)

        mock_svc = MagicMock()
        mock_svc.search.side_effect = [
            QuerySyntaxError("no such column: push"),
            [{"id": "x", "title": "t", "entry_type": "note", "snippet": "s"}],
        ]
        ai_env["app"].dependency_overrides[get_search_service] = lambda: mock_svc

        resp = ai_env["client"].post(
            "/api/ai/suggest-links",
            json={"entry_id": "2025-01-10--test-event-0", "kb_name": "test-events"},
        )
        assert resp.status_code == 400
        assert mock_svc.search.call_count == 1


@pytest.mark.api
class TestAIChat:
    def test_chat_streams_tokens(self, ai_env):
        llm = MockLLMService(stream_tokens=["Token1", " Token2"])
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/chat",
            json={
                "messages": [{"role": "user", "content": "Tell me about immigration"}],
                "kb": "test-events",
            },
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")

        # Parse SSE events
        events = []
        for line in resp.text.strip().split("\n"):
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))

        # Should have token events + sources + done
        token_events = [e for e in events if e["type"] == "token"]
        assert len(token_events) == 2
        assert token_events[0]["content"] == "Token1"
        assert token_events[1]["content"] == " Token2"

        done_events = [e for e in events if e["type"] == "done"]
        assert len(done_events) == 1

    def test_chat_includes_sources(self, ai_env):
        llm = MockLLMService(stream_tokens=["Answer"])
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/chat",
            json={
                "messages": [{"role": "user", "content": "immigration policy"}],
                "kb": "test-events",
            },
        )
        events = []
        for line in resp.text.strip().split("\n"):
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))

        source_events = [e for e in events if e["type"] == "sources"]
        # Should have sources since we indexed events about immigration
        assert len(source_events) == 1
        assert isinstance(source_events[0]["entries"], list)

    def test_chat_no_messages_returns_400(self, ai_env):
        llm = MockLLMService()
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/chat",
            json={"messages": [], "kb": "test-events"},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "INVALID_REQUEST"

    def test_chat_ai_not_configured(self, ai_env):
        llm = MockLLMService(configured=False)
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/chat",
            json={
                "messages": [{"role": "user", "content": "hello"}],
                "kb": "test-events",
            },
        )
        assert resp.status_code == 503

    def test_chat_with_entry_context(self, ai_env):
        """Chat with entry_id includes entry in context."""
        llm = MockLLMService(stream_tokens=["Response"])
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/chat",
            json={
                "messages": [{"role": "user", "content": "Summarize this"}],
                "kb": "test-events",
                "entry_id": "2025-01-10--test-event-0",
            },
        )
        assert resp.status_code == 200

        events = []
        for line in resp.text.strip().split("\n"):
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))

        token_events = [e for e in events if e["type"] == "token"]
        assert len(token_events) == 1

    def test_chat_with_conversation_history(self, ai_env):
        """Chat with multiple messages passes history correctly."""
        llm = MockLLMService(stream_tokens=["Follow-up"])
        _inject_llm(ai_env["app"], llm)
        resp = ai_env["client"].post(
            "/api/ai/chat",
            json={
                "messages": [
                    {"role": "user", "content": "What is immigration policy?"},
                    {"role": "assistant", "content": "Immigration policy is..."},
                    {"role": "user", "content": "Tell me more"},
                ],
                "kb": "test-events",
            },
        )
        assert resp.status_code == 200
        events = []
        for line in resp.text.strip().split("\n"):
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
        assert any(e["type"] == "done" for e in events)

    def test_chat_retrieval_skips_search_on_empty_clip(self, ai_env):
        """Same rule as suggest-links: a message that clips to "" (an
        unterminated quote past the cap) has nothing to search, so the RAG
        step must not call search() at all. Round-2 cold read on #414/#428:
        chat already survives this (the outer except swallows it), but it
        should not attempt a pointless search either.
        """
        from pyrite.server.api import get_search_service
        from pyrite.services.search_service import MAX_SEARCH_QUERY_LENGTH

        llm = MockLLMService(stream_tokens=["Answer"])
        _inject_llm(ai_env["app"], llm)

        mock_svc = MagicMock()
        ai_env["app"].dependency_overrides[get_search_service] = lambda: mock_svc

        long_unterminated_quote = '"' + "x" * (MAX_SEARCH_QUERY_LENGTH + 100)
        resp = ai_env["client"].post(
            "/api/ai/chat",
            json={
                "messages": [{"role": "user", "content": long_unterminated_quote}],
                "kb": "test-events",
            },
        )
        assert resp.status_code == 200
        mock_svc.search.assert_not_called()

    def test_chat_retrieval_skips_the_keyword_retry_on_a_syntax_error(self, ai_env):
        """A QuerySyntaxError from the hybrid search is deterministic -- the
        keyword-mode retry the bare except clause runs for other failures
        would fail identically, so it must not even be attempted. Same
        rationale as suggest-links, MCP and the CLI. Proven by a mock that
        would happily return results on the retry, if it were called.
        """
        from pyrite.exceptions import QuerySyntaxError
        from pyrite.server.api import get_search_service

        llm = MockLLMService(stream_tokens=["Answer"])
        _inject_llm(ai_env["app"], llm)

        mock_svc = MagicMock()
        mock_svc.search.side_effect = [
            QuerySyntaxError("no such column: push"),
            [{"id": "x", "kb_name": "test-events", "title": "t", "snippet": "s"}],
        ]
        ai_env["app"].dependency_overrides[get_search_service] = lambda: mock_svc

        resp = ai_env["client"].post(
            "/api/ai/chat",
            json={
                "messages": [{"role": "user", "content": "pre-push selection"}],
                "kb": "test-events",
            },
        )
        assert resp.status_code == 200
        assert mock_svc.search.call_count == 1
