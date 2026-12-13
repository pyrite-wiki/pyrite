"""`pyrite-admin api-key create` prints the entry the server accepts (#1443)."""

from __future__ import annotations

import base64
import json

import yaml

from pyrite.admin_cli import app
from pyrite.config import PyriteConfig, Settings
from pyrite.services.access_policy import hash_api_key, resolve_api_key_role
from typer.testing import CliRunner

runner = CliRunner()


def _create(*args: str) -> dict:
    result = runner.invoke(app, ["api-key", "create", *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def test_printed_entry_authenticates_the_printed_key():
    """The digest the command prints is the one the server accepts."""
    data = _create("--role", "write", "--label", "CI writer")
    assert data["role"] == "write"
    assert data["label"] == "CI writer"
    assert data["key_hash"] == hash_api_key(data["key"])

    config = PyriteConfig(
        settings=Settings(
            api_keys=[
                {
                    "key_hash": data["key_hash"],
                    "role": data["role"],
                    "label": data["label"],
                }
            ]
        )
    )
    assert resolve_api_key_role(data["key"], config) == "write"


def test_key_is_at_least_32_random_bytes():
    data = _create("--role", "read")
    key = data["key"].encode()
    assert len(base64.urlsafe_b64decode(key + b"=" * (-len(key) % 4))) >= 32


def test_unknown_role_is_a_usage_error():
    result = runner.invoke(app, ["api-key", "create", "--role", "owner"])
    assert result.exit_code == 2


def test_digest_of_a_fixed_key_is_pinned():
    """A config written today must keep authenticating after a refactor:
    the digest of a known key is fixed, not recomputed by the code under test."""
    assert (
        hash_api_key("pyrite-test-key")
        == "af6dd464ae2626e8e96811346d8e5153e2413c661ce79a42d2a4a8a9c7355c25"
    )


def test_rich_entry_reads_back_with_a_hash_in_the_label():
    """The rich output is pasteable YAML: a `#` in the label is not a comment."""
    result = runner.invoke(
        app, ["api-key", "create", "--label", "deploy # prod: eu", "--format", "rich"]
    )
    assert result.exit_code == 0, result.output
    pasted = result.output.split("config.yaml:", 1)[1]
    (entry,) = yaml.safe_load(pasted)
    assert entry["label"] == "deploy # prod: eu"
    assert entry["role"] == "read"
    assert len(entry["key_hash"]) == 64
