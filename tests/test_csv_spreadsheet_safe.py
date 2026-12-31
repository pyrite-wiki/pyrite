"""Opt-in spreadsheet-safe CSV output (#851).

Raw CSV (`--format csv`, `Accept: text/csv`, `GET /api/entries/export?format=csv`)
stays byte-identical to today because scripts consume it as data. Spreadsheet
users opt in with `--format csv-safe` on any CSV-capable CLI command,
`?csv_safe=true` alongside `Accept: text/csv` on REST content-negotiated routes,
or `format=csv-safe` / `format=csv&csv_safe=true` on `GET /api/entries/export`.

Every CSV Pyrite emits passes through `pyrite/formats/csv_fmt.py`. The AST
scans below pin that invariant and the full CLI and REST emitter inventories so
a new CSV emitter cannot appear untested.
"""

from __future__ import annotations

import ast
import csv
import inspect
import io
import json
from pathlib import Path

import pytest
from starlette.requests import Request

from pyrite.config import KBConfig
from pyrite.formats import format_response, get_format_registry, negotiate_format
from pyrite.server.api import negotiate_response
from tests.search_verdict_seed import seed_entry_world

ROOT = Path(__file__).resolve().parent.parent

#: The four leading formula triggers named in #851.
TICKET_PREFIXES = ("=", "+", "-", "@")

#: All leading characters guarded by spreadsheet-safe CSV.
ALL_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

#: Every CLI command declaring `--format` with CSV support (via
#: `validate_output_format` or `output_format_choice` including CSV).
CLI_CSV_EMITTERS = {
    ("pyrite/cli/__init__.py", "auth_status"),
    ("pyrite/cli/__init__.py", "auth_whoami"),
    ("pyrite/cli/__init__.py", "list_kbs"),
    ("pyrite/cli/browse_commands.py", "backlinks_cmd"),
    ("pyrite/cli/browse_commands.py", "batch_read"),
    ("pyrite/cli/browse_commands.py", "list_entries_cmd"),
    ("pyrite/cli/browse_commands.py", "recent_entries"),
    ("pyrite/cli/browse_commands.py", "tags_cmd"),
    ("pyrite/cli/browse_commands.py", "timeline"),
    ("pyrite/cli/collection_commands.py", "list_collections"),
    ("pyrite/cli/collection_commands.py", "query_entries"),
    ("pyrite/cli/entry_commands.py", "delete_entry"),
    ("pyrite/cli/entry_commands.py", "get_entry"),
    ("pyrite/cli/extension_commands.py", "extension_init"),
    ("pyrite/cli/extension_commands.py", "extension_install"),
    ("pyrite/cli/extension_commands.py", "extension_list"),
    ("pyrite/cli/extension_commands.py", "extension_uninstall"),
    ("pyrite/cli/index_commands.py", "index_health"),
    ("pyrite/cli/index_commands.py", "index_stats"),
    ("pyrite/cli/init_command.py", "init_kb"),
    ("pyrite/cli/kb_commands.py", "kb_discover"),
    ("pyrite/cli/kb_commands.py", "kb_health"),
    ("pyrite/cli/kb_commands.py", "kb_list"),
    ("pyrite/cli/kb_commands.py", "kb_reindex"),
    ("pyrite/cli/kb_commands.py", "kb_validate"),
    ("pyrite/cli/kb_commands.py", "schema_add_type"),
    ("pyrite/cli/kb_commands.py", "schema_remove_type"),
    ("pyrite/cli/kb_commands.py", "schema_set"),
    ("pyrite/cli/kb_commands.py", "schema_show"),
    ("pyrite/cli/mcp_setup_command.py", "mcp_setup"),
    ("pyrite/cli/qa_commands.py", "qa_assess"),
    ("pyrite/cli/qa_commands.py", "qa_compact"),
    ("pyrite/cli/qa_commands.py", "qa_stale"),
    ("pyrite/cli/qa_commands.py", "qa_status"),
    ("pyrite/cli/qa_commands.py", "qa_validate"),
    ("pyrite/cli/repo_commands.py", "repo_list_extended"),
    ("pyrite/cli/repo_commands.py", "repo_status"),
    ("pyrite/cli/search_commands.py", "search"),
    ("pyrite/read_cli.py", "backlinks_cmd"),
    ("pyrite/read_cli.py", "get_entry"),
    ("pyrite/read_cli.py", "list_kbs"),
    ("pyrite/read_cli.py", "tags_cmd"),
    ("pyrite/read_cli.py", "timeline"),
}

#: Every REST endpoint capable of emitting CSV (negotiate_response + export).
REST_CSV_EMITTERS = {
    ("pyrite/server/clauses.py", "aggregate_response"): "GET /api/entries?agg",
    ("pyrite/server/endpoints/blocks.py", "get_entry_blocks"): "GET /api/entries/{id}/blocks",
    ("pyrite/server/endpoints/collections.py", "get_collection"): "GET /api/collections/{id}",
    (
        "pyrite/server/endpoints/collections.py",
        "get_collection_entries",
    ): "GET /api/collections/{id}/entries",
    ("pyrite/server/endpoints/collections.py", "list_collections"): "GET /api/collections",
    (
        "pyrite/server/endpoints/collections.py",
        "preview_collection_query",
    ): "POST /api/collections/query-preview",
    ("pyrite/server/endpoints/entries.py", "batch_read_entries"): "POST /api/entries/batch",
    ("pyrite/server/endpoints/entries.py", "export_entries"): "GET /api/entries/export",
    ("pyrite/server/endpoints/entries.py", "get_entry"): "GET /api/entries/{id}",
    ("pyrite/server/endpoints/entries.py", "list_entries"): "GET /api/entries",
    ("pyrite/server/endpoints/kbs.py", "list_kbs"): "GET /api/kbs",
    ("pyrite/server/endpoints/kbs.py", "orient_kb"): "GET /api/kbs/{kb}/orient",
    ("pyrite/server/endpoints/search.py", "search"): "GET /api/search",
    ("pyrite/server/endpoints/tags.py", "get_tag_tree"): "GET /api/tags/tree",
    ("pyrite/server/endpoints/tags.py", "get_tags"): "GET /api/tags",
    ("pyrite/server/endpoints/timeline.py", "get_timeline"): "GET /api/timeline",
}


def _csv_rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


def _assert_no_formula_cells(text: str) -> None:
    for row in _csv_rows(text):
        for cell in row:
            assert not cell.startswith(ALL_PREFIXES), f"unguarded cell: {cell!r}"


def _assert_safe_copy(raw: str, safe: str) -> None:
    """Only the first character of a triggering cell can change the output."""
    assert _csv_rows(safe) == [
        ["'" + cell if cell.startswith(ALL_PREFIXES) else cell for cell in row]
        for row in _csv_rows(raw)
    ]
    _assert_no_formula_cells(safe)


def _own_nodes(fn: ast.AST):
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _is_cli_csv_emitter(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    args = fn.args
    positional = args.posonlyargs + args.args
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    pairs = [
        *zip(positional, defaults, strict=True),
        *zip(args.kwonlyargs, args.kw_defaults, strict=True),
    ]
    for _arg, default in pairs:
        if not isinstance(default, ast.Call):
            continue
        callee = default.func
        callee_name = callee.id if isinstance(callee, ast.Name) else getattr(callee, "attr", None)
        if callee_name != "Option":
            continue
        if not any(isinstance(a, ast.Constant) and a.value == "--format" for a in default.args):
            continue
        for kw in default.keywords:
            if (
                kw.arg == "help"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
                and "csv" in kw.value.value.replace(",", " ").split()
            ):
                return True
            if kw.arg != "callback":
                continue
            cb = kw.value
            cb_name = cb.id if isinstance(cb, ast.Name) else getattr(cb, "attr", None)
            if cb_name == "validate_output_format":
                return True
            if (
                isinstance(cb, ast.Call)
                and (
                    (isinstance(cb.func, ast.Name) and cb.func.id == "output_format_choice")
                    or (
                        isinstance(cb.func, ast.Attribute)
                        and cb.func.attr == "output_format_choice"
                    )
                )
                and any(
                    isinstance(a, ast.Constant)
                    and isinstance(a.value, str)
                    and a.value in ("csv", "csv-safe")
                    for a in cb.args
                )
            ):
                return True
    return False


def _scan_cli_csv_emitters() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    paths = [*(ROOT / "pyrite").rglob("*.py"), *ROOT.glob("extensions/*/src/**/*.py")]
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_cli_csv_emitter(fn):
                found.add((path.relative_to(ROOT).as_posix(), fn.name))
    return found


def _scan_rest_csv_emitters() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    paths = [*(ROOT / "pyrite" / "server").rglob("*.py"), *ROOT.glob("extensions/*/src/**/*.py")]
    for path in paths:
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if rel == "pyrite/server/api.py" and fn.name == "negotiate_response":
                continue
            for node in _own_nodes(fn):
                if isinstance(node, ast.Call):
                    callee = node.func
                    name = (
                        callee.id if isinstance(callee, ast.Name) else getattr(callee, "attr", None)
                    )
                    if name in ("negotiate_response", "get_format_registry", "format_response"):
                        found.add((rel, fn.name))
                        break
    return found


def _scan_csv_writer_sites() -> set[str]:
    found: set[str] = set()
    paths = [*(ROOT / "pyrite").rglob("*.py"), *ROOT.glob("extensions/*/src/**/*.py")]
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("writer", "DictWriter")
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "csv"
            ):
                found.add(path.relative_to(ROOT).as_posix())
    return found


# ------------------------------------------------------------------ invariants


@pytest.mark.control(
    reason="csv.writer calls already live only in csv_fmt.py on dev; pins the single guard point"
)
def test_csv_writers_live_in_csv_fmt_only():
    assert _scan_csv_writer_sites() == {"pyrite/formats/csv_fmt.py"}


@pytest.mark.control(
    reason="every listed CLI emitter already exists on dev; guards against unlisted CSV emitters"
)
def test_cli_csv_emitter_inventory_matches_source():
    found = _scan_cli_csv_emitters()
    assert found == CLI_CSV_EMITTERS, (
        f"CLI CSV emitters drifted. new: {sorted(found - CLI_CSV_EMITTERS)}, "
        f"gone: {sorted(CLI_CSV_EMITTERS - found)}"
    )


@pytest.mark.control(
    reason="every listed REST emitter already exists on dev; guards against unlisted CSV emitters"
)
def test_rest_csv_emitter_inventory_matches_source():
    found = _scan_rest_csv_emitters()
    expected = set(REST_CSV_EMITTERS)
    assert found == expected, (
        f"REST CSV emitters drifted. new: {sorted(found - expected)}, "
        f"gone: {sorted(expected - found)}"
    )


@pytest.mark.control(
    reason="consistency check that every listed REST CSV emitter has an active test case"
)
def test_every_rest_csv_emitter_has_a_case():
    assert set(REST_CSV_EMITTERS.values()) == set(ALL_REST_CASES)
    assert set(ALL_REST_CASES) == set(REST_FORMULA_ROUTES) | set(REST_SAFE_PAYLOAD_ROUTES)


# ----------------------------------------------------- serializer and registry


@pytest.mark.parametrize("prefix", ALL_PREFIXES)
def test_format_response_csv_safe_prefixes_every_writer_branch(prefix):
    danger = f"{prefix}1+1"
    expected_safe = f"'{danger}"
    cases = [
        (
            {"results": [{"id": "a", "kb_name": "kb", "title": danger, "snippet": danger}]},
            {},
        ),
        (
            {"entries": [{"id": "a", "kb_name": "kb", "entry_type": "note", "title": danger}]},
            {},
        ),
        (
            {"events": [{"id": "a", "date": "2026-01-01", "title": danger, "kb_name": "kb"}]},
            {},
        ),
        ({"tags": [{"name": danger, "count": 3}]}, {}),
        ({"kbs": [{"name": danger, "type": "generic", "path": "/kb", "entries": 1}]}, {}),
        (
            {"id": "a", "kb_name": "kb", "title": danger, "body": danger},
            {"fields": ["title", "body"], "single_entry": True},
        ),
        (
            {"id": "a", "kb_name": "kb", "title": danger, "tags": []},
            {"single_entry": True},
        ),
        ({"note": danger, "ok": "plain"}, {}),
    ]

    for payload, kwargs in cases:
        raw, raw_media = format_response(payload, "csv", **kwargs)
        safe, safe_media = format_response(payload, "csv-safe", **kwargs)
        assert raw_media == safe_media == "text/csv"
        raw_cells = [cell for row in _csv_rows(raw) for cell in row]
        safe_cells = [cell for row in _csv_rows(safe) for cell in row]
        assert danger in raw_cells
        assert expected_safe in safe_cells
        _assert_safe_copy(raw, safe)

    # Non-dict fallback also obeys the invariant.
    raw_scalar, _ = format_response(danger, "csv")
    safe_scalar, _ = format_response(danger, "csv-safe")
    assert raw_scalar == danger
    assert _csv_rows(safe_scalar) == [[expected_safe]]
    assert safe_scalar == (f'"{expected_safe}"' if prefix == "\r" else expected_safe)


def test_csv_safe_keeps_a_scalar_with_delimiters_in_one_cell():
    scalar = 'first,=second\n"third"'
    assert format_response(scalar, "csv")[0] == scalar
    assert _csv_rows(format_response(scalar, "csv-safe")[0]) == [[scalar]]


@pytest.mark.parametrize("prefix", ALL_PREFIXES)
def test_csv_safe_prefixes_formula_header_cells(prefix):
    bad_col = f"{prefix}hdr"
    payload = {"id": "a", "kb_name": "kb", bad_col: "safe"}

    raw_proj, _ = format_response(payload, "csv", fields=[bad_col], single_entry=True)
    safe_proj, _ = format_response(payload, "csv-safe", fields=[bad_col], single_entry=True)
    assert _csv_rows(raw_proj)[0] == ["id", "kb_name", bad_col]
    assert _csv_rows(safe_proj)[0] == ["id", "kb_name", f"'{bad_col}"]

    raw_fb, _ = format_response({bad_col: "safe"}, "csv")
    safe_fb, _ = format_response({bad_col: "safe"}, "csv-safe")
    assert _csv_rows(raw_fb)[0] == [bad_col]
    assert _csv_rows(safe_fb)[0] == [f"'{bad_col}"]


@pytest.mark.parametrize("value", ["-2", "+1", -2, -0.5])
def test_csv_safe_prefixes_signed_numbers_and_raw_leaves_them_alone(value):
    payload = {"results": [{"id": "a", "kb_name": "kb", "rank": value}]}
    raw, _ = format_response(payload, "csv", fields=["rank"])
    safe, _ = format_response(payload, "csv-safe", fields=["rank"])
    assert _csv_rows(raw)[1][2] == str(value)
    assert _csv_rows(safe)[1][2] == f"'{value}"


def test_csv_safe_leaves_non_trigger_regimes_byte_identical():
    cases = [
        ({"results": []}, {}),
        ({"entries": []}, {}),
        ({"events": []}, {}),
        ({"tags": []}, {}),
        ({"kbs": []}, {}),
        ({"results": []}, {"fields": ["status", "title"]}),
        (
            {
                "id": "a",
                "kb_name": "kb",
                "title": "a=b plain",
                "tags": ["=1+1", "@x"],
                "metadata": {"formula": "=SUM(1,2)"},
                "summary": None,
                "empty": "",
                "quoted": "'=already",
                "importance": 5,
            },
            {
                "fields": [
                    "title",
                    "tags",
                    "metadata",
                    "summary",
                    "empty",
                    "quoted",
                    "importance",
                ],
                "single_entry": True,
            },
        ),
    ]
    for payload, kwargs in cases:
        raw, _ = format_response(payload, "csv", **kwargs)
        safe, _ = format_response(payload, "csv-safe", **kwargs)
        assert safe == raw


def test_csv_safe_preserves_rfc4180_quoting_for_tricky_formulas():
    tricky = '=HYPERLINK("https://example.com","click, here")\nsecond line'
    payload = {"id": "a", "kb_name": "kb", "body": tricky}
    safe, _ = format_response(payload, "csv-safe", fields=["body"], single_entry=True)
    rows = _csv_rows(safe)
    assert rows == [["id", "kb_name", "body"], ["a", "kb", f"'{tricky}"]]


@pytest.mark.control(
    reason="raw csv already returns unprefixed cells on dev; pins byte compatibility"
)
def test_raw_csv_keeps_cells_unchanged():
    content, media = format_response(
        {"results": [{"id": "a", "title": "=1+1", "snippet": "@x"}]},
        "csv",
    )
    assert media == "text/csv"
    assert content == "id,kb_name,entry_type,title,date,importance,snippet\r\na,,,=1+1,,,@x\r\n"
    assert _csv_rows(content) == [
        ["id", "kb_name", "entry_type", "title", "date", "importance", "snippet"],
        ["a", "", "", "=1+1", "", "", "@x"],
    ]


@pytest.mark.control(
    reason="Accept: text/csv already negotiates to raw csv on dev; csv-safe stays opt-in"
)
def test_negotiate_format_never_auto_selects_csv_safe():
    assert negotiate_format("text/csv") == "csv"
    assert negotiate_format("text/*") == "markdown"
    spec = get_format_registry().get_by_media_type("text/csv")
    assert spec is not None and spec.name == "csv"


def test_emit_writes_csv_safe_without_escaping_crlf(capsys):
    from pyrite.cli.output import emit

    text = "id,title\r\na,'=1+1\r\n"
    emit(text, "csv-safe", nl=False)
    assert capsys.readouterr().out == text


def test_format_output_notes_entry_warnings_for_csv_safe(capsys):
    from pyrite.cli.output import format_output
    from pyrite.services.read_shaping import ENTRY_WARNINGS_KEY

    out = format_output(
        {"id": "a", "kb_name": "kb", "title": "=1+1", ENTRY_WARNINGS_KEY: ["frontmatter note"]},
        "csv-safe",
        single_entry=True,
    )
    assert out is not None and "'=1+1" in out
    assert "warning: a: frontmatter note" in capsys.readouterr().err


# --------------------------------------------------------------- CLI surfaces


@pytest.fixture(scope="module")
def csv_options():
    """The golden omits callbacks and help. Read the registered options once,
    without running commands that write files or contact external services.
    """
    from tests.characterization.cli_calls import live_commands

    options = {}
    for _, _, cmd in live_commands().values():
        func = inspect.unwrap(cmd.callback)
        if not inspect.isfunction(func):
            continue
        source = inspect.getsourcefile(func)
        if not source or not Path(source).resolve().is_relative_to(ROOT):
            continue
        key = (Path(source).resolve().relative_to(ROOT).as_posix(), func.__name__)
        if key in CLI_CSV_EMITTERS:
            option = next(p for p in cmd.params if "--format" in getattr(p, "opts", ()))
            options.setdefault(key, []).append(option)
    return options


@pytest.mark.parametrize("emitter", sorted(CLI_CSV_EMITTERS))
@pytest.mark.parametrize("prefix", TICKET_PREFIXES)
def test_cli_csv_options_select_raw_and_safe_serializers(csv_options, emitter, prefix):
    from pyrite.cli.output import format_output

    assert emitter in csv_options
    for option in csv_options[emitter]:
        assert "csv-safe" in option.help
        validate = inspect.unwrap(option.callback)
        payload = {"title": f"{prefix}1+1"}
        assert format_output(payload, validate("csv")) == f"title\r\n{prefix}1+1\r\n"
        assert format_output(payload, validate("csv-safe")) == f"title\r\n'{prefix}1+1\r\n"


def _seed_projection(config, db, prefix: str) -> None:
    # A note carries free-form status. Event status is an enum and the index
    # normalizes unknown values, while a single read preserves the file value.
    seed_entry_world(config, db, title=f"{prefix}1+1", body="needle", status=f"{prefix}status")


def _formula_entry(
    entry_id: str,
    prefix: str,
    *,
    tag: str | None = None,
    date: str = "2026-01-15",
    link_to: str | None = None,
) -> str:
    title = f"{prefix}1+1"
    tags = [tag or f"{prefix}tag"]
    lines = [
        "---",
        f"id: {entry_id}",
        f"title: {json.dumps(title)}",
        "type: event",
        f"date: {json.dumps(date)}",
        "status: confirmed",
        f"tags: {json.dumps(tags)}",
    ]
    if link_to:
        lines.extend(["links:", f"  - target: {link_to}", "    relation: related_to"])
    lines.extend(["---", "", f"## {prefix}heading", "", f"{prefix}body needle", ""])
    return "\n".join(lines)


CLI_ACCEPTOR_CASES = {
    "search": lambda eid: ["search", "needle"],
    "recent": lambda eid: ["recent"],
    "list-entries": lambda eid: ["list-entries"],
    "batch-read": lambda eid: ["batch-read", f"kb:{eid}"],
    "get": lambda eid: ["get", eid, "-k", "kb"],
}


@pytest.mark.parametrize("prefix", TICKET_PREFIXES)
@pytest.mark.parametrize("command", CLI_ACCEPTOR_CASES)
def test_cli_acceptors_prefix_formula_cells_only_with_csv_safe(
    cli_world, tmp_path, command, prefix
):
    world = cli_world(kbs=[KBConfig(name="kb", path=tmp_path / "kb", kb_type="generic")])
    _seed_projection(world.config, world.db, prefix)
    base_args = [*CLI_ACCEPTOR_CASES[command]("entry-1"), "--fields", "title,status"]

    raw = world.cli(*base_args, "--format", "csv")
    safe = world.cli(*base_args, "--format", "csv-safe")
    assert raw.exit_code == 0, raw.exception or raw.output
    assert safe.exit_code == 0, safe.exception or safe.output

    # Only get suppresses echo's extra newline after the CSV terminator (#1234).
    trailer = [] if command == "get" else [[]]
    assert _csv_rows(raw.stdout) == [
        ["id", "kb_name", "title", "status"],
        ["entry-1", "kb", f"{prefix}1+1", f"{prefix}status"],
        *trailer,
    ]
    assert _csv_rows(safe.stdout) == [
        ["id", "kb_name", "title", "status"],
        ["entry-1", "kb", f"'{prefix}1+1", f"'{prefix}status"],
        *trailer,
    ]
    _assert_no_formula_cells(safe.stdout)


@pytest.mark.parametrize("prefix", TICKET_PREFIXES)
def test_cli_unprojected_and_read_cli_csv_safe_paths(cli_world, tmp_path, prefix):
    from pyrite import read_cli

    world = cli_world(kbs=[KBConfig(name="kb", path=tmp_path / "kb", kb_type="generic")])
    world.add_entry("kb", _formula_entry("target", prefix))
    world.add_entry("kb", _formula_entry("linker", "+", link_to="target", date="2026-01-16"))

    # Unprojected `search` takes the lean-column branch in search_commands.py,
    # including negative FTS5 rank scores.
    search_raw = world.cli("search", "needle", "--format", "csv")
    search_safe = world.cli("search", "needle", "--format", "csv-safe")
    assert search_raw.exit_code == 0 and search_safe.exit_code == 0
    assert _csv_rows(search_raw.stdout)[0] == _csv_rows(search_safe.stdout)[0]
    _assert_safe_copy(search_raw.stdout, search_safe.stdout)
    assert any(f"'{prefix}1+1" in row for row in _csv_rows(search_safe.stdout)[1:])

    # Unprojected `get` takes single_entry=True and emits a single trailing newline.
    get_raw = world.cli("get", "target", "-k", "kb", "--format", "csv")
    get_safe = world.cli("get", "target", "-k", "kb", "--format", "csv-safe")
    assert get_raw.exit_code == 0, get_raw.output
    assert get_safe.exit_code == 0, get_safe.output
    assert not get_safe.stdout.endswith("\n\n")
    get_rows = _csv_rows(get_safe.stdout)
    assert len(get_rows) == 2
    assert get_rows[1][get_rows[0].index("title")] == f"'{prefix}1+1"
    _assert_safe_copy(get_raw.stdout, get_safe.stdout)

    # The read-only timeline spans KBs. Only the main command accepts -k.
    for args, app_override, expected in [
        (["tags", "-k", "kb"], None, f"{prefix}tag"),
        (["timeline", "-k", "kb"], None, f"{prefix}1+1"),
        (["backlinks", "target", "-k", "kb"], None, "+1+1"),
        (["collections", "query", "type:event", "-k", "kb"], None, f"{prefix}1+1"),
        (["get", "target", "-k", "kb"], read_cli.app, f"{prefix}1+1"),
        (["search", "needle"], read_cli.app, f"{prefix}1+1"),
        (["tags", "-k", "kb"], read_cli.app, f"{prefix}tag"),
        (["timeline"], read_cli.app, f"{prefix}1+1"),
        (["backlinks", "target", "-k", "kb"], read_cli.app, "+1+1"),
    ]:
        raw = world.cli(*args, "--format", "csv", app=app_override)
        safe = world.cli(*args, "--format", "csv-safe", app=app_override)
        assert raw.exit_code == 0, f"{args}: {raw.output}"
        assert safe.exit_code == 0, f"{args}: {safe.output}"
        assert any(expected in row for row in _csv_rows(raw.stdout)[1:]), (args, raw.stdout)
        _assert_safe_copy(raw.stdout, safe.stdout)


def test_cli_kb_lists_keep_plain_csv(cli_world, tmp_path):
    from pyrite import read_cli

    world = cli_world(kbs=[KBConfig(name="kb", path=tmp_path / "kb", kb_type="generic")])
    for app in (None, read_cli.app):
        raw = world.cli("list", "--format", "csv", app=app)
        safe = world.cli("list", "--format", "csv-safe", app=app)
        assert raw.exit_code == safe.exit_code == 0
        assert _csv_rows(raw.stdout)[1][0] == "kb"
        assert safe.stdout == raw.stdout


def test_cli_search_batch_refuses_csv_safe(cli_world, tmp_path):
    world = cli_world(kbs=[KBConfig(name="kb", path=tmp_path / "kb", kb_type="generic")])
    batch_file = tmp_path / "batch.json"
    batch_file.write_text('[{"query": "needle"}]', encoding="utf-8")
    batch_res = world.cli("search", "--batch", str(batch_file), "--format", "csv-safe")
    assert batch_res.exit_code == 2
    assert "not csv-safe" in batch_res.output


@pytest.mark.control(
    reason="shared --format already refuses non-SHARED_FORMATS on dev; pins csv-safe refusal"
)
def test_cli_shared_format_option_refuses_csv_safe(cli_world, tmp_path):
    world = cli_world(kbs=[KBConfig(name="kb", path=tmp_path / "kb", kb_type="generic")])
    task_res = world.cli("task", "list", "-k", "kb", "--format", "csv-safe")
    assert task_res.exit_code == 2
    assert "unknown format 'csv-safe'" in task_res.output


# -------------------------------------------------------------- REST surfaces


def _seed_rest_kb(config, db, prefix: str = "=") -> None:
    from pyrite.storage.index import IndexManager

    kb_path = config.get_kb("kb").path
    kb_path.mkdir(parents=True, exist_ok=True)
    (kb_path / "entry-1.md").write_text(_formula_entry("entry-1", prefix), encoding="utf-8")
    (kb_path / "coll-1.md").write_text(
        "---\n"
        "id: coll-1\n"
        'title: "=collection"\n'
        "type: collection\n"
        "source_type: query\n"
        'query: "type:event"\n'
        "---\n",
        encoding="utf-8",
    )
    IndexManager(db, config).index_kb("kb")


REST_ACCEPTOR_CASES = {
    "GET /api/search": (
        "get",
        "/api/search",
        {"params": {"q": "needle", "fields": "title,status"}},
    ),
    "GET /api/entries/{id}": (
        "get",
        "/api/entries/entry-1",
        {"params": {"fields": "title,status", "kb": "kb"}},
    ),
    "POST /api/entries/batch": (
        "post",
        "/api/entries/batch",
        {
            "json": {
                "entries": [{"entry_id": "entry-1", "kb_name": "kb"}],
                "fields": ["title", "status"],
            }
        },
    ),
}


@pytest.mark.parametrize("prefix", TICKET_PREFIXES)
@pytest.mark.parametrize("acceptor", REST_ACCEPTOR_CASES)
def test_rest_acceptors_prefix_formula_cells_only_with_csv_safe(make_client, acceptor, prefix):
    client, config, db = make_client(kb_name="kb")
    _seed_projection(config, db, prefix)
    method, url, kwargs = REST_ACCEPTOR_CASES[acceptor]
    params = dict(kwargs.get("params", {}))
    req_kwargs = {k: v for k, v in kwargs.items() if k != "params"}

    csv_headers = {"Accept": "text/csv"}
    raw = getattr(client, method)(url, params=params, headers=csv_headers, **req_kwargs)
    safe = getattr(client, method)(
        url,
        params={**params, "csv_safe": "true"},
        headers=csv_headers,
        **req_kwargs,
    )
    assert raw.status_code == 200, raw.text
    assert safe.status_code == 200, safe.text
    assert raw.headers["content-type"].startswith("text/csv")
    assert safe.headers["content-type"].startswith("text/csv")

    assert _csv_rows(raw.text) == [
        ["id", "kb_name", "title", "status"],
        ["entry-1", "kb", f"{prefix}1+1", f"{prefix}status"],
    ]
    assert _csv_rows(safe.text) == [
        ["id", "kb_name", "title", "status"],
        ["entry-1", "kb", f"'{prefix}1+1", f"'{prefix}status"],
    ]
    _assert_no_formula_cells(safe.text)


@pytest.mark.parametrize("prefix", TICKET_PREFIXES)
def test_rest_entries_export_supports_csv_safe_format_and_query_flag(make_client, prefix):
    client, config, db = make_client(kb_name="kb")
    _seed_rest_kb(config, db, prefix=prefix)

    raw = client.get("/api/entries/export", params={"kb": "kb", "format": "csv"})
    by_format = client.get("/api/entries/export", params={"kb": "kb", "format": "csv-safe"})
    by_flag = client.get(
        "/api/entries/export",
        params={"kb": "kb", "format": "csv", "csv_safe": "true"},
    )
    assert raw.status_code == by_format.status_code == by_flag.status_code == 200
    assert by_format.headers["content-type"].startswith("text/csv")
    assert 'filename="kb-export.csv"' in by_format.headers["content-disposition"]
    assert by_format.text == by_flag.text

    raw_rows = _csv_rows(raw.text)
    safe_rows = _csv_rows(by_format.text)
    title_idx = raw_rows[0].index("title")
    assert any(row[title_idx] == f"{prefix}1+1" for row in raw_rows[1:])
    assert any(row[title_idx] == f"'{prefix}1+1" for row in safe_rows[1:])
    _assert_no_formula_cells(by_format.text)


#: Every REST route in REST_CSV_EMITTERS mapped to (method, url, kwargs, expect_prefix).
ALL_REST_CASES = {
    "GET /api/entries/{id}/blocks": (
        "get",
        "/api/entries/entry-1/blocks",
        {"params": {"kb": "kb"}},
        False,
    ),
    "GET /api/collections": ("get", "/api/collections", {"params": {"kb": "kb"}}, False),
    "GET /api/collections/{id}": (
        "get",
        "/api/collections/coll-1",
        {"params": {"kb": "kb"}},
        False,
    ),
    "GET /api/collections/{id}/entries": (
        "get",
        "/api/collections/coll-1/entries",
        {"params": {"kb": "kb"}},
        True,
    ),
    "POST /api/collections/query-preview": (
        "post",
        "/api/collections/query-preview",
        {"json": {"query": "type:event", "kb": "kb"}},
        True,
    ),
    "POST /api/entries/batch": (
        "post",
        "/api/entries/batch",
        {"json": {"entries": [{"entry_id": "entry-1", "kb_name": "kb"}]}},
        True,
    ),
    "GET /api/entries/export": (
        "get",
        "/api/entries/export",
        {"params": {"kb": "kb", "format": "csv"}},
        True,
    ),
    "GET /api/entries/{id}": ("get", "/api/entries/entry-1", {"params": {"kb": "kb"}}, True),
    "GET /api/entries": ("get", "/api/entries", {"params": {"kb": "kb"}}, True),
    "GET /api/entries?agg": (
        "get",
        "/api/entries",
        {"params": {"kb": "kb", "agg": "count(*) by title"}},
        True,
    ),
    "GET /api/kbs": ("get", "/api/kbs", {}, False),
    "GET /api/kbs/{kb}/orient": ("get", "/api/kbs/kb/orient", {}, False),
    "GET /api/search": ("get", "/api/search", {"params": {"q": "needle"}}, True),
    "GET /api/tags/tree": ("get", "/api/tags/tree", {"params": {"kb": "kb"}}, False),
    "GET /api/tags": ("get", "/api/tags", {"params": {"kb": "kb"}}, True),
    "GET /api/timeline": ("get", "/api/timeline", {"params": {"kb": "kb"}}, True),
}


REST_FORMULA_ROUTES = tuple(sorted(r for r, s in ALL_REST_CASES.items() if s[3]))
REST_SAFE_PAYLOAD_ROUTES = tuple(sorted(r for r, s in ALL_REST_CASES.items() if not s[3]))


def _call_rest_csv(make_client, route: str, prefix: str):
    client, config, db = make_client(kb_name="kb")
    _seed_rest_kb(config, db, prefix=prefix)
    method, url, kwargs, _expect_prefix = ALL_REST_CASES[route]
    params = dict(kwargs.get("params", {}))
    req_kwargs = {k: v for k, v in kwargs.items() if k != "params"}
    request = getattr(client, method)
    headers = {"Accept": "text/csv"}
    raw = request(url, params=params, headers=headers, **req_kwargs)
    safe = request(url, params={**params, "csv_safe": "true"}, headers=headers, **req_kwargs)
    for response in (raw, safe):
        assert response.status_code == 200, f"{route}: {response.text}"
        assert response.headers["content-type"].startswith("text/csv")
    _assert_safe_copy(raw.text, safe.text)
    return raw, safe


@pytest.mark.parametrize("prefix", TICKET_PREFIXES)
@pytest.mark.parametrize("route", REST_FORMULA_ROUTES)
def test_rest_csv_emitters_prefix_formula_cells(make_client, route, prefix):
    raw, safe = _call_rest_csv(make_client, route, prefix)
    assert any(cell.startswith(prefix) for row in _csv_rows(raw.text) for cell in row)
    assert any(cell.startswith(f"'{prefix}") for row in _csv_rows(safe.text) for cell in row), (
        f"{route}: expected prefixed cell in {safe.text!r}"
    )


@pytest.mark.control(
    reason="payloads emit safe identifiers or JSON arrays; pins 200 text/csv and no formula cells"
)
@pytest.mark.parametrize("prefix", TICKET_PREFIXES)
@pytest.mark.parametrize("route", REST_SAFE_PAYLOAD_ROUTES)
def test_rest_csv_emitters_with_safe_payloads_succeed(make_client, route, prefix):
    raw, safe = _call_rest_csv(make_client, route, prefix)
    assert safe.content == raw.content


def test_rest_csv_safe_false_is_byte_identical_and_invalid_value_is_refused(make_client):
    client, config, db = make_client(kb_name="kb")
    _seed_rest_kb(config, db, prefix="=")

    omitted = client.get("/api/search", params={"q": "needle"}, headers={"Accept": "text/csv"})
    explicit_false = client.get(
        "/api/search",
        params={"q": "needle", "csv_safe": "false"},
        headers={"Accept": "text/csv"},
    )
    assert omitted.status_code == explicit_false.status_code == 200
    assert explicit_false.text == omitted.text

    bad_neg = client.get(
        "/api/search",
        params={"q": "needle", "csv_safe": "bogus"},
        headers={"Accept": "text/csv"},
    )
    assert bad_neg.status_code == 400
    detail = bad_neg.json()["detail"]
    assert detail["code"] == "VALIDATION_FAILED"
    assert detail["retryable"] is False
    assert "csv_safe" in detail["message"]

    bad_export = client.get(
        "/api/entries/export",
        params={"kb": "kb", "format": "csv", "csv_safe": "bogus"},
    )
    assert bad_export.status_code == 422

    # Non-CSV Accept ignores csv_safe and keeps JSON.
    as_json = client.get(
        "/api/search",
        params={"q": "needle", "csv_safe": "true"},
        headers={"Accept": "application/json"},
    )
    assert as_json.status_code == 200
    assert "application/json" in as_json.headers["content-type"]


@pytest.mark.control(
    reason="minimal ASGI scopes without query_string already work on dev; pins no KeyError"
)
def test_negotiate_response_handles_minimal_asgi_scope_without_query_string():
    request = Request({"type": "http", "headers": [(b"accept", b"text/csv")]})
    resp = negotiate_response(request, {"results": [{"id": "a", "title": "=1+1"}]})
    assert resp is not None
    assert resp.media_type == "text/csv"
    assert "=1+1" in resp.body.decode("utf-8")
    assert "'=1+1" not in resp.body.decode("utf-8")
