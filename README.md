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
  Every stage reads from and writes to a structured feature folder in Git rather than relying on fragile chat context, while fifteen standing rules and CLI gates verify test evidence, approvals, and scope boundaries before anything merges.
- **Two-way Linear sync and measurable KPIs.**
  ADLC moves issue status, posts stage-by-stage progress, files classified child follow-up issues, and records wall-clock duration, rework cycles, human checkpoints, and spend so delivery and roadmap planning stay predictable.

This repository contains the ADLC documentation.
The standalone code is planned for a later release.

## Documentation

- [ADLC Overview](docs/ADLC%20-%20overview.md) — why ADLC exists, how a feature flows from plain-language intent to verified merge, architecture, guardrails, KPIs, and the full 10-stage reference map.
- [ADLC Operator Guide](docs/ADLC%20-%20guide.md) — daily Product Owner handbook for launching, steering, overriding, and delivering features in Orca.
- [Working with ADLC from Linear](docs/ADLC%20-%20Linear%20guide.md) — two-minute guide for requesting work, giving feedback, triaging, and following delivery purely from Linear.
