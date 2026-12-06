# Workflow calculation

A feature's workflow is one entry of `reviews` and one entry of `stops` in `references/stops.yml`: what runs after the specification, and where the run waits for the operator.
`./adlc` calculates both parts from facts of the record, the two route answers of the specification, and three judgments of text, so every proposal is reproducible from the record and its reason is readable.
The operator sees the expected values at the direction check, whose answer confirms them, and corrects one at any time; a separate confirmation asks only where no direction check came first (`references/specification.md`, "The confirmation").
`./adlc workflow`, `./adlc complexity`, and `./adlc risk` record a correction.

## When each part is calculated

- **At `begin specification`**, the stops part, from the request: the description, the title, and the linked issue's text.
  It decides whether the direction check happens, so it cannot wait for the specification.
  An explicit `--stops` of `./adlc orca start` is imported before the calculation, which then records nothing; the entry's direction check applies.
  Start-time stops ask only the bookkeeping and exact-request judgments, and the fallback row applies when both answers are no.
- **At the specification's completion**, the reviews part, from the finished specification, its two route answers, and the risk class; and the stops part again.
  The completion re-asks the two start-time judgments on the finished specification and re-evaluates the bookkeeping row, which does not match at high risk.
  An automatically selected stops part only gains stops after the specification: a start-time yes the completion contradicts is revoked, and a stronger automatic entry already selected stays.
  When the new entry has a direction check that the start-time entry did not have, the direction check is owed inside the confirmation.
- Each part the operator recorded with `./adlc workflow` remains effective, because an automatic recommendation must not replace the operator's execution choice or create an unwanted stop.
  Selecting the current calculated value also records an explicit choice; the existing user decision identifies each selected part after reload.
  Unselected parts keep automatic behavior.
  A different recommendation is reported without changing the explicit choice.
  An authoritative specification amendment never replaces or refuses an explicit reviews choice ("Amendments").
  Existing approval waits and stronger saved automatic stops remain effective; completed history is unchanged.
  High risk still adds the required security critics through the existing risk rule; a concrete product or security conflict uses the existing question or risk-acceptance path and holds dependent work while the answer is pending.

## Reviews

The first row that matches gives the entry.

| Row | Condition | Entry: what runs after the specification |
| --- | --- | --- |
| 1 | The deliverable is the specification document itself, at any risk (judgment "Document only") | `document`: the review of the specification |
| 2 | The change is bookkeeping only (judgment "Bookkeeping only") | `direct`: the code review |
| 3 | Changes a rule of the product: no; contains a design decision: no | `direct`: the code review |
| 4 | Changes a rule of the product: no; contains a design decision: yes | `planned`: a plan, the review of the plan, the code review |
| 5 | Changes a rule of the product: yes; contains a design decision: no | `spec-reviewed`: the review of the specification, the code review |
| 6 | Changes a rule of the product: yes; contains a design decision: yes; risk is high | `secured`: the two reviews and the code review |
| 7 | Changes a rule of the product: yes; contains a design decision: yes | `reviewed`: the two reviews and the code review |

The two answers are the lines of the specification's `### Route answers` section; `references/specification.md`, step 4, owns the two questions, the four signs of a design decision, and the rules for the answers.
The completion validates the two lines before any chooser call or saved route change, and refuses a missing or malformed line, so that no route follows an answer that the author did not state.
Every entry that runs `plan` also runs `plan-review`, because a plan that nobody reviews leaves its design errors to the acceptance.
Complexity selects models and reasoning effort, independently of reviews.

High risk adds code-security-review whenever implementation runs and plan-security-review whenever a plan runs, independently of the selected entry.
A high-risk change with the answers "no" and "no" therefore keeps `direct` with code-security-review.
During `./adlc risk <slug> high`, automatic reviews use the same table with the latest completed specification's saved route answers and the new risk, without another model call.
If that latest specification has no saved answers, keep the selected reviews and report why; do not borrow an older scope's answers.
The original calculation-time risk stays in history.
Explicit reviews remain effective.
No row reads an amendment: amendments change the effective flow below.

The specification history entry saves one optional `workflow_calculation` object with the two route answers, the thing that each "yes" names, the original risk, and the document and bookkeeping answers.
Status, the stage brief, and completion explain the two answers, the matched row, the route with its stages, and the effective choice from those facts.
A risk correction shows both the original and current routes.
An object saved before the route answers existed reads as no saved answers.
Reads neither invoke a chooser nor change the selected route.

## Later answers

A plan or implement worker whose work shows a sign of a design decision that the specification answered "no" records it with `./adlc design-decision <slug> '<the design decision>'` (`references/implement.md`).
The command records the answer "yes" as a decision at the worker's stage, and recalculates automatic reviews with the table above from the saved answers with that change and the current risk; an explicit reviews choice of the operator stays effective, and the command names the calculated route beside it.
It records only "yes": a later "no" removes no stage, because the route already holds the reviews that the specification's answers gave.
Status and the stage brief show the changed answer with its named thing, its stage, and its decision.
When the route then runs `plan`, the record has no `plan` entry, and a phase is pending or added by a resolve, `next` names `plan`, also after a code review; `implement` then waits for the plan review.
A feature whose implementation is complete keeps its next stage.
A record whose latest specification saved no answers has no answer to change: the operator answers one `engineering-structural` question for the reviews entry, which the worker records with `./adlc workflow`.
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
  An operator who wants `spec-review` includes it with an explicit `./adlc workflow` reviews choice.
- The one exception is a behaviour amendment with no critic left on the record: under the `document` workflow, in a resolve after the last critic, or added by `close`.
  The author of the resolve or close run that ships or adds it checks the amended passage and its effect against the originating review's criteria, and that stage's brief or the `amend add` output names the check.
  No stage is added.
- A critic that judges an amendment also checks each wording declaration: an amendment declared as wording that changes behaviour is a finding.
- An explicit reviews choice of the operator is never replaced or refused because of an amendment.
- An entry written before `declared_in` existed adds no stage and reads as declared at the specification for its judging critic.

## Stops

The first row that matches gives the entry.

| Row | Condition | Entry |
| --- | --- | --- |
| 1 | The change is bookkeeping only (judgment "Bookkeeping only"), and the risk class is not high | `no-stops` |
| 2 | The required behavior and concrete check are specified, with no unresolved product or security decision or operator procedure needing agreement (judgment "Exact request") | `end-only` |
| 3 | Otherwise | `start-and-end` |

The risk class selects no stops entry: the security critics are added independently through the risk rule, and an open `product` or `security` question holds the next stage at every entry.
Row 1 does not match at high risk, because `no-stops` has no merge approval and a high-risk delivery keeps the operator's merge answer; `./adlc risk <slug> high` likewise replaces an unselected `no-stops` entry with `end-only`.
Amendments and open product questions add no automatic specification or plan approval.
Product findings in an amended specification review use a product question at every stops entry, because changing authoritative product behavior remains the operator's decision.
The question answer must name the review and finding; the report cites its user decision ID.
Other finding decisions follow the stops entry; classified security actions retain their existing rule.
`every-stop` remains an explicit choice.
`./adlc workflow` may set any stops entry on a `secured` record as the operator's recorded decision.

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
