"""Exclude release activation from commands, including nested and direct entry."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import shlex
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import TextIO


class RuntimeChanged(RuntimeError):
    """Unwind command and record locks before entering the selected runtime."""

    def __init__(self, root: Path, *, use_lock_pin: bool | None = None) -> None:
        self.root = root
        self.use_lock_pin = (
            bool(_LOCK_PIN.get(_key(root)))
            if use_lock_pin is None
            else use_lock_pin
        )


def entered_with_lock_pin(root: Path) -> bool:
    """Whether this command entered under an explicit `--use-lock-pin` digest."""
    return bool(_LOCK_PIN.get(_key(root)))


# Nested entry in one thread shares an open file description, not a second flock.
_HELD: dict[tuple[int, Path], TextIO] = {}
_LOCK_PIN: dict[tuple[int, Path], str] = {}
_SWITCHING: set[tuple[int, Path]] = set()


def _key(root: Path) -> tuple[int, Path]:
    return threading.get_ident(), root.resolve()


def _open(root: Path) -> TextIO:
    from adlc import install

    path = install._validate_destination(root, root / ".adlc/local/runtime.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.open("a+")


def _current(root: Path) -> bool:
    """A cached executable must still be the materialized/leased executable."""
    # Explicit source/uvx installs participate in exclusion but intentionally
    # run their selected package, for example the supported two-step upgrade.
    if "/adlc/envs/" not in str(Path(sys.prefix)):
        return True
    try:
        digest = _LOCK_PIN.get(_key(root))
        if digest:
            return (
                hashlib.sha256((root / ".adlc/lock").read_bytes()).hexdigest() == digest
            )
        from adlc import install

        # The wrapper starts an explicit `ADLC_BIN` before it reads the
        # checkout, so the cached release that the variable names is the
        # caller's selection (AD-637). A process that it does not name, such
        # as a hook started through the local launcher, takes the checks below.
        explicit = os.environ.get("ADLC_BIN", "")
        if explicit and install._launcher_pin(Path(explicit)) == Path(sys.prefix).name:
            return True
        state_path = root / ".adlc/local/state.json"
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        override = state.get("adlc_bin")
        if override:
            selected = install._launcher_pin(Path(override))
            # An opaque override stays authoritative while its assignment is
            # held; activation stages rather than replacing an unknown target.
            return not selected or selected == Path(sys.prefix).name
        active = state.get("active_pin")
        if active:
            return active == Path(sys.prefix).name
        launcher = (root / ".adlc/local/bin/adlc").read_text()
        return str(Path(sys.prefix) / "bin/python") in shlex.split(launcher)
    except (OSError, ValueError, AttributeError):
        return False


@contextlib.contextmanager
def command(
    root: Path, *, lock_digest: str = "", arguments: list[str] | None = None
) -> Iterator[None]:
    """Hold shared ownership before command logic and all driver/record locks."""
    key = _key(root)
    if key in _HELD or not (root / ".adlc/lock").is_file():
        yield
        return
    with _open(root) as stream:
        fcntl.flock(stream, fcntl.LOCK_SH)
        _HELD[key] = stream
        if lock_digest:
            _LOCK_PIN[key] = lock_digest
        args = arguments or []
        if args[:1] in (["sync"], ["upgrade"], ["init"], ["merge"]) or args[:2] in (
            ["worktree", "setup"],
            ["orca", "plan"],
            ["orca", "launch"],
        ):
            _SWITCHING.add(key)
        try:
            if args[:1] != ["init"] and not _current(root):
                raise RuntimeChanged(root)
            yield
        finally:
            _HELD.pop(key, None)
            _LOCK_PIN.pop(key, None)
            _SWITCHING.discard(key)
            fcntl.flock(stream, fcntl.LOCK_UN)


@contextlib.contextmanager
def suspended(root: Path, *, revalidate: bool = True) -> Iterator[None]:
    """Release this caller's shared side before an activation or child sync."""
    key = _key(root)
    stream = _HELD.pop(key, None)
    if stream is not None:
        fcntl.flock(stream, fcntl.LOCK_UN)
    try:
        yield
    finally:
        if stream is not None:
            fcntl.flock(stream, fcntl.LOCK_SH)
            _HELD[key] = stream
            if revalidate and not _current(root):
                raise RuntimeChanged(root)


@contextlib.contextmanager
def activation(root: Path) -> Iterator[bool]:
    """Try exclusive ownership without waiting on another command's shared side."""
    if _key(root) in _HELD and _key(root) not in _SWITCHING:
        yield False
        return
    with suspended(root):
        with _open(root) as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)


def reenter(root: Path, arguments: list[str]) -> None:
    """Called after locks unwind, so bootstrap's child sync has no parent lock."""
    env = dict(os.environ)
    env.pop("ADLC_BIN", None)
    executable = str(root / "adlc")
    os.execve(executable, [executable, *arguments], env)
