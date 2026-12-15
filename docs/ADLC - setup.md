# ADLC setup

*Last updated: 2026-12-08*

Ask an agent to install and configure ADLC for your repository.
The agent discovers the repository settings, runs the checks, and shows the actual configuration for your approval before committing it or starting the first feature.
You make the remaining choices and complete sign-in and app settings.
The [README](../README.md) lists supported tools and versions.
The bundled [agent setup procedure](../src/adlc/resources/references/setup.md) owns discovery and execution.

## Prepare the workstation

Install the harnesses required by the [model policy](../src/adlc/resources/references/model-policy.yml), start them, and sign in.
Codex, Claude Code, and Antigravity provide automatic authors and critics; Grok supplies headless reviews and an optional coordinator.
The agent checks installed commands and supported sign-in status without starting authentication or paid provider calls.

In the Orca desktop app, set these three settings once on each machine:

1. **Workspace Directory:** use an absolute directory outside every checkout and keep **Nest Workspaces** on.
   Worktrees inside a checkout change its tree hash and prevent reuse of verification results.
2. **Branch Prefix:** choose **None** and turn **auto-rename branch from work** off.
   A feature's branch must keep its slug.
3. **Ask Before Deleting Workspaces:** turn it on.
   Deletion removes the worktree and its branch.

The agent sets the repository base ref, installs the Orca skills, and checks the worktree settings by creating a disposable worktree.
It reports any app setting that it cannot establish programmatically.
It changes no global Orca or Codex settings.

## Connect Linear

When this repository uses Linear, connect it in **Orca Settings → Integrations → Linear** and select the workspace.
Orca holds the credential; ADLC holds no Linear token.
The agent reads available teams, projects, states, and labels, then asks only for choices you have not supplied.
An empty project is supported.
The selected team goes in `linear.team`; ambiguous state types need `started_state` or `completed_state`.
The [Linear reference](../src/adlc/resources/references/linear.md) owns issue operations.

## Request installation

Open the [latest release](https://github.com/PowerInside-Lab/adlc/releases/latest) and give its wheel URL to an agent in the repository:

> Install ADLC in this repository using this release wheel: <wheel URL>.
> Follow the bundled setup procedure, show me the configuration diff, and wait for my approval before committing it and starting a test feature.

Supply any choices you already know: Linear destination and labels, authoritative specifications, eligible test tiers, and a change from the default USD 50 feature budget.
The agent discovers checks, test trees, environments, declared readers, regression commands, and project worktree prerequisites.
It runs the eligible tests once to record reach data and preserves paid or excluded tiers.
You do not need to edit YAML or run setup commands.

`adlc init` pins the supplied release and verifies its requirements digest.
It writes the wrapper, lock, skill stubs, and harness hooks, preserves existing YAML configuration, and merges project settings.
The [configuration guide](ADLC%20-%20configuration.md) describes the current keys and budget-file format.

| File | Purpose | Commit it? |
| --- | --- | --- |
| `adlc`, `.adlc/bootstrap.py`, `.adlc/lock` | Wrapper and verified release pin | Yes |
| `.adlc/config.yml`, `.adlc/test-map.yml` | Repository checks, paths, Linear choices, and test selection | Yes |
| `.agents/skills/adlc/SKILL.md`, `.claude/skills/adlc/SKILL.md` | Pointers to the installed skill and setup procedure | Yes |
| Managed `.claude/` and `.codex/` hook files | Questions, answers, events, and lifecycle checks | Yes |
| `orca.yaml` | Preserved project actions plus ADLC setup/archive actions and `wait-for-setup` | Yes |
| `.codex/config.toml` | Repository dialog settings, with unrelated settings preserved | Yes |
| `.codex/rules/adlc.rules` | Optional rule, only after separate informed consent | If approved |
| `.adlc/local/`, `.adlc-cache/`, user-local consent and Git-local verification data | Workstation runtime and evidence | No |

Initialization sets `features.default_mode_request_user_input=false` and `include_collaboration_mode_instructions=false` in repository `.codex/config.toml`.
A fresh trusted manual Codex session then asks required ADLC questions in text, with no form timeout.
An untrusted directory can ignore project settings; the agent reports that result and asks for a trust decision when needed.
[ADLC in Orca](ADLC%20-%20Orca.md#harness-hooks-and-manual-codex-sessions) owns hook and session details.

## Choose the optional Codex rule

Initialization installs no allow rule.
The agent asks separately whether to install one for manual Codex sessions.
Allowed `./adlc` commands run outside the Codex sandbox and can execute repository-modified runner, configured checks, or tests.
Malicious changes can read or transmit workstation credentials.
A committed rule applies to every person who trusts the repository in Codex.
The optional rule retains prompts for `heavy-run` and `spend run`, with or without `--use-lock-pin`.
Other ADLC commands can still execute code.
For an older rule, use the prompt repair in the installed `references/setup.md` and restart Codex before you use `spend run`.

You can decline and continue setup with existing command approvals.
Draft approval is separate and grants no rule permission.
Silence, a timeout, cancellation, or an explanation request installs no rule and leaves this choice pending.
The installer can reuse the same-rule answer on the same workstation, including linked worktrees.
It stores answers under `~/.codex/adlc/consent/`, keyed by the repository's canonical Git common directory.
Codex protects that user directory from ordinary workspace sandbox writes.
The installer does not reuse older answers inside `.git`; setup asks once again if no answer exists in the user directory.
No rule is installed or expanded merely because another rule already exists.

## Approve and verify the draft

The agent shows the actual diff, chosen destinations and documents, excluded tests, budget, and doctor results.
After you approve that draft, it commits the setup and proves worktree placement, branch naming, setup ordering, and the test feature's configured execution mode and issue link.
On a compatible 0.2 runner, omitted mode starts one continuing Lead terminal with no separate coordinator.
The trial also checks explicit coordinator selection and resume of saved modes.
It removes only its disposable trial resources after checking ownership and completion.
`./adlc doctor` distinguishes completed checks, unresolved required checks, warnings, and person-only actions.
A declined optional rule is not a required setup failure.
A missing connection or sign-in stays unresolved until you complete it.

## Upgrade ADLC

Read the release's **Action needed** notes before upgrading.
Finish active worktrees on the previous pin before activating `workflow.execution_mode` or repository `lead` preferences.
These keys require a compatible 0.2 runner; validate them in a candidate installation until a compatible release is published.
Existing Lead and coordinator features retain their saved mode and owner after a default change.
Implementing these keys does not publish a release or upgrade a repository pin.
Ask the agent to upgrade on the default branch and include the release pin, rewritten hooks, project settings, and required YAML migrations in one reviewable commit.
It runs `./adlc upgrade --version <version>`; `./adlc upgrade` selects the latest published release.
The command verifies the target before changing tracked files and rewrites managed hooks while retaining unrelated settings.
Configuration migrations named by the release remain part of the same commit.

From **0.1.6 or earlier**, use the two commands below, with the real URL, digest, and version supplied by the target release:

```sh
./adlc upgrade --requirements-url <url> --requirements-sha256 <sha256>
./adlc upgrade --version <version>
```

Do not add `--update-hooks` to the first command: those older releases can duplicate hooks.
The second command runs the new release, records its version, and rewrites the hooks.
Validate the migrated configuration before committing.
Release tags are immutable; never invent a public URL for an unpublished candidate.

After the upgraded pin reaches the target branch, `./adlc orca start` fetches the selected remote base branch before creating new feature worktrees, and `./adlc merge` synchronizes `.adlc/local/` when merging the target branch advances `.adlc/lock`.
Running features otherwise keep their worktree's pinned release across stage transitions.

For an open stage whose worker turn has ended and whose commands have stopped, `./adlc sync` can activate a merged pin without resetting the stage or discarding uncommitted work.
Active turns, running commands, and unavailable idle evidence keep the target staged.
A running harness keeps its loaded hooks until a new session starts.
An agent does not interrupt work to change the release.

To return to earlier tracked release files, revert the upgrade commit and synchronize; this restores the wrapper, pin, and hooks together.
