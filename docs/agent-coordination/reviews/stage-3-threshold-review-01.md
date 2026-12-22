# Stage 3 Threshold Recommendations — Reviewer Response 1

**Source:** Existing Reviewer session `01a298a1-6891-7f72-99eb-0e25fe4adf5e`  
**Received:** 2026-12-21  
**Status:** Recommendations, not implementation approval or gate acceptance.

## 1. Fetch

> Threshold advice (1/5) - fetch. Recommend default max body 4 MiB, hard ceiling 8 MiB; count decoded/streamed bytes and abort before append beyond cap (Content-Length is advisory). Connect 3s, idle read 5s, total wall deadline 15s; no redirect by default for research. If product requires redirects, allow <=3 and re-resolve/reclassify/pin every hop. Tests at cap-1/cap/cap+1, absent/false Content-Length, slow drip total timeout, connect/read timeout, 3 vs 4 redirects, public->private redirect. Owner approval required to raise 8MiB, 15s or redirect count; audit memory peak under 8GB before raising.

## 2. Retries

> Threshold advice (2/5) - retries. Max 3 attempts total (2 retries); exponential delay 250ms then 500ms with full jitter [0, delay], honor Retry-After but cap each wait at 2s and total retry wall budget at 5s. Release semaphore before every sleep and reacquire per attempt. Retry connect/reset/timeouts and HTTP 408/425/500/502/503/504; retry 429 only when typed as transient rate-limit (not billing/quota), honoring Retry-After. Never retry 400/401/403, invalid credentials, model-not-found, policy denial, or quota exhaustion. Tests exact attempts, jitter bounds via fake clock, Retry-After below/above cap, cancellation releases lease, auth/quota zero retries. Owner approval to increase attempts or wall budget.

## 3. Context

> Threshold advice (3/5) - context. Use exact provider/model tokenizer when known; fail closed with CONTEXT_LIMIT_UNKNOWN if model window is unknown. Count the complete serialized prompt including system/tool schemas/history/memory/user plus reserved completion. Reserve output=min(2048,max(512,ceil(0.20*context_window))); require estimated input <= window-output. Fallback: count UTF-8 bytes as token upper-bound estimate, then add 10% safety (ceil(bytes*1.1)); document conservative over-rejection. Tests every prompt component contributes, exact boundary and +1 rejection, Unicode/code fixtures, output reservation, tokenizer failure selects fallback, unknown window denies. Raising safety margin/output reserve requires owner approval and corpus calibration.

## 4. Probes and validator

> Threshold advice (4/5) - probes/validator. Capability probe is explicit CLI opt-in + confirmation, exactly 1 inert request per invocation, <=10s deadline, no automatic retries; store provider/model/version/endpoint/capability/evidence and expires_at with TTL 24h. Expiry or identity change => UNKNOWN and tools omitted. Tests no routing-triggered probe, one call max, timeout, expiry/version change. Validator requires parseable schema, one result per declared criterion, status enum PASS/FAIL/UNKNOWN, and >=1 concrete evidence ref per PASS; missing/invalid => UNKNOWN/reject, never infer from answer length. Security implementation intent => HUMAN_REVIEW_REQUIRED before worker start. Tests missing criteria/evidence, fabricated references, malformed schema, security phrasing before dispatch. Owner approval to extend TTL or waive evidence.

## 5. Resources and live tests

> Threshold advice (5/5) - resources/live boundaries. Default <=1 local model loaded, <=1 local inference worker, model+KV estimated budget 1.5 GiB (hard AgentOS admission ceiling 2 GiB), retain >=3 GiB available-memory headroom before starting; if model/context memory unknown, deny auto-start and request explicit user choice. Keep max 1 coding agent; allow <=2 concurrent HTTP fetches and queue <=8, then explicit backpressure. Tests second local worker denied, model budget at/over ceiling, low headroom refusal, fetch concurrency/queue boundaries, no silent task drops. These are conservative initial values, not validated performance facts; owner approval plus repeated measured Gate7 runs is needed to raise. Live Ollama only explicit opt-in, small local model; hosted/Codex checks skip absent explicit auth/consent and verified FREE_ONLY cost. No paid fallback.

## Coder handling

- Treat as proposed initial contract values; do not raise without owner approval and measured evidence.
- Keep live provider checks opt-in and avoid credentials/network calls in routine tests.
- These recommendations do not establish Stage 3 implementation or Gate 1/Gate 4 acceptance.

