"""Lead ownership protects committed evidence and a writer that can still run.

ADLC keep-list items 2 and 5. Each refusal keeps record and timeline bytes,
then changes only the ownership or exact-process condition for its control.
"""

from __future__ import annotations

import copy
import hashlib
import json
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from _coordination_double import _current_review_fixture

from adlc import (
    collector,
    control,
    coordination,
    critic_process,
    documents,
    install,
    lead,
    lifecycle,
    policy,
    runtime_identity,
    stage_selection,
    state,
    verify,
    worker_observation,
    workspace,
)


@pytest.fixture
def feature(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> state.Workspace:
    subprocess.run(["git", "init", "-q", "-b", "demo", str(tmp_path)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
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
    directory = tmp_path / "docs/features/demo"
    directory.mkdir(parents=True)
    (tmp_path / ".gitignore").write_text(".driver.json\n.lead.json\n.adlc-locks/\n")
    saved = coordination.DriverState("demo", str(tmp_path))
    saved.start = {
        "title": "Demo",
        "description": "Trial",
        "execution_mode": "lead",
        "lead": {"tool": "codex", "model": "gpt-6.1-sol", "effort": "xhigh"},
    }
    saved.save(directory / coordination.STATE_FILE)
    monkeypatch.setattr(lead, "caller", lambda tool: ("a" * 16, 100, "start-a"))
    monkeypatch.setattr(
        worker_observation, "_processes", lambda: {100: (1, "start-a", "codex")}
    )
    monkeypatch.setattr(
        runtime_identity,
        "resolve",
        lambda *a, **kw: runtime_identity.Resolved(
            runtime_identity.RuntimeIdentity("gpt-6.1-sol", "openai", "xhigh"),
            "measured",
        ),
    )
    monkeypatch.setattr(
        runtime_identity,
        "_measured",
        lambda *a, **kw: (
            runtime_identity.RuntimeIdentity("gpt-6.1-sol", "openai", "xhigh"),
            "openai",
            True,
        ),
    )
    lead.resume(tmp_path, "demo")
    return state.load(tmp_path, "demo")


def pair(ws: state.Workspace) -> tuple[bytes, bytes]:
    return ws.path.read_bytes(), (ws.directory / "timeline.md").read_bytes()


@pytest.mark.parametrize("foreign", ["stale-owner", "child"])
def test_only_bound_owner_can_save(
    feature: state.Workspace,
    monkeypatch: pytest.MonkeyPatch,
    foreign: str,
) -> None:
    before = pair(feature)
    valid = copy.deepcopy(feature.state)
    if foreign == "stale-owner":
        feature.state["lead"]["owner"]["id"] = "old-owner"
    else:
        monkeypatch.setattr(lead, "caller", lambda tool: ("b" * 16, 200, "start-b"))
    feature.state["title"] = "Changed"
    with pytest.raises(state.StateError):
        state.save(feature)
    assert pair(feature) == before
    feature.state = valid
    monkeypatch.setattr(lead, "caller", lambda tool: ("a" * 16, 100, "start-a"))
    feature.state["title"] = "Changed"
    state.save(feature)
    assert state.load(feature.root, feature.slug).state["title"] == "Changed"


@pytest.mark.parametrize(
    "inventory", [None, {100: (1, "start-a", "codex")}, {100: (1, "reused", "other")}]
)
def test_replacement_requires_proved_writer_exit(
    feature: state.Workspace,
    monkeypatch: pytest.MonkeyPatch,
    inventory: dict[int, Any] | None,
) -> None:
    preferences = feature.root / ".adlc/config.yml"
    preferences.parent.mkdir(exist_ok=True)
    preferences.write_text(
        "version: 1\nworkflow:\n  execution_mode: coordinator\nlead:\n  author:\n    tool: claude-code\n"
    )
    before = pair(feature)
    owner = feature.state["lead"]["owner"]["id"]
    monkeypatch.setattr(lead, "caller", lambda tool: ("b" * 16, 200, "start-b"))
    monkeypatch.setattr(worker_observation, "_processes", lambda: inventory)
    with pytest.raises(state.StateError):
        lead.resume(feature.root, feature.slug)
    assert pair(feature) == before
    # Only the old process's exit changes; the replacement identity stays fixed.
    monkeypatch.setattr(
        worker_observation, "_processes", lambda: {200: (1, "start-b", "codex")}
    )
    lead.resume(feature.root, feature.slug)
    loaded = state.load(feature.root, feature.slug)
    assert loaded.state["lead"]["owner"]["id"] != owner
    assert len(loaded.state["lead"]["sessions"]) == 2
    assert loaded.state["lead"]["selection"] == feature.state["lead"]["selection"]


def test_lead_metadata_and_old_record_survive_save(feature: state.Workspace) -> None:
    original = copy.deepcopy(feature.state["lead"])
    feature.state["complexity"] = "trivial"
    state.save(feature)
    assert state.load(feature.root, feature.slug).state["lead"] == original
    older = state.create(feature.root, "older", state.now())
    older.state["execution"].append(
        {
            "seq": 1,
            "kind": "run",
            "stage": "specification",
            "tool": "codex",
            "started": state.now(),
            "ended": None,
        }
    )
    state.save(older)
    assert "lead" not in state.load(feature.root, "older").state


def test_command_outliving_lead_prevents_replacement(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = {
        100: (1, "start-a", "codex"),
        101: (100, "command-start", "python -m adlc verify demo"),
    }
    monkeypatch.setattr(worker_observation, "_processes", lambda: inventory)
    lead.register_command(feature)
    before = pair(feature)
    monkeypatch.setattr(lead, "caller", lambda tool: ("b" * 16, 200, "start-b"))
    inventory = {
        101: (1, "command-start", "python -m adlc verify demo"),
        200: (1, "start-b", "codex"),
    }
    with pytest.raises(state.StateError):
        lead.resume(feature.root, feature.slug)
    assert pair(feature) == before
    inventory = {200: (1, "start-b", "codex")}
    lead.resume(feature.root, feature.slug)
    assert (
        state.load(feature.root, feature.slug).state["lead"]["owner"]["session_digest"]
        == "b" * 16
    )


def test_stale_snapshot_cannot_write_after_replacement(
    feature: state.Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stale = copy.deepcopy(feature)
    monkeypatch.setattr(lead, "caller", lambda tool: ("b" * 16, 200, "start-b"))
    monkeypatch.setattr(
        worker_observation, "_processes", lambda: {200: (1, "start-b", "codex")}
    )
    lead.resume(feature.root, feature.slug)
    before = pair(feature)
    monkeypatch.setattr(lead, "caller", lambda tool: ("a" * 16, 100, "start-a"))
    with pytest.raises(state.StateError):
        state.save(stale)
    assert pair(feature) == before
    monkeypatch.setattr(lead, "caller", lambda tool: ("b" * 16, 200, "start-b"))
    current = state.load(feature.root, feature.slug)
    current.state["title"] = "Current owner"
    state.save(current)
    assert state.load(feature.root, feature.slug).state["title"] == "Current owner"


def test_lead_between_stages_keeps_runtime_lease(
    feature: state.Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Item 5: idle activation must not replace a continuing author's runtime."""
    (feature.root / ".adlc").mkdir()
    install.write_local_state(
        feature.root, {"active_pin": "pin-a", "slug": feature.slug}
    )
    before = pair(feature)
    assert install.is_lease_held(feature.root, slug=feature.slug)
    assert pair(feature) == before
    monkeypatch.setattr(worker_observation, "_processes", lambda: {})
    assert not install.is_lease_held(feature.root, slug=feature.slug)
    assert pair(feature) == before


@pytest.fixture
def completed_child(
    feature: state.Workspace,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> tuple[state.Workspace, dict[str, Any]]:
    """An exited delegate with exact process evidence and a changed product file."""
    role = getattr(request, "param", "delegate")
    identity = (
        {
            "tool": "claude-code",
            "model": "claude-sonnet-5-5",
            "provider": "anthropic",
            "effort": "high",
        }
        if role == "critic"
        else {
            "tool": "codex",
            "model": "gpt-6.1-sol",
            "provider": "openai",
            "effort": "xhigh",
        }
    )
    feature.state["workflow"] = {
        "route": "doc-only" if role == "critic" else "direct",
        "stops": "no-stops",
    }
    feature.state["risk"] = "low"
    instant = state.now()
    feature.state["history"] = [
        {
            "seq": 1,
            "stage": "specification",
            "started": instant,
            "finished": instant,
            "tool": "codex",
            "model": "gpt-6.1-sol",
            "provider": "openai",
            "effort": "xhigh",
            "base_commit": state.head(feature.root),
            "verdict": "ready",
            "notes": "Bounded fixture.",
        }
    ]
    stage = "spec-review" if role == "critic" else "implement"
    control.start(
        feature,
        stage,
        identity["tool"],
        instant,
        identity=runtime_identity.RuntimeIdentity(
            identity["model"], identity["provider"], identity["effort"]
        ),
    )
    state.save(feature)
    if role == "critic":
        feature.state["lead"]["sessions"][-1]["run_seqs"] = []
        state.save(feature)
    (feature.root / ".gitignore").write_text(
        ".driver.json\n.lead.json\n.adlc-locks/\n.critic-*\n"
    )
    product = feature.root / "product.py"
    product.write_text("before\n")
    request = "child-trial"
    result = f"{feature.prefix}/child-{request}.json"
    child = {
        "request_id": request,
        "role": role,
        "stage": stage,
        "phases": [],
        "run_seq": feature.state["execution"][-1]["seq"],
        "input_sha": state.head(feature.root),
        "input_fingerprint": lead.fingerprint(feature),
        "files": ["product.py"] if role == "delegate" else [],
        "selection": {key: identity[key] for key in ("tool", "model", "effort")},
        "result": result,
        "report": f"{feature.prefix}/spec-review.md" if role == "critic" else "",
        "status": "pending",
        "started": instant,
        "accepted": None,
        "verification_runs": [1] if role == "critic" else [],
    }
    runtime = lead.local(feature)
    log = f"{feature.prefix}/.critic-{request}.log"
    runtime["children"] = {
        request: {
            "log": log,
            "owner_id": runtime["owner_id"],
            "before": lead.input_files(feature, result=result),
            "index": "",
            "writer_children": [],
        }
    }
    lead.save_local(feature, runtime)
    feature.state["lead"]["children"].append(child)
    lead.checkpoint(feature)
    if role == "delegate":
        product.write_text("after\n")
    else:
        (feature.root / child["report"]).write_text(
            _current_review_fixture(
                feature.root,
                child["report"],
                "# Review\n\n## Findings\n\n## Verdict\n\napprove.\n\n## Confirmed finding decisions\n\n| Finding | Decision | Decided by |\n| --- | --- | --- |\n",
            )
        )
    (feature.root / log).write_text("")
    critic_process.save(
        (feature.root / log).with_suffix(".process.json"),
        {
            "run_id": runtime["owner_id"],
            "request_id": request,
            "pid": 456,
            "pid_started": "child-start",
            "runner_pid": 455,
            "runner_started": "runner-start",
            "notification_request": "notice",
        },
    )
    (feature.root / log).with_suffix(".exit").write_text("0")
    usage = collector._usage(
        policy.load(feature.root),
        identity["tool"],
        {
            "input_tokens": 100,
            "cached_input_tokens": 20,
            "output_tokens": 10,
            "reasoning_tokens": 2,
        },
        identity["model"],
        identity["model"],
    )
    measured = {
        "identity": identity,
        "session": "12345678-1234-1234-1234-123456789abc",
        "usage": usage,
    }
    monkeypatch.setattr(lead, "measured_child", lambda *a: copy.deepcopy(measured))
    monkeypatch.setattr(critic_process, "group_runs", lambda pid: False)
    lead.finalize_child(feature.root, feature.slug, request)
    return feature, measured


@pytest.mark.parametrize(
    "key",
    [
        "request_id",
        "input_sha",
        "input_fingerprint",
        "identity",
        "session_digest",
        "changed_paths",
        "report_digest",
    ],
)
def test_child_result_mismatch_cannot_change_record(
    completed_child: tuple[state.Workspace, dict[str, Any]], key: str
) -> None:
    ws, measured = completed_child
    child = ws.state["lead"]["children"][0]
    path = ws.root / child["result"]
    original = path.read_bytes()
    changed = json.loads(original)
    if key == "identity":
        changed[key]["provider"] = "unknown"
    elif key == "changed_paths":
        changed[key] = []
    else:
        changed[key] = "wrong"
    path.write_text(json.dumps(changed))
    before = pair(ws)
    with pytest.raises(state.StateError):
        lead.child_command(ws.root, ws.slug, child["request_id"], "accept")
    assert pair(ws) == before
    path.write_bytes(original)
    lead.child_command(ws.root, ws.slug, child["request_id"], "accept")
    assert state.load(ws.root, ws.slug).state["lead"]["children"][0]["accepted"]


def test_repeated_acceptance_keeps_one_measured_session(
    completed_child: tuple[state.Workspace, dict[str, Any]],
) -> None:
    ws, _ = completed_child
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    before = pair(ws)
    result = ws.root / ws.state["lead"]["children"][0]["result"]
    artifact = result.read_bytes()
    lead.finalize_child(ws.root, ws.slug, "child-trial")
    assert result.read_bytes() == artifact
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    assert pair(ws) == before
    rows = state.load(ws.root, ws.slug).state["execution"]
    assert sum((row.get("usage") or {}).get("input_tokens") or 0 for row in rows) == 100


@pytest.mark.parametrize("name", ["adlc.yml", "adlc.yml-mode", "timeline.md", ".lead.json"])
@pytest.mark.parametrize("action", ["collect", "accept"])
def test_child_control_file_edit_cannot_be_imported_or_release_writer(
    completed_child: tuple[state.Workspace, dict[str, Any]],
    name: str,
    action: str,
) -> None:
    """Keep-list items 2 and 5: child edits cannot become lifecycle evidence."""
    ws, _ = completed_child
    path = ws.path if name.startswith("adlc.yml") else ws.directory / name
    original = path.read_bytes()
    trusted = lead.control_path(ws).read_bytes()
    saved = json.loads(trusted)
    original_pair = pair(ws)
    assert saved["files"]["adlc.yml"].encode() == original_pair[0]
    assert saved["files"]["timeline.md"].encode() == original_pair[1]
    if name.startswith("adlc.yml"):
        altered = copy.deepcopy(ws.state)
        if name == "adlc.yml-mode":
            del altered["execution_mode"]
            del altered["lead"]
        else:
            altered["title"] = "Child edit"
        path.write_text(state.dumps(altered, state.header(ws.root)))
    elif name == ".lead.json":
        altered = json.loads(original)
        altered["pid"] = 999
        path.write_text(json.dumps(altered))
    else:
        path.write_bytes(original + b"\nChild edit\n")
    changed = path.read_bytes()
    before = pair(ws)
    with pytest.raises(state.StateError):
        lead.child_command(ws.root, ws.slug, "child-trial", action)
    with pytest.raises(state.StateError):
        lead.checkpoint(state.load(ws.root, ws.slug))
    assert pair(ws) == before
    assert path.read_bytes() == changed
    assert lead.control_path(ws).read_bytes() == trusted
    assert lead.release_state(ws) == "unresolved"
    # Only the child's control-file edit is restored for the passing control.
    restored = (
        json.dumps(saved["runtime"]).encode()
        if name == ".lead.json"
        else saved["files"][path.name].encode()
    )
    assert restored == original
    path.write_bytes(restored)
    result = lead.child_command(ws.root, ws.slug, "child-trial", action)
    assert result.get("accepted") or result.get("completion") == "completed"
    lead.checkpoint(state.load(ws.root, ws.slug))
    assert lead.release_state(state.load(ws.root, ws.slug)) == "running"


def test_worktree_runtime_without_independent_evidence_cannot_release_owner(
    feature: state.Workspace,
) -> None:
    """Keep-list item 5: a worktree PID is not independent writer-release proof."""
    path = lead.control_path(feature)
    original = path.read_bytes()
    before = pair(feature)
    path.unlink()
    assert lead.release_state(feature) == "unresolved"
    assert pair(feature) == before
    path.write_bytes(original)
    assert lead.release_state(feature) == "running"


@pytest.mark.parametrize("name", ["adlc.yml", "timeline.md"])
def test_child_edit_during_owner_save_cannot_become_saved_control_evidence(
    completed_child: tuple[state.Workspace, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    """Keep-list 2: retain the owner's bytes across an intervening child edit."""
    ws, _ = completed_child
    target = ws.directory / name
    write = workspace.write_text_atomically

    def child_edit(path: Path, text: str) -> None:
        write(path, text)
        if path == target:
            path.write_bytes(path.read_bytes() + b"\n# intervening child edit\n")

    monkeypatch.setattr(workspace, "write_text_atomically", child_edit)
    state.save(ws)
    saved = lead.control_state(ws)
    assert saved["files"][name].encode() != target.read_bytes()
    with pytest.raises(state.StateError):
        lead.require_writer(ws)
    assert lead.release_state(ws) == "unresolved"
    # Restore only the child edit using the preserved original bytes.
    target.write_bytes(saved["files"][name].encode())
    lead.require_writer(ws)
    assert lead.release_state(ws) == "running"


@pytest.mark.parametrize("after_save", [False, True])
def test_acceptance_retry_on_each_side_of_record_save(
    completed_child: tuple[state.Workspace, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    after_save: bool,
) -> None:
    ws, _ = completed_child
    save = state.save

    def interrupted(candidate: state.Workspace) -> None:
        if after_save:
            save(candidate)
        raise RuntimeError("interruption")

    monkeypatch.setattr(state, "save", interrupted)
    with pytest.raises(RuntimeError):
        lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    monkeypatch.setattr(state, "save", save)
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    rows = state.load(ws.root, ws.slug).state["execution"]
    assert sum((row.get("usage") or {}).get("input_tokens") or 0 for row in rows) == 100


def test_second_delegate_waits_for_child_acceptance(
    completed_child: tuple[state.Workspace, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws, _ = completed_child
    started = []
    popen = subprocess.Popen

    def observed(argv: Any, *args: Any, **kwargs: Any) -> Any:
        if len(argv) > 1 and str(argv[1]) == str(
            Path(critic_process.__file__).resolve()
        ):
            started.append(argv)
        return popen(argv, *args, **kwargs)

    monkeypatch.setattr(lead.subprocess, "Popen", observed)
    monkeypatch.setattr(lead.quota, "read", lambda: lead.quota.Reading())
    monkeypatch.setattr(stage_selection, "is_installed", lambda *a: True)
    monkeypatch.setattr(stage_selection, "which", lambda *a: "/fixture/harness")
    monkeypatch.setattr(
        policy.Harness, "headless_argv", lambda *a: (sys.executable, "-c", "pass")
    )
    monkeypatch.setattr(
        lead.orca_cli,
        "Orca",
        lambda *a, **kw: SimpleNamespace(executable="/usr/bin/false"),
    )
    before = pair(ws)
    with pytest.raises(state.StateError):
        lead.launch_child(
            ws.root,
            ws.slug,
            role="delegate",
            prompt="Change product.py",
            files=("product.py",),
        )
    assert pair(ws) == before and not started
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    # The same author run remains open; only prior-child acceptance changes.
    result = lead.launch_child(
        ws.root,
        ws.slug,
        role="delegate",
        prompt="Change product.py",
        files=("product.py",),
    )
    assert result.get("request_id") and started


def test_distinct_overlapping_sessions_count_and_same_session_extends(
    feature: state.Workspace,
) -> None:
    instant = state.now()
    usage = collector._usage(
        policy.load(feature.root),
        "codex",
        {
            "input_tokens": 100,
            "cached_input_tokens": 20,
            "output_tokens": 10,
            "reasoning_tokens": 2,
        },
        "gpt-6.1-sol",
        "gpt-6.1-sol",
    )
    for ref in ("session-one", "session-two", "session-one"):
        lead.store_session_usage(
            feature,
            ref=ref,
            tool="codex",
            session="",
            usage=usage,
            started=instant,
            ended=instant,
            effort="xhigh",
        )
    assert (
        sum(
            (row.get("usage") or {}).get("input_tokens") or 0
            for row in feature.state["execution"]
        )
        == 200
    )
    extended = dict(usage, input_tokens=150)
    lead.store_session_usage(
        feature,
        ref="session-one",
        tool="codex",
        session="",
        usage=extended,
        started=instant,
        ended=instant,
        effort="xhigh",
    )
    assert (
        sum(
            (row.get("usage") or {}).get("input_tokens") or 0
            for row in feature.state["execution"]
        )
        == 250
    )


@pytest.mark.parametrize(
    "tool,model",
    [
        ("codex", "gpt-6.1-sol"),
        ("claude-code", "claude-sonnet-5-5"),
        ("antigravity", "gemini-4-neon"),
        ("grok", "grok-4.7"),
    ],
)
def test_ad623_owner_session_usage_survives_record_save(
    feature: state.Workspace,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    model: str,
) -> None:
    """Keep item 7: phase-3 Claude imports failed the shared ref contract."""
    control.start(
        feature,
        "specification",
        "codex",
        state.now(),
        identity=runtime_identity.RuntimeIdentity("gpt-6.1-sol", "openai", "xhigh"),
    )
    session = "12345678-1234-1234-1234-123456789abc"
    owner = dict(
        feature.state["lead"]["owner"],
        tool=tool,
        model=model,
        session_digest=collector.session_digest(tool, session),
    )
    usage = collector._usage(
        policy.load(feature.root), tool, {"input_tokens": 100}, model, model
    )
    assert usage is not None
    monkeypatch.setattr(collector, "coordinator_usage", lambda *a, **kw: {"usage": usage})
    lead.collect_owner_usage(feature, owner=owner, session=session)
    state.save(feature)
    feature = state.load(feature.root, feature.slug)
    usage["input_tokens"] = 150
    lead.collect_owner_usage(feature, owner=owner, session=session)
    state.save(feature)
    rows = state.load(feature.root, feature.slug).state["execution"]
    assert sum((row.get("usage") or {}).get("input_tokens") or 0 for row in rows) == 150
    row = next(row for row in rows if row.get("kind") == "agent")
    assert row["source"] == tool and row["session_digest"] == owner["session_digest"]


def test_claude_synthetic_api_error_row_does_not_block_lead_usage_extension(
    feature: state.Workspace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep item 7 (v0.2.20 spend-limit replacement incident): Claude Code's `<synthetic>` row nulled reasoning_tokens and blocked lead replace."""
    control.start(
        feature,
        "specification",
        "claude-code",
        state.now(),
        identity=runtime_identity.RuntimeIdentity(
            "claude-fable-5-2", "anthropic", "xhigh"
        ),
    )
    session = "12345678-1234-1234-1234-123456789abc"
    owner = dict(
        feature.state["lead"]["owner"],
        tool="claude-code",
        model="claude-fable-5-2",
        provider="anthropic",
        effort="xhigh",
        session_digest=collector.session_digest("claude-code", session),
    )
    home = tmp_path / "home"
    transcript = runtime_identity.claude_transcript(
        feature.root, {"CLAUDE_CODE_SESSION_ID": session}, home=home
    )
    assert transcript is not None
    transcript.parent.mkdir(parents=True, exist_ok=True)
    turn1 = {
        "type": "assistant",
        "isSidechain": False,
        "sessionId": session,
        "timestamp": "2026-12-11T21:10:00.000Z",
        "message": {
            "id": "msg_1",
            "model": "claude-fable-5-2",
            "usage": {
                "input_tokens": 100,
                "cache_creation_input_tokens": 50,
                "cache_read_input_tokens": 200,
                "output_tokens": 40,
                "output_tokens_details": {"thinking_tokens": 25},
            },
        },
    }
    transcript.write_text(json.dumps(turn1) + "\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    lead.collect_owner_usage(feature, owner=owner, session=session)
    state.save(feature)
    feature = state.load(feature.root, feature.slug)

    turn2 = {
        "type": "assistant",
        "isSidechain": False,
        "sessionId": session,
        "timestamp": "2026-12-11T21:11:00.000Z",
        "message": {
            "id": "msg_2",
            "model": "claude-fable-5-2",
            "usage": {
                "input_tokens": 60,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 300,
                "output_tokens": 30,
                "output_tokens_details": {"thinking_tokens": 15},
            },
        },
    }
    synthetic_limit = {
        "type": "assistant",
        "isSidechain": False,
        "isApiErrorMessage": True,
        "sessionId": session,
        "timestamp": "2026-12-11T21:11:12.819Z",
        "message": {
            "id": "msg_synth",
            "model": "<synthetic>",
            "usage": {
                "input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "output_tokens": 0,
                "output_tokens_details": None,
            },
        },
    }
    zero_api_error = {
        "type": "assistant",
        "isSidechain": False,
        "isApiErrorMessage": True,
        "sessionId": session,
        "timestamp": "2026-12-11T21:11:13.000Z",
        "message": {
            "id": "msg_err",
            "model": "claude-fable-5-2",
            "usage": {
                "input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "output_tokens": 0,
                "output_tokens_details": None,
            },
        },
    }
    transcript.write_text(
        "\n".join(json.dumps(row) for row in (turn1, turn2, synthetic_limit, zero_api_error))
        + "\n",
        encoding="utf-8",
    )
    lead.collect_owner_usage(feature, owner=owner, session=session)
    state.save(feature)

    row = next(
        r
        for r in state.load(feature.root, feature.slug).state["execution"]
        if r.get("kind") == "agent"
    )
    assert row["usage"]["provider"] == "anthropic"
    assert row["usage"]["served_model"] == "claude-fable-5-2"
    assert row["usage"]["input_tokens"] == 710
    assert row["usage"]["cached_input_tokens"] == 500
    assert row["usage"]["output_tokens"] == 70
    assert row["usage"]["reasoning_tokens"] == 40
    turns = collector._claude_turns(
        transcript,
        {"CLAUDE_CODE_SESSION_ID": session},
        "2026-12-11T21:00:00Z",
        "2026-12-11T21:20:00Z",
    )
    assert turns is not None
    assert turns[1] == "claude-fable-5-2"
    assert turns[0]["reasoning_tokens"] == 40

    unknown_api_error = {
        **zero_api_error,
        "message": {
            **zero_api_error["message"],
            "id": "msg_err_unknown",
            "usage": {
                **zero_api_error["message"]["usage"],
                "input_tokens": None,
            },
        },
    }
    transcript.write_text(
        "\n".join(json.dumps(row) for row in (turn1, turn2, unknown_api_error)) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(state.StateError, match="session counter"):
        lead.collect_owner_usage(feature, owner=owner, session=session)


@pytest.mark.parametrize("completed_child", ["critic"], indirect=True)
@pytest.mark.parametrize(
    "scope,result,complete",
    [("static", "failed", None), ("debug", "failed", True), ("debug", "passed", False)],
)
def test_critic_cannot_import_false_pass(
    completed_child: tuple[state.Workspace, dict[str, Any]],
    scope: str,
    result: str,
    complete: bool | None,
) -> None:
    """Keep items 6 and 7: AD-623 pilots rejected static records and Claude refs."""
    ws, measured = completed_child
    child = ws.state["lead"]["children"][0]
    evidence = verify.Report(
        checks=[verify.Check("records", "./adlc validate demo", returncode=0)],
        head=state.head(ws.root),
        finished=state.now(),
        dirty=[],
    )
    if scope == "static":
        evidence.checks[0].returncode = 1
    verify._record(ws, evidence)
    if scope == "debug":
        evidence = verify.Report(
            checks=[verify.Check("tests", "pytest", returncode=0)],
            head=state.head(ws.root),
            finished=state.now(),
            dirty=[],
            scope=scope,
            stage=child["stage"],
            stage_run=child["run_seq"],
            result=result,
            required_selection_complete=complete,
        )
        verify._record(ws, evidence)
        ws = state.load(ws.root, ws.slug)
        ws.state["lead"]["children"][0]["verification_runs"].append(evidence.seq)
        lead.checkpoint(ws)
    before = pair(ws)
    with pytest.raises(state.StateError):
        lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    assert pair(ws) == before
    evidence.checks[0].returncode = 0
    if scope == "debug":
        evidence.result = "passed"
        evidence.required_selection_complete = True
    path = verify._records_path(ws.root, ws.slug)
    runs, _ = verify._load_records(path)
    runs[-1] = verify._record_entry(evidence, evidence.seq)
    verify._save_records(path, runs)
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    accepted = state.load(ws.root, ws.slug).state
    assert accepted["history"][-1]["stage"] == "spec-review"
    assert accepted["history"][-1]["verdict"] == "approve"
    usage_ref = accepted["lead"]["children"][0]["accepted"]["usage_ref"]
    row = next(row for row in accepted["execution"] if row.get("ref") == usage_ref)
    assert row["source"] == measured["identity"]["tool"]
    assert row["session_digest"] == collector.session_digest(
        row["source"], measured["session"]
    )
    assert row["usage"] == measured["usage"]
    before = pair(ws)
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    assert pair(ws) == before


@pytest.mark.parametrize(
    "condition", ["unavailable", "reused", "running", "missing-exit", "surviving-group"]
)
def test_live_or_unresolved_child_is_not_accepted(
    completed_child: tuple[state.Workspace, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    condition: str,
) -> None:
    ws, _ = completed_child
    log = ws.root / lead.local(ws)["children"]["child-trial"]["log"]
    inventory = (
        None
        if condition == "unavailable"
        else {456: (1, "reused" if condition == "reused" else "child-start", "fixture")}
        if condition not in ("missing-exit", "surviving-group")
        else {}
    )
    monkeypatch.setattr(worker_observation, "_processes", lambda: inventory)
    group = condition == "surviving-group"
    monkeypatch.setattr(critic_process, "group_runs", lambda pid: group)
    if condition == "missing-exit":
        log.with_suffix(".exit").unlink()
    before = pair(ws)
    answer = lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    assert "accepted" not in answer and pair(ws) == before
    inventory = {}
    group = False
    log.with_suffix(".exit").write_text("0")
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    assert state.load(ws.root, ws.slug).state["lead"]["children"][0]["accepted"]


def test_failed_child_keeps_partial_edits_and_producer(
    completed_child: tuple[state.Workspace, dict[str, Any]],
) -> None:
    ws, _ = completed_child
    log = ws.root / lead.local(ws)["children"]["child-trial"]["log"]
    log.with_suffix(".exit").write_text("1")
    (ws.root / ws.state["lead"]["children"][0]["result"]).unlink()
    lead.finalize_child(ws.root, ws.slug, "child-trial")
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    accepted = state.load(ws.root, ws.slug).state["lead"]["children"][0]["accepted"]
    assert accepted["contributed"] and accepted["producer"]["provider"] == "openai"
    assert (ws.root / "product.py").read_text() == "after\n"


def test_unknown_producer_requires_removal_proof(
    completed_child: tuple[state.Workspace, dict[str, Any]],
) -> None:
    ws, measured = completed_child
    measured["identity"].update(model="unknown", provider="unknown")
    (ws.root / ws.state["lead"]["children"][0]["result"]).unlink()
    lead.finalize_child(ws.root, ws.slug, "child-trial")
    before = pair(ws)
    with pytest.raises(state.StateError):
        lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    assert pair(ws) == before
    (ws.root / "product.py").write_text("before\n")
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    accepted = state.load(ws.root, ws.slug).state["lead"]["children"][0]["accepted"]
    assert not accepted["contributed"] and accepted["removed_input_fingerprint"]


def test_antigravity_lead_start_passes_prompt_interactive(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Interactive Antigravity Lead sessions receive the initial prompt via --prompt-interactive."""
    from adlc import quota

    root = feature.root
    slug = "agy-lead"
    workspace.workspace_dir(root, slug).mkdir(parents=True, exist_ok=True)
    saved = coordination.DriverState(slug, str(root))
    saved.start = {
        "slug": slug,
        "title": "Antigravity Lead",
        "description": "Verify --prompt-interactive on Lead launch.",
        "execution_mode": "lead",
        "lead": {
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "effort": "high",
        },
    }
    saved.save(workspace.workspace_dir(root, slug) / coordination.STATE_FILE)
    captured: list[str] = []

    class FakeOrca:
        def terminal_list(self) -> list[Any]:
            return []

        def terminal_create(self, command: str, title: str, *, worktree: str) -> Any:
            captured.append(command)
            return SimpleNamespace(handle="term_agy_1", title=title)

    monkeypatch.setattr(quota, "read", lambda: quota.Reading())
    monkeypatch.setattr(quota, "with_active", lambda _root, reading: reading)

    result = lead.start_terminal(root, slug, orca=FakeOrca(), saved=saved)

    import shlex

    assert result["action"] == "opened"
    assert len(captured) == 1
    tokens = shlex.split(captured[0])
    settings_idx = tokens.index("--settings")
    settings = json.loads(tokens[settings_idx + 1])
    assert str(root.resolve()) in settings["trustedWorkspaces"]
    idx = tokens.index("--prompt-interactive")
    assert tokens[idx + 1].startswith(
        f"Use the adlc skill as the Lead Author of {slug}."
    )


def test_closed_lead_self_delivery_exempts_merged_lock_activation(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Lead owner itself can activate a merged `.adlc/lock` during
    delivery of a closed feature once no child writer remains active."""
    root = feature.root
    slug = feature.slug
    runtime = lead.local(feature)
    owner_pid = runtime["pid"]
    owner_started = runtime["pid_started"]

    monkeypatch.setattr(
        worker_observation,
        "_processes",
        lambda: {owner_pid: (1, owner_started, "codex -m gpt-6.1-sol")},
    )
    monkeypatch.setattr(lead, "require_writer", lambda _ws: None)

    # Active (non-closed) feature still holds release activation.
    reasons_active = install._candidate_merge_hold_reasons(root, slug=slug, previous={})
    assert "Lead writer or child remains active or unresolved" in reasons_active

    # Closed feature with no active child exempts the Lead's own delivery command.
    import os

    import yaml

    self_pid = os.getpid()
    shell_pid = os.getppid()
    runtime["writer_children"] = [
        {"pid": shell_pid, "started": "shell-start"},
        {"pid": self_pid, "started": "merge-start"},
    ]
    lead.save_local(feature, runtime)
    monkeypatch.setattr(
        worker_observation,
        "_processes",
        lambda: {
            owner_pid: (1, owner_started, "codex -m gpt-6.1-sol"),
            shell_pid: (owner_pid, "shell-start", "zsh -c ./adlc merge"),
            self_pid: (shell_pid, "merge-start", "python -m adlc merge"),
        },
    )

    feature.state["status"] = "closed"
    feature.state["stage"] = "close"
    feature.state["history"] = [
        {
            "seq": 1,
            "stage": "close",
            "verdict": "closed",
            "tool": "codex",
            "model": "gpt-6.1-sol",
            "provider": "openai",
            "effort": "xhigh",
            "started": "2026-12-10T20:00:00Z",
            "finished": "2026-12-10T20:05:00Z",
        }
    ]
    feature.path.write_text(
        yaml.safe_dump(feature.state, sort_keys=False), encoding="utf-8"
    )
    assert install._candidate_merge_hold_reasons(root, slug=slug, previous={}) == []

    # Background worktree dev servers in writer_children do not block closed Lead self-delivery.
    runtime["writer_children"].append({"pid": 999999, "started": "dev-server-start"})
    lead.save_local(feature, runtime)
    monkeypatch.setattr(
        worker_observation,
        "_processes",
        lambda: {
            owner_pid: (1, owner_started, "codex -m gpt-6.1-sol"),
            shell_pid: (owner_pid, "shell-start", "zsh -c ./adlc merge"),
            self_pid: (shell_pid, "merge-start", "python -m adlc merge"),
            999999: (owner_pid, "dev-server-start", "uvicorn main:app"),
        },
    )
    assert install._candidate_merge_hold_reasons(root, slug=slug, previous={}) == []

    # Antigravity Lead without a driven coordinator dispatch also exempts agentWait unknown.
    feature.state["lead"]["owner"]["tool"] = "antigravity"
    feature.path.write_text(
        yaml.safe_dump(feature.state, sort_keys=False), encoding="utf-8"
    )
    install.write_local_state(root, {"active_pin": "pin-1", "assigned_tool": "antigravity"})
    assert install._candidate_merge_hold_reasons(root, slug=slug, previous={}) == []

    # An in-progress merge-approval answering turn is exempted only when every active
    # answering turn belongs to the Lead owner itself; a foreign answering turn or an
    # unanswered question still holds.
    from adlc import collector, operator_record

    lead_session = "lead-native-session"
    lead_terminal = str(runtime.get("terminal") or "term-lead")
    runtime["terminal"] = lead_terminal
    lead.save_local(feature, runtime)
    feature.state["lead"]["owner"]["session_digest"] = collector.session_digest(
        "antigravity", lead_session
    )
    feature.path.write_text(
        yaml.safe_dump(feature.state, sort_keys=False), encoding="utf-8"
    )
    own_turn = {
        "terminal": lead_terminal,
        "session": lead_session,
        "harness": "antigravity",
        "role": "worker",
        "reason": "question",
        "shown": "2026-12-11T15:45:00Z",
        "answered": "2026-12-11T15:51:00Z",
        "turn_ended": "",
        "exited": "",
    }
    monkeypatch.setattr(operator_record, "_read_entries", lambda _root, _slug: [own_turn])
    monkeypatch.setattr(operator_record, "_turn_ended", lambda _root, _entry: False)
    assert install._candidate_merge_hold_reasons(root, slug=slug, previous={}) == []

    # A foreign answering turn (different session or terminal) still holds even alongside own turn.
    foreign_session = {**own_turn, "session": "other-session"}
    monkeypatch.setattr(
        operator_record, "_read_entries", lambda _root, _slug: [own_turn, foreign_session]
    )
    assert "answering turn in progress" in (
        install._candidate_merge_hold_reasons(root, slug=slug, previous={})
    )
    foreign_terminal = {**own_turn, "terminal": "term-other"}
    monkeypatch.setattr(
        operator_record, "_read_entries", lambda _root, _slug: [own_turn, foreign_terminal]
    )
    assert "answering turn in progress" in (
        install._candidate_merge_hold_reasons(root, slug=slug, previous={})
    )
    runtime["terminal"] = ""
    lead.save_local(feature, runtime)
    monkeypatch.setattr(operator_record, "_read_entries", lambda _root, _slug: [own_turn])
    assert "answering turn in progress" in (
        install._candidate_merge_hold_reasons(root, slug=slug, previous={})
    )
    runtime["terminal"] = lead_terminal
    lead.save_local(feature, runtime)

    monkeypatch.setattr(
        operator_record,
        "_read_entries",
        lambda _root, _slug: [{**own_turn, "answered": ""}],
    )
    assert "unanswered operator question" in (
        install._candidate_merge_hold_reasons(root, slug=slug, previous={})
    )
    monkeypatch.setattr(operator_record, "_read_entries", lambda _root, _slug: [own_turn])

    # An active/unresolved ADLC child (delegate or critic) still blocks release activation.
    feature.state["lead"]["children"] = [
        {"id": "child-1", "status": "running", "kind": "delegate"}
    ]
    feature.path.write_text(
        yaml.safe_dump(feature.state, sort_keys=False), encoding="utf-8"
    )
    monkeypatch.setattr(lead, "child_state", lambda _ws, _c: "running")
    assert "Lead writer or child remains active or unresolved" in (
        install._candidate_merge_hold_reasons(root, slug=slug, previous={})
    )
    feature.state["lead"]["children"] = []
    feature.path.write_text(
        yaml.safe_dump(feature.state, sort_keys=False), encoding="utf-8"
    )

    # Non-owner caller (require_writer refuses) still holds, including answering turn.
    def _deny(_ws: Any) -> None:
        raise state.StateError("not owner")

    monkeypatch.setattr(lead, "require_writer", _deny)
    reasons_foreign = install._candidate_merge_hold_reasons(
        root, slug=slug, previous={}
    )
    assert "Lead writer or child remains active or unresolved" in reasons_foreign
    assert "answering turn in progress" in reasons_foreign


def test_lead_checkpoint_prunes_already_exited_writer_children(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Checkpoint prunes exited historical PIDs from writer_children while keeping
    still-running children so PID recycling after hours never causes false holds."""
    runtime = lead.local(feature)
    owner_pid = runtime["pid"]
    owner_started = runtime["pid_started"]
    runtime["writer_children"] = [
        {"pid": 50001, "started": "old-exited"},
        {"pid": 50002, "started": "old-recycled"},
        {"pid": 50003, "started": "still-running"},
    ]
    lead.save_local(feature, runtime)

    monkeypatch.setattr(lead, "require_writer", lambda _ws: None)
    monkeypatch.setattr(
        worker_observation,
        "_processes",
        lambda: {
            owner_pid: (1, owner_started, "codex -m gpt-6.1-sol"),
            50002: (1, "different-start-time", "git fsmonitor--daemon"),
            50003: (owner_pid, "still-running", "python helper.py"),
        },
    )

    lead.checkpoint(feature)

    kept = lead.local(feature)["writer_children"]
    assert kept == [{"pid": 50003, "started": "still-running"}]


@pytest.mark.parametrize("completed_child", ["critic"], indirect=True)
def test_lead_critic_accept_promotes_understated_verdict_on_security_action(
    completed_child: tuple[state.Workspace, dict[str, Any]],
) -> None:
    """Keep-list item 7: a headless critic wrote `approve with changes` alongside
    an `Action: act` security finding, deadlocking Lead accept because manual edits
    invalidated the child fingerprint. Accept mechanically promotes the verdict to
    blocking only after verifying the unedited report."""
    ws, _ = completed_child
    child = ws.state["lead"]["children"][0]
    verify._record(
        ws,
        verify.Report(
            checks=[verify.Check("records", "./adlc validate demo", returncode=0)],
            head=state.head(ws.root),
            finished=state.now(),
            dirty=[],
        ),
    )
    report = ws.root / child["report"]
    report.write_text(
        _current_review_fixture(
            ws.root,
            child["report"],
            "# Review\n\n"
            "## Findings\n\n"
            "### S1 — Unauthenticated access\n\n"
            "- Attacker: anyone\n"
            "- Impact: data\n"
            "- Action: act\n"
            "- Risk: High\n"
            "- Scope revision: none\n"
            "- Proposed decision: fix now.\n\n"
            "## Verdict\n\n"
            "approve with changes\n\n"
            "## Simplicity result\n\n"
            "Result: pass\n\n"
            "## Confirmed finding decisions\n\n"
            "| Finding | Decision | Decided by |\n| --- | --- | --- |\n",
        ),
        encoding="utf-8",
    )
    (ws.root / child["result"]).unlink(missing_ok=True)
    lead.finalize_child(ws.root, ws.slug, child["request_id"])

    # Tampering before accept is still refused.
    tampered = report.read_text(encoding="utf-8")
    report.write_text(tampered.replace("Unauthenticated", "Tampered"), encoding="utf-8")
    with pytest.raises(state.StateError):
        lead.child_command(ws.root, ws.slug, child["request_id"], "accept")
    report.write_text(tampered, encoding="utf-8")

    accepted = lead.child_command(ws.root, ws.slug, child["request_id"], "accept")
    loaded = state.load(ws.root, ws.slug)
    assert loaded.state["history"][-1]["verdict"] == "reject"
    updated_text = report.read_text(encoding="utf-8")
    assert "### S1 — Unauthenticated access" in updated_text
    assert "\nreject\n" in updated_text
    result_path = ws.root / child["result"]
    assert json.loads(result_path.read_text(encoding="utf-8"))["verdict"] == "reject"
    assert (
        hashlib.sha256(result_path.read_bytes()).hexdigest()
        == accepted["accepted"]["result_digest"]
    )
    assert (
        documents.review_closure_problems(
            ws.root,
            child["report"],
            loaded.state,
            child["stage"],
            tuple(child["phases"]),
            "reject",
        )
        == []
    )


def test_closed_lead_feature_with_post_close_repair_derives_and_launches_critic(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list item 7: a closed Lead feature with a post-close delivery repair
    must surface the owed `code-review` in `pending()` and allow `critic launch`
    instead of refusing with `no critic is due for this feature`."""
    import yaml

    from adlc import merge, workflow_rules

    feature.state["status"] = "closed"
    feature.state["stage"] = "close"
    feature.state["history"] = [
        {"seq": 1, "stage": "close", "verdict": "closed", "tool": "codex"}
    ]
    feature.path.write_text(yaml.safe_dump(feature.state, sort_keys=False))

    monkeypatch.setattr(
        merge,
        "post_close_review_next",
        lambda _ws: workflow_rules.NextStage(
            stage="code-review",
            text="code-review (phases ph1-repair)",
            phases=("ph1-repair",),
        ),
    )

    derived = lead.pending(feature)
    assert derived["pending_action"] == "code-review (phases ph1-repair)"
    assert derived["next_command"] == f"./adlc critic launch {feature.slug}"

    # Verify launch_child derives the post-close critic stage (rather than raising
    # before stage selection). Stop right at select_stage so no critic spawns.
    captured: list[str] = []

    def _capture_select(table, st, stage, **kwargs):
        captured.append(stage)
        return None

    monkeypatch.setattr(lead, "require_writer", lambda _ws: None)
    monkeypatch.setattr(stage_selection, "select_stage", _capture_select)
    with pytest.raises(state.StateError):
        lead.launch_child(feature.root, feature.slug, role="critic")
    assert captured == ["code-review"]


def test_code_security_review_accepts_security_approved_when_sibling_code_review_is_open(
    feature: state.Workspace,
) -> None:
    """Keep-list items 6 and 7: when `code-security-review` runs before `resolve`
    on the same product tree whose failing unit tests are already cited by an open
    sibling `code-review`, a completed failing debug run allows `security-approved`
    (while missing citation, different tree, incompatible phases, incomplete
    selection, or static failure still refuses)."""
    head = state.head(feature.root)
    now = state.now()
    static_ok = verify.Report(
        checks=[verify.Check("records", "./adlc validate demo", returncode=0)],
        head=head,
        started=now,
        finished=now,
        dirty=[],
    )
    verify._record(feature, static_ok)
    code_review_run = verify.Report(
        checks=[
            verify.Check(
                "tests", "pytest", returncode=1, failed_tests=("tests/test_a.py::test_x",)
            )
        ],
        head=head,
        started=now,
        finished=now,
        dirty=[],
        tree_before="tree-same",
        tree_after="tree-same",
        scope="debug",
        stage="code-review",
        stage_run=1,
        result="failed",
        feature_reader_modules=(),
        required_selection_complete=True,
    )
    verify._record(feature, code_review_run)
    debug_failed = verify.Report(
        checks=[
            verify.Check(
                "tests", "pytest", returncode=1, failed_tests=("tests/test_a.py::test_x",)
            )
        ],
        head=head,
        finished=state.now(),
        dirty=[],
        tree_before="tree-same",
        tree_after="tree-same",
        scope="debug",
        stage="code-security-review",
        stage_run=2,
        result="failed",
        required_selection_complete=True,
    )
    verify._record(feature, debug_failed)
    review_rel = f"{feature.prefix}/code-review.md"
    (feature.root / review_rel).write_text(
        "## Findings\n\n"
        "### F1 — High — Missing test evidence: test_x fails\n\n"
        f"- Verification run: {code_review_run.seq}\n"
        "- Scope revision: none\n"
        "- Proposed decision: fix now.\n\n"
        "## Verdict\n\ndo not ship\n\n"
        "## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n",
        encoding="utf-8",
    )
    child = {
        "stage": "code-security-review",
        "phases": ["ph1-a"],
        "verification_runs": [static_ok.seq, debug_failed.seq],
    }

    # Control 1: without an open sibling code-review, failed debug run still refuses.
    with pytest.raises(state.StateError):
        lead.check_review_evidence(feature, child, "security-approved")

    # With an open sibling code-review citing the same tree and failed tests, passes.
    feature.state["history"] = [
        {
            "seq": 1,
            "stage": "code-review",
            "started": now,
            "finished": now,
            "verdict": "do not ship",
            "phases": ["ph1-a"],
            "findings": ["F1"],
            "review": review_rel,
        }
    ]
    lead.check_review_evidence(feature, child, "security-approved")

    # Control 2: unphased security review does not match a phased code-review.
    with pytest.raises(state.StateError):
        lead.check_review_evidence(
            feature, {**child, "phases": []}, "security-approved"
        )

    # Control 3: a newly failing test not cited by the open code-review still refuses.
    debug_extra_fail = verify.Report(
        checks=[
            verify.Check(
                "tests", "pytest", returncode=1, failed_tests=("tests/test_b.py::test_new",)
            )
        ],
        head=head,
        finished=state.now(),
        dirty=[],
        tree_before="tree-same",
        tree_after="tree-same",
        scope="debug",
        stage="code-security-review",
        stage_run=2,
        result="failed",
        required_selection_complete=True,
    )
    verify._record(feature, debug_extra_fail)
    with pytest.raises(state.StateError):
        lead.check_review_evidence(
            feature,
            {**child, "verification_runs": [static_ok.seq, debug_extra_fail.seq]},
            "security-approved",
        )

    # Control 4: incomplete selection still refuses even with open code-review.
    debug_incomplete = verify.Report(
        checks=[
            verify.Check(
                "tests", "pytest", returncode=1, failed_tests=("tests/test_a.py::test_x",)
            )
        ],
        head=head,
        finished=state.now(),
        dirty=[],
        tree_before="tree-same",
        tree_after="tree-same",
        scope="debug",
        stage="code-security-review",
        stage_run=2,
        result="failed",
        required_selection_complete=False,
    )
    verify._record(feature, debug_incomplete)
    with pytest.raises(state.StateError):
        lead.check_review_evidence(
            feature,
            {**child, "verification_runs": [static_ok.seq, debug_incomplete.seq]},
            "security-approved",
        )

    # Control 5: static failure still refuses even with open code-review.
    static_failed = verify.Report(
        checks=[verify.Check("records", "./adlc validate demo", returncode=1)],
        head=head,
        finished=state.now(),
        dirty=[],
    )
    verify._record(feature, static_failed)
    with pytest.raises(state.StateError):
        lead.check_review_evidence(
            feature,
            {**child, "verification_runs": [static_failed.seq, debug_failed.seq]},
            "security-approved",
        )


def test_post_close_multiprovider_delivery_repair_allows_independent_critic_and_blocks_overlap(
    completed_child: tuple[state.Workspace, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep-list 7: a multi-provider delivery-repair observation (in adlc.yml or only
    in .driver.json) excludes all of that harness's providers while proving independence
    for other providers across Lead launch and acceptance; an unlisted tool stays unproved."""
    import yaml

    from adlc import policy, stage_selection

    ws, measured = completed_child
    monkeypatch.setattr(stage_selection, "which", lambda command: command)
    table = policy.load(ws.root)
    closed_at = state.now()
    closed = {
        "seq": 1,
        "stage": "close",
        "tool": "antigravity",
        "model": "claude-opus-5-5",
        "provider": "anthropic",
        "finished": closed_at,
    }
    # Driver-only delivery-repair observation (not yet copied into adlc.yml).
    driver_path = workspace.workspace_dir(ws.root, ws.slug) / coordination.STATE_FILE
    driver = coordination.DriverState.load(driver_path, ws.slug, str(ws.root.resolve()))
    driver.observations = [
        {"kind": "delivery-repair", "tool": "antigravity", "at": closed_at}
    ]
    driver.save(driver_path)

    ws.state["status"] = "closed"
    ws.state["stage"] = "close"
    ws.state["history"] = [closed]
    ws.state["observations"] = []
    ws.state["runners"] = {"review": ["antigravity", "claude-code", "grok"]}
    child = ws.state["lead"]["children"][0]
    report_rel = f"{ws.prefix}/code-security-review.md"
    child.update(role="critic", stage="code-security-review", phases=[], report=report_rel)
    ws.path.write_text(yaml.safe_dump(ws.state, sort_keys=False), encoding="utf-8")
    lead.record_saved(ws, lead.control_files(ws))

    extra = coordination.delivery_repair_producers(ws, table, stage="code-security-review")
    chosen = stage_selection.select_stage(
        table, ws.state, "code-security-review", extra_producers=extra
    )
    assert chosen is not None and chosen.tool == "grok" and chosen.independent

    # Explicit critic override on an overlapping provider is refused; independent succeeds.
    ws.state["runners"]["stages"] = {
        "code-security-review": {
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "effort": "high",
        }
    }
    assert (
        stage_selection.select_stage(
            table, ws.state, "code-security-review", extra_producers=extra
        )
        is None
    )
    ws.state["runners"]["stages"]["code-security-review"] = {
        "tool": "grok",
        "model": "grok-4.7",
        "effort": "xhigh",
    }
    explicit_ok = stage_selection.select_stage(
        table, ws.state, "code-security-review", extra_producers=extra
    )
    assert explicit_ok is not None and explicit_ok.tool == "grok" and explicit_ok.independent

    # Driver-only delivery-repair blocks Lead child acceptance for an overlapping google critic.
    report_path = ws.root / report_rel
    report_path.write_text("# code-security-review\n\n## Verdict\n\n`security-approved`\n")
    measured["identity"].update(
        tool="antigravity", model="gemini-4-neon", provider="google", effort="high"
    )
    (ws.root / child["result"]).unlink()
    lead.finalize_child(ws.root, ws.slug, child["request_id"])
    monkeypatch.setattr(lead, "check_review_evidence", lambda *args, **kwargs: None)
    with pytest.raises(state.StateError):
        lead.child_command(ws.root, ws.slug, child["request_id"], "accept")

    # Control: an unlisted harness has no bounded provider set, so independence stays unproved
    # for both selection and Lead child acceptance even when the critic is grok (xai).
    driver.observations = [
        {"kind": "delivery-repair", "tool": "mystery-cli", "at": closed_at}
    ]
    driver.save(driver_path)
    extra_unlisted = coordination.delivery_repair_producers(
        ws, table, stage="code-security-review"
    )
    unproved = stage_selection.select_stage(
        table, ws.state, "code-security-review", extra_producers=extra_unlisted
    )
    assert unproved is not None and not unproved.independent
    measured["identity"].update(
        tool="grok", model="grok-4.7", provider="xai", effort="xhigh"
    )
    (ws.root / child["result"]).unlink()
    lead.finalize_child(ws.root, ws.slug, child["request_id"])
    with pytest.raises(state.StateError):
        lead.child_command(ws.root, ws.slug, child["request_id"], "accept")


def test_lead_start_terminal_replaces_unavailable_lead_preserving_critic_independence(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 7: when an exited Lead hits quota cutoff, start_terminal picks a
    replacement outside prior critic families that still leaves an independent critic."""
    import yaml

    from adlc import quota, stage_selection

    root = feature.root
    slug = feature.slug
    hooks = root / ".codex/adlc-worker.hooks.json"
    hooks.parent.mkdir(parents=True, exist_ok=True)
    hooks.write_text(
        json.dumps(install._default_codex_worker_hooks(), indent=2) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(stage_selection, "which", lambda command: command)
    monkeypatch.setattr(lead, "release_state", lambda _ws: "exited")

    now = state.now()
    base = state.head(root)
    review_rel = f"{feature.prefix}/spec-review.md"
    (root / review_rel).write_text("# spec-review\n\n## Verdict\n\n`approve`\n", encoding="utf-8")
    feature.state["risk"] = "low"
    feature.state["stage"] = "spec-review"
    feature.state["workflow"] = {"route": "all-reviews", "stops": "end-only"}
    feature.state["lead"]["selection"] = {
        "tool": "antigravity",
        "model": "claude-sonnet-5-5",
        "effort": "high",
    }
    feature.state["lead"]["owner"].update(
        tool="antigravity",
        model="claude-sonnet-5-5",
        provider="anthropic",
        effort="high",
    )
    feature.state["lead"]["sessions"] = [
        {
            **feature.state["lead"]["owner"],
            "run_seqs": [1],
            "phase_ids": [],
        }
    ]
    feature.state["history"] = [
        {
            "seq": 1,
            "stage": "specification",
            "tool": "antigravity",
            "model": "claude-sonnet-5-5",
            "provider": "anthropic",
            "effort": "high",
            "started": now,
            "finished": now,
            "base_commit": base,
            "verdict": "ready",
            "notes": "Specified.",
        },
        {
            "seq": 2,
            "stage": "spec-review",
            "tool": "grok",
            "model": "grok-4.7",
            "provider": "xai",
            "effort": "xhigh",
            "started": now,
            "finished": now,
            "base_commit": base,
            "verdict": "approve",
            "review": review_rel,
            "findings": [],
            "notes": "Approved.",
        },
    ]
    feature.path.write_text(
        yaml.safe_dump(feature.state, sort_keys=False), encoding="utf-8"
    )
    lead.record_saved(feature, lead.control_files(feature))

    saved = coordination.DriverState.load(
        workspace.workspace_dir(root, slug) / coordination.STATE_FILE,
        slug,
        str(root),
    )
    saved.start["lead_assessment"] = {"need": "substantial", "source": "assessment"}
    saved.start["lead_pairing"] = {
        "author": {"tool": "antigravity", "model": "claude-sonnet-5-5", "effort": "high"},
        "critic": {"tool": "grok", "model": "grok-4.7", "effort": "xhigh"},
    }
    saved.save(workspace.workspace_dir(root, slug) / coordination.STATE_FILE)

    class FakeReading(quota.Reading):
        def __init__(self, cutoffs: set[str]) -> None:
            super().__init__()
            self._cutoffs = cutoffs

        def at_cutoff(self, tool: str, model: str = "") -> bool:
            return tool in self._cutoffs

        def facts(self, tool: str, model: str = "") -> dict[str, Any]:
            return {"tool": tool, "model": model}

    captured: list[str] = []

    class FakeOrca:
        def terminal_list(self) -> list[Any]:
            return []

        def terminal_create(self, command: str, title: str, *, worktree: str) -> Any:
            captured.append(command)
            return SimpleNamespace(handle="term_codex_replacement", title=title)

    monkeypatch.setattr(quota, "read", lambda: FakeReading({"antigravity", "claude-code"}))
    monkeypatch.setattr(quota, "with_active", lambda _root, reading: reading)

    opened = lead.start_terminal(root, slug, orca=FakeOrca(), saved=saved)
    assert opened["action"] == "opened"
    assert opened["selection"]["tool"] == "codex"
    assert opened["quota"] == {
        "author": {"tool": "codex", "model": opened["selection"]["model"]}
    }
    assert lead.local(feature)["reservation"]["tool"] == "codex"
    assert captured

    # lead.resume() refuses a mismatched model, then succeeds when the reserved model matches.
    from adlc import orca_cli, runtime_identity

    monkeypatch.setattr(orca_cli, "in_orca_terminal", lambda: "term_codex_replacement")
    monkeypatch.setattr(lead, "caller", lambda _tool: ("0123456789abcdef", 99999, "now"))
    monkeypatch.setattr(
        runtime_identity,
        "resolve",
        lambda _root, _tool: SimpleNamespace(
            identity=runtime_identity.RuntimeIdentity("gpt-5.6-sol", "openai", "high")
        ),
    )
    monkeypatch.setattr(
        runtime_identity,
        "_measured",
        lambda *_a, **_kw: (
            runtime_identity.RuntimeIdentity("gpt-5.6-sol", "openai", "high"),
            "",
            True,
        ),
    )
    with pytest.raises(state.StateError):
        lead.resume(root, slug)

    reserved_model = opened["selection"]["model"]
    reserved_effort = opened["selection"]["effort"]
    monkeypatch.setattr(
        runtime_identity,
        "resolve",
        lambda _root, _tool: SimpleNamespace(
            identity=runtime_identity.RuntimeIdentity(reserved_model, "openai", reserved_effort)
        ),
    )
    monkeypatch.setattr(
        runtime_identity,
        "_measured",
        lambda *_a, **_kw: (
            runtime_identity.RuntimeIdentity(reserved_model, "openai", reserved_effort),
            "",
            True,
        ),
    )
    resumed = lead.resume(root, slug)
    assert resumed["owner"]["tool"] == "codex"
    assert resumed["owner"]["model"] == reserved_model
    assert len(state.load(root, slug).state["lead"]["sessions"]) == 2

    # A later normal restart keeps the replacement owner and reports its quota (not stale pairing).
    restarted = lead.start_terminal(root, slug, orca=FakeOrca(), saved=saved)
    assert restarted["selection"]["tool"] == "codex"
    assert restarted["quota"] == {
        "author": {"tool": "codex", "model": reserved_model}
    }
    rt = lead.local(feature)
    rt.pop("launch_pending", None)
    lead.save_local(feature, rt)

    # Explicit --lead is never silently overridden by automatic start_terminal,
    # while explicit lead.replace_terminal(--lead claude-code) authorizes replacement
    # and rejects non-author harnesses such as grok.
    saved.start["lead_explicit"] = True
    saved.save(workspace.workspace_dir(root, slug) / coordination.STATE_FILE)
    monkeypatch.setattr(quota, "read", lambda: FakeReading({"antigravity", "codex"}))
    with pytest.raises(state.StateError):
        lead.start_terminal(root, slug, orca=FakeOrca(), saved=saved)
    with pytest.raises(state.StateError):
        lead.replace_terminal(root, slug, orca=FakeOrca(), model="grok:grok-4.7")

    replaced = lead.replace_terminal(root, slug, orca=FakeOrca(), model="claude-code")
    assert replaced["action"] == "opened"
    assert replaced["selection"]["tool"] == "claude-code"
    assert replaced["quota"]["author"]["tool"] == "claude-code"

    # Control 1: if no independent critic remains outside existing + replacement authors, refuse.
    rt = lead.local(feature)
    rt.pop("launch_pending", None)
    lead.save_local(feature, rt)
    monkeypatch.setattr(
        quota, "read", lambda: FakeReading({"antigravity", "codex", "grok"})
    )
    with pytest.raises(state.StateError):
        lead.replace_terminal(root, slug, orca=FakeOrca(), model="claude-code")

    # Control 2: if a prior critic already used anthropic, claude-code cannot replace Lead.
    current = state.load(root, slug)
    current.state["history"][1].update(
        tool="claude-code", model="claude-opus-5-5", provider="anthropic"
    )
    current.path.write_text(
        yaml.safe_dump(current.state, sort_keys=False), encoding="utf-8"
    )
    lead.record_saved(current, lead.control_files(current))
    monkeypatch.setattr(quota, "read", lambda: FakeReading({"antigravity"}))
    with pytest.raises(state.StateError):
        lead.replace_terminal(root, slug, orca=FakeOrca(), model="claude-code")


def test_lead_publish_notes_reports_and_runs_lead_retry_command(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 7: Lead post-close observation publication names `./adlc lead publish-notes`
    instead of coordinator-only `orca after-wake`, and the command executes for Lead features
    while refusing non-Lead features."""
    import yaml

    from adlc import linear

    root = feature.root
    slug = feature.slug
    driver_path = workspace.workspace_dir(root, slug) / coordination.STATE_FILE
    driver = coordination.DriverState.load(driver_path, slug, str(root.resolve()))
    driver.observations = [
        {
            "at": state.now(),
            "stage": "close",
            "source": "agent",
            "tool": "claude-code",
            "kind": "delivery-repair",
            "count": 1,
            "note": "run 32: test repair: updated fixture",
        }
    ]
    driver.save(driver_path)

    # Before close, publish_notes returns pending with Lead-mode retry command.
    pending = lead.publish_notes(root, slug, orca=SimpleNamespace())
    assert pending["status"] == "pending"
    assert pending["cause"] == "pending-close"
    assert pending["retry"] == f"./adlc lead publish-notes {slug}"

    # CLI `./adlc lead publish-notes <slug>` runs cleanly in Lead mode (never refused as coordinator).
    monkeypatch.setattr(linear, "client", lambda: SimpleNamespace())
    assert control.main(["lead", "publish-notes", slug], root=root) == 0

    # Blocked publication exits non-zero from the CLI.
    feature.state["history"] = [
        {
            "seq": 1,
            "stage": "close",
            "verdict": "closed",
            "tool": "claude-code",
            "model": "claude-opus-5-5",
            "provider": "anthropic",
            "effort": "high",
            "started": state.now(),
            "finished": state.now(),
            "base_commit": state.head(root),
            "notes": "Closed.",
        }
    ]
    feature.state["task"] = ""
    feature.path.write_text(
        yaml.safe_dump(feature.state, sort_keys=False), encoding="utf-8"
    )
    assert control.main(["lead", "publish-notes", slug], root=root) == 1

    # Control: coordinator-mode features still report `orca after-wake` and refuse `lead publish-notes`.
    feature.state.pop("execution_mode", None)
    feature.state.pop("lead", None)
    feature.path.write_text(
        yaml.safe_dump(feature.state, sort_keys=False), encoding="utf-8"
    )
    coord_ws = state.load(root, slug)
    coord_res = linear.publish_notes(SimpleNamespace(), coord_ws)
    assert coord_res["retry"] == f"./adlc orca after-wake {slug} --json"
    with pytest.raises(state.StateError):
        lead.publish_notes(root, slug, orca=SimpleNamespace())


def test_review_evidence_accepts_same_tree_passing_retry_and_atomic_write_preserves_mode(
    feature: state.Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep-list item 7 (v0.2.22 incident): a failed review verification run
    superseded by a passing run on the exact same head and stable tree allows
    accepting a successful verdict, while different-tree or re-failed runs still
    fail closed; atomic writes preserve tracked file modes so child fingerprints
    do not break across sync/upgrade."""
    import stat

    from adlc import install

    head = state.head(feature.root)
    tree = "d3e36e54c673169a8420274ced60649114dd8cb4"
    base = "26acc03a9fea7b8519a7a3b37e10ee5cd57d35d3"
    static_ok = {
        "seq": 15,
        "scope": "static",
        "stage": None,
        "head": head,
        "tree_before": tree,
        "tree_after": tree,
        "passed": True,
    }
    debug_fail = {
        "seq": 16,
        "scope": "debug",
        "stage": "code-review",
        "head": head,
        "tree_before": tree,
        "tree_after": tree,
        "selection_base": base,
        "selector": "feature change and bounded readers",
        "feature_reader_modules": [],
        "keyword": None,
        "marker": None,
        "passed": False,
        "result": "failed",
        "required_selection_complete": True,
    }
    complete_suites = {
        suite: {
            "status": "bounded",
            "collection": "complete",
            "execution": "complete",
            "ids": [],
            "cases": {},
            "pending": [],
            "unfinished": [],
            "missing_required": [],
            "uncollected": [],
        }
        for suite in ("adlc", "unit", "integration")
    }
    debug_pass = {
        "seq": 17,
        "scope": "debug",
        "stage": "code-review",
        "head": head,
        "tree_before": tree,
        "tree_after": tree,
        "selection_base": base,
        "selector": "feature change and bounded readers",
        "feature_reader_modules": [],
        "keyword": None,
        "marker": None,
        "suites": complete_suites,
        "passed": True,
        "result": "passed",
        "required_selection_complete": True,
    }
    child = {
        "stage": "code-review",
        "phases": ["ph1"],
        "input_sha": head,
        "verification_runs": [15, 16],
    }

    # Same-tree passing retry supersedes the earlier failed run.
    monkeypatch.setattr(
        verify, "_load_records", lambda _p: ([static_ok, debug_fail, debug_pass], [])
    )
    lead.check_review_evidence(feature, child, "ship with fixes")

    # Control 1: different tree on the later passing run still refuses.
    other_tree_pass = {**debug_pass, "tree_before": "0" * 40, "tree_after": "0" * 40}
    monkeypatch.setattr(
        verify,
        "_load_records",
        lambda _p: ([static_ok, debug_fail, other_tree_pass], []),
    )
    with pytest.raises(state.StateError, match="failed or incomplete"):
        lead.check_review_evidence(feature, child, "ship with fixes")

    # Control 2: an even later failure on the same tree invalidates the passing retry.
    debug_refail = {**debug_fail, "seq": 18}
    monkeypatch.setattr(
        verify,
        "_load_records",
        lambda _p: ([static_ok, debug_fail, debug_pass, debug_refail], []),
    )
    with pytest.raises(state.StateError, match="failed or incomplete"):
        lead.check_review_evidence(feature, child, "ship with fixes")

    # Control 3: narrower keyword filter or incomplete original run still refuses.
    narrow_pass = {**debug_pass, "keyword": "only_one_case"}
    monkeypatch.setattr(
        verify,
        "_load_records",
        lambda _p: ([static_ok, debug_fail, narrow_pass], []),
    )
    with pytest.raises(state.StateError, match="failed or incomplete"):
        lead.check_review_evidence(feature, child, "ship with fixes")

    incomplete_orig = {**debug_fail, "required_selection_complete": False}
    monkeypatch.setattr(
        verify,
        "_load_records",
        lambda _p: ([static_ok, incomplete_orig, debug_pass], []),
    )
    with pytest.raises(state.StateError, match="failed or incomplete"):
        lead.check_review_evidence(feature, child, "ship with fixes")

    # Atomic write preserves existing 0644 mode, skips identical rewrites, and
    # still replaces unreadable files when explicit mode is given.
    tracked = feature.root / "mode-check.txt"
    tracked.write_text("hello\n", encoding="utf-8")
    tracked.chmod(0o644)
    install._atomic_write_text(tracked, "hello\n")
    assert stat.S_IMODE(tracked.stat().st_mode) == 0o644
    install._atomic_write_text(tracked, "updated\n")
    assert stat.S_IMODE(tracked.stat().st_mode) == 0o644
    assert tracked.read_text(encoding="utf-8") == "updated\n"
    tracked.chmod(0o111)
    install._atomic_write_text(tracked, "repaired\n", mode=0o755)
    assert stat.S_IMODE(tracked.stat().st_mode) == 0o755
    assert tracked.read_text(encoding="utf-8") == "repaired\n"


def test_headless_critic_report_normalization_continues_ids_and_promotes_simplicity(
    feature: state.Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep-list item 7 (v0.2.23 incident): headless critics that restart finding
    IDs (F1/K1) or write `Simplicity result: pass` alongside a K finding cannot
    be edited manually without breaking output_fingerprint; mechanical
    normalization continues unambiguous IDs on headings and structured Request
    check summary lines and promotes pass->fail while leaving prose/evidence
    and nested fences untouched, failing closed on collisions or gaps, and
    rolling back exact bytes/modes if acceptance fails."""
    feature.state["history"] = [
        {
            "seq": 6,
            "stage": "plan-review",
            "verdict": "reject",
            "review": "plan-review.md",
            "findings": ["F1", "F2", "K1"],
            "closure_findings": [],
        }
    ]
    report = (
        "# code-review review — demo\n\n"
        "## Review context\n\nObject: code\n\n"
        "Prior reports: none\nAffected older closures: none\n\n"
        "## Earlier finding checks\n\nNone.\n\n"
        "## Request check\n\n"
        "Meets the request: partly\n\n"
        "Press `F1` to open docs/F1.md; prose stays untouched.\n\n"
        "Defects: F1, F2, F3 — Press `F1` for help\n"
        "Can be removed: K1.\n\n"
        "## Findings\n\n"
        "### F1 — Medium — First mentions F1 in title\n\n"
        "- Scope: ph1.\n- Basis: required-result.\n- Evidence: Press `F1` in docs/F1.md.\n"
        "- Scope revision: none.\n- Proposed decision: fix now.\n\n"
        "### F2 — Low — Second\n\n"
        "- Scope: ph1.\n- Basis: required-result.\n- Evidence: b.\n"
        "- Scope revision: none.\n- Proposed decision: fix now.\n\n"
        "### F3 — Low — Third\n\n"
        "- Scope: ph1.\n- Basis: required-result.\n- Evidence: c.\n"
        "- Scope revision: none.\n- Proposed decision: fix now.\n\n"
        "### K1 — Low — Copy\n\n"
        "- Scope: ph1.\n- Basis: required-result.\n- Evidence: d.\n"
        "- Scope revision: none.\n- Proposed decision: defer.\n\n"
        "````markdown\n"
        "```text\nkeep F1 inside nested fence untouched\n```\n"
        "## Simplicity result\n\nResult: pass\n"
        "````\n\n"
        "## Verdict\n\nship with fixes\n\n"
        "## Simplicity result\n\nResult: pass\n\n"
        "## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n"
    )
    normalized = lead._normalize_headless_critic_report(feature, report)
    assert [f.id for f in documents.read_findings(normalized)] == [
        "F3",
        "F4",
        "F5",
        "K2",
    ]
    assert "### F3 — Medium — First mentions F1 in title" in normalized
    assert "Press `F1` to open docs/F1.md; prose stays untouched." in normalized
    assert "- Evidence: Press `F1` in docs/F1.md." in normalized
    assert "Defects: F3, F4, F5 — Press `F1` for help" in normalized
    assert "Can be removed: K2." in normalized
    assert "keep F1 inside nested fence untouched" in normalized
    # Nested fenced example keeps Result: pass; real section becomes Result: fail.
    assert normalized.count("Result: pass") == 1
    assert normalized.count("Result: fail") == 1
    report_path = feature.root / "docs/features/demo/code-review.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(normalized, encoding="utf-8")
    assert (
        documents.review_problems(
            feature.root,
            "docs/features/demo/code-review.md",
            documents.previous_findings(feature.state),
            simplicity=True,
        )
        == []
    )

    # Control 1: source collision with Earlier finding checks refuses renumbering.
    ambiguous = report.replace(
        "## Earlier finding checks\n\nNone.",
        "## Earlier finding checks\n\n"
        "| Finding | Report | Decision | Result | Evidence | Blocks | Scope |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| F1 | plan-review.md | fix now | verified-fix | ok | no | ph1 |",
    )
    norm_amb = lead._normalize_headless_critic_report(feature, ambiguous)
    assert [f.id for f in documents.read_findings(norm_amb)] == [
        "F1",
        "F2",
        "F3",
        "K2",
    ]

    # Control 2: destination collision in Confirmed finding decisions refuses renumbering.
    dest_collision = report.replace(
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n",
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n"
        "| F4 | fix now | user |\n",
    )
    norm_dest = lead._normalize_headless_critic_report(feature, dest_collision)
    assert [f.id for f in documents.read_findings(norm_dest)] == [
        "F1",
        "F2",
        "F3",
        "K2",
    ]

    # Control 3: never weaken Result: fail to pass when no K finding is present.
    no_k_fail = (
        "## Findings\n\n### F3 — Low — Only\n\n"
        "- Scope revision: none.\n- Proposed decision: fix now.\n\n"
        "## Verdict\n\nship with fixes\n\n"
        "## Simplicity result\n\nResult: fail\n"
    )
    assert lead._normalize_headless_critic_report(feature, no_k_fail) == no_k_fail

    # Control 4: gapped IDs (F1, F4, F3) are not renumbered.
    gapped = report.replace("### F2 — Low — Second", "### F4 — Low — Gap")
    norm_gap = lead._normalize_headless_critic_report(feature, gapped)
    assert [f.id for f in documents.read_findings(norm_gap) if f.id.startswith("F")] == [
        "F1",
        "F4",
        "F3",
    ]

    # Control 4b: trailing-period ID in Review context protects F1 from renumbering.
    context_period = report.replace(
        "Affected older closures: none", "Affected older closures: F1."
    )
    norm_ctx = lead._normalize_headless_critic_report(feature, context_period)
    assert [f.id for f in documents.read_findings(norm_ctx)] == [
        "F1",
        "F2",
        "F3",
        "K2",
    ]

    # Control 4c: a fenced `### K1` heading never promotes real `Result: pass`.
    fenced_k_only = (
        "## Findings\n\n### F3 — Low — Only\n\n"
        "- Scope revision: none.\n- Proposed decision: fix now.\n\n"
        "````markdown\n```\n### K1 — Low — example\n```\n````\n\n"
        "## Verdict\n\nship with fixes\n\n"
        "## Simplicity result\n\nResult: pass\n"
    )
    assert (
        lead._normalize_headless_critic_report(feature, fenced_k_only)
        == fenced_k_only
    )

    # Control 5: child accept rolls back exact CRLF bytes and file modes when a
    # post-write step (e.g. store_session_usage) fails.
    crlf_bytes = report.replace("\n", "\r\n").encode("utf-8")
    report_path.write_bytes(crlf_bytes)
    report_path.chmod(0o644)
    result_rel = "docs/features/demo/child-req-1.json"
    result_path = feature.root / result_rel
    head_sha = state.head(feature.root)
    files_before = lead.input_files(feature, result=result_rel)
    report_rel = "docs/features/demo/code-review.md"
    before_without_report = {
        k: v for k, v in files_before.items() if k != report_rel
    }
    raw_result = {
        "request_id": "req-1",
        "input_sha": head_sha,
        "input_fingerprint": "fp-in",
        "output_fingerprint": lead.file_digest(files_before),
        "changed_paths": [report_rel],
        "report_digest": hashlib.sha256(
            report_path.read_text(encoding="utf-8").encode()
        ).hexdigest(),
        "completion": "completed",
        "verdict": "ship with fixes",
        "ended": "2026-01-01T00:01:00Z",
        "identity": {
            "tool": "claude-code",
            "provider": "anthropic",
            "model": "claude-sonnet-4-6",
            "effort": "high",
        },
        "usage": {"input_tokens": 10, "output_tokens": 5},
        "session_digest": "sess-digest",
    }
    result_bytes = (json.dumps(raw_result, indent=2) + "\n").encode("utf-8")
    result_path.write_bytes(result_bytes)
    result_path.chmod(0o644)
    feature.state["lead"]["children"] = [
        {
            "request_id": "req-1",
            "role": "critic",
            "stage": "code-review",
            "phases": [],
            "files": [report_rel],
            "report": report_rel,
            "result": result_rel,
            "input_sha": head_sha,
            "input_fingerprint": "fp-in",
            "selection": {
                "tool": "claude-code",
                "provider": "anthropic",
                "model": "claude-sonnet-4-6",
                "effort": "high",
            },
            "started": "2026-01-01T00:00:00Z",
            "verification_runs": [],
            "status": "running",
            "accepted": None,
        }
    ]
    monkeypatch.setattr(state, "load", lambda _root, _slug: feature)
    monkeypatch.setattr(lead, "require_writer", lambda _ws: None)
    lead.save_local(
        feature,
        {
            "children": {
                "req-1": {
                    "log": "docs/features/demo/child-req-1.log",
                    "owner_id": "owner-1",
                    "before": before_without_report,
                    "index": "",
                }
            }
        },
    )
    monkeypatch.setattr(lead, "child_state", lambda _ws, _c: "completed")
    monkeypatch.setattr(
        lead,
        "measured_child",
        lambda _ws, _c: {
            "identity": raw_result["identity"],
            "usage": raw_result["usage"],
            "session": "sess-1",
        },
    )
    monkeypatch.setattr(
        collector, "session_digest", lambda _tool, _sess: "sess-digest"
    )
    monkeypatch.setattr(lead, "check_review_evidence", lambda *_a, **_k: None)
    monkeypatch.setattr(
        stage_selection,
        "verdict_of",
        lambda *_a, **_k: SimpleNamespace(
            same_provider_as_producer=False, producer_unproved=False
        ),
    )
    saw_normalized: list[bool] = []

    def _fake_finish(ws: state.Workspace, *_a: Any, **_k: Any) -> None:
        raw_mid = report_path.read_bytes()
        saw_normalized.append(
            b"\r\n" in raw_mid
            and b"### F3 " in raw_mid
            and b"Result: fail\r\n" in raw_mid
        )
        ws.state["history"].append({"seq": 7})

    monkeypatch.setattr(control, "finish", _fake_finish)
    monkeypatch.setattr(
        lead,
        "store_session_usage",
        lambda *_a, **_k: (_ for _ in ()).throw(
            state.StateError("simulated usage failure")
        ),
    )
    with pytest.raises(state.StateError, match="simulated usage failure"):
        lead.child_command(feature.root, feature.slug, "req-1", "accept")
    assert saw_normalized == [True]
    assert report_path.read_bytes() == crlf_bytes
    assert stat.S_IMODE(report_path.stat().st_mode) == 0o644
    assert result_path.read_bytes() == result_bytes
    assert stat.S_IMODE(result_path.stat().st_mode) == 0o644


def test_closed_idle_lead_checkpoint_and_resume_do_not_dirty_tracked_records(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list item 7: calling `lead checkpoint` or same-owner `lead resume`
    on a closed Lead feature with no open run or unaccepted child must leave
    tracked `adlc.yml` and `timeline.md` byte-identical so `./adlc merge` is not
    blocked by post-close record writes, while still pruning dead local PIDs."""
    closed_at = state.now()
    feature.state["status"] = "closed"
    feature.state["stage"] = "close"
    feature.state["history"] = [
        {
            "seq": 1,
            "stage": "close",
            "verdict": "closed",
            "tool": "codex",
            "model": "gpt-6-astra",
            "provider": "openai",
            "effort": "high",
            "started": closed_at,
            "finished": closed_at,
            "base_commit": state.head(feature.root),
            "notes": "closed cleanly",
        }
    ]
    state.save(feature)
    before_state = feature.path.read_bytes()
    timeline_path = feature.directory / "timeline.md"
    before_timeline = timeline_path.read_bytes()

    runtime = lead.local(feature)
    owner_pid = runtime["pid"]
    owner_started = runtime["pid_started"]
    runtime["writer_children"] = [{"pid": 50099, "started": "exited-child"}]
    lead.save_local(feature, runtime)

    usage_calls: list[str] = []
    monkeypatch.setattr(
        lead,
        "collect_owner_usage",
        lambda *_a, **_k: usage_calls.append("called"),
    )
    monkeypatch.setattr(
        worker_observation,
        "_processes",
        lambda: {owner_pid: (1, owner_started, "codex -m gpt-6-astra")},
    )

    checked = lead.checkpoint(state.load(feature.root, feature.slug))
    assert checked["next_command"] == f"./adlc merge {feature.slug}"
    assert usage_calls == []
    assert feature.path.read_bytes() == before_state
    assert timeline_path.read_bytes() == before_timeline
    assert lead.local(feature)["writer_children"] == []

    resumed = lead.resume(feature.root, feature.slug)
    assert resumed["next_command"] == f"./adlc merge {feature.slug}"
    assert usage_calls == []
    assert feature.path.read_bytes() == before_state
    assert timeline_path.read_bytes() == before_timeline

    # Mutating callers on a closed feature (e.g. post-close child launch/accept
    # or replacement claim) pass write_closed=True and still persist state.
    persisted = lead.checkpoint(
        state.load(feature.root, feature.slug), write_closed=True
    )
    assert persisted["next_command"] == f"./adlc merge {feature.slug}"
    assert usage_calls == ["called"]
    assert state.load(feature.root, feature.slug).state["lead"]["checkpoint"] == persisted


def test_lead_direct_to_plan_escalation_keeps_pre_plan_entries_phase_free(
    feature: state.Workspace,
) -> None:
    """Keep-list item 7: a Lead feature that starts direct (no plan, `phases: []`),
    blocks in `implement`, and later writes a `plan` must allow freezing the plan's
    phase inventory without retroactively rejecting pre-plan `phases: []` entries,
    while still rejecting empty `phases: []` on post-plan entries."""
    now = state.now()
    base = state.head(feature.root)
    feature.state["risk"] = "medium"
    feature.state["workflow"] = {"route": "plan", "stops": "no-stops"}
    feature.state["stage"] = "plan"
    feature.state["phases"] = [{"id": "ph1-server-support", "status": "required"}]
    feature.state["history"] = [
        {
            "seq": 1,
            "stage": "specification",
            "verdict": "done",
            "tool": "codex",
            "model": "gpt-6-astra",
            "provider": "openai",
            "effort": "high",
            "started": now,
            "finished": now,
            "base_commit": base,
            "notes": "specified directly",
        },
        {
            "seq": 2,
            "stage": "implement",
            "phases": [],
            "verdict": "blocked",
            "tool": "codex",
            "model": "gpt-6-astra",
            "provider": "openai",
            "effort": "high",
            "started": now,
            "finished": now,
            "base_commit": base,
            "notes": "blocked pending server plan",
        },
        {
            "seq": 3,
            "stage": "plan",
            "verdict": "done",
            "tool": "codex",
            "model": "gpt-6-astra",
            "provider": "openai",
            "effort": "high",
            "started": now,
            "finished": now,
            "base_commit": base,
            "notes": "planned server support",
        },
    ]
    assert lifecycle._lifecycle_shape_problems(feature.state) == []

    # Control: a post-plan non-repair implement entry with empty phases is still refused.
    feature.state["stage"] = "implement"
    feature.state["history"].append(
        {
            "seq": 4,
            "stage": "implement",
            "phases": [],
            "verdict": "done",
            "tool": "codex",
            "model": "gpt-6-astra",
            "provider": "openai",
            "effort": "high",
            "started": now,
            "finished": now,
            "base_commit": base,
            "notes": "missing post-plan phase ids",
        }
    )
    assert any(
        "history[3] implement entry needs phases: [ids]" in p
        for p in lifecycle._lifecycle_shape_problems(feature.state)
    )
