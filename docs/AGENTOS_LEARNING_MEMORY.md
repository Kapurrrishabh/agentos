# Phase 2: the memory of lessons

**24 December 2026.** What a senior corrects once, the free models are told before they write again.

## Result

**Built. Drafts and finished texts get better. The senior does not get cheaper.**

- Free models used 37 to 82% fewer exaggerating words after a senior had corrected such words once.
- In four real pairs with Codex, the finished texts held 2 such words with lessons and 9 without.
- The senior's quota stayed the same, because it also rewrites right sentences by taste.

Your gate asks for "improved quality **or** reduced rework" without more cost than benefit. Better
quality is shown, less rework is not. The rules cost the senior nothing.

## How it works

```text
free models write -> the senior corrects -> you take the change
                                              |
     next task begins: one free model compares old and new, and names the mistake as a short rule
                                              |
              AgentOS checks the rule -> SQLite -> at most five go to the next free models
```

1. **After the review** AgentOS only keeps the correction. Nobody waits, and nothing is asked: after a
   large task all free models have reached their limit of the minute, and the most instructive
   correction was lost in the first version.
2. **When the next task begins** and you have taken that change, a free model says which mistake would
   come again. It sees the changed sentences, your facts, and the words that the senior took out and
   that no fact holds. This runs beside the first step and takes 1 to 5 seconds.
3. **AgentOS checks the answer.** The model has to quote what was wrong. The quoted words must have stood
   in the draft and must be gone from the senior's version. Commands, addresses, numbers, and rules that
   loosen checks or concern security are refused.
4. **The next free models** get the rule with the words that were wrong.

## Your rules for this phase

| Your rule | How it is kept |
|---|---|
| Lessons come from real failures and corrections | From corrections by seniors, reasons you give when you send something back, and crashes of programs. Only if you have taken the change |
| Nobody silently overwrites accepted rules | If a correction speaks against a rule, the rule stays and you are told. Only you take it out |
| At most five for a worker | Yes, and only for the same kind of work: text, table or code |
| Duplicates and contradictions | A repeated mistake counts for the rule that exists and adds its example. Contradictions are reported |
| Useless ones are retired | After six times in a row without effect, and you are told |
| Nothing private becomes global | Rules never leave their project. Nothing is learned from security work or private files. The senior's own words are not used, because they can quote a private file |

Your example had fields such as `confidence: 0.95`. There is no such number, because a model would
have to invent it. Instead, AgentOS counts what happened: how often the mistake was corrected, how
often the rule was given, and how often in a row it had no effect.

Separate folders for lessons, patterns and preferences were not built. SQLite is the truth, and
`LESSONS.md` shows it readable. Full-text search was not needed: a project keeps at most 30 rules of a
kind.

## What was measured

Same model (`gemini-3.5-flash-lite`), same task, one half of the drafts with rules and one half
without. "Exaggerating words" are words such as "completely", "easily" or "in seconds" that seniors
kept taking out. The counting did not know which draft had which rules.

| Drafts of free models | Without rules | With rules | Drafts |
|---|---:|---:|---:|
| LinkedIn post, rules written by me from recorded corrections | 2.5 per 100 words | 0.45 (−82%) | 8 and 8 |
| Launch texts, the same rules | 2.4 per 100 words | 0.9 (−61%) | 5 and 4 packages |
| Plan for a week, the one rule that AgentOS learned itself | 4.9 per package | 3.1 (−37%) | 13 and 13 packages |
| Invented file names in a table, rule only as a hint | 2.7 per table | 3.0, **no effect** | 7 and 7 |
| Invented file names, table sent back for repair | 17 in six tables | 1 | 6 |

In the last line, AgentOS told the free model which names do not exist and which texts there are.

The last two lines changed the design: what AgentOS can measure, it now sends back to a free model by
itself, once a senior had to correct it in that project.

**The whole way with Codex.** One project, two tasks that taught, then the same new task (a plan and
three texts for freelancers) four times with and four times without lessons. The fourth pair ran with a
newer version. Quota and kept sentences are from the first three:

| | With | Without |
|---|---:|---:|
| Exaggerating words in the drafts, all four | 10 | 21 |
| Of these, "completely" and "entirely" | 1 | 8 |
| Exaggerating words in the finished texts, all four | 2 | 9 |
| Hidden checks | 10 of 10, four times | 10 of 10, four times |
| Sentences of the draft that the senior kept | 27% | 46% |
| Quota without cache | 22,490 | 22,411 |
| Quota as billed | 20,416 | 16,459 |

- **Better texts:** yes, in the drafts and in the finished texts.
- **Less rework: no.** The senior rewrites right sentences too, by taste. That varies from 2 to 22 kept
  sentences of about 22 in the runs without lessons alone, so three runs prove nothing about it.
- **Less quota: no.** Without the luck of the cache both cost the same. The rules themselves cost the
  senior nothing, because it never gets them.
- **Hidden checks no longer show a difference.** Harder ones are the first work of phase 1.

A fifth pair does not count: Gemini's 500 free requests of the day were used up, so no
free model wrote anything. For the same reason **two parts of the last version were tested with
stand-ins and single real requests, but not yet in a whole real run**: sending a table back, and trying
again to learn at the next step if no model was free.

## What did not work first

| Tried | What happened |
|---|---|
| Vague rules, such as "no unsupported claims" | Changed nothing about the words in drafts |
| Learning right after the review | Lost the lesson of the largest task |
| Counting words that seniors remove, without a model | Right in only 70 to 80% of the cases, since seniors leave the same word in at other times. Now it only helps the learning model |
| Dropping a rule after three misses | Would have dropped the best rule first, since it helps in most tasks and never in all |

## Reviews

By my own reviewers, not by the Codex Reviewer.

| Look | Security | Acceptance |
|---|---|---|
| 1 | Refused: the senior's words could quote a private file | Refused: opposite rules counted as the same, Hindi did not work, refused changes taught |
| 2 | Accepted with conditions | Refused: one more opposite, and lost corrections |
| 3 | Accepted; found an error in an older change (F-329) | Accepted with conditions |
| 4 | Accepted with conditions: names of private files | No further look needed if the three repairs stay small |
| 5 | **Accepted** | |

All conditions are repaired, each with a test. After the last look only one form was added: "must not be
longer than". The security review also found an error that the version installed at midday has: a key on
a line of its own could reach a free model during the sentence check (F-314). It is repaired too.

**Known limits.** The filter for rules knows English and some German; a harmful rule in other words could
pass it, so you see every rule before it is used, and a senior still reviews every draft. A rule that
you remove can come back in other words.

## Commands

```bash
agentos memory lessons
agentos memory lessons --add "Write as one friend to another."
agentos memory lessons --remove <ID>
```

`AGENTOS_LESSONS=false` switches it off.
