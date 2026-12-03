"""A write that names `updated_at` gets the file it asked for (#2132).

`KBService._update` stamps a fresh `updated_at` after a change, but it asked
only the request's `-f` fields whether the caller named it. An `unset` of
`updated_at` (or a `Set` op through `apply_operations`) was removed and then
written back with today's stamp. Any operation naming the field now turns the
automatic stamp off; an update that does not name it still bumps it.
"""

from __future__ import annotations

import pytest

from pyrite.config import KBConfig
from pyrite.services.kb_service import KBService
from pyrite.storage.file_operations import Set
from tests._world import build_world

OLD = "2020-01-01T00:00:00Z"
NEW = "2021-02-03T04:05:06Z"

FILE = f"---\nid: n1\ntitle: One\ntype: note\nstatus: a\nupdated_at: {OLD}\n---\nbody\n"


@pytest.fixture
def world(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "n1.md").write_text(FILE)
    w = build_world(
        tmp_path / "world", kbs=[KBConfig(name="t5", path=kb, kb_type="generic")], rest=False
    )
    w.index("t5")
    yield w
    w.close()


def _field_set(svc):
    svc.update("n1", "t5", {"status": "b", "updated_at": NEW})


def _unset(svc):
    svc.update("n1", "t5", {"status": "b"}, unset=["updated_at"])


def _set_op(svc):
    svc.apply_operations("n1", "t5", [Set("status", "b"), Set("updated_at", NEW)])


def _control(svc):
    svc.update("n1", "t5", {"status": "b"})


def _expected(text: str) -> str:
    return text.replace("status: a", "status: b")


@pytest.mark.parametrize(
    ("write", "expected"),
    [
        pytest.param(
            _field_set,
            lambda t: _expected(t).replace(OLD, NEW),
            id="field-set",
        ),
        pytest.param(
            _unset,
            lambda t: _expected(t).replace(f"updated_at: {OLD}\n", ""),
            id="unset",
        ),
        pytest.param(
            _set_op,
            lambda t: _expected(t).replace(OLD, NEW),
            id="set-op",
        ),
    ],
)
def test_a_write_naming_updated_at_leaves_the_file_as_asked(world, write, expected):
    path = world.kb_path("t5") / "n1.md"
    before = path.read_bytes().decode()

    write(KBService(world.config, world.db))

    assert path.read_bytes().decode() == expected(before)


@pytest.mark.control(reason="an update that does not name updated_at still bumps it")
def test_an_update_not_naming_updated_at_still_stamps_it(world):
    path = world.kb_path("t5") / "n1.md"

    _control(KBService(world.config, world.db))

    after = path.read_text()
    assert "status: b" in after
    assert f"updated_at: {OLD}" not in after
    assert "updated_at: " in after


def test_the_cli_unset_of_updated_at_removes_it(world):
    path = world.kb_path("t5") / "n1.md"

    result = world.cli("update", "n1", "-k", "t5", "--unset", "updated_at", "-f", "status=b")

    assert result.exit_code == 0, result.output
    assert path.read_text() == FILE.replace("status: a", "status: b").replace(
        f"updated_at: {OLD}\n", ""
    )
