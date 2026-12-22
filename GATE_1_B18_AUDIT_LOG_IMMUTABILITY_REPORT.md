# AgentOS — Gate 1 (`G1-11` / `B18`) Immutable Audit Log Evidence Report

**Date:** 2026-12-21  
**Criterion:** Gate 1 `G1-11` / `B18` — SQLite append-only `audit_logs` triggers & strict `PolicyConfig` runtime authority separation  
**Status:** **READY FOR REVIEW (Turn 16 — `G1-11/B18-01` Remediation)** — submitted to persistent Codex Reviewer session `01a298a1-6891-7f72-99eb-0e25fe4adf5e`  
**Prior Reviews:** Gate 2 **`APPROVED`** (Turn 14, [stage-1-gate2r2-review-01.md](docs/agent-coordination/reviews/stage-1-gate2r2-review-01.md)); B18 Turn 15 **`CHANGES_REQUIRED`** ([gate-1-b18-review-01.md](docs/agent-coordination/reviews/gate-1-b18-review-01.md))  
**Branch / HEAD:** `main` @ `39acf93f35f25e9ccad4f5f6379704a0fe559c34` (unchanged)  
**Rescue Branch:** `rescue/phase45-accidental-commit` @ `e157fd06c1a41d65db34badbbb3c516ebbe4164d` (unchanged)

---

## 1. Scope & Non-Claims

This isolated pass implements **SQLite append-only enforcement (`BEFORE UPDATE` / `BEFORE DELETE`)** on `audit_logs` and removes the last stale `AuditLog` fallback from `AgentOSTerminal._load_routing_mode()`.

- **Non-claim:** Hash-chain columns/verification were **not** added in this pass; do not claim cryptographic hash-chain integrity from append-only triggers alone.
- **Live DB untouched:** `backend/agentos.db` was **never** migrated, modified, or chmodded.

---

## 2. Files Added / Modified

- **Added:** [backend/alembic/versions/c9d7e4f6a810_audit_log_append_only.py](backend/alembic/versions/c9d7e4f6a810_audit_log_append_only.py)
  - `revision = "c9d7e4f6a810"`, `down_revision = "b8c6d3e5f709"` (linear head; zero existing migrations edited).
  - `upgrade()`: creates **three** strict triggers (NO `IF NOT EXISTS`, so same-named weaker triggers fail closed):
    - `trg_audit_logs_no_replace` (`BEFORE INSERT ON audit_logs WHEN EXISTS (SELECT 1 FROM audit_logs WHERE id = NEW.id)`) — blocks `INSERT OR REPLACE` and `REPLACE INTO` before deletion can occur when `recursive_triggers=OFF`.
    - `trg_audit_logs_no_update` (`BEFORE UPDATE ON audit_logs`)
    - `trg_audit_logs_no_delete` (`BEFORE DELETE ON audit_logs`)
    Each executes `SELECT RAISE(ABORT, 'AUDIT_LOG_APPEND_ONLY');`.
  - `downgrade()`: drops ONLY those three triggers (`DROP TRIGGER IF EXISTS ...`); never deletes or rewrites `audit_logs` rows.
  - Pure DDL (100% offline `--sql` compatible).
- **Modified:** [backend/app/database/import_service.py](backend/app/database/import_service.py) — registered `"c9d7e4f6a810"` in `REVISION_ORDER` and `REVISION_SCHEMA_DELTAS` (`((), {})`).
- **Modified:** [backend/app/tui/shell.py](backend/app/tui/shell.py) — removed the stale `AuditLog(action="routing_mode_changed")` fallback in `_load_routing_mode()`. Runtime routing mode now derives exclusively from durable `PolicyConfig` (failing closed to `FREE_ONLY` when `policy_warning is not None`).
- **Modified:** [backend/app/tests/test_alembic_database_url.py](backend/app/tests/test_alembic_database_url.py) (`EXPECTED_HEAD = "c9d7e4f6a810"`) and [backend/app/tests/test_stage1_paths_db_import_packaging.py](backend/app/tests/test_stage1_paths_db_import_packaging.py) (`version_num == "c9d7e4f6a810"`).
- **Added:** [backend/app/tests/test_audit_log_immutability.py](backend/app/tests/test_audit_log_immutability.py) — all 11 tests (7 original + 4 Turn 15 remediation tests):
  1. `test_audit_log_insert_succeeds_after_migration`
  2. `test_audit_log_update_is_rejected_by_sqlite_trigger`
  3. `test_audit_log_delete_is_rejected_by_sqlite_trigger`
  4. `test_audit_log_append_only_triggers_survive_session_reopen`
  5. `test_audit_log_policy_rows_do_not_change_runtime_policy`
  6. `test_audit_log_migration_preserves_existing_rows`
  7. `test_audit_log_migration_offline_sql_contains_both_triggers` (now verifies all 3 triggers + zero `IF NOT EXISTS`)
  8. `test_audit_log_insert_or_replace_cannot_replace_existing_row`
  9. `test_audit_log_replace_into_cannot_replace_existing_row`
  10. `test_audit_log_upsert_update_cannot_mutate_existing_row`
  11. `test_b18_migration_fails_closed_on_trigger_name_collision`

---

## 3. Exact Verification Evidence

| Check | Exact Output / Result | Exit Code |
|---|---|---:|
| Wheel rebuild (`scratch/g1_11r1_wheel/agentos-0.1.0-py3-none-any.whl`) | Rebuilt cleanly with all 3 triggers; reinstalled into `backend/.venv` | `0` |
| `backend/.venv/bin/pip check` | `No broken requirements found.` | `0` |
| `(cd backend && .venv/bin/alembic -c alembic.ini heads)` | `c9d7e4f6a810 (head)` (single linear head) | `0` |
| `(cd backend && .venv/bin/alembic -c alembic.ini upgrade head --sql)` | Emits `trg_audit_logs_no_replace`, `trg_audit_logs_no_update`, `trg_audit_logs_no_delete`; zero `IF NOT EXISTS` in `c9d7e4f6a810`; `3` matches for `AUDIT_LOG_APPEND_ONLY` | `0` |
| Ruff (`--no-cache` on edited migration + tests) | `All checks passed!` (`ruff=OK`) | `0` |
| Targeted pytest (`104` tests) | `104 passed in 52.35s` (incl. `11/11` in `test_audit_log_immutability.py`) | `0` |
| Full pytest (`554` collected, isolated `AGENTOS_HOME` & `--basetemp`) | `552 passed, 2 skipped in 105.29s (0:01:45)` | `0` |
| `git diff --check` | `git_diff_check=OK` | `0` |

*Skipped tests:* opt-in `test_milestone4_real_provider.py:27` and `test_milestone6_inference.py:655`.

---

## 4. Repository & Live Database Invariants (Read-Only)

- **Branch:** `main`
- **HEAD:** `39acf93f35f25e9ccad4f5f6379704a0fe559c34`
- **Rescue branch:** `rescue/phase45-accidental-commit` → `e157fd06c1a41d65db34badbbb3c516ebbe4164d`
- **Migration files:** `12` (linear chain ending at `c9d7e4f6a810`)
- **Live DB `backend/agentos.db` (`mode=ro`, unchanged):**
  - `sha256`: `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`
  - `tables`: `31`, `alembic_version`: `a7b5c2d4e608`, `PRAGMA integrity_check`: `ok`
