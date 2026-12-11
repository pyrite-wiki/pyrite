"""CLI refusals answer the exception's own code (#2239).

Three refusals printed a generic `ERROR` while REST and MCP answered with the
class's code for the same exception:

- `pyrite kb add` on an already-registered name, which REST answers `409`
  `CONFLICT` and MCP `CONFLICT`;
- `pyrite import` into a read-only KB;
- `pyrite delete --force` in a read-only KB.

`_kb_error`, `_cli_err` and `delete`'s fallback each kept their own
`isinstance` chain and fell back to `ERROR` for every class the chain did not
name. All three now read `cli_error_code` (one table, in `pyrite/utils/errors.py`),
and `_kb_error` keeps its one call-site spelling: `kb remove` of a config KB
answers `PERMISSION_DENIED`, the code that command shipped with, not the
class's `KB_PROTECTED` (#2239 does not move a public surface).
Each site is driven through the real command here, on a `tests._world` world,
and each asserts the refusal left its KB alone.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.utils.errors import cli_error_code
from tests._world import World

WRITABLE = "kb"
READ_ONLY = "ro"
ENTRY_ID = "kept"


def _world(cli_world, tmp_path: Path) -> World:
    """A writable KB and a read-only one with an entry the refusals would touch."""
    world = cli_world(
        kbs=[
            KBConfig(name=WRITABLE, path=tmp_path / "kb", kb_type="generic"),
            KBConfig(name=READ_ONLY, path=tmp_path / "ro", kb_type="generic", read_only=True),
        ]
    )
    world.add_entry(
        READ_ONLY,
        f"---\nid: {ENTRY_ID}\ntitle: Kept\ntype: note\n---\n\nBody.\n",
    )
    return world


def _code(result) -> str:
    """The error code a command answered: the JSON payload's, or the rich line's."""
    out = result.stdout
    if out.lstrip().startswith("{"):
        return json.loads(out)["error_code"]
    match = re.search(r"ERROR \[([A-Z_]+)\]", out)
    assert match is not None, out
    return match.group(1)


def _files(path: Path) -> dict[str, bytes]:
    """Every file under ``path``, so a refusal that wrote one shows up."""
    return {
        file.relative_to(path).as_posix(): file.read_bytes()
        for file in sorted(path.rglob("*"))
        if file.is_file()
    }


def _registry(world: World) -> list[tuple[str, str]]:
    listed = world.cli("kb", "list", "--format", "json")
    assert listed.exit_code == 0, listed.output
    return sorted((kb["name"], kb["path"]) for kb in json.loads(listed.stdout)["kbs"])


def _duplicate_kb_add(world: World, tmp_path: Path):
    """`kb add` of a registered name; the registry keeps one row for it."""
    before = _registry(world)
    config_before = (world.config_dir / "config.yaml").read_bytes()
    result = world.cli("kb", "add", str(world.kb_path(WRITABLE)), "--name", WRITABLE)
    assert _registry(world) == before
    assert (world.config_dir / "config.yaml").read_bytes() == config_before
    return result


def _import_into_read_only(world: World, tmp_path: Path):
    """`import` into a read-only KB; not one file in it changes."""
    source = tmp_path / "import.json"
    source.write_text(
        json.dumps({"entries": [{"entry_type": "note", "title": "Imported"}]}),
        encoding="utf-8",
    )
    before = _files(world.kb_path(READ_ONLY))
    result = world.cli("import", str(source), "-k", READ_ONLY)
    assert _files(world.kb_path(READ_ONLY)) == before
    return result


def _delete_in_read_only(world: World, tmp_path: Path):
    """`delete --force` in a read-only KB; the entry's bytes stay."""
    before = _files(world.kb_path(READ_ONLY))
    result = world.cli("delete", ENTRY_ID, "-k", READ_ONLY, "--force", "--format", "json")
    assert _files(world.kb_path(READ_ONLY)) == before
    return result


@pytest.mark.parametrize(
    ("site", "expected", "drive"),
    [
        ("kb add of a registered name", "CONFLICT", _duplicate_kb_add),
        ("import into a read-only KB", "KB_READ_ONLY", _import_into_read_only),
        ("delete --force in a read-only KB", "KB_READ_ONLY", _delete_in_read_only),
    ],
    ids=["kb-add-duplicate", "import-read-only", "delete-read-only"],
)
def test_the_cli_refusal_answers_the_exceptions_code(cli_world, tmp_path, site, expected, drive):
    world = _world(cli_world, tmp_path)
    result = drive(world, tmp_path)
    assert result.exit_code == 1, result.output
    assert _code(result) == expected, f"{site}: {result.output}"


# ---------------------------------------------------------------------------
# Controls: the three refusals this change must not move.
# ---------------------------------------------------------------------------


def test_kb_remove_of_a_config_kb_is_still_permission_denied(cli_world, tmp_path):
    """The public code `kb remove` shipped with: `PERMISSION_DENIED`, not the
    class's `KB_PROTECTED`, and the registry row stays."""
    world = _world(cli_world, tmp_path)
    before = _registry(world)
    result = world.cli("kb", "remove", WRITABLE, "--force")
    assert result.exit_code == 1, result.output
    assert _code(result) == "PERMISSION_DENIED"
    assert _registry(world) == before


def test_a_missing_entry_is_still_not_found(cli_world, tmp_path):
    world = _world(cli_world, tmp_path)
    result = world.cli("delete", "no-such-entry", "-k", WRITABLE, "--force", "--format", "json")
    assert result.exit_code == 1, result.output
    assert _code(result) == "NOT_FOUND"


def test_a_plain_value_error_is_still_error():
    """The fallback is for exceptions with no code of their own, and stays."""
    assert cli_error_code(ValueError("bad value")) == "ERROR"


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        # The class's own code reaches the CLI unchanged.
        ("KBNotFoundError", "KB_NOT_FOUND"),
        ("ValidationError", "VALIDATION_FAILED"),
        ("PyriteError", "INTERNAL_ERROR"),
        # The documented CLI spellings in `_CLI_CODE_OVERRIDES`, not the class's.
        ("EntryNotFoundError", "NOT_FOUND"),
        # KBProtectedError's class code; `_kb_error` keeps PERMISSION_DENIED
        # for `kb remove` at its own call site.
        ("KBProtectedError", "KB_PROTECTED"),
        ("KBAlreadyExistsError", "CONFLICT"),
    ],
)
def test_the_cli_spelling_of_each_class(exc: str, expected: str):
    """One table answers for every class, including the ones no single command
    reaches with a plain name."""
    import pyrite.exceptions as exceptions

    assert cli_error_code(getattr(exceptions, exc)("x")) == expected
