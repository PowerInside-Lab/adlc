---
name: adlc
description: Run a requested ADLC feature stage (specification, spec-review, plan, plan-review, plan-security-review, implement, code-review, code-security-review, accept, resolve, close), continue a workspace with its next stage, or report status. Use for /adlc, named stages, or lifecycle work requests; exclude ordinary engineering without a lifecycle request.
---

# ADLC — Agent-Driven Development Lifecycle

This skill owns lifecycle execution when documents disagree.
Repository-specific rules and paths live in `.adlc/config.yml`, `.adlc/test-map.yml`, `.adlc/rules/`, and `.adlc/templates/`.

## Repository installation

For an installation or repository-configuration request, follow [Set up ADLC through an agent](references/setup.md).
It owns discovery, the configuration draft, separate informed optional-rule consent, and the approved first-feature trial; setup creates no additional lifecycle stage.

## Review-findings audit

For a request to audit the review findings, follow [Audit the review findings](references/review-findings-audit.md).
It reads the recorded finding decisions across features and proposes checks, author rules, and review rules for the operator to select; it is no lifecycle stage and adds no step to a feature.

## Workflow

1. **Start or resume the feature:** for a new Orca request, run `./adlc orca start <slug> --title <name> --description <request>` (or `--linear-issue <key>`) and follow its selected mode.
   New work defaults to Lead mode; explicit choices and repository configuration take precedence, and saved work keeps its existing mode.
   A selected Lead starts with `./adlc lead resume <slug>` and follows the returned action in that session.
   **Open the owed author run:** `./adlc begin <stage|next> <slug> --tool <tool>`; the command resolves the model and effort itself (`references/model-policy.md`, "Effective runtime identity"), and `--model`/`--effort` are only the fallback for a harness it cannot measure.
   The command records the start and prints the brief.
   In Lead mode, the Lead opens author runs; it launches required critics with `./adlc critic launch <slug>`.
   Prefer another eligible provider for review.
   Keep the requested model separate from the measured answer, including an unknown answer.
   After a failed attempt inspect its archived objections and launch the owed critic in the open run.
   A rejection goes to resolution.
   A child follows its bounded request instead of opening a stage, because the Lead owns the lifecycle transaction.
   A first stage also prepares the workspace, branch, and Linear issue (`references/linear.md`, "The link"): reuse the worktree's issue, or create one with `--title <name> --description <text>`.
   Use `--unlinked` only when the user explicitly says to use no issue, never to avoid setup or an approval prompt.
2. **Read the brief's listed files and summary.**
   Open `adlc.yml` or a review report only when the summary names it and this stage needs it.
   Read the named references and skills; say why any other reference was needed.
3. **Do the stage per its stage file,** applying every rule in Rules below, and recording each answer with `./adlc decide` or `./adlc question` as it is taken.
   Browser trials use [Retain and check a browser trial page](references/commands.md#retain-and-check-a-browser-trial-page); process waits use [Wait for the process that was started](references/commands.md#wait-for-the-process-that-was-started).
   A feature request authorizes setup: reuse its slug, or announce a descriptive kebab-case slug; ask only for ambiguous identity or a `begin specification` conflict.
   Coordinator wakes use `./adlc orca after-wake <saved feature>` after saved Run/identity validation, never a wake-suggested direct check: intake must save the request before consuming mail.
   `./adlc orca start <slug>` resumes setup in the feature's own worktree and opens its saved Lead or coordinator.
   A new feature defaults to one continuing Lead; repository `workflow.execution_mode` and explicit startup options can select coordinator mode.
   Startup assesses the request once and reports a provisional Lead, optional delegate, and separately launched critic under current quota and repository `lead` preferences (`references/model-policy.md`).
   A first `begin` links that worktree to Linear and refuses elsewhere; later stages run in any checkout.
4. **Verify** with `./adlc verify <slug>`: the stage's checks, the record check alone in a document stage; cite its run number in the owning document.
   The last phase of an implement assignment then runs `./adlc verify <slug> --debug`, which `finish` requires unless the selection is empty, unresolved, or whole-tier; an earlier phase of a multi-phase assignment runs none, because that run covers the change since the merge base.
   After close, merge preparation owns final selected tests.
5. **Finish with `./adlc finish` or `./adlc resolve-pass`**, complete post-finish work, then `./adlc commit <slug> --message … --paths …` (`references/commands.md`, "Completion commits") before reporting or continuing.
   Print the completion report and `Next →` line as the execution mode below says.
   After a review, copy the `Simplicity:` line the command printed: a hand-written result can disagree with the recorded one.
6. **On a linked feature, `./adlc` posts Linear progress itself:** the issue, one comment per completed stage and resolve pass, and the completion (`references/linear.md`).
   The specification's stage comment includes `--boundary`.
   Do not duplicate these comments; questions and approvals stay in the worker terminal.

## Rules

Every stage applies these named rules.
Cite names, never numbers: renumbering has already misdirected a citation.

| Rule | What to do | Why |
| --- | --- | --- |
| `approval-stops` | Stop where the effective workflow says (`references/stops.yml`, plus the workspace's `stops`), at the confirmation, at a plan-declared approval stop, and at a manual `model-switch` wait. An approval is owed where its object ends; the worker that finished presents it in its own terminal and records the answer with `./adlc approve` or `./adlc confirm`. A plan-declared stop inside an open run is a `product` question; after its `question answer`, the same run continues. Otherwise continue within the user's requested bounds and the execution mode below, ending each completion report with the default decisions taken. In a driven feature, when the operator asks a stage author to hold, pause, or not start the next stage, the author runs `./adlc operator-hold <slug> --by author` before other work and tells the operator that the feature is on hold, that a stage that runs will finish, and that the operator releases the hold by saying that the feature can continue. Only when the operator says that, the author runs `./adlc operator-hold <slug> --release --by author` and names the stage that `./adlc next <slug>` then derives. A message that does neither records no hold and no release: answer it as usual. | A stop exists to put one decision in front of the operator. Continuing past an approval stop spends that decision; stopping with nothing to decide stalls the feature until the operator returns. A file the completion reads holds exactly the listed stops; prose is read past. In `brand-platform-profiles` the coordinator started the next stages while the operator still worked with the author, which cost a second revision and an unfinished reset (LT-1029). A hold that nobody asked for leaves the feature idle, and a release that nobody gave starts stages while the operator still works. |
| `question-policy` | Every decision states its class, and the class decides who takes it; classify the actual action and its effects before you ask; a refusal, a Linear comment, or a moved default branch never changes it. `product` and `security` reach the user, except that a specification author's additional target, limit, threshold, cap, or time limit under `no-stops` is omitted with the recorded product default "do not add" (`references/specification.md`, step 4); discarding that proposal adds no requirement and needs no operator answer. `references/resolve.md`, step 1, owns the findings that need a bound question at every stops entry, and its answer commands. An engineering question is `engineering-structural` when a trigger in `references/stops.yml` holds: ask each independent decision once per stage in its own dialog, with the default you would take unasked. All else is `engineering-local`: take the default, list it in the completion report, and never relabel it to pass a refusal; record as decisions only the operator's answers and deviations from the approved design. Never ask about a security finding whose proposal executes its classified action, except an `S` addition. After two unsuccessful repair attempts on one check failure, state what changed, what still fails, and the cause or that it is unknown; continue on a concrete next step. When only a decision of the closed operator list removes the block, open it with `./adlc question add`, show it in your terminal, and continue with the answer; report `worker_done --outcome failed` only for a failure that no operator decision removes. | A question the asker could have answered spends the reader's attention, and a relabeled class records a decision the user never made (LT-166). A third unexplained attempt repeats work. A worker that reported failure for a decision only the operator could give was reset three times (LT-759); one shown question would have cost one answer. |
| `operator-decides` | The operator decides; the agents establish facts: no agent asks the operator to run a command, repair something, or confirm a technical fact. An agent corrects its own input; the coordinator repairs or resets the stage (`./adlc orca reset`) only after a failure that names no bound question, because the worker continues with the operator's answer. The closed operator list: `direction-check`, `approval`, `question`, `finding-decision`, `risk-acceptance`, `acceptance`, `merge`, `stop-or-resume`, `paid-run`, and `outside-service`; `references/commands.md`, "Operator questions", defines each. Every refusal names its next actor: `caller`, `coordinator`, or `operator` with a key. | Features waited hours on facts agents could read (LT-320); it removes the silent-worker question and the manual exit (`process-budget`). |
| `scope-discipline` | Fix straightforward nearby defects and anything that prevents the requested outcome, and record each nearby repair with its reason in the stage document. Separate a substantial independent redesign or a product decision from the current repair instead of expanding the feature. Dismiss speculative preferences and unlikely edge cases without creating a follow-up issue by default. Decline a proposed guarantee when its cost exceeds the likely harm and recovery cost, and check whether deleting the mechanism or reusing existing code removes the cause (`references/simplicity.md`). Keep credible risks to money, data, and access in scope even if a checklist missed them (`references/security-severity.md`). Keep a settled choice unless new evidence changes the decision: update an agent default directly with its reason, or bring an operator decision or scope constraint back to the operator with the new evidence. Check what exists before creating it, so a re-run makes no duplicate. Inspect ADLC product source when the assigned work needs it, including planning and review. The installed runner (`.adlc/local/`, `.adlc/lock`, the wrapper, the hooks) is outside feature repair: when it refuses a step on its documented path, follow the command-failure procedure in `references/commands.md`, "Workers, reports, and approvals", and leave diagnosis and repair of that runner, its pin, and its dependency versions to the coordinator. Product-source inspection does not bypass that procedure. | Deferring straightforward defects on touched screens or code forced operator intervention and extra repair and review cycles, while pulling an independent redesign into a narrow repair expanded one plan through five review rounds. Filing follow-ups for speculative preferences clutters the backlog, and layering workarounds around a disproportionate guarantee repeats exceptions instead of removing their cause. Changing the installed runner to pass a refusal would bypass its release boundary; assigned ADLC product work belongs in the product source. |
| `branching` | A new feature's branch is `<slug>`; an older one keeps `feature/<slug>`. `begin specification` keeps Orca's `<slug>` at the selected origin branch head, fast-forwards it when Git proves it is only behind that selected branch, or cuts it there by `git switch -c` — never a stash, a reset, or a worktree — and records that head as `base_commit`; it refuses and names any other conflict. `implement` and a code-changing `resolve` never run on the default branch: create the branch first and say so. | The saved `base_branch` names both the base and delivery destination; `base_commit` is initial provenance, and review uses the merge base with that selected origin branch. Preserve a saved choice on conflict so a retry cannot change the operator's destination; resolve the conflicting input instead. Empty legacy choices use `origin/HEAD`. Orca's Branch Prefix is one global setting, so a prefix renames every repository's branches. |
| `verify-dont-trust` | The authoritative specifications listed in `.adlc/config.yml` `paths.specifications` (and any rules appended from `.adlc/rules/`) govern product behavior. Check every claim about current behaviour against the code, and say so when you did not; cite the base run that proves a red test pre-existing, and run `--debug --base` only without a valid proof. Notes, plans, state files, memory, and transcripts are claims, never evidence. | A restated claim carries the confidence of the original with none of its evidence. Untested phases left broken tests to later stages; one base failure cost four unrecorded reproductions. |
| `verification-evidence` | Verification evidence follows the tested implementation state; `AGENTS.md`, section "Validation", owns the rule, and `references/tests.md` owns which tests a change writes and keeps. **Report skipped checks and why.** A Codex runner with restricted command-network access follows `references/commands.md`, section "Tool invocation", before running checks. | Current tests cannot prove an implementation that does not exist, and "not run" must stay visible rather than silent. |
| `record-routing` | One home per fact, in the repository: a rule for future work in the agent instructions or its owning skill, its rationale in `<decisions_dir>` when configured; an approval decision in `adlc.yml`; a verdict or finding decision in the review report; the plan in `<workspace>/plan.md`; what shipped and why it deviated in `<workspace>/operator-note.md`; every other document at the path the brief allocates; a closed workspace moves whole to `<features_dir>/archive/<slug>/`. **An agent's private memory holds pointers only.** Commit final stage work under `references/commands.md`, "Completion commits". | Two of the three tools cannot read a private memory store, and no pull request corrects it. |
| `process-notes` | When it occurs, record a block, unclear guidance, repeated work, a failure outside the change, or the operator's complaint (`--from operator`) as one line in your own words with `./adlc observe`. Record no note for your own wrong path, unmatched search pattern, or cut output: correct it and continue. Describe output and issue text; never paste them or a secret. | The first retrospective missed its run's real problems because nothing recorded them; notes are committed and posted on Linear, where a paste cannot be recalled. An agent's own wrong path was 803 of 4,890 agent notes. |
| `continuous-documentation` | Correct a note, plan, or spec the moment work proves it wrong. A feature that changes an authoritative document declares each change as a `spec_amendments` entry — the document, the anchor, the intended end state — and ships it in the `resolve` cycle that decides it, or at `implement` at the latest. Declare each entry's `--effect`, which decides who judges it (`references/workflow.md`, "Amendments"). A review judges the declaration, not the text it replaces, and `close` refuses a `pending` entry. | Stale text inside a declared entry is an intended change, not a defect. |
| `simplicity-criteria` | Apply `references/simplicity.md` in every stage that writes or reviews a plan or code; simplicity is derived from new and unresolved earlier findings, which block an `approve` or `ship` verdict. A report with no applicable simplicity finding may omit the result section; the verdict echo is optional. | Simplicity is a criterion of every review, never a stage, so one definition serves them. |
| `security-classification` | `specification` classifies the risk by the procedure in `references/specification.md`, step 9: the class comes from the security mechanism the change modifies and from its security effects, never from the area that a file name or an existing entry point touches. High risk adds `plan-security-review` when `plan` runs and `code-security-review` when `implement` runs, skipped only with the user's recorded risk acceptance. Classify every security finding by `references/security-severity.md`; only an `act` finding blocks security approval. | A closed procedure gives the same result in every tool; a severity word does not. |
| `plain-language` | Before asking, read `references/question-writing.md` in full and write the question as it states; apply `references/commands.md`, "Operator questions"; `response-ste100` owns operator conversation, durable writing, and precise names. | The operator must be able to answer without reconstructing earlier work. |
| `process-budget` | A change that adds an ADLC rule, stop, stage, or record obligation removes one, or shows the minutes it saves on a measured run. | A process that only adds rules makes its fixed cost, not the change, decide a feature's length. |
| `model-and-provider-policy` | `references/model-policy.md` owns selection and "Effective runtime identity". Never ask about the model; record identity and deviations. Manual completion retains its model-switch handover. | Model policy is a recommendation, not an approval requirement. |

## Repeat reviews

Review the same specification, plan, or code phase as one object across critic replacements and report names.
Use the brief's derived rounds; a closed resolve advances only its covered scopes (in Lead mode, both `revised` and `all-closed`; in legacy coordinator mode, `revised`), while both critics share that round.
Give newly added phases or requirements their first full review without resetting returning scope.

For returning scope, start from the original required outcome, the preceding-round finding IDs and decisions, and the repair diff.
Check the immediately preceding round's finding IDs before new findings.
Cite the original report, actual previous decision, and current evidence in `Earlier finding checks`.
Use `specification` or `plan` as the scope for those objects, and the phase ID for code.
Use `verified-fix`, `retained-decision`, or `remaining-defect`; a non-fix decision remains its recorded disposition.
State which older closures the repair affects and check those too; cite unchanged evidence instead of copying it.
A remaining required-result defect blocks success and enters resolve under its original ID, because a new heading would duplicate the defect and an empty findings list would hide it.

On returning scope, inspect wider context when needed — such as callers, sibling paths, full feature diff, or surrounding contracts — because a repair or delivery repair can break unchanged code outside the repair diff.
Trace a new finding to a required result or a repair regression and show how a supported input or action breaks it.
The required result includes the agreed outcome, authoritative requirements, repository invariants, and accepted decisions.
Check whether deleting a mechanism or reusing existing code removes the cause of repeated exceptions (`K<n>`), and do not require disproportionate guarantees or expand a narrow repair into a substantial independent redesign.
Keep settled decisions unless new evidence changes the decision.
Do not restart an unrestricted critique of unchanged material: this replaces repeated full examination with closure checks, the repair diff, wider context where needed, and the required result.
Put optional concerns and design preferences on returning scope in `Author fixes` as `Note:` items instead of opening findings.
Each note names its evidence, why the required result does not depend on it, and the next author stage in the effective flow, or close.
A note has no finding ID or severity, does not fail simplicity, opens no resolve, and cannot justify rejection.
Use `Fix:` for corrections the author must apply; resolve applies fixes and leaves notes for the named receiver.
The receiver records applied, deferred, or declined with a reason in its ordinary document.

Required-result omissions, repair regressions, and credible risks to money, data, and access remain in scope and can reject at every round, even if a checklist missed them.
Preserve security pre-filters, classification, mandatory actions, and operator risk acceptance; an applicable security or integrity violation cannot become an optional note.
Rounds provide no approval, test evidence, or permission to merge.
The shared report template defines the explicit fields that completion checks; the reviewer assesses their truth.

## Execution modes

A new feature started with `./adlc orca start <slug>` defaults to one Lead Author in one terminal.
Explicit `--lead [<harness>:]<model>` or `--execution-mode lead` also selects Lead mode.
Saved mode comes first, then explicit options, then repository `workflow.execution_mode`, then the built-in Lead default.
Coordinator-specific startup options imply coordinator mode; explicit `--execution-mode coordinator` remains available.
Existing coordinator records, including records with no mode, keep coordinator mode after a repository default changes.
The Lead runs the selected lifecycle commands in that session and presents required operator decisions there.
The saved Lead selection survives ordinary stage changes; a stage recommendation does not select a new author.
This mode removes separate coordinator and stage-author dispatch and completion-report obligations.
The selected route, stops, spending admission, and merge authority still apply.
When an external delivery hold is active (`./adlc orca start --hold-delivery` or `./adlc delivery-hold <slug>`), a closed Lead pauses before `./adlc merge <slug>` without opening an operator approval wait and never releases a delivery hold this session did not attach, because the external delivery manager owns the shared-branch merge slot across workstations and releases it when the slot opens.
Even without an external delivery hold, target-pushing `./adlc merge <slug>` serializes deliveries across workstations per target branch through a fail-open remote Git delivery lease (`refs/adlc/delivery-lease/<branch>-<hash>`) acquired outside local `heavy_run`.
Before an operator wait, the question hook saves a Lead checkpoint with the revision, pending action, and existing decision references.
When the operator asks `explain`, repair and present that same pending question in the Lead terminal under `references/commands.md`, "Operator questions".
An explanation without the question leaves the operator nothing to answer; a background result supplies no answer and does not replace this presentation.
After interruption, run `./adlc lead resume <slug>` before further work.
It reconciles ownership and returns the pending action without starting a successor stage or answering a decision.
Only the bound Lead invokes record-writing commands, because a stale author or child could overwrite accepted lifecycle evidence.
A child returns its result to that Lead; a foreign or unresolved writer leaves the record unchanged and resumes through the ownership check.
`./adlc lead status <slug>` reads this evidence without opening a run or closing a wait.
When the harness omits the answering model, save the unknown identity alongside the requested model.
Only pending requests hold the writer.
Preserve measured costs and concrete objections from a failed attempt when retrying.
The Lead checkpoints before child dispatch and uses `child wait`, `child collect`, and `child accept` to reconcile the saved request before further work (`references/commands.md`, "Default Lead ownership").
Coding acceptance supplies edits; the Lead still verifies and completes the author stage.
The supervisor writes the bound child result artifact after exit; the child writes only its assigned product files or review report and returns observations there.
When a child needs a lifecycle transition or encounters an ownership refusal, it returns the evidence to the Lead instead of attempting that write.

A manual agent follows `Next →`, the effective stops, and the user's bounds.
A coordinator-mode driven worker completes only its assignment, including post-finish work and the completion commit, and never dispatches a successor (`references/commands.md`, "Coordinator contract").
`references/implement.md` owns assignment eligibility and per-phase completion: one worker takes the pending phases up to the next branch or issue precondition, an open question or a workflow stop keeps one phase per assignment, and `phase end` hands off to a new session when the context cannot hold the next phase.

## Stages

Each stage uses one id in commands, records, and file names; its method is `references/<id>.md`.
`specification` opens the feature; `close` ends it.

| Id | Purpose | After it |
| --- | --- | --- |
| `specification` | Write the feature spec, classify the risk, create the workspace | the specification's critics |
| `spec-review` | Review a specification or design document | the author's `resolve` when findings are open, then `plan` |
| `plan` | Write the phased implementation plan | the plan's critics |
| `plan-review` | Review that plan | `plan-security-review` at high risk; otherwise the author's `resolve` when findings are open, then `implement` |
| `plan-security-review` | Security review of the plan — high risk only | the author's `resolve` when findings are open, then `implement` |
| `implement` | Build it and run automated checks | the code's critics |
| `code-review` | Review the implementation against the plan | `code-security-review` at high risk; otherwise the author's `resolve` when findings are open, then `accept` |
| `code-security-review` | Security review of the code — high risk only; the code's last critic | the author's `resolve` when findings are open, then `accept` |
| `accept` | The operator tries the feature; a light worker on the code author's harness prepares and presents it, and each defect is a finding | the author's `resolve` for defects, else `close`; the accepted trial is the `code` approval |
| `resolve` | Decide each finding (fix, defer, or reject), then remediate the agreed ones | the flow successor of the resolved review(s); `specification` after the operator confirms a wrong requirement |
| `close` | Verify every required phase is implemented or cancelled by decision, reconcile the permanent record, close the feature | closed |

`references/stops.yml` owns the flow: the stage order, each object's author and critics, and the security critics that apply at high risk; `./adlc next` evaluates it, and this table only describes it.
`resolve` is not a position in the sequence: an object's critics all report, then its author resolves every open finding once, and no review is open when plan, implement, or close starts.
A critic is never repeated because its findings are open.

`references/resolve.md` owns how each `resolve` cycle decides findings.

## Research

Work is research when nobody can yet state its result and how to check that result.
Research runs outside the lifecycle: it opens no feature and no stage.
The study of the code for a known result is not research; it stays in `specification`.
One strong agent does the research with the operator, from a task written with `templates/research-task.md`, on an issue of the Kind `Research`.

- **No feature and no stage.**
  A specification of such work only guesses its result, and the later stages check the guess; in November 2026, at least 28 research documents were written outside feature records, each from a task text its agent invented.
  When work that already opened a feature is research, its `specification` author asks the operator one `product` question with the default `write no specification` (`references/specification.md`, step 1).
- **No merged product code.**
  Research has no stated result, so no review can check merged code against one.
  A trial change stays in a disposable worktree; a change that must merge goes into the new issue that ends the research, which then takes an ordinary route.
- **Stop at the first limit error.**
  Before a series of paid or quota-limited model runs, the agent states the expected cost and makes one pilot run, because a past study went on after the operator's monthly spend limit, 7 runs failed with HTTP 429, and its third series of about $270 began with no stated cost.
  At the first limit error the agent stops, reports the use so far and the remaining runs, and the operator decides whether to continue.

Research ends on its issue with its evidence, kept in the project's place for studies, and one result: a new issue that states the result and its check, which then takes an ordinary route; or "do nothing", with the reason.

## Invocation

`references/commands.md`, section "Tool invocation", owns per-tool syntax; the forms below name operations.

- `/adlc <stage-id> <feature-slug> [target]` — run one stage. For `resolve`, `[target]` names the reviews; the default is every open one.
- `/adlc next <feature-slug>` — read the workspace state and run the next stage.
- `./adlc orca coordinator <feature-slug>` — recover the coordinator.
- `/adlc status <feature-slug>` — `./adlc status <feature-slug>`, local and read-only, makes no network call and reports the Linear link.
- `/adlc workflow`, `confirm`, `risk`, `hold`, and `stops` — correct, confirm, and tune this feature's workflow and risk class; `references/commands.md`, "Stop catalog", owns their arguments.
- `[target]` overrides the stage target that each stage file's `Inputs` defines; without one the brief derives it from the workspace state.

## Output

A completion is refused unless its document says these, so write them as you go:

- **The document sits at the path the brief allocated,** with the headings of the template the brief names from `.adlc/local/share/adlc/templates/`.
- **Finding ids are continuous per feature and carry their kind:** `F<n>` ordinary, `S<n>` security, `K<n>` simplicity, read from the headings, so a gap or a repeat is refused. Every finding carries a proposed decision; a security finding carries its three classification fields instead of a severity word.
- **A review report carries `## Confirmed finding decisions` before a resolve pass records against it.**
  Write one row per finding with the decision and `default` or `user`; `agent` in the `Decided by` cell is accepted as `default`, with canonical stored values unchanged.
  `default` means the agent made the decision under the workflow.
  The completion records the simplicity result from the `K` findings and refuses a `Result:` line that contradicts them.
  With no new or unresolved earlier simplicity finding, the result section may be omitted; the `(simplicity: fail)` verdict echo is optional.
  These omissions and the `agent` spelling remove no finding and supply no operator answer.
- **The verdict word** is the one its stage file states.

## Record

`./adlc` is the only writer of a lifecycle record: it validates the proposed record, writes it, and regenerates the timeline together.
In Lead mode, only the bound Lead invokes those writes, including verification and critic-result import; a child report is not a stage completion.
A hand edit separates these acts and can commit an invalid record or timeline before a test finds it.
Only the verified collector writes `agent` usage rows (`finish`, `resolve-pass`, `present`, a critic's log): usage is measured, never declared.
`./adlc verify` runs `./adlc validate` and the commit hooks do not, so a record hand-edited past `./adlc` surfaces at local verification.

- **The mechanics are `references/commands.md`:** every command, the `next` derivation, the state and decision protocol, and the execution record.
- **The workspace layout is `references/feature-workspaces.md`:** one directory per feature, the `adlc.yml` key list, the archive rules, and the frozen-schema legend.
- **`workflow` names one route and one stops entry** of `references/stops.yml`: the stages that run and where the run waits for the operator; `./adlc` calculates both (`references/workflow.md`), and the direction check confirms them.
- **An empty `task` means only that the feature has no Linear issue** (`references/linear.md`, "The link"); it blocks no later stage.
