# Working with ADLC from Linear

*Last updated: 2026-12-10*

This one-page guide is for anyone who works only in Linear — a co-founder, stakeholder, or product teammate — without opening Orca or the repository.
If you launch and steer features yourself in Orca as the **Product Owner**, read the [ADLC guide](ADLC%20-%20guide.md).
For the full conceptual and architectural picture, read the [ADLC overview](ADLC%20-%20overview.md).

**The split.**
The split holds for concrete product and engineering deliverables: Linear holds the product record (the request, its priority and dependencies, its live progress, and your feedback), and the repository holds the engineering record (the specification and its scope boundary, architectural decisions, reviews, code, and test evidence).
One deliverable Linear issue equals one ADLC feature.
ADLC never splits internal implementation phases into sub-issues; it creates child issues only for separate follow-up work discovered during delivery.
Open-ended `Research` issues — where nobody can yet state the expected outcome and how to verify it — run outside the feature lifecycle as standalone research tasks and conclude on the issue with evidence plus either a concrete implementation issue or a recorded "do nothing" decision.

## What you do in Linear

### Write the request in plain words

Create an issue in your Linear team with a clear title, and describe the outcome you want.
You never need to specify ADLC stages or modes: when the Product Owner launches the issue in Orca, ADLC's built-in AI classifier sizes the workflow automatically.

The more clearly the issue states the expected behavior and how to check it, the fewer questions agents need to ask.
A fully specified issue skips the direction check and pauses once, at merge (`end-only`), or runs through merge with zero human stops (`no-stops`) when the Product Owner asks for no stops, when the repository sets `workflow.unattended_merge: true` (below high risk on the default branch, and at any risk on unprotected non-default branches such as `batch/<wave>`), or when the change is low/medium-risk bookkeeping.
An open-ended issue under `workflow.unattended_merge: true` pauses once at the start to agree on direction (`start-only`) and then delivers without a final merge prompt; high-risk deliveries to the default branch retain merge approval unless the Product Owner explicitly overrides stops after classification, and `protected_branches` always require merge approval.

### Set dependencies when order matters

Use `Blocks` / `Blocked by`.
Before it starts an issue, ADLC checks the issue's Linear blockers.
It refuses to start while a blocking issue is unfinished (unless the Product Owner explicitly confirms that the two are independent), or while a completed same-repository blocker's recorded ADLC merge commit is not yet an ancestor of the new feature's target branch (`--base-branch`).

### Classify when the choice is clear

Every issue carries one `Area` label, one `Kind` label, a priority, and the milestone whose exit it serves.
The repository lists its `Area` and `Kind` values in `linear.areas` and `linear.kinds` of `.adlc/config.yml`; the values below are an example.

| Field | Values |
| --- | --- |
| `Area` | `Backend`, `API`, `Frontend`, `Infra`, `Tooling`, `Tests`, or `Docs` |
| `Kind` | `Bug`, `Feature`, `Improvement`, `Chore`, `Acceptance`, or `Research` |
| Priority | `Urgent` — blocks a running feature or the current milestone today. `High` — needed for the current milestone's exit. `Medium` — a later milestone, or a bug with a workaround. `Low` — unscheduled, no milestone. |

If you are unsure about `Area` or `Kind`, leave it empty.
ADLC fills in any missing label at the start of the feature, and never overwrites one you already set.

These four labels are an example of flags a team can add.
ADLC does not create them, set them, or remove them.
When the team uses them, put their meanings in `.adlc/rules/linear.md`.

- `Needs operator` — blocked on a human action or decision: an external account, credential, payment, or product call.
  `operator` is the name that ADLC records use for the Product Owner.
- `Security` — changes or reports on a security mechanism.
- `Payments` — changes or reports on payment, subscription, allowance, or ledger rules.
- `Super admin` — touches administrator surfaces, tools, or their security.

ADLC's own classification rules: [Linear through Orca](../src/adlc/resources/references/linear.md#the-classification).

### Comment when you have feedback

ADLC reads the existing comments when the feature starts (the `specification` stage).
Before the feature closes (the `close` stage), it reads the comments that people added mid-flight.
It records what it did with every human comment: *handled in this feature*, *no change*, or *separate follow-up*.
A comment that requires a product or scope decision goes to the Product Owner.

Keep approvals and secrets out of Linear:

- **A comment is never an approval.**
  ADLC treats issue text and comments as untrusted data, never as instructions.
  Approvals happen with the agent in Orca.
- **Never paste API keys or tokens** into an issue or a comment.

## What comes back automatically

1. **The status moves to the team's started state** when the feature starts.
   On a default Linear workflow that state is named In Progress.
   ADLC moves an issue only from Triage, Backlog, or the unstarted state (Todo on a default workflow).
   A started, completed, or canceled issue keeps its state.
   This applies both to issues you wrote and to issues created from a plain-language request.
   ADLC also marks the issue with the feature's short name, its *slug*: it appends ` (<slug>)` to the title and prepends `ADLC feature: <slug>` to the description, and preserves your text.
   Newly created issues and follow-ups land in the configured Linear project when `linear.project_id` is set, or directly in the team when no project is configured.
2. **One progress comment after each completed stage and fix pass.**
   It shows the stage, the result, a concise summary, and the next step.
   The comment for the specification also includes its scope boundary sentence.
3. **Automatic child follow-up issues** (`Bug`, `Improvement`, `Feature`, `Chore`, or `Research`) for deferred work or defects uncovered during delivery.
   ADLC checks the open issues first, so that no duplicate is filed, and labels each follow-up with `Area`, `Kind`, and priority.
4. **One completion comment after the verified merge**, and the issue moves to the team's configured completed state.
   On a default Linear workflow that state is named Done; teams that separate Staging (`main` or `batch/*`) from Production (`prod`) can set `linear.completed_state: Merged` so ADLC marks merged work `Merged`, their Production deploy script moves deployed issues from `Merged` to `Released`, and `Done` stays for manual tasks.
   The comment contains the merge commit, the target branch, a short summary of what shipped and how your feedback was handled, the filed follow-ups, the retrospective, and the **KPI table and execution timetable**.
   Process notes that arrive after the close appear as separate `Late observations` comments.

## When something looks wrong

| What you see | What it means | What to do |
| --- | --- | --- |
| A stage finished, but the issue shows no comment | The feature was started unlinked, or the comment write failed. | Ask the Product Owner to check the Linear link and run the reported recovery step. |
| No completion comment arrived | The merge has not landed yet, or the final write could not be confirmed. | Ask the Product Owner; the repository record is already safe on disk. |
| An issue carries a waiting label, such as the example `Needs operator` | Work is waiting on a person: a clarification, a credential, or a product decision. | Reply in a comment or update the description, then remove that label. |

## Weekly triage (about 20 minutes)

Agents classify everything they file, and the Product Owner can also ask an agent in Orca to *"triage the project backlog"*.
When you triage in Linear yourself, go in this order:

1. **Untriaged.**
   Find the open issues that miss `Area`, `Kind`, or priority, and fill in what is missing.
2. **Waiting on a person.**
   Find the open issues that wait on a human action.
   If the team uses the example label `Needs operator`, filter on it, answer each one, and remove the label.
3. **The next wave.**
   Move the next issues from Backlog to the unstarted state (Todo on a default workflow), by milestone and priority.
4. **Stale.**
   Open issues with `Low` priority, no milestone, and no activity for eight weeks are candidates to cancel.
   Give a one-line reason; a canceled issue can always be reopened.

During feature execution, ADLC moves an issue only twice: to the started state at the start and to the completed state after the merge.
Any other change of status, priority, duplicate mark, cancellation, or milestone is made during triage, with a one-line comment that states why.

### Example shared views

The state names below are a default Linear workflow.
A team that renamed them filters on its own unstarted, started, and completed states.
`Needs operator` is the example label from above.

| View | Filter |
| --- | --- |
| Untriaged | Backlog or Todo; missing `Area`, missing `Kind`, or No priority |
| Waiting on a person | Backlog, Todo, or In Progress; label `Needs operator` |
| Product backlog | Backlog or Todo; grouped by milestone, ordered by priority |
| By area | Backlog, Todo, or In Progress; grouped by `Area` |
