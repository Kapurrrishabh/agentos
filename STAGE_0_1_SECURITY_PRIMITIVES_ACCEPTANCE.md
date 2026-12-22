# AgentOS — Phase 7, Stage 0.1 Acceptance Report: Shared Security Primitives

**Increment:** Stage 0.1 — Shared Security Primitives (`SafeFilePolicy`, `SecretRedactor`, `SubprocessEnvSanitizer`)  
**Status:** **Implemented and unit-tested — NOT integrated into runtime consumers**  
**Important:** This increment establishes foundational security contracts only. It does **not** complete Stage 0 and does **not** make AgentOS safe or ready for real project usage or production.

---

## 1. Initial Git State

Captured before any edits:
- **Branch:** `main`
- **`HEAD`:** `39acf93f35f25e9ccad4f5f6379704a0fe559c34` (`39acf93`)
- **Rescue branch:** `rescue/phase45-accidental-commit` → `e157fd0` (intact)
- **Live DB (`backend/agentos.db`, read-only):** `31` tables, `alembic_version = a7b5c2d4e608`, `PRAGMA integrity_check = ok`, SHA-256 `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`
- **Pre-existing dirty tree:** Uncommitted Phase 4/4.5 implementation changes, Phase 5 audit reports, and Phase 6/6.1 planning docs preserved untouched.

---

## 2. Existing Security Modules Inspected

- [backend/app/credentials/security.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/credentials/security.py) — contained an existing `SecretRedactor` (referenced by `credentials/manager.py` and `tools/broker.py`) alongside Keychain backend verification helpers (`verify_secure_keyring_backend`, `assert_no_secret_in_payload`). Consolidated by re-exporting the new authoritative `app.security.redaction.SecretRedactor` to avoid duplicate competing implementations.
- [backend/app/providers/acp_client.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/providers/acp_client.py) — inspected `_minimal_environment()` (lines 219–238) to ground exact documented provider environment variable names (`COPILOT_GH_HOST`, `COPILOT_PROVIDER_API_KEY`, `COPILOT_PROVIDERS_CONFIG`, `COPILOT_GITHUB_TOKEN`, `GH_TOKEN`, `GITHUB_TOKEN`, `GH_HOST`, `AGY_CLI_MAC_OPTION_AS_ALT`). **Not modified in Stage 0.1.**
- Also listed without modifying: `backend/app/tools/policy.py`, `backend/app/workforce/permissions.py`, `backend/app/workspaces/ownership.py`.

---

## 3. New and Modified Files

**Created:**
- [backend/app/security/__init__.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/__init__.py)
- [backend/app/security/file_policy.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/file_policy.py)
- [backend/app/security/redaction.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/redaction.py)
- [backend/app/security/env_policy.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/env_policy.py)
- [backend/app/tests/test_stage0_security_primitives.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_security_primitives.py)
- [STAGE_0_1_SECURITY_PRIMITIVES_ACCEPTANCE.md](file:///Users/rishabhkapur/Desktop/agentos/STAGE_0_1_SECURITY_PRIMITIVES_ACCEPTANCE.md)

**Modified (minimal consolidation only):**
- [backend/app/credentials/security.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/credentials/security.py) — replaced duplicate `SecretRedactor` class and `_SECRET_PATTERNS` with `from app.security.redaction import SecretRedactor` (backward-compatible re-export; zero changes to Keychain helpers or consumers).

**Circular-import hygiene:** `backend/app/security/` imports only Python stdlib + `pydantic` (zero imports from `workforce`, `providers`, `mcp`, `memory`, `workspaces`, or `database`).

---

## 4. Public APIs and Contracts

### `SafeFilePolicy` (`app.security.file_policy`)
- `FileOperation(StrEnum)`: `READ`, `SEARCH`, `LIST`, `WRITE`, `STAGE`.
- `FilePolicyConfig(BaseModel, extra="forbid", frozen=True)`: `allowed_read_patterns`, `allowed_write_patterns` (defaults to `()` → DENY for `WRITE`/`STAGE`), `extra_sensitive_patterns`, `extra_artifact_patterns`, `case_sensitive`.
- `FileAccessDecision(BaseModel, extra="forbid", frozen=True)`: `allowed`, `operation`, `reason_code`, `reason`, `canonical_root`, `resolved_path`, `relative_path`.
- `SafeFilePolicy.evaluate(project_root, target_path, operation, policy=None) -> FileAccessDecision`.
- `match_segment_glob(rel_posix, pattern, *, case_sensitive=True) -> bool`.

### `SecretRedactor` (`app.security.redaction`, re-exported by `app.credentials.security`)
- `REDACTED_MARKER = "[REDACTED]"`.
- `register(secret)`, `register_many(secrets)`, `clear()`.
- `redact_text(text) -> str` (alias: `redact(text) -> str`).
- `redact_value(value) -> Any` (recursive across `str`, `bytes`, `Mapping`, `list`, `tuple`, `set`, `frozenset`, Pydantic `BaseModel`; preserves `None`/`bool`/`int`/`float`).
- `redact_mapping(data) -> dict[str, Any]`.

### `SubprocessEnvSanitizer` (`app.security.env_policy`)
- `EnvProfile(StrEnum)`: `BASE`, `CODEX`, `ANTIGRAVITY`, `COPILOT`, `VERIFICATION`.
- `UnknownEnvProfileError(ValueError)`, `DisallowedEnvVariableError(ValueError)`.
- `allowed_keys(profile) -> frozenset[str]`.
- `sanitize(profile, source_env=None, *, extra_env=None) -> dict[str, str]`.

---

## 5. File Authorization Rules (`SafeFilePolicy`)

1. **Fail closed:** Denies on unknown/missing operation (`UNKNOWN_OPERATION`), missing `FilePolicyConfig` (`MISSING_POLICY_CONFIG`), invalid/empty/null-byte paths (`INVALID_PATH`), missing/non-directory root (`UNRESOLVED_ROOT` / `INVALID_ROOT`), and empty `allowed_write_patterns` for `WRITE`/`STAGE` (`NO_WRITE_SCOPE`).
2. **Containment & symlink checks:** Resolves `project_root` strictly (`resolve(strict=True)`). Walks path components inside root to detect symlink escapes before target resolution (`SYMLINK_ESCAPE`). Rejects `../` traversal and absolute paths outside root (`OUTSIDE_ROOT`). Symlinks pointing *inside* root are authorized against their resolved relative target path.
3. **Segment-aware globs:** `*` never crosses `/`; `?` matches one non-`/` char; `**` matches zero or more complete path segments; trailing `/` expands to `dir/**`. Case sensitivity defaults to OS (`False` on macOS/Windows, `True` on Linux) and is explicitly overridable.
4. **Default sensitive patterns** (denied across `READ`, `SEARCH`, `LIST`, `WRITE`, `STAGE`, matched anywhere): `.env`, `.env.*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa`, `id_rsa.*`, `id_ed25519`, `id_ed25519.*`, `credentials.json`, `.netrc`, `.npmrc`, `.pypirc`, `*.db`, `*.sqlite`, `*.sqlite3`, `*.db-wal`, `*.db-shm`, `.git`, `.git/**`.
5. **Default artifact patterns** (distinct per operation): `__pycache__`, `__pycache__/**`, `*.pyc`, `*.pyo`, `.pytest_cache`, `.pytest_cache/**`, `.ruff_cache`, `.ruff_cache/**`, `.mypy_cache`, `.mypy_cache/**`, `.agentos`, `.agentos/**` → denied on `STAGE` (`FORBIDDEN_STAGE_ARTIFACT`), `WRITE` (`FORBIDDEN_WRITE_ARTIFACT`), `SEARCH`/`LIST` (`EXCLUDED_ARTIFACT`), while `READ` remains distinct (`ALLOWED_READ`).
6. **Zero side effects:** Never creates directories or modifies `.gitignore`.

---

## 6. Redaction Patterns and Known Limitations (`SecretRedactor`)

**Supported patterns (plus in-memory registered secrets replaced longest-first):**
- Multiline PEM private-key blocks (`-----BEGIN ... PRIVATE KEY----- ... -----END ... PRIVATE KEY-----`).
- GitHub & Copilot tokens (`ghp_*`, `gho_*`, `ghu_*`, `ghs_*`, `ghr_*`, `github_pat_*`).
- AWS access key IDs (`AKIA*`, `ASIA*`) and recognizable `aws_secret_access_key` assignments.
- Slack tokens (`xox[baprs]-*`, `xapp-*`).
- JWT-like three-segment tokens (`eyJ*.eyJ*.*`).
- Provider API keys (`gsk_*`, `AIza*`, `sk-or-*`, `sk-proj-*`, `nvapi-*`, `tvly-*`, `BSA*`, `exa-*`, `sk-*`).
- Authorization `Bearer` tokens.
- URL userinfo/passwords (`http`, `https`, `ws`, `wss`, `postgres`, `postgresql`, `mysql`, `redis`, `amqp`, `ftp`, `sftp`).

**Known limitations (documented in module docstring):**
- Cannot detect opaque high-entropy secrets lacking recognized prefixes or assignment labels unless registered via `register()`.
- Does not decode or reassemble binary, base64-encoded, URL-encoded, or split/chunked secrets before matching.
- Custom vendor header formats outside standard Bearer/AWS/key shapes may not match built-in regexes.
- Pattern-based redaction is defense-in-depth, not a substitute for keeping secrets out of prompts, logs, and repositories.

---

## 7. Environment Profiles and Exact Allowlists (`SubprocessEnvSanitizer`)

Starts from an empty dict `{}` (never copies `os.environ` wholesale), never mutates `source_env`, rejects unknown profiles (`UnknownEnvProfileError`), and rejects disallowed keys in `extra_env` (`DisallowedEnvVariableError`).

| Profile | Exact Allowed Keys | Defaults |
|---|---|---|
| `base` | `PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `SHELL`, `TERM`, `TMPDIR`, `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`, `XDG_DATA_HOME`, `NO_COLOR`, `COLORTERM` | None |
| `codex` | `base` | None (native ChatGPT auth under `HOME`) |
| `antigravity` | `base` + `AGY_CLI_MAC_OPTION_AS_ALT` | None (zero `COPILOT_*`, `GH_TOKEN`, `GITHUB_TOKEN`, `GH_HOST`) |
| `copilot` | `base` + `COPILOT_GH_HOST`, `COPILOT_PROVIDER_API_KEY`, `COPILOT_PROVIDERS_CONFIG`, `COPILOT_GITHUB_TOKEN`, `GH_TOKEN`, `GITHUB_TOKEN`, `GH_HOST` | None (zero unrelated provider keys) |
| `verification` | `base` + `PYTHONDONTWRITEBYTECODE` | `PYTHONDONTWRITEBYTECODE="1"` (zero provider keys/tokens) |

---

## 8. Test Cases and Results

New suite: [backend/app/tests/test_stage0_security_primitives.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_security_primitives.py) (**50 tests**, all synthetic dummy fixtures, zero real keys, zero network, zero subprocesses):
- `TestSafeFilePolicy`: normal `READ`/`SEARCH`/`LIST`, fail-closed `WRITE`/`STAGE` without scope, `*` vs `**` scope checks, `../` & absolute outside-root denial, symlink escape (file + dir) vs inside symlink vs symlink-to-`.env`, 12 sensitive file patterns × 5 operations, 8 runtime artifact patterns × 5 operations, case-sensitive vs case-insensitive, unknown op, missing config, missing/empty/null-byte paths, missing/file root, root `LIST` vs `READ`, zero side effects.
- `TestSecretRedactor`: re-export identity, 12 parameterized API/token patterns, Bearer + AWS secret + URL userinfo + multiline PEM + idempotency, longest-first registered secret replacement + `clear()`, nested dict/list/tuple/set/Pydantic `BaseModel`, `None`/int/empty/unstringifiable objects, ordinary text preserved.
- `TestSubprocessEnvSanitizer`: `base`, `antigravity` (zero Copilot/GitHub vars), `copilot` (zero unrelated provider vars), `codex` (`base` only), `verification` (zero secrets + `PYTHONDONTWRITEBYTECODE=1`), non-mutation of source mapping, `UnknownEnvProfileError`, `DisallowedEnvVariableError`, allowed `extra_env` override.

**Focused pytest command:**
`.venv/bin/pytest app/tests/test_stage0_security_primitives.py app/tests/test_phase2_onboarding_credentials.py app/tests/test_phase3_tool_fabric.py`  
**Result:** **`63 passed in 1.46s`**

---

## 9. Ruff Output

Initial check caught one extraneous `f`-string prefix (`F541`) in `test_stage0_security_primitives.py:353`, which was fixed immediately.  
**Command:** `.venv/bin/ruff check app/security/ app/credentials/security.py app/tests/test_stage0_security_primitives.py`  
**Result:** **`All checks passed!`**

---

## 10. Full-Suite Result

- First attempt set `AGENTOS_DATABASE_URL` to a single `/tmp` DB path; 4 Alembic migration tests failed because `alembic/env.py` correctly honors `AGENTOS_DATABASE_URL` over each test's `tmp_path` DB URL (confirming Phase 2 precedence works). Removed the temp file and re-ran cleanly without overriding `AGENTOS_DATABASE_URL` after confirming every test referencing `agentos.db`/`SessionLocal` uses `tmp_path` or monkeypatches `SessionLocal`.
- **Clean full-suite command:** `.venv/bin/pytest -ra`
- **Result:** **`172 passed, 2 skipped in 25.27s`** (`122` existing + `50` new Stage 0.1 tests; same 2 pre-existing opt-in live-provider skips: `test_milestone4_real_provider.py` and `test_milestone6_inference.py`).
- **`backend/agentos.db` SHA-256 identical before and after:** `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`.

---

## 11. Status Breakdown (Implemented vs Integrated vs Not Implemented vs Not Verified)

- **Implemented and tested:** `SafeFilePolicy`, `SecretRedactor` (consolidated with `app.credentials.security`), `SubprocessEnvSanitizer`, and 50 unit tests covering public APIs.
- **Implemented but NOT integrated:** None of the three primitives are wired into runtime consumers yet (`acp_client.py`, `VerificationRunner`, `mcp/server.py`, `ContextManager`, `MemoryCoordinator`, `FileOwnership`, `WorkspaceService`, logging). Existing runtime security vulnerabilities remain **open** until later Stage 0 increments integrate them.
- **Not implemented (out of scope for Stage 0.1):** Verification command SHA-256 approval, Codex/Antigravity/Copilot permission enforcement, MCP Keychain capability tokens, selective Git staging, `AppPaths`, Alembic fixes, `PolicyConfig`, `AuditLog` triggers, DB schema changes.
- **Not verified:** Live subprocess execution with sanitized environments, real OS-level behavior across Linux/Windows case-sensitive filesystems (unit-tested via explicit `case_sensitive` flag only), live provider/MCP integrations.

---

## 12. Final Git Status & Safeguard Confirmation

Verified read-only after report creation (recorded in final command check):
- `main` `HEAD` = `39acf93` (unchanged)
- `rescue/phase45-accidental-commit` = `e157fd0` (intact)
- `backend/agentos.db` = `31` tables, `a7b5c2d4e608`, `PRAGMA integrity_check = ok`, SHA-256 `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` (untouched)
- No commits, pushes, merges, branch edits, dependency installs, or Alembic edits performed.
