"""One call shape for the three production surfaces, for the state machines.

A state machine rule picks a surface and performs its operation there; the
machine then checks its invariants on the files and the index, whichever
surface acted. These helpers make the three answer alike:

- a success returns the surface's JSON as a dict;
- a typed refusal (a CLI error payload with exit 1, a REST 4xx, an MCP result
  carrying ``error_code``) raises ``RefusedError`` with the code;
- a crash (a CLI traceback, a REST 5xx, an MCP internal error) fails the
  machine with an ``I11:`` assertion: no surface answers an operation with a
  crash, whatever state the KB is in.

The world is ``tests._world.build_world``'s: the CLI runs in-process against
its config dir, REST goes through ``create_app``'s own entered client, MCP
through ``PyriteMCPServer._dispatch_tool`` (the dispatcher every tool call
takes).
"""

from __future__ import annotations

import json
from typing import Any

#: MCP codes that mean the handler crashed rather than refused.
_MCP_CRASH_CODES = frozenset({"INTERNAL_ERROR"})


class RefusedError(Exception):
    """A surface refused the operation with a typed answer."""

    def __init__(self, via: str, code: str | None, payload: Any):
        super().__init__(f"{via} refused: {code}")
        self.via = via
        self.code = code
        self.payload = payload


def cli_json(world, *args: str, ok_exit: tuple[int, ...] = (0,)) -> dict:
    """Run ``pyrite <args>`` in-process; the JSON payload, or ``RefusedError``."""
    result = world.cli(*args)
    if result.exception is not None and not isinstance(result.exception, SystemExit):
        raise AssertionError(
            f"I11: `pyrite {' '.join(args)}` crashed: {result.exception!r}\n{result.output}"
        ) from result.exception
    try:
        data = json.loads(result.stdout) if result.stdout.strip() else {}
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"I11: `pyrite {' '.join(args)}` printed no JSON (exit {result.exit_code}):\n"
            f"{result.output}"
        ) from exc
    if result.exit_code in ok_exit and "error_code" not in data:
        return data
    if result.exit_code in (1, 2) and isinstance(data, dict):
        raise RefusedError("cli", data.get("error_code"), data)
    raise AssertionError(f"I11: `pyrite {' '.join(args)}` exited {result.exit_code}: {data}")


def rest_call(world, method: str, path: str, **kwargs) -> dict:
    """One REST request through the world's client; the JSON body, or ``RefusedError``."""
    from pyrite.server.api import limiter

    # A machine run makes more requests than a route's per-minute limit;
    # the limiter is a module-level in-process store (tests/conftest.py
    # resets it per test), so it is reset per request here.
    limiter.reset()
    response = getattr(world.client, method)(path, **kwargs)
    if response.status_code >= 500:
        raise AssertionError(f"I11: {method.upper()} {path} answered {response.status_code}")
    data = response.json() if response.content else {}
    if response.status_code >= 400:
        code = data.get("error_code") if isinstance(data, dict) else None
        if code is None and isinstance(data, dict) and isinstance(data.get("detail"), dict):
            code = data["detail"].get("error_code")
        raise RefusedError("rest", code, data)
    return data


def mcp_call(server, tool: str, args: dict) -> dict:
    """One MCP tool call through the dispatcher; the result, or ``RefusedError``."""
    data = server._dispatch_tool(tool, args)
    code = data.get("error_code") if isinstance(data, dict) else None
    if code in _MCP_CRASH_CODES:
        raise AssertionError(f"I11: MCP {tool}({args}) crashed: {data}")
    if code is not None:
        raise RefusedError("mcp", code, data)
    return data
