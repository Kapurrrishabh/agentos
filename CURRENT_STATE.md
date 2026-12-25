# AgentOS: current state

**25 December 2026, 21:30.** This describes the working tree, which is also what is installed (`ddcd4158cfb7d1e9`). The last commit on GitHub is `d434528` from this afternoon; everything after it is not committed yet.

**AgentOS takes any task that ends in files, not only code,** and up to three seniors can work at the same moment, each in a window of its own. On 25 December three projects were built again and again, through AgentOS and with Codex alone: `docs/TREE_AGAINST_ONE_SENIOR.md`.

**In short:** the quality now reaches that of Codex alone (81 of 81 hidden checks in the last two rounds, Codex alone 80 of 81), with 27 to 36 tests in each program instead of 3. For small texts it costs about half the senior credit. **For programs a saving is not proven:** the middle values are 39% and 6% lower, but single runs cost up to 2.6 times as much as Codex alone.

The newest package passes 4,498 tests (2 skipped, 0 failed; run `h10`, two test files corrected and run again on the same package). It is installed on your Mac since 21:30; your database was backed up and its schema is unchanged. A clean installation and an upgrade work, and its packages have no known vulnerabilities. Eight internal reviews of today's work (security and code) found faults nearly each time; all of them are repaired.

**New tonight, on your rule that seniors judge and free models do the work:** Codex no longer writes corrections. It names what is wrong and what the right result is, free models write it, and Codex sees only what changed. Of tests that passed it reads only what they check, which is 29 to 43% less of a draft. **Whether that saves credit is not measured yet:** the free models had no quota left in the evening. The estimate from 25 real reviews is 9 to 42% less for a middle round, and nothing for short texts.

**New today:** three agents at once; whole files as plain text instead of JSON; a test for each rule of a request, written by free models and run before a senior reads; new programs can really be installed; a step waits for room instead of giving up.

**New at midday (Phase 12):** the senior costs about 15% less quota on average, every sentence of a text is compared with your facts, the project's tests run before the senior reviews, and follow-ups know your earlier wishes. Details and honest numbers: `docs/IMPROVEMENT_REPORT.md`, section 0.

**New in the afternoon:** AgentOS learns from corrections. What a senior corrects once becomes a short rule for the free models, once you have taken the change. Texts get better, the senior does not get cheaper: `docs/AGENTOS_LEARNING_MEMORY.md`. Your roadmap for AgentOS 2.0 is compared with the code in `docs/ROADMAP_2_0.md`; the baseline of phase 0 is `docs/BASELINE_ACCEPTANCE_REPORT.md`.

**New in the evening:** a single text needs no plan any more (56% less senior quota on small texts), you see what was checked and what was not (`/quality`), two windows cannot get in each other's way, agents can be switched off, quotas are shown as known, used up or not known, and one check keeps private files away from free models at every door. Full list: `docs/IMPROVEMENTS_SO_FAR.md`.

**New in the night (Phase 5, your decision of 24 December):** `agentos files sort ~/Downloads` with a list, a question and a way back; pages of a task are opened in an invisible browser without a network; charts, pages and your own photos can be looked at by a free model that sees. **For the last one you have to allow such a model first:** `agentos models allow cloudflare @cf/qwen/qwen3.8-27b`. How well it sees is not measured yet.

## 1. Architecture

```text
                        You: terminal or command line
                                    |
                  AgentOS: plan, choose, watch, hand over
                                    |
        +---------------------------+---------------------------+
   Codex (reads)               Antigravity                   Copilot        Gemini and others
   plans, reviews              divides, reviews, improves    the same       that you mark as senior
        +---------------------------+---------------------------+
                                    |
        +-------------+-------------+-------------+
   free model    free model    free model    research        up to 3 at once for each senior
   (Groq)        (Gemini)      (Cloudflare)  (web, pages)
        +-------------+-------------+-------------+
                                    |
      AgentOS checks every change and puts it into a separate copy of your project
                                    |
              senior reviews -> your checks -> you approve -> merge
                                    |
        SQLite -> project memory: Markdown files and knowledge graph, read by all
```

Up to three coding agents work at the same time, each in a window of its own and on another account, as long as 1 GB of memory is free. The steps of one task still wait for each other, so one task has one senior at work at a time and up to three free models.

| Part | What it does | Code |
|---|---|---|
| Orchestrator, workflows | Splits an objective into steps, each with a contract | `workforce/`, `orchestration/` |
| Routing | Chooses the senior or model, and saves why | `routing/`, `inference/router.py` |
| Limits | How much runs at once; pauses busy providers | `core/resources.py`, `inference/rate_limiter.py` |
| Tools and research | Checked look-ups for models, with sources | `tools/`, `research/` |
| Quality gate | Compares answers with your files | `delegation/quality.py` |
| Changes by free models | Checks exact edits and applies them inside the task's files | `delegation/patch.py`, `orchestration/parts.py` |
| Memory | Events, context files, graph, issue record | `database/events.py`, `memory/` |
| Lessons | Rules from corrections, for the next free models | `services/lessons.py` |
| Changes and safety | Worktrees, approval, secrets, permissions | `workspaces/`, `security/` |
| Any task (K-tree) | Plan as data, conditions, workers in waves, gates | `orchestration/tree.py`, `outcome.py`, `services/tree_work.py` |
| Programs that make a result | Run after a yes, in the sandbox, in a clone that is thrown away | `services/outcomes.py`, `security/sandbox.py` |
| Measurement | Results per model and kind of task; comparison | `observability/performance.py` |

**When a source is used up:** a senior without quota hands its task and files to the next one. A busy model is replaced by another. Codex only reads, but it can lead a change too: it dictates exact edits, and AgentOS applies them. If all three are used up, API models that you marked as senior take over plans, reviews and code changes. Only if none of all these is left does the work wait.

**Reading less:** AgentOS keeps short context files for each project (overview, state, plan, fixes, decisions, handoff). Each worker gets the parts it needs. `agentos memory show` prints them.

## 2. Connecting free models

You allow single models, never a whole provider. Inside AgentOS: `/connect` and `/allow`. In the normal terminal, for example for Groq:

```bash
agentos connect groq
```

```bash
agentos models discover
```

```bash
agentos models allow groq
```

An approval covers one model for 30 days. It ends earlier if the key changes or the model reports a cost. AgentOS cannot see whether your account has billing, so check that first. Models with a price stay blocked.

| Provider | State after the first real use |
|---|---|
| Groq | Works, usually in 1 to 2 seconds |
| Cloudflare | Works |
| Gemini | Flash-Lite works. 3.8 Flash works as a senior, but Google was overloaded: up to 2 minutes for an answer, 4 of 7 requests refused |
| OpenRouter | The connection works. GLM 5.3 was busy each time |
| SambaNova | Asks for a payment method. AgentOS does not use it |
| Tavily | Web search works |
| NVIDIA | Not usable yet: its model list lacks the text limit |
| Ollama on this Mac | Needs no approval, but at least 3 GB of free memory |

**At senior level:** `agentos models allow gemini --senior`. Choose a strong model. It then plans, reviews and changes the files you name, with your checks and your approval before a merge. Gemini is the better first choice; Groq's free plan allows so few tokens per minute that a step takes about 11 minutes. AgentOS stops each such model at 200,000 tokens in 24 hours, about two normal steps. For about ten:

```bash
agentos policy set --senior-daily-tokens 1000000
```

Free plans may use what you send for training. Do not use them for confidential projects.

## 3. What the real rounds showed

| Project | Senior tokens at first | Latest run | Written by free models | Hidden checks |
|---|---:|---:|---:|---|
| P1 `shiftlog`: a bug fix | 74,764 | 26,506 | 58% | 15 of 15 |
| P4 `spendlog`: a whole program | 225,150 | 77,256, with one more review | 76% | 28 of 28 |
| N1 `notes`: bug and command line, not seen before | | 28,388 | 14% | 12 of 12 |
| N2 `notes`: one new command | | 95,289 (corrected) | 93% | 9 of 9 |
| N3 `notes`: export in a new module, not seen before | 53,440 | 29,663 | not measured | 12 of 12 |

**Not code (24 December, final version unless noted):**

| Project | Senior tokens | Hidden checks |
|---|---:|---|
| LinkedIn post from a facts file | 5,958 | none; AgentOS's own checks passed |
| Summary of meeting notes | 5,926 | none; read by me |
| 60 second script in Hindi | 15,581 | 7 of 7 |
| Rewriting in two languages | 12,900 | 6 of 6 |
| Launch package with six files | 14,852 | 10 of 10 |
| Sales report with chart | 19,002 | 7 of 7 |
| Silence cut out of a video | 14,366 | 7 of 7 |
| Website; notes to a list and an email | 27,714; 24,698 | none; looked at by me |

These are single runs, and AgentOS changed between them. They show the direction, not a proven average. Part of the saving comes from seniors that read and think less, not from free models. All rounds: `docs/agent-coordination/stages/stage-5/gate-7-rounds.md`.

## 4. Stage reached

| Stage | State |
|---|---|
| 0 to 2: security base, database, reliability | Accepted earlier by the Codex Reviewer; some points were reopened later and fixed |
| 3: orchestration, models, routing | Built to your design. Free models now write changes. Security accepted with conditions, which are repaired and tested |
| 4: terminal and command line | You tried it and liked it. ASK mode was used for a whole task |
| 5, Gate 6: complete check without live agents | Done. Waits for your acceptance |
| 5, Gate 7: real sample projects | Under way: 15 rounds with code and one long evening with other work. Open: the comparison with seniors alone, and four of the six projects |

## 5. Gaps

Single defects are in `FIXES_TO_PERFORM.md`. The 26 themes are in `PRODUCTION_GAP_REGISTER.md`.

**Improvements, largest first**

1. The comparison runs with the harder cases, old against new, three each. The cases and a blind judge exist since 24 December; the runs wait for free quota.
2. Kiro as a further senior is the best free candidate.
3. Fewer questions while the tests of one task run: today one for each corrected version, up to seven. Your word is needed, because `CLAUDE.md` binds each yes to one version (F-406).
4. Looking at videos, slides and PDF files. Charts, pages and photos can be looked at since 25 December, but the only model with that ability found 4 of 5 broken pictures and wrongly refused both good ones (F-416). Do not rely on it.
5. Asking you when it is unclear whether free models may read a file that you name (`docs/WHO_MAY_READ_A_FILE.md`).

**Not measured well enough**

- The same tasks with a senior alone: only four single runs. A sales report and a code project cost 21% and 17% less of the real quota through the tree, a launch package of short texts 26% more. That is no proven average.
- Memory use while a local model runs.
- Projects P2, P3 and P6 of the benchmark. P5 was built many times on 25 December.

**Known limits**

- Codex itself never writes. AgentOS applies its edits, within the files of the step.
- Free plans are often busy: Gemini 3.8 Flash and GLM 5.3 refused most requests today. AgentOS then uses the others, which are Groq, Cloudflare and Gemini Flash-Lite.
- Only Python is read into the graph with functions and imports. Other files appear as files.
- Your project's own checks run without a sandbox, after your yes. Programs that agents wrote to make a result run inside one.

**The old database** `backend/agentos.db` changed on 22 December at 17:35, the minute I started Antigravity for a test. Your Antigravity settings start an older AgentOS with that database, which is the likely cause but not proven.

## 6. What is needed from you

1. **More free models:** the question "Allow Gemini and SambaNova" is still open in your terminal. Each Gemini model has a daily limit of its own, and on 25 December one single model carried nearly all the work until its 500 requests were used up.
2. **Kiro:** add it as a senior? Its rules on use by other programs are unclear; see the research report.
3. **Reviews before the merge:** keep it that way? I recommend yes; your design says so too.
4. **Antigravity and Codex:** their live safety tests (`G1-02`) are still open.
5. **Gate 6:** your acceptance.
6. **Private files:** may API models at senior level (such as Gemini) read files that sound private? Until you decide, only if you name the file. And should AgentOS ask once, "Your request names salaries.md. May a free model read it?" (F-353)

Everything since `d434528` exists only on this Mac until you approve the next commit.
