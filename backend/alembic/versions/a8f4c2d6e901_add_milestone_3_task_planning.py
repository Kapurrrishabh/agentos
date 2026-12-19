"""add milestone 3 task planning fields

Revision ID: a8f4c2d6e901
Revises: 63bc7714170a
Create Date: 2026-12-19

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a8f4c2d6e901"
down_revision: Union[str, Sequence[str], None] = "63bc7714170a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "tasks", sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column("tasks", sa.Column("error_message", sa.Text(), nullable=True))
    op.create_table(
        "task_checkpoints",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("checkpoint_type", sa.String(length=100), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("task_checkpoints")
    op.drop_column("tasks", "error_message")
    op.drop_column("tasks", "retry_count")
