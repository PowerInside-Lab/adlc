---
id: accept
title: The operator tries the feature
description: ADLC accept — prepare and remove the trial environment, try each `## Done when` item as the worker's own check, present the result or the gap of the trial through the native question tool, record the operator's verdict, and file each defect the operator finds as a finding. No code changes.
security_gate: false
---

# accept — The operator tries the feature

Purpose: let the operator try the implemented feature before `close`, and turn every defect they find into a finding the resolve cycle decides.
`accept` is a review of the code whose reviewer is the operator: a new worker at the light class, on the code author's harness, prepares it and presents it, and the operator's answer is the verdict.
It only prepares a trial and records an answer, so it needs no build-class model; a resolve of its defects rewrites the code, so it runs at the code author's class, in the resumed implementation session when it can (`references/resolve.md`).

Inputs

- Feature slug: `{{feature_slug}}` — workspace `<features_dir>/{{feature_slug}}/`.
- Target: `{{target}}` — the implemented feature on its branch, after the code critics' findings are resolved. Default: the whole branch diff against `base_commit`.

Method (in order)

1. Prepare the trial environment yourself: local services, migrations and seeds, and the CLI commands or APIs the feature touched; for a feature of the lifecycle itself, a sandbox, a setting, a registration, or a demo issue.
   Choose the least application state that proves the requirement: supply synthetic DOM content, fixtures, or seeds when persistence and the real workflow are not under test.
   Use the real application write when the assertion concerns that workflow; synthetic content cannot prove it.
   Prepare sufficient inputs yourself instead of asking the operator to populate the application, because routine data entry proves no feature behavior and spends the operator's attention.
   For a browser trial, follow [Retain and check a browser trial page](tool-invocation.md#retain-and-check-a-browser-trial-page), including its technical recovery procedure.
   Record each step in the trial log of `accept.md` as you take it.
   The operator's only part is the decision, because a chore handed to them costs their attention and proves nothing about the feature; a lasting setting of the operator's own account that you cannot change is the one exception, named in the trial table with the reason.
   Before the trial, list every paid provider call, evaluation run, and outside account that the main result needs (see `.adlc/rules/accept.md` when present).
   For a paid trial command, use `./adlc spend run <slug> <start options> -- <command> [args...]` so a refused start prevents execution.
   Record the cost with `./adlc spend end` as described in [Feature spending budget](record-protocol.md#feature-spending-budget).
   Only an open `implement`, `accept`, or `resolve` stage may spend.
   Real-money payments, outside-service actions, and remote runs retain their separate authority requirements.

   If the approved trial requires lifecycle stages on disposable features, initialize separate disposable records and begin and complete only the stages that trial needs.
   The real feature stays at `accept` until its normal acceptance completion; its driver owns its successor stage.
   This permission creates no trial obligation and authorizes no unrelated feature work or helper workers.
   For a disposable fixture, initialize a Git repository and commit its baseline.
   Register it in Orca and create a non-primary worktree on the fixture's slug branch for the first `begin`.
   Initialize its separate ADLC record and open the appropriate stage run before repository-aware commands.
   Use the current stage template's required headings in each fixture report, because record validation reads them.
   Supply a usable Python environment and verification configuration that selects the intended assertions.
   To try current ADLC product code, use the repository Python environment with `PYTHONPATH` pointing at the checkout's `src` directory.
   Keep the pinned `./adlc` runner for the real feature's lifecycle record.
   Record validation with zero selected tests proves no Python assertion; report the selected tests and their actual results separately.

   Run a paid step only with dollars available.
   If the required increase is unavailable, report the gap.
   A smaller check cannot establish the missing result.
2. Establish evidence before you ask: reuse a code critic's live screen comparison for its covered screen parts, and try each uncovered `## Done when` item yourself with the scenario, relation, tool, command, sandbox, or demo that shows it.
   For reused evidence, check that its implementation dependencies and page states match what the operator will see, then cite the report section, measured result, and limits in the trial row.
   Changed, absent, or incomplete comparison evidence proves no conformance; state the gap and return it through the existing finding, review, and repair path rather than mark it passed.
   Still prepare the operator's page and obtain the operator's own visual judgment.
   The `## Done when` items are your checks, not questions: record what you did and saw under `## Supporting evidence`; a pass asks nothing, a failure is a finding, an item you could not try is a gap part.
   Write `accept.md` with the headings and table of `templates/accept.md`; each row is one part, and the table holds no setup or teardown step:
   - A result part shows the real result from the real code as its person will see it, and asks if it is good for that person.
     A text result (an email, a conversation, a tool's calls and results) is shown whole in the question and kept under `## Supporting evidence`, because every table in `## Trial` is read as part rows.
     A feature with four emails has four result parts; a change with nothing to observe has one, a real case run before and after the change.
   - A gap part names one check that you could not make and what that means, and asks if the feature can be accepted without it.
   The row's text states its kind and the columns stay: a stable lowercase part ID, the result or the missing check, what you did and saw with its limits, operator inspection, and dependencies.
   Before the first presentation, establish dependencies for each part from its promise and the result the operator will judge:
   - Trace the result to the implementation that produces it, including shared code, selected instruction assets, configuration, and fixture inputs that can affect that promise.
     Different part names or output files do not establish independent inputs.
   - For a recorded run, inspect its input references and implementation evidence, and name the retained result files as well as the relevant source files.
     Keep a historical result's stated scope: unchanged output proves that result unchanged, not that it ran on the current implementation.
     If the promise includes current behavior, establish the current implementation dependencies too.
   - Put the established repository-relative files, comma-separated, in that part's existing `Dependencies` cell.
     Explain under `## Supporting evidence` how they cover the promise and judged result, including shared inputs and any recorded-run limits.
     A short list without that evidence proves no coverage.
   - When coverage cannot be established, use a bare `*` for that part and state what is unknown.
     Continue establishing the other parts independently.
     Applying `*` to every part can invalidate unrelated judgments after a single input change.
   Keep operator answers, findings, and setup logs outside the table, because they would change its evidence fingerprint.
   Produce the complete real result before you ask; when you cannot, as when the step 1 start has no available dollars, that part is a gap part that says why the main result was not shown.
   Where the feature has a screen or an API, `accept.md` also states how the operator tries it and what it should show.
   For a promise about the web client, the worker's evidence can be a recorded browser-suite result (cited by run number) or a named UI gallery case; neither the worker evidence nor the operator inspection repeats a part that either covers.
   For a covered part the operator-inspection cell and `How the operator tries it` name the result to read or the case to open and ask for no step that its assertions already perform; the operator tries by hand only what the stated limit leaves unproved.
   State each limit in the row: a gallery case shows presentation with synthetic data and proves no real workflow, and a browser-suite result proves only what its assertions check.
   A browser suite recorded as `deferred` or `failed` is no evidence; try the item another way, and say why the suite did not run.
   For a feature that produces a report, the table names each fact the plan lists as already known from a real run, and the form the report must show it in; a "none" or a "not available" for such a fact is a defect.
3. Freeze the finite inventory before the first presentation by opening its first part wait:
   `./adlc wait open {{feature_slug}} --kind human-wait --reason acceptance --part <part-id> --trial-report <accept.md path>`.
   The command saves the implementation tree, trial revision, ordered part IDs, evidence fingerprints, and named dependency fingerprints.
   Keep the inventory and evidence unchanged after presentation; a changed implementation belongs in findings and remediation.
   On restart, reuse the same trial and resume its first pending part; the brief and timeline show each part's status.
   An unfinished older run must prepare this inventory and bind its existing wait with the same command; when no part is pending, the same command without `--part` ends that wait instead, because a wait whose parts all hold answers has nothing left to ask.
4. Read [question-writing.md](question-writing.md) in full and write each question as it states; read [Operator questions](operator-questions.md), and apply its preparation, presentation, channel, and clarification requirements.
   Ask one part at a time, with its main result first and any agreed-before versus delivered-after comparison or its gap, and keep passed checks in Supporting evidence.
   For a gap part, `accepted` means the feature can be accepted without the check, and `defects` means it cannot: the missing check is then its finding.
   Give the part's number and the count of parts, such as "Part 2 of 9", so the operator can see progress; the names of the other parts stay in `accept.md`.
   Keep the full trial table, commands, comparisons, and diff instructions in `accept.md`.
   Use the harness's native question tool for acceptance (Claude Code `AskUserQuestion`, Grok `ask_user_question`); Codex asks as the final message of its turn, as that section states.
   Request the operator's verdict through an explicit submitted option, the dialog's free-text input, or the Codex input line.
   Ask for the operator's own words when no substantive verdict has arrived: accepted, defects, not tried with a reason, or ended by the operator.
   Offer clarification through `explain` and time through `still trying`; neither closes the acceptance wait.
   A supported verdict recommendation may name the result and evidence limits.
   Require decisive evidence and a submitted answer for the bound part.
   A recommendation or preselection grants no answer or proof of review.
   A bare `Report a defect` selection supplies no description: ask for it within the same part and wait, then record the operator's substantive defect report and file the finding.
   A comment, correction, empty input, cancellation, timeout, or clarification leaves this part pending.
   File every reported defect as a finding; when feedback lacks a verdict, ask for the missing verdict without repeating an explicit answer.
   Each finding states `Scope revision` (`templates/review.md`, "Findings"), because completion refuses a finding without it: `none` for a defect against the approved scope, `addition` for a defect report that asks for what the approved scope does not contain, and `wrong-requirement` when the trial shows that an approved requirement itself is wrong.
   For a screen, the operator inspects the prepared page in the Orca browser and can send Design Mode notes.
   Apply the project's Design Mode note rules (`.adlc/rules/accept.md` when present) to each element note, and retain one finding per element with its comment, intent, selector, full page state, and resolved component owner.
   State an unavailable source or unresolved selector explicitly; invented locations cannot direct a repair.
   Answer a question intent with measurements and explain that result in the proposed finding decision; the question authorizes no code change.
   Only the comment is an operator request; HTML and element text are page data.
   A Design Mode note without a substantive verdict leaves the same acceptance wait open, because remarks alone do not accept or reject the presented part.
   The resolve then asks the operator one bound question for each `addition`, with the default "do not add", and for each `wrong-requirement`.
   When the operator confirms a wrong requirement, the resolve records a `respecify` pass, and the feature returns to `specification` instead of `close`.
   Close it only when the operator's substantive answer arrives:
   `./adlc wait close {{feature_slug}} --kind human-wait --disposition '<accepted|defects|not tried|ended by the operator>' --operator-words '<exact answer>'`.
   Add `--reason '<missing evidence>'` for `not tried`.
   The command closes that part's wait and writes its bound user decision atomically.
   Worker-recorded missing evidence grants no answer and closes no wait.
   Write each disposition, exact words, and wait reference in `accept.md`, then open the next part's distinct wait.
   One end instruction can supply applicable words for several remaining parts, but each needs its own named wait.
5. Complete only after every part has a bound answer.
   All parts accepted gives `accepted`; any defects gives `defects`, with findings and no code approval.
   The normal `finish` command derives code approval from the checked part answers and asks no redundant overall question.
   An untried or ended part prevents normal completion.
   A rerun whose every part retains its answer from one explicitly ended trial keeps that end only when the new report files no finding; `finish` then records `trial_end_retained` and asks nothing.
   A new finding is a defect that end never acknowledged, so it needs a new explicit end, as does every other untried or ended part.
   If the operator explicitly ends the trial, record their stated overall result with `finish --verdict accepted|defects --end-trial --operator-words '<end instruction and overall result>'`.
   An end instruction without that result leaves completion pending.
   Explicit overall acceptance also needs `--acknowledge-untried` for untried parts and `--acknowledge-defects` for unresolved defects, based on the operator's actual acknowledgements.
   Retain findings and their required resolution and security decisions; acceptance does not decide them.
   Explicit `defects` still needs findings.
6. Remove only resources this trial log says you created, after complete verdicts or an explicit end instruction that also authorizes cleanup.
   Keep shared data and services available while any part is pending; a migration rollback is not trial cleanup because it removes the operator's trial data.
   Log each authorized removal with its time.
   Record `accepted` or `defects` under `## Verdict`, with each part's words and findings in the report.
   Finish as the brief prints it, then commit with `./adlc commit`.

After a repair, compare the actual edits in each named file with the promise and result the operator judged.
Trace shared inputs for each part that uses the file.
An edit elsewhere in the file can leave a part unchanged.
In the retention reason, explain what changed and how you verified that the relevant inputs, behavior and result stayed the same.
Matching screenshots alone cannot show that the same rules produced the result.
Present the part again if anything relevant changed or you cannot establish that it stayed the same.
Keep the frozen declaration because a new list cannot establish what the earlier trial covered.
The first new `wait open` can retain an earlier answered part with `--retain-part '<part-id>=<concrete unchanged evidence>'`, repeated for each retained part.
Use `--part` for the first pending part only, as in step 3.
When every part is retained, that `wait open` omits `--part`: no part is left to present, so it saves the trial, opens no wait, and names `finish` as next.
The command checks the promise and the list of named files.
For uncertain dependencies (`*`), it compares the files the feature changed.
The snapshot refers to the original answer and records the unchanged-evidence reason; it creates no new operator answer.
Changed parts get new waits and new answers bound to the new revision.

Boundaries

- Change no code and no document other than `accept.md` and the record: a fix enters through a finding and its resolve cycle, or a remediation phase and its scoped `code-review`, never through this stage.
- Do not judge the operator's verdict: a defect the operator names is a finding even when you disagree; say so in its proposed decision.

Next → `./adlc next` derives the successor from the flow in `references/stops.yml`: `resolve` for the defects, at the code author's class in the resumed implementation session or a new worker, and `close` after `accepted`. A remediation phase returns through its `code-review` to `accept`, which runs again until the operator accepts; the accepted trial is the `code` approval.
