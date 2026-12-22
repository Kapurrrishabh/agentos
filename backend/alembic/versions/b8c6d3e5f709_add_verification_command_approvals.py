"""add verification_command_approvals table (Stage 0.2, B-01 / G1-01)

Revision ID: b8c6d3e5f709
Revises: a7b5c2d4e608
Create Date: 2026-12-21

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b8c6d3e5f709"
down_revision: str | Sequence[str] | None = "a7b5c2d4e608"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Pure DDL for offline --sql compatibility.
    op.create_table(
        "verification_command_approvals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "approval_kind",
            sa.String(length=64),
            nullable=False,
            server_default="verification_command_execution",
        ),
        sa.Column("proposal_id", sa.String(length=36), nullable=True),
        sa.Column("task_id", sa.String(length=36), nullable=True),
        sa.Column("canonical_repo_root", sa.Text(), nullable=False),
        sa.Column("config_sources_json", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("config_sha256", sa.String(length=64), nullable=False),
        sa.Column("executable_path", sa.Text(), nullable=False),
        sa.Column("argv_redacted_preview", sa.Text(), nullable=False),
        sa.Column("canonical_working_dir", sa.Text(), nullable=False),
        sa.Column("scopes_json", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("command_binding_digest", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=30),
            nullable=False,
            server_default="PENDING",
        ),
        sa.Column("requested_by", sa.String(length=100), nullable=False, server_default="system"),
        sa.Column("approved_by", sa.String(length=100), nullable=True),
        sa.Column("revoked_by", sa.String(length=100), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_verification_cmd_approvals_digest_status",
        "verification_command_approvals",
        ["command_binding_digest", "status"],
    )
    op.create_index(
        "ix_verification_cmd_approvals_repo_status",
        "verification_command_approvals",
        ["canonical_repo_root", "status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_verification_cmd_approvals_repo_status",
        table_name="verification_command_approvals",
    )
    op.drop_index(
        "ix_verification_cmd_approvals_digest_status",
        table_name="verification_command_approvals",
    )
    op.drop_table("verification_command_approvals")
