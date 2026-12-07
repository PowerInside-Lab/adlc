# ADLC setup

*Last updated: 2026-12-06*

This document states the one-time setup of a repository and a workstation for the Agent-Driven Development Lifecycle (ADLC).
Do these steps once for each repository and once for each machine.
After the setup, the Product Owner works only in plain language, as the [ADLC guide](ADLC%20-%20guide.md) describes.
[ADLC in Orca](ADLC%20-%20Orca.md) states how features run in Orca after the setup.

The [README](../README.md) lists the supported operating systems, tools, and versions.

**Contents**

- [Install ADLC in a repository](#install-adlc-in-a-repository)
- [Configure the Orca worktree scripts](#configure-the-orca-worktree-scripts)
- [Configure Orca](#configure-orca)
- [Connect Linear](#connect-linear)
- [Install the agent harnesses](#install-the-agent-harnesses)
- [Harness hooks](#harness-hooks)
- [Codex dialog settings](#codex-dialog-settings)
- [Allow ADLC commands in manual Codex sessions](#allow-adlc-commands-in-manual-codex-sessions)
- [Set the feature budget](#set-the-feature-budget)
- [Verify the setup](#verify-the-setup)

---

## Install ADLC in a repository

Run `adlc init` once from the root of the repository with the command in the Quick Start section of the [README](../README.md).
The command writes these files:

| File | Purpose | Commit it? |
| --- | --- | --- |
| `adlc` and `.adlc/bootstrap.py` | The wrapper that every agent and person runs as `./adlc`; it installs the pinned release on first use. | Yes |
| `.adlc/lock` | The pinned release: the requirements URL and its SHA-256 digest. | Yes |
| `.adlc/config.yml` | Repository paths, checks, Linear team, and regression settings. | Yes |
| `.adlc/test-map.yml` | The map from changed files to the test suites that a change selects. | Yes |
| `.agents/skills/adlc/SKILL.md` and `.claude/skills/adlc/SKILL.md` | 12-line stubs that point each harness to the installed skill. | Yes |
| `.claude/settings.json`, `.claude/adlc-coordinator.settings.json`, `.codex/adlc-worker.hooks.json`, `.codex/adlc-coordinator.hooks.json` | Harness hooks ([Harness hooks](#harness-hooks)). `adlc init` keeps the settings that are not ADLC hooks. | Yes |
| `.adlc/local/` | The installed release, the skill, its references, and templates. | No; `adlc init` adds it to `.gitignore`. |

Put repository-specific stage rules in `.adlc/rules/`.
The repository code contains no ADLC code; the release lives only in `.adlc/local/`.

After the first commit, these commands keep a checkout current:

- `./adlc sync` installs the pinned release into `.adlc/local/` again, for example after a new clone or after `.adlc/lock` changes.
- `./adlc validate` checks the configuration and every feature record.
- `./adlc upgrade --requirements-url <url> --requirements-sha256 <sha256>` pins a later release; commit the changed `.adlc/lock`.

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
