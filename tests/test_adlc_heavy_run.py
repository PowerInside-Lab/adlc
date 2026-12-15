"""The machine-wide heavy-run lock never hides a failure or stops another run.

`.agents/skills/adlc/scripts/adlc/heavy_run.py` holds one `flock` for every heavy
test run on a machine. Its wrapper returns its command's exit status, a waiter
that gives up never starts its command or signals the holder, and a pass that
changed while a run waited is not reused. These tests use real processes. The
conftest points every test at a disposable lock directory.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from _repo import PACKAGE_ROOT, SRC_ROOT, write_fixture_test_map
from adlc import heavy_run, verify

SCRIPTS = SRC_ROOT

#: Holds until the file named by its second argument exists (at most 60 s), then
#: records its start and end instants in the file named by its first argument.
_HELD_UNTIL_RELEASED = """\
import os, sys, time
began = time.time()
deadline = began + 60
while not os.path.exists(sys.argv[2]) and time.time() < deadline:
    time.sleep(0.05)
open(sys.argv[1], "w").write(f"{began} {time.time()}")
"""


def _environment() -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": str(SCRIPTS)}


def _wrapper(*command: str) -> subprocess.Popen[str]:
    """`python -m adlc.heavy_run -- <command>` as a process."""
    return subprocess.Popen(
        [sys.executable, "-m", "adlc.heavy_run", "--", *command],
        env=_environment(),
        cwd=PACKAGE_ROOT,
        text=True,
    )


def _holder_history() -> list[dict]:
    path = heavy_run.lock_path().with_name("heavy-run-history.jsonl")
    text = path.read_text(encoding="utf-8")
    assert text.endswith("\n")
    return [json.loads(line) for line in text.splitlines()]


def _poll_holder_record() -> dict[str, object]:
    """AD-673: the holder can be between truncating the file and writing its JSON."""
    try:
        return json.loads(heavy_run.lock_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _wait_for_the_holder_record() -> dict[str, object]:
    """The holder record of a wrapper that has taken the lock; the wrapper writes
    it before it starts its command."""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if record := _poll_holder_record():
            return record
        time.sleep(0.05)
    raise AssertionError("no process took the lock")


def start_holder(tmp_path: Path) -> tuple[subprocess.Popen[str], Path]:
    """A wrapper process that holds the lock until the returned release file
    exists (the command is `held_until_released.py`, so a waiter's line names
    that path).

    No holder keeps the lock for a fixed time: on a loaded machine a waiter can
    reach the lock later than any fixed hold, and would then find it free."""
    script = tmp_path / "held_until_released.py"
    script.write_text(_HELD_UNTIL_RELEASED, encoding="utf-8")
    release = tmp_path / "release"
    process = _wrapper(
        sys.executable, str(script), str(tmp_path / "held"), str(release)
    )
    _wait_for_the_holder_record()
    return process, release


def test_the_wrapper_returns_the_exit_status_of_its_command() -> None:
    owner = _wrapper(sys.executable, "-c", "raise SystemExit(3)")
    assert owner.wait(timeout=60) == 3
    acquisition, release = _holder_history()
    assert acquisition["pid"] == owner.pid
    assert release["ownership_id"] == acquisition["ownership_id"]
    assert release["event"] == "released"


def test_exited_groups_are_retired_before_any_later_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with heavy_run.owned_processes():
        child = heavy_run.start([sys.executable, "-c", "pass"])
        child.wait(timeout=60)
        assert heavy_run.poll_cleanup(child)
        monkeypatch.setattr(
            os, "killpg", lambda *args: pytest.fail("an exited group was signalled")
        )
        heavy_run.stop(child)


@pytest.mark.parametrize("cancel", [False, True])
def test_expired_or_cancelled_wrapper_never_starts_or_signals_the_holder(
    tmp_path: Path, cancel: bool
) -> None:
    holder, release = start_holder(tmp_path)
    marker = tmp_path / "must-not-start"
    script = (
        "import sys; from adlc import heavy_run; "
        + ("" if cancel else "heavy_run.ACQUISITION_SECONDS=0; ")
        + "raise SystemExit(heavy_run.main(sys.argv[1:]))"
    )
    waiter = subprocess.Popen(
        [
            sys.executable,
            "-c",
            script,
            "--",
            sys.executable,
            "-c",
            f"open({str(marker)!r}, 'w').close()",
        ],
        env=_environment(),
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert waiter.stderr is not None
        # The waiter's first line comes once it waits in the queue.
        output = waiter.stderr.readline()
        if cancel:
            waiter.send_signal(signal.SIGTERM)
        waiter.wait(timeout=60)
        output += waiter.stderr.read()
        waiter.stderr.close()
        assert "Traceback" not in output, output
        assert waiter.returncode == (-signal.SIGTERM if cancel else 1)
        assert holder.poll() is None
        assert not marker.exists()
    finally:
        if waiter.poll() is None:
            waiter.kill()
            waiter.wait(timeout=60)
        release.touch()
        holder.wait(timeout=60)


@pytest.fixture
def measured_request(
    tmp_path: Path,
    git_template: Path,
    clone_repository,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path]:
    """Complete real collection, execution, profiles, and ownership records."""
    from adlc import affected, state

    root = tmp_path / "measured"
    clone_repository(git_template, root)
    module = "backend/tests/test_work.py"
    (root / module).parent.mkdir(parents=True)
    (root / module).write_text("def test_work():\n    pass\n")
    import shlex

    (root / ".venv/bin").mkdir(parents=True)
    venv_python = root / ".venv/bin/python"
    venv_python.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8"
    )
    venv_python.chmod(0o755)
    (root / ".gitignore").write_text(
        "__pycache__/\n.pytest_cache/\n.adlc-locks/\n.venv/\n"
    )
    write_fixture_test_map(root)
    monkeypatch.setenv("CASE_WORKERS", "0")
    monkeypatch.setenv("PYTHONPATH", str(SCRIPTS))
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "measured request"], cwd=root, check=True)
    tree = affected.tree_hash(root, "fixture")
    decision = affected.Decision(
        (),
        "measured fixture",
        (module,),
        unit_narrowed=True,
        integration_narrowed=True,
        baseline=state.head(root),
    )
    with heavy_run.held("measure fixture") as waited:
        suites, outcome, checks = verify.run_selected_cases(
            root, "fixture", decision, [], "reach", retain_from="debug"
        )
    assert outcome == "passed"
    report = verify.Report(
        checks,
        state.head(root),
        state.now(),
        [],
        tree_before=tree,
        tree_after=tree,
        scope="debug",
        result=outcome,
        suites=suites,
        machine=verify.machine(),
        admission=waited.evidence(),
    )
    run = verify._record_entry(report, 1)
    data = tmp_path / "measurements.json"
    data.write_text(json.dumps({"root": str(root), "module": module, "run": run}))
    return root, data


@pytest.mark.parametrize("change", ["failure", "unfinished"])
@pytest.mark.parametrize("when", ["before-registration", "while-waiting"])
def test_pending_work_changed_while_waiting_prepares_again(
    measured_request: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    when: str,
) -> None:
    """A failure or an unfinished case recorded while a run waited makes its
    prepared retention stale, so the old pass of that case is not reused."""
    import copy
    from contextlib import contextmanager

    from adlc import affected

    root, payload = measured_request
    data = json.loads(payload.read_text())
    module, original = data["module"], data["run"]
    node = original["suites"]["unit"]["ids"][0]
    path = verify._records_path(root, "fixture")
    verify._save_records(path, [original])
    snapshot: dict[str, str | None] = {}
    runs, _ = verify._load_records(path, snapshot=snapshot)
    latest = copy.deepcopy(original)
    latest["seq"] = 2
    case = latest["suites"]["unit"]["cases"][node]
    case["origin_run"] = 2
    if change == "failure":
        case["outcome"] = "failed"
    else:
        latest["suites"]["unit"]["cases"] = {}
        latest["suites"]["unit"]["unfinished"] = [node]

    def update() -> None:
        verify._save_records(path, [original, latest])

    admitted = []

    @contextmanager
    def admission(*args, **kwargs):
        admitted.append(True)
        if when == "while-waiting":
            update()
        yield heavy_run.Waited(1, "holder", registration=7)

    monkeypatch.setattr(heavy_run, "held", admission)
    if when == "before-registration":
        update()
    decision = affected.Decision(
        (),
        "measured fixture",
        (module,),
        unit_narrowed=True,
        integration_narrowed=True,
        baseline=original["head"],
    )

    def start() -> None:
        with verify._prepared_lock(
            root,
            "fixture",
            "ready",
            decision,
            runs,
            "reach",
            budget=heavy_run.AdmissionBudget(),
            retain_from="debug",
            cases={"unit": [module]},
            records_snapshot=snapshot,
        ):
            pytest.fail("a stale preparation was admitted")

    with pytest.raises(verify.StalePreparation):
        start()
    assert bool(admitted) == (when == "while-waiting")


def test_command_check_after_pytest_never_reports_stale_prior_suite(
    tmp_path: Path,
) -> None:
    """ADLC keep-list item 7 (AD-647): finishing a pytest suite clears its lock
    progress, and a long command check (`browser-e2e`) reports its own current
    progress past `INACTIVITY_SECONDS` without false `blocked by a stale holder`."""
    import threading

    events = tmp_path / "events.jsonl"
    events.write_text("", encoding="utf-8")
    started_flag = tmp_path / "browser-started"
    release_flag = tmp_path / "browser-release"

    with heavy_run.held("./adlc verify --debug", "sample-slug"):
        pytest_check = verify.run_check(
            "tests",
            (sys.executable, "-c", "pass"),
            tmp_path,
            events_path=events,
            suite="integration",
        )
        assert pytest_check.passed
        after_pytest = json.loads(heavy_run.lock_path().read_text(encoding="utf-8"))
        assert "progress" not in after_pytest

        # Control: an active pytest suite past its inactivity limit still reports stale.
        heavy_run.update_progress(
            "integration",
            "tests",
            verify.INACTIVITY_SECONDS + 25,
            "case-1",
            time.monotonic(),
            verify.INACTIVITY_SECONDS,
        )
        with heavy_run.lock_path().open("r", encoding="utf-8") as reader:
            stale_desc = heavy_run._holder_record(reader)
        assert "blocked by a stale holder: integration/tests" in stale_desc

        # Subsequent command check (`events_path=None`) replaces and clears progress.
        observed: list[dict[str, object]] = []

        def watch() -> None:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not started_flag.exists():
                time.sleep(0.02)
            while time.monotonic() < deadline:
                record = _poll_holder_record()
                prog = record.get("progress")
                if isinstance(prog, dict) and prog.get("operation") == "browser-e2e":
                    observed.append(record)
                    break
                time.sleep(0.02)
            release_flag.touch()

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        cmd_script = (
            "import pathlib, sys, time; "
            f"pathlib.Path({str(started_flag)!r}).touch(); "
            "print('running e2e', flush=True); "
            f"deadline = time.time() + 30\n"
            f"while not pathlib.Path({str(release_flag)!r}).exists() and time.time() < deadline:\n"
            "    time.sleep(0.02)\n"
        )
        browser_check = verify.run_check(
            "browser-e2e",
            (sys.executable, "-c", cmd_script),
            tmp_path,
        )
        watcher.join(timeout=30)
        assert browser_check.passed
        assert observed, "browser-e2e never published progress"
        aged_record = dict(observed[0])
        aged_progress = dict(aged_record["progress"])  # type: ignore[arg-type]
        aged_progress["age_seconds"] = verify.INACTIVITY_SECONDS + 120
        aged_record["progress"] = aged_progress
        desc = heavy_run._describe(aged_record)
        assert "progress current: browser-e2e" in desc
        assert "blocked by a stale holder" not in desc
        assert "integration/tests" not in desc

        after_browser = json.loads(heavy_run.lock_path().read_text(encoding="utf-8"))
        assert "progress" not in after_browser


def test_a_renamed_machine_keeps_holder_progress_visible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 7 (AD-652): macOS renamed the machine, and waiting
    runs read no progress for a live holder on the same machine."""
    monkeypatch.setattr("platform.node", lambda: "MacBookPro")
    with heavy_run.held("./adlc verify --debug", "sample-slug"):
        heavy_run.update_progress(
            "integration",
            "tests",
            5,
            "case-1",
            time.monotonic(),
            verify.INACTIVITY_SECONDS,
        )
        monkeypatch.setattr("platform.node", lambda: "DI-MacBookPro.local")
        with heavy_run.lock_path().open("r", encoding="utf-8") as reader:
            description = heavy_run._holder_record(reader)
    assert "progress current: integration/tests" in description
