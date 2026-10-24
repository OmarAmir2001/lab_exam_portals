"""results exported audit action

Revision ID: 3f1c9e7a2b64
Revises: 12a0828b4e23
Create Date: 2026-10-22 08:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "3f1c9e7a2b64"
down_revision: str | None = "12a0828b4e23"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Enum values are not detected by autogenerate; ADD VALUE must run outside a transaction.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE audit_action ADD VALUE IF NOT EXISTS 'results_exported'")


def downgrade() -> None:
    # PostgreSQL cannot drop enum values; it stays (harmless: nothing writes it after a downgrade).
    pass
