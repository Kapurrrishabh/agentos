# AgentOS: current state

**24 December 2026, night.** This describes the working tree. The last commit on GitHub is `8f672f7`.

**AgentOS now takes any task that ends in files, not only code.** Posts, scripts, reports, videos, websites and notes went through it with real agents tonight. In the final round all graded results passed every hidden check. It is still not finished: the comparison with a senior alone has only four single runs, and you have not judged the texts yet.

**In short:** the tree you described is built and does this work. A senior plans and divides, up to three free models work at the same time, AgentOS measures, a second free model checks, and the senior judges the result. All details: `docs/K_TREE_REPORT.md`, design: `docs/K_TREE_DESIGN.md`.

The package that is installed on your Mac passes 2,580 tests (2 skipped, 0 failed; run `g28a`). A clean installation and an upgrade work, and its packages have no known vulnerabilities. My two internal reviewers, for security and acceptance, accept it with conditions, which are repaired.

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

One coding agent works on files at a time, because of the 8 GB of memory. Several free models work at the same time.

| Part | What it does | Code |
|---|---|---|
| Orchestrator, workflows | Splits an objective into steps, each with a contract | `workforce/`, `orchestration/` |
| Routing | Chooses the senior or model, and saves why | `routing/`, `inference/router.py` |
| Limits | How much runs at once; pauses busy providers | `core/resources.py`, `inference/rate_limiter.py` |
| Tools and research | Checked look-ups for models, with sources | `tools/`, `research/` |
| Quality gate | Compares answers with your files | `delegation/quality.py` |
| Changes by free models | Checks exact edits and applies them inside the task's files | `delegation/patch.py`, `orchestration/parts.py` |
| Memory | Events, context files, graph, issue record | `database/events.py`, `memory/` |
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

1. The project's own checks could run before the senior reviews code, as programs already do. In one run a failed test was only found after the review, which cost a second one.
2. Kiro as a further senior is the best free candidate.
3. Two seniors at the same moment. This needs a memory test on this Mac, and your OK for a higher limit.
4. Looking at pictures and videos, not only at their size, length and sound.
5. Moving, renaming and deleting files on request.

**Not measured well enough**

- The same tasks with a senior alone: only four single runs. A sales report and a code project cost about 35% fewer senior tokens through the tree, short texts 11 to 13% more. That is no proven average.
- Memory use while a local model runs.
- Projects P2, P3, P5 and P6 of the benchmark.

**Known limits**

- Codex itself never writes. AgentOS applies its edits, within the files of the step.
- Free plans are often busy: Gemini 3.8 Flash and GLM 5.3 refused most requests today. AgentOS then uses the others, which are Groq, Cloudflare and Gemini Flash-Lite.
- Only Python is read into the graph with functions and imports. Other files appear as files.
- Your project's own checks run without a sandbox, after your yes. Programs that agents wrote to make a result run inside one.

**The old database** `backend/agentos.db` changed on 22 December at 17:35, the minute I started Antigravity for a test. Your Antigravity settings start an older AgentOS with that database, which is the likely cause but not proven.

## 6. What is needed from you

1. **Your OK for the commit and push** of this version.
2. **Kiro:** add it as a senior? Its rules on use by other programs are unclear; see the research report.
3. **Reviews before the merge:** keep it that way? I recommend yes; your design says so too.
4. **Antigravity and Codex:** their live safety tests (`G1-02`) are still open.
5. **Gate 6:** your acceptance.
