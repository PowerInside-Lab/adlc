# Threat model — <feature-slug>

<One sentence: what this feature adds or moves that a threat model has to consider.>

## Assets

| Asset | Why it is worth attacking |
| --- | --- |
| <what the feature stores, moves, or authorizes> | <what an attacker gains> |

## Trust boundaries

| Boundary | Direction | What crosses it | Who controls the other side |
| --- | --- | --- | --- |
| <the boundary this feature adds or moves> | <inbound / outbound> | <the data> | <the actor> |

## Threats

### T<n> — <one-line title>

- Attacker: <anyone | customer | operator | infrastructure> — <the precondition they must already hold>.
- Impact: <data | product | evidence> — <the worst direct result>.
- Action: <act | attend | track-with-trigger | track> — the cell `references/security-severity.md` yields.
- Mitigation: <the control, and where it is implemented>.
- Test: <the test that proves a control at a trust boundary, or the statement that none exists yet>.

## Residual risks

| Risk | Why it is accepted | Who accepted it, and when |
| --- | --- | --- |
| <what remains> | <the reason> | <the decision id> |
