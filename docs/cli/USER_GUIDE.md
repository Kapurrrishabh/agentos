# User guide

## One change, start to finish

Go to a Git repository with at least one commit and start AgentOS:

```bash
cd ~/code/my-project
agentos
```

**1. Say what you want.** Type it as you would tell a colleague:

```
agentos> Add a subtraction function with tests
```

AgentOS picks a workflow and lists its steps. Each step waits for the ones before it. If it picked the wrong kind of work, choose another one: `/plan --workflow bug_investigation_repair <objective>`. `/workflow` lists them.

**2. Run the first step.**

```
agentos> /run copilot
```

The first steps only read: they map the code, list edge cases and make a plan. So they need no permission to change files. Free models do the reading if you allowed any. Naming an agent chooses the senior agent for the rest. Leave the name out and AgentOS picks one.

**3. Run the next step and say which files it may change.**

```
agentos> /run copilot --scope src/,tests/
```

Changes outside those paths are refused and never saved. The agent works in a separate copy of your repository, so your own files stay as they are. In `ASK` mode, the default, you confirm each change. `/permission AUTO_EDIT` allows edits inside the paths you named without asking.

Press Ctrl+C to stop. The step can be continued later with `/resume`.

**4. Review.** When the step is done you get a proposal:

```
agentos> /diff 3fa9c1d2        (a long diff opens in a pager; press q to leave it)
agentos> /approve 3fa9c1d2
agentos> /apply 3fa9c1d2 --allow-protected
```

If no checks have passed, because none are set up or their program is missing, approving needs one more word: `/approve 3fa9c1d2 --accept-unverified`. [Checks](#checks) explains how to set them up.

The change goes back to the branch you were on when you started it. `--allow-protected` is needed for `main`, `master` and your default branch. AgentOS merges locally and never pushes.

Not right yet? Say what is wrong and send it back. The agent keeps its work and corrects it, which costs far less than starting again:

```
agentos> /deny 3fa9c1d2 It must also accept negative numbers
agentos> /resume 7b0e44aa
agentos> /run 7b0e44aa
```

A change whose checks failed goes back the same way with `/resume`; the agent gets the output of the checks.

Before you decide, `/run` lets a second senior agent review the waiting change, if the workflow has a review step.

Then run the next step with `/run`.

## Who does the work

AgentOS splits what you ask for into steps and decides for each one what it needs: reading, writing, web sources, judgement. That decides who can do it. Cost is only one of the rules.

| Kind of step | Usually done by | Senior coding agent |
|---|---|---|
| Mapping code, root causes, edge cases, questions | Inference workers, several at once | If no worker gives a usable answer |
| Research | Inference workers with web pages and search | Checks conflicts and important findings |
| Code, tests, docs | Sometimes a first draft | Does it |
| Planning and code review | | Does it |
| Anything about security | May read ahead for a senior, for example in a security review | Decides and changes everything |

**Steps that only read run side by side** when they do not wait for each other. On an 8 GB Mac that means hosted models: AgentOS runs one coding agent and one local model at a time.

**Workers can look things up.** They may search and read files of your project and use its knowledge graph, up to three look-ups per answer. They cannot change files, run commands or choose web addresses. Files that Git ignores and files that usually hold secrets stay closed to them, and keys in other files are removed. AgentOS cannot recognise every secret, so keep passwords out of files that Git tracks.

**Senior agents can hand out work too.** If you allowed a free model, Copilot and Antigravity are told how to give it small jobs while they work, always for free and only for their own task. Antigravity may have to ask you for each job, so it is only offered this when it changes files and you are at the terminal. Codex cannot do it yet.

**Answers are judged.** If a senior agent refuses or answers something else, another one takes over. For free models AgentOS also checks that names, files and sources exist and that the answer fits the step. A weak answer goes to another model, then to a senior. It cannot check that an explanation is right, so `/run --senior <task>` asks a senior for the same step. AgentOS shows that command under each answer. A model that keeps failing at one kind of task is not asked for it for up to a week.

**No single quota stops the work.** If a senior agent has no quota left, is not signed in or crashes, the task goes to the next one with the files as far as they are. `/status` shows when each one can work again. The agent with the fewest turns in the last 24 hours goes first, and a review prefers an agent that did not write the change. To try one anyway: `/run <agent>`.

**API models can be seniors too.** Mark a strong model of a free plan with `agentos models allow gemini --senior`. It then takes over plans, reviews and code changes when your coding agents cannot work, under the same rules and with your approval before a merge. Only if none of all these is left does a step wait. See [Providers](PROVIDER_SETUP.md#api-models-at-senior-level).

**Security work** is recognised from your words, but not always. The senior agent also says when a change affects security, and AgentOS then turns the code review into a security review. If you already know: `/plan --workflow security_remediation <objective>`.

`/run` continues what you asked for last. For something older, name its task: `/run <task>`. Without any free model, senior agents do everything, with no extra turns.

`agentos routing explain <task>` shows who could have done a step, why others were ruled out, and how it went.

## Research

Name a page in your question and AgentOS reads it: `Compare Decimal and float, see https://docs.python.org/3/library/decimal.html`. To search the web as well, connect Tavily, Brave or Exa and allow its free plan: `agentos models allow-search tavily`. The search gets the question you typed and nothing from your project. Answers name their sources.

## Project memory

AgentOS remembers what was done in a project, so that a new session or another agent does not have to read everything again. Each worker gets only what matters for its step.

```bash
agentos memory show                       # the index
agentos memory show FIXES_TO_PERFORM.md   # open problems from reviews, checks and you
agentos memory propose "Use integers only for amounts"
```

| File | Contents |
|---|---|
| `INDEX.md` | What exists, and to which revision it belongs |
| `PROJECT_OVERVIEW.md` | Purpose and parts. You can add your own notes between the marks |
| `CURRENT_STATE.md` | What is done, waiting and stopped |
| `PLAN_OF_ACTIONS.md` | Open steps and what they wait for |
| `FIXES_TO_PERFORM.md` | Problems, from found to proven fixed |
| `ARCHITECTURE_MAP.md` | Most used files and what they define |
| `DECISIONS.md` | Accepted decisions |
| `VERIFICATION_STATUS.md` | Checks and reviews, with their commit |
| `SESSION_HANDOFF.md` | Where the last session stopped |

The files are in AgentOS's data folder. `agentos memory share on` also keeps a copy in `.agentos/context/` of your project. Git ignores that copy, so nothing is committed unless you add it. If you edit a file that AgentOS writes, your version is kept aside and the index says where.

## What it cost

`agentos usage` shows turns and tokens of each side, how many answers were accepted for each kind of task, and how much context workers got. Every number is marked as observed, estimated or unknown.

To see what the other workers save, do the same objective twice, once with `agentos run "<objective>" --senior-only`, and finish both. Then `agentos usage compare <first> <second>`. AgentOS names a saving only if every senior turn in both runs reported its tokens.

## Checks

AgentOS can run your tests before you approve a change. Put the commands in `.agentos.json` in your repository:

```json
{
  "verification": {
    "tests": "python3 -m unittest discover -s tests"
  }
}
```

The other names are `lint`, `typecheck` and `security`. AgentOS looks for programs in the standard folders only, not in your shell's `PATH` or an active virtual environment. For a tool in your project's environment, give the full path, such as `/Users/you/code/my-project/.venv/bin/ruff check .`.

Each command needs your approval first, because it runs with your own rights on this Mac. AgentOS asks when the terminal is interactive. Otherwise use `agentos verification-approvals list` and `approve`, then `/verify <proposal>`. An approval lasts 15 minutes and covers that exact command.

## Typing

- Tab completes commands, agents and IDs. Up recalls earlier lines, also from past sessions.
- For several lines, start with `"""` and finish with `"""`, or end a line with `\`.
- Lines that contain a password or key are not kept in the history.
- `NO_COLOR=1` turns off all styling.

## From scripts

```bash
agentos run "Add a subtraction function" --agent copilot --scope src/
agentos doctor --json
```

`agentos run` stops at the first change that needs your review. It exits with 0 on success and with another number if something failed. Without a terminal nobody can confirm changes, so choose `AUTO_EDIT` first: `agentos policy set --permission-mode AUTO_EDIT --confirm`.

All commands are listed in [Commands](COMMANDS.md).
