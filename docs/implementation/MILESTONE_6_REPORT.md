# Milestone 6 Report

## Status

Complete for the two-category provider architecture, independent inference provider interface, all three provider adapters (Ollama, Groq, Gemini), model capability registry, deterministic multi-stage router (7 modes), bounded worker pool & queue, rate-limit/cooldown handling, budget & paid-spend enforcement, targeted context packet builder with caching, permission-controlled tool executor reusing M5 ownership/locks, Alembic migration `e5f3a9b2c406`, CLI commands, offline mocked test suite (`56 passed, 2 skipped`), and real local Ollama `gemma3:1b` end-to-end smoke test (`1 passed in 4.92s`).

Groq and Gemini real API smoke tests are honestly recorded as **unconfigured / not run** because neither the optional SDKs (`groq`, `google-genai`) nor API keys (`GROQ_API_KEY`, `GEMINI_API_KEY`) are installed/set in this environment. No API keys were requested or stored, no paid billing was enabled, and no local models were downloaded.

## Local Environment Observed

- **Ollama:** `/usr/local/bin/ollama`, version `0.40.19`, reachable at `http://127.0.0.1:11434`.
  - Pre-existing local models discovered via `/api/tags` and `/api/show`:
    - `gemma3:1b` (815 MB, Q4_K_M, context `32768`, capabilities `["completion"]`, `tool_calling=False`) — used for the real M6 smoke test.
    - `gemma:2b` (1.68 GB, Q4_0, context `8192`, capabilities `["completion"]`, `tool_calling=False`).
    - `Llama3:latest` (4.66 GB, Q4_0, context `8192`, capabilities `["completion"]`, `tool_calling=False`) — safely excluded by the default 8 GB RAM local memory guard (`max_model_bytes=2,684,354,560`).
- **Groq SDK / key:** `groq` not installed; `GROQ_API_KEY` not set.
- **Gemini SDK / key:** `google-genai` not installed; `GEMINI_API_KEY` / `GOOGLE_API_KEY` not set.
- **Existing local DB:** `backend/agentos.db` preserved unmodified (at `c9d2a730f114`). Migration `e5f3a9b2c406` verified (`upgrade head` -> `downgrade d4e2f8a1b305` -> `upgrade head`) on a temporary SQLite database.

## Implemented Modules

- **Database & Migration:**
  - Updated [models.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/database/models.py) with `ModelProfile`, `WorkerRun`, `RateLimitEvent`, `RoutingDecision`, and `ModelUsageSnapshot`.
  - Added Alembic migration [e5f3a9b2c406_add_milestone_6_inference_routing.py](file:///Users/rishabhkapur/Desktop/agentos/backend/alembic/versions/e5f3a9b2c406_add_milestone_6_inference_routing.py).
  - Updated [pyproject.toml](file:///Users/rishabhkapur/Desktop/agentos/backend/pyproject.toml) with optional `inference` extras (`google-genai`, `groq`).
- **Core Schemas & Interface (`backend/app/inference/`):**
  - `schemas/`: `capability.py`, `model.py`, `usage.py`, `request.py`, `response.py`.
  - `base.py` (`InferenceProvider`, `InferenceError`), `config.py` (`InferenceConfig`, safe 8 GB RAM defaults, `paid_api_usage.enabled=False`), `mock_provider.py`.
- **Adapters (`backend/app/inference/providers/`):**
  - `ollama/adapter.py` + `mapper.py`: official Ollama HTTP API (`/api/version`, `/api/tags`, `/api/show`, `/api/ps`, `/api/chat`), `keep_alive`, immediate `unload_model()`, streaming NDJSON, JSON/JSON-Schema `format`, per-model capability checks, bounded prompt/output safeguards.
  - `groq/adapter.py` + `mapper.py`: official `groq.AsyncGroq` (lazy-imported), `.with_raw_response` header parsing (`RPM`/`RPD`/`TPM`/`TPD`/`ITPM`/`OTPM`/`retry-after`), 429 normalization, dynamic model discovery, streaming, structured output, tool-call proposals.
  - `gemini/adapter.py` + `mapper.py`: official `google.genai.Client` (`client.aio.models.*`, lazy-imported), dynamic discovery, structured output, function calling, streaming, usage metadata, truthful billing status separating consumer subscriptions from API billing.
- **Registry, Policies & Orchestration (`backend/app/inference/`):**
  - `capability_manager.py`, `registry.py`, `discovery.py`, `rate_limiter.py`, `budget_manager.py`, `usage_tracker.py`, `context_manager.py` (fixed hash calculation so transient `cached` flag does not break duplicate detection).
  - `tools.py`: allowlisted tool executor (`read_file`, `list_files`, `search_code`, `get_task_context`, `get_project_summary`, `inspect_git_diff`, `propose_patch`, `submit_test_cases`, `submit_documentation`, `request_review`) rejecting arbitrary shell execution and enforcing M5 `FileOwnershipManager` + `WorkspaceLockManager`.
  - `router.py`: deterministic eligibility filtering and weighted ranking across 7 modes (`economy`, `balanced`, `quality`, `local`, `hosted`, `premium_escalation`, `manual`), persisted `RoutingDecision` explanations.
  - `queue.py`: bounded priority/FIFO queue with timeouts, cancellation, and SQLite recovery helper.
  - `worker_pool.py`: bounded semaphores, cooldown-aware fallback without blind 429 retries, usage persistence, and escalation signalling.
- **CLI ([cli.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/cli.py)):**
  - `models` (`discover`, `status`, `inspect <model>`)
  - `inference test <provider>`, `inference run <model> "prompt"`
  - `routing status`, `routing simulate`, `routing explain <task-id>`, `routing mode <mode>`
  - `queue`, `usage`, `usage providers`
  - `providers configure groq|gemini|ollama` (secure local shell instructions; never asks for keys in chat)

## Verification Results

- `ruff check app alembic/versions/e5f3a9b2c406_add_milestone_6_inference_routing.py`: `All checks passed!`
- Default `pytest -q`: `56 passed, 2 skipped, 6 warnings` (skipped tests are opt-in M4 real Copilot and M6 real Ollama tests; warnings are existing Alembic `path_separator` deprecations).
- Opt-in real Ollama smoke test (`AGENTOS_REAL_M6_OLLAMA_TEST=1`):
  - `test_real_ollama_gemma3_1b_smoke`: `PASSED` in `4.92s` (real `/api/tags` + `/api/show` discovery, routed to `gemma3:1b` under `LOCAL_ONLY` + memory guard, non-zero observed tokens captured, `keep_alive=0` unload executed).
- CLI `--help` checks: `models`, `inference`, `routing`, `usage` all exited 0.

## Known Limitations & Follow-Ups

- Groq and Gemini live smoke tests remain blocked until optional SDKs (`pip install -e '.[inference]'`) are installed and API keys are exported locally (`GROQ_API_KEY`, `GEMINI_API_KEY`).
- Local pre-installed Ollama models (`gemma3:1b`, `gemma:2b`, `Llama3:latest`) do not report tool-calling support in `/api/show`; AgentOS accurately rejects tool-calling requests on them instead of pretending support exists.
- Carry-forward M4 limitations unchanged: live provider-to-provider messaging untested, real cross-provider concurrency deferred (8 GB RAM), Antigravity internal `run_command` denial, Codex exit 137 unexplained, installed `.venv/bin/agentos` entrypoint import issue (use `python -m app`).
