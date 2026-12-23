"""Expensive, immutable things the suite builds once per worker (#2695).

Every test still drives the real surface. What is reused is only what a test
cannot tell from a fresh build, and each cache's key is the identity of
everything that, if it changed, would make the cached object wrong. A test that
plants, edits or removes such a thing therefore changes the key and gets a fresh
build; nobody has to remember to clear a cache.

Identity is sound as a key only while the objects are alive (an `id` is reused
once its object is freed), so every entry holds the objects its key names.

`install()` is called once, from `tests/conftest.py`. Run with
`PYRITE_TEST_CACHES=0` to build everything fresh, as the suite did before.
`tests/test_caches.py` pins each key.
"""

from __future__ import annotations

import functools
import os
from collections import OrderedDict
from typing import Any

from typer.models import ParameterInfo

ENABLED = os.environ.get("PYRITE_TEST_CACHES", "1") != "0"


# -- the CLI command tree -----------------------------------------------------

#: More trees than one test needs; a planted tree is dropped soon after its test.
_TREES_KEPT = 8
_trees: OrderedDict[tuple, tuple[list, Any]] = OrderedDict()


@functools.cache
def _names_in(annotation: str) -> tuple[str, ...]:
    try:
        return compile(annotation, "<annotation>", "eval").co_names
    except SyntaxError:
        return ()


def _value_parts(value: Any, out: list) -> None:
    """A setting, and what is in it when it is a container, so an edit in place is
    seen: `context_settings` holds lists and dicts."""
    out.append(value)
    if isinstance(value, dict):
        out.append(len(value))
        for name, inner in value.items():
            out.append(name)
            _value_parts(inner, out)
    elif isinstance(value, list | tuple):
        out.append(len(value))
        for inner in value:
            _value_parts(inner, out)


def _option_parts(value: Any, out: list) -> None:
    """A ``typer.Option``/``Argument`` and what it holds, so one edited in place
    is seen; any other value by its identity."""
    out.append(value)
    if isinstance(value, ParameterInfo):
        for setting in vars(value).values():
            _value_parts(setting, out)
    for extra in getattr(value, "__metadata__", ()):  # Annotated[...]
        _option_parts(extra, out)


def _function_parts(function: Any, out: list) -> None:
    """What Typer reads from a function: itself, its name, its docstring and the
    signature it declares, through ``functools.wraps``. A string annotation (``from
    __future__ import annotations``) stands for the module names it mentions."""
    while function is not None:
        out += (getattr(function, name, None) for name in ("__name__", "__doc__", "__signature__"))
        out.append(function)
        for default in getattr(function, "__defaults__", None) or ():
            _option_parts(default, out)
        for default in (getattr(function, "__kwdefaults__", None) or {}).values():
            _option_parts(default, out)
        namespace = getattr(function, "__globals__", {})
        for annotation in (getattr(function, "__annotations__", None) or {}).values():
            _option_parts(annotation, out)
            if isinstance(annotation, str):
                for name in _names_in(annotation):
                    _option_parts(namespace.get(name), out)
        function = getattr(function, "__wrapped__", None)


def _registration_parts(info: Any, out: list) -> None:
    out.append(info)
    for value in vars(info).values():
        _value_parts(value, out)
    _function_parts(info.callback, out)


def _tree_parts(app: Any, out: list) -> list:
    """Every object Typer reads to build the click tree of ``app``, in order."""
    out.append(app)
    # Resolved first, as Typer does: Pyrite's root mounts its plugins' groups
    # the first time this is read.
    groups = app.registered_groups
    for name, value in vars(app).items():
        if name not in ("registered_commands", "registered_groups", "_groups"):
            out.append(value)
    for info in filter(None, (app.info, app.registered_callback)):
        _registration_parts(info, out)
    for command in app.registered_commands:
        _registration_parts(command, out)
    for group in groups:
        _registration_parts(group, out)
        if group.typer_instance is not None:
            _tree_parts(group.typer_instance, out)
    return out


def command_tree(app: Any, build: Any) -> Any:
    """The click tree ``build(app)`` returns, built once per registration state.

    A `pyrite` process builds its tree once; ``CliRunner`` rebuilds it on every
    ``invoke``, which was about 31 of the 38 ms of an in-process command.

    Key: the identity, in order, of every object Typer reads to build the tree:
    each app and its settings, each command and group registration with every
    value it holds, and each callback with its defaults, annotations, options and
    docstring, through ``functools.wraps``. Planting, editing, reordering, hiding
    or removing a command changes one of them.
    """
    parts = _tree_parts(app, [])
    key = tuple(map(id, parts))
    entry = _trees.get(key)
    if entry is None:
        entry = _trees[key] = (parts, build(app))
        if len(_trees) > _TREES_KEPT:
            _trees.popitem(last=False)
    else:
        _trees.move_to_end(key)
    return entry[1]


def _install_command_tree() -> None:
    import typer.testing

    build = typer.testing._get_command

    def get_command(app):
        return command_tree(app, build)

    typer.testing._get_command = get_command


def install() -> None:
    """Put the caches in place for this process. Idempotent."""
    global _installed
    if ENABLED and not _installed:
        _installed = True
        _install_command_tree()


_installed = False
