# Workflow calculation

A feature's workflow is one entry of `route` and one entry of `stops` in `references/stops.yml`: what runs after the specification, and where the run waits for the operator.
Each part uses an explicit feature choice, otherwise a repository default, otherwise calculation from the record and the necessary text judgments.
Repository configuration accepts optional `workflow.route`, `workflow.stops`, and Boolean `workflow.unattended_merge`.
Default applications use existing workflow decisions with `decided_by: default` and the configuration key as their source.
They create no operator answer or risk acceptance.
The operator sees the expected values at the direction check, whose answer confirms them, and corrects one at any time; a separate confirmation asks only where no direction check came first (`references/specification.md`, "The confirmation").
`./adlc workflow`, `./adlc complexity`, and `./adlc risk` record a correction.

## When each part is calculated

- **At `begin specification`**, the stops part, from the request: the description, the title, and the linked issue's text.
  It decides whether the direction check happens, so it cannot wait for the specification.
  An explicit `--stops` of `./adlc orca start` is imported before the calculation, which then records nothing; the entry's direction check applies.
  Explicit `--route` is also imported once as a user workflow decision when that part is unset; it selects stages, while `--critic` selects reviewer harnesses.
  Resume preserves saved choices.
  An unclassified start accepts `secured` and preserves that literal until specification completion validates its high-risk requirement; classified low or medium risk refuses it.
  Start-time stops ask only the bookkeeping and exact-request judgments, and the fallback row applies when both answers are no.
- **At the specification's completion**, the route part, from the finished specification, its two route answers, and the risk class; and the stops part again.
  The completion obtains only judgments needed by an unfixed part.
  An unfixed route needs document and bookkeeping judgments; unfixed stops need bookkeeping and exact-request judgments.
  Their union runs once, with a later judgment skipped when an earlier answer determines its result.
  A fixed stops part skips both startup judgments; both fixed parts skip all three completion judgments.
  Bookkeeping at high risk still needs exact-request because the bookkeeping stops row does not apply there.
  An automatically selected stops part only gains stops after the specification: a start-time yes the completion contradicts is revoked, and a stronger automatic entry already selected stays.
  When the new entry has a direction check that the start-time entry did not have, the direction check is owed inside the confirmation.
- Each part the operator recorded with `./adlc workflow` remains effective, because an automatic recommendation must not replace the operator's execution choice or create an unwanted stop.
  Selecting the current calculated value also records an explicit choice; the existing user decision identifies each selected part after reload.
  Unselected parts keep automatic behavior.
  Fixed selections are explained with their source without calling a model for an unused recommendation.
  An authoritative specification amendment never replaces or refuses an explicit route choice ("Amendments").
  Existing approval waits and stronger saved automatic stops remain effective; completed history is unchanged.
  High risk still adds the required security critics through the existing risk rule; a concrete product or security conflict uses the existing question or risk-acceptance path and holds dependent work while the answer is pending.

## Route

The first row that matches gives the entry.

| Row | Condition | Entry: what runs after the specification |
| --- | --- | --- |
| 1 | The deliverable is the specification document itself, at any risk (judgment "Document only") | `doc-only`: the review of the specification |
| 2 | The change is bookkeeping only (judgment "Bookkeeping only") | `direct`: the code review |
| 3 | Risk below high, either product-rule answer | `direct` without a design decision; `plan` with one: a plan and the code review |
| 4 | Risk high; changes a rule of the product: no | `direct` without a design decision; `plan-reviewed` with one: a plan, the review of the plan, the code review |
| 5 | Risk high; changes a rule of the product: yes; contains a design decision: no | `spec-reviewed`: the review of the specification, the code review |
| 6 | Changes a rule of the product: yes; contains a design decision: yes; risk is high | `all-reviews`: the two reviews and the code review |

The two answers are the lines of the specification's `### Route answers` section; `references/specification.md`, step 4, owns the two questions, the four signs of a design decision, and the rules for the answers.
The completion validates the two lines before any chooser call or saved route change, and refuses a missing or malformed line, so that no route follows an answer that the author did not state.
`plan` contains `[plan, implement, code-review, close]` and no added finding-decision severities.
Below high risk, code review checks the plan and delivered result without an automatic intermediate review.
Legacy inputs `document`, `phased`, `planned`, `reviewed`, and `secured` map to `doc-only`, `plan`, `plan-reviewed`, `all-reviews`, and `all-reviews`.
The literal `secured` input retains its high-risk restriction.
`all-reviews` is valid at every risk.
Readers accept legacy `workflow.reviews` and preserve records on read; normal workflow writes use `workflow.route`.
Equal normalized route keys are accepted; conflicting values refuse the write to preserve both saved choices.
The CLI accepts equivalent `--route` / `--reviews` and `--critic` / `--review` pairs; conflicting pairs refuse during parsing before any command effect, in either flag order.
Stops own finding thresholds.
Legacy `secured` adds Medium only when the selected stops entry reserves severities.
A workflow write calculates that addition from the requested stops before canonicalizing the route, while an independent explicit finding-policy override applies last.

Complexity selects models and reasoning effort, independently of route.

High risk adds code-security-review whenever implementation runs and plan-security-review whenever a plan runs, independently of the selected entry.
A high-risk change with the answers "no" and "no" therefore keeps `direct` with code-security-review.
During `./adlc risk <slug> high`, automatic routes use the same table with the latest completed specification's saved route answers and the new risk, without another model call.
If that latest specification has no saved answers, keep the selected route and report why; do not borrow an older scope's answers.
The original calculation-time risk stays in history.
Explicit routes remain effective.
No row reads an amendment: amendments change the effective flow below.

The specification history entry saves one optional `workflow_calculation` object with the two route answers, the thing that each "yes" names, the original risk, and only performed document, bookkeeping, and exact-request judgments.
Omitted judgments are unavailable facts, not false answers.
Readers retain the selected route when its calculation facts are unavailable.
Repository-fixed routes remain fixed through risk and design corrections; legacy records with complete facts retain their calculation path.
Status, the stage brief, and completion explain the two answers, the matched row, the route with its stages, and the effective choice from those facts.
A risk correction shows both the original and current routes.
An object saved before the route answers existed reads as no saved answers.
Reads neither invoke a chooser nor change the selected route.

## Later answers

A plan or implement worker whose work shows a sign of a design decision that the specification answered "no" records it with `./adlc design-decision <slug> '<the design decision>'` (`references/implement.md`).
The command records the answer "yes" as a decision at the worker's stage, and recalculates automatic routes with the table above from the saved answers with that change and the current risk; an explicit route choice of the operator stays effective, and the command names the calculated route beside it.
It records only "yes": a later "no" removes no stage, because the route already holds the reviews that the specification's answers gave.
Status and the stage brief show the changed answer with its named thing, its stage, and its decision.
When the route then runs `plan`, the record has no `plan` entry, and a phase is pending or added by a resolve, `next` names `plan`, also after a code review; `implement` waits for the reviews that the effective route requires.
A feature whose implementation is complete keeps its next stage.
A record whose latest specification saved no answers has no answer to change: the operator answers one `engineering-structural` question for the route entry, which the worker records with `./adlc workflow`.
A re-specification states its own answers, so an earlier statement does not apply to it.
A changed rule of the product is a `product` question to the operator, not a command.

## Amendments

Each `spec_amendments` entry declares its effect with `./adlc amend add --effect wording|behaviour`, and `./adlc amend edit --effect` corrects it while the entry is pending.
A **wording** amendment corrects wording, a reference, or a number, and changes no behaviour.
A **behaviour** amendment changes what the product or the contract does.
An entry that does not state `wording` is a behaviour change, because a missing judgment must not remove a critic.
The entry also stores `declared_in`, the flow stage at which it was declared; during a resolve run that is the critic being resolved.

- A wording amendment adds no stage and changes no workflow part.
- A behaviour amendment adds no stage, at any declaration position.
  The next critic the record runs after `declared_in` judges the amended text against that review's criteria, and its brief names the amendment.
  The reason: that critic already runs, and an amendment alone is no evidence of a changed mechanism that would need `spec-review`.
  A stage added behind the current stage would also never run, because the record continues with the next listed stage after the current one.
  An operator who wants `spec-review` includes it with an explicit `./adlc workflow` route choice.
- The one exception is a behaviour amendment with no critic left on the record: under the `doc-only` workflow, in a resolve after the last critic, or added by `close`.
  The author of the resolve or close run that ships or adds it checks the amended passage and its effect against the originating review's criteria, and that stage's brief or the `amend add` output names the check.
  No stage is added.
- A critic that judges an amendment also checks each wording declaration: an amendment declared as wording that changes behaviour is a finding.
- An explicit route choice of the operator is never replaced or refused because of an amendment.
- An entry written before `declared_in` existed adds no stage and reads as declared at the specification for its judging critic.

## Stops

The first row that matches gives the entry.

| Row | Condition | Entry |
| --- | --- | --- |
| 1 | The change is bookkeeping only (judgment "Bookkeeping only"), and the risk class is not high | `no-stops` |
| 2 | The required behavior and concrete check are specified, with no unresolved product or security decision or operator procedure needing agreement (judgment "Exact request") | `end-only` |
| 3 | Otherwise | `start-and-end` |

With `workflow.unattended_merge: true`, below-high exact requests use `no-stops`, and below-high requests needing direction agreement use `start-only`.
Bookkeeping below high retains `no-stops`.
At high risk, exact requests use `end-only` and other requests use `start-and-end` when targeting the repository's default branch (`origin/HEAD`) or any branch in `protected_branches`.
When `workflow.unattended_merge: true` and the feature targets an unprotected branch other than `origin/HEAD` (such as an isolated `batch/<wave>` branch), high-risk features keep `no-stops` (for exact requests) or `start-only` (for other requests) without adding a merge stop; mandatory security critics still run.
The absent or false setting keeps the table above.
An explicit feature stops choice or repository stops entry fixes that part before this calculation.
At specification completion and a later risk correction, the transition into high risk promotes `no-stops` to `end-only` and `start-only` to `start-and-end`, including an explicit choice made before that classification, unless `workflow.unattended_merge: true` and the feature targets an unprotected non-default branch.
Outside that transition, startup and recalculation promote only non-user-explicit choices.
This preserves the start obligations and adds required merge approval, for calculated and repository-default choices alike.
A per-feature operator stops choice made while already high risk remains effective.
Security critics are added independently, and an open `product` or `security` question holds dependent work at every entry.
Amendments and open product questions add no automatic specification or plan approval.
Product findings in an amended specification review use a product question at every stops entry, because changing authoritative product behavior remains the operator's decision.
The question answer must name the review and finding; the report cites its user decision ID.
Other finding decisions follow the stops entry; classified security actions retain their existing rule.
`every-stop` remains an explicit choice.
`./adlc workflow` may set any stops entry on a `secured` record as the operator's recorded decision.
The write calculates the legacy severity addition from the new stops entry before canonicalizing the route; an independent explicit finding-policy override still applies last.

## Fail-safe defaults

A judgment takes its fail-safe answer only when the chooser exhausts permitted candidates or the shared decision budget without a valid answer: not a document-only deliverable, not bookkeeping, not an exact request.
The calculation then continues through its other rows and keeps any stronger automatic stop already selected; an explicit operator choice remains effective.
The unavailable judgment is recorded as a default decision that names exhaustion and the skipped or failed candidates.
Each permitted candidate has at most one attempt per judgment, in policy order; a skipped candidate, failed call, timeout, or malformed answer permits the next candidate.
The policy currently orders Claude Sonnet 5.5 medium, Codex GPT-6.1 Sol medium, then Jev 1.13.0 for these judgments as well as complexity.
The first valid closed answer ends selection.
All attempts and credential waits share one 90-second decision budget, with time reserved for later candidates.
Successful decisions name the answering candidate and preceding skipped or failed candidates; safe reasons omit credentials and provider error bodies.

## Judgments

Each section below is read verbatim by the chooser (`.agents/skills/adlc/scripts/adlc/chooser.py`): a harness chooser's prompt quotes it, and Jev's question takes each bold bullet as that answer's criteria.
The operator reads the same text, so the prompt and the guidance cannot drift apart.

### Judgment: Document only

Is the feature's deliverable the specification document itself?

- **yes** — the work is to write or decide a document, and no other file changes: a design study, an analysis, a decision record, or a proposal that a later feature implements.
- **no** — any code, configuration, test, record, template, guidance, or runbook outside the feature's own workspace changes, or the text does not say.

Fail-safe default: no.

### Judgment: Bookkeeping only

Is the change bookkeeping only?

- **yes** — it changes only lifecycle records, operator notes, the status lines of plans or decision records, or a generated catalog, and it changes no rule.
- **no** — it changes code, a test, a configuration value, a rule, guidance text, or a template, or the text does not say.

Fail-safe default: no.

### Judgment: Exact request

Does the request specify the required behavior and a concrete check, with all product, security, and operator-procedure choices settled?

- **yes** — the request states the required behavior and how to verify it, with no unresolved product or security decision.
  A reproducing regression test can be written during implementation; it need not already exist.
  The operator's actions, prerequisites, and choices are unchanged, or their changes are fully specified and settled.
  Editing the developer console, hooks, make targets, operations runbooks, or Orca procedures does not by itself change the operator's procedure; assess the actual actions, prerequisites, and choices.
  Issue ancestry supplies context and does not substitute for a specified outcome or concrete check.
  A fully specified lifecycle or mechanism change can be exact without being trivial; complexity and reviews are separate judgments.
- **no** — the required behavior or concrete check is missing, a product or security decision remains open, an operator procedure needs agreement, or the text does not establish these conditions.
  A new procedure with unsettled actions, prerequisites, or choices needs the initial stop so the operator can agree before work depends on it.

Fail-safe default: no.

## Protected publication destinations

Live feature approval calculation adds `merge` after workflow overrides when a publication destination is in repository `protected_branches`, and rechecks `workflow.unattended_merge`, `origin/HEAD`, and `protected_branches` for non-explicit high-risk stops so disabling unattended delivery or retargeting the default branch restores operator merge approval before merge.
The default list is `prod` and `production`; exact normalized branch names apply to both feature and target publication.
This preserves the operator's production merge decision under `no-stops` and repository unattended defaults.
The existing proposal binds source, target, and effective protection policy; current publication authority is checked before each remaining write.
When protection requires an answer, retain the destination and present that concrete proposal.
State-only schema and route calculations require no Git access.
