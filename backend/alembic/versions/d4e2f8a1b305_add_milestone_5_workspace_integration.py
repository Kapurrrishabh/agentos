"""add milestone 5 workspace ownership, locks, and integration proposals

Revision ID: d4e2f8a1b305
Revises: c9d2a730f114
Create Date: 2026-12-19

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import context, op

revision: str = "d4e2f8a1b305"
down_revision: str | Sequence[str] | None = "c9d2a730f114"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if context.is_offline_mode():
        existing_tables: set[str] = set()
    else:
        bind = op.get_bind()
        inspector = sa.inspect(bind)
        existing_tables = set(inspector.get_table_names())

    if "file_ownerships" not in existing_tables:
        op.create_table(
            "file_ownerships",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("project_id", sa.String(length=36), nullable=False),
            sa.Column("workspace_id", sa.String(length=36), nullable=False),
            sa.Column("task_id", sa.String(length=36), nullable=False),
            sa.Column("session_id", sa.String(length=36), nullable=True),
            sa.Column("path_pattern", sa.Text(), nullable=False),
            sa.Column("normalized_path", sa.Text(), nullable=False),
            sa.Column("entry_kind", sa.String(length=20), nullable=False, server_default="file"),
            sa.Column("access_mode", sa.String(length=10), nullable=False, server_default="write"),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
            sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
            sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
            sa.ForeignKeyConstraint(["session_id"], ["sessions.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_file_ownerships_project_status", "file_ownerships", ["project_id", "status"]
        )
        op.create_index(
            "ix_file_ownerships_workspace_status", "file_ownerships", ["workspace_id", "status"]
        )
        op.create_index("ix_file_ownerships_task_status", "file_ownerships", ["task_id", "status"])

    if "workspace_locks" not in existing_tables:
        op.create_table(
            "workspace_locks",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("project_id", sa.String(length=36), nullable=False),
            sa.Column("workspace_id", sa.String(length=36), nullable=False),
            sa.Column("task_id", sa.String(length=36), nullable=False),
            sa.Column("session_id", sa.String(length=36), nullable=True),
            sa.Column("resource_path", sa.Text(), nullable=False),
            sa.Column("lock_type", sa.String(length=10), nullable=False, server_default="write"),
            sa.Column("lock_state", sa.String(length=20), nullable=False, server_default="active"),
            sa.Column("pid", sa.Integer(), nullable=True),
            sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("recovery_checkpoint_id", sa.String(length=36), nullable=True),
            sa.Column("metadata_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
            sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
            sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
            sa.ForeignKeyConstraint(["session_id"], ["sessions.id"]),
            sa.ForeignKeyConstraint(["recovery_checkpoint_id"], ["task_checkpoints.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_workspace_locks_project_resource_state",
            "workspace_locks",
            ["project_id", "resource_path", "lock_state"],
        )
        op.create_index(
            "ix_workspace_locks_workspace_state", "workspace_locks", ["workspace_id", "lock_state"]
        )
        op.create_index(
            "ix_workspace_locks_task_state", "workspace_locks", ["task_id", "lock_state"]
        )

    if "integration_proposals" not in existing_tables:
        op.create_table(
            "integration_proposals",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("project_id", sa.String(length=36), nullable=False),
            sa.Column("task_id", sa.String(length=36), nullable=False),
            sa.Column("workspace_id", sa.String(length=36), nullable=False),
            sa.Column("source_branch", sa.String(length=200), nullable=False),
            sa.Column("target_branch", sa.String(length=200), nullable=False),
            sa.Column("base_commit", sa.String(length=64), nullable=False),
            sa.Column("head_commit", sa.String(length=64), nullable=False),
            sa.Column("changed_files_json", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("diff_text", sa.Text(), nullable=False, server_default=""),
            sa.Column("diff_hash", sa.String(length=64), nullable=False),
            sa.Column("verification_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("conflicts_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("parent_proposal_id", sa.String(length=36), nullable=True),
            sa.Column("status", sa.String(length=30), nullable=False, server_default="CREATED"),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("approval_id", sa.String(length=36), nullable=True),
            sa.Column("approved_diff_hash", sa.String(length=64), nullable=True),
            sa.Column("approved_by", sa.String(length=100), nullable=True),
            sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("rejected_by", sa.String(length=100), nullable=True),
            sa.Column("rejected_reason", sa.Text(), nullable=True),
            sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("merge_commit", sa.String(length=64), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("merged_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
            sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
            sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
            sa.ForeignKeyConstraint(["parent_proposal_id"], ["integration_proposals.id"]),
            sa.ForeignKeyConstraint(["approval_id"], ["approvals.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_integration_proposals_project_status",
            "integration_proposals",
            ["project_id", "status"],
        )
        op.create_index(
            "ix_integration_proposals_task_status", "integration_proposals", ["task_id", "status"]
        )
        op.create_index(
            "ix_integration_proposals_workspace_status",
            "integration_proposals",
            ["workspace_id", "status"],
        )

    if "integration_checks" not in existing_tables:
        op.create_table(
            "integration_checks",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("proposal_id", sa.String(length=36), nullable=False),
            sa.Column("check_type", sa.String(length=50), nullable=False),
            sa.Column("command", sa.Text(), nullable=False),
            sa.Column("working_dir", sa.Text(), nullable=False),
            sa.Column("exit_code", sa.Integer(), nullable=True),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="not_run"),
            sa.Column("duration_seconds", sa.Float(), nullable=True),
            sa.Column("stdout", sa.Text(), nullable=False, server_default=""),
            sa.Column("stderr", sa.Text(), nullable=False, server_default=""),
            sa.Column("executed_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["proposal_id"], ["integration_proposals.id"], ondelete="CASCADE"
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_integration_checks_proposal_type",
            "integration_checks",
            ["proposal_id", "check_type"],
        )

    if "integration_approval_history" not in existing_tables:
        op.create_table(
            "integration_approval_history",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("proposal_id", sa.String(length=36), nullable=False),
            sa.Column("approval_id", sa.String(length=36), nullable=True),
            sa.Column("proposal_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("diff_hash", sa.String(length=64), nullable=False),
            sa.Column("action", sa.String(length=30), nullable=False),
            sa.Column("actor_type", sa.String(length=50), nullable=False, server_default="user"),
            sa.Column("actor_id", sa.String(length=100), nullable=True),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("metadata_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["proposal_id"], ["integration_proposals.id"], ondelete="CASCADE"
            ),
            sa.ForeignKeyConstraint(["approval_id"], ["approvals.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_integration_approval_history_proposal_created",
            "integration_approval_history",
            ["proposal_id", "created_at"],
        )


def downgrade() -> None:
    if context.is_offline_mode():
        existing_tables = {
            "integration_approval_history",
            "integration_checks",
            "integration_proposals",
            "workspace_locks",
            "file_ownerships",
        }
    else:
        bind = op.get_bind()
        inspector = sa.inspect(bind)
        existing_tables = set(inspector.get_table_names())

    for table in (
        "integration_approval_history",
        "integration_checks",
        "integration_proposals",
        "workspace_locks",
        "file_ownerships",
    ):
        if table in existing_tables:
            op.drop_table(table)
