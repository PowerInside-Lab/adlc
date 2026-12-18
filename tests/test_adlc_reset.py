"""The stage reset: a stuck attempt stops, its changes stay under a private
ref, and the stage starts again, at most three attempts in a chain.

The coordinator resets a stage without the operator's answer, so these cases
prove what it must never do: stop a worker that waits for the operator, lose
an answer, a completed phase, or staged work, or start a second worker after
an interrupted command (LT-320, `spec.md`, scope item 5).
"""

from __future__ import annotations

import io
import subprocess
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from _coordination_double import (
    PLAN,
    SLUG,
    TITLE,
    FakeOrca,
    _adlc,
    _done,
    _git,
    _interrupted_decision,
    _plan_worker,
    _review_worker,
    _shows_question,
    _write,
)

from adlc import (
    control,
    coordination,
    execution,
    lifecycle,
    linear,
    orca_cli,
    state,
    worker_observation,
    workflow_rules,
)
from adlc.state import StateError


class Clock:
    """One clock for the test: `state.now` and the coordinator read it, and
    only `tick` moves it, so two resets never share a ref instant."""

    def __init__(self) -> None:
        self.at = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)

    def __call__(self) -> str:
        return self.at.strftime(execution.INSTANT_FORMAT)

    def tick(self, minutes: int = 1) -> str:
        self.at += timedelta(minutes=minutes)
        return self()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(state, "now", clock)
    return clock


def _context(repo: Path, clock: Clock) -> coordination.WorkerCoordinator:
    return coordination.WorkerCoordinator(
        repo, SLUG, orca=FakeOrca(), out=io.StringIO(), clock=clock
    )


def _approved(repo: Path, clock: Clock) -> coordination.WorkerCoordinator:
    """The fixture feature after the specification approval, with no plan
    approval stop, so the plan and its review follow each other."""
    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ws = state.load(repo, SLUG)
    ws.state["workflow"] = {"reviews": "reviewed", "stops": "start-and-end"}
    state.save(ws)
    return _context(repo, clock)


def _begin_in_terminal(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    ctx: coordination.WorkerCoordinator,
    *argv: str,
) -> coordination.Assignment:
    """Run the assigned worker's `begin` from its Orca terminal, which binds
    the run's `seq` to the assignment."""
    assignment = ctx.driver.assignment
    assert assignment is not None
    with monkeypatch.context() as patch:
        patch.setattr(orca_cli, "Orca", lambda: ctx.orca)
        patch.setenv("ORCA_TERMINAL_HANDLE", assignment.terminal)
        assert _adlc(repo, "begin", *argv) == 0
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    bound = ctx.driver.assignment
    run = lifecycle.open_run(state.load(repo, SLUG).state)
    assert bound is not None and run is not None and bound.run_seq == run["seq"]
    return bound


def _plan_attempt(
    repo: Path, monkeypatch: pytest.MonkeyPatch, ctx: coordination.WorkerCoordinator
) -> coordination.Assignment:
    """A dispatched plan worker whose run is open and bound."""
    result = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert result["action"] == "await", result
    assignment = ctx.driver.assignment
    assert assignment is not None
    return _begin_in_terminal(
        repo, monkeypatch, ctx, "plan", SLUG, "--tool", assignment.tool
    )


def _reset(
    repo: Path, ctx: coordination.WorkerCoordinator, clock: Clock, reason: str
) -> dict[str, Any]:
    clock.tick()
    return coordination.reset_stage(
        repo, SLUG, orca=ctx.orca, reason=reason, context=ctx
    )


def _refs(repo: Path) -> list[str]:
    listed = _git(repo, "for-each-ref", "--format=%(refname)", "refs/adlc/reset")
    return listed.splitlines()


def _calls(ctx: coordination.WorkerCoordinator, name: str) -> list[tuple[Any, ...]]:
    return [call for call in ctx.orca.calls if call[0] == name]


def _decisions(repo: Path, prefix: str) -> list[dict[str, Any]]:
    return [
        d
        for d in state.load(repo, SLUG).state["decisions"]
        if str(d["question"]).startswith(prefix)
    ]


def _abandoned(repo: Path) -> list[dict[str, Any]]:
    record = state.load(repo, SLUG).state
    return [row for row in record["execution"] if row["kind"] == "abandoned"]


# --- the reset of a stage attempt ---------------------------------------------


def test_a_reset_abandons_only_the_bound_run_and_keeps_the_work_under_a_ref(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """Required case "uncommitted open run": the one record write abandons
    exactly the bound run and appends the decision; history, phases, other
    rows, and earlier decisions stay. The work is under the ref, the
    branch files are back at `HEAD`, and the lifecycle record keeps its
    current content. The replacement starts in a new terminal."""
    ctx = _approved(repo, clock)
    old = _plan_attempt(repo, monkeypatch, ctx)
    before = state.load(repo, SLUG).state
    # AD-597, keep-list 2: resetting preserves the captured identity too.
    identity = {
        key: lifecycle.open_run(before)[key] for key in ("model", "provider", "effort")
    }
    _write(repo, "src/app.py", "print('unfinished')\n")
    _git(repo, "add", "src/app.py")
    _write(repo, f"docs/features/{SLUG}/plan.md", "# draft\n")
    # A path that starts with `-` reaches Git as a path, never as an option.
    _write(repo, "-dash.txt", "dash\n")

    # A reason has no length limit, and its line breaks are joined.
    reason = "the plan worker stopped answering " + "after it printed nothing " * 15
    result = _reset(repo, ctx, clock, reason.replace(" after", "\nafter", 1))

    assert result["action"] == "await", result
    ref = result["reset"]["ref"]
    instant = clock().replace("-", "").replace(":", "")
    assert ref == f"refs/adlc/reset/{SLUG}/plan-{instant}"
    assert _refs(repo) == [ref]
    _git(repo, "check-ref-format", ref)
    assert _calls(ctx, "worker_stop") == [("worker_stop", old.dispatch_id)]
    new = ctx.driver.assignment
    assert new is not None and new.stage == "plan"
    assert new.dispatch_id != old.dispatch_id and new.terminal != old.terminal
    assert ctx.driver.stage_reset == {}
    assert ctx.driver.settlements[old.dispatch_id]["action"] == "stop"

    record = state.load(repo, SLUG).state
    assert [row["seq"] for row in _abandoned(repo)] == [old.run_seq]
    assert {key: _abandoned(repo)[0][key] for key in identity} == identity
    assert lifecycle.open_run(record) is None
    assert record["history"] == before["history"]
    assert record["phases"] == before["phases"]
    assert record["decisions"][:-1] == before["decisions"]
    decision = record["decisions"][-1]
    assert (decision["question"], decision["decided_by"], decision["class"]) == (
        "stage reset: plan",
        "agent",
        "engineering-local",
    )
    for text in (ref, reason.strip(), old.dispatch_id):
        assert text in decision["decision"]
    kept = [row for row in before["execution"] if row["seq"] != old.run_seq]
    assert [row for row in record["execution"] if row["kind"] != "abandoned"] == kept

    assert (repo / "src/app.py").read_text() == "print('one')\n"
    assert not (repo / f"docs/features/{SLUG}/plan.md").exists()
    assert not (repo / "-dash.txt").exists()
    assert _git(repo, "show", f"{ref}:-dash.txt") == "dash"
    assert _git(repo, "show", f"{ref}:src/app.py") == "print('unfinished')"
    assert _git(repo, "show", f"{ref}^2:src/app.py") == "print('unfinished')"
    assert _git(repo, "show", f"{ref}:docs/features/{SLUG}/plan.md") == "# draft"
    assert _git(repo, "status", "--porcelain", "--", "src") == ""
    assert _git(repo, "stash", "list") == ""


@pytest.mark.parametrize("leftover", [False, True])
def test_reset_preserves_spending_without_a_new_authorization(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: Clock,
    capsys: pytest.CaptureFixture[str],
    leftover: bool,
) -> None:
    """A reset retains the open stop, and a later start sees the same remainder."""
    ctx = _approved(repo, clock)
    _plan_worker(repo)(ctx.orca)
    _review_worker(repo)(ctx.orca)
    assert coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)["action"] == (
        "await"
    )
    assignment = ctx.driver.assignment
    assert assignment is not None and assignment.stage == "implement"
    old = _begin_in_terminal(
        repo, monkeypatch, ctx, "implement", SLUG, "--tool", assignment.tool
    )
    target = "http://127.0.0.1:8100"
    start = [
        "spend",
        "start",
        SLUG,
        "--kind",
        "acceptance",
        "--basis",
        "Selected tool ceilings; the stop is the available dollars.",
    ]
    start += [
        "--item",
        "instant-audit",
        "--account",
        "acme",
        "--target",
        target,
        "--units",
        "28",
        "--calls",
        "0",
    ]
    assert _adlc(repo, *start) == 0

    assert _reset(repo, ctx, clock, "the implement worker stopped")["action"] == (
        "await"
    )
    if leftover:
        ctx.driver.interrupted_assignment = {
            "run_seq": old.run_seq,
            "decision": {},
            "stage": "implement",
            "phases": list(old.phases),
            "reviews": [],
            "task_id": old.task_id,
            "dispatch_id": old.dispatch_id,
            "terminal": old.terminal,
            "request_id": old.request_id,
        }
        ctx.driver.save(ctx.state_path)
    new = ctx.driver.assignment
    assert new is not None and new.dispatch_id != old.dispatch_id
    _begin_in_terminal(repo, monkeypatch, ctx, "implement", SLUG, "--tool", new.tool)
    current = lifecycle.open_run(state.load(repo, SLUG).state)
    assert current is not None and current["seq"] != old.run_seq
    assert "replaces" not in current
    assert _adlc(repo, *start) == 1
    assert _adlc(repo, "spend", "end", SLUG, "P1", "--usd", "30") == 0
    assert _adlc(repo, *start) == 0
    record = state.load(repo, SLUG).state
    assert record["paid_runs"][0]["reserved"]["usd"] == "50"
    assert record["paid_runs"][1]["reserved"]["usd"] == "20"
    assert record["paid_runs"][1]["run"] == current["seq"]


@pytest.mark.parametrize("variant", ["staged-only", "staged-new", "both"])
def test_the_ref_keeps_the_staged_and_the_working_tree_versions(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, variant: str
) -> None:
    """F9: the real index can hold content the working tree lost. The ref
    keeps the staged version at `<ref>^2` and the working tree at `<ref>`,
    and the replacement starts with neither outside the lifecycle files."""
    ctx = _approved(repo, clock)
    _plan_attempt(repo, monkeypatch, ctx)
    path = "src/new.py" if variant == "staged-new" else "src/app.py"
    _write(repo, path, "staged\n")
    _git(repo, "add", path)
    if variant == "staged-only":
        _write(repo, path, "print('one')\n")
    elif variant == "staged-new":
        (repo / path).unlink()
    else:
        _write(repo, path, "working\n")

    ref = _reset(repo, ctx, clock, "the plan worker reported failure")["reset"]["ref"]

    assert _git(repo, "show", f"{ref}^2:{path}") == "staged"
    working = subprocess.run(
        ["git", "show", f"{ref}:{path}"], cwd=repo, capture_output=True, text=True
    )
    expected = {"staged-only": "print('one')", "both": "working"}.get(variant)
    if expected is None:
        assert working.returncode != 0
    else:
        assert working.stdout.strip() == expected
    workspace = f"docs/features/{SLUG}/"
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True
    )
    left = [line[3:] for line in status.stdout.splitlines()]
    assert left and all(
        name.removeprefix(workspace) in coordination.RESET_KEPT for name in left
    ), left
    assert ctx.driver.assignment is not None and ctx.driver.assignment.dispatch_id


def test_an_unmerged_index_holds_before_the_ref_and_the_rerun_resumes(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """`git write-tree` cannot record an index with a merge in progress: the
    reset holds before any ref, names the merge repair for the coordinator,
    and the repeated command resumes the saved reset."""
    ctx = _approved(repo, clock)
    old = _plan_attempt(repo, monkeypatch, ctx)
    git_dir = Path(_git(repo, "rev-parse", "--absolute-git-dir"))
    (git_dir / "MERGE_HEAD").write_text(state.head(repo) + "\n")

    held = _reset(repo, ctx, clock, "the plan worker stopped answering")

    assert held["action"] == "held"
    assert _refs(repo) == []
    assert ctx.driver.stage_reset["dispatch_id"] == old.dispatch_id
    assert ctx.driver.assignment is None
    planned = coordination.next_assignment(repo, SLUG, context=ctx)
    assert planned["action"] == "held"
    (git_dir / "MERGE_HEAD").unlink()
    result = coordination.reset_stage(
        repo, SLUG, orca=ctx.orca, reason="another reason", context=ctx
    )
    assert result["action"] == "await", result
    assert len(_refs(repo)) == 1
    assert len(_decisions(repo, "stage reset: plan")) == 1
    assert len(_calls(ctx, "worker_start")) == 2


def test_a_worker_that_waits_for_the_operator_is_never_reset(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """A shown question with no answer refuses before any change: no stop,
    no ref, and the driver file and the record unchanged. The reason is no
    exit proof, so the live worker's exit check cannot hold the reset first."""
    ctx = _approved(repo, clock)
    old = _plan_attempt(repo, monkeypatch, ctx)
    _shows_question(repo, old.terminal, ctx.orca)
    ctx.driver.save(ctx.state_path)
    record = repo / f"docs/features/{SLUG}/adlc.yml"
    before = (ctx.state_path.read_bytes(), record.read_bytes())

    held = _reset(repo, ctx, clock, "the plan worker stopped answering")

    assert held["action"] == "held"
    assert not _calls(ctx, "worker_stop")
    assert _refs(repo) == []
    assert (ctx.state_path.read_bytes(), record.read_bytes()) == before


def test_a_reset_closes_its_own_terminal_when_orca_cannot_prove_the_stop(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """A settled worker in a terminal that ADLC created keeps a stale live
    status, and `worker-stop` changes nothing: the reset closes that terminal
    and continues once Orca no longer lists it. A close that leaves it listed
    holds the reset with no ref."""
    ctx = _approved(repo, clock)
    ctx.policy.harnesses["claude-code"] = replace(
        ctx.policy.harnesses["claude-code"], orca_agent=""
    )
    old = _plan_attempt(repo, monkeypatch, ctx)
    assert old.created_terminal and old.terminal in ctx.orca.terminals
    stale = replace(
        ctx.orca.dispatches[old.dispatch_id],
        state="failed",
        liveness="live",
        liveness_reason="stale_status",
    )
    ctx.orca.shown[old.dispatch_id] = stale

    def settled(dispatch_id: str) -> dict[str, Any]:
        ctx.orca.calls.append(("worker_stop", dispatch_id))
        return {"dispatchId": dispatch_id, "alreadySettled": True}

    monkeypatch.setattr(ctx.orca, "worker_stop", settled)
    monkeypatch.setattr(
        ctx.orca,
        "terminal_close",
        lambda handle: ctx.orca.calls.append(("terminal_close", handle)),
    )
    monkeypatch.setattr(coordination, "TERMINAL_CLOSE_SECONDS", 0.0)

    result = _reset(repo, ctx, clock, "the plan worker reported failure")

    assert _calls(ctx, "terminal_close") == [("terminal_close", old.terminal)]
    assert result["action"] == "held"
    assert _refs(repo) == []
    assert ctx.driver.assignment is not None
    assert ctx.driver.assignment.dispatch_id == old.dispatch_id


@pytest.mark.parametrize(
    "reason", ["first line\nlin_api_" + "a" * 32, "lin_api_" + "a" * 32]
)
def test_a_reason_that_is_not_one_safe_line_is_refused(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, reason: str
) -> None:
    ctx = _approved(repo, clock)
    _plan_attempt(repo, monkeypatch, ctx)
    before = ctx.state_path.read_bytes()
    with pytest.raises(StateError):
        coordination.reset_stage(repo, SLUG, orca=ctx.orca, reason=reason, context=ctx)
    assert ctx.state_path.read_bytes() == before
    assert not _calls(ctx, "worker_stop")


def test_an_open_run_of_another_assignment_holds_and_changes_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    ctx = _approved(repo, clock)
    old = _plan_attempt(repo, monkeypatch, ctx)
    ctx.driver.assignment = replace(old, run_seq=old.run_seq + 7)
    ctx.driver.save(ctx.state_path)
    record = repo / f"docs/features/{SLUG}/adlc.yml"
    before = (ctx.state_path.read_bytes(), record.read_bytes())

    held = _reset(repo, ctx, clock, "the plan worker stopped answering")

    assert held["action"] == "held"
    assert (ctx.state_path.read_bytes(), record.read_bytes()) == before
    assert not _calls(ctx, "worker_stop") and _refs(repo) == []


# --- a failed report whose completion inspection did not finish ------------------

FAILED_REASON = "the plan worker reported failure"


def _failed_after_completion(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, outcome: str = "failed"
) -> tuple[coordination.WorkerCoordinator, coordination.Assignment, dict[str, Any]]:
    """LT-568: a plan worker committed its completion and then reported
    `outcome`, and its turn stays open. `after-wake` saved
    the report as intake and stopped at the completion inspection; the
    plan-review that follows runs in an Orca terminal."""

    ctx = _approved(repo, clock)
    _review_by(repo, "codex")
    old = _plan_attempt(repo, monkeypatch, ctx)
    _write(repo, f"docs/features/{SLUG}/plan.md", PLAN)
    finish = ["finish", SLUG, "--verdict", "planned", "--notes", "Planned."]
    document = f"plan=docs/features/{SLUG}/plan.md"
    assert _adlc(repo, *finish, "--tool", old.tool, "--document", document) == 0
    assert _adlc(repo, "commit", SLUG, "--message", "plan(demo): planned") == 0
    assess = worker_observation.assessment
    monkeypatch.setattr(
        worker_observation,
        "assessment",
        lambda ctx, assignment, record, **kwargs: (
            worker_observation.ExecutionEvidence(
                "active", old.dispatch_id, worker_observation.OPEN_TURN_REASON
            )
            if assignment.dispatch_id == old.dispatch_id
            else assess(ctx, assignment, record, **kwargs)
        ),
    )
    monkeypatch.setattr(coordination, "TURN_END_SECONDS", 0)
    ctx.orca.inbox.append(_done(old.dispatch_id, "could not finish", outcome))
    wake = coordination.after_wake(repo, SLUG, orca=ctx.orca)
    assert wake["stopped_at"] == "execution-inspection", wake
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    saved = ctx.driver.assignment
    assert ctx.driver.intake and saved is not None and saved.accepted
    assert saved.report_outcome == outcome
    return ctx, old, wake


def test_after_wake_names_the_reset_for_a_failed_report_with_an_inspection_gap(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """LT-568: `after-wake` named the inspection retry and the reset held for
    `after-wake`, so the stage did not move. The `execution-inspection` stop
    of a failed report names the reset and not the retry."""
    _ctx, _old, wake = _failed_after_completion(repo, monkeypatch, clock)

    assert coordination._reset_command(SLUG, FAILED_REASON) in wake["next"]
    assert "verify-completion" not in wake["next"]


def test_a_failed_report_with_unavailable_evidence_resets_the_stage(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """Done when 4: with the saved intake, the reset stops the worker once,
    proves its exit, writes one decision that states the inspection gap, and
    launches what `plan` directs. A reset interrupted after its record write
    resumes into the same ref, decision, and start."""
    ctx, old, _wake = _failed_after_completion(repo, monkeypatch, clock)
    starts = len(_calls(ctx, "worker_start"))
    pair = state._save_pair

    def interrupt_pair(ws: Any) -> None:
        pair(ws)
        raise OSError("interrupted reset")

    with monkeypatch.context() as patch:
        patch.setattr(state, "_save_pair", interrupt_pair)
        with pytest.raises(OSError, match="interrupted reset"):
            _reset(repo, ctx, clock, FAILED_REASON)

    result = _reset(repo, ctx, clock, FAILED_REASON)

    assert result["action"] == "await", result
    assert _calls(ctx, "worker_stop") == [("worker_stop", old.dispatch_id)]
    assert len(_refs(repo)) == 1
    assert len(_decisions(repo, "stage reset: plan")) == 1
    assert len(_calls(ctx, "worker_start")) == starts + 1
    new = ctx.driver.assignment
    assert new is not None and new.dispatch_id != old.dispatch_id
    assert ctx.driver.intake == {} and ctx.driver.stage_reset == {}


@pytest.mark.parametrize(
    "error",
    [
        coordination.Stop,
        StateError,
        lambda text: orca_cli.OrcaError(
            ("orchestration", "worker-show"), exit_code=1, message=text
        ),
    ],
    ids=["stop", "state-error", "orca-error"],
)
def test_a_failed_report_whose_inspection_raises_resets_the_stage(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: Clock,
    error: Callable[[str], Exception],
) -> None:
    """Both inspection calls of the reset, of the saved intake and of the
    completion, raise: the reset proceeds instead of holding or leaving the
    command, and the decision states the error with each credential shape
    replaced, an assignment together with its value."""
    ctx, old, _wake = _failed_after_completion(repo, monkeypatch, clock)
    key = "lin_api_" + "a" * 24

    def raises(*args: Any, **kwargs: Any) -> coordination.Verdict:
        raise error(f"inspection broke near {key}")

    monkeypatch.setattr(coordination, "_completed_verdict", raises)

    result = _reset(repo, ctx, clock, FAILED_REASON)

    assert result["action"] == "await", result
    assert _calls(ctx, "worker_stop") == [("worker_stop", old.dispatch_id)]
    [decision] = _decisions(repo, "stage reset: plan")
    assert "inspection broke near" in decision["decision"]
    assert key not in decision["decision"]
    assert linear.CREDENTIAL_PLACEHOLDER in decision["decision"]


def test_a_failed_report_reset_still_holds_when_orca_cannot_prove_the_stop(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """The inspection gap lifts only the inspection holds: a stop whose exit
    Orca cannot prove holds the reset, with no ref, decision, or start."""
    ctx, old, _wake = _failed_after_completion(repo, monkeypatch, clock)
    starts = len(_calls(ctx, "worker_start"))

    def unproved(dispatch_id: str) -> dict[str, Any]:
        ctx.orca.calls.append(("worker_stop", dispatch_id))
        return {"dispatchId": dispatch_id, "state": "stopping"}

    monkeypatch.setattr(ctx.orca, "worker_stop", unproved)

    held = _reset(repo, ctx, clock, FAILED_REASON)

    assert held["action"] == "held", held
    assert _refs(repo) == []
    assert _decisions(repo, "stage reset: plan") == []
    assert len(_calls(ctx, "worker_start")) == starts
    assert ctx.driver.assignment is not None
    assert ctx.driver.assignment.dispatch_id == old.dispatch_id


def test_a_waiting_worker_with_a_failed_report_is_never_reset(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    ctx, old, _wake = _failed_after_completion(repo, monkeypatch, clock)
    _shows_question(repo, old.terminal, ctx.orca)

    held = _reset(repo, ctx, clock, FAILED_REASON)

    assert held["action"] == "held", held
    assert not _calls(ctx, "worker_stop")
    assert _refs(repo) == []
    assert ctx.driver.assignment is not None
    assert ctx.driver.assignment.dispatch_id == old.dispatch_id


# --- a failed report that names a decision of the operator ----------------------


def _blocked_worker(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> tuple[coordination.WorkerCoordinator, coordination.Assignment]:
    """LT-759: a live plan worker opened its questions, which bound to its
    assignment, and reported failure; the questions still wait."""
    ctx, old = _interrupted_decision(repo, monkeypatch, wait=True, live=True)
    ctx.clock = clock
    old.report_at = clock()
    ctx.driver.save(ctx.state_path)
    return ctx, old


def _operator_answers(repo: Path, assignment: coordination.Assignment) -> None:
    for identifier in assignment.decision["question_ids"]:
        argv = ["question", "answer", SLUG, identifier, "--decision", "Proceed"]
        assert _adlc(repo, *argv, "--by", "user", "--default-accepted", "true") == 0


def _plan_answer(repo: Path, ctx: coordination.WorkerCoordinator) -> dict[str, Any]:
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    return coordination.next_assignment(repo, SLUG, context=ctx)


def _resets(repo: Path) -> list[dict[str, Any]]:
    return _decisions(repo, "stage reset")


def test_a_failed_report_with_a_waiting_bound_question_starts_no_reset(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    ctx, old = _blocked_worker(repo, monkeypatch, clock)

    answer = _plan_answer(repo, ctx)
    held = _reset(repo, ctx, clock, FAILED_REASON)

    assert answer["action"] == "await", answer
    assert held["action"] == "held"
    assert not _calls(ctx, "worker_stop") and _refs(repo) == []
    assert _resets(repo) == []


def test_after_the_answer_the_live_worker_continues_and_no_reset_starts(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    ctx, old = _blocked_worker(repo, monkeypatch, clock)
    clock.tick()
    _operator_answers(repo, old)

    answer = _plan_answer(repo, ctx)

    assert answer["action"] == "await", answer
    assert coordination._reset_chain(state.load(repo, SLUG).state, "plan") == []
    assert not _calls(ctx, "worker_stop") and _refs(repo) == []


def test_after_the_answer_an_exited_worker_is_recovered_without_a_reset(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    ctx, old = _blocked_worker(repo, monkeypatch, clock)
    clock.tick()
    _operator_answers(repo, old)
    ctx.orca.shown[old.dispatch_id] = replace(
        ctx.orca.shown[old.dispatch_id], liveness="exited"
    )

    answer = _plan_answer(repo, ctx)

    assert answer["action"] == "start", answer
    assert _resets(repo) == []


def _report_failure(
    repo: Path,
    ctx: coordination.WorkerCoordinator,
    assignment: coordination.Assignment,
    *,
    message_id: str,
    sent_at: str,
) -> coordination.Assignment:
    """The coordinator judges one failed report of the worker and returns the
    assignment as it saved it."""
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    message = orca_cli.Message(
        id=message_id,
        type="worker_done",
        subject="done",
        body="needs a decision",
        payload={"dispatchId": assignment.dispatch_id, "outcome": "failed"},
        created_at=sent_at,
    )
    coordination._judge(ctx, SLUG, ctx.orca, message, stale=False, unknown=False)
    saved = coordination.DriverState.load(ctx.state_path, SLUG, str(repo)).assignment
    assert saved is not None
    return saved


def test_a_report_sent_before_the_answer_is_judged_by_its_send_time(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """The coordinator may consume the report after the operator answered; the
    answer still followed the report, so the worker continues with no reset."""
    ctx, old = _blocked_worker(repo, monkeypatch, clock)
    sent = clock()
    clock.tick()
    _operator_answers(repo, old)
    clock.tick()

    saved = _report_failure(repo, ctx, old, message_id="report-1", sent_at=sent)

    assert saved.report_at == sent
    assert coordination.answered_after_failure(state.load(repo, SLUG).state, saved)


def test_a_replay_of_the_same_report_keeps_its_send_time(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    ctx, old = _blocked_worker(repo, monkeypatch, clock)
    sent = clock()
    _report_failure(repo, ctx, old, message_id="report-1", sent_at=sent)
    clock.tick()
    _operator_answers(repo, old)
    clock.tick()

    saved = _report_failure(repo, ctx, old, message_id="report-1", sent_at=sent)

    assert saved.report_at == sent
    assert coordination.answered_after_failure(state.load(repo, SLUG).state, saved)


# --- critics ---------------------------------------------------------------------


def _review_by(repo: Path, *tools: str, model: dict[str, str] | None = None) -> None:
    ws = state.load(repo, SLUG)
    ws.state["runners"]["review"] = list(tools)
    if model is not None:
        ws.state["runners"]["review_model"] = model
    state.save(ws)


def test_a_headless_critic_whose_open_run_differs_holds_and_changes_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    ctx = _approved(repo, clock)
    _plan_worker(repo)(ctx.orca)
    ctx.driver.assignment = coordination.Assignment(
        stage="plan-review",
        kind="critic",
        tool="grok",
        model="grok-4.7",
        effort="high",
        log=f"docs/features/{SLUG}/.critic-plan-review-req.log",
        request_id="req",
    )
    ctx.driver.save(ctx.state_path)
    monkeypatch.setattr(coordination, "_started_at", lambda pid: "")
    assert _adlc(repo, "begin", "plan-review", SLUG, "--tool", "codex") == 0
    record = repo / f"docs/features/{SLUG}/adlc.yml"
    before = (ctx.state_path.read_bytes(), record.read_bytes())

    held = _reset(repo, ctx, clock, "the headless plan-review critic exited")

    assert held["action"] == "held"
    assert (ctx.state_path.read_bytes(), record.read_bytes()) == before


# --- the first specification -----------------------------------------------------


def _first_specification(
    repo: Path,
    clock: Clock,
    tool: str = "claude-code",
    model: str = "claude-opus-5-5",
) -> coordination.WorkerCoordinator:
    """A new feature whose workspace is not on the branch: its specification
    worker on `tool` is dispatched and has not run `begin`."""
    _git(repo, "rm", "-r", "-q", f"docs/features/{SLUG}")
    _git(repo, "commit", "-qm", "the feature is not started")
    default = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    _git(repo, "update-ref", f"refs/remotes/{default}", "HEAD")
    _git(repo, "update-ref", f"refs/heads/{default.removeprefix('origin/')}", "HEAD")
    ctx = _context(repo, clock)
    ctx.driver.start = {
        "title": TITLE,
        "description": "Request.",
        "build": tool,
        "specification": {"tool": tool, "model": model, "effort": "high"},
    }
    ctx.workspace_dir.mkdir(parents=True, exist_ok=True)
    ctx.driver.save(ctx.state_path)
    assert (
        coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)["action"] == "await"
    )
    return ctx


@pytest.mark.parametrize("began", [True, False])
def test_a_first_specification_reset_keeps_its_untracked_record(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, began: bool
) -> None:
    """Required case "untracked first specification": the untracked record
    stays and validates with the abandoned run and the reset decision, an
    untracked `spec.md` is in the ref and gone from the tree, and the
    replacement's `begin` reads the record. Before any `begin`, the reset
    writes an untitled record with no rows."""
    ctx = _first_specification(repo, clock)
    begin = ("specification", SLUG, "--tool", "claude-code", "--title", TITLE)
    if began:
        _begin_in_terminal(repo, monkeypatch, ctx, *begin, "--unlinked")
        _write(repo, f"docs/features/{SLUG}/spec.md", "# spec draft\n")
    record = repo / f"docs/features/{SLUG}/adlc.yml"
    assert _git(repo, "ls-files", "--", str(record)) == ""

    result = _reset(repo, ctx, clock, "no sign of work for 15 minutes")

    assert result["action"] == "await", result
    ws = state.load(repo, SLUG)
    assert state.problems(ws) == []
    assert ws.state["history"] == []
    assert [d["question"] for d in ws.state["decisions"]][-1] == (
        "stage reset: specification"
    )
    if began:
        assert ws.state["title"] == TITLE
        assert [row["stage"] for row in _abandoned(repo)] == ["specification"]
        ref = result["reset"]["ref"]
        spec = f"docs/features/{SLUG}/spec.md"
        assert _git(repo, "show", f"{ref}:{spec}") == "# spec draft"
        assert not (repo / spec).exists()
    else:
        assert ws.state["title"] == "" and ws.state["execution"] == []
    assert _git(repo, "ls-files", "--", str(record)) == ""
    _begin_in_terminal(repo, monkeypatch, ctx, *begin, "--unlinked")
    run = lifecycle.open_run(state.load(repo, SLUG).state)
    assert run is not None and run["stage"] == "specification"


@pytest.mark.parametrize(
    ("tool", "model"),
    [
        ("claude-code", "claude-fable-5-2"),
        ("codex", "gpt-6-astra"),
        ("antigravity", "gemini-4-carbon"),
    ],
)
def test_a_begun_first_specification_switches_after_its_usage_limit(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, tool: str, model: str
) -> None:
    """Keep-list item 5: the usage-limit switch of a begun first
    specification on each build harness stops that worker and starts the
    specification on another; the record it writes keeps no history and
    validates, so the replacement can begin (code-review F9: the record
    check accepted only Claude Code, and the switch wrote nothing)."""
    from test_adlc_coordination import LIMIT_LINES

    monkeypatch.setenv("ADLC_LAUNCH_TOOL", tool)
    monkeypatch.setenv("ADLC_LAUNCH_MODEL", model)
    monkeypatch.setenv("ADLC_LAUNCH_EFFORT", "high")
    ctx = _first_specification(repo, clock, tool, model)
    begin = ("specification", SLUG, "--tool", tool, "--title", TITLE, "--unlinked")
    old = _begin_in_terminal(repo, monkeypatch, ctx, *begin)
    ctx.orca.screens[old.terminal] = [LIMIT_LINES[tool]]

    result = coordination.switch_after_usage_limit(
        repo, SLUG, orca=ctx.orca, context=ctx
    )

    assert result["action"] == "await", result
    ws = state.load(repo, SLUG)
    assert state.problems(ws) == []
    assert ws.state["history"] == []
    assert [row["tool"] for row in _abandoned(repo)] == [tool]
    new = ctx.driver.assignment
    assert new is not None and new.stage == "specification" and new.tool != tool


# --- the hang trigger ------------------------------------------------------------


def _silent_worker(repo: Path, clock: Clock) -> coordination.WorkerCoordinator:
    ctx = _context(repo, clock)
    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx.driver.assignment = coordination.Assignment(
        stage="plan",
        tool="claude-code",
        terminal="term_worker",
        task_id="task_worker",
        dispatch_id="ctx_worker",
        started=clock(),
    )
    ctx.orca.terminals["term_worker"] = orca_cli.Terminal("term_worker")
    ctx.orca.shown["ctx_worker"] = orca_cli.Dispatch(
        "ctx_worker",
        task_id="task_worker",
        terminal="term_worker",
        state="running",
        liveness="live",
    )
    ctx.driver.save(ctx.state_path)
    return ctx


def _action(repo: Path, ctx: coordination.WorkerCoordinator) -> str:
    return str(coordination.next_assignment(repo, SLUG, context=ctx)["action"])


def test_an_exit_reset_is_cancelled_when_the_worker_is_alive_again(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    ctx = _approved(repo, clock)
    old = _plan_attempt(repo, monkeypatch, ctx)
    reason = coordination.EXIT_REASON.format(stage="plan")
    held = _reset(repo, ctx, clock, reason)
    assert held["action"] == "held"
    assert old.dispatch_id in ctx.orca.live
    assert not _calls(ctx, "worker_stop") and _refs(repo) == []


def test_a_worker_that_waits_for_the_operator_stays_awaited(
    repo: Path, clock: Clock
) -> None:
    ctx = _silent_worker(repo, clock)
    assert ctx.driver.assignment is not None
    _shows_question(repo, ctx.driver.assignment.terminal, ctx.orca)
    assert _action(repo, ctx) == "await"
    clock.tick(30)
    answer = coordination.next_assignment(repo, SLUG, context=ctx)
    assert answer["action"] == "await" and answer["waiting_for_operator"]


# --- the absent start ----------------------------------------------------------
#
# A `worker-start` whose answer was lost leaves a requested assignment with no
# Dispatch. The coordinator removes it only when Orca proves, for that exact
# request, that no worker started (LT-320, `spec.md`, scope item 7).

LOST = orca_cli.OrcaError(("test",), exit_code=1, message="lost answer")


def _lost_start(
    repo: Path, ctx: coordination.WorkerCoordinator, *, created: bool = False
) -> coordination.Assignment:
    """A plan start whose `worker-start` failed before Orca saved the request:
    `request-show` answers `absent`, and the Run lists no Dispatch of it.
    `created` starts it in a terminal that ADLC creates with the launch
    command, as for a harness with no Orca agent."""
    if created:
        harness = ctx.policy.harnesses["claude-code"]
        ctx.policy.harnesses["claude-code"] = replace(harness, orca_agent="")
    ctx.orca.fail_start = LOST
    held = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert held["action"] == "held", held
    assignment = ctx.driver.assignment
    assert assignment is not None and assignment.step == "requested"
    assert assignment.created_terminal is created and not ctx.orca.dispatches
    return assignment


def _agent_terminal(repo: Path, ctx: coordination.WorkerCoordinator, handle: str):
    """An agent terminal of the feature's worktree, as Orca lists it."""
    ctx.orca.terminals[handle] = orca_cli.Terminal(
        handle, worktree_path=str(repo.resolve()), agent_identity="claude"
    )


def test_the_requests_own_terminal_is_closed_before_the_proof_holds(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """An agent in the terminal that ADLC created for the request runs the
    launch command and received no task: the proof closes that terminal and
    holds only when Orca no longer lists it; a close that leaves it listed
    keeps the assignment."""
    ctx = _approved(repo, clock)
    lost = _lost_start(repo, ctx, created=True)
    _agent_terminal(repo, ctx, lost.terminal)
    monkeypatch.setattr(
        ctx.orca,
        "terminal_close",
        lambda handle: ctx.orca.calls.append(("terminal_close", handle)),
    )

    result = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)

    assert _calls(ctx, "terminal_close") == [("terminal_close", lost.terminal)]
    current = ctx.driver.assignment
    assert current is not None
    assert result["action"] == "held"
    assert current.request_id == lost.request_id
    assert len(_calls(ctx, "worker_start")) == 1


def _fail(command: str, code: str) -> Callable[..., Any]:
    """An Orca read that fails with `code` and a message that only Orca
    wrote, which no recorded text may repeat."""

    def failing(*args: Any, **kwargs: Any) -> Any:
        raise orca_cli.OrcaError(
            ("orchestration", command),
            exit_code=1,
            code=code,
            message="text that Orca printed: sk-live-1234567890abcdef",
        )

    return failing


@pytest.mark.parametrize(
    "gap",
    [
        "none",
        "orca-error",
        "pending",
        "unverifiable",
        "repeated-cursor",
        "request-dispatch",
        "saved-terminal-dispatch",
        "unexplained-terminal",
    ],
)
def test_unavailable_or_conflicting_evidence_is_no_proof(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, gap: str
) -> None:
    """Required case "evidence unavailable or conflicting": each gap names the
    missing evidence, and the request's own terminal stays open. The text
    holds Orca's stable code, never its message. The `none` control proves
    the same start without a gap, so each reason comes from its gap."""
    ctx = _approved(repo, clock)
    lost = _lost_start(repo, ctx, created=True)
    _agent_terminal(repo, ctx, lost.terminal)
    request = lost.request_id
    if gap == "orca-error":
        monkeypatch.setattr(
            ctx.orca, "request_show", _fail("request-show", "runtime_unavailable")
        )
    elif gap in ("pending", "unverifiable"):
        ctx.orca.requests[request] = orca_cli.Request(request, gap)
    elif gap == "repeated-cursor":
        monkeypatch.setattr(
            ctx.orca, "worker_list_all", _fail("worker-list", "incomplete_list")
        )
    elif gap == "unexplained-terminal":
        _agent_terminal(repo, ctx, "term_other")
    elif gap != "none":
        found = (
            orca_cli.Dispatch("ctx_found", request_id=request)
            if gap == "request-dispatch"
            else orca_cli.Dispatch("ctx_found", terminal=lost.terminal)
        )
        ctx.orca.dispatches[found.dispatch_id] = found
        ctx.orca.live.add(found.dispatch_id)

    reason = coordination._absent_start_proved(ctx, lost)

    if gap == "none":
        assert reason == ""
        return
    assert reason
    assert "sk-live" not in reason
    assert not _calls(ctx, "terminal_close")
    assert lost.terminal in ctx.orca.terminals


def test_repeated_launches_without_the_proof_hold_without_exhaustion(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """Repeated launches without the proof keep the assignment held without
    writing an exhaustion decision, and Orca's own message, which can hold a
    credential, never leaks into the reason."""
    ctx = _approved(repo, clock)
    lost = _lost_start(repo, ctx)
    monkeypatch.setattr(
        ctx.orca, "request_show", _fail("request-show", "runtime_unavailable")
    )

    first = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert first["action"] == "held"
    assert "sk-live" not in first["reason"]
    assert not _decisions(repo, "stage reset")

    clock.tick()
    second = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert second["action"] == "held"
    assert "sk-live" not in second["reason"]
    assert not _decisions(repo, "stage reset")
    assignment = ctx.driver.assignment
    assert assignment is not None and assignment.request_id == lost.request_id


@pytest.mark.parametrize("command", ["drop", "reset"])
def test_drop_and_reset_remove_an_absent_start_only_with_its_proof(
    repo: Path, clock: Clock, command: str
) -> None:
    """`assignment drop` and the stage reset use the same proof for an
    assignment with no Dispatch: without it they keep the start."""
    ctx = _approved(repo, clock)
    lost = _lost_start(repo, ctx)
    _agent_terminal(repo, ctx, "term_other")
    if command == "drop":
        result = coordination.drop_assignment(repo, SLUG, orca=ctx.orca)
        ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
        assert result["dropped"] is False
    else:
        result = _reset(repo, ctx, clock, "the requested plan start holds")
        assert result["action"] == "held"
        assert not _decisions(repo, "stage reset")
    assignment = ctx.driver.assignment
    assert assignment is not None and assignment.request_id == lost.request_id
    assert not _calls(ctx, "worker_stop")


def _uncommitted_plan(
    repo: Path, monkeypatch: pytest.MonkeyPatch, ctx: coordination.WorkerCoordinator
) -> coordination.Assignment:
    """A plan worker that ran `finish` and has not committed."""

    attempt = _plan_attempt(repo, monkeypatch, ctx)
    _write(repo, f"docs/features/{SLUG}/plan.md", PLAN)
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "planned",
            "--notes",
            "Planned.",
            "--tool",
            attempt.tool,
            "--document",
            f"plan=docs/features/{SLUG}/plan.md",
        )
        == 0
    )
    return attempt


def test_reset_of_an_uncommitted_completion_restores_the_committed_record(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:

    ctx = _approved(repo, clock)
    # The approval is committed before the worker starts, as in a driven run.
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "approve the specification")
    committed = state.load(repo, SLUG).state["history"]
    old = _uncommitted_plan(repo, monkeypatch, ctx)
    assert len(state.load(repo, SLUG).state["history"]) == len(committed) + 1
    ctx.orca.live.discard(old.dispatch_id)

    result = _reset(repo, ctx, clock, "the plan worker exited before its commit")

    assert result["action"] == "await", result
    record = state.load(repo, SLUG).state
    assert record["history"] == committed
    assert not record["documents"].get("plan")
    assert workflow_rules.derive_next_stage(record).stage == "plan"
    assert not (repo / f"docs/features/{SLUG}/plan.md").exists()
    (ref,) = _refs(repo)
    dropped = yaml.safe_load(_git(repo, "show", f"{ref}:docs/features/{SLUG}/adlc.yml"))
    assert [e["stage"] for e in dropped["history"]][-1] == "plan"
    assert record["decisions"][-1]["question"] == "stage reset: plan"


def test_reset_holds_a_live_worker_with_an_uncommitted_completion(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    ctx = _approved(repo, clock)
    old = _uncommitted_plan(repo, monkeypatch, ctx)
    before = state.load(repo, SLUG).state["history"]

    result = _reset(repo, ctx, clock, "stuck")

    assert result["action"] == "held", result
    assert not _calls(ctx, "worker_stop")
    assert state.load(repo, SLUG).state["history"] == before
    assert ctx.driver.assignment is not None
    assert ctx.driver.assignment.dispatch_id == old.dispatch_id
    assert not _refs(repo)


@pytest.mark.parametrize("interrupt", [False, True])
def test_uncommitted_completion_reset_retains_grants_and_unknown_reservations(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, interrupt: bool
) -> None:
    from adlc import spending

    ctx = _approved(repo, clock)
    _plan_worker(repo)(ctx.orca)
    _review_worker(repo)(ctx.orca)
    committed = state.load(repo, SLUG).state["history"]
    assert (
        coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)["action"] == "await"
    )
    assignment = ctx.driver.assignment
    assert assignment is not None
    _begin_in_terminal(
        repo, monkeypatch, ctx, "implement", SLUG, "--tool", assignment.tool
    )
    assert (
        _adlc(
            repo,
            "question",
            "add",
            SLUG,
            "paid-run: Add USD 3?",
            "--class",
            "product",
            "--default",
            "do not increase",
        )
        == 0
    )
    question = state.load(repo, SLUG).state["open_questions"][-1]["id"]
    assert (
        _adlc(
            repo,
            "spend",
            "authorize",
            SLUG,
            "--question",
            question,
            "--additional-usd",
            "3",
            "--decision",
            "Yes, add USD 3.",
            "--default-accepted",
            "false",
        )
        == 0
    )
    assert (
        _adlc(
            repo,
            "spend",
            "start",
            SLUG,
            "--item",
            "audit",
            "--kind",
            "proposal",
            "--account",
            "acme",
            "--target",
            "http://127.0.0.1:8100",
            "--units",
            "0",
            "--calls",
            "2",
            "--basis",
            "Selected tool ceilings; the stop is the available dollars.",
        )
        == 0
    )
    assert _adlc(repo, "spend", "end", SLUG, "P1") == 0
    assert _adlc(repo, "phase", "start", SLUG, "ph1-first") == 0
    assert _adlc(repo, "phase", "end", SLUG, "ph1-first") == 0
    _write(
        repo,
        f"docs/features/{SLUG}/operator-note.md",
        "# note\n\n- Developer console impact: none — fixture.\n- Acceptance impact: none — fixture.\n",
    )
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "done",
            "--notes",
            "Built.",
            "--tool",
            assignment.tool,
            "--document",
            f"operator_note=docs/features/{SLUG}/operator-note.md",
            "--phases",
            "ph1-first",
        )
        == 0
    )
    # An open stop can also remain from an earlier abandoned stage.
    ws = state.load(repo, SLUG)
    ws.state["paid_runs"][0].update(ended=None, actual=None, unknown=[])
    state.save(ws)
    ctx.orca.live.discard(assignment.dispatch_id)
    real_restore = coordination._restore_head
    if interrupt:

        def restore_then_interrupt(*args: Any, **kwargs: Any) -> None:
            real_restore(*args, **kwargs)
            raise RuntimeError("after restore")

        monkeypatch.setattr(coordination, "_restore_head", restore_then_interrupt)
        with pytest.raises(RuntimeError, match="after restore"):
            _reset(repo, ctx, clock, "worker exited before commit")
        monkeypatch.setattr(coordination, "_restore_head", real_restore)
    result = _reset(repo, ctx, clock, "worker exited before commit")
    assert result["action"] == "await", result
    record = state.load(repo, SLUG).state
    assert record["history"] == committed
    assert len(record["paid_runs"]) == 1
    assert record["paid_runs"][0]["ended"] is None
    assert spending.totals(record)["available"] == 0
    assert spending.record_problems(record) == []
    assert state.next_id(record, "Q") != question
    assert state.next_seq(record) > record["paid_runs"][0]["run"]


def test_a_reset_that_restores_the_record_keeps_the_operator_hold(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """A hold recorded between a stage's `finish` and its commit lies in the
    record that the reset restores from `HEAD`; only the operator ends it."""
    ctx = _approved(repo, clock)
    assignment = _plan_attempt(repo, monkeypatch, ctx)
    committed = _git(repo, "show", f"HEAD:docs/features/{SLUG}/adlc.yml")
    _write(repo, f"docs/features/{SLUG}/plan.md", PLAN)
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "planned",
            "--notes",
            "Planned.",
            "--tool",
            assignment.tool,
            "--document",
            f"plan=docs/features/{SLUG}/plan.md",
        )
        == 0
    )
    clock.tick()
    assert _adlc(repo, "operator-hold", SLUG, "--by", "coordinator") == 0
    hold = control.active_operator_hold(state.load(repo, SLUG).state)
    assert hold is not None
    ctx.orca.live.discard(assignment.dispatch_id)
    starts = [c for c in ctx.orca.calls if c[0] == "worker_start"]

    result = _reset(repo, ctx, clock, "worker exited before commit")

    assert result["action"] == "held", result
    assert [c for c in ctx.orca.calls if c[0] == "worker_start"] == starts
    record = state.load(repo, SLUG).state
    assert record["history"] == yaml.safe_load(committed)["history"]
    active = control.active_operator_hold(record)
    assert active is not None and active["at"] == hold["at"]
    held = [
        d
        for d in record["decisions"]
        if d["question"] == control.OPERATOR_HOLD_QUESTION
    ]
    assert [d["at"] for d in held] == [hold["at"]]


# --- the record and the tree after a reset of an implement assignment of
# --- several phases (LT-730) ---------------------------------------------------


def _two_phase_attempt(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> tuple[coordination.WorkerCoordinator, coordination.Assignment]:
    """A dispatched worker that holds both phases of a two-phase plan, with its
    own terminal and session in the environment."""
    from test_adlc_coordination import _TWO_PHASES, _simple_implementation_context

    ctx = _simple_implementation_context(repo, monkeypatch, _TWO_PHASES)
    ctx.clock = clock
    return ctx, _enter_attempt(repo, monkeypatch, ctx)


def _enter_attempt(
    repo: Path, monkeypatch: pytest.MonkeyPatch, ctx: coordination.WorkerCoordinator
) -> coordination.Assignment:
    """Put the worker of the saved assignment in the environment, launching
    the first assignment when none is dispatched."""
    if ctx.driver.assignment is None:
        result = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
        assert result["action"] == "await", result
    attempt = ctx.driver.assignment
    assert attempt is not None
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", attempt.terminal)
    monkeypatch.setenv("CODEX_THREAD_ID", "fixture-session")
    return attempt


def _close_phase_only(repo: Path, phase: str) -> None:
    """A worker that wrote the phase and closed its row, and recorded no
    completion."""
    assert (
        _adlc(repo, "begin", "implement", SLUG, "--tool", "codex", "--target", phase)
        == 0
    )
    assert _adlc(repo, "phase", "start", SLUG, phase) == 0
    (repo / "src/app.py").write_text(f"print('{phase}')\n")
    assert _adlc(repo, "phase", "end", SLUG, phase) == 0


def _stop_and_reset(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    ctx: coordination.WorkerCoordinator,
    clock: Clock,
    old: coordination.Assignment,
) -> dict[str, Any]:
    """The coordinator's reset of a worker that reported failure and exited."""
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    assert ctx.driver.assignment is not None
    ctx.driver.assignment.report = "The attempt could not finish."
    ctx.driver.assignment.report_outcome = "failed"
    ctx.driver.save(ctx.state_path)
    ctx.orca.shown[old.dispatch_id] = replace(
        ctx.orca.dispatches[old.dispatch_id], state="failed", liveness="exited"
    )
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_coordinator")
    return _reset(repo, ctx, clock, "the implement worker could not finish")


def _phase_rows(repo: Path) -> list[str]:
    record = state.load(repo, SLUG).state
    return [row["phase"] for row in record["execution"] if row["kind"] == "phase"]


def _done_phases(repo: Path) -> list[str]:
    record = state.load(repo, SLUG).state
    return [
        phase
        for entry in record["history"]
        if entry["stage"] == "implement" and entry["verdict"] == "done"
        for phase in entry["phases"]
    ]


def _record_matches_tree(repo: Path) -> None:
    """Each document that the record names is a file, and the record validates."""
    record = state.load(repo, SLUG).state
    for name, path in record["documents"].items():
        if path:
            assert (repo / path).is_file(), f"{name} {path} is not in the tree"
    assert _adlc(repo, "validate", SLUG) == 0


def test_a_reset_of_an_uncommitted_phase_completion_returns_record_and_tree_together(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """Part 2 and 3, one reset: the worker finished phase 1 of 2 with a new
    operator note and made no commit."""
    from test_adlc_coordination import _finish_fixture_phase

    ctx, old = _two_phase_attempt(repo, monkeypatch, clock)
    _finish_fixture_phase(repo, "ph1-first", commit_phase=False)
    assert _done_phases(repo) == ["ph1-first"]

    result = _stop_and_reset(repo, monkeypatch, ctx, clock, old)

    assert result["action"] == "await", result
    assert _done_phases(repo) == []
    _record_matches_tree(repo)
    (ref,) = _refs(repo)
    assert "ph1-first" in _git(repo, "show", f"{ref}:src/app.py")
    new = _enter_attempt(repo, monkeypatch, ctx)
    assert new.phases == ["ph1-first", "ph2-second"]


def test_two_resets_of_one_assignment_leave_a_record_that_the_third_attempt_completes(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """The sequence of the incident: a reset after a closed phase row, then a
    reset after a completion that no commit followed, then a third attempt."""
    from test_adlc_coordination import _bound_report, _finish_fixture_phase

    ctx, old = _two_phase_attempt(repo, monkeypatch, clock)
    _close_phase_only(repo, "ph1-first")
    assert _stop_and_reset(repo, monkeypatch, ctx, clock, old)["action"] == "await"
    second = _enter_attempt(repo, monkeypatch, ctx)
    _finish_fixture_phase(repo, "ph1-first", commit_phase=False)

    assert _stop_and_reset(repo, monkeypatch, ctx, clock, second)["action"] == "await"

    _record_matches_tree(repo)
    third = _enter_attempt(repo, monkeypatch, ctx)
    assert third.phases == ["ph1-first", "ph2-second"]
    for phase in third.phases:
        _finish_fixture_phase(repo, phase)
    assert _done_phases(repo) == ["ph1-first", "ph2-second"]
    assert (repo / f"docs/features/{SLUG}/operator-note.md").is_file()
    assert (repo / "src/app.py").read_text() == "print('ph2-second')\n"
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    report = _bound_report(
        ctx,
        _done(third.dispatch_id, "commit: HEAD\nsession: fixture-session").messages[0],
    )
    verdict = coordination.verify_completion(
        repo, SLUG, orca=ctx.orca, context=ctx, report=report, read_delivery=False
    )
    assert verdict.accepted, verdict.reasons


def test_a_reset_keeps_a_committed_phase_and_assigns_the_unfinished_one(
    repo: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """Phase 1 is committed and phase 2 closed its row with no completion: the
    committed phase keeps its row, entry, and code."""
    from test_adlc_coordination import _finish_fixture_phase

    ctx, old = _two_phase_attempt(repo, monkeypatch, clock)
    _finish_fixture_phase(repo, "ph1-first")
    _close_phase_only(repo, "ph2-second")

    result = _stop_and_reset(repo, monkeypatch, ctx, clock, old)

    assert result["action"] == "await", result
    assert _done_phases(repo) == ["ph1-first"]
    assert _phase_rows(repo) == ["ph1-first"]
    _record_matches_tree(repo)
    assert (repo / "src/app.py").read_text() == "print('ph1-first')\n"
    assert _enter_attempt(repo, monkeypatch, ctx).phases == ["ph2-second"]


def test_absent_start_proved_checks_hook_events_before_orca(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 5 (M11e): a marked hook submission proves the worker
    started with zero Orca queries, an unmarked submission protects the launch
    terminal with zero Orca queries, and an empty launch terminal with no hook
    event falls back to Orca and closes."""
    from test_adlc_coordination import _worker_events, context

    ctx = context(repo)
    ctx.driver.run_id = "run_hook"
    assignment = coordination.Assignment(
        stage="plan",
        tool="claude-code",
        terminal="term_launch",
        created_terminal=True,
        request_id="req_hook_first",
        started="2026-11-13T15:00:00Z",
    )

    # 1. Marked task submission proves start without calling Orca.
    event_file = _worker_events(repo, assignment, [], marked=True)
    ctx.orca.calls.clear()
    reason = coordination._absent_start_proved(ctx, assignment)
    assert reason
    assert ctx.orca.calls == []

    # 2. Unmarked submission still protects the launch terminal without calling Orca.
    event_file.unlink()
    event_file = _worker_events(repo, assignment, [], marked=False)
    ctx.orca.calls.clear()
    reason = coordination._absent_start_proved(ctx, assignment)
    assert reason
    assert ctx.orca.calls == []

    # 3. Control: with no event file and absent Orca request, the launch terminal closes.
    event_file.unlink()
    ctx.orca.calls.clear()
    ctx.orca.terminals[assignment.terminal] = orca_cli.Terminal(
        handle=assignment.terminal,
        worktree_path=str(repo.resolve()),
        agent_identity="claude-code",
    )
    assert coordination._absent_start_proved(ctx, assignment) == ""
    assert any(
        call == ("terminal_close", assignment.terminal) for call in ctx.orca.calls
    )
