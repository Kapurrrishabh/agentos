# Fixes to perform

Every known defect, with its state. **States:** `OPEN`, `IN_PROGRESS`, `FIXED_PENDING_VERIFICATION` (fixed and tested by me, not reviewed), `VERIFIED` (confirmed by a reviewer), `BLOCKED`.

Newest first within each group. Nothing is removed from this file.

## Found by the reviews of 22 December

| ID | Severity | Defect | State | Test or evidence |
|---|---|---|---|---|
| F-01 | High | Opening AgentOS can abort a merge that you started yourself, with your conflict resolution | VERIFIED | test_phase1_findings.py |
| F-02 | High | Groq, Gemini and Codex need packages that the documented installation leaves out | VERIFIED | README; checked with the package in Phase 9 |
| F-03 | High | `agentos inference run` could ask a priced model | VERIFIED | `test_free_models.py` |
| F-04 | High | Free confirmation covered a whole account instead of single models | VERIFIED | `test_free_models.py` |
| F-05 | Medium | Queue, log and routing reasons of other projects were shown | VERIFIED | `test_offline_gate6_second_look.py` |
| F-06 | Medium | If all seniors are used up, the named command does not work, because the step is marked failed | VERIFIED | test_senior_handover.py |
| F-07 | Medium | A busy hosted provider is asked nine times per step, and again at once in the next step | VERIFIED | test_phase1_findings.py |
| F-08 | Medium | A quota notice can still count as the answer when the agent reports tokens | VERIFIED | test_live_findings.py |
| F-09 | Medium | An approval of free models is not tied to a key given as an environment variable | VERIFIED | test_phase1_findings.py |
| F-10 | Medium | A network failure locks an agent out for too long | VERIFIED | test_senior_handover.py |
| F-11 | Medium | A handover between agents had no upper limit | VERIFIED | `test_senior_handover.py` |
| F-12 | Medium | A failed turn after real work could count as a used-up quota | VERIFIED | `test_senior_handover.py` |
| F-13 | Low | Very large or monthly waiting times are read wrongly | VERIFIED | test_senior_handover.py |
| F-14 | Low | Sentences about limits can count as a stopped agent | FIXED_PENDING_VERIFICATION | test_senior_handover.py |
| F-15 | Low | An invalid OpenRouter key is shown as healthy | FIXED_PENDING_VERIFICATION | test_phase1_findings.py |
| F-16 | Low | Errors of agents and providers are printed raw | FIXED_PENDING_VERIFICATION | test_phase1_findings.py |
| F-17 | Low | Model lists print hundreds of unusable models | VERIFIED | test_free_models.py |
| F-18 | Low | After a crash of an agent there is no handover; a named agent is used again although it is left out | VERIFIED | test_phase1_findings.py |
| F-19 | Low | Some picture and video models count as chat models | VERIFIED | test_free_models.py |
| F-20 | Low | Waiting messages enter a prompt without a size limit | FIXED_PENDING_VERIFICATION | no test of its own |
| F-21 | Low | Folder suggestions fail for folders with spaces, notebooks and Terraform | VERIFIED | test_saving_senior_credit.py, test_phase1_findings.py |
| F-22 | Medium | A change that was merged, completed and later reverted still counts as completed | FIXED_PENDING_VERIFICATION | test_phase1_findings.py |
| F-23 | High | `/verify` deleted unsaved edits after a merge by hand | VERIFIED | `test_merged_by_hand.py` |
| F-24 | High | Ctrl+C or a crash trapped a change in its checks or merge | VERIFIED | `test_offline_gate6_second_look.py`; see F-01 |
| F-25 | Medium | An undone merge counted as done; the security review did not see a change merged by hand | VERIFIED | `test_merged_by_hand.py` |
| F-26 | Low | Messages between sessions never arrived; memory history overwrote itself | VERIFIED | `test_offline_gate6_second_look.py` |
| F-27 | Low | Two memory folders, the memory lock and old versions of memory files were readable for other users of the Mac, inside a folder that was private | VERIFIED | `test_project_memory.py` (`private`); found in the installation log of run `g6j` |
| F-28 | Low | Subtasks given to a model appeared as steps of their own in the project memory | VERIFIED | `test_project_memory.py` (`subtasks`) |
| F-29 | Low | The check for secrets before a merge started one Git process per file, so a change with 300 files took over 15 seconds | VERIFIED | `test_git_blobs.py` |
| F-30 | High | Senior agents cannot really hand jobs to free models: the tool needs a task ID they are never given, and nothing tells them about it | VERIFIED | `test_orchestration.py` (`delegates`, `cannot_choose`) |
| F-31 | High | A model whose drafts are always thrown away is still asked, because each draft also counts once as accepted | VERIFIED | `test_saving_senior_credit.py` (`always_useless`) |
| F-32 | High | Answers rejected as off-topic are recorded as accepted, no other model is tried, and the tokens of that check are missing from the project's figures | VERIFIED | `test_orchestration.py` (`off_topic`, `usage_tells`) |
| F-33 | High | After your own commits, workers get outdated facts about the code | VERIFIED | `test_orchestration.py` (`own_commits`, `old_facts`) |
| F-34 | Medium | `routing explain` and `/routing` do not show the decisions for steps done by free models | VERIFIED | `test_orchestration.py` (`reason_for`) |
| F-35 | Medium | Every step with a security word goes to a senior, even plain reading; the scan of an audit costs a turn of its own | VERIFIED | `test_orchestration.py` (`security`) |
| F-36 | Medium | Several parts of the contract are stored but not used; the gate never answers `BLOCKED`, and its result for a senior's change is ignored | VERIFIED | `test_orchestration.py` (`really_applies`); the rest is under known differences in the alignment report |
| F-37 | Medium | `--senior-only` runs still get the tools for delegating to free models | VERIFIED | `test_orchestration.py` (`not_offered`) |
| F-38 | Medium | Prompts name completion codes of the whole workflow, also ones that do not fit the step | VERIFIED | `test_orchestration.py` (`told_only`) |
| F-39 | Low | The handoff file says that nobody has worked yet after a free model finished a step; the guide describes the first step of a feature wrongly | VERIFIED | `test_orchestration.py` (`handoff`) |
| F-40 | High | A senior agent can switch off your choice of local models only, so project text reaches a hosted model | VERIFIED | `test_security_review_findings.py` |
| F-41 | High | Free models can read secrets: private keys through the search, and files that Git ignores or that have less common names | VERIFIED | `test_security_review_findings.py` |
| F-42 | High | A free model can confirm invented names by searching for them first | VERIFIED | `test_security_review_findings.py` |
| F-43 | Medium | `/apply` can end a merge of yours that you resolved completely to your own side | VERIFIED | `test_security_review_findings.py` |
| F-44 | Medium | The shared context copy is written through links that were added later | VERIFIED | `test_security_review_findings.py` |
| F-45 | Medium | Your own text in shared or partly generated context files can be overwritten without a copy | VERIFIED | `test_security_review_findings.py` |
| F-46 | Medium | Ctrl+C while an answer is compared with the question leaves the step stuck | VERIFIED | `test_security_review_findings.py` |
| F-47 | Medium | A subtask that was cancelled while running still ends as completed | VERIFIED | `test_security_review_findings.py` |
| F-48 | Medium | A place for a model stays taken after a cancel or an error at the wrong moment | VERIFIED | `test_security_review_findings.py` |
| F-49 | Medium | One reply of a model can start any number of tool calls | VERIFIED | `test_security_review_findings.py` |
| F-50 | Medium | The memory misses a step that returns to an earlier state | VERIFIED | `test_security_review_findings.py` |
| F-51 | Medium | Two processes that record the same change of state can make one of them lose its work | VERIFIED | `test_security_review_findings.py` |
| F-52 | Medium | Tools read very large files completely | VERIFIED | `test_security_review_findings.py` |
| F-53 | Low | The downgrade of the newest migration cannot be written as an SQL file | VERIFIED | `test_security_review_findings.py` |
| F-54 | Low | Missing tests: search approval, unstaged edits during a merge, links when sharing is switched on | VERIFIED | `test_security_review_findings.py` |
| F-55 | Medium | `/cancel` keeps the files of a task reserved, which blocks later tasks, and its change could still be approved | VERIFIED | `test_orchestration.py` (`cancelling`); found while testing F-31 |
| F-56 | Low | The plan view can stop with an error when it compares two kinds of dates | VERIFIED | `test_orchestration.py` (`its_own_task`); found while testing F-30 |
| F-57 | Medium | Files that Git ignores still reached free models through links, other spellings, or if Git failed | VERIFIED | `test_security_review_findings.py`; found by the second security review |
| F-58 | Medium | A subtask cancelled just before its model fails ends as blocked | VERIFIED | `test_security_review_findings.py`; found by the second security review |
| F-59 | Medium | Cancelling at the wrong moment could take the only place for a coding agent until a restart | VERIFIED | `test_security_review_findings.py`; found by the second security review |
| F-60 | Medium | The secret check before a merge could read the wrong file if a name ends with a carriage return | VERIFIED | `test_security_review_findings.py`; found by the second security review |
| F-61 | Medium | A change cancelled in one window could come back when checks in another window ended, and be merged | VERIFIED | `test_security_review_findings.py`; found by the second security review |
| F-62 | Low | A running agent could cancel subtasks of other tasks by calling a tool it is not shown | VERIFIED | `test_security_review_findings.py`; found by the second security review |
| F-63 | Low | Instructions hidden in a free model's answer reached a senior that delegated | VERIFIED | `test_security_review_findings.py`; found by the second security review |
| F-64 | Low | If the graph file is lost, it stays empty until the code changes | VERIFIED | `test_security_review_findings.py`; found by the second security review |
| F-65 | Low | A file in the way of the shared copy stopped every update of the context files | VERIFIED | `test_security_review_findings.py`; found by the second security review |
| F-66 | High | A free model could be shut out for good although its answers were right, if the model that checks them failed | VERIFIED | `test_orchestration.py` (`blamed`, `another_judge`, `forgotten`, `second_try`); found by the second architecture review |
| F-67 | Medium | Antigravity was told to delegate where every such call is refused | VERIFIED | `test_orchestration.py` (`each_call`); found by the second architecture review |
| F-68 | Medium | Delegated drafts counted as successes and could hide useless drafts | VERIFIED | `test_orchestration.py` (`delegated_draft`); found by the second architecture review |
| F-69 | Low | Delegating was offered although no model could take a job | VERIFIED | `test_orchestration.py` (`shut_out`); found by the second architecture review |
| F-70 | Medium | After a merge the next session was told that nothing is left to do | VERIFIED | `test_orchestration.py` (`next_session`); found by the second architecture review |
| F-71 | Low | The architecture map listed a scope pattern as a file | VERIFIED | `test_orchestration.py` (`next_session`); found by the second architecture review |
| F-72 | Low | Plan, state file and guides disagreed about the loop and the outcomes of the gate | VERIFIED | Text corrected; found by the second architecture review |
| F-73 | High | If the model that checks an answer was busy, the step stopped with an error and no senior took over. An error in the fix for F-66 | VERIFIED | `test_orchestration.py` (`blamed`, `trouble_with`); found by the third architecture review |
| F-74 | Low | A cleaned answer without any text was handed to a senior as done; a file name with split letters was not listed; more names of files with secrets | VERIFIED | `test_security_review_findings.py`; found by the third security review |
| F-75 | Low | A defect during a first draft was only in the log, the log did not say where a defect was, and a defect while looking for local models stopped the objective | VERIFIED | `test_orchestration.py` (`trouble_with`); found by the fourth architecture review |
| F-76 | Medium | Messages between sessions that did not fit into a prompt were marked as delivered and lost (rest of F-20) | FIXED_PENDING_VERIFICATION | `test_security_review_findings.py` (`do_not_fit`); found when older fixes were confirmed |
| F-77 | Low | Rest of F-15, F-16, F-22 and A-19: wrong words for a refused OpenRouter key, raw provider errors, a change that was taken back counted as done, one graph query without project limit | FIXED_PENDING_VERIFICATION | `test_security_review_findings.py`, `test_phase1_findings.py`; found when older fixes were confirmed |
| F-78 | Medium | A senior's useless answer, such as "I cannot help with that", completes the step; no other senior takes over (rest of A-14) | VERIFIED | `test_senior_handover.py` (`useless`, `careful`); found when older fixes were confirmed |
| F-79 | Medium | `agentos run` ends with an error code although it produced a change that waits for review, if the reading steps were done by the senior | VERIFIED | `test_senior_handover.py` (`command_line`); found when older fixes were confirmed |
| F-80 | Low | "If you hit the rate limit ..." in an answer can count as an account notice (rest of F-14) | VERIFIED | `test_senior_handover.py` (`about_limits`); found when older fixes were confirmed |
| F-81 | High | If the free limit of an API senior is reached in the middle of a step, the step fails and no other senior takes over | VERIFIED | `test_api_seniors.py` (`middle`, `passes_the`); found by the review of Phase 9b |
| F-82 | High | Badly formed replies of an API senior count as a finished review, and a partial change as a finished one | VERIFIED | `test_api_seniors.py` (`odd`, `format`, `cut_short`, `changes_nothing`); found by the review of Phase 9b |
| F-83 | High | An API senior sees only the first part of a long file, and could replace the whole file with that part | VERIFIED | `test_api_seniors.py` (`every_part`, `replaced_by`); found by the review of Phase 9b |
| F-84 | High | Limits per minute end the step of an API senior instead of a short wait; Gemini's waiting time is not read | VERIFIED | `test_api_seniors.py` (`waited_for`, `gemini`); found by the review of Phase 9b |
| F-85 | Medium | The 32,000 tokens per request are counted so carefully that only about 6,000 real ones fit | VERIFIED | `test_api_seniors.py` (`stay_within`, `refuses`); found by the review of Phase 9b |
| F-86 | Medium | A senior's refusal is accepted if it also answers the security question; some short good answers are rejected | VERIFIED | `test_senior_handover.py` (`useless`, `careful`); found by the review of Phase 9b |
| F-87 | Low | AgentOS's own daily limit names the wrong time; `/providers` and `/agents` describe API seniors and left-out agents wrongly | VERIFIED | `test_api_seniors.py` (`daily_limit`); found by the review of Phase 9b |
| F-88 | High | An API senior that reports a cost, or whose approval was withdrawn, is still asked until the end of the step | VERIFIED | `test_api_seniors.py` (`approval_that_ends`); found by the review of Phase 9b |
| F-89 | Medium | A reply that only quotes an action, for example from a hostile file, is carried out | VERIFIED | `test_api_seniors.py` (`quoted`, `odd`); found by the review of Phase 9b |
| F-90 | Low | API seniors: files with CRLF line ends cannot be edited; the approval is logged as made by the system; allowing again does not say that the senior level stays; its review reaches the next agent uncleaned; an edit made while a person decides is overwritten | VERIFIED | `test_api_seniors.py` (`windows`, `hidden_secret`, `someone_else`); found by the review of Phase 9b |
| F-91 | High | An API senior that finishes without a result is asked again without end, until the daily limit | VERIFIED | `test_api_seniors.py` (`without_a_result`, `fixed_number`); found by the second review of Phase 9b |
| F-92 | Medium | Text between thinking tags vanishes from answers and changes of an API senior | VERIFIED | `test_api_seniors.py` (`thinking_tags`); found by the second review of Phase 9b |
| F-93 | Low | API seniors: a cut-off review can count; a file changed by someone else after reading can be replaced; the slower pace never ends | VERIFIED | `test_api_seniors.py` (`cut_off`, `changed_after_reading`, `waited_for`); found by the second review of Phase 9b |
| F-94 | High | The second limit per minute within an hour ends the step of an API senior, because repeated pauses are doubled | VERIFIED | `test_api_seniors.py` (`all_day_long`, `counts_tokens`); found by the second review of Phase 9b |
| F-95 | Medium | An API senior that finds the work of an earlier agent finished is told that nothing was done, and the step fails | VERIFIED | `test_api_seniors.py` (`earlier_agent`); found by the second review of Phase 9b |
| F-96 | Medium | API seniors send all old results again with every request, which uses up a free plan | VERIFIED | `test_api_seniors.py` (`again_and_again`); found by the second review of Phase 9b |
| F-97 | Medium | After a refusal for its size, a request that would fit is still refused | VERIFIED | `test_api_seniors.py` (`after_a_refusal`); found by the second review of Phase 9b |
| F-98 | Medium | AgentOS's own daily limit allows an API senior only one or two steps, and small jobs share it. It is now a setting, and both are counted apart | VERIFIED | `test_api_seniors.py` (`is_a_setting`); found by the second review of Phase 9b |
| F-99 | Low | A thinking model on a plan that counts tokens per minute may not finish a step, because short answers are cut off again and again | FIXED_PENDING_VERIFICATION | `test_api_seniors.py` (`thinks_long`); found by the third review of Phase 9b |
| F-100 | Low | Short waits of an API senior make small jobs avoid the same model for longer than needed | FIXED_PENDING_VERIFICATION | `test_api_seniors.py` (`small_jobs`); found by the third review of Phase 9b |
| F-101 | Medium | An API senior can still replace a file that is no longer in its request, after searches | FIXED_PENDING_VERIFICATION | `test_api_seniors.py` (`dropped_from`); found by the third review of Phase 9b |
| F-102 | Medium | Thoughts of a model count as its review if they contain a finding line | FIXED_PENDING_VERIFICATION | `test_api_seniors.py` (`thoughts`); found by the third review of Phase 9b |
| F-103 | Low | Waits of an API senior can exceed the time of a step | FIXED_PENDING_VERIFICATION | `test_api_seniors.py` (`handed_over`); found by the third review of Phase 9b |
| F-104 | Low | The daily limit of API seniors can be raised without a person | FIXED_PENDING_VERIFICATION | `test_api_seniors.py` (`is_a_setting`); found by the third review of Phase 9b |
| F-105 | High | `agentos connect` crashed for every hosted provider after the key was accepted (two wrong names in the code) | FIXED_PENDING_VERIFICATION | `test_connect_every_provider.py`, and the owner's six keys; found by the first real use on 22 December |
| F-106 | High | Groq answers could never be read: its real package returns them differently from the stand-in | FIXED_PENDING_VERIFICATION | `test_connect_every_provider.py` (`real_client`), and a real answer; found by the first real use on 22 December |
| F-107 | High | Requests to Gemini had no time limit, so an overloaded model blocked a step | FIXED_PENDING_VERIFICATION | `test_connect_every_provider.py` (`trouble`), `test_api_seniors.py` (`never_answers`); found by the first real use on 22 December |
| F-108 | Medium | An overloaded senior ended the step instead of waiting a little and handing over | FIXED_PENDING_VERIFICATION | `test_api_seniors.py` (`overloaded`); found by the first real use on 22 December |
| F-109 | Low | A provider that refuses the account, for example without a payment method, was asked again at every step | FIXED_PENDING_VERIFICATION | `test_connect_every_provider.py` (`refused`); found by the first real use on 22 December |
| F-110 | Low | After connecting a search key AgentOS said that searches are not available, and a busy OpenRouter model was not explained | FIXED_PENDING_VERIFICATION | `test_connect_every_provider.py`; found by the first real use on 22 December |
| F-111 | Low | An answer was rejected because it named a file that only a test creates | FIXED_PENDING_VERIFICATION | `test_saving_senior_credit.py` (`itself_names`); found by the first real use on 22 December |
| F-112 | Low | A refused permission was asked for a second time in `agentos run` | FIXED_PENDING_VERIFICATION | `test_guided_terminal.py` (`refusing`); found by the first real use on 22 December |
| F-113 | Medium | The terminal is far from what the owner asked for: no menu, no live answers, no decision where a change is shown | FIXED_PENDING_VERIFICATION | `test_guided_terminal.py`; found by the first real use on 22 December |
| F-114 | High | Pasted or typed-ahead keys answered the questions of the new terminal, up to a merge | VERIFIED | `test_guided_terminal.py` (`pasted`); found by the security review of the new terminal |
| F-115 | High | A long permission question was cut without saying so, and could still be allowed | VERIFIED | `test_guided_terminal.py` (`long_question`); found by the security review of the new terminal |
| F-116 | High | Hiding a secret could hide the line after it, and show an added line as unchanged | VERIFIED | `test_guided_terminal.py` (`disappears`); found by the security review of the new terminal |
| F-117 | Medium | Formatted answers dropped extra table cells, decoded hidden characters and changed `5*3*2` | FIXED_PENDING_VERIFICATION | `test_guided_terminal.py` (`hides`); found by the security review of the new terminal |
| F-118 | Medium | A slow model was left out longer each time, and two slow models blocked all of their provider | VERIFIED | `test_guided_terminal.py` (`slow_models`); found by the security review of the new terminal |
| F-119 | Medium | A new key did not end the pause of the senior models that the old key had caused | VERIFIED | `test_connect_every_provider.py` (`refused`); found by the security review of the new terminal |
| F-120 | Low | Live text could show the beginning of a secret; Windows line endings, link targets and long names after `@` | FIXED_PENDING_VERIFICATION | `test_guided_terminal.py`; found by the security review of the new terminal |
| F-121 | High | A refused request ended the whole turn of the real Copilot, without an answer | FIXED_PENDING_VERIFICATION | `test_stage3_provider_usage_events.py` (`refusal`); found by real use |
| F-122 | Medium | A senior that answers nothing failed the step instead of handing over | FIXED_PENDING_VERIFICATION | `test_senior_handover.py` (`says_nothing`); found by real use |
| F-123 | Low | The date that Codex names for its quota was not understood | FIXED_PENDING_VERIFICATION | `test_senior_handover.py` (`codex_names`); found by real use |
| F-124 | Medium | A good answer from the web was rejected because it named a file of Python itself | FIXED_PENDING_VERIFICATION | `test_saving_senior_credit.py` (`web_answer`); found by real use |
| F-125 | High | Keys typed ahead could allow a native check command | VERIFIED | `test_guided_dead_ends.py` (`refused_checks`); found by UX review |
| F-126 | High | A second Ctrl+C left a step that nothing could continue | VERIFIED | `test_guided_dead_ends.py` (`impatient`); found by UX review |
| F-127 | High | Refusing the checks led to wrong statements and a dead end | VERIFIED | `test_guided_dead_ends.py` (`checks`); found by UX review |
| F-128 | High | The end of a long review was cut off right before the question about merging | VERIFIED | `test_guided_dead_ends.py` (`long_review`); found by UX review |
| F-129 | High | New work after an undecided change spent a senior turn and then failed | VERIFIED | `test_guided_dead_ends.py` (`waiting_change`); found by UX review |
| F-130 | Medium | `/resume` did not go on, `hello` started a feature, messages without a way on, menus in small windows | VERIFIED | `test_guided_dead_ends.py`; found by UX review |
| F-131 | High | Ctrl+C did nothing while the project's checks ran | FIXED_PENDING_VERIFICATION | `test_guided_dead_ends.py` (`slow_check`); found by both reviews |
| F-132 | High | `/clear` and then `/diff` asked about merging without showing the change | FIXED_PENDING_VERIFICATION | `test_guided_dead_ends.py` (`always_shown`); found by UX review |
| F-133 | Medium | Ctrl+C at a permission question only refused that one request | FIXED_PENDING_VERIFICATION | `test_guided_dead_ends.py` (`at_a_question`); found by security review |
| F-134 | Medium | Two rare shapes of tables still lost a cell | FIXED_PENDING_VERIFICATION | `test_guided_terminal.py` (`hides`); found by security review |
| F-135 | Low | `/run` after `/plan` or refused checks led nowhere; a date of today paused an agent for a month | FIXED_PENDING_VERIFICATION | `test_guided_dead_ends.py` (`worked_through`), `test_senior_handover.py`; found by both reviews |
| F-136 | Low | A provider that asks for payment stayed listed as a free model | FIXED_PENDING_VERIFICATION | `test_connect_every_provider.py` (`refused`); found by the first real use |
| F-137 | Low | The live view showed a technical name and the same step twice | FIXED_PENDING_VERIFICATION | `test_guided_terminal.py` (`board`); found by the first real use |
| F-138 | Medium | Good answers of a real Gemini model were rejected and given to a senior, because it copied a label from the instructions | FIXED_PENDING_VERIFICATION | `test_saving_senior_credit.py` (`copies_the_label`); found by the first real use |
| F-139 | Low | "Can …? Explain when." was taken for a bug fix instead of a question | FIXED_PENDING_VERIFICATION | `test_saving_senior_credit.py` (`with_an_explanation`); found by the first real use |
| F-140 | Low | Special spaces in answers of models were shown as `\u202f` | FIXED_PENDING_VERIFICATION | `test_guided_terminal.py` (`special_spaces`); found by the first real use |

## Found while comparing the code with your design

| ID | Severity | Defect | State | Phase |
|---|---|---|---|---|
| A-01 | High | Contract fields of a step (parallel group, capabilities, write paths, risk) are dropped | VERIFIED | 2 |
| A-02 | High | The allocator's decision is not used; a fixed role list decides | VERIFIED | 2 |
| A-03 | High | Leases use fresh counters each run; models, hosted providers, research and tools take none | VERIFIED | 2 |
| A-04 | High | `CodingAgentRouter` is not used; the live choice saves no decision | VERIFIED | 3 |
| A-05 | High | A fixed 7-billion rule keeps smaller models from real work | VERIFIED | 3 |
| A-06 | Medium | Results are not kept per task type and role; decisions never get their outcome | VERIFIED | 3 |
| A-07 | Medium | After a weak answer the same model can be asked again | VERIFIED | 3 |
| A-08 | High | No live command runs independent steps side by side | VERIFIED | 4 |
| A-09 | Medium | The runner would run the root task and mark steps done too early | VERIFIED | 4 |
| A-10 | High | Free models cannot reach any tool | VERIFIED | 5 |
| A-11 | Medium | Tool handlers have no time limit; the project of a call is not checked | VERIFIED | 5 |
| A-12 | High | A file check used the wrong root, so `.git/config` could pass (through MCP) | VERIFIED | 1 |
| A-13 | High | The research step does no research | VERIFIED | 5 |
| A-14 | Medium | The quality gate knows only good or bad; for seniors its result is ignored | VERIFIED | 6 |
| A-15 | High | Accepted work never reaches memory or graph; seniors get no project memory | VERIFIED | 7 |
| A-16 | High | An outbox event of an unknown kind is marked done and lost; failed ones are not shown | VERIFIED | 7 |
| A-17 | Medium | The outbox overwrites the name of a task in the graph | VERIFIED | 7 |
| A-18 | Medium | `agentos memory propose` always ends in a conflict for existing files | VERIFIED | 7 |
| A-19 | Medium | Some graph queries are not limited to the project; a graph failure can leave a task running | FIXED_PENDING_VERIFICATION | 7 |
| A-20 | High | No generated context files, index, hashes or ownership | VERIFIED | 7 |
| A-21 | Medium | Nothing records what context a worker got | VERIFIED | 7 |
| A-22 | Medium | No rates by role, no senior-only comparison, saved tokens cannot be shown | VERIFIED | 8 |
| A-23 | Medium | MCP handles one request at a time, so a senior cannot use several workers at once | VERIFIED | 4 |
