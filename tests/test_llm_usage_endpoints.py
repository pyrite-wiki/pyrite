"""Tests for the LLM usage REST endpoints (llm-usage-tracking-and-quotas).

GET /api/usage/me -- current user's usage totals.
GET /api/admin/usage -- admin view across all users.
"""

import pytest

fastapi = pytest.importorskip("fastapi", reason="fastapi not installed")

from tests._world import build_world

from pyrite.config import KBConfig
from pyrite.services.llm_usage_service import LLMUsageService


@pytest.fixture
def usage_client(tmp_path):
    kb = KBConfig(name="test-kb", path=tmp_path / "kb", kb_type="generic")
    (tmp_path / "kb").mkdir()
    world = build_world(tmp_path, kbs=[kb])
    try:
        usage_svc = LLMUsageService(world.db)
        usage_svc.record_usage(
            user_id=1,
            provider="anthropic",
            model="claude-sonnet-5",
            input_tokens=100,
            output_tokens=50,
        )
        usage_svc.record_usage(
            user_id=2,
            provider="anthropic",
            model="claude-sonnet-5",
            input_tokens=200,
            output_tokens=75,
        )
        yield {"client": world.client, "db": world.db}
    finally:
        world.close()


class TestUsageMeEndpoint:
    def test_no_auth_user_returns_anonymous_usage(self, usage_client):
        """With auth disabled (the test default), there's no authenticated
        user -- the endpoint should return the null-user_id bucket (0
        usage, since our fixture only records usage for users 1 and 2),
        not error."""
        client = usage_client["client"]
        response = client.get("/api/usage/me")
        assert response.status_code == 200
        data = response.json()
        assert "input_tokens" in data
        assert "output_tokens" in data
        assert "request_count" in data


class TestAdminUsageEndpoint:
    def test_returns_per_user_totals(self, usage_client):
        client = usage_client["client"]
        response = client.get("/api/admin/usage")
        assert response.status_code == 200
        data = response.json()
        assert "users" in data
        by_user = {row["user_id"]: row for row in data["users"]}
        assert by_user[1]["input_tokens"] == 100
        assert by_user[2]["input_tokens"] == 200
