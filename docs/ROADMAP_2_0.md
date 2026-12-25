# AgentOS 2.0: roadmap of the owner

Given by the owner on 24 December 2026, shortened here without changing its content. The order, the
gates and the rules are the owner's. What already exists and what is missing stands under each
phase, with evidence from the code.

**Goal:** take any task, understand it, plan it, delegate it, carry it out, check the result, learn
from mistakes, and do the next one better. "AgentOS must become better at completing work, not
simply better at managing agents."

## Phases

| Order | Phase | Owner's acceptance gate |
|---|---|---|
| 0 | Stabilize the present architecture: freeze the K-tree, record commit and version, separate real accounts from test ones, auditable provider runs, independent check of the security fixes, repeatable benchmark | All tests pass. No provider run that nobody expected. No change without ASK approval, no program without its own approval. Sandbox and credential tests pass. K-tree workflows work |
| 1 | Quality intelligence: seven dimensions (correctness, completeness, instructions, consistency, presentation, usability, safety), a record for each claim (source, place, result, confidence, stated or inferred), adversarial cases, blind evaluation | Three independent runs for each benchmark task, no regression, documented blind evaluation by a person |
| 2 | Learning memory: project, experience and execution memory; lessons from real failures; at most five for a worker; duplicates and contradictions found; useless ones retired; nothing private goes global without consent | The same tasks with and without lessons: better quality or less rework, and the extra context costs less than it brings |
| 3 | Provider and quota router: a record for each agent (quota, reset, sign-in, abilities, success, speed, failures, cost), learned assignment, health management, official sign-in only | Simulated outages, used-up quotas and expired sign-ins: nothing is lost, no limit is exceeded |
| 4 | Adaptive K-tree: number of workers from complexity, dependencies, quota, risk, history and cost of checking; each task with owner, input, output, dependencies, conditions, state and retries | Sequential, parallel, mixed and failed-dependency runs: no lost change, no double owner, no early merge |
| 5 | Beyond text and code: images, PDF, office files, visual check of pages, browser, file operations, other applications, each with explicit permission | Visual correctness, file integrity and permissions tested separately |
| 6 | Experiments: hypothesis, baseline, change, repetition, comparison, recommendation. AgentOS may propose, never change itself | Every adopted improvement has a baseline, repetitions, a measured benefit and a way back |

## Not to be built now

More graph, a vector database, more than three workers at once, several coding agents at once,
**removing the senior's review**, automatic push, switching accounts to get around limits, and an
orchestration that changes itself.

## Permanent rules

1. Each milestone begins with an architecture review and has explicit acceptance criteria.
2. Tests run before a stage advances. Failed tests are repaired, not bypassed.
3. Each optimization is measured against the previous accepted version.
4. No regression in FREE_ONLY, ASK, the sandbox or provider isolation.
5. No commit, push, deployment or change of a safety policy without explicit approval.
6. State files and the acceptance report are updated after each milestone.

## What exists and what is missing (24 December 2026)

Found by reading the code, in an independent review of the architecture. "Exists" means the code was
seen; a test is named where one proves it. No phase needs a new architecture.

### Phase 0: mostly there

See [BASELINE_ACCEPTANCE_REPORT.md](BASELINE_ACCEPTANCE_REPORT.md).

### Phase 1: measuring exists, a record of it does not

| Point | State | Next step |
|---|---|---|
| Correctness, completeness, instructions, safety | Exist: measured conditions, questions to a second model, each sentence against the facts, scope and approvals | Name the dimension with each result |
| Consistency | Within a file. Across files only the questions of the lead | Compare names, dates and numbers across files |
| Presentation, usability | Only length, size, "opens", columns | Needs a model that sees (phase 5) and your judgement |
| Record for each claim | **Missing.** Only a "no" is kept, as a line of text | One record for each check: claim, source, place, result, who checked, stated or inferred |
| Adversarial cases | Missing. The present hidden checks were passed 49 of 49 times before any review, so they no longer show a difference | Ten cases with contradictions, wrong dates and changed numbers |
| Blind evaluation | Three pairs wait in [BLIND_COMPARISON.md](BLIND_COMPARISON.md) | **Your answers** |

Confidence has to come from who checked (a program, another model, the author), never from a number
that the model gives itself.

### Phase 2: built now

| Your layer | Where it is |
|---|---|
| Project memory | Exists: Markdown files made from SQLite, earlier requests, open issues |
| Experience memory | **New:** lessons, see [AGENTOS_LEARNING_MEMORY.md](AGENTOS_LEARNING_MEMORY.md) |
| Execution memory | Exists: worker runs, routing decisions, provider turns, verdicts on drafts |

Separate folders for lessons, patterns and preferences are not used: they would be a second truth
beside SQLite. `LESSONS.md` shows the same, readable.

### Phase 3: exists for the most part

| Point | State | Next step |
|---|---|---|
| Quota, reset time, cooldowns that survive a restart, another provider instead, concurrency limits | Exist, tested in `test_senior_handover.py` | None |
| Learned success for a kind of task | Free models: yes. Seniors: one rate for everything | Later, there are too few runs |
| Sign-in that has expired | Partly: counts as "away for an hour" | Say it and ask you to sign in again |
| Backoff | Free models: longer each time. A senior that crashes always rests one minute | Lengthen it too |
| Switching an agent off | **Missing** for coding agents | One command |
| Circuit breaker | Cooldowns do its work, except for "model not found". A class for it is unused | Add that case, delete the class |

A new router or table would be a duplicate.

### Phase 4: the gate would not pass yet

| Point | State | Next step |
|---|---|---|
| Number of workers | From how the work divides and from risk. Not from quota or history | Fewer workers if few free models are available. Never more than three |
| Failed dependency | **Gap:** a part still runs if the part it needs has failed | Skip it and say so |
| One owner for a file | Within a plan, yes. **Gap:** two windows can both claim the same file; the merge checks would find it later | Claim in one step |
| No early merge | Exists | None |

### Phase 5: built on 25 December, after your decision

| Part of the gate | State |
|---|---|
| Visual correctness | A free model that sees looks at charts, pictures and pages before the senior judges. **Open:** how well it sees is not measured, because no such model is allowed yet |
| File integrity | Moving and renaming in folders of yours: whole list, always a yes, nothing replaced or deleted, one command back |
| Permissions | Pictures, browser and folders each have a boundary of their own in `PRODUCTION_ARCHITECTURE.md`, section 5, and a switch or a question |

Not built: frames of videos, slides and PDF files as pictures, web apps with a server of their own, signing
in, forms, purchases and other applications. The last four need a new decision of yours.

### Phase 6: a form and a register

[EXPERIMENTS.md](EXPERIMENTS.md): the form is filled in before the first run, and refused ideas stay in the
list. `agentos usage compare` compares the tokens of two runs. An engine is not needed.

## Order from here

1. **Phase 1:** record for each claim and harder cases. Every later gate depends on measuring
   quality, and the present checks no longer show a difference.
2. **Phase 4, small repairs:** failed dependencies, one owner for a file.
3. **Phase 3, small repairs:** switching an agent off, expired sign-in, "model not found".
4. **Phase 5:** decided by you on 24 December, 23:32, see [PHASE_5_DECISIONS.md](PHASE_5_DECISIONS.md).

**State on 24 December, 21:00:** failed dependencies, one owner for a file and switching agents off are
installed. Phase 1 is reworked after a rejection and under review. Phase 3 and the number of workers are built
and wait for their review.

## Decisions that came with this roadmap

- The senior's review stays. Items 11.17 and 12.7 of the plan are closed.
- Accounts are not switched to get around limits. When a quota is used up, AgentOS used to suggest
  signing in with another account; **whether that hint should go is open**.
