"""`_kb_error` answers with the exception's own code (#2239).

`pyrite kb add` on an already-registered name printed `ERROR [ERROR]` while
REST answered 409 `CONFLICT` and MCP answered `CONFLICT` for the same class.
The CLI chain fell back to a generic `ERROR` for every class it did not name.
These pin the fallback and the documented CLI spellings that override it.
"""

from __future__ import annotations

import json

import pytest
import typer
from typer.testing import CliRunner

from pyrite.cli.kb_commands import _kb_error
from pyrite.exceptions import (
    EntryNotFoundError,
    KBAlreadyExistsError,
    KBNotFoundError,
    KBProtectedError,
    PyriteError,
    ValidationError,
)


def _refusal(exc: Exception) -> tuple[int, dict]:
    """Run ``_kb_error`` in JSON mode and return (exit code, payload)."""
    app = typer.Typer()

    @app.command()
    def refuse() -> None:
        _kb_error(exc, "json")

    result = CliRunner().invoke(app, [])
    return result.exit_code, json.loads(result.stdout)


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        # The classes the chain already named keep their CLI spelling.
        (EntryNotFoundError("no such entry"), "NOT_FOUND"),
        (KBNotFoundError("no such kb"), "KB_NOT_FOUND"),
        (KBProtectedError("kb is read-only"), "PERMISSION_DENIED"),
        (ValidationError("bad input"), "VALIDATION_FAILED"),
        # The one this issue is about: the class carries CONFLICT.
        (KBAlreadyExistsError("KB 'n' already exists"), "CONFLICT"),
        # A class the chain never named now keeps its own code too.
        (PyriteError("something broke"), "INTERNAL_ERROR"),
    ],
)
def test_the_cli_reports_the_exception_code(exc: Exception, expected: str) -> None:
    code, payload = _refusal(exc)
    assert code == 1
    assert payload["error_code"] == expected


def test_the_message_still_reaches_the_caller() -> None:
    _code, payload = _refusal(KBAlreadyExistsError("KB 'n' already exists"))
    assert payload["error"] == "KB 'n' already exists"
