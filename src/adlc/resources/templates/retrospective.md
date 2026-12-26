# Retrospective — <feature name>

<The first three lines of `./adlc retrospective <feature-slug>`, copied unchanged: the title above, the feature line, and `Computed at: <instant>`.
That instant is when the costs were printed; the commit of this document is the cutoff, and an event after it reaches only the Linear completion comment.
The close completion requires only the "## Summary" section; this order is the one the reader meets first, and the completion comment shows the three written sections in it whatever their order here.>

## Summary

<A clean run writes one line that says there were no problems.
Otherwise write three to five lines: how the feature went, the main problems, and the decisions the operator must make at the delivery stop.
Link `timeline.md`, `./adlc kpi <feature-slug>`, and `adlc.yml` for the stages, the times, the waits, and every observation instead of restating them.>

## Problems

<Optional: a clean run omits this section or writes "None.".
Write a problem only when the record shows its cost: measured time, a repeated run, a hand repair, or an operator wait.
An ordinary approval wait is not a problem, and "not measured" is not a cost.
An observation without a recorded cost is not a problem item: `adlc.yml` keeps it, and you write no other record of it.
One numbered item per problem, in this form:
1. **<the problem, in one line>** — cost: <the measured cost>; source: <the record location of that cost: an `adlc.yml` observation or wait by its instant, a verification run by its number, a held start, or a review finding>[; owner: <KEY> when an eligible open issue owns it].
A number supports a problem; a number alone is not a problem.
A recorded coordinator `assessment` note is read and used; a problem that rests on it cites that note.>

## Follow-ups

<Optional: omit this section or write "None." when no costed problem or deferred work needs one.
Write one numbered item per costed problem that no eligible open issue owns (and, on a feature with no Linear issue and no configured `linear.team`, per real deferral kept out of Linear), in this form:
1. **<the follow-up, in one line>** — problem: <n>[, <n>…]; priority: <urgent | high | medium | low>; area: <Area>; kind: <Kind>[; issue: <KEY>].
When the feature has a linked issue or `.adlc/config.yml` configures `linear.team`:
Before you write each one, run `./adlc task owners <feature-slug> --query '<the request in your words>'`.
A follow-up for a request that an open issue already owns splits that work: the earlier follow-up rule filed duplicates of two open issues on first use.
A costed problem that an eligible open issue owns names that key in its problem item and gets no follow-up.
File each one with `./adlc task follow-up` before the close completion, in every stops entry, and write its printed key after `issue:`; the area is `ADLC` for a follow-up that changes ADLC.
Close asks no question about a follow-up: the operator changes its priority, area, or kind, merges a duplicate, or closes it in Linear.
When a follow-up item names no issue key (and is not `None`/`Deferred`/`Not filed`), `finish` on `close` prints an informational note instead of refusing completion.
When the feature has no linked issue and `.adlc/config.yml` configures no `linear.team`:
Make no Linear call, omit `issue: <KEY>`, let `finish` on `close` complete with no unfiled follow-up note, and list these follow-ups for the operator in plain words at the end of the feature.
A proposed rule change is a child issue (or follow-up item without Linear) that holds the rule text; close changes no rule.>
