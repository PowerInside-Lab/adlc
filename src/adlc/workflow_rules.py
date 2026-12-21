"""Lifecycle decisions from supplied schema-4 records.

Rendering and report ownership remain in ``timeline``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from adlc import execution

#: The ten stage ids, in lifecycle order. `resolve` is
#: never a `stage` value in the state file: a resolution is a pass under its review.
STAGE_IDS: tuple[str, ...] = (
    "specification",
    "spec-review",
    "plan",
    "plan-review",
    "plan-security-review",
    "implement",
    "code-review",
    "code-security-review",
    "accept",
    "resolve",
    "close",
)


#: Retired stage ids. A history entry written before the retirement keeps its
#: id, because a closed record is never rewritten, so the validator and the
#: renderer still accept it; it is never a successor and never derived as `next`.
RETIRED_STAGE_IDS: frozenset[str] = frozenset({"kiss-review"})


#: The reviews an agent runs as a critic of another author's object: each is
#: selected from a provider other than the author's, and runs headless.
CRITIC_STAGES: frozenset[str] = frozenset(
    {
        "spec-review",
        "plan-review",
        "plan-security-review",
        "code-review",
        "code-security-review",
        "kiss-review",  # retired; legacy entries only
    }
)


#: The operator's own review of the code: the author prepares it and the
#: operator tries the feature, so it is a review with findings, never a critic.
ACCEPT = "accept"


#: How the operator's review ends: accepted, or with the defects it filed.
ACCEPT_VERDICTS: tuple[str, ...] = ("accepted", "defects")


REVIEW_STAGES: frozenset[str] = CRITIC_STAGES | {ACCEPT}


#: The stages that write or review a document and change no code.
DOCUMENT_STAGES: frozenset[str] = frozenset(
    {
        "specification",
        "spec-review",
        "plan",
        "plan-review",
        "plan-security-review",
        ACCEPT,
    }
)


#: How a resolve pass ends. `revised` closes the findings like `all-closed`
#: and asks for another round: the author rewrote the object enough that its
#: first critic runs again, which open findings alone never cause.
#: `respecify` closes them by the operator's confirmation that an approved
#: requirement is wrong and returns the feature to `specification`, because a
#: requirement changed inside resolve would skip the specification's critics.
OUTCOMES: tuple[str, ...] = ("all-closed", "revised", "partial", "record", "respecify")


#: The outcomes that close every finding of the reviews the pass covers.
CLOSING_OUTCOMES: frozenset[str] = frozenset({"all-closed", "revised", "respecify"})


#: The stages no review may be open before: `plan`, `implement`, and `close`
#: each consume every earlier review's findings, so one that is still open when
#: they start would be resolved after the work it was meant to shape.
NO_OPEN_REVIEW_STAGES: frozenset[str] = frozenset({"plan", "implement", "close"})


#: The security review a high-risk feature must finish before each of these
#: stages starts.
REQUIRED_SECURITY_REVIEW: dict[str, str] = {
    "implement": "plan-security-review",
    "close": "code-security-review",
}


#: A stored acceptance of the former merge skip: `./adlc merge` once ran a full
#: verification of the merge candidate, and this acceptance lifted it. The
#: merge now runs the reach verification, which nothing skips, so no command
#: reads the token and `./adlc decide` refuses a new one; it stays a valid
#: name because closed records hold it and are never rewritten. It names no
#: stage, so stage derivation and the security prerequisites, which test
#: membership of a stage name, never read it.
FULL_VERIFICATION_SKIP = "full-verification-before-merge"


SKIPPABLE_REVIEWS: frozenset[str] = frozenset(
    {"plan-review", *REQUIRED_SECURITY_REVIEW.values(), FULL_VERIFICATION_SKIP}
)


#: A decision with this one question form distinguishes an accepted skip from
#: an omitted review.
RISK_ACCEPTANCE_PREFIX = "risk acceptance: skip "


def risk_acceptance_question(review_stage: str) -> str:
    """The one question text a risk-acceptance decision states."""
    return f"{RISK_ACCEPTANCE_PREFIX}{review_stage}"


def risk_acceptance_stage(decision: Any) -> str | None:
    """The review stage a decision claims to accept skipping, or `None`."""
    if not isinstance(decision, dict):
        return None
    question = decision.get("question")
    if not isinstance(question, str) or not question.startswith(RISK_ACCEPTANCE_PREFIX):
        return None
    return question[len(RISK_ACCEPTANCE_PREFIX) :].strip()


def risk_acceptance_problems(decision: dict[str, Any], where: str) -> list[str]:
    """Reject defaults or empty reasons that could otherwise skip a review."""
    problems: list[str] = []
    stage = risk_acceptance_stage(decision)
    if stage not in SKIPPABLE_REVIEWS:
        problems.append(
            f"{where} risk acceptance names {stage!r}, "
            f"not one of {sorted(SKIPPABLE_REVIEWS)}"
        )
    if decision.get("decided_by") != "user":
        problems.append(f"{where} risk acceptance must be decided_by: user")
    if decision.get("class") != "security":
        problems.append(f"{where} risk acceptance must have class: security")
    text = decision.get("decision")
    if not isinstance(text, str) or not text.strip():
        problems.append(f"{where} risk acceptance must state the residual risk")
    return problems


def accepted_skips(state: dict[str, Any]) -> set[str]:
    """The user's valid review skips that apply at the feature's current risk."""
    accepted: set[str] = set()
    for decision in state.get("decisions") or []:
        stage = risk_acceptance_stage(decision)
        if stage == "plan-review" and state.get("risk") != "low":
            continue
        if stage is not None and risk_acceptance_problems(decision, "") == []:
            accepted.add(stage)
    return accepted


def plan_review_satisfied(state: dict[str, Any]) -> bool:
    """Whether implementation has its plan review, an effective accepted skip,
    a workflow that runs no plan review, or a code review of its plan's code,
    so no older prerequisite puts back a stage the workflow omits."""
    from adlc import stops

    history = [entry for entry in state.get("history") or [] if isinstance(entry, dict)]
    if any(
        entry.get("stage") == "plan-review" for entry in history
    ) or "plan-review" in accepted_skips(state):
        return True
    if not stops.for_record(state).applies("plan-review"):
        return True
    return _plan_code_reviewed(state, history)


def _plan_code_reviewed(state: dict[str, Any], history: list[dict[str, Any]]) -> bool:
    """Whether a code review followed the latest plan, which no skip let through.

    The `planned` route once ran its plan to the code review without a plan
    review; such a feature, whose implementation the code review covered,
    keeps its route when a resolve adds a phase. A plan written after the
    code review, as after a later answer of question 2, still gets its
    review. A record that reached its code review through an accepted skip
    keeps the skip's rule: a risk rise asks for the review again.
    """
    if any(
        risk_acceptance_stage(decision) == "plan-review"
        for decision in state.get("decisions") or []
    ):
        return False
    plans = [
        entry["seq"]
        for entry in history
        if entry.get("stage") == "plan" and type(entry.get("seq")) is int
    ]
    return bool(plans) and any(
        entry.get("stage") == "code-review"
        and type(entry.get("seq")) is int
        and entry["seq"] > max(plans)
        for entry in history
    )


def unresolved_findings(entry: dict[str, Any]) -> list[str]:
    """New defects and failed earlier checks that this review must resolve."""
    values = [
        value
        for key in ("findings", "closure_findings")
        if isinstance(entry.get(key), list)
        for value in entry[key]
        if isinstance(value, str)
    ]
    return list(dict.fromkeys(values))


@dataclass(frozen=True)
class ReviewContext:
    """Review rounds derived from completed object and phase events."""

    object: str
    rounds: dict[str, int]
    previous: tuple[dict[str, Any], ...]
    older: tuple[dict[str, Any], ...]


def review_context(
    state: dict[str, Any],
    stage: str,
    phases: tuple[str, ...] = (),
    *,
    before_seq: int | None = None,
) -> ReviewContext:
    """A closed resolve (`revised` or `all-closed`) advances only its covered
    scopes, once per pass.

    Both critics share a round. Attempts and non-closing passes (`partial`,
    `record`) do not advance it; a newly implemented phase keeps its first full
    examination.
    """
    from adlc import stops

    name = stops.flow().object_of(stage)
    # Unphased code reviews (for example on the direct route) review one code
    # object, so the object name is their single scope.
    scopes = phases if (name == "code" and phases) else (name,)
    history = [
        e
        for e in state.get("history") or []
        if isinstance(e, dict)
        and type(e.get("seq")) is int
        and (before_seq is None or e["seq"] < before_seq)
        and e.get("stage") in REVIEW_STAGES
        and stops.flow().object_of(e["stage"]) == name
    ]

    def applies(entry: dict[str, Any], scope: str) -> bool:
        if name != "code":
            return True
        if scope == name:
            if entry.get("stage") == ACCEPT:
                return any(
                    not (e.get("phases") or [])
                    for e in state.get("history") or []
                    if e.get("stage") == "implement" and e.get("seq", 0) < entry["seq"]
                )
            return not (entry.get("phases") or [])
        if entry.get("stage") == ACCEPT:
            return any(
                scope in (e.get("phases") or [])
                for e in state.get("history") or []
                if e.get("stage") == "implement" and e.get("seq", 0) < entry["seq"]
            )
        return scope in (entry.get("phases") or [])

    first_critic = stops.flow().critics.get(name, ("",))[0]

    def round_at(scope: str, boundary: int | None, critic: str) -> int:
        # A request alone is not a completed new round. Several revisions
        # before the first critic returns request one return, not several.
        events = {
            (e["seq"], "first")
            for e in history
            if applies(e, scope) and e.get("stage") == first_critic
        }
        # In Lead mode, an `all-closed` resolve that edited code triggers a
        # returning review, so both `revised` and `all-closed` advance the round
        # consistently across brief generation, import, and revalidation.
        # Legacy coordinator records keep `revised`-only round advancement.
        advancing = (
            ("revised", "all-closed")
            if state.get("execution_mode") == "lead"
            else ("revised",)
        )
        events.update(
            (p["seq"], "revised")
            for e in history
            if applies(e, scope)
            for p in e.get("resolution") or []
            if isinstance(p, dict)
            and p.get("outcome") in advancing
            and type(p.get("seq")) is int
        )
        number, seen, pending = 1, False, False
        for seq, kind in sorted(events):
            if boundary is not None and seq >= boundary:
                continue
            if kind == "revised":
                pending = True
            else:
                if seen and pending:
                    number += 1
                seen, pending = True, False
        return number + int(seen and pending and critic == first_critic)

    rounds = {scope: round_at(scope, before_seq, stage) for scope in scopes}
    previous, older = [], []
    for entry in history:
        relevant = [scope for scope in scopes if applies(entry, scope)]
        if not relevant:
            continue
        destination = (
            previous
            if any(
                round_at(s, entry["seq"], entry["stage"]) == rounds[s] - 1
                for s in relevant
            )
            else older
        )
        destination.append(entry)
    return ReviewContext(name, rounds, tuple(previous), tuple(older))


def note_receiver(state: dict[str, Any], review_stage: str) -> str:
    """The next author in the effective flow, or close after code critics."""
    from adlc import stops

    record = stops.for_record(state)
    flow = record.flow
    name = flow.object_of(review_stage)
    stages = record.stages
    critics = record.object_critics(name)
    last = max((stages.index(s) for s in critics if s in stages), default=-1)
    return next(
        (s for s in stages[last + 1 :] if s in {"plan", "implement", "close"}), "close"
    )


def is_open(entry: dict[str, Any], before_seq: int | None = None) -> bool:
    """Whether a review entry has undecided findings.

    No new findings or failed closures → closed, no resolution needed. Otherwise the last pass
    whose outcome is not `record` decides: `all-closed` or `revised` → closed, `partial` →
    open, no such pass → open. `record` passes never change openness.

    With `before_seq`, only passes with a smaller `seq` count: the openness the
    review had when the event `before_seq` happened.
    """
    if entry.get("stage") not in REVIEW_STAGES:
        return False
    if not unresolved_findings(entry):
        return False
    decisive = [
        p
        for p in entry.get("resolution") or []
        if isinstance(p, dict)
        and p.get("outcome") != "record"
        and (
            before_seq is None or (type(p.get("seq")) is int and p["seq"] < before_seq)
        )
    ]
    if not decisive:
        return True
    return decisive[-1].get("outcome") not in CLOSING_OUTCOMES


def open_reviews(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in state.get("history") or [] if is_open(e)]


#: The point of the record a classifier reads: a pass's `seq` and its run's
#: `started` instant. It reads the record as it stood before that pass.
AsOf = tuple[int, str]


def remaining_findings(
    entry: dict[str, Any], before_seq: int | None = None
) -> list[str]:
    """The findings a review still needs worked: none once it is closed.

    The last pass whose outcome is not `record` names them in its `remaining`
    key, as `is_open` reads the same pass. A pass without the key, written
    before it existed, leaves every unresolved finding remaining.
    """
    if not is_open(entry, before_seq):
        return []
    unresolved = unresolved_findings(entry)
    decisive = [
        p
        for p in entry.get("resolution") or []
        if isinstance(p, dict)
        and p.get("outcome") != "record"
        and (
            before_seq is None or (type(p.get("seq")) is int and p["seq"] < before_seq)
        )
    ]
    named = decisive[-1].get("remaining") if decisive else None
    if not isinstance(named, list):
        return unresolved
    return [finding for finding in unresolved if finding in named]


def standing_stops(
    state: dict[str, Any], entry: dict[str, Any], as_of: AsOf | None = None
) -> dict[str, str]:
    """Each stopped remaining finding of a review, with what stops it.

    A `blocked` entry of a pass starts a stop at the pass's `finished` instant
    and maps the finding to the operator's decision (`D<n>`); an
    `operator_question` entry starts the same stop and maps the finding to the
    question (`Q<n>`) that waits for the operator's answer.
    Only a later `user` decision for that finding and review, or the finding's
    closure, ends it; a changed tree, an authorization, and a `default` or
    `agent` decision leave it standing, because only the operator lifts the
    operator's stop.
    """
    before_seq, instant = as_of if as_of else (None, None)
    started: dict[str, tuple[str, str]] = {}
    for result in sorted(
        (p for p in entry.get("resolution") or [] if isinstance(p, dict)),
        key=lambda p: p.get("seq") if type(p.get("seq")) is int else 0,
    ):
        if before_seq is not None and not (
            type(result.get("seq")) is int and result["seq"] < before_seq
        ):
            continue
        for key in ("blocked", "operator_question"):
            owners = result.get(key)
            for finding, owner in (owners if isinstance(owners, dict) else {}).items():
                started[str(finding)] = (str(owner), str(result.get("finished") or ""))
    stops: dict[str, str] = {}
    for finding in remaining_findings(entry, before_seq):
        if finding not in started:
            continue
        owner, since = started[finding]
        if not any(
            _lifts_stop(d, entry, finding, since, instant)
            for d in state.get("decisions") or []
        ):
            stops[finding] = owner
    return stops


def decides_finding(decision: Any, review: Any, finding: str) -> bool:
    """Whether `decision` is a finding decision for `finding` in `review`.

    The question is `Decision for <finding> in <review>`, which a question
    answer stores behind one `[Q<n>] ` prefix; the `review` key holds the
    report path, so it, not the question's review text, names the review.
    """
    from adlc import lifecycle

    if not isinstance(decision, dict):
        return False
    question = re.sub(r"^\s*\[Q[1-9][0-9]*\]\s*", "", str(decision.get("question")))
    return (
        decision.get("review") == review
        and lifecycle.finding_decision_id(question) == finding
    )


def _lifts_stop(
    decision: Any, entry: dict[str, Any], finding: str, since: str, until: str | None
) -> bool:
    """Whether `decision` is the operator's later decision on this finding."""
    if not decides_finding(decision, entry.get("review"), finding):
        return False
    at = str(decision.get("at") or "")
    return (
        decision.get("decided_by") == "user"
        and at > since
        and (until is None or at < until)
    )


@dataclass(frozen=True)
class EarlierPass:
    """One earlier resolve pass that left a finding open.

    `code_changed` is `yes`, `no`, or `the record cannot tell`: the pass's
    `tree` against the tree of the previous pass on the same review.
    """

    seq: int
    outcome: str
    summary: str
    code_changed: str


@dataclass(frozen=True)
class FindingPasses:
    """The earlier passes that left one finding open, in `seq` order, and the
    operator's decisions on that finding recorded after the first of them."""

    finding: str
    review: str
    passes: tuple[EarlierPass, ...]
    operator: tuple[str, ...]

    @property
    def last_result(self) -> str:
        return self.passes[-1].outcome

    def short(self) -> str:
        """`F1 3, last partial`: the form of the summary line and the comment."""
        return f"{self.finding} {len(self.passes)}, last {self.last_result}"

    def lines(self) -> list[str]:
        """The block the brief and the `plan` answer print for this finding.

        The block is a fact for the reader; no caller branches on it.
        """
        count = len(self.passes)
        block = [
            f"{self.finding}: {count} pass{'es' if count != 1 else ''}, "
            f"last result {self.last_result}"
        ]
        block += [
            f"  pass {p.seq}, code changed: {p.code_changed}; {p.summary}"
            for p in self.passes
        ]
        block += [f"  operator: {text}" for text in self.operator]
        return block


def _tree_change(previous: dict[str, Any] | None, current: dict[str, Any]) -> str:
    """Whether the pass changed the code, from the two recorded trees.

    A pass written before the `tree` key existed, an `unknown` tree, and the
    first pass of a review have no pair to compare, and the record cannot tell.
    """
    unknown = "the record cannot tell"
    if previous is None:
        return unknown
    before, after = previous.get("tree"), current.get("tree")
    if not (isinstance(before, str) and isinstance(after, str)):
        return unknown
    if "unknown" in (before, after) or not (before and after):
        return unknown
    return "no" if before == after else "yes"


def earlier_passes(
    state: dict[str, Any], entry: dict[str, Any], before_seq: int | None = None
) -> tuple[FindingPasses, ...]:
    """For each finding of one review that earlier passes left open, those passes.

    Only a pass that is not `record` and does not close the review counts, and
    only one whose `remaining` names the finding (a pass written before the key
    existed left every unresolved finding). A finding that no earlier pass left
    open has no entry. `before_seq` reads the record as it stood before that
    pass, as `remaining_findings` does.
    """
    rows = sorted(
        (
            p
            for p in entry.get("resolution") or []
            if isinstance(p, dict)
            and type(p.get("seq")) is int
            and p.get("outcome") != "record"
            and (before_seq is None or p["seq"] < before_seq)
        ),
        key=lambda p: p["seq"],
    )
    review = str(entry.get("review") or "")
    found: list[FindingPasses] = []
    for finding in remaining_findings(entry, before_seq):
        mine = [
            (index, p)
            for index, p in enumerate(rows)
            if p.get("outcome") not in CLOSING_OUTCOMES
            and (not isinstance(p.get("remaining"), list) or finding in p["remaining"])
        ]
        if not mine:
            continue
        since = str(mine[0][1].get("finished") or "")
        found.append(
            FindingPasses(
                finding=finding,
                review=review,
                passes=tuple(
                    EarlierPass(
                        seq=p["seq"],
                        outcome=str(p.get("outcome")),
                        summary=" ".join(str(p.get("summary") or "").split()),
                        code_changed=_tree_change(
                            rows[index - 1] if index else None, p
                        ),
                    )
                    for index, p in mine
                ),
                operator=tuple(
                    " ".join(str(d.get("decision") or "").split())
                    for d in state.get("decisions") or []
                    if decides_finding(d, review, finding)
                    and d.get("decided_by") == "user"
                    and str(d.get("at") or "") > since
                ),
            )
        )
    return tuple(found)


def earlier_passes_on(
    state: dict[str, Any], reviews: tuple[str, ...], before_seq: int | None = None
) -> tuple[FindingPasses, ...]:
    """`earlier_passes` for every named review entry, in record order."""
    return tuple(
        item
        for entry in state.get("history") or []
        if isinstance(entry, dict)
        and entry.get("stage") in REVIEW_STAGES
        and str(entry.get("review") or "") in reviews
        for item in earlier_passes(state, entry, before_seq)
    )


def disposition(
    state: dict[str, Any],
    reviews: tuple[str, ...] = (),
    as_of: AsOf | None = None,
) -> tuple[tuple[str, str], ...]:
    """The `(finding, review)` pairs of a disposition, or `()`.

    A disposition exists when the covered reviews (every open review when none
    is named) have remaining findings and every one of them has a standing
    stop: no worker can complete that work, so the one remaining action is
    the operator's decision on each stopped finding.
    """
    before_seq = as_of[0] if as_of else None
    entries = [
        e
        for e in state.get("history") or []
        if isinstance(e, dict)
        and e.get("stage") in REVIEW_STAGES
        and (
            str(e.get("review") or "") in reviews if reviews else is_open(e, before_seq)
        )
    ]
    pairs: list[tuple[str, str]] = []
    for entry in entries:
        stopped = standing_stops(state, entry, as_of)
        for finding in remaining_findings(entry, before_seq):
            if finding not in stopped:
                return ()
            pairs.append((finding, str(entry.get("review") or "")))
    return tuple(pairs)


@dataclass(frozen=True)
class PhaseOutcome:
    """A cancelled or transferred phase and the reviewed decision that did it."""

    id: str
    status: str
    decision: str
    destination: str = ""


@dataclass(frozen=True)
class Coverage:
    """The phase obligations and their current completion coverage."""

    required: tuple[str, ...]
    implemented: tuple[str, ...]
    cancelled: tuple[PhaseOutcome, ...]
    pending: tuple[str, ...]
    remediation_pending: tuple[str, ...]
    review_due: dict[str, tuple[str, ...]]
    latest_repair: int = 0
    repair_pending: bool = False


def coverage(
    state: dict[str, Any],
    before_seq: int | None = None,
    *,
    freshly_frozen: bool = False,
) -> Coverage:
    """Derive phase completion and review coverage from one state snapshot.

    When `before_seq` is present, only history entries and resolution passes
    with a smaller sequence number count. This provides the coverage that was
    available when the event at `before_seq` started its stage.

    Work at or below `lifecycle.respecify_floor` does not count, and neither
    does an inventory that a `respecify` pass settled: the operator confirmed
    that its requirement is wrong. Without this, a re-specified plan that
    reuses an implemented phase id would read as implemented, and the old
    cycle's pending phases would send `plan` to `implement`.

    When `freshly_frozen` is True, `control.begin` has already replaced the
    settled inventory in memory from the new plan before appending the new
    freeze-stage run row, so `state["phases"]` is the new cycle's inventory.
    """
    from adlc import lifecycle  # lifecycle imports this module

    floor = lifecycle.respecify_floor(state, before_seq=before_seq)
    history = [
        entry
        for entry in state.get("history") or []
        if isinstance(entry, dict)
        and (
            before_seq is None
            or (type(entry.get("seq")) is int and entry["seq"] < before_seq)
        )
        and (floor is None or (type(entry.get("seq")) is int and entry["seq"] > floor))
    ]
    inventory = state.get("phases")
    if (
        not freshly_frozen
        and before_seq is None
        and floor is not None
        and floor == lifecycle.last_cycle_end_seq(state)
        and lifecycle.settled_inventory(state)
    ):
        # A `respecify` pass settled the current inventory, so it is the
        # discarded cycle's. An earlier `before_seq` reads that cycle, where
        # the same inventory still binds.
        inventory = None
    has_inventory = isinstance(inventory, list) and bool(inventory)
    inventory_entries = [item for item in inventory or [] if isinstance(item, dict)]

    if has_inventory:
        required = {
            str(item.get("id"))
            for item in inventory_entries
            if item.get("status") == "required"
        }
        cancelled = tuple(
            PhaseOutcome(
                id=str(item.get("id")),
                status=str(item.get("status")),
                decision=str(item.get("decision", "")),
                destination=str(item.get("destination", "")),
            )
            for item in inventory_entries
            if item.get("status") in {"cancelled", "transferred"}
        )
    else:
        required = {
            str(phase)
            for entry in history
            if entry.get("stage") == "implement"
            for phase in entry.get("phases") or []
        }
        cancelled = ()

    latest_implementation: dict[str, int] = {}
    latest_repair = 0
    latest_unfinished_repair = 0
    for entry in history:
        if entry.get("stage") != "implement":
            continue
        seq = entry.get("seq")
        if type(seq) is not int:
            continue
        verdict = entry.get("verdict")
        if entry.get("repair") is True:
            if verdict == "done":
                latest_repair = max(latest_repair, seq)
            else:
                latest_unfinished_repair = max(latest_unfinished_repair, seq)
            continue
        # A blocked or failed run implements nothing: counted, its phase would
        # make a code review of unfinished work due ahead of the next implement
        # run or plan review. Without an inventory, other words count, because
        # records written before `done` say `implemented`.
        if verdict in {"blocked", "failed"} or (has_inventory and verdict != "done"):
            continue
        for phase in entry.get("phases") or []:
            latest_implementation[str(phase)] = seq

    implemented = set(latest_implementation)
    pending_set = required - implemented
    repair_pending = latest_unfinished_repair > latest_repair
    revised_at: dict[str, int] = {}
    for entry in history:
        if entry.get("stage") not in {"code-review", "code-security-review"}:
            continue
        for result in entry.get("resolution") or []:
            seq = result.get("seq")
            if (
                result.get("outcome") == "revised"
                and type(seq) is int
                and (before_seq is None or seq < before_seq)
            ):
                for phase in entry.get("phases") or []:
                    revised_at[str(phase)] = max(revised_at.get(str(phase), 0), seq)
    remediation = {
        str(phase)
        for entry in history
        for resolution in entry.get("resolution") or []
        if isinstance(resolution, dict)
        and (
            before_seq is None
            or (type(resolution.get("seq")) is int and resolution["seq"] < before_seq)
        )
        for phase in resolution.get("phases_added") or []
    }

    review_targets: set[str] = set(implemented)
    if latest_repair > 0 and not implemented and not pending_set:
        if inventory_entries and inventory_entries[0].get("id"):
            review_targets = {str(inventory_entries[0]["id"])}
        else:
            review_targets = {"ph1-post-acceptance-repair"}

    review_stages = ["code-review"]
    if state.get("risk") == "high":
        review_stages.append("code-security-review")
    review_due: dict[str, tuple[str, ...]] = {}
    for stage in review_stages:
        covered: set[str] = set()
        for entry in history:
            if entry.get("stage") != stage or is_open(entry, before_seq=before_seq):
                continue
            seq = entry.get("seq")
            if type(seq) is not int:
                continue
            for phase in entry.get("phases") or []:
                identifier = str(phase)
                if identifier not in review_targets:
                    continue
                required_after = max(
                    latest_implementation.get(identifier, 0),
                    revised_at.get(identifier, 0),
                    latest_repair,
                )
                if seq > required_after:
                    covered.add(identifier)
        due = review_targets - covered
        if due:
            review_due[stage] = _ordered(due)

    return Coverage(
        required=_ordered(required),
        implemented=_ordered(implemented),
        cancelled=cancelled,
        pending=_ordered(pending_set),
        remediation_pending=_ordered(
            remediation - implemented - {item.id for item in cancelled}
        ),
        review_due=review_due,
        latest_repair=latest_repair,
        repair_pending=repair_pending,
    )


@dataclass(frozen=True)
class NextStage:
    """What the run protocol derives: a stage to run, and what it works on.

    `stage` is empty when there is nothing to run — a closed or dropped
    feature — and `text` then says why. A stage scoped to phases carries them
    as a tuple, and a `resolve` carries the reviews it covers, so the command
    that opens the run and the brief that describes it read the same values
    the timeline prints instead of parsing them back out of the sentence.
    """

    stage: str
    text: str
    phases: tuple[str, ...] = ()
    reviews: tuple[str, ...] = ()
    #: `(finding, review path)` pairs of a disposition resolve, else empty.
    stopped: tuple[tuple[str, str], ...] = ()
    #: True when a post-acceptance build-cell repair is pending.
    repair: bool = False


def _next_implementation(
    state: dict[str, Any], phases: tuple[str, ...] = ()
) -> NextStage:
    """Apply the direct implementation prerequisite to every derived candidate."""
    if not plan_review_satisfied(state):
        return NextStage(stage="plan-review", text="plan-review")
    text = f"implement (phases {_join(phases)})" if phases else "implement"
    return NextStage(stage="implement", text=text, phases=phases)


def _plan_owed(state: dict[str, Any], record: Any, phase_coverage: Coverage) -> bool:
    """Whether the route runs a plan that pending implementation has not had.

    A later answer of question 2 can add `plan` to a route whose
    implementation already started, also after its code review; follow the
    derived successor and complete only the prerequisites in that route. A feature whose implementation is
    complete keeps its successor.
    """
    return (
        record.applies("plan")
        and not any(
            isinstance(entry, dict) and entry.get("stage") == "plan"
            for entry in state.get("history") or []
        )
        and bool(phase_coverage.pending or phase_coverage.remediation_pending)
    )


def uncovered_reviews(
    state: dict[str, Any], tree: str, *,
    target_advance: Callable[[dict[str, Any]], bool] | None = None,
) -> list[str]:
    """Historical reviews without a tree retain their original coverage rules."""
    if state.get("execution_mode") != "lead":
        return []
    from adlc import lifecycle

    floor = lifecycle.respecify_floor(state) or 0
    latest = {
        e["stage"]: e for e in state.get("history", [])
        if e.get("stage") in ("code-review", "code-security-review")
        and e.get("seq", 0) > floor and "reviewed_tree" in e
    }
    missing = []
    for stage in ("code-review", "code-security-review"):
        if stage not in latest or stage in accepted_skips(state):
            continue
        entry = latest[stage]
        if tree == "unknown" or entry["reviewed_tree"] == "unknown" or is_open(entry):
            missing.append(stage)
        elif tree not in (entry["reviewed_tree"], entry.get("reviewed_tracked_tree")):
            if target_advance is None or not target_advance(entry):
                missing.append(stage)
    return missing


def derive_next_stage(state: dict[str, Any]) -> NextStage:
    """The next stage per the run protocol, structured.

    Two forms answer before the flow: a dropped scope is terminal, and an
    empty history means the specification has not written its entry
    yet — its open run is still the next action. Then open findings, which never select
    a critic that has run: an object's remaining critic runs first, and the
    author resolves once after its last one. Then a latest `revised` pass (the
    object's first critic) or `respecify` pass (`specification`). Then a plan
    that the route runs and pending implementation has not had. Then phase
    obligations, and last the successor the flow in `references/stops.yml`
    names.
    """
    from adlc import stops

    if execution.is_dropped_scope(state):
        return NextStage(stage="", text="none (dropped)")
    history = state.get("history") or []
    record = stops.for_record(state)
    if not history:
        first = record.first_stage()
        return NextStage(stage=first, text=first)
    opened = open_reviews(state)
    if opened:
        return _after_open_findings(state, opened, record)
    revised = _revised_object(state, record)
    if revised == stops.SPECIFICATION:
        return NextStage(stage=revised, text=f"{revised} (re-specify)")
    phase_coverage = coverage(state)
    if phase_coverage.repair_pending:
        return NextStage(stage="implement", text="implement (repair)", repair=True)
    if revised:
        return NextStage(
            stage=revised,
            text=f"{revised} (critique again)",
            phases=phase_coverage.review_due.get(revised, ()),
        )
    if _plan_owed(state, record, phase_coverage):
        return NextStage(stage="plan", text="plan")
    if phase_coverage.remediation_pending:
        return _next_implementation(state, phase_coverage.remediation_pending)
    # Every pending phase is implemented before the code critics run, so one
    # review covers them all even when each phase was its own implement run.
    if phase_coverage.pending:
        return _next_implementation(state, phase_coverage.pending)
    stage = str(state.get("stage", ""))
    successor = record.successor(stage)
    if stage == "plan" and "plan-review" in accepted_skips(state):
        successor = "implement"
    pre_code_successor = (
        not phase_coverage.implemented
        and bool(successor)
        and successor not in ("code-review", "code-security-review", "accept", "close")
    )
    if not pre_code_successor:
        for review_stage, phases in phase_coverage.review_due.items():
            return NextStage(
                stage=review_stage,
                text=f"{review_stage} (phases {_join(phases)})",
                phases=phases,
            )
    if successor == "implement":
        return _next_implementation(state)
    if successor == "close" and not acceptance_satisfied(state):
        return NextStage(stage="accept", text="accept")
    if successor:
        return NextStage(stage=successor, text=successor)
    return NextStage(stage="", text="none (closed)" if stage == "close" else "unknown")


def acceptance_satisfied(state: dict[str, Any]) -> bool:
    """An included acceptance trial must accept the latest completed code work.

    A resolve pass whose recorded `tree` equals the latest valid accepted
    trial's implementation tree keeps that trial. A missing, `unknown`, or
    different tree counts as code work.
    """
    from adlc import acceptance, stops

    record = stops.for_record(state)
    if not record.applies("accept"):
        return True
    entries = [
        entry
        for entry in state.get("history") or []
        if type(entry.get("seq")) is int
        and record.flow.object_of(str(entry.get("stage"))) == "code"
    ]
    accepted_at = 0
    accepted_tree = None
    for entry in entries:
        if (
            entry.get("stage") == "accept"
            and entry.get("verdict") == "accepted"
            and ("trial" not in entry or not acceptance.entry_problems(state, entry))
            and entry["seq"] > accepted_at
        ):
            accepted_at = entry["seq"]
            accepted_tree = (
                (entry.get("trial") or {}).get("implementation", {}).get("tree")
            )
    changed_at = 0
    for entry in entries:
        if entry.get("stage") == "implement" and entry.get("repair") is True:
            tree = entry.get("tree")
            if not (tree == accepted_tree and acceptance.HASH.fullmatch(str(tree))):
                changed_at = max(changed_at, entry["seq"])
        elif not (entry.get("stage") == "accept" and entry.get("verdict") == "accepted"):
            changed_at = max(changed_at, entry["seq"])
        for result in entry.get("resolution") or []:
            resolution_seq = result.get("seq")
            if result.get("outcome") == "record" or type(resolution_seq) is not int:
                continue
            tree = result.get("tree")
            if tree == accepted_tree and acceptance.HASH.fullmatch(str(tree)):
                continue
            changed_at = max(changed_at, resolution_seq)
    return accepted_at > changed_at


def _revised_object(state: dict[str, Any], record: Any) -> str:
    """The stage to run again when the latest event is a `revised` or
    `respecify` pass.

    After `revised` the author asked for another round, so the object's first
    critic this record runs is next. After `respecify` the operator confirmed
    that an approved requirement is wrong, so `specification` is next, as a
    re-specification. Once that stage has run, a later history entry is the
    latest event and the flow continues as usual.
    """
    latest_seq, latest_pass, stage = -1, None, ""
    for entry in state.get("history") or []:
        if int(entry.get("seq") or 0) > latest_seq:
            latest_seq, latest_pass = int(entry.get("seq") or 0), None
        for result in entry.get("resolution") or []:
            if int(result.get("seq") or 0) > latest_seq:
                latest_seq, latest_pass = int(result.get("seq") or 0), result
                stage = str(entry.get("stage") or "")
    if latest_pass is not None and latest_pass.get("outcome") == "respecify":
        from adlc import stops

        return stops.SPECIFICATION
    if latest_pass is None or latest_pass.get("outcome") != "revised":
        return ""
    critics = record.object_critics(record.flow.object_of(stage))
    return critics[0] if critics else ""


def _after_open_findings(
    state: dict[str, Any], opened: list[dict[str, Any]], record: Any
) -> NextStage:
    """The object's next critic while one remains, else its author's resolve.

    A review is not repeated because its findings are open: the critics of one
    object all report before its author decides every finding in one resolve.
    A phased critic runs only for the phases still due for it.
    """
    latest = max(opened, key=lambda entry: int(entry.get("seq") or 0))
    name = record.flow.object_of(str(latest.get("stage")))
    chain = record.object_critics(name)
    ran = [
        str(entry.get("stage"))
        for entry in state.get("history") or []
        if entry.get("stage") in chain
    ]
    remaining = chain[chain.index(ran[-1]) + 1 :] if ran else ()
    for critic in remaining:
        if critic not in execution.PHASED_RUN_STAGES:
            return NextStage(stage=critic, text=critic)
        due = coverage(state).review_due.get(critic)
        if due:
            return NextStage(
                stage=critic, text=f"{critic} (phases {_join(due)})", phases=due
            )
    reviews = [
        entry
        for entry in opened
        if not name or record.flow.object_of(str(entry.get("stage"))) == name
    ]
    paths = tuple(str(e.get("review") or "") for e in reviews)
    stopped = disposition(state, paths)
    if stopped:
        labels = {str(e.get("review") or ""): _review_label(e) for e in reviews}
        owners = {
            (finding, str(e.get("review") or "")): owner
            for e in reviews
            for finding, owner in standing_stops(state, e).items()
        }

        def waits(finding: str, path: str) -> str:
            owner = owners.get((finding, path), "")
            return (
                f"operator's question {owner} about " if owner.startswith("Q") else ""
            )

        return NextStage(
            stage="resolve",
            text="resolve (disposition: "
            + "; ".join(
                f"{waits(finding, path)}{finding} in {labels[path]}"
                for finding, path in stopped
            )
            + ")",
            reviews=paths,
            stopped=stopped,
        )
    return NextStage(
        stage="resolve",
        text="resolve (" + "; ".join(_review_label(e) for e in reviews) + ")",
        reviews=paths,
    )


def derive_next(state: dict[str, Any]) -> str:
    """The next stage per the run protocol, as the text the timeline prints."""
    return derive_next_stage(state).text


def _ordered(phases: Any) -> tuple[str, ...]:
    return tuple(sorted((str(p) for p in phases), key=execution.phase_key))


def _review_label(entry: dict[str, Any]) -> str:
    phases = entry.get("phases")
    suffix = f", phases {_join(phases)}" if phases else ""
    return f"{entry.get('stage')}{suffix}"


def _join(phases: Any) -> str:
    return ", ".join(_ordered(phases))
