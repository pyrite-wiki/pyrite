"""Unreadable and unparseable entry files answer ``ENTRY_UNREADABLE``, never ``NOT_FOUND`` (#777).

Maintainer decisions (2026-10-14, 2026-10-23) and 2026-11-16 / 2026-12-11 grooms:

- Public code: ``ENTRY_UNREADABLE``, HTTP 422 across CLI, ``pyrite-read``, REST,
  and MCP for broken YAML, non-UTF-8 bytes, unreadable permissions, duplicate
  keys, non-mapping roots, and unparseable ``__collection.yaml``.
- Duplicate key and non-mapping root refusals (#1035) move from
  ``VALIDATION_FAILED`` to ``ENTRY_UNREADABLE``.
- ADR-0052 N3: the KB-relative path and Pyrite-formatted ``line N, column M``
  go to every caller; parser detail goes to the local process (CLI, stdio MCP)
  and is replaced by ``the server log has the details`` over REST / HTTP MCP.
  Never expose an absolute server path.
- 2026-11-10 ``find_file`` decision: a symlink outside the KB root (or a second
  hard link) matches no id and stays ``NOT_FOUND``.
- Matching rule: an explicit raw ``id:`` line inside the frontmatter fence
  decides identity over the filename; a file without a readable ``id:`` line
  matches by filename stem (or ``collection-<folder>``); a readable holder
  always wins over an unreadable candidate; multiple unreadable candidates are
  all listed.
- ``create`` colliding with an unreadable file still returns ``ENTRY_EXISTS``
  and notes in one line that the file exists but cannot be read.
- No ``Skipping unreadable file during id lookup`` warning on stderr.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from pathlib import Path
import pytest
from typer.testing import CliRunner

from pyrite.config import AuthConfig, KBConfig
from pyrite.exceptions import OUTSIDE_TEXT_WITHHELD
from pyrite.read_cli import app as read_cli_app
from pyrite.storage.index import IndexManager
from tests.auth_seed import SESSION_COOKIE, seed_user, sign_in

BAD_ONE_TEXT = (
    "---\nid: bad-one\ntitle: Bad One\ntype: note\ntranslation: NRSVue (Greek: SBLGNT)\n---\nbody\n"
)

GOOD_TEXT = "---\nid: good-one\ntitle: Good One\ntype: note\n---\n\nGood body.\n"

DUP_KEY_TEXT = "---\nid: dup-one\ntitle: One\ntitle: Two\ntype: note\n---\nbody\n"

NON_MAPPING_TEXT = "---\n- a\n- b\n---\nbody\n"

BAD_BYTES = b"---\nid: bytes-one\ntitle: Bytes One\ntype: note\n---\nbody \xff\xfe end\n"

MISMATCHED_ID_TEXT = (
    "---\n"
    "id: real-id\n"
    "title: Mismatched\n"
    "type: note\n"
    "translation: NRSVue (Greek: SBLGNT)\n"
    "---\n"
    "body\n"
)

BAD_COLLECTION_YAML = "title: [unclosed\ndescription: broken\n"

BAD_ALIAS_TEXT = "---\nid: alias-one\ntitle: *missing\ntype: note\n---\nbody\n"


@pytest.fixture
def make_world(tmp_path: Path):
    from tests._world import build_world

    stack = contextlib.ExitStack()
    count = {"n": 0}
    chmod_restore: list[Path] = []

    def make(
        kbs_files: dict[str, dict[str, str | bytes]],
        *,
        private_kbs: set[str] = frozenset(),
        auth_enabled: bool = False,
        chmod_zero: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
        symlinks_out: dict[tuple[str, str], str] | None = None,
    ):
        count["n"] += 1
        kb_configs = []
        kb_dirs: dict[str, Path] = {}
        for kb_name, files in kbs_files.items():
            kb_dir = tmp_path / f"kb_{count['n']}_{kb_name}"
            kb_dir.mkdir(parents=True, exist_ok=True)
            kb_dirs[kb_name] = kb_dir
            for rel, content in files.items():
                target = kb_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(content, bytes):
                    target.write_bytes(content)
                else:
                    target.write_text(content, encoding="utf-8")
            kb_configs.append(
                KBConfig(
                    name=kb_name,
                    path=kb_dir,
                    kb_type="generic",
                    default_role="none" if kb_name in private_kbs else None,
                )
            )
        for (kb_name, rel), outside_text in (symlinks_out or {}).items():
            outside_file = tmp_path / f"outside_{count['n']}_{Path(rel).name}"
            outside_file.write_text(outside_text, encoding="utf-8")
            link = kb_dirs[kb_name] / rel
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(outside_file)
        for kb_name, rel in chmod_zero:
            p = kb_dirs[kb_name] / rel
            os.chmod(p, 0o000)
            chmod_restore.append(p)

        kwargs = (
            {"settings": {"auth": AuthConfig(enabled=True, allow_registration=True)}}
            if auth_enabled
            else {}
        )
        w = build_world(tmp_path / f"w{count['n']}", kbs=kb_configs, **kwargs)
        stack.callback(w.close)
        stack.enter_context(w.pointed())
        return w

    try:
        with stack:
            yield make
    finally:
        for p in chmod_restore:
            try:
                os.chmod(p, 0o644)
            except OSError:
                pass


def _parse_json_stdout(output: str) -> dict:
    start = output.find("{")
    assert start >= 0, f"expected JSON in output, got: {output!r}"
    return json.loads(output[start:])


def _cli_json(world, *args: str) -> tuple[int, dict, str]:
    result = world.cli(*args, "--format", "json")
    data = _parse_json_stdout(result.stdout or result.output)
    stderr = getattr(result, "stderr", "") or ""
    return result.exit_code, data, stderr


def _read_cli_json(world, *args: str) -> tuple[int, dict]:
    result = CliRunner().invoke(read_cli_app, [*args, "--format", "json"])
    return result.exit_code, _parse_json_stdout(result.output)


def _rest_detail(resp) -> tuple[int, str, str, dict]:
    body = resp.json()
    detail = body.get("detail", body.get("error", body))
    assert isinstance(detail, dict), body
    return resp.status_code, str(detail.get("code", "")), str(detail.get("message", "")), detail


# ---------------------------------------------------------------------------
# 1. Core YAML syntax error (bad-one.md): all CLI, pyrite-read, REST, MCP ops
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cli_args",
    [
        ("get", "bad-one", "-k", "t"),
        ("update", "bad-one", "-k", "t", "-f", "status=x"),
        ("delete", "bad-one", "-k", "t", "--force"),
        ("rename", "bad-one", "new-name", "-k", "t"),
        ("link", "bad-one", "good-one", "-k", "t"),
        ("link", "good-one", "bad-one", "-k", "t"),
        ("backlinks", "bad-one", "-k", "t"),
    ],
    ids=[
        "cli.get",
        "cli.update",
        "cli.delete",
        "cli.rename",
        "cli.link-source",
        "cli.link-target",
        "cli.backlinks",
    ],
)
def test_bad_yaml_answers_entry_unreadable_across_cli_commands(make_world, cli_args, caplog):
    world = make_world({"t": {"notes/bad-one.md": BAD_ONE_TEXT, "notes/good-one.md": GOOD_TEXT}})
    bad_path = world.kb_path("t") / "notes" / "bad-one.md"
    before = bad_path.read_bytes()

    with caplog.at_level(logging.WARNING, logger="pyrite"):
        exit_code, data, stderr = _cli_json(world, *cli_args)

    assert exit_code == 1, data
    assert data["error_code"] == "ENTRY_UNREADABLE", data
    assert "notes/bad-one.md" in data["error"], data
    assert "line 5, column 27" in data["error"], data
    assert "Skipping unreadable file during id lookup" not in stderr
    assert not any(
        "Skipping unreadable file during id lookup" in r.message for r in caplog.records
    ), [r.message for r in caplog.records]
    assert bad_path.read_bytes() == before
    assert "candidates" in data, data
    assert data["candidates"][0]["path"] == "notes/bad-one.md"
    assert data["candidates"][0]["reason"] == "malformed_frontmatter"
    assert data["candidates"][0]["line"] == 5
    assert data["candidates"][0]["column"] == 27


def test_bad_yaml_line_counts_bom_and_blank_lines_before_frontmatter(make_world):
    text = ("\ufeff\n\n" + BAD_ONE_TEXT).encode()
    world = make_world({"t": {"notes/bad-one.md": text}})
    exit_code, data, _ = _cli_json(world, "get", "bad-one", "-k", "t")
    assert exit_code == 1, data
    assert data["candidates"][0]["line"] == 7, data
    assert data["candidates"][0]["column"] == 27, data


def test_bad_yaml_line_agrees_between_candidate_and_error(make_world):
    world = make_world({"t": {"notes/bad-one.md": BAD_ONE_TEXT}})
    _, get_data, _ = _cli_json(world, "get", "bad-one", "-k", "t")
    candidate = get_data["candidates"][0]
    assert candidate["line"] == 5, get_data
    expected = f"line {candidate['line']}, column {candidate['column']}"
    assert expected in get_data["error"]
    # One position only: the parser's block-relative line 4 must not
    # ride along next to the file-coordinate line 5.
    assert "line 4" not in get_data["error"], get_data
    assert "(line: " not in get_data["error"], get_data
    assert get_data["error"].count("column 27") == 1, get_data


def test_bad_yaml_without_position_keeps_no_parser_relative_line(make_world):
    world = make_world({"t": {"notes/alias-one.md": BAD_ALIAS_TEXT}})
    exit_code, data, _ = _cli_json(world, "get", "alias-one", "-k", "t")
    assert exit_code == 1, data
    assert data["error_code"] == "ENTRY_UNREADABLE", data
    assert "notes/alias-one.md" in data["error"], data
    assert "undefined alias" in data["error"], data
    assert "line" not in data["candidates"][0], data
    # The parser stops at block-relative line 2, column 8 (file line 3);
    # with no file coordinate stated, neither form of its position may ride along.
    assert "line 2" not in data["error"], data
    assert "column 8" not in data["error"], data
    assert "(line: " not in data["error"], data


def test_bad_yaml_answers_entry_unreadable_on_pyrite_read(make_world):
    world = make_world({"t": {"notes/bad-one.md": BAD_ONE_TEXT}})

    for args in (("get", "bad-one", "-k", "t"), ("backlinks", "bad-one", "-k", "t")):
        exit_code, data = _read_cli_json(world, *args)
        assert exit_code == 1, (args, data)
        assert data["error_code"] == "ENTRY_UNREADABLE", (args, data)
        assert "notes/bad-one.md" in data["error"], (args, data)
        assert "line 5, column 27" in data["error"], (args, data)


@pytest.mark.parametrize(
    ("method", "kwargs"),
    [
        ("GET", {"params": {"kb": "t"}}),
        ("PUT", {"json": {"kb": "t", "title": "New"}}),
        ("PATCH", {"json": {"kb": "t", "field": "title", "value": "New"}}),
        ("DELETE", {"params": {"kb": "t"}}),
    ],
    ids=["rest.get", "rest.put", "rest.patch", "rest.delete"],
)
def test_bad_yaml_rest_422_withholds_parser_text_and_abs_path(make_world, method, kwargs):
    world = make_world({"t": {"notes/bad-one.md": BAD_ONE_TEXT}})
    resp = world.client.request(method, "/api/entries/bad-one", **kwargs)
    status, code, message, detail = _rest_detail(resp)

    assert status == 422, (status, detail)
    assert code == "ENTRY_UNREADABLE", detail
    assert "notes/bad-one.md" in message, message
    assert "line 5, column 27" in message, message
    # ADR-0052 N3: no parser text and no absolute path over REST.
    assert "mapping values are not allowed" not in message, message
    assert OUTSIDE_TEXT_WITHHELD in message, message
    assert str(world.kb_path("t")) not in message, message
    assert detail.get("candidates", [{}])[0].get("path") == "notes/bad-one.md"


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("kb_get", {"entry_id": "bad-one", "kb_name": "t"}),
        ("kb_read_body", {"entry_id": "bad-one", "kb_name": "t"}),
        ("kb_update", {"entry_id": "bad-one", "kb_name": "t", "title": "New"}),
        ("kb_delete", {"entry_id": "bad-one", "kb_name": "t"}),
        ("kb_link", {"source_id": "bad-one", "source_kb": "t", "target_id": "good-one"}),
        ("kb_link", {"source_id": "good-one", "source_kb": "t", "target_id": "bad-one"}),
    ],
    ids=[
        "mcp.kb_get",
        "mcp.kb_read_body",
        "mcp.kb_update",
        "mcp.kb_delete",
        "mcp.kb_link-source",
        "mcp.kb_link-target",
    ],
)
def test_bad_yaml_mcp_answers_entry_unreadable(make_world, tool, args):
    world = make_world({"t": {"notes/bad-one.md": BAD_ONE_TEXT, "notes/good-one.md": GOOD_TEXT}})
    res = world.mcp()._dispatch_tool(tool, args)

    assert res.get("error_code") == "ENTRY_UNREADABLE", res
    assert "notes/bad-one.md" in res["error"], res
    assert "line 5, column 27" in res["error"], res
    assert str(world.kb_path("t")) not in res["error"], res


# ---------------------------------------------------------------------------
# 2. All shapes: non-UTF-8, mode 000, duplicate key, non-mapping root, collection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("shape", "rel", "content", "entry_id", "expected_reason", "expected_snippet"),
    [
        (
            "non-utf8",
            "notes/bytes-one.md",
            BAD_BYTES,
            "bytes-one",
            "malformed_frontmatter",
            "UTF-8",
        ),
        (
            "duplicate-key",
            "notes/dup-one.md",
            DUP_KEY_TEXT,
            "dup-one",
            "unmodellable_frontmatter",
            "duplicate key",
        ),
        (
            "non-mapping-root",
            "notes/list-root.md",
            NON_MAPPING_TEXT,
            "list-root",
            "unmodellable_frontmatter",
            "not a mapping",
        ),
        (
            "collection-yaml",
            "topics/__collection.yaml",
            BAD_COLLECTION_YAML,
            "collection-topics",
            "malformed_frontmatter",
            "topics/__collection.yaml",
        ),
    ],
)
def test_unreadable_shapes_answer_entry_unreadable_on_get_update_delete_rest_mcp(
    make_world, shape, rel, content, entry_id, expected_reason, expected_snippet, caplog
):
    world = make_world({"t": {rel: content, "notes/good-one.md": GOOD_TEXT}})

    # CLI get, update, delete, rename, link (source + target)
    for cli_args in (
        ("get", entry_id, "-k", "t"),
        ("update", entry_id, "-k", "t", "--title", "X"),
        ("delete", entry_id, "-k", "t", "--force"),
        ("rename", entry_id, "renamed-id", "-k", "t"),
        ("link", entry_id, "good-one", "-k", "t"),
        ("link", "good-one", entry_id, "-k", "t"),
    ):
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="pyrite"):
            exit_code, data, stderr = _cli_json(world, *cli_args)
        assert exit_code == 1, (shape, cli_args, data)
        assert data["error_code"] == "ENTRY_UNREADABLE", (shape, cli_args, data)
        assert rel in data["error"], (shape, cli_args, data)
        assert expected_snippet.lower() in data["error"].lower(), (shape, cli_args, data)
        assert "Skipping unreadable file during id lookup" not in stderr
        assert not any(
            "Skipping unreadable file during id lookup" in r.message for r in caplog.records
        ), (shape, cli_args, [r.message for r in caplog.records])

    # REST GET + PUT -> 422 ENTRY_UNREADABLE without abs path
    for method, kw in (
        ("GET", {"params": {"kb": "t"}}),
        ("PUT", {"json": {"kb": "t", "title": "X"}}),
    ):
        resp = world.client.request(method, f"/api/entries/{entry_id}", **kw)
        status, code, message, detail = _rest_detail(resp)
        assert status == 422, (shape, method, detail)
        assert code == "ENTRY_UNREADABLE", (shape, method, detail)
        assert rel in message, (shape, method, message)
        assert str(world.kb_path("t")) not in message, (shape, method, message)
        assert detail["candidates"][0]["reason"] == expected_reason, (shape, detail)

    # MCP kb_get + kb_update
    for tool, args in (
        ("kb_get", {"entry_id": entry_id, "kb_name": "t"}),
        ("kb_update", {"entry_id": entry_id, "kb_name": "t", "title": "X"}),
    ):
        res = world.mcp()._dispatch_tool(tool, args)
        assert res.get("error_code") == "ENTRY_UNREADABLE", (shape, tool, res)
        assert rel in res["error"], (shape, tool, res)


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses chmod 000")
def test_mode_000_file_answers_entry_unreadable_and_agrees_with_index_health(make_world, caplog):
    world = make_world(
        {
            "t": {
                "notes/perm-one.md": GOOD_TEXT.replace("good-one", "perm-one"),
                "notes/good-one.md": GOOD_TEXT,
            }
        },
        chmod_zero={("t", "notes/perm-one.md")},
    )

    for cli_args in (
        ("get", "perm-one", "-k", "t"),
        ("update", "perm-one", "-k", "t", "--title", "X"),
        ("delete", "perm-one", "-k", "t", "--force"),
        ("rename", "perm-one", "perm-two", "-k", "t"),
        ("link", "perm-one", "good-one", "-k", "t"),
        ("link", "good-one", "perm-one", "-k", "t"),
    ):
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="pyrite"):
            exit_code, data, stderr = _cli_json(world, *cli_args)
        assert exit_code == 1, (cli_args, data)
        assert data["error_code"] == "ENTRY_UNREADABLE", (cli_args, data)
        assert "notes/perm-one.md" in data["error"], (cli_args, data)
        assert "Skipping unreadable file during id lookup" not in stderr
        assert not any(
            "Skipping unreadable file during id lookup" in r.message for r in caplog.records
        ), (cli_args, [r.message for r in caplog.records])
        assert data["candidates"][0]["reason"] == "unreadable_files"

    resp = world.client.get("/api/entries/perm-one", params={"kb": "t"})
    status, code, message, detail = _rest_detail(resp)
    assert status == 422, detail
    assert code == "ENTRY_UNREADABLE", detail
    assert "notes/perm-one.md" in message
    assert str(world.kb_path("t")) not in message

    # index health reports it under unreadable_files, agreeing with candidate reason.
    health = IndexManager(world.db, world.config).check_health(kb_name="t")
    assert any("perm-one.md" in str(r.get("path", "")) for r in health.get("unreadable_files", []))


# ---------------------------------------------------------------------------
# 3. Identity edge cases: mismatched id:, two candidates, readable wins
# ---------------------------------------------------------------------------


def test_mismatched_id_line_matches_stated_id_and_filename_lookup_stays_not_found_with_hint(
    make_world,
):
    world = make_world({"t": {"notes/wrong-name.md": MISMATCHED_ID_TEXT}})

    # Stated id -> ENTRY_UNREADABLE matched_by id_line
    for cli_args in (
        ("get", "real-id", "-k", "t"),
        ("update", "real-id", "-k", "t", "--title", "X"),
    ):
        exit_code, data, _stderr = _cli_json(world, *cli_args)
        assert exit_code == 1, data
        assert data["error_code"] == "ENTRY_UNREADABLE", data
        assert "notes/wrong-name.md" in data["error"], data
        assert data["candidates"][0]["matched_by"] == "id_line"

    # Filename stem -> NOT_FOUND (not ENTRY_UNREADABLE!), with hint naming the file
    exit_code, data, _stderr = _cli_json(world, "update", "wrong-name", "-k", "t", "--title", "X")
    assert exit_code == 1, data
    assert data["error_code"] == "NOT_FOUND", data
    assert "notes/wrong-name.md" in data["error"], data
    assert "real-id" in data["error"], data

    exit_code, data, _stderr = _cli_json(world, "get", "wrong-name", "-k", "t")
    assert exit_code == 1, data
    assert data["error_code"] == "NOT_FOUND", data


def test_two_unreadable_candidates_are_both_listed(make_world):
    broken_no_id = "---\ntitle: Broken\ntranslation: NRSVue (Greek: SBLGNT)\n---\nbody\n"
    broken_with_id = "---\nid: twin\ntitle: Twin\ntranslation: NRSVue (Greek: SBLGNT)\n---\nbody\n"
    world = make_world({"t": {"notes/twin.md": broken_no_id, "archive/other.md": broken_with_id}})

    for cli_args in (("get", "twin", "-k", "t"), ("update", "twin", "-k", "t", "--title", "X")):
        exit_code, data, _stderr = _cli_json(world, *cli_args)
        assert exit_code == 1, data
        assert data["error_code"] == "ENTRY_UNREADABLE", data
        assert "notes/twin.md" in data["error"], data
        assert "archive/other.md" in data["error"], data
        paths = {c["path"] for c in data["candidates"]}
        assert paths == {"notes/twin.md", "archive/other.md"}


@pytest.mark.control(
    reason="dev already returns the readable holder; this pins that unreadable candidates do not shadow it"
)
def test_readable_holder_wins_over_unreadable_candidate(make_world):
    broken_no_id = "---\ntitle: Broken\ntranslation: NRSVue (Greek: SBLGNT)\n---\nbody\n"
    valid_holder = "---\nid: shared\ntitle: Real Shared\ntype: note\n---\nReal body.\n"
    world = make_world({"t": {"notes/shared.md": broken_no_id, "archive/real.md": valid_holder}})

    exit_code, data, _stderr = _cli_json(world, "get", "shared", "-k", "t")
    assert exit_code == 0, data
    assert data["id"] == "shared"
    assert data["title"] == "Real Shared"

    exit_code, data, _stderr = _cli_json(world, "update", "shared", "-k", "t", "--title", "Updated")
    assert exit_code == 0, data


# ---------------------------------------------------------------------------
# 4. Controls: absent id and symlink outside KB stay NOT_FOUND
# ---------------------------------------------------------------------------


@pytest.mark.control(reason="absent ids must remain NOT_FOUND on dev and after the fix")
def test_absent_id_stays_not_found(make_world):
    world = make_world({"t": {"notes/good-one.md": GOOD_TEXT}})

    exit_code, data, _stderr = _cli_json(world, "get", "no-such-id", "-k", "t")
    assert exit_code == 1
    assert data["error_code"] == "NOT_FOUND"

    resp = world.client.get("/api/entries/no-such-id", params={"kb": "t"})
    assert resp.status_code == 404


@pytest.mark.control(reason="2026-11-10 find_file decision: links out of KB stay NOT_FOUND")
def test_symlink_outside_kb_stays_not_found(make_world):
    world = make_world(
        {"t": {"notes/good-one.md": GOOD_TEXT}},
        symlinks_out={("t", "notes/escaped.md"): BAD_ONE_TEXT.replace("bad-one", "escaped")},
    )

    for cli_args in (
        ("get", "escaped", "-k", "t"),
        ("update", "escaped", "-k", "t", "--title", "X"),
        ("delete", "escaped", "-k", "t", "--force"),
    ):
        exit_code, data, _stderr = _cli_json(world, *cli_args)
        assert exit_code == 1, (cli_args, data)
        assert data["error_code"] == "NOT_FOUND", (cli_args, data)

    resp = world.client.get("/api/entries/escaped", params={"kb": "t"})
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 5. create's ENTRY_EXISTS says the file exists but cannot be read
# ---------------------------------------------------------------------------


def test_create_colliding_with_unreadable_file_says_cannot_be_read(make_world, caplog):
    world = make_world({"t": {"notes/bad-one.md": BAD_ONE_TEXT}})

    with caplog.at_level(logging.WARNING, logger="pyrite"):
        exit_code, data, _stderr = _cli_json(
            world, "create", "-k", "t", "-t", "note", "--title", "Bad One", "--body", "New"
        )
    assert exit_code == 1, data
    assert data["error_code"] == "ENTRY_EXISTS", data
    assert "cannot be read" in data["error"].lower(), data
    assert "use update" not in data["error"].lower(), data
    assert "\n" not in data["error"], data
    assert not any(
        "Skipping unreadable file during id lookup" in r.message for r in caplog.records
    ), [r.message for r in caplog.records]


# ---------------------------------------------------------------------------
# 6. Regimes: unqualified get (without -k) & scoped caller concealment
# ---------------------------------------------------------------------------


def test_unqualified_get_reports_entry_unreadable_and_lets_readable_kb_win(make_world):
    # Only readable KB has a broken file -> ENTRY_UNREADABLE
    world = make_world(
        {"a": {"notes/bad-one.md": BAD_ONE_TEXT}, "b": {"notes/good-one.md": GOOD_TEXT}}
    )
    exit_code, data, _stderr = _cli_json(world, "get", "bad-one")
    assert exit_code == 1, data
    assert data["error_code"] == "ENTRY_UNREADABLE", data
    assert "notes/bad-one.md" in data["error"], data

    # One KB has broken file, another KB has readable entry for same id -> readable wins
    world2 = make_world(
        {
            "a": {"notes/shared.md": BAD_ONE_TEXT.replace("bad-one", "shared")},
            "b": {"notes/shared.md": GOOD_TEXT.replace("good-one", "shared")},
        }
    )
    exit_code, data, _stderr = _cli_json(world2, "get", "shared")
    assert exit_code == 0, data
    assert data["kb_name"] == "b"
    assert data["id"] == "shared"


@pytest.mark.control(
    reason="scoped callers must never learn about unreadable files in unreadable KBs"
)
def test_scoped_caller_conceals_unreadable_file_in_private_kb(make_world):
    world = make_world(
        {
            "pub": {"notes/good-one.md": GOOD_TEXT},
            "priv": {"notes/bad-one.md": BAD_ONE_TEXT},
        },
        private_kbs={"priv"},
        auth_enabled=True,
    )
    seed_user(world.db, "reader", role="read")
    token = sign_in(world.app, "reader")

    # REST unqualified GET: private KB's broken file must stay 404 NOT_FOUND
    resp = world.client.get("/api/entries/bad-one", cookies={SESSION_COOKIE: token})
    assert resp.status_code == 404, resp.text
    assert "bad-one.md" not in resp.text

    # MCP unqualified kb_get with readable_kbs={"pub"} -> ENTRY_NOT_FOUND
    res = world.mcp()._dispatch_tool("kb_get", {"entry_id": "bad-one"}, readable_kbs={"pub"})
    assert res.get("error_code") == "ENTRY_NOT_FOUND", res
    assert "bad-one.md" not in res.get("error", "")


def test_one_kbs_bad_kb_yaml_does_not_stop_an_unqualified_get(make_world):
    """The id lookup behind ``get`` reads a KB's ``kb.yaml`` only when it scans
    that KB, never on the indexed-row and filename steps: an unqualified
    ``get`` spans the KBs, and one KB's unloadable ``kb.yaml`` must not turn
    its answer into ``KB_CONFIG_INVALID`` (the queue ejection of #2491;
    ``tests/test_a_kb_yaml_answers_the_same_everywhere.py`` is the contract)."""
    world = make_world(
        {
            "bad": {
                "kb.yaml": b"name: bad\ndescription: caf\xe9\n",
                "notes/b.md": GOOD_TEXT.replace("good-one", "in-bad"),
            },
            "good": {"notes/good-one.md": GOOD_TEXT},
        }
    )
    exit_code, data, _stderr = _cli_json(world, "get", "good-one")
    assert exit_code == 0, data
    assert data["kb_name"] == "good", data

    exit_code, data, _stderr = _cli_json(world, "get", "absent-everywhere")
    assert exit_code == 1, data
    assert data["error_code"] == "NOT_FOUND", data
