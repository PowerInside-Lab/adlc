"""The local state of one feature checkout: `.driver.json`, its locks, and the
observations that wait for the next commit."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

from adlc import (
    branch_commits,
    execution,
    lifecycle,
    linear,
    observations,
    orca_cli,
    policy,
    stage_selection,
    state,
    stops,
    timeline,
    verify,
    workspace,
)
from adlc.state import StateError, Workspace

#: The gitignored coordination file inside the feature workspace.
STATE_FILE = ".driver.json"
#: The coordination lock beside the state file. Its holder writes its process
#: id into it, because `flock` cannot name the process that holds a lock.
LOCK_FILE = ".driver.lock"
#: How long a command waits for the coordination lock, and the pause between
#: two tries. The longest holder starts an agent through Orca, so a longer wait
#: means a stuck holder.
LOCK_WAIT_SECONDS = 780.0
LOCK_PAUSE_SECONDS = 0.5


@dataclass(frozen=True)
class BrowserBinding:
    """One feature's selected page, without authentication state or URL payload."""

    page_id: str
    origin: str
    owner: str
    google_authorization_deadline: str = ""

    @classmethod
    def parse(cls, value: Any) -> BrowserBinding | None:
        if value is None:
            return None
        required = {"page_id", "origin", "owner"}
        if (
            not isinstance(value, dict)
            or not required <= value.keys()
            or value.keys() - required - {"google_authorization_deadline"}
        ):
            raise orca_cli.BrowserError("reference", "invalid-reference")
        page_id = orca_cli.browser_page_id(value["page_id"])
        origin = _browser_expected_origin(value["origin"])
        if value["owner"] not in ("worker", "operator"):
            raise orca_cli.BrowserError("reference", "invalid-reference")
        deadline = value.get("google_authorization_deadline", "")
        if deadline:
            valid = False
            if isinstance(deadline, str) and re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", deadline
            ):
                try:
                    datetime.fromisoformat(deadline)
                    valid = True
                except ValueError:
                    pass
            if not valid:
                raise orca_cli.BrowserError("reference", "invalid-reference")
        elif deadline != "":
            raise orca_cli.BrowserError("reference", "invalid-reference")
        return cls(page_id, origin, value["owner"], deadline)

    def reference(self) -> dict[str, str]:
        result = {"page_id": self.page_id, "origin": self.origin, "owner": self.owner}
        if self.google_authorization_deadline:
            result["google_authorization_deadline"] = self.google_authorization_deadline
        return result


def _browser_expected_origin(value: Any) -> str:
    origin = orca_cli.browser_origin(value)
    if origin is None:
        raise orca_cli.BrowserError("reference", "invalid-reference")
    parsed = urlsplit(value)
    if parsed.path not in ("", "/") or "?" in value or "#" in value:
        raise orca_cli.BrowserError("reference", "invalid-reference")
    return origin


@dataclass
class DriverState:
    slug: str
    worktree: str
    browser_binding: BrowserBinding | None = None
    # The observations this file holds until the next `./adlc commit` copies
    # them into the record: the events a command observed, and the Lead's
    # notes after close. Each is an entry of the record's shape plus a
    # `copied` flag; the copy marks it, and this file is gitignored and lost
    # with the worktree, so the record is the durable home.
    observations: list[dict[str, Any]] = field(default_factory=list)
    start: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path, slug: str, worktree: str) -> DriverState:
        """The saved state. A key that this release does not know, such as one
        an older release wrote, is ignored and leaves at the next save."""
        if not path.exists():
            return cls(slug=slug, worktree=worktree)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not data:
                raise ValueError("state is not a complete object")
        except (OSError, ValueError) as error:
            raise StateError(
                f"the driver state {path} is unreadable: {error}",
                "repair the file; it can hold the start request and notes that no record has yet",
            ) from error
        binding = BrowserBinding.parse(data.get("browser_binding"))
        if binding is not None and (
            data.get("slug") != slug
            or data.get("worktree") != str(Path(worktree).resolve())
        ):
            raise orca_cli.BrowserError("reference", "invalid-reference")
        return cls(
            slug=str(data.get("slug") or slug),
            worktree=str(data.get("worktree") or worktree),
            browser_binding=binding,
            observations=[
                dict(entry)
                for entry in data.get("observations") or []
                if isinstance(entry, dict)
            ],
            start=dict(data.get("start") or {}),
        )

    def save(self, path: Path) -> None:
        body: dict[str, Any] = {
            "slug": self.slug,
            "worktree": self.worktree,
            "observations": self.observations,
            "start": self.start,
        }
        if self.browser_binding is not None:
            body["browser_binding"] = self.browser_binding.reference()
        serialized = json.dumps(body, indent=2) + "\n"
        temporary: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=f".{path.name}.",
                delete=False,
            ) as stream:
                temporary = stream.name
                stream.write(serialized)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                # The temporary path is never an alternate state reader.
                Path(temporary).unlink(missing_ok=True)


def worktree_selector(root: Path, slug: str) -> str:
    """The Orca selector of the feature's worktree: the path `.driver.json`
    records, or the checkout `root` before any driver state exists.

    Never `current`, which Orca resolves from the caller's environment
    (`orca_cli.Orca.worker_start`).
    """
    saved = DriverState.load(
        workspace.workspace_dir(root, slug) / STATE_FILE, slug, str(root.resolve())
    )
    return f"path:{saved.worktree}"


def record_observation(
    saved: DriverState,
    kind: str,
    at: str,
    *,
    stage: str = "",
    tool: str = "",
    source: str = "command",
    note: str = "",
    subject: str = "",
) -> None:
    """Add one pending observation to the saved state; the caller saves it.

    The stage defaults to the record's, so an event is attributed to the stage
    it interrupted. A repeat of the last pending entry raises its count,
    because a retried start observes the same condition many times; a copied
    entry is never counted again.
    """
    root = Path(saved.worktree)
    entry: dict[str, Any] = {
        "at": at,
        "stage": stage or _record_stage(root, saved.slug),
        "source": source,
        "tool": tool or _saved_tool(saved, root),
        "kind": kind,
        "count": 1,
    }
    if note:
        entry["note"] = note
    if subject:
        entry["subject"] = subject
    found = observations.entry_problems(entry, "the observation")
    if found:
        raise ValueError("; ".join(found))
    observations.append(saved.observations, {**entry, "copied": False})


def _record_stage(root: Path, slug: str) -> str:
    """The open run's stage, else the record's, else `specification`."""
    path = workspace.workspace_dir(root, slug) / workspace.STATE_FILE
    if not path.is_file():
        return stops.SPECIFICATION
    record = timeline.load_state(path)
    run = lifecycle.open_run(record)
    return str((run or record).get("stage") or stops.SPECIFICATION)


def _saved_tool(saved: DriverState, root: Path) -> str:
    """The tool of the saved Lead choice, else the policy's first author."""
    lead = saved.start.get("lead") or {}
    return str(lead.get("tool") or policy.load(root).author_harnesses[0])


def checked_subject(kind: str, subject: str | None) -> str:
    """The `--subject` of a note command, or a refusal before any write; ""
    when the command states none, which saves no subject."""
    if subject is None:
        return ""
    found = observations.subject_problems(subject, kind)
    if found:
        raise StateError(
            found[0],
            f"give a {observations.TOOL_FAILURE} note one listed subject, or leave "
            "out --subject",
        )
    return subject


def repair_note(root: Path, slug: str, record: dict[str, Any], note: str) -> str:
    """A `delivery-repair` note in the `REPAIR_NOTE` form, with its run
    derived from the feature's local verification record when it names none.

    The runs that already have a note come from `record` and the saved
    state, the two lists the retrospective joins notes from.
    """
    path = workspace.workspace_dir(root, slug) / STATE_FILE
    entries = [
        *(record.get("observations") or []),
        *DriverState.load(path, slug, str(root.resolve())).observations,
    ]
    kept, problem = observations.normalized_repair_note(
        note,
        verify.failed_delivery_runs(root, slug),
        observations.noted_repair_runs(entries),
    )
    if problem:
        raise StateError(problem, "state the repair in that form and run again")
    return kept


def copy_observations(ws: Workspace) -> int:
    """Move the pending observations into the record; return how many.

    The commit is the one copy point. A note is checked for a credential
    shape before any write, as the note commands check it, because this file
    can be edited outside them. The record is written before the entries are
    marked, so a failed write leaves them for the next commit; an entry the
    record already holds, which is the state after a failed mark, is not
    added twice. The caller loads `ws` under the coordination lock, as
    `commit.run` does, because this save writes the whole record and an older
    snapshot would erase another command's write, such as a reservation.
    """
    path = ws.directory / STATE_FILE
    if not path.is_file():
        return 0
    with coordination_lock(path):
        saved = DriverState.load(path, ws.slug, str(ws.root.resolve()))
        pending = [e for e in saved.observations if not e.get("copied")]
        if not pending:
            return 0
        where = path.relative_to(ws.root).as_posix()
        for entry in pending:
            linear.refuse_secret_shaped(str(entry.get("note") or ""), where)
        held = list(ws.state.get("observations") or [])
        added = 0
        for entry in pending:
            plain = {k: v for k, v in entry.items() if k != "copied"}
            if (
                plain.get("source") == "command"
                and "note" not in plain
                and plain.get("kind") not in observations.KINDS
            ):
                continue
            if plain in held:
                continue
            observations.add_to_record(ws.state, plain, merge=False)
            added += 1
        if added:
            state.save(ws)
        for entry in pending:
            entry["copied"] = True
        saved.save(path)
        return added


#: Stages whose post-close producer lookup reads `.driver.json` delivery repairs.
POST_CLOSE_PRODUCER_STAGES: frozenset[str] = frozenset(
    {"code-review", "code-security-review", "resolve"}
)


def delivery_repair_producers(
    ws: Workspace, table: policy.Policy, *, stage: str = ""
) -> tuple[tuple[str, str], ...]:
    """Post-close delivery repair `(tool, provider)` identities from `.driver.json`.

    Covers `delivery-repair` observations not yet copied into `adlc.yml`, so
    post-close critics cannot share the actual delivery repair producer's
    provider even when it differs from the `close` entry's producer.
    Returns `()` when `stage` is non-empty and not in `POST_CLOSE_PRODUCER_STAGES`,
    or when the record has no terminal `close` entry.
    """
    if stage and stage not in POST_CLOSE_PRODUCER_STAGES:
        return ()
    close = execution.close_entry(ws.state)
    if close is None:
        return ()
    path = ws.directory / STATE_FILE
    if not path.is_file():
        return ()
    try:
        saved = DriverState.load(path, ws.slug, str(ws.root.resolve()))
    except StateError:
        return ()
    found: set[tuple[str, str]] = set()
    close_finished = str(close.get("finished") or "")
    for obs in saved.observations:
        if (
            obs.get("kind") == observations.DELIVERY_REPAIR
            and str(obs.get("at") or "") >= close_finished
        ):
            obs_tool = str(obs.get("tool") or "").strip()
            if obs_tool:
                found.add((obs_tool, stage_selection.tool_provider(table, obs_tool)))
    return tuple(sorted(found))


#: The lock files each thread of this process holds. A `flock` lock belongs to
#: the open file, so a nested lock through a second open file of the same lock
#: file waits for its own holder forever.
_HELD_LOCKS: set[tuple[int, str]] = set()


@contextlib.contextmanager
def allocation_lock(root: Path) -> Iterator[None]:
    """Serialize launch selection across worktrees before a feature lock."""
    from adlc import git_common_dir

    with coordination_lock(git_common_dir(root, os.environ) / "adlc/allocation/state"):
        yield


@contextlib.contextmanager
def coordination_lock(path: Path) -> Iterator[None]:
    """Serialize commands on the state file `path` through its lock file.

    A nested call in the thread that holds the lock enters at once; another
    thread or process waits. The wait ends after `LOCK_WAIT_SECONDS` with
    the holder's process id, because a wait without a limit cannot be told
    apart from a stuck holder.
    """
    lock = path.with_name(LOCK_FILE)
    lock.parent.mkdir(parents=True, exist_ok=True)
    thread_lock = (threading.get_ident(), os.path.realpath(lock))
    if thread_lock in _HELD_LOCKS:
        yield
        return
    with lock.open("a+", encoding="utf-8") as stream:
        _take_lock(stream, lock)
        _HELD_LOCKS.add(thread_lock)
        try:
            stream.seek(0)
            stream.truncate()
            stream.write(f"{os.getpid()}\n")
            stream.flush()
            yield
        finally:
            _HELD_LOCKS.discard(thread_lock)
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


class CoordinationLockBusy(StateError):
    """Another process held the coordination lock for the whole wait."""


def _take_lock(
    stream: TextIO, lock: Path, *, wait_seconds: float | None = None
) -> None:
    """Take the exclusive lock on `stream`, or refuse with its holder."""
    wait_seconds = LOCK_WAIT_SECONDS if wait_seconds is None else wait_seconds
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                break
            time.sleep(LOCK_PAUSE_SECONDS)
    stream.seek(0)
    holder = stream.read().strip() or "unknown"
    raise CoordinationLockBusy(
        f"the coordination lock {lock} is still held by process {holder} after "
        f"{wait_seconds:g} seconds",
        f"check the holder with `ps -o pid,etime,command -p {holder}`; when it is "
        f"stuck, stop it with `kill {holder}`, then run the same command again",
    )


def _branch_slug(root: Path) -> str:
    """The feature a hook acts on, preferring persisted `branch`
    in `adlc.yml` before falling back to the checkout's branch name."""
    result = branch_commits._git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    branch = result.stdout.strip()
    if result.returncode or not branch:
        return ""
    return workspace.slug_for_branch(root, branch)
