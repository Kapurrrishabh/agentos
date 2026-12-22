# Gate 1 `G1-11` / `B18R1` Independent Review — Turn 16

**Source:** Persistent Codex Reviewer session `01a298a1-6891-7f72-99eb-0e25fe4adf5e`  
**Verdict:** **`APPROVED` — `G1-11` / `B18` database immutability criterion CLOSED; Production Roadmap Stage 2 / Gate 3 (`G3-01`–`G3-09`) AUTHORIZED.**

---

## Verdict: `APPROVED`

The **G1-11/B18 database immutability criterion is closed** for the reviewed migration. The duplicate-ID insert trigger blocks `INSERT OR REPLACE`, `REPLACE INTO`, and UPSERT updates; trigger-name collisions fail closed. This approval does not close the remaining non-DB Gate 1 items, including G1-12 SSRF and live G1-02 checks. The implementation explicitly does not provide an audit hash chain.

**Production Roadmap Stage 2 / Gate 3 (`G3-01`–`G3-09`) is authorized to start.**

## Independent verification

| Check | Observed result | Exit |
|---|---|---:|
| Alembic heads | `c9d7e4f6a810 (head)` | 0 |
| Offline `alembic upgrade head --sql` | Exit 0; all three trigger definitions emitted; three `AUDIT_LOG_APPEND_ONLY` occurrences; no `IF NOT EXISTS` in the new revision | 0 |
| Ruff on app, Alembic environment, and edited migrations | `All checks passed!` | 0 |
| B18 tests | `11 passed in 1.66s` | 0 |
| Targeted migration, Gate 2 and Stage 2 tests | `104 passed in 20.00s` | 0 |
| Full suite | `552 passed, 2 skipped in 90.31s`; skips are the opt-in real-provider and Ollama tests | 0 |
| `git diff --check` | Clean | 0 |
| Disposable live-style DB checks | `INSERT OR REPLACE`, `REPLACE INTO`, and UPSERT mutations each reject and preserve the original row; collision test preserves predecessor revision and row | 0 |
| Live DB, read-only before and after | SHA-256 `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`; 31 tables; revision `a7b5c2d4e608`; integrity `ok`; mode `0o644` | 0 |

## Gate 3 review guidance

Keep tests isolated and deterministic. In particular, don’t let concurrency tests accidentally reuse SQLAlchemy sessions, cancellation tests pass without proving which tasks stopped, or restart tests rely on in-memory worker state.

- **G3-01 — DB concurrency:** In `database/session.py::session_scope` and callers in `core/dag_scheduler.py` and `workforce/parallel.py`, ensure each concurrent task owns a separate session and transaction. Test 10+ concurrent read/write tasks for lost updates, deadlocks, and `InvalidRequestError`.
- **G3-02 — DAG cancellation:** In `core/dag_scheduler.py`, verify dependency ordering and cancellation propagation. Preserve `CancelledError`; use bounded waits to prove cancellation doesn’t freeze the event loop or cancel unrelated branches.
- **G3-03 — Resume:** In `services/session_service.py`, `workforce/manager.py::rehydrate_from_db`, and `tui/shell.py`, verify worker IDs and provider categories survive process restart; orphaned running tasks become `INTERRUPTED`; `/resume <session-id>` completes on a disposable DB.
- **G3-04 — Project cleanliness:** Check all memory, graph, context, and worktree-derived state paths. Generated state belongs under the external per-project state directory; user-authored files such as `AGENTS.md` must remain untouched. Assert a disposable project’s Git status after a full workflow.
- **G3-05 — Merge retry:** In proposal and workspace lifecycle code, distinguish retryable preflight failure from terminal merge failure. Verify successful merge advances a task from `VERIFYING` to `COMPLETED`.
- **G3-06 — Worktree cleanup:** In workspace cleanup/GC, resolve and validate paths against the canonical worktree root before removal. Test merged, cancelled, stale, and out-of-root cases, then verify branch recreation.
- **G3-07 — Resource probe:** In `workforce/resources.py` and `workforce/parallel.py`, parse `vm_stat` page size instead of assuming 16 KB, count reclaimable memory, avoid blocking the event loop, and test locked single-use lease release plus explicit backpressure behavior.
- **G3-08 — Outbox and delivery:** In `memory/coordinator.py`, `workspaces/locks.py`, and `services/message_service.py`, test transaction boundaries, replay idempotency, missing graph-store behavior, caller-owned transactions, and atomic message claims under concurrency.
- **G3-09 — Logs:** In `cli.py` and observability code, verify `agentos logs --follow` truly streams and exits cleanly. Test JSONL structure, `0600` file mode, rotation, and redaction of registered and patterned secrets. Keep test logs under disposable `AGENTOS_HOME`.

## Exact invariants

- Branch: `main`
- HEAD: `39acf93f35f25e9ccad4f5f6379704a0fe559c34`
- Rescue ref: `e157fd06c1a41d65db34badbbb3c516ebbe4164d`
- Live DB SHA-256: `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`
