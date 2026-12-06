"""The worker's turn that the hook events show, which the coordinator reads
before it drops or resets a worker: an open call, a possible permission
prompt, or a later session in the same terminal keeps the turn open.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from adlc import events

SESSION = "0b6f3c1e-2d4a-4f8e-9c7b-5a1d2e3f4a5b"


def _observed_row(root: Path, event: str, second: int, **values: Any) -> dict[str, Any]:
    return {
        "event": event,
        "at": f"2026-11-13T15:00:{second:02d}Z",
        "session": SESSION,
        "turn": "turn-1",
        "tool": None,
        "task_mark": None,
        "harness": "codex",
        "worktree": str(root),
        "terminal": "term_worker",
        **values,
    }


def _event_file(root: Path, rows: list[dict[str, Any]], session: str = SESSION) -> Path:
    common = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    directory = Path(common) / events.EVENT_DIRECTORY
    directory.mkdir(exist_ok=True)
    path = directory / f"{session}.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


DISPATCH = "2026-11-13T15:00:00Z"
CHILD_SESSION = "11111111-1111-1111-1111-111111111111"


@pytest.mark.parametrize(
    "sequence,status",
    [
        ([("PreToolUse", "Bash")], "active"),
        ([("PreToolUse", "Bash"), ("Notification", None)], "protected"),
        (
            [("PreToolUse", "Bash"), ("Notification", None), ("PostToolUse", "Bash")],
            "active",
        ),
        # An open question tool is work in the turn; the record of shown
        # questions, not the events, states the operator's wait.
        ([("PreToolUse", "AskUserQuestion")], "active"),
        (
            [("PreToolUse", "AskUserQuestion"), ("PostToolUse", "AskUserQuestion")],
            "active",
        ),
        ([("Stop", None), ("PreToolUse", "Bash")], "active"),
    ],
)
def test_turn_status_follows_the_events_of_the_latest_turn(
    repo: Path, sequence: list[tuple[str, str | None]], status: str
) -> None:
    rows = [_observed_row(repo, "UserPromptSubmit", 1, task_mark=True)]
    rows.extend(
        _observed_row(repo, event, second, tool=tool)
        for second, (event, tool) in enumerate(sequence, 2)
    )
    turn = events.reduce(rows)
    assert turn is not None and turn.status == status


def test_only_a_submission_starts_a_turn(repo: Path) -> None:
    """The operator's own prompt after the task's turn ended opens a new turn."""
    rows = [
        _observed_row(repo, "PreToolUse", 0, tool="Bash"),
        _observed_row(repo, "UserPromptSubmit", 1, task_mark=True),
        _observed_row(repo, "Stop", 2),
        _observed_row(repo, "UserPromptSubmit", 3, task_mark=False, turn="turn-2"),
    ]
    turn = events.reduce(rows)
    assert turn is not None and turn.status == "active"


def test_observe_reads_the_session_that_took_the_task(repo: Path) -> None:
    """A turn that opens in another session after the worker's turn closed,
    for example a child process of the agent, holds the terminal."""
    _event_file(
        repo,
        [
            _observed_row(repo, "UserPromptSubmit", 1, task_mark=True),
            _observed_row(repo, "Stop", 2, tool="Bash"),
        ],
    )
    _event_file(
        repo,
        [
            _observed_row(
                repo, "UserPromptSubmit", 3, task_mark=False, session=CHILD_SESSION
            ),
            _observed_row(repo, "PreToolUse", 4, tool="Bash", session=CHILD_SESSION),
        ],
        session=CHILD_SESSION,
    )
    turn, _reason = events.observe(repo, "codex", "term_worker", DISPATCH)
    assert turn is not None
    assert (turn.session, turn.status) == (CHILD_SESSION, "active")


def test_observe_reads_only_the_assigned_terminal_since_the_dispatch(
    repo: Path,
) -> None:
    """Every worktree writes to one shared event directory, and an author
    terminal serves stage after stage. A Stop before the dispatch, or a Stop
    of another terminal, worktree, or harness, must not end the dispatched
    worker's turn: an ended turn lets the coordinator reset a running worker."""
    earlier = [
        _observed_row(
            repo, "UserPromptSubmit", 0, task_mark=True, at="2026-11-13T14:59:00Z"
        ),
        _observed_row(repo, "Stop", 0, at="2026-11-13T14:59:30Z"),
    ]
    _event_file(repo, earlier)
    turn, _reason = events.observe(repo, "codex", "term_worker", DISPATCH)
    assert turn is None

    foreign = [
        _observed_row(repo, "Stop", 3, **{field: value})
        for field, value in (
            ("terminal", "term_other"),
            ("harness", "claude-code"),
            ("worktree", "/unrelated"),
        )
    ]
    _event_file(
        repo,
        [
            *earlier,
            _observed_row(repo, "UserPromptSubmit", 1, task_mark=True),
            _observed_row(repo, "PreToolUse", 2, tool="Bash"),
            *foreign,
        ],
    )
    turn, _reason = events.observe(repo, "codex", "term_worker", DISPATCH)
    assert turn is not None and turn.status == "active"


def test_rows_appended_out_of_order_are_read_in_time_order(repo: Path) -> None:
    """Two hook processes can append out of order: a call that began after
    the Stop keeps the turn open even when its line was written first."""
    _event_file(
        repo,
        [
            _observed_row(repo, "UserPromptSubmit", 1, task_mark=True),
            _observed_row(repo, "PreToolUse", 3, tool="Bash"),
            _observed_row(repo, "Stop", 2),
        ],
    )
    turn, _reason = events.observe(repo, "codex", "term_worker", DISPATCH)
    assert turn is not None and turn.status == "active"
