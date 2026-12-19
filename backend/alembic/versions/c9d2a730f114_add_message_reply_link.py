"""add message reply link

Revision ID: c9d2a730f114
Revises: b7e1c9d4f602
Create Date: 2026-12-19

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c9d2a730f114"
down_revision: str | Sequence[str] | None = "b7e1c9d4f602"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("messages")}
    has_reply_foreign_key = any(
        foreign_key["constrained_columns"] == ["reply_to_message_id"]
        for foreign_key in inspector.get_foreign_keys("messages")
    )
    with op.batch_alter_table("messages") as batch_op:
        if "reply_to_message_id" not in columns:
            batch_op.add_column(
                sa.Column("reply_to_message_id", sa.String(length=36), nullable=True)
            )
        if "last_delivery_error" not in columns:
            batch_op.add_column(sa.Column("last_delivery_error", sa.Text(), nullable=True))
        if not has_reply_foreign_key:
            batch_op.create_foreign_key(
                "fk_messages_reply_to_message_id_messages",
                "messages",
                ["reply_to_message_id"],
                ["id"],
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("messages")}
    has_reply_foreign_key = any(
        foreign_key["constrained_columns"] == ["reply_to_message_id"]
        for foreign_key in inspector.get_foreign_keys("messages")
    )
    with op.batch_alter_table("messages") as batch_op:
        if has_reply_foreign_key:
            batch_op.drop_constraint("fk_messages_reply_to_message_id_messages", type_="foreignkey")
        if "last_delivery_error" in columns:
            batch_op.drop_column("last_delivery_error")
        if "reply_to_message_id" in columns:
            batch_op.drop_column("reply_to_message_id")
