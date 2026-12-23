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
`tests/test_caches.py` and `tests/test_caches_index.py` pin each key.
"""

from __future__ import annotations

import atexit
import functools
import os
import shutil
import tempfile
from collections import OrderedDict
from pathlib import Path
from typing import Any

from typer.models import ParameterInfo

from pyrite.utils.private_files import ensure_private_dir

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


# -- the empty, migrated index ------------------------------------------------

_templates: dict[tuple, tuple[list, Path]] = {}


def _schema_parts() -> tuple[tuple, list]:
    """(values, objects) that decide what a new index holds once opened."""
    from pyrite.plugins import get_registry
    from pyrite.storage import (
        connection,
        database,
        migrations,
        models,
        schema_repair,
        virtual_tables,
    )

    # With it the index gets a vector table. Imported here, as the open would: a
    # test may have blocked the module, which is not the same as not asked for yet.
    try:
        import sqlite_vec
    except Exception:
        objects: list = [None]
    else:
        objects = [sqlite_vec, sqlite_vec.load]
    for module in (connection, database, migrations, models, schema_repair, virtual_tables):
        objects.extend(vars(module).values())
    for cls in (database.PyriteDB, connection.ConnectionMixin, migrations.MigrationManager):
        objects.extend(vars(cls).values())
    for migration in migrations.MIGRATIONS:
        objects += [migration, *vars(migration).values()]
    for table in models.Base.metadata.tables.values():
        objects += [table, *table.columns]
        for loose in (table.indexes, table.constraints):  # sets
            objects += sorted(loose, key=id)
        for c in table.columns:  # edited in place, a column is the same object
            objects += [c.type, c.nullable, c.primary_key, c.unique, c.server_default]
    return (repr(get_registry().get_all_db_tables()),), objects


def _template() -> Path:
    from pyrite.storage.database import PyriteDB

    values, objects = _schema_parts()
    key = (*values, *map(id, objects))
    if key not in _templates:
        folder = Path(tempfile.mkdtemp(prefix="pyrite-test-empty-index-"))
        atexit.register(shutil.rmtree, folder, ignore_errors=True)
        path = folder / "index.db"
        PyriteDB(path).close()
        # Closing the last connection folds the -wal into the file. If that ever
        # stops, a copy of the file alone would be short of its schema.
        if path.with_name("index.db-wal").exists():
            raise RuntimeError("the template index still has a -wal after close()")
        _templates[key] = (objects, path)
    return _templates[key][1]


def place_empty_index(path: Path) -> None:
    """Put an empty, migrated index at ``path``, unless something is there.

    Creating the tables is about 13 of the 18 ms of opening a new index. The file
    copied is one the real ``PyriteDB`` open made and closed, and the caller then
    opens the copy through the whole production path: the file mode, the header
    check, the schema lock, the pragmas, sqlite-vec, the migration check, the
    schema repair and the plugin tables. What such an open does not do is create
    the tables; a test of that opens a path of its own, as the migration and
    schema tests do, and gets no copy. Nor does the test's handle live on as the one
    that created the tables; `test_the_handle_that_creates_an_index_is_like_any_other`
    holds that the two are alike.

    Key: the identity of every name in the modules that build a schema, of every
    migration, table, column and index and what each holds, of `sqlite_vec` or its
    absence, and the value of the plugins' table definitions. A test that patches
    any of them gets an index made under the patch.
    """
    path = Path(path)
    if not ENABLED or os.path.lexists(path):
        return
    source = _template()
    ensure_private_dir(path.parent)
    # As `create_private_file` makes it: private from its first moment.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as copy, open(source, "rb") as template:
        shutil.copyfileobj(template, copy)


def install() -> None:
    """Put the caches in place for this process. Idempotent."""
    global _installed
    if ENABLED and not _installed:
        _installed = True
        _install_command_tree()


_installed = False
