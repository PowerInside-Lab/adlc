"""The coordinator stops, drops, replaces, and accepts no worker without
proof, and keeps a secret and a false risk acceptance out of the record.

Each kept test protects an item of the LT-1043 keep list or a named failure.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from _coordination_double import (
    SLUG,
    FakeOrca,
    _adlc,
    _done,
    _interrupted_decision,
    _review_worker,
    _shows_question,
    _write,
)

from adlc import (
    control,
    coordination,
    execution,
    lifecycle,
    observations,
    orca_cli,
    quota,
    state,
    worker_observation,
    workflow_rules,
)


def test_startup_checks_the_materialized_runner_without_project_pyyaml(tmp_path: Path) -> None:
    """ADLC item 7: ph4 startup waited after successful external-runtime setup.

    Record: docs/features/adlc-agent-driven-setup/evidence.md, ph4 startup.
    The project used pytest and coverage without a PyYAML dependency.
    """
    from adlc.coordination import _environment_ready

    assert not _environment_ready(tmp_path)
    launcher = tmp_path / ".adlc/local/bin/adlc"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)
    assert _environment_ready(tmp_path)
    launcher.write_text("#!/bin/sh\nexit 1\n")
    assert not _environment_ready(tmp_path)


@pytest.fixture
def hooks_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    """A start that finds its saved coordinator terminal alive has the hook
    evidence of a running coordinator process; these tests model none."""
    monkeypatch.setattr(
        worker_observation, "coordinator_hooks", lambda *args, **kwargs: "loaded"
    )


def _bound_report(ctx, message):
    """Supply the identity that the report factory's scripted worker owns."""
    assignment = ctx.driver.assignment
    if (
        message is not None
        and assignment is not None
        and message.dispatch_id == assignment.dispatch_id
        and not message.from_handle
        and "taskId" not in message.payload
    ):
        return replace(
            message,
            from_handle=assignment.terminal,
            payload={
                **message.payload,
                "taskId": assignment.task_id,
                "runId": ctx.driver.run_id,
            },
        )
    return message


def context(repo: Path) -> coordination.WorkerCoordinator:
    ctx = coordination.WorkerCoordinator(repo, SLUG, orca=FakeOrca())
    ctx.orca.state_path = ctx.state_path
    return ctx


#: An invented quota-stop line of each build harness, in the form that
#: `coordination._USAGE_LIMIT_STATUS` reads.
LIMIT_LINES = {
    "claude-code": "Usage limit reached · limit resets 3:45pm",
    "codex": "You’ve hit your usage limit. Upgrade to Pro or try again in 2 hours.",
    "antigravity": "5-hour usage limit reached",
}


@pytest.mark.parametrize(
    ("tool", "screen", "stops"),
    [
        # The status of each harness: the control steps of the cases below.
        ("claude-code", (LIMIT_LINES["claude-code"],), True),
        ("codex", (LIMIT_LINES["codex"],), True),
        ("codex", ("You've hit your usage limit for gpt-6.1-sol. Try again later.",), True),
        ("codex", ("Usage limit reached",), True),
        ("antigravity", (LIMIT_LINES["antigravity"],), True),
        ("antigravity", ("5-hour third-party usage limit reached",), True),
        ("antigravity", ("You have exhausted your quota on this model.",), True),
        ("claude-code", (), False),
        ("claude-code", ("Usage limit reset · continuing automatically",), False),
        ("claude-code", ("Your usage limit has reset", "Press enter to continue"), False),
        ("claude-code", ("Continuing automatically at 3:45pm · esc to cancel",), False),
        (
            "claude-code",
            ("Usage limit reached · continuing automatically at 3:45pm · esc to cancel",),
            False,
        ),
        ("claude-code", ("429 rate_limit_error: retry after 60 seconds",), False),
        ("claude-code", ("Usage limit reached",), False),
        ("claude-code", ("Usage limit reached · limit resets",), False),
        ("claude-code", ("❯ Usage limit reached · limit resets 3:45pm",), False),
        ("claude-code", ("> Usage limit reached · limit resets 3:45pm",), False),
        ("claude-code", ('"Usage limit reached · limit resets 3:45pm"',), False),
        ("claude-code", ("`Usage limit reached · limit resets 3:45pm`",), False),
        (
            "claude-code",
            ("Match Usage limit reached · limit resets 3:45pm in the footer.",),
            False,
        ),
        ("claude-code", ("Usage limit reached · limit resets 3:45pm is an example.",), False),
        ("claude-code", ("```text", LIMIT_LINES["claude-code"], "```"), False),
        ("claude-code", ("~~~text", LIMIT_LINES["claude-code"], "~~~"), False),
        ("claude-code", ("```", LIMIT_LINES["claude-code"]), False),
        ("claude-code", ("Waiting for your approval",), False),
        ("codex", ("You've hit your usage limit is an example.",), False),
        ("codex", ("> You’ve hit your usage limit. Try again later.",), False),
        ("codex", ("```", LIMIT_LINES["codex"], "```"), False),
        ("antigravity", ("`5-hour usage limit reached`",), False),
        ("antigravity", ("The 5-hour usage limit reached zero.",), False),
        # Another harness's status stops no worker.
        ("codex", (LIMIT_LINES["claude-code"],), False),
        ("antigravity", (LIMIT_LINES["codex"],), False),
        ("claude-code", (LIMIT_LINES["antigravity"],), False),
        ("grok", ("Usage limit reached",), False),
    ],
)
def test_usage_limit_status_matches_only_its_harness_line(
    tool: str, screen: tuple[str, ...], stops: bool
) -> None:
    """Keep-list item 5: a status line that is quoted, fenced, partial, prose,
    or of another harness stops no working worker."""
    assert coordination.usage_limit_reached(tool, screen) is stops


def completed_plan(
    repo: Path, **worker: Any
) -> tuple[coordination.WorkerCoordinator, object]:
    from _coordination_double import _plan_worker

    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = context(repo)
    ctx.orca.last_dispatch = "ctx_plan"
    ctx.driver.assignment = coordination.Assignment(
        stage="plan",
        tool="claude-code",
        terminal="term_plan",
        dispatch_id="ctx_plan",
        head=coordination.state.head(repo),
        record_position=coordination._record_position(state.load(repo, SLUG).state),
        dirt=ctx.dirt(),
    )
    ctx.orca.dispatches["ctx_plan"] = orca_cli.Dispatch(
        "ctx_plan", task_id="", terminal="term_plan", liveness="exited"
    )
    ctx.driver.save(ctx.state_path)
    delivery = _plan_worker(repo, **worker)(ctx.orca)
    return ctx, delivery


def fenced_plan(
    repo: Path,
    *,
    dispatch_state: str = "failed",
    liveness: str = "unverifiable",
    created: bool = True,
    **worker: Any,
) -> coordination.WorkerCoordinator:
    """A plan whose record and commit prove it, with no report, and whose
    Dispatch Orca shows in `dispatch_state`."""
    ctx, _ = completed_plan(repo, **worker)
    assignment = ctx.driver.assignment
    assert assignment is not None
    assignment.created_terminal = created
    ctx.driver.save(ctx.state_path)
    ctx.orca.terminals["term_plan"] = orca_cli.Terminal("term_plan", title="plan")
    ctx.orca.shown["ctx_plan"] = orca_cli.Dispatch(
        "ctx_plan",
        state=dispatch_state,
        liveness=liveness,
        terminal="term_plan",
        terminal_state="live",
    )
    return ctx


@pytest.mark.parametrize("liveness", ["live", "unverifiable"])
def test_after_wake_closes_no_terminal_while_the_dispatch_runs(
    repo: Path, liveness: str
) -> None:
    ctx = fenced_plan(repo, dispatch_state="running", liveness=liveness)
    result = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert result.accepted and not result.execution_failure
    assert not any(c[0] in ("terminal_close", "worker_abandon") for c in ctx.orca.calls)


@pytest.mark.parametrize("dispatch_state", ["failed", "stopped"])
def test_fenced_completion_acceptance_does_not_close_its_terminal(
    repo: Path, dispatch_state: str
) -> None:
    ctx = fenced_plan(repo, dispatch_state=dispatch_state)
    before = ctx.driver.assignment
    assert before is not None
    ids = (before.task_id, before.dispatch_id)
    result = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert result.accepted, result.reasons
    assert result.commit == state.head(repo)
    assignment = ctx.driver.assignment
    assert assignment is not None and assignment.accepted
    assert assignment.settlement["acceptance_basis"] == "completion-evidence"
    assert (assignment.task_id, assignment.dispatch_id) == ids
    assert not result.execution_failure
    assert not any(c[0] in ("terminal_close", "worker_abandon") for c in ctx.orca.calls)
    assert not _calls(ctx, "worker_start")


def test_fenced_completion_keeps_pending_decisions_and_terminal_ownership(
    repo: Path,
) -> None:
    """A worker that waits for the operator keeps its terminal, and holds the
    next writer, after its fenced completion is accepted."""
    ctx = fenced_plan(repo, created=True)
    assignment = ctx.driver.assignment
    assert assignment is not None
    _shows_question(repo, assignment.terminal, ctx.orca)
    result = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert result.accepted
    assert result.waiting_for_operator
    planned = coordination.next_assignment(repo, SLUG, context=ctx)
    assert planned["action"] != "start"
    assert not any(c[0] in ("terminal_close", "worker_abandon") for c in ctx.orca.calls)


def test_reset_after_a_fenced_completion_leads_to_settlement(repo: Path) -> None:
    ctx = fenced_plan(repo)
    result = coordination.reset_stage(repo, SLUG, reason="stuck", orca=ctx.orca)
    assert result["action"] == "completed" and result["accepted"], result
    assert not any(c[0] in ("terminal_close", "worker_stop") for c in ctx.orca.calls)


@pytest.mark.parametrize("case", ["outside-edited", "new-dirt", "uncommitted"])
def test_fenced_completion_with_invalid_evidence_closes_no_terminal(
    repo: Path, case: str
) -> None:
    worker: dict[str, Any] = {
        "outside-edited": {"outside": "src/own.py"},
        "new-dirt": {"extra_dirt": True},
        "uncommitted": {"commit": False},
    }[case]
    ctx = fenced_plan(repo, **worker)
    if case == "outside-edited":
        _write(repo, "src/own.py", "print('edited after the commit')\n")
    result = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    # An unverifiable Dispatch is no exit proof: its pending commit may run.
    assert not result.accepted
    assert result.state == ("refused" if case == "new-dirt" else "waiting")
    assert result.reasons[0]
    assert not any(
        c[0] in ("terminal_close", "worker_abandon", "worker_start")
        for c in ctx.orca.calls
    )
    assignment = ctx.driver.assignment
    assert assignment is not None and not assignment.accepted


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["yaml", "json"])
def test_cli_completion_prints_one_object_with_its_summary_first(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
) -> None:
    """LT-439: an accepted verdict states in `head -2` that the Delivery of
    the report stays unacknowledged, which `after-wake` acknowledges."""
    from adlc import orca_cli

    ctx, delivery = completed_plan(repo)
    assert isinstance(delivery, orca_cli.Delivery)
    ctx.orca.inbox.append(delivery)
    monkeypatch.setattr(orca_cli, "Orca", lambda: ctx.orca)
    capsys.readouterr()
    assert control.main(["orca", "verify-completion", SLUG, *flags], root=repo) == 0
    printed = capsys.readouterr().out
    result = json.loads(printed) if flags else yaml.safe_load(printed)
    assert result["accepted"] is True
    assert result["next"] == "./adlc orca record demo"
    assert _summary_in_head(printed, json_form=bool(flags)) == result["summary"]


SHARED = "src/shared.py"
SHARED_LINES = [f"line {number}\n" for number in range(8)]


def _commit_shared(repo: Path, line: int, text: str, message: str) -> None:
    from _coordination_double import _git, _write

    lines = (repo / SHARED).read_text().splitlines(keepends=True)
    lines[line] = text
    _write(repo, SHARED, "".join(lines))
    _git(repo, "add", "--", SHARED)
    _git(repo, "commit", "-qm", message)


@pytest.mark.parametrize("worker_edit", [False, True])
def test_a_clean_default_branch_merge_of_a_feature_path_is_not_the_workers(
    repo: Path, worker_edit: bool
) -> None:
    """LT-154: the `persona-test-harness` accept worker merged the default
    branch (d5fadc9d), which cleanly brought in edits to `Makefile` and a test
    module the feature had also changed before dispatch. The merge's combined
    diff listed them as the worker's, so every completion check refused."""
    from _coordination_double import _done, _git, _plan_worker, _write

    from adlc import workspace

    default = workspace.default_branch_head(repo)
    assert default is not None
    branch, _ = default
    feature = _git(repo, "branch", "--show-current")
    _git(repo, "checkout", "-q", branch)
    _write(repo, SHARED, "".join(SHARED_LINES))
    _git(repo, "add", "--", SHARED)
    _git(repo, "commit", "-qm", "shared file")
    _git(repo, "checkout", "-q", feature)
    _git(repo, "merge", "-q", "--no-edit", branch)
    _commit_shared(repo, 0, "feature before dispatch\n", "feature edit")
    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = context(repo)
    ctx.driver.assignment = coordination.Assignment(
        stage="plan",
        tool="claude-code",
        dispatch_id="ctx_plan",
        terminal="term_plan",
        head=state.head(repo),
        record_position=coordination._record_position(state.load(repo, SLUG).state),
        dirt=ctx.dirt(),
    )
    _plan_worker(repo)(ctx.orca)
    if worker_edit:
        _commit_shared(repo, 3, "worker edit\n", "worker edit")
    _git(repo, "checkout", "-q", branch)
    _commit_shared(repo, 7, "default branch edit\n", "default edit")
    _git(repo, "checkout", "-q", feature)
    _git(repo, "merge", "-q", "--no-edit", branch)
    report = _done("ctx_plan", "commit: HEAD\npaths: none").messages[0]
    verdict = coordination.verify_completion(
        repo, SLUG, orca=ctx.orca, context=ctx, report=_bound_report(ctx, report)
    )
    changed = coordination._changed_by_commit(
        repo, ctx.driver.assignment.head, state.head(repo)
    )
    assert any(SHARED in paths for paths in changed.values()) is worker_edit
    assert verdict.accepted, verdict.reasons


def test_literal_wildcard_name_keeps_the_operators_unchanged_dirty_file(
    repo: Path,
) -> None:
    from _coordination_double import _done, _git, _plan_worker, _write

    literal, owned = "docs/*.md", "docs/owned.md"
    for path in (literal, owned):
        _write(repo, path, "base\n")
        _git(repo, "add", "--", path)
    _git(repo, "commit", "-qm", "operator files")
    for path in (literal, owned):
        _write(repo, path, "operator edit\n")
    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = context(repo)
    ctx.driver.assignment = coordination.Assignment(
        stage="plan",
        tool="claude-code",
        terminal="term_plan",
        dispatch_id="ctx_plan",
        head=state.head(repo),
        record_position=coordination._record_position(state.load(repo, SLUG).state),
        dirt=ctx.dirt(),
    )
    _plan_worker(repo, outside=owned, paths=owned)(ctx.orca)
    result = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(
            ctx,
            _done("ctx_plan", "commit: HEAD\npaths: " + json.dumps([owned])).messages[
                0
            ],
        ),
    )
    assert result.accepted, result.reasons
    assert (repo / literal).read_text() == "operator edit\n"


THEMES = ("src/themes/v2/user.txt", "src/themes/v2/system.txt")


@pytest.mark.parametrize("change", ["delete", "rename"])
def test_a_stage_commit_accounts_for_its_own_paths_without_a_paths_entry(
    repo: Path, change: str
) -> None:
    """LT-159: a ph3 worker's `./adlc commit` deleted
    `sentiment_themes/v2/user.txt`, and its report, which repeated the
    paths by hand, left that file out; the check refused the report. The
    commit names its selection, so the report needs no `paths:`."""
    from _coordination_double import _done, _git, _plan_worker, _write

    for path in THEMES:
        _write(repo, path, "a prompt\n")
    _git(repo, "add", "--", *THEMES)
    _git(repo, "commit", "-qm", "the themes before dispatch")
    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = context(repo)
    ctx.driver.assignment = coordination.Assignment(
        stage="plan",
        tool="claude-code",
        dispatch_id="ctx_plan",
        terminal="term_plan",
        head=state.head(repo),
        record_position=coordination._record_position(state.load(repo, SLUG).state),
        dirt=ctx.dirt(),
    )
    _plan_worker(repo, commit=False)(ctx.orca)
    if change == "delete":
        (repo / THEMES[0]).unlink()
        selection = [THEMES[0]]
    else:
        (repo / "src/themes/v2").rename(repo / "src/themes/v3")
        selection = ["src/themes/v2", "src/themes/v3"]
    assert (
        _adlc(
            repo,
            "commit",
            SLUG,
            "--message",
            "plan(demo): planned",
            "--paths",
            *selection,
        )
        == 0
    )
    report = _done("ctx_plan", "commit: HEAD").messages[0]
    verdict = coordination.verify_completion(
        repo, SLUG, orca=ctx.orca, context=ctx, report=_bound_report(ctx, report)
    )
    assert verdict.accepted, verdict.reasons
    changed = coordination._changed_by_commit(
        repo, ctx.driver.assignment.head, state.head(repo)
    )
    assert any(THEMES[0] in paths for paths in changed.values())


@pytest.mark.parametrize("case", ["no-line", "in-a-sentence", "amended"])
def test_a_success_report_needs_no_paths_for_the_commits_git_records(
    repo: Path, case: str
) -> None:
    """LT-732: two features stood after correct commits because the report's
    `paths:` line was missing or inside a sentence. Git states the paths."""
    from _coordination_double import _done, _git, _plan_worker, _write

    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = context(repo)
    ctx.driver.assignment = coordination.Assignment(
        stage="plan",
        tool="claude-code",
        dispatch_id="ctx_plan",
        terminal="term_plan",
        head=state.head(repo),
        record_position=coordination._record_position(state.load(repo, SLUG).state),
        dirt=ctx.dirt(),
    )
    _write(repo, "src/first.py", "print('first')\n")
    _git(repo, "add", "--", "src/first.py")
    _git(repo, "commit", "-qm", "a plain commit")
    _write(repo, "src/second.py", "print('second')\n")
    _git(repo, "add", "--", "src/second.py")
    _git(repo, "commit", "-qm", "another plain commit")
    _plan_worker(repo, outside="src/own.py")(ctx.orca)
    _write(repo, "src/plain.py", "print('plain')\n")
    _git(repo, "add", "--", "src/plain.py")
    if case == "amended":
        _git(repo, "commit", "-q", "--amend", "--no-edit")
    else:
        _git(repo, "commit", "-qm", "a last plain commit")
    body = "commit: HEAD"
    if case == "in-a-sentence":
        body += "\nDone; the paths: src/first.py and src/second.py changed."
    report = _done("ctx_plan", body).messages[0]
    verdict = coordination.verify_completion(
        repo, SLUG, orca=ctx.orca, context=ctx, report=_bound_report(ctx, report)
    )
    assert verdict.accepted, verdict.reasons


# Launch recovery must preserve one terminal and one Dispatch.


def launched_context(repo: Path, *, agent_first: bool = True):
    from dataclasses import replace

    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = context(repo)
    if not agent_first:
        ctx.policy.harnesses["claude-code"] = replace(
            ctx.policy.harnesses["claude-code"], orca_agent=""
        )
    return ctx


@pytest.mark.parametrize("wait", [False, True])
def test_recovery_preserves_decisions_then_replaces_one_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch, wait: bool
) -> None:
    """While the failed Dispatch's agent lives, the operator answers in its
    terminal and nothing starts; after Orca proves its exit, one replacement
    starts in a new terminal and presents the preserved decision first."""
    ctx, old = _interrupted_decision(repo, monkeypatch, wait=wait, live=True)
    before = state.load(repo, SLUG)
    assert not coordination.drop_assignment(repo, SLUG, orca=ctx.orca)["dropped"]
    assert (
        coordination.after_wake(repo, SLUG, orca=ctx.orca)["action"]["action"]
        == "await"
    )
    assert coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)["action"] == (
        "await"
    )
    assert len([c for c in ctx.orca.calls if c[0] == "worker_start"]) == 1
    assert not any(c[0] == "terminal_send" for c in ctx.orca.calls)
    ctx.orca.shown[old.dispatch_id] = replace(
        ctx.orca.shown[old.dispatch_id], liveness="exited"
    )
    assert (
        coordination.after_wake(repo, SLUG, orca=ctx.orca)["action"]["action"]
        == "start"
    )
    assert not any(c[0] == "worker_release" for c in ctx.orca.calls)
    result = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert result["action"] == "await", result
    new = ctx.driver.assignment
    assert new is not None and new.dispatch_id != old.dispatch_id
    assert new.terminal != old.terminal
    assert not any(c[3] == old.terminal for c in _calls(ctx, "worker_start")[1:])
    assert {"head", "dirt", "record_position"}.isdisjoint(
        ctx.driver.interrupted_assignment
    )
    assert ctx.driver.settlements[old.dispatch_id]["recovery_consumed"]
    # The replacement's first begin and an unanswered wait close are read-only refusals.
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", new.terminal)
    record_bytes = before.path.read_bytes()
    driver_bytes = ctx.state_path.read_bytes()
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", new.tool) == 1
    if wait:
        assert _adlc(repo, "wait", "close", SLUG, "--kind", "human-wait") == 1
    assert before.path.read_bytes() == record_bytes
    assert ctx.state_path.read_bytes() == driver_bytes
    for identifier in old.decision["question_ids"]:
        assert (
            _adlc(
                repo,
                "question",
                "answer",
                SLUG,
                identifier,
                "--decision",
                "Proceed",
                "--by",
                "user",
                "--default-accepted",
                "true",
            )
            == 0
        )
    # Restart after the answer, before wait closure. The exact saved answers suffice.
    ownership_reads_before = len([c for c in ctx.orca.calls if c[0] == "worker_show"])
    monkeypatch.setenv("ADLC_LAUNCH_TOOL", new.tool)
    monkeypatch.setenv("ADLC_LAUNCH_MODEL", new.model)
    monkeypatch.setenv("ADLC_LAUNCH_EFFORT", new.effort)
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", new.tool) == 0
    assert (
        len([c for c in ctx.orca.calls if c[0] == "worker_show"])
        == ownership_reads_before + 1
    )
    record = state.load(repo, SLUG).state
    run = lifecycle.open_run(record)
    assert run is not None and run["seq"] != old.run_seq
    assert (run["model"], run["effort"]) == (new.model, new.effort)
    assert run["provider"] == ctx.policy.provider_of(new.tool, new.model)
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", new.tool) == 0
    assert lifecycle.open_run(state.load(repo, SLUG).state) == run
    assert len(record["decisions"]) == len(before.state["decisions"]) + 2
    assert (
        _adlc(
            repo,
            "question",
            "add",
            SLUG,
            "Continue the replacement?",
            "--class",
            "product",
            "--default",
            "Proceed",
        )
        == 0
    )
    current = coordination.DriverState.load(ctx.state_path, SLUG, str(repo)).assignment
    assert current is not None
    _shows_question(repo, current.terminal, ctx.orca)
    assert current is not None and len(current.decision["question_ids"]) == 1
    # Historical failure and success cannot complete or release the new owner.
    from _coordination_double import _done

    for outcome in ("failed", "succeeded"):
        ctx.orca.inbox.append(
            _done(old.dispatch_id, outcome=outcome, delivery=f"old-{outcome}")
        )
        wake = coordination.after_wake(repo, SLUG, orca=ctx.orca)
        assert wake["verdict"]["stale_reports"] == old.dispatch_id
    assert not any(c[0] == "worker_release" for c in ctx.orca.calls)
    assert len([c for c in ctx.orca.calls if c[0] == "worker_start"]) == 2


def test_replacement_run_keeps_spending_and_completion_obligations(
    repo: Path,
) -> None:
    """A replacement retains an open stop and must end its inherited paid runs."""
    from _coordination_double import _plan_worker, _review_worker

    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ws = state.load(repo, SLUG)
    ws.state["workflow"] = {"reviews": "reviewed", "stops": "start-and-end"}
    state.save(ws)
    _plan_worker(repo)(FakeOrca())
    _review_worker(repo)(FakeOrca())
    assert _adlc(repo, "begin", "implement", SLUG, "--tool", "claude-code") == 0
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
    record = state.load(repo, SLUG).state
    interrupted = lifecycle.open_run(record)
    assert interrupted is not None
    path = state.load(repo, SLUG).directory / coordination.STATE_FILE
    saved = coordination.DriverState.load(path, SLUG, str(repo))
    saved.interrupted_assignment = {
        "run_seq": interrupted["seq"],
        "decision": {},
        "stage": "implement",
        "phases": interrupted["phases"],
        "reviews": [],
        "task_id": "task_old",
        "dispatch_id": "ctx_old",
        "terminal": "term_old",
        "request_id": "req_old",
    }
    saved.save(path)
    replacement = coordination.Assignment(
        stage="implement",
        tool="claude-code",
        phases=list(interrupted["phases"]),
        dispatch_id="ctx_new",
    )
    ws = state.load(repo, SLUG)
    phases = tuple(interrupted["phases"])
    started = coordination.recovery_start(
        ws, "implement", "claude-code", state.now(), phases, (), replacement
    )
    assert started is not None
    state.save(ws)
    record = state.load(repo, SLUG).state
    current = lifecycle.open_run(record)
    assert current is not None and current["seq"] != interrupted["seq"]
    assert current["replaces"] == interrupted["seq"]
    from adlc import spending

    assert spending.unended(state.load(repo, SLUG).state) == ["P1"]
    assert _adlc(repo, *start) == 1
    assert _adlc(repo, "spend", "end", SLUG, "P1", "--usd", "30") == 0
    assert _adlc(repo, *start) == 0
    paid = state.load(repo, SLUG).state["paid_runs"]
    assert paid[-1]["run"] == current["seq"]
    assert spending.unended(state.load(repo, SLUG).state) == ["P2"]


def test_successful_stage_with_pending_approval_is_accepted(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The live agent that shows the owed approval keeps its terminal after
    its committed completion is accepted, and holds the next writer."""
    from _coordination_double import _plan_worker

    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    assert _adlc(repo, "workflow", SLUG, "--reviews", "planned") == 0
    assert _adlc(repo, "stops", SLUG, "--hold-after", "plan") == 0
    ctx = context(repo)
    assert (
        coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)["action"] == "await"
    )
    assignment = ctx.driver.assignment
    assert assignment is not None and assignment.stage == "plan"
    monkeypatch.setattr(orca_cli, "Orca", lambda: ctx.orca)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assignment.terminal)
    report = _plan_worker(repo)(ctx.orca).messages[0]
    # The worker shows the owed approval after its commit.
    assert control.approval_owed(state.load(repo, SLUG).state)
    _shows_question(repo, assignment.terminal, ctx.orca)
    ctx.orca.shown[assignment.dispatch_id] = replace(
        ctx.orca.dispatches[assignment.dispatch_id],
        liveness="live",
        host_liveness="live",
        state="completed",
    )

    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    verdict = coordination.verify_completion(
        repo, SLUG, orca=ctx.orca, context=ctx, report=_bound_report(ctx, report)
    )

    assert verdict.accepted, verdict.reasons
    assert not verdict.execution_failure
    assert not ctx.driver.interrupted_assignment
    assert control.approval_owed(state.load(repo, SLUG).state)
    planned = coordination.next_assignment(repo, SLUG, context=ctx)
    assert verdict.waiting_for_operator
    assert not any(
        c[0] in ("worker_release", "worker_stop", "terminal_close")
        for c in ctx.orca.calls
    )
    assert planned["action"] == "held"
    assert len([c for c in ctx.orca.calls if c[0] == "worker_start"]) == 1


@pytest.mark.parametrize(
    "liveness,host,reason",
    [
        ("exited", "live", ""),
        ("live", "exited", ""),
        ("live", "", ""),
        ("unverifiable", "exited", "other"),
        ("", "", ""),
    ],
)
def test_agent_exit_requires_process_evidence(
    repo: Path, liveness: str, host: str, reason: str
) -> None:
    """Conflicting or missing liveness evidence proves no exit, so a live
    worker is not taken as gone and replaced."""
    shown = orca_cli.Dispatch(
        "ctx",
        state="failed",
        liveness=liveness,
        host_liveness=host,
        liveness_reason=reason,
    )
    assert coordination._agent_exit_proved(shown) is False
    ctx = context(repo)
    assert ctx.life_evidence(shown, "worker")


@pytest.mark.parametrize(
    "wrong",
    [
        "task_id",
        "terminal",
        "dispatch_id",
        "run_seq",
        "decision",
        "question",
        "liveness",
        "host_liveness",
    ],
)
def test_recovery_holds_missing_or_conflicting_ownership(
    repo: Path, monkeypatch: pytest.MonkeyPatch, wrong: str
) -> None:
    ctx, old = _interrupted_decision(repo, monkeypatch, live=True)
    if wrong in ("task_id", "terminal", "dispatch_id"):
        ctx.orca.shown[old.dispatch_id] = replace(
            ctx.orca.shown[old.dispatch_id], **{wrong: "unrelated"}
        )
    elif wrong == "run_seq":
        old.run_seq += 1
    elif wrong == "question":
        old.decision["question_ids"] = ["Q999"]
    elif wrong in ("liveness", "host_liveness"):
        value = "unverifiable" if wrong == "liveness" else "exited"
        ctx.orca.shown[old.dispatch_id] = replace(
            ctx.orca.shown[old.dispatch_id], **{wrong: value}
        )
    else:
        old.decision = {}
    ctx.driver.save(ctx.state_path)
    assert coordination.next_assignment(repo, SLUG, context=ctx)["action"] == "held"
    coordination.settle(ctx, old)
    assert not any(c[0] == "worker_release" for c in ctx.orca.calls)


def _limited_worker(repo: Path, *, implement: bool = False, tool: str = "claude-code"):
    """A dispatched worker of the automatic build `tool` that began its stage
    and shows its harness's quota-stop status."""
    from _coordination_double import _plan_worker, _review_worker

    ctx = launched_context(repo)
    ws = state.load(repo, SLUG)
    ws.state["workflow"] = {"reviews": "reviewed", "stops": "start-and-end"}
    if tool != "claude-code":
        ws.state.setdefault("runners", {})["build"] = tool
    state.save(ws)
    if implement:
        _plan_worker(repo)(ctx.orca)
        _review_worker(repo)(ctx.orca)
    result = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert result["action"] == "await"
    assignment = ctx.driver.assignment
    assert assignment is not None and assignment.tool == tool
    target = ("--target", ",".join(assignment.phases)) if assignment.phases else ()
    assert _adlc(repo, "begin", assignment.stage, SLUG, "--tool", tool, *target) == 0
    if implement:
        assert _adlc(repo, "phase", "start", SLUG, "ph1-first") == 0
    ctx.orca.screens[assignment.terminal] = [LIMIT_LINES[tool]]
    return ctx, assignment


def _next_command(ctx: coordination.WorkerCoordinator) -> coordination.WorkerCoordinator:
    """The context of the next command on the same Orca: it reads the quota
    again, as each `./adlc orca` command does."""
    return coordination.WorkerCoordinator(ctx.root, SLUG, orca=ctx.orca)


@pytest.mark.parametrize(
    ("tool", "used", "replacement", "third"),
    [
        ("claude-code", {"claude": 50, "codex": 60, "gemini": 10}, "antigravity", "codex"),
        ("codex", {"claude": 60, "codex": 50, "gemini": 10}, "antigravity", "claude-code"),
        ("antigravity", {"claude": 10, "codex": 60, "gemini": 50}, "claude-code", "codex"),
    ],
)
def test_usage_limit_replacement_completes_and_commits_its_implement_target(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    used: dict[str, float],
    replacement: str,
    third: str,
) -> None:
    """Keep-list item 5: the usage-limit switch of each build harness stops
    only the old dispatch and keeps its uncommitted edit; the replacement uses
    applicable active loads followed by remaining quota among eligible harnesses,
    and completes the same phases after its own limit is switched again."""
    from _coordination_double import _implementation_worker
    from test_adlc_quota import _reading


    monkeypatch.setattr(quota, "read", lambda: _reading(**used))
    model = {
        "claude-code": "claude-opus-5-5",
        "codex": "gpt-6.1-sol",
        "antigravity": "gemini-4-neon",
    }[tool]
    monkeypatch.setenv("ADLC_LAUNCH_TOOL", tool)
    monkeypatch.setenv("ADLC_LAUNCH_MODEL", model)
    monkeypatch.setenv("ADLC_LAUNCH_EFFORT", "high")
    ctx, old = _limited_worker(repo, implement=True, tool=tool)
    identity = {
        key: lifecycle.open_run(state.load(repo, SLUG).state)[key]
        for key in ("model", "provider", "effort")
    }
    (repo / "src/app.py").write_text("print('unfinished')\n")
    ctx = _next_command(ctx)
    held = coordination.next_assignment(repo, SLUG, context=ctx)
    assert (held["action"], held["reason"], held["next"]) == (
        "held",
        "usage-limit",
        "./adlc orca switch-after-usage-limit demo",
    )
    result = coordination.switch_after_usage_limit(
        repo, SLUG, orca=ctx.orca, context=ctx
    )
    assert result["action"] == "await", result
    new = ctx.driver.assignment
    assert new and new.tool == replacement and new.phases == old.phases
    assert (repo / "src/app.py").read_text() == "print('unfinished')\n"
    record = state.load(repo, SLUG).state
    abandoned = [row for row in record["execution"] if row["kind"] == "abandoned"]
    assert len(abandoned) == 1 and abandoned[0]["phases"] == old.phases
    assert abandoned[0]["ended"] is None and lifecycle.open_run(record) is None
    assert {key: abandoned[0][key] for key in identity} == identity
    assert not any(
        row["kind"] == "phase" and row["ended"] is None for row in record["execution"]
    )
    assert record["runners"] == {"build": replacement, "excluded": [tool]}

    # The replacement reaches its own limit and is switched again.
    ctx.orca.screens[new.terminal] = [LIMIT_LINES[replacement]]
    ctx = _next_command(ctx)
    assert coordination.next_assignment(repo, SLUG, context=ctx)["reason"] == (
        "usage-limit"
    )
    again = coordination.switch_after_usage_limit(
        repo, SLUG, orca=ctx.orca, context=ctx
    )
    assert again["action"] == "await", again
    assert ctx.driver.assignment and ctx.driver.assignment.tool == third
    assert state.load(repo, SLUG).state["runners"] == {
        "build": third,
        "excluded": [tool, replacement],
    }
    assert [c for c in ctx.orca.calls if c[0] == "worker_stop"] == [
        ("worker_stop", old.dispatch_id),
        ("worker_stop", new.dispatch_id),
    ]
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", ctx.driver.assignment.terminal)
    monkeypatch.setattr(orca_cli, "Orca", lambda *args, **kwargs: ctx.orca)
    delivery = _implementation_worker(repo, tool=third)(ctx.orca)
    verdict = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(ctx, delivery.messages[0]),
        read_delivery=False,
    )
    assert verdict.accepted, verdict.reasons


#: The report's provider entry of each build harness, as `_reading` names it.
PROVIDER_KEYS = {"claude-code": "claude", "codex": "codex", "antigravity": "gemini"}


@pytest.mark.parametrize("working", [False, True])
@pytest.mark.parametrize("tool", ["claude-code", "codex", "antigravity"])
def test_ended_turn_at_the_cutoff_reports_usage_limit(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tool: str, working: bool
) -> None:
    """Keep-list item 5: a worker that no longer works, with no completion and
    no status line, whose harness and model the report puts at the cutoff,
    is switched after its exit proof; the control step changes only the
    worker to working, and nothing is stopped or recorded on the reading.
    The fixture's workers write no hook events, so Orca's idle prompt tells
    the two apart, as for a kept-open Antigravity terminal."""
    from test_adlc_quota import _reading


    used = {"claude": 10, "codex": 20, "gemini": 30}
    readings = [_reading(**used)]
    monkeypatch.setattr(quota, "read", lambda: readings[-1])
    ctx, old = _limited_worker(repo, tool=tool)
    ctx.orca.screens[old.terminal] = []
    readings.append(_reading(**{**used, PROVIDER_KEYS[tool]: 99}))
    if working:
        monkeypatch.setattr(
            ctx.orca,
            "terminal_wait_idle",
            lambda handle, timeout_ms: orca_cli.Wait(False, "timeout"),
        )
    planned = coordination.next_assignment(repo, SLUG, context=_next_command(ctx))
    before = (
        ctx.state_path.read_bytes(),
        (repo / "docs/features/demo/adlc.yml").read_bytes(),
    )
    ctx = _next_command(ctx)
    result = coordination.switch_after_usage_limit(
        repo, SLUG, orca=ctx.orca, context=ctx
    )
    if working:
        assert planned.get("reason") != "usage-limit", planned
        assert result["action"] == "held"
        assert not any(c[0] == "worker_stop" for c in ctx.orca.calls)
        assert before == (
            ctx.state_path.read_bytes(),
            (repo / "docs/features/demo/adlc.yml").read_bytes(),
        )
        return
    assert (planned["action"], planned["reason"]) == ("held", "usage-limit")
    assert result["action"] == "await", result
    assert [c for c in ctx.orca.calls if c[0] == "worker_stop"] == [
        ("worker_stop", old.dispatch_id)
    ]
    new = ctx.driver.assignment
    assert new is not None and new.tool != tool and new.stage == old.stage
    assert state.load(repo, SLUG).state["runners"]["excluded"] == [tool]


@pytest.mark.parametrize("held_first", [False, True])
def test_usage_limit_switch_restarts_a_repair_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch, held_first: bool
) -> None:
    """Keep-list item 5: a repair that its usage limit stopped restarts with
    the same reason and prior assignment on a build harness below the
    cutoff. While none is below it, the switch holds with the whole cause,
    `plan` keeps answering `usage-limit`, and the next switch run once one is
    below restores and dispatches the same repair."""
    from test_adlc_quota import _reading


    readings = [_reading(claude=10, codex=20, gemini=30)]
    monkeypatch.setattr(quota, "read", lambda: readings[-1])
    ctx, _ = _prepare_accepted_stage(repo, stage="plan")
    monkeypatch.setattr(
        worker_observation,
        "assessment",
        lambda *_a, **_kw: worker_observation.ExecutionEvidence(
            "completed", "hooks", "turn ended"
        ),
    )
    launched = coordination.launch(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        repair=True,
        reason="fix integration defect",
    )
    assert launched["action"] == "await", launched
    repair = ctx.driver.assignment
    assert repair is not None and coordination._is_repair(repair)
    assert repair.tool == "claude-code"
    prior = repair.settlement["prior_assignment"]
    assert (
        _adlc(repo, "begin", "implement", SLUG, "--repair", "--tool", "claude-code")
        == 0
    )
    ctx.orca.screens[repair.terminal] = [LIMIT_LINES["claude-code"]]
    readings.append(_reading(claude=10, codex=99, gemini=99 if held_first else 30))
    ctx = _next_command(ctx)
    assert coordination.next_assignment(repo, SLUG, context=ctx)["reason"] == (
        "usage-limit"
    )
    switched = coordination.switch_after_usage_limit(
        repo, SLUG, orca=ctx.orca, context=ctx
    )
    if held_first:
        assert switched["action"] == "held", switched
        assert switched["reason"].startswith("usage-limit: ")
        assert ctx.driver.assignment is None
        assert ctx.driver.usage_limit_switch["settlement"]["prior_assignment"] == prior
        for _ in range(2):
            ctx = _next_command(ctx)
            planned = coordination.next_assignment(repo, SLUG, context=ctx)
            assert (planned["action"], planned["reason"]) == ("held", "usage-limit")
        readings.append(_reading(claude=10, codex=99, gemini=30))
        ctx = _next_command(ctx)
        switched = coordination.switch_after_usage_limit(
            repo, SLUG, orca=ctx.orca, context=ctx
        )
    assert switched["action"] == "await", switched
    restarted = ctx.driver.assignment
    assert restarted is not None and coordination._is_repair(restarted)
    assert (restarted.step, restarted.tool) == ("dispatched", "antigravity")
    assert restarted.settlement["repair_reason"] == "fix integration defect"
    assert restarted.settlement["prior_assignment"] == prior
    assert ctx.driver.usage_limit_switch == {"dispatch_id": repair.dispatch_id}
    assert state.load(repo, SLUG).state["runners"]["excluded"] == ["claude-code"]


def test_usage_limit_missing_exit_proof_changes_no_saved_state(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _ = _limited_worker(repo)
    before = (
        ctx.state_path.read_bytes(),
        (repo / "docs/features/demo/adlc.yml").read_bytes(),
    )
    monkeypatch.setattr(ctx.orca, "worker_stop", lambda dispatch: {"state": "stopping"})
    result = coordination.switch_after_usage_limit(
        repo, SLUG, orca=ctx.orca, context=ctx
    )
    assert result["action"] == "held"
    assert len(_calls(ctx, "worker_start")) == 1
    assert before == (
        ctx.state_path.read_bytes(),
        (repo / "docs/features/demo/adlc.yml").read_bytes(),
    )


def test_operator_wait_precedes_usage_limit_repair(repo: Path) -> None:
    """A shown question with no answer is the operator wait that the
    usage-limit repair waits for; no stop reaches that terminal."""
    ctx, assignment = _limited_worker(repo)
    _shows_question(repo, assignment.terminal, ctx.orca)
    record = state.load(repo, SLUG).state
    assert coordination._usage_limit_dispatch(ctx, assignment, record, ctx.orca) is None
    result = coordination.switch_after_usage_limit(
        repo, SLUG, orca=ctx.orca, context=ctx
    )
    assert result["action"] == "held"
    assert not any(c[0] == "worker_stop" for c in ctx.orca.calls)


@pytest.mark.parametrize("mismatch", ["dispatch", "task", "terminal", "tool"])
def test_usage_limit_repair_rejects_other_worker_or_output(
    repo: Path, mismatch: str
) -> None:
    ctx, assignment = _limited_worker(repo)
    shown = ctx.orca.dispatches[assignment.dispatch_id]
    if mismatch in ("dispatch", "task", "terminal"):
        key = {"dispatch": "dispatch_id", "task": "task_id", "terminal": "terminal"}[
            mismatch
        ]
        ctx.orca.shown[assignment.dispatch_id] = replace(shown, **{key: "other"})
    else:
        assignment.tool = "codex"
        ctx.driver.save(ctx.state_path)
    result = coordination.switch_after_usage_limit(
        repo, SLUG, orca=ctx.orca, context=ctx
    )
    assert result["action"] == "held"
    assert not any(c[0] == "worker_stop" for c in ctx.orca.calls)


@pytest.mark.parametrize("outcome", ["failed", "outcome_unknown"])
def test_a_failed_start_saves_its_dispatch_for_a_late_report_or_a_drop(
    repo: Path, outcome: str
) -> None:
    """LT-98: dispatches ctx_19be5b386b8f (outcome_unknown) and ctx_7fcbdc78e5ad
    (failed at agent_readiness) left an assignment with no Dispatch id, so
    every later launch, verify-completion, and drop refused it."""
    ctx = launched_context(repo)
    ctx.orca.fail_start = orca_cli.OrcaError(
        ("orchestration", "worker-start"),
        exit_code=1,
        code=outcome,
        receipt={
            "taskId": "task_9",
            "dispatchId": "ctx_9",
            "state": outcome,
            "failedStage": "agent_readiness",
            "effects": [{"kind": "terminal", "id": "term_9"}],
        },
    )
    held = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert held["action"] == "held"
    saved = coordination.DriverState.load(ctx.state_path, SLUG, str(repo.resolve()))
    assert saved.assignment is not None
    assert (
        saved.assignment.dispatch_id,
        saved.assignment.task_id,
        saved.assignment.terminal,
        saved.assignment.step,
    ) == ("ctx_9", "task_9", "term_9", "dispatched")
    awaiting = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert awaiting["action"] == "await" and awaiting["dispatch_id"] == "ctx_9"
    assert len([c for c in ctx.orca.calls if c[0] == "worker_start"]) == 1
    saved = coordination.DriverState.load(ctx.state_path, SLUG, str(repo.resolve()))
    ctx.orca.shown["ctx_9"] = orca_cli.Dispatch(
        "ctx_9", state="failed", liveness="unverifiable"
    )
    assert not coordination.drop_assignment(repo, SLUG, orca=ctx.orca)["dropped"]
    assert (
        coordination.DriverState.load(
            ctx.state_path, SLUG, str(repo.resolve())
        ).assignment
        == saved.assignment
    )
    ctx.orca.shown["ctx_9"] = orca_cli.Dispatch(
        "ctx_9", state="failed", liveness="exited"
    )
    assert coordination.drop_assignment(repo, SLUG, orca=ctx.orca)["dropped"]


def test_a_presentation_terminal_takes_the_new_assignments_title(
    repo: Path,
) -> None:
    """The coordinator names a terminal by its title, and a tab with an older
    title left the operator unable to match that name (LT-147): the
    presentation's new terminal carries the new assignment's title, and the
    author's old tab keeps its own."""
    ctx = context(repo)
    old = "specification | Demo feature | claude-code"
    ctx.orca.terminals["term_author"] = orca_cli.Terminal("term_author", title=old)
    ctx.driver.authors["specification"] = {
        "terminal": "term_author",
        "tool": "claude-code",
        "model": "claude-sonnet-5-5",
        "effort": "high",
        "session": "",
    }
    ctx.driver.save(ctx.state_path)
    answer = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert answer["action"] == "await"
    assignment = ctx.driver.assignment
    assert assignment is not None
    assert assignment.kind == "present" and assignment.terminal != "term_author"
    assert ctx.orca.terminals[assignment.terminal].title == assignment.title
    assert ctx.orca.terminals["term_author"].title == old
    assert not [c for c in _calls(ctx, "terminal_rename") if c[1] == "term_author"]


def test_assignment_drop_closes_its_own_terminal_without_an_operator_wait(
    repo: Path,
) -> None:
    """Orca cannot prove the exit of an agent in a terminal that ADLC created,
    so drop closes that terminal when no operator wait shows in it; an
    operator wait keeps the terminal and the assignment."""
    from adlc import orca_cli

    ctx = launched_context(repo, agent_first=False)
    coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assignment = ctx.driver.assignment
    assert assignment is not None and assignment.created_terminal
    ctx.orca.shown[assignment.dispatch_id] = orca_cli.Dispatch(
        assignment.dispatch_id,
        state="failed",
        liveness="live",
        liveness_reason="stale_status",
    )
    _shows_question(repo, assignment.terminal, ctx.orca)

    result = coordination.drop_assignment(repo, SLUG, orca=ctx.orca)

    assert result["dropped"] is False
    assert not _calls(ctx, "terminal_close")
    assert assignment.terminal in ctx.orca.terminals


def _shown(
    liveness: dict[str, str], observation: dict[str, Any] | None, worker_state: str
) -> dict[str, Any]:
    """`worker-show` as Orca 1.4.221 answers it: the fleet row and the
    execution host's observation sit beside the worker row, not inside it."""
    return {
        "dispatch": {"id": "ctx_accept", "status": "completed"},
        "worker": {
            "dispatchId": "ctx_accept",
            "state": worker_state,
            "stage": "settled",
            "agentTerminalHandle": "term_accept",
        },
        "projection": {
            "dispatchId": "ctx_accept",
            "liveness": liveness,
            "resource": {"terminalState": "retained"},
        },
        "terminal": None,
        "observation": observation,
    }


GAP = {"verdict": "unverifiable", "reason": "missing_status"}
HOST_EXITED = {"status": "exited", "exactWorker": True}


@pytest.mark.parametrize(
    "liveness,observation,worker_state,proved",
    [
        # LT-154: dispatch ctx_49a8df5cd1ff, closed by the operator.
        (GAP, HOST_EXITED, "succeeded", True),
        ({**GAP, "reason": "stale_status"}, HOST_EXITED, "succeeded", False),
        ({**GAP, "reason": "restored_unconfirmed"}, HOST_EXITED, "succeeded", False),
        (GAP, {**HOST_EXITED, "exactWorker": False}, "succeeded", False),
        (GAP, {"status": "missing", "exactWorker": False}, "succeeded", False),
        (GAP, {"status": "live", "exactWorker": True}, "succeeded", False),
        (GAP, {"status": "unverifiable", "exactWorker": True}, "succeeded", False),
        (GAP, None, "succeeded", False),
        ({"verdict": "live"}, HOST_EXITED, "succeeded", False),
        (GAP, None, "failed", False),
    ],
    ids=[
        "lt154-missing-status",
        "stale-status",
        "restored-unconfirmed",
        "another-process",
        "terminal-missing",
        "host-live",
        "host-unverifiable",
        "no-observation",
        "fleet-live-decides",
        "failed-dispatch",
    ],
)
def test_the_execution_hosts_exit_verdict_outranks_a_fleet_gap(
    repo: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    liveness: dict[str, str],
    observation: dict[str, Any] | None,
    worker_state: str,
    proved: bool,
) -> None:
    """LT-154: Orca showed the operator-closed accept worker as host `exited`
    with fleet `unverifiable` / `missing_status`, and the drop refused. Orca's
    recovery reference ranks the host's verdict above a fleet row that names a
    gap on this client; every other absence still proves nothing."""
    from _orca_double import Fake, _step

    ctx = context(repo)
    ctx.driver.assignment = coordination.Assignment(
        stage="accept", dispatch_id="ctx_accept", terminal="term_accept"
    )
    ctx.driver.save(ctx.state_path)
    fake = Fake(tmp_path_factory.mktemp("orca"), monkeypatch)
    answer = _step(
        "orchestration", "worker-show", **_shown(liveness, observation, worker_state)
    )
    orca = fake.play(answer, answer)
    shown = orca.worker_show("ctx_accept")
    assert (ctx.life_evidence(shown, "accept | Demo | claude-code") == "") is proved
    dropped = coordination.drop_assignment(repo, SLUG, orca=orca)
    assert dropped["dropped"] is proved, dropped
    assert [call[:2] for call in fake.calls()] == [["orchestration", "worker-show"]] * 2


def _commit_on_default_branch(repo: Path, path: str, text: str) -> str:
    """Commit `path` on the default branch and publish it as origin's; the
    feature branch stays checked out."""
    from _coordination_double import _git, _write

    from adlc import workspace

    default = workspace.default_branch_head(repo)
    assert default is not None
    branch, _ = default
    feature = _git(repo, "branch", "--show-current")
    _git(repo, "checkout", "-q", branch)
    _write(repo, path, text)
    if path == "adlc":
        (repo / path).chmod(0o755)
    _git(repo, "add", "--", path)
    _git(repo, "commit", "-qm", f"main changes {path}")
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", f"refs/remotes/origin/{branch}", sha)
    _git(repo, "checkout", "-q", feature)
    return sha


def test_a_secret_shaped_coordination_question_is_refused_before_any_write(
    tmp_path: Path,
) -> None:
    """`./adlc orca record` copies a saved coordination decision into the
    committed record, so a question shaped like a Linear credential is
    refused and the driver state stays as it was."""
    from adlc.state import StateError

    coordination.coordinator_question(
        tmp_path, SLUG, text="The worker is stopped; retry it?", decision="Retry."
    )
    target = tmp_path / "docs/features/demo/.driver.json"
    before = target.read_bytes()
    with pytest.raises(StateError):
        coordination.coordinator_question(
            tmp_path, SLUG, text="lin_api_" + "A" * 40, decision="Retry."
        )
    assert target.read_bytes() == before


class StartOrca(FakeOrca):
    """A real temporary checkout with observable Orca create calls."""

    def __init__(self, parent: Path) -> None:
        super().__init__()
        self.path = parent / "new-thing"
        self.source = parent / "start-repository"
        self.source.mkdir()
        _git_cmd(self.source, "init", "-q", "-b", "main")
        _git_cmd(self.source, "config", "user.name", "ADLC Test")
        _git_cmd(self.source, "config", "user.email", "adlc@example.invalid")
        _git_cmd(self.source, "commit", "-q", "--allow-empty", "-m", "start")
        origin = parent / "start-origin.git"
        _git_cmd(self.source, "init", "-q", "--bare", str(origin))
        _git_cmd(self.source, "remote", "add", "origin", str(origin))
        _git_cmd(self.source, "push", "-q", "origin", "main")
        _git_cmd(self.source, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.created = False

    def worktree_list(self) -> tuple[orca_cli.ListedWorktree, ...]:
        self.calls.append(("worktree_list",))
        return (
            (orca_cli.ListedWorktree(str(self.path), "new-thing", False),)
            if self.created
            else ()
        )

    def worktree_create(
        self, name: str, *, linear_issue: str = "", base_branch: str = ""
    ) -> orca_cli.Worktree:
        from adlc import install

        created = super().worktree_create(name, linear_issue=linear_issue, base_branch=base_branch)
        _git_cmd(self.source, "worktree", "add", "-q", "-b", name, str(self.path), base_branch or "origin/main")
        self.path.mkdir(parents=True, exist_ok=True)
        # Codex worker and coordinator launches load hook definitions from the checkout;
        # coordinator instructions load via `adlc.resources` (LT-1083).
        for relative, payload in (
            (coordination.CODEX_WORKER_HOOKS, install._default_codex_worker_hooks()),
            (
                coordination.CODEX_COORDINATOR_HOOKS,
                install._default_codex_coordinator_hooks(),
            ),
        ):
            target = self.path / relative
            target.parent.mkdir(exist_ok=True)
            target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        self.created = True
        for handle, terminal in list(self.terminals.items()):
            if terminal.worktree_path == created.path:
                self.terminals[handle] = replace(terminal, worktree_path=str(self.path))
                self.screens[handle] = [
                    line.replace(created.path, str(self.path))
                    for line in self.screens[handle]
                ]
        return orca_cli.Worktree(f"repo1::{self.path}", str(self.path))

    def terminal_create(
        self, text: str, title: str, *, worktree: str = "active"
    ) -> orca_cli.Terminal:
        terminal = super().terminal_create(text, title, worktree=worktree)
        terminal = replace(terminal, worktree_path=str(self.path))
        self.terminals[terminal.handle] = terminal
        return terminal


def start_fixture(fake: StartOrca, **options: Any) -> tuple[int, str]:
    # These retained coordinator tests exercise the explicit coordinator path.
    options.setdefault("execution_mode", "coordinator")
    out = options.pop("out", io.StringIO())
    code = coordination.start_feature(
        fake.source,
        "new-thing",
        orca=fake,
        out=out,
        sleep=options.pop("sleep", lambda seconds: None),
        environment_ready=options.pop("environment_ready", lambda path: True),
        **options,
    )
    return code, out.getvalue()


#: A blocker title that would run commands if any part of it reached a shell.
HOSTILE_TITLE = "$(touch pwned); `id` && rm -rf ~"


def _blocked_issue(fake: FakeOrca) -> None:
    """LT-9, blocked by a started LT-7 and a canceled LT-6; LT-9 itself
    blocks LT-8 and relates to LT-5, which are no blockers."""

    def relation(kind: str, direction: str, key: str) -> dict[str, Any]:
        return {
            "type": kind,
            "direction": direction,
            "relatedIssue": {"identifier": key, "title": HOSTILE_TITLE},
        }

    fake.issues = {
        "LT-9": {
            "state": {"type": "unstarted"},
            "relations": [
                relation("blocks", "inbound", "LT-7"),
                relation("blocks", "inbound", "LT-6"),
                relation("blocks", "outbound", "LT-8"),
                relation("related", "inbound", "LT-5"),
            ],
        },
        "LT-7": {"state": {"type": "started"}, "title": HOSTILE_TITLE},
        "LT-6": {"state": {"type": "canceled"}, "title": HOSTILE_TITLE},
    }


@pytest.mark.usefixtures("hooks_loaded")
@pytest.mark.parametrize("worktree", ["new", "found"])
def test_a_start_from_a_blocked_issue_asks_the_operator_once(
    tmp_path: Path, worktree: str
) -> None:
    """An inbound blocker that is neither done nor canceled refuses the first
    start before it creates a worktree or saves the request, and names the
    operator's answer; the answer is saved, and a resume reads Linear no more.
    Only keys reach Orca's argument lists; no title does (LT-162)."""
    fake = StartOrca(tmp_path)
    _blocked_issue(fake)
    if worktree == "found":
        fake.worktree_create("new-thing")
        fake.calls.clear()
    with pytest.raises(state.StateError) as refused:
        start_fixture(fake, linear_issue="LT-9")
    assert refused.value.operator_item == "stop-or-resume"
    assert not any(call[0] == "worktree_create" for call in fake.calls)
    assert "pwned" not in repr(fake.calls)
    state_file = fake.path / "docs/features/new-thing/.driver.json"
    assert (
        not state_file.exists()
        or not coordination.DriverState.load(
            state_file, "new-thing", str(fake.path)
        ).start
    )

    reason = "LT-7 renames a field this feature does not read"
    code, text = start_fixture(fake, linear_issue="LT-9", despite_blockers=reason)
    assert code == 0
    saved = coordination.DriverState.load(state_file, "new-thing", str(fake.path))
    assert saved.start["linear_issue"] == "LT-9"
    assert saved.start["despite_blockers"] == reason
    assert start_fixture(fake)[0] == 0
    assert start_fixture(fake, linear_issue="LT-9")[0] == 0


def test_open_blockers_fetches_once_and_uses_fast_path_for_completed_blockers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AD-666: multiple completed same-repo blockers fetch origin once and resolve
    ownership directly from their completion commit without scanning every remote
    branch with git grep; cross-repo fallback scans only adlc.yml records."""
    origin = tmp_path / "origin.git"
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=repo, check=True)
    for key, slug in (("LT-101", "blocker-one"), ("LT-102", "blocker-two")):
        path = repo / "docs/features" / slug / "adlc.yml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"slug: {slug}\ntask: https://linear.app/team/issue/{key}/{slug}\n",
            encoding="utf-8",
        )
    subprocess.run(["git", "add", "docs/features"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "add blockers"], cwd=repo, check=True)
    merged_sha = state.head(repo)
    subprocess.run(["git", "push", "-q", "origin", "HEAD:main"], cwd=repo, check=True)
    subprocess.run(
        ["git", "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
        cwd=repo,
        check=True,
    )

    class BlockerOrca:
        def linear(self, *args: str) -> dict[str, Any]:
            key = args[2]
            if key == "LT-200":
                return {
                    "issue": {"identifier": key, "state": {"type": "unstarted"}},
                    "relations": [
                        {"type": "blocks", "direction": "inbound", "relatedIssue": {"identifier": "LT-101"}},
                        {"type": "blocks", "direction": "inbound", "relatedIssue": {"identifier": "LT-102"}},
                        {"type": "blocks", "direction": "inbound", "relatedIssue": {"identifier": "LT-103"}},
                    ],
                }
            bodies = {
                "LT-101": f"🤖 adlc — blocker-one\nMerged in {merged_sha}.",
                "LT-102": f"🤖 adlc — blocker-two\nMerged in {merged_sha}.",
                "LT-103": "🤖 adlc — other-repo-slug\nMerged in deadbeef.",
            }
            return {
                "issue": {"identifier": key, "state": {"type": "completed"}},
                "comments": [{"body": bodies[key]}],
            }

    git_calls: list[tuple[str, ...]] = []
    real_git = coordination._git

    def tracked_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        git_calls.append(args)
        return real_git(root, *args)

    monkeypatch.setattr(coordination, "_git", tracked_git)
    monkeypatch.setenv("GIT_LITERAL_PATHSPECS", "1")
    assert coordination._open_blockers(BlockerOrca(), "LT-200", root=repo) == []
    assert sum(1 for call in git_calls if call and call[0] == "fetch") == 1
    grep_calls = [call for call in git_calls if call and call[0] == "grep"]
    assert grep_calls
    assert all(call[-1] == ":(glob)docs/features/**/adlc.yml" for call in grep_calls)
    assert not any("/issue/LT-101" in call or "/issue/LT-102" in call for call in grep_calls)


REASON = "ordinary research of one existing mechanism"


def _assess(fake: StartOrca, need: str, reason: str = REASON) -> dict[str, Any]:
    return coordination.save_specification_selection(
        fake.path, "new-thing", need=need, reason=reason
    )


def test_a_start_keeps_a_shell_that_shows_the_operators_work(tmp_path: Path) -> None:
    """A start closes the shells that Orca opened with the worktree only when
    they show no one's work, so a shell the operator used stays open."""
    fake = StartOrca(tmp_path)
    fake.worktree_create("new-thing")
    fake.screens["term_first"] = ["operator ran a command", "operator %"]
    assert start_fixture(fake, title="New thing", description="Request.")[0] == 0
    assert "term_first" in fake.terminals
    assert "term_setup" not in fake.terminals


def _driver_file(fake: StartOrca) -> Path:
    return fake.path / "docs/features/new-thing/.driver.json"


@pytest.mark.usefixtures("hooks_loaded")
def test_conflicting_resume_keeps_saved_branch_and_initial_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2: a new option cannot replace the saved feature identity."""
    fake = StartOrca(tmp_path)
    _git_cmd(fake.source, "checkout", "-q", "-b", "prod")
    _git_cmd(fake.source, "push", "-q", "origin", "prod")
    _git_cmd(fake.source, "checkout", "-q", "main")
    _git_cmd(fake.source, "commit", "-q", "--allow-empty", "-m", "main-ahead")
    _git_cmd(fake.source, "push", "-q", "origin", "main")
    # External completed blocker with an unknown merge SHA does not block startup.
    fake.issues = {
        "LT-9": {
            "state": {"type": "unstarted"},
            "relations": [{"type": "blocks", "direction": "inbound", "relatedIssue": {"identifier": "EXT-1"}}],
        },
        "EXT-1": {
            "state": {"type": "completed"},
            "comments": [
                {"body": "<!-- adlc:external-feature -->\nMerged in " + ("f" * 40) + ".\n\nDone."}
            ],
        },
    }
    assert start_fixture(fake, linear_issue="LT-9", base_branch="prod", build="codex")[0] == 0
    request = coordination.DriverState.load(_driver_file(fake), "new-thing", str(fake.path)).start
    # Pre-begin recovery record creation seeds base_branch and base_commit from start request.
    record = coordination._create_from_start(fake.path, "new-thing", state.now(), request)
    control.decide(
        record,
        state.now(),
        question=execution.RESET_QUESTION.format(target="specification"),
        decision="reset specification before begin",
        by="agent",
        klass="engineering-local",
    )
    state.save(record)
    monkeypatch.setattr(control, "require_own_orca_worktree", lambda *args: None)
    assert (
        control.main(
            ["begin", "specification", "new-thing", "--tool", "codex", "--title", "New thing", "--unlinked"],
            root=fake.path,
        )
        == 0
    )
    before = record.path.read_bytes(), _driver_file(fake).read_bytes(), _git_cmd(fake.path, "rev-parse", "HEAD")
    with pytest.raises(state.StateError):
        start_fixture(fake, base_branch="batch/webui-v2")
    assert (record.path.read_bytes(), _driver_file(fake).read_bytes(), _git_cmd(fake.path, "rev-parse", "HEAD")) == before
    assert start_fixture(fake, base_branch="origin/prod")[0] == 0
    saved = state.load(fake.path, "new-thing").state
    assert saved["base_branch"] == "prod"
    assert saved["base_commit"] == request["base_commit"]


@pytest.mark.usefixtures("hooks_loaded")
@pytest.mark.parametrize("bad", [{"route": "unknown"}, {"stops": "unknown"}, {"unattended_merge": "yes"}, []])
def test_invalid_repository_workflow_starts_no_worker(tmp_path: Path, bad: Any) -> None:
    """Keep-list 2: a malformed repository choice writes no start request."""
    fake = StartOrca(tmp_path)
    fake.worktree_create("new-thing")
    path = fake.path / ".adlc/config.yml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump({"version": 1, "workflow": bad}))
    before = path.read_bytes()
    fake.calls.clear()
    with pytest.raises(state.StateError):
        coordination.start_feature(fake.path, "new-thing", orca=fake, title="New thing", description="Request.", build="codex", execution_mode="coordinator", environment_ready=lambda _: True, sleep=lambda _: None)
    assert path.read_bytes() == before
    assert not _driver_file(fake).exists()
    assert not any(call[0] in ("worktree_create", "terminal_create") for call in fake.calls)
    path.write_text(yaml.safe_dump({"version": 1, "workflow": {"route": "direct", "stops": "no-stops"}}))
    assert coordination.start_feature(fake.path, "new-thing", orca=fake, title="New thing", description="Request.", build="codex", execution_mode="coordinator", environment_ready=lambda _: True, sleep=lambda _: None) == 0
    saved = coordination.DriverState.load(_driver_file(fake), "new-thing", str(fake.path))
    temporary = coordination._feature_record(fake.path, "new-thing", saved.start).state
    assert temporary["workflow"] == {"route": "direct", "stops": "no-stops"}


@pytest.mark.usefixtures("hooks_loaded")
def test_start_reviews_are_saved_without_replacing_a_resume_choice(
    tmp_path: Path,
) -> None:
    """Keep-list 2: reviews and stops survive a resume as independent choices."""
    fake = StartOrca(tmp_path)
    assert (
        start_fixture(
            fake,
            title="New thing",
            description="Request.",
            route="phased",
            stops_entry="no-stops",
        )[0]
        == 0
    )
    saved = coordination.DriverState.load(
        _driver_file(fake), "new-thing", str(fake.path)
    )
    assert (saved.start["route"], saved.start["stops"]) == ("phased", "no-stops")
    temporary: dict[str, Any] = {}
    coordination.apply_start_selection(temporary, saved.start)
    assert temporary["workflow"] == {"route": "phased", "stops": "no-stops"}
    temporary["workflow"]["route"] = "reviewed"
    coordination.apply_start_selection(temporary, saved.start)
    assert temporary["workflow"] == {"route": "reviewed", "stops": "no-stops"}
    assert start_fixture(fake, route="direct", stops_entry="every-stop")[0] == 0
    resumed = coordination.DriverState.load(
        _driver_file(fake), "new-thing", str(fake.path)
    )
    assert resumed.start == saved.start


@pytest.mark.parametrize("reviews", ["unknown-entry", "secured"])
def test_invalid_start_reviews_accept_no_request_and_start_no_worker(
    tmp_path: Path, reviews: str
) -> None:
    """Keep-list 2: refuse invalid workflow before storing it, with a valid control."""
    fake = StartOrca(tmp_path)
    if reviews == "secured":
        fake.worktree_create("new-thing")
        record = state.create(fake.path, "new-thing", state.now())
        record.state["risk"] = "low"
        record.state["execution"].append(
            {
                "seq": 1,
                "kind": "run",
                "started": state.now(),
                "ended": None,
                "stage": "specification",
                "tool": "claude-code",
            }
        )
        state.save(record)
        before = record.path.read_bytes()
        fake.calls.clear()
    with pytest.raises(state.StateError):
        start_fixture(fake, title="New thing", description="Request.", route=reviews)
    assert not _driver_file(fake).exists()
    assert not any(
        call[0] in ("worktree_create", "terminal_create") for call in fake.calls
    )
    if reviews == "secured":
        assert record.path.read_bytes() == before
        record.state["risk"] = "high"
        state.save(record)
        before = record.path.read_bytes()
        assert start_fixture(fake, route="secured")[0] == 0
        assert record.path.read_bytes() == before
    else:
        assert (
            start_fixture(
                fake, title="New thing", description="Request.", route="phased"
            )[0]
            == 0
        )
        assert (
            coordination.DriverState.load(
                _driver_file(fake), "new-thing", str(fake.path)
            ).start["route"]
            == "phased"
        )
    assert any(call[0] == "terminal_create" for call in fake.calls)


@pytest.mark.parametrize(
    ("key", "option"),
    [
        ({"tool": "codex", "model": "gpt-6.2-sol", "effort": "medium"}, None),
        (None, "codex"),
        ({"tool": "grok", "model": "grok-4.7", "effort": "high"}, "codex"),
    ],
    ids=["project-key", "feature-choice", "feature-choice-over-key"],
)
def test_the_coordinator_starts_on_the_harness_the_operator_chose(
    tmp_path: Path, key: dict[str, str] | None, option: str | None
) -> None:
    """AD-587: the project key and the feature's choice start the coordinator
    on the chosen harness rather than the policy's first candidate, and the
    feature's choice wins over the key."""
    from adlc import policy

    fake = StartOrca(tmp_path)
    fake.worktree_create("new-thing")
    if key is not None:
        config_file = fake.path / ".adlc/config.yml"
        config_file.parent.mkdir(exist_ok=True)
        config_file.write_text(yaml.safe_dump({"version": 1, "coordinator": key}))
    fake.calls.clear()
    started = start_fixture(
        fake, title="New thing", description="Request.", coordinator=option
    )
    assert started[0] == 0
    session = coordination.DriverState.load(
        _driver_file(fake), "new-thing", str(fake.path)
    ).coordinator["sessions"][-1]
    assert (session["tool"], session["model"], session["effort"]) == (
        "codex",
        "gpt-6.2-sol",
        "medium",
    )
    launched = shlex.split(
        next(call[1] for call in fake.calls if call[0] == "terminal_create")
    )
    assert launched[0] == "env"
    command = next(item for item in launched[1:] if "=" not in item)
    assert command == policy.load(fake.path).harnesses["codex"].command


def test_a_start_choice_for_an_existing_feature_is_written_by_the_feature_s_own_release(
    tmp_path: Path,
) -> None:
    """A release before the coordinator choice refuses `runners.coordinator`
    at every record load, so a start whose release is newer than the
    feature's pin never writes that key itself: the feature's own `./adlc`
    writes it, and its refusal stops the start before any terminal action."""
    fake = StartOrca(tmp_path)
    fake.worktree_create("new-thing")
    record = state.create(fake.path, "new-thing", state.now())
    record.state["execution"].append(
        {
            "seq": 1,
            "kind": "run",
            "started": state.now(),
            "ended": None,
            "stage": "specification",
            "tool": "claude-code",
        }
    )
    state.save(record)
    launcher = fake.path / "adlc"
    launcher.write_text("#!/bin/sh\nexit 2\n")
    launcher.chmod(0o755)
    before = record.path.read_bytes()
    fake.calls.clear()
    with pytest.raises(state.StateError):
        start_fixture(fake, coordinator="claude-code")
    assert record.path.read_bytes() == before
    assert not [
        call for call in fake.calls if call[0] in ("terminal_create", "terminal_close")
    ]

    launcher.write_text("#!/bin/sh\nexit 0\n")
    assert start_fixture(fake, coordinator="claude-code")[0] == 0
    assert any(call[0] == "terminal_create" for call in fake.calls)


def test_specification_model_refuses_a_secret_shaped_reason(tmp_path: Path) -> None:
    """The reason reaches the record's decision, which is committed and posted
    on the Linear issue, so a reason shaped like a Linear credential is
    refused before any write."""
    fake = StartOrca(tmp_path)
    start_fixture(fake, title="New thing", description="Request.")
    before = _driver_file(fake).read_bytes()
    with pytest.raises(state.StateError):
        _assess(fake, "substantial", "reads lin_api_" + "a" * 24)
    assert _driver_file(fake).read_bytes() == before


def test_coordination_questions_cannot_claim_a_risk_acceptance(repo: Path) -> None:
    """Only the operator's own risk acceptance may skip the full verification
    before merge, so a coordination question cannot record one."""
    before = state.load(repo, SLUG).path.read_bytes()
    with pytest.raises(state.StateError) as refused:
        coordination.coordinator_question(
            repo,
            SLUG,
            text=workflow_rules.risk_acceptance_question(
                "full-verification-before-merge"
            ),
            default="Skip the required check.",
            decision="Skip the required check.",
        )
    assert refused.value.operator_item == "risk-acceptance"
    assert state.load(repo, SLUG).path.read_bytes() == before
    assert not context(repo).driver.coordinator.get("answers")


@pytest.mark.parametrize(
    "classification", [None, "engineering-structural", "engineering-local"]
)
def test_a_coordination_decision_does_not_authorize_a_risk_skip(
    classification: str | None,
) -> None:
    """A coordination decision of any class does not let the merge skip the
    full verification."""
    decision = {
        "question": workflow_rules.risk_acceptance_question(
            "full-verification-before-merge"
        ),
        "decision": "Skip the required check.",
        "decided_by": "user",
        "class": classification,
    }
    assert (
        workflow_rules.accepted_skips({"risk": "high", "decisions": [decision]})
        == set()
    )
    assert workflow_rules.risk_acceptance_problems(decision, "decision")


def test_lost_detached_start_is_adopted_by_its_real_open_log(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import subprocess
    import sys
    import time

    from _coordination_double import _plan_worker

    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = context(repo)
    _plan_worker(repo)(ctx.orca)
    # The process fixture does not run begin, which closes this manual handover.
    gate = tmp_path / "finish-critic"
    script = (
        "import pathlib, time\n"
        f"gate = pathlib.Path({str(gate)!r})\n"
        "until = time.monotonic() + 60\n"
        'print("ready", flush=True)\n'
        "while not gate.exists() and time.monotonic() < until: time.sleep(0.01)\n"
    )
    ws = state.load(repo, SLUG)
    ws.state.setdefault("runners", {})["review"] = ["grok"]
    state.save(ws)
    ctx.policy.harnesses["grok"] = replace(
        ctx.policy.harnesses["grok"],
        command=sys.executable,
        headless=("-u", "-c", script),
    )
    processes = []
    popen = subprocess.Popen

    def lose(argv, *args, **kwargs):
        process = popen(argv, *args, **kwargs)
        if argv[0] == sys.executable and kwargs.get("start_new_session"):
            processes.append(process)
            raise OSError("the driver stopped after the process started")
        return process

    monkeypatch.setattr(subprocess, "Popen", lose)
    try:
        with pytest.raises(OSError, match="driver stopped"):
            coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
        saved = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
        assert saved.assignment is not None and saved.assignment.step == "planned"
        process_path = (repo / saved.assignment.log).with_suffix(".process.json")
        deadline = time.monotonic() + 10
        while not process_path.exists():
            if time.monotonic() >= deadline:
                pytest.fail("lost runner did not save its child identity")
            time.sleep(0.01)
        monkeypatch.setattr(
            coordination,
            "_open_log_process",
            lambda path: pytest.fail("a log holder cannot prove the critic identity"),
        )
        answer = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
        assert answer["action"] == "await"
        assert answer["process_running"] is True
        assert ctx.driver.assignment is not None
        assert ctx.driver.assignment.runner_pid == processes[0].pid
        assert ctx.driver.assignment.pid != processes[0].pid
        assert len(processes) == 1
        assert not coordination.drop_assignment(repo, SLUG, orca=ctx.orca)["dropped"]
    finally:
        gate.touch()
        for process in processes:
            process.wait(timeout=60)
    dropped = coordination.drop_assignment(repo, SLUG, orca=ctx.orca)
    assert dropped["dropped"], dropped


@pytest.mark.parametrize("start", ["launch", "recovery"])
def test_a_retained_terminal_gets_no_prompt_after_operator_input(
    repo: Path, monkeypatch: pytest.MonkeyPatch, start: str
) -> None:
    """The operator typed into a terminal that ADLC retained. ADLC's retain
    receipt and Orca's row for that terminal are the same as before the input,
    so no evidence separates the operator's session from the agent's: a
    launch of another stage and a recovery send it nothing and start their
    worker in a new terminal. Only the author's own work continues there."""
    old = "term_kept"
    if start == "recovery":
        ctx, interrupted = _interrupted_decision(repo, monkeypatch, live=True)
        old = interrupted.terminal
    else:
        if start == "launch":
            assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
        ctx = context(repo)
        ctx.driver.authors["specification"] = {
            "terminal": old,
            "tool": "claude-code",
            "model": "claude-sonnet-5-5",
            "effort": "high",
            "session": "author-session",
            "dispatch_id": "ctx_author",
        }
        ctx.driver.settlements["ctx_author"] = {
            "state": "retained",
            "action": "retain",
            "terminal": old,
        }
        ctx.driver.save(ctx.state_path)
    # Orca lists the terminal with its agent; the operator's input changed only
    # its output, and the saved receipt stays as ADLC wrote it.
    ctx.orca.terminals[old] = orca_cli.Terminal(
        old,
        title="specification | Demo feature | claude-code",
        agent_identity="claude",
    )
    ctx.orca.screens[old] = ["the operator's own work"]
    before = len(_calls(ctx, "worker_start"))
    if start == "recovery":
        # While the agent lives, the operator answers there and nothing starts.
        answer = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
        assert answer["action"] == "await"
        assert len(_calls(ctx, "worker_start")) == before
        ctx.orca.shown[interrupted.dispatch_id] = replace(
            ctx.orca.shown[interrupted.dispatch_id], liveness="exited"
        )
    assert coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)["action"] == (
        "await"
    )
    assigned = ctx.driver.assignment
    assert assigned is not None and assigned.terminal != old
    assert assigned.kind == "stage"
    starts = _calls(ctx, "worker_start")[before:]
    assert len(starts) == 1 and starts[0][3] != old
    assert starts[0][5] or _calls(ctx, "terminal_create")
    assert not [c for c in ctx.orca.calls if c[0] == "terminal_send" and c[1] == old]
    assert not _calls(ctx, "terminal_close")


def test_a_failed_report_in_a_no_stops_record_is_held_and_never_done(
    repo: Path,
) -> None:
    """A run that cannot continue and has nobody to ask stops visibly: the
    failed report holds the feature even where no stop would hold it."""
    from _coordination_double import _done

    record = state.load(repo, SLUG)
    record.state["workflow"] = {"reviews": "reviewed", "stops": "no-stops"}
    record.state["execution"] = [
        r
        for r in record.state["execution"]
        if not (r.get("kind") == "human-wait" and r.get("ended") is None)
    ]
    state.save(record)
    ctx = context(repo)
    ctx.driver.assignment = coordination.Assignment(
        stage="plan", dispatch_id="ctx_blocked"
    )
    result = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(
            ctx, _done("ctx_blocked", "lint still fails", outcome="failed").messages[0]
        ),
    )
    assert not result.accepted
    answer = coordination.next_assignment(repo, SLUG, context=ctx)
    assert answer["action"] == "held"
    assert answer["action"] != "done"


# A coordinator acts only from the feature's own Orca worktree (LT-133).


@pytest.mark.parametrize("caller", ["feature", "primary", "none"])
def test_a_dispatch_runs_only_with_the_feature_worktree_identity(
    repo: Path, monkeypatch: pytest.MonkeyPatch, caller: str
) -> None:
    """LT-133: a coordinator moved into a Claude Code background job carries
    the Orca identity of the terminal that started the background service,
    such as one in the primary checkout, and Orca resolves `--worktree
    current` from it. A dispatch starts the worker in the worktree that the
    driver state records, or refuses before the Run binding."""
    identities = {
        "feature": f"repo1::{repo}",
        "primary": f"repo1::{repo.parent / 'primary-checkout'}",
    }
    if caller in identities:
        monkeypatch.setenv("ORCA_WORKTREE_ID", identities[caller])
    else:
        monkeypatch.delenv("ORCA_WORKTREE_ID")
    ctx = launched_context(repo)
    answer = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    acted = [
        call
        for call in ctx.orca.calls
        if call[0] in ("run_create", "run_use", "terminal_create", "worker_start")
    ]
    if caller == "feature":
        recorded = json.loads(ctx.state_path.read_text(encoding="utf-8"))["worktree"]
        assert answer["action"] == "await"
        assert acted[-1][0] == "worker_start"
        assert acted[-1][-1] == f"path:{recorded}"
        assert recorded == str(repo.resolve())
        return
    assert answer["action"] == "held"
    assert acted == []
    assert ctx.driver.assignment is None


def coordinator_fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeOrca:
    from dataclasses import replace

    from _repo import REPO_ROOT
    from adlc import install, policy

    configured = policy.load(REPO_ROOT)
    monkeypatch.setattr(coordination.policy, "load", lambda root: configured)
    _git_cmd(tmp_path, "init", "-q")
    # Coordinator instructions load via `adlc.resources` (LT-1083); only the
    # checkout's Codex hooks file needs to exist in `tmp_path`.
    target = tmp_path / coordination.CODEX_COORDINATOR_HOOKS
    target.parent.mkdir(exist_ok=True)
    target.write_text(
        json.dumps(install._default_codex_coordinator_hooks(), indent=2) + "\n",
        encoding="utf-8",
    )
    fake = FakeOrca()
    original = fake.terminal_create

    def create(text: str, title: str, *, worktree: str = "active"):
        terminal = original(text, title, worktree=worktree)
        terminal = replace(terminal, worktree_path=str(tmp_path.resolve()))
        fake.terminals[terminal.handle] = terminal
        return terminal

    fake.terminal_create = create
    return fake


def test_coordinator_recovery_refuses_a_caller_from_another_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LT-133: a coordinator recovered from another worktree's Orca identity
    would bind its workers' reports to that worktree's terminal."""
    fake = coordinator_fake(tmp_path, monkeypatch)
    primary = {"ORCA_WORKTREE_ID": f"repo1::{tmp_path.parent / 'primary-checkout'}"}
    with pytest.raises(state.StateError):
        coordination.coordinator(tmp_path, SLUG, orca=fake, environ=primary)
    assert fake.calls == []
    assert coordination.coordinator(tmp_path, SLUG, orca=fake)["action"] == "opened"


@pytest.mark.usefixtures("hooks_loaded")
def test_a_live_coordinator_on_another_harness_is_replaced_on_the_same_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AD-587: moving a live coordinator to another harness needed a manual
    close of its terminal. A live coordinator that differs from the
    operator's choice is replaced on the same Run and closes after its
    replacement opened, and no other terminal closes; without a choice, a
    coordinator that the operator moved by hand keeps running."""
    fake = coordinator_fake(tmp_path, monkeypatch)
    path = tmp_path / "docs/features" / SLUG / coordination.STATE_FILE

    def load() -> coordination.DriverState:
        return coordination.DriverState.load(path, SLUG, str(tmp_path.resolve()))

    def terminal_actions() -> list[tuple[Any, ...]]:
        return [
            call[:2] if call[0] == "terminal_close" else call[:1]
            for call in fake.calls
            if call[0] in ("terminal_create", "terminal_close")
        ]

    assert coordination.coordinator(tmp_path, SLUG, orca=fake)["action"] == "opened"
    saved = load()
    earlier = saved.coordinator["terminal"]
    assert saved.coordinator["sessions"][-1]["tool"] == "claude-code"
    saved.coordinator["sessions"][-1]["effort"] = "high"
    saved.run_id = "run_7"
    saved.save(path)
    worker = orca_cli.Terminal(
        "term_worker",
        worktree_path=str(tmp_path.resolve()),
        title="worker",
        agent_identity="claude-code",
    )
    fake.terminals[worker.handle] = worker

    fake.calls.clear()
    assert coordination.coordinator(tmp_path, SLUG, orca=fake)["action"] == "found"
    assert terminal_actions() == []

    choice = {"tool": "codex", "model": "gpt-6.1-sol", "effort": "medium"}
    saved = load()
    saved.start = {"coordinator": choice}
    saved.save(path)
    fake.calls.clear()
    coordination.coordinator(tmp_path, SLUG, orca=fake)
    assert terminal_actions() == [("terminal_create",), ("terminal_close", earlier)]
    saved = load()
    latest = saved.coordinator["sessions"][-1]
    assert {key: latest[key] for key in choice} == choice
    assert saved.run_id == "run_7"

    fake.calls.clear()
    assert coordination.coordinator(tmp_path, SLUG, orca=fake)["action"] == "found"
    assert terminal_actions() == []


#: The two shipped coordinator candidates, in the policy's order.
CLAUDE_COORDINATOR = {
    "tool": "claude-code",
    "model": "claude-sonnet-5-5",
    "effort": "medium",
}
CODEX_COORDINATOR = {"tool": "codex", "model": "gpt-6.2-sol", "effort": "medium"}


def _weekly_at_cutoff(*providers: str) -> quota.Reading:
    """Each named provider's weekly window at 99% used, the others at 10%."""
    return quota.parse(
        {
            name: {
                "status": "ok",
                "weekly": {"usedPercent": 99 if name in providers else 10},
            }
            for name in ("claude", "codex")
        }
    )


def _coordinator_session(tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "docs/features" / SLUG / coordination.STATE_FILE
    session = coordination.DriverState.load(
        path, SLUG, str(tmp_path.resolve())
    ).coordinator["sessions"][-1]
    return {key: session[key] for key in ("tool", "model", "effort")}


@pytest.mark.parametrize(
    ("reading", "choice", "opened"),
    [
        (_weekly_at_cutoff("claude"), None, CODEX_COORDINATOR),
        (_weekly_at_cutoff("claude", "codex"), None, CLAUDE_COORDINATOR),
        (quota.Reading(), None, CLAUDE_COORDINATOR),
        (_weekly_at_cutoff("claude"), CLAUDE_COORDINATOR, CLAUDE_COORDINATOR),
    ],
    ids=["first-at-cutoff", "every-at-cutoff", "no-reading", "chosen-at-cutoff"],
)
def test_new_coordinator_opens_on_the_first_candidate_below_the_cutoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reading: quota.Reading,
    choice: dict[str, str] | None,
    opened: dict[str, str],
) -> None:
    """AD-606 and AD-587: a new coordinator session opens on the first
    candidate below the cutoff, else on the first; the operator's choice opens
    also at the cutoff."""
    fake = coordinator_fake(tmp_path, monkeypatch)
    monkeypatch.setattr(quota, "read", lambda: reading)
    if choice is not None:
        path = tmp_path / "docs/features" / SLUG / coordination.STATE_FILE
        path.parent.mkdir(parents=True)
        saved = coordination.DriverState.load(path, SLUG, str(tmp_path.resolve()))
        saved.start = {"coordinator": choice}
        saved.save(path)
    assert coordination.coordinator(tmp_path, SLUG, orca=fake)["action"] == "opened"
    assert _coordinator_session(tmp_path) == opened


@pytest.mark.usefixtures("hooks_loaded")
@pytest.mark.parametrize(
    ("at_open", "later", "live", "other"),
    [
        (
            quota.Reading(),
            _weekly_at_cutoff("claude"),
            CLAUDE_COORDINATOR,
            CODEX_COORDINATOR,
        ),
        (
            _weekly_at_cutoff("claude"),
            _weekly_at_cutoff(),
            CODEX_COORDINATOR,
            CLAUDE_COORDINATOR,
        ),
    ],
    ids=["live-at-cutoff", "earlier-below-again"],
)
def test_live_coordinator_is_not_replaced_on_quota(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    at_open: quota.Reading,
    later: quota.Reading,
    live: dict[str, str],
    other: dict[str, str],
) -> None:
    """AD-606 keeps a live coordinator: a reading decides only the harness of
    a new session, so a coordinator that drives the feature is never stopped
    for quota; the operator's choice still replaces it."""
    fake = coordinator_fake(tmp_path, monkeypatch)
    path = tmp_path / "docs/features" / SLUG / coordination.STATE_FILE
    current = [at_open]
    monkeypatch.setattr(quota, "read", lambda: current[0])
    assert coordination.coordinator(tmp_path, SLUG, orca=fake)["action"] == "opened"
    assert _coordinator_session(tmp_path) == live

    current[0] = later
    fake.calls.clear()
    assert coordination.coordinator(tmp_path, SLUG, orca=fake)["action"] == "found"
    assert not [c for c in fake.calls if c[0] in ("terminal_create", "terminal_close")]

    saved = coordination.DriverState.load(path, SLUG, str(tmp_path.resolve()))
    saved.start = {"coordinator": other}
    saved.save(path)
    coordination.coordinator(tmp_path, SLUG, orca=fake)
    assert _coordinator_session(tmp_path) == other


# --- the pending observations of the saved state ------------------------------------


def _pending(repo: Path) -> list[dict[str, Any]]:
    return coordination.DriverState.load(
        repo / "docs" / "features" / SLUG / coordination.STATE_FILE, SLUG, str(repo)
    ).observations


def test_an_observation_holds_closed_kinds_counts_and_instants_only(
    repo: Path,
) -> None:
    """No reason text and no report body: the record, the retrospective, and
    a Linear comment read these entries."""
    from _coordination_double import _done

    ctx = context(repo)
    ctx.driver.assignment = coordination.Assignment(stage="plan", dispatch_id="ctx_t")
    ctx.driver.save(ctx.state_path)
    coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(
            ctx,
            _done("ctx_t", "secret lin_api_ABCDEFGH words", outcome="failed").messages[
                0
            ],
        ),
    )
    coordination.next_assignment(repo, SLUG, context=ctx)
    for entry in _pending(repo):
        assert tuple(entry) == (*observations.KEYS, "copied")
        assert entry["kind"] in observations.COMMAND_KINDS
        assert "secret" not in json.dumps(entry)
    with pytest.raises(ValueError):
        coordination.record_observation(ctx.driver, "anything", "2026-10-03T00:00:00Z")


def test_a_headless_critic_completion_commits_its_usage_and_copies_the_notes(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The usage commit copies the notes under the lock the completion check
    holds; a second lock of the same file in one process waited forever
    (LT-114)."""
    from _coordination_double import _git, _plan_worker, _review_worker

    monkeypatch.setattr(coordination, "LOCK_WAIT_SECONDS", 2.0)
    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = context(repo)
    _plan_worker(repo)(ctx.orca)
    log = ctx.workspace_dir / ".critic-plan-review-req_1.log"
    ctx.driver.assignment = coordination.Assignment(
        stage="plan-review",
        kind="critic",
        tool="grok",
        log=ctx.relative(log),
        pid=4242,
        pid_started="the critic",
        started=state.now(),
        head=state.head(repo),
        record_position=coordination._record_position(state.load(repo, SLUG).state),
        dirt=ctx.dirt(),
    )
    ctx.driver.save(ctx.state_path)
    _review_worker(repo, tool="grok")(ctx.orca)
    completion_commit = state.head(repo)
    result = {"type": "result", "usage": {"input_tokens": 10, "output_tokens": 5}}
    log.write_text(json.dumps(result) + "\n", encoding="utf-8")
    coordination.record_observation(ctx.driver, "lost-wait", state.now())
    ctx.driver.save(ctx.state_path)
    monkeypatch.setattr(coordination, "_started_at", lambda pid: "")
    monkeypatch.setattr(worker_observation, "_processes", lambda: {})

    verdict = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)

    assert verdict.accepted, verdict.reasons
    assert verdict.commit == completion_commit
    assert not verdict.execution_failure, verdict.reasons
    assert control.approval_owed(state.load(repo, SLUG).state)
    assert state.head(repo) != completion_commit
    committed = yaml.safe_load(
        _git(repo, "show", f"HEAD:docs/features/{SLUG}/adlc.yml")
    )
    assert [
        row["ref"] for row in committed["execution"] if row.get("source") == "grok"
    ] == [f"entry-{verdict.entry_seq}"]
    assert "lost-wait" in [e["kind"] for e in committed["observations"]]
    # A later save of the same context must not mark the copied notes pending.
    ctx.driver.save(ctx.state_path)
    assert all(e["copied"] for e in _pending(repo))
    assert not _git(repo, "status", "--porcelain", "--", f"docs/features/{SLUG}")


# --- the coordinator's notes and its assessment ------------------------------------


@pytest.mark.parametrize("text", ["lin_api_" + "A" * 24, "first\nlin_api_" + "A" * 24])
def test_a_refused_coordinator_note_changes_nothing(repo: Path, text: str) -> None:
    """A note shaped like a Linear credential is refused before the driver
    state saves it for the committed record."""
    path = repo / "docs" / "features" / SLUG / coordination.STATE_FILE
    coordination.coordinator_observe(repo, SLUG, kind="blocked", note="an earlier note")
    before = path.read_bytes()
    argv = ["orca", "observe", SLUG, "--kind", "blocked", "--note", text]
    assert control.main(argv, root=repo) == 1
    assert path.read_bytes() == before


_TWO_PHASES = (
    "# Plan — demo\n\n"
    "## ph1-first — First\n\nEstimate: 10 min\n\n### Scope\n\nx.\n\n### Files\n\nx.\n\n"
    "### Tests\n\nx.\n\n"
    "## ph2-second — Second\n\nEstimate: 10 min\n\n### Scope\n\nx.\n\n### Files\n\nx.\n\n"
    "### Tests\n\nx.\n"
)


CODE_REVIEW = "docs/features/demo/code-review.md"
#: The session of the Claude Code fixture log `fixtures/claude-context-compaction.jsonl`.
FIXTURE_SESSION = "0f0e0d0c-1111-2222-3333-444455556666"


def _code_resolve(
    repo: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    session: str = FIXTURE_SESSION,
    log: bool = True,
) -> coordination.WorkerCoordinator:
    """A code review with one fix, whose resolve is next, and the code author's
    saved Claude Code session; `log` places the fixture transcript, whose
    latest call holds 150,000 tokens of a 200,000 limit, under `home`."""
    FIXTURES = Path(__file__).parent / "fixtures"

    ctx = launched_context(repo)
    (repo / CODE_REVIEW).write_text(
        "# code-review review — demo\n\n## Findings\n\n"
        "### F1 — High — A wrong branch\n\nx.\n\n- Proposed decision: fix now.\n\n"
        "## Verdict\n\nfix.\n\n## Simplicity result\n\nResult: pass\n",
        encoding="utf-8",
    )
    ws = state.load(repo, SLUG)
    ws.state["history"].append(
        {
            "seq": state.next_seq(ws.state),
            "stage": "code-review",
            "started": "2026-09-27T11:00:00Z",
            "finished": "2026-09-27T11:30:00Z",
            "tool": "codex",
            "model": "gpt-6.1-sol",
            "provider": "openai",
            "effort": "high",
            "base_commit": "abc1234",
            "verdict": "fix",
            "notes": "n",
            "phases": ["ph1-first"],
            "review": CODE_REVIEW,
            "findings": ["F1"],
        }
    )
    ws.state["stage"] = "code-review"
    state.save(ws)
    monkeypatch.setattr(
        workflow_rules,
        "derive_next_stage",
        lambda record: workflow_rules.NextStage(
            stage="resolve", text=f"resolve ({CODE_REVIEW})", reviews=(CODE_REVIEW,)
        ),
    )
    ctx.driver.authors["code"] = {
        "terminal": "term_implement",
        "tool": "claude-code",
        "model": "claude-fable-5-1",
        "effort": "low",
        "session": session,
    }
    ctx.driver.save(ctx.state_path)
    monkeypatch.setenv("HOME", str(home))
    if log:
        from adlc import runtime_identity

        transcript = (
            home
            / ".claude/projects"
            / runtime_identity.claude_project_key(repo)
            / f"{session}.jsonl"
        )
        transcript.parent.mkdir(parents=True)
        shutil.copyfile(FIXTURES / "claude-context-compaction.jsonl", transcript)
    return ctx


@pytest.mark.parametrize("meets", [True, False])
def test_a_code_resolve_continues_in_the_open_implementation_terminal(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, meets: bool
) -> None:
    """The incident of 2026-11-04 (decision 181, commit 8fda81f11): the
    implementation agent still ran in its terminal, ADLC resumed the same
    Codex session in a second terminal, and Codex refused to open one
    conversation twice, so the resolves of LT-552, LT-550, LT-558, and LT-563
    never started. While that agent runs, the code resolve goes to its terminal at
    the author's own model and effort, once per resolve. A session below the
    resolve's cell takes no work, and the new worker does not resume it."""
    ctx = _code_resolve(repo, tmp_path / "home", monkeypatch)
    planned = coordination.next_assignment(repo, SLUG, context=ctx)
    if meets:
        ctx.driver.authors["code"].update(
            model=planned["model"], effort=planned["effort"]
        )
        ctx.driver.save(ctx.state_path)
    ctx.orca.terminals["term_implement"] = orca_cli.Terminal(
        "term_implement",
        title="implement | Demo feature | claude-code",
        agent_identity="claude",
    )
    before = len(_calls(ctx, "worker_start"))
    assert coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)["action"] == (
        "await"
    )
    assigned = ctx.driver.assignment
    assert assigned is not None and assigned.stage == "resolve"
    starts = _calls(ctx, "worker_start")[before:]
    assert len(starts) == 1 and "--resume" not in assigned.launch
    if meets:
        assert assigned.terminal == "term_implement"
        assert starts[0][3] == "term_implement" and not starts[0][5]
        assert (assigned.model, assigned.effort) == (
            planned["model"],
            planned["effort"],
        )
        assert ctx.driver.authors["code"]["resumed_for"] == (
            coordination._resolve_key((CODE_REVIEW,), planned["record_position"])
        )
    else:
        assert assigned.terminal != "term_implement"
        assert starts[0][3] != "term_implement"
        assert "resumed_for" not in ctx.driver.authors["code"]


def test_a_disposition_resolve_starts_at_the_light_cell_for_the_stopped_finding(
    repo: Path,
) -> None:
    """The incident of LT-511, repaired by LT-531: the operator stopped the
    spending that F11 needs, and pass 95 recorded the stop. The coordinator
    starts one light disposition that names F11 only, not the author-class
    resolve that the unchanged tree repeated three times. A reset of a failed attempt reselects through the
    same `decision_only_resolve`, so it starts the same disposition."""
    ctx = launched_context(repo)
    ws = state.load(repo, SLUG)
    code = "docs/features/demo/code-review.md"
    security = "docs/features/demo/code-security-review.md"
    audit = {
        "started": "2026-08-18T09:00:00Z",
        "finished": "2026-08-18T10:00:00Z",
        "tool": "claude-code",
        "model": "claude-opus-5-5",
        "provider": "anthropic",
        "effort": "xhigh",
        "base_commit": "abc1234",
    }
    first = state.next_seq(ws.state)
    passes = [
        {
            **audit,
            "seq": first + 2,
            "outcome": "partial",
            "summary": "s",
            "remaining": ["F11"],
        },
        {
            **audit,
            "seq": first + 3,
            "finished": "2026-08-18T11:00:00Z",
            "outcome": "partial",
            "summary": "s",
            "remaining": ["F11"],
            "blocked": {"F11": "D16"},
        },
    ]
    ws.state["history"] += [
        {
            **audit,
            "seq": first,
            "stage": "code-review",
            "verdict": "do-not-ship",
            "notes": "n",
            "phases": ["ph1-first"],
            "review": code,
            "findings": ["F11", "F12"],
            "resolution": [dict(p) for p in passes],
        },
        {
            **audit,
            "seq": first + 1,
            "stage": "code-security-review",
            "verdict": "must-fix",
            "notes": "n",
            "phases": ["ph1-first"],
            "review": security,
            "findings": ["S4"],
            "resolution": [dict(p) for p in passes],
        },
    ]
    ws.state["decisions"].append(
        {
            "id": "D16",
            "at": "2026-08-18T10:30:00Z",
            "stage": "resolve",
            "review": code,
            "question": "[Q4] May I run the paid trials?",
            "decision": "Stop trials.",
            "decided_by": "user",
        }
    )
    following = workflow_rules.derive_next_stage(ws.state)
    assert following.stage == "resolve"
    assert following.stopped == (("F11", code),)
    assert following.reviews == (code, security)
    chosen = ctx.decision_only_resolve(ws, following)
    assert chosen is not None and chosen.stage_class == "light"
    # A finding that remains unstopped keeps the author's class.
    ws.state["history"][-2]["resolution"][-1].pop("blocked")
    ws.state["history"][-1]["resolution"][-1].pop("blocked")
    assert workflow_rules.derive_next_stage(ws.state).stopped == ()
    ordinary = ctx.decision_only_resolve(ws, workflow_rules.derive_next_stage(ws.state))
    assert ordinary is None


# --- the repairs of a blocked feature ---------------------------------------------


def _awaited_plan(repo: Path) -> coordination.WorkerCoordinator:
    """A dispatched plan worker that is alive and has not reported, beside a
    settled Dispatch of an earlier stage."""
    ctx = launched_context(repo)
    ctx.driver.assignment = coordination.Assignment(
        stage="plan",
        tool="claude-code",
        terminal="term_plan",
        dispatch_id="ctx_plan",
        head=state.head(repo),
        record_position=coordination._record_position(state.load(repo, SLUG).state),
    )
    ctx.driver.settlements["ctx_old"] = {"state": "released", "action": "release"}
    ctx.driver.save(ctx.state_path)
    ctx.orca.shown["ctx_plan"] = orca_cli.Dispatch("ctx_plan", liveness="live")
    return ctx


@pytest.mark.parametrize("assigned", [False, True])
def test_a_replayed_report_of_a_settled_dispatch_is_stale_and_never_the_report(
    repo: Path, assigned: bool
) -> None:
    """LT-116: Orca replays a settled Dispatch's `worker_done` until the
    Delivery is acknowledged, and the check read it as a new report."""
    from _coordination_double import _done

    ctx = _awaited_plan(repo)
    if not assigned:
        ctx.driver.assignment = None
        ctx.driver.save(ctx.state_path)
    ctx.orca.inbox.append(_done("ctx_old", "commit: HEAD\npaths: none"))
    verdict = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert not verdict.accepted
    assert (verdict.stale_reports, verdict.unknown_reports) == (["ctx_old"], [])
    saved = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    if assigned:
        assert saved.assignment is not None and saved.assignment.report is None
        assert verdict.next == "wait for its report"
    else:
        assert saved.assignment is None
        assert verdict.reasons == ["no assignment is saved"]
        assert verdict.next == coordination.STALE_NEXT
    assert not any(c[0] == "check_ack" for c in ctx.orca.calls)


def test_a_report_of_an_unknown_dispatch_is_refused_and_never_stale(
    repo: Path,
) -> None:
    """A Dispatch no saved file names is not a proved old one, so it is
    reported, never acknowledged as historical."""
    from _coordination_double import _done

    ctx = _awaited_plan(repo)
    stranger = _done("ctx_stranger", "commit: HEAD").messages[0]
    replayed = _done("ctx_old", "commit: HEAD").messages[0]
    ctx.orca.inbox.append(orca_cli.Delivery("d_1", (replayed, stranger)))
    verdict = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert not verdict.accepted
    assert verdict.reasons == ["the report does not belong to this Dispatch"]
    assert verdict.next == coordination.UNKNOWN_NEXT
    assert (verdict.stale_reports, verdict.unknown_reports) == (
        ["ctx_old"],
        ["ctx_stranger"],
    )
    saved = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    assert saved.assignment is not None and saved.assignment.report is None


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["yaml", "json"])
@pytest.mark.parametrize("case", ["heartbeat-only", "mixed", "refused"])
def test_the_command_prints_the_verdict_whole_with_no_empty_field(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
    flags: list[str],
) -> None:
    """LT-194: the print held every field, also the empty ones, and a
    `head -3` on it cut `next`, `unknown_reports`, and
    `acknowledged_delivery`. Both forms hold the same fields, each with a
    value, within the stated bound."""
    from _coordination_double import _done, _heartbeats

    ctx = _awaited_plan(repo)
    if case == "mixed":
        [beat] = _heartbeats("d_hb", 1).messages
        [report] = _done("ctx_plan", "commit: HEAD\npaths: none").messages
        ctx.orca.inbox.append(orca_cli.Delivery("d_mixed", (beat, report)))
    elif case == "refused":
        ctx.orca.inbox.append(_done("ctx_stranger", "commit: HEAD"))
    else:
        ctx.orca.inbox.append(_heartbeats("d_hb", 2))
    monkeypatch.setattr(orca_cli, "Orca", lambda: ctx.orca)
    capsys.readouterr()
    assert control.main(["orca", "verify-completion", SLUG, *flags], root=repo) == 1
    printed = capsys.readouterr().out
    result = json.loads(printed) if flags else yaml.safe_load(printed)
    assert len(printed.splitlines()) <= coordination.VERDICT_LINES
    assert result["accepted"] is False
    assert all(value for key, value in result.items() if key != "accepted")
    assert result["next"]
    if case == "heartbeat-only":
        assert "acknowledged_delivery" not in result
    if case == "refused":
        assert result["unknown_reports"] == "ctx_stranger"
        assert result["next"] == coordination.UNKNOWN_NEXT
    assert result["actor"] == "coordinator"


def _summary_in_head(printed: str, *, json_form: bool) -> str:
    """The `summary` that `head -2` of a printed answer shows: line 1 of the
    YAML form, or line 2 of the JSON form after its `{`."""
    head = printed.splitlines()[:2]
    if json_form:
        assert head[0] == "{"
        return json.loads("{" + head[1].rstrip(",") + "}")["summary"]
    return yaml.safe_load(head[0])["summary"]


def _worker_runs(
    ctx: coordination.WorkerCoordinator, dispatch: str, terminal: str
) -> None:
    """Orca shows the Dispatch's worker live: it can still continue."""
    ctx.orca.shown[dispatch] = orca_cli.Dispatch(
        dispatch, state="running", liveness="live", terminal=terminal
    )


def _worker_gone(
    ctx: coordination.WorkerCoordinator, dispatch: str, terminal: str
) -> None:
    """Orca proves the Dispatch's agent exited."""
    ctx.orca.shown[dispatch] = orca_cli.Dispatch(
        dispatch, state="settled", liveness="exited", terminal=terminal
    )


def _close_assignment(repo: Path) -> coordination.WorkerCoordinator:
    ctx = context(repo)
    ctx.orca.last_dispatch = "ctx_close"
    ctx.driver.assignment = coordination.Assignment(
        stage="close",
        tool="codex",
        terminal="term_close",
        dispatch_id="ctx_close",
        head=state.head(repo),
        record_position=coordination._record_position(state.load(repo, SLUG).state),
        dirt=ctx.dirt(),
    )
    ctx.orca.dispatches["ctx_close"] = orca_cli.Dispatch(
        "ctx_close", terminal="term_close", liveness="exited"
    )
    ctx.driver.save(ctx.state_path)
    return ctx


@pytest.fixture
def committed_close(repo: Path, monkeypatch: pytest.MonkeyPatch):
    from _coordination_double import _close_worker

    from adlc import merge

    ctx = _close_assignment(repo)
    ctx.orca.inbox.append(_close_worker(repo)(ctx.orca))
    ctx.orca.delivered = True
    _worker_runs(ctx, "ctx_close", "term_close")
    monkeypatch.setattr(merge, "observe", ctx.orca.observe)
    monkeypatch.setattr(merge, "verified_merge", ctx.orca.verified_merge)
    return ctx


@pytest.mark.parametrize(
    "remaining,completion,problems",
    [
        (("publish-branch",), "", ()),
        (("merge", "push-main"), "", ()),
        (("push-main",), "", ()),
        (("post-completion",), "ENG-12 has no completion comment (In Progress)", ()),
        (
            ("post-completion",),
            "ENG-12 has the completion comment and is In Progress; the state move remains",
            (),
        ),
        ((), "", ("the feature checkout has uncommitted changes",)),
    ],
)
def test_ordinary_close_requires_observed_delivery(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    committed_close: coordination.WorkerCoordinator,
    remaining: tuple[str, ...],
    completion: str,
    problems: tuple[str, ...],
) -> None:
    """A close whose merge, push, or Linear completion is not observed, or
    whose delivery reports a problem, is not accepted, so the feature never
    reads as delivered before it is."""
    from adlc import merge

    ctx = committed_close
    observed = replace(
        ctx.orca.observe(state.load(repo, SLUG)),
        remaining=remaining,
        completion=completion,
        problems=problems,
    )
    monkeypatch.setattr(merge, "observe", lambda ws: observed)
    result = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assigned = ctx.driver.assignment
    assert assigned is not None
    assert not result.accepted and not assigned.accepted
    assert result.state == "refused"
    assert not result.settlement and not result.delivery_result
    assert not _calls(ctx, "worker_release")
    assert not _calls(ctx, "worker_start")


def test_an_accepted_close_keeps_its_acceptance_after_the_merge_evidence_commit(
    repo: Path, committed_close: coordination.WorkerCoordinator
) -> None:
    """LT-766: the merge preparation commits its evidence after the close
    with the feature trailers, as `merge.py` does, so the close stays
    accepted; a commit made outside ADLC still holds it."""
    from types import SimpleNamespace

    from _coordination_double import _git

    from adlc import commit

    ctx = committed_close
    first = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert first.accepted and not first.execution_failure, first.reasons
    evidence = f"docs/features/{SLUG}/timeline.md"

    _write(repo, evidence, "# updated timeline\n")
    paths = [evidence]
    commit.commit_paths(
        repo,
        paths,
        f"verify({SLUG}): reach verification of the merge candidate",
        trailers=commit.feature_trailers(state.load(repo, SLUG), paths),
    )
    kept = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert kept.accepted and not kept.execution_failure, kept.reasons

    # LT-766, cause 1: a `.driver.json` saved before the record of shown
    # questions holds an open wait of the close stage; no reader takes it.
    data = json.loads(ctx.state_path.read_text())
    data["waits"] = [
        {"stage": "close", "started": state.now(), "ended": None, "source": "message"}
    ]
    ctx.state_path.write_text(json.dumps(data))
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    kept = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert kept.accepted and not kept.execution_failure, kept.reasons
    planned = coordination.next_assignment(
        repo,
        SLUG,
        context=ctx,
        delivery=lambda ws: SimpleNamespace(delivered=True, remaining=[], problems=[]),
    )
    assert planned["action"] == "done" and "waiting_for_operator" not in planned

    _write(repo, evidence, "runs: []\n# edited outside ADLC\n")
    _git(repo, "commit", "-qam", "an edit outside ADLC")
    held = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert held.accepted and held.execution_failure


@pytest.mark.parametrize("missing", ["commit", "closed run", "clean path"])
def test_delivery_does_not_replace_ordinary_close_evidence(
    repo: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    from _coordination_double import _close_worker, _git

    from adlc import merge

    ctx = _close_assignment(repo)
    ctx.orca.inbox.append(_close_worker(repo, commit=missing != "commit")(ctx.orca))
    if missing == "closed run":
        ws = state.load(repo, SLUG)
        control.start(ws, "close", "codex", state.now())
        state.save(ws)
        # Committed, so no uncommitted record can refuse in place of the run.
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "the record with an open run")
    elif missing == "clean path":
        path = repo / f"docs/features/{SLUG}/retrospective.md"
        path.write_text(path.read_text() + "\nUncommitted.\n", encoding="utf-8")

    def unexpected_observation(ws):
        pytest.fail("delivery cannot replace missing close evidence")

    monkeypatch.setattr(merge, "observe", unexpected_observation)
    result = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert not result.accepted and result.state == "refused"
    assert not _calls(ctx, "worker_release")


_THREE_PHASES = _TWO_PHASES + _TWO_PHASES[_TWO_PHASES.index("## ph2-second") :].replace(
    "ph2-second", "ph3-third"
)
_PHASES = ["ph1-first", "ph2-second", "ph3-third"]


def _simple_implementation_context(
    repo: Path, monkeypatch: pytest.MonkeyPatch, plan: str = _THREE_PHASES
):
    import _coordination_double

    ctx = launched_context(repo)
    monkeypatch.setattr(orca_cli, "Orca", lambda: ctx.orca)
    ws = state.load(repo, SLUG)
    ws.state["workflow"] = {"reviews": "reviewed", "stops": "end-only"}
    ws.state["runners"] = {"build": "codex", "review": ["grok"]}
    state.save(ws)
    monkeypatch.setattr(_coordination_double, "PLAN", plan)
    _coordination_double._plan_worker(repo, tool="codex")(ctx.orca)
    _coordination_double._review_worker(repo, tool="grok")(ctx.orca)
    _fixture_native_caller(repo, monkeypatch, ctx.orca, "fixture-session")
    return ctx


def _fixture_native_caller(
    repo: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeOrca, session: str
) -> None:
    """Give scripted begin commands an exact caller and corroborated source."""
    path = repo / ".git/native-caller.jsonl"
    rows = _native_execution_rows(repo)
    rows[0]["payload"]["id"] = session
    for row in rows[1:]:
        row["timestamp"] = "2099-01-01T00:00:00Z"
    rows.insert(
        1,
        {
            "type": "response_item",
            "timestamp": "2000-01-01T00:00:00Z",
            "payload": {"type": "custom_tool_call", "call_id": "fixture-call"},
        },
    )
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    monkeypatch.setattr(worker_observation, "_native_path", lambda *a: path)
    monkeypatch.setattr(
        worker_observation,
        "_processes",
        lambda: {os.getppid(): (1, "fixture", "codex")},
    )
    monkeypatch.setattr(
        fake,
        "worker_read",
        lambda d: orca_cli.Transcript(
            d,
            "source-1",
            True,
            True,
            (),
            ({"blocks": [{"type": "tool-call", "callId": "fixture-call"}]},),
        ),
    )


def _finish_fixture_phase(
    repo: Path, phase: str, *, commit_phase: bool = True, verify_phase: bool = False
) -> None:
    assert (
        _adlc(repo, "begin", "implement", SLUG, "--tool", "codex", "--target", phase)
        == 0
    )
    assert _adlc(repo, "phase", "start", SLUG, phase) == 0
    (repo / "src/app.py").write_text(f"print('{phase}')\n")
    assert _adlc(repo, "phase", "end", SLUG, phase) == 0
    if verify_phase:
        assert _adlc(repo, "verify", SLUG) == 0
    _write(
        repo,
        f"docs/features/{SLUG}/operator-note.md",
        "# Operator note\n\n- Developer console impact: none — fixture.\n- Acceptance impact: none — fixture.\n",
    )
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "done",
            "--notes",
            f"Delivered {phase}.",
            "--tool",
            "codex",
            "--phases",
            phase,
            "--document",
            f"operator_note=docs/features/{SLUG}/operator-note.md",
        )
        == 0
    )
    if commit_phase:
        assert (
            _adlc(
                repo,
                "commit",
                SLUG,
                "--message",
                f"implement(demo): {phase}",
                "--paths",
                "src/app.py",
            )
            == 0
        )


@pytest.mark.parametrize(
    "defect", ["partial", "dispatch", "missing-commit", "duplicate", "open-run"]
)
def test_multi_phase_completion_refuses_incomplete_or_foreign_proof(
    repo: Path, monkeypatch: pytest.MonkeyPatch, defect: str
) -> None:
    """A multi-phase completion with a missing, foreign, duplicate, or open
    phase proof is refused, so no stage is accepted without each phase's own
    committed run (LT-439)."""
    from _coordination_double import _git

    ctx = _simple_implementation_context(repo, monkeypatch)
    coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assignment = ctx.driver.assignment
    assert assignment
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assignment.terminal)
    monkeypatch.setenv("CODEX_THREAD_ID", "fixture-session")
    for phase in _PHASES[:1] if defect == "partial" else _PHASES:
        _finish_fixture_phase(
            repo,
            phase,
            commit_phase=not (defect == "missing-commit" and phase == _PHASES[0]),
        )
    ws = state.load(repo, SLUG)
    if defect == "duplicate":
        # Without its commit: the trailer refuses a fourth entry for three
        # phases, and the record alone shows the duplicate to the acceptance.
        _finish_fixture_phase(repo, _PHASES[-1], commit_phase=False)
        ws = state.load(repo, SLUG)
    if defect == "open-run":
        assert (
            _adlc(
                repo,
                "begin",
                "implement",
                SLUG,
                "--tool",
                "codex",
                "--target",
                _PHASES[-1],
            )
            == 0
        )
        # Committed, so no uncommitted record can refuse in place of the run.
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "the record with an open run")
        ws = state.load(repo, SLUG)
    if defect == "dispatch":
        assignment.dispatch_id = "ctx_foreign"
    assignment.report = "commit: HEAD\nsession: fixture-session"
    with pytest.raises(coordination.Stop) as refused:
        ctx._accept_completion_evidence(ws, assignment)
    # Only an open run waits for a pending finish; every other proof defect is
    # a refusal of its own, not a commit the worker may still make.
    assert isinstance(refused.value, coordination.CommitPending) is (
        defect == "open-run"
    )


def test_the_coordinator_records_after_an_accepted_multi_phase_completion(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LT-203: the accepted assignment stays saved, so the record commit from
    the coordinator terminal met the check of the worker's terminal and was
    refused. A commit that completes no phase takes no completion trailer."""
    from _coordination_double import _done

    ctx = _simple_implementation_context(repo, monkeypatch, _TWO_PHASES)
    coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assignment = ctx.driver.assignment
    assert assignment and assignment.phases == _PHASES[:2]
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assignment.terminal)
    monkeypatch.setenv("CODEX_THREAD_ID", "fixture-session")
    for phase in assignment.phases:
        _finish_fixture_phase(repo, phase)
    report = _done(
        assignment.dispatch_id, "commit: HEAD\nsession: fixture-session"
    ).messages[0]
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    verdict = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(ctx, report),
        read_delivery=False,
    )
    assert verdict.accepted, verdict.reasons
    phase_head = state.head(repo)

    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_coordinator")
    monkeypatch.delenv("CODEX_THREAD_ID")
    ctx.orca.current = orca_cli.Run(
        ctx.driver.run_id, coordinator_handle="term_coordinator"
    )
    coordination.coordinator_observe(
        repo, SLUG, kind="blocked", note="The worker waited for a free test database."
    )
    result = coordination.record_coordinator(repo, SLUG, orca=ctx.orca, home=tmp_path)
    assert result["commit"] == state.head(repo) != phase_head
    trailers = subprocess.run(
        ["git", "show", "-s", "--format=%(trailers)", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert f"ADLC-Feature: {SLUG}" in trailers
    assert coordination.commit.COMPLETION_TRAILER not in trailers
    following = coordination.next_assignment(
        repo, SLUG, context=coordination.WorkerCoordinator(repo, SLUG, orca=ctx.orca)
    )
    assert following["stage"] == "code-review"
    assert following["phases"] == _PHASES[:2]


def _first_phase_finished(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[coordination.WorkerCoordinator, state.Workspace, dict[str, Any]]:
    """A three-phase assignment whose worker finished phase 1 and has not
    committed it: the context, the workspace, and that phase's entry."""
    ctx = _simple_implementation_context(repo, monkeypatch)
    coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assignment = ctx.driver.assignment
    assert assignment and assignment.phases == _PHASES
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assignment.terminal)
    monkeypatch.setenv("CODEX_THREAD_ID", "fixture-session")
    _finish_fixture_phase(repo, _PHASES[0], commit_phase=False)
    ws = state.load(repo, SLUG)
    entry = ws.state["history"][-1]
    assert (entry["stage"], entry["phases"]) == ("implement", [_PHASES[0]])
    return ctx, ws, entry


def test_the_trailer_names_the_phase_entry_before_a_later_entry_of_another_stage(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LT-203: the trailer read the last history entry, so an entry of
    another stage after the phase's entry refused the phase commit. An
    execution row cannot show this, because that read ignores those rows."""
    ctx, ws, entry = _first_phase_finished(repo, monkeypatch)
    assignment = ctx.driver.assignment
    assert assignment
    ws.state["history"].append(
        {**entry, "seq": state.next_seq(ws.state), "stage": "resolve"}
    )
    [trailer] = coordination.completion_trailers(ws)
    key, _, proof = trailer.partition(": ")
    assert key == coordination.commit.COMPLETION_TRAILER
    assert json.loads(proof) == {
        "entry": entry["seq"],
        "task": assignment.task_id,
        "dispatch": assignment.dispatch_id,
        "terminal": assignment.terminal,
        "session": "fixture-session",
        # The first of three assigned phases ends before another phase, so
        # its trailer carries the boundary's decision.
        "context_check": execution.CONTEXT_UNAVAILABLE,
    }


@pytest.mark.parametrize(
    "defect",
    [
        "stale",
        "phase",
        "order",
        "tool",
        "terminal",
        "session",
        "not-done",
        "no-phase-row",
        "extra-entry",
    ],
)
def test_the_trailer_refuses_a_stale_nonmatching_or_incomplete_entry(
    repo: Path, monkeypatch: pytest.MonkeyPatch, defect: str
) -> None:
    """Each defect leaves no entry that the assignment completed, so the
    commit gains no phase proof. A session id of the same harness that is not
    the reported one is refused at acceptance, which knows the report."""
    ctx, ws, entry = _first_phase_finished(repo, monkeypatch)
    assignment = ctx.driver.assignment
    assert assignment
    assert coordination.completion_trailers(ws)
    if defect == "stale":
        assignment.record_position = entry["seq"]
        ctx.driver.save(ctx.state_path)
    elif defect == "phase":
        entry["phases"] = ["ph9-other"]
    elif defect == "order":
        entry["phases"] = [_PHASES[1]]
    elif defect == "tool":
        entry["tool"] = "claude-code"
    elif defect == "terminal":
        monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_other")
    elif defect == "session":
        monkeypatch.delenv("CODEX_THREAD_ID")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "another-harness-session")
    elif defect == "not-done":
        entry["verdict"] = "partial"
    elif defect == "no-phase-row":
        ws.state["execution"] = [
            row for row in ws.state["execution"] if row.get("kind") != "phase"
        ]
    elif defect == "extra-entry":
        ws.state["history"] += [
            {**entry, "seq": entry["seq"] + number} for number in (1, 2, 3)
        ]
    with pytest.raises(state.StateError):
        coordination.completion_trailers(ws)


_ONE_PHASE = _TWO_PHASES[: _TWO_PHASES.index("## ph2-second")]


@pytest.mark.parametrize("line", ["", "\nsession: fixture-session", "\nsession: other"])
def test_a_one_commit_completion_takes_its_session_from_the_commit_trailer(
    repo: Path, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    """LT-439: the session of a one-commit completion reached no record
    without the report's `session:` line. The trailer of the reported commit
    states it, and a line that names another session changes nothing."""
    from _coordination_double import _done

    ctx = _simple_implementation_context(repo, monkeypatch, _ONE_PHASE)
    coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assignment = ctx.driver.assignment
    assert assignment and assignment.phases == _PHASES[:1]
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assignment.terminal)
    monkeypatch.setenv("CODEX_THREAD_ID", "fixture-session")
    _finish_fixture_phase(repo, _PHASES[0])
    head = state.head(repo)
    [proof] = coordination._completion_proofs(repo, [head]).values()
    assert proof["session"] == "fixture-session"
    assert proof["terminal"] == assignment.terminal
    report = _done(assignment.dispatch_id, "commit: HEAD" + line).messages[0]
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    verdict = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(ctx, report),
        read_delivery=False,
    )
    assert verdict.accepted, verdict.reasons
    saved = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    [author] = [
        author
        for author in saved.authors.values()
        if author["terminal"] == assignment.terminal
    ]
    assert author["session"] == "fixture-session"


def test_a_multi_phase_completion_takes_its_session_from_the_phase_trailers(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LT-439: a successful multi-phase report without a `session:` line was
    refused although each phase commit names the session."""
    from _coordination_double import _done

    ctx = _simple_implementation_context(repo, monkeypatch, _TWO_PHASES)
    coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assignment = ctx.driver.assignment
    assert assignment and assignment.phases == _PHASES[:2]
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assignment.terminal)
    monkeypatch.setenv("CODEX_THREAD_ID", "fixture-session")
    for phase in assignment.phases:
        _finish_fixture_phase(repo, phase)
    report = _done(assignment.dispatch_id, "commit: HEAD").messages[0]
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    verdict = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(ctx, report),
        read_delivery=False,
    )
    assert verdict.accepted, verdict.reasons
    saved = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    [author] = [
        author
        for author in saved.authors.values()
        if author["terminal"] == assignment.terminal
    ]
    assert author["session"] == "fixture-session"


@pytest.mark.parametrize(
    "evidence", ["unknown", "wrong-dispatch", "wrong-terminal", "no-client", "reused"]
)
def test_terminal_reports_preserve_unknown_or_reused_ownership(
    repo: Path, evidence: str
) -> None:
    """A terminal whose owner is unknown, another, or new is reported for
    inspection, and nothing releases, stops, or starts a worker in it."""
    ctx = context(repo)
    recovery = {"command": "worker-show", "dispatch": "ctx_old"}
    ctx.driver.settlements["ctx_old"] = {
        "state": "retained",
        "action": "retain",
        "terminal": "term_shared",
        "recovery": recovery,
    }
    ctx.driver.authors["specification"] = {
        "dispatch_id": "ctx_old",
        "terminal": "term_shared",
    }
    ctx.orca.shown["ctx_old"] = orca_cli.Dispatch(
        "ctx_other" if evidence == "wrong-dispatch" else "ctx_old",
        terminal="term_other" if evidence == "wrong-terminal" else "term_shared",
        terminal_state="reused" if evidence == "reused" else "released",
    )
    if evidence == "unknown":
        ctx.orca.fail_show["ctx_old"] = orca_cli.OrcaError(
            ("orchestration", "worker-show"), exit_code=1, code="dispatch_not_found"
        )
    if evidence == "no-client":
        ctx.orca = None
    answer = coordination.next_assignment(repo, SLUG, context=ctx)
    action = answer["terminal_actions"]["ctx_old"]
    assert action["terminal"] == "term_shared"
    assert action["next"] == recovery
    if ctx.orca is not None:
        assert not _calls(ctx, "worker_release")
        assert not _calls(ctx, "worker_stop")
        assert not _calls(ctx, "worker_start")


# --- after-wake -----------------------------------------------------------------------


def _calls(ctx: coordination.WorkerCoordinator, name: str) -> list[tuple[Any, ...]]:
    return [call for call in ctx.orca.calls if call[0] == name]


def test_replacement_completion_requires_its_exact_run_and_commit(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from _coordination_double import PLAN

    ctx, old = _interrupted_decision(repo, monkeypatch)
    assert (
        coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)["action"] == "await"
    )
    started = ctx.driver.assignment
    assert started is not None and started.terminal != old.terminal
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", started.terminal)
    for identifier in old.decision["question_ids"]:
        assert (
            _adlc(
                repo,
                "question",
                "answer",
                SLUG,
                identifier,
                "--decision",
                "Proceed",
                "--by",
                "user",
                "--default-accepted",
                "true",
            )
            == 0
        )
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", "claude-code") == 0
    _write(repo, f"docs/features/{SLUG}/plan.md", PLAN)
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "planned",
            "--notes",
            "Recovered plan",
            "--tool",
            "claude-code",
            "--document",
            f"plan=docs/features/{SLUG}/plan.md",
        )
        == 0
    )
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    replacement = ctx.driver.assignment
    assert replacement is not None
    with pytest.raises(coordination.CommitPending):
        ctx._accept_completion_evidence(state.load(repo, SLUG), replacement)
    assert not replacement.accepted
    assert _adlc(repo, "commit", SLUG, "--message", "plan(demo): recover plan") == 0
    # Committed, so only the run check can refuse the interrupted run's seq.
    with pytest.raises(coordination.Stop) as wrong_run:
        ctx._accept_completion_evidence(
            state.load(repo, SLUG), replace(replacement, run_seq=old.run_seq)
        )
    assert not isinstance(wrong_run.value, coordination.CommitPending)
    ctx._accept_completion_evidence(state.load(repo, SLUG), replacement)
    assert replacement.accepted and not ctx.driver.interrupted_assignment
    coordination.settle(ctx, replacement)
    assert ("worker_release", old.dispatch_id) not in ctx.orca.calls


@pytest.mark.parametrize(
    "defect",
    [
        "none",
        "empty-session",
        "different-session",
        "wrong-task",
        "wrong-terminal",
    ],
)
def test_reportless_multi_phase_session_proof(
    repo: Path, monkeypatch: pytest.MonkeyPatch, defect: str
) -> None:
    from adlc import orca_cli

    ctx = _simple_implementation_context(repo, monkeypatch)
    coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assignment = ctx.driver.assignment
    assert assignment
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assignment.terminal)
    monkeypatch.setenv("CODEX_THREAD_ID", "fixture-session")
    for phase in assignment.phases:
        _finish_fixture_phase(repo, phase)
    changed = coordination._changed_by_commit(repo, assignment.head, state.head(repo))
    commits = coordination._stage_commits(repo, SLUG, changed)
    original = coordination._git

    def trailers(root: Path, *args: str):
        result = original(root, *args)
        if (
            args
            and args[0] == "show"
            and any("trailers:key=ADLC-Completion" in arg for arg in args)
        ):
            proof = json.loads(result.stdout)
            if defect == "empty-session":
                proof["session"] = ""
            elif defect == "different-session" and proof["entry"] == max(
                e["seq"]
                for e in state.load(repo, SLUG).state["history"]
                if e["stage"] == "implement"
            ):
                proof["session"] = "another-session"
            elif defect == "wrong-task":
                proof["task"] = "another-task"
            elif defect == "wrong-terminal":
                proof["terminal"] = "another-terminal"
            return subprocess.CompletedProcess(args, 0, json.dumps(proof), "")
        return result

    monkeypatch.setattr(coordination, "_git", trailers)
    ws = state.load(repo, SLUG)
    if defect == "none":
        coordination._check_phase_commits(ws, assignment, commits)
        ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
        # A completed bound native turn permits an open reportless terminal.
        ctx.orca.shown[assignment.dispatch_id] = orca_cli.Dispatch(
            assignment.dispatch_id, liveness="live"
        )
        verdict = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
        assert verdict.accepted and not verdict.execution_failure, verdict
        ctx.orca.shown[assignment.dispatch_id] = orca_cli.Dispatch(
            assignment.dispatch_id, liveness="exited"
        )
        assert coordination.verify_completion(
            repo, SLUG, orca=ctx.orca, context=ctx
        ).accepted
    else:
        with pytest.raises(coordination.Stop):
            coordination._check_phase_commits(ws, assignment, commits)


@pytest.mark.parametrize(
    "command", ["verify-completion", "reset", "drop", "after-wake"]
)
def test_completed_recovery_failure_preserves_acceptance_and_repairs_in_place(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    ctx, assignment = _hook_worker(repo, monkeypatch)
    commit = state.head(repo)
    # The worker's turn stays open after its completion.
    _worker_events(repo, assignment, [("PreToolUse", "Bash")])
    monkeypatch.setattr(coordination, "TURN_END_SECONDS", 0)
    monkeypatch.setattr(orca_cli, "Orca", lambda: ctx.orca)
    monkeypatch.setattr(
        coordination,
        "record_coordinator",
        lambda *a, **k: {
            "commit": state.head(repo),
            "rows": 0,
            "questions": 0,
            "unavailable": [],
        },
    )
    argv = [
        "orca",
        *(["assignment", "drop"] if command == "drop" else [command]),
        SLUG,
        "--json",
    ]
    if command == "reset":
        argv += ["--reason", "completed worker recovery"]
    capsys.readouterr()
    assert control.main(argv, root=repo) == 1
    result = json.loads(capsys.readouterr().out)
    verdict = result.get("verdict", result)
    assert verdict["accepted"] and verdict["execution_failure"], result
    saved = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    assert saved.assignment and saved.assignment.accepted
    assert saved.assignment.settlement["accepted_commit"] == commit
    assert not saved.stage_reset
    assert control.main(["orca", "launch", SLUG, "--json"], root=repo) == 1
    capsys.readouterr()
    assert not any(
        c[0] in ("worker_start", "worker_stop", "terminal_close", "terminal_send")
        for c in ctx.orca.calls
    )
    _worker_events(repo, assignment, [("PreToolUse", "Bash"), ("Stop", None)])
    assert control.main(argv, root=repo) == 0
    capsys.readouterr()
    saved = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    assert saved.assignment and saved.assignment.settlement["accepted_commit"] == commit
    assert control.main(["orca", "plan", SLUG, "--json"], root=repo) == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned["action"] == "start"


def _native_execution_rows(root: Path) -> list[dict[str, Any]]:
    """A finished Codex turn as its native transcript holds it, for the
    execution binding at `begin`."""
    at = "2026-10-29T04:00:01Z"
    return [
        {"type": "session_meta", "payload": {"id": "session-1", "cwd": str(root)}},
        {
            "type": "event_msg",
            "timestamp": at,
            "payload": {"type": "task_started", "turn_id": "turn-1"},
        },
        {
            "type": "event_msg",
            "timestamp": at,
            "payload": {"type": "task_complete", "turn_id": "turn-1"},
        },
    ]


def test_later_branch_write_cannot_replace_the_accepted_commit(repo: Path) -> None:
    from _coordination_double import _git

    ctx, _ = completed_plan(repo)
    first = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert first.accepted and not first.execution_failure
    _write(repo, "src/later.py", "changed\n")
    _git(repo, "add", "src/later.py")
    _git(repo, "commit", "-qm", "unaccounted later write")
    second = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert second.accepted and second.execution_failure
    assert second.commit == first.commit != state.head(repo)
    assert coordination.next_assignment(repo, SLUG, context=ctx)["action"] == "held"


@pytest.mark.parametrize("merge", ["conflict-only", "hidden-edit", "clean-path-edit"])
def test_a_resolved_merge_of_main_keeps_an_accepted_stage_moving(
    repo: Path, merge: str
) -> None:
    """ADLC's recovery for a conflicting merge of `main` is to resolve it and
    commit the merge; the resolution must not hold the accepted stage, but an
    edit hidden in the merge commit still does, also in a path that both
    parents changed and Git merged cleanly."""
    from _coordination_double import _git

    from adlc import workspace

    default = workspace.default_branch_head(repo)
    assert default is not None
    _commit_on_default_branch(repo, "src/multi.py", "a\nb\nc\nd\ne\n")
    _git(repo, "merge", "-q", "--no-edit", f"origin/{default[0]}")
    _write(repo, "src/multi.py", "A\nb\nc\nd\ne\n")
    _write(repo, "src/shared.py", "feature\n")
    _git(repo, "add", "src/multi.py", "src/shared.py")
    _git(repo, "commit", "-qm", "feature edits before dispatch")
    ctx, _ = completed_plan(repo)
    first = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert first.accepted and not first.execution_failure
    _commit_on_default_branch(repo, "src/shared.py", "main\n")
    _commit_on_default_branch(repo, "src/multi.py", "a\nb\nc\nd\nE\n")
    merged = subprocess.run(
        ["git", "merge", "-q", f"origin/{default[0]}"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert merged.returncode != 0, "the fixture must conflict"
    assert (repo / "src/multi.py").read_text() == "A\nb\nc\nd\nE\n"
    _write(repo, "src/shared.py", "resolved\n")
    _git(repo, "add", "src/shared.py")
    if merge == "hidden-edit":
        _write(repo, "src/unrelated.py", "not a conflict\n")
        _git(repo, "add", "src/unrelated.py")
    if merge == "clean-path-edit":
        _write(repo, "src/multi.py", "A\nb\nX\nd\nE\n")
        _git(repo, "add", "src/multi.py")
    _git(
        repo,
        "commit",
        "-qm",
        "Merge origin/main into the feature: the ADLC code of main",
    )
    second = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert second.accepted, second.reasons
    assert second.commit == first.commit
    assert second.execution_failure is (merge != "conflict-only"), second.reasons


@pytest.mark.parametrize("case", ["client-live", "no-result", "no-log"])
def test_headless_grok_completion_requires_client_exit_and_result(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    """A headless critic is not accepted while its client runs or without its
    terminal result, so a review that did not finish never reads as passed."""
    ctx, _ = completed_plan(repo)
    assignment = ctx.driver.assignment
    assert assignment
    assignment.kind, assignment.tool, assignment.terminal, assignment.dispatch_id = (
        "critic",
        "grok",
        "",
        "",
    )
    assignment.pid, assignment.pid_started = 400, "client"
    assignment.log = f"docs/features/{SLUG}/.critic-fixture.log"
    result: dict[str, Any] = {
        "type": "result",
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }
    if case == "no-result":
        result = {"type": "assistant"}
    if case != "no-log":
        (repo / assignment.log).write_text(json.dumps(result) + "\n")
    processes = {400: (1, "client", "grok")} if case == "client-live" else {}
    monkeypatch.setattr(worker_observation, "_processes", lambda: processes)
    monkeypatch.setattr(
        coordination,
        "_started_at",
        lambda pid: "client" if case == "client-live" else "",
    )
    verdict = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert verdict.accepted is False, verdict
    assert not verdict.execution_failure


@pytest.mark.parametrize(
    "stream,missing",
    [
        ("success", None),
        ("truncated", None),
        ("ERROR", None),
        ("wrong-effort", None),
        ("success", "lifecycle"),
        ("success", "document"),
        ("success", "commit"),
        ("success", "exit"),
    ],
)
@pytest.mark.parametrize(
    "model", ["gemini-4-neon", "claude-opus-5-5", "claude-sonnet-5-5"]
)
def test_antigravity_requires_stream_and_lifecycle_commit(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    stream: str,
    missing: str | None,
    model: str,
) -> None:
    """An Antigravity critic is accepted only with a complete successful
    stream of its own model and effort, its committed review, and its exited
    process, so a review that did not finish never reads as passed."""
    import _coordination_double as workers
    from _coordination_double import _plan_worker, _review_worker

    effort = "high"
    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = context(repo)
    _plan_worker(repo, tool="codex" if model.startswith("claude-") else "claude-code")(
        ctx.orca
    )
    if model.startswith("claude-"):
        ws = state.load(repo, SLUG)
        control.set_runners(
            ws,
            state.now(),
            stage="plan-review",
            harness="antigravity",
            model=model,
            effort=effort,
        )
        state.save(ws)
    monkeypatch.setitem(
        workers.IDENTITY, "antigravity", ("--model", model, "--effort", effort)
    )
    log = ctx.workspace_dir / ".critic-plan-review-req_1.log"
    ctx.driver.assignment = coordination.Assignment(
        stage="plan-review",
        kind="critic",
        tool="antigravity",
        model=model,
        effort=effort,
        log=ctx.relative(log),
        pid=4242,
        pid_started="the critic",
        started=state.now(),
        head=state.head(repo),
        record_position=coordination._record_position(state.load(repo, SLUG).state),
        dirt=ctx.dirt(),
    )
    ctx.driver.save(ctx.state_path)
    if missing == "commit":
        adlc = workers._adlc
        monkeypatch.setattr(
            workers,
            "_adlc",
            lambda root, *args: 0 if args[0] == "commit" else adlc(root, *args),
        )
    if missing != "lifecycle":
        _review_worker(repo, tool="antigravity")(ctx.orca)
    if missing == "document":
        (ctx.workspace_dir / "plan-review.md").unlink()
    text = (Path(__file__).parent / "fixtures/antigravity-headless.jsonl").read_text()
    text = text.replace("gemini-3.8-flash-high", f"{model}-{effort}")
    if stream == "truncated":
        text = "\n".join(text.splitlines()[:-1])
    elif stream == "wrong-effort":
        text = text.replace(f"{model}-{effort}", f"{model}-low")
    elif stream == "ERROR":
        text = text.replace('"status": "SUCCESS"', '"status": "ERROR"')
    log.write_text(text)
    monkeypatch.setattr(
        coordination,
        "_started_at",
        lambda pid: "the critic" if missing == "exit" else "",
    )
    verdict = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert verdict.accepted is (missing is None and stream == "success"), (
        verdict.reasons
    )
    if verdict.accepted and model.startswith("claude-"):
        recorded = state.load(repo, SLUG).state
        assert recorded["history"][-1]["provider"] == "anthropic"
        usage = [
            entry["usage"]
            for entry in recorded.get("execution") or []
            if entry.get("source") == "antigravity" and entry.get("usage")
        ]
        assert usage and all(
            row["served_model"] is None and row["provider"] is None for row in usage
        )
    if missing in ("commit", "lifecycle"):
        assert verdict.state == "refused"
    elif missing == "exit":
        assert verdict.state == "waiting"
    assert not any(call[0] == "worker_start" for call in ctx.orca.calls)


def _after_wake(repo: Path, ctx: coordination.WorkerCoordinator) -> dict[str, Any]:
    return coordination.after_wake(repo, SLUG, orca=ctx.orca)


def _saved(ctx: coordination.WorkerCoordinator, repo: Path) -> Any:
    return coordination.DriverState.load(ctx.state_path, SLUG, str(repo))


@pytest.mark.parametrize("mismatch", [None, "criticPid"])
def test_headless_status_accounts_attention_without_accepting_completion(
    repo: Path, monkeypatch: pytest.MonkeyPatch, mismatch: str | None
) -> None:
    """The exit notice of a headless critic only wakes the completion check:
    it never accepts the critic, and a notice for another process is not
    taken as this critic's exit."""
    ctx = _awaited_plan(repo)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_coordinator")
    ctx.driver.run_id = "run_fixture"
    ctx.orca.current = orca_cli.Run(
        "run_fixture", coordinator_handle="term_coordinator"
    )
    assignment = coordination.Assignment(
        "plan-review",
        kind="critic",
        tool="grok",
        pid=4242,
        pid_started="started",
        request_id="req_critic",
        log=f"docs/features/{SLUG}/.critic.log",
        head=state.head(repo),
        record_position=coordination._record_position(state.load(repo, SLUG).state),
    )
    ctx.driver.assignment = assignment
    ctx.driver.save(ctx.state_path)
    monkeypatch.setattr(coordination, "_started_at", lambda pid: "started")
    payload = {
        "runId": ctx.driver.run_id,
        "requestId": assignment.request_id,
        "criticPid": assignment.pid,
        "criticStarted": assignment.pid_started,
    }
    if mismatch:
        payload[mismatch] = "wrong"
    ctx.orca.inbox.append(
        orca_cli.Delivery(
            "d_exit", (orca_cli.Message("msg_exit", "status", payload=payload),)
        )
    )
    result = _after_wake(repo, ctx)
    assert not result["verdict"]["accepted"]
    assert not _saved(ctx, repo).assignment.accepted
    assert not _calls(ctx, "check_ack")
    if mismatch:
        assert result["stopped_at"] == "delivery"
    else:
        assert result["action"]["action"] == "await"


def test_an_unknown_report_is_accounted_and_holds_no_later_command(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 7 (a product feature, 2026-12-07): a coordinator
    dispatched a diagnostic worker of its own. `after-wake` kept its report
    pending, `intake --inspected` refused a report, and `launch` and `reset`
    waited for the intake, so the feature had no permitted action."""
    from _coordination_double import _done

    ctx = _awaited_plan(repo)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_coordinator")
    ctx.driver.run_id = "run_fixture"
    ctx.driver.save(ctx.state_path)
    ctx.orca.current = orca_cli.Run(
        "run_fixture", coordinator_handle="term_coordinator"
    )
    ctx.orca.inbox.append(
        _done("ctx_stranger", "commit: HEAD", message_id="msg_stranger")
    )
    result = _after_wake(repo, ctx)
    assert result.get("stopped_at") != "delivery"
    assert result["verdict"]["unknown_reports"] == "ctx_stranger"
    saved = _saved(ctx, repo)
    assert saved.intake == {}
    assert saved.assignment is not None and saved.assignment.report is None
    kinds = [entry["kind"] for entry in saved.observations]
    assert kinds.count("unknown-report") == 1


def test_an_absent_saved_intake_request_is_sent_again_under_its_identity(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 7 (AD-586, 2026-12-07): Orca failed with
    `runtime_timeout` before the saved request reached it, and every later
    `after-wake` refused, so the feature held until `.driver.json` was edited."""
    from _coordination_double import _done

    ctx = _awaited_plan(repo)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_coordinator")
    ctx.driver.run_id = "run_fixture"
    ctx.driver.intake = {
        "request_id": "req_saved",
        "run_id": "run_fixture",
        "terminal": "term_coordinator",
        "session": "",
        "results": {},
        "effects": {},
    }
    ctx.driver.save(ctx.state_path)
    ctx.orca.current = orca_cli.Run(
        "run_fixture", coordinator_handle="term_coordinator"
    )
    ctx.orca.inbox.append(
        _done("ctx_stranger", "commit: HEAD", message_id="msg_stranger")
    )
    result = _after_wake(repo, ctx)
    assert result.get("stopped_at") != "delivery"
    assert result["verdict"]["unknown_reports"] == "ctx_stranger"
    assert ctx.orca.retries[0] == "req_saved"
    assert ctx.orca.retries.count("req_saved") == 1


def test_an_earlier_report_of_the_dispatch_in_the_same_batch_is_superseded(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the latest report of a Dispatch is its report; the earlier one in
    the same batch stayed pending, where no command could account for it."""
    from _coordination_double import _done

    ctx = _awaited_plan(repo)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_coordinator")
    ctx.driver.run_id = "run_fixture"
    ctx.driver.save(ctx.state_path)
    ctx.orca.current = orca_cli.Run(
        "run_fixture", coordinator_handle="term_coordinator"
    )
    [first] = _done("ctx_plan", "first", message_id="msg_first").messages
    [last] = _done("ctx_plan", "last", "failed", message_id="msg_last").messages
    ctx.orca.inbox.append(orca_cli.Delivery("d_two", (first, last)))
    result = _after_wake(repo, ctx)
    assert result["stopped_at"] == "report"
    results = _saved(ctx, repo).intake["results"]
    assert results == {"msg_first": "superseded-report", "msg_last": "failed-report"}


def _ps_start(instant: str) -> str:
    """`instant` as `ps -o lstart` prints it in local time."""
    return (
        datetime.fromisoformat(instant.replace("Z", "+00:00"))
        .astimezone()
        .strftime("%a %b %d %H:%M:%S %Y")
    )


# -- a running commit is no refusal; a report is judged by committed state --


def _unwritten(ctx: coordination.WorkerCoordinator) -> list[tuple[Any, ...]]:
    """The Orca calls that write into a worker's terminal or end its work."""
    return [
        call
        for call in ctx.orca.calls
        if call[0].startswith("terminal_send")
        or call[0] in ("terminal_close", "worker_stop", "worker_abandon")
    ]


@pytest.mark.parametrize("missing", ["commit", "clean path"])
def test_a_recorded_uncommitted_completion_of_a_live_worker_is_working(
    repo: Path, missing: str
) -> None:
    ctx, _ = completed_plan(
        repo,
        commit=missing != "commit",
        **({"edit_after_commit": True} if missing == "clean path" else {}),
    )
    _worker_runs(ctx, "ctx_plan", "term_plan")
    result = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert not result.accepted and result.state == "waiting"
    wake = coordination.after_wake(repo, SLUG, orca=ctx.orca)
    assert wake["worker_state"] == "working"
    assert not wake.get("stopped_at")
    assert not _unwritten(ctx)
    assignment = ctx.driver.assignment
    assert assignment is not None and not assignment.accepted


def test_a_success_report_without_its_commit_is_refused_with_the_commit_step(
    repo: Path,
) -> None:
    ctx, delivery = completed_plan(repo, commit=False)
    _worker_runs(ctx, "ctx_plan", "term_plan")
    result = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(ctx, delivery.messages[0]),
    )
    assert not result.accepted and result.state == "refused"
    assert not result.worker_gone


def test_a_success_report_before_the_first_finish_names_the_finish_step(
    repo: Path,
) -> None:
    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = context(repo)
    ctx.orca.last_dispatch = "ctx_plan"
    ctx.driver.assignment = coordination.Assignment(
        stage="plan",
        tool="claude-code",
        terminal="term_plan",
        dispatch_id="ctx_plan",
        head=state.head(repo),
        record_position=coordination._record_position(state.load(repo, SLUG).state),
        dirt=ctx.dirt(),
    )
    ctx.driver.save(ctx.state_path)
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", "claude-code") == 0
    _worker_runs(ctx, "ctx_plan", "term_plan")
    report = _done("ctx_plan", "commit: not yet\npaths: none").messages[0]
    result = coordination.verify_completion(
        repo, SLUG, orca=ctx.orca, context=ctx, report=_bound_report(ctx, report)
    )
    assert not result.accepted and result.state == "refused"
    # The missing completion entry refuses; the open run alone would wait for
    # a pending finish.
    assignment = ctx.driver.assignment
    assert assignment is not None
    with pytest.raises(coordination.Stop) as refused:
        ctx._accept_completion_evidence(state.load(repo, SLUG), assignment)
    assert not isinstance(refused.value, coordination.CommitPending)


def test_a_success_report_with_an_open_run_is_refused_with_the_finish_step(
    repo: Path,
) -> None:
    from _coordination_double import _git

    ctx, delivery = completed_plan(repo)
    ws = state.load(repo, SLUG)
    control.start(ws, "plan", "claude-code", state.now())
    state.save(ws)
    # Committed, so no uncommitted record can refuse in place of the open run.
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "the record with an open run")
    _worker_runs(ctx, "ctx_plan", "term_plan")
    result = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(ctx, delivery.messages[0]),
    )
    assert not result.accepted and result.state == "refused"


def _unfinished(
    monkeypatch: pytest.MonkeyPatch, ctx: coordination.WorkerCoordinator, repo: Path
) -> None:
    from adlc import merge

    observed = replace(
        ctx.orca.observe(state.load(repo, SLUG)), remaining=("merge", "push-main")
    )
    monkeypatch.setattr(merge, "observe", lambda ws: observed)


# -- one next step when the worker is gone --


def _failed_close(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    ctx: coordination.WorkerCoordinator,
) -> None:
    """The incident of LT-470: a committed close, delivery unfinished, a
    success report and then a failed one, and the worker's terminal gone."""
    _unfinished(monkeypatch, ctx, repo)
    ctx.orca.inbox.clear()
    _worker_gone(ctx, "ctx_close", "term_close")
    assignment = ctx.driver.assignment
    assert assignment is not None
    assignment.report, assignment.report_outcome = "", "failed"
    assignment.report_subject = "delivery blocked"
    ctx.driver.save(ctx.state_path)


def test_the_incident_sequence_names_the_delivery_step_everywhere(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    committed_close: coordination.WorkerCoordinator,
) -> None:
    """LT-470: the close worker of `sentry-logging-beside-primary-log-sink`
    reported success with its delivery unfinished, then failure, and the
    feature waited until the coordinator ran `./adlc merge`; plan, reset, and
    launch now name that delivery step."""
    ctx = committed_close
    _failed_close(repo, monkeypatch, ctx)
    merge_step = f"./adlc merge {SLUG}"
    launch_step = f"./adlc orca launch {SLUG} --deliver"

    planned = coordination.next_assignment(repo, SLUG, context=ctx)
    assert planned["action"] == "held" and planned["next"] == merge_step

    reset = coordination.reset_stage(repo, SLUG, reason="stuck", orca=ctx.orca)
    assert reset["action"] == "held" and reset["next"] == merge_step
    assert reset["reason"] == planned["reason"]
    assert not _unwritten(ctx)

    answer = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx, deliver=True)
    assert answer["action"] == "await", answer
    delivery = ctx.driver.assignment
    assert delivery is not None and delivery.phases == ["delivery"]
    assert len(_calls(ctx, "worker_start")) == 1
    for step in (planned["next"], reset["next"]):
        assert step not in (
            f"./adlc orca reset {SLUG}",
            f"./adlc orca plan {SLUG}",
            launch_step,
        )


@pytest.mark.parametrize("child", ["service", "host", "host-shell"])
def test_only_a_child_that_a_tool_call_started_can_write(child: str) -> None:
    """A child that started before the first tool call is a session service,
    such as an MCP server. Codex keeps `codex-code-mode-host` for the session;
    `adlc-delivery-reuses-check-across-unrelated-main` waited 3:42 on it."""
    first_tool = "2026-10-29T04:00:05Z"
    early, late = _ps_start("2026-10-29T04:00:03Z"), _ps_start(first_tool)
    assignment = coordination.Assignment("plan", tool="codex", pid=400)
    assignment.pid_started = "agent-start"
    host = "/opt/codex/packages/standalone/releases/0.165.0/bin/codex-code-mode-host"
    command = "docker" if child == "service" else host
    processes = {
        400: (1, "agent-start", "codex"),
        401: (400, early if child == "service" else late, command),
    }
    if child == "host-shell":
        processes[402] = (401, late, "/bin/zsh -c pytest")
    live = worker_observation._live_child(assignment, processes, first_tool)
    assert live == ("402" if child == "host-shell" else "")


def _hook_worker(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tool: str = "codex", **worker: Any
) -> tuple[coordination.WorkerCoordinator, coordination.Assignment]:
    """A plan worker that recorded its completion (`worker` goes to
    `completed_plan`), whose agent process runs and whose Dispatch is live;
    the test writes its hook events with `_worker_events`."""
    from test_adlc_events import SESSION

    ctx, _ = completed_plan(repo, **worker)
    assignment = ctx.driver.assignment
    assert assignment is not None
    assignment.tool = tool
    assignment.native_session = SESSION
    assignment.started = "2026-10-29T04:00:00Z"
    assignment.pid, assignment.pid_started = 400, "original"
    monkeypatch.setattr(
        worker_observation, "_processes", lambda: {400: (1, "original", tool)}
    )
    ctx.orca.shown[assignment.dispatch_id] = orca_cli.Dispatch(
        assignment.dispatch_id, terminal=assignment.terminal, liveness="live"
    )
    ctx.driver.save(ctx.state_path)

    def worker_message(
        dispatch_id: str, body: str, *, retry_request: str
    ) -> dict[str, Any]:
        ctx.orca.calls.append(("worker_message", dispatch_id, retry_request))
        receipt = {"message": {"id": "message-" + retry_request}}
        ctx.orca.requests[retry_request] = orca_cli.Request(
            retry_request, "completed", receipt
        )
        return receipt

    ctx.orca.worker_message = worker_message
    return ctx, assignment


def _worker_events(
    repo: Path, assignment, sequence: list[tuple[str, str | None]], marked: bool = True
):
    from test_adlc_events import _event_file, _observed_row

    rows = [
        _observed_row(
            repo,
            "UserPromptSubmit",
            1,
            task_mark=marked,
            terminal=assignment.terminal,
            harness=assignment.tool,
        )
    ]
    rows.extend(
        _observed_row(
            repo,
            name,
            i + 2,
            tool=tool,
            terminal=assignment.terminal,
            harness=assignment.tool,
        )
        for i, (name, tool) in enumerate(sequence)
    )
    return _event_file(repo, rows)


#: A turn that the task started and that ended, then an open turn that a
#: later unmarked submission started.
OPERATOR_TURN = [("Stop", None), ("UserPromptSubmit", None)]

#: The Orca calls that reach a worker's terminal or its resource.
TERMINAL_ACTIONS = (
    "worker_message",
    "worker_stop",
    "worker_release",
    "worker_retain",
    "terminal_send",
    "terminal_close",
)


def _terminal_actions(ctx: coordination.WorkerCoordinator) -> list[tuple[Any, ...]]:
    return [c for c in ctx.orca.calls if c[0] in TERMINAL_ACTIONS]


@pytest.mark.parametrize("tool", ["codex", "claude-code"])
def test_a_finished_worker_with_an_open_tool_call_lets_the_next_stage_start(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    """The defect that stopped features (LT-573): a failed tool call has no
    PostToolUse, and the open call after Stop held the accepted stage."""
    ctx, assignment = _hook_worker(repo, monkeypatch, tool)
    _worker_events(repo, assignment, [("PreToolUse", "Bash"), ("Stop", None)])
    ctx.orca.inbox.append(
        _done(assignment.dispatch_id, f"commit: {state.head(repo)}\npaths: none")
    )
    verdict = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert verdict.accepted and not verdict.execution_failure, verdict.reasons
    planned = coordination.next_assignment(repo, SLUG, context=ctx)
    assert (planned["action"], planned["stage"]) == ("start", "plan-review")
    assert not _terminal_actions(ctx)


def test_an_unbound_worker_without_a_report_is_awaited_not_reset(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without an execution binding no child of the worker is known, so a
    command that it started in the background can still run. After the report
    requests, the coordinator reads the terminal and decides. An exit that Orca
    proves still resets the stage."""
    ctx, assignment = _hook_worker(repo, monkeypatch, commit=False)
    assignment.native_session, assignment.pid, assignment.pid_started = "", 0, ""
    ctx.driver.save(ctx.state_path)
    sequence: list[tuple[str, str | None]] = [("Stop", None)]
    for _ in range(coordination.REPORT_REQUESTS):
        _worker_events(repo, assignment, sequence)
        assert (
            coordination.next_assignment(repo, SLUG, context=ctx)["action"]
            == "request-report"
        )
        assert coordination._request_report(ctx)["action"] == "await"
        sequence += [("UserPromptSubmit", None), ("Stop", None)]
    _worker_events(repo, assignment, sequence)
    planned = coordination.next_assignment(repo, SLUG, context=ctx)
    assert planned["action"] == "await"
    assert planned["unclear"] == coordination.UNBOUND_REASON
    messages = [c for c in ctx.orca.calls if c[0] == "worker_message"]
    assert len(messages) == coordination.REPORT_REQUESTS
    ctx.orca.shown[assignment.dispatch_id] = orca_cli.Dispatch(
        assignment.dispatch_id, terminal=assignment.terminal, liveness="exited"
    )
    assert coordination.next_assignment(repo, SLUG, context=ctx)["action"] == "reset"


def test_an_open_operator_turn_holds_the_terminal_until_its_stop(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unmarked submission after the task, such as the operator's message
    or Orca's notice, holds the terminal while its turn is open. No question
    is asked, and the turn's Stop lets the work continue."""
    ctx, assignment = _hook_worker(repo, monkeypatch)
    ctx.orca.terminals[assignment.terminal] = orca_cli.Terminal(assignment.terminal)
    _worker_events(repo, assignment, OPERATOR_TURN)
    planned = coordination.next_assignment(repo, SLUG, context=ctx)
    assert planned["action"] == "await" and planned["waiting_for_operator"]
    assert coordination._stop_attempt(ctx, assignment)[0]
    released = coordination._release(ctx, assignment.dispatch_id, assignment.terminal)
    assert released["state"] == "protected"
    assert coordination._request_report(ctx)["action"] == "held"
    assert not _terminal_actions(ctx)
    assert not ctx.driver.coordinator.get("questions")
    _worker_events(repo, assignment, [*OPERATOR_TURN, ("Stop", None)])
    assert coordination.next_assignment(repo, SLUG, context=ctx)["action"] == "verify"


def test_a_refused_report_in_an_operator_turn_waits_for_the_turn(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused completion during the operator's open turn waits for that
    turn, so no correction or reset reaches a terminal where work still runs."""
    ctx, assignment = _hook_worker(repo, monkeypatch)
    _worker_events(repo, assignment, OPERATOR_TURN)
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src/stray.py").write_text("print('stray')\n")
    assignment.report = "commit: HEAD"
    assignment.report_outcome = "succeeded"
    verdict = coordination._evaluate_completion(ctx, state.load(repo, SLUG), assignment)
    assert verdict is not None and not verdict.accepted
    assert verdict.state == "waiting"
    assert not _terminal_actions(ctx)


@pytest.mark.parametrize("turn", ["open", "operator", "ended"])
def test_the_saved_author_takes_the_work_only_after_its_turn_ends(
    repo: Path, monkeypatch: pytest.MonkeyPatch, turn: str
) -> None:
    """A saved author terminal gets no new work while its agent works or the
    operator talks with it; after its turn ends, it takes the work."""
    ctx, assignment = _hook_worker(repo, monkeypatch)
    author = {
        "terminal": assignment.terminal,
        "tool": assignment.tool,
        "started": assignment.started,
    }
    ctx.orca.terminals[assignment.terminal] = orca_cli.Terminal(
        assignment.terminal, agent_identity="codex"
    )
    sequence = {
        "open": [("PreToolUse", "Bash")],
        "operator": OPERATOR_TURN,
        "ended": [("Stop", None)],
    }[turn]
    _worker_events(repo, assignment, sequence)
    if turn == "ended":
        assert ctx.open_author_terminal(author) == assignment.terminal
    else:
        with pytest.raises(coordination.Stop):
            ctx.open_author_terminal(author)
    assert not _terminal_actions(ctx)


def test_a_stop_refuses_a_running_bound_process_without_its_terminal(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without its terminal, a bound process that still runs refuses the stop."""
    ctx, assignment = _hook_worker(repo, monkeypatch)
    _worker_events(repo, assignment, [("Stop", None)])
    ctx.orca.terminals.pop(assignment.terminal, None)
    reason, receipt = coordination._stop_attempt(ctx, assignment)
    assert reason and not receipt
    assert not _terminal_actions(ctx)


def _resumed_after_a_blocked_attempt(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[coordination.WorkerCoordinator, dict[str, Any], dict[str, Any]]:
    """A one-phase implement assignment whose worker recorded a blocked entry
    and then completed the same phase: the context, the blocked entry, and the
    done entry. The completion is not committed."""
    ctx = _simple_implementation_context(repo, monkeypatch, _ONE_PHASE)
    coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assignment = ctx.driver.assignment
    assert assignment and assignment.phases == _PHASES[:1]
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assignment.terminal)
    monkeypatch.setenv("CODEX_THREAD_ID", "fixture-session")
    _finish_fixture_phase(repo, _PHASES[0], commit_phase=False)
    ws = state.load(repo, SLUG)
    done = ws.state["history"][-1]
    blocked = {**done, "verdict": "blocked", "seq": done["seq"]}
    done["seq"] += 1
    ws.state["history"].insert(len(ws.state["history"]) - 1, blocked)
    state.save(ws)
    return ctx, blocked, done


def test_a_resumed_one_phase_completion_names_its_done_entry_not_the_blocked_one(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LT-735: the completion lookup took the first entry after dispatch, so a
    commit after a blocked attempt named the blocked entry and the worker
    repaired the trailer by hand."""
    from _coordination_double import _done

    ctx, blocked, done = _resumed_after_a_blocked_attempt(repo, monkeypatch)
    assignment = ctx.driver.assignment
    assert assignment
    assert (
        _adlc(
            repo,
            "commit",
            SLUG,
            "--message",
            "implement(demo): resumed phase",
            "--paths",
            "src/app.py",
        )
        == 0
    )
    [proof] = coordination._completion_proofs(repo, [state.head(repo)]).values()
    assert proof["entry"] == done["seq"] != blocked["seq"]
    history = state.load(repo, SLUG).state["history"]
    assert [e["verdict"] for e in history[-2:]] == ["blocked", "done"]

    report = _done(assignment.dispatch_id, "commit: HEAD").messages[0]
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    verdict = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(ctx, report),
        read_delivery=False,
    )
    assert verdict.accepted, verdict.reasons


@pytest.mark.parametrize("owner", ["entry", "task", "dispatch", "terminal", "session"])
def test_a_resumed_completion_refuses_a_trailer_of_another_owner(
    repo: Path, monkeypatch: pytest.MonkeyPatch, owner: str
) -> None:
    """LT-735: the latest-entry lookup grants no ownership. A resumed
    completion whose trailer names the blocked entry or another Task,
    Dispatch, terminal, or session is refused."""
    from _coordination_double import _done

    ctx, blocked, done = _resumed_after_a_blocked_attempt(repo, monkeypatch)
    assignment = ctx.driver.assignment
    assert assignment
    proof = {
        "entry": done["seq"],
        "task": assignment.task_id,
        "dispatch": assignment.dispatch_id,
        "terminal": assignment.terminal,
        "session": "fixture-session",
        owner: blocked["seq"] if owner == "entry" else f"another-{owner}",
    }
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    subprocess.run(
        [
            "git",
            "commit",
            "-m",
            f"implement(demo): resumed phase\n\nADLC-Feature: {SLUG}\n"
            f"{coordination.commit.PATHS_TRAILER}: {json.dumps(staged)}\n"
            f"{coordination.commit.COMPLETION_TRAILER}: {json.dumps(proof)}",
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    report = _done(
        assignment.dispatch_id, "commit: HEAD\nsession: fixture-session"
    ).messages[0]
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    verdict = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(ctx, report),
        read_delivery=False,
    )
    assert not verdict.accepted


# --- the operator's hold ------------------------------------------------------


def _operator_hold(
    repo: Path, *, release: bool = False, by: str = "coordinator"
) -> int:
    extra = ("--release",) if release else ()
    return _adlc(repo, "operator-hold", SLUG, "--by", by, *extra)


def _committed_record(repo: Path) -> dict[str, Any]:
    from _coordination_double import _git

    return yaml.safe_load(_git(repo, "show", f"HEAD:docs/features/{SLUG}/adlc.yml"))


def _hold_decisions(record: dict[str, Any]) -> list[str]:
    return [
        d["decision"].partition(";")[0]
        for d in record["decisions"]
        if d["question"] == control.OPERATOR_HOLD_QUESTION
    ]


def _accepted_plan(repo: Path) -> coordination.WorkerCoordinator:
    """A driven feature whose plan completion is accepted and no stage runs; its
    review runs as a worker in a terminal."""
    assert _adlc(repo, "runners", SLUG, "--review", "codex") == 0
    ctx, _ = completed_plan(repo)
    assert coordination.verify_completion(
        repo, SLUG, orca=ctx.orca, context=ctx, read_delivery=False
    ).accepted
    return ctx


def _as_coordinator(monkeypatch: pytest.MonkeyPatch, orca: FakeOrca) -> None:
    """Call from the terminal of the Run's coordinator, which records."""
    assert orca.current is not None
    orca.current = replace(orca.current, coordinator_handle="term_coordinator")
    monkeypatch.setenv(orca_cli.TERMINAL_HANDLE, "term_coordinator")


def _plan(repo: Path, orca: FakeOrca) -> dict[str, Any]:
    ctx = coordination.WorkerCoordinator(repo, SLUG, orca=orca)
    return coordination.with_actor(
        coordination.next_assignment(repo, SLUG, context=ctx), repo, SLUG
    )


def _launch_once(repo: Path, orca: FakeOrca) -> dict[str, Any]:
    ctx = coordination.WorkerCoordinator(repo, SLUG, orca=orca)
    return coordination.launch(repo, SLUG, orca=orca, context=ctx)


def test_a_hold_waits_for_a_locked_command(repo: Path) -> None:
    path = repo / "docs/features" / SLUG / coordination.STATE_FILE
    with ThreadPoolExecutor(1) as pool:
        with coordination.coordination_lock(path):
            ws = state.load(repo, SLUG)
            waiting = pool.submit(_operator_hold, repo)
            assert not wait([waiting], timeout=0.5).done
            control.decide(
                ws,
                state.now(),
                question="Execution scope",
                decision="Keep the scope.",
                by="user",
                klass="engineering-structural",
            )
            state.save(ws)
        assert waiting.result(timeout=30) == 0
    record = state.load(repo, SLUG).state
    assert _hold_decisions(record) == ["hold"]
    assert any(d["decision"] == "Keep the scope." for d in record["decisions"])


def test_the_stop_hook_ends_a_turn_while_the_new_worker_holds_the_lock(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 7 (web-screen-urls-and-ga4, 2026-12-06): right after
    `launch`, the new worker's `./adlc begin` held `.driver.lock` for 27
    seconds; the coordinator's stop hook waited 5, refused the turn as
    unavailable evidence, and its `after-wake` waited for the same lock."""
    ctx = _accepted_plan(repo)
    assert _launch_once(repo, ctx.orca)["action"] == "await"
    monkeypatch.setattr(coordination, "_hook_orca", lambda root: ctx.orca)
    held, release = threading.Event(), threading.Event()

    def begin() -> None:
        with coordination.coordination_lock(ctx.state_path):
            held.set()
            release.wait(timeout=60)

    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(begin)
        assert held.wait(timeout=30)
        try:
            assert coordination.coordinator_stop({}, repo) == (0, "")
        finally:
            release.set()
        worker.result(timeout=30)


def test_an_operator_hold_while_a_stage_runs_lets_it_finish(repo: Path) -> None:
    ctx = _accepted_plan(repo)
    launched = _launch_once(repo, ctx.orca)
    assert launched["action"] == "await", launched

    def held_while_running() -> None:
        assert _operator_hold(repo, by="author") == 0

    _review_worker(repo, tool="codex", while_running=held_while_running)(ctx.orca)
    verdict = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=coordination.WorkerCoordinator(repo, SLUG, orca=ctx.orca),
    )
    assert verdict.accepted, verdict.reasons
    running = ctx.orca.last_dispatch
    assert not [
        c
        for c in ctx.orca.calls
        if c[0] in ("worker_stop", "worker_message") and c[1] == running
    ]
    assert _plan(repo, ctx.orca)["action"] == "held"
    record = _committed_record(repo)
    assert record["history"][-1]["stage"] == "plan-review"
    assert _hold_decisions(record) == ["hold"]
    assert not coordination.DriverState.load(
        ctx.state_path, SLUG, str(repo)
    ).stage_reset


def _stepping_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each read of the instant is one minute after the previous one."""
    from adlc import clock

    start = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)
    ticks = iter(start + timedelta(minutes=n) for n in range(10_000))
    monkeypatch.setattr(clock, "utc_now", lambda: next(ticks))


def test_the_measured_example_starts_the_resolve_only_after_the_release(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LT-1029, the order of `brand-platform-profiles`: the specification completes,
    its review starts, the operator asks for a hold during it, and the review
    ends with a finding. The resolve starts after the release, not before."""
    from _coordination_double import REVIEW, _git, _write

    # The fixture's last commit is the specification's review.
    _git(repo, "reset", "-q", "--hard", "HEAD~1")
    _stepping_clock(monkeypatch)
    assert _adlc(repo, "runners", SLUG, "--review", "codex") == 0
    assert _adlc(repo, "workflow", SLUG, "--stops", "start-and-end") == 0
    assert _adlc(repo, "commit", SLUG, "--message", "coordination(demo): runners") == 0
    orca = FakeOrca()
    launched = _launch_once(repo, orca)
    assert launched["action"] == "await", launched

    report = f"docs/features/{SLUG}/spec-review.md"
    assert _adlc(repo, "begin", "spec-review", SLUG, "--tool", "codex") == 0
    assert _operator_hold(repo, by="author") == 0
    _write(
        repo,
        report,
        REVIEW.replace(
            "## Findings\n",
            "## Findings\n\n### F1 — High — The done-when check names no value\n\n"
            "Proposed decision: fix now.\n",
        ).replace("approve.", "reject."),
    )
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "reject",
            "--notes",
            "One finding.",
            "--tool",
            "codex",
            "--review",
            report,
        )
        == 0
    )
    assert _adlc(repo, "commit", SLUG, "--message", "spec-review(demo): reject") == 0
    orca.inbox.append(_done(orca.last_dispatch, "commit: HEAD\npaths: none"))
    reviewed = state.load(repo, SLUG).state["history"][-1]["finished"]
    with monkeypatch.context() as caller:
        _as_coordinator(caller, orca)
        woken = coordination.after_wake(repo, SLUG, orca=orca)
    assert woken["action"]["action"] == "held", woken
    assert _launch_once(repo, orca)["action"] == "held"

    assert _operator_hold(repo, release=True, by="author") == 0
    released = state.load(repo, SLUG).state["decisions"][-1]["at"]
    launched = _launch_once(repo, orca)
    assert launched["action"] == "await", launched
    resolve = coordination.DriverState.load(
        repo / "docs/features" / SLUG / coordination.STATE_FILE, SLUG, str(repo)
    ).assignment
    assert resolve is not None and resolve.stage == "resolve"
    assert reviewed < released < resolve.started


def test_copy_observations_skips_unlisted_note_free_command_kinds(repo: Path) -> None:
    """ADLC keep-list item 2: pending note-free command observations whose kind
    is retired are marked copied without entering an active `adlc.yml`, while
    valid observations are copied normally."""
    ws = state.load(repo, SLUG)
    path = ws.directory / coordination.STATE_FILE
    driver = coordination.DriverState.load(path, SLUG, str(repo.resolve()))
    retired_entry = {
        "at": "2026-12-05T20:00:00Z",
        "stage": "specification",
        "source": "command",
        "tool": "codex",
        "kind": "retired-check",
        "count": 1,
        "copied": False,
    }
    valid_entry = {
        "at": "2026-12-05T20:00:01Z",
        "stage": "specification",
        "source": "command",
        "tool": "codex",
        "kind": "release-pending",
        "count": 1,
        "copied": False,
    }
    driver.observations = [retired_entry, valid_entry]
    driver.save(path)

    added = coordination.copy_observations(ws)

    assert added == 1
    reloaded_state = state.load(repo, SLUG).state
    kinds = [entry["kind"] for entry in reloaded_state.get("observations") or []]
    assert "release-pending" in kinds
    assert "retired-check" not in kinds
    reloaded_driver = coordination.DriverState.load(path, SLUG, str(repo.resolve()))
    assert all(entry.get("copied") is True for entry in reloaded_driver.observations)


def test_writer_permission_permits_ended_turn_live_child_without_note_while_blocking_open_turn_and_dialog(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 5 (M11b + M11d): `_writer_permission` permits the
    next writer on an ended turn with a live child without writing a
    `tool-failure` observation, while still blocking on `OPEN_TURN_REASON` and
    `_operator_wait`, and default `worker_observation.assessment` keeps
    blocking completion on the same live child."""
    from datetime import UTC, datetime

    from adlc import worker_observation

    ctx, assignment = _hook_worker(repo, monkeypatch)
    _worker_events(repo, assignment, [("PreToolUse", "Bash"), ("Stop", None)])
    started = (
        datetime(2026, 11, 13, 15, 0, 2, tzinfo=UTC)
        .astimezone()
        .strftime("%a %b %d %H:%M:%S %Y")
    )
    assignment.writer_children = [{"pid": 500, "started": started}]
    monkeypatch.setattr(
        worker_observation,
        "_processes",
        lambda: {400: (1, "original", "codex"), 500: (1, started, "python writer.py")},
    )
    record = state.load(repo, SLUG).state
    # M11d preserved: default assessment still blocks completion on a live child.
    assert worker_observation.assessment(ctx, assignment, record).status == "active"

    # M11b: writer permission permits the next writer and records no observation.
    before_obs = list(ctx.driver.observations)
    perm = coordination._writer_permission(ctx, assignment)
    assert perm.status == "completed"
    assert ctx.driver.observations == before_obs

    # Still blocks when the worker's turn is open.
    _worker_events(repo, assignment, [("PreToolUse", "Bash")])
    assert (
        coordination._writer_permission(ctx, assignment).reason
        == worker_observation.OPEN_TURN_REASON
    )

    # Still blocks when an operator dialog is open.
    monkeypatch.setattr(
        coordination, "_operator_wait", lambda _ctx, _assignment: "open dialog"
    )
    assert coordination._writer_permission(ctx, assignment).status == "protected"


def _git_cmd(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def _code_review_once(
    repo: Path,
    phases: list[str],
    report_path: str,
    *,
    tool: str = "codex",
) -> None:
    from _coordination_double import REVIEW

    assert _adlc(repo, "begin", "code-review", SLUG, "--tool", tool) == 0
    _write(
        repo,
        report_path,
        REVIEW.replace("approve", "ship").replace("Object: plan", "Object: code").replace("| plan |", f"| {phases[0]} |"),
    )
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "ship",
            "--notes",
            "Code reviewed.",
            "--tool",
            tool,
            "--phases",
            ",".join(phases),
            "--review",
            report_path,
        )
        == 0
    )
    assert _adlc(repo, "commit", SLUG, "--message", "code-review(demo): ship") == 0


def _prepare_accepted_stage(
    repo: Path, stage: str = "plan"
) -> tuple[coordination.WorkerCoordinator, str]:
    """Prepare a clean feature repo whose `plan`, `implement`, or `code-review`
    assignment is committed and accepted, returning `(ctx, accepted_commit)`."""
    from _coordination_double import _plan_worker

    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ws = state.load(repo, SLUG)
    ws.state["workflow"] = {"reviews": "planned", "stops": "no-stops"}
    ws.state["runners"] = {"build": "claude-code"}
    state.save(ws)
    assert _adlc(repo, "commit", SLUG, "--message", "specification(demo): no-stops") == 0

    ctx = context(repo)
    _plan_worker(repo)(ctx.orca)
    accepted_head = _git_cmd(repo, "rev-parse", "HEAD")
    if stage == "plan":
        assign = coordination.Assignment(
            stage="plan",
            tool="claude-code",
            model="claude-sonnet-5-5",
            effort="high",
            terminal="term_plan_idle",
            task_id="task_plan_1",
            dispatch_id="ctx_plan_1",
            record_position=1,
            head=ws.state["base_commit"],
            accepted=True,
            settlement={
                "acceptance_basis": "message",
                "dispatch_id": "ctx_plan_1",
                "accepted_commit": accepted_head,
                "accounted": True,
            },
        )
        ctx.driver.assignment = assign
        ctx.driver.save(ctx.state_path)
        ctx.orca.dispatches["ctx_plan_1"] = orca_cli.Dispatch(
            "ctx_plan_1", task_id="task_plan_1", terminal="term_plan_idle", state="completed"
        )
        ctx.orca.terminals["term_plan_idle"] = orca_cli.Terminal(
            "term_plan_idle", "plan | Demo | claude-code"
        )
        return ctx, accepted_head

    _review_worker(repo)(ctx.orca)
    assert _adlc(repo, "begin", "implement", SLUG, "--tool", "claude-code") == 0
    ws_impl = state.load(repo, SLUG)
    phases = [str(item["id"]) for item in ws_impl.state["phases"]]
    _write(repo, "src/feature.py", "VALUE = 1\n")
    _write(repo, f"docs/features/{SLUG}/operator-note.md", "# Operator note\n")
    for ph in phases:
        assert _adlc(repo, "phase", "start", SLUG, ph) == 0
        assert _adlc(repo, "phase", "end", SLUG, ph) == 0
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "done",
            "--notes",
            "implemented all phases",
            "--tool",
            "claude-code",
            "--document",
            f"operator_note=docs/features/{SLUG}/operator-note.md",
            "--phases",
            ",".join(phases),
        )
        == 0
    )
    assert (
        _adlc(
            repo,
            "commit",
            SLUG,
            "--message",
            "implement(demo): initial",
            "--paths",
            "src/feature.py",
        )
        == 0
    )
    impl_head = _git_cmd(repo, "rev-parse", "HEAD")
    if stage == "implement":
        assign = coordination.Assignment(
            stage="implement",
            phases=phases,
            tool="claude-code",
            model="claude-sonnet-5-5",
            effort="high",
            terminal="term_impl_idle",
            task_id="task_impl_1",
            dispatch_id="ctx_impl_1",
            record_position=3,
            head=accepted_head,
            accepted=True,
            settlement={
                "acceptance_basis": "message",
                "dispatch_id": "ctx_impl_1",
                "accepted_commit": impl_head,
                "accounted": True,
            },
        )
        ctx.driver.assignment = assign
        ctx.driver.save(ctx.state_path)
        ctx.orca.dispatches["ctx_impl_1"] = orca_cli.Dispatch(
            "ctx_impl_1", task_id="task_impl_1", terminal="term_impl_idle", state="completed"
        )
        ctx.orca.terminals["term_impl_idle"] = orca_cli.Terminal(
            "term_impl_idle", "implement | Demo | claude-code"
        )
        return ctx, impl_head

    assert stage == "code-review"
    _code_review_once(repo, phases, f"docs/features/{SLUG}/code-review.md", tool="codex")
    cr_head = _git_cmd(repo, "rev-parse", "HEAD")
    assign = coordination.Assignment(
        stage="code-review",
        phases=phases,
        tool="codex",
        model="gpt-6.1-sol",
        effort="high",
        terminal="term_cr_idle",
        task_id="task_cr_1",
        dispatch_id="ctx_cr_1",
        record_position=4,
        head=impl_head,
        accepted=True,
        settlement={
            "acceptance_basis": "message",
            "dispatch_id": "ctx_cr_1",
            "accepted_commit": cr_head,
            "accounted": True,
        },
    )
    ctx.driver.assignment = assign
    ctx.driver.save(ctx.state_path)
    ctx.orca.dispatches["ctx_cr_1"] = orca_cli.Dispatch(
        "ctx_cr_1", task_id="task_cr_1", terminal="term_cr_idle", state="completed"
    )
    ctx.orca.terminals["term_cr_idle"] = orca_cli.Terminal(
        "term_cr_idle", "code-review | Demo | codex"
    )
    return ctx, cr_head


@pytest.mark.parametrize("stage", ["plan", "implement"])
def test_post_acceptance_repair_launch_preserves_identity_and_writer_rules(
    repo: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    """ADLC keep-list items 2, 5, and 7 (AD-90): `orca launch --repair --reason`
    after an accepted non-close stage enforces `_writer_permission` without
    requiring idle terminal closure, preserves `prior_assignment` once in
    `assignment.settlement` alongside `driver.settlements` and recorded
    decisions, and restores `prior_assignment` on drop."""
    ctx, accepted_head = _prepare_accepted_stage(repo, stage=stage)
    assert ctx.driver.assignment is not None
    prior_dispatch = ctx.driver.assignment.dispatch_id
    prior_task = ctx.driver.assignment.task_id
    prior_terminal = ctx.driver.assignment.terminal
    decisions_before = list(state.load(repo, SLUG).state["decisions"])

    # Refusal proof 1: open worker turn or operator terminal wait refuses start.
    monkeypatch.setattr(
        worker_observation,
        "assessment",
        lambda *_a, **_kw: worker_observation.ExecutionEvidence(
            "protected", "hooks", "operator turn open"
        ),
    )
    held = coordination.launch(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        repair=True,
        reason="fix integration defect",
    )
    assert held["action"] == "held"
    assert not any(c[0] == "worker_start" for c in ctx.orca.calls)

    # Control step: turn ended while the idle terminal remains open.
    monkeypatch.setattr(
        worker_observation,
        "assessment",
        lambda *_a, **_kw: worker_observation.ExecutionEvidence(
            "completed", "hooks", "turn ended"
        ),
    )
    launched = coordination.launch(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        repair=True,
        reason="fix integration defect",
    )
    assert launched["action"] == "await", launched
    assert prior_terminal in ctx.orca.terminals
    saved = coordination.DriverState.load(ctx.state_path, SLUG, str(repo.resolve()))
    repair_assign = saved.assignment
    assert repair_assign is not None
    assert coordination._is_repair(repair_assign)
    assert repair_assign.stage == "implement"
    assert repair_assign.cell.startswith("build × ")
    assert prior_dispatch in saved.settlements
    assert saved.settlements[prior_dispatch]["accepted_commit"] == accepted_head
    prior = repair_assign.settlement["prior_assignment"]
    assert prior["stage"] == stage
    assert prior["task_id"] == prior_task
    assert prior["dispatch_id"] == prior_dispatch
    assert prior["settlement"]["accepted_commit"] == accepted_head
    assert not any(key.startswith("origin_") for key in repair_assign.settlement)
    assert state.load(repo, SLUG).state["decisions"] == decisions_before

    # Dropping an unaccepted first repair after exit proof abandons its open
    # repair run and restores `prior_assignment`.
    assert (
        _adlc(repo, "begin", "implement", SLUG, "--repair", "--tool", "claude-code")
        == 0
    )
    open_run = lifecycle.open_run(state.load(repo, SLUG).state)
    assert open_run is not None and open_run.get("repair") is True
    repair_assign.run_seq = int(open_run["seq"])
    saved.save(ctx.state_path)
    ctx.orca.dispatches[repair_assign.dispatch_id] = orca_cli.Dispatch(
        repair_assign.dispatch_id,
        task_id=repair_assign.task_id,
        terminal=repair_assign.terminal,
        state="failed",
        liveness="exited",
    )
    dropped = coordination.drop_assignment(repo, SLUG, orca=ctx.orca)
    assert dropped["dropped"] is True
    assert lifecycle.open_run(state.load(repo, SLUG).state) is None
    restored = coordination.DriverState.load(ctx.state_path, SLUG, str(repo.resolve())).assignment
    assert restored is not None and restored.accepted is True
    assert restored.stage == stage
    assert restored.dispatch_id == prior_dispatch
    assert restored.settlement["accepted_commit"] == accepted_head


def test_failed_then_completed_post_code_review_repair_requires_independent_review(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 2, 5, and 7 (AD-90): after accepted code-review, a
    failed repair commits partial code and evidence while keeping
    `repair_pending` true (refusing `close` and `code-review`); resuming and
    completing the repair requires independent code review covering retained
    edits before `close` succeeds."""
    from adlc import stage_selection

    ctx, _cr_head = _prepare_accepted_stage(repo, stage="code-review")
    monkeypatch.setattr(
        worker_observation,
        "assessment",
        lambda *_a, **_kw: worker_observation.ExecutionEvidence(
            "completed", "hooks", "turn ended"
        ),
    )

    launched = coordination.launch(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        repair=True,
        reason="fix post-review bug",
    )
    assert launched["action"] == "await", launched
    saved1 = coordination.DriverState.load(ctx.state_path, SLUG, str(repo.resolve()))
    assign1 = saved1.assignment
    assert assign1 is not None and coordination._is_repair(assign1)

    # First repair attempt modifies code, finishes failed, and commits evidence.
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assign1.terminal)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess_repair_1")
    ctx.orca.dispatches[assign1.dispatch_id] = orca_cli.Dispatch(
        assign1.dispatch_id,
        task_id=assign1.task_id,
        terminal=assign1.terminal,
        state="running",
    )
    monkeypatch.setattr(orca_cli, "Orca", lambda: ctx.orca)
    assert (
        _adlc(repo, "begin", "implement", SLUG, "--repair", "--tool", "claude-code")
        == 0
    )
    _write(repo, "src/feature.py", "VALUE = 2\n")
    _write(repo, "src/repair-diag.txt", "first repair diagnostic\n")
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "failed",
            "--notes",
            "first repair could not pass checks",
            "--tool",
            "claude-code",
            "--document",
            f"operator_note=docs/features/{SLUG}/operator-note.md",
        )
        == 0
    )
    assert (
        _adlc(
            repo,
            "commit",
            SLUG,
            "--message",
            "implement(demo): failed repair evidence",
            "--paths",
            "src/feature.py",
            "src/repair-diag.txt",
        )
        == 0
    )
    failed_head = _git_cmd(repo, "rev-parse", "HEAD")

    # Accept the failed repair commit via after-wake.
    ctx.orca.inbox.append(
        _done(assign1.dispatch_id, f"commit: {failed_head}", outcome="failed")
    )
    with monkeypatch.context() as caller:
        _as_coordinator(caller, ctx.orca)
        woken = coordination.after_wake(repo, SLUG, orca=ctx.orca)
    assert woken["verdict"]["accepted"] is True

    # Failed repair stays pending; neither close nor code-review is authorized.
    ws_failed = state.load(repo, SLUG)
    cov_failed = workflow_rules.coverage(ws_failed.state)
    assert cov_failed.repair_pending is True
    nxt_failed = workflow_rules.derive_next_stage(ws_failed.state)
    assert nxt_failed.stage == "implement" and nxt_failed.repair is True
    plan_failed = _plan(repo, ctx.orca)
    assert plan_failed["action"] == "start"
    assert plan_failed["stage"] == "implement"
    assert plan_failed["phases"] == [coordination.REPAIR]
    assert _adlc(repo, "begin", "close", SLUG, "--tool", "claude-code") == 1
    assert _adlc(repo, "begin", "code-review", SLUG, "--tool", "codex") == 1

    # Control step: resume and complete the pending repair via ordinary launch.
    launched2 = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert launched2["action"] == "await", launched2
    saved2 = coordination.DriverState.load(ctx.state_path, SLUG, str(repo.resolve()))
    assign2 = saved2.assignment
    assert assign2 is not None and coordination._is_repair(assign2)
    assert assign2.settlement["prior_assignment"]["stage"] == "code-review"

    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assign2.terminal)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess_repair_2")
    ctx.orca.dispatches[assign2.dispatch_id] = orca_cli.Dispatch(
        assign2.dispatch_id,
        task_id=assign2.task_id,
        terminal=assign2.terminal,
        state="running",
    )
    assert (
        _adlc(repo, "begin", "implement", SLUG, "--repair", "--tool", "claude-code")
        == 0
    )
    _write(repo, "src/feature.py", "VALUE = 3\n")
    assert control.validate_all(repo, slug=SLUG) == []
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "done",
            "--notes",
            "completed post-review repair",
            "--tool",
            "claude-code",
            "--document",
            f"operator_note=docs/features/{SLUG}/operator-note.md",
        )
        == 0
    )
    assert (
        _adlc(
            repo,
            "commit",
            SLUG,
            "--message",
            "implement(demo): completed repair",
            "--paths",
            "src/feature.py",
        )
        == 0
    )
    done_head = _git_cmd(repo, "rev-parse", "HEAD")
    ctx.orca.inbox.append(_done(assign2.dispatch_id, f"commit: {done_head}"))
    with monkeypatch.context() as caller:
        _as_coordinator(caller, ctx.orca)
        woken2 = coordination.after_wake(repo, SLUG, orca=ctx.orca)
    assert woken2["verdict"]["accepted"] is True

    # Repair completion clears repair_pending, marks code-review due (and
    # code-security-review at high risk, and accept when tree changed), includes
    # the repair provider in producer_runs, and refuses begin close until reviewed.
    ws_repaired = state.load(repo, SLUG)
    assert ws_repaired.state["stage"] == "code-review"
    cov_repaired = workflow_rules.coverage(ws_repaired.state)
    assert cov_repaired.repair_pending is False
    assert "code-review" in cov_repaired.review_due
    assert workflow_rules.derive_next_stage(ws_repaired.state).stage == "code-review"
    producers = stage_selection.producer_runs(
        ws_repaired.state, "code-review", cov_repaired.review_due["code-review"]
    )
    assert ("claude-code", "anthropic") in producers

    high_risk_view = {**ws_repaired.state, "risk": "high"}
    assert "code-security-review" in workflow_rules.coverage(high_risk_view).review_due

    # When `accept` applies, a repair entry with a different tree invalidates
    # prior acceptance while an identical tree keeps it.
    repair_entries = [
        e for e in ws_repaired.state["history"] if e.get("repair") is True
    ]
    repair_tree = str(repair_entries[-1].get("tree") or "")
    first_repair_seq = int(repair_entries[0]["seq"])
    trial_run_seq = first_repair_seq
    wait_seq = first_repair_seq + 1
    prior_accept_seq = first_repair_seq + 2
    accept_finished = str(repair_entries[0]["started"])

    def _accept_view(
        trial_tree: str, repair_override: str | None = None
    ) -> dict[str, Any]:
        from adlc import acceptance

        parts = [{"id": "part-1", "evidence": "e" * 40, "dependencies": {}}]
        rev = acceptance._digest({"implementation": trial_tree, "parts": parts})
        trial = {
            "revision": rev,
            "implementation": {"commit": done_head, "tree": trial_tree},
            "report": f"docs/features/{SLUG}/accept.md",
            "run": trial_run_seq,
            "parts": parts,
        }
        accept_entry = {
            "seq": prior_accept_seq,
            "stage": "accept",
            "tool": "claude-code",
            "model": "claude-opus-4-6",
            "started": accept_finished,
            "finished": accept_finished,
            "base_commit": done_head,
            "verdict": "accepted",
            "notes": "accepted prior trial",
            "review": f"docs/features/{SLUG}/accept.md",
            "findings": [],
            "trial": trial,
        }
        return {
            **ws_repaired.state,
            "workflow": {"reviews": "reviewed", "stops": "start-and-end"},
            "execution": [
                *ws_repaired.state.get("execution", []),
                {
                    "seq": wait_seq,
                    "kind": "human-wait",
                    "reason": "acceptance",
                    "started": accept_finished,
                    "ended": accept_finished,
                    "acceptance": {"part": "part-1", "revision": rev},
                },
            ],
            "decisions": [
                *ws_repaired.state.get("decisions", []),
                {
                    "id": "D98",
                    "at": accept_finished,
                    "stage": "accept",
                    "review": "",
                    "question": "acceptance: part-1",
                    "decision": "verified part-1 works as expected",
                    "decided_by": "user",
                    "class": "product",
                    "promoted": "",
                    "acceptance": {
                        "part": "part-1",
                        "revision": rev,
                        "wait": wait_seq,
                        "disposition": "accepted",
                    },
                },
            ],
            "history": [
                *[
                    e
                    for e in ws_repaired.state["history"]
                    if int(e["seq"]) < first_repair_seq
                ],
                accept_entry,
                *[
                    {
                        **e,
                        "seq": int(e["seq"]) + 3,
                        **({"tree": repair_override} if repair_override else {}),
                    }
                    for e in repair_entries
                ],
            ],
        }

    from adlc import acceptance

    diff_tree_view = _accept_view("0" * 40)
    same_tree_view = _accept_view(repair_tree, repair_tree)
    assert (
        acceptance.entry_problems(
            diff_tree_view,
            next(e for e in diff_tree_view["history"] if e["stage"] == "accept"),
        )
        == []
    )
    assert (
        acceptance.entry_problems(
            same_tree_view,
            next(e for e in same_tree_view["history"] if e["stage"] == "accept"),
        )
        == []
    )
    assert workflow_rules.acceptance_satisfied(diff_tree_view) is False
    assert workflow_rules.acceptance_satisfied(same_tree_view) is True

    assert _adlc(repo, "begin", "close", SLUG, "--tool", "claude-code") == 1

    # Complete the independent code review; begin close now succeeds.
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    due_phases = list(cov_repaired.review_due["code-review"])
    _code_review_once(
        repo,
        due_phases,
        f"docs/features/{SLUG}/code-review-2.md",
        tool="codex",
    )
    assert workflow_rules.coverage(state.load(repo, SLUG).state).review_due == {}
    assert _adlc(repo, "begin", "close", SLUG, "--tool", "claude-code") == 0


def test_unowned_post_acceptance_commit_refuses_while_merge_conflicts_stay_excluded(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 2, 5, and 7 (AD-90): an unowned code commit after
    `accepted_commit` fails `_completed_verdict`, holds `orca plan`, and refuses
    `orca launch --repair`, while default-branch merge conflict resolutions and
    workspace record commits still pass and non-conflicted merge edits refuse."""
    ctx, accepted_head = _prepare_accepted_stage(repo, stage="implement")
    monkeypatch.setattr(
        worker_observation,
        "assessment",
        lambda *_a, **_kw: worker_observation.ExecutionEvidence(
            "completed", "hooks", "turn ended"
        ),
    )

    # Unowned direct commit outside docs/features/<slug>/ fails verdict & repair launch.
    _write(repo, "src/feature.py", "VALUE = 999\n")
    _git_cmd(repo, "add", "src/feature.py")
    _git_cmd(repo, "commit", "-qm", "unowned direct code edit")

    ws = state.load(repo, SLUG)
    assert ctx.driver.assignment is not None
    verdict = coordination._completed_verdict(
        ctx, ws, ctx.driver.assignment, post_completion=True
    )
    assert verdict.execution_failure is True
    assert _plan(repo, ctx.orca)["action"] == "held"
    held_repair = coordination.launch(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        repair=True,
        reason="should refuse unowned commit",
    )
    assert held_repair["action"] == "held"

    # Control step: restore accepted_commit, add a real default-branch conflict
    # merge touching only the conflicted file plus a workspace record commit.
    _git_cmd(repo, "reset", "--hard", accepted_head)
    default_branch = _git_cmd(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").split("/", 1)[1]
    feature_branch = _git_cmd(repo, "symbolic-ref", "--short", "HEAD")
    _git_cmd(repo, "checkout", "-q", default_branch)
    _write(repo, "src/feature.py", "VALUE = 10\n")
    _write(repo, "src/clean_main.py", "MAIN = 1\n")
    _git_cmd(repo, "add", "src/feature.py", "src/clean_main.py")
    _git_cmd(repo, "commit", "-qm", "main change")
    main_tip = _git_cmd(repo, "rev-parse", "HEAD")
    _git_cmd(repo, "update-ref", f"refs/remotes/origin/{default_branch}", main_tip)
    _git_cmd(repo, "checkout", "-q", feature_branch)
    merge_res = subprocess.run(
        ["git", "merge", "--no-commit", "--no-ff", f"origin/{default_branch}"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    assert merge_res.returncode != 0
    _write(repo, "src/feature.py", "VALUE = 11\n")
    _git_cmd(repo, "add", "src/feature.py")
    _git_cmd(repo, "commit", "-qm", "resolve default-branch conflict")
    conflict_merge_head = _git_cmd(repo, "rev-parse", "HEAD")
    assert _plan(repo, ctx.orca)["action"] != "held"

    # A non-conflicted code edit sneaked into a default-branch merge still fails.
    _git_cmd(repo, "reset", "--hard", accepted_head)
    subprocess.run(
        ["git", "merge", "--no-commit", "--no-ff", f"origin/{default_branch}"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    _write(repo, "src/feature.py", "VALUE = 11\n")
    _write(repo, "src/clean_main.py", "MAIN = 999\n")
    _git_cmd(repo, "add", "src/feature.py", "src/clean_main.py")
    _git_cmd(repo, "commit", "-qm", "merge with non-conflicted edit")
    assert conflict_merge_head != _git_cmd(repo, "rev-parse", "HEAD")
    sneaked = coordination._completed_verdict(
        ctx, state.load(repo, SLUG), ctx.driver.assignment, post_completion=True
    )
    assert sneaked.execution_failure is True


def test_closed_feature_post_close_repair_dispatches_independent_review_and_refuses_deliver(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    committed_close: coordination.WorkerCoordinator,
) -> None:
    """ADLC keep-list items 1 and 7 (AD-90): on a closed feature with an
    unreviewed non-inert post-close code commit, `orca plan` dispatches an
    independent `code-review` (excluding both the `close` producer and any
    distinct `--deliver` repair producer), `orca launch --deliver` refuses
    until that review completes, and `status: closed` stays intact."""
    from _coordination_double import _current_review_fixture
    from _coordination_double import _git as _git_cmd

    from adlc import execution, merge, verify, worker_observation

    ctx = committed_close
    # Accept the committed close with unfinished delivery (idle terminal).
    monkeypatch.setattr(
        coordination,
        "_writer_permission",
        lambda _ctx, _assign, *, wait=False: worker_observation.ExecutionEvidence(
            "completed", "test", "idle"
        ),
    )
    assert ctx.driver.assignment is not None
    ctx.driver.assignment.accepted = True
    ctx.driver.assignment.delivery_result = {"status": "unfinished", "remaining": "merge"}
    # Record a distinct delivery repair producer (`codex` / `openai`) alongside
    # `close` (`claude-code` / `anthropic`) to verify provider independence.
    coordination._record_delivery_producer(ctx.driver, "codex", "gpt-6.1-sol")
    ctx.driver.save(ctx.state_path)

    # Make a non-inert post-close code repair commit on the feature branch.
    _write(repo, "src/post_close_fix.py", "FIXED = True\n")
    _git_cmd(repo, "add", "src/post_close_fix.py")
    _git_cmd(repo, "commit", "-qm", "fix(demo): post-close delivery repair")

    planned = coordination.next_assignment(repo, SLUG, context=ctx)
    assert planned["action"] == "start", planned
    assert planned["stage"] == "code-review"
    assert planned["worker"] == "critic"
    assert planned["tool"] not in ("claude-code", "codex")

    # `--deliver` refuses while post-close `code-review` is owed.
    refused = coordination.launch(
        repo, SLUG, orca=ctx.orca, context=ctx, deliver=True
    )
    assert refused["action"] == "held"
    assert ctx.driver.assignment.phases != [coordination.DELIVERY]

    # Control step (refusal proof): complete the independent post-close
    # `code-review` on `antigravity` (`google`) while preserving `status: closed`,
    # then verify `orca launch --deliver` succeeds and saves the delivery assignment.
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("ADLC_LAUNCH_TOOL", "antigravity")
    monkeypatch.setenv("ADLC_LAUNCH_MODEL", "gemini-4-neon")
    monkeypatch.setenv("ADLC_LAUNCH_EFFORT", "high")
    assert _adlc(repo, "begin", "next", SLUG, "--tool", "antigravity") == 0
    ws_run = state.load(repo, SLUG)
    run_row = next(r for r in ws_run.state["execution"] if r.get("kind") == "run")
    review_phases = list(run_row.get("phases") or [])
    review_path = f"docs/features/{SLUG}/code-review-post-close.md"
    _write(
        repo,
        review_path,
        _current_review_fixture(
            repo,
            review_path,
            "# code-review review — demo\n\n## Findings\n\n## Verdict\n\nship.\n\n"
            "## Simplicity result\n\nResult: pass\n\n- Clear checks: all.\n\n"
            "## Confirmed finding decisions\n\n| Finding | Decision | Decided by |\n"
            "| --- | --- | --- |\n",
        ),
    )
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "ship",
            "--notes",
            "post-close repair reviewed",
            "--tool",
            "antigravity",
            "--phases",
            ",".join(review_phases),
            "--review",
            review_path,
        )
        == 0
    )
    assert _adlc(repo, "commit", SLUG, "--message", f"code-review({SLUG}): post-close") == 0

    ws_after = state.load(repo, SLUG)
    assert ws_after.state["status"] == "closed"
    assert ws_after.state["stage"] == "close"
    assert execution.close_entry(ws_after.state) is not None
    assert control.validate_all(repo, slug=SLUG) == []
    assert merge.post_close_review_next(ws_after).stage == ""

    monkeypatch.setattr(
        merge,
        "observe",
        lambda _ws: merge.Prepared(
            source_ref=SLUG,
            source=state.head(repo),
            destination="origin",
            target_ref="main",
            target=state.head(repo),
            remaining=("merge", "push-main"),
        ),
    )
    monkeypatch.setattr(
        verify,
        "delivery_inputs",
        lambda _ws: [],
    )
    delivered_launch = coordination.launch(
        repo, SLUG, orca=ctx.orca, context=ctx, deliver=True
    )
    assert delivered_launch["action"] == "await", delivered_launch
    assert ctx.driver.assignment is not None
    assert ctx.driver.assignment.phases == [coordination.DELIVERY]


def test_dropping_second_repair_after_completed_first_repair_does_not_wedge_orca_plan(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 2, 5, and 7 (AD-90, F3): dropping an unaccepted
    second post-acceptance repair after a first repair completed `done` and
    moved `HEAD` clears the dropped repair without restoring the stale
    pre-repair assignment, preserves both settlements, and leaves `orca plan`
    runnable with no `execution_failure`."""
    from _coordination_double import _git as _git_cmd

    from adlc import worker_observation

    ctx, accepted_head = _prepare_accepted_stage(repo, stage="implement")
    orig_dispatch = ctx.driver.assignment.dispatch_id
    monkeypatch.setattr(orca_cli, "Orca", lambda *_a, **_k: ctx.orca)
    monkeypatch.setattr(
        coordination,
        "_writer_permission",
        lambda _ctx, _assign, *, wait=False: worker_observation.ExecutionEvidence(
            "completed", "test", "idle"
        ),
    )
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)

    # 1. Launch, complete, commit, and accept repair 1.
    launched_1 = coordination.launch(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        repair=True,
        reason="first post-acceptance fix",
    )
    assert launched_1["action"] == "await", launched_1
    r1 = ctx.driver.assignment
    assert r1 is not None and coordination._is_repair(r1)
    r1_dispatch = r1.dispatch_id
    r1_term = r1.terminal
    r1.native_session = "sess_r1"
    ctx.driver.save(ctx.state_path)

    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", r1_term)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess_r1")
    assert _adlc(repo, "begin", "implement", SLUG, "--repair", "--tool", "claude-code") == 0
    _write(repo, "src/feature.py", "VALUE = 2\n")
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "done",
            "--notes",
            "completed repair 1",
            "--tool",
            "claude-code",
            "--document",
            f"operator_note=docs/features/{SLUG}/operator-note.md",
        )
        == 0
    )
    assert (
        _adlc(
            repo,
            "commit",
            SLUG,
            "--message",
            "implement(demo): repair 1",
            "--paths",
            "src/feature.py",
        )
        == 0
    )
    r1_head = _git_cmd(repo, "rev-parse", "HEAD")
    assert r1_head != accepted_head
    _worker_gone(ctx, r1_dispatch, r1_term)
    ctx.orca.live.discard(r1_dispatch)
    ctx.orca.inbox.append(_done(r1_dispatch, f"commit: {r1_head}"))
    with monkeypatch.context() as caller:
        _as_coordinator(caller, ctx.orca)
        accepted_r1 = coordination.after_wake(repo, SLUG, orca=ctx.orca)
    assert accepted_r1["verdict"]["accepted"] is True
    assert not accepted_r1["verdict"].get("execution_failure")

    # 2. Launch a second post-acceptance repair, prove it exited, and drop it.
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    launched_2 = coordination.launch(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        repair=True,
        reason="second post-acceptance fix",
    )
    assert launched_2["action"] == "await", launched_2
    r2 = ctx.driver.assignment
    assert r2 is not None and coordination._is_repair(r2)
    _worker_gone(ctx, r2.dispatch_id, r2.terminal)
    ctx.orca.live.discard(r2.dispatch_id)

    dropped = coordination.drop_assignment(repo, SLUG, orca=ctx.orca)
    assert dropped == {"dropped": True}

    saved = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    assert saved.assignment is not None
    assert saved.assignment.dispatch_id == r1_dispatch
    assert saved.assignment.settlement.get("accepted_commit") == r1_head
    assert "prior_assignment" not in saved.assignment.settlement
    assert orig_dispatch in saved.settlements
    assert r1_dispatch in saved.settlements

    # 3. `orca plan` remains runnable and dispatches `code-review` with no failure.
    ctx.driver = saved
    planned = coordination.next_assignment(repo, SLUG, context=ctx)
    assert planned["action"] == "start", planned
    assert planned["stage"] == "code-review"
    assert not planned.get("execution_failure")

    # 4. Even if a persisted second repair carries the stale pre-repair
    # `implement` assignment in `prior_assignment`, dropping it clears the
    # assignment instead of restoring the stale baseline and never wedges plan.
    launched_3 = coordination.launch(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        repair=True,
        reason="third post-acceptance fix",
    )
    assert launched_3["action"] == "await", launched_3
    r3 = ctx.driver.assignment
    assert r3 is not None and coordination._is_repair(r3)
    r3.settlement["prior_assignment"] = {
        "stage": "implement",
        "phases": ["ph1-first"],
        "dispatch_id": orig_dispatch,
        "record_position": 3,
        "accepted": True,
        "settlement": {"accepted_commit": accepted_head},
    }
    ctx.driver.save(ctx.state_path)
    _worker_gone(ctx, r3.dispatch_id, r3.terminal)
    ctx.orca.live.discard(r3.dispatch_id)

    assert coordination.drop_assignment(repo, SLUG, orca=ctx.orca) == {"dropped": True}
    saved_after_stale = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    assert saved_after_stale.assignment is None
    ctx.driver = saved_after_stale
    planned_after_stale = coordination.next_assignment(repo, SLUG, context=ctx)
    assert planned_after_stale["action"] == "start", planned_after_stale
    assert planned_after_stale["stage"] == "code-review"
    assert not planned_after_stale.get("execution_failure")


def test_second_post_close_repair_after_accepted_post_close_review_dispatches_review(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    committed_close: coordination.WorkerCoordinator,
) -> None:
    """ADLC keep-list items 1 and 7 (AD-90, F4): a second post-close code
    repair after an accepted post-close `code-review` or `resolve` assignment
    dispatches `code-review` via `orca plan` instead of holding with
    `execution_failure`, while a raw non-ADLC workspace edit with no post-close
    code repair still fails `_completed_verdict`."""
    from _coordination_double import _current_review_fixture
    from _coordination_double import _git as _git_cmd

    from adlc import merge, worker_observation

    ctx = committed_close
    monkeypatch.setattr(
        coordination,
        "_writer_permission",
        lambda _ctx, _assign, *, wait=False: worker_observation.ExecutionEvidence(
            "completed", "test", "idle"
        ),
    )

    # 1. First post-close code repair + completed independent post-close review.
    _write(repo, "src/post_close_first.py", "V = 1\n")
    _git_cmd(repo, "add", "src/post_close_first.py")
    _git_cmd(repo, "commit", "-qm", "fix(demo): post-close repair 1")

    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("ADLC_LAUNCH_TOOL", "antigravity")
    monkeypatch.setenv("ADLC_LAUNCH_MODEL", "gemini-4-neon")
    monkeypatch.setenv("ADLC_LAUNCH_EFFORT", "high")
    ws_before = state.load(repo, SLUG)
    close_seq = int(ws_before.state["history"][-1]["seq"])
    assert _adlc(repo, "begin", "next", SLUG, "--tool", "antigravity") == 0
    ws_run = state.load(repo, SLUG)
    run_row = next(r for r in ws_run.state["execution"] if r.get("kind") == "run")
    phases = list(run_row.get("phases") or [])
    review_path = f"docs/features/{SLUG}/code-review-post-close-1.md"
    _write(
        repo,
        review_path,
        _current_review_fixture(
            repo,
            review_path,
            "# code-review review — demo\n\n## Findings\n\n## Verdict\n\nship.\n\n"
            "## Simplicity result\n\nResult: pass\n\n- Clear checks: all.\n\n"
            "## Confirmed finding decisions\n\n| Finding | Decision | Decided by |\n"
            "| --- | --- | --- |\n",
        ),
    )
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "ship",
            "--notes",
            "post-close repair 1 reviewed",
            "--tool",
            "antigravity",
            "--phases",
            ",".join(phases),
            "--review",
            review_path,
        )
        == 0
    )
    assert _adlc(repo, "commit", SLUG, "--message", f"code-review({SLUG}): post-close 1") == 0
    cr1_head = _git_cmd(repo, "rev-parse", "HEAD")

    # Record accepted post-close `code-review` assignment in `.driver.json`.
    ctx.driver.assignment = coordination.Assignment(
        stage="code-review",
        kind="critic",
        phases=phases,
        tool="antigravity",
        model="gemini-4-neon",
        effort="high",
        record_position=close_seq,
        head=cr1_head,
        accepted=True,
        settlement={
            "acceptance_basis": "completion-evidence",
            "dispatch_id": "ctx_cr1",
            "accepted_commit": cr1_head,
            "accounted": True,
        },
    )
    ctx.driver.save(ctx.state_path)

    # Refusal proof: a raw non-ADLC edit to a workspace file with no post-close
    # code repair still triggers `execution_failure` on the accepted review.
    timeline_path = f"docs/features/{SLUG}/timeline.md"
    _write(repo, timeline_path, "# edited outside ADLC\n")
    _git_cmd(repo, "commit", "-qam", "raw workspace edit")
    raw_verdict = coordination._completed_verdict(
        ctx, state.load(repo, SLUG), ctx.driver.assignment, post_completion=False
    )
    assert raw_verdict.execution_failure is True
    _git_cmd(repo, "reset", "--hard", cr1_head)

    # 2. Second post-close code repair after the accepted post-close `code-review`.
    _write(repo, "src/post_close_second.py", "V = 2\n")
    _git_cmd(repo, "add", "src/post_close_second.py")
    _git_cmd(repo, "commit", "-qm", "fix(demo): post-close repair 2")

    assert merge.post_close_review_next(state.load(repo, SLUG)).stage == "code-review"
    planned_after_cr = coordination.next_assignment(repo, SLUG, context=ctx)
    assert planned_after_cr["action"] == "start", planned_after_cr
    assert planned_after_cr["stage"] == "code-review"
    assert planned_after_cr["worker"] == "critic"
    assert not planned_after_cr.get("execution_failure")

    # 3. Same check when the accepted post-close assignment is `resolve`.
    ctx.driver.assignment = coordination.Assignment(
        stage="resolve",
        reviews=[review_path],
        tool="claude-code",
        model="claude-opus-5-5",
        effort="xhigh",
        record_position=close_seq + 1,
        head=cr1_head,
        accepted=True,
        settlement={
            "acceptance_basis": "message",
            "dispatch_id": "ctx_res1",
            "accepted_commit": cr1_head,
            "accounted": True,
        },
    )
    ctx.driver.save(ctx.state_path)
    planned_after_resolve = coordination.next_assignment(repo, SLUG, context=ctx)
    assert planned_after_resolve["action"] == "start", planned_after_resolve
    assert planned_after_resolve["stage"] == "code-review"
    assert not planned_after_resolve.get("execution_failure")


@pytest.mark.parametrize("via_drop", [False, True])
def test_ad593_recovery_preserves_question_and_replaces_an_unfinished_repair_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch, via_drop: bool
) -> None:
    """ADLC keep-list items 2 and 5 (AD-593): after all plan phases are
    completed, a post-acceptance repair worker that opened a bound unanswered
    question and exited recovers as an unfinished repair presenter rather than
    filtering `["repair"]` out against ordinary plan phases."""
    ctx, _accepted_head = _prepare_accepted_stage(repo, stage="code-review")
    monkeypatch.setattr(orca_cli, "Orca", lambda: ctx.orca)
    monkeypatch.setattr(
        worker_observation,
        "assessment",
        lambda *_a, **_kw: worker_observation.ExecutionEvidence(
            "completed", "hooks", "turn ended"
        ),
    )
    launched = coordination.launch(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        repair=True,
        reason="fix post-acceptance edge case",
    )
    assert launched["action"] == "await", launched
    old = ctx.driver.assignment
    assert old is not None and coordination._is_repair(old)
    prior = dict(old.settlement["prior_assignment"])

    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", old.terminal)
    assert (
        _adlc(repo, "begin", "implement", SLUG, "--repair", "--tool", old.tool) == 0
    )
    assert (
        _adlc(
            repo,
            "question",
            "add",
            SLUG,
            "Keep backward-compatible flag?",
            "--class",
            "product",
            "--default",
            "Keep it",
        )
        == 0
    )
    _shows_question(repo, old.terminal, ctx.orca)
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    old = ctx.driver.assignment
    assert old is not None and old.run_seq
    question_ids = list(old.decision["question_ids"])
    assert len(question_ids) == 1

    # Live worker keeps its terminal and pending question.
    ctx.orca.shown[old.dispatch_id] = orca_cli.Dispatch(
        old.dispatch_id,
        task_id=old.task_id,
        terminal=old.terminal,
        state="failed",
        liveness="live",
        host_liveness="live",
    )
    assert not coordination.drop_assignment(repo, SLUG, orca=ctx.orca)["dropped"]
    assert coordination.next_assignment(repo, SLUG, context=ctx)["action"] == "await"

    # Once Orca proves the question-owning repair worker exited, recovery keeps
    # the repair target, its prior assignment, and the unanswered question.
    ctx.orca.shown[old.dispatch_id] = replace(
        ctx.orca.shown[old.dispatch_id], liveness="exited", host_liveness="exited"
    )
    if via_drop:
        assert coordination.drop_assignment(repo, SLUG, orca=ctx.orca) == {
            "dropped": True
        }
        assert lifecycle.open_run(state.load(repo, SLUG).state) is not None
        ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))

    planned = coordination.next_assignment(repo, SLUG, context=ctx)
    assert planned["action"] == "start", planned
    assert planned["recovery"] is True
    assert planned["stage"] == "implement"
    assert planned["phases"] == [coordination.REPAIR]
    assert planned["repair"] is True

    resumed = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert resumed["action"] == "await", resumed
    new = ctx.driver.assignment
    assert new is not None and coordination._is_repair(new)
    assert new.dispatch_id != old.dispatch_id
    assert new.terminal != old.terminal
    assert new.settlement["prior_assignment"] == prior
    assert new.settlement["repair_reason"] == "fix post-acceptance edge case"
    assert {"head", "dirt", "record_position"}.isdisjoint(
        ctx.driver.interrupted_assignment
    )

    # Before the preserved question is answered, `begin --repair` refuses without mutating state.
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", new.terminal)
    before_bytes = state.load(repo, SLUG).path.read_bytes()
    assert (
        _adlc(repo, "begin", "implement", SLUG, "--repair", "--tool", new.tool) == 1
    )
    assert state.load(repo, SLUG).path.read_bytes() == before_bytes

    assert (
        _adlc(
            repo,
            "question",
            "answer",
            SLUG,
            question_ids[0],
            "--decision",
            "Keep it",
            "--by",
            "user",
            "--default-accepted",
            "true",
        )
        == 0
    )
    monkeypatch.setenv("ADLC_LAUNCH_TOOL", new.tool)
    monkeypatch.setenv("ADLC_LAUNCH_MODEL", new.model)
    monkeypatch.setenv("ADLC_LAUNCH_EFFORT", new.effort)
    assert (
        _adlc(repo, "begin", "implement", SLUG, "--repair", "--tool", new.tool) == 0
    )
    record = state.load(repo, SLUG).state
    assert execution.problems(record) == []
    run = lifecycle.open_run(record)
    assert run is not None and run["seq"] != old.run_seq
    assert run.get("repair") is True
    assert "phases" not in run
    assert run.get("replaces") == old.run_seq


def test_ad607_usage_limit_switch_restarts_multi_phase_implement_and_preserves_mismatched_assignment(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 5 (AD-607): when a multi-phase `implement` assignment
    stops at its usage limit during its first single-phase run, the switch
    abandons that phase run and restarts the remaining phases on an eligible
    installed build harness; when a foreign open run disagrees with the stopped
    assignment, the refusal leaves `saved.assignment` intact."""
    import _coordination_double
    from _coordination_double import _plan_worker, _review_worker
    from test_adlc_quota import _reading

    from adlc import stage_selection

    two_phase_plan = _coordination_double.PLAN + _coordination_double.PLAN.removeprefix(
        "# Plan — demo\n\n"
    ).replace("ph1-first — First", "ph2-second — Second")
    monkeypatch.setattr(_coordination_double, "PLAN", two_phase_plan)
    readings = [_reading(claude=10, codex=20, gemini=30)]
    monkeypatch.setattr(quota, "read", lambda: readings[-1])
    monkeypatch.setattr(
        stage_selection,
        "which",
        lambda cmd: f"/fixture/bin/{cmd}" if cmd in ("claude", "agy") else None,
    )
    ctx = launched_context(repo)
    ws = state.load(repo, SLUG)
    ws.state["workflow"] = {"reviews": "reviewed", "stops": "start-and-end"}
    state.save(ws)
    _plan_worker(repo)(ctx.orca)
    _review_worker(repo)(ctx.orca)

    launched = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert launched["action"] == "await", launched
    assigned = ctx.driver.assignment
    assert assigned is not None and assigned.stage == "implement"
    assert len(assigned.phases) >= 2
    assert assigned.tool == "claude-code"

    first_phase = assigned.phases[0]
    assert (
        _adlc(
            repo,
            "begin",
            "implement",
            SLUG,
            "--target",
            first_phase,
            "--tool",
            "claude-code",
        )
        == 0
    )
    ctx.orca.screens[assigned.terminal] = [LIMIT_LINES["claude-code"]]
    readings.append(_reading(claude=99, codex=10, gemini=30))

    # Refusal proof: a mismatched open run refuses without wiping `saved.assignment`.
    ws = state.load(repo, SLUG)
    open_run = lifecycle.open_run(ws.state)
    assert open_run is not None and open_run["phases"] == [first_phase]
    open_run["tool"] = "codex"
    ws.path.write_text(yaml.safe_dump(ws.state), encoding="utf-8")
    ctx = _next_command(ctx)
    refused = coordination.switch_after_usage_limit(
        repo, SLUG, orca=ctx.orca, context=ctx
    )
    assert refused["action"] == "held", refused
    assert (
        coordination.DriverState.load(ctx.state_path, SLUG, str(repo)).assignment
        is not None
    )

    # Control step: restore the matching single-phase open run; switch succeeds
    # and skips uninstalled `codex` (AD-608) in favor of installed `antigravity`.
    open_run["tool"] = "claude-code"
    ws.path.write_text(yaml.safe_dump(ws.state), encoding="utf-8")
    ctx = _next_command(ctx)
    switched = coordination.switch_after_usage_limit(
        repo, SLUG, orca=ctx.orca, context=ctx
    )
    assert switched["action"] == "await", switched
    replacement = ctx.driver.assignment
    assert replacement is not None
    assert replacement.stage == "implement"
    assert replacement.phases == assigned.phases
    assert replacement.tool == "antigravity"
    assert lifecycle.open_run(state.load(repo, SLUG).state) is None


def test_ad609_headless_critic_scrubs_parent_coordinator_session_variables(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 2 (AD-609): a headless critic spawned from a
    coordinator whose environment carries native session IDs must not inherit
    the coordinator's session variables or record the coordinator's measured
    session effort."""
    import sys
    import time
    from urllib.parse import quote

    from _coordination_double import _plan_worker

    from adlc import runtime_identity

    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = context(repo)
    ws = state.load(repo, SLUG)
    ws.state["workflow"] = {"reviews": "planned", "stops": "no-stops"}
    ws.state.setdefault("runners", {})["review"] = ["grok"]
    state.save(ws)
    _plan_worker(repo)(ctx.orca)

    coord_uuid = "11111111-2222-4333-8444-555555555555"
    critic_uuid = "66666666-7777-4888-8999-aaaaaaaaaaaa"
    grok_home = tmp_path / "grok-home"
    sessions_dir = grok_home / "sessions" / quote(str(repo.resolve()), safe="")
    for sid, effort in ((coord_uuid, "high"), (critic_uuid, "low")):
        sdir = sessions_dir / sid
        sdir.mkdir(parents=True)
        (sdir / "summary.json").write_text(
            json.dumps(
                {
                    "git_root_dir": str(repo.resolve()),
                    "current_model_id": "grok-4.7",
                    "reasoning_effort": effort,
                }
            ),
            encoding="utf-8",
        )
    active_file = grok_home / "active_sessions.json"
    active_file.write_text(
        json.dumps(
            [{"session_id": coord_uuid, "pid": os.getpid(), "cwd": str(repo.resolve())}]
        ),
        encoding="utf-8",
    )

    out_file = tmp_path / "critic-env.json"
    script = (
        "import json, os, sys; "
        "from pathlib import Path; "
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r}); "
        "from adlc import runtime_identity; "
        f"repo_path = Path({str(repo.resolve())!r}); "
        f"active_path = Path({str(active_file)!r}); "
        "res_launch = runtime_identity.resolve(repo_path, 'grok'); "
        "entries = json.loads(active_path.read_text(encoding='utf-8')); "
        f"entries.append({{'session_id': {critic_uuid!r}, 'pid': os.getpid(), 'cwd': str(repo_path)}}); "
        "active_path.write_text(json.dumps(entries), encoding='utf-8'); "
        "res_measured = runtime_identity.resolve(repo_path, 'grok'); "
        f"Path({str(out_file)!r}).write_text(json.dumps({{"
        "'present': [k for k in ('CLAUDE_CODE_SESSION_ID', 'CLAUDE_EFFORT', 'CODEX_THREAD_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'ADLC_GROK_SESSION_ID') if k in os.environ], "
        "'launch': [res_launch.identity.model, res_launch.identity.effort, res_launch.source], "
        "'measured': [res_measured.identity.model, res_measured.identity.effort, res_measured.source]"
        "}), encoding='utf-8')"
    )
    ctx.environ = {
        **os.environ,
        "GROK_HOME": str(grok_home),
        "CLAUDE_CODE_SESSION_ID": "22222222-2222-4222-8222-222222222222",
        "CLAUDE_EFFORT": "medium",
        "CODEX_THREAD_ID": "33333333-3333-4333-8333-333333333333",
        "ANTIGRAVITY_CONVERSATION_ID": "44444444-4444-4444-8444-444444444444",
        runtime_identity.GROK_SESSION: coord_uuid,
    }
    ctx.policy.harnesses["grok"] = replace(
        ctx.policy.harnesses["grok"],
        command=sys.executable,
        headless=("-u", "-c", script),
    )
    launched = coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)
    assert launched["action"] == "await", launched

    deadline = time.monotonic() + 10
    while not out_file.is_file():
        if time.monotonic() >= deadline:
            pytest.fail("headless critic child did not write environment report")
        time.sleep(0.02)
    observed = json.loads(out_file.read_text(encoding="utf-8"))
    assert observed["present"] == []
    assert observed["launch"] == [
        "grok-4.7",
        ctx.driver.assignment.effort,
        "launch",
    ]
    assert observed["measured"] == ["grok-4.7", "low", "measured"]
