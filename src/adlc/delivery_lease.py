"""Fail-open remote Git delivery lease serializing multi-host merges per target branch.

Local `heavy_run` serializes deliveries on one workstation, but concurrent merges
from separate machines targeting the same remote branch (`origin/main` or
`origin/batch/*`) can repeatedly advance the branch and starve a long verification
run. This module stores one zero-parent orphan commit per target branch under
`refs/adlc/delivery-lease/<safe-branch>-<sha256[:12]>` on `origin` and uses atomic
`git push --force-with-lease` compare-and-swap (CAS) operations to create, renew,
reclaim expired or malformed leases, and delete only the caller's own lease.

Design invariants:
- A merge takes its local `heavy_run` slot first and then tries the lease once, so
  a host that waits for its own tests never reserves the target branch.
- A refused merge releases the slot before it polls `origin` and keeps its place in
  the local line, so a wait for another host never occupies the slot. No wait
  happens while either resource is held, so the two waits cannot deadlock.
- Every mutation is CAS-guarded by exact remote OID, so a slow or paused holder can
  never overwrite or delete another host's active lease.
- Background heartbeat renewal sustains verifications longer than one TTL, while
  crashed holders expire automatically without manual Git ref edits.
- When `origin` rejects writes to `refs/adlc/delivery-lease/*` (permission or hook
  policy), acquisition warns and fails open so delivery falls back to local
  `heavy_run` and non-forced target pushes.
- When local Git cannot write the lease object, or `origin` denies this caller every
  write, no holder exists to wait for: acquisition raises `StateError` with the Git
  cause, and the slot is released before any candidate test starts.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from adlc import clock, execution, heavy_run
from adlc.state import StateError

#: Hidden remote Git namespace for per-target delivery leases on `origin`.
LEASE_REF_PREFIX = "refs/adlc/delivery-lease/"
#: Single JSON file stored in each zero-parent lease commit.
LEASE_BLOB_NAME = "lease.json"

#: Default lease lifetime in seconds; crashed holders auto-expire after this window.
LEASE_TTL_SECONDS: float = 300
#: Background heartbeat renewal cadence in seconds while the lease is held.
HEARTBEAT_INTERVAL_SECONDS: float = 60
#: Waiter poll interval against `origin` in seconds.
POLL_INTERVAL_SECONDS: float = 15
#: Waiter stderr progress reporting interval in seconds.
REPORT_SECONDS: float = 30
#: Maximum contention wait budget in seconds, matching `heavy_run.ACQUISITION_SECONDS`.
ACQUISITION_SECONDS: float = heavy_run.ACQUISITION_SECONDS
#: Per-command Git subprocess timeout in seconds so background heartbeats never hang.
GIT_TIMEOUT_SECONDS: float = 30
#: Internal sleep slice during polling so termination signals wake waits promptly.
_WAIT_SLICE_SECONDS: float = 0.25

_UNSAFE_REF_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_HEX_OID = re.compile(r"^[0-9a-f]{40,64}$")
_TORONTO = ZoneInfo("America/Toronto")
_COMMIT_ENV = {
    "GIT_AUTHOR_NAME": "ADLC",
    "GIT_AUTHOR_EMAIL": "adlc@invalid",
    "GIT_COMMITTER_NAME": "ADLC",
    "GIT_COMMITTER_EMAIL": "adlc@invalid",
}
#: Reasons of a `[remote rejected]` push that state a refusal by `origin`'s policy.
#: Git also reports a busy ref this way, as `reference already exists` or `failed to
#: update refs`, so every other reason is retried.
_POLICY_REASONS = (
    "declined",
    "hidden ref",
    "prohibited",
    "not allowed",
    "not permitted",
)
#: Git's report that `origin` denies this caller every write: the HTTP status, or the
#: line that GitHub sends over SSH. Both contain spaces, which a branch, host, or
#: repository name cannot, so a name inside another error never matches.
_WRITE_DENIED = re.compile(
    r"The requested URL returned error: 403\b|^ERROR: Permission to \S+ denied to ",
    re.MULTILINE,
)


@dataclass(frozen=True)
class LeaseRecord:
    """Validated payload read from `lease.json` inside a remote lease commit."""

    version: int
    target: str
    lease_id: str
    slug: str
    host: str
    pid: int
    acquired_at: str
    renewed_at: str
    ttl_seconds: float
    expires_at: str
    expires_at_utc: datetime

    def to_payload(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "target": self.target,
            "lease_id": self.lease_id,
            "slug": self.slug,
            "host": self.host,
            "pid": self.pid,
            "acquired_at": self.acquired_at,
            "renewed_at": self.renewed_at,
            "ttl_seconds": self.ttl_seconds,
            "expires_at": self.expires_at,
        }


def lease_ref(target_ref: str) -> str:
    """Flat, collision-free remote Git ref name for `target_ref`.

    Flattening slashes into `-` avoids Git file-versus-directory ref collisions
    between sibling branches such as `batch` and `batch/webui-v2`, while the
    trailing SHA-256 prefix distinguishes names that normalize to the same slug.
    """
    raw = target_ref.strip()
    if not raw:
        raise ValueError("target_ref must be a non-empty branch name")
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    safe = _UNSAFE_REF_CHARS.sub("-", raw).strip(".-")
    while ".." in safe:
        safe = safe.replace("..", ".")
    safe = safe.rstrip(".-")
    if safe.endswith(".lock"):
        safe = safe[:-5].rstrip(".-")
    safe = safe[:48].rstrip(".-") or "branch"
    return f"{LEASE_REF_PREFIX}{safe}-{digest}"


def _safe_host() -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f\s]+", "-", platform.node().strip()).strip("-")
    return cleaned[:128] if cleaned else "unknown"


def _format_utc(instant: datetime) -> str:
    return instant.astimezone(UTC).strftime(execution.INSTANT_FORMAT)


def _ceil_utc(instant: datetime) -> datetime:
    utc = instant.astimezone(UTC)
    if utc.microsecond:
        return utc.replace(microsecond=0) + timedelta(seconds=1)
    return utc


def _parse_utc(text: str) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        return datetime.strptime(text, execution.INSTANT_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _display_toronto(instant: datetime) -> str:
    local = instant.astimezone(_TORONTO)
    now_local = clock.utc_now().astimezone(_TORONTO)
    if local.date() == now_local.date():
        return local.strftime("%H:%M:%S %Z")
    return local.strftime("%Y-%m-%d %H:%M:%S %Z")


def _parse_lease(raw: bytes) -> LeaseRecord | None:
    """Parse `lease.json` bytes strictly; return `None` when malformed."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if type(data.get("version")) is not int or data["version"] != 1:
        return None
    required_str = (
        "target",
        "lease_id",
        "slug",
        "host",
        "acquired_at",
        "renewed_at",
        "expires_at",
    )
    for key in required_str:
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            return None
    pid = data.get("pid")
    if type(pid) is not int or pid <= 0:
        return None
    ttl = data.get("ttl_seconds")
    if type(ttl) not in (int, float) or not math.isfinite(ttl) or ttl <= 0:
        return None
    acquired_utc = _parse_utc(data["acquired_at"])
    renewed_utc = _parse_utc(data["renewed_at"])
    expires_utc = _parse_utc(data["expires_at"])
    if acquired_utc is None or renewed_utc is None or expires_utc is None:
        return None
    return LeaseRecord(
        version=1,
        target=data["target"],
        lease_id=data["lease_id"],
        slug=data["slug"],
        host=data["host"],
        pid=pid,
        acquired_at=data["acquired_at"],
        renewed_at=data["renewed_at"],
        ttl_seconds=float(ttl),
        expires_at=data["expires_at"],
        expires_at_utc=expires_utc,
    )


def _git(
    root: Path,
    *args: str,
    input_bytes: bytes | None = None,
    extra_env: dict[str, str] | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[bytes]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if extra_env:
        env.update(extra_env)
    cmd = ["git", *args]
    try:
        return subprocess.run(
            cmd,
            cwd=root,
            input=input_bytes,
            capture_output=True,
            env=env,
            timeout=GIT_TIMEOUT_SECONDS if timeout is None else timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return subprocess.CompletedProcess(cmd, 128, b"", str(error).encode("utf-8"))


def _probe_remote(root: Path, ref: str) -> tuple[bool, str, str]:
    """Probe `origin` for `ref` via `git ls-remote` without writing local refs.

    Returns `(ok, oid, error_text)`. `oid` is `""` when `origin` is reachable
    and does not currently hold `ref`.
    """
    result = _git(root, "ls-remote", "origin", ref)
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        return False, "", stderr
    stdout = result.stdout.decode("utf-8", errors="replace")
    for line in stdout.splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[1].strip() == ref:
            oid = parts[0].strip()
            if _HEX_OID.fullmatch(oid):
                return True, oid, ""
    return True, "", ""


def _read_remote_lease(
    root: Path, ref: str, oid: str
) -> tuple[str, LeaseRecord | None, str]:
    """Fetch `oid` without touching local refs or `FETCH_HEAD` and parse `lease.json`.

    Returns `(status, record, detail)`:
    - `("valid", record, "")`: object read and validated as a `LeaseRecord`.
    - `("malformed", None, "")`: the object's tree has no `lease.json`, or the file
      fails strict validation, so atomic CAS reclaim is safe.
    - `("read-error", None, stderr)`: `git fetch` or a local object read failed;
      callers must retry, because the lease can still be valid.
    """
    present = _git(root, "cat-file", "-e", oid)
    if present.returncode != 0:
        fetched = _git(
            root,
            "fetch",
            "--no-tags",
            "--quiet",
            "--no-write-fetch-head",
            "origin",
            ref,
        )
        if fetched.returncode != 0:
            stderr = fetched.stderr.decode("utf-8", errors="replace").strip()
            return "read-error", None, stderr
    shown = _git(root, "show", f"{oid}:{LEASE_BLOB_NAME}")
    if shown.returncode != 0:
        listed = _git(root, "ls-tree", "--name-only", oid, "--", LEASE_BLOB_NAME)
        if listed.returncode == 0 and not listed.stdout.strip():
            return "malformed", None, ""
        stderr = shown.stderr.decode("utf-8", errors="replace").strip()
        return "read-error", None, stderr
    parsed = _parse_lease(shown.stdout)
    if parsed is None:
        return "malformed", None, ""
    return "valid", parsed, ""


def _create_lease_commit(
    root: Path, record: LeaseRecord, *, renewal: int = 0
) -> str:
    """Create a zero-parent orphan commit containing `lease.json` without mutating the index.

    Raises `StateError` with the Git cause when a local object write fails.
    """

    def write(*args: str, **options: Any) -> str:
        result = _git(root, *args, **options)
        if result.returncode != 0:
            cause = result.stderr.decode("utf-8", errors="replace").strip()
            raise StateError(
                f"local Git could not write the delivery lease object: `git {args[0]}` "
                f"failed: {cause or f'exit {result.returncode}'}",
                f"repair the Git error in {root}, then run `./adlc merge {record.slug}` again; "
                "the saved approval remains",
            )
        return result.stdout.decode("utf-8", errors="replace").strip()

    payload = (json.dumps(record.to_payload(), sort_keys=True) + "\n").encode()
    blob_oid = write("hash-object", "-w", "--stdin", input_bytes=payload)
    tree_input = f"100644 blob {blob_oid}\t{LEASE_BLOB_NAME}\n".encode()
    tree_oid = write("mktree", input_bytes=tree_input)
    return write(
        "commit-tree",
        tree_oid,
        "-m",
        f"adlc: delivery lease {record.slug} on {record.target} (renewal {renewal})",
        extra_env=_COMMIT_ENV,
    )


def _push_ref(
    root: Path, ref: str, source_oid: str, expected_oid: str
) -> tuple[bool, str, str]:
    """Push only `ref` when it equals `expected_oid`; return `(ok, status, detail)`.

    `status` is Git's own `[rejected] (…)` or `[remote rejected] (…)` for the ref, and
    is empty when `origin` gave no answer. Free error text is never evidence of a
    refusal, because it repeats branch names, host names, and URLs.
    """
    pushed = _git(
        root,
        "push",
        "--quiet",
        "--porcelain",
        "--no-follow-tags",
        f"--force-with-lease={ref}:{expected_oid}",
        "origin",
        f"{source_oid}:{ref}",
    )
    if pushed.returncode == 0:
        return True, "", ""
    status = ""
    for line in pushed.stdout.decode("utf-8", errors="replace").splitlines():
        fields = line.split("\t")
        if len(fields) == 3 and fields[0] == "!" and fields[1].endswith(f":{ref}"):
            status = fields[2]
    stderr = pushed.stderr.decode("utf-8", errors="replace").strip()
    return False, status, " ".join(filter(None, (status, stderr)))


def _cas_push(
    root: Path, ref: str, commit_oid: str, expected_oid: str
) -> tuple[str, str, str]:
    """Atomically create or replace `ref` on `origin` when it equals `expected_oid`.

    Returns `(outcome, detail, observed_oid)` where `outcome` is one of:
    - `"ok"`: CAS push succeeded (`observed_oid == commit_oid`).
    - `"cas-conflict"`: remote ref did not equal `expected_oid` (lost race).
    - `"policy-refused"`: `origin` itself rejected writing `ref`.
    - `"write-denied"`: `origin` denies this caller every write; a retry cannot succeed.
    - `"transport-error"`: any other failure; a later attempt can succeed.
    """
    ok, status, detail = _push_ref(root, ref, commit_oid, expected_oid)
    if ok:
        return "ok", "", commit_oid
    if status.startswith("[rejected]"):
        return "cas-conflict", detail, ""
    probe_ok, probe_oid, _ = _probe_remote(root, ref)
    if probe_ok and probe_oid == commit_oid:
        return "ok", "", commit_oid
    if probe_ok and probe_oid != expected_oid:
        return "cas-conflict", detail, probe_oid
    if status.startswith("[remote rejected]") and any(
        reason in status.lower() for reason in _POLICY_REASONS
    ):
        return "policy-refused", detail, probe_oid
    if not status and _WRITE_DENIED.search(detail):
        return "write-denied", detail, probe_oid
    return "transport-error", detail, probe_oid


def _cas_delete(root: Path, ref: str, held_oid: str) -> tuple[bool, str]:
    """Atomically delete `ref` on `origin` only if it still equals `held_oid`."""
    ok, status, detail = _push_ref(root, ref, "", held_oid)
    return ok, "" if status.startswith("[rejected]") else detail


def _new_record(
    *,
    target_ref: str,
    lease_id: str,
    slug: str,
    host: str,
    acquired_at: str,
    ttl_seconds: float,
) -> LeaseRecord:
    now = clock.utc_now()
    renewed_at = _format_utc(now)
    expires_utc = _ceil_utc(now + timedelta(seconds=ttl_seconds))
    return LeaseRecord(
        version=1,
        target=target_ref,
        lease_id=lease_id,
        slug=slug,
        host=host,
        pid=os.getpid(),
        acquired_at=acquired_at,
        renewed_at=renewed_at,
        ttl_seconds=float(ttl_seconds),
        expires_at=_format_utc(expires_utc),
        expires_at_utc=expires_utc,
    )


class LeaseHandle:
    """Active or fail-open remote delivery lease owned by one delivery invocation."""

    def __init__(
        self,
        *,
        root: Path,
        slug: str,
        target_ref: str,
        ref: str,
        active: bool = False,
        fail_open: bool = False,
        lease_id: str = "",
        host: str = "",
        acquired_at: str = "",
        held_oid: str = "",
        expires_at_utc: datetime | None = None,
        expires_at_mono: float = 0.0,
        ttl_seconds: float = LEASE_TTL_SECONDS,
        heartbeat_interval: float = HEARTBEAT_INTERVAL_SECONDS,
    ) -> None:
        self._root = root
        self.slug = slug
        self.target_ref = target_ref
        self.ref = ref
        self._active = active
        self.fail_open = fail_open
        self.lease_id = lease_id
        self._host = host
        self._acquired_at = acquired_at
        self._held_oid = held_oid
        self._expires_at_utc = expires_at_utc
        self._expires_at_mono = expires_at_mono
        self._ttl_seconds = ttl_seconds
        self._heartbeat_interval = heartbeat_interval
        self._lost = False
        self._closed = False
        self.renewals = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active and not self._lost and not self._closed

    @property
    def lost(self) -> bool:
        with self._lock:
            return self._lost

    @property
    def held_oid(self) -> str:
        with self._lock:
            return self._held_oid

    def start_heartbeat(self) -> None:
        """Start the background daemon renewal thread when this handle actively holds a lease."""
        if not self._active or self._heartbeat_interval <= 0:
            return
        thread = threading.Thread(
            target=self._heartbeat_loop,
            name=f"adlc-delivery-lease-{self.slug}",
            daemon=True,
        )
        self._thread = thread
        thread.start()

    def _renew_locked(self) -> tuple[str, str]:
        """Renew the held lease via CAS while `self._lock` is held."""
        if self._closed or self._lost or not self._active or not self._held_oid:
            return "cas-conflict", "lease is no longer active"
        mono_before = time.monotonic()
        record = _new_record(
            target_ref=self.target_ref,
            lease_id=self.lease_id,
            slug=self.slug,
            host=self._host,
            acquired_at=self._acquired_at,
            ttl_seconds=self._ttl_seconds,
        )
        try:
            commit_oid = _create_lease_commit(
                self._root, record, renewal=self.renewals + 1
            )
        except StateError as error:
            return "transport-error", str(error)
        outcome, detail, _ = _cas_push(
            self._root, self.ref, commit_oid, self._held_oid
        )
        if outcome == "ok":
            self._held_oid = commit_oid
            self._expires_at_utc = record.expires_at_utc
            self._expires_at_mono = mono_before + self._ttl_seconds
            self.renewals += 1
            return "ok", ""
        if outcome == "cas-conflict":
            self._lost = True
            return "cas-conflict", detail
        return outcome, detail

    def _heartbeat_loop(self) -> None:
        while not self._stop.wait(self._heartbeat_interval):
            with self._lock:
                if self._closed or self._lost or not self._active:
                    return
                outcome, detail = self._renew_locked()
            if outcome == "cas-conflict":
                print(
                    f"adlc: remote delivery lease on {self.target_ref} was lost during heartbeat; push will be fenced",
                    file=sys.stderr,
                    flush=True,
                )
                return
            if outcome != "ok":
                print(
                    f"adlc: remote delivery lease heartbeat warning on {self.target_ref}: {detail}",
                    file=sys.stderr,
                    flush=True,
                )

    def verify_owned(self) -> bool:
        """Atomically verify and refresh ownership right before pushing the target branch.

        Returns `True` when this caller may safely push `origin/<target>` (including
        fail-open handles) and `False` when ownership was lost or expired.
        """
        if self.fail_open:
            return True
        with self._lock:
            if self._closed or self._lost or not self._active or not self._held_oid:
                return False
            outcome, detail = self._renew_locked()
            if outcome == "ok":
                return True
            if outcome == "cas-conflict":
                return False
            expired = time.monotonic() >= self._expires_at_mono or (
                self._expires_at_utc is not None
                and clock.utc_now() >= self._expires_at_utc
            )
            if expired:
                self._lost = True
                print(
                    f"adlc: remote delivery lease on {self.target_ref} expired before push ({detail}); push will be fenced",
                    file=sys.stderr,
                    flush=True,
                )
                return False
        print(
            f"adlc: remote delivery lease pre-push check warning on {self.target_ref}: {detail}",
            file=sys.stderr,
            flush=True,
        )
        return True

    def release(self) -> None:
        """Stop heartbeat renewal and delete only this holder's remote lease via CAS."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=min(5.0, float(GIT_TIMEOUT_SECONDS)))
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if not self._active or self._lost or not self._held_oid:
                self._active = False
                return
            held_oid = self._held_oid
            self._active = False
        deleted, error = _cas_delete(self._root, self.ref, held_oid)
        if not deleted and error:
            print(
                f"adlc: remote delivery lease cleanup warning on {self.target_ref}: {error}",
                file=sys.stderr,
                flush=True,
            )


def _describe_holder(record: LeaseRecord | None, oid: str) -> str:
    if record is None:
        return f"unreadable remote lease ({oid[:12]})"
    expires = _display_toronto(record.expires_at_utc)
    return f"{record.slug} on {record.host} (expires {expires})"


def _observe(root: Path, ref: str) -> tuple[str, str, str]:
    """Read the remote lease once as `(status, detail, oid)`.

    - `"free"`: no lease, or an expired or malformed one at `oid` to replace via CAS.
    - `"busy"`: `detail` names the holder, or the transient failure to retry.
    """
    probe_ok, oid, error = _probe_remote(root, ref)
    if not probe_ok:
        return "busy", f"origin unreachable ({error or 'ls-remote failed'})", ""
    if not oid:
        return "free", "", ""
    read_status, record, error = _read_remote_lease(root, ref, oid)
    if read_status == "read-error":
        return "busy", f"remote lease read retry ({error or 'read failed'})", oid
    if record is not None and clock.utc_now() < record.expires_at_utc:
        return "busy", _describe_holder(record, oid), oid
    return "free", "", oid


def _try_acquire(
    root: Path, slug: str, target_ref: str
) -> tuple[LeaseHandle | None, str]:
    """Try the lease once without waiting; return `(None, blocker)` when refused.

    Raises `StateError` when the lease write failed for a cause that no wait removes.
    """
    ref = lease_ref(target_ref)
    status, detail, expected_oid = _observe(root, ref)
    if status == "busy":
        return None, detail
    host = _safe_host()
    ttl = float(LEASE_TTL_SECONDS)
    lease_id = uuid4().hex
    mono_before = time.monotonic()
    record = _new_record(
        target_ref=target_ref,
        lease_id=lease_id,
        slug=slug,
        host=host,
        acquired_at=_format_utc(clock.utc_now()),
        ttl_seconds=ttl,
    )
    commit_oid = _create_lease_commit(root, record)
    outcome, detail, _ = _cas_push(root, ref, commit_oid, expected_oid)
    if outcome == "ok":
        return (
            LeaseHandle(
                root=root,
                slug=slug,
                target_ref=target_ref,
                ref=ref,
                active=True,
                lease_id=lease_id,
                host=host,
                acquired_at=record.acquired_at,
                held_oid=commit_oid,
                expires_at_utc=record.expires_at_utc,
                expires_at_mono=mono_before + ttl,
                ttl_seconds=ttl,
                heartbeat_interval=float(HEARTBEAT_INTERVAL_SECONDS),
            ),
            "",
        )
    if outcome == "write-denied":
        raise StateError(
            f"origin denies this computer write access to the repository: {detail}",
            f"restore the push permission for origin, then run `./adlc merge {slug}` again; "
            "the saved approval remains",
        )
    if outcome != "policy-refused":
        return None, f"{outcome} on origin ({detail or 'push failed'})"
    print(
        f"adlc: remote delivery lease unavailable on origin ({detail or 'remote rejected'}); continuing with local heavy_run only",
        file=sys.stderr,
        flush=True,
    )
    return (
        LeaseHandle(
            root=root, slug=slug, target_ref=target_ref, ref=ref, fail_open=True
        ),
        "",
    )


def _sleep_until(deadline: float) -> None:
    while not heavy_run.stopping():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(_WAIT_SLICE_SECONDS, remaining))


def _wait_until_free(
    root: Path, target_ref: str, holder: str, budget: heavy_run.AdmissionBudget
) -> None:
    """Poll `origin` without the local slot until another attempt can succeed.

    Each read follows a full poll interval, so an `origin` that answers reads but
    fails pushes cannot make the caller take and release the slot continuously.
    """
    ref = lease_ref(target_ref)
    queued_began = time.monotonic()
    began = queued_began if budget.began is None else budget.began
    reported = queued_began - REPORT_SECONDS
    try:
        while True:
            now = time.monotonic()
            if now - reported >= REPORT_SECONDS:
                print(
                    f"adlc: waiting without the local test slot for the remote delivery lease on {target_ref}: {holder}; waiter age {round(now - began)} s",
                    file=sys.stderr,
                    flush=True,
                )
                reported = now
            _sleep_until(min(now + POLL_INTERVAL_SECONDS, began + ACQUISITION_SECONDS))
            now = time.monotonic()
            waited = heavy_run.Waited(
                round(budget.queued_seconds + now - queued_began), holder
            )
            if heavy_run.stopping():
                raise heavy_run.AcquisitionStopped(waited)
            if now - began >= ACQUISITION_SECONDS:
                raise heavy_run.AcquisitionExpired(waited)
            status, detail, _ = _observe(root, ref)
            if status != "busy":
                return
            holder = detail
    finally:
        budget.queued_seconds += time.monotonic() - queued_began


@contextmanager
def held(
    root: Path,
    slug: str,
    target_ref: str,
    *,
    budget: heavy_run.AdmissionBudget | None = None,
) -> Iterator[LeaseHandle]:
    """Admit one merge: hold the local `heavy_run` slot and the target's remote lease.

    The outer signal guard ends the process only after the lease and then the slot
    are released.
    """
    budget = budget or heavy_run.AdmissionBudget()
    received: list[int] = []
    try:
        with heavy_run.forwarding_signals() as received:
            while True:
                with heavy_run.held("./adlc merge", slug, budget=budget) as waited:
                    heavy_run.report_step(f"acquiring the delivery lease for {target_ref}")
                    budget.registration = waited.registration
                    handle, holder = _try_acquire(root, slug, target_ref)
                    if handle is not None:
                        handle.start_heartbeat()
                        try:
                            if heavy_run.stopping():
                                raise heavy_run.AcquisitionStopped(waited)
                            if (
                                budget.began is not None
                                and time.monotonic() - budget.began
                                >= ACQUISITION_SECONDS
                            ):
                                waited.holder = (
                                    f"remote delivery lease on {target_ref}, "
                                    "taken after the deadline"
                                )
                                raise heavy_run.AcquisitionExpired(waited)
                            yield handle
                        finally:
                            handle.release()
                        return
                _wait_until_free(root, target_ref, holder, budget)
    finally:
        heavy_run.end_by(received)
