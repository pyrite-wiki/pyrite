"""entry.meta_state: what a row's meta-derived columns were computed from.

Revision ID: 014
Revises: 013
Create Date: 2026-12-19

Answers SQLite migration v31 (#2569). On a KB type that declares
``sources[].verified`` split, the source ``verified`` column is rebuilt from
``.kb/meta/``; ``meta_state`` records the ledger stat, the live ids that share
the ledger by case and the layout version it was computed from, so a sync
re-derives a row whose file did not change when those did. NULL on every
existing row: an opted-in row is re-derived once by the next sync.
"""

from collections.abc import Sequence

from pyrite.storage.alembic_chain import add_missing_columns

revision: str = "014"
down_revision: str = "013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

sqlite_versions = (31,)


def upgrade() -> None:
    add_missing_columns("entry", {"meta_state": "TEXT"})


def downgrade() -> None:
    pass
