# ADLC setup

*Last updated: 2026-12-06*

This document states the one-time setup of a repository and a workstation for the Agent-Driven Development Lifecycle (ADLC), and how to upgrade ADLC later.
Do the setup steps once for each repository and once for each machine.
After the setup, the Product Owner works only in plain language, as the [ADLC guide](ADLC%20-%20guide.md) describes.
[ADLC in Orca](ADLC%20-%20Orca.md) states how features run in Orca after the setup.

The [README](../README.md) lists the supported operating systems, tools, and versions.

**Contents**

- [Install ADLC in a repository](#install-adlc-in-a-repository)
- [Configure the repository](#configure-the-repository)
- [Configure the Orca worktree scripts](#configure-the-orca-worktree-scripts)
- [Configure Orca](#configure-orca)
- [Connect Linear](#connect-linear)
- [Install the agent harnesses](#install-the-agent-harnesses)
- [Harness hooks](#harness-hooks)
- [Codex dialog settings](#codex-dialog-settings)
- [Allow ADLC commands in manual Codex sessions](#allow-adlc-commands-in-manual-codex-sessions)
- [Set the feature budget](#set-the-feature-budget)
- [Verify the setup](#verify-the-setup)
- [Upgrade ADLC](#upgrade-adlc)

---

## Install ADLC in a repository

1. Open the [latest release](https://github.com/PowerInside-Lab/adlc/releases/latest).
   Its README states the `adlc init` command with three values of that release: the wheel URL, the requirements URL, and the SHA-256 digest of the requirements file.
   The digest is also in the `SHA256SUMS` file of the release.
2. Start on an up-to-date default branch with no uncommitted changes, and run the command from the root of the repository:

   ```sh
   uvx --from https://github.com/PowerInside-Lab/adlc/releases/download/v<version>/adlc-<version>-py3-none-any.whl \
     adlc init \
     --requirements-url https://github.com/PowerInside-Lab/adlc/releases/download/v<version>/adlc-<version>-requirements.txt \
     --requirements-sha256 <sha256>
   ```

   The command downloads the requirements file, compares its digest, installs the release, and writes the files below.
   It reads the version from the release, and records it in `.adlc/lock`.
3. Edit `.adlc/config.yml` and `.adlc/test-map.yml` ([Configure the repository](#configure-the-repository)).
4. Run `./adlc validate`; it must exit `0`.
5. Commit the files and push the default branch.
   Each feature worktree that starts from the default branch then uses the same release.

`adlc init` writes these files:

| File | Purpose | Commit it? |
| --- | --- | --- |
| `adlc` and `.adlc/bootstrap.py` | The wrapper that every agent and person runs as `./adlc`; it installs the pinned release on first use. | Yes |
| `.adlc/lock` | The pinned release: its version, the requirements URL, and its SHA-256 digest. | Yes |
| `.adlc/config.yml` | Repository paths, checks, the Linear team, and the full test run. `adlc init` keeps an existing file. | Yes |
| `.adlc/test-map.yml` | The map from changed files to the tests that a change selects. `adlc init` keeps an existing file. | Yes |
| `.agents/skills/adlc/SKILL.md` and `.claude/skills/adlc/SKILL.md` | 12-line stubs that point each harness to the installed skill. | Yes |
| `.claude/settings.json`, `.claude/adlc-coordinator.settings.json`, `.codex/adlc-worker.hooks.json`, `.codex/adlc-coordinator.hooks.json` | Harness hooks ([Harness hooks](#harness-hooks)). `adlc init` keeps the settings that are not ADLC hooks. | Yes |
| `.adlc/local/` | The installed release, the skill, its references, and templates. | No; `adlc init` adds it to `.gitignore`. |

The repository code contains no ADLC code; the release lives only in `.adlc/local/` and in the user state directory (`~/.local/state/adlc/envs/`), which all checkouts of the machine share.

These commands keep a checkout current:

- `./adlc sync` installs the pinned release into `.adlc/local/` again, for example after a new clone or after `.adlc/lock` changes.
- `./adlc validate` checks the configuration and every feature record.
- `./adlc upgrade` pins a later release ([Upgrade ADLC](#upgrade-adlc)).

## Configure the repository

[ADLC configuration](ADLC%20-%20configuration.md) states each key of `.adlc/config.yml` and `.adlc/test-map.yml`, with a first configuration to copy.
Before the first feature, set at least:

- `paths`: where the feature workspaces and the decision log live.
- `checks.commands`: the linters, type checkers, and builds that `./adlc verify` runs.
- `checks.pytest`: the interpreter and the prerequisite of each test suite.
- `test-map.yml` `source_trees`, `test_trees`, `always_full`, and `safe_trees`: without them, ADLC selects no test before a merge.
- `regression`: the script of the full test run after a merge.
- `linear.team`, when you use Linear.

Put the project rules of a stage in `.adlc/rules/<stage>.md`, and the facts that every agent needs, such as the test commands, in `AGENTS.md`.

## Configure the Orca worktree scripts

Orca runs two repository scripts from `orca.yaml` in the repository root:

- The **setup** script runs in each new worktree before the agent starts.
  It prepares the worktree's own environment and runs `./adlc worktree setup`.
- The **archive** script runs in a worktree before Orca removes it.
  It runs `./adlc worktree archive`, which releases the browser page that ADLC retained for the feature.

Example `orca.yaml` for a Python repository that uses `uv`:

```yaml
scripts:
  setup: |
    set -euo pipefail
    uv sync --quiet
    if [ -f "$ORCA_WORKTREE_PATH/.adlc/lock" ]; then
      "$ORCA_WORKTREE_PATH/adlc" worktree setup
    fi

  archive: |
    set -euo pipefail
    cd "$ORCA_WORKTREE_PATH"
    branch="$(git branch --show-current)"
    if [ -f "$ORCA_WORKTREE_PATH/.adlc/bootstrap.py" ] && [ -f "$ORCA_WORKTREE_PATH/.adlc/lock" ]; then
      "$ORCA_WORKTREE_PATH/adlc" worktree archive
    fi
    if [ -n "$branch" ] && [ "$branch" != main ]; then
      remote="$(git ls-remote --heads origin "$branch")"
      if [ -n "$remote" ]; then
        git fetch --quiet origin main "$branch"
        if git merge-base --is-ancestor "origin/$branch" origin/main; then
          git push --quiet origin --delete "$branch"
        fi
      fi
    fi

setupAgentStartupPolicy: wait-for-setup
```

Rules for `orca.yaml`:

- Orca reads `orca.yaml` from the working tree of the primary checkout.
  A version that exists only on a feature branch does not apply, because the primary checkout stays on `main`.
- A parse error in `orca.yaml` makes Orca discard the whole file without a message.
  Test a change with a throwaway worktree.
- `setupAgentStartupPolicy: wait-for-setup` starts the agent only after the setup script finishes.
- To copy gitignored files, such as a local `.env`, into each new worktree, list their literal paths in `.worktreeinclude`.
  Orca skips globs.

## Configure Orca

Do these steps once in the Orca desktop app on each machine.
Settings has a search box; type the bold label to find each setting.

1. **Workspace Directory** (Settings → General, section Workspace).
   Set an absolute directory outside every checkout, for example `~/orca/workspaces`, and keep **Nest Workspaces** on.
   A relative value creates worktrees inside the primary checkout.
   These worktrees then change `git status` and the tree hash that `./adlc verify` computes, so ADLC cannot reuse a verification result.
2. **Branch Prefix** (Settings → Git).
   Select the no-prefix option (None), and turn **auto-rename branch from work** off.
   A worktree named `<slug>` then starts on the branch `<slug>`, which is the only branch of the feature.
   A renamed branch breaks the feature record.
   The setting applies to every repository.
3. **Ask Before Deleting Workspaces** (Settings → General, section Workspace).
   Turn it on.
   A workspace deletion removes the worktree and its branch.
4. **Base ref.**
   Keep the repository base ref at `origin/main` and turn on **refresh local base ref on worktree create**.
   A new worktree then starts at the current head of the default branch, which `./adlc begin specification` records as `base_commit`.
5. **Repository hooks.**
   In Settings, select the repository under **Projects**, then find **Worktree Hooks → Setup Script**.
   Use the script that Orca shows from `orca.yaml`, and leave **Add local script** unused.
6. **Agent session history.**
   Turn it on in Settings, and check it with `orca search --index-status --json`.
   Agents then find earlier turns, commands, and tool output with `orca search "<phrase>" --json`.
7. **Orca skills.**
   Run `orca skills install --all --agent claude-code,codex`, and confirm the result with `orca skills installed`.
   Run `orca skills update --all` after each Orca upgrade, because each skill matches the version of its CLI.

## Connect Linear

Linear is optional.
Orca holds the Linear credential; ADLC never holds a Linear token.

1. Connect Linear in Orca (**Settings → Integrations → Linear**) and select the workspace.
2. Set `linear.team` in `.adlc/config.yml` to the team key.
3. Check the team states with `orca linear team states --team <key> --json`.
   ADLC moves an issue to the one `started` state of the team at the feature start, and to the one `completed` state after the merge.
   When the team has more than one state of a type, set `linear.started_state` and `linear.completed_state`.
4. Optional: set `linear.project_id`, `linear.areas`, and `linear.kinds` so that ADLC files new issues in one project and fills in the labels.

To link an existing feature that has no issue, ask an agent *"link ADLC feature `<slug>` to Linear issue PROJ-123"*.
To check the link, run `./adlc status <slug>` in the feature worktree; it shows `Linear: linked (<url>)`.
[Linear through Orca](../src/adlc/resources/references/linear.md) owns all Linear reads, writes, and security rules.

## Install the agent harnesses

Install each harness that the model policy uses, start it once, and sign in:

- **Claude Code** (`claude`) and **Codex** (`codex`) are the build harnesses; ADLC rotates authors between them.
- **Antigravity** (`agy`) and **Grok** (`grok`) are optional; they add cross-provider critics.

Confirm that each command is available in a new shell.
The [model policy](../src/adlc/resources/references/model-policy.yml) selects the harness, the model, and the effort for each stage.

## Harness hooks

ADLC uses harness hooks to check operator questions, record answers and events, protect the feature records, and validate them at the end of a turn.
`adlc init` writes the hook files; do not edit the ADLC entries by hand.

- **Claude Code** loads the hooks from `.claude/settings.json` in every session in the checkout, also in a stage worker.
  The coordinator also loads `.claude/adlc-coordinator.settings.json`.
- **Codex** has no project hook file `.codex/hooks.json`, because Codex stops at "Hooks need review" for an untrusted project hook file.
  Instead, ADLC passes the hook file to each Codex session that it starts: `.codex/adlc-coordinator.hooks.json` for the coordinator, and `.codex/adlc-worker.hooks.json` for a stage worker at launch and at resume.
  For these sessions ADLC passes `--dangerously-bypass-hook-trust` and `-c features.hooks=true`.
  The trust bypass applies to every enabled hook that Codex finds for that session, also to your own hooks in `~/.codex/hooks.json`.
  A manual Codex session loads no repository hook and keeps the trust that you gave your own hooks.

A running session keeps the hooks that it loaded at start.
After a change of the hook files, start a new session.

## Codex dialog settings

Codex closes its `request_user_input` form after 120 seconds with an empty answer outside Plan mode ([openai/codex#28969](https://github.com/openai/codex/issues/28969)).
ADLC therefore turns that form off, and a Codex worker asks its question as the final message of its turn.
You answer in its input line.

The model policy passes the two required settings with `-c` to each Codex session that ADLC starts.
For a manual Codex session, pass them yourself:

```bash
codex -c features.default_mode_request_user_input=false -c include_collaboration_mode_instructions=false
codex resume <session-id> -c features.default_mode_request_user_input=false -c include_collaboration_mode_instructions=false
```

- `features.default_mode_request_user_input=false` keeps the form unavailable in Default mode, so the agent asks in text, which has no time limit.
- `include_collaboration_mode_instructions=false` removes the built-in `<collaboration_mode>` instruction block, which limits the form to optional questions and forbids permission requests.

You can also keep the two values as user defaults in `~/.codex/config.toml` (or `$CODEX_HOME/config.toml`).
Merge the keys into the file; do not replace it, and do not add a second `[features]` section:

```toml
# Top level, before any [section].
include_collaboration_mode_instructions = false

[features]
default_mode_request_user_input = false
```

These user defaults also apply to Codex sessions outside ADLC.

Check the settings without a model call:

```bash
codex -c features.default_mode_request_user_input=false -c include_collaboration_mode_instructions=false features list | awk '$1 == "default_mode_request_user_input" {print}'
codex -c features.default_mode_request_user_input=false -c include_collaboration_mode_instructions=false debug prompt-input | jq '[.. | objects | .text? | select(type == "string") | select(startswith("<collaboration_mode>"))] | length'
```

The first command must report `false`, and the second must print `0`.
Check again after each Codex upgrade.

These settings grant no approval.
ADLC still decides which questions need an answer and which answers authorize an action.

## Allow ADLC commands in manual Codex sessions

Sessions that ADLC starts bypass the Codex sandbox.
A manual sandboxed Codex session asks for approval before each `./adlc` command unless a rule allows it.
To allow `./adlc` with any arguments, create `~/.codex/rules/adlc.rules`, or commit the same rule as `.codex/rules/adlc.rules` in the repository:

```python
prefix_rule(pattern=["./adlc"], decision="allow")
```

Restart Codex to load the rule, and check it without an ADLC command:

```bash
codex execpolicy check --rules ~/.codex/rules/adlc.rules -- ./adlc status example-feature
```

The output must contain `"decision":"allow"`.
The rule matches only the literal prefix `./adlc`.
ADLC approval stops, such as the merge approval, still apply.

## Set the feature budget

Each feature has a budget for metered runs: runs that spend paid provider calls.
The default is USD 50.
To change it on a machine, write `$XDG_CONFIG_HOME/adlc/budget.toml` (`~/.config/adlc/budget.toml` when `XDG_CONFIG_HOME` is not set):

```toml
feature_budget_usd = 50.00
```

ADLC reads the file at each start of a metered run; no restart is necessary.
An invalid or unreadable file refuses the start.
Zero is a valid limit.

## Verify the setup

1. Run `./adlc validate` in the primary checkout; it must exit `0`.
2. Ask an agent in Orca *"start ADLC feature: <a small change>"*.
3. Confirm that Orca creates a worktree on the branch `<slug>`, runs the setup script, and opens a coordinator.
4. Confirm that `./adlc status <slug>` in the feature worktree shows the feature and, with Linear, the linked issue.

## Upgrade ADLC

ADLC releases are immutable: a fix ships as the next version, and `.adlc/lock` pins one version for each branch.
A feature branch keeps the release of its own `.adlc/lock` until it takes the default branch.

### Pin a later release on the default branch

1. Open the release on the [releases page](https://github.com/PowerInside-Lab/adlc/releases), and read its notes.
   Its README states the `./adlc upgrade` command with the requirements URL and its SHA-256 digest.
2. In the primary checkout, on an up-to-date default branch with no uncommitted changes, run:

   ```sh
   ./adlc upgrade \
     --requirements-url https://github.com/PowerInside-Lab/adlc/releases/download/v<version>/adlc-<version>-requirements.txt \
     --requirements-sha256 <sha256> \
     --update-hooks
   ```

   The command builds and verifies the new release before it changes a file; when the build fails, the checkout stays unchanged.
   Then it rewrites `adlc`, `.adlc/bootstrap.py`, `.adlc/lock`, and the skill stubs, and synchronizes `.adlc/local/`.
   `--update-hooks` also rewrites the ADLC harness hooks of the release; without it, the hook files of an earlier release stay, and a hook that the new release added is missing.
   `.claude/settings.json` keeps its settings that are not ADLC hooks.
3. Check the result:

   ```sh
   head -1 .adlc/lock   # version=<version>
   ./adlc validate
   git status --short
   ```

4. Commit the changed files, for example `chore(adlc): pin ADLC v<version>`, and push the default branch.

Do not edit `.adlc/lock` by hand: the wrapper refuses a lock whose digests do not match the wrapper files.
`.adlc/config.yml` and `.adlc/test-map.yml` do not change at an upgrade.
When a release note names a new or changed key, edit the file in the same commit.

Up to version 0.1.1, `./adlc upgrade` did not read the version from the release.
When you upgrade from one of these versions, `.adlc/lock` shows the old version after the first run; run the same command a second time to record the new version.

### Move running features to the new release

A feature worktree uses the release of its own branch.
Each new feature that starts from the updated default branch uses the new release.
To move a running feature, give its coordinator this text:

```text
ADLC v<version> is now pinned in .adlc/lock on origin/main.
Move this feature to it at the next point where no worker runs: after you accept a completion and before the next launch.
Do not stop or interrupt a running worker for this.
1. git fetch origin && git merge --no-edit origin/main
2. ./adlc sync
3. head -1 .adlc/lock must print version=<version>.
If the merge has a conflict, abort it with `git merge --abort` and report the conflicting paths to me.
Resolve no conflicts yourself.
Then continue the feature as usual.
```

While a stage holds the feature, `./adlc sync` stages the new release and changes to it at the next stage boundary.
A running harness session keeps the hooks that it loaded at its start; the next session of the feature loads the new hooks.

### Return to an earlier release

Revert the commit that pinned the release with `git revert <commit>`, push the default branch, and run `./adlc sync`.
The revert restores `.adlc/lock`, the wrapper, and the hooks of the earlier release together; the earlier release stays available on the releases page.
