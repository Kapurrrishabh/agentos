"""Dedicated capability-aware coding-agent router separate from stateless inference routing."""

from __future__ import annotations

from collections.abc import Collection

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.roles import WORKS_BY_PATCH
from app.database.models import Provider, ProviderTurn, RoutingDecision, Task, TaskStatus
from app.database.models import Session as SessionRow
from app.inference.free_models import is_api_senior
from app.models.provider import CapabilityState
from app.orchestration.contract import contract_of
from app.routing.quota import turns_a_day
from app.routing.senior_pool import SeniorPool

_NOT_AT_WORK = tuple(
    status.value
    for status in (
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
        TaskStatus.INTERRUPTED,
        TaskStatus.VERIFYING,
    )
)


class CodingTaskRequirement(BaseModel):
    """Explicit requirements inspected by `CodingAgentRouter` before selecting an agent."""

    model_config = ConfigDict(extra="forbid")

    requires_file_write: bool = True
    requires_shell: bool = False
    agentos_can_verify_externally: bool = True
    min_context_tokens: int | None = None
    permission_mode: str = "scoped"
    preferred_provider_types: list[str] = Field(default_factory=list)
    min_free_memory_mb: int | None = None
    available_memory_mb: int | None = None


class CodingAgentCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: str
    provider_type: str
    display_name: str
    score: float
    active_sessions: int
    available_slots: int
    reason: str
    wrote_what_is_reviewed: bool = False
    recent_turns: int = 0
    # How many turns like the last ones its quota is good for, for each day until its renewal.
    turns_a_day: float | None = None
    # Little of its quota is left, so it is kept for when nobody else can do it.
    runs_low: bool = False
    # It can change files, but this step only reads.
    needed_for_changes: bool = False


class CodingAgentRoutePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selected: CodingAgentCandidate | None = None
    ranked: list[CodingAgentCandidate] = Field(default_factory=list)
    excluded: list[dict[str, str]] = Field(default_factory=list)
    reason: str = ""
    decision_id: str | None = None


def _sessions_at_once(provider: Provider) -> int:
    """A coding agent can have a session in each window. How many work at once is limited for all
    of them together. With one session for each account, the cheap agent was busy with three
    short texts, and the large program went to a stand-in.
    """
    if is_api_senior(provider.provider_type):
        return provider.concurrency_limit
    return max(provider.concurrency_limit, get_settings().coding_agents)


class CodingAgentRouter:
    """Deterministically selects an authenticated, sufficiently capable coding-agent backend."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.pool = SeniorPool(db)

    def _historical_reliability_bonus(self, provider_id: str) -> float:
        sessions = self.db.query(SessionRow.id).filter(SessionRow.provider_id == provider_id).all()
        session_ids = [s[0] for s in sessions]
        if not session_ids:
            return 0.0
        turns = (
            self.db.query(ProviderTurn.status)
            .filter(ProviderTurn.session_id.in_(session_ids))
            .all()
        )
        if not turns:
            return 0.0
        ok = sum(1 for (st,) in turns if st == "completed")
        rate = ok / len(turns)
        return round((rate - 0.5) * 10.0, 2)

    def route(
        self,
        task: Task,
        *,
        requirement: CodingTaskRequirement | None = None,
        allowed_provider_types: set[str] | None = None,
        preferred_provider_type: str | None = None,
        require_authenticated: bool = True,
        persist: bool = True,
        exclude: Collection[str] = (),
        made_by: str | None = None,
    ) -> CodingAgentRoutePlan:
        """Rule out who cannot do ``task`` now, rank the others, and write the choice down.

        Order: for a correction, whoever made it (``made_by``): anybody else reads everything
        again first; not the author of what is reviewed; for steps that only read, one that cannot
        change files, so that the quota of those that can is kept for changes; then the one whose
        quota is good for the most turns a day, or while that is not known, the fewest turns in
        the last day; then the score.
        """
        req = requirement or CodingTaskRequirement()
        preferred_order = list(req.preferred_provider_types)
        if preferred_provider_type and preferred_provider_type not in preferred_order:
            preferred_order.insert(0, preferred_provider_type)

        query = self.db.query(Provider).populate_existing()
        if allowed_provider_types is not None:
            query = query.filter(Provider.provider_type.in_(allowed_provider_types))
        candidates = query.order_by(Provider.provider_type.asc()).all()

        ranked: list[CodingAgentCandidate] = []
        excluded: list[dict[str, str]] = []
        authors = self.pool.authors(task) if "review" in (task.role_required or "") else set()

        for provider in candidates:
            caps = dict(provider.capabilities_json or {})
            matrix = caps.get("capability_matrix")
            matrix_dict = matrix if isinstance(matrix, dict) else {}

            if not provider.enabled:
                excluded.append({"provider": provider.provider_type, "reason": "switched_off"})
                continue
            # Strictly exclude inference-only providers from coding-agent routing
            if caps.get("category") == "inference":
                excluded.append(
                    {"provider": provider.provider_type, "reason": "inference_only_provider"}
                )
                continue
            if provider.health_status not in {"HEALTHY", "UNKNOWN"}:
                excluded.append(
                    {
                        "provider": provider.provider_type,
                        "reason": f"health:{provider.health_status}",
                    }
                )
                continue
            if require_authenticated and provider.authentication_status not in {
                "AUTHENTICATED",
                "UNKNOWN",
            }:
                excluded.append(
                    {
                        "provider": provider.provider_type,
                        "reason": f"auth:{provider.authentication_status}",
                    }
                )
                continue

            if provider.provider_type in exclude:
                excluded.append({"provider": provider.provider_type, "reason": "already_tried"})
                continue
            until = self.pool.unavailable_until(provider.provider_type)
            if until is not None:
                excluded.append(
                    {
                        "provider": provider.provider_type,
                        "reason": f"quota_or_sign_in_until:{until.isoformat(timespec='minutes')}",
                    }
                )
                continue

            # Explicit capability matrix checks
            by_patch = provider.provider_type in WORKS_BY_PATCH
            if req.requires_file_write and matrix_dict and not by_patch:
                fw = str(matrix_dict.get("file_write", CapabilityState.UNKNOWN.value))
                if fw in {
                    CapabilityState.UNSUPPORTED.value,
                    CapabilityState.BLOCKED_BY_POLICY.value,
                }:
                    excluded.append(
                        {
                            "provider": provider.provider_type,
                            "reason": f"capability_file_write:{fw}",
                        }
                    )
                    continue

            if req.requires_shell and matrix_dict:
                sh = str(matrix_dict.get("shell_execution", CapabilityState.UNKNOWN.value))
                if (
                    sh
                    in {CapabilityState.UNSUPPORTED.value, CapabilityState.BLOCKED_BY_POLICY.value}
                    and not req.agentos_can_verify_externally
                ):
                    excluded.append(
                        {
                            "provider": provider.provider_type,
                            "reason": "shell_unavailable_and_no_external_verifier",
                        }
                    )
                    continue

            if req.min_context_tokens is not None and matrix_dict:
                ctx = matrix_dict.get("context_window_tokens")
                if isinstance(ctx, int) and ctx < req.min_context_tokens:
                    excluded.append(
                        {
                            "provider": provider.provider_type,
                            "reason": f"context_window_too_small:{ctx}<{req.min_context_tokens}",
                        }
                    )
                    continue

            if (
                req.min_free_memory_mb is not None
                and req.available_memory_mb is not None
                and req.available_memory_mb < req.min_free_memory_mb
                and not caps.get("mock")
            ):
                excluded.append(
                    {
                        "provider": provider.provider_type,
                        "reason": (
                            f"memory_headroom_low:{req.available_memory_mb}MB"
                            f"<{req.min_free_memory_mb}MB"
                        ),
                    }
                )
                continue

            active = (
                self.db.query(SessionRow)
                .outerjoin(Task, SessionRow.task_id == Task.id)
                .filter(
                    SessionRow.provider_id == provider.id,
                    SessionRow.status.in_(("created", "running", "blocked")),
                    # A session that a crash left open does not take a slot.
                    or_(Task.id.is_(None), Task.status.not_in(_NOT_AT_WORK)),
                )
                .count()
            )
            slots = max(0, _sessions_at_once(provider) - active)
            if slots <= 0:
                excluded.append(
                    {"provider": provider.provider_type, "reason": "concurrency_limit_full"}
                )
                continue

            score = 50.0
            reasons = [
                f"health={provider.health_status}",
                f"auth={provider.authentication_status}",
                f"slots={slots}",
            ]
            if provider.health_status == "HEALTHY":
                score += 20.0
            if provider.authentication_status == "AUTHENTICATED":
                score += 15.0

            if matrix_dict:
                if matrix_dict.get("file_write") == CapabilityState.VERIFIED.value:
                    score += 5.0
                    reasons.append("file_write=VERIFIED")
                if req.requires_shell:
                    sh = str(matrix_dict.get("shell_execution", CapabilityState.UNKNOWN.value))
                    if sh == CapabilityState.VERIFIED.value:
                        score += 8.0
                        reasons.append("shell=VERIFIED")
                    elif sh in {
                        CapabilityState.BLOCKED_BY_POLICY.value,
                        CapabilityState.UNSUPPORTED.value,
                    }:
                        score -= 4.0
                        reasons.append(f"shell={sh}(external_verify)")
                if matrix_dict.get("usage_reporting") == CapabilityState.VERIFIED.value:
                    score += 2.0

            if provider.provider_type in preferred_order:
                idx = preferred_order.index(provider.provider_type)
                pref_bonus = max(2.0, 15.0 - idx * 4.0)
                score += pref_bonus
                reasons.append(f"preferred_rank={idx + 1}")

            rel_bonus = self._historical_reliability_bonus(provider.id)
            if rel_bonus:
                score += rel_bonus
                reasons.append(f"reliability_adj={rel_bonus}")

            score += min(10.0, slots * 5.0)
            if caps.get("mock"):
                score -= 5.0

            ranked.append(
                CodingAgentCandidate(
                    provider_id=provider.id,
                    provider_type=provider.provider_type,
                    display_name=provider.display_name,
                    score=round(score, 2),
                    active_sessions=active,
                    available_slots=slots,
                    reason=", ".join(reasons),
                    wrote_what_is_reviewed=provider.provider_type in authors,
                    recent_turns=self.pool.recent_turns(provider.provider_type),
                    turns_a_day=turns_a_day(self.db, provider.provider_type),
                    runs_low=self.pool.runs_low(provider.provider_type),
                    needed_for_changes=not req.requires_file_write
                    and matrix_dict.get("file_write") != CapabilityState.BLOCKED_BY_POLICY.value,
                )
            )

        # An API model at senior level steps in when the coding agents cannot, or when the only
        # one left would review its own change.
        # Turns differ a lot in what they cost. As long as that is not known of each one, their
        # number has to do.
        agents = [c for c in ranked if not is_api_senior(c.provider_type)]
        known = all(c.turns_a_day is not None for c in agents)
        ranked.sort(
            key=lambda c: (
                made_by is not None and c.provider_type != made_by,
                c.wrote_what_is_reviewed,
                is_api_senior(c.provider_type),
                c.runs_low,
                c.needed_for_changes,
                -(c.turns_a_day or 0.0) if known else 0.0,
                0 if known else c.active_sessions,
                c.recent_turns,
                -c.score,
                c.provider_type,
            )
        )
        selected = ranked[0] if ranked else None
        reason = (
            f"coding_agent_router: selected {selected.provider_type} (score={selected.score})"
            if selected
            else f"coding_agent_router: no eligible coding agent ({len(excluded)} excluded)"
        )

        decision_id: str | None = None
        if persist:
            row = RoutingDecision(
                task_id=task.id,
                routing_mode="coding_agent",
                selected_provider=selected.provider_type if selected else None,
                selected_model=None,
                ranking_json=[c.model_dump(mode="json") for c in ranked],
                excluded_json=excluded,
                selection_reason=reason,
                outcome_json={
                    "policy": {"permission_mode": req.permission_mode, "budget": "senior_quota"},
                    "task_type": contract_of(task).task_type,
                    # A step planned for a free model that a senior does after all.
                    "planned_for": contract_of(task).plane.value,
                    "status": "chosen" if selected else "nobody",
                },
            )
            self.db.add(row)
            self.db.commit()
            self.db.refresh(row)
            decision_id = row.id

        return CodingAgentRoutePlan(
            selected=selected,
            ranked=ranked,
            excluded=excluded,
            reason=reason,
            decision_id=decision_id,
        )

    def note_outcome(self, decision_id: str | None, **facts: object) -> None:
        """Add to a decision how it went."""
        row = self.db.get(RoutingDecision, decision_id) if decision_id else None
        if row is not None:
            known = {key: value for key, value in facts.items() if value is not None}
            row.outcome_json = {**(row.outcome_json or {}), **known}
            self.db.commit()
