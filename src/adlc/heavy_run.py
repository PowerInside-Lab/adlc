"""One machine-wide lock that queues the heavy test runs.

Concurrent heavy runs compete for the same machine resources. Queue them
unless every selected suite and final check specifies `lock: none`
(`verify._prepared_lock`).
The lock is a `flock` on a file in the operator's state directory: the kernel
releases a dead holder's lock. A holder retains it until its owned test
processes have exited.

A run that starts inside a holder's process tree (`./adlc verify` holds the lock
while its child test commands start nested processes that are prefixed too) finds
`ADLC_HEAVY_RUN_HOLDER` and runs at once: a second `flock` on another descriptor
would wait for the holder's own lock for ever.

A holder that receives SIGINT, SIGTERM, or SIGHUP forwards it to the test
processes it started and keeps the lock until they have all exited: the kernel
releases the lock when the holder dies, but its test processes would then run on
beside the next holder's. A process that starts a child which takes the lock
itself (`run_holder`, the merge candidate's own `./adlc merge`) passes the
signal on the same way and never kills that child: `subprocess.run` does, on
SIGINT, and the kernel then releases the child's lock while its tests run on.

`python -m adlc.heavy_run [--slug <slug>] -- <command...>` runs one command under
the lock; the Makefile prefixes every heavy pytest line with it.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import platform
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from time import get_clock_info
from types import FrameType
from typing import Any, TextIO
from uuid import uuid4
from zoneinfo import ZoneInfo

from adlc import clock, critic_process, execution, state

#: Overrides the lock directory; the test suite points it at a disposable one.
DIRECTORY_VARIABLE = "ADLC_HEAVY_RUN_DIR"
#: Set to the holder's process id in the holder's environment, so every process
#: it starts knows that a holder above it already owns the lock.
HOLDER_VARIABLE = "ADLC_HEAVY_RUN_HOLDER"
#: A holder truncates the file before it writes its record, so a waiter that
#: reads in between sees nothing; one short pause and one more read cover it.
READ_PAUSE_SECONDS = 0.2
#: What a waiter names when the holder's record cannot be read.
UNREADABLE_HOLDER = "another heavy run"
#: The signals that end a holder; the operator's Ctrl-C, a supervisor's stop, and
#: a closed terminal.
_TERMINATION = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

# The grace period belongs to the process-group owner, including signal stops.
CLEANUP_SECONDS = 60
POLL_SECONDS = 0.1
ACQUISITION_SECONDS = 4500
ACQUISITION_POLL_SECONDS = 1
REPORT_SECONDS = 30


@dataclass
class _OwnedProcess:
    process: subprocess.Popen[Any]
    holds_lock: bool = False
    stopping_since: float | None = None
    forced: bool = False
    unknown_since: float | None = None
    reported_at: float | None = None
    on_signal: Callable[[], None] | None = None


_children: list[_OwnedProcess] = []
_holder_stream: TextIO | None = None
_holder_data: dict[str, Any] = {}
_nested_progress_owner: tuple[int, str, str, str] | None = None
_received = 0
_forwarding = False
_OWNERSHIP_ID = re.compile(r"^[0-9a-f]+$")


@dataclass
class AdmissionBudget:
    """Keep one acquisition deadline and actual queue time across preparation.

    A set `registration` is reused by every later admission of this budget, so a
    merge that gave up the slot returns to its place in the line.
    """

    began: float | None = None
    requested: str = field(default_factory=lambda: state.now())
    queued_seconds: float = 0.0
    ownership: list[dict[str, Any]] = field(default_factory=list)
    registration: int | None = None


@dataclass
class Waited:
    """What taking the lock cost: whole seconds, and the run waited for.

    `holder` is empty when the lock was free, and always when `nested` is true.
    """

    seconds: int
    holder: str
    nested: bool = False
    registration: int | None = None
    acquired: str | None = None
    released: str | None = None
    owned_seconds: float | None = None
    cleanup_seconds: float = 0.0
    ownership_intervals: list[dict[str, Any]] = field(default_factory=list)

    def evidence(self) -> dict[str, Any]:
        return {
            "nested": self.nested,
            "registration": self.registration,
            "acquired": self.acquired,
            "released": self.released,
            "owned_seconds": self.owned_seconds,
            "cleanup_seconds": self.cleanup_seconds,
            "ownership_intervals": list(self.ownership_intervals),
        }


class AcquisitionExpired(Exception):
    """The original queue deadline elapsed; the caller started no command."""

    def __init__(self, waited: Waited):
        self.waited = waited
        super().__init__(
            f"queue deadline after {waited.seconds} s; no tests started; "
            f"last blocker: {waited.holder}"
        )


class AcquisitionStopped(KeyboardInterrupt):
    """A signal cancelled admission before this caller owned the lock."""

    def __init__(self, waited: Waited):
        self.waited = waited
        super().__init__("a termination signal stopped queue admission")


def lock_path() -> Path:
    """The lock file, in a directory this call creates."""
    configured = os.environ.get(DIRECTORY_VARIABLE)
    if configured:
        directory = Path(configured)
    else:
        home = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
        directory = Path(home) / "adlc"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "heavy-run.lock"


def _append_holder_event(directory: Path, event: dict[str, Any]) -> None:
    """Append under the holder's lock; history failure cannot end ownership."""
    path = directory / "heavy-run-history.jsonl"
    try:
        with path.open("a", encoding="utf-8") as history:
            history.write(json.dumps(event) + "\n")
    except (OSError, UnicodeError) as error:
        print(
            f"adlc: holder history incomplete: cannot append {event['event']} "
            f"event {event['ownership_id']} to {path}: {error}",
            file=sys.stderr,
            flush=True,
        )


def _describe(record: dict[str, Any]) -> str:
    command = " ".join(
        part
        for part in (str(record.get("command", "")), str(record.get("slug", "")))
        if part
    )
    started = record.get("started", "unknown")
    age = "not available"
    try:
        instant = datetime.strptime(started, execution.INSTANT_FORMAT).replace(
            tzinfo=ZoneInfo("UTC")
        )
        started = instant.astimezone(ZoneInfo("America/Toronto")).isoformat()
        observed = datetime.strptime(state.now(), execution.INSTANT_FORMAT).replace(
            tzinfo=ZoneInfo("UTC")
        )
        age = f"{max(0, round((observed - instant).total_seconds()))} s"
    except (ValueError, TypeError):
        pass
    return (
        f"{command} started {started} "
        f"(process {record.get('pid', 'unknown')}, in {record.get('cwd', 'unknown')}); "
        f"holder age {age}; {_progress_description(record)}"
    )


def _progress_description(record: dict[str, Any]) -> str:
    progress = record.get("progress")
    if not isinstance(progress, dict):
        return "progress not available"
    age, sampled, limit = (
        progress.get(key)
        for key in ("age_seconds", "sampled_monotonic", "inactivity_seconds")
    )
    now = time.monotonic()
    valid_limit = limit is None or (
        type(limit) in (float, int) and math.isfinite(limit) and limit > 0
    )
    # Trust progress only for a matching PID and start time. The host name
    # can change while the holder is running.
    if (
        record.get("monotonic_clock") != get_clock_info("monotonic").implementation
        or type(record.get("pid")) is not int
        or not record.get("process_start")
        or critic_process.start_matches(
            record["process_start"], _process_start(record["pid"])
        )
        is not True
        or not all(
            type(n) in (float, int) and math.isfinite(n) for n in (age, sampled)
        )
        or not valid_limit
        or age < 0
        or sampled > now
    ):
        return "progress not available"
    current_age = age + now - sampled
    status = (
        "blocked by a stale holder"
        if limit is not None and current_age >= limit
        else "progress current"
    )
    target = "/".join(
        part
        for part in (
            str(progress.get("suite") or ""),
            str(progress.get("operation") or ""),
        )
        if part
    ) or "unknown"
    return f"{status}: {target}, progress age {round(current_age)} s"


def _progress_path(directory: Path, ownership_id: str) -> Path:
    return directory / f"heavy-run-progress-{ownership_id}.json"


def _prune_stale_progress(directory: Path, keep_ownership_id: str) -> None:
    keep = f"heavy-run-progress-{keep_ownership_id}.json"
    for pattern in ("heavy-run-progress-*.json", ".heavy-run-progress-*.tmp"):
        for path in directory.glob(pattern):
            if path.name == keep:
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def _attach_nested_progress(
    record: dict[str, Any], directory: Path
) -> dict[str, Any]:
    if "progress" in record:
        return record
    ownership_id = record.get("ownership_id")
    if not isinstance(ownership_id, str) or not _OWNERSHIP_ID.match(ownership_id):
        return record
    try:
        sidecar = json.loads(
            _progress_path(directory, ownership_id).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        return record
    if (
        isinstance(sidecar, dict)
        and sidecar.get("pid") == record.get("pid")
        and sidecar.get("process_start") == record.get("process_start")
        and sidecar.get("monotonic_clock") == record.get("monotonic_clock")
        and isinstance(sidecar.get("progress"), dict)
    ):
        return {**record, "progress": sidecar["progress"]}
    return record


def _parse_record_with_pause(read: Callable[[], str]) -> dict[str, Any] | None:
    """Parse one lock record JSON with one short retry across truncate-then-write."""
    for attempt in range(2):
        try:
            text = read().strip()
            record = json.loads(text) if text else None
        except (OSError, UnicodeError, json.JSONDecodeError):
            record = None
        if isinstance(record, dict):
            return record
        if attempt == 0:
            time.sleep(READ_PAUSE_SECONDS)
    return None


def _nested_holder_record() -> dict[str, Any] | None:
    holder_env = os.environ.get(HOLDER_VARIABLE, "").strip()
    if not holder_env.isdigit():
        return None
    holder_pid = int(holder_env)
    if _holder_stream is not None and _holder_data.get("pid") == holder_pid:
        return _holder_data
    path = lock_path()

    def _read_path() -> str:
        with path.open("r", encoding="utf-8") as stream:
            return stream.read(65537)

    record = _parse_record_with_pause(_read_path)
    if record is None or record.get("pid") != holder_pid:
        return None
    recorded_start = record.get("process_start")
    if (
        not recorded_start
        or critic_process.start_matches(recorded_start, _process_start(holder_pid))
        is not True
    ):
        return None
    return record


def outer_waited() -> Waited | None:
    """The verified outer holder's queue wait and admission metadata, or `None`."""
    record = _nested_holder_record()
    if record is None:
        return None
    admission = record.get("admission")
    if not isinstance(admission, dict):
        return None
    seconds = record.get("waited_seconds")
    intervals = admission.get("ownership_intervals")
    return Waited(
        seconds=seconds if type(seconds) is int and seconds >= 0 else 0,
        holder=str(record.get("waited_holder") or ""),
        nested=True,
        registration=(
            admission.get("registration")
            if type(admission.get("registration")) is int
            else None
        ),
        acquired=(
            str(admission["acquired"])
            if isinstance(admission.get("acquired"), str) and admission.get("acquired")
            else None
        ),
        released=None,
        owned_seconds=None,
        cleanup_seconds=float(admission.get("cleanup_seconds") or 0.0),
        ownership_intervals=list(intervals) if isinstance(intervals, list) else [],
    )


def _holder_record(stream: TextIO) -> str:
    """The description of the run that holds the lock, or `UNREADABLE_HOLDER`."""
    name = getattr(stream, "name", None)
    directory = Path(name).parent if isinstance(name, str) and name else lock_path().parent

    def _read_stream() -> str:
        stream.seek(0)
        return stream.read(65537)

    record = _parse_record_with_pause(_read_stream)
    if record is not None:
        return _describe(_attach_nested_progress(record, directory))
    return UNREADABLE_HOLDER


def _report_unconfirmed(child: _OwnedProcess, reason: str) -> None:
    now = time.monotonic()
    if child.reported_at is None or now - child.reported_at >= 30:
        print(
            f"adlc: cannot confirm exit of owned process group {child.process.pid} "
            f"({reason}); retaining ownership",
            file=sys.stderr,
            flush=True,
        )
        child.reported_at = now


def _live(child: _OwnedProcess) -> bool:
    if child.process.poll() is None:
        return True
    runs = critic_process.group_runs(child.process.pid, reaped=True)
    if runs is False:
        if child in _children:
            _children.remove(child)
        return False
    # macOS can return EPERM while the last descendant exits. The next
    # regular poll can confirm exit without releasing ownership early.
    if runs is True:
        child.unknown_since = None
    elif child.unknown_since is None:
        child.unknown_since = time.monotonic()
    elif time.monotonic() - child.unknown_since >= POLL_SECONDS:
        _report_unconfirmed(child, "group probe still fails")
    return True


def _request_stop(child: _OwnedProcess, number: int) -> None:
    if not _live(child) or child.stopping_since is not None:
        return
    child.stopping_since = time.monotonic()
    try:
        os.killpg(child.process.pid, number)
    except ProcessLookupError:
        pass
    except PermissionError:
        if child.unknown_since is None:
            _report_unconfirmed(child, "stop signal denied")


def _forward(number: int, frame: FrameType | None = None) -> None:
    """Stop only the live process groups that this runner started."""
    global _received
    if _received:
        return
    _received = number
    # Capture evidence before forwarding, including a signal received while a
    # callback runs. A later start observes `_received` and stops its own group.
    for child in list(_children):
        if child.on_signal is not None:
            child.on_signal()
    for child in list(_children):
        _request_stop(child, number)


def start(
    command: list[str],
    *,
    owned: bool = False,
    holds_lock: bool = False,
    on_signal: Callable[[], None] | None = None,
    **options: Any,
) -> subprocess.Popen[Any]:
    """Start an owned group when recording tests or forwarding termination."""
    for child in list(_children):
        _live(child)
    if _received:
        raise KeyboardInterrupt
    if not (_forwarding or owned):
        return subprocess.Popen(command, **options)
    process = subprocess.Popen(command, start_new_session=True, **options)
    child = _OwnedProcess(process, holds_lock, on_signal=on_signal)
    _children.append(child)
    if _received:
        if on_signal is not None:
            on_signal()
        _request_stop(child, _received)
    return process


def stopping() -> bool:
    return bool(_received)


def stop(process: subprocess.Popen[Any]) -> None:
    """Request graceful exit of one owned command and its descendants."""
    for child in list(_children):
        if child.process is process:
            _request_stop(child, signal.SIGTERM)


def poll_cleanup(process: subprocess.Popen[Any]) -> bool:
    """Reap and escalate an owned command; return true only when its group exits."""
    for child in list(_children):
        if child.process is not process:
            continue
        if not _live(child):
            return True
        now = time.monotonic()
        if (
            child.stopping_since is not None
            and now - child.stopping_since >= CLEANUP_SECONDS
        ):
            # A child holder owns separately grouped tests. It must finish its
            # own cleanup before its lock can be released by process exit.
            if not child.holds_lock or child.process.returncode is not None:
                if not child.forced:
                    try:
                        os.killpg(child.process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    except PermissionError:
                        _report_unconfirmed(child, "SIGKILL denied")
                    else:
                        child.forced = True
            _report_unconfirmed(child, "cleanup still pending")
        return False
    return process.poll() is not None


def _wait_for_the_groups() -> None:
    for child in list(_children):
        _request_stop(child, _received or signal.SIGTERM)
    while _children:
        for child in list(_children):
            poll_cleanup(child.process)
        if _children:
            time.sleep(POLL_SECONDS)


@contextmanager
def _forwarding_signals() -> Iterator[list[int]]:
    """Retain ownership through graceful termination, escalation, and reaping."""
    global _forwarding, _received
    if _forwarding:
        yield []
        return
    _forwarding, _received = True, 0
    received: list[int] = []
    previous = (
        {number: signal.signal(number, _forward) for number in _TERMINATION}
        if threading.current_thread() is threading.main_thread()
        else {}
    )
    try:
        yield received
    finally:
        _wait_for_the_groups()
        if _received:
            received.append(_received)
        for number, handler in previous.items():
            signal.signal(number, handler)
        _forwarding, _received = False, 0


# Public alias so an outer coordination lock (such as `delivery_lease.held`) can
# own termination-signal cleanup and release before `_end_by` terminates the process.
forwarding_signals = _forwarding_signals


@contextmanager
def owned_processes() -> Iterator[None]:
    """Give named recorded commands the same cleanup without taking the lock."""
    with _forwarding_signals() as received:
        yield
    _end_by(received)


def _process_start(pid: int | None = None) -> str:
    return critic_process.started(os.getpid() if pid is None else pid, timeout=0.5) or ""


def _nested_progress_target() -> tuple[int, str, str, Path] | None:
    global _nested_progress_owner
    holder_env = os.environ.get(HOLDER_VARIABLE, "").strip()
    if not holder_env.isdigit():
        _nested_progress_owner = None
        return None
    holder_pid = int(holder_env)
    directory = lock_path().parent
    cached = _nested_progress_owner
    if cached is not None and cached[0] == holder_pid and cached[3] == str(directory):
        return cached[0], cached[1], cached[2], directory
    record = _nested_holder_record()
    if record is None:
        return None
    ownership_id = record.get("ownership_id")
    process_start = record.get("process_start")
    if (
        not isinstance(ownership_id, str)
        or not _OWNERSHIP_ID.match(ownership_id)
        or not isinstance(process_start, str)
        or not process_start
    ):
        return None
    _nested_progress_owner = (holder_pid, process_start, ownership_id, str(directory))
    return holder_pid, process_start, ownership_id, directory


def report_step(operation: str, *, suite: str = "merge") -> None:
    """Tell the caller, and any waiters on a slot this process owns."""
    print(f"ADLC {suite} — {operation}", file=sys.stderr, flush=True)
    update_progress(suite, operation, 0.0, operation, time.monotonic())


def update_progress(
    suite: str,
    operation: str,
    age: float,
    last_event: str,
    sampled: float,
    inactivity_seconds: float | None = None,
) -> None:
    """Publish this holder's progress on its lock descriptor or nested sidecar."""
    payload = {
        "suite": suite,
        "operation": operation,
        "age_seconds": age,
        "sampled_monotonic": sampled,
        "sampled": state.now(),
        "last_event": last_event,
        "inactivity_seconds": inactivity_seconds,
    }
    if _holder_stream is not None and _holder_data.get("pid") == os.getpid():
        _holder_data["progress"] = payload
        _holder_stream.seek(0)
        _holder_stream.truncate()
        _holder_stream.write(json.dumps(_holder_data))
        _holder_stream.flush()
        return
    if _holder_stream is not None:
        return
    target = _nested_progress_target()
    if target is None:
        return
    holder_pid, process_start, ownership_id, directory = target
    sidecar = {
        "pid": holder_pid,
        "process_start": process_start,
        "monotonic_clock": get_clock_info("monotonic").implementation,
        "progress": payload,
    }
    tmp = directory / f".heavy-run-progress-{ownership_id}.{os.getpid()}.tmp"
    try:
        tmp.write_text(json.dumps(sidecar), encoding="utf-8")
        tmp.replace(_progress_path(directory, ownership_id))
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def clear_progress() -> None:
    """Clear finished command progress so later non-pytest work never looks stale."""
    if _holder_stream is not None and _holder_data.get("pid") == os.getpid():
        if "progress" not in _holder_data:
            return
        _holder_data.pop("progress", None)
        _holder_stream.seek(0)
        _holder_stream.truncate()
        _holder_stream.write(json.dumps(_holder_data))
        _holder_stream.flush()
        return
    if _holder_stream is not None:
        return
    target = _nested_progress_target()
    if target is None:
        return
    _, _, ownership_id, directory = target
    try:
        _progress_path(directory, ownership_id).unlink(missing_ok=True)
    except OSError:
        pass


def _end_by(received: list[int]) -> None:
    """End this process as the signal it received ends any process."""
    for number in received:
        signal.signal(number, signal.SIG_DFL)
        os.kill(os.getpid(), number)


end_by = _end_by


@contextmanager
def _admission(directory: Path) -> Iterator[None]:
    """Protect registration and the chosen waiter's nonblocking lock attempt."""
    with (directory / "heavy-run-admission.lock").open("a+") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(guard, fcntl.LOCK_UN)


def _first_ticket(directory: Path, own: Path | None = None) -> Path | None:
    ranked: list[tuple[int, Path]] = []
    for path in directory.glob("*.json"):
        with path.open("r+") as lease:
            if path != own:
                try:
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    path.unlink()
                    continue
            ticket = json.load(lease)
        ranked.append((ticket["registration"], path))
    return min(ranked)[1] if ranked else None


@contextmanager
def held(
    command: str,
    slug: str = "",
    *,
    on_wait: Callable[[bool], None] | None = None,
    budget: AdmissionBudget | None = None,
) -> Iterator[Waited]:
    """Admit in registration order, retaining owned cleanup."""
    global _holder_stream, _holder_data
    if os.environ.get(HOLDER_VARIABLE):
        waited = outer_waited() or Waited(0, "", nested=True)
        with _forwarding_signals() as received:
            yield waited
        _end_by(received)
        return
    received: list[int] = []
    budget = budget or AdmissionBudget()
    queued_began = time.monotonic()
    if budget.began is None:
        budget.began = queued_began
    began = budget.began
    path = lock_path()
    directory = path.parent
    tickets = directory / "heavy-run-tickets"
    tickets.mkdir(exist_ok=True)
    ticket_path: Path | None = None
    lease: TextIO | None = None
    try:
        with path.open("a+", encoding="utf-8") as stream:
            with _forwarding_signals() as received:
                contended = False
                holder = ""
                reported = began - REPORT_SECONDS
                waited = Waited(
                    0,
                    "",
                    ownership_intervals=budget.ownership,
                    owned_seconds=(
                        sum(interval["seconds"] for interval in budget.ownership)
                        if budget.ownership
                        else None
                    ),
                    cleanup_seconds=sum(
                        interval["cleanup_seconds"] for interval in budget.ownership
                    ),
                )
                history: dict[str, Any] | None = None
                try:
                    try:
                        with _admission(directory):
                            if stopping():
                                raise KeyboardInterrupt
                            registration = budget.registration
                            if registration is None:
                                counter = directory / "heavy-run-registration"
                                registration = (
                                    int(counter.read_text()) + 1
                                    if counter.exists()
                                    else 1
                                )
                                pending_counter = counter.with_suffix(
                                    f".{os.getpid()}.tmp"
                                )
                                pending_counter.write_text(str(registration))
                                pending_counter.replace(counter)
                            waited.registration = registration
                            ticket_path = tickets / f"{registration:020d}.json"
                            lease = ticket_path.open("x+", encoding="utf-8")
                            fcntl.flock(lease, fcntl.LOCK_EX)
                            json.dump(
                                {
                                    "registration": registration,
                                    "command": command,
                                    "slug": slug,
                                    "cwd": os.getcwd(),
                                    "pid": os.getpid(),
                                    "registered": state.now(),
                                },
                                lease,
                            )
                            lease.flush()
                        while True:
                            if stopping():
                                raise KeyboardInterrupt
                            now = time.monotonic()
                            if (
                                contended or budget.ownership
                            ) and now - began >= ACQUISITION_SECONDS:
                                holder = _holder_record(stream)
                                waited.seconds, waited.holder = (
                                    round(budget.queued_seconds + now - queued_began),
                                    holder,
                                )
                                raise AcquisitionExpired(waited)
                            with _admission(directory):
                                if stopping():
                                    raise KeyboardInterrupt
                                if (
                                    contended or budget.ownership
                                ) and time.monotonic() - began >= ACQUISITION_SECONDS:
                                    waited.seconds = round(
                                        budget.queued_seconds
                                        + time.monotonic()
                                        - queued_began
                                    )
                                    waited.holder = holder
                                    raise AcquisitionExpired(waited)
                                chosen = _first_ticket(tickets, ticket_path)
                                if chosen == ticket_path:
                                    try:
                                        fcntl.flock(
                                            stream, fcntl.LOCK_EX | fcntl.LOCK_NB
                                        )
                                    except BlockingIOError:
                                        pass
                                    else:
                                        acquired = time.monotonic()
                                        history = {
                                            "event": "acquired",
                                            "ownership_id": uuid4().hex,
                                            "command": command,
                                            "slug": slug,
                                            "cwd": os.getcwd(),
                                            "pid": os.getpid(),
                                            "host": platform.node(),
                                            "acquired": clock.utc_now().isoformat(),
                                        }
                                        _append_holder_event(directory, history)
                                        waited.acquired = state.now()
                                        attempt_waited = round(acquired - queued_began)
                                        budget.queued_seconds += acquired - queued_began
                                        waited.seconds = round(budget.queued_seconds)
                                        ticket_path.unlink()
                                        lease.close()
                                        lease = None
                                        ticket_path = None
                                        break
                            if not contended:
                                contended = True
                                if on_wait:
                                    on_wait(True)
                            if now - reported >= REPORT_SECONDS:
                                holder = _holder_record(stream)
                                print(
                                    f"adlc: waiting for {holder}; waiter age {round(now - began)} s; "
                                    f"registration {waited.registration}",
                                    file=sys.stderr,
                                    flush=True,
                                )
                                reported = now
                            time.sleep(
                                min(
                                    (
                                        min(POLL_SECONDS, ACQUISITION_POLL_SECONDS)
                                        if chosen == ticket_path
                                        else ACQUISITION_POLL_SECONDS
                                    ),
                                    max(
                                        0,
                                        began + ACQUISITION_SECONDS - time.monotonic(),
                                    ),
                                )
                            )
                    except KeyboardInterrupt:
                        if not stopping():
                            raise
                        budget.queued_seconds += time.monotonic() - queued_began
                        waited.seconds = round(budget.queued_seconds)
                        waited.holder = holder
                        raise AcquisitionStopped(waited) from None
                    finally:
                        if ticket_path is not None:
                            with _admission(directory):
                                ticket_path.unlink(missing_ok=True)
                        if lease is not None:
                            lease.close()
                        if contended and on_wait:
                            on_wait(False)
                    waited.holder = holder
                    if contended:
                        print(
                            f"adlc: started after waiting {waited.seconds} s",
                            file=sys.stderr,
                            flush=True,
                        )
                    _prune_stale_progress(directory, history["ownership_id"])
                    _holder_data = {
                        "pid": os.getpid(),
                        "slug": slug,
                        "command": command,
                        "cwd": os.getcwd(),
                        "started": waited.acquired,
                        "process_start": _process_start(),
                        "host": platform.node(),
                        "monotonic_clock": get_clock_info("monotonic").implementation,
                        "ownership_id": history["ownership_id"],
                        "waited_seconds": attempt_waited,
                        "waited_holder": waited.holder,
                        "admission": waited.evidence(),
                    }
                    _holder_stream = stream
                    stream.seek(0)
                    stream.truncate()
                    stream.write(json.dumps(_holder_data))
                    stream.flush()
                    os.environ[HOLDER_VARIABLE] = str(os.getpid())
                    yield waited
                finally:
                    if history is not None:
                        cleanup_began = time.monotonic()
                        _wait_for_the_groups()
                        waited.cleanup_seconds = time.monotonic() - cleanup_began
                        _progress_path(directory, history["ownership_id"]).unlink(
                            missing_ok=True
                        )
                        _holder_stream, _holder_data = None, {}
                        os.environ.pop(HOLDER_VARIABLE, None)
                        stream.seek(0)
                        stream.truncate()
                        released = clock.utc_now().isoformat()
                        owned_seconds = time.monotonic() - acquired
                        _append_holder_event(
                            directory,
                            {
                                **history,
                                "event": "released",
                                "released": released,
                                "owned_seconds": owned_seconds,
                            },
                        )
                        fcntl.flock(stream, fcntl.LOCK_UN)
                        waited.released = state.now()
                        budget.ownership.append(
                            {
                                "acquired": waited.acquired,
                                "released": waited.released,
                                "seconds": time.monotonic() - acquired,
                                "cleanup_seconds": waited.cleanup_seconds,
                                "registration": waited.registration,
                            }
                        )
                        waited.owned_seconds = sum(
                            interval["seconds"] for interval in budget.ownership
                        )
                        waited.cleanup_seconds = sum(
                            interval["cleanup_seconds"] for interval in budget.ownership
                        )
    finally:
        _end_by(received)


def run_holder(command: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
    """Run a command that takes the lock itself, and wait for it as
    `subprocess.run` does, without ever killing it.

    The command leads its own process group, a termination signal of this
    process passes to it, and this process ends with that signal only after
    the command ended; the command, a holder, keeps the lock until its own
    tests have stopped.
    """
    with _forwarding_signals() as received:
        process = start(command, holds_lock=True, **options)
        while True:
            try:
                stdout, stderr = process.communicate(timeout=1)
                break
            except subprocess.TimeoutExpired:
                poll_cleanup(process)
    _end_by(received)
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _child_environment() -> dict[str, str]:
    """Preserve the caller's environment verbatim for the wrapped command."""
    return dict(os.environ)


def main(argv: list[str]) -> int:
    """Run the command after `--` under the lock and return its exit status.

    The wrapper runs the child instead of replacing itself with it, so the
    descriptor that holds the lock stays open for the child's whole life, and a
    termination signal waits for the child to end (`held`).
    """
    parser = argparse.ArgumentParser(prog="python -m adlc.heavy_run")
    parser.add_argument("--slug", default="")
    arguments = argv[: argv.index("--")] if "--" in argv else argv
    command = argv[argv.index("--") + 1 :] if "--" in argv else []
    options = parser.parse_args(arguments)
    if not command:
        parser.error("no command after --")
    try:
        with held(shlex.join(command), options.slug):
            process = start(command, env=_child_environment())
            while process.poll() is None:
                poll_cleanup(process)
                time.sleep(POLL_SECONDS)
            status = process.wait()
            return status if status >= 0 else 128 - status
    except AcquisitionExpired as error:
        print(f"adlc: {error}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
