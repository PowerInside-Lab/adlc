# Tests

This reference is the one owner of the test rules: which tests a change writes and keeps.
It applies to ADLC tests and to the repository's product test suites.
Stage files and `AGENTS.md` cite it and do not restate it, because a copy of a rule in a stage file changes apart from its owner, and no check finds the difference.

## Read at

One row for each operation that applies the test rules, with every section that it reads.
The brief parses this table, so the table is the one owner of the mapping: an operation without a row does not read this file.

| Operation | Sections |
| --- | --- |
| specification | Instead of a test |
| spec review | Standard; ADLC keep list; Product keep list; Instead of a test |
| plan | Standard; ADLC keep list; Product keep list; Refusal proof; Instead of a test |
| plan review | Standard; ADLC keep list; Product keep list; Refusal proof; Instead of a test; Reviewer check |
| implement | Standard; ADLC keep list; Product keep list; Refusal proof; Instead of a test |
| code review | Standard; ADLC keep list; Product keep list; Refusal proof; Instead of a test; Reviewer check |
| resolve | Standard; ADLC keep list; Product keep list; Refusal proof; Instead of a test |

## Standard

A test stays only when it protects an item of the keep list that applies to it, and a failure would otherwise go unseen.
The ADLC keep list applies to ADLC tests, and the product keep list (extended by `.adlc/rules/tests.md` when present) applies to product tests.
A behavior that no item covers gets the evidence of "Instead of a test", and no test.

These protect nothing: text (printed sentences, messages, instruction prose, composed guidance, documents), the code's own constants, list lengths, sizes, prices as literals, output snapshots, imagined mistakes (a programmer's mistake that never occurred), tests of test helpers, and `match=` on a message.

A defect that a review found before the merge is not by itself a real failure (ADLC item 7, product item 8).

The reason: LT-1043 removed 2,471 of 3,111 ADLC tests that protected no item (other behavior 1,785, imagined mistakes 278, text 225, values 110, dead code 34, and 39 formerly classified as critical, mostly duplicates).
Their main source was the process: a review finding led to a fix, and the fix led to a new test.
In October, 662 test functions pinned wording, counts, sizes, or snapshots; such tests caused 44 of 65 non-ADLC batch failures, and a rule in `AGENTS.md` against them did not stop their growth.
The product tests show the same signs (LT-1058): 795 assertions against a string literal of 25 or more characters, 525 `pytest.raises(..., match=...)`, and 75 `len(...) == <number>`.
A test that protects nothing costs time in each run and blocks correct changes: the size test of `SKILL.md` caused a "do not ship" code review and one more resolve pass (LT-1035).

## ADLC keep list

1. A delivery to `main` without the operator's approval, or of a tree that the check did not test.
2. A loss or damage of a committed record: the feature record, the verification evidence, or the batch records.
3. A paid run or a provider call outside the approved budget.
4. A secret in a committed file or in Linear.
5. A stop, reset, or removal of work that still runs or is not committed.
6. A false pass: a check reports a pass while a required test did not run or failed.
7. A failure that really occurred and can occur again: the test names its issue or record.

## Product keep list

Project-specific product keep-list items live in `.adlc/rules/tests.md` when present.
In the absence of project overrides, keep only product tests that protect:

1. Billing, money, or irreversible side effects.
2. Data integrity and migration survival.
3. Access control, tenant isolation, and secret handling.
4. Machine-read contracts (APIs, schemas, webhooks, wire protocols).
5. Observable customer results defined by the specification, without pinning prose wording.
6. Performance bounds that prevent superlinear regressions.
7. Budget guards and false-pass prevention.
8. A real failure that occurred and can occur again, named by its issue or record.

## Refusal proof

A test that expects a refusal checks the error type or code, and that the refused action did not happen: no write, no changed state, no started process.
It does not check a message, because a message check pins wording.
A new refusal test, or one whose refusal check changed, also shows that its own check refused, in one of two forms:

- a control step in the test passes the same input with only the protected condition changed, and the action happens;
- a recorded run in the operator note (invocation, exit status, and result) shows that the test fails when only the protected check is disabled.

The reason: in LT-1043, kept tests that lost their message check passed on an earlier, different refusal (an invalid fixture, an active status, or a pending approval), and only such runs found it.

## Instead of a test

A behavior that no item covers gets a recorded command run in the operator note: the invocation, the exit status, and the observed result.
The run proves the change once, adds no time to later runs, and blocks no later change.

A done-when item of a specification states an observable behavior (a result, a state, a refusal, or a number for given rows), not a wording, because a test asserts what a done-when item specifies, and a wording there becomes a text test.
When the request requires an exact text, the item keeps the text for the acceptance trial, and a test checks the text only when another program reads it (product item 4).

## Reviewer check

Each new or changed test or parametrized case that protects no item of its keep list is a finding, and so is a new or changed refusal test without its refusal proof.
In a plan review, this applies to each test that a phase names.
State the correction: remove the test, assert the protected behavior, or add the refusal proof, in the form for the stage (`templates/review.md`):

- Plan review writes `Fix:` items under `## Author fixes`; implement applies them without a resolve round.
- Code review writes `Fix:` items when another ordinary finding already opens resolve; resolve applies them without finding-decision rows.
- Code review with no other ordinary finding writes one grouped Low ordinary finding `F<n>` that lists the test fixes, with `Scope revision: none`, no `Class:` line, and `Proposed decision: fix now`.

When the author states the item that the test protects (in the test, the plan, or the operator note), and you find that the test does not protect it, write an ordinary finding instead.
The reason: plan corrections need no resolve round, and an existing code resolve can apply test corrections in the same pass; without one, a grouped Low finding opens one resolve with no operator question and verifies changed tests before accept, because close stays documentation-only.
A disputed item needs a decision, and only an ordinary finding carries one.
