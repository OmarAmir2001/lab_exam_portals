"""lab last contact

Revision ID: f1c3a5e7b902
Revises: e5b2c7a9d013
Create Date: 2026-11-01 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f1c3a5e7b902"
down_revision: str | None = "e5b2c7a9d013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("labs", sa.Column("last_contact_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("labs", "last_contact_at")
