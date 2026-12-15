"""The accept stage and the compaction of verification evidence.

A resolved acceptance defect needs another accepted trial before close, and
the compaction of `verification.yml` keeps every fact that the KPIs and the
timeline read.
"""

from __future__ import annotations

from typing import Any

from adlc import kpi, lifecycle, timeline, workflow_rules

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


def _accepted_entry(seq: int, findings: list[str], **extra: Any) -> dict[str, Any]:
    return _entry(
        seq,
        "accept",
        verdict="defects" if findings else "accepted",
        review="docs/features/demo/accept.md",
        findings=findings,
        **extra,
    )


def test_ad662_counts_a_resolve_pass_shared_by_two_reviews_once() -> None:
    """AD-662 counted the same work twice when the two critics shared a fix."""
    record = _code_reviewed("high", ["F3"], [_pass(8)])
    record["history"].append(
        _entry(
            7,
            "code-security-review",
            phases=["1"],
            verdict="must-fix",
            review="docs/features/demo/code-security-review.md",
            findings=["S1"],
            resolution=[_pass(8)],
        )
    )
    # The plan had its own pass (4), then both code reviews shared pass 8.
    assert kpi.compute(record, kpi.Inputs()).resolve_passes == 2


def test_unphased_lead_reviews_keep_the_prior_round_and_completed_count() -> None:
    """AD-664 put all six returning reports in round one and lost their references."""
    record = _state(
        execution_mode="lead",
        workflow={"route": "direct", "stops": "no-stops"},
        phases=[],
        history=[_entry(1, "specification"), _entry(7, "implement", phases=[])],
    )
    # Review, resolve, new findings and failed earlier checks from the saved record.
    rounds = [
        (11, 13, ["F1", "F2", "F3", "F4", "F5", "K1", "K2"], []),
        (16, 18, ["F6"], ["F1"]),
        (22, 24, ["F7"], []),
        (27, 29, ["F8", "K3"], []),
        (32, 34, ["F9"], ["F8"]),
        (37, 39, ["F10"], []),
        (42, 44, ["F11", "F12", "F13", "F14", "F15", "F16", "F17"], []),
    ]
    reviews = []
    for number, (seq, resolve, findings, closures) in enumerate(rounds, 1):
        context = workflow_rules.review_context(record, "code-review")
        assert context.rounds == {"code": number}
        assert context.previous == tuple(reviews[-1:])
        assert context.older == tuple(reviews[:-1])

        suffix = "" if number == 1 else f"-{number}"
        review = _entry(
            seq,
            "code-review",
            phases=[],
            verdict="do not ship",
            review=f"code-review{suffix}.md",
            findings=findings,
            closure_findings=closures,
            resolution=[_pass(resolve)],
        )
        reviews.append(review)
        record["history"].append(review)

    # The last resolve closed findings without another completed review.
    assert kpi.object_review_rounds(record)["code"] == kpi.ReviewRounds(
        "completed", {"code": 7}
    )


def test_resolved_acceptance_defects_require_another_trial_before_close() -> None:
    state = _code_reviewed("low", [])
    state["history"].append(_accepted_entry(7, ["F3"], resolution=[_pass(8)]))
    state["stage"] = "accept"
    assert workflow_rules.derive_next_stage(state).stage == "accept"
    assert lifecycle.crossing_problems(state, "close")
    state["history"].append(_accepted_entry(9, []))
    assert workflow_rules.derive_next_stage(state).stage == "close"
    assert lifecycle.crossing_problems(state, "close") == []


def test_compact_evidence_preserves_kpis_and_the_complete_timeline() -> None:
    from adlc import verify, workspace

    record = _state()
    rows = [
        {
            "seq": 1,
            "scope": "debug",
            "stage": "implement",
            "checks": [{"name": "tests", "seconds": 7}],
            "suites": {
                "adlc": {
                    "cases": {"t.py::test_case": {"outcome": "passed", "origin_run": 1}}
                }
            },
        },
        {
            "seq": 2,
            "scope": "debug",
            "stage": "resolve",
            "checks": [],
            "suites": {
                "adlc": {
                    "cases": {
                        "t.py::test_case": {
                            "outcome": "passed",
                            "origin_run": 1,
                            "retained": True,
                        }
                    }
                }
            },
        },
    ]
    before = kpi.Inputs(verification_runs=rows)
    after = kpi.Inputs(
        verification_runs=workspace.parse_verification(verify._records_text(rows))[
            "runs"
        ]
    )
    assert kpi.compute(record, before) == kpi.compute(record, after)
    assert timeline.render(
        record, "docs/features/demo/adlc.yml", before
    ) == timeline.render(record, "docs/features/demo/adlc.yml", after)


def test_dual_marker_acceptance_and_unowned_or_edited_refusal(tmp_path) -> None:
    """Keep-list item 2: both legacy and new markers classify as owned/current/stale,
    while hand-edited or unowned files are refused without overwriting."""
    import hashlib

    ws_dir = tmp_path / "docs" / "features" / "demo"
    ws_dir.mkdir(parents=True)
    rendered = timeline.render(_state(), "docs/features/demo/adlc.yml")
    target = ws_dir / "timeline.md"

    # Control 1: current `./adlc timeline` marker output classifies as owned and current.
    target.write_text(rendered, encoding="utf-8")
    assert timeline.is_owned(target)
    assert timeline.classify_content(tmp_path, target, rendered).status == "current"

    # Control 2: legacy marker with a valid fingerprint classifies as owned and
    # current against itself (or stale against the new marker), never unowned/edited.
    body_without_fp = rendered.replace(
        timeline.CURRENT_GENERATED_MARKER, timeline.LEGACY_GENERATED_MARKER, 1
    )
    lines = body_without_fp.splitlines(keepends=True)
    unsigned = (
        lines[0] + "<!-- ADLC timeline sha256:  -->\n" + "".join(lines[2:])
    ).encode("utf-8")
    digest = hashlib.sha256(unsigned).hexdigest()
    legacy_marker_content = (
        lines[0] + f"<!-- ADLC timeline sha256: {digest} -->\n" + "".join(lines[2:])
    )
    target.write_text(legacy_marker_content, encoding="utf-8")
    assert timeline.is_owned(target)
    assert (
        timeline.classify_content(tmp_path, target, legacy_marker_content).status
        == "current"
    )
    assert timeline.classify_content(tmp_path, target, rendered).status == "stale"

    # Refusal 1: hand-edited file with valid marker classifies as edited and stays intact.
    edited_text = rendered + "\nhand edit\n"
    target.write_text(edited_text, encoding="utf-8")
    edited_item = timeline.classify_content(tmp_path, target, rendered)
    assert edited_item.status == "edited"
    assert edited_item.problems
    assert target.read_text(encoding="utf-8") == edited_text

    # Refusal 2: unowned file without an accepted marker is refused and not owned.
    unowned_text = "# Manual notes\n"
    target.write_text(unowned_text, encoding="utf-8")
    assert not timeline.is_owned(target)
    unowned_item = timeline.classify_content(tmp_path, target, rendered)
    assert unowned_item.status == "unowned"
    assert unowned_item.problems
    assert target.read_text(encoding="utf-8") == unowned_text
