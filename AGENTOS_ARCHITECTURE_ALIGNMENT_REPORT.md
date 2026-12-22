# AgentOS: architecture alignment report

**22 December 2026.** Compares `AGENTOS_CORRECTED_TARGET_ARCHITECTURE.md` (the owner's design, newest version with project memory) with the code. Source: branch `main`, HEAD `39acf93`, 229 uncommitted paths, one worktree. Paths are below `backend/app`. Three read-only surveys of the code produced the mapping; nothing was run for it. "Tests only" means that no live command uses the part.

> **Update, same day:** sections 1, 3 and 6 describe the code before the work. Section 11 shows what was built since and how it is tested. Two independent reviews on 22 December, at night, found 7 serious and 15 medium problems in it (F-30 to F-54). They were fixed, and both reviewers accepted the result after four rounds. No real agent or model has used it.

## 1. How the earlier plan went wrong

`CURRENT_STATE.md` described AgentOS as "free layer, then senior layer". That was more than bad wording. The live path really works that way today:

- The terminal takes the first ready step, runs it, and stops at the first change (`tui/shell.py`, `run_objective`). Nothing runs in parallel.
- A fixed list of roles decides whether a step goes to a free model or a senior (`services/delegated_step_service.py`). The step's needs do not.
- The parallel runner, the senior router, the tool broker, the research engine and the task allocator's result are **not connected**.
- Accepted work never reaches project memory or the graph. Senior agents get no project memory at all.
- Small models are kept from drafting by a fixed rule of 7 billion parameters.
- `confirm-free` allowed a whole account. That is already replaced by approval of single models.

## 2. Target

`You → ChiefOrchestrator → WorkflowEngine → parent and child tasks → IntelligentTaskAllocator → routing and admission → workers → quality gate → review and checks → worktree → your approval → merge → SQLite and outbox → graph → shared context → next worker`

Four routing planes share one policy, one resource manager and one task graph:

| Plane | Component | Workers |
|---|---|---|
| Senior coding | `CodingAgentRouter` | Antigravity, Copilot, Codex |
| Inference | `InferenceRouter`, `InferenceWorkerPool` | Ollama, hosted models allowed one by one |
| Research | `ResearchEngine` | Search providers, page retrieval |
| Tools | `ToolBroker`, `ToolRegistry` | Code intelligence, project search, checks |

## 3. What exists

| Component | Where | State | Missing |
|---|---|---|---|
| ChiefOrchestrator | `workforce/orchestrator.py` | Plans live, does not supervise | Owning the loop, escalation, final state |
| WorkflowEngine | `workforce/workflows.py` | Live: root task, children, dependencies | Parallel group, capabilities, risk and write paths are dropped when tasks are created |
| DAGScheduler | `core/dag_scheduler.py` | Live for the ready list | |
| ParallelWorkforceRunner | `workforce/parallel.py` | **Tests only** | Would also run the root task and mark steps done too early |
| IntelligentTaskAllocator | `orchestration/roles.py` | Called once per objective, result unused | One decision per step |
| WorkforceManager | `workforce/manager.py` | Live for seniors | Free workers have no worker record |
| CodingAgentRouter | `routing/coding_agent_router.py` | **Tests only** | The live choice is `routing/senior_pool.py`, which saves no decision |
| InferenceRouter and pool | `inference/router.py`, `worker_pool.py` | Live, with filters, score and feedback | Results per task type and role, outcome on the decision, pauses kept between steps |
| AdaptiveResourceManager | `workforce/resources.py` | One lease, on fresh counters each run | Leases for models, hosted providers, research; tool slots do not exist |
| ToolBroker, ToolRegistry | `tools/` | **Tests only**, all three paths | A factory per project; time limits for its handlers |
| ResearchEngine | `research/engine.py` | **Tests only** | A live research step; search needs a key |
| WorkerOutputValidator | `delegation/quality.py` | Live for free models | Four outcomes; for seniors its result is ignored |
| WorkspaceService and proposals | `services/`, `workspaces/` | Live and well tested | |
| SQLite, Alembic, messages | `database/` | Live | |
| Outbox | `memory/coordinator.py` | One event type | Events for accepted work; unknown events vanish |
| LadybugDB graph | `memory/graph_store.py` | Filled only by `agentos graph index` | Fixes, issues, requirements, provenance, automatic updates |
| Markdown memory | `memory/markdown_store.py` | Placeholder text | Generated files, index, hashes, ownership |
| Context packages | `orchestration/context_packager.py` | Built, never used | One builder for both kinds of prompt |

## 4. Routing algorithm

For each ready step:

1. **Contract.** Role, task type, risk, complexity, needed capabilities, write paths, tools, context budget, cost ceiling, acceptance criteria, whether it may run in parallel.
2. **Plane.** The allocator chooses senior, inference, research or tools from the contract, never from a provider name.
3. **Hard filters.** Capability, permission and write scope, sign-in, cost class, health, quota or pause, context fit, admission limits, approval. Unknown never counts as suitable. Every rejection gets a reason.
4. **Score.** Measured success for this task type and role, then for the model overall; reliability; latency and queue; context fit; resource cost; author not equal to reviewer; recent turns. Size counts only as a starting guess for a model without results.
5. **Admission.** `AdaptiveResourceManager` grants a lease or the step waits.
6. **Record.** `RoutingDecision` keeps candidates, rejections, score parts, policy, lease, and later the outcome.
7. **Result.** Accepted, retry with another candidate, escalate, or blocked. Pauses and results feed the next choice.

Limits stay as approved for 8 GB: one coding agent, one local worker, one loaded model, two light tools. Hosted models may work side by side within their own limits.

## 5. Routing by kind of task

| Kind | First choice | Side by side | Senior |
|---|---|---|---|
| Short question | Inference model | | If the check fails |
| Code mapping | Code tools and inference | Several reading steps | Unclear or risky conclusions |
| Research | ResearchEngine and inference | Search and comparison | Conflicting findings |
| Docs, test ideas | Inference, as a proposal | Yes | Reviews what goes into the project |
| Feature | Senior writes | Analysis, test design, docs drafts | Integrates |
| Bug | Analysis and test design by inference | Yes | Writes the fix |
| Security | Senior and separate security review | Read-only analysis | Always |
| Large refactoring | Architect plans | Only separate write paths | Always |
| Review | Reviewer who did not write the change | Where it adds something | Decides |

## 6. State

| | Components |
|---|---|
| Accepted earlier by Codex | Stages 0 to 2 |
| Built, reopened | Stage 3 (routing, eligibility), parts of Stage 4 and Gate 3 |
| Built, not connected | Parallel runner, senior router, allocator, tool broker, research engine, context packages |
| Missing | Generated context files, issue record, events for accepted work, tool slots, comparison with a senior-only run |
| Not proven | Any real work by a free model; saved tokens; live permission tests of Antigravity and Codex |

## 7. Stage 5 findings

`FIXES_TO_PERFORM.md` lists every finding with its state, test and gate.

## 8. Project memory

**Owners.** SQLite owns execution state. The graph owns connected project knowledge. Markdown is a generated, readable view. Files written by you are never overwritten.

**Flow.** An accepted step, review, decision or merge writes its event in the same transaction. A projector updates the graph; repeating it changes nothing. Then only the affected files are written again, atomically and under the project lock, and the manifest gets their new hashes and revision.

**Place.** `~/Library/Application Support/AgentOS/projects/<id>/context/`. A copy in the project's `.agentos/context/` is made only if you turn sharing on, and is never committed by AgentOS.

| File | Made from |
|---|---|
| `INDEX.md` | Manifest: files, hashes, revision |
| `PROJECT_OVERVIEW.md` | Project, graph, and a part you can edit |
| `CURRENT_STATE.md` | Tasks, proposals, worktrees |
| `PLAN_OF_ACTIONS.md` | Tasks and dependencies |
| `FIXES_TO_PERFORM.md` | Issues with states from open to verified |
| `ARCHITECTURE_MAP.md` | Graph |
| `DECISIONS.md` | Accepted decisions |
| `VERIFICATION_STATUS.md` | Checks and reviews with their commit |
| `SESSION_HANDOFF.md` | Last turns and checkpoints |
| `tasks/<id>.md` | One task with its scope and evidence |

**Graph.** Existing nodes (file, function, class, task, decision, test, artifact) plus requirement, issue, fix, verification run, review finding. Edges get status, source and revision. Queries stay inside the project and within three steps.

**Packets.** Each worker gets the index entry, its task, related facts from the graph and only the files its role needs. Limits, criteria, blockers and security rules are never cut. Each run records which files it got, their hashes, sizes, and what was left out.

**Failure.** Without the graph, workers get Markdown and source files, marked as limited. After a restart, waiting events are processed again. An edited generated file is kept aside and reported.

**Measured.** Tokens by source, files opened, bytes, cache hits, delay, and quality. "Saved" is reported only against a comparable full run.

## 9. Gate 6, then Gate 7

`PLAN_OF_ACTIONS.md` has the steps. Gate 6 covers everything without live agents, on the installed package, including the memory tests of section 7.7. Gate 7 runs the twelve experiments of section 8.3 on two disposable projects. Free models must do real subtasks there, with several models on one objective.

## 10. Points where your documents and your earlier instructions differ

| Topic | Document | Your instruction | What I do |
|---|---|---|---|
| Reviewer | Codex Reviewer accepts Gate 6 | Do not use Codex | My reviewers check; I prepare a packet; the acceptance is yours |
| Codex as a worker | May code once its limits are verified | One of three seniors | Reads only until a test proves that its writes stay inside the task |
| Commit | Separate approval | One commit before Gate 7 approved | One commit; push after your answer about the public repository |

## 11. Requirements, parts, tests and gates

The numbers are those of section 9 of your design.

| # | Requirement | Parts | Tests | Gate |
|---|---|---|---|---|
| 1 | One objective becomes a parent task with a graph of steps | `workforce/workflows.py`, `core/dag_scheduler.py` | `test_orchestration.py`, `test_workflow_end_to_end.py` | 3, 7 |
| 2 | Roles come from the needs of a step, not from names | `orchestration/contract.py`, `orchestration/roles.py` | `test_orchestration.py` | 4 |
| 3 | Separate routes with checked abilities, health, quota, cost, context | `routing/coding_agent_router.py`, `inference/router.py`, `research/access.py` | `test_orchestration.py`, `test_senior_handover.py`, `test_free_models.py` | 4, 7 |
| 4 | The resource manager admits, limits and pauses | `core/resources.py`, `inference/rate_limiter.py` | `test_orchestration.py`, `test_phase1_findings.py` | 3, 7 |
| 5 | Several models on one objective | `workforce/parallel.py`, `mcp/server.py` | `test_orchestration.py` | 7 |
| 6 | Free models do useful work beyond questions | `services/delegated_step_service.py`; results measured in `routing/metrics.py` | `test_saving_senior_credit.py`; **real work only in Gate 7** | 7 |
| 7 | Tools by verified calls, by proposals, or looked up by AgentOS | `tools/workers.py`, `tools/broker.py`, `delegation/service.py` | `test_worker_tools.py` | 4, 7 |
| 8 | Weak results are retried, passed on or stopped | `delegation/quality.py`, `tui/shell.py` | `test_worker_tools.py`, `test_orchestration.py` | 4, 7 |
| 9 | Savings are measured, not assumed | `observability/performance.py` | `test_performance.py`; **no real numbers yet** | 7 |
| 10 | Writing, checks, review and merge stay inside the existing limits | `workspaces/`, `services/workspace_service.py` | `test_ordinary_projects.py`, `test_merged_by_hand.py`, `test_phase1_findings.py` | 1, 3 |
| 11 | Independent review of all of it | Phase 9 | Open | 6 |
| 12 | Durable, separate, versioned project memory that saves reading | `database/events.py`, `memory/` | `test_project_memory.py`; **saving measured only in Gate 7** | 6, 7 |
| 13 | No paid fallback, cloud, web dashboard or unlimited work | `inference/budget_manager.py`, `core/resources.py` | `test_free_models.py` | 4 |

**Known differences from your design**

- API models at senior level are your addition of 22 December. They work one step at a time in a terminal, like the other seniors. They do not take a place for a coding agent, so they can work while a coding agent runs in another window. Several of them side by side for one objective is not built.
- Codex only reads. Letting it write needs a live test that its changes stay inside a task.
- Only Python code is read into the graph with its functions and imports. Other files appear as files.
- Shared memory says "unchanged" in one line only where a session really continues. Copilot and Antigravity start a new session for each step, so they get the packet again.
- Search needs a key for Tavily, Brave or Exa. Pages that you name are read without one.
- A `BLOCKED` result is a state of the step, not a verdict of the quality gate.
- The loop that runs the steps, hands work over and reports it is in the terminal code (`tui/shell.py`). `ChiefOrchestrator` chooses the senior and the steps that can run together. `agentos run` uses the same loop. Moving it would change the structure but not the behaviour.
- A change by a senior is judged by its files, your checks, the review and you, not by the text gate that judges answers.
- A question about security goes to a senior, even if it only needs reading. A free model may prepare reading that a senior judges in the next step, such as the scan of a security review. Words are not always understood: "Explain how other users call calc.py" also counts as a security question and costs a senior turn.
- Antigravity cannot be told in advance to trust AgentOS's tool for delegating. It is offered only in steps that change files, with you at the terminal, where you confirm each call. Whether it really asks is checked in Gate 7.
- Whether Copilot and Antigravity really use the delegation tool can only be seen in Gate 7. The tests use a stand-in agent that gets exactly the same prompt and tool list.
