"""Tests for ignored reserved field declarations in KBSchema, kb validate, set_schema, and add_type (#1756)."""

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pyrite.cli import app
from pyrite.config import KBConfig, PyriteConfig, Settings, save_config
from pyrite.exceptions import ValidationError
from pyrite.schema.kb_schema import KBSchema
from pyrite.schema.reserved import RESERVED_FIELD_NAMES, reserved_field_error_message
from pyrite.server.mcp_server import PyriteMCPServer
from pyrite.services.qa_service import QAService
from pyrite.services.schema_service import SchemaService
from pyrite.storage.database import PyriteDB
from pyrite.utils.yaml import dump_yaml_file
from tests._world import pointed

runner = CliRunner()


@pytest.mark.parametrize(
    ("field_name", "is_reserved"),
    [
        ("tags", True),
        ("title", True),
        ("importance", True),
        ("vendor", False),
    ],
)
def test_kb_schema_records_ignored_declarations_parametrized(field_name, is_reserved):
    """KBSchema.from_dict records ignored declarations for reserved field names,
    while non-reserved fields (control) are parsed normally and not reported."""
    raw = {
        "name": "test-kb",
        "types": {
            "note": {
                "fields": {
                    field_name: {"type": "list" if field_name == "tags" else "text"},
                }
            }
        },
    }
    schema = KBSchema.from_dict(raw)
    if is_reserved:
        assert len(schema.ignored_declarations) == 1
        decl = schema.ignored_declarations[0]
        assert decl["type"] == "note"
        assert decl["field"] == field_name
        assert decl["reserved"] == sorted(RESERVED_FIELD_NAMES)
        expected_msg = reserved_field_error_message("note", field_name)
        assert decl["reason"] == expected_msg
        assert sorted(RESERVED_FIELD_NAMES) == decl["reserved"]
        # The reserved field must be removed from the parsed type fields
        assert field_name not in schema.types["note"].fields
    else:
        assert schema.ignored_declarations == []
        assert field_name in schema.types["note"].fields


@pytest.mark.parametrize(
    ("field_name", "is_reserved"),
    [
        ("tags", True),
        ("title", True),
        ("importance", True),
        ("vendor", False),
    ],
)
def test_kb_validate_reports_ignored_declaration_parametrized(tmp_path, field_name, is_reserved):
    """`kb validate` lists ignored declarations, sets all_valid=False, and exits 1
    when reserved fields are declared, but exits 0 when a non-reserved control is declared."""
    kb_path = tmp_path / f"kb-{field_name}"
    kb_path.mkdir(parents=True)
    kb_yaml = {
        "name": f"kb-{field_name}",
        "types": {
            "note": {
                "fields": {
                    field_name: {"type": "list" if field_name == "tags" else "text"},
                }
            }
        },
    }
    dump_yaml_file(kb_yaml, kb_path / "kb.yaml")

    db_path = tmp_path / f"db-{field_name}.sqlite"
    db = PyriteDB(db_path)
    db.register_kb(f"kb-{field_name}", "generic", str(kb_path), "")
    db.close()

    kb_config = KBConfig(
        name=f"kb-{field_name}",
        path=kb_path,
        kb_type="generic",
    )
    config = PyriteConfig(
        knowledge_bases=[kb_config],
        settings=Settings(index_path=db_path),
    )

    config_dir = tmp_path / f"config-{field_name}"
    config_dir.mkdir(parents=True, exist_ok=True)
    with pointed(config_dir):
        save_config(config)
        result = runner.invoke(app, ["kb", "validate", f"kb-{field_name}", "--format", "json"])

    data = json.loads(result.output)
    if is_reserved:
        assert result.exit_code == 1, result.output
        assert data["all_valid"] is False
        assert len(data["kbs"]) == 1
        kb_res = data["kbs"][0]
        assert kb_res["valid"] is False
        assert len(kb_res["ignored_declarations"]) == 1
        decl = kb_res["ignored_declarations"][0]
        assert decl["type"] == "note"
        assert decl["field"] == field_name
        assert decl["reserved"] == sorted(RESERVED_FIELD_NAMES)
        expected_msg = reserved_field_error_message("note", field_name)
        assert decl["reason"] == expected_msg
        assert any(expected_msg in err for err in kb_res["errors"])
    else:
        assert result.exit_code == 0, result.output
        assert data["all_valid"] is True
        assert len(data["kbs"]) == 1
        kb_res = data["kbs"][0]
        assert kb_res["valid"] is True
        assert kb_res["ignored_declarations"] == []
        assert kb_res["errors"] == []


@pytest.mark.parametrize(
    ("field_name", "is_reserved"),
    [
        ("tags", True),
        ("title", True),
        ("importance", True),
        ("vendor", False),
    ],
)
def test_schema_service_set_schema_refuses_reserved_fields(tmp_path, field_name, is_reserved):
    """SchemaService.set_schema refuses field declarations colliding with reserved names."""
    kb_path = tmp_path / f"svc-set-{field_name}"
    kb_path.mkdir(parents=True)
    dump_yaml_file({"name": "test-kb", "types": {}}, kb_path / "kb.yaml")

    kb_config = KBConfig(name="test-kb", path=kb_path)
    config = PyriteConfig(knowledge_bases=[kb_config])

    svc = SchemaService(config)
    new_schema = {
        "types": {
            "note": {
                "fields": {
                    field_name: {"type": "text"},
                }
            }
        }
    }
    if is_reserved:
        with pytest.raises(ValidationError) as excinfo:
            svc.set_schema("test-kb", new_schema)
        assert str(excinfo.value) == reserved_field_error_message("note", field_name)
    else:
        result = svc.set_schema("test-kb", new_schema)
        assert result.get("set") is True
        assert "error" not in result


@pytest.mark.parametrize(
    ("field_name", "is_reserved"),
    [
        ("tags", True),
        ("title", True),
        ("importance", True),
        ("vendor", False),
    ],
)
def test_schema_service_add_type_refuses_reserved_fields_in_fields(
    tmp_path, field_name, is_reserved
):
    """SchemaService.add_type refuses fields with reserved names under `fields:`,
    but permits legitimate reserved keys in `required` or `optional`."""
    kb_path = tmp_path / f"svc-add-{field_name}"
    kb_path.mkdir(parents=True)
    dump_yaml_file({"name": "test-kb", "types": {}}, kb_path / "kb.yaml")

    kb_config = KBConfig(name="test-kb", path=kb_path)
    config = PyriteConfig(knowledge_bases=[kb_config])

    svc = SchemaService(config)
    type_def = {
        "description": "custom type",
        "fields": {
            field_name: {"type": "text"},
        },
    }
    if is_reserved:
        with pytest.raises(ValidationError) as excinfo:
            svc.add_type("test-kb", "custom", type_def)
        assert str(excinfo.value) == reserved_field_error_message("custom", field_name)
    else:
        result = svc.add_type("test-kb", "custom", type_def)
        assert result.get("added") is True
        assert "error" not in result


def test_schema_service_add_type_permits_reserved_name_in_required_and_optional(tmp_path):
    """SchemaService.add_type allows reserved names like 'title' in `required` / `optional` lists."""
    kb_path = tmp_path / "svc-req"
    kb_path.mkdir(parents=True)
    dump_yaml_file({"name": "test-kb", "types": {}}, kb_path / "kb.yaml")

    kb_config = KBConfig(name="test-kb", path=kb_path)
    config = PyriteConfig(knowledge_bases=[kb_config])

    svc = SchemaService(config)
    result = svc.add_type(
        "test-kb",
        "doc",
        {
            "description": "document",
            "required": ["title"],
            "optional": ["tags"],
        },
    )
    assert result.get("added") is True
    assert "error" not in result


def test_qa_validate_reports_ignored_declaration(tmp_path):
    """QAService.validate_kb includes ignored_declaration issue for reserved fields."""
    kb_path = tmp_path / "qa-kb"
    kb_path.mkdir(parents=True)
    dump_yaml_file(
        {
            "name": "qa-kb",
            "types": {
                "note": {
                    "fields": {
                        "tags": {"type": "list"},
                    }
                }
            },
        },
        kb_path / "kb.yaml",
    )

    db_path = tmp_path / "qa.sqlite"
    db = PyriteDB(db_path)
    db.register_kb("qa-kb", "generic", str(kb_path), "")
    db.close()

    kb_config = KBConfig(name="qa-kb", path=kb_path)
    config = PyriteConfig(
        knowledge_bases=[kb_config],
        settings=Settings(index_path=db_path),
    )

    db = PyriteDB(db_path)
    qa_svc = QAService(config, db)
    res = qa_svc.validate_kb("qa-kb", readable_kbs={"qa-kb"})
    db.close()

    ignored_issues = [i for i in res["issues"] if i["rule"] == "ignored_declaration"]
    assert len(ignored_issues) == 1
    assert ignored_issues[0]["field"] == "tags"
    assert "reserved name" in ignored_issues[0]["message"]


def test_mcp_kb_manage_add_type_and_set_schema_refuse_reserved_fields(tmp_path):
    """MCP kb_manage refuses add_type and set_schema with reserved field names."""
    kb_path = tmp_path / "mcp-kb"
    kb_path.mkdir(parents=True)
    dump_yaml_file({"name": "mcp-kb", "types": {}}, kb_path / "kb.yaml")

    db_path = tmp_path / "mcp.sqlite"
    db = PyriteDB(db_path)
    db.register_kb("mcp-kb", "generic", str(kb_path), "")
    db.close()

    kb_config = KBConfig(name="mcp-kb", path=kb_path)
    config = PyriteConfig(
        knowledge_bases=[kb_config],
        settings=Settings(index_path=db_path),
    )

    server = PyriteMCPServer(config=config, tier="admin")

    # add_type refusal
    res_add = server._dispatch_tool(
        "kb_manage",
        {
            "action": "add_type",
            "kb_name": "mcp-kb",
            "type_name": "memo",
            "type_def": {
                "fields": {
                    "tags": {"type": "list"},
                }
            },
        },
    )
    assert "error" in res_add
    assert res_add["error"] == reserved_field_error_message("memo", "tags")

    # set_schema refusal
    res_set = server._dispatch_tool(
        "kb_manage",
        {
            "action": "set_schema",
            "kb_name": "mcp-kb",
            "schema": {
                "types": {
                    "note": {
                        "fields": {
                            "importance": {"type": "number"},
                        }
                    }
                }
            },
        },
    )
    assert "error" in res_set
    assert res_set["error"] == reserved_field_error_message("note", "importance")


def test_cli_schema_set_refuses_reserved_field(tmp_path):
    """CLI `pyrite kb schema set` exits non-zero when given schema file with reserved field name."""
    kb_path = tmp_path / "cli-kb"
    kb_path.mkdir(parents=True)
    dump_yaml_file({"name": "cli-kb", "types": {}}, kb_path / "kb.yaml")

    db_path = tmp_path / "cli.sqlite"
    db = PyriteDB(db_path)
    db.register_kb("cli-kb", "generic", str(kb_path), "")
    db.close()

    kb_config = KBConfig(name="cli-kb", path=kb_path)
    config = PyriteConfig(
        knowledge_bases=[kb_config],
        settings=Settings(index_path=db_path),
    )

    schema_file = tmp_path / "bad_schema.yaml"
    dump_yaml_file(
        {
            "types": {
                "note": {
                    "fields": {
                        "title": {"type": "text"},
                    }
                }
            }
        },
        schema_file,
    )

    config_dir = tmp_path / "config-set"
    config_dir.mkdir(parents=True, exist_ok=True)
    with pointed(config_dir):
        save_config(config)
        result = runner.invoke(
            app, ["kb", "schema", "set", "cli-kb", "-s", str(schema_file), "--format", "json"]
        )

    assert result.exit_code != 0
    assert "title" in result.output
    assert "reserved name" in result.output


# --- carry review items (#1769 review on 12d9fb41) ---------------------------


def _world(tmp_path: Path, kbs: dict[str, str | dict]):
    """Config for KBs written under tmp_path. A dict value is dumped as kb.yaml;
    a str value is written verbatim (to make a kb.yaml that cannot be loaded)."""
    configs = []
    db_path = tmp_path / "index.sqlite"
    db = PyriteDB(db_path)
    for name, content in kbs.items():
        kb_path = tmp_path / name
        kb_path.mkdir(parents=True)
        if isinstance(content, str):
            (kb_path / "kb.yaml").write_text(content, encoding="utf-8")
        else:
            dump_yaml_file(content, kb_path / "kb.yaml")
        db.register_kb(name, "generic", str(kb_path), "")
        configs.append(KBConfig(name=name, path=kb_path, kb_type="generic"))
    db.close()
    return PyriteConfig(knowledge_bases=configs, settings=Settings(index_path=db_path))


def test_cli_schema_add_type_twice_second_is_validation_failed(tmp_path):
    """Adding a type that already exists exits non-zero with VALIDATION_FAILED,
    and leaves kb.yaml as the first add wrote it."""
    config = _world(tmp_path, {"dup-kb": {"name": "dup-kb", "types": {}}})
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    args = ["kb", "schema", "add-type", "dup-kb", "--type", "memo", "--format", "json"]
    with pointed(config_dir):
        save_config(config)
        first = runner.invoke(app, args)
        after_first = (tmp_path / "dup-kb" / "kb.yaml").read_bytes()
        second = runner.invoke(app, args)

    assert first.exit_code == 0, first.output
    assert second.exit_code != 0, second.output
    assert json.loads(second.output)["error_code"] == "VALIDATION_FAILED"
    assert (tmp_path / "dup-kb" / "kb.yaml").read_bytes() == after_first


def test_service_add_type_duplicate_raises_validation_error(tmp_path):
    config = _world(tmp_path, {"dup-kb": {"name": "dup-kb", "types": {"memo": {}}}})
    with pytest.raises(ValidationError, match="already exists"):
        SchemaService(config).add_type("dup-kb", "memo", {})


def test_kb_validate_reports_every_kb_when_one_kb_yaml_cannot_be_loaded(tmp_path):
    """A broken kb.yaml is that KB's structural error (KB_CONFIG_INVALID, exit 1);
    it does not stop the report for the other KBs."""
    config = _world(
        tmp_path,
        {
            "a-broken": "types: [unclosed\n  - : :\n",
            "b-reserved": {
                "name": "b-reserved",
                "types": {"note": {"fields": {"tags": {"type": "list"}}}},
            },
        },
    )
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    with pointed(config_dir):
        save_config(config)
        result = runner.invoke(app, ["kb", "validate", "--format", "json"])

    assert result.exit_code == 1, result.output
    data = json.loads(result.output)
    by_name = {k["name"]: k for k in data["kbs"]}
    assert set(by_name) == {"a-broken", "b-reserved"}
    assert data["all_valid"] is False
    broken = by_name["a-broken"]
    assert broken["valid"] is False
    assert any("KB_CONFIG_INVALID" in str(e) for e in broken["errors"])
    reserved = by_name["b-reserved"]
    assert reserved["valid"] is False
    assert [d["field"] for d in reserved["ignored_declarations"]] == ["tags"]


_BYTES_KB_YAML = "# keep this comment\nname: bytes-kb\ntypes:\n  note:   {description: 'x'}\n"


def _bytes_config(tmp_path: Path):
    config = _world(tmp_path, {"bytes-kb": {"name": "bytes-kb"}})
    kb_yaml = tmp_path / "bytes-kb" / "kb.yaml"
    kb_yaml.write_text(_BYTES_KB_YAML, encoding="utf-8")
    return config, kb_yaml


_BAD_FIELDS = {"fields": {"tags": {"type": "list"}}}


def test_refused_set_schema_leaves_kb_yaml_byte_identical(tmp_path):
    config, kb_yaml = _bytes_config(tmp_path)
    before = kb_yaml.read_bytes()
    with pytest.raises(ValidationError):
        SchemaService(config).set_schema("bytes-kb", {"types": {"note": _BAD_FIELDS}})
    assert kb_yaml.read_bytes() == before


def test_refused_add_type_leaves_kb_yaml_byte_identical(tmp_path):
    config, kb_yaml = _bytes_config(tmp_path)
    before = kb_yaml.read_bytes()
    with pytest.raises(ValidationError):
        SchemaService(config).add_type("bytes-kb", "memo", _BAD_FIELDS)
    assert kb_yaml.read_bytes() == before
    with pytest.raises(ValidationError):  # duplicate refusal too
        SchemaService(config).add_type("bytes-kb", "note", {})
    assert kb_yaml.read_bytes() == before


def test_refused_mcp_kb_manage_leaves_kb_yaml_byte_identical(tmp_path):
    config, kb_yaml = _bytes_config(tmp_path)
    before = kb_yaml.read_bytes()
    server = PyriteMCPServer(config=config, tier="admin")
    res_add = server._dispatch_tool(
        "kb_manage",
        {"action": "add_type", "kb_name": "bytes-kb", "type_name": "memo", "type_def": _BAD_FIELDS},
    )
    res_set = server._dispatch_tool(
        "kb_manage",
        {"action": "set_schema", "kb_name": "bytes-kb", "schema": {"types": {"note": _BAD_FIELDS}}},
    )
    assert "error" in res_add and "error" in res_set
    assert kb_yaml.read_bytes() == before


def _validate_two_kbs(tmp_path: Path, sabotage):
    """A KB whose kb.yaml `sabotage` makes unreadable, next to a valid one."""
    config = _world(
        tmp_path,
        {
            "a-refused": {"name": "a-refused"},
            "b-valid": {"name": "b-valid", "types": {"note": {}}},
        },
    )
    sabotage(tmp_path / "a-refused" / "kb.yaml")
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    with pointed(config_dir):
        save_config(config)
        result = runner.invoke(app, ["kb", "validate", "--format", "json"])
    data = json.loads(result.output)  # the JSON envelope is kept
    return result, {k["name"]: k for k in data["kbs"]}, data


def _link_out_of_the_kb(kb_yaml: Path) -> None:
    outside = kb_yaml.parent.parent / "outside.yaml"
    outside.write_text("name: a-refused\n", encoding="utf-8")
    kb_yaml.unlink()
    kb_yaml.symlink_to(outside)


def test_kb_validate_reports_every_kb_when_one_kb_yaml_links_outside_the_kb(tmp_path):
    result, by_name, data = _validate_two_kbs(tmp_path, _link_out_of_the_kb)
    assert result.exit_code == 1, result.output
    assert set(by_name) == {"a-refused", "b-valid"}
    assert by_name["a-refused"]["valid"] is False
    assert any("OUTSIDE_KB_ROOT" in str(e) for e in by_name["a-refused"]["errors"])
    assert by_name["b-valid"]["valid"] is True
    assert data["all_valid"] is False


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="chmod 000 does not deny a read to root",
)
def test_kb_validate_reports_every_kb_when_one_kb_yaml_is_unreadable(tmp_path):
    def deny(kb_yaml: Path) -> None:
        kb_yaml.chmod(0o000)

    try:
        result, by_name, data = _validate_two_kbs(tmp_path, deny)
    finally:
        (tmp_path / "a-refused" / "kb.yaml").chmod(0o644)
    assert result.exit_code == 1, result.output
    assert set(by_name) == {"a-refused", "b-valid"}
    assert any("KB_UNREADABLE" in str(e) for e in by_name["a-refused"]["errors"])
    assert by_name["b-valid"]["valid"] is True
