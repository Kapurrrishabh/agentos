# Stage 3 independent review, round 1 (2026-12-22)

**Verdict: REMEDIATION_REQUIRED**, from both reviewers. Internal acceptance by owner instruction, not Codex acceptance.
Reviewer A: Security, Testing and QA. Reviewer B: AI/ML, Forward Deployment and UX. Both used a frozen snapshot (764 passed, 2 skipped there).

## Findings and remediation

| ID | Sev | Finding | Fix | Regression test |
|---|---|---|---|---|
| A1 | CRITICAL | A file committed in a read-only step reached `main` without appearing in the diff | Diff from the merge base; agent commits become ordinary changes; read-only branches are never a base | `test_file_smuggled_in_a_planning_step_never_reaches_main` |
| A2 | HIGH | Permission checks ignored unknown fields such as `to` or `script` | Any field that is not understood needs confirmation | `test_edit_with_another_target_...`, `test_read_that_does_more_than_read_...` |
| A3 | HIGH | The ASK question could hide the real command | Facts first and whole, control characters shown, over-long requests refused | `test_question_shows_the_real_command_first_and_whole` |
| A4 | HIGH | Commits made by the agent skipped the secret checks | Same normalisation as A1, and every commit in a proposal is scanned | `test_committed_secret_is_caught`, `test_proposal_checks_commits_it_did_not_make` |
| A5 | HIGH | False "Merged", and lost commits after a branch switch or detach | Task branch restored; empty proposals and no-op merges refused; loose commits kept under a ref | `test_change_is_reviewed_and_merged_whatever_...`, `test_cleanup_keeps_a_commit_...` |
| A6 | HIGH | 13 of 25 undone fixes were not caught by any test | One test for each | `test_agent_cannot_bypass_review.py`, `test_cli_and_terminal.py` |
| A7 | HIGH | Piped `/approve` and `/apply` needed no person | `--yes` required without a terminal | `test_piped_approval_needs_an_explicit_yes` |
| A8 | MEDIUM | Interrupted upgrade; cross-project request; stuck task; binary files seen as secrets; unfenced free-model text; run token could cancel plan steps; one CREATED task stopped the scheduler | All fixed | Same two files |
| A9 | LOW | More hidden-text and redaction gaps | Fixed. Text hidden by a stylesheet class is still kept. Files listed in `.gitignore` are still removed with a worktree. | Accepted |
| B1 | BLOCKER | A finished free step broke the next senior step | Dependencies without a branch are skipped | `test_free_analysis_then_senior_fix` |
| B2 | HIGH | The validator accepted invented answers and rejected correct ones | Answers are compared with the files; small format slips accepted; cut-off replies recognised | `test_answers_are_compared_with_the_files` |
| B3 | HIGH | Files over about 3 KB never reached the free model | Shortened to fit; budget follows the model's window | `test_large_file_is_shortened_not_dropped` |
| B4 | HIGH | Drafts cost senior tokens and saved no turn | One senior turn covers code, tests and docs; the plan is passed on; only models of 7B or more write drafts | `test_one_senior_turn_covers_code_tests_and_docs` |
| B5 | HIGH | Questions and reviews started a five-turn workflow | One-step question and review workflows; wider signals | `test_question_costs_no_senior_turn` |
| B6-B13 | MEDIUM, LOW | Security steps in the free layer; claimed capabilities; first-run dead ends; exit code 0 on failure; approval loop; 80-column cuts; misleading messages; new models not noticed | Fixed | `test_saving_senior_credit.py`, `test_cli_and_terminal.py` |

## Effect on senior credit

| Objective | Senior turns before | After |
|---|---|---|
| Feature with code, tests and docs | 5 | 3 |
| Question about the code | 5 | 0 with a free model, else 1 |
| Review of a commit | 5 | 1 |

Suite after remediation: 853 passed, 2 skipped (opt-in live tests), six parallel shards, under 60 s.
