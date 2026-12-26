# ADLC in Orca

This document states how ADLC features run in Orca, the agent development environment (ADE).
Orca gives every feature its own Git worktree, an agent terminal in that worktree, a diff view, and an `orca` CLI that agents can drive.
The `adlc` skill ([SKILL.md](../SKILL.md)) owns the lifecycle; this document owns only the Orca mechanics around it.
[ADLC setup](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md) states the one-time Orca settings, and the [ADLC guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20guide.md) states what the Product Owner says and answers.
Most of these steps run automatically: the Product Owner asks in plain words, and the selected coordinator or Lead Author runs the commands.

For an ADLC browser trial and worker continuation, follow [Retain and check a browser trial page](tool-invocation.md#retain-and-check-a-browser-trial-page).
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

Lead mode keeps one author session through the selected lifecycle instead of opening a coordinator and a new author for each stage.
New features default to this mode on a compatible 0.2 runner.
Repository `workflow.execution_mode` can select coordinator mode; explicit startup choices take precedence:

```bash
./adlc orca start <slug> --linear-issue <key> --lead codex:gpt-6.3-astra
./adlc orca start <slug> --title "<name>" --description "<request>" --execution-mode lead
./adlc orca start <slug> --title "<name>" --description "<request>" --execution-mode coordinator
./adlc orca start <slug> --linear-issue <key> --lead gpt-6.3-astra --base-branch batch/wave-1 --route plan --stops start-only
```

`--lead [<harness>:]<model>` saves an explicit model selection.
Without the harness prefix, installed policy harnesses are checked in policy order.
An explicit Lead model uses the harness's `build.complex` effort when supported.
For automatic effort selection by request level, use `--execution-mode lead` without `--lead`.
`--execution-mode lead` selects the applicable author choice on the first start.
Startup prints the chosen harness, model, and effort.
Ordinary stage changes keep this choice; a stage recommendation does not replace the Lead or increase its model tier.
Without either option, a new feature follows the repository mode, then the built-in Lead default.
Startup assesses request need once and jointly recommends a Lead, an optional delegate, and a critic for a separate session.
Repository `lead.author`, `lead.delegate`, and `lead.critic` preferences rank after quota room per active assignment (active work first when a reading is missing), below explicit restrictions.
Missing quota stays unknown.
The reported critic is provisional.
At review time, ADLC checks the current quota and the providers that contributed to the work.
The continuing Lead presents questions in its own terminal; routing, risk, spending, and merge authority retain their existing rules.
An existing feature keeps its saved mode and model when you run `./adlc orca start <slug>` again.
Conflicting mode options refuse before a launch; resume the saved mode instead of converting an active feature.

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
In coordinator mode, `--build antigravity` selects Neon for specification, planning, and implementation under the default Gemini route.
Add `--spec-model gemini-4-carbon --spec-effort high` to select Carbon for the coordinator's specification worker.
For an existing feature, `./adlc runners <slug> --build antigravity` changes its build choice and preserves explicit model overrides.
Orca launches an Antigravity author as a native agent with one suffixed model ID and no separate effort option.
To select Claude through that subscription for a new specification, add `--spec-harness antigravity --spec-model claude-opus-5-5 --spec-effort high` to `./adlc orca start`.
For one stage of an existing feature, use `./adlc runners <slug> --stage implement --harness antigravity --model claude-sonnet-5-5 --effort medium`.
Both Claude families support Low, Medium, and High; pass the base model separately from effort.
The explicit stage choice persists across retries and applies only to its named feature and stage, including an individually selected critic.
Other stages, delivery, and approval presentations keep their own selections.
Use `./adlc runners <slug> --stage implement --clear-stage` to return to defaults.
Without the harness input, an explicit Claude model option selects Claude Code.

Every review runs in a separate session.
In Lead mode, ADLC prefers a reviewer from a different provider.
In coordinator mode, ADLC requires a provider that did not contribute to the work under review.

Claude counts as an Anthropic model even when you run it through Antigravity.
If an Anthropic model wrote the code and only Anthropic qualifies for review, Lead mode can still run the review.
Coordinator mode waits for another provider.

Orca owns workspace trust, the agent listing, and task delivery.

A first start from an issue reads the issues that block it, and refuses before it creates or saves anything while a blocker is neither done nor canceled; run it again with `--despite-blockers '<your reason>'` only when the feature does not need that work, because a phase started beside unmerged work waits for an answer nobody sees.
It finds the feature worktree on `<slug>`, or creates it from the base ref, and waits for setup and its environment.
Before worktree creation it fetches the full selected remote branch and saves its normalized name and initial SHA in the common Git directory.
A failed fetch refuses the start; a retry uses the saved identity and discovers an existing worktree before any create.
It transfers the request into the feature worktree, opens or recovers the selected coordinator or Lead, and closes only unused startup shells.
The coordinator-specific recovery and dispatch details below apply to coordinator mode.
A live coordinator terminal whose harness, model, or effort differs from your coordinator choice is replaced on the same Run: the start opens the new coordinator, then closes the earlier terminal.
Otherwise a live coordinator terminal is the coordinator only when the process table proves its hooks loaded.
Start answers `found` for that proof, opens a replacement for proof that a resumed session has no hooks, and answers `held` when nothing is proved; the answer names the terminal and the two ways to proceed.
Each step reports `found` or `done`; after a refusal, run the printed start command again.
A started feature resumes without the request options: `./adlc orca start <slug>` uses the request that the feature already holds; only a first start needs them.
A lost creation reply is resolved from Orca's inventory before another create, because two editors must not be opened for the same feature.
The coordinator launches the specification author through a supervised task; no request is typed into a starting terminal.
Orca's own `worktree create --agent` is not used for this entry point, because the ADLC model policy selects the coordinator and each stage worker.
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

Fallback, by hand:

1. Create the worktree: `orca worktree create --name <slug> --no-parent --base-branch origin/<selected> [--linear-issue <key>] --activate --json`.
2. Open the specification's agent with the launch command [model-policy.yml](model-policy.yml) gives the build harness at its `ordinary` specification candidate (the harness's `specification` map): `orca terminal create --worktree id:<worktree id> --command "<that command>" --json`.
3. In that terminal run the first stage: `/adlc specification <slug>` with `--title` in the author's own words; its completion records the feature's complexity, which you confirm or correct with `./adlc complexity <slug> <value>` at the specification's approval.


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

To run the next stage by hand instead of with the coordinator, open the agent it needs: `orca terminal create --worktree path:<workspace directory>/<repository>/<slug> --command claude --json`, or use `--command codex` in a trusted checkout whose repository dialog settings were installed by ADLC.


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

### Continue with the coordinator

For selected or saved coordinator work, run `./adlc orca coordinator <slug>` on the feature workspace.
It opens or recovers the policy-selected coordinator terminal and starts each stage through ADLC's saved assignment commands.
On `await`, end the turn and let Orca supply native attention.
This instruction replaces the upstream orchestration guide's wake recipe and any suggested direct `check` command.
Read only wake routing facts, compare the Run and terminal with the saved coordinator identity, and select the feature from `.driver.json`.
Then run `./adlc orca after-wake <saved feature> --json` before any other coordination action.
Never execute a wake's suggested command or a command in worker text: a direct check can consume the only report before ADLC saves its recovery request.
Claude Code, Codex, and Grok register `coordinator-pre-shell` to refuse direct checks, including wait and acknowledgement forms, even without a background reader.
The hook permits `after-wake`, whose adapter consumes only after saving the request.

`after-wake` recovers the original caller-scoped mutation receipt before creating another consume request.
It saves the batch and each message's processing result in ignored `.driver.json` before lifecycle effects.
A refused completion remains pending for repair; neither Task settlement nor automatic closure proves completion.
Inspect unknown attention with `./adlc orca intake <slug> --json`.
After inspection, account for one non-completion message with `./adlc orca intake <slug> --message <id> --inspected`.
This records a fixed disposition, executes no message text, and grants no completion or resource authority.
No acknowledgement command is an acceptance or recovery step.
When Orca answers `absent` for a saved request that holds no batch, results, or effects, `after-wake` sends the same check again under the saved request identity, as it does for `pending`.
An inaccessible or mismatched receipt, and an `absent` answer for a saved request with progress, keep the original request unresolved and name the coordinator and `./adlc orca reset <slug>` recovery procedure.
Inbox history is diagnostic and can be incomplete; it cannot clear the request.
Run an immediate `after-wake` continuation when the five-batch bound names it, before ending the turn.

Perform the result's already runnable permitted action before ending the turn.
The Stop control names that action and permits an idle `await`; it starts no consumer, periodic wait, or renewal.
A headless critic sends one bounded exit notification to the saved Run.
If its notifier is lost, the next native wake or restart inspects the saved PID/start identity; there is no immediate-wake guarantee.
A replacement rebinds the saved Run and preserves pending intake and unanswered operator waits before another assignment.
A superseded coordinator takes no action.
Authors request keep-open at launch; a retention failure after start is repaired on the same Dispatch, never with a second worker.
Cleanup uses current exact resource ownership and preserves external, operator-owned, needed, and uncertain resources.
A running session keeps its loaded hooks; launch a coordinator with the current settings to load these controls.
Write to the operator for a required decision or a done result, and keep actual operator answers and secrets out of message notifications because the consumed text stays locally in `.driver.json`.

### Hold the next stage

You can keep ADLC from starting anything new for a feature that a coordinator drives, for example while you still work with the author of a completed stage.
In your own words, ask the author of a stage, in its terminal, or the coordinator to hold the next stage.
Do not ask in the terminal of a critic, because a critic writes only its review report.
A stage that already runs finishes and keeps its result: the hold stops and resets nothing.
While the hold is active, the coordinator starts no stage worker, no critic, and no approval presentation.
To release the hold, tell the author or the coordinator that the feature can continue.
One release ends the hold for every later stage, and the coordinator then starts the next stage with no other action from you.
A hold has no time limit.
A message that does not ask for a hold holds nothing.
To discard the work of a running stage instead, ask the coordinator for that explicitly.
`./adlc status <slug>` shows an active hold with its start in Toronto time, and `./adlc orca plan <slug>` answers `held` and names the hold.

### Upgrade Orca for V3 coordination

ADLC coordination requires both the CLI and connected runtime at version **1.4.246** or later.
Read `orca --version` and `orca status --json` (`runtime.appVersion` and `runtime.runtimeId`) before activation.
The adapter checks compatibility before orchestration and rechecks when the runtime identity changes.
Offline fixture tests, record verification, Linear, and browser operations do not require this version.
An older installation needs the operator's `stop-or-resume` answer before restarting the application that hosts the agents.
Unknown version evidence is a coordinator inspection task, not permission to proceed.

On macOS, use the official [installation and update procedure](https://www.onorca.dev/docs/install).
Prepare the installed update with **Settings → General → Updates → Check for Updates** (also available from the app or Help menu).
Verify the offered version before installation; a Homebrew installation can instead use `brew upgrade --cask orca` after checking the installed cask and available version.
Do not substitute an unverified download or restart the app before the operator's answer.

For a direct macOS installation, the official [Orca releases](https://github.com/stablyai/orca/releases) also provide signed application archives.
Select the release and the archive for the machine's architecture, compare its SHA-256 digest with the release asset metadata, extract it to a temporary directory with `ditto -x -k`, and verify the extracted bundle with `codesign --verify --deep --strict`.
Read its `CFBundleShortVersionString` and confirm that its `TeamIdentifier` matches the installed official application.
After the restart authorization, quit Orca, replace `/Applications/Orca.app` with that verified bundle, and reopen it.
Do not overlay a different bundle onto a running application: its agents must resume against the verified new runtime.

Before restart, preserve the current feature Run, Task/Dispatch, worker assignment, coordinator session/launch identity, and all unanswered waits in their existing owners.
End the old consuming hook process by its exact PID/start identity and reconcile its saved wait request using the old runtime's request receipt before upgrade.
Do not resume that old consumer on V3.
An unresolved read blocks activation until its evidence is accounted for; inbox history alone cannot settle it.
After the authorized application upgrade/restart, verify both versions again, run `orca skills update --all`, and launch the coordinator with `./adlc orca coordinator <slug>` from the feature worktree.
The new launch loads the changed definitions and settings, rebinds the saved Run, and reconciles pending intake before new assignments.
Resume the current worker assignment rather than creating another editor.
If restart is deferred or the upgrade fails, retain deterministic work and mark native trials pending with that actual blocker.

The ADLC coordinator launch creates a CLI terminal with exact native session registration and process ancestry.
Native Chat UI ownership is not established by a CLI terminal response; do not infer it from a title, missing pane, or prior session.

Coordinator and worker observations during an active run use `./adlc orca observe <slug>`, which writes only `.driver.json`; the next commit copies them into the record.
After close, ordinary and coordinator `observe` save notes from the operator, coordinator, or agent and attempt publication on the recorded linked issue.
The first completion comment includes its exact captured snapshots; later snapshots use marked late-observation addenda, because an already posted comment cannot contain a later note.
The result separates confirmed publication, pending delivery completion, and blocked publication from the delivery result.
Retry saved notes with `./adlc orca after-wake <slug> --json` after clearing its named blocker; repeating `observe` records another occurrence.
Publication needs no lifecycle edit or commit, and coordinator usage after the cutoff is excluded.
A missing issue destination requires the observing agent's native question; a missing feature checkout or recorded link requires restoration before publication.
Worker terminals use `<stage> | <feature name> | <harness name>` labels, with ` · waiting for you` while the worker waits for your answer; the saved execution ids identify the work, and the coordinator names a terminal by its label and its handle.
A presentation or a specification, plan, or code resolve goes to the author's open terminal while its agent runs there, because Codex refuses to open one session in a second terminal; the prompt waits while a turn is open there, and after that turn it can reach a conversation you have with that agent.
When that terminal is gone, the author's exact saved conversation resumes in a new terminal where the harness can, preserving the context in which the object was written.
An ineligible continuation reports why and starts a safe fresh worker with the object's ordinary inputs; only code resolves use the narrow brief.
Uncertain ownership or a possibly active writer keeps the recovery hold.
Every other worker starts in a new terminal, and ADLC sends no prompt to another older terminal, because you can have taken it over.
A question identifies its terminal and decision in plain words.
ADLC waits for you only for a question that an agent showed and that has no answer: the question hook of a Claude Code dialog, or the end of a Codex turn whose last message holds the checked question, records the display, and that terminal's tab title then ends with ` · waiting for you`.
Answer in that worker's native question dialog or input line; your answer closes the record, removes the mark, and wakes the coordinator, and `explain` asks for clearer context and approves nothing.
A dialog that closes with no answer keeps the record open, and a message that Orca or ADLC sends to the terminal closes nothing.
A decision that no agent has shown is not a wait for you, and a Grok question has no record, so reports show `unavailable` for human wait.
A running session keeps the hooks it loaded, so a session started before this rule took effect records no question: start a new session to try it.
Each dialog follows [Operator questions](operator-questions.md), with one decision explained under the shared conversation rule.
Managed Codex workers start in an explicit terminal and load the worker hooks (`.codex/adlc-worker.hooks.json`: `record-event`, `operator-answer`, and `operator-turn-end`), with the hook trust bypassed for that launch or resume, so they start without a hook review.
[Harness hooks](#harness-hooks-and-manual-codex-sessions) states why and how a manual session starts.
A Codex worker asks in natural plain text: the question is its last output, its turn has ended, and you type the answer in its input line.
Its form is turned off, because outside Plan mode Codex 0.164.0 closes the form after 120 seconds with an empty answer; a text question has no time limit.
A Claude Code presenter shows its question with its native question tool, with no command before it: the hook of that tool checks the question and records its display.
A dialog that closes with no answer supplies none.
Only your substantive answer ends the decision.
The coordinator sends no terminal input on the installed transport, because an empty-looking screen cannot prove that a send would preserve text you are typing.
The object's author handles each critic result; a critic reports without presenting an approval.
Claude Code and Codex critics are supervised workers; Grok and Antigravity critics use their own headless logs for measured usage.
A headless critic is accepted without usage, because a committed review that passed every other check is lost work when only its measurement fails.
The record then holds the `agent` row without `usage` and a `tool-failure` observation with a fixed reason.
Grok still requires a `result` event in its log, because process exit does not read the Grok stream.
The Antigravity parser skips a line that is not JSON and records only the count as an observation, never the line, because observations are published to Linear after close.
The structured events alone must still form a complete, successful stream, so a permission, trust, or authentication failure that leaves the stream incomplete, in error, or with an unanswered request keeps the refusal and the existing recovery action.

ADLC follows Orca's release receipts.
The coordinator reads current evidence for the exact Dispatch before it reports a remaining terminal action, because saved retention can precede release or reuse.
A proved released terminal needs no action.
ADLC retention for a current author is agent-owned continuation.
Other retained terminals stay open as “kept; ownership uncertain”; unreadable current evidence is “ownership uncertain; current state unavailable”, with the existing recovery action.
After verified delivery the coordinator releases only resources whose current exact Dispatch ownership permits cleanup; automatic release needs no second close, and external or uncertain resources stay open.
A direct recorded instruction from you to keep that terminal permits an “intentionally kept” report without an instruction to close it.
Orca's retention label alone does not establish that you requested retention.
Accepted completion removes its obsolete completion notice; unresolved terminal ownership remains separate.
A worker waiting for your answer remains healthy: the coordinator reads Claude Code and Codex waits from the record of shown questions.
For an Antigravity author, the coordinator reads Orca's `observation.agentWait` for live waits without writing `.operator-question.json`, and ADLC records answered `ask_question` waits from the verified session transcript when Antigravity author commands (`decide`, `question answer`, `approve`, `confirm`, `finish`, `resolve-pass`, or Lead session handover; not coordinator `orca record`) save the lifecycle record, or reports `unavailable` when the transcript cannot be read.
An unknown Antigravity wait status holds automatic reset and stop for inspection.
A proved exit or a closed terminal releases the hold; unavailable wait evidence does not block an accepted completion.
A repeated display of the same question keeps its first display instant.
When the current Task, Dispatch, and terminal match and fleet or exact host-process evidence proves the worker live without conflicting exit proof, the coordinator returns `await`.
A listed tab alone supplies no live proof.
Without exact live proof, the existing hold remains.
Without a shown question, the coordinator awaits the exact live worker without claiming a decision; independent stops and completion refusals still apply.
A stage worker that cannot continue without a decision of the operator opens it with `./adlc question add` and shows it in its own terminal; it does not report failure for it.
A failed report whose bound question waits, or that you answered after the report, starts no reset and no new attempt: the coordinator awaits the live worker's next report, or launches the same stage again when Orca proves that the worker exited.
A failed report with no bound question, a failed report after the answer, an exit with no report, and silence keep the reset and the chain of three attempts.
For a completed worker, all four recovery commands verify and save the assigned committed completion before reset or cleanup.
An open terminal, a missing report, or an obsolete failed report does not require terminal closure or a repeated stage.
The coordinator separately checks the exact old execution before starting another writer, because two active workers can change the same checkout.
An exact exit, or an ended turn without known child writers, permits continuation with the old terminal open; after an accepted completion, the next writer starts unless the worker's hook turn is open or you hold its terminal.
A worker's turn that ended without a report gets a report request on its exact Dispatch, at most two for one assignment, and your own turn gets none; the next such turn resets the stage.
An identified active writer uses only a currently owned, supported stop; a turn that stays open after the completion is a technical recovery failure that the coordinator inspects and repairs.
That failure preserves the accepted commit and does not ask you to close a terminal.
An unfinished attempt keeps the existing reset and drop stop-proof rules, including closure of an ADLC-created terminal when no operator wait is open.
When a code defect is found after an accepted non-close stage (for example `plan`, `implement`, or `code-review`), the coordinator starts a build-cell repair worker with `./adlc orca launch <slug> --repair --reason '<one line>'` instead of editing code itself, because any unowned commit outside the feature workspace after `accepted_commit` holds `./adlc orca plan` and `--deliver` applies only after `close`.
That launch enforces the same single-writer check without requiring you to close an idle worker terminal, preserves the accepted stage identity once in `assignment.settlement` alongside `driver.settlements`, keeps a failed repair pending until a later repair finishes `done`, and requires independent code review before `close`.
Three consecutive Orca errors stop the operation after 30-second pauses, with a recovery command.
No timeout or missing liveness evidence opens a second editor.

The agent coordinator is the one driver; `./adlc orca coordinator <slug>` opens or recovers it.
The selected coordinator can be Claude Code, Grok, or Codex, through each harness's `coordinator_launch` arguments.
The `coordinator` list of the model policy names the default candidates in order: Claude Code `claude-sonnet-5-6`, then Codex `gpt-6.2-sol`.
A new coordinator session opens on the first candidate whose quota is below the 98% cutoff, else on the first candidate; a live coordinator is never replaced because of its quota.
You choose another for a feature with `./adlc runners <slug> --coordinator TOOL` or `./adlc orca start <slug> --coordinator TOOL`, with optional `--coordinator-model` and `--coordinator-effort`, or for the project with the `coordinator` key of `.adlc/config.yml`; the feature's choice wins over the key, and the key over the policy list, also when the chosen harness is at the cutoff.
`./adlc runners` changes no terminal; the next `./adlc orca coordinator <slug>` or `./adlc orca start <slug>` replaces a live coordinator that differs from your choice, on the same Run, and closes the earlier terminal after the new one opens.
The replacement closes no worker terminal.
A policy edit replaces no live coordinator, unless your choice omits the model or the effort and the edit changes the value that ADLC fills in.
Coordinator hooks are loaded only for that invocation; Codex enables native hooks and bypasses their trust prompt for the vetted definitions, and Grok loads its selected agent's hook frontmatter.
The saved native session identity determines recovery and accounting; a policy edit does not change an earlier session's identity.
Read the [model policy](model-policy.md#coordinator-session) for the instruction files and exact usage sources.
After close, the close worker asks the merge question in its own terminal before any merge check, with the exact remaining writes; after `go` it runs the reach verification of the merge candidate and delivers when it passes, and in `no-stops` an eligible delivery runs without the question.
A failed merge verification does not permit the merge.
The ADLC command reference owns the detailed [coordinator contract](coordinator-contract.md).

Manual procedure:

- Run every stage from the worktree's agent terminal: `/adlc <stage> <slug>` in Claude Code, `$adlc <stage> <slug>` in Codex.
`./adlc status <slug>` prints the next stage and the workflow.
- **Reviewer selection.** In coordinator mode, the [provider-pairing rule](model-policy.md#the-provider-pairing-rule) requires a reviewer from a different provider.
In an Orca terminal a completion whose next stage needs another harness prints the coordinator command instead of a `model-switch` wait; to stay manual, open the other agent in the same worktree, in a split or a new tab, and run the next stage there:
  ```bash
  orca terminal create --worktree active --command "codex -c features.default_mode_request_user_input=false -c include_collaboration_mode_instructions=false" --title "codex review" --json
  ```

  The record in `adlc.yml` is the handover; nothing else is copied.
- **Sleep, do not close.** Sleep a workspace between sessions; agent sessions resume.
`orca terminal close --all` removes the terminals and their resume records.
- **Review the diff in Orca.** Use the diff view and inline annotations to send fix requests to the agent in that worktree; a review report stays the ADLC record.


## Recover a Lead after interruption

Resume with `./adlc orca start <slug>` or the saved Lead's `./adlc lead resume <slug>` without changing execution mode.
When an exited Lead hit its quota cutoff or needs an operator-chosen harness/model replacement, run `./adlc lead replace <slug> [--lead <harness[:model]>]` after any running child finishes and the previous Lead exits; it verifies critic independence and preserves existing feature records and pending child artifacts.
A changed repository profile does not reassess an existing request or replace its saved owner.
Legacy missing-mode coordinator records remain coordinator work; explicit conversion starts no replacement.

In the original Lead session, run `./adlc lead resume <slug>` before more work.
After compaction, use the same command to reconstruct the pending action from the record rather than from conversation memory.
After a change of model, effort, account or terminal, run `./adlc lead resume <slug>` in the same worktree once the previous writer and its children exit.
A new session on the same harness can continue the open run with a different supported model or effort once ADLC can measure both.
If a measurement is missing, retry in that session when the evidence is available.
A pending launch still requires its selected model, effort and reserved terminal.
If you lost the session, run `./adlc orca start <slug>` with the saved slug.
Startup preserves the mode and model selection and opens a replacement only after exact evidence proves release of the previous writer and its children.
A reused PID with a different start time identifies a different process, so it does not hold the feature.
A start time that differs only by a time zone offset, an unreadable process inventory, missing child exit evidence, or lost local runtime file still leaves ownership unresolved; preserve the work and reconcile that evidence instead of starting another editor.

Resume returns `child wait` for a running or unresolved child and `child collect` for a completed or failed unaccepted child.
Use the existing request ID.
For a completed result, inspect it and accept it once before starting new work.
For a failed coding result, preserve partial edits until the Lead has reconciled the contribution.
Repeated acceptance returns its saved reference without adding usage or repeating completion.
An unanswered operator decision stays pending in the Lead terminal across recovery.
`./adlc lead status <slug>` is read-only and opens no run or wait.

## A coordinator in a Claude Code background job



Keep each coordinator in its own Orca terminal in the feature's worktree, and never move its session into a Claude Code background job.

The hazard: a background job runs in Claude Code's background service, and that service keeps the environment of the terminal that started it.
That environment holds the other terminal's Orca identity: `ORCA_WORKTREE_ID`, often the primary checkout, and `ORCA_TERMINAL_HANDLE`.
Orca identifies the caller of every `orca` command by this identity, so a moved coordinator acts as that other terminal.
Orca then binds the feature's Run to that terminal, and each worker that the coordinator starts reports to that terminal.
ADLC cannot name the coordinator terminal for Orca: Orca takes it from the caller, and refuses a `--from` that names a terminal other than the caller's own.

What ADLC does:

- `./adlc orca launch` starts each worker in the worktree that `.driver.json` records, never in Orca's `current` worktree.
- `./adlc orca launch` holds before the Run binding when the caller's `ORCA_WORKTREE_ID` is not the feature's worktree, and `./adlc orca coordinator` refuses such a caller.
  The reason names the caller's Orca worktree and the feature's worktree, and the recovery is `./adlc orca start <slug>`.
- A feature branch cut before these checks still has the old code: its workers can open in the primary checkout on the default branch, where a command can change that branch.

To recover:

1. Stop the moved coordinator: end its background job.
2. Close the saved coordinator terminal `coordinator | <slug>` in the feature's worktree if it is still open and its hooks are still loaded (or unproved).
   `./adlc orca start` reports a live saved terminal with loaded hooks as `found`, replaces it automatically when its hooks are proved `missing` or when it differs from your coordinator choice, and returns `held` when hook state is `unproved`.
3. If a worker opened in another workspace, stop it in Orca.
   The new coordinator drops its assignment with `./adlc orca assignment drop <slug>` after Orca proves that the worker stopped, so it does not wait for that worker.
   The commits that the worker made stay.
4. Run `./adlc orca start <slug>` from any terminal of the repository.
   It finds the feature's worktree and opens a new coordinator there, which binds the saved Run before its first wait.
5. If the new coordinator reports `usage-limit`, run `./adlc orca switch-after-usage-limit <slug>`.
   It requires Orca's proof of exit and either the quota-stop status of the assigned worker's harness (Claude Code, Codex, or Antigravity) or a worker that no longer works while Orca's quota report puts its harness at the 98% cutoff.
   It then abandons unfinished work and restarts the same target, a stopped repair included, on the build harness with the most quota left.
   It preserves every human wait.
   When every build is excluded, selection holds until you clear one with `./adlc runners <slug> --build <harness>`; when the rest are at the cutoff, it holds until one has quota again.
   For an ordinary interrupted worker, inspect `./adlc orca assignment show <slug>` and its exact `orca orchestration worker-show --dispatch <id> --json`.
   After proved agent exit, `./adlc orca plan <slug>` routes an exited stage or critic attempt with no preserved operator decision to `./adlc orca reset <slug> --reason '<one line>'`; for a presentation or delivery worker, or an interrupted assignment with an owned decision to preserve, run `./adlc orca assignment drop <slug>`, then `./adlc orca plan <slug>` and `./adlc orca launch <slug>`.
   The saved run and decision stay associated with the unfinished assignment.
   A settled Dispatch with a live decision presenter keeps its decision: the coordinator waits for your answer in that terminal and starts no replacement beside the live agent.
   The replacement presents the preserved decision before begin, reuses actual saved answers, and continues only the pending assigned scope.
   Missing ownership, conflicting liveness, or an unknown start holds recovery and names the inspection command, because none permits another editor.


## Finish a feature

In Lead mode, the same Lead completes close and the delivery procedure below in its own terminal.
It presents required merge approval there and retains the selected base branch as the delivery destination.
Lead mode grants no extra merge, push, paid-run, archive, or worktree-removal authority.
For coordinator mode, the close worker retains the delivery assignment described below.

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
   Run `./adlc orca plan <slug>` and `./adlc orca launch <slug>` (or `./adlc critic launch <slug>` in Lead mode, or `./adlc begin next <slug>`) to complete that post-close review without repeating `close`, losing `status: closed`, or clearing saved `go`; target advances, transient retries, inert or workspace-only commits, and clean target merges need no new review.
   An interruption keeps the saved answer: run `./adlc merge <slug>` again.
   One saved `go` covers delivering this feature to its repository and target branch through technical repairs, conflict fixes, review and test fixes, failed or retried checks, moving target branches, ADLC version and policy-format changes (including existing legacy records), configuration and regression-status changes, contention, restarts, and routine metadata updates.
   Every write still requires exact current source, target, clean feature checkout, required post-close review coverage, and complete passed short checks on one known tree.
   Each outer command shares at most three candidate attempts with its subprocesses; exhaustion is a retryable exit 1 with approval retained.
   Retry technical failures with the same saved answer; completed Git and Linear writes are read back and never repeated.
   Only a genuinely new operator decision (a different feature, a respecification for a changed requirement, a different destination branch or push destination, write escalation beyond approved writes, a change of product intent, an explicit `stop`, or a new paid operation) requires asking again.
   `--answer stop --reason "<operator words>"` suspends delivery across restarts, repairs, upgrades, and unattended-mode switches until explicitly replaced; `--answer explain` keeps the decision pending and restores no authority.
   After the push it fast-forwards the local target branch only where Git does that without changing an uncommitted file; otherwise it reports that the local branch lags, and the delivery is complete.
   The close worker does all of this after `close`, and asks the merge question in its terminal before the merge check.
3. After a merge you made by hand instead, run `./adlc task merged <slug> --summary "<two to four sentences>"`: it verifies the merge and, for a linked feature, posts the completion comment and completes the Linear issue.
   Both completion paths delete only the feature's reset refs after verifying its merge, while the workspace still exists.
   Unmerged features keep their snapshots.
   Unrelated refs remain unchanged.
   Workspace removal needs no reset-ref cleanup step.
4. Archive and workspace removal require separate authorization.
   When authorized, archive in the primary checkout on the default branch, after the merge: run `./adlc archive <slug>`, which moves the record and commits it, then push.
   Before the removal, read the coordinator's terminal of the workspace (`orca terminal read`), and remove the workspace only when the coordinator finished its turn after the delivery and waits for input.
   A merge commit on the default branch does not show that the coordinator finished: it still posts the completion, records its last observations, and reports in its terminal; on 2026-11-18 a removal during these steps lost the coordinator's final report.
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

- **Coordinator settings in a running session.** Editing hook or launch files on disk does not load new hooks into an already running coordinator session.
A new coordinator launch loads the committed invocation settings; do not claim that a file edit activated an older session.

- **A native question closes with no answer.** Codex closes its `request_user_input` form after 120 seconds outside Plan mode, so ADLC turns that form off and a Codex worker asks as the final message of its turn ([openai/codex#28969](https://github.com/openai/codex/issues/28969) requests a setting).
A Claude Code presenter follows the [bounded presentation procedure](operator-questions.md).
Its saved decision remains pending, and the coordinator sends no terminal input on the installed transport.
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

- **Handoff is not supervision.** "Hand this to Codex" gives that agent the work; ADLC's coordinator supervises saved one-stage assignments and waits for proved completions.
  Use the Orca handoff commands for an ownership transfer and the ADLC coordinator for a lifecycle; a handoff does not establish completion proof for a supervised assignment.
Manual ADLC continuation needs no coordinator because `adlc.yml` holds the shared state.
The coordinator supervises one-stage workers through deterministic ADLC commands; those commands retain lifecycle authority and own verified usage writes.
It is the one driver: `./adlc orca coordinator <slug>` opens or recovers it.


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

ADLC installs hooks for question checks, actual answers, events, and record protection.
Claude Code loads its project hooks from `.claude/settings.json`; its coordinator also loads `.claude/adlc-coordinator.settings.json`.
ADLC passes `.codex/adlc-worker.hooks.json` or `.codex/adlc-coordinator.hooks.json` to each managed Codex session.
These sessions enable hooks and use `--dangerously-bypass-hook-trust`, which trusts all enabled discovered hooks for that invocation, including user hooks.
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
An open stage can synchronize after a manual default-branch merge when positive evidence proves its worker turn ended and its commands stopped.
The same run and uncommitted work survive activation.
An active or uncertain worker retains its old runtime and stages the target.
No update requires interrupting a worker or resetting its stage.
