"""Tests for Phase 3c: Export-to-repo service."""

from unittest.mock import patch

import pytest

from pyrite.services.git_service import GitOutcome, GitService
from pyrite.config import KBConfig, KBType, PyriteConfig, Settings
from pyrite.services.export_service import ExportService
from pyrite.storage.database import PyriteDB


@pytest.fixture
def export_env(tmp_path):
    """Create a fresh DB + ExportService for each test."""
    tmpdir = tmp_path
    db_path = tmpdir / "index.db"
    kb_path = tmpdir / "kb"
    kb_path.mkdir()

    # Create a simple KB with entries
    (kb_path / "kb.yaml").write_text("name: test-kb\nkb_type: generic\n")
    (kb_path / "note").mkdir()
    (kb_path / "note" / "hello.md").write_text("---\ntitle: Hello\ntype: note\n---\nHello world")

    config = PyriteConfig(
        knowledge_bases=[
            KBConfig(name="test-kb", path=kb_path, kb_type=KBType.GENERIC),
        ],
        settings=Settings(index_path=db_path),
    )

    with PyriteDB(db_path) as db:
        # Index the entry
        from pyrite.storage.index import IndexManager

        idx = IndexManager(db, config)
        idx.sync_incremental("test-kb")

        service = ExportService(config, db)
        yield service, config, db, tmpdir


class _GitBoundary:
    """Stand-in for the network git boundary (clone and push) of an export.

    ``export_kb_to_repo`` writes into a ``TemporaryDirectory`` that is removed
    when it returns, so the exported files are snapshotted at commit time, the
    last moment the clone exists.
    """

    def __init__(self):
        self.clone_path = None
        self.committed_files = None

    def fake_clone(self, url, path, **kwargs):
        self.clone_path = path
        path.mkdir(parents=True, exist_ok=True)
        # Fake a git repo
        (path / ".git").mkdir()
        return GitOutcome(True, "OK", "Cloned")

    def fake_commit(self, path, message, **kwargs):
        assert path == self.clone_path
        self.committed_files = {
            p.relative_to(path).as_posix(): p.read_text(encoding="utf-8")
            for p in path.rglob("*")
            if p.is_file() and ".git" not in p.relative_to(path).parts
        }
        return (
            True,
            {"commit_hash": "abc123", "files_changed": 1, "files": [], "message": message},
        )


@pytest.fixture
def git_boundary():
    """Stub only GitService.clone/commit/push; ExportService itself runs for real."""
    boundary = _GitBoundary()
    with (
        patch.object(GitService, "clone", side_effect=boundary.fake_clone) as clone,
        patch.object(GitService, "commit", side_effect=boundary.fake_commit) as commit,
        patch.object(GitService, "push", return_value=GitOutcome(True, "PUSHED", "Pushed")) as push,
    ):
        boundary.clone = clone
        boundary.commit = commit
        boundary.push = push
        yield boundary


class TestExportKBToRepo:
    def test_export_returns_success(self, export_env, git_boundary):
        """export_kb_to_repo clones, exports, commits, pushes and reports success."""
        service, _, _, _ = export_env
        result = service.export_kb_to_repo("test-kb", "https://github.com/test/repo", branch="main")

        assert result["success"] is True
        assert result["entries_exported"] == 1
        assert result["commit_hash"] == "abc123"
        assert result["branch"] == "main"
        git_boundary.clone.assert_called_once()
        assert git_boundary.clone.call_args.args[0] == "https://github.com/test/repo"
        assert git_boundary.clone.call_args.kwargs["branch"] == "main"
        git_boundary.commit.assert_called_once()
        git_boundary.push.assert_called_once()
        assert git_boundary.push.call_args.kwargs["branch"] == "main"

    def test_export_nonexistent_kb(self, export_env):
        """Export of nonexistent KB should raise KBNotFoundError."""
        from pyrite.exceptions import KBNotFoundError

        service, _, _, _ = export_env
        with pytest.raises(KBNotFoundError):
            service.export_kb_to_repo("nonexistent", "https://github.com/test/repo")

    @patch("pyrite.services.git_service.GitService.push")
    @patch("pyrite.services.git_service.GitService.commit")
    @patch("pyrite.services.git_service.GitService.clone")
    def test_export_clone_failure(self, mock_clone, mock_commit, mock_push, export_env):
        """Export should return error if clone fails."""
        mock_clone.return_value = GitOutcome(False, "AUTH_REQUIRED", "auth error")
        service, _, _, _ = export_env
        result = service.export_kb_to_repo("test-kb", "https://github.com/test/repo")
        assert result["success"] is False
        assert "Clone failed" in result["error"]

    def test_export_subdirectory_naming(self, export_env, git_boundary):
        """Entries should be exported into kb_name/ subdirectory."""
        service, _, _, _ = export_env

        result = service.export_kb_to_repo("test-kb", "https://github.com/test/repo")

        assert result["success"] is True
        assert result["entries_exported"] == 1

        # Everything exported sits under test-kb/, and only there.
        committed = git_boundary.committed_files
        assert committed is not None, "commit was never reached"
        assert committed, "nothing was written into the clone"
        assert all(name.startswith("test-kb/") for name in committed), sorted(committed)

        # The KB's definition and its one entry were written under test-kb/.
        assert "test-kb/kb.yaml" in committed
        entry_files = [name for name in committed if name.startswith("test-kb/note/")]
        assert len(entry_files) == 1, sorted(committed)
        content = committed[entry_files[0]]
        assert "title: Hello" in content
        assert "type: note" in content
        assert "Hello world" in content
