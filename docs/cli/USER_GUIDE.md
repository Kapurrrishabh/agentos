# User guide

## One change, start to finish

Go to a Git repository with at least one commit and start AgentOS:

```bash
cd ~/code/my-project
agentos
```

**1. Say what you want.** Type it as you would tell a colleague and press Enter:

```
> Add a subtraction function to @src/calc.py with tests
```

AgentOS picks a kind of work, lists the steps and starts. While it works you see each step, which agent or model does it, and the answer as a senior agent writes it. Press Ctrl+C to stop; `/resume <task>` goes on from there.

**2. Say which files may change.** Reading and planning need no permission. Before the first change AgentOS suggests files and folders. Edit the list or press Enter. Changes outside of it are refused and never saved. In `ASK` mode, the default, you also confirm each agent before it starts. It works in a separate copy of your repository, so your own files stay as they are.

**3. Decide about the change.** You see it with line numbers, and one question:

```
No checks are set up. What should happen with this change?
   1. Merge it into main without passed checks
 ❯ 2. Have another agent review it first
   3. Say what should be different
   4. Decide later
```

Use the arrow keys and Enter, or type the number. Merging takes the number and Enter, so a single key never merges, and keys that you press before a question appears are ignored. If you say what should be different, the agent corrects its own work, which costs far less than starting again. A change that you leave for later waits under `/diff`, and AgentOS asks about it before it starts new work. AgentOS merges locally and never pushes.

After that AgentOS goes on with the next step until everything is done.

### Keys

| Key | What it does |
|---|---|
| `/` | Commands. The first letters are enough if only one command begins with them |
| `@` | Name a file. Files that usually hold secrets are not offered |
| Shift+Tab | Change what agents may do, for this window: ask first, edit the files you name, or plan only |
| Alt+Enter | New line |
| Up, Ctrl+R | Earlier input, and search in it |
| Ctrl+C | Stop a run or discard input. Twice leaves AgentOS |
| `?` | Show these keys |

The line at the bottom shows the mode, the project and its branch, changes that wait for you, and how many tokens models used today.

### Single commands

Every step can also be run by hand, for example in a script or to choose the agent yourself:

```
/plan <objective>            only list the steps
/run copilot --scope src/    run the next step with this agent
/diff 3fa9c1d2               show a change
/approve 3fa9c1d2            accept it, then /apply 3fa9c1d2 --allow-protected to merge
/deny 3fa9c1d2 <reason>      reject it, then /resume <task> to have it corrected
```

If no checks have passed, because none are set up or their program is missing, `/approve` needs one more word: `--accept-unverified`. [Checks](#checks) explains how to set them up. `--allow-protected` is needed for `main`, `master` and your default branch.

If AgentOS picked the wrong kind of work: `/plan --workflow bug_investigation_repair <objective>`. `/workflow` lists them.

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
