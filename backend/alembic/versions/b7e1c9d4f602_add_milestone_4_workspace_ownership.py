"""add milestone 4 workspace ownership

Revision ID: b7e1c9d4f602
Revises: a8f4c2d6e901
Create Date: 2026-12-19

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b7e1c9d4f602"
down_revision: Union[str, Sequence[str], None] = "a8f4c2d6e901"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column("file_ownership_json", sa.JSON(), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "file_ownership_json")
