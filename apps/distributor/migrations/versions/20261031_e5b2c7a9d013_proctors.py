"""proctor accounts: role and lab assignments

Revision ID: e5b2c7a9d013
Revises: d3a8f1c6b240
Create Date: 2026-10-31 14:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5b2c7a9d013"
down_revision: str | None = "d3a8f1c6b240"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():  # ADD VALUE can't run inside a transaction
        op.execute("ALTER TYPE user_role ADD VALUE IF NOT EXISTS 'proctor'")
    op.create_table(
        "proctor_labs",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("lab_id", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(["lab_id"], ["labs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "lab_id"),
    )


def downgrade() -> None:
    op.drop_table("proctor_labs")
