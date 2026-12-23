# AgentOS: plan of actions

**Goal:** a hierarchical multi-agent orchestrator as described in `AGENTOS_CORRECTED_TARGET_ARCHITECTURE.md`. The comparison with the code is in `AGENTOS_ARCHITECTURE_ALIGNMENT_REPORT.md`, defects are in `FIXES_TO_PERFORM.md`.

**Rules:** connect what exists instead of building it twice. Each action needs a test. An action is ticked only when its test passes. No live agents or models before Gate 7.

**Now:** Phase 9c, the new terminal, and the first real use. **A tick** in Phases 1 to 8 means built, connected to the live commands, and passing its own tests. The reviews of Phase 9 unticked eleven points. Both reviewers then accepted the fixes. Phase 9b was reviewed in three rounds. On 22 December the first real free models answered. Real coding agents have changed nothing yet.

## Phase 0: Alignment
- [x] 0.1 Read the owner's documents; the newer version, with project memory, applies
- [x] 0.2 Map all components to the code
- [x] 0.3 Write the alignment report
- [x] 0.4 Create this plan and the fix record

## Phase 1: Open review findings (Gates 1, 3, 4)
- [x] 1.1 Approval of single free models, for 30 days, blocked after a reported cost (F-04)
- [x] 1.2 Direct model requests follow the same rules (F-03)
- [x] 1.3 Queue, log and routing reasons only of this project (F-05)
- [x] 1.4 Never touch a merge that a person started (F-01)
- [x] 1.5 Installation includes what Groq, Gemini and Codex need (F-02)
- [x] 1.6 Used-up agents: working commands, notices, waiting times (F-06, F-08, F-10, F-13, F-14, F-18)
- [x] 1.7 Busy providers are left alone, also in the next step (F-07)
- [x] 1.8 Approval tied to the key (F-09)
- [x] 1.9 File checks use the project's root (A-12)
- [x] 1.10 Later reverts are recognised (F-22)
- [x] 1.11 Low findings (F-15 to F-17, F-19 to F-21)

## Phase 2: Task contract, allocation, admission
- [x] 2.1 Store the full contract with every step (A-01)
- [x] 2.2 Allocator decides plane and role per step (A-02)
- [x] 2.3 One resource manager per terminal; leases for local and hosted models, research and tools (A-03)

## Phase 3: Routing and load balancing
- [x] 3.1 `CodingAgentRouter` chooses seniors live, with quota, author and recent turns (A-04)
- [x] 3.2 Every decision is saved with candidates, reasons, lease and outcome (A-04, A-06)
- [x] 3.3 Results per model, task type and role guide the score (A-06)
- [x] 3.4 Measured results replace the 7-billion rule (A-05)
- [x] 3.5 A weak answer goes to another model (A-07)

## Phase 4: Parallel work by several models
- [x] 4.1 Repair the parallel runner (A-09)
- [x] 4.2 Independent reading steps run side by side in live commands (A-08)
- [x] 4.3 Workflows split analysis, test design and research into separate child tasks
- [x] 4.4 Seniors can use several workers at once through MCP (A-23)

## Phase 5: Tools and research for all workers
- [x] 5.1 One tool registry and broker per project, with time limits (A-11)
- [x] 5.2 Path C: AgentOS looks up code, tests and symbols for the worker (A-10)
- [x] 5.3 Path B: a model proposes a tool call, AgentOS checks and runs it (A-10)
- [x] 5.4 Path A: direct tool calls, only for models where this was verified (A-10)
- [x] 5.5 Real research step with sources (A-13)

## Phase 6: Quality gate and supervision
- [x] 6.1 Outcomes of an answer: accepted, another try, or a senior. A step that nobody can do is blocked (A-14)
- [x] 6.2 One loop supervises the steps, hands work over and sets the final state. It is in the terminal code
- [x] 6.3 Answers of seniors go through the gate too. Their changes go through scope, checks and review (A-14)

## Phase 7: Project memory and shared context
- [x] 7.1 Safe outbox: ordered events, no silent loss, repeatable (A-16, A-17)
- [x] 7.2 Events for accepted steps, reviews, decisions, merges, issues (A-15)
- [x] 7.3 Graph: new kinds, provenance, project limits, automatic update, safe failure (A-19)
- [x] 7.4 Record of issues and fixes with their states
- [x] 7.5 Generated context files with index, hashes and ownership (A-20)
- [x] 7.6 One context packet per worker, for seniors and free models (A-15)
- [x] 7.7 Record what each worker got; reuse and send only changes (A-21)
- [x] 7.8 Repair `memory propose` (A-18)
- [x] 7.9 Tests of section 7.7

## Phase 8: Measurement
- [x] 8.1 Rates by model, role and task type; escalation, retry, rework (A-22)
- [x] 8.2 Senior-only comparison; "saved" only when both sides were measured (A-22)
- [x] 8.3 `agentos usage` shows observed, estimated and unknown separately

## Phase 9: Gate 6
- [x] 9.1 Full tests, Ruff, mutation check
- [x] 9.2 Installed package: clean install, upgrade, rollback, audit
- [x] 9.3 Independent reviews; fix and repeat
- [x] 9.4 Records and gap register match the evidence
- [ ] 9.5 Review packet and your acceptance
- [x] 9.6 Commit; push after your answer about the public repository
- [x] 9.7 Say "live testing ready" and stop

## Phase 9b: API models at senior level (your decision of 22 December)
- [x] 9b.1 A senior's answer is judged against its question; a refusal goes to another senior (F-78 to F-80)
- [x] 9b.2 You mark a model as senior level: `agentos models allow <provider> <model> --senior`
- [x] 9b.3 It joins the senior pool: choice, handover, quota, author and measurement like the other seniors
- [x] 9b.4 Plans and reviews by API seniors, also while a coding agent works in another window. Several at once for one objective is not built
- [x] 9b.5 Code changes by API seniors, inside the declared files, with checks and your approval
- [x] 9b.6 32,000 tokens per request for senior models, 8,192 for all others. Only keys with a free limit; the OpenAI API stays off
- [x] 9b.7 Tests, independent review, package check, commit

## Phase 9c: a terminal like Claude Code, and the first real use

- [x] 9c.1 Connect six providers with the owner's keys (typed by the owner) and allow seven services
- [x] 9c.2 First real answers: Gemini, Groq and Cloudflare work. SambaNova asks for a payment method. GLM on OpenRouter was busy
- [x] 9c.3 Repair what the first real use showed (F-105 to F-112)
- [x] 9c.4 Input box with menus for `/` and `@`, status line, mode key
- [x] 9c.5 Live view of steps, agents and models; answers with formatting that hides nothing
- [x] 9c.6 Decide about a change where it is shown; `/connect` and `/allow`
- [x] 9c.7 Review by two independent reviewers, and repairs
- [x] 9c.8 Check of the installed package
- [ ] 9c.9 The owner tries it and approves the commit

## Phase 10: Gate 7, together with you
- [x] 10.1 You: hosted keys and sign-ins (six providers and Copilot). Memory is only needed for a local model
- [ ] 10.2 Twelve experiments of section 8.3 on two disposable projects
- [ ] 10.3 Comparison with senior-only runs
- [ ] 10.4 Final verdict and your sign-off

## Waiting for you
| | Decision |
|---|---|
| 1 | Accept Gate 6 yourself, since Codex is not to be used as reviewer |
| 2 | Keep that reviews may start before the merge? Your design says so too |
| 3 | Antigravity and Codex stay switched on before their live safety tests? |
