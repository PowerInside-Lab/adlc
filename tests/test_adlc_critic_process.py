"""A critic process that may still run is never counted as exited."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from adlc import coordination, worker_observation


@pytest.mark.parametrize(
    "processes",
    [
        None,
        {1234: (1, "reused", "unrelated")},
        {1234: (1, "began", "critic")},
    ],
    ids=["no-observation", "reused-pid", "still-running"],
)
def test_runner_loss_and_pid_reuse_do_not_invent_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    processes: dict | None,
) -> None:
    """A non-empty reason holds the critic: the coordinator neither accepts
    nor drops it while its liveness is unknown or it still runs."""
    saved = coordination.DriverState("demo", str(tmp_path), run_id="run_demo")
    assignment = coordination.Assignment(
        "plan-review",
        kind="critic",
        tool="grok",
        log="critic.log",
        request_id="req_demo",
        pid=1234,
        pid_started="began",
        runner_pid=1233,
        runner_started="runner-began",
    )
    ctx = SimpleNamespace(
        root=tmp_path, driver=saved, state_path=tmp_path / "driver.json"
    )
    monkeypatch.setattr(worker_observation, "_processes", lambda: processes)
    assert coordination._critic_process_reason(ctx, assignment)
