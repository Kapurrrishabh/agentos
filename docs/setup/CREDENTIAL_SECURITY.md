# Credential Security Architecture

AgentOS enforces strict separation between secret material and application state.

## Storage Model

| Data | Location | Notes |
| --- | --- | --- |
| API keys & API tokens | macOS Keychain via `keyring` (`keyring.backends.macOS.Keyring`) | Verified OS-encrypted store |
| Provider metadata | SQLite table `provider_credentials` | Provider ID, Keychain reference, auth method, status, rotation count, timestamps, expiry — **never secrets** |
| Native coding-agent auth | Provider's own CLI/SDK store | Never extracted, copied, or persisted by AgentOS |

## Hard Security Guarantees

1. **No plaintext fallback:** `verify_secure_keyring_backend()` explicitly allowlists approved OS keyring backends (`macOS.Keyring`, `SecretService.Keyring`, `kwallet.DBusKeyring`, `Windows.WinVaultKeyring`) and rejects `fail`, `null`, `plaintext`, `keyrings.alt`, and unrecognized backends by raising `SecureBackendError`.
2. **Hidden input only:** `agentos connect <provider>` accepts only the provider ID as a positional argument and prompts for secrets with `hide_input=True`. Passing API keys on the command line is rejected.
3. **Cross-provider isolation:** `CredentialManager.retrieve_credential()` requires `authorized_provider == provider_type` and raises `CredentialValidationError` on any mismatch.
4. **Revocation & expiry enforcement:** Revoked or expired credentials return `(None, "revoked" | "expired")` instead of leaking stale tokens to adapters.
5. **Redaction:** `SecretRedactor` scrubs both registered in-memory secret values and common provider key patterns (`gsk_`, `AIza`, `sk-or-`, `nvapi-`, `tvly-`, `BSA`, `exa-`, `sk-`) before surfacing status details or writing `AuditLog` entries.
6. **Zero secret leakage to LLMs/memory:** Secrets are never placed in prompts, Markdown memory files, project configuration, or SQLite rows.

## Lifecycle Operations

- **Add:** `CredentialManager.add_credential()` validates format, verifies the secure backend, stores in Keychain, records non-secret metadata and redacted audit log.
- **Rotate / Replace:** `rotate_credential()` / `replace_credential()` updates Keychain, increments `rotation_count`, updates `rotated_at`.
- **Revoke / Disconnect:** `revoke_credential()` / `disconnect_provider()` deletes the secret from Keychain and sets `revoked_at` and `connection_status="not_configured"`.
- **Inspect:** `agentos credentials status` displays backend verification and metadata rows only.

## Database Migrations & `AGENTOS_DATABASE_URL`

`backend/alembic/env.py` resolves the target database URL via `resolve_database_url()` for both online and offline migrations with strict precedence:

1. `AGENTOS_DATABASE_URL` environment variable (authoritative runtime override).
2. Configured `sqlalchemy.url` in `alembic.ini` or programmatic Alembic `Config`.
3. Default fallback `sqlite:///./agentos.db`.

URLs are validated with `sqlalchemy.engine.make_url()`; invalid URLs fail with a sanitized error naming the source (`AGENTOS_DATABASE_URL`, `sqlalchemy.url`, or `default`) without printing raw URLs or embedded passwords. Online migrations pass the resolved URL directly to `create_engine(..., poolclass=pool.NullPool)`, avoiding `configparser` `%`-interpolation hazards with URL-encoded credentials or paths.
