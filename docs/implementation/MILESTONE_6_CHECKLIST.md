# Milestone 6 Checklist

Status: Complete for the inference architecture, three adapters (Ollama, Groq, Gemini), model registry, capability detection, rate limiting, budget enforcement, context optimisation, permission-controlled tool executor, deterministic 7-mode router, bounded worker pool & queue, CLI commands, offline test suite (`56 passed, 2 skipped`), and real local Ollama `gemma3:1b` smoke test (`1 passed`).

- [x] Two-provider-category architecture preserved (`providers/` coding agents separate from `inference/` workers).
- [x] Typed Pydantic schemas and abstract `InferenceProvider` interface added.
- [x] Ollama adapter implemented (REST API via `httpx`, `/api/tags`, `/api/show`, `/api/ps`, `/api/chat`, `keep_alive`, unloading, streaming, JSON/schema `format`, memory safeguards).
- [x] Groq adapter implemented (`groq.AsyncGroq` lazy-imported, rate-limit header parsing, 429 handling, model discovery, streaming, structured output, tool-call proposals).
- [x] Gemini adapter implemented (`google.genai.Client` lazy-imported, model discovery, streaming, structured output, function calling, truthful billing status separating consumer subscription from API).
- [x] Model capability registry and `CapabilityManager` preserve `None`/UNKNOWN capabilities and match task profiles.
- [x] Rate limiter tracks RPM/RPD/TPM/TPD/ITPM/OTPM snapshots, cooldowns, and persists `rate_limit_events`.
- [x] Budget manager enforces `paid_api_usage.enabled = False` default and per-request/task/daily/monthly limits without inventing quotas.
- [x] Context manager builds targeted packets with file-hash cache, repo summary cache, diff excerpts, duplicate request detection, and invalidation.
- [x] Allowlisted tool executor blocks arbitrary shell execution and enforces M5 `FileOwnershipManager` and `WorkspaceLockManager`.
- [x] Deterministic router implements all 7 modes (`economy`, `balanced`, `quality`, `local`, `hosted`, `premium_escalation`, `manual`) with persisted `routing_decisions` explanations.
- [x] Bounded priority/FIFO queue and `InferenceWorkerPool` enforce concurrency caps, retries, cooldown-aware fallback, and usage persistence.
- [x] Alembic migration `e5f3a9b2c406` added and verified (`upgrade head` -> `downgrade d4e2f8a1b305` -> `upgrade head`) on a temporary SQLite DB; existing `backend/agentos.db` preserved unmodified.
- [x] CLI commands added (`models`, `inference`, `routing`, `queue`, `usage`, `providers configure`).
- [x] Default test suite passes (`56 passed, 2 skipped`) and Ruff passes cleanly.
- [x] Real local Ollama `gemma3:1b` smoke test passed in `4.92s` without downloading models or spending hosted quota.
- [x] ADR-006, spec reconciliation, roadmap, and M6 report updated.

## Blocked / Carry-Forward Items

- [ ] Groq live API smoke test (optional `groq` SDK not installed; `GROQ_API_KEY` not set).
- [ ] Gemini live API smoke test (optional `google-genai` SDK not installed; `GEMINI_API_KEY` not set).
- [ ] Pre-installed Ollama models do not report `"tools"` capability; tool-calling requests are accurately rejected on them.
- [ ] Live provider-to-provider coding-agent message exchange untested (carry-forward from M4).
- [ ] Real cross-provider coding-agent concurrency deferred due to 8 GB RAM (carry-forward from M4).
- [ ] Antigravity internal `run_command` denial and Codex exit 137 remain documented limitations (carry-forward from M4).
- [ ] Installed `.venv/bin/agentos` launcher import issue unresolved; use `python -m app`.
