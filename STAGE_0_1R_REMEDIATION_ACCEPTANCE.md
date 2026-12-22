# AgentOS — Phase 7, Stage 0.1R Remediation Acceptance Report

**Increment:** Stage 0.1R — Remediation of Stage 0.1 Security Primitives (`R1`–`R6`)  
**Status:** **Implemented and verified — awaiting independent external review (NOT self-certified as accepted)**  
**Runtime Integration:** **None performed.** No runtime consumers were modified.

---

## 1. Review Findings & Dispositions (`R1`–`R6`)

| ID | Finding | Disposition | Key Change |
|---|---|---|---|
| **R1** | `SafeFilePolicy` root `LIST` bypassed `allowed_read_patterns` | **Remediated** | Added `allow_root_list: bool = False` on `FilePolicyConfig`. Root `LIST` is denied (`ROOT_LIST_DENIED`) under restricted `allowed_read_patterns` unless `allow_root_list=True` is explicitly set. Added `filter_list_entries()` to exclude sensitive and out-of-scope child names before exposing them. Documented that `LIST` never grants `READ`. |
| **R2** | `SafeFilePolicy` silently stripped leading `/` (turning `/**` into `**`) | **Remediated** | Added `InvalidGlobPatternError` and `validate_glob_pattern()`. Rejects non-strings, empty/whitespace-only, null bytes, leading `/`, `\`, `~`, Windows drive prefixes (`^[A-Za-z]:`), and `..` segments across all four config fields (Pydantic `@field_validator`), `SafeFilePolicy.__init__`, and `match_segment_glob()` (returns `False` on invalid pattern). |
| **R3** | `SafeFilePolicy` stripped leading/trailing whitespace from valid paths | **Remediated** | `_validate_raw_path()` now rejects empty/whitespace-only strings (`text.strip() == ""`) while returning exact `text` (preserving filenames like `" report.txt "`). Documented that downstream consumers must use `decision.resolved_path`, never raw caller paths. |
| **R4** | `SafeFilePolicy` inferred case sensitivity solely from `platform.system()` | **Remediated** | Replaced single OS-inferred `case_sensitive` with conservative split defaults: `allow_case_sensitive: bool = True` (never broadens write/stage/read allow-scopes) and `sensitive_case_sensitive: bool = False` (denies `.ENV`, `CERT.PEM`, `ID_RSA` case-insensitively even when volume detection is unavailable). Added read-only `detect_filesystem_case_sensitivity(root)` returning `bool | None`. |
| **R5** | `SubprocessEnvSanitizer` let `extra_env` override `PATH`/`HOME` | **Remediated** | Added `PROTECTED_EXECUTION_KEYS` (`PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `TMPDIR`, `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`, `XDG_DATA_HOME`), `ProtectedEnvVariableError`, and `InvalidEnvValueError`. Ordinary `extra_env` cannot override protected keys. Added separate `trusted_overrides` gated by `allow_protected_overrides=True` (still allowlist-checked). All copied/override values validated as null-free `str`. |
| **R6** | `SecretRedactor` ignored `<6`-char secrets and returned unsupported objects raw | **Remediated** | Removed the silent 6-char minimum in `register()`: every non-empty, non-whitespace string is registered and redacted longest-first (with docstring caution about 1–3 char false positives). Added dataclass recursion in `redact_value()` and safe fallback (`redact_text(repr(value))`, or `REDACTED_MARKER` if `repr()` raises) for unsupported arbitrary Python objects. Preserved `app.credentials.security.SecretRedactor` re-export. |

---

## 2. Before / After Behavior Summary

- **R1:** *Before:* `policy.evaluate(repo, ".", "LIST", FilePolicyConfig(allowed_read_patterns=("src/**",)))` returned `allowed=True`. *After:* returns `allowed=False`, `reason_code="ROOT_LIST_DENIED"` unless `allow_root_list=True`; `filter_list_entries()` drops `.env`, `cert.pem`, `src/id_rsa`, `docs/guide.md`, and `__pycache__/*`.
- **R2:** *Before:* `/**` normalized to `**` and `/src/**` normalized to `src/**`, granting broad relative access. *After:* `validate_glob_pattern()` raises `InvalidGlobPatternError`, `FilePolicyConfig` raises `ValidationError`, and `match_segment_glob()` returns `False`.
- **R3:** *Before:* `" report.txt "` was stripped to `"report.txt"`. *After:* evaluated verbatim as `" report.txt "` (does not match `"docs/report.txt"`), while `""` and `"   "` still fail closed with `INVALID_PATH`.
- **R4:** *Before:* single `case_sensitive` defaulted to `False` on Darwin (allowing differently cased write targets to match). *After:* `allow_case_sensitive=True` denies `SRC/Main.PY` under `src/*.py`, while `sensitive_case_sensitive=False` denies `.ENV`, `CERT.PEM`, `Credentials.JSON`, and `ID_RSA`.
- **R5:** *Before:* `extra_env={"PATH": "/evil"}` succeeded. *After:* raises `ProtectedEnvVariableError` for `PATH`, `HOME`, `SHELL`, `TMPDIR`, `XDG_CONFIG_HOME`, etc.; `trusted_overrides` fails without `allow_protected_overrides=True`; null-byte or non-string values raise `InvalidEnvValueError`; safe overrides like `NO_COLOR="1"` continue working.
- **R6:** *Before:* `register("s3c")` silently dropped the secret; custom objects were returned unchanged from `redact_value()`. *After:* `"s3c"` is redacted, dataclasses recurse cleanly, and unsupported objects serialize via `redact_text(repr(value))` (falling back to `[REDACTED]` if `repr()` fails).

---

## 3. Public API Changes

- **`app.security.file_policy`:** Added `InvalidGlobPatternError`, `validate_glob_pattern()`, `detect_filesystem_case_sensitivity()`, `SafeFilePolicy.filter_list_entries()`; replaced `FilePolicyConfig.case_sensitive` with `allow_root_list: bool = False`, `allow_case_sensitive: bool = True`, `sensitive_case_sensitive: bool = False`.
- **`app.security.env_policy`:** Added `PROTECTED_EXECUTION_KEYS`, `ProtectedEnvVariableError`, `InvalidEnvValueError`; added `trusted_overrides` and `allow_protected_overrides: bool = False` keyword arguments to `SubprocessEnvSanitizer.sanitize()`.
- **`app.security.redaction`:** Removed 6-char minimum in `register()`; added dataclass recursion and `repr()` redaction fallback in `redact_value()`.
- **`app.security.__init__`:** Re-exported the 6 new public symbols above.
- **`app.credentials.security`:** Unchanged (continues re-exporting `SecretRedactor`).

---

## 4. Regression Tests Added & Results

Test file: [backend/app/tests/test_stage0_security_primitives.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_security_primitives.py) (**72 tests collected** — `50` from Stage 0.1 baseline + `22` net new Stage 0.1R regression cases, including parameterized cases):
- **R1:** `test_r1_root_list_unrestricted_vs_restricted_vs_explicit`, `test_r1_filter_list_entries_and_nested_directory_listing`.
- **R2:** `test_r2_invalid_glob_patterns_rejected_and_fail_closed` (10 bad patterns: `/**`, `/src/**`, `../**`, `src/../secret.txt`, `\src\**`, `~/secrets/**`, `C:\repo\src\**`, `src/a\x00.py`, `""`, `"   "`), `test_r2_valid_segment_globs_continue_to_work`.
- **R3:** `test_r3_preserves_leading_and_trailing_spaces_in_filenames`.
- **R4:** `test_r4_case_sensitive_allow_and_case_insensitive_sensitive_denial`, `test_r4_detect_filesystem_case_sensitivity_handles_unavailable`.
- **R5:** `test_r5_ordinary_extra_env_cannot_override_protected_keys` (5 keys: `PATH`, `HOME`, `SHELL`, `TMPDIR`, `XDG_CONFIG_HOME`), `test_r5_trusted_overrides_require_explicit_gate_and_allowlist`, `test_r5_invalid_env_values_rejected`.
- **R6:** `test_r6_short_registered_secrets_redacted_and_whitespace_ignored`, `test_r6_unsupported_object_and_dataclass_redacted_safely`.

---

## 5. Exact Verification Commands & Outputs

1. **Ruff** (after fixing 1 `E501` 101-char line wrap in `test_stage0_security_primitives.py`):
   - Command: `.venv/bin/ruff check app/security/ app/credentials/security.py app/tests/test_stage0_security_primitives.py`
   - Exit code: `0` — **`All checks passed!`**
2. **Focused pytest:**
   - Command: `.venv/bin/pytest -ra app/tests/test_stage0_security_primitives.py app/tests/test_phase2_onboarding_credentials.py app/tests/test_phase3_tool_fabric.py`
   - Exit code: `0` — **`85 passed in 1.06s`** (`72` Stage 0.1/0.1R + `11` existing Phase 2 credential + `2` existing Phase 3 tool fabric).
3. **Full pytest suite (normal config, no `AGENTOS_DATABASE_URL` override):**
   - Command: `.venv/bin/pytest -ra`
   - Exit code: `0` — **`194 passed, 2 skipped in 19.18s`** (`122` pre-existing + `72` Stage 0.1/0.1R; same 2 opt-in live-provider skips: `test_milestone4_real_provider.py`, `test_milestone6_inference.py`).

---

## 6. Remaining Limitations & Unresolved Risks

- **Not integrated:** None of `SafeFilePolicy`, `SecretRedactor` (new consumers), or `SubprocessEnvSanitizer` are wired into runtime callers yet. All Phase 5 runtime security vulnerabilities remain **open**.
- **Short-secret redaction caution:** Registering very short secrets (1–3 chars) can mask ordinary substrings; callers must register genuine secrets.
- **`repr()` fallback caveat:** For unsupported objects whose custom `__repr__` omits internal private fields, `SecretRedactor.redact_value()` prevents raw object return but cannot redact data hidden from `repr()`.
- **`detect_filesystem_case_sensitivity()`:** Returns `None` on empty directories or entries without ASCII letters (conservative split defaults protect safety regardless).
- **Non-sandbox reminder:** `SubprocessEnvSanitizer` does not provide OS-level sandboxing; no subprocesses were launched in this increment.

---

## 7. Exact Changed Files

- Modified: [backend/app/security/file_policy.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/file_policy.py)
- Modified: [backend/app/security/env_policy.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/env_policy.py)
- Modified: [backend/app/security/redaction.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/redaction.py)
- Modified: [backend/app/security/__init__.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/__init__.py)
- Modified: [backend/app/tests/test_stage0_security_primitives.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_security_primitives.py)
- Created: [STAGE_0_1R_REMEDIATION_ACCEPTANCE.md](file:///Users/rishabhkapur/Desktop/agentos/STAGE_0_1R_REMEDIATION_ACCEPTANCE.md)

*(Zero runtime consumer integration performed; `backend/app/credentials/security.py` required no further edit beyond Stage 0.1's re-export.)*

---

## 8. Git State & Live Database Evidence

- **Branch:** `main`
- **`HEAD`:** `39acf93` (unchanged)
- **Rescue branch:** `rescue/phase45-accidental-commit` → `e157fd0` (intact)
- **`backend/agentos.db` (read-only `mode=ro`):**
  - Before: `31` tables, `a7b5c2d4e608`, `PRAGMA integrity_check = ok`, SHA-256 `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`
  - After: `31` tables, `a7b5c2d4e608`, `PRAGMA integrity_check = ok`, SHA-256 `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` (**exact match**)
- No commits, pushes, merges, branch edits, dependency installs, Alembic edits, or runtime consumer integrations were performed.
