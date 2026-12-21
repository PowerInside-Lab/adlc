"""A critic process that may still run is never counted as exited."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from adlc import coordination, critic_process, heavy_run, worker_observation

#: `ps` start texts: the critic, the critic as a caller in another time zone
#: reads it, and another process that received the number.
SAVED_START = "Tue Dec 15 10:00:00 2026"
SAME_IN_ANOTHER_ZONE = "Tue Dec 15 15:00:00 2026"
SAVED_UTC = "Tue Dec 15 15:00:00 2026 UTC"
FIFTEEN_MINUTES_LATER_UTC = "Tue Dec 15 15:15:00 2026 UTC"
ANOTHER_START = "Tue Dec 15 10:07:11 2026"
ANOTHER_UTC = "Tue Dec 15 15:07:11 2026 UTC"


def _critic(tmp_path: Path, **values: object) -> tuple[SimpleNamespace, coordination.Assignment]:
    saved = coordination.DriverState("demo", str(tmp_path), run_id="run_demo")
    defaults: dict[str, object] = {
        "kind": "critic",
        "tool": "grok",
        "log": "critic.log",
        "request_id": "req_demo",
        "pid": 1234,
        "pid_started": SAVED_START,
        "runner_pid": 1233,
        "runner_started": SAVED_START,
    }
    defaults.update(values)
    assignment = coordination.Assignment("plan-review", **defaults)
    ctx = SimpleNamespace(
        root=tmp_path, driver=saved, state_path=tmp_path / "driver.json"
    )
    return ctx, assignment


@pytest.mark.parametrize(
    "processes",
    [
        None,
        {1234: (1, SAVED_START, "critic")},
        {1234: (1, SAME_IN_ANOTHER_ZONE, "critic")},
    ],
    ids=["no-observation", "still-running", "another-time-zone"],
)
def test_critic_process_and_reset_use_the_same_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    processes: dict | None,
) -> None:
    """Item 5. A non-empty reason holds the critic: the coordinator neither
    accepts nor drops it while its liveness is unknown or it still runs.

    The control gives the saved number to another process: the critic has
    exited, and a stop must not signal the process that now has its number."""
    ctx, assignment = _critic(tmp_path)
    monkeypatch.setattr(worker_observation, "_processes", lambda: processes)
    assert coordination._critic_process_reason(ctx, assignment)
    processes = {1234: (1, ANOTHER_START, "unrelated")}
    monkeypatch.setattr(
        coordination, "_terminate_group", lambda pid: pytest.fail("wrong process")
    )
    assert not coordination._critic_process_reason(ctx, assignment)
    assert coordination._stop_attempt(ctx, assignment) == ("", {})


@pytest.mark.parametrize("survivor", ["child-in-another-group", "group"])
def test_reset_waits_for_what_an_exited_critic_left_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, survivor: str
) -> None:
    """Item 5: the reset restores the checkout after this stop, so it must not
    pass while a child of the exited critic, or the group of the critic, can
    still write. The number of the critic is absent or reassigned."""
    began = datetime.now().astimezone().replace(microsecond=0)
    child_start = (began + timedelta(minutes=1)).strftime("%a %b %d %H:%M:%S %Y")
    ctx, assignment = _critic(
        tmp_path,
        started=began.isoformat(),
        writer_children=[{"pid": 1300, "started": child_start}],
    )
    processes = (
        {1234: (1, ANOTHER_START, "unrelated"), 1300: (1, child_start, "python")}
        if survivor == "child-in-another-group"
        else {}
    )
    group = survivor == "group"
    monkeypatch.setattr(worker_observation, "_processes", lambda: processes)
    monkeypatch.setattr(critic_process, "group_runs", lambda pid: group)
    monkeypatch.setattr(
        coordination, "_terminate_group", lambda pid: pytest.fail("wrong process")
    )
    refusal, receipt = coordination._stop_attempt(ctx, assignment)
    assert refusal and receipt == {}
    # Only the survivor ends.
    processes.pop(1300, None)
    group = False
    assert coordination._stop_attempt(ctx, assignment) == ("", {})


def test_all_ps_captures_are_independent_of_caller_timezone_and_locale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Item 5 (AD-685): every ADLC `ps` capture prints the same UTC
    start time regardless of caller `TZ` or locale, and `start_matches` treats
    two distinct UTC starts as different processes while holding legacy or
    unreadable observations as unresolved."""
    pid = os.getpid()
    captured: list[tuple[str, str | None, str, str | None]] = []
    for tz, locale in (
        ("America/Toronto", "C"),
        ("Asia/Tokyo", "fr_FR.UTF-8"),
    ):
        monkeypatch.setenv("TZ", tz)
        monkeypatch.setenv("LC_ALL", locale)
        processes = worker_observation._processes()
        assert processes is not None and pid in processes
        captured.append(
            (
                processes[pid][1],
                coordination._started_at(pid),
                heavy_run._process_start(pid),
                critic_process.started(pid),
            )
        )
    toronto, tokyo = captured
    assert len(set(toronto)) == 1
    assert toronto == tokyo
    assert toronto[0].endswith(" UTC")

    assert worker_observation.start_matches(SAVED_UTC, SAVED_UTC) is True
    assert worker_observation.start_matches(SAVED_UTC, FIFTEEN_MINUTES_LATER_UTC) is False
    assert worker_observation.start_matches(SAVED_START, SAVED_UTC) is None
    assert worker_observation.start_matches(SAVED_START, ANOTHER_UTC) is False
    assert worker_observation.start_matches("", "") is None
    assert worker_observation.start_matches(SAVED_UTC, "") is None


@pytest.mark.parametrize(
    "observed",
    [SAME_IN_ANOTHER_ZONE, "mar. 15 déc. 10:00:00 2026", None],
    ids=["another-time-zone", "unreadable", "observation-error"],
)
def test_critic_without_runner_holds_on_uncertain_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    observed: str | None,
) -> None:
    """Item 5 (AD-685): a critic client without `runner_started` must neither
    report exit nor signal a process whose start time proves neither the critic
    nor another process. Control: an unrelated start proves exit with no signal."""
    ctx, assignment = _critic(tmp_path, runner_pid=0, runner_started="")
    monkeypatch.setattr(coordination, "_started_at", lambda pid: observed)
    monkeypatch.setattr(
        coordination, "_terminate_group", lambda pid: pytest.fail("wrong process")
    )
    assert coordination._critic_process_reason(ctx, assignment)
    refusal, receipt = coordination._stop_attempt(ctx, assignment)
    assert refusal and receipt == {}

    # Control: only the observed start changes to an unrelated process.
    monkeypatch.setattr(coordination, "_started_at", lambda pid: ANOTHER_START)
    assert not coordination._critic_process_reason(ctx, assignment)
    assert coordination._stop_attempt(ctx, assignment) == ("", {})


def test_critic_without_runner_stops_live_utc_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 5 (AD-685): a live critic with a UTC start time is recognized and
    stopped cleanly even after the caller's time zone changes."""
    ctx, assignment = _critic(
        tmp_path, pid_started=SAVED_UTC, runner_pid=0, runner_started=""
    )
    ctx.sleep = lambda _s: None
    alive = True
    signalled: list[int] = []

    def stop_group(pid: int) -> None:
        nonlocal alive
        signalled.append(pid)
        alive = False

    monkeypatch.setenv("TZ", "Asia/Tokyo")
    monkeypatch.setattr(
        coordination, "_started_at", lambda pid: SAVED_UTC if alive else ""
    )
    monkeypatch.setattr(coordination, "_terminate_group", stop_group)
    monkeypatch.setattr(critic_process, "group_runs", lambda pid: alive)
    assert coordination._critic_process_reason(ctx, assignment)
    assert coordination._stop_attempt(ctx, assignment) == ("", {})
    assert signalled == [1234]
