"""Author ownership and permitted provider launches for LT-973.

These cases protect committed records and unintended provider calls.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from test_adlc_coordination import StartOrca, _limited_worker, start_fixture

from adlc import control, coordination, orca_cli, policy, stage_selection, state


def test_lt973_completion_requires_the_assigned_terminal(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2: another terminal cannot claim the author's completion."""
    from _coordination_double import SLUG, _adlc, _git, _plan_worker
    from test_adlc_coordination import _bound_report, context

    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = context(repo)
    ctx.orca.last_dispatch = "ctx_plan"
    assignment = coordination.Assignment(
        stage="plan",
        tool="antigravity",
        terminal="term_plan",
        dispatch_id="ctx_plan",
        head=state.head(repo),
        dirt=ctx.dirt(),
        record_position=coordination._record_position(state.load(repo, SLUG).state),
    )
    ctx.driver.assignment = assignment
    ctx.orca.dispatches["ctx_plan"] = orca_cli.Dispatch(
        "ctx_plan", terminal="term_plan", liveness="exited"
    )
    ctx.driver.save(ctx.state_path)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_other")
    report = _plan_worker(repo, tool="antigravity")(ctx.orca).messages[0]
    ws = state.load(repo, SLUG)
    assert coordination.completion_trailers(ws) == ()
    report = _bound_report(ctx, replace(report, body="commit: HEAD"))
    refused = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=report,
        read_delivery=False,
    )
    assert not refused.accepted
    assert ctx.driver.assignment is not None
    assert not ctx.driver.assignment.accepted
    _git(repo, "reset", "--soft", assignment.head)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assignment.terminal)
    assert _adlc(repo, "commit", SLUG, "--message", "plan(demo): planned") == 0
    accepted = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(ctx, report),
        read_delivery=False,
    )
    assert accepted.accepted, accepted.reasons
    assert ctx.driver.authors["plan"]["session"] == assignment.terminal


@pytest.mark.parametrize("waiting", [True, False])
def test_lt973_reset_preserves_a_native_operator_wait(
    repo: Path, monkeypatch: pytest.MonkeyPatch, waiting: bool
) -> None:
    """Keep-list 5: a reset must preserve an author that awaits an answer."""
    from test_adlc_reset import Clock, _approved, _calls, _plan_attempt, _reset

    clock = Clock()
    monkeypatch.setattr(state, "now", clock)
    ctx = _approved(repo, clock)
    ws = state.load(repo, "demo")
    control.set_runners(ws, state.now(), build="antigravity")
    state.save(ws)
    old = _plan_attempt(repo, monkeypatch, ctx)
    shown = ctx.orca.worker_show(old.dispatch_id)
    ctx.orca.shown[old.dispatch_id] = replace(
        shown,
        receipt={
            **shown.receipt,
            "observation": {
                "agentWait": {"kind": "question"} if waiting else None,
            },
        },
    )
    before = state.load(repo, "demo").state
    result = _reset(repo, ctx, clock, "the author stopped answering")
    if waiting:
        assert result["action"] == "held"
        entry = coordination._shown_question(ctx, old)
        assert entry and not entry.get("unknown")
        assert not _calls(ctx, "worker_stop")
        assert state.load(repo, "demo").state == before
    else:
        assert result["action"] == "await"
        assert ("worker_stop", old.dispatch_id) in ctx.orca.calls


@pytest.mark.parametrize("unavailable", ["field", "dispatch", "read", "client"])
def test_lt973_unknown_native_wait_releases_after_terminal_closure(
    repo: Path, monkeypatch: pytest.MonkeyPatch, unavailable: str
) -> None:
    """Keep-list 5: unavailable wait evidence preserves work and permits recovery."""
    from test_adlc_coordination import context

    from adlc import worker_observation

    monkeypatch.setattr(worker_observation, "_processes", lambda: {})
    ctx = context(repo)
    client = ctx.orca
    assignment = coordination.Assignment(
        stage="plan", tool="antigravity", terminal="term_author", dispatch_id="dispatch"
    )
    ctx.driver.assignment = assignment
    ctx.driver.save(ctx.state_path)
    client.terminals[assignment.terminal] = orca_cli.Terminal(assignment.terminal)
    shown = orca_cli.Dispatch(
        "other" if unavailable == "dispatch" else "dispatch",
        terminal=assignment.terminal,
        receipt={"observation": {}},
    )
    client.shown[assignment.dispatch_id] = shown
    if unavailable == "read":
        client.fail_show[assignment.dispatch_id] = orca_cli.OrcaError(
            ("worker-show",), exit_code=1, code="unavailable"
        )
    if unavailable == "client":
        ctx.orca = None
    pending = coordination._shown_question(ctx, assignment)
    assert pending and pending["unknown"]
    assert coordination._operator_wait(ctx, assignment)
    planned = coordination.next_assignment(repo, "demo", context=ctx)
    assert planned["action"] == "held" and planned["reason"] == pending["reason"]
    refused, _receipt = coordination._stop_attempt(ctx, assignment)
    assert refused and not any(c[0] == "worker_stop" for c in client.calls)
    assignment.accepted = True
    assert coordination._shown_question(ctx, assignment) is None
    assignment.accepted = False
    ctx.orca = client
    client.terminals.clear()
    assert coordination._shown_question(ctx, assignment) is None
    refused, receipt = coordination._stop_attempt(ctx, assignment)
    assert not refused and receipt.get("closed_terminal") == assignment.terminal
    client.terminals[assignment.terminal] = orca_cli.Terminal(assignment.terminal)
    client.fail_show.clear()
    client.shown[assignment.dispatch_id] = replace(
        shown, state="settled", liveness="exited"
    )
    assert coordination._shown_question(ctx, assignment) is None


@pytest.mark.parametrize("build", [None, "antigravity"])
def test_lt973_only_an_explicit_start_selects_a_gemini_author(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, build: str | None
) -> None:
    """Keep-list 3: explicit permission must not enable automatic Gemini calls."""
    fake = StartOrca(tmp_path)
    for tool in ("codex", "claude-code"):
        record = fake.path / f"docs/features/earlier-{tool}/adlc.yml"
        record.parent.mkdir(parents=True)
        record.write_text(
            json.dumps(
                {
                    "slug": f"earlier-{tool}",
                    "created": "2026-12-01T12:00:00Z",
                    "runners": {"build": tool},
                }
            )
        )
    monkeypatch.setattr(
        coordination,
        "_coordinator",
        lambda *args, **kwargs: {"action": "found", "terminal": "term_coordinator"},
    )
    code, _output = start_fixture(
        fake, title="Small correction", description="Correct one parser", build=build
    )
    assert code == 0
    saved = coordination.DriverState.load(
        fake.path / "docs/features/new-thing/.driver.json", "new-thing", str(fake.path)
    )
    selected = saved.start["build"]
    assert selected == "antigravity" if build else selected in ("codex", "claude-code")


def test_lt973_explicit_author_survives_exhausted_rotation(repo: Path) -> None:
    """Keep-list 3: another pool's exclusions cannot authorize a substitute."""
    ws = state.load(repo, "demo")
    ws.state["runners"] = {"excluded": ["codex", "claude-code"]}
    table = policy.load(repo)
    assert stage_selection.select_stage(table, ws.state, "implement") is None
    control.set_runners(ws, state.now(), build="antigravity")
    state.save(ws)
    reloaded = state.load(repo, "demo")
    table = policy.load(repo)
    selected = stage_selection.select_stage(table, reloaded.state, "implement")
    assert selected is not None and selected.tool == "antigravity"
    # The explicit feature does not become an automatic author candidate.
    automatic, _counts = coordination.choose_start_build(repo, "next-feature", table)
    assert automatic in ("codex", "claude-code")


@pytest.mark.parametrize("codex_excluded", [False, True])
def test_lt973_claude_quota_preserves_an_explicit_antigravity_build(
    repo: Path, codex_excluded: bool
) -> None:
    """Keep-list 3: an exhausted model override grants no different build."""
    ctx, _old = _limited_worker(repo)
    ws = state.load(repo, "demo")
    control.set_runners(
        ws,
        state.now(),
        build="antigravity",
        plan_model="claude-opus-5-5",
        plan_effort="medium",
    )
    if codex_excluded:
        ws.state["runners"]["excluded"] = ["codex"]
    state.save(ws)
    ctx.driver.start.update(build="antigravity", build_source="explicit --build")
    ctx.driver.save(ctx.state_path)
    answer = coordination.switch_after_usage_limit(
        repo, "demo", orca=ctx.orca, context=ctx
    )
    assert answer["action"] == "await"
    assert state.load(repo, "demo").state["runners"]["build"] == "antigravity"
    assert ctx.driver.start["build"] == "antigravity"
    assert ctx.driver.start["build_source"] == "explicit --build"
    assert (
        ctx.driver.assignment is not None
        and ctx.driver.assignment.tool == "antigravity"
    )


def _antigravity_close_context(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> coordination.WorkerCoordinator:
    from test_adlc_coordination import context

    from adlc import merge

    ctx = context(repo)
    ctx.orca.last_dispatch = "ctx_close"
    ctx.driver.assignment = coordination.Assignment(
        stage="close",
        tool="antigravity",
        terminal="term_close",
        task_id="task_close",
        dispatch_id="ctx_close",
        head=state.head(repo),
        record_position=coordination._record_position(state.load(repo, "demo").state),
        dirt=ctx.dirt(),
    )
    ctx.orca.dispatches["ctx_close"] = orca_cli.Dispatch(
        "ctx_close",
        state="settled",
        liveness="exited",
        terminal="term_close",
        task_id="task_close",
    )
    ctx.orca.shown["ctx_close"] = ctx.orca.dispatches["ctx_close"]
    ctx.orca.delivered = True
    ctx.driver.save(ctx.state_path)
    monkeypatch.setattr(merge, "observe", ctx.orca.observe)
    monkeypatch.setattr(merge, "verified_merge", ctx.orca.verified_merge)
    return ctx


def _write_antigravity_close_record(repo: Path) -> int:
    from _coordination_double import SLUG, _write

    ws = state.load(repo, SLUG)
    seq = state.next_seq(ws.state)
    ws.state.update(status="closed", stage="close", execution=[])
    ws.state["history"].append(
        {
            **ws.state["history"][0],
            "seq": seq,
            "stage": "close",
            "tool": "antigravity",
            "verdict": "closed",
        }
    )
    ws.state["history"][-1].pop("workflow_calculation", None)
    report = f"docs/features/{SLUG}/retrospective.md"
    ws.state["documents"]["retrospective"] = report
    _write(
        repo,
        report,
        "# Retrospective\n\n## Summary\n\nClosed.\n\n## Problems\n\nNone.\n\n"
        "## Follow-ups\n\nNone.\n\n## What happened\n\nClosed.\n\n## Measures\n\nUnavailable.\n",
    )
    state.save(ws)
    return seq


def _deliver_feature_to_default_branch(
    repo: Path,
    *,
    main_file: str = "docs/unrelated-main.md",
    advance_after_merge: bool = True,
) -> tuple[str, str, str]:
    """Advance the default branch, merge it into the feature, add a merge-candidate
    verification commit, and merge the feature into the default branch (`--no-ff`)
    with `origin/<default>` updated."""
    from _coordination_double import SLUG, _git, _write

    from adlc import commit, workspace

    default = workspace.default_branch_head(repo)
    assert default is not None
    branch, _ = default
    feature = _git(repo, "branch", "--show-current")

    _git(repo, "checkout", "-q", branch)
    _write(repo, main_file, "unrelated default-branch change\n")
    _git(repo, "add", "--", main_file)
    _git(repo, "commit", "-qm", "unrelated main change before delivery")
    pre_delivery_main = state.head(repo)

    _git(repo, "checkout", "-q", feature)
    _git(repo, "merge", "-q", "--no-ff", "--no-edit", branch)
    evidence = f"docs/features/{SLUG}/verification.yml"
    _write(repo, evidence, "runs: []\n")
    commit.commit_paths(
        repo,
        [evidence],
        f"verify({SLUG}): reach verification of the merge candidate",
        trailers=commit.feature_trailers(state.load(repo, SLUG), [evidence]),
    )
    candidate_head = state.head(repo)

    _git(repo, "checkout", "-q", branch)
    _git(repo, "merge", "-q", "--no-ff", "-m", f"Merge {feature}", feature)
    merge_commit = state.head(repo)
    if advance_after_merge:
        _write(repo, "docs/after-delivery.md", "later feature on main\n")
        _git(repo, "add", "--", "docs/after-delivery.md")
        _git(repo, "commit", "-qm", "subsequent main commit")
    _git(repo, "update-ref", f"refs/remotes/origin/{branch}", state.head(repo))
    _git(repo, "checkout", "-q", feature)
    assert state.head(repo) == candidate_head
    return pre_delivery_main, merge_commit, candidate_head


def test_lt1081_delivered_antigravity_close_retains_completion_proof_after_merge(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 7 (LT-1081 / community-sources-read-speed merge 6069cb45c):
    a delivered close whose commits are already reachable from `main` and
    `origin/main` retains its owned `ADLC-Completion` proof and excludes
    pre-delivery default-branch history."""
    from _coordination_double import SLUG, _adlc, _done
    from test_adlc_coordination import _bound_report

    ctx = _antigravity_close_context(repo, monkeypatch)
    assignment = ctx.driver.assignment
    assert assignment is not None
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assignment.terminal)
    _write_antigravity_close_record(repo)
    assert _adlc(repo, "commit", SLUG, "--message", "close(demo): close record") == 0
    close_commit = state.head(repo)

    _pre_main, _merge_commit, candidate_head = _deliver_feature_to_default_branch(repo)
    changed = coordination._changed_by_commit(repo, assignment.head, candidate_head)
    assert close_commit in changed
    assert candidate_head in changed
    assert all("docs/unrelated-main.md" not in paths for paths in changed.values())

    report = _bound_report(
        ctx, _done(assignment.dispatch_id, "commit: HEAD").messages[0]
    )
    verdict = coordination.verify_completion(
        repo, SLUG, orca=ctx.orca, context=ctx, report=report
    )
    assert verdict.accepted and not verdict.execution_failure, verdict.reasons
    assert ctx.driver.assignment is not None and ctx.driver.assignment.accepted
    assert ctx.driver.assignment.delivery_result.get("status") == "delivered"

    # Re-verifying the accepted delivered close exercises `_completed_verdict`.
    rechecked = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert rechecked.accepted and not rechecked.execution_failure, rechecked.reasons

    # Also verify `after_wake` accepts the same delivered close from an unaccepted state.
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_coordinator")
    ctx.driver.assignment.accepted = False
    ctx.driver.assignment.settlement = {}
    ctx.driver.assignment.delivery_result = {}
    ctx.driver.assignment.report = None
    ctx.driver.assignment.report_outcome = ""
    ctx.driver.save(ctx.state_path)
    ctx.orca.inbox.append(_done(assignment.dispatch_id, "commit: HEAD"))
    wake = coordination.after_wake(repo, SLUG, orca=ctx.orca)
    assert not wake.get("stopped_at"), wake
    assert wake["verdict"]["accepted"], wake
    assert wake["action"]["action"] == "done", wake


@pytest.mark.parametrize("field", ["terminal", "task", "dispatch", "entry", "session"])
def test_lt1081_delivered_antigravity_close_refuses_mismatched_proof(
    repo: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    """Keep-list 2 & 7 (LT-1081): preserving delivered close commits never
    weakens Task, Dispatch, terminal, session, or entry ownership. Control step
    proves the matching proof on the identical delivered topology is accepted."""
    from _coordination_double import SLUG, _done, _git
    from test_adlc_coordination import _bound_report

    from adlc import commit

    ctx = _antigravity_close_context(repo, monkeypatch)
    assignment = ctx.driver.assignment
    assert assignment is not None
    seq = _write_antigravity_close_record(repo)

    proof: dict[str, object] = {
        "entry": seq,
        "task": assignment.task_id,
        "dispatch": assignment.dispatch_id,
        "terminal": assignment.terminal,
        "session": assignment.terminal,
    }
    bad_proof = dict(proof)
    bad_proof[field] = seq + 99 if field == "entry" else f"wrong_{field}"
    ws_dir = f"docs/features/{SLUG}"
    trailers = (
        *commit.feature_trailers(state.load(repo, SLUG), [ws_dir]),
        f"{commit.COMPLETION_TRAILER}: {json.dumps(bad_proof)}",
    )
    commit.commit_paths(
        repo, [ws_dir], "close(demo): mismatched proof", trailers=trailers
    )
    pre_main, _merge_commit, _candidate = _deliver_feature_to_default_branch(
        repo, advance_after_merge=False
    )

    report = _bound_report(
        ctx, _done(assignment.dispatch_id, "commit: HEAD").messages[0]
    )
    refused = coordination.verify_completion(
        repo, SLUG, orca=ctx.orca, context=ctx, report=report
    )
    assert not refused.accepted
    assert ctx.driver.assignment is not None and not ctx.driver.assignment.accepted

    # Control step (Refusal proof): restore pre-delivery default branch and
    # commit the same delivered close with all ownership fields matching.
    from adlc import workspace

    default = workspace.default_branch_head(repo)
    assert default is not None
    branch, _ = default
    _git(repo, "branch", "-f", branch, pre_main)
    _git(repo, "update-ref", f"refs/remotes/origin/{branch}", pre_main)
    _git(repo, "reset", "--hard", assignment.head)
    _write_antigravity_close_record(repo)
    good_trailers = (
        *commit.feature_trailers(state.load(repo, SLUG), [ws_dir]),
        f"{commit.COMPLETION_TRAILER}: {json.dumps(proof)}",
    )
    commit.commit_paths(
        repo, [ws_dir], "close(demo): matching proof", trailers=good_trailers
    )
    _deliver_feature_to_default_branch(
        repo, main_file="docs/unrelated-main-2.md", advance_after_merge=False
    )
    ctx.driver.assignment.report = None
    ctx.driver.assignment.report_outcome = ""
    ctx.driver.save(ctx.state_path)
    accepted = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
        report=_bound_report(
            ctx, _done(assignment.dispatch_id, "commit: HEAD").messages[0]
        ),
    )
    assert accepted.accepted and not accepted.execution_failure, accepted.reasons
    assert ctx.driver.assignment is not None and ctx.driver.assignment.accepted


def test_lt1081_delivered_close_keeps_path_accounting_for_side_branch_edits(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2 & 7 (LT-1081): merging a delivered close into `main` does
    not hide an unauthorized non-default side-branch edit made before delivery,
    while unrelated `main` commits remain excluded."""
    from _coordination_double import SLUG, _adlc, _git, _write

    ctx = _antigravity_close_context(repo, monkeypatch)
    assignment = ctx.driver.assignment
    assert assignment is not None
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", assignment.terminal)
    _write_antigravity_close_record(repo)
    assert _adlc(repo, "commit", SLUG, "--message", "close(demo): close record") == 0

    # Merge a non-default side branch with an unauthorized non-workspace edit.
    feature = _git(repo, "branch", "--show-current")
    _git(repo, "checkout", "-qb", "side-unauthorized")
    _write(repo, "src/unauthorized.py", "x = 1\n")
    _git(repo, "add", "--", "src/unauthorized.py")
    _git(repo, "commit", "-qm", "unauthorized side-branch edit")
    _git(repo, "checkout", "-q", feature)
    _git(repo, "merge", "-q", "--no-ff", "--no-edit", "side-unauthorized")

    pre_main, _merge_commit, candidate_head = _deliver_feature_to_default_branch(
        repo, advance_after_merge=False
    )
    refs = coordination._default_branch_exclusions(
        repo, assignment.head, candidate_head
    )
    changed = coordination._changed_by_commit(
        repo, assignment.head, candidate_head, refs=refs
    )
    coordination._drop_default_branch_conflicts(repo, changed, SLUG, refs=refs)
    assert any("src/unauthorized.py" in paths for paths in changed.values())
    assert all("docs/unrelated-main.md" not in paths for paths in changed.values())

    # Without a success report, uncommitted/unaccounted branch edits outside the
    # workspace must still be refused even after delivery to `main`.
    refused = coordination.verify_completion(repo, SLUG, orca=ctx.orca, context=ctx)
    assert not refused.accepted
    assert ctx.driver.assignment is not None and not ctx.driver.assignment.accepted

    # Control step (Refusal proof): the same delivered close without the
    # unauthorized side branch is accepted on completion evidence alone.
    from adlc import workspace

    default = workspace.default_branch_head(repo)
    assert default is not None
    branch, _ = default
    _git(repo, "branch", "-f", branch, pre_main)
    _git(repo, "update-ref", f"refs/remotes/origin/{branch}", pre_main)
    _git(repo, "reset", "--hard", assignment.head)
    _write_antigravity_close_record(repo)
    assert _adlc(repo, "commit", SLUG, "--message", "close(demo): clean close") == 0
    _deliver_feature_to_default_branch(
        repo, main_file="docs/unrelated-main-2.md", advance_after_merge=False
    )
    accepted = coordination.verify_completion(
        repo,
        SLUG,
        orca=ctx.orca,
        context=ctx,
    )
    assert accepted.accepted and not accepted.execution_failure, accepted.reasons
