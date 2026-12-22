# Stage 3 Design Review — Responses 1–7 of 7

**Source:** Existing Reviewer session `01a298a1-6891-7f72-99eb-0e25fe4adf5e`  
**Received:** 2026-12-21  
**Status:** Complete design response set; mapping and prerequisite verification remain before implementation.

## Response 1/7 — dependency/order

> Stage 3 design review (1/7) - dependency/order. Design only; no code authorization. Stage 2R2 acceptance does not itself pass Gates 1-4. Before implementation, map each CON/Gate item to source/test/evidence and confirm Stage 1 DB/session/backup foundations plus Stage 2 observability/usage prerequisites. Workstream D depends on B session hygiene and C observability/storage. Order: (1) freeze contracts/reason codes/thresholds; (2) CON-23 security and CON-12 SSRF/quarantine before enabling research; (3) CON-13 usage persistence + capability contracts; (4) CON-17 tool gating, routing, validator; (5) CON-21 context, backoff, escalation, provider events; (6) model ranking/probes/MAXIMUM guard; then integrated Gate 1/Gate 4 evidence. Keep FREE_ONLY and one-local-worker defaults.

## Response 2/7 — CON-12 SSRF

> Stage 3 design review (2/7) - CON-12 SSRF. Resolve DNS once per request, inspect all A/AAAA answers, reject if any candidate is loopback, private, link-local, multicast, unspecified, reserved, IPv4-mapped unsafe, CGNAT 100.64/10, or has an IPv6 zone ID. Pin vetted IP for the socket while preserving Host/SNI/cert checks; disable implicit proxy env. Disable redirects or re-resolve/revalidate/pin every hop. Stream with explicit byte/time limits. Tests: test_research_blocks_mixed_public_private_dns; test_research_connects_only_to_pinned_ip; test_research_redirect_revalidates_each_hop; test_research_rejects_cgnat_and_zone_ids; test_page_fetch_stream_cap_and_timeout.

## Response 3/7 — quarantine and CON-23

> Stage 3 design review (3/7) - CON-12 quarantine + CON-23 B12-B17. Keep fetched text untrusted with provenance; hidden/script/comment content and injection-marked spans must not enter instruction-bearing synthesis or memory. Test test_quarantined_injection_never_reaches_synthesis. Fix Chainer verification; skipped verification is SKIPPED, never pass; re-read protected-branch Approval at action time and bind expiry/diff hash. Stream under hard byte cap. Reject URL userinfo; validate Cloudflare account_id as a segment-safe value. Enforce 0700 dirs/0600 DB, backups, memory/history on creation/update. Tests: test_chain_backend_verifies_config; test_skipped_verification_is_not_passed; test_protected_apply_rechecks_expired_or_changed_approval; test_fetch_never_buffers_over_cap; test_url_userinfo_and_invalid_account_id_rejected; test_sensitive_artifact_modes.

## Response 4/7 — CON-23 B18 schema/audit

> Stage 3 design review (4/7) - CON-23 B18 schema/audit. Stage 2 JSON PolicyConfig is authority; do not create duplicate DB policy or backfill/widen policy from old audit rows. Current AuditLog ORM/migrations appear not to install append-only triggers, although roadmap assigns B18 to Stage 2 and Gate 1-11 requires UPDATE/DELETE denial. Treat as unresolved and reconcile before claiming Gate 1. After confirming Gate 2 migration/backup prerequisites, add SQLite Alembic migration with BEFORE UPDATE/DELETE abort triggers. Preserve audit rows; keep runtime routing/permission reads out of audit logs. Test migrated and fresh DBs, direct SQL + ORM mutation denial, upgrade path, and unchanged rows/policy. Never migrate the live DB in tests.

## Response 5/7 — CON-13/17

> Stage 3 design review (5/7) - CON-13/17. Define ProviderUsage serialization: OBSERVED only for provider-returned recognized counts; ESTIMATED for estimates; UNKNOWN/null when absent. Persist on senior turns and task dispatch idempotently; never turn missing usage into zero/OBSERVED. Test round-trip, missing/partial Codex events and DB persistence. Forward hosted tools only when verified tool_calling is True; None/False omit. Replace substring routing with word-boundary/multi-signal rules; security intent wins (prefix, author, dockerize, Security fix). Validator checks schema and per-criterion evidence, rejects empty/off-topic/unsupported claims, and escalates security_implementation before execution. Tests: test_tools_omitted_for_unknown_capability; test_security_intent_precedes_bug_keyword; test_validator_requires_criteria_evidence; test_security_implementation_escalates_before_dispatch.

## Response 6/7 — CON-21

> Stage 3 design review (6/7) - CON-21. Budget the full prompt (system, tool schema, history, memory, user input, reserved output), not supplied context alone. Prefer model tokenizer; fallback estimator needs a documented conservative margin and boundary tests. Release semaphore before retry sleep; bound attempts/jitter, reacquire per retry, retry declared transient errors only, honor Retry-After, never retry auth/invalid-key. Preserve unknown Codex events and implement get_events without truncation. Propagate escalation to child BLOCKED + needs_senior_escalation and a parent-visible event. MAXIMUM requires explicit human opt-in. Tests: test_full_prompt_budget_includes_tools_and_history; test_semaphore_available_during_backoff; test_auth_failure_not_retried; test_unknown_codex_events_preserved; test_escalation_blocks_child_and_notifies_parent; test_maximum_requires_explicit_opt_in.

## Response 7/7 — FREE_ONLY/live evidence/thresholds

> Stage 3 design review (7/7) - FREE_ONLY/live evidence/thresholds. Unknown-cost and paid models are ineligible; no fallback. Probes are opt-in, bounded, persisted with expiry; no automatic network probe. Mandatory tests use fake DNS/transport and disposable DB/repos. Live Ollama needs explicit opt-in, local endpoint, one small model/worker and resource cap. Codex live usage needs authorization/account; absent counts means UNKNOWN, not observed-accounting pass. Skip hosted/live tests absent credentials/authorization; never expose secrets. Before coding, owner must settle fetch bytes/time/redirects, retries, context margin, probe TTL, validator criteria and resource thresholds; tests assert boundaries. No production-grade claim until G1/G4 evidence passes.

## Coder action

- Application source changes remain paused until threshold/contract decisions are recorded and prerequisites are verified.
- Build source/test/evidence mapping, verify prerequisite implementations, and record any Stage 1/2 migration issue without touching the live DB.
- Preserve `FREE_ONLY` and one-local-worker defaults.

