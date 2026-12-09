"""Workflow decisions on local schema-4 records, independent of report rendering."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from adlc import lifecycle, workflow_rules

AUDIT = {
    "started": "2026-08-18T09:00:00Z",
    "finished": "2026-08-18T10:00:00Z",
    "tool": "codex",
    "model": "gpt-6-astra",
    "provider": "openai",
    "effort": "ultra",
    "base_commit": "abc1234",
}


def _span(seq: int) -> dict[str, str]:
    """Ten minutes apart per `seq`, so every run has its own ordered instants."""
    start = 9 * 60 + (seq - 1) * 10
    return {
        "started": f"2026-08-18T{start // 60:02d}:{start % 60:02d}:00Z",
        "finished": f"2026-08-18T{(start + 5) // 60:02d}:{(start + 5) % 60:02d}:00Z",
    }


def _entry(seq: int, stage: str, **extra: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "seq": seq,
        "stage": stage,
        **AUDIT,
        **_span(seq),
        "verdict": "done",
    }
    entry.update(extra)
    return entry


def _pass(seq: int, outcome: str = "all-closed", **extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "seq": seq,
        **AUDIT,
        **_span(seq),
        "outcome": outcome,
        "summary": f"{outcome} summary",
    }
    result.update(extra)
    return result


_CODE = "docs/features/demo/code-review.md"
_SEC = "docs/features/demo/code-security-review.md"
_D16_AT = "2026-08-18T10:52:00Z"


_INCIDENT = [
    _pass(10, "partial", remaining=["F11"]),
    _pass(12, "partial", remaining=["F11"], blocked={"F11": "D16"}),
]


def _state(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "schema": 4,
        "slug": "demo",
        "title": "Demo feature",
        "risk": "low",
        "stage": "implement",
        "status": "active",
        "workflow": {"reviews": "reviewed", "stops": "every-stop"},
        "created": "2026-08-18T08:00:00Z",
        "updated": "2026-08-18T11:00:00Z",
        "base_commit": "abc1234",
        "task": "",
        "documents": {},
        "spec_amendments": [],
        "history": [
            _entry(1, "specification", verdict="scoped"),
            _entry(2, "plan"),
            _entry(
                3,
                "plan-review",
                verdict="reject",
                review="docs/features/demo/plan-review.md",
                findings=["F1", "F2"],
                resolution=[_pass(4, summary="2 closed")],
            ),
            _entry(5, "implement", phases=["1", "2"], verdict="implemented"),
        ],
        "decisions": [],
        "open_questions": [],
        "execution": [],
    }
    state.update(overrides)
    return state


def _at_stage(stage: str, **overrides: Any) -> dict[str, Any]:
    """A state whose history ends at `stage` and nothing else decides, so the
    successor table answers."""
    return _state(
        stage=stage,
        history=[_entry(1, stage, verdict="accepted" if stage == "accept" else "done")],
        **overrides,
    )


@pytest.mark.parametrize("risk", ["low", "high"])
@pytest.mark.parametrize(
    ("overrides", "accepted"),
    [
        ({}, True),
        ({"decided_by": "default"}, False),
        ({"decision": "   "}, False),
    ],
)
def test_the_merge_verification_skip_validates_like_a_review_skip(
    risk: str, overrides: dict[str, Any], accepted: bool
) -> None:
    """The merge's skip token is accepted at any risk by the same validator,
    and it names no stage, so it satisfies no review prerequisite."""
    decision = {
        "question": workflow_rules.risk_acceptance_question(
            workflow_rules.FULL_VERIFICATION_SKIP
        ),
        "class": "security",
        "decided_by": "user",
        "decision": "The operator merges without the full pass.",
        **overrides,
    }
    state = _at_stage("plan", risk=risk, decisions=[decision])

    assert workflow_rules.accepted_skips(state) == (
        {workflow_rules.FULL_VERIFICATION_SKIP} if accepted else set()
    )
    assert (workflow_rules.risk_acceptance_problems(decision, "") == []) == accepted
    assert workflow_rules.derive_next(state) == "plan-review"
    assert not workflow_rules.plan_review_satisfied(state)


def _code_reviewed(
    risk: str, findings: list[str], passes: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """One implemented phase and a completed code review of it."""
    review = _entry(
        6,
        "code-review",
        phases=["1"],
        verdict="do-not-ship" if findings else "ship",
        review="docs/features/demo/code-review.md",
        findings=findings,
    )
    if passes is not None:
        review["resolution"] = passes
    state = _state(risk=risk, stage="code-review")
    state["history"][3] = _entry(5, "implement", phases=["1"], verdict="done")
    state["history"].append(review)
    return state


def _stopped_state(
    passes: list[dict[str, Any]], decisions: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """The incident's two reviews of one object: the code review with F11 and
    F12 and the security review with S4, both covered by the same passes.
    D16 is the operator's `[Q4]` answer, recorded before the blocking pass."""
    state = _code_reviewed("high", ["F11", "F12"])
    state["history"][-1]["review"] = _CODE
    state["history"].append(
        _entry(
            7,
            "code-security-review",
            phases=["1"],
            verdict="must-fix",
            review=_SEC,
            findings=["S4"],
        )
    )
    state["stage"] = "code-security-review"
    for entry in state["history"][-2:]:
        entry["resolution"] = [copy.deepcopy(p) for p in passes]
    state["decisions"] = [
        {
            "id": "D16",
            "at": _D16_AT,
            "stage": "resolve",
            "review": _CODE,
            "question": "[Q4] May I run the four paid native cases?",
            "decision": "Stop further native trials. Ask for no new spending.",
            "decided_by": "user",
            "class": "product",
        },
        *(decisions or []),
    ]
    return state


def _finding_decision(
    identifier: str, at: str, decided_by: str, question: str = "Decision for F11 in "
) -> dict[str, Any]:
    return {
        "id": identifier,
        "at": at,
        "stage": "resolve",
        "review": _CODE,
        "question": f"{question}code-review.md",
        "decision": "Defer F11 to a follow-up issue.",
        "decided_by": decided_by,
        "class": "engineering-local",
    }


def test_an_operators_stop_on_all_remaining_work_derives_a_disposition() -> None:
    """The LT-511 incident (`adlc-orca-orchestrator-v3`): pass 91 left F11 open,
    D16 stopped the spending, and pass 95 recorded the stop. F12 and S4 were
    repaired, so only F11 remains."""
    state = _stopped_state(_INCIDENT)
    code, security = state["history"][-2:]
    assert workflow_rules.remaining_findings(code) == ["F11"]
    assert workflow_rules.remaining_findings(security) == []
    assert workflow_rules.standing_stops(state, code) == {"F11": "D16"}
    assert workflow_rules.standing_stops(state, security) == {}
    following = workflow_rules.derive_next_stage(state)
    assert following.stage == "resolve"
    assert following.stopped == (("F11", _CODE),)
    assert following.reviews == (_CODE, _SEC)


def test_a_stop_survives_an_unrelated_repair_and_a_default_decision() -> None:
    """With F12 still open the ordinary resolve runs. A later pass that does
    not repeat the stop, on a changed tree, keeps it; so does a `default`
    decision about another finding."""
    state = _stopped_state(
        [
            _pass(10, "partial", remaining=["F11", "F12"], blocked={"F11": "D16"}),
        ]
    )
    following = workflow_rules.derive_next_stage(state)
    assert following.stage == "resolve" and following.stopped == ()
    for entry in state["history"][-2:]:
        entry["resolution"].append(
            _pass(12, "partial", remaining=["F11"], tree="b" * 40)
        )
    state["decisions"].append(
        _finding_decision(
            "D17", "2026-08-18T11:30:00Z", "default", "Decision for F12 in "
        )
    )
    code = state["history"][-2]
    assert workflow_rules.standing_stops(state, code) == {"F11": "D16"}
    assert workflow_rules.derive_next_stage(state).stopped == (("F11", _CODE),)


def test_only_a_later_user_decision_or_closure_ends_the_stop() -> None:
    """A `default` decision leaves the stop; the operator's own decision, with
    or without the `[Q<n>] ` prefix, ends it; and closing the reviews ends it."""
    state = _stopped_state(
        _INCIDENT, [_finding_decision("D22", "2026-08-18T11:20:00Z", "default")]
    )
    code = state["history"][-2]
    assert workflow_rules.standing_stops(state, code) == {"F11": "D16"}
    for prefix in ("", "[Q5] "):
        state["decisions"] = [
            *state["decisions"][:1],
            _finding_decision(
                "D23", "2026-08-18T11:21:00Z", "user", f"{prefix}Decision for F11 in "
            ),
        ]
        assert workflow_rules.standing_stops(state, code) == {}
        following = workflow_rules.derive_next_stage(state)
        assert following.stage == "resolve" and following.stopped == ()
    # A decision made before the blocking pass finished does not end it.
    state["decisions"][1]["at"] = "2026-08-18T10:54:00Z"
    assert workflow_rules.standing_stops(state, code) == {"F11": "D16"}
    for entry in state["history"][-2:]:
        entry["resolution"].append(_pass(14, "all-closed"))
    assert workflow_rules.standing_stops(state, code) == {}
    released = workflow_rules.derive_next_stage(state)
    assert released.stage != "resolve" and released.stopped == ()


def test_failed_implement_keeps_phase_pending_on_planned_and_unplanned_records() -> (
    None
):
    """ADLC keep-list items 2 and 7 (AD-405): a failed implement completion
    satisfies no phase obligation on planned or unplanned records, never
    advances to code-review or close, refuses close while pending, and lets a
    later done run move coverage to review_due."""
    planned = _state(
        workflow={"reviews": "planned", "stops": "no-stops"},
        phases=[
            {"id": "ph1-a", "status": "required"},
            {"id": "ph2-b", "status": "required"},
        ],
        history=[
            _entry(1, "specification", verdict="ready", notes="spec"),
            _entry(2, "plan", verdict="done", notes="plan"),
            _entry(
                3,
                "plan-review",
                verdict="approve",
                review="docs/features/demo/plan-review.md",
                findings=[],
                notes="approved",
            ),
            _entry(4, "implement", phases=["ph1-a"], verdict="failed", notes="failed"),
        ],
    )
    planned_cov = workflow_rules.coverage(planned)
    assert planned_cov.pending == ("ph1-a", "ph2-b")
    assert planned_cov.implemented == ()
    assert planned_cov.review_due == {}
    planned_next = workflow_rules.derive_next_stage(planned)
    assert planned_next.stage == "implement"
    assert planned_next.phases == ("ph1-a", "ph2-b")

    planned["history"].extend(
        [
            _entry(5, "implement", phases=["ph1-a"], verdict="done", notes="a done"),
            _entry(6, "implement", phases=["ph2-b"], verdict="done", notes="b done"),
        ]
    )
    done_cov = workflow_rules.coverage(planned)
    assert done_cov.pending == ()
    assert done_cov.implemented == ("ph1-a", "ph2-b")
    assert done_cov.review_due == {"code-review": ("ph1-a", "ph2-b")}
    assert workflow_rules.derive_next_stage(planned).stage == "code-review"

    unplanned = _state(
        workflow={"reviews": "direct", "stops": "no-stops"},
        phases=[],
        history=[
            _entry(1, "specification", verdict="ready", notes="spec"),
            _entry(
                2, "implement", phases=["ph1-work"], verdict="failed", notes="failed"
            ),
        ],
    )
    unplanned_cov = workflow_rules.coverage(unplanned)
    assert unplanned_cov.pending == ("ph1-work",)
    assert unplanned_cov.implemented == ()
    assert unplanned_cov.review_due == {}
    unplanned_next = workflow_rules.derive_next_stage(unplanned)
    assert unplanned_next.stage == "implement"
    assert unplanned_next.phases == ("ph1-work",)

    # Refusal + control proof: close refuses while the unplanned failed phase
    # remains pending; adding a done completion for that phase passes.
    closed_while_pending = copy.deepcopy(unplanned)
    closed_while_pending["stage"] = "close"
    closed_while_pending["status"] = "closed"
    closed_while_pending["history"].append(
        _entry(3, "close", verdict="closed", notes="closed")
    )
    assert lifecycle.validate(closed_while_pending)

    completed_unplanned = copy.deepcopy(unplanned)
    completed_unplanned["history"].append(
        _entry(3, "implement", phases=["ph1-work"], verdict="done", notes="done")
    )
    resumed_cov = workflow_rules.coverage(completed_unplanned)
    assert resumed_cov.pending == ()
    assert resumed_cov.implemented == ("ph1-work",)
    assert resumed_cov.review_due == {"code-review": ("ph1-work",)}
    assert workflow_rules.derive_next_stage(completed_unplanned).stage == "code-review"

    closed_after_done = copy.deepcopy(completed_unplanned)
    closed_after_done["stage"] = "close"
    closed_after_done["status"] = "closed"
    closed_after_done["history"].append(
        _entry(4, "close", verdict="closed", notes="closed")
    )
    assert lifecycle.validate(closed_after_done) == []
