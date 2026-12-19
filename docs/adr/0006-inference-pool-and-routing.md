# ADR-006: Two-Category Provider Architecture, Inference Worker Pool, and Deterministic Routing

## Status

Accepted

## Context

AgentOS Milestones 0–5 established coding-agent providers (Codex, Antigravity, GitHub Copilot) that execute long-running repository sessions with persistent provider session IDs, worktrees, and approvals. Running bounded single-request tasks (test generation, documentation, structured analysis, diff inspection) through coding-agent sessions wastes subscription capacity, memory, and context.

## Decision

AgentOS maintains a strict two-category provider architecture:

1. **Coding-agent providers** (`backend/app/providers/`): Codex, Antigravity, and Copilot remain long-running session-based adapters behind `AgentProvider` and `TaskDispatchService`.
2. **Inference providers** (`backend/app/inference/`): Ollama (local HTTP REST API), Groq (`groq.AsyncGroq`), and Gemini API (`google.genai.Client`) conform to an independent `InferenceProvider` interface with separate execution records (`worker_runs`), model profiles (`model_profiles`), rate-limit snapshots (`rate_limit_events`), routing decisions (`routing_decisions`), and usage snapshots (`model_usage_snapshots`).

Additional architectural rules:
- **Truthful capabilities & billing:** Unknown capabilities stay `None`/unverified and never pass strict capability checks silently. Hosted billing tiers are never asserted as free when unverifiable; consumer subscriptions never imply API quota. `paid_api_usage.enabled` defaults to `False`.
- **Resource safety (8 GB Apple Silicon):** Default `max_total_workers=2`, `ollama.max_loaded_models=1`, `ollama.max_concurrency=1`, `groq.max_concurrency=1`, `gemini.max_concurrency=1`, `ollama.max_model_bytes=2,684,354,560` (~2.5 GiB). Ollama models are never downloaded automatically and support `keep_alive=0` unloading.
- **Permission-controlled tool calls:** Inference workers may only propose allowlisted tools (`read_file`, `list_files`, `search_code`, `get_task_context`, `get_project_summary`, `inspect_git_diff`, `propose_patch`, `submit_test_cases`, `submit_documentation`, `request_review`). Arbitrary shell execution is forbidden, and write proposals reuse Milestone 5's `FileOwnershipManager` and `WorkspaceLockManager`.
- **Deterministic routing & bounded fallback:** Seven routing modes (`economy`, `balanced`, `quality`, `local`, `hosted`, `premium_escalation`, `manual`, defaulting to `balanced`) apply eligibility filtering before weighted scoring and persist full explanations in `routing_decisions`. Rate-limited (`429`) and quota-exhausted models are cooled down and never blindly retried.
- **Optional SDK dependencies:** `groq` and `google-genai` are lazy-imported under `[project.optional-dependencies] inference`, while Ollama uses already-installed `httpx`.

## Consequences

- Bounded tasks can run locally on small models (verified with Ollama `gemma3:1b`) without consuming hosted API quota or coding-agent sessions.
- Hosted providers stay cleanly unconfigured until the user installs optional SDKs and supplies API keys in their local shell.
- The architecture is ready for M7 (hierarchical delegation & MCP server), M8 (independent AI review loops), and M9 (interactive TUI) without breaking any M0–M5 service or CLI interface.
