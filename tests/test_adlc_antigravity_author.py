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
    assert {"google", "anthropic"} <= set(
        stage_selection.producer_providers(record, "code-review", table=table)
    )
    assert stage_selection.select_stage(table, record, "code-review") is None
    # Change only attribution: a known Google author permits the Anthropic critic.
    author["model"] = "gemini-4-neon"
    chosen = stage_selection.select_stage(table, record, "code-review")
    assert chosen and chosen.tool == "claude-code"
    author["model"] = "claude-sonnet-5-5"
    assert stage_selection.producer_providers(record, "code-review", table=table) == (
        "anthropic",
    )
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
