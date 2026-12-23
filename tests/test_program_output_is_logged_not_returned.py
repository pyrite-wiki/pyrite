"""Program output is logged or parsed, never returned (ADR-0052 N3, at the source).

A subprocess's stdout and stderr are the program's words, written for the
operator. In the scanned code (``SCANNED``) a git command starts in one place,
``git_service.run_git``, and its ``GitRun`` keeps both streams private:
callers read them only through a parser registered with ``@_git_parser`` and
pinned to the function that uses it, a classification, a log line, or
``local_text()`` (git's words for the local process only). Every shape by
which program text could reach a return value fails here, or is listed in
``NOT_CONVERTED`` with its reason:

1. **stream**: a read of ``.stdout``/``.stderr`` (of any object but ``sys``)
   outside ``run_git`` and ``GitRun``; or ``getattr``/``operator.attrgetter``
   with a literal stream name.
2. **private**: a read, by attribute or by ``getattr`` with a literal name, of
   a member that holds program text (``PROGRAM_TEXT_MEMBERS``) outside the
   class that owns it.
3. **start**: any reference to a process start (``subprocess.*``,
   ``asyncio.create_subprocess_*`` and ``asyncio.subprocess.*``,
   ``os.system``/``os.popen``/``exec*``/``spawn*``) outside ``run_git``, by
   any spelling: a call or a bare reference; the start module under any
   import (``import subprocess as sp``, ``from asyncio import subprocess``);
   an imported start name (``from subprocess import run``); a module-level
   alias bound by any binding form (plain, chained, annotated, tuple
   unpacking, walrus, a value that wraps a start) and every reference to it;
   and another scanned module's alias, imported absolutely or relatively or
   read as an attribute of its module (``git_hardening._run``). No module's
   top level is listed: there a binding makes an importable alias.
4. **parser**: ``.parsed(p)`` where ``p`` is not a registered parser's name, or
   is used outside the (file, function) pairs pinned for it in
   ``PARSER_USES``. A parser returns stdout nearly unchanged, so each use is a
   reviewed decision that the command's stdout is data, not prose.

``NOT_CONVERTED`` is keyed (file, function, shape): an exempt start does not
exempt a stream read in the same function. It only shrinks.

Limits (not shapes this AST scan can see): ``getattr`` with a computed name,
and ``dataclasses.asdict``/``vars`` of a ``GitOutcome``. Neither carries git's
words to a network caller: ``GitOutcome`` holds them only when it was built in
the local process (``GitRun.local_text``), and re-checks on read. Also not
seen, each reachable only through a start or a private read this scan already
catches: calling a bound ``run.parsed`` through a local name (``p =
run.parsed; p(x)``: the parser check sees ``.parsed(...)`` calls only);
``object.__getattribute__`` of a private member; and a start exception's
``.output`` (``CalledProcessError``/``TimeoutExpired`` come only from a start).

Its behavioural partner is the canary walk
(``tests/test_network_calls_borrow_nothing.py``, channel 4).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCANNED_ROOTS = ("pyrite/services", "pyrite/storage", "pyrite/server", "pyrite/utils")
GIT_SERVICE = "pyrite/services/git_service.py"
GIT_HARDENING = "pyrite/utils/git_hardening.py"
DOCUMENT_MANAGER = "pyrite/storage/document_manager.py"

#: Members that hold program text, and the class allowed to read each.
PROGRAM_TEXT_MEMBERS = {
    "_out": "GitRun",
    "_err": "GitRun",
    "_error_text": "GitRun",
    "_text": "GitRun",
    "_git_words": "GitOutcome",
}

#: (file, function or class, shape) -> why it stays. Only shrinks: a
#: converted site is deleted here, and an entry that no longer violates fails.
NOT_CONVERTED: dict[tuple[str, str, str], str] = {
    ("pyrite/storage/document_manager.py", "DocumentManager._remove_old_file", "start"): (
        "two git starts (`rev-parse --is-inside-work-tree`, `git rm`) that read "
        "only the return code and answer nothing; storage may not import "
        "services (tests/test_layer_boundaries.py), where run_git lives"
    ),
    ("pyrite/utils/git_hardening.py", "_account_values", "start"): (
        "reads the account's own `git config` values (user.name/email, "
        "safe.directory) with the account's environment, once, to write "
        "Pyrite's own global config for network git (T1a, D-U5); "
        "git_hardening is imported by git_service, so it cannot use run_git"
    ),
    ("pyrite/utils/git_hardening.py", "_account_values", "stream"): (
        "the config values it reads become lines of Pyrite's own gitconfig "
        "file (`_network_gitconfig`); they are never returned to a caller"
    ),
}

#: parser -> the (file, function) pairs that may use it. Each is a decision
#: that the command's stdout is data (a hash, a path, a listing, a blob, the
#: KB's own diff), not prose about an outcome.
PARSER_USES: dict[str, set[tuple[str, str]]] = {
    "_parse_stripped": {
        (GIT_SERVICE, "GitService._effective_url"),
        (GIT_SERVICE, "GitService._pull_remote"),
        (GIT_SERVICE, "GitService.get_remote_url"),
        (GIT_SERVICE, "GitService.get_current_branch"),
        (GIT_SERVICE, "GitService._checked_out_branch"),
        (GIT_SERVICE, "GitService.get_head_commit"),
        (GIT_SERVICE, "GitService.get_commit_info"),
        (GIT_SERVICE, "GitService.repository_top_level"),
        (GIT_SERVICE, "GitService.resolve_commit"),
        (GIT_SERVICE, "GitService._is_repository_root"),
    },
    "_parse_lines": {
        (GIT_SERVICE, "GitService.get_changed_files"),
        # The in-progress markers' paths (rev-parse --git-path), moved out of
        # commit so a caller can ask before it writes (#2571).
        (GIT_SERVICE, "GitService._operation_in_progress"),
        # check-ignore's names, compared with the names asked about, never
        # shown (#2571).
        (GIT_SERVICE, "GitService.ignored_paths"),
        (GIT_SERVICE, "GitService.list_remotes"),
    },
    "_parse_one_line": {
        (GIT_SERVICE, "GitService.get_kb_prefix"),
    },
    "_parse_words": {
        (GIT_SERVICE, "GitService._remote_plan"),
    },
    "_parse_raw": {
        # The one version read: a tree entry listing (ls-tree -z) and a blob.
        (GIT_SERVICE, "GitService._read_version"),
        (GIT_SERVICE, "GitService.get_file_log"),
        (GIT_SERVICE, "GitService.get_commit_file_changes"),
        (GIT_SERVICE, "GitService.get_status"),
        (GIT_SERVICE, "GitService.scrub_remote_credentials"),
        (GIT_SERVICE, "GitService.worktree_list"),
        (GIT_SERVICE, "GitService.diff_branches"),
        # NUL-separated listings of the KB's own paths (status -z, diff
        # --name-only -z, show --raw -z), read as names, never shown as prose.
        (GIT_SERVICE, "GitService._kb_commit_candidates"),
        (GIT_SERVICE, "GitService._commit_tripwire"),
        (GIT_SERVICE, "GitService.commit"),
    },
}

_STREAMS = {"stdout", "stderr"}
_SUBPROCESS_STARTS = {
    "run",
    "Popen",
    "call",
    "check_call",
    "check_output",
    "getoutput",
    "getstatusoutput",
}
_START_MODULES = ("subprocess", "asyncio", "asyncio.subprocess", "os")
#: Names bound to a start module in every file, imported or not.
_DEFAULT_MODULE_NAMES = ("subprocess", "asyncio", "os")


def _is_start_name(module: str, attr: str) -> bool:
    if module == "subprocess":
        return attr in _SUBPROCESS_STARTS
    if module in ("asyncio", "asyncio.subprocess"):
        return attr.startswith("create_subprocess")
    if module == "os":
        return attr in ("system", "popen") or attr.startswith(("exec", "spawn", "posix_spawn"))
    return False


def _module_name(relpath: str) -> str:
    """The dotted name a module is imported by: an extension's by its path
    under ``extensions/<name>/src``."""
    parts = relpath[: -len(".py")].split("/")
    if len(parts) > 3 and parts[0] == "extensions" and parts[2] == "src":
        parts = parts[3:]
    return ".".join(parts).removesuffix(".__init__")


def _from_module(node: ast.ImportFrom, relpath: str) -> str:
    """The absolute module a ``from ... import`` in `relpath` names, relative
    imports resolved against the file's package."""
    if not node.level:
        return node.module or ""
    package = _module_name(relpath).split(".")
    if not relpath.endswith("__init__.py"):
        package = package[:-1]
    package = package[: len(package) - (node.level - 1)]
    return ".".join([*package, *([node.module] if node.module else [])])


def _bindings(tree: ast.AST, relpath: str) -> dict[str, set[str]]:
    """Local name -> the dotted names it may be bound to by an import, in any
    scope (``import a.b as c``: c -> a.b; ``import a.b``: a -> a;
    ``from a import b``: b -> a.b, relative imports resolved). The start
    modules' own names are bound in every file."""
    bound: dict[str, set[str]] = {m: {m} for m in _DEFAULT_MODULE_NAMES}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    bound.setdefault(a.asname, set()).add(a.name)
                else:
                    top = a.name.split(".")[0]
                    bound.setdefault(top, set()).add(top)
        elif isinstance(node, ast.ImportFrom):
            mod = _from_module(node, relpath)
            for a in node.names:
                bound.setdefault(a.asname or a.name, set()).add(f"{mod}.{a.name}")
    return bound


def _dotted(expr: ast.AST, bound: dict[str, set[str]]) -> set[str]:
    """The dotted names a Name/Attribute chain may resolve to."""
    if isinstance(expr, ast.Name):
        return bound.get(expr.id, set())
    if isinstance(expr, ast.Attribute):
        return {f"{d}.{expr.attr}" for d in _dotted(expr.value, bound)}
    return set()


def _start_dotted(dotted: str, foreign: dict[str, set[str]]) -> bool:
    """Is `dotted` a process start: a start module's start function, or a
    start alias of another scanned module (`foreign`)?"""
    module, _, attr = dotted.rpartition(".")
    return (module in _START_MODULES and _is_start_name(module, attr)) or attr in foreign.get(
        module, set()
    )


def _module_level(tree: ast.Module):
    """Every node at module level: not inside a function, class or lambda."""
    scopes = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
    stack: list[ast.AST] = [n for n in tree.body if not isinstance(n, scopes)]
    while stack:
        node = stack.pop()
        yield node
        stack += [c for c in ast.iter_child_nodes(node) if not isinstance(c, scopes)]


def _bound_pairs(node: ast.AST):
    """(name target, value) for each name a module-level binding form binds:
    plain, chained, annotated, tuple/list unpacking and walrus."""
    if isinstance(node, ast.Assign):
        pairs = [(t, node.value) for t in node.targets]
    elif isinstance(node, ast.AnnAssign) and node.value is not None:
        pairs = [(node.target, node.value)]
    elif isinstance(node, ast.NamedExpr):
        pairs = [(node.target, node.value)]
    else:
        return
    while pairs:
        target, value = pairs.pop()
        if isinstance(target, ast.Name):
            yield target, value
        elif isinstance(target, (ast.Tuple, ast.List)):
            elts = target.elts
            if (
                isinstance(value, (ast.Tuple, ast.List))
                and len(value.elts) == len(elts)
                and not any(isinstance(e, ast.Starred) for e in (*elts, *value.elts))
            ):
                pairs += list(zip(elts, value.elts, strict=True))
            else:  # unpacking an opaque value: every name may hold any part
                for e in elts:
                    pairs.append((e.value if isinstance(e, ast.Starred) else e, value))


def start_aliases(
    source: str, relpath: str = "", foreign: dict[str, set[str]] | None = None
) -> set[str]:
    """Module-level names in `source` that hold a process start, which
    another module could import: bound by any binding form to a value that
    refers to a start anywhere in it (``_run = subprocess.run``,
    ``_run: Any = ...``, ``_run, _t = subprocess.run, 10``,
    ``partial(subprocess.run)``), to another such name, or imported as a
    start (``from subprocess import run``, another module's alias in
    `foreign`)."""
    tree = ast.parse(source)
    foreign = foreign or {}
    bound = _bindings(tree, relpath)
    found: set[str] = set()

    def holds_start(value: ast.AST) -> bool:
        for sub in ast.walk(value):
            if isinstance(sub, ast.Name) and sub.id in found:
                return True
            if any(_start_dotted(d, foreign) for d in _dotted(sub, bound)):
                return True
        return False

    nodes = list(_module_level(tree))
    for node in nodes:
        if isinstance(node, ast.ImportFrom):
            mod = _from_module(node, relpath)
            found |= {
                a.asname or a.name for a in node.names if _start_dotted(f"{mod}.{a.name}", foreign)
            }
    changed = True
    while changed:
        changed = False
        for node in nodes:
            for target, value in _bound_pairs(node):
                if target.id not in found and holds_start(value):
                    found.add(target.id)
                    changed = True
    return found


def _registered_parsers(tree: ast.Module) -> set[str]:
    """Names of git_service functions decorated with ``@_git_parser``."""
    return {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and any(isinstance(d, ast.Name) and d.id == "_git_parser" for d in node.decorator_list)
    }


def judge(
    source: str,
    relpath: str,
    parsers: set[str] | None = None,
    foreign_aliases: dict[str, set[str]] | None = None,
) -> list[tuple[str, int, str, str]]:
    """(qualified scope, line, shape, why) for each bypass in `source`.

    `foreign_aliases` maps a module's dotted name to its start aliases
    (`start_aliases`), so importing one is a start too."""
    tree = ast.parse(source)
    if parsers is None:
        parsers = _registered_parsers(tree) if relpath == GIT_SERVICE else set()
    foreign_aliases = foreign_aliases or {}
    bound = _bindings(tree, relpath)
    # module-level aliases, any binding form
    start_names: set[str] = start_aliases(source, relpath, foreign_aliases)
    found: list[tuple[str, int, str, str]] = []

    def start_of(expr: ast.AST) -> str | None:
        """The start `expr` (a name or an attribute chain) refers to."""
        return next(
            (d for d in sorted(_dotted(expr, bound)) if _start_dotted(d, foreign_aliases)), None
        )

    def in_constructor(qual: str) -> bool:
        return relpath == GIT_SERVICE and (qual == "run_git" or qual.startswith("run_git."))

    def owner_class(qual: str) -> str:
        return qual.split(".", 1)[0]

    def visit(node: ast.AST, qual: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit(child, child.name if qual == "<module>" else f"{qual}.{child.name}")
                continue
            in_gitrun = relpath == GIT_SERVICE and owner_class(qual) == "GitRun"
            # 3. imported start names and imported aliases (relative too)
            if isinstance(child, ast.ImportFrom):
                mod = _from_module(child, relpath)
                for a in child.names:
                    if _start_dotted(f"{mod}.{a.name}", foreign_aliases):
                        found.append((qual, child.lineno, "start", f"imports {mod}.{a.name}"))
            # 3. a reference to a start by any spelling, called or not: a
            # module attribute (subprocess.run, asyncio.subprocess.*, another
            # module's alias as module._run), an imported start name, or a
            # module-level alias
            if isinstance(child, (ast.Name, ast.Attribute)) and isinstance(child.ctx, ast.Load):
                start = start_of(child)
                if start is None and isinstance(child, ast.Name) and child.id in start_names:
                    start = child.id
                if start is not None and not in_constructor(qual):
                    found.append((qual, child.lineno, "start", f"refers to {start}"))
            if isinstance(child, ast.Attribute) and isinstance(child.ctx, ast.Load):
                base = child.value
                # 1. stream attribute
                is_sys = isinstance(base, ast.Name) and base.id == "sys"
                if (
                    child.attr in _STREAMS
                    and not is_sys
                    and not (in_constructor(qual) or in_gitrun)
                ):
                    found.append((qual, child.lineno, "stream", f"reads .{child.attr}"))
                # 2. private member holding program text
                owner = PROGRAM_TEXT_MEMBERS.get(child.attr)
                if owner and not (relpath == GIT_SERVICE and owner_class(qual) == owner):
                    found.append((qual, child.lineno, "private", f"reads .{child.attr}"))
            if isinstance(child, ast.Call):
                func = child.func
                # 1/2. getattr / attrgetter with a literal stream or private name
                fname = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
                if fname in ("getattr", "attrgetter"):
                    for arg in child.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            name = arg.value
                            if name in _STREAMS and not (in_constructor(qual) or in_gitrun):
                                found.append((qual, child.lineno, "stream", f"{fname} {name!r}"))
                            owner = PROGRAM_TEXT_MEMBERS.get(name)
                            if owner and not (
                                relpath == GIT_SERVICE and owner_class(qual) == owner
                            ):
                                found.append((qual, child.lineno, "private", f"{fname} {name!r}"))
                # 4. parsers
                if isinstance(func, ast.Attribute) and func.attr == "parsed":
                    arg = child.args[0] if child.args else None
                    if not (isinstance(arg, ast.Name) and arg.id in parsers):
                        found.append((qual, child.lineno, "parser", "an unregistered parser"))
                    elif (relpath, qual) not in PARSER_USES.get(arg.id, set()):
                        found.append((qual, child.lineno, "parser", f"{arg.id} not pinned here"))
            visit(child, qual)

    visit(tree, "<module>")
    return found


def _scanned_files() -> list[Path]:
    files = []
    for root in SCANNED_ROOTS:
        files += sorted((REPO_ROOT / root).rglob("*.py"))
    for src in sorted(REPO_ROOT.glob("extensions/*/src")):
        files += sorted(src.rglob("*.py"))
    return files


def _violations(sources: dict[str, str], parsers: set[str]) -> list[tuple[str, str, int, str, str]]:
    """(file, qual, line, shape, why) for every bypass in `sources` (relpath
    -> source), each module judged with every other module's start aliases."""
    aliases: dict[str, set[str]] = {}
    while True:  # to a fixed point: a module may re-export another's alias
        again = {
            _module_name(rel): start_aliases(src, rel, aliases) for rel, src in sources.items()
        }
        again = {mod: names for mod, names in again.items() if names}
        if again == aliases:
            break
        aliases = again
    found = []
    for rel, src in sources.items():
        for qual, line, shape, why in judge(src, rel, parsers, aliases):
            found.append((rel, qual, line, shape, why))
    return found


def _tree_violations() -> list[tuple[str, str, int, str, str]]:
    parsers = _registered_parsers(ast.parse((REPO_ROOT / GIT_SERVICE).read_text()))
    sources = {str(p.relative_to(REPO_ROOT)): p.read_text() for p in _scanned_files()}
    return _violations(sources, parsers)


def test_no_program_output_leaves_the_constructor():
    unlisted = [
        f"{f}:{line} ({qual}) {shape}: {why}"
        for f, qual, line, shape, why in _tree_violations()
        if (f, qual, shape) not in NOT_CONVERTED
    ]
    assert unlisted == [], "program output read or started outside run_git:\n" + "\n".join(unlisted)


@pytest.mark.control(
    reason="the listed sites predate the change; this pins that the list only shrinks"
)
def test_not_converted_only_shrinks():
    still = {(f, qual, shape) for f, qual, _line, shape, _why in _tree_violations()}
    stale = [key for key in NOT_CONVERTED if key not in still]
    assert stale == [], f"converted; delete from NOT_CONVERTED: {stale}"


def test_every_pinned_parser_use_exists():
    """A pin with no use left is deleted, so a new use there is reviewed again."""
    tree = ast.parse((REPO_ROOT / GIT_SERVICE).read_text())
    used: set[tuple[str, str, str]] = set()

    def visit(node, qual):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.ClassDef)):
                visit(child, child.name if qual == "<module>" else f"{qual}.{child.name}")
                continue
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "parsed"
                and child.args
                and isinstance(child.args[0], ast.Name)
            ):
                used.add((child.args[0].id, GIT_SERVICE, qual))
            visit(child, qual)

    visit(tree, "<module>")
    pinned = {(p, f, q) for p, pairs in PARSER_USES.items() for f, q in pairs}
    assert pinned - used == set()
    assert set(PARSER_USES) == _registered_parsers(tree), "every registered parser is pinned"


@pytest.mark.control(reason="the scan itself: it must keep finding the constructor and its parsers")
def test_the_scan_sees_the_constructor_and_its_parsers():
    tree = ast.parse((REPO_ROOT / GIT_SERVICE).read_text())
    assert {"_parse_stripped", "_parse_lines", "_parse_raw"} <= _registered_parsers(tree)
    names = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    assert {"run_git", "GitRun", "GitOutcome"} <= names
    reads = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute) and n.attr in _STREAMS | set(PROGRAM_TEXT_MEMBERS)
    ]
    assert len(reads) >= 6
    assert any("git_hardening" in str(p) for p in _scanned_files())


# One planted violation per shape by which program text could reach a caller.
# Each names its shape; `test_a_planted_bypass_is_found` asserts the judge
# reports that shape for it.
_PLANTED: dict[str, tuple[str, str]] = {
    # 1. stream
    "a returned string": (
        "stream",
        "def push(path):\n    result = GitService.anything(path)\n    return result.stderr.strip()\n",
    ),
    "an f-string": (
        "stream",
        "def push(path):\n"
        "    result = GitService.anything(path)\n"
        "    return False, f'Push failed: {result.stderr}'\n",
    ),
    "a dict value": (
        "stream",
        "def pull(path):\n"
        "    result = GitService.anything(path)\n"
        "    return {'success': False, 'error': result.stdout}\n",
    ),
    ".split() then return": (
        "stream",
        "def remotes(path):\n    result = GitService.anything(path)\n    return result.stdout.split()\n",
    ),
    "a helper hop": (
        "stream",
        "def _words(result):\n"
        "    return result.stderr\n"
        "def merge(path):\n"
        "    return False, _words(GitService.anything(path))\n",
    ),
    "getattr of a stream name": (
        "stream",
        "def push(path):\n    result = GitService.anything(path)\n    return getattr(result, 'stderr')\n",
    ),
    "attrgetter of a stream name": (
        "stream",
        "import operator\n"
        "def push(path):\n"
        "    return operator.attrgetter('stdout')(GitService.anything(path))\n",
    ),
    # 2. private members holding program text
    "GitRun's private stdout": (
        "private",
        "def push(path):\n    run = run_git(['git', 'push'], env=_git_env())\n    return run._out\n",
    ),
    "GitRun's private stderr": (
        "private",
        "def push(path):\n    run = run_git(['git', 'push'], env=_git_env())\n    return run._err\n",
    ),
    "GitRun's error text": (
        "private",
        "def push(path):\n    run = run_git(['git', 'push'], env=_git_env())\n    return run._error_text\n",
    ),
    "GitRun's joined text": (
        "private",
        "def push(path):\n    run = run_git(['git', 'push'], env=_git_env())\n    return run._text()\n",
    ),
    "GitOutcome's git words": (
        "private",
        "def push(path):\n    return {'message': GitService.push(path)._git_words}\n",
    ),
    "getattr of a private name": (
        "private",
        "def push(path):\n    return getattr(GitService.push(path), '_git_words')\n",
    ),
    "a private name read in another class": (
        "private",
        "class Wrapper:\n    def text(self):\n        return self.run._err\n",
    ),
    # 3. starts
    "a process started outside run_git": (
        "start",
        "import subprocess\n"
        "def status(path):\n"
        "    subprocess.run(['git', 'status'], cwd=path, env=git_env())\n",
    ),
    "an imported start name": (
        "start",
        "from subprocess import run as go\ndef status(path):\n    go(['git', 'status'], env=git_env())\n",
    ),
    "a module-level alias": (
        "start",
        "import subprocess\n_run = subprocess.run\n",
    ),
    "a call through a module-level alias": (
        "start",
        "import subprocess\n"
        "_run = subprocess.run\n"
        "def status(path):\n"
        "    return _run(['git', 'status'], env=git_env())\n",
    ),
    "a module imported under another name": (
        "start",
        "import subprocess as sp\ndef status(path):\n    sp.check_output(['git', 'status'])\n",
    ),
    "a start passed as a callback": (
        "start",
        "import functools, subprocess\nrunner = functools.partial(subprocess.run, capture_output=True)\n",
    ),
    "an alias imported from another module": (
        "start",
        "from pyrite.utils.helpers import _run\n"
        "def status(path):\n"
        "    return _run(['git', 'status'], env=git_env())\n",
    ),
    "an asyncio start": (
        "start",
        "import asyncio\nasync def status():\n    await asyncio.create_subprocess_exec('git', 'status')\n",
    ),
    # 4. parsers
    "an identity parser": (
        "parser",
        "def push(path):\n"
        "    run = run_git(['git', 'push'], env=_git_env())\n"
        "    return run.parsed(lambda text: text)\n",
    ),
    "a parser through a variable": (
        "parser",
        "def push(path):\n"
        "    p = _parse_stripped\n"
        "    return run_git(['git', 'push'], env=_git_env()).parsed(p)\n",
    ),
    "a raw read outside its pins": (
        "parser",
        "class GitService:\n"
        "    def push(path):\n"
        "        return run_git(['git', 'push'], env=_git_env()).parsed(_parse_raw)\n",
    ),
    "a stripped read outside its pins": (
        "parser",
        "class GitService:\n"
        "    def push(path):\n"
        "        return run_git(['git', 'push'], env=_git_env()).parsed(_parse_stripped)\n",
    ),
    "a pinned function name in another file": (
        "parser",
        "class GitService:\n"
        "    def show(path):\n"
        "        return run_git(['git', 'push'], env=_git_env()).parsed(_parse_raw)\n",
    ),
}

_PARSERS = {"_parse_raw", "_parse_stripped", "_parse_lines", "_parse_one_line", "_parse_words"}
_FOREIGN = {"pyrite.utils.helpers": {"_run"}}


@pytest.mark.control(reason="exercises the checker on planted source; the tree test is the guard")
@pytest.mark.parametrize("shape", list(_PLANTED), ids=list(_PLANTED))
def test_a_planted_bypass_is_found(shape):
    expected, source = _PLANTED[shape]
    relpaths = [
        "pyrite/services/export_service.py",
        "pyrite/server/endpoints/x.py",
        "pyrite/utils/x.py",
    ]
    if shape != "a pinned function name in another file":
        relpaths.append(GIT_SERVICE)
    for relpath in relpaths:
        shapes = {s for _q, _l, s, _w in judge(source, relpath, _PARSERS, _FOREIGN)}
        assert expected in shapes, (shape, relpath, shapes)


@pytest.mark.control(reason="exercises the checker on planted source")
def test_the_constructor_and_sys_streams_are_not_flagged():
    source = (
        "import subprocess, sys\n"
        "def run_git(argv, *, env):\n"
        "    result = subprocess.run(argv, env=env)\n"
        "    return GitRun(result.returncode, result.stdout, result.stderr)\n"
        "class GitRun:\n"
        "    def parsed(self, parser):\n"
        "        return parser(self._out)\n"
        "    def _text(self):\n"
        "        return self._err + (self._error_text or '')\n"
        "class GitOutcome:\n"
        "    def local_text(self):\n"
        "        return self._git_words\n"
        "class GitService:\n"
        "    def _read_version(path):\n"
        "        print('x', file=sys.stderr)\n"
        "        return run_git(['git', 'show'], env=e).parsed(_parse_raw)\n"
    )
    assert judge(source, GIT_SERVICE, {"_parse_raw"}) == []


@pytest.mark.control(reason="exercises the checker on planted source")
def test_an_exempt_start_does_not_exempt_a_stream_read():
    """`NOT_CONVERTED` names a shape: the listed start in `_remove_old_file`
    is exempt, a read of its output added beside it is not."""
    source = (
        "import subprocess\n"
        "class DocumentManager:\n"
        "    def _remove_old_file(self, old_path, kb_root):\n"
        "        result = subprocess.run(['git', 'rm', str(old_path)], env=git_env())\n"
        "        return result.stderr\n"
    )
    unlisted = [
        (qual, shape)
        for qual, _line, shape, _why in judge(source, DOCUMENT_MANAGER, set())
        if (DOCUMENT_MANAGER, qual, shape) not in NOT_CONVERTED
    ]
    assert unlisted == [("DocumentManager._remove_old_file", "stream")]


# A process start reachable from a scanned module by any spelling fails the
# ratchet unless it is listed with a reason. Each planted tree reaches a start
# in a function (`status`, `other`) that `NOT_CONVERTED` does not list; the
# defining module is git_hardening, whose own listed rows must not cover it.
_PLANTED_SPELLINGS: dict[str, tuple[dict[str, str], tuple[str, str]]] = {
    "a relative import of a start alias": (
        {
            GIT_HARDENING: "import subprocess\n_run = subprocess.run\n",
            "pyrite/services/x.py": (
                "from ..utils.git_hardening import _run\n"
                "def status(path):\n"
                "    return _run(['git', 'status'])\n"
            ),
        },
        ("pyrite/services/x.py", "status"),
    ),
    "a start alias as an attribute of its defining module": (
        {
            GIT_HARDENING: "import subprocess\n_run = subprocess.run\n",
            "pyrite/services/x.py": (
                "from pyrite.utils import git_hardening\n"
                "def status(path):\n"
                "    return git_hardening._run(['git', 'status'])\n"
            ),
        },
        ("pyrite/services/x.py", "status"),
    ),
    "a start alias as an attribute of its module imported under another name": (
        {
            GIT_HARDENING: "import subprocess\n_run = subprocess.run\n",
            "pyrite/services/x.py": (
                "import pyrite.utils.git_hardening as gh\n"
                "def status(path):\n"
                "    return gh._run(['git', 'status'])\n"
            ),
        },
        ("pyrite/services/x.py", "status"),
    ),
    "an annotated module-level alias": (
        {
            GIT_HARDENING: (
                "import subprocess\n"
                "from typing import Any\n"
                "_run: Any = subprocess.run\n"
                "def other(path):\n"
                "    return _run(['git', 'status'])\n"
            ),
        },
        (GIT_HARDENING, "other"),
    ),
    "a tuple-assigned module-level alias": (
        {
            GIT_HARDENING: (
                "import subprocess\n"
                "_run, _timeout = subprocess.run, 10\n"
                "def other(path):\n"
                "    return _run(['git', 'status'])\n"
            ),
        },
        (GIT_HARDENING, "other"),
    ),
    "asyncio.subprocess.create_subprocess_exec": (
        {
            "pyrite/services/x.py": (
                "import asyncio.subprocess\n"
                "async def status():\n"
                "    await asyncio.subprocess.create_subprocess_exec('git', 'status')\n"
            ),
        },
        ("pyrite/services/x.py", "status"),
    ),
    "from asyncio import subprocess": (
        {
            "pyrite/services/x.py": (
                "from asyncio import subprocess\n"
                "async def status():\n"
                "    await subprocess.create_subprocess_exec('git', 'status')\n"
            ),
        },
        ("pyrite/services/x.py", "status"),
    ),
}


@pytest.mark.control(reason="exercises the checker on planted source; the tree test is the guard")
@pytest.mark.parametrize("spelling", list(_PLANTED_SPELLINGS), ids=list(_PLANTED_SPELLINGS))
def test_a_start_reached_by_any_spelling_fails_the_ratchet(spelling):
    sources, (where, qual) = _PLANTED_SPELLINGS[spelling]
    unlisted = {
        (f, q)
        for f, q, _line, shape, _why in _violations(sources, set())
        if shape == "start" and (f, q, shape) not in NOT_CONVERTED
    }
    assert (where, qual) in unlisted, (spelling, unlisted)


@pytest.mark.control(reason="reads the list itself; the tree test fails on a module-level start")
def test_no_module_level_start_is_exempt():
    """An exemption is no wider than its reason: no module's top level (where
    any binding form makes an alias) is listed for a start."""
    assert [k for k in NOT_CONVERTED if k[1] == "<module>"] == []


def test_git_hardening_binds_no_process_start_at_its_top_level():
    """The account-config read calls its start inside `_account_values`: no
    module-level name in git_hardening holds a start another module could
    import, and its top level references none."""
    rel = GIT_HARDENING
    source = (REPO_ROOT / rel).read_text()
    assert start_aliases(source, rel) == set()
    module_starts = [f for f in judge(source, rel, set()) if f[0] == "<module>" and f[2] == "start"]
    assert module_starts == []
