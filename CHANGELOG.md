# ADLC changelog

The changes of each ADLC release, newest first.
Read the entry of each release between the pinned one and the new one before you upgrade, and do its "Action needed" steps in the upgrade commit.
[ADLC setup](https://github.com/PowerInside-Lab/adlc/blob/main/docs/ADLC%20-%20setup.md#upgrade-adlc) states the upgrade procedure.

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
