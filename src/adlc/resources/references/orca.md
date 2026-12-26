# ADLC in Orca

This document states how ADLC features run in Orca, the agent development environment (ADE).
Orca gives every feature its own Git worktree, an agent terminal in that worktree, a diff view, and an `orca` CLI that agents can drive.
The `adlc` skill ([SKILL.md](../SKILL.md)) owns the lifecycle; this document owns only the Orca mechanics around it.
[ADLC setup](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md) states the one-time Orca settings, and the [ADLC guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20guide.md) states what the Product Owner says and answers.
Most of these steps run automatically: the Product Owner asks in plain words, and the Lead Author runs the commands.

For an ADLC browser trial, follow [Retain and check a browser trial page](tool-invocation.md#retain-and-check-a-browser-trial-page).
For a command that remains active, follow [Wait for the process that was started](tool-invocation.md#wait-for-the-process-that-was-started).

## Start a feature

Ask an agent in any terminal of the repository: "start feature <slug>: <the request>", or "start feature <slug> from Linear issue <key>".
The agent runs one command, which you can also type yourself:

```bash
./adlc orca start <slug> --title "<name>" --description "<the request>"
./adlc orca start <slug> --linear-issue <key>
./adlc orca start <slug> --linear-issue <key> --base-branch batch/wave-1
./adlc orca start <slug> --linear-issue <key> --route plan --stops no-stops
```

### Select one Lead Author

One author session, the Lead, takes a feature through the selected lifecycle:

```bash
./adlc orca start <slug> --title "<name>" --description "<request>"
./adlc orca start <slug> --linear-issue <key> --lead codex:gpt-6.3-astra
./adlc orca start <slug> --linear-issue <key> --lead gpt-6.3-astra --base-branch batch/wave-1 --route plan --stops start-only
```

`--lead [<harness>:]<model>` saves an explicit model selection.
Without the harness prefix, installed policy harnesses are checked in policy order.
An explicit Lead model uses the harness's `build.complex` effort when supported.
Without `--lead`, startup selects the model and effort by request level.
Startup prints the chosen harness, model, and effort.
Ordinary stage changes keep this choice; a stage recommendation does not replace the Lead or increase its model tier.
Startup assesses request need once and jointly recommends a Lead, an optional delegate, and a critic for a separate session.
Repository `lead.author`, `lead.delegate`, and `lead.critic` preferences rank after quota room per active assignment (active work first when a reading is missing), below explicit restrictions.
Missing quota stays unknown.
The reported critic is provisional.
At review time, ADLC checks the current quota and the providers that contributed to the work.
The continuing Lead presents questions in its own terminal; routing, risk, spending, and merge authority retain their existing rules.
An existing feature keeps its saved Lead when you run `./adlc orca start <slug>` again.

### Route, stops, and base branch

`--route` selects a route catalogue entry (`--reviews` is its alias) and saves it as an explicit user workflow choice, independently of `--stops`.
The first specification imports each unset part once; resume preserves saved choices and later corrections.
Without `--route`, automatic routing applies: below high risk, `direct` without a design decision and `plan` with one.
At high risk the two route answers select `direct`, `plan-reviewed`, `spec-reviewed`, or `all-reviews`, with the applicable security critics added independently.
An unclassified start accepts literal `secured` and retains it until specification completion validates its high-risk requirement.
Classified low or medium risk refuses `secured`; select another route or correct the risk with `./adlc risk <slug> high` when the code supports that classification.
`--critic` (`--review` alias) selects reviewer harnesses and does not select stages.
Optional repository `workflow.route`, `workflow.stops`, and `workflow.unattended_merge` defaults apply when the corresponding feature choices are absent.
Explicit startup flags and later operator corrections take precedence; the brief reports each source.
With unattended merge enabled, exact requests below high risk use `no-stops`, and requests needing direction agreement use `start-only`.
At specification completion and a later risk correction, the transition into high risk promotes `no-stops` to `end-only` and `start-only` to `start-and-end`, including an explicit choice made before that classification.
This retains direction agreement and adds merge approval, except when unattended merge is enabled and the feature targets an unprotected branch other than the default branch.
An explicit stops choice made while risk is already high remains effective.
Outside that transition, startup and recalculation at high risk promote only non-user-explicit choices.
Required reviews and delivery checks still run before any delivery.
The [configuration guide](configuration.md#workflow) includes a complete YAML example and a per-feature override.

Automatic build and critic selection applies each pool's quota cutoff (98% used, or the operator's cutoff from `./adlc quota cutoff`), usable extra usage for the default cutoff, and configured provider restrictions.
Among eligible candidates, when all readings exist, it prefers the most quota left before the cutoff divided by the active assignments on the applicable subscription and model windows plus one; otherwise fewer active assignments; then the role's existing least-used rotation and policy order.
An automatic Antigravity candidate whose Gemini pool is at its cutoff takes Claude through Antigravity's third-party pool when that pool has room.
Unavailable quota readings remain unknown.
To select a continuing Gemini 4 Neon Lead, use `--lead antigravity:gemini-4-neon`.
For an existing feature, `./adlc runners <slug> --build antigravity` changes its build choice and preserves explicit model overrides.
Orca launches an Antigravity author as a native agent with one suffixed model ID and no separate effort option.
To select Claude through that subscription for a new specification, add `--spec-harness antigravity --spec-model claude-opus-5-5 --spec-effort high` to `./adlc orca start`.
For one stage of an existing feature, use `./adlc runners <slug> --stage implement --harness antigravity --model claude-sonnet-5-5 --effort medium`.
Both Claude families support Low, Medium, and High; pass the base model separately from effort.
The explicit stage choice persists across retries and applies only to its named feature and stage, including an individually selected critic.
Other stages keep their own selections.
Use `./adlc runners <slug> --stage implement --clear-stage` to return to defaults.
Without the harness input, an explicit Claude model option selects Claude Code.

Every review runs in a separate session.
ADLC prefers a reviewer from a provider that did not contribute to the work under review.

Claude counts as an Anthropic model even when you run it through Antigravity.
If an Anthropic model wrote the code and only Anthropic qualifies for review, ADLC still runs the review in a separate session.

Orca owns workspace trust and the agent listing.

A first start from an issue reads the issues that block it, and refuses before it creates or saves anything while a blocker is neither done nor canceled; run it again with `--despite-blockers '<your reason>'` only when the feature does not need that work, because a phase started beside unmerged work waits for an answer nobody sees.
It finds the feature worktree on `<slug>`, or creates it from the base ref, and waits for setup and its environment.
Before worktree creation it fetches the full selected remote branch and saves its normalized name and initial SHA in the common Git directory.
A failed fetch refuses the start; a retry uses the saved identity and discovers an existing worktree before any create.
It transfers the request into the feature worktree, opens or recovers the Lead, and closes only unused startup shells.
Each step reports `found` or `done`; after a refusal, run the printed start command again.
A started feature resumes without the request options: `./adlc orca start <slug>` uses the request that the feature already holds; only a first start needs them.
A lost creation reply is resolved from Orca's inventory before another create, because two editors must not be opened for the same feature.
Orca's own `worktree create --agent` is not used for this entry point, because the ADLC model policy selects the Lead.
A feature's first `begin` is refused outside the feature's own Orca worktree; later stages and a re-specification are not checkout-restricted, and the `branching` rule still keeps `implement` and a code-changing `resolve` off the default branch.
The primary checkout stays on its current branch.
The selected remote branch is the feature base and delivery target; batch delivery does not move `main`.
An explicit `--base-branch` overrides repository `base_branch`, then `origin/HEAD` supplies the fallback for a new feature.
Full names retain slashes; `origin/` and `refs/heads/` input prefixes are normalized.
Resume preserves the saved name and initial commit, while empty legacy choices retain `origin/HEAD`.
A conflicting flag or initial SHA refuses to preserve the saved destination; retain the existing worktree and resolve the conflict.
Protected branches default to `prod` and `production` and require the current operator merge approval even with `no-stops`.
A blocker completed on another branch waits until its completion commit reaches this feature target.
Promotion remains an explicit operator Git or pull-request action.

## Continue a feature that already has a branch

Orca's `worktree create` always makes a new branch, so an existing feature branch — `<slug>`, or `feature/<slug>` for a feature started before — is checked out with git and Orca lists it as an external worktree; the commands show the older name:

```bash
git -C <primary-checkout> fetch origin
git -C <primary-checkout> worktree add --track -b <slug> \
  <workspace directory>/<repository>/<slug> origin/<slug>
cd <workspace directory>/<repository>/<slug>
./adlc worktree setup
./adlc status <slug>
```

Prepare the rest of the worktree's environment as the repository's `orca.yaml` setup script does.

Then run `./adlc orca start <slug>`, which opens the feature's Lead in that worktree.


## Run the stages

### Continue in the Lead terminal

The Lead reads `./adlc lead status <slug>`, runs the derived author stage, verifies it, completes it, and commits it through the existing lifecycle commands.
It then follows the next action in the same terminal.
A direct route needs no plan, and direct work without a phase inventory needs no phase rows.
A planned implementation keeps its phase boundaries and separate completion commits.
The route, security critics, stops, budget, selected base branch, and delivery approval still apply.

For a bounded coding task, the Lead can run:

```bash
./adlc delegate <slug> --tool <tool> --model <model> --effort <effort> --prompt "<bounded coding task>" --files <path> <path>
./adlc child wait <slug> <request-id>
./adlc child collect <slug> <request-id>
./adlc child accept <slug> <request-id>
```

The implementation or resolve brief and `./adlc lead resume <slug>` list the choices that can start now.
Without `--tool`, `--model`, and `--effort`, ADLC selects one.
When the named choice cannot start, nothing starts, and the command returns the reason and the current list.
Dispatch saves a checkpoint and a unique request before launch.
One coding child writes at a time, while the Lead leaves the child's worktree and Git index alone to preserve that contribution.
Collection checks the request, revision, files, exact exit, and measured session.
The Lead inspects and accepts the result once, then verifies and completes its own stage.
A failed child retains partial edits; reconciliation decides what remains before another writer starts.
The Lead can delegate even when no critic is available.
Without a named choice, the command returns `author-directly` if no build assistant is available.

When the next action is a required review, the Lead runs `./adlc critic launch <slug>`.
The launch performs Lead-owned verification and returns while the independent critic continues in the background.
The critic writes its assigned report, and the supervisor saves its bound result after exit.
Attention and `child wait` let the Lead inspect the existing request beyond a foreground call boundary.
The Lead collects and accepts that result through the commands above, then follows the recorded findings into resolution.
Another review does not replace an unfavorable report; the accepted findings keep their existing resolve procedure.

Only the bound Lead invokes lifecycle record writes, including verification, questions, approvals, and review import.
The question hook checkpoints pending work before a required decision.
The operator answers in the Lead terminal, and dependent work waits for that actual answer.
A notification, clarification, timeout, or suggested choice supplies no approval.

### Hold the next stage

You can keep ADLC from starting anything new for a feature.
Ask the Lead in its terminal, in your own words, to hold the next stage.
Do not ask in the terminal of a critic, because a critic writes only its review report.
The Lead records the hold with `./adlc operator-hold <slug>`.
A stage that already runs finishes and keeps its result: the hold stops and discards nothing.
While the hold is active, the Lead starts no stage, critic, or delegate.
To release the hold, tell the Lead that the feature can continue; it records `./adlc operator-hold <slug> --release`.
One release ends the hold for every later stage.
A hold has no time limit.
A message that does not ask for a hold holds nothing.
`./adlc status <slug>` shows an active hold with its start in Toronto time.

### Answer a question

ADLC waits for you only for a question that the Lead showed and that has no answer.
The question hook of a Claude Code dialog, or the end of a Codex turn whose last message holds the checked question, records the display, and the tab title of that terminal then ends with ` · waiting for you`.
Answer in that dialog or input line: your answer closes the record and removes the mark, and `explain` asks for clearer context and approves nothing.
A dialog that closes with no answer keeps the record open, and a message that Orca or ADLC sends to the terminal closes nothing.
A Grok question has no record, so reports show `unavailable` for human wait.
A running session keeps the hooks it loaded, so a session started before a hook change records with its old hooks until you start a new one.
A Codex Lead asks in natural plain text: the question is its last output, its turn has ended, and you type the answer in its input line.
Its form is turned off, because outside Plan mode Codex 0.164.0 closes the form after 120 seconds with an empty answer; a text question has no time limit.
For an Antigravity Lead, ADLC records answered `ask_question` waits from the verified session transcript when an author command saves the lifecycle record, or reports `unavailable` when the transcript cannot be read.
Each dialog follows [Operator questions](operator-questions.md).

### Orca version

The exit notice of a critic or delegate requires the Orca CLI and the connected runtime at version **1.4.246** or later.
Read `orca --version` and `orca status --json` (`runtime.appVersion`).
On an older version the notice is not sent, and `./adlc child wait` still reads the child's own evidence.
An upgrade restarts the application that hosts the agents, so it needs your `stop-or-resume` answer first.
On macOS, use the official [installation and update procedure](https://www.onorca.dev/docs/install), and run `orca skills update --all` afterwards.

- **Sleep, do not close.** Sleep a workspace between sessions; agent sessions resume.
`orca terminal close --all` removes the terminals and their resume records.
- **Review the diff in Orca.** Use the diff view and inline annotations to send fix requests to the agent in that worktree; a review report stays the ADLC record.


## Recover a Lead after interruption

Resume with `./adlc orca start <slug>` or the saved Lead's `./adlc lead resume <slug>`.
When an exited Lead hit its quota cutoff or needs an operator-chosen harness/model replacement, run `./adlc lead replace <slug> [--lead <harness[:model]>]` after any running child finishes and the previous Lead exits; it verifies critic independence and preserves existing feature records and pending child artifacts.
A changed repository profile does not reassess an existing request or replace its saved owner.

In the original Lead session, run `./adlc lead resume <slug>` before more work.
After compaction, use the same command to reconstruct the pending action from the record rather than from conversation memory.
After a change of model, effort, account or terminal, run `./adlc lead resume <slug>` in the same worktree once the previous writer and its children exit.
A new session on the same harness can continue the open run with a different supported model or effort once ADLC can measure both.
If a measurement is missing, retry in that session when the evidence is available.
A pending launch still requires its selected model, effort and reserved terminal.
If you lost the session, run `./adlc orca start <slug>` with the saved slug.
Startup preserves the model selection and opens a replacement only after exact evidence proves release of the previous writer and its children.
A reused PID with a different start time identifies a different process, so it does not hold the feature.
A start time that differs only by a time zone offset, an unreadable process inventory, missing child exit evidence, or lost local runtime file still leaves ownership unresolved; preserve the work and reconcile that evidence instead of starting another editor.

Resume returns `child wait` for a running or unresolved child and `child collect` for a completed or failed unaccepted child.
Use the existing request ID.
For a completed result, inspect it and accept it once before starting new work.
For a failed coding result, preserve partial edits until the Lead has reconciled the contribution.
Repeated acceptance returns its saved reference without adding usage or repeating completion.
An unanswered operator decision stays pending in the Lead terminal across recovery.
`./adlc lead status <slug>` is read-only and opens no run or wait.

## Finish a feature

The same Lead completes close and the delivery procedure below in its own terminal.
It presents required merge approval there and retains the selected base branch as the delivery destination.
Being the Lead grants no extra merge, push, paid-run, archive, or worktree-removal authority.

1. Complete `close`, including the final KPI copy and local commit, then push an unprotected feature branch without force; the approved delivery publishes a protected one.
2. Run `./adlc merge <slug>` in the feature checkout: it fetches both branches from origin and shows conflicts.
   Without a valid saved answer it records the delivery proposal before any check: it shows the source and target commits, the remote state, origin's batch regression state, the remaining writes, the proposed operation, and the command that records the answer.
   When the effective workflow requires merge approval, ask the merge question then, record the operator's explicit answer with the printed `./adlc approve <slug> --object merge --prepared <proposal-id> --answer go --summary "<delivery and follow-up decisions>"` command (which saves the answer even if delivery is temporarily ineligible, such as a conflict after the target moved), and run `./adlc merge <slug>` again.
   With the saved `go`, it builds the merge candidate (origin's selected target branch — `origin/HEAD` or `--base-branch` — merged into the feature branch), validates the candidate's records with the candidate's own `./adlc validate` and stops before the delivery check when one is invalid, runs the delivery check of the candidate, commits the evidence, and writes to the feature branch only until the check passes.
   It reads and writes no checkout of the target branch, so unrelated files in the primary checkout never stop it.
   A suite with no narrow answer is deferred to the batch run after delivery: the evidence says `short checks passed; full regression pending`, and nobody requests a whole tier (the batch regression in the [ADLC guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20guide.md#verification-delivery-and-batch-regression)).
   Valid completed cases retain their original evidence across repairs; failed, affected, new, and unfinished cases rerun.
   When the check passes, the same command publishes the feature branch, creates the merge commit from the tested candidate without a working tree, pushes the selected target branch, and for a linked feature posts the completion comment and completes the Linear issue, never force-pushing; it asks no second question, and it prints each deferred suite and its reason.
   A failed case, failed check, or conflict merges nothing while keeping the saved `go` intact: after technical repair and any required post-close review, run `./adlc merge <slug>` again without re-asking the merge question.
   When a post-close repair changes non-inert repository files outside the feature workspace (for example `src/app.py`), `./adlc merge <slug>` refuses delivery (both attended with saved `go` and unattended under `no-stops`) until a new `code-review` (plus `code-security-review` at `high` risk, and `resolve` when findings open) covers every post-close code commit.
   Run `./adlc critic launch <slug>`, and `./adlc begin next <slug>` for a resolve, to complete that post-close review without repeating `close`, losing `status: closed`, or clearing saved `go`; target advances, transient retries, inert or workspace-only commits, and clean target merges need no new review.
   An interruption keeps the saved answer: run `./adlc merge <slug>` again.
   One saved `go` covers delivering this feature to its repository and target branch through technical repairs, conflict fixes, review and test fixes, failed or retried checks, moving target branches, ADLC version and policy-format changes (including existing legacy records), configuration and regression-status changes, contention, restarts, and routine metadata updates.
   Every write still requires exact current source, target, clean feature checkout, required post-close review coverage, and complete passed short checks on one known tree.
   Each outer command shares at most three candidate attempts with its subprocesses; exhaustion is a retryable exit 1 with approval retained.
   Retry technical failures with the same saved answer; completed Git and Linear writes are read back and never repeated.
   Only a genuinely new operator decision (a different feature, a respecification for a changed requirement, a different destination branch or push destination, write escalation beyond approved writes, a change of product intent, an explicit `stop`, or a new paid operation) requires asking again.
   `--answer stop --reason "<operator words>"` suspends delivery across restarts, repairs, upgrades, and unattended-mode switches until explicitly replaced; `--answer explain` keeps the decision pending and restores no authority.
   After the push it fast-forwards the local target branch only where Git does that without changing an uncommitted file; otherwise it reports that the local branch lags, and the delivery is complete.
   The Lead does all of this after `close`, and asks the merge question in its terminal before the merge check.
3. After a merge you made by hand instead, run `./adlc task merged <slug> --summary "<two to four sentences>"`: it verifies the merge and, for a linked feature, posts the completion comment and completes the Linear issue.
4. Archive and workspace removal require separate authorization.
   When authorized, archive in the primary checkout on the default branch, after the merge: run `./adlc archive <slug>`, which moves the record and commits it, then push.
   Before the removal, read the Lead's terminal of the workspace (`orca terminal read`), and remove the workspace only when the Lead finished its turn after the delivery and waits for input.
   A merge commit on the default branch does not show that the Lead finished: it still posts the completion, records its last observations, and reports in its terminal; on 2026-11-18 a removal during these steps lost a final report.
   Remove the workspace from a project checkout with `./adlc worktree remove <slug>` on the local machine, or `./adlc worktree remove <slug> --environment <machine>` on a paired Orca host.
   The command resolves the feature worktree inside the current project on the selected host and calls `orca worktree rm --worktree <selector> --run-hooks --delete-branch --json` once, so cleanup hooks always run without the caller remembering flags.
   Finishing or merging a feature never triggers removal automatically.
   `--run-hooks` runs the archive script of `orca.yaml` in the worktree before the removal; raw `orca worktree rm` skips the script without that option.
   The removal in the Orca window runs the script too; only the command line was tried, on 2026-11-15 with Orca 1.4.259.
   The script does the cleanup that Orca's removal does not do:
   - It runs `./adlc worktree archive`, which releases the browser page that ADLC retained for the feature.
   - It runs the repository's own cleanup, for example the removal of a per-worktree database.
   - Further cleanup, such as deleting the remote feature branch, belongs to the repository's own script.
     ADLC does not delete remote branches.

   A failed step stops the removal with the error `worktree_archive_hook_failed` and the script's output, and Orca keeps the workspace; earlier hook steps may already have run.
   `./adlc worktree remove` propagates the error and diagnostic output without retrying, forcing, or waiving the failed hook.
   Repair the named cause and run the same command again: the script skips the steps that are already done.
   Pass `--allow-failed-archive-hook` to raw `orca worktree rm` only when the operator accepts the loss that the output names.
   `--delete-branch` deletes the local branch when Orca proves that it is merged.
   A removal that succeeds needs no entry in the operator note: an entry for each removal needed an agent, a commit, and a push every time, and it recorded only that the standard steps ran.
   Record a failed step and the operator's decision about it.
   For an external worktree Orca cannot remove, do the script's steps by hand in the worktree, then run `git worktree remove <path>` and `git worktree prune` in the primary checkout.
   Preserve the completed ADLC record through the merge.


## Known Orca behaviours

- **Hooks in a running session.** Editing hook or launch files on disk does not load new hooks into a session that already runs.

- **A native question closes with no answer.** Codex closes its `request_user_input` form after 120 seconds outside Plan mode, so ADLC turns that form off and a Codex Lead asks as the final message of its turn ([openai/codex#28969](https://github.com/openai/codex/issues/28969) requests a setting).
A Claude Code Lead follows the [bounded presentation procedure](operator-questions.md).
Its saved decision remains pending.
Operator waits are tracked solely through `.operator-question.json`, written by the Claude Code `AskUserQuestion` hook or the Codex `Stop` hook.


- **`claude · message:system:init` in the session view.** Orca's native chat labels Claude Code's normal startup event (`type: system, subtype: init`) with an error tone because it has no renderer for it.
It is not an error; the terminal view shows the session running.
Orca tracks the missing system-message rendering in [stablyai/orca#15341](https://github.com/stablyai/orca/issues/15341).
- **Managed hook overhead.** Orca installs one 2,966-character hook command for twelve Claude Code events in `~/.claude/settings.json`.
Claude Code can echo that command in every hook result, which inflates a long session's context; [stablyai/orca#20845](https://github.com/stablyai/orca/issues/20845) records the measurement.
Check `/context` in a long session; if hook text dominates, update Orca, or shorten the commands to `/bin/sh ~/.orca/agent-hooks/claude-hook.sh` until the fix ships.
- **A replayed setup.** Orca types a new worktree's setup as `bash <repo>/.git/worktrees/<name>/orca/setup-runner.sh` into its Setup terminal, and it can replay that command in a new tab when it restores the worktree's layout.
A setup script that keeps an existing environment makes a replay safe.
Close that tab once it is back at its prompt.
- **A worktree stuck under `.orca-preparing`.** A failed create leaves a locked detached worktree.
Clean it in the primary checkout: `git worktree unlock <path> && git worktree remove <path> && git worktree prune`.
- **An editor tab opens again after you close it.** This occurs when two Macs are paired in Orca ([stablyai/orca#17778](https://github.com/stablyai/orca/issues/17778)).


## Where the authoritative Orca facts live

Orca first shipped in 2026 and releases continuously, so no agent's training data describes it correctly and no answer from memory is trustworthy.
Check these, in this order:


| Question                                                            | Source                                                                                                                                                                                                                                                                                            |
| ------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A CLI command, its flags, examples, and caveats                     | `orca agent-context --json` — 236 commands, schema v1, filter it with `python3 -c` or `jq`                                                                                                                                                                                                        |
| How to drive worktrees, terminals, handoffs, the browser, artifacts | `orca skills get orca-cli`, plus `--references` for its reference files                                                                                                                                                                                                                           |
| A disposable per-workspace environment recipe                       | `orca skills get orca-per-workspace-env`                                                                                                                                                                                                                                                          |
| Supervised workers, task graphs, decision gates                     | `orca skills get orchestration`                                                                                                                                                                                                                                                                   |
| A product behaviour, a setting, or a UI location                    | [https://www.onorca.dev/docs](https://www.onorca.dev/docs): `model/worktrees`, `settings`, `cli/reference`, `cli/skills`, `agents/claude-code`, `agents/hooks-memory`, `review/diff-viewer`, `troubleshooting`                                                                                    |
| What changed in this build                                          | [https://www.onorca.dev/changelog](https://www.onorca.dev/changelog) for the installed version (`orca --version`)                                                                                                                                                                                 |
| Undocumented behaviour, or a bug you hit                            | Search [https://github.com/stablyai/orca/issues](https://github.com/stablyai/orca/issues); the `orca.yaml` and `.worktreeinclude` rules are undocumented upstream ([#18094](https://github.com/stablyai/orca/issues/18094)), which is why this page records what was verified from the app bundle |
| How an earlier session solved something here                        | `orca search "<exact phrase>" --json`, once Agent Session History is on                                                                                                                                                                                                                           |


Keep the guides current: `orca skills update --all` after an Orca upgrade, because each guide is version-matched to its CLI.
The eight bundled guides are installed globally in `~/.agents/skills/`, symlinked into `~/.claude/skills/`, so every Claude Code and Codex session can load them by name.

## Repository setup and harness hooks

Initialization merges `orca.yaml` rather than replacing project actions or unrelated keys.
The setup action runs project prerequisites, then `./adlc worktree setup`; archive includes `./adlc worktree archive`.
`setupAgentStartupPolicy: wait-for-setup` makes setup complete before an agent starts.
Orca reads repository scripts from the primary checkout, so validate the approved settings in a disposable worktree.
Use literal paths in `.worktreeinclude` for required ignored project files; Orca does not expand globs there.

The setup agent sets the repository's remote default base ref with `orca repo set-base-ref`, installs the applicable Orca skills, and checks placement and branch naming by observation.
Only the person changes Workspace Directory, Branch Prefix with auto-rename off, and Ask Before Deleting Workspaces.
An app setting that the CLI cannot observe remains a reported person action.

### Harness hooks and manual Codex sessions

ADLC installs hooks for question checks, actual answers, and record protection.
Claude Code loads its project hooks from `.claude/settings.json`.
ADLC passes `.codex/adlc-worker.hooks.json` to the Codex Lead session that it starts.
That session enables hooks and uses `--dangerously-bypass-hook-trust`, which trusts all enabled discovered hooks for that invocation, including user hooks.
Manual Codex sessions do not receive those managed hook files automatically.
A running session keeps its loaded hooks; start a new session after a hook change.

Initialization merges these repository `.codex/config.toml` settings while preserving unrelated settings:

```toml
include_collaboration_mode_instructions = false

[features]
default_mode_request_user_input = false
```

Fresh trusted manual sessions load them without command-line overrides.
The first disables the built-in collaboration instruction block; the second disables the form that can close with an empty answer.
ADLC questions appear in text and need an actual reply.
An untrusted checkout can ignore project configuration; report that condition rather than claiming the settings worked or changing trust silently.

Initialization installs no command allow rule.
The optional repository rule requires a separate informed owner answer, as the [setup guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md#choose-the-optional-codex-rule) explains.
It allows repository-modified ADLC runner, configuration, and test code to execute outside the sandbox and potentially read or transmit workstation credentials.
A committed rule applies to every trusting user.
The optional rule retains prompts for `heavy-run` and `spend run`, with or without `--use-lock-pin`.
Other ADLC commands can still execute code.
Declining continues with existing approvals and grants no lifecycle approval.

## Release changes in running features

`./adlc orca start` fetches the selected remote base branch (`origin/HEAD` or `--base-branch`) before creating a new feature worktree, and `./adlc merge` synchronizes `.adlc/local/` when merging the target branch brings a new `.adlc/lock`.
Running features stay on their worktree's pinned release across ordinary stage transitions.
After a merge of the default branch brings a new `.adlc/lock`, only the Lead switches its feature to that release, with `./adlc sync` ([Release activation](commands.md#release-activation)).
The open run and uncommitted work survive the switch.
No update requires interrupting a session or repeating its stage.
