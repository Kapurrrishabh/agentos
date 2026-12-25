"""Unit tests for Milestone 8 separate coding-agent router and adaptive metrics."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Agent, Base, Project, Provider, RoutingDecision, Task, WorkerRun
from app.database.models import Session as SessionRow
from app.inference.router import InferenceRouter
from app.inference.schemas.capability import (
    CostClassification,
    ModelCapabilities,
    RoutingMode,
    TaskProfile,
)
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import RoutingRequirement
from app.routing.coding_agent_router import CodingAgentRouter
from app.routing.metrics import ModelMetricsCollector


def make_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


def test_coding_agent_router_excludes_inference_and_respects_concurrency(tmp_path: Path):
    eng, db = make_db(tmp_path / "m8_ca.db")
    project = Project(name="M8", root_path=str(tmp_path))
    agent = Agent(logical_role="implementer", display_name="Senior")
    p_ollama = Provider(
        provider_type="ollama",
        display_name="Ollama",
        health_status="HEALTHY",
        authentication_status="AUTHENTICATED",
        capabilities_json={"category": "inference"},
        concurrency_limit=1,
    )
    p_copilot = Provider(
        provider_type="copilot",
        display_name="Copilot",
        health_status="HEALTHY",
        authentication_status="AUTHENTICATED",
        capabilities_json={"acp_supported": True},
        concurrency_limit=1,
    )
    p_codex = Provider(
        provider_type="codex",
        display_name="Codex",
        health_status="HEALTHY",
        authentication_status="AUTHENTICATED",
        capabilities_json={"sdk": True},
        concurrency_limit=1,
    )
    db.add_all([project, agent, p_ollama, p_copilot, p_codex])
    db.commit()

    task = Task(
        project_id=project.id, name="Arch", description="Design", role_required="implementer"
    )
    db.add(task)
    db.commit()

    # Codex has a session in each of the three windows that may work at once.
    db.add_all(
        SessionRow(
            agent_id=agent.id,
            provider_id=p_codex.id,
            project_id=project.id,
            task_id=task.id,
            status="running",
        )
        for _ in range(3)
    )
    db.commit()

    plan = CodingAgentRouter(db).route(task, preferred_provider_type="codex")
    assert plan.selected is not None
    assert plan.selected.provider_type == "copilot"
    excluded = {e["provider"]: e["reason"] for e in plan.excluded}
    assert excluded["ollama"] == "inference_only_provider"
    assert excluded["codex"] == "concurrency_limit_full"
    assert (
        db.query(RoutingDecision).filter(RoutingDecision.routing_mode == "coding_agent").count()
        == 1
    )
    db.close()
    eng.dispose()


def test_adaptive_historical_metrics_influence_inference_ranking(tmp_path: Path):
    eng, db = make_db(tmp_path / "m8_metrics.db")
    now = datetime.now(UTC)
    # Seed 3 successful fast runs for model-b and 3 failed/slow runs for model-a
    for i in range(3):
        db.add(
            WorkerRun(
                provider_type="ollama",
                model_id="model-a",
                request_id=f"a-{i}",
                execution_status="failed",
                duration_seconds=8.0,
                retry_count=1,
                created_at=now,
            )
        )
        db.add(
            WorkerRun(
                provider_type="ollama",
                model_id="model-b",
                request_id=f"b-{i}",
                execution_status="completed",
                duration_seconds=0.5,
                retry_count=0,
                created_at=now,
            )
        )
    db.commit()

    stats_a = ModelMetricsCollector(db).stats_for("ollama", "model-a")
    stats_b = ModelMetricsCollector(db).stats_for("ollama", "model-b")
    assert stats_b.reliability_score > stats_a.reliability_score

    caps = ModelCapabilities(
        structured_output=True,
        streaming=True,
        code_generation=True,
        supported_profiles=(TaskProfile.TEST_GENERATION,),
    )
    candidates = [
        ModelProfileInfo(
            context_limit=32768,
            provider_type="ollama",
            model_id="model-a",
            display_name="A",
            capabilities=caps,
            execution_location="local",
            cost_classification=CostClassification.FREE_LOCAL,
            privacy_tier="local",
            size_bytes=800_000_000,
        ),
        ModelProfileInfo(
            context_limit=32768,
            provider_type="ollama",
            model_id="model-b",
            display_name="B",
            capabilities=caps,
            execution_location="local",
            cost_classification=CostClassification.FREE_LOCAL,
            privacy_tier="local",
            size_bytes=800_000_000,
        ),
    ]
    plan = InferenceRouter(db).route(
        RoutingRequirement(
            task_type="test_generation",
            mode=RoutingMode.BALANCED,
            required_capabilities=["structured_output"],
        ),
        models=candidates,
    )
    assert plan.selected is not None
    assert plan.selected.model_id == "model-b"
    assert plan.selected.breakdown["reliability_bonus"] > 0
    db.close()
    eng.dispose()
