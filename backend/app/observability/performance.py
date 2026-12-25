"""How well the work was shared, counted from what really happened in one project.

Every number says where it comes from: ``OBSERVED`` was reported by the agent or model,
``ESTIMATED`` was computed by AgentOS, ``UNKNOWN`` means that somebody did not report it. Tokens
are only called saved if the same objective was also done by senior agents alone, both runs
finished, and every turn in both reported its tokens.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.models import (
    Artifact,
    ContextRecord,
    IntegrationProposal,
    Project,
    Provider,
    ProviderTurn,
    RoutingDecision,
    Task,
    TaskCheckpoint,
    WorkerRun,
)
from app.database.models import Session as SessionRow
from app.inference.free_models import is_api_senior
from app.models.provider import quota_units
from app.routing.metrics import DRAFT_OUTCOME

Source = Literal["OBSERVED", "ESTIMATED", "UNKNOWN"]
SENIOR_ONLY = "senior_only_run"


class Tokens(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turns: int = 0
    tokens: int = 0
    # Turns without a reported number. With any of them, the sum is only a lower bound.
    silent: int = 0
    # What they take from the quota, for the turns of agents where that is known.
    quota: int = 0
    quota_turns: int = 0

    @property
    def source(self) -> Source:
        if self.turns == 0 or self.silent == self.turns:
            return "UNKNOWN"
        return "OBSERVED" if self.silent == 0 else "ESTIMATED"

    def text(self) -> str:
        if self.turns == 0:
            return "none"
        more = f", {self.silent} did not report" if self.silent else ""
        counted = f", counted as {self.quota:,} from the quota" if self.quota_known else ""
        return f"{self.turns} turns, {self.tokens:,} tokens{counted} ({self.source}{more})"

    @property
    def quota_known(self) -> bool:
        return self.turns > 0 and self.quota_turns == self.turns


class WorkerRate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    worker: str
    task_type: str
    judged: int = 0
    accepted: int = 0


class Performance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    senior: Tokens
    inference: Tokens
    api_seniors: Tokens = Field(default_factory=Tokens)
    rates: list[WorkerRate] = Field(default_factory=list)
    escalations: dict[str, int] = Field(default_factory=dict)
    delegated: int = 0
    handovers: int = 0
    changes: int = 0
    corrected: int = 0
    packets: int = 0
    packet_tokens: int = 0
    full_context_tokens: int = 0
    repeated_packets: int = 0
    limited_packets: int = 0


def _tasks(db: Session, project: Project) -> set[str]:
    return {key for (key,) in db.query(Task.id).filter(Task.project_id == project.id)}


def senior_tokens(db: Session, task_ids: set[str], *, api: bool = False) -> Tokens:
    """What the coding agents used, or with ``api`` the API models at senior level.

    They are kept apart: only the first ones cost the quota of a subscription.
    """
    result = Tokens()
    rows = (
        db.query(ProviderTurn.usage_json, Provider.provider_type)
        .join(SessionRow, ProviderTurn.session_id == SessionRow.id)
        .outerjoin(Provider, SessionRow.provider_id == Provider.id)
        .filter(SessionRow.task_id.in_(task_ids))
    )
    for usage, agent in rows:
        if is_api_senior(agent or "") is not api:
            continue
        result.turns += 1
        tokens = (usage or {}).get("tokens") or {}
        total = tokens.get("total_tokens")
        if isinstance(total, int):
            result.tokens += total
        else:
            result.silent += 1
        units = quota_units(agent or "", tokens)
        if units is not None:
            result.quota += units
            result.quota_turns += 1
    return result


def inference_tokens(db: Session, task_ids: set[str]) -> Tokens:
    result = Tokens()
    for run in db.query(WorkerRun).filter(WorkerRun.task_id.in_(task_ids)):
        if run.execution_status != "completed":
            continue
        result.turns += 1
        if run.total_tokens is None:
            result.silent += 1
        else:
            result.tokens += run.total_tokens
    return result


def measure(db: Session, project: Project) -> Performance:
    tasks = _tasks(db, project)
    result = Performance(
        senior=senior_tokens(db, tasks),
        inference=inference_tokens(db, tasks),
        api_seniors=senior_tokens(db, tasks, api=True),
    )
    rates: dict[tuple[str, str], WorkerRate] = {}
    judged = db.query(Artifact).filter(
        Artifact.project_id == project.id,
        Artifact.artifact_type.in_(("delegation_result", DRAFT_OUTCOME)),
    )
    for artifact in judged:
        meta = artifact.metadata_json or {}
        kind = str(meta.get("task_type") or "unknown")
        if artifact.artifact_type == DRAFT_OUTCOME:
            kind += ", kept by the senior"
        for answer in meta.get("answers") or [meta]:
            if meta.get("draft") and answer.get("passed"):
                continue  # Counted when the senior has used it or not.
            if answer.get("passed") is None:
                continue  # Nobody could check it.
            worker = f"{answer.get('provider_type')}:{answer.get('model_id')}"
            rate = rates.setdefault((worker, kind), WorkerRate(worker=worker, task_type=kind))
            rate.judged += 1
            rate.accepted += bool(answer.get("passed"))
    result.rates = sorted(rates.values(), key=lambda rate: (rate.worker, rate.task_type))
    reasons: dict[str, int] = defaultdict(int)
    for kind, payload in db.query(
        TaskCheckpoint.checkpoint_type, TaskCheckpoint.payload_json
    ).filter(TaskCheckpoint.task_id.in_(tasks)):
        if kind == "delegation_created":
            result.delegated += 1
        elif kind == "delegation_escalated":
            reason = str((payload or {}).get("escalation_reason") or "unknown")
            reasons[reason.split(". ")[0][:100]] += 1
        elif kind == "correction":
            result.corrected += 1
    result.escalations = dict(sorted(reasons.items(), key=lambda item: -item[1]))
    for (outcome,) in db.query(RoutingDecision.outcome_json).filter(
        RoutingDecision.task_id.in_(tasks), RoutingDecision.routing_mode == "coding_agent"
    ):
        result.handovers += (outcome or {}).get("error") in {"AGENT_UNAVAILABLE", "AGENT_ERROR"}
    result.changes = db.query(IntegrationProposal).filter_by(project_id=project.id).count()
    for record in db.query(ContextRecord).filter_by(project_id=project.id):
        result.packets += 1
        result.packet_tokens += record.estimated_tokens
        result.full_context_tokens += record.full_context_tokens or 0
        result.repeated_packets += record.cache_hit
        result.limited_packets += record.state == "limited"
    return result


class Comparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline: Tokens
    shared: Tokens
    source: Source
    saved: int | None = None
    # Raw tokens count output like input, and make a saving look larger than it is.
    saved_quota: int | None = None
    why_unknown: str | None = None


def is_senior_only(db: Session, root: Task) -> bool:
    return (
        db.query(TaskCheckpoint).filter_by(task_id=root.id, checkpoint_type=SENIOR_ONLY).count() > 0
    )


def compare(db: Session, baseline: Task, shared: Task) -> Comparison:
    """Compare one objective done by seniors alone with the same one shared with other workers."""

    def steps(root: Task) -> set[str]:
        return {key for (key,) in db.query(Task.id).filter(Task.parent_task_id == root.id)}

    a, b = senior_tokens(db, steps(baseline)), senior_tokens(db, steps(shared))
    problem = None
    if baseline.project_id != shared.project_id or baseline.description != shared.description:
        problem = "The two runs had different objectives."
    elif not is_senior_only(db, baseline):
        problem = "The first run was not made with --senior-only."
    elif is_senior_only(db, shared):
        problem = "The second run was made with --senior-only too."
    elif {baseline.status, shared.status} != {"COMPLETED"}:
        problem = "Both runs have to be finished, including the merge."
    elif "OBSERVED" not in (a.source, b.source) or a.source != b.source:
        problem = "Not every senior turn reported its tokens."
    return Comparison(
        baseline=a,
        shared=b,
        source="UNKNOWN" if problem else "OBSERVED",
        saved=None if problem else a.tokens - b.tokens,
        saved_quota=a.quota - b.quota if not problem and a.quota_known and b.quota_known else None,
        why_unknown=problem,
    )
