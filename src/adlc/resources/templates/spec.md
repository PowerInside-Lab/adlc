# Feature spec — <feature-slug>

<!-- When `request.md` exists and all four delta-spec conditions in `references/specification.md` (step 3) hold, keep `## Feature outcome` to 1–3 sentences + `**Origin:**`, point to `request.md` as the verbatim request without restating or tightening mechanisms, add `## Codebase findings` for verified facts/discrepancies from the current checkout, and keep `## Done when`, `## Issue comments` (when present), `## Scope boundary` with `### Route answers`, `Class`, and `spec_amendments`. -->

## Feature outcome

<What the user gets, in plain words, in 150 words or fewer (limit: 250 words; the literal result under `Steps` does not count).
Write it first, from the words of the request, and keep the request's purpose.
Preserve each applicable request or operator-supplied target, limit, threshold, cap, and time limit, and identify its request passage or recorded operator answer.
Keep source references; omit implementation details and security details.
A feature of a lifecycle process describes that process as its user sees it.>

**Who:** <the user, and what happens to them today>.

**What they get:** <the result, in one or two sentences>.

**Origin:** <where the issue came from, in one or two sentences, from the issue text and from the repository record of the feature that filed it: the operator's request, a research finding, a failed test or a failed evaluation case (name the feature it came from).>

**Steps:** <the result itself in one ordinary situation, after one sentence that states the situation. Its form: an email, the text of the email; an assistant conversation, its turns word for word; a tool, the calls and results of one ordinary request; a report, its lines with invented numbers. A screen keeps its numbered steps and what the person sees at each. An internal mechanism keeps "before and after", in two sentences, and no invented result. A description of the result in place of the result is not enough, because the operator then sees the real result first at acceptance.>

**Not included:** <what the user might expect and does not get>.

**Sign of success:** <what the operator sees that shows the user got the result>.

Example (an email to the owner when a person joins the Account team):

> **Who:** the owner of an Account; today they learn that a person joined only when they open the team page.
> **What they get:** an email when a person accepts their invitation.
> **Origin:** the operator's request; the issue has no parent and no failed test.
> **Steps:** the owner Marta gets this email.
> Situation: Dana Lee accepted Marta's invitation to the Account "Northwind" one minute ago.
>
> Subject: Dana Lee joined your team

> Hello Marta,

> Dana Lee (dana@northwind.example) accepted your invitation today at 2:14 PM.
> Dana can read the 3 workspaces of Northwind. Dana cannot start a paid run.

> Manage your team: https://app.northwind.example/team
>
> **Not included:** emails to administrators, and a digest of several joins.
> **Sign of success:** the operator reads this email at the first question and says it is the wanted result.

The abstract form "The owner gets an email that names the person and the change." is not enough: it describes the result and does not show it.

## Done when

<The checks the operator can run in the real environment to see that the feature is done: the local environment or `./adlc` on a real record.
Write one bullet or numbered item for each check, stating what the operator does and what they see.
The section needs at least one item, because the acceptance worker tries each item and specification completion refuses a section without one.
Take the items from the Linear issue's "Done when" list and make each checkable; move every other goal and security need of the issue into this specification.
Preserve applicable supplied values and name each source: the issue URL and request passage, or the recorded operator answer's decision id.
For an improvement without a value, measure before and after on the same input and record both values, with no minimum.
When the request supplies a measured example, name that example and its retained baseline, and require its after-result.
A synthetic trial is additional evidence; it cannot replace the original example because that problem can remain unchanged.
An author's additional value follows `references/specification.md`, step 4: a product question with default `do not add`, omitted pending the answer; under `no-stops`, omit it and record that default without asking.
This prevents an unsupported target from becoming an implementation failure criterion.
An edge case is a check only when the operator asked for it or when it changes the result.>

<!-- When `./adlc task read` prints a comment, insert the Issue comments section below before Scope boundary.
Omit it when the read prints no comment. -->

## Issue comments

<One item for each comment that `./adlc task read` prints: the reference its fence names, `comment <id> of <instant>`, then whether the comment changes the request and how, in your own words.
`./adlc task feedback` at close prints a comment cited here in full again only after a change to it.>

<!-- For a feature that a model evaluation checks, insert the Evaluation cases section below before Scope boundary.
Omit it for a feature that no model evaluation checks. -->

## Evaluation cases

<Each case of the evaluation: its situation and, under it, what a good reply does in that situation.
The conversation of `Steps` is the first case.
Write a criterion under its own case only; a criterion of one case does not apply to a case with a different situation.
The plan, the implement worker, and the code review take the cases and criteria from here and add none; a case that the work needs later enters this section first, under `### Changes after agreement`.>

<!-- Insert Screen contract only when the request or linked issue names a design reference,
or repository rules explicitly require a mockup phase.
Otherwise omit it and use ordinary routing and behavior checks, without screen-specific approval work. -->

## Screen contract

<Approved prototype reference: path and revision (when one exists); any approved working-mockup fixture path and revision; operator approval reference; recorded departure list.
An approved prototype stays the comparison reference until close; approving a working candidate records explicit departures beside the prototype rather than replacing it (when no approved prototype exists, the approved working mockup fixture is the comparison reference).
Name the implemented page states and the explicit permitted differences caused by real data.
Done when requires conformance to this approved reference plus recorded departures under the project's UI review rubric, and every operator look-approval question lists each open prototype difference with both pictures (prototype and candidate).
When approval is missing, name the owning issue or this feature's first mockup phase, and require a workflow with plan.
An external issue requires the dependent phase's `Precondition: issue <KEY> done` and the approved reference and recorded departures.
An in-feature mockup requires the proposal and critic loop, then a plan-declared operator approval stop before data connection, including under no-stops.>

## Scope boundary

**In:** <the outcome this feature delivers>.

**Out:** <what a reader would reasonably expect and will not get, with the reason>.

The two route questions, their signs, and the rules for the answers are in `references/specification.md`, step 4.

### Route answers

**Changes a rule of the product: <no | yes — the rule that changes>.**
**Contains a design decision: <no | yes — the design decision>.**

## Product questions

<Each open product decision, with its question id from `./adlc question add`.
Write "None." when the request decides every product point.>

## Security risk class

<low | medium | high>, because <the step 9 security mechanism that the change modifies or depends on, with its `file:line`; or "none". Name each point the request leaves open that could change the class. Write this one line only; `references/specification.md`, step 9, owns the procedure.>

## Optional parts

A specification is complete without them; write one only when the reader cannot judge the outcome without it, and leave it out otherwise.
How to build the feature belongs to the plan, not here.

- `## Current state`: what exists today that the outcome itself rests on, with `file:line`, and the evidence of the problem with its source.
  Evidence for one Out item or one done-when check stays in that line, or in the plan; do not list the code that the scope boundary excludes.
  Omit it when `## Feature outcome` already states the problem, and write no optional section that would say "None.".
- `## Alternatives` (a table of option, trade-off, and why not) and `## Recommendation`: only when the request leaves a real choice that changes what the operator gets or checks.
- `## Specification amendments`: prose beside a `spec_amendments` entry that needs explanation; the entries are the record.
