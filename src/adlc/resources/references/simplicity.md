# Simplicity criteria

The simplicity criteria is the reviewer's assessment of whether each mechanism is necessary and sufficiently simple.
It produces a `Simplicity result`; an unresolved simplicity finding blocks `approve` or `ship`.
It is a review criterion, separate from the automated checks run by `./adlc verify`.

Apply these criteria in every ADLC stage that produces or reviews a plan or code:
`plan`, `spec-review`, `plan-review`, `plan-security-review`, `implement`, `code-review`, `code-security-review`, and the remediation work inside `resolve`.
It is the only definition of simplicity (KISS) in the lifecycle.
Stage files cite it; they do not restate it (the `simplicity-criteria` rule).

Its scope is the mechanism a change adds, wherever the change lands.
Code and plans are the usual case; a rule a change writes into an agent guidance file, a skill, or a reference is the other one, and `Prohibitions and written rules` below is the standard it must meet.

The controlling rule is:

> A current, cited obligation must pay for every mechanism.

## Contents

| Section | What it owns |
| --- | --- |
| Standard | The four questions every mechanism answers |
| Necessity proof | What counts as proof that a mechanism is needed today |
| Safeguards | The complexity a safeguard may add, and what it may not |
| Prohibitions and written rules | A rule states its reason where it is written |
| Removal | What a change removes with a caller it removes, and the proof |
| Plan evidence | The `Simplicity proof` table a plan carries |
| Code evidence | What the reviewer reads in a diff |
| Reviewer result | The `Simplicity result` section, its `Result:` line, and the verdict it blocks |

## Read at

One row per stage that applies the simplicity criteria, naming every section it needs.
The brief parses this table, so the table is the one owner of the mapping from an operation to the sections it reads.

| Operation | Sections |
| --- | --- |
| plan | Standard; Necessity proof; Safeguards; Prohibitions and written rules; Removal; Plan evidence |
| plan review | Standard; Necessity proof; Safeguards; Prohibitions and written rules; Removal; Plan evidence; Reviewer result |
| implement | Standard; Necessity proof; Safeguards; Prohibitions and written rules; Removal |
| code review | Standard; Necessity proof; Safeguards; Prohibitions and written rules; Removal; Code evidence; Reviewer result |
| spec review | Standard; Necessity proof; Safeguards; Prohibitions and written rules; Reviewer result |
| resolve | Standard; Necessity proof; Safeguards; Prohibitions and written rules; Removal |

`resolve` reads the evidence section of the review class it is remediating: `Plan evidence` after a plan review, `Code evidence` after a code review.

## Standard

Use these established design rules in this order:

1. Satisfy the current approved requirements and the tests that prove them, including applicable security requirements.
2. Make the design reveal its intent.
3. Remove avoidable duplication.
4. Use the fewest necessary elements.

Apply YAGNI to future capability and the Rule of Three to optional abstraction.
Do not generalize the first case or a predicted second case.
Wait until a third concrete production use exposes a common shape that no longer changes.

The Rule of Three does not override a mandatory project layer, an established fitting abstraction, or an external-system boundary that does not change.
State the specific exception when one applies.

## Necessity proof

A complexity-bearing mechanism needs at least one of these current necessity sources:

- an authoritative requirement or an accepted decision;
- a mandatory repository invariant or architecture boundary;
- a verified current call site or implementation constraint;
- a concrete example of a current obligation that fails on a supported path;
- a measured, specified, or derived resource bound;
- a classified threat at an actual trust boundary.

The following claims are not necessity sources:

- possible future flexibility, consumers, providers, roles, deployments, or scale;
- “might be needed,” “best practice,” or “more robust” without a named current failure;
- generic “defense in depth” without a distinct boundary or independent failure mode;
- test scaffolding that proves only the new mechanism itself.

Require a proof for each new persistent field or contract concept, configuration value or feature flag, dependency, optional interface or registry, validation or enforcement layer, retry or fallback, recovery or reconciliation path, background job, cache, batching or concurrency mechanism, runtime compatibility path, and custom test framework.
Normal use of a project-mandated route, service, repository, model, or adapter boundary does not need a separate proof.

Prefer the first option that satisfies all current obligations:

1. Delete the proposed mechanism.
2. Reuse an existing project or library mechanism.
3. Use direct code at the single correct owner.
4. Add a new abstraction or mechanism.

If an earlier option works, the later option fails the simplicity assessment.

A counterexample can prove a defect without justifying the proposed repair.
Trace the failure to an action a caller can take today and the result someone can lose.
A test can show a supported path before the first incident.
For a state constructed by editing internals, check whether a caller can produce it at a real boundary or a current reader must handle it.

Weigh the likelihood and severity of the loss and the ease of recovery against the whole repair, including routine interruptions, complexity, maintenance and tests.
The Lead or author may decline a proposed guarantee when its cost exceeds the likely harm and recovery cost, and should first check whether deleting the mechanism or reusing existing code removes the cause of repeated exceptions.
Keep credible risks to money, data, and access in scope (`security-severity.md`): never dismiss a credible risk to money, data, or access as disproportionate without its classified security assessment or required operator risk acceptance.
Keep a settled choice unless new evidence — such as repeated repair exceptions, a disproved premise, or an expanding redesign — changes the decision; when new evidence changes it, revisit the choice explicitly by updating an agent default with its reason or bringing an operator decision or scope constraint back to the operator with the new evidence.
Correct even a minor error at its source when possible.
When behavior depends on distinguishing internal and caller-supplied entries in one collection or record, distinguish them where they are created rather than inferring provenance downstream from command text or naming heuristics.
Guessing provenance from untagged strings produced cascading multi-round heuristics and hundreds of lines of synthetic collision tests.
When the current scope excludes changing that representation and no real caller hits the collision, reject or defer the heuristic instead of layering string-matching fallbacks, or revisit the settled constraint with the operator if repeated exceptions show that explicit provenance is the cleaner fix.
If an earlier repair caused the failure, first try removing it or reusing the existing implementation.

## Safeguards

A new restriction needs an explicit obligation or a credible risk of serious harm that a simpler correction cannot prevent.
Even a rare failure can justify stopping a write that would discard another person's work.
Stop only the action that can cause the loss.
Preserve unrelated progress, valid operator decisions and required security controls.

For each safeguard, state what it protects, how the failure can occur and where the primary check belongs.
For a real trust boundary or an operator requirement, name the test or other verification that proves the control.
Other safeguards need no test of their own.

Check both the conflict that a safeguard prevents and the ordinary work that it must allow after a handover, a restart, or a reconnect.
A safeguard that also stops the ordinary continuation holds the work until a person repairs its state by hand, and no test reports it.
For example, a second writer must wait while the first writer can still edit the draft.
After the first writer exits, an authorized editor reopens the draft from another terminal.
A transport identifier is not the durable work: a terminal handle routes messages, and the system can give a process number to another process.
Neither alone proves that someone can still write.

Keep a second control only when it protects a different boundary or contains an independent failure mode.
Repeating the same check at every layer is not added safety.
For example, a service precheck can provide a typed error while a database constraint independently closes a concurrency race.

Security does not require a prior incident before a control is justified.
An applicable classified threat is a valid necessity source.
Use the smallest effective established control, keep fail-safe defaults, and do not remove a control that owns an independent security or integrity invariant.
STRIDE is a discovery checklist, not a requirement to invent one threat or mitigation in every category.

Rollback analysis does not by itself justify runtime compatibility, dual reads or writes, feature flags, backups, or data-preservation machinery beyond the migration that carries the staging rows forward.
A commit revert and a reversible migration are rollback mechanisms for code.
Runtime transition machinery needs its own current necessity proof.

## Prohibitions and written rules

A rule that forbids something is a mechanism, even though it adds no code.
It costs what a mechanism costs: every future agent obeys it, and a wrong one blocks correct work silently, because nothing fails when a prohibition is too broad — the work simply does not happen, and no test reports it.

**A prohibition states its necessity in its own text, or it does not ship.**
The necessity goes in the rule's own words, so a reader can judge the rule where they read it, without leaving the page:

- a classified threat at an actual trust boundary — name the boundary and the attacker's precondition;
- a mandatory repository invariant or an authoritative requirement — state what it protects;
- a concrete failure the rule prevents — say what went wrong, and what it cost.

The decision that took the rule is recorded in `<decisions_dir>` (when configured) and points at the rule.
The rule never cites a specific decision record as its authority, because the log is append-only: a rule that leans on one cannot be corrected where it is read.
A generic pointer to `<decisions_dir>` as the store of rationale, and a lookup of a recorded risk acceptance there, are routing, not authority.

"It sounds safer", "it is best practice", and "a future agent might misuse this" are not necessity sources here either.

Two failure modes to check for by name:

- **Over-generalization.** A narrow concern turned into a broad ban: one untrusted input becomes "never accept input of this kind", one dangerous write becomes "never write". State the case the concern actually covers, not the category it belongs to.
- **A property stated as a ban.** Most prohibitions are a required property in disguise, and the property is both truer and less restrictive. Prefer "content is the agent's own words and the write is authorized" over "never create the record"; prefer "the status follows the mapping" over "always use this one status".

Removing a prohibition needs the same evidence as adding one: name the necessity it claimed, and say why it does not hold.

**A prohibition states what happens at the collision, or it does not ship.**
The rule says what the next agent does when the forbidden thing is what the work needs: the default it takes instead, and where to record that it did.
A ban with no stated default repeatedly asks a person who has nothing to decide.
A reviewer treats a missing default as a finding of the same kind as a missing necessity.

**Reviewer check.** Review changed rules for a justified necessity, the scope of the case they protect, and avoidable duplication.
An absent or vague reason, an overly broad rule, or a decision record used as authority is a finding.
The concrete edit states the local reason, narrows the rule, expresses the required property, or removes the rule.
Judge the requirement's meaning; a lexical search cannot show whether it blocks correct work.

## Removal

A change that removes or renames a caller, a test, a path, a command option, a hook, or a `make` target also removes, in the same change, each thing that has no reader left except tests: the callee, its helpers and fixtures, its entries in the test-selection map (`.adlc/test-map.yml` `reverse_map`), and the sentences of live documents that name it.
Prove each with a search of the exact string over the whole repository, hidden directories included (`rg -n -w -F --hidden --glob '!.git' --glob '!<features_dir>/**' --glob '!<decisions_dir>/**' -e '<name>' .`, because a plain `rg` skips hidden directories, `-e` accepts a name that starts with `-`, and historical transcripts flood the output); a hit in a historical record (a decision, an audit report, an archive, or a feature record) is not a reader.
When the name is too common for an exact search, search its qualified form: the module with the name, or the command with its option.
A temporary mechanism ("Plan evidence") whose removal condition lies outside the feature also carries in its comment the key of the Linear issue that owns the removal, because no later change of the feature sees the condition met.

The code reviewer runs the same search for each caller, path, command option, hook, or `make` target that the diff removes or renames, because the code left without a reader lies outside the diff, and a review that reads only the diff cannot see it.

The reason: LT-1043 removed about 800 lines of ADLC code and test helpers that only tests still called after a change removed their caller: `validate --read-only` after its hook went, `python -m adlc.affected` unused since 2026-10-10, and `queue_wait_assessment` without a caller since 2026-10-29.
`LEGACY_IDENTITIES` stayed after the two features named in its removal comment had closed, because no issue owned the removal.

## Plan evidence

The plan must contain one compact `Simplicity proof` section.
For each non-obvious complexity-bearing mechanism, record:

| Mechanism | Current necessity | Simpler alternative | Why insufficient | Proof |
| --- | --- | --- | --- | --- |

`Proof` names the test, counterexample, measurement, or threat-model entry that verifies the necessity.
A single proof can cover multiple rows when it verifies the same obligation.
Do not add rows for ordinary mandatory layering or routine files.
If the plan adds no complexity-bearing mechanism, write `Simplicity proof: no complexity-bearing additions`.

Also state the work deliberately omitted for YAGNI, especially compatibility, future extensibility, extra configuration, and hypothetical scale.
A temporary mechanism must name its removal trigger and owning phase.

For each phase, identify the current requirement or invariant that would fail if the phase were omitted or reordered.
If none fails, remove or combine the phase.
A phase-size heuristic must not create temporary adapters, duplicate paths, or an invalid intermediate state.

## Code evidence

Apply the same standard to implemented code: the feature's own change (`git diff origin/<selected>...HEAD`, which excludes what merges of the selected branch brought in), or the phases of a scoped review.
Check, in this order:

1. One-implementation abstractions — a protocol, registry, factory, base class, or optional interface with exactly one implementation and no cited necessity.
2. Duplicate enforcement — the same invariant checked at two layers without a distinct boundary or an independent failure mode.
3. Over-protection of human operations — repeated confirmation rituals, re-validation of a fact already proven, permanent guards for a one-time event (for example, a bootstrap that already ran).
4. Redundancy — duplicate implementations, mirrored constants, copied helpers, dead code paths, unused parameters or columns.
5. Speculative machinery — configuration values, feature flags, compatibility paths, retries, fallbacks, caches, batching, or background jobs that the plan's `Simplicity proof` does not cover.
6. Security simplicity — DIY cryptography or home-grown auth instead of the established dependency chain; redundant authZ layers that create confusion; security through obscurity; posture that adds friction without reducing risk.
7. Unbacked written rules — changed requirements with no justified necessity, scope broader than the protected case, or avoidable duplication.
8. Source comments — when reviewing changed ADLC comments, apply the rule in `.agents/skills/adlc/scripts/adlc/__init__.py`'s docstring.
9. Cost — rough production and test line counts, cyclomatic-complexity hot spots, and the dominant defect class (for example, triple enforcement: application code, database trigger, and CLI check).

Reopen a mechanism justified in the plan only when new evidence or the implementation disproves its necessity or shows repeated exceptions that deleting or reusing existing code would remove.
Compare the combined change with the smallest solution that meets the same obligations, even when the route skips the plan.
A repair can meet the functional requirement and still duplicate a mechanism.
For example, when import and export implement the same section boundaries, check whether both can use one reader while retaining their different selection rules.
Use a `K<n>` finding for an unnecessary mechanism in the reviewed change and name the concrete simplification.
When a functional finding already covers the same defect, propose the simpler fix there and avoid a duplicate finding.
Apply `SKILL.md`, “Repeat reviews”, to distinguish a defect introduced by the repair from optional improvements.
Tests follow the same rule: a test that proves only self-built scaffolding, or an acceptance test that adds a framework the tier does not need, is a finding.

## Reviewer result

This section defines the simplicity approval criteria and the result a reviewer records.

With no new or unresolved earlier `K<n>` finding, a review report may omit the `Simplicity result` section.
When included, it opens with its result as the first non-empty line, spelled `Result: pass` or `Result: fail`.
`finish` derives the review entry's result from new and unresolved earlier `K<n>` findings: `fail` when one applies, `pass` when none applies.
Omitting the section removes no finding; an explicit `Result: fail` without an applicable finding remains invalid.
It refuses a stated result that starts with neither value or that contradicts those findings, and `approve` or `ship` on a `fail`.
On `Result: pass` that line is the whole section.
On `Result: fail` the section names each `K<n>` finding, and each finding names the mechanism to remove, reuse, inline, or defer, with the concrete change.
A `K<n>` finding exists only when something can be removed or simplified: a check that finds nothing writes nothing, because lists of clear checks and kept mechanisms in every report produced pages of bookkeeping and almost no removals.
Name necessary complexity only inside a finding whose removal could break required behavior.

On `Result: fail` the review report's `## Verdict` line may also state `(simplicity: fail)`; this echo is optional.
The `--verdict` argument stays the bare verdict word: the echo is for the reader of the review report, and a verdict string the command rewrote would no longer be the reviewer's own.

The checks are those of the evidence section that applies, and the prohibition audit is one of them in every class.
`spec-review` reviews a document with no plan and no code, so its checks are the four simplicity criteria: the Standard, the Necessity proof, the Safeguards, and the Prohibitions and written rules.
`plan-review` and `plan-security-review` use the plan evidence and the reviewer criteria below, whose last bullet is the prohibition audit.
`code-review` and `code-security-review` use the nine code-evidence categories, whose seventh is the prohibition audit.

A simplicity finding takes the id `K<n>`, written as a `### K<n> — <severity> — <title>` heading like every other finding.
A `K<n>` finding carries an ordinary severity word (Blocking / High / Medium / Low) and the ordinary finding decision rules.
An unresolved simplicity finding prevents an `approve` or `ship` verdict in `spec-review`, `plan-review`, and `code-review`.
In `plan-security-review` and `code-security-review` a simplicity finding is a `K<n>` finding with a severity word and ordinary finding decision.
It never carries `attacker`, `impact`, and `action`, and it never changes the security verdict, because only an `act` security finding blocks security approval (the `security-classification` rule).

In `plan-review` and `plan-security-review`, reconstruct the complexity inventory independently.
Do not accept the plan author's `Simplicity proof` without checking the planned files, components, and tests.
For every complexity-bearing mechanism:

- verify its cited necessity source;
- check whether existing code or a maintained dependency already satisfies it;
- try deletion, reuse, or direct code before accepting new machinery;
- check that each invariant has one primary owner;
- check that duplicate controls protect distinct boundaries or independent failures;
- require edge-case machinery and tests only for reachable behavior;
- separate runtime compatibility from commit or migration rollback;
- for each prohibition the plan adds to a guidance file or a reference, verify the necessity its own text states.

Any missing, vague, speculative, or disproved necessity proof is a finding.
The concrete plan edit must remove, reuse, inline, or defer the mechanism.

In `code-review` and `code-security-review`, apply the code evidence to the reviewed scope and give each finding a concrete code change.
A `resolve` cycle that changes code re-applies the code evidence to the changed scope.

In the security reviews, record only credible threats for the actors, inputs, data, and deployments in the current plan or code.
`Not applicable`, with a reason, is valid for an irrelevant STRIDE category.
Each mitigation must be the smallest effective control and must use an established project or library mechanism when available.
A mitigation missing from the plan's `Simplicity proof` is a finding; its concrete plan amendment adds the proof during the resolve cycle.

An unresolved earlier K finding can supply the failed result through a blocking closure row and `closure_findings`.
Cite its original ID instead of adding another heading, because renumbering would count the same defect twice.
An optional `Note:` does not fail simplicity.
