"""Author ownership and permitted provider launches for LT-973.

These cases protect committed records and unintended provider calls.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from test_adlc_coordination import _limited_worker

from adlc import control, coordination, orca_cli, policy, stage_selection, state
from adlc.state import StateError


def test_ad597_unknown_producer_excludes_possible_providers_and_holds(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AD-597, keep-list 7: unknown Antigravity authors cannot receive overlap."""
    monkeypatch.setattr(stage_selection, "which", lambda command: command)
    table = policy.load(repo)
    author = dict(
        seq=1,
        stage="implement",
        tool="antigravity",
        model="unknown",
        provider="unknown",
    )
    record = dict(
        complexity="standard",
        history=[author],
        runners={"review": ["antigravity", "claude-code"]},
    )
    assert stage_selection.select_stage(table, record, "code-review") is None
    # Change only attribution: a known Google author permits the Anthropic critic.
    author["model"] = "gemini-4-neon"
    chosen = stage_selection.select_stage(table, record, "code-review")
    assert chosen and chosen.tool == "claude-code"
    author["model"] = "claude-sonnet-5-5"
    chosen = stage_selection.select_stage(table, record, "code-review")
    assert chosen and table.provider_of(chosen.tool, chosen.model) == "google"
    author["model"] = "unknown"
    record["runners"]["review"].append("codex")
    chosen = stage_selection.select_stage(table, record, "code-review")
    assert chosen and chosen.tool == "codex"
    assert stage_selection.tool_provider(table, "antigravity") == "unknown"
    # The other harness can also run Google; its candidate, not its name, decides.
    other = replace(
        table.harnesses["codex"],
        models=(
            policy.ModelFamily("gemini-", "google"),
            *table.harnesses["codex"].models,
        ),
    )
    table = replace(table, harnesses={**table.harnesses, "codex": other})
    record["runners"]["stages"] = {
        "code-review": {"tool": "codex", "model": "gemini-4-neon", "effort": "high"}
    }
    assert stage_selection.select_stage(table, record, "code-review") is None
    assert stage_selection.selection_hold_reason(table, record, "code-review")
    verdict = stage_selection.verdict_of(
        table, record, "code-review", tool="codex", model="unknown", effort="high"
    )
    assert verdict.same_provider_as_producer
    record["runners"]["stages"]["code-review"]["model"] = "gpt-6.1-sol"
    chosen = stage_selection.select_stage(table, record, "code-review")
    assert chosen and table.provider_of(chosen.tool, chosen.model) == "openai"


def _stage_choice(repo: Path, stage: str, **options: object) -> None:
    ws = state.load(repo, "demo")
    control.set_runners(ws, state.now(), stage=stage, **options)
    state.save(ws)


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5"])
def test_explicit_claude_subscription_launches_only_its_stage(
    repo: Path, model: str
) -> None:
    """Keep-list 3: a stored stage choice authorizes only its own provider call."""
    from _coordination_double import FakeOrca, _adlc, _plan_worker, _review_worker
    from test_adlc_coordination import context

    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0
    ws = state.load(repo, "demo")
    ws.state["workflow"] = {"reviews": "reviewed", "stops": "start-and-end"}
    state.save(ws)
    _plan_worker(repo, tool="codex")(FakeOrca())
    _review_worker(repo, tool="claude-code")(FakeOrca())
    _stage_choice(
        repo, "implement", harness="antigravity", model=model, effort="medium"
    )
    ctx = context(repo)
    launched = coordination.launch(repo, "demo", orca=ctx.orca, context=ctx)
    assert launched["action"] == "await", launched
    call = next(c for c in ctx.orca.calls if c[0] == "worker_start")
    assert call[5:8] == ("antigravity", model, "medium")
    assignment = ctx.driver.assignment
    assert assignment and (assignment.tool, assignment.model, assignment.effort) == (
        "antigravity",
        model,
        "medium",
    )
    reloaded = coordination.WorkerCoordinator(repo, "demo", orca=ctx.orca)
    record = state.load(repo, "demo").state
    for stage in ("plan", "resolve", "close", "accept"):
        selected = stage_selection.select_stage(reloaded.policy, record, stage)
        assert selected and not (
            selected.tool == "antigravity" and selected.model == model
        )
    other = state.create(repo, "other", state.now()).state
    selected = stage_selection.select_stage(ctx.policy, other, "implement")
    assert selected and (selected.tool, selected.model) != ("antigravity", model)
    _stage_choice(repo, "implement", clear_stage=True)
    cleared = stage_selection.select_stage(
        ctx.policy, state.load(repo, "demo").state, "implement"
    )
    assert cleared and (cleared.tool, cleared.model) != ("antigravity", model)


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5"])
@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_claude_native_and_headless_launch_arguments(
    repo: Path, monkeypatch: pytest.MonkeyPatch, model: str, effort: str
) -> None:
    """Keep-list 3: both launch boundaries use the authorized subscription pair."""
    table = policy.load(repo)
    selected = policy.resolve_model_selection(
        table,
        harness="antigravity",
        model=model,
        effort=effort,
        stage_class="build",
        complexity="standard",
    )
    harness = table.harness(selected.tool)
    assert harness
    argv = harness.headless_argv(selected.model, selected.effort, "Review the object.")
    assert argv[argv.index("--model") + 1] == f"{model}-{effort}"
    captured = []
    client = orca_cli.Orca()

    def call(*args):
        captured.extend(args)
        return {
            "dispatchId": "dispatch",
            "taskId": "task",
            "runId": "run",
            "state": "running",
            "effects": [],
        }

    monkeypatch.setattr(client, "_call", call)
    client.worker_start(
        "Write the object.",
        "Author",
        worktree="path:fixture",
        timeout_ms=1000,
        agent=selected.tool,
        model=selected.model,
        effort=selected.effort,
    )
    assert captured[captured.index("--model") + 1] == f"{model}-{effort}"
    assert "--effort" not in captured


def test_stage_unsupported_effort_preserves_record_and_starts_nothing(
    repo: Path,
) -> None:
    """Keep-list 3: refusal prevents an unsupported provider call; supported control writes and launches."""
    from _coordination_double import _adlc
    from test_adlc_coordination import context

    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0
    ws = state.load(repo, "demo")
    before = ws.path.read_bytes()
    ctx = context(repo)
    with pytest.raises(StateError):
        control.set_runners(
            ws,
            state.now(),
            stage="plan",
            harness="antigravity",
            model="claude-opus-5-5",
            effort="xhigh",
        )
    assert ws.path.read_bytes() == before
    assert not ctx.orca.calls
    _stage_choice(
        repo, "plan", harness="antigravity", model="claude-opus-5-5", effort="high"
    )
    result = coordination.launch(repo, "demo", orca=ctx.orca, context=ctx)
    assert result["action"] == "await", result
    assert any(
        c[0] == "worker_start" and c[5:8] == ("antigravity", "claude-opus-5-5", "high")
        for c in ctx.orca.calls
    )


@pytest.mark.parametrize("setting", ["specification", "plan", "light", "review_model"])
@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5"])
def test_unqualified_claude_never_redirects_to_antigravity(
    repo: Path, setting: str, model: str
) -> None:
    """Keep-list 3: exclusions or reviewer restrictions grant no subscription switch."""
    from _coordination_double import _adlc
    from test_adlc_coordination import context

    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0
    ws = state.load(repo, "demo")
    ws.state["runners"] = {"excluded": ["claude-code"], "review": ["antigravity"]}
    argument = (
        "spec_model"
        if setting == "specification"
        else f"{setting}_model"
        if setting != "review_model"
        else setting
    )
    control.set_runners(
        ws,
        state.now(),
        **{argument: model},
        **(
            {
                "review_reason": "Inspect unresolved reasoning.",
                "review_effort": "medium",
            }
            if setting == "review_model"
            else {}
        ),
    )
    assert ws.state["runners"][setting]["tool"] == "claude-code"
    state.save(ws)
    ctx = context(repo)
    stage = {
        "specification": "specification",
        "plan": "plan",
        "light": "close",
        "review_model": "plan-review",
    }[setting]
    chosen = stage_selection.select_stage(ctx.policy, ws.state, stage)
    assert chosen is None or not (
        chosen.tool == "antigravity" and chosen.model.startswith("claude-")
    )
    # Positive launch control for unqualified models, including the empty light tie list.
    ws.state["runners"].pop("excluded")
    ws.state["runners"]["review"] = ["claude-code"]
    ws.state["history"] = [{"stage": "plan", "tool": "codex", "provider": "openai"}]
    selected = stage_selection.select_stage(ctx.policy, ws.state, stage)
    assert selected and selected.tool == "claude-code"
    assert (
        ctx.policy.harness(selected.tool).launch_argv(selected.model, selected.effort)[
            0
        ]
        == "claude"
    )


def test_explicit_reviewer_independence_and_provider_audit(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-lists 2 and 3: producer identity blocks the call and wrong-provider execution cannot pass."""
    monkeypatch.setattr(stage_selection, "which", lambda command: command)
    _stage_choice(
        repo,
        "plan-review",
        harness="antigravity",
        model="claude-opus-5-5",
        effort="medium",
    )
    record = state.load(repo, "demo").state
    table = policy.load(repo)
    record["history"] = [
        {"stage": "plan", "tool": "antigravity", "provider": "anthropic"}
    ]
    assert stage_selection.select_stage(table, record, "plan-review") is None
    # Only the producer provider changes, so this proves the independence refusal.
    record["history"][0]["provider"] = "openai"
    chosen = stage_selection.select_stage(table, record, "plan-review")
    assert chosen
    assert "claude-opus-5-5-medium" in table.harness(chosen.tool).headless_argv(
        chosen.model, chosen.effort, "Review."
    )
    good = stage_selection.verdict_of(
        table,
        record,
        "plan-review",
        tool=chosen.tool,
        model=chosen.model,
        effort=chosen.effort,
    )
    assert good.matches_policy and good.provider == "anthropic"
    wrong_provider = stage_selection.verdict_of(
        table,
        record,
        "plan-review",
        tool="antigravity",
        model="gemini-4-carbon",
        effort="high",
    )
    assert wrong_provider.proved_mismatch
    wrong_harness = stage_selection.verdict_of(
        table, record, "plan-review", tool="codex", model="gpt-6.1-sol", effort="high"
    )
    assert wrong_harness.proved_mismatch
    record["runners"]["stages"]["plan-review"] = {
        "tool": "antigravity",
        "model": "claude-sonnet-5-5",
        "effort": "low",
    }
    weaker = stage_selection.verdict_of(
        table,
        record,
        "plan-review",
        tool="antigravity",
        model="claude-sonnet-5-5",
        effort="low",
    )
    assert weaker.matches_policy  # The cross-provider default has no strength order.
    record["runners"]["stages"]["plan-review"] = {
        "tool": "claude-code",
        "model": "claude-sonnet-5-5",
        "effort": "low",
    }
    weaker = stage_selection.verdict_of(
        table,
        record,
        "plan-review",
        tool="claude-code",
        model="claude-sonnet-5-5",
        effort="low",
    )
    assert weaker.proved_mismatch  # The same-provider default still applies.


@pytest.mark.parametrize(
    "actual,wanted,exact,reusable",
    [
        (("gemini-4-carbon", "high"), ("claude-opus-5-5", "high"), True, False),
        (("claude-opus-5-5", "high"), ("gemini-4-neon", "medium"), False, False),
        (("claude-opus-5-5", "high"), ("claude-sonnet-5-5", "medium"), True, False),
        (("claude-opus-5-5", "high"), ("claude-opus-5-5", "medium"), True, False),
        (("claude-opus-5-5", "medium"), ("claude-opus-5-5", "medium"), True, True),
    ],
)
def test_author_continuation_honors_provider_and_exact_choice(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    actual: tuple[str, str],
    wanted: tuple[str, str],
    exact: bool,
    reusable: bool,
) -> None:
    """Keep-list 3: an open worker cannot absorb another provider or exact pair."""
    from test_adlc_coordination import context

    ctx = context(repo)
    ws = state.load(repo, "demo")
    if exact:
        control.set_runners(
            ws,
            state.now(),
            stage="resolve",
            harness="antigravity",
            model=wanted[0],
            effort=wanted[1],
        )
    chosen = stage_selection.Selection(
        stage="resolve" if exact else "present",
        stage_class="light",
        tool="antigravity",
        model=wanted[0],
        effort=wanted[1],
    )
    ctx.driver.authors["plan"] = {
        "tool": "antigravity",
        "model": actual[0],
        "effort": actual[1],
        "session": "term_author",
        "terminal": "term_author",
    }
    checked = []
    monkeypatch.setattr(
        ctx,
        "open_author_terminal",
        lambda author: checked.append(author) or "term_author",
    )
    selected, _argv, terminal, reason = ctx.author_launch(
        ws, "plan", resolve=(chosen, "resolve-key")
    )
    assert checked
    assert bool(terminal) is reusable
    assert (selected.model, selected.effort) == wanted
    if not reusable:
        assert reason == "ineligible-open-model-or-effort"


def test_claude_replacement_never_promotes_to_gemini(repo: Path) -> None:
    """Keep-list 3: retries retain the explicit provider; automatic retries cannot enter it."""
    table = policy.load(repo)
    for model in ("claude-sonnet-5-5", "claude-opus-5-5"):
        assert coordination._stronger(table, "antigravity", model, "medium") == (
            model,
            "high",
        )
        assert coordination._stronger(table, "antigravity", model, "high") is None
    default = stage_selection.select_stage(
        table, {"runners": {"build": "antigravity"}}, "implement"
    )
    assert default and default.model.startswith("gemini-")
    promoted = coordination._stronger(
        table, default.tool, default.model, default.effort
    )
    assert promoted is None or promoted[0].startswith("gemini-")


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5"])
def test_startup_choice_dispatches_before_record_and_survives_import(
    repo: Path, model: str
) -> None:
    """Keep-list 3: the saved startup subscription owns the very first launch."""
    import shutil

    from test_adlc_coordination import context

    shutil.rmtree(repo / "docs/features/demo")
    (repo / "docs/features/demo").mkdir()
    ctx = context(repo)
    choice = {"tool": "antigravity", "model": model, "effort": "medium"}
    ctx.driver.start = {
        "title": "Demo",
        "description": "Write a small specification.",
        "build": "codex",
        "stages": {"specification": choice},
    }
    ctx.driver.save(ctx.state_path)
    assert not (repo / "docs/features/demo/adlc.yml").exists()
    temporary = coordination._feature_record(repo, "demo", ctx.driver.start)
    assert temporary.state["runners"]["stages"]["specification"] == choice
    plan = coordination.next_assignment(repo, "demo", context=ctx)
    assert plan["action"] == "start" and plan["stage"] == "specification", plan
    launched = coordination.launch(repo, "demo", orca=ctx.orca, context=ctx)
    assert launched["action"] == "await", launched
    assert any(
        c[0] == "worker_start" and c[5:8] == ("antigravity", model, "medium")
        for c in ctx.orca.calls
    )
    # First begin calls this importer; it must keep the already resolved triple.
    imported = state.create(repo, "demo", state.now())
    control._import_start_selection(imported, "specification", state.now())
    assert imported.state["runners"]["stages"]["specification"] == choice
    assert "specification" not in {
        k for k in imported.state["runners"] if k != "stages"
    }
    later = {**choice, "effort": "low"}
    imported.state["runners"]["stages"]["specification"] = later
    coordination.apply_start_selection(imported.state, ctx.driver.start)
    control._import_start_selection(imported, "specification", state.now())
    assert imported.state["runners"]["stages"]["specification"] == later


def test_excluded_stage_recovery_keeps_effective_fallback(repo: Path) -> None:
    """Keep-list 3: recovering an excluded explicit author starts no duplicate."""
    from _coordination_double import _adlc
    from test_adlc_coordination import context

    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0
    _stage_choice(
        repo, "plan", harness="antigravity", model="claude-opus-5-5", effort="medium"
    )
    ws = state.load(repo, "demo")
    ws.state["runners"]["excluded"] = ["antigravity"]
    state.save(ws)
    ctx = context(repo)
    ctx.orca.fail_start = orca_cli.OrcaError(
        ("worker-start",), exit_code=1, code="unavailable"
    )
    coordination.launch(repo, "demo", orca=ctx.orca, context=ctx)
    assignment = ctx.driver.assignment
    assert assignment and assignment.tool != "antigravity"
    ctx.orca.fail_start = None
    recovered = coordination.launch(repo, "demo", orca=ctx.orca, context=ctx)
    assert recovered["action"] == "await", recovered
    assert (
        state.load(repo, "demo").state["runners"]["stages"]["plan"]["tool"]
        == "antigravity"
    )
    assert len([c for c in ctx.orca.calls if c[0] == "worker_start"]) <= 2


def test_close_stage_choice_does_not_select_delivery_or_presentation(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 3: close's exact subscription cannot authorize another role."""
    from test_adlc_coordination import context

    _write_antigravity_close_record(repo)
    _stage_choice(
        repo, "close", harness="antigravity", model="claude-opus-5-5", effort="high"
    )
    ctx = context(repo)
    monkeypatch.setattr("adlc.merge.observe", ctx.orca.observe)
    coordination._save_delivery(ctx)
    assignment = ctx.driver.assignment
    assert assignment and assignment.phases == [coordination.DELIVERY]
    assert assignment.model.startswith("gemini-")
    selected, _argv, _terminal, _reason = ctx.author_launch(
        state.load(repo, "demo"), "close", presenting=True
    )
    assert not (selected.tool == "antigravity" and selected.model.startswith("claude-"))


def test_committed_claude_antigravity_author_keeps_anthropic_identity(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-lists 2 and 3: committed provider identity prevents a later self-review."""
    import _coordination_double as workers
    import yaml
    from _coordination_double import FakeOrca, _adlc, _git, _plan_worker

    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0
    _stage_choice(
        repo, "plan", harness="antigravity", model="claude-opus-5-5", effort="high"
    )
    monkeypatch.setitem(
        workers.IDENTITY,
        "antigravity",
        ("--model", "claude-opus-5-5", "--effort", "high"),
    )
    _plan_worker(repo, tool="antigravity")(FakeOrca())
    committed = yaml.safe_load(_git(repo, "show", "HEAD:docs/features/demo/adlc.yml"))
    author = committed["history"][-1]
    assert (author["tool"], author["model"], author["effort"], author["provider"]) == (
        "antigravity",
        "claude-opus-5-5",
        "high",
        "anthropic",
    )
    _stage_choice(
        repo,
        "plan-review",
        harness="antigravity",
        model="claude-sonnet-5-5",
        effort="medium",
    )
    monkeypatch.setattr(stage_selection, "which", lambda command: command)
    assert (
        stage_selection.select_stage(
            policy.load(repo), state.load(repo, "demo").state, "plan-review"
        )
        is None
    )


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


def test_lt973_explicit_author_survives_exhausted_rotation(repo: Path) -> None:
    """Keep-list 3: another pool's exclusions cannot authorize a substitute."""
    ws = state.load(repo, "demo")
    ws.state["runners"] = {"excluded": ["codex", "claude-code", "antigravity"]}
    table = policy.load(repo)
    assert stage_selection.select_stage(table, ws.state, "implement") is None
    control.set_runners(ws, state.now(), build="antigravity")
    state.save(ws)
    reloaded = state.load(repo, "demo")
    table = policy.load(repo)
    selected = stage_selection.select_stage(table, reloaded.state, "implement")
    assert selected is not None and selected.tool == "antigravity"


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
    refs = coordination._target_branch_exclusions(
        repo, assignment.head, candidate_head
    )
    changed = coordination._changed_by_commit(
        repo, assignment.head, candidate_head, refs=refs
    )
    coordination._drop_target_branch_conflicts(repo, changed, SLUG, refs=refs)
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


def test_ad597_antigravity_transcript_records_served_model_and_blocks_provider_overlap(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2 & 7 (AD-597): measured Antigravity transcript turns override
    launch metadata on live model switches, prevent same-provider critics, and
    fail closed on workspace mismatch or malformed session logs."""
    import sqlite3

    from _coordination_double import FakeOrca, _adlc, _plan_worker, _review_worker

    from adlc import lifecycle, runtime_identity

    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0
    _plan_worker(repo, tool="codex")(FakeOrca())
    _review_worker(repo, tool="codex")(FakeOrca())
    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0

    app_dir = tmp_path / "agy-data"
    app_dir.mkdir()
    conv_id = "f0fddc09-da81-4005-94dd-4cfa12149d2d"
    other_id = "11111111-2222-4333-8444-555555555555"
    other_repo = tmp_path / "other-repo"
    other_repo.mkdir()

    db_path = app_dir / "conversation_summaries.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE conversation_summaries "
            "(conversation_id TEXT PRIMARY KEY, workspace_uris TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?)",
            (conv_id, json.dumps([repo.resolve().as_uri()])),
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?)",
            (other_id, json.dumps([other_repo.resolve().as_uri()])),
        )

    def write_transcript(cid: str, lines: list[str]) -> Path:
        tpath = (
            app_dir
            / "brain"
            / cid
            / ".system_generated"
            / "logs"
            / "transcript.jsonl"
        )
        tpath.parent.mkdir(parents=True, exist_ok=True)
        tpath.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return tpath

    transcript = write_transcript(
        conv_id,
        [
            json.dumps(
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "model": "gemini-4-neon-xhigh",
                }
            )
        ],
    )
    write_transcript(
        other_id,
        [
            json.dumps(
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "model": "claude-opus-5-5-high",
                }
            )
        ],
    )

    monkeypatch.setenv("ANTIGRAVITY_APP_DATA_DIR", str(app_dir))
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", conv_id)
    monkeypatch.setenv("ADLC_LAUNCH_TOOL", "antigravity")
    monkeypatch.setenv("ADLC_LAUNCH_MODEL", "gemini-4-neon")
    monkeypatch.setenv("ADLC_LAUNCH_EFFORT", "xhigh")

    assert _adlc(repo, "begin", "implement", "demo", "--tool", "antigravity") == 0
    opened = lifecycle.open_run(state.load(repo, "demo").state)
    assert opened is not None
    assert (opened["model"], opened["provider"], opened["effort"]) == (
        "gemini-4-neon",
        "google",
        "xhigh",
    )

    # Mid-session switch to Anthropic inside Antigravity, followed by a canceled step.
    write_transcript(
        conv_id,
        [
            json.dumps(
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "model": "gemini-4-neon-xhigh",
                }
            ),
            json.dumps(
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "model": "claude-sonnet-5-5-medium",
                }
            ),
            json.dumps(
                {
                    "step_index": 3,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "CANCELED",
                    "model": "gemini-4-neon-low",
                }
            ),
        ],
    )

    assert _adlc(repo, "phase", "start", "demo", "ph1-first") == 0
    assert _adlc(repo, "phase", "end", "demo", "ph1-first") == 0
    (repo / "docs" / "features" / "demo" / "operator-note.md").write_text(
        "# Operator note — demo\n\n## ph1-first — First\n\n### What shipped\n\nShipped.\n\n"
        "### Deviations\n\nNone.\n\n### Verification\n\nVerified.\n",
        encoding="utf-8",
    )
    assert (
        _adlc(
            repo,
            "finish",
            "demo",
            "--tool",
            "antigravity",
            "--verdict",
            "done",
            "--notes",
            "completed",
            "--document",
            "operator_note=docs/features/demo/operator-note.md",
            "--phases",
            "ph1-first",
        )
        == 0
    )

    record = state.load(repo, "demo").state
    entry = record["history"][-1]
    assert (entry["model"], entry["provider"], entry["effort"]) == (
        "claude-sonnet-5-5",
        "anthropic",
        "medium",
    )
    table = policy.load(repo)
    monkeypatch.setattr(stage_selection, "which", lambda command: command)
    record["runners"] = {"review": ["claude-code", "codex"]}
    chosen = stage_selection.select_stage(table, record, "code-review")
    assert chosen is not None and chosen.tool == "codex"

    # Unmapped effortless model neither borrows launch xhigh nor falls back to saved run.
    saved = dict(
        kind="run",
        ended=None,
        stage="implement",
        tool="antigravity",
        model="gemini-4-neon",
        provider="google",
        effort="xhigh",
    )
    write_transcript(
        conv_id,
        [
            json.dumps(
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "model": "gemini-pro-orchestrator",
                }
            )
        ],
    )
    resolved_unmapped = runtime_identity.resolve(
        repo, "antigravity", run=saved, stage="implement"
    )
    assert resolved_unmapped.identity == runtime_identity.RuntimeIdentity(
        "gemini-pro-orchestrator", "unknown", "unknown"
    )

    # Corrupt transcript in a matching workspace fails closed even with launch and saved run present.
    transcript.write_text("{not-json\n", encoding="utf-8")
    assert runtime_identity.resolve(
        repo, "antigravity", run=saved, stage="implement"
    ).identity == runtime_identity.RuntimeIdentity("unknown", "unknown", "unknown")

    # Malformed workspace URI in DB does not crash and supplies no evidence.
    bad_uri_id = "22222222-3333-4444-8555-666666666666"
    symlink_id = "33333333-4444-4555-8666-777777777777"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?)",
            (bad_uri_id, json.dumps(["file://[broken/path", "file:///tmp/%00broken"])),
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?)",
            (symlink_id, json.dumps([repo.resolve().as_uri()])),
        )
    (app_dir / "brain" / symlink_id).symlink_to(app_dir / "brain" / other_id)

    monkeypatch.delenv("ADLC_LAUNCH_TOOL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_MODEL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_EFFORT", raising=False)
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", bad_uri_id)
    assert runtime_identity.resolve(
        repo, "antigravity", run=saved, stage="implement"
    ).identity == runtime_identity.RuntimeIdentity("gemini-4-neon", "google", "xhigh")

    # Symlinked conversation directory cannot borrow another conversation's transcript.
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", symlink_id)
    assert runtime_identity.resolve(
        repo, "antigravity", run=saved, stage="implement"
    ).identity == runtime_identity.RuntimeIdentity("gemini-4-neon", "google", "xhigh")

    # Foreign-workspace conversation supplies no evidence for `repo`, allowing saved run fallback.
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", other_id)
    assert runtime_identity.resolve(
        repo, "antigravity", run=saved, stage="implement"
    ).identity == runtime_identity.RuntimeIdentity("gemini-4-neon", "google", "xhigh")

    # Empty workspace_uris (as on `agy --prompt-interactive` first turn) falls back to the live agy process cwd.
    empty_uri_id = "44444444-5555-4666-8777-888888888888"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?)",
            (empty_uri_id, ""),
        )
    write_transcript(
        empty_uri_id,
        [
            json.dumps(
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "model": "gemini-4-carbon-high",
                }
            )
        ],
    )
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", empty_uri_id)
    from adlc import worker_observation

    monkeypatch.setattr(
        worker_observation, "manual_identity", lambda _tool: (4242, "now")
    )
    monkeypatch.setattr(runtime_identity, "_process_cwd", lambda _pid: str(other_repo))
    assert runtime_identity.resolve_antigravity_identity(repo) == (
        runtime_identity.RuntimeIdentity("unknown", "unknown", "unknown"),
        False,
    )
    monkeypatch.setattr(runtime_identity, "_process_cwd", lambda _pid: str(repo))
    assert runtime_identity.resolve_antigravity_identity(repo) == (
        runtime_identity.RuntimeIdentity("gemini-4-carbon", "unknown", "high"),
        True,
    )


def _antigravity_transcript_env(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    conv_id: str = "a0a0a0a0-1111-4222-8333-444444444444",
) -> tuple[Path, Path]:
    import sqlite3

    app_dir = tmp_path / "agy-waits"
    app_dir.mkdir(exist_ok=True)
    db_path = app_dir / "conversation_summaries.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS conversation_summaries "
            "(conversation_id TEXT PRIMARY KEY, workspace_uris TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?)",
            (conv_id, json.dumps([repo.resolve().as_uri()])),
        )
    transcript = (
        app_dir
        / "brain"
        / conv_id
        / ".system_generated"
        / "logs"
        / "transcript.jsonl"
    )
    transcript.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ANTIGRAVITY_APP_DATA_DIR", str(app_dir))
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", conv_id)
    monkeypatch.setenv("ADLC_LAUNCH_TOOL", "antigravity")
    monkeypatch.setenv("ADLC_LAUNCH_MODEL", "gemini-4-neon")
    monkeypatch.setenv("ADLC_LAUNCH_EFFORT", "xhigh")
    return app_dir, transcript


def _write_jsonl(path: Path, steps: list[dict[str, object]]) -> None:
    path.write_text(
        "\n".join(json.dumps(step) for step in steps) + "\n", encoding="utf-8"
    )


def _planner_step(
    step_index: int, tool_calls: list[dict[str, object]] | None = None
) -> dict[str, object]:
    step: dict[str, object] = {
        "step_index": step_index,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "model": "gemini-4-neon-xhigh",
    }
    if tool_calls is not None:
        step["tool_calls"] = tool_calls
    return step


def test_ad734_antigravity_answered_waits_record_exact_times_reasons_and_no_text(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2, 4, 7 (AD-734, AD-733): answered Antigravity waits write exact
    UTC human-wait rows across question, confirmation, and approval reasons,
    deduplicate across saves, reduce active time, and store no question text."""
    from _coordination_double import _adlc

    from adlc import execution, kpi, lifecycle

    ws = state.load(repo, "demo")
    ws.state["created"] = "2026-12-25T20:52:38Z"
    ws.state["updated"] = "2026-12-25T20:53:00Z"
    ws.state["stage"] = "specification"
    ws.state["history"] = [
        {
            **ws.state["history"][0],
            "started": "2026-12-25T20:52:40Z",
            "finished": "2026-12-25T20:53:00Z",
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "xhigh",
            "question_waits": "measured",
            "confirmation": True,
        }
    ]
    ws.state["workflow"] = {"route": "plan-reviewed", "stops": "every-stop"}
    ws.state["stops"] = {}
    ws.state["decisions"] = []
    ws.state["execution"] = []
    state.save(ws)

    agy_root = tmp_path.parent / f"{tmp_path.name}-agy"
    agy_root.mkdir(exist_ok=True)
    _, transcript = _antigravity_transcript_env(repo, agy_root, monkeypatch)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_lead")
    steps: list[dict[str, object]] = [
        # Pre-feature question before 2026-12-25T20:52:40Z must be excluded.
        _planner_step(0, [{"name": "ask_question", "args": {"questions": "PRE_TEXT"}}]),
        {
            "step_index": 1,
            "type": "GENERIC",
            "status": "DONE",
            "content": (
                "Created At: 2026-12-25T15:40:00-05:00\n"
                "Completed At: 2026-12-25T15:45:00-05:00\n"
                "A1: Pre-feature answer"
            ),
        },
        # Confirmation wait between specification and plan.
        _planner_step(
            2,
            [
                {"name": "update_steps", "args": {}},
                {"name": "ask_question", "args": {"questions": "SECRET_CONFIRM_Q"}},
            ],
        ),
        {
            "step_index": 3,
            "type": "GENERIC",
            "status": "DONE",
            "content": "Created At: 2026-12-25T15:53:05-05:00\nCompleted At: 2026-12-25T15:53:06-05:00\nOK",
        },
        {
            "step_index": 4,
            "type": "GENERIC",
            "status": "DONE",
            "content": (
                "Created At: 2026-12-25T15:53:10-05:00\n"
                "Completed At: 2026-12-25T15:54:10-05:00\n"
                "Duration: 1m0s\n"
                "A1: SECRET_CONFIRM_A"
            ),
        },
    ]
    _write_jsonl(transcript, steps)

    # Confirm records confirmation wait (60s) with reason "confirmation".
    ws = state.load(repo, "demo")
    ws.state["decisions"].append(
        {
            "id": state.next_id(ws.state, "D"),
            "at": "2026-12-25T20:52:55Z",
            "stage": "specification",
            "review": "",
            "question": "direction check: confirm",
            "decision": "go",
            "decided_by": "user",
            "class": "product",
            "promoted": "",
        }
    )
    state.save(ws)
    # F13: withhold transcript during `confirm` -> decision records the gap without
    # downgrading the measured specification; restoring the same session recovers
    # the 60s wait with reason='confirmation' and clears the gap on the next save.
    transcript.write_text("{corrupt\n", encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:54:15Z")
    assert _adlc(repo, "confirm", "demo") == 0
    after_confirm = state.load(repo, "demo").state
    assert after_confirm["history"][0]["question_waits"] == "measured"
    confirm_decision = after_confirm["decisions"][-1]
    assert confirm_decision["question_waits"]["status"] == "unavailable"
    assert confirm_decision["question_waits"]["reason"] == "confirmation"
    confirm_summary = execution.summarize(after_confirm)
    assert confirm_summary is not None and confirm_summary.split.human_wait is None

    # Restore transcript before opening plan run at 20:55:10Z.
    _write_jsonl(transcript, steps)
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:55:10Z")
    assert _adlc(repo, "begin", "plan", "demo", "--tool", "antigravity") == 0
    opened = lifecycle.open_run(state.load(repo, "demo").state)
    assert opened is not None and opened["question_waits"] == "measured"

    steps += [
        _planner_step(
            5,
            [
                {"name": "update_steps", "args": {}},
                {"name": "ask_question", "args": {"questions": "SECRET_QUESTION_TEXT"}},
            ],
        ),
        {
            "step_index": 6,
            "type": "GENERIC",
            "status": "DONE",
            "content": "Created At: 2026-12-25T15:57:40-05:00\nCompleted At: 2026-12-25T15:57:42-05:00\nOK",
        },
        {
            "step_index": 7,
            "type": "GENERIC",
            "status": "DONE",
            "content": (
                "Created At: 2026-12-25T15:57:43-05:00\n"
                "Completed At: 2026-12-25T16:13:46-05:00\n"
                "Duration: 16m3s\n"
                "A1: SECRET_ANSWER_TEXT"
            ),
        },
        _planner_step(8, [{"name": "ask_question", "args": {"questions": "SECOND_Q"}}]),
        {
            "step_index": 9,
            "type": "GENERIC",
            "status": "DONE",
            "content": (
                "Created At: 2026-12-25T16:14:00-05:00\n"
                "Completed At: 2026-12-25T16:14:30-05:00\n"
                "Duration: 30s\n"
                "A1: Second answer"
            ),
        },
    ]
    _write_jsonl(transcript, steps)

    # First save through `decide` records both stage waits immediately.
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:14:35Z")
    assert (
        _adlc(
            repo,
            "decide",
            "demo",
            "--question",
            "plan question",
            "--decision",
            "use option a",
            "--by",
            "user",
            "--class",
            "product",
        )
        == 0
    )

    plan_doc = repo / "docs/features/demo/plan.md"
    plan_doc.write_text(
        "# Plan — demo\n\n## ph1-first — First\n\nEstimate: 10 min\n\n"
        "### Scope\n\nScope.\n\n### Files\n\n- Edited: `a.py` — x\n\n### Tests\n\nCheck.\n",
        encoding="utf-8",
    )
    # Second save through `finish` must not duplicate any wait row.
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:14:51Z")
    assert (
        _adlc(
            repo,
            "finish",
            "demo",
            "--tool",
            "antigravity",
            "--verdict",
            "done",
            "--notes",
            "plan ready",
            "--document",
            "plan=docs/features/demo/plan.md",
        )
        == 0
    )

    # Complete plan-review (critic) so plan approval is owed under plan-reviewed / every-stop.
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:14:52Z")
    assert _adlc(repo, "begin", "plan-review", "demo", "--tool", "claude-code") == 0
    (repo / "docs/features/demo/plan-review.md").write_text(
        "# Plan review — demo\n\n## Request check\n\nMeets the request: yes\n\n"
        "Defects: none.\nCan be removed: nothing.\n\n## Findings\n\nNone.\n\n## Verdict\n\napprove\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:14:55Z")
    assert (
        _adlc(
            repo,
            "finish",
            "demo",
            "--tool",
            "claude-code",
            "--verdict",
            "approve",
            "--notes",
            "plan approved",
            "--review",
            "docs/features/demo/plan-review.md",
        )
        == 0
    )

    # Plan approval wait (40s) recorded with reason "approval" on `approve --answer go`.
    steps += [
        _planner_step(10, [{"name": "ask_question", "args": {"questions": "SECRET_APPROVE_Q"}}]),
        {
            "step_index": 11,
            "type": "GENERIC",
            "status": "DONE",
            "content": (
                "Created At: 2026-12-25T16:15:00-05:00\n"
                "Completed At: 2026-12-25T16:15:40-05:00\n"
                "A1: SECRET_APPROVE_A"
            ),
        },
    ]
    _write_jsonl(transcript, steps)
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:15:45Z")
    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0

    ws = state.load(repo, "demo")
    waits = [r for r in ws.state["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits] == [
        ("2026-12-25T20:53:10Z", "2026-12-25T20:54:10Z", "confirmation"),
        ("2026-12-25T20:57:43Z", "2026-12-25T21:13:46Z", "question"),
        ("2026-12-25T21:14:00Z", "2026-12-25T21:14:30Z", "question"),
        ("2026-12-25T21:15:00Z", "2026-12-25T21:15:40Z", "approval"),
    ]
    plan_entry = next(e for e in ws.state["history"] if e["stage"] == "plan")
    assert plan_entry["question_waits"] == "measured"

    summary = execution.summarize(ws.state)
    assert summary is not None
    plan_run = next(r for r in summary.runs if r.label == "plan")
    # Plan ran 20:55:10Z -> 21:14:51Z (1181s), with 963s + 30s = 993s human wait -> 188s active.
    assert plan_run.split.elapsed == 1181
    assert plan_run.split.human_wait == 993
    assert plan_run.split.active == 188
    # Whole feature human wait = 60 + 40 + 963 + 30 = 1093s.
    assert summary.split.human_wait == 1093
    assert kpi.compute(ws.state).human_wait == 1093

    # Keep-list 4: no question or answer text ever enters the record or timeline.
    timeline_out = (repo / "docs/features/demo/timeline.md").read_text(encoding="utf-8")
    saved_text = ws.path.read_text(encoding="utf-8") + timeline_out
    for secret in (
        "SECRET_CONFIRM_Q",
        "SECRET_CONFIRM_A",
        "SECRET_APPROVE_Q",
        "SECRET_APPROVE_A",
        "SECRET_QUESTION_TEXT",
        "SECRET_ANSWER_TEXT",
        "PRE_TEXT",
    ):
        assert secret not in saved_text

    # F15: Reverse read order — transcript withheld during `plan` decide/finish and
    # restored only before `approve --answer go` keeps both in-stage plan dialogs
    # labeled `question` and labels only the post-review dialog `approval`.
    ws_rev = state.load(repo, "demo")
    ws_rev.state["stage"] = "specification"
    ws_rev.state["history"] = [ws_rev.state["history"][0]]
    ws_rev.state["decisions"] = [ws_rev.state["decisions"][0], ws_rev.state["decisions"][1]]
    ws_rev.state["execution"] = []
    ws_rev.state["updated"] = "2026-12-25T20:54:15Z"
    state.save(ws_rev)

    transcript.write_text("{corrupt\n", encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:55:10Z")
    assert _adlc(repo, "begin", "plan", "demo", "--tool", "antigravity") == 0
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:14:35Z")
    assert (
        _adlc(
            repo,
            "decide",
            "demo",
            "--question",
            "plan question reverse",
            "--decision",
            "use option a",
            "--by",
            "user",
            "--class",
            "product",
        )
        == 0
    )
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:14:51Z")
    assert (
        _adlc(
            repo,
            "finish",
            "demo",
            "--tool",
            "antigravity",
            "--verdict",
            "done",
            "--notes",
            "plan ready",
            "--document",
            "plan=docs/features/demo/plan.md",
        )
        == 0
    )
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:14:52Z")
    assert _adlc(repo, "begin", "plan-review", "demo", "--tool", "claude-code") == 0
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:14:55Z")
    assert (
        _adlc(
            repo,
            "finish",
            "demo",
            "--tool",
            "claude-code",
            "--verdict",
            "approve",
            "--notes",
            "plan approved",
            "--review",
            "docs/features/demo/plan-review.md",
        )
        == 0
    )
    _write_jsonl(transcript, steps)
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:15:45Z")
    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0
    reloaded_rev = state.load(repo, "demo").state
    waits_rev = [r for r in reloaded_rev["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits_rev] == [
        ("2026-12-25T20:53:10Z", "2026-12-25T20:54:10Z", "confirmation"),
        ("2026-12-25T20:57:43Z", "2026-12-25T21:13:46Z", "question"),
        ("2026-12-25T21:14:00Z", "2026-12-25T21:14:30Z", "question"),
        ("2026-12-25T21:15:00Z", "2026-12-25T21:15:40Z", "approval"),
    ]


def test_ad734_antigravity_skips_cancelled_unanswered_and_acceptance_overlaps(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2, 7 (AD-734): skipped, cancelled, errored, unanswered, and
    acceptance-overlapping dialogs add no duplicate or phantom wait rows."""
    from adlc import execution, operator_record

    ws = state.load(repo, "demo")
    ws.state["created"] = "2026-12-25T20:55:00Z"
    ws.state["stage"] = "specification"
    ws.state["history"] = [
        {
            **ws.state["history"][0],
            "started": "2026-12-25T20:55:00Z",
            "finished": "2026-12-25T20:56:00Z",
            "tool": "antigravity",
            "question_waits": "measured",
        }
    ]
    ws.state["execution"] = [
        {
            "seq": state.next_seq(ws.state),
            "kind": "run",
            "started": "2026-12-25T21:00:00Z",
            "ended": None,
            "stage": "accept",
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "xhigh",
            "question_waits": "measured",
        },
        {
            "seq": state.next_seq(ws.state) + 1,
            "kind": "human-wait",
            "started": "2026-12-25T21:00:30Z",
            "ended": "2026-12-25T21:02:30Z",
            "reason": "acceptance",
        },
    ]
    state.save(ws)

    agy_root = tmp_path.parent / f"{tmp_path.name}-agy"
    agy_root.mkdir(exist_ok=True)
    _, transcript = _antigravity_transcript_env(repo, agy_root, monkeypatch)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_lead")
    _write_jsonl(
        transcript,
        [
            # User Skipped -> ignored.
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T16:00:05-05:00\n"
                    "Completed At: 2026-12-25T16:00:20-05:00\n"
                    "A1: User Skipped"
                ),
            },
            # Canceled -> ignored.
            _planner_step(2, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 3,
                "type": "GENERIC",
                "status": "CANCELED",
                "content": "Created At: 2026-12-25T16:00:21-05:00\nCompleted At: 2026-12-25T16:00:25-05:00\nStep was canceled",
            },
            # Invalid tool call with error -> ignored.
            _planner_step(4, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 5,
                "type": "GENERIC",
                "status": "INVALID",
                "error": "invalid arguments",
                "content": "Created At: 2026-12-25T16:00:26-05:00\nCompleted At: 2026-12-25T16:00:26-05:00\nError",
            },
            # Still running -> ignored.
            _planner_step(6, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 7,
                "type": "GENERIC",
                "status": "RUNNING",
                "content": "Created At: 2026-12-25T16:00:27-05:00",
            },
            # Answered inside acceptance interval [21:00:30Z, 21:02:30Z] -> overlapped, ignored.
            _planner_step(8, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 9,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T16:01:00-05:00\n"
                    "Completed At: 2026-12-25T16:02:00-05:00\n"
                    "A1: Accepted part 1"
                ),
            },
            # Answered outside acceptance interval -> recorded once (45s).
            _planner_step(10, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 11,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T16:03:00-05:00\n"
                    "Completed At: 2026-12-25T16:03:45-05:00\n"
                    "A1: Clarified detail"
                ),
            },
            # Unanswered ask_question at EOF -> ignored.
            _planner_step(12, [{"name": "ask_question", "args": {}}]),
        ],
    )

    ws = state.load(repo, "demo")
    operator_record.copy_to(ws, reason="question")
    assert operator_record.copy_to(ws, reason="question") == []
    ws.state["updated"] = "2026-12-25T21:05:00Z"
    state.save(ws)

    waits = [r for r in ws.state["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits] == [
        ("2026-12-25T21:00:30Z", "2026-12-25T21:02:30Z", "acceptance"),
        ("2026-12-25T21:03:00Z", "2026-12-25T21:03:45Z", "question"),
    ]
    summary = execution.summarize(ws.state)
    assert summary is not None and summary.split.human_wait == 165


def test_ad734_unreadable_antigravity_legacy_and_grok_report_unavailable(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2, 7 (AD-734): unreadable, empty, symlinked, or foreign-workspace
    Antigravity transcripts, legacy unmeasured Antigravity records, and Grok
    authors report unavailable instead of measured zero, while Antigravity or
    Grok critics keep Claude/Codex measured."""
    import sqlite3

    from _coordination_double import _adlc

    from adlc import execution, kpi, lifecycle, operator_record, runtime_identity

    # 1. Fail-closed transcript checks: missing env, empty, blank, unrelated JSON,
    # corrupt JSON, later corrupt record, format drift, foreign workspace, symlink.
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    assert runtime_identity.antigravity_question_waits(repo) == ([], False)

    app_dir, transcript = _antigravity_transcript_env(repo, tmp_path, monkeypatch)
    transcript.write_text("", encoding="utf-8")
    assert runtime_identity.antigravity_question_waits(repo) == ([], False)

    transcript.write_text("\n   \n", encoding="utf-8")
    assert runtime_identity.antigravity_question_waits(repo) == ([], False)

    transcript.write_text("{}\n", encoding="utf-8")
    assert runtime_identity.antigravity_question_waits(repo) == ([], False)

    _write_jsonl(transcript, [{"step_index": 0, "type": "USER_INPUT", "status": "DONE"}])
    assert runtime_identity.antigravity_question_waits(repo) == ([], False)

    transcript.write_text("{corrupt\n", encoding="utf-8")
    assert runtime_identity.antigravity_question_waits(repo) == ([], False)

    # Valid planner response with no questions succeeds (control for empty/unrelated JSON).
    _write_jsonl(transcript, [_planner_step(0)])
    assert runtime_identity.antigravity_question_waits(repo) == ([], True)

    # Valid planner response followed by later corrupt record still fails closed.
    transcript.write_text(
        json.dumps(_planner_step(0)) + "\n{corrupt-tail\n", encoding="utf-8"
    )
    assert runtime_identity.antigravity_question_waits(repo) == ([], False)

    # DONE ask_question missing Completed At or A<n>: fails closed (format drift).
    _write_jsonl(
        transcript,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": "Created At: 2026-12-25T16:00:00-05:00\nA1: ok",
            },
        ],
    )
    assert runtime_identity.antigravity_question_waits(repo) == ([], False)

    _write_jsonl(
        transcript,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": "Created At: 2026-12-25T16:00:00-05:00\nCompleted At: 2026-12-25T16:01:00-05:00\nNo answer prefix",
            },
        ],
    )
    assert runtime_identity.antigravity_question_waits(repo) == ([], False)

    # Foreign-workspace and symlinked conversation directories fail closed through begin.
    other_repo = tmp_path / "foreign-repo"
    other_repo.mkdir()
    other_id = "b1b1b1b1-2222-4333-8444-555555555555"
    symlink_id = "c2c2c2c2-3333-4444-8555-666666666666"
    db_path = app_dir / "conversation_summaries.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?)",
            (other_id, json.dumps([other_repo.resolve().as_uri()])),
        )
        conn.execute(
            "INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?)",
            (symlink_id, json.dumps([repo.resolve().as_uri()])),
        )
    other_transcript = (
        app_dir / "brain" / other_id / ".system_generated" / "logs" / "transcript.jsonl"
    )
    other_transcript.parent.mkdir(parents=True, exist_ok=True)
    _write_jsonl(
        other_transcript,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T16:00:00-05:00\n"
                    "Completed At: 2026-12-25T16:02:00-05:00\n"
                    "A1: Foreign workspace answer"
                ),
            },
        ],
    )
    (app_dir / "brain" / symlink_id).symlink_to(app_dir / "brain" / other_id)

    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", other_id)
    assert runtime_identity.antigravity_question_waits(repo) == ([], False)
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", symlink_id)
    assert runtime_identity.antigravity_question_waits(repo) == ([], False)

    # 2. Symlinked / unreadable Antigravity run writes question_waits='unavailable'.
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_lead")
    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0
    ws_clean = state.load(repo, "demo")
    ws_clean.state["execution"] = []
    # Strip the approve gap so the symlinked `begin` proves its own unavailable status.
    ws_clean.state["decisions"] = [
        {k: v for k, v in d.items() if k != "question_waits"}
        for d in ws_clean.state.get("decisions", [])
    ]
    state.save(ws_clean)
    assert _adlc(repo, "begin", "plan", "demo", "--tool", "antigravity") == 0
    ws = state.load(repo, "demo")
    open_row = next(r for r in ws.state["execution"] if r.get("kind") == "run")
    assert open_row["question_waits"] == "unavailable"
    assert not [r for r in ws.state["execution"] if r.get("kind") == "human-wait"]
    unreadable_summary = execution.summarize(ws.state)
    assert unreadable_summary is not None and unreadable_summary.split.human_wait is None
    assert kpi.compute(ws.state).human_wait is None

    # Foreign-workspace ID also opens with question_waits='unavailable' and copies nothing.
    ws.state["execution"] = []
    state.save(ws)
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", other_id)
    assert _adlc(repo, "begin", "plan", "demo", "--tool", "antigravity") == 0
    ws_foreign = state.load(repo, "demo")
    foreign_row = next(r for r in ws_foreign.state["execution"] if r.get("kind") == "run")
    assert foreign_row["question_waits"] == "unavailable"
    assert not [r for r in ws_foreign.state["execution"] if r.get("kind") == "human-wait"]
    foreign_summary = execution.summarize(ws_foreign.state)
    assert foreign_summary is not None and foreign_summary.split.human_wait is None

    # 3. Legacy Antigravity record (no question_waits, isolated with decisions=[])
    # reports unavailable for total human wait while keeping acceptance in summary.waits.
    legacy = state.load(repo, "demo").state
    legacy["decisions"] = []
    legacy["execution"] = [
        {
            "seq": 99,
            "kind": "human-wait",
            "started": "2026-12-25T21:00:00Z",
            "ended": "2026-12-25T21:02:00Z",
            "reason": "acceptance",
            "acceptance": {"part": "p1", "revision": "1"},
        }
    ]
    legacy["history"] = [
        {
            **legacy["history"][0],
            "started": "2026-12-25T20:55:00Z",
            "finished": "2026-12-25T21:05:00Z",
            "tool": "antigravity",
        }
    ]
    legacy["history"][0].pop("question_waits", None)
    summary = execution.summarize(legacy)
    assert summary is not None and summary.split.human_wait is None
    assert kpi.compute(legacy).human_wait is None
    assert [(w.kind, w.reason, w.count, w.total) for w in summary.waits] == [
        ("human-wait", "acceptance", 1, 120)
    ]

    # 4. Grok author reports unavailable; Grok/Antigravity critics on Claude author stay measured.
    grok_state = {
        **legacy,
        "execution": [],
        "history": [{**legacy["history"][0], "tool": "grok"}],
    }
    grok_summary = execution.summarize(grok_state)
    assert grok_summary is not None and grok_summary.split.human_wait is None
    assert kpi.compute(grok_state).human_wait is None

    claude_with_critics = {
        **legacy,
        "decisions": [],
        "execution": [],
        "history": [
            {**legacy["history"][0], "seq": 1, "stage": "specification", "tool": "claude-code"},
            {
                **legacy["history"][0],
                "seq": 2,
                "stage": "spec-review",
                "tool": "grok",
                "review": "docs/features/demo/spec-review.md",
                "findings": [],
                "simplicity": "pass",
            },
            {
                **legacy["history"][0],
                "seq": 3,
                "stage": "code-review",
                "tool": "antigravity",
                "phases": ["ph1-first"],
                "review": "docs/features/demo/code-review.md",
                "findings": [],
                "simplicity": "pass",
            },
        ],
    }
    critic_summary = execution.summarize(claude_with_critics)
    assert critic_summary is not None and critic_summary.split.human_wait == 0
    assert kpi.compute(claude_with_critics).human_wait == 0

    # 5. Post-stage approval decision with unreadable Antigravity transcript records
    # the gap on that decision while keeping completed batch resolve pass copies intact.
    ws2 = state.load(repo, "demo")
    shared_pass = {
        "seq": 20,
        "started": "2026-12-25T21:10:00Z",
        "finished": "2026-12-25T21:11:00Z",
        "tool": "antigravity",
        "model": "gemini-4-neon",
        "provider": "google",
        "effort": "xhigh",
        "base_commit": ws2.state["base_commit"],
        "tree": "unknown",
        "outcome": "revised",
        "summary": "Fixed both reviews.",
        "question_waits": "measured",
    }
    ws2.state["stage"] = "plan-review"
    ws2.state["decisions"] = []
    ws2.state["execution"] = []
    ws2.state["history"] = [
        {
            **ws2.state["history"][0],
            "seq": 1,
            "stage": "specification",
            "tool": "antigravity",
            "question_waits": "measured",
        },
        {
            "seq": 2,
            "stage": "spec-review",
            "started": "2026-12-25T21:05:00Z",
            "finished": "2026-12-25T21:06:00Z",
            "tool": "claude-code",
            "model": "claude-opus-5-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": ws2.state["base_commit"],
            "verdict": "revise",
            "notes": "Spec review.",
            "review": "docs/features/demo/spec-review.md",
            "findings": ["F1"],
            "simplicity": "pass",
            "resolution": [dict(shared_pass)],
        },
        {
            "seq": 3,
            "stage": "plan-review",
            "started": "2026-12-25T21:07:00Z",
            "finished": "2026-12-25T21:08:00Z",
            "tool": "claude-code",
            "model": "claude-opus-5-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": ws2.state["base_commit"],
            "verdict": "revise",
            "notes": "Plan review.",
            "review": "docs/features/demo/plan-review.md",
            "findings": ["F2"],
            "simplicity": "pass",
            "resolution": [dict(shared_pass)],
        },
    ]
    # Measured batch control reports 0 before adding its own approval gap.
    before_batch = execution.summarize(ws2.state)
    assert before_batch is not None and before_batch.split.human_wait == 0
    approval_decision = {
        "id": state.next_id(ws2.state, "D"),
        "at": "2026-12-25T21:12:00Z",
        "stage": "plan-review",
        "review": "",
        "question": "approval: approve the plan after plan-review; next: implement",
        "decision": "go",
        "decided_by": "user",
        "class": "product",
        "promoted": "",
    }
    ws2.state.setdefault("decisions", []).append(approval_decision)
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    _, status_val = operator_record.sync_antigravity_waits(
        ws2, reason="approval", decision=approval_decision
    )
    assert status_val == "unavailable"
    assert approval_decision["question_waits"] == {
        "status": "unavailable",
        "reason": "approval",
    }
    assert ws2.state["history"][1]["resolution"][0]["question_waits"] == "measured"
    assert ws2.state["history"][2]["resolution"][0]["question_waits"] == "measured"
    assert execution.problems(ws2.state) == []
    assert lifecycle.validate(ws2.state) == []
    batch_summary = execution.summarize(ws2.state)
    assert batch_summary is not None and batch_summary.split.human_wait is None


def test_ad734_claude_and_codex_records_stay_unchanged(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2, 7 (AD-734): Claude Code and Codex keep hook-recorded waits
    and write no question_waits key even when a stale ANTIGRAVITY_CONVERSATION_ID
    (readable or unreadable) is present in the environment."""
    from _coordination_double import _adlc

    from adlc import execution, lifecycle, operator_record

    ws = state.load(repo, "demo")
    ws.state["created"] = "2026-12-25T20:50:00Z"
    ws.state["updated"] = "2026-12-25T20:51:00Z"
    ws.state["decisions"] = []
    ws.state["history"] = [
        {
            **ws.state["history"][0],
            "started": "2026-12-25T20:50:00Z",
            "finished": "2026-12-25T20:50:30Z",
            "tool": "antigravity",
            "question_waits": "measured",
        },
        {
            **ws.state["history"][1],
            "started": "2026-12-25T20:50:30Z",
            "finished": "2026-12-25T20:51:00Z",
        },
    ]
    ws.state["execution"] = []
    state.save(ws)

    # Populate a stale verified Antigravity transcript with an answered wait in the same repo.
    _, stale_transcript = _antigravity_transcript_env(repo, tmp_path, monkeypatch)
    _write_jsonl(
        stale_transcript,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:52:00-05:00\n"
                    "Completed At: 2026-12-25T15:57:00-05:00\n"
                    "A1: Stale Antigravity answer"
                ),
            },
        ],
    )
    monkeypatch.delenv("ADLC_LAUNCH_TOOL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_MODEL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_EFFORT", raising=False)

    # Real answered Claude Code hook entry in .operator-question.json.
    hook_file = operator_record.record_path(repo, "demo")
    hook_file.parent.mkdir(parents=True, exist_ok=True)
    hook_file.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "terminal": "term_claude",
                        "session": "12345678-1234-4234-8234-123456789abc",
                        "harness": "claude-code",
                        "role": "worker",
                        "reason": "approval",
                        "shown": "2026-12-25T20:51:10Z",
                        "answered": "2026-12-25T20:51:40Z",
                        "turn_ended": "2026-12-25T20:51:42Z",
                        "exited": "",
                        "copied": False,
                    }
                ],
                "checks": {},
                "wakes": [],
            }
        ),
        encoding="utf-8",
    )

    # Claude Code approves while stale ANTIGRAVITY_CONVERSATION_ID is still set:
    # only the 30s hook entry copies; stale 300s Antigravity wait is ignored.
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "12345678-1234-4234-8234-123456789abc")
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_claude")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:51:45Z")
    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0

    ws_after_claude = state.load(repo, "demo")
    waits = [r for r in ws_after_claude.state["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits] == [
        ("2026-12-25T20:51:10Z", "2026-12-25T20:51:40Z", "approval")
    ]
    assert json.loads(hook_file.read_text(encoding="utf-8"))["entries"][0]["copied"] is True
    assert ws_after_claude.state["history"][0]["question_waits"] == "measured"

    assert _adlc(repo, "begin", "plan", "demo", "--tool", "claude-code") == 0
    opened_claude = lifecycle.open_run(state.load(repo, "demo").state)
    assert opened_claude is not None and "question_waits" not in opened_claude
    summary_claude = execution.summarize(state.load(repo, "demo").state)
    assert summary_claude is not None and summary_claude.split.human_wait == 30

    # Codex with an unreadable stale Antigravity ID neither downgrades earlier
    # Antigravity history nor adds question_waits, while still copying its own hook wait.
    stale_transcript.write_text("{corrupt\n", encoding="utf-8")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("CODEX_THREAD_ID", "87654321-4321-4321-8321-cba987654321")
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_codex")
    hook_file.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "terminal": "term_codex",
                        "session": "87654321-4321-4321-8321-cba987654321",
                        "harness": "codex",
                        "role": "worker",
                        "reason": "question",
                        "shown": "2026-12-25T20:52:00Z",
                        "answered": "2026-12-25T20:52:20Z",
                        "turn_ended": "2026-12-25T20:52:21Z",
                        "exited": "",
                        "copied": False,
                    }
                ],
                "checks": {},
                "wakes": [],
            }
        ),
        encoding="utf-8",
    )
    ws_codex = state.load(repo, "demo")
    ws_codex.state["execution"] = [
        r for r in ws_codex.state["execution"] if r.get("kind") != "run"
    ]
    state.save(ws_codex)
    assert _adlc(repo, "begin", "plan", "demo", "--tool", "codex") == 0
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:52:30Z")
    assert (
        _adlc(
            repo,
            "decide",
            "demo",
            "--question",
            "codex choice",
            "--decision",
            "option b",
            "--by",
            "user",
            "--class",
            "product",
        )
        == 0
    )
    ws_after_codex = state.load(repo, "demo")
    opened_codex = lifecycle.open_run(ws_after_codex.state)
    assert opened_codex is not None and "question_waits" not in opened_codex
    assert ws_after_codex.state["history"][0]["question_waits"] == "measured"
    waits_codex = [
        r for r in ws_after_codex.state["execution"] if r.get("kind") == "human-wait"
    ]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits_codex] == [
        ("2026-12-25T20:51:10Z", "2026-12-25T20:51:40Z", "approval"),
        ("2026-12-25T20:52:00Z", "2026-12-25T20:52:20Z", "question"),
    ]
    summary_codex = execution.summarize(ws_after_codex.state)
    assert summary_codex is not None and summary_codex.split.human_wait == 50

    # A bound non-Antigravity Lead also ignores a stale ANTIGRAVITY_CONVERSATION_ID
    # even when no competing Claude/Codex session variable is set.
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    ws_lead = state.load(repo, "demo")
    ws_lead.state["execution"] = [
        r for r in ws_lead.state["execution"] if r.get("kind") != "run"
    ]
    ws_lead.state["execution_mode"] = "lead"
    ws_lead.state["lead"] = {
        "owner": {
            "id": "lead-1",
            "tool": "claude-code",
            "model": "claude-opus-5-5",
            "provider": "anthropic",
            "effort": "high",
            "session_digest": "a" * 16,
        }
    }
    assert operator_record.sync_antigravity_waits(ws_lead, reason="approval") == ([], "")
    assert ws_lead.state["history"][0]["question_waits"] == "measured"


def test_ad734_question_waits_validator_refusal_with_control(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2: state.save refuses malformed or misplaced question_waits
    without modifying adlc.yml or timeline.md, and accepts each exact input once
    only the protected condition is corrected."""
    from adlc import lifecycle

    timeline_path = repo / "docs/features/demo/timeline.md"

    def assert_refused_without_write(mutated: dict[str, object]) -> None:
        ws_current = state.load(repo, "demo")
        before_record = ws_current.path.read_bytes()
        before_timeline = timeline_path.read_bytes()
        ws_bad = state.Workspace(ws_current.root, ws_current.slug, ws_current.path, mutated)
        with pytest.raises(StateError):
            state.save(ws_bad)
        assert ws_current.path.read_bytes() == before_record
        assert timeline_path.read_bytes() == before_timeline

    base_ws = state.load(repo, "demo")
    base = base_ws.state
    base["stage"] = "specification"
    base["history"] = [
        {
            **base["history"][0],
            "seq": 1,
            "stage": "specification",
            "tool": "antigravity",
            "question_waits": "measured",
        }
    ]
    base["execution"] = [
        {
            "seq": 2,
            "kind": "run",
            "started": "2026-12-25T21:00:00Z",
            "ended": None,
            "stage": "plan",
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "xhigh",
            "question_waits": "unavailable",
        }
    ]
    state.save(base_ws)

    # 1. Invalid value on run row -> control changes only the value to "measured".
    bad_val = {
        **state.load(repo, "demo").state,
        "execution": [{**base["execution"][0], "question_waits": "yes"}],
    }
    assert_refused_without_write(bad_val)
    ctrl_val = {
        **bad_val,
        "execution": [{**bad_val["execution"][0], "question_waits": "measured"}],
    }
    state.save(state.Workspace(repo, "demo", base_ws.path, ctrl_val))
    assert lifecycle.validate(state.load(repo, "demo").state) == []

    # 2. Misplaced question_waits on non-Antigravity history entry -> control removes only question_waits.
    bad_tool = {
        **state.load(repo, "demo").state,
        "history": [{**base["history"][0], "tool": "codex"}],
    }
    assert_refused_without_write(bad_tool)
    ctrl_tool_entry = {
        k: v for k, v in bad_tool["history"][0].items() if k != "question_waits"
    }
    state.save(
        state.Workspace(
            repo, "demo", base_ws.path, {**bad_tool, "history": [ctrl_tool_entry]}
        )
    )
    assert lifecycle.validate(state.load(repo, "demo").state) == []

    # 3. Misplaced question_waits on critic run row -> control keeps phases and removes only question_waits.
    critic_run = {
        **base["execution"][0],
        "stage": "code-review",
        "phases": ["ph1-first"],
        "question_waits": "unavailable",
    }
    bad_critic = {**state.load(repo, "demo").state, "execution": [critic_run]}
    assert_refused_without_write(bad_critic)
    ctrl_critic_run = {k: v for k, v in critic_run.items() if k != "question_waits"}
    state.save(
        state.Workspace(
            repo, "demo", base_ws.path, {**bad_critic, "execution": [ctrl_critic_run]}
        )
    )
    assert lifecycle.validate(state.load(repo, "demo").state) == []

    # 4. Invalid value on Antigravity resolution pass -> control changes only the value to "measured".
    review_entry = {
        "seq": 3,
        "stage": "spec-review",
        "started": "2026-12-25T21:05:00Z",
        "finished": "2026-12-25T21:06:00Z",
        "tool": "claude-code",
        "model": "claude-opus-5-5",
        "provider": "anthropic",
        "effort": "high",
        "base_commit": base["base_commit"],
        "verdict": "revise",
        "notes": "Review.",
        "review": "docs/features/demo/spec-review.md",
        "findings": ["F1"],
        "simplicity": "pass",
        "resolution": [
            {
                "seq": 4,
                "started": "2026-12-25T21:07:00Z",
                "finished": "2026-12-25T21:08:00Z",
                "tool": "antigravity",
                "model": "gemini-4-neon",
                "provider": "google",
                "effort": "xhigh",
                "base_commit": base["base_commit"],
                "tree": "unknown",
                "outcome": "revised",
                "summary": "Fixed.",
                "question_waits": "yes",
            }
        ],
    }
    bad_pass = {
        **state.load(repo, "demo").state,
        "stage": "spec-review",
        "execution": [],
        "history": [base["history"][0], review_entry],
    }
    assert_refused_without_write(bad_pass)
    ctrl_pass = {
        **bad_pass,
        "history": [
            base["history"][0],
            {
                **review_entry,
                "resolution": [
                    {**review_entry["resolution"][0], "question_waits": "measured"}
                ],
            },
        ],
    }
    state.save(state.Workspace(repo, "demo", base_ws.path, ctrl_pass))
    assert lifecycle.validate(state.load(repo, "demo").state) == []

    # 5. Malformed decision.question_waits -> control fixes only status to "unavailable".
    decision_base = {
        "id": state.next_id(state.load(repo, "demo").state, "D"),
        "at": "2026-12-25T21:09:00Z",
        "stage": "spec-review",
        "review": "",
        "question": "approval: approve the specification after spec-review; next: plan",
        "decision": "go",
        "decided_by": "user",
        "class": "product",
        "promoted": "",
    }
    bad_decision_state = {
        **state.load(repo, "demo").state,
        "decisions": [
            *state.load(repo, "demo").state.get("decisions", []),
            {
                **decision_base,
                "question_waits": {"status": "measured", "reason": "approval"},
            },
        ],
    }
    assert_refused_without_write(bad_decision_state)
    ctrl_decision_state = {
        **bad_decision_state,
        "decisions": [
            *bad_decision_state["decisions"][:-1],
            {
                **decision_base,
                "question_waits": {"status": "unavailable", "reason": "approval"},
            },
        ],
    }
    state.save(state.Workspace(repo, "demo", base_ws.path, ctrl_decision_state))
    assert lifecycle.validate(state.load(repo, "demo").state) == []

    # 6. Misplaced unmeasured_wait_seqs on an owned Codex Lead session -> both refusal
    # and single-condition control go through state.save with the bound writer active.
    import subprocess

    from adlc import collector, lead, runtime_identity, worker_observation

    lead_root = tmp_path.parent / f"{tmp_path.name}-owned-codex-lead"
    lead_root.mkdir(exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "demo", str(lead_root)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(lead_root),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "initial",
            "--allow-empty",
        ],
        check=True,
    )
    (lead_root / ".gitignore").write_text(".driver.json\n.lead.json\n.adlc-locks/\n")
    (lead_root / "docs/features/demo").mkdir(parents=True)
    saved = coordination.DriverState("demo", str(lead_root))
    saved.start = {
        "title": "Demo",
        "description": "Owned Codex Lead refusal proof",
        "execution_mode": "lead",
        "lead": {"tool": "codex", "model": "gpt-6.1-sol", "effort": "xhigh"},
    }
    saved.save(lead_root / "docs/features/demo" / coordination.STATE_FILE)
    session_id = "70000000-0000-4000-8000-000000000001"
    monkeypatch.setenv("CODEX_THREAD_ID", session_id)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_701")
    monkeypatch.setattr(lead, "update_card", lambda *a, **kw: None)
    monkeypatch.setattr(
        worker_observation, "manual_identity", lambda _tool: (701, "2026-12-25T20:00:00Z")
    )
    monkeypatch.setattr(
        worker_observation,
        "_processes",
        lambda: {701: (1, "2026-12-25T20:00:00Z", "codex")},
    )
    monkeypatch.setattr(collector, "own_session", lambda _tool: session_id)
    ident = runtime_identity.RuntimeIdentity("gpt-6.1-sol", "openai", "xhigh")
    monkeypatch.setattr(
        runtime_identity,
        "resolve",
        lambda *_a, **_kw: runtime_identity.Resolved(ident, "measured"),
    )
    monkeypatch.setattr(
        runtime_identity,
        "_measured",
        lambda *_a, **_kw: (ident, "measured", True),
    )
    lead.resume(lead_root, "demo")

    ws_lead = state.load(lead_root, "demo")
    lead_tl = lead_root / "docs/features/demo/timeline.md"
    before_lead_record = ws_lead.path.read_bytes()
    before_lead_timeline = lead_tl.read_bytes()
    ws_lead.state["lead"]["sessions"][0]["unmeasured_wait_seqs"] = [1]
    with pytest.raises(StateError):
        state.save(ws_lead)
    assert ws_lead.path.read_bytes() == before_lead_record
    assert lead_tl.read_bytes() == before_lead_timeline

    # Control: remove ONLY unmeasured_wait_seqs on the same owned Codex Lead -> state.save passes.
    ws_lead.state["lead"]["sessions"][0].pop("unmeasured_wait_seqs")
    state.save(ws_lead)
    assert lifecycle.validate(state.load(lead_root, "demo").state) == []


def test_ad734_antigravity_replacement_run_survives_readability_flips(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2, 5, 7 (AD-734): changing transcript readability on an
    Antigravity replacement run does not break run-intent checks, while a wrong
    run_seq is still refused."""
    from _coordination_double import PLAN, SLUG, FakeOrca, _adlc, _write

    from adlc import lifecycle

    ws = state.load(repo, SLUG)
    ws.state["created"] = "2026-12-25T20:50:00Z"
    ws.state["updated"] = "2026-12-25T20:51:00Z"
    ws.state["decisions"] = []
    ws.state["history"] = [
        {
            **ws.state["history"][0],
            "started": "2026-12-25T20:50:00Z",
            "finished": "2026-12-25T20:50:30Z",
        },
        {
            **ws.state["history"][1],
            "started": "2026-12-25T20:50:30Z",
            "finished": "2026-12-25T20:51:00Z",
        },
    ]
    ws.state["execution"] = []
    ws.state["runners"] = {"build": "antigravity", "review": ["claude-code"]}
    state.save(ws)

    agy_root = tmp_path.parent / f"{tmp_path.name}-agy"
    agy_root.mkdir(exist_ok=True)
    _, transcript = _antigravity_transcript_env(repo, agy_root, monkeypatch)
    _write_jsonl(transcript, [_planner_step(0)])
    monkeypatch.setattr(stage_selection, "which", lambda command: command)

    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = coordination.WorkerCoordinator(repo, SLUG, orca=FakeOrca())
    monkeypatch.setattr(orca_cli, "Orca", lambda: ctx.orca)
    assert (
        coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)["action"] == "await"
    )
    old = ctx.driver.assignment
    assert old is not None and old.tool == "antigravity"
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", old.terminal)
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", "antigravity") == 0
    assert (
        _adlc(
            repo,
            "question",
            "add",
            SLUG,
            "Proceed with plan?",
            "--class",
            "product",
            "--default",
            "Proceed",
        )
        == 0
    )
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    old = ctx.driver.assignment
    assert old is not None and old.run_seq
    old.report, old.report_outcome = "Interrupted", "failed"
    ctx.driver.save(ctx.state_path)
    ctx.orca.shown[old.dispatch_id] = replace(
        ctx.orca.dispatches[old.dispatch_id],
        state="failed",
        liveness="exited",
    )

    # Launch replacement Antigravity worker on a new terminal.
    assert (
        coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)["action"] == "await"
    )
    replacement = ctx.driver.assignment
    assert (
        replacement is not None
        and replacement.terminal != old.terminal
        and replacement.tool == "antigravity"
    )
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", replacement.terminal)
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

    # Replacement opens with readable transcript -> question_waits='measured'.
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:00:00Z")
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", "antigravity") == 0
    opened = lifecycle.open_run(state.load(repo, SLUG).state)
    assert opened is not None and opened["question_waits"] == "measured"

    # Corrupt transcript during the run -> decide flips open run to 'unavailable',
    # and require_replacement_run still accepts the same replacement run.
    transcript.write_text("{corrupt\n", encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:01:00Z")
    assert (
        _adlc(
            repo,
            "decide",
            SLUG,
            "--question",
            "scope detail",
            "--decision",
            "keep minimal",
            "--by",
            "user",
            "--class",
            "product",
        )
        == 0
    )
    after_corrupt = lifecycle.open_run(state.load(repo, SLUG).state)
    assert after_corrupt is not None and after_corrupt["question_waits"] == "unavailable"
    coordination.require_replacement_run(state.load(repo, SLUG))

    # Restore readable transcript with an answered wait -> finish and commit succeed.
    _write_jsonl(
        transcript,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T16:00:10-05:00\n"
                    "Completed At: 2026-12-25T16:00:50-05:00\n"
                    "A1: Keep minimal"
                ),
            },
        ],
    )
    _write(repo, f"docs/features/{SLUG}/plan.md", PLAN)
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:02:00Z")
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
            "antigravity",
            "--document",
            f"plan=docs/features/{SLUG}/plan.md",
        )
        == 0
    )
    assert _adlc(repo, "commit", SLUG, "--message", "plan(demo): recover plan") == 0

    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    replacement = ctx.driver.assignment
    assert replacement is not None
    # Refusal proof: wrong run_seq raises Stop without accepting or mutating driver state;
    # exact replacement run succeeds.
    before_driver = ctx.state_path.read_bytes()
    wrong_assignment = replace(replacement, run_seq=old.run_seq)
    with pytest.raises(coordination.Stop) as wrong_run:
        ctx._accept_completion_evidence(state.load(repo, SLUG), wrong_assignment)
    assert not isinstance(wrong_run.value, coordination.CommitPending)
    assert not wrong_assignment.accepted
    assert ctx.state_path.read_bytes() == before_driver
    ctx._accept_completion_evidence(state.load(repo, SLUG), replacement)
    assert replacement.accepted

    final_state = state.load(repo, SLUG).state
    assert final_state["history"][-1]["question_waits"] == "measured"
    waits = [r for r in final_state["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits] == [
        ("2026-12-25T21:00:10Z", "2026-12-25T21:00:50Z", "question")
    ]

    # F17: In coordinator mode with two distinct worker transcripts, if the first
    # author records an answer with an unreadable transcript and exits, the
    # replacement worker answering the pending question before `begin` and
    # completing a fresh run must keep the feature unavailable across answer,
    # begin, and completion while retaining only the replacement's 45s wait.
    from adlc import execution, kpi

    # Reset feature to approved spec-review and launch first worker on conv_old.
    ws_f17 = state.load(repo, SLUG)
    ws_f17.state["stage"] = "spec-review"
    ws_f17.state["history"] = ws_f17.state["history"][:2]
    ws_f17.state["decisions"] = [ws_f17.state["decisions"][0]]
    ws_f17.state["execution"] = []
    ws_f17.state["open_questions"] = []
    ws_f17.state["updated"] = "2026-12-25T21:05:00Z"
    ws_f17.state["documents"].pop("plan", None)
    state.save(ws_f17)
    (repo / f"docs/features/{SLUG}/plan.md").unlink(missing_ok=True)
    ctx.state_path.unlink(missing_ok=True)

    agy_f17 = tmp_path.parent / f"{tmp_path.name}-agy-f17"
    agy_f17.mkdir(exist_ok=True)
    _, t_old = _antigravity_transcript_env(
        repo, agy_f17, monkeypatch, conv_id="81000000-0000-4000-8000-000000000001"
    )
    _write_jsonl(t_old, [_planner_step(0)])

    ctx2 = coordination.WorkerCoordinator(repo, SLUG, orca=FakeOrca())
    monkeypatch.setattr(orca_cli, "Orca", lambda: ctx2.orca)
    assert (
        coordination.launch(repo, SLUG, orca=ctx2.orca, context=ctx2)["action"] == "await"
    )
    old2 = ctx2.driver.assignment
    assert old2 is not None and old2.tool == "antigravity"
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", old2.terminal)
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:06:00Z")
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", "antigravity") == 0

    # First author saves an answer while its transcript is unreadable, opens Q1, and exits.
    t_old.write_text("{corrupt\n", encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:06:30Z")
    assert (
        _adlc(
            repo,
            "decide",
            SLUG,
            "--question",
            "first worker choice",
            "--decision",
            "yes",
            "--by",
            "user",
            "--class",
            "product",
        )
        == 0
    )
    assert (
        _adlc(
            repo,
            "question",
            "add",
            SLUG,
            "Proceed after interruption?",
            "--class",
            "product",
            "--default",
            "Proceed",
        )
        == 0
    )
    ctx2.driver = coordination.DriverState.load(ctx2.state_path, SLUG, str(repo))
    old2 = ctx2.driver.assignment
    assert old2 is not None and old2.run_seq
    old2.report, old2.report_outcome = "Interrupted", "failed"
    ctx2.driver.save(ctx2.state_path)
    ctx2.orca.shown[old2.dispatch_id] = replace(
        ctx2.orca.dispatches[old2.dispatch_id],
        state="failed",
        liveness="exited",
    )

    # Replacement worker launches on a new terminal with a DIFFERENT readable transcript (45s wait).
    assert (
        coordination.launch(repo, SLUG, orca=ctx2.orca, context=ctx2)["action"] == "await"
    )
    rep2 = ctx2.driver.assignment
    assert rep2 is not None and rep2.terminal != old2.terminal
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", rep2.terminal)
    _, t_new = _antigravity_transcript_env(
        repo, agy_f17, monkeypatch, conv_id="81000000-0000-4000-8000-000000000002"
    )
    _write_jsonl(
        t_new,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T16:07:00-05:00\n"
                    "Completed At: 2026-12-25T16:07:45-05:00\n"
                    "A1: Proceed"
                ),
            },
        ],
    )
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:07:50Z")
    for identifier in old2.decision["question_ids"]:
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

    # After replacement answer (old run still open): unavailable, old run stays unavailable.
    after_ans = state.load(repo, SLUG).state
    assert lifecycle.open_run(after_ans)["question_waits"] == "unavailable"
    assert execution.summarize(after_ans).split.human_wait is None

    # After replacement begin (old run abandoned, new run opened): still unavailable.
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:08:00Z")
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", "antigravity") == 0
    after_begin = state.load(repo, SLUG).state
    assert execution.summarize(after_begin).split.human_wait is None

    # After replacement finish: still unavailable, with only the replacement's 45s wait visible.
    _write(repo, f"docs/features/{SLUG}/plan.md", PLAN)
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:09:00Z")
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "planned",
            "--notes",
            "Replacement plan",
            "--tool",
            "antigravity",
            "--document",
            f"plan=docs/features/{SLUG}/plan.md",
        )
        == 0
    )
    after_finish = state.load(repo, SLUG).state
    assert lifecycle.validate(after_finish) == []
    assert execution.summarize(after_finish).split.human_wait is None
    assert kpi.compute(after_finish).human_wait is None
    waits_f17 = [r for r in after_finish["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits_f17] == [
        ("2026-12-25T21:07:00Z", "2026-12-25T21:07:45Z", "question")
    ]

    # F18: Cross-harness coordinator replacement before `begin` uses the active
    # replacement terminal assignment rather than the interrupted open run's tool.
    from adlc import operator_record

    ws_f18 = state.load(repo, SLUG)
    ws_f18.state["stage"] = "spec-review"
    ws_f18.state["history"] = ws_f18.state["history"][:2]
    ws_f18.state["decisions"] = [ws_f18.state["decisions"][0]]
    ws_f18.state["execution"] = []
    ws_f18.state["open_questions"] = []
    ws_f18.state["updated"] = "2026-12-25T21:10:00Z"
    ws_f18.state["documents"].pop("plan", None)
    ws_f18.state["runners"] = {"build": "antigravity", "review": ["claude-code"]}
    state.save(ws_f18)
    (repo / f"docs/features/{SLUG}/plan.md").unlink(missing_ok=True)
    ctx2.state_path.unlink(missing_ok=True)

    # 1. Antigravity opens plan cleanly (measured) and exits with Q1 pending ->
    # Codex replacement answers Q1 before `begin` with a 30s hook entry.
    _write_jsonl(t_new, [_planner_step(0)])
    ctx3 = coordination.WorkerCoordinator(repo, SLUG, orca=FakeOrca())
    monkeypatch.setattr(orca_cli, "Orca", lambda: ctx3.orca)
    assert coordination.launch(repo, SLUG, orca=ctx3.orca, context=ctx3)["action"] == "await"
    old3 = ctx3.driver.assignment
    assert old3 is not None and old3.tool == "antigravity"
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", old3.terminal)
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:11:00Z")
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", "antigravity") == 0
    assert (
        _adlc(
            repo,
            "question",
            "add",
            SLUG,
            "Switch to Codex?",
            "--class",
            "product",
            "--default",
            "Proceed",
        )
        == 0
    )
    ctx3.driver = coordination.DriverState.load(ctx3.state_path, SLUG, str(repo))
    old3 = ctx3.driver.assignment
    assert old3 is not None and old3.run_seq
    old3.report, old3.report_outcome = "Interrupted", "failed"
    ctx3.driver.save(ctx3.state_path)
    ctx3.orca.shown[old3.dispatch_id] = replace(
        ctx3.orca.dispatches[old3.dispatch_id],
        state="failed",
        liveness="exited",
    )

    # Switch build runner to codex so recovery selects Codex as the replacement.
    ws_switch = state.load(repo, SLUG)
    ws_switch.state["runners"] = {"build": "codex", "review": ["claude-code"]}
    state.save(ws_switch)
    assert coordination.launch(repo, SLUG, orca=ctx3.orca, context=ctx3)["action"] == "await"
    rep3 = ctx3.driver.assignment
    assert rep3 is not None and rep3.tool == "codex" and rep3.terminal != old3.terminal

    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    monkeypatch.setenv("ADLC_LAUNCH_TOOL", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "82000000-0000-4000-8000-000000000001")
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", rep3.terminal)
    hook_f18 = operator_record.record_path(repo, SLUG)
    hook_f18.parent.mkdir(parents=True, exist_ok=True)
    hook_f18.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "terminal": rep3.terminal,
                        "session": "82000000-0000-4000-8000-000000000001",
                        "harness": "codex",
                        "role": "worker",
                        "reason": "question",
                        "shown": "2026-12-25T21:11:10Z",
                        "answered": "2026-12-25T21:11:40Z",
                        "turn_ended": "2026-12-25T21:11:41Z",
                        "exited": "",
                        "copied": False,
                    }
                ],
                "checks": {},
                "wakes": [],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:11:45Z")
    for identifier in old3.decision["question_ids"]:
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

    # Immediately after Codex replacement answers: no gap on decision, 30s hook copied, total measured 30s.
    after_codex_ans = state.load(repo, SLUG).state
    assert "question_waits" not in after_codex_ans["decisions"][-1]
    assert execution.summarize(after_codex_ans).split.human_wait == 30
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:12:00Z")
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", "codex") == 0
    _write(repo, f"docs/features/{SLUG}/plan.md", PLAN)
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:13:00Z")
    assert (
        _adlc(
            repo,
            "finish",
            SLUG,
            "--verdict",
            "planned",
            "--notes",
            "Codex replacement plan",
            "--tool",
            "codex",
            "--document",
            f"plan=docs/features/{SLUG}/plan.md",
        )
        == 0
    )
    after_codex_done = state.load(repo, SLUG).state
    assert execution.summarize(after_codex_done).split.human_wait == 30
    assert kpi.compute(after_codex_done).human_wait == 30

    # 2. Reverse coordinator transfer: Codex opens plan + Q1 and exits -> Antigravity
    # replacement answers Q1 before `begin` and reads its own 35s transcript wait immediately.
    ws_f18_rev = state.load(repo, SLUG)
    ws_f18_rev.state["stage"] = "spec-review"
    ws_f18_rev.state["history"] = ws_f18_rev.state["history"][:2]
    ws_f18_rev.state["decisions"] = [ws_f18_rev.state["decisions"][0]]
    ws_f18_rev.state["execution"] = []
    ws_f18_rev.state["open_questions"] = []
    ws_f18_rev.state["updated"] = "2026-12-25T21:14:00Z"
    ws_f18_rev.state["documents"].pop("plan", None)
    ws_f18_rev.state["runners"] = {"build": "codex", "review": ["claude-code"]}
    state.save(ws_f18_rev)
    (repo / f"docs/features/{SLUG}/plan.md").unlink(missing_ok=True)
    ctx3.state_path.unlink(missing_ok=True)

    ctx4 = coordination.WorkerCoordinator(repo, SLUG, orca=FakeOrca())
    monkeypatch.setattr(orca_cli, "Orca", lambda: ctx4.orca)
    assert coordination.launch(repo, SLUG, orca=ctx4.orca, context=ctx4)["action"] == "await"
    old4 = ctx4.driver.assignment
    assert old4 is not None and old4.tool == "codex"
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", old4.terminal)
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:15:00Z")
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", "codex") == 0
    assert (
        _adlc(
            repo,
            "question",
            "add",
            SLUG,
            "Switch to Antigravity?",
            "--class",
            "product",
            "--default",
            "Proceed",
        )
        == 0
    )
    ctx4.driver = coordination.DriverState.load(ctx4.state_path, SLUG, str(repo))
    old4 = ctx4.driver.assignment
    assert old4 is not None and old4.run_seq
    old4.report, old4.report_outcome = "Interrupted", "failed"
    ctx4.driver.save(ctx4.state_path)
    ctx4.orca.shown[old4.dispatch_id] = replace(
        ctx4.orca.dispatches[old4.dispatch_id],
        state="failed",
        liveness="exited",
    )

    ws_sw4 = state.load(repo, SLUG)
    ws_sw4.state["runners"] = {"build": "antigravity", "review": ["claude-code"]}
    state.save(ws_sw4)
    assert coordination.launch(repo, SLUG, orca=ctx4.orca, context=ctx4)["action"] == "await"
    rep4 = ctx4.driver.assignment
    assert rep4 is not None and rep4.tool == "antigravity" and rep4.terminal != old4.terminal

    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", rep4.terminal)
    _, t_ag4 = _antigravity_transcript_env(
        repo, agy_f17, monkeypatch, conv_id="82000000-0000-4000-8000-000000000002"
    )
    _write_jsonl(
        t_ag4,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T16:15:10-05:00\n"
                    "Completed At: 2026-12-25T16:15:45-05:00\n"
                    "A1: Proceed"
                ),
            },
        ],
    )
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T21:15:50Z")
    for identifier in old4.decision["question_ids"]:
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
    after_ag_ans = state.load(repo, SLUG).state
    assert [(r["started"], r["ended"], r["reason"]) for r in after_ag_ans["execution"] if r.get("kind") == "human-wait"] == [
        ("2026-12-25T21:15:10Z", "2026-12-25T21:15:45Z", "question")
    ]
    assert execution.summarize(after_ag_ans).split.human_wait == 35


def test_ad734_antigravity_two_session_handover_preserves_waits_and_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2, 7 (AD-734): continuing an open Antigravity Lead run across
    two sessions reconciles the departing session's waits, preserves an
    unreadable departing session's gap across handover, and still lets one
    session recover when rereading its own complete transcript."""
    import sqlite3
    import subprocess

    from _coordination_double import PLAN

    from adlc import execution, lead, lifecycle, worker_observation

    def init_lead_repo(name: str) -> tuple[Path, Path, Path]:
        root = tmp_path / name
        subprocess.run(["git", "init", "-q", "-b", "demo", str(root)], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "initial",
                "--allow-empty",
            ],
            check=True,
        )
        (root / ".gitignore").write_text(".driver.json\n.lead.json\n.adlc-locks/\n")
        feature_dir = root / "docs/features/demo"
        feature_dir.mkdir(parents=True)
        saved = coordination.DriverState("demo", str(root))
        saved.start = {
            "title": "Demo",
            "description": "Handover test",
            "execution_mode": "lead",
            "lead": {
                "tool": "antigravity",
                "model": "gemini-4-neon",
                "effort": "xhigh",
            },
        }
        saved.save(feature_dir / coordination.STATE_FILE)
        app_dir = tmp_path / f"agy-{name}"
        app_dir.mkdir()
        db_path = app_dir / "conversation_summaries.db"
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "CREATE TABLE conversation_summaries "
                "(conversation_id TEXT PRIMARY KEY, workspace_uris TEXT NOT NULL)"
            )
        return root, app_dir, db_path

    def activate_session(
        root: Path,
        app_dir: Path,
        db_path: Path,
        conv_id: str,
        pid: int,
        steps: list[dict[str, object]],
    ) -> Path:
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?)",
                (conv_id, json.dumps([root.resolve().as_uri()])),
            )
        tpath = (
            app_dir / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
        )
        tpath.parent.mkdir(parents=True, exist_ok=True)
        _write_jsonl(tpath, steps)
        monkeypatch.setenv("ANTIGRAVITY_APP_DATA_DIR", str(app_dir))
        monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", conv_id)
        monkeypatch.setenv("ORCA_TERMINAL_HANDLE", f"term_{pid}")
        monkeypatch.setattr(
            worker_observation, "manual_identity", lambda _tool: (pid, "2026-12-25T20:00:00Z")
        )
        monkeypatch.setattr(
            worker_observation,
            "_processes",
            lambda: {pid: (1, "2026-12-25T20:00:00Z", "antigravity")},
        )
        return tpath

    monkeypatch.setattr(lead, "update_card", lambda *args, **kwargs: None)
    monkeypatch.setattr(lead, "collect_owner_usage", lambda *args, **kwargs: None)
    monkeypatch.delenv("ADLC_LAUNCH_TOOL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_MODEL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_EFFORT", raising=False)

    def seed_spec_and_open_plan(root: Path) -> None:
        ws = state.load(root, "demo")
        ws.state.update(
            created="2026-12-25T20:50:00Z",
            risk="low",
            stage="specification",
            workflow={"route": "plan", "stops": "no-stops"},
        )
        ws.state["history"] = [
            {
                "seq": 1,
                "stage": "specification",
                "started": "2026-12-25T20:50:00Z",
                "finished": "2026-12-25T20:51:00Z",
                "tool": "antigravity",
                "model": "gemini-4-neon",
                "provider": "google",
                "effort": "xhigh",
                "base_commit": state.head(root),
                "verdict": "done",
                "notes": "Spec.",
                "question_waits": "measured",
            }
        ]
        state.save(ws)
        monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:52:00Z")
        assert control.main(["begin", "plan", "demo", "--tool", "antigravity"], root=root) == 0

    def finish_plan(root: Path, at: str) -> None:
        (root / "docs/features/demo/plan.md").write_text(PLAN, encoding="utf-8")
        monkeypatch.setattr(state, "now", lambda: at)
        assert (
            control.main(
                [
                    "finish",
                    "demo",
                    "--tool",
                    "antigravity",
                    "--verdict",
                    "done",
                    "--notes",
                    "Plan ready.",
                    "--document",
                    "plan=docs/features/demo/plan.md",
                ],
                root=root,
            )
            == 0
        )

    # Case A: Session A becomes unreadable during open run -> handover to readable
    # Session B keeps question_waits='unavailable' while still copying B's wait.
    root_a, app_a, db_a = init_lead_repo("handover-gap")
    t_a1 = activate_session(
        root_a, app_a, db_a, "10000000-0000-4000-8000-000000000001", 101, [_planner_step(0)]
    )
    lead.resume(root_a, "demo")
    seed_spec_and_open_plan(root_a)
    t_a1.write_text("{corrupt\n", encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:53:00Z")
    assert (
        control.main(
            [
                "decide",
                "demo",
                "--question",
                "session A choice",
                "--decision",
                "yes",
                "--by",
                "user",
                "--class",
                "product",
            ],
            root=root_a,
        )
        == 0
    )
    assert lifecycle.open_run(state.load(root_a, "demo").state)["question_waits"] == "unavailable"

    # Session B takes over with a readable transcript containing a 45s wait.
    activate_session(
        root_a,
        app_a,
        db_a,
        "10000000-0000-4000-8000-000000000002",
        102,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:54:00-05:00\n"
                    "Completed At: 2026-12-25T15:54:45-05:00\n"
                    "A1: Session B answer"
                ),
            },
        ],
    )
    lead.resume(root_a, "demo")
    finish_plan(root_a, "2026-12-25T20:55:00Z")

    reloaded_a = state.load(root_a, "demo").state
    assert reloaded_a["history"][-1]["question_waits"] == "unavailable"
    waits_a = [r for r in reloaded_a["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits_a] == [
        ("2026-12-25T20:54:00Z", "2026-12-25T20:54:45Z", "question")
    ]
    summary_a = execution.summarize(reloaded_a)
    assert summary_a is not None and summary_a.split.human_wait is None

    # Case B (F2 + F11): Session A has an unsaved 60s wait when it exits -> lead.resume
    # reconciles Session A's transcript before switching (no unmeasured_wait_seqs).
    # Session B then hits a temporary read failure on decide, later recovers its complete
    # transcript with a 30s wait on finish, and both intervals total 90s measured.
    root_b, app_b, db_b = init_lead_repo("handover-measured")
    t_b1 = activate_session(
        root_b, app_b, db_b, "20000000-0000-4000-8000-000000000001", 201, [_planner_step(0)]
    )
    lead.resume(root_b, "demo")
    seed_spec_and_open_plan(root_b)
    _write_jsonl(
        t_b1,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:52:10-05:00\n"
                    "Completed At: 2026-12-25T15:53:10-05:00\n"
                    "A1: Session A answer before exit"
                ),
            },
        ],
    )
    t_b2 = activate_session(
        root_b, app_b, db_b, "20000000-0000-4000-8000-000000000002", 202, [_planner_step(0)]
    )
    lead.resume(root_b, "demo")
    assert "unmeasured_wait_seqs" not in state.load(root_b, "demo").state["lead"]["sessions"][0]

    # Temporary read failure in Session B marks the open run unavailable on decide.
    t_b2.write_text("{corrupt\n", encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:53:30Z")
    assert (
        control.main(
            [
                "decide",
                "demo",
                "--question",
                "session B transient fail",
                "--decision",
                "continue",
                "--by",
                "user",
                "--class",
                "product",
            ],
            root=root_b,
        )
        == 0
    )
    assert lifecycle.open_run(state.load(root_b, "demo").state)["question_waits"] == "unavailable"

    # Session B's complete transcript recovers before finish -> measured 90s total.
    _write_jsonl(
        t_b2,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:54:00-05:00\n"
                    "Completed At: 2026-12-25T15:54:30-05:00\n"
                    "A1: Session B answer"
                ),
            },
        ],
    )
    finish_plan(root_b, "2026-12-25T20:55:00Z")

    reloaded_b = state.load(root_b, "demo").state
    assert reloaded_b["history"][-1]["question_waits"] == "measured"
    waits_b = [r for r in reloaded_b["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits_b] == [
        ("2026-12-25T20:52:10Z", "2026-12-25T20:53:10Z", "question"),
        ("2026-12-25T20:54:00Z", "2026-12-25T20:54:30Z", "question"),
    ]
    summary_b = execution.summarize(reloaded_b)
    assert summary_b is not None and summary_b.split.human_wait == 90

    # Case C: Single session alone recovers from a temporary transcript read failure.
    root_c, app_c, db_c = init_lead_repo("single-session-recovery")
    t_c1 = activate_session(
        root_c, app_c, db_c, "30000000-0000-4000-8000-000000000001", 301, [_planner_step(0)]
    )
    lead.resume(root_c, "demo")
    seed_spec_and_open_plan(root_c)
    t_c1.write_text("{corrupt\n", encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:53:00Z")
    assert (
        control.main(
            [
                "decide",
                "demo",
                "--question",
                "temporary unreadable",
                "--decision",
                "ok",
                "--by",
                "user",
                "--class",
                "product",
            ],
            root=root_c,
        )
        == 0
    )
    assert lifecycle.open_run(state.load(root_c, "demo").state)["question_waits"] == "unavailable"
    _write_jsonl(
        t_c1,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:52:10-05:00\n"
                    "Completed At: 2026-12-25T15:53:00-05:00\n"
                    "A1: Recovered complete session"
                ),
            },
        ],
    )
    finish_plan(root_c, "2026-12-25T20:54:00Z")
    reloaded_c = state.load(root_c, "demo").state
    assert reloaded_c["history"][-1]["question_waits"] == "measured"
    summary_c = execution.summarize(reloaded_c)
    assert summary_c is not None and summary_c.split.human_wait == 50

    # Case D (F9): Between-stage handover with an owed approval preserves the
    # departing session's answered approval dialog without recording the decision
    # or duplicating the wait when the replacement session runs `approve`.
    root_d, app_d, db_d = init_lead_repo("handover-between-stages")
    t_d1 = activate_session(
        root_d, app_d, db_d, "40000000-0000-4000-8000-000000000001", 401, [_planner_step(0)]
    )
    lead.resume(root_d, "demo")
    ws_d = state.load(root_d, "demo")
    ws_d.state.update(
        created="2026-12-25T20:50:00Z",
        updated="2026-12-25T20:52:00Z",
        risk="low",
        stage="spec-review",
        workflow={"route": "plan-reviewed", "stops": "every-stop"},
    )
    ws_d.state["history"] = [
        {
            "seq": 1,
            "stage": "specification",
            "started": "2026-12-25T20:50:00Z",
            "finished": "2026-12-25T20:51:00Z",
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "xhigh",
            "base_commit": state.head(root_d),
            "verdict": "done",
            "notes": "Spec.",
            "question_waits": "measured",
        },
        {
            "seq": 2,
            "stage": "spec-review",
            "started": "2026-12-25T20:51:00Z",
            "finished": "2026-12-25T20:52:00Z",
            "tool": "claude-code",
            "model": "claude-opus-5-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": state.head(root_d),
            "verdict": "approve",
            "notes": "Approved.",
            "review": "docs/features/demo/spec-review.md",
            "findings": [],
            "simplicity": "pass",
        },
    ]
    (root_d / "docs/features/demo/spec-review.md").write_text(
        "# Spec review — demo\n\n## Findings\n\nNone.\n\n## Verdict\n\napprove\n",
        encoding="utf-8",
    )
    state.save(ws_d)
    assert control.approval_owed(state.load(root_d, "demo").state)
    _write_jsonl(
        t_d1,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:52:10-05:00\n"
                    "Completed At: 2026-12-25T15:52:50-05:00\n"
                    "A1: Approve spec"
                ),
            },
        ],
    )
    activate_session(
        root_d, app_d, db_d, "40000000-0000-4000-8000-000000000002", 402, [_planner_step(0)]
    )
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:52:55Z")
    lead.resume(root_d, "demo")
    after_handover_d = state.load(root_d, "demo").state
    assert control.approval_owed(after_handover_d)
    waits_d1 = [r for r in after_handover_d["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits_d1] == [
        ("2026-12-25T20:52:10Z", "2026-12-25T20:52:50Z", "approval")
    ]
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:53:00Z")
    assert control.main(["approve", "demo", "--answer", "go"], root=root_d) == 0
    reloaded_d = state.load(root_d, "demo").state
    assert not control.approval_owed(reloaded_d)
    waits_d2 = [r for r in reloaded_d["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits_d2] == [
        ("2026-12-25T20:52:10Z", "2026-12-25T20:52:50Z", "approval")
    ]

    # Case D2 (F9 confirmation): Between-stage handover with confirmation_unanswered
    # preserves the departing session's answered confirmation dialog with reason='confirmation'.
    root_d2, app_d2, db_d2 = init_lead_repo("handover-between-confirm")
    t_d2 = activate_session(
        root_d2, app_d2, db_d2, "45000000-0000-4000-8000-000000000001", 451, [_planner_step(0)]
    )
    lead.resume(root_d2, "demo")
    ws_d2 = state.load(root_d2, "demo")
    ws_d2.state.update(
        created="2026-12-25T20:50:00Z",
        updated="2026-12-25T20:51:00Z",
        risk="low",
        stage="specification",
        workflow={"route": "plan", "stops": "start-only"},
    )
    ws_d2.state["history"] = [
        {
            "seq": 1,
            "stage": "specification",
            "started": "2026-12-25T20:50:00Z",
            "finished": "2026-12-25T20:51:00Z",
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "xhigh",
            "base_commit": state.head(root_d2),
            "verdict": "done",
            "notes": "Spec.",
            "question_waits": "measured",
            "confirmation": True,
        }
    ]
    ws_d2.state["decisions"] = [
        {
            "id": "D1",
            "at": "2026-12-25T20:50:55Z",
            "stage": "specification",
            "review": "",
            "question": "direction check: confirm",
            "decision": "go",
            "decided_by": "user",
            "class": "product",
            "promoted": "",
        }
    ]
    state.save(ws_d2)
    assert control.confirmation_unanswered(state.load(root_d2, "demo").state)
    _write_jsonl(
        t_d2,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:51:10-05:00\n"
                    "Completed At: 2026-12-25T15:51:45-05:00\n"
                    "A1: Confirm workflow"
                ),
            },
        ],
    )
    activate_session(
        root_d2, app_d2, db_d2, "45000000-0000-4000-8000-000000000002", 452, [_planner_step(0)]
    )
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:51:50Z")
    lead.resume(root_d2, "demo")
    after_handover_d2 = state.load(root_d2, "demo").state
    assert control.confirmation_unanswered(after_handover_d2)
    waits_d2_pre = [r for r in after_handover_d2["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits_d2_pre] == [
        ("2026-12-25T20:51:10Z", "2026-12-25T20:51:45Z", "confirmation")
    ]
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:51:55Z")
    assert control.main(["confirm", "demo"], root=root_d2) == 0
    reloaded_d2 = state.load(root_d2, "demo").state
    assert not control.confirmation_unanswered(reloaded_d2)
    waits_d2_post = [r for r in reloaded_d2["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits_d2_post] == [
        ("2026-12-25T20:51:10Z", "2026-12-25T20:51:45Z", "confirmation")
    ]

    # Case E (F10): Mixed-harness replacement (Antigravity -> Codex unreadable and
    # Antigravity -> Claude Code readable) preserves hook-only entries and exact availability.
    from adlc import collector, kpi, operator_record, runtime_identity

    def switch_to_non_antigravity_lead(
        root: Path,
        *,
        tool: str,
        model: str,
        provider: str,
        effort: str,
        session_id: str,
        pid: int,
        reserve: bool = True,
    ) -> None:
        if reserve:
            ws_now = state.load(root, "demo")
            runtime = lead.local(ws_now)
            runtime["reservation"] = {"tool": tool, "model": model, "effort": effort}
            lead.save_local(ws_now, runtime)
        monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
        monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
        monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
        env_key = "CODEX_THREAD_ID" if tool == "codex" else "CLAUDE_CODE_SESSION_ID"
        monkeypatch.setenv(env_key, session_id)
        monkeypatch.setenv("ORCA_TERMINAL_HANDLE", f"term_{pid}")
        monkeypatch.setattr(
            worker_observation, "manual_identity", lambda _tool: (pid, "2026-12-25T20:00:00Z")
        )
        monkeypatch.setattr(
            worker_observation,
            "_processes",
            lambda: {pid: (1, "2026-12-25T20:00:00Z", tool)},
        )
        monkeypatch.setattr(collector, "own_session", lambda _tool: session_id)
        ident = runtime_identity.RuntimeIdentity(model, provider, effort)
        monkeypatch.setattr(
            runtime_identity,
            "resolve",
            lambda *_a, **_kw: runtime_identity.Resolved(ident, "measured"),
        )
        monkeypatch.setattr(
            runtime_identity,
            "_measured",
            lambda *_a, **_kw: (ident, "measured", True),
        )
        lead.resume(root, "demo")

    # E1: Unreadable Antigravity Session A hands over open plan to Codex -> unavailable.
    root_e1, app_e1, db_e1 = init_lead_repo("handover-mixed-unreadable")
    t_e1 = activate_session(
        root_e1, app_e1, db_e1, "50000000-0000-4000-8000-000000000001", 501, [_planner_step(0)]
    )
    lead.resume(root_e1, "demo")
    seed_spec_and_open_plan(root_e1)
    open_seq_e1 = lifecycle.open_run(state.load(root_e1, "demo").state)["seq"]
    t_e1.write_text("{corrupt\n", encoding="utf-8")
    switch_to_non_antigravity_lead(
        root_e1,
        tool="codex",
        model="gpt-6.1-sol",
        provider="openai",
        effort="xhigh",
        session_id="50000000-0000-4000-8000-000000000002",
        pid=502,
    )
    hook_e1 = operator_record.record_path(root_e1, "demo")
    hook_e1.parent.mkdir(parents=True, exist_ok=True)
    hook_e1.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "terminal": "term_502",
                        "session": "50000000-0000-4000-8000-000000000002",
                        "harness": "codex",
                        "role": "worker",
                        "reason": "question",
                        "shown": "2026-12-25T20:53:00Z",
                        "answered": "2026-12-25T20:53:25Z",
                        "turn_ended": "2026-12-25T20:53:26Z",
                        "exited": "",
                        "copied": False,
                    }
                ],
                "checks": {},
                "wakes": [],
            }
        ),
        encoding="utf-8",
    )
    (root_e1 / "docs/features/demo/plan.md").write_text(PLAN, encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:55:00Z")
    assert (
        control.main(
            [
                "finish",
                "demo",
                "--tool",
                "codex",
                "--verdict",
                "done",
                "--notes",
                "Codex finished.",
                "--document",
                "plan=docs/features/demo/plan.md",
            ],
            root=root_e1,
        )
        == 0
    )
    reloaded_e1 = state.load(root_e1, "demo").state
    plan_e1 = reloaded_e1["history"][-1]
    assert plan_e1["tool"] == "codex" and "question_waits" not in plan_e1
    assert open_seq_e1 in reloaded_e1["lead"]["sessions"][0]["unmeasured_wait_seqs"]
    assert plan_e1["seq"] in reloaded_e1["lead"]["sessions"][0]["unmeasured_wait_seqs"]
    assert lifecycle.validate(reloaded_e1) == []
    summary_e1 = execution.summarize(reloaded_e1)
    assert summary_e1 is not None and summary_e1.split.human_wait is None
    assert kpi.compute(reloaded_e1).human_wait is None
    plan_run_e1 = next(r for r in summary_e1.runs if r.label == "plan")
    assert plan_run_e1.split.human_wait is None

    # Restore real runtime_identity helpers before starting E2 Antigravity session.
    monkeypatch.undo()
    monkeypatch.setattr(lead, "update_card", lambda *args, **kwargs: None)
    monkeypatch.setattr(lead, "collect_owner_usage", lambda *args, **kwargs: None)
    monkeypatch.delenv("ADLC_LAUNCH_TOOL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_MODEL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_EFFORT", raising=False)

    # E2: Readable Antigravity Session A (60s wait) hands over open plan to Claude Code
    # (25s hook wait) -> measured 85s total with hook-only Claude Code entry.
    root_e2, app_e2, db_e2 = init_lead_repo("handover-mixed-measured")
    t_e2 = activate_session(
        root_e2, app_e2, db_e2, "60000000-0000-4000-8000-000000000001", 601, [_planner_step(0)]
    )
    lead.resume(root_e2, "demo")
    seed_spec_and_open_plan(root_e2)
    _write_jsonl(
        t_e2,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:52:10-05:00\n"
                    "Completed At: 2026-12-25T15:53:10-05:00\n"
                    "A1: Antigravity wait before Claude handover"
                ),
            },
        ],
    )
    switch_to_non_antigravity_lead(
        root_e2,
        tool="claude-code",
        model="claude-opus-5-5",
        provider="anthropic",
        effort="high",
        session_id="60000000-0000-4000-8000-000000000002",
        pid=602,
    )
    hook_e2 = operator_record.record_path(root_e2, "demo")
    hook_e2.parent.mkdir(parents=True, exist_ok=True)
    hook_e2.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "terminal": "term_602",
                        "session": "60000000-0000-4000-8000-000000000002",
                        "harness": "claude-code",
                        "role": "worker",
                        "reason": "question",
                        "shown": "2026-12-25T20:53:30Z",
                        "answered": "2026-12-25T20:53:55Z",
                        "turn_ended": "2026-12-25T20:53:56Z",
                        "exited": "",
                        "copied": False,
                    }
                ],
                "checks": {},
                "wakes": [],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:54:00Z")
    assert (
        control.main(
            [
                "decide",
                "demo",
                "--question",
                "claude-code question",
                "--decision",
                "proceed",
                "--by",
                "user",
                "--class",
                "product",
            ],
            root=root_e2,
        )
        == 0
    )
    (root_e2 / "docs/features/demo/plan.md").write_text(PLAN, encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:55:00Z")
    assert (
        control.main(
            [
                "finish",
                "demo",
                "--tool",
                "claude-code",
                "--verdict",
                "done",
                "--notes",
                "Claude finished.",
                "--document",
                "plan=docs/features/demo/plan.md",
            ],
            root=root_e2,
        )
        == 0
    )
    reloaded_e2 = state.load(root_e2, "demo").state
    plan_e2 = reloaded_e2["history"][-1]
    assert plan_e2["tool"] == "claude-code" and "question_waits" not in plan_e2
    assert "unmeasured_wait_seqs" not in reloaded_e2["lead"]["sessions"][0]
    assert lifecycle.validate(reloaded_e2) == []
    waits_e2 = [r for r in reloaded_e2["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits_e2] == [
        ("2026-12-25T20:52:10Z", "2026-12-25T20:53:10Z", "question"),
        ("2026-12-25T20:53:30Z", "2026-12-25T20:53:55Z", "question"),
    ]
    summary_e2 = execution.summarize(reloaded_e2)
    assert summary_e2 is not None and summary_e2.split.human_wait == 85
    assert kpi.compute(reloaded_e2).human_wait == 85

    # Case F (F12): Reverse mixed-harness transfer (Codex Lead -> Antigravity replacement)
    # on both an open Codex run and a between-stage confirmation after Codex specification.
    def init_codex_lead_repo(name: str) -> tuple[Path, Path, Path]:
        root = tmp_path / name
        subprocess.run(["git", "init", "-q", "-b", "demo", str(root)], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "initial",
                "--allow-empty",
            ],
            check=True,
        )
        (root / ".gitignore").write_text(".driver.json\n.lead.json\n.adlc-locks/\n")
        feature_dir = root / "docs/features/demo"
        feature_dir.mkdir(parents=True)
        saved = coordination.DriverState("demo", str(root))
        saved.start = {
            "title": "Demo",
            "description": "Reverse mixed handover test",
            "execution_mode": "lead",
            "lead": {"tool": "codex", "model": "gpt-6.1-sol", "effort": "xhigh"},
        }
        saved.save(feature_dir / coordination.STATE_FILE)
        app_dir = tmp_path / f"agy-{name}"
        app_dir.mkdir()
        db_path = app_dir / "conversation_summaries.db"
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "CREATE TABLE conversation_summaries "
                "(conversation_id TEXT PRIMARY KEY, workspace_uris TEXT NOT NULL)"
            )
        return root, app_dir, db_path

    # F1: Codex opens `plan`, Antigravity takes over, loses transcript on `decide` ->
    # immediate reload shows unavailable (Codex run untouched); restoring same session recovers.
    root_f1, app_f1, db_f1 = init_codex_lead_repo("handover-codex-to-ag-open")
    monkeypatch.undo()
    monkeypatch.setattr(lead, "update_card", lambda *args, **kwargs: None)
    monkeypatch.setattr(lead, "collect_owner_usage", lambda *args, **kwargs: None)
    monkeypatch.delenv("ADLC_LAUNCH_TOOL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_MODEL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_EFFORT", raising=False)
    switch_to_non_antigravity_lead(
        root_f1,
        tool="codex",
        model="gpt-6.1-sol",
        provider="openai",
        effort="xhigh",
        session_id="71000000-0000-4000-8000-000000000001",
        pid=711,
        reserve=False,
    )
    ws_f1 = state.load(root_f1, "demo")
    ws_f1.state.update(
        created="2026-12-25T20:50:00Z",
        updated="2026-12-25T20:51:00Z",
        risk="low",
        stage="specification",
        workflow={"route": "plan", "stops": "no-stops"},
    )
    ws_f1.state["history"] = [
        {
            "seq": 1,
            "stage": "specification",
            "started": "2026-12-25T20:50:00Z",
            "finished": "2026-12-25T20:51:00Z",
            "tool": "codex",
            "model": "gpt-6.1-sol",
            "provider": "openai",
            "effort": "xhigh",
            "base_commit": state.head(root_f1),
            "verdict": "done",
            "notes": "Codex spec.",
        }
    ]
    state.save(ws_f1)
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:52:00Z")
    assert control.main(["begin", "plan", "demo", "--tool", "codex"], root=root_f1) == 0
    codex_run_seq = lifecycle.open_run(state.load(root_f1, "demo").state)["seq"]

    # Reserve Antigravity replacement and claim the open Codex plan run.
    ws_f1_res = state.load(root_f1, "demo")
    rt_f1 = lead.local(ws_f1_res)
    rt_f1["reservation"] = {
        "tool": "antigravity",
        "model": "gemini-4-neon",
        "effort": "xhigh",
    }
    lead.save_local(ws_f1_res, rt_f1)
    monkeypatch.undo()
    monkeypatch.setattr(lead, "update_card", lambda *args, **kwargs: None)
    monkeypatch.setattr(lead, "collect_owner_usage", lambda *args, **kwargs: None)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_TOOL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_MODEL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_EFFORT", raising=False)
    t_f1 = activate_session(
        root_f1, app_f1, db_f1, "71000000-0000-4000-8000-000000000002", 712, [_planner_step(0)]
    )
    lead.resume(root_f1, "demo")

    # Antigravity loses access to transcript on `decide`: immediate reload reports unavailable.
    t_f1.write_text("{corrupt\n", encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:53:00Z")
    assert (
        control.main(
            [
                "decide",
                "demo",
                "--question",
                "antigravity replacement question",
                "--decision",
                "option a",
                "--by",
                "user",
                "--class",
                "product",
            ],
            root=root_f1,
        )
        == 0
    )
    mid_f1 = state.load(root_f1, "demo").state
    open_f1 = lifecycle.open_run(mid_f1)
    assert open_f1 is not None and open_f1["tool"] == "codex" and "question_waits" not in open_f1
    assert mid_f1["lead"]["sessions"][-1]["unmeasured_wait_seqs"] == [codex_run_seq]
    assert lifecycle.validate(mid_f1) == []
    mid_f1_summary = execution.summarize(mid_f1)
    assert mid_f1_summary is not None and mid_f1_summary.split.human_wait is None
    assert kpi.compute(mid_f1).human_wait is None

    # Restoring the same Antigravity session's complete transcript recovers on finish.
    _write_jsonl(
        t_f1,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:52:10-05:00\n"
                    "Completed At: 2026-12-25T15:52:50-05:00\n"
                    "A1: Recovered replacement answer"
                ),
            },
        ],
    )
    finish_plan(root_f1, "2026-12-25T20:54:00Z")
    done_f1 = state.load(root_f1, "demo").state
    assert done_f1["history"][-1]["question_waits"] == "measured"
    assert "unmeasured_wait_seqs" not in done_f1["lead"]["sessions"][-1]
    assert execution.summarize(done_f1).split.human_wait == 40
    assert kpi.compute(done_f1).human_wait == 40

    # F2: Codex finishes `specification` with confirmation owed, Antigravity takes over,
    # loses transcript on `confirm` -> immediate reload reports unavailable (Codex spec
    # untouched); different session cannot clear gap, while same session recovers reason + total.
    root_f2, app_f2, db_f2 = init_codex_lead_repo("handover-codex-to-ag-confirm")
    switch_to_non_antigravity_lead(
        root_f2,
        tool="codex",
        model="gpt-6.1-sol",
        provider="openai",
        effort="xhigh",
        session_id="72000000-0000-4000-8000-000000000001",
        pid=721,
        reserve=False,
    )
    ws_f2 = state.load(root_f2, "demo")
    ws_f2.state.update(
        created="2026-12-25T20:50:00Z",
        updated="2026-12-25T20:51:00Z",
        risk="low",
        stage="specification",
        workflow={"route": "plan", "stops": "start-only"},
    )
    ws_f2.state["history"] = [
        {
            "seq": 1,
            "stage": "specification",
            "started": "2026-12-25T20:50:00Z",
            "finished": "2026-12-25T20:51:00Z",
            "tool": "codex",
            "model": "gpt-6.1-sol",
            "provider": "openai",
            "effort": "xhigh",
            "base_commit": state.head(root_f2),
            "verdict": "done",
            "notes": "Codex spec.",
            "confirmation": True,
        }
    ]
    ws_f2.state["decisions"] = [
        {
            "id": "D1",
            "at": "2026-12-25T20:50:55Z",
            "stage": "specification",
            "review": "",
            "question": "direction check: confirm",
            "decision": "go",
            "decided_by": "user",
            "class": "product",
            "promoted": "",
        }
    ]
    state.save(ws_f2)

    ws_f2_res = state.load(root_f2, "demo")
    rt_f2 = lead.local(ws_f2_res)
    rt_f2["reservation"] = {
        "tool": "antigravity",
        "model": "gemini-4-neon",
        "effort": "xhigh",
    }
    lead.save_local(ws_f2_res, rt_f2)
    monkeypatch.undo()
    monkeypatch.setattr(lead, "update_card", lambda *args, **kwargs: None)
    monkeypatch.setattr(lead, "collect_owner_usage", lambda *args, **kwargs: None)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_TOOL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_MODEL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_EFFORT", raising=False)
    t_f2 = activate_session(
        root_f2, app_f2, db_f2, "72000000-0000-4000-8000-000000000002", 722, [_planner_step(0)]
    )
    lead.resume(root_f2, "demo")

    t_f2.write_text("{corrupt\n", encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:51:50Z")
    assert control.main(["confirm", "demo"], root=root_f2) == 0
    after_confirm_f2 = state.load(root_f2, "demo").state
    assert "question_waits" not in after_confirm_f2["history"][0]
    assert after_confirm_f2["decisions"][-1]["question_waits"] == {
        "status": "unavailable",
        "reason": "confirmation",
        "session_digest": collector.session_digest(
            "antigravity", "72000000-0000-4000-8000-000000000002"
        ),
    }
    assert lifecycle.validate(after_confirm_f2) == []
    assert execution.summarize(after_confirm_f2).split.human_wait is None
    assert kpi.compute(after_confirm_f2).human_wait is None

    # A different Antigravity session reading its own transcript cannot clear Session 2's gap.
    other_conv_f2 = "72000000-0000-4000-8000-000000000099"
    with sqlite3.connect(db_f2) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?)",
            (other_conv_f2, json.dumps([root_f2.resolve().as_uri()])),
        )
    other_t_f2 = (
        app_f2 / "brain" / other_conv_f2 / ".system_generated" / "logs" / "transcript.jsonl"
    )
    other_t_f2.parent.mkdir(parents=True, exist_ok=True)
    _write_jsonl(other_t_f2, [_planner_step(0)])
    ws_other_check = state.load(root_f2, "demo")
    operator_record.sync_antigravity_waits(
        ws_other_check,
        reason="question",
        tool="antigravity",
        environ={
            "ANTIGRAVITY_APP_DATA_DIR": str(app_f2),
            "ANTIGRAVITY_CONVERSATION_ID": other_conv_f2,
        },
    )
    assert ws_other_check.state["decisions"][-1]["question_waits"]["status"] == "unavailable"

    # F16: Restore Session 2's transcript with the 35s confirmation dialog, then perform
    # a REAL Lead replacement (Session 3) before `plan` begins -> `lead.resume` reads the
    # departing owner's recovered transcript, records the 35s confirmation wait, clears the
    # saved decision gap without altering the decision itself, and restores measured 35s.
    saved_confirm_decision = {
        k: v
        for k, v in after_confirm_f2["decisions"][1].items()
        if k != "question_waits"
    }
    _write_jsonl(
        t_f2,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:51:10-05:00\n"
                    "Completed At: 2026-12-25T15:51:45-05:00\n"
                    "A1: Confirm after Codex handover"
                ),
            },
        ],
    )
    activate_session(
        root_f2, app_f2, db_f2, "72000000-0000-4000-8000-000000000003", 723, [_planner_step(0)]
    )
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:51:55Z")
    lead.resume(root_f2, "demo")
    recovered_f2 = state.load(root_f2, "demo").state
    assert recovered_f2["decisions"][1] == saved_confirm_decision
    assert "unmeasured_wait_seqs" not in recovered_f2["lead"]["sessions"][1]
    waits_f2 = [r for r in recovered_f2["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits_f2] == [
        ("2026-12-25T20:51:10Z", "2026-12-25T20:51:45Z", "confirmation")
    ]
    assert execution.summarize(recovered_f2).split.human_wait == 35
    assert kpi.compute(recovered_f2).human_wait == 35

    # Control: if the departing owner's transcript stays unreadable at replacement after a
    # saved confirmation, the existing decision gap stays in place and no extra
    # unmeasured_wait_seqs is attached to an unrelated completed run.
    root_f3, app_f3, db_f3 = init_codex_lead_repo("handover-saved-gap-stays")
    switch_to_non_antigravity_lead(
        root_f3,
        tool="codex",
        model="gpt-6.1-sol",
        provider="openai",
        effort="xhigh",
        session_id="73000000-0000-4000-8000-000000000001",
        pid=731,
        reserve=False,
    )
    ws_f3 = state.load(root_f3, "demo")
    ws_f3.state.update(
        created="2026-12-25T20:50:00Z",
        updated="2026-12-25T20:51:00Z",
        risk="low",
        stage="specification",
        workflow={"route": "plan", "stops": "start-only"},
    )
    ws_f3.state["history"] = [
        {
            "seq": 1,
            "stage": "specification",
            "started": "2026-12-25T20:50:00Z",
            "finished": "2026-12-25T20:51:00Z",
            "tool": "codex",
            "model": "gpt-6.1-sol",
            "provider": "openai",
            "effort": "xhigh",
            "base_commit": state.head(root_f3),
            "verdict": "done",
            "notes": "Codex spec.",
            "confirmation": True,
        }
    ]
    ws_f3.state["decisions"] = [
        {
            "id": "D1",
            "at": "2026-12-25T20:50:55Z",
            "stage": "specification",
            "review": "",
            "question": "direction check: confirm",
            "decision": "go",
            "decided_by": "user",
            "class": "product",
            "promoted": "",
        }
    ]
    state.save(ws_f3)
    ws_f3_res = state.load(root_f3, "demo")
    rt_f3 = lead.local(ws_f3_res)
    rt_f3["reservation"] = {
        "tool": "antigravity",
        "model": "gemini-4-neon",
        "effort": "xhigh",
    }
    lead.save_local(ws_f3_res, rt_f3)
    monkeypatch.undo()
    monkeypatch.setattr(lead, "update_card", lambda *args, **kwargs: None)
    monkeypatch.setattr(lead, "collect_owner_usage", lambda *args, **kwargs: None)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_TOOL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_MODEL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_EFFORT", raising=False)
    t_f3 = activate_session(
        root_f3, app_f3, db_f3, "73000000-0000-4000-8000-000000000002", 732, [_planner_step(0)]
    )
    lead.resume(root_f3, "demo")
    t_f3.write_text("{corrupt\n", encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:51:50Z")
    assert control.main(["confirm", "demo"], root=root_f3) == 0
    activate_session(
        root_f3, app_f3, db_f3, "73000000-0000-4000-8000-000000000003", 733, [_planner_step(0)]
    )
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:51:55Z")
    lead.resume(root_f3, "demo")
    kept_f3 = state.load(root_f3, "demo").state
    assert kept_f3["decisions"][1]["question_waits"]["status"] == "unavailable"
    assert "unmeasured_wait_seqs" not in kept_f3["lead"]["sessions"][1]
    assert execution.summarize(kept_f3).split.human_wait is None


def test_ad734_post_close_unmeasured_resolve_keeps_closed_window_measured(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2, 7 (AD-734): an open or completed post-close resolve (whether
    unmeasured or readable with uncovered pre-close dialogs) keeps the closed
    feature window's active time, human wait, and wait buckets unchanged."""
    from _coordination_double import _adlc

    from adlc import execution, kpi, lifecycle, operator_record

    ws = state.load(repo, "demo")
    base_commit = ws.state["base_commit"]
    ws.state["created"] = "2026-12-25T20:00:00Z"
    ws.state["updated"] = "2026-12-25T20:10:00Z"
    ws.state["status"] = "closed"
    ws.state["stage"] = "close"
    ws.state["workflow"] = {"route": "plan", "stops": "no-stops"}
    ws.state["history"] = [
        {
            "seq": 1,
            "stage": "specification",
            "started": "2026-12-25T20:00:00Z",
            "finished": "2026-12-25T20:05:00Z",
            "tool": "claude-code",
            "model": "claude-opus-5-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": base_commit,
            "verdict": "done",
            "notes": "Spec.",
        },
        {
            "seq": 2,
            "stage": "close",
            "started": "2026-12-25T20:08:00Z",
            "finished": "2026-12-25T20:10:00Z",
            "tool": "claude-code",
            "model": "claude-opus-5-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": base_commit,
            "verdict": "closed",
            "notes": "Closed.",
        },
    ]
    ws.state["execution"] = [
        {
            "seq": 3,
            "kind": "human-wait",
            "started": "2026-12-25T20:01:00Z",
            "ended": "2026-12-25T20:03:00Z",
            "reason": "question",
        }
    ]
    state.save(ws)

    # Before post-close review: closed window reports measured 120s.
    before = execution.summarize(state.load(repo, "demo").state)
    assert before is not None and before.split.human_wait == 120
    assert kpi.compute(state.load(repo, "demo").state).human_wait == 120

    # Add post-close code-review with finding F1.
    review_rel = "docs/features/demo/code-review-post.md"
    (repo / review_rel).write_text(
        "# Code review — demo\n\n## Request check\n\nMeets the request: no\n\n"
        "Defects: F1.\nCan be removed: nothing.\n\n## Findings\n\n"
        "### F1 — Low — Post-close polish\n\nDetails.\n\n"
        "- Scope: ph1-first.\n- Basis: required-result.\n- Evidence: file.\n"
        "- Scope revision: none.\n- Proposed decision: fix now.\n\n"
        "## Verdict\n\nship with fixes\n\n"
        "## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n"
        "| F1 | fix now | default |\n",
        encoding="utf-8",
    )
    ws = state.load(repo, "demo")
    ws.state["history"].append(
        {
            "seq": 4,
            "stage": "code-review",
            "started": "2026-12-25T20:10:00Z",
            "finished": "2026-12-25T20:10:00Z",
            "tool": "codex",
            "model": "gpt-6.3-astra",
            "provider": "openai",
            "effort": "high",
            "base_commit": base_commit,
            "verdict": "ship with fixes",
            "notes": "Post-close review.",
            "phases": ["ph1-first"],
            "review": review_rel,
            "findings": ["F1"],
            "simplicity": "pass",
        }
    )
    state.save(ws)

    # Open unmeasured Antigravity post-close resolve at the exact close instant (worst case).
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    monkeypatch.setenv("ADLC_LAUNCH_TOOL", "antigravity")
    monkeypatch.setenv("ADLC_LAUNCH_MODEL", "gemini-4-neon")
    monkeypatch.setenv("ADLC_LAUNCH_EFFORT", "xhigh")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:10:00Z")
    assert _adlc(repo, "begin", "resolve", "demo", "--tool", "antigravity") == 0

    during_state = state.load(repo, "demo").state
    during = execution.summarize(during_state)
    assert during is not None and during.split.human_wait == 120
    assert kpi.compute(during_state).human_wait == 120
    open_resolve = next(r for r in during.open_runs if r.stage == "resolve")
    assert open_resolve.split is not None and open_resolve.split.human_wait is None

    # Complete unmeasured Antigravity post-close resolve pass (also at same second).
    assert (
        _adlc(
            repo,
            "resolve-pass",
            "demo",
            "--reviews",
            review_rel,
            "--outcome",
            "all-closed",
            "--summary",
            "Closed F1 after close.",
            "--tool",
            "antigravity",
        )
        == 0
    )
    after_state = state.load(repo, "demo").state
    assert lifecycle.validate(after_state) == []
    after = execution.summarize(after_state)
    assert after is not None and after.split.human_wait == 120
    assert kpi.compute(after_state).human_wait == 120
    resolve_run = next(r for r in after.runs if r.label == "resolve")
    assert resolve_run.split.human_wait is None

    # F14: A readable post-close resolve whose transcript also holds an uncovered
    # pre-close dialog imports ONLY the post-close dialog and leaves the closed
    # period's active time, human wait, and wait buckets completely unchanged.
    closed_active_before = after.split.active
    closed_waits_before = [
        (w.kind, w.reason, w.count, w.total) for w in after.waits
    ]
    agy_root = tmp_path.parent / f"{tmp_path.name}-post-close-agy"
    agy_root.mkdir(exist_ok=True)
    _, transcript = _antigravity_transcript_env(repo, agy_root, monkeypatch)
    _write_jsonl(
        transcript,
        [
            # Uncovered pre-close dialog inside [20:00:00Z, 20:10:00Z] -> must NOT backfill.
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:06:00-05:00\n"
                    "Completed At: 2026-12-25T15:07:00-05:00\n"
                    "A1: Pre-close answer"
                ),
            },
            # Post-close resolve dialog after 20:10:30Z -> must record (45s).
            _planner_step(2, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 3,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:11:00-05:00\n"
                    "Completed At: 2026-12-25T15:11:45-05:00\n"
                    "A1: Post-close resolve answer"
                ),
            },
        ],
    )
    # With no open run on a closed feature, sync_antigravity_waits is a no-op.
    assert operator_record.sync_antigravity_waits(state.load(repo, "demo"), reason="question") == ([], "")

    review2_rel = "docs/features/demo/code-review-post-2.md"
    (repo / review2_rel).write_text(
        "# Code review — demo\n\n## Request check\n\nMeets the request: no\n\n"
        "Defects: F2.\nCan be removed: nothing.\n\n## Findings\n\n"
        "### F2 — Low — Post-close follow-up\n\nDetails.\n\n"
        "- Scope: ph1-first.\n- Basis: required-result.\n- Evidence: file.\n"
        "- Scope revision: none.\n- Proposed decision: fix now.\n\n"
        "## Verdict\n\nship with fixes\n\n"
        "## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n"
        "| F2 | fix now | default |\n",
        encoding="utf-8",
    )
    ws_post2 = state.load(repo, "demo")
    ws_post2.state["history"].append(
        {
            "seq": state.next_seq(ws_post2.state),
            "stage": "code-review",
            "started": "2026-12-25T20:10:20Z",
            "finished": "2026-12-25T20:10:25Z",
            "tool": "codex",
            "model": "gpt-6.3-astra",
            "provider": "openai",
            "effort": "high",
            "base_commit": base_commit,
            "verdict": "ship with fixes",
            "notes": "Second post-close review.",
            "phases": ["ph1-first"],
            "review": review2_rel,
            "findings": ["F2"],
            "simplicity": "pass",
        }
    )
    state.save(ws_post2)

    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:10:30Z")
    assert _adlc(repo, "begin", "resolve", "demo", "--tool", "antigravity") == 0

    # F19: A temporary transcript read failure on `decide --review` inside the open
    # post-close resolve records a matching-session decision gap; restoring the same
    # transcript before `resolve-pass` clears THAT resolve gap (yielding 45s on the
    # pass) while keeping pre-close decisions/waits untouched (still 120s closed).
    transcript.write_text("{corrupt\n", encoding="utf-8")
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:11:50Z")
    assert (
        _adlc(
            repo,
            "decide",
            "demo",
            "--question",
            "Decision for F2 in code-review-post-2.md",
            "--decision",
            "fix now",
            "--by",
            "user",
            "--class",
            "product",
            "--review",
            review2_rel,
        )
        == 0
    )
    mid_post = state.load(repo, "demo").state
    assert mid_post["decisions"][-1]["question_waits"]["status"] == "unavailable"
    assert execution.summarize(mid_post).split.human_wait == 120

    # Restore transcript with both the pre-close 60s dialog and post-close 45s dialog.
    _write_jsonl(
        transcript,
        [
            _planner_step(0, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 1,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:06:00-05:00\n"
                    "Completed At: 2026-12-25T15:07:00-05:00\n"
                    "A1: Pre-close answer"
                ),
            },
            _planner_step(2, [{"name": "ask_question", "args": {}}]),
            {
                "step_index": 3,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: 2026-12-25T15:11:00-05:00\n"
                    "Completed At: 2026-12-25T15:11:45-05:00\n"
                    "A1: Post-close resolve answer"
                ),
            },
        ],
    )
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:12:00Z")
    assert (
        _adlc(
            repo,
            "resolve-pass",
            "demo",
            "--reviews",
            review2_rel,
            "--outcome",
            "all-closed",
            "--summary",
            "Closed F2 after close.",
            "--tool",
            "antigravity",
        )
        == 0
    )
    final_post = state.load(repo, "demo").state
    assert lifecycle.validate(final_post) == []
    assert "question_waits" not in final_post["decisions"][-1]
    waits_post = [r for r in final_post["execution"] if r.get("kind") == "human-wait"]
    assert [(r["started"], r["ended"], r["reason"]) for r in waits_post] == [
        ("2026-12-25T20:01:00Z", "2026-12-25T20:03:00Z", "question"),
        ("2026-12-25T20:11:00Z", "2026-12-25T20:11:45Z", "question"),
    ]
    final_summary = execution.summarize(final_post)
    assert final_summary is not None
    assert final_summary.split.active == closed_active_before
    assert final_summary.split.human_wait == 120
    assert [
        (w.kind, w.reason, w.count, w.total) for w in final_summary.waits
    ] == closed_waits_before
    post_resolves = [r for r in final_summary.runs if r.label == "resolve"]
    assert post_resolves[-1].split.human_wait == 45

    # F14 (dropped specification): a closed feature without a `close` entry also
    # refuses backfill and preserves pre-drop decision gaps and active time on `decide`.
    from adlc import collector

    drop_ws = state.load(repo, "demo")
    drop_ws.state["status"] = "closed"
    drop_ws.state["stage"] = "specification"
    drop_ws.state["updated"] = "2026-12-25T20:08:00Z"
    drop_ws.state["history"] = [
        {
            "seq": 1,
            "stage": "specification",
            "started": "2026-12-25T20:00:00Z",
            "finished": "2026-12-25T20:08:00Z",
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "xhigh",
            "base_commit": base_commit,
            "verdict": "dropped",
            "notes": "Dropped after direction check.",
            "question_waits": "unavailable",
        }
    ]
    drop_ws.state["execution"] = []
    drop_ws.state["decisions"] = [
        {
            "id": "D1",
            "at": "2026-12-25T20:07:30Z",
            "stage": "specification",
            "review": "",
            "question": "direction check: drop feature?",
            "decision": "do not build",
            "decided_by": "user",
            "class": "product",
            "promoted": "",
            "question_waits": {
                "status": "unavailable",
                "reason": "question",
                "session_digest": collector.session_digest(
                    "antigravity", "a0a0a0a0-1111-4222-8333-444444444444"
                ),
            },
        }
    ]
    state.save(drop_ws)
    drop_before = execution.summarize(state.load(repo, "demo").state)
    assert drop_before is not None and drop_before.dropped and drop_before.split.active == 480
    assert drop_before.split.human_wait is None

    # Transcript is readable with an uncovered 60s dialog inside [20:00:00Z, 20:08:00Z];
    # recording a post-drop clarification via `decide` must not backfill or clear the gap.
    monkeypatch.setattr(state, "now", lambda: "2026-12-25T20:09:00Z")
    assert (
        _adlc(
            repo,
            "decide",
            "demo",
            "--question",
            "post-drop note",
            "--decision",
            "recorded for archive",
            "--by",
            "user",
            "--class",
            "product",
        )
        == 0
    )
    drop_after_state = state.load(repo, "demo").state
    assert drop_after_state["execution"] == []
    assert drop_after_state["decisions"][0]["question_waits"]["status"] == "unavailable"
    drop_after = execution.summarize(drop_after_state)
    assert drop_after is not None
    assert drop_after.split.active == drop_before.split.active == 480
    assert drop_after.split.human_wait is None
    assert drop_after.waits == []
