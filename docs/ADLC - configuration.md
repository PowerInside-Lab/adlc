# ADLC configuration

*Last updated: 2026-12-06*

This document states how to configure ADLC for a repository: `.adlc/config.yml`, `.adlc/test-map.yml`, the stage rules in `.adlc/rules/`, and the templates in `.adlc/templates/`.
[ADLC setup](ADLC%20-%20setup.md) states how to install ADLC and how to upgrade it.

`adlc init` writes a starter `config.yml` and a starter `test-map.yml` when the files do not exist.
The starter files are valid, but they select no tests: edit them before the first feature.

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
- An empty file is an error; a file with only `version: 1` gives the defaults.
  A missing `config.yml` gives the defaults, and a missing `test-map.yml` gives an empty map.
- Each path is relative to the repository root: no leading `/`, no `..`, no `\`.
  ADLC does not check that a path exists.
- In `paths` of a check, in `static_check_files`, and in `brief.conditional_reads`, an entry that ends with `/` matches a directory and everything below it; any other entry matches one file.
- In the trees of `test-map.yml`, an entry matches as a string prefix.
  End a directory entry with `/`, so that `backend/` does not also match `backend-tools/`.
- ADLC counts a change to either file as a change to ADLC code, not to the application.

## A first configuration

This example is for a Python repository with the application under `app/`, the tests under `tests/`, `ruff` as the linter, and `uv` as the package manager.

`.adlc/config.yml`:

```yaml
version: 1

paths:
  features_dir: docs/features
  archive_dir: docs/features/archive
  decisions_dir: docs/decisions

linear:
  team: PROJ

checks:
  commands:
    - name: lint
      command: [uv, run, ruff, check, app, tests]
      paths:
        - app/
        - tests/
        - pyproject.toml
  pytest:
    unit:
      python: .venv/bin/python
      config_file: pyproject.toml
      prerequisite: [uv, sync, --quiet]

pytest_direct_opt_ins:
  markers:
    - slow

regression:
  runner_script: scripts/full-test-run.sh
  log_directory: myproject-regression-logs
```

`.adlc/test-map.yml`:

```yaml
version: 1

source_trees:
  - app/
  - tests/
test_trees:
  - tests/
reach_source_trees:
  - app/

always_full:
  - pyproject.toml
  - uv.lock
  - tests/conftest.py

safe_trees:
  - docs/
  - .adlc/
  - .agents/
  - .claude/
  - .codex/
safe_root_files:
  - README.md
  - AGENTS.md
  - orca.yaml
  - .gitignore
  - adlc
reverse_map:
  docs/: []
  README.md: []

static_check_files:
  - pyproject.toml
static_check_python_trees:
  - app/
  - tests/

adlc_code_trees:
  - .adlc/
  - .agents/skills/adlc/
adlc_record_trees:
  - docs/features/
  - docs/decisions/
adlc_code_files:
  - AGENTS.md
  - adlc
```

Replace the paths, the team key, and the commands with the values of the repository.
The sections below state what each key does.

## `.adlc/config.yml`

### `paths`

| Key | Default | What it does |
| --- | --- | --- |
| `features_dir` | `docs/features` | The directory of the active feature workspaces. |
| `archive_dir` | `<features_dir>/archive` | The directory to which `./adlc archive` moves closed workspaces. |
| `decisions_dir` | none | The directory of the decision log. When it is set, `./adlc validate` refuses two decisions with the same number, and a merge from the default branch renumbers a decision that `main` took. |
| `specifications` | `[]` | The authoritative specifications of the product, as text that the document path contains. Agents check product behavior against them, and a change to one of them is a behavior amendment that the operator approves. |
| `agent_instructions` | `[AGENTS.md]` | The instruction files of the repository. ADLC uses this value only in its references. |

### `linear`

All keys are optional.
Without `linear`, ADLC works without Linear.
[Connect Linear](ADLC%20-%20setup.md#connect-linear) states the Orca part of the connection.

| Key | Default | What it does |
| --- | --- | --- |
| `team` | `""` | The team key for new issues. When it is empty, ADLC uses the one team that Orca connects. |
| `project_id` | none | The default project for new issues and follow-ups. When you set it, the value must not be empty: delete the key to have no project. |
| `area_projects` | `{}` | A project for each area; it overrides `project_id`. |
| `suite_projects` | `{}` | A project for each test suite (`unit`, `integration`) for the issues that own flaky tests. |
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
| `prerequisite_env` | `{}` | Environment variables for the prerequisite only. `{root}` in a value becomes the absolute repository root. |
| `defer_on_missing_prerequisite` | `false` | When a prerequisite or a condition below is not met, the check is `deferred` instead of failed. |
| `require_primary_checkout` | `false` | A condition: the check runs only in the primary checkout, not in a feature worktree. |
| `required_urls` | `[]` | A condition: each `http(s)` URL must answer with a 2xx status within 10 seconds. |
| `required_env` | `[]` | A condition: each variable must be set and not empty. |
| `redact_output` | `false` | The record keeps the exit code and the counts, but not the output. Use it for a check whose output can contain secrets. |
| `results_json` | none | A file with `{"cases": [{"status": ...}]}` that the command writes; ADLC deletes it before the run and reads the counts from it. |

`require_primary_checkout`, `required_urls`, and `required_env` apply only together with `defer_on_missing_prerequisite: true`.
Without it, ADLC ignores them.
`{root}` is not replaced in `command`; use a path relative to the repository root.

### `checks.pytest`

A map from the suite name to its settings.
The suite names are `unit` and `integration`: `test-map.yml` `integration_tree` decides which test modules belong to `integration`, and all other test modules belong to `unit`.

| Field | Default | What it does |
| --- | --- | --- |
| `python` | `.venv/bin/python` | The interpreter that runs pytest for the suite. It must exist. |
| `config_file` | `""` | The pytest configuration file, which ADLC passes as `-c <file>`. |
| `ignore_paths` | `[]` | One `--ignore=<path>` for each entry. |
| `prerequisite`, `prerequisite_env` | none | As for `checks.commands`. |
| `readiness_command` | none | A command that must succeed before the suite starts, for example a database connection test. The token `{python}` becomes the suite interpreter. |
| `readiness_hint` | `""` | The text that ADLC shows when the readiness command fails, for example how to start the database. |
| `env` | `{}` | Environment variables for pytest. `{root}` is not replaced here. |

`./adlc verify` starts pytest with the ADLC plugin (`-p adlc_pytest_plugin`); the pytest configuration of the repository needs no change for it.

### Other keys

| Key | Default | What it does |
| --- | --- | --- |
| `pytest_direct_opt_ins` | none | `env_vars`, `markers`, and `paths` that allow a direct `pytest` run in an agent session of an open stage. Without a match, the ADLC plugin sends the run to `./adlc verify --debug`. Opt-in tiers, such as `slow`, belong here. |
| `prediction` | `""` | The backend that predicts the tests of a change: `claude-code`, `jev`, or `off`. With `""`, ADLC uses `claude-code` when `claude` is on `PATH`. |
| `operator_note.required_lines` | `[]` | Lines that the operator note of each feature must contain, for example `"Migration impact:"`. |
| `brief.conditional_reads` | `[]` | Extra reading for the `implement` stage: when a phase names a file under `paths`, the brief names the `skill` file and the related rows of `catalog`. |
| `provenance_exclusions` | `[]` | Text sections, between `start` and `end`, in which `./adlc archive` does not rewrite links. |
| `spending.stop_file` | none | A file that ADLC writes during a paid run and deletes after it, so that the stack of the repository can stop paid calls. |
| `browser` | off | `true` lets the coordinator retain a browser page for a feature (`./adlc orca browser`). |
| `regression.runner_script` and `regression.log_directory` | none | The full test run after a merge. ADLC runs the script, as it is at the merged commit, with `bash` in the primary checkout and the commit as its argument, and writes the log to `<parent of the primary checkout>/<log_directory>/`. Without both keys, no full run starts. |
| `regression.batch_features` | `30` | The number of merges after which ADLC reminds the operator to run the full test run. |
| `regression.evening_hour` | `23` | The hour (America/Toronto) from which the reminder is due when the last full run was on an earlier day. |

## `.adlc/test-map.yml`

The test map tells ADLC which tests a change needs before the merge.
ADLC selects the test modules that read a changed file, and leaves the full suite to the full test run after the merge (`regression`).
With an empty test map, ADLC selects no application test before the merge; only the full run tests the change.

### Source and test trees

| Key | What it does |
| --- | --- |
| `source_trees` | The trees that ADLC searches for the modules that import or name a changed file. Put the test trees here too: a test module outside `source_trees` is not found as a reader. |
| `test_trees` | The trees of the test modules (`test_*.py`). These modules are the candidates of the selection and the set of `--full`. |
| `integration_tree` | The tree of the `integration` suite; the other test modules form the `unit` suite. Empty: no integration suite. |
| `excluded_test_trees` | Opt-in test tiers that ADLC never selects, for example paid acceptance tests. |
| `reach_source_trees` | The trees for which the ADLC pytest plugin records which test module reaches which file. The plugin records only when pytest runs with `ADLC_REACH_RECORD=1`; run your full suite so, for example in a `make` target, to build `.adlc-cache/reach.json`. |

### Readers and whole-suite inputs

| Key | What it does |
| --- | --- |
| `always_full` | Inputs that every test reads, such as `pyproject.toml`, the lock file of the dependencies, and the root `conftest.py`. A change to one of them defers the whole suite to the full run. |
| `reverse_map` | The test modules that read a file, for a file that no import shows, such as a `Makefile`, a Dockerfile, or a script that a test runs. The most specific entry applies. `[]` states that no test reads the file. |
| `declared_reader_files` | Files that only their `reverse_map` readers read, in both suites. |
| `mention_only_root_file_references` | `[module, path]` pairs: the module names the path but does not read it. |
| `schema_trees` | For an ORM project: `migrations`, `models`, and `repositories` let a changed migration or model select the tests that read its tables; `migration_check` names an integration module that runs at each migration change. |

### Safe files and static checks

| Key | What it does |
| --- | --- |
| `safe_trees`, `safe_root_files` | Trees and files that no integration test reads, such as documentation and agent configuration. A change to them selects no integration test. |
| `static_check_files`, `static_check_python_trees` | Files and Python trees that a check of `checks.commands` reads. A change to them keeps the checks current. |

### ADLC files of the repository

| Key | What it does |
| --- | --- |
| `adlc_code_trees`, `adlc_code_files` | The ADLC files of the repository: `.adlc/`, `.agents/skills/adlc/`, `AGENTS.md`, and `adlc`. A change to them runs no application test unless `reverse_map` names a reader. |
| `adlc_record_trees` | The feature records and the decision log. A change to them runs no test and keeps the earlier test results valid. |

### Delivery extras

| Key | What it does |
| --- | --- |
| `smoke.application` | Unit test modules that every delivery check runs for an application change. Each must be a unit test module of the repository. |
| `source_audits.all` | Test cases (`module::test`) that every delivery check runs, without their whole modules. |
| `package_scans` | Advanced: a kept result of a test stays valid only while the Python files under the listed trees do not change. |

`adlc_test_suite`, `smoke.adlc`, and `source_audits.adlc` apply only to the repository that develops ADLC itself.
Leave them empty.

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
   It reads all of `config.yml` and refuses an error in it.
   It does not read `test-map.yml`.
2. Start a small feature.
   Its first record save and its first `./adlc verify` read `test-map.yml`, and an error in the test map stops them with the key and the reason.
3. Commit `.adlc/config.yml`, `.adlc/test-map.yml`, `.adlc/rules/`, and `.adlc/templates/`.
