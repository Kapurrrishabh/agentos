# Stages 3 and 4 independent review, round 2 (2026-12-22)

Internal acceptance by owner instruction, not Codex acceptance. Both reviewers used frozen snapshot `snap4`.

## Reviewer B: AI/ML, Forward Deployment and UX

**Verdict: REMEDIATION_REQUIRED** for Stage 3 (1 CRITICAL, 4 HIGH) and Stage 4 (G5-05, G5-06). Failed checks: G4-02, G4-05, G4-06, G5-05, G5-06.

All tests named here are in `app/tests/test_second_review_findings.py`.

| ID | Sev | Finding | Fix | Regression test |
|---|---|---|---|---|
| N1 | CRITICAL | The 12,000-token prompt budget exceeded the 8,192-token request limit, so two normal files shut off the free layer | The budget is capped by the request limit less the output reserve. The limit itself is unchanged. The message now names the reason. | `test_normal_files_do_not_shut_off_the_free_layer` |
| N2 | HIGH | The refactoring workflow could not change files | Its change step has a developer role | `test_every_workflow_that_changes_files_...`, `test_refactoring_reaches_a_merge` |
| N3 | HIGH | `/run` could spend senior credit on an older objective | `/run` and its hint follow the objective asked for last; older ones need their task ID | `test_run_never_spends_credit_on_an_older_objective` and two more |
| N4 | HIGH | Intent rules matched 18 of the reviewer's 48 requests | Requests are judged clause by clause: 47 of 48. The one left goes to the security workflow, which is the safe side. `--workflow` lets the user choose, and the chosen workflow is shown. | `test_everyday_requests_...` (13 of its 22 requests are not from the review) |
| N5 | HIGH | The validator rejected 9 of 11 correct answers and accepted 3 of 7 bad ones | Criteria that AgentOS checks against the files no longer depend on the model's own report. Names and products that are not in the files are rejected. Now 11 of 11 and 7 of 7. | `test_correct_answers_...`, `test_invented_or_empty_...` |
| N6 | MEDIUM | Free answers carried no warning, and a senior could not be asked afterwards | Both added | `test_a_senior_can_be_asked_after_a_free_answer` |
| N7 | MEDIUM | `latest.py` counted as tests, `requirements.txt` as docs | Exact name and folder rules | `test_only_real_tests_and_docs_count` |
| N8 | MEDIUM | A check whose program is missing was a dead end | It is named. The change can be approved with `--accept-unverified`, as when no checks are set up. A check that ran and failed still blocks. | `test_a_missing_check_program_...`, `test_a_missing_program_does_not_hide_...` |
| N9 | LOW | Setup states, hint without an ID, stray `y`, cut task IDs, circular import | Fixed. Migration log lines were already gone after the snapshot. | `test_a_stray_answer_...`, `test_each_service_...` |

Known limit: no fixed rule can detect a wrong statement about something that does exist. Every free answer therefore says that it can be wrong and how to ask a senior agent.

Also changed, from the reviewer's note on credit: without a free model, a reading step is done in the same senior turn as the step after it. Bug fixes, docs, tests and refactorings each need one senior turn less.

## Reviewer A: Security, Testing and QA

**Verdict: REMEDIATION_REQUIRED** (0 CRITICAL, 5 HIGH). Failed checks: G1-02, G1-03, G1-13, G3-05, G3-06.

Tests named here are in `app/tests/test_third_round_security.py`. 17 of the fixes from this round were undone one at a time in a copy; a test caught every one.

| ID | Sev | Finding | Fix | Regression test |
|---|---|---|---|---|
| H1 | HIGH | `git replace` showed harmless code in review while other code was merged | Replace refs and grafts are ignored. Attributes can no longer reduce a text change to "Binary files differ". | `test_replaced_objects_...`, `test_attributes_cannot_hide_...` |
| H2 | HIGH | New lines in a command could forge the ASK question | Every value line is prefixed; at most 60 lines, else refused with a notice | `test_a_command_cannot_forge_...` and three more |
| H3 | HIGH | Cleanup deleted a commit that it had just saved | A kept commit is deleted only if its content is in the merged branch | `test_cleanup_keeps_work_...`, `test_kept_commits_are_removed_...` |
| H4 | HIGH | A change to a Latin-1 file could not get a proposal | The diff is hashed as raw bytes. `/resume` makes a missing proposal. | `test_a_latin_1_file_...`, `test_a_change_that_got_no_proposal_...` |
| H5 | HIGH | Ordinary web code was blocked as a secret | In source code, names, templates and sample passwords no longer count | `test_ordinary_code_is_not_a_secret`, `test_real_secrets_in_code_...` |
| M1 | MEDIUM | Damaged Git data left the task RUNNING and blocked all work | Lock and link are repaired; if that fails, the task fails with the reason | `test_damaged_git_data_...` (6 kinds), `test_unreadable_git_data_...` |
| M2 | MEDIUM | `think`, reads with content and moves with an unclear target passed | Each needs confirmation | `test_disguised_requests_...`, `test_changes_with_an_unclear_target_...` |
| M3 | MEDIUM | Ordinary edits and searches were refused | Long file text is shortened in the question, file text is not read as a patch, more field names are known. Real agents are to be checked in Gate 7. | `test_a_long_new_file_...`, `test_ordinary_edits_...`, `test_ordinary_searches_...` |
| M4 | MEDIUM | Three fixes had no failing test | Tests added | `test_secrets_are_not_kept_...`, `test_the_diff_starts_...`, `test_commits_are_taken_apart_...` |
| LOW | LOW | Fence, companion files, `.env.example`, nested repository, UTF-16 | Fixed | Same file and `test_second_review_findings.py` |

# Round 3: Reviewer B on `snap5`

**Verdict: REMEDIATION_REQUIRED** (R1, R2, R3 HIGH). Failed checks: G4-02, G4-06, G5-05. N1, N2 and N6 to N9 confirmed fixed.

Tests named here are in `app/tests/test_third_review_findings.py`.

| ID | Sev | Finding | Fix | Regression test |
|---|---|---|---|---|
| R1 | HIGH | Correct answers about Go, Java and TypeScript were refused; empty answers and invented classes passed | Names are taken from the code in any language. Answers that only point to a file are refused. All 30 correct samples now pass. | `test_answers_about_other_languages_...`, `test_empty_or_invented_...` |
| R2 | HIGH | Security requests in plain words were missed (2 of 10), 37 of 58 requests right | 10 of 10 and 56 of 58. The senior agent also flags security work, which turns the code review into a security review at no extra turn. Every code review has a security checklist. | `test_requests_in_new_words`, `test_a_flagged_change_...`, `test_every_code_review_...` |
| R3 | HIGH | `/run --senior` after a free answer ran an older plan | It asks again about that answer. Older plans run only when named. | `test_senior_after_a_free_answer_...` |
| R4 | MEDIUM | A failed second answer blocked the objective | Later steps switch to the new answer only once it exists | `test_asking_a_senior_again_...` |
| R5 | MEDIUM | A folded step pointed the senior at the wrong files | Its text comes before the objective | `test_folding_keeps_the_search_...` |
| R6 | MEDIUM | A message named a command that does not exist | Corrected; every `agentos` command in messages and guides is checked | `test_every_agentos_command_...` |
| R7 | LOW | Ollama context larger than any request; Codex state; pager key | Fixed | `test_ollama_gets_no_more_context_...` |

Known limit, unchanged: 11 of the 24 bad sample answers still pass. They make wrong claims about code that does exist, which fixed rules cannot detect. The user is told so with every free answer.

## Incident: test data in the owner's app data folder

At 14:15 and 14:16 on 2026-12-22, a reviewer's probe and a test in `test_third_round_security.py` wrote to `~/Library/Application Support/AgentOS`. They left an empty `agentos.db`, its lock file, `terminal_history`, `config`, `logs`, `backups` and `projects/923d7889-287f-440b-a65a-e1032f6010eb`. The 68 project folders that were there before, `backend/agentos.db` and the Keychain were not changed. Nothing has been deleted; that is the owner's decision.

Cause of the second write: `monkeypatch.undo()` in the test also undid the isolation. The isolation is now set before any import and has its own instance, and `test_no_test_can_reach_the_users_own_data` checks it. A full suite run afterwards left the folder unchanged.

# Rounds on `snap6`: Reviewer A round 3, Reviewer B round 4

**Verdicts: REMEDIATION_REQUIRED** from both. Failed checks: G1-02, G1-03, G1-09, G3-06 (A); G4-02, G5-04, G5-05 (B). Earlier findings confirmed fixed, except those listed again here.

Tests: `test_third_round_security.py` (A), `test_correct_and_review.py` (B). 16 of the fixes were undone one at a time in a copy; a test catches every one.

| ID | Sev | Finding | Fix |
|---|---|---|---|
| A-H1 | HIGH | A forged `.git` link made cleanup switch branches in the owner's own checkout | The worktree's Git folder is taken from the repository's own records before the run, and the link is compared with it |
| A-H2 | HIGH | Spaces could push the real command out of sight; `content`, `_meta` and long titles were not shown | AgentOS wraps every row itself and counts it, long runs of spaces are named, everything sent is shown, and a command that is not given is refused |
| A-H3 | HIGH | Passwords containing symbols, or starting with "my" or "test", were committed | Only a whole template or placeholder is exempt |
| A-M1 | MEDIUM | New search fields let paths and text through | Each field must hold what its name says; moves and deletes accept paths only |
| A-M2 | MEDIUM | "No authorization check..." counted as "no" | Only a reason that says "none" as a whole counts |
| A-M3 | MEDIUM | A Git filter inside the project could run a script changed by the agent | Refused before the run, so no credit is used, and again after it |
| A-M4 | MEDIUM | A branch moved by the agent went unreported | Every branch that moved during a run is named |
| A-LOW | LOW | Binary note in `/diff`, colour codes, long multi-part edits, quoted code | Fixed |
| B-S1 | HIGH | A change that failed its checks or was rejected could not be corrected | `/deny <proposal> <what is wrong>` and `/resume <task>` send it back to the same workspace with the reason or the output of the checks. The output is also shown to the user. |
| B-S2 | HIGH | The security line was often misread, or missing without notice | All common formats are read; the agent always has to answer, and the user is told when it did not |
| B-S3 | MEDIUM | The security review came after the merge | Code and security reviews now read the waiting change. `/approve` warns while a security review is open. |
| B-S4 | MEDIUM | `/run --senior --scope` repeated the analysis | It runs the next change |
| B-S5 | MEDIUM | Off-topic and wrongly shaped free answers passed | `answer` is required. The free model is asked once more whether the answer responds to the question. |
| B-S6 | MEDIUM | The guide's example check could find no tests | Changed to one that works without `__init__.py` |
| B-S7 | LOW | Extra review for plain questions, unnamed failed task, cancelled objective shown as done | Fixed |

Workflow change: in Security Remediation the independent review now comes before the abuse tests, because it has to happen before the merge. The number of turns is unchanged.

# Rounds on `snap7`: Reviewer B round 5, Reviewer A round 4

**Reviewer B (AI/ML, deployment, UX): Stage 3 ACCEPTED, Stage 4 ACCEPTED**, with T1 to T5 open as MEDIUM. All Gate 4 and Gate 5 checks PASS. Still owed: live usage (G4-04) and off-topic accuracy with a real model (G4-02).

**Reviewer A (security, testing, QA): REMEDIATION_REQUIRED** (0 CRITICAL, 3 HIGH). Failed checks: G1-03, G1-09, G3-06.

Tests: `test_correct_and_review.py` (T), `test_third_round_security.py` (H, M). 16 of the fixes were undone one at a time in a copy; a test catches every one.

| ID | Sev | Finding | Fix |
|---|---|---|---|
| T1, A-M3 | MEDIUM | A corrected change counted as reviewed | AgentOS notes which version was reviewed; `/approve` says when it is another one and names the command for a new review |
| T2 | MEDIUM | The warning could name a review that was not ready | A review can start once the code waits for a decision |
| T3 | MEDIUM | A check that waited for approval cost a senior turn | Only a rejection, a check that ran and failed, or a conflict goes back to the agent |
| T4 | MEDIUM | Exit code 0 although checks had not passed | Not 0 unless the change is ready for review |
| T5 | MEDIUM | The review was not passed to the correcting agent | It is, as fenced text |
| T6 | LOW | Unnamed empty correction, hints, more forms of the security line, unclear topic verdicts | Fixed. Without a clear yes, a free answer goes to a senior. |
| Own finding | MEDIUM | A change that conflicts with the target branch could not be corrected | The change is placed on the current target with conflict marks for the agent; left-over marks are refused |
| A-H1 | HIGH | A forged Git record switched the owner's checkout on the next run | The Git folder is noted when the worktree is created. Only a real folder directly under `.git/worktrees` is accepted, and the link is repaired before anything else runs. |
| A-H2 | HIGH | Wide characters broke out of their row | Rows are measured in columns; blank-looking characters and stacked marks are spelled out |
| A-H3 | HIGH | Ordinary settings code was blocked as a secret | Unquoted names and dotted names do not count, except in settings files |
| A-M1 | MEDIUM | Filters could still run project files | Shell expansions, interpreters and task runners are refused; installed programs are allowed |
| A-M2 | MEDIUM | A command sent as a list ended the run | It is asked about; a request that cannot be read is refused and the run goes on |
| A-M4 | MEDIUM | Nested fields were not checked | They are |
| A-LOW | LOW | `/verify` after a rejection, searches for `/api/...`, relative worktree links, `$` in passwords | Fixed |

Accepted limits: a script with a NUL byte is shown as binary, with a warning to look at it; projects whose merge driver is a task runner are refused, with the reason.

# Rounds on `snap8`: Reviewer B delta check, Reviewer A round 5

**Reviewer B: both acceptances still stand.** One MEDIUM (U1) and three LOW, all fixed below.

**Reviewer A: REMEDIATION_REQUIRED** (0 CRITICAL, 2 HIGH). Failed checks: G1-03, G3-06. All other checks PASS, now including G2-03 and G2-04, except the live-agent part of G1-02.

13 of the fixes were undone one at a time in a copy; a test catches every one.

| ID | Sev | Finding | Fix |
|---|---|---|---|
| A-H1 | HIGH | `core.worktree` set by an agent made AgentOS overwrite unsaved work in the owner's checkout | Every Git call names its Git folder and its work tree itself, for workspaces and for the project. A change of `.git/config` during a run is reported. |
| A-H2 | HIGH | Skin-tone and other characters were wider than counted | Every character outside the simple alphabets counts as two columns. A test compares all characters with macOS's own table. |
| A-M1 | MEDIUM | A code review silenced an open security review | Security reviews are looked at first and separately |
| A-M2 | MEDIUM | Combining versions could drop a commit made by hand | The current commit is kept as well; unsaved files are refused |
| A-M3 | MEDIUM | Passwords in shell files, Dockerfiles and Makefiles passed | They count as settings files |
| A-LOW | LOW | Binary files in conflict, graft hints, cut field names | Fixed |
| B-U1 | MEDIUM | A conflict that appears at `/apply` had no named way out | It is found before the merge, the approval is withdrawn, and `/resume` is offered |
| B-U2 to U4 | LOW | Command line messages, reviews that do not cover later tests and docs, `/verify` on a conflict | Fixed |

# Round on `snap9`: Reviewer A round 6

**REMEDIATION_REQUIRED** (0 CRITICAL, 2 HIGH, both older than this snapshot and found with ordinary projects). Failed checks: G1-08, G3-05. All other checks PASS, except the live-agent part of G1-02.

| ID | Sev | Finding | Fix |
|---|---|---|---|
| H1 | HIGH | A merge silently replaced a file that the owner keeps ignored | AgentOS looks for such files before the merge, names them, and refuses |
| H2 | HIGH | Files with brackets in their path could never be changed | A changed file's name is literal. A folder named `*` still does not count as everything. |
| M1 | MEDIUM | A tracked file in an ignored folder left the task RUNNING | Checked files are staged by force; any error after the agent's turn ends the task as FAILED |
| M2 | MEDIUM | A failed security review was not mentioned | Everything that is not completed or cancelled counts as open |
| M3 | MEDIUM | Setting aside one file could revert another | Git takes every path literally |
| LOW | LOW | More script names, other Git settings files, the folder of a merge | Fixed. A password in Docker's older `ENV NAME value` form is still not found. |

After this round, 28 common project setups were run from request to merge (`test_ordinary_projects.py`): signed commits, line-ending settings, submodules, other branch names, renames, links, large changes, other scripts and more. Two did not work and are fixed: with signed commits, or without a Git name, the change could not be saved after the senior turn had been spent.

# Round on `snap10`: Reviewer A round 7

**REMEDIATION_REQUIRED** (0 CRITICAL, 1 HIGH, older than this snapshot). Failed check: G3-05. All other checks PASS, except the live-agent part of G1-02.

| ID | Sev | Finding | Fix |
|---|---|---|---|
| H1 | HIGH | Changes always went to the branch noted at first use, so unfinished commits of a feature branch could reach `main`, or no proposal could be made | A change goes back to the branch the owner is on when the work starts. Being on no branch is said before any credit is used. |
| M1 | MEDIUM | Replacing a folder with a file was refused without a reason | Only files that Git does not know count |
| M2 | MEDIUM | Replacing a file with a folder could not be saved | It can |
| M3 | MEDIUM | A name ending in a backslash got outside some scopes | A changed path is always one file, never a folder |
| LOW | LOW | Same content blocked a merge; a branch named `agentos` gave a raw error | Fixed. A rename that changes only letter case is still not seen on macOS. |

Also found by our own runs of everyday use: the workspaces of finished plan and review steps stayed on disk. They are now removed at once. Without a remote, `main` or `master` counts as the default branch.

# Round on `snap11`: Reviewer A round 8

**REMEDIATION_REQUIRED** (0 CRITICAL, 1 HIGH). Failed check: G3-05. All other checks PASS, except the live-agent part of G1-02.

| ID | Sev | Finding | Fix |
|---|---|---|---|
| H1 | HIGH | After a rebase, an amended commit or a deleted branch, the owner's old commits counted as part of the waiting change | Only the agent's own part, from the commit where the work started, is put on the current version of the branch. This costs no senior turn. The approval is withdrawn and has to be given again. Where it does not fit, `/resume` gives both versions to the agent. |
| M1 | MEDIUM | A later step could start on a branch without the earlier steps | Refused before any credit is used, with the command to switch |
| M2 | MEDIUM | A target deleted while a change waits needed another senior turn | `/verify`, `/approve` and `/apply` move the change to the current branch |
| LOW | LOW | A change merged by hand was offered for approval | `/verify` says that it is already there |

11 fixes were undone one at a time in a copy: a test caught 10; the eleventh, in `correction.py`, computes the same commit in two ways. The reviewer reports that its own check found three more survivors (no separate log was kept). Tests for them were added and the check was repeated after the Gate 6 review: all three are caught.

# Round on `snap12`: Reviewer A round 9

**ACCEPTED** (0 BLOCKER, 0 CRITICAL, 0 HIGH; 1 MEDIUM, 6 LOW). Every check of Gates 1 to 3 and G4-03 is PASS, except the live-agent part of G1-02, which belongs to Gate 7. 145 probes from rounds 1 to 8 were run again: 140 passed and 5 stopped. The reviewer explains the 5: four expect behaviour that is now refused on purpose, and one uses a Git call of its own that `core.bare` breaks. None is an earlier finding coming back.

With Reviewer B's acceptance (round 5, confirmed on `snap8`), **Stage 3 and Stage 4 are accepted internally** by owner instruction. This is not Codex acceptance.

Fixed after the acceptance, for the Gate 6 review to confirm: a later step is no longer refused after a squash merge or a rebase (MEDIUM); moving a change ignores Git's whitespace settings, and a workspace made again keeps its noted start (LOW); tests for the survivors of the mutation check.

Open, LOW: an empty change after a cherry-pick stays VERIFYING; a renamed branch is not named in a later correction; refs under `refs/agentos/kept` remain after a moved change is merged; case-only renames are not seen on macOS.

# Found by the first live turns (after both acceptances)

See `stages/stage-5/gate-6-evidence.md`. An agent's account notice is no longer taken as an answer: the step fails, the notice is shown, and another installed agent is offered. Names such as `count_words` find their file. Internal events and the closing "SECURITY: none" are not shown. Messages before and after a tool call are separated.

# Check of the changes after the acceptance: Reviewer A on `snap13`

**REMEDIATION_REQUIRED** (0 CRITICAL, 1 HIGH), confined to the new notice detection. The fixes for round 9 hold.

| ID | Sev | Finding | Fix |
|---|---|---|---|
| H1 | HIGH | A short, real answer that mentions signing in or limits was thrown away as an account notice | It counts whether the agent answered the security line, which reviewers are now asked for too, and whether it used a tool or reported tokens. Text that speaks to the person about their account still counts. All 9 real answers of the reviewer are kept. An agent marked as unavailable is still used if there is no other. |
| M1 | MEDIUM | 12 of 14 sample notices were missed | All 14 are recognised |
| M2 | MEDIUM | "SECURITY: none; the token is logged now" was not shown | Only a bare "none" is left out |
| LOW | LOW | A notice with damaged Git data left the task RUNNING; a tool update in mid-sentence split a message | Fixed |

# Gate 6 review, first round

**NOT PASSED.** The numbers were confirmed. `G1-11` and `G4-01` failed, and `G1-02` was incomplete.

| ID | Finding | Fix |
|---|---|---|
| F1 | `setup` still read the routing mode from audit rows (`G1-11`) | Only the saved policy decides. `test_gate6_findings.py` |
| F2 | Being installed counted as VERIFIED, and registry and adapter disagreed about Codex (`G4-01`) | One place declares abilities (`providers/capabilities.py`). Nothing is VERIFIED except a sign-in that was checked. |
| F3 | The live turns used an earlier build | To be repeated in Gate 7 |
| F4 | No test edited in the middle of a line (`G5-03`) | Left, right, Home and Delete are tested in the pseudo-terminal |
| F5 | A review starts before the change is merged, unlike the text of `G3-02` | Deliberate; needs the owner's decision |
| F6 | A test that proved nothing, no test for markup in `/diff`, short answers taken for notices | Fixed |

A read-only step now runs in `READ_ONLY` mode if that is the chosen mode, instead of always in `PLAN`, so that both can be checked live.

# Minor items closed before the final review

The owner asked for every gap to be closed before live testing. Of the open LOW items, these are now fixed, each with a test that fails without the fix:

- A change that the owner merged, cherry-picked or copied themselves is recognised by `/verify` and closed. The question is whether the merge would still change anything.
- If the target branch was renamed or deleted, a run says where the change goes now.
- Old commits of a change that was moved to a rewritten branch are removed once it is merged.
- Docker's older `ENV NAME value` form is searched for passwords.

Still open, and accepted as limits:

- A rename that changes only letter case is not seen, because Git on macOS does not report it.
- A script that contains a NUL byte is shown as binary. `/diff` says that its content is not shown and asks the person to look at it.
- No fixed rule finds a wrong statement of a free model about code that exists. Every free answer says so and names the way to ask a senior agent.
- Projects whose Git filter or merge driver is a task runner or an interpreter are refused, with the reason.

# Check of the final build (`final/repo`, run `g6f`)

Three reviewers looked at the same build. None accepted it for Gate 6.

| ID | Reviewer | Sev | Finding | Fix |
|---|---|---|---|---|
| V1 | B | HIGH | No hosted free model could ever be used: nothing assigned the class that `FREE_ONLY` accepts | `agentos providers confirm-free <provider>`: a person at a terminal confirms that the account has no billing. For 30 days, ended by a new key, never for a model with a price. Blocked by default. Tests: `test_free_accounts.py` |
| V2 | B | MEDIUM | Speech, picture and guard models counted as able to answer; the topic check allowed too few tokens for models that think first | Left out by name (`is_chat_model`); 512 tokens. Cloudflare's text limit is read if it is given. NVIDIA models stay blocked while their limit is unknown |
| V3 | B | MEDIUM | The suggested scope was always `src/,tests/` | Made from the project's own folders (`suggested_scope`) |
| V4 | B | LOW | `/verify` ended an approval silently; files with two-letter names were not found; some notices were missed; unclear message for `tasks retry` | Fixed. Questions in other languages than English still go to a senior |
| H1 | A | HIGH | `/verify` after a merge by hand deleted unsaved edits in the workspace | Refused with the names of the files; `cleanup_after_merge` also refuses for every caller. Tests: `test_merged_by_hand.py` |
| M1 | A | MEDIUM | A merge that was undone, or dropped by a merge driver, counted as done | The edits must really be in the target (`contains_change`) |
| M2 | A | MEDIUM | The security review after a merge by hand did not see the change | It gets the diff of such changes too |
| M3 | A | MEDIUM | A short real answer could be taken for an account notice | Never if the agent used a tool |
| LOW | A | LOW | Missed notices; `/apply` before `/verify`; misleading `/approve` text; unknown agents could edit files | Fixed |
| N1 | Gate | HIGH | Ctrl+C or a crash during checks or a merge trapped the change | Settled at once, at the next start and at the next use; a merge is settled by asking Git. Tests: `test_offline_gate6_second_look.py` |
| N2 | Gate | HIGH | Command-line lists and record lookups crossed projects | Limited to the project of the current folder; `--all-projects` shows lists of all |
| N3 | Gate | P1 | Messages between sessions could not be delivered | Given to the agent with its next turn; `sessions deliver-pending` is removed |
| N4 | Gate | P3 | Memory history files overwrote each other; project memory was merged without a lock | Unique names, and one writer at a time |

Not changed, for the owner to consider after live testing: "Full Verification" in the release workflow could run checks without a senior turn, and a docs step could be left out when nobody asked for docs.
