"""A path that is a file is refused with a typed error, not a FileExistsError.

`KBRegistryService.add_kb` ends in `resolved.mkdir(parents=True, exist_ok=True)`.
`exist_ok` tolerates an existing directory, not an existing file, so pointing
`pyrite kb add` at a file ended in an `OSError` traceback while every other
refusal on that path is a `PyriteError` the CLI and the API know how to render.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pyrite.config import PyriteConfig, Settings
from pyrite.exceptions import ValidationError
from pyrite.services.kb_registry_service import KBRegistryService
from pyrite.storage.database import PyriteDB


@pytest.fixture(autouse=True)
def _as_the_local_operator():
    from pyrite.services.acting import local_process

    with local_process(True):
        yield


@pytest.fixture
def service(tmp_path: Path):
    config = PyriteConfig(
        knowledge_bases=[], settings=Settings(index_path=tmp_path / "index.db")
    )
    db = PyriteDB(config.settings.index_path)
    return KBRegistryService(config, db)


def test_a_path_to_a_file_is_a_typed_refusal(service, tmp_path: Path):
    target = tmp_path / "notes.md"
    target.write_text("not a directory", encoding="utf-8")

    with pytest.raises(ValidationError) as refused:
        service.add_kb(name="filekb", path=str(target))

    assert "is a file" in str(refused.value)


def test_the_refusal_names_the_path_the_caller_gave(service, tmp_path: Path):
    target = tmp_path / "alpha.md"
    target.write_text("x", encoding="utf-8")

    with pytest.raises(ValidationError) as refused:
        service.add_kb(name="alpha", path=str(target))

    assert str(target) in str(refused.value)
