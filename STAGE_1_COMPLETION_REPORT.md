# AgentOS — Stage 1 Completion Report

**Scope:** Canonical `AppPaths`, database URL consolidation, explicit backup-first legacy DB import (`agentos db import`), packaging reliability (including offline wheel rebuild & reinstall), and session reliability.
**Baseline preserved:** Stage 0 / Stage 0R2 protections intact (`FREE_ONLY`, native macOS-first, no runtime-state relocation or persistent policy config — deferred to Stage 2+; cross-platform `HostRuntime` deferred to Stage 7).

---

## 1. Repository & Live Database Safeguards

| Check | Result |
|---|---|
| Branch | `main` |
| `HEAD` | `39acf93f35f25e9ccad4f5f6379704a0fe559c34` |
| Rescue branch (`rescue/phase45-accidental-commit`) | `e157fd06c1a41d65db34badbbb3c516ebbe4164d` |
| Alembic migration files | `11` (head `b8c6d3e5f709`; zero new migrations added) |
| `git diff --check` | `OK` |
| Live DB `backend/agentos.db` (`mode=ro`) SHA-256 | `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` (unchanged) |
| Live DB tables / Alembic revision / integrity | `31` / `a7b5c2d4e608` / `ok` |
| Protected Git history operations | None (no commit, push, merge, reset, rebase, stash, clean, or branch change) |

---

## 2. Stage 1 Deliverables

### A. Canonical `AppPaths` & Database URL Precedence (`backend/app/paths.py`)
- Immutable frozen `AppPaths` model (`extra="forbid"`, `frozen=True`) rooted at `~/Library/Application Support/AgentOS/` (with `AGENTOS_HOME` override for tests and controlled deployments).
- Exposes `root_dir`, `data_dir`, `database_path` (`agentos.db`), `config_dir`, `logs_dir`, `backups_dir`, and reserved `projects_state_dir` (`projects/`, **not** eagerly created in Stage 1; project runtime-state relocation remains Stage 2).
- `ensure_directories(mode=0o700)` creates only required AgentOS-owned directories with restrictive permissions.
- `validate_sqlite_database_url()` and `resolve_database_url()` enforce strict precedence:
  1. Explicit CLI `--database` override (file path or `sqlite:///...` URL)
  2. `AGENTOS_DATABASE_URL` environment variable
  3. Canonical `AppPaths.database_path`
- Rejects non-SQLite schemes (`UNSUPPORTED_DATABASE_BACKEND`) and empty/malformed/relative SQLite URLs (`INVALID_DATABASE_URL`) without leaking embedded credentials.
- Wired through:
  - `backend/app/config.py` (default `database_url` via `resolve_database_url()`)
  - `backend/app/database/session.py` (`create_agentos_engine()`, `create_session_factory()`, `open_db_session()`)
  - `backend/app/database/__init__.py` (lazy `__getattr__` exports so importing `app.database.models` from `alembic/env.py` never triggers eager `create_engine()` side effects)
  - `backend/alembic.ini` (`sqlalchemy.url =` blank) and `backend/alembic/env.py` (removed unused `DEFAULT_DATABASE_URL = "sqlite:///./agentos.db"` fallback; precedence remains `AGENTOS_DATABASE_URL` > `sqlalchemy.url` > `AppPaths.database_path`)
  - `backend/app/cli.py` (merged `--database` and `ctx.call_on_close(_close_cli_resources)` into the single `root_callback`, plus `try`/`finally` cleanup in `main()`; refuses to overwrite existing non-SQLite or corrupt DB files; initializes schema only for brand-new empty DBs; preserves legacy test `cli.SessionLocal` monkeypatch without disposing externally injected engines)
  - `backend/app/mcp/provider_configs.py` (uses `resolve_database_url(cli_database=database_url)` instead of guessing `Path(backend_cwd) / "agentos.db"`)

### B. Explicit Legacy DB Import (`backend/app/database/import_service.py` + `agentos db import`)
- CLI command: `agentos db import --source <path> [--destination <path>] [--replace]`
- Source validation: must exist (`SOURCE_NOT_FOUND`), be a regular non-symlink file (`SOURCE_NOT_REGULAR_FILE`), pass SQLite magic header check (`SOURCE_NOT_SQLITE`), not equal destination (`SOURCE_EQUALS_DESTINATION`), open read-only, pass `PRAGMA integrity_check` (`SOURCE_DB_CORRUPT`), and match known AgentOS Alembic revisions/schema (`SOURCE_DB_INCOMPATIBLE`).
- Locking: exclusive non-blocking `fcntl.flock` destination import lock (`DESTINATION_IN_USE`).
- Conflict & overwrite protection: detects duplicate project IDs/root paths, refuses existing destination without `--replace` (`DESTINATION_EXISTS`).
- Backup-first & atomic install: timestamped backup of any existing destination under `backups_dir` with verified SHA-256 (`BACKUP_FAILED`), import into same-filesystem temp file (`IMPORT_FAILED`), post-copy integrity & revision verification, atomic `os.replace()` install (`IMPORT_VERIFY_FAILED`), cleanup of temp files on failure while preserving original source and destination/backup.
- Summary table prints source/destination paths & hashes, backup path & hash, schema revisions, table count, `integrity_check`, `replaced_existing`, and conflicts without exposing secrets/credentials.

### C. Packaging & Installed-Package Reliability
- Initial check against `/tmp` discovered `backend/.venv` still held a **stale Phase 4.5 non-editable wheel** (`agentos db import --help` failed with `No such command 'db'`).
- Rebuilt a fresh offline pure-Python wheel (`agentos-0.1.0-py3-none-any.whl`) using system `python3`'s `setuptools.build_meta.build_wheel` (no network, no new dependencies; `backend/.venv` has no `setuptools` installed) and reinstalled with `backend/.venv/bin/pip install --no-deps --force-reinstall`. Temporary `build/` and `agentos.egg-info/` were removed.
- Verified installed CLI from `/tmp` (unrelated CWD):
  - `/Users/rishabhkapur/Desktop/agentos/backend/.venv/bin/agentos --help` → exit `0` (`installed_help=OK`)
  - `/Users/rishabhkapur/Desktop/agentos/backend/.venv/bin/agentos db import --help` → exit `0` (`installed_db_import_help=OK`)
  - `AGENTOS_HOME=/tmp/agentos_stage1_pkg_check /Users/rishabhkapur/Desktop/agentos/backend/.venv/bin/agentos doctor` → exit `0` (`installed_doctor_canonical_db=OK`; created `/tmp/agentos_stage1_pkg_check/agentos.db` and did **not** create `/tmp/agentos.db`; temp dir removed afterward).

### D. Stale-Wheel Discovery Fixed in `test_mcp_tool_naming.py`
- Rebuilding the wheel immediately exposed a real test defect in `backend/app/tests/test_mcp_tool_naming.py::test_stdio_initialize_tools_list_and_harmless_invocation`: it spawned `[sys.executable, "-m", "app", "mcp", "serve"]` from `cwd=tmp_path` without `PYTHONPATH`, so it had silently been testing the **stale Phase 4.5 wheel** (which lacked Stage 0R2's `auth_context=None` requirement).
- Against the real Stage 0R2 + Stage 1 wheel, unauthenticated `tools/call` correctly returned `MCP_UNAUTHENTICATED`.
- Updated the test **without weakening auth and without touching real macOS Keychain**:
  - Subprocess verifies `initialize`, `notifications/initialized`, `tools/list` (21 dot-free Antigravity-valid names), and that unauthenticated `get_task_context` and `agentos.get_task_context` both fail closed with `MCP_UNAUTHENTICATED`.
  - In-process `AgentOSMCPServer.handle_message()` with `InMemoryTestKeyring` (`allow_test_backend=True`) + `agentos/authenticate` handshake verifies both bare `get_task_context` and legacy `agentos.get_task_context` succeed (`isError is False`, `structuredContent["task_id"] == task_id`).

### E. Session Reliability
- `SessionService.continue_session()` truthfully reports `continuation_mode="native_resume"` only when `supports_cold_resume=True` and otherwise reports `continuation_mode="context_reconstructed"` with persisted `bundle_checksum` and audit entry (`session_context_reconstructed`).
- `open_db_session()` and `cli._close_cli_resources()` close sessions and dispose transient engines on both normal exit and exceptions.

---

## 3. Verification Results (Exact Outputs — Stage 1R2)

| Check | Result | Exit |
|---|---|---:|
| `PYTHONDONTWRITEBYTECODE=1 backend/.venv/bin/ruff check --no-cache app/ alembic/env.py` | `All checks passed!` | 0 |
| Targeted Stage 1R2/Alembic/MCP/packaging suite (`-p no:cacheprovider --basetemp=.../stage1r2`) | `49 passed in 27.77s` | 0 |
| Full suite (`-p no:cacheprovider --basetemp=.../full`) | `491 passed, 2 skipped in 66.64s (0:01:06)` | 0 |
| `git diff --check` | `diff_check=OK` | 0 |
| Installed CLI from `/tmp` (`agentos --help`, `agentos db import --help`, `agentos doctor`) | `installed_help=OK`, `installed_db_import_help=OK`, `installed_doctor_canonical_db=OK` | 0 |
| Live DB SHA-256 (`mode=ro`, before & after) | `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` | 0 |

The 2 skipped tests are the documented opt-in real-provider tests (`test_milestone4_real_provider.py:27`, `test_milestone6_inference.py:655`).

---

## 3B. Stage 1R2 Remediation (Codex Turn 7 `CHANGES_REQUIRED` — Default `SessionLocal` / `get_db()` Lock Coverage)

- Added `LockingSession(Session)` and `_sqlite_path_for_bind()` in `backend/app/database/session.py` (exported lazily in `backend/app/database/__init__.py`).
- Wired `class_=LockingSession` into both `create_session_factory()` and the module-level `SessionLocal` (used by `get_db()`).
- Acquires `LOCK_SH` when a session opens on a file-backed SQLite DB (preserves `:memory:` and test-injected engines, never locks at module import time so `agentos db import` never self-blocks on the default engine), and releases idempotently in `close()` (covering normal close, context-manager exit, exceptions, and generator close).
- Added all 4 Codex Turn 7 named tests in `backend/app/tests/test_stage1_paths_db_import_packaging.py`:
  - `test_import_refuses_destination_while_get_db_session_is_open`
  - `test_import_succeeds_after_get_db_session_closes`
  - `test_default_session_factory_holds_shared_lock`
  - `test_db_import_command_does_not_self_block_on_default_engine`
- Rebuilt `agentos-0.1.0-py3-none-any.whl` offline and reinstalled into `backend/.venv`, confirming `/tmp` installed CLI checks exit `0`.

---

## 3A. Stage 1R1 Remediation (Codex Turn 6 `CHANGES_REQUIRED`)

All four Codex Turn 6 findings were implemented without adding any Alembic migration or touching the live DB:

1. **Item A (High) — Coordinated DB Locking (`backend/app/database/locking.py`):**
   - Added `DatabaseAccessLock` / `DatabaseLockError` / `lock_file_for_db()` using POSIX `fcntl.flock` keyed by canonical DB path (`.<db>.agentos.lock`, dedicated `os.open()` FD per acquisition so same-process and cross-process locking both work reliably).
   - `create_agentos_engine()` (`session.py`) acquires `LOCK_SH` before opening file-backed SQLite DBs, releases immediately on engine-creation error, stores `eng._agentos_db_lock`, and wraps `eng.dispose` to release idempotently.
   - `cli.py` wraps `mcp_serve()` in `try/finally: _close_cli_resources()` and releases locks if `create_all` or session creation fails in `db()`.
   - `AgentOSMCPServer` (`mcp/server.py`) acquires `LOCK_SH` for file-backed SQLite binds and releases it in idempotent `close()` and `serve_stdio_async()`'s `finally`.
   - `DatabaseImportService` acquires `LOCK_EX | LOCK_NB` before destination inspection/conflict check/backup/import/replace/cleanup and fails closed with `DESTINATION_IN_USE`.
   - Added 5 named tests: `test_import_refuses_destination_while_regular_db_session_is_open`, `test_import_succeeds_after_regular_db_session_closes`, `test_import_refuses_destination_while_mcp_server_holds_db`, `test_db_lock_released_on_cli_exception`, `test_db_lock_released_on_engine_creation_failure`.

2. **Item B (High) — Revision-Aware Schema Validation (`backend/app/database/import_service.py`):**
   - Probed exact cumulative schemas for all 11 Alembic revisions (`3b9182ebb27b` through `b8c6d3e5f709`).
   - Added `_inspect_sqlite_schema()` (`PRAGMA table_info` column sets) and `_validate_agentos_schema()` enforcing `CORE_REQUIRED_COLUMNS` (`projects.{id,name,root_path}`, `tasks.{id,project_id,name,status}`) unconditionally plus all cumulative tables/columns for any claimed Alembic revision.
   - Existing destinations are validated before conflict checking, backup, or replacement (`DESTINATION_DB_INCOMPATIBLE`). Source mismatches raise `SOURCE_DB_INCOMPATIBLE`; post-copy verification re-runs full schema validation (`IMPORT_VERIFY_FAILED`).
   - Added 4 named tests: `test_db_import_rejects_known_revision_without_core_tables`, `test_db_import_rejects_known_revision_with_missing_required_column`, `test_db_import_accepts_supported_legacy_schema`, `test_db_import_rejects_incompatible_destination_before_replace`.

3. **Item C (Medium) — Shared SQLite URL Validation in Alembic (`backend/alembic/env.py`):**
   - Wired `resolve_database_url()` through `app.paths.validate_sqlite_database_url()` with precedence `AGENTOS_DATABASE_URL` > `sqlalchemy.url` > `AppPaths.database_path`.
   - Rejects non-SQLite backends (`UNSUPPORTED_DATABASE_BACKEND`) and relative/malformed SQLite URLs (`INVALID_DATABASE_URL`) in both online and offline modes without leaking embedded credentials.
   - Updated `test_alembic_database_url.py::test_offline_sql_uses_env_override_and_never_leaks_password` (offline `postgresql://` now fails closed with `UNSUPPORTED_DATABASE_BACKEND`, no password leaked) and added all 5 named tests: `test_alembic_env_url_rejects_non_sqlite_backend`, `test_alembic_env_url_rejects_relative_sqlite_path`, `test_alembic_env_url_honors_environment_precedence`, `test_alembic_env_url_uses_canonical_default_when_config_blank`, `test_alembic_url_error_does_not_expose_credentials`.

4. **Item D (Medium) — Fail-Closed Conflict Inspection (`backend/app/database/import_service.py`):**
   - `_detect_project_conflicts()` raises `DatabaseImportError(..., reason_code="CONFLICT_CHECK_FAILED")` on any `sqlite3.Error` or missing `projects` columns instead of returning `[]`, and redacts emitted conflict strings with `SecretRedactor`.
   - Added 3 named tests: `test_db_import_conflict_scan_failure_blocks_replace`, `test_db_import_reports_no_conflicts_only_after_successful_scan`, `test_db_import_conflict_error_preserves_destination_and_source`.

5. **Wheel rebuild:** Rebuilt `agentos-0.1.0-py3-none-any.whl` offline via system `python3` (`setuptools.build_meta.build_wheel`), reinstalled into `backend/.venv`, and re-verified `agentos --help`, `agentos db import --help`, and `agentos doctor` from `/tmp` with isolated `AGENTOS_HOME` (all exit `0`).

---

## 4. Honest Residual Limitations (Out of Stage 1 Scope)

- **Project runtime-state relocation** to `~/Library/Application Support/AgentOS/projects/<project_id>/` is deferred to **Stage 2** (`projects_state_dir` is reserved only).
- **Persistent `PolicyConfig` and `prompt_toolkit` terminal UX** remain deferred to **Stage 2**.
- **Alembic scripts & `alembic.ini` packaging inside wheels**: `pyproject.toml` still excludes `alembic*`; no schema migration was added in Stage 1, so migrations are run from source checkout. Revisit bundling if a later stage introduces a migration required by wheel-only installs.
- **Subprocess environment sanitization is not an OS sandbox** (unchanged Stage 0 disclosure).
- **Build tooling in `backend/.venv`**: `setuptools` is not installed inside `backend/.venv`; wheel build used system `python3`'s `setuptools.build_meta` offline.
- **Cross-platform `HostRuntime`** remains deferred to **Stage 7** after Gate 7.
