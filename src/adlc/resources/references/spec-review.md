---
id: spec-review
title: Functional specification / design review
description: ADLC spec-review — review a functional specification or design document for consistency, grounding, traceability, completeness, simplicity, scope, and security requirements. Analysis only, no edits.
security_gate: false
---

# spec-review — Functional specification / design review

Apply `SKILL.md`, "Repeat reviews", and the shared review template before examining new concerns.
Use the brief's per-scope rounds, verify earlier decisions first, and preserve the first full review of new scope.
Required-result failures and security actions remain blocking at every round; optional returning-scope concerns use `Author fixes` notes, because another full critique would repeat already reviewed work.

Purpose: verify a specification or design document before a plan is built on it.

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
- Target: `{{target}}` — the **proposed change** under review: the feature's specification or design document, or, when the feature has none, the feature spec and its decisions read as a proposed amendment set. State in the review report which one it was.
- Baseline: the authoritative documents configured in `.adlc/config.yml` `paths.specifications` (plus any project rules in `.adlc/rules/`) and the codebase; verify against the code unless the user says "spec-only review". The baseline is what the proposed change is judged **against**; it is never itself the thing under review.
- Declared supersession set: `spec_amendments` in `adlc.yml` (the `continuous-documentation` rule). Read it before applying any criterion. It states which baseline passages this feature replaces and with what. Judge each amendment the brief assigns to this review: a behaviour change against these criteria, and a wording declaration for a behaviour change declared as wording, which is a finding (`workflow.md`, "Amendments").
- Collect the concrete questions the review must answer from the feature spec and the user; answer each explicitly.

Review criteria (address each explicitly)

1. Internal consistency — contradictions inside the proposed change, or against baseline passages **outside** the declared supersession set. Flag cross-references that do not resolve. Inside the declared set the test inverts: stale baseline text is expected there, so judge the declaration instead — is every passage the feature changes declared, is each intended end state complete, correct, and specific enough to execute, and does the resulting document stay coherent? A missing, incomplete, or untestable declaration is the finding; the stale text it covers is not.
2. Grounding — verify every claim about current behavior against the code (cite `file:line`); flag unverified claims as unverified.
3. Traceability — every requirement and decision traces to a business need or a prior decision (check `<decisions_dir>` when configured and the workspace `decisions`). Flag orphan requirements with no visible "why". A decision that has not yet reached the authoritative documents is not a traceability defect when its entry is declared: it is a `pending` amendment, and it belongs in the coverage test of criterion 1.
   Check the other direction too: for each decision the specification cites, quote its rule and show where the specification states it, or name the recorded decision that drops it. A cited rule that is absent with no such decision is a finding. The reason: a specification once cited three decisions and dropped the analysis they required, and a check from each requirement to a decision passed it, because no requirement was left without a reason.
4. Completeness — does it answer every collected question? List open questions, ambiguities, and missing decisions separately from findings.
5. Simplicity — apply `.adlc/local/share/adlc/references/simplicity.md` to the proposed change: over-implemented decisions, redundant concepts, unnecessary complications (the `simplicity-criteria` rule).
6. Scope — compare it with the request in the feature's Linear issue, which the brief names: does it deliver every outcome, user step, and operator step the request asks for, and change nothing it does not ask for? An exclusion that the request does not support and no recorded operator decision makes is a finding. The reason: a specification excluded the deployment step its request named, and every critic, comparing it only with itself, passed it.
7. 🔴 Security requirements — does the spec define the authZ model (who can do what), data-handling rules (PII, secrets, retention), and input validation? A rate limit, a cap, or an audit record that the approved scope does not contain is not a missing requirement: it is a `Scope revision: addition` finding, which the operator decides, because reviews added such limits to features whose requests contained none. Classify a missing security requirement with the security severity standard (`references/security-severity.md`, the `security-classification` rule), from the worst plausible attacker and impact the gap permits.
8. User path — walk the user's path in `## Feature outcome` step by step: a step that a real user would not understand or would not value is a finding. The reason: a feature once passed every review and was rejected at acceptance because its user path held no value for the visitor. A specification without the section is assessed on its stated promises.
    State your judgment of the literal result under `Steps` as a real person in its situation reads it, and of each case under `## Evaluation cases` with its criterion against what a real person in that case's situation wants.
    Report a finding for each result, case, or criterion that fails, with the readable form or the correct criterion.
    The reason: a result that nobody judged as its reader reads it reached the operator for the first time at the acceptance.
9. Operator path — walk what the operator does for the feature to work after delivery: deployment and configuration, setup commands, the repository's operating procedures in their order, and the notices the operator needs. A missing or unreachable step is a finding. The reason: the user path covered only the customer's side, and acceptance found the deployment and procedure steps missing.
10. Model output evaluation — select evidence for the changed behavior, because deterministic code and variable model output need different checks.
    An example copied into an instruction supplies no independent evidence.
    - **ADLC code:** choose pytest or a recorded command run by [tests.md](tests.md).
    - **ADLC instructions:** prepare a local single-turn check for each changed choice that needs model evidence.
      Use a feasible held-out state that the guidance does not name, supply the changed guidance, and assess the complete response against criteria stated before execution.
      A wording-only change needs no model turn; the plan, or the specification without a plan, states the size and its reason.
      The declared size authorizes the check; additional turns need a revised scope recorded through the lifecycle, so an unsuccessful capture cannot silently expand it.
      An existing subscription turn that starts no separately metered API or application work needs no paid-run record.
      Check the proposed evidence selection against [ADLC evaluation evidence](#adlc-evaluation-evidence).
    - **Product prompts:** compare the current and changed instruction on representative real cases that exercise the changed decisions.
      State the case selection, expected evidence, and criteria before execution.
      Use matching case definitions and criteria on both sides; choose repetitions only when they establish useful variation, with their reason in the plan.
      Fake providers cannot establish generated content quality, so retain real outputs and human factual review.
      Use feasible held-out fixtures, check schemas and whole-conversation consistency without paid execution where possible, and repair contradictory preparation before collecting evidence.
      This preparation requires no new runner or approval.
      Assess obligations against the whole conversation, including earlier assistant and tool evidence; require an exact location or form only when the contract requires it.
      Retain labels, inputs, outputs, failures, missing observations, invocation identities, and costs or their unknown state for both versions.
      A failing baseline remains useful evidence; neither a fixed case matrix, three starts, a successful first cycle, nor an all-starts rule determines qualitative success.
      Explain improvement, regression, or insufficient evidence from the observed change and applicable obligations.
      Preserve specialized public-contract checks and human factual review; an author assessment is not a human factual review.
    Paid evaluations start at the available dollars as their stop and keep tool ceilings explicit.
    Retain a provider-call overrun as accounting evidence; it does not erase an instruction assessment.
    Record failed or unusable evidence in the operator note under `implement.md`'s model-output failure path; code review assesses it without another spending or acceptance question.
    When the instruction's audience is unclear, establish who reads its output from its call sites and record the selected evidence scope.

## ADLC evaluation evidence

For ADLC command replays and instruction checks, keep the evidence needed to judge the claimed behavior in the feature's `evidence.md`:
the commands or turns, inputs by reference, results, and assessments.
Identify the evaluated input and guidance versions;
keep invocation identities, failures, missing observations, and costs or their unknown state visible where applicable.
This rule does not change local verification storage or the separate retention requirements for product-prompt quality evaluation.

Before proposing or adding an evaluation artifact, explain the claim the reader must judge and why the proposed form is needed for that judgment.
Keep complete raw outputs outside Git or do not keep them, unless an output's content is itself needed to prove the claim.
For that exception, explain the claim it proves and retain the necessary output as evidence.
An output can be necessary evidence; an execution transcript is not necessary merely because it is available.

Complete captures once led to a commit-hook refusal, followed by compression, splitting, and indexes that preserved the same unnecessary material.
After a refusal, reduce the retained material to what the reader needs to judge the claims, and record the selection and any resulting evidence gap in `evidence.md`.
Compression, splitting, or indexing to pass the hook does not justify the material or its form.
Judge sufficiency by the claims and observations, without adding numeric evidence limits or treating the hook threshold as a target.

Specification and plan reviewers check the proposed evidence; code reviewers and close check the retained evidence against this rule.
A plan's request for complete outputs is not a purpose for them, and calling repackaging a deviation does not correct unnecessary retention.
Require the evidence that supports the assessment, including necessary output content, and identify unjustified artifacts or missing evidence.

Output

- Request check: answer the three questions in the report's `## Request check` section (`templates/review.md`): does the planned result meet the request in the feature's Linear issue, which real defects exist, and what can be removed. No limit applies to the number of findings, and every finding states its `Scope revision` (`templates/review.md`, "Findings").
- Findings, proposed decisions, security fields, pre-filter routing, and the `Simplicity result` section follow `templates/review.md` and `references/security-severity.md`; resolve nothing in this stage.
- A Low or wording-only item is no finding: list it under `## Author fixes` as one bullet with its `file:line` and the fix, with no id and no decision. It opens no resolve pass; the author applies it in its next run on the object, or `close` does in a `document` workflow, which has no later author run (`references/resolve.md`).
- Verdict: approve / approve with changes / reject — one paragraph. Judge the proposed change only. Stale baseline text inside the declared supersession set is never a reason to reject; an undeclared, incomplete, or untestable supersession is.
- Findings: evidence (`file:line` or quote) and a concrete fix for each.
- Record debt — its own section, separate from findings: true divergence between the baseline documents and the shipped code that **this feature did not cause**. A passage an earlier feature was supposed to amend and did not, a numbering or supersession defect in `<decisions_dir>`, a reference that no longer resolves. Report each with evidence and a proposed decision for the resolve cycle — adopt into this feature's `spec_amendments`, or file as its own item. Record debt never counts toward this feature's verdict or its severity totals.
- Open questions the user must decide, separate from findings; in coordinator or manual mode, add them through the lifecycle commands.
  A Lead critic returns them in its report for the Lead to record and present.

Boundaries

- In coordinator or manual mode, a critic reports and never converses: it writes the review report and the record, including a process note with `./adlc observe` (the `process-notes` rule), edits no other file, asks the operator nothing, and presents no approval; the object's author handles the result.
  It runs as a supervised worker, except a harness with a verified log usage reader, currently Grok and Antigravity, which runs headless so its usage remains measurable (`references/commands.md`, "Coordinator contract").
- Write the assigned review artifacts only; analysis does not authorize changes to the specification or product files.
- If the question is spec-vs-code alignment, state exactly where they diverge.

Next → `./adlc next` derives the successor from the flow in `references/stops.yml` (`references/commands.md`, "Deriving `next`"). No review is open before `plan` starts.
