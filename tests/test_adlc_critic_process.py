"""A process that may still run is never counted as exited."""

from __future__ import annotations

import os

import pytest

from adlc import critic_process, heavy_run, worker_observation

#: `ps` start texts: a process as an older release saved it, the same process in
#: UTC, and other processes that received its number.
SAVED_START = "Tue Dec 15 10:00:00 2026"
SAVED_UTC = "Tue Dec 15 15:00:00 2026 UTC"
FIFTEEN_MINUTES_LATER_UTC = "Tue Dec 15 15:15:00 2026 UTC"
ANOTHER_UTC = "Tue Dec 15 15:07:11 2026 UTC"


def test_all_ps_captures_are_independent_of_caller_timezone_and_locale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Item 5 (AD-685): every ADLC `ps` capture prints the same UTC
    start time regardless of caller `TZ` or locale, and `start_matches` treats
    two distinct UTC starts as different processes while holding legacy or
    unreadable observations as unresolved."""
    pid = os.getpid()
    captured: list[tuple[str, str | None, str, str | None]] = []
    for tz, locale in (
        ("America/Toronto", "C"),
        ("Asia/Tokyo", "fr_FR.UTF-8"),
    ):
        monkeypatch.setenv("TZ", tz)
        monkeypatch.setenv("LC_ALL", locale)
        processes = worker_observation._processes()
        assert processes is not None and pid in processes
        captured.append(
            (
                processes[pid][1],
                heavy_run._process_start(pid),
                critic_process.started(pid),
            )
        )
    toronto, tokyo = captured
    assert len(set(toronto)) == 1
    assert toronto == tokyo
    assert toronto[0].endswith(" UTC")

    assert worker_observation.start_matches(SAVED_UTC, SAVED_UTC) is True
    assert worker_observation.start_matches(SAVED_UTC, FIFTEEN_MINUTES_LATER_UTC) is False
    assert worker_observation.start_matches(SAVED_START, SAVED_UTC) is None
    assert worker_observation.start_matches(SAVED_START, ANOTHER_UTC) is False
    assert worker_observation.start_matches("", "") is None
    assert worker_observation.start_matches(SAVED_UTC, "") is None


def test_remember_children_handles_a_legacy_to_utc_shift() -> None:
    """ADLC item 5 (AD-685): `remember_children` tracks descendants without
    duplicating entries across a legacy-to-UTC shift, and skips a reassigned
    parent."""
    children = [{"pid": 401, "started": "Tue Dec 15 10:01:00 2026"}]
    processes = {
        400: (1, SAVED_UTC, "codex"),
        401: (400, "Tue Dec 15 15:01:00 2026 UTC", "python existing.py"),
        402: (400, "Tue Dec 15 15:02:00 2026 UTC", "python new.py"),
    }
    worker_observation.remember_children(400, SAVED_START, children, processes)
    assert [c["pid"] for c in children] == [401, 402]

    # Control: a reassigned parent number adopts no descendants.
    processes[400] = (1, ANOTHER_UTC, "other")
    reassigned: list[dict[str, object]] = []
    worker_observation.remember_children(400, SAVED_START, reassigned, processes)
    assert reassigned == []
