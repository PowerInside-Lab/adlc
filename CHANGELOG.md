# ADLC changelog

The changes of each ADLC release, newest first.
Read the entry of each release between the pinned one and the new one before you upgrade, and do its "Action needed" steps in the upgrade commit.
[ADLC setup](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md#upgrade-adlc) states the upgrade procedure.

## 0.2.58 — 2026-12-31

### Action needed

- Run `./adlc upgrade --version 0.2.58` and include the generated `.codex/adlc-worker.hooks.json` with `.adlc/lock` in the upgrade commit.
  Start a new Codex Lead session to load the panel hooks.

### Changed

- A Codex Lead now shows operator decisions in the native question panel when available.
  You can answer from your phone in Orca and continue in the same session, even after a long wait.
  The Lead keeps the turn open while it waits and uses a text question when the panel is unavailable.
- If a separate terminal message dismisses the panel without answering the question, the Lead restores the question and preserves the original wait time.
  When the Lead records a separate message as your answer, ADLC counts the wait once and ends it at the time you sent the message.

## 0.2.57 — 2026-12-28

### Action needed

- Upgrade each checkout that reads shared regression results with `./adlc upgrade --version 0.2.57` before writing new results with `./adlc regression run`.
  Version 0.2.56 rejects notes with the new `checks_not_run` field, which can interrupt `./adlc regression status` and merge preparation.
  Existing notes need no migration.

### Changed

- `./adlc regression run` and `./adlc regression status` list the configured checks that did not start and explain why.
  The selection and the conditions for passing stay the same.
- The Lead starts a question about an incident with what happened and what the operator already decided.
  When the operator asks for clarification, the Lead gives the missing fact first.
- `./adlc verify` and `./adlc resolve-pass` identify the failed project check or unfinished suite that keeps a finding about missing test evidence open.

### Fixed

- `./adlc verify` selects tests that import a changed Python file or request a fixture that imports it.
  These tests run again even if the reachability map missed the import.
  The final code review also checks the affected fixture users.
- `./adlc lead resume` can recover from an interrupted process update and keep the operator's decision for the same merge.
- After the operator drops a specification, `./adlc lead status` and `./adlc lead resume` no longer suggest a merge.
  Orca marks the workspace as complete and shows that the specification was dropped.
- The `./adlc verify --debug --rerun` examples now use `CASE_WORKERS=0` to run test modules in order.
- `./adlc verify` waits for the test command to exit before checking its descendants.
  A temporary error while the last process exits no longer triggers an immediate warning.
  ADLC keeps waiting if a descendant is still running or it cannot confirm exit.

### Known issues

- Test selection can miss dependencies created at runtime, such as fixtures that load a module with `importlib`, or a re-export accessed through a second package alias.
  If the map also missed the dependency, an earlier pass can be reused.
  Use `./adlc verify <slug> --debug --rerun <test-id>` to run a specific test again.
- `./adlc finish` can record a premature `close` with an invalid verdict.
  Check `./adlc next <slug>` for a pending review before closing.
  Merge still requires the review.

## 0.2.56 — 2026-12-26

### Action needed

- Finish any feature that still uses a coordinator or runs stages by hand before upgrading.
  This release cannot resume those features.
- Remove the `coordinator` section and `workflow.execution_mode` from `.adlc/config.yml` if present.
  Commit the removal of obsolete coordinator files and hook entries with the upgrade.
- Start features with `./adlc orca start <slug>`.
  Remove `--execution-mode` from launch scripts and replace coordinator commands with the Lead workflow.

### Changed

- One Lead now runs every feature from the request through delivery.
  The Lead can still delegate implementation tasks and launch independent critics.
  Only the Lead can open a stage with `./adlc begin`.
- `./adlc upgrade` removes the old coordinator files and hooks and preserves the project's own hooks.
  Existing Lead features can continue, and closed records remain readable.
- The Lead instructions explain how to continue an interrupted stage and when to check a linked issue for new feedback before code review.
- The [setup guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md) explains which services receive project data and how to limit what you share.

### Fixed

- `./adlc child accept` can record a completed review or delegated task even when the tool reports no session ID.

## 0.2.55 — 2026-12-26

### Action needed

- If you want features without a linked issue to file follow-ups in Linear, set `linear.team` in `.adlc/config.yml` when you upgrade.
  Connecting a single team no longer selects it automatically.

### Changed

- During `accept`, the Lead can use `--retain-part` to keep your decision when an unrelated edit in a shared file leaves the result you judged unchanged.
  The Lead records the reason and asks again about parts that changed or lack evidence.
- For features without a linked issue, ADLC uses the configured Linear team and project for owner searches, follow-ups and intermittent test failures.
  Without a configured team, ADLC makes no Linear calls for these features, keeps follow-ups in `retrospective.md` and reports intermittent delivery failures for repair.
- When a research task ends with a decision to make no change, the agent records what would reopen the question.
- The [setup guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md) and [Linear guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20Linear%20guide.md) explain how to ask an agent to set up a project and manage its issues.

### Fixed

- `./adlc verify` and the review brief identify requested cases that pytest omitted during collection, even when pytest returned success.
  The saved result distinguishes missing cases from an interruption after collection.
- ADLC counts time spent waiting for answers to Antigravity questions separately from active work.
  Reports show `unavailable` when ADLC cannot measure an author's waits.

## 0.2.54 — 2026-12-23

### New

- ADLC prefixes the default Orca workspace name with the linked Linear issue key.
  You can search for the key or the feature slug without changing the branch or directory.
  ADLC keeps custom workspace names.
- Final checks with `selection: true` receive `purpose: before-delivery` or `purpose: delivery`.
  A project can select affected tests before delivery and include failed cases from the last delivery attempt in the repair.
  See [project test selection](https://github.com/PowerInside-Lab/adlc/blob/main/src/adlc/resources/references/configuration.md#project-test-selection-selection-true).

### Changed

- `./adlc merge` requires full coverage for each applicable final check with `selection: true`.
  It can reuse a full pass on equivalent inputs.
  Verification output and review briefs show when full coverage is still due.
- `./adlc merge` and `./adlc verify <slug> --debug --feature` reuse test selection work across checks of the same inputs and report progress during preparation.

### Fixed

- `./adlc sync` and `./adlc merge` can activate a release after the Lead moves to another terminal.
  Saved questions, answers and terminal wait indicators no longer hold the old release in place.
- `./adlc merge` prepares the candidate and selects tests before it takes the local test slot and reserves the target branch.
  Other features can run tests and other machines can deliver during preparation.
  If the target changes while the merge waits, ADLC refreshes the candidate without spending a test attempt.

## 0.2.53 — 2026-12-23

### New

- The Lead can choose a coding assistant for each task with `./adlc delegate <slug> --tool <tool> --model <model> --effort <effort> --prompt "<task>"`.
  The implementation and repair briefs and `./adlc lead resume` list the available choices.
  If a choice becomes unavailable, ADLC returns the current options and starts no substitute.
  Omit the three selection options to keep automatic selection.

### Changed

- The Lead can delegate coding even when no critic is available.
  Review selection still accounts for the providers that contributed to the work.
- `./adlc verify <slug> --debug <module_path>` starts tests sooner by reusing the analysis of unchanged files across earlier runs.
- If a prerequisite or readiness check stops verification before the first test, `./adlc critic launch` names the failed check and the command to run.
  The Lead can fix the prerequisite and retry in the same review.
  Failed test cases still go to the critic.

### Fixed

- `./adlc child accept` records a coding assistant's contribution even if the working tree or commit changed after the assistant finished.
- ADLC no longer creates findings from explanatory text in a positive review that reports no defects.
- A stale browser reference in another worktree no longer interrupts the Lead's brief or resume.

## 0.2.52 — 2026-12-22

### Changed

- In `code-review` and `code-security-review`, reviewers cite matching failures on the base branch without opening a finding for missing test results.
  This applies when all required cases have results, the suites finished, and the selected project checks passed.

### Fixed

- `./adlc child collect` and `./adlc child accept` can recover a saved critic report after another commit or edit during the review.
  The findings stay with the original revision, and later code changes still need review.
  If the reviewed specification or plan has changed, ADLC saves the old approval and leaves the new text for review.

## 0.2.51 — 2026-12-22

### New

- `./adlc worktree remove <slug>` removes a finished Orca feature worktree in the current project, runs its removal hooks and requests deletion of its branch.
  Use `--environment <machine>` to remove it on a paired machine.

### Changed

- For a final check with `selection: true`, repeated `./adlc verify <slug> --debug` and `--debug --feature` runs can ask the project to select tests from changes since the last compatible full pass.
  A focused pass on those changes never satisfies the whole-feature check at delivery.
- `./adlc merge` waits for local test capacity before it reserves the shared branch, so other machines can deliver while it waits.

### Fixed

- `./adlc verify <slug> --debug --feature` keeps unaffected passing cases when a repair changes both Python test modules and frontend files.
- `resolve` uses the same source audits as the feature run when it checks a repair for missing test evidence.
  Changes to feature records or documentation that require no audit no longer force a rerun.
- `./adlc merge` reports a local Git object write failure or a denial of all writes to the remote immediately and releases the local test slot.

## 0.2.50 — 2026-12-21

### Action needed

- Update Claude Code on each machine to a version that runs Claude Opus 5.6 and Claude Sonnet 5.6 before you upgrade.
- Claude Opus 5.6 requires 30-day data retention.
  If your organization has zero data retention without an authorization from Anthropic, run `./adlc quota cutoff claude-code 0` on each machine, so that ADLC selects no Claude Code Lead, author, or reviewer by itself.

### Changed

- Claude Code uses Claude Opus 5.6 as Lead for bounded, ordinary, and substantial requests, and for plans and implementation in coordinator mode.
  Claude Fable 5.2 stays the Lead of an exceptional request.
- Claude Code reviews specifications, plans, and code with Claude Opus 5.6, except a trivial plan, which Claude Sonnet 5.6 reviews.
- Claude Sonnet 5.6 is the first coordinator candidate and does the light work on Claude Code.
  If your `coordinator` setting names Claude Code without a model, the next `./adlc orca start` or `./adlc orca coordinator` replaces a live coordinator that runs on Claude Sonnet 5.5, unless that coordinator itself runs the command.
- The model audit ranks Claude Opus 5.6 and Claude Sonnet 5.6 above their 5.5 versions.
  An earlier run on a 5.5 model can read as deviated in a new audit; its record does not change, and accepted reviews stay valid.
- The third attempt after two stage resets uses a stronger model only from the same quota pools, and otherwise a higher effort.
  For a Claude Code stage on Claude Opus, this promotion does not select Claude Fable 5.2.

### Fixed

- A stage that selects another Claude model no longer continues an open author session on Claude Fable 5.2 after the Fable quota reaches its cutoff or after you block that pool.

## 0.2.49 — 2026-12-21

### Changed

- The skill and stage guides explain how to preserve a running stage during a hold and how to resume repairs before and after `close`.
  The guidance now focuses on the current procedure and its consequences.

### Fixed

- After `respecify` and a new plan, `./adlc begin implement` selects the pending phases of the new plan without requiring `--target`.
- When a reviewer quotes a table row inside inline code, `code-review` keeps the verified finding closed even if the quote contains unescaped pipes.
- Process checks now record start times in UTC with a consistent date format.
  Changing a terminal’s time zone or language no longer makes a running worker or test appear to have exited.
  ADLC can still compare start times recorded by earlier releases.

## 0.2.48 — 2026-12-21

### Action needed

- If your project links to sections of `references/commands.md`, update links to moved sections using the contents table in that file.

### Changed

- Each stage brief points to the command reference for that stage.
- Lead and coordinator sessions now ask one decision at a time and explain the practical consequences in the operator’s language.
- When a specification includes a screen contract, the `implement` and `code-review` briefs list the saved views and their recorded states.
  The review template starts with the order of elements, their prominence and access to the main action.

### Fixed

- A clean merge from the target branch can change which files the tests use.
  ADLC reruns affected checks as needed and keeps the completed review, acceptance answers and merge approval for an unchanged feature.
- `./adlc sync` refreshes project rules and templates in existing checkouts even when the pinned version stays the same.
  Removing an override restores the bundled text.

## 0.2.47 — 2026-12-20

### New

- You can select Gemini Helium in Antigravity with `--lead antigravity:gemini-helium` or `--spec-model gemini-helium`.
  Automatic model assignments stay the same.

### Changed

- `./adlc verify <slug>` reuses passing `scope: static` checks with declared `paths` and no `requires` conditions when their inputs, configuration and execution environment stay the same.
  ADLC still validates feature records on every run.
  Use `--rerun` to run the checks again.
- The final `code-review` before acceptance now includes tests identified as readers of files changed across the feature.
  Failures can be fixed in `resolve` before the feature closes.

### Fixed

- Concurrent updates to the same feature’s verification history from linked worktrees now preserve both writes.

## 0.2.46 — 2026-12-20

### Changed

- The Lead and reviewers now distinguish straightforward nearby repairs from separate redesigns and product decisions.
  They can dismiss speculative concerns without filing a follow-up and remove unnecessary safeguards while addressing credible risks to money, data and access.
- On repeat reviews, `./adlc brief` directs reviewers to the requested outcome, prior findings and decisions, and the changes since the last review.
  It provides commands to inspect the repair when the recorded commits are available.
  Reviewers check for regressions, review new work in full and reopen settled decisions only when the evidence changes.

## 0.2.45 — 2026-12-20

### Fixed

- After the previous Lead and its children exit, `./adlc lead resume <slug>` can continue the open run with a different supported model or effort in the same tool and worktree.
  ADLC keeps the earlier session’s attribution, decisions and merge authority.
- The first `begin specification` command shown by `./adlc lead resume` includes a `--title` placeholder when the feature has no title.
- Stage instructions show that the optional `./adlc observe --subject` argument applies only to `--kind tool-failure`.

### Known issues

- Claude Code can omit a note entered beside a selected answer.
  The question hook now reminds you to choose **Other** and type the choice and its conditions together.

## 0.2.44 — 2026-12-20

### Changed

- `./adlc merge` and `./adlc regression run` refuse `checks.commands[].enabled: false` and any `checks.pytest.<suite>.selection` value other than `reach` when targeting or certifying the repository's default branch or `protected_branches`.
  Non-default batch branches continue to accept those settings.
- With `checks.pytest.<suite>.selection: changed-tests`, `./adlc verify` and `./adlc merge` continue to run configured `schema_trees.migration_check` modules on migration edits and named `source_audits` cases of that suite, while omitting smoke modules, content readers, and whole-tier fallback.
  See the [configuration guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20configuration.md).

### Fixed

- `./adlc regression run` executes all configured `scope: final` command checks (including checks without `requires` and `scope: final` checks deferred from per-feature verification on a non-default batch branch) and records each result under `browser`.
  An interrupted `scope: final` check records `not-run` instead of concluding the commit as `failed`.

## 0.2.43 — 2026-12-19

### New

- `checks.commands[].enabled` in `.adlc/config.yml` accepts `false` to skip a configured static or final check in `./adlc verify` and `./adlc merge` while keeping its path declarations intact for repository audits.
- `checks.pytest.<suite>.selection` in `.adlc/config.yml` accepts `reach` (default), `changed-tests`, or `none`.
  With `changed-tests`, automatic feature and delivery runs execute only changed or added test modules of that suite without falling back to the full tier or adding smoke and reader modules.
  With `none`, automatic runs skip that suite while keeping explicit `--debug <module>` selections, unresolved delivery failures, `--full`, and `./adlc regression run` intact.

## 0.2.42 — 2026-12-18

### Changed

- `./adlc verify` marks the checks that ADLC generates so that a project check with a similar command keeps its own result and reuse rules.
- In Lead mode, review import keeps an unstructured `Findings` section together as one finding.
  It no longer turns individual sentences in the verdict into extra findings.
- The specification accepts numbered lists and optional bold text in `Route answers`.
  The `Route answers` and `Done when` headings can vary in case and level.
- At `close`, `./adlc finish` reports follow-up items that lack a Linear issue key and lets the feature close.
- `./adlc merge` reads the latest local delivery record for the feature instead of replaying its full history.

### Fixed

- `./adlc archive` can move a closed Lead feature from another session or checkout.
  A completed code or security review after `close` no longer prevents archiving.
- `./adlc archive` preserves quoted review excerpts when it updates document links.
  On a machine without the local verification log, it retains the measurements in the committed timeline.

### Known issues

- `./adlc merge` rejects older local delivery records that contain `proofs` or `intent`.
  If a delivery still uses one of these records, finish it in its existing worktree with the previous version before updating that worktree.
  You can archive a closed feature without changing its delivery record.

## 0.2.41 — 2026-12-18

### Action needed

- If a configured check declares `paths` but omits repository inputs that can change its result, add those inputs to `paths` or `invalidate_on` in the upgrade commit.
  ADLC cannot detect changes to external services or database contents from the Git tree.
  For a check that must run every time it is selected, remove `paths` and `invalidate_on`.
  See the [configuration guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20configuration.md).

### Changed

- `./adlc verify` and `./adlc merge` can reuse a passing configured check across static, debug and final runs when its declared inputs and selection still match.
  The output names the run that executed the check.
  Use `./adlc verify <slug> --debug --feature --rerun` to rerun selected non-deferred final checks.
- For checks with `selection: true`, edits to the current feature's own active or archived workspace no longer change the list of selected paths.
- In `resolve`, authors can decline an excessive proposed repair for an unlikely case while correcting the underlying defect.
  The instructions for unfinished fixes now apply only after the author agrees to a fix or reserves it for merge preparation.

### Fixed

- In Lead mode, a review that says `Meets the request: partly` can retain `ship with fixes`.
  That answer alone no longer changes the verdict to `do not ship`.
  The findings still go to `resolve`.

## 0.2.40 — 2026-12-17

### Changed

- `./adlc merge <slug> --execute` accepts `--open-failure` as an optional argument.
  A change in batch regression status no longer cancels a saved merge approval.
- In `code-review` and `resolve`, reviewers and authors weigh the likelihood and consequences of a failure against the cost of the proposed repair.
  Authors can correct the defect directly or remove an unnecessary mechanism while preserving required security controls and operator decisions.

### Fixed

- `./adlc approve --object merge` saves your answer even when a conflict or a pending check delays delivery.
  `./adlc merge` keeps your approval through technical repairs, retries, target updates and ADLC upgrades, and verifies the final candidate before delivery.
  A different feature, changed requirements, a new destination or additional write permission still requires a new decision.
  An explicit `stop` stays in effect until you change it.

### Known issues

- If the target branch advances twice during a merge that upgrades ADLC from 0.2.39, the older process can report an error after the push succeeds.
  Run `./adlc merge <slug>` again with the upgraded version to finish delivery.

## 0.2.39 — 2026-12-16

### New

- Use `*`, `?` and whole path segments of `**` in `checks.commands[].exclude_paths` to exclude files such as `frontend/src/**/*.test.ts`.
  A matching `invalidate_on` entry still invalidates a saved result.
- When only registered source audits read a safe input, list their case names in `reverse_map.<path>.audit_cases` in `.adlc/test-map.yml`.
  Keep each module in `readers` and each case in `source_audits.all`.
  For changes confined to that input, ADLC can run just those cases and skip unrelated audits and application smoke tests.
  See the [configuration guide](https://github.com/PowerInside-Lab/adlc/blob/main/src/adlc/resources/references/configuration.md#delivery-extras).

### Changed

- Delivery checks skip retries when at least five cases in one suite share a failure or more than 20 cases fail in that suite.
  ADLC reports a shared failure once and identifies who can fix it.
  When a retry runs, ADLC reports progress and stops the retry after 300 seconds.

### Fixed

- `./adlc merge` keeps your approval when the target branch updates regression settings, including the list of source audits.
  The merge candidate uses the updated checks.

## 0.2.38 — 2026-12-15

### New

- Use `./adlc orca start <slug> --hold-delivery` to let a feature reach `close` and wait before delivery without requesting operator approval.
  Use `./adlc delivery-hold <slug>` to set a hold, `--status` to inspect it, and `--release` to remove it.
- `./adlc merge` uses a Git lease to coordinate deliveries from different machines to the same target branch.
  If the remote cannot store the lease, ADLC warns you and continues with local coordination.
- The Lead shows the stage and the reason for a wait on the Orca worktree card.
  `./adlc wait open` accepts `quota` and `timer` as reasons for a system wait.

### Changed

- `./adlc critic launch` and `./adlc verify <slug> --debug --feature` can reuse a passing final command check from an author run or an earlier launch attempt.
  The tested tree, check inputs, policy, environment and case coverage must match.
  Use `--rerun` with `./adlc verify` to run the check again.
- The code review brief explains how to record a missing test reachability map with `./adlc regression run` and fetch it with `./adlc reach sync`.
- In `resolve`, authors evaluate the defect and the proposed repair separately for decisions the workflow assigns to them.
  Reviewers flag unnecessary mechanisms and check that a safeguard permits normal work after a restart or handover.

### Fixed

- After moving a Lead session to another account or terminal, run `./adlc lead resume <slug>` in the same worktree to continue the open run once the previous writer and its children exit.
  ADLC recognizes a reused process number when the start time identifies a different process.
  A time zone change alone does not prove that the writer exited.
- In a review with section headings, `./adlc child collect` reads new findings only under `## Findings`.
  A heading such as `### S2 repair check` under `## Earlier finding checks` no longer creates a finding or changes the verdict.
- `./adlc merge` waits for the machine lock before it prepares a candidate and keeps the lock through the push.
  A queued merge checks the current target after it acquires the lock.

## 0.2.37 — 2026-12-14

### Action needed

- Before using `./adlc spend run` in a repository with an existing `.codex/rules/adlc.rules`, add the two prompt rules as described in “Repair the paid command prompts” in `.adlc/local/share/adlc/references/setup.md`.
  Restart Codex and verify both command forms.
- Review the inputs of configured command checks before you upgrade.
  List extra repository dependencies that invalidate a passing result under `checks.commands[].invalidate_on` in `.adlc/config.yml`.
  For a check that must always run because it depends on external state, omit `paths`.
  See [ADLC configuration](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20configuration.md).

### New

- `./adlc spend run <slug> <start options> -- <command> [args...]` launches a command once after ADLC saves the reservation and writes any configured stack stop file.
  It preserves arguments and the exit status.
  Use `./adlc spend end` to record actual costs.
  A persona run now accepts optional `--harness` and `--model` details.
- A Lead can use `./adlc orca browser bind`, `check`, and `release` to keep a trial page across stages and release it without closing an operator-owned page.
- The active Lead can run `./adlc sync` to activate the release in the branch's `.adlc/lock` during an open feature.

### Changed

- `./adlc merge` reuses a passing configured command check from an eligible final run when its declared inputs still cover the candidate.
  The verification report identifies the run that executed the command.
  The optional `invalidate_on` paths invalidate reuse without selecting the check for a new change.
- Specification authors limit failure checks to the required outcome.
  Reviewers and authors consider removing a repair that causes a regression when the simpler implementation still satisfies the requirement.

### Fixed

- `./adlc verify` avoids a broad test run when only feature records changed and no reachability map exists.
- `./adlc kpi` counts a single resolve pass that covers multiple reviews once.
- Lead selection retains readable quota reservations when another checkout has an unreadable configuration.
- `./adlc sync` can activate the pinned release in an idle checkout after a busy command releases its lock.
  The record check in `./adlc verify` and commands with an explicit `ADLC_BIN` use the selected release.

### Known issues

- A failed save or launch can leave an open reservation.
  Check `./adlc status <slug>` before retrying.
  Settle the reservation at zero only when you know the command did not run and incurred no charge.
  Leave uncertain costs open until you can account for them.

## 0.2.36 — 2026-12-13

### New

- Added the `lock` key (`machine` by default, or `none`) on `checks.pytest.<suite>` and `checks.commands` entries in `.adlc/config.yml` (documented in [ADLC configuration](https://github.com/PowerInside-Lab/adlc/blob/main/src/adlc/resources/references/configuration.md#the-machine-wide-test-lock)).
  When every suite and final check that `./adlc verify` or `./adlc merge` starts declares `lock: none`, the run skips waiting on `heavy-run.lock` while preserving stale-input checks and owned-process tracking.
- Added the read-only `./adlc findings` command (`--since`, `--after-commit`, `--at-commit`) and the bundled `references/review-findings-audit.md` procedure to extract confirmed review findings across active and archived feature records into tab-separated rows for recurring-defect analysis.
- Added an opt-in `selection: true` contract on `checks.commands` entries in `.adlc/config.yml` (requiring `results_json`, documented in [ADLC configuration](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20configuration.md)).
  `./adlc verify`, `./adlc merge`, and `./adlc regression run` pass changed-path and mode context through `ADLC_CHECK_INPUT`, validate structured selected and executed test case results with redaction, refuse invalid exit-0 selections, and show focused versus full coverage in verification output and critic briefs.

### Fixed

- Reachability selection in `./adlc verify` and `./adlc merge` now honors explicit `declared_only` entries in `.adlc/test-map.yml` for unindexed Python source files before running importer discovery.
  A declared standalone Python script no longer defers the `unit` and `integration` suites when another changed path leaves the safe trees.
- Lead review import (`./adlc child collect` and `./adlc child accept`) now uses `## Verdict` bullets only as a fallback when the critic lists no structured findings or failed earlier-finding checks, preventing verdict summary bullets from becoming duplicate malformed findings while keeping new objections visible when ADLC carries an omitted earlier check forward.

## 0.2.35 — 2026-12-13

### Fixed

- `./adlc verify` and `./adlc merge` no longer include the machine hostname in the execution-settings fingerprint or require an equal hostname to read local `heavy-run.lock` holder progress.
  A dynamic hostname change during a queue wait now keeps the prepared queue turn instead of dropping it as stale, and waiting runs continue to see live holder progress.
- Lead review import (`./adlc child collect` and `./adlc child accept`) no longer promotes top-level criterion-note bullets under `## Findings` into malformed findings when the independent critic states an unconditional clean verdict (`ship`, `approve`, or `security-approved`) with no request gap, no defects, no structured findings or failed closures, and an explicit `None.` or `No findings.` opening line.
  The bundled `review.md` template now also directs critics to write only `None.` under `## Findings` when no findings exist and to place criterion check notes under `## Request check` or `## Process notes`.
- `./adlc resolve-pass` and `./adlc finish` now accept bound finding-decision questions written with a colon-delimited explanation (`Decision for <finding> in <review path>: <explanation>`, including multiline text) in addition to the bare subject.
- Lead-mode review context (`./adlc brief`, `./adlc critic launch`, and `./adlc child accept`) now advances the review round and populates preceding-round `Prior reports` after an `all-closed` resolve pass, while legacy coordinator records retain `revised`-only round advancement.
- `./adlc orca start` now fetches `origin` at most once across all completed blockers, checks each blocker's named `adlc.yml` directly in the local checkout and completion commit before scanning remote refs, and restricts fallback `git grep` scans to `adlc.yml` files regardless of host pathspec environment variables.

## 0.2.34 — 2026-12-13

### Changed

- In Lead mode, `./adlc orca start` now selects the Lead based on the work needed to deliver the whole feature, including integration, verification, and repairs.
  ADLC tries Codex GPT-6.2 Sol at medium effort first, then Claude Sonnet 5.5 at medium effort, then Jev.
  Retry and resume reuse the saved assessment.
  An explicit `--lead` choice still takes precedence.

### Fixed

- The [review instructions](https://github.com/PowerInside-Lab/adlc/blob/main/src/adlc/resources/references/model-policy.md#the-provider-pairing-rule) now distinguish the two execution modes.
  Lead mode prefers a different provider for review and can use the author’s provider in a separate session.
  Coordinator mode requires a different provider.
  Automatic Lead replacement also permits a previous reviewer’s provider when no other eligible provider is available.

## 0.2.33 — 2026-12-12

### Changed

- Updated bundled `references/model-policy.yml` Codex defaults to register `gpt-6.2-sol` (`medium` for `coordinator`, `chooser`, and `light` stages) and select `gpt-6.3-astra` across `specification`, `plan`, `build`, `review`, `spec_review`, and `plan_review` stages while keeping `gpt-6.1-sol` registered for historical records.
- Aligned continuing Lead and coordinator `plan`/`build` author defaults across `claude-fable-5-2`, `gpt-6.3-astra`, and `gemini-4-neon`, raised complex review defaults across providers, and added `lead_tiebreak` ordering plus delegate tie-breaking that preserves the preferred independent reviewer.
- Removed `grok` from the default automatic `reviewers` pool while keeping its harness configured for explicit manual selection (`./adlc runners <slug> --critic grok`).

## 0.2.32 — 2026-12-12

### Fixed

- Lead review import (`./adlc child collect` and `./adlc child accept`) now skips prose and example bullets inside numbered finding blocks (`### F<n>`, `### K<n>`, `### S<n>`, and nested subheadings) instead of promoting them into phantom incomplete findings, while continuing to preserve top-level unnumbered objections outside numbered findings.
- `./adlc verify` now clears `heavy-run.lock` progress as each child command finishes and publishes live progress without a pytest inactivity timeout during non-pytest command checks, stopping false stale-holder warnings on waiting worktrees while long browser or command checks run.
- `./adlc regression run` now records reachability shards (`--dist=loadfile`) across all configured pytest trees when `coverage` supports `sysmon`, merges shards fail-open after saving the regression note, and prunes modules absent from the recorded commit without erasing remote edges or regressing behind `origin`.
- `./adlc regression status` and selector reasons now report the reachability map's age in commits.

## 0.2.31 — 2026-12-12

### Action needed

- Upgrade active worktrees and target branches together with `./adlc upgrade --version 0.2.31` before merging features whose records adopt the new structured review findings, failed-child records, or wait process identity, because earlier releases reject those new fields during validation.

### New

- Bundled release-owned design principles and requirements in `references/requirements.yml`, with `events.py` recording structured command outcomes and diagnostic codes outside the worktree.
- Added tolerant Lead review import (`review_import.py`) that captures the original critic report outside the checkout, stores its digest, canonical `finding_records`, and reviewed tree in history, and preserves findings across en/em dashes, restarted IDs, and unnumbered objections.

### Changed

- `./adlc critic launch` now passes assigned output paths and bound verification runs in the critic brief, allows a separate critic session on the sole eligible provider (or unknown answering model) while still honoring explicit restrictions and zero quota cutoffs, and passes prior concrete objections to retry critics so accepted reviews retain missed concerns.
- `./adlc verify` now runs stack readiness preflight before waiting in the shared `heavy_run` queue, supports partial bounded `--debug` selections when unresolved paths are present, and records elapsed waits for exited verifiers while live verifiers retain their hold.
- Clean target advances and omitted scratch files now preserve Lead review credit when the source matches recorded inputs, and operator answers can be reused across reports.
- Lead runtime files now tolerate JSON formatting changes (such as trailing newlines from hooks), private `child-*.json` files are excluded within configured feature directories during `./adlc commit`, browser cleanup warns at `close`, and two false activation self-holds were narrowed.

## 0.2.30 — 2026-12-12

### Fixed

- `lifecycle._lifecycle_shape_problems` now preserves the `phase_free` exemption for Lead-mode history entries recorded before the feature's first `plan` entry even after a later `plan` freezes `phases`.
  Previously, escalating a direct-route Lead feature to `plan` caused `./adlc begin implement` to fail with `implement entry needs phases: [ids]` on the pre-plan entry; post-plan non-repair phased entries continue to require explicit phase IDs.

## 0.2.29 — 2026-12-12

### Fixed

- `documents.review_closure_problems` no longer rejects a completed review report when bullets under `## Author fixes` omit a `Fix:` or `Note:` prefix (or `Evidence:` / `Nonblocking:` keywords), so headless critic reports that include process observations or plain author-fix bullets are accepted cleanly by `./adlc child accept` and `./adlc finish`.
- Finding-field extraction (`Scope:`, `Basis:`, `Evidence:`) in `documents.review_closure_problems` now scans outside code fences and stops at the next Markdown heading, so bullets in `## Author fixes` cannot satisfy missing fields of the final finding.

## 0.2.28 — 2026-12-12

### Fixed

- `./adlc lead checkpoint`, same-owner `./adlc lead resume`, and the operator-question hook no longer rewrite tracked `adlc.yml` or `timeline.md` on a closed Lead feature that has no open run and no unaccepted child.
  They continue to verify the Lead writer, prune exited `writer_children` in local runtime state, synchronize open-run hook state, and return the next delivery action while keeping the feature checkout clean for `./adlc merge`.
  Mutating post-close operations (replacement Lead claims, post-close child launches, and child acceptance) continue to persist their record changes.

## 0.2.27 — 2026-12-12

### Fixed

- `verify._delivery_proof` now records a version-1 `delivery_proof` for passing final runs that have complete suite results with zero Python cases (such as frontend-only changes verified by `browser-e2e`).
  Previously omitting `delivery_proof` prevented `merge._prepared_from_evidence` from recovering a candidate child's just-committed verification evidence, forcing every frontend-only `./adlc merge` to run its entire browser suite twice per candidate while `_reuse_delivery` continues to require fresh execution of non-deferred final command checks across separate outer merges.

## 0.2.26 — 2026-12-12

### Fixed

- `affected.tree_hash`, `affected` reader-candidate filtering, `verify.relevant_dirty`, and `reach` now load `.adlc/config.yml` and `.adlc/test-map.yml` once through `affected.inert_checker` instead of re-deriving test-map inputs per path across every file in the repository.
  This eliminates multi-minute stalls during `./adlc critic launch`, `./adlc verify`, and `./adlc merge` on large repositories without changing tree hashes or verification selection.

## 0.2.25 — 2026-12-12

### Fixed

- `orca_cli.Orca.worktree_list` now accepts rows whose `branch` is an empty string (such as an unrelated detached-HEAD or uninitialized checkout registered in Orca) while continuing to reject missing or non-string paths, branches, and non-boolean `isMainWorktree` fields with `incomplete_identity`.
  Previously an unrelated empty-branch checkout in Orca blocked `./adlc orca start` and `./adlc begin` for every repository on the machine.

## 0.2.24 — 2026-12-11

### Fixed

- `workflow_rules.review_context` now uses the single `code` object scope for unphased code reviews (such as direct-route Lead features with `phases: []`), matching only unphased code review and acceptance history.
  Previously `review_context` returned an empty scope map for unphased code reviews, causing `./adlc child accept` and `./adlc finish` to reject every finding with `state a reviewed Scope`.

## 0.2.23 — 2026-12-11

### Fixed

- `./adlc child accept` now applies strictly mechanical formatting fixes to an unedited headless critic report before validating closure: it continues unambiguous contiguous restarted finding IDs (such as `F1` or `K1`) on finding headings and `## Request check` summary lines when both source and destination IDs are disjoint from protected sections, and promotes `## Simplicity result` from `Result: pass` to `Result: fail` when a `K` finding is named (never weakening `fail` to `pass`).
  Report and child-result rewrites preserve line endings and file modes, update `report_digest` and `output_fingerprint` consistently, and roll back exact bytes and modes if any later acceptance step fails.
- `documents.read_findings` now ignores headings inside fenced code blocks so quoted examples never count as findings or trigger simplicity failures.

## 0.2.22 — 2026-12-11

### Fixed

- `lead.check_review_evidence` now allows a failed bound review verification run to be superseded when the latest matching run on the exact same `scope`, `stage`, `head`, stable tree (`tree_before == tree_after`), `selection_base`, `selector`, `feature_reader_modules`, and `keyword`/`marker` filters passed with complete suite results (`required_selection_complete` and `has_complete_suite_results`).
  Different trees, narrower filters, incomplete original runs, and later re-failures continue to fail closed.
- `install._atomic_write_text` and `_atomic_write_bytes` now preserve the existing file mode and skip rewriting files whose bytes and mode are already unchanged (still allowing explicit mode replacement on unreadable files), preventing `./adlc upgrade` and `./adlc sync` from turning `0644` tracked files into `0600` and breaking Lead `output_fingerprint` checks.

## 0.2.21 — 2026-12-11

### Changed

- Upgraded Codex Astra policy candidates (`specification` substantial/exceptional, `plan` complex, `spec_review` complex) from `gpt-6-astra` to `gpt-6.3-astra` with unchanged efforts, while retaining `gpt-6-astra` in `codex.models` for existing and archived feature records.
- Added the full supported Codex effort scale (`low`, `medium`, `high`, `xhigh`, `max`, `ultra`, `persistent`) with per-model effort subsets so `gpt-6.3-astra` supports `max`, `ultra`, and `persistent` while earlier Codex models keep their supported subsets.

### Fixed

- `documents.review_closure_problems` and `lifecycle._finding_id_problems` now resolve finding IDs in `Earlier finding checks` and `closure_findings` across all earlier review entries before `before_seq` (for example, `code-security-review` verifying `plan-security-review` findings), instead of rejecting cross-object checks as unknown findings.
- Hardened prior-decision lookups in `documents.review_closure_problems` to read only under `## Confirmed finding decisions` and ignore resolutions recorded at or after `before_seq`, and aligned `lifecycle._simplicity_problems` and `state.validate` (`recorded_simplicity`) on nonblocking vs blocking `K` closure checks in security reviews.

## 0.2.20 — 2026-12-11

### Fixed

- `collector` now ignores Claude Code's local `<synthetic>` assistant messages and explicit zero-token `isApiErrorMessage` rows when aggregating session usage, turn counts, and context logs.
  Previously a spend-limit or rate-limit error appended by Claude Code nulled `served_model`, `provider`, and `reasoning_tokens` for the session, blocking `./adlc lead resume` after `./adlc lead replace` with `the session counter does not extend the accepted measurement`.

## 0.2.19 — 2026-12-11

### Fixed

- Added `./adlc lead publish-notes <slug>` for Lead-mode features and updated `linear.publish_notes` to report `./adlc lead publish-notes <slug>` as its retry command in Lead mode (instead of coordinator-only `./adlc orca after-wake <slug> --json`, which Lead mode refuses).

## 0.2.18 — 2026-12-11

### Fixed

- Removed a redundant local `orca_cli` import in `control._run` introduced in `0.2.17` that caused `UnboundLocalError` in commands invoking `orca_cli` (including `./adlc upgrade`).

## 0.2.17 — 2026-12-11

### New

- `./adlc lead replace <slug> [--lead <harness[:model]>]` launches an eligible replacement Lead after the previous Lead exits and any running child finishes, preserving existing feature records, usage, and completed child artifacts while excluding prior critic families and guaranteeing at least one remaining independent critic outside the authoring union.

### Fixed

- `./adlc orca start <slug>` in Lead mode now selects an eligible replacement Lead automatically when an exited non-explicit Lead hits its quota cutoff, is excluded, or overlaps prior critics (retaining explicit `--lead` restrictions unless the operator runs `./adlc lead replace`).
- `./adlc lead resume` verifies that the claiming session's measured model and effort match the reserved Lead selection, and `start_terminal` reports quota for the active replacement selection instead of the original pairing.

## 0.2.16 — 2026-12-11

### Fixed

- `./adlc merge` in Lead mode now exempts `answering turn in progress` when activating a newer `.adlc/lock` merged from the target branch, provided every active answering turn for the feature is proved to match the closed Lead owner's `session_digest` and recorded terminal (matching coordinator `close` delivery behavior; foreign answering turns, missing terminal ownership, unanswered questions, active children, and non-owner callers still hold).

## 0.2.15 — 2026-12-11

### Fixed

- `stage_selection`, `./adlc critic launch`, `./adlc child accept`, and `./adlc merge` now distinguish a known multi-provider harness without a recorded model (such as a post-close `delivery-repair` observation from `antigravity`, whose bounded policy provider set `{anthropic, google}` is already excluded) from an unlisted or unbounded unknown producer: independent critics from outside that provider set (such as `grok` or `codex`) remain selectable and acceptable in Lead mode, while overlapping providers and unlisted tools fail closed across Lead selection, Lead child acceptance, and post-close merge coverage.
- Lead critic selection and acceptance now pass `coordination.delivery_repair_producers` so driver-only post-close `delivery-repair` observations are enforced before they are copied into `adlc.yml`.

## 0.2.14 — 2026-12-11

### Changed

- When `workflow.unattended_merge: true` is configured and a feature targets an unprotected branch other than the repository's remote default branch (`origin/HEAD`, verified to resolve to a commit), high-risk features keep `no-stops` (for exact requests) or `start-only` (for open-ended requests) instead of promoting to `end-only` or `start-and-end`, while keeping all mandatory security critics (`plan-security-review`, `code-security-review`).
- `./adlc merge` and `stops.effective` recheck `workflow.unattended_merge`, `origin/HEAD`, and `protected_branches` live before delivery for non-explicit high-risk stops, restoring operator merge approval if the target becomes the default branch, `origin/HEAD` is missing or dangling, or unattended merge is disabled; high-risk deliveries to `origin/HEAD` and every delivery to `protected_branches` retain operator merge approval.

## 0.2.13 — 2026-12-11

### Fixed

- `lead.check_review_evidence` allows `code-security-review` to be accepted with `security-approved` when its bound debug test run completed (`required_selection_complete: true`) with `failed` and an open sibling `code-review` already covers the same phases for `resolve` (preventing a deadlock when `code-security-review` finds no `Action: act` security defect on code with pre-existing unit-test failures; static failures, incomplete selections, and missing open `code-review` still refuse).

## 0.2.12 — 2026-12-11

### Fixed

- `./adlc critic launch` and `./adlc lead resume` / `lead.pending` now derive the next stage via `_effective_next_stage` (including post-close review obligations after a delivery repair on a closed feature), and `lead.pending` recommends `./adlc critic launch <slug>` for critic stages rather than `./adlc begin ...`.

## 0.2.11 — 2026-12-11

### Fixed

- `documents.review_closure_problems` allows `plan-security-review` and `code-security-review` to mark unresolved ordinary (non-`act`) findings from an earlier review as `remaining-defect` with `Blocks: no`, matching the security-verdict rule that only `Action: act` findings block security reviews (while ordinary reviews and security `act` findings still require `Blocks: yes`).

## 0.2.10 — 2026-12-11

### Fixed

- `./adlc child accept` in Lead mode mechanically promotes an understated headless critic verdict (for example `approve with changes` alongside an `Action: act` security finding or failed closure, or `approve`/`ship` alongside failed simplicity) to the required stricter verdict in both the report and child result artifact after verifying the unedited critic output, preventing a deadlock between `control.finish` verdict validation and the child output fingerprint check.
- Antigravity launches (`./adlc orca start`, `./adlc lead replace`, headless child launches, and `launch_text`) pass session-scoped `--settings '{"trustedWorkspaces":[...]}'` for the active worktree path so new worktrees open without an interactive workspace-trust prompt and without modifying `~/.gemini/antigravity-cli/settings.json`.

## 0.2.9 — 2026-12-10

### Changed

- Antigravity's automatic quota route now maps both Gemini 4 Carbon and Gemini 4 Neon to Claude Sonnet 5.5 when the Gemini pool is at its cutoff and the third-party pool has room, so one Lead session does not exhaust the narrow 5-hour third-party window; Claude Opus 5.5 remains available through Antigravity by explicit selection.

## 0.2.8 — 2026-12-10

### Fixed

- `./adlc orca start` repeats its `git fetch` of origin after 1, 2, and 4 seconds when Git refuses it only because another Git process of the same repository holds a lock (the commit graph or a remote-tracking ref), so several features started at the same moment no longer refuse with `origin history could not be fetched for the completion proof`.

## 0.2.7 — 2026-12-10

### New

- `./adlc quota` prints each quota pool (`codex`, `claude-code`, `claude-code:fable`, `grok`, `antigravity:gemini`, `antigravity:claude`) with its windows, reset times in Toronto, cutoff, active assignments, and whether automatic selection skips it.
  `./adlc quota cutoff <pool> <percent>` and `./adlc quota cutoff <pool> --clear` set and remove your own cutoff of a pool (`all`, a harness, or a model group) in `~/.config/adlc/quota.yml`, outside every repository.
  Every automatic selection applies it (Lead author, delegate, and critic; coordinator-mode authors and critics; the start build; the usage-limit switch); it applies also with paid extra usage, and `0` blocks the pool even without a quota reading ([ADLC guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20guide.md#models-harnesses-and-critics)).
- When the Antigravity Gemini pool is at its cutoff and Antigravity's separate third-party pool has room, automatic selection routes Gemini 4 Carbon's work to Claude Opus 5.5 and Gemini 4 Neon's work to Claude Sonnet 5.5 through Antigravity (`quota_routes` in the model policy); independence rules treat the routed run as Anthropic, and the model audit reads it against the routed model.

### Changed

- When every candidate has a quota reading, automatic selection ranks candidates by the quota left before their cutoff divided by their active assignments plus one, instead of active assignments first: an idle pool that is almost spent no longer wins over a busy pool with plenty left.
  Without a complete reading, active assignments still rank first.

## 0.2.6 — 2026-12-10

### Fixed

- Coordinator worker instructions and CLI argument errors clarify that syntax or missing-flag mistakes (`unrecognized arguments`, missing required flags, or invalid option values) should be resolved via `./adlc <subcommand> --help` and retried without counting toward the two-failure stop or sending `worker_done --outcome failed` (which permanently settles the dispatch and blocks later lifecycle writes).
- `./adlc lead checkpoint` prunes already-exited descendant PIDs from `.lead.json`'s `writer_children` so macOS PID wrap after a long session does not collide with unrelated processes and falsely keep `lead.release_state()` in `unresolved`.

## 0.2.5 — 2026-12-10

### Fixed

- `./adlc merge` in Lead mode exempts `antigravity agentWait` holds when the Antigravity Lead owner itself delivers a closed feature with no coordinator assignment, and checks tracked ADLC children (`lead.children`) rather than blocking on background worktree dev servers kept running for browser E2E checks.

## 0.2.4 — 2026-12-10

### Fixed

- `./adlc merge` in Lead mode activates a merged `.adlc/lock` pin when the Lead owner itself delivers a closed feature with no open stage run and no active or unresolved child writers (exempting only the Lead's own delivery command and ancestor shell chain).

## 0.2.3 — 2026-12-10

### New

- `./adlc begin specification` mechanically captures the verbatim feature request into `docs/features/<slug>/request.md` fenced as untrusted data with normalized `Title SHA-256` and `Description SHA-256` hashes (omitting temporary `inlineMedia` access URLs and stripping ADLC's own leading `ADLC feature: <slug>` line), and `./adlc task read <slug> --save` refreshes the snapshot explicitly on `respecify` or after operator-confirmed edits while plain `./adlc task read <slug>` stays read-only.
- When `request.md` exists and all four completeness conditions hold (exact request with no direction check, explicit outcome/boundary/verifiable checks, and no codebase contradiction), `specification` writes a concise delta `spec.md` (~200–400 words) pointing to `request.md` instead of restating it, prohibiting invented or tightened implementation mechanisms.
- `./adlc task feedback <slug>` now detects post-snapshot Linear `title` and `description` edits (and unlinked/mismatched snapshot sources) alongside uncited human comments; `code-review` runs `./adlc task feedback <slug>` even after a completed `spec-review`, and complexity/workflow classification reads `request.md` together with `spec.md`.

## 0.2.2 — 2026-12-10

### Fixed

- Antigravity runtime identity resolution verifies the live ancestor `agy` process working directory when `conversation_summaries.db` holds an empty `workspace_uris` entry for an interactive `--prompt-interactive` session, so `./adlc lead resume` binds ownership on the first turn without weakening cross-workspace mismatch checks.

## 0.2.1 — 2026-12-10

### Fixed

- `./adlc orca start` passes `--prompt-interactive` before the initial Lead Author prompt when launching an Antigravity (`agy`) Lead session instead of passing a positional prompt argument that `agy` rejects.

## 0.2.0 — 2026-12-10

### New

- New features started through `./adlc orca start` now default to one continuing **Lead Author** session (`--execution-mode lead` or `--lead <tool[:model]>`) that carries `specification`, `plan`, `implement`, `resolve`, and `close` in the same session, with optional request-bound coding delegation (`./adlc lead delegate`, `child wait|collect|accept`) and independent background reviews (`./adlc lead review`, `checkpoint`, `resume`, `replace`) ([ADLC overview](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20overview.md) and [ADLC Orca](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20Orca.md)).
- Optional `workflow.execution_mode` (`lead` or `coordinator`) and `lead` (`author`, `delegate`, and `critic` preferences with required `tool` and optional `model` and `effort`) in `.adlc/config.yml` configure repository defaults and role preferences ([ADLC configuration](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20configuration.md)).
  Startup evaluates request need once, selects the Lead, optional delegate, and independent critic together under provider independence and live quota readings, and reserves the Lead under the repository allocation lock.

### Changed

- Existing features with saved records or pending startup requests retain their saved execution mode, including legacy coordinator records without an explicit mode, and refuse mode conversion before launch.
  Pass `--execution-mode coordinator` (or any coordinator-specific option) to start a new feature under the multi-session coordinator.

## 0.1.17 — 2026-12-10

### New

- `./adlc reach sync` and `./adlc reach publish` share the local reachability map (`.adlc-cache/reach.json`) across machines through `origin`'s hidden `refs/adlc/reach` ref (gzipped `reach.json.gz`).
  `./adlc sync` and `./adlc worktree setup` fetch and update the local map fail-open whenever `origin` holds a newer recording.
  `./adlc regression run` publishes the local map to `origin` without force after recording or reading a concluded attempt, preserving modules recorded by other machines.

## 0.1.16 — 2026-12-10

### New

- `./adlc spend start` accepts `--kind external --target <https-url>` for direct paid requests to external HTTPS providers without a local stack or Account.
  It requires a non-loopback `https` URL with no embedded credentials, query parameters, or fragments, writes or removes no local stack stop file, and accounts actual spend through `./adlc spend end` against the feature budget.

## 0.1.15 — 2026-12-10

### Changed

- `./adlc merge` delivers unattended merges (`no-stops`, `start-only`, and `workflow.unattended_merge` below high risk on unprotected branches) when the target branch has an open batch-regression failure, once the candidate's own delivery checks pass.
  The delivery output reports `regression: open failure at …` for the target branch.
  Attended merge questions continue to highlight an open batch failure for operator confirmation, and unreadable batch-regression records continue to block every delivery.

## 0.1.14 — 2026-12-10

### Changed

- `./adlc merge` retries the failed or erroring cases from each completed pytest execution in a single pytest request.
  ADLC still verifies each case on the same candidate tree with equivalent execution settings.
  An incomplete retry or another failure blocks delivery.
  A passing retry requires a confirmed repair owner before ADLC accepts it as flaky.

## 0.1.13 — 2026-12-10

### New

- `--route <entry>` (`--reviews` alias) on `./adlc orca start` and `./adlc workflow` selects the stage route (`direct`, `plan`, `plan-reviewed`, `spec-reviewed`, `all-reviews`, or `doc-only`, while legacy `document`, `phased`, `planned`, `reviewed`, and high-risk `secured` remain readable), and `--critic` (`--review` alias) on `./adlc orca start`, `./adlc workflow`, and `./adlc runners` selects critic harnesses; conflicting alias pairs fail closed before creating a worktree or writing the record.
- `workflow.route`, `workflow.stops`, and `workflow.unattended_merge` in `.adlc/config.yml` configure repository-wide workflow defaults, and the `start-only` stop level keeps initial direction agreement while omitting `accept` and the final `merge` prompt ([ADLC configuration](https://github.com/PowerInside-Lab/adlc/blob/main/src/adlc/resources/references/configuration.md#workflow)).
  When `workflow.unattended_merge` is `true`, automatic exact requests below high risk use `no-stops` and requests needing direction agreement use `start-only`; transitioning into high risk promotes `no-stops` to `end-only` and `start-only` to `start-and-end`, including explicit stops chosen before risk classification.
- `--base-branch <branch>` on `./adlc orca start` and `./adlc begin specification`, together with optional `base_branch` and `protected_branches` (default `[prod, production]`) in `.adlc/config.yml`, cuts feature worktrees from, runs diffs, test selection, critic briefs, and batch regression checks against, and delivers verified merges into a full remote branch without changing `origin/HEAD` ([ADLC configuration](https://github.com/PowerInside-Lab/adlc/blob/main/src/adlc/resources/references/configuration.md#base-and-protected-branches) and [ADLC Operator Guide](https://github.com/PowerInside-Lab/adlc/blob/main/src/adlc/resources/references/configuration.md#branching-parallel-waves-and-production-hotfixes)).
  Protected destinations retain operator `merge` approval across workflow overrides and target refreshes, and `./adlc orca start` verifies that completed same-repository Linear blockers reached the dependent feature's target branch.

### Changed

- Below high risk, automatic routing selects `direct` without a design decision and `plan` (`specification` → `plan` → `implement` → `code-review` → `close`, without intermediate `spec-review` or `plan-review`) with one, skips unused workflow-judgment model calls when route or stops choices are fixed, and directs `code-review` to read the linked Linear issue whenever no completed `spec-review` covers the current specification.
- `specification`, `plan`, and `code-review` apply `Screen contract`, live prototype mockup phases, visual look-approval stops, and `Screen comparison` only when the request or linked issue names a design reference or `.adlc/rules/` explicitly requires mockups, and `specification` classifies non-secret read extensions within the caller's existing authorization and tenant scope below high risk.
- `brief.conditional_reads` populates both `implement` and `code-review` briefs, matching changed branch paths and repository-relative backtick paths in `spec.md` when a feature has no plan phases (such as on `direct`).
- `./adlc verify` and `./adlc merge` omit unrelated `smoke.application`, `source_audits.all`, and missing-map Python additions — and skip the shared `heavy_run` test lock when no `scope: final` command check applies — for resolved changes confined to `safe_trees` or safe root files with empty declared `reverse_map` readers or a complete Python-reader search returning no readers.

### Fixed

- `./adlc merge` skips a redundant post-close `code-review` when reverted or target-branch-converged commits after `close` leave zero net non-inert tree difference against the reviewed baseline, and preserves the generated merge commit SHA before pushing so Linear completion reports the exact delivered commit and target branch without duplicate comments on retry.
- `./adlc resolve-pass` and `./adlc verify` apply Python-independent audit exemptions when closing `Missing test evidence` findings and align `resolve` next-action output with permitted closure when `required_selection_complete` is `true` and every failed case matches valid base proof.
- `adlc_pytest_plugin` resolves the active branch through `git --git-dir <dir> symbolic-ref --quiet HEAD` on Git 2.55+ `reftable` repositories (where `HEAD` holds `ref: refs/heads/.invalid`) and fails closed when a worker's `reftable` branch cannot be resolved.

## 0.1.12 — 2026-12-09

### Fixed

- `./adlc orca after-wake` and `./adlc orca assignment drop` treat a delivery worker (`./adlc orca launch <slug> --deliver`) as a completion candidate only when delivery succeeded or the worker reported `succeeded`, so a failed delivery worker can be dropped when a post-close review or delivery retry is required.
- `./adlc orca assignment drop` clears a non-live Antigravity assignment whose Orca terminal tab has been closed and whose bound writer processes have ended, releasing any retained Orca Dispatch state.

## 0.1.11 — 2026-12-09

### Changed

- `./adlc orca start` refreshes `refs/remotes/origin/<default>` once before creating a new feature worktree, continuing from the local remote-tracking ref when offline.
  `./adlc orca launch` no longer fetches or merges the remote default branch between completed stages, so running features keep their worktree's pinned release across stage transitions.
- `./adlc merge` enters the `.adlc/lock` runtime and synchronizes `.adlc/local/` and the feature's active `close` lease pin on a built merge candidate when merging the default branch advances `.adlc/lock`, while suspending the outer `merge` runtime lock across candidate verification and execution and preserving other stages' active leases.

### Fixed

- Accepted stage completions no longer hold `./adlc sync` or `./adlc orca launch` on an open `--keep-open` Orca TUI terminal that has no active, protected, or uncertain hook turn and no surviving writer child.
- `./adlc orca after-wake` releases reported, Orca-settled non-author `--keep-open` terminals once idle without waiting for prior process exit, while retaining continued author terminals across `resolve` and approval presentations.
- Runtime lease and activation checks parse `.driver.json` fail-closed, prefer the driver assignment's `tool` and `terminal` over stale local state, and verify Orca Dispatch identity before clearing an Antigravity `agentWait` hold.

## 0.1.10 — 2026-12-08

### Fixed

- `./adlc sync` and `./adlc install` pass the `.adlc/lock` digest to the target runtime and bypass an older `active_pin` or `.adlc/local/bin/adlc` launcher when `.adlc/lock` advances.
  Before, running `./adlc sync` after `git pull` or `git merge` updated `.adlc/lock` from an earlier release re-entered `./adlc` until `uv run` reached its recursion limit, and an open stage's `active_pin` routed `./adlc sync` to the earlier release.
- `adlc init` on a checkout that already has `.adlc/lock` enters without runtime re-entry and releases its shared runtime lock so synchronization can activate the initialized pin.

## 0.1.9 — 2026-12-08

### Action needed

- Upgrade on the default branch with `./adlc upgrade --version 0.1.9` and migrate `.adlc/config.yml` and `.adlc/test-map.yml` in the same commit as the new release pin, rewritten hooks, and project settings.
  Run `./adlc validate` before committing.
- From 0.1.6 or earlier, first run `./adlc upgrade --requirements-url <url> --requirements-sha256 <sha256>` without `--update-hooks`, then run `./adlc upgrade --version 0.1.9`.
- Remove `paths.archive_dir` after moving existing archives to `<features_dir>/archive`, and remove `paths.agent_instructions`.
  ADLC derives instruction files and archive placement.
- Replace `linear.area_projects` and `linear.suite_projects` with `linear.project_id`; an empty value means no Linear project.
- Remove `prediction`; automatic prediction and the workstation `ADLC_PREDICTION_BACKEND` environment variable remain supported.
- Remove command and pytest `prerequisite_env`; ADLC supplies the applicable `VIRTUAL_ENV`.
  Keep suite execution variables in `checks.pytest.<suite>.env`.
- Replace `require_primary_checkout`, `required_urls`, and `required_env` with `requires.primary_checkout`, `requires.urls`, and `requires.env` in each `checks.commands` entry, and remove `defer_on_missing_prerequisite`.
- Replace the `browser` mapping with `browser: true` or `browser: false`, removing `enabled` and `google_authorization_timeout_seconds`.
- Use only the `unit` and `integration` suite names under `checks.pytest`, remove `checks.pytest.*.paths`, and move `checks.pytest.*.ignore_paths` to `excluded_test_trees` in `.adlc/test-map.yml`.
- Delete `smoke.frontend`, run frontend checks under `checks.commands`, and keep unit smoke modules under `smoke.application`.
- Merge `reach_source_trees` into `source_trees` in `.adlc/test-map.yml`.
  Test trees join reader discovery automatically.
- Replace `declared_reader_files` with `reverse_map` entries containing `readers` and `declared_only: true`.
- Move `static_check_files` and `static_check_python_trees` inputs to `checks.commands[].paths`.
- Remove `adlc_record_trees`, `adlc_test_suite`, `smoke.adlc`, `source_audits.adlc`, and `package_scans`.
  ADLC derives record directories and its own internal unit, smoke, audit, and package-scan inputs.
- See [ADLC setup](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md) and [ADLC configuration](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20configuration.md) for the updated procedure and keys.

### New

- `./adlc doctor` reports installation state, hooks, project settings, Orca repository and base ref, harness sign-in coverage, Linear configuration, reach data, and remaining person-only actions without starting authentication or model calls.
- The bundled setup procedure (`references/setup.md`) discovers repository checks and test inputs, records eligible reach data, preserves unrelated project settings, asks separately for optional Codex command-rule consent, and presents the configuration diff before committing.
- Before selecting a coordinator, chooser candidate, author, or critic, ADLC reads remaining subscription quota from Orca (`orca account list --json`), skips installed harnesses at or above 98% usage unless extra usage is active and below its limit, and routes authors and critics to the eligible installed harness with the most remaining quota.
  `./adlc orca switch-after-usage-limit <slug>` replaces a stopped worker after a usage limit on `claude-code`, `codex`, or `antigravity`, including multi-phase `implement` runs.
- `coordinator: {tool, model, effort}` in `.adlc/config.yml`, `./adlc runners <slug> --coordinator`, and `./adlc orca start <slug> --coordinator` select the coordinator harness, model, and effort for the project or for one feature.
  `./adlc orca coordinator <slug>` and `./adlc orca start <slug>` replace a live coordinator that differs from the choice on the same Orca Run.
- `./adlc` measures the served model and effort directly from live Antigravity transcripts (`conversation_summaries.db` and `transcript.jsonl`) and live Grok sessions (`ADLC_GROK_SESSION_ID` or `active_sessions.json`).
- A coordinator can assign a build-cell repair worker after an accepted non-close stage, and a post-close feature-code repair requires an independent `code-review` before `./adlc merge`.

### Changed

- The bundled `coordinator` and `chooser` candidate lists both place `claude-code` (`claude-sonnet-5-5`) ahead of `codex` (`gpt-6.1-sol`).
- `adlc init` and `./adlc upgrade` merge ADLC setup and archive actions into `orca.yaml` and set the two repository Codex dialog settings in `.codex/config.toml` while preserving unrelated entries.
  Optional Codex allow-rule consent is stored under `~/.codex/adlc/consent/` and never read from repository files or `.git`.
- Linked `.venv` environments are supported without modifying their shared startup files.
- Without `.adlc-cache/reach.json`, delivery requires all discovered eligible `unit` modules while keeping excluded and opt-in tiers excluded.
- `./adlc orca launch` fetches the remote default branch between completed, committed stages, merges a later numbered release pin, synchronizes outside the earlier runtime lock, and aborts merge conflicts without automatic resolution.
- `./adlc sync` activates a staged release while an open stage's worker turn is idle, retaining its open run, pending questions, and uncommitted work without `./adlc orca reset`.
- Work whose required result and check cannot yet be stated runs as research outside the lifecycle with `templates/research-task.md`.
- Stage guidance uses targeted lookup of current owning documents verified against code instead of broad operator-note scans.
- ADLC hooks and light CLI commands resolve common Git directories from the file system and avoid loading command and coordinator modules on fast paths.

### Fixed

- `./adlc orca after-wake` resends a saved intake request under its existing request identity when Orca holds no record of it and no progress exists.
- An allowed logged `Stop` event finishes an answered worker turn wait even if turn-end attention times out, and Claude Code and Codex worker `Stop` hook timeouts are raised to 120 seconds.
- Codex worker `Stop` hooks invoke `./adlc hook operator-turn-end --tool codex` so a checked final-message question opens an operator wait.
- `./adlc finish` and `./adlc resolve-pass` retain the open run's captured `model`, `provider`, and `effort` when current session identity evidence is absent, and critic selection excludes harnesses whose model families can share an unattributed author's provider.
- Headless critic and chooser launches scrub parent coordinator session variables and bound Grok ancestor-PID matching so child runs do not inherit the coordinator's measured session.
- Delivery selects bounded static readers and qualified content readers without `.adlc-cache/reach.json` when test prediction fails, and `claude-code` prediction parsing drops unknown paths when valid candidates remain.
- `./adlc finish implement --verdict failed` commits failed implementation evidence while keeping the phase pending.
- Recovering an exited repair worker via `./adlc orca start` or `./adlc orca drop-assignment` preserves an open operator question owned by that worker, abandons an unfinished repair run, and drops open `pause` rows alongside `system-wait` rows.
- `./adlc upgrade` strips managed ADLC hook commands inside mixed `.claude/settings.json` hook groups without duplicating user hooks in the same group.
- The `resolve` completion check inspects only the reviews owned by the active `resolve` run or explicit target, and `./adlc set-risk` records the active or latest review identifier on the decision.

## 0.1.8 — 2026-12-07

### Fixed

- `./adlc merge` no longer stops with "`smoke.frontend` is no longer read" or "`checks.pytest.<suite>.paths` is no longer read" for a feature that started before 0.1.7.
  The merge verification also reads the configuration of the commit the feature started from, which still holds those keys; every read now ignores them.
  `./adlc validate` still refuses them in the checkout, so delete them there as the 0.1.7 entry states.

## 0.1.7 — 2026-12-07

### Action needed

- Upgrade from 0.1.6 or an earlier release in two runs, because those releases have no `--version`:
  first `./adlc upgrade --requirements-url <url> --requirements-sha256 <sha256>` with the values from the README of this release, without `--update-hooks`;
  then `./adlc upgrade --version 0.1.7`, which rewrites the ADLC hooks.
  [ADLC setup](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md#upgrade-adlc) states the procedure.
- Delete `paths` from each suite under `checks.pytest` in `.adlc/config.yml`: ADLC passes the selected tests to pytest, and the key is now refused.
- Delete the entries of `smoke.frontend` in `.adlc/test-map.yml`, which is now refused unless empty; run the frontend tests with an entry of `checks.commands` instead.
- Add `defer_on_missing_prerequisite: true` to each entry of `checks.commands` that sets `require_primary_checkout`, `required_urls`, or `required_env`: these conditions apply only with it, and an entry without it is now refused.

### New

- `./adlc runners <slug> --stage <stage> --harness <tool> --model <model> --effort <effort>` selects the harness and the model of one stage of one feature, including `implement` and each critic; `--clear-stage` returns the stage to the inherited choice.
  Claude Opus 5.5 and Claude Sonnet 5.5 run through Antigravity when the operator selects them this way.
  `./adlc orca start` accepts `--spec-harness` with `--spec-model` for the specification.
  An unqualified Claude choice still runs in Claude Code, and an Anthropic model still never reviews the work of an Anthropic model.
- `./adlc init` and `./adlc upgrade` read the digest of the requirements file from the release's `SHA256SUMS`; `--version` pins one release, and `./adlc upgrade` without it pins the latest.

### Changed

- `./adlc upgrade` always rewrites the ADLC hooks and keeps the other settings of `.claude/settings.json`; `--update-hooks` is removed.
- A code critic lists every matching location of a defect in its reviewed diff in one finding, and the `resolve` author fixes every occurrence within the feature's changed files.
- The coordinator starts a worker only with the `./adlc orca` command that `plan` names, never with a dispatch of its own, also not to diagnose a problem.
- An empty `linear.project_id` means no Linear project.
- `{root}` in the `env` of a `checks.pytest` suite becomes the repository root.
- `./adlc validate` notes a test map without `test_trees`.

### Fixed

- `./adlc orca after-wake` accounts for the report of a worker that no saved assignment names, and for an earlier report of the same worker in one batch, and records an `unknown-report` observation.
  Before, the report stayed pending, `./adlc orca intake --inspected` refused it, and `launch` and `reset` waited for it, so the feature could not continue.
- `./adlc upgrade` replaces the earlier set of ADLC hooks instead of adding a second one.

### Known issues

- While a stage run is open, `./adlc sync` keeps the earlier release until the run closes, so a release that repairs a defect cannot reach the stage that the defect stopped.
  Reset that stage once with `./adlc orca reset <slug>`; the new worker restores the saved work with `git stash apply` on the ref that the reset names.

## 0.1.6 — 2026-12-07

### Changed

- When ADLC's own code refuses a step on its documented path, the coordinator holds the feature with `./adlc operator-hold <slug> --by coordinator` and reports the refused command, the refusal, and its evidence to the operator once.
  No agent repairs or works around ADLC inside a feature: it changes nothing in `.adlc/local/`, `.adlc/lock`, or the dependency versions, and starts no repair worker or worktree.
  After the operator pins a release with the repair, the coordinator merges the default branch, runs `./adlc sync`, releases the hold, and repeats the step.

### Known issues

- `./adlc upgrade --update-hooks` adds a second set of ADLC hooks to `.claude/settings.json` instead of replacing the existing set, so each ADLC hook runs twice.
  Do not pass `--update-hooks`; when a release changes the hooks, remove the earlier ADLC entries by hand after the upgrade.

## 0.1.5 — 2026-12-07

### Fixed

- Under pytest 9.2, `./adlc verify` selects the cases of a repository whose pytest configuration is in a subdirectory, for example `backend/pyproject.toml`.
  Before, no requested case was selected, the verification stayed `incomplete`, and `./adlc finish` refused.

### New

- The guide [ADLC configuration](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20configuration.md) states each key of `.adlc/config.yml` and `.adlc/test-map.yml`, with a first configuration.
- [ADLC setup](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md) states how to configure a repository, upgrade ADLC, move running features to a new release, and return to an earlier release.

## 0.1.4 — 2026-12-06

### New

- The model policy also chooses Antigravity automatically: Gemini 4 Carbon writes and reviews specifications and plans, and Gemini 4 Neon writes and reviews code.
- `plan-review` and `plan-security-review` have their own model cells (`plan_review` in the model policy); a harness without them reviews plans at its review cells.

### Fixed

- The automatic author rotation skips a build harness whose executable is missing.
- The coordinator ends its turn while the worker that `./adlc orca launch` started holds the driver lock.
  Before, the stop hook refused the turn with "inspect unavailable evidence".

## 0.1.3 — 2026-12-06

### Fixed

- `./adlc verify` runs the cases of a repository that uses pytest 9.
  Before, the case IDs carried the absolute checkout path.

## 0.1.2 — 2026-12-06

### Action needed

- Remove `--version` from each `adlc init` and `./adlc upgrade` command that you keep in scripts or documents.
- When you upgrade from 0.1.1, pass `--version 0.1.2` to `./adlc upgrade`, because 0.1.1 records the version that it is given.

### Fixed

- `.adlc/lock` records the version of the pinned release.
  Before, it recorded `0.1.0` for any release that `--version` did not name.

### Changed

- `adlc init` and `./adlc upgrade` take no `--version`: they read the version from the pinned release.
- `--self` requires `--subpath`.

## 0.1.1 — 2026-12-06

### New

- The public guides and icons are part of each release: [ADLC overview](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20overview.md), [ADLC setup](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md), [ADLC in Orca](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20Orca.md), the [ADLC guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20guide.md), and the [ADLC Linear guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20Linear%20guide.md).
- The skill owns the rules of the feature workspaces (`references/feature-workspaces.md`).

### Fixed

- The skill and the messages of ADLC name no file or `make` target that exists only in another repository.
  The static checks are the `checks.commands` of `.adlc/config.yml`.

## 0.1.0 — 2026-12-06

### New

- The first release outside its original repository.
  `adlc init` installs a pinned release whose requirements file is checked by its SHA-256 digest, and writes the `./adlc` wrapper, `.adlc/lock`, the skill stubs, the harness hooks, and starter `.adlc/config.yml` and `.adlc/test-map.yml`.
