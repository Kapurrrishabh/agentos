"""Sub-Milestone 3D tests: reasoning profiles, 9 roles, context packager, and optimizer."""

from __future__ import annotations

import pytest

from app.orchestration import (
    AgentRole,
    IntelligentTaskAllocator,
    Phase3ServiceFacade,
    ReasoningProfile,
    ResourceOptimizer,
    SeniorContextPackager,
    TaskClassification,
    resolve_reasoning_profile,
)
from app.tools import ToolBroker, ToolRegistry


def test_reasoning_profiles_and_maximum_opt_in_guard() -> None:
    quick = resolve_reasoning_profile(ReasoningProfile.QUICK)
    balanced = resolve_reasoning_profile(ReasoningProfile.BALANCED)
    deep = resolve_reasoning_profile(ReasoningProfile.DEEP)
    assert quick.max_model_calls < balanced.max_model_calls < deep.max_model_calls
    assert balanced.max_coding_workers == 1
    assert balanced.max_inference_workers == 1
    assert balanced.max_paid_spend_usd == 0.0

    with pytest.raises(PermissionError, match="opt-in"):
        resolve_reasoning_profile(ReasoningProfile.MAXIMUM)

    maximum = resolve_reasoning_profile(
        ReasoningProfile.MAXIMUM, explicit_maximum_opt_in=True
    )
    assert maximum.max_model_calls > deep.max_model_calls
    assert maximum.max_paid_spend_usd == 0.0


def test_intelligent_task_allocator_roles_and_overhead_skip() -> None:
    allocator = IntelligentTaskAllocator()

    r_research = allocator.allocate(TaskClassification(task_type="simple_research"))
    assert r_research.role == AgentRole.RESEARCH_WORKER
    assert r_research.tier == "inference_worker"
    assert r_research.estimated_senior_tokens_saved > 0

    r_code = allocator.allocate(TaskClassification(task_type="code_explanation"))
    assert r_code.role == AgentRole.CODE_ANALYSIS_WORKER

    r_doc = allocator.allocate(TaskClassification(task_type="doc_summary"))
    assert r_doc.role == AgentRole.DOCUMENTATION_WORKER

    r_tests = allocator.allocate(TaskClassification(task_type="test_generation"))
    assert r_tests.role == AgentRole.TEST_GENERATION_WORKER
    assert r_tests.requires_external_verification is True

    r_sec = allocator.allocate(
        TaskClassification(
            task_type="security_implementation",
            complexity="high",
            risk="high",
            requires_file_mutation=True,
        )
    )
    assert r_sec.role == AgentRole.SENIOR_IMPLEMENTATION
    assert r_sec.tier == "senior_coding_agent"
    assert r_sec.requires_independent_review is True
    assert r_sec.reasoning_profile == ReasoningProfile.DEEP

    r_arch = allocator.allocate(TaskClassification(task_type="architecture"))
    assert r_arch.role == AgentRole.SENIOR_ARCHITECT
    assert r_arch.requires_independent_review is True

    # Small mechanical lookup skips delegation when overhead >= direct tokens.
    r_skip = allocator.allocate(
        TaskClassification(
            task_type="mechanical_lookup",
            estimated_direct_senior_tokens=100,
            estimated_delegation_overhead_tokens=350,
        )
    )
    assert r_skip.tier == "deterministic_tool"
    assert r_skip.skip_delegation_reason is not None


def test_senior_context_packager_optimizer_benchmark_and_facade() -> None:
    packager = SeniorContextPackager()
    pkg = packager.package(
        {
            "task_spec": "Implement safe URL validation.",
            "acceptance_criteria": "Reject private IPs.",
            "selected_files": "X" * 5000,
        },
        token_budget=300,
        provenance={"task": "T-1", "source": "graph"},
    )
    assert pkg.checksum
    assert pkg.estimated_tokens <= pkg.token_budget + 20
    assert "selected_files" in pkg.truncated_sections
    assert "task_spec" in pkg.sections

    opt = ResourceOptimizer(min_free_memory_mb=512)
    assert opt.record_research_key("FastAPI async  docs") is True
    assert opt.record_research_key("fastapi async docs") is False
    assert opt.check_memory_headroom(256)[0] is False
    assert opt.check_memory_headroom(1024)[0] is True

    bench_good = opt.compare_direct_vs_delegated_benchmark(
        task_name="doc_summary",
        direct_senior_tokens=4000,
        delegated_senior_tokens=900,
        delegated_worker_tokens=2200,
        orchestration_overhead_tokens=400,
    )
    assert bench_good.delegation_beneficial is True
    assert bench_good.net_senior_tokens_saved == 2700

    bench_bad = opt.compare_direct_vs_delegated_benchmark(
        task_name="tiny_lookup",
        direct_senior_tokens=150,
        delegated_senior_tokens=100,
        delegated_worker_tokens=200,
        orchestration_overhead_tokens=300,
    )
    assert bench_bad.delegation_beneficial is False

    facade = Phase3ServiceFacade(broker=ToolBroker(ToolRegistry()))
    assert facade.get_reasoning_profile().profile == ReasoningProfile.BALANCED
    assert facade.get_usage_summary().total_calls == 0
