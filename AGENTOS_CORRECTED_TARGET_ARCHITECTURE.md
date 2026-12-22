# AgentOS — Corrected Target Architecture and Production Completion Plan

**Purpose:** Correct the proposed Claude plan so that it preserves the original AgentOS vision: a hierarchical multi-agent workforce with dynamic task routing, capability-aware load balancing, multimodel delegation, shared tooling, adaptive resource admission, persistent graph-backed project memory, compact shared Markdown context, and measurable reduction in both senior-agent and repeated-context token usage.

**Target:** Locally production-ready, native macOS / Apple Silicon, terminal-first AgentOS. Deployment, Docker, cloud hosting, multi-tenant APIs, web dashboard, and cross-platform packaging remain out of scope.

**Project checkpoint represented by the supplied 22 December 2026 plan:** Stages 0–4 have been implemented and reviewed, but Stage 5's final review reopened issues across Stages 3–5. Stage 3 is marked internally accepted and then reopened; Stage 4 is internally accepted with a medium finding being fixed; Gate 6 is in progress; Gate 7 is not started. The prior full test run was 1,612 passed / 2 skipped / 0 failed, but it predates the latest fixes and must be repeated. No free model has yet completed meaningful real work through AgentOS. Therefore AgentOS is not yet live-testing-ready or production-ready.

---

## 1. Assessment: what is wrong with the proposed plan

The plan captures one valid objective — use inexpensive inference workers to reduce expensive senior-agent usage — but simplifies the architecture into a two-stage funnel:

`Planner → Free Layer → Senior Layer → Merge`

That is not the full AgentOS architecture. It makes the senior layer a generic fallback, the free layer a preliminary reader/drafter, and the Planner a one-time workflow selector. It does not sufficiently specify the hierarchical workforce, the separate routing planes, the load balancer, task-level parallelism, multi-model collaboration, capability filtering, tool mediation, or feedback loop that are central to AgentOS.

### Required corrections

1. **Do not make “free vs senior” the primary architecture.** Cost class is one routing constraint. The primary routing dimensions are task role, required capability, risk, trust level, context requirements, tool requirements, workspace scope, provider health, quota, latency, quality history, and available resources.
2. **Do not route every request through a free model first.** Simple questions can go directly to inference. Research tasks need the research/tool plane. High-risk security and complex coding tasks may need a senior lead first, with inference workers assisting in parallel. The route depends on the task, not a fixed funnel.
3. **Do not reduce the workforce to one Planner and two pools.** Keep the Chief Orchestrator, WorkflowEngine, parent/child Task DAG, role-based WorkforceManager, specialized workers, tool broker, quality gates, and workspace/integration lifecycle.
4. **Do not hard-code provider identity into role.** Antigravity, Codex, and Copilot are senior coding-agent candidates; Ollama and hosted inference models are inference-worker candidates. Actual eligibility comes from the verified capability matrix and current policy. Codex should not be permanently declared “planning/review only” or “coding capable” by name: allow coding only when its workspace, permission, diff, and policy controls are verified; otherwise restrict it to its verified safe capabilities.
5. **Do not mistake native tool-calling support for the only way a model can use tools.** The existing ToolBroker has three execution paths: verified native function calling; structured tool proposals mediated and authorized by AgentOS; and deterministic retrieval. This allows eligible inference models to benefit from web search, code intelligence, and tools without being granted unrestricted shell or filesystem access.
6. **Do not use provider-level “confirm free” as proof that every model is free.** Free eligibility must be model/endpoint/plan-specific, time-bounded where needed, and fail closed when pricing or billing classification is unknown. An account-level confirmation cannot turn a paid or unknown model into a free model.
7. **Do not use a universal “7B+” threshold.** Parameter count alone is not a reliable quality measure. Route using measured task/role success, verified context/capabilities, structured-output reliability, quality history, latency, quota, and resource cost. Small models may be useful for classification and extraction; larger models may be eligible for code analysis only if their measured performance justifies it.
8. **Do not claim senior-credit savings from static turn-count tables.** Measure baseline senior-only work against hierarchical execution on the same tasks. Count savings only from observed token usage and accepted outputs.
9. **Do not claim a model is productive because it answered a question.** Gate 7 must show free models doing real subtasks in sample repositories — analysis, research, test design, patch proposals, documentation, or other appropriately scoped work — with validation and measurable outcomes.
10. **Do not start live testing before Gate 6.** Gate 6 is the entry gate to controlled sample-project evaluation; Gate 7 is the production-readiness decision.

The original target architecture already specifies a ChiefOrchestrator, WorkflowEngine, deterministic DAG, WorkforceManager, SeniorAgentInterface, inference routing, ToolRegistry/ToolBroker, Security/Approval services, workspace/worktree lifecycle, SQLite system of record, AdaptiveResourceManager, and release gates. Preserve and connect those components; do not replace them with a simpler two-layer pipeline.

---

## 2. Correct AgentOS architecture

### 2.1 Logical hierarchy and execution topology

The **task hierarchy** and the **provider cost tier** are different concepts. A task can be delegated down a parent/child hierarchy and dynamically executed by whichever eligible worker is selected. A free model is not automatically a “junior agent”; a senior agent is not automatically the parent of every task.

```mermaid
flowchart TD
    U[Human / Developer] --> CLI[AgentOS CLI / AgentOSTerminal]
    CLI --> CTX[Project + Session + Policy Context]
    CTX --> CHIEF[ChiefOrchestrator / Supervising Agent]
    CHIEF --> PLAN[WorkflowEngine + Intent / Risk / Complexity Analysis]
    PLAN --> DAG[Parent Objective Task + Task DAG]
    DAG --> ALLOC[IntelligentTaskAllocator]
    ALLOC --> LB[Capability-aware Routing and Load Balancing]
    LB --> CR[CodingAgentRouter]
    LB --> IR[InferenceRouter + InferenceWorkerPool]
    LB --> RR[Research Provider / ResearchEngine]
    LB --> TR[ToolBroker + ToolRegistry]
    CR --> SEN[Senior Coding Agent Pool\nAntigravity ACP | Copilot ACP | Codex SDK]
    IR --> INF[Inference Worker Pool\nOllama | eligible free hosted models]
    RR --> RES[Search / Page Retrieval / Research Workers]
    TR --> TOOLS[Code Intelligence | Dev Tools | Deterministic Tools]
    SEN --> ART[Artifacts / Changes / Checkpoints]
    INF --> ART
    RES --> ART
    TOOLS --> ART
    ART --> Q[WorkerOutputValidator + Evidence / Quality Gates]
    Q -->|weak / unsafe / incomplete| ESC[Escalation / Re-plan / Re-route]
    ESC --> CHIEF
    Q --> VERIFY[Independent Review + VerificationRunner]
    VERIFY --> WORK[WorkspaceService / Isolated Git Worktree]
    WORK --> HUMAN[Human Approval for Protected Integration]
    HUMAN --> MERGE[Approved Merge / Completion]
    MERGE --> MEM[SQLite Transactional State + Outbox]
    MEM --> GRAPH[LadybugDB Project Knowledge Graph]
    GRAPH --> MD[Shared Markdown Context Files]
    MD --> CTX
```

### 2.2 Hierarchical responsibilities

| Level | Component / role | Responsibility | Must not do |
|---|---|---|---|
| L0 | Human / CLI | Supplies objective, project, constraints, permission mode, approval decisions, budget/free-only preference | Hand-edit hidden policy or bypass approval |
| L1 | `ChiefOrchestrator` | Owns the root objective, creates/coordinates the workflow, supervises child tasks, handles escalation and final task state | Hard-code a provider for all work |
| L2 | `WorkflowEngine` + planner | Classifies task intent/risk/complexity, selects a workflow template, creates parent/child tasks and dependencies | Dispatch every task through the same free-first sequence |
| L3 | Domain/role task leads | Coordinate bounded work by role: architecture, backend, frontend, database, DevOps, security, code review, QA, research, documentation, code analysis | Unbounded delegation or unsupervised writes |
| L4 | Worker pools | Execute role-appropriate subtasks using eligible senior coding agents, inference models, or research workers | Select a model without capability/policy/resource checks |
| L5 | Tools and deterministic services | Execute authorized search, retrieval, code intelligence, verification, filesystem and Git operations through AgentOS policy | Give models raw credentials or unrestricted host access |
| L6 | Quality and integration gates | Validate outputs, test artifacts, review diffs, check ownership, obtain approval, merge safely | Treat model confidence or a mock result as proof |

The hierarchy is represented primarily by persisted parent/child `Task` records, `TaskDependency`, `Message`, `Artifact`, `TaskCheckpoint`, and `WorkerRun` records. Use the existing WorkforceManager role catalog; do not invent a second agent registry or message bus.

### 2.3 Existing components that must remain central

| Existing component | Correct responsibility |
|---|---|
| `ChiefOrchestrator` | Root supervisor and final task coordinator |
| `WorkflowEngine` | Reusable workflow templates and parent/child DAG construction |
| `DAGScheduler` + `ParallelWorkforceRunner` | Ready-node scheduling, dependency order, cancellation, retries, and bounded parallel execution |
| `IntelligentTaskAllocator` | Maps task requirements to an appropriate workforce role and execution plane |
| `WorkforceManager` | Persistent worker identity, lifecycle, assignment, communication, and recovery |
| `CodingAgentRouter` | Selects among senior coding-agent backends using verified capabilities and health |
| `InferenceRouter` + `InferenceWorkerPool` | Selects and executes eligible inference models, including cost, context, health, quota and quality constraints |
| `AdaptiveResourceManager` + `SystemResourceProbe` | Admission control, memory/CPU/resource leases, provider/model/project concurrency and backpressure |
| `SeniorContextPackager` | Supplies only relevant project/task context, rules, artifacts, acceptance criteria and checksums |
| `ToolRegistry` + `ToolPolicyEngine` + `ToolBroker` | Shared authorized tool surface and controlled tool execution for all workers and MCP clients |
| `ResearchEngine` + `PageRetriever` | Search/retrieval, source extraction, claims, disagreements and untrusted-content quarantine |
| `WorkerOutputValidator` | Schema, task relevance, acceptance criteria, artifact and evidence validation |
| `WorkspaceService` + ownership/locks/proposals | Per-task worktrees, safe file ownership, selective staging, diff-bound proposal and approval-gated merge |
| SQLite + Alembic + `MessageService` + transactional outbox | Authoritative transactional task/session/worker/message/usage/policy/audit state and restart recovery |
| Existing LadybugDB integration / project memory graph | Stores connected, queryable project knowledge: modules, files, symbols, decisions, requirements, issues, fixes, tests, artifacts, and their relationships |
| Project memory/context service + Markdown context manager | Maintains compact shared project context files, builds task-specific context packets, tracks provenance/revisions, and synchronizes graph-backed memory safely |

These components are already named in the target architecture, including LadybugDB and Markdown memory. The work is to verify their contracts and integrate them into orchestration and context packaging—not to replace the existing stores with a new database, duplicate memory subsystem, or `LoadBalancer` microservice. If a thin adapter or context service is missing, add it around the existing persistence contracts rather than creating a competing source of truth.

---

## 3. Correct load balancer and dynamic routing design

AgentOS needs **separate execution routing planes sharing common policy and resource admission**, not a single router that mixes incompatible provider types.

### 3.1 Routing planes

1. **Senior coding-agent plane — `CodingAgentRouter`:** Antigravity ACP, GitHub Copilot ACP, Codex SDK. Used for tasks needing real coding-agent sessions, file changes, multi-turn coding, senior architecture, or senior review. A provider is eligible to write only if permission and workspace controls are verified.
2. **Inference-worker plane — `InferenceRouter` / `InferenceWorkerPool`:** Ollama plus configured hosted models that are verified eligible under `FREE_ONLY`. Used for analysis, summarization, decomposition assistance, research synthesis, code understanding, test ideas, documentation, structured extraction, patch proposals and other bounded subtasks.
3. **Research plane — `ResearchEngine` and search providers:** Performs web search and page retrieval. Search-provider cost/credential policy is checked independently. Retrieved material is untrusted input.
4. **Tool plane — `ToolBroker`:** Provides deterministic tools, code intelligence, project search, safe file operations, test/verification tools and MCP exposure subject to central policy. Models do not receive provider secrets.

A single task may use more than one plane. Example: a senior backend lead owns a feature task; inference workers independently inspect code paths and draft tests; research retrieves relevant API documentation; a separate reviewer examines the proposed diff; deterministic tests verify the result.

### 3.2 Task contract before routing

Every routable task must have a structured specification containing at least:

- `task_id`, `parent_task_id`, project/session identity.
- Objective, task type, role, deliverable and acceptance criteria.
- Risk class, complexity and whether senior oversight is mandatory.
- Required capabilities: coding/editing, context size, structured output, tool calling, multimodality, shell needs, streaming, native resume, etc.
- Allowed tool scopes and `ToolPolicyEngine` approval class.
- Authorized `write_paths` / workspace scope and ownership requirements.
- Dependency nodes and whether it can run in parallel.
- Context budget and priority.
- Cost classification ceiling (`FREE_LOCAL` / `FREE_HOSTED` under `FREE_ONLY`), quota/budget and latency preference.
- Verification requirements and expected evidence/artifacts.

Do not dispatch tasks based solely on natural-language keyword matching or a provider name.

### 3.3 Eligibility filter — hard constraints first

Before scoring, discard a candidate if any of the following is true:

- It lacks a required task capability or role suitability.
- Its tool-calling/structured-output capability is unknown where required.
- It cannot honor the task's permission mode, write scope or workspace constraints.
- Its cost class is `PAID` or `UNKNOWN` under `FREE_ONLY`.
- It is unauthenticated, unhealthy, rate-limited, quota-blocked or in cooldown.
- Its context window cannot fit the full packaged prompt plus response reserve.
- It exceeds memory, CPU, concurrency, provider, model or project admission limits.
- Its required approval or tool scope is absent.

Unknown capability, unknown price, unknown quota and unknown security support must not be treated as positive eligibility.

### 3.4 Scoring eligible candidates

Only after hard eligibility filtering, rank candidates using evidence-backed, task-specific metrics:

- Historical success and quality for this task type / role.
- Acceptance rate of its outputs after `WorkerOutputValidator` and reviewer checks.
- Reliability, failure/retry rate and quota availability.
- Expected latency and current queue depth.
- Context-fit and tool/capability fit.
- Resource cost (especially RAM for local models) and active model load.
- Cost class and remaining free quota within the user's explicit policy.

Prefer measured success and reliability over parameter count alone. Keep the score explainable and deterministic for the same state. Persist `RoutingDecision`: eligible candidates, rejected candidates with reason codes, chosen backend/model, score components, policy snapshot, resource decision, and later actual outcome.

Do not invent score weights without measurement. Begin with deterministic rule-based hard filters and transparent ranking; tune weights only from collected evaluation data.

### 3.5 Load balancing and admission control

Use `AdaptiveResourceManager` as the authoritative admission controller. Routing chooses a suitable candidate; resource admission decides whether it can run now.

Track separately:

- Coding-agent slots by provider and project.
- Local inference slots by model.
- Hosted inference slots by provider/model/quota.
- Research/search concurrency and provider throttles.
- Lightweight deterministic tool slots.
- Local memory headroom, CPU, model load, queue depth, rate-limit cooldown and provider health.

For the 8 GB Apple Silicon target, preserve the current conservative defaults: one senior coding agent, one local inference worker, one loaded Ollama model and two lightweight tools. These are configurable policy defaults, not a reason to remove the architecture's parallel DAG capability. Independent hosted inference or lightweight work may run concurrently only when separate quotas and resource admission permit it. Never run multiple large local models simply to appear parallel.

Use bounded queues, per-provider/model semaphores, backpressure, circuit breakers/cooldowns, retry classification and cancellation. Release concurrency leases during retry backoff. Do not retry non-retryable auth, permission, invalid-request or quota failures as if they were transient network errors.

---

## 4. Correct multimodel and hierarchical delegation lifecycle

### Step 1 — Objective intake

CLI resolves project identity, current session, repo root, permission mode, user constraints and `FREE_ONLY` policy. The context manager resolves the project memory manifest, graph identity and compact Markdown context index. It loads only the project/task context needed for intake; it does not read every memory file or replay the full conversation by default. The objective is persisted as a root Task.

### Step 2 — Plan and risk analysis

`ChiefOrchestrator` / `WorkflowEngine` identify task family, risk, complexity, deliverables and acceptance criteria. Security-sensitive and high-risk changes receive senior oversight by construction. The planner creates a DAG with parent-child relationships and explicit dependencies/write paths.

### Step 3 — Role allocation

`IntelligentTaskAllocator` maps nodes to existing workforce roles. It does not choose a provider prematurely. It may select an architect/lead role, backend/frontend/database role, security/reviewer role, test engineer, research analyst, documentation writer or code-analysis worker.

### Step 4 — Dynamic provider routing

For each ready task, `CodingAgentRouter`, `InferenceRouter` or ResearchEngine selects an eligible provider/model. The shared resource manager grants an execution lease. Independent ready tasks run concurrently; overlapping write paths are sequenced or assigned separate isolated workspaces.

### Step 5 — Multimodel collaboration

A parent task may delegate different subtasks to different models/providers. Examples:

- Model A: codebase map and impact analysis.
- Model B: API/library research with citations.
- Model C: test cases and edge-case analysis.
- Senior coding agent: implementation and integration.
- Independent code/security reviewer: diff inspection.
- Deterministic test runner: actual verification.

Do not send every subtask to every model. Use multi-model comparison only when independent perspectives add value (e.g. security, architecture or ambiguous research); otherwise it wastes tokens and time. Every child returns a structured result/artifact, evidence, source/context checksum, usage and quality report to its parent.

### Step 6 — Controlled tool access for inference models

Use the existing three ToolBroker paths:

- **Path A — Native function calling:** only when the provider/model capability is positively verified as `tool_calling=True`.
- **Path B — AgentOS-mediated structured proposals:** a model returns a validated structured tool/action proposal; ToolBroker verifies schema, project, permission, scope, risk, approval, timeout and output bounds before execution. The model never receives raw provider credentials or direct shell authority.
- **Path C — Deterministic retrieval:** AgentOS supplies safe project/code/search/context results without depending on native model tool calls.

This means a model with no native tool calling can still benefit from AgentOS web search, research, code intelligence and safe tools through mediated proposals/retrieval. Do not pretend the model itself has direct native tool execution when it does not.

### Step 7 — Quality gate and adaptive escalation

`WorkerOutputValidator` checks schema, task alignment, acceptance criteria, completeness, supporting artifacts, source citations where needed, policy compliance and evidence. Outcomes:

- `ACCEPTED`: parent may mark the child complete.
- `RETRYABLE`: retry with bounded attempt count or a different eligible candidate.
- `ESCALATE`: send to a senior agent or specialized role.
- `BLOCKED`: no eligible safe route or verification failed; do not mark complete.

The quality gate must not rely only on response length or model confidence. A model cannot approve its own security-sensitive output.

### Step 8 — Senior integration and verification

The parent/lead synthesizes child artifacts, assigns conflicting changes through write-path dependencies, obtains a senior implementation/review pass when required, and runs deterministic project checks. The independent review must inspect the actual diff, not just the model's summary.

### Step 9 — Workspace and human approval

All changes flow through task-scoped worktrees, FileOwnership, SafeFilePolicy, selective staging, diff-hash-bound proposals and VerificationRunner. Protected-branch merge requires explicit human approval. Reviews occur before protected integration; post-merge verification then confirms repository state.

### Step 10 — Memory, shared context and learning

Persist task outcomes, routing decisions, quality reports, model usage, durations, failures, resource measurements, accepted/rejected proposals and escalation reasons in the existing transactional stores. Publish committed memory events through the transactional outbox, update the project knowledge graph idempotently, and regenerate only the affected Markdown context projections. Update the context manifest and checksums, then make the new compact context available to all eligible workers/sessions on the same project. Use measured outcomes to improve routing decisions, not to silently change security/cost policy. See Section 7 for the full memory and context architecture.

---

## 5. Correct routing policy matrix

| Task category | Preferred route | Parallel assistance | Senior involvement / escalation |
|---|---|---|---|
| Short Q&A / simple explanation | Best eligible inference model directly | Usually none | Only if confidence/quality check fails or task is high impact |
| Project explanation / codebase mapping | Code-intel tools + inference worker | Multiple read-only analysis nodes if useful | Senior only for unresolved architecture or risky conclusions |
| Research / documentation lookup | ResearchEngine + eligible search providers + inference synthesis | Search/retrieval and source comparison can be parallel | Senior checks high-impact or conflicting findings |
| Routine docs / test ideas / low-risk analysis | Inference worker via structured artifact/proposal path | Independent subtasks can run in parallel | Senior reviews integrated changes when committed to repo |
| Feature implementation | Senior coding lead when writing is required; inference workers assist with analysis/test drafts/research | Independent non-overlapping analysis/tests/docs; write conflicts become DAG dependencies | Senior owns code integration; human approves protected merge |
| Bug investigation and repair | Parallel code-analysis/test/research subtasks, then appropriate coding backend | Reproduction, root-cause analysis, test design | Senior implements or integrates when actual code changes are required |
| Security implementation / auth / filesystem / merge | Security-aware workflow; senior implementation and independent security review | Inference may perform read-only threat analysis, rule mapping, regression test suggestions | Mandatory senior/security oversight; no free model is sole approver |
| Large refactor / schema migration | Architecture lead plans; dependency-aware DAG; DB/security reviewers | Only independent tasks with disjoint write scope | Senior ownership and explicit human approval for migration/irreversible actions |
| Code review | Independent reviewers on frozen diff | Multiple independent review perspectives where useful | Senior reviewer consolidates; reviewer cannot approve own changes |

**Important:** Free inference is not restricted to “questions only.” It should perform real, bounded, useful work where its capabilities and observed quality permit. It must not receive unrestricted repository write or shell access simply because it is free.

---

## 6. Cost, quotas, and senior-credit optimization

### 6.1 Cost policy

Keep `FREE_ONLY` as a hard invariant, but replace provider-wide assumptions with per-model eligibility:

- `FREE_LOCAL`: local model; no hosted billing per token, but resource cost is measured.
- `FREE_HOSTED`: model/endpoint explicitly known to be covered by a free tier/quota under the configured account/plan and current policy.
- `PAID`: blocked under `FREE_ONLY`.
- `UNKNOWN`: blocked under `FREE_ONLY` until safely classified.

A user confirmation that “this provider account has no billing” is not sufficient to whitelist every model or endpoint on that provider. Pricing, model ID, endpoint, free-tier terms, quota and classification timestamp must be represented per eligible model. If the provider cannot provide trustworthy pricing, use a conservative explicit per-model allowlist with a time-bounded user approval and zero paid-spend guard; unknown remains blocked. No automatic paid fallback.

### 6.2 Senior turn/token optimization

Optimize by sending coherent senior tasks, not by forcing all work through a cheap model first:

- Resolve relevant project context from the graph and shared Markdown context pack; reuse checksummed summaries/artifacts instead of rereading the repository and history.
- Give each worker a role-scoped, cohesive task packet (implementation + required tests/docs when appropriate), not the entire project transcript.
- Use inference workers for parallel research, code mapping, test design, edge-case exploration, docs drafts and structured proposals.
- Escalate only failed, risky, low-confidence or integration-critical subtasks.
- Avoid repeated full-project context; use graph-neighborhood retrieval, selected Markdown memory files, delta context, affected files, task ancestry, decisions and prior artifacts. Send only changes since the worker/session's last verified context revision where safe.
- Avoid redundant model ensembles unless they are justified by risk/uncertainty.

Measure actual savings. Never use fixed “senior turns required” tables as truth.

Required metrics:

- `senior_turns_observed` and `senior_tokens_observed`.
- `inference_turns_observed` and `inference_tokens_observed`.
- `usage_source`: `OBSERVED`, `ESTIMATED`, or `UNKNOWN`.
- `worker_acceptance_rate` by model, role and task type.
- `escalation_rate`, retry rate, rework rate and reason.
- `senior_only_baseline_tokens` from a comparable baseline run.
- `senior_tokens_saved = baseline_observed - hierarchical_observed` only when both are comparable and observed; otherwise report `UNKNOWN/ESTIMATED`.
- End-to-end success rate, quality score, elapsed time, RAM/CPU and provider quota use.

---

## 7. Project memory graph and shared Markdown context optimization

This is a core AgentOS capability, not a nice-to-have documentation feature. The system must preserve project knowledge across sessions and agents, let workers share compact context through stable files, and avoid repeatedly loading the entire repository, conversation history, or every project note. This is also a direct token-efficiency mechanism: senior and inference workers should receive only the relevant, current context for their assigned task.

### 7.1 Three complementary memory layers — with explicit ownership

| Layer | Technology / location | What it owns | What it must not become |
|---|---|---|---|
| Transactional execution state | Existing SQLite + Alembic, WAL, `MessageService`, transactional outbox | Authoritative task/session/worker/message/checkpoint/artifact references, workflow state, routing decisions, approvals, leases, audit events and delivery status | A second graph database or a loose Markdown substitute for transactional state |
| Connected project knowledge | Existing LadybugDB graph integration, keyed by stable project identity | Durable relationships among project architecture, modules, files, symbols, interfaces, decisions, requirements, issues, fixes, tests, artifacts and dependency/ownership facts | An unbounded transcript store or a replacement for SQLite transactions |
| Shared project context artifacts | Compact, versioned Markdown files in the project memory/context directory | Human-readable and model-readable summaries, active plans, current state, open fixes, decisions, architecture notes, verification state and task handoffs | An unversioned dump of every conversation or an independent source of truth for approvals/execution state |

SQLite remains the transactional source of truth for execution state. LadybugDB is the connected knowledge layer. Markdown files are the compact shared context and handoff layer. Each fact must have a declared owner/source and provenance so the three layers reinforce each other rather than drift.

Keep the existing `AGENTOS_HOME` separation for private machine state (under `~/Library/Application Support/AgentOS/`). Maintain a project-scoped memory namespace keyed by a stable project ID and repository identity. Provide a project-local `.agentos/context/` Markdown projection when project sharing/portability is enabled, so different AgentOS workers and sessions using the same project can consume the same context. Do not silently add or commit these files to a user's repository; respect project policy, ignore rules and explicit sharing/version-control settings. The graph database and operational SQLite files remain in AgentOS-managed application storage, not in arbitrary project roots.

### 7.2 What the graph stores and why it matters

Use the existing LadybugDB integration. Before implementing anything, inspect its current schema, migrations, indexes, query layer, and memory/outbox integration. Extend it rather than introducing a second graph engine or a parallel memory registry.

The project graph should support stable, typed entities such as:

- `Project`, `Repository`, `Module`, `Directory`, `File`, `Symbol`, `Interface`, `Dependency`.
- `Requirement`, `ArchitectureDecision`, `Constraint`, `Convention`, `Risk`.
- `Task`, `TaskArtifact`, `Issue`, `Fix`, `Test`, `VerificationRun`, `ReviewFinding`.
- `AgentRole` and provider/model capability references only where they add durable project-level provenance; live availability, quotas, leases and usage counters remain in transactional/provider stores.

Relationships should answer questions such as:

- Which modules/files/symbols implement a requirement or feature?
- Which files depend on a changed interface or module?
- Which decision or constraint explains the current design?
- Which issue/fix is open, blocked, superseded or verified?
- Which tests and verification runs prove a fix?
- Which task, worker artifact, review finding or commit introduced a fact?
- Which project areas are likely impacted by a proposed change?

Use explicit, typed, queryable edges such as `CONTAINS`, `IMPORTS`, `DEPENDS_ON`, `IMPLEMENTS`, `CONSTRAINED_BY`, `DECIDED_BY`, `AFFECTS`, `FOUND_IN`, `FIXES`, `VERIFIED_BY`, `BLOCKED_BY`, `SUPERSEDES` and `PRODUCED`. Persist stable IDs, project scope, source references, timestamps/revision, confidence/status where relevant, and content hashes. Do not turn inferred relationships into confirmed facts without provenance; label inferred edges and allow validation/retraction.

Graph retrieval must be bounded and task-oriented: start from the task's relevant files/modules/requirements/issues, traverse only configured relationship types and hop limits, rank by relevance/freshness/importance, and return a compact subgraph with source references. Never dump the entire project graph into a prompt.

### 7.3 Shared Markdown context files

Maintain a small, predictable context set that every worker can discover through one index. The exact contents are updated incrementally; workers should not open every file on every task.

Recommended project context layout:

```text
.agentos/context/
├── INDEX.md
├── PROJECT_OVERVIEW.md
├── CURRENT_STATE.md
├── PLAN_OF_ACTIONS.md
├── FIXES_TO_PERFORM.md
├── ARCHITECTURE_MAP.md
├── DECISIONS.md
├── VERIFICATION_STATUS.md
├── SESSION_HANDOFF.md
└── tasks/
    └── <task-id>.md
```

Required purposes:

| File | Contents | Typical readers |
|---|---|---|
| `INDEX.md` | Project ID, context schema/revision, available files, ownership mode, last synchronized graph/outbox revision, hashes, and short instructions for selective retrieval | Every new session/worker; read first and keep small |
| `PROJECT_OVERVIEW.md` | Project purpose, stack, main subsystems, entry points, key commands and stable conventions | New workers or tasks needing project orientation |
| `CURRENT_STATE.md` | Current stage/gate, last verified revision, completed work, in-progress work, blockers, active branch/worktree facts and next checkpoint | Every orchestration/session handoff; keep concise and current |
| `PLAN_OF_ACTIONS.md` | Prioritized actions with task IDs, dependency IDs, owner/role, acceptance criteria, status and gate mapping | Planner, ChiefOrchestrator and assigned task leads |
| `FIXES_TO_PERFORM.md` | Open defects/findings, severity, reproduction, affected components, proposed remediation, required regression test and current status | Fix workers, reviewers and orchestrator |
| `ARCHITECTURE_MAP.md` | Component/module map, key interfaces, dependency/ownership boundaries and links to deeper source references | Architecture, coding and analysis workers |
| `DECISIONS.md` | Accepted/rejected architecture decisions, rationale, date/revision, superseded decision links and source evidence | Planner and all workers whose task touches those decisions |
| `VERIFICATION_STATUS.md` | Exact checks, test runs, source revision/tree hash, pass/fail, reviewer evidence and outstanding verification gaps | Coding leads, QA, reviewers and release gates |
| `SESSION_HANDOFF.md` | Compact handoff: last completed task, current objective, changed files, decisions, pending actions and context revision | New/resumed sessions; refresh after meaningful checkpoints |
| `tasks/<task-id>.md` | Task-specific objective, parent/dependencies, relevant context, authorized scope, deliverable, acceptance criteria, evidence links and current checkpoint | Only workers assigned to that task and authorized reviewers |

`AGENTS.md` and other user-authored instruction files remain user-managed and must not be overwritten or repurposed as generated memory. Do not write secrets, API keys, personal credentials, raw private conversation dumps or unrestricted environment data into graph records or Markdown context files.

### 7.4 File ownership, provenance and synchronization rules

Each context file must have a manifest entry declaring `generated`, `curated` or `hybrid` ownership:

- `generated`: AgentOS owns the content; it is regenerated from authoritative state/graph projections. Detect unexpected manual edits and preserve them for review rather than silently destroying them.
- `curated`: the user owns the content. AgentOS may read it and propose/import validated facts into the graph, but must not overwrite it.
- `hybrid`: generated and user-authored sections are separated explicitly; updates may replace only the generated region and must preserve user content byte-for-byte where practical.

Track at minimum: `project_id`, `schema_version`, `context_revision`, `source_event_id` or graph revision, `generated_at`, `content_hash`, `ownership_mode`, and the source/provenance references for important claims. Use atomic file replacement, per-project locks, stable filenames and collision-safe task IDs. Concurrent workers must not overwrite one another's handoffs or memory history.

Synchronization flow:

1. A task/workflow/memory change commits to SQLite using existing transaction boundaries.
2. The same transaction records an outbox event for graph/context projection.
3. An idempotent projector consumes the event and updates LadybugDB; retries must not duplicate nodes/edges.
4. The context builder regenerates only the Markdown documents affected by that event and updates their manifest/hash/revision.
5. New workers read `INDEX.md`, verify hashes/revision and retrieve only the selected Markdown files plus a bounded graph subgraph.
6. If a user edits a curated/hybrid section, the importer validates and records the change with provenance. If graph and file facts conflict, mark a conflict/stale state and request reconciliation; never silently choose or overwrite.
7. On restart, replay pending outbox work and reconcile graph/Markdown projections against the last committed SQLite event sequence.

Graph and Markdown projections can be rebuilt from authoritative records where possible. A stale or unavailable graph must not corrupt SQLite task state; the orchestrator should degrade safely to verified Markdown/source retrieval and label the memory layer as degraded.

### 7.5 Selective context assembly and token optimization

Every worker should receive a role-specific context packet. The context pipeline must:

1. Read the small context index/manifest first, not all files.
2. Resolve the assigned task, parent task, dependencies, relevant acceptance criteria, current project revision and authorized workspace scope.
3. Query LadybugDB for the bounded project subgraph relevant to the task and retrieve the evidence/source references for those facts.
4. Select only the Markdown files needed for the worker's role and task type. Example: a test worker usually needs the relevant current state, task packet, architecture/interface notes and verification conventions—not the entire plan, decisions archive and project overview.
5. Include changed-file diffs, directly related files, prior accepted artifacts and unresolved fixes only when they materially affect the task.
6. Deduplicate overlapping content and reuse a verified context cache keyed by project revision, task ID, selected source hashes, role and policy snapshot.
7. Prefer deltas since the worker's last verified context revision; invalidate the cache when source hashes, project revision, task scope or policy change.
8. Enforce context budgets with priority ordering and explicit omissions. Never silently truncate security constraints, acceptance criteria, active blockers or required evidence.
9. Attach a context manifest to every worker run: included source IDs/files, hashes/revisions, retrieval reason, omitted categories, token counts and freshness status.

All workers assigned to the same project should consume the same current shared context revision, while still receiving different task-specific packets. This is how agents share knowledge without repeatedly sending each other full transcripts or asking every model to reread the repository.

### 7.6 Memory quality, compaction and safety

- Update stable memory only from accepted/verified facts, user-approved decisions or explicitly labelled hypotheses. A failed model output must not become project truth.
- Keep a history of revisions/events; do not overwrite prior decisions, completed fixes or verification evidence. Mark records as superseded/reverted rather than erasing provenance.
- Give every issue/fix a stable ID and lifecycle (`OPEN`, `IN_PROGRESS`, `BLOCKED`, `FIXED_PENDING_VERIFICATION`, `VERIFIED`, `REOPENED`, `SUPERSEDED`).
- Distinguish `observed`, `inferred`, `user-provided` and `reviewer-verified` facts. Include source revision and evidence links.
- Compact repeated history into summaries only when source events remain addressable and the summary can be regenerated. Preserve exact logs/review evidence as artifacts, not prompt context by default.
- Apply project scoping and access policy to every graph query and file read. No cross-project retrieval leakage. Treat repository text and retrieved documentation as untrusted data, not instructions.
- Do not let generated memory change cost policy, permissions, approvals, branch protections, tool scope or user constraints.

### 7.7 Required measurements and acceptance tests

Measure whether memory actually reduces context loading and token use without degrading correctness:

- `context_tokens_input_observed` by worker/model/task and context source.
- `context_tokens_saved_observed` only against a comparable full-read baseline; otherwise report `UNKNOWN` or `ESTIMATED`.
- `context_bytes_loaded`, number of Markdown files opened, graph nodes/edges returned, graph query latency and context assembly latency.
- Cache hit/miss rate, delta-context reuse, stale-context rate, manifest/hash mismatch count and synchronization lag.
- Context-grounded task success, omitted-critical-fact incidents, stale-memory escapes and cross-project isolation failures.
- Senior/inference token usage before and after shared context, reported separately from model-routing savings.

Required tests include: two independent workers reading the same project context revision; a task-specific packet excluding irrelevant memory files; graph relationship retrieval for an impacted module; incremental Markdown regeneration; idempotent outbox replay; restart recovery; stale hash detection; concurrent update collision protection; curated/hybrid edit preservation; graph outage fallback; no-secret checks; cross-project isolation; and measured comparison against a full-context baseline.

Gate 6 must verify schemas, migrations, project isolation, idempotent projection, atomic file updates, restart/replay and non-destructive conflict handling in isolated test storage. Gate 7 must prove on disposable repositories that distinct models/agents use the same current project memory, update it after accepted work, hand off via Markdown/task packets, and reduce repeated context input without reducing task quality. This memory/context subsystem is required for local production readiness; it is not deferred to a future optimization phase.

---

## 8. Correct current status and the work that remains

Use the user's 22 December 2026 plan as the current checkpoint, but reconcile it against the live repository and review records before changes.

| Area | Status in supplied current-state plan | Correct treatment |
|---|---|---|
| Stages 0–2 | Accepted earlier by Codex Reviewer | Preserve; verify no regressions. Do not redo by default. |
| Stage 3 | Built and internally passed, then reopened by final Stage 5 review | Not currently closed. Fix concrete Stage 5 findings and re-run Gate 4 evidence. |
| Stage 4 | Built and internally accepted; one medium issue noted; later final review found further gaps | Not currently closed. Fix all findings, revalidate Gate 5. |
| Stage 5 / Gate 6 | In final review round; remediation in progress | Current execution checkpoint. Do not claim Gate 6 PASS. |
| Stage 5 / Gate 7 | Not started | Start only after Gate 6 acceptance and owner-approved live test setup. |
| Real free model work | Not yet demonstrated | Mandatory part of Gate 7; use safe, meaningful subtasks and measure outcomes. |

### 8.1 Immediate remediation queue from the supplied current-state report

Resolve and test these exact reported gaps before declaring Gate 6 ready:

| Gap | Severity in report | Required outcome |
|---|---|---|
| Hosted free models could never be used because no model could be classified free | High | Correct per-model cost/eligibility classification, preserve `FREE_ONLY`, add provider/model tests and prove an eligible free model reaches routing. Never use provider-wide confirmation as blanket free proof. |
| `/verify` could delete unsaved worktree edits after a manual merge | High | Verify worktree baseline and uncommitted/unmerged diffs before verification/cleanup; fail closed and preserve the user's changes. Add destructive-regression test with unsaved edits. |
| A merged change later undone could still count as completed | Medium | Reconcile completion against current target branch/commit ancestry and diff identity; mark reverted state honestly and reopen/retry according to task state machine. |
| After a manual merge, security review did not see the actual change | Medium | Review the actual merged diff/merge commit and bind review evidence to commit/tree hash; invalidate stale review when diff changes. |
| A short real answer could be mistaken for an account notice | Medium | Use typed provider events/status envelopes, not substring/length heuristics; add short-answer and quota-notice confusion tests. |
| Suggested folders were always `src/`, `tests/`, regardless of repository | Medium | Derive suggestions from observed repository structure and project language/framework; no hardcoded universal folders. |
| Memory history files could overwrite each other | Low | Confirm existing fix with deterministic collision/replay test and safe filename scheme. |
| Command-line views/actions leaked or modified other projects' records | Reported fixed | Retain cross-project isolation tests; recheck after subsequent DB/session changes. |
| Inter-session messages failed to arrive | Reported fixed | Retain delivery/claim/retry/ack tests; verify durable delivery under restart and concurrency. |
| Ctrl+C/crash during verification or merge trapped a change | Reported fixed | Retain process-group cleanup, cancellation state and crash-recovery tests. |

Also specifically re-audit consolidated themes `CON-03`, `CON-09`, `CON-14`, `CON-16`, and `CON-22`, which the current report says are being checked again. Do not mark them fixed without reproducing their acceptance criteria against the current code.

### 8.2 Gate 6 procedure

1. Freeze and record the actual current `main` working tree; preserve all existing uncommitted work. The supplied plan says the last commit is `39acf93` and Stages 3–5 are uncommitted; verify this, do not assume.
2. Capture the final review findings with IDs and map each to `CON-*`, source file, implementation, tests and gate.
3. Fix the open gaps in dependency order, not as isolated one-line patches.
4. Re-run focused tests, related regression tests, full suite and Ruff after all changes. The previous `1,612 passed / 2 skipped` run predates the latest fixes and is not final evidence.
5. Test the installed wheel, not just source-tree imports. Run clean-room installation from outside the iCloud-synced Desktop and unrelated CWD. Verify migration files/package metadata, `pip check`, and `agentos doctor`.
6. Verify graph schema/migrations, SQLite outbox delivery, idempotent graph projection, project-scoped retrieval, Markdown manifest/hash validation, atomic updates, conflict preservation, restart replay and graph-outage fallback using isolated test storage. Back up before any explicitly authorized work on existing user data; do not alter the live DB for tests.
7. Review docs, gap register and release gates. Replace stale status values only with exact evidence and source revision.
8. Run independent code, security, QA and release-gate reviews on the frozen diff. Fix every required finding and repeat.
9. Submit the final Gate 6 evidence to the persistent independent Reviewer. Only a real `ACCEPTED` verdict authorizes Gate 7.
10. Do not commit or push as a hidden Gate 6 requirement. Any commit/push is a separate owner-authorized repository governance action.

### 8.3 Gate 7 procedure — prove the actual architecture

Gate 7 must validate the hierarchical load-balanced design, not only demonstrate the CLI can execute one senior agent.

Use at least two disposable sample projects, from a clean-room installed package, and run:

1. **Simple analysis task:** inference model handles a read-only question and passes factual/evidence validation without senior escalation.
2. **Tool-mediated research task:** a free eligible model receives research/code-intelligence results through ToolBroker Path B or C; record sources, policy decision and outcome.
3. **Multi-model feature task:** ChiefOrchestrator creates a parent objective and a DAG; multiple distinct eligible worker models complete independent analysis/test/research subtasks; a senior coding agent integrates the work; deterministic tests and independent reviews inspect the actual diff.
4. **Bug-fix task:** inference workers produce reproduction/root-cause/test artifacts; coding router selects an eligible coding agent; tests prove the bug fixed and no regression.
5. **Security task:** security-first workflow, separate security review, negative permission tests, no model self-approval, protected merge approval.
6. **Load-balancer test:** with multiple eligible providers configured, create tasks with different roles/capability requirements and demonstrate routing changes according to capabilities, health, quota, quality history and load; verify rejected-candidate reason codes. Do not require all providers to run concurrently on the 8 GB Mac.
7. **Parallelism test:** run independent ready DAG nodes concurrently within resource limits; prove conflicting write paths are sequenced; measure observed max concurrency and no double allocation.
8. **Escalation/failure test:** make a weak worker return incomplete/incorrect output; demonstrate retry/re-route or senior escalation and ensure the parent is not falsely completed.
9. **Approval/merge test:** show checks, review, diff-bound approval, human protected merge, post-merge verification and actual target-branch state.
10. **Restart/recovery test:** interrupt/cancel, restart AgentOS, rehydrate exact worker IDs, resume state, replay messages/outbox, and clean worktrees without deleting unmerged work.
11. **Shared project-memory/context test:** have at least two distinct workers/providers read the same current `INDEX.md`/context revision, receive different role-scoped task packets, query the relevant LadybugDB subgraph, and hand off through `PLAN_OF_ACTIONS.md`, `CURRENT_STATE.md`, `FIXES_TO_PERFORM.md` and task-specific Markdown. Verify a completed accepted task updates graph and affected Markdown through the outbox; the next worker consumes the delta without rereading full history/repository. Exercise stale hash, concurrent update, conflict and restart recovery.
12. **Context efficiency test:** compare full-context baseline with graph + selective Markdown + delta packets on equivalent tasks. Report observed input tokens, context quality, omitted-critical-fact rate and task success; do not claim savings from estimates or smaller prompts that omit required facts.

Collect task success, accepted/rejected worker outputs, free-worker completion rate, escalation/rework rate, senior turns/tokens, all-model token usage, context input/savings metrics, number of files read, graph query and context assembly latency, routing/queue latency, end-to-end time, memory/CPU, failure recovery, and $0 paid usage. Compare against matched senior-only baselines. Repeat improvement cycles when any agreed criterion is missed.

---

## 9. Acceptance criteria for the corrected architecture

AgentOS is not considered to have achieved the intended architecture until evidence demonstrates all of the following:

1. A single root objective becomes a durable parent task with a dependency-aware child DAG.
2. Specialized workforce roles are assigned from task requirements, not fixed provider names.
3. Separate coding-agent, inference and research routes select eligible candidates using verified capability, health, quota, cost and context data.
4. The resource manager dynamically controls admission, concurrency, backpressure and cooldowns.
5. More than one model/provider can contribute to a single objective through different child tasks, subject to the configured resource limits.
6. Free eligible inference models perform useful real work beyond short Q&A, with validated outputs and measurable acceptance/escalation outcomes.
7. Free models can use authorized research/tools via native calling only when verified, or via AgentOS-mediated structured proposals/deterministic retrieval.
8. Weak, unsafe, unsupported or incomplete worker outputs are rejected, retried, rerouted or escalated — never falsely completed.
9. Senior-agent use is reduced only where a free worker's output passes the same acceptance requirements; token savings are measured, not assumed.
10. All writes, verification, review, and merge remain inside the existing permission, ownership, worktree, approval and audit boundaries.
11. Stage 3/4 fixes and all Gate 6/7 checks have independent review records.
12. The graph-backed project memory and shared Markdown context pipeline is durable, project-isolated, versioned, recoverable and measurably reduces repeated context loading without lowering quality.
13. No paid fallback, Docker, cloud deployment, web dashboard, multi-tenant API, unbounded concurrency or cross-platform packaging is silently introduced.

**Final status is `LOCALLY PRODUCTION READY` only after Gate 7 passes on at least two disposable repositories, every required live check has evidence, no BLOCKER/CRITICAL/P0/P1 finding remains open, and the independent Reviewer explicitly accepts the final release candidate.**
