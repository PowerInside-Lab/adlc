"""Run one headless critic and send bounded, non-consuming exit attention."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# The coordinator invokes this file by absolute path in fixture checkouts too.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adlc import orca_cli, runtime_identity

SEND_ATTEMPTS = 2
SEND_TIMEOUT = 10.0
SEND_DEADLINE = 20.0
GROUP_OBSERVATION_SECONDS = 2.0
#: The widest difference between two time zones, UTC-12 and UTC+14, in seconds.
ZONE_SPAN_SECONDS = 26 * 3600
#: Each time zone differs from UTC by a whole number of quarter hours.
ZONE_STEP_SECONDS = 900


def ps_env() -> dict[str, str]:
    """Environment for `ps` so `lstart` never depends on caller TZ or locale."""
    return {**os.environ, "TZ": "UTC", "LC_ALL": "C"}


def format_start(text: str) -> str:
    """Normalize a UTC `ps -o lstart` value and mark it as UTC."""
    normalized = " ".join(text.split())
    if not normalized:
        return ""
    return normalized if normalized.endswith(" UTC") else f"{normalized} UTC"


def _parse_start(started: str) -> tuple[datetime, bool] | None:
    """A `ps -o lstart` value as `(clock_time, is_utc)`, or None when unreadable."""
    if not isinstance(started, str):
        return None
    normalized = " ".join(started.split())
    is_utc = normalized.endswith(" UTC")
    raw = normalized[:-4] if is_utc else normalized
    try:
        return datetime.strptime(raw, "%a %b %d %H:%M:%S %Y"), is_utc
    except ValueError:
        return None


def ps_instant(started: str) -> datetime | None:
    """A `ps -o lstart` value as an aware instant, or None when it is not one."""
    parsed = _parse_start(started)
    if parsed is None:
        return None
    clock, is_utc = parsed
    return clock.replace(tzinfo=UTC) if is_utc else clock.astimezone()


def zone_shift(saved: str, observed: str) -> bool:
    """Whether two start texts can be one instant printed across time zones.

    Two UTC-marked texts cannot differ by a time zone offset, so only a pair
    with at least one legacy bare-local text can match as a zone shift."""
    first, second = _parse_start(saved), _parse_start(observed)
    if first is None or second is None:
        return False
    (clock1, utc1), (clock2, utc2) = first, second
    if utc1 and utc2:
        return False
    apart = abs((clock1 - clock2).total_seconds())
    return apart <= ZONE_SPAN_SECONDS and apart % ZONE_STEP_SECONDS == 0


def start_matches(saved: str, observed: str) -> bool | None:
    """Whether the process that now has a number is the one with the saved start.

    True is the same process, and False is another process: the system
    reassigned the number. None proves neither. Two UTC-marked texts compare
    directly; a legacy bare-local text that differs only as one instant differs
    between two time zones, or an empty or unreadable text, proves neither."""
    if not saved or not observed:
        return None
    if saved == observed:
        return True
    first, second = _parse_start(saved), _parse_start(observed)
    if first is None or second is None:
        return None
    (clock1, utc1), (clock2, utc2) = first, second
    if utc1 and utc2:
        return clock1 == clock2
    return None if zone_shift(saved, observed) else False


def same_or_zone_shift(saved: str, observed: str) -> bool:
    """Whether an identity binding matches the same process or a legacy zone shift."""
    return start_matches(saved, observed) is True or zone_shift(saved, observed)


def group_runs(pid: int, *, reaped: bool = False) -> bool | None:
    """The detached client's process group can outlive the client itself.

    `reaped` says that the caller collected the exit of process `pid`. A
    process that then has the number is another one, and the system assigned
    the number only after the group ended, so that group is no group of the
    client."""
    if reaped:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            pass
        except OSError:
            return False
        else:
            return False
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return None
    return True


def started(pid: int, *, timeout: float | None = 2) -> str | None:
    """The UTC start time `ps` reports for `pid`, "" when absent, or None on error."""
    try:
        result = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            env=ps_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return format_start(result.stdout) if result.returncode == 0 else ""


def save(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(value) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def identity(path: Path, run_id: str, request_id: str) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(value, dict)
        or value.get("run_id") != run_id
        or value.get("request_id") != request_id
        or any(
            type(value.get(key)) is not int or value[key] <= 0
            for key in ("pid", "runner_pid")
        )
        or any(
            not isinstance(value.get(key), str) or not value[key]
            for key in ("pid_started", "runner_started", "notification_request")
        )
    ):
        return None
    return value


def notify(orca: orca_cli.Orca, value: dict[str, Any], path: Path) -> None:
    """Two attempts share one mutation identity and a total 20-second deadline."""
    deadline = time.monotonic() + SEND_DEADLINE
    outcome: dict[str, Any] = {
        "request_id": value["notification_request"],
        "outcome": "uncertain",
        "attempts": 0,
    }
    save(path, outcome)
    for attempt in range(SEND_ATTEMPTS):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        orca.timeout = min(SEND_TIMEOUT, remaining)
        outcome["attempts"] = attempt + 1
        try:
            message_id = orca.send_critic_exit(
                run_id=value["run_id"],
                request_id=value["request_id"],
                pid=value["pid"],
                pid_started=value["pid_started"],
                retry_request=value["notification_request"],
                terminal=str(value.get("lead_terminal") or ""),
            )
        except orca_cli.OrcaError as error:
            outcome["error"] = error.code or "unconfirmed"
        else:
            outcome.update(outcome="confirmed", message_id=message_id)
            break
    save(path, outcome)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    parser.add_argument("--request", required=True)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--orca", required=True)
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--ready-fd", type=int)
    parser.add_argument("--lead-root", type=Path)
    parser.add_argument("--lead-slug", default="")
    parser.add_argument("--lead-terminal", default="")
    parser.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
    if not argv:
        parser.error("a critic command is required")
    process_path = args.log.with_suffix(".process.json")
    if args.child:
        # Save before exec: even a child that exits immediately has an exact
        # PID/start pair, and exec preserves that identity for the real critic.
        value = {
            "run_id": args.run,
            "request_id": args.request,
            "pid": os.getpid(),
            "pid_started": started(os.getpid()) or "",
            "runner_pid": os.getppid(),
            "runner_started": started(os.getppid()) or "",
            "notification_request": str(uuid.uuid4()),
            **({"lead_terminal": args.lead_terminal} if args.lead_terminal else {}),
        }
        save(process_path, value)
        if args.ready_fd is not None:
            try:
                os.write(args.ready_fd, b"ready")
            except BrokenPipeError:
                pass  # The identity file still proves this uncertain launch.
            finally:
                os.close(args.ready_fd)
        os.execvpe(argv[0], argv, os.environ)
    child = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "--child", *sys.argv[1:]],
        env={**os.environ, runtime_identity.ANCESTOR_BOUNDARY_PID: str(os.getpid())},
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        pass_fds=(() if args.ready_fd is None else (args.ready_fd,)),
    )
    if args.ready_fd is not None:
        os.close(args.ready_fd)
    code = child.wait()
    if args.lead_root:
        while group_runs(child.pid, reaped=True) is True:
            time.sleep(GROUP_OBSERVATION_SECONDS)
    args.log.with_suffix(".exit").write_text(str(code), encoding="utf-8")
    if args.lead_root and args.lead_slug:
        from adlc import lead

        try:
            lead.finalize_child(args.lead_root, args.lead_slug, args.request)
        except Exception:
            # Exit evidence remains available; the Lead can retry collection.
            pass
    value = identity(process_path, args.run, args.request)
    # The notifier cannot write a review. Close its log descriptors before the
    # send so an alive notifier is not confused with a remaining critic writer.
    with open(os.devnull, "w") as sink:
        os.dup2(sink.fileno(), 1)
        os.dup2(sink.fileno(), 2)
    if value is not None:
        notify(
            orca_cli.Orca(args.orca), value, args.log.with_suffix(".notification.json")
        )
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    raise SystemExit(main())
