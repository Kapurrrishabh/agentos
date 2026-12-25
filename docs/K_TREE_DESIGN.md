# The K-tree: how AgentOS does any task

**Status:** built. Design of 23 December 2026, corrected on 24 December to what real projects and the reviews taught. It fills in the corrected target architecture for work of any kind. It does not replace it.

## 1. What it is

AgentOS is no copy of a single agent such as Claude Code. One strong model that does everything pays its full price for every word. AgentOS is a tree. Strong models with a small quota decide and judge, free models do the work, and a program in the middle checks every step upwards.

```text
You
 └─ AgentOS (a program, no model): width, order, gates, memory, budget
     ├─ lead (senior): divides the task, names what "done" means
     │   ├─ worker (free) ── part 1 ┐
     │   ├─ worker (free) ── part 2 ├─ gate ─ gate ─ lead reviews ─ gate ─ you
     │   └─ worker (free) ── part 3 ┘
     └─ second senior: independent review, if you want one or if it concerns security
```

K is the number of children of a node. AgentOS chooses it for each task: 1 for work whose steps build on each other, up to 3 at the same moment and 6 in all for work that can be divided.

## 2. What the research says, and what follows

| Finding | Source | Rule here |
|---|---|---|
| A strong manager with a weak worker solved 62% of real issues, the strong model alone 60%, with about a tenth of the tokens coming from the strong model | [Liu 2026](https://arxiv.org/abs/2603.26458) | Seniors plan and judge. Free models write |
| Planning by the strong model gained 11 points, reviewing alone 2 | same | A lead plans everything that is not small |
| A weak manager made a weak worker worse (42% against 44%) | same | Free models never hand out work |
| Independent agents multiplied errors 17.2 times, a central one held it to 4.4 | [Kim 2025](https://arxiv.org/abs/2512.08296) | Workers never pass work to each other. Everything goes through a gate of AgentOS |
| Many agents: +81% on work that can be divided, −39 to −70% on step-by-step work | same | The width depends on the task. Steps that build on each other stay with one worker |
| Small steps, and throwing away malformed or very long answers, made a million steps without error possible with small models | [Meyerson 2025](https://arxiv.org/abs/2511.09030) | Small parts, red flags, another model on a second try |
| Cheap model first, strong one only when an objective check fails: same quality at less than half the cost | [review of cascades](https://web.stanford.edu/~shuhuiq/blog/review-routing-cascades.html) | What a program can measure is measured first |
| Yes/no questions made from the task agree better with people than one overall score, and help to improve an answer | [Cook 2024](https://arxiv.org/abs/2410.03608) | A second free model answers questions about the result |
| Joining the best of several drafts can beat choosing one | [Cohere 2026](https://iclr.cc/virtual/2026/poster/10007406) | Texts can get two or three drafts; the lead joins them |
| Most failures of agent teams come from unclear jobs and missing checks | [Cemri 2025](https://arxiv.org/abs/2503.13657), [Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system) | Every job names its goal, files, limits and what counts as done |

These numbers come from other systems and mostly from programming. They are reasons to build it this way, not proof that it works here. That is measured in section 6.

## 3. One path for any task

1. **Look** (free): facts, rules and examples in the folder that matter, each with its exact place.
2. **Plan** (lead): what the result is, its parts, what "done" means, programs to run. Left out for small tasks: then a free model reads the conditions out of your request, and only those that quote your words count.
3. **Work** (free, K at once): each worker gets your whole request, its part, the facts and its conditions.
4. **Gates** (AgentOS): see section 4. What fails goes back down to a free model, not up.
5. **First run** (AgentOS, after your yes): a program that makes the result, such as cutting a video, runs before the lead spends anything. A crash goes back to a free model, at most twice, each time to another one if there is one.
6. **Judge** (lead): sees the result, what the run made, the measurements and the open questions. It corrects or joins, in exact edits.
7. **After the lead**: a free model reads the result once more and tells you what it doubts. It changes nothing. Everything is measured again. If its version crashes or misses a condition, it gets that back once, in the same session. A free model may only take words out of a text that is too long.
8. **You** see the result, not only the script, and decide. Larger tasks go on with the next stage of the plan.
9. **The next task**: what the lead corrected in this one becomes a short rule for the free models, once you have taken the change (`services/lessons.py`).

The known ways for bugs, features and refactoring in program code stay. They already use the same tree.

## 4. Quality control at every level

| Gate | Between | What is checked | By | If it fails |
|---|---|---|---|---|
| 1 | lead → worker | Is the plan sound: goal, files, no file twice, nothing that steers other tools | program | AgentOS puts it right or leaves the bad part out |
| 2 | worker → AgentOS | Form, length, scope, secrets, syntax, imports, every measurable condition | program | same worker with the reason, then another model |
| 3 | worker → lead | Yes/no questions on what cannot be measured, each sentence against the facts, numbers without a source, files that are named but not there, passages that stand there twice. For code: the project's tests, in the sandbox | another free model, program | a worker repairs it once; what stays open, or what nobody could answer, is told to the lead |
| 4 | program run → lead | Did it run, are the files there, do they open, length, size, sound, columns | program | back to a worker with the error |
| 5 | lead → you | The finished result against the task | lead, then all conditions again by program | back to the lead once, in the same session |
| 6 | you | Does it please you | you, with the result on the screen or opened | back into the tree with your words |

"Checks passed" is only said if every file of the change was measured or was proven by a program that ran. Otherwise AgentOS names what nobody measured.

**Programs.** What agents wrote runs only after a yes for exactly this version, in the sandbox of macOS, where everything is forbidden that is not named: no network, no other app, none of your other files. It runs in a clone of the copy that is thrown away afterwards. Results are bound to what was measured and never replace a file that is there.

## 5. What keeps the cost down

- A senior is asked twice for a normal task (plan, judge) and once for a small one. Everything else is free or a program.
- Failures are repaired as far down as possible.
- The lead gets the result and the measurements, not the way there.
- When Codex only judges texts, it gets a short instruction and no tools. Its agents, apps and other extras are off in every session. That took 2,651 instead of 10,813 tokens for the same one-word task.
- The lead gets each fact once, and of a long table that only a program reads just the first rows.
- Plan and review stay in two sessions. One session was tested nine times: it cost practically the same and had more faults.
- A lead that writes a file anew does not have to repeat the old one.
- A senior that can only read (Codex) can lead too: it answers with exact edits, and AgentOS applies them within the same limits. So no single senior is needed for writing.

## 6. How it is judged

For each sample project: senior tokens, hidden conditions met, share written by free models, number of questions to the person. Texts are also compared blind by the owner. A saving is named only after the same task was done by a senior alone.

## 7. What it cannot do yet

- See pictures and videos. AgentOS measures their size, length and sound, and you look at them.
- Move, rename or delete your files. Programs work on copies and can only make new files.
- Use a browser or other apps.
- Say whether a text is good. That is your judgement.

## 8. Limits kept

`FREE_ONLY`; one coding agent at a time on this Mac; 8,192 tokens for each request of a free model; no change without your yes in `ASK`; programs run only after a separate yes; nothing is pushed.
