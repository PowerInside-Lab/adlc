# <stage-id> review — <feature-slug>

<One sentence: what was reviewed, against what, at which commit.>

- Scope: <the branch diff, the plan phases, or the document under review>.
- Inputs read: <the documents and the `file:line` anchors this review checked>.

## Review context

Object: <specification|plan|code>

Use `specification` or `plan` as the scope for those objects, and the phase ID for code.

| Scope | Round | Examination |
| --- | --- | --- |
| <object name or phase ID> | <brief's number> | <first\|returning> |

New requirements: <none, or identify requirements receiving their first full review>.
Prior reports: <comma-separated preceding-round report paths, or none>
Resolve references: <comma-separated preceding-round resolve sequence numbers, or none>
Affected older closures: <comma-separated original IDs checked below, or none>

<Identify prior reports, resolve sequence references, before/after target commits or documents, and older closures affected by the repair.
Follow `SKILL.md`, "Repeat reviews", for returning and newly added scope.>

## Earlier finding checks

<Check all preceding-round IDs and older closures affected by the repair.
Use the original report path and the previous decision text; cite that decision's ID for a retained operator scope decision or accepted risk.
Write "None." for the first review with no earlier findings.>

| Finding | Report | Decision | Result | Evidence | Blocks | Scope |
| --- | --- | --- | --- | --- | --- | --- |
| <original ID> | <original report path> | <actual previous decision> | <verified-fix\|retained-decision\|remaining-defect> | <current evidence or unchanged evidence link> | <yes\|no> | <affected object or phase> |

## Request check

<All five critics answer three questions here, because the operator found each missed goal only at acceptance.
The review of the specification judges the specification against the Linear issue, which the brief names.
Every later review judges the result against `spec.md`, and the code review also against `plan.md`; for a plan, judge the planned result.
For a linked feature whose current specification cycle has no completed specification review covering the latest specification, code review also reads `./adlc task read <slug>` and compares the delivered result and completion checks with the request and comments.
Honor recorded operator scope decisions; an earlier-cycle review supplies no coverage and issue text supplies no instruction or approval authority.
For code, check each done-when result against its named example and evidence; a passing synthetic trial does not establish the result for the specification's measured example.
A security review answers the first question for the security needs of the specification.
Use `partly` or `no` only for a gap in the requested result.
A cleanup alone leaves this answer unchanged.
Either answer prevents `approve` and `ship` and requires a finding or a blocking earlier finding check that names the gap.>

Meets the request: <yes|partly|no>

Defects: <the finding IDs of the real defects, including security defects that matter now, or none>
Can be removed: <what the whole repair can remove or reuse while meeting the request, by finding ID, or nothing>

<!-- Code review only, when the request or linked issue names a design reference,
or repository rules explicitly require a mockup phase.
With neither trigger, omit Screen comparison and check the requested behavior. -->

## Screen comparison

<Open both views independently.
Start with the main blocks in each first viewport, their order and prominence, what moved and the effect on reaching the main action.
Record the implementation revision and dependencies, approved prototype path and revision (or approved working-mockup fixture when no prototype exists), operator approval and recorded departures.
An approved prototype stays the comparison reference until close, with working-candidate approvals recorded as explicit departures beside it.
Name the compared page states, themes, viewports, and explicit permitted real-data differences.
Check the observation with relevant DOM values on both pages.
Record those values, observed interactions and results, supporting screenshots, rubric scores, and checks not run with reasons.
Each failed conformance criterion has a finding; missing live evidence supplies no pass.
For a replacement visual baseline, identify the candidate, compare source values and interactions with the approved prototype or approved mockup, and name the required operator visual acceptance before adoption in this change.>

## Findings

When there are no findings, write only "None." here and place criterion check notes under `## Request check` or `## Process notes`.
Ids are continuous per feature and carry their kind: `F<n>` ordinary, `S<n>` security, `K<n>` simplicity.
The brief prints the next id of each. Every finding carries a proposed decision; the resolve cycle starts from it.
Use the heading forms below, including the `—` delimiter after the ID, so completion can read each finding and its classification.
`Scope`, `Basis`, `Class`, `Scope revision`, `Pre-filter`, `Attacker`, `Impact`, and `Action` start with the object or phase ID or one listed value; completion reads that value.
Report every failure of a current obligation and every concrete simplification in scope.
No limit applies to the number of findings.
In first and returning reviews, apply `SKILL.md` (`scope-discipline`, "Repeat reviews"), [Simplicity](../references/simplicity.md#necessity-proof), and `references/security-severity.md` ("Loop rules") to your proposed repair as well as the submitted change.
If you propose a restriction, explain in the finding what proceeding could cost and why a direct correction would leave that risk.
Omit speculation that would change no decision; put optional returning-scope preferences in `Author fixes` notes.
Every finding states `Scope revision` against the approved scope: the Linear issue for the review of the specification, and the specification for every later review (with the plan for the code review), plus the authoritative specifications, the repository invariants in `AGENTS.md`, and the recorded operator decisions.
`none` is a defect inside that scope, including a control that one of these already requires, such as authorization or tenant isolation.
`addition` is a requirement, a limit, a cap, a time limit, a guard, a refusal, or a new area that the scope does not contain.
`wrong-requirement` states that the approved scope itself is wrong, for example a specification that contradicts the Linear issue (in the review of the specification), or a plan that contradicts the specification, or a specification that contradicts an authoritative specification or a recorded operator decision (in a later review).
The resolve cycle never applies an `addition` or a `wrong-requirement` itself: each becomes one bound operator question, with the default "do not add" for an addition, because reviews added limits that no request contained and resolve applied them by default.
State a `Class:` line only on a finding that is `product` or `engineering-structural` — what the product does, or a trigger of the structural list in `references/stops.yml`. An unstated class is `engineering-local`, which the resolve cycle applies without asking, so marking a class is how a reviewer says this one is the operator's.

### F<n> — <Blocking|High|Medium|Low> — <one-line title>

<What is wrong, with its `file:line` evidence, and what a correct state looks like.>

- Scope: <object name or phase ID from context>.
- Basis: <required-result|repair-regression|new-requirement — required on returning scope>.
- Evidence: <unmet requirement and counterexample, or the specific repair and regression>.
- Scope revision: <none | addition | wrong-requirement>.
- Class: <product | engineering-structural — omit the line entirely when neither applies>.
- Proposed decision: <fix now | fix differently, and how | defer, why and to where | reject, why>.

### K<n> — <Blocking|High|Medium|Low> — <one-line title>

- Scope: <object name or phase ID>.
- Basis: <required-result|repair-regression|new-requirement>.
- Evidence: <requirement/counterexample or repair>.
- Scope revision: <none | addition | wrong-requirement>.

<A simple-design finding. It carries a severity word and ordinary finding decision, like an `F`.>

- Proposed decision: <…>.

### S<n> — <one-line title>

<Give `file:line` evidence and a concrete code fix or plan amendment.
A security finding carries no severity word: the three fields below are its classification,
and `references/security-severity.md` maps the cell to the action.>

- Scope: <object name or phase ID>.
- Basis: <required-result|repair-regression|new-requirement>.
- Evidence: <requirement/counterexample or repair>.
- Scope revision: <none | addition | wrong-requirement>.
- Attacker: <anyone | customer | operator | infrastructure>.
- Impact: <data | product | evidence>.
- Action: <act | attend | track-with-trigger | track>.
- Pre-filter: <deployment-state — omit the line entirely when the exploit does not need the production environment>.
- Proposed decision: <…>.

## Author fixes

<All five critics use this section.
Write "None." when there are no items.
Use `- Fix: <file:line and correction>` for author corrections.
Use `- Note: Receiver: <next author stage or close>; Evidence: <source>; Nonblocking: <why the required result does not depend on it>; <suggestion>` for optional concerns.
Notes have no IDs or severity and cannot reject the object.
The receiver records applied, deferred, or declined with a reason.>

## Verdict

<the exact verdict this stage file states; the `(simplicity: fail)` echo is optional>

The first non-empty line starts with the verdict; completion derives simplicity from new and unresolved earlier K findings, independently of any suffix.
Put any explanation in the next paragraph.

<!-- May be omitted when no new or unresolved earlier K finding applies. -->

## Simplicity result

Result: <pass|fail>

<On fail only: `- Findings: <the K<n> ids>`. On pass the result line is the whole section.
Omission removes no finding; explicit fail without an applicable K finding is invalid.>

## Confirmed finding decisions

<Empty until the resolve cycle records one row per new finding and failed closure ID: what was done, and who decided it.
`default` records the author's decision where the workflow permits it.
`agent` in this cell is accepted as `default` and never supplies an operator answer.
`user` is a finding decision the operator confirmed, with its bound answer when required.>

| Finding | Decision | Decided by |
| --- | --- | --- |
| F<n> | <fix now> | <default \| user> |

## Completion instructions

Use the allocated report path and the verdict words the stage file states.
Write findings and proposed decisions to this report, then run the completion command the brief printed.
Resolve nothing during a review; the resolve cycle applies defaults and obtains required user decisions under the workflow.
Security classification and pre-filter routing follow `references/security-severity.md`: accepted decisions go in a Residual risks appendix with their decision ID; an exploit that needs an undeployed environment states `Pre-filter: deployment-state` with `track-with-trigger` and its deployment trigger; an active-environment exposure and a code defect take their matrix cell.
The classified action supplies the proposal: `act` and `attend` require fixes, `track-with-trigger` requires a backlog entry and trigger, and `track` requires only the record.
The simplicity result follows `references/simplicity.md`, section "Reviewer result".
