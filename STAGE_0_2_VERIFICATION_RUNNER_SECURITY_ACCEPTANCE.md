# AgentOS — Phase 7, Stage 0.2 Acceptance Report
## VerificationRunner: Fail-Closed, Explicitly Approved Command Execution (`B-01` / `G1-01`)

**Status:** **Implemented and verified — awaiting independent external review (NOT self-certified as accepted).**

---

## 1. Finding Addressed

- **Consolidated audit finding:** `B-01`
- **Release gate:** `G1-01`
- **Risk closed:** Untrusted repository verification configuration (`.agentos.json` / `pyproject.toml`) or explicit command specifications could cause arbitrary commands to execute with the current macOS user's OS privileges and inherited parent environment without explicit, bound human approval.
- **Scope:** Stage 0.2 only (`VerificationRunner`, dedicated `VerificationCommandApproval` lifecycle, additive Alembic migration, minimal CLI approval surface, proposal blocker guard, and tests). No Stage 0.3 work and no broader runtime integration into other subsystems.

---

## 2. Root Cause in Original Implementation

Prior to Stage 0.2, `VerificationRunner`:

1. Discovered and executed repository-supplied verification commands without requiring any human approval tied to the exact command, repository root, configuration version, executable path, working directory, or scope.
2. Did not enforce a dedicated, expiring, revocable, human-only approval model distinct from generic file-mutation, merge, or agent permission `Approval` records.
3. Did not enforce strict shell-free argv parsing, canonical executable resolution via a sanitized `PATH`, or non-symlink in-repo working directory containment.
4. Did not execute children with `SubprocessEnvSanitizer(EnvProfile.VERIFICATION)`, fail-closed pre-persistence `SecretRedactor` redaction, or streaming combined stdout/stderr byte capping with process-group termination.
5. Could conflate skipped/unexecuted verification with passed status when callers did not separate `run_verification=False` from `all_passed`.

---

## 3. Exact Files Changed and Why

| File | Action | Purpose |
|---|---|---|
| [models.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/database/models.py#L676-L730) | Modified (+57 lines) | Added `VerificationApprovalStatus` enum and dedicated `VerificationCommandApproval` SQLAlchemy model (`verification_command_approvals` table) with indexes on `(command_binding_digest, status)` and `(canonical_repo_root, status)`. |
| [b8c6d3e5f709_add_verification_command_approvals.py](file:///Users/rishabhkapur/Desktop/agentos/backend/alembic/versions/b8c6d3e5f709_add_verification_command_approvals.py) | Created | Pure-DDL, offline-safe additive Alembic migration (`revision = "b8c6d3e5f709"`, `down_revision = "a7b5c2d4e608"`). **Not applied to live `backend/agentos.db`.** |
| [verification_approval.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification_approval.py) | Created (604 lines) | Dedicated verification-command approval lifecycle, cryptographic binding digest, redacted command preview, `NATIVE_PRIVILEGE_WARNING`, stable reason codes, human-only grant enforcement, TTL expiration, revocation, audit logging, and TTY confirmation prompt. |
| [verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification.py) | Modified (+992/-129) | Refactored `VerificationRunner` into a fail-closed, 10-step approved execution pipeline using `SubprocessEnvSanitizer` (`EnvProfile.VERIFICATION`), `SecretRedactor`, shell-free `asyncio.create_subprocess_exec`, bounded streaming output capture, process-group termination, and truthful statuses. |
| [proposals.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/proposals.py#L338-L422) | Modified (+4/-3) | Guarded blocker checks with `run_verification and not verification["all_passed"]` so `VerificationRunner` always reports `all_passed=False` for `skip_execution=True` while callers explicitly passing `run_verification=False` do not falsely block merge/ownership flows. |
| [\_\_init\_\_.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/__init__.py) | Modified (+12 lines) | Exported `NATIVE_PRIVILEGE_WARNING`, `VerificationApprovalError`, `VerificationApprovalService`, `VerificationCommandBinding`, and `prompt_verification_approval`. |
| [cli.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/cli.py#L1814-L1907) | Modified (+100 lines for Stage 0.2; total diff includes pre-existing Stage/Phase 4 `tools_app` & `--project` changes) | Added `verification-approvals` CLI subcommands (`list`, `approve`, `revoke`) backed by `VerificationApprovalService` and `prompt_verification_approval`. |
| [test_stage0_2_verification_runner_security.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_2_verification_runner_security.py) | Created (48 tests) | Added 47 Stage 0.2 behavioral/security regression tests plus 1 disposable-DB Alembic upgrade/downgrade test for `b8c6d3e5f709`. |
| [test_alembic_database_url.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_alembic_database_url.py#L12) | Modified (+1/-1) | Updated `EXPECTED_HEAD` from `"a7b5c2d4e608"` to `"b8c6d3e5f709"`. |
| [test_milestone5_integration.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_milestone5_integration.py) | Modified | Explicitly approved verification commands prior to execution in existing integration test. |
| [test_milestone9_verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_milestone9_verification.py) | Modified | Explicitly approved verification commands prior to execution in existing verification tests. |
| [test_final_e2e_acceptance.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_final_e2e_acceptance.py) | Modified | Explicitly approved verification commands prior to execution in E2E acceptance test. |
| [test_v3_final_e2e.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_v3_final_e2e.py) | Modified | Explicitly approved verification commands prior to execution in V3 E2E test. |

---

## 4. Exact Functions and Classes Modified or Added

### `backend/app/database/models.py`
- `VerificationApprovalStatus` (`PENDING`, `APPROVED`, `DENIED`, `REVOKED`, `EXPIRED`)
- `VerificationCommandApproval` (`__tablename__ = "verification_command_approvals"`)

### `backend/app/workspaces/verification_approval.py`
- Constants: `APPROVAL_KIND = "verification_command_execution"`, `DEFAULT_APPROVAL_TTL_SECONDS = 900`, `MAX_APPROVAL_TTL_SECONDS = 900`, `NATIVE_PRIVILEGE_WARNING`, `_NON_HUMAN_ACTORS`, and stable reason codes (`REASON_APPROVAL_REQUIRED`, `REASON_APPROVAL_EXPIRED`, `REASON_APPROVAL_REVOKED`, `REASON_APPROVAL_DENIED`, `REASON_APPROVAL_BINDING_MISMATCH`, `REASON_CONFIG_DIGEST_MISMATCH`, `REASON_EXECUTABLE_IDENTITY_MISMATCH`, `REASON_VERIFICATION_CWD_DENIED`, `REASON_VERIFICATION_SCOPE_DENIED`, `REASON_SHELL_EXECUTION_FORBIDDEN`, `REASON_INVALID_COMMAND_CONFIG`, `REASON_REDACTION_FAILED`, `REASON_OUTPUT_LIMIT_EXCEEDED`, `REASON_TIMED_OUT`).
- `VerificationApprovalError`
- `_as_utc(dt)`
- `compute_command_binding_digest(...)`
- `build_redacted_preview(argv, redactor)`
- `VerificationCommandBinding` (`create(...)`)
- `_classify_binding_mismatch(candidate, binding)`
- `VerificationApprovalService` (`_audit`, `request_approval`, `grant_approval`, `deny_approval`, `revoke_approval`, `expire_stale`, `validate_for_execution`, `record_execution_audit`)
- `prompt_verification_approval(approval, *, is_tty=None, input_fn=None, output_fn=None)`

### `backend/app/workspaces/verification.py`
- Constants: `VALID_CHECK_TYPES`, `DEFAULT_TIMEOUT_SECONDS = 60`, `MAX_TIMEOUT_SECONDS = 120`, `MAX_COMBINED_OUTPUT_BYTES = 1_048_576`, `_STREAM_CHUNK_BYTES = 4096`.
- `VerificationCommand` (`extra="forbid"`, `shell: bool = False`, `timeout_seconds` bounded `1..120`)
- `_is_within(path, root)`
- `_validate_real_directory(path)`
- `_check_subpath_no_symlinks(canonical_root, rel_path)` (reuses `_PathWalkStatus` from `app.security.file_policy`)
- `_resolve_working_dir(canonical_root, requested_cwd)` (reuses `_contains_parent_traversal_component` from `app.security.file_policy`)
- `_parse_argv(spec)`
- `_resolve_executable(executable_token, trusted_path)`
- `_safe_redact(redactor, text)`
- `_compute_config_digest(sources)`
- `_parse_config_entry(key, raw_val, default_timeout)`
- `_terminate_process_group(proc)`
- `_execute_bounded_exec(executable_path, args, *, cwd, env, timeout_seconds, max_output_bytes)`
- `_run_coro_sync(coro)`
- `VerificationRunner` (`__init__`, `discover_commands_with_digest`, `discover_commands`, `_record_non_executed`, `_run_command`, `run_for_proposal`)

### `backend/app/cli.py`
- `verification_approvals_app` (`verification_approvals_list`, `verification_approvals_approve`, `verification_approvals_revoke`)

### `backend/app/workspaces/proposals.py`
- `IntegrationProposalService.create_proposal()` and `refresh_proposal()` (lines 341–349 and 418): blocker condition gated on `run_verification and not verification["all_passed"]`.

### `backend/app/workspaces/__init__.py`
- Re-exports listed in Section 3.

---

## 5. Approval Lifecycle & Binding Fields

### Distinctness from generic `Approval`
Verification-command approvals live in their own table (`verification_command_approvals`) and SQLAlchemy model (`VerificationCommandApproval`) with `approval_kind = "verification_command_execution"`. Generic `Approval` records for file mutations, Git merges, or agent permissions cannot authorize verification-command execution.

### Binding fields and digest
`compute_command_binding_digest()` produces a deterministic SHA-256 over canonical JSON (`sort_keys=True`, `separators=(",", ":")`, `ensure_ascii=True`) containing:

1. `approval_kind` (`"verification_command_execution"`)
2. `canonical_repo_root`
3. `config_sha256` (SHA-256 over exact raw bytes and byte lengths of contributing config files `.agentos.json` / `pyproject.toml`, or canonical JSON of explicit command specs when passed directly)
4. `executable_path` (canonical resolved regular executable file path)
5. `argv` (exact ordered argument list)
6. `canonical_working_dir` (real non-symlink directory contained within `canonical_repo_root`)
7. `scopes` (sorted unique explicit verification scopes, defaulting to `[check_type]`)

Raw `argv` is **never** persisted. Only `command_binding_digest` and `argv_redacted_preview` (built via `SecretRedactor.redact_text()` per argument and `shlex.join()`) are stored in the database and `AuditLog`.

### Lifecycle and TTL
- States: `PENDING` → `APPROVED` | `DENIED` | `EXPIRED`; `PENDING`/`APPROVED` → `REVOKED` | `EXPIRED`.
- Hard TTL cap: `DEFAULT_APPROVAL_TTL_SECONDS = 900` (15 minutes), `MAX_APPROVAL_TTL_SECONDS = 900`. Callers and untrusted config cannot extend past 900s (`effective_ttl = max(1, min(int(ttl_seconds), MAX_APPROVAL_TTL_SECONDS))`).
- Human-only grant: `grant_approval()` rejects empty strings and `_NON_HUMAN_ACTORS` (`system`, `agent`, `worker`, `inference_worker`, `coding_agent`, `auto`, `bot`) and requires `actor_type in {"human", "human_cli", "human_tui", "user"}`.
- Audit trail: Every `request_approval`, `grant_approval`, `deny_approval`, `revoke_approval`, `expire_stale`, lazy expiry, and `record_execution_audit` emits an `AuditLog` row with `resource_type="verification_command_approval"` and `SecretRedactor.redact_mapping()`-redacted metadata.
- Mandatory native privilege warning (`NATIVE_PRIVILEGE_WARNING`):
  > `"This command will run with your current macOS user privileges. AgentOS does not sandbox this native process."`
  Displayed verbatim by `prompt_verification_approval()` during interactive TTY confirmation (`[y/N]`, default `False`; non-TTY never prompts and returns `False`).

---

## 6. Exact 10-Step Execution Pipeline

Inside `VerificationRunner._run_command()`:

1. **Canonical repo root & working directory validation:** Validate `repo_root` with `_validate_real_directory()` (reject symlinks/non-directories) and validate `working_dir` with `_resolve_working_dir()` (reject empty/NUL, parent traversal `..`, absolute paths outside root, symlinked components, non-directories). Deny with `BLOCKED` / `VERIFICATION_CWD_DENIED`.
2. **Strict argv normalization:** `_parse_argv()` rejects `shell=True` (`SHELL_EXECUTION_FORBIDDEN`), mutually exclusive or empty/NUL `command`/`argv`, and malformed shell-split syntax (`INVALID_COMMAND_CONFIG`). Untrusted dict configs with `"env"` or invalid `timeout_seconds` are rejected in `_parse_config_entry()`.
3. **Redacted preview & sanitized env preparation:** Build `argv_redacted_preview` via `build_redacted_preview()` (fail closed with `BLOCKED` / `REDACTION_FAILED` if redaction raises). Compute `sanitized_env = self.env_sanitizer.sanitize(EnvProfile.VERIFICATION)` and extract `trusted_path = sanitized_env.get("PATH", "")`.
4. **Canonical executable identity resolution:** `_resolve_executable(argv[0], trusted_path)` resolves bare names strictly via the sanitized `PATH` (never ambient `os.environ["PATH"]`), follows symlinks via `Path.resolve(strict=True)`, and requires `stat.S_ISREG` + `os.X_OK`.
5. **Immutable binding construction & scope check:** Verify `required_scopes` (if provided) is a subset of `effective_scopes` (`VERIFICATION_SCOPE_DENIED`), then construct frozen `VerificationCommandBinding` (fail closed with `BLOCKED` / `REDACTION_FAILED` on redaction error).
6. **Immediate pre-spawn approval revalidation:** Call `self.approval_service.validate_for_execution(binding, approval_id=approval_id, now=now)`. If unapproved with `APPROVAL_REQUIRED`, create/reuse a `PENDING` request and only grant if `interactive_tty and human_actor and prompt_verification_approval(pending)` returns `True` — followed by a **second** `validate_for_execution()` call immediately before spawn. Any missing/expired/revoked/denied/mismatched approval returns `SKIPPED` without spawning.
7. **Shell-free argv execution:** `_execute_bounded_exec()` launches `asyncio.create_subprocess_exec(executable_path, *argv[1:], cwd=str(canonical_cwd), env=sanitized_env, stdout=PIPE, stderr=PIPE, start_new_session=True)`.
8. **Bounded streaming capture & timeout enforcement:** Timeout is clamped to `1..MAX_TIMEOUT_SECONDS` (120s). Output is read in 4 KiB chunks (`_STREAM_CHUNK_BYTES = 4096`) with a shared `max_output_bytes` cap (default/hard max `1_048_576` bytes = 1 MiB across stdout + stderr combined). Breaching the cap or timeout calls `_terminate_process_group()` (`SIGTERM`, 0.5s wait, `SIGKILL`, 0.5s wait).
9. **Fail-closed pre-persistence redaction:** `_safe_redact()` redacts both `raw_stdout` and `raw_stderr`. If either raises, raw output is discarded (`safe_stdout = ""`, `safe_stderr = "REDACTION_FAILED"`, `status = "BLOCKED"`, `exit_code = None`, `exec_reason = "REDACTION_FAILED"`).
10. **Persistence, audit, and truthful aggregation:** Persist `IntegrationCheck` with redacted command preview, exit code, status (`PASSED`, `FAILED`, `SKIPPED`, `TIMED_OUT`, `OUTPUT_LIMIT_EXCEEDED`, `BLOCKED`), duration, and redacted output; call `record_execution_audit()`. `run_for_proposal()` computes `all_passed = bool(executed) and all(row.status == "PASSED" for row, _, _ in executed)`.

---

## 7. Why No Process Can Spawn Before Approval Validation

- The **only** process-spawn call in `backend/app/workspaces/verification.py` is `asyncio.create_subprocess_exec(...)` inside `_execute_bounded_exec()` (line 337).
- `_execute_bounded_exec()` is invoked in only one place: `_run_command()` line 782.
- Every early validation path (invalid repo root, invalid/symlink cwd, `shell=True`, invalid config, redaction failure, unresolved executable, scope mismatch) returns via `_record_non_executed()` before line 731.
- Line 732 executes `self.approval_service.validate_for_execution(...)`, and line 767 guarantees `if approval is None: return ...` before execution can reach line 782.
- Even after an interactive TTY grant (line 744), line 751 revalidates the binding and expiration immediately before reaching line 782.
- `discover_commands()` and `discover_commands_with_digest()` only read `.agentos.json` / `pyproject.toml` bytes and never spawn subprocesses.
- `skip_execution=True` returns immediately at line 844 with `all_passed=False` and `reason_codes=["APPROVAL_REQUIRED"]`.

---

## 8. Shell-Free Execution Explanation

- `VerificationCommand.shell` defaults to `False`; setting `shell=True` (either on `VerificationCommand` or inside config dicts) fails closed with `SHELL_EXECUTION_FORBIDDEN`.
- String commands are tokenized strictly via `shlex.split(spec.command, posix=True)` into an ordered argv list.
- Process launch uses `asyncio.create_subprocess_exec(executable_path, *argv[1:], ...)` with `executable_path` resolved to a canonical regular executable file; `/bin/sh` and `subprocess(..., shell=True)` are never used.
- Shell metacharacters (such as `;`, `&&`, `|`, `$(...)`, backticks) are passed verbatim as literal argv elements to the target executable and cannot trigger shell command chaining or substitution.

---

## 9. Environment-Sanitization & Redaction Evidence

- `VerificationRunner` calls `SubprocessEnvSanitizer().sanitize(EnvProfile.VERIFICATION)` without changing the Stage 0.1 `sanitize(profile, *, extra_env=None)` public API.
- Tests verify (with real child processes and fake secrets) that:
  - `EnvProfile.VERIFICATION` is explicitly used (`test_verification_environment_uses_verification_sanitizer_profile`).
  - Provider credentials are excluded (`test_verification_environment_excludes_provider_credentials`).
  - Unapproved parent environment variables are excluded (`test_verification_environment_does_not_inherit_unapproved_parent_variables`).
  - `PYTHONDONTWRITEBYTECODE=1` is forced (`test_verification_environment_forces_dont_write_bytecode`).
  - Untrusted repository configs containing `"env"` overrides or attempting `PATH` override are rejected (`test_untrusted_config_cannot_override_path_or_protected_environment`).
- `SecretRedactor` redacts secrets in `argv_redacted_preview`, `stdout`, `stderr`, `AuditLog.metadata_json`, and denial/revocation reasons before persistence:
  - `test_stdout_secret_is_redacted_before_persistence`
  - `test_stderr_secret_is_redacted_before_persistence`
  - `test_command_preview_redacts_secret_like_arguments`
  - `test_redaction_failure_does_not_persist_raw_output`

---

## 10. Timeout & Output-Bound Evidence

- Default timeout: `DEFAULT_TIMEOUT_SECONDS = 60`; hard maximum: `MAX_TIMEOUT_SECONDS = 120` (untrusted repository config values above 120 are clamped; `VerificationCommand` enforces `ge=1, le=120`).
- Combined streaming output limit: `MAX_COMBINED_OUTPUT_BYTES = 1_048_576` (1 MiB across stdout + stderr combined, read in `_STREAM_CHUNK_BYTES = 4096` chunks).
- Process-group isolation & termination: child spawns with `start_new_session=True`; `_terminate_process_group()` sends `SIGTERM` to the process group, waits 0.5s, then sends `SIGKILL` if still alive and waits 0.5s.
- Verified with real local Python child processes:
  - `test_verification_timeout_is_enforced`
  - `test_verification_timeout_cannot_exceed_hard_maximum`
  - `test_verification_output_limit_is_enforced`
  - `test_output_limit_terminates_child_process`
  - `test_timeout_terminates_child_process`

---

## 11. Exact Regression Test Names & Results

All 48 tests in [test_stage0_2_verification_runner_security.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_2_verification_runner_security.py) **PASSED**:

1. `test_verification_command_without_approval_is_skipped`
2. `test_verification_command_without_approval_never_spawns_process`
3. `test_verification_approval_requires_explicit_human_grant`
4. `test_verification_approval_is_distinct_from_mutation_approval`
5. `test_verification_approval_is_distinct_from_merge_approval`
6. `test_verification_approval_expires_after_configured_ttl`
7. `test_verification_approval_revocation_blocks_execution`
8. `test_verification_approval_is_audited`
9. `test_each_execution_is_audited_against_its_approval`
10. `test_verification_approval_binds_canonical_repository_root`
11. `test_verification_approval_rejects_different_repository_root`
12. `test_verification_approval_binds_configuration_sha256`
13. `test_configuration_change_invalidates_verification_approval`
14. `test_verification_approval_binds_exact_executable`
15. `test_executable_change_invalidates_verification_approval`
16. `test_verification_approval_binds_ordered_argv`
17. `test_argv_change_invalidates_verification_approval`
18. `test_verification_approval_binds_canonical_working_directory`
19. `test_working_directory_change_invalidates_verification_approval`
20. `test_verification_approval_binds_explicit_scope`
21. `test_scope_mismatch_blocks_execution`
22. `test_verification_runner_never_uses_shell_execution`
23. `test_shell_metacharacters_are_passed_as_literal_arguments`
24. `test_unapproved_command_cannot_create_sentinel_file`
25. `test_invalid_command_configuration_does_not_spawn_process`
26. `test_symlinked_or_out_of_repository_working_directory_is_denied`
27. `test_non_tty_without_existing_approval_is_skipped`
28. `test_tty_confirmation_defaults_to_no`
29. `test_verification_environment_uses_verification_sanitizer_profile`
30. `test_verification_environment_excludes_provider_credentials`
31. `test_verification_environment_does_not_inherit_unapproved_parent_variables`
32. `test_verification_environment_forces_dont_write_bytecode`
33. `test_untrusted_config_cannot_override_path_or_protected_environment`
34. `test_stdout_secret_is_redacted_before_persistence`
35. `test_stderr_secret_is_redacted_before_persistence`
36. `test_command_preview_redacts_secret_like_arguments`
37. `test_redaction_failure_does_not_persist_raw_output`
38. `test_verification_timeout_is_enforced`
39. `test_verification_timeout_cannot_exceed_hard_maximum`
40. `test_verification_output_limit_is_enforced`
41. `test_output_limit_terminates_child_process`
42. `test_timeout_terminates_child_process`
43. `test_skipped_verification_keeps_all_passed_false`
44. `test_blocked_verification_keeps_all_passed_false`
45. `test_empty_or_unexecuted_verification_cannot_report_all_passed`
46. `test_nonzero_exit_is_failed_not_skipped`
47. `test_success_is_reported_only_after_actual_zero_exit`
48. `test_alembic_b8c6d3e5f709_upgrade_downgrade_disposable_db` *(additive disposable-DB migration test)*

---

## 12. Exact Test Commands, Exit Codes, and Counts

All commands executed from `/Users/rishabhkapur/Desktop/agentos/backend`:

| Command | Exit Code | Output / Counts |
|---|---|---|
| `.venv/bin/ruff check app/workspaces/ app/database/models.py app/cli.py alembic/versions/b8c6d3e5f709_add_verification_command_approvals.py app/tests/` | `0` | `All checks passed!` |
| `.venv/bin/pytest -q -ra app/tests/test_alembic_database_url.py` | `0` | `3 passed in 3.29s` |
| `AGENTOS_DATABASE_URL="sqlite:///:memory:" .venv/bin/python -m alembic upgrade a7b5c2d4e608:b8c6d3e5f709 --sql` | `0` | Clean pure DDL (`CREATE TABLE verification_command_approvals`, 2 `CREATE INDEX`, `UPDATE alembic_version SET version_num='b8c6d3e5f709'`). |
| `.venv/bin/pytest -ra` | `0` | `306 passed, 2 skipped in 25.40s` (includes all 48 tests in `test_stage0_2_verification_runner_security.py` and all 131 tests in `test_stage0_security_primitives.py`). |

### Skipped tests (expected opt-in real-provider tests)
- `app/tests/test_milestone4_real_provider.py:27` — `Set AGENTOS_REAL_M4_TEST=1 to run disposable real-provider DAG tests`
- `app/tests/test_milestone6_inference.py:655` — `Set AGENTOS_REAL_M6_OLLAMA_TEST=1 to run a real local Ollama gemma3:1b smoke test`

### Prior targeted runs (before updating `EXPECTED_HEAD` in `test_alembic_database_url.py`)
- `.venv/bin/pytest -q -ra app/tests/test_stage0_2_verification_runner_security.py` → `48 passed in 5.48s` (exit `0`)
- `.venv/bin/pytest -ra app/tests/test_milestone9_verification.py app/tests/test_milestone5_integration.py app/tests/test_approval_service.py` → `11 passed in 6.02s` (exit `0`)
- `.venv/bin/pytest -ra app/tests/test_stage0_security_primitives.py app/tests/test_phase2_onboarding_credentials.py app/tests/test_phase3_tool_fabric.py` → `149 passed in 1.25s` (exit `0`)

---

## 13. Known Limitations

1. **No OS-level sandboxing:** Approved verification commands still execute with the current macOS user's OS privileges. Approval + sanitized environment is **not** a sandbox. This is stated explicitly in `NATIVE_PRIVILEGE_WARNING` and module docstrings.
2. **TOCTOU window:** Between `validate_for_execution()` / `_resolve_executable()` / `_resolve_working_dir()` and the OS `execve()` inside `asyncio.create_subprocess_exec`, local filesystem modification by the same OS user remains theoretically possible.
3. **Live database not migrated:** `backend/agentos.db` remains at Alembic revision `a7b5c2d4e608` (31 tables). Applying `b8c6d3e5f709` to the live database requires a separate backup and explicit migration step outside Stage 0.2.
4. **CLI `--yes` warning display:** `agentos verification-approvals approve --yes` bypasses `prompt_verification_approval()` and therefore does not print `NATIVE_PRIVILEGE_WARNING` before granting; interactive mode without `--yes` prints it verbatim and defaults to No.
5. **Sequential drain + wait timeout:** In `_execute_bounded_exec()`, `asyncio.wait_for(..., timeout=timeout_seconds)` wraps stream draining and then wraps `proc.wait()` separately, so a child that closes stdout/stderr right before timeout and then hangs without exiting could take up to roughly `2 * timeout_seconds` before process-group termination (plus up to 1.0s for `SIGTERM`/`SIGKILL` grace waits).
6. **Production readiness:** Stage 0.2 closes `B-01` / `G1-01` for `VerificationRunner` only. AgentOS is **not** production-ready and Stage 0.2 is **not** self-certified as accepted.

---

## 14. Before / After Git State Evidence

| Field | Before Stage 0.2 | After Stage 0.2 |
|---|---|---|
| Branch | `main` | `main` |
| `HEAD` | `39acf93f35f25e9ccad4f5f6379704a0fe559c34` | `39acf93f35f25e9ccad4f5f6379704a0fe559c34` |
| Rescue branch `rescue/phase45-accidental-commit` | `e157fd06c1a41d65db34badbbb3c516ebbe4164d` | `e157fd06c1a41d65db34badbbb3c516ebbe4164d` |

Complete post-test `git status --short`:

```text
 M .agentos/implementation_state.json
 M backend/app/cli.py
 M backend/app/credentials/security.py
 M backend/app/database/models.py
 M backend/app/tests/test_alembic_database_url.py
 M backend/app/tests/test_final_e2e_acceptance.py
 M backend/app/tests/test_milestone10_tui.py
 M backend/app/tests/test_milestone5_integration.py
 M backend/app/tests/test_milestone9_verification.py
 M backend/app/tests/test_phase2_onboarding_credentials.py
 M backend/app/tests/test_v3_final_e2e.py
 M backend/app/tui/shell.py
 M backend/app/workspaces/__init__.py
 M backend/app/workspaces/proposals.py
 M backend/app/workspaces/verification.py
 M docs/implementation/roadmap.md
?? AGENTOS_NATIVE_WORKSPACE_ACCEPTANCE.md
?? AI_ML_AGENT_ARCHITECTURE_AUDIT.md
?? Desktop/
?? PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md
?? PLATFORM_PACKAGING_AUDIT.md
?? PRODUCTION_ARCHITECTURE.md
?? PRODUCTION_GAP_REGISTER.md
?? PRODUCTION_IMPLEMENTATION_ROADMAP.md
?? PRODUCTION_READINESS_AUDIT.md
?? PRODUCTION_RELEASE_GATES.md
?? PRODUCT_TERMINAL_UX_AUDIT.md
?? QA_RELIABILITY_AUDIT.md
?? SECURITY_PRIVACY_AUDIT.md
?? STAGE_0_1R2_SECURITY_BOUNDARY_ACCEPTANCE.md
?? STAGE_0_1R3_PATH_TRAVERSAL_ACCEPTANCE.md
?? STAGE_0_1R_REMEDIATION_ACCEPTANCE.md
?? STAGE_0_1_SECURITY_PRIMITIVES_ACCEPTANCE.md
?? backend/alembic/versions/b8c6d3e5f709_add_verification_command_approvals.py
?? backend/app/security/
?? backend/app/tests/test_phase4_native_workspace_cli.py
?? backend/app/tests/test_phase4_workflows_orchestrator.py
?? backend/app/tests/test_phase4_workforce_parallel.py
?? backend/app/tests/test_stage0_2_verification_runner_security.py
?? backend/app/tests/test_stage0_security_primitives.py
?? backend/app/workforce/
?? backend/app/workspaces/verification_approval.py
?? docs/cli/
?? docs/workforce/
```

*(Note: `STAGE_0_2_VERIFICATION_RUNNER_SECURITY_ACCEPTANCE.md` itself is added as a new untracked report file after the snapshot above.)*

No commits, pushes, merges, resets, rebases, stashes, cleans, or branch deletions were performed.

---

## 15. Before / After Live Database Read-Only Evidence

Inspected `backend/agentos.db` strictly in read-only mode (`sqlite3.connect("file:backend/agentos.db?mode=ro", uri=True)`):

| Check | Before Stage 0.2 | After Stage 0.2 |
|---|---|---|
| SHA-256 | `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` | `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` |
| Table count | `31` | `31` |
| `alembic_version` | `a7b5c2d4e608` | `a7b5c2d4e608` |
| `PRAGMA integrity_check` | `ok` | `ok` |

---

## 16. Runtime Consumers NOT Yet Integrated (Out of Scope for Stage 0.2)

Stage 0.1 security primitives and Stage 0.2 approvals were **not** integrated into:

- MCP server / MCP tool handlers (`backend/app/mcp/`)
- ACP coding-agent adapters / transports (`Antigravity`, `Copilot`, `Codex`)
- Inference providers / onboarding flows
- Markdown project memory (`MarkdownMemoryStore`)
- LadybugDB project graph & outbox sync
- Session context assembly / `SessionBootstrapEngine` / `SeniorContextPackager`
- File ownership (`FileOwnershipManager`) and general workspace staging / Git commits
- General application logging pipelines
- `agentos` TUI / shell command execution outside `VerificationRunner`

---

**Stop Condition:** Stage 0.2 implementation and verification are complete. Stopping here for independent external review. **Do not begin Stage 0.3 until Stage 0.2 is externally reviewed and accepted.**
