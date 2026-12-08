"""MCP task_checkpoint and task_decompose return ENTRY_NOT_FOUND for a missing task (#2268)."""

from __future__ import annotations

import pytest

from tests._world import mcp_server as _make_mcp_server


@pytest.fixture
def mcp_task_server():
    with _make_mcp_server(
        [{"name": "test-tasks", "kb_type": "task", "subdirs": ["tasks"]}], tier="admin"
    ) as env:
        yield env


@pytest.mark.parametrize(
    ("tool", "args", "expected_error"),
    [
        pytest.param(
            "task_checkpoint",
            {"task_id": "nope", "kb_name": "test-tasks", "message": "progress"},
            "Task 'nope' not found in KB 'test-tasks'",
            id="task_checkpoint",
        ),
        pytest.param(
            "task_decompose",
            {
                "parent_id": "nope",
                "kb_name": "test-tasks",
                "children": [{"title": "Child task"}],
            },
            "Parent task 'nope' not found in KB 'test-tasks'",
            id="task_decompose",
        ),
    ],
)
def test_missing_task_answers_entry_not_found(mcp_task_server, tool, args, expected_error):
    server = mcp_task_server["server"]
    result = server._dispatch_tool(tool, args, client_id="stdio", client_kind="local")
    assert result["error_code"] == "ENTRY_NOT_FOUND", result
    assert result["legacy_error_code"] == "OPERATION_FAILED", result
    assert result["retryable"] is False, result
    assert result["error"] == expected_error, result


def test_task_checkpoint_unreadable_entry_keeps_entry_unreadable(mcp_task_server):
    server = mcp_task_server["server"]
    kb_path = mcp_task_server["test-tasks"].path
    bad_file = kb_path / "tasks" / "broken.md"
    bad_file.parent.mkdir(parents=True, exist_ok=True)
    # A title that is a list: the task loader refuses it with EntryLoadError (ADR-0042 8a).
    bad_file.write_text(
        "---\nid: broken\ntype: task\ntitle: [a, b]\n---\n\nUnreadable title.\n",
        encoding="utf-8",
    )

    result = server._dispatch_tool(
        "task_checkpoint",
        {"task_id": "broken", "kb_name": "test-tasks", "message": "check"},
        client_id="stdio",
        client_kind="local",
    )
    assert result["error_code"] == "ENTRY_UNREADABLE", result
    assert result["retryable"] is False, result


def test_task_checkpoint_and_decompose_succeed(mcp_task_server):
    server = mcp_task_server["server"]
    created = server._dispatch_tool(
        "task_create",
        {"kb_name": "test-tasks", "title": "Parent task"},
        client_id="stdio",
        client_kind="local",
    )
    assert "error" not in created, created
    task_id = created["entry_id"]

    cp = server._dispatch_tool(
        "task_checkpoint",
        {"task_id": task_id, "kb_name": "test-tasks", "message": "Halfway"},
        client_id="stdio",
        client_kind="local",
    )
    assert cp["checkpointed"] is True, cp
    assert cp["task_id"] == task_id

    dec = server._dispatch_tool(
        "task_decompose",
        {
            "parent_id": task_id,
            "kb_name": "test-tasks",
            "children": [{"title": "Subtask A"}],
        },
        client_id="stdio",
        client_kind="local",
    )
    assert dec["decomposed"] is True, dec
    assert dec["parent_id"] == task_id
    assert len(dec["children"]) == 1
