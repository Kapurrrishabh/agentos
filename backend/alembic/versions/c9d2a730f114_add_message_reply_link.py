"""add message reply link

Revision ID: c9d2a730f114
Revises: b7e1c9d4f602
Create Date: 2026-12-19

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import context, op

revision: str = "c9d2a730f114"
down_revision: str | Sequence[str] | None = "b7e1c9d4f602"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _offline_messages_table(*, include_new_cols: bool = False) -> sa.Table:
    cols = [
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=True),
        sa.Column("from_session_id", sa.String(length=36), nullable=False),
        sa.Column("to_session_id", sa.String(length=36), nullable=False),
        sa.Column("message_type", sa.String(length=100), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("delivery_status", sa.String(length=30), nullable=False),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
    ]
    if include_new_cols:
        cols.extend(
            [
                sa.Column("reply_to_message_id", sa.String(length=36), nullable=True),
                sa.Column("last_delivery_error", sa.Text(), nullable=True),
            ]
        )
    fks = [
        sa.ForeignKeyConstraint(["from_session_id"], ["sessions.id"]),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
        sa.ForeignKeyConstraint(["to_session_id"], ["sessions.id"]),
        sa.PrimaryKeyConstraint("id"),
    ]
    if include_new_cols:
        fks.append(
            sa.ForeignKeyConstraint(
                ["reply_to_message_id"],
                ["messages.id"],
                name="fk_messages_reply_to_message_id_messages",
            )
        )
    return sa.Table("messages", sa.MetaData(), *cols, *fks)


def upgrade() -> None:
    copy_from = None
    if context.is_offline_mode():
        columns: set[str] = set()
        has_reply_foreign_key = False
        copy_from = _offline_messages_table(include_new_cols=False)
    else:
        bind = op.get_bind()
        inspector = sa.inspect(bind)
        columns = {column["name"] for column in inspector.get_columns("messages")}
        has_reply_foreign_key = any(
            foreign_key["constrained_columns"] == ["reply_to_message_id"]
            for foreign_key in inspector.get_foreign_keys("messages")
        )
    with op.batch_alter_table("messages", copy_from=copy_from) as batch_op:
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
    copy_from = None
    if context.is_offline_mode():
        columns = {"reply_to_message_id", "last_delivery_error"}
        has_reply_foreign_key = True
        copy_from = _offline_messages_table(include_new_cols=True)
    else:
        bind = op.get_bind()
        inspector = sa.inspect(bind)
        columns = {column["name"] for column in inspector.get_columns("messages")}
        has_reply_foreign_key = any(
            foreign_key["constrained_columns"] == ["reply_to_message_id"]
            for foreign_key in inspector.get_foreign_keys("messages")
        )
    with op.batch_alter_table("messages", copy_from=copy_from) as batch_op:
        if has_reply_foreign_key:
            batch_op.drop_constraint("fk_messages_reply_to_message_id_messages", type_="foreignkey")
        if "last_delivery_error" in columns:
            batch_op.drop_column("last_delivery_error")
        if "reply_to_message_id" in columns:
            batch_op.drop_column("reply_to_message_id")
