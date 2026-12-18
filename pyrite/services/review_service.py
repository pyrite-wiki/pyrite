"""
Review Service

Manages QA review lifecycle: create reviews with content hashing,
check review currency against file state.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..config import PyriteConfig
from ..exceptions import EntryNotFoundError, EntryUnreadableError
from ..storage.database import PyriteDB
from ..storage.repository import KBRepository
from ..utils.kb_files import KBFileOutsideRootError, KBFiles

logger = logging.getLogger(__name__)


def _read_entry_file(root: Path, file_path: Path | str) -> bytes | None:
    """The entry file's bytes, read inside the KB at ``root``
    (``KBFiles.read_bytes``), or None: absent, or not the KB's (a link out of
    it, a file with more than one hard link). A review records, and its
    status compares, the blob hash of these bytes, and a hash of a file
    outside the KB is not the KB's to give."""
    try:
        return KBFiles(root).read_bytes(Path(file_path))
    except KBFileOutsideRootError:
        return None


class ReviewService:
    """Service for QA review operations."""

    def __init__(self, config: PyriteConfig, db: PyriteDB):
        self.config = config
        self.db = db

    def create_review(
        self,
        entry_id: str,
        kb_name: str,
        reviewer: str,
        reviewer_type: str,
        result: str,
        details: str | None = None,
    ) -> dict[str, Any]:
        """Create a review, computing content_hash from the file on disk."""
        from ..utils.hashing import git_blob_hash

        kb_config = self.config.require_kb(kb_name, db=self.db)  # the one resolver (#952)

        repo = KBRepository(kb_config)
        file_path = repo.find_file(entry_id)
        if not file_path:
            raise EntryNotFoundError(f"Entry not found on disk: {entry_id}")

        content = _read_entry_file(kb_config.path, file_path)
        if content is None:
            raise EntryNotFoundError(f"Entry not found on disk: {entry_id}")
        content_hash = git_blob_hash(content)

        return self.db.create_review(
            entry_id=entry_id,
            kb_name=kb_name,
            content_hash=content_hash,
            reviewer=reviewer,
            reviewer_type=reviewer_type,
            result=result,
            details=details,
        )

    def get_reviews(self, entry_id: str, kb_name: str, limit: int = 50) -> list[dict[str, Any]]:
        """Get reviews for an entry."""
        return self.db.get_reviews(entry_id, kb_name, limit=limit)

    def get_latest_review(self, entry_id: str, kb_name: str) -> dict[str, Any] | None:
        """Get the latest review for an entry."""
        return self.db.get_latest_review(entry_id, kb_name)

    def get_review(self, review_id: int) -> dict[str, Any] | None:
        """One review by id, or ``None``."""
        return self.db.get_review(review_id)

    def delete_review(self, review_id: int) -> bool:
        """Delete a review by id. True when a review was deleted."""
        return self.db.delete_review(review_id)

    def is_review_current(self, entry_id: str, kb_name: str) -> dict[str, Any]:
        """Check if the latest review is still current (file unchanged).

        Returns dict with ``current`` bool and ``review`` (latest review or None).
        """
        from ..utils.hashing import git_blob_hash

        review = self.db.get_latest_review(entry_id, kb_name)
        if not review:
            return {"current": False, "review": None}

        kb_config = self.config.get_kb(kb_name)
        if not kb_config:
            return {"current": False, "review": review}

        repo = KBRepository(kb_config)
        try:
            file_path = repo.find_file(entry_id)
        except EntryUnreadableError:
            return {"current": False, "review": review}
        if not file_path:
            return {"current": False, "review": review}

        content = _read_entry_file(kb_config.path, file_path)
        if content is None:
            return {"current": False, "review": review}
        current_hash = git_blob_hash(content)

        return {
            "current": current_hash == review["content_hash"],
            "review": review,
        }
