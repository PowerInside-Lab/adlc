"""The batch run of the default branch: `./adlc regression run|status`, and
the reminder of a due batch run.

Each fixture is a bare `origin` and a clone whose three batch suites each hold
one tiny real test module, executed through the fixture `Makefile` and the
case recorder, as the delivery check's tests do. A second clone of the same
origin runs the batch on another developer machine.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from _repo import SRC_ROOT, write_fixture_test_map
from adlc import control, heavy_run, regression, verify

EARLY_UNIT = "backend/tests/test_early_fixture.py"
UNIT = "backend/tests/test_unit_fixture.py"
INTEGRATION = "backend/tests/integration/test_integration_fixture.py"
PASSING = "def test_case():\n    pass\n"
FAILING = "def test_case():\n    assert False\n"
#: A case that crashes until the file `BATCH_FIXTURE_FLAG` names exists: a
#: fault of the machine, which a later attempt at the same commit escapes.
FLAGGED = (
    "import os\nfrom pathlib import Path\n\n\ndef test_case():\n"
    "    if not Path(os.environ['BATCH_FIXTURE_FLAG']).exists():\n"
    "        os._exit(3)\n"
)
#: A passing ordinary case and a slow case with the given body: the ordinary
#: suites run the first, and the slow tier runs the second.
SLOW_CASE = (
    "import pytest\n\n\ndef test_case():\n    pass\n\n\n"
    "@pytest.mark.slow\ndef test_slow_case():\n    {body}\n"
)
#: A case that creates the file `BATCH_FIXTURE_FLAG` names when it starts, then
#: runs until a signal ends it.
HANGING = (
    "import os\nimport time\nfrom pathlib import Path\n\n\ndef test_case():\n"
    "    Path(os.environ['BATCH_FIXTURE_FLAG']).touch()\n    time.sleep(60)\n"
)
#: `./adlc regression run` as its own process, as the hosted step and an
#: operator's terminal start it. The fixture's integration case needs no
#: database server.
CONTROLLER = """\
import sys
from pathlib import Path
from adlc import control, regression, verify

regression._test_server_problem = lambda root: ""
verify.run_browser_suites = lambda root, decision, mode, **kwargs: [
    verify.Check(name, "fake", summaries=[{"passed": 1}])
    for name in verify.final_check_names(root, include_disabled=True)
]
raise SystemExit(control.main(["regression", "run"], root=Path(sys.argv[1])))
"""


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _write(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")


def _commit(root: Path, files: dict[str, str], message: str) -> str:
    _write(root, files)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", message)
    return _git(root, "rev-parse", "HEAD")


def _push(root: Path) -> None:
    _git(root, "push", "-q", "origin", "main")


def _deliver(root: Path, name: str) -> str:
    """One delivered feature: a first-parent merge commit on `main`, pushed."""
    _git(root, "switch", "-q", "-c", name)
    _commit(root, {f"src/{name}.py": f"NAME = {name!r}\n"}, name)
    _git(root, "switch", "-q", "main")
    _git(root, "merge", "-q", "--no-ff", "-m", f"Merge {name}", name)
    _push(root)
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def batch(
    tmp_path: Path,
    repo_root: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """The clone, on `main` as origin holds it, with every case passing."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "-q", "--bare")
    _git(origin, "symbolic-ref", "HEAD", "refs/heads/main")
    clone = tmp_path / "clone"
    clone.mkdir()
    clone_repository(git_template, clone)
    _write(
        clone,
        {
            ".gitignore": "__pycache__/\n.pytest_cache/\n.adlc-cache/\n.venv/\n",
            "src/app.py": "VALUE = 1\n",
            EARLY_UNIT: PASSING,
            UNIT: PASSING,
            INTEGRATION: PASSING,
        },
    )
    write_fixture_test_map(clone, batch_features=3, evening_hour=23)
    cfg = yaml.safe_load((clone / ".adlc/config.yml").read_text(encoding="utf-8"))
    cfg["checks"] = {
        "commands": [
            {
                "name": "browser-e2e",
                "command": ["true"],
                "scope": "final",
                "requires": {"env": ["ADLC_FIXTURE_AVAILABLE"]},
                "redact_output": True,
            }
        ]
    }
    (clone / ".adlc/config.yml").write_text(
        yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8"
    )
    import shlex

    (clone / ".venv/bin").mkdir(parents=True)
    venv_python = clone / ".venv/bin/python"
    venv_python.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8"
    )
    venv_python.chmod(0o755)
    _git(clone, "add", "-A")
    _git(clone, "commit", "-qm", "base")
    _git(clone, "branch", "-M", "main")
    _git(clone, "remote", "add", "origin", str(origin))
    _push(clone)
    _git(clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    monkeypatch.setenv("PYTHONPATH", str(SRC_ROOT))
    monkeypatch.setenv("CASE_WORKERS", "0")
    for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"):
        monkeypatch.delenv(name, raising=False)
    # The fixture's integration case needs no database server, and the fixture
    # starts no browser: each suite is a finished fake that passed one case.
    monkeypatch.setattr(regression, "_test_server_problem", lambda root: "")
    monkeypatch.setattr(verify, "run_browser_suites", _browser_checks())
    return clone


def _browser_checks(
    **checks: verify.Check,
) -> Callable[..., list[verify.Check]]:
    """A replacement for `verify.run_browser_suites` that returns one check per
    suite: a finished suite with one passed case unless `checks` names it
    (`e2e`)."""
    calls: list[tuple[Any, ...]] = []

    def fake(root: Path, decision: Any, mode: str, **kwargs: Any) -> list[verify.Check]:
        calls.append((decision, mode, kwargs))
        return [
            checks.get(name.removeprefix("browser-"))
            or verify.Check(name, "fake", summaries=[{"passed": 1}])
            for name in verify.final_check_names(root, include_disabled=True)
        ]

    fake.calls = calls  # type: ignore[attr-defined]
    return fake


def _second_clone(clone: Path) -> Path:
    """Another checkout of the same origin, as the hosted runner makes one."""
    other = clone.parent / "other"
    subprocess.run(
        ["git", "clone", "-q", str(clone.parent / "origin.git"), str(other)],
        check=True,
        capture_output=True,
    )
    _git(other, "config", "user.name", "Runner")
    _git(other, "config", "user.email", "runner@example.invalid")
    return other


def _command(
    root: Path, capsys: pytest.CaptureFixture[str], *arguments: str
) -> tuple[int, str, str]:
    code = control.main(["regression", *arguments], root=root)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture
def executions(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Each call of `run_selected_cases`, by its keyword arguments and its
    `decision`, so a test can prove that a command started no test. A batch
    run makes two: the ordinary suites, then the slow tier."""
    calls: list[dict[str, Any]] = []
    real = verify.run_selected_cases

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append({**kwargs, "decision": args[2]})
        return real(*args, **kwargs)

    monkeypatch.setattr(verify, "run_selected_cases", spy)
    return calls


def _origin_lines(root: Path, commit: str) -> list[str]:
    """The note of `commit` as origin holds it."""
    regression._fetch(root, {regression.NOTES_REF: regression.ORIGIN_NOTES_REF})
    return regression._lines(
        regression._notes(root, regression.ORIGIN_NOTES_REF).get(commit, "")
    )


def _attempt(commit: str, result: str) -> regression.Attempt:
    """A record of each result word, as a hosted run would write it."""
    failed = (UNIT + "::test_case",) if result == "failed" else ()
    finished = result != "incomplete"
    return regression.Attempt(
        commit,
        result,
        "2026-10-14T09:00:00Z",
        "2026-10-14T09:25:00Z",
        "https://github.com/example/demo/actions/runs/1",
        {
            "adlc": regression.SuiteResult("finished", {"passed": 1}, ()),
            "unit": regression.SuiteResult(
                "finished", {"failed": 1} if failed else {"passed": 1}, failed
            ),
            "integration": regression.SuiteResult(
                "finished" if finished else "unfinished",
                {"passed": 1} if finished else {"pending": 1},
                (),
            ),
        },
        regression.NOT_RUN,
    )


def _refuse_notes(root: Path) -> Path:
    """A hook that makes origin refuse every notes push; the caller removes it."""
    hook = root.parent / "origin.git/hooks/pre-receive"
    hook.write_text(
        "#!/bin/sh\nwhile read old new ref; do\n"
        '  case "$ref" in refs/notes/*) echo "notes refused" >&2; exit 1;; esac\n'
        "done\n"
    )
    hook.chmod(0o755)
    return hook


def _record(root: Path, attempt: regression.Attempt) -> None:
    """Append `attempt` to its commit's note and publish it."""
    lines = regression._lines(
        regression._notes(root, regression.NOTES_REF).get(attempt.commit, "")
    )
    regression._write_note(
        root, regression.NOTES_REF, attempt.commit, [*lines, attempt.line()]
    )
    assert regression.publish(root).problem == ""


def test_an_incomplete_attempt_stays_and_a_later_attempt_concludes_the_commit(
    batch: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    executions: list[dict[str, Any]],
) -> None:
    """Case 13: an attempt that a fault of the machine left unfinished leaves
    the commit unverified, so no run is concluded; the next attempt at the
    same commit concludes it, the first record stays as written, and a third
    run starts no test."""
    flag = tmp_path / "server-up"
    monkeypatch.setenv("BATCH_FIXTURE_FLAG", str(flag))
    head = _commit(batch, {INTEGRATION: FLAGGED}, "integration needs the server")
    _push(batch)
    code, out, _ = _command(batch, capsys, "run")
    assert code == 1
    [first] = _origin_lines(batch, head)
    assert regression.parse_attempt(first, head).result == "incomplete"
    assert regression.history(batch)[0].last_tested is None

    flag.touch()
    code, out, _ = _command(batch, capsys, "run")
    assert code == 0, out
    lines = _origin_lines(batch, head)
    assert lines[0] == first
    assert [regression.parse_attempt(line, head).result for line in lines] == [
        "incomplete",
        "passed",
    ]
    assert regression.batch_result(
        [regression.parse_attempt(line, head) for line in lines]
    ) == regression.parse_attempt(lines[1], head)
    assert _command(batch, capsys, "run")[0] == 0
    assert len(executions) == 4


def test_a_result_whose_publication_failed_is_published_by_the_next_run(
    batch: Path, capsys: pytest.CaptureFixture[str], executions: list[dict[str, Any]]
) -> None:
    """Case 14: origin refuses the notes push, so the record stays local and
    the run exits non-zero; the next run publishes it and starts no test."""
    hook = _refuse_notes(batch)
    head = _git(batch, "rev-parse", "HEAD")
    code, _, _ = _command(batch, capsys, "run")
    assert code == 1
    assert _origin_lines(batch, head) == []
    assert regression._notes(batch, regression.NOTES_REF)[head]

    hook.unlink()
    code, out, _ = _command(batch, capsys, "run")
    assert code == 0, out
    assert len(executions) == 2
    [line] = _origin_lines(batch, head)
    assert regression.parse_attempt(line, head).result == "passed"


def test_main_advancing_during_a_run_leaves_the_later_commit_unverified(
    batch: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Case 10: the record names the commit the run tested, never the head
    that origin reached meanwhile."""
    tested = _git(batch, "rev-parse", "HEAD")
    other = _second_clone(batch)
    later: list[str] = []
    real = verify.run_selected_cases

    def deliver_during_the_run(*args: Any, **kwargs: Any) -> Any:
        # Once: the run makes a second call for the slow tier.
        if not later:
            later.append(_deliver(other, "feature-a"))
        return real(*args, **kwargs)

    monkeypatch.setattr(verify, "run_selected_cases", deliver_during_the_run)
    code, _, _ = _command(batch, capsys, "run")
    assert code == 0
    assert len(_origin_lines(batch, tested)) == 1
    assert _origin_lines(batch, later[0]) == []
    assert _command(batch, capsys, "status")[0] == 0
    found, _ = regression.history(batch)
    assert found.head == later[0]
    assert found.last_tested is not None and found.last_tested.commit == tested
    assert (found.commits_after, found.features_after) == (1, 1)


def test_a_terminated_run_records_its_known_failure_before_it_ends(
    batch: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    executions: list[dict[str, Any]],
) -> None:
    """An earlier unit case fails, then a stop signal reaches the controller while
    the unit suite runs. The controller starts no later suite, writes the
    `failed` attempt with both unfinished suites before the lock's exit ends
    it as the signal does, and keeps the record that origin refused. The
    next run publishes that record and starts no test."""
    flag = tmp_path / "unit-started"
    monkeypatch.setenv("BATCH_FIXTURE_FLAG", str(flag))
    head = _commit(batch, {EARLY_UNIT: FAILING, UNIT: HANGING}, "fail, then hang")
    _push(batch)
    hook = _refuse_notes(batch)
    script = tmp_path / "controller.py"
    script.write_text(CONTROLLER, encoding="utf-8")
    controller = subprocess.Popen(
        [sys.executable, str(script), str(batch)],
        cwd=batch,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 60
    while not flag.exists() and controller.poll() is None:
        assert time.monotonic() < deadline, "the unit case never started"
        time.sleep(0.05)
    controller.send_signal(signal.SIGTERM)
    _, err = controller.communicate(timeout=60)
    assert controller.returncode == -signal.SIGTERM, err
    [line] = regression._lines(regression._notes(batch, regression.NOTES_REF)[head])
    attempt = regression.parse_attempt(line, head)
    assert attempt.result == "failed"
    assert attempt.failed == [EARLY_UNIT + "::test_case"]
    assert attempt.unfinished == [
        "unit",
        "integration",
        "adlc-slow",
        "integration-slow",
    ]
    assert _origin_lines(batch, head) == []

    hook.unlink()
    code, _, _ = _command(batch, capsys, "run")
    assert code == 1
    assert executions == []
    assert _origin_lines(batch, head) == [line]


def test_a_checkout_that_changes_around_the_tests_gets_no_record(
    batch: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    executions: list[dict[str, Any]],
) -> None:
    """A delivery fast-forwards this clean checkout of `main` while the run
    waits for the heavy-run lock: no test starts. A tested file changes during
    the tests: their outcomes belong to no one commit, so no record names the
    commit the run began at, and the commit stays unverified."""
    tested = _git(batch, "rev-parse", "HEAD")
    later = _deliver(_second_clone(batch), "feature-a")
    held = heavy_run.held

    @contextmanager
    def fast_forward_while_waiting(*args: Any, **kwargs: Any) -> Iterator[Any]:
        _git(batch, "pull", "-q", "--ff-only", "origin", "main")
        with held(*args, **kwargs) as waited:
            yield waited

    monkeypatch.setattr(heavy_run, "held", fast_forward_while_waiting)
    code, _, _ = _command(batch, capsys, "run")
    assert code == 1
    assert executions == []
    monkeypatch.setattr(heavy_run, "held", held)

    real = verify.run_selected_cases

    def edit_during_the_tests(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        _write(batch, {"src/app.py": "VALUE = 'edited during the run'\n"})
        return result

    monkeypatch.setattr(verify, "run_selected_cases", edit_during_the_tests)
    code, _, _ = _command(batch, capsys, "run")
    assert code == 1
    assert regression._notes(batch, regression.NOTES_REF) == {}
    assert _origin_lines(batch, tested) == _origin_lines(batch, later) == []


def test_the_concluded_attempt_origin_received_first_is_the_result(
    batch: Path, capsys: pytest.CaptureFixture[str], executions: list[dict[str, Any]]
) -> None:
    """Two runs concluded at one commit, on two machines: the attempt origin
    received first is the commit's result, the second is not published, and
    its command prints both and exits non-zero because the words differ."""
    head = _git(batch, "rev-parse", "HEAD")
    other = _second_clone(batch)
    _record(other, _attempt(head, "failed"))
    local = _attempt(head, "passed")
    regression._write_note(batch, regression.NOTES_REF, head, [local.line()])
    code, _, _ = _command(batch, capsys, "run")
    assert code == 1
    assert executions == []
    [line] = _origin_lines(batch, head)
    assert regression.parse_attempt(line, head).result == "failed"
    assert regression._lines(regression._notes(batch, regression.NOTES_REF)[head]) == [
        line
    ]


def test_run_refuses_a_dirty_checkout(
    batch: Path,
    capsys: pytest.CaptureFixture[str],
    executions: list[dict[str, Any]],
) -> None:
    """One record names one commit: a checkout with an uncommitted file
    refuses before any test and records nothing."""
    (batch / "scratch.txt").write_text("unrelated\n")
    assert _command(batch, capsys, "run")[0] == 1
    assert executions == []
    assert regression._notes(batch, regression.NOTES_REF) == {}


def _clock_at(monkeypatch: pytest.MonkeyPatch, day: int, hour: int) -> None:
    """The clock that `status` gives the reminder: `hour` o'clock in its zone
    on `day` October 2026. `_attempt` records a run that finished on 14
    October in that zone. The records keep the real clock."""
    instant = datetime(2026, 10, day, hour, tzinfo=regression.REMINDER_ZONE)
    monkeypatch.setattr(regression, "clock", SimpleNamespace(utc_now=lambda: instant))


def _status_reminds(root: Path, capsys: pytest.CaptureFixture[str]) -> bool:
    """Whether `./adlc regression status` shows the reminder of a due batch
    run; a test reads only that it shows, never its words."""
    code, out, _ = _command(root, capsys, "status")
    assert code == 0
    return any(line.lstrip().startswith("reminder:") for line in out.splitlines())


def test_status_reminds_after_batch_features_merges_and_not_at_a_concluded_head(
    batch: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No concluded run reminds. A head with a concluded attempt reminds of
    nothing, also in the evening, because a run there starts no test.
    `batch_features` - 1 merges before the evening hour remind of nothing,
    and `batch_features` merges remind."""
    settings = regression.load(batch)
    _clock_at(monkeypatch, 15, settings.evening_hour - 1)
    assert _status_reminds(batch, capsys)

    _record(batch, _attempt(_git(batch, "rev-parse", "HEAD"), "passed"))
    _clock_at(monkeypatch, 15, settings.evening_hour)
    assert not _status_reminds(batch, capsys)

    _clock_at(monkeypatch, 15, settings.evening_hour - 1)
    for number in range(settings.batch_features - 1):
        _deliver(batch, f"feature-{number}")
    assert not _status_reminds(batch, capsys)
    _deliver(batch, "feature-last")
    assert _status_reminds(batch, capsys)


def test_status_reminds_in_the_evening_after_an_earlier_day_and_after_a_failure(
    batch: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One merge after a run reminds from the evening hour on when the run
    finished on an earlier day in the reminder's zone, and not on the day
    of the run. One merge after a failed run reminds at any hour, because
    only a passed run closes the open failure."""
    settings = regression.load(batch)
    _record(batch, _attempt(_git(batch, "rev-parse", "HEAD"), "passed"))
    merged = _deliver(batch, "feature-a")
    _clock_at(monkeypatch, 14, settings.evening_hour)
    assert not _status_reminds(batch, capsys)
    _clock_at(monkeypatch, 15, settings.evening_hour - 1)
    assert not _status_reminds(batch, capsys)
    _clock_at(monkeypatch, 15, settings.evening_hour)
    assert _status_reminds(batch, capsys)

    _record(batch, _attempt(merged, "failed"))
    _clock_at(monkeypatch, 14, settings.evening_hour - 1)
    assert not _status_reminds(batch, capsys)
    _deliver(batch, "feature-b")
    assert _status_reminds(batch, capsys)


def test_the_removed_due_action_is_unknown(
    batch: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The operator starts the batch run after the reminder; no command
    evaluates a cadence."""
    for arguments in (("due",), ("due", "--scheduled"), ("due", "--commit", "HEAD")):
        code, _, err = _command(batch, capsys, *arguments)
        assert code == 2 and "invalid choice: 'due'" in err


def _merge_second_parent_pass(root: Path) -> str:
    """Merge tested history as the second parent, including a tested feature."""
    base = _git(root, "rev-parse", "HEAD")
    _record(root, _attempt(base, "failed"))
    _git(root, "switch", "-q", "-c", "tested-history")
    _commit(root, {"src/app.py": "VALUE = 2\n"}, "repair")
    _git(root, "switch", "-q", "-c", "tested-feature")
    _commit(root, {"src/tested.py": "TESTED = True\n"}, "tested feature")
    _git(root, "switch", "-q", "tested-history")
    _git(root, "merge", "-q", "--no-ff", "-m", "tested merge", "tested-feature")
    tested = _git(root, "rev-parse", "HEAD")
    _record(root, _attempt(tested, "passed"))
    _git(root, "switch", "-q", "main")
    _commit(root, {"src/local.py": "LOCAL = True\n"}, "local work")
    _git(root, "merge", "-q", "--no-ff", "-m", "publication", "tested-history")
    _push(root)
    return tested


def test_a_failed_descendant_wins_and_incomplete_or_unmerged_passes_do_not_close_it(
    batch: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    tested = _merge_second_parent_pass(batch)
    # A descendant can have an older timestamp than its passed ancestor.
    with monkeypatch.context() as clock:
        clock.setenv("GIT_COMMITTER_DATE", "2001-01-01T00:00:00Z")
        failed = _commit(batch, {"src/broken.py": "BROKEN = True\n"}, "failure")
    _push(batch)
    _record(batch, _attempt(failed, "failed"))
    incomplete = _commit(
        batch, {"src/repair.py": "REPAIR = True\n"}, "unfinished repair"
    )
    _push(batch)
    _record(batch, _attempt(incomplete, "incomplete"))
    _git(batch, "switch", "-q", "-c", "unmerged-pass")
    unrelated = _commit(batch, {"src/other.py": "OTHER = True\n"}, "unmerged repair")
    _record(batch, _attempt(unrelated, "passed"))
    _git(batch, "switch", "-q", "main")
    found, _ = regression.history(batch)
    assert found.open_failure is not None and found.open_failure.commit == failed
    assert found.last_passed is not None and found.last_passed.commit == tested
    assert (found.commits_after, found.features_after) == (1, 0)
    assert _command(batch, capsys, "status")[0] == 0


def _valid_record(commit: str) -> dict[str, Any]:
    return json.loads(_attempt(commit, "failed").line())


#: Each note line that a lenient reader would take as a result it is not:
#: a `passed` word over a failed suite, and the record of another commit.
UNREADABLE: dict[str, Callable[[str], str]] = {
    "a word its suites contradict": lambda commit: json.dumps(
        {**_valid_record(commit), "result": "passed"}
    ),
    "another commit": lambda commit: json.dumps(_valid_record("0" * 40)),
}


@pytest.mark.parametrize("case", sorted(UNREADABLE))
def test_a_note_that_holds_no_record_is_unreadable(
    batch: Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    """A note whose record contradicts its own suites, or names another
    commit, makes its commit's results unreadable: `status` refuses and never
    reads it as a result."""
    head = _git(batch, "rev-parse", "HEAD")
    regression._write_note(batch, regression.NOTES_REF, head, [UNREADABLE[case](head)])
    assert regression.publish(batch).problem == ""
    code, out, _ = _command(batch, capsys, "status")
    assert regression.read(batch, regression.ORIGIN_NOTES_REF).unreadable == {head}
    assert code == 1 and out == ""


@pytest.mark.parametrize("failed", [False, True], ids=["incomplete", "known-failure"])
def test_regression_stall_preserves_evidence_and_starts_no_later_suite(
    batch: Path,
    monkeypatch: pytest.MonkeyPatch,
    executions: list[dict[str, Any]],
    failed: bool,
) -> None:
    """A stall in an ordinary suite starts no later suite, the slow tier
    included: one selection, and both slow suites unfinished."""
    from types import SimpleNamespace

    flag, later = batch.parent / "unit-stalled", batch.parent / "integration-started"
    monkeypatch.setenv("BATCH_FIXTURE_FLAG", str(flag))
    head = _commit(
        batch,
        {
            EARLY_UNIT: FAILING if failed else PASSING,
            UNIT: HANGING,
            INTEGRATION: f"def test_case():\n    from pathlib import Path\n    Path({str(later)!r}).touch()\n",
        },
        "stall unit execution",
    )
    _push(batch)
    monotonic = time.monotonic
    advanced = 0

    def clock() -> float:
        nonlocal advanced
        if flag.exists():
            advanced += verify.INACTIVITY_SECONDS + 1
        return monotonic() + advanced

    monkeypatch.setattr(
        verify, "time", SimpleNamespace(monotonic=clock, sleep=time.sleep)
    )
    code, _ = regression.run(batch)
    assert code == 1 and not later.exists()
    assert len(executions) == 1
    [line] = _origin_lines(batch, head)
    attempt = regression.parse_attempt(line, head)
    assert attempt.result == ("failed" if failed else "incomplete")
    assert attempt.suites["adlc"].state == "finished"
    assert attempt.unfinished == [
        "unit",
        "integration",
        "adlc-slow",
        "integration-slow",
    ]
    assert attempt.suites["adlc-slow"].counts == {}
    assert attempt.failed == ([EARLY_UNIT + "::test_case"] if failed else [])


def test_a_failed_slow_case_fails_the_attempt_and_its_record_names_it(
    batch: Path, capsys: pytest.CaptureFixture[str], executions: list[dict[str, Any]]
) -> None:
    """The slow tier runs after the ordinary suites as its own selection, with
    unit and integration cases, and records their states, counts, and failed
    cases as each other suite does."""
    head = _commit(
        batch,
        {
            EARLY_UNIT: SLOW_CASE.format(body="assert False"),
            INTEGRATION: SLOW_CASE.format(body="pass"),
        },
        "a failing slow case",
    )
    _push(batch)
    code, _, _ = _command(batch, capsys, "run")
    assert code == 1
    _, slow = executions
    assert slow["tier"] == "slow"
    assert not slow["decision"].narrows_unit
    [line] = _origin_lines(batch, head)
    attempt = regression.parse_attempt(line, head)
    assert attempt.result == "failed"
    finished = regression.SuiteResult("finished", {"passed": 1}, ())
    assert attempt.suites == {
        "adlc": regression.SuiteResult("finished", {}, ()),
        "unit": regression.SuiteResult("finished", {"passed": 2}, ()),
        "integration": finished,
        "adlc-slow": regression.SuiteResult(
            "finished", {"failed": 1}, (EARLY_UNIT + "::test_slow_case",)
        ),
        "integration-slow": finished,
    }
    assert attempt.not_run == ()
    assert regression.parse_attempt(attempt.line(), head) == attempt


def test_a_termination_signal_before_the_slow_tier_leaves_it_unfinished(
    batch: Path, monkeypatch: pytest.MonkeyPatch, executions: list[dict[str, Any]]
) -> None:
    """A termination signal that arrives after the ordinary suites starts no
    slow selection: both slow suites stay unfinished with no count, and with
    no failed case the attempt is `incomplete`."""
    spy = verify.run_selected_cases

    def then_a_signal(*args: Any, **kwargs: Any) -> Any:
        result = spy(*args, **kwargs)
        monkeypatch.setattr(heavy_run, "stopping", lambda: True)
        return result

    monkeypatch.setattr(verify, "run_selected_cases", then_a_signal)
    head = _git(batch, "rev-parse", "HEAD")
    code, _ = regression.run(batch)
    assert code == 1
    assert len(executions) == 1
    [line] = _origin_lines(batch, head)
    attempt = regression.parse_attempt(line, head)
    assert attempt.result == "incomplete" and not attempt.failed
    assert attempt.checks_not_run["browser-e2e"] == attempt.browser["e2e"].reason
    assert attempt.unfinished == ["adlc-slow", "integration-slow"]
    assert attempt.suites["adlc-slow"].counts == {}
    assert attempt.suites["integration-slow"].counts == {}


def test_a_record_written_before_the_slow_suites_stays_readable(
    batch: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An attempt recorded before the slow suites holds the ordinary suites
    and names the slow tier as not run: it still concludes its commit, and
    `status` reads it."""
    head = _git(batch, "rev-parse", "HEAD")
    older = _attempt(head, "passed")
    assert set(json.loads(older.line())["suites"]) == set(verify.SUITES)
    _record(batch, older)
    found, _ = regression.history(batch)
    assert found.last_passed == older and older.not_run == ("slow",)
    code, _, _ = _command(batch, capsys, "status")
    assert code == 0


def test_queue_expiry_creates_no_regression_attempt(
    batch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    @contextmanager
    def expired(*args, **kwargs):
        raise heavy_run.AcquisitionExpired(heavy_run.Waited(4500, "healthy blocker"))
        yield

    monkeypatch.setattr(heavy_run, "held", expired)
    monkeypatch.setattr(
        verify,
        "run_selected_cases",
        lambda *a, **k: pytest.fail("expired regression started tests"),
    )
    status, _ = regression.run(batch)
    assert status == 1
    assert regression._result(batch, _git(batch, "rev-parse", "HEAD")) is None


@pytest.mark.parametrize("reduced", [False, True])
def test_batch_outcomes_do_not_depend_on_case_totals_or_saved_explanations(reduced):
    from adlc import workspace

    cases = {
        node: {"outcome": outcome, "seconds": 3.0, "validity": {"reason": "old"}}
        for node, outcome in (
            (UNIT + "::test_pass", "passed"),
            (UNIT + "::test_fail", "failed"),
            (UNIT + "::test_skip", "skipped"),
        )
    }
    runs = [
        {
            "seq": 1,
            "suites": {
                "unit": {
                    "collection": "complete",
                    "execution": "incomplete",
                    "ids": [*cases, UNIT + "::test_pending"],
                    "cases": cases,
                }
            },
        }
    ]
    if reduced:
        runs = workspace.parse_verification(verify._records_text(runs))["runs"]
    attempt = regression._attempt(
        "a" * 40,
        "2026-11-01T12:00:00Z",
        "2026-11-01T12:00:01Z",
        runs[0]["suites"],
        {
            "e2e": regression.BrowserResult("finished", {"passed": 1}, "")
        },
        checks_not_run={},
    )
    assert attempt.result == "failed"
    assert attempt.suites["unit"].counts == {
        "passed": 1,
        "failed": 1,
        "skipped": 1,
        "pending": 1,
    }
    assert attempt.suites["unit"].failed == (UNIT + "::test_fail",)


def _browser_attempt(
    batch: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    **checks: verify.Check,
) -> tuple[int, str, regression.Attempt]:
    monkeypatch.setattr(verify, "run_browser_suites", _browser_checks(**checks))
    head = _git(batch, "rev-parse", "HEAD")
    code, out, _ = _command(batch, capsys, "run")
    [line] = _origin_lines(batch, head)
    return code, out, regression.parse_attempt(line, head)


PUBLIC_TEXT = (
    "Configure and provision the local first-party client for API 8100 and "
    "callback http://localhost:5273/auth/callback."
)


def test_a_suite_stopped_on_a_prerequisite_keeps_the_attempt_incomplete(
    batch: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A suite that stopped on its public prerequisite text, or that ADLC
    deferred, is `not-run` with that text: the attempt is `incomplete`, and
    the commit stays untested."""
    stopped = verify.Check(
        "browser-e2e", "make test-e2e", skipped=PUBLIC_TEXT, returncode=None
    )
    code, _, attempt = _browser_attempt(batch, capsys, monkeypatch, e2e=stopped)
    assert code == 1
    assert attempt.result == "incomplete" and not attempt.concluded
    assert attempt.browser == {
        "e2e": regression.BrowserResult("not-run", {}, PUBLIC_TEXT),
    }
    assert attempt.checks_not_run == {"browser-e2e": PUBLIC_TEXT}
    assert regression.history(batch)[0].last_tested is None


@pytest.mark.parametrize(
    ("check", "counts"),
    [
        (
            verify.Check(
                "browser-e2e",
                "make test-e2e",
                returncode=1,
                summaries=[{"passed": 5, "failed": 1}],
            ),
            {"passed": 5, "failed": 1},
        ),
        (
            # A non-zero exit with no failed case: the suite failed, not a case.
            verify.Check("browser-e2e", "make test-e2e", returncode=1),
            {"error": 1},
        ),
    ],
)
def test_a_suite_that_started_and_failed_fails_the_attempt(
    batch: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    check: verify.Check,
    counts: dict[str, int],
) -> None:
    code, _, attempt = _browser_attempt(batch, capsys, monkeypatch, e2e=check)
    assert code == 1
    assert attempt.result == "failed" and attempt.concluded
    assert attempt.browser == {"e2e": regression.BrowserResult("finished", counts, "")}
    assert not attempt.checks_not_run
    assert attempt.browser_failed == ["e2e"]
    assert regression.history(batch)[0].open_failure == attempt


def test_the_result_word_reads_the_browser_state() -> None:
    suites = _attempt("b" * 40, "passed").suites
    finished = regression.BrowserResult("finished", {"passed": 2}, "")
    stopped = regression.BrowserResult("not-run", {}, "no answer")
    failed = regression.BrowserResult("finished", {"failed": 1}, "")
    assert regression.result_word(suites, {"e2e": finished}) == "passed"
    assert regression.result_word(suites, {"e2e": stopped}) == "incomplete"
    assert regression.result_word(suites, {"e2e": failed}) == "failed"
    # An older attempt's gallery failure still decides its word.
    assert regression.result_word(suites, {"visual": failed, "e2e": stopped}) == (
        "failed"
    )
    # A failed pytest case still decides, beside an unfinished browser suite.
    failing = _attempt("b" * 40, "failed").suites
    assert regression.result_word(failing, {"e2e": stopped}) == "failed"


def test_a_credential_or_raw_output_never_reaches_the_attempt_line() -> None:
    """The record holds a suite's counts and its stop reason only. A check
    that carries a credential, a callback URL, and failed-test names in its
    output fields leaks none of them into the line or its printed form."""
    secret = "sentinel-password-7f3a"
    leaky = verify.Check(
        "browser-e2e",
        "make test-e2e",
        returncode=1,
        summaries=[{"failed": 1}],
        decision=[f"decision {secret}"],
        tail=[f"{secret} http://localhost:5273/auth/callback?code=abc"],
        failed_tests=["sentinel::case"],
    )
    result = regression._browser_result(leaky)
    commit = "c" * 40
    attempt = regression.Attempt(
        commit,
        "failed",
        "2026-10-14T09:00:00Z",
        "2026-10-14T09:25:00Z",
        "host",
        _attempt(commit, "passed").suites,
        regression.NOT_RUN,
        {"e2e": result},
    )
    text = attempt.line() + "\n".join(regression.describe(attempt))
    for leaked in (secret, "code=abc", "sentinel::case", "auth/callback"):
        assert leaked not in text
    assert regression.parse_attempt(attempt.line(), commit) == attempt


def test_server_probe_uses_suite_python_and_fails_closed_when_absent(
    tmp_path: Path,
) -> None:
    """ADLC keep-list item 6: `_test_server_problem(root)` runs the configured
    integration `readiness_command` through `root/.venv/bin/python` rather than
    `sys.executable`, and fails closed when that interpreter is absent."""
    (tmp_path / ".adlc").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".adlc" / "config.yml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "checks": {
                    "pytest": {
                        "integration": {
                            "python": ".venv/bin/python",
                            "readiness_command": ["{python}", "-c", "pass"],
                        }
                    }
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    marker = tmp_path / "probe-called.txt"
    venv_python = tmp_path / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text(
        f'#!/bin/sh\necho "$0" > {marker}\nexit 0\n',
        encoding="utf-8",
    )
    venv_python.chmod(0o755)

    assert regression._test_server_problem(tmp_path) == ""
    assert marker.is_file()
    assert marker.read_text(encoding="utf-8").strip() == str(venv_python)

    venv_python.unlink()
    problem = regression._test_server_problem(tmp_path)
    assert problem != ""


def test_source_audits_validate_against_module_suite_when_adlc_suite_is_empty(
    tmp_path: Path,
) -> None:
    """ADLC keep-list item 6: `regression.load` validates each `source_audits`
    node ID against its own suite (`_module_suite`), refusing invalid or
    non-member nodes (control: valid unit node)."""
    audit_module = "backend/tests/test_map_audits.py"
    valid_node = f"{audit_module}::test_no_application_module_imports_the_adlc_package"
    (tmp_path / audit_module).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / audit_module).write_text(
        "def test_no_application_module_imports_the_adlc_package():\n    pass\n",
        encoding="utf-8",
    )

    # Refusal: a non-member unit module is rejected.
    write_fixture_test_map(
        tmp_path,
        source_audits={"adlc": [], "all": ["backend/tests/test_missing.py::test_x"]},
    )
    with pytest.raises(regression.StateError):
        regression.load(tmp_path)

    # Control: valid unit module in `source_audits.all` passes cleanly.
    write_fixture_test_map(
        tmp_path,
        source_audits={"adlc": [], "all": [valid_node]},
    )
    loaded = regression.load(tmp_path)
    assert loaded.source_audits["all"] == (valid_node,)
    assert loaded.source_audits["adlc"] == ()


def test_regression_run_records_and_prunes_reach_map_across_all_test_trees(
    batch: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """ADLC keep-list items 6 and 7 (AD-646): `regression run` records the
    reachability map across `unit`, `integration`, and `tools/` test trees,
    prunes modules absent from the recorded commit (even when `origin`'s
    `refs/adlc/reach` held them), and reports stale map identity in `status`
    and selection reasons."""
    from adlc import affected, reach

    # Create a diverged commit that holds a later-deleted test module, as in AD-646.
    base_head = _git(batch, "rev-parse", "HEAD")
    _git(batch, "switch", "-q", "-c", "old-map-branch")
    stale_head = _commit(
        batch,
        {"backend/tests/test_deleted_legacy.py": PASSING},
        "diverged map commit",
    )
    stale_map = reach.ReachMap(
        head=stale_head,
        recorded="2026-10-26T10:00:00Z",
        modules={
            "backend/tests/test_deleted_legacy.py": frozenset({"src/app.py"}),
            EARLY_UNIT: frozenset({"src/retained_edge.py"}),
        },
    )
    reach.write(batch, stale_map)
    assert len(reach.publish_remote(batch)) == 40

    # Return to `main` and advance commits adding executed code and tools/ tests.
    _git(batch, "switch", "-q", "main")
    assert base_head == _git(batch, "rev-parse", "HEAD")
    _commit(
        batch,
        {
            "src/app.py": "def compute_value() -> int:\n    return 42\n",
            "src/unimported.py": "ORPHAN = True\n",
            "tools/cli/helper.py": "def run_tool() -> str:\n    return 'ok'\n",
        },
        "add executed sources",
    )
    current_head = _commit(
        batch,
        {
            UNIT: "from src.app import compute_value\n\ndef test_case():\n    assert compute_value() == 42\n",
            INTEGRATION: "from src.app import compute_value\n\ndef test_case():\n    assert compute_value() == 42\n",
            "tools/cli_tests/test_cli_fixture.py": (
                "from tools.cli.helper import run_tool\n\ndef test_cli():\n    assert run_tool() == 'ok'\n"
            ),
            "tools/persona_harness_tests/test_harness_fixture.py": (
                "from tools.cli.helper import run_tool\n\ndef test_harness():\n    assert run_tool() == 'ok'\n"
            ),
        },
        "wire unit, integration, and tools test trees",
    )
    _push(batch)

    # Read-only `status` and both bounded/unresolved selections surface the stale map head.
    code, status_before, _ = _command(batch, capsys, "status")
    assert code == 0
    assert stale_head[:12] in status_before
    bounded_decision, _ = affected._reach_decision(
        batch, ["tools/cli/helper.py"], current_head
    )
    assert bounded_decision is not None
    assert stale_head[:12] in bounded_decision.reason
    unresolved_decision, _ = affected._reach_decision(
        batch, ["src/unimported.py"], current_head
    )
    assert unresolved_decision is not None
    assert stale_head[:12] in (unresolved_decision.suite_problems or {})["unit"]

    # Run full batch regression; it must record all suites, prune the deleted module, and publish.
    code, out, err = _command(batch, capsys, "run")
    assert code == 0, out + err

    code, status_after, _ = _command(batch, capsys, "status")
    assert code == 0
    assert current_head[:12] in status_after
    assert stale_head[:12] not in status_after

    second = _second_clone(batch)
    assert reach.sync_from_origin(second) is True
    published = reach.load(second)
    assert published.head == current_head
    assert "backend/tests/test_deleted_legacy.py" not in published.modules
    assert "src/retained_edge.py" in published.modules[EARLY_UNIT]
    assert "src/app.py" in published.modules[UNIT]
    assert "src/app.py" in published.modules[INTEGRATION]
    assert "tools/cli/helper.py" in published.modules["tools/cli_tests/test_cli_fixture.py"]
    assert (
        "tools/cli/helper.py"
        in published.modules["tools/persona_harness_tests/test_harness_fixture.py"]
    )


def test_regression_runs_non_deferred_final_checks_and_guards_default_branch(
    batch: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`./adlc regression run` executes non-deferred `scope: final` browser checks
    (even when deferred from per-feature verification on a batch branch), records
    stopped browser checks as `not-run` (`incomplete`), and refuses narrowed check
    configuration on the default branch or `protected_branches`."""
    # Restore the real `verify.run_browser_suites` so the configured command executes.
    import importlib

    real_run_browser_suites = importlib.reload(verify).run_browser_suites
    monkeypatch.setattr(verify, "run_browser_suites", real_run_browser_suites)

    marker_path = batch.parent / "browser-ran.txt"
    cfg = yaml.safe_load((batch / ".adlc/config.yml").read_text(encoding="utf-8"))
    cfg["protected_branches"] = ["prod"]
    cfg["checks"] = {
        "commands": [
            {
                "name": "browser-e2e",
                "command": [
                    sys.executable,
                    "-c",
                    (
                        "import json, pathlib; "
                        f"pathlib.Path({str(marker_path)!r}).write_text('ran', encoding='utf-8'); "
                        "pathlib.Path('results.json').write_text("
                        "json.dumps({'cases': [{'status': 'passed'}, {'status': 'passed'}]}), "
                        "encoding='utf-8')"
                    ),
                ],
                "scope": "final",
                "results_json": "results.json",
                "redact_output": True,
            }
        ]
    }
    _write(
        batch,
        {
            ".gitignore": "__pycache__/\n.pytest_cache/\n.adlc-cache/\n.venv/\nresults.json\n",
            ".adlc/config.yml": yaml.safe_dump(cfg, sort_keys=False),
        },
    )
    main_head = _commit(batch, {}, "non-deferred browser-e2e on main")
    _push(batch)

    assert verify.deferred_check_names(batch) == ()
    assert regression.browser_suites(batch) == ("e2e",)
    code, out, err = _command(batch, capsys, "run")
    assert code == 0, out + err
    assert marker_path.read_text(encoding="utf-8") == "ran"
    recorded = regression._result(batch, main_head)
    assert recorded is not None
    assert recorded.result == "passed"
    assert recorded.browser is not None
    assert recorded.browser["e2e"].state == "finished"
    assert recorded.browser["e2e"].counts == {"passed": 2}
    assert "checks_not_run" not in json.loads(_origin_lines(batch, main_head)[0])

    # Stopped browser check records `not-run` (`incomplete`), not `failed`, while
    # an already-finished failure stays `finished` even if `heavy_run.stopping()` is true.
    stopped_res = regression._browser_result(
        verify.Check("browser-e2e", "fake", returncode=143, stopped="terminated")
    )
    assert stopped_res.state == "not-run"
    monkeypatch.setattr(heavy_run, "stopping", lambda: True)
    failed_res = regression._browser_result(
        verify.Check("browser-e2e", "fake", returncode=1, summaries=[{"failed": 1}])
    )
    assert failed_res.state == "finished"
    assert failed_res.counts == {"failed": 1}
    monkeypatch.setattr(heavy_run, "stopping", lambda: False)

    # Distinct final checks `e2e`, `browser-e2e`, and `API.smoke` produce distinct
    # valid `_BROWSER_SUITE_NAME` note keys without shadowing.
    cfg_multi = copy_multi = yaml.safe_load(
        (batch / ".adlc/config.yml").read_text(encoding="utf-8")
    )
    copy_multi["checks"]["commands"] = [
        {"name": "e2e", "command": ["true"], "scope": "final"},
        {"name": "browser-e2e", "command": ["true"], "scope": "final"},
        {"name": "API.smoke", "command": ["true"], "scope": "final"},
    ]
    _write(batch, {".adlc/config.yml": yaml.safe_dump(cfg_multi, sort_keys=False)})
    assert regression.browser_suites(batch) == ("e2e", "browser-e2e", "api-smoke")
    _git(batch, "checkout", "-q", "--", ".adlc/config.yml")

    # Narrowing checks on `main` (and detached HEAD at `origin/main`) is refused.
    cfg["checks"]["commands"][0]["enabled"] = False
    cfg["checks"]["pytest"] = {"integration": {"selection": "changed-tests"}}
    narrowed_main = _commit(
        batch,
        {".adlc/config.yml": yaml.safe_dump(cfg, sort_keys=False)},
        "accidentally narrow config on main",
    )
    _push(batch)
    code, out, err = _command(batch, capsys, "run")
    assert code != 0
    assert "requires full check configuration" in (out + err)
    _git(batch, "checkout", "-q", "--detach", narrowed_main)
    code, out, err = _command(batch, capsys, "run")
    assert code != 0
    assert "requires full check configuration" in (out + err)

    # Restore `main`, then create non-default `batch/new-pricing` with narrowed
    # feature verification: batch regression is permitted and still runs `browser-e2e`!
    _git(batch, "switch", "-q", "main")
    cfg_full = copy_cfg = yaml.safe_load(
        (batch / ".adlc/config.yml").read_text(encoding="utf-8")
    )
    copy_cfg["checks"]["commands"][0]["enabled"] = True
    copy_cfg["checks"]["pytest"] = {"integration": {"selection": "reach"}}
    _commit(
        batch,
        {".adlc/config.yml": yaml.safe_dump(cfg_full, sort_keys=False)},
        "restore full config on main",
    )
    _push(batch)

    _git(batch, "switch", "-q", "-c", "batch/new-pricing")
    cfg["checks"]["commands"][0]["enabled"] = False
    cfg["checks"]["pytest"] = {"integration": {"selection": "changed-tests"}}
    static_marker = batch.parent / "static-ran"
    cfg["checks"]["commands"].extend([
        {"name": "frontend-tests", "command": ["touch", str(static_marker)]},
        {"name": "API smoke", "command": ["false"], "scope": "static"},
        {"name": "API.smoke", "command": ["false"], "scope": "static"},
    ])
    batch_head = _commit(
        batch,
        {".adlc/config.yml": yaml.safe_dump(cfg, sort_keys=False)},
        "narrow per-feature checks on batch branch",
    )
    _git(batch, "push", "-q", "origin", "batch/new-pricing")
    marker_path.unlink(missing_ok=True)
    _git(batch, "checkout", "-q", "--detach", batch_head)
    code, out, err = _command(batch, capsys, "run")
    assert code == 0, out + err
    assert marker_path.read_text(encoding="utf-8") == "ran"
    batch_recorded = regression._result(batch, batch_head)
    assert batch_recorded is not None
    assert batch_recorded.result == "passed"
    assert batch_recorded.browser is not None
    assert batch_recorded.browser["e2e"].counts == {"passed": 2}
    assert not static_marker.exists()
    [line] = _origin_lines(batch, batch_head)
    omissions = regression.parse_attempt(line, batch_head).checks_not_run
    assert omissions.keys() == {"frontend-tests", "API%20smoke", "API.smoke"}
    assert all(omissions.values())

    # Remote note fields must not introduce arbitrary text into a report.
    for invalid in ({"check\npassed": omissions["frontend-tests"]}, {"check": "raw output"}):
        with pytest.raises(ValueError):
            regression.parse_attempt(
                json.dumps({**json.loads(line), "checks_not_run": invalid}), batch_head
            )

    # A failed prerequisite prevents the command from starting but still fails the batch.
    _git(batch, "switch", "-q", "batch/new-pricing")
    marker_path.unlink()
    cfg["checks"]["commands"][0]["prerequisite"] = ["false"]
    # A missing executable must not discard the completed suites or their note.
    missing = str(batch.parent / "missing-executable")
    cfg["checks"]["commands"].extend([
        {"name": "missing", "command": [missing], "scope": "final"},
        {
            "name": "selected", "command": [missing], "scope": "final",
            "selection": True, "results_json": "selected.json", "redact_output": True,
        },
    ])
    failed_head = _commit(
        batch, {".adlc/config.yml": yaml.safe_dump(cfg)}, "fail the prerequisite"
    )
    assert _command(batch, capsys, "run")[0] == 1
    assert not marker_path.exists()
    [failed_line] = _origin_lines(batch, failed_head)
    failed = regression.parse_attempt(failed_line, failed_head)
    assert failed.result == "failed"
    assert failed.checks_not_run["browser-e2e"]
    assert failed.checks_not_run["browser-e2e"] != omissions["frontend-tests"]
    assert failed.suites["unit"].counts["passed"]
    assert failed.checks_not_run["selected"] == failed.checks_not_run["missing"]
    assert failed.checks_not_run["missing"] != failed.checks_not_run["browser-e2e"]
    assert set(failed.browser_failed) == {"e2e", "missing", "selected"}
    assert missing not in failed_line
