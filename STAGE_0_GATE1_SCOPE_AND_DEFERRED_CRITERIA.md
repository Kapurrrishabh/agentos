# AgentOS — Stage 0 vs. Gate 1 Scope & Deferred Criteria

> **Honest Gate Accounting:** Stage 0 completion does **not** equal full Gate 1 closure or production readiness. This document explicitly separates: (1) Stage 0 P0 criteria implemented here, (2) Gate 1 criteria satisfied by Stage 0, and (3) Gate 1 / roadmap criteria intentionally deferred to Stages 1, 2, and 3.

---

## 1. Stage 0 P0 Criteria (Implemented & Automated-Verified; Pending External Review)

| ID | Criterion | Evidence |
|---|---|---|
| `CON-01` / `B-01` | Verification commands fail closed, require explicit human TTY confirmation bound to exact command/repo/config/cwd/scope, single deadline, mixed-outcome fail-closed aggregation, fresh persisted DB checks blocking stale-session execution after cross-session revocation | `verification.py`, `verification_approval.py`, `test_stage0_2_verification_runner_security.py` (107 passed), `test_stage0_complete_security.py` (46 passed) |
| `CON-02` / `B-02`, `D-01`, `A-10`, `C-18` | `READ_ONLY`, `PLAN`, `ASK`, `AUTO_EDIT` enforced across Codex SDK, Antigravity ACP, Copilot ACP; human-only `PermissionGuard.set_mode()` allowlist; TUI `/run real` governance, canonical task state transitions, ownership checks, redaction | `permissions.py`, `codex/adapter.py`, `antigravity/adapter.py`, `copilot/adapter.py`, `tui/shell.py`, `test_stage0_complete_security.py` |
| `CON-03` / `B-03`, `B-20` (MCP) | OS Keychain-backed cryptographic MCP capability auth (`Decision 4`), non-secret `AGENTOS_MCP_CREDENTIAL_REF` config refs, immutable `MCPClientContext`, per-tool scopes on all 21 tools, cross-project isolation, byte-bounded stdio reader | `mcp/auth.py`, `mcp/provider_configs.py`, `mcp/server.py`, `cli.py`, `test_stage0_complete_security.py` |
| `CON-10` / `B-04`, `B-05`, `B-06`, `B-10`, `B-20` | Profile-specific `SubprocessEnvSanitizer` isolation (verified in real child subprocesses), `SafeFilePolicy` enforced across `get_memory`, `search_project_files`, `ContextManager`, `SharedDevToolService`, and `MemoryCoordinator` (`.agentos/memory/**` + fail-closed `expected_hash` + secret blocking), shared `SecretRedactor` | `env_policy.py`, `file_policy.py`, `redaction.py`, `acp_client.py`, `context_manager.py`, `dev_tools.py`, `memory/coordinator.py`, `test_stage0_complete_security.py` |
| `CON-11` / `B-07`, `B-08`, `C-06`, `E-08` | Fail-closed `FileOwnershipManager` (zero claims = deny, `require_declared=True` default, segment-aware globs), selective Git staging + staged-diff secret scan with rollback replacing blind `git add -A` in both `preserve_failed_changes()` and `checkpoint_successful_changes()` | `ownership.py`, `workspace_service.py`, `proposals.py`, `test_stage0_complete_security.py` |

---

## 2. Gate 1 Criteria Satisfied by Stage 0 (Pending External Acceptance)

- **G1-01 (Verification execution safety):** Untrusted repo verification configs cannot execute commands without explicit, hash-bound, non-revoked human approval (`CON-01`). *(Reminder: native execution is not an OS sandbox.)*
- **G1-02 (Provider permission mode fidelity):** Coding-agent adapters enforce declared `READ_ONLY` / `PLAN` / `ASK` / `AUTO_EDIT` modes and reject unauthorized mode elevation (`CON-02`).
- **G1-03 (MCP authentication & isolation):** Stdio MCP tool calls require valid Keychain-backed project-scoped capabilities, per-tool scopes, and bounded frame parsing (`CON-03`).
- **G1-04 (Subprocess secret env isolation):** Provider and verification child processes receive only profile-allowlisted environment variables (`CON-10` / `B-04`).
- **G1-05 (Filesystem, memory, ownership & Git staging boundaries):** Sensitive files, symlinks, traversals, cache/state artifacts, unowned edits, and secret-bearing files are blocked across MCP, `ContextManager`, `SharedDevToolService`, `MemoryCoordinator`, `FileOwnershipManager`, and `WorkspaceService` (`CON-10`, `CON-11`).

---

## 3. Gate 1 & Production Criteria Explicitly Deferred (NOT Implemented in Stage 0)

| Item | Reference | Target Stage | Reason Deferred |
|---|---|---|---|
| **Canonical `AppPaths` & DB path consolidation** | Stage 1 / Decision 1 | **Stage 1** | Requires `agentos db import --source <path>` UX, backup/conflict workflow, and packaging updates outside Stage 0 scope |
| **Alembic schema migrations / append-only `AuditLog`** | `B-18` | **Stage 1 / 2** | Stage 0 strictly prohibited new Alembic migrations and live `backend/agentos.db` changes |
| **Relocation of `.agentos/` generated state & memory projections to `~/Library/Application Support/AgentOS/projects/<project_id>/`** | Decision 2 | **Stage 2** | Stage 0 protects existing `.agentos/memory/**` boundaries in-place; relocation belongs to Stage 2 |
| **Persistent `PolicyConfig` / durable human policy settings** | `D-12` | **Stage 2** | Requires schema/config persistence design and CLI policy management |
| **SSRF protection, DNS/IP pinning, prompt-injection hardening for web/research/browser tools** | `CON-12` | **Stage 3** | Network/research tool fabric hardening belongs to Stage 3 |
| **P2 hardening & long-tail reliability / UX items** | `CON-23`, Decision 3 (`prompt_toolkit`) | **Stage 2 / 3** | Non-P0 operational polish and interactive terminal upgrade |
| **Real cross-provider & live Ollama end-to-end acceptance runs** | `test_milestone4_real_provider.py`, `test_milestone6_inference.py` | **Opt-in / Stage 3+** | Deferred due to local memory pressure and Stage 0 zero-live-provider rule |
| **OS-level sandboxing (container / Seatbelt / VM)** | Architecture baseline | **Future / Deferred** | Native macOS local-first architecture explicitly discloses that approved host commands run with user OS privileges |

---

## 4. Explicit Stop Condition

- **Stage 1 has NOT been started.**
- **No commit, push, merge, branch change, or live DB migration was executed.**
- **Ready for independent external review** of the final working tree, `stage_0_complete.diff`, and the three Stage 0 reports.
