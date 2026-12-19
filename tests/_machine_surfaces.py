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
takes) with the stdio session's principal.
"""

from __future__ import annotations

import json
import os
from typing import Any

from hypothesis import seed as _seed


def machine_seed(pinned: int):
    """The machines' seed decorator: ``pinned`` on a PR run, or the seed the
    weekly workflow passes in ``PYRITE_MACHINE_SEED`` (a fresh one each week,
    printed in its log so a failure replays with the same value)."""
    chosen = os.environ.get("PYRITE_MACHINE_SEED")
    return _seed(int(chosen) if chosen else pinned)


#: MCP codes that mean the handler crashed rather than refused.
_MCP_CRASH_CODES = frozenset({"INTERNAL_ERROR"})


class RefusedError(Exception):
    """A surface refused the operation with a typed answer."""

    def __init__(self, via: str, code: str | None, payload: Any):
        super().__init__(f"{via} refused: {code}")
        self.via = via
        self.code = code
        self.payload = payload


_CLI_COMMAND: Any = None


def _invoke(world, args: tuple[str, ...]):
    """``world.cli(*args)``, with the click command built once per process.

    ``world.cli`` hands typer's runner the Typer app, and the runner rebuilds
    the whole click command tree from it on every call (``typer.testing``
    calls ``typer.main.get_command``): about half of an in-process command's
    90 ms, and a machine run makes hundreds of calls. A `pyrite` process
    builds the tree once, so reusing one changes nothing a command sees. The
    runner, the config pointing and the app are ``world.cli``'s; only the
    runner's module-level builder is swapped, for the call, for one that
    returns the tree already built.
    """
    global _CLI_COMMAND
    import typer.testing
    from typer.main import get_command

    from pyrite.cli import app

    if _CLI_COMMAND is None:
        _CLI_COMMAND = get_command(app)
    built = _CLI_COMMAND
    original = typer.testing._get_command
    typer.testing._get_command = lambda typer_app: (
        built if typer_app is app else original(typer_app)
    )
    try:
        return world.cli(*args)
    finally:
        typer.testing._get_command = original


def cli_json(world, *args: str) -> dict:
    """Run ``pyrite <args>`` in-process; the JSON payload, or ``RefusedError``."""
    result = _invoke(world, args)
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
    if result.exit_code == 0 and "error_code" not in data:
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
        # Two refusal shapes: the central handler's {error_code, ...} and an
        # endpoint's HTTPException {detail: {code, ...}}.
        code = data.get("error_code") if isinstance(data, dict) else None
        if code is None and isinstance(data, dict) and isinstance(data.get("detail"), dict):
            code = data["detail"].get("error_code") or data["detail"].get("code")
        raise RefusedError("rest", code, data)
    return data


def mcp_call(server, tool: str, args: dict) -> dict:
    """One MCP tool call through the dispatcher; the result, or ``RefusedError``."""
    from pyrite.services.access_policy import Principal

    # The stdio session's principal, as `pyrite mcp` passes it: the local
    # process, so the operator, as the CLI is. A call with no principal acts
    # for nobody (an embedded caller that bound nothing), which no
    # production entry point does.
    data = server._dispatch_tool(tool, args, principal=Principal.local())
    code = data.get("error_code") if isinstance(data, dict) else None
    if code in _MCP_CRASH_CODES:
        raise AssertionError(f"I11: MCP {tool}({args}) crashed: {data}")
    if code is not None:
        raise RefusedError("mcp", code, data)
    return data
