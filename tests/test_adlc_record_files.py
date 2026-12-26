"""Cleanup keeps uncommitted work and a held lock.

A reader that does not take the record lock sees a whole record file while
another process writes it.
"""

from __future__ import annotations

import fcntl
import io
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from _lifecycle_double import lead_session, move_lead

from adlc import record_files, state, timeline, verify


@pytest.fixture
def repo(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> Path:
    clone_repository(git_template, tmp_path)
    (tmp_path / ".gitignore").write_text(".adlc.lock\n.adlc-locks/\n.DS_Store\n")
    return tmp_path


def closed(root: Path) -> tuple[Path, Path]:
    source = root / "docs/features/demo"
    destination = root / "docs/features/archive/demo"
    destination.mkdir(parents=True)
    (destination / "adlc.yml").write_text("status: closed\n")
    source.mkdir()
    return source, destination


@pytest.mark.parametrize("remnant", ["user-file", "busy-lock"])
def test_cleanup_keeps_files_it_cannot_remove(repo: Path, remnant: str) -> None:
    source, destination = closed(repo)
    if remnant == "user-file":
        (source / "notes.md").write_text("Uncommitted work\n")
    if remnant == "busy-lock":
        with (source / ".adlc.lock").open("w") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert record_files.cleanup(repo) == 1
    else:
        assert record_files.cleanup(repo) == 1
    assert source.exists()
    assert (destination / "adlc.yml").is_file()


def _read_at_each_write(
    monkeypatch: pytest.MonkeyPatch, paths: tuple[Path, ...]
) -> dict[Path, list[str | None]]:
    """Read each path, as a reader without the lock does, at each opened write.

    The read follows the open, so it sees what a write in place shows after
    its truncation and before its data.
    """
    seen: dict[Path, list[str | None]] = {path: [] for path in paths}
    original = io.open

    def opened(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        stream = original(file, mode, *args, **kwargs)
        if set(mode) & set("wax+"):
            for path in paths:
                seen[path].append(path.read_text("utf-8") if path.exists() else None)
        return stream

    monkeypatch.setattr(io, "open", opened)
    return seen


def test_a_reader_sees_a_whole_record_while_the_state_writer_saves(
    tmp_path: Path,
    prepared_feature: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clone_repository(prepared_feature, tmp_path)
    lead_session(monkeypatch)
    move_lead(tmp_path)
    ws = state.load(tmp_path, "demo")
    record, report = ws.path, ws.directory / timeline.TIMELINE_FILE
    before = {path: path.read_text("utf-8") for path in (record, report)}
    seen = _read_at_each_write(monkeypatch, (record, report))
    state.save(ws)
    monkeypatch.undo()
    for path in (record, report):
        assert seen[path], f"the save opened no file to write {path.name}"
        assert set(seen[path]) <= {before[path], path.read_text("utf-8")}, path.name
    assert state.load(tmp_path, "demo").state == ws.state


def test_a_reader_sees_whole_verification_evidence_while_it_is_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "verification.yml"
    old, new = "runs:\n- seq: 1\n", "runs:\n- seq: 1\n- seq: 2\n"
    path.write_text(old, encoding="utf-8")
    seen = _read_at_each_write(monkeypatch, (path,))
    verify._save_records(path, [], text=new)
    monkeypatch.undo()
    assert seen[path], "the save opened no file to write verification.yml"
    assert set(seen[path]) <= {old, new}
