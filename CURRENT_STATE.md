# AgentOS: current state

**22 December 2026, night.** This describes the state that is committed together with this file.

**In short:** the corrected architecture (Phases 0 to 8 of `PLAN_OF_ACTIONS.md`) is built, connected to the commands you use, tested as an installed package (1,927 tests passed, 2 skipped, 0 failed) and accepted by both internal reviewers. Next is Phase 9b: API models such as Gemini at senior level, as you decided. AgentOS is **not yet "live testing ready"**, and **no free model has done real work in it yet**. Almost every test used stand-ins for agents and models.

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

**When a source is used up:** a senior without quota hands its task and files to the next one. A busy model is replaced by another. Codex only reads, so a step that changes files needs Antigravity or Copilot. If all seniors are used up, plans, reviews and code changes wait. Phase 9b closes that gap.

**Reading less:** AgentOS keeps short context files for each project (overview, state, plan, fixes, decisions, handoff). Each worker gets the parts it needs. `agentos memory show` prints them.

## 2. Connecting free models

You allow single models, never a whole provider. Example for Groq:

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

| Provider | State |
|---|---|
| Groq | Path tested furthest, with a stand-in for its service. Suggested first |
| OpenRouter, Gemini, SambaNova, Cloudflare | Built, not tried with a real account |
| NVIDIA | Probably not usable yet: its model list lacks the text limit |
| Ollama on this Mac | Needs no approval, but at least 3 GB of free memory |

Free plans may use what you send for training. Do not use them for confidential projects.

## 3. Stage reached

| Stage | State |
|---|---|
| 0 to 2: security base, database, reliability | Accepted earlier by the Codex Reviewer; some points were reopened later and fixed |
| 3: orchestration, models, routing | Rebuilt to your corrected design. Accepted by the internal reviewers |
| 4: terminal and command line | Updated for the new design. Accepted by the internal reviewers |
| 5, Gate 6: complete check without live agents | Done for this state. Waits for you, and is repeated after Phase 9b |
| 5, Gate 7: live test on two sample projects | Not started. Waits for you |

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

1. **Before live testing:** free memory, connect one free provider, check the senior quotas. Antigravity said on 22 December that its quota resets in about 100 hours.
2. **Reviews before the merge:** keep it that way? I recommend yes; your design says so too.
3. **Antigravity and Codex:** may they stay switched on before their live safety tests?
4. **Gate 6:** your acceptance.
