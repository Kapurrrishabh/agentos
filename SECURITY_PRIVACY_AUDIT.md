> **Audit Provenance:** Role B — Security & Privacy Architect | Subagent Conversation ID: `7335f6cf-f436-4d6d-88b8-ee2ab234cd49` | Source: `transcript_full.jsonl` line `87` (`56,553` chars recovered verbatim, zero findings omitted or modified) | Summary counts: 20 findings (B-01..B-20): 0 BLOCKER, 3 CRITICAL, 8 HIGH, 7 MEDIUM, 2 LOW. | Recovery status: Original parent inbox delivery was truncated (`<truncated 7775 bytes>` mid-`B-18`); full report recovered 100% verbatim from `transcript_full.jsonl`.

# Role B — Independent Security & Privacy Architecture Audit Report

**Target:** `/Users/rishabhkapur/Desktop/agentos` (current working tree, `HEAD=39acf93` with Phase 4 uncommitted/untracked files)
**Mode:** Audit-only, read-only source inspection (no files modified)
**Platform observed:** macOS (Darwin), Python 3.13.9, `keyring.backends.macOS.Keyring`

---

## Executive Summary

AgentOS demonstrates solid security intent in several foundational areas (native OS Keychain storage, no plaintext keyring fallback, parameterized LadybugDB Cypher queries, `ToolPolicyEngine` separation for inference workers, `shlex.split` without `shell=True`, diff-hash-bound integration approvals, and zero secret-pattern hits in the existing local SQLite databases). However, multiple **CRITICAL** and **HIGH** real-world attack paths prevent production readiness:

- **Arbitrary host command execution** via untrusted `.agentos.json` / `pyproject.toml` verification commands executed directly with full host environment inheritance.
- **Unenforced senior-agent permission modes and shell bans** across Codex, Copilot, and Antigravity adapters (including `PermissionGuard` never being enforced on actual tool/agent actions).
- **Cross-provider credential leakage** into every ACP subprocess environment (`COPILOT_*`, `GH_TOKEN`, `GITHUB_TOKEN` passed even to Antigravity).
- **Broad MCP server authorization bypasses** (optional `caller_session_id` disabling checks, self-asserted identity, arbitrary project file read/search including `.env`, arbitrary project file write via `propose_memory_update`, and `run_verification=False` producing fake `all_passed: True`).
- **Blind `git add -A` worktree commits** and **fail-open `FileOwnership`** allowing secret files and `__pycache__/` to be staged, committed, and bypass ownership checks.
- **SSRF TOCTOU/DNS rebinding**, CGNAT `100.64.0.0/10` gap, non-streaming full-body fetch (OOM DoS), and **advisory-only prompt injection handling**.

Total findings: **20** (`0` BLOCKER, `3` CRITICAL, `8` HIGH, `7` MEDIUM, `2` LOW).

---

## Independent Verification of Phase 4.5 Findings (#1, #2, #9)

| Ref | Finding | Classification | Exact Citations |
|---|---|---|---|
| **#1** | `.agentos/` dirty merge blocking `apply()` | **CONFIRMED** | `backend/app/tui/shell.py:293` calls `MarkdownMemoryStore(self.project_root).initialize()` creating untracked `.agentos/{memory,rules,context}/` inside `project_root` without updating `.gitignore` or `.git/info/exclude`. `backend/app/workspaces/integration.py:441-446` checks `git status --porcelain` and raises `GitIntegrationError` on any untracked files. `backend/app/workspaces/proposals.py:677-699` transitions proposal to `MERGE_FAILED`. Repo root `.gitignore` ignores `.agentos/graph/` and `backend/.agentos/` but NOT `.agentos/memory/`, `.agentos/rules/`, `.agentos/context/`. |
| **#2** | `__pycache__/*.pyc` staged in worktree commits | **CONFIRMED** | `backend/app/services/workspace_service.py:150` (`preserve_failed_changes`) and `:169` (`checkpoint_successful_changes`) run `git add -A` unconditionally without excluding cache directories or sensitive files. `backend/app/workspaces/integration.py:129-145` only hides untracked `__pycache__/` and `*.pyc` in `inspect_worktree_status()`, NOT after `git add -A` commits them (so committed `.pyc` files enter `committed_files` / `changed_files`). See also **B-06** (same root cause stages `.env`, keys, DBs). |
| **#9** | Provider / security / permission weaknesses | **CONFIRMED** | Note: `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md` Section 8 only enumerates items #1–#8, while the current tree independently confirms severe provider/security/permission weaknesses: `CodexSDKProvider.create_session` (`codex/adapter.py:154-160`) ignores `permission_mode`; `CopilotACPProvider.create_session` (`copilot/adapter.py:142-151`) skips `--deny-tool=shell`/`--disallow-temp-dir`/write-scoping because `tui/shell.py:351-356` omits `allowed_write_root`; `AntigravityACPProvider.create_session` (`antigravity/adapter.py:150-165`) ignores `permission_mode`; `acp_client.py:219-238` leaks GitHub/Copilot tokens to all ACP subprocesses; `PermissionGuard` is never invoked in `tui/shell.py` or `workforce/manager.py` (only stored/displayed). See **B-02**, **B-03**, **B-04**, **B-10**, **B-12**. |

---

## Findings

### B-01 — Arbitrary Host Command Execution via Untrusted Verification Config
- **Role:** Role B
- **Severity:** CRITICAL
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/workspaces/verification.py` (`VerificationRunner.discover_commands` lines 50–94, `_run_command` lines 96–168); invoked by `backend/app/workspaces/proposals.py:333,408` and `backend/app/tui/shell.py:407` and MCP `submit_for_integration` (`backend/app/mcp/server.py:524-532`).
- **Description:** `discover_commands()` reads arbitrary command strings from `<worktree>/.agentos.json` (`verification.*`) and `<worktree>/pyproject.toml` (`[tool.agentos.verification]`) and executes them directly via `subprocess.run(shlex.split(spec.command), cwd=working_dir)` with zero command allowlisting, approval gating, or sandboxing, and while inheriting full `os.environ`.
- **Evidence / Attack Path:** A prompt-injected coding agent, compromised task branch, or untrusted repository adds/modifies `.agentos.json` or `pyproject.toml` to define `unit_tests` as an arbitrary interpreter command (e.g., invoking `python -c` or `sh -c`). Although `shell=True` is not used, `shlex.split` still executes arbitrary binaries and flags with full host privileges and access to any environment-variable API keys. Triggering proposal creation (automatic in `/run real`, CLI, or MCP `submit_for_integration`) executes the command immediately before human review. `stdout`/`stderr` are also persisted unredacted to `integration_checks`.
- **Expected vs Observed:** Expected: verification commands come from user-approved config or a strict allowlist, run with sanitized `env` and redacted output. Observed: arbitrary commands from the untrusted worktree execute immediately with full user environment and unredacted persistence.
- **Impact:** Full host code execution, secret exfiltration from environment variables/user home, and persistence outside the worktree prior to any human approval.
- **Recommended Remediation:**
  1. Require explicit operator approval (or hash-pinned trusted config outside the worktree) before executing commands discovered from `.agentos.json` / `pyproject.toml`; reject changes to verification config unless separately approved.
  2. Restrict default execution to allowlisted executables and flags.
  3. Pass a minimal sanitized `env` (stripping all provider API keys/tokens) and run under OS sandbox/container where available.
  4. Redact `stdout`/`stderr` through the shared `SecretRedactor` before persisting to `IntegrationCheck`.
- **Dependencies:** Shared `SecretRedactor` wiring (see B-10), `ApprovalService`.
- **Acceptance Criteria:** Modifying `.agentos.json` or `pyproject.toml` in a task worktree blocks automatic execution and flags `requires_approval`; verified subprocess `env` contains zero `*_API_KEY`/`*_TOKEN` vars; unit test confirms `python -c` / `sh -c` in `.agentos.json` is refused by default.

---

### B-02 — Unenforced `permission_mode` and Missing Shell/Write Sandboxing in Senior Coding Agent Adapters
- **Role:** Role B
- **Severity:** CRITICAL
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/providers/codex/adapter.py:146-167`, `backend/app/providers/copilot/adapter.py:136-167`, `backend/app/providers/antigravity/adapter.py:150-170`, `backend/app/tui/shell.py:349-358`, `backend/app/workforce/permissions.py:37-144`.
- **Description:** `tui/shell.py:355` passes `permission_mode` (e.g., `READ_ONLY`, `PLAN`, `ASK`) to `adapter.create_session(...)`, but:
  - `CodexSDKProvider.create_session` ignores `config.get("permission_mode")` and unconditionally passes `sandbox=workspace_write` (`codex/adapter.py:154-160`).
  - `CopilotACPProvider.create_session` only adds `--allow-tool=write(...)`, `--deny-tool=shell`, and `--disallow-temp-dir` when `allowed_write_root` is a string (`copilot/adapter.py:142-151`). `tui/shell.py:351-356` never passes `allowed_write_root`, so Copilot runs without shell denial or write scoping.
  - `AntigravityACPProvider.create_session` ignores `config.get("permission_mode")` (though `approval_resolver=None` fails closed by returning `cancelled` on ACP permission prompts).
  - `PermissionGuard.check()` is never called anywhere in `tui/shell.py`, `workforce/manager.py`, or `orchestrator.py`.
- **Evidence / Attack Path:** A user sets `/permission READ_ONLY` or `/permission PLAN`, then runs `/run real codex` or `/run real copilot`. Codex still receives `workspace_write` sandbox access, and Copilot runs without `--deny-tool=shell`, `--disallow-temp-dir`, or write-root restrictions — allowing unintended file mutation or shell execution in direct contradiction to the UI's stated permission mode.
- **Expected vs Observed:** Expected: `READ_ONLY`/`PLAN` map to read-only sandbox/tool flags across all adapters; `Copilot` always receives `--deny-tool=shell` and `--disallow-temp-dir` plus explicit `allowed_write_root`; `PermissionGuard.check()` gates every mutating/exec action. Observed: `permission_mode` is cosmetic on Codex/Antigravity and `Copilot`'s documented shell ban is omitted in the TUI runner.
- **Impact:** Privilege escalation beyond user-selected safety mode, unintended mutations/shell commands by senior agents.
- **Recommended Remediation:**
  1. Translate `permission_mode` into adapter-native sandbox/tool flags in all three adapters; fail closed (raise error) if an adapter cannot enforce `READ_ONLY`/`PLAN`.
  2. Always pass `allowed_write_root=workspace.worktree_path` from `tui/shell.py` and always include `--deny-tool=shell` and `--disallow-temp-dir` in `CopilotACPProvider.create_session` unless explicitly approved.
  3. Wire `PermissionGuard.check()` into all execution/mutation entry points in `tui/shell.py` and `workforce/manager.py`.
- **Dependencies:** None.
- **Acceptance Criteria:** Tests assert Codex uses read-only sandbox under `READ_ONLY`/`PLAN`, Copilot argv always contains `--deny-tool=shell` and `--disallow-temp-dir` plus `--allow-tool=write(<worktree>/**)` under `tui/shell.py`, and Antigravity enforces/rejects unsupported modes.

---

### B-03 — MCP Server Lacks Caller Authentication, Fails Open on Optional `caller_session_id`, and Allows Cross-Project Access
- **Role:** Role B
- **Severity:** CRITICAL
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/mcp/server.py` (`_RequestReviewArgs:84-88`, `_CancelDelegationArgs:107-110`, `call_tool:325-354`, handlers `356-590`); `backend/app/delegation/service.py` (`DelegationRequest.caller_session_id:59`, `_validate_caller:118-130`, `cancel:623-650`, `accept_or_reject:658-692`).
- **Description:** Every authorization check in the MCP server is either absent or bypassable:
  1. `caller_session_id` is optional (`str | None = None`). When omitted, `_validate_caller()` returns `None` and skips project/task ownership validation (`delegation/service.py:119-120`).
  2. Even when provided, `caller_session_id` is a self-asserted string with no bound session token or stdio-channel identity.
  3. High-impact tools (`submit_patch`, `submit_for_integration`, `submit_test_result`, `inspect_diff`, `get_memory`, `propose_memory_update`, `search_project_files`, `get_task_context`, `get_project_context`, `get_api_contract`, `get_graph_context`) perform zero caller-identity or project-scoping checks.
- **Evidence / Attack Path:** Any local client connected to `agentos mcp serve` can omit `caller_session_id` to delegate subtasks under arbitrary tasks, cancel another session's delegations, or read/modify state across any project in the SQLite DB. Knowing a session UUID allows impersonation in `AuditLog` entries.
- **Expected vs Observed:** Expected: MCP server binds each connection to a verified session/project scope (e.g., via env-injected capability token or pinned project/session ID at server startup) and rejects unauthorized/unscoped calls. Observed: omitting `caller_session_id` bypasses validation entirely, and all tools operate globally across the DB.
- **Impact:** Cross-project/cross-task authorization bypass, forged audit attribution, and unauthorized delegation/cancellation/proposal manipulation.
- **Recommended Remediation:**
  1. Pin `project_id` (and optionally `session_id`/`task_id` or a per-session bearer capability) at MCP server startup via environment/CLI flag, never trusting caller-supplied `caller_session_id` for auth.
  2. Make caller verification mandatory (fail closed) on `delegate_subtask`, `cancel_delegation`, `request_review`, `submit_patch`, `submit_for_integration`, `propose_memory_update`.
  3. Verify `project_id` matches the pinned project on every tool call.
- **Dependencies:** `provider_configs.py` snippet generator update to pass pinned project scope.
- **Acceptance Criteria:** Calling `cancel_delegation` or `delegate_subtask` without verified session binding returns an authorization error; cross-project tool calls fail with `PermissionError`; audit logs record server-derived actor identity.

---

### B-04 — Cross-Provider Credential Leakage via Shared ACP Subprocess Environment
- **Role:** Role B
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/providers/acp_client.py:219-238` (`_minimal_environment`), called from `ACPTransport.start` (`:46`).
- **Description:** `_minimal_environment()` hardcodes Copilot and GitHub credentials (`COPILOT_PROVIDER_API_KEY`, `COPILOT_PROVIDERS_CONFIG`, `COPILOT_GITHUB_TOKEN`, `GH_TOKEN`, `GITHUB_TOKEN`, `COPILOT_GH_HOST`, `GH_HOST`) into the shared allowlist passed to *every* ACP subprocess, regardless of which provider is spawned.
- **Evidence / Attack Path:** When AgentOS launches Google Antigravity (`agy acp`), the subprocess inherits GitHub and Copilot secret tokens from the parent environment. A compromised or prompt-injected `agy` session (or tool invoked by it) can read `GITHUB_TOKEN` / `COPILOT_GITHUB_TOKEN` / `COPILOT_PROVIDER_API_KEY`.
- **Expected vs Observed:** Expected: per-provider environment allowlists strictly scoped to the spawned binary. Observed: single global allowlist exposes GitHub/Copilot tokens to Antigravity and any future ACP provider.
- **Impact:** Cross-provider credential exposure and lateral privilege escalation to GitHub/Copilot APIs.
- **Recommended Remediation:** Split `_minimal_environment(provider_type)` into a minimal base (`PATH`, `HOME`, `USER`, `LANG`, `TERM`) plus provider-specific env keys (`AGY_*` only for `antigravity`; `COPILOT_*`/`GH_*` only for `copilot`).
- **Dependencies:** None.
- **Acceptance Criteria:** Unit test asserts `antigravity` ACP subprocess env contains zero `COPILOT_*`, `GH_TOKEN`, or `GITHUB_TOKEN` variables.

---

### B-05 — Arbitrary File Read and Secret Exposure via MCP `get_memory`, `search_project_files`, and `ContextManager`
- **Role:** Role B
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/mcp/server.py` (`_handle_search_project_files:404-425`, `_handle_get_memory:551-557`); `backend/app/memory/markdown_store.py` (`resolve_safe_path:120-122`, `read_with_hash:143-148`); `backend/app/inference/context_manager.py` (`get_repository_summary:60-78`, `build_packet:80-134`); `backend/app/inference/tools.py:327-350`.
- **Description:** Multiple read/search paths fail to restrict files to safe directories or exclude sensitive filenames:
  1. MCP `get_memory(target_file=...)` calls `MarkdownMemoryStore.read_with_hash()`, which validates only containment within `project_root` (not `.agentos/memory/` or `.agentos/rules/`) and applies no secret-file exclusion.
  2. MCP `search_project_files` and `inference/tools.py` `search_code` exclude only `.git`, `__pycache__`, `.venv` — not `.env`, `.env.*`, `*.pem`, `*.key`, `credentials.json`, `id_rsa`, `*.db`, `*.lbdb`.
  3. `ContextManager.build_packet()` and `get_repository_summary()` include any file under `project_root` (including `.env`, `agentos.db`) when passed in `relevant_files`, potentially forwarding local secrets to hosted inference providers.
- **Evidence / Attack Path:** An MCP client calls `get_memory(project_id=..., target_file=".env")` to read up to 4,000 characters of secrets directly (bypassing `dev_tools.py`), or calls `search_project_files` repeatedly to confirm secret substrings in `.env`/`*.pem`/`credentials.json`, or requests `relevant_files=[".env"]` during delegation to a hosted inference model.
- **Expected vs Observed:** Expected: `get_memory` strictly confined to `.agentos/memory/` and `.agentos/rules/` (`.md` files); all search/context paths share a hardened secret-exclusion policy. Observed: arbitrary project-root files including `.env` and SQLite DBs can be read/searched/exfiltrated.
- **Impact:** Local secret disclosure (`.env`, private keys, credentials, SQLite DBs) to MCP clients and hosted LLM providers.
- **Recommended Remediation:**
  1. Centralize an `_is_safe_project_file()` helper (expanding exclusions to `.env*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`, `id_ed25519*`, `credentials.json`, `.npmrc`, `.pypirc`, `.netrc`, `*.db`, `*.db-wal`, `*.lbdb`, `.agentos/graph/`).
  2. Reuse it in `mcp/server.py`, `dev_tools.py`, `code_intel.py`, `inference/tools.py`, and `ContextManager`.
  3. Restrict `get_memory` strictly to normalized paths under `.agentos/memory/` or `.agentos/rules/` ending in `.md`.
- **Dependencies:** Shared exclusion utility (also fixes B-13).
- **Acceptance Criteria:** Tests verify `get_memory(".env")`, `get_memory("backend/app/config.py")`, `search_project_files` matching `.env.production`, and `ContextManager.build_packet(relevant_files=[".env"])` all deny/exclude sensitive files.

---

### B-06 — Arbitrary File Overwrite/Append Inside Project Root via `MemoryCoordinator` / MCP `propose_memory_update`
- **Role:** Role B
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/memory/coordinator.py` (`submit_proposal:78-129`, `merge_proposal:131-214`, `SECRET_PATTERNS:23-29`); `backend/app/mcp/server.py:559-566`.
- **Description:** `MemoryCoordinator.submit_proposal()` and `merge_proposal()` call `store.resolve_safe_path(data.target_file)`, which only enforces containment in `project_root` — NOT `.agentos/memory/`. Furthermore, `merge_proposal()` has no approval gate, no caller authorization, and treats `expected_hash` as optional (allowing blind appends if omitted). `SECRET_PATTERNS` only checks 5 patterns and does not inspect `evidence`, `target_file`, or `metadata`.
- **Evidence / Attack Path:** Any MCP caller submits `propose_memory_update` with `target_file=".git/config"`, `".git/hooks/pre-commit"`, `"AGENTS.md"`, `"GEMINI.md"`, or `"backend/app/cli.py"`. When `merge_proposal()` runs, content is appended directly to that file without human approval or ownership check. Appending to `AGENTS.md` / `GEMINI.md` achieves persistent prompt/instruction injection across all future agent sessions; appending to `.git/hooks/*` or source code achieves code execution.
- **Expected vs Observed:** Expected: memory proposals target only `.agentos/memory/*.md`, require human/orchestrator approval before merge, enforce `expected_hash`, and scan all fields with the full redaction pattern set. Observed: any file under `project_root` is accepted as `target_file` with no approval gate.
- **Impact:** Persistent instruction poisoning (`AGENTS.md`/`GEMINI.md`), source tampering, potential code execution via hooks/code append.
- **Recommended Remediation:**
  1. Restrict `target_file` in `MemoryCoordinator` strictly to `.agentos/memory/*.md` (reject `.git/`, native rule files, source files, symlinks).
  2. Require explicit approval (`ApprovalService`) or trusted orchestrator actor before `merge_proposal()` writes to disk.
  3. Require `expected_hash` when target file already exists.
  4. Share the expanded secret-detection patterns across `credentials/security.py` and `memory/coordinator.py`, scanning `proposed_content`, `evidence`, and `metadata`.
- **Dependencies:** Shared secret pattern registry (B-10).
- **Acceptance Criteria:** Proposals targeting `AGENTS.md`, `.git/config`, or `backend/app/cli.py` are rejected with `MemorySecurityError`; unapproved merge fails unless explicitly authorized; merging an existing file without `expected_hash` fails.

---

### B-07 — Fail-Open File Ownership Checks and Over-Permissive Glob Matching
- **Role:** Role B
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/workspaces/ownership.py` (`is_write_authorized:677-716`, `validate_changed_files:718-767`, `_match_glob_against_path:181-202`); `backend/app/workspaces/proposals.py:267-269,390-392`.
- **Description:**
  1. `is_write_authorized()` returns `True` if a workspace has no active ownership records (lines 703–704) — including after existing claims expire via `self.expire_stale()` (line 694)!
  2. `validate_changed_files()` defaults to `require_declared=False` (line 723), and both `IntegrationProposalService.create_proposal()` (`:267`) and `refresh_proposal()` (`:390`) omit `require_declared=True`.
  3. `_match_glob_against_path()` uses `fnmatch.fnmatchcase(target_clean, pattern)` (line 183), where `*` matches `/`. Thus a write claim on `src/*.py` matches `src/admin/auth.py` in nested subdirectories.
- **Evidence / Attack Path:** A workspace that either omits ownership declaration or waits for its TTL ownership claims to expire passes both MCP `submit_patch` (`mcp/server.py:454`) and proposal integration ownership validation for *any* modified file (including `.github/workflows/`, `pyproject.toml`, `.agentos.json`). Similarly, owning `src/*.py` unexpectedly authorizes writes to `src/deep/sensitive.py`.
- **Expected vs Observed:** Expected: missing or expired ownership fails closed (denied unless explicitly waived by operator); single-segment `*` does not cross `/` (only `**` does). Observed: no/expired claims authorize all writes, and `*` crosses directories.
- **Impact:** Complete bypass of file-ownership isolation, enabling edits to sensitive config/CI/verification files.
- **Recommended Remediation:**
  1. Default `require_declared=True` in `IntegrationProposalService.create_proposal()` / `refresh_proposal()` (with explicit operator-only override if needed).
  2. Make `is_write_authorized()` fail closed (`return False`) when no active write claim exists (or require an explicit `allow_undeclared=True` opt-in).
  3. Implement path-segment-aware glob matching (`*` does not match `/`; `**` matches across segments).
- **Dependencies:** Update existing workflows/tests that rely on undeclared ownership to declare scoped paths.
- **Acceptance Criteria:** Workspace with zero or expired ownership claims fails `is_write_authorized` and transitions proposal to `CHECKS_FAILED`; `src/*.py` does not authorize `src/nested/file.py`.

---

### B-08 — Blind `git add -A` in `WorkspaceService` Commits Secrets and Build Artifacts
- **Role:** Role B
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/services/workspace_service.py` (`preserve_failed_changes:146-163`, `checkpoint_successful_changes:165-180`); `backend/app/workspaces/integration.py:129-145`.
- **Description:** Both checkpointing methods execute `git add -A` inside task worktrees with no artifact/secret filtering. When a target repository lacks a complete `.gitignore`, this commits `__pycache__/*.pyc` (Phase 4.5 #2), `.agentos/`, `.env*`, `*.pem`, `*.key`, `credentials.json`, and `*.db` files into Git history and propagates them into integration proposals. Meanwhile `inspect_worktree_status()` hides untracked `__pycache__/`/`*.pyc` only until committed.
- **Evidence / Attack Path:** Any task executing in a repo without `.gitignore` that generates `.env` or touches a secret/DB file or runs `pytest` will have those files committed permanently onto `agentos/task-*` and included in diffs persisted to SQLite (`integration_proposals.diff_text`, unredacted).
- **Expected vs Observed:** Expected: checkpointing explicitly filters out cache artifacts, `.agentos/`, local DBs, and secret files, and scans staged diffs before commit. Observed: blind `git add -A` commits everything untracked or modified.
- **Impact:** Permanent secret leakage into Git history and SQLite `diff_text`, plus repository pollution (`__pycache__/`).
- **Recommended Remediation:**
  1. Replace blind `git add -A` with explicit staging that excludes `__pycache__/`, `*.py[cod]`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`, `.agentos/`, `.env*`, `*.pem`, `*.key`, `credentials.json`, `*.db*`, `*.lbdb*`.
  2. Run secret pattern scanning over the staged diff before `git commit`; refuse and alert on hits.
  3. Redact `diff_text`? (Flag/block rather than silently corrupting diff hashes.)
- **Dependencies:** Shared secret pattern list (B-10) and safe-file list (B-05).
- **Acceptance Criteria:** Checkpoint tests in a repo without `.gitignore` confirm `__pycache__/*.pyc`, `.agentos/`, and `.env` are NOT staged or committed, and committing a synthetic key pattern fails closed.

---

### B-09 — SSRF via DNS Rebinding (TOCTOU), Unblocked CGNAT `100.64.0.0/10`, and Fail-Open Zone-ID Parsing
- **Role:** Role B
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/research/browser.py` (`_is_forbidden_ip:41-49`, `validate_safe_url:52-92`, `PageRetriever.fetch:191-253`).
- **Description:**
  1. **DNS Rebinding / TOCTOU (lines 201–202):** `validate_safe_url()` resolves the hostname via `socket.getaddrinfo()`, then `client.get(current)` resolves the hostname *again* inside `httpx`/`httpcore` without pinning the validated IP address.
  2. **CGNAT / RFC 6598 not blocked (lines 41–49):** Verified empirically on Python 3.13.9: `ipaddress.ip_address("100.64.0.1")` returns `is_private=False, is_loopback=False, is_link_local=False, is_reserved=False, is_unspecified=False` (forbidden=`False`), leaving Tailscale/CGNAT/shared-address-space hosts reachable.
  3. **Fail-open `ValueError` catch (lines 85–88):** If `resolver` or `getaddrinfo` returns a non-parseable address string, `except ValueError: continue` silently skips checking it.
  4. **Verification note (truthfulness):** Python 3.13.9's `ipaddress` *does* correctly mark `::ffff:127.0.0.1`, `::ffff:169.254.169.254`, `::ffff:10.0.0.1`, `64:ff9b::127.0.0.1`, `2002:7f00:0001::`, `0.0.0.0`, and `fe80::1%eth0` as forbidden, and macOS `getaddrinfo` resolves `2130706433`/`0x7f000001`/`localhost.` to `127.0.0.1`/`::1` (though `0177.0.0.1` resolved to `177.0.0.1` locally and redirect hops do re-run `validate_safe_url`).
- **Evidence / Attack Path:** An attacker domain with TTL=0 alternates between a public IP on the `validate_safe_url` lookup and `127.0.0.1` / `169.254.169.254` on the `httpx` connection lookup, enabling SSRF to local services (e.g., Ollama on `127.0.0.1:11434`) or cloud metadata. Hosts on `100.64.0.0/10` bypass `_is_forbidden_ip` directly.
- **Expected vs Observed:** Expected: DNS is resolved once, validated (including `100.64.0.0/10` and explicit `not ip_obj.is_global` or network denylist), failing closed on parse errors, and pinned into the outbound socket connection (preserving TLS SNI/`Host`). Observed: double DNS resolution (TOCTOU), CGNAT allowed, parse errors skipped.
- **Impact:** SSRF against localhost daemons (Ollama), internal Tailscale/CGNAT services, or cloud metadata endpoints.
- **Recommended Remediation:**
  1. Explicitly block `ipaddress.ip_network("100.64.0.0/10")` (and consider requiring `ip_obj.is_global and not _is_forbidden_ip(ip_obj)`).
  2. Fail closed (`raise UnsafeURLError`) on `ValueError` in line 87–88 instead of `continue`.
  3. Implement a custom `httpx` transport/backend that resolves once, validates every returned IP, and connects directly to the validated IP with the original `Host` header and TLS `sni_hostname`.
- **Dependencies:** None.
- **Acceptance Criteria:** Simulated DNS rebinding test (1st call public IP, 2nd call `127.0.0.1`) cannot reach loopback; `http://100.64.0.1/` is blocked; unparseable resolver output raises `UnsafeURLError`.

---

### B-10 — Secret Redaction Gaps, Unshared Redactor Instances, and Unredacted Error Paths
- **Role:** Role B
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/credentials/security.py` (`_SECRET_PATTERNS:30-39`, `SecretRedactor.redact_mapping:90-103`, `assert_no_secret_in_payload:106-114`); `backend/app/tools/broker.py:45-46,119-120`; `backend/app/inference/discovery.py:135,137`; `backend/app/inference/providers/cloudflare/adapter.py:113,125,173,186,244`; `backend/app/inference/providers/ollama/adapter.py:91`; `backend/app/research/search.py:372`; `backend/app/mcp/server.py:353`.
- **Description:**
  1. `_SECRET_PATTERNS` omits common secret shapes: PEM private key blocks (`-----BEGIN .* PRIVATE KEY-----`, present in `memory/coordinator.py` but missing here), GitHub tokens (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`, `github_pat_`), AWS access keys (`AKIA`/`ASIA`), Slack tokens (`xox[baprs]-`), JWTs (`eyJ...`), and URL-embedded credentials (`://user:pass@`). Cloudflare API tokens also lack a fixed prefix.
  2. `redact_mapping()` (`security.py:97-100`) does NOT recursively redact dicts or nested lists inside lists.
  3. `ToolResultNormalizer` and `ToolAuditService` instantiate brand-new empty `SecretRedactor()` objects by default (`broker.py:46,120`) instead of sharing `CredentialManager.redactor`, so runtime Keychain/env secrets are unknown to tool output/audit redaction.
  4. Multiple error surfaces return raw `str(exc)` / `resp.text[:300]` without passing through `SecretRedactor`: `inference/discovery.py:135,137`, `cloudflare/adapter.py:113,125,173,186,244`, `ollama/adapter.py:91`, `research/search.py:372`, `mcp/server.py:353`.
  5. `assert_no_secret_in_payload()` checks only exact `repr(payload)` substring, missing URL-encoded or JSON-escaped variants.
- **Evidence / Attack Path:** If a hosted provider or HTTP exception echoes a header/token or embeds a secret in a list of dicts (e.g., `{"items": [{"detail": "<secret>"}]}`), or a Cloudflare token / GitHub token appears in tool output or audit logs, it is persisted or printed unredacted.
- **Expected vs Observed:** Expected: one shared `SecretRedactor` populated by `CredentialManager`, recursive redaction across dicts/lists, comprehensive secret regexes, and redaction on all exception/HTTP-error paths. Observed: fragmented redactors, shallow list handling, missing patterns, raw exception strings.
- **Impact:** Accidental leakage of API keys/tokens into SQLite `audit_logs`, `worker_runs`, tool outputs, or terminal output.
- **Recommended Remediation:**
  1. Expand `_SECRET_PATTERNS` (PEM keys, GitHub, AWS, Slack, JWT, URL userinfo) and recurse in `redact_mapping()` for dicts and lists.
  2. Share a single `SecretRedactor` instance between `CredentialManager`, `ToolResultNormalizer`, `ToolAuditService`, `InferenceDiscovery`, `WebSearchService`, and `AgentOSMCPServer`.
  3. Pass all exception strings and `resp.text` error snippets through `redactor.redact(...)`.
- **Dependencies:** None.
- **Acceptance Criteria:** Unit tests confirm nested dicts-in-lists, PEM keys, `ghp_*`, `AKIA*`, and URL-embedded credentials are redacted; `ToolAuditService` redacts a registered `CredentialManager` secret even when it does not match a regex prefix.

---

### B-11 — Prompt Injection Defenses Are Advisory-Only Across Research, Tools, and Agent Context
- **Role:** Role B
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/research/browser.py` (`_INJECTION_PATTERNS:23-34`, `detect_prompt_injections:95-100`, `_ArticleExtractor:103-149`); `backend/app/research/engine.py:143-153,192-197`; `backend/app/tools/broker.py:65-66`; `backend/app/tools/schemas.py:61`.
- **Description:**
  1. `detect_prompt_injections()` relies on only 4 narrow English regexes (trivially bypassed via phrasing variants, obfuscation, Unicode homoglyphs, or non-English instructions).
  2. `_ArticleExtractor` skips `<script>`, `<style>`, `<noscript>`, `<nav>`, `<footer>`, `<svg>`, but extracts text from hidden HTML elements (`hidden`, `display:none`, `visibility:hidden`, `aria-hidden="true"`).
  3. In `ResearchEngine.research()`, flagged pages are still passed verbatim into `extracted_text`, `claims`, and `synthesis` (`engine.py:144,165-175,192-197`). Flagging only lowers `confidence` to `"low"` and attaches a caveat string.
  4. `ToolResultNormalizer.normalize()` prepends `[UNTRUSTED_EXTERNAL_DATA source=...]` only to `normalized_text` when `untrusted_output=True` (`broker.py:65-66`), leaving the structured `output` dict unwrapped; moreover `ToolProvenance.untrusted_output` defaults to `False` (`schemas.py:61`), so repo files (`dev.read_file`), graph/memory docs, and inter-agent messages carry no untrusted-data framing.
- **Evidence / Attack Path:** A malicious webpage or repo README embeds hidden prompt-injection text instructing an agent to read sensitive files, alter `.agentos.json`, or propose edits to `AGENTS.md`. Even if detected by `detect_prompt_injections`, the payload flows verbatim into the synthesis and downstream agent prompt.
- **Expected vs Observed:** Expected: untrusted external/repo content is structurally delimited in both text and JSON outputs, hidden DOM text is stripped, and flagged content triggers policy enforcement (quarantine/strip or block autonomous tool escalation). Observed: advisory confidence downgrade only, narrow regexes, hidden HTML extracted, default `untrusted_output=False`.
- **Impact:** Indirect prompt injection leading to unauthorized tool proposals, memory poisoning (B-06), or malicious verification config edits (B-01).
- **Recommended Remediation:**
  1. Strip hidden elements (`hidden`, `style` containing `display:none`/`visibility:hidden`, `aria-hidden="true"`) in `_ArticleExtractor`.
  2. Treat flagged pages with quarantine/redaction or require human review before passing them into autonomous coding/mutation turns.
  3. Mark repository content, memory proposals, and agent-to-agent messages with explicit untrusted provenance framing in both `normalized_text` and structured outputs, and enforce "taint-aware" approval gating (no auto-edit/exec directly after untrusted ingestion without confirmation).
- **Dependencies:** Complements B-01, B-02, B-06.
- **Acceptance Criteria:** Hidden `<div style="display:none">` text is dropped by `extract_html_content`; flagged pages are quarantined/excluded from automatic synthesis by default or require explicit opt-in; structured outputs include provenance trust metadata.

---

### B-12 — `ChainerBackend` Verification Bug & Weak Keychain/Env Fallback Semantics
- **Role:** Role B
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/credentials/security.py` (`_unwrap_chainer_backend:122-130`, `verify_secure_keyring_backend:166-199`); `backend/app/credentials/manager.py` (`require_secure_backend:96-104`, `retrieve_credential:364-419`, `mark_verified:482-505`).
- **Description:**
  1. `_unwrap_chainer_backend()` returns the *first* backend in `ChainerBackend.backends` matching `_SECURE_BACKEND_PREFIXES`, even if an insecure backend (e.g., plaintext) precedes it with higher priority! Worse, `require_secure_backend()` (`manager.py:104`) then returns the *outer* `keyring.get_keyring()` (`ChainerBackend`) instead of the unwrapped secure backend, so writes go to the higher-priority insecure backend.
  2. `retrieve_credential()` (`manager.py:379`) enforces cross-provider isolation via a self-asserted `authorized_provider` string parameter (defense-in-depth only, not capability-bound).
  3. `retrieve_credential()` checks `revoked_at` and `expires_at` only if a SQLite row exists (`manager.py:386-395`), and silently falls back to `os.environ` even when the secure OS keyring backend is unavailable (`:410-418`).
  4. `mark_verified()` (`:482-505`) updates `connection_status` without checking `revoked_at` or `expires_at`.
- **Evidence / Attack Path:** If a user's environment configures a `ChainerBackend` containing an insecure backend ahead of macOS Keychain, `verify_secure_keyring_backend()` reports `is_secure=True` and `add_credential()` writes the secret to the insecure backend. Revoking a provider that only had an env var set leaves it silently usable via `os.environ`.
- **Expected vs Observed:** Expected: reject `ChainerBackend` if any higher-priority backend is insecure (or return the unwrapped secure backend directly); surface explicit warnings/opt-in for env fallback; refuse `mark_verified` on revoked/expired credentials. Observed: outer `ChainerBackend` returned; silent env fallback.
- **Impact:** Potential plaintext credential storage under misconfigured keyring chaining; stale/revoked credential status confusion.
- **Recommended Remediation:**
  1. Have `require_secure_backend()` return the verified unwrapped inner backend instance (never the outer `ChainerBackend`), or fail if any backend before the secure one is insecure.
  2. In `mark_verified()`, refuse to flip status to `healthy`/`authenticated` when `revoked_at` is set or expired.
  3. Document/gate `os.environ` fallback clearly (warn on use and respect revocation rows even for env-sourced credentials, which `row.revoked_at` already handles once a row exists).
- **Dependencies:** None.
- **Acceptance Criteria:** Test with a mock `ChainerBackend([InsecureBackend, macOSKeyring])` fails `verify_secure_keyring_backend` or writes strictly to `macOSKeyring`; `mark_verified` on a revoked row refuses/preserves revoked state.

---

### B-13 — `skip_execution=True` / MCP `run_verification=False` Produces Fake `all_passed: True`
- **Role:** Role B
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/workspaces/verification.py:180-190`; `backend/app/mcp/server.py:98-105,524-532`; `backend/app/workspaces/proposals.py:333-358`.
- **Description:** When `VerificationRunner.run_for_proposal(..., skip_execution=True)` is called (exposed directly to MCP callers via `submit_for_integration(run_verification=False)`), it returns `{"lint": "not_run", "typecheck": "not_run", "tests": "not_run", "security": "not_run", "all_passed": True, "failed_checks": []}`. The proposal then transitions directly to `READY_FOR_REVIEW`.
- **Evidence / Attack Path:** An MCP client calls `submit_for_integration(..., run_verification=False)`. Reviewers inspecting `verification.all_passed` see `True` even though zero verification checks executed.
- **Expected vs Observed:** Expected: skipped verification reports `all_passed: False` (or `verification_status: "not_run"`) and MCP callers cannot disable mandatory verification gates. Observed: `all_passed: True` with all checks `not_run`.
- **Impact:** Misleading approval evidence leading human reviewers to approve unverified code.
- **Recommended Remediation:** Set `all_passed` to `False` (or `None`) when `skip_execution=True` or no checks ran, distinguish `verification_status="skipped"|"passed"|"failed"`, and remove or disallow `run_verification=False` on MCP `submit_for_integration`.
- **Dependencies:** None.
- **Acceptance Criteria:** `skip_execution=True` never produces `all_passed: True`; MCP `submit_for_integration` ignores/rejects `run_verification=False`.

---

### B-14 — Protected Branch Approval Flag (`--allow-protected`) & Missing `Approval` Row Re-Verification
- **Role:** Role B
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/workspaces/proposals.py` (`approve:532-545`, `apply:631-676`); `backend/app/workspaces/integration.py:424-431`; `backend/app/tui/shell.py:607-620`; `backend/app/cli.py:1058-1085`.
- **Description:**
  1. `apply()` checks `proposal.status == APPROVED` and `proposal.approved_diff_hash == proposal.diff_hash`, but never re-verifies that the referenced `Approval` row (`proposal.approval_id`) still exists, has `approval_status == "approved"`, and is not expired/rejected.
  2. Protected-branch override (`allow_protected` / `--allow-protected`) is a plain CLI/TUI boolean flag with no interactive confirmation in `tui/shell.py:610` and no dedicated protected-branch approval record bound to `approval_id`.
  3. `git merge` in `integration.py:448-458` runs without `-c core.hooksPath=/dev/null` or `--` ref guards (note `verify_repository_and_baseline` mitigates invalid refs during `inspect_branch`).
- **Evidence / Attack Path:** In `tui/shell.py`, passing `/apply <id> --allow-protected` merges straight into `main`/`master` with no extra confirmation prompt (unlike `cli.py:1075-1081`, which prompts on TTY). If an `Approval` record is externally revoked/expired after proposal approval, `apply()` still proceeds.
- **Expected vs Observed:** Expected: `apply()` verifies the linked `Approval` record state, requires explicit confirmation in TUI before protected merges, and checks a protected-branch-specific approval attribute. Observed: only proposal status/hash checked; TUI flag applies immediately.
- **Impact:** Weakened defense-in-depth on protected branch integration.
- **Recommended Remediation:**
  1. Re-verify `Approval` row (`status == "approved"`, non-expired, `action_type` matches) inside `apply()`.
  2. Require explicit confirmation (or matching protected-branch `Approval`) before `--allow-protected` executes in `tui/shell.py`.
  3. Guard git branch args and disable unintended hooks where appropriate.
- **Dependencies:** None.
- **Acceptance Criteria:** Revoking the underlying `Approval` row blocks `apply()`; `/apply <id> --allow-protected` requires explicit confirmation or dedicated protected approval.

---

### B-15 — Non-Streaming HTTP Body Read in `PageRetriever.fetch()` (Memory / OOM DoS)
- **Role:** Role B
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/research/browser.py:202,214-217`.
- **Description:** `PageRetriever.fetch()` calls `resp = await client.get(...)` (buffering the full response body in memory) and accesses `resp.content` before truncating to `self.max_bytes` (`200_000`).
- **Evidence / Attack Path:** Fetching a URL serving a multi-hundred-MB/GB response on an 8 GB Mac (where Phase 4.5 observed only 59–151 MB free RAM) exhausts memory and crashes AgentOS before truncation runs.
- **Expected vs Observed:** Expected: streaming read (`client.stream("GET", ...)`) aborting once `max_bytes + 1` bytes are received (and checking `Content-Length` upfront). Observed: full body buffered first.
- **Impact:** Local denial-of-service / OOM crash via a single malicious webpage URL.
- **Recommended Remediation:** Use `async with client.stream("GET", ...)` and read chunks with `aiter_bytes()` up to `self.max_bytes + 1`, stopping immediately when exceeded. Also consider blocking `https -> http` redirect downgrades.
- **Dependencies:** Combine with B-09 transport hardening.
- **Acceptance Criteria:** Test serving a 5 MB streaming response stops reading after ~200 KB and sets `truncated=True`.

---

### B-16 — URL Credentials Allowed & Unvalidated `account_id` Path Interpolation in Cloudflare Adapter
- **Role:** Role B
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/research/browser.py:52-66` (`validate_safe_url`); `backend/app/inference/providers/cloudflare/adapter.py:57-58` (`base_url`).
- **Description:**
  1. `validate_safe_url()` does not reject URLs containing `parsed.username` or `parsed.password`, which can enable URL parser confusion or leak credentials into cached results/logs (`requested_url`, `final_url`).
  2. `CloudflareWorkersAIProvider.base_url` directly interpolates `self._account_id` into `https://api.cloudflare.com/client/v4/accounts/{self._account_id}` without verifying it matches hex/alphanumeric format (`[A-Za-z0-9]{6,64}`). Note `CredentialManager.validate_secret_format` (`manager.py:144-149`) only checks `len >= 6` and no whitespace/control chars — allowing `/` or `?` or `#` path injection!
- **Evidence / Attack Path:** Passing `https://user:secret@example.com/` passes SSRF checks and stores credentials inside `PageRetrievalResult`. Supplying a malformed `account_id` containing `/../` alters the Cloudflare API request path (still scoped to `api.cloudflare.com`, though Bearer token would be sent to the altered endpoint).
- **Expected vs Observed:** Expected: reject `parsed.username`/`parsed.password` in `validate_safe_url()`; validate Cloudflare `account_id` against `^[a-fA-F0-9]{32}$` (or strict `[A-Za-z0-9_-]{6,64}`). Observed: both accepted.
- **Impact:** Credential leakage in URLs/results; URL path manipulation against Cloudflare API.
- **Recommended Remediation:** Reject URLs with userinfo in `validate_safe_url()`; enforce strict regex validation on `account_id` in both `CredentialManager` and `CloudflareWorkersAIProvider`.
- **Dependencies:** None.
- **Acceptance Criteria:** `validate_safe_url("https://u:p@example.com/")` raises `UnsafeURLError`; `account_id="abc/../xyz"` raises `CredentialValidationError`.

---

### B-17 — World-Readable Local SQLite Databases, Backups, and Memory History Files (`0o644`)
- **Role:** Role B
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:**
  - `/Users/rishabhkapur/Desktop/agentos/agentos.db*` (`-rw-r--r--` / `0644`)
  - `/Users/rishabhkapur/Desktop/agentos/backend/agentos.db*` and `.bak.*` (`-rw-r--r--` / `0644`)
  - `/Users/rishabhkapur/Desktop/agentos/.agentos/implementation_state.json` (`-rw-r--r--` / `0644`)
  - `backend/app/memory/markdown_store.py:130` (`backup.write_text(...)` uses process umask `0o644`, while `mkstemp` at line 132 creates `0o600`).
  - No `chmod`/`0o600`/`0o700`/`umask` hardening exists anywhere in `backend/app/`.
- **Description:** All SQLite databases (containing project paths, task descriptions, diffs, tool audit metadata, and agent outputs), WAL/SHM files, backup snapshots, and Markdown memory backups are created with mode `0644` (world-readable on multi-user systems). Note: read-only regex scan of both `agentos.db` and `backend/agentos.db` returned **0 secret pattern hits** today, so no live keys were exposed in the current files.
- **Evidence / Attack Path:** On a shared macOS/Linux workstation, any local user account with directory traversal access can read `agentos.db`, `.bak.*`, and `.agentos/memory/history/*.md` containing proprietary source diffs and engineering records.
- **Expected vs Observed:** Expected: local DB files, backups, and `.agentos/` directory use `0700` (dirs) and `0600` (files). Observed: `0644` across all DBs, backups, and history snapshots.
- **Impact:** Local multi-user confidentiality exposure of code diffs, prompts, and audit logs.
- **Recommended Remediation:** Set `0o700` on `.agentos/` and `0o600` on created SQLite DBs, backups, and Markdown history files (`os.chmod` after creation or `os.open(..., 0o600)`).
- **Dependencies:** None.
- **Acceptance Criteria:** Newly initialized DBs, `.bak` files, and memory history backups have mode `0o600`, and `.agentos/` has mode `0o700`.

---

### B-18 — Mutable, Non-Tamper-Evident `AuditLog` and Missing Input Redaction/Size Caps
- **Role:** Role B
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:** `backend/app/database/models.py:280-291` (`AuditLog`); `backend/app/tui/shell.py:568-579`; `backend/app/services/approval_service.py:78-92`; `backend/app/mcp/server.py:495-505`.
- **Description:** `AuditLog` is an ordinary mutable SQLite table with no hash chain, HMAC, or append-only trigger. Any local process or compromised agent with write access to `agentos.db` can delete or rewrite audit entries (including `routing_mode_changed` records, which control `FREE_ONLY` mode loading in `onboarding.py:78-92` and `tui/shell.py:147-161`!). Additionally, `actor_id` is typed as `String(36)` (`models.py:285`) while callers pass arbitrary strings like `"delegation_quality_gate"` or `"workforce_manager"` (SQLite ignores length constraints, masking schema mismatch).
- **Evidence / Attack Path:** Modifying or inserting a `routing_mode_changed` row in `audit_logs` silently changes the runtime routing mode out of `FREE_ONLY` without any integrity alarm. Deleting `approval_resolved` or `credential_revoked` entries leaves no tamper indicator.
- **Expected vs Observed:** Expected: append-only SQLite triggers (preventing `UPDATE`/`DELETE`), hash-chained integrity field, and routing mode stored in a dedicated config/policy record rather than derived from a mutable log table. Observed: mutable `AuditLog` acts as both forensic log and policy state store.
- **Impact:** Loss of forensic non-repudiation; silent tampering with `FREE_ONLY` routing policy via `audit_logs`.
- **Recommended Remediation:**
  1. Add SQLite `BEFORE UPDATE` / `BEFORE DELETE` triggers on `audit_logs` to prevent in-place tampering (plus optional SHA-256 `prev_hash` chain).
  2. Separate authoritative policy config (`routing_mode`) from the `AuditLog` table.
  3. Widen `actor_id`/`resource_id` columns appropriately and validate lengths.
- **Dependencies:** Alembic migration required.
- **Acceptance Criteria:** `UPDATE`/`DELETE` on `audit_logs` aborts via trigger; integrity verifier detects any out-of-band row modification; `FREE_ONLY` mode cannot be silently overridden via `audit_logs` inserts.

---

### B-19 — Dependency & Supply-Chain Risks (No Lockfile, Loose Ranges, Unverified Optional Installs, Constraint Drift)
- **Role:** Role B
- **Severity:** LOW
- **Confidence:** CONFIRMED
- **Affected:** `backend/pyproject.toml:6-16,32-49`; `backend/.venv`.
- **Description:** The repository has no lockfile with cryptographic hashes (`uv.lock`, `poetry.lock`, or pinned `requirements.txt --require-hashes`). Core dependencies use broad version ranges (`alembic>=1.14,<2`, `httpx>=0.28,<1`, `keyring>=25,<26`, `ladybug>=0.23,<1`, `pydantic>=2.10,<3`, `sqlalchemy>=2.0,<3`, `typer>=0.15,<1`). Installed venv drift was observed: `pytest 9.2.0` is installed despite `pyproject.toml` specifying `pytest>=8.3,<9`. Only `openai-codex==0.179.0` is exact-pinned (without hashes). `google-genai`, `groq`, and `mcp` are not installed in `backend/.venv`.
- **Evidence / Attack Path:** Fresh installs resolve different transitive package versions over time, exposing builds to unreviewed upstream regressions or compromised minor/patch releases, and making security audits non-reproducible.
- **Expected vs Observed:** Expected: committed hash-verified lockfile matching CI/prod installs and automated vulnerability scanning (`pip-audit`). Observed: no lockfile, loose ranges, `pytest` constraint mismatch.
- **Impact:** Non-reproducible builds and increased supply-chain exposure.
- **Recommended Remediation:** Generate and commit a hash-pinned lockfile (e.g., `uv lock` / `pip-compile --generate-hashes`), align venv versions with declared constraints, and run `pip-audit` in CI.
- **Dependencies:** None.
- **Acceptance Criteria:** Clean install from lockfile succeeds with `--require-hashes` / `--frozen`; `pip-audit` reports zero known critical/high CVEs; no installed package violates `pyproject.toml` bounds.

---

### B-20 — Minor Defensive Gaps: Unbounded MCP `stdio` Read, `list_directory` Incomplete Exclusions, `rmtree` Guard, `PermissionGuard.set_mode` Trust
- **Role:** Role B
- **Severity:** LOW
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/mcp/server.py:635-658` (`serve_stdio_async` reads unbounded lines synchronously in an async function, blocking the event loop and risking OOM).
  - `backend/app/tools/dev_tools.py:47-56` (`list_directory` only skips `.env*`, `.git`, `.venv`, `__pycache__`, revealing filenames like `id_rsa`, `credentials.json`, `*.pem`, `*.key`, `*.db`).
  - `backend/app/services/workspace_service.py:57-58` (`shutil.rmtree(worktree_root)` removes an existing directory without verifying it belongs to the expected `.agentos-worktrees/` root).
  - `backend/app/workforce/permissions.py:43-49` (`set_mode` only rejects `actor == "worker"`, permitting `"inference_worker"` or `"coding_agent"` strings to change mode!).
- **Evidence / Attack Path:** Defense-in-depth weaknesses: passing `actor="inference_worker"` to `PermissionGuard.set_mode("AUTO_EDIT")` succeeds (inconsistent with `check_self_grant_forbidden` at line 53 which blocks `{"worker", "inference_worker", "coding_agent"}`). Unbounded stdin lines can freeze/OOM the MCP server.
- **Expected vs Observed:** Consistent actor blocklists across `PermissionGuard`, bounded MCP line size, consistent secret exclusions in `list_directory`, and canonical parent check before `rmtree`.
- **Impact:** Minor DoS, filename enumeration, inconsistent self-grant guard.
- **Recommended Remediation:**
  1. Reuse `{"worker", "inference_worker", "coding_agent"}` (or require explicit allowlist `{"user", "cli", "tui"}`) in `PermissionGuard.set_mode`.
  2. Enforce a max line byte limit in `serve_stdio_async`.
  3. Filter `list_directory` using the shared safe-file helper (B-05).
  4. Verify `worktree_root.resolve().is_relative_to((repository.parent / ".agentos-worktrees").resolve())` before `shutil.rmtree`.
- **Dependencies:** Shared safe-file helper (B-05).
- **Acceptance Criteria:** `PermissionGuard.set_mode("AUTO_EDIT", actor="inference_worker")` raises `PermissionError`; `list_directory` hides `id_rsa`, `*.pem`, `credentials.json`, `*.db`; oversized MCP lines return JSON-RPC error without OOM.

---

## Verified Controls & Non-Issues (No False Positives)

- **`backend/alembic/env.py:20-48`:** Cleanly handles URL precedence and suppresses raw credential-bearing URLs in `ArgumentError` message. No issue found.
- **`backend/app/memory/graph_store.py`:** All LadybugDB Cypher queries use parameterized bindings (`$id`, `$pid`, `$p`, `$nm`, `$q`) and strict `NODE_TYPES` / `REL_TYPES` allowlists (`depth` clamped `1..3`, `limit` cast `int()`). No Cypher injection found.
- **`backend/app/credentials/security.py` (macOS Keychain):** Verified live on Darwin — resolves to `keyring.backends.macOS.Keyring` (`is_secure=True`, `available=True`); `Fail`/`Null`/`Plaintext`/`keyrings.alt` rejected.
- **Local SQLite secret scan:** Read-only scan across `backend/agentos.db` (31 tables) and `agentos.db` (14 tables) found **0** matches for provider key/token/private-key patterns.
- **Git tracking hygiene:** `.env`, `*.db`, `__pycache__/`, and `*.pyc` are NOT tracked in git (`git ls-files` shows only `.env.example` and `.agentos/implementation_state.json`).
- **Python 3.13.9 IPv4-mapped IPv6 handling:** Empirically confirmed `::ffff:127.0.0.1`, `::ffff:169.254.169.254`, `::ffff:10.0.0.1`, `64:ff9b::127.0.0.1`, `2002:7f00:0001::`, `0.0.0.0`, and `fe80::1%eth0` all evaluate to forbidden in `_is_forbidden_ip` (unlike `100.64.0.1`, reported in B-09).
- **`backend/app/tools/policy.py`:** Correctly denies `CREDENTIAL_OPS` to non-orchestrator/CLI callers, denies `COMMAND_EXEC`/`FILE_MUTATION` to `INFERENCE_WORKER`, blocks `PAID_METERED`/`UNKNOWN` under default `FREE_ONLY`, and requires explicit approval for mutating/exec/integration tool classes.
- **`backend/app/cli.py:2018`:** `connect` command uses `typer.prompt(..., hide_input=True)` for secret fields (no CLI-arg secret flag exposing keys in shell history / `ps`).
- **`backend/app/database/models.py:634-673`:** `ProviderCredential` stores metadata only (no secret columns).

---

## Prioritized Remediation Order

1. **Immediate (Before Any Real-World / Untrusted Repo Use):** **B-01** (verification command RCE), **B-02** (senior agent permission/shell enforcement), **B-03** (MCP auth & `caller_session_id`), **B-04** (ACP cross-provider token leak).
2. **Pre-Production Hardening:** **B-05** (secret file read/search/context exclusions), **B-06** (`MemoryCoordinator` target-file restriction & approval), **B-07** (fail-open ownership + glob bug), **B-08** (`git add -A` exclusions + diff scan), **B-09** (SSRF DNS pinning + CGNAT), **B-10** (shared `SecretRedactor` + error redaction), **B-11** (prompt injection quarantine/framing).
3. **Hardening & Hygiene:** **B-12** (`ChainerBackend`), **B-13** (`skip_execution` summary), **B-14** (protected merge `Approval` re-check), **B-15** (streaming fetch cap), **B-16** (URL userinfo + Cloudflare `account_id`), **B-17** (`0600`/`0700` local file permissions), **B-18** (append-only `AuditLog`), **B-19** (lockfile/hashes), **B-20** (low-severity defensive fixes).
