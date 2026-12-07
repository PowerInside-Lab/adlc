![Agent-Driven Development Lifecycle (ADLC)](assets/adlc-social-preview.png)

# Agent-Driven Development Lifecycle (ADLC)

When coding agents can build in parallel across machines, the scarce resource is no longer writing code — it is **human attention**.
**ADLC** is an orchestration and verification methodology built around a single human role: the **Product Owner** (whether a product manager, founder, or tech lead).
One Product Owner can direct dozens — and across multiple machines, hundreds — of changes in parallel in plain language, stepping in only for the product and scope decisions that call for human judgment.

- **Each change gets its own coordinator and isolated Git worktree.**
  Orchestrated through **Orca** above modern coding harnesses (Claude Code, Codex, Antigravity, Grok), each feature runs on its own branch and isolated runtime stack while a dedicated coordinator dispatches fresh workers per stage, detects stalls, and recovers interrupted agent sessions automatically.
- **The change determines the process (from 0 to 3 human checkpoints).**
  A built-in AI classifier evaluates scope clarity, design decisions, and risk at start: clear bug fixes and exact tickets can run zero-touch or pause once at merge, while open-ended product features pause at direction, interactive acceptance, and merge, and high-risk changes add dedicated security review.
- **Authors and critics come from different AI providers.**
  Independent critics from a separate model family review specifications, plans, code, and security boundaries against real evidence — and UI changes build live browser prototypes inspected against rendered DOM geometry before backend wiring.
- **Git holds shared memory, standing rules, and deterministic gates.**
  Every stage reads from and writes to a structured feature folder in Git rather than relying on fragile chat context, while standing rules and CLI gates verify test evidence, approvals, and scope boundaries before anything merges.
- **Two-way Linear sync and measurable KPIs.**
  ADLC moves issue status, posts stage-by-stage progress, files classified child follow-up issues, and records wall-clock duration, rework cycles, human checkpoints, and spend so delivery and roadmap planning stay predictable.

## Prerequisites (`v0.1.6`)

- **OS and toolchain:** macOS or Linux, `git` and `uv >= 0.11.14` on `PATH` (or set via `UV`), and CPython 3.12–3.14 (or network access for `uv` to install CPython 3.13).
- **Orca 1.4.246+:** repository opened as an Orca project so the coordinator can launch workers in Orca terminals and route operator waits through Orca.
- **Linear connected in Orca:** `.adlc/config.yml` names `linear.team` (plus `started_state` and `completed_state` when the team defines multiple states of a type); `project_id`, `area_projects`, `areas`, and `kinds` are optional.
- **At least one supported agent harness:** Claude Code and Codex participate in automatic author rotation, Antigravity (`agy`) runs as an explicit author (`--build antigravity`) and reviewer, and Grok runs reviews and coordinator roles.
- **Direct push permission on the default branch:** `v0.1` delivers verified merge commits by direct push.
- **Local verification storage:** full verification logs live on the recording workstation under `<git common dir>/adlc/verification/<slug>.yml`; fresh clones rerun required cases when local evidence is absent.

## Quick Start (`v0.1.6`)

Initialize a Git repository on the pinned release wheel:

```sh
uvx --from https://github.com/PowerInside-Lab/adlc/releases/download/v0.1.6/adlc-0.1.6-py3-none-any.whl \
  adlc init \
  --requirements-url https://github.com/PowerInside-Lab/adlc/releases/download/v0.1.6/adlc-0.1.6-requirements.txt \
  --requirements-sha256 a952062a478b45398837e3e4a0658e98e680723b0ff78157ff2ae54000468379
./adlc validate
```

To upgrade an existing ADLC repository to a later release:

```sh
./adlc upgrade \
  --requirements-url https://github.com/PowerInside-Lab/adlc/releases/download/v0.1.6/adlc-0.1.6-requirements.txt \
  --requirements-sha256 a952062a478b45398837e3e4a0658e98e680723b0ff78157ff2ae54000468379 \
  --update-hooks
```

[ADLC setup](docs/ADLC%20-%20setup.md) lists the one-time machine and repository steps (harness hooks, Codex settings, the Linear connection, and the feature budget file) and the upgrade procedure, also for features that already run.
[ADLC configuration](docs/ADLC%20-%20configuration.md) states each key of `.adlc/config.yml` and `.adlc/test-map.yml`.

## Documentation

- [ADLC Overview](docs/ADLC%20-%20overview.md) — why ADLC exists, how a feature flows from plain-language intent to verified merge, architecture, guardrails, KPIs, and the full 10-stage reference map.
- [ADLC setup](docs/ADLC%20-%20setup.md) — install, one-time machine and repository setup for Orca, the agent harnesses, and Linear, and the upgrade procedure.
- [ADLC configuration](docs/ADLC%20-%20configuration.md) — `.adlc/config.yml`, `.adlc/test-map.yml`, stage rules, and templates, with a first configuration to copy.
- [ADLC in Orca](docs/ADLC%20-%20Orca.md) — how a feature starts, runs, recovers, and finishes in Orca, and the Orca behaviors that matter to ADLC.
- [ADLC Operator Guide](docs/ADLC%20-%20guide.md) — daily Product Owner handbook for launching, steering, overriding, and delivering features in Orca.
- [Working with ADLC from Linear](docs/ADLC%20-%20Linear%20guide.md) — two-minute guide for requesting work, giving feedback, triaging, and following delivery purely from Linear.
- [Feature workspaces](src/adlc/resources/references/feature-workspaces.md) — the files that each feature keeps in Git, local verification storage, and archives.
- [Stage instructions and command reference](src/adlc/resources/) — `SKILL.md` and `references/` are the executable contract that agents follow; they win when a guide disagrees.
