# AgentOS — Stage 0R2 Test Evidence

**Executed:** 21 December 2026  
**Environment:** macOS arm64, Python 3.13.9, pytest 9.2.0, Ruff  
**Live DB & Git Safeguards:** Zero live DB writes, zero migrations, zero Git history mutations, zero paid/network calls.

## 1. Exact Command Results

| Command | Result | Exit Code |
|---|---|---|
| `cd backend && .venv/bin/ruff check app/` | `All checks passed!` | `0` |
| `cd backend && .venv/bin/pytest app/tests/test_stage0r2_security_remediation.py -q` | **`42 passed in 7.79s`** | `0` |
| `cd backend && .venv/bin/pytest app/tests/test_stage0_security_primitives.py -q` | **`131 passed in 0.50s`** | `0` |
| `cd backend && .venv/bin/pytest app/tests/test_stage0_2_verification_runner_security.py -q` | **`107 passed in 13.34s`** | `0` |
| `cd backend && .venv/bin/pytest app/tests/test_stage0_complete_security.py -q` | **`44 passed in 3.66s`** | `0` |
| `cd backend && .venv/bin/pytest app/tests -ra` | **`451 passed, 2 skipped in 43.92s`** | `0` |
| `git diff --check` | Clean (no output) | `0` |

Skipped tests (opt-in real-provider tests only):
- `app/tests/test_milestone4_real_provider.py:27`: `Set AGENTOS_REAL_M4_TEST=1 to run disposable real-provider DAG tests`
- `app/tests/test_milestone6_inference.py:655`: `Set AGENTOS_REAL_M6_OLLAMA_TEST=1 to run a real local Ollama gemma3:1b smoke test`

## 2. Safeguard Verification (Read-Only)

- **Branch:** `main`
- **HEAD:** `39acf93f35f25e9ccad4f5f6379704a0fe559c34`
- **Rescue branch (`rescue/phase45-accidental-commit`):** `e157fd06c1a41d65db34badbbb3c516ebbe4164d`
- **Alembic migration files:** `11` (unchanged)
- **`backend/agentos.db` (`mode=ro`):**
  - `sha256`: `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`
  - `tables`: `31`
  - `alembic_version`: `a7b5c2d4e608`
  - `PRAGMA integrity_check`: `ok`

## 3. Mocked vs. Real Production-Path Note

- **Real production paths exercised:** `PermissionGuard`, `validate_write_root_and_scope`, `AgentOSTerminal._run_real_coding_turn`, `WorkspaceService._stage_safe_changes` / `_rollback_staged_paths` / `preserve_failed_changes` / `checkpoint_successful_changes` (against real disposable Git repositories), `FileOwnershipManager` (against real SQLite DBs), `MCPAuthManager` + `AgentOSMCPServer` (cross-session SQLite revocation/rotation and `agentos/authenticate`), `ACPTransport.initialize()` (real Python JSON-RPC stub subprocess), and `VerificationRunner.run_for_proposal()` (real Python subprocess env dump).
- **Test doubles used (for zero-network/zero-live-keychain safety):** `InMemoryTestKeyring` (explicitly gated by `allow_test_backend=True`), fake `ACPTransport` / fake `openai_codex` SDK objects for protocol-boundary argument/resolver assertions, fake provider returning deterministic exit codes/edits inside TUI tests, and fake TTY `sys.stdin`/`sys.stdout` objects.
