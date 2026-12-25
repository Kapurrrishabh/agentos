# Project State

# Current state (AgentOS - Coder, 2026-12-25, 21:30)

- **Installed:** `ddcd4158cfb7d1e9` (25 December, 21:30), run `h10`: 4,498 passed, 2 skipped, 0 failed (two test cases expected the old way; corrected, and both files run again on the same package); clean install, upgrade, ruff, pip check and pip-audit fine; schema `f3c8a1d5b926`. Way back: `~/agentos-live/backups/agentos-before-h10-20261225.db`, `app-before-h10-20261225`.
- **New in it:** seniors only review (`_have_it_done`, `services/senior_notes.py`, `services/handover.py`), on the owner's rule of 25 December, 20:06. Switch: `AGENTOS_SENIORS_ONLY_REVIEW=0`. Built by several agents side by side, two looks by security (accepted) and by code review; the last findings of both are worked in with tests, without a third look.
- **Not measured:** the saving. One real run without enough free supply was dearer (E-31). Estimate: `~/agentos-live/bench/review_cost.py`.
- **Branch, HEAD:** `main`, `d434528`, pushed. Everything after it is uncommitted; `docs/benchmark/` belongs to another session.
- **Next exact task:** as soon as the free models have quota (Gemini Flash-Lite works again little by little; Cloudflare about 05:30), (1) `~/agentos-live/bench/note_repair.py <backend>`: do free models repair five known faults from a note? (2) the three projects three times each with the new way and with `AGENTOS_SENIORS_ONLY_REVIEW=0`, then decide (M4.11).

---

## Current state (AgentOS - Coder, 2026-12-25, 20:20)

- **Installed:** `4f5b891ebdb4285b` (25 December, 20:20), run `h8`: 4,385 passed, 2 skipped, 0 failed; clean install, upgrade, ruff, pip check and pip-audit fine; schema `f3c8a1d5b926`. Way back: `~/agentos-live/backups/` (`agentos-before-h7-20261225.db`, `app-before-h7-20261225`).
- **Branch, HEAD:** `main`, `d434528`, pushed. Everything after it is uncommitted; `docs/benchmark/` belongs to another session.
- **Owner's request of 25 December, 14:29:** commit and push (done), blind check (done: 9 of 9 for the senior alone; after a fix 3 of 3 for the tree, one text), three projects against a senior alone (25 rounds, `docs/TREE_AGAINST_ONE_SENIOR.md`), three agents at once (done).
- **Verdict:** quality green in rounds t22 and t23. Senior credit: saved on small texts, not proven for programs.
- **Internal reviews (never Codex):** three agents at once (F1 to F5); security, two looks; correctness, four looks. All findings worked in, F-387 to F-441.
- **Open:** F-406 (one yes for all versions of a step: owner), F-416 (pictures), F-379 (who may read a named file), F-438 not checked live (Gemini's day was used up at 18:12), the Codex Reviewer's acceptance of Gate 6 and 7.
- **Next exact task:** when Gemini Flash-Lite is back (about 13:30 on 26 December), one round of all three projects on the installed version: `~/agentos-live/bench/round.sh`, then `regrade.py`.

---

## Current state (AgentOS - Coder, 2026-12-25, 06:35)

- **Installed:** `ac09cc8b05010118` (25 December, 06:30), run `g21a`: 4,287 passed, 2 skipped, 0 failed; clean install, upgrade, ruff, pip check and pip-audit fine; database intact (46 tasks), schema `f3c8a1d5b926`. Way back: `~/agentos-live/backups/version-night-c897e242`, `agentos-before-g21a-20261225.db`.
- **New in it:** a length belongs to the text that it is about, and what is not measured stands on the screen (F-384). Two versions were refused by the acceptance reviewer. For the third they asked for no further look, only for my own comparison with their requests: 49 of 52 as they wanted, two more named as not measured, one difference from a made-up answer in their script. One real run is right (`y1-len1`).
- **Before it:** `c897e2422f8d92f7` at 06:09, run `g20e`: 4,241 passed; security accepted it. A clear "do not use orders.csv" keeps a file here at every door (F-378, E-22), F-380, F-382.
- **Before that in the same night:** `8d29f5b4133024de` at 04:07 (run `g19c`: 4,070 passed), `81fb1b1db6ca020f` at 02:37 (run `g18f`: 3,997 passed), `d5076ddc36836b88` at 00:19 (run `g17a`: 3,622 passed).
- **Branch, HEAD:** `main`, `1a5a637`. Nothing since then is committed; the owner wants commit and push when the product is ready.
- **Built in this night:** Phase 5 on the owner's decision (`docs/PHASE_5_DECISIONS.md`): pictures (`core/pictures.py`, `services/pictures.py`), photos of a request (`services/photos.py`), browser (`core/page_view.py`, `services/pages.py`, `research/browsing.py`), moving files (`services/file_moves.py`, `tui/files.py`). No table, package or download added. Boundaries 4 to 6 in `PRODUCTION_ARCHITECTURE.md`.
- **Internal reviews (never Codex):** architecture look before building; security five looks, acceptance six looks. Final: pictures, photos, browser and moving files ACCEPTED by security; acceptance accepted after J1 and J2 with their tests. Evidence: `/private/tmp/claude-501/s/176661091874/scratchpad/review-p4/` (temporary).
- **Open:** criterion 10 for pictures (8 of 10 broken ones found, at most 2 false alarms): needs a model that the owner allows, then `~/agentos-live/tools/quality/see.py`. `several_results` (E-20) and `find_lost_rules` (E-17) stay off.
- **Running:** `night3.sh` (see below), `caffeinate` until 07:20.
- **New in `8d29f5b4`:** the words of a page are compared with the facts (F-372 to F-376, E-21). The first version was refused by both reviewers, and a replay with a real model confirmed it: a missing address was found in 0 of 3 looks. With the new question 3 of 3 (9 of 9 with its variants). The final wording itself is replayed after 05:30, when free quota is back.
- **Night measurement without a result:** the free models had no quota, so eight real runs say nothing about E-20 (F-385). `night3.sh` now asks Cloudflare every 20 minutes and then measures with free models only: the replay of page words, E-23, E-18, E-17.
- **Next piece:** F-379, who may read a file that the person names. Design after the architecture look: `docs/WHO_MAY_READ_A_FILE.md`. Nothing of it is built.
- **Correction:** the three flyer runs cost 10,818, 10,366 and 9,591 senior tokens in all (single runs, no saving shown). In the third one no second free model had quota, so its record without false alarms proves nothing.
- **Next:** results of the night, criteria 5 to 7 of phase 1 when the Gemini quota is back (about 13:30), blind judge.

---

## Current state (2026-12-24, 23:05)

- **Installed at 23:02:** source fingerprint `fa1664fbfec16f96` (run `g16b`): 3,470 tests passed, 2 skipped, 0 failed; lint, dependency check and audit clean; clean install and upgrade exit 0. Schema unchanged, database intact. Way back: `~/agentos-live/backups/version-night-d1b81f19`, `agentos-before-g16b-20261224.db`. Pinned copy: `~/agentos-live/versions/fa1664fb`.
- **Phases 3 and 4:** acceptance, two looks: accepted with conditions, twice; all conditions (P1 to P8, N1 to N3) are repaired with tests. Security: accepted, its condition is met. Gate 4 **met**. Gate 3 met for the simulated cases; "no limit is exceeded" holds within one window. Open: real wordings of refusals are not recorded yet.
- **In work (copy `dev/p4`):** F-350, several results in one request become parts without a plan (E-20, switched off): 24 of 24 requests right, 16 fresh ones are being measured. F-351, no private content in the prompt of an API model at senior level: built, tested.
- **Next exact task:** finish E-20 and F-351, then the runs for criteria 5 to 7 of phase 1.
- **Not committed:** everything since `1a5a637`.

## Current state (2026-12-24, 22:40)

- **Installed at 22:29:** source fingerprint `d1b81f199395c3df` (run `g15h`): 3,331 tests passed, 2 skipped (opt-in live tests), 0 failed; lint, dependency check and audit clean; clean install and upgrade exit 0. Schema unchanged (`f3c8a1d5b926`), database intact, 46 tasks as before. Way back: `~/agentos-live/backups/version-evening-0326de8f`, `agentos-before-g15h-20261224.db`. Pinned copy: `~/agentos-live/versions/d1b81f19`. Two real runs with it: `x2-t1a`, `x6-t1a`, all certain checks passed.
- **Phase 1 (quality intelligence):** acceptance, four looks: rejected, rejected, accepted with conditions, accepted with conditions, **may be installed**. Repaired after that: R2, R3, R4, Q3. Open: criteria 5 to 7 (runs old against new), F-350. Security, six looks: the last one **ACCEPTED** with one condition, which is met.
- **Private files (F-342 to F-344, F-349):** what sounds private could reach free models through ten doors, in the installed versions before as well. One check for all of them now: `services/private_files.py`, `test_private_files.py`. Each rule was taken out once in a copy, and a test failed each time.
- **E-16 (no plan for a single text):** accepted after a repair (F-346). Senior quota −56% on four small texts, two runs each. Blind judge proven with 79 solutions: 66 of 66 planted faults, no false alarm in 34 right ones.
- **Phases 3 and 4:** in the working tree since 22:38, full check `g16a` running. Security: accepted, condition met. Acceptance: accepted with conditions (P1 to P8), all repaired, second look under way.
- **Measured at night, when free quotas are back:** `~/agentos-live/tools/quality/night.sh` (E-17, E-18, and what the last look of the old and the new version finds in 36 known solutions).
- **Quotas:** Codex 84%, Antigravity 2% until 30 December, Copilot used up until 1 January 2027. Free: Groq used up for today, Cloudflare until 05:30, Gemini until about 13:30 on 25 December.
- **Next exact task:** result of `g16a` and the second look, then install; F-351 is built in a copy; then the runs for criteria 5 to 7.
- **Not committed:** everything since `1a5a637`. Commit and push wait until the product is ready (the owner's decision).

## Current state (2026-12-24, 20:40)

- **Installed:** source fingerprint `0326de8f31f75cbf` (run `g14c`): 2,928 tests passed, 2 skipped, 0 failed; lint, dependency check and audit clean; clean install and upgrade exit 0. Database schema unchanged (`f3c8a1d5b926`), intact. Installed on the owner's standing permission of 24 December ("installing new version is ok always but commit and push will be done when product is redy"). Way back: `~/agentos-live/backups/version-evening-3a1f052a`, `agentos-before-g14c-20261224.db`.
- **The owner's three fixes (F-320, F-321, F-322):** done. First look: security accepted with conditions, acceptance rejected F-321 and F-322 with nine serious findings, reproduced with real processes. All repaired; second look: acceptance **ACCEPTED**, security accepted with one condition, both follow-ups repaired with tests. New: `core/alone.py`, `core/dependents.py`, `core/owners.py`, `core/switched_off.py`, `routing/switches.py`; tests `test_dependents.py`, `test_one_owner.py`, `test_switched_off.py`, `test_two_windows.py` (real windows in processes of their own).
- **F-335:** a key over several lines in a draft could go to a free model in pieces. In all versions before this one. Repaired in the installed version.
- **Phase 1:** built in a separate copy. Security: accepted with conditions, repaired. Acceptance: **REJECTED** (24 December, 20:35): the hidden checks of the ten cases accepted wrong results and refused right ones, and the display called things "right" that nobody had proven. Yardstick rebuilt: programs check only what they can decide, a blind judge decides about meaning (19 of 19 planted faults found, no false alarm in 30 right solutions). The rework of the display is under way.
- **Phases 3, 4 and 6:** built in a second copy, not reviewed yet.
- **Not committed:** everything since `1a5a637`. Commit and push wait until the product is ready (the owner's decision).

## Current state (2026-12-24, evening)

The owner has given a roadmap for AgentOS 2.0: `docs/ROADMAP_2_0.md`, open items at the end of `PLAN_OF_ACTIONS.md` (M0 to M5). It keeps the review by a senior, so 11.17 and 12.7 are closed.

- **Git:** branch `main`, HEAD `1a5a637`. Phase 12, the lessons and the roadmap are uncommitted and wait for the owner's approval. `docs/benchmark/` belongs to another session of the owner: never add or change it.
- **New:** `services/lessons.py`, table `lessons` (migration `f3c8a1d5b926`), `_note_correction` and `_correction` in `services/coding_run_service.py`, `learn_from_corrections` in `services/delegated_step_service.py`, `LESSONS.md` in the project memory, `agentos memory lessons`, tests in `tests/test_lessons.py`. Results: `docs/AGENTOS_LEARNING_MEMORY.md`.
- **Repaired, also in the version installed at midday:** a key on a line of its own could reach a free model (F-314), "at least 30 seconds" was measured as "at most" (F-329).
- **Reviews (internal, never Codex):** security, five looks: refused, accepted with conditions, accepted, accepted with conditions, accepted. It also looked at the four changes of midday that nobody had reviewed. Acceptance, three looks: refused, refused, accepted with conditions; the conditions are repaired with tests, and the reviewer asked for no further look if the repairs stay small. The architecture auditor compared the roadmap with the code.
- **Evidence:** run `g13b`, 24 December, wheel sha256 `e18841fe8c3c925e...`, source fingerprint `3a1f052a2e3af1a3` (in `backend`: `find app -name "*.py" | sort | xargs shasum | shasum | cut -c1-16`). Full suite against the installed wheel in a clean environment: 2,828 passed, 2 skipped (opt-in live tests), 0 failed. `ruff`, `pip check`, `pip-audit` for both lock files: no findings. Clean installation and upgrade ended with 0. **Installed** in `~/.agentos-venv` on 24 December, 18:51, with the owner's yes: code identical to the tested one, `agentos db upgrade` to `f3c8a1d5b926`, 2 projects, 46 tasks, 13 credentials entries and 67 audit entries as before, integrity ok, `agentos doctor`: no problems (notes: 205 older items with wide permissions inside a private folder; little free memory). Way back: `~/agentos-live/backups/agentos-before-lessons-20261224.db` and `version-midday-4fc0a01c/`. Two real tasks with the installed version ended well (`w1-installed3`); in the second, no free model was there to learn, and the correction waits as intended.
- **Not yet seen in a whole real run:** sending a table with missing files back once a senior had to correct one, and trying again to learn at the next step. All free quotas of the day were used up (Gemini 500, Groq 100, Cloudflare).
- **Quotas:** Codex about 86%, Antigravity 2% until 30 December, Copilot used up until 1 January 2027.
- **Next exact task:** the owner's OK for commit and push; then phase 1 of the roadmap: a record for each check (M1.1) and ten harder cases (M1.2). Summary of all improvements for the owner: `docs/IMPROVEMENTS_SO_FAR.md`.

## Current state (2026-12-24, midday)

Phase 12 of `PLAN_OF_ACTIONS.md` ("better and cheaper") is built. Reasons, results and open points: `docs/IMPROVEMENT_REPORT.md`.

- **Git:** branch `main`, HEAD `1a5a637`, pushed on 2026-12-24 with the owner's approval. Phase 12 is uncommitted and waits for a new approval. `docs/benchmark/` belongs to another session of the owner: never add or change it.
- **New:** `services/earlier.py`; `_claims`, `_second_opinion`, `last_look` in `services/tree_work.py`; `_first_checks`, `_last_look` in `services/coding_run_service.py`; `try_checks` in `services/outcomes.py`; `_LEAN` in the Codex adapter; `quota_units`; tests in `tests/test_better_and_cheaper.py`.
- **Reviews (internal, never Codex):** security, four looks: refused, accepted with conditions, refused (one critical fault), accepted with conditions. Acceptance, three looks: refused, refused, accepted with conditions. All conditions are repaired with tests. Four small changes after the last looks were not reviewed again: speaking times (the last condition), results of programs left out of the sentence check, no raw edits in the live view, no early tests while a part is missing.
- **Evidence:** run `g12c`, 24 December 12:01, wheel sha256 `4fc0a01c7e478632...`, source fingerprint `c16cd7b4495e47f3` (in `backend`: `find app -name "*.py" | sort | xargs shasum | shasum | cut -c1-16`). Full suite against the installed wheel: 2,706 passed, 2 skipped (opt-in live tests), 0 failed. `ruff`, `pip check`, `pip-audit` for both lock files: no findings. Clean installation and upgrade ended with 0. This version is installed in `~/.agentos-venv`; `agentos doctor` reports no problems. One real task with the installed program: `w1-installed2`, 4,341 senior tokens.
- **Quotas:** Codex about 88%, Antigravity 2% until 30 December, Copilot used up until 1 January 2027. The free daily quota at Groq and Cloudflare was used up by the real runs of 24 December.
- **Next exact task:** owner's OK for commit and push; owner's decision about 12.7 (senior reviews only when needed); then 12.8, the memory of lessons.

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
