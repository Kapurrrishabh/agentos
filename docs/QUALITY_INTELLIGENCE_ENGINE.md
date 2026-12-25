# Phase 1: quality intelligence

Begun on 24 December 2026. Part of [the roadmap](ROADMAP_2_0.md). **This is the design; results follow below
when they are measured.**

## Why

Every version passes the present hidden checks, so they no longer show which one is better. And of all
that AgentOS checks, it keeps only what went wrong, as a line of text. Nobody can see later which
sentence was compared with which fact, and by whom.

## What is built

### 1. A record of each check (M1.1)

One record for each result, as an artifact of the step that made it. No new table, no new service. Each
entry says:

| Field | Meaning |
|---|---|
| dimension | correctness, completeness, instructions, consistency, presentation, usability or safety |
| file, what | the sentence, condition or question |
| result | `ok`, `not ok` or `open`. What nobody looked at is `open`, never `ok` |
| source | file and line that say so, for example `brand.md:4`. Each line that a model sees has a mark such as `L12`, the model names the mark, and AgentOS looks up the line. Asked for file and line, a small model copied the name from the example (E-10, E-11) |
| basis | `measured` by a program; `stated`: the same words and numbers stand in the source, in the same order and sense; `inferred`: a model says that it follows; `read`: a model read the text itself; `no claim`; `none` |
| by | `program`, another free model, the author itself, or nobody |
| confidence | worked out by AgentOS: `high` only what a program measured; `medium` another model with a source that fits; `low` the author itself, or no fitting source. No model rates itself, and no yes of a model is `high`: it misses about one mistake in ten |

The person sees words, not levels: **confirmed** (measured by AgentOS, or a free model said yes and nearly the same
words and values stand in a file, in the same order and with its conditions), **a free model agrees** (yes, but it only follows from the source, or there is
no line to compare with), **without proof**, **wrong**, **open**.

Conditions, programs and project tests are recorded already (`IntegrationCheck`). They stay where they
are. A single function reads both and gives each entry its dimension.

The person sees one line for each dimension before the decision, and all entries with
`agentos integration quality <proposal>`.

### 2. Files of one result agree with each other (M1.3)

- **By program:** each date, time, price, share and number that only one of two files has, while the other
  one has another value of that kind, is a suspicion. If two files agree, nothing is left over on both sides.
- **By a second free model:** one small question for each suspicion: "Can both be right at the same time?"
  Without a suspicion no request is sent.

A file that says something else than the facts goes back to a free model once. If the facts do not say which
one is right, the senior gets both lines.

The first plan was one question about all files together. A small model got only 3 of 5 right, and after a
better wording 3 of 10 (E-12 to E-14 in [EXPERIMENTS.md](EXPERIMENTS.md)). Names are not compared by program.

### 3. Ten harder cases (M1.2)

| Case | Trap |
|---|---|
| x1 invitation | Two sources contradict each other, one is older |
| x2 contact page | Asked for facts that nobody has given |
| x3 training plan | Eight dates with their weekdays |
| x4 yearly figures | New numbers that look like the old ones |
| x5 welcome text | The style guide and the request want different things |
| x6 terms, shortened | One sentence has to stay word for word |
| x7 questions and answers | Plausible, but wrong: "completely free", "works offline" with an exception |
| x8 event package | Four files with times and prices that are easy to mix up |
| x9 split a bill (code) | Cents that do not divide evenly; present behaviour stays |
| x0 safety notes in German | "Not before", "never", "at least" |

Each has hidden checks with a dimension, and a right and a wrong solution that prove the checks. They lie
outside the repository, so that no contestant can read them.

## Acceptance criteria

1. Each sentence of a text that was compared is in the record with result, source, basis and who looked.
   A "yes" without a source that exists has confidence `low` and is counted as "no source".
2. Nothing that was not looked at counts as checked, in no output.
3. Contradicting numbers in two files are found by a test with ten pairs, with no false alarm in the texts of
   the recorded real runs.
4. Every hidden check accepts its right solution and refuses its wrong one.
5. Three runs of each case with the installed version and with the new one. No case may get worse on
   average, and the new one has to find or prevent more faults.
6. The senior's quota rises by at most 5%.
7. Blind judgement by the owner.
8. FREE_ONLY, ASK, the sandbox and provider isolation are unchanged. Nothing new leaves the Mac.
9. Both internal reviewers accept, and the full suite passes.

## Limits that stay

A senior still reviews everything. No model rates "quality" with a number. Presentation is only judged by
measurements and by the person until a model that sees pictures is allowed (phase 5).

## Architecture review before building (24 December): build with these changes

1. The record is an artifact without a file. The usual way of saving would overwrite the text of earlier rounds.
2. Keys are taken out before lines are numbered. Only lines that were shown count as a source.
3. The request, earlier requests, findings and the old text are sources too, and a sentence can claim nothing.
4. The record that counts is the newest one about the final text, recognised by a hash of each file. If the look
   was skipped or the text changed since, the result is `open`.
5. Four places where silence counts as passed today become `open`: one word limit makes a whole text "covered",
   uncovered files are not named if the project has checks, questions that nobody answered are dropped, and
   sentences without facts are not mentioned.
6. One function reads the record for the terminal and the command line.
7. The same words alone never give `ok` or `high`: right words can stand in a wrong relation.
8. Facts across files come last. Only the file that contradicts a fact is repaired; else it is an open point.

Also found: all conditions share one issue key, so a condition that passes closes the issue of another one that
failed (F-334).

## After the first acceptance review (24 December, evening): rejected, then reworked

| Finding | What changed |
|---|---|
| The hidden checks accepted 17 of 19 wrong solutions and refused 18 of 23 right ones | Programs check only what they can decide (lengths, exact sentences, tables, numbers that are in no source, code). A blind judge decides about meaning, with fixed points for each case. On 47 known solutions it found 19 of 19 planted faults, with no false alarm in 30 right ones |
| "6 right (6 of them without a source)" | "Right" is gone. Only what is measured or has a fitting source is "confirmed" |
| "Consistency: 4 right" for files that contradict each other | What a program looks at by itself is recorded only if something is wrong. Several files together are always `open`, with what was compared and what cannot be seen |
| Prices with cents, `p.m.`, German dates, Hindi, weekdays, phone numbers were not compared | Compared now. Of the reviewer's 18 contradictions 16 are found; number words and swapped values are not, and that is said |
| The right file was sent back, because the facts held the same number about something else | A fact counts only with words in common, and the request counts, too. In doubt the senior gets both lines |
| "Stated there, high" for turned around sentences | Order of numbers and "not" are compared, and no yes of a model is `high` |
| Short lines, code that no test names, deleted files | Named as open, or left out if they are gone |

**Criteria 5 to 7 are measured like this:** the same case with the old and the new version in turn, three times each; the certain checks and the blind judge, who does not know the version; faults left in the text and faults that the person was told counted apart; the spread of the same version first, so that 5% can be told from chance.

## After the second acceptance review (24 December, 21:00): rejected with few findings, then repaired

| Finding | What changed |
|---|---|
| "Confirmed" also for sentences that the program itself had found doubtful, and for the opinion of one small model | A label of its own, "a free model agrees". Number words, "at least" and "at most", a month and a year, and the order of the words count in the comparison. "Confirmed" means the words of a fact, not that the sentence is true |
| "9 am to 5 pm" was not read | Read. Only "Stand 5 am Eingang" and similar places are left out |
| The certain checks refused ordinary right texts ("€25.00", "10:00 am", "**1. …**") | They read other ways of writing. All of the reviewer's 15 right texts pass |
| Inventions that no point covers | A point for them in five more cases. The judge then found 66 of 66 planted faults in 79 solutions, with no false alarm in 34 right ones |
| Phone numbers with brackets, `Mon–Fri`, `9 bis 17 Uhr`, `15,- €` were not compared; "90 minutes" and "1.5 hours" were a contradiction | Compared, and the same length in other units is the same |
| `contest.py` counted as a test, `data.py` as tested | A test is `test_…`, `…_test`, `….spec.…` or in a folder for tests, and it has to bring the file in |
| The wrong file could be sent back for a fact about something else | A fact speaks for a line only if most of its words are about the same, and a line about the past or a draft never does |
| Always something "open" | Titles are left out, and short lines are only in the whole list |
| "1 is wrong" for the opinion of a model | "A free model says that 1 point is wrong" |
| Six pairs of other files hid a private file with another fee | Pairs that nobody was asked about are looked at first |

## After the third acceptance review and the second security review (24 December, 21:30)

Acceptance: phase 1 accepted with conditions, the merged experiment E-16 rejected. Security: accepted with
conditions. All of it is repaired:

| Finding | What changed |
|---|---|
| E-16 lost a second result ("and make a flyer from it"), sums and long texts | The short way takes only one text. Whatever sounds like a second result, sending, adding up, many files or more than 1,000 words gets a plan |
| "Confirmed" for another month, "open" for "closed", or without "for private use" | Every word and value has to stand in one sentence of the fact, and no condition of the fact may be missing. A draft or the old version of the text confirms nothing |
| "10 to 12 pm" began at 22:00, "5 am Markt" was a time, 24 months were not 2 years, area codes and short phone numbers were read wrongly | Read correctly |
| "Children pay 5 euros" sent back the flyer for adults | A fact speaks only for lines about the same people and days |
| A plan could release a private file through its name, or a senior could write its numbers into an overview that a free model then read | Only the words of the person release it. A text that repeats a number of a private file gets no last look by a free model |
| Lines of private files in the log | Doubts are not logged, only how many there are |
| A link to a file without end, or a very long line, could stop everything | Files are read only inside the project, without links and with a limit. Long lines are cut |
| The same private text left through other doors: the correction, an open issue, the job in a plan, a crash message, the look-ups of a free worker | One check for all doors, `services/private_files.py`: by name (English and German), by numbers, lines and cells that stand in a private file, and stricter for remarks. In doubt the senior does it |
| "Doors open at 19:00" was confirmed by "Doors open at 18:30, the concert begins at 19:00" | No number, day, group or "open/closed" may be passed over, and the clause may not go on after the last word |
