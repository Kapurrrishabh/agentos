# Context Efficiency & Resource Optimisation

- **`SeniorContextPackager` (`backend/app/orchestration/context_packager.py`):** produces compact, priority-ordered, SHA-256-checksummed `SeniorContextPackage` payloads strictly within `token_budget` with provenance metadata and explicit truncation tracking (never dumps entire repositories or raw transcripts).
- **`ResourceOptimizer` (`backend/app/orchestration/optimizer.py`):**
  - Tracks `senior_calls`, `senior_tokens`, `worker_tokens`, `research_calls`, `cache_hits`, `cache_misses`, `estimated_cost_usd`, `retries`, and `escalations`.
  - Deduplicates repeated research objectives (`record_research_key()`).
  - Enforces conservative 8 GB Mac memory headroom (`check_memory_headroom()`).
  - Evaluates whether delegation genuinely saves senior tokens via `compare_direct_vs_delegated_benchmark()` and explicitly recommends direct execution when overhead exceeds savings.
- **`Phase3ServiceFacade` (`backend/app/orchestration/facade.py`):** clean programmatic API ready for the future Phase 4 interactive terminal UI.
