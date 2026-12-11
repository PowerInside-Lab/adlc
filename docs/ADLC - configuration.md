# ADLC configuration

*Last updated: 2026-12-08*

This document states how to configure ADLC for a repository: `.adlc/config.yml`, `.adlc/test-map.yml`, the stage rules in `.adlc/rules/`, and the templates in `.adlc/templates/`.
[ADLC setup](ADLC%20-%20setup.md) states how to install ADLC and how to upgrade it.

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
- In `paths` of a check and in `brief.conditional_reads`, an entry that ends with `/` matches a directory and everything below it; any other entry matches one file.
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
Quota cutoffs are not repository configuration: set them per machine with `./adlc quota cutoff` ([ADLC guide](ADLC%20-%20guide.md#models-harnesses-and-critics)).
Missing readings remain unknown.
A preference can substitute a supported model and effort on its harness; it cannot override an explicit feature restriction or a saved owner.
Optional delegation is omitted before sacrificing an independent critic provider.
Startup reports provisional roles, quota windows, and active counts; child launch refreshes them and uses actual declared complexity and contributing providers.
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
[Connect Linear](ADLC%20-%20setup.md#connect-linear) states the Orca part of the connection.

| Key | Default | What it does |
| --- | --- | --- |
| `team` | `""` | The team key for new issues. When it is empty, ADLC uses the one team that Orca connects. |
| `project_id` | none | The default project for new issues and follow-ups. An empty value is no project. |
| `started_state`, `completed_state` | `""` | The state names, when the team has more than one state of the `started` or `completed` type. |
| `areas`, `kinds` | `[]` | The allowed values of `--area` and `--kind`, and the labels that ADLC sets. An empty list allows any value. |
| `flaky_labels` | `[]` | The labels of a new issue that owns a flaky test. |

### `checks.commands`

Each item is a command that `./adlc verify` runs, for example a linter, a type checker, or a frontend build.
ADLC runs `command` as a list of arguments from the repository root, without a shell.

| Field | Default | What it does |
| --- | --- | --- |
| `name` | required | A unique name, which the verification record shows. |
| `command` | required | The command as a list of strings. |
| `paths` | `[]` | The check runs only when a changed path matches. An empty list runs the check for every change. `--full` runs every check. |
| `exclude_paths` | `[]` | Changed paths that do not start the check. |
| `scope` | `static` | `static`: the check runs at each `./adlc verify`. `final`: the check runs only in the final and delivery checks, after the tests. |
| `prerequisite` | none | A command that runs once before the checks, for example `[uv, sync, --quiet]`. When it fails, the verification fails. |
| `requires` | `{}` | Execution conditions: `{primary_checkout: true, urls: [...], env: [...]}`. Missing conditions defer this check. |
| `redact_output` | `false` | The record keeps the exit code and the counts, but not the output. Use it for a check whose output can contain secrets. |
| `results_json` | none | A file with `{"cases": [{"status": ...}]}` that the command writes; ADLC deletes it before the run and reads the counts from it. |

A `requires` block has optional `primary_checkout` (boolean), `urls` (HTTP(S) URLs), and `env` (nonempty environment variable names).
ADLC defers the check when a declared condition is missing, without a separate defer switch.
A failing prerequisite remains a failure.
Prerequisites receive `VIRTUAL_ENV` for the applicable repository or suite environment without a separate prerequisite environment map.
`{root}` is not replaced in `command`; use a path relative to the repository root.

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

`./adlc verify` starts pytest with the ADLC plugin (`-p adlc_pytest_plugin`); the pytest configuration of the repository needs no change for it.

### Other keys

| Key | Default | What it does |
| --- | --- | --- |
| `pytest_direct_opt_ins` | none | `env_vars`, `markers`, and `paths` that allow a direct `pytest` run in an agent session of an open stage. Without a match, the ADLC plugin sends the run to `./adlc verify --debug`. The built-in `slow` opt-in needs no repeated declaration; add only project-specific opt-ins. |
| `operator_note.required_lines` | `[]` | Lines that the operator note of each feature must contain, for example `"Migration impact:"`. |
| `brief.conditional_reads` | `[]` | Extra reading for `implement` and `code-review`: each entry sets `paths` and `skill`, plus optional `catalog`, `owner_table_prefix` (trimmed before owner matching), and `reason`; matching assigned plan-phase paths — or changed branch paths and `spec.md` backtick paths when no plan phases exist — emit `skill` and matching `catalog` rows. |
| `provenance_exclusions` | `[]` | Each entry has `paths`, `start`, `end`, and `reason`. In those files, `./adlc archive` does not rewrite links between the `start` and `end` markers. |
| `spending.stop_file` | none | A file that ADLC writes during a paid run and deletes after it, so that the stack of the repository can stop paid calls. |
| `browser` | `false` | `true` lets the coordinator retain a browser page for a feature (`./adlc orca browser`). |
| `coordinator` | none | The coordinator of the project's features: `tool`, and optional `model` and `effort`, for example `{tool: codex, model: gpt-6.1-sol, effort: medium}`. A feature's own choice (`./adlc runners <slug> --coordinator TOOL`) wins over it, and it wins over the model policy's `coordinator` list, also when its harness is at the quota cutoff. A feature reads it from its own worktree, so a change reaches an open feature when the feature's branch holds it. `./adlc validate` refuses a harness without a coordinator launch, and a model or an effort that the harness does not list. |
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
| `reverse_map` | Readers of a path that imports cannot establish. Values are a reader list or `{readers: [...], declared_only: true}`; the mark makes that entry authoritative. The most specific entry owns both readers and mark. `[]` declares no readers. |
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
| `smoke.application` | Unit test modules added to application delivery checks, except the Python-independent path class below. Each must be a unit test module of the repository. |
| `source_audits.all` | Test cases (`module::test`) added to delivery checks, without their whole modules, except the Python-independent path class below. |

A resolved change confined to configured safe trees or safe root files, outside Python source/test trees and `always_full`, can keep an empty Python selection.
An empty reverse-map declaration and a complete source search with no Python readers establish this exception; an unknown reader result does not.
The derived debug and delivery runs then omit unrelated smoke, global audit, and missing-map additions.
Explicit cases, supplied or qualified readers, and required prior failures still run.
With no prepared pytest work and no applicable final command check, the run skips the shared test lock.
Matching static commands still run without that lock; final commands retain admission, and failed required commands still fail verification.
Delivery evidence recomputes the exception from current selection facts and accepts no fabricated passing cases.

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
2. Start a small feature, and read the tests that its first `./adlc verify` selects.
3. Commit `.adlc/config.yml`, `.adlc/test-map.yml`, `.adlc/rules/`, and `.adlc/templates/`.

## Runtime reach recording

After editing the test map, run `./adlc sync` to refresh the installed plugin's local source inputs.
Then run the repository's full eligible test command with `ADLC_REACH_RECORD=1` and the installed ADLC pytest plugin.
`source_trees` supplies the application coverage inputs.
The agent merges the recorded shards with the installed release's `adlc.reach.merge_shards` reader, as the [setup procedure](../src/adlc/resources/references/setup.md#draft-the-repository-configuration) states.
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
