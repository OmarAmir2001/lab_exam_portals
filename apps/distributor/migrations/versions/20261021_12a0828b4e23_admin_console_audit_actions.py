"""admin console audit actions

Revision ID: 12a0828b4e23
Revises: a5034e319244
Create Date: 2026-10-21 07:15:36.242712
"""

from collections.abc import Sequence

from alembic import op

revision: str = "12a0828b4e23"
down_revision: str | None = "a5034e319244"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


NEW_ACTIONS = (
    "user_created",
    "user_updated",
    "password_changed",
    "subject_created",
    "subject_owner_added",
    "subject_owner_removed",
    "lab_saved",
    "exam_created",
)


def upgrade() -> None:
    # Enum values are not detected by autogenerate; ADD VALUE must run outside a transaction.
    with op.get_context().autocommit_block():
        for value in NEW_ACTIONS:
            op.execute(f"ALTER TYPE audit_action ADD VALUE IF NOT EXISTS '{value}'")


def downgrade() -> None:
    # PostgreSQL cannot drop enum values; they stay (harmless: nothing writes them after a downgrade).
    pass
