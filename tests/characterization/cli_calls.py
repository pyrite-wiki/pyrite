"""One recorded walk of the CLI command tree, for the CLI characterization golden.

REST and MCP each have a golden that pins every route or tool once
(``test_rest_matrix.py``, ``test_mcp_matrix.py``); a contract change shows as a
diff to ``goldens/``. The CLI had none: each property test walked the tree
again itself (test architecture review 2026-12-03, item 4). This module walks
it once and returns one row per leaf command of ``pyrite``, ``pyrite-admin``
and ``pyrite-read``, keyed ``"{root} {path}"``:

- ``params``: each option and argument as declared: its spellings, what it
  takes (``outcome_walk.param_kind``), its choices, its numeric range
  (``min``/``max``/``clamp``), and whether it is required, repeatable or a
  flag. Help text and defaults are left out: they change without the contract
  changing.
- ``shared_format`` / ``short_format``: whether the command declares the shared
  ``--format`` option, and the deprecated ``-f`` spelling of it (#303).
- ``unknown_option``: what the real root answers for ``<command>
  --no-such-option-zz``, through the root's ``main`` as the console script runs
  it (``CliRunner``), on both routes Typer can draw a click error by: Rich
  installed (``rich``) and not (``no_rich``, ``typer.core.HAS_RICH`` off). Each
  is the exit code, the shape of stdout (the JSON document's keys and fields
  that do not depend on wording) and of stderr (empty or text, a Rich box, an
  ANSI escape). A command that accepts extra arguments has no unknown option to
  refuse and records ``"accepts extra arguments"``.

The walk is one function so a test module calls it once
(``test_cli_matrix.py``), and property tests read the golden instead of
walking again. What the walk records is a reading of the code, never what a
property expects: the property tests assert on the table.

The roots are imported here by name, not only through ``outcome_walk``'s
``importlib`` lookup, so ``scripts/test-affected``'s import walker selects the
golden when any of them changes.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

import pyrite.admin_cli  # noqa: F401  (see the module docstring: import selection)
import pyrite.cli  # noqa: F401
import pyrite.read_cli  # noqa: F401
import pyrite.utils.errors  # noqa: F401
from pyrite.cli.output import declares_shared_format
from tests.outcome_walk import (
    ROOTS,
    leaves,
    param_choices,
    param_kind,
    root_app,
    takes_short_format,
)

GOLDEN_NAME = "cli"

#: The option no command declares.
BAD_OPTION = "--no-such-option-zz"

#: Box-drawing characters Rich uses for its panels.
_BOX = re.compile("[─-╿]")
_ANSI = "\x1b"

ACCEPTS_EXTRA = "accepts extra arguments"


def command_key(root: str, path: tuple[str, ...]) -> str:
    return " ".join((root, *path))


def live_commands() -> dict[str, tuple[str, tuple[str, ...], Any]]:
    """Every leaf command of every root, keyed as the golden is. Cheap: no
    command is invoked."""
    found: dict[str, tuple[str, tuple[str, ...], Any]] = {}
    for root in ROOTS:
        for path, cmd in leaves(typer.main.get_command(root_app(root))):
            found[command_key(root, path)] = (root, path, cmd)
    return found


def _range(param) -> dict[str, Any]:
    """``min``/``max``/``clamp`` where the parameter declares any: click's
    ``IntRange``/``FloatRange`` up to Typer 0.28, ``ParameterInfo`` from 0.29."""
    source = getattr(param, "type", None)
    if source is None:
        source = param.type_descriptor.parameter_info
    out: dict[str, Any] = {}
    for name in ("min", "max"):
        value = getattr(source, name, None)
        if value is not None:
            out[name] = value
    if out and getattr(source, "clamp", False):
        out["clamp"] = True
    return out


#: Click's type names up to Typer 0.28, spelled as Typer 0.29's annotations are,
#: so the golden does not move with the Typer release (``param_kind``'s docstring).
_KIND_SPELLINGS = {"int": "integer", "int range": "integer", "float range": "float", "str": "text"}


def _kind(param) -> str:
    kind = param_kind(param) or "text"
    return _KIND_SPELLINGS.get(kind, kind)


def _param(param) -> dict[str, Any]:
    row: dict[str, Any] = {"name": param.name, "kind": _kind(param)}
    if param.param_type_name == "argument":
        row["argument"] = True
    else:
        row["opts"] = sorted([*param.opts, *getattr(param, "secondary_opts", ())])
    if row["kind"] == "choice":
        row["choices"] = param_choices(param)
    if row["kind"] in ("integer", "float"):
        row.update(_range(param))
    if param.required:
        row["required"] = True
    if getattr(param, "multiple", False) or (getattr(param, "nargs", 1) == -1):
        row["multiple"] = True
    if getattr(param, "is_flag", False):
        row["flag"] = True
    return row


def _stdout_shape(stdout: str) -> Any:
    if not stdout.strip():
        return "empty"
    try:
        doc = json.loads(stdout)
    except ValueError:
        return "text"
    if not isinstance(doc, dict):
        return "json"
    return {
        "keys": sorted(doc),
        "outcome": doc.get("outcome"),
        "error_code": doc.get("error_code"),
        "retryable": doc.get("retryable"),
        "error_names_the_option": BAD_OPTION in str(doc.get("error", "")),
        "suggestion_names_help": "--help" in str(doc.get("suggestion", "")),
    }


def _stderr_shape(stderr: str) -> dict[str, Any]:
    return {
        "text": bool(stderr.strip()),
        "box": bool(_BOX.search(stderr)),
        "ansi": _ANSI in stderr,
    }


def _unknown_option(root: str, path: tuple[str, ...], *, rich: bool) -> dict[str, Any]:
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("PYRITE_FORMAT", raising=False)
        mp.setattr("typer.core.HAS_RICH", rich)
        result = CliRunner().invoke(root_app(root), [*path, BAD_OPTION])
    return {
        "exit_code": result.exit_code,
        "stdout": _stdout_shape(result.stdout),
        "stderr": _stderr_shape(result.stderr),
    }


def record(root: str, path: tuple[str, ...], cmd) -> dict[str, Any]:
    """The golden row for one command (see the module docstring)."""
    extra = cmd.context_settings.get("ignore_unknown_options") or cmd.context_settings.get(
        "allow_extra_args"
    )
    return {
        "params": [_param(p) for p in cmd.params],
        "shared_format": bool(declares_shared_format(cmd)),
        "short_format": bool(takes_short_format(cmd)),
        "unknown_option": ACCEPTS_EXTRA
        if extra
        else {
            "rich": _unknown_option(root, path, rich=True),
            "no_rich": _unknown_option(root, path, rich=False),
        },
    }


def walk() -> dict[str, dict[str, Any]]:
    """The whole table: one row per leaf command, every command invoked twice."""
    return {key: record(root, path, cmd) for key, (root, path, cmd) in live_commands().items()}


@pytest.fixture(scope="module")
def cli_walk() -> dict[str, dict[str, Any]]:
    """The walk, once per module that imports this fixture
    (``from tests.characterization.cli_calls import cli_walk``): every leaf
    command invoked, its rows returned. Defined here rather than in a conftest
    so a module opts in by import, and a change to it selects only those
    modules."""
    return walk()


def load_cli_golden() -> dict[str, dict[str, Any]]:
    """The recorded table, for property tests anywhere in the suite.
    ``test_cli_matrix.test_the_cli_golden_is_the_live_tree`` is what makes it
    the live tree; a property test reading it walks nothing."""
    from tests.characterization.golden_io import load

    return load(GOLDEN_NAME)


# --------------------------------------------------------------------------
# The scenario axis, on a first set of commands (#2115 spike)
# --------------------------------------------------------------------------

SCENARIO_GOLDEN_NAME = "cli_scenarios"

#: The commands the scenario axis covers so far: ten, across three families
#: (an entry, a KB, tasks). ``{kb}`` and ``{id}`` are filled per scenario.
#: Where the KB goes (``-k`` or positional) is the command's own declaration,
#: in its ``params`` row of ``cli.json``; the entry id and query are the only
#: values a command needs from outside the golden.
SCENARIO_COMMANDS: dict[str, list[str]] = {
    "pyrite get": ["get", "{id}", "-k", "{kb}"],
    "pyrite search": ["search", "alpha", "-k", "{kb}"],
    "pyrite backlinks": ["backlinks", "{id}", "-k", "{kb}"],
    "pyrite tags": ["tags", "-k", "{kb}"],
    "pyrite kb health": ["kb", "health", "-k", "{kb}"],
    "pyrite kb schema show": ["kb", "schema", "show", "{kb}"],
    "pyrite qa status": ["qa", "status", "{kb}"],
    "pyrite links orphans": ["links", "orphans", "-k", "{kb}"],
    "pyrite task list": ["task", "list", "-k", "{kb}"],
    "pyrite sw adrs": ["sw", "adrs", "-k", "{kb}"],
}

#: The seeded world (``scenario_world``): KB ``notes`` holds entry ``alpha``;
#: KB ``gone`` is registered and its directory removed.
SCENARIOS: dict[str, tuple[str, str]] = {
    "succeeds": ("notes", "alpha"),
    "kb_not_found": ("no-such-kb", "alpha"),
    "entry_not_found": ("notes", "no-such-id"),
    "kb_directory_gone": ("gone", "alpha"),
}

SCENARIO_ENTRY = "---\nid: alpha\ntitle: Alpha\ntype: note\n---\nAlpha body.\n"


def _answer_shape(result) -> dict[str, Any]:
    """Exit code, which stream answered, and the document's codes: never
    message text or result content, which change without the contract
    changing (#2115 groom, golden churn)."""
    shape: dict[str, Any] = {"exit_code": result.exit_code}
    out = result.stdout.strip()
    try:
        doc = json.loads(out) if out else None
    except ValueError:
        shape["stdout"] = "text"
    else:
        if doc is None:
            shape["stdout"] = "empty"
        elif isinstance(doc, dict) and "error_code" in doc:
            shape["stdout"] = {
                "keys": sorted(doc),
                "error_code": doc["error_code"],
                "retryable": doc.get("retryable"),
            }
        else:
            shape["stdout"] = "json " + type(doc).__name__
    shape["stderr"] = bool(result.stderr.strip())
    return shape


def walk_scenarios(world) -> dict[str, Any]:
    """Every ``SCENARIO_COMMANDS`` command in every scenario, ``--format json``,
    against ``world`` (``tests._world.World``). A scenario that needs an entry
    id is ``"n/a"`` for a command that takes none."""
    rows: dict[str, Any] = {}
    for key, template in SCENARIO_COMMANDS.items():
        for scenario, (kb, entry_id) in SCENARIOS.items():
            if scenario == "entry_not_found" and "{id}" not in template:
                continue
            args = [a.format(kb=kb, id=entry_id) for a in template]
            with pytest.MonkeyPatch.context() as mp:
                mp.delenv("PYRITE_FORMAT", raising=False)
                result = world.cli(*args, "--format", "json")
            rows[f"{key} | {scenario}"] = _answer_shape(result)
    return rows
