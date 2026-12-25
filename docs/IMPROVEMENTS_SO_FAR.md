# AgentOS: improvements so far

**25 December 2026, 06:35.** All improvements from 22 to 25 December, what each one brings you, what was
measured, and what brought nothing. The version described here is installed on your Mac.

## In short

- **Any task that ends in files.** Until 23 December AgentOS could only do code. Now it also writes posts,
  scripts, reports, websites and launch packages, and cuts videos.
- **Your tree is built.** AgentOS on top, seniors plan and review, up to three free models work at once.
- **Cheaper than at the start.** Eight of nine sample projects need 44 to 82% fewer senior tokens than in their
  first run; a Hindi script needs 22% more, because the first one was too short. The latest round of savings
  brought about 15% less quota on average.
- **Better checked.** Every sentence is compared with your facts, and programs run only after your yes, in
  a closed sandbox.
- **New on the evening of 24 December:** small texts cost the senior less than half, you see what was checked
  and what was not, two windows can no longer get in each other's way, and what sounds private stays away from
  free models at every door.
- **New in the night:** AgentOS sorts your folders, opens pages in a browser, and can look at pictures and photos.
- **New on 25 December, afternoon:** three seniors at once, a test for each rule of your request, programs that can
  really be installed, and a fair comparison with Codex alone (`TREE_AGAINST_ONE_SENIOR.md`). Installed at 20:20.
- **Not reached:** a proven saving for code, and a cheaper senior through lessons. See "What brought little
  or nothing".

## 1. The improvements

### The tree: who does what

| Improvement | What it brings you |
|---|---|
| A senior divides the work into parts for up to three free models at once | Free models do the writing, seniors plan and judge |
| A small task needs one senior turn, a normal one two | No quota for unnecessary planning |
| Codex can lead changes, although it only reads: it dictates exact edits and AgentOS applies them | No single senior is indispensable |
| Strong API models, such as Gemini, can work at senior level | More seniors, each within its free limit |
| Mistakes go back down to a free model first | The senior corrects only what is left |

### New in the night to 25 December: your three decisions of Phase 5

| Improvement | What it brings you |
|---|---|
| `agentos files sort ~/Downloads` (or just "sort my downloads"), `rename`, `aside`, `undo` | Order in your own folders. You see the whole list first, nothing is replaced or deleted, and one command brings everything back |
| Pages that a task makes are opened in an invisible browser without a network | Scripts that fail and files that are missing are found before the senior judges, so it repairs them in the same turn. What the page says is compared with your facts: a real model named the missing address of a flyer in 3 of 3 looks (one flyer, one model) |
| "Do not use orders.csv" is understood | Before, naming a file was enough to release it, even to forbid it. Now a clear no keeps it away from free models everywhere. What needs understanding ("that file is none of your business") is not recognised yet: 15 of 50 such sentences are, before it was 9 |
| A length belongs to the right text | "A press text of 80 to 120 words and three posts, each at most 40 words" gave a press text of 35 words when no free model could read the request. Now it has 101, and what AgentOS does not measure stands on the screen |
| A free model that sees looks at charts, pictures and pages | Empty charts, cut-off labels and unreadable text are found. **Needs a model that sees, which only you can allow** |
| "Write captions for the photos in trip/" | The texts say what is really in your photos. You are asked first, in every mode |
| Public pages that only show something after their scripts have run | Research can read them |
| Only a line of your facts confirms a sentence, never a question in your request | "Are dogs allowed?" had made "Dogs are allowed." a confirmed fact |
| Private numbers are recognised without a space between them ("4250,3900"), too | A hole that the installed version had as well |

Five reviews of these parts found 60 points in all, most of them before anything was installed. Not measured
yet: how well a real free model sees. Twenty test pictures with a key are ready (`see.py`).

### New on the evening of 24 December

| Improvement | What it brings you |
|---|---|
| A single text goes to a free model without a plan by a senior | 56% less senior quota on four small texts, two runs each |
| `/quality` and a short list below each change: confirmed, a free model agrees, without proof, wrong, open | You see what nobody has checked. Before, you only saw what was wrong |
| Dates, times, prices and other values are compared between the files of a result | A poster and a web page with different times are noticed |
| A step waits if the step it needs has failed, and a file has only one owner, also with two windows | No work on top of something broken, no double work |
| `/agents off <name>` and `agentos providers disable <name>` | You can switch off any agent or free model |
| What is known about a quota is shown: left, used up, not asked, cannot be asked | Unknown is never taken for zero |
| "Not signed in" is told apart from "no quota", with the command to sign in | You know what to do |
| Free work is spread over your accounts | One busy account no longer stops the others |
| One check for private files at ten doors, in English and German | Closes gaps of all versions before 22:29 on 24 December |

### Any kind of task

| Improvement | What it brings you |
|---|---|
| Plans are made for the task at hand, not from fixed code workflows | Posts, reports, scripts, websites, videos and notes work too |
| Programs can make a result, for example cut a video or draw a chart | Results that no text model can write directly |
| "Make it shorter" knows which file you mean and what you asked for before | Follow-ups no longer lose earlier wishes |

### Quality

| Improvement | What it brings you |
|---|---|
| Length, speaking time, tables, pictures and sound are measured by a program | Limits are kept, not guessed |
| Each sentence is compared with your facts by another free model where possible | Finds "founded in 2019 by 34 volunteers", which every earlier check let through |
| Files that are named but do not exist are found | No calendar with invented files |
| The project's tests run before the senior reviews code, after your yes | A failed test no longer costs a second review |
| A free model looks once more after the senior and tells you its doubts | Faults that a senior causes are seen too |
| **New: lessons.** What a senior corrects once, the free models are told before the next task | Half as many exaggerating words in drafts |

### Cost

| Improvement | What it brings you |
|---|---|
| Unused Codex tools are switched off | Fixed part of a turn: 4,590 → 2,651 tokens |
| The senior gets each fact once, and long tables shortened | Less input to pay for |
| Cost is counted as the quota counts it, not in raw tokens | Honest comparisons: `agentos usage compare` |

### Reliability

| Improvement | What it brings you |
|---|---|
| If a senior or free model runs out, the next one takes over the task and its files | No single point of failure |
| Models that fail rest longer each time, those without daily quota for an hour | Less waiting |
| What waits survives a restart, and Ctrl+C keeps finished work | Nothing is lost |

### Safety

| Improvement | What it brings you |
|---|---|
| Programs run without network and without access to your other files, in a copy that is thrown away | An agent's script cannot reach your data |
| Changes, programs and merges each need their own yes in ASK mode | You decide each time |
| Files that sound private stay on your Mac unless you name them | Free models do not get them |
| Models are allowed one by one, for 30 days, and are blocked after a reported cost | No surprise bills |
| **New:** keys are also found on a line of their own | Closes a gap in the version from midday |

### Terminal and memory

| Improvement | What it brings you |
|---|---|
| Guided terminal with menus for `/` and `@`, live view and decisions where the change is shown | Usable without knowing the commands |
| Project memory in short Markdown files, made from SQLite | About 190 tokens for a worker instead of 5,500 |
| `agentos memory lessons` | You see, add and remove what AgentOS has learned |

## 2. What was measured

### From the first run to a later one

Senior tokens, cached input counted in full.

| Project | First run | Later run | Change | Hidden checks |
|---|---:|---:|---:|---|
| Sales report with chart | 79,698 | 19,002 | −76% | 7 of 7, first 6 of 7 |
| A whole program (`spendlog`) | 225,150 | 77,256 | −66% | 28 of 28 |
| A bug fix (`shiftlog`) | 74,764 | 26,506 | −65% | 15 of 15 |
| Text in two languages | 25,173 | 12,900 | −49% | 6 of 6 |
| Launch package, six files | 27,071 | 14,852 | −45% | 10 of 10, first 9 of 10 |
| Code: export for `notes` | 53,440 | 29,663 | −44% | 12 of 12 |
| Video without silence | 25,853 | 14,366 | −44% | 7 of 7 |
| LinkedIn post | 32,724 | 5,958 | −82% | AgentOS's own checks |
| 60 second script in Hindi | 12,724 | 15,581 | +22% | 7 of 7, first too short |

These are single runs, and AgentOS changed between them.

### The latest round of savings, in real quota

| Project | Runs | Before | After | Change | Without cache |
|---|---:|---:|---:|---:|---:|
| Text in two languages | 4 | 16,208 | 8,866 | −45% | −27% |
| Launch package | 3 | 19,908 | 14,742 | −26% | −6% |
| Sales report | 2 | 21,810 | 16,182 | −26% | −12% |
| LinkedIn post | 3 | 3,854 | 2,921 | −24% | −28% |
| Code | 2 | 18,808 | 26,056 | +39% | −17% |
| **Together** | 14 | 80,588 | 68,767 | **−15%** | **−16%** |

"Before" is one run each. For code, Codex happened to have most of the input in its cache before. Cached
input costs a tenth.

### The tree against a senior alone

| Project | Quota with the tree |
|---|---:|
| Sales report | 21% less |
| Code | 17% less |
| Launch package of short texts | **26% more** |

One run each, measured before the latest savings.

### Lessons, with and without

| Four real pairs of runs | With | Without |
|---|---:|---:|
| Exaggerating words in the drafts | 10 | 21 |
| Exaggerating words in the finished texts | 2 | 9 |
| Hidden checks | 10 of 10 each time | 10 of 10 each time |
| Senior quota without cache, first three pairs | 22,490 | 22,411 |

### Small texts without a plan

Four texts, two runs each, 24 December:

| | Before | After |
|---|---:|---:|
| Senior quota per text | 7,946 | 3,515 |
| Certain checks passed | 38 of 38 | 37 of 38 |
| Faults found by a blind judge | 1 | 0 |

The missed check: a text had 111 instead of 110 words, and AgentOS said so. A senior alone needs 36,886 units for
these four texts together, the tree needed 31,782 before and needs 14,057 now.

## 3. What brought little or nothing

| Tried | Result |
|---|---|
| Plan and review in one session | Tested nine times: practically no saving and more faults. Not built |
| Lessons, to make the senior cheaper | Better texts, same quota. The senior also rewrites right sentences by taste |
| Free models for short texts, to save quota | No saving: reading a short text costs a senior as much as writing it |
| Vague rules such as "no unsupported claims" | No effect. Only rules with the wrong words as an example work |
| My forecast of 30 to 40% less quota | It became 15% |

## 4. How it was checked

- **Tests:** 3,470 passed, 2 skipped because they ask real providers, none failed (run `g16b`). In the night to
  24 December there were 2,580.
- **Defects:** 357 are recorded, all listed in [FIXES_TO_PERFORM.md](../FIXES_TO_PERFORM.md). None that is open is
  high or critical.
- **Reviews:** two internal reviewers, for security and acceptance, refused many first versions, tonight as well.
  Both accept the installed one; their conditions are repaired and tested. This is **not** an acceptance by the
  Codex Reviewer.
- **Installation:** clean installation and upgrade work, and no package has a known vulnerability.

## 5. Still open

| Open | Next step |
|---|---|
| Three runs of each case, old against new | Tomorrow, when the free quotas are back |
| Seniors rewrite right sentences by taste, which costs output | An experiment is built and switched off |
| Several results in one request without a plan; rules that get lost when a text is shortened | Built, switched off until they are measured in the night |
| AgentOS cannot look at pictures, use a browser, or move and delete files | Phase 5, each with your decision |
| Two parts of the lessons have not run in a whole real task: sending back a table with missing files, and learning at a later step after no model was free | When the free quotas are back |

**Waiting for you:** the commit and push, since all of today's work exists only on this Mac, and your picks in
[BLIND_COMPARISON.md](BLIND_COMPARISON.md).

More detail: [K_TREE_REPORT.md](K_TREE_REPORT.md), [IMPROVEMENT_REPORT.md](IMPROVEMENT_REPORT.md),
[AGENTOS_LEARNING_MEMORY.md](AGENTOS_LEARNING_MEMORY.md),
[BASELINE_ACCEPTANCE_REPORT.md](BASELINE_ACCEPTANCE_REPORT.md).
