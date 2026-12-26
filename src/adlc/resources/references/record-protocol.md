# State, decision, and execution record

This reference owns how `./adlc` changes the feature record: the state and decision protocol and the execution record.
[feature-workspaces.md](feature-workspaces.md) owns the layout of the record.

## State and decision protocol

`SKILL.md`, section "Record", owns lifecycle writes and their necessity; `p7-agent-usage` below owns the verified-collector exception.
For a repair no command supports, follow the mode-specific procedure in [Feature workspaces](feature-workspaces.md).
In Lead mode, return the repair to the bound Lead because a hand edit bypasses the writer check.

- **Before the stage** (`./adlc begin`)**:** the command reads `<features_dir>/<slug>/adlc.yml` (`schema: 4`) and prints the brief.
  `specification` creates it from the state template; every later stage requires it — if it is missing, stop and ask.
  A workspace that declares any other schema is closed, frozen history: the tooling ignores it and nothing rewrites it.
  The first `implement`, code-review-class review, or `close` begin after the plan reviews freezes the plan's ordered phase headings into the top-level `phases` inventory when no inventory exists, or when the only inventory is a settled one — frozen for a cycle that a completed `close` or a `respecify` resolve pass ended, on a record later stage work reopened — which the freeze replaces from the new reviewed plan.
  Stage work is a history entry or a `run`, `abandoned`, or `phase` row; a usage row or a wait after the close is bookkeeping and leaves the record closed, because `close` collects its own usage after its entry.
  Until that freeze, a settled inventory no longer binds the reopened record's plan document.
  Each ended cycle's history keeps its own phase identifiers, readable at the commit that ended it: only the entries and rows after the last cycle end (a `close` entry or a `respecify` pass) that stage work followed must name phases of the current plan.
  Phase coverage still counts a closed cycle's implementations, because a reopened feature's next plan may keep a phase that the cycle implemented; it ignores the work at or below the last `respecify` pass, because the operator confirmed that its requirement is wrong.
  Each entry starts as `{id, status: required}`.
  A resolve pass that records `phases_added` appends those required entries, while direct plan deletion, rename, addition, or reorder is record drift.
  A required phase leaves the required set through `phase cancel` or `phase transfer`: the user's decision, taken in a resolve cycle, names a review that cycle covers.
  The validator requires user authorship, a resolve-stage decision, and a review reference in the record, so an accidental heading deletion cannot silently cancel work.
  An implemented phase is never cancelled, because its implementation and later review remain completion obligations.
  On a record with this inventory, only an `implement` entry whose verdict is `done` satisfies an obligation.
  Completion requires no pending required phase and no implemented phase due for its later applicable code review.
  Derive the stage target from `documents` and `history`; an explicit target override wins.
  A resolve run persists its covered review paths as `reviews`, so evidence repairs cannot use an unrelated review.
  A phased stage persists its resolved target as `phases` on the `run` row, and its completion claims only what that row names: a `done` implement entry lists targeted phases that each have a closed `phase` row inside the run, and a review entry lists exactly the run's target.
  For a missing interval, record `./adlc phase start <slug> <phase-id>` and `./adlc phase end <slug> <phase-id>` around the work.
  A blocked single phase needs the blocking answer to omit its interval.
  For a blocked or failed multi-phase run, close any started intervals and leave unstarted phases pending.
  A failed implement entry (`--verdict failed`) may name its targeted phase after a closed `phase` row or before `phase start` when no `phase` row opened (an unclosed `phase` row still refuses), requires no derived test run, keeps the phase pending on planned and unplanned records alike, authorizes no `code-review` or `close`, and opens no operator `stop-or-resume` hold so `./adlc commit` preserves selected diagnostic reports and evidence on the feature branch.
  A failed or abandoned run satisfies no obligation, because only a `done` implement entry does.
  A post-acceptance repair (`begin implement <slug> --repair`) writes `repair: true` without `phases` on its `run` row and `history` entry (together with its implementation `tree` digest on the history entry), keeps `stage` and existing confirmations or approvals unchanged, and requires `--verdict done` or `--verdict failed`.
  A `repair: true` entry with `verdict: failed` keeps `repair_pending` true so `derive_next_stage` and `./adlc orca plan` derive `implement (repair)` and refuse every non-repair stage and `close` until a later `repair: true`, `verdict: done` run completes its derived `--debug` check.
  Every `repair: true` entry (failed or done) above `respecify_floor` counts as a code producer for provider-independent `code-review` and `code-security-review`, and a completed repair marks code review (plus `accept` when applicable and `tree` changed) due before `close`.
- **After the stage** (`./adlc finish`, or `./adlc resolve-pass` for a resolve cycle)**:** the `history` entry states — `seq` (the next event number), `stage` (a stage id, never `resolve`), `phases` when the stage covered plan phases, `started` (the instant the run's `run` row carries) and `finished` (now), `tool` (`claude-code`, `codex`, `grok`, or `antigravity`), `model`, `provider`, `effort`, `base_commit` (`git rev-parse HEAD`), `verdict`, and one line of notes.
  A review entry also carries `review` (its report path), `findings` (the ids the command read out of that report, `[]` when none), and `simplicity` (`pass` or `fail`, read from the report's `Result:` line).
  The command updates `stage` and `updated`, records every document path passed with `--document`, and regenerates the timeline.
  That `tool` + `model` + `finished` + `base_commit` quadruple is also the index into the tool's own session history: it is the documented way back to the transcript that produced a document, which is why the entry is written even when the stage found nothing.
- **Decisions:** append every `question-policy` answer and every recorded default to `decisions` with `at` (the instant it was taken), the question, the decision, who decided, and the `class`.
  `decide` is the only writer, so `approve`, `stops`, `runners`, `phase cancel`, `phase transfer`, and a risk acceptance are classified there too; a check in the argument parser would leave them unclassified.
  Record the operator's answer with `--by user` and its actual `question-policy` class, including `engineering-local`, so the record preserves who decided.
  The agent still asks no `engineering-local` question: it answers and reports it, because asking routes work to a person who has nothing to decide.
  A decision or question written before the class existed carries none, stays valid, and reads as unknown.
  A decision taken in a resolve cycle records `stage: resolve` and `review: <the review report path>`.
  Apply the `record-routing` rule to decisions that bind future work; set `promoted` to their rationale record under `<decisions_dir>` (when configured), following its README.
  A phase approval decision may carry `phase_action: proceed|complete-changed|block`.
  It requires an exact `Operator approval for <phase-id>` subject (optionally prefixed by `[Q<n>] `), a substantive user answer, and a proposed default.
  `proceed` requires `default_accepted: true`; the other actions require false.
  `question answer --phase-action` and `decide --phase-action` write it; the latter also takes `--default` and `--default-accepted`.
  A legacy positive user answer still permits the proposed work; a negative flag alone permits no changed completion.
- **Findings and the resolve cycle:** a review stage that reports findings lists their ids in its entry's `findings` and ends with a proposed decision per finding — it never resolves anything itself.
  Finding ids are continuous per feature and carry their kind: `F<n>` ordinary, `S<n>` security, `K<n>` simplicity.
  Findings are resolved by the `resolve` cycle, which decides them by the feature's effective stops entry.
  The cycle's record is a pass appended to `resolution` under every review it covered (`seq`, `started`, `finished`, the audit keys, `tree`, `outcome`, `summary`, optional `phases_added`); when one pass covers several reviews of one object, its copies share one `seq`.
  `tree` is the implementation tree when the pass was written; a non-`record` pass whose `tree` equals the latest valid accepted trial's tree changed no code, so that trial still satisfies `close`, while a missing, `unknown`, or different tree counts as code work that needs a new trial.
  A review is open while its `findings` list is non-empty and its last non-`record` pass is missing or `partial`.
  When the cycle runs is `stops-and-next.md`, "Deriving `next`", rule 1: after the object's last applicable critic.
- **Stage comments follow the record.** On a feature with a Linear issue (`task`), `finish` and `resolve-pass` save the repository transition first, then post one progress comment.
  The specification boundary is part of its stage comment.
  Issue creation belongs to the first stage, and the final completion follows the verified merge (`references/linear.md`).
  A write that fails prints the refusal and the next command and exits non-zero, and the repository transition stands; the next completion posts a comment that is still owed, read from the record's history and the issue's comments, so no retry command or record field exists beyond Orca's own unconfirmed-write contract.
- The state file is bookkeeping, not evidence: the `verify-dont-trust` rule applies to it in full.

## Execution record

Every instant is a quoted `YYYY-MM-DDTHH:MM:SSZ` string from `date -u +%FT%TZ`.
The lifecycle records carry their own (`created`, `updated`, `started`, `finished`, `at`); the `execution` list carries the intervals they cannot — implementation phases, waits, pauses, interrupted runs, and agent invocations.
The generated timeline turns them into the execution report, which is the only place that answers "how long did this feature take, and where did the time go?".

- **p1-start.** Start the run. The first act of every stage is `now=$(date -u +%FT%TZ)` — an observation, not a write. Then resolve the stage (the explicit id, or the `next` derivation) and apply the one matching transition to the state file with that instant, in this order:

  | Situation | Transition |
  | --- | --- |
  | `specification` of a new feature: no state file yet | create `adlc.yml` from the state template with `created: now`; then continue below as "no run in progress", and after the run row exists run the startup order — the branch, then the task create or bind — so the one intermediate save it makes (the `create` marker) is a valid record |
  | `implement`, `code-review`, `code-security-review`, or `close` with a declared plan and no frozen inventory, or with only a settled one | build the candidate `phases` inventory from the strict plan parser before the crossing check, replacing a settled inventory; save it only after every check passes and the run opens |
  | an open `human-wait` row: an acceptance part or a manual `model-switch` | set its `ended: now` — always, before anything else |
  | an open `run` row for the **same stage**, and a `pause` or a `human-wait` just closed | the run continues: set the pause's `ended: now` and keep the `run` row |
  | an open `run` row for a **different stage**, or no pause or wait just closed | the run was interrupted: set its `kind: abandoned` (its `ended` stays `null` — the real end is unknown) and **delete** its open `system-wait` rows, whose end is equally unknown, and its `phase` rows that no `done` implement entry followed (a closed one too, because the next run of that phase writes the row that the completion check counts); the abandoned row keeps the attempt and its `tool`. An open `agent` row is the collector's to close (p7-agent-usage) |
  | no run in progress after the rows above | append `{seq, kind: run, stage, tool, model, provider, effort, started: now, ended: null}` with the resolved identity, plus `phases: [<the resolved target>]` on `implement`, `code-review`, and `code-security-review`; an abandoned row keeps these fields |

  `begin` closes no wait for a question, a finding decision, or a plan-declared approval stop: the worker shows it inside the open run, records the answer with `question answer`, and the same run continues with no `begin`.
  A completion's approval never meets a `run` row: p3-finish deleted it, so "same stage" can only be a run that is still in progress.
  Ordinary, repair, and replacement starts capture identity; continuation keeps the existing row, and reset or quota-switch abandonment preserves its identity without lending it to a later run.
- **p2-phases.** Record the phase. `implement` appends `{kind: phase, phase: <plan phase id>, started: now, ended: null}` at each phase start, inside its own open `run` row, and sets that row's `ended` when the phase's code and tests are written; the commit's one verification run covers every phase it closes. A `phase` row lies inside one `implement` run, and an open phase inside the run in progress; the validator rejects one that does not.
- **p3-finish.** Finish the run. Write the history entry or resolve pass with `started` from the `run` row and `finished: now`, **delete** the `run` row (the entry carries the instants now), and set `updated: now`. Three claim rules read the run row's `phases` before it is deleted: an `implement` claims only phases in that target; each claimed phase has a closed `phase` row whose `seq` is greater than the run's, because the record's one monotonic sequence proves the row belongs to this run where a whole-second instant cannot; and a code review claims the target exactly. A run row with no `phases` key, which only a record without an inventory opens, keeps the completion's own checks. A specification completion whose stops entry has the confirmation and whose direction check is unanswered marks its entry `confirmation: true` and prints that the confirmation is owed. Every other completion asks the effective workflow whether it waits, deriving the successor first: one that ends an object the stops entry approves, or reaches a read point, prints that the approval is owed, and an unheld one appends nothing unless the successor's own model policy proves a mismatch for the runtime that just finished, which appends `{kind: human-wait, reason: model-switch, started: now, ended: null}` and prints what to run.
  No completion opens an operator wait: `begin` derives the owed confirmation and approval from the record and refuses the next stage until `./adlc confirm` or `./adlc approve` records the answer, and the operator waits only from the display of that question ([Operator questions](operator-questions.md)).
  Both completion commands resolve current identity before deletion and use the matching open run's identity only when no current source was supplied for that tool.
  The fallback retains the captured values together; it never fills a current model's missing provider or effort from an earlier model.
  A driven completion — identified by its saved dispatched assignment or `ADLC_DRIVER_RUN` — appends no `model-switch` row and prints the successor the coordinator launches; its owed approvals remain governed by the workflow.
  A hand-run completion in an Orca terminal (`ORCA_TERMINAL_HANDLE`) appends no `model-switch` row either: it records the author and prints `./adlc orca coordinator <slug>` (`coordinator-contract.md`).
  The two conditions are `hold_after`, the completed stage, and `hold_before`, the derived successor: the Stop catalog states why one list cannot express both. A specification entry may carry `boundary`, included in its stage comment.
  A phase row may carry `notes`, the local narrative supplied at phase completion; phase rows do not post comments.
- **p4-explicit-waits.** Record only a wait the stage really waited on.
  `human-wait` is the operator's: `./adlc` writes it closed, from the display to the answer, with the decision that the lifecycle record expected as `reason`: `approval` (a completion the workflow holds), `confirmation` (the operator's one confirmation of the complexity and the workflow after the specification), or `question` (every other shown question: a `question-policy` question, a finding decision, a plan-declared approval stop inside a run, and a close feedback decision).
  Claude Code and Codex supply those intervals from their shown-question record (`.operator-question.json`) at `finish`, `resolve-pass`, `approve`, `confirm`, `question answer`, `decide`, and `orca record`.
  An Antigravity Lead or stage author supplies answered `ask_question` UTC timestamps from its verified `transcript.jsonl` at author saves (`decide`, `question answer`, `approve`, `confirm`, `finish`, `resolve-pass`, and Lead session handover, with initial availability probed at `begin`; coordinator `orca record` copies only hook entries), skipping cancelled or unanswered dialogs and intervals already covered by a `human-wait` row and storing no question or answer text.
  Non-critic Antigravity runs, entries, and resolve passes record `question_waits` (`measured` or `unavailable`), and reports render `unavailable` instead of `0:00:00` whenever any non-critic run in the reported window has unmeasured question waits (including Grok authors, unreadable Antigravity transcripts, and older unmeasured Antigravity records).
  Three `human-wait` rows come from commands instead: `acceptance` (the operator trying a part of the feature at `accept`), `model-switch` (a continuation into a stage the finishing runtime cannot serve), and `hold` (the operator's hold of the feature, with nothing to approve; its release writes the closed row from the later of the hold and the latest completion, and writes none while a run is open, because a stage that runs keeps its active time).
  A `system-wait` can name `tests`, `provider`, `quota`, `timer`, `tool`, `queue`, or `other`.
  Use `quota` for a known quota reset and `timer` for a timed delay so the worktree card can distinguish them from other provider waits.
  For example, `./adlc wait open <slug> --kind system-wait --reason quota` shows the wait until `./adlc wait close <slug> --kind system-wait`.
  Completion records `precondition` from the coordinator's saved interval for a branch or issue prerequisite.
  `pause` when the user stops the stage to continue later.
  **Every other gap stays unclassified** — an unclassified gap is an honest answer, an invented wait is not.
- **p5-observed-times.** Never estimate an instant. An instant is written when it is observed. A conversion of an existing record with best-known instants happens once, is decided by the user, and is labelled in the operator note with its sources.
- **p6-safe-metadata.** Use each field for its defined content.
  The record is committed, pushed, read by every tool, and rendered as `timeline.md` for a founder, so raw external content or a secret written into it is published with the repository and cannot be recalled.
  Execution metadata uses closed vocabularies and bounded identifier tokens of at most 64 characters; it holds no raw prompts, responses, reasoning, commands, arguments, results, file content, paths, or personal identifiers.
  Declared document pointers and acceptance reports remain repository paths.
  A trial snapshot names the implementation files and records their content fingerprints to detect changes during the trial or on restart.
  Retention reasons explain why an earlier answer still applies.
  Operator words stay in ordinary decisions.
  Other decisions, notes, and amendments retain their defined sanitized text.
  `task` is the one external record pointer: its URL identifies a Linear issue, and no issue text, raw comment, member id, or other raw external content follows it into the record.
  An `observations` note is the recording party's own text on one line, at any length; each Linear rendering shows at most 4,000 UTF-16 code units of it and says that the record holds the whole note, because Orca cuts a comment read at 19,999 characters. It holds no raw prompt, terminal output, issue text, personal identifier, or secret, because the record is committed and its notes are posted on the Linear issue.
  Orca holds the Linear credential; no ADLC command reads one.
  Secrets never enter any field.
  The validator enforces shape, size, and the declared URL and path rules; it cannot determine whether an otherwise valid token is a secret.
  The agent remains responsible for the content it writes, and the collector (p7-agent-usage) for its rows.
- **p7-agent-usage.** Leave usage to the collector. `agent` rows are written only by a verified collector, never by hand. Absent usage is unavailable, never zero.
  `.agents/skills/adlc/scripts/adlc/collector.py` is that collector, and each reader accepts only its own session's evidence: the exact `CLAUDE_CODE_SESSION_ID` transcript's assistant turns inside the run's window, each API response once; the exact `CODEX_THREAD_ID` rollout's cumulative token counts across the window; and, for a headless critic whose session state is not readable in-session, its own `.critic-<stage>.log` under that harness's protocol.
  Grok and Antigravity supply terminal totals.
  The Antigravity parser validates stream completion independently of optional usage.
  Coordinator acceptance of a headless critic does not need usage: a committed review that passed every other check is lost work when only its measurement fails.
  A log that states no usage writes the `agent` row without `usage` and one `tool-failure` observation whose note names a fixed reason (no log reader, unreadable log, no complete result, no token count, or token counts that break a subset rule).
  Grok keeps one check of its own: a log with no `result` event stays refused with `Grok emitted no terminal result`, because process exit does not read the Grok stream.
  Both parsers skip a line that is not JSON and record the count as a fixed observation, never the line, because observations are published to Linear after close and a log line can hold a secret or a path.
  The structured events alone must still form a complete, successful stream with matching identity and no pending request, so a permission, trust, or authentication failure that leaves the stream incomplete, in error, or with an unanswered request stays refused.
  Missing served identity and API duration stay unavailable.
  Every row names the one run it belongs to by its `ref`: `entry-<seq>` for a history entry, `pass-<seq>` for a resolve pass, `wait-<seq>` for the presentation of approval wait `<seq>` (`wait-<seq>-<n>` for a later presentation of the same wait).
  `finish` and `resolve-pass` write the completing session's row in the same save; a source that cannot be verified writes no row, except that a resolve pass whose assignment saved its start writes its row without `usage`.
  `./adlc present` writes the presentation row with or without usage, because its interval is the measure.
  The shared collector writes a headless critic's log row after completion proof and commits it; `orca record` separately collects the registered coordinator transcripts between assignments (`coordinator-contract.md`).
  The timeline's `Agent (runtime)` section lists every row per run, with the (class × complexity) cell the run was classified at.
- **p8-regenerate-timeline.** Regenerate the timeline after every write.
  Every `./adlc` write does this for its own feature in the same process.
  Normal validation, verification, Stop, and both timeline targets refresh safe stale or missing active schema-4 output under the exclusive record lock.
  `./adlc commit` refreshes selected active timelines after its staged-content check and observation copy.
  Fingerprints distinguish changed inputs from edited report bytes; inspect and move aside or restore edited output or output without a fingerprint, then repeat the command.
  Invalid records, artifacts, and unsafe destinations still fail without a write.
  Automatic checks exclude closed and frozen-schema history.
  Explicit archive retains its marker-only check and re-renders moved closed schema-4 reports without fingerprints.

### Acceptance part evidence

Before presentation, write the finite `## Trial` table from `templates/accept.md`.
`wait open <slug> --kind human-wait --reason acceptance --part <id> --trial-report <path>` freezes or verifies it and opens the first pending part.
Part IDs are distinct lowercase kebab names, at most 64 characters.
`Dependencies` names files separated by commas, or `*` for uncertain coverage.
The report belongs inside the feature workspace.

`wait close <slug> --kind human-wait --disposition 'accepted|defects|not tried|ended by the operator' --operator-words '<exact answer>'` closes one part and records its user decision atomically.
`not tried` also requires `--reason '<missing evidence>'`.
Generic closure cannot close an acceptance wait because it would let one unanswered part approve the trial.
Feedback, clarification, empty input, cancellation, timeout, and more-time responses leave it pending.
The command rejects known non-verdict input; review and the native answer establish the meaning of other words.

`finish` checks all part/revision/wait bindings for both outcomes.
Normal approval uses all accepted parts; defects require findings; untried parts keep completion pending.
`--operator-words` alone supplies no acceptance authority.
An explicit operator end uses `--end-trial --operator-words '<end instruction and stated overall result>'` with `--verdict accepted|defects`.
Explicit acceptance also requires the operator's acknowledgements through `--acknowledge-untried` and `--acknowledge-defects` when applicable.
Findings remain open for their existing resolution and security decisions.

A restarted worker reuses the snapshot and resumes its first pending part.
After remediation, the first part wait may repeat `--retain-part '<id>=<concrete unchanged evidence>'` for unchanged answered parts.
The promise and the list of named files must match.
If a named file changed, the Lead explains why the edit leaves the part's inputs, behavior and result unchanged (see [Acceptance](accept.md)).
Each trial keeps its own file fingerprints.
For `*`, ADLC compares the files that the feature changed outside its record folder.
Retained parts refer to their original answers; changed or uncertain parts need new waits and answers.
The acceptance stage owns cleanup: complete verdicts or an explicit end with cleanup authorization precede removal of trial-created resources.

### Feature spending budget

Each feature has USD 50 when the operator's configuration file is absent.
Read `$XDG_CONFIG_HOME/adlc/budget.toml`, or `~/.config/adlc/budget.toml` when unset, on every start and status query.
The root value `feature_budget_usd` is a finite non-negative integer or TOML decimal; zero is a spending limit, and an invalid or unreadable file refuses a start.
See the [configuration procedure](configuration.md#feature-budget-on-a-workstation).
The operator owns increases: an agent asks the over-budget question instead of editing this file or changing `XDG_CONFIG_HOME` for a start.
Record that decision through the existing question and wait procedure.

Use `./adlc spend run <slug> <start options> -- <command> [args...]` for a paid command.
Use a lowercase kebab name for `--item`.
ADLC saves the reservation and writes the configured stack stop before it starts the command.
A separate launch can spend money even after admission fails.
Pass the command and each argument separately after `--`.
ADLC starts the command once, preserves its exit status and leaves the cost open for `spend end`.
If the optional Codex rule needs an update, follow [the prompt repair](setup.md#repair-the-paid-command-prompts) before launch.

For work that has no single command, use `./adlc spend start` and confirm success before execution.
Both forms record the available dollars as the stop.
The worker calculates no maximum.
All paid kinds require an eligible open `implement`, `accept`, or `resolve` run, an item name, a basis that explains the run, and explicit unit and call ceilings.
Stack kinds (`acceptance`, `proposal`, `persona`) require Account and loopback target; `instruction` requires harness and model; `external` requires an `https` non-loopback `--target` URL (with no embedded credentials, query parameters, or fragments) for direct paid calls to an external provider and starts no stack work.
For a persona run, `--harness` and `--model` can each describe the assistant.
The Account, target and spending rules still apply.
Relabeling local stack work as `instruction` or `external` grants no authority; repair the identity and follow the separate remote-action decision when applicable.
A subscription-only instruction turn with no separately metered or application work needs no paid-run record or question.
Ordinary lifecycle agent usage stays in its existing collector.

Available dollars equal configured dollars plus this feature's granted increases, less all accounted costs and the open stop across stages, resets, and replacements.
For stack runs, pass `--outside-usd` as the sum of the dollar ceilings of the models that the stack does not record, such as the assistant, persona, and judge ceilings of a persona run (0 when none); a value above the stop is a caller error, and `start` writes the stop less that sum, the stack share, to `spending.stop_file` in `.adlc/config.yml` when set so the local stack refuses each model call after its recorded cost reaches the share.
An `instruction` or `external` run writes no stack stop file and gives its tool ceilings the whole stop.
A call in progress finishes, so the cost can pass the share by that call; a refused call fails as a provider refusal does.
One paid run is open at a time: `spend end` settles it before the next start, and a second start is a caller error.
A plan phase and a paid-run report state the measured cost of the same configurations from the application's own usage records when the repository keeps them, with the source and the number of calls read; no refusal or question reads that figure.
Dollar arithmetic is exact, with no cent rounding: supplied amounts have at most 64 coefficient digits and exponent -64 through 64; precision-256 arithmetic traps rounding and refuses an inexact aggregate without a write.
New dollar fields are canonical decimal strings.
The captured `budget_at_start` records configured dollars, counted increase decision IDs, and prior accounted dollars; later configuration edits or overruns cannot invalidate a permitted start.
Historical stage authorizations remain evidence and supply no new permission.

A start with no available dollars writes no paid row and names `next (operator, paid-run)` with the run identity, ceilings, configured amount, grants, known cost, outstanding amounts, and available dollars.
The same question is owed when a run reached its stop and work remains: record its cost with `spend end`, and the next start names the question, which states the work that remains.
Open a `paid-run:` product question with “do not increase” as its default, and show it with the question tool.
After an affirmative substantive answer, `spend authorize --question Q<n> --additional-usd X --decision '<operator words>' --default-accepted false` consumes the question and binds the increase to its user decision in one save.
An answered question cannot grant again.
A refusal uses ordinary `question answer` with no spending binding, and the stage document records missing evidence when a budget increase is declined; explain or no answer keeps the question open.
The next start rechecks intervening costs and current configuration.
Other caller refusals require technical repair, not an operator decision.

If admission fails, the wrapper starts no command.
A failed save can leave a reservation on disk.
Run `./adlc status <slug>` and match the item and the `P<n>` marked `open stop` to this attempt.
If you know that no process ran and no cost accrued, use `./adlc spend end <slug> P<n> --units 0 --calls 0 --usd 0 --evidence "Confirmed no launch"`.
If the command might have run, keep the reservation open and check the execution and provider records.
A nonzero exit can still incur charges.
Do not launch the command again to determine the cost.

`spend end` may settle any unended paid row of this feature from an eligible open stage.
Retain cost evidence with `--evidence`; omit an unobserved meter or repeat `--unknown <meter>` to record a known lower bound that remains incomplete.
Dollars count at the reported cost: a refused request at what the provider charged, and an unrecorded cost at its known part, named as unknown.
Record overruns without clipping, including excess calls; an overrun is accounting evidence and does not erase behavioral evidence.
Name an unrecorded cost as unknown; do not claim it is zero.
Current-stage unended rows, including replacement lineage, block completion; abandoned earlier-stage rows retain their charge without blocking a later stage.
Status and briefs show current totals; the timeline retains runs, grants, and captured authority without reading mutable configuration.

## Read at

The brief parses this table: a stage without a row does not read this file.

| Operation | Sections |
| --- | --- |
| implement | Feature spending budget |
| accept | Feature spending budget |
| resolve | Feature spending budget |
