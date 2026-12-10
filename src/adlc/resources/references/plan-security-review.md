---
id: plan-security-review
title: Security-focused plan review (high risk only)
description: ADLC plan-security-review — verify credible threats and the smallest effective established mitigations. High-risk features only; blocks implement.
security_gate: true
---

# plan-security-review — Security-focused plan review 🔴 HIGH RISK ONLY

Apply `SKILL.md`, "Repeat reviews", and the shared review template before examining new concerns.
Use the brief's per-scope rounds, verify earlier decisions first, and preserve the first full review of new scope.
Required-result failures and security actions remain blocking at every round; optional returning-scope concerns use `Author fixes` notes, because another full critique would repeat already reviewed work.

Purpose: prove the plan's security posture before implementation begins. Runs after the plan review; `implement` must not start until this stage passes. Skip only with an explicit risk-acceptance note from the user, recorded as a decision.

Execution mode

In Lead mode, the bound Lead opens this review with `critic launch`, runs record-writing verification, and supplies its evidence in the request.
The critic writes only the assigned report and its assigned threat model; the supervisor writes the request-bound result artifact after exit.
Put verdict, findings, earlier-finding checks, and process observations in that report.
The Lead collects the artifact and imports the report, its verdict and findings, measured identity, and usage once with `child accept`.
Process observations remain in the bound report for the Lead to record through the existing observation command when needed.
The critic runs no lifecycle command and makes no commit, because the Lead owns the validated record transaction; on a collision or missing check, return the evidence in the report for the Lead to resolve.
The verification commands, record writes, and completion procedure in this guide and the generic brief apply to coordinator or manual mode; a Lead critic assesses the supplied checks and reports missing evidence instead.
Review criteria and report format apply in every mode.

Inputs

- Feature slug: `{{feature_slug}}` — workspace `<features_dir>/{{feature_slug}}/`. The `risk: high` justification is in the feature spec.
- Target: `{{target}}` — the plan. Default: `documents.plan`, with the spec from `documents.spec`. Review against the repository's existing authentication, authorization, and capability model (see `.adlc/rules/plan-security-review.md` when present).
- Classification standard: `references/security-severity.md`, plus the recorded risk acceptances in `<decisions_dir>` (when configured) and the feature's `adlc.yml` (the accepted-decision pre-filter), and the deployment state in the repository instructions (the deployment-state pre-filter). Load these before classifying anything.

Review criteria (address each explicitly)

1. Threat model — for every actual trust boundary the feature crosses, use STRIDE (Spoofing, Tampering, Repudiation, Information disclosure, DoS, Elevation of privilege) as a discovery checklist.
   Record only credible threats for the actors, inputs, data, and deployments in the current plan.
   `Not applicable`, with a reason, is valid for an irrelevant category.
   Do not invent a threat or mitigation to fill the table.
2. AuthZ matrix — who (role / principal) can perform which action on which resource? Is the enforcement point named (dependency, decorator, service check)? Is every externally reachable entry point covered? Is there a default-deny fallback? Does the plan prevent existence leaks on inaccessible private resources?
3. Data handling — where does sensitive data (PII, secrets, tokens, payment data) live at rest and in transit? Is it logged (the logging rules forbid credentials, tokens, secrets, sensitive payloads)? Is it returned in API responses? Do raw provider payloads follow the sanitized, size-capped rule? Is there a retention or purging rule where the entity contract requires one?
4. Input and injection — does the plan name schema validation, parameterized persistence queries, and identifier validation for every external input path?
   Assign each invariant to the narrowest correct owner: transport shape to the schema, business rules to the domain or service, and persistence or concurrency invariants to the database or repository.
   Repeating the same check at every layer is a finding unless the checks protect different boundaries or independent failure modes.
5. Dependency risk — does the plan introduce new third-party dependencies? Are they established, maintained, and pinned in the project's lockfile or dependency manifest?
6. Security testing — does each planned mitigation at a real trust boundary have a negative test?
   AuthZ bypass, cross-account access, injection, rate limit, secret-in-logs, and mass assignment are examples, not mandatory tests when no matching threat exists.
   A gap for an applicable mitigation is a finding.
7. Security simplicity — apply the safeguards section of the simplicity file: each mitigation maps to a credible threat at an actual boundary, uses an established project or library control where available, and names one primary enforcement point; a mitigation at a trust boundary has a test. A second control is justified only when it protects a different boundary or independently contains failure of the primary control. A mitigation missing from the plan's `Simplicity proof` is a finding; propose the exact row that the resolve cycle must add.

Output

- Request check: answer the three questions in the report's `## Request check` section (`templates/review.md`), the first for the security needs of the specification: does the planned result meet the security controls that the specification, the authoritative specifications, and the `AGENTS.md` invariants require; which real defects exist, including security defects that matter now; and what can be removed. No limit applies to the number of findings, and every finding states its `Scope revision` (`templates/review.md`, "Findings").
- Findings, proposed decisions, security fields, pre-filter routing, and the `Simplicity result` section follow `templates/review.md` and `references/security-severity.md`; resolve nothing in this stage.
- Verdict: security-approved / rework required. Rework blocks `implement` only while an **act** finding is open; with no act finding open, the verdict is security-approved.
- Threat-model summary table: trust boundary → threat → mitigation → tested?
- AuthZ matrix table: role → resource:action → enforcement point.

Boundaries

- In coordinator or manual mode, a critic reports and never converses: it writes the review report, the threat model, and the record, including a process note with `./adlc observe` (the `process-notes` rule), edits no other file, asks the operator nothing, and presents no approval; the object's author handles the result.
  It runs as a supervised worker, except a harness with a verified log usage reader, currently Grok and Antigravity, which runs headless so its usage remains measurable (`references/commands.md`, "Coordinator contract").
- Do NOT implement. Do NOT edit the plan outside the `resolve` cycle.
- Do not run general application checks solely to complete this review.
  The planned implementation does not exist, so tests of the current code cannot prove a planned mitigation.
  Run only focused, read-only diagnostics that verify a factual review claim, and state their limited purpose.
- If the plan lacks the detail to assess a threat, classify from the worst plausible attacker and impact for that trust boundary, state that the detail is missing, and do not guess the intended mitigation.
  “Worst plausible” means reachable with the actors, inputs, data, and deployments in the current plan;
  do not assume a future integration, role, data set, scale, or environment.

Next → `./adlc next` derives the successor from the flow in `references/stops.yml` (`references/commands.md`, "Deriving `next`"). No review may be open, and the verdict must be security-approved, before `implement` starts. Write the threat model and authZ matrix to the workspace's `threat-model.md` and, in coordinator or manual mode, record it in `documents.threat_model`.
In Lead mode, return that path for the Lead to import with the report.
