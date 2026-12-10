# Plan — <feature-slug>

<One sentence: what this plan delivers.>

- Feature: `<feature-slug>`, risk <class>, workflow `<route entry>` / `<stops entry>`<, linked task <URL>>.
- Target: <the approved feature spec and the decisions this plan implements, cited by section, not restated>.
- Branch `<feature-slug>`, `base_commit` `<sha>`, planned at `HEAD` `<sha>`.

<Each section below names the later stage that reads it. Write what that reader needs, and cite the specification or a decision by its section instead of restating it.>

## Summary

<Read by `implement` for the order and by the code review for the scope.>

| Phase | What it delivers |
| --- | --- |
| `ph1-<name>` | <one line> |

## Deep code analysis

<Read by the plan review and by `implement`.
Every statement verified against the working tree at the stated commit, with `file:line`.
What exists, what it does, and what this plan will have to change about it.>

## Feature impact

<Read by `implement` and by the code and security reviews.
Each line once for the whole feature; a phase repeats one only when it changes it.>

- Migrations: <the database migrations and their phases, or none>.
- Rollback: revert the phase's commit<, plus any extra step or limit>.
- Wire and contract: <public API or contract changes, or no wire change>.
- Security: <the risk class and its reason; for medium and high risk, each trust boundary this feature adds or moves, its credible threat, the mitigation, and the test>.

## ph1-meaningful-name — <title>

Estimate: <n> min
<Optional, when the phase needs a person, unmerged work, or a paid run: `Precondition: branch <name> merged`, `Precondition: issue <KEY> done`, or `Precondition: operator approval`.>

<The first body line states the phase's estimate in exactly this form, as agent working time in whole minutes; the inventory freeze parses it, and the plan brief prints the measured phase times of earlier features of the same complexity.
The optional next line names one external-work prerequisite or an operator approval, and keeps the remaining implementation assignment at one phase so a worker cannot cross the interrupt.
The coordinator checks external work before dispatch; the phase worker obtains operator approval through its existing question and wait before dependent work and reuses a substantive answer on resume.
State the reason, decision, and required action in Scope; the freeze refuses an unsupported line.
Replace `meaningful-name`; use exactly `## ph<number>-<meaningful-name> — <title>`, or `ph<number>r-<meaningful-name>` directly after its parent for remediation, and put example phase headings inside a fence or HTML comment. Every later record cites the id.
A phase is one commit with one static `./adlc verify` run.>

### Scope

<Read by `implement` and the code review. The change, concretely enough to execute, and the requirement that fails if the phase is omitted or reordered.>
<Only when the request or linked issue names a design reference, or repository rules require a mockup phase, cite the specification's Screen contract, including the approved prototype (or working-mockup fixture when no prototype exists) and revision, operator approval, recorded departures, states, and permitted real-data differences.
With neither trigger, use ordinary phases and behavior checks without adding a screen contract, mockup phase, visual approval, or comparison solely for a screen change.
Keep an approved prototype as the comparison reference until close, require every operator look-approval question to list each open prototype difference with both pictures (prototype and candidate), and require the approved reference and recorded departures before data connection; issue completion alone is not approval.>

### Files

<Read by `implement` and the code review. Created, edited, moved, deleted, each path from the repository root in backticks.
A file this phase creates is a `New:` item: `./adlc` refuses one that `git ls-files` lists when the plan completes, and reports a type name that the Files and the Scope do not share.>
<For a mockup phase, follow the project's UI mockup convention when one is configured.>

- New: `<path>`, `<path>`
- Edited: `<path>` — <what changes>

### Tests

<Read by `implement` and the code review. The behavior checks this phase needs, each as a test or a command check by `references/tests.md`.
A search that proves a name is gone follows `simplicity.md`, "Removal".
A line of the feature impact this phase changes goes here too, with its change.>

<Use descriptive trial names that can be copied into completion, phase, and process notes.
The note commands refuse retired stage labels before saving, because a saved label can fail a later check and requires a history repair.
If a label is refused, replace it with a descriptive name and repeat the same command.>

## Order and approval stops

<Read by `implement`. The phase order, what each depends on, the total of the estimates, and every plan-declared approval stop: who decides, what they approve, and which work waits.>
<When the conditional Screen contract applies and this feature supplies the mockup, put the proposal and critic loop first, then an operator approval stop for its candidate and decision list before data connection, even under no-stops.
For an external mockup, name the dependent phase's issue precondition and the approval evidence it must supply.>

## Simplicity proof

<Read by the plan and code reviews.>

| Mechanism | Current necessity | Simpler alternative | Why insufficient | Proof |
| --- | --- | --- | --- | --- |
| <what is being built> | <the requirement it meets today> | <the cheaper thing> | <why it does not meet it> | <the test or measurement> |

Removed by this plan: <what this plan deletes>.
Deliberately omitted (YAGNI): <what was considered and left out>.
Temporary mechanisms: <each one, with the phase that removes it, or "none">.
