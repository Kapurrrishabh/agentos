import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_uuid() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class TaskStatus(enum.StrEnum):
    CREATED = "CREATED"
    PLANNED = "PLANNED"
    READY = "READY"
    QUEUED = "QUEUED"
    ASSIGNED = "ASSIGNED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    INTERRUPTED = "INTERRUPTED"
    BLOCKED = "BLOCKED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    RETRY_PENDING = "RETRY_PENDING"


class ProviderHealth(enum.StrEnum):
    UNKNOWN = "UNKNOWN"
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    OFFLINE = "OFFLINE"


class AuthenticationStatus(enum.StrEnum):
    UNKNOWN = "UNKNOWN"
    AUTHENTICATED = "AUTHENTICATED"
    UNAUTHENTICATED = "UNAUTHENTICATED"


class SessionStatus(enum.StrEnum):
    CREATED = "created"
    RUNNING = "running"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    ORPHANED = "orphaned"


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    root_path: Mapped[str] = mapped_column(Text, nullable=False)
    repository_url: Mapped[str | None] = mapped_column(Text)
    default_branch: Mapped[str] = mapped_column(String(200), default="main")
    project_summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class Provider(Base):
    __tablename__ = "providers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    provider_type: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    executable_path: Mapped[str | None] = mapped_column(Text)
    health_status: Mapped[str] = mapped_column(String(30), default=ProviderHealth.UNKNOWN.value)
    authentication_status: Mapped[str] = mapped_column(
        String(30), default=AuthenticationStatus.UNKNOWN.value
    )
    capabilities_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    concurrency_limit: Mapped[int] = mapped_column(Integer, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_health_check: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ProviderUsage(Base):
    __tablename__ = "provider_usage"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    provider_id: Mapped[str] = mapped_column(ForeignKey("providers.id"), nullable=False)
    usage_source: Mapped[str] = mapped_column(String(100), nullable=False)
    usage_value: Mapped[str | None] = mapped_column(Text)
    quota_remaining: Mapped[int | None] = mapped_column(Integer)
    quota_confidence: Mapped[str] = mapped_column(String(30), default="UNKNOWN")
    quota_status: Mapped[str] = mapped_column(String(30), default="UNKNOWN")
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Agent(Base):
    __tablename__ = "agents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    logical_role: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    provider_preference: Mapped[str | None] = mapped_column(String(100))
    capability_profile: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    system_instructions: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    parent_task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    role_required: Mapped[str] = mapped_column(String(100), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    complexity: Mapped[str] = mapped_column(String(30), default="medium")
    status: Mapped[str] = mapped_column(String(30), default=TaskStatus.CREATED.value)
    assigned_agent_id: Mapped[str | None] = mapped_column(ForeignKey("agents.id"))
    assigned_provider_id: Mapped[str | None] = mapped_column(ForeignKey("providers.id"))
    workspace_id: Mapped[str | None] = mapped_column(String(36))
    acceptance_criteria: Mapped[list[str]] = mapped_column(JSON, default=list)
    # What the step needs; see ``app.orchestration.contract.TaskContract``.
    contract_json: Mapped[dict[str, object] | None] = mapped_column(JSON)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TaskDependency(Base):
    __tablename__ = "task_dependencies"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), nullable=False)
    depends_on_task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), nullable=False)
    dependency_type: Mapped[str] = mapped_column(String(50), default="required")


class TaskCheckpoint(Base):
    __tablename__ = "task_checkpoints"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False)
    checkpoint_type: Mapped[str] = mapped_column(String(100), nullable=False)
    payload_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Session(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        UniqueConstraint("provider_id", "provider_session_id", name="uq_session_provider_session"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), nullable=False)
    provider_id: Mapped[str] = mapped_column(ForeignKey("providers.id"), nullable=False)
    provider_session_id: Mapped[str | None] = mapped_column(String(200))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    workspace_id: Mapped[str | None] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(30), default=SessionStatus.CREATED.value)
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    from_session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), nullable=False)
    to_session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), nullable=False)
    message_type: Mapped[str] = mapped_column(String(100), nullable=False)
    payload_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    reply_to_message_id: Mapped[str | None] = mapped_column(ForeignKey("messages.id"))
    delivery_status: Mapped[str] = mapped_column(String(30), default="pending")
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    last_delivery_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProviderTurn(Base):
    __tablename__ = "provider_turns"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), nullable=False)
    provider_turn_id: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(30), default="created")
    final_output: Mapped[str | None] = mapped_column(Text)
    usage_json: Mapped[dict[str, object] | None] = mapped_column(JSON)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProviderEvent(Base):
    __tablename__ = "provider_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    provider_id: Mapped[str] = mapped_column(ForeignKey("providers.id"), nullable=False)
    session_id: Mapped[str | None] = mapped_column(ForeignKey("sessions.id"))
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    payload_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    event_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    branch_name: Mapped[str] = mapped_column(String(200), nullable=False)
    worktree_path: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="created")
    file_ownership_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    cleaned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), nullable=False)
    session_id: Mapped[str | None] = mapped_column(ForeignKey("sessions.id"))
    action_type: Mapped[str] = mapped_column(String(100), nullable=False)
    action_description: Mapped[str] = mapped_column(Text, nullable=False)
    approval_status: Mapped[str] = mapped_column(String(30), default="pending")
    risk_classification: Mapped[str] = mapped_column(String(30), default="medium")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[str | None] = mapped_column(String(100))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Artifact(Base):
    __tablename__ = "artifacts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    session_id: Mapped[str | None] = mapped_column(ForeignKey("sessions.id"))
    artifact_type: Mapped[str] = mapped_column(String(100), nullable=False)
    file_path: Mapped[str | None] = mapped_column(Text)
    checksum: Mapped[str | None] = mapped_column(String(128))
    metadata_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    actor_type: Mapped[str] = mapped_column(String(50), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(36))
    action: Mapped[str] = mapped_column(String(200), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(36), nullable=False)
    result: Mapped[str] = mapped_column(String(50), nullable=False)
    metadata_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ProposalStatus(enum.StrEnum):
    CREATED = "CREATED"
    VALIDATING = "VALIDATING"
    CHECKS_FAILED = "CHECKS_FAILED"
    READY_FOR_REVIEW = "READY_FOR_REVIEW"
    REJECTED = "REJECTED"
    APPROVED = "APPROVED"
    PREFLIGHT_FAILED = "PREFLIGHT_FAILED"
    MERGE_IN_PROGRESS = "MERGE_IN_PROGRESS"
    MERGED = "MERGED"
    MERGE_FAILED = "MERGE_FAILED"
    CANCELLED = "CANCELLED"


class FileOwnership(Base):
    __tablename__ = "file_ownerships"
    __table_args__ = (
        Index("ix_file_ownerships_project_status", "project_id", "status"),
        Index("ix_file_ownerships_workspace_status", "workspace_id", "status"),
        Index("ix_file_ownerships_task_status", "task_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), nullable=False)
    session_id: Mapped[str | None] = mapped_column(ForeignKey("sessions.id"))
    path_pattern: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_path: Mapped[str] = mapped_column(Text, nullable=False)
    entry_kind: Mapped[str] = mapped_column(String(20), nullable=False, default="file")
    access_mode: Mapped[str] = mapped_column(String(10), nullable=False, default="write")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class WorkspaceLock(Base):
    __tablename__ = "workspace_locks"
    __table_args__ = (
        Index(
            "ix_workspace_locks_project_resource_state", "project_id", "resource_path", "lock_state"
        ),
        Index("ix_workspace_locks_workspace_state", "workspace_id", "lock_state"),
        Index("ix_workspace_locks_task_state", "task_id", "lock_state"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), nullable=False)
    session_id: Mapped[str | None] = mapped_column(ForeignKey("sessions.id"))
    resource_path: Mapped[str] = mapped_column(Text, nullable=False)
    lock_type: Mapped[str] = mapped_column(String(10), nullable=False, default="write")
    lock_state: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    pid: Mapped[int | None] = mapped_column(Integer)
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recovery_checkpoint_id: Mapped[str | None] = mapped_column(ForeignKey("task_checkpoints.id"))
    metadata_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)


class IntegrationProposal(Base):
    __tablename__ = "integration_proposals"
    __table_args__ = (
        Index("ix_integration_proposals_project_status", "project_id", "status"),
        Index("ix_integration_proposals_task_status", "task_id", "status"),
        Index("ix_integration_proposals_workspace_status", "workspace_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), nullable=False)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False)
    source_branch: Mapped[str] = mapped_column(String(200), nullable=False)
    target_branch: Mapped[str] = mapped_column(String(200), nullable=False)
    base_commit: Mapped[str] = mapped_column(String(64), nullable=False)
    head_commit: Mapped[str] = mapped_column(String(64), nullable=False)
    changed_files_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    diff_text: Mapped[str] = mapped_column(Text, default="")
    diff_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    verification_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    conflicts_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    parent_proposal_id: Mapped[str | None] = mapped_column(ForeignKey("integration_proposals.id"))
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default=ProposalStatus.CREATED.value
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    approval_id: Mapped[str | None] = mapped_column(ForeignKey("approvals.id"))
    approved_diff_hash: Mapped[str | None] = mapped_column(String(64))
    approved_by: Mapped[str | None] = mapped_column(String(100))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_by: Mapped[str | None] = mapped_column(String(100))
    rejected_reason: Mapped[str | None] = mapped_column(Text)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    merge_commit: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )
    merged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IntegrationCheck(Base):
    __tablename__ = "integration_checks"
    __table_args__ = (Index("ix_integration_checks_proposal_type", "proposal_id", "check_type"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    proposal_id: Mapped[str] = mapped_column(
        ForeignKey("integration_proposals.id", ondelete="CASCADE"), nullable=False
    )
    check_type: Mapped[str] = mapped_column(String(50), nullable=False)
    command: Mapped[str] = mapped_column(Text, nullable=False)
    working_dir: Mapped[str] = mapped_column(Text, nullable=False)
    exit_code: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="not_run")
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    stdout: Mapped[str] = mapped_column(Text, default="")
    stderr: Mapped[str] = mapped_column(Text, default="")
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class IntegrationApprovalHistory(Base):
    __tablename__ = "integration_approval_history"
    __table_args__ = (
        Index("ix_integration_approval_history_proposal_created", "proposal_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    proposal_id: Mapped[str] = mapped_column(
        ForeignKey("integration_proposals.id", ondelete="CASCADE"), nullable=False
    )
    approval_id: Mapped[str | None] = mapped_column(ForeignKey("approvals.id"))
    proposal_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    diff_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(50), nullable=False, default="user")
    actor_id: Mapped[str | None] = mapped_column(String(100))
    reason: Mapped[str | None] = mapped_column(Text)
    metadata_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ModelProfile(Base):
    __tablename__ = "model_profiles"
    __table_args__ = (
        UniqueConstraint("provider_id", "model_id", name="uq_model_profiles_provider_model"),
        Index("ix_model_profiles_provider_enabled", "provider_id", "enabled"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    provider_id: Mapped[str] = mapped_column(ForeignKey("providers.id"), nullable=False)
    model_id: Mapped[str] = mapped_column(String(200), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    capabilities_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    context_limit: Mapped[int | None] = mapped_column(Integer)
    max_output: Mapped[int | None] = mapped_column(Integer)
    execution_location: Mapped[str] = mapped_column(String(20), nullable=False, default="hosted")
    cost_classification: Mapped[str] = mapped_column(String(30), nullable=False, default="unknown")
    privacy_tier: Mapped[str] = mapped_column(String(20), nullable=False, default="hosted")
    parameter_size: Mapped[str | None] = mapped_column(String(50))
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class WorkerRun(Base):
    __tablename__ = "worker_runs"
    __table_args__ = (
        Index("ix_worker_runs_task_status", "task_id", "execution_status"),
        Index("ix_worker_runs_provider_status", "provider_type", "execution_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    model_profile_id: Mapped[str | None] = mapped_column(ForeignKey("model_profiles.id"))
    provider_id: Mapped[str | None] = mapped_column(ForeignKey("providers.id"))
    provider_type: Mapped[str] = mapped_column(String(100), nullable=False)
    model_id: Mapped[str] = mapped_column(String(200), nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    routing_mode: Mapped[str] = mapped_column(String(30), nullable=False, default="balanced")
    execution_status: Mapped[str] = mapped_column(String(30), nullable=False, default="queued")
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    total_tokens: Mapped[int | None] = mapped_column(Integer)
    estimated_cost: Mapped[float | None] = mapped_column(Float)
    actual_cost: Mapped[float | None] = mapped_column(Float)
    usage_confidence: Mapped[str] = mapped_column(String(20), nullable=False, default="UNKNOWN")
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(100))
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class RateLimitEvent(Base):
    __tablename__ = "rate_limit_events"
    __table_args__ = (
        Index("ix_rate_limit_events_provider_observed", "provider_type", "observed_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    provider_id: Mapped[str | None] = mapped_column(ForeignKey("providers.id"))
    model_profile_id: Mapped[str | None] = mapped_column(ForeignKey("model_profiles.id"))
    provider_type: Mapped[str] = mapped_column(String(100), nullable=False)
    model_id: Mapped[str | None] = mapped_column(String(200))
    limit_type: Mapped[str] = mapped_column(String(30), nullable=False, default="unknown")
    response_code: Mapped[int | None] = mapped_column(Integer)
    retry_after_seconds: Mapped[float | None] = mapped_column(Float)
    snapshot_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class RoutingDecision(Base):
    __tablename__ = "routing_decisions"
    __table_args__ = (Index("ix_routing_decisions_task_created", "task_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    request_id: Mapped[str | None] = mapped_column(String(64))
    routing_mode: Mapped[str] = mapped_column(String(30), nullable=False, default="balanced")
    selected_provider: Mapped[str | None] = mapped_column(String(100))
    selected_model: Mapped[str | None] = mapped_column(String(200))
    ranking_json: Mapped[list[dict[str, object]]] = mapped_column(JSON, default=list)
    excluded_json: Mapped[list[dict[str, object]]] = mapped_column(JSON, default=list)
    selection_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    estimated_cost: Mapped[float | None] = mapped_column(Float)
    actual_cost: Mapped[float | None] = mapped_column(Float)
    # Policy and lease at the time of the choice, and later how it went.
    outcome_json: Mapped[dict[str, object] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ModelUsageSnapshot(Base):
    __tablename__ = "model_usage_snapshots"
    __table_args__ = (
        Index("ix_model_usage_snapshots_provider_observed", "provider_type", "observed_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    provider_id: Mapped[str | None] = mapped_column(ForeignKey("providers.id"))
    model_profile_id: Mapped[str | None] = mapped_column(ForeignKey("model_profiles.id"))
    provider_type: Mapped[str] = mapped_column(String(100), nullable=False)
    model_id: Mapped[str | None] = mapped_column(String(200))
    usage_source: Mapped[str] = mapped_column(String(100), nullable=False)
    confidence: Mapped[str] = mapped_column(String(20), nullable=False, default="UNKNOWN")
    usage_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ModelEligibility(Base):
    __tablename__ = "model_eligibilities"
    __table_args__ = (
        UniqueConstraint("provider_type", "model_id", name="uq_model_eligibilities_provider_model"),
        Index("ix_model_eligibilities_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    provider_type: Mapped[str] = mapped_column(String(100), nullable=False)
    model_id: Mapped[str] = mapped_column(String(200), nullable=False)
    account_ref: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="UNKNOWN")
    evidence_url: Mapped[str | None] = mapped_column(Text)
    conditions_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    confidence: Mapped[str] = mapped_column(String(20), nullable=False, default="UNKNOWN")
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MemoryProposal(Base):
    __tablename__ = "memory_proposals"
    __table_args__ = (
        Index("ix_memory_proposals_project_status", "project_id", "status"),
        Index("ix_memory_proposals_task", "task_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    session_id: Mapped[str | None] = mapped_column(ForeignKey("sessions.id"))
    worker_run_id: Mapped[str | None] = mapped_column(String(64))
    target_file: Mapped[str] = mapped_column(Text, nullable=False)
    proposal_file: Mapped[str | None] = mapped_column(Text)
    base_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expected_hash: Mapped[str | None] = mapped_column(String(64))
    proposed_content: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[str] = mapped_column(Text, default="")
    confidence: Mapped[str] = mapped_column(String(20), nullable=False, default="OBSERVED")
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="pending")
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MemoryOutbox(Base):
    __tablename__ = "memory_outbox"
    __table_args__ = (
        Index("ix_memory_outbox_project_state", "project_id", "projection_state"),
        Index("uq_memory_outbox_event_key", "event_key", unique=True),
        Index("uq_memory_outbox_project_sequence", "project_id", "sequence", unique=True),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    source_record_type: Mapped[str] = mapped_column(String(100), nullable=False)
    source_record_id: Mapped[str] = mapped_column(String(64), nullable=False)
    target_projection: Mapped[str] = mapped_column(String(50), nullable=False, default="both")
    payload_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    # The same fact has the same key, so that writing it twice is impossible.
    event_key: Mapped[str | None] = mapped_column(String(200))
    # Order within a project. The highest one is the revision of the project's context.
    sequence: Mapped[int | None] = mapped_column(Integer)
    projection_state: Mapped[str] = mapped_column(String(30), nullable=False, default="pending")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectIssue(Base):
    """A defect or finding of a project, from the first report to the proof of its fix."""

    __tablename__ = "project_issues"
    __table_args__ = (
        UniqueConstraint("project_id", "issue_key", name="uq_project_issues_key"),
        Index("ix_project_issues_state", "project_id", "state"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    issue_key: Mapped[str] = mapped_column(String(200), nullable=False)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="medium")
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    files_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    state: Mapped[str] = mapped_column(String(30), nullable=False, default="OPEN")
    fact_kind: Mapped[str] = mapped_column(String(30), nullable=False, default="observed")
    evidence: Mapped[str | None] = mapped_column(Text)
    revision: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class Lesson(Base):
    """A short rule for free models, so that a mistake a senior corrected is not made again."""

    __tablename__ = "lessons"
    __table_args__ = (Index("ix_lessons_project", "project_id", "state"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    # The step whose correction taught it. Without one, the person wrote it.
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    # ``text``, ``table`` or ``code``.
    work: Mapped[str] = mapped_column(String(20), nullable=False)
    rule: Mapped[str] = mapped_column(String(200), nullable=False)
    # The words that were wrong, so that a person can judge the rule.
    evidence: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # How often the mistake was corrected, how often the rule was given, and how often in a row it
    # was given in vain.
    seen: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    given: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    missed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # ``KEPT``, ``DROPPED`` because it did not help, or ``REMOVED`` by the person.
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="KEPT")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class ContextRecord(Base):
    """Which context a worker got for a task: sources, hashes, sizes, and what was left out."""

    __tablename__ = "context_records"
    __table_args__ = (Index("ix_context_records_task", "task_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    worker: Mapped[str] = mapped_column(String(200), nullable=False)
    context_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sources_json: Mapped[list[dict[str, object]]] = mapped_column(JSON, default=list)
    omitted_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    bytes_loaded: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    full_context_tokens: Mapped[int | None] = mapped_column(Integer)
    graph_facts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    milliseconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # ``current``, or ``limited`` when the graph or a file could not be used.
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="current")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class GraphSyncState(Base):
    __tablename__ = "graph_sync_states"
    __table_args__ = (UniqueConstraint("project_id", name="uq_graph_sync_states_project"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    indexed_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    graph_version: Mapped[str] = mapped_column(String(50), nullable=False, default="0.23.1")
    source_hash: Mapped[str | None] = mapped_column(String(64))
    node_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    edge_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_successful_index: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pending_sync_state: Mapped[str] = mapped_column(String(30), nullable=False, default="idle")
    last_error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class ProviderCredential(Base):
    """Non-secret metadata for provider credentials stored in the OS Keychain or native CLIs.

    Secret values (API keys, OAuth tokens, passwords) MUST NEVER be stored in this table.
    """

    __tablename__ = "provider_credentials"
    __table_args__ = (
        UniqueConstraint(
            "provider_type",
            "credential_name",
            name="uq_provider_credentials_provider_name",
        ),
        Index(
            "ix_provider_credentials_category_status",
            "category",
            "connection_status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    provider_type: Mapped[str] = mapped_column(String(100), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    credential_name: Mapped[str] = mapped_column(String(100), nullable=False, default="api_key")
    credential_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    auth_method: Mapped[str] = mapped_column(String(60), nullable=False)
    connection_status: Mapped[str] = mapped_column(
        String(40), nullable=False, default="not_configured"
    )
    account_ref: Mapped[str | None] = mapped_column(String(200))
    rotation_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metadata_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)


class VerificationApprovalStatus(enum.StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    DENIED = "DENIED"
    REVOKED = "REVOKED"
    EXPIRED = "EXPIRED"


class VerificationCommandApproval(Base):
    """Dedicated approval record for verification-command execution (Stage 0.2).

    Distinct from generic ``Approval`` (file mutation / merge / agent approvals).
    Never stores raw secrets or unredacted command arguments — only the
    cryptographic ``command_binding_digest`` and a redacted preview string.
    """

    __tablename__ = "verification_command_approvals"
    __table_args__ = (
        Index(
            "ix_verification_cmd_approvals_digest_status",
            "command_binding_digest",
            "status",
        ),
        Index(
            "ix_verification_cmd_approvals_repo_status",
            "canonical_repo_root",
            "status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    approval_kind: Mapped[str] = mapped_column(
        String(64), nullable=False, default="verification_command_execution"
    )
    proposal_id: Mapped[str | None] = mapped_column(String(36))
    task_id: Mapped[str | None] = mapped_column(String(36))
    canonical_repo_root: Mapped[str] = mapped_column(Text, nullable=False)
    config_sources_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    config_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    executable_path: Mapped[str] = mapped_column(Text, nullable=False)
    argv_redacted_preview: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_working_dir: Mapped[str] = mapped_column(Text, nullable=False)
    scopes_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    command_binding_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default=VerificationApprovalStatus.PENDING.value
    )
    requested_by: Mapped[str] = mapped_column(String(100), nullable=False, default="system")
    approved_by: Mapped[str | None] = mapped_column(String(100))
    revoked_by: Mapped[str | None] = mapped_column(String(100))
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
