# AgentOS
## Universal Multi-Provider AI Engineering Orchestrator
### Software Architecture & Implementation Specification

**Version:** 1.0  
**Project Type:** Local-first AI engineering platform  
**Primary Developer:** Individual developer  
**Target Platform:** macOS Apple Silicon  
**Initial Providers:** OpenAI Codex, GitHub Copilot CLI, Google Antigravity CLI  
**Primary Objective:** Coordinate multiple AI coding agents across different providers using a unified session registry, task scheduler, communication protocol, and intelligent quota-aware router.

---

# PART 1 — PRODUCT VISION AND REQUIREMENTS

## 1.1 Product vision

Build a local AI engineering workspace that acts as a central control plane for multiple independent coding agents.

The user should be able to submit one engineering objective, and AgentOS should:

1. Understand the objective.
2. Analyse the repository.
3. Decompose the objective into smaller engineering tasks.
4. Identify task dependencies.
5. Discover available AI providers.
6. Check which providers can execute each task.
7. Estimate available quota and usage.
8. Select the most suitable provider for every task.
9. Create or reuse provider sessions.
10. Execute independent tasks concurrently.
11. Allow agents to exchange messages through a central communication layer.
12. Track progress and execution events.
13. Recover failed or interrupted sessions.
14. Verify code changes.
15. Integrate approved changes into the main branch.
16. Present a unified engineering report.

The application must not depend on any single provider.

Replacing Codex, Copilot or Antigravity should only require adding or updating a provider adapter.

## 1.2 Fundamental design principles

- Provider independence.
- Session identity abstraction.
- Capability-based routing.
- Subscription and quota awareness.
- Persistent task state.
- Event-driven communication.
- Concurrent execution with workspace isolation.
- Human approval for risky operations.
- Recoverability after application restarts.
- Minimal resource consumption.
- No forced paid API dependency.
- No provider-specific assumptions inside the central scheduler.

## 1.3 Primary use cases

**UC-01: Multi-provider task delegation**

User submits a task. AgentOS assigns independent subtasks to Codex, Copilot and Antigravity.

**UC-02: Dynamic provider selection**

If a provider is busy, quota-limited or unavailable, the scheduler selects another eligible provider.

**UC-03: Cross-session communication**

Frontend session requests an API contract from backend session. AgentOS delivers the request and routes the response.

**UC-04: Automatic task reassignment**

If a provider fails, AgentOS inspects existing work, checkpoints its state, and reassigns unfinished work safely.

**UC-05: Concurrent feature development**

Multiple coding agents develop independent parts of the same application using isolated Git worktrees.

**UC-06: Independent code verification**

A separate provider reviews implementation results and runs verification procedures.

**UC-07: Persistent sessions**

Application restarts must not destroy task records, session mappings, messages or completed work.

**UC-08: Usage optimisation**

The router should prefer providers with suitable capabilities and available subscription capacity, avoiding unnecessary API expenditure.

---

# PART 2 — SYSTEM ARCHITECTURE

## 2.1 Architectural overview

Use a modular monolith initially, with independent provider worker processes.

Do not start with microservices. The target machine has limited RAM, and the initial system is intended for one developer on one computer.

```mermaid
flowchart TB
    USER[Developer]
    UI[React Dashboard]
    API[FastAPI Application]

    subgraph CORE[AgentOS Core]
        PLANNER[Task Planner]
        ROUTER[Provider Router]
        SCHEDULER[Task Scheduler]
        REGISTRY[Agent and Session Registry]
        BUS[Message Bus]
        MEMORY[Project Memory]
        INTEGRATOR[Integration Manager]
    end

    subgraph PROVIDERS[Provider Adapters]
        CODEX[Codex SDK Adapter]
        COPILOT[Copilot ACP Adapter]
        ANTIGRAVITY[Antigravity ACP Adapter]
    end

    subgraph STORAGE[Persistence]
        DB[(SQLite)]
        EVENTS[Persistent Event Log]
        FS[Project Workspaces]
        GIT[Git Worktrees]
    end

    USER --> UI
    UI <--> API
    API <--> CORE

    PLANNER --> ROUTER
    ROUTER --> SCHEDULER
    SCHEDULER --> REGISTRY

    REGISTRY --> CODEX
    REGISTRY --> COPILOT
    REGISTRY --> ANTIGRAVITY

    CODEX <--> BUS
    COPILOT <--> BUS
    ANTIGRAVITY <--> BUS

    BUS <--> SCHEDULER
    SCHEDULER --> INTEGRATOR

    CORE <--> DB
    BUS --> EVENTS
    MEMORY --> DB
    INTEGRATOR --> GIT
    INTEGRATOR --> FS

    EVENTS --> API
```

## 2.2 Architectural layers

### Layer A: Presentation

Technology:
- React
- TypeScript
- Vite
- Tailwind CSS
- TanStack Query
- Zustand
- WebSocket client

Responsibilities:
- Project management.
- Agent management.
- Session monitoring.
- Task board.
- Provider availability.
- Message history.
- Usage dashboard.
- Human approval interfaces.
- Execution logs.

### Layer B: Application API

Technology:
- Python 3.12+
- FastAPI
- Pydantic
- SQLAlchemy 2
- Alembic
- WebSockets

Responsibilities:
- REST APIs.
- WebSocket event delivery.
- Request validation.
- Authentication for local dashboard.
- Application lifecycle.
- Background worker lifecycle.

### Layer C: Orchestration engine

Responsibilities:
- Task decomposition.
- Dependency resolution.
- Agent selection.
- Provider routing.
- Session lifecycle.
- Task execution.
- Message delivery.
- Retry and recovery.
- Completion verification.

The orchestration engine must contain deterministic business logic. Do not let an LLM directly control database writes, task state transitions, Git operations or approval decisions.

### Layer D: Provider adapters

Each provider must be implemented as an independent adapter conforming to a common interface.

Initial adapters:

1. Codex.
2. GitHub Copilot.
3. Antigravity.

### Layer E: Persistence

Technology:
- SQLite.
- SQLite WAL mode.
- SQLAlchemy.
- Local filesystem.
- Git.

Do not introduce Redis, PostgreSQL, Kafka or Kubernetes in the first release.

---

# PART 3 — PROVIDER INTEGRATION ARCHITECTURE

## 3.1 Unified provider interface

Create an abstract provider interface.

File: `backend/app/providers/base.py`

Every adapter must implement the following logical operations:

```python
class AgentProvider:

    async def health_check(self):
        """Check whether the provider can be launched."""

    async def authenticate_status(self):
        """Determine whether existing account authentication is usable."""

    async def get_capabilities(self):
        """Discover tools, session features and execution capabilities."""

    async def get_availability(self):
        """Return current health, concurrency and quota information."""

    async def create_session(self, config):
        """Create an independent provider conversation."""

    async def resume_session(self, provider_session_id):
        """Resume an existing session if supported."""

    async def send_message(self, provider_session_id, message):
        """Submit a prompt or structured message."""

    async def get_events(self, provider_session_id):
        """Stream progress and result events."""

    async def cancel_session(self, provider_session_id):
        """Interrupt an active execution."""

    async def close_session(self, provider_session_id):
        """Close resources safely."""

    async def get_usage(self):
        """Retrieve documented usage data, if available."""
```

Return strongly typed Pydantic models.

The interface must not expose provider-specific objects to the scheduler.

Create models:

- ProviderHealth
- ProviderCapabilities
- ProviderAvailability
- ProviderUsage
- ProviderSession
- ProviderEvent
- ProviderError
- ProviderExecutionResult

## 3.2 Provider 1 — GitHub Copilot

Integration method: GitHub Copilot CLI with Agent Client Protocol.

Official documentation:

https://docs.github.com/en/copilot/reference/copilot-cli-reference/acp-server

Launch the provider using its documented ACP mode.

Conceptual launch:

```bash
copilot --acp --stdio
```

Implementation requirements:

1. Discover the executable.
2. Verify CLI version and ACP support.
3. Authenticate using the user's existing GitHub login.
4. Start the ACP process through subprocess management.
5. Negotiate protocol capabilities.
6. Create independent sessions.
7. Store returned session IDs.
8. Send prompts through ACP.
9. Listen to session updates.
10. Track tool calls, permissions and completion events.
11. Support cancellation.
12. Handle process failures.
13. Preserve provider session mappings.

Copilot ACP is currently documented as a public-preview capability. Keep the adapter versioned and test protocol compatibility on startup.

Account constraints:

- Read the actual active Copilot plan.
- Do not assume unlimited agent execution because the user is a student.
- Support the plan's AI credit and usage limitations.
- Support automatic model selection where the account does not offer manual model selection.
- Do not make private or undocumented GitHub account API calls to estimate quota.
- Treat explicit rate-limit and quota-exhaustion responses as routing signals.

The user should sign in manually through GitHub CLI/Copilot CLI. Never ask for their password inside AgentOS.

## 3.3 Provider 2 — Antigravity

Integration method: Antigravity CLI with Agent Client Protocol.

Official documentation:

https://antigravity.google/docs/cli/acp/

Launch:

```bash
agy acp
```

Use process-per-session mode when supported:

```bash
agy acp --process-per-session
```

Implementation requirements:

1. Detect Antigravity CLI.
2. Verify the installed version.
3. Confirm account sign-in.
4. Launch ACP subprocesses.
5. Negotiate protocol capabilities.
6. Create sessions.
7. Store provider session identifiers.
8. Send task prompts.
9. Stream session updates.
10. Handle tool permission requests.
11. Support cancellation and graceful shutdown.
12. Handle CLI upgrades and protocol changes.

Usage integration:

The current CLI documents a usage command:

```bash
agy usage --json
```

Use this only when the installed version supports it.

Implement a version and capability check before relying on this command.

Antigravity also provides non-interactive execution through its CLI. Keep that as an optional fallback, not the primary session protocol.

Do not attempt to access internal application databases or scrape private quota endpoints.

## 3.4 Provider 3 — OpenAI Codex

Integration method: Official OpenAI Codex Python SDK.

Documentation:

https://learn.chatgpt.com/docs/codex-sdk

Install:

```bash
pip install openai-codex
```

The SDK can reuse the user's existing Codex authentication.

Responsibilities:

1. Initialize Codex.
2. Create a thread.
3. Store the provider thread ID.
4. Start turns.
5. Stream execution events.
6. Continue existing threads.
7. Capture agent output.
8. Capture usage information returned by execution.
9. Interrupt or terminate work where supported.
10. Close connections safely.

Use a persistent thread for a continuing session and distinct threads for independent work.

Prefer the official SDK over parsing undocumented local Codex files.

If later building richer interactive features, consider the official app-server integration for conversation history, approvals and live streamed events.

Do not hardcode model identifiers. Discover the model options supported by the signed-in account or let Codex use its configured default.

Account constraints:

- Respect the active ChatGPT plan's Codex allowance.
- Never treat the subscription as unlimited API access.
- Treat rate limits and plan restrictions as provider state.
- Separate ChatGPT subscription usage from API billing.

## 3.5 Session identity abstraction

This is a critical part of the entire architecture.

Every AgentOS session must have its own internal UUID.

Never use the provider's ID as the primary key.

Example:

```json
{
  "agentos_session_id": "as_123456",
  "provider": "copilot",
  "provider_session_id": "provider-session-789",
  "agent_id": "backend-agent",
  "task_id": "task_1002",
  "project_id": "project_001",
  "workspace_id": "workspace_backend",
  "status": "running"
}
```

The universal session ID must remain stable even if a provider session is restarted or reassigned.

Store provider session history separately from logical task identity.

Support relationships:

- One task can have several execution attempts.
- One logical agent can have multiple sessions over time.
- One session belongs to one provider.
- A task may move between providers.
- Previous provider sessions must remain available for auditing.

Do not assume a provider's session can be resumed after its retention period or deletion.

---

# PART 4 — AGENT-TO-AGENT COMMUNICATION

## 4.1 Communication model

Agents must not communicate by directly modifying each other's conversation histories.

All cross-agent messages must pass through AgentOS.

AgentOS acts as the central message broker and coordinator.

Communication flow:

```text
Frontend Agent
       |
       | Dependency request
       v
  AgentOS Message Bus
       |
       v
  Task and Session Registry
       |
       | Resolve recipient
       v
 Backend Agent Session
       |
       | Structured response
       v
  AgentOS Message Bus
       |
       v
 Frontend Agent Session
```

## 4.2 Message schema

File: `backend/app/models/message.py`

```json
{
  "message_id": "msg_0001",
  "project_id": "project_001",
  "task_id": "task_1002",
  "from_agent_id": "frontend_agent",
  "to_agent_id": "backend_agent",
  "from_session_id": "as_101",
  "to_session_id": "as_102",
  "message_type": "dependency_request",
  "priority": "high",
  "payload": {
    "requirement": "Create Google OAuth endpoint",
    "endpoint": "POST /auth/google",
    "expected_response": "API contract and implementation status"
  },
  "created_at": "ISO-8601",
  "delivery_status": "pending"
}
```

Supported message types:

- task_assignment
- task_started
- progress_update
- dependency_request
- dependency_response
- clarification_request
- clarification_response
- artifact_ready
- review_request
- review_result
- task_completed
- task_failed
- quota_warning
- provider_unavailable
- reassignment_request
- cancellation_request
- system_notification

## 4.3 Message delivery logic

Implement:

1. Persist message.
2. Validate sender identity.
3. Validate project and task access.
4. Resolve destination AgentOS session.
5. Check destination state.
6. Queue message if destination is busy.
7. Deliver when the recipient accepts a new turn.
8. Record acknowledgement.
9. Track retries.
10. Mark delivered or failed.

If a recipient is unavailable, preserve the message.

Never lose messages because an agent process shuts down.

## 4.4 Safe message forwarding

A message from one agent must be classified as untrusted inter-agent content.

It must not be allowed to:

- Approve its own risky commands.
- Bypass tool permissions.
- Override user instructions.
- Change global security settings.
- Access secrets.
- Authorise destructive operations.

For Codex, use the SDK's external/untrusted message facilities where appropriate.

For ACP providers, preserve sender provenance in the forwarded prompt and keep permission requests under AgentOS approval control.

## 4.5 Shared engineering context

Agents should share structured artifacts, not entire conversation histories.

Create shared project records:

- Architecture specification.
- Task requirements.
- API contracts.
- Database contracts.
- Naming conventions.
- Coding standards.
- Test expectations.
- Decisions log.
- Dependency graph.
- File ownership map.

An agent should receive only the relevant project context, task details, previous decisions and dependencies.

This reduces repeated context consumption and improves execution speed.

---

# PART 5 — TASK PLANNING AND EXECUTION ENGINE

## 5.1 Task decomposition

Create a task planner that transforms a user objective into a validated task graph.

Example input:

"Build a full authentication system."

Expected task plan:

```json
{
  "objective": "Build complete authentication",
  "tasks": [
    {
      "id": "T1",
      "name": "Authentication architecture",
      "role": "architect",
      "dependencies": [],
      "parallelizable": false
    },
    {
      "id": "T2",
      "name": "Database schema",
      "role": "database",
      "dependencies": ["T1"],
      "parallelizable": true
    },
    {
      "id": "T3",
      "name": "Authentication API",
      "role": "backend",
      "dependencies": ["T1", "T2"],
      "parallelizable": true
    },
    {
      "id": "T4",
      "name": "Login and signup UI",
      "role": "frontend",
      "dependencies": ["T1"],
      "parallelizable": true
    },
    {
      "id": "T5",
      "name": "Integration tests",
      "role": "tester",
      "dependencies": ["T3", "T4"],
      "parallelizable": false
    },
    {
      "id": "T6",
      "name": "Independent code review",
      "role": "reviewer",
      "dependencies": ["T5"],
      "parallelizable": false
    }
  ]
}
```

Planner requirements:

- Generate structured JSON.
- Validate task dependencies.
- Detect circular dependencies.
- Identify parallelisable tasks.
- Assign initial role requirements.
- Estimate task complexity.
- Define acceptance criteria.
- Identify shared files.
- Identify required tools.

The planner should never assign actual providers directly. The provider router makes that decision separately.

## 5.2 Task states

Implement these states:

```text
CREATED
PLANNED
READY
QUEUED
ASSIGNED
STARTING
RUNNING
BLOCKED
REVIEW_REQUIRED
VERIFYING
COMPLETED
FAILED
CANCELLED
RETRY_PENDING
```

Implement valid state transitions centrally.

No agent should update a task directly without passing through the task service.

## 5.3 Dependency scheduler

Build a DAG scheduler.

The scheduler must:

1. Identify ready tasks.
2. Check dependency completion.
3. Check concurrency limits.
4. Check provider availability.
5. Check workspace conflicts.
6. Assign a provider.
7. Start execution.
8. Monitor state changes.
9. Release dependent tasks after successful completion.
10. Requeue failed or interrupted tasks according to retry rules.

Use a bounded worker pool.

Initial concurrency defaults:

- Maximum three concurrent coding workers globally.
- Maximum one active session per task.
- Maximum two implementation workers per provider.
- One reviewer slot when required.
- Maximum one task per exclusive workspace.

Make all these settings configurable.

These are starting defaults, not hardcoded limits.

---

# PART 6 — INTELLIGENT PROVIDER ROUTING ENGINE

## 6.1 Routing objective

Choose the best eligible provider for every task.

Do not choose a provider just because it is currently idle.

The routing engine must consider:

- Task type.
- Required capabilities.
- Provider health.
- Authentication status.
- Active sessions.
- Available concurrency slots.
- Observed quota information.
- Estimated execution time.
- Workspace compatibility.
- Previous task success.
- Failure history.
- Context continuity.

## 6.2 Provider eligibility rules

Before scoring providers, eliminate any provider that:

- Is offline.
- Is unauthenticated.
- Does not support the required operation.
- Has reached a known quota limit.
- Cannot work in the selected directory.
- Is currently at its concurrency limit.
- Has an incompatible session state.
- Cannot satisfy the required approval policy.

## 6.3 Routing score

For eligible providers, use a configurable weighted score:

```text
Routing Score =
    0.30 * Capability Match
  + 0.20 * Availability
  + 0.20 * Quota Headroom
  + 0.15 * Expected Speed
  + 0.10 * Workspace Compatibility
  + 0.05 * Historical Reliability
```

All factors must be normalised to 0–100.

Important:

If quota information is unavailable, do not invent a quota score.

Use a separate quota-confidence field.

Support:

- VERIFIED
- OBSERVED
- MANUAL
- UNKNOWN

When quota is UNKNOWN, apply a conservative provider policy.

The scheduler must distinguish between:

1. Provider has an available execution slot.
2. Provider is authenticated.
3. Provider has remaining subscription capacity.
4. Provider can handle the required task.

These are separate dimensions.

## 6.4 Quota monitoring

Create an extensible quota-monitoring interface.

```python
class QuotaMonitor:

    async def fetch_usage(self, provider):
        pass

    async def update_snapshot(self, provider):
        pass

    async def estimate_headroom(self, provider):
        pass

    async def detect_exhaustion(self, provider):
        pass
```

Priority:

1. Official usage endpoint or documented CLI output.
2. Provider-reported rate-limit events.
3. Execution errors indicating exhaustion.
4. User-configured conservative usage limits.
5. UNKNOWN when no reliable source exists.

Do not use browser automation, undocumented APIs, internal databases or account scraping to obtain subscription quotas.

Implement a provider-specific cooldown when rate limits occur.

## 6.5 Routing fallback

Example:

```text
Task arrives
    |
    v
Check provider capabilities
    |
    v
Check authentication
    |
    v
Check availability and quota
    |
    v
Rank eligible providers
    |
    v
Select best provider
    |
    v
Create or resume session
    |
    +---- Success ----> Execute
    |
    +---- Failure ----> Re-evaluate providers
```

Do not immediately retry the same provider indefinitely.

Use exponential backoff and a maximum retry count.

When all providers are unavailable, preserve the task in the queue and notify the user.

---

# PART 7 — WORKSPACE ISOLATION AND GIT MANAGEMENT

## 7.1 Why isolation is mandatory

Multiple agents must not modify the same files concurrently.

Shared working directories create:

- File overwrites.
- Merge conflicts.
- Inconsistent state.
- Broken builds.
- Unpredictable test results.

Use Git worktrees for implementation tasks.

## 7.2 Git architecture

Example:

```text
project/
    main

worktrees/
    agentos-task-frontend/
    agentos-task-backend/
    agentos-task-tests/
    agentos-task-docs/
```

Each task receives:

- Dedicated branch.
- Dedicated workspace.
- Assigned file scope.
- Task-specific instructions.
- Commit history.
- Test results.

## 7.3 Workspace manager

Implement:

```python
class WorkspaceManager:

    async def create_worktree(self, project_id, task_id):
        pass

    async def assign_file_ownership(self, task_id, files):
        pass

    async def inspect_changes(self, task_id):
        pass

    async def run_validation(self, task_id):
        pass

    async def prepare_merge(self, task_id):
        pass

    async def cleanup_worktree(self, task_id):
        pass
```

## 7.4 Conflict management

If two agents need to edit the same file:

1. Detect the conflict before execution.
2. Re-plan the tasks or introduce a shared contract.
3. Assign exclusive ownership where possible.
4. Queue dependent changes.
5. Never automatically discard an agent's modifications.
6. Require review before resolving ambiguous merges.

## 7.5 Integration manager

The integration manager must:

- Inspect task diffs.
- Verify ownership.
- Run tests.
- Run formatting and linting.
- Detect merge conflicts.
- Create a merge proposal.
- Require approval for risky integration.
- Merge only after required checks pass.

Never let an implementation worker directly modify the protected main branch.

---

# PART 8 — MEMORY AND CONTEXT MANAGEMENT

## 8.1 Persistent memory architecture

AgentOS should have four memory categories.

**Global memory**

Stores general project-agnostic engineering rules.

**Project memory**

Stores architecture, requirements, coding conventions and decisions for a repository.

**Task memory**

Stores current task instructions, dependencies, progress and intermediate artifacts.

**Session memory**

Stores provider-specific conversation mappings, execution history and latest checkpoints.

## 8.2 Context packet

When assigning work, build a context packet:

```json
{
  "project_summary": "...",
  "task_description": "...",
  "acceptance_criteria": [],
  "architecture_constraints": [],
  "relevant_files": [],
  "api_contracts": [],
  "dependencies": [],
  "previous_decisions": [],
  "assigned_file_ownership": [],
  "verification_commands": []
}
```

Do not include entire repository contents by default.

Use retrieval for relevant documentation and file excerpts.

## 8.3 Memory optimisation

- Cache repository summaries.
- Cache dependency maps.
- Store architecture decisions once.
- Pass summaries between agents.
- Avoid repeatedly sending large instructions.
- Compact long task history into checkpoints.
- Preserve original messages for audit and recovery.

Do not introduce a vector database in the first version.

SQLite FTS5 is sufficient for initial project-document retrieval.

---

# PART 9 — DATABASE DESIGN

Use SQLite with SQLAlchemy 2 and Alembic migrations.

Enable WAL mode, foreign keys and appropriate busy timeouts.

Create the following tables.

## 9.1 projects

- id
- name
- root_path
- repository_url
- default_branch
- project_summary
- created_at
- updated_at

## 9.2 providers

- id
- provider_type
- display_name
- executable_path
- health_status
- authentication_status
- capabilities_json
- concurrency_limit
- enabled
- last_health_check
- created_at

## 9.3 provider_usage

- id
- provider_id
- usage_source
- usage_value
- quota_remaining
- quota_confidence
- quota_status
- observed_at

All unknown quota fields must accept NULL.

## 9.4 agents

- id
- logical_role
- display_name
- provider_preference
- capability_profile
- system_instructions
- enabled
- created_at

An agent role must be independent of its provider.

## 9.5 tasks

- id
- project_id
- parent_task_id
- name
- description
- role_required
- priority
- complexity
- status
- assigned_agent_id
- assigned_provider_id
- workspace_id
- acceptance_criteria
- created_at
- started_at
- completed_at

## 9.6 task_dependencies

- id
- task_id
- depends_on_task_id
- dependency_type

## 9.7 sessions

- id
- agent_id
- provider_id
- provider_session_id
- project_id
- task_id
- workspace_id
- status
- last_event_at
- created_at
- closed_at

Use UUIDs for internal IDs.

Enforce a unique constraint on provider ID and provider session ID where appropriate.

## 9.8 messages

- id
- project_id
- task_id
- from_session_id
- to_session_id
- message_type
- payload_json
- delivery_status
- retry_count
- created_at
- delivered_at

## 9.9 provider_events

- id
- provider_id
- session_id
- event_type
- payload_json
- event_timestamp
- received_at

## 9.10 workspaces

- id
- project_id
- task_id
- branch_name
- worktree_path
- status
- created_at
- cleaned_at

## 9.11 approvals

- id
- task_id
- session_id
- action_type
- action_description
- approval_status
- requested_at
- resolved_at

## 9.12 artifacts

- id
- project_id
- task_id
- session_id
- artifact_type
- file_path
- checksum
- metadata_json
- created_at

## 9.13 audit_logs

- id
- actor_type
- actor_id
- action
- resource_type
- resource_id
- result
- metadata_json
- created_at

Store timestamps in UTC.

Use database migrations for every schema modification.

---

# PART 10 — API DESIGN

Use versioned REST APIs.

Base path:

`/api/v1`

## Projects

```text
POST   /projects
GET    /projects
GET    /projects/{project_id}
DELETE /projects/{project_id}
```

## Providers

```text
GET    /providers
POST   /providers/discover
GET    /providers/{provider_id}
POST   /providers/{provider_id}/health-check
GET    /providers/{provider_id}/usage
PATCH  /providers/{provider_id}/settings
```

## Agents

```text
GET    /agents
POST   /agents
GET    /agents/{agent_id}
PATCH  /agents/{agent_id}
DELETE /agents/{agent_id}
```

## Tasks

```text
POST   /tasks
GET    /tasks
GET    /tasks/{task_id}
POST   /tasks/{task_id}/plan
POST   /tasks/{task_id}/start
POST   /tasks/{task_id}/pause
POST   /tasks/{task_id}/cancel
POST   /tasks/{task_id}/retry
POST   /tasks/{task_id}/reassign
```

## Sessions

```text
GET    /sessions
GET    /sessions/{session_id}
GET    /sessions/{session_id}/events
POST   /sessions/{session_id}/message
POST   /sessions/{session_id}/cancel
POST   /sessions/{session_id}/resume
```

## Communication

```text
POST   /messages
GET    /messages
GET    /messages/{message_id}
POST   /messages/{message_id}/retry
```

## Approvals

```text
GET    /approvals
GET    /approvals/{approval_id}
POST   /approvals/{approval_id}/approve
POST   /approvals/{approval_id}/reject
```

## WebSocket

```text
/ws/events
```

Use WebSockets for live dashboard updates.

Suggested events:

- provider.connected
- provider.disconnected
- provider.quota_warning
- agent.started
- agent.progress
- agent.blocked
- agent.completed
- task.created
- task.assigned
- task.started
- task.completed
- task.failed
- message.created
- message.delivered
- approval.required
- workspace.changed
- integration.completed

Implement a persistent event log, event IDs and replay from the last acknowledged event.

Do not rely on WebSockets as the source of truth. The database must remain authoritative.

---

# PART 11 — FRONTEND DASHBOARD DESIGN

Build a professional developer-oriented dashboard.

Use a dark-first interface with a responsive layout.

## 11.1 Overview

Display:

- Total projects.
- Active tasks.
- Active sessions.
- Available providers.
- Busy providers.
- Blocked agents.
- Failed jobs.
- Current concurrency.
- Usage snapshots.
- Recent activity.

## 11.2 Provider manager

Each provider card should show:

- Provider name.
- Authentication status.
- Health status.
- Available execution slots.
- Active sessions.
- Quota status.
- Quota confidence.
- Last health check.
- Enable/disable controls.

Do not display fabricated percentages.

If exact quota is unavailable, show:

`Quota information unavailable`

## 11.3 Agent manager

Display:

- Logical role.
- Selected provider.
- Current session.
- Current task.
- Status.
- Last activity.
- Workspace.
- Current execution stage.

Allow users to pause, resume and cancel tasks.

## 11.4 Session explorer

Display every session with:

- AgentOS session ID.
- Provider session ID.
- Provider.
- Task.
- Start time.
- Status.
- Latest activity.
- Event history.
- Message history.

Provide the ability to inspect a session's output and send a message where supported.

## 11.5 Task board

Implement Kanban columns:

- Backlog.
- Ready.
- Running.
- Blocked.
- Review.
- Completed.
- Failed.

Allow manual reassignment and priority changes.

## 11.6 Communication viewer

Show conversations between logical agents.

Display:

- Sender agent.
- Recipient agent.
- Sender session.
- Recipient session.
- Message type.
- Timestamp.
- Delivery status.
- Related task.

## 11.7 Usage dashboard

Show:

- Provider usage snapshots.
- Verified versus estimated usage.
- Tasks executed per provider.
- Provider failure rate.
- Average execution time.
- Retry count.
- Model or token usage when exposed.
- Estimated API spending only when actual API billing data is available.

Subscription usage and API costs must remain separate.

## 11.8 Settings

Allow configuration of:

- Maximum global concurrency.
- Provider concurrency.
- Provider preferences.
- Routing weights.
- Retry limits.
- Approval policy.
- Workspace paths.
- Tool permissions.
- Provider executable paths.
- Automatic execution mode.

---

# PART 12 — SECURITY AND PERMISSION ARCHITECTURE

Security is a first-class requirement.

## 12.1 Local security

- Bind the application to `127.0.0.1` by default.
- Do not expose the dashboard to the public internet.
- Add a local access token or equivalent protection.
- Restrict CORS to the application origin.
- Protect mutating requests against CSRF.
- Validate project and workspace paths.
- Do not expose provider credentials to the frontend.

## 12.2 Credential handling

- Reuse provider-managed authentication.
- Do not collect passwords.
- Do not store raw OAuth credentials in SQLite.
- Do not store API keys in source files.
- Prefer macOS Keychain for any optional application-managed secrets.
- Redact secrets from logs and agent messages.
- Use a minimal environment when spawning child processes.

## 12.3 Command execution

Never use unrestricted shell execution as the default.

Use explicit permission policies.

Classify operations:

**Low risk**
- Read project files.
- Search source code.
- Run approved tests.
- Run formatting.
- Inspect Git status.

**Medium risk**
- Edit files.
- Install development dependencies.
- Create Git branches.
- Create worktrees.

**High risk**
- Delete project files.
- Modify credentials.
- Change security configuration.
- Push commits.
- Merge protected branches.
- Deploy services.
- Access directories outside the project.

High-risk operations require explicit user approval.

Never pass an unrestricted permission-bypass flag to a provider.

## 12.4 Approval engine

AgentOS must be able to stop execution when an approval is required.

The approval UI should show:

- Requested action.
- Requesting provider.
- Logical agent.
- Session ID.
- Affected files.
- Reason.
- Risk classification.

Approvals must be explicit and auditable.

---

# PART 13 — FAILURE RECOVERY AND RELIABILITY

## 13.1 Provider failure

If a provider disconnects:

1. Mark the provider as DEGRADED or OFFLINE.
2. Stop sending new work.
3. Preserve all session mappings.
4. Inspect the current task status.
5. Inspect existing workspace changes.
6. Record a recovery checkpoint.
7. Determine whether the task can be safely resumed.
8. Resume or reassign.
9. Notify the user.

## 13.2 Duplicate execution protection

Implement idempotency keys for:

- Task assignment.
- Session creation.
- Message delivery.
- Provider execution.
- Workspace creation.
- Merge proposals.

A duplicate event must not create duplicate sessions or repeat destructive actions.

## 13.3 Process recovery

Persist subprocess metadata:

- PID.
- Provider ID.
- Start time.
- Associated session.
- Last heartbeat.
- Exit code.
- Process state.

After a restart, inspect process liveness, reattach where supported or classify the session as orphaned.

Do not assume that a child process is still executing merely because the database says RUNNING.

## 13.4 Retry policy

Use exponential backoff.

Example:

```text
Attempt 1: immediate
Attempt 2: 5 seconds
Attempt 3: 15 seconds
Attempt 4: 45 seconds
```

Make the retry count configurable.

Never retry indefinitely.

Do not retry tasks after an ambiguous partial filesystem change until the worktree has been inspected.

---

# PART 14 — TESTING STRATEGY

Testing must be implemented alongside the product, not at the end.

## 14.1 Unit tests

Test:

- Task state transitions.
- Dependency resolver.
- Routing algorithm.
- Quota confidence handling.
- Session mapping.
- Message validation.
- Message delivery.
- Retry logic.
- Provider error handling.
- Workspace locks.

## 14.2 Provider contract tests

Create a common test suite that every provider adapter must pass.

For each provider:

1. Detect executable.
2. Validate version.
3. Initialize connection.
4. Discover capabilities.
5. Create session.
6. Send prompt.
7. Receive event.
8. Complete execution.
9. Cancel execution.
10. Close process.
11. Handle missing authentication.
12. Handle rate-limit errors.
13. Reconnect after interruption.

Include mock providers so testing never consumes real subscription credits unnecessarily.

## 14.3 Integration tests

Test:

- Codex and Antigravity run simultaneously.
- Copilot and Antigravity run simultaneously.
- Three providers execute different tasks.
- One agent sends a dependency request to another.
- A blocked task resumes after a dependency is resolved.
- Provider failover occurs safely.
- Duplicate events do not create duplicate work.
- A server restart preserves task state.
- A failed merge does not destroy work.

## 14.4 End-to-end test

Use a disposable Git repository.

Test objective:

"Create a small CRUD application with frontend, backend and tests."

Expected:

- Planner creates a valid DAG.
- Multiple providers are selected.
- Multiple sessions are created.
- Sessions have independent IDs.
- Agents receive separate tasks.
- Agents exchange messages.
- Tasks finish.
- Code is reviewed.
- Tests pass.
- Results are visible in the dashboard.
- A merge proposal is created.

## 14.5 Performance targets

Initial engineering targets:

- Dashboard becomes usable within 3 seconds on the local machine.
- Typical task status updates appear within 1 second of receiving the underlying event.
- No more than three active coding processes by default.
- No lost persisted task or message records after a normal restart.
- Session and task records remain consistent under concurrent updates.
- UI remains responsive while agents execute.

These are test targets, not guaranteed provider execution times.

---

# PART 15 — RECOMMENDED REPOSITORY STRUCTURE

Use a monorepo.

```text
agentos/
│
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   ├── config.py
│   │   │
│   │   ├── api/
│   │   │   ├── projects.py
│   │   │   ├── providers.py
│   │   │   ├── agents.py
│   │   │   ├── tasks.py
│   │   │   ├── sessions.py
│   │   │   ├── messages.py
│   │   │   └── approvals.py
│   │   │
│   │   ├── core/
│   │   │   ├── orchestrator.py
│   │   │   ├── planner.py
│   │   │   ├── scheduler.py
│   │   │   ├── router.py
│   │   │   ├── registry.py
│   │   │   ├── message_bus.py
│   │   │   ├── quota_manager.py
│   │   │   ├── recovery.py
│   │   │   └── integration_manager.py
│   │   │
│   │   ├── providers/
│   │   │   ├── base.py
│   │   │   ├── acp_client.py
│   │   │   ├── codex/
│   │   │   │   ├── adapter.py
│   │   │   │   └── mapper.py
│   │   │   ├── copilot/
│   │   │   │   ├── adapter.py
│   │   │   │   └── mapper.py
│   │   │   └── antigravity/
│   │   │       ├── adapter.py
│   │   │       └── mapper.py
│   │   │
│   │   ├── database/
│   │   │   ├── models.py
│   │   │   ├── repositories.py
│   │   │   └── migrations/
│   │   │
│   │   ├── models/
│   │   │   ├── task.py
│   │   │   ├── session.py
│   │   │   ├── message.py
│   │   │   ├── provider.py
│   │   │   └── events.py
│   │   │
│   │   ├── workspaces/
│   │   │   ├── manager.py
│   │   │   ├── git_manager.py
│   │   │   └── file_locks.py
│   │   │
│   │   ├── security/
│   │   │   ├── permissions.py
│   │   │   ├── approvals.py
│   │   │   └── secret_redaction.py
│   │   │
│   │   ├── services/
│   │   │   ├── project_service.py
│   │   │   ├── task_service.py
│   │   │   ├── session_service.py
│   │   │   └── event_service.py
│   │   │
│   │   └── tests/
│   │
│   ├── pyproject.toml
│   └── alembic.ini
│
├── frontend/
│   ├── src/
│   │   ├── components/
│   │   ├── pages/
│   │   ├── layouts/
│   │   ├── hooks/
│   │   ├── services/
│   │   ├── stores/
│   │   ├── types/
│   │   └── App.tsx
│   └── package.json
│
├── shared/
│   ├── schemas/
│   └── event-contracts/
│
├── docs/
│   ├── architecture.md
│   ├── provider-integrations.md
│   ├── communication-protocol.md
│   ├── database-schema.md
│   ├── security-model.md
│   ├── adr/
│   └── implementation/
│
├── scripts/
│   ├── setup.sh
│   ├── doctor.sh
│   └── start.sh
│
├── tests/
│   ├── integration/
│   ├── contract/
│   └── e2e/
│
├── .env.example
├── .gitignore
├── README.md
└── Makefile
```

Do not create every file as an empty placeholder. Build the structure as the corresponding components are implemented.

---

# PART 16 — IMPLEMENTATION ROADMAP

Build the system in the following order.

## Milestone 0 — Environment discovery and integration proof

Objective: Verify the actual provider capabilities before building around them.

Tasks:

- Inspect macOS and Python versions.
- Detect Git.
- Detect Codex CLI and authentication.
- Detect Copilot CLI and ACP support.
- Detect Antigravity CLI and ACP support.
- Detect Antigravity usage command support.
- Verify the official Codex Python SDK installation.
- Run small, inexpensive provider smoke tests.
- Record provider executable paths and versions.

Deliverables:

- `docs/provider-integrations.md`
- `scripts/doctor.sh`
- Provider capability report.
- Environment requirements.

Acceptance criteria:

- No fabricated provider capabilities.
- Every executable's availability is verified.
- Unsupported operations are recorded.
- Authentication is performed through official provider tooling.

## Milestone 1 — Backend foundation

Objective: Build the core application.

Tasks:

- Initialize FastAPI.
- Configure Pydantic.
- Configure SQLAlchemy.
- Add SQLite persistence.
- Configure Alembic.
- Implement database models.
- Implement provider registry.
- Implement session registry.
- Implement task service.
- Implement event log.
- Add application configuration.

Acceptance criteria:

- Application starts locally.
- Database migrations work.
- Projects, providers, sessions and tasks can be stored.
- IDs remain stable across restart.
- Unit tests pass.

## Milestone 2 — Unified provider adapters

Objective: Connect real coding agents.

Implementation order:

1. Antigravity ACP.
2. GitHub Copilot ACP.
3. Codex Python SDK.

For every integration:

- Create adapter.
- Add capability discovery.
- Add authentication checks.
- Implement session creation.
- Implement session mapping.
- Implement prompt delivery.
- Implement event streaming.
- Implement graceful cancellation.
- Implement error mapping.
- Add provider contract tests.

Acceptance criteria:

- Every provider passes its own smoke test.
- The same internal session interface works across providers.
- Provider-specific identifiers are correctly mapped.
- Real agent output is visible in logs.
- No credentials are written to application databases.

## Milestone 3 — Task planner and scheduler

Objective: Delegate tasks automatically.

Tasks:

- Structured task planning.
- Dependency graph creation.
- Cycle detection.
- Readiness evaluation.
- Worker pool.
- Concurrency control.
- Task assignment.
- Provider selection.
- Retry handling.
- Task-state persistence.

Acceptance criteria:

- One objective can create multiple tasks.
- Independent tasks execute concurrently.
- Dependent tasks wait correctly.
- Provider capacity is respected.
- Failed jobs do not disappear.

## Milestone 4 — Message bus and session communication

Objective: Enable genuine agent collaboration.

Tasks:

- Structured messages.
- Sender and recipient resolution.
- Session mapping.
- Message persistence.
- Delivery queue.
- Acknowledgements.
- Retry mechanism.
- Blocked-agent notification.
- Dependency requests.
- Context packet generation.

Acceptance criteria:

- An agent can request work from another agent.
- AgentOS delivers it to the correct provider session.
- Responses are linked to the original request.
- Messages survive process restarts.
- Agent messages cannot override user approval requirements.

## Milestone 5 — Workspace and Git management

> **Implementation reconciliation (2026-12-19):** Completed locally in `backend/app/workspaces/` (`ownership.py`, `locks.py`, `integration.py`, `verification.py`, `proposals.py`), Alembic migration `d4e2f8a1b305`, and CLI commands (`workspaces`, `tasks ownership`, `integration`). See [docs/agentos_build.md](agentos_build.md), [ADR-005](adr/0005-workspace-ownership-locking-integration.md), and [MILESTONE_5_REPORT.md](implementation/MILESTONE_5_REPORT.md). All architectural requirements below remain intact.

Objective: Safely run parallel coding work.

Tasks:

- Git repository validation.
- Branch creation.
- Worktree manager.
- File ownership.
- Workspace locks.
- Diff inspection.
- Test execution.
- Integration proposals.
- Merge approvals.

Acceptance criteria:

- Independent tasks receive isolated worktrees.
- Two agents cannot unknowingly edit the same owned files.
- Failed tasks preserve their changes.
- Main branch remains protected.
- Merge proposals are auditable.

## Milestone 6 — Intelligent quota-aware routing

> **Implementation reconciliation (2026-12-19):** Completed in `backend/app/inference/` with a strict two-category provider architecture (keeping coding-agent sessions separate from single-request inference workers), Ollama/Groq/Gemini adapters, Alembic migration `e5f3a9b2c406`, 7 routing modes, budget/paid-spend guards (`paid_api_usage.enabled=False`), permission-controlled tool execution reusing M5 ownership/locks, and CLI commands (`models`, `inference`, `routing`, `queue`, `usage`, `providers configure`). Verified offline (`56 passed, 2 skipped`) and with real local Ollama `gemma3:1b` (`1 passed in 4.92s`). See [docs/agentos_build.md](agentos_build.md), [ADR-006](adr/0006-inference-pool-and-routing.md), and [MILESTONE_6_REPORT.md](implementation/MILESTONE_6_REPORT.md). All architectural requirements below remain intact.

Objective: Distribute tasks across providers intelligently.

Tasks:

- Health polling.
- Capacity tracking.
- Quota telemetry.
- Confidence levels.
- Routing scoring.
- Provider preferences.
- Automatic fallback.
- Cooldowns.
- Cost and usage reports.

Acceptance criteria:

- Busy providers are excluded when their execution capacity is full.
- Known exhausted providers are excluded.
- Unknown quota is never represented as unlimited.
- Routing decisions are recorded with explanations.
- Tasks can be reassigned without losing previous results.

## Milestone 7 — Dashboard

> **Implementation reconciliation (2026-12-19):** AgentOS remains CLI-first (no mandatory web dashboard). Milestones 7–10 delivered hierarchical delegation & local MCP server (`backend/app/delegation/`, `backend/app/mcp/`), separate coding-agent routing & adaptive metrics (`backend/app/routing/`), verification & bounded self-correction (`backend/app/verification/`), and the original interactive coding terminal (`backend/app/tui/`, launched via `python -m app`). See [MILESTONES_7_10_REPORT.md](implementation/MILESTONES_7_10_REPORT.md) and `.agentos/implementation_state.json`. All original requirements below remain preserved for future optional UI work.

Objective: Provide one central management interface.

Tasks:

- Overview screen.
- Provider manager.
- Agent manager.
- Session explorer.
- Task board.
- Communication viewer.
- Usage dashboard.
- Approval centre.
- Settings.
- WebSocket event updates.

Acceptance criteria:

- All three providers appear in the dashboard when connected.
- Live progress is displayed.
- Session and task history can be inspected.
- Provider availability is distinguishable from quota availability.
- Manual intervention works.

## Milestone 8 — Recovery, security and production readiness

> **V3 reconciliation (2026-12-19):** AgentOS V3 adds 7-provider universal free-model orchestration (`EligibilityEngine`, strict `FREE_ONLY` default, `ModelHealthMonitor`, `TaskTier.L4` guard), validated embedded LadybugDB `0.23.1` graph memory, incremental Python AST indexing, serialized Markdown memory with SQLite outbox sync, `SessionBootstrapEngine`, 21 typed MCP tools, Alembic `f6a4b1c3d507`, and `graph`/`memory`/`context` CLI + TUI commands. Verified `72 passed, 2 skipped` + real Ollama `gemma3:1b` smoke (`2.72s`). See [V3_COMPLETION_REPORT.md](implementation/V3_COMPLETION_REPORT.md) and [ADR-007](adr/0007-graph-memory-and-markdown-sync.md).

Tasks:

- Recovery service.
- Orphan process detection.
- Idempotency.
- Permission policies.
- Approval workflow.
- Secret redaction.
- Local access protection.
- Provider disconnect handling.
- Backup and restore.
- Documentation.
- End-to-end testing.

Acceptance criteria:

- Application restart preserves records.
- Provider failure does not corrupt tasks.
- Destructive operations require approval.
- No provider can write outside its authorised workspace.
- Full end-to-end workflow passes.

---

# PART 17 — RESOURCE AND COST OPTIMISATION

## 17.1 Initial resource profile

Target: Apple Silicon Mac with 8 GB RAM.

Design constraints:

- No local large language models required.
- No Docker dependency in the MVP.
- No Redis dependency.
- No heavy vector database.
- One backend process.
- One frontend development server.
- Bounded provider subprocesses.
- SQLite instead of external database.
- Lazy loading of historical session data.

## 17.2 Execution settings

Initial configuration:

```yaml
orchestration:
  max_global_workers: 3
  max_workers_per_provider: 2
  max_active_sessions_per_task: 1
  scheduler_interval_seconds: 3

routing:
  strategy: capability_quota_aware
  allow_unknown_quota: true
  conservative_unknown_quota: true

memory:
  strategy: structured_context
  use_vector_database: false
  cache_repository_summary: true

recovery:
  max_retries: 3
  exponential_backoff: true

security:
  default_approval_mode: required_for_high_risk
  protect_main_branch: true
  bind_host: 127.0.0.1
```

Validate this configuration with Pydantic. Do not let arbitrary YAML values bypass security policies.

## 17.3 Cost management rules

1. Use existing subscription authentication where officially supported.
2. Do not use API billing by default.
3. Use API providers only when explicitly configured by the user.
4. Track actual model usage only when supplied by the provider.
5. Avoid unnecessary repeated repository analysis.
6. Do not spawn additional agents for trivial tasks.
7. Reuse sessions for logically continuing work.
8. Avoid passing entire conversation histories between agents.
9. Use deterministic code for routing and validation.
10. Keep an upper bound on worker concurrency.

## 17.4 Optional future API provider

LiteLLM may be added in a later phase for genuine API-key-based providers.

It must be an optional model-access integration, not a mechanism to convert consumer subscriptions into API access.

---

# PART 18 — ENGINEERING DECISION RECORDS

Create architectural decision records before major implementation changes.

Initial decisions:

**ADR-001: Modular monolith**

Use a modular FastAPI application. Avoid microservices until there is a real scaling requirement.

**ADR-002: ACP for compatible providers**

Use ACP for Copilot and Antigravity. Keep their adapter implementations separate.

**ADR-003: Native Codex SDK**

Use the official Codex SDK for programmatic conversation and execution control.

**ADR-004: Internal session IDs**

All session references use AgentOS UUIDs with provider-specific IDs stored separately.

**ADR-005: Central communication**

All inter-agent messages pass through the AgentOS message broker.

**ADR-006: Deterministic scheduler**

Use deterministic task-state transitions and DAG scheduling. An LLM may propose tasks but cannot arbitrarily override execution policies.

**ADR-007: SQLite first**

Use SQLite for the single-user MVP. Migrate only when workload justifies it.

**ADR-008: Worktree isolation**

Every concurrent coding task must have its own isolated Git worktree.

**ADR-009: Human approval gates**

High-risk operations require explicit user approval.

**ADR-010: Quota transparency**

Unknown subscription quota must always be represented as unknown.

**ADR-011: Provider abstraction**

No business logic may directly depend on a specific provider implementation.

**ADR-012: No API billing by default**

Subscription and API usage must remain separate.

---

# PART 19 — ACCEPTANCE CRITERIA FOR VERSION 1.0

Version 1.0 is complete only when all the following are true.

1. The application starts locally.
2. All provider adapters are discoverable.
3. Copilot can be launched via ACP.
4. Antigravity can be launched via ACP.
5. Codex can be controlled through its official SDK.
6. AgentOS creates internal session IDs.
7. Provider session IDs are mapped correctly.
8. Multiple independent tasks can be created.
9. The scheduler can assign different tasks to different providers.
10. At least two real providers can execute concurrently.
11. The communication broker delivers messages between sessions.
12. Dependencies correctly block and release tasks.
13. Provider failure triggers safe recovery.
14. Quota status is tracked without invented numbers.
15. Git worktrees isolate concurrent code changes.
16. The dashboard displays task and session state.
17. Agent progress is streamed.
18. Approval requests work.
19. Application restarts preserve state.
20. The complete end-to-end integration test passes.

Do not claim Version 1.0 is complete just because the dashboard looks finished.

---

# PART 20 — IMPLEMENTATION INSTRUCTIONS FOR GITHUB COPILOT

You are acting as the principal software architect, senior backend engineer, distributed systems engineer, AI agent engineer, AI/ML engineer and technical lead for this project.

You must implement AgentOS according to the complete architecture and specification in this document.

You are responsible for making sound engineering decisions, maintaining code quality and ensuring all modules work together.

## Development instructions

1. Start by inspecting the existing repository.
2. If it is empty, scaffold the monorepo.
3. Create `docs/architecture.md`.
4. Create the initial ADR documents.
5. Create `docs/implementation/roadmap.md`.
6. Convert the implementation milestones into a persistent checklist.
7. Before implementing a provider, inspect its current official documentation.
8. Verify actual installed commands, protocol versions and SDK APIs.
9. Do not invent provider methods or session capabilities.
10. Do not use undocumented quota endpoints.
11. Do not assume subscription entitlements are unlimited.
12. Use mocks for expensive provider tests.
13. Keep provider adapters independent.
14. Implement the database before implementing business workflows that depend on it.
15. Implement interfaces and typed contracts before implementation classes.
16. Use migrations for database changes.
17. Add tests alongside every major component.
18. Run linting, type checking and tests after each milestone.
19. Maintain a working application throughout development.
20. Never remove functioning components simply to simplify implementation.

## Critical architecture requirements

- Keep internal task identity independent of provider identity.
- Keep AgentOS session identity independent of provider session identity.
- Keep logical agent roles independent of providers.
- Enforce workspace isolation.
- Use a persistent message bus.
- Use a deterministic scheduler.
- Validate LLM-generated task plans before execution.
- Use explicit quota-confidence levels.
- Avoid unnecessary framework dependencies.
- Use asynchronous I/O correctly.
- Prevent duplicate execution.
- Preserve incomplete work during recovery.
- Protect user credentials and project files.

## AI engineering requirements

The task planner must produce structured, validated task graphs.

The routing engine must use capability and availability data, not arbitrary LLM recommendations alone.

The context manager must deliver targeted project context to each agent.

The scheduler must support concurrent and dependent tasks.

The verification engine must inspect actual code diffs and test outputs.

Use LLM reasoning where it improves engineering decisions. Use regular code for state management, scoring, security, persistence, scheduling and validation.

Do not introduce LangGraph merely for appearance. The first release should use a deterministic DAG scheduler. LangGraph can be considered later if the workflow genuinely needs more complex stateful reasoning, branching and resumable agent control.

## Execution discipline

Do not attempt to generate the entire codebase in one response.

Build milestone by milestone.

After each milestone:

1. Report files created or modified.
2. Explain architectural decisions.
3. Run relevant tests.
4. Show the test results.
5. Identify incomplete functionality.
6. Update the implementation checklist.
7. Fix failures before declaring completion.

Do not mark unimplemented provider integrations as complete.

When a provider's API or CLI does not support a required action, record the limitation and implement the safest available fallback.

## Initial task

Begin with Milestone 0 and Milestone 1.

First inspect the machine and repository, verify provider prerequisites, create the architecture documentation and scaffold the backend foundation.

Then implement the provider contracts and the first mock adapter.

Do not start building all three real provider integrations before the provider contracts and mock execution system are tested.

Once the foundation is stable, continue through the remaining milestones in order.

The final result must be an operational multi-provider engineering system, not a static dashboard or a collection of disconnected agent sessions.