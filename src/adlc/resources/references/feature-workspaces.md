# Feature workspaces

One directory per feature runs through the Agent-Driven Development Lifecycle.
Active work is in `docs/features/<slug>/`.
Terminal records can move to `docs/features/archive/<slug>/`.
`paths.features_dir` in `.adlc/config.yml` changes the feature directory; archives always use its `archive/` child.
This document uses the default paths.
The executable definition of the lifecycle is the `adlc` skill ([SKILL.md](../SKILL.md)), and the operator how-to is the [ADLC guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20guide.md);
this reference states the layout rules.
The stage vocabulary is the eleven ids `specification`, `spec-review`, `plan`, `plan-review`, `plan-security-review`, `implement`, `code-review`, `code-security-review`, `accept`, `resolve`, and `close`;
`resolve` is a cycle, never a stage, and `kiss-review` is a retired id.
Schema 4 is the only state shape the tooling reads;
every lifecycle record carries quoted UTC instants, and one `execution` list holds the intervals the lifecycle records cannot carry.

**`./adlc` is the writer of every lifecycle record here.**
It validates the proposed state, writes it once, and regenerates `timeline.md` in the same process.
Outside Lead mode, edit `adlc.yml` by hand only to correct something the commands cannot express, and run `./adlc validate` afterwards: a hand edit separates those three acts, and a record that fails one of them is found later by a test, after the invalid file and its rendered timeline are both committed.
In Lead mode, return an unsupported correction to the bound Lead and its documented runner-recovery procedure; a hand edit would bypass exclusive ownership and the validated record transaction.
The `agent` usage rows are the one exception — only a verified collector writes them, because usage comes from the measured runtime boundary and no lifecycle command can declare it.
Active `timeline.md` files carry a content fingerprint so checks can refresh changed inputs while preserving report edits.
Normal validation, verification, Stop, and `./adlc timeline --check` refresh safe stale or missing active output and report each written path.
Commit hooks run no record validation, so commits stay under 2 seconds; `./adlc verify` and `./adlc merge` run validation.
Missing output, invalid records, and edited output still fail.
Inspect and move aside or restore a report whose generation evidence fails, then repeat the command.
Automatic checks leave closed and frozen-schema timelines unchanged.
Explicit archive retains its marker-only check for moved closed schema-4 reports and renders them without fingerprints.
In Claude Code two hooks enforce this at the moment it matters: a `PreToolUse` hook denies a direct `Edit`, `Write`, or `MultiEdit` of either file, and a `Stop` hook validates and refreshes only the ending session's records, which catches a write that reached the file through the shell.

## Rules

- Optional schema-4 `execution_mode: lead` and `lead` metadata identify an opted-in Lead feature.
  An absent key preserves the existing manual or coordinator interpretation, and historical schemas remain frozen.
  `lead.selection` saves the harness, model, and effort.
  `lead.owner` saves an opaque ownership ID, actual tool/model/provider/effort, and a session digest.
  `lead.checkpoint` saves HEAD, an input content fingerprint, the pending action and next command, current run reference, open question and wait references, and child request references.
  `lead.sessions` retains prior owners and their run and phase contribution references.
  `lead.children` is empty for direct author work.
  A child request stores its unique ID, role, stage and phase scope, author or critic run, starting HEAD and input fingerprint, permitted files, selected identity, result and report paths, verification run references, status, and start instant.
  Acceptance stores the result digest, actual producer, measured usage reference, completed entry reference, retained-contribution flag, and any proved removal fingerprint.
  A coding acceptance does not complete an implementation phase.
  The result artifact binds the request and input revision to its output fingerprint, changed paths, report hash, actual identity, and measured usage.
  The current Lead imports a critic's report through the existing lifecycle validators and records the actual critic as reviewer.
  The report, usage row, contribution, and acceptance reference enter one validated save.
  Repeated acceptance returns the same reference and adds no usage.
  The bound Lead owns every lifecycle record save; a replacement receives a new ownership ID only after reconciliation proves writer release.
  Ignored `.lead.json` holds terminal, native session, exact process evidence, launch reservations, and child input snapshots.
  The shared Git directory retains an independent runtime copy and the complete record/timeline contents saved before child launch, under `adlc/lead/<checkout digest>/<slug>.json`.
  Validated owner writes advance those snapshots from their rendered output, so a child edit after a write cannot replace the recovery evidence.
  Child process logs and exit evidence also live beside that independent copy, outside the child worktree.
  Collection, acceptance, and lifecycle writes refuse changes to the saved control files; altered or missing independent runtime evidence proves no writer release.
  Retain changed files for inspection and restore the saved control files before continuing; do not create replacement ownership evidence from an unverified worktree copy.
  Native locators, raw logs, and prompts stay local; losing local evidence leaves ownership unresolved.
  Resume returns the derived pending action and preserves unanswered decisions and open runs.
  Running and unresolved child requests return a wait action; completed or failed unaccepted requests return collection.
  A completed stage, phase, or child acceptance remains evidence across session replacement and is not repeated.
  A newly claimed Lead can save its initial checkpoint before the first specification run opens, without claiming a completed stage.
- The active and archive trees share one slug namespace.
  A slug resolves to one location only, because two directories with the same slug select a feature by lookup order instead of by what the operator named.
  The slug `archive` is reserved for the terminal-record directory for the same reason.
- An active workspace resolves in the active location only, because the archive and the active tree share one slug namespace, and a slug present in both selects a feature the operator did not name.
  A closed workspace can remain active or move to the archive.
- A lifecycle command writes an archived workspace only after it is moved back to the active location, because the archive is the terminal record:
  a write into it produces lifecycle history that no `next` derivation or stage prerequisite will read as active work.
- Move one or more terminal workspaces with `./adlc archive <slug> [<slug> ...]`.
  The command checks the full selected set before it writes, because a partial multi-workspace move would split one repository-wide citation rewrite across two layouts.
  It refuses a live source or an existing incomplete destination, because overwriting a record or removing a live source can destroy history that no commit revert restores.
  It leaves the old location empty, with no symlink, stub, or fallback lookup, because two paths for one slug make the selected record depend on lookup order.
  Record locks and last-writer notes live in the ignored `.adlc-locks/` directory at the checkout root.
  Their paths stay the same when a feature moves to the archive; record reads never create a feature directory.
  Old checkouts can retain ignored `.adlc.lock` files or Finder `.DS_Store` files after a pull removes the tracked documents.
  Run `./adlc cleanup` after updating such a checkout.
  It removes unlocked legacy record locks, then removes an old feature directory only when a closed archive record exists and the old directory contains no documents or other user files.
  It keeps tracked files, symlinks, busy locks, and uncertain directories, reports each refusal, and can be run again.
  Acceptance trial parts retain their original dependency paths, because those paths are part of the hashed snapshot of the tested tree.
  The command rebases Markdown links and refuses links that the move breaks; existing unresolved historical links do not block the move.
  It plans the current rendering of closed schema-4 timelines before the move, so validation compares the written report with that planned rendering.
  An already complete archived workspace is an idempotent success.
  It commits exactly the paths it moved or rewrote, because a moved record left uncommitted is a step the operator must remember, and it leaves every other change as it was.
  After the archive commit succeeds (including an already-archived rerun), it deletes the feature's local verification file `<git common dir>/adlc/verification/<slug>.yml`.
- `operator-note.md` is inside the workspace.
  It moves with the workspace and keeps the feature record in one directory.
- `adlc.yml` is the state file, created at `specification` from `.adlc/local/share/adlc/references/state-template.yml` with `schema: 4`. It records stage, risk class (`low`, `medium`, or `high`; the template's `unclassified` is valid only until `specification` writes its first history entry), the `workflow` (one `route` entry and one `stops` entry of `.adlc/local/share/adlc/references/stops.yml`, each `""` until the specification's completion calculates it), the `stops` override of the shared stops entry (`{}` when the shipped one decides every stop), base commit, the linked Linear issue (`task`), the `documents` map (the workspace paths of the feature spec, the authoritative spec documents, plan, operator note, threat model, and retrospective), the `spec_amendments` supersession set (every authoritative passage the feature changes, with its intended end state, its `effect` of `wording` or `behaviour`, the flow stage it was `declared_in`, and `pending` / `shipped` status), the frozen `phases` completion inventory (each phase with its `estimate_minutes` when the plan stated one), one `history` entry per stage run with a monotonic `seq` (a specification entry may carry a one-line `boundary`, the sentence posted on the Linear issue, and `confirmation: true` when its completion asked the operator's confirmation; every entry's `notes` is its one-line outcome), each review's `findings`, its `simplicity` result (`pass` or `fail`, recorded on every review written since the `Result:` line became required and absent from review entries written before), and nested `resolution` passes, decisions (each with its `class`, and a `default` plus `default_accepted` when it answers a question the agent proposed an answer to), open questions, the `observations` list (each process event recorded when it occurs: an instant, the stage, the source, the tool, a closed kind, a count, and a one-line note for a note kind, whose `delivery-repair` note starts `run <seq>: <repair>[, commit <sha>]: `, a stable error code for `orca-error`, or, for the command kinds `start-hold` and `removed-outside-adlc`, the start's `request` (a request id or empty), and for `start-hold` also `since`, its first held instant, and `result`, how it ended; absent on a record written before the list existed, whose first entry adds a `recording-started` entry), and the `execution` list. The decision metadata, `stops`, and `observations` are optional: a record written before they existed stays valid and reads as unknown, and a frozen workspace is never rewritten to add them. A frozen phase stays visible when a user decision later cancels or transfers it.
  A phase approval decision may also carry `phase_action: proceed|complete-changed|block`.
  The exact phase subject, substantive user answer, and proposed default are required; `proceed` requires true default acceptance, and the other actions require false.
  A blocked implementation report names its target without an execution interval when the operator blocked work before phase start; it leaves the inventory pending.
  That decision is taken with `./adlc phase cancel` or `./adlc phase transfer` inside a resolve cycle and names a review the cycle covers.
  No additional plan review is required; absence from the plan is never a cancellation. Direct deletion, rename, addition, or reorder through the plan is invalid; a resolve pass appends a later phase through `phases_added`. Openness is derived from the history; there is no open-reviews list. It is bookkeeping, not evidence.
- Coordinator `agent` rows use `coordinator-<session-number>` refs and the session's own `source`, requested model, and measured served model.
  The optional `effort` on an agent row retains its launch effort; a historical row without it displays unavailable.
  The collector replaces a session total instead of appending it twice; the current coordinator policy cannot relabel a recorded session.
- `run` and `abandoned` execution rows allow optional `model`, `provider`, and `effort` tokens.
  New starts save the resolved identity, continuation preserves it, and abandonment keeps it on that attempt.
  Completion uses only the matching open run for the same tool when no current identity source is supplied, then deletes that row.
  Older rows without these fields remain valid and unchanged; their unavailable identity stays `unknown`.
  The retained launch values do not prove the model the provider served.
- A fact that code decides or knows, and that an analysis will count, is a field of the record; a note is for an event that nobody expected.
- An `agent` row's optional `session_digest` is the first 16 hexadecimal characters of the SHA-256 digest of its session identity: rows with one digest are one session, and the record never holds the identity.
  A row whose session the collector does not know has no digest.
  When the coordinator saved the start of a resolve or a presentation at its launch, its row copies it: `session_start` is `continued` (the author's open terminal), `resumed` (the saved session in a new terminal), or `new` (a new worker), and only `new` has a `new_session_reason` from `execution.NEW_SESSION_REASONS`.
  A resolve pass whose usage is unavailable has a row without `usage` when its assignment saved a start.
- A `tool-failure` observation's optional `subject` is one of `observations.SUBJECTS`; an entry without it states no subject, which is not `other`.
- The optional `runners` key stores this feature's selections: `build: <tool>`, `review: [<tool>, ...]`, `specification: {tool, model, effort}`, `plan: {tool, model, effort}`, `light: {tool, model, effort}`, `review_model: {tool, model, effort}`, `coordinator: {tool, model, effort}`, and `excluded: [<tool>, ...]`.
  `stages: {<executable-stage>: {tool, model, effort}}` optionally stores exact-stage choices; an absent or empty map inherits existing behavior.
  Stage keys include `resolve` and exclude `next`, classes, and presentation roles.
  `./adlc runners <slug> --stage STAGE [--harness TOOL] --model MODEL [--effort EFFORT] [--review-reason TEXT]` writes one stage choice; an effort-only update retains its existing pair.
  `./adlc runners <slug> --stage STAGE --clear-stage` removes only that stage choice.
  These options do not mix with the broad runner options, and `--review-reason` applies only to critics.
  Start with `--spec-harness TOOL --spec-model MODEL [--spec-effort EFFORT]` to save the resolved specification triple in the startup stage map.
  Temporary records and first `begin` merge those stage choices while preserving each already saved stage key; this explicit selection needs no specification assessment.
  Every key is optional; harness ids belong to `.adlc/local/share/adlc/references/model-policy.yml`.
  `specification` can also state `source` (`operator`, `assessment`, or `fallback`) and `need` (`bounded`, `ordinary`, `substantial`, or `exceptional`).
  A `need` exists exactly for an `assessment` or `fallback` source, so a usage-limit replacement can select the same need on another harness.
  An entry without a `source` is an operator selection, which is the meaning of every record written before these keys.
  `./adlc runners <slug> [--build TOOL] [--critic TOOLS] [--spec-model MODEL] [--spec-effort EFFORT] [--plan-model MODEL] [--plan-effort EFFORT] [--review-model MODEL] [--review-effort EFFORT] [--review-reason TEXT] [--clear-review-model] [--light-model MODEL] [--light-effort EFFORT]` writes overrides and records the decision.
  `review_model` is an explicit critic pair; its optional reason is recorded in the runner decision.
  Clearing this pair retains reviewer lists and exclusions.
  `plan` applies to planning and writing plan resolves, and reports `plan × operator`; an omitted selection uses the separate `plan × <complexity>` policy.
  A new start saves its chosen build and optional specification override before dispatch; first `begin` imports each once.
  An older record without a saved build inherits the first eligible policy build without rotation or a write.
  Exclusions take precedence over author and model overrides; an explicit `--build` clears only that tool from `excluded`.
  [Model policy](model-policy.md#build-selection-and-model-overrides) owns rotation, effort defaults, and exhausted-selection holds.
- The optional `complexity` key states the feature's complexity: `trivial`, `standard`, or `complex`, which selects the model and effort cell of every stage class in `.adlc/local/share/adlc/references/model-policy.yml`.
  A record without it, or with `""`, reads as `complex`, the cells every earlier record ran and was audited against, so an archived record keeps its meaning.
  The `specification` completion writes it from the finished feature specification, with one decision that names the chooser and its reason or the `complex` default; `./adlc complexity <slug> <value>` corrects or confirms it later and records the operator's decision.
- Verification evidence lives outside Git at `<git common dir>/adlc/verification/<slug>.yml` (or `<root>/.adlc/local/verification/<slug>.yml` outside a Git checkout) and stores static checks and the delivery check's case evidence separately from lifecycle bookkeeping.
  `adlc.yml` carries the optional positive integer `last_verification_seq` so run numbers advance monotonically across clones even when local verification evidence is absent.
  Standard YAML references share equal evidence and reference an original result directly; the safe verification reader gives each mutable occurrence an independent value.
  Case rows omit redundant total seconds and saved retention explanations.
  Readers use phase durations and reassess retention from the original execution proof.
  Retry attempts keep their own totals and phase failure details.
  Every run has a tested tree before and after, a target base, `test_group`, `selection_mode`, and `scope: static|final|debug`.
  Ordinary `./adlc verify` records static checks and final tests pending; it never reuses static results.
  A `debug` run is a stage worker's `./adlc verify <slug> --debug` run: it records `stage`, `phase`, and `result: passed|failed|incomplete` with the same suite and case evidence, starts its selection at `HEAD` in place of a target base, and states `waited_seconds` when it took the heavy-run lock.
  A feature-debug entry also retains the separate original `feature_reader_modules` list, including when acquisition expires.
  A debug pass cannot supply a final delivery decision; equivalent completed debug cases can be retained in a current final report.
  The final report still proves the current selection, execution inputs, original-to-candidate changes, and delivery policy.
  Final runs record `passed|failed|incomplete`, each suite's required scope and collection/execution state, actual node IDs, outcomes, original run/tree, and retained status.
  Each run stores `execution_profiles` once per invocation; cases hold only the invocation identity beside their original run and tree.
  Profiles contain interpreter and platform facts, installed-distribution and effective option and configuration digests, configured plugin identities, resolved workers and distribution, selection expressions, and the three explicit runner values.
  Retention reads the original profile through `origin_run`; missing original evidence requires execution again.
  Current collection proves exact parameter membership and execution equivalence before reuse across debug and final scopes, because unchanged source cannot prove unchanged installed packages or settings.
  Later failures or unfinished executions in either scope block an older pass; base outcomes remain excluded.
  Reports separate new and retained outcome counts and label the combined total; retained cases add no measured executions or test duration.
  A suite with no narrow answer has the status `deferred`, with its reason and its triggering `paths`: the delivery check ran its changed tests and its smoke set, and the full regression is pending, so no reader counts that run as a full pass.
  Each suite of a delivery or feature-review run keeps its required `modules`, collected `ids`, `required_subjects`, `required_ids`, `missing_required`, `uncollected` modules, `started`, `unfinished`, `unfinished_seconds`, and observed phase `failures` beside completed `cases`.
  An uncollected case count is unknown.
  A pass requires a completed outcome for every selected case, no failure, and no started unfinished case.
  A run recorded before the delivery time limit was removed also holds `test_budget`, `omitted`, `omitted_modules`, and `collecting`.
  Old full or reach passes without current audit proof, and old passes that left selected cases without a result at the time limit, cannot authorize delivery reuse; old records remain readable without invented fields.
  Corpus changes invalidate retained source audits even without an import relation.
  The batch run's results are not in a feature record: they are Git notes on `refs/notes/adlc-regression`, which `./adlc regression status` reads.
  Summary-only old records remain history and supply no invented case evidence.
  Unchanged complete candidate evidence can be reused; case retention compares each original tested tree with the repaired candidate.
  Measured commands and cases remain separate from retained outcomes, because retained passes did not execute again.
  Linked worktrees share the local verification record through `<git common dir>/adlc/verification/<slug>.yml`, which KPI and timeline rendering read when present; `./adlc archive <slug>` deletes that local file after the archive commit succeeds.
- **Schema 4 is the only shape the tooling reads.** Every instant is a quoted `YYYY-MM-DDTHH:MM:SSZ` string: `created`, `updated`, `started` and `finished` on every history entry and resolve pass, `at` on every decision. The `execution` list holds the intervals a lifecycle record cannot carry — implementation phases, human waits, system waits, pauses, interrupted runs, and agent invocations with their usage — under a closed vocabulary whose one narrative key is a phase row's optional one-line `notes`. The protocol that writes them is `p1-start` through `p8-regenerate-timeline` in `.adlc/local/share/adlc/references/commands.md`, and `./adlc` applies it.
- `task` is required in every schema-4 state and names the one external record the workspace points at: the Linear issue linked to the feature's Orca worktree. Its value is `""` when the feature has no issue, and otherwise exactly `https://linear.app/<workspace>/issue/<KEY-n>`, optionally followed by one title segment — no other scheme or host, and no query or fragment. `./adlc begin` writes it at the feature's first stage, and `./adlc link <slug> <url>` records one later on an active workspace.
  An empty value does not establish the operator's choice to use no issue; that choice is a recorded decision. `.adlc/local/share/adlc/references/linear.md` owns the link, the reads, the writes, and the security rules.
  The generated timeline renders a non-empty value as one link and makes no network request.
- A workspace that declares schema 1, 2, or 3 is frozen history: the validator, the generator, and the cross-feature rollup skip it, and lifecycle commands never rewrite it.
  `./adlc archive` can move a closed one and correct only path strings that its move changes, including the state-file locator in a frozen `timeline.md`.
  Its stage, status, history, decisions, findings, and other lifecycle facts stay unchanged.
  Frozen-schema legend: schema 3 had `resolve_timing` (`per_review` resolved after each review; `batch` resolved an object's reviews together) in place of the schema-4 `profile` (itself replaced by `workflow` in place, without a schema change), `clickup_task` (the ClickUp task URL) in place of `task`, `clickup_pending` (an unverified ClickUp delivery), and `link` execution rows (the history sequence a late ClickUp link keyed its catch-up comment on); schema 4 has one flow, in which an object's critics all run before one resolve, and a Linear issue through Orca.
A `system-wait` with `reason: queue` can carry `queue: {run_seq, pid, process_start}`.
The complete optional driven identity adds `task_id`, `dispatch_id`, `terminal`, and `request_id`.
The writer captures the caller's actual terminal or verifies headless process ancestry before attaching that identity.
This mapping binds an active queue interval to the current waiter and assignment; it supplies no authority to signal a holder.
The interval opens on contention and closes on acquisition, expiry, or cancellation.
A resolve `run` retains its covered review paths as `reviews`, so a feature-selected evidence repair is bound to its review.

A new completed specification entry can carry optional `workflow_calculation` evidence.
It contains the calculation-time `risk`, the two route answers `product_rule` and `design_decision`, and only performed Boolean `document`, `bookkeeping`, and `exact_request` judgments.
Absent judgments are unavailable facts; older complete maps remain valid without rewriting them.
Each route answer is a map with a boolean `answer`, and with `named`, the thing that the specification names, exactly when `answer` is true.
The original risk remains unchanged after risk correction; readers derive the current route from these facts with the same calculator.
The latest completed specification owns the scope: a newer entry without the route answers prevents reuse of older answers.
An object saved before the route answers existed stays valid as a map and reads as no saved answers.
Earlier entries need no added object, and `workflow.route` (or legacy `workflow.reviews`) plus explicit choices remain authoritative for execution.

Acceptance metadata is prospective: completed historical entries without it remain valid.
An unfinished acceptance run must prepare the new inventory before completion.
An accept run's optional `trial` is copied to its completion entry.
It contains `revision` (content fingerprint), `implementation` (`commit` and resolved `tree`), repository-relative `report`, original `run` sequence, and ordered `parts`.
Each part contains `id`, `evidence` fingerprint, and a `dependencies` map of named file fingerprints; an empty map means the whole implementation tree.
A retained answered part also contains `retained: {decision, reason}`, pointing to its original answer with concrete unchanged evidence.
The revision excludes answers, setup logs, and generated feature records.
A resolve pass records `tree`, the implementation tree when the pass was written, computed as the trial's `implementation.tree` is; a pass written before the key existed has none.
A non-`record` pass whose `tree` equals the latest valid accepted trial's `implementation.tree` is no code work, so that trial still satisfies `close`; a missing, `unknown`, or different tree counts as code work.

An acceptance human wait carries `acceptance: {part, revision}`.
Its atomic user decision carries `acceptance: {part, revision, wait, disposition}` and a `reason` for `not tried`.
Exact operator words stay in the decision's existing `decision` text.
The closed dispositions are `accepted`, `defects`, `not tried`, and `ended by the operator`.
Each part has a distinct closed wait; completion validates full coverage before writing code approval.
An explicitly ended completion also carries `trial_end`, the ID of its ordinary user decision.
That decision keeps the end instruction and overall result in its existing `decision` text and carries `acceptance_end: {revision, result, acknowledge_untried, acknowledge_defects}`.
A completion that keeps an earlier end instead carries `trial_end_retained: {entry, reason}` beside that end's `trial_end`; it is valid only when `entry` is the earlier accept entry with the same `trial_end`, every part retains that entry's answer, and the new report files no finding.
The boolean acknowledgements retain missing evidence and defects without resolving findings.
The report keeps readable results and quotes, while the brief and timeline show each part's status.

Spending metadata is prospective: records without `paid_runs` stay valid.
`./adlc spend run` and `./adlc spend start` write a paid row with `id` (`P<n>`), stage `run`, `item`, `kind`, applicable identity, `basis`, `budget_at_start`, `reserved`, `started`, `ended`, `actual`, and `unknown`; an end can add `evidence`.
Stack identities contain `account` and loopback `target`.
A persona row can also describe the assistant with `harness`, `model` or both.
Instruction identities require both `harness` and `model`.
Meters contain integer `units` and `calls` and an exact decimal-string `usd`.
The start authority contains `configured_usd`, counted `increases` decision IDs, and precise `accounted_usd`.
The validator checks this captured authority without reading current user configuration.
A granted increase is a user `paid-run:` product answer with `spending: {run, additional_usd}` written atomically with the question answer.
The same question cannot grant twice.
Historical `authorization`-shaped paid rows and `{run, total, items, extends?}` decisions retain their old validation as evidence only and count toward feature costs.
An open row counts at its stop; an ended row counts at the reported dollars, including overruns, and an unrecorded dollar amount counts at its known part and stays named as unknown.
A reset retains paid rows, their decision references, and occupied execution identities from its existing Git snapshot, including when it discards an uncommitted completion.
Verified merge completion deletes the feature's `refs/adlc/reset/<slug>/` snapshots, because recovery of stopped attempts is no longer needed after merge.
Snapshots for unmerged features and unrelated refs remain.
Workspace removal needs no reset-ref cleanup step.
A `run` or `abandoned` row's optional `replaces` links current-stage completion obligations across replacement workers; all stages share the feature budget.
An implement `run` or `abandoned` row's optional `context_check` is the decision `./adlc phase end` saved at a phase boundary inside an implementation assignment: `decision` (`continue` or `hand-off`) with the token counts `context`, `growth`, and `limit`, or `{decision: continue, measurement: unavailable}`; `finish` copies it to the implement history entry, and the phase's `ADLC-Completion` trailer carries it.

- Stage documents live in the workspace: `spec.md` (`specification`), one review file per review named by its stage id — `spec-review.md`, `plan-review.md`, `plan-security-review.md`, `code-review.md`, `code-security-review.md` — with a suffix when a review repeats — the first phase it covers (`code-review-ph9-source-provenance-cleanup.md`), or a counter when it covers none (`plan-review-2.md`), and `threat-model.md` (`plan-security-review`, high risk only). The `resolve` cycle writes each confirmed decision table into the review file it resolved; it creates no separate file. The history entry's `review:` key is the pointer to each review file.
- `timeline.md` is generated from `adlc.yml`, the feature's local verification record (when present), and its review reports by every `./adlc` write; normal validation, verification, Stop, and both timeline targets refresh unchanged active generated output under the record lock, while leaving valid committed `timeline.md` files unmodified on clones without local verification evidence.
  Completion commits refresh only selected reports after their staged-content check and observation copy.
  Inspect and move aside or restore edited output, then repeat the command.
  Automatic checks leave closed and frozen-schema output unchanged; explicit archive retains its marker-only overwrite check for moved closed schema-4 output.
  It opens with the `KPI` block — operator load, time, throughput, and models — which `./adlc kpi <slug>` prints and `./adlc kpi --all` compares across features.
  Throughput carries the rejected-finding rate by review stage and by the reviewer's provider, and the rollup carries the feature's own share in its `Rejected` column.
  Its denominator is the findings whose review report records both a decision and a recognized decider (`user` or `default`); a finding with no row, a blank decision, or any other decider word is excluded from both halves, because timeline generation can render a review report before the resolve pass validates it, and a group with no eligible finding reads `unknown` rather than zero.
  Its H1 contains the feature title and slug.
  The source record keeps its UTC instants, while the report displays them in the fixed `America/Toronto` zone with `EST` or `EDT` as applicable.
  The fixed zone makes the generated file identical on every workstation.
  The `Execution record` section comes first and renders elapsed, active, human wait, system wait, paused, unclassified, then the runs, implementation phases, debugging runs, waits, intervals after close, declared models, and runtime agent usage.
  Runtime models and the optional `Agent (runtime)` section appear only when at least one collector-written `agent` row exists; the section totals the rows by source and lists each row per run — the stage entry, resolve pass, or presentation its `ref` names, and the (class × complexity) cell that run was classified at.
  The `Events` section follows the execution record, starts with the scope start instant, lists completed lifecycle events in `seq` order, and states the derived `Next:` value.
  Its `Phases:` report shows the required, implemented, cancelled or transferred, pending, and review-due sets.
  Each displayed execution section names its source — `measured`, `declared`, or `runtime` — and other missing measurements use `unavailable` instead of zero.
  Each total names the two events that bound it: the first run start, and the close, the scope drop, or the latest recorded instant.
  `Debugging runs (measured)` lists the `scope: debug` runs by stage, apart from final verification; its command time is a sum of command durations, not wall time.
  `After close (measured)` lists the intervals that no total holds: the final verification runs after close, the merge approval wait, and the close-to-merge time, which only `./adlc retrospective <slug>` and `./adlc status <slug>` read from git.
  The `Tests` column is the wall time during which a recorded test command ran; a run with no such row reads `none recorded`, never `0:00:00`, because a test command that the recorder did not start is not in the record.
- The operator may create `docs/features/<slug>/` on `main` at any time, with `brief.md` and other ordinary files, before the feature starts.
  `begin specification` adopts a real active directory that has no `adlc.yml` and keeps every file in it, because moving the brief aside by hand splits one feature's request from its record.
  `timeline.md` is the one exception: the record writer always regenerates it, and it does so after the startup's Linear step.
  Missing or invalid generation evidence, or a symlink, makes `begin` refuse before any Linear or record write.
  Inspect and move aside or restore that file, then repeat `begin`.
  An unchanged report with a valid marker and fingerprint can be regenerated.
- The plan and operator note are workspace documents.
  `plan` writes `<workspace>/plan.md`, and `implement` writes `<workspace>/operator-note.md`.
  The workspace keeps both after `close`, so every path cited during the lifecycle still resolves and one feature's record stays in one directory.
  Promoted decisions stay in the repository decision log (`paths.decisions_dir` in `.adlc/config.yml`) and are referenced by pointer.
- A closed feature is terminal history.
  `close` writes its history entry and sets `status: closed`, or a `specification` the user ends with "do not build" sets `status: closed` with `verdict: dropped` and writes no `close` entry.
  A dropped specification is terminal, so `next` stops there.
  A terminal workspace can remain in the active tree or move to the archive without changing its lifecycle facts.
- A workspace closed on the schema-1 record (`T`-coded stage ids, `open_reviews`, `review-t*.md` files) stays frozen; like every frozen workspace, lifecycle tooling skips it — neither validated nor rendered.
  The archive command can relocate it under the path-only exception above.
- Work shipped before ADLC existed can have delivery notes without a workspace.
  `AGENTS.md`, section "Development", owns the routing of these historical notes and current procedures.
  Do not backfill workspaces or add ADLC metadata to a shipped note.

## Local delivery approval

`merge.py` alone owns the feature's local delivery ref in the repository's local Git common directory: `refs/adlc/delivery/<slug>` by default, or `refs/adlc/delivery/<slug>.<hash>` when that branch already has a suffixed ref or the plain ref already belongs to another branch.
This ref is not pushed and is separate from `adlc.yml`, `.driver.json`, and local verification storage.
Each version-1 record commit has one regular `delivery.json` file and only its previous record commit as a parent.
The reader validates the object hashes, record transitions, proposal payload digest, and parent chain while remaining backward-compatible with existing `0.2.38`/`0.2.39` saved records (including historical `proofs`, `intent`, `end`, `scope.policy`, and `presentation` fields); an exported JSON file or standalone `go` is no authority.
The validated answer writer is `./adlc approve <slug> --object merge --prepared <proposal-id> --answer go|stop|explain`.
`go` requires the completion summary; `stop` requires the operator's reason; `explain` keeps the decision pending and grants nothing.
Saving an explicit answer is separate from readiness to write: `approve --object merge` records `go` or `stop` for the presented proposal even while delivery is temporarily ineligible (such as a conflict after the target moved), provided the closed feature and its local destination still match.
In an attended delivery, `./adlc merge <slug>` records the proposal before any merge check, so the operator answers once before the check, and with a saved `go` the same command checks and delivers.

The proposal binds the feature slug, source branch (`source_ref`), feature creation identity (`created`, or recovered from the legacy source commit), local repository identity, push destination digest, destination branch (`target_ref`), respecification floor (`lifecycle.respecify_floor`, or recovered from the legacy source commit), and authorized writes.
Saved `go` stays valid across moving target branches, ADLC version and policy-format changes (including existing legacy records), configuration changes, regenerated verification evidence, conflict resolution, post-close review and resolve commits, test and code repairs, failed or retried checks, batch regression status changes, lock or lease contention, restarts, partial writes, and routine metadata updates.
Explicit `stop` suspends delivery across restarts, repairs, upgrades, and switches to unattended (`no-stops`) mode until explicitly replaced by the operator.
An optional `candidate` commit SHA marks a built merge candidate so lock-pin activation works before reading config.
Invocation identity and consumed rounds are local records too: a child cannot reset the three-candidate bound.
No saved step counter decides completion; Git and Linear remain its owners.
A stopped, absent, malformed, pending, or inapplicable record permits no attended delivery, and an explicit `stop` blocks unattended delivery too.
For a damaged record, preserve the exact ref named in the refusal message so unconfirmed publication proof or an explicit `stop` is not lost; inspect that ref's commits and repair its invalid transition before retrying without touching another branch's ref (read-only observation treats an invalid record as absent).
Git object integrity detects altered history; it does not authenticate a hostile workstation shell user who can manufacture an entirely valid command history.
A clone at another location needs its own explicit delivery answer.

### Prospective review closure evidence

New critic history entries include `closure_findings`, a list of original finding IDs whose earlier checks remain blocking.
The list can be empty.
Its presence selects the closure-first report checks against the history before that entry; its absence preserves historical report validation.
It stores no round or duplicate finding body: the history derives rounds, and the originating report owns the finding's classification.
Resolve and openness consume new findings plus these references; defect counts consume only originating IDs.

### Review convergence delivery observation

Only the archived `adlc-reviews-converge` workspace keeps `delivery.yml`, with the sole key `merge_commit`.
It is a committed artifact, and no command writes it.
`./adlc kpi --review-convergence` reads it as the fixed comparison boundary, also in another clone.
It is not a general per-feature record requirement.
`./adlc kpi --review-convergence` reports incomplete evidence when this artifact is not committed, not published, or not readable with its Git object.

## Selected branch identity

Schema 4 accepts optional `base_branch`, a normalized full origin branch name.
New feature startup saves it beside the initial `base_commit`; `branch` remains the feature work branch.
Absent and empty historical values retain the symbolic remote-default meaning and need no migration.
Existing records override new startup arguments and repository defaults; a conflicting explicit choice refuses to preserve the saved destination.
The pre-worktree request uses `<git common dir>/adlc/start/<slug>/.driver.json` until it is verified in the feature driver record.
The delivery ref accepts optional publication data on new events while historical events remain unchanged and readable.
That data binds destination, branches, source and target commits, generated publication commit, and remote confirmation.
Confirmed publication identity is immutable; a later remote tip cannot replace it.
