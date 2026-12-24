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
| F-141 | High | Copilot and Antigravity end their whole turn when one request is refused, such as a mistyped path. The step was lost. AgentOS now explains the refusal and lets them go on, up to three times | FIXED_PENDING_VERIFICATION | 10 |
| F-142 | High | Free models that called a tool nobody offered (`gpt-oss`) gave an empty answer or an error. What they wanted to read is now looked up for them | FIXED_PENDING_VERIFICATION | 10 |
| F-143 | High | Good free models were left out for a week because of answers that AgentOS itself had misread. Verdicts now belong to a version of the questions, and only clearly poor results exclude a model | FIXED_PENDING_VERIFICATION | 10 |
| F-144 | High | An API model at senior level could do one action per request, but free plans count requests. One reply can now hold up to six actions | FIXED_PENDING_VERIFICATION | 10 |
| F-145 | Medium | A long internal error ("Event loop is closed") was shown, because the connection to Gemini was never closed | FIXED_PENDING_VERIFICATION | 10 |
| F-146 | Medium | A greeting was planned as a question about the code and cost 46,281 Copilot tokens. It is now answered without any model | FIXED_PENDING_VERIFICATION | 10 |
| F-147 | Medium | "Monthly quota exceeded" was read as one hour of waiting | FIXED_PENDING_VERIFICATION | 10 |
| F-148 | Medium | After signing in with another account, AgentOS went on waiting for the old one. It now reads what is left from Antigravity and Codex, which costs no turn | FIXED_PENDING_VERIFICATION | 10 |
| F-149 | Medium | Agents were not told that AgentOS runs the checks, so they asked to run commands and were refused | FIXED_PENDING_VERIFICATION | 10 |
| F-150 | High | The current Antigravity (1.6.1) could change no file at all: it names the fields of a request differently and sends them twice, so AgentOS refused every edit. Requests of exactly the recorded shape are now understood, any other one is still refused | FIXED_PENDING_VERIFICATION | 10 |
| F-151 | High | Free models saw only about 1,900 tokens of a request that allows 8,192, because AgentOS counted four times too many. Their answers were general phrases. They now get whole files as far as the 8,192 tokens of a request allow | FIXED_PENDING_VERIFICATION | `test_free_team.py`; measured with real requests |
| F-152 | High | An "analysis" that only repeated the question, and a "draft" without code that claimed to have run tests, were accepted. An explanation now has to quote real code, and a draft has to be a change that AgentOS can apply | FIXED_PENDING_VERIFICATION | `test_free_team.py`, `test_benchmark_findings.py`, `test_saving_senior_credit.py` |
| F-153 | High | The senior did nearly all the work itself (127,877 tokens, 0% of the draft used). A free model now writes the change, AgentOS checks and applies it in the worktree, and the senior reviews it | FIXED_PENDING_VERIFICATION | real run 6: 65% fewer senior tokens, the same 15 of 15 hidden checks. Part of that comes from less reading and less thinking, not from free models |
| F-154 | High | Antigravity could never reach its free workers: it called another server with the same name from the person's settings. Each run now has a server name of its own, and only that one tool is allowed without asking | FIXED_PENDING_VERIFICATION | `test_free_team.py`; real run 5 |
| F-155 | High | Seniors always worked at the highest thinking level, also on small reviews (3 to 32% of the measured tokens). The level now follows the step: low for a checked change, high for security, hard work and second tries | FIXED_PENDING_VERIFICATION | `test_free_team.py` (`thinks`) |
| F-156 | High | One free model was asked for a whole program and its answer was cut off. The architect now divides the plan, and each part gets a free worker of its own | FIXED_PENDING_VERIFICATION | `test_free_team.py` (`part`) |
| F-157 | Medium | The next step got only the first 4,000 characters of a plan | FIXED_PENDING_VERIFICATION | `test_free_team.py` |
| F-158 | Medium | A change whose checks only wait for permission was called CHECKS_FAILED. The command still ends with 1, because the change is not checked yet | FIXED_PENDING_VERIFICATION | `test_benchmark_findings.py` (`ready_change`) |
| F-159 | Medium | Good answers were refused because they named a new variable or a file that begins with a dot | FIXED_PENDING_VERIFICATION | `test_free_team.py` (`suggested`, `dot`) |
| F-160 | Low | After Ctrl+C a job of a free model still counted as running | FIXED_PENDING_VERIFICATION | `test_free_team.py` (`jobs_of_a_run`); second security review |
| F-161 | Critical | A prepared repository could make AgentOS overwrite a file outside the project, through a planted link with a name that could be known in advance | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`planted_link`); found by the security review of 23 December |
| F-162 | High | A change of a free model that failed halfway left files behind, and nobody was told | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`leaves_nothing_behind`, `undone`) |
| F-163 | High | Lines that read like instructions were taken out of the change that a senior reviews, but stayed in the file | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`sees_every_line`, `overlook`) |
| F-164 | High | A free model's change could land after the run had ended, without any review | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`late_worker`, `orphaned`) |
| F-165 | Medium | In ASK mode the question showed only the beginning of a long change | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`sees_all`) |
| F-166 | Medium | A free model could end its analysis like a plan and so hand out work | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`hand_out`) |
| F-167 | Medium | Free models could write files that steer an agent or run by themselves (`AGENTS.md`, `conftest.py`, `.pth`) | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`overlook`) |
| F-168 | Medium | For security work a free model could still be asked for code through the senior's tool | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`security_work`) |
| F-169 | High | Edits of Antigravity in several places of one file were refused, which cost it many tokens | FIXED_PENDING_VERIFICATION | `test_benchmark_findings.py` (`antigravity_may_change`); real run 8 |
| F-170 | High | A correction of one line cost 162,000 senior tokens. Reading was 83% of it and thinking 9%. Nobody had said how the checks run, and most jobs for its workers were refused (F-191) | FIXED_PENDING_VERIFICATION | `test_free_team.py` (`checks_are_known`, `two_tries`) |
| F-171 | Medium | Failed checks went straight to a senior. A free model now tries the repair first | FIXED_PENDING_VERIFICATION | `test_free_team.py` (`repairs_what_was_not_accepted`); in the real run three free models failed first, see F-177 |
| F-172 | Medium | A part of a program counted as security work because "validate" and "validation" were taken for two hints | FIXED_PENDING_VERIFICATION | `test_free_team.py` (`one_hint`) |
| F-173 | Medium | When all free plans had reached their limit for the minute, a senior wrote the part instead of waiting 45 seconds | FIXED_PENDING_VERIFICATION | `test_free_team.py` (`next_minute`) |
| F-174 | Medium | The only senior that can write was used for planning while Codex had its whole quota | FIXED_PENDING_VERIFICATION | `test_free_team.py` (`cannot_write`) |
| F-175 | High | Local models refused the larger packets, because they still counted tokens four times too high | FIXED_PENDING_VERIFICATION | `test_second_review_findings.py` (`normal_files`) |
| F-176 | Medium | Free models that can only write short answers were asked for whole changes and failed | FIXED_PENDING_VERIFICATION | `test_stage3_gate4.py` (`drafts_a_change`); failed in run `r9a` before the repair |
| F-177 | Medium | A free model could not add a test to an existing file, because it had to quote the end of the file exactly | FIXED_PENDING_VERIFICATION | `test_benchmark_findings.py` (`add_to_end`); found in real run 10 |
| F-178 | Low | After a merge from the command line, the objective stayed planned although every step was done | FIXED_PENDING_VERIFICATION | `test_cli_and_terminal.py` (`ends_the_objective`); real run 10 |
| F-179 | Low | Answers of agents named files by the long path of AgentOS's own copy | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`applied_again`); real run 10 |
| F-180 | High | In ASK mode, every edit of an agent was shown as raw data instead of removed and added lines | FIXED_PENDING_VERIFICATION | `test_benchmark_findings.py` (`removed_and_added_lines`, `left_out_of_an_edit`); real run 12 |
| F-181 | Medium | The plan ended with raw data for the workers, which means nothing to a person | FIXED_PENDING_VERIFICATION | `test_benchmark_findings.py` (`parts_of_a_plan`); real run 12 |
| F-182 | Medium | The list of steps named a model whose answer was not used, and ticked off a step that a senior still had to do | FIXED_PENDING_VERIFICATION | `test_guided_terminal.py` (`board_shows`); real run 12 |
| F-183 | Medium | A senior's own remark that a change decides about access did not stop free models from writing it | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`names_access`, `plain_input`); second and third security review |
| F-184 | Medium | Check commands went into prompts as they were: with keys, line breaks and any length | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`shown_as_data`); second security review |
| F-185 | Low | The list of files that a free model may not write could be passed with a link or with joined letters that macOS treats as the same name | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`known_by_both_names`); second security review |
| F-186 | Medium | A free model could be asked to repair a security problem that a person or a reviewer had named | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`named_security_problem`); fails without the repair; third security review |
| F-187 | Medium | After a change of agent, the free model's change was applied twice, or the next senior was not told what to review | FIXED_PENDING_VERIFICATION | `test_worker_patch_security.py` (`applied_again`); fails without the repair; second and third security review |
| F-188 | High | The files suggested for a step left out what the plan names, such as `pyproject.toml`. Pressing Enter threw away the work of all free models, and nobody was told | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`plan_names`, `person_names`); acceptance review of 23 December |
| F-189 | High | One file that was not released made AgentOS drop the whole change. The rest is used now, and the person hears what is left out and why | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`not_released`, `in_silence`, `hears_why`); acceptance review of 23 December |
| F-190 | High | In ASK mode, a change of more than 400 lines was thrown away without a question. It is now decided file by file | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`file_by_file`); acceptance review of 23 December |
| F-191 | High | After eight jobs, finished ones included, every further job of a step was refused. A divided plan used that up. The limit is 24 now | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`after_a_divided_plan`); acceptance review of 23 December |
| F-192 | High | After Ctrl+C or a busy provider, the parts of a plan were refused as duplicates, and a senior wrote everything | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`after_a_stop`); acceptance review of 23 December |
| F-193 | Medium | Two free models worked at the same time, not three as you asked and as the texts said | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`three_free_models`); acceptance review of 23 December |
| F-194 | Medium | If files had to be shortened for a free model, the shared memory was left out completely. It keeps a twelfth of the room now | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`keeps_its_place`); acceptance review of 23 December |
| F-195 | Medium | Seven connections in the new code could be removed without a failing test | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py`, the second half of the file; each fails without its connection; acceptance review of 23 December |
| F-196 | High | Free models that write a part of a plan never saw what you asked for, only the senior's summary ("exactly as specified"). They guessed | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`asked_for`); real run 13 and the comparison with free models only in `gate-7-rounds.md` |
| F-197 | Low | In the question about an edit, indentation was written as `[9 spaces]`, and an empty old text was shown as a removed line | FIXED_PENDING_VERIFICATION | `test_benchmark_findings.py` (`removed_and_added_lines`); real run 13 |
| F-198 | Medium | When a review found something after the merge, the terminal only said that everything is done | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`after_the_merge`); real run 13 |
| F-199 | Medium | File names that a free model chose stood in the senior's instructions as plain text and could steer the review | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`is_no_instruction`); second acceptance review |
| F-200 | Medium | Files that you say should stay as they are were suggested for change | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`stay_as_it_is`); second acceptance review |
| F-201 | Medium | After a change of agent, the next senior did not hear which files were left out | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`next_senior_hears`); second acceptance review |
| F-202 | Medium | A very long request pushed the files out of what a free model sees | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`does_not_push`); second acceptance review |
| F-203 | Low | A file too long to judge was reported as one that you did not want | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`too_long_to_judge`); second acceptance review |
| F-204 | Medium | An analysis was refused because it named a new file that your own request asks for | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`no_invention`); real run 14 |
| F-205 | High | A free model that wrote its own files correctly and tests as well was refused completely, because another model does the tests. Its own files are used now | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`own_part`); real run 14 and repeats with free models only |
| F-206 | Medium | A provider that did not answer in time was not tried again after a pause, and the reasons for refusing earlier answers were lost | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`not_answer`, `keeps_the_reasons`); real run 14 |
| F-207 | Medium | In ASK mode, an agent could send an edit whose shown form differs from what it asks for. Such a request is now shown completely | FIXED_PENDING_VERIFICATION | `test_benchmark_findings.py` (`left_out_of_an_edit`, `not_called_an_addition`); last security review |
| F-208 | Medium | A key that you type into a request reached free models. It is hidden now, as it was for seniors | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`key_that_the_person_typed`); last security review |
| F-209 | Medium | The wording that AgentOS suggested for repairing a review's finding did not count as security work | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`counts_as_security_work`); last security review |
| F-210 | Low | A plan could suggest the whole project as files to change; new files that could not be committed were missing after a change of agent; long runs of spaces in the question about a change | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`whole_project`, `could_not_be_saved`, `spaces_cannot`); last security review |
| F-211 | Medium | An analysis was refused because it proposed the usual test file for a file you asked for | FIXED_PENDING_VERIFICATION | `test_no_work_is_lost.py` (`no_invention`); real run 15 |
| F-212 | Low | In the question about a change, unchanged lines lost their indentation | FIXED_PENDING_VERIFICATION | `test_guided_dead_ends.py`; real run 15 |
| F-213 | High | Every request to write something is planned as a software feature: map the code, edge cases, architecture, tests. A LinkedIn post got twelve test cases for a CSV import | FIXED_PENDING_VERIFICATION | `test_k_tree.py` (`every_request_finds_its_way`); real runs `m1-c-3`, `w3-c-1`, `q1-c-1` |
| F-214 | High | Texts are not judged as texts. Nothing checks a word limit, a required ending, words to avoid, or claims that the project's facts do not support | FIXED_PENDING_VERIFICATION | `orchestration/outcome.py`, `services/tree_work.py`; `test_k_tree.py`; real runs `w1-c-2`, `m1-c-3` |
| F-215 | High | A Python video job can be written but not carried out: agents may not run commands, only approved checks run, and media files that Git does not track are missing in the separate copy | FIXED_PENDING_VERIFICATION | `services/outcomes.py`, `security/sandbox.py`; real runs `v1-c-7` and `d1-c-3`, 7 of 7 each |
| F-216 | Low | Terminal, guide and prompts speak of code, files and tests also when the work is a text | FIXED_PENDING_VERIFICATION | wording of the general way; screens of the real runs read |
| F-217 | High | A whole plan was refused because one of its parts named no file, or a file twice | FIXED_PENDING_VERIFICATION | `a_plan_is_put_right` |
| F-218 | Medium | The lead copied empty values from the example ("0 pixels wide"), which then counted as conditions | FIXED_PENDING_VERIFICATION | `condition_without_sense` |
| F-219 | High | A script used packages that are installed but do not start, or that this Python does not have | FIXED_PENDING_VERIFICATION | `cannot_start`, `planning_starts_nothing`; `v1-c-7` |
| F-220 | High | The Python of a project was started as the one behind it and lost its packages | FIXED_PENDING_VERIFICATION | `python_of_a_project_keeps` |
| F-221 | Medium | A damaged picture was only "not measured" and passed | FIXED_PENDING_VERIFICATION | `media_is_read_from_its_header` |
| F-222 | Medium | A script held its findings as fixed text instead of working them out | FIXED_PENDING_VERIFICATION | plan and judge prompts; `d1-c-3` |
| F-223 | High | Only Copilot and Antigravity could lead a change. With both without quota, everything stood still | FIXED_PENDING_VERIFICATION | Codex leads by dictated edits; `reads_can_lead` |
| F-224 | Medium | A "60 second script" of 20 seconds passed. "30 to 30 seconds" could not be met by anybody | FIXED_PENDING_VERIFICATION | `two_sides`; `m1-c-3` |
| F-225 | High | My own test runs started the real Codex on your account (three tests, a few turns) | FIXED_PENDING_VERIFICATION | `_refuse_replaced_codex`; suite without a real agent |
| F-226 | High | A lead that can only read named faults and left them, because it thought it could change nothing | FIXED_PENDING_VERIFICATION | `names_a_problem_has_to_solve_it` |
| F-227 | High | A program first ran after the senior had judged it, so a crash was found too late | FIXED_PENDING_VERIFICATION | first run before the lead; `crashes_goes_back_down`; `d1-c-3` |
| F-228 | Medium | A free model repaired one removed function with another removed one and went back again | FIXED_PENDING_VERIFICATION | it is told what failed, sees versions, and another model is asked |
| F-229 | High | A lead rewrote a program and never learned that its own version crashed | FIXED_PENDING_VERIFICATION | `learns_what_its_own_version_did`; seen in `v1-c-6` |
| F-230 | High | After the review, a free model rewrote half a text to meet a limit, and invented facts | FIXED_PENDING_VERIFICATION | no free model changes a text after the review any more, the senior gets the measurement once; `goes_back_to_the_lead`; seen in `w2-c-2` |
| F-231 | Medium | A Hindi script had to contain the English words "offline" and "free" | FIXED_PENDING_VERIFICATION | `a_meaning_is_not_a_word` |
| F-232 | Medium | One bracket too many in the answer of Codex cost a whole second answer | FIXED_PENDING_VERIFICATION | `one_bracket_too_many`, tried on the real answer |
| F-233 | Medium | A script that reads its own input was reported as a danger and cost a security review | FIXED_PENDING_VERIFICATION | `needs_no_security_review` |
| F-234 | High | Tokens of a Codex turn with several requests were counted too low, and so were tokens of a second answer | FIXED_PENDING_VERIFICATION | `counted_whole`; records of rounds 12 and 14 and of `d1-c-1` corrected |
| F-235 | High | The program did not start any more, because of imports in a circle. No test noticed | FIXED_PENDING_VERIFICATION | `each_part_can_be_loaded_first` |
| F-236 | Medium | A free model that hangs held the person up for minutes | FIXED_PENDING_VERIFICATION | 75 seconds; `hangs_holds_nobody_up` |
| F-237 | Critical | Planning started the Python that a project brings along, without a yes | FIXED_PENDING_VERIFICATION | security review 1; `planning_starts_nothing` |
| F-238 | Critical | A program could lead AgentOS out of its copy with links: files of the person moved, deleted or written | FIXED_PENDING_VERIFICATION | security review 1; `cannot_lead_agentos_out` |
| F-239 | Critical | The sandbox was a list of what is forbidden, with ways around it: other apps, terminals, all private files | FIXED_PENDING_VERIFICATION | only what is named is allowed; `held_back_by_macos` tries 15 ways out |
| F-240 | High | A project could claim the sandbox for its own commands, and an argument could hide the command on the screen | FIXED_PENDING_VERIFICATION | `cannot_claim_the_sandbox` |
| F-241 | High | A security warning after the edits of Codex was thrown away | FIXED_PENDING_VERIFICATION | `a_warning_after_the_edits_is_heard` |
| F-242 | High | Files outside the project could reach a model: through a path that an agent names, or a link | FIXED_PENDING_VERIFICATION | `links_lead_no_model_out`, `what_a_link_leads_to` |
| F-243 | High | "Only admins may edit posts" counted as a text, so free models could write access rules | FIXED_PENDING_VERIFICATION | `access_rules_of_a_program` |
| F-244 | High | "Checks passed" covered files that nobody had measured | FIXED_PENDING_VERIFICATION | `each_file_was_looked_at`, `only_reads_is_not_checked` |
| F-245 | High | Results were not bound to the version that made them, and could steer other tools | FIXED_PENDING_VERIFICATION | `only_what_this_version_made`, `steer_other_tools` |
| F-246 | High | A review whose corrections were lost counted as a review | FIXED_PENDING_VERIFICATION | `stops_in_the_middle` |
| F-247 | Medium | Tables with private data went to free models although nobody had named them | FIXED_PENDING_VERIFICATION | `links_lead_no_model_out` |
| F-248 | High | A result could replace `Cut.mp4` by `cut.mp4`, which are one file on a Mac | FIXED_PENDING_VERIFICATION | second review; `never_replaces_a_file` |
| F-249 | High | A repair changed files without the yes that ASK promises | FIXED_PENDING_VERIFICATION | second review; `same_yes_as_any_other_change` |
| F-250 | High | A sandboxed program could read the environment of other programs, where keys can be | FIXED_PENDING_VERIFICATION | found by trying it; two rules together stop it; `held_back_by_macos` |
| F-251 | Medium | A child process could outlive its program and change the copy after the review | FIXED_PENDING_VERIFICATION | third review; programs run in a clone that is thrown away; `nothing_of_a_program_stays` |
| F-252 | Low | With Hindi text, the live view shows a line several times. Seen in my own recorder; not yet checked in Terminal | OPEN | run `w2-c-2` |
| F-253 | Critical | "Write a post based on brand.md" replaced brand.md by the post, and the checks passed | FIXED_PENDING_VERIFICATION | acceptance review 1, 3 and 4; `orchestration/targets.py`; `file_to_read`, `to_be_changed`, `both_have_to_agree`; `k1-c-2` |
| F-254 | High | A plan for new posts used the name of a post that was there | FIXED_PENDING_VERIFICATION | seen in `m1-c-5`; `something_new_overwrites_nothing`; the terminal names files that are there already |
| F-255 | High | The check by a second free model dropped out without a word: nobody was free, a program makes the file, or a repair followed | FIXED_PENDING_VERIFICATION | `nobody_answered_goes_up` |
| F-256 | High | Before the merge, only the script was shown and not what it had made | FIXED_PENDING_VERIFICATION | `sees_what_a_program_made`; `d1-c-4` |
| F-257 | High | A person could be told "no network", and a page made by the program would still send data when opened | FIXED_PENDING_VERIFICATION | security reviews 4 to 6; pages are only shown in the Finder; `security/pages.py` with 34 pages as tests |
| F-258 | High | Hidden marks of a result can choose the app that opens it | FIXED_PENDING_VERIFICATION | `brings_no_hidden_marks` |
| F-259 | High | A deletion that did not fit counted as done | FIXED_PENDING_VERIFICATION | `deletion_that_does_not_fit` |
| F-260 | High | Two results in one small wish, and only one was made | FIXED_PENDING_VERIFICATION | `two_results_are_not_small` |
| F-261 | High | A correction of code without tools did not show every file of the change | FIXED_PENDING_VERIFICATION | `shows_every_file_of_the_change` |
| F-262 | High | An edit could land in the wrong place after equal lines were left out | FIXED_PENDING_VERIFICATION | came in and out on 24 December; `half_a_line_too_many` |
| F-263 | High | A length that belongs to something else became a limit: "an invitation for my 30 minute talk" | FIXED_PENDING_VERIFICATION | `length_is_read_without_a_model` |
| F-264 | High | The length of a script was lost when the free model did not pass it on | FIXED_PENDING_VERIFICATION | AgentOS reads plain lengths itself; `w2-c-4`, `w2-c-5` |
| F-265 | Medium | Free models added claims that sound good, such as "no account to set up" | FIXED_PENDING_VERIFICATION | one standing question compares every claim with the facts; `m1-c-4`, `m1-c-6` |
| F-266 | Medium | To get from 61 to 60 words, a free model took out the sentence with the open questions | FIXED_PENDING_VERIFICATION | no free model changes a text after the senior; writers get a target below the limit; `k1-c-1`, `k1-c-2` |
| F-267 | Medium | A file too long for the prompt was left out, and counted as reviewed | FIXED_PENDING_VERIFICATION | `does_not_fit_is_named` |
| F-268 | Medium | Tables from Excel and with other separators were read wrongly; "AI" was found in "said"; "€" was not found in "€5" | FIXED_PENDING_VERIFICATION | `tables_of_other_programs`, `short_words`; the last one was a fault of the coder, seen in `d1-c-6` |
| F-269 | Medium | Limits in other languages got an invented lower limit | FIXED_PENDING_VERIFICATION | `other_languages_have_one_side` |
| F-270 | Medium | "Make it shorter" after a merge did not know what "it" is | FIXED_PENDING_VERIFICATION | `make_it_shorter`; `w1-c-4` |
| F-271 | Medium | Websites, documents and choices were sorted as software, questions as architecture | FIXED_PENDING_VERIFICATION | `every_request_finds_its_way`; `s1-c-2` |
| F-272 | Medium | Private texts and tables went to free models because their names seemed to fit | FIXED_PENDING_VERIFICATION | `no_private_table_is_sent`, `private_is_only_named` |
| F-273 | Medium | The person was asked whether a script may run that could not start at all | FIXED_PENDING_VERIFICATION | `cannot_start`; `v1-c-10` |
| F-274 | Medium | Codex brings about 10,800 tokens of its own to each session, also where it only judges a text | FIXED_PENDING_VERIFICATION | short instruction and no tools for that; 4,608 tokens for the same question |
| F-275 | Medium | The project's own checks run only after the senior has reviewed code, so a failed test costs a second review | OPEN | seen in real runs |
| F-276 | Low | Charts are right but plain, for example without values at the axis. AgentOS cannot see that | OPEN | seen in real runs |
| F-277 | Low | "about.md is too long, cut it to 50 words" makes a new file instead of changing it | OPEN | seen in real runs |
| F-278 | Medium | A lead's edit can leave the old lines in, so that a report says everything twice. The conditions still pass | OPEN | seen in `d1-c-7`, follow-up; idea: find blocks that occur twice in what a program made |
| F-279 | Medium | After "it stands there twice", the correction also removed the one sentence that was asked for | OPEN | seen in `d1-c-7`; a follow-up has no conditions of its own for what the first wish asked |
| F-280 | Low | "Write three posts in the style of posts/first.md": a plan may still use that name for a new file. The terminal says so before | OPEN | last security look |
| F-281 | Medium | With words such as "latest", private tables could go to the research step | FIXED_PENDING_VERIFICATION | last security look; `no_private_table_is_sent` |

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
