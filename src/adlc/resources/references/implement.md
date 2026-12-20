---
id: implement
title: Implement the plan
description: ADLC implement — implement the approved plan phase by phase, report automated checks with exact counts, and write the operator note. Minimal changes, deviations recorded.
security_gate: false
---

# implement — Implement the plan

Purpose: execute the approved plan, phase by phase, with passing static and record checks and final tests pending.

Inputs

- Feature slug: `{{feature_slug}}` — workspace `<features_dir>/{{feature_slug}}/`.
- Target: `{{target}}` — the plan path, optionally with a phase range to continue from. Default: `documents.plan`, continuing after the last phase recorded in the state history. The approved plan directs the work; the authoritative specifications (`documents.spec` and `.adlc/config.yml` `paths.specifications`) and the accepted amendments constrain it.

Read the prior critic reports listed in the brief for `Author fixes`.
Apply `Fix:` corrections and record applied, deferred, or declined with a reason for every `Note:` addressed to this stage in its ordinary document.
Notes do not create requirements or approvals; the existing route keeps optional concerns from starting another resolve cycle.

Execution rules

- In Lead mode, the same author runs each selected author stage and follows the derived next action after its completion commit.
  The per-assignment dispatch, worker-report, and new-session instructions below apply to coordinator mode.
  A direct-route Lead implementation with no phase inventory keeps that shape; it creates no phase rows merely to support recovery.
  For planned phases, retain each phase's start, end, verification, completion, and separate commit.
  When the context check requires replacement, save a checkpoint and reconcile ownership through `./adlc lead resume {{feature_slug}}`; a new session does not repeat a completed phase.
  Before dispatch or an operator wait, persist HEAD, the pending action, decision references, and child references through the Lead commands or question hook.
  After interruption or compaction, run `lead resume` before editing; follow its wait or collection command for an existing child.
  A sequential coding delegate supplies only the requested edits and summary, because the Lead owns stage and record transitions and the Git index.
  While that child can write, the Lead leaves the worktree and index to it; uncertain exit keeps that ownership pending.
  Collect and inspect the bound result, reconcile partial edits, then accept it once before more coding.
  The Lead verifies the accepted edits and completes the implementation; delegate acceptance alone completes no phase.
  A required critic runs through `critic launch`, and the Lead imports its report with `child accept` rather than assigning a new stage owner.
  See `commands.md`, "Default Lead ownership", for the commands and terminal-loss recovery.
- Apply the plan review's remaining `Fix:` items in `## Author fixes` to the plan and code they name; decide `Note:` items addressed to implement.
- Before writing code, read and apply `.adlc/local/share/adlc/references/simplicity.md` so design choices meet the shared simplicity criteria while they are made (the `simplicity-criteria` rule).
- Follow the plan's phase order; each implement run covers one phase and ends in its own completion commit.
  One worker takes the pending phases up to the next branch or issue precondition, for every complexity and risk, because a new session per phase read the instructions and records again and did not know the code the earlier session wrote.
  An open question, or a workflow stop between implement runs, keeps the assignment at one phase.
  That worker completes each phase's run, static verification, finish, and commit before opening the next implement run in the same session.
  At `phase end` of a phase that is not the last of its assignment, `./adlc phase end` reads this session's log and prints its context check, saved on the run: `continue` when the latest context in use plus the largest phase growth of this session fits the limit, else `hand-off`.
  A hand-off makes this phase the last of the assignment, so it owes the derived run below before `finish`, and the next session never tests this session's change.
  After each phase commit, follow the next step that `./adlc commit` prints: begin the next phase in this session, or report `worker_done` now after a hand-off or the last assigned phase.
  The worker reports once and starts no critic or successor stage.
  Each phase ends in its completion commit after `./adlc verify {{feature_slug}}` runs static and record checks.
  The last phase of the frozen inventory without a `done` implement entry, and the last phase of the saved assignment, also run `./adlc verify {{feature_slug}} --debug`, the derived cases of the change since the merge base with the feature's selected origin branch, which covers every earlier phase.
  An earlier phase of a multi-phase assignment runs none; `finish` prints the phase at which the run is owed, and a one-phase assignment runs at its phase.
  The derived run executes changed tests and applicable smoke cases and source audits to completion; configured safe paths with established absence of Python readers add no unrelated Python work (`commands.md`, "Verification checks").
  It runs no other reader of the change and has no time limit.
  `finish` refuses the owing phase without a derived run of the current tree whose required selection completed, or with a failed case that no valid base proof matches, because implement phases that ran no test left their broken tests to a later stage: one resolve found 4 failing cases and spent 0:33:40 on them.
  When the derived selection is empty, unresolved, or whole-tier, `finish` requires no derived run and prints that the delivery check owns those suites; named cases stay available for the phase's changed tests.
  Final selected tests remain pending until merge preparation after close, because a whole suite at each phase repeated unchanged cases after repairs; the derived run is bounded and retains valid outcomes.
  Other debugging runs named cases or modules through `./adlc verify {{feature_slug}} --debug <selection> ...`, and a stage worker's other ordinary-tier pytest start runs as that call; `references/commands.md`, section "Verification checks", owns the derived run, the finish check, the selection forms, and the pytest argument contract.
  No stage invokes a whole suite or `./adlc verify --full` automatically.
  The delivery check of merge preparation runs the changed tests, the bounded selection, and applicable smoke cases, and defers a suite with a path that no rule can read to the batch run of `./adlc regression` after delivery, while that suite still runs the readers of its other paths; only an unresolved baseline or target needs its missing input repaired.
  Configured safe paths with established absence of Python readers add no unrelated Python smoke or global source-audit cases and skip lock admission when preparation finds no required pytest work or applicable final command check.
- On a record with a frozen phase inventory, only an `implement` entry whose verdict is `done` satisfies an obligation.
- When a phase cannot pass its checks and has diagnostic reports or evidence to commit on the branch, finish with `--verdict failed` (after `./adlc phase end` when a phase interval opened, or before `phase start` when failing before edits) and commit the selected files with `./adlc commit`, leaving unrelated edits untouched.
  Use `--verdict failed` instead of leaving the run open for a reset or using `--verdict blocked`: a reset discards uncommitted diagnostic evidence (`AD-405`), and `--verdict blocked` holds dispatch on an operator `stop-or-resume` question.
  `--verdict failed` keeps the phase pending on planned and unplanned records alike, authorizes no `code-review` or `close`, requires no derived test run, and opens no operator hold.
  In a multi-phase assignment, `./adlc commit` after a `failed` phase prints the immediate `worker_done` step instead of beginning the next phase, and a later `implement` run targets the pending phase on top of the committed evidence.
- A model-output evaluation that does not pass every clause of its pass rule asks no operator question: record the result in the operator note and finish the phase as `done`.
  `code-review` criterion 5(d) turns the recorded result into a finding, which the stops entry decides like any other finding.
  The reason: a failed-clause question on an ADLC instruction evaluation caused most of one feature's 8.5-hour operator wait.
- When a phase fails any other check that its plan declares, ask the operator before `finish` and keep the run open: `./adlc question add {{feature_slug}} '<the failed check and its evidence>' --class engineering-structural --default '<accept the phase as done with the failed check>'`, then one native question under the `risk-acceptance` key that states the failed check and its evidence, written as [question-writing.md](question-writing.md) states ([Operator questions](commands.md#operator-questions)).
  Record an acceptance with `./adlc question answer {{feature_slug}} <Q> --by user --default-accepted true` and the operator's own words; then state the failed check in the operator note and run `finish --verdict done` with the decision ID in `--notes`, in the same run.
  The same worker finishes because a later worker started only to write `done` cost one worker start and one stage reset.
  Record a refusal or a postponement with `--default-accepted false` and the operator's words, and follow the existing failure path: `finish --verdict blocked` with the reason.
  An explanation request or no answer records nothing: the question stays open.
  This rule does not apply to a failed derived test run: `finish` still refuses it, as stated above.
  If the failed check that the plan declares disproves a premise of a plan decision, stop the work that depends on it and ask at once with the proposed change as the default, then record whether the operator chose that default and apply and verify the chosen change in the same run before `finish`, with the failed check, deviation, and decision ID in the operator note, or follow the blocked path above for refusal or postponement.
- Open each phase's `phase` row with `./adlc phase start {{feature_slug}} <phase-id>` before its first edit.
  Close it with `./adlc phase end {{feature_slug}} <phase-id>` when that phase's code and tests are written (`p2-phases`).
  Then run static and record verification, run the derived cases with `./adlc verify {{feature_slug}} --debug` when the phase owes the run, cite the run numbers in the operator note, finish, and make the completion commit.
  Verification and the derived run remain inside the implementation run and outside the completed phase interval, so the phase records code and test writing at the existing boundary; a debug or base run after `phase end` records the phase that this run closed last.
  The generated brief supplies these commands in order.
  For a planned run, use the plan's exact phase identifiers from this run's persisted target.
  A run that targets a subset claims at `finish` only the phases it opened and closed.
  For implementation without a plan target, the brief suggests an accepted feature-local identifier without creating a plan or frozen inventory.
  You may choose `ph<number>-<meaningful-kebab-name>`: a positive number with no leading zero, lowercase letter or digit name segments separated by hyphens, no empty segment, and at most 64 characters in total.
  Use the same chosen identifier in `phase start`, `phase end`, the operator note, and `finish --phases`.
  `phase end` takes an optional `--notes '<one sentence on what the phase delivered>'`, kept on the phase row.
- If a file or path the plan references does not exist, choose the location its neighbours imply and record the choice as an `engineering-local` decision naming what you chose and why; a location that meets a structural trigger is asked instead.
- If the plan conflicts with an authoritative specification or an accepted amendment, STOP and ask: that is a `product` question, and choosing silently would change what the product does.
  The same applies when the work shows a changed rule of the product that the specification does not hold (`specification.md`, step 4, question 1): ask one `product` question that names the rule, and write no amendment and no code that changes the rule before the answer.
- When the work shows a sign of a design decision that the specification answered "no" (`specification.md`, step 4, question 2), stop writing code and run `./adlc design-decision {{feature_slug}} '<the design decision>'`.
  The command records the answer "yes" and recalculates the route; follow the successor that `./adlc next {{feature_slug}}` reports, and resume implementation when that route's prerequisites complete, because a design decision gets its plan and the reviews included in its route before more code.
  Close the open phase row with `./adlc phase end`, and finish with `--verdict blocked`, `--phases` of that phase, and the design decision in `--notes`; the blocked phase stays pending.
  When the command prints `selected route retained:` or `operator choice is effective`, the route gains no stage: continue the run.
- If you must deviate from the plan, record the deviation and its reason in the operator note; do not rewrite the plan's decisions to match the code.
- Apply `record-routing` and `continuous-documentation` to discoveries verified against current code or tests.
  When an invariant, trap, or owner responsibility warrants a documentation correction, put the fact and its verifying code or test reference in the existing owning document, including the relevant catalog entry when one exists.
  Put a rule for future work in the agent instructions or owning skill, with its rationale in the configured decision log when applicable.
  Keep feature-local shipped details in the operator note.
  This uses existing documentation duties: it requires no new catalog, record field, observation kind, check, or approval.
  `./adlc observe` still records process friction, not repository facts; its kinds and its exclusion of the agent's own path or search mistake stay unchanged.
- A planned ADLC instruction evaluation declares no `Precondition: operator approval`: the evaluation size that the plan (or the specification, without a plan) states is its authorization, and a run past that size is not authorized.
  A separately metered run starts with the available dollars as its stop; a subscription-only instruction turn with no application work needs no paid-run record.
- A phase that needs a person, unmerged work, or spending beyond the feature budget declares `Precondition:` directly after its estimate.
  Use `Precondition: branch <name> merged`, `Precondition: issue <KEY> done`, or `Precondition: operator approval`; state the reason, decision, and required action in Scope.
  A branch or issue precondition ends the assignment before its phase, because the coordinator checks that external work before it dispatches the phase; an operator precondition stays inside the assignment, because operator approval belongs to the worker through the existing question, its display, and the user decision before that phase's `phase start`.
  Paid work within the feature budget needs no plan-declared spending stop; only a needed increase opens the paid-run question ([Feature spending budget](commands.md#feature-spending-budget)).
  Reuse the latest substantive phase answer on resume, including changed scope, because default-only reuse discarded the answer and repeated approval questions.
  Record `phase_action: proceed` with true default acceptance for the proposed scope, or `complete-changed` with false for directed completion of changed scope.
  An existing answer with no action is normalized only after reading its words, through `decide --phase-answer <D-id> --phase-action <action>`; cite the ID, words, and action in the operator note.
  Restore scope documentation lost by reset and document omitted evidence; a documentation-only completion still opens and closes its authorized phase interval.
  A substantive stop records `block` with false default acceptance and finishes blocked with the target and reason without a phase interval.
  Run static and record checks, report unperformed tests as pending, commit, and report the successfully recorded block as a completed reporting task.
  The blocked target ends the assignment and satisfies no phase obligation; the coordinator holds it for one stop-or-resume question, and only a later substantive phase answer can release it.
  Keep unanswered or clarified questions open; a refusal alone grants no changed-completion permission.
  Checks outside the operator's scope change remain required.
  When new work creates an interrupt, open the existing question, stop dependent work, and let the coordinator reassess the remaining scope.
- Respect every approval stop the plan declares, and the holds the effective workflow states: stop and report at each one (the `approval-stops` rule).
  A plan-declared approval stop inside the open run is a recorded `product` question, because no completion marks that the run reached its stop: run `./adlc question add {{feature_slug}} 'approval: continue the implement run past its approval stop: <stop>' --class product --default stop`, show it with the question tool, and record the operator's answer with `./adlc question answer {{feature_slug}} <Q> --by user --decision '<the answer>' --default-accepted true|false`.
  After `go` the **same** run continues with no `begin` and no completion; after `stop`, finish the run as blocked with the reason.
  `./adlc approve` records only a completion's approval and refuses inside an open run.
- Apply `SKILL.md` (`scope-discipline`) and `references/simplicity.md` ("Necessity proof") while implementing, and record each nearby fix with its reason in `operator-note.md`.
- For a limit, threshold, or target that implementation needs and the specification leaves unset, cite the measured data, chosen value, and how the data supports it in the operator note.
  Without measured support, record the value and its reason through `./adlc decide {{feature_slug}} --question 'unmeasured implementation value: <name>' --decision '<value>; not measured; <reason>'`, with the actor and class that `question-policy` requires, and cite its decision ID in the operator note.
  The end report reads that question prefix so the operator can see values chosen without measurements; a count of decisions hid these choices.
  This records an implementation choice, not a new product requirement or approval policy; additional specification values still follow `specification.md`, step 4.
- Use prepared local turns for changed ADLC choices and representative real before-and-after cases for product prompts under `spec-review.md`, criterion 10.
  Copy the cases and criteria of `## Evaluation cases` in the specification into the evaluation files without a change of meaning, and add none.
  When the work needs a case that the specification lacks, add it to the specification first, under "Changes after agreement" with its reason, and then to the evaluation files.
  The reason: a criterion written by a later stage was never judged by the operator.
  Apply [ADLC evaluation evidence](spec-review.md#adlc-evaluation-evidence) before adding artifacts and after a hook refusal;
  put the evaluation result in the operator note and refer to `evidence.md` for its details.
  Record unusable evidence through the model-output failure path above.

Deliverables

- Code changes per the plan, including any database migration in the same change as the code that needs it.
- Operator note at `<features_dir>/{{feature_slug}}/operator-note.md` recording:
  what shipped, migrations and deployment prerequisites, decisions and deviations, verification results, and any project-required impact lines configured in `.adlc/config.yml` `operator_note.required_lines` (and `.adlc/rules/implement.md` when present).
  Record the path in `documents.operator_note`.
- If the plan names spec or contract updates, apply exactly the sections it names.

Verification (run and report exact counts for each)

- Follow the project's formatting and local-service prerequisites (see `.adlc/rules/implement.md` when present) before verification.
- Write the tests and command runs for the plan's behavior checks by [tests.md](tests.md), and join the tests to the final selected check; the operator note cites the derived run and every other debug or base run by number, with its invocation and exit status.
- A failure called pre-existing needs a valid base proof that matches it, else it is yours (the `verify-dont-trust` rule).
  Cite the base run that the derived run's label names.
  Implement and resolve use the same proof-validity and failure-identity decision; unrelated main changes keep proof when historical tree and reader checks establish unchanged relevant inputs.
  When the label names no valid proof, run the printed `./adlc verify {{feature_slug}} --debug --base <node-id> ...` once; `finish` then reads the new proof without another derived run.
  Without the recorded proof, one feature reproduced one base failure in four stages, by four methods, and none was a recorded run.
- Migrations: verify reversibility against the local development database and test migrations on a database holding rows when required by project rules.
- For a paid evaluation or acceptance command, use `./adlc spend run <slug> <start options> -- <command> [args...]` so a refused start prevents execution.
  Record the cost with `./adlc spend end` as described in [Feature spending budget](commands.md#feature-spending-budget).
  Only an open `implement`, `accept`, or `resolve` stage may spend.
  Record exact pass/fail counts and spent amounts in the operator note; a failing suite is a finding for the next `resolve` cycle, never a silent skip.

Definition of done

- Every plan item in scope is implemented and testable. Static checks pass; the phase's derived run passed, each of its failed cases matches a valid base proof that the operator note cites by run number, or `finish` printed why no derived run is required. The operator note is written and accurate.

Next → the agent runs `code-review` after all phases pass verification.
After phase end and static verification, run the completion command the brief printed with the phase ids this run delivered.
Then complete the required post-finish actions and make the completion commit.
A second `implement` run for phases a resolve cycle added is an ordinary later entry with its own `phases`.
