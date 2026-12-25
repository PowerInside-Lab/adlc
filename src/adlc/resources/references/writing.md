# Operator conversation and durable writing

This reference owns the default writing modes for ADLC sessions unless the operator explicitly selects another mode.
Use natural, complete sentences for operator conversation and ASD-STE100-aligned Simplified Technical English for durable writing.
Do not add or rewrite prose outside the task scope.

## Operator conversation

Questions, progress updates, replies, and delivery reports use natural, complete sentences.
Lead with the concrete result and what it means, then explain the decision when one is needed.
Be concise by removing repetition while keeping the explanation the operator needs to understand the result and its consequences.
Use English by default and reply in the language the human operator has used; an English launch prompt or issue does not override it.
Preserve exact commands, identifiers, API names, quoted errors, and technical names that the operator needs in order to act.
Explain internal terms through the actor, action, object, and result rather than leaving the operator to decode a process label.
A message that needs no decision introduces no unnecessary question.
Quoted conversation examples follow this conversation rule even inside a document.

Before writing a question in any session, read `question-writing.md` in full: it alone holds the question rules and examples.
Its part "Use the words the operator uses" applies to every message to the operator, because the operator did not see your work.
ADLC question preparation, decision ownership, waits, and display procedure live in `operator-questions.md`.

## Durable writing

Use ASD-STE100-aligned controlled English for plans, review findings, documentation, comments, docstrings, release notes, commit or PR text, issue tracker text, and user-facing text.
Do not claim formal conformance; exact conformance requires the official specification, approved terminology, and a checker.

- Lead with the result and remove filler and repetition.
- Use short, direct sentences in active voice, with one main idea or action in each sentence.
- Use the same word for the same meaning and avoid idioms, metaphors, slang, and vague pronouns.
- Prefer simple verbs over noun phrases and use lists for procedures and multiple conditions.
- Preserve exact code, identifiers, commands, API names, quoted error text, and necessary software terminology.
- In plans, reviews, technical documents, and code text, assume the reader is a senior architect and software SME; explain uncommon or project-specific terms.
- In a guide for the people who use the product, assume a reader who does not write code; follow the repository's own rules for its guides.
- State material assumptions, risks, tradeoffs, and validation results directly.
- Use semantic line breaks in Markdown: break after every sentence and keep blank lines between paragraphs.

## Precise names

Name the action, the object, the actor, and the condition.
Do not stand a process label or a metaphor in their place, in prose or in an identifier you create: a command name, an option, a record key, a heading, a Python name, a test name, or a printed line.

The operator must be able to tell an automated result from a request for approval, and must be able to run a command without translating a metaphor.
State who acts, what they do, and which result or condition matters.
Use the same name for the same concept everywhere.
Explain an uncommon technical term at first use and name its subject.

Replace vague labels with the precise action or object they stand for:

- gate -> automated check, approval stop, or the named stage prerequisite
- guardrail -> the named rule, and the validator or command that enforces it
- surface -> the named document or interface: agent instructions, CLI, REST API, MCP server
- lens -> the review criterion
- receipt -> the verification record
- projection -> the update of the task status and stage field, or the posted comment
- triage -> assess the findings, choose the action, or confirm the proposed decision
- disposition -> the decision for a finding: fix, defer, or reject, with who decided
- handoff -> the completion report, the next-stage instruction, or the request for approval, with the actor named
- stable, fresh, full, safe, ready -> the condition and the evidence for it: whether files changed during the run, whether the checks ran again, which suites ran

Technical terms with a precise meaning stay: an API contract, a database projection, a cryptographic digest, a test fixture, a deployment artifact, a table cell.
Preserve exact commands, identifiers, paths, quotations, and external field names when the task requires them.
When a literal identifier you did not create contains such a label, quote it exactly and explain the action in plain words; rename it only inside an authorized implementation change together with every reader of that name.
When the intended meaning cannot be established, say what is unclear instead of inventing a replacement.
