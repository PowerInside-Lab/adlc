"""Shared repository runtime state for persistent non-operator delivery holds.

A wave or delivery manager attaches a delivery hold so a closed feature pauses
before `./adlc merge` without creating an operator approval wait or editing
tracked workspace files. Storing one JSON record per feature under
`<git_common_dir>/adlc/delivery-hold/` makes the hold visible across the
primary checkout and every linked worktree while leaving `adlc.yml`, Git
status, and Lead writer ownership untouched.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from adlc import git_common_dir, linear, observations, state, workspace
from adlc.state import StateError

HOLD_VERSION = 1
_HOLD_KEYS = frozenset({"version", "slug", "active", "since", "reason"})


def _validate_slug(slug: str) -> None:
    problems = workspace.slug_problems(slug)
    if problems:
        raise StateError(problems[0], "use a valid kebab-case feature slug")


def _common_dir(root: Path, *, required: bool) -> Path | None:
    try:
        return git_common_dir(root, os.environ)
    except (OSError, subprocess.SubprocessError) as error:
        if (
            required
            or (root / ".git").exists()
            or os.environ.get("GIT_DIR")
            or os.environ.get("GIT_COMMON_DIR")
        ):
            raise StateError(
                f"cannot resolve the Git common directory for delivery-hold: {error}",
                "run the command inside a healthy Git checkout of the repository",
            ) from None
        return None


def hold_path(root: Path, slug: str) -> Path:
    """Path to `slug`'s shared delivery-hold record under `<git_common_dir>/adlc/`."""
    _validate_slug(slug)
    common = _common_dir(root, required=True)
    assert common is not None
    return common / "adlc" / "delivery-hold" / f"{slug}.json"


@contextmanager
def _hold_lock(path: Path) -> Iterator[None]:
    """Serialize concurrent set and release writes on one feature's hold file."""
    lock = path.with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+", encoding="utf-8") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _parse(path: Path, slug: str) -> dict[str, Any]:
    """Read and validate one hold record; fail closed on unreadable or malformed data."""
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except FileNotFoundError:
        raise
    except (OSError, ValueError) as error:
        raise StateError(
            f"delivery hold record {path} is unreadable: {error}",
            f"inspect {path} or clear it with `./adlc delivery-hold {slug} --release`",
        ) from None
    if (
        not isinstance(data, dict)
        or set(data) != _HOLD_KEYS
        or type(data["version"]) is not int
        or data["version"] != HOLD_VERSION
        or data["slug"] != slug
        or data["active"] is not True
        or not isinstance(data["since"], str)
        or not data["since"].strip()
        or not isinstance(data["reason"], str)
        or "\n" in data["reason"]
        or "\r" in data["reason"]
    ):
        raise StateError(
            f"delivery hold record {path} is malformed",
            f"inspect {path} or clear it with `./adlc delivery-hold {slug} --release`",
        )
    return dict(data)


def read(root: Path, slug: str) -> dict[str, Any] | None:
    """Return the active delivery hold for `slug`, or `None` when inactive.

    An existing corrupt or unreadable hold file raises `StateError` so merge
    and Lead paths fail closed instead of delivering past a damaged hold.
    """
    _validate_slug(slug)
    common = _common_dir(root, required=False)
    if common is None:
        return None
    path = common / "adlc" / "delivery-hold" / f"{slug}.json"
    try:
        if not path.exists():
            return None
        return _parse(path, slug)
    except FileNotFoundError:
        return None


def acquire(
    root: Path,
    slug: str,
    *,
    reason: str = "",
    at: str | None = None,
    reason_option: str = "--reason",
) -> tuple[dict[str, Any], bool]:
    """Persist an active delivery hold for `slug`.

    Returns `(record, changed)`. Repeating an active hold with the same reason
    is idempotent and keeps the original `since` timestamp. Updating the reason
    preserves `since` and atomically replaces the file.
    """
    path = hold_path(root, slug)
    cleaned = observations.one_line(reason)
    if cleaned:
        linear.refuse_secret_shaped(cleaned, reason_option)
    with _hold_lock(path):
        since = at or state.now()
        if path.exists():
            existing = _parse(path, slug)
            if not cleaned or existing["reason"] == cleaned:
                return existing, False
            since = existing["since"]
        record: dict[str, Any] = {
            "version": HOLD_VERSION,
            "slug": slug,
            "active": True,
            "since": since,
            "reason": cleaned,
        }
        serialized = json.dumps(record, indent=2) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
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
            temporary = None
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)
        return record, True


def release(root: Path, slug: str) -> bool:
    """Clear `slug`'s delivery hold, returning `True` when a hold file existed."""
    path = hold_path(root, slug)
    with _hold_lock(path):
        if not path.exists():
            return False
        path.unlink(missing_ok=True)
        return True


def format_pending_action(hold: Mapping[str, Any]) -> str:
    """Single-line Lead `pending_action` text for an active delivery hold."""
    reason = observations.one_line(str(hold.get("reason") or ""))
    return f"delivery held ({reason})" if reason else "delivery held"


def format_problem(slug: str, hold: Mapping[str, Any]) -> str:
    """Refusal problem line when target-pushing delivery meets an active hold."""
    reason = observations.one_line(str(hold.get("reason") or ""))
    suffix = f" ({reason})" if reason else ""
    return (
        f"delivery is held by the delivery manager{suffix}; wait for its "
        "release — do not release a hold this session did not attach "
        f"(`./adlc delivery-hold {slug} --status`)"
    )
