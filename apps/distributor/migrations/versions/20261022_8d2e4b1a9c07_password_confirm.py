"""password confirm: session confirmed_at and audit actions

Revision ID: 8d2e4b1a9c07
Revises: 3f1c9e7a2b64
Create Date: 2026-10-22 14:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8d2e4b1a9c07"
down_revision: str | None = "3f1c9e7a2b64"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_ACTIONS = ("password_confirmed", "password_confirm_failed")


def upgrade() -> None:
    op.add_column("sessions", sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True))
    # Enum values are not detected by autogenerate; ADD VALUE must run outside a transaction.
    with op.get_context().autocommit_block():
        for value in NEW_ACTIONS:
            op.execute(f"ALTER TYPE audit_action ADD VALUE IF NOT EXISTS '{value}'")


def downgrade() -> None:
    op.drop_column("sessions", "confirmed_at")
    # PostgreSQL cannot drop enum values; they stay (harmless: nothing writes them after a downgrade).
