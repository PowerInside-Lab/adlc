# Lead ownership

This reference owns the commands and the ownership rules of a Lead Author.

The Lead updates the Orca worktree card when its stage, wait or hold changes.
For example, `plan waiting for you` requests input and `plan waiting for quota` identifies a system wait.
Close leaves delivery pending until the delivery command confirms success and sets the board status to `completed`.
When an external delivery hold is active (`./adlc delivery-hold <slug>` or `./adlc orca start --hold-delivery`), a closed feature shows `closed · delivery held` on the worktree card and pauses `lead resume` / `lead status` (`next_command: ""`) without creating an operator wait until the external delivery manager releases it with `./adlc delivery-hold <slug> --release`; the held Lead waits for that release and never releases a hold it did not attach.
If Orca refuses an update, ADLC reports the error and continues because the feature record and terminal still control the work.

`./adlc orca start <slug> --lead [<harness>:]<model>` saves the model choice; without `--lead`, startup selects the applicable author.
An omitted harness resolves through installed policy harnesses in policy order; startup prints the chosen harness, model, and effort.
Startup reuses the existing request, worktree, selected base branch, and setup procedure, then opens one Lead terminal.
An existing feature retains its saved Lead choice on resume.

Startup reads configuration in the target repository and assesses only the request title/description or authorized linked issue fields through the existing chooser.
It saves `lead_assessment` with need, source, reason, and available chooser identity in the existing start request.
An unavailable or invalid judgment takes `specification_fallback` with source `fallback`; it does not change route, risk, complexity, or spending.
Startup jointly recommends the author, optional delegate, and separately launched critic in `lead_pairing`; recommendations launch no children and reserve no future capacity.
The saved specification selection reuses that assessment at the first `begin`.
Repository `lead.author`, `lead.delegate`, and `lead.critic` are soft preferences below explicit restrictions and current eligibility.
Startup reports the provisional roles separately from the launched Lead identity, quota windows (including unknown readings), and active assignments.
The allocation lock protects the final quota refresh, feasibility check, and launch reservation; the slow assessment runs outside it.
Actual child launch refreshes quota and prefers an eligible independent provider with all retained author contributions.

- `./adlc lead status <slug>` reads the saved owner, checkpoint, child references, and derived next action.
- `./adlc lead checkpoint <slug>` saves HEAD, a content fingerprint of tracked and untracked inputs, the pending action, run reference, decision references, and child request references.
- `./adlc lead resume <slug>` reconciles the saved writer and revision, continues its open run, or claims replacement ownership after exact writer release is proved.
  It returns the next action and permitted begin command without granting any answer or approval.
  Resume, finish and resolve reconcile interrupted verification waits against the recorded process and start time.
  A live verifier keeps ownership and an exited verifier leaves its elapsed wait on the record.
- `./adlc lead replace <slug> [--lead <harness[:model]>]` launches an eligible replacement Lead after the previous Lead and any running child have exited, preferring a provider outside prior critic families that preserves an independent review option.
- `./adlc lead publish-notes <slug>` retries Linear publication of pending post-close observations saved in `.driver.json`, returning publication status and retry details.
- `./adlc orca start <slug>` finds a saved live Lead terminal or starts its replacement with the resume instruction after writer release.
  A lost creation reply retains its creation intent and adopts only the matching new terminal; unresolved evidence starts no second writer.

The record save checks the current disk owner under the record lock, so a superseded session cannot write even after its earlier command lock is released.
Verification records, completion commits, question checkpoints, timeline refresh, and archive preparation retain this ownership requirement.
A live or unresolved Lead retains the runtime lease between stages; only its own `./adlc sync` switches the release during the feature ([Release activation](commands.md#release-activation)).
After a change of model, effort, account or terminal, run `./adlc lead resume <slug>` in the same worktree.
When the previous writer and its children have exited, a new session on the same harness can continue the open run with any supported measured model and effort.
ADLC records the new session and keeps the previous session's attribution.
An outstanding launch still requires its selected model, effort and reserved terminal because the launched session has yet to claim the work.
After the claim the terminal only routes messages.
If the session has yet to record its model or effort, repeat the command in that session when the missing measurement is available.
A process number that shows another start time belongs to another process, so it holds nothing and receives no signal.
ADLC captures `ps` start times in UTC and the `C` locale (`TZ=UTC`, `LC_ALL=C`); an earlier saved or unreadable start time that differs only as one instant differs between two time zones, or that cannot be read, proves neither process.
That start time, an unreadable process table, a missing child exit report, or a lost local runtime file still leaves ownership unresolved, because none proves an exit.
The Lead uses `begin`, `finish`, `resolve-pass`, `verify`, `approve`, `confirm`, `commit`, and the existing close and merge procedure.
For a browser trial, the Lead uses [the retained browser commands](tool-invocation.md#retained-browser-commands).
The lifecycle validators retain authority over stage prerequisites, approvals, spending, and delivery.

The Lead keeps its selected author through ordinary stage changes; a stage recommendation changes neither the author nor its model.
For direct work with no phase inventory, the Lead runs implementation and its required critics without inventing phase records.

- `./adlc delegate <slug> [--tool T --model M --effort E] --prompt <task> [--files <path> ...]` checkpoints a bounded coding request and starts one eligible Codex or Antigravity child.
  The brief of an implementation or resolve run and the `lead resume` result list the light and build choices that can start at that moment.
  With `--tool`, `--model`, and `--effort` the command starts exactly that choice; without them it selects a build choice.
  When the named choice cannot start, the command starts nothing and returns `choose-again` with the reason and the current list: choose again or do the work yourself, with no operator question.
  Without a choice it returns `author-directly` if no build assistant is available.
- `./adlc critic launch <slug>` opens the owed critic run, performs Lead-owned verification, binds that evidence, and launches a separate critic session in the background.
  Before launching a code critic for a feature with a linked issue, run `./adlc task feedback <slug>` to check for [new comments or changes to the request](linear.md#the-two-reads).
  When a failed prerequisite or readiness check stops the feature verification of a code critic, the command starts no critic and names the check and its command.
  Make that command pass, then repeat the launch; the review run stays open.
  A critic supplies its assigned report and result artifact; a plan security critic also supplies its assigned threat model.
- `./adlc child wait <slug> <request-id>` observes the existing process and returns its state without another launch or acceptance.
  Follow the saved request until exit; a foreground return or attention message does not establish completion.
- `./adlc child collect <slug> <request-id>` checks the request, starting revision, child edits at exit, process exit and session.
  The supervisor captures the original report and any assigned threat model outside the checkout.
  A later edit cannot erase a finding or grant review credit to changed code.
  Read the canonical IDs in the collected result and use them in the decision table.
  For missing facts, pass a JSON object to `child accept` with `--supplement`, for example `'{"F2":{"severity":"High"}}'`.
  The record identifies the Lead who added the facts.
  A supplement cannot replace a stated verdict or remove a finding.
  When a closure cites the same canonical finding, reuse its operator answer only if the decision class, scope and scope revision still match.
  Review changed product files before delivery because the saved review covers only the earlier tree.
  A proved clean target advance or omission of untracked scratch files preserves the review.
  A manual conflict repair still needs coverage.
- `./adlc child accept <slug> <request-id>` records the inspected result and measured session once.
  Accepting a completed review saves the original finding IDs alongside their feature IDs and the test outcomes.
  Failed or incomplete tests stay visible even if the critic approves.
  Correct a missing citation using the bound evidence and rerun any necessary checks.
  A product fix requires a review of the changed tree before delivery.
  A reject verdict follows the existing resolve procedure; acceptance grants no replacement review for a more favorable verdict.

Only one child request can remain pending, because another coding writer could overwrite the first writer's work or change a review's input.
On collision, collect and accept the existing result first; a running or unresolved process retains its writer ownership.
The Lead inspects status and presents independent operator decisions while a child runs, and leaves the child's product files and Git index alone.
After a failed delegate exits, inspect its changes.
Restore the original inputs or accept the contribution explicitly to preserve attribution.
A failed spawn, nonzero critic exit or unusable report releases the request once proved.
The Lead archives partial reports and chooses when to run `./adlc critic launch <slug>` again on the same run.
When restating an earlier objection under a new heading, include `Restates: <request>/<ID>` in the finding.
The replacement must address each concrete objection or record `Verified absent: <request>/<ID> — <evidence>`.
Otherwise the accepted review carries the earlier objection into resolution.
The Lead records any unknown answering model and retains the known part of each cumulative usage measurement.

The detached supervisor saves exact client and runner identities, waits for the client's process group, writes the bound result, and sends attention to the saved Lead terminal.
Attention supplies no operator answer or completion proof.
Resume reconciles a running, completed, failed, or unresolved child before returning a wait or collection command.
Run `child collect` to inspect the completed artifact, then `child accept` to import it; collection alone records no acceptance.
A failed delegate keeps its partial edits until the Lead decides which contribution remains and accepts that evidence.
For a completed-unaccepted critic, accept the existing report before deriving any further review; a new report would discard the recorded review rather than resolve it.
After terminal loss, run `orca start` with the saved slug; it reconciles writer release before opening a replacement Lead.
A CLI command that can outlive its parent is retained as an exact writer, so parent exit cannot release a running verification or commit.
Launch selection and reservations share one short lock across this repository's worktrees; local Lead records hold the reservations.
The lock is released before verification, child waits, and operator waits.

## When an `./adlc` command fails

Follow the next step that the refusal states.
A syntax or argument error (`unrecognized arguments`, a missing required option, or an invalid value) is the caller's mistake: read `./adlc <command> --help`, correct the call, and retry.
When a correct command names no next step, or the same refusal repeats twice, stop that action and report it as BLOCKED to the operator with the exact error; continue the work that does not depend on it.
Do not inspect or change the installed runner, its pin, or its dependencies to pass a refusal, because such a change skips the release that tests it.
Reading ADLC product source is permitted when the feature's own work needs it, in the ADLC repository too; it does not replace this procedure.

## Read at

The brief parses this table: a stage without a row does not read this file, and `whole file` means every section.

| Operation | Sections |
| --- | --- |
| specification | whole file |
| plan | whole file |
| implement | whole file |
| accept | whole file |
| resolve | whole file |
| close | whole file |
