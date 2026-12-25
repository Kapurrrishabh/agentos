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

### Not only code

AgentOS takes any task that ends in files: a post, a script, a report from a table, a cut video, a small website. Start it in the folder with your material and say what you want:

```
> Write a LinkedIn post based on brand.md for students, at most 80 words, and end with a question.
> Analyse sales.csv. Write report.md with the revenue per month and make a chart as chart.png.
> Cut the silence out of clips/talk.mp4 and save it as out/talk-cut.mp4.
> Make it funnier.
```

- **Folder without Git:** AgentOS offers to start a history, so that you can see and undo every change. It stays on your Mac.
- **Limits you name are measured:** words, speaking time, columns, length and size of a video, content that has to be there. For a script, put what is not spoken into [brackets].
- **Facts:** put them into a file such as `brand.md`. Free models may only claim what stands there or in your request. Each sentence is compared with that, if possible by another model than the one that wrote it.
- **Follow-ups:** "Make it shorter" keeps what you asked for before, unless you say otherwise.
- **Doubts:** when the senior is done, a free model reads the result once more. What it doubts stands under "Look at this before you decide". It can be wrong, and it changes nothing. Ctrl+C skips this look and keeps the work.
- **Tests of a code project:** if a free model wrote the change, AgentOS offers to run them before the senior reads it, in a closed copy without network. You can see the whole change first. After the review they run once more as usual.
- **Programs:** some results need one, for example a chart or a video. A model writes it, and you are asked before each version runs. You can look at it first. It runs in the sandbox of macOS: no network, and none of your other files.
- **Before you decide,** AgentOS shows what came out, and "Look at the result" opens it. Tables, documents and web pages are only shown in the Finder, because they can load something from the internet.
- **Your files:** a file that is there is only changed if you ask for that. New results get new names.

It cannot move, rename or delete your files, use a browser or other apps, or judge pictures and videos by looking at them.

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

AgentOS works like a tree. At the top it splits what you ask for into steps. Each step goes to a senior agent or straight to free models. For larger changes a senior plans the parts, several free models write them at the same time, and a senior reviews and corrects the result. You decide at the end.

```
AgentOS
├── Codex: plans the program and names its parts
│   ├── free model: storage
│   ├── free model: command line
│   └── free model: tests
├── Antigravity: reviews all of it, corrects it
└── another senior: independent review
```

| Kind of step | Usually done by | Senior coding agent |
|---|---|---|
| Mapping code, root causes, edge cases, questions | Inference workers, several at once | If no worker gives a usable answer |
| Research | Inference workers with web pages and search | Checks conflicts and important findings |
| Code, tests, docs | Write the change, one model for each part | Reviews it, corrects it, does what no free model could do |
| Planning and code review | | Does it |
| Anything about security | May read ahead for a senior, for example in a security review | Decides and changes everything |

**Steps that only read run side by side** when they do not wait for each other. On an 8 GB Mac that means hosted models: AgentOS runs one local model at a time.

**Up to three agents at the same time.** Open AgentOS in up to three terminal windows and give each one a task, best in different projects. One account can work in several windows; AgentOS takes the one whose quota lasts longest. A second or third agent begins only with 1 GB of memory free (256 MB more for each one that started a moment ago). If there is less, the step waits up to 15 minutes and then begins by itself; Ctrl+C ends the wait. The steps of one task still wait for each other. To go back to one agent: start AgentOS with `AGENTOS_CODING_AGENTS=1`.

**Workers can look things up.** They may search and read files of your project and use its knowledge graph, up to three look-ups per answer. They cannot change files, run commands or choose web addresses. Files that Git ignores and files that usually hold secrets stay closed to them, and keys in other files are removed. AgentOS cannot recognise every secret, so keep passwords out of files that Git tracks.

**A free model never touches your files.** It names exact changes. AgentOS checks that they fit the files, that they stay inside the files you released, and that nothing is broken, and puts them into the separate copy. In `ASK` mode you see the change and say yes first. Free models write no security work and no files that steer an agent or run by themselves, such as `AGENTS.md` or `conftest.py`.

**Senior agents hand out work too.** Copilot and Antigravity can give parts of their own task to up to three free models at the same time and review what comes back. Codex plans the parts, and AgentOS hands them out.

**A senior thinks as much as the step needs.** For a small change that is already checked it uses a low level, for security and after two failed tries a high one. What a senior reads costs more than what it thinks, so AgentOS also hands it only the change and the parts of memory that matter.

**Corrections go the same way.** If checks fail or you reject a change, a free model tries the repair first, with the output of the checks. Then a senior looks at it. What concerns security goes to a senior at once.

**Answers are judged.** If a senior agent refuses or answers something else, another one takes over. For free models AgentOS also checks that names, files and sources exist and that the answer fits the step. An explanation that later steps build on has to quote the code it is about. A weak answer goes to another model, then to a senior. It cannot check that an explanation is right, so `/run --senior <task>` asks a senior for the same step. AgentOS shows that command under each answer. A model that keeps failing at one kind of task is not asked for it for up to a week.

**No single quota stops the work.** If a senior agent has no quota left, is not signed in or crashes, the task goes to the next one with the files as far as they are. `/status` shows when each one can work again. Antigravity and Codex tell AgentOS what is left without using a turn. They are asked every half hour while you work. `/agents` and `agentos providers usage` show for each agent what is known: how much is left, used up until when, or that it is **not known**: nobody has asked yet, the agent cannot be asked (Copilot), or it gave no answer. An agent whose quota is not known is used, one whose quota is used up is not. A time is only shown if the agent named one. If an agent is not signed in any more, AgentOS says so and names the command. The agent with the fewest turns in the last 24 hours goes first, and a review prefers an agent that did not write the change. To try one anyway: `/run <agent>`.

**API models can be seniors too.** Mark a strong model of a free plan with `agentos models allow gemini --senior`. It then takes over plans, reviews and code changes when your coding agents cannot work, under the same rules and with your approval before a merge. Only if none of all these is left does a step wait. See [Providers](PROVIDER_SETUP.md#api-models-at-senior-level).

**A step waits if what it needs has failed.** It does not start on files that are not there. `/status` names the step that failed, why, and what waits for it. `/resume <task>` tries the failed step again and frees the others. `/replan` plans the whole request another way, and the new plan knows what went wrong.

**Seniors judge, free models write.** When Codex reviews a draft, it does not write corrections any more. It says where something is wrong, why, and what the right result is. Exact words of up to 200 characters are put in by AgentOS, everything else goes to a free model, file by file. Then the tests run, and Codex sees only the lines that changed. It writes a file itself only if no free model can: all of them are used up, two tries failed, or the matter is private or about access. The old way, with Codex dictating its corrections: start AgentOS with `AGENTOS_SENIORS_ONLY_REVIEW=0`. Antigravity and Copilot still correct files themselves.

**New programs get a test for each rule.** If you ask for a new Python program with tests, AgentOS numbers the rules of your request, and free models write a test for each one, with an extra one for what is easily overlooked (exactly at a limit, the same request ten times at once, a day that does not exist). The tests run in the sandbox after your yes, and failures go back to a free model first. You are asked once for each version, so there can be several questions for one task.

**One file belongs to one step.** If you work in two windows, only one of them can get a file. The other one is told which step has it, since when, and how to go on. If a window crashed, its files are free again as soon as somebody needs them, unless there is unsaved work in its copy.

**You can switch an agent or a provider off.** `/agents off copilot` in the terminal, or `agentos providers disable copilot`. It gets nothing new, in no window. If it is working right now, AgentOS asks you, stops it, keeps its files and gives the step to another agent. A request that a free model is already answering still ends. `/agents on copilot` switches it on again. `/agents` shows who is off.

**Security work** is recognised from your words, but not always. The senior agent also says when a change affects security, and AgentOS then turns the code review into a security review. If the change decides who may do what, or handles passwords or personal data, free models also stop writing for this objective. If you already know: `/plan --workflow security_remediation <objective>`.

`/run` continues what you asked for last. For something older, name its task: `/run <task>`. Without any free model, senior agents do everything, with no extra turns.

`agentos routing explain <task>` shows who could have done a step, why others were ruled out, and how it went.

## Research

Name a page in your question and AgentOS reads it: `Compare Decimal and float, see https://docs.python.org/3/library/decimal.html`. To search the web as well, connect Tavily, Brave or Exa and allow its free plan: `agentos models allow-search tavily`. The search gets the question you typed and nothing from your project. Answers name their sources.

Some pages show nothing until their scripts have run. AgentOS opens such a page in an invisible browser, if Chrome, Brave, Edge or Chromium is installed. That browser has an empty profile and no network of its own: AgentOS fetches the scripts and data for it, from public addresses only. It cannot sign in, send a form or download anything. To switch it off: `agentos policy set --no-open-pages`.

## Sorting your own files

```
agentos files sort ~/Downloads
agentos files sort ~/Downloads --by month
agentos files rename ~/Pictures/Trip --to "Trip {n}" --only "*.jpg"
agentos files aside ~/Downloads --only "*.dmg" --days 90
agentos files undo
```

In AgentOS you can also type `/files sort ~/Downloads`, or just `sort my downloads` and `bring my files back`.

You always see the whole list first, and nothing moves before you say yes, in every permission mode. No file is replaced and none is deleted: `aside` puts files into a folder "To delete" that you empty yourself. `undo` brings everything back, also when you have changed a file since. No agent and no model takes part, and no file name leaves your Mac.

Only the files directly in the folder are sorted. Folders in it, links, locked files, unfinished downloads and documents that are open stay where they are. AgentOS refuses your home folder itself, Library, whole disks, Git projects and folders of programs. In a new name, `{n}` is a number, `{date}` the day of the file and `{name}` the old name.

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

### Lessons: a mistake is corrected once

When a senior corrects what a free model wrote, or you send a change back with a reason, AgentOS keeps the correction. Once you have taken the change, a free model works out at the start of the next task what it teaches. You see it as a line such as:

```text
Learned from what was corrected before (see agentos memory lessons): Avoid claims like completely or locally that no fact supports. Wrong was: "completely"
```

From then on free models get at most five of these rules with work of the same kind (text, table or code) in this project. No senior pays for them. A rule that has no effect six times in a row is no longer given.

```bash
agentos memory lessons                                      # all rules, and how often each one was needed
agentos memory lessons --add "Write as one friend to another."   # your own rule, it counts at once
agentos memory lessons --remove 392bf043                    # a rule that is wrong or unwanted; it does not come back
```

Adding and removing need your yes at the terminal. `--for table` or `--for code` makes your rule count for tables or code. Rules stay in their project. Nothing is learned from security work, from files that sound private and that you did not name, or from what programs printed in a project with private files. `AGENTOS_LESSONS=false` switches all of it off.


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

### Private files

Free models never get a file whose name sounds private (salaries, contracts, customers, diary, passwords and similar, in English and German) unless your request names it. That also holds for what a plan, an error message or your own remark repeats from such a file: then a senior does the step. Saying "do not use salaries.md" releases nothing. API models that you allowed as seniors cannot open such files either.

For tables, settings and other data files (`.csv`, `.xlsx`, `.json`, `.yaml`, `.xml` and similar), naming the file is a yes. A clear no keeps it here: "do not use orders.csv", "orders.csv must not be shown", "orders.csv is confidential", "keep orders.csv to yourself". **Say it plainly:** hints such as "that file is none of your business" are not understood yet, and then the file counts as named. If AgentOS took a sentence for a no and you meant yes, end your request with "Use orders.csv."

This is about free models and API models. Codex, Copilot and Antigravity work in a copy of your project and can open its files.

A file that you have merged is an ordinary project file, whatever stands in it.

### What was checked, and what was not

Below each change you see in a few lines what is known about it:

```
What was checked:
  Facts: 3 confirmed, 11 a free model agrees, 2 without proof, 1 wrong, 1 open
  What you asked for: 1 confirmed, 2 a free model agrees
  Files agree: 1 open
  Nobody has checked: how it looks, safety
All of it: /quality 3fa9c1d2
```

| | |
|---|---|
| confirmed | AgentOS measured it, or a free model said yes and one of your files says it with the same words, values and conditions. That is rare, because most texts say it in other words |
| a free model agrees | It said yes, but the sentence only follows from your files, or it is a matter of opinion. Look at it yourself if it matters |
| without proof | A model said yes, but named no line that fits, or it judged its own text |
| wrong | It speaks against your facts, your request or a condition |
| open | Nobody has looked. That is never counted as right |

`/quality 3fa9c1d2`, or `agentos integration quality 3fa9c1d2`, lists every sentence, condition and program with its source. **Confirmed is not certain:** a small model misses about one mistake in ten, so read what matters to you yourself.

A length that you ask for is measured if it is clearly one of the whole text. Lengths of a part ("each at most 40 words", "a headline of at most 8 words") are not measured. AgentOS then says so below the change: `Not measured: 'each at most 40 words' ... Please check it yourself.`

If a result has several files, AgentOS compares their dates, weekdays, times, durations, prices, percentages, years, phone numbers, e-mail addresses, house numbers and numbers of things. It cannot see swapped values, names and some other ways of writing a value.

### How it looks

Charts, pictures and pages that a task makes can be looked at by a free model that sees. It says whether something is empty, cut off or cannot be read. The senior agent hears of it before it judges. For this you need two things:

1. A model that sees, at Groq or Cloudflare: `agentos models allow cloudflare @cf/qwen/qwen3.8-27b`. AgentOS tests with a small picture of its own whether the model really sees. No other provider ever gets a picture.
2. In `ASK` mode, your yes. You are asked once for each task, and can look at the pictures first. In `AUTO_EDIT` mode AgentOS does not ask.

If a picture can show your own photos or scans, you are asked in every mode. A chart that may come from a private file stays here. Place, time and other hidden data are taken out of each picture. To switch it off: `agentos policy set --no-show-pictures`.

Pages are opened in the invisible browser, without a network. AgentOS then says which scripts fail and which files are missing. What a page loads from elsewhere, or asks a server for, cannot be seen that way and is listed as open. A page that another program fills in first cannot be shown at all.

A free model also reads the words of a page of a text task, such as a flyer, and compares them with your facts: a missing address or a wrong price is told to the senior and to you. It gets no code. If the page loads a table or a private file that your request does not name, its words stay here, and the check says so.

**Your own photos.** Name them, and a free model that sees says what is in them before the texts are written: `Write captions.md for the photos in trip/`. You are asked first, in every mode. AgentOS sends a small copy without place, time and device. What the model saw goes to Codex, Copilot and models at Groq and Cloudflare, not to Gemini or Antigravity. It can be wrong, so a sentence that rests on it is never called confirmed. A free model looks at eight photos for a request. If nobody has looked at a photo, AgentOS says why, and the texts leave a gap there.

What nobody has looked at stands there as **open**, with the reason. AgentOS cannot look at videos, PDF files and slides yet.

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

`agentos run` stops at the first change that needs your review. It exits with 0 on success, and with another number if something failed or if the checks still wait for your permission. Without a terminal nobody can confirm changes, so choose `AUTO_EDIT` first: `agentos policy set --permission-mode AUTO_EDIT --confirm`.

All commands are listed in [Commands](COMMANDS.md).
