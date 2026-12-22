# How it is built

```
you ── terminal / CLI ── project memory
          │
   Run loop (tui/shell.py)    supervises the objective, hands work over, reports
          │
   ChiefOrchestrator          chooses the senior and the steps that run together
          │
   WorkflowEngine             objective → steps with contracts and dependencies
          │
   IntelligentTaskAllocator   contract → plane
          │
   ┌──────┴────────┬──────────────────┬───────────────┐
 senior         inference          research         tools
CodingAgent-   InferenceRouter    ResearchAccess   ToolBroker
Router         InferenceWorker-   ResearchEngine   ToolRegistry
               Pool
   └──────┬────────┴──────────────────┴───────────────┘
          │      AdaptiveResourceManager gives every request a lease
   WorkerOutputValidator      accepted, retry elsewhere, or senior
          │
   IntegrationProposalService checks, review, your approval, merge
          │
   SQLite + outbox ── Projector ── knowledge graph and context files
```

| Part | Where in `backend/app` |
|---|---|
| Terminal and commands | `tui/`, `cli.py` |
| Choosing a workflow | `orchestration/intent.py`, `workforce/workflows.py` |
| Contracts and planes | `orchestration/contract.py`, `orchestration/roles.py` |
| Inference workers | `services/delegated_step_service.py`, `delegation/`, `inference/` |
| Steps side by side | `workforce/parallel.py` |
| Limits on what runs at once | `core/resources.py` |
| Tools for workers | `tools/workers.py`, `tools/broker.py` |
| Web sources | `research/access.py`, `research/engine.py` |
| Senior agent runs | `services/coding_run_service.py`, `providers/` |
| API models at senior level | `providers/api_senior/`, `inference/free_models.py` |
| Choosing a senior agent | `routing/coding_agent_router.py`, `routing/senior_pool.py` |
| Measuring | `routing/metrics.py`, `observability/performance.py` |
| Permission rules | `workforce/permissions.py`, `security/` |
| Worktrees, scope, proposals, checks | `services/workspace_service.py`, `workspaces/` |
| Tools for other clients (MCP) | `mcp/` |
| Project memory | `database/events.py`, `memory/projector.py`, `memory/context_files.py`, `memory/packet.py`, `memory/issues.py` |
| Database | `database/`, `backend/alembic/` |

## Rules the code keeps

- SQLite in WAL mode, changed only through Alembic migrations, is the single record of state. Each concurrent task has its own session.
- Everything AgentOS writes is in `~/Library/Application Support/AgentOS`: folders `0700`, files `0600`. Nothing generated goes into your repository.
- `config/policy.json` is the only source of permission and routing policy.
- Every Git call goes through `security/git.py`, without repository hooks and with a clean environment.
- A senior agent may hand small jobs to free models through an MCP server that AgentOS starts for that run. Its token is limited to the project and revoked when the run ends.
- A task whose agent cannot work goes to another agent, last of all to an API model that the person marked as senior level. A task that changes files never goes to Codex.
- An API model at senior level has no program of its own. AgentOS reads and writes for it, one checked action at a time.
- On an 8 GB Mac: one coding agent, one local model and two page downloads at a time.
- Every change of a step, a change or an issue writes a numbered event in the same transaction. The graph and the context files are made from SQLite and can always be made again.
- Every routing decision keeps the candidates, the reasons against the others, the policy, and how it went.
- Model size never decides who may work. Measured results per kind of task do.
