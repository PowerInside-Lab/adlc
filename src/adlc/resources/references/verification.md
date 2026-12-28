# Verification checks

This reference owns what `./adlc verify` runs, how a stage selects and reads a run, and the delivery check of `./adlc merge`.

## Static and record checks

`./adlc verify <slug>` runs applicable static and lifecycle-record checks and records `scope: static`.
It starts no prediction, pytest collection, or test command and reports final tests pending.
Before its checks it refreshes the feature's own unchanged generated timeline from a valid record, and the `records` check's decision names the file it wrote.
The repository records check refreshes other eligible active timelines and reports each `regenerated <path>`; it preserves report edits.
The open run's stage selects the checks.
A document stage (`specification`, `spec-review`, `plan`, `plan-review`, `plan-security-review`, `accept`) changes no code, and so does a `resolve` pass that changed no path an application check reads; each runs only the `records` check and records every application check as skipped with the reason `document-only stage`.
An uncommitted path that an application check reads, or no open run, selects applicable static checks, so a change to code cannot escape lint and type checks; the `records` decision states which case applied.
Every other stage selects applicable static checks.
Intermediate stages retain this evidence and normal commit hooks; apart from the implementation's one bounded derived run, they repeat no test that will run on the completed merge candidate.
Configured static checks with declared `paths` and no `requires` conditions carry passing results under the shared declared-input reuse rule below unless `--rerun` is passed; built-in `records` validation always executes because feature records under `<features_dir>/<slug>/` can change while the product tree hash stays unchanged.
The printed block names the run that the invocation recorded (`run: <n>`) or reused (`reused: run <n>`), so a stage cites the number from the output and reads no local verification file for it.
The block's last line, `summary: run <n> — result: <result>`, states the same run and result and, for a feature-selected run, `required selection: complete|incomplete`, so `| tail -1` shows them.

```bash
./adlc verify my-feature
```

The command installs pinned requirements into the checkout's `.venv` when needed, then runs these applicable checks concurrently:

| Check | What it checks |
| --- | --- |
| Each `checks.commands` entry of `.adlc/config.yml` whose `paths` the change touches | The repository's static checks, for example lint, formatting, and type checks. |
| `./adlc validate` | Lifecycle records and generated timelines. |

## Debugging runs

`./adlc verify <slug> --debug [<selection> ...] [-k EXPR] [-m EXPR]` is the debugging command inside an open stage run.
It runs through the same recorder and records `scope: debug` with the stage, the attributed phase, and `stage_run`, the `seq` of the open run's row; a run narrowed by `-k` or `-m` also records `keyword` or `marker`.
The attributed phase is the open phase; inside an implement run with no open phase, it is the phase that this run closed last, because an implement phase runs its derived run after `phase end`.
A phase that an earlier run closed is attributed to nothing, because instants resolve to whole seconds and cannot separate two runs, and `stage_run` ties the entry to its run.

Feature verification first looks for reusable outcomes, including when a frontend check also needs to run.
For work that still needs execution, ADLC checks command prerequisites and each selected suite's configured `readiness_command` before joining the shared queue.
It checks suite readiness again after admission because the stack may stop during the wait.
This applies to named and derived debug runs, code-critic feature runs, full verification, and merge delivery checks.
An unavailable prerequisite records incomplete verification with no case outcomes for that suite and prints the configured `readiness_hint`.
Verification starts no service; repeat it after the prerequisite answers.
Static verification and selections with no tests for that suite skip its readiness check.

```bash
./adlc verify my-feature --debug tests/test_verify.py::test_one_case
./adlc verify my-feature --debug tests/test_verify.py
./adlc verify my-feature --debug tests.unit.test_health tests/unit/domain
./adlc verify my-feature --debug
```

A selection is a node ID (a test function, a test class, or one parameter case), a repository-relative test module path, a dotted module name, or a directory below a tier root.
A node ID runs exactly the named case; a module path and a dotted name run every case of their module; a directory runs every test module below it.
A configured tier root (the repository root, any tree in `.adlc/test-map.yml` `test_trees`, `integration_tree`), and a directory that holds one, is refused before any process starts and names `./adlc verify <slug> --full`, because a debug run is bounded and the operator requests a whole tier.
A path outside the ordinary tiers, a module of the acceptance tier, and a bare module name are refused with the accepted forms.
A selection of node IDs only runs serially and takes no heavy-run lock, so one reproducer never waits behind a whole suite.
A named selection that holds a module path, a dotted name, or a directory runs with the pytest workers, executes every suite after a failed one, and takes the heavy-run lock as the paragraph below states.
`lock` in `.adlc/config.yml` states whether a pytest suite or a `scope: final` command check needs the heavy-run lock: `machine`, the default, or `none`; a suite without settings keeps the lock.
`enabled: false` on a `checks.commands` entry skips that configured check in feature and delivery verification on non-default batch branches while keeping its path declarations intact for repository audits; `./adlc regression run` still executes configured `scope: final` checks.
`selection` on a `checks.pytest` suite (`reach`, the default; `changed-tests`; or `none`) controls automatic feature and delivery selection on non-default batch branches: `changed-tests` runs changed or added test modules of that suite plus configured delivery additions (`schema_trees.migration_check` on migration edits) and named source audits without falling back to the full tier or adding smoke/reader modules, and `none` skips the suite outside explicit named runs, `--full`, and `./adlc regression run`.
Both `./adlc merge` and `./adlc regression run` refuse `enabled: false` and any `selection` other than `reach` when targeting or certifying the repository's default branch (`origin/HEAD`) or `protected_branches`.
A debugging run or a final run that starts only suites and final checks that state `lock: none` starts beside a lock holder with the same process ownership and records no `waited_seconds`, because such a part shares no machine resource with another run.
One started part that needs the lock keeps the whole run in the queue, and a run that starts no suite and no final check keeps the admission it had before.
A large module therefore runs faster as its path than as a list of its node IDs.
A named run retains equivalent completed outcomes from earlier debug or final runs, as a derived run does, unless `--rerun` forces the execution of every selected case (below).
A list of node IDs that together name every case of a module runs those cases, as the module's path does, because the two forms of one selection select the same cases.
With no selection, it derives the selection from the feature's change since the merge base with the feature's selected origin branch, committed and uncommitted, with the tree difference and the bounded reader rules that case retention uses.
The derived run selects the ADLC test modules that the change holds (the ADLC rule of the delivery check, below), records that merge base as its `selection_base`, and so tests the phases before it that ran none.
An unfiltered derived run without `--feature` in `implement`, `code-review`, or `resolve` runs the delivery check's required selection without qualified content readers: changed tests, applicable smoke cases, and source audits.
It runs no other reader of the change, and no time limit stops it.
Its report records `required_selection_complete`.
These intermediate checks grant no merge authority; final delivery still selects against the actual merge candidate and retains individual passing cases only when dependency and execution checks hold.
Failures, invalid recorder evidence, and unconfirmed cleanup remain unsuccessful.
Named or filtered debugging, base checks, full regression, and other stages retain their existing behavior.
Named debugging and derived runs outside those three stages keep their existing selection behavior.
A derived run retains equivalent completed outcomes from earlier debug or final runs.
When retained evidence might cover every case, verification can collect without executing cases before taking the heavy-run lock.
With unchanged inputs, complete retained results and no pending command checks, it skips the queue.
Otherwise verification checks for changed inputs again after admission.
An ordinary derived `--debug` selection with uncovered paths runs the concrete mapped modules and warns about the gaps.
It records a partial run with `required_selection_complete: false`, which cannot satisfy a whole tier or delivery.
With no mapped work it exits successfully and warns without recording a run.
Use `./adlc verify <slug> --debug <node-id>` to check another case.
These rules leave `--debug --feature` and delivery reader requirements unchanged.
`-k EXPR` and `-m EXPR` narrow the named or derived cases and name no case; the marker expression joins the slow-tier exclusion.
A named case that pytest does not collect, and a narrow that leaves no case, end the run as `incomplete`.
One argument that holds several node IDs is refused before any process starts.
An unmatched selection can leave the run `incomplete` without executing a case.
Pass each node ID as its own argument, because zsh does not split an unquoted `$VARIABLE`.
The command runs no static check and makes no prediction request: the stage's own `./adlc verify` owns static checks, and the reader rules already give the bound.
It needs an open stage run, because the entry records that run's stage and phase and the test wait belongs to a run; it opens and closes the `system-wait` row with `reason: tests`, and a derived run opens that row when it holds the lock.
The entry states `result: passed|failed|incomplete`, and exit 0 means `passed`.
A debug entry cannot supply the final delivery decision.
Its completed cases can join a current final check only when their original execution proof is equivalent to current collection and the original-to-candidate changes leave them valid.

```bash
./adlc verify my-feature --debug --rerun tests/integration/test_pages.py::test_one tests/integration/test_auth.py::test_two
CASE_WORKERS=0 ./adlc verify my-feature --debug --rerun tests/integration/test_auth.py tests/integration/test_pages.py::test_one
./adlc verify my-feature --debug --rerun --env PYTHON_DOTENV_DISABLED=1 tests/integration/test_auth.py
```

`./adlc verify <slug> --debug --rerun [--env NAME=VALUE ...] <selection> ...` is a forced named run: it executes every selected case again and copies no earlier outcome, also on a tree where the cases already passed.
Use it when a recorded run must show that named tests executed: an ordered sequence, a repeated run, or a run with a changed variable.
Without `--rerun`, a named run copies equivalent earlier outcomes as stated above, and its output names the number of copied cases and `--rerun`.
A derived `--debug` run also accepts `--rerun` (without `--env`) to force fresh execution without copying earlier outcomes; `--debug --feature --rerun` keeps its own meaning below.
Write the selections together, directly after `--debug` or after the last option, because `argparse` refuses some selections that an option separates from the others.

- **Ordered sequence.**
  Name the node IDs in the wanted order: a selection of node IDs runs in one serial process for each suite, in the written order, also when the list names every case of a module.
  A selection with a module path runs with the pytest workers; put `CASE_WORKERS=0` before the command to run it in one serial process, in the written order (the cases of each named module in file order, module by module).
  Cases of different suites run in one process for each suite.
- **Repeated run.**
  Run the same command with `--rerun` again; each run executes every selected case.
- **Changed variable.**
  Add `--env NAME=VALUE`, which can repeat and needs `--rerun` and a named selection.
  The command sets the variable for the test processes only, and a later assignment of one name replaces the earlier one.
  `--env` without `--rerun` is refused before any test starts, because a copied pass did not run with the variable.

The entry of a forced run records `rerun: true` and, with `--env`, `environment: {NAME: VALUE}`.
The execution request's `ids` (`suites.<suite>.requests.<pN>` with `collect: false`) state the execution order, `suites.<suite>.started` the start of each case, and the profile's `mode` and `workers` (`execution_profiles.<pN>`) the process.
The printed block states `fresh execution:`, the variables, and for each serial invocation its cases in the order they started.

The local verification record stores the name and the value of each `--env` assignment, so a credential never goes in `--env`.
The command refuses an assignment with a known credential shape (a Linear token) before any test starts.
When a test needs a credential, set it in the shell environment or the existing env file before `./adlc`: pytest inherits it, and the local verification record never stores the process environment.
The stage record then states only that the credential came from the local environment, never its value.

An outcome that ran under `--env` supplies no retention evidence to a run without the variable and settles no delivery obligation, because no run without the variable executed the case.
A forced run without `--env` is ordinary evidence for later debug and final runs.
A forced run is debug evidence: it satisfies no implement finish check and no delivery check.

Each implement phase retains its completion commit and cites its static verification run;
the last pending phase also cites its derived run.
The last pending phase of the plan runs `./adlc verify <slug> --debug` after its static verification and before `finish`, and `finish --verdict done` of an implement run checks it.
That phase is the last phase of the frozen inventory that has no `done` implement entry; a record without an inventory owes the run at every phase.
Another phase accepts without a run and prints the phase at which the run is owed, because the derived run covers the change since the merge base and so tests every earlier phase that ran none.
The check derives the selection of the change since the merge base with the feature's selected origin branch with the derived run's own derivation, without a test run.
It reads the latest debug entry of this run (`stage_run`) and of the phase that this run closed last, with the change-derived selector and no `keyword` or `marker`.
That entry must have tested the current tree from the current `HEAD` and baseline, cover the modules that the derivation selects now, and end `passed` or `failed`.
An entry with required-selection evidence must complete its required selection and hold a completed outcome for every selected case; older entries without required-selection evidence still need a completed outcome for every collected case.
Each failed or erroring case must match a valid base proof.
A named or narrowed run, an `incomplete` run, and a run of another phase, implement run, or tree satisfy nothing, so a later passing named run cannot hide a failed or unfinished case.
When the selection is empty, unresolved, partial or requires a whole tier, `finish` explains which checks remain with delivery.
An unknown tree is refused with the checkout repair, because no recorded run ever matches it, so no later stage owns that selection.
The refusal names the next commands in order: the repair of each failure that is the phase's own, one `--base` run of the unproved cases, the derived run, and the completion again.
Another verdict records its entry without the check, so the Lead can still report a blocked phase.
One derived run checks the combined change before the next stage.

```bash
./adlc verify my-feature --debug --base .agents/skills/adlc/tests/test_adlc_verify.py::test_one_case
```

## Base proof of a failure

`./adlc verify <slug> --debug --base <node-id> ...` proves that a failure existed before the feature, once, in a record that later stages cite.
It runs the named cases at the merge base of `HEAD` with the default branch, the base of the `--feature` selection, in a detached `git worktree` copy in a temporary directory with the feature checkout's `.venv`.
The copy holds no untracked secret `.env` file, and the run removes it, also after a failed or interrupted run.
The cases run serially without the heavy-run lock, as a selection of node IDs does.
It records one `scope: base` entry with the commit, the stage, the attributed phase, `stage_run`, and each case's test phases and failure reports.
It retains nothing, and no debug retention and no reader of final evidence reads it, because a failure at the base is evidence about the base only.
It exits 0 when every named case completed, also a failed one, and 1 only when the run is `incomplete`.
It needs an open stage run and at least one named case, and it refuses a module that does not exist at the base, because no failure in it can be pre-existing.
A repository-relative ordinary-tier `.py` file can supply those cases when the latest debug record has readable failed or erroring nodes for that file and known equal before/after hashes of the current implementation tree.
The command expands only those nodes, validates each as a named case before checkout or execution, and deduplicates them with explicit node IDs.
Missing, malformed, unknown-tree, stale, or failure-free latest debug evidence supplies no module selection; name the failed node IDs explicitly or record a current debug run.
Dotted names, directories, and tier roots remain refused: only the file-path form uses this shortcut, because a base run proves individual failures rather than whole-module coverage.
Name the actual failing cases in one invocation by their node IDs, or name one ordinary-tier `.py` file to expand its current failed nodes.
`--base` combines with none of `--feature`, `-k`, `-m`, `--full`, `--rerun`, and `--env`.

Every debug run, named, derived, or `--feature`, labels each failed or erroring case with its base proof: the latest base entry that completed that node.
A proof remains valid when the relevant inputs from its tested commit to the current merge base are unchanged.
The existing tree diff, bounded readers, isolated-test edits, and source-audit rules assess that span from its historical files, because feature edits cannot establish what the base read.
Relevant source, fixture, runner, dependency, configuration, or selection-owner changes invalidate the proof; unavailable trees, history, or reader bounds cannot establish reuse.
An unrelated main edit alone does not invalidate proof, and the newest completed base result takes precedence over an older matching failure.
The recorded proof commit stays unchanged; the failure comparison and line map still judge the feature span.
A current failure matches its proof only when the same test phases (setup, call, or teardown) failed, and each failed phase has the same first line of the failure message and the same recorded locations.
A first line that only names the exception, as a bare `AssertionError:` before `assert 2 == 0`, is compared with the line after it.
Each base location line is first moved to its line in the tested tree through the diff from the base commit, so an edit above an unchanged failure does not separate it from its proof.
An added teardown error, an assertion at another line of the same file, and a failure at a line that the change edited do not match, because each is a failure of the change.
Later message lines can hold a checkout path or a temporary-directory counter, so they are not compared.

| Label | Meaning | Next |
| --- | --- | --- |
| `matches` | Pre-existing: it failed the same way at the base | Cite the base run by number; run no base again |
| `differs` | The change's own failure: it fails differently from the proof; both failure lines are printed | Repair it, then run the derived run again |
| `passed-at-base` | The change's own failure: it passed at the base | Repair it, then run the derived run again |
| `no-proof` | No base run completed the case, or it recorded an outcome that proves no failure (skipped, expected failure) | Run `--base` once |
| `stale` | Relevant inputs changed, or the trees, history, or reader bound are unavailable; output names the condition | Repair the missing input or run `--base` once for the failing set |
| `indeterminate` (side `base`) | The base run recorded no failure report for the case | Run `--base` again |
| `indeterminate` (side `current`) | This run recorded no failure report for the case | Run the debug run again |

A failure with an empty message records no failure report in any run, so when the next run records it without a report again, the case cannot be proved pre-existing, and the phase repairs it.
Cite a valid matching proof by its run number; run the base again only when no valid proof exists.

## The feature run of a code review

`./adlc verify <slug> --debug --feature [<test module> ...]` runs in `code-review` and `code-security-review`, or in `resolve` for a covered missing-test-evidence finding.
`./adlc critic launch` runs this selection once before it starts a code critic;
other reviews assess and report final evidence pending.
The resolve run must name that review in its persisted `reviews` target.
The ordinary finding's heading includes `Missing test evidence` and its body states `Verification run: <number>`, with or without a trailing period, for a feature-debug run of that review within its interval.
At the last code review before acceptance (when no required phases remain pending or due for that critic outside the open review) and in a covered `resolve` rerun of that review, `--debug --feature` computes whole-feature qualified content readers (`affected.qualified_readers`) and includes them automatically in `reach`-selected suites without adding deferred browser checks or repeating already-covered static or final command checks; intermediate phase code reviews omit qualified content readers.
Each feature-selected entry records `required_selection_complete` and prints it as `required selection: complete|incomplete`; it is true only when every required case has a recorded outcome.
Both code reviews use the latest attempt after any printed retry.
A focused browser pass can complete review.
The label `full suite due at delivery` describes the merge obligation and gives no reason for a finding.
Check the focused results themselves.
Open one `Missing test evidence` finding for any required focused case that failed or lacks a completed result, even if the command exited zero.
Otherwise a passed run needs no missing evidence finding.
For a failed or incomplete run, open one `Missing test evidence` finding if any required result is missing, suite execution was interrupted or a selected project check failed or did not finish.
An interrupted suite can leave project checks unstarted even when every pytest case has a result.
With none of these gaps, an `incomplete` result alone needs no finding.
For a `failed` result without these gaps, check each failed or erroring case against valid base proof.
If there is at least one failure and every failure matches, record each failure with its base run number outside the findings.
The run stays failed, but it alone neither blocks review approval nor requires a resolve rerun.
Otherwise open one `Missing test evidence` finding for the unexplained failure.
Delivery still stops on failure.
A critic uses only the supplied evidence and repeats no run.
A repeat in `code-review` or `code-security-review` on the same tree, merge base, reader modules, active qualified content readers, and `--keyword` and `--marker` filters as the latest earlier feature run of that request starts no test case when that run `passed` with its required selection complete and the ordinary case retention still holds for its cases: the output ends `summary: reused: run <n> — …`, and the record gains an entry with `reused_from: <n>` and no new case outcome.
The retention check reads a later failed or unfinished outcome of those cases and compares the original execution settings with a configuration probe that starts no case.
A changed path, a different list of reader modules or active qualified content readers or filters, a later failure of one of the cases, changed execution settings, a failed or `incomplete` earlier run, `--rerun`, and any run in `resolve` start a new run.
A covered resolve reruns any cited feature run, and `resolve-pass` closes the finding when the rerun's `result` is `passed` or `failed`, its field is true, it covers any current qualified content readers owed by that review, and every failure matches valid base proof.
This citation binds the repair to its missing evidence; an unrelated finding or run grants no permission.
The rerun requires the original `feature_reader_modules` from that verification entry, including an empty list, so removing an additional reader cannot turn the required check into a smaller passing check.
It selects the feature's own change, from the merge base with the feature's selected origin branch to the current tree, so merged selected-branch work selects nothing.
It gives that change the delivery check's required selection — changed tests, applicable smoke cases, source audits, and (at the last code review before acceptance and its covered resolve reruns) whole-feature qualified content readers — also for a suite with a path that no rule can read.
Configured safe paths with established absence of Python readers add no unrelated Python smoke or global source-audit cases, as stated below.
Each named whole test module joins its suite: a reader of a changed value that the critic's search found and no import map reaches.
It retains a completed outcome of an earlier feature run unless a path that the feature changed reaches the case; each path that reaches the ADLC suite reaches every ADLC case.
A feature path is a path the feature changed from the earlier run's merge base to the tree that run tested, or from the current merge base to the current tree.
A merge of the default branch changes other paths, which the run does not count; the other retention rules apply to the feature paths.
An earlier debug run that states a known `selection_base` gives that base: a derived run and a feature run record the merge base, and a named run records its `HEAD`.
An earlier run with no known base keeps the retention of any other debug run.
Retention needs the readers of each changed path in the earlier tested tree.
The reachability map bounds that tree only when no Python source, runner input, or dependency declaration changed since the map was recorded.
Without that map, static analysis reads a change that holds only test modules, proved-safe paths, and paths that only their declared readers observe, in any combination.
A suite keeps its unaffected passes only when that analysis names the readers of every changed path.
A path with unknown readers, such as product Python source or a test module that the root `conftest.py` imports, makes every case of the suites it can reach run again.
The delivery decision still requires a current final report.
Delivery can retain equivalent debug cases, but it compares all relevant original-to-candidate changes, including selected-target changes; feature-only invalidation cannot justify final retention.
It records `scope: debug` and takes the heavy-run lock as the derived run does, except when every part it starts states `lock: none` (above), or when the configured safe-path exemption applies and preparation finds no required pytest work or applicable final command check.

## pytest starts in an agent session

In an agent session of an open stage, every other pytest start of an ordinary tier runs as the equivalent `./adlc verify <slug> --debug ...` call, before collection, because that call records the run.
One argument contract applies:

| pytest argument | What the start does |
| --- | --- |
| A node ID, a test module path, a dotted module name, or a directory | Resolves it from pytest's invocation directory to a repository-relative selection of `--debug`; with no selection, the invocation directory is the selection |
| `-k EXPR`, `-m EXPR` (separate or attached) | Passes `--keyword` or `--marker` with the same expression |
| `-q`, `-v`, `-vv`, `-s`, `--capture=<mode>`, `--tb=<style>`, `-r<chars>`, `--no-header` | Drops it and prints one line that names it, because the recorder owns its output |
| `-x`, `--exitfirst`, `--maxfail=<n>` | Drops it and prints that the recorded run executes every selected case, because a recorded run records complete outcomes and running more cases hides no failure |
| Any other option, such as `--lf`, `-p`, `--rootdir`, or `-n` | Refuses the start before collection: exit 4, with each unsupported option named and the equivalent `./adlc verify` command for the rest of the start |

The call runs as an argument list without a shell, in the repository root, and the pytest process exits with its exit status; `verify` refuses a whole tier and a selection outside the ordinary tiers, as a direct call does, and its entry is the entry of the direct call with the same selection.
pytest loads a `-p` plugin at startup, before the check, but the recorded process never receives that option.
One standalone plugin, `adlc_pytest_plugin.py` (bundled in the installed ADLC package and materialized into `.adlc/local/share/adlc/pytest_plugin/`), holds the case recorder, reachability recorder, and direct-start check; `.venv`'s `_adlc_pytest_plugin.pth` and `.claude/settings.local.json` attach it without coupling product `conftest.py` files to ADLC.
The recorder marks its pytest processes with `ADLC_RECORDED_RUN`, which the processes that their tests start inherit, so none of them delegates again.
Opt-in suites configured in `.adlc/config.yml` `pytest_direct_opt_ins` (markers or environment variables) start pytest unchanged, because no selected run of a feature holds those tiers.
A hand-started direct pytest wrapper recipe (such as a `make test` target) is refused inside such a session when its options are outside the supported debug flags.
Such a start has a Claude Code, Codex, or Antigravity session binding, a branch that names a live workspace, an open run, and this repository's pytest configuration.
Outside it: an operator's shell, CI, a harness with no verified variable, no open run, and a start without the variable or the configuration.

Paid evaluation suites configured in `pytest_direct_opt_ins` start in the Lead's own session only after the operator's actual answer approves the run scope and ceilings.
The run starts in one of two places:

- The feature checkout, for the run of the feature's own code.
- For a baseline, a detached copy of the base commit outside the repository (`git worktree add --detach <path> <base commit>`, linking any needed local `.env` without duplicating secrets, and running the checkout's `.venv/bin/pytest`).
  The guard does not apply to the detached copy, because a detached head names no branch.
  Remove the copy with `git worktree remove` after the run.

The Lead records the command, the exit status, and the report path in the feature's operator note, and shows the pass counts, the cost, and the report path to the operator.

## The delivery check

After close finishes and commits, `./adlc merge <slug>` owns the delivery check: the automatic final check of the merge candidate, which runs after the operator's merge answer `go`, or at once in `no-stops`.
It measures the complete feature change set against the actual target before subtracting retained case results.
ADLC, unit, and integration scopes remain separate; the selector gives each a bounded selection, a known whole-tier requirement, or an unresolved input and a reason.
An empty bound states its unaffected reason.
Decide `test_group` (`adlc`, `application`, `mixed`) independently of `selection_mode` (`reach`, `full`) and check scope.
Preserve safe trees, declared readers, importers, reach maps, and paid/slow exclusions.
A source file that the reachability map knows selects the test modules recorded as executing it and the test modules that import it, directly or through a package `__init__.py` that re-exports it.
A changed test module selects its importers the same way.
The recording leaves out import time, so a test that uses only a constant or a dataclass of the file has no recorded link.
It also selects the modules that request a `conftest.py` fixture that imports it, through the functions of that `conftest.py` and other fixtures.
A request is a parameter without a default of a test or a fixture, or a name in `usefixtures` or `getfixturevalue`.
A value that `parametrize` gives the test replaces the fixture for that test and for its other fixtures.
It finds the fixture as pytest does: in the module itself, then in the nearest `conftest.py` outwards.
A fixture that a test module defines counts for the test modules that import it.
An automatic fixture, a hook, or a module-level import of a `conftest.py` adds no module for such a source file, because every test of the directory would lose its pass; the recording covers what those tests execute.
A test helper has no recording: a fixture that imports it selects the modules that use the fixture, and code that every test runs selects the whole directory.
Prediction can select bounded modules; unavailable prediction leaves bounded reader rules in force.
The selection gives each suite its status and reason only: the delivery check runs its required work and no other module of the selection.
It collects that work once and executes it in one parallel request per suite: changed test modules, applicable smoke modules, migration additions, named source audits, supplied feature-review readers, qualified content readers within the existing per-path selection bound, and selected prior failures.
A reader qualifies through definitions that a test body loads or calls, including named helpers and direct content reads.
A module that requests a fixture importing the changed file also qualifies.
Loading a module-level factory result stops at that result; shared initialization alone establishes no content consumption.
Prediction cannot remove a qualified reader from final required work.
If required collection or execution is unfinished, use the printed repair or repeat procedure.
Delivery waits for those results.
When the change set includes source or another non-inert path outside test modules, every collected case of each changed test module is required in implementation-derived, critic, and delivery checks, because an unchanged case can expose a regression in the changed source.
Only an isolated test-only change can refine the required cases to the edited tests and their collected parameter cases; shared test-input changes keep the whole module required.
The shared-input token comparison ignores blank lines and preserves comments, encoding declarations, string contents, and statement boundaries.
An unfinished required case or collection keeps the check incomplete.
A case that failed or errored in a delivery check, after its one retry, is required work of every later delivery check of the feature until a later run passes it or the current collection no longer lists it, whatever the selection holds and whatever tree the check tests; the derived debug run and the critic's feature run keep their selection.
A case that failed only in a debug run is not owed.
A selection change alone cannot clear a known delivery failure.
For the same reason, a passed delivery check is no evidence for a merge candidate once a later delivery check failed a case that the passed check did not run.
Named audits in `.adlc/test-map.yml` run for ADLC and application changes without making their whole modules required.
ADLC's own tests use the unit suite, and its package scans derive from `src/adlc/`.
Without a recorded reach map, delivery requires every discovered eligible unit module.
With a reach map, the derived debug run runs the required changed modules, applicable smoke cases, and named audits; the critic's `--debug --feature` run (at the last code review before acceptance) and the delivery check also run applicable qualified content readers.
Configured safe paths with established absence of Python readers add no unrelated Python smoke or global source-audit cases; selected readers and required prior failures remain required.
The batch run executes the whole configured unit and integration tiers.
Each later change that reaches the ADLC suite ends a retained ADLC outcome, so the changed test modules run again after it.
No time limit stops a delivery check, a derived run, or a critic's feature run; only the inactivity stop below ends a command that makes no progress.
A time limit would interrupt required work and force another start.
The other readers of a change reach a changed file only through imports, for example the sign-in tests for an analytics change.
The batch run owns those tests.
Configured final command checks (from `.adlc/config.yml` `checks.commands` with `scope: final`) run after the required pytest cases when their path filters match or `--full` is requested.
Configured static command checks (`scope: static`) are selected during `./adlc verify <slug>`, skipping checks whose `paths` do not match the change set unless `--full` or an unresolved baseline applies, and carrying passing declared-input results (when no `requires` conditions are configured) unless `--rerun` is passed; built-in `records` validation always executes.
Checks with `requires` defer when `primary_checkout`, `urls`, or `env` conditions are missing.
A failed prerequisite remains a failure, and prerequisites receive the applicable `VIRTUAL_ENV` without a separate prerequisite environment map.
Checks with `redact_output: true` omit raw command output tails from the verification record.
Configured checks with `selection: true` (requiring `results_json`) opt into ADLC project test selection across author runs (`./adlc verify <slug>` and `./adlc verify <slug> --debug`), review runs (`./adlc verify <slug> --debug --feature` and critic launch), delivery checks (`./adlc merge <slug>`), explicit `--full` runs, and batch regression runs, while checks without `selection: true` remain unchanged.
Before launching an opted-in check, ADLC deletes `results_json`, writes a per-invocation request JSON file outside the checkout, and passes its path in `ADLC_CHECK_INPUT` merged into the process environment with `version: 1`, `request_id`, `check`, `mode` (`changed`, `unavailable`, or `full`), `baseline`, `tree`, and `changed_paths` (the selecting decision's sorted deduplicated repository-relative paths covering additions, deletions, both endpoints of renames, and filenames with spaces in `changed` mode — excluding `<features_dir>/<slug>/` and `<features_dir>/archive/<slug>/` for a named feature `slug` while keeping all other repository paths unfiltered — or `null` in `unavailable` and `full` modes).
For an opted-in final command, `purpose: before-delivery` identifies author, repair and review requests, including an explicit `--full`.
In changed mode the project can combine affected screens and new or changed specs with a small fixed smoke set for shared or unknown paths.
After a delivery failure, include the cases in `failed_tests` or their containing specs alongside those selections.
These redacted identifiers come from recorded failures of that command since its last clean full execution.
At merge, ADLC first applies the usual command filters to the candidate.
Each applicable opted-in final command then receives `purpose: delivery`, `mode: full` and null paths unless equivalent full evidence already covers it or a prerequisite defers it.
Static checks and batch regression omit the purpose.
In a repeated derived or `--feature` debug run of a `scope: final` check, `baseline` is the tree of the check's last full pass and `changed_paths` holds every path that differs from it, because that pass already tested the earlier edits.
A focused pass does not move this starting tree.
The whole-feature request stays when no compatible full pass or its tree exists, a changed path matches `invalidate_on`, no changed path matches the check's `paths`, a later run of the check failed or was incomplete, or `--rerun` is passed.
Delivery, `--full` and batch requests require full coverage.
ADLC validates raw `results_json` values before redaction: allowlisted keys only (`version: 1`, matching `request_id`, `scope` in `focused` or `full`, `reason` in the closed set `changed-tests`, `changed-sources`, `shared-input`, `unknown-input`, `full-requested`, or `context-unavailable`, non-empty unique `selected`, and `cases` entries with status `passed`, `failed`, `skipped`, or `incomplete` whose raw IDs appear in `selected` and use valid single-line repository-relative POSIX paths inside the checkout without `:` in the first segment, `..` traversal, or control characters).
ADLC refuses and fails the check even on exit `0` when `results_json` is missing, malformed (keeping completed counts only), stale (mismatched `request_id`), empty (`selected: []`), narrowed (`focused` on a `full` or `unavailable` request), or incomplete (any selected test without a completed `passed`, `failed`, or `skipped` outcome), while preserving valid redacted outcomes on narrowed and incomplete runs and never claiming full coverage from a focused pass.
After raw validation succeeds, ADLC redacts every identifier before storing it (applying secret-shape redaction to the validated path part and secret-shape plus checkout-root and workstation home-directory/user-profile redaction — including `/var` home mounts, WSL mounts, and spaced profile names — to the case-name suffix after `::`), populates opted-in `failed_tests` solely from validated redacted failed `cases` (never stdout or stderr `FAILED`/`ERROR` lines), emits fixed ADLC refusal sentences in `selection.problem`, and keeps raw command output omitted when `redact_output: true`.
Verification records store check-specific `selection` evidence (`mode`, optional `purpose`, optional `repair_run` naming the latest delivery supplying failures, optional `changed_paths_sha256`, optional `full_run` naming the full pass that a narrower request started from, `scope`, `reason`, `status`, `selected`, `cases`, and optional `problem`) alongside the run's existing revision fields, and both `./adlc verify` output and the bound verification evidence in critic briefs expose focused (`not full coverage`), full, and refused outcomes with counts and redacted identifiers to operators and reviewers.
A suite with an unresolved path or runner input is `deferred`: it keeps its paths and runs its required work.
Reader count never causes deferral.
A path that no rule can read blocks only the suites that can read it.
Migrations (by the tables they name), conftests, helper modules, and build files select readers or go to the prediction; a conftest or a pytest configuration file that every test of a suite loads has no reader list, so only the prediction narrows it.
Only a dependency or runner input listed in `.adlc/test-map.yml` `always_full` requires the whole tier, because no module list reflects it.
Any migration under `schema_trees.migrations` also runs the configured `schema_trees.migration_check` module when set.
The full regression runs after delivery, in the batch run of `./adlc regression` at one commit of the default branch.
Only an unresolved feature baseline or target starts no pytest process; repair that input and prepare again.
A passed delivery check prints `short checks passed; full regression pending` with each deferred suite and its reason.
The report after the merge names these missing results; a report link or a future full run does not establish that the tests of a deferred suite passed.
The operator can still run a whole-suite check of the feature through the same recorder; no stage invokes it, and no delivery requires it:

```bash
./adlc verify my-feature --full
```

`--rerun` bypasses static check carry on `./adlc verify <slug>` and final whole-run reuse on `--full` without enabling tests on ordinary `verify`; with `--debug` and a named selection, it executes every selected case (the forced named run above).
Existing whole-suite Make commands remain available but their printed output alone cannot certify a candidate.
Paid acceptance and slow tests remain excluded.
If a static check fails, collection and tests are skipped with the failed check named.

The final check collects and executes the required work of each suite with actual repository-relative parameter node IDs.
Its argument arrays and temporary JSON request preserve spaces and punctuation without shell splitting.
The pytest controller flushes case-start events before setup, phase reports, collection, and session events; workers do not write a shared result file.
Completed outcomes remain distinct: passed, failed, error, skipped, expected failure, and unexpected pass under pytest's policy.
Unexpected identifiers, malformed events, collection failures, and unrelated interruptions remain unsuccessful.
When pytest collects a different set for execution, the suite's `execution_diagnostic` gives the requested, missing and unexpected counts and a bounded, redacted sample of the missing identifiers.
The comparison uses the request after reuse, so it excludes cases with retained results.
The verification report, Lead's critic launch result and critic brief distinguish this mismatch from a stop after matching collection.
An interrupted case stays in `started` and `unfinished` with the command stop cause and exit.
Preserve every completed result and observed phase failure.
An unfinished required case, required collection, unresolved case failure, invalid evidence, or cleanup failure prevents success.
The incomplete report separates pending collected cases from uncollected required modules whose case counts are unknown.
For an incomplete feature run of a code review, the Lead repeats `./adlc verify <slug> --debug --feature` with the readers of that run.
Evidence from an earlier resolve run does not meet the current-run requirement.
For a covered missing-evidence resolve, supply exactly the deduplicated union of `feature_reader_modules` from every covered finding's cited review run, including an empty union when all lists are empty.
After an interruption, a repeat of the same command retains valid completed cases and runs the unfinished required work; no repeat starts automatically.
`delivery_next_action` prints that repeat only when an interruption alone left required work unfinished on one known unchanged tree; a failure, invalid recorder evidence, an execution error, or an unresolved selection prints its cause instead.
The Lead invokes a printed repeat within the same open review, resolve, or close run, including `no-stops`.
For delivery the repeat is a new outer `./adlc merge <slug>` invocation, with its own existing three-candidate limit, and needs no `delivery-repair` observation or resolve stage.
When the printed action names a cause that requires a finding under [the feature run rule](#the-feature-run-of-a-code-review), a code review returns `do not ship` with one `Missing test evidence` finding that cites the latest attempt, a covered resolve closes the evidence finding only when the shared closure assessment confirms sufficient current evidence, otherwise retains it, cites the latest attempt, and records one `partial` pass with the stop reason; delivery follows its existing repair procedure and preserves incomplete evidence.
The bounded human-readable failure tail does not cap complete case evidence.

Collection and execution each stop after 600 seconds without a newly accepted controller event, starting at command launch.
The monitor checks progress, output, process exit, and cleanup at most one second apart.
Repeated collections, duplicate phases, incomplete JSONL lines, malformed events, and terminal output do not renew that interval.
A valid event can keep a command running longer than 600 seconds in total.
Static commands have no test-event deadline.
A stopped command records its suite, operation, elapsed inactivity, and last accepted event; a case phase is context, not proof of which parallel case is blocked.
It starts no later collection or execution command in that attempt, even when ordinary suite failures would continue.
Completed valid cases remain recorded, and unfinished known cases remain pending.
The holder publishes its current command progress through its open lock record; nested children under a verified outer holder publish progress to an ownership-scoped progress file (`heavy-run-progress-<ownership_id>.json`), inherit outer signal cleanup, and propagate the outer queue wait and admission metadata into recorded verification entries without creating a second ownership interval.
Actual acquisitions and releases also append paired `ownership_id` events to `heavy-run-history.jsonl` beside that lock record.
This includes regression and commands without a feature; nested children create no ownership interval.
Each history line has `event` (`acquired` or `released`), a unique `ownership_id`, `command`, `slug` (empty without a feature), `cwd`, `pid`, `host`, and `acquired` (UTC).
To attribute a recorded test wait, pair events by `ownership_id`, keep only holder intervals on the same host, and intersect `[admission.acquired - waited_seconds, admission.acquired]` with each complete interval; report the remaining seconds as unexplained.
An unmatched acquisition, a malformed line, or a `holder history incomplete` diagnostic means the history is incomplete; an uncatchable termination, such as `SIGKILL` or power loss, writes no release.

A termination signal or inactivity stop requests graceful exit of owned process groups.
After 60 seconds the owner forces surviving test groups to stop, reaps direct children, and confirms descendant exit before releasing the lock.
A command that starts a child lock holder forwards cancellation and waits for that holder's own cleanup; it does not force that holder to release its lock while its tests survive.
An unconfirmed process-group exit retains ownership and reports the condition instead of starting overlapping tests.
Named recorded debugging uses the same process ownership without acquiring the heavy-run lock.
On SIGINT, SIGTERM, or SIGHUP, debug verification saves one `incomplete` entry after owned processes exit and before the runner ends with its original signal.
Completed outcomes come from the event prefix flushed before the first handled signal;
cleanup reports can preserve observed failures but cannot complete a case that was active at that boundary.
A stop during collection or queueing records the known selection without inventing completed cases or counts for uncollected work.
The invocation closes only the `tests` and `queue` waits it created, after owned-child cleanup;
unrelated waits stay open.
The next equivalent run retains eligible completed outcomes under the existing input and execution checks, and runs the remaining cases.
An interrupted debug entry supplies no final delivery decision.
Each failed or erroring phase also records one bounded failure report: the message from pytest's crash representation, else its report text, with repository-relative `crash`, `case-frame`, and `test-definition` locations.
The recorder includes a validated exception type and integer errno when available; full bounded messages remain local.
The block prints these reports above the tail for a bounded number of cases and counts the rest.
The first report retains the failure even when it falls outside the output tail.

Final ordinary delivery retries the identified failed or erroring cases from one pytest execution in a single request before running the next group, unless a shared-failure or retry bound stops retries.
When 5 or more failed or erroring cases in one suite execution share one failure (same failed non-xfail phase, exception type when recorded, and normalized first failure line, ignoring per-test locations), or when more than 20 cases fail in that execution, delivery skips the retry pass, leaves the run `failed` with the original failure outcomes standing, prints each shared failure once with its affected count and one sample case, and names the next actor and `./adlc merge <slug>`.
When a retry pass starts, it prints live retried-case progress (done and remaining counts) to stderr (streamed live during merge-candidate execution) and updates the heavy-run lock progress description with the same counts.
A retry pass stops after 300 seconds wall-clock time under existing owned-process cleanup, preserves the first execution's failure outcomes and any completed retry attempts, grants no flaky pass, and leaves the run `failed` with done and remaining counts reported; the required first execution keeps no wall-clock time limit and retains its 600-second inactivity stop.
The retry uses the exact collected case IDs, the same tree, equivalent execution settings, and the same worker mode.
ADLC requires completed results for every requested case and verifies the execution profile for each case.
Both attempts retain their phases, invocation profiles and measured durations; the original failed command exit and failure list remain recorded.
Only a complete ordinary retry pass with a confirmed Linear repair owner and occurrence supplies the `flaky` result for delivery.
A repeated failure, skip, expected failure or unexpected pass remains failed; missing identity or phases, changed tree or configuration, uncertain cleanup and an unfinished retry without a retry time-limit stop remain incomplete.
Static, collection, runner, queue and frontend-command failures receive no case retry; debug, base and batch commands retain their existing behavior.
The original failure and retry are written to the local verification record (`<git common dir>/adlc/verification/<slug>.yml`) before owner publication, so an unavailable Linear destination cannot erase the local evidence or require repeating a completed retry.
The incomplete owner result names `./adlc merge <slug>` to resume publication; existing tree and execution proof must still permit retention.
Reports distinguish ordinary passes, owned flaky passes, retained cases and unresolved work, and measure both real attempts without charging retained executions again.
The [Linear owner boundary](linear.md#failed-case-repair-ownership) defines the closed diagnostic body, confirmation and write recovery; a retry pass alone grants no delivery exception.

The local verification record holds run numbers, `scope: static|final|debug|base`, final `passed|failed|incomplete`, tree-before/tree-after, actual target base, test group, selection mode, suites, collected identifiers, outcomes, failure reports, and original result provenance.
Each run stores `execution_profiles` by a short invocation identity; cases reference that identity alongside `origin_run` and `origin_tree`.
Retention resolves the unchanged original profile through that original run, never through the current run or a later retained copy.
The controller records interpreter implementation and full version, operating system and architecture, an installed-distribution digest, digests of effective options and configuration, configured plugin identities (excluding `adlc_pytest_plugin` and its recorder classes), resolved worker count, execution mode and distribution, selection expressions, and `ENVIRONMENT` and `DEBUG`.
The options digest leaves out xdist's worker and scheduling options (`numprocesses`, `maxprocesses`, `maxworkerrestart`, `dist`, `tx`, `px`, `distload`, `loadscopereorder`, `maxschedchunk`, `testrunuid`), and the equivalence of two profiles ignores the worker count, the mode, and the distribution, because a case computes the same outcome in a serial and a parallel run, and a run of named cases is serial while a run of modules is parallel.
Arbitrary option values and the process environment are not serialized.
Collection and execution share their effective request options; collection resolves worker settings without starting workers.
The xdist execution session, its terminal reporter, and its worker transport hooks are excluded from shared plugin identities because collection does not register them; xdist's version and configured settings remain compared.
Required and named invocations keep their actual profiles.
A parallel collection certifies retention for a serial invocation and the reverse; the interpreter, installed distributions (which include the xdist version), remaining options, configuration, plugins, selection expressions, and runner variables must still match, or the case executes.
If execution disagrees with collection, remove the attempt's uncertified retained cases, preserve new outcomes and their actual profiles, collect the affected modules again, and run the removed cases under the current settings in the same attempt; the run does not keep them as passed.
One retention owner scans debug and final evidence chronologically; a later failure, partial phase failure, or unfinished execution in either scope blocks an older pass.
Exact current parameter membership, complete retainable phases, original and current execution proof, selection expressions, and existing tree and reader validity must all match.
Base runs supply no retention evidence.
Missing or malformed profiles and unresolved original references require execution again, because source equality alone does not prove runtime equality.
Additional inputs or external state must be controlled by fixtures or proved equivalent; otherwise execute the case again.
Fixtures can set the `adlc_external_inputs_verified` report property to `False` to keep their outcomes while preventing retention of an unproved external input.
The feature workspace and committed inert paths remain excluded from tree hashing; declared readers remain included.
Reports separate new and retained counts by suite and outcome, and label any combined number as a total.
Pending collected cases remain separate from uncollected required modules with unknown case counts.
Static checks and retained cases add no measured test executions or test duration.
A case-bearing candidate establishes current pytest configuration through collection or a configuration-only recorder probe with unchanged collection inputs.
When every selected case has equivalent valid evidence, no case execution is needed.
A former full or reach pass without current required-audit proof, or one that left selected cases without a result at a time limit, cannot satisfy a delivery request; historical fields remain unavailable.
Whole-pass reuse applies only when both the implementation tree hash and the fetched target commit match `delivery_proof` (with matching carried environments, configuration probes, and no superseding failure); a forward target move takes current collection with per-case retention.
Static checks (`./adlc verify <slug>`, for `scope: static` checks without `requires` conditions), delivery checks (`./adlc merge <slug>`), and derived or feature debug runs (`./adlc verify <slug> --debug` and `./adlc verify <slug> --debug --feature` across `implement`, `resolve`, and code critics, without `--rerun` or recorded `environment` overrides) share one declared-input check-reuse rule for configured checks with non-empty `paths`; built-in `records` validation still runs on every `./adlc verify <slug>`.
ADLC traces from the check's latest non-input-skipped record across `static`, `debug` (without `environment`), and `final` runs through any chained `origin_run` back to the executing run, and carries that result with `origin_run` set to the executing run when that executing run tested one unchanged known tree (`tree_before == tree_after`), passed cleanly with matching `command` and `execution_fingerprint` (retaining compatibility when a historical `final` record predates `execution_fingerprint`), has no later `static`, `debug` (without `environment`), or `final` run recording a failed, incomplete, or non-input-skipped execution of that check, has no path differing between the executing run's tested tree and the current tree matching `paths` outside `exclude_paths`, `invalidate_on` (including inside `exclude_paths`), or `.adlc/config.yml`, and satisfies `_selection_covers` when `selection: true`.
For a selected final command, only full coverage on equivalent inputs satisfies delivery.
A focused result can cover an earlier-stage request with the same `repair_run` and the same whole-feature path digest or the same `full_run` for changes since a full pass.
The printed block shows `result of run <n>, inputs unchanged` on the line of a carried check, and every other check runs as before.
The `delivery_proof` in the local verification record binds the current candidate and target to the original requests, execution profiles and corpus fingerprints.
The configuration-only probe uses the configured recorder at session start, then exits before collection or worker startup; it uses the existing inactivity monitor and owned-child cleanup without acquiring the heavy-run lock.
A missing completion event, changed profile or tree, nonzero exit, or inactivity stop takes current collection and case retention after cleanup; failed cleanup cannot start overlapping work.
Older records without input proof take this same current-check path, because source equality alone cannot prove runtime or reader equality.
Uncovered static checks run on current changed inputs; carried checks and reused cases add no executed-case count, command or test duration, or queue wait.
Corpus audit results are invalidated by relevant source, test, configuration, or inventory changes, including application changes with no ADLC import edge.
After a repair or target move, compare each original tested tree with the candidate: rerun failed, affected, newly required, renamed, and unfinished cases, including later suites an earlier failure prevented, and retain unaffected completed outcomes.
Isolated test body, decorator, parameter, comment, or docstring edits select that test's actual collected cases; shared changes preserve the bounded reader scope.
Deletion removes an obligation only after successful current collection.

Final collection and execution queue under the machine-wide heavy-run lock when prepared work requires admission and a started suite or final check has `lock: machine` (above); static checks take no lock.
An authorized `./adlc merge <slug>` builds the candidate and prepares the delivery check without reserving either the Mac or the target branch.
The candidate's pinned ADLC reports selection and preparation on stderr.
Once tests can start, or before using a fully reused pass, delivery takes the local slot and then the remote lease.
It re-fetches the target and checks the checkout, verification inputs, conflicts, review, regression state and authority again.
A change releases both reservations before preparation repeats.
Waiters see the holder's current step, including the checks before the first test.
Delivery holds both through `push-main` and releases them before completion and any full batch run.
Attended merge proposals without a valid saved `go` and already-merged deliveries skip the heavy-run lock.
For a resolved change confined to configured `safe_trees` or `safe_root_files`, outside Python `source_trees`, `test_trees`, and `always_full`, an empty reverse-map declaration plus a complete source search with no Python readers establishes the Python exemption.
Lifecycle-only record paths do not add application work; changed ADLC code still counts.
An unknown reader result, incomplete source index, or unresolved baseline establishes no exemption.
Eligible derived debug and delivery runs add no Python cases solely from `smoke.application`, global source audits, or missing-map modules.
They preserve explicit cases, qualified or supplied readers, and required prior failures.
After preparation, a run with no required pytest work and no applicable final command check skips lock admission and records no invented case passes or queue wait.
Configured command checks still run under their existing selection and failure rules; selected final checks retain admission.
Input-tree and record-snapshot checks apply with or without the lock.
The record states `waited_seconds`, measured test-command durations, and the machine.
A static-only command opens no `system-wait` with `reason: tests`; an explicit final check during an open run retains the test wait.
Contention opens a `system-wait` with `reason: queue` immediately, while the waiter is still queued.
Acquisition, expiry, or cancellation closes that row; only acquisition opens the `tests` row.
This separates queue time from the run's own test duration.
The optional `queue` mapping binds the row to its run and its waiter PID/start identity.
Every invocation with an open run records queue time.
Delivery after close writes no execution wait row.

Every heavy caller retries nonblocking acquisition at most one second apart and ends acquisition after 4,500 seconds from its original start.
It reports the current holder immediately and at most 30 seconds apart: command, feature, PID, checkout, Toronto start, holder age, waiter age, and recorded suite/operation and progress age when verified.
Holder changes never renew the waiter's deadline.
Progress is current or stale only when the monotonic clock and process-start identity match; otherwise it is not available.
An unreadable or partial record proves no abandonment.
Only verified progress beyond the holder's inactivity limit reports `blocked by a stale holder`; a healthy queue expiry reports its queue deadline.
A waiter never removes the lock or signals its holder, because that could overlap the holder's surviving tests.
On expiry, verification records a numbered incomplete result with the selection, blocker, wait duration, and `no tests started`.
The direct Make wrapper reports the same no-start condition on stderr and exits nonzero; regression starts no attempt.
No expiry retries automatically.
Results update `timeline.md`.
Cite runs by number; do not copy the printed block into notes.
Exit 0 means the requested scope passed; static success never means tests passed and never approves merge.
A failed or incomplete final check, an unknown tested tree, or changed inputs without current proof prevent delivery.
Reused evidence supplies no approval: delivery rechecks its current authority and independent batch-regression state before writes.
A failed delivery case that matches a valid base proof still stops the delivery, because failed evidence never authorizes merge; its message cites the base run and commit and directs the repair to `main`, or to the branch by merging `main`'s repair, instead of a finding against the feature.
Every other failed case keeps the finding message, with a stale proof named beside it.
An open regression failure of the selected target branch is surfaced in the merge proposal and delivery output (`close.md`), does not invalidate a saved `go` or stop an unattended delivery, and unreadable batch results stop every delivery.
Record post-close repairs in the existing feature record, re-apply affected review criteria, and prepare again without repeating close.
The repository's agent instruction files (`AGENTS.md` and applicable harness instructions) own the validation invariants; this section owns the procedure.

## Read at

The brief parses this table: a stage without a row does not read this file.

| Operation | Sections |
| --- | --- |
| plan review | Static and record checks |
| implement | Static and record checks; Debugging runs; Base proof of a failure; pytest starts in an agent session |
| code review | Debugging runs; Base proof of a failure; The feature run of a code review |
| code security review | Debugging runs; Base proof of a failure; The feature run of a code review |
| resolve | Static and record checks; Debugging runs; Base proof of a failure; The feature run of a code review; pytest starts in an agent session |
| close | The delivery check |
