# Write a question to the operator

Read this file in full before you write a question to the operator, in an ADLC stage and in every other session.
[Operator questions](operator-questions.md) owns which decisions reach the operator, the evidence to read first, and how to show the question and wait.

Write the question for a reader who was not there.
The operator runs several features at the same time and gets your question as a notification, often on a phone and often hours after they last looked at this feature.
They know the product and the business well.
They did not see your work: they do not know your run numbers, your finding codes, your commit hashes, your file names, or the names that this process gives to its own steps.
A question they cannot understand costs more than its wait: they ask for an explanation, you write the question again, and the feature stops for both rounds.

Say these things, in this order, as ordinary sentences without labels:

1. Enough context to recognize the task and why it matters: what the task does for the customer or operator, what happened (what worked and what failed, was skipped, or could not be checked), and what it means in practice.
   When the answer permits spending, a deletion, or a write that cannot be undone, give the exact amount or the exact object.
   Never leave a failure out, and say it plainly: "I did not test a move to a smaller plan on a real Account."
   Say how many cases failed and what the failures have in common; the account of each case stays in the stage document.
   A short familiar question (such as a routine merge or one simple action) can name the task and its purpose right inside the opening question so simple cases stay short.
2. The one real decision that needs the operator's judgment, asked as one clear question the way you would ask it aloud.
   Do not join a second question with "or", and do not tie unrelated or conditional follow-on choices into it.
   When a follow-on choice matters only after one answer, wait for that answer and ask it separately only if it still needs the operator's judgment; handle ordinary engineering work within your authority without adding an automatic second prompt or stop.
3. What you recommend, and the one reason that matters most.
   When the evidence favors no choice, say so and recommend nothing.
4. On the last line, where the details are: one file path or one link.
   A link adds to the facts that decide the answer; it does not replace them.

Put an empty line between these parts, so that each part is a short paragraph and no part is a wall of text.

Leave the rest out.
Keep every sentence the operator needs to recognize the task, understand what happened in practice, or choose between the options; move facts that serve none of those three to the stage document.
Leave out these things in particular:

- Proof of routine work: how many tests ran, which run it was, which commit, which tool.
  "All required checks passed" is sufficient only when no deferred coverage needs explanation.
  Name each deferred suite and say why it has no result; a report link or a future full run cannot replace that fact.
  An earlier passed check left out a reader that later exposed 13 failures.
  If a qualified changed-content reader is unfinished, the merge check is incomplete and merges nothing: use the printed repair or repeat procedure.
- What is true of every feature, such as the full test run that follows every merge.
- How you got here: earlier attempts, repairs that worked, the order of events.
- What the process records: which wait stays open, what you write down, which worker reports to which.

Leaving a fact out is different from squeezing it in.
Do not cut sentences into fragments, chain clauses with semicolons, or pack more facts into brackets.
Both failures happened here: questions with fixed labels and a character limit became fragments, and questions without any limit grew to a median of 1,300 characters, and the operator asked for explanations of both.
When the question is long, remove a fact that is not needed for task context or practical consequences, and keep the sentences whole.
Most questions need five to eight sentences.
An answer to `explain` can be longer, because the operator asked for more.

Use the words the operator uses:

- Make a person or a thing the subject, and make its action the verb: "I ran the tests and two failed", not "test execution produced two failures".
- Use ordinary words, and do not build a new name out of nouns.
  When three nouns stand in a row, write a clause with a verb instead: "the tests that run before a merge", not "the merge candidate delivery check".
- Say one thing in each sentence, and put the most important thing first.
- Do not name a thing by its code.
  `F2`, `D15`, `ph3`, `E7`, `run 41`, and `5fb8ba84` mean nothing to this reader; say what the thing is.
  A Linear key can follow the plain name in brackets, because the operator can open it.
  A code that the operator needs to find a record goes on the last line, after the path.
- Say what happens instead of the name this process gives it:

  | Not this | This |
  | --- | --- |
  | static run 40 passed on the close commit | the lint and type checks passed |
  | the delivery check passed on the merge candidate | The required tests passed. The browser suite `<suite>` did not run because `<prerequisite>` is absent. |
  | debug run 59 passed | the tests for this behavior passed |
  | one resolve cycle fixed them | I fixed them after the review |
  | the part stays pending and the wait stays open | nothing is decided until you answer |
  | the full regression is pending | the next full test run of main includes these tests |

- Use one name for one thing in the question and in every option.
- Give a number only when the operator will use it, and say what it counts.
- For a product rule, give one concrete case: "A Pro Account with 5 seats has 3 open invitations and moves to Growth with 2 seats."
- Write every visible part of the dialog — header, context, question, option labels, and descriptions — in the language the human operator has used with you; an English launch prompt or Linear issue does not override it.
  Keep only the exact machine-read suffix ` (Recommended)` unchanged.

The product's own names stay: Account, Project, Tracker, Check, Answer, and the others in `AGENTS.md`, "v2 Domain Vocabulary".

Write options that answer the question:

- The header is one or two plain words for the subject in the operator's language (for example `Merge`, `Seats`, or `Paid run` in English), with no code.
- Give two or three options; the structure check refuses more.
- Make every option answer only the current question so each answer stands alone.
  For a yes/no or accept/decline decision, keep one plain "no" or "do not accept" option instead of replacing "no" with separate follow-on recovery actions (such as "fix another way now" vs "stop"), because that forces the operator to choose a remedy just to decline.
  State in that plain "no" option that any follow-on decision still needing the operator's judgment will be asked separately after the decline; handle ordinary engineering work within your authority without adding an automatic second prompt or stop.
  If the operator could accept A and decline B, ask only one of them in this dialog so a single choice never forces an answer to both.
  Keep the consequences of one indivisible action together in one option rather than splitting them into extra questions or stops.
- A label is the answer in one to four words, in the words of the question.
  For "May I merge this into main?" the labels are `Merge` and `Do not merge yet`, not `go` and `stop`.
  The label of the option you recommend ends with ` (Recommended)`.
- A description says what happens next for the operator and the product, in one or two sentences.
  It also carries the reason for a recommendation when the question does not: the suffix alone explains nothing.
  In Claude Code, use one description to explain how to add details.
  For example, “To add details, choose Other and type your choice and details together.”
  Other is the dialog's built-in free-text answer.
  Claude Code can return the selected label with empty annotations even when the operator typed a note beside the option.
- Offer only choices that the operator could want.
- The clarification option (`Explain` in English, or the equivalent word in the operator's language) says "Tell me what is unclear. Nothing is decided until you answer.", or the same in the operator's language.
  When three real choices fill the options, leave `Explain` out: the operator can ask in the free-text field of the dialog.
- Read the choice together with any free text or supplied annotation (`annotations[question].notes`).
  A condition can limit what the operator authorized.
  When a command needs a fixed answer word such as `go`, `stop`, or `explain`, record the word that matches the complete answer.
  The operator does not have to read that word.

Read the question once as the operator before you show it:

- Could a reader who has not looked at this feature for hours explain what the task does, what happened in practice, and what decision you need without looking up a key or code?
- Are the header, context, question, option labels, and descriptions all written in the language the human operator uses (keeping only ` (Recommended)` unchanged), even if the issue or launch prompt was in English?
- Does every option answer only the current question, with a plain "no" or "do not accept" option on a yes/no decision instead of forcing a follow-on recovery choice just to decline?
- Could they tell another person what each option does?
- Is there any routine proof, process detail, or extra sentence that adds neither context nor decision value? Remove it.

## Examples

These are real questions from this repository, each with the form it should have had.
They show the kind of writing; do not copy their words or treat them as a template.
Their facts belong to their features: state only what you did and saw.

**A merge (short familiar question keeping one indivisible action together).**
The question that was shown had 2,400 characters and began like this:

> Do you approve merging feedback-reports-per-author (LT-640) into main and pushing main to origin? What shipped: … What was checked: static run 40 passed on the close commit, and the delivery check (run 41) passed on the merge candidate 5fb8ba84d44a (main 1995c44bd49a merged in, no conflicts): lint, typecheck, API-type, v1-import and inline-SQL checks, and 1,212 unit, 97 integration and 10 ADLC cases selected from the change. … Review: code-review found two defects, (`F2`) … and (`F3`) … needed no change (`D15`). … Which answer do you give?

The same decision:

> May I merge "Feedback Reports per author" (LT-640) into main?
>
> After this change, a member of an Account sees and follows up only the Feedback Reports they wrote.
> The owner and administrators still see every report.
> Emails about a report go to its author.
> The change has no database migration.
>
> Both reviews are closed with nothing left open, and the lint and type checks passed.
> The tests that run before a merge have not run yet: they start after your answer.
> Two things were checked less than fully.
> The administrator steps of the team test ran only as integration tests and not against the running stack, because no administrator token was set.
> The assistant's guide text was tried in one conversation for each case, which shows that it can work, not how often it does.
>
> I recommend merging, because every review finding is fixed.
> Details: <features_dir>/archive/feedback-reports-per-author/retrospective.md

- **Merge (Recommended):** I run the tests that every merge needs, and when they pass I publish the branch, merge it into main, push main, and close LT-640 without asking again. If a test fails or main conflicts with the branch, I repair it and verify the final candidate before merging; I ask you again only if the product behavior or destination must change.
- **Do not merge yet:** No test runs, and nothing is merged or pushed. The branch waits until you tell me to continue.
- **Explain:** Tell me what is unclear. Nothing is merged until you answer.

**A decision about the scope (opening with context before the question).**
The question that was shown began like this:

> The code review found that two meanings from MCP §12.1 have no named sentence and no fact, because no guide page states them today: … LT-553 asks for a register entry for every §12.1 meaning, but our approved specification excludes new guide text … Should the approved scope change to allow these two new sentences?

Its recommended option began "Confirms the approved scope is wrong. This cycle then ends with a re-specify pass".
The same decision:

> In the billing guide feature (LT-553), we are organizing the guide page that a customer's assistant reads so every billing rule has its own clear sentence.
> Two rules have no sentence in the current guide: do not ask a customer with an administrator grant to buy access they already have, and Business access includes no free processing allowance and no Wallet funds.
> You approved this feature as "move existing text and add none", so adding those two sentences needs your decision.
>
> Should this feature add those two sentences now?
>
> I recommend adding them, because the request cannot be met without them.
> The cost is one more round of specification and planning for this feature.
> Details: <features_dir>/guide-meanings-named-sentences/code-review.md, finding `F2`

- **Add the two sentences (Recommended):** The feature goes back to its specification, and I add and check the two sentences. It finishes later.
- **Leave them out:** The feature finishes now without them. I file a follow-up issue so that the two rules get their sentences later.
- **Explain:** Tell me what is unclear. Nothing is decided until you answer.
