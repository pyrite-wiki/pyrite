"""A completed collection write returns its actual id rather than a 500."""

import hashlib
import pytest
from pyrite.storage.repository import KBRepository


@pytest.fixture
def env(make_client):
    client, config, db = make_client(
        kb_name="test",
        api_keys=[
            {
                "key_hash": hashlib.sha256(b"write-test").hexdigest(),
                "role": "write",
                "label": "test-write",
            },
            {
                "key_hash": hashlib.sha256(b"read-test").hexdigest(),
                "role": "read",
                "label": "test-read",
            },
        ],
    )
    return client, db, KBRepository(config.get_kb("test"))


@pytest.mark.parametrize(
    ("title", "expected"), [("My Collection", "my-collection"), ("!!!", "collection")]
)
def test_created_collection_response_and_duplicate(env, title, expected):
    client, db, repo = env
    for suffix in ("", "-2"):
        response = client.post(
            "/api/collections",
            headers={"X-API-Key": "write-test"},
            json={"kb": "test", "title": title, "query": "*"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["id"] == expected + suffix
        assert db.get_entry(expected + suffix, "test") is not None
        assert repo.load(expected + suffix).title == title


@pytest.mark.control(reason="Read-tier callers already cannot create collections")
def test_read_tier_does_not_write_collection(env):
    client, db, _ = env
    response = client.post(
        "/api/collections",
        headers={"X-API-Key": "read-test"},
        json={"kb": "test", "title": "No", "query": "*"},
    )
    assert response.status_code == 403
    assert db.get_entry("no", "test") is None


@pytest.mark.control(reason="A read-only KB already refuses writes")
def test_read_only_kb_is_not_written(env):
    client, db, repo = env
    repo.config.read_only = True
    response = client.post(
        "/api/collections",
        headers={"X-API-Key": "write-test"},
        json={"kb": "test", "title": "No", "query": "*"},
    )
    assert response.status_code == 403
    assert db.get_entry("no", "test") is None


def test_collection_override_in_typed_kb_still_returns_created_entry(env):
    client, db, repo = env
    (repo.config.path / "kb.yaml").write_text(
        "name: test\ntypes:\n  event:\n    description: Event\n", encoding="utf-8"
    )
    repo.config.invalidate_schema_cache()
    response = client.post(
        "/api/collections",
        headers={"X-API-Key": "write-test"},
        json={"kb": "test", "title": "Typed", "query": "*"},
    )
    assert response.status_code == 200
    assert db.get_entry("typed", "test")["entry_type"] == "collection"
