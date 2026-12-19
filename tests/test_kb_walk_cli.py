"""Every CLI command that takes a KB name asks the one resolver -- walked (#952, #924).

The REST and MCP halves are `tests/test_kb_walk.py`. The CLI has no
dependency tree and no dispatcher: each command reads its own `-k`/`--kb` or
positional KB. So this walk reads the Typer trees of `pyrite`, `pyrite-read`
and `pyrite-admin`, finds every leaf with a KB-bearing parameter, fills the
other required parameters with values that pass, and runs it through the real
root with:

- an **unknown** name: exit 1 and `KB_NOT_FOUND`, never an empty result and
  exit 0 (`tags`, `timeline`, `task list`, `qa validate`, `sw backlog` did
  that; #924);
- a **shortname**: `KB_NOT_FOUND`, with the full name suggested (shortnames
  are link syntax only, ADR-0049 Q3).

A KB parameter that is not a lookup (the name of a KB being created) is
listed in `NOT_A_LOOKUP` with its reason; an unlisted parameter on a new
command fails `test_every_kb_parameter_is_walked_or_classified`. An extension
group may be absent from `pyrite.cli.app` in a worker that imported the
extension's own CLI first (#900), so extension commands are walked when
present and never required.
"""

from __future__ import annotations

import re

import pytest
import typer
from typer.testing import CliRunner

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.models import NoteEntry
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository
from tests.outcome_walk import leaves, param_choices, param_kind, root_app

ROOTS = ("pyrite", "pyrite-read", "pyrite-admin")
KB_PARAMS = {"kb", "kb_name", "source_kb", "target_kb", "center_kb", "kb_a", "kb_b"}
FULL, SHORT, UNKNOWN = "demo", "dm", "no-such-kb"
#: A registered, indexed KB per form of "not a folder" (#2403, #2123).
GONE = {"missing": "gone", "file": "gone-file", "dangling-link": "gone-link"}
EXTENSION_GROUPS = {"zettel", "sw", "investigation", "wiki", "social"}

#: KB parameters that name a KB without looking one up, with the reason.
NOT_A_LOOKUP: dict[tuple[str, str, str], str] = {
    ("pyrite", "kb add", "name"): "the name of the KB being registered",
    ("pyrite", "kb create", "name"): "the name of the KB being created",
    ("pyrite-admin", "kb add", "name"): "the name of the KB being registered",
}

_FILE_LIKE = re.compile(r"file|input|path|schema|alias", re.I)

#: What a command needs beside its KB to get past its own validation, so the
#: KB is the one thing wrong with the call.
EXTRA_ARGS: dict[str, list[str]] = {
    "pyrite create": ["--title", "Walk"],
    "pyrite update": ["--title", "Walk"],
    "pyrite task create": ["Walk"],
    "pyrite task update": ["--assignee", "walker"],
    "pyrite delete": ["--force"],
    "pyrite links bulk-create": ["{links}"],
    "pyrite import": ["--format", "markdown"],
    # QUERY is optional (`--batch` replaces it), so the walk must fill it.
    "pyrite search": ["x"],
    "pyrite-read search": ["x"],
}
#: A positional argument that must be one of a command's own words.
POSITIONAL: dict[tuple[str, str], str] = {("pyrite wiki review", "action"): "approve"}
#: KB parameters a command takes only together (`links asymmetric --kb-a/--kb-b`).
PAIRED: dict[str, tuple[str, ...]] = {"pyrite links asymmetric": ("kb_a", "kb_b")}


@pytest.fixture(scope="module")
def cli_files(tmp_path_factory):
    """Two KBs, one with a shortname, in a config file the real CLI loads;
    built once per module, pointed at per test by `cli_world`."""
    from pyrite.utils.yaml import dump_yaml_file

    tmp = tmp_path_factory.mktemp("kb-walk-cli")
    kbs = []
    for name, short in ((FULL, SHORT), ("other", None), *((g, None) for g in GONE.values())):
        path = tmp / name
        path.mkdir()
        kbs.append(KBConfig(name=name, path=path, kb_type="generic", shortname=short))
        KBRepository(kbs[-1]).save(NoteEntry(id="hello", title="Hello", body="Body", tags=["t"]))
    config = PyriteConfig(
        knowledge_bases=kbs, settings=Settings(index_path=tmp / "index.db", auto_embed=False)
    )
    db = PyriteDB(config.settings.index_path)
    for kb in kbs:
        IndexManager(db, config).sync_kb(kb)
    db.close()
    # Indexed, then the folder goes: each KB in GONE is one form of "not a
    # folder" (#2403), with its index rows kept.
    for shape, name in GONE.items():
        _make_gone(tmp / name, shape)
    config_dir = tmp / "config"
    config_dir.mkdir()
    config_file = config_dir / "config.yaml"
    dump_yaml_file(config.to_dict(), config_file)
    afile = tmp / "input.md"
    afile.write_text("---\nid: x\ntype: note\ntitle: X\n---\nBody\n")
    links = tmp / "links.yaml"
    links.write_text("- source: hello\n  target: hello\n")
    return {
        "file": str(afile),
        "links": str(links),
        "tmp": tmp,
        "config_dir": config_dir,
        "config_file": config_file,
    }


@pytest.fixture
def cli_world(cli_files, monkeypatch):
    """Point the real CLI at the world, per test: the root conftest's own
    per-test isolation runs after a module fixture and would override it."""
    import pyrite.config as config_module

    monkeypatch.setenv("PYRITE_CONFIG_DIR", str(cli_files["config_dir"]))
    monkeypatch.setenv("PYRITE_DATA_DIR", str(cli_files["tmp"]))
    monkeypatch.setattr(config_module, "CONFIG_DIR", cli_files["config_dir"])
    monkeypatch.setattr(config_module, "CONFIG_FILE", cli_files["config_file"])
    return cli_files


def _is_kb_param(p, path: tuple[str, ...]) -> bool:
    """A parameter that names a KB: by its option string (``-k``/``--kb``,
    whatever the parameter is called, a list included), by one of the names
    the positional and paired forms use, or the `kb` group's route name."""
    by_option = any(o in ("-k", "--kb") for o in getattr(p, "opts", ()))
    is_kb_route_name = p.name == "name" and path[:1] == ("kb",)
    return by_option or p.name in KB_PARAMS or is_kb_route_name


def _kb_params():
    """(root, command path, param) for every KB-bearing parameter."""
    out = []
    for root in ROOTS:
        for path, cmd in leaves(typer.main.get_command(root_app(root))):
            for p in cmd.params:
                if _is_kb_param(p, path):
                    out.append((root, " ".join(path), p.name))
    return out


def _cases():
    return [c for c in _kb_params() if c not in NOT_A_LOOKUP]


def _argv(root: str, command: str, kb_param: str, probe: str, files: dict) -> list[str]:
    """The command line: every required parameter filled with a value that
    passes, every other KB parameter the full name, and `kb_param` the probe."""
    path = tuple(command.split())
    cmd = dict(leaves(typer.main.get_command(root_app(root))))[path]
    key = f"{root} {command}"
    argv = list(path) + [a.format(**files) for a in EXTRA_ARGS.get(key, [])]
    given = {a for a in EXTRA_ARGS.get(key, []) if a.startswith("--")}
    paired = PAIRED.get(key, ())
    for p in cmd.params:
        name_is_kb = _is_kb_param(p, path)
        if p.opts[0] in given:
            continue
        if p.name == kb_param:
            value = probe
        elif name_is_kb and (p.required or (p.name in paired and kb_param in paired)):
            value = FULL
        elif not p.required:
            continue
        elif (key, p.name) in POSITIONAL:
            value = POSITIONAL[(key, p.name)]
        elif _FILE_LIKE.search(p.name):
            value = files["file"]
        else:
            kind = param_kind(p)
            if kind in ("integer", "float"):
                value = "1"
            elif kind == "choice":
                value = param_choices(p)[0]
            else:
                value = "x"
        if p.param_type_name == "argument":
            argv.append(value)
        else:
            argv += [p.opts[0], value]
    # The output option, not a command's own `--format` (export's target,
    # import's input format): named `output_format`, or `fmt` with "output"
    # in its help.
    if any(
        "--format" in p.opts
        and (p.name == "output_format" or (p.name == "fmt" and "output" in (p.help or "").lower()))
        for p in cmd.params
    ):
        argv += ["--format", "json"]
    return argv


def _run(root: str, argv: list[str]):
    return CliRunner().invoke(root_app(root), argv)


def _case_id(case):
    return f"{case[0]} {case[1]} [{case[2]}]"


#: Parameters that look like a KB (``kb`` in the name) and are not one, with
#: the reason. Anything else that looks like a KB and is neither walked nor in
#: NOT_A_LOOKUP fails the pin below.
NOT_A_KB: dict[str, str] = {
    "kb_type": "a KB type (generic, software, ...), not a KB",
}


def _kb_looking_params():
    """(root, command path, param) for every parameter that could name a KB:
    ``-k``/``--kb`` among its options, or ``kb`` in its name. Found from the
    tree, not from a list of names, so a new spelling of either cannot
    escape. What would: a KB option spelled with neither (say ``--target``
    taking a KB name); that is the one gap this pin cannot see."""
    out = []
    for root in ROOTS:
        for path, cmd in leaves(typer.main.get_command(root_app(root))):
            for p in cmd.params:
                by_option = any(o in ("-k", "--kb") for o in getattr(p, "opts", ()))
                if by_option or "kb" in (p.name or ""):
                    out.append((root, " ".join(path), p.name))
    return out


@pytest.mark.control(reason="a pin on the tree: fails when a command is added unclassified")
def test_every_kb_parameter_is_walked_or_classified():
    found = set(_kb_params())
    stale = {k for k in NOT_A_LOOKUP if k not in found and k[1].split()[0] not in EXTENSION_GROUPS}
    assert not stale, f"classified but no longer in the tree: {sorted(stale)}"
    assert ("pyrite", "tags", "kb_name") in found and ("pyrite", "qa validate", "kb_name") in found
    # The two list-valued KB options (#966 review): found by their option
    # string, not by a name the fixed set happened to hold.
    assert ("pyrite", "investigation search", "kb_names") in found
    assert ("pyrite", "investigation dedup", "kb_names") in found
    # Nothing that looks like a KB escapes: it is walked, or it is named
    # here with the reason it is not a lookup.
    escaped = {c for c in _kb_looking_params() if c not in found and c[2] not in NOT_A_KB}
    assert not escaped, f"looks like a KB, neither walked nor classified: {sorted(escaped)}"


@pytest.mark.parametrize("case", _cases(), ids=_case_id)
def test_an_unknown_kb_is_refused(cli_world, case):
    root, command, param = case
    result = _run(root, _argv(root, command, param, UNKNOWN, cli_world))
    assert result.exit_code == 1, (result.exit_code, result.output)
    assert "KB_NOT_FOUND" in result.output, result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("case", _cases(), ids=_case_id)
def test_a_shortname_is_refused_with_the_full_name(cli_world, case):
    root, command, param = case
    result = _run(root, _argv(root, command, param, SHORT, cli_world))
    assert result.exit_code == 1, (result.exit_code, result.output)
    assert "KB_NOT_FOUND" in result.output and FULL in result.output, result.output


@pytest.mark.control(reason="a pin on the tree: an extension's CLI group that vanished (#900)")
def test_every_installed_extensions_group_is_mounted():
    """The walk covers an extension's commands only when its group is on
    the `pyrite` root; a plugin whose `get_cli_commands` raised vanishes
    from the tree (#900), and its KB parameters with it. Each of this
    repo's extensions is installed here, so each group must be mounted."""
    root = typer.main.get_command(root_app("pyrite"))
    mounted = set(root.commands)
    assert EXTENSION_GROUPS <= mounted, sorted(EXTENSION_GROUPS - mounted)


@pytest.mark.parametrize(
    "argv",
    [
        ["tags", "-k", "registered-later", "--format", "json"],
        ["sw", "backlog", "-k", "registered-later", "--format", "json"],
        ["investigation", "search", "x", "-k", "registered-later", "--json"],
    ],
    ids=lambda a: " ".join(a[:2]),
)
def test_a_registry_only_kb_is_found_by_a_command_that_loads_its_own_config(cli_world, argv):
    """A KB `pyrite kb add` registered in the index, absent from config.yaml:
    a core command and two extension commands that resolve with
    `require_kb(load_config(), ...)` find it (the registry is merged into the
    config the command keeps, and a plugin handler resolves again with the
    index open), so the check passed is not a KB that then goes missing."""
    path = cli_world["tmp"] / "registered-later"
    path.mkdir(exist_ok=True)
    db = PyriteDB(cli_world["tmp"] / "index.db")
    try:
        db.register_kb(name="registered-later", kb_type="generic", path=str(path), source="user")
    finally:
        db.close()
    result = _run("pyrite", argv)
    assert result.exit_code == 0, (result.exit_code, result.output)
    assert "KB_NOT_FOUND" not in result.output, result.output


@pytest.mark.parametrize(
    ("spec", "exit_code", "expect"),
    [
        (f"{UNKNOWN}:hello", 1, "KB_NOT_FOUND"),
        (f"{SHORT}:hello", 1, FULL),
        pytest.param(
            f"{FULL}:hello",
            0,
            '"hello"',
            marks=pytest.mark.control(reason="a full name was read before the fix too"),
        ),
    ],
    ids=["unknown", "shortname", "full-name"],
)
def test_batch_read_resolves_the_kb_in_each_spec(cli_world, spec, exit_code, expect):
    """`batch-read kb:id` names its KB inside a positional spec, which no
    `-k` detection sees: an unknown KB or a shortname is refused as every
    other surface refuses it, not reported as `not_found` (#966 review)."""
    result = _run("pyrite", ["batch-read", spec, "--format", "json"])
    assert result.exit_code == exit_code, (result.exit_code, result.output)
    assert expect in result.output, result.output
    if exit_code == 1:
        assert "KB_NOT_FOUND" in result.output


# ---------------------------------------------------------------------------
# A KB whose folder is gone (#2403 core slice; #2123 acceptance 1)
# ---------------------------------------------------------------------------


def _make_gone(path, shape: str) -> None:
    """Make ``path`` one form of "not a folder": missing, a file, or a
    symbolic link to nothing."""
    import shutil

    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)
    if shape == "file":
        path.write_text("not a folder\n")
    elif shape == "dangling-link":
        path.symlink_to(path.parent / "nowhere-at-all")


#: The commands that report on or remove a KB, which answer for a KB whose
#: folder is gone instead of refusing it (``require_folder=False``), with
#: the reason. Every other KB-taking command answers ``KB_UNREADABLE``.
FOLDER_NOT_REQUIRED: dict[tuple[str, str, str], str] = {
    ("pyrite", "kb health", "kb_name"): (
        "the report a gone folder is for: healthy false, path_exists false, exit 1"
    ),
    ("pyrite", "kb remove", "name"): "removes the registration, the way out of a gone folder",
    ("pyrite-admin", "kb remove", "name"): (
        "removes the config entry, the way out of a gone folder"
    ),
    ("pyrite", "kb validate", "name"): "reports 'KB path does not exist', exit 1",
    ("pyrite", "qa validate", "kb_name"): (
        "a check: reports the gone folder as a kb_unreadable issue, as before "
        "(tests/test_qa_records_only_what_ran.py)"
    ),
    ("pyrite-admin", "kb validate", "name"): "reports 'KB path does not exist', exit 1",
}


#: Cases that answered KB_UNREADABLE for a gone folder before #2403, by a
#: check of their own: they hold before and after.
ALREADY_REFUSED: dict[tuple[str, str, str], str] = {
    ("pyrite", "qa assess", "kb_name"): "QA refused a missing folder itself (#950)",
}


def _gone_cases():
    return [
        pytest.param(c, marks=pytest.mark.control(reason=ALREADY_REFUSED[c]))
        if c in ALREADY_REFUSED
        else c
        for c in _cases()
        if c not in FOLDER_NOT_REQUIRED
    ]


@pytest.mark.control(reason="a pin on the opt-out table: every row is a walked case")
def test_every_opt_out_is_a_walked_case():
    assert set(FOLDER_NOT_REQUIRED) <= set(_cases())


@pytest.mark.parametrize("shape", list(GONE))
@pytest.mark.parametrize("case", _gone_cases(), ids=_case_id)
def test_a_kb_whose_folder_is_gone_is_unreadable(cli_world, case, shape):
    """Every command that takes a KB answers a KB whose folder is gone with
    ``KB_UNREADABLE``, exit 1, and puts nothing where the folder was (a
    create does not make the folder, #2123). Fails before #2403: `tags -k
    gone` exits 0 with no tags."""
    root, command, param = case
    path = cli_world["tmp"] / GONE[shape]
    try:
        result = _run(root, _argv(root, command, param, GONE[shape], cli_world))
        assert result.exit_code == 1, (result.exit_code, result.output)
        assert "KB_UNREADABLE" in result.output, result.output
        assert "Traceback" not in result.output
        assert str(cli_world["tmp"]) not in result.output, result.output
        assert not path.is_dir(), "the command put a folder where the KB's was"
    finally:
        _make_gone(path, shape)


@pytest.mark.control(reason="an opt-out: its report held before the check, and must keep holding")
@pytest.mark.parametrize("root", ["pyrite", "pyrite-admin"])
def test_kb_validate_reports_a_gone_folder(cli_world, root):
    """An opt-out: the check answers its own report, exit 1."""
    result = _run(root, ["kb", "validate", GONE["missing"]])
    assert result.exit_code == 1, (result.exit_code, result.output)
    assert "KB_UNREADABLE" not in result.output, result.output


@pytest.mark.parametrize("shape", list(GONE))
def test_kb_health_exits_1_for_a_gone_folder(cli_world, shape):
    """#2123, the maintainer's decision of 2026-12-14: `kb health` reports a
    gone folder (JSON unchanged) and exits 1."""
    import json

    result = _run("pyrite", ["kb", "health", "-k", GONE[shape], "--format", "json"])
    assert result.exit_code == 1, (result.exit_code, result.output)
    body = json.loads(result.output)
    assert body["healthy"] is False, body
    # The report is unchanged: `path_exists` is "the path exists", so a file
    # where the folder was says true; the exit code says the folder is gone.
    assert body["path_exists"] is (shape == "file"), body


@pytest.mark.control(reason="a present, healthy KB exits 0 before and after")
def test_kb_health_exits_0_for_a_healthy_kb(cli_world):
    import json

    result = _run("pyrite", ["kb", "health", "-k", FULL, "--format", "json"])
    assert result.exit_code == 0, (result.exit_code, result.output)
    assert json.loads(result.output)["healthy"] is True


@pytest.mark.control(reason="an opt-out: removal worked before the check, and must keep working")
def test_kb_remove_removes_a_registry_kb_whose_folder_is_gone(cli_world):
    """An opt-out: removing the registration is the way out."""
    db = PyriteDB(cli_world["tmp"] / "index.db")
    try:
        db.register_kb(
            name="added-gone",
            kb_type="generic",
            path=str(cli_world["tmp"] / "added-gone"),
            source="user",
        )
    finally:
        db.close()
    result = _run("pyrite", ["kb", "remove", "added-gone", "--force"])
    assert result.exit_code == 0, (result.exit_code, result.output)
    db = PyriteDB(cli_world["tmp"] / "index.db")
    try:
        assert db.get_kb_stats("added-gone") is None
    finally:
        db.close()


@pytest.mark.control(reason="an opt-out: removal worked before the check, and must keep working")
def test_pyrite_admin_kb_remove_removes_a_config_kb_whose_folder_is_gone(
    cli_files, tmp_path, monkeypatch
):
    """An opt-out, on its own copy of the config (it rewrites config.yaml)."""
    import shutil

    import pyrite.config as config_module

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    shutil.copy(cli_files["config_file"], config_dir / "config.yaml")
    monkeypatch.setenv("PYRITE_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("PYRITE_DATA_DIR", str(cli_files["tmp"]))
    monkeypatch.setattr(config_module, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(config_module, "CONFIG_FILE", config_dir / "config.yaml")
    result = _run("pyrite-admin", ["kb", "remove", GONE["missing"]])
    assert result.exit_code == 0, (result.exit_code, result.output)
    assert config_module.load_config().get_kb(GONE["missing"]) is None


def test_a_refusal_keeps_the_rows_and_they_answer_again(cli_world):
    """#1542: refusing a command retires no row; the folder back, the entry
    reads again."""
    import json

    path = cli_world["tmp"] / FULL
    away = cli_world["tmp"] / f"{FULL}-away"
    path.rename(away)
    try:
        refused = _run("pyrite", ["get", "hello", "-k", FULL, "--format", "json"])
        assert refused.exit_code == 1, refused.output
        assert json.loads(refused.output)["error_code"] == "KB_UNREADABLE", refused.output
        synced = _run("pyrite", ["index", "sync", "-k", FULL, "--format", "json"])
        assert synced.exit_code == 1, synced.output
    finally:
        away.rename(path)
    again = _run("pyrite", ["get", "hello", "-k", FULL, "--format", "json"])
    assert again.exit_code == 0, again.output
    assert json.loads(again.output)["id"] == "hello"


def _own_config(cli_files, tmp_path, monkeypatch):
    """A copy of the walk's config for a test that rewrites it or puts a
    folder back, so the shared world stays as the walk needs it."""
    import shutil

    import pyrite.config as config_module

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    text = cli_files["config_file"].read_text().replace(str(cli_files["tmp"]), str(tmp_path))
    (config_dir / "config.yaml").write_text(text)
    for name in (FULL, "other"):
        shutil.copytree(cli_files["tmp"] / name, tmp_path / name)
    shutil.copy(cli_files["tmp"] / "index.db", tmp_path / "index.db")
    monkeypatch.setenv("PYRITE_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("PYRITE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config_module, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(config_module, "CONFIG_FILE", config_dir / "config.yaml")
    return config_module


def test_init_at_a_gone_kbs_own_path_gives_it_its_folder_back(cli_files, tmp_path, monkeypatch):
    """An opt-out (#2403): `pyrite init` asks whether the name is taken, not
    whether the KB can be read, so a KB whose folder is gone gets one back at
    its own path; the KB then answers again."""
    _own_config(cli_files, tmp_path, monkeypatch)
    gone = tmp_path / GONE["missing"]
    assert not gone.exists()
    refused = _run("pyrite", ["tags", "-k", GONE["missing"], "--format", "json"])
    assert refused.exit_code == 1 and "KB_UNREADABLE" in refused.output, refused.output
    made = _run(
        "pyrite",
        ["init", "-t", "empty", "--path", str(gone), "--name", GONE["missing"], "--format", "json"],
    )
    assert made.exit_code == 0, made.output
    assert gone.is_dir()
    again = _run("pyrite", ["tags", "-k", GONE["missing"], "--format", "json"])
    assert again.exit_code == 0, again.output
