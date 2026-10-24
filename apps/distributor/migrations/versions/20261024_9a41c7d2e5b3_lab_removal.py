"""lab removal

Revision ID: 9a41c7d2e5b3
Revises: c0af997c8e51
Create Date: 2026-10-24 17:05:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9a41c7d2e5b3"
down_revision: str | None = "c0af997c8e51"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():  # ADD VALUE can't run inside a transaction
        op.execute("ALTER TYPE audit_action ADD VALUE IF NOT EXISTS 'lab_removed'")
        op.execute("ALTER TYPE audit_action ADD VALUE IF NOT EXISTS 'lab_restored'")
    op.add_column("labs", sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("labs", "removed_at")
