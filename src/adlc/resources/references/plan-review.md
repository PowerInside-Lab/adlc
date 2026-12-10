---
id: plan-review
title: Review an implementation plan
description: ADLC plan-review — verify the plan's claims and reject unnecessary abstractions, safeguards, and other complexity before implementation. No implementation.
security_gate: false
---

# plan-review — Review an implementation plan

Apply `SKILL.md`, "Repeat reviews", and the shared review template before examining new concerns.
Use the brief's per-scope rounds, verify earlier decisions first, and preserve the first full review of new scope.
Required-result failures and security actions remain blocking at every round; optional returning-scope concerns use `Author fixes` notes, because another full critique would repeat already reviewed work.

Purpose: catch false premises, coverage gaps, and sequencing faults before implementation.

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
- Amendments: judge each `spec_amendments` entry the brief assigns to this review against the criteria below, and report a behaviour change declared as wording as a finding (`workflow.md`, "Amendments").
- Target: `{{target}}` — the plan to review. Default: `documents.plan`. The specs it must satisfy: `documents.spec` plus the authoritative documents in the `verify-dont-trust` rule. Verify the plan's claims against the codebase.

What will fail (examine this part before the review criteria)

- On returning scope, apply this part only to new findings admitted by `SKILL.md`, "Repeat reviews".
- Look for what can make the planned result fail: existing tests, other users of the changed code, existing rows, cost that grows with the data, and a simpler option that the plan does not consider.
- When a plan decision depends on a statement about behavior, such as "always", "never", "bounded", "every row", or "already works correctly", ask two questions.
  Was the behavior run, or was the code only read?
  Could the check fail if the statement were false?
  The plan shows the command and its output, on the main example of the specification or on data where a failure is more likely.
  When the check cannot run yet, the plan makes it the first implementation step, before the code that depends on it, and states that a result that disproves the statement stops that work until the decision is considered again (`implement.md`, "Execution rules").
  Report a claim if the plan supplies neither that evidence nor the required first implementation check, or if the check could pass when the statement is false.
  Read the evidence, not the word "verified"; your own prediction is also not a fact.
- Report each claim in the existing finding format, with its condition, consequence, `file:line` evidence, and whether you ran the behavior or read the code.
  Start its title with `What will fail:`, after the severity word of an `F` or `K` finding and after the ID of an `S` finding: `### F<n> — High — What will fail: <title>`.
  A Low concern is no claim: it follows the Low rule under "Output", without the mark.
- Apply the existing verdict rules, including the blocking verdict required by the security severity standard (`references/security-severity.md`).
  A marked claim affects the verdict only when one of those rules applies.
  Name that rule in the same finding.
- Invent no limit, target, or expected value, because it would become a requirement that nobody requested.
  Compare only with the specification, an operator answer, or a project rule; without such a value, state the condition and its consequence.
  An estimate is not a requirement and does not block a plan by itself.
- The author answers every claim in `resolve` (`resolve.md`, step 1).
  State any conflict with the specification for the operator's decision in `resolve`, and apply criterion 2 when assigning `Scope revision: wrong-requirement`.

Review criteria (address each explicitly)

1. Accuracy — verify every statement about the current implementation against code (`file:line`). Any false premise is a finding.
2. Coverage — map spec section → plan item. List every spec requirement with no plan item, and every plan item with no spec source.
   Then compare the planned result with the specification's `## Feature outcome` and `## Done when` items: an item that the plan does not deliver is a finding with `Scope revision` `none`.
   `wrong-requirement` applies when the specification contradicts an authoritative specification, an `AGENTS.md` invariant, or a recorded operator decision, and the plan follows that form.
   A difference between the plan and the Linear issue that the specification resolved is no finding.
   The reason: the specification review is the one comparison with the issue, and a later critic that compared the plan with the issue again could undo what the specification examined.
3. Architecture — does every phase respect the repository's architecture layering and boundaries (see `.adlc/rules/plan-review.md` and the agent instructions)? Do data-model and contract changes agree with the authoritative documents?
4. Sequencing and dependencies — any phase depending on a later one? Hidden coupling? Phases that must be split?
5. Risk register — open questions, migration risks, contract changes, and what blocks what.
6. Rollback safety — is each phase independently revertible?
   Is every down migration real?
   Would any rollback leave the system inconsistent?
   Do not require runtime compatibility or data-preservation machinery that the approved specification and current environment do not need.
   Require that each migration carries existing live rows forward and has a test on a database that holds rows when the deployment rules require it.
7. Resource impact — does the plan consider database load, memory, API rate limits, or storage growth where relevant? Flag the omission if not.
8. Testability — does each phase name the tests and command checks that prove it works by [tests.md](tests.md), including reachable domain edge cases that a keep-list item covers?
   Require race, idempotency, retry, and partial-failure tests only when those behaviors can occur in the planned design.
   A named edge-case category does not justify new machinery.
   Do the named automated checks match `./adlc verify` and its selected tests?
   For a change to a prompt or another model instruction, are the evaluation cases independent of the examples the instruction names, and does the plan meet `spec-review.md`, criterion 10, for its scope?
   For product prompts, check representative real before-and-after cases with matching criteria, justified repetitions, unpaid fixture and whole-conversation preparation, retained costs, failures and missing results, and human factual review.
   A failed baseline is usable evidence; the plan explains how its observations support improvement, regression, or insufficient evidence without a compulsory matrix or successful-first-cycle prerequisite.
   Report a plan case or criterion that `## Evaluation cases` of the specification does not hold.
   For ADLC instructions, check the stated evaluation size and its reason under the separate sizing rule.
   Check proposed ADLC evaluation artifacts against [ADLC evaluation evidence](spec-review.md#adlc-evaluation-evidence).
   See [Verification checks](commands.md#verification-checks) for lint, formatting, type checks, architecture checks, and test selection.
9. Simplicity — apply the approval criteria in the simplicity file: independently challenge every planned complexity-bearing mechanism, verify its necessity source, and try deletion, reuse, and direct code before accepting it. State both what must be removed and what necessary complexity must remain.
10. 🔴 Threat-model completeness (medium+ risk) — are all trust boundaries covered? Are the threats and mitigations credible? Is the authZ model consistent across phases? Are security tests named and testable? Classify every gap found here with the security severity standard (`references/security-severity.md`, the `security-classification` rule), from the worst plausible attacker and impact it permits.
11. User-path coverage — each user path the feature changes has its required end-to-end coverage named in the plan (see `.adlc/rules/plan-review.md` when present), or the plan states a reason for none.

Output

- Request check: answer the three questions in the report's `## Request check` section (`templates/review.md`): does the planned result meet `spec.md`, which real defects exist, and what can be removed. No limit applies to the number of findings, and every finding states its `Scope revision` (`templates/review.md`, "Findings").
- Findings, proposed decisions, security fields, pre-filter routing, and the `Simplicity result` section follow `templates/review.md` and `references/security-severity.md`; resolve nothing in this stage.
- A Low or wording-only item is no finding: list it under `## Author fixes` as one bullet with its `file:line` and the fix, with no id and no decision. It opens no resolve pass; the author applies it in its next run on the object (`references/resolve.md`).
- Verdict: approve / approve with changes / reject.
- Findings with a concrete plan edit for each.

Boundaries

- In coordinator or manual mode, a critic reports and never converses: it writes the review report and the record, including a process note with `./adlc observe` (the `process-notes` rule), edits no other file, asks the operator nothing, and presents no approval; the object's author handles the result.
  It runs as a supervised worker, except a harness with a verified log usage reader, currently Grok and Antigravity, which runs headless so its usage remains measurable (`references/commands.md`, "Coordinator contract").
- Do NOT implement.
- Edit the plan document ONLY inside the `resolve` cycle, after the user confirms the finding decisions.
- If the plan contradicts a decided spec point, that is a Blocking finding; do not re-decide the spec inside the plan.
- Do not return `approve` while a simplicity finding is unresolved.

Next → `./adlc next` derives the successor from the flow in `references/stops.yml` (`references/commands.md`, "Deriving `next`"). No review may be open before `implement` starts.
