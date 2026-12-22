"""add milestone 6 inference worker pool, model registry, and routing

Revision ID: e5f3a9b2c406
Revises: d4e2f8a1b305
Create Date: 2026-12-19

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import context, op

revision: str = "e5f3a9b2c406"
down_revision: str | Sequence[str] | None = "d4e2f8a1b305"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if context.is_offline_mode():
        existing_tables: set[str] = set()
    else:
        bind = op.get_bind()
        inspector = sa.inspect(bind)
        existing_tables = set(inspector.get_table_names())

    if "model_profiles" not in existing_tables:
        op.create_table(
            "model_profiles",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("provider_id", sa.String(length=36), nullable=False),
            sa.Column("model_id", sa.String(length=200), nullable=False),
            sa.Column("display_name", sa.String(length=200), nullable=False),
            sa.Column("capabilities_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("context_limit", sa.Integer(), nullable=True),
            sa.Column("max_output", sa.Integer(), nullable=True),
            sa.Column(
                "execution_location", sa.String(length=20), nullable=False, server_default="hosted"
            ),
            sa.Column(
                "cost_classification",
                sa.String(length=30),
                nullable=False,
                server_default="unknown",
            ),
            sa.Column(
                "privacy_tier", sa.String(length=20), nullable=False, server_default="hosted"
            ),
            sa.Column("parameter_size", sa.String(length=50), nullable=True),
            sa.Column("size_bytes", sa.Integer(), nullable=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["provider_id"], ["providers.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("provider_id", "model_id", name="uq_model_profiles_provider_model"),
        )
        op.create_index(
            "ix_model_profiles_provider_enabled", "model_profiles", ["provider_id", "enabled"]
        )

    if "worker_runs" not in existing_tables:
        op.create_table(
            "worker_runs",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("task_id", sa.String(length=36), nullable=True),
            sa.Column("model_profile_id", sa.String(length=36), nullable=True),
            sa.Column("provider_id", sa.String(length=36), nullable=True),
            sa.Column("provider_type", sa.String(length=100), nullable=False),
            sa.Column("model_id", sa.String(length=200), nullable=False),
            sa.Column("request_id", sa.String(length=64), nullable=False),
            sa.Column(
                "routing_mode", sa.String(length=30), nullable=False, server_default="balanced"
            ),
            sa.Column(
                "execution_status", sa.String(length=30), nullable=False, server_default="queued"
            ),
            sa.Column("prompt_tokens", sa.Integer(), nullable=True),
            sa.Column("completion_tokens", sa.Integer(), nullable=True),
            sa.Column("total_tokens", sa.Integer(), nullable=True),
            sa.Column("estimated_cost", sa.Float(), nullable=True),
            sa.Column("actual_cost", sa.Float(), nullable=True),
            sa.Column(
                "usage_confidence", sa.String(length=20), nullable=False, server_default="UNKNOWN"
            ),
            sa.Column("duration_seconds", sa.Float(), nullable=True),
            sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("error_code", sa.String(length=100), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
            sa.ForeignKeyConstraint(["model_profile_id"], ["model_profiles.id"]),
            sa.ForeignKeyConstraint(["provider_id"], ["providers.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("request_id"),
        )
        op.create_index(
            "ix_worker_runs_task_status", "worker_runs", ["task_id", "execution_status"]
        )
        op.create_index(
            "ix_worker_runs_provider_status",
            "worker_runs",
            ["provider_type", "execution_status"],
        )

    if "rate_limit_events" not in existing_tables:
        op.create_table(
            "rate_limit_events",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("provider_id", sa.String(length=36), nullable=True),
            sa.Column("model_profile_id", sa.String(length=36), nullable=True),
            sa.Column("provider_type", sa.String(length=100), nullable=False),
            sa.Column("model_id", sa.String(length=200), nullable=True),
            sa.Column("limit_type", sa.String(length=30), nullable=False, server_default="unknown"),
            sa.Column("response_code", sa.Integer(), nullable=True),
            sa.Column("retry_after_seconds", sa.Float(), nullable=True),
            sa.Column("snapshot_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["provider_id"], ["providers.id"]),
            sa.ForeignKeyConstraint(["model_profile_id"], ["model_profiles.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_rate_limit_events_provider_observed",
            "rate_limit_events",
            ["provider_type", "observed_at"],
        )

    if "routing_decisions" not in existing_tables:
        op.create_table(
            "routing_decisions",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("task_id", sa.String(length=36), nullable=True),
            sa.Column("request_id", sa.String(length=64), nullable=True),
            sa.Column(
                "routing_mode", sa.String(length=30), nullable=False, server_default="balanced"
            ),
            sa.Column("selected_provider", sa.String(length=100), nullable=True),
            sa.Column("selected_model", sa.String(length=200), nullable=True),
            sa.Column("ranking_json", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("excluded_json", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("selection_reason", sa.Text(), nullable=False, server_default=""),
            sa.Column("estimated_cost", sa.Float(), nullable=True),
            sa.Column("actual_cost", sa.Float(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_routing_decisions_task_created", "routing_decisions", ["task_id", "created_at"]
        )

    if "model_usage_snapshots" not in existing_tables:
        op.create_table(
            "model_usage_snapshots",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("provider_id", sa.String(length=36), nullable=True),
            sa.Column("model_profile_id", sa.String(length=36), nullable=True),
            sa.Column("provider_type", sa.String(length=100), nullable=False),
            sa.Column("model_id", sa.String(length=200), nullable=True),
            sa.Column("usage_source", sa.String(length=100), nullable=False),
            sa.Column("confidence", sa.String(length=20), nullable=False, server_default="UNKNOWN"),
            sa.Column("usage_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["provider_id"], ["providers.id"]),
            sa.ForeignKeyConstraint(["model_profile_id"], ["model_profiles.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_model_usage_snapshots_provider_observed",
            "model_usage_snapshots",
            ["provider_type", "observed_at"],
        )


def downgrade() -> None:
    if context.is_offline_mode():
        existing_tables = {
            "model_usage_snapshots",
            "routing_decisions",
            "rate_limit_events",
            "worker_runs",
            "model_profiles",
        }
    else:
        bind = op.get_bind()
        inspector = sa.inspect(bind)
        existing_tables = set(inspector.get_table_names())

    for table in (
        "model_usage_snapshots",
        "routing_decisions",
        "rate_limit_events",
        "worker_runs",
        "model_profiles",
    ):
        if table in existing_tables:
            op.drop_table(table)
