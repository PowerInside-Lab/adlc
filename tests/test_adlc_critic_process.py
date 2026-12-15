"""A critic process that may still run is never counted as exited."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from adlc import coordination, critic_process, worker_observation

#: `ps` start texts: the critic, the critic as a caller in another time zone
#: reads it, and another process that received the number.
SAVED_START = "Tue Dec 15 10:00:00 2026"
SAME_IN_ANOTHER_ZONE = "Tue Dec 15 15:00:00 2026"
ANOTHER_START = "Tue Dec 15 10:07:11 2026"


def _critic(tmp_path: Path, **values: object) -> tuple[SimpleNamespace, coordination.Assignment]:
    saved = coordination.DriverState("demo", str(tmp_path), run_id="run_demo")
    assignment = coordination.Assignment(
        "plan-review",
        kind="critic",
        tool="grok",
        log="critic.log",
        request_id="req_demo",
        pid=1234,
        pid_started=SAVED_START,
        runner_pid=1233,
        runner_started=SAVED_START,
        **values,
    )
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
