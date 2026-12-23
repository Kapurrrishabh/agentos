# AgentOS: current state

**23 December 2026, night.** This describes the working tree. The last commit on GitHub is `5506613`.

**The new terminal is installed and waits for your trial.** Free models have answered real questions. No real agent has changed a file yet.

**In short:** the corrected architecture (Phases 0 to 9b of `PLAN_OF_ACTIONS.md`) and a terminal in the style of Claude Code (Phase 9c) are built and tested as an installed package: 2,159 tests passed, 2 skipped, 0 failed. Security and architecture were accepted by the internal reviewers. The UX reviewer asked for two last repairs before your trial; both are done.

## 1. Architecture

```text
 You ── terminal or command line ── project memory
          |
   Run loop, Orchestrator    supervise the objective, choose, hand over
          |
   Workflow                  objective -> parent task with steps and dependencies
          |
   Allocator                 what a step needs -> which kind of worker
          |
   +------+--------+------------------+---------------+
 Senior agents   Inference models   Research        Tools
 Antigravity     local: Ollama      pages you name  read files, search,
 Copilot         hosted: Groq,      allowed web     symbols, tests
 Codex (reads)   Gemini, others     searches
   +------+--------+------------------+---------------+
          |                  a resource manager admits every request
   Quality gate              accepted, another model, or a senior
          |
   Separate worktree -> checks -> review -> you approve -> merge
          |
   SQLite -> project memory: context files and knowledge graph
```

| Part | What it does | Code |
|---|---|---|
| Orchestrator, workflows | Splits an objective into steps, each with a contract | `workforce/`, `orchestration/` |
| Routing | Chooses the senior or model, and saves why | `routing/`, `inference/router.py` |
| Limits | How much runs at once; pauses busy providers | `core/resources.py`, `inference/rate_limiter.py` |
| Tools and research | Checked look-ups for models, with sources | `tools/`, `research/` |
| Quality gate | Compares answers with your files | `delegation/quality.py` |
| Memory | Events, context files, graph, issue record | `database/events.py`, `memory/` |
| Changes and safety | Worktrees, approval, secrets, permissions | `workspaces/`, `security/` |
| Measurement | Results per model and kind of task; comparison | `observability/performance.py` |

**When a source is used up:** a senior without quota hands its task and files to the next one. A busy model is replaced by another. Codex only reads, so a step that changes files needs Antigravity or Copilot. If all three are used up, API models that you marked as senior take over plans, reviews and code changes. Only if none of all these is left does the work wait.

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

## 3. Stage reached

| Stage | State |
|---|---|
| 0 to 2: security base, database, reliability | Accepted earlier by the Codex Reviewer; some points were reopened later and fixed |
| 3: orchestration, models, routing | Rebuilt to your corrected design. Accepted by the internal reviewers |
| 4: terminal and command line | New terminal in the style of Claude Code. Security accepted; the UX reviewer's last two repairs are done. Waits for your trial |
| 5, Gate 6: complete check without live agents | Done. Waits for your acceptance |
| 5, Gate 7: live test on two sample projects | Reading steps, research and handover have worked for real. Changes by real agents wait for you |

## 4. Gaps

Single defects are in `FIXES_TO_PERFORM.md`. The 26 themes are in `PRODUCTION_GAP_REGISTER.md`. Fixed there means that the fix has its own tests. It counts as verified only after an independent review.

**Only live testing can close these**

- Permission modes with each real agent.
- How often a free model's answer is right, and how often a senior must take over.
- Whether free models really lower the tokens that seniors use.
- Memory use while a local model runs.
- A feature, a bug fix and a security task on two sample projects.

**Known limits**

- Free models change code only as drafts. A senior checks and applies them.
- Codex does not change code until a live test shows that it stays inside a task.
- Only Python is read into the graph with functions and imports. Other files appear as files.
- Commands you approve run on your Mac without a sandbox.

**The old database** `backend/agentos.db` changed on 22 December at 17:35, the minute I started Antigravity for a test. Your Antigravity settings start AgentOS with that database, which is the likely cause but not proven. It will be backed up before live testing.

## 5. What is needed from you

1. **Try the new terminal** in `~/agentos-live/calc` or `notes`.
2. **Your OK for the commit** of this version. It is only on this Mac so far.
3. **Senior quotas:** Copilot works now. Antigravity has quota again on 26 December, Codex on 18 January 2027.
4. **Reviews before the merge:** keep it that way? I recommend yes; your design says so too.
5. **Antigravity and Codex:** may they stay switched on before their live safety tests?
6. **Gate 6:** your acceptance.
