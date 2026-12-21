"""Every MCP request kind passes through one dispatch seam.

The property: every request handler the SDK server registers -- tools,
prompts, resources, and the registry listings -- runs through
``PyriteMCPServer._run_in_seam``. The seam applies the per-client rate limit
and binds the acting context (``acting_as``, ``local_process``,
``read_grant``) for the call. The prompts and resources that embed entry
bodies apply the ADR-0034 bounds the matching tools apply.

The structural tests enumerate ``sdk.request_handlers`` as the SDK built it,
so a request kind registered later is held to the seam without this file
naming it first: a kind with no request below fails, and so does one whose
handler does not enter the seam.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import typing
from pathlib import Path

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.server.mcp_server import PyriteMCPServer
from pyrite.services.access_policy import Principal
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB

PUBLIC, PRIVATE = "public-kb", "private-kb"
LONG = "abcdefghij" * 3000  # 30,000 characters: past the default chunk and the ceiling
MANY = 8  # entries of LONG in one KB: 240,000 characters, past the response budget

#: The listing kinds the seam does not charge to the rate limiter. Each is
#: served from the server's in-memory registry, and the SDK's own
#: ``tools/call`` handler issues ``tools/list`` internally. Reviewed here, by
#: hand: a kind added to the seam's exemption and not here fails.
REGISTRY_KINDS = {"tools/list", "prompts/list", "resources/list", "resources/templates/list"}


@pytest.fixture
def env():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        (tmp / PUBLIC).mkdir()
        (tmp / PRIVATE).mkdir()
        config = PyriteConfig(
            knowledge_bases=[
                KBConfig(name=PUBLIC, path=tmp / PUBLIC, kb_type="generic", default_role="read"),
                KBConfig(name=PRIVATE, path=tmp / PRIVATE, kb_type="generic", default_role="none"),
            ],
            settings=Settings(index_path=tmp / "index.db", rate_limit_read="1000/minute"),
        )
        db = PyriteDB(config.settings.index_path)
        svc = KBService(config, db)
        svc.create_entry(PUBLIC, "public-note", "Public note", "note", "zebra in the open")
        svc.create_entry(PRIVATE, "secret-note", "Secret note", "note", "zebra behind the wall")
        svc.create_entry(PUBLIC, "long-a", "Long A", "note", LONG)
        svc.create_entry(PUBLIC, "long-b", "Long B", "note", LONG)
        for i in range(MANY - 2):
            svc.create_entry(PUBLIC, f"long-{i}", f"Long {i}", "note", LONG)
        server = PyriteMCPServer(config=config, tier="read")
        try:
            yield server
        finally:
            server.close()
            db.close()


def _unwrap(eg: BaseException) -> BaseException:
    """The one leaf of the ExceptionGroups the in-memory transport wraps an
    error in as its context managers unwind."""
    while isinstance(eg, BaseExceptionGroup) and len(eg.exceptions) == 1:
        eg = eg.exceptions[0]
    return eg


def _session(sdk, scenario):
    """Run ``scenario(session)`` over a real in-memory ClientSession."""
    from mcp.shared.memory import create_connected_server_and_client_session

    async def _run():
        async with create_connected_server_and_client_session(sdk) as session:
            return await scenario(session)

    try:
        return asyncio.run(_run())
    except BaseExceptionGroup as eg:
        raise _unwrap(eg) from eg


def _method(request_type) -> str:
    """The JSON-RPC method a request type carries (its ``method`` literal)."""
    (method,) = typing.get_args(request_type.model_fields["method"].annotation)
    return method


def _request(method: str):
    """A minimal valid request for each kind the server registers. A kind
    missing here fails the structural tests: add it, and route its handler
    through the seam."""
    from mcp import types

    factories = {
        "ping": lambda: types.PingRequest(method="ping"),
        "tools/list": lambda: types.ListToolsRequest(method="tools/list"),
        "tools/call": lambda: types.CallToolRequest(
            method="tools/call",
            params=types.CallToolRequestParams(name="kb_list", arguments={}),
        ),
        "prompts/list": lambda: types.ListPromptsRequest(method="prompts/list"),
        "prompts/get": lambda: types.GetPromptRequest(
            method="prompts/get",
            params=types.GetPromptRequestParams(name="research_topic", arguments={"topic": "z"}),
        ),
        "resources/list": lambda: types.ListResourcesRequest(method="resources/list"),
        "resources/templates/list": lambda: types.ListResourceTemplatesRequest(
            method="resources/templates/list"
        ),
        "resources/read": lambda: types.ReadResourceRequest(
            method="resources/read",
            params=types.ReadResourceRequestParams(uri="pyrite://kbs"),
        ),
    }
    assert method in factories, (
        f"the SDK server registers a handler for {method!r} that this test cannot drive: "
        "add a request for it here, and route its handler through _run_in_seam"
    )
    return factories[method]()


def _handlers(sdk):
    """Every content handler the SDK server registered, by method. ``ping`` is
    the SDK's own liveness answer: it reads nothing and runs no Pyrite code."""
    out = {}
    for request_type, handler in sdk.request_handlers.items():
        method = _method(request_type)
        if method != "ping":
            out[method] = handler
    return out


async def _drive(handler, method):
    """Call one registered handler directly; a refusal is returned, not raised."""
    from mcp.shared.exceptions import McpError

    try:
        return await handler(_request(method))
    except McpError as e:
        return e


def _rate_limited(answer) -> bool:
    """Is this handler's answer the RATE_LIMITED refusal, in either shape:
    a JSON-RPC error's data (prompts, resources, lists) or a tool result's
    envelope (tools)?"""
    from mcp.shared.exceptions import McpError

    if isinstance(answer, McpError):
        return (answer.error.data or {}).get("error_code") == "RATE_LIMITED"
    result = answer.root
    content = getattr(result, "content", None) or []
    for block in content:
        try:
            if json.loads(block.text).get("error_code") == "RATE_LIMITED":
                return True
        except (ValueError, AttributeError):
            continue
    return False


def _no_tokens(server):
    """A real limiter whose every bucket is empty: every charged call is over
    its limit."""
    from pyrite.server.mcp_rate_limiter import MCPRateLimiter

    server.rate_limiter = MCPRateLimiter(
        Settings(
            rate_limit_read="0/minute", rate_limit_write="0/minute", rate_limit_admin="0/minute"
        )
    )


# =============================================================================
# The seam is structural: every registered handler enters it
# =============================================================================


class TestEveryHandlerEntersTheSeam:
    def test_every_registered_handler_runs_through_the_seam(self, env, monkeypatch):
        entered: list[str] = []
        real = PyriteMCPServer._run_in_seam

        def spy(self, kind, call, **kw):
            entered.append(kind)
            return real(self, kind, call, **kw)

        monkeypatch.setattr(PyriteMCPServer, "_run_in_seam", spy)
        sdk = env.build_sdk_server(client_id="t", client_kind="user")
        handlers = _handlers(sdk)
        assert {"tools/call", "prompts/get", "resources/read"} <= set(handlers)
        for method, handler in handlers.items():
            entered.clear()
            asyncio.run(_drive(handler, method))
            assert method in entered, f"{method} reached its handler without the seam"

    def test_a_client_over_its_limit_is_refused_by_every_charged_kind(self, env):
        _no_tokens(env)
        sdk = env.build_sdk_server(client_id="t", client_kind="user")
        for method, handler in _handlers(sdk).items():
            answer = asyncio.run(_drive(handler, method))
            if method in REGISTRY_KINDS:
                assert not _rate_limited(answer), f"{method} is a registry listing, served"
            else:
                assert _rate_limited(answer), f"{method} served a client over its limit"

    def test_the_seams_exemption_is_exactly_the_reviewed_registry_kinds(self):
        from pyrite.server.mcp_server import UNCHARGED_REQUEST_KINDS

        assert set(UNCHARGED_REQUEST_KINDS) == REGISTRY_KINDS

    def test_an_unknown_kind_is_charged(self, env):
        """Fail closed: a kind the seam was not told about is charged."""
        _no_tokens(env)
        out = env._run_in_seam(
            "some/new-kind",
            lambda: {"ok": True},
            client_id="t",
            client_kind="user",
            readable_kbs=None,
            principal=None,
        )
        assert out.get("error_code") == "RATE_LIMITED"


# =============================================================================
# Rate limit cells over a real session
# =============================================================================


class TestRateLimitCoversPromptsAndResources:
    def _limited(self, env, limit="1/minute", exempt=True):
        from pyrite.server.mcp_rate_limiter import MCPRateLimiter

        env.config.settings.rate_limit_read = limit
        env.config.settings.mcp_rate_limit_exempt_local = exempt
        env.rate_limiter = MCPRateLimiter(env.config.settings)

    def _second_is_refused(self, env, call, **build):
        from mcp.shared.exceptions import McpError

        sdk = env.build_sdk_server(**build)

        async def scenario(session):
            await call(session)
            try:
                await call(session)
            except McpError as e:
                return e
            return None

        return _session(sdk, scenario)

    def test_prompts_get_over_the_limit_is_rate_limited(self, env):
        self._limited(env)
        err = self._second_is_refused(
            env,
            lambda s: s.get_prompt("research_topic", {"topic": "z"}),
            client_id="u1",
            client_kind="user",
        )
        assert err is not None and err.error.data["error_code"] == "RATE_LIMITED"
        assert err.error.data["retryable"] is True

    def test_resources_read_over_the_limit_is_rate_limited(self, env):
        self._limited(env)
        err = self._second_is_refused(
            env,
            lambda s: s.read_resource("pyrite://kbs"),
            client_id="u1",
            client_kind="user",
        )
        assert err is not None and err.error.data["error_code"] == "RATE_LIMITED"

    def test_prompts_and_resources_share_the_tool_bucket(self, env):
        """One budget per client: a tool call spends the token a resource read
        would have used."""
        self._limited(env)
        out = env._dispatch_tool("kb_list", {}, client_id="u1", client_kind="user")
        assert "error_code" not in out
        result = env._read_resource("pyrite://kbs", client_id="u1", client_kind="user")
        assert result.get("error_code") == "RATE_LIMITED"

    def test_the_local_process_stays_exempt(self, env):
        self._limited(env)
        err = self._second_is_refused(
            env,
            lambda s: s.read_resource("pyrite://kbs"),
            client_id="stdio",
            client_kind="local",
            principal=Principal.local(),
        )
        assert err is None


# =============================================================================
# ADR-0034 bounds: the same budget as the matching tools
# =============================================================================


def _bodies(entries):
    return [e.get("body") or "" for e in entries]


class TestBodyBoundsOnPromptsAndResources:
    def test_an_entries_resource_spends_the_response_budget(self, env):
        result = env._read_resource(f"pyrite://kbs/{PUBLIC}/entries")
        entries = json.loads(result["contents"][0]["text"])
        assert sum(map(len, _bodies(entries))) <= env.body_bounds.response_budget
        assert any(e.get("body_truncated") for e in entries)
        for e in entries:
            if e.get("body_truncated"):
                # The true length, so the caller can see there is more.
                assert e["body_length"] == len(
                    env.svc.get_entry(e["id"], kb_name=PUBLIC, readable_kbs=None)["body"]
                )
        tool = env._dispatch_tool("kb_list_entries", {"kb_name": PUBLIC, "limit": 200})
        assert sum(map(len, _bodies(entries))) == sum(map(len, _bodies(tool["entries"])))

    @pytest.mark.parametrize(
        "uri", ["pyrite://entries/long-a", f"pyrite://kbs/{PUBLIC}/entries/long-a"]
    )
    def test_an_entry_resource_is_chunked_as_kb_get_is(self, env, uri):
        result = env._read_resource(uri)
        entry = json.loads(result["contents"][0]["text"])
        tool = env._dispatch_tool("kb_get", {"entry_id": "long-a", "kb_name": PUBLIC})
        assert entry["body"] == tool["entry"]["body"]
        assert len(entry["body"]) == env.body_bounds.default_chunk
        assert entry["body_truncated"] is True
        assert entry["body_length"] == len(LONG)

    def test_summarize_entry_embeds_a_chunked_body(self, env):
        result = env._get_prompt("summarize_entry", {"entry_id": "long-a", "kb_name": PUBLIC})
        text = result["messages"][0]["content"]["text"]
        entry = json.loads(text.split("\n\n", 1)[1])
        assert len(entry["body"]) == env.body_bounds.default_chunk
        assert entry["body_truncated"] is True
        assert LONG not in text

    def test_find_connections_spends_one_response_budget(self, env):
        result = env._get_prompt(
            "find_connections",
            {"entry_a": "long-a", "entry_b": "long-b", "kb_a": PUBLIC, "kb_b": PUBLIC},
        )
        text = result["messages"][0]["content"]["text"]
        a = json.loads(text.split("## Entry A\n", 1)[1].split("\n\n## Entry B\n", 1)[0])
        b = json.loads(text.split("## Entry B\n", 1)[1])
        tool = env._dispatch_tool(
            "kb_batch_read",
            {
                "entries": [
                    {"entry_id": "long-a", "kb_name": PUBLIC},
                    {"entry_id": "long-b", "kb_name": PUBLIC},
                ]
            },
        )
        assert [a["body"], b["body"]] == _bodies(tool["entries"])
        assert len(a["body"]) + len(b["body"]) <= env.body_bounds.response_budget
        assert a["body_truncated"] and b["body_truncated"]


# =============================================================================
# Acting bindings for prompts and resources
# =============================================================================


QUOTE = "QUOTE-{kb}"


def _quotes() -> str:
    """Text quoting each KB's bytes, shown through ``outside_text`` as any
    KB-quoting message is: to a caller who holds a read grant on that KB, and
    to no one else. Evaluated inside the handler, so under the call's bindings."""
    from pyrite.exceptions import kb_owned, outside_text

    return " ".join(
        outside_text(kb_owned(ValueError(QUOTE.format(kb=kb)), kb)) for kb in (PUBLIC, PRIVATE)
    )


@pytest.fixture
def quoting(env, monkeypatch):
    """The resource and prompt handlers, each answering with ``_quotes()``
    appended to its real answer. Wrapped on the server class by name: the
    real entry read and KB checks still run."""
    real_resource = PyriteMCPServer._read_resource_checked
    real_prompt = PyriteMCPServer._prompt_summarize_entry

    def read_resource(self, uri, *, readable_kbs):
        out = real_resource(self, uri, readable_kbs=readable_kbs)
        if "contents" in out:
            out = {**out, "contents": [*out["contents"], {"uri": uri, "text": _quotes()}]}
        return out

    def summarize(self, args, *, readable_kbs):
        out = real_prompt(self, args, readable_kbs=readable_kbs)
        message = out["messages"][0]
        text = message["content"]["text"] + "\n\n" + _quotes()
        return {"messages": [{**message, "content": {**message["content"], "text": text}}]}

    monkeypatch.setattr(PyriteMCPServer, "_read_resource_checked", read_resource)
    monkeypatch.setattr(PyriteMCPServer, "_prompt_summarize_entry", summarize)
    return env


class TestActingIsBoundForPromptsAndResources:
    """A signed-in user who reads the public KB only. Without the seam's
    bindings nothing is bound and every quote is withheld (deny by default);
    with them, the public KB's quote is shown and the private KB's is not."""

    BUILD = {  # noqa: RUF012 -- read, never mutated
        "client_id": "u1",
        "client_kind": "user",
        "readable_kbs": {PUBLIC},
        "writable_kbs": set(),
        "principal": Principal.user(1, "read"),
    }

    def _check(self, text):
        assert QUOTE.format(kb=PUBLIC) in text
        assert QUOTE.format(kb=PRIVATE) not in text

    def test_resources_read_binds_the_read_grant(self, quoting):
        sdk = quoting.build_sdk_server(**self.BUILD)
        result = _session(
            sdk, lambda s: s.read_resource(f"pyrite://kbs/{PUBLIC}/entries/public-note")
        )
        assert "zebra in the open" in result.contents[0].text
        self._check(" ".join(c.text for c in result.contents))

    def test_prompts_get_binds_the_read_grant(self, quoting):
        sdk = quoting.build_sdk_server(**self.BUILD)
        result = _session(
            sdk,
            lambda s: s.get_prompt(
                "summarize_entry", {"entry_id": "public-note", "kb_name": PUBLIC}
            ),
        )
        self._check(result.messages[0].content.text)

    def test_an_unreadable_kbs_entry_is_not_returned(self, quoting):
        from mcp.shared.exceptions import McpError

        sdk = quoting.build_sdk_server(**self.BUILD)
        with pytest.raises(McpError) as exc:
            _session(sdk, lambda s: s.read_resource(f"pyrite://kbs/{PRIVATE}/entries/secret-note"))
        assert "behind the wall" not in json.dumps(exc.value.error.data)
        assert QUOTE.format(kb=PRIVATE) not in json.dumps(exc.value.error.data)

    def test_the_binding_does_not_outlive_the_call(self, quoting):
        from pyrite.services.acting import is_local_process, may_read_kb

        quoting._read_resource(
            f"pyrite://kbs/{PUBLIC}/entries/public-note",
            readable_kbs={PUBLIC},
            client_id="u1",
            client_kind="user",
            principal=Principal.user(1, "read"),
        )
        assert not may_read_kb(PUBLIC)
        assert not is_local_process()


# =============================================================================
# The charge comes before every refusal (fix round 1)
# =============================================================================


def _call(name, arguments):
    from mcp import types

    return types.CallToolRequest(
        method="tools/call", params=types.CallToolRequestParams(name=name, arguments=arguments)
    )


def _prompt(name, arguments):
    from mcp import types

    return types.GetPromptRequest(
        method="prompts/get", params=types.GetPromptRequestParams(name=name, arguments=arguments)
    )


async def _answer(sdk, request):
    """One request through the handler the SDK registered for its type; a
    JSON-RPC error is returned, not raised."""
    from mcp.shared.exceptions import McpError

    try:
        return await sdk.request_handlers[type(request)](request)
    except McpError as e:
        return e


#: Each refusal a tools/call can get before its handler, as (tool, arguments)
#: on the read-tier server: an unknown name, a tool above the server's tier,
#: and arguments the tool's input schema refuses.
REFUSED_CALLS = {
    "unknown tool": ("not_a_pyrite_tool", {}),
    "above the tier": ("kb_create", {"kb_name": PUBLIC, "title": "t"}),
    "input schema": ("kb_get", {"entry_id": 5}),
}


class TestTheChargeComesFirst:
    @pytest.mark.parametrize("case", sorted(REFUSED_CALLS))
    def test_a_refused_tools_call_is_charged_first(self, env, case):
        _no_tokens(env)
        sdk = env.build_sdk_server(client_id="t", client_kind="user")
        answer = asyncio.run(_answer(sdk, _call(*REFUSED_CALLS[case])))
        assert _rate_limited(answer), (case, answer)
        assert answer.root.isError is True

    def test_an_undeclared_argument_to_a_write_tool_is_charged_first(self, env):
        writer = PyriteMCPServer(config=env.config, tier="write")
        try:
            _no_tokens(writer)
            out = writer._dispatch_tool(
                "kb_create",
                {"kb_name": PUBLIC, "title": "t", "not_an_argument": 1},
                client_id="t",
                client_kind="user",
            )
            assert out["error_code"] == "RATE_LIMITED", out
        finally:
            writer.close()

    def test_an_unknown_prompt_is_charged_first(self, env):
        _no_tokens(env)
        sdk = env.build_sdk_server(client_id="t", client_kind="user")
        assert _rate_limited(asyncio.run(_answer(sdk, _prompt("not_a_prompt", {}))))

    def test_an_unknown_prompt_within_the_limit_is_refused_with_the_envelope(self, env):
        """As an unknown tool is: charged, then refused in the envelope."""
        from mcp.shared.exceptions import McpError

        sdk = env.build_sdk_server(client_id="t", client_kind="user")
        answer = asyncio.run(_answer(sdk, _prompt("not_a_prompt", {})))
        assert isinstance(answer, McpError)
        assert answer.error.data["error_code"] == "OPERATION_FAILED"
        assert answer.error.data["error"] == "Unknown prompt: not_a_prompt"

    def test_the_input_schema_refusal_names_the_field_within_the_limit(self, env):
        sdk = env.build_sdk_server(client_id="t", client_kind="user")
        answer = asyncio.run(_answer(sdk, _call("kb_get", {"entry_id": 5})))
        result = answer.root
        assert result.isError is True
        body = json.loads(result.content[0].text)
        assert body["error_code"] == "VALIDATION_FAILED"
        assert body["error"].startswith("Input validation error: 5 is not of type")
        assert body["errors"][0]["field"] == "entry_id"

    def test_a_valid_call_within_the_limit_is_served(self, env):
        sdk = env.build_sdk_server(client_id="t", client_kind="user")
        answer = asyncio.run(_answer(sdk, _call("kb_get", {"entry_id": "public-note"})))
        out = json.loads(answer.root.content[0].text)
        assert out["entry"]["id"] == "public-note", out


class TestAnonymousReadsNoQuotedKBText:
    """An anonymous principal holds no read grant on any KB's quoted bytes
    (D4), whatever its readable set: through prompts and resources too. The
    entry it may read is still served."""

    BUILD = {  # noqa: RUF012 -- read, never mutated
        "client_id": "anon",
        "client_kind": "anonymous",
        "readable_kbs": {PUBLIC},
        "writable_kbs": set(),
        "principal": Principal.anonymous("read"),
    }

    def _check(self, text):
        assert QUOTE.format(kb=PUBLIC) not in text
        assert QUOTE.format(kb=PRIVATE) not in text

    def test_resources_read(self, quoting):
        sdk = quoting.build_sdk_server(**self.BUILD)
        result = _session(
            sdk, lambda s: s.read_resource(f"pyrite://kbs/{PUBLIC}/entries/public-note")
        )
        assert "zebra in the open" in result.contents[0].text
        self._check(" ".join(c.text for c in result.contents))

    def test_prompts_get(self, quoting):
        sdk = quoting.build_sdk_server(**self.BUILD)
        result = _session(
            sdk,
            lambda s: s.get_prompt(
                "summarize_entry", {"entry_id": "public-note", "kb_name": PUBLIC}
            ),
        )
        text = result.messages[0].content.text
        assert "zebra in the open" in text
        self._check(text)
