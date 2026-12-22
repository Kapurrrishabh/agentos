# Stage 1 / Gate 2R2 Independent Review — Turn 14

**Source:** Persistent Codex Reviewer session `01a298a1-6891-7f72-99eb-0e25fe4adf5e`  
**Verdict:** **`APPROVED` — Production Roadmap Stage 1 / Gate 2 (`G2-01`–`G2-07`) is approved.**

---

## Verdict: `APPROVED`

**Production Roadmap Stage 1 / Gate 2 (`G2-01`–`G2-07`) is approved.** The Turn 13 lock leak is fixed in the reviewed source, and its regression test passes. This acceptance covers Gate 2’s reviewed diff; it does not close Gate 1 or certify production readiness.

## Independent verification

| Check | Observed output | Exit |
|---|---|---:|
| `test_create_agentos_engine_releases_lock_when_permission_enforcement_fails` | `1 passed in 0.47s` | 0 |
| Ruff on `app/`, `alembic/env.py`, and the five edited migrations | `All checks passed!` | 0 |
| Targeted Gate 2/Stage 2 suites | `96 passed in 15.73s` | 0 |
| Full suite | `541 passed, 2 skipped in 59.35s`; skips were the opt-in real provider and Ollama tests | 0 |
| `git diff --check` | Clean | 0 |
| Migration count | `11` | 0 |
| Live DB, opened with `mode=ro` | SHA-256 `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`; 31 tables; revision `a7b5c2d4e608`; integrity `ok`; mode `0o644` | 0 |

I inspected [create_agentos_engine()](/Users/rishabhkapur/Desktop/agentos/backend/app/database/session.py:112) and the new regression test. Setup failures dispose a constructed engine best-effort, preserve the original exception, and release the lock unless ownership has transferred to the dispose wrapper. The test verifies the original permission error, disposal, and immediate exclusive-lock acquisition.

Exact repository invariants:

- Branch: `main`
- HEAD: `39acf93f35f25e9ccad4f5f6379704a0fe559c34`
- Rescue ref: `e157fd06c1a41d65db34badbbb3c516ebbe4164d`
- Live DB SHA-256: `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`

## Next execution plan

Recommended sequence: implement and review the isolated **G1-11/B18 migration first**, then start Stage 2 / Gate 3. Do not combine their acceptance evidence: the B18 migration closes Gate 1’s remaining database criterion, while Gate 3 has its own reliability tests.

### G1-11 / B18 — immutable audit log

**Migration:** add one Alembic revision whose `down_revision` is `b8c6d3e5f709`. First verify the current head and choose a globally unique revision ID; do not edit an existing migration.

**Migration behavior:**

- Create `BEFORE UPDATE` and `BEFORE DELETE` triggers on `audit_logs`.
- Each trigger must abort with a stable message such as `AUDIT_LOG_APPEND_ONLY`.
- Keep inserts available to the normal audit path.
- Implement `downgrade()` by dropping only those triggers. Do not delete or rewrite audit rows.
- Keep runtime policy authority in `PolicyConfig`; audit rows remain historical records and must never be interpreted as current policy.

If the roadmap’s B18 hash-chain requirement is included in this pass, add explicit nullable/required chain columns only through this new migration. Define a canonical serialization of immutable audit fields, link each entry to the preceding entry hash, and append rows and chain values in one transaction. Verify the chain on read or through a dedicated verifier. Do not claim hash-chain integrity from append-only triggers alone.

**Files:** new `backend/alembic/versions/<new>_audit_log_append_only.py`; likely `backend/app/database/models.py` only if chain fields are added; focused tests in a new `backend/app/tests/test_audit_log_immutability.py`; Gate 1 traceability and evidence docs.

**Required tests:**

- `test_audit_log_insert_succeeds_after_migration`
- `test_audit_log_update_is_rejected_by_sqlite_trigger`
- `test_audit_log_delete_is_rejected_by_sqlite_trigger`
- `test_audit_log_append_only_triggers_survive_session_reopen`
- `test_audit_log_policy_rows_do_not_change_runtime_policy`
- `test_audit_log_migration_preserves_existing_rows`
- `test_audit_log_migration_offline_sql_contains_both_triggers`
- If hash chaining is implemented: `test_audit_log_hash_chain_validates_appends` and `test_audit_log_hash_chain_detects_tampering`

Test both a fresh disposable DB upgraded from base and a seeded disposable DB upgraded from `b8c6d3e5f709`. Run `alembic upgrade head --sql` and inspect the generated trigger SQL. Never migrate the live DB.

**Acceptance:** both triggers exist after upgrade, direct SQL and ORM mutation attempts fail, existing rows remain unchanged, a legitimate insert succeeds, runtime policy cannot be altered by audit-row insertion, and offline SQL emits the expected DDL. The migration chain is linear and the live DB hash remains unchanged.

### Stage 2 / Gate 3 — QA and runtime reliability (`G3-01`–`G3-09`)

Use one disposable DB/repository per test group, deterministic provider fakes for control-flow tests, and subprocess tests only where restart or CLI behavior requires them. Preserve `FREE_ONLY`, native macOS-first behavior, existing ownership and approval gates, and the Stage 2 external-state path.

| Criterion | Existing code to inspect / harden | Required regression coverage |
|---|---|---|
| **G3-01 Concurrent DB isolation** | `database/session.py::session_scope`; callers in `core/dag_scheduler.py` and `workforce/parallel.py`. Require a separate short-lived session per concurrent task; no shared ORM `Session` across coroutines. | `test_session_scope_10_concurrent_read_write_tasks`; `test_concurrent_updates_preserve_all_rows`; assert no `InvalidRequestError`, deadlock, or lost update. |
| **G3-02 DAG ordering and cancellation** | `core/dag_scheduler.py`; cancellation paths in workforce orchestration. Preserve `CancelledError`, cancel only the selected task and dependents, and prevent dependent starts before prerequisite success. | `test_dag_dependency_starts_after_prerequisite_completion`; `test_dag_cancel_stops_only_task_and_dependents`; `test_dag_cancel_propagates_cancelled_error`; use timeouts to detect event-loop stalls. |
| **G3-03 Resume and restart recovery** | `services/session_service.py`, `tui/shell.py::_resume` handling, `workforce/manager.py::rehydrate_from_db`, provider category metadata, task startup recovery. Preserve worker IDs and provider categories; mark orphan `RUNNING` tasks `INTERRUPTED`. | `test_restart_preserves_worker_ids`; `test_restart_preserves_provider_category`; `test_restart_marks_orphan_running_tasks_interrupted`; `test_resume_session_id_end_to_end`. |
| **G3-04 Clean target repository** | `paths.py::resolve_project_state_dir`; memory stores/coordinator/bootstrap; delegation and MCP state paths; worktree metadata. Route generated state to `~/Library/Application Support/AgentOS/projects/<project_id>/`; leave user-owned `AGENTS.md` untouched absent explicit approval. | `test_workflow_writes_generated_state_outside_project`; `test_workflow_preserves_user_agents_md`; `test_full_merge_leaves_clean_git_status`; use a disposable Git repo and inspect `git status --porcelain`. |
| **G3-05 Merge retry and task completion** | Proposal/integration lifecycle and `services/workspace_service.py`. Dirty preflight must yield retryable `PREFLIGHT_FAILED`; successful apply must move task `VERIFYING` → `COMPLETED`. | `test_dirty_preflight_is_retryable_after_cleanup`; `test_successful_merge_completes_verifying_task`; `test_merge_failure_does_not_claim_completion`. |
| **G3-06 Worktree cleanup and root guard** | Worktree lifecycle and garbage collection in `services/workspace_service.py`; canonical path validation from `paths.py`. Remove stale worktrees through Git worktree operations; refuse deletion outside the canonical managed root. | `test_worktree_gc_removes_merged_and_cancelled_worktrees`; `test_worktree_gc_prunes_stale_metadata`; `test_rmtree_refuses_path_outside_canonical_root`; assert branch recreation works after cleanup. |
| **G3-07 8 GB Mac probe and backpressure** | `workforce/resources.py` and `workforce/parallel.py::run_dag`. Parse `vm_stat` page size dynamically; count free plus reclaimable pages; avoid blocking the event loop; use locked, single-use leases; surface backpressure instead of silently stopping. | `test_vm_stat_parses_4k_and_16k_page_sizes`; `test_resource_probe_counts_reclaimable_pages`; `test_resource_probe_is_async`; `test_resource_lease_cannot_double_release`; `test_backpressure_waits_or_reports_explicitly`. Include a live read-only `vm_stat` check on macOS. |
| **G3-08 Outbox, workspace locks, messages** | `memory/coordinator.py`, graph projection/outbox code, `workspaces/locks.py`, `services/message_service.py`. Commit domain changes and outbox records atomically; replay idempotently, including when graph projection is unavailable; never commit a caller-owned transaction; atomically claim message delivery. | `test_domain_write_and_outbox_commit_atomically`; `test_outbox_replay_is_idempotent`; `test_outbox_without_graph_store_is_not_dropped`; `test_workspace_lock_does_not_commit_caller_transaction`; `test_message_delivery_claim_is_atomic_under_concurrency`. |
| **G3-09 Structured logs** | Add an `observability` logger and wire `cli.py`’s `logs` command to it. Write rotating redacted JSONL to `logs/agentos.jsonl` with mode `0600`; implement `--follow` as a bounded, interruptible live stream. | `test_structured_log_record_is_jsonl`; `test_log_file_mode_is_0600`; `test_logs redact_registered_and_patterned_secrets`; `test_logs_follow_streams_new_entries_and_exits_cleanly`; use disposable `AGENTOS_HOME`. |

**Gate 3 completion evidence:** exact per-test commands and exit codes, full suite, Ruff and `git diff --check`; restart and disposable-repository evidence; live resource-probe output where applicable; no real user project, provider call, paid API, live DB migration, or Git history mutation. Keep any real-provider acceptance opt-in and separate from these deterministic tests.
