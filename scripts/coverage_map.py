#!/usr/bin/env python3
"""Which product functions each test runs: recording it, storing it, reading it (#2695).

`scripts/test-affected` uses the map to run the tests a change can reach. CI
records it on a push to `dev`; nothing here decides what gates a merge.

Recording (Python 3.12+, for `sys.monitoring`)
  PYRITE_COVERAGE_MAP=DIR python -m pytest -p scripts.coverage_map ...
  scripts/coverage_map.py merge OUT.json.gz DIR... --commit SHA

  Each function is noted once per test, then its event is switched off until the
  next test, so recording costs little. Three things a plain tracer gets wrong:

  - A module- or session-scoped fixture runs inside the first test that asks for
    it. What it runs is credited to every test that uses the fixture.
  - A child process is recorded too. The parent hands it a file through the
    environment and a `.pth` file starts the recorder; every function is written
    as it is first entered, so a killed server still leaves its record.
  - A child that left no record (started with `-I`, `-S` or a bare environment, or
    not Python) marks its test `blind`: the map does not know all it runs.

The file (gzip JSON)
  version, commit, python, functions ["path:qualname", ...], sets (each a sorted
  list of indexes into functions, delta-encoded), tests {node id: [seconds, set
  index, blind]}, failures {test file: CI runs in which it caught a regression}.
  Tests that run the same functions share a set.

Finding it (``find``)
  CI uploads the map as the artifact `coverage-map` of each push to `dev`. It is
  not committed: it is 1-2 MB and changes with every merge. `find` keeps the
  newest one under the clone's git directory, where every worktree shares it, and
  asks GitHub for a newer one at most every REFRESH_SECONDS. Only a run of this
  repository's `dev` counts: anyone can upload an artifact of that name from a
  fork. A map more than MAX_COMMITS_APART commits from the branch's base is
  refused; every refusal is a reason in words, for the caller to print.

What it cannot know: code that runs only at import (a constant, a decorator, a
default value) belongs to no test, and a result a product cache kept from an
earlier test hides the call. test-affected treats a change outside function
bodies as reaching every test that ran anything in the file, and says to widen.
"""

from __future__ import annotations

import argparse
import atexit
import gzip
import io
import json
import os
import re
import subprocess
import sys
import time
import zipfile
import zlib
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from itertools import accumulate
from pathlib import Path

VERSION = 1
DIR_ENV = "PYRITE_COVERAGE_MAP"
# Not PYRITE_*: tests drop those from a child's environment, or assert that a
# child has none.
CHILD_ENV = "COVERAGE_MAP_CHILD"
_ROOT = str(Path(__file__).resolve().parent.parent) + os.sep
_TOOL_NAME = "pyrite-coverage-map"
_TOOL_ID = 4  # not the ids sys.monitoring reserves for debuggers, coverage or profilers


# --------------------------------------------------------------------------
# Reading


def is_product(path: str) -> bool:
    """A repo-relative path whose functions the map records."""
    if not path.endswith(".py"):
        return False
    return path.startswith("pyrite/") or (
        path.startswith("extensions/") and "/src/" in path and "/tests/" not in path
    )


class _Tests(Mapping):
    """{name: the tests that run it}, each worked out when asked for: a change
    names a few functions, and all 4,500 come to ten million entries."""

    def __init__(self, sets: dict[str, list[int]], members: list[list[str]]):
        self._sets, self._members = sets, members

    def __getitem__(self, name: str) -> set[str]:
        return {node for index in self._sets[name] for node in self._members[index]}

    def __iter__(self) -> Iterator[str]:
        return iter(self._sets)

    def __len__(self) -> int:
        return len(self._sets)


@dataclass
class CoverageMap:
    commit: str
    python: str
    seconds: dict[str, float] = field(default_factory=dict)  # node id -> seconds
    size: dict[str, int] = field(default_factory=dict)  # node id -> how many functions it runs
    blind: set[str] = field(default_factory=set)
    by_function: Mapping[str, set[str]] = field(default_factory=dict)  # "path:qualname" -> node ids
    by_file: Mapping[str, set[str]] = field(default_factory=dict)
    failures: dict[str, int] = field(default_factory=dict)  # test file -> CI runs it failed


def loads(raw: bytes) -> CoverageMap:
    """The map in ``raw``; `ValueError` for anything that is not one."""
    try:
        data = json.loads(gzip.decompress(raw))
        if data["version"] != VERSION:
            raise ValueError(f"map version {data['version']}, this script reads {VERSION}")
        result = CoverageMap(commit=str(data["commit"]), python=str(data["python"]))
        if not re.fullmatch(r"[0-9a-f]{40,64}", result.commit):
            raise ValueError(f"not a commit id: {result.commit[:60]!r}")
        members: list[list[str]] = [[] for _ in data["sets"]]
        for node, (seconds, index, blind) in data["tests"].items():
            result.seconds[node] = float(seconds)
            result.size[node] = len(data["sets"][index])
            members[index].append(node)
            if blind:
                result.blind.add(node)
        result.failures = {str(k): int(v) for k, v in data["failures"].items()}
        functions = data["functions"]
        paths = [name.partition(":")[0] for name in functions]
        by_function: dict[str, list[int]] = {}
        by_file: dict[str, list[int]] = {}
        for number, encoded in enumerate(data["sets"]):
            indexes = list(accumulate(encoded))
            for index in indexes:
                by_function.setdefault(functions[index], []).append(number)
            for path in {paths[index] for index in indexes}:
                by_file.setdefault(path, []).append(number)
        result.by_function = _Tests(by_function, members)
        result.by_file = _Tests(by_file, members)
    except (OSError, EOFError, zlib.error, LookupError, TypeError, AttributeError) as exc:
        raise ValueError(f"not a coverage map: {type(exc).__name__}: {exc}") from exc
    if not result.seconds:
        raise ValueError("not a coverage map: it holds no test")
    return result


def dumps(
    records: Iterable[dict], commit: str, python: str, failures: dict[str, int] | None = None
) -> bytes:
    """One map from the workers' records (``{"tests": {node: [seconds, blind, [name]]}}``)."""
    tests: dict[str, tuple[float, bool, frozenset[str]]] = {}
    for record in records:
        for node, (seconds, blind, names) in record["tests"].items():
            tests[node] = (seconds, blind, frozenset(names))
    functions = sorted({name for _, _, names in tests.values() for name in names})
    index = {name: i for i, name in enumerate(functions)}
    sets: dict[frozenset[str], int] = {}
    encoded: list[list[int]] = []
    out: dict[str, list] = {}
    for node in sorted(tests):
        seconds, blind, names = tests[node]
        if names not in sets:
            sets[names] = len(encoded)
            ids = sorted(index[name] for name in names)
            encoded.append([b - a for a, b in zip([0, *ids], ids, strict=False)])
        out[node] = [round(seconds, 3), sets[names], int(blind)]
    data = {
        "version": VERSION,
        "commit": commit,
        "python": python,
        "failures": failures or {},
        "functions": functions,
        "sets": encoded,
        "tests": out,
    }
    return gzip.compress(json.dumps(data, separators=(",", ":")).encode(), mtime=0)


# --------------------------------------------------------------------------
# Finding

ARTIFACT = "coverage-map"
FILE_NAME = "coverage-map.json.gz"
FILE_ENV = "PYRITE_COVERAGE_MAP_FILE"  # use this file, ask nobody
MAX_COMMITS_APART = 100
REFRESH_SECONDS = 6 * 3600
_FETCH_SECONDS = 20


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _gh(*args: str) -> bytes:
    env = {**os.environ, "GH_PROMPT_DISABLED": "1"}
    return subprocess.run(
        ["gh", "api", *args],
        check=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=_FETCH_SECONDS,
        env=env,
    ).stdout


def download(slug: str) -> bytes | None:
    """The newest map CI made from ``slug``'s own `dev`, or None."""
    listing = json.loads(_gh(f"repos/{slug}/actions/artifacts?name={ARTIFACT}&per_page=100"))
    ours = [
        artifact
        for artifact in listing["artifacts"]
        if not artifact["expired"]
        and artifact["workflow_run"]["head_branch"] == "dev"
        and artifact["workflow_run"]["head_repository_id"]
        == artifact["workflow_run"]["repository_id"]
    ]
    if not ours:
        return None
    newest = max(ours, key=lambda artifact: artifact["id"])
    archive = _gh(f"repos/{slug}/actions/artifacts/{int(newest['id'])}/zip")
    with zipfile.ZipFile(io.BytesIO(archive)) as opened:
        return opened.read(FILE_NAME)


def _refresh(root: Path, stored: Path) -> str:
    """Bring ``stored`` up to date if it is time to; why it could not be, or ""."""
    import verified_commit

    asked = stored.with_name("asked")
    try:
        if time.time() - asked.stat().st_mtime < REFRESH_SECONDS:
            return "CI had none when last asked"
    except OSError:
        pass
    try:
        slug = verified_commit.remote_slug(_git(root, "remote", "get-url", "origin"))
        if slug is None:
            return "origin is not a GitHub repository"
        raw = download(slug)
        if raw is not None:
            loads(raw)
            stored.parent.mkdir(exist_ok=True)
            partial = stored.with_name(f"{stored.name}.{os.getpid()}")
            partial.write_bytes(raw)
            partial.replace(stored)
        stored.parent.mkdir(exist_ok=True)
        asked.touch()
    except subprocess.TimeoutExpired:
        return f"GitHub did not answer in {_FETCH_SECONDS} s"
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        if isinstance(detail, bytes):
            detail = detail.decode(errors="replace")
        return f"could not fetch it: {detail.strip()[:200]}"
    except (LookupError, TypeError, ValueError, zipfile.BadZipFile) as exc:
        return f"what CI returned is not a map: {exc}"
    return "" if raw is not None else "CI has none"


def find(root: Path, base: str) -> tuple[CoverageMap | None, str]:
    """(the map for work based on commit ``base``, "") or (None, why there is none)."""
    given = os.environ.get(FILE_ENV)
    trouble = ""
    try:
        if given is not None:
            stored = Path(given)
        else:
            common = _git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
            stored = Path(common) / "pyrite-coverage-map" / FILE_NAME
            trouble = _refresh(root, stored)
        if not stored.is_file():
            return None, f"no coverage map ({trouble or stored})"
        found = loads(stored.read_bytes())
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        return None, f"coverage map unreadable ({exc})"
    try:
        apart = int(_git(root, "rev-list", "--count", f"{found.commit}...{base}", "--"))
    except (ValueError, subprocess.CalledProcessError):
        return None, (
            f"coverage map is of {found.commit[:9]}, which this clone does not have: "
            "git fetch origin dev"
        )
    if apart > MAX_COMMITS_APART:
        return None, (
            f"coverage map is of {found.commit[:9]}, {apart} commits from this branch's base "
            f"(limit {MAX_COMMITS_APART})"
        )
    return found, ""


# --------------------------------------------------------------------------
# Recording


def _function_name(code) -> str | None:
    """ "path:qualname" of a product function, or None. A comprehension, lambda or
    generator expression is the function it is written in."""
    filename = code.co_filename
    if not filename.startswith(_ROOT):
        return None
    path = filename[len(_ROOT) :].replace(os.sep, "/")
    if not is_product(path):
        return None
    parts = code.co_qualname.split(".")
    while parts and parts[-1].startswith("<"):
        parts.pop()
    # Nothing left: module or class-level code, which no test owns.
    return f"{path}:{'.'.join(parts)}" if parts else None


def _monitor(note) -> None:
    """Call ``note(name)`` the first time each product function starts, until the
    events are restarted."""
    monitoring = sys.monitoring

    def started(code, _offset):
        name = _function_name(code)
        if name is not None:
            note(name)
        return monitoring.DISABLE

    if monitoring.get_tool(_TOOL_ID) == _TOOL_NAME:
        # A test that records: `start_child` was here first, for the outer run.
        monitoring.free_tool_id(_TOOL_ID)
    monitoring.use_tool_id(_TOOL_ID, _TOOL_NAME)
    monitoring.register_callback(_TOOL_ID, monitoring.events.PY_START, started)
    monitoring.set_events(_TOOL_ID, monitoring.events.PY_START)
    # Off before the interpreter clears this module's names at exit.
    atexit.register(monitoring.set_events, _TOOL_ID, monitoring.events.NO_EVENTS)


def start_child() -> None:
    """Record this child process into the file its parent named. Called from the
    `.pth` file ``install_child_hook`` writes; must never break the child."""
    target = os.environ.get(CHILD_ENV)
    if not target or not hasattr(sys, "monitoring"):
        return
    try:
        import fcntl

        opened = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        # A child started with stdout closed would get its number, and then print
        # into the record.
        fd = fcntl.fcntl(opened, fcntl.F_DUPFD_CLOEXEC, 100)
        os.close(opened)
        os.write(fd, b"\n")  # "a recorder ran here", even if no product function does
    except (ImportError, OSError):
        return

    def note(name: str) -> None:
        try:
            os.write(fd, name.encode() + b"\n")
        except OSError:  # the child closed every descriptor (a daemon)
            pass

    def started(event: str, args: tuple) -> None:
        # Its own children inherit CHILD_ENV, unless it gives them another
        # environment: then this test is one the map cannot see all of.
        if event == "subprocess.Popen" and args[3] is not None:
            env = args[3]
            if CHILD_ENV not in env and os.fsencode(CHILD_ENV) not in env and not _is_git(args[1]):
                note(_BLIND)

    try:
        _monitor(note)
    except ValueError:  # the tool id is taken: not ours to fight over
        note(_BLIND)
        return
    sys.addaudithook(started)


_BLIND = "?"  # in a child's record: something it did went unrecorded
_PTH = "_pyrite_coverage_map.pth"


def install_child_hook(site_packages: Path) -> Path:
    """Make every Python started with ``CHILD_ENV`` set record itself."""
    path = site_packages / _PTH
    scripts = str(Path(__file__).resolve().parent)
    path.write_text(
        f"import os, sys; os.environ.get({CHILD_ENV!r}) and "
        f"(sys.path.append({scripts!r}), __import__('coverage_map').start_child(), "
        f"sys.path.remove({scripts!r}))\n"
    )
    return path


class Recorder:
    """The pytest plugin: one per worker process."""

    def __init__(self, directory: Path):
        import threading

        self.directory = directory
        self.children = directory / f"children-{os.getpid()}"
        self.children.mkdir(parents=True, exist_ok=True)
        self.tests: dict[str, list] = {}
        self.current: set[str] = set()
        self.recording = False
        # What each shared fixture ran, and its children's records: a server it
        # started goes on writing while the tests use it.
        self.fixtures: dict[int, tuple[object, set[str], list[tuple[Path, bool]]]] = {}
        self.pending: list[tuple[Path, bool]] = []  # (a child's record, must it exist)
        self.count = 0
        self.lock = threading.Lock()

    # -- processes --------------------------------------------------------

    def watch_children(self) -> None:
        import multiprocessing.process

        start = subprocess.Popen.__init__
        start_process = multiprocessing.process.BaseProcess.start
        recorder = self

        def init(popen, args, *rest, **kwargs):
            if recorder.recording:
                # git runs no product code of its own, but its hooks may.
                target = recorder._expect_child(required=not _is_git(args))
                env = kwargs.get("env")
                if env is None and len(rest) < 10:  # positional env: too rare to rebuild
                    env = os.environ
                if env is not None:
                    kwargs["env"] = {**env, CHILD_ENV: str(target)}
            return start(popen, args, *rest, **kwargs)

        def start_multiprocessing(process):
            # It takes no environment: a spawned child reads this process's.
            if not recorder.recording:
                return start_process(process)
            before = os.environ.get(CHILD_ENV)
            os.environ[CHILD_ENV] = str(recorder._expect_child(required=True))
            try:
                return start_process(process)
            finally:
                if before is None:
                    del os.environ[CHILD_ENV]
                else:
                    os.environ[CHILD_ENV] = before

        def forked():
            # What a fork runs is noted in its own copy of this recorder.
            if recorder.recording:
                recorder.pending.append((recorder.children / "a-fork", True))

        subprocess.Popen.__init__ = init
        multiprocessing.process.BaseProcess.start = start_multiprocessing
        os.register_at_fork(after_in_parent=forked)

    def _expect_child(self, required: bool) -> Path:
        with self.lock:
            self.count += 1
            target = self.children / str(self.count)
        self.pending.append((target, required))
        return target

    @staticmethod
    def _read(children: list[tuple[Path, bool]]) -> tuple[set[str], bool]:
        """(functions the children ran, whether any of it went unrecorded)."""
        names: set[str] = set()
        blind = False
        for target, required in children:
            try:
                names.update(filter(None, target.read_text().splitlines()))
            except OSError:
                blind = blind or required
        blind = blind or _BLIND in names
        return names - {_BLIND}, blind

    # -- spans ------------------------------------------------------------

    def _span(self):
        """Record what runs from here to `close()` apart from what is around it."""
        outer, outer_pending = self.current, self.pending
        self.current, self.pending = set(), []
        sys.monitoring.restart_events()

        def close() -> tuple[set[str], bool, list[tuple[Path, bool]]]:
            children = self.pending
            names, blind = self._read(children)
            names |= self.current
            self.current, self.pending = outer, outer_pending
            sys.monitoring.restart_events()
            return names, blind, children

        return close

    def pytest_configure(self):
        _monitor(lambda name: self.current.add(name))
        self.watch_children()

    def _fixture_setup(self, fixturedef):
        close = self._span()
        try:
            return (yield)
        finally:
            # Its children's records are read as each test that uses it ends.
            names, _, children = close()
            self.fixtures[id(fixturedef)] = (fixturedef, names, children)

    def _protocol(self, item):
        self.recording = True
        close = self._span()
        begun = time.perf_counter()
        try:
            return (yield)
        finally:
            seconds = time.perf_counter() - begun
            names, blind, children = close()
            self.recording = False
            for target, _ in children:
                target.unlink(missing_ok=True)
            info = getattr(item, "_fixtureinfo", None)
            for definitions in (info.name2fixturedefs if info else {}).values():
                for definition in definitions:
                    if id(definition) in self.fixtures:
                        _, shared, running = self.fixtures[id(definition)]
                        in_children, shared_blind = self._read(running)
                        names |= shared | in_children
                        blind = blind or shared_blind
            self.tests[item.nodeid] = [round(seconds, 4), blind, sorted(names)]

    def pytest_sessionfinish(self):
        if self.tests:
            worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
            target = self.directory / f"record-{worker}-{os.getpid()}.json"
            target.write_text(json.dumps({"tests": self.tests}))


def _is_git(args) -> bool:
    first = args if isinstance(args, str | bytes | os.PathLike) else next(iter(args), "")
    text = os.fsdecode(first)
    return os.path.basename(text.split()[0] if text.strip() else "") == "git"


def pytest_configure(config):
    directory = os.environ.get(DIR_ENV)
    if not directory:
        return
    import pytest

    if not hasattr(sys, "monitoring"):
        raise pytest.UsageError("recording a coverage map needs Python 3.12 or later")
    if config.getoption("numprocesses", None) and not hasattr(config, "workerinput"):
        return  # the xdist controller runs no test

    class Plugin(Recorder):
        @pytest.hookimpl(wrapper=True, tryfirst=True)
        def pytest_runtest_protocol(self, item):
            return (yield from self._protocol(item))

        @pytest.hookimpl(wrapper=True, tryfirst=True)
        def pytest_fixture_setup(self, fixturedef):
            if fixturedef.scope == "function":
                return (yield)
            return (yield from self._fixture_setup(fixturedef))

    plugin = Plugin(Path(directory))
    config.pluginmanager.register(plugin, "pyrite-coverage-map-recorder")


# --------------------------------------------------------------------------
# CLI


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    merge = commands.add_parser("merge", help="one map from the records of a run")
    merge.add_argument("out", type=Path)
    merge.add_argument("directories", type=Path, nargs="+")
    merge.add_argument("--commit", required=True)
    merge.add_argument("--shards", type=int, help="refuse the records of any other number")
    merge.add_argument("--failures", type=Path, help="JSON {test file: runs it failed}")
    commands.add_parser("install-child-hook", help="let child processes record themselves")
    options = parser.parse_args(argv)
    if options.command == "install-child-hook":
        import sysconfig

        print(install_child_hook(Path(sysconfig.get_path("purelib"))))
        return 0
    files = sorted(f for d in options.directories for f in d.rglob("record-*.json"))
    if not files:
        print("coverage_map: no record-*.json in the directories given", file=sys.stderr)
        return 1
    shards = {
        f.relative_to(d).parts[0] for d in options.directories for f in d.rglob("record-*.json")
    }
    if options.shards is not None and len(shards) != options.shards:
        # A map short of a shard would look complete.
        print(
            f"coverage_map: records of {len(shards)} shard(s), expected {options.shards}: "
            f"{', '.join(sorted(shards))}",
            file=sys.stderr,
        )
        return 1
    python = f"{sys.version_info[0]}.{sys.version_info[1]}"
    failures = json.loads(options.failures.read_text()) if options.failures else {}
    raw = dumps((json.loads(f.read_text()) for f in files), options.commit, python, failures)
    read_back = loads(raw)
    options.out.write_bytes(raw)
    print(
        f"coverage_map: {len(read_back.seconds):,} tests, {len(read_back.by_function):,} "
        f"functions, {len(read_back.blind):,} blind, {len(raw) / 1e6:.1f} MB -> {options.out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
