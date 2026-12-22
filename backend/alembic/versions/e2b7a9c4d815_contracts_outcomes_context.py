"""task contracts, routing outcomes, ordered memory events, project issues, context records

Revision ID: e2b7a9c4d815
Revises: c9d7e4f6a810
Create Date: 2026-12-22

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e2b7a9c4d815"
down_revision: str | Sequence[str] | None = "c9d7e4f6a810"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("contract_json", sa.JSON(), nullable=True))
    op.add_column("routing_decisions", sa.Column("outcome_json", sa.JSON(), nullable=True))
    op.add_column("memory_outbox", sa.Column("event_key", sa.String(length=200), nullable=True))
    op.add_column("memory_outbox", sa.Column("sequence", sa.Integer(), nullable=True))
    op.create_index("uq_memory_outbox_event_key", "memory_outbox", ["event_key"], unique=True)
    op.create_index(
        "uq_memory_outbox_project_sequence",
        "memory_outbox",
        ["project_id", "sequence"],
        unique=True,
    )
    op.create_table(
        "project_issues",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=True),
        sa.Column("issue_key", sa.String(length=200), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column("severity", sa.String(length=20), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("files_json", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(length=30), nullable=False),
        sa.Column("fact_kind", sa.String(length=30), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=True),
        sa.Column("revision", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "issue_key", name="uq_project_issues_key"),
    )
    op.create_index("ix_project_issues_state", "project_issues", ["project_id", "state"])
    op.create_table(
        "context_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=True),
        sa.Column("worker", sa.String(length=200), nullable=False),
        sa.Column("context_revision", sa.Integer(), nullable=False),
        sa.Column("sources_json", sa.JSON(), nullable=False),
        sa.Column("omitted_json", sa.JSON(), nullable=False),
        sa.Column("bytes_loaded", sa.Integer(), nullable=False),
        sa.Column("estimated_tokens", sa.Integer(), nullable=False),
        sa.Column("full_context_tokens", sa.Integer(), nullable=True),
        sa.Column("graph_facts", sa.Integer(), nullable=False),
        sa.Column("cache_hit", sa.Boolean(), nullable=False),
        sa.Column("milliseconds", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_context_records_task", "context_records", ["task_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_context_records_task", table_name="context_records")
    op.drop_table("context_records")
    op.drop_index("ix_project_issues_state", table_name="project_issues")
    op.drop_table("project_issues")
    op.drop_index("uq_memory_outbox_project_sequence", table_name="memory_outbox")
    op.drop_index("uq_memory_outbox_event_key", table_name="memory_outbox")
    # Without batch mode, which has to read a live database, so that offline SQL works too.
    op.drop_column("memory_outbox", "sequence")
    op.drop_column("memory_outbox", "event_key")
    op.drop_column("routing_decisions", "outcome_json")
    op.drop_column("tasks", "contract_json")
