# ADLC Operator Guide

*Last updated: 2026-12-08*

This is the daily handbook for the **Product Owner** who runs features with the Agent-Driven Development Lifecycle (ADLC) through Orca.
ADLC records call the Product Owner the `operator`.
You work in plain language — you never type stage or CLI commands yourself.

- **Working only in Linear (without opening Orca or the repository)?** Read [Working with ADLC from Linear](ADLC%20-%20Linear%20guide.md) (2 minutes) and stop there.
- **Want the conceptual and architectural overview of ADLC?** Read [ADLC overview](ADLC%20-%20overview.md).
- **Need one-time machine or repository setup (Orca, harness hooks, Codex settings, Linear connection, or the budget file)?** See [ADLC setup](ADLC%20-%20setup.md); it also states how to upgrade ADLC.
  [ADLC configuration](ADLC%20-%20configuration.md) states the repository configuration.

The executable contract for agents is the `adlc` skill: [SKILL.md](../src/adlc/resources/SKILL.md) and its [references](../src/adlc/resources/references/).
`./adlc sync` installs it into `.adlc/local/share/adlc/` of each repository, and the tracked `.agents/skills/adlc/SKILL.md` and `.claude/skills/adlc/SKILL.md` files only point the harnesses there.
Whenever a human guide disagrees with the skill on execution, the skill wins.

**Contents**

- [Start a feature](#start-a-feature)
- [Where and how you answer](#where-and-how-you-answer)
- [How automatic routing works](#how-automatic-routing-works)
- [Steering by hand and common scenarios](#steering-by-hand-and-common-scenarios) — [Everyday prompts](#everyday-things-you-can-ask-an-agent) · [7 common scenarios](#common-scenarios--automatic-defaults-vs-manual-overrides)
- [Operator controls](#operator-controls) — [Spending budget](#feature-spending-budget) · [Models & critics](#models-harnesses-and-critics) · [Visual UI loop](#visual-ui-design-loop) · [Verification & regression](#verification-delivery-and-batch-regression) · [KPIs](#kpis-and-telemetry)
- [Troubleshooting](#troubleshooting)
- [Document map](#document-map)

---

## Start a feature

Open any coding agent chat or terminal (Claude Code or Codex) in Orca and state what you want in plain words.
**Always mention `ADLC`**, so that the agent activates the lifecycle skill instead of editing code directly in your current checkout:

- *"start ADLC feature from Linear issue PROJ-123"*
- *"start ADLC feature: let customers export citations as CSV"*

**That is all you need to launch.**
You do not pick a pipeline, review route, stop level, complexity tier, or model up front.
ADLC does four things on its own:

1. It creates an isolated git worktree on its own branch, locally or on a paired remote machine in Orca.
   This is how one interface scales to dozens or hundreds of parallel features.
2. It checks for open Linear blockers.
3. It launches a background **coordinator** agent.
4. It determines the right process for the task.

```text
Product Owner (plain-language request)
  → Coordinator (in isolated feature worktree, local or remote)
    → Built-in AI routing + Authors + Cross-provider critics
      → You step in only when a tab says " · waiting for you"
        → Verified merge to the remote default branch + the Linear completed state
```

Five words appear throughout this guide:

- **Worktree** — an isolated copy of the repository on its own branch; each feature gets one.
- **Coordinator** — the background agent that drives one feature from start to merge.
- **Worker** — an agent that the coordinator starts for one stage: an author that writes, or a critic that reviews.
- **Stop** — a human checkpoint: a point where the run pauses and waits for your decision.
  The **stop level** sets how many stops a feature has.
- **Harness** — the program that runs a model as a coding agent, such as Claude Code or Codex.

**Planning a larger initiative across many features.**
ADLC delivers one feature per workspace (`docs/features/<slug>/` by default; `paths.features_dir` in `.adlc/config.yml` changes it).
For anything larger, talk to a dedicated planning agent outside any single feature worktree.
It breaks a big initiative into sequenced Linear issues, maps dependencies and critical paths, and draws schedules or charts.
It estimates timelines and token budgets from real ADLC delivery history rather than pre-AI human weeks.
It reads past feature statistics and can launch the next wave of features as blockers finish.

---

## Where and how you answer

Once a feature starts, you step in only when a **worker** tab ends with ` · waiting for you`.
Coding harnesses run in terminals under the hood, but Orca lets you work with every agent tab as a clean chat or switch to its terminal view.
Answer in the coordinator tab only when the coordinator itself reports a hold.

- **Claude Code workers** show an interactive multiple-choice dialog.
- **Codex workers** print the checked question as the final message of their turn (recorded by the `Stop` hook, with no 120-second form timeout) and wait for your plain-text reply in the input line.
- **Antigravity workers** surface native Orca `agentWait` attention in their tab.
- **One decision at a time.**
  Independent product questions and review decisions are never bundled together.
  Approvals use plain options (`Merge`, `Do not merge yet`, `Explain`).
  When a full regression run is due, the merge question replaces `Explain` with `Merge, then start the full run`, and you ask for an explanation in the free-text field.
- **Safe defaults.**
  Replying `Explain` asks for clearer context without approving anything.
  Empty input, cancelling, or closing a dialog never grants approval.
- **During `accept`**, the acceptance trial of the finished feature, you judge each named part separately.
  A *result part* shows what the code did, and a *gap part* names a check the agent could not run.
  If a defect is fixed, you re-check only the parts whose underlying code changed.

---

## How automatic routing works

ADLC chooses the process on its own, so you configure no modes before starting work.
Knowing what it picks still helps: you can predict how a task will run, and when to override it.

### The two dimensions ADLC chooses

**Reviews** — which specialist critics check the work:

| Review route | What runs |
| --- | --- |
| `direct` | Implementation and cross-provider code review only |
| `planned` | Adds planning and cross-provider plan review before code is written |
| `spec-reviewed` | Adds spec review before implementation |
| `reviewed` | Full spec, plan, and code reviews. The name is `secured` only when both route answers are yes and the risk is high |
| `document` | Spec and spec review only, for design proposals, architecture decision records, or non-code deliverables with a known check (open-ended research runs outside the lifecycle) |

**Stops** — where the run pauses for you (the human-in-the-loop level):

| Stop level | Where the run pauses |
| --- | --- |
| `no-stops` | Nowhere: a run from start through merge with no human checkpoint, when reviews and checks pass and the default branch has no open batch regression failure |
| `end-only` | Only at the final `Merge` question |
| `start-and-end` | Direction check at the start; acceptance trial and merge at the end |
| `every-stop` | Direction check, spec approval, plan approval, structural engineering questions, decisions on the review findings reserved for you, acceptance trial, and merge |

Some decisions stay yours even under `end-only` or `no-stops`:

- product and security forks;
- scope additions or wrong requirements uncovered in review;
- explicit pause points you requested;
- visual UI prototype approvals;
- Linear comments that require a product decision.

ADLC treats issue text, comments, and worker output as untrusted data, to prevent **prompt injection**.

### How ADLC decides

1. **At launch, before `specification`.**
   ADLC selects the installed build harness (`Codex`, `Claude Code`, or `Antigravity`) that is below the 98% quota cutoff and has the most quota left.
   When it cannot rank those harnesses by quota, it selects the least used among the last ten features.
   When every build harness is at the cutoff, it still selects the least used one, and the first launch waits.
   The coordinator then assesses how deep the specification needs to be (`bounded`, `ordinary`, `substantial`, or `exceptional`) and assigns the matching model and effort to the specification author.
2. **At `specification`.**
   A classifier chain reads the request, then the finished specification.
   The chain is tried in this order: Claude Sonnet 5.5, then GPT-6.1 Sol, then **Jev**, a tool-free TypeSafe classification model.
   The [overview](ADLC%20-%20overview.md#automatic-routing-ai-sizes-the-process-not-the-human) states the rows that turn those judgments into a review route and a stop level.
   Bookkeeping whose risk is not high uses `no-stops`.
   An exact request uses `end-only`.
   Every other request uses `start-and-end`.
   The two answers in the finished specification select the review route: whether it changes a product rule, and whether it contains a design decision.
   High risk adds the security critics.
   The route name becomes `secured` only when both answers are yes.
   The same chain sets the complexity (`trivial`, `standard`, or `complex`), which selects the models and effort for the later stages.
   Automatic stops only become stronger after the specification.
   They do not drop unless you change them.
   If you already answered a direction check, ADLC applies the calculated values without a second confirmation question.

A change of code, tests, or configuration does not get `no-stops` unless you ask for it.
Bookkeeping is the automatic case with no stops: lifecycle records, status lines, or a generated catalog, with no rule change.
You name a mode when you want a different result: `with no stops` on a code change, `every-stop` for more approvals, or a specific model or critic.

---

## Steering by hand and common scenarios

### Everyday things you can ask an agent

Ask in the feature's worktree.
To check on, steer, or resume a feature, you can also ask from any agent session in the repository.

| What you want | What to say in plain words |
| --- | --- |
| Start from Linear or from an idea (auto-routed) | *"start ADLC feature from Linear issue PROJ-123"* / *"start ADLC feature: …"* |
| Override an exact issue into full zero-touch | *"start ADLC feature from Linear issue PROJ-123 with no stops"* |
| Start without a Linear issue | *"start ADLC feature without a Linear issue: …"* |
| Link an unlinked feature to Linear | *"link ADLC feature `<slug>` to Linear issue PROJ-123"* |
| Check progress, time, or next step | *"where does ADLC feature `<slug>` stand?"* (or open `docs/features/<slug>/timeline.md`) |
| Pause or resume before the next stage | *"hold ADLC feature `<slug>` before its next stage"* / *"the feature can continue"* |
| Override stops, reviews, complexity, or risk | *"use `every-stop` for ADLC feature `<slug>`"* / *"make `<slug>` complex"* / *"set risk to high"* |
| Choose a specific model, harness, critic, or coordinator | *"use Antigravity to review ADLC feature `<slug>`"* / *"build `<slug>` with Codex"* / *"use Claude Code as coordinator for `<slug>`"* |
| Run open-ended research outside the feature lifecycle | *"run a research task for Linear issue PROJ-456"* |
| Install, check, or upgrade ADLC in the repository | *"install ADLC using `<wheel URL>`"* / *"run ADLC doctor"* / *"upgrade ADLC to the latest release"* |
| Skip plan review on a low-risk feature | *"skip plan review for `<slug>`: `<your reason>`"* |
| Recover a closed or stuck coordinator | *"recover the ADLC coordinator for `<slug>`"* |
| Inspect KPIs, costs, or retrospective | *"show ADLC KPIs and retrospective for `<slug>`"* / *"compare ADLC KPIs across features"* |
| Archive finished feature workspaces | *"archive ADLC feature `<slug>`"* |

### Common scenarios — automatic defaults vs. manual overrides

Normally you launch the request as-is and let automatic routing handle it.
Each scenario below shows **what ADLC chooses on its own** and **how to override it in plain words** when you want tighter or looser control.

#### 1. Open-ended product feature

- **Automatic default:** `reviewed` + `start-and-end` (3 stops).
  You say *"start ADLC feature: let customers pause a scheduled monitor without losing history."*
  1. **Direction check (stop 1).**
     The specification agent shows the concrete customer experience, the scope boundary, and any open product question (one per dialog) before spending tokens on building the wrong thing.
  2. **Autonomous middle.**
     Spec review, planning, plan review, phased implementation, cross-provider code review, and author fix passes run without interrupting you.
  3. **Acceptance trial (stop 2).**
     A lightweight agent runs the spec's objective checks itself and shows you only the **real observed result** and any unverified **gaps**.
     If a defect is fixed, you re-check only what changed.
  4. **Close and merge (stop 3).**
     `close` reconciles docs, handles any new Linear comments, files follow-ups, and asks `Merge`.
     It then runs the final merge check and delivers automatically if it passes.
- **Optional manual overrides:**
  - *"use `every-stop`"* — for an unfamiliar or delicate area where you also want to approve the written spec and plan before code is written;
  - *"make this feature complex"* or *"review with Antigravity"* — to force top-tier reasoning or a specific critic.

#### 2. Customer UI screen or redesign

- **Automatic default:** `reviewed`, plus a mandatory visual design stop.
  A new screen changes what the customer sees and needs a mockup phase before data connection, so both route answers are yes.
  Phase 1 builds a working prototype at the development route that the repository's UI rules name.
  An independent cross-provider design critic then opens the prototype in a browser and measures layout, contrast, responsiveness, and keyboard flow against the repository's design rubric.
  Only then does the run pause for your visual review in **Orca Design Mode** or browser annotations — even if the rest of the feature runs with minimal stops.
  Later phases finish the screen, and `code-review` checks it against your approved design.
- **Optional manual overrides:** if an issue only tweaks copy or an existing control and already references an approved screen contract, describe the exact change in the issue, so that the rest of the run uses `end-only`.

#### 3. Security- or billing-sensitive feature

- **Automatic default:** the review route from the two specification answers, plus high risk when the change touches a security control.
  `specification` marks a feature **high risk** when it changes a real security control or boundary: authentication, permissions, billing, secrets, or untrusted input.
  The risk is never guessed from file names alone.
  High risk adds `code-security-review` (mitigation trace and negative checks) when implementation runs, and `plan-security-review` (threat model and authZ matrix) when a plan runs.
  The reviews entry is `secured` only when the feature also changes a product rule and contains a design decision.
  Otherwise the route stays `direct`, `planned`, `spec-reviewed`, or `reviewed`, and the security critics are still added.
- **Optional manual overrides:**
  - *"set risk to high"* up front — when you want both security critics on a subtle boundary change, even if it looks medium-risk;
  - *"use `every-stop`"* — to review the threat model and plan yourself before implementation starts.

  Skipping a security review or downgrading a blocking finding always requires your explicit risk acceptance.

#### 4. Database schema, REST, or MCP contract change

- **Automatic default:** a database migration or a public API or contract change is a design decision, so the route includes `plan` and `plan-review`.
  An exact request uses `end-only` (1 stop).
  An open request uses `start-and-end` (3 stops).
  The review route is `planned` when the product rule does not change, and `reviewed` when it does.
  The repository's own test rules say how to check the migration and the contract.
- **Optional manual overrides:**
  - *"start ADLC feature from Linear issue PROJ-… with no stops"* — when the contract in the Linear issue is completely settled and the risk is low or medium; the feature then plans, reviews, migrates, tests, and merges zero-touch;
  - *"hold before `implement`"* — when you want to read the migration plan first without turning on `every-stop`.

#### 5. Bug fix with clear expected behavior

- **Automatic default:** `direct` + `end-only` (1 stop) when the fix has no design decision.
  A design decision is a database migration, a public API or contract change, two or more ordered phases, or, for a change of ADLC itself, a new obligation that agents must obey.
  The number of files, and concurrency, do not select `planned`.
  You say *"start ADLC feature from Linear issue PROJ-412"* (or attach a browser recording or a Design Mode note).
  Because the expected behavior is settled, ADLC skips the direction check and `accept`.
  It traces the root cause, writes a reproducing regression test alongside the fix, runs cross-provider review, and pauses only once, at `Merge`.
- **Optional manual overrides:**
  - add *"with no stops"* when you launch a batch of clear, low-risk bug tickets, so that they fix, review, verify, and merge with **0 stops**;
  - ask for `start-and-end` if you want to verify the fix interactively in `accept` before merging.

#### 6. Bug report from a vague symptom

- **Automatic default:** `start-and-end` (3 stops), because the request is not exact.
  The review route still follows the two specification answers.
  A bug that changes no product rule and has no design decision stays `direct`, and you still get the direction check and the acceptance trial.
  You say *"start ADLC feature: run comparison percentages look off after a model revision — figure out why and fix it."*
  `specification` investigates live code and specs first, and pauses at a **direction check** before the full specification.
  The run then fixes the bug with regression coverage and shows the observed result at `accept` before `Merge`.
- **Optional manual overrides:** once you settle the rule at the direction check, tell the agent *"switch stops to `end-only`"* if you do not need a manual `accept` trial before `Merge`.

#### 7. Design proposal, open-ended research, or bookkeeping

- **Automatic default:** `document` for defined non-code deliverables, standalone research outside the lifecycle for open-ended questions, or `direct` + `no-stops` for bookkeeping.
  - When the deliverable is a defined design proposal, policy specification, or architecture decision record with no product code changes, ADLC picks `document` (`specification` → `spec-review` → `close`) and skips planning, implementation, and `accept`.
  - When nobody can yet state the expected outcome and how to check it (`Kind: Research`), the work runs **outside** the ADLC feature lifecycle with one strong agent (`templates/research-task.md`): it opens no feature, merges no product code, runs a cost-bounded pilot before paid model series, and ends on the issue with evidence plus either a new concrete issue or "do nothing".
  - When a task only updates lifecycle records, status lines, or generated catalogs, and the risk is not high, ADLC picks `no-stops` (**0 stops** from start to merge).
    High-risk bookkeeping keeps the merge stop.
- **Optional manual overrides:**
  - *"use `end-only`"* on a bookkeeping task — if you still want to confirm `Merge` yourself;
  - *"review with Grok"* or *"review with Antigravity"* on a design document — to pick a specific cross-provider critic for `spec-review`.

---

## Operator controls

### Feature spending budget

Every feature has a default **USD 50** budget for metered evaluation runs: runs that spend paid provider calls, such as live acceptance scenarios or quality evaluations.
Paid runs within that budget proceed without interrupting you.
If a feature reaches its limit, the worker pauses and asks once whether to add budget; the default answer is *no*.

To change the default per-feature budget on your machine, edit `$XDG_CONFIG_HOME/adlc/budget.toml` (`~/.config/adlc/budget.toml` when `XDG_CONFIG_HOME` is not set).
The change takes effect on the next run, with no restart:

```toml
feature_budget_usd = 50.00
```

### Models, harnesses, and critics

ADLC treats an agent as **Model + Harness**, resolves effective model and effort from each harness's current session evidence (session databases, transcripts, and `CLAUDE_EFFORT`) before falling back to driver launch values or the open run's retained launch identity (recording requested identity rather than served-model proof), and selects cross-provider critics automatically:

- **Codex** (GPT-6.1 Sol, GPT-6 Astra) — automatic author and critic rotation across build, specification, planning, and review; the second coordinator candidate.
- **Claude Code** (Claude Sonnet 5.5, Opus 5.5, Fable 5.2) — automatic author and critic rotation across specification, planning, build, review, and lightweight stages; the first coordinator candidate.
- **Antigravity** (Gemini 4 Carbon, Gemini 4 Neon; explicitly selected Claude Opus 5.5 and Sonnet 5.5) — participates in automatic author and critic rotation: Carbon writes and reviews specifications and plans, and Neon writes and reviews code and does light work.
  Claude through Antigravity is available only by an explicit harness and model choice for one executable stage of one feature, including implementation.
  Use `./adlc runners <slug> --stage implement --harness antigravity --model claude-sonnet-5-5 --effort medium`, or add `--spec-harness antigravity --spec-model claude-opus-5-5 --spec-effort high` at feature start.
  Both Claude families support Low, Medium, and High; an unqualified Claude model still selects Claude Code.
  Reviews must use a provider different from the producer; Claude through Antigravity remains Anthropic, and an unattributed author conservatively excludes every provider its harness can run.
  `./adlc runners <slug> --stage implement --clear-stage` restores that stage's defaults.
- **Grok** (Grok 4.7) — a headless cross-provider critic in the ordinary pool; a supported coordinator.

ADLC reads each harness's remaining quota from Orca (`orca account list`) and skips a harness whose applicable window is 98% used or more: a new coordinator session opens on the first candidate below that cutoff, else on the first candidate, and the complexity chooser starts no process on a harness at the cutoff.
A live coordinator is never replaced because of its quota.
An author or a critic that ADLC chooses launches on the harness with the most quota left below the cutoff, and a critic still never shares a producer's provider; a build harness or a model that you chose launches also at the cutoff.
You can set a repository-wide coordinator in `.adlc/config.yml` (`coordinator: {tool: codex, model: gpt-6.1-sol, effort: medium}`) or override it for one feature (`./adlc runners <slug> --coordinator codex`); your choice opens also at the cutoff.

A *headless* critic runs as a non-interactive command, and the *ordinary pool* is the set of critics that ADLC rotates through by default.

Every review runs on a **different AI provider** from the author's.
To override any harness or model on a feature, ask an agent: for example, *"review this feature with Antigravity"*.

### Visual UI design loop

When a feature adds or changes a customer screen, ADLC runs a dedicated visual loop, even under `no-stops`:

- **Browser-measured critic first.**
  The agent builds a live prototype at the repository's prototype route across all screen states, light and dark themes, and desktop and mobile widths.
  An independent cross-provider design critic then opens that prototype in a browser and measures it against the repository's design rubric, so obvious layout, contrast, and interaction defects are fixed before you look.
- **Interactive browser review.**
  You inspect only passing candidates, clicking and commenting directly on elements in **Orca Design Mode** (or in interactive browser annotations that the agent opens).
  Your verdicts calibrate the critic rubric over time, and the approved prototype becomes the contract checked during `code-review`.

### Verification, delivery, and batch regression

- **During build and review.**
  Agents run fast static checks per phase, and targeted tests at the end of implementation and during code review.
  When a test fails, an agent first verifies the customer behavior that the test protects, and only then changes code or assistant-facing text to make the test pass.
- **At close and merge.**
  In attended runs, the close worker asks for your `Merge` confirmation **before** it runs the final merge check.
  The question shows the remote branch state, the batch regression status, and the follow-up tickets.
  Once you confirm `Merge`, ADLC asks no second question: it builds the merge candidate against the remote default branch without touching your primary checkout, runs all required delivery tests to completion with no time cutoffs, merges, pushes the default branch, and moves the Linear issue to its completed state.
  If any test or check fails, nothing merges and your approval clears automatically; the agent fixes the issue, runs fresh cross-provider code review when non-inert repository code changed after `close`, and asks again.
- **Full repository regression.**
  Feature checks run only the tests that the change can affect.
  The full repository regression, the slow tests included, runs locally in batches, after a group of merged features.
  The repository names its regression script in `regression.runner_script` of `.adlc/config.yml`.
  The merge question reminds you when a full run is due: after `regression.batch_features` merges since the last one (30 by default), after a failed run and one merge, or from `regression.evening_hour` (23 by default) after a run of an earlier day.
  It then offers `Merge, then start the full run`: after the push, the full run of `main` starts on this machine and continues after the feature closes, and the close worker tells you where to read its output.
  `Merge` starts no run, and you can always start the repository's regression script by hand.
  Ask an agent *"check ADLC batch regression status"* at any time; the status shows the same reminder.
  While a batch failure is open on the default branch, every merge prompt highlights it, and a `no-stops` merge waits until that failure is repaired.

### KPIs and telemetry

ADLC measures how much of your attention each feature consumed: interruptions (stops), human wait time, how often you overrode an agent's default, and rejected review findings.
It also records review rounds, wall-clock duration, and exact token and API spend.

- Open `docs/features/<slug>/timeline.md` in any active or archived workspace for a single-page visual timeline and cost breakdown.
  The same KPI table and execution timetable are posted onto the Linear issue when the feature merges.
- Ask any agent *"show ADLC KPIs for `<slug>`"* or *"compare ADLC KPIs across all features"* to inspect trends and spot process friction worth removing.

---

## Troubleshooting

The coordinator handles routine failures on its own and never asks you to run repair commands or restart stuck workers.

| Symptom | What ADLC does automatically | What you do |
| --- | --- | --- |
| A worker is silent or seems stuck | Nudges the worker, inspects its state, and restarts a stuck or crashed session. A stage gets up to 3 attempts; the third runs on a stronger model, and uncommitted work is saved. | Nothing — unless all 3 attempts fail, or a worker tab says ` · waiting for you`. |
| A worker hits a provider usage/quota limit | Stops the blocked worker of any build harness, also one that stopped working at the 98% quota cutoff, and switches its stage, a repair included, onto the build harness with the most quota left while preserving completed work. | Nothing — unless every configured build harness is exhausted or at the cutoff at once. |
| The coordinator tab was closed or lost | Keeps all feature state on disk so a replacement coordinator resumes cleanly from where it left off. | Ask any agent *"recover the ADLC coordinator for `<slug>`"* (if it reports an unverified old tab, close that tab and ask again). |
| The coordinator reports `held` | Pauses cleanly and states the exact human item it is waiting on (for example, an external service outage, exhausted retries, or an ADLC runner defect that needs a newer pinned release). | Resolve or answer the stated item (or upgrade ADLC on the default branch), then tell the coordinator in its tab to continue. |
| ADLC was upgraded on the default branch while features are running | Refreshes the remote default branch when creating new feature worktrees (`./adlc orca start`) and synchronizes `.adlc/local/` during final delivery (`./adlc merge`); running features keep their worktree's pinned release across stages, and an idle open stage can synchronize after a manual default-branch merge without resetting uncommitted work. | Nothing — let running features finish and synchronize at merge, or tell the coordinator to merge the default branch and run `./adlc sync` if an open feature needs a runner fix immediately. |
| Start refuses because of open Linear blockers | Lists the unfinished blocking issues before creating a worktree. | Finish the blockers first, or tell the agent *"start anyway because `<reason>`"* if they are independent. |
| A review flags a product spec as contradicted | Treats undeclared changes to product/API/MCP specs as defects until declared as intended spec amendments. | Tell the agent the spec change is intentional so it declares the amendment. |
| A feature folder is not in `docs/features/` | Active records live on the feature's own branch until merge; closed records move to `docs/features/archive/<slug>/`. | Look in the feature's own Orca worktree, or check `docs/features/archive/<slug>/`. |

---

## Document map

| Need | Document |
| --- | --- |
| Conceptual and architectural overview of ADLC | [ADLC overview](ADLC%20-%20overview.md) |
| One-time machine and repository setup, and upgrades | [ADLC setup](ADLC%20-%20setup.md) |
| Repository configuration (`.adlc/config.yml`, `.adlc/test-map.yml`, stage rules) | [ADLC configuration](ADLC%20-%20configuration.md) |
| Orca worktrees, coordinator, agent terminals, and the finish of a feature | [ADLC in Orca](ADLC%20-%20Orca.md) |
| Working from Linear only (co-founder or product) | [Working with ADLC from Linear](ADLC%20-%20Linear%20guide.md) |
| Workspace files (`adlc.yml`, `timeline.md`, local verification storage) and archives | [feature-workspaces.md](../src/adlc/resources/references/feature-workspaces.md) |
| Executable ADLC contract and stage instructions (for agents) | [SKILL.md](../src/adlc/resources/SKILL.md) and [references](../src/adlc/resources/references/) |
| Exact `./adlc` CLI reference, verification, spending, and coordinator rules | [commands.md](../src/adlc/resources/references/commands.md) |
| Workflows (`reviews` and `stops`) and routing rules | [stops.yml](../src/adlc/resources/references/stops.yml) and [workflow.md](../src/adlc/resources/references/workflow.md) |
| Model and harness policy (Claude Code, Codex, Grok, Antigravity) | [model-policy.md](../src/adlc/resources/references/model-policy.md) and [model-policy.yml](../src/adlc/resources/references/model-policy.yml) |
| Security severity, simplicity criteria, and question-writing rules | [security-severity.md](../src/adlc/resources/references/security-severity.md), [simplicity.md](../src/adlc/resources/references/simplicity.md), [question-writing.md](../src/adlc/resources/references/question-writing.md) |
| Linear labels, statuses, and triage rules | [linear.md](../src/adlc/resources/references/linear.md) |
| Repository-specific rules, labels, and test selection | `.adlc/config.yml`, `.adlc/test-map.yml`, and `.adlc/rules/` in your repository |
