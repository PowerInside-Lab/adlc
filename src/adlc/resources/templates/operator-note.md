# Operator note — <feature-slug>

<One sentence: what this feature delivers.>

- Feature: `<feature-slug>`, risk <class>, workflow `<reviews entry>` / `<stops entry>`<, linked task <URL>>.
- Branch `<feature-slug>`; `base_commit` `<sha>`; plan `<features_dir>/<feature-slug>/plan.md`.

## ph<n>-<name> — <title>

### What shipped

<What this phase actually delivered, in the order a reader needs it.>
<For each measured example in the done-when checks, give the before and after observations and their evidence references; label a missing after-result unavailable, with no successful comparison.
For a needed implementation value absent from the specification, give the measured data, value, and support, or its unmeasured decision ID, value, and reason.>

### Deviations

<Each departure from the plan, with the reason. A deviation the plan did not anticipate belongs here,
not in a rewritten plan: the plan records what was decided, this note records what happened.
Write "None." when there is none.>

### Verification

<The verification run that covers this phase, by number, with its result in one line: for example "Run 4: static checks passed; final tests pending".
The local verification record (`<git common dir>/adlc/verification/<feature-slug>.yml`) and `timeline.md` hold every field of the run, so the note never copies the printed block.
Cite the phase's derived debug run (`./adlc verify <slug> --debug`) by number with its exit code, or the reason `finish` printed when it required none.
Name each other focused test, smoke, or manual check with its invocation and exit code, and cite every failure called pre-existing by the run number of the valid base proof that matches it, recorded once with `./adlc verify <slug> --debug --base <node-id> ...`.>

### Visual evidence

<Write this section only for a phase that changes a UI input; leave it out of every other phase's note, because it has nothing to show there.
Name what was looked at and where the evidence is: each UI gallery case, each browser-suite run by verification run number with its result (`run`, `deferred` with its reason, or `failed`), and each replaced screenshot baseline with the reason for the replacement.>
