"""Tests for pyrite index embed --format support (#1286)."""

import json
import pytest

from pyrite.config import KBConfig


def _make_world(cli_world, tmp_path):
    kb_path = tmp_path / "kb"
    kb_path.mkdir(exist_ok=True)
    (kb_path / "a.md").write_text("---\nid: a\ntitle: Doc A\ntype: note\n---\nBody text.\n")
    return cli_world(
        kbs=[KBConfig(name="kb", path=kb_path, kb_type="generic")],
        settings={"index_path": tmp_path / "index.db", "auto_embed": False},
    )


def test_index_embed_format_json_empty_index(cli_world, tmp_path):
    world = _make_world(cli_world, tmp_path)
    result = world.cli("index", "embed", "-k", "kb", "--format", "json")
    assert result.exit_code != 0
    data = json.loads(result.stdout)
    assert "error" in data


def test_index_embed_format_unknown(cli_world, tmp_path):
    world = _make_world(cli_world, tmp_path)
    result = world.cli("index", "embed", "-k", "kb", "--format", "csv")
    assert result.exit_code == 2
    assert "unknown format 'csv'; choose one of: rich, json, yaml" in result.output


def test_index_embed_format_json_success(cli_world, tmp_path, monkeypatch):
    import zlib
    import pyrite.services.embedding_service as es

    class _Vec(list):
        def tolist(self):
            return list(self)

    class _StubModel:
        def encode(self, text, **kwargs):
            if isinstance(text, list):
                return [self.encode(t) for t in text]
            vec = [0.05] * 384
            vec[zlib.crc32(text.encode()) % 384] += 0.001
            return _Vec(vec)

    world = _make_world(cli_world, tmp_path)
    from pyrite.storage.database import PyriteDB

    db = PyriteDB(tmp_path / "index.db")
    if not db.vec_available:
        db.close()
        pytest.skip("sqlite-vec not available")
    db.close()

    monkeypatch.setattr(es, "is_available", lambda: False)
    build_res = world.cli("index", "build", "-k", "kb")
    assert build_res.exit_code == 0, build_res.output

    monkeypatch.setattr(es, "is_available", lambda: True)
    monkeypatch.setattr(es, "_load_model", lambda name: _StubModel())
    monkeypatch.setattr(es, "_MODEL_CACHE", {})

    result = world.cli("index", "embed", "-k", "kb", "--format", "json")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["embedded"] == 1
    assert data["skipped"] == 0
    assert data["errors"] == 0
