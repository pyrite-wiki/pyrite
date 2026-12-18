"""
Tests for Schema-as-Config: Rich Field Types (ADR-0008).

Tests the FieldSchema, extended TypeSchema, and field-level validation.
"""

import pytest

from pyrite.schema import FieldSchema, KBSchema, TypeSchema

# =============================================================================
# FieldSchema Parsing
# =============================================================================


class TestFieldSchemaFromDict:
    """Test FieldSchema.from_dict() parses field definitions from kb.yaml."""

    def test_text_field_minimal(self):
        field = FieldSchema.from_dict("name", {"type": "text"})
        assert field.name == "name"
        assert field.field_type == "text"
        assert field.required is False
        assert field.default is None
        assert field.description == ""

    def test_text_field_with_constraints(self):
        field = FieldSchema.from_dict(
            "email",
            {"type": "text", "required": True, "format": "email", "description": "Contact email"},
        )
        assert field.name == "email"
        assert field.field_type == "text"
        assert field.required is True
        assert field.constraints == {"format": "email"}
        assert field.description == "Contact email"

    def test_number_field_with_range(self):
        field = FieldSchema.from_dict("priority", {"type": "number", "min": 1, "max": 10})
        assert field.field_type == "number"
        assert field.constraints == {"min": 1, "max": 10}

    def test_date_field(self):
        field = FieldSchema.from_dict("due_date", {"type": "date", "required": True})
        assert field.field_type == "date"
        assert field.required is True

    def test_datetime_field(self):
        field = FieldSchema.from_dict("timestamp", {"type": "datetime"})
        assert field.field_type == "datetime"

    def test_checkbox_field(self):
        field = FieldSchema.from_dict("active", {"type": "checkbox", "default": True})
        assert field.field_type == "checkbox"
        assert field.default is True

    def test_select_field(self):
        field = FieldSchema.from_dict(
            "status",
            {
                "type": "select",
                "options": ["draft", "review", "published"],
                "default": "draft",
            },
        )
        assert field.field_type == "select"
        assert field.options == ["draft", "review", "published"]
        assert field.default == "draft"

    def test_multi_select_field(self):
        field = FieldSchema.from_dict(
            "categories",
            {"type": "multi-select", "options": ["tech", "science", "politics"]},
        )
        assert field.field_type == "multi-select"
        assert field.options == ["tech", "science", "politics"]

    def test_object_ref_field(self):
        field = FieldSchema.from_dict(
            "assignee",
            {"type": "object-ref", "target_type": "person"},
        )
        assert field.field_type == "object-ref"
        assert field.constraints == {"target_type": "person"}

    def test_list_field_with_items(self):
        field = FieldSchema.from_dict(
            "attendees",
            {
                "type": "list",
                "items": {"type": "object-ref", "target_type": "person"},
            },
        )
        assert field.field_type == "list"
        assert field.items == {"type": "object-ref", "target_type": "person"}

    def test_tags_field(self):
        field = FieldSchema.from_dict("labels", {"type": "tags"})
        assert field.field_type == "tags"

    def test_field_to_dict_round_trip(self):
        original = {
            "type": "select",
            "required": True,
            "options": ["a", "b", "c"],
            "default": "a",
            "description": "Pick one",
        }
        field = FieldSchema.from_dict("choice", original)
        result = field.to_dict()
        assert result["type"] == "select"
        assert result["required"] is True
        assert result["options"] == ["a", "b", "c"]
        assert result["default"] == "a"
        assert result["description"] == "Pick one"


# =============================================================================
# TypeSchema with Fields
# =============================================================================


class TestTypeSchemaWithFields:
    """Test TypeSchema extended with FieldSchema definitions."""

    def test_type_schema_with_fields(self):
        ts = TypeSchema(
            name="meeting",
            description="Meeting notes",
            fields={
                "date": FieldSchema(name="date", field_type="date", required=True),
                "status": FieldSchema(
                    name="status",
                    field_type="select",
                    options=["scheduled", "completed", "cancelled"],
                    default="scheduled",
                ),
            },
            layout="record",
        )
        assert ts.name == "meeting"
        assert ts.layout == "record"
        assert len(ts.fields) == 2
        assert ts.fields["date"].required is True
        assert ts.fields["status"].options == ["scheduled", "completed", "cancelled"]

    def test_type_schema_to_dict_includes_fields(self):
        ts = TypeSchema(
            name="contact",
            description="A contact",
            fields={
                "email": FieldSchema(
                    name="email", field_type="text", constraints={"format": "email"}
                ),
            },
            layout="record",
        )
        d = ts.to_dict()
        assert "fields" in d
        assert "email" in d["fields"]
        assert d["fields"]["email"]["type"] == "text"
        assert d["layout"] == "record"

    def test_type_schema_to_dict_omits_empty_fields(self):
        ts = TypeSchema(name="note", description="A note")
        d = ts.to_dict()
        assert "fields" not in d
        assert "layout" not in d

    def test_type_schema_backward_compatible(self):
        """TypeSchema without fields works exactly as before."""
        ts = TypeSchema(name="note", required=["title", "tags"])
        assert ts.fields == {}
        assert ts.layout == ""
        assert ts.required == ["title", "tags"]


# =============================================================================
# KBSchema Parsing with Fields
# =============================================================================


class TestKBSchemaFieldParsing:
    """Test KBSchema.from_dict() parsing of rich field definitions."""

    def test_parse_type_with_fields(self):
        data = {
            "name": "test-kb",
            "types": {
                "meeting": {
                    "description": "Meeting notes",
                    "layout": "record",
                    "fields": {
                        "date": {"type": "date", "required": True},
                        "attendees": {
                            "type": "list",
                            "items": {"type": "object-ref", "target_type": "person"},
                        },
                        "status": {
                            "type": "select",
                            "options": ["scheduled", "completed", "cancelled"],
                            "default": "scheduled",
                        },
                    },
                    "subdirectory": "meetings",
                }
            },
        }
        schema = KBSchema.from_dict(data)
        assert "meeting" in schema.types
        ts = schema.types["meeting"]
        assert ts.layout == "record"
        assert len(ts.fields) == 3
        assert ts.fields["date"].required is True
        assert ts.fields["status"].options == ["scheduled", "completed", "cancelled"]
        assert ts.fields["attendees"].field_type == "list"

    def test_parse_type_without_fields_backward_compat(self):
        """Types without field definitions still work."""
        data = {
            "name": "test-kb",
            "types": {
                "custom": {
                    "description": "A custom type",
                    "required": ["title", "category"],
                    "subdirectory": "customs",
                }
            },
        }
        schema = KBSchema.from_dict(data)
        ts = schema.types["custom"]
        assert ts.fields == {}
        assert ts.required == ["title", "category"]

    def test_parse_mixed_types(self):
        """KB can have both field-rich and simple types."""
        data = {
            "name": "mixed",
            "types": {
                "meeting": {
                    "description": "With fields",
                    "fields": {
                        "date": {"type": "date"},
                    },
                },
                "note": {
                    "description": "Simple type",
                    "required": ["title"],
                },
            },
        }
        schema = KBSchema.from_dict(data)
        assert len(schema.types["meeting"].fields) == 1
        assert schema.types["note"].fields == {}


# =============================================================================
# Field-Level Validation
# =============================================================================


class TestFieldValidation:
    """Test field-level validation via KBSchema.validate_entry()."""

    @pytest.fixture
    def schema_with_fields(self):
        return KBSchema.from_dict(
            {
                "name": "test",
                "kb_type": "generic",
                "validation": {"enforce": True},
                "types": {
                    "task": {
                        "description": "A task",
                        "fields": {
                            "title": {"type": "text", "required": True},
                            "priority": {"type": "number", "min": 1, "max": 5},
                            "due_date": {"type": "date"},
                            "status": {
                                "type": "select",
                                "options": ["todo", "doing", "done"],
                            },
                            "categories": {
                                "type": "multi-select",
                                "options": ["bug", "feature", "docs"],
                            },
                            "active": {"type": "checkbox"},
                            "assignee": {"type": "object-ref", "target_type": "person"},
                        },
                    }
                },
            }
        )

    def test_valid_entry_passes(self, schema_with_fields):
        result = schema_with_fields.validate_entry(
            "task",
            {
                "title": "Fix the bug",
                "priority": 3,
                "status": "todo",
                "due_date": "2026-03-15",
                "active": True,
            },
        )
        assert result["valid"] is True
        assert result["errors"] == []

    def test_required_field_missing(self, schema_with_fields):
        result = schema_with_fields.validate_entry("task", {"priority": 3})
        assert result["valid"] is False
        errors = result["errors"]
        field_names = [e["field"] for e in errors]
        assert "title" in field_names

    def test_number_out_of_range(self, schema_with_fields):
        result = schema_with_fields.validate_entry(
            "task",
            {
                "title": "Test",
                "priority": 10,
            },
        )
        assert result["valid"] is False
        errors = result["errors"]
        assert any(e["field"] == "priority" and e["rule"] == "field_range" for e in errors)

    def test_number_below_range(self, schema_with_fields):
        result = schema_with_fields.validate_entry(
            "task",
            {
                "title": "Test",
                "priority": 0,
            },
        )
        assert result["valid"] is False

    def test_invalid_date(self, schema_with_fields):
        result = schema_with_fields.validate_entry(
            "task",
            {
                "title": "Test",
                "due_date": "not-a-date",
            },
        )
        assert result["valid"] is False
        assert any(e["field"] == "due_date" and e["rule"] == "field_date" for e in result["errors"])

    def test_select_invalid_option(self, schema_with_fields):
        result = schema_with_fields.validate_entry(
            "task",
            {
                "title": "Test",
                "status": "invalid",
            },
        )
        assert result["valid"] is False
        errors = result["errors"]
        assert any(e["field"] == "status" and e["rule"] == "field_select" for e in errors)

    def test_select_valid_option(self, schema_with_fields):
        result = schema_with_fields.validate_entry(
            "task",
            {
                "title": "Test",
                "status": "doing",
            },
        )
        assert result["valid"] is True

    def test_multi_select_invalid_option(self, schema_with_fields):
        result = schema_with_fields.validate_entry(
            "task",
            {
                "title": "Test",
                "categories": ["bug", "invalid"],
            },
        )
        assert result["valid"] is False
        errors = result["errors"]
        assert any(e["field"] == "categories" and e["rule"] == "field_multi_select" for e in errors)

    def test_multi_select_valid(self, schema_with_fields):
        result = schema_with_fields.validate_entry(
            "task",
            {
                "title": "Test",
                "categories": ["bug", "docs"],
            },
        )
        assert result["valid"] is True

    def test_checkbox_non_bool(self, schema_with_fields):
        result = schema_with_fields.validate_entry(
            "task",
            {
                "title": "Test",
                "active": "yes",
            },
        )
        assert result["valid"] is False
        errors = result["errors"]
        assert any(e["field"] == "active" and e["rule"] == "field_checkbox" for e in errors)

    def test_missing_optional_fields_ok(self, schema_with_fields):
        """Fields without required=True are optional."""
        result = schema_with_fields.validate_entry("task", {"title": "Just a title"})
        assert result["valid"] is True

    def test_unknown_fields_ignored(self, schema_with_fields):
        """Extra fields not in schema are allowed (metadata passthrough)."""
        result = schema_with_fields.validate_entry(
            "task",
            {
                "title": "Test",
                "unknown_field": "some value",
            },
        )
        assert result["valid"] is True

    def test_fields_not_enforced_when_enforce_false(self):
        """When enforce=False, field validation produces warnings not errors.

        A declared enum's severity is `validation.enforce_enums`'s, not
        `enforce`'s (#555), so the select case needs `enforce_enums: false`
        to be a warning; `enforce: false` alone keeps it an error.
        """
        data = {
            "name": "test",
            "kb_type": "generic",
            "validation": {"enforce": False, "enforce_enums": False},
            "types": {
                "task": {
                    "description": "A task",
                    "fields": {
                        "status": {"type": "select", "options": ["todo", "done"]},
                        "points": {"type": "number", "max": 10},
                    },
                }
            },
        }
        result = KBSchema.from_dict(data).validate_entry(
            "task", {"title": "Test", "status": "invalid", "points": 99}
        )
        # With enforce=False (and enforce_enums=False), field violations are warnings
        assert result["valid"] is True
        assert {w["field"] for w in result["warnings"]} == {"status", "points"}

        data["validation"] = {"enforce": False}
        result = KBSchema.from_dict(data).validate_entry(
            "task", {"title": "Test", "status": "invalid", "points": 99}
        )
        assert [e["field"] for e in result["errors"]] == ["status"]
        assert [w["field"] for w in result["warnings"]] == ["points"]


# =============================================================================
# Agent Schema Export
# =============================================================================


class TestAgentSchemaWithFields:
    """Test to_agent_schema() includes field type information."""

    def test_custom_type_fields_in_agent_schema(self):
        schema = KBSchema.from_dict(
            {
                "name": "test",
                "types": {
                    "meeting": {
                        "description": "Meeting notes",
                        "layout": "record",
                        "fields": {
                            "date": {
                                "type": "date",
                                "required": True,
                                "description": "When the meeting occurred",
                            },
                            "status": {
                                "type": "select",
                                "options": ["scheduled", "completed"],
                            },
                        },
                    }
                },
            }
        )
        agent = schema.to_agent_schema(kb_type="generic")
        meeting = agent["types"]["meeting"]
        assert "fields" in meeting
        assert meeting["fields"]["date"]["type"] == "date"
        assert meeting["fields"]["date"]["required"] is True
        assert meeting["fields"]["date"]["description"] == "When the meeting occurred"
        assert meeting["fields"]["status"]["options"] == ["scheduled", "completed"]

    def test_core_types_still_present(self):
        schema = KBSchema.from_dict({"name": "test"})
        agent = schema.to_agent_schema(kb_type="generic")
        assert "note" in agent["types"]
        assert "person" in agent["types"]
        assert "event" in agent["types"]


# =============================================================================
# allow_other flag for select/multi-select fields
# =============================================================================


class TestAllowOther:
    """Test allow_other flag on select/multi-select fields (#72 capture lanes)."""

    def test_allow_other_default_false(self):
        field = FieldSchema.from_dict("status", {"type": "select", "options": ["a", "b"]})
        assert field.allow_other is False

    def test_allow_other_parsed_from_dict(self):
        field = FieldSchema.from_dict(
            "lanes",
            {"type": "multi-select", "allow_other": True, "options": ["x", "y"]},
        )
        assert field.allow_other is True

    def test_allow_other_serialized_to_dict(self):
        field = FieldSchema(
            name="lanes", field_type="multi-select", allow_other=True, options=["x"]
        )
        d = field.to_dict()
        assert d["allow_other"] is True

    def test_allow_other_false_not_serialized(self):
        field = FieldSchema(name="status", field_type="select", options=["a"])
        d = field.to_dict()
        assert "allow_other" not in d

    def test_select_rejects_invalid_when_enforce_true(self):
        """select field with enforce=true rejects unknown values as errors."""
        schema = KBSchema.from_dict(
            {
                "types": {
                    "item": {
                        "fields": {
                            "status": {
                                "type": "select",
                                "options": ["open", "closed"],
                            },
                        },
                    },
                },
                "validation": {"enforce": True},
            }
        )
        result = schema.validate_entry("item", {"title": "t", "status": "unknown"})
        assert not result["valid"]
        assert any(e["field"] == "status" for e in result["errors"])

    def test_select_allow_other_warns_instead_of_error(self):
        """select field with allow_other=true produces warning, not error, even with enforce=true."""
        schema = KBSchema.from_dict(
            {
                "types": {
                    "item": {
                        "fields": {
                            "status": {
                                "type": "select",
                                "options": ["open", "closed"],
                                "allow_other": True,
                            },
                        },
                    },
                },
                "validation": {"enforce": True},
            }
        )
        result = schema.validate_entry("item", {"title": "t", "status": "custom-val"})
        assert result["valid"]  # No errors — only warnings
        assert any(w["field"] == "status" for w in result["warnings"])

    def test_multi_select_allow_other_warns(self):
        """multi-select with allow_other warns on unknown values."""
        schema = KBSchema.from_dict(
            {
                "types": {
                    "event": {
                        "fields": {
                            "capture_lanes": {
                                "type": "multi-select",
                                "allow_other": True,
                                "options": ["lane-a", "lane-b"],
                            },
                        },
                    },
                },
                "validation": {"enforce": True},
            }
        )
        result = schema.validate_entry(
            "event", {"title": "t", "capture_lanes": ["lane-a", "new-lane"]}
        )
        assert result["valid"]
        assert any(
            w["field"] == "capture_lanes" and "new-lane" in str(w.get("got", ""))
            for w in result["warnings"]
        )

    def test_multi_select_mixed_known_unknown(self):
        """Known values pass, unknown values produce warnings."""
        schema = KBSchema.from_dict(
            {
                "types": {
                    "event": {
                        "fields": {
                            "lanes": {
                                "type": "multi-select",
                                "allow_other": True,
                                "options": ["a", "b", "c"],
                            },
                        },
                    },
                },
                "validation": {"enforce": True},
            }
        )
        result = schema.validate_entry("event", {"title": "t", "lanes": ["a", "d", "e"]})
        assert result["valid"]
        warnings = [w for w in result["warnings"] if w["field"] == "lanes"]
        assert len(warnings) == 1
        # The warning should mention the unknown values
        assert set(warnings[0]["got"]) == {"d", "e"}


class TestSchemaValidationEdgeCases:
    """Regression tests for #2530: required falsy values, number/date/datetime
    type holes, validation rules (range/ISO8601), and explicit YAML null blocks."""

    def test_required_number_zero_and_checkbox_false_pass(self):
        schema = KBSchema.from_dict(
            {
                "types": {
                    "item": {
                        "required": ["title", "score", "verified"],
                        "fields": {
                            "score": {"type": "number", "required": True, "min": 0, "max": 10},
                            "verified": {"type": "checkbox", "required": True},
                        },
                    }
                },
                "validation": {"enforce": True},
            }
        )
        ok = schema.validate_entry("item", {"title": "Zero", "score": 0, "verified": False})
        assert ok["valid"], ok
        assert ok["errors"] == []

        # Empty values still fail required.
        for empty in (None, "", []):
            bad = schema.validate_entry(
                "item", {"title": "Missing", "score": empty, "verified": False}
            )
            assert not bad["valid"], (empty, bad)
            assert any(e["field"] == "score" and e["rule"] == "required" for e in bad["errors"])

    @pytest.mark.parametrize(
        "bad_num", [True, False, float("nan"), float("inf"), float("-inf"), "nan", "inf"]
    )
    def test_number_field_rejects_bool_and_nonfinite(self, bad_num):
        schema = KBSchema.from_dict(
            {
                "types": {
                    "metric": {
                        "fields": {
                            "score": {"type": "number", "min": 0, "max": 100},
                        }
                    }
                },
                "validation": {"enforce": True},
            }
        )
        result = schema.validate_entry("metric", {"title": "Bad", "score": bad_num})
        assert not result["valid"], (bad_num, result)
        assert any(e["field"] == "score" and e["rule"] == "field_number" for e in result["errors"])

    @pytest.mark.parametrize("bad_date", [12345, True, ["2026-01-15"], {"year": 2026}])
    def test_date_field_rejects_non_string_non_date(self, bad_date):
        from datetime import date, datetime

        schema = KBSchema.from_dict(
            {
                "types": {"note": {"fields": {"published": {"type": "date"}}}},
                "validation": {"enforce": True},
            }
        )
        assert schema.validate_entry("note", {"title": "Ok", "published": "2026-01-15"})["valid"]
        assert schema.validate_entry("note", {"title": "Ok", "published": date(2026, 1, 15)})[
            "valid"
        ]

        res_dt = schema.validate_entry(
            "note", {"title": "Dt", "published": datetime(2026, 1, 15, 9, 0)}
        )
        assert not res_dt["valid"]
        assert any(
            e["field"] == "published" and e["rule"] == "field_date" for e in res_dt["errors"]
        )

        res = schema.validate_entry("note", {"title": "Bad", "published": bad_date})
        assert not res["valid"], (bad_date, res)
        assert any(e["field"] == "published" and e["rule"] == "field_date" for e in res["errors"])

    @pytest.mark.parametrize("bad_dt", [12345, True, ["2026-01-15T09:00:00Z"], {"ts": 1}])
    def test_datetime_field_rejects_non_string_non_datetime(self, bad_dt):
        from datetime import date, datetime

        schema = KBSchema.from_dict(
            {
                "types": {"note": {"fields": {"created": {"type": "datetime"}}}},
                "validation": {"enforce": True},
            }
        )
        assert schema.validate_entry("note", {"title": "Ok", "created": "2026-01-15T09:00:00Z"})[
            "valid"
        ]
        assert schema.validate_entry(
            "note", {"title": "Ok", "created": datetime(2026, 1, 15, 9, 0)}
        )["valid"]

        # Maintainer decision (#2530, 2026-12-17): a native date passes, as its
        # quoted spelling does.
        assert schema.validate_entry("note", {"title": "Date", "created": date(2026, 1, 15)})[
            "valid"
        ]

        res = schema.validate_entry("note", {"title": "Bad", "created": bad_dt})
        assert not res["valid"], (bad_dt, res)
        assert any(e["field"] == "created" and e["rule"] == "field_datetime" for e in res["errors"])

    @pytest.mark.parametrize("bad_val", [True, False, float("nan"), float("inf"), "abc", 5.9])
    def test_validation_range_rule_rejects_bool_nonfinite_nonnumeric_and_out_of_range_float(
        self, bad_val
    ):
        schema = KBSchema.from_dict(
            {
                "types": {"note": {}},
                "validation": {
                    "enforce": True,
                    "rules": [{"field": "importance", "range": [0, 5]}],
                },
            }
        )
        res = schema.validate_entry("note", {"title": "T", "importance": bad_val})
        assert not res["valid"], (bad_val, res)
        assert any(e["field"] == "importance" and e["rule"] == "range" for e in res["errors"])

    @pytest.mark.parametrize("bad_val", [12345, True, ["2026-01-15"]])
    def test_validation_iso8601_rule_rejects_non_string_non_date(self, bad_val):
        from datetime import date

        schema = KBSchema.from_dict(
            {
                "types": {"note": {}},
                "validation": {
                    "enforce": True,
                    "rules": [{"field": "when", "format": "ISO8601"}],
                },
            }
        )
        assert schema.validate_entry("note", {"title": "Ok", "when": date(2026, 1, 15)})["valid"]
        res = schema.validate_entry("note", {"title": "Bad", "when": bad_val})
        assert not res["valid"], (bad_val, res)
        assert any(e["field"] == "when" and e["rule"] == "format" for e in res["errors"])

    def test_from_dict_tolerates_explicit_yaml_null_sections(self):
        schema = KBSchema.from_dict(
            {
                "name": "nullish",
                "validation": None,
                "policies": None,
                "evaluation_rubric": None,
                "guidelines": None,
                "goals": None,
                "types": {
                    "note": {
                        "required": None,
                        "optional": None,
                        "protocols": None,
                        "field_descriptions": None,
                        "display": None,
                        "evaluation_rubric": None,
                    }
                },
            }
        )
        res = schema.validate_entry("note", {"title": "Fine"})
        assert res["valid"], res
        # Explicit invalid rubric_action values stay untouched for config_error reporting.
        assert KBSchema.from_dict({"rubric_action": None}).rubric_action is None
        assert KBSchema.from_dict({"rubric_action": 0}).rubric_action == 0


class TestDatetimeQuotedAndUnquotedAgree:
    """#2530 decision (Option A): `created: 2026-01-15` (YAML loads a date) and
    `created: "2026-01-15"` (a str) get the same verdict, for every value."""

    SCHEMA = {
        "types": {"note": {"fields": {"created": {"type": "datetime"}}}},
        "validation": {"enforce": True},
    }

    @staticmethod
    def _load(text: str) -> dict:
        import yaml

        return yaml.safe_load(f"title: T\ncreated: {text}\n")

    @pytest.mark.parametrize(
        "text",
        [
            "2026-01-15",
            "2026-01-15T09:00:00Z",
            "2026-01-15 09:00:00",
            "2026-01-15T09:00:00+02:00",
        ],
    )
    def test_both_spellings_pass(self, text):
        schema = KBSchema.from_dict(self.SCHEMA)
        for spelling in (text, f'"{text}"'):
            fm = self._load(spelling)
            res = schema.validate_entry("note", fm)
            assert res["valid"], (spelling, type(fm["created"]), res)

    @pytest.mark.parametrize("text", ["not-a-date", "2026-01-15T25:00"])
    def test_both_spellings_fail_the_same(self, text):
        schema = KBSchema.from_dict(self.SCHEMA)
        verdicts = []
        for spelling in (text, f'"{text}"'):
            res = schema.validate_entry("note", self._load(spelling))
            verdicts.append((res["valid"], [e["rule"] for e in res["errors"]]))
        assert verdicts[0] == verdicts[1] == (False, ["field_datetime"]), verdicts

    def test_native_date_passes_in_validate_entry_result(self):
        from datetime import date

        schema = KBSchema.from_dict(self.SCHEMA)
        assert schema.validate_entry("note", {"title": "T", "created": date(2026, 1, 15)})["valid"]

    def test_schema_validate_cli_gives_one_verdict_for_both_spellings(self, tmp_path):
        """`pyrite schema validate` hands raw frontmatter to the CLI's own
        `validate_entry`, which does not run field-type checks, so it has
        never flagged either spelling. Pinned so the two cannot diverge."""
        from pyrite.cli.schema_commands import _parse_frontmatter, validate_entry

        schema = KBSchema.from_dict(self.SCHEMA)
        verdicts = []
        for spelling in ("2026-01-15", '"2026-01-15"'):
            f = tmp_path / "n.md"
            f.write_text(f"---\ntype: note\ntitle: T\ncreated: {spelling}\n---\nbody\n")
            fm, _body, perrs = _parse_frontmatter(f)
            assert not perrs
            verdicts.append(validate_entry(f, fm, schema))
        assert verdicts[0] == verdicts[1] == []

    def test_range_got_is_plain_text_for_non_finite(self):
        schema = KBSchema.from_dict(
            {
                "types": {"note": {"fields": {"score": {"type": "text"}}}},
                "validation": {"rules": [{"field": "score", "range": [0, 5]}]},
            }
        )
        res = schema.validate_entry("note", {"title": "T", "score": float("inf")})
        row = [w for w in res["warnings"] if w["rule"] == "range"][0]
        assert row["got"] == "inf"
