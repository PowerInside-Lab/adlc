---
id: code-security-review
title: Security-focused implementation review (high risk only)
description: ADLC code-security-review — verify in code every mitigation the plan security review approved; trace authZ, injection, data exposure, vulnerability classes, and security simplicity. High-risk features only; the last review; report only.
security_gate: true
---

# code-security-review — Security-focused implementation review 🔴 HIGH RISK ONLY

Apply `SKILL.md`, "Repeat reviews", the brief's `Review context`, and the shared review template before examining new concerns.

Purpose: verify in code every mitigation the plan security review approved. Runs after the code review and is the last review of the feature: nothing changes the code after its verdict except the code's `resolve` cycle, which covers both code reviews and re-applies these criteria. Skip only with an explicit risk-acceptance note from the user, recorded as a decision.

Execution mode

In Lead mode, the bound Lead opens this review with `critic launch`, runs record-writing verification, and supplies its evidence in the request.
The critic writes only the assigned report; the supervisor writes the request-bound result artifact after exit.
Put verdict, findings, earlier-finding checks, and process observations in that report.
The Lead collects the artifact and imports the report, its verdict and findings, measured identity, and usage once with `child accept`.
Process observations remain in the bound report for the Lead to record through the existing observation command when needed.
The critic runs no lifecycle command and makes no commit, because the Lead owns the validated record transaction; on a collision or missing check, return the evidence in the report for the Lead to resolve.
The verification commands, record writes, and completion procedure in this guide and the generic brief apply to coordinator or manual mode; a Lead critic assesses the supplied checks and reports missing evidence instead.
Review criteria and report format apply in every mode.

Inputs

- Feature slug: `{{feature_slug}}` — workspace `<features_dir>/{{feature_slug}}/`.
- Target: `{{target}}` — the scope to review. Default: the full implementation since `base_commit`; the review entry's `phases` lists every implemented phase it covered.
- Context to carry: the threat model and authZ matrix from `documents.threat_model`, and the code-review findings from the review reports the history names. The implementation was done by another agent; assume nothing about its security posture.
- Classification standard: `references/security-severity.md`, plus the recorded risk acceptances in `<decisions_dir>` (when configured) and the feature's `adlc.yml` (the accepted-decision pre-filter), and the deployment state in the repository instructions (the deployment-state pre-filter). Load these before classifying anything.

Review criteria (address each explicitly)

1. AuthZ enforcement — trace every externally reachable entry point and background task. Is authZ checked BEFORE business logic, through the repository's standard auth chain? Is ownership enforced at the persistence layer, not only at the API layer? Are inaccessible private resources shielded against existence leaks?
2. Injection vectors — every path where external input reaches: SQL (parameterized statements only; confirm any configured SQL checks pass), shell commands (avoided), file paths (validated, not user-controlled), and logs (no user input interpolated into log format strings).
3. Sensitive-data exposure — scan for secrets or tokens in logs, PII in error messages, credentials in URLs, internal stack traces returned to clients, and undeclared response fields.
4. Common vulnerability classes — IDOR (can one tenant reach another tenant's resource by changing an identifier?), mass assignment (do update schemas expose fields the caller must not set?), missing rate limiting on auth or sensitive endpoints, CSRF on state-changing endpoints where relevant, open redirect, and any credible risk under `references/security-severity.md` ("Loop rules"). On returning scope — including after a repair or post-close delivery repair — inspect wider callers, sibling entry points, and affected trust boundaries when needed (`SKILL.md`, "Repeat reviews").
5. Dependency and supply chain — note any configured dependency scanner results (or record when none is configured), and flag any new dependency that the plan security review did not list, with its lockfile or manifest pin.
6. Mitigation verification — for every mitigation in the threat model, verify it exists in code (`file:line`). Classify an unimplemented mitigation by the standard, from the attacker and impact of the threat it was meant to mitigate.
7. Security simplicity — DIY cryptography or home-grown auth instead of the established dependency chain; redundant authZ layers that create confusion; security through obscurity; posture that adds friction without reducing risk. Apply `references/simplicity.md` ("Necessity proof") and `references/security-severity.md` (Step 0 and "Loop rules"). A second control is justified only when it protects a different boundary or independently contains failure of the primary control. Avoidable complexity found here is a simplicity finding (`K<n>`: a severity word and the ordinary finding decision rules, the criteria `references/simplicity.md` owns); a credible threat or a missing mitigation found here is a security finding (`S<n>`), classified by the standard.

Verification

- Apply [the feature run rule](verification.md#the-feature-run-of-a-code-review) to the review selection.
  Cite each failure and base run without a finding only for a complete selection with all suites finished, all pytest failures proven and all selected project checks passed.
  Keep the separate mitigation checks below.
- Run the focused negative test for every applicable mitigation at a trust boundary in the threat model, as named cases with `./adlc verify {{feature_slug}} --debug <node-id> ...`.
  Record each command and its exact counts in this review report.
  A missing or ineffective test for such a mitigation is a finding;
  a general automated-check result does not replace this focused security evidence.
- Run `./adlc verify {{feature_slug}}` for static and record checks and cite its run number.
  Start no whole tier, because the final selected check belongs to merge preparation.

Output

- Request check: answer the three questions in the report's `## Request check` section (`templates/review.md`), the first for the security needs of the specification: does the shipped result meet the security controls that the specification, the authoritative specifications, and the `AGENTS.md` invariants require; which real defects exist, including security defects that matter now; and what can be removed. No limit applies to the number of findings, and every finding states its `Scope revision` (`templates/review.md`, "Findings").
- Findings, proposed decisions, security fields, pre-filter routing, and the `Simplicity result` section follow `templates/review.md` and `references/security-severity.md`; resolve nothing in this stage.
- Verdict: security-approved / must-fix / do-not-ship. A verdict that blocks security approval is legal only while at least one **act** finding is open; with no act finding open, the verdict is security-approved.
- Threat mitigation trace: threat → mitigation → code location → verified?
- Unmitigated threats list, each classified by the standard; only an unexecuted `act` or `attend` action needs the user's explicit acceptance as a recorded decision.
  After identifying a security defect, inspect the rest of the reviewed diff (the full implementation since `base_commit` or the assigned target phases) and list every matching `file:line` location in the same `S<n>` finding, with its security classification unchanged.
  A report that cites only the first location can leave identical defects for a later review or repair.

Boundaries

- In coordinator or manual mode, a critic reports and never converses: it writes the review report and the record, including a process note with `./adlc observe` (the `process-notes` rule), edits no other file, asks the operator nothing, and presents no approval; the object's author handles the result.
  It runs as a supervised worker, except a harness with a verified log usage reader, currently Grok and Antigravity, which runs headless so its usage remains measurable (`references/coordinator-contract.md`).
- Do NOT fix anything. Report only; the `resolve` cycle remediates.
- If you cannot determine whether a mitigation is sufficient, flag it "needs human review"; do not guess.

Next → `./adlc next` derives the successor from the flow in `references/stops.yml` (`references/stops-and-next.md`, "Deriving `next`").
