"""Shared agent-facing error shape for the CLI.

A single canonical structure so that errors look the same whether they come from
the CLI, MCP (`mcp_server._error`), or the REST PyriteError handler:

    {
      "error": "human message",
      "error_code": "MACHINE_CODE",
      "suggestion": "optional fix hint",   # omitted when not provided
      "retryable": false,
    }

Promoted from the duplicated `_cli_error` helpers in entry_commands.py and
browse_commands.py (cli-error-shape-consistency).
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import io
import json
import logging
import os
import re
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, cast

import typer
from typer.core import TyperGroup

from ..exceptions import PyriteError, public_text, refusal_fields

logger = logging.getLogger(__name__)


def build_error(
    message: str,
    error_code: str,
    *,
    suggestion: str | None = None,
    retryable: bool = False,
) -> dict[str, Any]:
    """Build the canonical error dict. `suggestion` is omitted when unset."""
    payload: dict[str, Any] = {
        "error": message,
        "error_code": error_code,
        "retryable": retryable,
    }
    if suggestion:
        payload["suggestion"] = suggestion
    return payload


# The command ran and did only part of what was asked, or left items for a retry.
# 1 stays "refused: nothing was done"; 2 is click's usage error. `ids missing` and
# `ids pin` shipped this meaning first (docs/json-contracts.md, "Exit codes (CLI)").
PARTIAL_EXIT = 3


def exit_unless_whole(failed: int, done: int) -> None:
    """Exit for a command that loops over items: 0 when none failed, 3 when
    some did and some were done, 1 when none was done. Print what happened
    and what did not before calling it."""
    if failed:
        raise typer.Exit(PARTIAL_EXIT if done else 1)


def cli_error(
    message: str,
    output_format: str = "rich",
    *,
    error_code: str = "ERROR",
    suggestion: str | None = None,
    retryable: bool = False,
    extra: dict[str, Any] | None = None,
) -> None:
    """Print a structured (machine formats) or colored single-line (rich) error
    and raise ``typer.Exit(1)``.

    ``extra`` adds keys beside the contract's own in the machine payload (a
    ``did_you_mean`` list, say); it never replaces one of them, and the rich
    line carries the same information in ``suggestion``.

    Machine formats (anything other than ``rich``) get the JSON payload on
    stdout so scripts/agents can parse it; rich gets a human line:

        ERROR [KB_NOT_FOUND]: KB not found: x
            hint: run `pyrite kb list`
    """
    payload = build_error(message, error_code, suggestion=suggestion, retryable=retryable)
    payload = {**(extra or {}), **payload}
    if output_format != "rich":
        typer.echo(json.dumps(payload))
    else:
        _print_error_line(payload)
    raise typer.Exit(1)


def _print_error_line(payload: dict[str, Any]) -> None:
    """The rich form of the error shape, on stdout."""
    from pyrite.cli.output import cli_console, markup_line

    console = cli_console()
    # The styled labels are ours and stay markup; the code, the message and
    # the suggestion are data -- an extra like `pyrite[semantic]`, a JSON
    # example, an entry id -- and Rich would parse their brackets as style
    # tags. `pip install pyrite[semantic]` rendered as `pip install
    # pyrite`, a command that does not fix the error it is offered for.
    # Each fills a hole of the line (literal: markup as written, every
    # control character shown as an escape, none dropped).
    console.print(
        markup_line(
            "[red]ERROR[/red] \\[[yellow]{}[/yellow]]: {}", payload["error_code"], payload["error"]
        )
    )
    if payload.get("suggestion"):
        console.print(markup_line("    [dim]hint:[/dim] {}", payload["suggestion"]))


def cli_error_from(
    exc: PyriteError,
    output_format: str = "rich",
    *,
    extra: dict[str, Any] | None = None,
    error_code: str | None = None,
) -> None:
    """Map a caught ``PyriteError`` to the CLI's error shape and exit.

    ADR-0037 theme 2, §3: "codes live on exception classes." Reads
    ``exc.error_code`` directly -- the same attribute REST's central handler
    (``server/errors.py``) and MCP's ``_refusal`` (``server/mcp_server.py``)
    read -- rather than a hand-kept ``isinstance`` chain
    (``pyrite/cli/__init__.py``'s old ``_cli_err``, which knew about exactly
    three exception types and fell back to a bare ``"ERROR"`` for anything
    else, including every ``StorageError``/``PluginError``/``ConfigError``).
    Every ``PyriteError`` has a class-level code, so there is no fallback
    case left to get wrong.

    The message shown is ``exc.public_message`` when the class sets one
    (safe by construction; see ``pyrite.exceptions``), else ``str(exc)``.
    The CLI has no ``legacy_error_code`` concept -- that is MCP-only, for one
    release, per the maintainer's decision (2026-09-25); a CLI caller was
    never promised the old MCP spelling.

    ``error_code`` replaces the class's code for a documented CLI spelling
    (``NOT_FOUND``; see ``cli_error_code`` and ``_CLI_CODE_OVERRIDES``), and
    ``extra`` adds keys as ``cli_error``'s does. Always raises
    ``typer.Exit(1)`` (via ``cli_error``).
    """
    message = public_text(exc, log=logger)
    cli_error(
        message,
        output_format,
        extra={**refusal_fields(exc), **(extra or {})},
        error_code=error_code or exc.error_code,
        suggestion=getattr(exc, "suggestion", None),
        retryable=bool(getattr(exc, "retryable", False)),
    )


# Where the CLI spells a class's code differently (docs/json-contracts.md,
# "Error codes"): a missing entry is NOT_FOUND, not the class's
# ENTRY_NOT_FOUND (one override, here, until #610 settles the spelling for
# every transport at once). One table, read by every CLI refusal helper; a call
# site that shipped another spelling keeps it there (`_kb_error`'s
# `kb remove`, which answers PERMISSION_DENIED).
_CLI_CODE_OVERRIDES = {
    "ENTRY_NOT_FOUND": "NOT_FOUND",
}


def cli_error_code(exc: BaseException) -> str:
    """The code a CLI refusal answers for ``exc``: its class's own code, in the
    CLI's spelling, and ``ERROR`` for an exception that carries none (a bare
    ``ValueError``, a transitional case; see ``_refusal_payload``).

    A call site that shipped another spelling for one class keeps it above this
    lookup: ``_kb_error`` answers ``PERMISSION_DENIED`` for `kb remove` of a
    config KB.
    """
    code = getattr(exc, "error_code", None)
    if not isinstance(code, str) or not code:
        return "ERROR"
    return _CLI_CODE_OVERRIDES.get(code, code)


def _refusal_payload(exc: BaseException) -> dict[str, Any]:
    """The error shape of a refusal a command on the contract raised.

    A ``ValueError`` is rendered as code ``ERROR``. Transitional (ADR-0046):
    every CLI command caught ``(PyriteError, ValueError)`` and printed that, so
    the root does the same, and logs the original traceback at DEBUG (``-vv``).
    It goes when the services these commands call raise ``ValidationError`` (or
    another ``PyriteError``) for bad input instead of ``ValueError``.
    """
    from ..cli.outcome import REFUSED

    if not isinstance(exc, PyriteError):
        logger.debug("CLI command raised %s", type(exc).__name__, exc_info=exc)
        return {"outcome": REFUSED, **build_error(str(exc), "ERROR")}
    code = cli_error_code(exc)
    return {
        "outcome": REFUSED,
        # A refusal's public extras (AMBIGUOUS's candidate_kbs, #528), from
        # REFUSAL_FIELDS, which REST and MCP map too.
        **refusal_fields(exc),
        **build_error(
            public_text(exc, log=logger),
            code,
            suggestion=getattr(exc, "suggestion", None),
            retryable=bool(getattr(exc, "retryable", False)),
        ),
    }


def _no_outcome_payload(what_happened: str) -> dict[str, Any]:
    """The answer when a command on the contract left any way but the root's.

    Built from constants and one sentence, so it cannot fail to render.
    """
    from ..cli.outcome import REFUSED

    return {
        "outcome": REFUSED,
        **build_error(
            f"internal error: {what_happened}, so what the command did is unknown; "
            "please report it",
            "NO_OUTCOME",
        ),
    }


def _default_format() -> str:
    from ..cli.output import SHARED_FORMATS

    asked = os.environ.get("PYRITE_FORMAT") or "json"
    return asked if asked in SHARED_FORMATS else "json"


def _format_in(argv: Sequence[str], ctx: Any = None) -> str:
    """The format a usage error is printed in: the ``--format`` (or the
    deprecated ``-f``) the caller typed, if it is a format the root prints (the
    parse that failed may be what never got to read it), else the default.
    ``pyrite export`` is skipped: there ``--format`` and ``-f`` mean
    ``--target``. Where the format cannot be read from the arguments, the
    document is in ``PYRITE_FORMAT``, else JSON."""
    from ..cli.output import SHARED_FORMATS

    short_is_format = ctx is None
    if ctx is not None:
        from ..cli.output import _record_short_format, requested_format

        if value := requested_format(ctx):
            if isinstance(value, str) and value in SHARED_FORMATS:
                return value
        for parameter in ctx.command.params:
            options = (*getattr(parameter, "opts", ()), *getattr(parameter, "secondary_opts", ()))
            callback = getattr(parameter, "callback", None)
            original = getattr(callback, "__wrapped__", callback)
            if "--format" in options:
                value = ctx.params.get(parameter.name)
                if isinstance(value, str) and value in SHARED_FORMATS:
                    return value
            if "-f" in options and ("--format" in options or original is _record_short_format):
                short_is_format = True
    if next((w for w in argv if not w.startswith("-")), None) == "export":
        return _default_format()
    for index, word in enumerate(argv):
        if word == "--":
            break
        if word == "-f" and not short_is_format:
            continue
        if word in ("--format", "-f") and index + 1 < len(argv):
            value = argv[index + 1]
        elif word.startswith("--format="):
            value = word.partition("=")[2]
        else:
            continue
        if value in SHARED_FORMATS:
            return value
    return _default_format()


_STANDALONE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "pyrite_standalone", default=False
)


#: The arguments of the running ``main``, for the format a usage error is
#: printed in (the parse that failed may be what never read ``--format``).
_ARGV: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar("pyrite_argv", default=())


class _CountingStdout:
    """``sys.stdout`` for the length of a command's body, noting that something
    was written through it. Everything else is the stream underneath. Writes it
    cannot see (descriptor 1 directly, a stream a module took at import) are a
    stated limit: see ``_answered``."""

    def __init__(self, inner: Any, owner: Any = None) -> None:
        self._inner = inner
        self._owner = owner if owner is not None else self
        self._buffer: _CountingStdout | None = None
        self.written = False

    def write(self, text: Any) -> Any:
        if text:
            self._owner.written = True
        return self._inner.write(text)

    def writelines(self, lines: Any) -> None:
        for line in lines:
            self.write(line)

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._inner, name)
        if name == "buffer":
            if self._buffer is None:
                self._buffer = _CountingStdout(value, owner=self._owner)
            return self._buffer
        return value


def _is_a(error: BaseException, name: str) -> bool:
    return any(c.__name__ == name for c in type(error).__mro__)


@contextlib.contextmanager
def _answered(*, watch_stdout: bool):
    """Turn what click would draw itself into the root's answer (#303).

    **Why here and not in Typer's renderer.** Typer draws a click error in
    ``typer.core._main``, by a route that depends on the environment: a Rich
    box (rich installed), click's three plain lines (``TYPER_USE_RICH=0`` or
    rich missing), or an exception to the caller (``standalone_mode=False``).
    An answer decided there depends on which route ran. Raised as ``Exit``
    from inside the root's ``make_context`` or ``invoke``, the error never
    reaches that code, and Typer ends the process with the code in every
    configuration (``sys.exit`` standalone; the code is returned otherwise).

    What click raises that is not a failure of the caller's, and the answer:

    ==========================  ===========================================
    ``NoArgsIsHelpError``       help, not an error (``no_args_is_help``):
                                passed through, Typer prints the help as it
                                always did (stdout, or stderr without rich)
    ``UsageError`` (unknown     one refusal document on stdout in the format
    option, missing argument,   asked for, ``USAGE_ERROR``, exit 2 (the
    bad choice, unknown         other ``UsageError`` subclasses --
    command, ``-f`` with        ``BadParameter``, ``MissingParameter``,
    ``--format``)               ``NoSuchOption``, ``BadOptionUsage``,
                                ``BadArgumentUsage`` -- all of these)
    other ``ClickException``    the same document with ``ERROR`` and the
    (``FileError``, a           exception's own exit code (1)
    command's own)
    ``Abort``, ``EOFError``     ``Aborted!`` on stderr, exit 1, no document
    ``Exit`` (``--help``,       passed through untouched
    ``--version``, completion)
    ``KeyboardInterrupt``       passed through (Typer: exit 130)
    ==========================  ===========================================

    **Text, then an error.** A command that is not on the contract prints for
    itself and is not watched. If it has already written to ``sys.stdout`` when
    its body raises a click error, a document after its text would make stdout
    two things; the error goes to stderr as the one plain line, with the
    exception's exit code. This sees writes through ``sys.stdout`` (``print``,
    ``typer.echo``, a ``Console()`` made without a file); it does not see
    descriptor 1 written directly or a stream a module took at import. A parse
    error (``make_context``, before any body) is always a document.
    """
    if not _STANDALONE.get():
        yield
        return
    counting: _CountingStdout | None = None
    if watch_stdout and sys.stdout is not None:  # None: stdout is closed
        counting = sys.stdout = _CountingStdout(sys.stdout)  # type: ignore[assignment]
    try:
        yield
    except _click_exception() as error:
        if _is_a(error, "NoArgsIsHelpError"):
            raise
        if counting is not None and counting.written:
            _tell_a_person(error)
        else:
            _print_click_error(error, _format_in(_ARGV.get(), getattr(error, "ctx", None)))
        raise typer.Exit(cast(Any, error).exit_code) from error
    except EOFError as error:
        sys.stderr.write("\nAborted!\n")
        raise typer.Exit(1) from error
    except typer.Abort:
        sys.stderr.write("Aborted!\n")
        raise typer.Exit(1)
    finally:
        if counting is not None and sys.stdout is counting:
            sys.stdout = counting._inner


def _click_exception() -> type[Exception]:
    """Typer 0.27 vendors click; its classes are found from Typer's own public
    names, never by a private import path."""
    return next(c for c in typer.BadParameter.__mro__ if c.__name__ == "ClickException")


def _tell_a_person(error: Any) -> None:
    """The one plain line on stderr."""
    try:
        from .terminal_text import inert

        sys.stderr.write(f"Error: {inert(error.format_message())}\n")
        sys.stderr.flush()
    except (OSError, ValueError):  # no stderr to tell a person on
        pass


#: Top-level commands the first-party extensions register, by extension
#: directory. A user who types one without the extension installed gets its
#: install line instead of a bare "try --help". The names are checked against
#: the extensions' own ``get_cli_commands`` in
#: tests/test_cli_usage_error_plain.py, so a renamed command cannot leave this
#: table behind.
_EXTENSION_COMMAND_INSTALLS = {
    "sw": "software-kb",
    "zettel": "zettelkasten",
    "wiki": "encyclopedia",
    "social": "social",
    "investigation": "journalism-investigation",
}

#: Each extension directory's distribution name: the ``name`` in its
#: ``pyproject.toml`` (checked there by the same tests), which the no-clone
#: ``pip install "<dist> @ git+...#subdirectory=..."`` form needs.
_EXTENSION_DISTRIBUTIONS = {
    "software-kb": "pyrite-software-kb",
    "zettelkasten": "pyrite-zettelkasten",
    "encyclopedia": "pyrite-encyclopedia",
    "social": "pyrite-social",
    "journalism-investigation": "pyrite-journalism-investigation",
}


def extension_install_line(directory: str) -> str:
    """The sentence that tells a user how to install a first-party extension.

    The form that works with no clone of the repository comes first, pinned to
    the running Pyrite's release tag (the users who hit this installed from a
    tag, #1457); the clone form follows. A Pyrite whose version is unknown
    (``0+unknown``, no tag to pin) gets the clone form only.
    """
    from .. import __version__

    clone = f"pip install -e extensions/{directory}"
    if __version__.startswith("0+unknown"):
        return f"Install it with '{clone}' from a clone of the repository."
    dist = _EXTENSION_DISTRIBUTIONS[directory]
    url = (
        f"git+https://github.com/pyrite-wiki/pyrite@v{__version__}"
        f"#subdirectory=extensions/{directory}"
    )
    return f"Install it with 'pip install \"{dist} @ {url}\"', or from a clone '{clone}'."


def _extension_install_hint(ctx: Any, message: str) -> str | None:
    """The install line for a first-party extension command typed without it.

    Only a top-level unknown command on the ``pyrite`` root: a typo inside an
    installed group (``pyrite sw adrz``) or on another root (``pyrite-admin``)
    keeps the plain --help hint, because installing the extension would not
    make that command exist there.
    """
    if ctx is None or ctx.parent is not None or ctx.command_path != "pyrite":
        return None
    match = re.fullmatch(r"No such command '([^']+)'\.", message)
    if match is None:
        return None
    directory = _EXTENSION_COMMAND_INSTALLS.get(match.group(1))
    if directory is None:
        return None
    return extension_install_line(directory)


def _print_click_error(error: Any, fmt: str) -> None:
    """Answer a click error raised while parsing: one refusal document on
    stdout in ``fmt``, one plain line on stderr. The caller exits with the
    error's own code (2 for a usage error)."""
    from ..cli.outcome import REFUSED

    is_usage = _is_a(error, "UsageError")
    message = error.format_message()
    ctx = getattr(error, "ctx", None)
    suggestion = f"Try '{ctx.command_path} --help' for help." if ctx is not None else None
    # Typer 0.29 flattens click's NoSuchCommand into a plain UsageError, so
    # recognise it by its message rather than by the exception class.
    if is_usage and ctx is not None and message.startswith("No such command "):
        install_line = _extension_install_hint(ctx, message)
        if install_line is not None:
            # A first-party extension command that is not installed: say how
            # to install it (#1457); the commands the root has would not help.
            suggestion = install_line
        else:
            # A missing subcommand on a group: name the commands that do exist,
            # so the refusal points at something runnable instead of only
            # --help.
            names = [
                name
                for name in ctx.command.list_commands(ctx)
                if not getattr(ctx.command.get_command(ctx, name), "hidden", False)
            ]
            if names:
                suggestion = (
                    f"{ctx.command_path} has: {', '.join(names)}. "
                    f"Try '{ctx.command_path} --help' for help."
                )
    payload = {
        "outcome": REFUSED,
        **build_error(message, "USAGE_ERROR" if is_usage else "ERROR", suggestion=suggestion),
    }
    _tell_a_person(error)
    answer = _error_answer(payload, fmt)
    if answer.text is not None:
        typer.echo(answer.text)
    elif answer.show is not None:
        answer.show()


def _flush(stream: Any) -> None:
    try:
        stream.flush()
    except Exception:  # a closed or missing stream has nothing to flush
        pass


def _flush_c_stdio() -> None:
    """Native code that printed with C's ``printf`` left its text in C's own
    buffer, which a pipe does not flush until the process exits. Best effort:
    where there is no libc to ask (Windows), that text is a stated limit."""
    try:
        import ctypes

        ctypes.CDLL(None).fflush(None)
    except Exception:
        pass


class _StdoutWatch:
    """Holds back everything written to stdout while it is on (ADR-0046,
    decision 8), at two levels, into one temporary file:

    - ``sys.stdout`` is replaced: ``print``, ``typer.echo``, a Rich
      ``Console()`` that was given no file, ``sys.stdout.write``.
    - Descriptor 1 is pointed at the file: ``os.write(1, ...)``, a child
      process that inherits stdout, ``sys.__stdout__``, ``/dev/stdout``, and a
      stream or ``Console(file=sys.stdout)`` that a module took at import.

    ``stop`` puts both back as it found them and returns what was written. A
    watch started inside another (a body that runs the app again) saves and
    restores the outer watch's stream, so they nest.

    When descriptor 1 cannot be duplicated (stdout is closed) or no temporary
    file can be made, only ``sys.stdout`` is watched.
    """

    def __init__(self) -> None:
        self._python_stream = sys.stdout
        # What is already in a buffer was written before the body: it is not
        # the body's, and it must not land in the file. Both streams, because
        # `stop` flushes both (under CliRunner they are different objects).
        _flush(self._python_stream)
        _flush(sys.__stdout__)
        _flush_c_stdio()
        self._saved_descriptor: int | None = None
        self._file: Any
        try:
            self._file = tempfile.TemporaryFile()
        except OSError:
            self._file = io.BytesIO()
        else:
            try:
                saved = os.dup(1)
            except OSError:
                pass
            else:
                try:
                    os.dup2(self._file.fileno(), 1)
                except OSError:
                    os.close(saved)
                else:
                    self._saved_descriptor = saved
        self._stream = io.TextIOWrapper(
            self._file, encoding="utf-8", errors="replace", write_through=True
        )
        sys.stdout = self._stream

    def stop(self) -> bytes:
        # A write through the original stream object (kept from import, or
        # ``sys.__stdout__``) may still be in that object's buffer. Flush it
        # while descriptor 1 is still the file, or it lands on the real stdout
        # after the root's document.
        for stream in (self._stream, self._python_stream, sys.__stdout__):
            _flush(stream)
        _flush_c_stdio()
        sys.stdout = self._python_stream
        if self._saved_descriptor is not None:
            os.dup2(self._saved_descriptor, 1)
            os.close(self._saved_descriptor)
            self._saved_descriptor = None
        try:
            self._stream.detach()
            self._file.seek(0)
            return self._file.read()
        except ValueError:
            # The command closed the stream it was given. What it wrote before
            # that cannot be read back, and it is not nothing.
            return b"(the command closed stdout)\n"
        finally:
            self._file.close()


_NOT_RETURNED: Any = object()
_BODY = "__pyrite_body__"


class _BodyGuard:
    """One per run of a root group. It learns from the shared ``--format``
    option which command is about to run, and watches stdout from the moment
    click calls that command's body until the root has decided (decision 7)."""

    def __init__(self) -> None:
        self.entered = False
        #: The object the body returned. The root renders this object and no
        #: other: a group's result callback cannot swap it on the way up.
        self.returned: Any = _NOT_RETURNED
        #: The format asked for, read when the body starts: the body cannot
        #: change the format its answer is printed in.
        self.format: str | None = None
        #: The command declared ``OUTPUT_FORMAT_UNASKED`` and no format was
        #: asked for: its outcome is printed as text, a refusal in the
        #: default format (#1691).
        self.unasked = False
        self._watch: _StdoutWatch | None = None

    def watch_body_of(self, ctx: Any) -> None:
        """Called by the shared option's callback, while click is parsing."""
        from ..cli.output import UNASKED_META_KEY, declares_shared_format, requested_format

        command = ctx.command
        body = getattr(command.callback, _BODY, command.callback)
        if body is None or not declares_shared_format(command):
            return

        @functools.wraps(body)
        def entered(*args: Any, **kwargs: Any) -> Any:
            if not self.entered:
                self.format = requested_format(ctx)
                self.unasked = self.format is None and bool(ctx.meta.get(UNASKED_META_KEY))
            self._enter()
            self.returned = _NOT_RETURNED
            self.returned = body(*args, **kwargs)
            return self.returned

        setattr(entered, _BODY, body)
        command.callback = entered

    def _enter(self) -> None:
        # Once: a body entered again (``ctx.invoke`` of the running command)
        # is still inside the first watch.
        if not self.entered:
            self.entered = True
            self._watch = _StdoutWatch()

    def stop(self) -> bytes:
        watch, self._watch = self._watch, None
        return watch.stop() if watch is not None else b""


@dataclass
class _Answer:
    """What the root will print and the exit code it will give."""

    code: int
    #: A machine format's one document, already serialised.
    text: str | None = None
    #: ``--format rich``: prints for a person.
    show: Callable[[], None] | None = None


def _error_answer(payload: dict[str, Any], fmt: str) -> _Answer:
    if fmt == "rich":
        return _Answer(1, show=lambda: _print_error_line(payload))
    if fmt == "json":
        return _Answer(1, text=json.dumps(payload))
    from ..formats import format_response

    return _Answer(1, text=format_response(payload, fmt)[0])


def _outcome_answer(outcome: Any, fmt: str) -> _Answer:
    from ..cli.outcome import EXIT_CODES, document, print_fields

    outcome.payload()  # refuses a kind or data the root cannot print, in any format
    code = EXIT_CODES[outcome.kind]
    if fmt != "rich":
        return _Answer(code, text=document(outcome, fmt))

    def show() -> None:
        from pyrite.cli.output import cli_console

        (outcome.rich or print_fields)(cli_console(), outcome.data)

    return _Answer(code, show=show)


def _named(exc: BaseException) -> str:
    """An exception's class, and the exit code it asked for if it had one.
    Never raises: it runs where the root is already answering NO_OUTCOME."""
    try:
        if isinstance(exc, SystemExit):
            code = exc.code
        elif isinstance(exc, typer.Exit):
            code = getattr(exc, "exit_code", None)
        else:
            code = None
        return type(exc).__name__ + (f" (exit code {code!r})" if code is not None else "")
    except BaseException:
        return type(exc).__name__


def _emit(answer: _Answer, fmt: str) -> None:
    """Print the answer and exit with its code. A renderer that raises or
    exits is one more way out that is not the root's."""
    if answer.text is not None:
        typer.echo(answer.text)
    elif answer.show is not None:
        try:
            answer.show()
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            logger.debug("rendering raised %s", type(exc).__name__, exc_info=exc)
            answer = _error_answer(_no_outcome_payload(f"rendering raised {_named(exc)}"), fmt)
            if answer.text is not None:
                typer.echo(answer.text)
            elif answer.show is not None:
                answer.show()
    if answer.code:
        raise typer.Exit(answer.code)


class PyriteCLIGroup(TyperGroup):
    """Root command group for `pyrite`, `pyrite-admin` and `pyrite-read`.

    The one point a command's result passes through (ADR-0046). Subcommands
    run inside the root group's ``invoke``, so this covers every command of
    the three CLIs, plugins' included, in a process and under ``CliRunner``.

    **A command that declares the shared ``--format`` option is on the
    contract, and this is its only way out.** From the moment click calls its
    body until this method has decided, exactly these are accepted:

    - a returned value whose type is exactly ``Outcome``, and which is the
      object the body returned: rendered here in the format asked for; the
      exit code is read here from ``EXIT_CODES`` (0 done, 3 partial, 1
      nothing);
    - a raised ``PyriteError``: the error shape plus ``"outcome": "error"``,
      in that format, exit 1;
    - a raised ``ValueError``: the same with code ``ERROR`` (transitional,
      until services raise ``ValidationError``; the traceback goes to the
      DEBUG log);
    - ``KeyboardInterrupt``, which passes through: Ctrl-C must keep working.

    Everything else is answered ``NO_OUTCOME``, exit 1, in the format asked
    for: any other return value (``None``, a dict, an ``Outcome`` subclass),
    any other exception (``typer.Exit``, ``SystemExit``, ``Abort``, a click
    error with its own code, a usage error raised by the body, a crash; the
    ``except`` below lists what is allowed, not what is forbidden), any byte
    written to stdout (``sys.stdout`` or descriptor 1; it is moved to stderr,
    not lost), and a payload or renderer that raises or exits. In a machine
    format stdout then holds one document and nothing else.
    ``tests/test_cli_outcome.py`` plants each of these as the body of every
    command on the contract and runs it through the real roots.

    What this does not cover, on purpose or because nothing in the process
    can:

    - **Before the body.** Click is parsing: ``--help`` exits 0, a usage error is a
      ``USAGE_ERROR`` document and exits 2 (``_answered``), and a parameter callback runs unwatched. (A command on the
      contract declares no callback but the shared option's; the registry
      test checks that.)
    - **Stderr is open**: progress, warnings, the ``-f`` notice. A command that
      writes a failure there and returns ``done`` is not caught.
    - **A rich renderer chooses its words.** The kind, the exit code and every
      machine format are still decided here. Text a renderer printed before it
      raised stays above the ``NO_OUTCOME`` line.
    - **Root-context close callbacks**: drained inside this method's guard,
      before the answer is published; their prints or exits are NO_OUTCOME.
    - **After this method returns**: ``os._exit`` (exit 0, empty stdout, which
      no outcome ever is), an ``atexit`` handler, a thread that outlives the
      command, a buffer of the command's own over descriptor 1 that is
      flushed at exit.
    - **Not this process's stdout as the root holds it**: ``/dev/tty``; a
      duplicate of descriptor 1 (one taken before the body started, or the
      root's own saved one); a child the command forks, which returns through
      this method too and prints a second document.
    - **A command that reaches into the root**: its guard in ``ctx.meta``,
      ``EXIT_CODES``, this module. It shares the interpreter; nothing here can
      stop code that sets out to defeat it. The guard is for mistakes.
    - **A prompt** writes to stdout, so a command on the contract cannot ask
      one (ADR-0046, open question).

    A command that does not declare the shared option is not watched and
    nothing changes for it: it prints its own result, its stdout is never held
    back, and its exceptions pass through, except a refused config save
    (#377), which is one error line and exit 1. If it returns an ``Outcome``
    (a plugin, decision 5), that is rendered here in the default format.
    Its own private ``--format`` parameter is not the shared contract and
    does not choose that rendering. An unsupported ``PYRITE_FORMAT`` is a
    usage error for the shared option, but falls back to JSON for a legacy
    Outcome. These two legacy behaviours are outside the shared-option
    guarantee (#838). A standalone sub-app needs this root to join it.

    Root-context close callbacks run here, before the guard ends and before
    the answer is emitted. A cleanup print or exit cannot append a second
    document or replace the decided exit code. A printed body followed by a
    refusal is NO_OUTCOME; the original refusal reason is retained on stderr.
    """

    def main(
        self,
        args: Any = None,
        prog_name: Any = None,
        complete_var: Any = None,
        standalone_mode: bool = True,
        *rest: Any,
        **extra: Any,
    ) -> Any:
        """Mark the run standalone or not for ``make_context`` and ``invoke``.

        Only a standalone run (the default: the console script, ``CliRunner``)
        answers a click error with a document. ``standalone_mode=False`` is a
        caller that wants the exception, and gets it as before.
        """
        tokens = (
            _STANDALONE.set(standalone_mode),
            _ARGV.set(tuple(sys.argv[1:] if args is None else args)),
        )
        try:
            return super().main(args, prog_name, complete_var, standalone_mode, *rest, **extra)
        finally:
            _ARGV.reset(tokens[1])
            _STANDALONE.reset(tokens[0])

    def make_context(self, info_name: Any, args: Any, parent: Any = None, **extra: Any) -> Any:
        """A click error while the root parses its own arguments (``pyrite
        --bogus``) is answered here; see ``_answered``."""
        with _answered(watch_stdout=False):
            return super().make_context(info_name, args, parent=parent, **extra)

    def invoke(self, ctx):
        """Run the command, answering any click error or ``Abort`` that leaves
        it as ``_answered`` says. A usage error is a JSON refusal on stdout,
        exit 2 (#303; ADR-0046, amendment 2026-10-15)."""
        with _answered(watch_stdout=True):
            return self._invoke(ctx)

    def _invoke(self, ctx):
        from ..cli.outcome import Outcome
        from ..cli.output import BODY_GUARD_META_KEY
        from ..exceptions import ConfigSaveRefusedError, StorageError

        if BODY_GUARD_META_KEY in ctx.meta:
            # A PyriteCLIGroup mounted under another: the outer one decides.
            return super().invoke(ctx)
        guard = ctx.meta[BODY_GUARD_META_KEY] = _BodyGuard()

        raised: BaseException | None = None
        result: Any = None
        try:
            result = super().invoke(ctx)
        except BaseException as exc:
            if not guard.entered:
                if isinstance(exc, ConfigSaveRefusedError):
                    cli_error(str(exc), error_code="CONFIG_SAVE_REFUSED")
                if isinstance(exc, StorageError):
                    cli_error_from(exc, _format_in(_ARGV.get()))
                raise
            raised = exc

        if not guard.entered:
            if type(result) is Outcome:
                _emit(_outcome_answer(result, _default_format()), _default_format())
            return result

        fmt = guard.format or _default_format()
        # Click normally closes the root after invoke returns. Drain its
        # ExitStack while stdout is still held; the later close is idempotent.
        try:
            try:
                ctx.close()
            except KeyboardInterrupt:
                raise
            except BaseException as exc:
                if not isinstance(raised, KeyboardInterrupt):
                    raised = exc
            # Still watched: serialising a payload can print or raise too.
            try:
                answer = self._decide(
                    guard,
                    fmt,
                    result,
                    raised,
                    self._outcome_format(guard, fmt),
                    self._refusal_format(guard, fmt, raised),
                )
            except KeyboardInterrupt:
                raise
            except BaseException as exc:
                logger.debug("the root could not render the answer", exc_info=exc)
                answer = _error_answer(
                    _no_outcome_payload(f"its result could not be rendered ({_named(exc)})"), fmt
                )
        finally:
            held = guard.stop()
            if held:
                try:
                    sys.stderr.write(held.decode("utf-8", errors="replace"))
                    sys.stderr.flush()
                except Exception:  # no stderr to move it to; the answer still stands
                    pass
        if held:
            if isinstance(raised, PyriteError | ValueError):
                typer.echo(public_text(raised, log=logger, local=True), err=True)
            answer = _error_answer(
                _no_outcome_payload(
                    f"the command wrote {len(held)} bytes to stdout itself (moved to stderr)"
                ),
                fmt,
            )
        _emit(answer, fmt)
        return result

    @staticmethod
    def _outcome_format(guard: _BodyGuard, fmt: str) -> str:
        """The format a returned outcome is printed in: ``fmt``, unless the
        command declared ``OUTPUT_FORMAT_UNASKED`` and no format was asked for,
        when it is text for a person (a refusal stays in ``fmt``, #1691)."""
        from ..cli.output import UNASKED_OUTCOME_FORMAT

        return UNASKED_OUTCOME_FORMAT if guard.unasked else fmt

    @staticmethod
    def _refusal_format(guard: _BodyGuard, fmt: str, raised: BaseException | None) -> str:
        """The format a refusal is printed in: ``fmt``, unless the command
        declared ``OUTPUT_FORMAT_UNASKED`` and no format was asked for. Then it
        is the shape the command printed before it joined the contract: its own
        refusals as one ``ERROR [CODE]`` line, and a storage fault, which only
        this root printed, in ``fmt`` (the JSON error shape) (#1691)."""
        from ..cli.output import UNASKED_REFUSAL_FORMAT
        from ..exceptions import StorageError

        if guard.unasked and not isinstance(raised, StorageError):
            return UNASKED_REFUSAL_FORMAT
        return fmt

    @staticmethod
    def _decide(
        guard: _BodyGuard,
        fmt: str,
        result: Any,
        raised: BaseException | None,
        outcome_fmt: str | None = None,
        refusal_fmt: str | None = None,
    ) -> _Answer:
        """The allow-list. Each branch names something accepted; the last
        lines are everything else. A refusal is printed in ``refusal_fmt``,
        a returned outcome in ``outcome_fmt``, each ``fmt`` unless given;
        anything else (``NO_OUTCOME``) in ``fmt``."""
        from ..cli.outcome import Outcome

        if isinstance(raised, KeyboardInterrupt):
            raise raised
        if isinstance(raised, PyriteError | ValueError):
            return _error_answer(_refusal_payload(raised), refusal_fmt or fmt)
        if raised is None and type(result) is Outcome and result is guard.returned:
            return _outcome_answer(result, outcome_fmt or fmt)

        if raised is not None:
            logger.debug("CLI command raised %s", type(raised).__name__, exc_info=raised)
            what = f"the command raised {_named(raised)}"
        elif result is not guard.returned:
            what = "what the command returned was replaced before it reached the root"
        else:
            what = f"the command returned {type(result).__name__}, not an Outcome"
        return _error_answer(_no_outcome_payload(what), fmt)
