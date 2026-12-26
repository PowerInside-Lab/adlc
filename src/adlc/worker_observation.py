"""Exact process, writer, and caller evidence of the agents ADLC launches."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

from adlc import (
    critic_process,
)


def _processes() -> dict[int, tuple[int, str, str]] | None:
    try:
        result = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,lstart=,command="],
            capture_output=True,
            text=True,
            check=False,
            env=critic_process.ps_env(),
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
            found[int(parts[0])] = (
                int(parts[1]),
                critic_process.format_start(" ".join(parts[2:7])),
                parts[7],
            )
        elif line.strip():
            return None
    return found


def remember_children(
    pid: int,
    pid_started: str,
    children: list[dict[str, Any]],
    processes: dict[int, tuple[int, str, str]],
) -> None:
    """Add the PID/start pairs of the writer's descendants to `children`, so a
    reparented child cannot disappear from proof."""
    if not pid or not pid_started:
        return
    parent = processes.get(pid)
    if not parent or start_matches(pid_started, parent[1]) is False:
        return
    descendants = {pid}
    changed = True
    while changed:
        changed = False
        for candidate, (ppid, _started, _command) in processes.items():
            if ppid in descendants and candidate not in descendants:
                descendants.add(candidate)
                changed = True
    for child in descendants - {pid}:
        started = processes[child][1]
        if not any(
            c["pid"] == child and start_matches(c["started"], started) is not False
            for c in children
        ):
            children.append({"pid": child, "started": started})


same_or_zone_shift = critic_process.same_or_zone_shift
start_matches = critic_process.start_matches


#: Executables that a harness keeps for the whole session to run its tools.
#: The service itself writes nothing; the shells it starts stay tool children.
#: Codex starts `codex-code-mode-host` at its first tool call, so its start time
#: cannot tell it from a tool's process.
HARNESS_SERVICES = frozenset({"codex-code-mode-host"})


def _harness_service(command: str) -> bool:
    """Whether a process command line names a harness's session service."""
    try:
        executable = shlex.split(command)[0] if command else ""
    except ValueError:
        executable = command.split(" ", 1)[0]
    return Path(executable).name in HARNESS_SERVICES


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

