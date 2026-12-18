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
    orca_cli,
    policy,
    review_import,
    runtime_identity,
    stage_selection,
    state,
    verify,
    worker_observation,
    workspace,
)

#: `ps` start texts: one process, the same process as a session in another time
#: zone or language reads it, and another process that received the number.
SAVED_START = "Tue Dec 15 10:00:00 2026"
SAME_IN_ANOTHER_ZONE = "Tue Dec 15 15:00:00 2026"
SAME_IN_ANOTHER_LANGUAGE = "mar. 15 déc. 10:00:00 2026"
ANOTHER_START = "Tue Dec 15 10:07:11 2026"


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


def test_lead_plan_updates_the_worktree_card(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AD-530: the card stayed blank throughout a live Lead plan."""
    cards = []
    monkeypatch.setenv(orca_cli.TERMINAL_HANDLE, "term_lead")
    client = SimpleNamespace(worktree_set=lambda **kwargs: cards.append(kwargs))
    monkeypatch.setattr(orca_cli, "Orca", lambda **kwargs: client)
    now = state.now()
    feature.state.update(
        risk="low",
        workflow={"route": "plan", "stops": "no-stops"},
        history=[
            {
                "seq": 1,
                "stage": "specification",
                "started": now,
                "finished": now,
                "base_commit": state.head(feature.root),
                "verdict": "ready",
                "tool": "codex",
                "model": "gpt-6.1-sol",
                "provider": "openai",
                "effort": "xhigh",
                "notes": "Write a plan.",
            }
        ],
    )
    control.start(feature, "plan", "codex", now)
    state.save(feature)
    assert cards == [
        {
            "worktree": f"path:{feature.root}",
            "comment": "plan running on codex",
            "workspace_status": "in-progress",
        }
    ]
    for reason in ("timer", "quota", "tests"):
        control.open_wait(feature, "system-wait", reason, now)
        state.save(feature)
        assert cards[-1]["comment"] == f"plan waiting for {reason}"
        control.close_wait(feature, "system-wait", now)
        state.save(feature)
        assert cards[-1] == cards[0]
    control.operator_hold(feature, now, release=False, by="author")
    state.save(feature)
    assert cards[-1]["comment"] == "plan held by you"
    control.operator_hold(feature, now, release=True, by="author")
    state.save(feature)
    assert cards[-1] == cards[0]


@pytest.mark.parametrize("automatic", [False, True])
def test_lead_retains_browser_until_authorized_release(
    feature: state.Workspace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    automatic: bool,
) -> None:
    """AD-657: bind and check must work, and a refused release must keep live work."""
    monkeypatch.chdir(feature.root)
    monkeypatch.setattr(orca_cli, "caller_worktree", lambda: str(feature.root))
    config = feature.root / ".adlc/config.yml"
    config.parent.mkdir(exist_ok=True)
    config.write_text("version: 1\nbrowser: true\n")
    driver = feature.directory / coordination.STATE_FILE
    target = f"path:{feature.root}"
    origin = "http://localhost:5277"
    page = orca_cli.BrowserPage("ef6986f6-cc1c-434a-8200-4db36bf4259e", origin)
    pages: list[orca_cli.BrowserPage] = []

    def create(worktree: str, url: str) -> str:
        assert (worktree, url) == (target, origin)
        assert not pages
        pages.append(page)
        return page.page_id

    def close(worktree: str, page_id: str) -> None:
        assert (worktree, page_id) == (target, page.page_id)
        pages.remove(page)

    client = SimpleNamespace(
        browser_pages=lambda worktree: tuple(pages) if worktree == target else (),
        browser_create=create,
        browser_close=close,
    )
    monkeypatch.setattr(orca_cli, "Orca", lambda **kw: client)
    feature.state["workflow"] = {"route": "direct", "stops": "no-stops"}
    run = {
        "seq": 1, "kind": "run", "stage": "implement", "tool": "codex",
        "started": state.now(), "ended": None,
    }
    feature.state["execution"].append(run)
    _write_record(feature)

    def browser(action: str, *args: str, status: int = 0) -> dict:
        argv = ["orca", "browser", action, feature.slug, "--json", *args]
        assert control.main(argv, root=feature.root) == status
        return json.loads(capsys.readouterr().out)

    reference = browser("bind", "--origin", origin)["reference"]
    assert reference == {"page_id": page.page_id, "origin": origin, "owner": "worker"}
    assert browser("bind", "--origin", origin)["reference"] == reference
    before = driver.read_bytes()
    run["stage"] = "plan"
    _write_record(feature)
    assert browser("release", status=1)["code"] == "forbidden"
    assert driver.read_bytes() == before
    assert pages == [page]
    run["stage"] = "close"
    _write_record(feature)
    assert browser("check")["reference"] == reference

    def finish() -> None:
        control.finish(
            state.load(feature.root, feature.slug), state.now(), tool="codex",
            model="gpt-6.1-sol", provider="openai", effort="xhigh",
            verdict="closed", notes="Close the trial.",
        )

    with monkeypatch.context() as other:
        other.setattr(lead, "caller", lambda tool: ("b" * 16, 200, "start-b"))
        if automatic:
            with pytest.raises(state.StateError):
                finish()
        else:
            assert browser("release", status=1)["code"] == "forbidden"
    assert driver.read_bytes() == before
    assert pages == [page]
    if automatic:
        finish()
    else:
        assert browser("release")["status"] == "released"
    assert not pages
    assert browser("check")["status"] == "not-bound"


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


@pytest.mark.parametrize("inventory", [None, {100: (1, "start-a", "codex")}])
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


@pytest.mark.parametrize("moved,reused", [(True, False), (False, True), (True, True)])
def test_resume_open_run_after_writer_exit(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch, moved: bool, reused: bool
) -> None:
    """Items 2 and 7, AD-683: a moved Lead session could not continue its open
    run, because a reassigned process number and the earlier terminal each
    read as a writer that might still run."""
    control.start(feature, "specification", "codex", state.now())
    state.save(feature)
    run = lifecycle.open_run(feature.state)
    assert run
    edit = feature.root / "draft.md"
    edit.write_text("in progress")
    runtime = lead.local(feature)
    runtime.update(
        terminal="term_old",
        pid_started=SAVED_START,
        writer_children=[{"pid": 101, "started": SAVED_START}],
    )
    lead.save_local(feature, runtime)
    target = "term_new" if moved else "term_old"
    monkeypatch.setenv(orca_cli.TERMINAL_HANDLE, target)
    monkeypatch.setattr(lead, "update_card", lambda *args, **kwargs: None)
    monkeypatch.setattr(lead, "caller", lambda tool: ("b" * 16, 200, "start-b"))
    inventory = {200: (1, "start-b", "codex"), 101: (1, SAVED_START, "python")}
    monkeypatch.setattr(worker_observation, "_processes", lambda: inventory)
    before = pair(feature)
    with pytest.raises(state.StateError):
        lead.resume(feature.root, feature.slug)
    assert pair(feature) == before and lead.local(feature) == runtime
    # Only the saved child's exit changes; a reassigned number is another process.
    del inventory[101]
    if reused:
        inventory.update(
            {100: (1, ANOTHER_START, "other"), 101: (1, ANOTHER_START, "other")}
        )
    lead.resume(feature.root, feature.slug)
    current = state.load(feature.root, feature.slug)
    assert current.state["lead"]["owner"]["session_digest"] == "b" * 16
    assert lead.local(current)["terminal"] == target
    assert lifecycle.open_run(current.state) == run
    assert edit.read_text() == "in progress"
    lead.checkpoint(current)


@pytest.mark.parametrize("seen", [SAME_IN_ANOTHER_ZONE, SAME_IN_ANOTHER_LANGUAGE])
def test_live_lead_keeps_its_feature_in_another_time_zone(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch, seen: str
) -> None:
    """Item 5: `ps` prints a start in the time zone and the language of its
    caller, so a second session must not take the feature of a Lead that
    still runs when it reads another text for the same start."""
    runtime = lead.local(feature)
    runtime.update(pid_started=SAVED_START)
    lead.save_local(feature, runtime)
    monkeypatch.setattr(lead, "update_card", lambda *args, **kwargs: None)
    monkeypatch.setattr(lead, "caller", lambda tool: ("b" * 16, 200, "start-b"))
    inventory = {200: (1, "start-b", "codex"), 100: (1, seen, "codex")}
    monkeypatch.setattr(worker_observation, "_processes", lambda: inventory)
    before = pair(feature)
    with pytest.raises(state.StateError):
        lead.resume(feature.root, feature.slug)
    assert pair(feature) == before and lead.local(feature) == runtime
    # Only the start of the process at the saved number changes: no time zone
    # explains it, so the number belongs to another process.
    inventory[100] = (1, ANOTHER_START, "other")
    lead.resume(feature.root, feature.slug)
    assert (
        state.load(feature.root, feature.slug).state["lead"]["owner"]["session_digest"]
        == "b" * 16
    )


def test_checkpoint_in_another_time_zone_keeps_a_live_child(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 5: a Lead that still runs keeps writing after its time zone
    changed, and its checkpoint must not drop a saved child that still runs:
    after the Lead exits, that child alone holds the feature."""
    child = {"pid": 101, "started": "Tue Dec 15 10:01:00 2026"}
    runtime = lead.local(feature)
    runtime.update(pid_started=SAVED_START, writer_children=[child])
    lead.save_local(feature, runtime)
    monkeypatch.setattr(lead, "update_card", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        lead, "caller", lambda tool: ("a" * 16, 100, SAME_IN_ANOTHER_ZONE)
    )
    # The child left the Lead's process tree, so only the saved list names it.
    inventory = {
        100: (1, SAME_IN_ANOTHER_ZONE, "codex"),
        101: (1, "Tue Dec 15 15:01:00 2026", "python"),
        200: (1, "start-b", "codex"),
    }
    monkeypatch.setattr(worker_observation, "_processes", lambda: inventory)
    lead.checkpoint(feature)
    assert lead.local(feature)["writer_children"] == [child]
    del inventory[100]
    monkeypatch.setattr(lead, "caller", lambda tool: ("b" * 16, 200, "start-b"))
    before, runtime = pair(feature), lead.local(feature)
    with pytest.raises(state.StateError):
        lead.resume(feature.root, feature.slug)
    assert pair(feature) == before and lead.local(feature) == runtime
    # Only the child's exit changes.
    del inventory[101]
    lead.resume(feature.root, feature.slug)
    assert (
        state.load(feature.root, feature.slug).state["lead"]["owner"]["session_digest"]
        == "b" * 16
    )


def test_pending_launch_keeps_its_terminal(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 2: a second session must not claim the record of a Lead whose
    launch is still pending in its reserved terminal."""
    runtime = lead.local(feature)
    runtime.update(launch_pending=True, terminal="term_reserved")
    lead.save_local(feature, runtime)
    monkeypatch.setenv(orca_cli.TERMINAL_HANDLE, "term_other")
    monkeypatch.setattr(lead, "update_card", lambda *args, **kwargs: None)
    monkeypatch.setattr(lead, "caller", lambda tool: ("b" * 16, 200, "start-b"))
    monkeypatch.setattr(
        worker_observation, "_processes", lambda: {200: (1, "start-b", "codex")}
    )
    before = pair(feature)
    with pytest.raises(state.StateError):
        lead.resume(feature.root, feature.slug)
    assert pair(feature) == before and lead.local(feature) == runtime
    # Only the pending launch changes; the caller and its terminal stay fixed.
    del runtime["launch_pending"]
    lead.save_local(feature, runtime)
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
            "pid_started": SAVED_START,
            "runner_pid": 455,
            "runner_started": SAVED_START,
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
        (json.dumps(saved["runtime"]) + "\n").encode()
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
    lead.collect_owner_usage(feature, owner=owner, session=session)
    retained = next(r for r in feature.state["execution"] if r.get("ref") == row["ref"])
    assert retained["usage"]["input_tokens"] == 710
    assert retained["usage"]["reasoning_tokens"] == 40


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
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    accepted = state.load(ws.root, ws.slug).state
    assert accepted["history"][-1]["stage"] == "spec-review"
    assert accepted["history"][-1]["verdict"] == "approve"
    assert accepted["history"][-1]["verification_runs"][-1]["result"] == (
        "incomplete" if complete is False else "failed"
    )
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
    "condition",
    ["unavailable", "running", "another-time-zone", "missing-exit", "surviving-group"],
)
def test_live_or_unresolved_child_is_not_accepted(
    completed_child: tuple[state.Workspace, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    condition: str,
) -> None:
    """Items 5 and 6: a child that can still write, or that left no exit
    report, is not accepted. Each control changes only the protected condition;
    the numbers of the runner and of a saved descendant already belong to other
    processes, and they hold nothing."""
    ws, _ = completed_child
    runtime = lead.local(ws)
    log = ws.root / runtime["children"]["child-trial"]["log"]
    runtime["children"]["child-trial"]["writer_children"] = [
        {"pid": 457, "started": SAVED_START}
    ]
    lead.save_local(ws, runtime)
    reassigned = {pid: (1, ANOTHER_START, "other") for pid in (455, 457)}
    inventory: dict[int, Any] | None = {
        "unavailable": None,
        "running": {**reassigned, 456: (1, SAVED_START, "fixture")},
        "another-time-zone": {**reassigned, 456: (1, SAME_IN_ANOTHER_ZONE, "fixture")},
        "missing-exit": {**reassigned, 456: (1, ANOTHER_START, "other")},
        "surviving-group": reassigned,
    }[condition]
    monkeypatch.setattr(worker_observation, "_processes", lambda: inventory)
    group = condition == "surviving-group"
    monkeypatch.setattr(critic_process, "group_runs", lambda pid: group)
    if condition == "missing-exit":
        log.with_suffix(".exit").unlink()
    before = pair(ws)
    answer = lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    assert answer["state"] == (
        "running" if condition in ("running", "surviving-group") else "unresolved"
    )
    assert "accepted" not in answer and pair(ws) == before
    if condition == "missing-exit":
        log.with_suffix(".exit").write_text("0")
    elif condition == "surviving-group":
        group = False
    else:
        inventory = {**reassigned, 456: (1, ANOTHER_START, "other")}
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
    accepted = state.load(ws.root, ws.slug).state["lead"]["children"][0]["failure"]
    assert accepted["contributed"] and accepted["producer"]["provider"] == "openai"
    assert (ws.root / "product.py").read_text() == "after\n"


@pytest.mark.parametrize("removed", [False, True])
def test_unknown_producer_keeps_contribution_unless_removed(
    completed_child: tuple[state.Workspace, dict[str, Any]], removed: bool
) -> None:
    ws, measured = completed_child
    measured["identity"].update(model="unknown", provider="unknown")
    (ws.root / ws.state["lead"]["children"][0]["result"]).unlink()
    lead.finalize_child(ws.root, ws.slug, "child-trial")
    if removed:
        (ws.root / "product.py").write_text("before\n")
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    accepted = state.load(ws.root, ws.slug).state["lead"]["children"][0]["accepted"]
    assert accepted["producer"]["model"] == "unknown"
    assert accepted["contributed"] is not removed
    assert bool(accepted["removed_input_fingerprint"]) == removed


def test_quota_keeps_readable_assignments_across_worktrees(
    feature: state.Workspace,
) -> None:
    """AD-674: sibling control or config errors blocked an unrelated Lead start."""
    peer = feature.root / "peer"
    subprocess.run(
        ["git", "worktree", "add", "-q", "--detach", str(peer)],
        cwd=feature.root,
        check=True,
    )
    for slug, model in (("broken", "sonnet"), ("pending", "opus")):
        path = workspace.workspace_dir(peer, slug) / workspace.STATE_FILE
        pending = state.Workspace(peer, slug, path, {})
        lead.save_local(
            pending, {"reservation": {"tool": "claude-code", "model": model}}
        )
    (workspace.workspace_dir(peer, "broken") / lead.LOCAL_FILE).write_text("{}")
    owner = feature.state["lead"]["owner"]
    current = (owner["tool"], owner["model"])
    assert sorted(lead.active_assignments(feature.root)) == sorted(
        [current, ("claude-code", "opus")]
    )

    (peer / ".adlc").mkdir(exist_ok=True)
    (peer / ".adlc/config.yml").write_text("version: 1\nfuture_option: true\n")
    assert lead.active_assignments(feature.root) == [current]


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
    with monkeypatch.context() as current:
        current.setattr(lead.orca_cli, "in_orca_terminal", lambda: lead_terminal)
        assert install._candidate_merge_hold_reasons(root, slug=slug, previous={}) == []
        current.setattr(operator_record, "_read_entries", lambda *_: [foreign_session])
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
        {"request_id": "child-1", "status": "pending", "role": "delegate"}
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


def _sync_trial(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """A leased checkout on `pin-a` whose materialization is replaced by a marker."""
    root = feature.root
    (root / ".adlc").mkdir()
    (root / ".adlc/lock").write_text("version=0.1.1\n")
    install.write_local_state(root, {"active_pin": "pin-a", "slug": feature.slug})
    monkeypatch.setattr(install, "materialize_for_env", lambda *args, **kwargs: None)
    return root / "pin-b"


def _write_record(feature: state.Workspace) -> None:
    import yaml

    feature.path.write_text(
        yaml.safe_dump(feature.state, sort_keys=False), encoding="utf-8"
    )


def test_lead_writer_sync_switches_release_during_open_feature(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 7, AD-637: the live Lead could not activate the release of its
    branch lock, with a run open or between stages. Its own requested switch
    activates and keeps the record and the Lead control file."""
    from adlc import operator_record

    root = feature.root
    pin_b = _sync_trial(feature, monkeypatch)

    def switch_from_pin_a() -> dict[str, Any]:
        install.update_local_state(root, active_pin="pin-a", staged_pin=None)
        record = feature.path.read_bytes()
        control = (feature.directory / ".lead.json").read_bytes()
        result = install.activate_pin_if_idle(root, pin_b, requested=True)
        assert feature.path.read_bytes() == record
        assert (feature.directory / ".lead.json").read_bytes() == control
        return result

    # Control: another command of the same Lead does not switch the release,
    # and neither does a caller of `sync_checkout` other than `./adlc sync`.
    install.update_local_state(root, active_pin="pin-a")
    assert install.activate_pin_if_idle(root, pin_b)["status"] == "staged"
    assert install.read_local_state(root)["active_pin"] == "pin-a"
    monkeypatch.setattr(install, "install_pin", lambda _root: pin_b)
    monkeypatch.setattr(install, "_validate_install_targets", lambda _root: None)
    assert install.sync_checkout(root)["status"] == "staged"
    assert install.read_local_state(root)["active_pin"] == "pin-a"

    # Between stages.
    assert switch_from_pin_a()["status"] == "synced"
    local_state = install.read_local_state(root)
    assert local_state["active_pin"] == "pin-b"
    assert not local_state.get("staged_pin")

    # With a stage run open, and an override that names no cached release.
    feature.state["execution"].append(
        {
            "seq": 1,
            "kind": "run",
            "stage": "specification",
            "tool": "codex",
            "started": "2026-12-14T03:00:00Z",
            "ended": None,
        }
    )
    _write_record(feature)
    install.update_local_state(root, adlc_bin=str(root / "separate-install"))
    assert switch_from_pin_a()["status"] == "synced"
    local_state = install.read_local_state(root)
    assert local_state["active_pin"] == "pin-b"
    assert not local_state.get("adlc_bin")

    # The Lead's own question entries, answered or not, do not hold its switch.
    runtime = lead.local(feature)
    runtime["terminal"] = "term-lead"
    lead.save_local(feature, runtime)
    feature.state["lead"]["owner"]["session_digest"] = collector.session_digest(
        "codex", "7f2c1a9e-3b54-4d86-9c1f-2a6e0b8d4f31"
    )
    _write_record(feature)
    monkeypatch.setattr(
        lead,
        "caller",
        lambda tool: (collector.session_digest("codex", "7f2c1a9e-3b54-4d86-9c1f-2a6e0b8d4f31"), 100, "start-a"),
    )
    own = {
        "terminal": "term-lead",
        "session": "7f2c1a9e-3b54-4d86-9c1f-2a6e0b8d4f31",
        "harness": "codex",
        "role": "worker",
        "reason": "question",
        "shown": "2026-12-14T03:05:00Z",
        "answered": "2026-12-14T03:06:00Z",
        "turn_ended": "",
        "exited": "",
    }
    monkeypatch.setattr(operator_record, "_turn_ended", lambda _root, _entry: False)
    for entries in ([own], [{**own, "answered": ""}]):
        monkeypatch.setattr(
            operator_record, "_read_entries", lambda _root, _slug, e=entries: e
        )
        result = switch_from_pin_a()
        assert result["status"] == "synced", result

    # A question entry of another session holds it.
    for foreign in (
        {**own, "session": "0d9b6c2e-51a7-4e3f-8a40-7c1e5f2b9d63"},
        {**own, "session": "0d9b6c2e-51a7-4e3f-8a40-7c1e5f2b9d63", "answered": ""},
    ):
        monkeypatch.setattr(
            operator_record, "_read_entries", lambda _root, _slug, e=foreign: [own, e]
        )
        assert switch_from_pin_a()["status"] == "staged"
        assert install.read_local_state(root)["active_pin"] == "pin-a"


def test_lead_writer_sync_waits_for_child_and_foreign_caller(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 5: a child that still runs loaded the old release, and a caller
    that is not the Lead writer cannot replace the runtime of a live Lead."""
    root = feature.root
    pin_b = _sync_trial(feature, monkeypatch)

    feature.state["lead"]["children"] = [
        {"request_id": "child-1", "status": "pending", "role": "critic"}
    ]
    _write_record(feature)
    monkeypatch.setattr(lead, "child_state", lambda _ws, _c: "running")
    held = install.activate_pin_if_idle(root, pin_b, requested=True)
    assert held["status"] == "staged"
    assert any("child-1" in reason for reason in held["reasons"])
    assert install.read_local_state(root)["active_pin"] == "pin-a"

    # Control: the same request switches after the child exited.
    monkeypatch.setattr(lead, "child_state", lambda _ws, _c: "exited")
    install.update_local_state(root, staged_pin=None)
    assert install.activate_pin_if_idle(root, pin_b, requested=True)["status"] == "synced"
    assert install.read_local_state(root)["active_pin"] == "pin-b"

    # A caller that is not the Lead writer keeps the release of the live Lead.
    install.update_local_state(root, active_pin="pin-a", staged_pin=None)
    monkeypatch.setattr(lead, "caller", lambda tool: ("b" * 16, 200, "start-b"))
    foreign = install.activate_pin_if_idle(root, pin_b, requested=True)
    assert foreign["status"] == "staged"
    assert install.read_local_state(root)["active_pin"] == "pin-a"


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
        {"pid": 50002, "started": SAVED_START},
        {"pid": 50003, "started": "still-running"},
    ]
    lead.save_local(feature, runtime)

    monkeypatch.setattr(lead, "require_writer", lambda _ws: None)
    monkeypatch.setattr(
        worker_observation,
        "_processes",
        lambda: {
            owner_pid: (1, owner_started, "codex -m gpt-6.1-sol"),
            50002: (1, ANOTHER_START, "git fsmonitor--daemon"),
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

    raw = report.read_bytes()
    report.write_text("## Verdict\napprove\n")
    edited = report.read_bytes()
    subprocess.run(["git", "add", child["report"]], cwd=ws.root, check=True)
    report.chmod(0o600)
    before = subprocess.check_output(["git", "write-tree"], cwd=ws.root)
    lead.child_command(ws.root, ws.slug, child["request_id"], "accept")
    loaded = state.load(ws.root, ws.slug)
    entry = loaded.state["history"][-1]
    assert entry["verdict"] == "reject"
    assert entry["original_report_digest"] == hashlib.sha256(raw).hexdigest()
    assert entry["report_changed"]
    assert report.read_bytes() == edited
    assert subprocess.check_output(["git", "write-tree"], cwd=ws.root) == before
    assert [f.action for f in documents.review_findings(ws.root, loaded.state, entry)] == ["act"]
    assert control._effective_next_stage(loaded).stage == "resolve"


def test_ad645_rejection_survives_import_and_resolution(feature: state.Workspace) -> None:
    """A report without IDs must not turn a rejection into a closed review."""
    child = {"request_id":"demo", "stage":"code-review", "phases":[],
             "input_sha":state.head(feature.root), "report":f"{feature.prefix}/code-review.md"}
    text = "## Findings\n- A retry loses the first finding.\n## Verdict\ndo not ship\n"
    entry = review_import.review_entry(feature, child, {"reviewed_tree":"unknown", "report_digest":"a"*64}, text)
    assert entry["findings"] == ["F1"]
    assert entry["verdict"] == "do not ship"
    path = feature.root / child["report"]
    feature.state["history"] = [{**entry, "stage":"code-review", "seq":1}]
    path.write_text(text + "\n## Confirmed finding decisions\n\n| Finding | Decision | Decided by |\n| --- | --- | --- |\n| F1 | fix now | default |\n")
    assert not documents.resolution_problems(feature.root, child["report"], ["F1"],record=feature.state)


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
    without satisfying a passing test obligation."""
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

    assert lead.check_review_evidence(feature, child, "security-approved")[-1]["result"] == "failed"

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
    assert lead.check_review_evidence(feature, child, "security-approved")[-1]["result"] == "failed"
    with pytest.raises(state.StateError):
        lead.check_review_evidence(feature, {**child, "verification_runs": [code_review_run.seq]}, "security-approved")


def test_post_close_multiprovider_delivery_repair_prefers_independent_critic_before_overlap(
    completed_child: tuple[state.Workspace, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep-list 7: a multi-provider delivery-repair observation (in adlc.yml or only
    in .driver.json) identifies all of that harness’s providers while proving independence
    for other providers across Lead launch and acceptance; an unlisted tool stays unproved."""
    import yaml

    from adlc import policy, stage_selection

    ws, _ = completed_child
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

    # An explicit overlapping critic remains eligible in a separate session.
    ws.state["runners"]["stages"] = {
        "code-security-review": {
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "effort": "high",
        }
    }
    overlap = stage_selection.select_stage(
        table, ws.state, "code-security-review", extra_producers=extra
    )
    assert overlap and not overlap.independent
    ws.state["runners"]["stages"]["code-security-review"] = {
        "tool": "grok",
        "model": "grok-4.7",
        "effort": "xhigh",
    }
    explicit_ok = stage_selection.select_stage(
        table, ws.state, "code-security-review", extra_producers=extra
    )
    assert explicit_ok is not None and explicit_ok.tool == "grok" and explicit_ok.independent

    # An unlisted producer cannot prove independence.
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

    # A single eligible provider can still review in a separate session.
    rt = lead.local(feature)
    rt.pop("launch_pending", None)
    lead.save_local(feature, rt)
    monkeypatch.setattr(
        quota, "read", lambda: FakeReading({"antigravity", "codex", "grok"})
    )
    assert lead.replace_terminal(root, slug, orca=FakeOrca(), model="claude-code")["action"] == "opened"
    rt = lead.local(feature)
    rt.pop("launch_pending", None)
    lead.save_local(feature, rt)

    # Prior review by the same provider keeps its credit.
    current = state.load(root, slug)
    current.state["history"][1].update(
        tool="claude-code", model="claude-opus-5-5", provider="anthropic"
    )
    current.path.write_text(
        yaml.safe_dump(current.state, sort_keys=False), encoding="utf-8"
    )
    lead.record_saved(current, lead.control_files(current))
    monkeypatch.setattr(quota, "read", lambda: FakeReading({"antigravity"}))
    assert lead.replace_terminal(root, slug, orca=FakeOrca(), model="claude-code")["action"] == "opened"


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
    """A passing retry cannot overwrite the bound failure (0.2.22)."""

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
    child = {"stage": "code-review", "input_sha": head, "verification_runs": [15, 16]}
    debug_pass = {**debug_fail, "seq": 17, "passed": True, "result": "passed"}
    monkeypatch.setattr(verify, "_load_records", lambda _p: ([static_ok, debug_fail, debug_pass], []))
    evidence = lead.check_review_evidence(feature, child, "ship with fixes")
    assert [r["result"] for r in evidence] == ["passed", "failed"]
    retried = lead.check_review_evidence(feature, {**child, "verification_runs": [15, 17]}, "ship")
    assert retried[-1]["result"] == "passed"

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


def test_ad645_restarted_ids_and_security_heading_preserve_findings(
    feature: state.Workspace,
) -> None:
    """AD-636 case 6 and the 0.2.23 restarted-ID incident lost review facts."""
    feature.state["history"] = [{"seq": 1, "stage": "plan-review", "findings": ["F1", "F2", "K1"]}]
    child = {"stage": "code-review", "phases": [], "report": "code-review.md",
             "request_id": "example", "input_sha": state.head(feature.root)}
    text = (
        "## Findings\n#### F1 - High - First\n- Proposed decision: fix now.\n"
        "### **K1**: Low — Copy\n- Proposed decision: remove.\n"
        "### S1 – Unauthenticated access\n- Attacker: anyone\n- Impact: data\n"
        "- Action: act\n- Risk: High\n- Proposed decision: fix now.\n"
        "~~~~\n### F9 — High — An example\n~~~~\n"
        "## Verdict\nship.\n"
    )
    entry = review_import.review_entry(feature, child, {"reviewed_tree":"unknown", "report_digest":"b"*64}, text)
    assert entry["findings"] == ["F3", "K2", "S1"]
    assert entry["simplicity"] == "fail"
    assert entry["verdict"] == "do not ship"
    assert [r["source_id"] for r in entry["finding_records"]] == ["F1","K1","S1"]
    assert [f.id for f in documents.entry_findings(entry,"")] == entry["findings"]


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


@pytest.mark.parametrize("completed_child", ["critic"], indirect=True)
def test_interrupted_critic_cannot_lose_security_objection(
    completed_child: tuple[state.Workspace, dict[str, Any]],
) -> None:
    """A failed review has no credit, but its concrete objection still needs a check."""
    ws, measured = completed_child
    child = ws.state["lead"]["children"][0]
    request = child["request_id"]
    report = ws.root / child["report"]
    approval = report.read_text()
    report.write_text(
        "### S1 – Exposed records\n- Attacker: anyone\n- Impact: data\n"
        "- Action: act\n- Scope revision: none\n- Proposed decision: fix now.\n"
        "### F9\n"
    )
    log = ws.root / lead.local(ws)["children"][request]["log"]
    log.with_suffix(".exit").write_text("1")
    (ws.root / child["result"]).unlink()
    lead.finalize_child(ws.root, ws.slug, request)
    assert lead.child_command(ws.root, ws.slug, request, "collect")["state"] == "failed"
    ws = state.load(ws.root, ws.slug)
    before = pair(ws)
    lead.child_command(ws.root, ws.slug, request, "accept")
    assert pair(ws) == before
    assert not report.exists()
    assert len(ws.state["history"]) == 1
    assert not lead.pending(ws)["child_requests"]
    assert lifecycle.open_run(ws.state)["seq"] == child["run_seq"]
    assert sum((r.get("usage") or {}).get("input_tokens") or 0 for r in ws.state["execution"]) == 100

    retry = {**child, "request_id": "retry"}
    binding = {"reviewed_tree": "unknown", "report_digest": "1" * 64}
    entry = review_import.review_entry(ws, retry, binding, approval)
    assert entry["findings"] == ["S1"]
    assert entry["finding_records"][0]["origin_request_id"] == request
    assert entry["verdict"] == "reject"
    restated = approval.replace(
        "## Findings\n",
        "## Findings\n\n"
        f"### S2 – Anyone can read orders\n- Restates: {request}/S1\n"
        "- Attacker: anyone\n- Impact: data\n- Action: act\n- Scope revision: none\n",
        1,
    )
    retry_entry = review_import.review_entry(ws, retry, binding, restated)
    assert retry_entry["findings"] == ["S1"]
    assert retry_entry["finding_records"][0]["source_id"] == "S2"
    assert retry_entry["verdict"] == "reject"
    checked = approval + f"\nVerified absent: {request}/S1 — Anonymous reads now return 403.\n"
    assert not review_import.review_entry(ws, retry, binding, checked)["findings"]


@pytest.mark.parametrize("verdict", ["reject", ""])
def test_verdict_bullets_are_a_fallback_for_unstructured_reviews(
    feature: state.Workspace, verdict: str
) -> None:
    """In issue 672 the importer counted ten criteria notes as separate findings."""
    child = dict(
        stage="spec-review",
        phases=[],
        report="spec-review.md",
        request_id="demo",
        input_sha=state.head(feature.root),
    )
    binding = dict(reviewed_tree="unknown", report_digest="a" * 64)
    heading = f"## Verdict\n{verdict}\n"
    notes = heading + "- 1. Scope: unchanged.\n- The examples cover the happy path.\n"
    report = "## Findings\n### F1 — High — Missing error case\n- Scope revision: none\n"
    first = review_import.review_entry(feature, child, binding, report + notes)
    assert first["verdict"] == "reject"
    assert first["findings"] == ["F1"]

    objections = ["The export drops rows.", "The preview counts duplicates."]
    bare = heading + "".join(f"- {text}\n" for text in objections)
    entry = review_import.review_entry(feature, child, binding, bare)
    assert entry["verdict"] == "reject"
    assert [item["title"] for item in entry["finding_records"]] == objections

    feature.state["history"] = [
        {
            **first,
            "stage": "spec-review",
            "seq": 1,
            "resolution": [{"seq": 2, "outcome": "all-closed"}],
        }
    ]
    follow_up = {**child, "report": "again.md"}
    checked = "## Earlier finding checks\n- F1 remaining-defect\n" + notes
    again = review_import.review_entry(feature, follow_up, binding, checked)
    assert again["closure_findings"] == ["F1"]
    assert not again["findings"]

    skipped = review_import.review_entry(feature, follow_up, binding, bare)
    assert skipped["closure_findings"] == ["F1"]
    assert [item["title"] for item in skipped["finding_records"]] == objections


def test_supplement_and_prior_closure_cannot_erase_new_objections(feature: state.Workspace) -> None:
    """A verdict supplement once lost objections, while AD-651 stopped bullets inside findings."""
    child = dict(stage="code-review", phases=[], report="new.md", request_id="demo",
                 input_sha=state.head(feature.root))
    binding = dict(reviewed_tree="unknown", report_digest="a" * 64)
    text = "## Findings\n- Anonymous callers can read every order.\n"
    collected = review_import.review_entry(feature, child, binding, text)
    accepted = review_import.review_entry(feature, child, binding, text, {"verdict": "ship"})
    assert collected["finding_records"] == accepted["finding_records"]
    assert accepted["verdict"] == "do not ship"
    assert accepted["findings"] == ["F1"]
    feature.state["history"] = [{**accepted, "stage": "code-review", "seq": 1}]
    mixed = (
        "## Earlier finding checks\n- F1 remaining-defect\n"
        "## Findings\n- A second endpoint leaks addresses.\n"
        "### F1 – High – Missing invoice check\n"
        "Two actions reach this state:\n- A guest opens `/invoices/1`.\n"
        "- Scope revision: none\n"
        "#### F2 – Low – Nested note\n- Scope revision: none\n"
        "#### Details\n- A cached token skips the check.\n"
        "## Verdict\ndo not ship\n"
    )
    entry = review_import.review_entry(feature, {**child, "report": "again.md"}, binding, mixed)
    assert entry["closure_findings"] == ["F1"]
    assert entry["findings"] == ["F2", "F3", "F4"]
    assert "addresses" in entry["finding_records"][2]["excerpt"]
    assert all("cached token" not in r["excerpt"] for r in entry["finding_records"])
    clean_ship = (
        "## Request check\nMeets the request: yes\nDefects: none\n"
        "## Findings\nNone.\n\nCriterion notes:\n"
        "- Architecture: views call composables only.\n"
        "- Regression: callers updated.\n"
        "## Verdict\nship\n## Simplicity result\nResult: pass\n"
    )
    for label, variant in (
        ("blank", clean_ship),
        ("tight", clean_ship.replace("None.\n\nCriterion notes:", "None.\nCriterion notes:")),
        ("bullet", clean_ship.replace("None.\n\nCriterion notes:", "- None.\n\nCriterion notes:")),
        ("zero", clean_ship.replace("Defects: none", "Defects: 0")),
    ):
        clean_entry = review_import.review_entry(
            feature, {**child, "report": f"{label}.md"}, binding, variant
        )
        assert clean_entry["verdict"] == "ship"
        assert clean_entry["findings"] == []
    nonzero_entry = review_import.review_entry(
        feature,
        {**child, "report": "nonzero.md"},
        binding,
        clean_ship.replace("Defects: none", "Defects: 0 blockers, 1 defect: export drops rows"),
    )
    assert len(nonzero_entry["findings"]) == 2
    assert nonzero_entry["verdict"] == "do not ship"
    unmarked_ship = (
        "## Findings\n- Anonymous callers can read every order.\n## Verdict\nship\n"
    )
    unmarked_entry = review_import.review_entry(feature, {**child, "report": "unmarked.md"}, binding, unmarked_ship)
    assert len(unmarked_entry["findings"]) == 1
    assert unmarked_entry["verdict"] == "do not ship"
    with_fixes = clean_ship.replace("## Verdict\nship\n", "## Verdict\nship with fixes\n")
    fixes_entry = review_import.review_entry(feature, {**child, "report": "fixes.md"}, binding, with_fixes)
    assert len(fixes_entry["findings"]) == 2
    assert fixes_entry["verdict"] == "do not ship"
    gap_ship = clean_ship.replace("Meets the request: yes", "Meets the request: partly")
    gap_entry = review_import.review_entry(feature, {**child, "report": "gap.md"}, binding, gap_ship)
    assert len(gap_entry["findings"]) == 2
    assert gap_entry["verdict"] == "do not ship"


def test_finding_id_subheadings_outside_findings_are_ignored(
    feature: state.Workspace,
) -> None:
    """AD-682 / LT-1328: prose subheadings like `### S2 repair check` under
    `## Earlier finding checks` must not be imported as findings, while genuine
    findings inside `## Findings` still are."""
    child = dict(
        stage="code-review",
        phases=["ph1-guard"],
        report="code-review-2.md",
        request_id="req-code-review-2",
        input_sha=state.head(feature.root),
    )
    binding = dict(reviewed_tree="unknown", report_digest="c" * 64)
    feature.state["history"] = [
        {
            "seq": 1,
            "stage": "code-review",
            "review": "code-review-1.md",
            "verdict": "do not ship",
            "findings": ["S2"],
            "phases": ["ph1-guard"],
            "resolution": [{"seq": 2, "outcome": "revised"}],
        }
    ]
    report = (
        "# Code review — demo\n\n"
        "## Earlier finding checks\n\n"
        "| Finding | Report | Decision | Result | Evidence | Blocks | Scope |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| S2 | code-review-1.md | fix now | verified-fix | src/guard.py:12 | no | ph1-guard |\n\n"
        "### S2 repair check\n\n"
        "Verified that the lock check rejects concurrent runs before collection.\n\n"
        "## Findings\n\n"
        "None.\n\n"
        "## Author fixes\n\n"
        "### F4 — Low — Optional prose note outside Findings\n\n"
        "## Simplicity result\n\n"
        "Result: pass\n\n"
        "## Verdict\n\n"
        "ship\n"
    )
    for label, text in (
        ("code-review-2.md", report),
        ("inline-none.md", report.replace("## Findings\n\nNone.\n", "## Findings: None.\n")),
    ):
        entry = review_import.review_entry(
            feature, {**child, "report": label}, binding, text
        )
        assert entry["findings"] == []
        assert entry["finding_records"] == []
        assert entry["closure_findings"] == []
        assert entry["verdict"] == "ship"
        assert "critic_verdict" not in entry
        assert documents.read_findings(text) == []
        assert documents.finding_bodies(text) == {}

    control = report.replace(
        "## Findings\n\nNone.\n",
        "## Findings\n\n"
        "### F1 — High — Unhandled concurrent collection error\n\n"
        "- Scope: ph1-guard\n"
        "- Scope revision: none\n"
        "- Proposed decision: fix now.\n\n"
        "The collector raises instead of returning a refusal.\n",
    )
    control_entry = review_import.review_entry(
        feature, {**child, "report": "control.md"}, binding, control
    )
    assert control_entry["findings"] == ["F1"]
    assert len(control_entry["finding_records"]) == 1
    assert control_entry["finding_records"][0]["source_id"] == "F1"
    assert control_entry["verdict"] == "ship with fixes"
    # `check-exclusion-patterns` / 2026-12-17 simplicity study: `Meets the request: partly`
    # with complete structured findings preserves `ship with fixes` (and `security-approved`
    # on a non-`act` security closure) instead of escalating to a blocking verdict.
    partly_with_fixes = (
        "## Request check\n\nMeets the request: partly\n\nDefects: F1\nCan be removed: nothing\n\n"
        + control.replace("## Verdict\n\nship\n", "## Verdict\n\nship with fixes\n")
    )
    partly_entry = review_import.review_entry(
        feature, {**child, "report": "partly-fixes.md"}, binding, partly_with_fixes
    )
    assert partly_entry["verdict"] == "ship with fixes"
    assert "critic_verdict" not in partly_entry
    sec_ws = state.Workspace(
        root=feature.root,
        slug=feature.slug,
        path=feature.path,
        state={
            "lead": feature.state["lead"],
            "history": [
                {
                    "seq": 1,
                    "stage": "plan-security-review",
                    "review": "plan-sec-1.md",
                    "verdict": "security-approved",
                    "findings": ["S1"],
                    "finding_records": [{"id": "S1", "severity": "", "title": "attend item", "action": "attend"}],
                }
            ],
        },
    )
    sec_report = (
        "## Earlier finding checks\n\n"
        "| Finding | Report | Decision | Result | Evidence | Blocks | Scope |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| S1 | plan-sec-1.md | attend | remaining-defect | still open | no | plan |\n\n"
        "## Request check\n\nMeets the request: partly\n\nDefects: S1\nCan be removed: nothing\n\n"
        "## Findings\n\nNone.\n\n## Verdict\n\nsecurity-approved\n"
    )
    sec_entry = review_import.review_entry(
        sec_ws,
        {**child, "stage": "plan-security-review", "phases": [], "report": "plan-sec-2.md"},
        binding,
        sec_report,
    )
    assert sec_entry["closure_findings"] == ["S1"]
    assert sec_entry["verdict"] == "security-approved"
    doc_findings = documents.read_findings(control)
    assert [f.id for f in doc_findings] == ["F1"]
    assert set(documents.finding_bodies(control)) == {"F1"}

    repeated = (
        "## Findings\n\n"
        "### F1 — High — First finding\n\n"
        "- Scope revision: addition\n"
        "- Proposed decision: fix now.\n\n"
        "First body.\n\n"
        "## Findings\n\n"
        "- Scope revision: none\n\n"
        "### F2 — Low — Second finding\n\n"
        "- Scope revision: none\n"
        "- Proposed decision: fix now.\n"
    )
    rep_doc = documents.read_findings(repeated)
    assert [(f.id, f.scope_revision) for f in rep_doc] == [("F1", "addition"), ("F2", "none")]
    assert "Scope revision: none" not in documents.finding_bodies(repeated)["F1"]
    rep_import = review_import.findings(repeated)
    assert [(f["source_id"], f["scope_revision"]) for f in rep_import] == [
        ("F1", "addition"),
        ("F2", "none"),
    ]

    appendix = report.replace(
        "## Author fixes\n\n### F4 — Low — Optional prose note outside Findings\n\n",
        "# Appendix\n\n### S2 — Repair check\n\nConfirmed the repair.\n\n",
    )
    appendix_entry = review_import.review_entry(
        feature, {**child, "report": "appendix.md"}, binding, appendix
    )
    assert appendix_entry["findings"] == []
    assert appendix_entry["verdict"] == "ship"
    assert documents.read_findings(appendix) == []
    assert documents.finding_bodies(appendix) == {}
    appendix_then_finding = appendix.replace(
        "## Verdict\n\nship\n",
        "## Findings\n\n### F1 — Low — Genuine after appendix\n\n"
        "- Scope revision: none\n- Proposed decision: fix now.\n\n"
        "## Verdict\n\nship\n",
    )
    assert [f.id for f in documents.read_findings(appendix_then_finding)] == ["F1"]
    assert [f["source_id"] for f in review_import.findings(appendix_then_finding)] == ["F1"]


def test_private_child_names_do_not_hide_committable_product_files(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A root wildcard once silently omitted fixtures from the delivered tree."""
    monkeypatch.setattr(workspace, "features_dir", lambda _: Path("work/items"))
    install.update_gitignore(feature.root)

    def ignored(path: str) -> bool:
        return subprocess.run(["git", "check-ignore", "-q", path], cwd=feature.root).returncode == 0

    assert ignored("work/items/demo/child-account.json")
    assert not ignored("tests/fixtures/child-account.json")
    assert not ignored("work/items/demo/fixtures/child-account.json")


def test_closure_reuses_only_the_original_single_scope_answer() -> None:
    """A repeated closure required a second decision for an already answered finding."""
    record = {
        "execution_mode": "lead",
        "decisions": [{"question": "[Q1] Decision for F1 in a.md", "review": "a.md",
                       "decided_by": "user", "id": "D1", "class": "product", "decision": "Decline."}],
        "history": [
            {"stage": "code-review", "seq": 1, "review": "a.md", "findings": ["F1"],
             "finding_records": [{"id": "F1", "scope": "", "scope_revision": "addition", "class": "product"}]},
            {"stage": "code-security-review", "seq": 2, "review": "b.md",
             "closure_findings": ["F1"], "closure_scopes": {"F1": "code"}},
        ],
    }
    assert documents.reusable_answer(record, "b.md", "F1", "product") == "D1"
    record["history"][1]["closure_scopes"]["F1"] = "plan"
    assert not documents.reusable_answer(record, "b.md", "F1", "product")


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
