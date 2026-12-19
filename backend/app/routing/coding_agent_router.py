"""Dedicated coding-agent router kept strictly separate from stateless inference routing."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.models import Provider, RoutingDecision, Task
from app.database.models import Session as SessionRow


class CodingAgentCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: str
    provider_type: str
    display_name: str
    score: float
    active_sessions: int
    available_slots: int
    reason: str


class CodingAgentRoutePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selected: CodingAgentCandidate | None = None
    ranked: list[CodingAgentCandidate] = Field(default_factory=list)
    excluded: list[dict[str, str]] = Field(default_factory=list)
    reason: str = ""
    decision_id: str | None = None


class CodingAgentRouter:
    """Deterministically selects a senior coding-agent provider (Codex/Antigravity/Copilot)."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def route(
        self,
        task: Task,
        *,
        allowed_provider_types: set[str] | None = None,
        preferred_provider_type: str | None = None,
        require_authenticated: bool = True,
        persist: bool = True,
    ) -> CodingAgentRoutePlan:
        query = self.db.query(Provider).filter(Provider.enabled.is_(True))
        if allowed_provider_types is not None:
            query = query.filter(Provider.provider_type.in_(allowed_provider_types))
        candidates = query.order_by(Provider.provider_type.asc()).all()

        ranked: list[CodingAgentCandidate] = []
        excluded: list[dict[str, str]] = []

        for provider in candidates:
            caps = dict(provider.capabilities_json or {})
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

            active = (
                self.db.query(SessionRow)
                .filter(
                    SessionRow.provider_id == provider.id,
                    SessionRow.status.in_(("created", "running", "blocked")),
                )
                .count()
            )
            slots = max(0, provider.concurrency_limit - active)
            if slots <= 0:
                excluded.append(
                    {"provider": provider.provider_type, "reason": "concurrency_limit_full"}
                )
                continue

            score = 50.0
            if provider.health_status == "HEALTHY":
                score += 20.0
            if provider.authentication_status == "AUTHENTICATED":
                score += 15.0
            if preferred_provider_type and provider.provider_type == preferred_provider_type:
                score += 15.0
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
                    reason=(
                        f"health={provider.health_status}, "
                        f"auth={provider.authentication_status}, slots={slots}"
                    ),
                )
            )

        ranked.sort(key=lambda c: (-c.score, c.provider_type))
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
