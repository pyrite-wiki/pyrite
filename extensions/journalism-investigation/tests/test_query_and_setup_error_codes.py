"""Three journalism-investigation refusals carry an error_code (#2277).

`docs/json-contracts.md` says every error carries an `error_code`, so an
agent can branch on it instead of parsing the message. Each case goes through
the real MCP handler on a real KB and index; nothing is patched.
"""

from dataclasses import dataclass

import pytest
from pyrite_journalism_investigation.plugin import JournalismInvestigationPlugin

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB

KB_NAME = "test"


@dataclass
class _Context:
    config: PyriteConfig
    db: PyriteDB
    kb_service: KBService
    kb_name: str = KB_NAME
    user: str = "test-user"
    operation: str = "mcp"


@pytest.fixture
def tools(tmp_path):
    kb_path = tmp_path / "test-kb"
    kb_path.mkdir()
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name=KB_NAME, path=kb_path, kb_type="journalism-investigation")],
        settings=Settings(index_path=tmp_path / "index.db"),
    )
    db = PyriteDB(tmp_path / "index.db")
    db.register_kb(KB_NAME, "journalism-investigation", str(kb_path))
    plugin = JournalismInvestigationPlugin()
    plugin.set_context(_Context(config=config, db=db, kb_service=KBService(config, db)))
    yield {**plugin.get_mcp_tools("read"), **plugin.get_mcp_tools("write")}
    db.close()


@pytest.mark.parametrize(
    ("tool", "args", "error", "error_code"),
    [
        (
            "investigation_network",
            {"entry_id": "no-such-entry", "kb_name": KB_NAME},
            "Entry 'no-such-entry' not found",
            "ENTRY_NOT_FOUND",
        ),
        (
            "investigation_evidence_chain",
            {"claim_id": "no-such-claim", "kb_name": KB_NAME},
            "Claim 'no-such-claim' not found",
            "ENTRY_NOT_FOUND",
        ),
        (
            "investigation_start",
            {"title": "", "kb_name": KB_NAME},
            "Investigation title is required",
            "VALIDATION_FAILED",
        ),
        (
            "investigation_start",
            {"title": "   ", "kb_name": KB_NAME},
            "Investigation title is required",
            "VALIDATION_FAILED",
        ),
    ],
    ids=[
        "network-missing-entry",
        "evidence-chain-missing-claim",
        "blank-title",
        "whitespace-title",
    ],
)
def test_refusal_carries_an_error_code(tools, tool, args, error, error_code):
    result = tools[tool]["handler"](args)

    assert result["error"] == error
    assert result["error_code"] == error_code
    assert result["suggestion"]
