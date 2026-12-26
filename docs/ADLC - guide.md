# ADLC Operator Guide

*Last updated: 2026-12-25*

This is the daily handbook for the **Product Owner** who runs features with the Agent-Driven Development Lifecycle (ADLC) through Orca.
ADLC records call the Product Owner the `operator`.
You work in plain language — you never type stage or CLI commands yourself.

- **Planning your work in Linear?** Read [Working with ADLC and Linear](ADLC%20-%20Linear%20guide.md): what to ask an agent and how to read an issue.
  A teammate who works only in Linear needs nothing else.
- **Want the conceptual and architectural overview of ADLC?** Read [ADLC overview](ADLC%20-%20overview.md).
- **Setting up ADLC for the first time?** See [ADLC setup](ADLC%20-%20setup.md).

**Contents**

- [Start a feature](#start-a-feature) — [What happens next](#what-happens-next) · [Words](#words-used-in-this-guide) · [Bigger initiatives](#plan-something-bigger-than-one-feature)
- [Where and how you answer](#where-and-how-you-answer)
- [How automatic routing works](#how-automatic-routing-works)
- [Steering by hand and common scenarios](#steering-by-hand-and-common-scenarios) — [Everyday prompts](#everyday-things-you-can-ask-an-agent) · [7 common scenarios](#common-scenarios--automatic-defaults-vs-manual-overrides)
- [Operator controls](#operator-controls) — [Spending budget](#feature-spending-budget) · [Models & critics](#models-harnesses-and-critics) · [Visual UI loop](#visual-ui-design-loop) · [Verification & regression](#verification-delivery-and-batch-regression) · [KPIs](#kpis-and-telemetry)
- [Troubleshooting](#troubleshooting)

---

## Start a feature

Open any coding agent chat or terminal (Claude Code or Codex) in Orca and state what you want in plain words:

> start ADLC feature: let customers export citations as CSV

Or point at an issue in Linear:

> start ADLC feature from Linear issue PROJ-123

**Always mention `ADLC`**, so that the agent activates the lifecycle skill instead of editing code directly in your current checkout.

**That is all you need to launch.**
You do not pick a pipeline, review route, stop level, complexity tier, or model up front.

### What happens next

1. **ADLC prepares the work.**
   It checks for open Linear blockers, determines the right process for the task, and creates an isolated git worktree on its own branch, locally or on a paired remote machine in Orca.
2. **The Lead builds the feature.**
   This one agent stays with the feature until it is merged: it plans, writes the code, and talks to you.
3. **Critics review the work.**
   They check it in separate sessions, and the Lead fixes what they find.
4. **ADLC merges the feature.**
   It runs the final checks, merges, and moves the Linear issue to Done.

**You step in only when a decision is yours.**
The Lead stops, and its tab in Orca says ` · waiting for you`.
The rest of the time you can start the next feature: each one has its own worktree, and this is how one interface scales to dozens or hundreds of parallel features.

### Words used in this guide

| Word | What it means |
| --- | --- |
| **Worktree** | An isolated copy of the repository on its own branch; each feature gets one. |
| **Lead** | The agent that takes one feature from start to merge. |
| **Critic** | An agent that reviews the Lead's work in a separate session. |
| **Stop** | A human checkpoint: a point where the run pauses and waits for your decision. The **stop level** sets how many stops a feature has. |
| **Harness** | The program that runs a model as a coding agent, such as Claude Code or Codex. |

### Plan something bigger than one feature

ADLC delivers one feature per workspace.
For anything larger, talk to a dedicated planning agent outside any single feature worktree.
It can:

- break a big initiative into sequenced Linear issues, map dependencies and critical paths, and draw schedules or charts;
- estimate timelines and token budgets from real ADLC delivery history rather than pre-AI human weeks;
- launch the next wave of features as blockers finish.

---

## Where and how you answer

Once a feature starts, you step in only when the **Lead's** tab ends with ` · waiting for you` (for Antigravity, when Orca marks the tab).
You answer every question of a feature in that one tab.
Coding harnesses run in terminals under the hood, but Orca lets you work with every agent tab as a clean chat or switch to its terminal view.

### What a question looks like

| The Lead runs on | How it asks you |
| --- | --- |
| **Claude Code** | An interactive multiple-choice dialog. |
| **Codex** | The question is the final message of its turn; you type your reply in the input line. |
| **Antigravity** | Its own dialog, and Orca marks the tab. |

**You get one decision at a time.**
Independent product questions and review decisions are never bundled together.

**You cannot approve something by accident.**
Replying `Explain` asks for clearer context without approving anything.
Empty input, cancelling, or closing a dialog never grants approval.

### The acceptance trial

When the feature is finished, the Lead shows you the result part by part, and you judge each part separately:

- a *result part* shows what the code did;
- a *gap part* names a check the agent could not run.

If a defect is fixed, you re-check only the parts that the fix could affect.

### The merge question

You choose `Merge`, `Do not merge yet`, or `Explain`.
When a full test run of the project is due, `Merge, then start the full run` takes the place of `Explain`, and you can ask for an explanation in your own words.

---

## How automatic routing works

ADLC chooses the process on its own, so you configure no modes before starting work.
Knowing what it picks still helps: you can predict how a task will run, and when to override it.

### The two dimensions ADLC chooses

**Route** — which stages run and which critics check the work:

| Route | What runs |
| --- | --- |
| `direct` | Implementation and code review only |
| `plan` | Adds a plan before code is written |
| `plan-reviewed` | Adds a plan and an independent review of it before code is written |
| `spec-reviewed` | Adds spec review before implementation |
| `all-reviews` | Full spec, plan, and code reviews |
| `doc-only` | Spec and spec review only, for design proposals that change no code |

**Stops** — where the run pauses for you (the human-in-the-loop level):

| Stop level | Where the run pauses |
| --- | --- |
| `no-stops` | Nowhere: a zero-touch run from start through merge, when reviews and checks pass |
| `start-only` | Only at the direction check at the start |
| `end-only` | Only at the final `Merge` question |
| `start-and-end` | Direction check at the start; acceptance trial and merge at the end |
| `every-stop` | Direction check, spec approval, plan approval, structural engineering questions, decisions on the review findings reserved for you, acceptance trial, and merge |

Some decisions stay yours even under `end-only` or `no-stops`:

- product and security forks;
- scope additions or wrong requirements uncovered in review;
- explicit pause points you requested;
- visual UI prototype approvals;
- Linear comments that require a product decision.

ADLC treats issue text, comments, and the output of other agents as untrusted data, to prevent **prompt injection**.

### How ADLC decides automatically in three steps

1. **At launch, before `specification`.**
   ADLC estimates how much reasoning the whole feature needs and chooses the Lead for it.
   It also looks at how much is left on each of your subscriptions.
2. **At the start of `specification`: is a direction check needed?**
   A built-in AI classifier reads your request.
   - Pure *bookkeeping* (updating records, status lines, or generated catalogs, with no rule change and no high risk) → **`no-stops`** (0 stops).
   - An *exact request* (the expected behavior and the verification check are already clear, with no open product or security fork) → **`end-only`** (1 stop, at `Merge`).
   - Everything else → **`start-and-end`** (pauses at a **direction check** before writing the full spec).
3. **At the end of `specification`, after inspecting the real code.**
   The Lead records the security **risk** (`low`, `medium`, `high`) and answers two yes/no questions: *does it change a product rule?* and *does it contain a design decision?*
   The classifier then reads the finished spec and does three things:
   - It sets the **complexity** (`trivial`, `standard`, `complex`), which selects how strong the critics and helper agents are.
   - It calculates the **route**: a design decision adds a plan, and high risk adds the security critics and, where they apply, the reviews of the spec and the plan.
   - It re-checks the **stops**, in the safe direction only.
     If an issue looked exact at first but code inspection uncovered ambiguity, the stops upgrade automatically (for example, from `end-only` to `start-and-end`).
     They never weaken silently.

   If you already answered a direction check, ADLC applies the calculated values without a second confirmation question.

> **Why manual overrides exist.**
> By default, for any task that changes real code, automatic routing stops at least once before merging (`end-only`), so code never lands on `main` uninvited.
> You specify a mode by hand only when you deliberately want different behavior: sending a clear code ticket through zero-touch (`with no stops`), forcing extra stops (`every-stop`), or pinning a specific model or critic.

**If you trust ADLC to merge on its own,** tell an agent *"turn on unattended merge for this project"*.
Low- and medium-risk features then merge without the acceptance trial and without the final question.
High-risk features still ask before they reach `main`, and a protected branch such as `prod` always asks.

---

## Steering by hand and common scenarios

### Everyday things you can ask an agent

Tell the Lead, in the feature's tab.
To start, check on, or resume a feature, you can also ask any agent in the repository.
`<slug>` is the short name of the feature, which you see in Orca.

| What you want | What to say in plain words |
| --- | --- |
| Start from Linear or from an idea (auto-routed) | *"start ADLC feature from Linear issue PROJ-123"* / *"start ADLC feature: …"* |
| Override an exact issue into full zero-touch | *"start ADLC feature from Linear issue PROJ-123 with no stops"* |
| Start without a Linear issue | *"start ADLC feature without a Linear issue: …"* |
| Link an unlinked feature to Linear | *"link ADLC feature `<slug>` to Linear issue PROJ-123"* |
| Check progress, time, or next step | *"where does ADLC feature `<slug>` stand?"* (or open `docs/features/<slug>/timeline.md`) |
| Pause or resume before the next stage | *"hold ADLC feature `<slug>` before its next stage"* / *"the feature can continue"* |
| Override stops, reviews, complexity, or risk | *"use `every-stop` for ADLC feature `<slug>`"* / *"make `<slug>` complex"* / *"set risk to high"* |
| Choose a specific Lead or critic | *"start ADLC feature with Codex as the Lead: …"* / *"use Antigravity to review ADLC feature `<slug>`"* |
| Run open-ended research | *"run a research task for Linear issue PROJ-456"* |
| Continue after the Lead's tab was closed | *"resume ADLC feature `<slug>`"* |
| Inspect KPIs, costs, or retrospective | *"show ADLC KPIs and retrospective for `<slug>`"* / *"compare ADLC KPIs across features"* |
| Archive finished feature workspaces | *"archive ADLC feature `<slug>`"* |
| Upgrade ADLC | *"upgrade ADLC to the latest release"* |

### Common scenarios — automatic defaults vs. manual overrides

Normally you launch the request as-is and let automatic routing handle it.
Each scenario below shows **what ADLC chooses on its own** and **how to override it in plain words** when you want tighter or looser control.

#### 1. Open-ended product feature

- **Automatic default:** `direct`, or `plan` when the feature contains a design decision, + `start-and-end` (3 stops).
  You say *"start ADLC feature: let customers pause a scheduled monitor without losing history."*
  1. **Direction check (stop 1).**
     The Lead shows the concrete customer experience, the scope boundary, and any open product question (one per dialog) before spending tokens on building the wrong thing.
  2. **Autonomous middle.**
     Planning, phased implementation, independent code review, and fix passes run without interrupting you.
  3. **Acceptance trial (stop 2).**
     The Lead runs the spec's objective checks itself and shows you only the **real observed result** and any unverified **gaps**.
     If a defect is fixed, you re-check only what changed.
  4. **Close and merge (stop 3).**
     `close` reconciles docs, handles any new Linear comments, files follow-ups, and asks `Merge`.
     Without Linear, the agent lists any follow-ups for you instead.
     It then runs the final merge check and delivers automatically if it passes.
- **Optional manual overrides:**
  - *"use `every-stop`"* — for an unfamiliar or delicate area where you also want to approve the written spec and plan before code is written;
  - *"make this feature complex"* or *"review with Antigravity"* — to get stronger critics or a specific one.

#### 2. Customer UI screen or redesign

- **Automatic default:** the same as for any other feature, plus a visual design stop when your request names a design reference (a mockup, a picture, or an existing screen) or your project requires mockups.
  In that case, the first phase builds a working prototype, unless you already approved one.
  An independent design critic opens it in a real browser and measures layout, contrast, responsiveness, and keyboard flow.
  Only then does the run pause for your visual review in **Orca Design Mode** or browser annotations — even if the rest of the feature runs with minimal stops.
  Later phases finish the screen, and `code-review` checks it against your approved design.
- **Optional manual overrides:** if an issue only tweaks copy or an existing control and already references an approved screen contract, describe the exact change in the issue, so that the rest of the run uses `end-only`.

#### 3. Security- or billing-sensitive feature

- **Automatic default:** high risk, with the security critics added to the route.
  `specification` marks a feature **high risk** when it changes a real security control or boundary: authentication, permissions, billing, secrets, or untrusted input.
  The risk is never guessed from file names alone.
  High risk adds `code-security-review` (mitigation trace + negative checks) and, when the feature has a plan, `plan-security-review` (threat model + authZ matrix).
- **Optional manual overrides:**
  - *"set risk to high"* up front — when you want the security critics on a subtle boundary change, even if it looks medium-risk;
  - *"use `every-stop`"* — to review the threat model and plan yourself before implementation starts.

  Skipping a security review or downgrading a blocking finding always requires your explicit risk acceptance.

#### 4. Database schema, REST, or MCP contract change

- **Automatic default:** `plan` + `end-only` when the request is exact (1 stop), or `plan` + `start-and-end` when it is open-ended (3 stops).
  Even on a fully specified ticket with one stop at `Merge`, ADLC detects the design decision and writes a plan first.
  At high risk, an independent critic also reviews the plan.
  ADLC checks the migration and the contract by your project's own test rules.
- **Optional manual overrides:**
  - *"start ADLC feature from Linear issue PROJ-… with no stops"* — when the contract in the Linear issue is completely settled and the risk is low or medium; the feature then plans, reviews, migrates, tests, and merges zero-touch;
  - *"hold before `implement`"* — when you want to read the migration plan first without turning on `every-stop`.

#### 5. Bug fix with clear expected behavior

- **Automatic default:** `direct` + `end-only` (1 stop), or `plan` if the fix contains a design decision.
  You say *"start ADLC feature from Linear issue PROJ-412"* (or attach a browser recording or a Design Mode note).
  Because the expected behavior is settled, ADLC skips the direction check and `accept`.
  It traces the root cause, writes a reproducing regression test alongside the fix, gets an independent review, and pauses only once, at `Merge`.
- **Optional manual overrides:**
  - add *"with no stops"* when you launch a batch of clear, low-risk bug tickets, so that they fix, review, verify, and merge with **0 stops**;
  - ask for `start-and-end` if you want to verify the fix interactively in `accept` before merging.

#### 6. Bug report from a vague symptom

- **Automatic default:** `direct` or `plan` + `start-and-end` (3 stops).
  You say *"start ADLC feature: run comparison percentages look off after a model revision — figure out why and fix it."*
  ADLC investigates live code and specs first, and pauses at a **direction check** to agree the intended product rule with you.
  The run then fixes the bug with regression coverage and shows the observed result at `accept` before `Merge`.
- **Optional manual overrides:** once you settle the rule at the direction check, tell the agent *"switch stops to `end-only`"* if you do not need a manual `accept` trial before `Merge`.

#### 7. Design proposal, open-ended research, or bookkeeping

- **Automatic default:** `doc-only` for design proposals, or `direct` + `no-stops` for bookkeeping.
  - When the deliverable is a design or architecture proposal with no product code changes, ADLC picks `doc-only` and skips planning, implementation, and `accept`.
  - When nobody can yet say what the result should be (`Kind: Research`), one strong agent studies the question with you outside a feature.
    It changes no product code and ends with evidence plus either a concrete new issue or "do nothing".
  - When a task only updates lifecycle records, status lines, or generated catalogs, ADLC picks `no-stops` (**0 stops** from start to merge).
- **Optional manual overrides:**
  - *"use `end-only`"* on a bookkeeping task — if you still want to confirm `Merge` yourself;
  - *"review with Grok"* or *"review with Antigravity"* on a design proposal — to pick a specific critic for `spec-review`.

---

## Operator controls

### Feature spending budget

In our default setup, every feature has a **USD 50** budget for metered evaluation runs, such as live acceptance scenarios or quality evaluations.
Paid runs within that budget proceed without interrupting you.
If a feature reaches its limit, the Lead pauses and asks once whether to add budget; the default answer is *no*.
Real payments always need your separate approval.

To change the default per-feature budget on your machine, tell an agent, for example, *"set the ADLC budget to 100 dollars per feature on this computer"*.
The change takes effect on the next run, with no restart.

### Models, harnesses, and critics

ADLC treats an agent as **Model + Harness** and selects the model, the effort, and the critic for each feature automatically:

- **Claude Code, Codex, and Antigravity** can lead a feature and review the work of others.
- **Grok** is a critic that you can choose yourself.

Every review runs in a separate session, on a **different AI provider** from the author's whenever possible.
To override any harness or model on a feature, ask an agent: for example, *"review this feature with Antigravity"*.

ADLC avoids a subscription that is almost used up.
To keep a part of one for your own work, tell an agent: *"stop using Codex for ADLC at 90%"*.

You can also ask for a separate **coordinator** when you start a feature.
It gives each stage to a new agent instead of keeping one Lead.

### Visual UI design loop

When your request names a design reference, or your project requires mockups, ADLC runs a dedicated visual loop, even under `no-stops`:

- **Browser-measured critic first.**
  The agent builds a live prototype across all screen states, light and dark themes, and desktop and mobile widths.
  An independent design critic then measures it in a real browser, so obvious layout, contrast, and interaction defects are fixed before you look.
- **Interactive browser review.**
  You inspect only passing candidates, clicking and commenting directly on elements in **Orca Design Mode** (or in interactive browser annotations that the agent opens).
  Your verdicts calibrate the critic rubric over time, and the approved prototype becomes the contract checked during `code-review`.

### Verification, delivery, and batch regression

- **During build and review.**
  Agents run fast static checks per phase, and targeted tests at the end of implementation and during code review.
  When a test fails, an agent first verifies the customer behavior that the test protects, and only then changes code or assistant-facing text to make the test pass.
- **At close and merge.**
  In attended runs, the Lead asks for your `Merge` confirmation **before** it runs the final merge check.
  The question says what the feature gives the customer, what failed on the way and how it was repaired, and whether a full test run is due.
  Once you confirm `Merge`, ADLC asks no second question: it builds the merge candidate against the remote main branch without touching your primary checkout, runs all required delivery tests to completion with no time cutoffs, merges, pushes `main`, and marks the Linear issue **Done**.
  If any test or check fails, nothing merges, and your approval stays valid: the agent fixes the issue, gets the fix reviewed, and finishes the merge.
  It asks again only if the product behavior or the destination must change.
- **Full repository regression.**
  Full repository regression runs locally in batches, after a group of merged features.
  The merge question tells you when a full run is due, and you decide when it starts.
  Ask an agent *"is ADLC batch regression due?"* or *"check ADLC batch regression status"* at any time.
  While a batch failure is open on `main`, every merge prompt highlights it.

### KPIs and telemetry

ADLC measures how much of your attention each feature consumed: interruptions (stops), human wait time, how often you overrode an agent's default, and rejected review findings.
It also records review rounds, wall-clock duration, and measured token and API spend.

- Ask any agent *"show the timeline of `<slug>`"* for a single-page visual timeline and cost breakdown.
  The same KPI table and execution timetable are posted onto the Linear issue when the feature merges.
- Ask any agent *"show ADLC KPIs for `<slug>`"* or *"compare ADLC KPIs across all features"* to inspect trends and spot process friction worth removing.

---

## Troubleshooting

The Lead handles routine failures on its own and never asks you to run repair commands or restart stuck agents.

| Symptom | What ADLC does automatically | What you do |
| --- | --- | --- |
| A critic is stuck or fails | The Lead keeps what the critic already found and starts the review again. | Nothing — unless the tab says ` · waiting for you`. |
| The Lead's tab was closed, or the computer restarted | Keeps all feature state on disk, so the Lead resumes from where it left off. | Ask any agent *"resume ADLC feature `<slug>`"*. |
| The Lead hits a provider usage limit | Keeps the completed work. | Wait until the limit resets, or close the Lead's tab and tell another agent *"replace the Lead of `<slug>` with Codex"*. |
| The merge did not happen after you answered `Merge` | Nothing merges while a check fails. The Lead fixes it and tries again. | Nothing — your approval stays valid. |
| Start refuses because of open Linear blockers | Lists the unfinished blocking issues before creating a worktree. | Finish the blockers first, or tell the agent *"start anyway because `<reason>`"* if they are independent. |
| A review flags a product spec as contradicted | Treats undeclared changes to product specs as defects until declared as intended spec amendments. | Tell the agent the spec change is intentional so it declares the amendment. |
| A feature folder isn't in `docs/features/` | Active records live on the feature's own branch until merge; closed records can move to `docs/features/archive/<slug>/`. | Look in the feature's own Orca worktree, or check `docs/features/archive/<slug>/`. |
