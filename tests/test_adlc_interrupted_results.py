"""Real interrupted verification retains only completed, equivalent outcomes."""

from __future__ import annotations

import copy
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from _lifecycle_double import LEAD_CALLER
from test_adlc_case_results import (
    SLUG,
    _proof_workspace,
    _write_module,
    commit_all,
    debug,
    entries,
    executed,
    retained,
    wait_rows,
)
from test_adlc_case_results import case_git as case_git
from test_adlc_case_results import case_repository as case_repository
from test_adlc_case_results import debug_workspace as debug_workspace

from adlc import heavy_run, state, verify
from adlc.state import Workspace


def _await_fixture(predicate: Callable[[], Any], owner: subprocess.Popen[Any]) -> Any:
    deadline = time.monotonic() + 60
    while True:
        found = predicate()
        if found:
            return found
        assert owner.poll() is None, "the fixture runner exited before its barrier"
        assert time.monotonic() < deadline, "the fixture barrier was not reached"
        time.sleep(0.02)


def _start_debug_fixture(
    ws: Workspace, directory: Path, arguments: list[str], *, setup: str = ""
) -> subprocess.Popen[Any]:
    directory.mkdir(exist_ok=True)
    environment = {
        **os.environ,
        "TMPDIR": str(directory),
        "VENV_BIN": str(Path(sys.executable).parent),
    }
    environment.pop(verify.RECORDED_RUN_VARIABLE, None)
    environment[heavy_run.DIRECTORY_VARIABLE] = str(directory / "locks")
    environment.pop(heavy_run.HOLDER_VARIABLE, None)
    with (directory / "output").open("w") as output:
        return subprocess.Popen(
            [
                sys.executable,
                "-c",
                LEAD_CALLER
                + "import sys; from pathlib import Path; from adlc import control; "
                + (setup + "; " if setup else "")
                + "raise SystemExit(control.main(['verify','demo','--debug',*sys.argv[2:]],root=Path(sys.argv[1])))",
                str(ws.root),
                *arguments,
            ],
            env=environment,
            stdout=output,
            stderr=subprocess.STDOUT,
        )


def _fixture_events(directory: Path) -> dict[str, Any]:
    for request_path in directory.glob("adlc-cases-*/request.json"):
        try:
            request = json.loads(request_path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            continue
        if not request["collect"]:
            return verify.read_pytest_case_events(
                Path(request["events"]), request["ids"]
            )
    return {}


def _finish_fixture(owner: subprocess.Popen[Any]) -> None:
    if owner.poll() is None:
        owner.terminate()
        owner.wait(timeout=90)


def _interruption_module(ws: Workspace, directory: Path, *, fails: bool = False) -> str:
    module = "backend/tests/test_interruption.py"
    _write_module(
        ws.root,
        module,
        "import time\nfrom pathlib import Path\n"
        f"def test_completed():\n    assert {not fails}\n"
        "def test_interrupted():\n"
        f"    while not Path({str(directory / 'release')!r}).exists():\n"
        "        time.sleep(0.02)\n",
    )
    commit_all(ws.root)
    return module


def _interrupt_fixture(
    ws: Workspace, directory: Path, arguments: list[str], number: int
) -> dict[str, Any]:
    owner = _start_debug_fixture(ws, directory, arguments)
    try:
        _await_fixture(
            lambda: (
                (events := _fixture_events(directory))
                and len(events["cases"]) == 1
                and len(events["started"]) == 2
            ),
            owner,
        )
        owner.send_signal(number)
        owner.wait(timeout=90)
        assert owner.returncode == -number, (directory / "output").read_text()
    finally:
        _finish_fixture(owner)
    [entry] = entries(ws)
    assert entry["result"] == "incomplete" and not entry["passed"]
    assert entry["tree_before"] == entry["tree_after"] != "unknown"
    assert all(row["ended"] is not None for row in wait_rows(ws))
    return entry


@pytest.mark.parametrize("route", ["derived", "module", "cases", "feature"])
@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_interrupted_routes_record_completed_cases_and_retain_them(
    debug_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    route: str,
    number: int,
) -> None:
    ws = _proof_workspace(debug_workspace, monkeypatch, route)
    directory = tmp_path_factory.mktemp("interrupted-route")
    module = _interruption_module(ws, directory)
    completed, interrupted = module + "::test_completed", module + "::test_interrupted"
    arguments = (
        ["--feature"]
        if route == "feature"
        else (
            []
            if route == "derived"
            else [completed, interrupted] if route == "cases" else [module]
        )
    )
    entry = _interrupt_fixture(ws, directory, arguments, number)
    scope = entry["suites"]["unit"]
    assert set(scope["cases"]) == {completed}
    assert scope["cases"][completed]["outcome"] == "passed"
    assert set(scope["unfinished"]) == {interrupted}
    assert interrupted in scope["pending"]
    assert scope["execution"] == "incomplete"
    assert entry.get("final_result") is None
    if route in ("derived", "feature"):
        assert entry["required_selection_complete"] is False
    origin = scope["cases"][completed]["origin_run"]
    assert scope["cases"][completed]["invocation"] in entry["execution_profiles"]

    (directory / "release").touch()
    assert debug(ws, *arguments) == 0
    retry = entries(ws)[-1]
    assert executed(retry) == [interrupted]
    assert retained(retry) == {completed: True}
    assert retry["suites"]["unit"]["cases"][completed]["origin_run"] == origin
    assert not retry["suites"]["unit"]["pending"]


@pytest.mark.parametrize("change", ["source", "fixture", "profile"])
def test_interrupted_origin_is_not_retained_after_relevant_inputs_change(
    debug_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    change: str,
) -> None:
    ws = debug_workspace
    directory = tmp_path_factory.mktemp("changed-interruption")
    module = _interruption_module(ws, directory)
    (ws.root / "backend/source.py").write_text("VALUE = True\n")
    (ws.root / module).write_text(
        "from backend.source import VALUE\n"
        + (ws.root / module).read_text().replace("assert True", "assert VALUE")
    )
    commit_all(ws.root)
    _interrupt_fixture(ws, directory, [module], signal.SIGTERM)
    if change == "profile":
        monkeypatch.setenv("PYTEST_ADDOPTS", "-p no:cacheprovider")
    elif change == "source":
        (ws.root / "backend/source.py").write_text("VALUE = 1\n")
    else:
        (ws.root / "backend/tests/conftest.py").write_text(
            "import pytest\n@pytest.fixture(autouse=True)\ndef setup_case():\n    yield\n"
        )
    commit_all(ws.root)
    (directory / "release").touch()
    assert debug(ws, module) == 0
    assert retained(entries(ws)[-1]) == {}
    assert set(executed(entries(ws)[-1])) == {
        module + "::test_completed",
        module + "::test_interrupted",
    }


def test_interruption_keeps_a_completed_failure_and_an_unfinished_failed_phase(
    debug_workspace: Workspace, tmp_path_factory: pytest.TempPathFactory
) -> None:
    ws = debug_workspace
    directory = tmp_path_factory.mktemp("failed-interruption")
    module = _interruption_module(ws, directory, fails=True)
    (ws.root / module).write_text(
        "import pytest, time\nfrom pathlib import Path\n"
        "def test_completed():\n    assert False, 'completed failure'\n"
        "@pytest.fixture\ndef unfinished_teardown():\n    yield\n"
        f"    while not Path({str(directory / 'release')!r}).exists():\n        time.sleep(0.02)\n"
        "def test_interrupted(unfinished_teardown):\n    assert False, 'active failure'\n"
    )
    commit_all(ws.root)
    owner = _start_debug_fixture(ws, directory, [module])
    try:
        _await_fixture(
            lambda: (
                (events := _fixture_events(directory))
                and len(events["cases"]) == 1
                and len(events["failures"]) == 2
            ),
            owner,
        )
        owner.send_signal(signal.SIGINT)
        owner.wait(timeout=90)
        assert owner.returncode == -signal.SIGINT
    finally:
        _finish_fixture(owner)
    [entry] = entries(ws)
    scope = entry["suites"]["unit"]
    complete, unfinished = module + "::test_completed", module + "::test_interrupted"
    assert entry["result"] == "incomplete"
    assert scope["cases"][complete]["outcome"] == "failed"
    assert unfinished not in scope["cases"] and unfinished in scope["unfinished"]
    assert scope["failures"][unfinished]["phases"]["call"]["outcome"] == "failed"
    (directory / "release").touch()
    assert debug(ws, module) != 0
    assert retained(entries(ws)[-1]) == {}
    assert set(executed(entries(ws)[-1])) == {complete, unfinished}


@pytest.mark.parametrize("foreign_reason", ["queue", "tests"])
def test_wait_cleanup_closes_only_rows_the_invocation_created(
    debug_workspace: Workspace, foreign_reason: str
) -> None:
    ws = debug_workspace
    foreign = verify._OwnedWaits(ws)
    foreign.open(foreign_reason)
    declined = verify._OwnedWaits(ws)
    declined.open()
    declined.queue(True)
    declined.close()
    declined.queue(False)
    assert all(row["ended"] is None for row in wait_rows(ws))
    foreign.close(foreign_reason)

    owned = verify._OwnedWaits(ws)
    owned.open()
    current = state.load(ws.root, SLUG)
    current.state["execution"].append(
        {
            "seq": state.next_seq(current.state),
            "kind": "human-wait",
            "started": state.now(),
            "ended": None,
            "reason": "question",
        }
    )
    state.save(current)
    human_seq = current.state["execution"][-1]["seq"]
    owned.close()
    current = state.load(ws.root, SLUG)
    assert current.state["execution"][-1]["seq"] == human_seq
    assert current.state["execution"][-1]["ended"] is None
    assert all(row["ended"] is not None for row in wait_rows(ws))


def test_a_queued_signal_records_cancellation_without_touching_the_holder(
    debug_workspace: Workspace, tmp_path_factory: pytest.TempPathFactory
) -> None:
    ws = debug_workspace
    directory = tmp_path_factory.mktemp("queue-interruption")
    module = _interruption_module(ws, directory)
    holder_ready, holder_release = (
        directory / "holder-ready",
        directory / "holder-release",
    )
    environment = {**os.environ, heavy_run.DIRECTORY_VARIABLE: str(directory / "locks")}
    environment.pop(heavy_run.HOLDER_VARIABLE, None)
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys,time; from pathlib import Path; from adlc import heavy_run; "
            "exec(\"with heavy_run.held('fixture holder'):\\n Path(sys.argv[1]).touch()\\n while not Path(sys.argv[2]).exists(): time.sleep(0.02)\")",
            str(holder_ready),
            str(holder_release),
        ],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    owner = None
    try:
        _await_fixture(holder_ready.exists, holder)
        owner = _start_debug_fixture(ws, directory, [module])
        _await_fixture(
            lambda: any(
                row["reason"] == "queue" and row["ended"] is None
                for row in wait_rows(ws)
            ),
            owner,
        )
        owner.send_signal(signal.SIGHUP)
        owner.wait(timeout=90)
        assert owner.returncode == -signal.SIGHUP
        [entry] = entries(ws)
        assert entry["result"] == "incomplete"
        assert entry["admission"]["acquired"] is None
        assert entry["admission"]["registration"] is not None
        assert entry["waited_seconds"] >= 0
        assert entry["checks"][0]["returncode"] is None
        assert not entry["suites"]["unit"]["cases"]
        assert entry["suites"]["unit"]["execution"] == "incomplete"
        assert not _fixture_events(directory)
        assert all(row["ended"] is not None for row in wait_rows(ws))
        assert holder.poll() is None
        record = json.loads((directory / "locks/heavy-run.lock").read_text())
        assert record["pid"] == holder.pid
    finally:
        if owner is not None:
            _finish_fixture(owner)
        holder_release.touch()
        holder.wait(timeout=90)
    assert holder.returncode == 0


def test_a_queued_signal_keeps_collected_and_retained_cases_from_proof_pass(
    debug_workspace: Workspace, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Keep-list item 2 (loss of verification evidence, F1): a module debug run
    stopped while queued for the machine lock retains the `ids`, retained
    `cases`, and `pending` list that `_prove_retained` already collected."""
    ws = debug_workspace
    directory = tmp_path_factory.mktemp("queue-proof-evidence")
    module = "backend/tests/test_queued_proof.py"
    _write_module(
        ws.root,
        module,
        "def test_retained():\n"
        "    assert True\n\n"
        "def test_pending():\n"
        "    assert True\n",
    )
    retained_id = f"{module}::test_retained"
    pending_id = f"{module}::test_pending"
    seed = verify.run_debug_cases(ws, [retained_id])
    assert seed is not None and seed.result == "passed"

    holder_ready, holder_release = (
        directory / "holder-ready",
        directory / "holder-release",
    )
    environment = {**os.environ, heavy_run.DIRECTORY_VARIABLE: str(directory / "locks")}
    environment.pop(heavy_run.HOLDER_VARIABLE, None)
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys,time; from pathlib import Path; from adlc import heavy_run; "
            "exec(\"with heavy_run.held('fixture holder'):\\n Path(sys.argv[1]).touch()\\n while not Path(sys.argv[2]).exists(): time.sleep(0.02)\")",
            str(holder_ready),
            str(holder_release),
        ],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    owner = None
    try:
        _await_fixture(holder_ready.exists, holder)
        owner = _start_debug_fixture(ws, directory, [module])
        _await_fixture(
            lambda: any(
                row["reason"] == "queue" and row["ended"] is None
                for row in wait_rows(ws)
            ),
            owner,
        )
        owner.send_signal(signal.SIGHUP)
        owner.wait(timeout=90)
        assert owner.returncode == -signal.SIGHUP
        latest = entries(ws)[-1]
        assert latest["result"] == "incomplete"
        unit = latest["suites"]["unit"]
        assert unit["collection"] == "complete"
        assert unit["ids"] == [retained_id, pending_id]
        assert retained_id in unit["cases"] and unit["cases"][retained_id]["retained"]
        assert unit["pending"] == [pending_id]
    finally:
        if owner is not None:
            _finish_fixture(owner)
        holder_release.touch()
        holder.wait(timeout=90)
    assert holder.returncode == 0


def test_parallel_cleanup_keeps_the_stop_boundary_and_excludes_another_holder(
    debug_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    ws = debug_workspace
    directory = tmp_path_factory.mktemp("parallel-interruption")
    module = "backend/tests/test_interruption.py"
    # The active workers handle the forwarded signal and finish pytest reports
    # after the stop boundary. A child remains in the same owned group until
    # the test releases it, independently of those reports.
    _write_module(
        ws.root,
        module,
        "import os, signal, subprocess, sys, time\nfrom pathlib import Path\n"
        f"DIRECTORY = Path({str(directory)!r})\n"
        "def test_completed():\n    pass\n"
        "def active(name):\n"
        "    stopped = []\n"
        "    signal.signal(signal.SIGTERM, lambda *args: stopped.append(True))\n"
        "    child = subprocess.Popen([sys.executable, '-c', \"import signal,time,sys; from pathlib import Path; signal.signal(signal.SIGTERM, signal.SIG_IGN); Path(sys.argv[1]).touch(); exec('while not Path(sys.argv[2]).exists(): time.sleep(0.02)')\", str(DIRECTORY / (name + '-child')), str(DIRECTORY / 'release')])\n"
        "    while not (DIRECTORY / (name + '-child')).exists(): time.sleep(0.02)\n"
        "    (DIRECTORY / name).touch()\n"
        "    while not stopped and not (DIRECTORY / 'release').exists(): time.sleep(0.02)\n"
        "def test_active_one():\n    active('one')\n"
        "def test_active_two():\n    active('two')\n"
        "def test_after_stop():\n    pass\n",
    )
    (ws.root / "backend/tests/conftest.py").write_text(
        "import signal\ndef pytest_sessionstart(session):\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    )
    commit_all(ws.root)
    monkeypatch.setenv("CASE_WORKERS", "2")
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    owner = _start_debug_fixture(ws, directory, [module])
    contender = None
    try:
        _await_fixture(
            lambda: (
                (directory / "one").exists()
                and (directory / "two").exists()
                and len(_fixture_events(directory).get("cases", {})) == 1
            ),
            owner,
        )
        assert _fixture_events(directory)["profile"]["workers"] == 2
        owner.send_signal(signal.SIGTERM)
        _await_fixture(
            lambda: len(_fixture_events(directory).get("cases", {})) == 4,
            owner,
        )
        assert owner.poll() is None
        assert any(
            row["reason"] == "tests" and row["ended"] is None for row in wait_rows(ws)
        )
        environment = {
            **os.environ,
            heavy_run.DIRECTORY_VARIABLE: str(directory / "locks"),
        }
        environment.pop(heavy_run.HOLDER_VARIABLE, None)
        contender = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys; from pathlib import Path; from adlc import heavy_run; "
                "exec(\"with heavy_run.held('contender', on_wait=lambda waiting: Path(sys.argv[1]).touch() if waiting else None):\\n Path(sys.argv[2]).touch()\")",
                str(directory / "contender-queued"),
                str(directory / "contender-started"),
            ],
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _await_fixture((directory / "contender-queued").exists, contender)
        assert not (directory / "contender-started").exists()
        owner.send_signal(signal.SIGINT)
        (directory / "release").touch()
        owner.wait(timeout=90)
        contender.wait(timeout=90)
        assert owner.returncode == -signal.SIGTERM and contender.returncode == 0
        assert (directory / "contender-started").exists()
    finally:
        (directory / "release").touch()
        _finish_fixture(owner)
        if contender is not None:
            _finish_fixture(contender)
    [entry] = entries(ws)
    scope = entry["suites"]["unit"]
    assert entry["result"] == "incomplete"
    assert set(scope["cases"]) == {module + "::test_completed"}
    assert {module + "::test_active_one", module + "::test_active_two"} <= set(
        scope["unfinished"]
    )
    assert module + "::test_after_stop" in scope["pending"]
    assert all(row["ended"] is not None for row in wait_rows(ws))


def test_a_signal_between_suites_keeps_earlier_completed_outcomes(
    debug_workspace: Workspace, tmp_path_factory: pytest.TempPathFactory
) -> None:
    ws = debug_workspace
    directory = tmp_path_factory.mktemp("between-suite-stop")
    earlier = "backend/tests/test_earlier.py"
    _write_module(ws.root, earlier)
    later = "backend/tests/integration/test_later.py"
    _write_module(ws.root, later, "def test_later():\n    pass\n")
    commit_all(ws.root)
    owner = _start_debug_fixture(
        ws,
        directory,
        [earlier, later],
        setup="import os,signal; from adlc import verify; real=verify.run_check; "
        "exec(\"def stop_between(name,*args,**kwargs):\\n check=real(name,*args,**kwargs)\\n if name == 'tests' and kwargs.get('suite') == 'unit': os.kill(os.getpid(),signal.SIGTERM)\\n return check\"); verify.run_check=stop_between",
    )
    try:
        owner.wait(timeout=90)
    finally:
        _finish_fixture(owner)
    assert owner.returncode == -signal.SIGTERM, (directory / "output").read_text()
    [entry] = entries(ws)
    assert entry["result"] == "incomplete"
    assert set(entry["suites"]["unit"]["cases"]) == {
        earlier + "::test_one",
        earlier + "::test_two",
    }
    assert not entry["suites"]["integration"]["cases"]
    assert entry["suites"]["integration"]["pending"] == [later + "::test_later"]
    assert all(row["ended"] is not None for row in wait_rows(ws))


def test_a_replaced_wait_and_concurrent_record_write_survive_owned_cleanup(
    debug_workspace: Workspace,
) -> None:
    ws = debug_workspace
    owned = verify._OwnedWaits(ws)
    owned.open()
    current = state.load(ws.root, SLUG)
    current.state["execution"][-1]["ended"] = state.now()
    state.save(current)
    foreign = verify._OwnedWaits(current)
    foreign.open()
    current = state.load(ws.root, SLUG)
    current.state["execution"].append(
        {
            "seq": state.next_seq(current.state),
            "kind": "human-wait",
            "started": state.now(),
            "ended": None,
            "reason": "question",
        }
    )
    state.save(current)
    expected = copy.deepcopy(current.state["execution"])
    owned.close()
    assert state.load(ws.root, SLUG).state["execution"] == expected
    foreign.close()


def test_a_signal_after_a_retained_proof_records_incomplete_evidence(
    debug_workspace: Workspace, tmp_path_factory: pytest.TempPathFactory
) -> None:
    ws = debug_workspace
    directory = tmp_path_factory.mktemp("retained-proof-stop")
    module = _interruption_module(ws, directory)
    (directory / "release").touch()
    assert debug(ws, module) == 0
    owner = _start_debug_fixture(
        ws,
        directory,
        [module],
        setup="import os,signal; from adlc import verify; real=verify._prove_retained; "
        'exec("def stop_after_proof(*args,**kwargs):\\n proof=real(*args,**kwargs)\\n if proof is not None: os.kill(os.getpid(),signal.SIGTERM)\\n return proof"); verify._prove_retained=stop_after_proof',
    )
    try:
        owner.wait(timeout=90)
    finally:
        _finish_fixture(owner)
    assert owner.returncode == -signal.SIGTERM, (directory / "output").read_text()
    original, interrupted = entries(ws)
    assert original["result"] == "passed"
    assert interrupted["result"] == "incomplete"
    assert not executed(interrupted)
    assert set(retained(interrupted)) == {
        module + "::test_completed",
        module + "::test_interrupted",
    }
    assert all(row["ended"] is not None for row in wait_rows(ws))
