# Operator questions

This reference owns how an agent prepares, checks, shows, and explains a question to the operator.

The question hook first checkpoints the current revision, pending action, and existing decision references through the bound Lead.
The operator answers in the Lead terminal.
Resume retains an unanswered decision; neither a background notice nor repeated resume supplies its answer.

Only a decision of the closed operator list reaches the operator; the rule `operator-decides` in `SKILL.md` owns the list, and its keys mean:

- `direction-check`: the direction check, or the confirmation where no direction check came first.
- `approval`: an approval that the stops entry or the plan declares, and a cancelled or transferred phase.
- `question`: a question of a class that the stops entry asks.
- `finding-decision`: a finding decision that the stops entry reserves.
- `risk-acceptance`: a risk acceptance, a review skip included.
- `acceptance`: the operator's verdict on the trial.
- `merge`: the answer to the merge question.
- `stop-or-resume`: a stop answer, a resume after it, and a start beside open blockers.
- `paid-run`: an increase needed when no dollars are available at a start or a run reached its stop with work remaining ([Feature spending budget](record-protocol.md#feature-spending-budget)); real-money payments and remote stack runs retain a separate question each time.
- `outside-service`: the limits, credentials, and availability of an outside service, Orca included.

When the Lead cannot continue without a decision of this list, it opens the decision with `./adlc question add` and shows it in its own terminal with its question tool.
Record the answer to an open question with `./adlc question answer <slug> <Q-id> --decision '<complete answer>' --by user`.
When the question proposed a default, add `--default-accepted true` if the answer kept it or `--default-accepted false` if the answer changed it.
Continue the stage in the same session.
A critic asks nothing: its questions return in its report.
A failure that no decision of the operator removes is the Lead's to repair; when it cannot, it finishes the run as `failed` with the reason.

## Read the evidence first

Before asking, read the relevant finding and enough supporting evidence to explain the choice.
Read only what the decision needs, including an earlier decision that changes the available actions.
A compact finding title is an index to that evidence, not a substitute: asking from the title made the operator reconstruct facts the agent had not read.
State only what the evidence establishes, and name missing evidence explicitly.
A completed review establishes its findings and scope; the location of remaining risks and when they might be discovered remain unknown.
Describe future checks as planned evidence, without predicting what they will reveal or cover, because their results are not observed yet.
Keep claims about costs within the observed evidence, because an unstarted action does not establish the cost of either choice.
A check that has not run is pending evidence; including a change does not authorize skipping its checks.
Describe a check as omitted from delivery only when the actual choice or evidence says it will be omitted.

## Write the question

Read [question-writing.md](question-writing.md) in full before you write a question: it is short, and it alone holds the writing rules and real questions with the form they should have had.

## One decision in each dialog

Use one native question object for one decision, including reserved finding decisions and ordinary product questions.
One question object with two or three options still violates this rule if its options combine unrelated or follow-on choices: each option must answer only the current question so the operator is never forced to answer two choices at once.
For a yes/no or accept/decline decision, keep a plain "no" option instead of splitting "no" into separate follow-on recovery actions; wait for the answer and ask a follow-on decision separately only if it still needs the operator's judgment, while handling ordinary engineering work within your authority and adding no automatic second prompt or stop.
Several effects of one indivisible action remain one decision.
Present independent decisions in separate dialogs and record each substantive answer with `./adlc question answer` before starting the next decision, because a dialog that combines independent decisions can hide the next one.
Clarification or an empty response keeps the same question pending.
Keep full trial logs and command tables in the owning stage document.

## Recommendations and acceptance verdicts

Mark a recommended option with the exact suffix ` (Recommended)`.
At most one option has that suffix.
A supported stop recommendation is permitted when its reason and consequences are explicit.
The earlier ban followed an operator selecting a recommended stop by mistake; suppressing a justified recommendation does not remove that selection risk.
Explain which work stops and what resumption requires, then follow the existing stop and resume procedure after an actual answer.

For acceptance, identify the part by its number and the count of parts.
Identify the interface the trial checked and distinguish it from any interface that was not tried, because a command result cannot prove a native-dialog display or a browser screen.
An explicit submitted verdict option is the operator's answer and can be recorded exactly.
A recommendation or preselection without submission grants no acceptance.
Require decisive evidence and a submitted answer for the bound part.
Selecting `Report a defect` without a description keeps the same part and wait pending.
Ask for the missing description within that decision, record the operator's substantive words, and file the finding; the label alone supplies neither a defect nor a verdict.

## The structure check

`./adlc hook operator-question` checks the question structure before presentation.
Claude Code runs it through `PreToolUse` for `AskUserQuestion`.
An ADLC-launched Codex Lead runs it through `PreToolUse` for `request_user_input_async`.
The same checks apply to ordinary repository sessions without a feature workspace.
Keep one question object, two or three options, nonempty required text fields, and at most one recommended suffix.
Unrelated tools pass unchanged; malformed matching input returns the first violated rule.
The structure rules read no branch, feature record, or trial report.
A refusal displays no dialog and records nothing; correct the structure and check again.
A passed Claude Code check records the display: in a feature worktree under Orca, the hook opens the record of the shown question, and the terminal's tab title gets ` · waiting for you`.
The Codex check checkpoints the Lead before display.
The successful `PostToolUse` opens the entry with the panel call ID and a digest of the title.
The terminal reply carries the call ID.
Orca can instead quote the title above the answer, so ADLC compares its digest.
For the text fallback only, the check saves a digest and the entry opens at turn end when a line matches.
Structural validity does not prove clarity, factual accuracy, one meaningful decision, or complete consequences; instruction evaluation and review assess those properties.
Trial freezing, evidence fingerprints, part bindings, and answer-recording prerequisites remain in lifecycle commands.
[Harness hooks](orca.md#harness-hooks-and-manual-codex-sessions) covers how a session loads these hooks.

## Show the question and wait for the answer

A failed check reaches the operator only through a decision of the closed list, such as a paid run; then state the relevant failure, what repairs were attempted, and what remains unknown.
Every repair remains the agents' responsibility under `question-policy` and `operator-decides`.

A question to the operator exists only when the question tool shows it, or when a Codex turn ends with its checked question as one line of its last message.
The hook of that display writes the record of the shown question, the one statement that the operator has a pending decision, and the operator waits from that display until the answer.
That record, `<features_dir>/<slug>/.operator-question.json`, which Git ignores, holds the terminal, the session, the harness, the decision, and the instants of the display and the answer, and no text of the question or the answer.
A repeated display of the same question keeps the open entry and its first display instant.
The next author command writes each answered entry into the lifecycle record as one closed `human-wait`; a question after the close entry, such as the merge question, is shown and not written there, because it lies outside the execution window (`close.md`).
For a Codex panel, `UserPromptSubmit` closes the entry only on a nonempty reply to that panel.
For a separate terminal message, the hook keeps the latest submission time and leaves the entry open.
Recording a user decision in the same terminal and session closes that entry at the submission time.
Restoring the panel after an unrelated message discards that message's time.
For a Claude Code dialog or the Codex text fallback, the dialog answer or the next operator message in that terminal closes the entry.
An empty dismissal or an automated notice leaves it open.
No command opens or closes an operator wait around a question, and any other question typed as plain text has no record, so no control waits for it.
A Grok agent has no question hook, so its question has no record and reports show `unavailable` for human wait.
An Antigravity author uses its native question tool (`ask_question`) and has no question hook or `.operator-question.json` entry; when Antigravity author commands (`decide`, `question answer`, `approve`, `confirm`, `finish`, `resolve-pass`, or Lead session handover, with initial availability probed at `begin`) save the record, ADLC reads answered `ask_question` timestamps from the verified session transcript (`transcript.jsonl`) and writes closed `human-wait` rows without storing question or answer text, or marks human wait `unavailable` when the transcript cannot be read.
The Lead owns the explanation and its factual accuracy, and asks in its own terminal.
Stop dependent work while a required answer is pending.
Only the operator's substantive answer to this decision grants authority.
An empty result, cancellation, timeout or preselection grants none.

### Codex Lead

1. When available, call `request_user_input_async` once for the decision.
   Put the context, consequences and question in one self-contained `title` so the operator can decide from the phone.
   Give two or three string options, with the recommended choice first.
   The panel supplies free text.
2. Keep the turn open because ending it removes the interactive panel.
   The immediate `accepted` result acknowledges display only.
   While waiting, use a long interruptible sleep such as `clock.sleep` with the longest duration the tool allows.
   New input wakes the Lead, so frequent polling serves no purpose.
3. After each wake, look for a submitted answer to this question.
   If a sleep reaches its limit or unrelated work wakes you, handle any independent work and sleep again on the same panel.
   Codex CLI dismisses the panel when someone submits a separate message at the terminal input line.
   If that message leaves the decision unanswered, restore the same question once before recording any unrelated decision.
   Reuse the pending decision and its original start time.
   Leave the question available without a deadline, even overnight.
4. Read the complete reply, including free text and conditions.
   For clarification, follow the explanation procedure below.
   For a substantive answer, use the decision's existing command once before other work and continue the same session.
   After interruption, resume the Lead and check the pending decision before presenting it again.

Only when the asynchronous tool is unavailable, use the checked text fallback.
The synchronous `request_user_input` form can time out and stays disabled.
Pipe `{"tool_name":"request_user_input","tool_input":{"questions":[...]}}` into `./adlc hook operator-question --tool codex`.
Supply one object with `header`, `question` and two or three `options`, each with a `label` and `description`.
Correct a refusal and check again.
After exit 0, end the turn with the context, header, checked question on its own line and choices on separate lines.
The operator replies in the terminal input line without a time limit.

### Claude Code

A Claude Code presenter calls its `AskUserQuestion` tool directly, with no command before or after it: the tool's hook checks the question and records its display ("The structure check").
Put the plain-language context, practical consequence, and one question inside the dialog's `question` text (as short paragraphs separated by blank lines) rather than only in preceding chat text, because a notification or dialog view can hide earlier chat text.
After an empty, timed-out, or cancelled return, the decision stays pending and no answer exists; the operator's next message in that terminal, or an explicit request to show the question again, decides what follows.

### Decisions and acceptance

Use the same procedure for required questions, approvals and acceptance.
For acceptance, request the operator's verdict through an explicit submitted option, the dialog's free-text input, or the Codex input line.
Only the actual answer grants acceptance; the offered wording does not establish review.
For an optional question that improves the work, an empty answer proceeds with the stated default and grants no approval.

## When the operator asks for an explanation

Offer `explain` as a clarification response.
When the operator asks for plain language or more context, identify the missing fact, read supporting evidence as needed, and rewrite the explanation and affected choices in the operator's language.
Answer the request for context first.
For example, if the operator asks who decides when, name the person or agent, what triggers the request, who asks whom and what each decides.
Keep the same decision pending and show the improved question through the same procedure.
Record the decision or approval only after the substantive answer arrives.
Repeating the same presentation leaves the stated gap unresolved and costs another question round.
Question preparation changes no decision class, default, security action, approval object, or requirement for acceptance in the operator's own words.

## Read at

The brief parses this table: a stage without a row does not read this file, and `whole file` means every section.

| Operation | Sections |
| --- | --- |
| specification | whole file |
| plan | whole file |
| implement | whole file |
| accept | whole file |
| resolve | whole file |
| close | whole file |
