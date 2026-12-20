# Security severity standard

The one classification procedure for every security finding in the lifecycle.
Every stage that classifies one — `spec-review`, `plan-review`, `plan-security-review`, `code-review`, `code-security-review`, and the `resolve` cycle — applies the sections assigned below as written.
The `security-classification` rule carries the one-sentence summary and delegates the executable procedure here.

The procedure is deliberately closed: three pre-filters, two closed questions, one lookup.
A closed procedure gives the same result in every agent and every tool; a judgment word does not.

Every security finding, in every ADLC stage and for every risk class, is classified by the following procedure.
The result of the procedure is the finding's **action**, which is also its proposed `resolve` finding decision.
The words Blocking / High / Medium / Low are not used for security findings: they were never defined, so each review invented its own scale.

## Contents

| Section | What it owns |
| --- | --- |
| Step 0 — Pre-filters in order | Ordered pre-filters |
| Step 1 — Two closed questions | Attacker and impact choices |
| Step 2 — Read the cell | Action matrix |
| Mandatory finding fields | Required finding fields |
| Escalation without silent de-escalation | User acceptance before lowering an action |
| Loop rules | Approval and remediation rules |
| Worked examples | Classification examples |

## Read at

Reviews read the whole file, including the classification procedure and examples.
The resolve cycle reads the three sections below; the originating review has already classified its findings.

| Operation | Sections |
| --- | --- |
| review | |
| resolve | Mandatory finding fields; Escalation without silent de-escalation; Loop rules |

## Step 0 — Pre-filters in order

Check in order and stop at the first match.

1. **Accepted decision.**
   If the exploit path lies inside a recorded risk acceptance (a decision in `<decisions_dir>` when configured, or in the feature's `adlc.yml`), the item is not a finding unless new evidence changes the exploit path, precondition, or impact.
   When unchanged, report it in a "Residual risks" appendix of the review with the decision ID.
   It gets no finding number and no finding decision, because a finding there re-opens a decision the user already took and the review re-litigates it.
   When new evidence changes the threat, precondition, or impact, report it with that evidence so the operator can revisit the accepted decision.
2. **Deployment state.**
   Apply the repository's deployment state (in its agent instructions):
   - If the exploit needs an environment that is not yet deployed (for example, a production-only setting before the first production deployment), the action is **track-with-trigger** with that deployment trigger.
     State `Pre-filter: deployment-state` on the finding and do not read the cell in step 2.
     Still answer Q1 and Q2 in the `attacker` and `impact` fields, because they give the cell that the finding takes when the trigger fires.
   - If the exploit applies to an active environment with live data, this pre-filter does not apply: classify it with Q1 and Q2, and name the environment repair and redeploy steps in the proposed decision.
   - A code defect is classified with Q1 and Q2 wherever it runs today.
3. **Duplicate.**
   If the same mechanism at the same location was already decided in this feature, cite the earlier finding ID.
   Do not create a new finding: one defect under two numbers costs a second remediation cycle for the same fix.

## Step 1 — Two closed questions

Every value is a word that says what it means.
A reader of one finding should not have to open a legend to learn what `B x 2` was, and a coded value read the same to a reviewer who had the legend open and to one who did not.

**Q1 — attacker precondition.** Pick the FIRST row, top to bottom, that can execute the exploit:

| Attacker | The attacker must already be |
| --- | --- |
| `anyone` | Anyone: no credential needed, or the data leaves the system without an attacker acting. |
| `customer` | A holder of an authenticated customer credential. |
| `operator` | The privileged operator: workstation shell, AWS profile, wrapper scripts, operator CLI. |
| `infrastructure` | An infrastructure or database owner: can already run arbitrary SQL, disable triggers, or change infrastructure directly. |

The privileged operator is not an attacker that work protects against: every `operator` cell is **track**, because the operator already holds the access that such an exploit needs.
Findings that needed the operator's own access once landed as Blocking and cost remediation cycles that reduced no risk.
The `operator` answer stays, so a finding records that precondition.

**Q2 — worst direct result.** Pick the FIRST row, top to bottom, that applies:

| Impact | What is at stake |
| --- | --- |
| `data` | Customer data, credentials, secrets, or money: exfiltration, corruption, or unauthorized spend. |
| `product` | Product state or availability: unauthorized mutation, wrong published data, denial of service. |
| `evidence` | Evidence quality only: audit rows, logs, chronology, internal consistency, defense in depth. |

## Step 2 — Read the cell

| Impact ↓ Attacker → | `anyone` | `customer` | `operator` | `infrastructure` |
| --- | --- | --- | --- | --- |
| `data` | **act** | **act** | track | track |
| `product` | **act** | attend | track | track |
| `evidence` | attend | track-with-trigger | track | track |

| Action | Meaning |
| --- | --- |
| **act** | Blocks approval. A review with an `act` finding needs the blocking verdict of its stage until the finding is fixed or the user accepts it in writing as a recorded decision. |
| **attend** | Fix inside this feature. Does not block security approval. |
| **track-with-trigger** | Backlog entry with a named trigger, recorded in the workspace. Does not block security approval. |
| **track** | Recorded in the review report. No work. Does not block security approval. |

`.agents/skills/adlc/scripts/adlc/documents.py` holds the same table as code.
No test compares the two tables, so a change to one table must change the other in the same commit.

## Mandatory finding fields

Every security finding carries three fields: `attacker: anyone|customer|operator|infrastructure`, `impact: data|product|evidence`, `action: act|attend|track-with-trigger|track`.
The `action` must equal the matrix cell.
The one exception is a finding that states `Pre-filter: deployment-state`: its action is **track-with-trigger**.
It is the only pre-filter a finding states, because the other two pre-filters produce no finding.
Completion refuses that field with any other action or another value, and it compares the action of every finding without the field with its cell, so a lowered action always names its reason.
A finding that misses a field, or whose action does not match its cell, is invalid: it carries no classification to block on, so the `resolve` cycle returns it for classification and it cannot block security approval.

If the document under review lacks the detail to answer Q1 or Q2 for a threat, classify from the worst plausible attacker and impact for that trust boundary and say that the detail is missing.
Do not guess a mitigation into existence: an assumed control lowers the cell without evidence, and the missing detail is the evidence the finding needs.

## Escalation without silent de-escalation

The user may raise any finding's action.
An agent never lowers a finding below its cell: the cell is the whole classification, and a lowered action turns the closed procedure back into the judgment word it replaced.
Not executing an act or attend action requires the user's explicit written acceptance, recorded as a decision with the residual risk stated.
A security finding with `Scope revision: addition` proposes a control that the approved scope does not contain.
The resolve asks the user one bound `security` question with the default "do not add", and the question states the finding's attacker, impact, and action, so a "do not add" answer is that written acceptance with the residual risk stated.

## Loop rules

1. Only **act** blocks security approval.
   A verdict that blocks security approval (`do-not-ship`, `must-fix`, `rework required`) is legal only while at least one act finding is open.
   Without this bound, findings that needed an attacker who already owned the database blocked security approval.
2. Re-review the agreed changes and their affected dependencies, and verify whether the decided findings are closed.
   Record newly found defects within that scope and apply their classified action, including an `attend` defect introduced by a fix.
   Classifying one is the only case in which a resolve cycle reads beyond its three sections: read "Step 0 — Pre-filters in order", "Step 1 — Two closed questions", and "Step 2 — Read the cell", because a new defect arrives with no classification and the cycle cannot invent its action.
   Omitting that defect would hide work its action requires inside the feature.
   Recording a finding does not request another full review; the existing pre-filters and confirmed resolve cycle still apply.
3. Further remediation follows confirmed finding decision, not a fixed cycle count.
   Repeated reviews can be costly, but that cost does not establish a universal limit of two cycles.
   A cycle count cannot change a finding's required action or supply the user's written acceptance.
4. Assess credible risks to money, data, and access even if a checklist or earlier threat-model table missed them.
   Do not invent speculative threats without a reachable exploit path, and when a repair exposes a substantial independent redesign with security risk, classify the risk explicitly and separate the redesign with the operator's decision rather than silently dropping the risk or expanding a narrow repair into a broad redesign.

## Worked examples

- Sentry integration exports customer prompts and PII to a third party in normal operation: `anyone` x `data` → **act**.
- An authenticated customer can amplify lock contention into pool exhaustion: `customer` x `product` → **attend**.
- A privileged operator can pass a duplicate CLI option that silently replaces an earlier value: `operator` x `product` → **track**.
- Rewriting a published row needs database-owner authority: `infrastructure` → **track** — and if a recorded risk acceptance covers the path, the accepted-decision pre-filter removes the finding entirely.
- The production load balancer keeps a plain-HTTP listener: the exploit needs the production environment, so the deployment-state pre-filter gives **track-with-trigger** "before the first production deployment", with `Pre-filter: deployment-state`.
- A staging DNS record still points a staging hostname at a released cloud address that anyone can claim: the exploit needs only staging, so `anyone` x `product` → **act**, fixed as a staging repair: correct the record and redeploy staging.
- A webhook handler in the diff accepts unsigned events, and only staging runs it today: the deployment-state pre-filter does not apply to a code defect, so `anyone` x `product` → **act**.
