"""add v3 model eligibility, graph sync state, memory proposals, and outbox

Revision ID: f6a4b1c3d507
Revises: e5f3a9b2c406
Create Date: 2026-12-19

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import context, op

revision: str = "f6a4b1c3d507"
down_revision: str | Sequence[str] | None = "e5f3a9b2c406"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if context.is_offline_mode():
        existing_tables: set[str] = set()
    else:
        bind = op.get_bind()
        inspector = sa.inspect(bind)
        existing_tables = set(inspector.get_table_names())

    if "model_eligibilities" not in existing_tables:
        op.create_table(
            "model_eligibilities",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("provider_type", sa.String(length=100), nullable=False),
            sa.Column("model_id", sa.String(length=200), nullable=False),
            sa.Column("account_ref", sa.String(length=200), nullable=True),
            sa.Column("status", sa.String(length=40), nullable=False, server_default="UNKNOWN"),
            sa.Column("evidence_url", sa.Text(), nullable=True),
            sa.Column("conditions_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("confidence", sa.String(length=20), nullable=False, server_default="UNKNOWN"),
            sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "provider_type", "model_id", name="uq_model_eligibilities_provider_model"
            ),
        )
        op.create_index("ix_model_eligibilities_status", "model_eligibilities", ["status"])

    if "memory_proposals" not in existing_tables:
        op.create_table(
            "memory_proposals",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("project_id", sa.String(length=36), nullable=False),
            sa.Column("task_id", sa.String(length=36), nullable=True),
            sa.Column("session_id", sa.String(length=36), nullable=True),
            sa.Column("worker_run_id", sa.String(length=64), nullable=True),
            sa.Column("target_file", sa.Text(), nullable=False),
            sa.Column("proposal_file", sa.Text(), nullable=True),
            sa.Column("base_revision", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("expected_hash", sa.String(length=64), nullable=True),
            sa.Column("proposed_content", sa.Text(), nullable=False),
            sa.Column("evidence", sa.Text(), nullable=False, server_default=""),
            sa.Column(
                "confidence", sa.String(length=20), nullable=False, server_default="OBSERVED"
            ),
            sa.Column("status", sa.String(length=30), nullable=False, server_default="pending"),
            sa.Column("rejection_reason", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
            sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
            sa.ForeignKeyConstraint(["session_id"], ["sessions.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_memory_proposals_project_status", "memory_proposals", ["project_id", "status"]
        )
        op.create_index("ix_memory_proposals_task", "memory_proposals", ["task_id"])

    if "memory_outbox" not in existing_tables:
        op.create_table(
            "memory_outbox",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("project_id", sa.String(length=36), nullable=False),
            sa.Column("event_type", sa.String(length=100), nullable=False),
            sa.Column("source_record_type", sa.String(length=100), nullable=False),
            sa.Column("source_record_id", sa.String(length=64), nullable=False),
            sa.Column(
                "target_projection", sa.String(length=50), nullable=False, server_default="both"
            ),
            sa.Column("payload_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column(
                "projection_state", sa.String(length=30), nullable=False, server_default="pending"
            ),
            sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_memory_outbox_project_state", "memory_outbox", ["project_id", "projection_state"]
        )

    if "graph_sync_states" not in existing_tables:
        op.create_table(
            "graph_sync_states",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("project_id", sa.String(length=36), nullable=False),
            sa.Column("indexed_revision", sa.Integer(), nullable=False, server_default="0"),
            sa.Column(
                "graph_version", sa.String(length=50), nullable=False, server_default="0.23.1"
            ),
            sa.Column("source_hash", sa.String(length=64), nullable=True),
            sa.Column("node_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("edge_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_successful_index", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "pending_sync_state", sa.String(length=30), nullable=False, server_default="idle"
            ),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("project_id", name="uq_graph_sync_states_project"),
        )


def downgrade() -> None:
    if context.is_offline_mode():
        existing_tables = {
            "graph_sync_states",
            "memory_outbox",
            "memory_proposals",
            "model_eligibilities",
        }
    else:
        bind = op.get_bind()
        inspector = sa.inspect(bind)
        existing_tables = set(inspector.get_table_names())

    for table in (
        "graph_sync_states",
        "memory_outbox",
        "memory_proposals",
        "model_eligibilities",
    ):
        if table in existing_tables:
            op.drop_table(table)
