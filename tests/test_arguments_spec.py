"""The argument spec and its three derivations (#2046 slice 0).

``pyrite/arguments.py`` declares each bounded argument once, as an ``Arg``; an
entry may carry per-surface values (maintainer decision 2026-12-02), and each
surface derives its native declaration from the entry it is given:

- MCP: ``Arg.json_schema("mcp")``, JSON Schema keywords;
- REST: ``pyrite.server.arguments.query_bounds`` (pydantic / FastAPI keywords)
  and ``choice_type`` (a ``Literal``);
- CLI: ``pyrite.cli.arguments.typer_bounds`` (``typer.Option`` keywords).

Expected values here are written by hand from the contract of each library
(JSON Schema, pydantic, click), never computed by the adapter under test.
The worked example, search ``limit``, is checked on each surface's real
declaration with today's values, so slice 0 changes no behaviour.
"""

from __future__ import annotations

import re

import pytest
import typer
from fastapi import FastAPI, Query
from fastapi.testclient import TestClient
from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from typer.testing import CliRunner

from pyrite.arguments import ROW_COUNT_MAX, SEARCH_LIMIT, SURFACES, Arg, Bounds
from pyrite.cli.arguments import typer_bounds
from pyrite.server.arguments import choice_type, query_bounds

# --- Arg: one entry, per-surface values -------------------------------------


def test_surfaces_are_the_three():
    assert SURFACES == ("cli", "mcp", "rest")


def test_an_entry_without_overrides_is_the_same_on_every_surface():
    importance = Arg("importance", min=1, max=10)
    for surface in ("cli", "mcp", "rest"):
        assert importance.on(surface) == Bounds(min=1, max=10)


def test_a_per_surface_value_replaces_only_that_bound_on_that_surface():
    limit = Arg(
        "limit",
        min=1,
        max=100,
        per_surface={"cli": {"max": 500}, "mcp": {"min": None, "max": None}},
        why="test",
    )
    assert limit.on("rest") == Bounds(min=1, max=100)
    assert limit.on("cli") == Bounds(min=1, max=500)
    assert limit.on("mcp") == Bounds()


def test_a_per_surface_value_needs_a_reason():
    with pytest.raises(ValueError, match="why"):
        Arg("limit", min=1, per_surface={"cli": {"max": 5}})


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"per_surface": {"web": {"max": 5}}, "why": "x"}, "surface"),
        ({"per_surface": {"cli": {"maximum": 5}}, "why": "x"}, "bound"),
        ({"min": 5, "max": 1}, "min"),
        ({"min_length": 5, "max_length": 1}, "min_length"),
        ({"choices": ()}, "choices"),
        ({"choices": ("a",), "min": 1}, "choices"),
        ({"choices": ("a",), "pattern": "^a$"}, "choices"),
        ({"pattern": "("}, "pattern"),
        ({"min": True}, "number"),
        ({"max_items": -1}, "max_items"),
        ({"max_items": 3, "max_length": 9}, "max_items"),
        ({"per_surface": {"cli": {"min": 9}}, "max": 5, "why": "x"}, "min"),
    ],
)
def test_an_inconsistent_entry_is_refused_where_it_is_declared(kwargs, message):
    with pytest.raises(ValueError, match=message):
        Arg("bad", **kwargs)


def test_choices_are_held_as_a_tuple_and_the_entry_cannot_be_changed():
    status = Arg("status", choices=["open", "done"])
    assert status.choices == ("open", "done")
    with pytest.raises(AttributeError):
        status.min = 3  # type: ignore[misc]
    with pytest.raises(TypeError):
        status.per_surface["cli"] = {}  # type: ignore[index]


def test_an_unknown_surface_is_refused_when_asked_for():
    with pytest.raises(ValueError, match="surface"):
        Arg("x", min=1).on("web")


# --- MCP: JSON Schema -------------------------------------------------------


def test_json_schema_names_each_bound_with_its_json_schema_keyword():
    assert Arg("n", min=1, max=10).json_schema() == {"minimum": 1, "maximum": 10}
    assert Arg("s", choices=("a", "b")).json_schema() == {"enum": ["a", "b"]}
    assert Arg("d", pattern=r"^\d{4}$", min_length=4, max_length=4).json_schema() == {
        "pattern": r"^\d{4}$",
        "minLength": 4,
        "maxLength": 4,
    }
    assert Arg("ids", max_items=50).json_schema() == {"maxItems": 50}
    assert Arg("free").json_schema() == {}


def test_json_schema_reads_the_mcp_values_by_default():
    arg = Arg("n", min=1, max=10, per_surface={"mcp": {"max": 3}}, why="test")
    assert arg.json_schema() == {"minimum": 1, "maximum": 3}
    assert arg.json_schema("rest") == {"minimum": 1, "maximum": 10}


def test_json_schema_returns_a_fresh_dict():
    arg = Arg("s", choices=("a",))
    arg.json_schema()["enum"].append("b")
    assert arg.json_schema() == {"enum": ["a"]}


# --- REST: pydantic / FastAPI ----------------------------------------------


def test_query_bounds_names_each_bound_with_its_pydantic_keyword():
    assert query_bounds(Arg("n", min=1, max=10)) == {"ge": 1, "le": 10}
    assert query_bounds(Arg("d", pattern="^x$", min_length=1, max_length=9)) == {
        "pattern": "^x$",
        "min_length": 1,
        "max_length": 9,
    }
    assert query_bounds(Arg("ids", max_items=5)) == {"max_length": 5}
    assert query_bounds(Arg("free")) == {}


def test_query_bounds_reads_the_rest_values():
    arg = Arg("n", min=1, max=10, per_surface={"rest": {"max": 3}}, why="test")
    assert query_bounds(arg) == {"ge": 1, "le": 3}


def test_query_bounds_refuses_a_choice_set_and_points_at_choice_type():
    with pytest.raises(ValueError, match="choice_type"):
        query_bounds(Arg("s", choices=("a",)))


def test_choice_type_is_a_literal_pydantic_refuses_outside():
    adapter = TypeAdapter(choice_type(Arg("dir", choices=("in", "out"))))
    assert adapter.validate_python("in") == "in"
    with pytest.raises(PydanticValidationError):
        adapter.validate_python("sideways")


def test_choice_type_refuses_an_entry_without_choices():
    with pytest.raises(ValueError, match="choices"):
        choice_type(Arg("n", min=1))


def test_a_derived_query_parameter_refuses_outside_its_bounds_with_422():
    arg = Arg("n", min=1, max=10)
    app = FastAPI()

    @app.get("/x")
    def x(n: int = Query(5, **query_bounds(arg))):
        return {"n": n}

    client = TestClient(app)
    assert client.get("/x", params={"n": 10}).status_code == 200
    assert client.get("/x", params={"n": 11}).status_code == 422
    assert client.get("/x", params={"n": 0}).status_code == 422


# --- CLI: typer / click -----------------------------------------------------


def _cli_with(arg: Arg, annotation=int, default=5):
    """A one-option app whose ``--value`` is declared by ``typer_bounds(arg)``."""
    app = typer.Typer()

    def cmd(value=typer.Option(default, "--value", **typer_bounds(arg))):
        typer.echo(f"got {value}")

    # Set after the def: this module's postponed annotations would leave a name.
    cmd.__annotations__ = {"value": annotation}
    app.command()(cmd)
    return app


def test_typer_bounds_names_a_range_with_typers_keywords():
    assert typer_bounds(Arg("n", min=1, max=10)) == {"min": 1, "max": 10}
    assert typer_bounds(Arg("free")) == {}


def test_typer_bounds_reads_the_cli_values():
    arg = Arg("n", min=1, max=10, per_surface={"cli": {"max": None}}, why="test")
    assert typer_bounds(arg) == {"min": 1}


def test_a_derived_cli_range_refuses_outside_with_exit_2():
    app = _cli_with(Arg("n", min=1, max=10))
    runner = CliRunner()
    assert runner.invoke(app, ["--value", "10"]).exit_code == 0
    assert runner.invoke(app, ["--value", "11"]).exit_code == 2
    assert runner.invoke(app, ["--value", "0"]).exit_code == 2


def test_a_derived_cli_choice_refuses_outside_with_exit_2():
    arg = Arg("dir", choices=("in", "out"))
    assert typer_bounds(arg)["metavar"] == "[in|out]"
    app = _cli_with(arg, annotation=str, default="in")
    runner = CliRunner()
    assert runner.invoke(app, ["--value", "out"]).output == "got out\n"
    assert runner.invoke(app, ["--value", "sideways"]).exit_code == 2


def test_a_derived_cli_format_and_length_refuse_outside_with_exit_2():
    arg = Arg("day", pattern=r"^\d{4}-\d{2}-\d{2}$", max_length=10)
    app = _cli_with(arg, annotation=str, default="2026-01-01")
    runner = CliRunner()
    assert runner.invoke(app, ["--value", "2026-12-03"]).output == "got 2026-12-03\n"
    result = runner.invoke(app, ["--value", "yesterday"])
    assert result.exit_code == 2
    assert re.search(r"does not match", result.output)
    assert runner.invoke(app, ["--value", "2026-12-031"]).exit_code == 2


def test_typer_bounds_refuses_an_item_count_it_cannot_derive():
    with pytest.raises(ValueError, match="max_items"):
        typer_bounds(Arg("ids", max_items=3))


# --- The worked example: search limit, today's values on each surface -------


def test_search_limit_keeps_todays_value_on_each_surface():
    """REST 1-100, CLI 1 to SQLite's integer maximum, MCP unbounded: the values
    each surface had before slice 0 (groom, checked on dev 51447bde)."""
    assert SEARCH_LIMIT.on("rest") == Bounds(min=1, max=100)
    assert SEARCH_LIMIT.on("cli") == Bounds(min=1, max=2**63 - 1)
    assert SEARCH_LIMIT.on("mcp") == Bounds()
    assert ROW_COUNT_MAX == 2**63 - 1
    assert SEARCH_LIMIT.why


def test_the_cli_context_constant_is_the_spec_constant():
    from pyrite.cli import context

    assert context.ROW_COUNT_MAX is ROW_COUNT_MAX


def test_cli_search_limit_is_derived_from_the_spec():
    import typer.main

    from pyrite.cli import app

    search = typer.main.get_command(app).commands["search"]
    (limit,) = [p for p in search.params if p.name == "limit"]
    assert (limit.type.min, limit.type.max) == (1, 2**63 - 1)
    result = CliRunner().invoke(app, ["search", "anything", "--limit", "0"])
    assert result.exit_code == 2


def test_rest_search_limit_is_derived_from_the_spec():
    from pyrite.server.endpoints.search import router

    app = FastAPI()
    app.include_router(router)
    params = app.openapi()["paths"]["/search"]["get"]["parameters"]
    (limit,) = [p for p in params if p["name"] == "limit"]
    assert limit["schema"]["minimum"] == 1
    assert limit["schema"]["maximum"] == 100


def test_mcp_kb_search_limit_declares_no_bound_today():
    from pyrite.server.tool_schemas import READ_TOOLS

    limit = READ_TOOLS["kb_search"]["inputSchema"]["properties"]["limit"]
    assert limit["type"] == "integer"
    assert not {"minimum", "maximum"} & set(limit)
