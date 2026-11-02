"""exam lab added/removed audit actions

Revision ID: 5b8d1f3e6a20
Revises: c4a7e2f19d3b
Create Date: 2026-10-24 12:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "5b8d1f3e6a20"
down_revision: str | None = "c4a7e2f19d3b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Enum values are not detected by autogenerate; ADD VALUE must run outside a transaction.
    with op.get_context().autocommit_block():
        for value in ("exam_lab_added", "exam_lab_removed"):
            op.execute(f"ALTER TYPE audit_action ADD VALUE IF NOT EXISTS '{value}'")


def downgrade() -> None:
    # PostgreSQL cannot drop enum values; they stay (harmless: nothing writes them after a downgrade).
    pass
