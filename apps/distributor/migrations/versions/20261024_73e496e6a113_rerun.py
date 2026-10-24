"""rerun: an exam can re-run another (make-up / re-sit); exam_updated audit action

Revision ID: 73e496e6a113
Revises: 5b8d1f3e6a20
Create Date: 2026-10-24 14:51:42.155256
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "73e496e6a113"
down_revision: str | None = "5b8d1f3e6a20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():  # ADD VALUE can't run inside a transaction
        op.execute("ALTER TYPE audit_action ADD VALUE IF NOT EXISTS 'exam_updated'")
    op.add_column("exams", sa.Column("rerun_of", sa.String(length=64), nullable=True))
    op.add_column(
        "exams",
        sa.Column(
            "avoid_previous_questions",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.create_foreign_key(
        "fk_exams_rerun_of", "exams", "exams", ["rerun_of"], ["id"], ondelete="SET NULL"
    )


def downgrade() -> None:
    op.drop_constraint("fk_exams_rerun_of", "exams", type_="foreignkey")
    op.drop_column("exams", "avoid_previous_questions")
    op.drop_column("exams", "rerun_of")
    # the 'exam_updated' enum value stays (PostgreSQL can't drop it; harmless)
