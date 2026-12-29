"""Tests for logging and recovery when an operation fails."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# 1. pyrite/server/api.py — _resolve_kb_name body parse failure
# ---------------------------------------------------------------------------


@pytest.mark.control(reason="existing fail-closed pin; its mock gained real QueryParams")
def test_resolve_kb_names_logs_warning_and_fails_closed_on_body_parse_failure(caplog):
    """A body that cannot be parsed logs a warning AND refuses to resolve.

    Returning "no KB named" here would make every guard that calls this
    *pass*, which is the wrong default for a permission check -- so the
    resolver raises and the guards turn that into a 400.
    """
    import pytest

    from pyrite.server.api import _resolve_kb_names, _UnparseableBodyError

    from starlette.datastructures import QueryParams

    request = AsyncMock()
    request.query_params = QueryParams("")
    request.path_params = {}
    # Every body but a form (a multipart upload, a form post) is read.
    request.headers = {"content-type": "application/json"}
    request.body = AsyncMock(side_effect=Exception("read error"))

    with caplog.at_level(logging.WARNING, logger="pyrite.server.api"):
        with pytest.raises(_UnparseableBodyError):
            asyncio.run(_resolve_kb_names(request))

    assert "Failed to extract KB from request body" in caplog.text


# ---------------------------------------------------------------------------
# 2. pyrite/services/kb_service.py — schema-to-agent conversion failure
# ---------------------------------------------------------------------------


def test_kb_service_schema_to_agent_logs_warning(caplog):
    """When schema.to_agent_schema() raises, a warning should be logged."""
    from pyrite.services.kb_service import KBService

    svc = object.__new__(KBService)
    svc.config = MagicMock()
    svc.db = MagicMock()

    kb_config = MagicMock()
    kb_config.description = "test"
    kb_config.kb_type = "default"
    kb_config.read_only = False
    kb_config.kb_schema = MagicMock()
    kb_config.kb_schema.to_agent_schema.side_effect = Exception("schema error")
    kb_config.guidelines = {}
    svc.config.get_kb.return_value = kb_config
    svc.config.require_kb.return_value = kb_config

    svc.db.count_entries.return_value = 0
    svc.db.get_type_distribution.return_value = []
    svc.db.get_tag_distribution.return_value = []
    svc.db.get_entries.return_value = []

    with caplog.at_level(logging.WARNING, logger="pyrite.services.kb_service"):
        result = svc.orient("test-kb")

    assert "Failed schema-to-agent conversion" in caplog.text
    assert result["schema"] == {}


# ---------------------------------------------------------------------------
# 3. pyrite/formats/importers/csv_importer.py — importance parse failure
# ---------------------------------------------------------------------------


def test_csv_importer_passes_a_non_number_importance_on_to_the_rule():
    """A non-numeric importance cell is no longer dropped with a debug line (the
    entry then silently got the default 5): it reaches the write as given, and
    the one importance rule refuses that row (#1588; the REST cells in
    tests/test_importance_range_on_every_type.py)."""
    from pyrite.formats.importers.csv_importer import import_csv

    csv_data = "title,importance\nTest Entry,not-a-number\n"

    entries = import_csv(csv_data)

    assert len(entries) == 1
    assert entries[0]["importance"] == "not-a-number"


# ---------------------------------------------------------------------------
# 4. pyrite/services/collection_query.py — query parameter parse failures
# ---------------------------------------------------------------------------


def test_collection_query_parse_limit_logs_debug(caplog):
    """Non-numeric limit in query string should log debug."""
    from pyrite.services.collection_query import parse_query

    with caplog.at_level(logging.DEBUG, logger="pyrite.services.collection_query"):
        query = parse_query("limit:abc")

    assert "Could not parse query parameter as number" in caplog.text


def test_collection_query_parse_offset_logs_debug(caplog):
    """Non-numeric offset in query string should log debug."""
    from pyrite.services.collection_query import parse_query

    with caplog.at_level(logging.DEBUG, logger="pyrite.services.collection_query"):
        query = parse_query("offset:xyz")

    assert "Could not parse query parameter as number" in caplog.text


def test_collection_query_from_dict_limit_logs_debug(caplog):
    """Non-numeric limit in dict should log debug."""
    from pyrite.services.collection_query import query_from_dict

    with caplog.at_level(logging.DEBUG, logger="pyrite.services.collection_query"):
        query = query_from_dict({"limit": "abc"})

    assert "Could not parse query parameter as number" in caplog.text


def test_collection_query_from_dict_offset_logs_debug(caplog):
    """Non-numeric offset in dict should log debug."""
    from pyrite.services.collection_query import query_from_dict

    with caplog.at_level(logging.DEBUG, logger="pyrite.services.collection_query"):
        query = query_from_dict({"offset": "xyz"})

    assert "Could not parse query parameter as number" in caplog.text


# ---------------------------------------------------------------------------
# 5. pyrite/services/qa_service.py — metadata schema version parse failure
# ---------------------------------------------------------------------------


@pytest.mark.control(reason="QA already falls back to version zero for malformed index metadata")
def test_qa_schema_version_falls_back_for_malformed_metadata():
    from pyrite.services.qa_service import _validation_fields

    entry = {"id": "note", "kb_name": "test-kb"}
    _, version, problem = _validation_fields({**entry, "metadata": '{"_schema_version": 2}'})
    assert (version, problem) == (2, None)
    _, version, problem = _validation_fields({**entry, "metadata": "not-valid-json"})
    assert (version, problem) == (0, None)


# ---------------------------------------------------------------------------
# 6. pyrite/storage/connection.py — sqlite-vec extension not available
# ---------------------------------------------------------------------------


def test_connection_sqlite_vec_logs_info(caplog):
    """When sqlite-vec import fails, an info message should be logged."""
    from pyrite.storage.connection import ConnectionMixin

    with caplog.at_level(logging.INFO, logger="pyrite.storage.connection"):
        with patch.dict("sys.modules", {"sqlite_vec": None}):
            obj = object.__new__(ConnectionMixin)
            obj._raw_conn = MagicMock()
            obj.vec_available = False
            obj._load_extensions()

    assert "sqlite-vec extension not available" in caplog.text
    assert obj.vec_available is False
