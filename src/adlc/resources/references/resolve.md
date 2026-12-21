---
id: resolve
title: Resolve review findings (the resolve cycle)
description: "ADLC resolve — the resolve cycle that runs after every review: decide each finding by the feature's workflow, applying what the agent owns and confirming what the stops entry reserves, then remediate, verify the relevant automated checks, and re-apply the originating review criteria."
security_gate: false
---

# resolve — Resolve review findings (the resolve cycle)

Purpose: resolve the findings of one or more reviews.
`resolve` is not a position in the lifecycle; it is the author's return after an object's critics, on the author's harness: once the object's last applicable critic has reported, one cycle decides every open finding of that object (plan-review with plan-security-review at high risk; code-review with code-security-review at high risk), as `references/commands.md`, "Deriving `next`", states.
A specification, plan, or code resolve continues the saved author conversation of the reviewed object once per resolve, because that conversation holds the context in which the object was written.
It uses the author's open terminal at its own eligible model and effort, or resumes the exact saved conversation in a new terminal at the selected resolve model and effort when the harness supports it.
The coordinator reports the concrete reason and starts a fresh worker when the saved identity is missing or invalid, its exact log is unavailable, the selected harness differs or is excluded, resumption is unsupported, the open model or effort is ineligible, context capacity is insufficient, or that continuation was already attempted before a reset.
A possibly active writer or uncertain ownership keeps the existing recovery hold; it permits no second editor.
Specification and plan resolves keep their ordinary document inputs.
Either way, the code resolve's brief is narrow: the review reports, the feature's code change since its merge base with the changed files, and the specification, the plan, or the operator note only for a finding that cites one.
A resolve's record is a **pass** nested under each review it covered, never a history row of its own.

Inputs

- Feature slug: `{{feature_slug}}` — workspace `<features_dir>/{{feature_slug}}/`.
- Target: `{{target}}` — the reviews to resolve, by stage id or, when a stage repeats, by review report path. Default: every open review (a review entry whose `findings` list is non-empty and whose last non-`record` pass is missing or `partial`).

Method

1. **Read the evidence, decide each finding by the workflow, then report.** Read the effective finding-decision rules and structural triggers printed in the brief (`references/stops.yml` remains the command's owner, with workspace `stops` overrides).
   Before presenting a default or asking, read each relevant finding and enough supporting material to explain its behavior, consequences, and any earlier decision that changes the choice.
   Read [question-writing.md](question-writing.md) in full, and apply it and [Operator questions](commands.md#operator-questions) to the question itself; the brief's compact titles point to evidence, but asking from titles alone made the operator reconstruct facts the worker had not read.
   For decisions the workflow assigns to you across specification, plan, and code resolves, apply `SKILL.md` (`scope-discipline`), [Simplicity](simplicity.md#necessity-proof), and `references/security-severity.md` ("Loop rules") to the whole proposal or combined change.
   You can accept a defect and decline the proposed mechanism, or reject an unnecessary or speculative finding in its decision row with the reason (creating no follow-up issue by default).
   When new evidence warrants revisiting an operator decision or agreed scope constraint, raise it through a bound question or `respecify` instead of layering workarounds.
   Record your decision as `default` only where the workflow permits that decision, and keep the classified security action and any required operator acceptance in force.
   For an `F` or `K` finding titled `What will fail:` after its severity word, record a plan change, a cited decision, or a check with its command and output; if the specification requires the failing behavior, or the author has no repair left and only the operator can decide, use the applicable bound question below or the question of step 1a before, and in place of, any ordinary dialog for the finding.
   Collect the rest — a finding whose severity is in `ask_severity`, one whose stated `Class:` is in `ask_classes`, and any defer or reject at or above `ask_on_defer_or_reject_from` — and decide each separately.
   For each ordinary reserved finding, show one native dialog and record its substantive answer before the next finding; the question hook records each display and answer as its own wait.
   A batch-wide dialog combines independent decisions, which can hide the next question.
   Clarification or an empty response keeps that same decision pending.
   Keep the complete finding inventory and applied defaults in the review report; each dialog states only its decision and consequence.
   `start-and-end`, `end-only`, and `no-stops` reserve no general finding decisions.
   Three kinds of finding need their own bound question at every stops entry, because their decision is not the agent's:
   - a finding with `Scope revision: addition`, class `product` for an `F` or `K` finding and `security` for an `S` finding, with the default "do not add", because reviews added limits and guards that no request contained and resolve applied 83% of 532 findings by default;
     the question for an `S` addition states its attacker, impact, and action, so a "do not add" answer is the user's written acceptance with the residual risk stated;
   - a finding with `Scope revision: wrong-requirement`, class `product`, with the reviewer's proposal as the default, because only the operator changes the approved scope;
   - with any `spec_amendments` entry, each `product` finding in `spec-review`, class `product`, which keeps changes to authoritative product behavior with the operator, including findings whose evidence cites only the feature specification or an amendment ID.
   Before presenting it, use `question add --class <its class>` with identity `Decision for <finding-id> in <review-path>` and the default above, or reuse that pending question.
   Then show it with the question tool.
   Complete a different decision's substantive answer procedure first.
   Record its substantive answer with `question answer --by user --review <review-path>` and cite the resulting user decision ID in the report's decision cell.
   A default, an open question, an unrelated answer, or a report-only `user` label cannot close this finding.
   Keep it pending until the bound answer arrives, and record that answer before presenting the next independent finding.
   A fourth kind, a finding that waits for the operator's own action, has its question in step 1a.
   Other findings under these entries are yours, recorded as defaults; the retrospective's end report shows them to the operator.
   The brief prints this split — the operator's findings, yours, and the order of the `decide` and question commands — before its reading list so you can identify the evidence to read before deciding or asking.
   After each finding's substantive answer the **same** run continues — a finding decision never abandons the cycle waiting on it (`references/commands.md`, p1-start and p4-explicit-waits) — and the user may reject findings, reprioritize them, or add context the reviewer lacked, including on findings the agent already applied.
   Why the workflow decides rather than this page: the rule then has one owner that both the instruction and `resolve-pass` read, so a change moves them together. Why it reserves anything at all: a severe finding is too costly to get wrong, a product or structural finding is not the agent's to decide, and dropping a finding is a different act from fixing one.
   🔴 A security finding is the severity standard's, not the workflow's (`references/security-severity.md`): it arrives with `attacker`, `impact`, and `action`, and one missing them is returned to the review for classification rather than decided. Its classified action is the default finding decision and executing it needs no acceptance, except for an `S` addition, which waits for its bound `security` answer. The user may raise any action; lowering one — an `act` not fixed, an `attend` not fixed inside this feature — requires their explicit written acceptance, recorded as a `security` decision with the residual risk stated.
1a. **Before a pass leaves an agreed fix open (`partial`) or defers work reserved for merge preparation, name who can finish it.**
   Step 1 decides whether to fix, reject, or defer a finding.
   This step applies only when an agreed fix remains unfinished or waits on merge preparation.
   The reason: a finding that no worker can finish stayed open through four `partial` passes in 13 minutes on an unchanged tree, and another needed three dispatches before one deferral closed it; each pass repeated work that could not change the result.
   - **An agreed fix with a concrete next repair that a worker can complete.**
     Finish it in this pass rather than recording an unnecessary `partial` pass.
     If an interruption leaves the finding open, state the next repair in the pass summary so the continuation finishes it.
   - **A repair that this pass tried and for which it has no further repair.**
     The pass summary states, for each finding the pass leaves open, its next repair or that it has none.
     With none, the operator decides, because a new pass would repeat work that already failed: in one feature, six more `partial` passes on one finding followed a first summary that said three repairs had failed.
     Use the route of the next case: `./adlc question add {{feature_slug}} 'Decision for <finding-id> in <review-path>: <what the passes tried, how each ended, and why no repair is left>' --class engineering-structural --default '<close the finding with the result recorded as not produced>'`, and record the pass as `partial --remaining <finding-id> --operator-question <finding-id>=<Q>`.
     The question offers three answers: accept the result, change the requirement, or continue with a repair that the operator or the worker names.
     The disposition run records the answer: `all-closed` for the first, `respecify` for the second (the operator's own answer to the question is the confirmation that a changed requirement needs, and the specification's critics review the change), and `partial --remaining <finding-id>` for the third, which makes the next stage an ordinary resolve.
   - **The operator's own action or judgment**, such as a check that needs the operator's sign-in, devices, or accounts, or a human factual review.
     No agent can supply or waive it, so this case applies at every stops entry.
     Add the bound question: `./adlc question add {{feature_slug}} 'Decision for <finding-id> in <review-path>: <what the finding requires and why no worker can produce it>' --class engineering-structural --default '<close the finding with the result recorded as not produced>'`, with one covered review path.
     The question asks for a decision and never for a command (the `operator-decides` rule).
     The class is `engineering-structural` also for an `S` finding: `begin` refuses the disposition run while a `product` or `security` question is open, and `engineering-local` is never asked.
     The user-only check of `resolve-pass`, not the class, keeps the decision with the operator.
     Record the pass as `partial --remaining <finding-id> --operator-question <finding-id>=<Q>`, and show no question in this run.
     The next stage is the disposition run: it shows the question with the question tool and records the operator's answer (`references/commands.md`, "Operator questions").
   - **A result that only merge preparation can produce**, such as a check that runs only on the merge candidate or on the primary stack.
     Defer it in this pass under step 2: the follow-up issue states the required result, the rule or fact that reserves it for merge preparation, and merge preparation as the owner.
     The effective stops entry decides who takes the deferral: you, or the operator where the entry reserves it.
   The decision row of a finding closed or deferred in the last three cases above states that its result was not produced, and no row, pass summary, or note calls it passed, because a missing result recorded as a pass hides it from the later reader.
   An `S` finding keeps the severity standard: lowering its classified action needs the operator's written acceptance.
   `Missing test evidence` findings (step 3), `Scope revision` findings (step 1), and paid-work stops (step 3) keep their own routes.
2. Execute only the agreed finding decisions.
   When fixing an `F<n>` or `S<n>` code finding, inspect all files and functions added or modified in `base_commit...HEAD` and fix every matching occurrence of the root cause within that feature diff as part of the same finding's fix, even when the critic reviewed a smaller phase target.
   A repair of only the cited location can leave identical defects for a later cycle.
   Do not extend this occurrence sweep to unrelated repository code outside the feature diff.
   If a nearby pre-existing defect appears outside the feature diff, apply `SKILL.md` (`scope-discipline`), record any nearby fix in the decision row or pass summary, and leave unrelated files untouched.
   Edit an unchanged file only when the finding's agreed fix, a justified nearby repair, or a required test update under step 2 or step 5 needs it.
   Before a repair changes product code, or text that a customer's assistant reads, to make a failing test pass, name in that finding's decision row — or in the pass summary when a verification run found the failure — the customer behavior that the test protects.
   When the failure exists only under a test-only configuration, or checks a detail that protects no customer behavior, change the test instead;
   when you cannot tell whether the test protects a customer behavior, open a `product` question with `./adlc question add`, show it in your terminal, record the operator's answer with `./adlc question answer --by user`, and continue the pass after the answer.
   The reason: changing customer-guide steps to pass 13 reduced-registry test cases put server-publication wording into assistant-read text and required a follow-up feature to remove the wording and test conditions.
   A decision that defers real work beyond this feature (such as a separated redesign, an operator-deferred product change, or a real pre-existing defect outside this feature) files it in the same cycle with `./adlc task follow-up {{feature_slug}} --title <text> --body-file <path|-> --priority <urgent|high|medium|low> --area <area> --kind <kind>` (`references/linear.md`, "The classification"), with the `ADLC` area when the deferred work changes ADLC, and the decision names the issue key the command printed: file the issue before recording the decision, or record a second decision naming the key when the deferral is already recorded.
   Do not create a follow-up issue by default for a rejected speculative preference or declined disproportionate guarantee.
   A later feature reads its request only from its own Linear issue, so a deferral recorded only in this workspace is archived with it and has no owner.
   A feature whose `task` is empty files the follow-up without a parent, and the decision names its key the same way.
   A pass whose findings all proposed defer or reject runs at the `light` class (`references/model-policy.md`, "Stage classes"); when the operator turns one of them into a fix, continue in the same pass, remediate under these rules, and state in the pass summary that the fix ran below the author's class, because the audit classifies the pass by the review's proposed decisions and cannot see the conversion.
3. Match the action to the reviewed object: spec-review findings amend the specification documents (a decided finding that changes the agreed outcome follows `specification.md`, "Changes after agreement"); plan-review and plan-security-review findings amend the plan; code-review and code-security-review findings change code.
   A `wrong-requirement` finding that the operator's bound answer confirms, and a finding whose open question (step 1a) the operator answers with "change the requirement", change no object in this cycle: record the pass with the outcome `respecify` (see "State update"), and the re-specification changes the requirement, because a requirement changed inside resolve skips the specification's critics.
   When the operator keeps the requirement, decide the finding like any other.
   When plan-review or plan-security-review finding decisions amend a plan, read `.adlc/local/share/adlc/references/simplicity.md`, update the `Simplicity proof`, and re-apply the simplicity criteria to the changed mechanisms and their affected dependencies.
   When code-review or code-security-review finding decisions change code, re-apply the same simplicity code-evidence criteria to the changed scope.
   Do not repeat the full review.
   For every covered code-review finding titled `Missing test evidence`, read its `Verification run: <number>` and the cited entry's original `feature_reader_modules`; the cited original may have any `result`, and a `passed` original is rerun like the others, because refusing it before collection left a mistaken finding open for four partial resolves.
   First check the latest applicable operator answer across the closure-question subject and the bound `Decision for <finding-id> in <review-path>` subject.
   An accepted closure answer or a substantive bound answer starting with `defer` after trimming whitespace and ignoring case authorizes a closing pass without another equivalent question or rerun.
   The bound deferral must cite its user decision ID in the report cell and satisfy the existing answered-question proof for the matching finding, review, and class; a report row or unbound `decide --by user` proves no operator answer.
   A later refusal, fix, rejection, or invalid proof revokes an older permission across either subject.
   Preserve the original failed or incomplete evidence and cite the authorizing ID; this permission claims neither passed tests nor merge permission.
   Evidence from an earlier resolve run does not meet the current-run requirement.
   For findings that still need a rerun, run `./adlc verify {{feature_slug}} --debug --feature <the combined reader modules>` inside this resolve, which must cover those reviews.
   Supply exactly the deduplicated union of their original readers, excluding findings with an accepted closure answer or a bound deferral, including an empty union when the remaining cited lists are empty.
   The command derives the current feature selection (including whole-feature qualified content readers when resolving the last code review before acceptance) and retains only valid completed cases; it refuses an unrelated citation or a changed reader list.
   Close all covered evidence findings when the rerun's `result` is `passed` or `failed`, its `required_selection_complete` is true, it covers any current qualified content readers owed by that review, and each failed or erroring case matches valid base proof under the shared implement/resolve proof decision.
   An `incomplete` rerun leaves the findings open: follow its printed `next action`, then run `resolve-pass` again.
   The original reader union, the current resolve interval and known tree, and the source audits still apply; a failure remains failed, and final delivery remains blocked.
   Preserve each original `Verification run:` line and cite the current run and matched base run numbers in each finding's existing `## Confirmed finding decisions` row.
   `resolve-pass` prints those verified citations; report text supplies no closure permission.
   When sufficient evidence is absent and the workflow permits a request to close without it, the worker that holds the unsuccessful evidence asks the operator in the same resolve run: `./adlc question add {{feature_slug}} 'Close <F><n> in <review-path> without a passed rerun' --class engineering-structural --default '<the closure>'`, then one native question under the `risk-acceptance` key that states the failed run, its cause, and what stays untested ([Operator questions](commands.md#operator-questions)).
   Record the answer with `./adlc question answer {{feature_slug}} <Q> --by user --review <review-path> --default-accepted true|false` and the operator's own words as the decision: `true` only for an acceptance; `false` for a refusal, a postponement, or a condition that this run does not meet.
   Use the latest applicable answer across both subjects as described above; without recorded operator proof, keep the finding open and use the rerun or closure-question route, because any agent can write review text or a default.
   After an acceptance, the finding keeps its `Verification run:` citation, its row in the report's decision table cites the decision ID, and the worker records the closing pass in the same run.
   After `false`, the finding stays open, and the worker records one `partial` pass with the reason.
   An explanation request or no answer records nothing: the question stays open, and the worker repairs the explanation or follows the restoration rules of "Operator questions".
   Follow the verification output's `next action`: the run has no time limit, so when an interruption alone left required work unfinished on one known unchanged tree, invoke the printed repeat inside the same open resolve.
   Completed cases are retained, so another worker adds dispatch work without adding evidence.
   If the action confirms sufficient current evidence, close the covered evidence finding and cite the matched base proof; the failed result remains failed, and final delivery needs its own successful evidence.
   Otherwise, if the action names a cause because evidence failed, stalled, or is uncertain, keep the finding open, cite the latest attempt, and record one `partial` pass with its reason.
   Do not reset the stage or repeat other review criteria; a defect follows the existing repair procedure.
   For a paid command to fix a finding, use `./adlc spend run <slug> <start options> -- <command> [args...]` so a refused start prevents execution.
   Record the cost with `./adlc spend end` as described in [Feature spending budget](commands.md#feature-spending-budget).
   Ask a `paid-run:` product question only for a needed increase; a refusal or postponement records `--blocked <finding>=<operator decision ID>` for each stopped finding, so the coordinator derives one disposition decision instead of repeating unchanged passes.
   Ask no spending question for a finding that the brief lists under "Standing stops" with a decision: the operator already answered it, and a repeated question costs another wait.
   A standing stop that names a pending question instead (step 1a) has no answer yet, and its disposition run asks that question.
   The stop ends only when the operator changes the finding's decision or the finding closes; if its work seems necessary, leave the finding in `--remaining`.
4. **Ship the decided supersession.** For every `spec_amendments` entry whose end state this cycle confirmed, apply the amendment to the authoritative document now, then set `status: shipped` and `shipped_in` to the amended `file:line` (the `continuous-documentation` rule). This is the earliest decided moment, never held for `implement`: `plan` then plans against true documents, and every later review judges against them. An entry still blocked on an open question stays `pending` and names the question; it ships in the cycle that answers it, or at `implement` at the latest. A record-debt item the cycle agreed to adopt becomes a new `spec_amendments` entry and follows the same rule; one the finding decision filed separately follows the follow-up rule in step 2, and its decision names the issue key.
   When a finding corrects a pending entry's anchor, current text, or intended text, first use `./adlc amend edit <slug> <id> [--section TEXT] [--current TEXT] [--intended TEXT]` to record that correction through the validated writer.
   After applying the decided document change, use `./adlc amend ship <slug> <id> --shipped-in <file:line>` to record shipment.
5. A code fix whose defect can return gets a regression test that demonstrates the original failure and passes after the fix, or a command run, by [tests.md](tests.md); a defect that cannot return needs neither.
   Apply each covered review's `Fix:` items in `## Author fixes` in the same pass, with no finding decision row; leave `Note:` items for their named receiver.
   Document fixes get the amended sections re-checked against the originating review's criteria; that includes an amendment with no critic left, which the brief lists as an author check (`workflow.md`, "Amendments").
6. **Large remediation.** When an agreed decision exceeds a bounded patch — a new subsystem, a new migration, a new external interface or operator-facing command or service, or work that would carry its own operator note — this cycle does not implement it. Amend the plan with a new remediation phase named `ph<number>r-<meaningful-name>` directly after its parent, record the decision (promote it when it binds beyond this feature), and let that phase run as its own `implement` with its own automated checks and operator note; list the new phase ids in the pass's `phases_added`. Code from such a phase must pass the implementation-review stages before `close`: fold its paths into an open review's scope, or run a scoped `code-review` — and `code-security-review` when the risk class is high — for the phase alone. State which. The alternative is worse than the extra stage: a resolve cycle that quietly grows a subsystem produces code no review ever saw, and it teaches the next review to under-report a structural finding as a documentation note.
6a. **Scope reduction.** The cycle may confirm that an unimplemented plan phase is no longer wanted, or belongs to another feature.
   Execute it with `./adlc phase cancel <slug> <phase-id> --decision <reason> --by user` or `./adlc phase transfer <slug> <phase-id> --destination <slug> --decision <reason> --by user` inside this cycle.
   The decision names a review the cycle covers; it needs no additional plan review.
   The phase stays in the inventory with its new status and decision id, so deleting its heading cannot silently cancel work.
   The implemented-phase, amendment-completion, and transfer-destination checks remain in `references/commands.md` and the phase commands.
7. Apply `SKILL.md` (`scope-discipline`), recording any nearby fix in the decision row or pass summary, and do not touch findings rejected as out-of-scope or speculative.
8. If a fix changes the plan's approach, update the plan document to match. If the review proved the operator note or the plan inaccurate, correct them now — documentation stays true continuously, never "at the end" (the `continuous-documentation` rule).
   A code resolve opens the specification, the plan, or the operator note only for a finding that cites one, also to record its own changes.
   It states each change beyond a finding's proposal, with its reason, in that finding's row of the decision table, and `close` verifies that the operator note describes the as-shipped state (`references/close.md`, step 2).
   The reason: the narrow brief leaves these documents unread, because a new resolve session read about 124,000 tokens before its work, and a trial worker on the narrow brief still opened the operator note to record a deviation.
9. Re-review the agreed changes and their affected dependencies under `references/security-severity.md`, section "Loop rules".

Verification

- When Python files need formatting before verification, run `make format`, the project formatter command, and run no other formatter on them.
  Different formatters can rewrite files outside the change: two `ruff format` runs required reverting 8 and 16 files.
  If a task names another Python formatter, use `make format` instead and record the deviation in the existing operator note.
- A code-changing pass runs static and record checks through `./adlc verify {{feature_slug}}` after its last edit and cites its run number; a document-only pass runs `./adlc verify {{feature_slug}}`, which runs only the record check when the pass changed no path an application check reads, and retains existing evidence only while it satisfies the rule (the `verification-evidence` rule). Intermediate remediation requires no test pass: optional debugging runs named selections or change-derived cases through `./adlc verify {{feature_slug}} --debug [<selection> ...]`, and a stage worker's other ordinary-tier pytest start runs as that call (`references/commands.md`, section "Verification checks", owns the selection forms and the pytest argument contract), and merge preparation retains unaffected completed results while it reruns failed, affected, and unfinished cases.
  A failure called pre-existing cites the base run that proves it; only a failure without a valid proof runs `./adlc verify {{feature_slug}} --debug --base <node-id> ...` once, because stages that each reproduced one base failure again spent four reproductions on it and left no record.
  Verify migrations up → down → up if the schema changed, and re-apply the originating review's criteria, check document cross-references, and confirm that fixes introduced no new findings.
- Report git state: branch, committed or not, base commit SHA.

State update

- Record the decision table inside each resolved review's report: one row per finding with its finding decision and whether the agent or the user decided it. A finding decision handled as a large remediation records the phase it became and where its code will be reviewed.
- Record the `spec_amendments` entries this cycle shipped, and name every entry left `pending` with the question that blocks it.
- Write the cycle's record with the `resolve-pass` command the brief printed, naming every review this cycle covered and its outcome. `all-closed` means every finding of that review is closed or on the backlog by agreed decision; `revised` closes them the same way and asks the object's first critic to run again, because the author rewrote the object enough that another round is worth its cost; `partial` means one is still open, and names every finding it leaves open with `--remaining <finding>`, so a finding it omits is complete; `record` is a documentation-only pass that changed no finding decision; and `respecify` closes every covered finding after the operator's bound answer confirms that a covered `wrong-requirement` finding names a wrong requirement, and returns the feature to `specification`. `resolve-pass` refuses `respecify` unless a covered finding states `Scope revision: wrong-requirement` or the run recorded the operator's own answer to the open question of a covered finding (step 1a), and it needs no test evidence, because the pass changes no code. A `respecify` pass ends the delivery cycle like a `close`: the re-specified plan's first freeze replaces the frozen phase inventory, and only implementations after the pass satisfy the new phases. The command writes one pass under each covered review, deletes this cycle's `run` row, and opens the object's approval when the pass ends the object and the stops entry approves it — the copies share one `seq` because they record one event — and refuses unless the review report carries the `## Confirmed finding decisions` section with a non-empty finding decision for every finding, and a `default` decider only where the workflow allows one: a pass recorded against the reviewer's proposals would say the user agreed to something they never saw.
- A disposition run, whose brief lists every remaining finding under "Standing stops" and "Disposition", does only what that brief allows: it records the decision on each stopped finding and the pass, and `resolve-pass` refuses a pass without that decision.
  A finding that waits for the operator's answer (step 1a) lists these actions in order: show the pending question with the question tool without a new `question add`, record the operator's answer with `question answer --by user --review <review-path>`, update the decision table, and record the pass; `--by default` cannot close it.
- Record every decision this cycle took with `./adlc decide {{feature_slug}} --question … --decision … --by user --review <the review report path>`, and every answered question with `./adlc question answer`.

Next → `./adlc next` derives the successor from the flow in `references/stops.yml` (`references/commands.md`, "Deriving `next`"): a `revised` pass returns to the object's first critic, a `respecify` pass returns to `specification` as a re-specification, and a pass that added phases runs `implement` for them, then their scoped `code-review`. No review may be open before plan, implement, or close starts.

## Acceptance after remediation

Keep the completed trial's original part answers as history.
The next acceptance worker compares each part's named implementation files and trial evidence with that snapshot.
It retains an answered part only with concrete unchanged evidence through `wait open --retain-part`; otherwise it obtains a new answer.
A retained answer refers to its original decision and wait; a changed part receives a wait bound to the new revision.
This prevents an earlier answer from approving changed code without asking again about proved unchanged work.

## Failed earlier finding checks and notes

Resolve covers new findings plus `closure_findings` from the current report.
Read each original finding for its kind, class, proposed decision and security classification, and the repeat report for current closure evidence.
Record the current decision in the repeat report's confirmed decision table; do not overwrite the original decision or create a second finding heading.
The same workflow and risk-acceptance rules apply, because a failed repair does not remove the underlying obligation.
Apply `Fix:` items, and leave `Note:` items for their named receiving author stage.
Notes do not enter the finding decision table or open resolve.
