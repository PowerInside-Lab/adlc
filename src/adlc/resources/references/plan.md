---
id: plan
title: Prepare an implementation plan
description: ADLC plan — deep code analysis first, then the simplest justified phased implementation plan with verification checks, approval stops, rollback, and wire impact. No code changes, no source-document edits.
security_gate: false
---

# plan — Prepare an implementation plan

For ADLC changes, use the [design principles](requirements.yml) to compare the loss a check prevents with the work it interrupts.

Purpose: produce a plan another agent can execute without re-deriving decisions.
Every required section names the later stage that reads it (`templates/plan.md`), and a section no later stage reads is not written. Cite the specification and recorded decisions by section instead of restating them.

Read the prior critic reports listed in the brief for `Author fixes`.
Apply `Fix:` corrections and record applied, deferred, or declined with a reason for every `Note:` addressed to this stage in its ordinary document.
Notes do not create requirements or approvals; the existing route keeps optional concerns from starting another resolve cycle.

Inputs

- Feature slug: `{{feature_slug}}` — workspace `<features_dir>/{{feature_slug}}/`.
- Target: `{{target}}` — the goal or the spec pointer. Default: the approved feature spec (`documents.feature_spec`) and the spec documents in `documents.spec`. The plan must trace to the authoritative specs in the `verify-dont-trust` rule.
- The specification review's `## Author fixes`, when no resolve cycle applied its corrections: apply `Fix:` items to `spec.md` first, decide `Note:` items addressed to plan, and commit the changes with the plan.

Method (in order)

1. Deep code analysis FIRST, unless greenfield. Inventory the current implementation relevant to the change (`file:line`). The plan is only as good as its picture of the code today. If greenfield, state that explicitly and proceed from the spec.
   Apply `SKILL.md` (`scope-discipline`) when code analysis uncovers adjacent issues, and list any included nearby fixes in the phase Scope.
2. Phase the work.
   Each phase states its Scope, Files, and Tests; the feature-wide impact lines are stated once (`templates/plan.md`, "Feature impact"), and a phase repeats one only when it changes it.
   A phase that changes an ADLC instruction states the evaluation size and its reason in its Tests (`spec-review.md`, criterion 10).
   A phase names its tests and command checks in its Tests by [tests.md](tests.md).
   Explain each proposed ADLC evaluation artifact's purpose and form under [ADLC evaluation evidence](spec-review.md#adlc-evaluation-evidence).
   For a product-prompt change, take the cases and criteria from `## Evaluation cases` of the specification and write none of your own, and name labels, cost evidence, and the author's assessment under that criterion.
   State the repetition count with its reason, and check feasible fixtures and whole-conversation consistency before execution; contradictory preparation cannot establish content quality.
   Give every phase the exact level-two heading `## ph<number>-<meaningful-name> — <title>` (`ph1-database-schema`, `ph2-repository`) with one space around the em dash.
   Open every phase's body with one line `Estimate: <n> min`, the phase's agent working time in whole minutes, and state the total in the dependencies section: the inventory freeze stores each estimate and refuses a phase without one, and `timeline.md` compares it with the measured phase time. Start from the measured phase times the brief prints for earlier features of the same complexity.
   The freeze also reads `Estimate:` in any letter case, with bold markers, a trailing period, and the units `mins`, `minutes`, `m`, `h`, and `hours`, and stores whole hours as minutes.
   When a phase needs work that is not merged yet, put one line directly after its estimate: `Precondition: branch <name> merged` or `Precondition: issue <KEY> done`. The coordinator checks it before it starts the phase's worker and waits while it is false, because a worker started into unmerged work asked a question nobody saw for 13 hours; the freeze also reads the label in any letter case, one pair of backticks around the name or key, and a trailing period, and refuses the line in any other form.
   A remediation phase uses `ph<number>r-<meaningful-name>` and sits directly after its numbered parent: it completes work the parent phase already owns, so it takes no number of its own and shifts no later phase. `r` is the only suffix; no other letter has a defined meaning.
   Put example phase headings inside a code fence or an HTML comment so the parser ignores them.
   The number carries the order, the name carries the meaning, and the whole identifier is what every later record stores, so it is never renamed after it enters history. The `implement` and review history entries list the identifiers they covered.
   Use only the applicable steps from the project's implementation slice rhythm (for example schema migration, persistence, domain logic, service, public contract, tests, automated checks, and operator note).
   Order phases so no phase depends on a later one.
   A phase is one commit with static and record checks, so plan as few phases as the work allows: one to five, each a coherent change that passes its checks on its own.
   Do not split a coherent change to keep a phase small; every extra phase costs one more verification run.
3. For each phase, name in its Scope the current requirement or invariant that fails if the phase is omitted or reordered.
   If none fails, remove or combine the phase.
   Do not invent a dependency to justify a phase.
   Apply the following screen work only when the request or linked issue names a design reference, or repository rules explicitly require a mockup phase.
   With neither trigger, use ordinary phases and behavior checks, without adding a screen contract, mockup phase, visual approval, or comparison solely for a screen change.
   In the triggered branch, carry the specification's `Screen contract` into the dependent phase's Scope and Tests by reference: approved prototype (or working-mockup fixture when no prototype exists) and revision, operator approval, recorded departures, states, and permitted real-data differences.
   When an approved prototype exists, keep it as the comparison reference through implementation, code review, and acceptance until close, and require every operator look-approval question to list each open prototype difference with both pictures (prototype and candidate), because replacing the prototype with a working mockup hid unresolved visual differences after mockup approval.
   When another issue owns the missing design reference, put `Precondition: issue <KEY> done` on the first dependent phase and require its approved reference and recorded departures before data connection; the issue's completed status alone is insufficient.
   When this feature owns a missing mockup, make its first phase the project's UI proposal and critic loop (see `.adlc/rules/plan.md` when present), followed by an operator approval stop in `Order and approval stops` before any data connection.
   Name the candidate, open prototype differences (with both pictures when a prototype exists), and departure list that the operator approves, and require later phases to preserve the approved prototype plus recorded departures (or the approved fixture when no prototype exists).
   The stop applies even under `no-stops`, because the look approval is the screen's design agreement, not an optional stage approval.
4. State the rollback once, in the feature impact: revert the phase's commit.
   A phase adds a rollback line only for an extra reversal step or limit, including migration reversibility and dependencies on adopted records.
   Rollback does not authorize runtime compatibility, dual-write, feature-flag, backup, or data-preservation machinery beyond a migration that carries live rows forward;
   each such mechanism needs its own current necessity proof.
   A phase that adds a migration names its test on a database that holds rows.
5. State the wire and contract impact once for the feature (public API routes, tools, or schemas, or "no wire change"), plus any project-required impact lines listed in `.adlc/rules/plan.md`.
6. List open questions and required operator decisions; mark which phase each blocks. A plan that changes the agreed feature outcome writes the subsection in the same run, under `specification.md`, "Changes after agreement".
   For a feature that produces a report, list the facts that are already known from a real run and that the report must show, each with the form it must take; a "none" or a "not available" in place of such a fact is a finding at the trial. The reason: the first real retrospective printed "none" for the incidents of a run that had three, and nothing compared it with what was known.
7. Apply the simple-design review criteria after the first draft.
   Add the required `Simplicity proof` section.
   Remove every abstraction, safeguard, state item, configuration option, fallback, or other mechanism that has no complete current necessity proof (`references/simplicity.md`, "Necessity proof").
   Apply YAGNI and the Rule of Three as defined in the simplicity reference.
8. 🔴 State the security impact once for the feature: the trust boundaries it adds or changes, and the phase that changes each.
   For medium+ risk, list only credible threats at each actual boundary, the smallest established mitigations, and the tests that prove them.
   For high risk this is the draft threat model that `plan-security-review` examines.
   A phase that changes no trust boundary says nothing about security.
   Do not invent a threat or mitigation to fill the template.

Deliverables

- Plan at `<features_dir>/{{feature_slug}}/plan.md`; record the path in `documents.plan`. The workspace keeps it after `close`, so every path cited during the lifecycle still resolves and one feature's record stays in one directory.
- The `spec_amendments` inventory in `adlc.yml` brought up to date (the `continuous-documentation` rule): add every amendment the plan's code changes make necessary, and correct any entry the deep code analysis proved wrong. Do NOT edit the specification documents in this stage unless the user asks — the `resolve` cycle that closes the deciding review ships them, and by `plan` the entries decided at the spec review are already `shipped`.

Boundaries

- Do NOT implement. Do NOT edit source documents. Do NOT run migrations or touch the database.
- If the spec is ambiguous or contradictory, record it as an open question; do not silently choose (the `question-policy` rule).
- If the work shows a changed rule of the product that the specification does not hold (`specification.md`, step 4, question 1), ask one `product` question that names the rule, and write no amendment and no plan item that changes the rule before the answer, because a rule of the product is the operator's decision.

Definition of done

- Every plan item traces to a spec section.
  Each phase is one commit, the plan has at most five, and each names its tests and required approvals.
  The feature impact states the rollback, migrations, wire impact, project-required impacts, and security once.
  There are no hidden cross-phase dependencies.
  The `Simplicity proof` is complete, and no planned mechanism lacks a current necessity proof.
  For medium+ risk, every actual trust boundary has its credible threats, mitigations, and security tests, and names the phase that changes it.
  A feature that produces a report lists the facts a real run already shows that the report must show.

Next → `./adlc next` derives the successor from the effective workflow (`references/stops.yml`): the plan's critics where the route entry runs them, then the plan approval where the stops entry has it, else `implement`.
