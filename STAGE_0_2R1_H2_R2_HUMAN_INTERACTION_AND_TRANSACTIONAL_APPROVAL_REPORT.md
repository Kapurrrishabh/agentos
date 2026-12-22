# AgentOS — Stage 0.2R1-H2-R2: Human Interaction Integrity and Transactional Approval Safety Report

**Implementation status:** **PASS (all automated checks green) — awaiting independent external review (NOT self-certified as externally accepted).**

---

## 1. Root Cause of R2-01 (Programmatic Response Injection)

`prompt_verification_approval()` accepted caller-supplied `input_fn` and `output_fn`, and `display_native_privilege_warning()` accepted `output_fn`. The CLI also passed `output_fn=console.print`. Even though `_has_interactive_terminal()` verified both `sys.stdin.isatty()` and `sys.stdout.isatty()`, a caller could pass an `input_fn` returning `"yes"` automatically and an `output_fn` suppressing the warning — causing a valid `HumanApprovalConfirmation` capability to be issued without the human seeing the warning/command or typing confirmation on the checked terminal streams.

---

## 2. Root Cause of R2-02 (Concurrent Approval State-Transition Race)

`VerificationApprovalService.grant_approval()`, `deny_approval()`, `revoke_approval()`, `expire_stale()`, and lazy expiry inside `validate_for_execution()` used separate ORM read-modify-write sequences (`db.get()` followed by `approval.status = ...` and `db.commit()`). A grant could load a `PENDING` record, a second session could commit `REVOKED`/`DENIED`/`EXPIRED`, and the stale grant could subsequently write `APPROVED` over the committed state. `backend/app/database/models.py` has no `version_id_col` or `with_for_update()` optimistic-locking mechanism.

---

## 3. Complete Production Call-Site Audit

Searched `backend/app` (excluding `__pycache__` and `tests`):

| Symbol | File & Location | Status |
|---|---|---|
| `display_native_privilege_warning()` | [verification_approval.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification_approval.py) | Refactored: zero parameters; writes directly to `sys.stdout` and flushes |
| `prompt_verification_approval(approval)` | [verification_approval.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification_approval.py) | Refactored: single `approval` parameter; zero `input_fn`/`output_fn`/`is_tty` |
| `prompt_verification_approval(record)` | [cli.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/cli.py#L1888) | Updated: removed `output_fn=console.print` |
| `prompt_verification_approval(pending)` | [verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification.py#L916) | Verified: already calls shared prompt with no callbacks |
| `AgentOSTerminal.run_loop(input_fn=...)` | [shell.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tui/shell.py#L883) | Unrelated interactive TUI REPL loop (NOT a verification-approval entry point); left untouched |

Post-edit check across `backend/app` confirmed the **only** calls matching `prompt_verification_approval(... input_fn|output_fn ...)` are the two negative `pytest.raises(TypeError)` assertions inside `test_programmatic_prompt_call_cannot_supply_automatic_yes` (`test_stage0_2_verification_runner_security.py:2879,2881`).

---

## 4. New Input / Output Architecture (R2-01)

- `display_native_privilege_warning()` writes `f"WARNING: {NATIVE_PRIVILEGE_WARNING}\n"` directly via `sys.stdout.write()` and calls `sys.stdout.flush()`.
- `prompt_verification_approval(approval)` accepts **only** `approval`:
  1. Verifies `_has_interactive_terminal()` (both `sys.stdin.isatty()` and `sys.stdout.isatty()` return `True`; fails closed on missing method or exception).
  2. Writes warning, approval ID, canonical repository root, canonical working directory, canonical executable path, redacted argv preview, config SHA-256, scopes, expiry, and `Approve this exact command for execution? [y/N]: ` directly to `sys.stdout.write()`.
  3. Calls `sys.stdout.flush()` strictly before reading input.
  4. Catches any output/flush exception and returns `None`.
  5. Reads response via `sys.stdin.readline()`.
  6. Catches `EOFError`, `KeyboardInterrupt`, `OSError`, `ValueError`, or any exception and returns `None`.
  7. Rejects non-string, empty string (EOF), or any value whose `.strip().lower()` is not in `{"y", "yes"}`.
  8. Issues `HumanApprovalConfirmation` only after the checked terminal read completes with an affirmative answer.

---

## 5. Checked Terminal-Stream Behavior

- The exact same `sys.stdin` and `sys.stdout` objects whose `isatty()` methods are checked by `_has_interactive_terminal()` are used for writing the warning/details, flushing, and reading the human answer.
- A separate Rich `Console`, callback, or caller-supplied stream cannot redirect or suppress the warning.
- Output write/flush failure prevents `sys.stdin.readline()` from ever being called and never registers a capability.
- Input EOF, `EOFError`, `KeyboardInterrupt`, or `OSError` never registers a capability.

---

## 6. Conditional Database Transition Algorithm (R2-02)

All approval status writes in [verification_approval.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification_approval.py) now use explicit SQLAlchemy `update(VerificationCommandApproval).where(...).values(...).execution_options(synchronize_session=False)` with `result.rowcount == 1` verification:

| Method | SQL `WHERE` Predicate | On `rowcount != 1` |
|---|---|---|
| `grant_approval()` | `id == approval_id`, `approval_kind == APPROVAL_KIND`, `status == 'PENDING'`, `expires_at > ts` | `rollback()` + `expire_all()`, reload actual persisted row, never restore consumed capability, never write grant audit, raise `VerificationApprovalError` with accurate `reason_code` (`REVOKED` / `DENIED` / `EXPIRED`) |
| `deny_approval()` | `id == approval_id`, `approval_kind == APPROVAL_KIND`, `status == 'PENDING'` | `rollback()` + `expire_all()`, reload actual row, raise `VerificationApprovalError` |
| `revoke_approval()` | `id == approval_id`, `approval_kind == APPROVAL_KIND`, `status IN ('PENDING', 'APPROVED')` | `rollback()` + `expire_all()`, reload actual row; raise if missing, else return current row without modifying state or writing revoke audit |
| `_expire_if_eligible()` *(used by `expire_stale()` and `validate_for_execution()`)* | `id == approval_id`, `approval_kind == APPROVAL_KIND`, `status IN ('PENDING', 'APPROVED')`, `expires_at <= ts` | `rollback()`/`expire_all()` if `commit=True`, return `False` without writing expiry audit |

No global Python lock wraps database calls; enforcement operates at the SQL row-predicate level across independent SQLAlchemy sessions and connections.

---

## 7. Race-Test Schedules and Outcomes

All R2-02 tests use file-backed disposable SQLite databases with `connect_args={"check_same_thread": False, "timeout": 10}` and separate SQLAlchemy `Session`s per actor/thread (`expire_on_commit=False` on stale-reader sessions to keep the stale ORM identity map intact while releasing SQLite's read lock):

1. `test_stale_grant_cannot_overwrite_concurrent_revoke` — PASSED: `s1` holds stale `PENDING`, `s2` commits `REVOKED`, `s1.grant_approval()` hits `rowcount == 0`, raises `REASON_APPROVAL_REVOKED`, DB remains `REVOKED`, 0 grant audits.
2. `test_stale_grant_cannot_overwrite_concurrent_deny` — PASSED: `s1` holds stale `PENDING`, `s2` commits `DENIED`, `s1.grant_approval()` hits `rowcount == 0`, raises `REASON_APPROVAL_DENIED`, DB remains `DENIED`, 0 grant audits.
3. `test_concurrent_grant_and_revoke_preserves_valid_terminal_order` — PASSED (both deterministic `threading.Event` interleavings):
   - *Interleaving A (revoke commits before grant UPDATE):* outcomes `{"revoke": "REVOKED", "grant": "APPROVAL_REVOKED"}`, final status `REVOKED`, 0 grant audits.
   - *Interleaving B (grant commits before revoke runs):* outcomes `{"grant": "GRANTED", "revoke": "REVOKED"}`, final status `REVOKED`, 1 grant audit + 1 revoke audit.
4. `test_expiry_transition_cannot_be_overwritten_by_stale_grant` — PASSED: `s2` expires record via `expire_stale(now=now+3600)`, `s1` attempts stale grant with earlier `now` → `rowcount == 0`, raises `REASON_APPROVAL_EXPIRED`, DB remains `EXPIRED`, 0 grant audits.
5. `test_failed_conditional_grant_has_no_success_audit_event` — PASSED: 0 `verification_approval_granted` rows after failed conditional UPDATE.
6. `test_successful_grant_and_audit_are_transactionally_consistent` — PASSED: injected `RuntimeError` during `db.commit()` rolls back both `APPROVED` and audit event (neither persisted); fresh confirmation commits both atomically (1 `APPROVED`, 1 grant audit).
7. `test_revoke_after_successful_grant_remains_supported` — PASSED: `APPROVED` transitions to `REVOKED` with both `verification_approval_granted` and `verification_approval_revoked` audit rows.

---

## 8. Audit Transaction Behavior

Every successful conditional state transition adds its `AuditLog` entry **after** confirming `result.rowcount == 1` and **before** `self.db.commit()`, so status change and audit entry commit or roll back atomically within the same database transaction. If `rowcount != 1`, the session rolls back immediately and no success audit row is added.

---

## 9. Exact Files Changed and Diff Artifacts

### Modified in Stage 0.2R1-H2-R2
- [verification_approval.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification_approval.py) — Removed `input_fn`/`output_fn` from `prompt_verification_approval()` and `display_native_privilege_warning()`; added direct `sys.stdout.write`/`flush` + `sys.stdin.readline`; added `_expire_if_eligible()` and conditional SQL `UPDATE` + `rowcount` checks in `grant_approval()`, `deny_approval()`, `revoke_approval()`, `expire_stale()`, and `validate_for_execution()`.
- [cli.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/cli.py#L1888) — Removed `output_fn=console.print` from `prompt_verification_approval(record)`.
- [test_stage0_2_verification_runner_security.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_2_verification_runner_security.py) — Added `_FakeTerminalStream`, updated all prompt/CLI callers to patch checked streams, added `REASON_APPROVAL_DENIED` import, and added all 17 mandatory R2-01 + R2-02 tests (**107 total**).
- [test_milestone5_integration.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_milestone5_integration.py) — Updated fake TTY stream helper to provide `readline`, `write`, `flush`.
- [test_milestone9_verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_milestone9_verification.py) — Updated both fake TTY stream helpers.
- [test_final_e2e_acceptance.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_final_e2e_acceptance.py) — Updated fake TTY stream helper.
- [test_v3_final_e2e.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_v3_final_e2e.py) — Updated fake TTY stream helper.
- [STAGE_0_2R1_H2_R2_HUMAN_INTERACTION_AND_TRANSACTIONAL_APPROVAL_REPORT.md](file:///Users/rishabhkapur/Desktop/agentos/STAGE_0_2R1_H2_R2_HUMAN_INTERACTION_AND_TRANSACTIONAL_APPROVAL_REPORT.md) — This report.

### Unchanged in R2 (Preserved Authoritative Files)
- [backend/app/workspaces/`__init__.py`](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/__init__.py) *(modified in H1/H2; unchanged in H2-R2; `backend/app/__init__.py` unmodified)*
- [verification.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/verification.py) *(R2 timeout & R3 aggregation preserved unchanged)*
- [models.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/database/models.py) *(unchanged in H2-R2)*
- [proposals.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/workspaces/proposals.py) *(unchanged in H2-R2)*

### Complete Captured Diff Artifacts
- **Stage 0.2/R1/H1/H2/R2 scoped diff (2,081 lines):** [stage_0_2r1_h2_r2.diff](file:///Users/rishabhkapur/.gemini/antigravity/brain/440e2dc0-570e-49ce-964d-3144b1ce5614/stage_0_2r1_h2_r2.diff)
- **Full working-tree diff (2,846 lines):** [full_working_tree.diff](file:///Users/rishabhkapur/.gemini/antigravity/brain/440e2dc0-570e-49ce-964d-3144b1ce5614/full_working_tree.diff)

---

## 10. Test Commands and Exact Results

All commands executed from `/Users/rishabhkapur/Desktop/agentos/backend`:

| Command | Exit Code | Result |
|---|---|---|
| `.venv/bin/pytest -v -ra app/tests/test_stage0_2_verification_runner_security.py -k "prompt_signature or checked_stdin or checked_stdout or flushes_warning or output_write_fails or input_read_fails or automatic_yes or non_tty_streams or declined_or_invalid or stale_grant or concurrent_grant_and_revoke or expiry_transition or failed_conditional_grant or transactionally_consistent or revoke_after_successful_grant"` | `0` | `17 passed, 90 deselected in 1.51s` |
| `.venv/bin/pytest -q -ra app/tests/test_stage0_2_verification_runner_security.py` | `0` | `107 passed in 14.56s` |
| `.venv/bin/pytest -q -ra app/tests/test_alembic_database_url.py app/tests/test_approval_service.py app/tests/test_milestone5_integration.py app/tests/test_milestone9_verification.py app/tests/test_milestone10_tui.py app/tests/test_final_e2e_acceptance.py app/tests/test_v3_final_e2e.py` | `0` | `18 passed in 15.45s` |
| `.venv/bin/pytest -ra` | `0` | `365 passed, 2 skipped in 37.61s` |

Skipped tests (opt-in real-provider tests):
- `app/tests/test_milestone4_real_provider.py:27` — `Set AGENTOS_REAL_M4_TEST=1 to run disposable real-provider DAG tests`
- `app/tests/test_milestone6_inference.py:655` — `Set AGENTOS_REAL_M6_OLLAMA_TEST=1 to run a real local Ollama gemma3:1b smoke test`

*(On the first Ruff run before adding one missing import, `F821 Undefined name REASON_APPROVAL_DENIED` appeared in `test_stage0_2_verification_runner_security.py:3034`; adding that import resolved it and all subsequent runs above exited `0`.)*

---

## 11. Ruff and `git diff --check` Results

| Command | Exit Code | Result |
|---|---|---|
| `.venv/bin/ruff check app/workspaces/ app/cli.py app/tests/` | `0` | `All checks passed!` |
| `git diff --check -- backend/app/workspaces/ backend/app/cli.py backend/app/database/models.py backend/app/tests/` | `0` | Clean (no whitespace/conflict errors) |

---

## 12. R1 / R2 / R3 / H2 Regression Evidence

- **R1 & H1:** Warning-before-prompt ordering, `--yes` non-bypass, default actor `"cli"` non-authority, human-actor validation, and CLI/Runner consistency all pass inside `107 passed`.
- **H2:** Identity-based `HumanApprovalConfirmation(eq=False)`, `WeakKeyDictionary` GC reclamation, 8-thread atomic consumption, 6-session concurrent grant, copy/deepcopy/pickle denial, and both-stream TTY enforcement all pass untouched.
- **R2 (execution deadline):** Single monotonic deadline, concurrent stream/wait draining, `_BoundedOutputCollector` 1 MiB cap, process-group descendant termination, and cancellation cleanup all pass untouched.
- **R3 (aggregation):** `_CommandOutcome`, explicit `executed` flag, mixed `PASSED`/`SKIPPED` and `PASSED`/`BLOCKED` fail-closed aggregation, proposal blocker merge rejection, and `run_verification=False` bypass all pass untouched.

---

## 13. Remaining Limitations

1. **In-process Python limit:** Python-level stream checks, sentinels, and weak-reference registries cannot defend against arbitrary malicious code running in the same Python process or under the same OS user.
2. **Not an OS-level sandbox:** Approved native verification commands continue to execute with current macOS user OS privileges.
3. **Same-user PTY spoofing & TOCTOU:** A hostile same-user process can allocate a pseudo-terminal (`pty`), and existing TOCTOU exposure between validation and `execve()` remains.
4. **Live DB migration deferred:** `backend/agentos.db` remains at revision `a7b5c2d4e608` (31 tables) until a backed-up migration is approved.

---

## 14. Git and Live Database Safeguards (Before == After)

| Check | Baseline | Final |
|---|---|---|
| Branch | `main` | `main` |
| `HEAD` | `39acf93f35f25e9ccad4f5f6379704a0fe559c34` | `39acf93f35f25e9ccad4f5f6379704a0fe559c34` |
| Rescue branch `rescue/phase45-accidental-commit` | `e157fd06c1a41d65db34badbbb3c516ebbe4164d` | `e157fd06c1a41d65db34badbbb3c516ebbe4164d` |
| Migrations in `backend/alembic/versions/` | `11` | `11` |
| `backend/agentos.db` SHA-256 (`mode=ro`) | `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` | `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` |
| Table count | `31` | `31` |
| `alembic_version` | `a7b5c2d4e608` | `a7b5c2d4e608` |
| `PRAGMA integrity_check` | `ok` | `ok` |

No commits, pushes, merges, resets, rebases, stashes, cleans, or branch changes were performed. No paid provider or inference usage occurred. **Stage 0.3 was NOT started.**

---

## 15. Honest Implementation Status

- **Implementation checks:** **PASS** (all mandatory R2-01 and R2-02 tests, complete Stage 0.2 module, related modules, Ruff, `git diff --check`, full backend suite, and Git/DB safeguards exited `0`).
- **External acceptance:** **NOT self-certified — stopped and awaiting independent external review.**
