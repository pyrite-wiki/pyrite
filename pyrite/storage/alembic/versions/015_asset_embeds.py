"""Re-read entries with possible asset transclusions once on sync (#2595)."""

from alembic import op

from pyrite.storage.alembic_chain import ASSET_EMBED_REFRESH

revision = "015"
down_revision = "014"
sqlite_versions = (32,)


def upgrade() -> None:
    # Earlier revisions provide both tables. Share the SQLite refresh SQL
    # even on existing schemas, since column checks cannot detect stale links.
    # No guard is needed because clearing file_mtime_ns and file_size twice
    # costs at most one extra re-read of the affected files.
    op.execute(ASSET_EMBED_REFRESH)


def downgrade() -> None:
    pass
