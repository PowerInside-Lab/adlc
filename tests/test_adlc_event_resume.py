"""The worker assessment from hook events, and the coordinator decisions that
use it."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_adlc_coordination import SLUG, _hook_worker, _worker_events

from adlc import coordination, operator_record, orca_cli, state, worker_observation


def test_activation_uses_the_manual_session_end_without_a_dispatch_mark(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC items 2 and 5: a manual open run survives activation only after its own turn ends."""
    ctx, assignment = _hook_worker(repo, monkeypatch, tool="claude-code")
    assignment.kind = "manual"
    record_before = state.load(repo, SLUG).path.read_bytes()
    _worker_events(repo, assignment, [("PreToolUse", "Bash")], marked=False)
    assert worker_observation.activation_assessment(ctx, assignment).status != "completed"
    assert state.load(repo, SLUG).path.read_bytes() == record_before
    _worker_events(repo, assignment, [("PreToolUse", "Bash"), ("Stop", None)], marked=False)
    assert worker_observation.activation_assessment(ctx, assignment).status == "completed"
    assert state.load(repo, SLUG).path.read_bytes() == record_before
    session = assignment.native_session
    assignment.native_session = ""
    assert worker_observation.activation_assessment(ctx, assignment).status == "unavailable"
    assignment.native_session = session
    monkeypatch.setattr(worker_observation, "_processes", lambda: None)
    assert worker_observation.activation_assessment(ctx, assignment).status == "unavailable"


def test_manual_codex_activation_requires_exact_exit_and_no_surviving_child(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC item 5: a manual Codex session without hooks is held until its exact exit."""
    ctx, assignment = _hook_worker(repo, monkeypatch, tool="codex")
    assignment.kind = "manual"
    assert worker_observation.activation_assessment(ctx, assignment).status == "unavailable"
    monkeypatch.setattr(worker_observation, "_processes", lambda: {})
    assert worker_observation.activation_assessment(ctx, assignment).status == "completed"
    started = _ps_start(15)
    assignment.writer_children = [{"pid": 500, "started": started}]
    monkeypatch.setattr(worker_observation, "_processes", lambda: {500: (1, started, "python writer.py")})
    assert worker_observation.activation_assessment(ctx, assignment).status == "active"
    monkeypatch.setattr(worker_observation, "_processes", lambda: None)
    assert worker_observation.activation_assessment(ctx, assignment).status == "unavailable"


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


def test_a_logged_stop_after_the_answer_ends_the_answering_turn_wait(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 7 (AD-585): a `Stop` hook cancelled after writing its
    `Stop` event line left `turn_ended` empty and kept `coordination.plan` in
    `await` until the terminal exited."""
    from test_adlc_events import _observed_row

    ctx, assignment = _hook_worker(repo, monkeypatch, tool="claude-code")
    monkeypatch.setattr(orca_cli, "Orca", lambda *args, **kwargs: ctx.orca)
    event_path = _worker_events(
        repo, assignment, [("PostToolUse", "AskUserQuestion")]
    )
    record = operator_record.record_path(repo, SLUG)
    record.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "terminal": assignment.terminal,
                        "session": assignment.native_session,
                        "harness": "claude-code",
                        "role": "worker",
                        "reason": "question",
                        "shown": "2026-11-13T15:00:01Z",
                        "answered": "2026-11-13T15:00:02Z",
                        "turn_ended": "",
                        "exited": "",
                        "copied": False,
                    }
                ],
                "checks": {},
                "wakes": [],
            }
        ),
        encoding="utf-8",
    )

    assert coordination.plan(repo, SLUG, orca=ctx.orca)["action"] == "await"

    stop_row = _observed_row(
        repo,
        "Stop",
        2,
        at="2026-11-13T15:00:02.500000Z",
        session=assignment.native_session,
        terminal=assignment.terminal,
        harness="claude-code",
    )
    with event_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(stop_row) + "\n")

    assert json.loads(record.read_text(encoding="utf-8"))["entries"][0]["turn_ended"] == ""
    assert coordination.plan(repo, SLUG, orca=ctx.orca)["action"] == "verify"


def test_ad595_same_second_answered_question_copies_once(repo: Path) -> None:
    """ADLC keep-list items 2 & 7 (AD-595): a same-second answered question
    (`shown == answered`), including one starting at the exact second an
    earlier wait ended, writes one zero-duration `human-wait` row, marks the
    entry copied, and appends no duplicate on later saves."""
    from adlc import state

    ws = state.load(repo, SLUG)
    ws.state.setdefault("execution", []).append(
        {
            "seq": state.next_seq(ws.state),
            "kind": "human-wait",
            "started": "2026-11-13T15:00:00Z",
            "ended": "2026-11-13T15:00:05Z",
            "reason": "approval",
        }
    )
    state.save(ws)

    record = operator_record.record_path(repo, SLUG)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "terminal": "term_1",
                        "session": "12345678-1234-1234-1234-123456789abc",
                        "harness": "codex",
                        "role": "worker",
                        "reason": "question",
                        "shown": "2026-11-13T15:00:05Z",
                        "answered": "2026-11-13T15:00:05Z",
                        "turn_ended": "2026-11-13T15:00:06Z",
                        "exited": "",
                        "copied": False,
                    }
                ],
                "checks": {},
                "wakes": [],
            }
        ),
        encoding="utf-8",
    )

    ws = state.load(repo, SLUG)
    assert operator_record.copy_to(ws)
    state.save(ws)
    operator_record.mark_copied(ws)

    saved_entries = json.loads(record.read_text(encoding="utf-8"))["entries"]
    assert saved_entries[0]["copied"] is True

    ws = state.load(repo, SLUG)
    assert operator_record.copy_to(ws) == []
    waits = [
        row
        for row in ws.state["execution"]
        if row.get("kind") == "human-wait"
        and row.get("started") == "2026-11-13T15:00:05Z"
    ]
    assert len(waits) == 1
    assert waits[0]["ended"] == "2026-11-13T15:00:05Z"


def test_settle_protects_live_worker_and_continued_author_while_releasing_idle_settled_worker(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC item 5: `settle()` keeps a terminal while an operator wait, an open hook
    turn, or an author continuation is active, and releases a settled non-author once idle."""
    ctx, hook_close = _hook_worker(repo, monkeypatch, tool="claude-code")
    hook_close.stage = "close"
    hook_close.agent = "claude"
    hook_close.report = "Close committed."
    hook_close.report_outcome = "succeeded"
    hook_close.accepted = True
    ctx.driver.assignment = hook_close
    ctx.driver.authors = {}
    ctx.driver.save(ctx.state_path)
    ctx.orca.terminals[hook_close.terminal] = orca_cli.Terminal(hook_close.terminal)
    ctx.orca.shown[hook_close.dispatch_id] = orca_cli.Dispatch(
        hook_close.dispatch_id,
        task_id=hook_close.task_id,
        terminal=hook_close.terminal,
        state="succeeded",
        stage="settled",
        liveness="live",
        terminal_state="retained",
    )

    # Refusal 1: worker reported `worker_done` mid-turn (`Stop` has not fired yet) -> do not release.
    _worker_events(repo, hook_close, [("PreToolUse", "Bash")])
    coordination.settle(ctx, hook_close)
    assert ("worker_release", hook_close.dispatch_id) not in ctx.orca.calls

    # Control 1: once `Stop` fires and no child runs, settle() releases the `--keep-open` terminal.
    _worker_events(repo, hook_close, [("PreToolUse", "Bash"), ("Stop", None)])
    coordination.settle(ctx, hook_close)
    assert ("worker_release", hook_close.dispatch_id) in ctx.orca.calls

    close_assignment = coordination.Assignment(
        stage="close",
        step="dispatched",
        tool="antigravity",
        agent="antigravity",
        terminal="term_close",
        task_id="task_close",
        dispatch_id="ctx_close",
        report="Close committed; post-close review required.",
        report_outcome="failed",
        accepted=True,
        started="2026-11-13T15:00:00Z",
    )
    ctx.driver.assignment = close_assignment
    ctx.driver.authors = {}
    ctx.driver.save(ctx.state_path)
    ctx.orca.terminals["term_close"] = orca_cli.Terminal("term_close")

    # Refusal 2: while native operator wait is active, settle() protects the terminal.
    ctx.orca.shown["ctx_close"] = orca_cli.Dispatch(
        "ctx_close",
        task_id="task_close",
        terminal="term_close",
        state="failed",
        stage="settled",
        liveness="unverifiable",
        terminal_state="retained",
        receipt={"observation": {"agentWait": {"kind": "question"}}},
    )
    protected = coordination.settle(ctx, close_assignment)
    assert protected.get("state") == "protected"
    assert ("worker_release", "ctx_close") not in ctx.orca.calls

    # Control 2: once agentWait is None, settle() releases the settled non-author terminal
    # without demanding prior process exit.
    ctx.orca.shown["ctx_close"] = replace(
        ctx.orca.shown["ctx_close"],
        receipt={"observation": {"agentWait": None}},
    )
    coordination.settle(ctx, close_assignment)
    assert ("worker_release", "ctx_close") in ctx.orca.calls

    # Active author continuation (`resolve` with `agent == ""` reusing `owned_dispatch` terminal):
    # retains the author terminal while the author object remains upcoming.
    upcoming = coordination._author_object(state.load(repo, SLUG))
    assert upcoming
    resolve_assignment = coordination.Assignment(
        stage="resolve",
        step="dispatched",
        tool="antigravity",
        agent="",
        terminal="term_author",
        task_id="task_res",
        dispatch_id="ctx_res",
        report="Resolved review findings.",
        report_outcome="succeeded",
        accepted=True,
        started="2026-11-13T15:05:00Z",
    )
    ctx.driver.assignment = resolve_assignment
    ctx.driver.authors = {
        upcoming: {
            "terminal": "term_author",
            "tool": "antigravity",
            "dispatch_id": "ctx_res",
            "owned_dispatch": "ctx_orig_author",
            "agent": "",
        }
    }
    ctx.driver.save(ctx.state_path)
    ctx.orca.terminals["term_author"] = orca_cli.Terminal("term_author")
    ctx.orca.shown["ctx_res"] = orca_cli.Dispatch(
        "ctx_res",
        task_id="task_res",
        terminal="term_author",
        state="succeeded",
        stage="settled",
        liveness="unverifiable",
        terminal_state="retained",
        receipt={"observation": {"agentWait": None}},
    )
    coordination.settle(ctx, resolve_assignment)
    assert ("worker_retain", "ctx_res") in ctx.orca.calls
    assert ("worker_release", "ctx_res") not in ctx.orca.calls


def test_drop_assignment_drops_failed_delivery_worker_after_wait_clears_or_terminal_closes(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC item 5: `drop_assignment` refuses an unfinished delivery assignment
    while its terminal has an unknown/active operator wait or claims `succeeded`,
    and drops a `failed` delivery assignment once its terminal is closed or idle."""
    ctx, _ = _hook_worker(repo, monkeypatch, tool="claude-code")
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(worker_observation, "_processes", lambda: {})

    ws = state.load(repo, SLUG)
    template_entry = dict(ws.state["history"][-1])
    ws.state["status"] = "closed"
    ws.state["stage"] = "close"
    ws.state["history"].append(
        {
            **template_entry,
            "seq": int(template_entry["seq"]) + 1,
            "stage": "close",
            "verdict": "closed",
            "notes": "Closed feature.",
        }
    )
    state.save(ws)

    def make_delivery(report_outcome: str) -> coordination.Assignment:
        return coordination.Assignment(
            stage="close",
            step="dispatched",
            phases=[coordination.DELIVERY],
            tool="antigravity",
            agent="antigravity",
            terminal="term_deliv",
            task_id="task_deliv",
            dispatch_id="ctx_deliv",
            report="Blocked on merge check.",
            report_outcome=report_outcome,
            accepted=False,
            started="2026-11-13T15:00:00Z",
        )

    # Refusal 1: false `succeeded` report on unfinished delivery cannot be dropped.
    ctx.driver.assignment = make_delivery("succeeded")
    ctx.driver.save(ctx.state_path)
    ctx.orca.terminals["term_deliv"] = orca_cli.Terminal("term_deliv")
    ctx.orca.shown["ctx_deliv"] = orca_cli.Dispatch(
        "ctx_deliv",
        task_id="task_deliv",
        terminal="term_deliv",
        state="succeeded",
        stage="settled",
        liveness="exited",
        host_liveness="exited",
    )
    assert coordination.drop_assignment(repo, SLUG, orca=ctx.orca)["dropped"] is False
    assert coordination.DriverState.load(ctx.state_path, SLUG, str(repo)).assignment is not None

    # Refusal 2: `failed` report with open terminal and unknown Antigravity wait stays held.
    ctx.driver.assignment = make_delivery("failed")
    ctx.driver.save(ctx.state_path)
    ctx.orca.shown["ctx_deliv"] = orca_cli.Dispatch(
        "ctx_deliv",
        task_id="task_deliv",
        terminal="term_deliv",
        state="failed",
        stage="settled",
        liveness="unverifiable",
        terminal_state="retained",
        receipt={},
    )
    assert coordination.drop_assignment(repo, SLUG, orca=ctx.orca)["dropped"] is False
    assert coordination.DriverState.load(ctx.state_path, SLUG, str(repo)).assignment is not None

    # Control: once the operator closes the worker's terminal (no bound writers),
    # `drop_assignment` releases the retained Dispatch and clears the delivery assignment.
    ctx.orca.terminals.pop("term_deliv", None)
    assert coordination.drop_assignment(repo, SLUG, orca=ctx.orca) == {"dropped": True}
    assert coordination.DriverState.load(ctx.state_path, SLUG, str(repo)).assignment is None
    assert ("worker_release", "ctx_deliv") in ctx.orca.calls


@pytest.mark.parametrize("kind", ["manual", "critic"])
@pytest.mark.parametrize(
    "observed",
    [
        "Tue Dec 15 15:00:00 2026 UTC",
        "Tue Dec 15 15:00:00 2026",
        "mar. 15 déc. 10:00:00 2026",
    ],
    ids=["legacy-to-utc", "another-zone", "unreadable"],
)
def test_exit_evidence_holds_on_uncertain_start_and_releases_on_reassigned_pid(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    observed: str,
) -> None:
    """ADLC item 5 (AD-685): `_exit_evidence` never reports a live headless
    critic or manual worker as completed when its observed start time differs
    only by a time zone offset or cannot be parsed."""
    ctx, assignment = _hook_worker(repo, monkeypatch, tool="codex")
    assignment.kind = kind
    assignment.terminal = ""
    assignment.pid = 400
    assignment.pid_started = "Tue Dec 15 10:00:00 2026"
    inventory = {400: (1, observed, "codex")}
    monkeypatch.setattr(worker_observation, "_processes", lambda: inventory)
    assert worker_observation._exit_evidence(ctx, assignment).status == "unavailable"

    # Control: only the PID's start changes to an unrelated process.
    inventory[400] = (1, "Tue Dec 15 15:07:11 2026 UTC", "other")
    assert worker_observation._exit_evidence(ctx, assignment).status == "completed"


@pytest.mark.parametrize(
    "case",
    ["legacy-to-utc-live", "unknown-zone-bare", "unreadable", "legacy-to-utc-early"],
)
def test_live_child_handles_utc_legacy_and_unknown_zone_starts(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """ADLC item 5 (AD-685): `_live_child` keeps a live child across time zone
    and legacy-to-UTC changes, filters a UTC session service started before
    `since`, and releases when the PID is reassigned to another process."""
    since = "2026-12-15T15:00:00Z"
    saved = "Tue Dec 15 10:01:00 2026"
    observed = {
        "legacy-to-utc-live": "Tue Dec 15 15:01:00 2026 UTC",
        # Earlier clock time (UTC-10) while the test process may run in UTC-5.
        "unknown-zone-bare": "Tue Dec 15 05:01:00 2026",
        "unreadable": "mar. 15 déc. 10:01:00 2026",
        # Started 1 hour before `since` (14:00:00Z), saved in UTC-5 as 09:00:00.
        "legacy-to-utc-early": "Tue Dec 15 14:00:00 2026 UTC",
    }[case]
    if case == "legacy-to-utc-early":
        saved = "Tue Dec 15 09:00:00 2026"
    assignment = coordination.Assignment(
        "plan",
        tool="codex",
        pid=400,
        pid_started="Tue Dec 15 15:00:00 2026 UTC",
        writer_children=[{"pid": 500, "started": saved}],
    )
    processes = {500: (1, observed, "python writer.py")}
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    live = worker_observation._live_child(assignment, processes, since)
    if case == "legacy-to-utc-early":
        assert live == ""
    else:
        assert live == "500"
        # Control: only the PID's start changes to an unrelated process.
        processes[500] = (1, "Tue Dec 15 15:07:11 2026 UTC", "other")
        assert worker_observation._live_child(assignment, processes, since) == ""


def test_remember_children_and_bind_execution_handle_legacy_to_utc_shift(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC item 5 (AD-685): `remember_children` tracks descendants without
    duplicating entries across a legacy-to-UTC shift (and skips reassigned or
    unbound parents), and `bind_execution` accepts a legacy-to-UTC shift while
    refusing an unrelated start."""
    saved_parent = "Tue Dec 15 10:00:00 2026"
    utc_parent = "Tue Dec 15 15:00:00 2026 UTC"
    saved_child = "Tue Dec 15 10:01:00 2026"
    utc_child = "Tue Dec 15 15:01:00 2026 UTC"
    assignment = coordination.Assignment(
        "plan",
        tool="codex",
        pid=400,
        pid_started=saved_parent,
        writer_children=[{"pid": 401, "started": saved_child}],
    )
    processes = {
        400: (1, utc_parent, "codex"),
        401: (400, utc_child, "python existing.py"),
        402: (400, "Tue Dec 15 15:02:00 2026 UTC", "python new.py"),
    }
    worker_observation.remember_children(assignment, processes)
    assert [c["pid"] for c in assignment.writer_children] == [401, 402]

    # Control: reassigned parent PID does not adopt descendants.
    reassigned = coordination.Assignment(
        "plan", tool="codex", pid=400, pid_started=saved_parent
    )
    worker_observation.remember_children(
        reassigned,
        {
            400: (1, "Tue Dec 15 15:07:11 2026 UTC", "other"),
            403: (400, "Tue Dec 15 15:08:00 2026 UTC", "python unrelated.py"),
        },
    )
    assert reassigned.writer_children == []

    # `bind_execution`: legacy-to-UTC rebind succeeds; unrelated start raises.
    ctx, bound = _hook_worker(repo, monkeypatch, tool="codex")
    bound.pid = 400
    bound.pid_started = saved_parent
    bound.source_identity = "src_1"
    shown = ctx.orca.worker_show(bound.dispatch_id)
    monkeypatch.setenv("CODEX_THREAD_ID", bound.native_session)
    monkeypatch.setattr("os.getppid", lambda: 400)
    monkeypatch.setattr(
        ctx.orca,
        "worker_read",
        lambda _dispatch: SimpleNamespace(exact=True, source_identity="src_1"),
    )
    monkeypatch.setattr(
        worker_observation,
        "_processes",
        lambda: {400: (1, utc_parent, "codex")},
    )
    worker_observation.bind_execution(repo, bound, shown, ctx.orca)

    monkeypatch.setattr(
        worker_observation,
        "_processes",
        lambda: {400: (1, "Tue Dec 15 15:07:11 2026 UTC", "codex")},
    )
    with pytest.raises(state.StateError):
        worker_observation.bind_execution(repo, bound, shown, ctx.orca)
