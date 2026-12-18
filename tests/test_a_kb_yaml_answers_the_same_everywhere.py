"""Whatever a path named kb.yaml is now, every reader in every process gives
that KB the same answer, and nothing else stops (#1547, fix round 1).

The answer is a mapping, or one typed refusal. It holds:

- **in every process state** (``STATES``): loaded with the file broken;
  loaded good with the schema read once, then broken (a running server);
  loaded broken, then repaired. ``KBConfig.kb_schema`` keeps its cache only
  while kb.yaml is the file it read (``_kb_yaml_stamp``), and
  ``unreadable``/``readability_error`` ask the file each time;
- **for every kind of path** (``KINDS``): a regular file of each shape, a
  directory, a FIFO, a socket, a dangling link, a link out of the KB, a link
  loop, nesting past the recursion limit (flow and block), a large file.
  ``read_kb_yaml`` lets out a mapping or a ``PyriteError``, nothing else, and
  the other KB, ``pyrite kb list`` and ``pyrite index health`` still answer;
- **for every walk over more than one KB**, for every kind whose answer is a
  typed refusal (``REFUSED_KINDS``: ``KB_CONFIG_INVALID``, ``KB_UNREADABLE``
  and ``OUTSIDE_KB_ROOT``, a link out and a second hard link included): each
  CLI command that requires no KB, run without one, and each registered MCP
  tool that does not require ``kb_name``, called without it, answers as the
  same call answers in a control world whose kb.yaml is good. The expected
  side is that control run, not a list of codes: a different top-level error
  code (the KB's refusal under any code, or another) or a crash (a traceback,
  NO_OUTCOME, INTERNAL) the control did not have is a failure. The lists come
  from the CLI tree and the MCP tool list, so a new member is walked;
  ``qa duplicates`` and ``list_edge_types`` name the KB and go on;
- **in every print site**: every command of ``pyrite``, ``pyrite-read`` and
  ``pyrite-admin`` that names the broken KB prints the one fixed message for
  ``KB_CONFIG_INVALID`` (``str()`` is that message);
- **in every console script's own log** (``CONSOLE_SCRIPTS``): the config load
  writes the fixed text and the parser's words at the default level.

Limits of the walks. Each command runs with placeholder values for its
required options (``args_for``-style: ``x``, or ``note`` for a type), so a
command whose placeholder does not reach a KB walk is walked without proving
much; ``qa duplicates`` and ``list_edge_types`` have their own tests with real
arguments. A CLI command whose KB option is named other than ``-k``/``--kb``
and is required gets the placeholder, a KB that does not exist, in both
worlds (it is walked, and proves nothing about the broken KB). An MCP tool
that requires its KB parameter under another name (``kb_names``) gets an
empty placeholder in both worlds. The walks compare the top-level error code
and crashes, not exit codes or bodies: a command that names the KB in its
result (sync, health, ``ci``) differs there by design, and is pinned by its
own tests.
"""

from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

import pytest

from pyrite.config import KBConfig, load_config
from tests._world import build_world
from tests.test_a_kb_yaml_that_does_not_load import (
    ENTRY,
    FIXED_MESSAGE,
    GOOD_KB_YAML,
    SHAPES,
    _json_doc,
    _rows,
)

BROKEN = SHAPES["duplicate-key"]


def _two_kbs(tmp_path, *, bad_yaml: bytes = GOOD_KB_YAML, bad_id: str = "x"):
    """good and bad, both in config.yaml, both indexed; bad holds ``bad_id``."""
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.mkdir()
    bad.mkdir()
    (bad / "kb.yaml").write_bytes(bad_yaml)
    (bad / f"{bad_id}.md").write_text(ENTRY.replace("id: x", f"id: {bad_id}"), encoding="utf-8")
    (good / "g.md").write_text(ENTRY.replace("id: x", "id: g"), encoding="utf-8")
    world = build_world(
        tmp_path / "w",
        kbs=[
            KBConfig(name="good", path=good, kb_type="generic"),
            KBConfig(name="bad", path=bad, kb_type="generic"),
        ],
        rest=False,
    )
    return world, good, bad


# -- (a) Process states x readers ---------------------------------------------


#: How the process came to hold its config, and whether kb.yaml is broken now.
STATES = {
    "loaded-broken": True,
    "broke-after-load": True,
    "repaired-after-load": False,
}


@pytest.mark.parametrize("shape", list(SHAPES))
@pytest.mark.parametrize("state", list(STATES))
def test_every_reader_answers_what_the_file_is_now(state, shape, tmp_path):
    """One config object, as a running server holds it, read after the file
    changed: every reader answers the file as it is now."""
    from pyrite.exceptions import KBUnreadableError
    from pyrite.server.mcp_server import PyriteMCPServer
    from pyrite.services.index_health import health_verdict
    from pyrite.services.schema_service import SchemaService
    from pyrite.storage.index import IndexManager

    world, good, bad = _two_kbs(tmp_path)
    kb_yaml = bad / "kb.yaml"
    try:
        if state in ("loaded-broken", "repaired-after-load"):
            kb_yaml.write_bytes(SHAPES[shape])
        with world.pointed():
            config = load_config()
        mcp = PyriteMCPServer(config=config, tier="admin")
        try:
            bad_cfg = config.get_kb("bad")
            if state == "broke-after-load":
                assert bad_cfg.kb_schema is not None  # read once, cached
                assert mcp._dispatch_tool("kb_get", {"kb_name": "bad", "entry_id": "x"})["entry"]
                kb_yaml.write_bytes(SHAPES[shape])
            elif state == "repaired-after-load":
                with pytest.raises(KBUnreadableError):
                    _ = bad_cfg.kb_schema
                assert bad_cfg.unreadable == FIXED_MESSAGE
                kb_yaml.write_bytes(GOOD_KB_YAML)
            broken = STATES[state]
            mgr = IndexManager(world.db, config)

            # The KB's own readers.
            readers = {
                "kb_schema": lambda: bad_cfg.kb_schema,
                "check_readable": bad_cfg.check_readable,
                "schema show": lambda: SchemaService(config).show_schema("bad"),
                "mcp kb_get": lambda: _refused(
                    mcp._dispatch_tool("kb_get", {"kb_name": "bad", "entry_id": "x"})
                ),
                "mcp kb_create": lambda: _refused(
                    mcp._dispatch_tool(
                        "kb_create", {"kb_name": "bad", "entry_type": "note", "title": "N"}
                    )
                ),
            }
            for name, read in readers.items():
                if broken:
                    with pytest.raises(KBUnreadableError) as caught:
                        read()
                    assert caught.value.error_code == "KB_CONFIG_INVALID", name
                else:
                    read()
            if broken:
                assert bad_cfg.unreadable == FIXED_MESSAGE
                assert bad_cfg.readability_error().error_code == "KB_CONFIG_INVALID"
            else:
                assert bad_cfg.unreadable is None and bad_cfg.readability_error() is None

            # Health: the verdict and the file comparison.
            health = mgr.check_health()
            rows = [r for r in health["schema_errors"] if r["kb"] == "bad"]
            for key in ("malformed_frontmatter", "missing_files", "unindexed_files"):
                assert not [r for r in health[key] if r["kb"] == "bad"], (key, health[key])
            if broken:
                assert [r.get("error_code") for r in rows] == ["KB_CONFIG_INVALID"], health
                assert health_verdict(health)["status"] == "unhealthy"
            else:
                assert rows == [] and health_verdict(health)["status"] != "unhealthy", health

            # Sync names it, keeps its rows; repaired, it syncs.
            synced = mgr.sync_incremental()
            assert synced["removed"] == 0
            named = [r["kb"] for r in synced["unreadable_kbs"]]
            assert named == (["bad"] if broken else []), synced
            # Broken: the row set is unchanged. Repaired: kb_create above wrote "n".
            assert _rows(world, "bad") == (["x"] if broken else ["n", "x"])

            # The other KB is unaffected throughout.
            assert mcp._dispatch_tool("kb_get", {"kb_name": "good", "entry_id": "g"})["entry"]
            assert kb_yaml.read_bytes() == (SHAPES[shape] if broken else GOOD_KB_YAML)
        finally:
            mcp.close()
    finally:
        world.close()


def _refused(res: dict) -> dict:
    """An MCP refusal envelope as the exception it reports, for one check."""
    from pyrite.exceptions import KBUnreadableError

    if res.get("error_code"):
        err = KBUnreadableError(res.get("error", ""))
        err.error_code = res["error_code"]
        raise err
    return res


# -- (c) What a path named kb.yaml can be --------------------------------------


def _make(kind: str, kb: Path) -> None:
    path = kb / "kb.yaml"
    path.unlink()
    if kind in SHAPES:
        path.write_bytes(SHAPES[kind])
    elif kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("this platform cannot create a FIFO")
        os.mkfifo(path)
    elif kind == "socket":
        if not hasattr(socket, "AF_UNIX"):
            pytest.skip("this platform has no Unix sockets")
        sock = socket.socket(socket.AF_UNIX)
        try:
            sock.bind(str(path))
        except OSError as e:  # a path longer than sun_path holds
            pytest.skip(f"cannot bind a Unix socket at this path: {e}")
        finally:
            sock.close()
    elif kind == "dangling-link":
        path.symlink_to(kb / "nothere.yaml")
    elif kind == "link-out":
        path.symlink_to(kb.parent / "outside.yaml")
        (kb.parent / "outside.yaml").write_text("name: outside\n", encoding="utf-8")
    elif kind == "link-loop":
        path.symlink_to(path)
    elif kind == "link-to-good":  # a link to another KB's kb.yaml
        good_yaml = kb.parent / "good" / "kb.yaml"
        if not good_yaml.exists():
            good_yaml.write_text("name: good\n", encoding="utf-8")
        path.symlink_to(good_yaml)
    elif kind == "hard-link":  # a second name for a file in a sibling folder
        sibling = kb.parent / "sibling"
        sibling.mkdir(exist_ok=True)
        (sibling / "kb.yaml").write_text("name: sibling\n", encoding="utf-8")
        os.link(sibling / "kb.yaml", path)
    elif kind == "deep-flow":
        limit = sys.getrecursionlimit() + 100
        path.write_text("a: " + "[" * limit + "]" * limit + "\n", encoding="utf-8")
    elif kind == "deep-block":
        limit = sys.getrecursionlimit() + 100
        lines = "".join(" " * i + f"k{i}:\n" for i in range(limit))
        path.write_text(lines + " " * limit + "v: 1\n", encoding="utf-8")
    elif kind == "large":
        path.write_text("name: big\nnote: " + "x" * (8 * 1024 * 1024) + "\n", encoding="utf-8")
    else:
        raise AssertionError(kind)


#: Every kind, and what ``read_kb_yaml`` answers for it, written by hand:
#: a mapping ("mapping", or "empty" for ``{}``) or an error code.
KINDS: dict[str, str] = {
    **dict.fromkeys(SHAPES, "KB_CONFIG_INVALID"),
    "directory": "KB_CONFIG_INVALID",
    "fifo": "KB_CONFIG_INVALID",
    # The OS refuses to open a socket (ENXIO): #1551's answer.
    "socket": "KB_UNREADABLE",
    # Nothing is there: as for no kb.yaml.
    "dangling-link": "empty",
    "link-loop": "empty",
    "link-out": "OUTSIDE_KB_ROOT",
    "link-to-good": "OUTSIDE_KB_ROOT",
    "hard-link": "OUTSIDE_KB_ROOT",
    "deep-flow": "KB_CONFIG_INVALID",
    "deep-block": "KB_CONFIG_INVALID",
    "large": "mapping",
}


#: Kinds whose answer did not change in round 1 (they answered before it):
#: pinned as regimes, marked so verify-red reads them as deliberate.
ANSWERED_BEFORE = {*SHAPES, "socket", "dangling-link", "link-loop", "link-out", "large"}


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param(
            kind,
            marks=pytest.mark.control(reason="a kind that already answered; pinned as a regime"),
        )
        if kind in ANSWERED_BEFORE
        else kind
        for kind in KINDS
    ],
)
def test_every_kind_of_path_answers_a_mapping_or_a_typed_error(kind, tmp_path):
    from pyrite.exceptions import PyriteError
    from pyrite.utils.yaml import read_kb_yaml

    world, good, bad = _two_kbs(tmp_path)
    try:
        _make(kind, bad)
        expected = KINDS[kind]
        if expected in ("empty", "mapping"):
            answer = read_kb_yaml(bad)
            assert isinstance(answer, dict), type(answer)
            assert expected == ("empty" if answer == {} else "mapping"), (kind, answer)
        else:
            with pytest.raises(PyriteError) as caught:  # nothing else leaves it
                read_kb_yaml(bad)
            assert caught.value.error_code == expected, (kind, caught.value.error_code)

        got = world.cli("get", "g", "-k", "good", "--format", "json")
        assert got.exit_code == 0, got.output
        listed = world.cli("kb", "list", "--format", "json")
        assert listed.exit_code == 0, listed.output
        assert {"good", "bad"} <= {kb["name"] for kb in _json_doc(listed)["kbs"]}
        health = world.cli("index", "health", "--format", "json")
        assert health.exit_code in (0, 1), health.output  # a report either way
        assert _json_doc(health)["status"] in ("healthy", "warning", "unhealthy")
        assert _rows(world, "bad") == ["x"]
    finally:
        world.close()


# -- (b) Every walk over more than one KB ---------------------------------------

#: Commands the walks do not run, and why: each serves or blocks.
NOT_WALKED = {"serve", "mcp", "mcp-setup", "watch", "init", "tui"}


def _cli_leaves():
    """(root, path, click command) for every leaf of the three console scripts."""
    import typer

    from tests.outcome_walk import ROOTS, leaves, root_app

    for root in ROOTS:
        for path, cmd in leaves(typer.main.get_command(root_app(root))):
            if not set(path) & NOT_WALKED:
                yield root, path, cmd


def _kb_params(cmd):
    """The command's KB option (``-k``/``--kb``) and KB argument, if any."""
    option = [p for p in cmd.params if {"-k", "--kb"} & set(getattr(p, "opts", []))]
    argument = [
        p
        for p in cmd.params
        if p.param_type_name == "argument" and p.name in ("kb_name", "kb", "name")
    ]
    return option, argument


def _args(cmd, *, kb: str | None) -> list[str]:
    option, argument = _kb_params(cmd)
    args: list[str] = []
    for p in cmd.params:
        if p in option:
            if kb is not None:
                args += [p.opts[0], kb]
            continue
        if p in argument:
            args += [kb or "good"]
            continue
        if not p.required:
            continue
        value = "note" if p.name in ("entry_type", "type", "type_name") else "x"
        args += [value] if p.param_type_name == "argument" else [p.opts[0], value]
    if any("--format" in getattr(p, "opts", []) for p in cmd.params):
        args += ["--format", "json"]
    return args


def _error_code(output: str) -> str | None:
    try:
        doc = json.loads(output[output.index("{") :])
    except ValueError:
        return None
    return doc.get("error_code") if isinstance(doc, dict) else None


@pytest.fixture
def one_broken(tmp_path, monkeypatch):
    # The walks run commands that write relative to the working directory
    # (an export's default folder): run them where nothing is kept.
    (tmp_path / "cwd").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    world, good, bad = _two_kbs(tmp_path)
    (bad / "kb.yaml").write_bytes(BROKEN)
    try:
        yield world, bad
    finally:
        world.close()


def _run(world, bad, root, path, args):
    """Run one command; put config.yaml and kb.yaml back after it."""
    from tests.outcome_walk import root_app

    config_file = world.config_dir / "config.yaml"
    saved = config_file.read_bytes()
    try:
        return world.cli(*path, *args, input="", app=root_app(root))
    finally:
        config_file.write_bytes(saved)
        (bad / "kb.yaml").write_bytes(BROKEN)


#: The kinds whose ``read_kb_yaml`` answer is a typed refusal: the walks run
#: over each. (A kb.yaml that loads as a mapping but is not a schema, such as
#: ``types: 3.5``, raises an untyped error and is not here: #1591.)
REFUSED_KINDS = [kind for kind, answer in KINDS.items() if answer not in ("empty", "mapping")]


def _outcome_cli(result) -> tuple[str | None, bool]:
    """(top-level error_code, crashed): what the walks compare."""
    out = result.output
    crashed = (
        "Traceback" in out
        or "NO_OUTCOME" in out
        or (result.exception is not None and not isinstance(result.exception, SystemExit))
    )
    return _error_code(out), crashed


def _cli_spanning():
    """Every command that does not require a KB (no required ``-k``/``--kb``,
    no KB argument), run without one: such a command spans the KBs, or none."""
    for root, path, cmd in _cli_leaves():
        option, argument = _kb_params(cmd)
        if argument or (option and option[0].required):
            continue
        yield root, path, cmd


#: The CLI walk runs in this many fixed slices of the command list, one test
#: case per (kind, slice): every command runs for every kind, and no case is
#: as long as the whole walk. A kb.yaml that costs about 1.4 s to refuse on
#: every load (``deep-flow``: the parser recurses to the limit) pushed a
#: 4-slice case to ~114 s against pytest's 120 s timeout; 8 slices (~14
#: commands/slice) keeps every case well under the ceiling (#2509).
CLI_SLICES = 8
#: Slices for ``test_every_console_script_prints_the_one_message`` so xdist
#: parallelizes the ~140 KB-accepting CLI commands across workers (#2509).
PRINT_SLICES = 4


def _walk_cli(world, bad, restore, part: int = 0) -> dict[str, tuple[str | None, bool]]:
    from tests.outcome_walk import root_app

    config_file = world.config_dir / "config.yaml"
    answers = {}
    commands = sorted(_cli_spanning(), key=lambda c: (c[0], c[1]))
    for root, path, cmd in commands[part::CLI_SLICES]:
        saved = config_file.read_bytes()
        try:
            result = world.cli(*path, *_args(cmd, kb=None), input="", app=root_app(root))
        finally:
            config_file.write_bytes(saved)
            restore()
        answers[" ".join((root, *path))] = _outcome_cli(result)
    return answers


def _walk_mcp(world) -> dict[str, tuple[str | None, bool]]:
    """Every registered tool that does not require ``kb_name``, called without
    it, placeholders for its required arguments: those whose KB parameter has
    another name (``kb_list``, ``kb_stats``, ``kb_timeline``, ``kb_batch_read``
    with ``kb_names``) are walked too."""
    from pyrite.server.mcp_server import PyriteMCPServer

    with world.pointed():
        config = load_config()
    mcp = PyriteMCPServer(config=config, tier="admin")
    placeholder = {"string": "x", "integer": 1, "number": 1, "boolean": False, "array": []}
    answers = {}
    try:
        for tool in mcp.get_tools_list():
            schema = tool.get("inputSchema") or {}
            props, required = schema.get("properties", {}), schema.get("required", [])
            if "kb_name" in required:
                continue
            args = {k: placeholder.get(props.get(k, {}).get("type"), "x") for k in required}
            res = mcp._dispatch_tool(tool["name"], args)
            code = res.get("error_code") if isinstance(res, dict) else None
            answers[tool["name"]] = (code, code in ("INTERNAL", "INTERNAL_ERROR"))
    finally:
        mcp.close()
    return answers


#: The control walk's answers, cached once per slice (CLI) and once per
#: module (MCP): the control world is built the same way for every case, so
#: its answers depend only on the slice (``part``), not on the kind (#2119,
#: part A). Under pytest-xdist, answers are also shared across workers of the
#: same pytest session via xdist's basetemp parent + file lock (#2509) so each
#: slice's control walk runs once per session rather than once per worker. The
#: broken walk still runs per case, so a regression in how a refused kb.yaml is
#: handled still fails the case.
_CONTROL_CLI: dict[int, dict[str, tuple[str | None, bool]]] = {}
_CONTROL_MCP: dict[str, tuple[str | None, bool]] | None = None


def _session_cache_dir(tmp_path_factory) -> Path | None:
    """Shared session directory across xdist workers, or None when single-process."""
    basetemp = tmp_path_factory.getbasetemp()
    if (
        os.environ.get("PYTEST_XDIST_WORKER")
        and fcntl is not None
        and basetemp.name.startswith("popen-")
    ):
        shared = basetemp.parent / "kb_yaml_control_cache"
        shared.mkdir(parents=True, exist_ok=True)
        return shared
    return None


def _load_or_compute_control(
    cache_dir: Path | None,
    key: str,
    compute,
) -> dict[str, tuple[str | None, bool]]:
    """Return cached control-walk answers for ``key`` across xdist workers."""
    if cache_dir is None or fcntl is None:
        return compute()
    cached = cache_dir / f"{key}.json"
    if cached.exists():
        raw = json.loads(cached.read_text(encoding="utf-8"))
        return {k: (v[0], bool(v[1])) for k, v in raw.items()}
    with (cache_dir / f"{key}.lock").open("w") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            if cached.exists():
                raw = json.loads(cached.read_text(encoding="utf-8"))
                return {k: (v[0], bool(v[1])) for k, v in raw.items()}
            result = compute()
            tmp = cached.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(
                json.dumps({k: [v[0], v[1]] for k, v in result.items()}),
                encoding="utf-8",
            )
            os.replace(tmp, cached)
            return result
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _control_cli_walk(
    control_factory, part: int, cache_dir: Path | None = None
) -> dict[str, tuple[str | None, bool]]:
    """The control side of the CLI walk, run once per slice per pytest session."""
    if part not in _CONTROL_CLI:
        _CONTROL_CLI[part] = _load_or_compute_control(
            cache_dir,
            f"cli_part_{part}",
            lambda: _walk_cli(control_factory(), None, restore=lambda: None, part=part),
        )
    return _CONTROL_CLI[part]


def _control_mcp_walk(
    control_factory, cache_dir: Path | None = None
) -> dict[str, tuple[str | None, bool]]:
    """The control side of the MCP walk, run once per pytest session."""
    global _CONTROL_MCP
    if _CONTROL_MCP is None:
        _CONTROL_MCP = _load_or_compute_control(
            cache_dir,
            "mcp",
            lambda: _walk_mcp(control_factory()),
        )
    return _CONTROL_MCP


def _differences(control: dict, broken: dict) -> list[tuple[str, object, object]]:
    """Where the broken world answered otherwise than the control world: a
    different top-level error code (any code, the KB's refusal or another), or
    a crash (a traceback, NO_OUTCOME, INTERNAL) the control did not have. A
    command that names the KB in its result (sync, health) has the same code
    as the control (none) and differs only in its body and exit, which the
    walk does not compare: those are pinned by their own tests."""
    return [
        (name, control[name], broken.get(name))
        for name in control
        if broken.get(name) != control[name]
    ]


@pytest.fixture
def two_worlds(tmp_path, monkeypatch):
    """A control world and a broken one, built alike, so the commands each
    walk runs change both the same way; only bad's kb.yaml differs.

    The control world is built lazily, on the first control walk: the
    control answers are cached per slice (``_CONTROL_CLI``/``_CONTROL_MCP``),
    so most cases never need a control world at all."""
    # The walks run commands that write relative to the working directory
    # (an export's default folder): run them where nothing is kept.
    (tmp_path / "cwd").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    (tmp_path / "control").mkdir()
    (tmp_path / "broken").mkdir()
    # bad's entry has an id no placeholder (``x``) names: a command looking
    # up an id compares the same lookup in both worlds.
    broken, _, bad = _two_kbs(tmp_path / "broken", bad_id="only-in-bad")
    control_holder: list = []

    def _control():
        if not control_holder:
            control_holder.append(_two_kbs(tmp_path / "control", bad_id="only-in-bad")[0])
        return control_holder[0]

    try:
        yield _control, broken, bad
    finally:
        if control_holder:
            control_holder[0].close()
        broken.close()


@pytest.mark.parametrize("part", range(CLI_SLICES))
@pytest.mark.parametrize("kind", REFUSED_KINDS)
def test_no_cli_command_that_spans_kbs_is_stopped_by_one_kb_yaml(
    kind, part, two_worlds, tmp_path_factory
):
    """Every CLI command that spans the KBs answers with one KB's kb.yaml
    refused as it answers with that kb.yaml good: the control run is the
    expected side. One slice of the command list per case (``CLI_SLICES``)."""
    control_factory, broken_world, bad = two_worlds
    _make(kind, bad)
    control = _control_cli_walk(control_factory, part, _session_cache_dir(tmp_path_factory))
    broken = _walk_cli(broken_world, bad, restore=lambda: None, part=part)
    assert len(control) >= 10, sorted(control)  # the slice found its commands
    assert _differences(control, broken) == []
    assert _rows(broken_world, "bad") == ["only-in-bad"]


@pytest.mark.parametrize("kind", REFUSED_KINDS)
def test_no_mcp_tool_that_spans_kbs_is_stopped_by_one_kb_yaml(kind, two_worlds, tmp_path_factory):
    """The same for every MCP tool that does not require ``kb_name``."""
    control_factory, broken_world, bad = two_worlds
    _make(kind, bad)
    control = _control_mcp_walk(control_factory, _session_cache_dir(tmp_path_factory))
    broken = _walk_mcp(broken_world)
    assert len(control) > 50, sorted(control)
    assert _differences(control, broken) == []


def test_qa_duplicates_names_the_kb_and_compares_the_others(one_broken):
    world, bad = one_broken
    good = world.kb_path("good")
    for i in (1, 2):
        (good / f"dup-{i}.md").write_text(
            f"---\nid: dup-{i}\ntype: note\ntitle: The same title\n---\nB\n", encoding="utf-8"
        )
    assert world.cli("index", "sync", "-k", "good", "--no-embed").exit_code == 0

    result = world.cli("qa", "duplicates", "--type", "note", "--format", "json")
    assert result.exit_code == 3, result.output  # partial: bad left out
    doc = _json_doc(result)
    assert [(r["kb"], r["error_code"]) for r in doc["unreadable_kbs"]] == [
        ("bad", "KB_CONFIG_INVALID")
    ]
    assert doc["unreadable_kbs"][0]["error"] == FIXED_MESSAGE
    assert {(p["a"]["id"], p["b"]["id"]) for p in doc["pairs"]} >= {("dup-1", "dup-2")}


def test_list_edge_types_names_the_kb_and_lists_the_others(one_broken):
    from pyrite.server.mcp_server import PyriteMCPServer

    world, bad = one_broken
    with world.pointed():
        config = load_config()
    mcp = PyriteMCPServer(config=config, tier="admin")
    try:
        every = mcp._dispatch_tool("list_edge_types", {})
        assert "error_code" not in every, every
        assert [(r["kb"], r["error_code"]) for r in every["unreadable_kbs"]] == [
            ("bad", "KB_CONFIG_INVALID")
        ]
        assert "error_code" not in mcp._dispatch_tool("list_edge_types", {"kb_name": "good"})
        one = mcp._dispatch_tool("list_edge_types", {"kb_name": "bad"})
        assert (one["error_code"], one["error"]) == ("KB_CONFIG_INVALID", FIXED_MESSAGE)
    finally:
        mcp.close()


# -- Every print site shows the one message --------------------------------------


@pytest.mark.parametrize("part", range(PRINT_SLICES))
def test_every_console_script_prints_the_one_message(part, one_broken):
    """Every command of pyrite, pyrite-read and pyrite-admin that names the
    broken KB (``-k bad`` or a KB argument): a ``KB_CONFIG_INVALID`` it prints
    carries the fixed message, never the file's path or the parser's words.
    Sliced across ``PRINT_SLICES`` so xdist parallelizes the walk (#2509)."""
    world, bad = one_broken
    commands = sorted(
        ((root, path, cmd) for root, path, cmd in _cli_leaves() if any(_kb_params(cmd))),
        key=lambda c: (c[0], c[1]),
    )
    if part == 0:
        all_names = {" ".join((root, *path)) for root, path, _ in commands}
        assert {"pyrite-read get", "pyrite get"} <= all_names, all_names
    walked, wrong = [], []
    for root, path, cmd in commands[part::PRINT_SLICES]:
        result = _run(world, bad, root, path, _args(cmd, kb="bad"))
        walked.append(" ".join((root, *path)))
        out = result.output
        if _error_code(out) == "KB_CONFIG_INVALID":
            message = json.loads(out[out.index("{") :])["error"]
        elif "ERROR [KB_CONFIG_INVALID]: " in out:  # a command that prints text
            message = out.split("ERROR [KB_CONFIG_INVALID]: ", 1)[1].strip()
        else:
            continue
        if not message.startswith(FIXED_MESSAGE) or str(bad) in message:
            wrong.append((" ".join((root, *path)), message[:120]))
    assert len(walked) >= 20, walked
    assert wrong == [], wrong


# -- (c) Where the details are, per console script -----------------------------

#: Each console script of pyproject.toml, run through its own ``main`` (the
#: server's with ``uvicorn.run`` stubbed out: its start is configure logging,
#: then load the config), with a command that does not name the broken KB.
CONSOLE_SCRIPTS = {
    "pyrite": (
        "from pyrite.cli import main; main()",
        ["get", "g", "-k", "good", "--format", "json"],
    ),
    "pyrite-read": (
        "from pyrite.read_cli import main; main()",
        ["get", "g", "-k", "good", "--format", "json"],
    ),
    "pyrite-admin": ("from pyrite.admin_cli import main; main()", ["kb", "list"]),
    "pyrite-server": (
        "import uvicorn\nuvicorn.run = lambda *a, **k: None\n"
        "from pyrite.server.api import main; main()",
        [],
    ),
}


#: Scripts that are the bound local process (``acting.is_local_process``)
#: and logged the words before round 2; ``pyrite-read`` and ``pyrite-server``
#: logged "the server log has the details" in the server log itself.
LOGGED_BEFORE = {"pyrite", "pyrite-admin"}


@pytest.mark.parametrize(
    "script",
    [
        pytest.param(s, marks=pytest.mark.control(reason="a local-process script; logged before"))
        if s in LOGGED_BEFORE
        else s
        for s in CONSOLE_SCRIPTS
    ],
)
def test_each_console_script_logs_the_parsers_words_at_load(script, tmp_path):
    """At the default log level, the config load writes one line to the
    process's own log (stderr): the fixed text and the parser's words, never
    "the server log has the details" (it is the server log)."""
    import subprocess

    world, good, bad = _two_kbs(tmp_path)
    world.close()
    raw = SHAPES["not-utf8"]
    (bad / "kb.yaml").write_bytes(raw)
    code, args = CONSOLE_SCRIPTS[script]
    env = {**os.environ, "PYRITE_CONFIG_DIR": str(world.config_dir), "HOME": str(tmp_path)}
    env.pop("PYRITE_LOG_LEVEL", None)
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys\nsys.argv = [{script!r}, *sys.argv[1:]]\n{code}",
            *args,
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        cwd=tmp_path,
    )
    lines = [line for line in proc.stderr.splitlines() if "KB bad:" in line]
    assert len(lines) == 1, proc.stderr
    words = ""
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as e:  # the decoder's own words, not Pyrite's
        words = str(e)
    assert FIXED_MESSAGE in lines[0] and words in lines[0], lines[0]
    assert "the server log has the details" not in lines[0]
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


def test_a_file_broken_after_the_load_is_logged_once_with_the_parsers_words(tmp_path, caplog):
    """A running process whose kb.yaml breaks later: the first read that
    finds it broken logs the fixed text and the parser's words; later reads of
    the same file do not log again."""
    import logging

    from pyrite.exceptions import KBUnreadableError

    world, good, bad = _two_kbs(tmp_path)
    try:
        with world.pointed():
            config = load_config()
        kb = config.get_kb("bad")
        assert kb.kb_schema is not None
        (bad / "kb.yaml").write_bytes(SHAPES["syntax-error"])
        with caplog.at_level(logging.WARNING, logger="pyrite.config"):
            for _ in range(3):
                with pytest.raises(KBUnreadableError):
                    _ = kb.kb_schema
        lines = [r.getMessage() for r in caplog.records if "KB bad:" in r.getMessage()]
        assert len(lines) == 1, lines
        assert FIXED_MESSAGE in lines[0] and "while parsing a flow sequence" in lines[0]
    finally:
        world.close()


@pytest.mark.parametrize("status", [None, "todo"])
@pytest.mark.parametrize("kind", ["duplicate-key", "link-to-good", "hard-link", "socket"])
def test_qa_duplicates_leaves_out_and_names_a_kb_of_any_refused_kind(kind, status, tmp_path):
    """With ``--status`` the settled statuses are not needed, and the KB is
    still left out and named (the schema is read either way)."""
    world, good, bad = _two_kbs(tmp_path)
    try:
        for kb, prefix in ((good, "dup"), (bad, "bad-dup")):
            for i in (1, 2):
                (kb / f"{prefix}-{i}.md").write_text(
                    f"---\nid: {prefix}-{i}\ntype: task\ntitle: The same title\n"
                    "status: todo\n---\nB\n",
                    encoding="utf-8",
                )
        assert world.cli("index", "sync", "--no-embed").exit_code == 0
        _make(kind, bad)
        args = ["qa", "duplicates", "--type", "task", "--format", "json"]
        if status:
            args += ["--status", status]
        result = world.cli(*args)
        assert result.exit_code == 3, result.output
        doc = _json_doc(result)
        assert [(r["kb"], r["error_code"]) for r in doc["unreadable_kbs"]] == [("bad", KINDS[kind])]
        assert {(p["a"]["id"], p["b"]["id"]) for p in doc["pairs"]} >= {("dup-1", "dup-2")}
        assert all("bad" not in (p["a"]["kb_name"], p["b"]["kb_name"]) for p in doc["pairs"])
    finally:
        world.close()


@pytest.mark.parametrize("kind", ["link-to-good", "hard-link", "socket"])
def test_list_edge_types_names_a_kb_of_any_refused_kind(kind, tmp_path):
    from pyrite.server.mcp_server import PyriteMCPServer

    world, good, bad = _two_kbs(tmp_path)
    try:
        _make(kind, bad)
        with world.pointed():
            config = load_config()
        mcp = PyriteMCPServer(config=config, tier="admin")
        try:
            every = mcp._dispatch_tool("list_edge_types", {})
            assert "error_code" not in every, every
            assert [(r["kb"], r["error_code"]) for r in every["unreadable_kbs"]] == [
                ("bad", KINDS[kind])
            ]
            one = mcp._dispatch_tool("list_edge_types", {"kb_name": "bad"})
            assert one["error_code"] == KINDS[kind], one
        finally:
            mcp.close()
    finally:
        world.close()


@pytest.mark.parametrize("kind", ["link-to-good", "hard-link"])
def test_a_kb_yaml_that_leads_outside_keeps_its_rows_through_every_reconcile(kind, tmp_path):
    """The groom's hole for OUTSIDE_KB_ROOT: before round 2, index build and kb
    reindex read every file against a schema they could not have and retired
    every row."""
    world, good, bad = _two_kbs(tmp_path)
    try:
        _make(kind, bad)
        assert world.cli("index", "build", "--no-embed").exit_code == 3
        assert _rows(world, "bad") == ["x"]
        reindex = world.cli("kb", "reindex", "-k", "bad", "--format", "json")
        assert reindex.exit_code == 1, reindex.output
        assert (
            json.loads(reindex.output.strip().splitlines()[-1])["error_code"] == "OUTSIDE_KB_ROOT"
        )
        assert world.cli("index", "sync", "--no-embed").exit_code == 3
        assert _rows(world, "bad") == ["x"]
        listed = {
            k["name"]: k for k in _json_doc(world.cli("kb", "list", "--format", "json"))["kbs"]
        }
        assert listed["bad"]["error_code"] == "OUTSIDE_KB_ROOT"
        health = world.cli("index", "health", "--format", "json")
        assert _json_doc(health)["status"] == "unhealthy"
    finally:
        world.close()


@pytest.mark.parametrize("kind", ["deep-block", "deep-flow"])
def test_deep_yaml_refusal_leaves_no_unraisable_exception_or_deep_traceback(
    kind, tmp_path, monkeypatch
):
    """Refusing deep-block / deep-flow kb.yaml is deterministic (#1899): no
    deep traceback chain or retained ``__context__`` outlives ``read_kb_yaml``."""
    from pyrite.exceptions import KBConfigInvalidError
    from pyrite.utils import yaml as yaml_utils

    kb_dir = tmp_path / "deep-kb"
    kb_dir.mkdir()
    (kb_dir / "kb.yaml").write_text("", encoding="utf-8")
    _make(kind, kb_dir)

    def _tb_depth(tb) -> int:
        depth = 0
        while tb is not None:
            depth += 1
            tb = tb.tb_next
        return depth

    with pytest.raises(KBConfigInvalidError) as exc_info:
        yaml_utils.read_kb_yaml(kb_dir)
    assert exc_info.value.error_code == "KB_CONFIG_INVALID"
    assert exc_info.value.__context__ is None
    cause = exc_info.value.__cause__
    assert isinstance(cause, RecursionError)
    assert cause.__traceback__ is None
    assert _tb_depth(exc_info.value.__traceback__) <= 10

    # Also prove that if load_yaml_file itself raises RecursionError from a deep
    # call stack, read_kb_yaml strips both __context__ and __cause__ frames.
    def _deep_recurse(depth: int) -> None:
        if depth > 0:
            _deep_recurse(depth - 1)
        raise RecursionError("simulated deep recursion")

    def _failing_load(*_args, **_kwargs):
        _deep_recurse(50)

    monkeypatch.setattr(yaml_utils, "load_yaml_file", _failing_load)
    with pytest.raises(KBConfigInvalidError) as fallback_exc:
        yaml_utils.read_kb_yaml(kb_dir)
    assert fallback_exc.value.error_code == "KB_CONFIG_INVALID"
    assert fallback_exc.value.__context__ is None
    assert isinstance(fallback_exc.value.__cause__, RecursionError)
    assert str(fallback_exc.value.__cause__) == "simulated deep recursion"
    assert fallback_exc.value.__cause__.__traceback__ is None
