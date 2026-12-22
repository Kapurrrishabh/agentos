# AgentOS — Stage 0.2R1-H1: Human Approval Authority Hardening Report

**Status:** **Implemented and verified — awaiting independent external review (NOT self-certified as accepted).**

---

## 1. Original Finding and Root Cause

- **Finding:** A non-interactive process could approve verification-command execution through `agentos verification-approvals approve <id> --yes` using the default actor `"cli"`, without an actual interactive human confirmation.
- **Root cause:** When `--yes` was supplied, the CLI displayed `NATIVE_PRIVILEGE_WARNING` but bypassed `prompt_verification_approval()`, calling `VerificationApprovalService.grant_approval()` directly with `actor_type="human_cli"` and default `approved_by="cli"`. Because `"cli"` passed the `_NON_HUMAN_ACTORS` blacklist, a warning disclosure plus a user-controlled actor string sufficed to grant authorization.

---

## 2. Why Actor Strings Were Not Sufficient Proof of Human Authorization

Actor strings (`approved_by="cli"`, `approved_by="alice"`, `actor_type="human_cli"`) are caller-supplied metadata, not proof of an interactive human decision. Extending a blacklist of disallowed names cannot prevent a non-interactive caller from picking any non-blacklisted string (such as `"cli"` or `"alice"`). Stage 0.2R1-H1 separates:
1. Warning disclosure (`display_native_privilege_warning()`).
2. Approval request creation (`request_approval()`).
3. Interactive human confirmation (`prompt_verification_approval()` issuing an in-process capability).
4. Authorization grant (`grant_approval()` requiring and consuming that capability).

---

## 3. Confirmation Capability Design

Implemented in [verification_approval.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification_approval.py#L28-L88):

- Module-private sentinel `_CONFIRMATION_SENTINEL: object = object()`
- In-process one-time-use registry `_CONSUMED_CONFIRMATION_IDS: set[str] = set()`
- Frozen, non-serializable dataclass `HumanApprovalConfirmation`:
  - `approval_id: str` — exact approval ID bound to this confirmation
  - `_marker: object = field(repr=False, compare=False)` — must be `_CONFIRMATION_SENTINEL` by identity (`is`)
  - `_token_id: str = field(repr=False)` — random 128-bit hex token (`secrets.token_hex(16)`) for one-time-use tracking
  - No credentials, raw command arguments, or sensitive configuration
  - `__getstate__()` and `__reduce__()` raise `TypeError("HumanApprovalConfirmation is not serializable.")`
  - Never serialized or persisted to SQLite
- Helpers:
  - `_issue_human_confirmation(approval_id)`
  - `_validate_human_confirmation(confirmation, approval_id)` — verifies type, sentinel identity, exact `approval_id`, non-empty token ID, and unconsumed status
  - `_consume_human_confirmation(confirmation)` — records `_token_id` in `_CONSUMED_CONFIRMATION_IDS`

Exported in [`__init__.py`](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/__init__.py#L32-L47) alongside `display_native_privilege_warning` and `prompt_verification_approval`.

---

## 4. Exact Capability Creation and Validation Sequence

### Capability Creation (`prompt_verification_approval()`)
1. Check `tty = sys.stdin.isatty() if is_tty is None else is_tty`. If `not tty`, return `None` without issuing a capability.
2. Call `display_native_privilege_warning(output_fn=out)` once.
3. Display `Verification Command Execution Approval Required` and redacted command details (`Approval ID`, `Repository`, `Working dir`, `Executable`, `Command`, `Config SHA256`, `Scopes`, `Expires at`).
4. Prompt `"Approve this exact command for execution? [y/N]: "` (default No; return `None` on `EOFError` or `KeyboardInterrupt`).
5. If `answer.strip().lower() not in {"y", "yes"}`, return `None`.
6. Return `_issue_human_confirmation(approval.id)`.

### Validation & Grant (`VerificationApprovalService.grant_approval()`)
Signature: `grant_approval(approval_id, *, approved_by, confirmation=None, actor_type="human_cli", now=None)`

1. Validate capability via `_validate_human_confirmation(confirmation, approval_id)`. (Missing, `None`, forged, wrong-type, mismatched `approval_id`, or previously consumed capabilities raise `VerificationApprovalError`.)
2. Verify `actor_type in {"human", "human_cli", "human_tui", "user"}`.
3. Verify `approved_by` is a non-empty string not in `_NON_HUMAN_ACTORS`.
4. Load `VerificationCommandApproval` and verify `approval_kind == "verification_command_execution"`.
5. Verify `status == "PENDING"`.
6. Verify `_as_utc(expires_at) > ts` (otherwise mark `EXPIRED`, audit, commit, raise `VerificationApprovalError`).
7. Consume the capability via `_consume_human_confirmation(validated_confirmation)`.
8. Transition to `APPROVED`, persist `approved_by`, `approved_at`, emit `verification_approval_granted` audit log, commit, and refresh.

---

## 5. Updated CLI Behaviour (With and Without `--yes`)

In authoritative [cli.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/cli.py#L1851-L1906):

- Added `_is_interactive_approval_terminal()` returning `True` only when both `sys.stdin.isatty()` and `console.is_terminal` are `True`.
- `--yes` help text updated to:
  `"--yes acknowledges the approval request but does not bypass interactive human confirmation."`
- Both with and without `--yes`:
  1. Resolve approval record; exit `1` if missing.
  2. Verify `_is_interactive_approval_terminal()`; if `False`, print clear denial explaining interactive human confirmation in an attached TTY is required and non-interactive approval (including `--yes`) is not permitted, exit `1`, leave `PENDING`, write zero grant audit rows.
  3. Call `prompt_verification_approval(record, output_fn=console.print)` regardless of `--yes` (warning appears exactly once before approval details and prompt).
  4. If `confirmation is None`, print `"Approval NOT granted (default No or non-TTY)."`, exit `1`, leave `PENDING`.
  5. Pass `confirmation=confirmation` to `svc.grant_approval(...)`.
  6. Treat `--actor` as an audit/display label only; retain rejection of invalid labels (`system`, `agent`, `worker`, etc.).

---

## 6. Every Production `grant_approval()` Caller

Verified via `grep -rn "grant_approval(" backend/app/ --exclude-dir=tests`:

| File | Location | How Confirmation Capability Is Obtained |
|---|---|---|
| [verification_approval.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification_approval.py#L328) | Definition | Validates & consumes capability from caller |
| [cli.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/cli.py#L1898) | `verification_approvals_approve()` | Checks `_is_interactive_approval_terminal()`, then calls `prompt_verification_approval(record, output_fn=console.print)` |
| [verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification.py#L918) | `VerificationRunner._run_command()` | Only when `interactive_tty and human_actor`, calls `prompt_verification_approval(pending)` and grants only if `confirmation is not None` |

No other production `grant_approval()` callers exist in `backend/app/`.

---

## 7. All Ten New H1 Regression Tests and Outcomes

All 10 required tests added to [test_stage0_2_verification_runner_security.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_2_verification_runner_security.py) **PASSED**:

1. `test_approval_cli_yes_without_tty_does_not_grant` — PASSED *(Scenario A: `--yes`, default actor `"cli"`, no TTY → exit non-zero, denial message mentions interactive human confirmation, `PENDING`, 0 grant audits)*
2. `test_approval_cli_yes_still_requires_interactive_confirmation` — PASSED *(Scenario C with `--yes`: TTY + empty Enter → `["warning", "approval_details", "prompt"]`, 1 warning, exit non-zero, `PENDING`, 0 grant audits)*
3. `test_approval_cli_yes_grants_only_after_explicit_tty_confirmation` — PASSED *(Scenario D with `--yes`: TTY + `"y"` → exact order `["warning", "approval_details", "prompt", "confirmation_issued", "grant"]`, 1 warning, `APPROVED`, 1 grant audit)*
4. `test_approval_cli_default_actor_does_not_establish_human_authorization` — PASSED *(default actor `"cli"` denied non-interactively and when TTY declines)*
5. `test_approval_cli_actor_label_cannot_bypass_confirmation` — PASSED *(Scenario B: `--actor alice --yes` without TTY → exit non-zero, `PENDING`, 0 grant audits)*
6. `test_grant_approval_rejects_missing_confirmation_capability` — PASSED *(Scenario E: missing and `None` confirmation raise `VerificationApprovalError`, `PENDING`, 0 grant audits)*
7. `test_grant_approval_rejects_confirmation_for_different_approval` — PASSED *(Scenario F: confirmation for A rejected when granting B; both stay `PENDING`)*
8. `test_grant_approval_rejects_forged_confirmation_capability` — PASSED *(forged `HumanApprovalConfirmation`, dict, str, bool rejected; `pickle.dumps(real_conf)` raises `TypeError`)*
9. `test_confirmation_capability_cannot_be_reused` — PASSED *(one-time-use enforced on both `_validate_human_confirmation` and `grant_approval`)*
10. `test_verification_runner_does_not_grant_without_interactive_confirmation` — PASSED *(Scenario G: `interactive_tty=False` and `interactive_tty=True` with non-TTY stdin both return `SKIPPED`, `executed=False`, `all_passed=False`, sentinel uncreated, `PENDING`)*

---

## 8. Existing Stage 0.2 and Stage 0.2R1 Tests Still Passing

- All 61 prior Stage 0.2 + Stage 0.2R1 tests (including all R2 deadline/process-group/cleanup tests and all R3 mixed-outcome/proposal-blocker tests) continue to pass inside `test_stage0_2_verification_runner_security.py` (**71 passed total**).
- Existing test helpers in [test_milestone5_integration.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_milestone5_integration.py), [test_milestone9_verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_milestone9_verification.py), [test_final_e2e_acceptance.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_final_e2e_acceptance.py), and [test_v3_final_e2e.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_v3_final_e2e.py) were updated to obtain confirmation capabilities via `prompt_verification_approval(..., is_tty=True, input_fn=lambda _p: "y", output_fn=lambda _s: None)` with no programmatic bypass.

---

## 9. Ruff, Targeted, and Full Suite Results

All commands executed from `/Users/rishabhkapur/Desktop/agentos/backend`:

| Command | Exit Code | Result |
|---|---|---|
| `.venv/bin/ruff check app/workspaces/ app/cli.py app/tests/` | `0` | `All checks passed!` |
| `.venv/bin/pytest -q -ra app/tests/test_stage0_2_verification_runner_security.py -k "approval_cli or grant_approval or confirmation or verification_runner_does_not_grant"` | `0` | `15 passed, 56 deselected in 1.38s` |
| `.venv/bin/pytest -q -ra app/tests/test_stage0_2_verification_runner_security.py` | `0` | `71 passed in 12.18s` |
| `.venv/bin/pytest -q -ra app/tests/test_alembic_database_url.py app/tests/test_approval_service.py app/tests/test_milestone5_integration.py app/tests/test_milestone9_verification.py app/tests/test_milestone10_tui.py app/tests/test_final_e2e_acceptance.py app/tests/test_v3_final_e2e.py` | `0` | `18 passed in 14.32s` |
| `.venv/bin/pytest -ra` | `0` | `329 passed, 2 skipped in 33.30s` |

Skipped tests (expected opt-in real-provider tests):
- `app/tests/test_milestone4_real_provider.py:27` — `Set AGENTOS_REAL_M4_TEST=1 to run disposable real-provider DAG tests`
- `app/tests/test_milestone6_inference.py:655` — `Set AGENTOS_REAL_M6_OLLAMA_TEST=1 to run a real local Ollama gemma3:1b smoke test`

---

## 10. Exact Changed Files and Functions (Stage 0.2R1-H1)

| File | Changed Functions / Classes |
|---|---|
| [verification_approval.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification_approval.py) | Added `_CONFIRMATION_SENTINEL`, `_CONSUMED_CONFIRMATION_IDS`, `HumanApprovalConfirmation`, `_issue_human_confirmation()`, `_validate_human_confirmation()`, `_consume_human_confirmation()`; modified `prompt_verification_approval()` and `VerificationApprovalService.grant_approval()` |
| [`__init__.py`](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/__init__.py) | Exported `HumanApprovalConfirmation` in imports and `__all__` *(authoritative workspace `__init__.py`)* |
| [cli.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/cli.py) | Added `import sys`, `_is_interactive_approval_terminal()`; modified `verification_approvals_approve()` *(single authoritative `backend/app/cli.py`)* |
| [verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification.py) | Modified `VerificationRunner._run_command()` lines 915–928 to pass prompt-issued capability (R2 & R3 untouched) |
| [test_stage0_2_verification_runner_security.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_2_verification_runner_security.py) | Updated `_approve_cmd()`, `test_verification_approval_requires_explicit_human_grant()`, `test_tty_confirmation_defaults_to_no()`, 4 R1 CLI tests; added 10 H1 regression tests |
| [test_milestone5_integration.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_milestone5_integration.py) | Updated `_approve_ver_cmd()` to obtain capability from `prompt_verification_approval()` |
| [test_milestone9_verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_milestone9_verification.py) | Updated 2 `grant_approval()` test calls to obtain capability from `prompt_verification_approval()` |
| [test_final_e2e_acceptance.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_final_e2e_acceptance.py) | Updated `grant_approval()` test call to obtain capability from `prompt_verification_approval()` |
| [test_v3_final_e2e.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_v3_final_e2e.py) | Updated `grant_approval()` test call to obtain capability from `prompt_verification_approval()` |
| [STAGE_0_2R1_H1_HUMAN_APPROVAL_HARDENING_REPORT.md](file:///Users/rishabhkapur/Desktop/agentos/STAGE_0_2R1_H1_HUMAN_APPROVAL_HARDENING_REPORT.md) | This report |

No new database migrations were introduced (`backend/alembic/versions/` still contains the exact 11 migration files ending at `b8c6d3e5f709_add_verification_command_approvals.py`).

---

## 11. Before / After Git Evidence

| Field | Before Stage 0.2R1-H1 | After Stage 0.2R1-H1 |
|---|---|---|
| Branch | `main` | `main` |
| `HEAD` | `39acf93f35f25e9ccad4f5f6379704a0fe559c34` | `39acf93f35f25e9ccad4f5f6379704a0fe559c34` |
| Rescue branch `rescue/phase45-accidental-commit` | `e157fd06c1a41d65db34badbbb3c516ebbe4164d` | `e157fd06c1a41d65db34badbbb3c516ebbe4164d` |

No commits, pushes, merges, resets, rebases, stashes, cleans, or branch deletions were performed.

---

## 12. Before / After Read-Only Live Database Evidence

Inspected `backend/agentos.db` via `sqlite3.connect("file:backend/agentos.db?mode=ro", uri=True)`:

| Check | Before Stage 0.2R1-H1 | After Stage 0.2R1-H1 |
|---|---|---|
| SHA-256 | `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` | `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` |
| Table count | `31` | `31` |
| `alembic_version` | `a7b5c2d4e608` | `a7b5c2d4e608` |
| `PRAGMA integrity_check` | `ok` | `ok` |

---

## 13. Remaining Limitations

1. **In-process Python capability limit:** `HumanApprovalConfirmation` and `_CONFIRMATION_SENTINEL` are application-level controls only. They do **not** protect against arbitrary malicious code executing inside the same Python process or under the same macOS OS user account.
2. **TTY spoofing via PTY:** A local program under the same OS user could allocate a pseudo-terminal (`pty`) and send `"y\n"`; interactive TTY gating protects against accidental/non-interactive CLI automation (`--yes` from pipelines/agents), not a hostile same-user process.
3. **No OS-level sandboxing & existing TOCTOU:** Approved verification commands still run with current macOS user OS privileges without OS sandboxing, and TOCTOU remains between validation and `execve()`.
4. **Live database revision:** `backend/agentos.db` remains at `a7b5c2d4e608` until an explicit backed-up migration is performed.

---

## 14. Preservation & Stop Confirmation

- **R2 (single monotonic deadline, concurrent stream/wait tasks, `_BoundedOutputCollector`, process-group bounded cleanup, cancellation safety) and R3 (`_CommandOutcome`, explicit `executed` flag, fail-closed aggregation, proposal blocker semantics, `run_verification=False` bypass) were preserved intact.**
- **Authoritative artifacts submitted:** [verification_approval.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification_approval.py), [verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification.py), [cli.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/cli.py) (single authoritative repository copy), and [`__init__.py`](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/__init__.py).
- **Stage 0.3 was NOT started.**
- **Neither Stage 0.2, Stage 0.2R1, nor Stage 0.2R1-H1 is self-certified as accepted.** Stopped for independent external review.
