"""One entry point for tools, search, research and task allocation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.orchestration.context_packager import SeniorContextPackage, SeniorContextPackager
from app.orchestration.optimizer import ResourceOptimizer
from app.orchestration.reasoning import (
    ReasoningProfile,
    ReasoningProfileSpec,
    resolve_reasoning_profile,
)
from app.orchestration.roles import (
    AllocationDecision,
    IntelligentTaskAllocator,
    TaskClassification,
)
from app.research.schemas import ResearchBrief, ResearchType, SearchQuery, SearchResponse
from app.tools.broker import ToolBroker
from app.tools.schemas import (
    ToolCallContext,
    ToolInvocationResult,
    ToolPolicyDecision,
    ToolSpec,
    ToolUsageSummary,
)

if TYPE_CHECKING:  # Research needs this package itself, so whoever imports it first gets stuck.
    from app.research.engine import ResearchEngine
    from app.research.search import WebSearchService


class Phase3ServiceFacade:
    """Single clean backend entry point for future Phase 4 CLI/TUI integration."""

    def __init__(
        self,
        *,
        broker: ToolBroker,
        search_service: WebSearchService | None = None,
        research_engine: ResearchEngine | None = None,
        allocator: IntelligentTaskAllocator | None = None,
        packager: SeniorContextPackager | None = None,
        optimizer: ResourceOptimizer | None = None,
    ) -> None:
        self.broker = broker
        self.search_service = search_service
        self.research_engine = research_engine
        self.allocator = allocator or IntelligentTaskAllocator()
        self.packager = packager or SeniorContextPackager()
        self.optimizer = optimizer or ResourceOptimizer()

    def list_tools(self, *, category: str | None = None) -> list[ToolSpec]:
        return self.broker.registry.list_tools(category=category)

    async def execute_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        context: ToolCallContext,
    ) -> ToolInvocationResult:
        return await self.broker.executor.execute(tool_name, arguments, context)

    def check_tool_permission(
        self,
        tool_name: str,
        context: ToolCallContext,
    ) -> ToolPolicyDecision:
        entry = self.broker.registry.get(tool_name)
        if entry is None:
            return ToolPolicyDecision(allowed=False, reason=f"Unknown tool: {tool_name}")
        return self.broker.executor.policy.evaluate(
            entry.spec, context, spent_usd=self.broker.executor.usage.total_estimated_cost()
        )

    async def search(self, query: SearchQuery, *, allow_paid: bool = False) -> SearchResponse:
        if self.search_service is None:
            raise RuntimeError("WebSearchService is not configured.")
        return await self.search_service.search(query, allow_paid=allow_paid)

    async def research(
        self,
        objective: str,
        *,
        research_type: ResearchType = ResearchType.TECHNICAL,
        profile: ReasoningProfile = ReasoningProfile.BALANCED,
        allow_paid: bool = False,
        explicit_maximum_opt_in: bool = False,
    ) -> ResearchBrief:
        if self.research_engine is None:
            raise RuntimeError("ResearchEngine is not configured.")
        spec = resolve_reasoning_profile(
            profile, explicit_maximum_opt_in=explicit_maximum_opt_in
        )
        return await self.research_engine.research(
            objective,
            research_type=research_type,
            max_queries=max(1, spec.max_research_queries),
            max_pages_to_fetch=min(3, max(1, spec.max_research_sources // 2)),
            allow_paid=allow_paid,
        )

    def get_reasoning_profile(
        self,
        profile: ReasoningProfile | str = ReasoningProfile.BALANCED,
        *,
        explicit_maximum_opt_in: bool = False,
    ) -> ReasoningProfileSpec:
        return resolve_reasoning_profile(
            profile, explicit_maximum_opt_in=explicit_maximum_opt_in
        )

    def allocate_task(
        self,
        task: TaskClassification,
        *,
        profile: ReasoningProfile = ReasoningProfile.BALANCED,
        explicit_maximum_opt_in: bool = False,
    ) -> AllocationDecision:
        resolve_reasoning_profile(profile, explicit_maximum_opt_in=explicit_maximum_opt_in)
        return self.allocator.allocate(task, profile=profile)

    def package_senior_context(
        self,
        sections: dict[str, str],
        *,
        profile: ReasoningProfile = ReasoningProfile.BALANCED,
        provenance: dict[str, str] | None = None,
        explicit_maximum_opt_in: bool = False,
    ) -> SeniorContextPackage:
        spec = resolve_reasoning_profile(
            profile, explicit_maximum_opt_in=explicit_maximum_opt_in
        )
        return self.packager.package(
            sections, token_budget=spec.context_token_budget, provenance=provenance
        )

    def get_usage_summary(self) -> ToolUsageSummary:
        return self.broker.executor.usage.summary()
