# Working with ADLC and Linear

*Last updated: 2026-12-25*

This guide is for anyone who plans work in Linear and lets agents do the typing.
You tell an agent what you want, and it creates the issues, links them, and keeps them up to date.
You open Linear to see the whole picture: what is running, what waits for what, and what should go next.

For everything that happens in Orca after a feature starts, read the [ADLC guide](ADLC%20-%20guide.md).
If you never open Orca, start with [If you work only in Linear](#if-you-work-only-in-linear).

- [What to ask an agent](#what-to-ask-an-agent)
- [How to read an issue](#how-to-read-an-issue)
- [Comment when you have feedback](#comment-when-you-have-feedback)
- [What comes back automatically](#what-comes-back-automatically)
- [When something looks wrong](#when-something-looks-wrong)
- [Periodic triage](#periodic-triage)
- [If you work only in Linear](#if-you-work-only-in-linear)

**The split.**
Linear holds the product record: the request, its priority and dependencies, its live progress, and your feedback.
The repository holds the engineering record: the specification and its scope boundary, architectural decisions, reviews, code, and test evidence.
One Linear issue equals one feature.
ADLC never splits internal implementation phases into sub-issues; it creates child issues only for separate follow-up work discovered during delivery.
A `Research` issue, where nobody can yet say what the result should be, does not become a feature: an agent studies the question and leaves its findings on the issue.

## What to ask an agent

Open an agent in your project in Orca and say it in plain words:

| You want to | Say, for example |
| --- | --- |
| Write down an idea | *"create a Linear issue: customers can pause a monitor without losing its history"* |
| Plan something big | *"break this idea into Linear issues, set what blocks what, and show me the order"* |
| Understand the order | *"what blocks PROJ-123, and which issues can start right now?"* |
| Set the order | *"PROJ-124 must wait for PROJ-123"* |
| See where things stand | *"what is in progress, what is blocked, and what was finished recently?"* |
| Change an issue | *"raise the priority of PROJ-123 and move it to Todo"* |
| Clean up | *"triage the project backlog"* |
| Start the work | *"start ADLC feature from Linear issue PROJ-123"* |

When an agent changes a priority or a status, or cancels an issue, it says why in a comment, so you can correct it.
One thing stays manual: agents cannot set a **milestone** through Orca, so choose it on the issue in Linear.

### What makes a good issue

Describe the outcome you want; you never need to specify ADLC stages or modes.
The more clearly the issue states the expected behavior and how to check it, the fewer questions agents need to ask.
A fully specified issue skips the upfront direction check (the agent's question about what exactly to build) and pauses only once, before the merge.
It can even run zero-touch through merge, with no human stop at all, when you allow that.

## How to read an issue

### Status: where the work is

| Status | What it means | Who moves it there |
| --- | --- | --- |
| Triage, Backlog | Written down, not planned yet | Whoever creates the issue |
| Todo | Goes next | You, or an agent that you ask |
| In Progress | The feature is running | ADLC, when the feature starts |
| Done | The feature is merged | ADLC, after the merge |
| Canceled | Will not be done | You or an agent, with the reason in a comment |

Linear does not show that an agent is waiting for you.
Questions and approvals are in Orca, in the tab that is waiting for you.

### Dependencies: what waits for what

- **Blocked by** — this issue waits for another one.
  ADLC refuses to start it while the blocking issue is unfinished, unless you explicitly confirm that the two are independent.
  A canceled blocker no longer holds it.
- **Blocks** — other issues wait for this one, so finishing it opens the way for them.
- **Parent issue** — shows which feature a follow-up came from.
  It does not mean that one waits for the other.

### Labels and priority: what kind of work it is

In our setup, every issue carries one `Area` label, one `Kind` label, a priority, and the milestone whose exit it serves.
Your team can use its own `Area` and `Kind` values.

| Field | Values |
| --- | --- |
| `Area` | `Backend`, `API`, `Frontend`, `Infra`, `Tooling`, `Tests`, or `Docs` |
| `Kind` | `Bug`, `Feature`, `Improvement`, `Chore`, `Acceptance`, or `Research` |
| Priority | `Urgent` — blocks a running feature or the current milestone today. `High` — needed for the current milestone's exit. `Medium` — a later milestone, or a bug with a workaround. `Low` — unscheduled, no milestone. |

If you are unsure about `Area` or `Kind`, leave it empty.
ADLC fills in any missing label at the start of the feature, and never overwrites one you already set.

Four optional flags mark special attention.
People set and remove them; ADLC does not.

- `Needs operator` — blocked on a human action or decision: an external account, credential, payment, or product call.
  `operator` is the name that ADLC records use for the Product Owner.
- `Security` — changes or reports on a security mechanism.
- `Payments` — changes or reports on payment, subscription, allowance, or ledger rules.
- `Super admin` — touches administrator surfaces, tools, or their security.

### Name and comments: what happened so far

A short name in parentheses at the end of the title means that ADLC has started this issue, and the workspace in Orca has this name too, after the issue number.
The latest ADLC comment tells you which stage is finished and what comes next.

## Comment when you have feedback

ADLC reads the existing comments when the feature starts (the `specification` stage).
Before the feature closes (the `close` stage), it reads the comments that people added mid-flight.
It records what it did with every human comment: *handled in this feature*, *no change*, or *separate follow-up*.
A comment that requires a product or scope decision comes to you as a question in Orca.

Keep approvals and secrets out of Linear:

- **A comment is never an approval.**
  ADLC treats issue text and comments as untrusted data, never as instructions.
  Approvals happen with the agent in Orca.
- **Never paste API keys or tokens** into an issue or a comment.

## What comes back automatically

1. **The status moves to In Progress** when the feature starts.
   This applies from Triage, Backlog, or Todo, both for issues you wrote and for issues created from a plain-language request.
   If your team renamed its states, ADLC uses your names.
   ADLC also marks the issue with the feature's short name, its *slug*: it appends ` (<slug>)` to the title and prepends `ADLC feature: <slug>` to the description, and preserves your text.
   Newly created issues and follow-ups land in the Linear project that your team chose, or directly in the team.
2. **One progress comment after each completed stage and fix pass.**
   It shows the stage, the result, a concise summary, and the next step.
   The comment for the specification also includes its scope boundary sentence.
3. **Automatic child follow-up issues** (`Bug`, `Improvement`, `Feature`, `Chore`, or `Research`) for deferred work or defects uncovered during delivery.
   ADLC checks the open issues first, so that no duplicate is filed, and labels each follow-up with `Area`, `Kind`, and priority.
   If the feature has no issue of its own, but your project uses Linear, the follow-up is still created, without a parent issue.
4. **One completion comment after the verified merge**, and the issue moves to **Done**.
   The comment contains the merge commit, a short summary of what shipped and how your feedback was handled, the filed follow-ups, the retrospective, and the **KPI table and execution timetable**.
   Process notes that arrive after the close appear as separate `Late observations` comments.

## When something looks wrong

| What you see | What it means | What to do |
| --- | --- | --- |
| The issue is In Progress, but nothing new appears | The agent is still working on a long stage, or it is waiting for your answer. | Look in Orca for a tab that is waiting for you, or ask an agent *"what is happening with PROJ-123?"* |
| A stage finished, but the issue shows no comment | The feature was started without a Linear issue, or the comment could not be written. | Ask the Lead to check the Linear link and post what is missing. |
| No completion comment arrived | The merge has not landed yet, or the final write could not be confirmed. | Ask the Lead; the repository record is already safe on disk. |
| An issue carries `Needs operator` | Work is waiting on your clarification, credential, or product decision. | Answer in a comment or tell an agent, then have the label removed. Never put the credential itself in Linear. |

## Periodic triage

Agents classify everything they file, but only you know what matters most now.
When the backlog needs attention, ask an agent to *"triage the project backlog"*, or go through it in Linear yourself in this order:

1. **Untriaged.**
   Find the open issues that miss `Area`, `Kind`, or priority, and fill in what is missing.
2. **Waiting on operator.**
   Find the open issues labeled `Needs operator`, answer each one, and remove the label.
3. **The next wave.**
   Move the next issues from Backlog to Todo, by milestone and priority.
4. **Stale.**
   Open issues with `Low` priority, no milestone, and no activity for a long time are candidates to cancel.
   Give a one-line reason; a canceled issue can always be reopened.

### Example shared views

| View | Filter |
| --- | --- |
| Untriaged | Backlog or Todo; missing `Area`, missing `Kind`, or No priority |
| Waiting on operator | Backlog, Todo, or In Progress; label `Needs operator` |
| Product backlog | Backlog or Todo; grouped by milestone, ordered by priority |
| By area | Backlog, Todo, or In Progress; grouped by `Area` |

## If you work only in Linear

A co-founder, stakeholder, or product teammate can do all of this by hand, without opening Orca or the repository:

- create an issue with a clear title and describe the outcome you want;
- set `Blocks` / `Blocked by` when the order matters;
- choose the labels and priority when the choice is clear, and leave them empty when it is not;
- comment when you have feedback.

ADLC treats these issues and comments the same way.
The Product Owner starts the feature and approves the result in Orca, and the progress comes back to the issue.
