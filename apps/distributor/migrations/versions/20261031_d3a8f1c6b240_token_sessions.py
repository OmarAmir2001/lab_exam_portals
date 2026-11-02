"""sign-in with JWT: refresh rotation columns

Revision ID: d3a8f1c6b240
Revises: b7e2d94a1c60
Create Date: 2026-10-31 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d3a8f1c6b240"
down_revision: str | None = "b7e2d94a1c60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():  # ADD VALUE can't run inside a transaction
        op.execute("ALTER TYPE audit_action ADD VALUE IF NOT EXISTS 'refresh_token_reused'")
    op.add_column("sessions", sa.Column("previous_token_hash", sa.String(length=64), nullable=True))
    op.add_column("sessions", sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_sessions_previous_token_hash", "sessions", ["previous_token_hash"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_sessions_previous_token_hash", table_name="sessions")
    op.drop_column("sessions", "rotated_at")
    op.drop_column("sessions", "previous_token_hash")
