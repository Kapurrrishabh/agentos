# Project State

## Current state (2026-12-24, night)

A summary for the owner is in `docs/K_TREE_REPORT.md` and `CURRENT_STATE.md`, the plan in `PLAN_OF_ACTIONS.md` (Phase 11), all defects in `FIXES_TO_PERFORM.md` (F-1 to F-281).

- **Git:** branch `main`, HEAD `8f672f7`. Everything since then is uncommitted and waits for the owner's approval. `docs/benchmark/` is untracked and belongs to another session of the owner: do not touch it.
- **New since the evening:** the general way for any task ("K-tree"): `orchestration/{tree,outcome,subject,targets}.py`, `services/{tree_work,request_reader,outcomes,surroundings,history}.py`, `security/{sandbox,pages}.py`, `core/media.py`, tests in `tests/test_k_tree.py`. Codex leads by dictated edits.
- **Reviews (internal, never Codex):** security, seven looks: refused, refused, accepted with conditions, refused, refused, accepted with conditions twice. Acceptance, five looks: refused four times, then accepted with conditions. The conditions are repaired; the last two repairs (three lines, with tests) were not looked at again, as both reviewers agreed.
- **Evidence:** run `g28a`, 24 December 01:12, wheel sha256 `22d95d5056c6cb52...`, source fingerprint `bd4c8cea6cacc653` (in `backend`: `find app -name "*.py" | sort | xargs shasum | shasum | cut -c1-16`). Full suite against the installed wheel: 2,580 passed, 2 skipped (opt-in live tests), 0 failed. `ruff`, `pip check`, `pip-audit` for both lock files: no findings. Clean installation and upgrade ended with 0. This version is installed in `~/.agentos-venv`; `agentos doctor` reports no problems. One real task with the installed program: `k1-installed`, 5,941 senior tokens.
- **Incident:** test run `r14a` on 23 December started the owner's real Codex in three tests, a few short turns. `_refuse_replaced_codex` prevents that since then.
- **Sandbox, tried on this Mac (macOS 26):** refused are reading the home folder and other disks, links out, `.git`, network, DNS, terminals, other apps also through copied programs, settings, keychain list, other programs' environment, sessions of its own. A child started through `posix_spawn` can outlive its program, so programs run in a clone that is thrown away. Not solved: such a child may go on using the processor.
- **Benchmark tools:** `~/agentos-live/bench/` (`newrun.sh`, `op.sh`, `press.sh`, `wait_for.sh`, `tokens.py`) and `~/agentos-live/bench-hidden/` (hidden checks, `general/` for work that is not code; never show them to a contestant).
- **Quotas:** Antigravity 2% until 30 December, Codex about 94% until about 22 January 2027, Copilot used up until 1 January 2027.
- **Next exact task:** owner's OK for commit and push; then the comparison with a senior alone and a blind judgement of texts by the owner; then F-275, F-278 and F-279.

## Earlier state (2026-12-23, evening)

A summary for the owner is in `CURRENT_STATE.md`, the plan in `PLAN_OF_ACTIONS.md`, all defects in `FIXES_TO_PERFORM.md`.

- **Git:** branch `main`, HEAD `8f672f7`, pushed on 2026-12-23 with the owner's approval. Everything since then is uncommitted and waits for a new approval. `docs/benchmark/` is untracked and belongs to another session of the owner: do not add or change it.
- **Gate 7:** started on 2026-12-23 by owner instruction, as rounds on throwaway projects (`stages/stage-5/gate-7-rounds.md`). The coder is the operator there: it reads each change and answers AgentOS's own questions.
- **New since `8f672f7`:** free models write exact changes (`delegation/patch.py`), plans with parts (`orchestration/parts.py`), seniors that lead up to three workers through a run-scoped MCP server, corrections by free models first, real quota of Antigravity and Codex, and the repairs F-141 to F-212.
- **Reviews (internal, never Codex):** security, four looks: rejected, rejected, accepted with conditions twice. Acceptance: rejected, then accepted with conditions. All conditions that concern the code are repaired and tested; the last repairs were not reviewed again. Open from the acceptance review: one more real round without a new fault.
- **Benchmark tools:** `~/agentos-live/bench/` (runs, prompts, scripts) and `~/agentos-live/bench-hidden/` (hidden checks; never show them to a contestant).
- **Quotas at 16:30 UTC:** Antigravity 4% until 30 December, Codex almost full until about 22 January 2027, Copilot used up until 1 January 2027.
- **Next exact task:** owner's OK for commit and push; then small changes without a senior plan (`PLAN_OF_ACTIONS.md`, 10.8).

## Earlier state (2026-12-22, night)

A summary for the owner is in `CURRENT_STATE.md`, the plan in `PLAN_OF_ACTIONS.md`, all defects in `FIXES_TO_PERFORM.md`.

- **Direction:** the owner replaced the earlier plan with `AGENTOS_CORRECTED_TARGET_ARCHITECTURE.md`. Phases 0 to 8 are built and connected.
- **Stages 3 and 4:** reopened by that and by later reviews. Their earlier internal acceptance no longer describes the code.
- **Gate 6:** the part without live agents is complete for run `g6u` (2,159 passed, 2 skipped, 0 failed), including API models at senior level and the new terminal. It waits for the owner. See `stages/stage-5/gate-6-evidence.md`.
- **Gate 7:** not started, and on hold by owner instruction until memory, free model keys and senior quota have been sorted out together. No real agent or model turns before that.
- **Live turns so far:** two with GitHub Copilot, both read-only on the sample project and one of them a negative test, and one with Antigravity, which only reported a used-up quota. No local or hosted free model has answered yet.
- **Git:** branch `main`. Commit `9d274fa` was pushed to the private repository on 2026-12-22 with the owner's approval. It is the state of run `g6n`. No reset, stash, clean or rebase was made.
- **Live DB CHANGED:** `backend/agentos.db` was sha256 `459a1cf7...c4458` until about 17:03 and is `2e056b8a...fb18` since 17:35:30, mode 0600 (before: 0644). That is the minute of the live Antigravity turn. The owner's Antigravity settings start the AgentOS MCP server with this database, so that turn very likely opened it. This is an inference: starting the server on a copy was refused with `DATABASE_UPGRADE_REQUIRED` and left the copy unchanged. Integrity is ok, the schema is still `a7b5c2d4e608` with 31 tables, and no timestamp is newer than 2026-12-20. **Before Gate 7:** back up this database, and expect `agy` to start the owner's own MCP server.
- **Owner decisions open:** see `DECISION_LOG.md`; also the test leftovers in `~/Library/Application Support/AgentOS` (incident note in `reviews/stage-3-review-02.md`).
- **Next exact task:** the owner tries the new terminal on `~/agentos-live/calc` and `notes`, then commit and push with their OK, then Gate 7 together. Antigravity has quota again on 26 December, Codex on 18 January 2027.

## Recovery Snapshot (2026-12-22, Claude Code takes over as AgentOS - Coder)

- **Repository:** `/Users/rishabhkapur/Desktop/agentos`, branch `main`, HEAD `39acf93f35f25e9ccad4f5f6379704a0fe559c34`. One worktree, no stashes. Rescue branch `rescue/phase45-accidental-commit` at `e157fd0`, untouched.
- **Dirty state at takeover:** 134 changed or untracked paths, 73 tracked files modified (+6263/-772). All prior work is uncommitted. Nothing was reverted, staged, committed or cleaned.
- **Partial Stage 3 code** was already in the working tree at takeover, unreviewed and with failing tests.
- **Baseline test run (isolated `AGENTOS_HOME`, null keyring, Python 3.13.9):** `5 failed, 597 passed, 2 skipped in 98.42s`. The skips are the two opt-in live-provider tests. Failures:
  - `test_adaptive_historical_metrics_influence_inference_ranking` and `test_free_only_excludes_unknown_pricing...`: new fail-closed context-limit rule, fixtures declare no context window.
  - `test_pyproject_declares_entrypoint_and_runtime_dependencies`: `httpcore` imported but not declared.
  - `test_intent_routing_uses_word_boundaries_and_security_precedence`: "dockerize" still matches `doc`.
  - `test_setup_detects_legacy_db_without_mutating_it`: cause under investigation.
- **Lint:** 26 Ruff findings (25 in old migrations, 1 in `delegation/service.py`). `pip check` clean.
- **Live DB:** `backend/agentos.db` sha256 `459a1cf7...c4458`, unchanged by the baseline run. 68 entries under the real `~/Library/Application Support/AgentOS/projects` pre-date this session (2026-12-21) and were not touched.
- **Stage 2R2:** ACCEPTED by the independent Codex Reviewer; acceptance was confirmed by the project owner in the ChatGPT handoff on 2026-12-22. The acceptance is not present in the captured 2026-12-21 activity log and must not be attributed to that log. (This repository separately holds `reviews/stage-2r2-review-01.md`.)
- **Reviewer:** Codex is out of credit. On 2026-12-22 the owner instructed that Codex must not be used and that a separate multi-role reviewer be created instead: `.claude/agents/agentos-acceptance-reviewer.md`. Its verdicts are internal acceptance by owner instruction, never Codex acceptance.
- **Tools present:** `codex`, `copilot`, `agy` (Antigravity) and `ollama` executables. Account state not yet checked. 8 GB RAM.

### Earlier acceptances contradicted by the current code

Found by reading live call paths, before any implementation:

1. `tui/shell.py:566` treats only `exit_code == 0` as success; both ACP adapters return the exit code of a still-running process (`None`). Every real coding turn is recorded as FAILED.
2. `tui/shell.py` `/resume <session-id>` calls the async `continue_session` synchronously, without `backend` or `cwd` (CON-04, P0).
3. `/run real` requires an active write-ownership claim, and no command creates one.
4. `/mode` is written to the audit log only; it is not saved to `PolicyConfig`.
5. ACP output is rebuilt from a 128-entry queue that drops its oldest entries, so long answers lose text silently.

**Next exact task:** finish the all-stage audit, then Stage 3 in the reviewed dependency order.

---

# Previous state (Google Antigravity, 2026-12-21)

## Verified checkpoint (2026-12-21 — Gate 2R2 Ready for Review, Turn 14)

- Branch `main`, HEAD `39acf93f35f25e9ccad4f5f6379704a0fe559c34`; rescue branch `rescue/phase45-accidental-commit` → `e157fd06c1a41d65db34badbbb3c516ebbe4164d`. Zero commits, pushes, resets, stashes, cleans, or branch changes.
- Sole Executor: Google Antigravity (`s000` Codex Coder session closed by owner).
- Prior Reviewer verdicts preserved:
  - Stage 0 / 0R2: `APPROVED` (Turn 5)
  - Stage 1 / 1R2 (paths, DB import, coordinated locking): `APPROVED` (Turn 8)
  - Stage 2 / 2R2 (external project state, policy, TUI): `APPROVED` (Turn 11, `reviews/stage-2r2-review-01.md`)
  - Production Roadmap Stage 1 / Gate 2: `CHANGES_REQUIRED` (Turn 12, `reviews/stage-1-gate2-review-01.md`)
  - Production Roadmap Stage 1 / Gate 2R1: `CHANGES_REQUIRED` (Turn 13, `reviews/stage-1-gate2r1-review-01.md` — 1 defect `G2R1-01`, now fixed)
- **Gate 2R2 implemented & verified — submitting Turn 14** ([STAGE_1_GATE2_EVIDENCE_REPORT.md](../../STAGE_1_GATE2_EVIDENCE_REPORT.md)):
  - `G2R1-01` fixed in `backend/app/database/session.py:120-155` (`ownership_transferred`, `released`, `except BaseException` best-effort `eng.dispose()`, `finally` releasing `lock`).
  - Strengthened `test_create_agentos_engine_releases_lock_when_permission_enforcement_fails` (asserts `reason_code`, `Engine.dispose()` call, and immediate nonblocking `LOCK_EX` acquisition).
  - Wheel rebuilt into `scratch/gate2r2_wheel/` and reinstalled; `pip check` exit `0`, Ruff `All checks passed!`, targeted **`96 passed in 69.58s`**, full **`541 passed, 2 skipped in 101.63s`**, `git diff --check` OK.
- **Live DB `backend/agentos.db` (`mode=ro`, unchanged):**
  - `sha256=459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`, `tables=31`, `alembic_version=a7b5c2d4e608`, `integrity_check=ok`, mode `0o644` untouched.
- **Open items outside Gate 2:**
  - `G1-11` / `B18`: `AuditLog` append-only SQLite triggers (Gate 1 closure; sequenced next after Gate 2 acceptance).
  - Stage 2 / Gate 3 (`G3-01..G3-09`) evidence & rotating JSONL logger (`logs/agentos.jsonl`).
  - Stage 3 / Gate 4 (design 7/7 + thresholds 5/5 approved; sequenced after Gates 1–3).
