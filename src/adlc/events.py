"""`./adlc hook record-event`: one content-free line for each harness hook event.

The LT-572 experiment compares the stalls of ADLC features with what each
stage worker's harness reports about itself. Each registered hook event of a
Claude Code or Codex session appends one JSON line to
`<git common directory>/adlc-hook-events/<session id>.jsonl`.

The common directory is outside every worktree, so the file of a worker stays
after Orca deletes that worker's workspace, and every worktree of the
repository writes into the same directory. `git_common_dir` reads it from the
file system, so a recorded line starts no `git` process.

The line holds only the named fields of `event_line`. The payload carries
prompt text, tool input and output, notification text, and the last assistant
message, and the environment carries Orca tokens, so nothing is copied from
either beyond those fields.

The coordinator reads these lines to learn the state of a worker's turn
(`observe`). The recorder can lose a line, and a harness sends no completion
event for a failed tool call, so a missing line proves nothing.

The recorder catches no error. Each registration ends with
`>/dev/null 2>&1 || true`, which also covers the failures before Python runs or
during an import, so a failed recording never prints, blocks a prompt or a
tool call, or reaches the model's context.

Where a hook sends attention after an event, that hook writes the event's line
itself with `record` before it sends, and no separate recorder is registered
for that event (`operator_record`): `UserPromptSubmit` and `Stop` of a Claude
Code session, of a Codex worker, and of a Codex coordinator.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, NamedTuple

from adlc import SESSION_ID, clock, git_common_dir, resolve_repo_root

#: The first sentence of every ADLC stage-worker assignment.
#: `WorkerCoordinator.preamble` opens with this text, so the prompt and the
#: test of `UserPromptSubmit` cannot drift apart.
TASK_MARK = "You are a driven ADLC worker."

#: The directory, inside the Git common directory, that holds the event files.
EVENT_DIRECTORY = "adlc-hook-events"

#: The events whose payload names a tool.
TOOL_EVENTS = frozenset({"PreToolUse", "PostToolUse"})


def event_line(
    payload: Mapping[str, Any],
    harness: str,
    environment: Mapping[str, str],
    root: Path,
    now: datetime,
) -> dict[str, Any]:
    """The recorded line for one hook payload: named metadata fields only.

    `now` is a UTC instant."""
    event = payload["hook_event_name"]
    return {
        "event": event,
        "at": now.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "session": payload["session_id"],
        # Codex names the turn; Claude Code names the prompt that started it.
        "turn": payload.get("turn_id") or payload.get("prompt_id"),
        "tool": payload.get("tool_name") if event in TOOL_EVENTS else None,
        "task_mark": (
            TASK_MARK in payload["prompt"] if event == "UserPromptSubmit" else None
        ),
        "harness": harness,
        "worktree": str(root),
        "terminal": environment.get("ORCA_TERMINAL_HANDLE"),
    }


def _event_directory(root: Path) -> Path:
    return git_common_dir(root, os.environ) / EVENT_DIRECTORY


def main(argv: list[str], root: Path | None = None) -> int:
    """Append the line for the payload on standard input to its session's file."""
    parser = argparse.ArgumentParser(prog="adlc hook record-event")
    parser.add_argument("--tool", required=True, choices=("claude-code", "codex"))
    args = parser.parse_args(argv)
    record(json.loads(sys.stdin.read()), args.tool, root or resolve_repo_root())
    return 0


def record(
    payload: Mapping[str, Any],
    harness: str,
    root: Path,
    environment: Mapping[str, str] | None = None,
) -> None:
    """Append the line for one hook payload to its session's file.

    A hook that sends attention after an event calls this first, because
    Claude Code runs the matching hooks of one event in parallel: a separate
    recorder could write the line after the send."""
    if not isinstance(payload.get("session_id"), str) or not SESSION_ID.fullmatch(
        payload["session_id"]
    ):
        raise ValueError("invalid session identity")
    line = event_line(
        payload,
        harness,
        os.environ if environment is None else environment,
        root,
        clock.utc_now(),
    )
    directory = _event_directory(root)
    directory.mkdir(exist_ok=True)
    # One write on an append descriptor keeps the lines of two hook processes
    # of the same session whole when they fire at the same time.
    descriptor = os.open(
        directory / f"{line['session']}.jsonl",
        os.O_WRONLY | os.O_APPEND | os.O_CREAT,
        0o666,
    )
    try:
        os.write(descriptor, (json.dumps(line) + "\n").encode())
    finally:
        os.close(descriptor)


class Turn(NamedTuple):
    """The latest turn of one session, as its hook events show it.

    `status` is `active`, `protected` (the turn waits for the operator),
    `ended`, or `uncertain` (the events cannot tell). `ordinal` counts the
    turns since the dispatch, `began` is the instant of the first of them,
    `received` tells that one of them carried the stage task mark, and
    `first_tool` is the instant of the first tool call since the dispatch."""

    session: str
    turn: str
    submitted: str
    marked: bool
    status: str
    reason: str = ""
    ordinal: int = 1
    received: bool = False
    began: str = ""
    first_tool: str = ""


def instant(value: Any) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("unqualified instant")
    return parsed


def reduce(rows: list[dict[str, Any]]) -> Turn | None:
    """The latest turn of the rows of one session, oldest row first.

    Only a submission starts a turn; a harness gives some events a turn
    identity of their own. A Stop ends the turn and each tool call of it. A
    harness returns every tool result before it ends a turn, and it sends no
    completion event for a failed call: 88 of 4,329 recorded Claude Code calls
    had none, and each had its result. Thus an open call after Stop is not
    work in progress."""
    identity: tuple[str, str, str, bool] | None = None
    status = reason = pending = began = first_tool = ""
    ordinal, received = 0, False
    for row in rows:
        event = row.get("event")
        if event == "UserPromptSubmit":
            marked = row.get("task_mark") is True
            identity = (row["session"], row.get("turn") or row["at"], row["at"], marked)
            status, reason, pending = "active", "", ""
            ordinal, received = ordinal + 1, received or marked
            began = began or row["at"]
        elif event == "PreToolUse":
            status, reason, pending = "active", "", str(row.get("tool") or "")
            first_tool = first_tool or row["at"]
        elif event == "PostToolUse":
            pending = ""
            if status != "ended":
                # A late line of an ended turn does not open it again.
                status, reason = "active", ""
        elif event == "Notification" and pending:
            # Nothing followed the call, so it can wait for a permission.
            status, reason = "protected", "possible permission prompt"
        elif event == "Notification" and status == "active":
            # The agent waits for input, and no Stop came: it was interrupted.
            status, reason = "uncertain", "idle notice in an open turn"
        elif event == "Stop":
            status, reason, pending = "ended", "", ""
        elif event == "Interrupt":
            status, reason = "uncertain", "interrupted turn"
        elif event == "SessionEnd":
            status, reason = "uncertain", "session ended"
    if identity is None:
        return None
    return Turn(*identity, status, reason, ordinal, received, began, first_tool)


def observe(
    root: Path, harness: str, terminal: str, since: str, *, session: str = ""
) -> tuple[Turn | None, str]:
    """The latest turn of the worker's session in `terminal` since the instant
    `since`, or why the events cannot tell.

    A child process of the agent can record a session of its own in the same
    terminal. The worker's session is the one that took the marked task, else
    the one that began first."""
    if harness not in ("codex", "claude-code") or not terminal or not since:
        return None, "the assignment has no event source"
    import subprocess

    try:
        start = instant(since)
        turns = []
        paths = ([_event_directory(root) / f"{session}.jsonl"] if session and SESSION_ID.fullmatch(session)
                 else _event_directory(root).glob("*.jsonl") if not session else [])
        for path in paths:
            if path.stat().st_mtime < start.timestamp():
                continue
            rows = []
            for line in path.read_text().splitlines():
                try:
                    row = json.loads(line)
                    at = instant(row["at"])
                    here = Path(row["worktree"]).resolve() == root.resolve()
                except (ValueError, TypeError, KeyError, AttributeError):
                    # A partial or foreign line is a lost line.
                    continue
                if (
                    at >= start
                    and here
                    and row.get("terminal") == terminal
                    and row.get("harness") == harness
                    and isinstance(row.get("session"), str)
                    and (not session or row.get("session") == session)
                ):
                    rows.append((at, row))
            # Two hook processes can append out of order.
            rows.sort(key=lambda item: item[0])
            turn = reduce([row for _, row in rows])
            if turn:
                turns.append(turn)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, "the event source is unavailable"
    if not turns:
        return None, "no submission since the dispatch"
    worker = min(turns, key=lambda turn: (not turn.received, turn.began))
    # A turn that opened in another session after the worker's turn closed,
    # for example after `/clear`, shows that the terminal is in use.
    later = [
        turn
        for turn in turns
        if turn.status in ("active", "protected")
        and worker.status not in ("active", "protected")
        and turn.submitted > worker.submitted
    ]
    return max(later, key=lambda turn: turn.submitted, default=worker), ""


@dataclass
class Operation:
    """One CLI invocation. Only codes and local hashes go into the shared log."""

    name: str
    slug: str
    request: str = ""
    stage: str = ""
    revision: str = ""
    outcome: str = ""
    reasons: list[str] = field(default_factory=list)
    warnings: list[dict[str, str]] = field(default_factory=list)

    def append(self, root: Path, status: int) -> None:
        if not self.slug or not (root / ".git").exists():
            return
        try:
            env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_COMMON_DIR")}
            path = git_common_dir(root, env) / "adlc/diagnostics/operations.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            outcome = self.outcome or (
                "refused" if status else "completed_with_warnings" if self.warnings else "completed"
            )

            def digest(*values: str) -> str:
                return hashlib.sha256("\0".join(values).encode()).hexdigest()[:16]

            row = {
                "timestamp": clock.utc_now().isoformat(),
                "version": version("adlc"),
                "feature": digest(self.slug),
                "request": digest(self.request) if self.request else "",
                "attempt": digest(self.slug, self.name, self.stage, self.revision),
                "stage": self.stage,
                "operation": self.name,
                "outcome": outcome,
                "reasons": list(dict.fromkeys(self.reasons)),
            }
            line = (json.dumps(row) + "\n").encode()
            if path.exists() and path.stat().st_size + len(line) > 2 * 1024 * 1024:
                path.replace(path.with_suffix(".jsonl.1"))
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
        except (OSError, subprocess.CalledProcessError, PackageNotFoundError, UnicodeError):
            # Local diagnostics supply no evidence or authority for a command.
            return


operation: ContextVar[Operation | None] = ContextVar("operation", default=None)


def record_reason(requirement: str, *, outcome: str = "") -> None:
    if current := operation.get():
        if requirement:
            current.reasons.append(requirement)
        if outcome:
            current.outcome = outcome


def warn(requirement: str, message: str, next_action: str) -> None:
    record_reason(requirement)
    warning = dict(requirement=requirement, message=message, next_action=next_action)
    if current := operation.get():
        if warning in current.warnings:
            return
        current.warnings.append(warning)
        if current.name.split()[0] in ("critic", "delegate", "lead", "child"):
            return
    print(f"adlc: warning [{requirement}]: {message} {next_action}", file=sys.stderr)


def json_result(result: dict[str, Any]) -> str:
    current = operation.get()
    return json.dumps({**result, "warnings": current.warnings if current else []}, indent=2)
