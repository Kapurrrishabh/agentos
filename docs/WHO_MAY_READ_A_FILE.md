# Who may read a file that the person names (F-379)

**25 December 2026. Design, not built.** Result of the architecture look and of a security look at this text. What both asked for is already in it.

## The problem

AgentOS decides from the words of a request whether free models may read a file. "Do not use orders.csv" is known since F-378. What needs understanding is not: "students.xlsx is none of your business" releases the file, as every version before did (12 of 30 test sentences, E-22). One harmless mention, an older request or the plan of a senior also wins over a clear no. Longer lists of words failed three times: they took ordinary requests for a refusal.

## The rule

1. **Four answers instead of two:** no, yes, doubt, not named.
   - **No:** a clear refusal anywhere in the present request (the narrow rule of today).
   - **Yes:** every mention has a known form of use ("from", "use", "chart of"), and no negating or private word stands in the request.
   - **Doubt:** everything else. The file stays until the person has answered.
2. **What counts:** what the person typed or answered last. "Use orders.csv." as the last sentence releases the file, because the messages of AgentOS promise that. A no in an earlier request holds until the person says otherwise. If two windows answer at the same time, the no wins.
3. **The plan releases nothing.** A model wrote it, and that model has read files that can hold instructions. If only the plan names a table, that is a doubt.
4. **No model releases a file.** The layer that would receive it must not decide about it. Later a model may turn a yes into a question, never the other way round.
5. **One question** for all doubtful files, in every mode, with "No" preselected. Esc keeps the files here. It names the providers, and says that Codex, Copilot and Antigravity can still read them.
6. **The answer** is one row in `Approval` for each file, on the top task, with a kind of its own, so that no yes for a command or a picture can pass as one for a file. Rows are only added. A yes counts for this person, project, request, real name on the disk and the providers that the question named; a no also holds for follow-ups. If the row cannot be read, the file stays.
7. **All doors** ask `PrivateFiles`, and nobody else calls the rules about words. A door that forgets to ask is then safe.
8. **One line** before the first content leaves: "Free models get orders.csv for this request." It informs and is no consent.
9. **Nobody there** (no terminal, MCP): the file stays, and the record says so. MCP clients never ask and never release.
10. **In tasks about code,** doubt counts only for endings that mostly hold rows (tables, `.json`, `.sql`, `.vcf` and others) and names that sound private. A clear no counts for all.
11. **The words of the person** are kept in a field of their own when they are typed, and never searched for in a description. Everything from MCP, plans and workers stays outside that field.
12. **The content counts, not only the file.** A file in doubt is compared like a private one (`in_work`) before every request, and its rows do not stand in lessons, in the memory or in later requests.
13. **The question** shows names cleaned of control characters, as for commands.

## Order of building

- **Part A:** the four answers, the order, one place for all doors, the line on the screen.
- **Part B:** the question. If Part A alone keeps too many ordinary files here, both are installed together.

## Gaps in the code that this closes

| Severity | Where | What happens |
|---|---|---|
| High | `services/tree_work.py` (`facts_by_file`), `services/coding_run_service.py` (prompt of API models at senior level) | These doors decide by words only |
| High | `services/surroundings.py` (`is_named`) | One harmless mention is enough for a yes |
| Medium | `private_files.py`, `delegation/service.py` | The search for the words of the person stops at the first task with "Objective:". An outside MCP client can write that itself, and so release a file |
| Medium | `services/earlier.py` | Earlier requests are cut to 700 characters, and a no behind that is lost |
| Medium | `tui/guided.py` | "Make it shorter" becomes "Change orders.csv: ...", which counts as naming the file |
| Medium | `private_files.py` (`in_remark`) | "Leave orders.csv out", said later, does not take a yes back |
| Low | `delegated_step_service.py` | Learning runs later and judges by the old words |

## What tests must hold

1. A doubt without an answer keeps the file at every door.
2. No answer of a model, plan, worker or MCP client can release a file.
3. A clear no wins over a harmless mention, an earlier request and the plan.
4. An earlier no holds in a follow-up, also after "make it shorter" and `/replan`.
5. Two windows with two different answers: the file stays.
6. Without a terminal nothing is sent, and the record says why.
7. "Use orders.csv." as the last sentence releases exactly that file.
8. A yes counts only for the files in the question.
9. For each door: a table with short rows appears in no request to a stand-in model.
10. No module except `private_files.py` calls the rules about words.
11. The ordinary sentences in `REPORTS` (`test_private_files.py`) are never a clear no.

**Before installing,** with new sentences by somebody else: at most 1 of 40 refusals is read as a clear yes, and at most 1 in 5 ordinary requests that name such a file leads to a question.

## First measurement of a draft

A draft of the four answers (signs such as "not", "private", "keep" near the name make a doubt) on 140 sentences by an author who knew neither the code nor the rules, measured once:

| | Installed `8d29f5b4` | Prepared `c897e242` (clear no only) | Draft with four answers | Limit |
|---|---:|---:|---:|---:|
| Refusals that pass as a yes | 41 of 50 | 35 of 50 | 5 of 50 | 1 of 40 |
| Ordinary requests held back or asked about | 0 of 80 | 0 of 80 | 15 of 80 | 1 of 5 |

So the draft is not good enough yet. All five misses name the file without saying what to do with it ("invoices_2025.xlsx is taboo"). A yes therefore needs a known form of use at every mention, as the architecture look said. That will lead to more questions, and has to be measured with new sentences: `blind140.py` is used up.

Counted only for files about which AgentOS would ask at all (tables, settings, names that sound private), on the same 140 sentences:

| Draft | Questions in ordinary requests | Refusals that pass as a yes |
|---|---:|---:|
| Signs near the name | 8 of 45 | 4 of 38 |
| Signs, and a known form of use at every mention (written after the sentences were seen) | 20 of 45 | 1 of 38 |

Neither meets both limits. **Next experiment (E-23):** signs near the name, and a free model that reads the request may turn a yes into a question. It can never release a file.

Tools: `~/agentos-live/tools/quality/` (`proto-before-blind140.py`, `blind80.py`, `blind140.py`, `refusals.py`).

## For the owner to know

A table that only the plan of a senior names is asked about as well. That can mean one more question. It can be changed in one place if it is too careful.
