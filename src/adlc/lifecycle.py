"""The schema-4 lifecycle rules, as one callable validator.

`execution.py` beside this module owns the *shape* of a state file: the
top-level key set, the instant spelling, every interval row, and the rules that
tie rows together. This module owns the rules that depend on the ADLC itself — the audit
keys every history entry and resolve pass states, the keys that belong to a
review entry, the equality of the copies of one batch resolve pass, `seq` order,
whether a stage no review may be open before started while a review was
open, decision shape, finding-id continuity, and the security review a
high-risk feature requires before `implement` and `close`.

`validate(state)` returns both sets, so one call answers "may this state be
written?". It is pure: it parses no file, runs no command, and reads no clock.
The path-aware half of the rules — which file a slug selects, and whether a
declared document exists in the repository tree — is `workspace.py`, because
those questions need a filesystem.

Validate before writing because an invalid record would also produce an
invalid timeline.

Schema 1, 2, and 3 workspaces are frozen history. Nothing here reads
them: `execution.is_live` is the discriminator, and a caller skips a state it
rejects.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from adlc import execution, observations, workflow_rules

#: What every history entry and every resolve pass states. `started` and
#: `finished` bracket the run; `model`, `provider`, and `effort` are the audit
#: trail the close-out reads when it checks that each review ran at its stage
#: class on a provider other than the producer's.
AUDIT_KEYS: tuple[str, ...] = (
    "started",
    "finished",
    "tool",
    "model",
    "provider",
    "effort",
    "base_commit",
)
#: What every decision states. `id` is what other documents cite it by.
REQUIRED_DECISION_KEYS: tuple[str, ...] = (
    "id",
    "at",
    "stage",
    "question",
    "decision",
    "decided_by",
)
#: A history entry under `decisions`, or the reverse, is valid YAML.
#: Keys unique to each list expose the misplaced entry.
HISTORY_ONLY_KEYS: tuple[str, ...] = ("tool", "model", "provider", "effort")
DECISION_ONLY_KEYS: tuple[str, ...] = ("id", "question", "decision", "decided_by")

#: What a decision is about, which is what decides who takes it. The class is a
#: checkable property of the question, never a word for how important it feels:
#: the agent applies it, and an importance word gives a different answer in
#: every tool. `product` and `security` reach the user; an engineering question
#: reaches them only when a trigger of the stop file's structural list holds.
DECISION_CLASSES: tuple[str, ...] = (
    "product",
    "security",
    "engineering-structural",
    "engineering-local",
)
#: The class the agent owns outright: a question of this class is answered by
#: the agent, never asked, because asking it routes work to a person who has
#: nothing to decide. An answer that the operator gave anyway is still recorded
#: as the operator's.
AGENT_CLASS = "engineering-local"

#: The question a finding-decision records: `Decision for <F|S|K><n> in
#: <review>`, with the review it served. Readers find the decision of one
#: finding by this shape, for example the operator's answer to a
#: finding-decisions wait, which has no question ids of its own.
_FINDING_DECISION_QUESTION = re.compile(r"^\s*Decision\s+for\s+([FSK][1-9][0-9]*)\b")


def finding_decision_id(question: str) -> str:
    """The finding id a finding-decision question names, or `""`."""
    match = _FINDING_DECISION_QUESTION.match(str(question or ""))
    return match.group(1) if match else ""


def is_reserved_finding_decision(decision: dict[str, Any]) -> bool:
    """Whether this decision has the shape of a finding decision the operator
    confirmed: the finding-decision question form, and the review it served."""
    return bool(
        finding_decision_id(str(decision.get("question") or ""))
        and decision.get("review")
    )


#: The classified risk values. `unclassified` is the template's starting value
#: and is legal only before `scope` writes its first entry; `_risk_problems`
#: owns that rule.
RISKS: tuple[str, ...] = ("low", "medium", "high")
STATUSES: tuple[str, ...] = ("active", "closed")
PHASE_STATUSES: tuple[str, ...] = ("required", "cancelled", "transferred")

#: What a review entry's `simplicity` key may say: the simplicity criteria's
#: result, read from the review report's `Result:` line. A closed vocabulary:
#: the validator checks the word, never its meaning.
SIMPLICITY_RESULTS: tuple[str, ...] = ("pass", "fail")

#: Every key a resolve pass may carry. The copies of one batch pass share a
#: `seq` and must be equal on all of them: they record one event, so a
#: difference between copies means one copy is wrong and the record cannot say
#: which. `tree` is the implementation tree (`affected.tree_hash`) when the
#: pass was written; a pass written before the key existed has none.
PASS_KEYS: tuple[str, ...] = (
    "seq",
    *AUDIT_KEYS,
    "tree",
    "outcome",
    "summary",
    "phases_added",
    "remaining",
    "blocked",
    "operator_question",
    "question_waits",
)
#: Stages whose entries list the plan phases they covered. `kiss-review` is
#: retired and stays only so a legacy entry still parses.
PHASED_STAGES: frozenset[str] = frozenset(
    {"implement", "code-review", "code-security-review", "kiss-review"}
)
#: The finding prefixes: ordinary, security, simplicity. Each numbers
#: independently and continuously per feature. One owner, because the id
#: grammar, the review report heading, and the brief's next ids must agree — a letter
#: accepted by one and refused by another loses the finding between them.
FINDING_LETTERS: tuple[str, ...] = ("F", "S", "K")
_FINDING_ID = re.compile(rf"^([{''.join(FINDING_LETTERS)}])(\d+)$")
_QUESTION_ID = re.compile(r"^Q(\d+)$")

#: A plan phase identifier: `ph<number>-<meaningful-kebab-name>`. The number
#: carries the order and the name carries the meaning, so a reader of one
#: sentence does not have to open the plan to learn what the phase was. The
#: number has no leading zero, and the whole identifier is what every later
#: record stores: a suffix that changed would break history, review scope,
#: filenames, and phase coverage while keeping the same misleading number.
#: The grammar is defined once, in `execution.py`, so the execution row and
#: the plan cannot disagree about what a phase is.
PHASE_ID = execution.PHASE_ID

#: What an open question states. `question answer` addresses one by `id` and
#: removes it, and an external record may already address the same event by that
#: id, so a missing or repeated id makes the answer point at nothing.
OPEN_QUESTION_KEYS: tuple[str, ...] = ("id", "stage", "question")


def validate(state: dict[str, Any], *, root: Path | None = None) -> list[str]:
    """Every way a parsed schema-4 state violates the lifecycle rules; [] when valid.

    Both halves run: the shape rules from `execution.problems`, which the
    renderer also runs so a malformed file is never rendered, and the lifecycle
    rules below.
    """
    from adlc import acceptance, spending

    return (
        execution.problems(state)
        + _lifecycle_shape_problems(state)
        + acceptance.record_problems(state, root=root)
        + spending.record_problems(state)
    )


def open_run(state: dict[str, Any]) -> dict[str, Any] | None:
    """The stage run in progress, or `None`.

    A `close` entry normally implies `status: closed`, and that pairing is what
    makes a closed workspace frozen history. It must not also make a closed
    feature unreopenable: a rule proved wrong after close, or work the user
    resumes, needs a legal record while it runs. An open `run` row is the
    evidence that work resumed, and the `close` this run writes restores the
    pairing when it finishes.
    """
    for row in state.get("execution") or []:
        if (
            isinstance(row, dict)
            and row.get("kind") == "run"
            and row.get("ended") is None
        ):
            return row
    return None


def has_inventory(state: dict[str, Any]) -> bool:
    """Whether the record carries a non-empty frozen phase inventory."""
    phases = state.get("phases")
    return isinstance(phases, list) and bool(phases)


#: The stages whose `begin` freezes the reviewed plan's phases as the record's
#: completion obligations. The control plane applies the freeze; the settled-
#: inventory rule below reads the same set, so one list decides both when an
#: inventory is created and when a new cycle has created its own.
INVENTORY_FREEZE_STAGES: frozenset[str] = frozenset(
    {"implement", "code-review", "code-security-review", "close"}
)


#: The execution kinds that record stage work: a run in progress, the trace an
#: interrupted one leaves, and a phase inside a run. Every other kind is
#: bookkeeping around a run — a wait, a pause, the collector's usage row — and
#: a completion writes some of it after its own history entry (`close` appends
#: its entry, then collects its usage), so bookkeeping never starts a cycle.
STAGE_ACTIVITY_KINDS: frozenset[str] = execution.RUN_KINDS | {"phase"}


def _stage_activity(state: dict[str, Any]) -> list[tuple[int, Any]]:
    """The `seq` and stage of every history entry and stage-work row.

    A `phase` row states no stage; it sits inside a run row that does.
    """
    found: list[tuple[int, Any]] = []
    for entry in state.get("history") or []:
        if isinstance(entry, dict) and isinstance(entry.get("seq"), int):
            found.append((entry["seq"], entry.get("stage")))
    for row in state.get("execution") or []:
        if (
            isinstance(row, dict)
            and row.get("kind") in STAGE_ACTIVITY_KINDS
            and isinstance(row.get("seq"), int)
        ):
            found.append((row["seq"], row.get("stage")))
    return found


def _respecify_seqs(state: dict[str, Any]) -> list[int]:
    """The `seq` of every `respecify` resolve pass."""
    return [
        result["seq"]
        for entry in state.get("history") or []
        if isinstance(entry, dict)
        for result in entry.get("resolution") or []
        if isinstance(result, dict)
        and result.get("outcome") == "respecify"
        and isinstance(result.get("seq"), int)
    ]


def _cycle_end_seqs(state: dict[str, Any]) -> list[int]:
    """The `seq` of every event that ends a delivery cycle.

    A `close` entry ends one. A `respecify` resolve pass ends one too: the
    operator confirmed that an approved requirement is wrong, so the cycle's
    plan and phase obligations give way to the re-specified feature's.
    """
    closes = [
        entry["seq"]
        for entry in state.get("history") or []
        if isinstance(entry, dict)
        and entry.get("stage") == "close"
        and isinstance(entry.get("seq"), int)
    ]
    return closes + _respecify_seqs(state)


def last_cycle_end_seq(state: dict[str, Any]) -> int | None:
    """The `seq` of the last cycle end, or None before any.

    The record's one monotonic sequence orders every entry and row against it.
    """
    return max(_cycle_end_seqs(state), default=None)


def _last_end_before_work(
    state: dict[str, Any], ends: list[int], before_seq: int | None = None
) -> int | None:
    """The last of `ends` that stage work followed, or None.

    With `before_seq`, only stage work before that event counts.
    """
    latest = max(
        (
            seq
            for seq, _ in _stage_activity(state)
            if before_seq is None or seq < before_seq
        ),
        default=None,
    )
    if latest is None:
        return None
    return max((seq for seq in ends if seq < latest), default=None)


def phase_link_floor(state: dict[str, Any]) -> int | None:
    """The `seq` at or below which stored phase identifiers name an older plan.

    It is the last cycle end — a close or a `respecify` pass — that stage work
    followed. Entries and rows at or below it belong to an ended cycle, and
    their identifiers name the plan of that cycle, readable at its commit;
    only the rows above it must resolve in the current plan document. A closed
    cycle's own rows sit above the previous end, so they keep binding its
    plan whether or not its close recorded usage. Post-close code reviews on a
    still-closed feature belong to that same closed cycle, so the terminal
    `close` entry itself is not a floor while the feature stays closed. None
    when no cycle end has stage work after it: every stored identifier binds.
    """
    ends = _cycle_end_seqs(state)
    terminal = (
        execution.close_entry(state) if state.get("status") == "closed" else None
    )
    if terminal is not None and type(terminal.get("seq")) is int:
        ends = [seq for seq in ends if seq != terminal["seq"]]
    return _last_end_before_work(state, ends)


def respecify_floor(
    state: dict[str, Any], *, before_seq: int | None = None
) -> int | None:
    """The `seq` at or below which implementation work no longer counts.

    It is the last `respecify` pass that stage work followed: the operator
    confirmed that the cycle's requirement is wrong, so a re-specified plan
    that reuses a phase id must implement that phase again. A close is no such
    floor, because a reopened feature's next plan may keep a phase that its
    closed cycle implemented, and a falsely closed record runs only its
    missing phase. With `before_seq`, only stage work before that event
    counts: the floor the record had when that event happened.
    """
    return _last_end_before_work(state, _respecify_seqs(state), before_seq)


def settled_inventory(state: dict[str, Any]) -> bool:
    """Whether the frozen inventory belongs to a cycle that has ended.

    True only on a reopened record — stage work past the last cycle end, which
    means a new cycle runs in the same workspace — whose new cycle has not
    frozen its own inventory yet. A close that ended the previous cycle
    already proved every obligation implemented or cancelled, and a
    `respecify` pass records the operator's decision that the cycle's
    requirement is wrong, so the old inventory binds nothing forward: it no
    longer has to equal the new plan's phases, and the next freeze-stage
    `begin` replaces it from that reviewed plan. The first freeze-stage work
    of the new cycle — an entry or a run row, an abandoned one included,
    because the freeze happens at `begin` — ends the settled interval and the
    inventory binds again.
    """
    if not has_inventory(state):
        return False
    if state.get("status") == "closed" and execution.close_entry(state) is not None:
        return False
    boundary = last_cycle_end_seq(state)
    if boundary is None:
        return False
    later = [stage for seq, stage in _stage_activity(state) if seq > boundary]
    # Only bookkeeping past the cycle end leaves the cycle ended, not reopened.
    return bool(later) and not any(stage in INVENTORY_FREEZE_STAGES for stage in later)


def crossing_problems(
    state: dict[str, Any],
    stage: str,
    *,
    blocked: bool = False,
    repair: bool = False,
) -> list[str]:
    """What stops a stage no review may be open before from starting now.

    Returns `[]` when the stage may start. The history validator catches a
    stage that *did* start while a review was open, but it sees the start only
    when the completion is written — after
    the whole stage has run. A three-hour `implement` that `finish` then refuses
    leaves a run nobody can record. So the same questions are asked of the
    proposed run before it opens: is a review open; does the plan have its one
    general review before code is written; does every implemented phase have
    its general review, and is every declared amendment shipped, before the
    feature closes. Presence is checked here and not over the history, because
    the workspaces written before this rule existed are closed records.

    With `blocked`, an implement completion that ends blocked skips the plan
    review: a later answer of question 2 can add the plan and its review while
    the run is open, and the worker then ends that run blocked, claiming
    nothing done.
    """
    problems: list[str] = []
    if not repair and workflow_rules.coverage(state).repair_pending:
        problems.append(
            f"{stage} cannot start while a post-acceptance repair is pending: "
            "complete the repair with `./adlc begin implement <slug> --repair` first"
        )
    if stage not in workflow_rules.NO_OPEN_REVIEW_STAGES:
        return problems
    opened = workflow_rules.open_reviews(state)
    if opened:
        names = ", ".join(str(e.get("stage")) for e in opened)
        problems.append(
            f"{stage} cannot start while {names} is open: "
            "resolve the review findings first"
        )
    if (
        stage == "implement"
        and not blocked
        and not repair
        and not workflow_rules.plan_review_satisfied(state)
    ):
        problems.append(
            "implement needs a completed plan-review or a user-accepted "
            "plan-review skip at low risk"
        )
    if stage == "close":
        if not workflow_rules.acceptance_satisfied(state):
            problems.append("close needs an accepted trial after the latest code work")
        phase_coverage = workflow_rules.coverage(state)
        if phase_coverage.pending:
            problems.append(
                f"close cannot run while required phases "
                f"{list(phase_coverage.pending)} are pending: every required "
                "phase is implemented or cancelled by a reviewed decision"
            )
        accepted = workflow_rules.accepted_skips(state)
        for review_stage, phases in phase_coverage.review_due.items():
            if review_stage in accepted:
                continue
            qualifier = "general " if review_stage == "code-review" else ""
            problems.append(
                f"close needs a {review_stage} covering phases {list(phases)}: "
                f"every implemented phase gets one {qualifier}review after its "
                "latest successful implementation before the feature closes"
            )
        pending = [
            str(a.get("id"))
            for a in state.get("spec_amendments") or []
            if isinstance(a, dict) and a.get("status") != "shipped"
        ]
        if pending:
            problems.append(
                f"close cannot run while amendments {pending} are pending: a "
                "declared supersession ships before the feature closes, or the "
                "authoritative document stays false after the record says done"
            )
    return problems


def repeat_problems(
    state: dict[str, Any], stage: str, phases: tuple[str, ...] = ()
) -> list[str]:
    """What stops a critic from running again over its own open findings.

    A review whose findings are open is decided in its author's resolve;
    running the same critic again would restate them and leave them open, so
    open findings never select a completed critic. A phased critic may still
    review phases its open entry does not cover.
    """
    if stage not in workflow_rules.REVIEW_STAGES:
        return []
    for entry in workflow_rules.open_reviews(state):
        if entry.get("stage") != stage:
            continue
        covered = {str(phase) for phase in entry.get("phases") or []}
        if phases and not set(phases) <= covered:
            continue
        return [
            f"{stage} has open findings in {entry.get('review')}: a critic is not "
            "repeated because its findings are open; resolve them first with "
            f"`./adlc begin resolve {state.get('slug')} --tool <tool>`"
        ]
    return []


def _risk_problems(state: dict[str, Any]) -> list[str]:
    """`risk` is one of the three classes, or `unclassified` before it is set.

    `scope` creates the state file at its first act and classifies the risk
    later in the same run, so a workspace exists on disk carrying the template's
    `unclassified` for the length of that run. Rejecting it outright made the
    template ship a value the validator refused. Once a `scope` entry exists,
    the classification has happened and `unclassified` is a defect.
    """
    risk = state.get("risk")
    if risk in RISKS:
        return []
    if risk != "unclassified":
        return [f"risk {risk!r}"]
    history = [e for e in state.get("history") or [] if isinstance(e, dict)]
    if any(e.get("stage") == "specification" for e in history):
        return [
            "risk is unclassified after scope has run "
            "(the `security-classification` rule)"
        ]
    return []


def _stops_problems(state: dict[str, Any]) -> list[str]:
    """A feature's stop override, checked where every other record rule is.

    The loader refuses a malformed override too, but that refusal reaches only
    the command that reads it. A record can be hand-repaired, and a `stops` key
    that no completion can parse would then sit valid until the next finish.
    """
    from adlc import stops

    return stops.override_problems(state.get("stops"))


def _workflow_problems(state: dict[str, Any]) -> list[str]:
    """`workflow` names one route entry and one stops entry the shipped file states.

    Checked before a write, so a record never names an entry no completion
    can load, and no reader falls back to another entry in silence. `""` is
    valid only until the specification's completion calculates both parts, as
    `unclassified` is for the risk class: after it, an empty part would run the
    fullest default in silence instead of the value the operator confirmed. A
    dropped specification calculates nothing, because no stage follows it.
    """
    from adlc import stops

    problems = stops.workflow_problems(state)
    if problems:
        return problems
    history = [e for e in state.get("history") or [] if isinstance(e, dict)]
    if any(
        e.get("stage") == "specification" and e.get("verdict") != "dropped"
        for e in history
    ):
        problems += [
            f"workflow.{part} is empty after the specification has run"
            for part in ("route", "stops")
            if not (
                stops.route_value(state["workflow"])
                if part == "route"
                else state["workflow"].get(part)
            )
        ]
    return problems


def _runners_problems(state: dict[str, Any]) -> list[str]:
    """The feature's harness override, checked beside the stop override."""
    from adlc import policy

    return policy.runners_problems(state.get("runners"))


def _lifecycle_shape_problems(state: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if "reviews" in (state.get("documents") or {}):
        problems.append(
            "documents.reviews does not exist in schema 4 (derived from history)"
        )
    stage = state.get("stage")
    if stage not in workflow_rules.STAGE_IDS or stage == "resolve":
        problems.append(f"stage {stage!r} is not a stage id")
    problems.extend(_risk_problems(state))
    problems.extend(_inventory_problems(state))
    if state.get("status") not in STATUSES:
        problems.append(f"status {state.get('status')!r}")
    problems.extend(_workflow_problems(state))
    problems.extend(_stops_problems(state))
    problems.extend(_runners_problems(state))

    history = state.get("history")
    if not isinstance(history, list):
        problems.append("history must be a list")
        history = []
    is_lead = state.get("execution_mode") == "lead"
    first_plan_seq = (
        min(
            (
                entry["seq"]
                for entry in history
                if isinstance(entry, dict)
                and entry.get("stage") == "plan"
                and type(entry.get("seq")) is int
            ),
            default=None,
        )
        if is_lead
        else None
    )
    problems.extend(
        _seq_problems(
            history,
            phase_free=is_lead and not has_inventory(state),
            phase_free_before=first_plan_seq,
        )
    )
    problems.extend(_boundary_problems(history))
    problems.extend(_lifecycle_problems(state, history))
    problems.extend(_finding_id_problems(state, history))
    problems.extend(_security_review_problems(state, history))
    problems.extend(_decision_problems(state, history))
    problems.extend(_blocked_problems(state, history))
    problems.extend(_open_question_problems(state))
    problems.extend(observations.problems(state))
    return problems


def _boundary_problems(history: list[Any]) -> list[str]:
    """`boundary` is the scope comment's one-line boundary sentence.

    It lives on the scope entry because that entry keys the comment that carries
    it; any other entry has no template line for it, so the key is refused there
    rather than silently ignored. `confirmation: true` marks the scope entry
    whose completion asked the operator's confirmation, which `begin` waits
    for; only the latest scope entry's is read.
    """
    problems: list[str] = []
    for index, entry in enumerate(history):
        if not isinstance(entry, dict) or "boundary" not in entry:
            continue
        where = f"history[{index}].boundary"
        if entry.get("stage") != "specification":
            problems.append(f"{where} belongs only to a scope entry")
        problems.extend(execution.one_line_problems(entry["boundary"], where))
    for index, entry in enumerate(history):
        if not isinstance(entry, dict) or "confirmation" not in entry:
            continue
        if entry["confirmation"] is not True:
            problems.append(f"history[{index}].confirmation is true when present")
    return problems


def _inventory_problems(state: dict[str, Any]) -> list[str]:
    """Validate the frozen completion obligations when the key is present."""
    if "phases" not in state:
        return []
    inventory = state.get("phases")
    if not isinstance(inventory, list):
        return ["phases must be a list of completion obligations"]

    decisions = {
        str(decision.get("id")): decision
        for decision in state.get("decisions") or []
        if isinstance(decision, dict)
    }
    history = [e for e in state.get("history") or [] if isinstance(e, dict)]
    reviews = {
        str(e.get("review"))
        for e in history
        if e.get("stage") in workflow_rules.REVIEW_STAGES and e.get("review")
    }
    completed = {
        str(phase)
        for entry in state.get("history") or []
        if isinstance(entry, dict)
        and entry.get("stage") == "implement"
        and entry.get("verdict") == "done"
        for phase in entry.get("phases") or []
    }
    problems: list[str] = []
    identifiers: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(inventory):
        where = f"phases[{index}]"
        if not isinstance(item, dict):
            problems.append(f"{where} must be a map")
            continue
        status = item.get("status")
        allowed = {"id", "status"}
        if status != "required":
            allowed.add("decision")
        if status == "transferred":
            allowed.add("destination")
        missing = [key for key in allowed if key not in item]
        if missing:
            problems.append(f"{where} missing {sorted(missing)}")
        unknown = sorted(set(item) - allowed - {"estimate_minutes"})
        if unknown:
            problems.append(f"{where} unknown keys {unknown}")
        # Optional: an inventory frozen before plans stated estimates has none.
        minutes = item.get("estimate_minutes")
        if "estimate_minutes" in item and (type(minutes) is not int or minutes <= 0):
            problems.append(
                f"{where} estimate_minutes {minutes!r} is not a positive whole "
                "number of minutes"
            )

        identifier = item.get("id")
        if not isinstance(identifier, str) or not PHASE_ID.fullmatch(identifier):
            problems.append(f"{where} id {identifier!r} is not a plan phase identifier")
        else:
            identifiers.append(identifier)
            if identifier in seen:
                problems.append(f"{where} id {identifier!r} is used twice")
            seen.add(identifier)
        if status not in PHASE_STATUSES:
            problems.append(f"{where} status {status!r} is not one of {PHASE_STATUSES}")
            continue
        if status != "required" and item.get("decision") not in decisions:
            problems.append(
                f"{where} decision {item.get('decision')!r} is not a decision in this record"
            )
        elif status != "required":
            # The durable proof a hand edit cannot fake: the phase left the
            # required set by the user's decision, taken in a resolve cycle,
            # naming a review in the record.
            decision = decisions[str(item.get("decision"))]
            if decision.get("decided_by") != "user":
                problems.append(
                    f"{where} {status} phase needs a decision the user took, not a default"
                )
            if decision.get("stage") != "resolve":
                problems.append(
                    f"{where} {status} phase needs a decision taken in a resolve cycle"
                )
            if decision.get("review") not in reviews:
                problems.append(
                    f"{where} {status} phase needs a decision naming a review "
                    "in this record"
                )
        if status == "transferred":
            destination = item.get("destination")
            if not isinstance(destination, str) or not destination:
                problems.append(f"{where} destination must be a non-empty feature slug")
        if status != "required" and identifier in completed:
            problems.append(
                f"{where} phase {identifier!r} is {status} but a done implement entry lists it"
            )

    if identifiers != sorted(identifiers, key=execution.phase_key):
        problems.append("phases are not in plan phase order")
    return problems


def _open_question_problems(state: dict[str, Any]) -> list[str]:
    questions = state.get("open_questions")
    if not isinstance(questions, list):
        return ["open_questions must be a list"]
    problems: list[str] = []
    seen: set[str] = set()
    for index, question in enumerate(questions):
        where = f"open_questions[{index}]"
        if not isinstance(question, dict):
            problems.append(f"{where} must be a map of {list(OPEN_QUESTION_KEYS)}")
            continue
        missing = [key for key in OPEN_QUESTION_KEYS if key not in question]
        if missing:
            problems.append(f"{where} missing {missing}")
        identifier = str(question.get("id") or "")
        if not _QUESTION_ID.match(identifier):
            problems.append(f"{where} id {identifier!r} is not Q<n>")
        elif identifier in seen:
            problems.append(f"{where} id {identifier!r} is used twice")
        seen.add(identifier)
        if question.get("stage") not in workflow_rules.STAGE_IDS:
            problems.append(
                f"{where} stage {question.get('stage')!r} is not a stage id"
            )
        text = question.get("question")
        if not isinstance(text, str) or not text.strip():
            problems.append(f"{where} question must be a non-empty string")
        klass = question.get("class")
        if "class" in question and klass not in DECISION_CLASSES:
            problems.append(f"{where} class {klass!r} is not one of {DECISION_CLASSES}")
        elif klass == AGENT_CLASS:
            problems.append(
                f"{where} is an {AGENT_CLASS} question: that class is answered, "
                "not asked"
            )
    return problems


def _seq_problems(
    history: list[Any],
    *,
    phase_free: bool = False,
    phase_free_before: int | None = None,
) -> list[str]:
    """Entry and pass shape, and one `seq` per event across both lists."""
    problems: list[str] = []
    seen_seq: dict[int, tuple[str, tuple[Any, ...]]] = {}
    last_entry_seq = 0
    for index, entry in enumerate(history):
        where = f"history[{index}]"
        seq = entry.get("seq")
        entry_phase_free = phase_free or (
            phase_free_before is not None
            and type(seq) is int
            and seq < phase_free_before
        )
        problems.extend(_entry_problems(entry, where, phase_free=entry_phase_free))
        if type(seq) is int:
            if seq <= last_entry_seq:
                problems.append(f"{where} seq {seq} is not increasing")
            last_entry_seq = max(last_entry_seq, seq)
            if seq in seen_seq:
                problems.append(f"{where} seq {seq} reused")
            seen_seq[seq] = ("entry", ())
        last_pass_seq = seq if type(seq) is int else 0
        for pindex, result in enumerate(entry.get("resolution") or []):
            pwhere = f"{where}.resolution[{pindex}]"
            problems.extend(_pass_problems(result, pwhere))
            pseq = result.get("seq")
            if type(pseq) is not int:
                continue
            if pseq <= last_pass_seq:
                problems.append(
                    f"{pwhere} seq {pseq} is not after its review or previous pass"
                )
            last_pass_seq = pseq
            identity = _pass_identity(result)
            previous = seen_seq.get(pseq)
            if previous is None:
                seen_seq[pseq] = ("pass", identity)
            elif previous != ("pass", identity):
                problems.append(f"{pwhere} seq {pseq} reused by a different event")
    return problems


def _decision_problems(state: dict[str, Any], history: list[Any]) -> list[str]:
    problems: list[str] = []
    review_paths = {
        e.get("review")
        for e in history
        if e.get("stage") in workflow_rules.REVIEW_STAGES
    }
    decisions = state.get("decisions")
    if not isinstance(decisions, list):
        return ["decisions must be a list"]
    for index, decision in enumerate(decisions):
        where = f"decisions[{index}]"
        missing = [key for key in REQUIRED_DECISION_KEYS if key not in decision]
        if missing:
            problems.append(f"{where} missing {missing}")
        intruding = [key for key in HISTORY_ONLY_KEYS if key in decision]
        if intruding:
            problems.append(
                f"{where} is shaped like a history entry; history belongs under `history`"
            )
        if decision.get("stage") not in workflow_rules.STAGE_IDS:
            problems.append(
                f"{where} stage {decision.get('stage')!r} is not a stage id"
            )
        if decision.get("stage") == "resolve":
            if not decision.get("review"):
                problems.append(f"{where} is a resolve-time decision without review:")
            elif decision["review"] not in review_paths:
                problems.append(
                    f"{where} review {decision['review']!r} is not a review in history"
                )
        if workflow_rules.risk_acceptance_stage(decision) is not None:
            problems.extend(workflow_rules.risk_acceptance_problems(decision, where))
        problems.extend(_decision_class_problems(decision, where))
        problems.extend(f"{where} {p}" for p in phase_action_problems(decision))
        problems.extend(decision_question_waits_problems(decision, where))
    identifiers = [d.get("id") for d in decisions]
    if len(identifiers) != len(set(identifiers)):
        problems.append("duplicate decision ids")
    return problems


def decision_question_waits_problems(
    decision: dict[str, Any], where: str
) -> list[str]:
    """Validate optional `question_waits` gap metadata on a recorded decision."""
    if "question_waits" not in decision:
        return []
    meta = decision.get("question_waits")
    if not isinstance(meta, dict):
        return [f"{where}.question_waits must be a map"]
    unknown = sorted(set(meta) - {"status", "reason", "session_digest"})
    problems: list[str] = []
    if unknown:
        problems.append(f"{where}.question_waits has unknown keys {unknown}")
    if meta.get("status") != "unavailable":
        problems.append(
            f"{where}.question_waits.status {meta.get('status')!r} must be 'unavailable'"
        )
    if meta.get("reason") not in ("approval", "confirmation", "question"):
        problems.append(
            f"{where}.question_waits.reason {meta.get('reason')!r} must be approval, confirmation, or question"
        )
    if "session_digest" in meta:
        digest = meta.get("session_digest")
        if not isinstance(digest, str) or not execution.SESSION_DIGEST.fullmatch(digest):
            problems.append(
                f"{where}.question_waits.session_digest must be a 16-hex session digest"
            )
    return problems


def phase_action_problems(decision: dict[str, Any]) -> list[str]:
    """Reject phase metadata that would turn refusal into execution permission."""
    from adlc import documents

    if "phase_action" not in decision:
        return []
    action = decision.get("phase_action")
    problems = []
    if action not in documents.PHASE_ACTIONS:
        problems.append(f"phase_action {action!r} is invalid")
    if not documents.approval_phase(str(decision.get("question") or "")):
        problems.append("phase_action requires an exact phase approval subject")
    if decision.get("decided_by") != "user":
        problems.append("phase_action requires the operator's decision")
    if str(decision.get("decision") or "").strip().lower() in ("", "explain"):
        problems.append("phase_action requires a substantive answer")
    if not str(decision.get("default") or "").strip():
        problems.append("phase_action requires a proposed default")
    expected = action == "proceed"
    if decision.get("default_accepted") is not expected:
        problems.append(
            f"phase_action {action!r} requires default_accepted: {str(expected).lower()}"
        )
    return problems


def _decision_class_problems(decision: dict[str, Any], where: str) -> list[str]:
    """Whether the class and the default acceptance hold legal values.

    The class is absent on every decision written before it existed, and such a
    record stays valid: the reader reports an unknown class rather than a
    defect. When it is present it is one of the four classes. A user decision
    of any class is valid, because an answer that the operator gave is the
    operator's whatever its class.
    """
    problems: list[str] = []
    if "class" not in decision:
        return problems
    klass = decision.get("class")
    if klass not in DECISION_CLASSES:
        problems.append(f"{where} class {klass!r} is not one of {DECISION_CLASSES}")
    accepted = decision.get("default_accepted")
    if "default_accepted" in decision and not isinstance(accepted, bool):
        problems.append(f"{where} default_accepted {accepted!r} is not true or false")
    return problems


def _lifecycle_problems(
    state: dict[str, Any], history: list[dict[str, Any]]
) -> list[str]:
    """Top-level state agrees with the history; no stage started over an open review.

    Checked: `stage` equals the last history entry's stage; a last entry of
    `close` implies `status: closed` and the reverse; no `plan`, `implement`, or `close` entry happened
    while an earlier review was open at that moment — openness is evaluated with
    the passes before that entry's `seq` only, so a later pass cannot hide the
    start; review report paths are unique.

    Not checked: whether an open review was followed by the next review of its
    batch group under the resolve timing in force at the time. The timing is
    switchable and recorded as a decision, and the history does not carry it per
    event, so the record cannot say which timing applied to a past event.
    """
    problems: list[str] = []
    if not history:
        return problems  # `execution.terminal_problems` owns the empty record
    terminal_close = execution.close_entry(state)
    if terminal_close is not None:
        last_stage = "close"
    else:
        non_repair = [
            e
            for e in history
            if not (e.get("stage") == "implement" and e.get("repair") is True)
        ]
        last_stage = (non_repair[-1] if non_repair else history[-1]).get("stage")
    if state.get("stage") != last_stage:
        problems.append(
            f"stage {state.get('stage')!r} is not the last history stage {last_stage!r}"
        )
    # The last entry decides the terminal pairing, not any entry: a feature
    # reopened after its close carries that close in its history and is
    # active again the moment later work completes. Post-close code critics
    # retain `close_entry`, keeping `stage: close` and `status: closed`.
    if open_run(state) is None:
        if last_stage == "close" and state.get("status") != "closed":
            problems.append("the last history entry is close but status is not closed")
        if (
            state.get("status") == "closed"
            and last_stage != "close"
            and not execution.is_dropped_scope(state)
        ):
            problems.append(
                f"status is closed but the last history entry is {last_stage!r}"
            )
        if last_stage == "close":
            close_seq = (
                terminal_close["seq"]
                if terminal_close is not None
                and type(terminal_close.get("seq")) is int
                else None
            )
            phase_coverage = workflow_rules.coverage(state, before_seq=close_seq)
            if phase_coverage.repair_pending:
                problems.append(
                    "closed record has a pending post-acceptance repair: complete "
                    "the repair and its required review before closing"
                )
            if phase_coverage.pending:
                problems.append(
                    f"closed record has pending required phases "
                    f"{list(phase_coverage.pending)}: every required phase is "
                    "implemented or cancelled by a reviewed decision"
                )
            if has_inventory(state) or phase_coverage.latest_repair > 0:
                accepted = workflow_rules.accepted_skips(state)
                for review_stage, phases in phase_coverage.review_due.items():
                    if review_stage in accepted:
                        continue
                    problems.append(
                        f"closed record has phases {list(phases)} due for {review_stage}"
                    )
    for entry in history:
        entry_seq = entry.get("seq")
        if (
            entry.get("stage") not in workflow_rules.NO_OPEN_REVIEW_STAGES
            or type(entry_seq) is not int
        ):
            continue
        for review in history:
            seq = review.get("seq")
            if type(seq) is not int or seq >= entry_seq:
                continue
            if workflow_rules.is_open(review, before_seq=entry_seq):
                problems.append(
                    f"{entry['stage']} (seq {entry_seq}) started while "
                    f"{review.get('stage')} (seq {seq}) was open"
                )
    paths = [
        e.get("review")
        for e in history
        if e.get("stage") in workflow_rules.REVIEW_STAGES
    ]
    for path in sorted({p for p in paths if p and paths.count(p) > 1}):
        problems.append(f"review path {path!r} is used by more than one review")
    return problems


def _security_review_problems(
    state: dict[str, Any], history: list[dict[str, Any]]
) -> list[str]:
    """A high-risk feature reaches `implement` and `close` past its security review.

    The open-review rule above catches a review that exists and still has
    undecided findings. It cannot catch the review that was never run: an
    explicit `implement` or `close` does not use the next-stage derivation, so
    nothing else stops a high-risk feature from skipping the review the risk
    class requires. Both write shapes are checked here — the open `run` row a
    stage start writes, and the history entry its completion writes — so a state
    edited between the two cannot start the stage either.
    """
    if (
        state.get("risk") != "high"
        or _workflow_problems(state)
        or _stops_problems(state)
    ):
        return []
    problems: list[str] = []
    accepted = workflow_rules.accepted_skips(state)
    seqs = [e["seq"] for e in history if type(e.get("seq")) is int]
    for entry in history:
        if entry.get("stage") == "implement" and entry.get("repair") is True:
            continue
        seq = entry.get("seq")
        if type(seq) is not int:
            continue
        problems.extend(
            _prerequisite_problems(
                state, str(entry.get("stage")), seq, accepted, "history"
            )
        )
    row = open_run(state)
    if row is not None and not (
        row.get("stage") == "implement" and row.get("repair") is True
    ):
        # The run row's own `seq` is the event number the prerequisite is
        # checked at:
        # it counts resolution passes and execution rows, which a recomputed
        # `max(history seqs) + 1` misses, and would then read a security review
        # as open when its all-closed pass already happened.
        run_seq = row.get("seq")
        at_seq = run_seq if type(run_seq) is int else max(seqs, default=0) + 1
        problems.extend(
            _prerequisite_problems(
                state,
                str(row.get("stage")),
                at_seq,
                accepted,
                "the open run",
            )
        )
    return problems


def _prerequisite_problems(
    state: dict[str, Any],
    stage: str,
    at_seq: int,
    accepted: set[str],
    where: str,
) -> list[str]:
    from adlc import stops

    history = [e for e in state.get("history") or [] if isinstance(e, dict)]
    required = workflow_rules.REQUIRED_SECURITY_REVIEW.get(stage)
    if (
        required is None
        or required in accepted
        or not stops.for_record(state).applies(required)
    ):
        return []
    accept = (
        f"and without a user risk acceptance "
        f"(decision question {workflow_rules.risk_acceptance_question(required)!r})"
    )
    closed = [
        e
        for e in history
        if e.get("stage") == required
        and type(e.get("seq")) is int
        and e["seq"] < at_seq
        and not workflow_rules.is_open(e, before_seq=at_seq)
    ]
    if stage != "close":
        if not closed:
            return [
                f"{where} {stage} at high risk without a completed {required} {accept}"
            ]
        return []
    # What `close` needs is a later security review for the code that exists.
    # A feature that implemented nothing has no code to review for security.
    missing = workflow_rules.coverage(state, before_seq=at_seq).review_due.get(
        required, ()
    )
    if missing:
        return [
            f"{where} close at high risk with no {required} for phases "
            f"{list(missing)} {accept}"
        ]
    return []


def _finding_id_problems(
    state: dict[str, Any], history: list[dict[str, Any]]
) -> list[str]:
    """Finding ids are `F<n>` / `S<n>` / `K<n>`, continuous per feature, and unique.

    A gap or a repeat makes a finding uncitable: the review report, the
    decision table, and the resolve pass all address a finding by this id
    alone.

    An implement run's findings count too. A run that finds defects no review
    saw files them for the user's decision, and the review that follows continues
    the numbering after them. Counting only review entries would report that
    review as skipping ids that already name real defects, so a true record
    would fail here.
    """
    problems: list[str] = []
    maximum = {letter: 0 for letter in FINDING_LETTERS}
    for index, entry in enumerate(history):
        stage = entry.get("stage")
        if stage not in workflow_rules.REVIEW_STAGES and stage != "implement":
            continue
        if "closure_findings" in entry and _is_str_list(entry["closure_findings"]):
            seq = entry.get("seq")
            eligible = {
                f
                for prior_index, e in enumerate(history)
                if isinstance(e, dict)
                and e is not entry
                and (
                    type(e.get("seq")) is int and e["seq"] < seq
                    if type(seq) is int
                    else prior_index < index
                )
                and e.get("stage") in workflow_rules.REVIEW_STAGES
                for f in e.get("findings") or []
            }
            for reference in entry["closure_findings"]:
                if reference not in eligible:
                    problems.append(
                        f"history[{index}] closure_findings references unknown or unrelated {reference}"
                    )
        for finding in entry.get("findings") or []:
            match = _FINDING_ID.match(str(finding))
            if match is None:
                problems.append(
                    f"history[{index}] finding id {finding!r} is not "
                    "F<n>, S<n>, or K<n>"
                )
                continue
            letter, number = match.group(1), int(match.group(2))
            if number <= maximum[letter]:
                problems.append(
                    f"history[{index}] finding id {finding!r} repeats or goes back"
                )
                continue
            if number != maximum[letter] + 1:
                problems.append(
                    f"history[{index}] finding id {finding!r} skips "
                    f"{letter}{maximum[letter] + 1}"
                )
            maximum[letter] = number
    return problems


def _entry_problems(entry: dict[str, Any], where: str, *, phase_free: bool = False) -> list[str]:
    problems: list[str] = []
    stage = entry.get("stage")
    if "workflow_calculation" in entry:
        if stage != "specification":
            problems.append(
                f"{where} workflow_calculation belongs to specification only"
            )
        problems += _workflow_calculation_problems(entry["workflow_calculation"], where)
    known = (
        stage in workflow_rules.STAGE_IDS or stage in workflow_rules.RETIRED_STAGE_IDS
    )
    if not known or stage == "resolve":
        problems.append(f"{where} stage {stage!r} is not a stage id")
    if type(entry.get("seq")) is not int:
        problems.append(f"{where} missing integer seq")
    for key in AUDIT_KEYS:
        if key not in entry:
            problems.append(f"{where} missing {key}")
    for key in DECISION_ONLY_KEYS:
        if key in entry:
            problems.append(f"{where} is shaped like a decision ({key})")
    for key in ("verdict", "notes"):
        if not isinstance(entry.get(key), str) or not entry[key]:
            problems.append(f"{where} missing {key}")
    is_repair = entry.get("repair") is True
    if "repair" in entry and (stage != "implement" or not is_repair):
        problems.append(
            f"{where} repair must be true and belongs to implement entries only"
        )
    if "tree" in entry:
        if not (stage == "implement" and is_repair):
            problems.append(f"{where} tree belongs to repair implement entries only")
        else:
            from adlc import acceptance

            tree = entry["tree"]
            if not isinstance(tree, str) or not (
                tree == "unknown" or acceptance.HASH.fullmatch(tree)
            ):
                problems.append(f"{where} tree must be a git tree hash or unknown")
    if stage in PHASED_STAGES and not is_repair:
        if not _is_str_list(entry.get("phases")) or (not entry["phases"] and not phase_free):
            problems.append(f"{where} {stage} entry needs phases: [ids]")
    elif "phases" in entry:
        problems.append(
            f"{where} phases belongs to non-repair {sorted(PHASED_STAGES)} only"
        )
    if "context_check" in entry:
        if stage != "implement":
            problems.append(f"{where} context_check belongs to implement entries only")
        problems += execution.context_check_problems(
            entry["context_check"], f"{where}.context_check"
        )
    if "question_waits" in entry:
        problems += execution.question_waits_problems(
            entry["question_waits"],
            stage=stage,
            tool=entry.get("tool"),
            where=f"{where}.question_waits",
        )
    if stage in workflow_rules.REVIEW_STAGES:
        if not isinstance(entry.get("review"), str) or not entry["review"]:
            problems.append(f"{where} review entry needs review: <review report path>")
        if not _is_str_list(entry.get("findings")):
            problems.append(
                f"{where} review entry needs findings: [ids] (possibly empty)"
            )
        if "finding_records" in entry:
            from adlc import acceptance

            records = entry["finding_records"]
            if (stage not in workflow_rules.CRITIC_STAGES or not isinstance(records, list)
                    or any(not isinstance(r, dict) or not isinstance(r.get("id"), str)
                           or r.get("kind") != r["id"][:1] or not r.get("title")
                           or any(not isinstance(r.get(key), str) for key in (
                               "title", "source_id", "excerpt", "scope", "scope_revision",
                               "severity", "proposed", "attacker", "impact", "action", "risk"
                           ))
                           or len(r["excerpt"]) > 1024
                           or not _is_str_list(r.get("incomplete_fields"))
                           or not isinstance(r.get("evidence_runs"), list)
                           or not all(type(n) is int and n > 0 for n in r["evidence_runs"])
                           for r in records)
                    or [r["id"] for r in records] != entry.get("findings")):
                problems.append(f"{where} has invalid canonical review findings")
            if (not entry.get("request_id")
                    or not acceptance.HASH.fullmatch(str(entry.get("reviewed_sha")))
                    or not re.fullmatch("[0-9a-f]{64}", str(entry.get("original_report_digest")))
                    or ("reviewed_tracked_tree" in entry
                        and not acceptance.HASH.fullmatch(str(entry["reviewed_tracked_tree"])))
                    or (entry.get("reviewed_tree") != "unknown"
                        and not acceptance.HASH.fullmatch(str(entry.get("reviewed_tree"))))):
                problems.append(f"{where} has invalid review input or output identity")
            if entry.get("verdict") in ("reject", "do not ship", "must-fix", "rework required", "do-not-ship") and not (
                    entry.get("findings") or entry.get("closure_findings")):
                problems.append(f"{where} has a blocking verdict without an objection")
        if "closure_findings" in entry:
            closures = entry["closure_findings"]
            if not _is_str_list(closures) or len(set(closures)) != len(closures):
                problems.append(
                    f"{where} closure_findings must be unique [original ids]"
                )
        if "resolution" in entry and not isinstance(entry["resolution"], list):
            problems.append(f"{where} resolution must be a list of passes")
        # The key is prospective: every review recorded before the simplicity
        # criteria's result was read carries none, and requiring it would invalidate
        # records this rule must not rewrite. When it is present it agrees
        # with the ids beside it, because `validate`, `status`, and the
        # timeline publish the stored word as it is: a `fail` beside no `K`
        # id is a failure nobody can cite, and a `pass` beside one is a criterion
        # that failed and a record that says it did not.
        if "simplicity" in entry:
            problems += _simplicity_problems(entry, where)
    elif stage == "implement" and "findings" in entry:
        # An implement run files the defects it finds for the user's decision, and
        # the next review numbers its own findings after them. Refusing the key
        # here would make that true record invalid. `review` and `resolution`
        # stay review-only: those findings are decided by decision and
        # never receive a resolve pass.
        if not _is_str_list(entry["findings"]):
            problems.append(f"{where} implement findings must be [ids]")
        for key in ("review", "resolution", "simplicity", "closure_findings"):
            if key in entry:
                problems.append(f"{where} {key} belongs to review entries only")
    else:
        for key in (
            "review",
            "findings",
            "resolution",
            "simplicity",
            "closure_findings",
        ):
            if key in entry:
                problems.append(f"{where} {key} belongs to review entries only")
    return problems


def _workflow_calculation_problems(value: Any, where: str) -> list[str]:
    """Validate the saved route answers without rewriting older specifications.

    An object without `design_decision` was saved before the route answers
    existed: it stays valid as a map, because closed records hold it and no
    reader uses its facts (`stops.latest_calculation` reads it as absent).
    """
    prefix = f"{where} workflow_calculation"
    if not isinstance(value, dict):
        return [f"{prefix} must be a map"]
    if "design_decision" not in value:
        return []
    required = {"risk", "product_rule", "design_decision"}
    optional = {"document", "bookkeeping", "exact_request"}
    if not required <= set(value) or set(value) - required - optional:
        return [f"{prefix} needs {sorted(required)} with optional observed judgments"]
    problems: list[str] = []
    if value["risk"] not in ("low", "medium", "high", "unclassified"):
        problems.append(f"{prefix} risk is invalid")
    for key in optional:
        if key in value and type(value[key]) is not bool:
            problems.append(f"{prefix} {key} must be boolean")
    for key in ("product_rule", "design_decision"):
        answer = value[key]
        if not isinstance(answer, dict) or type(answer.get("answer")) is not bool:
            problems.append(f"{prefix} {key} needs a boolean answer")
            continue
        named = answer.get("named")
        if answer["answer"]:
            if set(answer) != {"answer", "named"} or not (
                isinstance(named, str) and named.strip()
            ):
                problems.append(f"{prefix} {key} yes needs the thing it names")
        elif set(answer) != {"answer"}:
            problems.append(f"{prefix} {key} no names nothing")
    return problems


def _simplicity_problems(entry: dict[str, Any], where: str) -> list[str]:
    result = entry["simplicity"]
    if result not in SIMPLICITY_RESULTS:
        return [f"{where} simplicity {result!r} not in {SIMPLICITY_RESULTS}"]
    findings = entry.get("findings")
    listed = (
        workflow_rules.unresolved_findings(entry) if isinstance(findings, list) else []
    )
    named = [f for f in listed if f.startswith("K")]
    own_named = (
        [f for f in findings if isinstance(f, str) and f.startswith("K")]
        if isinstance(findings, list)
        else []
    )
    if result == "fail" and not named:
        return [
            f"{where} simplicity is 'fail' and its findings list names no K<n> "
            "id: a failure nobody can cite closes nothing"
        ]
    contradicting = (
        own_named
        if entry.get("stage") in {"plan-security-review", "code-security-review"}
        else named
    )
    if result == "pass" and contradicting:
        return [
            f"{where} simplicity is 'pass' and its findings list names {contradicting}: "
            "a simplicity finding means the simplicity assessment failed"
        ]
    return []


def _pass_problems(result: dict[str, Any], where: str) -> list[str]:
    problems: list[str] = []
    if type(result.get("seq")) is not int:
        problems.append(f"{where} missing integer seq")
    for key in AUDIT_KEYS:
        if key not in result:
            problems.append(f"{where} missing {key}")
    if result.get("outcome") not in workflow_rules.OUTCOMES:
        problems.append(
            f"{where} outcome {result.get('outcome')!r} not in {workflow_rules.OUTCOMES}"
        )
    summary = result.get("summary")
    if not isinstance(summary, str) or not summary.strip() or "\n" in summary:
        problems.append(f"{where} summary must be one non-empty line")
    if "phases_added" in result and not _is_str_list(result["phases_added"]):
        problems.append(f"{where} phases_added must be a list of strings")
    problems.extend(_remaining_problems(result, where))
    if "tree" in result:
        from adlc import acceptance

        tree = result["tree"]
        if not isinstance(tree, str) or not (
            tree == "unknown" or acceptance.HASH.fullmatch(tree)
        ):
            problems.append(f"{where} tree must be a git tree hash or unknown")
    for key in result:
        if key not in PASS_KEYS:
            problems.append(f"{where} unknown pass key {key!r}")
    if "question_waits" in result:
        problems += execution.question_waits_problems(
            result["question_waits"],
            stage="resolve",
            tool=result.get("tool"),
            where=f"{where}.question_waits",
        )
    return problems


_DECISION_ID = re.compile(r"^D[1-9][0-9]*$")
_QUESTION_ID = re.compile(r"^Q[1-9][0-9]*$")


def _remaining_problems(result: dict[str, Any], where: str) -> list[str]:
    """`remaining` names the findings a `partial` pass leaves open; `blocked`
    maps a remaining finding to the operator's decision that stops its work, and
    `operator_question` to the question that waits for the operator's answer."""
    problems: list[str] = []
    remaining = result.get("remaining")
    if "remaining" in result:
        if result.get("outcome") != "partial":
            problems.append(f"{where} remaining belongs only to a partial pass")
        if (
            not isinstance(remaining, list)
            or not remaining
            or not all(isinstance(f, str) and _FINDING_ID.match(f) for f in remaining)
        ):
            problems.append(
                f"{where} remaining must be a non-empty list of finding ids"
            )
    for key, pattern, owner in (
        ("blocked", _DECISION_ID, "decision ids (D<n>)"),
        ("operator_question", _QUESTION_ID, "question ids (Q<n>)"),
    ):
        if key not in result:
            continue
        if remaining is None and result.get("outcome") == "partial":
            problems.append(f"{where} {key} on a partial pass needs remaining")
        mapped = result[key]
        if result.get("outcome") not in ("partial", "record"):
            problems.append(f"{where} {key} belongs only to a partial or record pass")
        if (
            not isinstance(mapped, dict)
            or not mapped
            or not all(
                isinstance(f, str)
                and _FINDING_ID.match(f)
                and isinstance(d, str)
                and pattern.match(d)
                for f, d in mapped.items()
            )
        ):
            problems.append(f"{where} {key} must map finding ids to {owner}")
        elif isinstance(remaining, list):
            outside = [f for f in mapped if f not in remaining]
            if outside:
                problems.append(f"{where} {key} {outside} are not in remaining")
    return problems


def _blocked_problems(state: dict[str, Any], history: list[Any]) -> list[str]:
    """Each blocking decision exists and is the operator's own."""
    decisions = [d for d in state.get("decisions") or [] if isinstance(d, dict)]
    user = {d.get("id") for d in decisions if d.get("decided_by") == "user"}
    known = {d.get("id") for d in decisions}
    problems: list[str] = []
    for index, entry in enumerate(history):
        for pindex, result in enumerate(entry.get("resolution") or []):
            blocked = result.get("blocked") if isinstance(result, dict) else None
            if not isinstance(blocked, dict):
                continue
            where = f"history[{index}].resolution[{pindex}].blocked"
            for finding, decision in blocked.items():
                if decision not in known:
                    problems.append(
                        f"{where} {finding} names unknown decision {decision!r}"
                    )
                elif decision not in user:
                    problems.append(
                        f"{where} {finding} names {decision}, which the operator did not "
                        "decide: only a `user` decision stops a finding"
                    )
    return problems


def _pass_identity(result: dict[str, Any]) -> tuple[Any, ...]:
    """The whole payload, keys sorted, so any difference between copies shows."""
    return tuple(sorted((k, _freeze(v)) for k, v in result.items()))


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return tuple(sorted(value.items()))
    return tuple(value) if isinstance(value, list) else value


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)
