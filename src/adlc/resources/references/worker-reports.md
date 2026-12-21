# Workers, reports, and approvals

This reference owns what a supervised stage worker does in coordinator mode: its start, its completion report, and its approvals.

The first specification task includes `--title` and, for a new unlinked feature, `--description` in its `begin` command.
When an `./adlc` command fails, the worker follows its stated next step.
CLI syntax or argument errors (`unrecognized arguments`, missing required flags, or invalid option values) are caller mistakes: the worker checks `./adlc <subcommand> --help`, fixes the syntax, and retries without counting them toward the two-failure stop or sending `worker_done --outcome failed` (which permanently settles the dispatch and blocks later writes).
When a syntactically valid `./adlc` command names no next step, or the same non-syntax refusal fails twice, the worker stops and reports BLOCKED with the exact error.
The coordinator owns diagnosis and repair of the installed runner; the worker does not inspect or change that runner, its pin, or its dependencies to pass a refusal.
Inspection of ADLC product source for the assigned work is permitted, including planning and review, because those stages must establish facts from the product code.
This permission applies only to the assigned product work and does not bypass the command-failure procedure, in an ADLC repository or another product repository.

The gitignored `.driver.json` holds the Run, the assignment, the original request, the author sessions, the release receipts, the pending observations, the precondition waits, and the coordinator session ids; the lifecycle record remains the authority.
The coordinator inspects open runs, shown questions, and active Dispatches before a launch; `begin` is never an inspection because it closes waits.
A matching live worker continues; uncertain ownership holds the feature instead of opening another editor.
When the current Task, Dispatch, and terminal match, fleet or exact host-process liveness without conflicting exit proof permits `await`.
A listed tab alone proves no live worker.
Without a shown-question record or a native Antigravity wait, await the live worker without claiming an operator wait; retain independent stops and completion refusals.
A presentation or a specification, plan, or code resolve goes to the author's saved terminal while Orca lists it with the author's agent and that session meets the cell, at the author's own model and effort, because the session is open there: Codex refuses to open one conversation in a second terminal while another terminal holds it, and that refusal stopped four resolves for one to two and a half hours each.
The prompt waits while that terminal has an open or held turn since the author's last assignment started, because the operator can be in that conversation; after the turn ends, the prompt can reach the conversation, and the operator sees it there.
An open session that does not meet the cell, or a resolve whose context check fails, gets no work and is not resumed elsewhere: a new worker starts.
When the author's terminal is gone, the presentation or resolve resumes the saved session in a new terminal where the harness can.
Every other launch and every recovery starts its worker in a new terminal, with the agent-first path for Claude Code, Codex, and Antigravity, and sends no prompt to a saved terminal, because neither ADLC's retain receipt nor Orca's `writable` state changes when the operator uses that terminal; the old terminal stays open.
The only exception for an unanswered operator decision is a fixed restoration instruction to its current assigned live presenter after the native form closed without an answer.
The presenter first re-asks through its native tool; if it does not, the coordinator may use `orca terminal send` with exactly: “Recheck your current pending operator decision; if unanswered and no form is open, present the same native question with its full explanation; record no answer.”
Bind the send to that assignment's terminal and agent session, verify the decision is still pending, and require a supported harness mechanism that proves no active form or operator input and prevents appending to or submitting operator text.
A screenshot that looks empty or Orca `writable` alone proves no safe input opportunity.
On collision, uncertain ownership or unsupported safe delivery, send nothing, retain the wait and report the unavailable restoration once; this prevents a restoration request from submitting the operator's unfinished text.
The presenter rechecks the pending decision immediately before showing the form, so a concurrent answer does not produce a stale question.
An `explain` answer requests an improved explanation and keeps the same decision pending.
A failed or stopped Dispatch with a live presenter still permits no replacement; its restoration request must meet the same conditions, and recovery starts a new terminal only after positive exit proof.
This exception grants no approval or launch authority.
A critic is a supervised worker except a harness in the verified log-reader set, currently Grok and Antigravity, whose process log preserves measurable usage.
Its log path is saved before the process starts; recovery finds a running process by the open log and its start time, or checks its completion when it is gone.
A gone process with no completion is held, not restarted beside uncertain work.

Each object keeps its author's identity — harness, model, effort, terminal, and session: the session resumes to present the object's approvals and resolve that object's findings, and the terminal is settled when the object ends.
A specification, plan, or code resolve continues its saved author conversation once per resolve, preserving the context in which that object was written, at the resolve's cell, when the exact locator finds the session's log and the context check with the session's largest phase growth gives `continue`; the coordinator saves `resumed_for` on that object's author, so the attempt after a reset of the resumed attempt is a new worker with the object's ordinary resolve brief (`references/resolve.md`).
Every implementation assignment starts a new worker from the brief, whose summary carries the earlier work.
A resolve that cannot continue the author reports its concrete eligibility failure and uses that same fresh-worker path; uncertain ownership or a possibly active writer keeps the existing recovery hold.
Only code resolves use the narrow reading list; document resolves retain their ordinary inputs.
The implementation assignment covers the pending phases in plan order, for every complexity and risk, up to the next phase with a branch or issue precondition; an open question, or a workflow stop between implement runs, keeps it at one phase.
The final merge approval lies outside that scope.
One session keeps the code it wrote for the next phase, where a new session per phase read the instructions and records again, at 63.1 million input tokens for one three-phase feature.
The same worker opens, completes, statically verifies, finishes, and commits each phase separately before opening the next run.
At `phase end` of a phase that is not the last of its assignment, `./adlc phase end` reads the session's own log and saves its context check on the open run: `continue` when the latest context in use plus the largest phase growth of this session is at most the limit, else `hand-off` (`references/implement.md`).
After each phase commit the worker follows the next step that `./adlc commit` prints: begin the next phase in this session, or report `worker_done` now after a hand-off or the last assigned phase.
The coordinator accepts the ordered prefix whose last commit records the hand-off and assigns the remaining phases to a new session.
It never starts a critic or successor stage.
A new interrupt stops dependent work through the existing question; recovery keeps completed commits and reassesses only pending phases.
Every pending phase is implemented before the code critics run, so one general review covers them all; added-phase reviews and separate resolve workers remain.
Critics report and do not converse, edit another artifact, ask a stage question, or present an approval, because their findings return to the author's resolve cycle; a critic's process note with `./adlc observe` is part of the record it writes.
During a critic's run, `./adlc question add` refuses: the critic's run ends with its report, so no worker would present that question, `begin` refuses every later stage while a mandatory question stays open, and the coordinator named a terminal that showed no question.
A critic's paths outside the feature workspace refuse acceptance.
The author handles findings and presents any object approval in its own session.
Settlement follows Orca's retain or release receipt when the object ends.
The `terminal_actions` report reads the exact Dispatch's current terminal evidence, because a saved retain can precede release or reuse.
A proved release contributes no terminal action.
ADLC's recorded retain for the current object's author is agent-owned continuation.
Other retained terminals are “kept; ownership uncertain”; an unreadable or mismatched current state is “ownership uncertain; current state unavailable”.
The report preserves the terminal and the existing recovery action without granting stop, close, release, or replacement authority.
Accepted completion clears its completion notice, while a distinct ownership notice remains until current evidence resolves it.
A direct recorded operator instruction naming the terminal permits the coordinator to report it as intentionally kept, with no instruction to close it.
Orca's `user_requested` label alone proves no operator request, because ADLC's author-retain call can produce that label.
Worker terminal titles are `<stage> | <feature name> | <harness name>` display labels, with ` · waiting for you` while the worker waits for the operator; Run, Task, Dispatch, and session ids establish execution identity.

A worker receives one stage or resolve target and finishes its reports, post-finish actions, and commit before it reports success; it never dispatches a successor, whatever a stage file's continuation says.
The report includes `commit:`; the completion check reads the changed paths from Git, so a report needs no `paths:` line.
A `session:` line is optional: the completion check takes the session from the `ADLC-Completion` trailer of the reported commit, or of HEAD when the report names none, and uses the line only where no trailer names the session.
The completion check compares NUL-delimited Git paths from the worker's own commits, excluding imported selected-target history.
Every path that a commit of this feature's `./adlc commit` changed, a deletion and both sides of a rename included, is accounted for by the commit's `ADLC-Paths` trailer; a commit whose changes leave that selection, such as one amended after the command, counts as another commit.
A two-parent merge counts only what differs from Git's re-merge of its parents: a path that a merge of the selected target brought in unchanged is not counted, and a conflict resolution or an edit made in the merge is.
A multi-phase assignment requires ordered done implement entries, exactly one per assigned phase, each with its own closed phase row and separate completion commit; an ordered prefix completes it when its last entry's `context_check` records `hand-off`, or when its last entry ends with `verdict: blocked` or `verdict: failed`.
`./adlc commit` writes an `ADLC-Completion` trailer with the entry sequence, task, dispatch, terminal, and worker session, and the entry's `context_check` when it has one, on each completion commit, beside the exact-path trailers: on each phase commit of a multi-phase assignment, which it refuses without that proof, and on any other assignment's commit after its completion entry, when the commit runs in the assigned terminal and the harness states its session (`claude-code`, `codex`).
After a `failed` phase commit, `./adlc commit` prints the immediate `worker_done` instruction and `./adlc orca plan` routes a completed assignment to `verify` (`./adlc orca after-wake <slug>`) even when the worker reports `--outcome failed`, keeping the failed phase pending for a subsequent `implement` run without opening an operator hold (`AD-405`).
The completion check takes the session of a multi-phase assignment from the first phase's trailer, checks every other phase trailer against it and the dispatch ownership, and checks the committed record at each phase boundary.
Partial coverage, duplicate claims, foreign ownership, missing commits, and an open run refuse acceptance; the refusal names the first missing phase, or the commit and phase of the failed proof.
Other stages require the assigned new history entry or resolve pass, no open stage run, matching commit proof, and completed final work; an unrelated entry or prose alone cannot prove completion.
An ordinary close also requires the delivery observer to confirm every required Git and linked-issue write before acceptance, because a committed close entry alone previously allowed delivery to pass to an unnamed actor.
An incomplete or unreadable delivery refuses success and names the same terminal and Dispatch as owner; it preserves saved approval and grants no replacement-worker or release authority.
The accepted close result reports the verified merge commit and linked-issue outcome separately from lifecycle close and terminal settlement.
A reportless terminal worker uses the same committed-completion checks as a reporting worker.
Execution evidence controls the next writer separately, under the accepted-completion rule of `coordinator-contract.md`.
Claude Code metadata rows without a `cwd` and a directory inside the checkout do not make a native transcript conflict; only another stated session or a directory outside the checkout does.
Diagnostics carry identifiers and fixed descriptions, because transcript content can contain secrets.
All ordered phase commits retain the exact Task, Dispatch, terminal and one nonempty worker session; only absence of a report permits the session to come from the first completion trailer.
After acceptance, `worker-abandon` can settle a proved exited Dispatch through its saved retry request before resource release.
An uncertain receipt keeps cleanup unconfirmed and prevents release, but does not revoke completion or prevent a successor with valid execution evidence.
The existing settlement stores `acceptance_basis` as `message` or `completion-evidence`, its exact Dispatch and accepted commit SHA.
Late reports cannot change that accepted basis or the current assignment.
After each wake, `./adlc orca after-wake` saves the request and consumed batch before completion effects or another assignment.
A refused report remains saved until its assignment-bound committed proof is repaired; do not consume past unresolved intake.
Settlement runs only for an accepted completion or a worker that reported failure; a continuing wait releases nothing.
A worker waiting for the operator is healthy; silence and `unverifiable` liveness do not prove exit.

Stage questions, the confirmation, and approvals remain in the worker's own terminal, through the native question tool under [Operator questions](operator-questions.md), because the coordinator answers no stage question.
The finishing worker commits before presenting a completion approval or the confirmation, records the operator's actual answer with `./adlc approve` or `./adlc confirm`, and commits that record before `worker_done`.
`explain` repairs the missing explanation under that standard and keeps the same decision pending; a substantive product, security, or finding question requires its actual answer.
A presentation-only worker measures its presentation with `./adlc present`.
Only validated ADLC commands write lifecycle records; the shared collector also commits a verified headless critic's log usage after that process exits.

After close and its final commit, the close worker publishes the feature branch and runs `./adlc merge <slug>`; when no valid approval exists it asks the merge question before any merge check, and on `go` (or with an already-saved valid `go`) `./adlc merge <slug>` checks the candidate and delivers it when the check passes.
That same close assignment owns the native question, saved-answer execution, technical recovery, and Git/Linear read-back through completed delivery; it reports success only after the completion check can observe that result.
Only the operator's answer authorizes those proposed writes, except in `no-stops` without an explicit `stop`, whose eligible delivery runs without it (`close.md`); a failing merge verification stops the merge for technical repair while preserving the saved `go`, so delivery continues after the repair and any owed post-close review without asking the merge question again.
`./adlc orca plan` observes delivery without preparing a candidate or making a commit, and holds an unfinished delivery with `./adlc merge <slug>` as recovery; its reason also names `./adlc orca launch <slug> --deliver`.
A special delivery recovery assignment writes no history entry: it shares the ordinary close assignment's delivery assertion without replacing ordinary close's stage and commit checks, and its failure report holds the feature as any other does.
`./adlc task merged` verifies a hand-made merge before it posts the linked issue completion.
Archive and worktree removal require their own authorization.

## Read at

The brief parses this table: a stage without a row does not read this file, and `whole file` means every section.

| Operation | Sections |
| --- | --- |
| specification | whole file |
| spec review | whole file |
| plan | whole file |
| plan review | whole file |
| plan security review | whole file |
| implement | whole file |
| code review | whole file |
| code security review | whole file |
| accept | whole file |
| resolve | whole file |
| close | whole file |
