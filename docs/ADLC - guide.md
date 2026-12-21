# ADLC Operator Guide

*Last updated: 2026-12-13*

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
3. It assesses request need and opens one continuing **Lead Author** on a compatible 0.2 runner.
4. It determines the route and stops, and selects independent critics when the route requires them.

```text
Product Owner (plain-language request)
  → Lead Author (in isolated feature worktree, local or remote)
    → Built-in AI routing + Optional sequential delegate + Critics in separate sessions
      → You step in only when a tab says " · waiting for you"
        → Verified merge to the remote default branch + the Linear completed state
```

These words appear throughout this guide:

- **Worktree** — an isolated copy of the repository on its own branch; each feature gets one.
- **Lead Author** — the continuing author that owns the lifecycle and presents your decisions in one terminal.
- **Coordinator** — the driver that dispatches stage workers when coordinator mode is explicitly selected or already saved.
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

Once a feature starts, you step in when its Lead or assigned worker tab ends with ` · waiting for you`.
Coding harnesses run in terminals under the hood, but Orca lets you work with every agent tab as a clean chat or switch to its terminal view.
Answer in the coordinator tab only when the coordinator itself reports a hold.
In Lead mode, answer required questions and approvals in the same continuing Lead terminal, including after a background critic completes.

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

ADLC chooses one Lead for the work through delivery.
It uses the initial title and description to estimate the reasoning needed to analyze, design, implement, integrate, verify and repair the change.
For example, a spelling correction with an existing check can be `bounded`.
A short request to retry a payment without a second charge requires `substantial` reasoning about recovery.
The [Lead criteria](../src/adlc/resources/references/model-policy.md#lead-need) define all four levels.

For this choice, ADLC tries Codex GPT-6.2 Sol medium, then Claude Sonnet 5.6 medium, then Jev if available.
It skips excluded or unavailable candidates and stops at the first valid answer within the shared time limit.
If the request gives too little evidence or no assessor answers, ADLC uses the policy fallback (currently `ordinary`) and records why.
Startup shows the assessor separately from the selected Lead.
An explicit Lead choice still applies, and retry or resume reuses the saved assessment.
The assessment leaves the spending limit, risk, complexity, route and approval decisions to their existing rules.

ADLC chooses the process on its own, so you configure no modes before starting work.
Knowing what it picks still helps: you can predict how a task will run, and when to override it.

### The two dimensions ADLC chooses

**Route** — which stages run:

| Route | What runs |
| --- | --- |
| `direct` | Implementation and code review only |
| `plan` | Plan, implementation, and code review, without intermediate reviews |
| `plan-reviewed` | Adds planning and plan review before code is written |
| `spec-reviewed` | Adds spec review before implementation |
| `all-reviews` | Full spec, plan, and code reviews, available as an explicit choice |
| `doc-only` | Spec and spec review only, for design proposals, architecture decision records, or non-code deliverables with a known check (open-ended research runs outside the lifecycle) |

**Stops** — where the run pauses for you (the human-in-the-loop level):

| Stop level | Where the run pauses |
| --- | --- |
| `no-stops` | Nowhere: a run from start through merge with no human checkpoint, when reviews and delivery checks pass |
| `start-only` | Direction agreement and confirmation at the start; no acceptance trial or final merge answer |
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
   In Lead mode, the chooser reads the request once to select the continuing author.
   ADLC checks quota, active assignments, and provider independence before launch.
   In coordinator mode, the coordinator assesses the request and selects the specification worker.
   Both modes use four request levels from `bounded` to `exceptional`.
2. **At `specification`.**
   ADLC uses the finished specification to assess complexity and the applicable workflow evidence to choose the route and stops.
   The chooser tries Claude Sonnet 5.5 medium, then GPT-6.2 Sol medium, then **Jev**, a tool-free TypeSafe classification model.
   The [overview](ADLC%20-%20overview.md#automatic-routing-ai-sizes-the-process-not-the-human) states the rows that turn those judgments into a review route and a stop level.
   Bookkeeping whose risk is not high uses `no-stops`.
   An exact request uses `end-only`.
   Every other request uses `start-and-end`.
   The two answers in the finished specification select the review route: whether it changes a product rule, and whether it contains a design decision.
   High risk adds the security critics.
   The automatic route is `all-reviews` when both answers are yes at high risk.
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
| Find review findings that repeat across features | *"audit the ADLC review findings"* / *"audit the ADLC review findings since October 1"* |
| Archive finished feature workspaces | *"archive ADLC feature `<slug>`"* |

### Common scenarios — automatic defaults vs. manual overrides

Normally you launch the request as-is and let automatic routing handle it.
Each scenario below shows **what ADLC chooses on its own** and **how to override it in plain words** when you want tighter or looser control.

#### 1. Open-ended product feature

- **Automatic default:** below high risk, `plan` when a design decision is present, otherwise `direct`; an open request uses `start-and-end` (3 stops).
  You say *"start ADLC feature: let customers pause a scheduled monitor without losing history."*
  1. **Direction check (stop 1).**
     The specification agent shows the concrete customer experience, the scope boundary, and any open product question (one per dialog) before spending tokens on building the wrong thing.
  2. **Autonomous middle.**
     Planning when required, implementation, code review, and author fix passes run without interrupting you.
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

- **Automatic default:** ordinary risk-dependent routing (`direct` or `plan` below high risk), without a compulsory mockup or visual stop solely for a screen change.
  - **Component-assembly screens and UI waves (default):** when screens reuse an existing component system, point `brief.conditional_reads` at your component catalog (delivered to both `direct` implementation and `code-review`) and keep frontend type, lint, unit, and build checks on `scope: static` so pure frontend diffs skip Python test locks.
    Review visual polish once in a live browser across an assembled batch rather than pausing every screen feature.
  - **Net-new visual design (opt-in prototype loop):** a request or linked issue that names a design reference, or a repository rule that explicitly requires mockups, activates the screen contract and comparison requirements, including under `no-stops`.
    Phase 1 builds a working prototype at the development route that the repository's UI rules name.
    An independent design critic opens the prototype in a browser and measures layout, contrast, responsiveness, and keyboard flow against the repository's design rubric.
    Only then does the run pause for your visual review in **Orca Design Mode** or browser annotations, and later phases and `code-review` check the implementation against your approved design.
- **Optional manual overrides:** if an issue only tweaks copy or an existing control and already references an approved screen contract, describe the exact change in the issue so the run uses `end-only` (or `no-stops` when `workflow.unattended_merge: true` is configured).

#### 3. Security- or billing-sensitive feature

- **Automatic default:** the review route from the two specification answers, plus high risk when the change touches a security control.
  `specification` marks a feature **high risk** when it changes a real security control or boundary: authentication, permissions, billing, secrets, or untrusted input.
  The risk is never guessed from file names alone.
  High risk adds `code-security-review` (mitigation trace and negative checks) when implementation runs, and `plan-security-review` (threat model and authZ matrix) when a plan runs.
  The automatic route is `all-reviews` when the feature also changes a product rule and contains a design decision.
  Otherwise the route stays `direct`, `plan-reviewed`, `spec-reviewed`, or `all-reviews`, and the security critics are still added.
- **Optional manual overrides:**
  - *"set risk to high"* up front — when you want both security critics on a subtle boundary change, even if it looks medium-risk;
  - *"use `every-stop`"* — to review the threat model and plan yourself before implementation starts.

  Skipping a security review or downgrading a blocking finding always requires your explicit risk acceptance.

#### 4. Database schema, REST, or MCP contract change

- **Automatic default:** a database migration or a public API or contract change is a design decision, so the route includes `plan`.
  An exact request uses `end-only` (1 stop).
  An open request uses `start-and-end` (3 stops).
  Below high risk, the route is `plan` with no intermediate review.
  At high risk, it is `plan-reviewed` when the product rule does not change and `all-reviews` when it does; applicable security critics still run.
  The repository's own test rules say how to check the migration and the contract.
- **Optional manual overrides:**
  - *"start ADLC feature from Linear issue PROJ-… with no stops"* — when the contract in the Linear issue is completely settled and the risk is low or medium; the feature then plans, reviews, migrates, tests, and merges zero-touch;
  - *"hold before `implement`"* — when you want to read the migration plan first without turning on `every-stop`.

#### 5. Bug fix with clear expected behavior

- **Automatic default:** `direct` + `end-only` (1 stop) when the fix has no design decision.
  A design decision is a database migration, a public API or contract change, two or more ordered phases, or, for a change of ADLC itself, a new obligation that agents must obey.
  The number of files, and concurrency, do not select `plan-reviewed`.
  You say *"start ADLC feature from Linear issue PROJ-412"* (or attach a browser recording or a Design Mode note).
  Because the expected behavior is settled, ADLC skips the direction check and `accept`.
  It traces the root cause, writes a reproducing regression test alongside the fix, requests a review, and pauses only once, at `Merge`.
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

- **Automatic default:** `doc-only` for defined non-code deliverables, standalone research outside the lifecycle for open-ended questions, or `direct` + `no-stops` for bookkeeping.
  - When the deliverable is a defined design proposal, policy specification, or architecture decision record with no product code changes, ADLC picks `doc-only` (`specification` → `spec-review` → `close`) and skips planning, implementation, and `accept`.
  - When nobody can yet state the expected outcome and how to check it (`Kind: Research`), the work runs **outside** the ADLC feature lifecycle with one strong agent (`templates/research-task.md`): it opens no feature, merges no product code, runs a cost-bounded pilot before paid model series, and ends on the issue with evidence plus either a new concrete issue or "do nothing".
  - When a task only updates lifecycle records, status lines, or generated catalogs, and the risk is not high, ADLC picks `no-stops` (**0 stops** from start to merge).
    High-risk bookkeeping keeps the merge stop.
- **Optional manual overrides:**
  - *"use `end-only`"* on a bookkeeping task — if you still want to confirm `Merge` yourself;
  - *"review with Grok"* or *"review with Antigravity"* on a design document — to pick a specific critic for `spec-review`.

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

By default, you work with one Lead from request to delivery.
In coordinator mode, a coordinator assigns each stage to a worker and you talk to the author of the current stage.

Every review runs in a separate session.
In Lead mode, ADLC prefers a reviewer from a different AI provider.
If only the author’s provider is available and eligible, the review still runs.
In coordinator mode, the reviewer must use a different provider from every author who contributed to the work under review.

For new work, explicit `--lead` or `--execution-mode` takes precedence over repository `workflow.execution_mode`, then the built-in Lead default applies.
Use `--execution-mode coordinator` for a separate coordinator; coordinator-specific startup options also select that mode.
Saved Lead and coordinator features, including legacy records without a mode, retain their saved mode and owner after defaults change.
Resume with `./adlc orca start <slug>`; a conversion attempt starts no second writer.
Repository `lead.author`, `lead.delegate`, and `lead.critic` are soft preferences with `tool` and optional supported `model`/`effort`.
Startup ranks quota room per active assignment when every reading exists (active work first otherwise), then preference and existing rotation/policy order, while respecting explicit restrictions and the [provider-pairing rule](../src/adlc/resources/references/model-policy.md#the-provider-pairing-rule).
Missing readings stay unknown, and optional delegation yields before independent review.
The [Lead table](../src/adlc/resources/references/model-policy.md#continuing-lead) sets the author model and effort for the selected lifecycle.
Startup uses the request level to suggest an optional delegate and a provisional critic.
At child launch ADLC checks the recorded complexity, quota, and contributing providers again.
The matched pilot supports this operating choice but establishes no general speed, cost, capability-equivalence, or cache guarantee.

ADLC treats an agent as **Model + Harness**, resolves effective model and effort from each harness's current session evidence (session databases, transcripts, and `CLAUDE_EFFORT`) before falling back to driver launch values or the open run's retained launch identity (recording requested identity rather than served-model proof), and selects critics automatically.

- **Codex** uses GPT-6.3 Astra for Lead, delegated coding, and reviews.
  GPT-6.2 Sol handles light work and is the second coordinator candidate.
- **Claude Code** uses Opus 5.6 for Lead and reviews, and Fable 5.2 for the Lead of an exceptional request.
  Sonnet 5.6 handles light work, reviews trivial plans, and is the first coordinator candidate.
- **Antigravity** uses Gemini 4 Neon for Lead, delegated coding, code reviews, and complex document reviews.
  Gemini 4 Carbon reviews trivial and standard specifications and plans.
  When the Gemini pool reaches its cutoff and the third-party pool has room, automatic selection can route a Gemini candidate to Claude Sonnet 5.5.
  You can also choose Claude through Antigravity explicitly for one executable stage of one feature, including implementation.
  Use `./adlc runners <slug> --stage implement --harness antigravity --model claude-sonnet-5-5 --effort medium`, or add `--spec-harness antigravity --spec-model claude-opus-5-5 --spec-effort high` at feature start.
  Both Claude families support Low, Medium, and High; an unqualified Claude model still selects Claude Code.
  Claude through Antigravity counts as Anthropic.
  In coordinator mode, if the author’s model is unknown, ADLC excludes every provider the author’s harness can use.
  `./adlc runners <slug> --stage implement --clear-stage` restores that stage's defaults.
- **Grok** (Grok 4.7) can serve as an explicitly selected critic or coordinator.

ADLC reads each harness's remaining quota from Orca (`orca account list`) and skips a harness whose applicable window reaches its cutoff: 98% used by default, or the cutoff you set for that pool.
A new coordinator session opens on the first candidate below its cutoff, else on the first candidate, and the complexity chooser starts no process on a harness at the cutoff.
Among eligible candidates, ADLC prefers the most quota left before the cutoff per active assignment, so an idle pool that is almost spent does not win over a busy pool with plenty left.

To keep automatic selection away from a pool, set your own cutoff with `./adlc quota cutoff <pool> <percent>`, and remove it with `./adlc quota cutoff <pool> --clear`.
The pools are `all`, a harness (`codex`, `claude-code`, `grok`, `antigravity`), and a model group (`claude-code:fable`, `antigravity:gemini`, `antigravity:claude`).
For example, `./adlc quota cutoff antigravity:gemini 90` stops automatic use of the Gemini models at 90% used and lifts itself when the window resets, `./adlc quota cutoff all 90` keeps the last 10% of every pool for your own work, and `0` blocks a pool until you clear it.
Your cutoff applies also when the provider offers paid extra usage.
The cutoffs live in `~/.config/adlc/quota.yml` (or `$XDG_CONFIG_HOME/adlc/quota.yml`), outside every repository, so they apply to every repository of that machine and need no commit; set them on each machine.
`./adlc quota` shows each pool's usage, reset time, cutoff, active assignments, and whether automatic selection skips it.
Your explicit choice of a harness or model is never moved to another model; in Lead mode, a choice at its cutoff is refused and the request kept for recovery.

A live coordinator is never replaced because of its quota.
In coordinator mode, automatic author and critic selection follows its existing quota policy, and an explicitly chosen author can launch at the cutoff.
Lead role selection refuses known quota-cutoff assignments, including explicitly constrained ones, and retains the request for recovery when no pairing is eligible.
You can set a repository-wide coordinator in `.adlc/config.yml` (`coordinator: {tool: codex, model: gpt-6.2-sol, effort: medium}`) or override it for one feature (`./adlc runners <slug> --coordinator codex`); your choice opens also at the cutoff.

A *headless* critic runs as a non-interactive command, and the *ordinary pool* is the set of critics that ADLC rotates through by default.

To override any harness or model on a feature, ask an agent: for example, *"review this feature with Antigravity"*.

### Visual UI design loop

When the request or linked issue names a design reference, or repository rules explicitly require a mockup phase, ADLC applies the screen contract and comparison requirements, even under `no-stops`.
An approved prototype stays the comparison reference through close; candidate approvals record explicit departures beside it.
With neither trigger, use ordinary routing and behavior checks without a screen contract, mockup phase, look-approval stop, or screen comparison solely for the screen change.
When the triggered branch needs a new mockup, ADLC runs this loop before data connection:

- **Browser-measured critic first.**
  The agent builds a live prototype at the repository's prototype route across all screen states, light and dark themes, and desktop and mobile widths.
  An independent design critic then opens that prototype in a browser and measures it against the repository's design rubric, so obvious layout, contrast, and interaction defects are fixed before you look.
- **Interactive browser review.**
  You inspect only passing candidates, clicking and commenting directly on elements in **Orca Design Mode** (or in interactive browser annotations that the agent opens).
  Your verdicts calibrate the critic rubric over time, and the approved prototype becomes the contract checked during `code-review`.

### Branching, parallel waves, and production hotfixes

Separating Production from your integration trunk lets everyday low- and medium-risk features merge unattended (`workflow.unattended_merge: true`) while keeping Production releases under explicit human control:

- **`prod` (Production):** listed in `protected_branches` (default `[prod, production]`) and consumed directly by Production deploy scripts.
  Promote a tested `main` SHA into `prod` using a fast-forward or `--no-ff` merge commit (never squash or rebase, because delivery checks, cross-branch `Blocked by` reachability, and hotfix forward-merges rely on shared Git commit ancestry).
- **`main` (`origin/HEAD`, Staging):** integration trunk where ordinary features merge unattended (`no-stops` for exact requests, `start-only` when initial direction agreement is needed) and batch `./adlc regression` runs.
- **`batch/<wave>` (`--base-branch batch/<wave>`):** temporary integration branch for multi-feature rewrites that should not appear half-finished on Staging.
  With `workflow.unattended_merge: true`, features targeting an unprotected non-default branch like `batch/<wave>` merge unattended even at high risk while still running all mandatory security reviews; operator merge approval remains required for high-risk deliveries to `main` (`origin/HEAD`) and for every delivery to `protected_branches`.
  Before fanning out parallel wave features, land one Foundation commit on `batch/<wave>` containing any shared DB migrations (in a single linear migration chain, avoiding multiple migration heads), finalized API/OpenAPI contracts and generated client types, and importable per-screen route stubs so parallel features edit disjoint directories with zero `Blocked by` chains.
  Launch parallel wave features in staggered groups of 4–6 (rotating `--build` across harnesses) rather than 20 simultaneous starts.
- **Urgent production hotfixes:** cut the fix directly from `origin/prod` (`./adlc orca start <slug> --linear-issue <key> --base-branch prod`).
  `protected_branches` retains operator `merge` approval on `prod` automatically; once deployed, forward-merge `prod -> main` (and `main -> batch/<wave>` if open) rather than cherry-picking.

### Verification, delivery, and batch regression

- **During build and review.**
  Agents run fast static checks per phase, and targeted tests at the end of implementation and during code review.
  When a test fails, an agent first verifies the customer behavior that the test protects, and only then changes code or assistant-facing text to make the test pass.
- **At close and merge.**
  In attended runs, the close worker asks for your `Merge` confirmation **before** it runs the final merge check.
  The question shows the remote branch state, the batch regression status, and the follow-up tickets.
  Once you confirm `Merge`, ADLC asks no second question: it builds the merge candidate against the feature's remote target branch (`origin/HEAD` or `--base-branch`) without touching your primary checkout, runs all required delivery tests to completion with no time cutoffs, merges, pushes the target branch, and moves the Linear issue to its completed state.
  If a test fails, a conflict appears, or ADLC upgrades during delivery, nothing merges while your `Merge` approval stays saved: the agent fixes the technical defect, runs fresh independent code review when non-inert repository code changed after `close`, verifies the final candidate, and finishes delivery without asking again (asking only for a genuinely new operator decision, such as a changed destination or product behavior).
- **Full repository regression.**
  Feature checks run only the tests that the change can affect.
  The full repository regression, the slow tests included, runs locally in batches, after a group of merged features.
  The repository names its regression script in `regression.runner_script` of `.adlc/config.yml`.
  The merge question reminds you when a full run is due: after `regression.batch_features` merges since the last one (30 by default), after a failed run and one merge, or from `regression.evening_hour` (23 by default) after a run of an earlier day.
  It then offers `Merge, then start the full run`: after the push, the full run of `main` starts on this machine and continues after the feature closes, and the close worker tells you where to read its output.
  `Merge` starts no run, and you can always start the repository's regression script by hand.
  Ask an agent *"check ADLC batch regression status"* at any time; the status shows the same reminder.
  While a batch failure is open on the target branch, every attended merge prompt highlights it for confirmation, an unattended merge prints it in the delivery report without stopping, and unreadable batch results block every merge.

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
| A worker is silent or seems stuck | Nudges the worker, inspects its state, and restarts a stuck or crashed session. A stage gets up to 3 attempts; the third runs on a stronger model or a higher effort, and uncommitted work is saved. | Nothing — unless all 3 attempts fail, or a worker tab says ` · waiting for you`. |
| A worker hits a provider usage/quota limit | Stops the blocked worker of any build harness, also one that stopped working at the 98% quota cutoff, and switches its stage, a repair included, onto the build harness with the most quota left while preserving completed work. | Nothing — unless every configured build harness is exhausted or at the cutoff at once. |
| The coordinator tab was closed or lost | Keeps all feature state on disk so a replacement coordinator resumes cleanly from where it left off. | Ask any agent *"recover the ADLC coordinator for `<slug>`"* (if it reports an unverified old tab, close that tab and ask again). |
| The coordinator reports `held` | Pauses cleanly and states the exact human item it is waiting on (for example, an external service outage, exhausted retries, or an ADLC runner defect that needs a newer pinned release). | Resolve or answer the stated item (or upgrade ADLC on the default branch), then tell the coordinator in its tab to continue. |
| ADLC was upgraded on the default branch while features are running | Refreshes the selected remote base branch when creating new feature worktrees (`./adlc orca start`) and synchronizes `.adlc/local/` during final delivery (`./adlc merge`); running features keep their worktree's pinned release across stages, and an idle open stage can synchronize after a manual target-branch merge without resetting uncommitted work. | Nothing — let running features finish and synchronize at merge, or tell the coordinator to merge the target branch and run `./adlc sync` if an open feature needs a runner fix immediately. |
| Start refuses because of open Linear blockers | Lists unfinished blocking issues — or completed same-repository blockers whose recorded merge commit is not yet an ancestor of the feature's selected base branch — before creating a worktree. | Finish the blockers (or merge a completed blocker's branch into the selected base branch) first, or tell the agent *"start anyway because `<reason>`"* to bypass an unfinished independent blocker. |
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
| Exact `./adlc` CLI reference, with links to the verification, spending, and coordinator references | [commands.md](../src/adlc/resources/references/commands.md) |
| Workflows (`route` and `stops`) and routing rules | [stops.yml](../src/adlc/resources/references/stops.yml) and [workflow.md](../src/adlc/resources/references/workflow.md) |
| Model and harness policy (Claude Code, Codex, Grok, Antigravity) | [model-policy.md](../src/adlc/resources/references/model-policy.md) and [model-policy.yml](../src/adlc/resources/references/model-policy.yml) |
| Security severity, simplicity criteria, and question-writing rules | [security-severity.md](../src/adlc/resources/references/security-severity.md), [simplicity.md](../src/adlc/resources/references/simplicity.md), [question-writing.md](../src/adlc/resources/references/question-writing.md) |
| Linear labels, statuses, and triage rules | [linear.md](../src/adlc/resources/references/linear.md) |
| Repository-specific rules, labels, and test selection | `.adlc/config.yml`, `.adlc/test-map.yml`, and `.adlc/rules/` in your repository |

Route inputs accept `--route` (`--reviews` alias); critic inputs accept `--critic` (`--review` alias).
Legacy route names remain readable: `document` → `doc-only`, `phased` → `plan`, `planned` → `plan-reviewed`, and `reviewed` or high-risk `secured` → `all-reviews`.
Stops own finding-decision thresholds; existing `secured` finding decisions remain effective.

Repository workflow defaults can supply route and stops choices.
With `workflow.unattended_merge: true`, automatic exact requests use `no-stops` and requests needing direction agreement use `start-only` below high risk, and also at high risk when targeting an unprotected non-default branch (such as `batch/<wave>`).
Explicit feature choices take precedence over repository defaults, which take precedence over calculation.
The brief reports the source of each part.
A default creates no operator approval; high-risk deliveries to the default branch (`origin/HEAD`) or `protected_branches` retain merge approval unless the operator overrides that feature (protected branches always require merge approval).
Required reviews and delivery checks remain effective.
See the [configuration example](ADLC%20-%20configuration.md#workflow).
