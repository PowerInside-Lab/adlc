"""`Orca` keeps the dispatch of a failed start and reads every worker page.

A worker list that stops early would prove that no worker of a request exists
when one does, and a lost dispatch id leaves no proof that its worker stopped.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _orca_double import Fake, _step

from adlc import orca_cli
from adlc.orca_cli import OrcaError


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    return Fake(tmp_path, monkeypatch)


def test_a_failed_start_and_its_request_show_both_name_the_dispatch(
    fake: Fake,
) -> None:
    """LT-98, Orca 1.4.220, dispatch ctx_7fcbdc78e5ad: `worker-start` exits 1
    with a flat receipt, and `request-show` nests the same receipt under
    `receipt` beside the request's own `state`."""
    receipt = {
        "runId": "run_1",
        "taskId": "task_1",
        "dispatchId": "ctx_1",
        "state": "failed",
        "stage": "agent_readiness",
        "failedStage": "agent_readiness",
        "lastError": "Agent startup blocked: agent-update-prompt",
        "effects": [{"kind": "terminal", "role": "agent", "id": "term_1"}],
        "mutation": {"requestId": "req_1", "replayed": False},
    }
    orca = fake.play(
        {"expect": ["orchestration", "worker-start"], "result": receipt, "exit": 1},
        _step(
            "orchestration",
            "request-show",
            requestId="req_1",
            state="completed",
            method="orchestration.workerStart",
            receipt=receipt,
        ),
    )
    with pytest.raises(OrcaError) as raised:
        orca.worker_start(
            "spec",
            "t",
            worktree="path:/w",
            agent="codex",
            timeout_ms=1,
            retry_request="req_1",
        )
    for dispatch in (
        orca_cli._dispatch(raised.value.receipt),
        orca_cli._dispatch(orca.request_show("req_1").receipt),
    ):
        assert (dispatch.dispatch_id, dispatch.task_id, dispatch.terminal) == (
            "ctx_1",
            "task_1",
            "term_1",
        )
        assert dispatch.state == "failed" and not dispatch.started


def test_a_paginated_worker_list_is_followed_to_the_end(fake: Fake) -> None:
    orca = fake.play(
        _step(
            "orchestration",
            "worker-list",
            workers=[
                {
                    "dispatchId": "ctx_1",
                    "terminalState": "active",
                    "projection": {"liveness": {"verdict": "live"}},
                }
            ],
            page={"nextCursor": "c2"},
        ),
        _step(
            "orchestration",
            "worker-list",
            workers=[{"dispatchId": "ctx_0", "terminalState": "retained"}],
            page={"nextCursor": ""},
        ),
    )
    found = orca.worker_list_all("run_1")
    assert [d.dispatch_id for d in found] == ["ctx_1", "ctx_0"]
    assert found[0].liveness == "live"
    assert fake.calls()[1] == [
        "orchestration",
        "worker-list",
        "--run",
        "run_1",
        "--cursor",
        "c2",
        "--full",
        "--json",
    ]


def test_a_repeated_worker_list_cursor_refuses_the_incomplete_list(fake: Fake) -> None:
    """A cursor that comes back leaves the later pages unread, so the list is
    no proof that a request has no Dispatch."""
    page = {"workers": [{"dispatchId": "ctx_1"}], "page": {"nextCursor": "c2"}}
    orca = fake.play(
        _step("orchestration", "worker-list", **page),
        _step("orchestration", "worker-list", **page),
    )
    with pytest.raises(OrcaError) as raised:
        orca.worker_list_all("run_1")
    assert raised.value.code == "incomplete_list"
    assert len(fake.calls()) == 2


def test_worktree_list_keeps_empty_branch_rows_and_refuses_missing_identity(
    fake: Fake,
) -> None:
    """Keep-list item 7 (v0.2.25 incident): an unrelated detached or stale
    checkout in `orca worktree list` reports `branch: ""` and must not block
    feature starts, while missing path/branch/isMainWorktree types still fail
    closed with `incomplete_identity`."""
    orca = fake.play(
        _step(
            "worktree",
            "list",
            worktrees=[
                {"path": "/tmp/stale-checkout", "branch": "", "isMainWorktree": True},
                {
                    "path": "/repo/feature-a",
                    "branch": "refs/heads/feature-a",
                    "isMainWorktree": False,
                },
            ],
        )
    )
    assert orca.worktree_list() == (
        orca_cli.ListedWorktree("/tmp/stale-checkout", "", True),
        orca_cli.ListedWorktree("/repo/feature-a", "feature-a", False),
    )

    for bad_row in (
        {"path": "relative/path", "branch": "main", "isMainWorktree": True},
        {"path": "/repo/main", "branch": None, "isMainWorktree": True},
        {"path": "/repo/main", "branch": "main", "isMainWorktree": "yes"},
    ):
        bad_orca = fake.play(_step("worktree", "list", worktrees=[bad_row]))
        with pytest.raises(OrcaError) as raised:
            bad_orca.worktree_list()
        assert raised.value.code == "incomplete_identity"
