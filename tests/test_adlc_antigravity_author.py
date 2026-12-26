"""Author ownership and permitted provider launches for LT-973.

These cases protect committed records and unintended provider calls.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from _lifecycle_double import ANTIGRAVITY_LEAD, replace_lead

from adlc import (
    control,
    driver_state,
    policy,
    stage_selection,
    startup,
    state,
)
from adlc.state import StateError


def test_ad597_unknown_producer_makes_possible_providers_dependent(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AD-597, keep-list 7: a critic that can overlap an unknown Antigravity
    author is not independent."""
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
    chosen = stage_selection.select_stage(table, record, "code-review")
    assert chosen and not chosen.independent
    # Change only attribution: a known Google author permits the Anthropic critic.
    author["model"] = "gemini-4-neon"
    chosen = stage_selection.select_stage(table, record, "code-review")
    assert chosen and chosen.tool == "claude-code" and chosen.independent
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
    chosen = stage_selection.select_stage(table, record, "code-review")
    assert chosen and not chosen.independent
    verdict = stage_selection.verdict_of(
        table, record, "code-review", tool="codex", model="unknown", effort="high"
    )
    assert verdict.same_provider_as_producer
    record["runners"]["stages"]["code-review"]["model"] = "gpt-6.1-sol"
    chosen = stage_selection.select_stage(table, record, "code-review")
    assert chosen and table.provider_of(chosen.tool, chosen.model) == "openai"
    assert chosen.independent


def _stage_choice(repo: Path, stage: str, **options: object) -> None:
    ws = state.load(repo, "demo")
    control.set_runners(ws, state.now(), stage=stage, **options)
    state.save(ws)


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5"])
def test_explicit_claude_subscription_selects_only_its_stage(
    repo: Path, model: str
) -> None:
    """Keep-list 3: a stored stage choice authorizes only its own provider call."""
    from _lifecycle_double import _adlc, complete_plan, complete_review

    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0
    ws = state.load(repo, "demo")
    ws.state["workflow"] = {"reviews": "reviewed", "stops": "start-and-end"}
    state.save(ws)
    complete_plan(repo, tool="codex")
    complete_review(repo, tool="claude-code")
    _stage_choice(
        repo, "implement", harness="antigravity", model=model, effort="medium"
    )
    table = policy.load(repo)
    record = state.load(repo, "demo").state
    chosen = stage_selection.select_stage(table, record, "implement")
    assert chosen and (chosen.tool, chosen.model, chosen.effort) == (
        "antigravity",
        model,
        "medium",
    )
    for stage in ("plan", "resolve", "close", "accept"):
        selected = stage_selection.select_stage(table, record, stage)
        assert selected and not (
            selected.tool == "antigravity" and selected.model == model
        )
    other = state.create(repo, "other", state.now()).state
    selected = stage_selection.select_stage(table, other, "implement")
    assert selected and (selected.tool, selected.model) != ("antigravity", model)
    _stage_choice(repo, "implement", clear_stage=True)
    cleared = stage_selection.select_stage(
        table, state.load(repo, "demo").state, "implement"
    )
    assert cleared and (cleared.tool, cleared.model) != ("antigravity", model)


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5"])
@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_claude_native_and_headless_launch_arguments(
    repo: Path, model: str, effort: str
) -> None:
    """Keep-list 3: the launch uses the authorized subscription pair."""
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
    argv = harness.launch_argv(selected.model, selected.effort)
    assert argv[argv.index("--model") + 1] == f"{model}-{effort}"
    assert "--effort" not in argv


def test_stage_unsupported_effort_preserves_the_record(
    repo: Path,
) -> None:
    """Keep-list 3: refusal prevents an unsupported provider call; the supported control is saved."""
    from _lifecycle_double import _adlc

    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0
    ws = state.load(repo, "demo")
    before = ws.path.read_bytes()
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
    _stage_choice(
        repo, "plan", harness="antigravity", model="claude-opus-5-5", effort="high"
    )
    chosen = stage_selection.select_stage(
        policy.load(repo), state.load(repo, "demo").state, "plan"
    )
    assert chosen and (chosen.tool, chosen.model, chosen.effort) == (
        "antigravity",
        "claude-opus-5-5",
        "high",
    )


@pytest.mark.parametrize("setting", ["specification", "plan", "light", "review_model"])
@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5"])
def test_unqualified_claude_never_redirects_to_antigravity(
    repo: Path, setting: str, model: str
) -> None:
    """Keep-list 3: exclusions or reviewer restrictions grant no subscription switch."""
    from _lifecycle_double import _adlc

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
    table = policy.load(repo)
    stage = {
        "specification": "specification",
        "plan": "plan",
        "light": "close",
        "review_model": "plan-review",
    }[setting]
    chosen = stage_selection.select_stage(table, ws.state, stage)
    assert chosen is None or not (
        chosen.tool == "antigravity" and chosen.model.startswith("claude-")
    )
    # Positive launch control for unqualified models, including the empty light tie list.
    ws.state["runners"].pop("excluded")
    ws.state["runners"]["review"] = ["claude-code"]
    ws.state["history"] = [{"stage": "plan", "tool": "codex", "provider": "openai"}]
    selected = stage_selection.select_stage(table, ws.state, stage)
    assert selected and selected.tool == "claude-code"
    assert (
        table.harness(selected.tool).launch_argv(selected.model, selected.effort)[
            0
        ]
        == "claude"
    )


def test_explicit_reviewer_independence_and_provider_audit(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-lists 2 and 3: a critic on the producer's provider is not independent
    and wrong-provider execution cannot pass."""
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
    chosen = stage_selection.select_stage(table, record, "plan-review")
    assert chosen and not chosen.independent
    # Only the producer provider changes, so this proves the overlap was read.
    record["history"][0]["provider"] = "openai"
    chosen = stage_selection.select_stage(table, record, "plan-review")
    assert chosen and chosen.independent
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


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5"])
def test_startup_choice_survives_import(
    repo: Path, model: str
) -> None:
    """Keep-list 3: the saved startup subscription owns the first specification."""
    import shutil


    shutil.rmtree(repo / "docs/features/demo")
    (repo / "docs/features/demo").mkdir()
    choice = {"tool": "antigravity", "model": model, "effort": "medium"}
    start = {
        "title": "Demo",
        "description": "Write a small specification.",
        "build": "codex",
        "stages": {"specification": choice},
    }
    path = repo / "docs/features/demo" / driver_state.STATE_FILE
    saved = driver_state.DriverState("demo", str(repo))
    saved.start = start
    saved.save(path)
    assert not (repo / "docs/features/demo/adlc.yml").exists()
    temporary = startup._feature_record(repo, "demo", start)
    assert temporary.state["runners"]["stages"]["specification"] == choice
    # First begin calls this importer; it must keep the already resolved triple.
    imported = state.create(repo, "demo", state.now())
    control._import_start_selection(imported, "specification", state.now())
    assert imported.state["runners"]["stages"]["specification"] == choice
    assert "specification" not in {
        k for k in imported.state["runners"] if k != "stages"
    }
    later = {**choice, "effort": "low"}
    imported.state["runners"]["stages"]["specification"] = later
    startup.apply_start_selection(imported.state, start)
    control._import_start_selection(imported, "specification", state.now())
    assert imported.state["runners"]["stages"]["specification"] == later


def test_committed_claude_antigravity_author_keeps_anthropic_identity(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-lists 2 and 3: committed provider identity marks a later self-review."""
    import _lifecycle_double as workers
    import yaml
    from _lifecycle_double import _adlc, _git, complete_plan

    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0
    _stage_choice(
        repo, "plan", harness="antigravity", model="claude-opus-5-5", effort="high"
    )
    monkeypatch.setitem(
        workers.IDENTITY,
        "antigravity",
        ("--model", "claude-opus-5-5", "--effort", "high"),
    )
    complete_plan(repo, tool="antigravity")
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
    chosen = stage_selection.select_stage(
        policy.load(repo), state.load(repo, "demo").state, "plan-review"
    )
    assert chosen and not chosen.independent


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


def test_ad597_antigravity_transcript_records_served_model_and_blocks_provider_overlap(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2 & 7 (AD-597): measured Antigravity transcript turns override
    launch metadata on live model switches, prevent same-provider critics, and
    fail closed on workspace mismatch or malformed session logs."""
    import sqlite3

    from _lifecycle_double import _adlc, complete_plan, complete_review

    from adlc import lifecycle, runtime_identity

    assert _adlc(repo, "approve", "demo", "--answer", "go") == 0
    complete_plan(repo, tool="codex")
    complete_review(repo, tool="codex")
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
    from _lifecycle_double import _adlc, import_review

    from adlc import execution, kpi, lifecycle

    replace_lead(monkeypatch, repo, ANTIGRAVITY_LEAD)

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
    import_review(repo, "plan-review", tool="claude-code")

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
    import_review(repo, "plan-review", tool="claude-code")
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

    replace_lead(monkeypatch, repo, ANTIGRAVITY_LEAD)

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

    from _lifecycle_double import _adlc

    from adlc import execution, kpi, lifecycle, operator_record, runtime_identity

    replace_lead(monkeypatch, repo, ANTIGRAVITY_LEAD)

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
        "session_digest": ws2.state["lead"]["owner"]["session_digest"],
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
    from _lifecycle_double import _adlc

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
    saved = driver_state.DriverState("demo", str(lead_root))
    saved.start = {
        "title": "Demo",
        "description": "Owned Codex Lead refusal proof",
        "execution_mode": "lead",
        "lead": {"tool": "codex", "model": "gpt-6.1-sol", "effort": "xhigh"},
    }
    saved.save(lead_root / "docs/features/demo" / driver_state.STATE_FILE)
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


def test_ad734_antigravity_two_session_handover_preserves_waits_and_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2, 7 (AD-734): continuing an open Antigravity Lead run across
    two sessions reconciles the departing session's waits, preserves an
    unreadable departing session's gap across handover, and still lets one
    session recover when rereading its own complete transcript."""
    import sqlite3
    import subprocess

    from _lifecycle_double import PLAN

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
        saved = driver_state.DriverState("demo", str(root))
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
        saved.save(feature_dir / driver_state.STATE_FILE)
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
        saved = driver_state.DriverState("demo", str(root))
        saved.start = {
            "title": "Demo",
            "description": "Reverse mixed handover test",
            "execution_mode": "lead",
            "lead": {"tool": "codex", "model": "gpt-6.1-sol", "effort": "xhigh"},
        }
        saved.save(feature_dir / driver_state.STATE_FILE)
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
    from _lifecycle_double import _adlc

    from adlc import execution, kpi, lifecycle, operator_record

    replace_lead(monkeypatch, repo, ANTIGRAVITY_LEAD)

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
    # post-close resolve marks its run; restoring the same transcript before
    # `resolve-pass` clears THAT resolve gap (yielding 45s on the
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
    assert lifecycle.open_run(mid_post)["question_waits"] == "unavailable"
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
