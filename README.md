![Agent-Driven Development Lifecycle (ADLC)](assets/adlc-social-preview.png)

# Agent-Driven Development Lifecycle (ADLC)

When coding agents can build in parallel across machines, the scarce resource is no longer writing code — it is **human attention**.
**ADLC** is an orchestration and verification methodology built around a single human role: the **Product Owner** (whether a product manager, founder, or tech lead).
One Product Owner can direct dozens — and across multiple machines, hundreds — of changes in parallel in plain language, stepping in only for the product and scope decisions that call for human judgment.

- **You work with one Lead from request to delivery.**
  By default, Orca opens a separate Git worktree and branch for each feature.
  The same AI agent plans the work, writes the code, brings in reviewers, and asks you for decisions in one conversation.
- **The change determines the process (from 0 to 3 human checkpoints).**
  A built-in AI classifier evaluates scope clarity, design decisions, and risk at start: clear bug fixes and exact tickets can run zero-touch or pause once at merge, while open-ended product features pause at direction, interactive acceptance, and merge, and high-risk changes add dedicated security review.
- **Authors and critics come from different AI providers whenever possible.**
  Independent critics review code — and, for riskier changes, specifications, plans, and security boundaries — against real evidence, and UI changes with a design reference build live browser prototypes inspected against rendered DOM geometry before backend wiring.
- **Git holds shared memory, standing rules, and deterministic gates.**
  Every stage reads from and writes to a structured feature folder in Git rather than relying on fragile chat context, while standing rules and CLI gates verify test evidence, approvals, and scope boundaries before anything merges.
- **Two-way Linear sync and measurable KPIs.**
  ADLC moves issue status, posts stage-by-stage progress, files classified child follow-up issues, and records wall-clock duration, rework cycles, human checkpoints, and spend so delivery and roadmap planning stay predictable.

## What you need

- **Orca** on a Mac or Linux computer — [the app](https://www.onorca.dev/docs/install) where your agents work and where you see that a decision is waiting for you.
- **Claude Code, Codex, and Antigravity**, signed in — agents from different providers check each other's work.
  ADLC also runs with only one of them, but all three work best.
- **Your project in a Git repository** where you are allowed to push directly to the main branch.
- **Linear**, if you plan your work there — connect it in the Orca settings.

## Quick Start

Open your project in Orca and give an agent this request:

> Install ADLC using https://github.com/PowerInside-Lab/adlc/releases/download/v0.2.54/adlc-0.2.54-py3-none-any.whl and follow the bundled setup procedure.
> Show the configuration diff and wait for my approval before committing it or starting the first feature.

The agent studies your repository, installs what is missing, proposes the configuration, and asks you only about the choices it cannot make itself.
[ADLC setup](docs/ADLC%20-%20setup.md) lists the few steps that only you can do.

Then start your first feature in plain words: *"start ADLC feature: let customers export citations as CSV"*.

When a new release comes out, tell an agent: *"upgrade ADLC to the latest release"*.

## Documentation

- [ADLC Overview](docs/ADLC%20-%20overview.md) — why ADLC exists and how a feature flows from plain-language intent to verified merge.
- [ADLC Operator Guide](docs/ADLC%20-%20guide.md) — daily Product Owner handbook for launching, steering, overriding, and delivering features in Orca.
- [Working with ADLC and Linear](docs/ADLC%20-%20Linear%20guide.md) — what to ask agents to do in Linear, and how to read an issue: its status, its dependencies, and its progress.
- [ADLC setup](docs/ADLC%20-%20setup.md) — what to do once, before the first feature.
- [Changelog](CHANGELOG.md) — what changed in each release.
