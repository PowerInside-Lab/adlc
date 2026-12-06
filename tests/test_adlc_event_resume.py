"""The worker assessment from hook events, and the coordinator decisions that
use it."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from test_adlc_coordination import SLUG, _hook_worker, _worker_events

from adlc import coordination, state, worker_observation


def _record(repo: Path) -> dict[str, Any]:
    return state.load(repo, SLUG).state


def _ps_start(hour: int) -> str:
    """A `ps -o lstart` value for 2026-11-13 at `hour`:00:02 UTC."""
    instant = datetime(2026, 11, 13, hour, 0, 2, tzinfo=UTC).astimezone()
    return instant.strftime("%a %b %d %H:%M:%S %Y")


@pytest.mark.parametrize("writer", ["exited", "parent", "child"])
def test_reset_never_stops_a_missing_terminal(
    repo: Path, monkeypatch: pytest.MonkeyPatch, writer: str
) -> None:
    ctx, assignment = _hook_worker(repo, monkeypatch)
    _worker_events(repo, assignment, [("PreToolUse", "Bash"), ("Stop", None)])
    shown = replace(
        ctx.orca.worker_show(assignment.dispatch_id),
        liveness="unverifiable",
        host_liveness="unverifiable",
        receipt={
            "projection": {
                "resource": {
                    "state": "external",
                    "ownerDispatchId": assignment.dispatch_id,
                    "terminalState": "retained",
                }
            }
        },
    )
    monkeypatch.setattr(ctx.orca, "worker_show", lambda *args: shown)
    monkeypatch.setattr(ctx.orca, "terminal_list", lambda: [])
    processes = {}
    if writer == "parent":
        processes[400] = (1, "original", "codex")
    elif writer == "child":
        assignment.writer_children = [{"pid": 500, "started": _ps_start(15)}]
        processes[500] = (1, _ps_start(15), "python writer.py")
    monkeypatch.setattr(worker_observation, "_processes", lambda: processes)
    reason, receipt = coordination._stop_attempt(ctx, assignment)
    if writer == "exited":
        assert not reason and receipt["closed_terminal"] == assignment.terminal
    else:
        assert reason and not receipt
    assert not any(
        call[0] in {"worker_stop", "terminal_close"} for call in ctx.orca.calls
    )


def test_only_a_child_started_after_the_first_tool_call_holds_an_ended_turn(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, assignment = _hook_worker(repo, monkeypatch)
    # The first tool call is at 15:00:02; the writer child started after it.
    _worker_events(repo, assignment, [("PreToolUse", "Bash"), ("Stop", None)])
    started = _ps_start(15)
    assignment.writer_children = [{"pid": 500, "started": started}]
    monkeypatch.setattr(
        worker_observation,
        "_processes",
        lambda: {400: (1, "original", "codex"), 500: (1, started, "python writer.py")},
    )
    proof = worker_observation.assessment(ctx, assignment, _record(repo))
    assert proof.status == "active"


def test_an_unmarked_submission_holds_the_terminal_until_its_turn_ends(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, assignment = _hook_worker(repo, monkeypatch)
    operator_turn = [("Stop", None), ("UserPromptSubmit", None)]
    _worker_events(repo, assignment, operator_turn)
    turn, _gap = worker_observation.hook_turn(ctx, assignment)
    assert worker_observation.operator_hold(ctx, assignment, turn)
    assert worker_observation.assessment(ctx, assignment, _record(repo)).status == (
        "protected"
    )
    answer = coordination.next_assignment(repo, SLUG, context=ctx)
    assert answer["action"] == "await" and answer["waiting_for_operator"]

    _worker_events(repo, assignment, [*operator_turn, ("Stop", None)])
    turn, _gap = worker_observation.hook_turn(ctx, assignment)
    assert not worker_observation.operator_hold(ctx, assignment, turn)
    assert worker_observation.assessment(ctx, assignment, _record(repo)).status == (
        "completed"
    )
    assert coordination.next_assignment(repo, SLUG, context=ctx)["action"] == "verify"
    assert not ctx.driver.coordinator.get("questions")


def test_a_critic_holds_its_terminal_only_from_its_second_turn(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, assignment = _hook_worker(repo, monkeypatch)
    assignment.kind = "critic"
    _worker_events(repo, assignment, [("PreToolUse", "Bash")], marked=False)
    turn, _gap = worker_observation.hook_turn(ctx, assignment)
    assert turn is not None
    assert not worker_observation.operator_hold(ctx, assignment, turn)

    _worker_events(
        repo, assignment, [("Stop", None), ("UserPromptSubmit", None)], marked=False
    )
    turn, _gap = worker_observation.hook_turn(ctx, assignment)
    assert worker_observation.operator_hold(ctx, assignment, turn)
    assert worker_observation.assessment(ctx, assignment, _record(repo)).status == (
        "protected"
    )


@pytest.mark.parametrize(
    "sequence,marked",
    [
        ([("Interrupt", None)], True),
        ([("PreToolUse", "Bash"), ("SessionEnd", None)], True),
        ([("Stop", None), ("SessionEnd", None)], True),
        # A stage worker's ended turn tells nothing without its task.
        ([("PreToolUse", "Bash"), ("Stop", None)], False),
        (None, True),
    ],
)
def test_without_usable_events_only_the_exact_exit_completes_the_worker(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    sequence: list[tuple[str, str | None]] | None,
    marked: bool,
) -> None:
    ctx, assignment = _hook_worker(repo, monkeypatch)
    if sequence is not None:
        _worker_events(repo, assignment, sequence, marked=marked)
    proof = worker_observation.assessment(ctx, assignment, _record(repo))
    assert proof.status == "unavailable"
    answer = coordination.next_assignment(repo, SLUG, context=ctx)
    assert answer["action"] == "await" and answer.get("unclear")


def test_reset_leaves_a_terminal_alone_while_the_operator_holds_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, assignment = _hook_worker(repo, monkeypatch)
    assignment.accepted = False
    _worker_events(repo, assignment, [("Stop", None), ("UserPromptSubmit", None)])
    monkeypatch.setattr(coordination, "_evaluate_completion", lambda *a: None)
    monkeypatch.setattr(coordination, "_run_bound", lambda *a: True)
    result = coordination._reset_locked(ctx, "repair a failed assignment")
    assert result["action"] == "held" and ctx.driver.assignment is not None
    assert not any(
        call[0] in {"terminal_close", "terminal_send", "worker_stop"}
        for call in ctx.orca.calls
    )
