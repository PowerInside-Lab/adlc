# Operator questions

This reference owns how an agent prepares, checks, shows, and explains a question to the operator.

In Lead mode, the question hook first checkpoints the current revision, pending action, and existing decision references through the bound Lead.
The operator answers in that Lead terminal.
Resume retains an unanswered decision; neither a background notice nor repeated resume supplies its answer.

Only a decision of the closed operator list reaches the operator; the rule `operator-decides` in `SKILL.md` owns the list, and its keys mean:

- `direction-check`: the direction check, or the confirmation where no direction check came first.
- `approval`: an approval that the stops entry or the plan declares, and a cancelled or transferred phase.
- `question`: a question of a class that the stops entry asks.
- `finding-decision`: a finding decision that the stops entry reserves.
- `risk-acceptance`: a risk acceptance, a review skip included.
- `acceptance`: the operator's verdict on the trial.
- `merge`: the answer to the merge question.
- `stop-or-resume`: a stop answer, a resume after it or after an exhausted attempt chain, and a start beside open blockers.
- `paid-run`: an increase needed when no dollars are available at a start or a run reached its stop with work remaining ([Feature spending budget](record-protocol.md#feature-spending-budget)); real-money payments and remote stack runs retain a separate question each time.
- `outside-service`: the limits, credentials, and availability of an outside service, Orca included.

Manual execution makes the operator the coordinator, so the operator also follows `Next →` and switches the model.
A worker that cannot continue without a decision of this list opens it with `./adlc question add`, shows it in its own terminal with its question tool, records the answer with `./adlc question answer --by user`, and continues the stage in the same session; the coordinator shows no stage worker's question.
A worker that cannot repair a failure of its own work, which no decision of the operator removes, reports it with its reason through `worker_done --outcome failed`, and the coordinator repairs it or resets the stage.

## Read the evidence first

Before asking, read the relevant finding and enough supporting evidence to explain the choice.
Read only what the decision needs, including an earlier decision that changes the available actions.
A compact finding title is an index to that evidence, not a substitute: asking from the title made the operator reconstruct facts the worker had not read.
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

Both native tools mark a recommended option with the exact suffix ` (Recommended)`.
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
Claude Code runs it through `PreToolUse` for `AskUserQuestion`; a Codex agent pipes the `request_user_input` payload of its text question into it, because ADLC turns the Codex form off.
The same checks apply to ordinary repository sessions without a feature workspace.
Keep one question object, two or three options, nonempty required text fields, and at most one recommended suffix.
Unrelated tools pass unchanged; malformed matching input returns the first violated rule.
The structure rules read no branch, feature record, or trial report.
A refusal displays no dialog and records nothing; correct the structure and check again.
A passed Claude Code check records the display: in a feature worktree under Orca, the hook opens the record of the shown question, and the terminal's tab title gets ` · waiting for you`.
A passed Codex check records nothing yet, because it runs before the question is on the screen: it saves only a digest of the question, and the record opens when the turn ends with that question as one line of its last message.
Structural validity does not prove clarity, factual accuracy, one meaningful decision, or complete consequences; instruction evaluation and review assess those properties.
Trial freezing, evidence fingerprints, part bindings, and answer-recording prerequisites remain in lifecycle commands.
[Harness hooks](orca.md#harness-hooks-and-manual-codex-sessions) covers ordinary sessions and the coordinator's hook loading.

## Show the question and wait for the answer

A failed check reaches the operator only through a decision of the closed list, such as a paid run; then state the relevant failure, what repairs were attempted, and what remains unknown.
Every repair remains the agents' responsibility under `question-policy` and `operator-decides`.

A question to the operator exists only when the question tool shows it, or when a Codex turn ends with its checked question as one line of its last message.
The hook of that display writes the record of the shown question, the one statement that the operator has a pending decision, and the operator waits from that display until the answer (`coordinator-contract.md`).
The record closes at the operator's answer: the dialog's answer, or the operator's next message in that terminal; a dialog that closes with no answer, and a message that Orca or ADLC sends to the terminal, close nothing.
No command opens or closes an operator wait around a question, and any other question typed as plain text has no record, so no control waits for it.
A Grok agent has no question hook, so its question has no record and reports show `unavailable` for human wait.
An Antigravity author uses its native question tool (`ask_question`) and has no question hook or `.operator-question.json` entry; when Antigravity author commands (`decide`, `question answer`, `approve`, `confirm`, `finish`, `resolve-pass`, or Lead session handover, with initial availability probed at `begin`) save the record, ADLC reads answered `ask_question` timestamps from the verified session transcript (`transcript.jsonl`) and writes closed `human-wait` rows without storing question or answer text, or marks human wait `unavailable` when the transcript cannot be read.
Coordinator `orca record` copies only `.operator-question.json` hook entries and does not read Antigravity transcripts.
Before a reset, stop, usage-limit switch, or next writer, ADLC reads `observation.agentWait` from Orca's `worker-show` for that assignment.
A non-null value holds the worker; null permits the ordinary checks.
An absent field or an unmatched Dispatch holds automatic reset and stop with an inspection command, because Orca could not check the wait.
A proved exit or a closed terminal releases this hold, and unavailable wait evidence does not block an accepted completion.

The worker owns the explanation and its factual accuracy, and asks in its own terminal in manual and driven execution alike (`coordinator-contract.md`).
Use the harness's native question tool to ask the operator; a Codex presenter asks in plain text instead.
Outside Plan mode, Codex 0.164.0 closes its `request_user_input` form after 120 seconds with an empty answer, and no setting changes that, so an operator who was away never saw the question.
ADLC therefore launches Codex with that form turned off (`features.default_mode_request_user_input=false`).
The Codex presenter writes plain-language context paragraphs when needed, a header, one natural question, and two or three choices, each a label and its consequence.
It checks that question first: it pipes the `request_user_input` payload that the form would have received into `./adlc hook operator-question`, where exit 0 passes and exit 2 names the violated rule.
It places any multi-paragraph context above the checked one-line question in the final message of its turn, writes the checked question as one line so turn-end line matching opens the record, puts the header and the choices on their own lines, and ends the turn without `worker_done`.
The operator answers in that terminal's input line, and the reply is the answer; the wait has no time limit.
Stop dependent work while a required answer is pending.
An async response, an empty result, cancellation, a timeout, or a preselected choice cannot answer a required decision or grant approval or acceptance: none proves the operator took the required decision.

A Claude Code presenter calls its `AskUserQuestion` tool directly, with no command before or after it: the tool's hook checks the question and records its display ("The structure check").
Put the plain-language context, practical consequence, and one question inside the dialog's `question` text (as short paragraphs separated by blank lines) rather than only in preceding chat text, because a notification or dialog view can hide earlier chat text.
After an empty, timed-out, or cancelled return, the decision stays pending and no answer exists; the operator's next message in that terminal, or an explicit request to show the question again, decides what follows.
No coordinator terminal input is available on the installed transport, because it cannot prove that a restoration request would neither append to nor submit operator text.

Use the native dialog, or the Codex final message, for required questions, approvals, and acceptance.
For acceptance, request the operator's verdict through an explicit submitted option, the dialog's free-text input, or the Codex input line.
Only the actual answer grants acceptance; the offered wording does not establish review.
For an optional question that improves the work, an empty answer proceeds with the stated default and grants no approval.

## When the operator asks for an explanation

Offer `explain` as a clarification response.
When the operator asks for plain language or more context, identify the missing fact, read supporting evidence as needed, and rewrite the explanation and affected choices in the operator's language.
Explain it as you would to a colleague who has just walked in: start from what the feature does for the customer, then the problem, then the choice.
Keep the same decision pending, show the improved question again the same way, with the question tool or as the last message of a Codex turn, and record no approval or decision until the substantive answer arrives.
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
