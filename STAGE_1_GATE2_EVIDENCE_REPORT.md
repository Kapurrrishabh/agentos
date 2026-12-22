# AgentOS — Production Roadmap Stage 1 / Gate 2 & Gate 2R1 Evidence Report

**Date:** 2026-12-21  
**Stage:** Production Roadmap Stage 1 — Database and Packaging Foundation (Workstream B / Gate 2: `G2-01`..`G2-07`, Remediation `Gate 2R1` + `Gate 2R2`)  
**Status:** **READY FOR REVIEW (Turn 14 — Gate 2R2)** — submitted to persistent Codex Reviewer session `01a298a1-6891-7f72-99eb-0e25fe4adf5e`  
**Prior Reviews:** Turn 12 (`CHANGES_REQUIRED`, [stage-1-gate2-review-01.md](docs/agent-coordination/reviews/stage-1-gate2-review-01.md)); Turn 13 (`CHANGES_REQUIRED`, [stage-1-gate2r1-review-01.md](docs/agent-coordination/reviews/stage-1-gate2r1-review-01.md) — 1 remaining defect: `G2R1-01`, now fixed)  
**Branch / HEAD:** `main` @ `39acf93f35f25e9ccad4f5f6379704a0fe559c34` (unchanged; zero commits, pushes, resets, stashes, cleans, or branch changes)  
**Rescue Branch:** `rescue/phase45-accidental-commit` @ `e157fd06c1a41d65db34badbbb3c516ebbe4164d` (unchanged)

---

## 1. Gate 2 / Gate 2R1 Matrix (`G2-01`..`G2-07`)

| Check ID | Criterion | Status | Evidence |
|---|---|---|---|
| `G2-01` | One canonical DB across CWDs & explicit legacy import (Decision 1) | **PASS** (Turn 12 confirmed) | `AppPaths.database_path`, `agentos db import --source <path>`, `setup_cmd()` non-mutating legacy detection, multi-CWD & import tests |
| `G2-02` | Clean Alembic offline & online migrations, zero runtime `create_all()` | **PASS** (Turn 12 confirmed) | `alembic upgrade head --sql` exit `0` (`33` `CREATE TABLE` statements incl. `verification_command_approvals`); `no_runtime_create_all=OK`; `test_alembic_upgrade_head_offline_sql_succeeds` |
| `G2-03` | Fresh wheel installation (bundling Alembic & `prompt_toolkit` core) | **READY FOR REVIEW** (remediated) | `prompt_toolkit>=3.0,<4` declared in `backend/pyproject.toml` and installed (`3.0.53`) in `backend/.venv`; wheel `agentos-0.1.0-py3-none-any.whl` bundles `14` Alembic files under `share/agentos/`; brand-new Python 3.13 clean-room venv (`/private/tmp/agentos_cleanroom_py313`) passed `pip check` exit `0`, `db upgrade` from `/private/tmp` (`b8c6d3e5f709`, integrity `ok`), `doctor` exit `0`, non-TTY piped check (`piped_driver=OK backend=noninteractive`), and real PTY check (`pty_rc=0 backend_pt=True got_hi=True`); tests `test_prompt_toolkit_declared_as_core_dependency` & `test_cleanroom_wheel_install_has_prompt_toolkit` |
| `G2-04` | Dependency & supply-chain integrity | **READY FOR REVIEW** (remediated) | `backend/.venv/bin/pip check` → `No broken requirements found.` (exit `0`); hash-verified lockfile [backend/requirements.lock](backend/requirements.lock) (`32` pinned runtime packages, `--hash=sha256:...`), verified with `pip install --dry-run --require-hashes --no-deps --no-index` (exit `0`); `pip-audit` reported **`No known vulnerabilities found`** (`pip_audit_deps=32 pip_audit_vulns=0`, JSON archived in `scratch/stage_1_gate2r1_pip_audit.json`) |
| `G2-05` | Backup & restore round trip (exclusive lock, no TOCTOU) | **READY FOR REVIEW** (remediated) | `DatabaseBackupService.restore()` now acquires `DatabaseAccessLock.acquire_exclusive(target)` **before** taking the protective snapshot via `backup_with_held_lock(target, lock=lock)`, returning `DESTINATION_IN_USE` with zero side effects if busy; tests `test_restore_refuses_when_shared_locked_without_side_effects`, `test_restore_snapshot_captures_latest_state`, `test_db_restore_clears_stale_wal_and_preserves_exact_rows` |
| `G2-06` | Restrictive DB & app-data permissions (fail-closed) | **READY FOR REVIEW** (remediated) | `DatabasePermissionError(reason_code="DATABASE_PERMISSION_ENFORCEMENT_FAILED")`, `ensure_private_db_file()`, and fail-closed `enforce_db_file_permissions()` (no silent `except OSError: pass`, checks `(mode & 0o077) == 0`, nested `finally: lock.release()`); `db_upgrade()` creates DB privately, sets `os.umask(0o077)` during Alembic, and enforces `0o600` on DB/`-wal`/`-shm` in `finally` (before `doctor` runs); clean-room `/private/tmp` check verified `BEFORE_DOCTOR home_mode=0o700 db_mode=0o600`; tests `test_db_upgrade_immediately_sets_private_modes`, `test_db_upgrade_sets_wal_shm_modes_before_doctor`, `test_permission_enforcement_failure_fails_closed` |
| `G2-07` | Upgrade & rollback verification (exclusive lock held) | **READY FOR REVIEW** (remediated) | `cli.py::db_upgrade()` acquires `DatabaseAccessLock.acquire_exclusive(db_path)` **before** `backup_with_held_lock()` and holds it through `command.upgrade()` and permission enforcement, exiting `2` with `DESTINATION_IN_USE` and zero backup/mutation when shared-locked; tests `test_db_upgrade_refuses_when_shared_locked`, `test_upgrade_holds_exclusive_lock_through_backup_and_migration`, `test_db_upgrade_creates_verified_snapshot_and_rollback_restores_prior_revision` |

---

## 2. Gate 2R1 Changes (Addressing All 4 Turn 12 Findings)

1. **`backend/app/database/session.py` & `backend/app/database/__init__.py`:**
   - Added `DatabasePermissionError` (`reason_code="DATABASE_PERMISSION_ENFORCEMENT_FAILED"`), `_chmod_and_verify_private()`, and `ensure_private_db_file()`.
   - Removed silent `except OSError: pass` from `enforce_db_file_permissions()`; verifies `(actual & 0o077) == 0` and rejects symlinks.
   - Ensured `lock.release()` always runs in nested `finally` blocks in `create_agentos_engine()` (`_dispose_with_unlock`) and `LockingSession.close()`.
   - Lazily exported `DatabasePermissionError` and `ensure_private_db_file` from `app.database`.
2. **`backend/app/database/backup.py`:**
   - Extracted `backup_with_held_lock(self, source, *, lock)` validating `lock.is_held` and matching `lock_file_for_db(source_path)` (`DATABASE_LOCK_REQUIRED`).
   - Refactored `backup()` to acquire `LOCK_SH` and delegate to `backup_with_held_lock()`.
   - Fixed `restore()` TOCTOU race: acquires `LOCK_EX | LOCK_NB` **before** calling `backup_with_held_lock(target, lock=lock)`, returning `DESTINATION_IN_USE` with zero side effects if busy. Enforces `0o600` via `enforce_db_file_permissions()`.
3. **`backend/app/cli.py`:**
   - Added `import os`.
   - Hardened `db_upgrade()`: resolves `config_path`, acquires `DatabaseAccessLock.acquire_exclusive(db_path)` **before** pre-upgrade backup (`backup_with_held_lock()`), calls `ensure_private_db_file(db_path, mode=0o600)`, wraps `command.upgrade()` in `os.umask(0o077)` restored in `finally`, and calls `enforce_db_file_permissions(db_path, mode=0o600)` in `finally` (both success and failure paths). Exits `2` with `DESTINATION_IN_USE` or `DATABASE_PERMISSION_ENFORCEMENT_FAILED` on failure.
4. **`backend/pyproject.toml` & `backend/requirements.lock`:**
   - Added `"prompt_toolkit>=3.0,<4"` to `[project].dependencies` (owner-approved, `prompt_toolkit==3.0.53` installed in `backend/.venv`).
   - Generated hash-verified [backend/requirements.lock](backend/requirements.lock) (`32` pinned runtime packages, `--hash=sha256:...`).
5. **`backend/app/tests/test_stage1_paths_db_import_packaging.py`:**
   - Added all 9 Turn 12 Reviewer-requested regression tests:
     - `test_db_upgrade_refuses_when_shared_locked`
     - `test_upgrade_holds_exclusive_lock_through_backup_and_migration`
     - `test_restore_refuses_when_shared_locked_without_side_effects`
     - `test_restore_snapshot_captures_latest_state`
     - `test_db_upgrade_immediately_sets_private_modes`
     - `test_db_upgrade_sets_wal_shm_modes_before_doctor`
     - `test_permission_enforcement_failure_fails_closed`
     - `test_prompt_toolkit_declared_as_core_dependency`
     - `test_cleanroom_wheel_install_has_prompt_toolkit`

---

## 3. Exact Verification Evidence (Gate 2R2 — latest)

| Check | Exact Output / Result | Exit Code |
|---|---|---:|
| `G2R1-01` fix (`backend/app/database/session.py:120-155`) | `ownership_transferred` + `released` guards + `except BaseException` best-effort `eng.dispose()` + `finally` releasing `lock` if not transferred | `0` |
| `G2R1-01` regression test (`test_create_agentos_engine_releases_lock_when_permission_enforcement_fails`) | Asserts `DatabasePermissionError(reason_code="DATABASE_PERMISSION_ENFORCEMENT_FAILED")`, `disposed == [True]`, and immediate nonblocking `LOCK_EX` acquisition succeeds | `0` |
| `backend/.venv/bin/pip check` | `No broken requirements found.` | `0` |
| Wheel build offline (`scratch/gate2r2_wheel/agentos-0.1.0-py3-none-any.whl`) | Rebuilt cleanly with `prompt_toolkit>=3.0,<4` + `G2R1-01` fix + 14 Alembic files under `share/agentos/`; reinstalled into `backend/.venv` | `0` |
| Clean-room Python 3.13 venv (`/private/tmp/agentos_cleanroom_py313`, Gate 2R1 run) | `pip check`: `No broken requirements found.`; `db upgrade` from `/private/tmp`: `BEFORE_DOCTOR home_mode=0o700 db_mode=0o600 rev=b8c6d3e5f709 integrity=ok`; `doctor_exit=0`; `prompt_toolkit_version=3.0.53`; `/private/tmp/agentos.db` absent | `0` |
| Clean-room `TerminalPromptDriver` piped & real PTY (Gate 2R1 run) | `piped_driver=OK backend=noninteractive`; `pty_rc=0 backend_pt=True got_hi=True` (`cleanroom_prompt_driver=OK`) | `0` |
| Hash-verified lockfile (`backend/requirements.lock`, 32 packages) | `pip install --dry-run --require-hashes --no-deps --no-index --find-links ... -r backend/requirements.lock` → `lockfile_dryrun_exit=0` | `0` |
| `pip-audit -r backend/requirements.lock --no-deps --disable-pip` | `No known vulnerabilities found` (`pip_audit_deps=32 pip_audit_vulns=0`) | `0` |
| Ruff (`--no-cache` on `app/ alembic/env.py` + 5 edited migrations) | `All checks passed!` (`ruff=OK`) | `0` |
| Targeted pytest (96 tests) | `96 passed in 69.58s (0:01:09)` | `0` |
| Full pytest (543 collected, isolated `AGENTOS_HOME` & `--basetemp`) | `541 passed, 2 skipped in 101.63s (0:01:41)` | `0` |
| `git diff --check` | `git_diff_check=OK` | `0` |

*Note on `pip-audit` warning:* `pip-audit` printed `--no-deps is supported, but users are encouraged to fully hash their pinned dependencies` — all 32 transitive runtime dependencies from the clean-room install **are** explicitly pinned and SHA-256 hashed in `backend/requirements.lock`.

---

## 4. Repository & Live Database Invariants (Verified Read-Only)

- **Branch:** `main`
- **HEAD:** `39acf93f35f25e9ccad4f5f6379704a0fe559c34`
- **Rescue branch:** `rescue/phase45-accidental-commit` → `e157fd06c1a41d65db34badbbb3c516ebbe4164d`
- **Live DB `backend/agentos.db` (`mode=ro`, unchanged):**
  - `sha256`: `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`
  - `tables`: `31`, `alembic_version`: `a7b5c2d4e608`, `PRAGMA integrity_check`: `ok`
  - Mode `0o644` preserved untouched (repo-local legacy DB per Stage 1 policy).

---

## 5. Non-Gate-2 Items Tracked Separately

- **`G1-11` / `B18` (`AuditLog` append-only SQLite triggers):** Outside Gate 2 (required before Gate 1 closure); sequenced immediately after Gate 2 acceptance.
- **2 skipped tests:** Documented opt-in live-provider tests (`test_milestone4_real_provider.py:27`, `test_milestone6_inference.py:655`).
- **Owner-approved Stage 3 thresholds (5/5):** Recorded in `docs/agent-coordination/DECISION_LOG.md` for Stage 3 / Gate 4.
- **Subprocess env sanitization** is **not** an OS sandbox. `FREE_ONLY` remains enabled.
