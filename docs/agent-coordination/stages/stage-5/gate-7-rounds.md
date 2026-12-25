# Gate 7: rounds with real agents (23 December 2026)

Method: `docs/benchmark/BENCHMARK_SPEC.md`, as a pilot. Each round uses a fresh copy of the project and an AgentOS home of its own. From round 8 on it also uses a frozen copy of the code; before that, AgentOS ran from the working tree. Hidden checks were written before the runs, pass with a reference solution and fail with a deliberately wrong one. No contestant saw them. The coder was the operator: it read each change and answered AgentOS's own questions about checks and merges.

"Counts" means new input plus output of senior agents, as in section 7 of the specification. Cached input is left out.

| Round | Project | Who worked | Hidden checks | Seniors, counts | What it showed |
|---|---|---|---|---:|---|
| 1 | P1 `shiftlog` | nobody finished | no change | 16,861 | Gemini overloaded; Copilot ended its turn after one refused request (F-141) |
| 2 | P1 | nobody finished | no change | 114,674 | the same with Antigravity; every edit of it refused (F-150) |
| 3 | P1 | Antigravity almost alone | 15 of 15 | 74,764 | free models' work was useless and still accepted (F-151 to F-153) |
| 4 | P1 | Antigravity almost alone | not graded | 65,785 | proposals did not fit the files |
| 5 | P1 | Antigravity led two free workers | 15 of 15 | 37,274 | first real delegation by a senior |
| 6 | P1 | free model wrote, Antigravity reviewed | 15 of 15 | 26,506 | 65% less than round 3 |
| 7 | P4 `spendlog` | stopped by the coder | no change | not counted | one free model was asked for a whole program (F-156) |
| 8 | P4 | plan in 6 parts, 4 by free models | 28 of 28 | 225,150 | everything included; 162,000 of it for one correction (F-169 to F-171) |
| 10 | P4 | Codex planned, free model wrote, Antigravity corrected | 28 of 28 | 98,894 | 56% less than round 8, with an independent review that round 8 did not have. Until the first proposal: 46,621 |
| 11 | N1 `notes`, not seen before: a bug and a command line | free model found the cause and wrote a first fix that could still give a number twice; Antigravity corrected it and wrote the command line | 12 of 12 | 28,388 | no error of AgentOS in the run; merged |
| 12 | N2 `notes`: one new command, in the guided terminal in ASK mode | Codex planned, free model wrote, Antigravity and Codex reviewed | 9 of 9 | 55,829 | the work was right; four faults in what the person sees (F-180 to F-182); merged |
| 13 | P4, in the guided terminal in ASK mode, the suggested files taken as they were | Codex divided the plan among three parts, two free models wrote them, Antigravity corrected, Codex reviewed | 28 of 28 | 77,256 | until the first proposal 59,994. The free models had not seen the specification (F-196); merged |
| 14 | N3 `notes`: Markdown export in a new module, not seen before | Codex divided the plan; the main part was refused (F-204 to F-206) | stopped before a senior wrote | 13,000 | the coder ended it to save quota |
| 15 | N3 again, with the repaired code | Codex divided the plan among three parts, two free models wrote all of it, Antigravity corrected two lines, Codex reviewed after the merge | 12 of 12 | 53,440 | until the first proposal 39,047; two small faults in what the person sees (F-211, F-212); merged |

Round 9 was the correction inside round 8. After round 10 the independent review by Codex (16,429) found two weaknesses that the hidden checks do not cover. They were sent back and corrected (35,844). Three free models failed at that correction (F-177), so a senior did it. Then the change was merged; the merged program passes 28 of 28.

N1, N2 and N3 are the coder's own additions with their own hidden checks. They are not part of the frozen specification.

In round 12, 98% of what the free model wrote was kept. The change was small, but the plan (15,539) and the second review (16,873) by Codex together cost more than the review by Antigravity (23,417). For small changes a senior plan is the largest saving that is left.

**Who wrote the finished code** (added lines that come from the free models' change): P1 round 6 58%, P4 round 8 46%, P4 round 10 at least 65%, N1 14%, N2 93%, P4 round 13 76%, N3 round 15 98%.

**Free models only, no senior** (the plan of round 13, its three parts, three runs each, graded before any review):

| Workers see | Hidden checks passed, of 28 | Missing parts |
|---|---|---|
| only the job that the senior wrote (as in round 13) | 2, 2, no program | 1 of 9 |
| also the whole request of the person (F-196) | 23, 26, 27 | 1 of 9 |

Gemini 3.5 Flash-Lite wrote the program in four of the five runs that have one, two in each group; Cloudflare's gpt-oss-120b wrote the other, in the second group.

Not comparable with the frozen benchmark: these are single pilot runs, AgentOS was changed between them, and the arms with Claude Code and Copilot alone have not run.

## Check of the package after round 15

Run `g8a`, 23 December 2026, wheel `12126992f426efdf`, code identical to the working tree:

- Full suite against the installed wheel: 2,353 passed, 2 skipped, 1 failed. The failure was a test of the coder that sent an edit without its text, which the stricter question of F-207 rightly shows in full. The test was corrected; its whole file then passed against the same wheel (37 of 37). So 2,354 pass.
- The two skipped tests ask real providers and run only on request.
- Clean installation and upgrade: both ended with 0. `ruff`, `pip check` and `pip-audit` (both lock files): no findings.

## Correction of the senior tokens (23 December, 23:50)

Two mistakes in counting were found and repaired (F-234). Codex reports as "last" only its last request to the model, so a turn with several requests was counted too low, and a second answer in one run replaced the first. Computed again from the raw reports of every run:

- Round 12 (N2) cost **95,289**, not 55,829. Of these, 57,800 are cached input of Codex.
- The first sales report (`d1-c-1`, below) cost **79,698**, not 41,006.
- Round 14, which was stopped, had cost 27,968 until then, not 13,000.
- All other rounds were right.

Also, the note at the top is only true for Antigravity: its cached input is left out. The numbers of Codex contain it, about 9,344 for each session. Codex therefore looks more expensive here than Antigravity.

## General projects: not program code (23 December, evening)

The same method, with hidden checks of the coder's own that are not part of the frozen specification. Copilot had no quota left and Antigravity 2 to 4 %, so Codex led nearly all of them. Between the runs AgentOS was changed.

| Run | Project | Hidden checks | Seniors | What it showed |
|---|---|---|---:|---|
| `w1-c-1` | LinkedIn post, old version | none | 0 | twelve test cases for a CSV import instead of a post (F-213) |
| `w1-c-2` | the same, general way | none; 55 of at most 120 words | 32,724 | merged |
| `w2-c-1` | 60 second script in Hindi | 6 of 7 | 12,724 | too short, 33 seconds (F-224) |
| `d1-c-1` | sales report with a chart | 6 of 7 | 79,698 | numbers right, chart broken (F-219, F-221) |
| `v1-c-1` to `v1-c-3` | cut the silence out of a video | not finished | not counted | F-217 to F-220 |
| `v1-c-4` | the same | 7 of 7 | 25,853 | merged; the lead named a weakness and left it (F-226) |
| `m1-c-1` | launch package: calendar, three posts, newsletter, script | 9 of 10 | 27,071 | the lead's own edit made the script too short |
| `d1-c-2` | sales report again | no result | 31,569 | the script crashed after the senior had judged it (F-227) |
| `d1-c-3` | sales report, with a first run before the senior | 7 of 7 | 31,546 | merged; the crash was found and sent back without a senior |
| `m1-c-3` | launch package again | 10 of 10 | 27,100 | merged; six files from three free models at once. One sentence without a source was overlooked by Codex |
| `v1-c-6` | video again | not finished | 44,713 | Codex rewrote the script and never learned that its version crashed (F-229) |
| `v1-c-7` | video again | 7 of 7 | 28,889 | merged |
| `w3-c-1` | rewrite a text in at most 90 words, and in German | 6 of 6 | 25,173 | merged. One of the checks first did not know the spelling "sign-up" and was corrected, not the result |
| `q1-c-1` | a question about two files | read by the coder: right | 0 | one free model, 748 tokens |
| `w2-c-2` | Hindi script again, in ASK mode | 6 of 7 | 29,662 | F-230, F-231, F-232 |
| `w2-c-3` | Hindi script again | 7 of 7 | 28,169 | AgentOS itself refused it for 47 instead of 48 seconds; repaired after that |
| `g1-c-1` | notes to a to-do list and an email, in a folder without Git | read by the coder: right | 24,698 | merged; no fault of AgentOS in the run |

After the acceptance review (24 December, from 00:10). Codex judges texts with a short instruction from `w2-c-4` on, and plans with it from `w1-c-4` on:

| Run | Project | Hidden checks | Seniors | What it showed |
|---|---|---|---:|---|
| `s1-c-2` | one-page website | looked at by the coder: every fact, good on a phone | 27,714 | merged; first sorted as a bug repair because the cafe is called "Repair Cafe" (F-271) |
| `n3-c-3` | code: N3 again | 12 of 12 after one correction | 103,246 | free models wrote wrong tests, which only the checks after the review found (F-275); Codex read everything again for the correction |
| `w1-c-3` | post from a facts file | none; AgentOS's own checks passed | 12,505 | merged; the facts file stays as it is |
| `d1-c-4` | sales report | 7 of 7 | 32,126 | merged; the report was readable before the question |
| `m1-c-4` | launch package | 10 of 10 | 21,087 | merged; two claims without a source (F-265) |
| `w2-c-4` | Hindi script | 6 of 7 | 6,937 | 32 seconds, and AgentOS did not notice (F-264) |
| `w2-c-5` | Hindi script | 7 of 7 | 15,581 | merged; AgentOS noticed 44 seconds and Codex repaired it in the same session |
| `w1-c-4` | post, then "Make it funnier" | none; AgentOS's own checks passed | 5,958 for the post | merged; the follow-up was understood and stopped there |
| `d1-c-5` | sales report | not finished | 12,436 so far | Codex forgot the script in its plan; AgentOS adds it since then |
| `k1-c-1` | summary of meeting notes | none | 6,034 | F-266 |
| `k1-c-2` | the same | read by the coder: complete, 52 words | 5,926 | the notes stay as they are |
| `n3-c-4` | code: N3 again | 12 of 12 at the first attempt | 29,663 | |
| `v1-c-9`, `m1-c-5` | video, launch package | stopped by the coder | not counted | F-273 and F-254 |
| `v1-c-10` | video | 7 of 7 | 14,366 | merged |
| `w3-c-2` | rewriting in two languages | 6 of 6 | 12,900 | merged |
| `m1-c-6` | launch package | 10 of 10 | 14,852 | merged; no claim without a source found |
| `d1-c-6` | sales report | not finished | 49,835 | a false alarm of AgentOS about the sign "€" (F-268) |
| `d1-c-7` | sales report | 7 of 7 | 19,002 | merged; the script worked at the first go. The chart is right but plain (F-276) |
| `d1-c-7`, follow-up | "Make it shorter", then one correction in plain words | read by the coder: numbers right, the wanted sentence missing | 38,353 | merged; the new report replaced the old one that AgentOS had made (F-278, F-279) |

**With a senior alone** (`--senior-only`, nearly the same version and the same checks, Codex writes everything itself):

| Run | Project | Hidden checks | Senior alone | With free models |
|---|---|---|---:|---:|
| `d1-s-1` | sales report | 7 of 7 | 29,877 | 19,002 (`d1-c-7`) |
| `n3-s-1` | code: N3 | 12 of 12 | 45,753 | 29,663 (`n3-c-4`) |
| `m1-s-1` | launch package | 10 of 10 | 13,130 | 14,852 (`m1-c-6`) |
| `w1-s-1` | post | AgentOS's own checks passed | 5,364 | 5,958 (`w1-c-4`) |

This is not the frozen benchmark: the senior alone also worked inside AgentOS, and each number is one run. For short texts no saving is claimed. The chart of the senior alone was better than that of the free model.

These are single runs. Whether the texts are good is for the owner to judge.

## Check of the package after these runs

Run `g28a`, 24 December 2026, 01:12, wheel `22d95d5056c6cb52`, source fingerprint `bd4c8cea6cacc653`: 2,580 passed, 2 skipped, 0 failed against the installed wheel; clean installation, upgrade, `ruff`, `pip check` and `pip-audit` without findings. Installed on the owner's Mac. The last two repairs after the final looks of the reviewers were three lines with tests.

## Phase 12: one session or two (24 December, 10:55)

The recorded plan and review messages of `w3-c-2`, `m1-c-6` and `d1-c-7` were sent again three times each, with the lean settings of Codex. The review went once into the session of the plan and once into a session of its own. Quota units: new input 1, cached input 0.1, output 5.

| Project | Review in | New input | Cached | Output | Quota units, mean | Result |
|---|---|---:|---:|---:|---:|---|
| Text in two languages | a session of its own | 2,034 | 2,176 | 517 | 4,835 | 6 of 6 in all three |
| Text in two languages | the session of the plan | 1,972 | 4,146 | 460 | 4,685 | 6 of 6 once, 5 of 6 twice |
| Launch package | a session of its own | 3,268 | 2,176 | 1,052 | 8,746 | 10 of 10 twice, 9 of 10 once |
| Launch package | the session of the plan | 3,385 | 4,441 | 803 | 7,846 | 10 of 10, but once five missing files stayed |
| Sales report | a session of its own | 8,341 | 2,176 | 1,824 | 17,679 | 7 of 7 in all three |
| Sales report | the session of the plan | 8,222 | 4,054 | 431 | 10,782 | 7 of 7 in all three, once without a usable answer |

New input is the same within 300 tokens. The large difference for the sales report comes from the output: twice, the senior rebuilt the chart with a scale and a grid. Decision: two sessions stay.

## Phase 12: real runs with the new version (24 December, 11:25 to 11:52)

| Project | Runs | Before, billed | Now, billed | Change | Change without cache | Hidden checks |
|---|---:|---:|---:|---:|---:|---|
| Text in two languages | 4 | 16,208 | 8,866 | −45% | −27% | 6 of 6 in all four |
| LinkedIn post | 3 | 3,854 | 2,921 | −24% | −28% | AgentOS's own checks, three times |
| Launch package, six files | 3 | 19,908 | 14,742 | −26% | −6% | 10, 10 and 9 of 10 |
| Sales report with chart | 2 | 21,810 | 16,182 | −26% | −12% | 7 of 7 twice |
| Code: export for `notes` | 2 | 18,808 | 26,056 | +39% | −17% | 12 of 12 twice |
| **All five together** | 14 | 80,588 | 68,767 | **−15%** | **−16%** | |

Runs: `w3-r-1` to `-3`, `w3-t-1`, `w1-r-1` to `-3`, `m1-t-1` to `-3`, `d1-u-1`, `d1-v-1`, `n3-p-1`, `n3-v-1`. The versions between them differ in repairs that these runs led to. `m1-r-1` to `-3` are not counted: there, all checking models were at their limit, and the senior wrote everything anew (F-305). In `d1-u-1`, seven false doubts stood under a right report; in `n3-v-1`, the tests were offered although the main part was missing. Both are repaired.

Check of the package: run `g12c`, 24 December, 12:01, wheel `4fc0a01c7e478632`, source `c16cd7b4495e47f3`: 2,706 passed, 2 skipped, 0 failed; clean installation, upgrade, `ruff`, `pip check` and `pip-audit` without findings. Installed on the owner's Mac.

Solution of `docs/BLIND_COMPARISON.md`: with free models are 1 B, 2 A and 3 B; the senior alone wrote 1 A, 2 B and 3 A.

## AgentOS 2.0, phase 2: lessons (24 December, 15:40 to 16:42)

One project (`w1`), two tasks that taught (a post, a launch package), then the same new task `t2` (a plan and three texts for freelancers) with and without lessons, taking turns. Runs `t2-a-on1` to `-3`, `t2-a-off1` to `-3` (teaching runs in `w1-l-4`), `t2-b-on1`, `t2-b-off1` (newer version, `w1-l-5`). Not counted: `t2-b-on2`, `t2-b-off2`, where no free model had quota left, and `t2-c-on1`, which was stopped for the same reason.

| Run | Quota as billed | Without cache | Files changed by the senior | Exaggerating words per 100, draft and finished | Hidden checks |
|---|---:|---:|---:|---:|---|
| `t2-a-on1` | 20,833 | 22,907 | 3 of 4 | 1.5, 0.6 | 10 of 10 |
| `t2-a-on2` | 18,531 | 20,605 | 3 of 4 | 1.9, 0.0 | 10 of 10 |
| `t2-a-on3` | 21,884 | 23,958 | 4 of 4 | 1.1, 0.5 | 10 of 10 |
| `t2-b-on1` | 16,064 | 22,400 | 4 of 4 | 1.2, 0.0 | 10 of 10 |
| `t2-a-off1` | 18,265 | 20,339 | 2 of 4 | 2.4, 1.9 | 10 of 10 |
| `t2-a-off2` | 17,348 | 23,684 | 4 of 4 | 3.2, 0.0 | 10 of 10 |
| `t2-a-off3` | 13,765 | 23,211 | 3 of 4 | 2.7, 1.4 | 10 of 10 |
| `t2-b-off1` | 20,002 | 22,076 | 3 of 4 | 2.1, 1.0 | 10 of 10 |

Drafts alone, without a senior, and the reasons for the design: `docs/AGENTOS_LEARNING_MEMORY.md`. Tools: `~/agentos-live/bench/` (`next.sh`, `take.sh`, `fork.sh`, `arms.sh`, `chain.sh`), `~/agentos-live/tools/improvement/arms.py`, hidden checks `general/t2.py`.

Check of the package: run `g13b`, 24 December, wheel `e18841fe8c3c925e`, source `3a1f052a2e3af1a3`: 2,828 passed, 2 skipped, 0 failed; clean installation, upgrade, `ruff`, `pip check` and `pip-audit` without findings. The first run (`g13a`) had two failures outside the product: the generated list of commands was old, and a stand-in in a test lacked a method.
