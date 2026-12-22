# Production Roadmap Stage 1 — Database and Packaging Foundation

## Scope

Workstream B and Gate 2 (`G2-01` through `G2-07`) from the approved production roadmap and release gates.

## Status

**READY FOR REVIEW (Turn 13 — Gate 2R1 Remediation Complete)** — Full evidence in [STAGE_1_GATE2_EVIDENCE_REPORT.md](../../../STAGE_1_GATE2_EVIDENCE_REPORT.md). Prior Turn 12 verdict (`CHANGES_REQUIRED`) preserved verbatim in [stage-1-gate2-review-01.md](../../reviews/stage-1-gate2-review-01.md).

## Completed & Verified Work (Gate 2 + Gate 2R1)

- **Exclusive Maintenance Locking (`G2-05`, `G2-07`):**
  - `DatabaseBackupService.backup_with_held_lock(source, *, lock)` enforces a held lock matching `lock_file_for_db(source_path)` (`DATABASE_LOCK_REQUIRED`).
  - `DatabaseBackupService.restore()` acquires `LOCK_EX | LOCK_NB` **before** taking the protective snapshot via `backup_with_held_lock()` (eliminates TOCTOU race; returns `DESTINATION_IN_USE` with zero side effects if busy).
  - `cli.py::db_upgrade()` acquires `LOCK_EX | LOCK_NB` **before** pre-upgrade backup and holds it through Alembic migration and permission enforcement.
- **Fail-Closed `0o600` Permissions (`G2-06`):**
  - `DatabasePermissionError(reason_code="DATABASE_PERMISSION_ENFORCEMENT_FAILED")`, `ensure_private_db_file()`, and fail-closed `enforce_db_file_permissions()` (no silent `except OSError: pass`, checks `(actual & 0o077) == 0`, rejects symlinks).
  - `db_upgrade()` creates DB privately, wraps `command.upgrade()` in `os.umask(0o077)`, and enforces `0o600` on DB/`-wal`/`-shm` in `finally` (before `doctor` runs).
  - Clean-room `/private/tmp` check verified `BEFORE_DOCTOR home_mode=0o700 db_mode=0o600 rev=b8c6d3e5f709 integrity=ok`.
- **`prompt_toolkit` Core Dependency & Clean-Room Python 3.13 Install (`G2-03`):**
  - Owner-approved `"prompt_toolkit>=3.0,<4"` declared in `backend/pyproject.toml` and installed (`3.0.53`) in `backend/.venv`.
  - Wheel rebuilt with 14 Alembic files under `share/agentos/`; installed into brand-new `/private/tmp/agentos_cleanroom_py313` outside `~/Desktop`.
  - Verified `pip check` exit `0`, `db upgrade` -> `doctor` exit `0`, non-TTY piped check (`piped_driver=OK backend=noninteractive`), and real PTY check (`pty_rc=0 backend_pt=True got_hi=True`).
- **Hash-Verified Lockfile & Supply-Chain Audit (`G2-04`):**
  - Generated `backend/requirements.lock` (`32` pinned runtime packages, `--hash=sha256:...`).
  - Verified with `pip install --dry-run --require-hashes --no-deps --no-index` (exit `0`).
  - `pip-audit` reported `No known vulnerabilities found` (`pip_audit_deps=32 pip_audit_vulns=0`).
- **Verification Suite:**
  - All 9 Reviewer-requested regression tests added in `test_stage1_paths_db_import_packaging.py`.
  - Ruff (`--no-cache`): `All checks passed!`.
  - Targeted pytest: **`95 passed in 52.61s`**.
  - Full pytest: **`540 passed, 2 skipped in 94.38s`**.
  - `git diff --check`: OK. Live DB SHA-256 unchanged (`459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`).

## Gate

Submitted directly to persistent Codex Reviewer (`01a298a1-6891-7f72-99eb-0e25fe4adf5e`) in Turn 13. Do not claim Gate 2 accepted or migrate live DB until explicit Reviewer verdict arrives.
