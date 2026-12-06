"""Remove local record metadata that Git cannot remove during a pull."""

from __future__ import annotations

import fcntl
from collections.abc import Callable
from pathlib import Path

import yaml

from adlc import archive, workspace


def cleanup(root: Path, *, emit: Callable[[str], None] = print) -> int:
    """Remove unlocked legacy locks and empty remnants of archived workspaces.

    Feature documents, tracked files, symlinks, and busy locks stay untouched.
    An archive record must exist and be closed before its old directory goes.
    """
    tracked = set(archive._tracked_paths(root))
    features = root / workspace.features_dir(root)
    archived = root / workspace.archive_dir(root)
    if features.is_symlink() or archived.is_symlink():
        emit("adlc: cleanup: kept feature paths: symlinked feature directory")
        return 1
    removed_locks = 0
    removed_directories = 0
    problems: list[str] = []
    directories = sorted([*features.glob("*"), *archived.glob("*")])
    for directory in directories:
        if not directory.is_dir() or directory.is_symlink() or directory == archived:
            continue
        path = directory / ".adlc.lock"
        if not path.exists() and not path.is_symlink():
            continue
        if path.is_symlink() or not path.is_file() or path.relative_to(root) in tracked:
            problems.append(
                f"kept {path.relative_to(root)}: not an untracked regular lock"
            )
            continue
        try:
            with path.open("r") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                path.unlink()
                removed_locks += 1
        except BlockingIOError:
            problems.append(f"kept {path.relative_to(root)}: lock is busy")

    for destination in sorted(archived.glob("*")):
        if not destination.is_dir():
            continue
        source = features / destination.name
        if not source.exists() and not source.is_symlink():
            continue
        if source.is_symlink() or not source.is_dir() or destination.is_symlink():
            problems.append(f"kept {source.relative_to(root)}: not a regular directory")
            continue
        record_path = destination / workspace.STATE_FILE
        if record_path.is_symlink() or not record_path.is_file():
            problems.append(f"kept {source.relative_to(root)}: no archived record")
            continue
        try:
            record = workspace.read_yaml(record_path)
        except (OSError, UnicodeError, yaml.YAMLError):
            problems.append(
                f"kept {source.relative_to(root)}: archived record is unreadable"
            )
            continue
        if not isinstance(record, dict) or record.get("status") != "closed":
            problems.append(f"kept {source.relative_to(root)}: archive is not closed")
            continue
        children = list(source.iterdir())
        if any(
            path.name != ".DS_Store"
            or path.is_symlink()
            or not path.is_file()
            or path.relative_to(root) in tracked
            for path in children
        ):
            problems.append(
                f"kept {source.relative_to(root)}: contains files other than Finder metadata"
            )
            continue
        for path in children:
            path.unlink()
        source.rmdir()
        removed_directories += 1
    emit(
        f"adlc: cleanup: removed {removed_locks} legacy locks and {removed_directories} old directories"
    )
    for problem in problems:
        emit(f"adlc: cleanup: {problem}")
    return int(bool(problems))
