"""Deterministic permission, caller-role, and FREE_ONLY cost policy engine for tools."""

from __future__ import annotations

from app.tools.schemas import (
    CallerKind,
    ToolCallContext,
    ToolCostClass,
    ToolPermissionClass,
    ToolPolicyDecision,
    ToolSpec,
)

_APPROVAL_REQUIRED_CLASSES = frozenset(
    {
        ToolPermissionClass.FILE_MUTATION,
        ToolPermissionClass.COMMAND_EXEC,
        ToolPermissionClass.GIT_INTEGRATION,
    }
)


class ToolPolicyEngine:
    """Enforces least-privilege access, approvals, and FREE_ONLY cost policy before execution."""

    def evaluate(
        self,
        spec: ToolSpec,
        context: ToolCallContext,
        *,
        spent_usd: float = 0.0,
    ) -> ToolPolicyDecision:
        # Credential operations are restricted strictly to orchestrator and CLI callers.
        if (
            spec.permission_class == ToolPermissionClass.CREDENTIAL_OPS
            and context.caller_kind not in {CallerKind.ORCHESTRATOR, CallerKind.CLI}
        ):
            return ToolPolicyDecision(
                allowed=False,
                reason=(
                    f"Caller kind '{context.caller_kind.value}' is denied credential "
                    f"operation '{spec.name}'."
                ),
                blocked_by="credential_isolation",
            )

        # Inference-only workers may NEVER run arbitrary shell commands or mutate files directly.
        if context.caller_kind == CallerKind.INFERENCE_WORKER and spec.permission_class in {
            ToolPermissionClass.COMMAND_EXEC,
            ToolPermissionClass.FILE_MUTATION,
        }:
            return ToolPolicyDecision(
                allowed=False,
                reason=(
                    f"Inference workers cannot execute '{spec.permission_class.value}' "
                    f"tool '{spec.name}'; propose a patch or escalate to a senior coding agent."
                ),
                blocked_by="inference_worker_sandbox",
            )

        # FREE_ONLY default: block paid and unknown-cost tools unless explicitly authorized.
        if not context.allow_paid_tools and spec.cost_class in {
            ToolCostClass.PAID_METERED,
            ToolCostClass.UNKNOWN,
        }:
            return ToolPolicyDecision(
                allowed=False,
                reason=(
                    f"Tool '{spec.name}' has cost_class='{spec.cost_class.value}' and is "
                    "blocked under FREE_ONLY policy."
                ),
                blocked_by="free_only_cost_policy",
            )

        # Check explicit per-task spending budget if tool carries an estimated cost.
        if (
            spec.estimated_cost_per_call_usd > 0.0
            and spent_usd + spec.estimated_cost_per_call_usd > context.max_cost_usd
        ):
            return ToolPolicyDecision(
                allowed=False,
                reason=(
                    f"Tool '{spec.name}' estimated cost (${spec.estimated_cost_per_call_usd:.4f}) "
                    f"exceeds remaining budget (${max(0.0, context.max_cost_usd - spent_usd):.4f})."
                ),
                blocked_by="cost_budget_exceeded",
            )

        # Consequential operations require explicit scoped approval in context.
        if spec.permission_class in _APPROVAL_REQUIRED_CLASSES:
            approved = (
                spec.id in context.approved_actions
                or spec.name in context.approved_actions
                or spec.permission_class.value in context.approved_actions
            )
            if not approved:
                return ToolPolicyDecision(
                    allowed=False,
                    reason=(
                        f"Tool '{spec.name}' ({spec.permission_class.value}) requires "
                        "explicit approval."
                    ),
                    requires_approval=True,
                    blocked_by="approval_required",
                )

        return ToolPolicyDecision(allowed=True, reason="Policy checks passed.")
