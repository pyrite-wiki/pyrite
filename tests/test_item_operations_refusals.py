"""The service refuses a malformed `append`/`remove` shape (#2241).

`append` and `remove` take a mapping of field to item. A key that is not a
string used to be refused as "must be non-empty strings", which describes the
next branch (an empty key) rather than the one that fired. The update goes
through ``KBService.update`` with a world from ``tests._world`` so the test
fails if the check is wired to the wrong place, and the entry's file is read
before and after to pin that a refusal writes nothing.
"""

from __future__ import annotations

import pytest

from pyrite.config import KBConfig, KBType
from pyrite.exceptions import ValidationError
from pyrite.services.kb_service import KBService
from tests._world import build_world

KB = "ops"
ENTRY_ID = "ops-entry"
NOTE = f"""---
id: {ENTRY_ID}
title: A note the request must not write
type: note
tags: [alpha, beta]
---

Text.
"""


@pytest.fixture
def world(tmp_path):
    built = build_world(
        tmp_path,
        kbs=[KBConfig(name=KB, path=tmp_path / "kb", kb_type=KBType.GENERIC)],
        settings={"index_path": tmp_path / "index.db"},
        rest=False,
    )
    try:
        yield built
    finally:
        built.close()


def _seed(world):
    return world.add_entry(KB, NOTE)


@pytest.mark.parametrize("operation", ["append", "remove"])
@pytest.mark.parametrize("field_name", [1, None])
def test_a_non_string_field_name_names_the_operation_and_writes_nothing(
    world, operation: str, field_name: object
) -> None:
    path = _seed(world)
    before = path.read_bytes()

    # `update_entry` only takes field updates; `update` is the service method
    # REST, CLI and MCP call for append/remove, so this is the real path.
    with pytest.raises(ValidationError) as caught:
        KBService(world.config, world.db).update(ENTRY_ID, KB, {}, **{operation: {field_name: "x"}})

    message = str(caught.value)
    assert caught.value.error_code == "VALIDATION_FAILED"
    assert f"`{operation}` field names must be strings" in message
    assert "non-empty" not in message
    assert path.read_bytes() == before


@pytest.mark.parametrize("operation", ["append", "remove"])
def test_a_non_mapping_operation_names_the_operation_and_writes_nothing(
    world, operation: str
) -> None:
    path = _seed(world)
    before = path.read_bytes()

    with pytest.raises(ValidationError) as caught:
        KBService(world.config, world.db).update(ENTRY_ID, KB, {}, **{operation: ["tags", "x"]})

    message = str(caught.value)
    assert caught.value.error_code == "VALIDATION_FAILED"
    assert f"`{operation}` must be an object" in message
    assert path.read_bytes() == before
