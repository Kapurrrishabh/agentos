"""ToolBroker, ToolExecutionService, normalizer, cache, usage tracker, and audit service."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import time
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app.core.resources import AdaptiveResourceManager, ExecutionCategory
from app.credentials.security import SecretRedactor
from app.database.models import AuditLog
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import ToolCallProposal
from app.tools.policy import ToolPolicyEngine
from app.tools.registry import RegisteredTool, ToolRegistry
from app.tools.schemas import (
    ToolCallContext,
    ToolExecutionPath,
    ToolInvocationResult,
    ToolPermissionClass,
    ToolPolicyDecision,
    ToolSpec,
    ToolUsageEntry,
    ToolUsageSummary,
)


class StructuredToolRequest(BaseModel):
    """Pydantic schema for Path B (AgentOS-mediated structured tool proposal)."""

    model_config = ConfigDict(extra="forbid")

    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    rationale: str = ""


class ToolResultNormalizer:
    """Bounds output size, redacts secrets, and formats untrusted tool output safely."""

    def __init__(self, redactor: SecretRedactor | None = None) -> None:
        self.redactor = redactor or SecretRedactor()

    def normalize(
        self,
        spec: ToolSpec,
        raw_output: dict[str, Any],
    ) -> tuple[dict[str, Any], str, bool]:
        serialized = json.dumps(raw_output, default=str, ensure_ascii=False)
        redacted = self.redactor.redact(serialized)
        encoded = redacted.encode("utf-8")
        truncated = False
        if len(encoded) > spec.max_output_bytes:
            truncated = True
            prefix = encoded[: spec.max_output_bytes].decode("utf-8", errors="ignore")
            text = f"{prefix}...[truncated]"
            normalized_dict = {"truncated_preview": text, "original_bytes": len(encoded)}
        else:
            text = redacted
            normalized_dict = json.loads(redacted)
        if spec.provenance.untrusted_output:
            text = f"[UNTRUSTED_EXTERNAL_DATA source={spec.provenance.source}]\n{text}"
        return normalized_dict, text, truncated


class ToolUsageTracker:
    """Tracks tool calls, cache hit/miss rates, latency, retries, and estimated cost."""

    def __init__(self) -> None:
        self._by_tool: dict[str, ToolUsageEntry] = {}

    def record(self, spec: ToolSpec, result: ToolInvocationResult) -> None:
        entry = self._by_tool.get(spec.name)
        if entry is None:
            entry = ToolUsageEntry(tool_name=spec.name, category=spec.category)
            self._by_tool[spec.name] = entry
        entry.calls += 1
        if result.cached:
            entry.cache_hits += 1
        else:
            entry.cache_misses += 1
        if result.status in {"error", "timeout"}:
            entry.errors += 1
        if result.status == "denied":
            entry.denied += 1
        entry.retries += result.retries_used
        entry.total_latency_ms += result.latency_ms
        entry.estimated_cost_usd += result.estimated_cost_usd

    def total_estimated_cost(self) -> float:
        return sum(e.estimated_cost_usd for e in self._by_tool.values())

    def summary(self) -> ToolUsageSummary:
        entries = dict(self._by_tool)
        return ToolUsageSummary(
            total_calls=sum(e.calls for e in entries.values()),
            total_cache_hits=sum(e.cache_hits for e in entries.values()),
            total_cache_misses=sum(e.cache_misses for e in entries.values()),
            total_errors=sum(e.errors for e in entries.values()),
            total_denied=sum(e.denied for e in entries.values()),
            total_estimated_cost_usd=sum(e.estimated_cost_usd for e in entries.values()),
            by_tool=entries,
        )


class ToolAuditService:
    """Records redacted tool invocation audits to SQLite `audit_logs` and/or memory."""

    def __init__(
        self,
        session: Session | None = None,
        *,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self.session = session
        self.redactor = redactor or SecretRedactor()
        self.records: list[dict[str, object]] = []

    def log(
        self,
        spec: ToolSpec,
        context: ToolCallContext,
        result: ToolInvocationResult,
    ) -> None:
        meta = self.redactor.redact_mapping(
            {
                "tool_id": spec.id,
                "tool_name": spec.name,
                "execution_path": result.execution_path.value,
                "permission_class": spec.permission_class.value,
                "cost_class": spec.cost_class.value,
                "cached": result.cached,
                "latency_ms": round(result.latency_ms, 2),
                "retries_used": result.retries_used,
                "estimated_cost_usd": result.estimated_cost_usd,
                "project_id": context.project_id,
                "task_id": context.task_id,
                "error": result.error,
            }
        )
        entry = {
            "actor_type": context.caller_kind.value,
            "actor_id": context.caller_id,
            "action": "tool_invoked",
            "resource_type": "tool",
            "resource_id": spec.id,
            "result": result.status,
            "metadata_json": meta,
        }
        self.records.append(entry)
        if self.session is not None:
            self.session.add(AuditLog(**entry))
            self.session.commit()


class ToolExecutionService:
    """Executes validated tools with policy checks, TTL cache, timeouts, and retries."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        policy_engine: ToolPolicyEngine | None = None,
        normalizer: ToolResultNormalizer | None = None,
        usage_tracker: ToolUsageTracker | None = None,
        audit_service: ToolAuditService | None = None,
        project_id: str | None = None,
        resources: AdaptiveResourceManager | None = None,
    ) -> None:
        self.registry = registry
        # The one project that the handlers can reach. Calls for another one are refused.
        self.project_id = project_id
        self.resources = resources
        self.policy = policy_engine or ToolPolicyEngine()
        self.normalizer = normalizer or ToolResultNormalizer()
        self.usage = usage_tracker or ToolUsageTracker()
        self.audit = audit_service or ToolAuditService()
        self._cache: dict[str, tuple[float, ToolInvocationResult]] = {}

    @staticmethod
    def _cache_key(tool_id: str, validated_args: dict[str, Any], project_id: str | None) -> str:
        raw = json.dumps(
            {"tool_id": tool_id, "args": validated_args, "project_id": project_id},
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def invalidate_cache(self, tool_name_or_id: str | None = None) -> int:
        if tool_name_or_id is None:
            count = len(self._cache)
            self._cache.clear()
            return count
        entry = self.registry.get(tool_name_or_id)
        if entry is None:
            return 0
        # Rebuild without entries belonging to this tool by storing tool_id prefix.
        prefix = f"{entry.spec.id}:"
        to_delete = [k for k in self._cache if k.startswith(prefix)]
        for k in to_delete:
            del self._cache[k]
        return len(to_delete)

    async def execute(
        self,
        tool_id_or_name: str,
        arguments: dict[str, Any],
        context: ToolCallContext,
        *,
        call_id: str | None = None,
    ) -> ToolInvocationResult:
        cid = call_id or uuid.uuid4().hex
        registered = self.registry.get(tool_id_or_name)
        if registered is None:
            return ToolInvocationResult(
                call_id=cid,
                tool_id=tool_id_or_name,
                tool_name=tool_id_or_name,
                status="error",
                execution_path=context.execution_path,
                error=f"Unknown tool: {tool_id_or_name}",
            )

        spec = registered.spec
        decision = self.policy.evaluate(
            spec, context, spent_usd=self.usage.total_estimated_cost()
        )
        if self.project_id is not None and context.project_id != self.project_id:
            decision = ToolPolicyDecision(
                allowed=False,
                reason="This tool belongs to another project.",
                blocked_by="project_scope",
            )
        if not decision.allowed:
            result = ToolInvocationResult(
                call_id=cid,
                tool_id=spec.id,
                tool_name=spec.name,
                status="denied",
                execution_path=context.execution_path,
                error=decision.reason,
                provenance=spec.provenance,
            )
            self.usage.record(spec, result)
            self.audit.log(spec, context, result)
            return result

        try:
            validated_in = spec.input_schema.model_validate(arguments)
        except ValidationError as exc:
            result = ToolInvocationResult(
                call_id=cid,
                tool_id=spec.id,
                tool_name=spec.name,
                status="error",
                execution_path=context.execution_path,
                error=f"Invalid tool input schema: {exc.error_count()} validation error(s).",
                provenance=spec.provenance,
            )
            self.usage.record(spec, result)
            self.audit.log(spec, context, result)
            return result

        cache_k: str | None = None
        if spec.cache_ttl_seconds > 0:
            key_hash = self._cache_key(
                spec.id, validated_in.model_dump(mode="json"), context.project_id
            )
            cache_k = f"{spec.id}:{key_hash}"
            cached_entry = self._cache.get(cache_k)
            if cached_entry is not None:
                expires_at, stored = cached_entry
                if time.monotonic() < expires_at:
                    hit = stored.model_copy(
                        update={
                            "call_id": cid,
                            "cached": True,
                            "execution_path": context.execution_path,
                            "estimated_cost_usd": 0.0,
                        }
                    )
                    self.usage.record(spec, hit)
                    self.audit.log(spec, context, hit)
                    return hit
                del self._cache[cache_k]

        lease = None
        if self.resources is not None:
            outside = spec.permission_class == ToolPermissionClass.EXTERNAL_REQUEST
            _admission, lease = await self.resources.lease_when_free(
                ExecutionCategory.BROWSER_SEARCH if outside else ExecutionCategory.LIGHT_TOOL,
                provider_type="tools",
                project_id=context.project_id or "default",
                patience_seconds=spec.timeout_seconds,
            )
            if lease is None:
                result = ToolInvocationResult(
                    call_id=cid,
                    tool_id=spec.id,
                    tool_name=spec.name,
                    status="timeout",
                    execution_path=context.execution_path,
                    error="No free slot for tools.",
                    provenance=spec.provenance,
                )
                self.usage.record(spec, result)
                self.audit.log(spec, context, result)
                return result
        try:
            return await self._attempts(registered, spec, validated_in, context, cid, cache_k)
        finally:
            if lease is not None:
                lease.release()

    async def _attempts(
        self,
        registered: RegisteredTool,
        spec: ToolSpec,
        validated_in: BaseModel,
        context: ToolCallContext,
        cid: str,
        cache_k: str | None,
    ) -> ToolInvocationResult:
        started = time.perf_counter()
        last_error: str | None = None
        retries_used = 0
        for attempt in range(spec.max_retries + 1):
            try:
                if inspect.iscoroutinefunction(registered.handler):
                    work = registered.handler(validated_in, context)
                else:
                    # In a thread, so that a slow one cannot stop everything else.
                    work = asyncio.to_thread(registered.handler, validated_in, context)
                raw_res = await asyncio.wait_for(work, timeout=spec.timeout_seconds)
                if inspect.isawaitable(raw_res):
                    raw_res = await asyncio.wait_for(raw_res, timeout=spec.timeout_seconds)
                if isinstance(raw_res, BaseModel):
                    validated_out = spec.output_schema.model_validate(
                        raw_res.model_dump(mode="python")
                    )
                else:
                    validated_out = spec.output_schema.model_validate(raw_res)
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                out_dict, norm_text, truncated = self.normalizer.normalize(
                    spec, validated_out.model_dump(mode="json")
                )
                result = ToolInvocationResult(
                    call_id=cid,
                    tool_id=spec.id,
                    tool_name=spec.name,
                    status="ok",
                    execution_path=context.execution_path,
                    output=out_dict,
                    normalized_text=norm_text,
                    cached=False,
                    latency_ms=elapsed_ms,
                    retries_used=retries_used,
                    estimated_cost_usd=spec.estimated_cost_per_call_usd,
                    provenance=spec.provenance,
                    output_truncated=truncated,
                )
                if cache_k is not None:
                    self._cache[cache_k] = (time.monotonic() + spec.cache_ttl_seconds, result)
                self.usage.record(spec, result)
                self.audit.log(spec, context, result)
                return result
            except TimeoutError:
                last_error = f"Tool '{spec.name}' timed out after {spec.timeout_seconds}s."
                if attempt < spec.max_retries:
                    retries_used += 1
                    continue
                result = ToolInvocationResult(
                    call_id=cid,
                    tool_id=spec.id,
                    tool_name=spec.name,
                    status="timeout",
                    execution_path=context.execution_path,
                    error=last_error,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    retries_used=retries_used,
                    provenance=spec.provenance,
                )
                self.usage.record(spec, result)
                self.audit.log(spec, context, result)
                return result
            except ValidationError as exc:
                last_error = f"Tool output failed schema validation: {exc.error_count()} error(s)."
                break
            except Exception as exc:
                last_error = self.normalizer.redactor.redact(f"{type(exc).__name__}: {exc}")
                if attempt < spec.max_retries:
                    retries_used += 1
                    continue
                break

        result = ToolInvocationResult(
            call_id=cid,
            tool_id=spec.id,
            tool_name=spec.name,
            status="error",
            execution_path=context.execution_path,
            error=last_error or "Unknown tool error",
            latency_ms=(time.perf_counter() - started) * 1000.0,
            retries_used=retries_used,
            provenance=spec.provenance,
        )
        self.usage.record(spec, result)
        self.audit.log(spec, context, result)
        return result


class ToolBroker:
    """Unified broker exposing Path A (native), Path B (mediated), and Path C (deterministic)."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        executor: ToolExecutionService | None = None,
        policy_engine: ToolPolicyEngine | None = None,
        usage_tracker: ToolUsageTracker | None = None,
        audit_service: ToolAuditService | None = None,
    ) -> None:
        self.registry = registry
        self.executor = executor or ToolExecutionService(
            registry,
            policy_engine=policy_engine,
            usage_tracker=usage_tracker,
            audit_service=audit_service,
        )

    async def execute_native_tool_calls(
        self,
        model: ModelProfileInfo,
        proposals: list[ToolCallProposal],
        context: ToolCallContext,
    ) -> list[ToolInvocationResult]:
        """Path A: Execute native calls ONLY for verified tool-capable models."""
        if model.capabilities.tool_calling is not True:
            return [
                ToolInvocationResult(
                    call_id=p.call_id,
                    tool_id=p.name,
                    tool_name=p.name,
                    status="denied",
                    execution_path=ToolExecutionPath.NATIVE_TOOL_CALLING,
                    error=(
                        f"Model '{model.provider_type}:{model.model_id}' does not have verified "
                        "native tool_calling capability; use Path B or Path C instead."
                    ),
                )
                for p in proposals
            ]
        ctx = context.model_copy(
            update={"execution_path": ToolExecutionPath.NATIVE_TOOL_CALLING}
        )
        results: list[ToolInvocationResult] = []
        for proposal in proposals:
            results.append(
                await self.executor.execute(
                    proposal.name,
                    proposal.arguments,
                    ctx,
                    call_id=proposal.call_id,
                )
            )
        return results

    async def execute_mediated_structured(
        self,
        model: ModelProfileInfo,
        raw_proposal: dict[str, Any] | str,
        allowed_tools: set[str],
        context: ToolCallContext,
    ) -> ToolInvocationResult:
        """Path B: Validate and run an AgentOS-mediated structured tool proposal."""
        if model.capabilities.structured_output is False:
            return ToolInvocationResult(
                call_id=uuid.uuid4().hex,
                tool_id="structured_proposal",
                tool_name="structured_proposal",
                status="denied",
                execution_path=ToolExecutionPath.AGENTOS_MEDIATED_STRUCTURED,
                error=(
                    f"Model '{model.provider_type}:{model.model_id}' lacks structured_output "
                    "support; use Path C deterministic retrieval."
                ),
            )
        try:
            payload = (
                json.loads(raw_proposal) if isinstance(raw_proposal, str) else raw_proposal
            )
            req = StructuredToolRequest.model_validate(payload)
        except (ValueError, ValidationError):
            return ToolInvocationResult(
                call_id=uuid.uuid4().hex,
                tool_id="structured_proposal",
                tool_name="structured_proposal",
                status="error",
                execution_path=ToolExecutionPath.AGENTOS_MEDIATED_STRUCTURED,
                error="Invalid structured tool proposal JSON/schema.",
            )

        if req.tool_name not in allowed_tools:
            return ToolInvocationResult(
                call_id=uuid.uuid4().hex,
                tool_id=req.tool_name,
                tool_name=req.tool_name,
                status="denied",
                execution_path=ToolExecutionPath.AGENTOS_MEDIATED_STRUCTURED,
                error=(
                    f"Tool '{req.tool_name}' is not in the bounded allowed_tools list "
                    "for this task."
                ),
            )

        ctx = context.model_copy(
            update={"execution_path": ToolExecutionPath.AGENTOS_MEDIATED_STRUCTURED}
        )
        return await self.executor.execute(req.tool_name, req.arguments, ctx)

    async def execute_deterministic_retrieval(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        context: ToolCallContext,
    ) -> ToolInvocationResult:
        """Path C: AgentOS deterministically retrieves evidence on behalf of any model."""
        ctx = context.model_copy(
            update={"execution_path": ToolExecutionPath.DETERMINISTIC_RETRIEVAL}
        )
        return await self.executor.execute(tool_name, arguments, ctx)
