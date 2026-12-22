"""add provider_credentials metadata table (no secrets stored in sqlite)

Revision ID: a7b5c2d4e608
Revises: f6a4b1c3d507
Create Date: 2026-12-20

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import context, op

revision: str = "a7b5c2d4e608"
down_revision: str | Sequence[str] | None = "f6a4b1c3d507"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if context.is_offline_mode():
        existing_tables: set[str] = set()
    else:
        bind = op.get_bind()
        inspector = sa.inspect(bind)
        existing_tables = set(inspector.get_table_names())

    if "provider_credentials" not in existing_tables:
        op.create_table(
            "provider_credentials",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("provider_type", sa.String(length=100), nullable=False),
            sa.Column("category", sa.String(length=40), nullable=False),
            sa.Column(
                "credential_name",
                sa.String(length=100),
                nullable=False,
                server_default="api_key",
            ),
            sa.Column("credential_ref", sa.String(length=255), nullable=False),
            sa.Column("auth_method", sa.String(length=60), nullable=False),
            sa.Column(
                "connection_status",
                sa.String(length=40),
                nullable=False,
                server_default="not_configured",
            ),
            sa.Column("account_ref", sa.String(length=200), nullable=True),
            sa.Column("rotation_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("metadata_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "provider_type",
                "credential_name",
                name="uq_provider_credentials_provider_name",
            ),
        )
        op.create_index(
            "ix_provider_credentials_category_status",
            "provider_credentials",
            ["category", "connection_status"],
        )


def downgrade() -> None:
    if context.is_offline_mode():
        op.drop_index(
            "ix_provider_credentials_category_status",
            table_name="provider_credentials",
        )
        op.drop_table("provider_credentials")
        return
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    if "provider_credentials" in existing_tables:
        existing_indexes = {
            idx["name"] for idx in inspector.get_indexes("provider_credentials")
        }
        if "ix_provider_credentials_category_status" in existing_indexes:
            op.drop_index(
                "ix_provider_credentials_category_status",
                table_name="provider_credentials",
            )
        op.drop_table("provider_credentials")
