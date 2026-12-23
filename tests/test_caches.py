"""A cached object is the one a fresh build would give (#2695).

`tests/_caches.py` keeps expensive objects for a worker's life. These tests pin
each cache's key: every way a test in this suite can change the thing cached
gives a fresh build, and using a cached object leaves it as built.
"""

from __future__ import annotations

import enum
import functools
import inspect
from typing import Annotated

import pytest
import typer
from typer.testing import CliRunner

from pyrite.cli import app as pyrite_app
from tests import _caches

pytestmark = pytest.mark.skipif(not _caches.ENABLED, reason="PYRITE_TEST_CACHES=0")

SHARED = typer.Option("--shared", help="a module-level option")
PLAIN_ANNOTATED = Annotated[str, typer.Option("--plain", help="held by the annotation itself")]


def _tree(app):
    return _caches.command_tree(app, typer.main.get_command)


#: click makes a command's `--help` option on first use and keeps it there: a
#: memo of what the command already determines, absent from an unused build.
_MEMO = "_help_option"


def _shape(value, depth=0):
    """A click tree as plain data: every attribute of every group, command,
    parameter and parameter type. A function is its qualified name, since each
    build wraps the callbacks anew."""
    assert depth < 40, "the tree refers to itself"
    if isinstance(value, dict):
        return {k: _shape(v, depth + 1) for k, v in value.items() if k != _MEMO}
    if isinstance(value, list | tuple | set | frozenset):
        return [_shape(v, depth + 1) for v in value]
    if isinstance(value, type) or callable(value) and hasattr(value, "__qualname__"):
        return f"{value.__module__}.{value.__qualname__}"
    if hasattr(value, "__dict__") and not isinstance(value, enum.Enum):
        return {"": type(value).__qualname__, **_shape(vars(value), depth + 1)}
    return value


# -- the CLI command tree ------------------------------------------------------


def _small_app():
    """An app of the test's own, to change as it likes."""
    app, sub = typer.Typer(), typer.Typer()
    # The two options that outlive a test, as they were before the last one.
    SHARED.help, PLAIN_ANNOTATED.__metadata__[0].help = "a module-level option", "in Annotated"

    @app.callback()
    def root():
        """Root."""

    @app.command("one")
    def one(name: str = typer.Option("x", "--name")):
        """One."""
        typer.echo(f"one {name}")

    @app.command()  # named by its function
    def two(shared: Annotated[str, SHARED] = "s"):
        typer.echo("two")

    @app.command("keyword")
    def keyword(*, size: int = typer.Option(1, "--size")):
        typer.echo("keyword")

    def wrapped(name="w"):
        typer.echo("wrapped")

    wrapped.__annotations__["name"] = PLAIN_ANNOTATED

    @app.command(
        "wrapper",
        context_settings={"allow_extra_args": True, "help_option_names": ["--help"]},
    )
    @functools.wraps(wrapped)
    def wrapper(*args, **kwargs):
        return wrapped(*args, **kwargs)

    @sub.command("leaf")
    def leaf():
        typer.echo("leaf")

    app.add_typer(sub, name="sub")
    return app, sub


def test_an_unchanged_app_is_built_once():
    app, _ = _small_app()
    assert _tree(app) is _tree(app)


def test_clirunner_uses_the_cached_tree(monkeypatch):
    app, _ = _small_app()
    CliRunner().invoke(app, ["one"])
    monkeypatch.setattr(typer.main, "get_command_from_info", None)  # a rebuild would call it
    assert CliRunner().invoke(app, ["one"]).stdout == "one x\n"


def _replace_callback(app, sub):
    def other():
        typer.echo("other")

    app.registered_commands[0].callback = other


def _add(app, sub):
    app.command("three")(lambda: None)


def _remove(app, sub):
    app.registered_commands.pop()


def _reorder(app, sub):
    app.registered_commands.reverse()


def _swap_list(app, sub):
    app.registered_commands = app.registered_commands[:1]


def _add_nested(app, sub):
    sub.command("second")(lambda: None)


def _remove_group(app, sub):
    app.registered_groups.clear()


def _swap_root_callback(app, sub):
    @app.callback()
    def root(flag: bool = False):
        """Another root."""


def _edit(attribute, value):
    def edit(app, sub):
        setattr(app.registered_commands[0], attribute, value)

    edit.__name__ = f"edit_{attribute}"
    return edit


def _edit_context_settings_in_place(app, sub):
    app.registered_commands[0].context_settings["ignore_unknown_options"] = True


def _rename_a_context_setting(app, sub):
    """In place, with the same value at the same position."""
    settings = app.registered_commands[3].context_settings
    renamed = {
        "ignore_unknown_options" if k == "allow_extra_args" else k: settings[k] for k in settings
    }
    settings.clear()
    settings.update(renamed)


def _append_to_a_context_setting(app, sub):
    app.registered_commands[3].context_settings["help_option_names"].append("-h")


def _replace_in_a_context_setting(app, sub):
    app.registered_commands[3].context_settings["help_option_names"][0] = "--assist"


def _edit_group(attribute, value):
    def edit(app, sub):
        setattr(app.registered_groups[0], attribute, value)

    edit.__name__ = f"edit_group_{attribute}"
    return edit


def _edit_app_info(app, sub):
    app.info.help = "Another help"


def _edit_app_setting(app, sub):
    app.rich_markup_mode = None if app.rich_markup_mode else "rich"


def _edit_docstring(app, sub):
    app.registered_commands[0].callback.__doc__ = "Edited."


def _edit_defaults(app, sub):
    app.registered_commands[0].callback.__defaults__ = (typer.Option("y", "--name"),)


def _edit_option_in_place(app, sub):
    app.registered_commands[0].callback.__defaults__[0].hidden = True


def _edit_annotated_option_in_place(app, sub):
    SHARED.help = "edited in place, behind a string annotation"


def _edit_name(app, sub):
    app.registered_commands[1].callback.__name__ = "renamed"


def _edit_signature(app, sub):
    callback = app.registered_commands[0].callback
    parameters = [inspect.Parameter("other", inspect.Parameter.KEYWORD_ONLY, default="z")]
    callback.__signature__ = inspect.Signature(parameters)


def _edit_keyword_only_option(app, sub):
    app.registered_commands[2].callback.__kwdefaults__["size"].hidden = True


def _edit_option_in_annotated(app, sub):
    PLAIN_ANNOTATED.__metadata__[0].help = "edited in place, in Annotated"


def _edit_a_wrapped_function(app, sub):
    app.registered_commands[3].callback.__wrapped__.__defaults__ = ("other",)


CHANGES = [
    _edit_name,
    _edit_signature,
    _edit_keyword_only_option,
    _edit_option_in_annotated,
    _edit_a_wrapped_function,
    _replace_callback,
    _add,
    _remove,
    _reorder,
    _swap_list,
    _add_nested,
    _remove_group,
    _swap_root_callback,
    _edit("name", "uno"),
    _edit("hidden", True),
    _edit("help", "Another help"),
    _edit("cls", type("Other", (typer.core.TyperCommand,), {})),
    _edit("deprecated", True),
    _edit_context_settings_in_place,
    _rename_a_context_setting,
    _append_to_a_context_setting,
    _replace_in_a_context_setting,
    _edit_group("name", "other"),
    _edit_group("help", "Another help"),
    _edit_group("hidden", True),
    _edit_app_info,
    _edit_app_setting,
    _edit_docstring,
    _edit_defaults,
    _edit_option_in_place,
    _edit_annotated_option_in_place,
]


@pytest.mark.parametrize("change", CHANGES, ids=lambda c: c.__name__.lstrip("_"))
def test_every_change_to_a_registration_gives_a_fresh_tree(change):
    app, sub = _small_app()
    app.registered_commands[0].context_settings = {}
    before = _tree(app)
    change(app, sub)
    after = _tree(app)
    assert after is not before
    assert _shape(after) == _shape(typer.main.get_command(app))


def test_an_entry_keeps_alive_every_object_its_key_names():
    """An id is reused once its object is freed: an entry that let one go could
    answer for a different command."""
    app, _ = _small_app()
    _tree(app)
    key, (parts, _tree_built) = next(reversed(_caches._trees.items()))
    assert tuple(map(id, parts)) == key


def test_undoing_a_change_gives_the_first_tree_back():
    app, sub = _small_app()
    before = _tree(app)
    first = app.registered_commands[0].callback
    _replace_callback(app, sub)
    assert CliRunner().invoke(app, ["one"]).stdout == "other\n"
    app.registered_commands[0].callback = first
    assert _tree(app) is before
    assert CliRunner().invoke(app, ["one"]).stdout == "one x\n"


def test_a_command_planted_on_the_real_cli_runs_and_then_is_gone():
    runner = CliRunner()
    pyrite_app.command("zz-cache-probe")(lambda: typer.echo("planted"))
    try:
        assert runner.invoke(pyrite_app, ["zz-cache-probe"]).stdout == "planted\n"
    finally:
        pyrite_app.registered_commands.pop()
    assert runner.invoke(pyrite_app, ["zz-cache-probe"]).exit_code == 2


def test_running_commands_leaves_the_shared_tree_as_built(cli_world):
    """Success, a refusal, a usage error and help, then the tree every later
    test in this worker gets is still what a fresh build gives."""
    world = cli_world()
    for args, code in (
        (["kb", "list", "--format", "json"], 0),
        (["create", "-k", "test-kb", "-t", "note", "--title", "T", "-b", "B"], 0),
        (["get", "no-such-entry", "-k", "test-kb"], 1),
        (["kb", "list", "--no-such-option"], 2),
        (["search", "--help"], 0),
    ):
        result = world.cli(*args)
        assert result.exit_code == code, (args, result.output)
    assert _shape(_tree(pyrite_app)) == _shape(typer.main.get_command(pyrite_app))
