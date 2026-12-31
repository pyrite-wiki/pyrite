"""pyrite db restore refuses empty files, corrupt DBs, and non-Pyrite SQLite files (#2270)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pyrite.cli import app

runner = CliRunner()


@pytest.fixture
def real_index_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    config_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    kb_path = tmp_path / "kb"
    config_dir.mkdir()
    data_dir.mkdir()
    kb_path.mkdir()

    (kb_path / "kb.yaml").write_text(
        "name: k\ntypes:\n  note:\n    required: [title]\n",
        encoding="utf-8",
    )
    (kb_path / "hello.md").write_text(
        "---\nid: hello\ntype: note\ntitle: Hello\n---\n\nBody.\n",
        encoding="utf-8",
    )
    (config_dir / "config.yaml").write_text(
        json.dumps(
            {
                "knowledge_bases": [{"name": "k", "path": str(kb_path), "kb_type": "generic"}],
                "settings": {},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("PYRITE_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("PYRITE_DATA_DIR", str(data_dir))
    monkeypatch.delenv("PYRITE_FORMAT", raising=False)

    sync = runner.invoke(app, ["index", "sync"])
    assert sync.exit_code == 0, sync.output
    index_db = data_dir / "index.db"
    assert index_db.exists()

    return {"tmpdir": tmp_path, "index_db": index_db}


@pytest.mark.cli
@pytest.mark.parametrize(
    ("shape", "expected_exit", "expected_text"),
    [
        pytest.param("empty", 1, "VALIDATION_FAILED", id="empty-file"),
        pytest.param("foreign_sqlite", 1, "VALIDATION_FAILED", id="foreign-sqlite"),
        pytest.param("text", 1, "VALIDATION_FAILED", id="text-file"),
        pytest.param("truncated_backup", 1, "VALIDATION_FAILED", id="truncated-backup"),
        pytest.param("real_backup", 0, "Restored", id="real-backup-control"),
    ],
)
def test_db_restore_validates_candidate_file(
    real_index_env: dict[str, Path],
    shape: str,
    expected_exit: int,
    expected_text: str,
):
    tmpdir = real_index_env["tmpdir"]
    index_db = real_index_env["index_db"]
    before_bytes = index_db.read_bytes()

    backup_file = tmpdir / "good-backup.db"
    backup_res = runner.invoke(app, ["db", "backup", "--output", str(backup_file)])
    assert backup_res.exit_code == 0, backup_res.output

    candidate = tmpdir / f"candidate-{shape}.db"
    if shape == "empty":
        candidate.write_bytes(b"")
    elif shape == "foreign_sqlite":
        conn = sqlite3.connect(str(candidate))
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.commit()
        conn.close()
    elif shape == "text":
        candidate.write_text("not a sqlite database\n", encoding="utf-8")
    elif shape == "truncated_backup":
        raw = backup_file.read_bytes()
        candidate.write_bytes(raw[: len(raw) // 2])
    elif shape == "real_backup":
        candidate.write_bytes(backup_file.read_bytes())

    result = runner.invoke(app, ["db", "restore", str(candidate), "--force"])
    assert result.exit_code == expected_exit, result.output
    assert expected_text in result.output, result.output

    if expected_exit != 0:
        assert index_db.read_bytes() == before_bytes
    else:
        assert index_db.read_bytes() == candidate.read_bytes()
