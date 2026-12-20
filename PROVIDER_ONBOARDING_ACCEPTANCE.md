# Provider Onboarding & Secure Credential Management — Phase 2 Acceptance Report

**Date:** 2026-12-20
**Status:** **COMPLETE** (local-first; zero paid API calls; research execution deferred to Phase 3; native TUI not started)
**Baseline commit:** `391973a` (working tree intentionally uncommitted pending user review; no push performed)

---

## 1. Deliverables Implemented

| Component | Path | Purpose |
| --- | --- | --- |
| Keyring dependency | `backend/pyproject.toml` | Added `keyring>=25,<26` (`keyring-25.7.0` installed) |
| Metadata ORM model | `backend/app/database/models.py` | Added `ProviderCredential` (`provider_credentials` table — **zero secret columns**) |
| Alembic migration | `backend/alembic/versions/a7b5c2d4e608_add_provider_credentials.py` | Revision `a7b5c2d4e608` (revises `f6a4b1c3d507`) |
| Keychain & redaction security | `backend/app/credentials/security.py` | `verify_secure_keyring_backend()`, `SecureBackendError`, `CredentialValidationError`, `SecretRedactor`, `assert_no_secret_in_payload()` |
| Credential manager | `backend/app/credentials/manager.py` | `CredentialManager` (add/retrieve/replace/rotate/revoke/disconnect/status/native-auth metadata; cross-provider denial; expiry & revocation enforcement) |
| Pluggable provider registry | `backend/app/credentials/registry.py` | `ProviderConnectionRegistry` (3 coding agents, 7 inference providers, 3 research providers), 12 `ConnectionState` values, `ResearchCredentialVerifier` |
| Onboarding service | `backend/app/credentials/onboarding.py` | Reusable `ProviderOnboardingService` for CLI & future native TUI |
| Inference discovery wiring | `backend/app/inference/discovery.py` | Optional `credential_manager` resolution (Keychain first, env fallback; backwards compatible) |
| CLI commands | `backend/app/cli.py` | `setup`, `connect`, `disconnect`, `providers list|test|inspect`, `credentials status`, upgraded `doctor`, Keychain-aware `models discover` |
| Tests | `backend/app/tests/test_phase2_onboarding_credentials.py` | 11 focused security, lifecycle, migration, eligibility & CLI smoke tests |
| Documentation | `docs/setup/` | `PROVIDER_ONBOARDING.md`, `CREDENTIAL_SECURITY.md`, `FREE_ONLY_POLICY.md`, `PROVIDER_CAPABILITIES.md` |

---

## 2. Database & Backup Status

- **Existing backup preserved:** `backend/agentos.db.bak.20261219T172136Z` (untouched)
- **New WAL-consistent backup:** `backend/agentos.db.bak.20261220T130751Z` (`417,792` bytes)
- **Alembic revision:** `a7b5c2d4e608 (head)` (31 tables, `PRAGMA integrity_check == ok`)
- **Isolated migration test:** `upgrade head -> downgrade f6a4b1c3d507 -> upgrade head` verified on a temporary SQLite DB inside pytest.

> **Remediated (2026-12-20):** `backend/alembic/env.py` now resolves the target URL via `resolve_database_url()` with authoritative precedence `AGENTOS_DATABASE_URL` → configured `sqlalchemy.url` → `sqlite:///./agentos.db`, validates via `make_url()` without ever printing raw URLs or passwords, and passes the resolved URL directly to `create_engine(..., poolclass=pool.NullPool)` in online mode and `context.configure(url=...)` in offline mode. `backend/alembic.ini` also sets `path_separator = os` (eliminating all 12 deprecation warnings). Verified in `backend/app/tests/test_alembic_database_url.py` using disposable temporary SQLite databases (`upgrade head`, `current`, `heads`, `PRAGMA integrity_check == ok` on both override and untouched default DBs, offline `--sql` dialect switching on `3b9182ebb27b:4d1713ecb7b2`, and password non-leakage). Note: historical migrations starting at `c9d2a730f114` call `sa.inspect(bind)` in offline `--sql` mode; history was intentionally left unaltered. Live `backend/agentos.db` was verified read-only only (`rev=a7b5c2d4e608`, `31` tables, `integrity_check=ok`).

---

## 3. Verification Results

| Check | Command | Result |
| --- | --- | --- |
| Keyring backend | `backend/.venv/bin/python -c "import keyring; ..."` | `keyring.backends.macOS.Keyring` (priority `5`) |
| Ruff lint | `backend/.venv/bin/ruff check backend/app backend/alembic/env.py backend/alembic/versions/a7b5c2d4e608_add_provider_credentials.py` | `All checks passed!` |
| Full pytest suite | `cd backend && .venv/bin/pytest -q` | **`103 passed, 2 skipped in 17.60s`** (0 warnings) |
| Wheel build | `pip wheel --no-deps --wheel-dir /tmp/agentos_phase2_wheel ./backend` | `agentos-0.1.0-py3-none-any.whl` (`220,735` bytes, sha256 `80ca4242c51385f3344c97e7dbdd4129ecde05fc51820b56cfc91f10cceef8ee`) |
| Fresh-venv CLI checks | `/tmp/agentos_phase2_venv/bin/agentos {credentials status,providers list,setup --non-interactive,doctor}` from `backend/`, repo root, `/tmp` | `OK` from all 3 directories |
| Installed runtime | `pip install --no-deps --force-reinstall /tmp/agentos_phase2_wheel/agentos-0.1.0-py3-none-any.whl` | Installed cleanly into `backend/.venv` |

---

## 4. Live Read-Only CLI Acceptance Output Summary

Commands executed against `backend/.venv/bin/agentos` (zero paid API calls, zero dummy Keychain writes):

- `agentos credentials status`:
  - Platform: `Darwin`
  - Backend: `keyring.backends.macOS.Keyring` — **Secure: `yes`**, **Available: `yes`**
  - Stored secrets in SQLite: **none** (metadata-only table)
- `agentos setup --non-interactive` & `agentos doctor`:
  - Python `3.13.9`, SQLite `sqlite:///./agentos.db`, Git `/usr/bin/git`
  - `FREE_ONLY Policy`: **`enforced`** (`paid_api_usage.enabled=False`)
  - Coding agents (native CLI auth preserved, separate billing buckets):
    - `Google Antigravity`: `Authenticated` (`1.6.1`, `antigravity_subscription`)
    - `OpenAI Codex`: `Authenticated` (ChatGPT account flow, `chatgpt_subscription`, no `OPENAI_API_KEY`)
    - `GitHub Copilot`: `Authenticated` (`GitHub Copilot CLI 1.0.129.`, `copilot_subscription`)
  - Inference providers:
    - `Ollama (Local)`: `Healthy` (`local_daemon`, `FREE_VERIFIED`, 3 models discovered: `Llama3:latest`, `gemma:2b`, `gemma3:1b`)
    - `Groq`, `Google Gemini API`, `OpenRouter`, `SambaNova Cloud`, `Cloudflare Workers AI`, `NVIDIA NIM`: `Not configured`
  - Research providers (`execution_implemented=False`):
    - `Tavily Search`, `Brave Search`, `Exa Search`: `Not configured` (`deferred_phase_3`)
  - Non-blocking suggestion displayed:
    - *"Multi-source web research requires a configured search provider. Connect one now (`agentos connect tavily`) or continue using the available local project knowledge."*

---

## 5. Security Test Coverage (`test_phase2_onboarding_credentials.py`)

Verified via unit tests using explicit `InMemoryTestKeyring` (never touching real macOS Keychain with dummy secrets):
1. Valid key add, retrieve, replace/rotate (`rotation_count`, `rotated_at`), revoke/disconnect.
2. Zero secret leakage in `provider_credentials` SQLite table, raw DB bytes, `AuditLog`, or status details.
3. Invalid secret format rejection and cross-provider retrieval denial (`CredentialValidationError`).
4. Insecure/unavailable keyring backends (`fail`, `plaintext`, unrecognized) rejected with `SecureBackendError` (no plaintext fallback).
5. Expired credential detection & refusal to return expired secret (`CREDENTIAL_EXPIRED`).
6. `SecretRedactor` scrubbing of registered and pattern-matched provider keys.
7. DB reopening preserves metadata while keeping secrets strictly in Keychain.
8. Native coding-agent auth & distinct subscription billing buckets (`chatgpt_subscription`, etc.).
9. Provider outage (`CONNECTED` + secret preserved), HTTP 401/403 (`ACCESS_DENIED`), HTTP 429 (`TEMPORARILY_EXHAUSTED`).
10. Research provider onboarding marks `execution_implemented=False` and `healthy=False`.
11. `FREE_ONLY` refuses billable probes, excludes unknown pricing, blocks paid fallback, and enforces tool-calling capability matching.
12. `build_default_inference_providers()` resolves Keychain credentials without env vars.
13. Isolated Alembic migration `upgrade -> downgrade -> upgrade`.
14. CLI smoke tests (`setup --non-interactive`, `providers list`, `providers test`, `providers inspect`, `credentials status`, `doctor`, `disconnect`), plus rejection of API keys passed as CLI positional arguments.

---

## 6. Remaining Limitations

- **Research execution deferred to Phase 3:** `tavily`, `brave_search`, and `exa` support credential onboarding only; saving a key does not make live search tools operational.
- **No hosted API keys configured locally:** All 6 hosted inference providers remain honestly `Not configured` until the user connects keys with `agentos connect <provider>`.
- **Resource & Phase 1 carry-forward limits:** 1 senior coding agent + 1 inference worker default on the 8 GB Apple Silicon Mac; ACP cold-restart resume remains unsupported (context reconstruction used); Copilot shell remains `BLOCKED_BY_POLICY`; real cross-provider concurrency remains deferred.
- **Next phase:** Phase 3 (shared research execution) or native interactive AgentOS TUI when requested. Not started here.
