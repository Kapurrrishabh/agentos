# Stage 3 Traceability and Prerequisite Map

Every row remains **UNVERIFIED** until runtime behavior and evidence are inspected. Status labels in the gap register are not evidence.

| Finding / gate | Required behavior | Source / test evidence | Status |
|---|---|---|---|
| CON-12 | DNS resolved once; inspect all A/AAAA and reject unsafe/mixed, IPv4 mapped, CGNAT, zone-ID addresses; pin IP with TLS/Host preserved; disable implicit proxy; redirects disabled or revalidated; bounded streaming/time | `research/browser.py`; Reviewer cases `test_research_blocks_mixed_public_private_dns`, `test_research_connects_only_to_pinned_ip`, `test_research_redirect_revalidates_each_hop`, `test_research_rejects_cgnat_and_zone_ids`, `test_page_fetch_stream_cap_and_timeout` | UNVERIFIED |
| CON-12 | Preserve provenance and quarantine hidden/script/comment/injection-marked text from instruction-bearing synthesis and memory | research/synthesis/memory path; `test_quarantined_injection_never_reaches_synthesis` | UNVERIFIED |
| CON-13 / G4-04 | Provider usage serialization: observed counts only for provider-returned recognized data; estimated values labeled; absent/partial unknown; persist senior/task usage idempotently | Codex adapter, task dispatch, TUI, usage tracker; round-trip, partial/missing events and persistence tests | UNVERIFIED |
| CON-17 / G4-01 | Hosted tools forwarded only when `tool_calling is True` | hosted adapters and routed execution; true/false/unknown tests incl. `test_tools_omitted_for_unknown_capability` | UNVERIFIED |
| CON-17 / G4-02 | Schema + per-criterion evidence; reject empty/off-topic/unsupported; security implementation escalates before dispatch | `delegation/quality.py`, dispatch; `test_validator_requires_criteria_evidence`, `test_security_implementation_escalates_before_dispatch` | UNVERIFIED |
| CON-17 / G4-06 | Word-boundary/multi-signal routing, security precedence, actual Git default branch | routing/workflows; `test_security_intent_precedes_bug_keyword` and intent matrix | UNVERIFIED |
| CON-21 / G4-01 | Consistent capabilities; unknown Codex events preserved, event retrieval untruncated | capability schemas, Codex/events; `test_unknown_codex_events_preserved` | UNVERIFIED |
| CON-21 / G4-05 | Full prompt budget includes system/tools/history/memory/user/reserved output; documented fallback margin; retry policy; escalation blocks child and notifies parent; MAXIMUM opt-in | context manager, pool, delegation, reasoning; named design cases | UNVERIFIED |
| CON-21 | Retry releases semaphore, bounded/jittered, transient-only, honors Retry-After; auth not retried | worker pool/provider adapters; `test_semaphore_available_during_backoff`, `test_auth_failure_not_retried` | UNVERIFIED |
| CON-21 | Model ranking by size and empirical scores; capability probes opt-in, persisted, expiring | model registry/router/metrics; ranking and probe tests | UNVERIFIED |
| CON-23 / G4-03 | Chainer verifies; skipped is SKIPPED; action-time Approval recheck bound to expiry/diff | verification/approval; `test_chain_backend_verifies_config`, `test_skipped_verification_is_not_passed`, `test_protected_apply_rechecks_expired_or_changed_approval` | UNVERIFIED |
| CON-23 | Stream byte cap, URL userinfo rejected, Cloudflare account ID segment-safe | browser/Cloudflare adapter; `test_fetch_never_buffers_over_cap`, `test_url_userinfo_and_invalid_account_id_rejected` | UNVERIFIED |
| CON-23 | 0700 dirs and 0600 DB/backups/memory/history on creation and update | paths/database/backup/memory; `test_sensitive_artifact_modes` | UNVERIFIED |
| CON-23 B18 / G1-11 | Append-only AuditLog triggers on upgraded and fresh DB; routing/permission authority stays in JSON PolicyConfig; no live DB mutation | Alembic/model tests incl direct SQL + ORM UPDATE/DELETE denial and preserved rows/policy | UNVERIFIED; Reviewer identifies missing triggers |

## Prerequisite audit

| Prerequisite | Initial read-only finding | Status |
|---|---|---|
| Short-lived session factory / context scope | `create_session_factory` and `open_db_session` exist in `backend/app/database/session.py`; no `session_scope` symbol found in initial search. Must inspect async callers for isolation. | PARTIAL / UNVERIFIED |
| Backup/restore + integrity verification | No `database/backup.py` or backup/restore CLI command found in initial `rg --files` / CLI search. Import backup output is not equivalent to full database backup/restore. | GAP SUSPECTED |
| Canonical paths/migrations/wheel | `paths.py`, Alembic and package tests exist; verify Gate 2 evidence separately. | UNVERIFIED |
| Stage 2 structured observability | No `observability` module or rotating logger found in initial search; verify current CLI/log behavior. | GAP SUSPECTED |
| Usage storage prerequisite | `usage_json` columns and inference usage tracker exist; senior/task dispatch persistence still needs behavioral verification. | UNVERIFIED |
| Defaults | Verify `FREE_ONLY`, one-local-worker, no paid/unknown-cost fallback in behavior tests. | UNVERIFIED |

