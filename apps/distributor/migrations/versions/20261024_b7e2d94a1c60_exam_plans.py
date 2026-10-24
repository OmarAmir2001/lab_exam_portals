"""exam plans (the exam engine)

Revision ID: b7e2d94a1c60
Revises: 9a41c7d2e5b3
Create Date: 2026-10-24 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b7e2d94a1c60"
down_revision: str | None = "9a41c7d2e5b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():  # ADD VALUE can't run inside a transaction
        op.execute("ALTER TYPE audit_action ADD VALUE IF NOT EXISTS 'exam_plan_uploaded'")
        op.execute("ALTER TYPE audit_action ADD VALUE IF NOT EXISTS 'exam_plan_applied'")
    op.create_table(
        "exam_plans",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("filename", sa.String(length=200), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("uploaded_by", sa.String(length=64), nullable=False),
        sa.Column(
            "uploaded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("check_report", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("apply_report", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_exam_plans_uploaded_at", "exam_plans", ["uploaded_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_exam_plans_uploaded_at", table_name="exam_plans")
    op.drop_table("exam_plans")
