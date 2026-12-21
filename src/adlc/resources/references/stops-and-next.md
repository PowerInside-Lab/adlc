# The stop catalog and the next stage

This reference owns the stops of the lifecycle, the derivation of the next stage, and the evidence of a skipped or closed review.

## Stop catalog

`--route` selects stages on `workflow` and `orca start`; `--reviews` remains its input alias.
`--critic` selects ordered reviewer harnesses on `workflow`, `runners`, and `orca start`; `--review` remains its input alias.
Equivalent normalized alias pairs are accepted, and conflicts refuse during parsing before command effects in either flag order.
A matching route pair that contains literal `secured` keeps its classification requirement.
Critics remain stored under `runners.review` and do not change author selection.
`workflow --critic` can run without a route argument.
`start-only` asks for direction and confirmation, with no trial or object/merge approval.
Its ordinary finding decisions follow `no-stops`; product and security questions still reach the operator.
A substantive direction answer satisfies confirmation, as for the other presets.

This catalog is the only description of the lifecycle's stops.
`references/stops.yml` holds the values: the flow, the objects, the `route` entries — `doc-only`, `direct`, `plan`, `plan-reviewed`, `spec-reviewed`, `all-reviews` — and the `stops` entries — `every-stop`, `start-and-end`, `start-only`, `end-only`, `no-stops`.
An entry is a named set of values with no behaviour of its own: a route entry names the stages that follow the specification; a stops entry names the direction check, the confirmation, the trial, the objects the operator approves, and the finding-decision and question thresholds.
The record's `workflow` key names one entry of each; `""` reads as `all-reviews` and `every-stop`, the fullest values, until the specification's completion calculates both parts.
`references/workflow.md` owns the calculation: its two ordered tables, the necessary text judgments and their fail-safe defaults; `specification.md`, step 4, owns the two route answers that the route table reads.
Optional repository `workflow.route` and `workflow.stops` supply defaults after explicit feature choices and before calculation.
Boolean `workflow.unattended_merge` selects unattended automatic stops below high risk, and also at high risk on unprotected branches other than the repository default branch (`origin/HEAD`), with no effect on fixed stops.
The brief explains each part's source from the existing workflow decision rows.
Defaults create no operator answer or approval.
At specification completion and a later risk correction, the transition into high risk promotes `no-stops` to `end-only` and `start-only` to `start-and-end`, including an explicit choice made before that classification, unless `workflow.unattended_merge: true` and the feature targets an unprotected non-default branch.
An explicit stops choice made while risk is already high remains effective.
Outside that transition, startup and recalculation at high risk promote only non-user-explicit choices.
Both fixed parts skip all workflow judgments; complexity and route-answer validation remain independent.
`./adlc workflow <slug> --route <entry> --stops <entry>` changes either part; `./adlc status <slug>`, the brief, and the coordinator print the effective block: the workflow, its stages, its approvals, every override, and the next stage.
Selecting a calculated value also records an explicit choice, so a later recommendation cannot replace it.
Repeating an already explicit, unchanged choice remains a no-op refusal.

**The direction check and the confirmation.** `every-stop`, `start-and-end`, and `start-only` have both.
The direction check runs at the start of the specification, before anything is written, and shows the feature outcome first, then one to three questions, then one line with the risk class, the complexity, and the workflow; an engineering question reaches it only when its default would change the design (`specification.md`).
Its answer confirms the values, so the completion applies them without a question.
The confirmation opens at the specification's completion as a `human-wait` with `reason: confirmation` only when no direction check of that specification answered first: the specification author presents the complexity, the route entry, and the stops entry, each with its reason and effect, and records the answer with `./adlc confirm`; `begin` refuses every stage until then.
A run the completion moves into an entry with the direction check asks it inside that confirmation, before `./adlc confirm`.
In `end-only` and `no-stops` the values apply without a question, and the end report lists them.

**Approvals by object.** An approval opens when a completion ends an object the stops entry approves: the next stage belongs to another object, or to none.

| Approval | Subject | Opens | Presenter | Answers and effect |
| --- | --- | --- | --- | --- |
| `specification` | The feature specification | After the specification's last critic reports clean or its resolve closes the findings; after the specification itself when the route entry runs no critic | The worker that finished, in its terminal | `go` records the approval; `stop` records the reason and holds the feature; `explain` repairs missing context and keeps the approval owed |
| `plan` | The plan | After the plan's last critic, before `implement` | The same | The same |
| `merge` | Delivery of the feature into the named repository and target branch, with its authorized pushes and Linear completion | After `close` and its commit, before the merge check | The Lead or close worker (`close.md`) | `./adlc approve <slug> --object merge --prepared <proposal-id> --answer go --summary "<delivery summary>"` saves authority in the local Git delivery ref (even while temporarily ineligible), and `./adlc merge <slug>` checks and delivers while preserving `go` across technical repairs, conflicts, failed checks, regression changes, and upgrades; `stop --reason` suspends even unattended delivery until explicitly replaced; `explain` keeps the decision pending |

The code has no approval of its own: where the stops entry runs the trial and the stages include `implement`, the operator's accepted trial is the code approval and no second question follows it (`accept.md`); a run without the trial opens no code approval, and `close` requires an accepted trial only when the trial runs.
A stops entry that names `code` as an approval is refused at load.
A security critic is added by the risk class, never by an entry: at high risk, `plan-security-review` runs when the route entry runs `plan`, and `code-security-review` when it runs `implement`; no entry lists or removes one.

**Decisions inside a stage.** The operator decides findings that the stops entry's `finding_decisions` reserves by severity, class or threshold for deferral or rejection.
An empty threshold reserves no decision on that basis.
For decisions assigned to the author, `default` records the author's judgment under `resolve.md`.
A question reaches the operator when its class is in `questions.ask_classes`; `security` is in every entry and every override, and a file or override without it is refused.
A legacy `secured` route entry adds `Medium` to a stops entry that reserves finding decisions by severity.
A plan-declared approval stop inside an open run is a recorded `product` question, because no completion marks that the run reached its stop: `./adlc question add <slug> 'approval: continue the <stage> run past its approval stop: <stop>' --class product --default stop`, shown with the question tool and answered with `./adlc question answer <slug> <Q> --by user --decision '<the answer>' --default-accepted true|false`.
After `go` the same run continues; after `stop` the worker finishes the run as blocked.
`./adlc approve` records only the approval that a completion owes, and refuses inside an open run.

**The stops no entry removes.** Every stops entry, `no-stops` included, still waits at four stops, and the retrospective's end report lists each that occurred:

- a security or product question, because both classes are in every entry's `questions.ask_classes`;
- a read point the operator set with `./adlc hold` or `./adlc stops`;
- an approval stop the plan declares, such as a paid acceptance run;
- the feedback decision at `close`, when a comment ADLC did not post needs the operator's decision (`close.md`).

A run that cannot continue stops and never merges: a worker with no concrete next step after two failed repairs, whose block only a decision of the closed operator list removes, opens that question with `./adlc question add`, which binds it to the worker's assignment, and shows it in its own terminal; `plan` then answers `await`, and no reset or new attempt starts for it. A worker whose block no decision of the operator removes reports `worker_done --outcome failed` with the blocked check. In `no-stops` a failed merge verification or a review that stays open stops the delivery.
The coordinator resets the stage after a failed report that names no bound question, and after the last attempt of its chain it holds the feature and reports to the operator in its own terminal, so a stopped run is never silent.

**The model-switch wait** is the runtime limit of manual execution: a completion whose next stage the finishing runtime cannot serve opens it and prints the command to run; it is not an approval, and neither a driven worker nor a completion in an Orca terminal opens it: the driver makes that hop (`coordinator-contract.md`).

**Read points.** `hold_after` (a completed stage) and `hold_before` (a derived next stage) in the feature's `stops` override stop the lifecycle with nothing to approve; the brief and `status` label them "read point: nothing to approve".
`./adlc hold <slug>` adds one before the derived next stage.

**Feature overrides.** Use `./adlc stops <slug> <options>` to change one feature's thresholds or read points, and `./adlc status <slug>` to see the effective values.
Running `stops` with no options refuses the command; it does not display or reset settings.

| Option | Meaning | Value | Key |
| --- | --- | --- | --- |
| `--hold-after` | Read point after a listed stage completes. | Comma-separated stage IDs | `hold_after` |
| `--hold-before` | Read point when the next stage is listed. | Comma-separated stage IDs | `hold_before` |
| `--ask-severity` | Ask the operator to confirm finding decisions for findings with a listed severity. | Comma-separated severities | `finding_decisions.ask_severity` |
| `--ask-classes` | Ask the operator to confirm finding decisions for findings with a listed class. | Comma-separated decision classes | `finding_decisions.ask_classes` |
| `--ask-on-defer-or-reject-from` | Ask before deferring or rejecting a finding at this severity or higher. | One severity | `finding_decisions.ask_on_defer_or_reject_from` |
| `--ask-question-classes` | Select the decision classes whose questions reach the operator; `security` is required. | Comma-separated decision classes | `questions.ask_classes` |

Accepted values use these exact spellings:

- Stage IDs: `specification`, `spec-review`, `plan`, `plan-review`, `plan-security-review`, `implement`, `code-review`, `code-security-review`, `accept`, `resolve`, `close`.
- Severities, from lowest to highest: `Low`, `Medium`, `High`, `Blocking`.
- Decision classes: `product`, `security`, `engineering-structural`, `engineering-local`.

Each supplied option replaces that setting; omitted options keep their existing override or continue to use the stops entry's value.
For a list option, an empty string sets an empty list, such as `--hold-after ''`.
The severity threshold takes one severity and cannot be empty.
A feature override is recorded as a decision and affects only that feature; the command and the resolve cycle read the same values, so a setting cannot change for one reader alone.
`hold_after` names the completed stage, while `hold_before` names its derived successor: holding before planning would also stop after specification review, which a read point after the specification does not require.
Each structural trigger is a checkable property of the change, not a judgment of importance; a question matching none is engineering-local and the agent answers and reports it.
The override does not remove a plan-declared approval stop, the merge approval, or a manual model-switch wait; the question policy and security classification still apply.

## Deriving `next`

`references/stops.yml` owns stage order, object authors and critics, and high-risk security critics.
Every reader (`next`, `begin next`, brief, `status`, timeline, completions, driver) uses `timeline.derive_next_stage`, which reads the state file in this order:

0. A dropped specification (`status: closed`, last history entry `specification` with verdict `dropped`) has no successor.
   `next` reports `none (dropped)`; `begin next` refuses before opening a run, preserving the user's decision not to build.
1. An open review — a review entry whose `findings` list is non-empty and whose last non-`record` resolution pass is missing or `partial`.
   For the object of the latest open review, the next critic of that object that has not run since its last critic, when one applies at the feature's risk — a phased critic only for the phases still due for it; otherwise `resolve` once for every open review of that object.
   When every remaining finding of the covered reviews has a standing stop (`--blocked`, or `--operator-question` while the operator has not answered), that resolve is a disposition: it presents the stops' decisions or pending questions and records the operator's own answers, and it works no finding; the `plan` answer names the waiting question (`resolve (disposition: operator's question Q3 about F1 in code-review)`).
   The pass that records an answer to a finding's question is `all-closed` for "accept the result", `respecify` for "change the requirement", and `partial --remaining` for "continue with a repair", which makes the next stage an ordinary resolve.
   Open findings alone never repeat a critic; `begin` refuses an explicit repeat over that critic's own open findings.
   A `revised` resolve pass returns to the object's first critic.
   For code, each phase in the resolved review stays due for every applicable code critic until that critic runs after the pass.
   A `respecify` pass returns to re-specification before the phase rules below (`specification.md`, "Re-specifying an existing workspace").
   It ends the delivery cycle; once re-specification starts, the earlier implementations and frozen inventory no longer select stages.
2. A route that runs `plan` on a record with no `plan` entry, while a phase of rule 3 or rule 5 is pending: `plan`, also after a code review, because a later answer of the design-decision question gets its plan and only the reviews included in its route before more code ([Later answers](workflow.md#later-answers)).
3. A phase some resolution pass added (`phases_added`) that no successful implementation satisfies: `implement` for those phases.
4. An implemented phase whose latest successful implementation has no later closed `code-review` entry, or at high risk no later closed `code-security-review` entry: that review, scoped to those phases, with the general review first.
5. A required inventory phase that no successful implementation satisfies: `implement` for those pending phases in plan order.
   Without an inventory, phases named by implement entries are required.
   `blocked` satisfies no phase; with an inventory, only `done` does.
6. Otherwise the next stage in the flow after the state file's `stage` that applies at its `risk`.
   When the record runs the trial (`accept`), `close` requires an `accepted` trial after the latest code work, code reviews, and finding resolutions.
   A trial that reported defects returns to `accept` after a bounded fix in resolve; the code is approved only when a new trial accepts the result.
   Direct `begin close` and its completion check the same acceptance prerequisite.

An implementation candidate needs a completed plan review or an effective acceptance under "Accepted review skips" below.
A code review after the latest plan also satisfies it on a record with no plan-review skip decision: the `plan-reviewed` route once ran its plan to the code review without a plan review, and such a feature keeps its route when a resolve adds a phase.
A plan written after the code review still needs its review, and a lapsed skip still needs the review after a risk rise.
Without any of these, `next` returns `plan-review`, including when pending or remediation phases produced the candidate.
Direct `begin implement` enforces the same prerequisite.
A `blocked` completion does not: an answer can add plan review during the run.
High-risk security prerequisites cover only objects in the route entry; `direct` requires code-security review, not plan-security review.

## Accepted review skips

The user records a review skip with `./adlc decide <slug> --risk-acceptance <review-stage> --decision <reason> --by user`.
The command stores the fixed question `risk acceptance: skip <review-stage>`, the class `security`, and a non-empty reason.
The validator requires that class so an ordinary coordination answer cannot authorize a skipped review or verification.
One accepted-skip parser serves the writer, the validator, and stage derivation; a second free-text form could mean the same thing but allow a different stage transition.

At low risk, the user can accept skipping `plan-review`.
The usual plan approval still applies, and open findings still need finding decisions before implementation.
A later risk increase leaves the decision readable but makes this skip ineffective.
The existing `plan-security-review` and `code-security-review` acceptances retain their security meaning and require the user's written residual-risk acceptance.

Records closed before the merge ran the reach verification can hold the operator's risk acceptance of a merge without the former full run.
The validator still accepts that stored decision, because closed records are never rewritten; no command reads it, and `./adlc decide` refuses a new one in either form, because the reach verification has no skip.
A failed merge verification is repaired on the feature branch (`close.md`, step 3).

A feature that skipped plan review can still cancel or transfer an unimplemented phase during a later code-review resolve cycle.
That action records the user's decision against the review being resolved; it needs no extra plan review solely to remove the phase.

## Review closure evidence

New critic completions always record `closure_findings: []`, or the original IDs whose checks still block the required result.
Key presence selects the closure-first contract for completion and later validation; earlier reports remain historical and need no rewrite.
Use `Review context`, `Earlier finding checks`, `Findings`, `Author fixes`, `Verdict`, and `Simplicity result` from the shared template.
The context table states each reviewed scope, derived round, and `first` or `returning` examination.
The closure table records the original ID and report, exact prior decision, result, evidence, yes/no blocking state, and scope.
`remaining-defect` requires `yes`; `verified-fix` and `retained-decision` require `no`.
Completion checks the earlier-finding rows (ids, preceding-round coverage, result, evidence, and blocking status), the reviewed `Scope:` of each finding when the report covers several scopes, the `Evidence:` and `Nonblocking:` words of each note, and the verdict against the findings and the derived simplicity result; the reviewer establishes whether the evidence proves the result.
A failed closure opens the existing resolve cycle without consuming a new finding ID.
