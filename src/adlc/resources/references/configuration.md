# ADLC configuration

This document states how to configure ADLC for a repository: `.adlc/config.yml`, `.adlc/test-map.yml`, the stage rules in `.adlc/rules/`, and the templates in `.adlc/templates/`.
[ADLC setup](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md) states how to install ADLC and how to upgrade it.

`adlc init` writes a starter `config.yml` and a starter `test-map.yml` when the files do not exist.
The setup agent replaces starter values with discovered repository facts and presents the actual draft for approval.
Without recorded reach data, delivery requires every discovered eligible unit module.

**Contents**

- [General rules](#general-rules)
- [A first configuration](#a-first-configuration)
- [`.adlc/config.yml`](#adlcconfigyml)
- [`.adlc/test-map.yml`](#adlctest-mapyml)
- [Stage rules and templates](#stage-rules-and-templates)
- [Check the configuration](#check-the-configuration)

---

## General rules

- Each file starts with `version: 1`, an integer.
  The text `'1'` and the number `1.0` are errors.
- An unknown key is an error at each level.
- An empty `config.yml` is an error; a file with only `version: 1` gives the defaults.
  A missing `config.yml` gives the defaults.
  A missing or empty `test-map.yml` uses the defaults and discovers tracked unit tests.
- Each path is relative to the repository root: no leading `/`, no `..`, no `\`.
  ADLC does not check that a path exists.
- In `paths` and `invalidate_on` of a check and in `brief.conditional_reads`, an entry that ends with `/` matches a directory and everything below it; any other entry matches one file.
- In `exclude_paths` of a check, literal file paths and trailing-slash directory entries match the same way, and repository-relative path patterns also support `*`, `?`, and full-segment `**` (for example, `frontend/src/**/*.test.ts`).
- In the trees of `test-map.yml`, an entry matches as a string prefix.
  End a directory entry with `/`, so that `backend/` does not also match `backend-tools/`.
- ADLC counts a change to either file as a change to ADLC code, not to the application.

## A first configuration

This example is for a Python repository with the application under `app/`, the tests under `tests/`, `ruff` as the linter, and `uv` as the package manager.

`.adlc/config.yml`:

```yaml
version: 1
paths:
  decisions_dir: docs/decisions
linear:
  team: PROJ
  flaky_labels: [Tests, Bug]
checks:
  commands:
    - name: lint
      command: [uv, run, ruff, check, app, tests]
      paths: [app/, tests/, pyproject.toml]
  pytest:
    unit:
      prerequisite: [uv, sync, --quiet]
regression:
  runner_script: scripts/full-test-run.sh
  log_directory: myproject-regression-logs
```

`.adlc/test-map.yml`:

```yaml
version: 1
source_trees: [app/]
test_trees: [tests/]
safe_trees: [docs/]
safe_root_files: [README.md]
reverse_map:
  scripts/input.json:
    readers: [tests/test_input.py]
    declared_only: true
```

Replace the paths, the team key, and the commands with the values of the repository.
The sections below state what each key does.

## `.adlc/config.yml`

### `workflow`

This optional section supplies repository defaults.

```yaml
version: 1
workflow:
  execution_mode: lead
  route: plan
  unattended_merge: true
```

`route` selects stages; `stops` can fix an operator-stop preset; `unattended_merge` is a Boolean used only when stops remain automatic.
`execution_mode` accepts only `lead` or `coordinator` when supplied and defaults to `lead` for new features on a compatible 0.2 runner.
Saved feature and pending-start modes take precedence, including legacy missing-mode coordinator work.
For new work, explicit `--lead` or `--execution-mode` takes precedence over this repository default.
Coordinator-specific startup options imply coordinator mode unless an explicit conflicting mode refuses the request.
Use `workflow: {execution_mode: coordinator}` to retain coordinator startup for new features in a repository.
The route and stops names come from the workflow catalog, including its legacy route aliases.
Unknown keys, unsupported names, a non-map section, and wrong types are configuration errors.
An absent section or `unattended_merge: false` keeps the built-in calculation.
This example supplies a plan and code review, then lets exact requests below high risk use `no-stops` and requests needing direction agreement use `start-only`.
Bookkeeping below high risk also uses `no-stops`.
High-risk features targeting the repository default branch (`origin/HEAD`) or a branch in `protected_branches` retain `end-only` (exact requests) or `start-and-end` (other requests); when `workflow.unattended_merge: true` and a feature targets an unprotected non-default branch (such as `batch/<wave>`), high-risk features also merge unattended while keeping all mandatory security reviews.

Each part uses an explicit feature choice first, then the repository default, then built-in calculation.
For example, `./adlc orca start <slug> --stops every-stop` overrides this repository policy for that feature.
Use `./adlc workflow <slug> --stops every-stop` to correct an existing feature.
The brief reports whether each part came from the operator, a repository key, or calculation.
Repository defaults create no user answer or risk acceptance.
At specification completion and a later risk correction, the transition into high risk promotes `no-stops` to `end-only` and `start-only` to `start-and-end`, including an explicit choice made before that classification, unless `workflow.unattended_merge: true` and the feature targets an unprotected non-default branch.
This retains direction agreement and adds merge approval.
An explicit stops choice made while risk is already high remains effective.
Outside that transition, startup and recalculation at high risk promote only non-user-explicit choices.
Required security reviews and delivery verification still run.
Existing stronger automatic stops and pending questions remain effective on resume.

### `lead`

This optional mapping configures soft role preferences for Lead execution.
It requires a compatible 0.2 runner; finish active old-pin work before upgrading and activating these keys.
Use an isolated candidate installation until that runner is published.

```yaml
version: 1
workflow:
  execution_mode: lead
lead:
  author:
    tool: codex
  delegate:
    tool: antigravity
  critic:
    tool: claude-code
```

Only `author`, `delegate`, and `critic` are accepted.
Each supplied role requires a nonempty policy harness `tool` and accepts optional supported `model` and `effort` strings.
Author tools need complete author policy cells; delegate tools are `codex` or `antigravity`; critic tools must support review.
Omitted roles use policy candidates, an omitted model uses the applicable cell, and an omitted effort uses that cell's effort or an explicit model family's default.
An effort without a model must be supported by every applicable role candidate.
Unknown keys, wrong types, empty values, and unsupported policy identities fail before a work launch, including an invalid `lead` mapping supplied with coordinator mode.
A recognized uninstalled or quota-limited tool is an unavailable preference, not a malformed configuration.

Startup assesses request need once: bounded uses `specification.bounded` for the Lead and trivial build/review cells for other roles; ordinary uses `specification.ordinary` and standard cells; substantial and exceptional use their specification cells and complex cells.
An unavailable or invalid assessment uses the policy's specification fallback and records source `fallback` with its cause.
It changes no route, risk, spending limit, or later specification complexity.
Selection applies explicit restrictions first, then quota room per active assignment when every reading exists (active assignments first otherwise), repository preference, and existing rotation/policy order.
Quota cutoffs are not repository configuration: set them per machine with `./adlc quota cutoff` ([ADLC guide](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20guide.md#models-harnesses-and-critics)).
Missing readings remain unknown.
A preference can substitute a supported model and effort on its harness; it cannot override an explicit feature restriction or a saved owner.
Critic availability does not limit the choice of coding assistant.
Startup reports provisional roles, quota windows, and active counts.
Each launch uses the current quota and declared complexity.
A critic launch also considers the providers that contributed to the work.
These recommendations reserve no future child capacity and promise no speed, cost, or cache improvement.

### `paths`

| Key | Default | What it does |
| --- | --- | --- |
| `features_dir` | `docs/features` | The directory of the active feature workspaces. |
| `decisions_dir` | none | The directory of the decision log. When it is set, `./adlc validate` refuses two decisions with the same number, and a merge from the default branch renumbers a decision that `main` took. |
| `specifications` | `[]` | The authoritative specifications of the product, as text that the document path contains. Agents check product behavior against them, and a change to one of them is a behavior amendment that the operator approves. |

### `linear`

All keys are optional.
Without `linear`, ADLC works without Linear.
[Connect Linear](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md#connect-linear) states the Orca part of the connection.

| Key | Default | What it does |
| --- | --- | --- |
| `team` | `""` | The team key for new issues. When it is empty, ADLC uses the one team that Orca connects. |
| `project_id` | none | The default project for new issues and follow-ups. An empty value is no project. |
| `started_state`, `completed_state` | `""` | The state names, when the team has more than one state of the `started` or `completed` type. |
| `areas`, `kinds` | `[]` | The allowed values of `--area` and `--kind`, and the labels that ADLC sets. An empty list allows any value. |
| `flaky_labels` | `[]` | The labels of a new issue that owns a flaky test. |

A team that separates Staging from Production can set `completed_state: Merged`: ADLC then marks merged work `Merged`, the Production deploy script of the team moves deployed issues from `Merged` to `Released`, and `Done` stays for manual tasks.

### `checks.commands`

Each item is a command that `./adlc verify` runs, for example a linter, a type checker, or a frontend build.
ADLC runs `command` as a list of arguments from the repository root, without a shell.

| Field | Default | What it does |
| --- | --- | --- |
| `name` | required | A unique name, which the verification record shows. |
| `command` | required | The command as a list of strings. |
| `paths` | `[]` | The check runs only when a changed path matches. An empty list runs the check for every change. `--full` runs every check. |
| `exclude_paths` | `[]` | Changed repository-relative paths, trailing-slash directories, or glob patterns (`*`, `?`, and full-segment `**`) that do not start the check or invalidate carried check results unless matched by `invalidate_on`. |
| `invalidate_on` | `[]` | Additional paths that invalidate a passed check result without selecting the check on their own. Requires non-empty `paths`. A matching entry still prevents reuse inside `exclude_paths`. |
| `scope` | `static` | `static`: selected at each `./adlc verify` (carrying passing declared-input results when no `requires` conditions are configured unless `--rerun` is passed) and in final and delivery checks. `final`: non-deferred checks run in derived (`--debug`) and `--debug --feature` runs as well as `--full` and delivery checks; deferred checks (with `requires`) run in `--full` and delivery checks only. |
| `prerequisite` | none | A command that runs once before the checks, for example `[uv, sync, --quiet]`. When it fails, the verification fails. |
| `requires` | `{}` | Execution conditions: `{primary_checkout: true, urls: [...], env: [...]}`. Missing conditions defer this check. |
| `redact_output` | `false` | The record keeps the exit code and the counts, but omits raw command output tails and decision lines. Use it for a check whose output can contain secrets. With `selection: true`, ADLC also stores redacted test identifiers, closed-set reasons, and case outcomes from `results_json`. |
| `results_json` | none | A file with `{"cases": [{"status": ...}]}` that the command writes; ADLC deletes it before the run and reads the counts from it. Required when `selection: true`. |
| `selection` | `false` | Opt in to ADLC project test selection: ADLC passes changed paths and request mode via `ADLC_CHECK_INPUT`, validates extended `results_json` selection and execution evidence, and records redacted outcomes. Checks without `selection: true` keep their existing execution, count reading, and pass/fail behavior unchanged. |
| `lock` | `machine` | For a `scope: final` check: `machine` queues the run under the machine-wide test lock; `none` states that the check shares no database, server, or other machine resource with another run ([The machine-wide test lock](#the-machine-wide-test-lock)). |
| `enabled` | `true` | `false` skips the check in feature and delivery verification on non-default batch branches while keeping its path declarations intact; `./adlc regression run` still executes configured `scope: final` checks, and `./adlc merge` and `./adlc regression run` refuse `enabled: false` on the default branch and `protected_branches`. |

A `requires` block has optional `primary_checkout` (boolean), `urls` (HTTP(S) URLs), and `env` (nonempty environment variable names).
ADLC defers the check when a declared condition is missing, without a separate defer switch.
A failing prerequisite remains a failure.
Prerequisites receive `VIRTUAL_ENV` for the applicable repository or suite environment without a separate prerequisite environment map.
`{root}` is not replaced in `command`; use a path relative to the repository root.

Static verification (`./adlc verify <slug>`, for `scope: static` checks without `requires` conditions), delivery verification (`./adlc merge <slug>`), and derived or feature debug verification (`./adlc verify <slug> --debug` and `./adlc verify <slug> --debug --feature` across `implement`, `resolve`, and code critics) share one declared-input check-reuse rule for configured command checks with non-empty `paths`.
Built-in `records` validation always executes on every `./adlc verify <slug>` run because feature records under `<features_dir>/<slug>/` can change while the product tree hash stays unchanged.
ADLC traces from the check's latest non-input-skipped record across `static`, `debug` (without recorded `environment` overrides), and `final` runs through any chained `origin_run` back to the executing run, and carries that result without starting its command, prerequisite, or queue wait when all of these hold:

- the check declares non-empty `paths` and the current request selects the check;
- the executing run tested one unchanged known Git tree (`tree_before == tree_after`) and passed cleanly with zero failed or unrun cases, matching `command`, and matching `execution_fingerprint` (covering active `.adlc/config.yml` and `.adlc/test-map.yml`, check definition, and `ENVIRONMENT` / `DEBUG`, while retaining compatibility when a historical `final` record predates `execution_fingerprint`);
- no later `static`, `debug` (without recorded `environment` overrides), or `final` run after that executing run recorded a failed, incomplete, or non-input-skipped execution of that check;
- no path that differs between the executing run's tested tree and the current tree (including deletions and both sides of renames) matches `paths` outside `exclude_paths`, matches `invalidate_on`, or is `.adlc/config.yml`;
- for a check with `selection: true`, a `full` result covers requests on equivalent inputs.
  A focused result can cover a whole-feature request with the same non-workspace `changed_paths_sha256`, or another request since the same `full_run`.
  The `repair_run` must also match, including when absent.
  Only full coverage satisfies delivery of an applicable final command.

`exclude_paths` applies to ordinary triggers; an explicit `invalidate_on` match still prevents reuse inside an excluded path.
In `exclude_paths`, `*` and `?` match within one path segment without crossing `/`; `**` as a complete path segment matches zero or more directories when leading or intermediate and any file beneath the preceding path when trailing (just like a trailing `/`).
Non-wildcard characters such as `[` and `]` match literally so framework route paths (for example, `frontend/src/routes/[id]/page.tsx`) keep exact matching.
Configuration loading refuses absolute paths, backslashes, drive prefixes, `.` or `..` segments, empty segments (`//`), non-standalone `**` (such as `**.test.ts`), leading `!` negation, and `{` / `}` brace expansion before verification runs.
`invalidate_on` does not change initial selection, prerequisites, full runs, or `ADLC_CHECK_INPUT`, and keeps no-reader entries in the tested tree snapshot without turning them into triggers for command checks or Python tests.
When a changed path matches `invalidate_on`, the rerun keeps the whole-feature selection request; outstanding Python cases still run normally, and a carried check records `origin_run` pointing to the executing run, prints `result of run <n>, inputs unchanged`, and adds no command time.
`./adlc verify <slug> --rerun` bypasses carry for selected `scope: static` checks, `./adlc verify <slug> --debug --feature --rerun` bypasses carry for selected non-deferred `scope: final` checks, and `./adlc verify <slug> --full --rerun` bypasses whole-run reuse on explicit full runs.
`--env` is accepted by the CLI only on forced named pytest selections (`./adlc verify <slug> --debug --rerun --env NAME=VALUE <selection> ...`), which start no configured command checks; any recorded debug run carrying `environment` neither supplies nor invalidates configured check carry.
Use `paths` for files that should select the check, and `invalidate_on` for runtime dependencies (such as API code, database schemas, workers, or runtime-version files for a browser suite) that should invalidate reuse without selecting the check on unrelated features.
ADLC compares only declared repository paths, active policy, check definition, and `ENVIRONMENT` / `DEBUG`, and compares no external state such as a running server, database rows, or remote services.
A check without `paths` states no inputs, is never carried across runs, and cannot declare non-empty `invalidate_on`.

#### Project test selection (`selection: true`)

Set `selection: true` together with `results_json` on a `checks.commands` entry so the repository owns test dependency selection while ADLC owns verification enforcement and evidence.
Ordinary checks without `selection: true` run without `ADLC_CHECK_INPUT` and keep existing count-only `results_json` handling.

**Input contract (`ADLC_CHECK_INPUT`).**
Before launching an opted-in check, ADLC deletes `results_json`, writes one JSON request file in a temporary directory outside the checkout (leaving the repository tree hash unchanged), and passes its path in `ADLC_CHECK_INPUT` merged into the process environment:

```json
{
  "version": 1,
  "request_id": "a1b2c3d4e5f64789a0b1c2d3e4f5a6b7",
  "check": "browser-e2e",
  "purpose": "before-delivery",
  "mode": "changed",
  "baseline": "2058ff6cca6e14deea77ccd39543e14372d22937",
  "tree": "8f6e97968d518599933b92e407e401fe60a7de6b",
  "changed_paths": [
    "web/tests/login flow.spec.ts",
    "web/tests/old login.spec.ts"
  ]
}
```

Opted-in final checks receive a `purpose`.
Author, repair and review runs use `before-delivery`.
Merge uses `delivery` on the candidate after applying the ordinary command filters.
Static checks and batch regression omit this field.
Read `mode` first so an explicit full request always wins.

After a failed delivery, the next changed request can also include `failed_tests`.
These are the redacted failed case identifiers from actual delivery executions of this command since its last clean full execution.
Match them against current tests or include their containing specs alongside the tests for the changed screens.
Treat identifiers as data.
If a redacted identifier cannot be matched safely, widen coverage.

ADLC sets `mode` to one of three values:

- `changed`: supplies the sorted, deduplicated repository-relative POSIX paths from the change decision that selected the check, covering additions, deletions, both endpoints of renames, and filenames with spaces.
  For a named feature slug, ADLC excludes that feature's active and archived workspace directories (`<features_dir>/<slug>/` and `<features_dir>/archive/<slug>/`) so lifecycle record commits do not alter `changed_paths_sha256`; all other paths remain unfiltered repository-wide, and a consumer selector can ignore paths outside its check's `paths` and run the full suite when a changed path inside those `paths` selects no narrower test.
  In a repeated `./adlc verify <slug> --debug` or `--debug --feature` run of a `scope: final` check, the request describes only the changes since the last full pass of that check: `baseline` is the Git tree of that run, and `changed_paths` holds every path that differs from it.
  Focused passes do not move that starting tree, so changes accumulate until the next full pass.
  ADLC sends the whole-feature request when no earlier full pass exists or its tree is gone, when the command or `execution_fingerprint` differs, when a changed path matches `invalidate_on`, when no changed path matches the check's `paths`, when a later run of the check failed or was incomplete, and with `--rerun`.
  Delivery, `--full`, static, and batch runs never use the narrower request.
- `unavailable`: applies when the verification baseline is unresolved or the input tree is unknown (`changed_paths` is `null`); requires the full suite.
- `full` requires every test and supplies `changed_paths: null` on explicit `--full` runs, batch regression runs and delivery of applicable final checks.
  Selectors that read only `mode` already receive a full request at delivery.

**Extended `results_json` schema.**
Opted-in checks extend the same `results_json` file (ADLC reads no second results file) with allowlisted keys only; extra keys such as raw logs, traces, or screenshots are ignored and discarded:

```json
{
  "version": 1,
  "request_id": "a1b2c3d4e5f64789a0b1c2d3e4f5a6b7",
  "scope": "focused",
  "reason": "changed-tests",
  "selected": [
    "web/tests/login flow.spec.ts::signs in"
  ],
  "cases": [
    {"id": "web/tests/login flow.spec.ts::signs in", "status": "passed"}
  ]
}
```

- `version` must be integer `1`, and `request_id` must match the request file's `request_id`.
- `scope` must be `focused` or `full`.
- `reason` must come from ADLC's closed set: `changed-tests`, `changed-sources`, `shared-input`, `unknown-input`, `full-requested`, or `context-unavailable`.
- `selected` is the non-empty list of unique raw test identifiers selected for this run.
- `cases` is the list of `{"id": "<identifier>", "status": "<status>"}` entries for selected tests, with `status` in `passed`, `failed`, `skipped`, or `incomplete` (only the first three count as completed).
- Each raw identifier must be a single non-empty line with no control characters or Unicode line separators in the form `<repo-relative-posix-path>` or `<repo-relative-posix-path>::<case-name>`.
  The path part before the first `::` cannot start with a leading slash, backslash, or tilde, cannot contain `:` in its first segment (rejecting Windows drive prefixes and URI schemes such as `file:`), cannot contain backslashes, empty segments, `.` segments, or `..` segments, and must resolve inside the checkout root.

**Refusal rules and focused labeling.**
ADLC validates every structural, uniqueness, unexpected-case, and completeness rule on the raw identifiers before redaction.
Any of the five refusal conditions below fails the required check even when the command exits `0`, never claims full coverage, and allows repair on the next run:

1. **Missing or malformed (`missing`, `malformed`):** `results_json` is absent, unreadable, invalid JSON, fails schema validation, uses a reason outside the closed set, has duplicate raw identifiers, reports an unexpected case outside `selected`, uses an unknown status, or contains an invalid test identifier (retains completed counts only; `selected`, `cases`, and `failed_tests` stay empty).
2. **Stale (`stale`):** `request_id` does not match the current invocation (retains no stale counts or identifiers).
3. **Empty (`empty`):** `selected` is empty (`[]`).
4. **Narrowed (`narrowed`):** `scope` is `focused` when ADLC requested mode `full` or `unavailable` (preserves valid redacted `selected` and `cases`).
5. **Incomplete (`incomplete`):** any selected test identifier lacks a completed outcome (`passed`, `failed`, or `skipped`) (preserves valid redacted `selected` and `cases`).

When selection evidence is valid and complete, the command exit status decides pass or fail while reported failed cases remain recorded.
Both verification output and the critic brief identify focused coverage, any starting full run and the full suite due at delivery.
A complete focused pass allows review to proceed.
Reviewers report missing or failed required focused cases even on exit zero.

**Redaction and residual risk.**
After raw validation succeeds, ADLC redacts every identifier before storing it in the verification record.
The validated repository-relative path part receives secret-shape redaction (Linear API key shapes) only, so repository directories named `home` or `users` remain intact.
The case-name suffix after `::` receives secret-shape redaction and replaces local paths under macOS and Linux home directories (including `/var` home mounts), Windows user profiles (including WSL mounts and spaced profile names), and the checkout root with `[local-path-omitted]`.
For opted-in checks, `failed_tests` comes solely from validated redacted `cases` with status `failed` (never stdout or stderr `FAILED`/`ERROR` lines), and refusal `selection.problem` messages use fixed ADLC sentences with ADLC counts only.
When `redact_output: true`, ADLC keeps raw command output tails and decision lines omitted while recording redacted test identifiers, closed-set reasons, and case outcomes.
Residual risk: ADLC does not remove a secret of an unknown shape placed inside a consumer test name; each consumer repository owns keeping secrets out of its test names.

**Inspecting the verification record.**
Each run entry in `$(git rev-parse --git-common-dir)/adlc/verification/<slug>.yml` keeps `head`, `tree_before`, `tree_after`, `selection_base`, and `selection_baseline` at run level and stores `selection` (`mode`, optional `purpose`, optional `repair_run` naming the latest delivery that supplied failed cases, optional `changed_paths_sha256`, optional `full_run` with the run whose tree the request started from, `scope`, `reason`, `status`, `selected`, `cases`, and optional `problem`) on each opted-in check.
To count full executions per feature, filter by check name and `selection.scope: full`.
Exclude runs with `reused_from` and checks with `origin_run`.
Sum the executed checks' `seconds` once, grouping by `selection.purpose`.
Report missing durations and unknown purposes separately.
Compare redacted failures in `selection.cases` at delivery with earlier attempts.
Count repeated failures once and consult the delivery repair record to distinguish confirmed defects on other screens from transient failures or unknown causes.

Inspect the latest run's selection records with:

```bash
uv run --quiet --no-project --with pyyaml python -c '
import subprocess, sys, yaml
from pathlib import Path
common = subprocess.check_output(["git", "rev-parse", "--git-common-dir"], text=True).strip()
slug = sys.argv[1]
runs = yaml.safe_load((Path(common) / "adlc" / "verification" / f"{slug}.yml").read_text())["runs"]
latest = runs[-1]
print(yaml.safe_dump({
    "seq": latest["seq"],
    "head": latest.get("head"),
    "tree_before": latest.get("tree_before"),
    "tree_after": latest.get("tree_after"),
    "selection_base": latest.get("selection_base"),
    "checks": [
        {"name": c["name"], "returncode": c["returncode"], "selection": c.get("selection")}
        for c in latest.get("checks", []) if "selection" in c
    ],
}, sort_keys=False))
' my-feature
```

**Consumer example.**
Configure the opted-in check in `.adlc/config.yml`:

```yaml
checks:
  commands:
    - name: web-e2e
      command: [python3, scripts/run_web_tests.py]
      scope: final
      paths: [web/]
      redact_output: true
      results_json: report/web-e2e-results.json
      selection: true
```

In `scripts/run_web_tests.py`, map changed screens to specs and include new or changed specs directly.
For a shared or unknown web path before delivery, add a small fixed smoke set to those selections.
Here the login spec supplies that set.
Choose and time your project's smoke cases before adoption.
Replace the example's stub with your test runner and write the actual outcomes to `report/web-e2e-results.json`.

```python
import json
import os
import re
from pathlib import Path

SOURCE_TO_SPECS = {
    "web/src/login.ts": ["web/tests/login flow.spec.ts"],
    "web/src/billing.ts": ["web/tests/billing.spec.ts"],
    "web/src/settings.ts": ["web/tests/settings.spec.ts"],
}
SMOKE = "web/tests/login flow.spec.ts"
CASE_RE = re.compile(r"test\(\s*['\"]([^'\"]+)['\"]")


def discover_specs(root: Path) -> dict[str, list[str]]:
    specs: dict[str, list[str]] = {}
    tests_dir = root / "web" / "tests"
    if not tests_dir.is_dir():
        return specs
    for path in sorted(tests_dir.rglob("*.spec.ts")):
        rel = path.relative_to(root).as_posix()
        names = CASE_RE.findall(path.read_text(encoding="utf-8"))
        specs[rel] = [f"{rel}::{name}" for name in names] if names else [rel]
    return specs


def all_case_ids(specs: dict[str, list[str]]) -> list[str]:
    return [case_id for spec in sorted(specs) for case_id in specs[spec]]


def select_cases(req: dict, specs: dict[str, list[str]]) -> tuple[str, str, list[str]]:
    full_ids = all_case_ids(specs)
    mode = req["mode"]
    if mode == "full":
        return "full", "full-requested", full_ids
    if mode == "unavailable" or req.get("changed_paths") is None:
        return "full", "context-unavailable", full_ids
    relevant = [p for p in req["changed_paths"] if p.startswith("web/")]
    if not relevant:
        return "full", "unknown-input", full_ids
    selected_specs: set[str] = set()
    reason = "changed-tests"
    for case in req.get("failed_tests", []):
        spec = case.split("::", 1)[0]
        if spec not in specs:
            return "full", "unknown-input", full_ids
        selected_specs.add(spec)
    for path in relevant:
        if path in specs:
            selected_specs.add(path)
        elif path in SOURCE_TO_SPECS:
            if reason == "changed-tests":
                reason = "changed-sources"
            selected_specs.update(SOURCE_TO_SPECS[path])
        else:
            reason = "shared-input" if path.startswith("web/shared/") else "unknown-input"
            if req.get("purpose") != "before-delivery":
                return "full", reason, full_ids
            selected_specs.add(SMOKE)
    if not selected_specs or not selected_specs.issubset(specs):
        return "full", "unknown-input", full_ids
    selected = [case_id for spec in sorted(selected_specs) for case_id in specs[spec]]
    return "focused", reason, selected


def main() -> int:
    root = Path.cwd()
    specs = discover_specs(root)
    req = json.loads(Path(os.environ["ADLC_CHECK_INPUT"]).read_text(encoding="utf-8"))
    scope, reason, selected = select_cases(req, specs)
    # Replace this stub loop with your test runner invocation (for example Playwright).
    cases = [{"id": case_id, "status": "passed"} for case_id in selected]
    out = root / "report" / "web-e2e-results.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "version": 1,
                "request_id": req["request_id"],
                "scope": scope,
                "reason": reason,
                "selected": selected,
                "cases": cases,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return 0 if all(c["status"] != "failed" for c in cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
```

### `checks.pytest`

A map from the suite name to its settings.
The suite names are `unit` and `integration`: `test-map.yml` `integration_tree` decides which test modules belong to `integration`, and all other test modules belong to `unit`.

| Field | Default | What it does |
| --- | --- | --- |
| `python` | `.venv/bin/python` | The interpreter that runs pytest for the suite. It must exist. |
| `config_file` | discovered | Override the nearest pytest configuration for the suite's test trees; ADLC passes it as `-c <file>`. Ambiguous nearest configurations need an explicit override. |
| `prerequisite` | none | Setup command, with the applicable virtual environment supplied by ADLC. |
| `readiness_command` | none | A command that must succeed before the suite starts, for example a database connection test. The token `{python}` becomes the suite interpreter. |
| `readiness_hint` | `""` | The text that ADLC shows when the readiness command fails, for example how to start the database. |
| `env` | `{}` | Environment variables for pytest and for the readiness command. `{root}` in a value becomes the absolute repository root. |
| `lock` | `machine` | `machine` queues the run under the machine-wide test lock; `none` states that the suite's tests share no database, server, or other machine resource with another run ([The machine-wide test lock](#the-machine-wide-test-lock)). |
| `selection` | `reach` | Automatic feature and delivery selection on non-default batch branches: `reach` runs full reach/reader selection; `changed-tests` runs changed or added test modules of the suite plus configured delivery additions (`schema_trees.migration_check`) and named source audits without whole-tier fallback or smoke/reader modules; `none` skips automatic selection outside named runs, `--full`, and `./adlc regression run`. `./adlc merge` and `./adlc regression run` refuse values other than `reach` on the default branch and `protected_branches`. |

`./adlc verify` starts pytest with the ADLC plugin (`-p adlc_pytest_plugin`); the pytest configuration of the repository needs no change for it.

### The machine-wide test lock

One test run at a time holds the machine-wide test lock on a workstation, and every other run waits for it, because runs that share a database, a server, or the processor slow or disturb each other.
`lock` states whether a pytest suite or a `scope: final` check needs that lock: `machine`, the default, or `none`.
A debugging run, or a run of the tests before a merge, that starts only suites and final checks with `lock: none` starts at once, also while another checkout holds the lock.
A run with one part that needs the lock takes it for the whole run.

```yaml
checks:
  pytest:
    unit:
      lock: none
```

State `lock: none` only for tests and final checks that start no database and no server and that use no fixed port or shared file outside the checkout.
Two runs without the lock can slow each other, because each one uses all processor cores.
A command that the tests start under `./adlc heavy-run` still waits for the lock.
The full test run after a merge (`regression`) always takes the lock.
A release that does not know the key refuses the configuration, so add the line after every checkout of the repository runs a release that has it.

### Other keys

| Key | Default | What it does |
| --- | --- | --- |
| `pytest_direct_opt_ins` | none | `env_vars`, `markers`, and `paths` that allow a direct `pytest` run in an agent session of an open stage. Without a match, the ADLC plugin sends the run to `./adlc verify --debug`. The built-in `slow` opt-in needs no repeated declaration; add only project-specific opt-ins. |
| `operator_note.required_lines` | `[]` | Lines that the operator note of each feature must contain, for example `"Migration impact:"`. |
| `brief.conditional_reads` | `[]` | Extra reading for `implement` and `code-review`: each entry sets `paths` and `skill`, plus optional `catalog`, `owner_table_prefix` (trimmed before owner matching), and `reason`; matching assigned plan-phase paths — or changed branch paths and `spec.md` backtick paths when no plan phases exist — emit `skill` and matching `catalog` rows. |
| `provenance_exclusions` | `[]` | Each entry has `paths`, `start`, `end`, and `reason`. In those files, `./adlc archive` does not rewrite links between the `start` and `end` markers. |
| `spending.stop_file` | none | A file that ADLC writes during a paid run and deletes after it, so that the stack of the repository can stop paid calls. |
| `browser` | `false` | `true` lets the coordinator retain a browser page for a feature (`./adlc orca browser`). |
| `coordinator` | none | The coordinator of the project's features: `tool`, and optional `model` and `effort`, for example `{tool: codex, model: gpt-6.2-sol, effort: medium}`. A feature's own choice (`./adlc runners <slug> --coordinator TOOL`) wins over it, and it wins over the model policy's `coordinator` list, also when its harness is at the quota cutoff. A feature reads it from its own worktree, so a change reaches an open feature when the feature's branch holds it. `./adlc validate` refuses a harness without a coordinator launch, and a model or an effort that the harness does not list. |
| `regression.runner_script` and `regression.log_directory` | none | The full test run after a merge. ADLC runs the script, as it is at the merged commit, with `bash` in the primary checkout and the commit as its argument, and writes the log to `<parent of the primary checkout>/<log_directory>/`. Without both keys, no full run starts. |
| `regression.batch_features` | `30` | Merges since the last full run after which the merge question reminds you that a full run is due. |
| `regression.evening_hour` | `23` | Hour in America/Toronto. After a full run that finished on an earlier day, the reminder starts at this hour. |

## `.adlc/test-map.yml`

The test map tells ADLC which tests a change needs before the merge.
ADLC selects the test modules that read a changed file, and leaves the full suite to the full test run after the merge (`regression`).
A missing or empty map does not remove the unit-test obligation.
Without reach data, delivery runs the whole discovered eligible unit suite; paid and excluded tiers remain excluded.

### Source and test trees

| Key | What it does |
| --- | --- |
| `source_trees` | Application sources for reader discovery and runtime reach recording. Test trees join reader discovery automatically. |
| `test_trees` | Explicit test-tree override. Otherwise tracked `test_*.py` files establish test trees outside feature records, excluded trees, and opt-in tiers. |
| `integration_tree` | The tree of the `integration` suite; the other test modules form the `unit` suite. Empty: no integration suite. |
| `excluded_test_trees` | Opt-in test tiers that ADLC never selects, for example paid acceptance tests. |

### Readers and whole-suite inputs

| Key | What it does |
| --- | --- |
| `always_full` | Additional whole-suite inputs. ADLC derives pytest configuration, dependency locks, root conftests, and pytest plugins. A change to such an input can require the whole tier. |
| `reverse_map` | Readers of a path that imports cannot establish. Values are a reader list or a mapping with `readers`, optional `declared_only: true` and optional `audit_cases`. The mark makes the entry authoritative. The most specific entry owns all fields. `[]` declares no readers. |
| `mention_only_root_file_references` | `[module, path]` pairs: the module names the path but does not read it. |
| `schema_trees` | For an ORM project: `migrations`, `models`, and `repositories` let a changed migration or model select the tests that read its tables; `migration_check` names an integration module that runs at each migration change. |

### Safe files and derived static inputs

| Key | What it does |
| --- | --- |
| `safe_trees`, `safe_root_files` | Additional trees and files that no integration test reads. ADLC derives its installed paths and agent settings; declare only project additions. |

### ADLC files of the repository

| Key | What it does |
| --- | --- |
| `adlc_code_trees`, `adlc_code_files` | Project additions to the derived installed files, ADLC skill directories, managed hooks, rules/templates, and agent instruction files. These paths run no application test unless a reader is declared. |

### Delivery extras

| Key | What it does |
| --- | --- |
| `smoke.application` | Unit test modules added to application delivery checks, subject to the safe input exceptions below. Each must be a unit test module of the repository. |
| `source_audits.all` | Test cases (`module::test`) added to delivery checks, without their whole modules, subject to the safe input exceptions below. |

A resolved change confined to configured safe trees or safe root files, outside Python source/test trees and `always_full`, can keep an empty Python selection.
An empty reverse-map declaration and a complete source search with no Python readers establish this exception; an unknown reader result does not.
The derived debug and delivery runs then omit unrelated smoke, global audit, and missing-map additions.
Explicit cases, supplied or qualified readers, and required prior failures still run.
With no prepared pytest work and no applicable final command check, the run skips the shared test lock.
Matching static commands still run without that lock; final commands retain admission, and failed required commands still fail verification.
Delivery evidence recomputes the exception from current selection facts and accepts no fabricated passing cases.

When only registered source audits read a safe input, list their exact case names on its reverse-map entry in `.adlc/test-map.yml`.
Keep each module in `readers` and each case in `source_audits.all`.
For example, a test that scans a directory can read each file without naming it.

```yaml
safe_trees: [web/]
reverse_map:
  web/pages/:
    readers: [tests/test_sources.py]
    declared_only: true
    audit_cases:
      - tests/test_sources.py::test_page_imports
source_audits:
  all:
    - tests/test_sources.py::test_page_imports
    - tests/test_sources.py::test_other_inputs
```

For a change confined to `web/pages/home.ts`, derived debug and final verification require only `test_page_imports` from this example.
For multiple eligible inputs, ADLC selects each associated case once.
The same base, safe path and source search conditions apply.
ADLC keeps ordinary coverage if any reader module lacks a case, the search finds a conflicting reference, or runtime files also change.
Only declare `audit_cases` when the listed cases account for every read, including directory scans by other tests in the same module.
If an ordinary test also scans the directory, omit `audit_cases` and keep its reader module.
The declaration leaves explicit selections, required previous failures, command checks and full runs unchanged.

ADLC recognizes its own repository by `src/adlc/` and derives its internal unit tests and package scans.
Consumer configuration contains no separate ADLC suite or package-scan declaration.
Feature and decision record trees derive from `paths`; static inputs derive from `checks.commands[].paths`.

## Stage rules and templates

The stage brief of each worker names the project files that apply to its stage:

- `.adlc/rules/<stage>.md`, for example `.adlc/rules/plan.md` or `.adlc/rules/implement.md`: the rules of the repository for that stage.
- `.adlc/rules/tests.md`: the test rules of the repository and its product keep list.
- `.adlc/rules/linear.md`: the Linear rules of the repository.
- `.adlc/templates/<name>.md`, for example `spec.md` or `plan.md`: a template that replaces the bundled template of the same name.

Write each rule as one instruction that an agent can check, and give the reason.
The bundled stage references in `.adlc/local/share/adlc/references/` stay in force; a project rule adds to them.
State the project facts that every agent needs, such as how to run the tests, in `AGENTS.md`.

## Check the configuration

1. Run `./adlc validate`.
   It refuses malformed or retired configuration and warns when runtime reach data is missing.
   Check discovered test trees and record one full eligible run with `ADLC_REACH_RECORD=1` before calling reach recording complete.
2. After the owner approves the draft, commit `.adlc/config.yml`, `.adlc/test-map.yml`, `.adlc/rules/`, and `.adlc/templates/`.
3. Start a small feature, and read the tests that its first `./adlc verify` selects.

## Runtime reach recording

After editing the test map, run `./adlc sync` to refresh the installed plugin's local source inputs.
Then run the repository's full eligible test command with `ADLC_REACH_RECORD=1` and the installed ADLC pytest plugin.
`source_trees` supplies the application coverage inputs.
The agent merges the recorded shards with the installed release's `adlc.reach.merge_shards` reader, as the [setup procedure](setup.md#draft-the-repository-configuration) states.
Inspect `.adlc-cache/reach.json` and the actual collected modules; exclude paid tiers before running.
The setup procedure owns this run and adds declared readers that runtime coverage cannot establish.

## Feature budget on a workstation

The default feature budget is USD 50 for metered runs.
An owner can set `feature_budget_usd = 50.00` in `$XDG_CONFIG_HOME/adlc/budget.toml`, or `~/.config/adlc/budget.toml` when that environment variable is unset.
ADLC reads it before each metered run; zero is valid and invalid or unreadable content refuses the start.
Repository configuration does not grant paid-tier authorization.
The setup agent asks before a change to this workstation-wide budget.

## Migrate an older configuration

Migrate these keys in the same commit as the release pin and rewritten hooks.
Current validation refuses the retired format; historical records remain readable.

| Retired key | Current action |
| --- | --- |
| `paths.archive_dir` | Move archived workspaces explicitly to `<features_dir>/archive`, then remove the key. |
| `paths.agent_instructions` | Remove it; ADLC derives instruction files. |
| `linear.area_projects`, `linear.suite_projects` | Remove them; `linear.project_id` supplies the chosen project, including an empty project. |
| `prediction` | Remove it; automatic prediction retains the machine override `ADLC_PREDICTION_BACKEND`. |
| Command and pytest `prerequisite_env` | Remove them; ADLC supplies the applicable `VIRTUAL_ENV`. Keep suite execution variables in `env`. |
| `defer_on_missing_prerequisite`, `require_primary_checkout`, `required_urls`, `required_env` | Replace conditions with `requires.primary_checkout`, `requires.urls`, and `requires.env`; remove the defer switch. |
| Browser mapping `enabled` and `google_authorization_timeout_seconds` | Replace the mapping with `browser: true` or `false`. |
| `checks.pytest.*.ignore_paths` | Merge paths into `excluded_test_trees`. |
| `reach_source_trees` | Merge application coverage inputs into `source_trees`; test trees join reader discovery automatically. |
| `declared_reader_files` | Mark the corresponding `reverse_map` entries with `declared_only: true` and their `readers`. |
| `static_check_files`, `static_check_python_trees` | Put actual command inputs in `checks.commands[].paths`. |
| `adlc_record_trees` | Remove it; record paths derive from configured feature and decision directories. |
| `adlc_test_suite`, `smoke.adlc`, `source_audits.adlc`, `package_scans` | Remove them; ADLC derives its own verification inputs. |
| `checks.pytest` suite names other than `unit` and `integration` | Move eligible settings to a supported suite. |
| `checks.pytest.*.paths`, `smoke.frontend` | Remove obsolete settings; use discovered test trees and supported application smoke modules. |

Keep `paths.decisions_dir`, `linear.flaky_labels`, and `regression.log_directory` explicit when needed.
`regression.batch_features` and `regression.evening_hour` stay in the current format; the regression rows above state their defaults.

## Base and protected branches

```yaml
base_branch: batch/wave-1
protected_branches: [prod, production]
```

`base_branch` is optional and supplies the base and delivery branch for new features.
An explicit `--base-branch` on `orca start` or first `begin specification` takes precedence; without either setting, ADLC uses `origin/HEAD`.
Inputs `batch/wave-1`, `origin/batch/wave-1`, and `refs/heads/batch/wave-1` select the same full remote branch.
That remote branch must exist, and a failed startup fetch refuses instead of using a stale local branch.
The saved feature choice overrides later configuration; an empty or absent historical choice continues to use `origin/HEAD`.
A conflicting startup flag refuses to preserve that destination; retain the saved choice and resolve the conflicting input.

`protected_branches` defaults to `[prod, production]` when omitted; an explicit list replaces the defaults, including `[]` for no protected names.
Protection matches normalized exact destinations and requires the current operator merge answer before either protected feature-branch or target publication.
`no-stops` and unattended delivery cannot remove this production approval.
ADLC creates no destination branch and does not promote commits between branches; promotion remains an explicit operator Git or pull-request action.

## Branching, parallel waves, and production hotfixes

Separating Production from your integration trunk lets everyday low- and medium-risk features merge unattended (`workflow.unattended_merge: true`) while keeping Production releases under explicit human control:

- **`prod` (Production):** listed in `protected_branches` (default `[prod, production]`) and consumed directly by Production deploy scripts.
  Promote a tested `main` SHA into `prod` using a fast-forward or `--no-ff` merge commit (never squash or rebase, because delivery checks, cross-branch `Blocked by` reachability, and hotfix forward-merges rely on shared Git commit ancestry).
- **`main` (`origin/HEAD`, Staging):** integration trunk where ordinary features merge unattended (`no-stops` for exact requests, `start-only` when initial direction agreement is needed) and batch `./adlc regression` runs.
- **`batch/<wave>` (`--base-branch batch/<wave>`):** temporary integration branch for multi-feature rewrites that should not appear half-finished on Staging.
  With `workflow.unattended_merge: true`, features targeting an unprotected non-default branch like `batch/<wave>` merge unattended even at high risk while still running all mandatory security reviews; operator merge approval remains required for high-risk deliveries to `main` (`origin/HEAD`) and for every delivery to `protected_branches`.
  Before fanning out parallel wave features, land one Foundation commit on `batch/<wave>` containing any shared DB migrations (in a single linear migration chain, avoiding multiple migration heads), finalized API/OpenAPI contracts and generated client types, and importable per-screen route stubs so parallel features edit disjoint directories with zero `Blocked by` chains.
  Launch parallel wave features in staggered groups of 4–6 (rotating `--build` across harnesses) rather than 20 simultaneous starts.
- **Urgent production hotfixes:** cut the fix directly from `origin/prod` (`./adlc orca start <slug> --linear-issue <key> --base-branch prod`).
  `protected_branches` retains operator `merge` approval on `prod` automatically; once deployed, forward-merge `prod -> main` (and `main -> batch/<wave>` if open) rather than cherry-picking.

## Screens built from existing components

When screens reuse an existing component system, point `brief.conditional_reads` at the component catalog, which both `direct` implementation and `code-review` then receive.
Keep frontend type, lint, unit, and build checks on `scope: static`, so that a pure frontend diff skips the Python test lock.
Review visual polish once in a live browser across an assembled batch rather than pausing every screen feature.
