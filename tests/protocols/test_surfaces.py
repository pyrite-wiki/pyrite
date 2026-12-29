"""``where`` and ``agg`` mean one thing on the CLI, MCP and REST (ADR-0056 section 5)."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pyrite.config import AuthConfig, KBConfig, PyriteConfig, Settings
from pyrite.server.api import create_app, get_config, get_db
from pyrite.server.mcp_server import PyriteMCPServer
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.utils.yaml import dump_yaml
from tests.auth_seed import seed_and_sign_in
from tests.protocols import world

OPEN, SECRET = "open", "secret"
SALE = {"buyer": "o1", "seller": "o2"}
HIDDEN = {"buyer": "open:o1", "seller": "open:o3"}


@pytest.fixture
def env(tmp_path):
    entries = {
        OPEN: [
            ("d1", "deal", {"amount": 10.5, "currency": "USD", "signed": "2024-03", **SALE}),
            ("d2", "deal", {"amount": 1, "currency": "EUR", "signed": "2024-06", "stage": "open"}),
            (
                "d3",
                "deal",
                {
                    "amount": 7,
                    "currency": "USD",
                    "signed": "2023",
                    "ends": "2023-06",
                    "seller": "o1",
                },
            ),
            ("o1", "org", {"aka": ["One"]}),
            ("o2", "org", {}),
            ("o3", "org", {}),
        ],
        SECRET: [
            ("s1", "deal", {"amount": 900, "currency": "USD", "signed": "2024-03", **HIDDEN}),
        ],
    }
    for kb, rows in entries.items():
        (tmp_path / kb).mkdir()
        (tmp_path / kb / "kb.yaml").write_text(dump_yaml({**world.SCHEMA, "name": kb}))
        for entry_id, kind, fields in rows:
            front = {"id": entry_id, "type": kind, "title": f"falcon {entry_id}", **fields}
            path = tmp_path / kb / f"{entry_id}.md"
            path.write_text(f"---\n{dump_yaml(front).strip()}\n---\nbody\n")
    config = PyriteConfig(
        knowledge_bases=[
            KBConfig(name=OPEN, path=tmp_path / OPEN, kb_type="generic", default_role="read"),
            KBConfig(name=SECRET, path=tmp_path / SECRET, kb_type="generic", default_role="none"),
        ],
        settings=Settings(
            index_path=tmp_path / "index.db",
            auto_embed=False,
            auth=AuthConfig(enabled=True, allow_registration=True, anonymous_tier="read"),
        ),
    )
    db = PyriteDB(config.settings.index_path)
    IndexManager(db, config).index_all()
    app = create_app(config=config)
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_db] = lambda: db
    admin, peer = TestClient(app), TestClient(app)
    seed_and_sign_in(admin, "admin-user", "password123", role="admin")
    seed_and_sign_in(peer, "peer", "password123", role="read")
    mcp = PyriteMCPServer(config, tier="read")
    try:
        yield {"config": config, "admin": admin, "peer": peer, "mcp": mcp}
    finally:
        mcp.close()
        db.close()


def cli(env, *args):
    from pyrite.cli import app

    with (
        patch("pyrite.cli.context.load_config", return_value=env["config"]),
        patch("pyrite.cli.search_commands.load_config", return_value=env["config"]),
    ):
        result = CliRunner().invoke(app, [*args, "--format", "json"])
    return json.loads(result.stdout)


def rest(client, route, **params):
    return client.get(route, params=params).json()


def mcp(env, tool, readable=None, **args):
    return env["mcp"]._dispatch_tool(tool, args, readable_kbs=readable)


def ids(answer) -> set[str]:
    return {row["id"] for row in answer.get("entries", answer.get("results"))}


CLAUSES = [
    ("quantifiable.value >= 5 and quantifiable.unit = USD", {"d1", "d3"}),
    ("temporal.overlaps(2024-01, 2024-04)", {"d1"}),
    ("connective.reachable(o1)", {"o2"}),
    ("identifiable.resolves(one)", {"o1"}),
    ("importance >= 1", {"d1", "d2", "d3", "o1", "o2", "o3"}),
]


@pytest.mark.parametrize(("where", "expected"), CLAUSES)
def test_one_clause_gives_one_answer_on_every_surface(env, where, expected):
    listed = {
        "cli": cli(env, "list-entries", "-k", OPEN, "--where", where),
        "mcp": mcp(env, "kb_list_entries", kb_name=OPEN, where=where),
        "rest": rest(env["admin"], "/api/entries", kb=OPEN, where=where),
    }
    searched = {
        "cli": cli(env, "search", "falcon", "-k", OPEN, "--where", where),
        "mcp": mcp(env, "kb_search", query="falcon", kb_name=OPEN, where=where, mode="keyword"),
        "rest": rest(env["admin"], "/api/search", q="falcon", kb=OPEN, where=where),
    }
    assert {k: ids(v) for k, v in listed.items()} == dict.fromkeys(listed, expected)
    assert {k: ids(v) for k, v in searched.items()} == dict.fromkeys(searched, expected)
    assert {v["total"] for v in listed.values()} == {len(expected)}


def test_a_clause_object_and_a_list_mean_what_the_string_means(env):
    spellings = [
        "quantifiable.value >= 5 and quantifiable.unit = USD",
        ["quantifiable.value >= 5", "quantifiable.unit = USD"],
        [
            {"path": "quantifiable.value", "op": ">=", "value": 5},
            {"path": "quantifiable.unit", "op": "=", "value": "USD"},
        ],
    ]
    for where in spellings:
        assert ids(mcp(env, "kb_list_entries", kb_name=OPEN, where=where)) == {"d1", "d3"}


def test_one_aggregate_gives_one_answer_on_every_surface(env):
    agg, where = "sum(quantifiable.value) by temporal.year", "temporal.start >= 2024-01-01"
    answers = [
        cli(env, "list-entries", "-k", OPEN, "--agg", agg, "--where", where),
        cli(env, "search", "falcon", "-k", OPEN, "--agg", agg, "--where", where),
        mcp(env, "kb_list_entries", kb_name=OPEN, agg=agg, where=where),
        mcp(env, "kb_search", query="falcon", kb_name=OPEN, agg=agg, where=where),
        rest(env["admin"], "/api/entries", kb=OPEN, agg=agg, where=where),
        rest(env["admin"], "/api/search", q="falcon", kb=OPEN, agg=agg, where=where),
    ]
    assert all(a == answers[0] for a in answers), answers
    assert [(g["key"]["temporal.year"], g["unit"], g["value"]) for g in answers[0]["groups"]] == [
        ("2024", "EUR", "1.00"),
        ("2024", "USD", "10.50"),
    ]


BAD = [
    ("temporal.ovrlaps(2024)", "has no `ovrlaps`"),
    ("status = open or status = closed", "`or`"),
    ("quantifiable.value >= lots", "lots"),
    ("status =", ""),
]


@pytest.mark.parametrize(("where", "said"), BAD)
def test_a_bad_clause_is_one_refusal_on_every_surface(env, where, said):
    refusals = [
        cli(env, "list-entries", "-k", OPEN, "--where", where),
        cli(env, "search", "falcon", "-k", OPEN, "--where", where),
        mcp(env, "kb_list_entries", kb_name=OPEN, where=where),
        mcp(env, "kb_search", query="falcon", kb_name=OPEN, where=where),
    ]
    for client in (env["admin"], env["peer"]):
        for route, extra in (("/api/entries", {}), ("/api/search", {"q": "falcon"})):
            response = client.get(route, params={"kb": OPEN, "where": where, **extra})
            assert response.status_code == 422
            refusals.append(response.json()["detail"])
    codes = {r.get("error_code") or r["code"] for r in refusals}
    words = {r.get("error") or r["message"] for r in refusals}
    assert codes == {"QUERY_CLAUSE"}
    assert len(words) == 1 and said in words.pop()


def test_an_unsatisfied_protocol_says_so_on_every_surface(env):
    where = "assignable.assignee = ann and nope = 3"
    answers = [
        cli(env, "list-entries", "-k", OPEN, "--where", where),
        cli(env, "search", "falcon", "-k", OPEN, "--where", where),
        mcp(env, "kb_list_entries", kb_name=OPEN, where=where),
        mcp(env, "kb_search", query="falcon", kb_name=OPEN, where=where, mode="keyword"),
        rest(env["admin"], "/api/entries", kb=OPEN, where=where),
        rest(env["admin"], "/api/search", q="falcon", kb=OPEN, where=where),
    ]
    for answer in answers:
        assert ids(answer) == set()
        assert [w for w in answer["warnings"] if "declares a field `nope`" in w]
        assert len(answer["warnings"]) == len(answers[0]["warnings"])


def test_a_scoped_caller_sums_and_walks_only_what_it_reads(env):
    agg = "sum(quantifiable.value) by quantifiable.unit"
    readable = {OPEN}
    usd = {
        "admin": rest(env["admin"], "/api/entries", agg=agg),
        "peer": rest(env["peer"], "/api/entries", agg=agg),
        "peer mcp": mcp(env, "kb_list_entries", readable=readable, agg=agg),
        "peer search": rest(env["peer"], "/api/search", q="falcon", agg=agg),
    }
    found = {who: {g["unit"]: g["value"] for g in a["groups"]}["USD"] for who, a in usd.items()}
    assert found == {
        "admin": "917.50",
        "peer": "17.50",
        "peer mcp": "17.50",
        "peer search": "17.50",
    }
    walk = "connective.reachable('open:o1')"
    assert ids(rest(env["admin"], "/api/entries", where=walk)) == {"o2", "o3"}
    assert ids(rest(env["peer"], "/api/entries", where=walk)) == {"o2"}
    assert ids(mcp(env, "kb_list_entries", readable=readable, where=walk)) == {"o2"}


def test_no_warnings_key_when_there_is_nothing_to_say(env):
    plain = rest(env["admin"], "/api/entries", kb=OPEN)
    assert "warnings" not in plain
    assert "warnings" not in rest(env["admin"], "/api/entries", kb=OPEN, where="importance >= 1")
