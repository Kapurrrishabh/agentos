# Prompt to give Claude Code — Correct the AgentOS plan before continuing

You are AgentOS - Coder. The project owner has reviewed your `AgentOS: current state` plan and determined that it materially simplifies the intended architecture into a two-tier `Free Layer → Senior Layer` fallback pipeline. That is not the approved AgentOS vision.

Read the complete `AGENTOS_CORRECTED_TARGET_ARCHITECTURE.md` provided by the owner and reconcile it with these normative repository documents:

- `PRODUCTION_ARCHITECTURE.md`
- `PRODUCTION_IMPLEMENTATION_ROADMAP.md`
- `PRODUCTION_GAP_REGISTER.md`
- `PRODUCTION_RELEASE_GATES.md`
- the current implementation and Stage 5 review findings.

## Required architectural correction

Preserve AgentOS as a hierarchical, dynamically routed multi-agent workforce with graph-backed project memory and shared compact context:

`Human/CLI + Project Context → ChiefOrchestrator → WorkflowEngine/Planner → parent-child Task DAG → IntelligentTaskAllocator → capability-aware routing/load balancing → role-specific worker pools → ToolBroker/ResearchEngine → WorkerOutputValidator → verification/review → WorkspaceService → human approval → merge → SQLite/outbox → LadybugDB project graph → shared Markdown context → next worker/session`.

Do not reduce the product to a static free-first/senior-fallback chain.

Keep separate routing planes:

1. `CodingAgentRouter` for Antigravity ACP, GitHub Copilot ACP and Codex SDK senior coding-agent backends.
2. `InferenceRouter` + `InferenceWorkerPool` for Ollama and individually eligible hosted models.
3. `ResearchEngine` and search-provider routing.
4. `ToolBroker` / `ToolRegistry` for safe deterministic tools and AgentOS-mediated tool proposals.

All routes share the central `AdaptiveResourceManager`, policy enforcement, usage/quality tracking and persistent task DAG.

## Required project memory and context optimization (core requirement)

Implement and integrate the three-layer memory architecture specified in Section 7 of `AGENTOS_CORRECTED_TARGET_ARCHITECTURE.md`:

1. Keep SQLite + Alembic + existing transactional outbox as the authoritative execution-state store.
2. Use the existing LadybugDB integration as the connected project knowledge graph. Inspect and extend it; do not introduce a second graph database or duplicate memory registry. Store project-scoped relationships among modules/files/symbols, requirements, architecture decisions, issues, fixes, tests, artifacts, review findings and verification evidence, with stable IDs, provenance and revision/status.
3. Maintain compact, shared Markdown context files discoverable through `.agentos/context/INDEX.md` when project-local sharing is enabled. At minimum support `PROJECT_OVERVIEW.md`, `CURRENT_STATE.md`, `PLAN_OF_ACTIONS.md`, `FIXES_TO_PERFORM.md`, `ARCHITECTURE_MAP.md`, `DECISIONS.md`, `VERIFICATION_STATUS.md`, `SESSION_HANDOFF.md` and `tasks/<task-id>.md`. Respect the existing AGENTOS_HOME application-storage boundary and do not silently create/commit project files; follow project policy and explicit sharing settings.
4. Define generated/curated/hybrid ownership, provenance, schema/context revisions, hashes, atomic writes, concurrency locks, collision-safe names, conflict preservation and user-edit protection. Never overwrite `AGENTS.md` or user-authored instructions. Do not store secrets in memory/context files.
5. Project changes flow through SQLite transaction + outbox → idempotent LadybugDB projection → incremental regeneration of affected Markdown files → manifest/hash update. Support replay, restart recovery, stale detection and safe graph-outage fallback.
6. Every worker starts from the small context index, queries a bounded relevant graph subgraph, opens only task-relevant Markdown and source artifacts, then receives a role-scoped context packet with checksums/provenance. Use deltas and verified cache; do not reread the full repo, every memory file or full session history by default. Never drop acceptance criteria, blockers, security constraints or required evidence to meet token budgets.
7. Record context token usage/savings, files opened, bytes loaded, graph/context latency, cache hits, freshness, sync lag, stale/hash conflicts and task quality. Compare against equivalent full-context baselines; savings are `OBSERVED` only when token usage is actually observed.
8. Add Gate 6 isolated tests for schema, outbox idempotency, project isolation, atomic Markdown updates, conflicts, hash validation, restart/replay and graph fallback. Add Gate 7 real sample-project tests proving multiple workers share/update the context and reduce repeated context loading without lowering quality. This is required for local production readiness, not a future optional optimization.

The workforce is hierarchical through parent/child tasks and role ownership. Preserve the existing workforce role catalogue and SQLite `Task`, `TaskDependency`, `Agent`, `Session`, `Message`, `Artifact`, `WorkerRun`, `TaskCheckpoint` contracts. Do not create a second worker registry, router, message bus or DB.

## Required load-balancer behavior

For each ready task, build a structured task spec (role, risk, complexity, capabilities, context budget, write paths, allowed tools, cost ceiling, acceptance criteria, latency priority). Hard-filter candidates by capability, permissions, authentication, model cost class, health, quota, context fit, resource availability and allowed workspace. Then rank eligible candidates using measured task/role success, quality, reliability, latency, queue depth, context fit and resource efficiency. Persist the candidates, rejections, reason codes, routing decision, lease, actual usage and outcome.

Do not route by provider name, parameter count alone, or a universal free-first sequence. Do not classify an entire provider as free because the user confirmed the account is free. Under `FREE_ONLY`, `PAID` and `UNKNOWN` model/endpoint cost classes remain blocked.

Keep 8 GB Mac defaults conservative: one senior coding agent, one local inference worker, one loaded Ollama model, two lightweight tools. These are admission defaults, not a reason to remove DAG parallelism or multi-provider architecture. Concurrency may grow only when measured resource headroom and provider quotas permit it.

## Required multimodel delegation behavior

A single objective must be capable of splitting into independent child tasks assigned to different role-appropriate models/providers. Examples include a senior coding lead plus parallel inference workers for codebase analysis, research, test design and documentation; security tasks must include senior/security oversight and independent review. Use bounded multi-model comparison only where it adds quality. Ensure child results return structured artifacts, evidence, context checksum and truthful usage to the parent.

Models without native tool-calling support may still use AgentOS capabilities through ToolBroker Path B (validated structured action proposals) or Path C (deterministic retrieval). Native tool calling is allowed only where `tool_calling=True` is verified. No model gets raw credentials or unrestricted shell/file authority.

Quality failure must lead to bounded retry, re-routing, senior escalation or `BLOCKED`, never false completion. Senior token savings must be measured against a comparable senior-only baseline; do not use static estimates as evidence.

## Current project status to preserve

Use the owner's latest 22 December 2026 state:

- Stages 0–2 accepted earlier by Codex Reviewer.
- Stages 3–4 were implemented and internally reviewed, but the last Stage 5 review reopened issues spanning Stages 3–5. Stage 3 is reopened; Stage 4 still has a medium finding and further review gaps.
- Stage 5 Gate 6 is in progress, not passed.
- Gate 7 has not started.
- The last full test run was 1,612 passed / 2 skipped / 0 failed, but it predates the latest changes and is not final evidence.
- No free model has yet done meaningful real work through AgentOS. This must be proved during Gate 7.
- The latest review specifically calls for rechecking `CON-03`, `CON-09`, `CON-14`, `CON-16` and `CON-22`.
- Open items in the supplied current-state plan include free-model eligibility, `/verify` preserving unsaved worktree edits, undone merge status, post-manual-merge security review, short real-answer/account-notice classification, and repository-aware suggested directories. Reproduce and fix them with regression tests.

Do not reset the work to Stage 0 or treat all baseline `NOT STARTED` values in the gap register as current truth.

## Execution instructions

1. First perform a read-only repository recovery: branch, HEAD, dirty status, worktrees, current stage reports, final review findings and exact test evidence. Preserve every uncommitted change.
2. Produce a requirements-to-components-to-tests-to-gates matrix for the corrected architecture. Identify what already exists versus what is missing or unverified. Do not implement a duplicate load balancer if existing routers and AdaptiveResourceManager already provide the interfaces.
3. Update the current state/roadmap report so it reflects the correct architecture and status. Do not erase previous decisions or review history.
4. Fix the current Stage 5 review findings in dependency order. Specifically, ensure inference model eligibility and routing work; don't merely write tests around a mock provider.
5. Finish Gate 6 offline/clean-room verification before starting Gate 7. Do not run live provider/sample-project evaluation before Gate 6 acceptance.
6. During Gate 7, require real free-model subtasks, multimodel task DAGs, capability-aware route decisions, bounded parallelism, measured escalation, real tool mediation, senior integration, verification, approval-gated merge and recovery on at least two disposable repositories. Also prove multiple workers share the same current graph/Markdown project memory, update it through the outbox after accepted work, resume from it after restart, and reduce repeated context token input against a comparable full-context baseline without quality loss.
7. Use the existing architecture and release gates. No redesign, no paid fallback, no Docker/cloud/web dashboard/cross-platform delivery, no unbounded concurrency.
8. Do not commit/push/merge/reset/rebase/stash/clean or alter live DB/Keychain/user projects without explicit owner approval. Keep all tests isolated.
9. Submit every meaningful frozen implementation diff for independent code/security/QA review and for the existing external Codex Reviewer (`01a298a1-6891-7f72-99eb-0e25fe4adf5e`). If the external reviewer cannot be contacted, create a complete review packet and stop at that acceptance gate; do not self-certify.

## First deliverable

Create `AGENTOS_ARCHITECTURE_ALIGNMENT_REPORT.md` containing:

- A clear diagnosis of how the previous two-tier plan deviated from AgentOS.
- The corrected hierarchy and four routing planes.
- Current implementation mapping for ChiefOrchestrator, WorkflowEngine, DAG, WorkforceManager, CodingAgentRouter, InferenceRouter, AdaptiveResourceManager, ToolBroker, ResearchEngine, WorkerOutputValidator, WorkspaceService and persistence.
- A dynamic-routing eligibility/scoring/admission algorithm.
- A task-type routing matrix.
- A current-state matrix showing implemented, reopened, missing, unverified and accepted components.
- Exact Stage 5 findings and their remediation/test/gate mapping.
- A Gate 6 → Gate 7 execution plan, including real free-model and multimodel sample-project experiments.
- A complete project-memory/context design: existing LadybugDB mapping, graph entities/relationships, SQLite/outbox synchronization, Markdown file manifest/ownership, selective context retrieval, task-specific packets, token-efficiency instrumentation, failure/recovery handling and exact tests/gates.

Do not stop after writing the report. After the owner reviews the alignment report, continue the current approved remediation work without redesigning the system.
