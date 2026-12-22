# AgentOS — Stage 0R2 Security and Execution-Safety Remediation Report

> **Status:** Implementation checks **PASS**; submitted for independent review on persistent Codex Reviewer session `01a298a1-6891-7f72-99eb-0e25fe4adf5e`. **Stage 1 has not been started.**

---

## 1. Summary

All seven independent-review blockers (`F1–F7`) from `NEXT_ACTIONS.md` and Codex Reviewer Turn 1 have been implemented in the existing working tree without altering the roadmap, creating any Alembic migration, or mutating the live database or Git history.

## 2. Remediations Implemented (F1–F7)

### F1 — ACP Ownership Fail-Open Closure
- **Files:** `backend/app/workforce/permissions.py`, `backend/app/providers/antigravity/adapter.py`, `backend/app/providers/copilot/adapter.py`, `backend/app/providers/codex/adapter.py`.
- Removed `owned_paths -> ("**",)` fallback and added `validate_write_root_and_scope()` enforcing explicit real-directory non-symlink `allowed_write_root`, non-empty validated `owned_paths`, and rejecting blanket `**` / `*`.
- Returned stable reason codes: `INVALID_WRITE_ROOT`, `MISSING_WRITE_SCOPE`, `MISSING_TARGET_PATH`, `OUTSIDE_OWNED_SCOPE`.
- Removed implicit `allowed_write_root = cwd` default in Antigravity and Copilot mutating modes (`ASK`, `AUTO_EDIT`).
- Removed Copilot workspace-wide `--allow-tool=write(root/**)` preapproval; `AUTO_EDIT` preapproves only validated task-owned patterns while keeping `--deny-tool=shell`, `--disallow-temp-dir`, and runtime ACP checks enforced.
- Codex `AUTO_EDIT` validates explicit root/scope and fails closed with `UNENFORCEABLE_WRITE_SCOPE` because `openai_codex` `0.179.0` `Sandbox.workspace_write` cannot enforce task-level `owned_paths` inside `cwd` during execution.

### F2 — Codex `ASK` vs. `AUTO_EDIT`
- **File:** `backend/app/providers/codex/adapter.py`.
- Verified installed `openai_codex` `0.179.0` exposes only `ApprovalMode.deny_all` and `ApprovalMode.auto_review` (no per-mutation human approval callback).
- `READ_ONLY` and `PLAN` select `Sandbox.read_only` + `ApprovalMode.deny_all` (never `full_access`).
- `ASK` fails closed before session start with `UNSUPPORTED_CODEX_ASK_MODE` (`auto_review` is not human approval).
- `AUTO_EDIT` fails closed before session start with `UNENFORCEABLE_WRITE_SCOPE` after validating root/scope.

### F3 — TUI `/run real` Governance & Success Criteria
- **File:** `backend/app/tui/shell.py`.
- Removed hardcoded `within_owned_paths=True`.
- Resolves active declared `FileOwnership` write claims **before** permission check or provider start; denies mutating runs with `MISSING_WRITE_SCOPE` when no active write claim exists.
- Strictly verifies every active write claim's binding and expiry before launch: `OWNERSHIP_PROJECT_MISMATCH`, `OWNERSHIP_WORKSPACE_MISMATCH`, `OWNERSHIP_TASK_MISMATCH`, `OWNERSHIP_EXPIRED`, and `OWNERSHIP_SESSION_MISMATCH`, then validates `validate_write_root_and_scope()` and binds validated claims to the exact `worker.session_id` via `ownership_mgr.claim()` **before** instantiating any provider adapter.
- Passes exact canonical `allowed_write_root` and `owned_paths` into `adapter.create_session()` and `_governed_approval_resolver`.
- Added `_confirm_tui_ask_action()` enforcing real `sys.stdin.isatty() and sys.stdout.isatty()` interactive TTY confirmation for `ASK` mode (non-TTY, EOF, error, or ambiguous input cancels).
- Enforces strict exit-code check: **only `type(exit_code) is int and exit_code == 0`** is success (`None`, booleans, strings, non-zero, and exceptions fail).
- Failed-run preservation validates changed files against ownership before staging (never stages unowned changes).
- Blocked/failed checkpoints (`blocked_reason is not None`, `blocked_secrets`, or `changed_files and checkpointed is not True`) transition the task to `FAILED` without accepting results, creating proposals, or printing completion.

### F4 — Transactional Git Staging & Index Preservation
- **File:** `backend/app/services/workspace_service.py`.
- Added `_snapshot_index()` (`git diff --cached --name-only -z` + `git ls-files --stage -z`) and preflight check rejecting any non-empty pre-existing index with `PREEXISTING_INDEX_NOT_EMPTY` (index left untouched).
- Validates every candidate (including deletions and renames' `orig_path`) via `SafeFilePolicy(STAGE)` AND `FileOwnershipManager(self.db).validate_changed_files(..., require_declared=True)` AND raw byte secret scan.
- Stages exact validated paths only; revalidates the complete resulting staged path set (`UNEXPECTED_STAGED_PATH`, ownership) and secret-scans `git diff --cached --binary`.
- Replaced unqualified `git reset --` with `_rollback_staged_paths()`, resetting only transaction-owned paths and verifying byte-identical restoration of `pre_index_stage` (returning `INDEX_ROLLBACK_FAILED` with `index_restored=False` on mismatch/failure and refusing commit).

### F5 — Live MCP Revocation & Rotation
- **Files:** `backend/app/mcp/auth.py`, `backend/app/mcp/server.py`.
- Added `rotation_count` to `MCPClientContext` and implemented `MCPAuthManager.revalidate_context()` using `select(ProviderCredential).where(...).execution_options(populate_existing=True)` on **every** tool dispatch inside `AgentOSMCPServer._require_auth()`.
- Validates row existence, status, revocation, expiry, `client_id`, `project_id`, `credential_ref`, `rotation_count`, and refreshes current persisted `scopes`. DB/state errors deny fail-closed (`MCP_AUTH_STATE_UNAVAILABLE`).

### F6 — MCP Caller Possession / Trust Boundary
- **Files:** `backend/app/mcp/auth.py`, `backend/app/mcp/server.py`, `backend/app/cli.py`, `backend/app/mcp/provider_configs.py`.
- Removed server-side Keychain fallback in `MCPAuthManager.authenticate()` when `presented_token` is absent (`MCP_CALLER_TOKEN_REQUIRED`).
- Updated `cli.py::mcp_serve()` so `AGENTOS_MCP_CREDENTIAL_REF` is NOT treated as authentication; server starts unauthenticated (`auth_context=None`) and denies all protected tool calls (`MCP_UNAUTHENTICATED`) until caller proves token possession via the private `agentos/authenticate` JSON-RPC handshake.
- Updated all three `generate_mcp_config()` notes (`antigravity`, `codex`, `copilot`) to state honestly that `credential_ref` is NOT caller proof and generic external stdio launchers without `agentos/authenticate` remain `UNSUPPORTED_NO_CALLER_PROOF`.
- Raw tokens never enter config files, argv, DB metadata, logs, or tool responses.

### F7 — Permission-Mode Self-Grant Prevention
- **Files:** `backend/app/workforce/permissions.py`, `backend/app/tui/shell.py`.
- **Deleted** the public module-level `issue_human_mode_capability()` function so no untrusted module import can mint a capability.
- Replaced actor-string allowlist authorization in `PermissionGuard.set_mode()` with single-binding `PermissionModeAuthority` claimed ONCE per guard via `guard.claim_control_plane_authority()` (subsequent claims raise `MODE_AUTHORITY_ALREADY_BOUND`) and single-use guard-token-bound `PermissionModeCapability` tracked in a `WeakKeyDictionary` (`MODE_CAPABILITY_REQUIRED`, `MODE_CAPABILITY_INVALID`, `MODE_CAPABILITY_WRONG_GUARD`, `MODE_CAPABILITY_REUSED`).
- `actor` strings are audit labels only; passing `actor="human_cli"` or `"user"` without that guard's bound capability raises `PermissionError("MODE_CAPABILITY_REQUIRED")`.
- `AgentOSTerminal.__init__()` claims `self._mode_authority` privately and never exposes it to `ChiefOrchestrator`, `WorkforceManager`, providers, workers, or MCP. `/permission <mode>` calls `self._mode_authority.set_mode(...)` strictly inside the interactive human slash-command path.

## 3. Unsupported Modes / Launch Configurations & Residual Limitations

- **Codex `ASK` mode (`UNSUPPORTED_CODEX_ASK_MODE`):** `openai_codex` `0.179.0` exposes only `deny_all` and `auto_review` (no per-mutation human approval callback).
- **Codex `AUTO_EDIT` mode (`UNENFORCEABLE_WRITE_SCOPE`):** `openai_codex` `0.179.0` `Sandbox.workspace_write` restricts to `cwd` only and cannot enforce task-level `owned_paths` during execution.
- **Generic external MCP stdio launchers (`UNSUPPORTED_NO_CALLER_PROOF`):** Launchers that provide only `AGENTOS_MCP_CREDENTIAL_REF` without completing `agentos/authenticate` remain unauthenticated and fail closed on protected tool calls.
- **In-process Python capability limit:** `PermissionModeCapability` and `HumanApprovalConfirmation` defend against API/agent/worker/MCP/provider misuse inside the AgentOS process, not against arbitrary malicious code running in the same Python interpreter or same OS user.
- **Not an OS sandbox:** Approved host verification commands and native coding-agent binaries execute with the current macOS user's OS privileges.
