# AgentOS: plan of actions

**Goal:** a hierarchical multi-agent orchestrator as described in `AGENTOS_CORRECTED_TARGET_ARCHITECTURE.md`. The comparison with the code is in `AGENTOS_ARCHITECTURE_ALIGNMENT_REPORT.md`, defects are in `FIXES_TO_PERFORM.md`.

**Rules:** connect what exists instead of building it twice. Each action needs a test. An action is ticked only when its test passes. No live agents or models before Gate 7.

**Now:** Phase 9c, the new terminal, and the first real use. **A tick** in Phases 1 to 8 means built, connected to the live commands, and passing its own tests. The reviews of Phase 9 unticked eleven points. Both reviewers then accepted the fixes. Phase 9b was reviewed in three rounds. On 22 December the first real free models answered. Real coding agents have changed nothing yet.

## Phase 0: Alignment
- [x] 0.1 Read the owner's documents; the newer version, with project memory, applies
- [x] 0.2 Map all components to the code
- [x] 0.3 Write the alignment report
- [x] 0.4 Create this plan and the fix record

## Phase 1: Open review findings (Gates 1, 3, 4)
- [x] 1.1 Approval of single free models, for 30 days, blocked after a reported cost (F-04)
- [x] 1.2 Direct model requests follow the same rules (F-03)
- [x] 1.3 Queue, log and routing reasons only of this project (F-05)
- [x] 1.4 Never touch a merge that a person started (F-01)
- [x] 1.5 Installation includes what Groq, Gemini and Codex need (F-02)
- [x] 1.6 Used-up agents: working commands, notices, waiting times (F-06, F-08, F-10, F-13, F-14, F-18)
- [x] 1.7 Busy providers are left alone, also in the next step (F-07)
- [x] 1.8 Approval tied to the key (F-09)
- [x] 1.9 File checks use the project's root (A-12)
- [x] 1.10 Later reverts are recognised (F-22)
- [x] 1.11 Low findings (F-15 to F-17, F-19 to F-21)

## Phase 2: Task contract, allocation, admission
- [x] 2.1 Store the full contract with every step (A-01)
- [x] 2.2 Allocator decides plane and role per step (A-02)
- [x] 2.3 One resource manager per terminal; leases for local and hosted models, research and tools (A-03)

## Phase 3: Routing and load balancing
- [x] 3.1 `CodingAgentRouter` chooses seniors live, with quota, author and recent turns (A-04)
- [x] 3.2 Every decision is saved with candidates, reasons, lease and outcome (A-04, A-06)
- [x] 3.3 Results per model, task type and role guide the score (A-06)
- [x] 3.4 Measured results replace the 7-billion rule (A-05)
- [x] 3.5 A weak answer goes to another model (A-07)

## Phase 4: Parallel work by several models
- [x] 4.1 Repair the parallel runner (A-09)
- [x] 4.2 Independent reading steps run side by side in live commands (A-08)
- [x] 4.3 Workflows split analysis, test design and research into separate child tasks
- [x] 4.4 Seniors can use several workers at once through MCP (A-23)

## Phase 5: Tools and research for all workers
- [x] 5.1 One tool registry and broker per project, with time limits (A-11)
- [x] 5.2 Path C: AgentOS looks up code, tests and symbols for the worker (A-10)
- [x] 5.3 Path B: a model proposes a tool call, AgentOS checks and runs it (A-10)
- [x] 5.4 Path A: direct tool calls, only for models where this was verified (A-10)
- [x] 5.5 Real research step with sources (A-13)

## Phase 6: Quality gate and supervision
- [x] 6.1 Outcomes of an answer: accepted, another try, or a senior. A step that nobody can do is blocked (A-14)
- [x] 6.2 One loop supervises the steps, hands work over and sets the final state. It is in the terminal code
- [x] 6.3 Answers of seniors go through the gate too. Their changes go through scope, checks and review (A-14)

## Phase 7: Project memory and shared context
- [x] 7.1 Safe outbox: ordered events, no silent loss, repeatable (A-16, A-17)
- [x] 7.2 Events for accepted steps, reviews, decisions, merges, issues (A-15)
- [x] 7.3 Graph: new kinds, provenance, project limits, automatic update, safe failure (A-19)
- [x] 7.4 Record of issues and fixes with their states
- [x] 7.5 Generated context files with index, hashes and ownership (A-20)
- [x] 7.6 One context packet per worker, for seniors and free models (A-15)
- [x] 7.7 Record what each worker got; reuse and send only changes (A-21)
- [x] 7.8 Repair `memory propose` (A-18)
- [x] 7.9 Tests of section 7.7

## Phase 8: Measurement
- [x] 8.1 Rates by model, role and task type; escalation, retry, rework (A-22)
- [x] 8.2 Senior-only comparison; "saved" only when both sides were measured (A-22)
- [x] 8.3 `agentos usage` shows observed, estimated and unknown separately

## Phase 9: Gate 6
- [x] 9.1 Full tests, Ruff, mutation check
- [x] 9.2 Installed package: clean install, upgrade, rollback, audit
- [x] 9.3 Independent reviews; fix and repeat
- [x] 9.4 Records and gap register match the evidence
- [ ] 9.5 Review packet and your acceptance
- [x] 9.6 Commit; push after your answer about the public repository
- [x] 9.7 Say "live testing ready" and stop

## Phase 9b: API models at senior level (your decision of 22 December)
- [x] 9b.1 A senior's answer is judged against its question; a refusal goes to another senior (F-78 to F-80)
- [x] 9b.2 You mark a model as senior level: `agentos models allow <provider> <model> --senior`
- [x] 9b.3 It joins the senior pool: choice, handover, quota, author and measurement like the other seniors
- [x] 9b.4 Plans and reviews by API seniors, also while a coding agent works in another window. Several at once for one objective is not built
- [x] 9b.5 Code changes by API seniors, inside the declared files, with checks and your approval
- [x] 9b.6 32,000 tokens per request for senior models, 8,192 for all others. Only keys with a free limit; the OpenAI API stays off
- [x] 9b.7 Tests, independent review, package check, commit

## Phase 9c: a terminal like Claude Code, and the first real use

- [x] 9c.1 Connect six providers with the owner's keys (typed by the owner) and allow seven services
- [x] 9c.2 First real answers: Gemini, Groq and Cloudflare work. SambaNova asks for a payment method. GLM on OpenRouter was busy
- [x] 9c.3 Repair what the first real use showed (F-105 to F-112)
- [x] 9c.4 Input box with menus for `/` and `@`, status line, mode key
- [x] 9c.5 Live view of steps, agents and models; answers with formatting that hides nothing
- [x] 9c.6 Decide about a change where it is shown; `/connect` and `/allow`
- [x] 9c.7 Review by two independent reviewers, and repairs
- [x] 9c.8 Check of the installed package
- [x] 9c.9 The owner tried it, liked it and approved the commit (`8f672f7`)

## Phase 10: Gate 7, with real agents
- [x] 10.1 You: hosted keys and sign-ins (six providers, Copilot, Antigravity, Codex)
- [x] 10.2 Benchmark set up: separate copies, hidden checks, a wrong and a right solution for each
- [x] 10.3 Fifteen rounds on five sample projects, with repairs after each
- [x] 10.4 Free models write changes; each part of a plan has its own worker; seniors review
- [x] 10.5 Security and acceptance reviews of the new parts, and repairs
- [x] 10.6 Full suite, package check, installation, acceptance review
- [ ] 10.7 Commit and push, after your OK
- [ ] 10.7b A round without any new fault. Needs a senior that can write: Antigravity again from 30 December, Copilot from 1 January, or Kiro
- [ ] 10.8 Small changes without a senior plan
- [ ] 10.9 Another senior that can write (Kiro, after your decision)
- [ ] 10.10 Comparison with senior-only runs; projects P2, P3, P5 and P6
- [ ] 10.11 Live safety tests of Antigravity and Codex (`G1-02`)
- [ ] 10.12 Final verdict and your sign-off

## Phase 11: any kind of project, not only code (your requirement of 23 December)

The tree stays as it is: AgentOS, then seniors, then free models. New is one general way for everything that is not program code. Design and sources: `docs/K_TREE_DESIGN.md`. This replaces the first plan with separate ways for texts and media, because fixed ways cannot fit every task.

- [x] 11.1 Record the requirement and find where AgentOS assumes code (F-213 to F-216)
- [x] 11.2 Research and design: a strong planner with weak workers, a central gate, checklists, sending errors back down
- [x] 11.3 Sort requests into code, small tasks, tasks with a plan, questions and reviews
- [x] 11.4 A senior divides the task into parts for up to three free models at once; small tasks need one senior turn
- [x] 11.5 Measure without a model: length, speaking time, required content, tables, media, numbers without a source
- [x] 11.6 A second free model answers yes-or-no questions; what is open goes up to the senior
- [x] 11.7 Programs run after a yes, in the sandbox of macOS, in a clone that is thrown away; first before the senior judges, then after it
- [x] 11.8 Codex can lead changes too, by dictated edits, so that no single senior is needed
- [x] 11.9 Results are shown before the merge; pictures, sound, video and plain texts can be opened, pages and tables are shown in the Finder
- [x] 11.10 Sample projects with hidden checks: posts, scripts, sales report, video, launch package, rewriting, website, notes (`gate-7-rounds.md`)
- [x] 11.11 Security review: accepted with conditions, conditions repaired
- [x] 11.12 Acceptance review: refused four times, then accepted with conditions, conditions repaired
- [ ] 11.13 Compare with a senior alone. Begun with four single runs: in real quota 21% less for a report and 17% less for code, 26% more for a launch package of short texts. Missing: repeated runs, and for texts a blind comparison by you
- [x] 11.17 Short texts without a senior: **not built**. Your roadmap of 24 December keeps the senior's review
- [x] 11.14 (as 12.3) Run the project's own checks before the senior reviews code, as programs already do. In `n3-c-3` a failed test was only found after the review and cost a second one
- [x] 11.15 Look at pictures (videos: M5.4), not only at their size and length
- [x] 11.16 Move and rename files on request (no deleting: M5.3), with the same yes and a way back

## Phase 12: better and cheaper (begun on 24 December with your yes)

Reasons and measurements are in `docs/IMPROVEMENT_REPORT.md`.

- [x] 12.1 Switch off Codex tools that a turn does not use (F-282)
- [x] 12.2 Plan and review in one session (F-283): tested nine times and **not built**. It saved practically nothing beyond 12.1 and had more faults
- [x] 12.3 Project's own tests and named files checked before the senior (F-275, F-284)
- [x] 12.4 Count quota instead of raw tokens (F-285). For choosing a senior nothing was needed: the share that the provider reports as left already decides
- [x] 12.5 Free models that hang rest longer after each failure (F-286)
- [x] 12.6 Follow-ups and corrections know the earlier wish, and a free model looks once more after the senior (F-278, F-279)
- [x] 12.11 Each sentence of a text is compared with the facts, by another model than the one that wrote it (F-292)
- [x] 12.7 The senior reviews only when needed: **not built**. Your roadmap keeps the review
- [x] 12.8 Memory of lessons (F-287), compared with and without it: `docs/AGENTOS_LEARNING_MEMORY.md`. Full-text search was not needed. The graph is not extended
- [ ] 12.9 A free model that can see looks at charts and pages (F-276): now phase 5 of the roadmap
- [ ] 12.10 Harder hidden checks, three runs each, blind judgement: now phase 1 of the roadmap

## AgentOS 2.0: your roadmap (since 24 December)

The phases, your gates and what already exists: `docs/ROADMAP_2_0.md`. Each phase begins with a look at the architecture and ends with its gate.

- [x] M0.1 Compare the roadmap with the code, so that nothing is built twice
- [x] M0.2 Baseline: `docs/BASELINE_ACCEPTANCE_REPORT.md`, with the reason for the 39% more for code
- [x] M0.2b Installed on 24 December, 18:51, with your yes
- [x] M0.3 Commit and push on your word of 25 December: `d434528`
- [ ] M0.4 Commit what came after it (needs a new yes)
- [x] M4.5 Three coding agents at once, each in a window of its own. Installed 25 December, 20:20
- [x] M4.6 A small, a medium and a large project against Codex alone, repaired and repeated until green: `docs/TREE_AGAINST_ONE_SENIOR.md`
- [ ] M4.7 The same three projects several times on one version, for a reliable number for the credit
- [x] M4.8 A short handover instead of the whole draft (owner's idea of 25 December): program code in full, of tests that passed only what each one checks, word for word. 29 to 43% less of a draft to read. Not measured in real runs yet
- [x] M4.9 The senior points out what is wrong, and free models repair it (owner's rule of 25 December). Built and reviewed twice. Not measured in real runs yet
- [ ] M4.10 The same for Antigravity and Copilot, which still correct files themselves when they lead
- [ ] M4.11 Three projects with the new flow, several times, with enough free supply. It stays only if it is cheaper and not worse
- [x] M2.1 Lessons from corrections, with your rules: `docs/AGENTOS_LEARNING_MEMORY.md`
- [x] M1.1 A record for each check: claim, source, place, result, who checked, stated or inferred. Installed 24 December, 22:29
- [x] M1.2 Ten harder cases, with a blind judge that was proven on 79 known solutions: contradictions, missing facts, wrong dates, changed numbers, conflicting instructions
- [x] M1.3 Dates, times, prices and other values compared across the files of a result. Names and swapped values are not, and that is said
- [ ] M1.4 Three runs of each benchmark task against the baseline: waits for free quotas (25 December)
- [x] M1.5 Blind check of `docs/BLIND_COMPARISON.md`, by three judges instead of you: 9 of 9 for the senior alone
- [x] M4.1 A step waits if what it needs has failed, and one owner for each file, also with several windows (F-320, F-321). Installed 24 December, 20:40
- [x] M4.2 As many free workers side by side as the accounts can take now, at most three, and the work is spread over the accounts. Installed 24 December, 23:02
- [x] M4.3 No plan for a single text (E-16): −56% senior quota on small texts. Installed 24 December, 22:29
- [x] M3.1 Switching an agent or a provider off (F-322). Installed 24 December, 20:40
- [x] M3.2 Quota known, used up or unknown, with a record and asked again while working; expired sign-in; "model not found"; longer rests after crashes (F-323 to F-326). Installed 24 December, 23:02
- [x] M1.6 One check at every door that keeps private files away from free models (F-342 to F-344, F-349). Installed 24 December, 22:29
- [ ] M4.4 Several results in one request without a plan (F-350, E-20): built, stays switched off. Rules about words fail on fresh requests, so next a second free model gets the one question "one result or several?"
- [x] M1.7 API models at senior level hear nothing private, and only facts can confirm a sentence (F-351, F-358, F-359). Installed 25 December, 00:19
- [x] M5.0 Your three decisions about pictures, browser and moving files, 24 December, 23:32: `docs/PHASE_5_DECISIONS.md`
- [x] M5.1 Free models look at pictures: made by AgentOS, and photos of the task. Installed 25 December, 02:37. **Open:** 8 of 10 broken pictures found by a real model (needs a model that you allow; the test is ready)
- [x] M5.2 A real browser for research and data, and for pages that AgentOS built. No sign-in, no forms. Installed 25 December, 02:37
- [x] M5.3 Move and rename files in a folder you name: always asks, shows the list, can be undone. Installed 25 December, 02:37
- [ ] M5.5 Who may read a file that the person names: clear no, clear yes, or one question (`docs/WHO_MAY_READ_A_FILE.md`, F-379, F-383). Next piece of work
- [ ] M5.4 Later, each with a decision or a need first: frames of videos, slides and PDF files as pictures; folders in a folder; web apps with a server of their own
- [x] M6.1 A fixed form and a register for experiments, with the refused ones: `docs/EXPERIMENTS.md`

## Waiting for you
| | Decision |
|---|---|
| 1 | Accept Gate 6 yourself, since Codex is not to be used as reviewer |
| 2 | Keep that reviews may start before the merge? Your design says so too |
| 3 | Antigravity and Codex stay switched on before their live safety tests? |
