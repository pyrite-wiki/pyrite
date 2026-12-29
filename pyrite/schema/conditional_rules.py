"""``validation.rules`` that apply to some entries of a type (experimental).

    - field: processing_stage
      when: {type: zettel, zettel_type: fleeting}
      required: true
    - field: links
      when: {type: zettel, zettel_type: hub}
      min_items: 3
      severity: warning        # default: error

A field named in ``when`` that the entry leaves out has its declared default.
These two forms are all that the zettelkasten extension's validator does beyond
what a field's own declaration says.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .enum_check import is_empty

if TYPE_CHECKING:
    from .kb_schema import KBSchema


def conditional_findings(
    schema: KBSchema, entry_type: str, fields: dict[str, Any]
) -> list[dict[str, Any]]:
    """What the entry breaks among the rules whose ``when`` it meets."""
    rules = [r for r in schema.validation.get("rules") or [] if isinstance(r, dict) and "when" in r]
    if not rules:
        return []
    declared = schema.type_fields(entry_type)

    def value(name: str) -> Any:
        if name == "type":
            return entry_type
        given = fields.get(name)
        return declared[name].default if is_empty(given) and name in declared else given

    def meets(name: str, wanted: Any) -> bool:
        return value(name) in (wanted if isinstance(wanted, list) else [wanted])

    found = []
    for rule in rules:
        if not all(meets(name, wanted) for name, wanted in dict(rule["when"]).items()):
            continue
        given = fields.get(rule["field"])
        finding: dict[str, Any] = {"field": rule["field"], "when": dict(rule["when"])}
        least = rule.get("min_items")
        if rule.get("required") and is_empty(given):
            found.append(
                {**finding, "rule": "required", "expected": "non-empty value", "got": None}
            )
        elif least is not None and len(given or []) < least:
            finding |= {"rule": "min_items", "expected": least, "got": len(given or [])}
            found.append(finding)
        else:
            continue
        found[-1]["severity"] = rule.get("severity", "error")
    return found
