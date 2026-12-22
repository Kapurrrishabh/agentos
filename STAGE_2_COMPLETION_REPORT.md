# AgentOS — Stage 2 Completion Report

**Scope:** External project runtime-state relocation (`~/Library/Application Support/AgentOS/projects/<project_id>/`), explicit backup-first state migration (`agentos state migrate`), durable versioned `PolicyConfig` / `PolicyService` (`agentos policy show|set`), and interactive/non-interactive `TerminalPromptDriver` (with optional `prompt_toolkit` support and fail-closed `ASK` confirmation).
**Baseline preserved:** Stage 0, Stage 0R2, Stage 1, and Stage 1R2 guarantees intact (`FREE_ONLY`, native macOS-first, zero Alembic migrations added, zero writes to live `backend/agentos.db`). Stage 3+ remains paused pending independent review.

---

## 1. Repository & Live Database Safeguards

| Check | Result |
|---|---|
| Branch | `main` |
| `HEAD` | `39acf93f35f25e9ccad4f5f6379704a0fe559c34` |
| Rescue branch (`rescue/phase45-accidental-commit`) | `e157fd06c1a41d65db34badbbb3c516ebbe4164d` |
| Alembic migration files | `11` (zero new migrations added) |
| `git diff --check` | `diff_check=OK` |
| Live DB `backend/agentos.db` (`mode=ro`, before & after) | `sha256=459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`, `tables=31`, `alembic_version=a7b5c2d4e608`, `integrity_check=ok` |

---

## 2. Stage 2 Deliverables

### A. External Project Runtime State & Explicit Migration
- **`backend/app/paths.py`:** Added `ProjectStatePathError` (`PROJECT_STATE_PATH_INVALID`), `validate_project_id()`, `deterministic_project_state_id()`, and `resolve_project_state_dir(project_id, app_paths=..., create=...)` canonicalizing beneath `AppPaths.projects_state_dir` (`0o700`), rejecting symlinks and traversal escapes.
- **Relocated generated state out of repositories:**
  - `backend/app/memory/markdown_store.py`: `memory/`, `rules/`, `context/` live externally under `projects/<project_id>/`. `resolve_safe_path()` maps logical `.agentos/*` paths safely inside external state while user-managed `AGENTS.md`, `GEMINI.md`, `.github/copilot-instructions.md` stay under `project_root` (only when `write_native_rules=True`, never overwriting existing files).
  - `backend/app/memory/graph_store.py`: LadybugDB graph store writes under external `projects/<project_id>/graph/` (`0o700`).
  - `backend/app/memory/coordinator.py`: validates memory targets against external `state_dir` via `SafeFilePolicy` (preserving `proposals/` protection, secret rejection, and traversal checks).
  - Updated `session_bootstrap.py`, `delegation/service.py`, `mcp/server.py`, `tui/shell.py`, and `cli.py` to pass `project_id=project.id` everywhere.
- **Explicit migration (`backend/app/memory/state_migration.py` + `agentos state migrate`):**
  - Supports `--project-id`, `--repo`, `--dry-run`, `--overwrite`.
  - Migrates only generated subtrees (`memory`, `rules`, `context`, `graph`, `runs`, `workflows`, `implementation_state.json`), preserves user-owned files (`AGENTS.md`, `GEMINI.md`, `.github/copilot-instructions.md`), never deletes `<repo>/.agentos/`.
  - Creates verified `.tar.gz` backup under `AppPaths.backups_dir` before copying (`PROJECT_STATE_BACKUP_FAILED`).
  - Idempotent (SHA-256 comparison skips identical files; raises `PROJECT_STATE_CONFLICT` on differing files unless `--overwrite`).
  - Atomic temp-file + checksum verification + `os.replace()` per file (`PROJECT_STATE_MIGRATION_FAILED` on copy/verify errors).

### B. Durable `PolicyConfig` & `PolicyService`
- **`backend/app/security/policy_config.py`:** Frozen versioned Pydantic model (`schema_version=1`, `extra="forbid"`). Secure defaults: `routing_mode="FREE_ONLY"`, `allow_paid_api=False` (cannot be widened), `permission_mode="ASK"`, `verification_default_deny=True` (cannot be disabled), `require_shell_approval=True`, `require_protected_action_approval=True`. Rejects secrets via `SecretRedactor`. Includes `is_authority_widening()`.
- **`backend/app/security/policy_service.py`:** Persists versioned JSON at `AppPaths.config_dir / "policy.json"`. Fails closed to defaults on missing/malformed/unsupported config (raises `POLICY_CONFIG_INVALID` / `POLICY_CONFIG_VERSION_UNSUPPORTED` when `strict=True`). Enforces `POLICY_CHANGE_REQUIRES_CONFIRMATION` for authority-widening updates. Backs up previous `policy.json` under `backups_dir`, writes temp file, re-validates, `chmod 0o600`, atomically `os.replace()` (`POLICY_WRITE_FAILED` preserves previous file on failure).
- **CLI (`backend/app/cli.py`):** Added `agentos policy show` and `agentos policy set` (interactive confirmation on TTY or explicit `--confirm`; denies non-TTY widening without confirmation).

### C. Terminal UX (`backend/app/tui/prompt.py` & `shell.py`)
- Added `TerminalPromptDriver`: uses `prompt_toolkit.PromptSession` automatically when installed and attached to a real TTY (history, slash-command completion, multiline-safe input), falls back cleanly to stdlib `input()` in TTYs without `prompt_toolkit`, and handles non-TTY/piped input line-by-line without blocking.
- Cleanly handles `KeyboardInterrupt` (`cancelled=True`) and `EOFError` (`eof=True`).
- `confirm_ask()` strictly fails closed on non-TTY, EOF, `KeyboardInterrupt`, and ambiguous responses.
- Did **not** add `prompt_toolkit` to `pyproject.toml` required dependencies (it is not installed in `backend/.venv`, keeping installation offline/no-new-deps); added it to `OPTIONAL_SDK_IMPORTS` in `test_packaging_cli.py`.
- Preserved `sys` stream pass-through in `shell.py::_confirm_tui_ask_action` so existing Stage 0R2 TTY regression tests pass unmodified.

### D. Packaging & Installed CLI Verification
- Rebuilt offline wheel (`agentos-0.1.0-py3-none-any.whl`) via system `python3` (`setuptools.build_meta.build_wheel`) and reinstalled with `backend/.venv/bin/pip install --no-deps --force-reinstall`.
- Verified from `/tmp` with isolated `AGENTOS_HOME`:
  - `installed_help=OK`
  - `installed_state_migrate_help=OK`
  - `installed_policy_show=OK`
  - `installed_doctor_canonical_db=OK` (no `/tmp/agentos.db`)

---

## 3. Verification Results (Exact Outputs — Stage 2R2)

| Check | Result | Exit |
|---|---|---:|
| `PYTHONDONTWRITEBYTECODE=1 backend/.venv/bin/ruff check --no-cache app/ alembic/env.py` | `All checks passed!` | 0 |
| Targeted (`test_stage2_state_policy_tui.py`, `test_stage1_paths_db_import_packaging.py`, `test_phase4_native_workspace_cli.py`, `test_v3_graph_memory.py`, isolated `AGENTOS_HOME`) | `73 passed in 23.82s` | 0 |
| Full suite (`-p no:cacheprovider --basetemp=.../full`, isolated `AGENTOS_HOME`) | `523 passed, 2 skipped in 67.68s (0:01:07)` | 0 |
| `git diff --check` | `diff_check=OK` | 0 |
| Installed CLI from `/tmp` | `installed_help=OK`, `installed_state_migrate_help=OK`, `installed_policy_show=OK`, `installed_doctor_canonical_db=OK` | 0 |
| Live DB SHA-256 (`mode=ro`, before & after) | `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` | 0 |

All 32 Stage 2 + Stage 2R1 + Stage 2R2 named tests pass in `backend/app/tests/test_stage2_state_policy_tui.py`. The 2 skipped tests are the documented opt-in real-provider tests.

---

## 3B. Stage 2R2 Remediation (Codex Turn 10 `CHANGES_REQUIRED`)

- **Authoritative routing precedence (`backend/app/tui/shell.py`, `backend/app/cli.py`):** When valid `policy.json` exists, `PolicyConfig.routing_mode` is authoritative over any stale `routing_mode_changed` audit row. When `policy.json` is corrupt/unsupported, `_load_routing_mode()` fails closed to `RoutingMode.FREE_ONLY` (never stale audit). When `policy.json` does not exist yet, legacy audit fallback accepts only `FREE_ONLY` or `LOCAL_ONLY`. `agentos policy show` now reports `routing_source` (`policy.json` vs `default_fail_closed`).
- **Immutable approval gates (`backend/app/security/policy_config.py`, `backend/app/cli.py`):** `require_shell_approval=False` and `require_protected_action_approval=False` are now rejected with `POLICY_CONFIG_INVALID` (matching `allow_paid_api=True` and `verification_default_deny=False`). Removed `--no-require-shell-approval` and `--no-require-protected-action-approval` from `agentos policy set`, and labeled both `(immutable Stage 0)` in `agentos policy show`.
- **Added all 8 Turn 10 named tests** in `backend/app/tests/test_stage2_state_policy_tui.py`:
  - `test_policy_routing_mode_overrides_legacy_audit_state`
  - `test_policy_routing_mode_is_effective_after_restart`
  - `test_policy_show_reports_effective_routing_mode`
  - `test_free_only_remains_enforced_with_policy_and_audit_state`
  - `test_policy_cannot_disable_immutable_shell_approval`
  - `test_policy_cannot_disable_immutable_protected_action_approval`
  - `test_policy_show_matches_effective_runtime_approval_policy`
  - `test_confirm_does_not_bypass_immutable_stage0_approval_gate`
- **Wheel rebuilt & reinstalled:** `agentos-0.1.0-py3-none-any.whl` rebuilt offline and verified from `/tmp`.

---

## 3A. Stage 2R1 Remediation (Codex Turn 9 `CHANGES_REQUIRED`)

- **Runtime policy enforcement (`backend/app/tui/shell.py`):** `AgentOSTerminal.__init__` now loads `PolicyService().load_with_status()` once at startup (optional `policy_service` injection for tests), surfaces any warning reason code in console output and `render_banner()`, passes `permission_mode=PermissionMode(self.policy.permission_mode)` to `ChiefOrchestrator(...)` (removing hard-coded `PermissionMode.ASK`), and falls back to `RoutingMode(self.policy.routing_mode.lower())` in `_load_routing_mode()` when no DB `routing_mode_changed` audit override exists (fixing the uppercase/lowercase enum mismatch caught by our own Stage 2R1 test!).
- **`PLAN` mode support (`backend/app/security/policy_config.py`, `backend/app/cli.py`):** Added `"PLAN"` to `PermissionModeLiteral` and `_PERMISSION_RANK = {"READ_ONLY": 0, "PLAN": 1, "ASK": 2, "AUTO_EDIT": 3}` so `READ_ONLY -> PLAN`, `PLAN -> ASK`, `PLAN -> AUTO_EDIT`, and `ASK -> AUTO_EDIT` are all treated as authority-widening and require confirmation. Updated `policy set --permission-mode` CLI help text.
- **Added all 8 Turn 9 named runtime integration tests** in `backend/app/tests/test_stage2_state_policy_tui.py`:
  - `test_tui_loads_persisted_permission_mode_at_startup`
  - `test_policy_read_only_denies_real_mutation`
  - `test_policy_plan_denies_mutation_but_allows_planning`
  - `test_policy_ask_requires_human_confirmation`
  - `test_policy_auto_edit_still_requires_owned_scope`
  - `test_policy_runtime_uses_secure_defaults_when_config_invalid`
  - `test_policy_paid_api_invariant_cannot_be_disabled`
  - `test_policy_set_plan_round_trips_and_requires_confirmation_when_widening`
- **Wheel rebuilt & reinstalled:** `agentos-0.1.0-py3-none-any.whl` rebuilt offline and verified from `/tmp` including `agentos policy set --permission-mode PLAN --confirm`.

---

## 4. Honest Residual Limitations
- `prompt_toolkit` is not installed inside `backend/.venv`, so interactive sessions in that venv use the stdlib `tty_fallback` driver unless `prompt_toolkit` is installed in the runtime environment.
- Custom workflow templates under `workforce/workflows.py` still check `<project_root>/.agentos/workflows/` for user-supplied legacy workflows (read-only).
- Subprocess env sanitization is not an OS sandbox; Alembic migrations remain source-checkout only; cross-platform `HostRuntime` stays deferred to Stage 7.
