"""lessons: short rules for free models, learned from what seniors corrected

Revision ID: f3c8a1d5b926
Revises: e2b7a9c4d815
Create Date: 2026-12-24

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f3c8a1d5b926"
down_revision: str | Sequence[str] | None = "e2b7a9c4d815"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "lessons",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=True),
        sa.Column("work", sa.String(length=20), nullable=False),
        sa.Column("rule", sa.String(length=200), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("seen", sa.Integer(), nullable=False),
        sa.Column("given", sa.Integer(), nullable=False),
        sa.Column("missed", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_lessons_project", "lessons", ["project_id", "state"])


def downgrade() -> None:
    op.drop_index("ix_lessons_project", table_name="lessons")
    op.drop_table("lessons")
