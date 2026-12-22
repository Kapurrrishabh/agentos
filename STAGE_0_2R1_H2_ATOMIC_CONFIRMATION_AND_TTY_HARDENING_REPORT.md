# AgentOS — Stage 0.2R1-H2: Atomic Confirmation and TTY Hardening Report

**Implementation check status:** **PASS (all automated checks green) — awaiting independent external review (NOT self-certified as externally accepted).**

---

## 1. Executive Summary

Stage 0.2R1-H2 closes the remaining H1 human-approval boundary weaknesses without modifying Stage 0.2R1 R2/R3 implementations, introducing database migrations, or touching live `backend/agentos.db`:

1. Replaced the unbounded `_CONSUMED_CONFIRMATION_IDS` set and separate validate-then-consume sequence with a lock-protected `weakref.WeakKeyDictionary` registry (`_ISSUED_CONFIRMATIONS`) and identity-based (`eq=False`), non-copyable, non-serializable `HumanApprovalConfirmation` capabilities consumed in a single atomic operation (`_consume_human_confirmation_atomic()`).
2. Removed the caller-controlled `is_tty` override from `prompt_verification_approval()` and enforced real, fail-closed checks on **both** `sys.stdin.isatty()` and `sys.stdout.isatty()` through one shared `_has_interactive_terminal()` helper used identically by `prompt_verification_approval()`, CLI `verification-approvals approve`, and `VerificationRunner._run_command()`.
3. Added all 19 mandatory H2 regression tests (including real `threading.Barrier` + `ThreadPoolExecutor` concurrency tests with separate SQLAlchemy `Session`s per thread, `WeakKeyDictionary` GC reclamation proof, and all `(stdin, stdout)` TTY combinations) — bringing `test_stage0_2_verification_runner_security.py` to **90 passed** and the full backend suite to **348 passed, 2 skipped**.

---

## 2. Findings Addressed and Root Causes

| Finding | Summary | Root Cause | Resolution |
|---|---|---|---|
| **H2-01** | Non-atomic capability consumption & unbounded retained token set | Separate `_validate_human_confirmation()` + `_consume_human_confirmation()` over global `_CONSUMED_CONFIRMATION_IDS: set[str]` | Replaced with `threading.Lock`-protected `weakref.WeakKeyDictionary[HumanApprovalConfirmation, bool]` and single atomic `_consume_human_confirmation_atomic()` |
| **H2-02** | Incomplete TTY verification & caller-controlled override | `prompt_verification_approval()` checked only `sys.stdin.isatty()` and allowed `is_tty=True` override; CLI had a separate `_is_interactive_approval_terminal()` check | Removed `is_tty` parameter entirely; added shared fail-closed `_has_interactive_terminal()` requiring BOTH `sys.stdin.isatty()` and `sys.stdout.isatty()` |
| **H2-03** | Incomplete regression coverage | Missing concurrent consumption, concurrent multi-session grant, GC reclamation, stdout-not-TTY, exception-in-isatty, and Runner override tests | Added all 19 mandatory H2 regression tests |
| **H2-04** | Incomplete artifact identification | H1 review needed authoritative `backend/app/workspaces/__init__.py` (not `backend/app/__init__.py`) and `backend/app/tests/test_final_e2e_acceptance.py` clearly identified | Explicitly linked all authoritative modified files and captured full Git diff to [stage_0_2r1_h2.diff](file:///Users/rishabhkapur/.gemini/antigravity/brain/440e2dc0-570e-49ce-964d-3144b1ce5614/stage_0_2r1_h2.diff) |

---

## 3. Before / After Design

| Concern | Before (H1) | After (H2) |
|---|---|---|
| Capability equality | Value-based dataclass with `_token_id` | Identity-based (`@dataclass(frozen=True, eq=False)`), no `_token_id` |
| Copy / serialize | `__getstate__`/`__reduce__` blocked pickling; `copy` not explicitly blocked | `__copy__`, `__deepcopy__`, `__getstate__`, `__reduce__` all raise `TypeError` |
| Registry | Unbounded global `set[str]` of consumed token IDs | `threading.Lock`-protected `weakref.WeakKeyDictionary[HumanApprovalConfirmation, bool]` |
| Consumption | Separate validate then consume (race window) | Single atomic `_consume_human_confirmation_atomic()` under `_CONFIRMATION_REGISTRY_LOCK` |
| `grant_approval()` order | Validated capability before loading approval/actor | Validates `approval_id`, `actor_type`, `approved_by`, loads approval, checks `PENDING` and expiry, **then** atomically validates binding + consumes capability, then transitions + audits + commits (fail closed if commit fails) |
| TTY check | `prompt_verification_approval(..., is_tty=...)` checked stdin only; CLI had separate helper | Shared `_has_interactive_terminal()` requires BOTH `sys.stdin.isatty()` and `sys.stdout.isatty()`, fails closed on missing method or exception, zero `is_tty` override |
| Reason codes | Generic `VerificationApprovalError` messages | `VerificationApprovalError.reason_code` with `INTERACTIVE_TERMINAL_REQUIRED`, `INVALID_HUMAN_CONFIRMATION`, `HUMAN_CONFIRMATION_ALREADY_CONSUMED`, `APPROVAL_EXPIRED` |

---

## 4. Capability Lifecycle Explanation

1. **Issuance (`_issue_human_confirmation`):** Called solely at the end of `prompt_verification_approval()` after `_has_interactive_terminal()` returns `True`, `NATIVE_PRIVILEGE_WARNING` and redacted command details are displayed, and the user answers `"y"`/`"yes"`. Creates a fresh `HumanApprovalConfirmation(approval_id=..., _marker=_CONFIRMATION_SENTINEL)` and registers `_ISSUED_CONFIRMATIONS[confirmation] = False` under `_CONFIRMATION_REGISTRY_LOCK`.
2. **Atomic Validation & Consumption (`_consume_human_confirmation_atomic`):** Rejects non-`HumanApprovalConfirmation`, wrong `_marker`, or mismatched `approval_id` with `INVALID_HUMAN_CONFIRMATION`. Then, under `_CONFIRMATION_REGISTRY_LOCK`, reads `_ISSUED_CONFIRMATIONS.get(confirmation)`: `None` → `INVALID_HUMAN_CONFIRMATION`; `True` → `HUMAN_CONFIRMATION_ALREADY_CONSUMED`; `False` → atomically transitions to `True` and returns.
3. **Failure handling:** If database commit raises after consumption, the capability stays `True` (consumed) and is never restored; a fresh interactive human confirmation is required.

---

## 5. Atomicity and Concurrency Guarantees

- Every mutation and lookup of `_ISSUED_CONFIRMATIONS` holds `_CONFIRMATION_REGISTRY_LOCK`.
- Verified with **two real concurrency tests** using `threading.Barrier` + `ThreadPoolExecutor`:
  - `test_confirmation_capability_consumption_is_atomic_under_concurrency`: 8 synchronized threads race on `_consume_human_confirmation_atomic()`; **1** returns `"CONSUMED"`, **7** raise `HUMAN_CONFIRMATION_ALREADY_CONSUMED`.
  - `test_only_one_concurrent_grant_and_audit_event_succeeds`: 6 synchronized threads each open an independent SQLAlchemy `Session` against a file-backed disposable SQLite DB; **1** thread returns `"GRANTED"`, **5** raise `VerificationApprovalError`, approval status is `APPROVED`, and `AuditLog` contains exactly **1** `verification_approval_granted` row.

---

## 6. Registry Cleanup Behavior

- `_ISSUED_CONFIRMATIONS` is a `weakref.WeakKeyDictionary[HumanApprovalConfirmation, bool]`.
- Because `HumanApprovalConfirmation` uses `eq=False` and supports weak references (no `__slots__` disabling weakrefs), entries are reclaimed automatically once caller references disappear and GC runs.
- Verified by `test_confirmation_registry_releases_collected_capabilities`: issuing 50 unused + 50 consumed capabilities in a nested helper scope and calling `gc.collect()` returns `len(_ISSUED_CONFIRMATIONS) <= baseline`.

---

## 7. TTY Enforcement Behavior

Shared fail-closed helper `_has_interactive_terminal()` ([verification_approval.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification_approval.py#L120-L129)):
- Checks `callable(getattr(sys.stdin, "isatty", None))` and `callable(getattr(sys.stdout, "isatty", None))`.
- Returns `bool(stdin_fn()) and bool(stdout_fn())`.
- Catches exceptions and returns `False` (fail closed).
- Verified with zero occurrences of `is_tty=` anywhere in `backend/app/`.

---

## 8. CLI and VerificationRunner Consistency

- **CLI ([cli.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/cli.py#L1852-L1902)):** Removed `_is_interactive_approval_terminal()` and unused `import sys`. Calls shared `_has_interactive_terminal()`; on failure prints denial with `INTERACTIVE_TERMINAL_REQUIRED` and exits `1` without touching DB state. Calls `prompt_verification_approval(record, output_fn=console.print)` regardless of `--yes`.
- **VerificationRunner ([verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification.py#L915-L945)):** Calls `prompt_verification_approval(pending)` only when `interactive_tty and human_actor`; `interactive_tty=False` never prompts, and `interactive_tty=True` cannot override `_has_interactive_terminal()` when stdin or stdout is not a TTY.

---

## 9. Exact Changed Files (Authoritative Working Tree)

### Modified in Stage 0.2R1-H2
- [verification_approval.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification_approval.py) — Atomic weakref registry, `HumanApprovalConfirmation(eq=False)` non-copyable/non-serializable, `VerificationApprovalError.reason_code`, `_consume_human_confirmation_atomic()`, `_has_interactive_terminal()`, removed `is_tty` from `prompt_verification_approval()`, updated `grant_approval()` ordering.
- [cli.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/cli.py) — Removed `_is_interactive_approval_terminal()` and unused `import sys`; switched to shared `_has_interactive_terminal()` and `REASON_INTERACTIVE_TERMINAL_REQUIRED`.
- [backend/app/workspaces/__init__.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/__init__.py) *(NOT `backend/app/__init__.py`, which is unmodified)* — Exported `REASON_HUMAN_CONFIRMATION_ALREADY_CONSUMED`, `REASON_INTERACTIVE_TERMINAL_REQUIRED`, `REASON_INVALID_HUMAN_CONFIRMATION`.
- [test_stage0_2_verification_runner_security.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_2_verification_runner_security.py) — Updated callers to patch real `va_module.sys` streams instead of removed `is_tty=True`, wrapped long lines, fixed rich-wrapped output assertion in `test_approval_cli_yes_without_tty_does_not_grant`, and added all 19 mandatory H2 tests (**90 total**).
- [test_milestone5_integration.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_milestone5_integration.py) — Removed `is_tty=True`; patched `va_module.sys` with both stdin & stdout TTYs.
- [test_milestone9_verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_milestone9_verification.py) — Removed `is_tty=True`; patched `va_module.sys` with both stdin & stdout TTYs.
- [test_final_e2e_acceptance.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_final_e2e_acceptance.py) *(confirmed modified in H1 and H2)* — Removed `is_tty=True`; patched `va_module.sys` with both stdin & stdout TTYs.
- [test_v3_final_e2e.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_v3_final_e2e.py) — Removed `is_tty=True`; patched `va_module.sys` with both stdin & stdout TTYs.
- [STAGE_0_2R1_H2_ATOMIC_CONFIRMATION_AND_TTY_HARDENING_REPORT.md](file:///Users/rishabhkapur/Desktop/agentos/STAGE_0_2R1_H2_ATOMIC_CONFIRMATION_AND_TTY_HARDENING_REPORT.md) — This report.

### Unchanged in H2 (Preserved from Stage 0.2 / 0.2R1 / H1)
- [verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification.py) — Already called `prompt_verification_approval(pending)` without `is_tty`; R2 & R3 untouched.
- [proposals.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/proposals.py) — Untouched.
- [models.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/database/models.py) — Untouched.
- [b8c6d3e5f709_add_verification_command_approvals.py](file:///Users/rishabhkapur/Desktop/agentos/backend/alembic/versions/b8c6d3e5f709_add_verification_command_approvals.py) — Untouched (11 total migrations).
- [stage_0_2r1_h2.diff](file:///Users/rishabhkapur/.gemini/antigravity/brain/440e2dc0-570e-49ce-964d-3144b1ce5614/stage_0_2r1_h2.diff) — Full captured Git diff (2,081 lines) across all Stage 0.2/R1/H1/H2 workspace, CLI, model, and updated test files.

---

## 10. Exact Tests Added (19 Mandatory H2 Tests — All PASSED)

1. `test_confirmation_capability_is_registered_only_when_issued`
2. `test_confirmation_capability_cannot_be_forged_or_copied`
3. `test_confirmation_capability_is_single_use_sequentially`
4. `test_confirmation_capability_consumption_is_atomic_under_concurrency`
5. `test_confirmation_registry_releases_collected_capabilities`
6. `test_confirmation_capability_is_bound_to_approval_id`
7. `test_confirmation_capability_cannot_grant_expired_or_revoked_approval`
8. `test_failed_grant_does_not_restore_consumed_capability`
9. `test_only_one_concurrent_grant_and_audit_event_succeeds`
10. `test_prompt_refuses_when_stdin_is_not_tty`
11. `test_prompt_refuses_when_stdout_is_not_tty`
12. `test_prompt_requires_both_stdin_and_stdout_tty`
13. `test_prompt_fails_closed_when_tty_check_raises`
14. `test_prompt_does_not_issue_capability_without_both_ttys`
15. `test_prompt_issues_capability_only_after_affirmative_response_on_tty`
16. `test_verification_runner_does_not_prompt_when_stdout_is_not_tty`
17. `test_verification_runner_interactive_tty_flag_cannot_override_real_tty`
18. `test_cli_approval_requires_both_ttys_even_with_yes`
19. `test_cli_non_interactive_approval_leaves_database_unchanged`

---

## 11. Test Commands and Full Results

All executed from `/Users/rishabhkapur/Desktop/agentos/backend`:

| Command | Exit Code | Result |
|---|---|---|
| `.venv/bin/pytest -v -ra app/tests/test_stage0_2_verification_runner_security.py -k "confirmation_capability or confirmation_registry or concurrent_grant or test_prompt_ or does_not_prompt_when_stdout or cannot_override_real_tty or requires_both_ttys or leaves_database_unchanged"` | `0` | `21 passed, 69 deselected in 2.01s` |
| `.venv/bin/pytest -q -ra app/tests/test_stage0_2_verification_runner_security.py` | `0` | `90 passed in 13.73s` |
| `.venv/bin/pytest -q -ra app/tests/test_alembic_database_url.py app/tests/test_approval_service.py app/tests/test_milestone5_integration.py app/tests/test_milestone9_verification.py app/tests/test_milestone10_tui.py app/tests/test_final_e2e_acceptance.py app/tests/test_v3_final_e2e.py` | `0` | `18 passed in 15.34s` |
| `.venv/bin/pytest -ra` | `0` | `348 passed, 2 skipped in 36.72s` |

Skipped tests (opt-in real-provider tests):
- `app/tests/test_milestone4_real_provider.py:27` — `Set AGENTOS_REAL_M4_TEST=1 to run disposable real-provider DAG tests`
- `app/tests/test_milestone6_inference.py:655` — `Set AGENTOS_REAL_M6_OLLAMA_TEST=1 to run a real local Ollama gemma3:1b smoke test`

*(During the initial run before adjusting one Rich-wrapped line assertion in `test_approval_cli_yes_without_tty_does_not_grant`, `test_stage0_2_verification_runner_security.py` reported `1 failed, 89 passed` and the full suite reported `1 failed, 347 passed, 2 skipped`. Normalizing whitespace and asserting `REASON_INTERACTIVE_TERMINAL_REQUIRED` fixed it; all subsequent runs above exited `0`.)*

---

## 12. Ruff Results

| Command | Exit Code | Result |
|---|---|---|
| `.venv/bin/ruff check app/workspaces/ app/cli.py app/tests/` | `0` | `All checks passed!` |

*(8 unused `SimpleNamespace` imports in `test_stage0_2_verification_runner_security.py` caught on the first run were removed via `ruff check --fix`.)*

---

## 13. Existing R1/R2/R3 Regression Evidence

- **R1:** All warning-ordering, interactive-confirmation, declined-default-No, human-actor-enforcement, and `--yes` non-bypass tests passed inside the `90 passed` Stage 0.2 module.
- **R2:** Shared monotonic deadline, concurrent stream/wait draining, `_BoundedOutputCollector` 1 MiB cap, process-group descendant termination, and cancellation-safe cleanup tests all passed untouched.
- **R3:** `_CommandOutcome`, explicit `executed` flag, mixed `PASSED`/`SKIPPED` and `PASSED`/`BLOCKED` fail-closed aggregation, proposal blocker merge rejection, and `run_verification=False` bypass tests all passed untouched.

---

## 14. Remaining Limitations and Residual Risks

1. **In-process Python limit:** In-process capabilities (`_CONFIRMATION_SENTINEL`, `_ISSUED_CONFIRMATIONS`) cannot defend against arbitrary malicious Python code executing in the same interpreter process or against a privileged process running under the same OS user.
2. **Not an OS sandbox:** Approved native verification commands continue to execute with the current macOS user's OS privileges.
3. **Same-user PTY spoofing & TOCTOU:** A hostile same-user process could allocate a PTY to satisfy `isatty()`, and existing TOCTOU exposure between validation and `execve()` remains.
4. **Live DB migration deferred:** `backend/agentos.db` remains at revision `a7b5c2d4e608` (31 tables) until a backed-up migration is approved.

---

## 15. Final Git and Database State

| Check | Before H2 | After H2 |
|---|---|---|
| Branch | `main` | `main` |
| `HEAD` | `39acf93f35f25e9ccad4f5f6379704a0fe559c34` | `39acf93f35f25e9ccad4f5f6379704a0fe559c34` |
| Rescue branch `rescue/phase45-accidental-commit` | `e157fd06c1a41d65db34badbbb3c516ebbe4164d` | `e157fd06c1a41d65db34badbbb3c516ebbe4164d` |
| Migrations in `backend/alembic/versions/` | `11` | `11` |
| `backend/agentos.db` SHA-256 (`mode=ro`) | `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` | `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` |
| Table count | `31` | `31` |
| `alembic_version` | `a7b5c2d4e608` | `a7b5c2d4e608` |
| `PRAGMA integrity_check` | `ok` | `ok` |

No commits, pushes, merges, resets, rebases, stashes, cleans, or branch changes were performed. Zero `is_tty=` overrides and zero references to old non-atomic helpers remain in `backend/app/`.

---

## 16. Acceptance Status

- **Implementation checks:** **PASS** (all targeted tests, Stage 0.2 module, related modules, Ruff, full backend suite, and Git/DB safeguards passed with exit code `0`).
- **Stage 0.3:** **NOT started.**
- **External acceptance:** **Awaiting independent external review (NOT self-certified as accepted).**
