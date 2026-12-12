![Agent-Driven Development Lifecycle (ADLC)](assets/adlc-social-preview.png)

# Agent-Driven Development Lifecycle (ADLC)

See [what a review protects](docs/ADLC%20-%20overview.md#what-a-review-protects) for an example of recovery after an edit.

When coding agents can build in parallel across machines, the scarce resource is no longer writing code — it is **human attention**.
**ADLC** is an orchestration and verification methodology built around a single human role: the **Product Owner** (whether a product manager, founder, or tech lead).
One Product Owner can direct dozens — and across multiple machines, hundreds — of changes in parallel in plain language, stepping in only for the product and scope decisions that call for human judgment.

- **Each change gets its own coordinator and isolated Git worktree.**
  Orchestrated through **Orca** above modern coding harnesses (Claude Code, Codex, Antigravity, Grok), each feature runs on its own branch and isolated runtime stack while a dedicated coordinator dispatches fresh workers per stage, detects stalls, and recovers interrupted agent sessions automatically.
- **The change determines the process (from 0 to 3 human checkpoints).**
  A built-in AI classifier sets the stage route and the human stops: below high risk, `direct` or `plan` runs implementation and code review without intermediate document reviews, bookkeeping runs with `no-stops`, an exact ticket pauses once at merge (`end-only`), and an open-ended feature pauses at direction, acceptance, and merge (`start-and-end`).
  Setting `workflow.unattended_merge: true` in `.adlc/config.yml` lets low- and medium-risk work merge unattended (`no-stops` or `start-only`), while high risk and `protected_branches` retain merge approval automatically.
- **Critics work in separate sessions.**
  Lead mode prefers a different provider and can use the same provider when it is the only eligible option.
  Critics review code — plus specifications, plans, and security boundaries when risk or the selected route includes them — against real evidence, and UI changes run live browser prototypes when the request names a design reference or repository rules require mockups.
- **Git holds shared memory, standing rules, and deterministic checks.**
  Every stage reads from and writes to a structured feature folder in Git rather than relying on fragile chat context, while standing rules and CLI checks verify test evidence, approvals, and scope boundaries before anything merges.
- **Two-way Linear sync and measurable KPIs.**
  ADLC moves issue status, posts stage-by-stage progress, files classified child follow-up issues, and records wall-clock duration, rework cycles, human checkpoints, and spend so delivery and roadmap planning stay predictable.

## Prerequisites (`v0.2.31`)

- **OS and toolchain:** macOS or Linux, `git` and `uv >= 0.11.14` on `PATH` (or set via `UV`), and CPython 3.12–3.14 (or network access for `uv` to install CPython 3.13).
- **Orca 1.4.246+:** repository opened as an Orca project so the coordinator can launch workers in Orca terminals and route operator waits through Orca.
- **Linear connected in Orca:** `.adlc/config.yml` names `linear.team` (or uses the single connected Orca team when omitted, plus `started_state` and `completed_state` when the team defines multiple states of a type); `project_id`, `areas`, and `kinds` are optional, and an individual feature can start `--unlinked` while still using the Linear connection when `close` searches or files follow-ups.
- **At least one supported agent harness:** Codex, Claude Code, and Antigravity (`agy`) participate in automatic author and critic rotation (Gemini 4 Carbon for specifications and plans, Gemini 4 Neon for code and light work, plus explicit stage-scoped Claude Opus 5.5 and Sonnet 5.5 through Antigravity), and Grok runs headless reviews and coordinator roles.
- **Direct push permission on the target branch:** `v0.1` delivers verified merge commits by direct push to the default branch or the feature's `--base-branch` (`protected_branches` always require operator merge approval).
- **Local verification storage:** full verification logs live on the recording workstation under `<git common dir>/adlc/verification/<slug>.yml`; fresh clones rerun required cases when local evidence is absent.

## Quick Start (`v0.2.31`)

Give an agent this request in your repository:

> Install ADLC using https://github.com/PowerInside-Lab/adlc/releases/download/v0.2.31/adlc-0.2.31-py3-none-any.whl and follow the bundled setup procedure.
> Show the configuration diff and wait for my approval before committing it or starting the first feature.

The agent discovers repository settings and eligible tests, records reach data, and proves setup in an Orca worktree.
You supply unresolved choices, complete sign-in and the Linear connection, and set the three Orca app settings.
Initialization installs no Codex allow rule.
Optional installation requires separate informed consent because allowed ADLC commands can execute repository-modified code outside the sandbox and read or transmit workstation credentials.
Both heavy-run forms retain prompts, which do not contain other ADLC-executed code; declining keeps existing command approvals.

To upgrade an existing ADLC repository to a later release, read the entries of [CHANGELOG.md](CHANGELOG.md) since the pinned release, then run:

```sh
./adlc upgrade --version 0.2.31
```

`./adlc upgrade` without `--version` pins the latest release.
From 0.1.6 or earlier, first run `./adlc upgrade --requirements-url https://github.com/PowerInside-Lab/adlc/releases/download/v0.2.31/adlc-0.2.31-requirements.txt --requirements-sha256 34e8fcac29c87966d734cbcb4d98d46a44f6c767a6421413a5665a3497dab321` without `--update-hooks`, then run the versioned command above.
Commit the pin, rewritten hooks, project settings, and required YAML migrations together.
New features fetch the selected remote base branch (`origin/HEAD` or `--base-branch`) at `./adlc orca start`, final delivery synchronizes any newer release brought in by `./adlc merge`, and an idle open stage can synchronize after a manual base-branch merge without a reset.
The requirements file of this release is https://github.com/PowerInside-Lab/adlc/releases/download/v0.2.31/adlc-0.2.31-requirements.txt, with SHA-256 `34e8fcac29c87966d734cbcb4d98d46a44f6c767a6421413a5665a3497dab321`.

[ADLC setup](docs/ADLC%20-%20setup.md) lists the one-time machine and repository steps (person-only settings, sign-in, the Linear connection, and approval of the configuration) and the upgrade procedure, also for features that already run.
[ADLC configuration](docs/ADLC%20-%20configuration.md) states each key of `.adlc/config.yml` and `.adlc/test-map.yml`.

## Documentation

- [ADLC Overview](docs/ADLC%20-%20overview.md) — why ADLC exists, how a feature flows from plain-language intent to verified merge, architecture, safety checks, KPIs, and the full 10-stage reference map.
- [ADLC setup](docs/ADLC%20-%20setup.md) — install, one-time machine and repository setup for Orca, the agent harnesses, and Linear, and the upgrade procedure.
- [ADLC configuration](docs/ADLC%20-%20configuration.md) — `.adlc/config.yml`, `.adlc/test-map.yml`, stage rules, and templates, with a first configuration to copy.
- [ADLC in Orca](docs/ADLC%20-%20Orca.md) — how a feature starts, runs, recovers, and finishes in Orca, and the Orca behaviors that matter to ADLC.
- [ADLC Operator Guide](docs/ADLC%20-%20guide.md) — daily Product Owner handbook for launching, steering, overriding, and delivering features in Orca.
- [Working with ADLC from Linear](docs/ADLC%20-%20Linear%20guide.md) — two-minute guide for requesting work, giving feedback, triaging, and following delivery purely from Linear.
- [Feature workspaces](src/adlc/resources/references/feature-workspaces.md) — the files that each feature keeps in Git, local verification storage, and archives.
- [Stage instructions and command reference](src/adlc/resources/) — `SKILL.md` and `references/` are the executable contract that agents follow; they win when a guide disagrees.
