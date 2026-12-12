# Agent-Driven Development Lifecycle (ADLC)

## What a review protects

Suppose a critic finds a defect and the author edits the code before the Lead collects the report.
The objection still matters.
The Lead keeps the report, resolves the defect and obtains review of the changed code before delivery.
That lets work continue without treating the earlier review as evidence for later edits.

ADLC starts with the requested result and names the harm a check prevents.
It limits the action that could cause that harm, respects the decisions you reserve and keeps useful work after failure.
It reuses evidence and measures the effect on delivery, cost and your time.
The release lists these principles and the corresponding actions in `references/requirements.yml`.
The Python dependency lockfile serves a separate purpose.

## How ADLC works

**When AI agents can write code quickly, human attention becomes the bottleneck in software delivery.**
ADLC is an operating model built around a single human **Product Owner** — a product manager, founder, or technical lead — that turns one person's product judgment into the output of an entire engineering team.

ADLC sits above modern coding harnesses (Claude Code, Codex, Grok, Antigravity) and multi-machine orchestration (Orca ADE).
It lets one Product Owner steer **dozens — and in some cases hundreds — of features in parallel** and matches human involvement to each task: three checkpoints on an open-ended feature, one checkpoint on an exact ticket, and no checkpoints on bookkeeping.
AI agents handle architecture, coding, review in a separate session, browser-measured UI critique, and recovery.
They interrupt the human only where product taste or a real trade-off requires a person.

All shared memory lives in Git, and every feature records hard **KPIs**: human interruptions, wait time, review rounds, duration, and exact token and API spend.
That makes AI delivery **measurable, predictable, and continuously tunable**: you can drive human load down and forecast timelines and costs from real data rather than guesswork.

For day-to-day usage, see the [ADLC guide](ADLC%20-%20guide.md) and [Working with ADLC from Linear](ADLC%20-%20Linear%20guide.md).

**Contents**

- **[Part 1 — What ADLC is and why it works](#part-1--what-adlc-is-and-why-it-works)** *(~8 min, written for product people)*
  - [Where ADLC sits, and what harnesses leave unsolved](#where-adlc-sits-and-what-harnesses-leave-unsolved)
  - [The core idea: one Product Owner and a disciplined team of AI agents](#the-core-idea-one-product-owner-and-a-disciplined-team-of-ai-agents)
  - [What it feels like in practice](#what-it-feels-like-in-practice)
  - [What ADLC delivers for a team and a business](#what-adlc-delivers-for-a-team-and-a-business)
  - [Outside a single feature: roadmaps and open-ended research](#outside-a-single-feature-roadmaps-and-open-ended-research)
- **[Part 2 — Under the hood](#part-2--under-the-hood)** *(~8 min, routing and engineering architecture)*
  - [Automatic routing: AI sizes the process, not the human](#automatic-routing-ai-sizes-the-process-not-the-human)
  - [The feature lifecycle: Spec, Plan, Code](#the-feature-lifecycle-spec-plan-code)
  - [Architecture, memory, and guardrails](#architecture-memory-and-guardrails)
- **[Appendix — Reference map and standing rules](#appendix--reference-map-and-standing-rules)** *(optional reference)*
  - [Full stage diagram and stage table](#full-stage-diagram-and-stage-table)
  - [The fifteen standing rules](#the-fifteen-standing-rules)

---

# Part 1 — What ADLC is and why it works

## Where ADLC sits, and what harnesses leave unsolved

People use AI to build software in very different ways, and it helps to separate them up front:

- **Vibe coding** — prompting an AI in chat to generate a prototype quickly, without durable specifications, independent review, or safety boundaries.
  Great for throwaway experiments; fragile on a real product with live data, billing, and permissions.
- **AI-assisted development** — a software engineer hands a task to the AI, then reviews and corrects the code it produces.
  The AI may be autocomplete, a chat, or an agent that works on its own for hours; what defines this mode is that an engineer still reads and fixes every change.
  Delivery still scales with hands-on engineering time.
- **Development with AI agents** — autonomous coding harnesses such as Claude Code, Codex, and Antigravity execute whole tasks end to end, already equipped with repository rules, hooks, subagents, built-in memory, and isolated git worktrees.
  The human judges the result instead of reading every line.

**ADLC is not vibe coding, and it does not replace modern coding harnesses — it is the operating model that sits above them.**
Even with strong modern harnesses, running autonomous agents across a real product still leaves four systemic gaps:

1. **Human attention still becomes the bottleneck.**
   A harness can execute a task, but it does not decide what needs the Product Owner and what the agent should settle itself.
   Without clear boundaries, you either babysit routine questions and parallel branches or risk silent changes to customer behavior, pricing, or security.
2. **Same-harness review leaves blind spots.**
   Built-in reviewer subagents help, but they share the author's model family and assumptions, and agents can write tests that confirm their own mistakes.
   Without independent cross-provider review and a clean handoff to acceptance, verifying the work falls back on a human.
3. **Harness memory is siloed, and prompt rules can slip.**
   Built-in memory stays tied to one tool and one machine, while long sessions gradually lose track of Markdown rules.
   Multi-feature products need shared Git-backed memory and deterministic tooling, so that any harness follows the same state and decisions.
4. **Right-sizing the process is still manual.**
   Adding guardrails usually means either micromanaging each task or forcing every change through one heavy checklist.
   A two-line fix needs far less review than a billing or auth change, so the process should scale automatically instead of making you tune it by hand.

## The core idea: one Product Owner and a disciplined team of AI agents

ADLC closes those gaps by layering a clear **separation of duties**, **deterministic state transitions**, and **shared memory** on top of modern coding harnesses, so that human attention goes only to the decisions that matter.
Only the Product Owner is a human; every other role below is an AI agent.

- **Product Owner (human) — decides outcomes, not busywork.**
  ADLC is designed to be driven by product owners, product managers, and founders, not only (or even primarily) by software engineers.
  Some engineering literacy helps when weighing technical trade-offs, but how technical the Product Owner is stays flexible by design, because AI agents handle architecture, coding, testing, and tooling.
  As Product Owner, you do not babysit edits or approve every step of a pipeline, and no agent asks you to run a command, repair tooling, or verify a technical fact it can check itself.
  You step in only where product judgment changes the outcome: confirming what the feature should do, settling product or security forks, trying the finished result, and approving the merge.
- **Lead Author (AI agent) — continues through a feature by default.**
  Each feature runs in its own isolated copy of the repository on its own branch.
  One continuing Lead writes, invokes checked lifecycle commands, optionally delegates one coding contribution at a time, and presents required decisions in its terminal.
  Independent critics run in separate background sessions; the Lead checks and accepts their request-bound results.
- **Coordinator (AI agent) — dispatches workers when selected.**
  Explicit coordinator selection and existing saved coordinator features retain the separate driver and stage-author workflow.
- **Authors (AI agents) — build and converse.**
  Each deliverable — the specification, the implementation plan, and the code — has one author agent.
  The author of the current deliverable talks to you, answers review findings, and edits the work.
  The coordinator asks only when it is holding for you, and the close worker asks the merge question.
- **Independent critics (AI agents) — check and report.**
  Every review runs in a fresh session.
  Lead mode prefers a different provider and keeps the review when only an overlapping provider qualifies or the harness omits the answering model.
  Coordinator mode requires another provider.
  A critic assumes nothing, verifies claims against the real code, checks security and simplicity, writes a structured verdict, and exits without touching the code.
  Errors are caught before they ever reach you.

## What it feels like in practice

**You never pick a pipeline, model, or review mode up front.**
You state the idea in plain words or point at an issue in your tracker.
ADLC's built-in AI classifier inspects both the request and the real code, then matches human involvement and review depth to the task.
You can override any mode in plain words whenever you want.

The visible result is the number of **human checkpoints**: points where ADLC pauses the feature and waits for your decision.
Everywhere else, the agents keep working without you.

| Your request | Human checkpoints | What happens |
| --- | --- | --- |
| Bookkeeping whose risk is not high, or any change you ask to run with no stops | 0 | ADLC goes from the request through review, verification, and merge with no human checkpoint, as long as reviews are clean, checks pass, and no product or security decision stays open. |
| A clear issue that already describes the exact expected behavior and checks | 1 | ADLC skips the upfront direction check and the manual trial, and calls you once, before merging. |
| An open-ended product idea | 3 | You confirm direction up front, try the finished result, and approve the merge. |

### Walkthrough of a full three-checkpoint feature

Take the fullest path — say, *"Let customers pause a scheduled monitor without losing its history"*.
Of its five steps, only three need you:

1. **You write the request in plain words** (or point at an issue).
   ADLC opens an isolated workspace and one continuing Lead on its own branch.
2. **Direction check (human checkpoint 1).**
   Before writing code or a full plan, the specification agent shows you the concrete customer experience, confirms what stays out of scope, and asks any product questions one at a time — before spending tokens on building the wrong thing.
3. **Autonomous design, build, and cross-provider review.**
   Behind the scenes, the coordinator routes the feature through planning, independent review on another AI provider, phased implementation, automated verification, code review, and an author fix pass, recovering stuck or rate-limited workers on its own.
4. **Acceptance trial (human checkpoint 2).**
   A lightweight acceptance agent verifies the objective checklist itself and presents only the observed result, plus any checks it could not run, for your verdict.
   If a defect is fixed, you re-check only what changed.
5. **Clean close and merge (human checkpoint 3).**
   ADLC reconciles documentation, writes a short retrospective with measured costs and follow-up tickets, and asks whether to merge.
   You choose `Merge` or `Do not merge yet`.
   When a full regression run is due, the third option is `Merge, then start the full run`, and an explanation is free text rather than a button.
   ADLC then runs the final merge check against the remote default branch and delivers if it passes.
   A failed check merges nothing.

## What ADLC delivers for a team and a business

- **Horizontal scaling for one Product Owner.**
  ADLC isolates every feature in its own workspace and notifies you only when a decision needs a human.
  One Product Owner can therefore steer an entire swarm of features across multiple machines from a single interface, without acting as a hands-on coder, QA tester, or code reviewer.
  On runs with zero to two checkpoints, the ceiling is no longer human attention but compute capacity and choosing tasks that do not overwrite the same code at the same time.
- **Built-in quality, simplicity, and security.**
  Every review checks whether added complexity is justified.
  High-risk changes (authentication, permissions, payments, sensitive data) get a code-level security review.
  When the route includes a plan, they also get a threat model and an authorization matrix.
- **Visual UI design built into the loop.**
  Visual design is notoriously hard for AI agents to get right on their own.
  When the request names a design reference or repository rules require mockups, ADLC preserves that reference or builds the required live prototype before data connection.
  A cross-provider design critic measures it in a browser against the repository's design rubric, and you review the candidate before data connection.
- **KPIs designed to reduce human load, plus transparent economics.**
  ADLC treats the Product Owner's attention as a measurable KPI, not an afterthought.
  Every feature tracks how many times it interrupted you (**stops**), how long work waited on a human answer (**human wait**), how often you overrode an agent's default (**override rate**), and how many review findings were rejected.
  Alongside those, it records wall-clock time, active agent time, review rounds, and measured token and API spending.
  The numbers let you keep optimizing the process — lowering human dependency, cutting unnecessary interruptions — and see where time and budget go instead of guessing.
- **End-to-end Linear integration.**
  ADLC reads issues and comments directly from Linear, or creates and classifies a new issue when you start from a plain-language idea.
  It checks open blockers, fills in missing labels, and moves work to the team's started state (In Progress on a default Linear workflow).
  As agents work, ADLC posts a concise comment after every completed stage and fix pass, processes new human comments left mid-flight, and files deferred work — bugs, improvements, chores, and follow-up studies — as properly labeled child issues, after checking the backlog for duplicates.
  When the feature merges, ADLC posts the retrospective, a **KPI table**, and the **execution timetable** onto the Linear issue and moves it to the team's completed state (Done on a default Linear workflow), so teammates working only in Linear get full visibility without touching Git.
- **Zero lock-in to one model or harness.**
  ADLC's shared memory — state, decisions, plans, and reviews — lives as plain files in Git rather than inside one harness's private memory or chat history, so any supported coding harness or model can pick up a feature mid-flight.

## Outside a single feature: roadmaps and open-ended research

ADLC focuses on delivering **one concrete feature at a time**, cleanly and reliably.
Two kinds of work purposefully run outside the single-feature lifecycle:

- **Multi-feature planning and roadmaps.**
  Higher-level planning belongs to a **dedicated planning agent** running outside any single feature, in direct conversation with the Product Owner.
  ADLC stores every past feature's records, decisions, and measured statistics in Git and exposes a uniform CLI and orchestration layer.
  A planning agent with full knowledge of ADLC and that delivery history can therefore:
  - **Break down large initiatives** into a sequence of issues and phases, mapping dependencies and the critical path.
  - **Estimate timelines, token cost, complexity, and product risk** — calibrated against your real ADLC history rather than pre-AI human sprints.
  - **Present the plan visually** as charts, diagrams, schedules, and tables on demand.
  - **Track progress and trigger the next wave** — monitoring in-flight features, updating the Product Owner when needed, and launching (or asking to launch) dependent features as soon as their predecessors finish.
- **Open-ended research (`Kind: Research`).**
  Work is research when nobody can yet state its expected outcome and how to check that outcome.
  Opening a feature specification for unknown findings only guesses the result, and no critic can verify merged product code against an unstated outcome.
  Research therefore runs outside the lifecycle — opening no feature and merging no product code — with one strong agent and the Product Owner from `templates/research-task.md`.
  Trial code edits stay in disposable worktrees, paid or quota-limited model series begin with a stated budget and one pilot run (stopping at the first limit error), and the study ends on its issue with retained evidence plus either a new concrete issue (stating the expected result and check) or "do nothing".

---

# Part 2 — Under the hood

Part 2 uses the stage and rule names of the executable skill; the [Appendix](#appendix--reference-map-and-standing-rules) holds the full stage tables and the fifteen standing rules.

## Automatic routing: AI sizes the process, not the human

A rigid pipeline wastes time and human attention on small fixes, while an ad-hoc chat misses critical checks on complex changes.

**In ADLC, the Product Owner fills out no intake checklist and picks no workflow up front.**
AI agents and built-in classifiers (including a dedicated tool-free classification model) inspect the request and the live codebase and set all three dimensions below on their own.
If code inspection uncovers ambiguity, they add human checkpoints automatically, and the Product Owner can override any choice in plain words at any time.

### 1. Review route

The **AI specification agent** reads the codebase and answers two yes/no questions to determine which reviews run:

1. *Does this change a rule of the product (what a user gets, pays, sees, or is allowed to do)?*
2. *Does it contain a design decision (a schema migration, a public API/contract change, multi-phase work, or a new standing rule for agents)?*

| Product rule changes? | Design decision? | Route below high risk | Route at high risk |
| --- | --- | --- | --- |
| No | No | `direct` | `direct` |
| No | Yes | `plan` | `plan-reviewed` |
| Yes | No | `direct` | `spec-reviewed` |
| Yes | Yes | `plan` | `all-reviews` |

`direct` runs implementation, code review, and close.
`plan` adds a plan, without an intermediate review.
`plan-reviewed` also reviews that plan; `spec-reviewed` adds specification review to `direct`; `all-reviews` includes both intermediate reviews.
High risk adds the applicable security critics independently.
Explicit choices remain effective; the legacy `secured` alias requires high risk, while `all-reviews` is valid at every risk.
Select stages at startup with `./adlc orca start <slug> --route <entry>`; `--critic` selects reviewer harnesses instead.

A design proposal, architecture decision record, or non-code analysis whose deliverable and verification check are already defined uses the `doc-only` route (`specification` → `spec-review` → `close`); open-ended research whose outcome cannot yet be stated runs outside the feature lifecycle.
If implementation later uncovers an unexpected design decision, the worker records it and follows the plan and reviews required by the effective route.

### 2. Human-in-the-loop (HITL) stops

Independently of the review route, ADLC's built-in **AI classifier** reads the request, and re-checks the finished spec, to set how much human-in-the-loop oversight the feature needs.
ADLC calls a human checkpoint a **stop**, and the setting a **stop level**.
The zero, one, and three checkpoints of Part 1 are the first three levels below.

| Stop level | When it applies | Where the Product Owner steps in |
| --- | --- | --- |
| `no-stops` | Automatic below high risk for bookkeeping, and for exact requests when `workflow.unattended_merge` is enabled (below high risk on the default branch, and at any risk on unprotected non-default branches); selectable explicitly | Nowhere, except merge approval on protected branches |
| `start-only` | Automatic for open-ended requests when `workflow.unattended_merge` is enabled (below high risk on the default branch, and at any risk on unprotected non-default branches); selectable explicitly | Direction agreement and confirmation at the start; no acceptance trial or final merge answer on unprotected branches |
| `end-only` | Automatic for exact requests when `workflow.unattended_merge` is off, or at high risk targeting the default branch or a protected branch | The final merge approval |
| `start-and-end` | Automatic for open-ended requests when `workflow.unattended_merge` is off, or at high risk targeting the default branch or a protected branch | Direction check at the start; acceptance trial and merge approval at the end |
| `every-stop` | Manual high-oversight mode | Adds explicit spec and plan approvals, structural engineering questions, and the finding decisions reserved for the Product Owner |

Even under `end-only` or `no-stops`, decisions that belong to the Product Owner stay protected: product and security forks, scope expansions or wrong-requirement findings (`Scope revision`), explicit pause points, visual UI prototype approvals, and close-out feedback that requires human judgment.

### 3. Security risk

The **AI specification agent** classifies risk (`low`, `medium`, `high`) from whether the feature changes a security control or boundary (authentication, permissions, billing, secrets, or untrusted input) — never from which files or folders it touches.
High risk automatically adds `plan-security-review` (when planning runs) and `code-security-review` (when implementation runs); no route removes them, and only a recorded Product Owner risk acceptance can skip one.
Every security finding follows a deterministic attacker-and-impact matrix where only `act` findings block security approval.

## The feature lifecycle: Spec, Plan, Code

Rather than treating software delivery as a long linear checklist, ADLC organizes work around **three objects** — **Spec**, **Plan**, and **Code** — and activates only the objects a given feature's route requires:

```text
Spec (AI author ↔ AI critic)  →  Plan (AI author ↔ AI critic)  →  Code (AI author ↔ AI critic)  →  Accept (Product Owner)  →  Close (AI)
```

Four rules keep interactions clean across all three objects:

- **Authors converse; critics report.**
  A critic inspects the change in a separate session and writes a report without editing product files.
  Only the object's author talks to the Product Owner, and it applies fixes in a single `resolve` pass after all critics finish.
- **The Product Owner approves objects, not individual stages.**
  Whenever a feature's stop level includes an approval, it happens once at the end of an object — never after every internal step.
- **The Product Owner can steer at any moment.**
  A correction from the Product Owner is always in scope and recorded immediately rather than deferred.
- **Every deliverable traces to the one before it.**
  Request → specification → plan → code → permanent delivery record, with automated checks, critic verdicts, and human approvals kept separate.

## Architecture, memory, and guardrails

Three technical layers do this work: the runtime keeps autonomous agents coordinated, memory keeps them informed across sessions, and guardrails keep them bounded on a production codebase.

### 1. Runtime, orchestration, and harnesses

- **Multi-machine orchestration.**
  Orchestration runs on **Orca**, an Agent Development Environment.
  Orca manages isolated git worktrees, agent sessions (viewable as clean chats or raw terminals), native attention notifications, issue-tracker integration, and worker dispatch.
  It runs feature workspaces across multiple machines, and the Product Owner operates the entire swarm of in-flight features from a single interface.
  ADLC therefore scales horizontally past one laptop's compute limits.
- **One continuing Lead per new feature.**
  On compatible 0.2 runners, startup defaults to Lead mode after the matched delivery and recovery pilot.
  It assesses request need once, then jointly recommends a Lead, optional delegate, and separately launched critic using active work, complete quota readings, repository preferences, and existing policy order.
  Unknown quota stays unknown; the startup recommendation reserves no future child capacity and changes no spending limit.
  The saved Lead remains the author through stage changes, while actual children recheck launch eligibility and contributing providers.
  A failed attempt preserves its concrete objections for a replacement critic.
  A later product edit needs a review of the new tree, even if the original report approved the earlier version.
  Repository `workflow.execution_mode` or explicit `--execution-mode coordinator` can select the separate coordinator workflow; existing saved modes are never converted by a default change.
  In coordinator mode, the coordinator dispatches stage workers under its existing configured policy.
  It reuses author sessions to preserve context across `resolve` and approval presentations when that session can be resumed, runs consecutive implementation phases in one session until the **context window** fills, and monitors workers through fast **hooks** that report activity, turn endings, and checked questions without carrying worker prose.
  New features fetch the remote default branch at `./adlc orca start`, final delivery synchronizes any newer release brought in by `./adlc merge`, and idle open stages can synchronize without a reset.
  A stuck stage gets up to three attempts (the first, a restart, and a restart on a stronger model), failed attempts can commit diagnostic evidence (`--verdict failed`) while keeping phases pending, and post-acceptance defects run through dedicated repair workers (`--repair`) rather than unowned coordinator edits.
- **A deterministic CLI and agent-driven setup.**
  One repository CLI owns everything that has a single deterministic answer: agent-led repository initialization and diagnostics (`./adlc init`, `./adlc doctor` without installing unapproved command-allow rules), next-stage derivation, state validation, record writes, timeline rendering, test selection (with static-reader fallback whenever AI prediction is unavailable or returns unknown paths), and merge-candidate assembly.
  Agents keep the judgment.
  ADLC treats worker output, issue comments, and any other external text as untrusted data, which protects it from prompt injection.
- **Harnesses, models, and cross-provider review.**
  ADLC treats an agent as **Model + Harness**.
  A policy table assigns a harness and a model to each stage role: `specification`, `spec_review`, `plan`, `plan_review`, `review`, `build`, and `light` (routine work).
  It rotates authors and critics automatically, preferring the harness with the most quota left below the 98% cutoff, resolves effective model and effort from each harness's current session evidence (session databases, transcripts, and `CLAUDE_EFFORT`) before falling back to driver launch values or the open run's retained launch identity (which records requested identity rather than served-model proof), and excludes every potentially overlapping provider whenever an author's exact model is unattributed.
  For `specification`, ADLC first rates how demanding the request is, from `bounded` to `exceptional`, and the table names a candidate for each level.

  In our production setup, ADLC runs across four harnesses:
  - **Codex** (OpenAI: GPT-6.1 Sol, GPT-6.3 Astra) participates in automatic author and critic rotation across build, specification, planning, and review, and is the second coordinator candidate.
  - **Claude Code** (Anthropic: Claude Sonnet 5.5, Opus 5.5, Fable 5.2) participates in automatic author and critic rotation across specification, planning, build, review, and light stages, and is the first coordinator candidate.
  - **Antigravity** (`agy`) participates in automatic author and critic rotation, supplying Google's Gemini 4 Carbon for specifications and plans (and their critics) and Gemini 4 Neon for code, code critics, and light work.
    An explicit stage-scoped choice can also run Anthropic's Claude Opus 5.5 or Sonnet 5.5 through Antigravity (Low, Medium, or High effort); unqualified Claude model choices still select Claude Code, and Claude through Antigravity counts as Anthropic for cross-provider independence.
  - **Grok** (xAI: Grok 4.7) runs headless reviews in the ordinary critic pool and is a supported coordinator.

  A *headless* critic runs as a non-interactive command, and the *ordinary pool* is the set of critics that ADLC rotates through by default.
- **Two-way Linear sync.**
  Orca holds the Linear credentials and binds each worktree to one verified issue, so agents never touch raw API tokens.
  The ADLC CLI does all the reading and writing:
  - It reads the issue description and human comments at `specification`, and reads new comments again at `close`.
    The text arrives in fenced blocks that mark it as untrusted.
  - It fills in missing `Area` and `Kind` labels.
  - It posts stage-progress comments idempotently: a repeated post never duplicates a comment.
  - It searches open issues before it creates a follow-up ticket (a bug, improvement, chore, or research task) as a child of the feature's issue.
  - On verified merge, it posts the final retrospective, the KPI table, and the execution timetable, then moves the issue to its completed state.

### 2. Memory and context

- **Git-backed shared memory.**
  An agent's **context window** is short-term working memory for one run.
  Durable **memory** lives in Git, in the feature's workspace directory: state, decisions, review reports, observations, the delivery note, the retrospective, and a generated single-page timeline.
  Full verification logs stay in local storage on the workstation that recorded them, and the workspace keeps only the sequence number of the last verification.
  Choices that outlive one feature go into an append-only decision log for the whole repository.
  A harness's private memory may hold only pointers to these records, and session transcripts are archives, not the source of truth.
  Any harness can therefore resume a feature cleanly.
  When a feature is finished, its whole workspace folder can move to a read-only archive, so the complete record of the feature stays in one place.
  A feature's name (its slug) stays unique across active and archived features, so a name always points to exactly one feature.
  Stage briefs surface bounded summaries and targeted references instead of scanning historical feature directories, keeping prompt size bounded as repository history grows.
- **Skills for progressive disclosure.**
  Stage instructions, templates, and standing rules ship in the ADLC release as **agent skills**; `./adlc sync` installs them into the repository's local skill directory.
  Every harness loads the same instructions, and loads them only when a stage needs them.
  The static system prompt stays small, which avoids context rot.

### 3. Guardrails and quality loops

- **Fifteen standing rules backed by deterministic CLI gates.**
  Prompts alone drift over long runs, so ADLC pairs fifteen named standing rules with hard checks in the repository CLI and hooks.
  The rules guide agent judgment at every stage.
  They cover decision boundaries, scope discipline, plain-language questions, simplicity, security, real evidence over claims, and a strict process budget.
  Two examples: an agent may not ask a human to run a command or verify technical state, and any new process rule must remove an old one or prove a measured time saving.
  The CLI enforces what must not depend on judgment: legal stage transitions and their prerequisites.
  An agent therefore cannot skip an obligation even if its context degrades.
  The full list is in [The fifteen standing rules](#the-fifteen-standing-rules).
- **Review convergence and scope protection.**
  Reviews are built to finish, not loop forever.
  A code critic groups all matching occurrences of one defect class across the reviewed diff into a single finding, every critic on an object reports before the author runs one `resolve` pass, and the author fixes every occurrence in the feature's changed files.
  A critic that returns after a fix does not start a fresh critique: it checks that its earlier findings were closed and examines only the repair.
  It can raise a new finding only when a required result is still unmet or the repair itself broke something.
  Minor wording tweaks and optional suggestions never block, so only real defects can stop progress.

  To prevent scope creep during review, every finding declares how it relates to the agreed scope:
  - it fits the agreed scope;
  - it asks to add something new, in which case the default is "do not add" and only the Product Owner can decide otherwise;
  - it exposes a wrong requirement, which sends the feature back to `specification`.
- **Visual UI design loop.**
  This loop applies when the request or linked issue names a design reference, or repository rules explicitly require a mockup phase, including under `no-stops`.
  With neither trigger, screen work uses ordinary routing and behavior checks without compulsory mockups or visual approval.
  The agent builds a working prototype in code, using the shared design system, for every screen state, theme, and screen size.
  A cross-provider design critic then opens the running page in a real browser (Playwright) and measures it against the repository's design rubric.
  Only a passing candidate reaches the Product Owner, who clicks and comments directly on live elements in the browser, through Orca Design Mode or interactive browser annotations.
  Product Owner verdicts calibrate the critic over time.
  The approved design becomes the contract for later code review and visual regression checks.
- **Incremental acceptance (`accept`).**
  The Product Owner gets no long manual test checklist.
  The acceptance agent runs the objective checks from the specification itself and shows two things: the **real result** produced by real code, and any **gaps** it could not verify.
  After a defect fix, the Product Owner re-checks only what changed.
- **Verification and spending budgets.**
  Verification deepens stage by stage:
  - **Implementation** runs fast static checks for each phase, then tests selected from the diff when the worker finishes its assignment.
  - **Code review** runs one focused regression check.
  - **Merge preparation** runs the full set of required tests, including tests that read changed content, with no artificial time cutoff.
    A case that fails here blocks the merge and stays owed until it passes, and any non-inert code repair committed after `close` requires fresh cross-provider `code-review` (plus `code-security-review` at high risk) before delivery can proceed.
  - **After delivery**, full-repository regression runs in batches.

  Each feature also has a configurable spending budget for metered runs: runs that spend paid provider calls.
  ADLC pauses for approval only when that budget is exhausted.

---

# Appendix — Reference map and standing rules

## Full stage diagram and stage table

The diagram below shows every stage ADLC can run when all three objects and high-risk security critics are active.
Automatic routing enables only the subset a task needs.

```mermaid
graph TB
    specification("specification · AI author")
    spec_review("spec-review · AI critic")
    planNode("plan · AI author")
    plan_review("plan-review · AI critic")
    plan_security("plan-security-review · AI security critic")
    implement("implement · AI author")
    code_review("code-review · AI critic")
    code_security("code-security-review · AI security critic")
    accept(["accept · Product Owner (human)"])
    close_stage("close · AI agent")

    subgraph Spec
    specification --> spec_review
    spec_review -.->|resolve| specification
    end

    subgraph Plan
    planNode --> plan_review
    plan_review -->|high risk| plan_security
    plan_review -.->|resolve| planNode
    plan_security -.->|resolve| planNode
    end

    subgraph Code
    implement --> code_review
    code_review -->|high risk| code_security
    code_review -.->|resolve| implement
    code_security -.->|resolve| implement
    end

    spec_review -->|next object| planNode
    plan_review -->|next object| implement
    plan_security -->|next object| implement
    code_review -->|low / medium risk| accept
    code_security --> accept
    accept -.->|defects| implement
    accept -->|accepted| close_stage

    classDef author fill:#1e293b,stroke:#64748b,stroke-width:1.5px,color:#f8fafc
    classDef review fill:#1e3a5f,stroke:#60a5fa,stroke-width:1.5px,color:#eff6ff
    classDef security fill:#4c1d24,stroke:#fb7185,stroke-width:1.5px,stroke-dasharray:5 4,color:#ffe4e6
    classDef owner fill:#7c3aed,stroke:#c4b5fd,stroke-width:2.5px,color:#ffffff
    classDef close fill:#134e4a,stroke:#2dd4bf,stroke-width:1.5px,color:#f0fdfa
    class specification,planNode,implement author
    class spec_review,plan_review,code_review review
    class plan_security,code_security security
    class accept owner
    class close_stage close
    style Spec fill:none,stroke:#64748b,stroke-width:1px
    style Plan fill:none,stroke:#64748b,stroke-width:1px
    style Code fill:none,stroke:#64748b,stroke-width:1px
    linkStyle default stroke:#64748b,stroke-width:2px
```

How to read the diagram:

- Each rectangle is an AI agent: dark slate for an author, slate blue for a general critic, dashed rose for a high-risk security critic, and teal for `close`.
- The violet pill, `accept`, is the only human stage.
  Depending on the stop level, the Product Owner also approves objects and the merge.
- A dotted arrow shows `resolve`, which returns findings to the author.

| Object | Author (AI) | General critic (AI) | Security critic (AI, high risk) | Product Owner review (human) | Product Owner approval (when configured) |
| --- | --- | --- | --- | --- | --- |
| spec | `specification` | `spec-review` | — | — | after `resolve` |
| plan | `plan` | `plan-review` | `plan-security-review` | — | after `resolve` |
| code | `implement` | `code-review` | `code-security-review` | `accept` | the accepted trial |

| Stage | Purpose | Key output |
| --- | --- | --- |
| `specification` | Check request origin, align on the literal customer outcome, bound scope, classify security risk, and answer the two routing questions | Feature spec, workspace, feature branch, risk class |
| `spec-review` | Verify the spec against the request, product rules, and user path. The brief carries the Linear request that `specification` already read; this critic does not read the tracker again. `close` reads new comments | Verdict and findings |
| `plan` | Produce feature-wide impact, simplicity proof, and dependency-ordered implementation phases | Executable phased plan |
| `plan-review` | Start by asking "What will fail" to challenge unverified premises, then verify coverage, sequencing, and simplicity | Verdict and findings |
| `plan-security-review` | High risk only: analyze trust boundaries, threats, and authorization before code is written | Threat model, authZ matrix, verdict |
| `implement` | Build phases in order (one worker continues across pending phases until an external precondition or a full context window requires a new session), verify changes, and write the delivery note | Code, tests, delivery note, commits |
| `code-review` | Review code against the spec and plan in a separate session, running static checks and one focused regression check | Verdict and findings |
| `code-security-review` | High risk only: trace every approved mitigation into real code and run negative security checks | Mitigation trace, verdict |
| `accept` | Run the spec's objective done-when checks itself, then present named result parts and gap parts for the Product Owner's verdict | Part-by-part verdicts, defect findings if any |
| `resolve` | Author's return after an object's critics: apply delegated decisions, ask each reserved or bound decision separately, execute fixes, or re-specify on a confirmed wrong requirement | Updated object, recorded finding decisions |
| `close` | Verify every required phase shipped or was cancelled by decision, reconcile docs, write the retrospective and follow-ups, write the security posture summary (medium+ risk), and prepare the merge | Closed record, verified merge candidate |

## The fifteen standing rules

Every stage obeys fifteen rules that the executable skill enforces.
Cite a rule by its name, not its number, so that a renumbered list never sends a citation to the wrong rule.

1. `approval-stops` — stop only where the feature's workflow, confirmation, plan-declared stop, or manual model handover requires the Product Owner; continue everywhere else.
2. `question-policy` — every decision has a class (`product`, `security`, `engineering-structural`, `engineering-local`) that determines whether the Product Owner answers or the agent decides and reports; blocked workers ask the Product Owner directly rather than failing silently.
3. `operator-decides` — the Product Owner decides and agents establish facts; no agent asks a person to run a command, repair tooling, or verify technical state, and only a closed list of human decisions reaches the Product Owner.
4. `scope-discipline` — change only what the stage asks, record any necessary deviation with its reason, check what exists before creating anything new, and inspect repository product source whenever assigned work needs it while leaving the pinned `.adlc/local/` runner and hooks outside worker repair.
5. `branching` — one branch per feature from the integration head; implementation and code-changing resolves never run on the integration branch.
6. `verify-dont-trust` — only authoritative specifications and the real code are proof (notes, plans, state files, memory, and transcripts are claims); a failing test counts as pre-existing only with reusable base proof.
7. `verification-evidence` — automated evidence always matches the tested code state, and every skipped check is reported with its reason.
8. `record-routing` — every project fact has exactly one tracked home in Git-backed memory; harness-private memory holds pointers only.
9. `process-notes` — whoever encounters a process friction records it in one line when it happens (never pasting raw logs, issue text, or secrets, and excluding the agent's own typos or bad paths).
10. `continuous-documentation` — authoritative documents stay true at every stage exit; planned specification changes are declared up front rather than discovered as defects.
11. `simplicity-criteria` — one shared definition of justified complexity applies whenever plans or code are written or reviewed; an unresolved simplicity finding blocks approval.
12. `security-classification` — risk class is set at `specification` from the security controls and boundaries the feature actually changes (such as authentication, permissions, billing, or secrets), not just which files or folders it touches; security findings follow one deterministic severity standard where only `act` blocks approval.
13. `plain-language` — every question to the Product Owner opens with one clear question in ordinary words, states only facts that change the answer (including anything unchecked or failed), and omits internal codes, run numbers, and commit hashes.
14. `process-budget` — any change that adds a rule, stop, stage, or record obligation must remove one or prove the time it saves on measured runs.
15. `model-and-provider-policy` — match harness, model, and effort to each stage's role and feature complexity, prefer a different provider for Lead reviews, never ask the Product Owner to identify a harness or model, and record effective identity and deviations.

Route inputs accept `--route` (`--reviews` alias); critic inputs accept `--critic` (`--review` alias).
Legacy route names remain readable: `document` → `doc-only`, `phased` → `plan`, `planned` → `plan-reviewed`, and `reviewed` or high-risk `secured` → `all-reviews`.
Stops own finding-decision thresholds; existing `secured` finding decisions remain effective.

Optional repository workflow defaults reduce repeated feature flags.
An explicit feature choice overrides a repository default; otherwise the built-in calculation applies.
With unattended merge enabled, a request below high risk that needs direction agreement uses `start-only`: initial agreement remains, then required reviews and checks run before delivery without a final merge answer.
High risk keeps merge approval unless the operator makes an explicit feature override.
The brief names the source of each choice.
See the [configuration guide](ADLC%20-%20configuration.md#workflow).
