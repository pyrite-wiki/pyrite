"""CSV format serializer for tabular data."""

import csv
import io
from collections.abc import Iterable, Iterator
from typing import Any

from .tabular import cell_text, projected_columns, projected_rows

SPREADSHEET_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

# The first matching envelope selects the table, even when its list is empty.
_FIXED_COLUMNS = {
    "results": ("id", "kb_name", "entry_type", "title", "date", "importance", "snippet"),
    "entries": ("id", "kb_name", "entry_type", "title", "date", "importance"),
    "events": ("id", "date", "title", "importance", "kb_name"),
    "tags": ("tag", "count"),
    "kbs": ("name", "type", "path", "entries"),
}


def _spreadsheet_safe_cell(value: Any) -> str:
    """Use the same text as csv.writer, prefixing formula-like cells once."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(SPREADSHEET_FORMULA_PREFIXES) else text


def _csv_rows(data: dict, fields: list[str] | None, single_entry: bool) -> Iterator[Iterable[Any]]:
    """Yield the header and records in the same order for both CSV formats."""
    if fields:
        rows = projected_rows(data, single=single_entry)
        if rows is not None:
            columns = projected_columns(fields)
            yield columns
            for row in rows:
                yield [cell_text(row.get(key)) for key in columns]
            return

    if single_entry:
        # An entry's own tags are not the tag-count envelope (#1234).
        yield data.keys()
        yield [cell_text(value) for value in data.values()]
        return

    for key, names in _FIXED_COLUMNS.items():
        if key not in data:
            continue
        records = data[key]
        if not records:
            return
        yield names
        for record in records:
            if not isinstance(record, dict):
                continue
            if key == "tags":
                yield [record.get("tag", record.get("name", "")), record.get("count", 0)]
            else:
                yield [record.get(name, "") for name in names]
        return

    if isinstance(groups := data.get("groups"), list) and "by" in data:
        # An aggregate (ADR-0056): a row for each group.
        said = [n for n in ("unit", "kind", "refused") if any(n in g for g in groups)]
        yield [*data["by"], *said, "count", "value"]
        for group in groups:
            cells = [*(group["key"][name] for name in data["by"]), *(group.get(n) for n in said)]
            yield [*map(cell_text, cells), group["count"], group["value"]]
        return

    # The key-value fallback historically uses csv.writer's native conversion.
    yield data.keys()
    yield data.values()


def csv_serialize(data: Any, *, spreadsheet_safe: bool = False, **kwargs) -> str:
    """Serialize tabular data to CSV, preserving raw cells by default."""
    if isinstance(data, dict):
        rows = _csv_rows(data, kwargs.get("fields"), kwargs.get("single_entry", False))
    elif spreadsheet_safe:
        # A scalar is one cell. Quote embedded delimiters and line breaks so
        # they cannot create additional cells outside the guard.
        rows = iter([[str(data)]])
    else:
        return str(data)

    output = io.StringIO()
    writer = csv.writer(output)
    for row in rows:
        writer.writerow(map(_spreadsheet_safe_cell, row) if spreadsheet_safe else row)
    text = output.getvalue()
    return text if isinstance(data, dict) else text.removesuffix("\r\n")


def csv_safe_serialize(data: Any, **kwargs) -> str:
    """Serialize CSV with the spreadsheet guard applied to headers and data."""
    kwargs["spreadsheet_safe"] = True
    return csv_serialize(data, **kwargs)
