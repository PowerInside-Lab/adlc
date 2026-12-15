"""Exact process, writer, and caller evidence used by ADLC coordination.

Native Orca attention owns idle wakes; this module never consumes mail.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from adlc import (
    coordination,
    events,
    orca_cli,
    runtime_identity,
    state,
)


def _processes() -> dict[int, tuple[int, str, str]] | None:
    try:
        result = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,lstart=,command="],
            capture_output=True,
            text=True,
            check=False,
            # On a loaded machine `ps` took up to 2.5 seconds, and a shorter
            # limit refused each stop and drop that needs the process table.
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode or not result.stdout.strip():
        return None
    found = {}
    for line in result.stdout.splitlines():
        parts = line.split(None, 7)
        if len(parts) == 8 and parts[0].isdigit() and parts[1].isdigit():
            found[int(parts[0])] = (int(parts[1]), " ".join(parts[2:7]), parts[7])
        elif line.strip():
            return None
    return found


@dataclass(frozen=True)
class ExecutionEvidence:
    """A writer verdict with identifiers and fixed diagnostics only."""

    status: str
    source: str
    reason: str


def _native_path(root: Path, assignment: coordination.Assignment) -> Path | None:
    if assignment.tool == "codex":
        return runtime_identity.codex_rollout(
            root, {**os.environ, "CODEX_THREAD_ID": assignment.native_session}
        )
    if assignment.tool == "claude-code":
        return runtime_identity.claude_transcript(
            root, {"CLAUDE_CODE_SESSION_ID": assignment.native_session}
        )
    return None


def _native_rows(path: Path) -> list[dict[str, Any]]:
    before = path.stat()
    data = path.read_bytes()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (
        after.st_size,
        after.st_mtime_ns,
    ) or not data.endswith(b"\n"):
        raise ValueError("incomplete native source")
    rows = [json.loads(line) for line in data.decode("utf-8").splitlines()]
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError("invalid native source")
    return rows


def remember_children(
    assignment: coordination.Assignment, processes: dict[int, tuple[int, str, str]]
) -> None:
    """Keep PID/start pairs so a reparented child cannot disappear from proof."""
    parent = processes.get(assignment.pid)
    if not parent or parent[1] != assignment.pid_started:
        return
    descendants = {assignment.pid}
    changed = True
    while changed:
        changed = False
        for pid, (ppid, _started, _command) in processes.items():
            if ppid in descendants and pid not in descendants:
                descendants.add(pid)
                changed = True
    known = {(c["pid"], c["started"]) for c in assignment.writer_children}
    for pid in descendants - {assignment.pid}:
        started = processes[pid][1]
        if (pid, started) not in known:
            assignment.writer_children.append({"pid": pid, "started": started})


def bind_execution(
    root: Path, assignment: coordination.Assignment, shown: orca_cli.Dispatch, orca: Any
) -> None:
    """Bind the verified local caller once; a nested or second agent cannot rebind."""
    if assignment.tool not in ("codex", "claude-code"):
        return
    session = os.environ.get(
        "CODEX_THREAD_ID" if assignment.tool == "codex" else "CLAUDE_CODE_SESSION_ID",
        "",
    )
    # Manual test callers and harnesses without native identity have no local
    # process authority. Exact Orca exit remains available for those assignments.
    if not session:
        return
    processes = _processes()
    if processes is None:
        raise state.StateError(
            "native process inventory is unavailable",
            "coordinator: inspect the exact Dispatch",
        )
    pid = os.getppid()
    found = []
    visited = set()
    executable = "codex" if assignment.tool == "codex" else "claude"
    while pid in processes and pid not in visited:
        visited.add(pid)
        parent, started, command = processes[pid]
        try:
            argv = shlex.split(command)
        except ValueError:
            argv = []
        if argv and Path(argv[0]).name == executable:
            found.append((pid, started))
        pid = parent
    if len(found) != 1:
        raise state.StateError(
            "the native caller has no unique assigned ancestor",
            "coordinator: inspect the exact Dispatch",
        )
    pid, started = found[0]
    if assignment.native_session:
        if (assignment.native_session, assignment.pid, assignment.pid_started) != (
            session,
            pid,
            started,
        ):
            raise state.StateError(
                "the assigned execution binding conflicts",
                "coordinator: inspect the exact Dispatch",
            )
        try:
            read = orca.worker_read(assignment.dispatch_id)
            if not read.exact or read.source_identity != assignment.source_identity:
                raise ValueError("source conflict")
        except (ValueError, TypeError, AttributeError, orca_cli.OrcaError):
            raise state.StateError(
                "the assigned native source binding conflicts",
                "coordinator: inspect the exact Dispatch and native source",
            ) from None
        remember_children(assignment, processes)
        return
    candidate = coordination.Assignment(
        **{**asdict(assignment), "native_session": session}
    )
    path = _native_path(root, candidate)
    try:
        if path is None:
            raise ValueError("no exact source")
        rows = _native_rows(path)
        if assignment.tool == "codex":
            metadata = rows[0].get("payload") or {}
            if (
                rows[0].get("type") != "session_meta"
                or (metadata.get("id") or metadata.get("session_id")) != session
                or metadata.get("cwd") != str(root)
            ):
                raise ValueError("native metadata conflict")
        elif not any(
            row.get("sessionId") == session and row.get("cwd") == str(root)
            for row in rows
        ):
            raise ValueError("native metadata conflict")
        read = orca.worker_read(assignment.dispatch_id)
        # Corroborate the caller's native file against the exact Dispatch's
        # structured call IDs. An executable name alone proves no assignment.
        local_ids = set()
        for row in rows:
            payload = row.get("payload") or {}
            if row.get("type") == "response_item" and payload.get("call_id"):
                local_ids.add(payload["call_id"])
            if row.get("type") == "assistant" and row.get("sessionId") == session:
                for block in (row.get("message") or {}).get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        local_ids.add(block.get("id"))
        remote_ids = {
            block.get("callId")
            for message in read.messages
            for block in message.get("blocks") or []
            if isinstance(block, dict)
            and block.get("type") in ("tool-call", "tool-result")
        }
        if (
            not read.exact
            or read.dispatch_id != shown.dispatch_id
            or not read.source_identity
            or not local_ids.intersection(remote_ids)
        ):
            raise ValueError("source identity is not corroborated")
    except (OSError, ValueError, TypeError, AttributeError, orca_cli.OrcaError):
        raise state.StateError(
            "the assigned native source cannot be bound",
            "coordinator: inspect the exact Dispatch and native source",
        ) from None
    assignment.native_session = session
    assignment.source_identity = read.source_identity
    assignment.pid, assignment.pid_started = pid, started
    remember_children(assignment, processes)


def _ps_clock(started: str) -> datetime | None:
    """A `ps -o lstart` value as its printed clock time, or None when it is not one."""
    try:
        return datetime.strptime(started, "%a %b %d %H:%M:%S %Y")
    except (TypeError, ValueError):
        return None


def _ps_instant(started: str) -> datetime | None:
    """A `ps -o lstart` value in local time, or None when it is not one."""
    clock = _ps_clock(started)
    return clock.astimezone() if clock else None


#: The widest difference between two time zones, UTC-12 and UTC+14, in seconds.
ZONE_SPAN_SECONDS = 26 * 3600
#: Each time zone differs from UTC by a whole number of quarter hours.
ZONE_STEP_SECONDS = 900


def zone_shift(saved: str, observed: str) -> bool:
    """Whether two start texts can be one instant that `ps` printed in two time zones."""
    first, second = _ps_clock(saved), _ps_clock(observed)
    if first is None or second is None:
        return False
    apart = abs((first - second).total_seconds())
    return apart <= ZONE_SPAN_SECONDS and apart % ZONE_STEP_SECONDS == 0


def start_matches(saved: str, observed: str) -> bool | None:
    """Whether the process that now has a number is the one with the saved start.

    True is the same process, and False is another process: the system
    reassigned the number. None proves neither. `ps` prints a start in the time
    zone and the language of its caller, so the same process shows another text
    after the time zone changed, and a text that is not readable here can be one."""
    if saved == observed:
        return True
    if _ps_clock(saved) is None or _ps_clock(observed) is None:
        return None
    return None if zone_shift(saved, observed) else False


#: Executables that a harness keeps for the whole session to run its tools.
#: The service itself writes nothing; the shells it starts stay tool children.
#: Codex starts `codex-code-mode-host` at its first tool call, so the start-time
#: rule of `_live_child` cannot tell it from a tool's process.
HARNESS_SERVICES = frozenset({"codex-code-mode-host"})

#: The reasons that callers compare: a live known child, an open hook turn,
#: a process table that `ps` did not give, and Orca's own wait observation.
CHILD_REASON = "known child execution can write the checkout"
OPEN_TURN_REASON = "hook turn remains open"
PROCESS_TABLE_REASON = "the process table cannot be read"


def _harness_service(command: str) -> bool:
    """Whether a process command line names a harness's session service."""
    try:
        executable = shlex.split(command)[0] if command else ""
    except ValueError:
        executable = command.split(" ", 1)[0]
    return Path(executable).name in HARNESS_SERVICES


def _session_forms(session: dict[str, Any]) -> tuple[list[re.Pattern[str]], ...]:
    """The launch and resume forms of a registered coordinator session in a
    command line: Claude Code and Grok pass the id as `--session-id`, Codex
    passes the launch id inside its developer instructions, and a resumed
    session carries its id after `--resume` or `resume`."""
    ids = [str(i) for i in (session.get("id"), session.get("launch_id")) if i]
    end = r"(?![\w-])"
    launch = [re.compile(rf"(?<!\S)--session-id\s+{re.escape(i)}{end}") for i in ids]
    if session.get("launch_id"):
        launch.append(
            re.compile(
                f"Launch registration: {re.escape(str(session['launch_id']))}{end}"
            )
        )
    resume = [
        re.compile(rf"(?<![\w-])(?:--resume|resume)\s+{re.escape(i)}{end}") for i in ids
    ]
    return launch, resume


def _matches(command: str, forms: list[re.Pattern[str]]) -> bool:
    return any(form.search(command) for form in forms)


def registered_ancestor(
    processes: dict[int, tuple[int, str, str]], sessions: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The registered coordinator session whose command line is the nearest
    ancestor of this process, or `None`."""
    pid = os.getppid()
    seen: set[int] = set()
    while pid in processes and pid not in seen:
        seen.add(pid)
        parent, _started, command = processes[pid]
        for session in sessions:
            if any(_matches(command, forms) for forms in _session_forms(session)):
                return session
        pid = parent
    return None


def coordinator_hooks(
    processes: dict[int, tuple[int, str, str]] | None,
    session: dict[str, Any],
    table: Any,
    *,
    ancestry: bool,
) -> str:
    """Whether the coordinator process of a registered session loaded its hooks:
    `loaded`, `missing`, or `unproved`.

    The process is the caller's nearest ancestor that carries the session's
    token with `ancestry`, else the one process of the whole table that
    carries it. The hooks are loaded when the command line holds every
    coordinator hook word of the harness, and missing when it holds a resume
    token and none of them. Anything else, including an unreadable table, a
    session with no process, or several, proves nothing.
    """
    if processes is None:
        return "unproved"
    launch, resume = _session_forms(session)
    forms = [*launch, *resume]
    if ancestry:
        nearest = _nearest_command(processes, forms)
        commands = [nearest] if nearest else []
    else:
        commands = [c for _p, _s, c in processes.values() if _matches(c, forms)]
    harness = table.harness(str(session.get("tool") or ""))
    if len(commands) != 1 or harness is None:
        return "unproved"
    command = commands[0]
    words = [
        w
        for w in harness.coordinator_launch
        if w not in harness.resume and "{" not in w and w != "--session-id"
    ]
    # Tolerate pre-transition Grok coordinator agent path across pin transitions
    # so a running Pin A coordinator stays `loaded` rather than `unobserved`.
    aliases = {
        ".adlc/local/share/adlc/coordinator/grok.md": (
            ".adlc/local/share/adlc/coordinator/grok.md",
            ".grok/agents/adlc-coordinator.md",
        ),
    }
    patterns = [
        re.compile(
            "|".join(
                rf"(?<!\S){re.escape(variant)}(?!\S)"
                for variant in aliases.get(w, (w,))
            )
        )
        for w in words
    ]
    if session.get("tool") == "codex":
        patterns.append(re.compile(r"(?<!\S)hooks="))
    present = [bool(pattern.search(command)) for pattern in patterns]
    if present and all(present):
        return "loaded"
    if _matches(command, resume) and not any(present):
        return "missing"
    return "unproved"


def _nearest_command(
    processes: dict[int, tuple[int, str, str]], forms: list[re.Pattern[str]]
) -> str:
    pid = os.getppid()
    seen: set[int] = set()
    while pid in processes and pid not in seen:
        seen.add(pid)
        parent, _started, command = processes[pid]
        if _matches(command, forms):
            return command
        pid = parent
    return ""


def _live_child(
    assignment: coordination.Assignment,
    processes: dict[int, tuple[int, str, str]],
    since: str,
    *,
    switching_pid: int = 0,
) -> str:
    """The PID of a known child that still runs and can write, else "".

    A child that started before the instant `since`, the first tool call of
    the assignment, is a session service such as an MCP server: it lives as
    long as the session, and no assigned tool started it. With no tool call,
    no child is assigned work."""
    remember_children(assignment, processes)
    work_began = events.instant(since) if since else None
    for child in assignment.writer_children:
        candidate = child["pid"]
        seen: set[int] = set()
        while switching_pid and candidate in processes and candidate not in seen:
            if candidate == switching_pid:
                break
            seen.add(candidate)
            candidate = processes[candidate][0]
        if switching_pid and candidate == switching_pid:
            continue
        current = processes.get(child["pid"])
        started = _ps_instant(child["started"])
        if (
            current
            and current[1] == child["started"]
            and not _harness_service(current[2])
            and work_began
            and started
            # `ps` gives whole seconds.
            and started.timestamp() + 1 >= work_began.timestamp()
        ):
            return str(child["pid"])
    return ""


def bound_process_runs(assignment: coordination.Assignment) -> str:
    """Which bound process of the assignment still runs, as a refusal, or "".

    The agent and its known children count by their exact PID and start, so
    a terminal that is gone cannot hide a writer."""
    processes = _processes()
    if processes is None:
        return "the process table cannot be read; no proof that the worker stopped"
    bound = [
        {"pid": assignment.pid, "started": assignment.pid_started},
        *assignment.writer_children,
    ]
    evidence, pid = writer_evidence(processes, bound)
    if evidence == "running":
        return f"process {pid} of the worker still runs; end it first"
    if evidence == "unresolved":
        return (
            f"process {pid} can be a process of the worker in another time zone; "
            "no proof that the worker stopped"
        )
    return ""


def writer_evidence(
    processes: dict[int, tuple[int, str, str]], writers: list[dict[str, Any]]
) -> tuple[str, int]:
    """Whether saved writers still run, with the number that decides.

    "running" names the first writer whose number shows its saved start time.
    "unresolved" names one whose number shows a start time that proves neither
    the same process nor another one (`start_matches`). "exited" has number 0:
    each number is absent or reassigned, and a reassigned number is no writer.
    A harness session service writes nothing."""
    unresolved = 0
    for writer in writers:
        current = processes.get(writer["pid"])
        if not current or _harness_service(current[2]):
            continue
        same = start_matches(writer["started"], current[1])
        if same:
            return "running", writer["pid"]
        if same is None:
            unresolved = unresolved or writer["pid"]
    return ("unresolved", unresolved) if unresolved else ("exited", 0)


def _exit_evidence(
    ctx: Any, assignment: coordination.Assignment, *, check_children: bool = True
) -> ExecutionEvidence:
    """What is known of a worker without usable hook events: its exact exit.

    Orca proves the exit of a terminal worker, and the process table that of
    a headless critic client. A known child that outlives the agent is still
    a writer when `check_children` is true, and a worker that Orca shows parked
    on a prompt for the operator is `protected`. Nothing else is inferred: an
    accepted completion lets the next writer start (`coordination._writer_permission`),
    and a worker without a report is the coordinator's own decision."""
    source = assignment.dispatch_id or str(assignment.pid)
    try:
        processes: dict[int, tuple[int, str, str]] | None = None
        headless_critic = assignment.kind == "critic" and not assignment.terminal
        if headless_critic or assignment.kind == "manual" or check_children:
            processes = _processes()
            if processes is None:
                return ExecutionEvidence("unavailable", source, PROCESS_TABLE_REASON)
        if headless_critic or assignment.kind == "manual":
            assert processes is not None
            current = processes.get(assignment.pid)
            gone = bool(
                assignment.pid
                and assignment.pid_started
                and (not current or current[1] != assignment.pid_started)
            )
        else:
            shown = ctx.orca.worker_show(assignment.dispatch_id)
            own = coordination._dispatch_matches(assignment, shown)
            gone = own and coordination._agent_exit_proved(shown)
        if gone:
            if check_children:
                assert processes is not None
                child = _live_child(assignment, processes, assignment.started)
                if child:
                    return ExecutionEvidence("active", child, CHILD_REASON)
            return ExecutionEvidence("completed", source, "exact agent exit")
    except (OSError, ValueError, TypeError, AttributeError, orca_cli.OrcaError):
        pass
    return ExecutionEvidence(
        "unavailable", source, "no usable hook events and no exact agent exit"
    )


def activation_assessment(ctx: Any, assignment: coordination.Assignment) -> ExecutionEvidence:
    """An ended turn permits activation during an open or unaccepted run, including a still-unanswered question."""
    manual = assignment.kind == "manual"
    if manual and not assignment.native_session:
        return ExecutionEvidence("unavailable", "", "manual native identity is unavailable")
    if manual:
        turn, gap = events.observe(ctx.root, assignment.tool, assignment.terminal,
                                   assignment.started, session=assignment.native_session)
    else:
        turn, gap = hook_turn(ctx, assignment)
    if turn is not None and not gap and turn.status == "ended":
        processes = _processes()
        if processes is None or not assignment.pid or not assignment.pid_started:
            return _exit_evidence(ctx, assignment)
        child = _live_child(assignment, processes, turn.first_tool, switching_pid=os.getpid())
        if child:
            return ExecutionEvidence("active", child, CHILD_REASON)
        return ExecutionEvidence("completed", turn.session, "exact hook turn ended")
    return _exit_evidence(ctx, assignment)


def accepted_writer_hold(ctx: Any, assignment: coordination.Assignment) -> str:
    """Why an accepted assignment still holds the checkout or runtime, or "".

    Accepted completion already proves that the stage work finished, and an
    Orca terminal worker can remain open at an idle prompt without ADLC turn
    hooks or a bound PID. Only an open hook turn that has not exited or a
    surviving writer child process still holds the boundary."""
    turn, gap = hook_turn(ctx, assignment)
    if turn is not None and turn.status in ("active", "protected", "uncertain"):
        gone = _exit_evidence(ctx, assignment, check_children=True)
        if gone.status == "completed":
            return ""
        if gone.status == "active":
            return gone.reason
        return (
            operator_hold(ctx, assignment, turn)
            or (turn.reason if turn.status == "uncertain" else "")
            or OPEN_TURN_REASON
        )
    if assignment.pid or assignment.writer_children:
        processes = _processes()
        if processes is None:
            return PROCESS_TABLE_REASON
        since = (
            turn.first_tool
            if turn is not None and not gap and turn.status == "ended"
            else assignment.started
        )
        child = _live_child(assignment, processes, since, switching_pid=os.getpid())
        if child:
            return CHILD_REASON
    return ""


def manual_identity(tool: str) -> tuple[int, str]:
    """Bind the manual caller to one native agent ancestor, never to a guessed PID."""
    processes = _processes()
    if processes is None:
        return 0, ""
    wanted = {"codex": "codex", "claude-code": "claude", "grok": "grok", "antigravity": "agy"}.get(tool)
    pid = os.getppid()
    seen: set[int] = set()
    found = []
    while pid in processes and pid not in seen:
        seen.add(pid)
        parent, started, command = processes[pid]
        try:
            argv = shlex.split(command)
        except ValueError:
            argv = []
        if argv and Path(argv[0]).name == wanted:
            found.append((pid, started))
        pid = parent
    return found[0] if len(found) == 1 else (0, "")


def hook_turn(
    ctx: Any, assignment: coordination.Assignment
) -> tuple[events.Turn | None, str]:
    """The latest hook turn in the assignment's terminal since its dispatch,
    and why it cannot tell the worker's own state, or "".

    It cannot when no turn is known, when the turn is `uncertain`, and when a
    stage worker's turn ended with no marked task submission since the
    dispatch. A critic's task carries no mark. An open turn always tells that
    the terminal is in use."""
    turn, reason = events.observe(
        ctx.root, assignment.tool, assignment.terminal, assignment.started
    )
    if turn is None:
        return None, reason
    if turn.status == "uncertain":
        return turn, turn.reason
    if (
        turn.status == "ended"
        and not turn.received
        and assignment.kind not in ("critic", "present")
    ):
        return turn, "no task submission since the dispatch"
    return turn, ""


def operator_turn(assignment: coordination.Assignment, turn: events.Turn) -> bool:
    """Whether the operator can have submitted the turn.

    The task is the first submission of a critic and the marked one of a
    stage worker, and the turn after a report request is the worker's answer
    to it. Any other unmarked submission is the operator's or a harness
    notice; the events cannot tell which."""
    asked = (assignment.settlement.get("report_request") or {}).get("ordinal")
    return (
        not turn.marked
        and (turn.ordinal > 1 or assignment.kind not in ("critic", "present"))
        and turn.ordinal - 1 != asked
    )


def operator_hold(
    ctx: Any, assignment: coordination.Assignment, turn: events.Turn | None
) -> str:
    """Why automation leaves the terminal alone now, or "": its open turn has
    an unanswered question or a possible permission prompt, or the operator
    can have submitted it. The hold ends with the turn, and an agent that
    exited holds nothing."""
    if turn is None or turn.status not in ("active", "protected"):
        return ""
    if turn.status == "protected":
        reason = turn.reason
    elif operator_turn(assignment, turn):
        reason = (
            f"operator conversation in {assignment.terminal} since {turn.submitted}"
        )
    else:
        return ""
    known = _exit_evidence(ctx, assignment).status
    return reason if known in ("unavailable", "protected") else ""


def assessment(
    ctx: Any,
    assignment: coordination.Assignment,
    record: dict[str, Any],
    *,
    check_children: bool = True,
) -> ExecutionEvidence:
    """One evidence path for planning, completion, recovery, and terminal mutation.

    The hook events decide while they show the state of the worker's turn.
    Without them, or when the agent exited in an open turn, only the exact
    exit is known (`_exit_evidence`)."""
    waiting = coordination._operator_wait(ctx, assignment)
    if waiting:
        return ExecutionEvidence("protected", assignment.dispatch_id, waiting)
    turn, gap = hook_turn(ctx, assignment)
    if turn is None or gap:
        return _exit_evidence(ctx, assignment, check_children=check_children)
    if turn.status == "ended":
        if check_children:
            processes = _processes()
            if processes is None:
                return ExecutionEvidence(
                    "unavailable", turn.session, PROCESS_TABLE_REASON
                )
            child = _live_child(assignment, processes, turn.first_tool)
            if child:
                return ExecutionEvidence("active", child, CHILD_REASON)
        return ExecutionEvidence("completed", turn.session, "hook turn ended")
    if check_children:
        processes = _processes()
        if processes is None:
            return ExecutionEvidence("unavailable", turn.session, PROCESS_TABLE_REASON)
        remember_children(assignment, processes)
    gone = _exit_evidence(ctx, assignment, check_children=check_children)
    if gone.status != "unavailable":
        # An agent that exited sends no Stop.
        return gone
    held = operator_hold(ctx, assignment, turn)
    if held:
        return ExecutionEvidence("protected", turn.session, held)
    return ExecutionEvidence("active", turn.session, OPEN_TURN_REASON)
