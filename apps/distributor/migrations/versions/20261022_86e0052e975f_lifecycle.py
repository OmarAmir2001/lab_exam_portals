"""lifecycle: package questions link, retire questions, cancel and archive exams

Revision ID: 86e0052e975f
Revises: 8d2e4b1a9c07
Create Date: 2026-10-22 16:47:11.361868

Backfills from existing data: the link table from packages.question_refs, and exams.published_at
from the first "packages_published" audit entry (or now, for an exam that is published but has
no such entry). If a results file names a package that doesn't exist, the foreign key cannot be
added and the upgrade stops: that is data to look at, not to drop.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "86e0052e975f"
down_revision: str | None = "8d2e4b1a9c07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_AUDIT_ACTIONS = (
    "question_retired",
    "question_restored",
    "question_deleted",
    "exam_deleted",
    "exam_cancelled",
    "exam_archived",
    "exam_unarchived",
)


def upgrade() -> None:
    with op.get_context().autocommit_block():  # ADD VALUE can't run inside a transaction
        op.execute("ALTER TYPE exam_status ADD VALUE IF NOT EXISTS 'cancelled'")
        for value in NEW_AUDIT_ACTIONS:
            op.execute(f"ALTER TYPE audit_action ADD VALUE IF NOT EXISTS '{value}'")

    op.create_table(
        "package_questions",
        sa.Column("package_id", sa.String(length=32), nullable=False),
        sa.Column("question_id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["package_id"], ["packages.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["question_id", "version"],
            ["questions.id", "questions.version"],
            name="fk_package_questions_question",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("package_id", "question_id", "version"),
    )
    op.create_index(
        "ix_package_questions_question", "package_questions", ["question_id", "version"]
    )
    op.execute(
        """
        INSERT INTO package_questions (package_id, question_id, version)
        SELECT DISTINCT p.id, ref->>0, (ref->>1)::int
        FROM packages p, jsonb_array_elements(p.question_refs) AS ref
        """
    )

    op.add_column("exams", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("exams", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        """
        UPDATE exams e SET published_at = coalesce(
            (SELECT min(a.at) FROM audit_log a
             WHERE a.action = 'packages_published' AND a.details->>'exam_id' = e.id),
            CASE WHEN e.status = 'published' THEN now() END)
        """
    )
    op.add_column("questions", sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key(
        "fk_results_files_package",
        "results_files",
        "packages",
        ["package_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint("fk_results_files_package", "results_files", type_="foreignkey")
    op.drop_column("questions", "retired_at")
    op.drop_column("exams", "archived_at")
    op.drop_column("exams", "published_at")
    op.drop_index("ix_package_questions_question", table_name="package_questions")
    op.drop_table("package_questions")
    # Enum values stay (PostgreSQL can't drop them); an exam left 'cancelled' would need a manual
    # status change before downgrading.
