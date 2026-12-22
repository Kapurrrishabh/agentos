# AgentOS — Phase 7, Stage 0.1R2 Acceptance Report: Prescribed Security Boundary Remediation

**Increment:** Stage 0.1R2 — Prescribed Security Boundary Remediation (`R7`–`R12`)  
**Status:** **Implemented and verified — awaiting independent external review (NOT self-certified as accepted)**  
**Runtime Integration:** **None performed.** All security primitives remain unintegrated into runtime consumers. Stage 0.2 has **not** started.

---

## 1. R7–R12 Disposition Table

| ID | Requirement | Disposition | Primary Changes |
|---|---|---|---|
| **R7** | `STAGE` authorizes individual regular files only | **Implemented & tested** | Added shared private `_has_symlink_component_from_root()`, root `lstat()` symlink validation, and `os.lstat()` + `stat.S_ISREG()` enforcement in `SafeFilePolicy.evaluate()` before sensitive/artifact/scope checks. Denies directories (`DIRECTORY_STAGE_DENIED`), symlinks/broken symlinks/symlinked parents (`SYMLINK_STAGE_DENIED`), missing targets (`STAGE_TARGET_MISSING`), and non-regular special files (`STAGE_NON_REGULAR_TARGET`). Deleted-file staging explicitly documented as unsupported by this primitive. |
| **R8** | `LIST` authorizes actual real directories only | **Implemented & tested** | Uses shared `_has_symlink_component_from_root()`, root `lstat()` validation, and `os.lstat()` + `stat.S_ISDIR()` enforcement in `SafeFilePolicy.evaluate()` before sensitive/artifact/scope checks. Denies regular/special files (`LIST_TARGET_NOT_DIRECTORY`), missing targets (`LIST_TARGET_MISSING`), and symlinks/symlinked parents/symlinked roots (`SYMLINK_LIST_DENIED`). Preserves root-`LIST` policy and updates `filter_list_entries()` so child-entry display filtering permits non-symlink child files and directories without granting `READ`/`WRITE`/`STAGE`. |
| **R9** | Remove all caller-controlled protected env bypasses | **Implemented & tested** | Narrowed `SubprocessEnvSanitizer.sanitize(profile, *, extra_env=None)` — removed `source_env`, `trusted_overrides`, and `allow_protected_overrides` entirely. Added private `_read_parent_environment()` seam for monkeypatched unit tests. Protected keys remain unconditionally non-overridable (`ProtectedEnvVariableError`). Retained null-free `str` validation on copied parent and `extra_env` values and all 5 provider profiles. |
| **R10** | Recursively redact mapping keys without losing entries | **Implemented & tested** | Added `RedactionKeyCollisionError` (exported from `app.security`) and private `_redact_mapping_key()`. Redacts `str`, `bytes` (UTF-8 replace → `str`), `tuple` (recursive; textualized if element becomes unhashable), dataclasses/`BaseModel`/`frozenset`, and unsupported object keys (`repr()` redacted; `REDACTED_MARKER` if `repr()` raises). Preserves `None`/`bool`/`int`/`float`. Raises `RedactionKeyCollisionError` without original keys on collision. |
| **R11** | Make `set` and `frozenset` redaction safe | **Implemented & tested** | Transformed `set` and `frozenset` into deterministically ordered `list` outputs after redacting every element first via private `_safe_redacted_sort_key()`. Preserves collision duplicates, never sorts by unredacted `repr()`, preserves `_MAX_RECURSION_DEPTH`, and documents intentional output-type change. |
| **R12** | Align `assert_no_secret_in_payload()` with short-secret contract | **Implemented & tested** | Removed `len(clean) >= 6` minimum in `backend/app/credentials/security.py`; ignores only non-strings, empty, and whitespace-only values. Wraps `repr(payload)` in `try/except Exception` raising generic `CredentialValidationError ... from None` (never leaking payload, secret, or chained exception). |

---

## 2. Exact Functions & Symbols Changed

- **`backend/app/security/file_policy.py`:**
  - Added `_has_symlink_component_from_root(canonical_root, raw_root, raw_target)`.
  - Modified `SafeFilePolicy.evaluate()` (root `lstat()` check, R7 `STAGE` target-type enforcement, R8 `LIST` target-type enforcement).
  - Modified `SafeFilePolicy.filter_list_entries()` (enforces non-symlink root, containment, symlink-component rejection, sensitive/artifact exclusion, and `allowed_read_patterns` for child visibility filtering without calling `evaluate(..., LIST)` on regular child files).
  - Updated module docstring with deleted-file staging and `LIST`-vs-`READ` contracts.
- **`backend/app/security/env_policy.py`:**
  - Added private `_read_parent_environment() -> Mapping[str, str]`.
  - Modified `SubprocessEnvSanitizer.sanitize(self, profile, *, extra_env=None) -> dict[str, str]` (removed `source_env`, `trusted_overrides`, `allow_protected_overrides`, and all protected-override branches).
- **`backend/app/security/redaction.py`:**
  - Added `RedactionKeyCollisionError(ValueError)`.
  - Added `_safe_redacted_sort_key(redacted_value)`.
  - Added `SecretRedactor._redact_mapping_key(self, key, *, _depth)`.
  - Modified `SecretRedactor.redact_value()` (`Mapping` collision-checked key redaction; `set | frozenset` → deterministically sorted `list`).
  - Updated module & method docstrings documenting mapping-key collision error and intentional `set`/`frozenset` → `list` output change.
- **`backend/app/security/__init__.py`:**
  - Exported `RedactionKeyCollisionError` in `__all__`.
- **`backend/app/credentials/security.py`:**
  - Modified `assert_no_secret_in_payload(payload, secrets)` (removed 6-char minimum; fail-closed `repr()` handling with `from None`).
- **`backend/app/tests/test_stage0_security_primitives.py`:**
  - Added all 43 R7–R11 tests, updated `TestSubprocessEnvSanitizer` to monkeypatch `_read_parent_environment`, removed obsolete `test_r5_trusted_overrides_require_explicit_gate_and_allowlist`, and updated 4 `TestSafeFilePolicy` baseline tests to materialize files on disk / test `LIST` on directories and `LIST_TARGET_NOT_DIRECTORY` on regular files.
- **`backend/app/tests/test_phase2_onboarding_credentials.py`:**
  - Added all 5 required R12 tests.

---

## 3. Exact Prescribed Algorithms Implemented

- **Symlink-component walk (`_has_symlink_component_from_root`):** Determines relative parts from `canonical_root` (or `raw_root` when absolute target matches lexically), walks each segment forward from `canonical_root` calling `os.lstat()` *before* handling `..` collapse, and returns `(True, offending_path)` on any `stat.S_ISLNK(st.st_mode)` or non-ENOENT/ENOTDIR `OSError`. Never follows symlinks.
- **R7 `STAGE` gate:** Checks `raw_root` via `lstat()`, rejects symlink components, rejects root (`DIRECTORY_STAGE_DENIED`), runs `os.lstat(lexical_path)`, denies missing (`STAGE_TARGET_MISSING`), symlink (`SYMLINK_STAGE_DENIED`), directory (`DIRECTORY_STAGE_DENIED`), and non-`S_ISREG` special files (`STAGE_NON_REGULAR_TARGET`), then runs sensitive → artifact → write-scope checks and returns `decision.resolved_path`.
- **R8 `LIST` gate:** Checks `raw_root` via `lstat()` and confirms `stat.S_ISDIR(os.lstat(canonical_root).st_mode)` before root-`LIST` policy; for non-root targets, rejects symlink components, runs `os.lstat(lexical_path)`, denies missing (`LIST_TARGET_MISSING`), symlink (`SYMLINK_LIST_DENIED`), and non-`S_ISDIR` targets (`LIST_TARGET_NOT_DIRECTORY`), then runs sensitive → artifact → read-scope checks.
- **R9 env sanitization:** Reads `os.environ` strictly via private `_read_parent_environment()`, copies only allowlisted profile keys validated with `_validate_env_value()`, applies profile defaults, rejects disallowed keys in `extra_env` (`DisallowedEnvVariableError`), unconditionally rejects `PROTECTED_EXECUTION_KEYS` in `extra_env` (`ProtectedEnvVariableError`), and validates every `extra_env` value.
- **R10 key redaction:** Recursively sanitizes keys by type (`None`/`bool`/`int`/`float` preserved; `str` → `redact_text`; `bytes` → UTF-8 decode replace → `redact_text`; `tuple` → recursive with `hash()` check, falling back to redacted `repr()` if unhashable; dataclass/`BaseModel`/`frozenset` → redact then redacted `repr()`; other objects → redacted `repr()` or `REDACTED_MARKER`). Rejects collisions via `if safe_key in redacted_map: raise RedactionKeyCollisionError(...)` with a generic message containing zero original keys.
- **R11 set/frozenset redaction:** Evaluates `[self.redact_value(item, _depth=_depth + 1) for item in value]` first, then returns `sorted(redacted_items, key=_safe_redacted_sort_key)` where `_safe_redacted_sort_key` uses `(type(val).__qualname__, safe_repr(val))` computed solely on already-redacted values.
- **R12 payload guard:** `try: serialized = repr(payload)` catching `Exception` → generic `CredentialValidationError ... from None`; loops secrets, skips non-`str` and empty/whitespace-only strings, checks `clean in serialized` for every non-empty secret (`len >= 1`), raises generic `CredentialValidationError` without the secret.

---

## 4. Before / After Behavior

| Issue | Before (Stage 0.1R) | After (Stage 0.1R2) |
|---|---|---|
| **R7** | `evaluate(repo, "src", STAGE, FilePolicyConfig(allowed_write_patterns=("src/**",)))` could return `ALLOWED_STAGE` even with nested `.env`, `id_rsa`, or `.agentos/`. Missing targets could also pass scope checks; inside symlinks followed target. | Directories → `DIRECTORY_STAGE_DENIED`; file/dir/broken symlinks & symlinked parents → `SYMLINK_STAGE_DENIED`; missing targets → `STAGE_TARGET_MISSING`; FIFOs/special files → `STAGE_NON_REGULAR_TARGET`. Only existing non-symlink regular files can earn `ALLOWED_STAGE`. |
| **R8** | `evaluate(repo, "src/main.py", LIST, cfg)` returned `ALLOWED_LIST` for a regular file; inside symlinks followed target; missing paths could return `ALLOWED_LIST`. | Regular files & FIFOs → `LIST_TARGET_NOT_DIRECTORY`; missing targets → `LIST_TARGET_MISSING`; symlink dir/file/parent/root → `SYMLINK_LIST_DENIED`. Only real directories earn `ALLOWED_LIST` / `ALLOWED_ROOT_LIST`. |
| **R9** | `sanitize(profile, source_env=..., trusted_overrides=..., allow_protected_overrides=True)` let any caller replace `os.environ` or override `PATH`/`HOME`. | Signature is strictly `sanitize(profile, *, extra_env=None)`. All bypass parameters and branches removed. Protected keys always raise `ProtectedEnvVariableError`. |
| **R10** | Non-string mapping keys (`bytes`, `tuple`, custom objects) passed through unredacted; colliding redacted string keys silently overwrote each other. | All mapping keys redacted recursively; collisions raise `RedactionKeyCollisionError` with no secret leaked in the message. |
| **R11** | `set`/`frozenset` comprehension raised `TypeError` on frozen dataclasses converted to dicts and silently collapsed distinct values hitting `[REDACTED]`. | Returns deterministically ordered `list` preserving all elements (including duplicate `[REDACTED]` markers) with zero `TypeError`. |
| **R12** | `assert_no_secret_in_payload()` silently ignored `<6`-char secrets and let `repr()` exceptions propagate raw. | Detects every non-empty, non-whitespace secret (`len >= 1`), ignores only non-strings/empty/whitespace-only, and fails closed with generic `CredentialValidationError` (`__cause__ is None`) if `repr()` raises. |

---

## 5. New Required Tests & Individual Results (48 / 48 Passed)

**R7 (`test_stage0_security_primitives.py` — 10/10 PASSED):**
- `test_r7_stage_directory_with_nested_env_denied`
- `test_r7_stage_directory_with_nested_private_key_denied`
- `test_r7_stage_directory_with_agentos_artifacts_denied`
- `test_r7_clean_directory_stage_denied`
- `test_r7_permitted_regular_file_stage_allowed`
- `test_r7_file_symlink_stage_denied`
- `test_r7_directory_symlink_stage_denied`
- `test_r7_symlinked_parent_stage_denied`
- `test_r7_missing_target_stage_denied`
- `test_r7_special_file_stage_denied` *(real `os.mkfifo` FIFO created in `tmp_path`)*

**R8 (`test_stage0_security_primitives.py` — 9/9 PASSED):**
- `test_r8_existing_directory_listing_allowed`
- `test_r8_regular_file_listing_denied` *(regular file + real FIFO)*
- `test_r8_missing_directory_listing_denied`
- `test_r8_out_of_scope_directory_listing_denied`
- `test_r8_symlink_directory_listing_denied` *(also verifies symlinked project root)*
- `test_r8_symlink_file_listing_denied`
- `test_r8_symlinked_parent_listing_denied`
- `test_r8_root_listing_policy_preserved`
- `test_r8_listing_never_grants_child_read_access`

**R9 (`test_stage0_security_primitives.py` — 10/10 PASSED):**
- `test_r9_sanitize_has_no_public_source_env_parameter`
- `test_r9_sanitize_has_no_trusted_override_parameters`
- `test_r9_path_override_rejected`
- `test_r9_home_override_rejected`
- `test_r9_all_protected_keys_rejected` *(parameterized across all 9 `PROTECTED_EXECUTION_KEYS`)*
- `test_r9_safe_nonprotected_override_allowed`
- `test_r9_verification_receives_no_provider_credentials`
- `test_r9_antigravity_receives_no_github_or_copilot_credentials`
- `test_r9_invalid_parent_environment_values_rejected`
- `test_r9_invalid_extra_environment_values_rejected`

**R10 (`test_stage0_security_primitives.py` — 7/7 PASSED):**
- `test_r10_bytes_mapping_key_secret_redacted`
- `test_r10_tuple_mapping_key_recursively_redacted`
- `test_r10_custom_object_mapping_key_safely_redacted`
- `test_r10_string_mapping_key_token_redacted`
- `test_r10_key_collision_raises_explicit_error`
- `test_r10_nested_mapping_keys_redacted`
- `test_r10_safe_nonstring_primitive_keys_preserved`

**R11 (`test_stage0_security_primitives.py` — 7/7 PASSED):**
- `test_r11_set_with_frozen_dataclass_does_not_raise`
- `test_r11_frozenset_with_supported_objects_does_not_raise`
- `test_r11_nested_tuple_dataclass_inside_set`
- `test_r11_redaction_collision_preserves_all_entries`
- `test_r11_set_output_is_deterministically_ordered`
- `test_r11_ordinary_set_values_are_preserved`
- `test_r11_recursion_depth_limit_preserved`

**R12 (`test_phase2_onboarding_credentials.py` — 5/5 PASSED):**
- `test_assert_no_secret_in_payload_detects_short_secret`
- `test_assert_no_secret_in_payload_ignores_empty_secret`
- `test_assert_no_secret_in_payload_ignores_whitespace_only_secret`
- `test_assert_no_secret_in_payload_does_not_leak_secret_in_error`
- `test_assert_no_secret_in_payload_fails_closed_when_repr_raises`

---

## 6. Mandatory Verification Command Results (Run From `backend/`)

Initial Ruff run flagged 1 import-order issue (`I001`) in `test_stage0_security_primitives.py`, which was fixed before the final clean run below:

| Command | Exit Code | Result |
|---|---:|---|
| `.venv/bin/pytest -q -ra app/tests/test_stage0_security_primitives.py` | `0` | **`116 passed in 0.46s`** (0 failed, 0 skipped) |
| `.venv/bin/pytest -q -ra app/tests/test_phase2_onboarding_credentials.py app/tests/test_phase3_tool_fabric.py` | `0` | **`18 passed in 0.73s`** (`16` Phase 2 credential + `2` Phase 3 tool fabric; 0 failed, 0 skipped) |
| `.venv/bin/ruff check app/security/ app/credentials/security.py app/tests/` | `0` | **`All checks passed!`** |
| `.venv/bin/pytest -ra` *(normal env, no `AGENTOS_DATABASE_URL` override)* | `0` | **`243 passed, 2 skipped in 17.81s`** (0 failed; same 2 pre-existing opt-in live-provider skips: `test_milestone4_real_provider.py`, `test_milestone6_inference.py`) |

*Execution vs mocking note:* R7/R8 tests execute against real temporary filesystems, real symlinks, and real `os.mkfifo` FIFOs on macOS APFS. R9 tests monkeypatch `_read_parent_environment` (no real subprocesses launched). R10/R11/R12 tests execute directly against in-memory Python objects and synthetic dummy secrets (zero real API keys or network calls).

---

## 7. API Changes & Repository-Wide Callsite Search Results

- **Removed public parameters on `SubprocessEnvSanitizer.sanitize()`:** `source_env`, `trusted_overrides`, `allow_protected_overrides`.
- **New public export:** `app.security.RedactionKeyCollisionError`.
- **Intentional output-type change:** `SecretRedactor.redact_value()` returns `list` for `set`/`frozenset` inputs.
- **Re-export identity verified at runtime:** `app.credentials.security.SecretRedactor is app.security.redaction.SecretRedactor` → `True`.
- **Repository-wide search (excluding `.venv*`, `build`, `__pycache__`, `.git`, `Desktop`):**
  - **Baseline (pre-edit):** `0` runtime callsites for `SafeFilePolicy`, `FileOperation.STAGE`, `FileOperation.LIST`, `filter_list_entries`, `SubprocessEnvSanitizer`, `trusted_overrides`, `allow_protected_overrides`, `source_env`, `redact_value`; `redact_mapping` used only in `credentials/manager.py` and `tools/broker.py`; `assert_no_secret_in_payload` exported in `credentials/__init__.py` and tested in `test_phase2_onboarding_credentials.py`.
  - **Post-edit:**
    - `source_env`: `0` code hits (only 3 lines in `test_stage0_security_primitives.py` asserting absence).
    - `trusted_overrides`: `0` code hits (1 assertion line in `test_stage0_security_primitives.py`).
    - `allow_protected_overrides`: `0` code hits (1 assertion line in `test_stage0_security_primitives.py`).
    - `_read_parent_environment`: only `backend/app/security/env_policy.py` (3 lines) and monkeypatch helper in `test_stage0_security_primitives.py` (1 line).
    - `RedactionKeyCollisionError`: only `backend/app/security/{__init__,redaction}.py` and `test_stage0_security_primitives.py`.

---

## 8. Remaining Security Limitations

- **Unintegrated primitives:** None of these Stage 0.1R2 hardened primitives are wired into runtime consumers yet. Existing Phase 5 runtime vulnerabilities remain **open** until later Stage 0 increments integrate them.
- **Deleted-file staging:** Explicitly unsupported by `SafeFilePolicy` (`STAGE_TARGET_MISSING`); requires a separate Git-index-verified deletion operation in a future staging service.
- **TOCTOU between check and use:** Filesystem `lstat()` checks inside `SafeFilePolicy` cannot eliminate OS-level TOCTOU races if a hostile process modifies the filesystem between authorization and a subsequent consumer operation.
- **Non-sandbox reminder:** `SubprocessEnvSanitizer` does not provide OS-level sandboxing; native macOS processes still run with user OS privileges.
- **Case-insensitive filesystem nuance:** On macOS APFS, `SRC/Main.PY` resolves to the existing file on disk via `lstat()`, and `allow_case_sensitive=True` denies it with `OUTSIDE_WRITE_SCOPE` under `src/*.py`; callers must continue treating case-sensitive allow-scopes as authoritative.
- **`repr()` fallback caveat:** Custom objects whose `__repr__` hides internal fields cannot have hidden attributes inspected by `SecretRedactor.redact_value()` or `assert_no_secret_in_payload()`.

---

## 9. Exact Changed-File List (Stage 0.1R2)

- Modified: [backend/app/security/file_policy.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/file_policy.py)
- Modified: [backend/app/security/env_policy.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/env_policy.py)
- Modified: [backend/app/security/redaction.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/redaction.py)
- Modified: [backend/app/security/__init__.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/__init__.py)
- Modified: [backend/app/credentials/security.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/credentials/security.py)
- Modified: [backend/app/tests/test_stage0_security_primitives.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_security_primitives.py)
- Modified: [backend/app/tests/test_phase2_onboarding_credentials.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_phase2_onboarding_credentials.py)
- Created: [STAGE_0_1R2_SECURITY_BOUNDARY_ACCEPTANCE.md](file:///Users/rishabhkapur/Desktop/agentos/STAGE_0_1R2_SECURITY_BOUNDARY_ACCEPTANCE.md)

---

## 10. Git & Live Database Safeguard Evidence

- **Branch:** `main` (unchanged)
- **`HEAD`:** `39acf93f35f25e9ccad4f5f6379704a0fe559c34` (unchanged)
- **Rescue branch:** `rescue/phase45-accidental-commit` → `e157fd06c1a41d65db34badbbb3c516ebbe4164d` (unchanged)
- **`backend/agentos.db` (read-only `mode=ro`):**
  - Before: `tables=31`, `alembic_version=a7b5c2d4e608`, `integrity_check=ok`, `sha256=459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`
  - After: `tables=31`, `alembic_version=a7b5c2d4e608`, `integrity_check=ok`, `sha256=459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` (**exact match**)
- **No commits, pushes, merges, branch edits, resets, stashes, cleans, rebases, dependency installs, or Alembic edits performed.**
- **Complete `git status --short` (before creating this report):**
  - Modified: `.agentos/implementation_state.json`, `backend/app/cli.py`, `backend/app/credentials/security.py`, `backend/app/tests/test_milestone10_tui.py`, `backend/app/tests/test_phase2_onboarding_credentials.py`, `backend/app/tui/shell.py`, `docs/implementation/roadmap.md`
  - Untracked: `AGENTOS_NATIVE_WORKSPACE_ACCEPTANCE.md`, `AI_ML_AGENT_ARCHITECTURE_AUDIT.md`, `Desktop/`, `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md`, `PLATFORM_PACKAGING_AUDIT.md`, `PRODUCTION_ARCHITECTURE.md`, `PRODUCTION_GAP_REGISTER.md`, `PRODUCTION_IMPLEMENTATION_ROADMAP.md`, `PRODUCTION_READINESS_AUDIT.md`, `PRODUCTION_RELEASE_GATES.md`, `PRODUCT_TERMINAL_UX_AUDIT.md`, `QA_RELIABILITY_AUDIT.md`, `SECURITY_PRIVACY_AUDIT.md`, `STAGE_0_1R_REMEDIATION_ACCEPTANCE.md`, `STAGE_0_1_SECURITY_PRIMITIVES_ACCEPTANCE.md`, `backend/app/security/`, `backend/app/tests/test_phase4_native_workspace_cli.py`, `backend/app/tests/test_phase4_workflows_orchestrator.py`, `backend/app/tests/test_phase4_workforce_parallel.py`, `backend/app/tests/test_stage0_security_primitives.py`, `backend/app/workforce/`, `docs/cli/`, `docs/workforce/` *(plus this new `STAGE_0_1R2_SECURITY_BOUNDARY_ACCEPTANCE.md`)*

---

## 11. Confirmation of Zero Runtime Consumer Integration

Confirmed: **zero** runtime consumers (`VerificationRunner`, ACP provider adapters, MCP server, `ContextManager`, `MemoryCoordinator`, `FileOwnership`, `WorkspaceService`, logging consumers, DB models, Alembic migrations, packaging, or CLI workflows) were modified or integrated in Stage 0.1R2.
