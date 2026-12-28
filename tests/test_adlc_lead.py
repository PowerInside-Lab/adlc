"""Lead ownership protects committed evidence and a writer that can still run.

ADLC keep-list items 2 and 5. Each refusal keeps record and timeline bytes,
then changes only the ownership or exact-process condition for its control.
"""

from __future__ import annotations

import copy
import hashlib
import json
import shlex
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from _lifecycle_double import (
    _current_review_fixture,
    _git,
    claim_lead,
    lead_session,
    own_feature,
    save_start,
)

from _repo import SRC_ROOT, write_fixture_test_map
from adlc import (
    affected,
    collector,
    control,
    critic_process,
    documents,
    driver_state,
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
    workflow_rules,
    workspace,
)

#: `ps` start texts: one process, the same process as a session in another time
#: zone or language reads it, and another process that received the number.
SAVED_START = "Tue Dec 15 10:00:00 2026"
SAME_IN_ANOTHER_ZONE = "Tue Dec 15 15:00:00 2026"
SAME_IN_UTC = "Tue Dec 15 15:00:00 2026 UTC"
SAME_IN_ANOTHER_LANGUAGE = "mar. 15 déc. 10:00:00 2026"
ANOTHER_START = "Tue Dec 15 10:07:11 2026"
ANOTHER_UTC = "Tue Dec 15 15:07:11 2026 UTC"


def _prepare_lead(tmp_path: Path, selection: dict[str, str]) -> None:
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
    saved = driver_state.DriverState("demo", str(tmp_path))
    saved.start = {
        "title": "Demo",
        "description": "Trial",
        "execution_mode": "lead",
        "lead": selection,
    }
    saved.save(directory / driver_state.STATE_FILE)


@pytest.fixture
def feature(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> state.Workspace:
    _prepare_lead(tmp_path, {"tool": "codex", "model": "gpt-6.1-sol", "effort": "xhigh"})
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


def test_dropped_specification_finishes_without_delivery(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 7: AD-591 left the card active and told the Lead to merge after cancellation."""
    control.start(feature, "specification", "codex", state.now())
    control.finish(
        feature, state.now(), tool="codex", model="gpt-6.1-sol", provider="openai",
        effort="xhigh", verdict="dropped", risk="low", notes="Do not build.",
    )
    state.save(feature)

    assert not lead.status(feature.root, feature.slug)["next"]["next_command"]
    assert not lead.resume(feature.root, feature.slug)["next_command"]
    monkeypatch.setenv(orca_cli.TERMINAL_HANDLE, "term-lead")
    card = {}
    lead.update_card(feature, orca=SimpleNamespace(worktree_set=card.update))
    assert card["workspace_status"] == "completed"


@pytest.mark.parametrize("case", ["no-start", "unclaimed-start", "unowned-record"])
def test_begin_without_a_lead_opens_no_run(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    """Keep-list 2 (AD-738): a session that owns no feature could write over the
    record of a running Lead. The refused command also keeps the pinned release;
    with the Lead's claim alone added, the same command opens the run."""
    clone_repository(git_template, tmp_path)
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "start")
    lead_session(monkeypatch)
    record = workspace.state_path(tmp_path, "demo")
    begin = ["begin", "specification", "demo", "--tool", "claude-code", "--unlinked"]
    begin += ["--title", "Demo"]
    if case == "unowned-record":
        own_feature(tmp_path)
        owned = record.read_bytes()
        ws = state.load(tmp_path, "demo")
        del ws.state["execution_mode"], ws.state["lead"]
        record.write_text(state.dumps(ws.state))
    elif case == "unclaimed-start":
        save_start(tmp_path)
    install.write_local_state(tmp_path, {"active_pin": "0.0.1-fixture"})
    paths = (
        record,
        record.with_name("timeline.md"),
        install.local_state_path(tmp_path),
    )

    def contents() -> list[bytes | None]:
        return [path.read_bytes() if path.is_file() else None for path in paths]

    before = contents()
    assert control.main(begin, root=tmp_path) == 1
    assert contents() == before
    if case == "unowned-record":
        record.write_bytes(owned)
    elif case == "unclaimed-start":
        claim_lead(tmp_path)
    else:
        own_feature(tmp_path)
    assert control.main(begin, root=tmp_path) == 0
    opened = lifecycle.open_run(state.load(tmp_path, "demo").state)
    assert opened and opened["stage"] == "specification"


def pair(ws: state.Workspace) -> tuple[bytes, bytes]:
    return ws.path.read_bytes(), (ws.directory / "timeline.md").read_bytes()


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
    driver = feature.directory / driver_state.STATE_FILE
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
        "version: 1\nlead:\n  author:\n    tool: claude-code\n"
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


def test_split_checkpoint_keeps_writers_from_both_copies(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 5: neither copy can release a command that survived its Lead."""
    runtime = lead.local(feature)
    runtime["writer_children"] = [{"pid": 101, "started": SAVED_START}]
    lead.save_local(feature, runtime)
    runtime["writer_children"] = [{"pid": 102, "started": SAVED_START}]
    (feature.directory / lead.LOCAL_FILE).write_text(json.dumps(runtime))
    inventory = {
        100: (1, "start-a", "codex"),
        101: (1, SAVED_START, "python"),
        102: (1, SAME_IN_ANOTHER_ZONE, "python"),
    }
    monkeypatch.setattr(worker_observation, "_processes", lambda: inventory)
    lead.checkpoint(feature)
    del inventory[100]
    assert lead.release_state(feature) == "running"
    del inventory[101]
    assert lead.release_state(feature) == "unresolved"
    del inventory[102]
    assert lead.release_state(feature) == "exited"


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


def _record_model(path: Path, model: str) -> None:
    turn = {"type": "assistant", "sessionId": path.stem, "message": {"model": model}}
    path.write_text(json.dumps(turn) + "\n")


@pytest.fixture
def released_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[state.Workspace, Path]:
    """An open implementation phase and a new session before its first assistant row."""
    choice = dict(tool="claude-code", model="claude-fable-5-2", effort="high")
    _prepare_lead(tmp_path, choice)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_EFFORT", choice["effort"])
    monkeypatch.setattr(lead, "update_card", lambda *args, **kwargs: None)

    def session(pid: int) -> Path:
        session_id = f"00000000-0000-4000-8000-{pid:012d}"
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session_id)
        monkeypatch.setenv(orca_cli.TERMINAL_HANDLE, f"term_{pid}")
        monkeypatch.setattr(
            worker_observation, "manual_identity", lambda tool: (pid, SAVED_START)
        )
        monkeypatch.setattr(
            worker_observation, "_processes", lambda: {pid: (1, SAVED_START, "claude")}
        )
        path = runtime_identity.claude_transcript(
            tmp_path, {"CLAUDE_CODE_SESSION_ID": session_id}
        )
        assert path
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    _record_model(session(100), choice["model"])
    lead.resume(tmp_path, "demo")
    ws = state.load(tmp_path, "demo")
    ws.state.update(risk="low", workflow={"route": "plan", "stops": "no-stops"})
    instant = state.now()
    ws.state["history"].append(
        {
            **choice,
            "seq": 52,  # Resume implementation run 53 as reported in AD-702.
            "stage": "specification",
            "started": instant,
            "finished": instant,
            "provider": "anthropic",
            "base_commit": state.head(tmp_path),
            "verdict": "done",
            "notes": "Build.",
        }
    )
    control.start(ws, "implement", choice["tool"], instant, phases=("ph5-build",))
    control.start_phase(ws, "ph5-build", instant)
    control.decide(
        ws,
        instant,
        question="Keep the draft?",
        decision="yes",
        by="user",
        klass="product",
    )
    state.save(ws)
    return ws, session(200)


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-fable-5-2"])
def test_resume_implementation_after_model_or_effort_change(
    released_claude: tuple[state.Workspace, Path],
    monkeypatch: pytest.MonkeyPatch,
    model: str,
) -> None:
    """AD-702: a released writer's model and effort blocked an open phase."""
    ws, path = released_claude
    draft = ws.root / "draft.md"
    draft.write_text("unfinished")
    monkeypatch.setenv("CLAUDE_EFFORT", "xhigh")
    _record_model(path, model)
    result = lead.resume(ws.root, ws.slug)
    current = state.load(ws.root, ws.slug)
    owner = current.state["lead"]["owner"]
    assert (owner["model"], owner["effort"], owner["session_digest"]) == (
        model,
        "xhigh",
        collector.session_digest("claude-code", path.stem),
    )
    assert current.state["lead"]["selection"] == ws.state["lead"]["selection"]
    assert current.state["lead"]["sessions"][:-1] == ws.state["lead"]["sessions"]
    assert current.state["lead"]["sessions"][-1]["phase_ids"] == ["ph5-build"]
    run = lifecycle.open_run(ws.state)
    assert run and result["run_seq"] == run["seq"]
    assert lifecycle.open_run(current.state) == run
    assert control._open_row(current.state["execution"], "phase") == ws.state["execution"][-1]
    assert current.state["decisions"] == ws.state["decisions"]
    assert draft.read_text() == "unfinished"
    control.end_phase(current, "ph5-build", state.now())
    state.save(current)


@pytest.mark.parametrize("first_model", [None, "claude-fable-5-2"])
def test_pending_replacement_needs_its_measured_model(
    released_claude: tuple[state.Workspace, Path],
    monkeypatch: pytest.MonkeyPatch,
    first_model: str | None,
) -> None:
    """A launch value alone or another model must not consume the reservation."""
    ws, path = released_claude
    choice = dict(tool="claude-code", model="claude-opus-5-5", effort="high")
    runtime = lead.local(ws)
    runtime.update(launch_pending=True, terminal="term_200", reservation=choice)
    lead.save_local(ws, runtime)
    monkeypatch.setenv(runtime_identity.LAUNCH_TOOL, choice["tool"])
    monkeypatch.setenv(runtime_identity.LAUNCH_MODEL, choice["model"])
    monkeypatch.setenv(runtime_identity.LAUNCH_EFFORT, choice["effort"])
    if first_model:
        _record_model(path, first_model)
    before = pair(ws)
    with pytest.raises(state.StateError):
        lead.resume(ws.root, ws.slug)
    assert pair(ws) == before and lead.local(ws) == runtime
    _record_model(path, choice["model"])
    result = lead.resume(ws.root, ws.slug)
    assert result["owner"]["model"] == choice["model"]
    run = lifecycle.open_run(ws.state)
    assert run and result["run_seq"] == run["seq"]


@pytest.mark.parametrize(
    "seen", [SAME_IN_ANOTHER_ZONE, SAME_IN_UTC, SAME_IN_ANOTHER_LANGUAGE]
)
def test_live_lead_keeps_its_feature_in_another_time_zone(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch, seen: str
) -> None:
    """Item 5: a second session must not take the feature of a Lead that
    still runs when it reads another text (another zone, UTC after upgrade, or
    another language) for the same start."""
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
    inventory[100] = (1, ANOTHER_UTC if seen.endswith(" UTC") else ANOTHER_START, "other")
    lead.resume(feature.root, feature.slug)
    assert (
        state.load(feature.root, feature.slug).state["lead"]["owner"]["session_digest"]
        == "b" * 16
    )


def test_live_lead_keeps_writing_across_legacy_to_utc_upgrade(
    feature: state.Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 5 (AD-685): a live Lead whose `.lead.json` holds a legacy bare
    local `pid_started` keeps writing under UTC `ps` capture, while an
    unrelated UTC start at the same PID is refused."""
    runtime = lead.local(feature)
    runtime.update(pid_started=SAVED_START)
    lead.save_local(feature, runtime)
    monkeypatch.setattr(lead, "update_card", lambda *args, **kwargs: None)
    monkeypatch.setattr(lead, "caller", lambda tool: ("a" * 16, 100, SAME_IN_UTC))
    monkeypatch.setattr(
        worker_observation, "_processes", lambda: {100: (1, SAME_IN_UTC, "codex")}
    )
    lead.checkpoint(feature)

    # Control: an unrelated UTC start refuses writes with unchanged record.
    monkeypatch.setattr(lead, "caller", lambda tool: ("a" * 16, 100, ANOTHER_UTC))
    before = pair(feature)
    with pytest.raises(state.StateError):
        lead.require_writer(feature)
    assert pair(feature) == before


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
    """An exited delegate or critic with exact process evidence."""
    kind = getattr(request, "param", "delegate")
    no_session = kind == "delegate-no-session"
    if no_session:
        kind = "delegate"
    role = "delegate" if kind == "delegate" else "critic"
    stage = {"delegate": "implement", "critic": "spec-review"}.get(kind, kind)
    phases = ["ph1-change"] if stage == "code-security-review" else []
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
        "route": "doc-only" if stage == "spec-review" else "direct",
        "stops": "no-stops",
    }
    feature.state["risk"] = "high" if stage == "code-security-review" else "low"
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
    control.start(
        feature,
        stage,
        identity["tool"],
        instant,
        phases=tuple(phases),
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
    request = orca_cli.new_request_id() if no_session else "child-trial"
    result = f"{feature.prefix}/child-{request}.json"
    child = {
        "request_id": request,
        "role": role,
        "stage": stage,
        "phases": phases,
        "run_seq": feature.state["execution"][-1]["seq"],
        "input_sha": state.head(feature.root),
        "input_fingerprint": lead.fingerprint(feature),
        "files": ["product.py"] if role == "delegate" else [],
        "selection": {key: identity[key] for key in ("tool", "model", "effort")},
        "result": result,
        "report": f"{feature.prefix}/{stage}.md" if role == "critic" else "",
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
            "reviewed_tree": affected.tree_hash(feature.root, feature.slug) if role == "critic" else "",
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
        "session": "" if no_session else "12345678-1234-1234-1234-123456789abc",
        "usage": None if no_session else usage,
    }
    monkeypatch.setattr(lead, "measured_child", lambda *a: copy.deepcopy(measured))
    monkeypatch.setattr(critic_process, "group_runs", lambda pid: False)
    if stage != "code-security-review":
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


def _commit_concurrent_change(ws: state.Workspace, changed: str) -> None:
    (ws.root / changed).parent.mkdir(exist_ok=True)
    (ws.root / changed).write_text("version = 2\n")
    subprocess.run(["git", "add", changed], cwd=ws.root, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "commit", "-qm", "Concurrent change"],
        cwd=ws.root, check=True,
    )


@pytest.mark.parametrize("completed_child", ["delegate-no-session"], indirect=True)
def test_ad739_accept_child_without_session(
    completed_child: tuple[state.Workspace, dict[str, Any]],
) -> None:
    ws, _ = completed_child
    request = ws.state["lead"]["children"][0]["request_id"]
    lead.child_command(ws.root, ws.slug, request, "accept")
    saved = state.load(ws.root, ws.slug)
    assert not state.problems(saved)
    accepted = saved.state["lead"]["children"][0]["accepted"]
    row = next(r for r in saved.state["execution"] if r.get("ref") == accepted["usage_ref"])
    assert not row.get("session_digest")


def test_repeated_acceptance_keeps_one_measured_session(
    completed_child: tuple[state.Workspace, dict[str, Any]],
) -> None:
    ws, _ = completed_child
    # A release commit after the delegate exits must not orphan its measured work.
    _commit_concurrent_change(ws, ".adlc/lock")
    collected = lead.child_command(ws.root, ws.slug, "child-trial", "collect")
    assert collected["changed_paths"] == ["product.py"]
    accepted = lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    assert accepted["accepted"]["contributed"]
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
    if name == ".lead.json":
        saved["runtime"].pop("writer_children")
        restored = (json.dumps(saved["runtime"]) + "\n").encode()
    else:
        restored = saved["files"][path.name].encode()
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


def test_ad609_child_does_not_inherit_the_leads_session(
    completed_child: tuple[state.Workspace, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep-list 2 (AD-609): a child that inherits the session variables of its
    Lead records the Lead's session and effort as its own."""
    ws, _ = completed_child
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    launched: list[dict[str, str]] = []
    popen = subprocess.Popen

    def observed(argv: Any, *args: Any, **kwargs: Any) -> Any:
        if len(argv) > 1 and str(argv[1]) == str(
            Path(critic_process.__file__).resolve()
        ):
            launched.append(kwargs["env"])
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
    session = (
        "CODEX_THREAD_ID",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_EFFORT",
        "ANTIGRAVITY_CONVERSATION_ID",
        runtime_identity.GROK_SESSION,
        "ORCA_TERMINAL_HANDLE",
    )
    for name in (*session, "ADLC_TEST_ORDINARY"):
        monkeypatch.setenv(name, "of-the-lead")
    result = lead.launch_child(
        ws.root,
        ws.slug,
        role="delegate",
        prompt="Change product.py",
        files=("product.py",),
    )
    [environment] = launched
    assert not set(session) & set(environment)
    assert environment["ADLC_TEST_ORDINARY"] == "of-the-lead"
    assert environment[runtime_identity.LAUNCH_TOOL] == result["selection"]["tool"]


def test_ad734_antigravity_lead_replacement_collects_pending_delegate_across_wait_flip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2, 5, 7 (AD-734): a replacement Antigravity Lead can claim and
    collect a finished pending delegate even when the departing session's
    transcript became unreadable and flipped question_waits on the open run,
    while a changed run identity under a pending child is still refused."""
    import sqlite3

    choice = dict(tool="antigravity", model="gemini-4-neon", effort="xhigh")
    _prepare_lead(tmp_path, choice)
    monkeypatch.setattr(lead, "update_card", lambda *a, **kw: None)
    monkeypatch.setattr(lead, "collect_owner_usage", lambda *a, **kw: None)
    monkeypatch.delenv("ADLC_LAUNCH_TOOL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_MODEL", raising=False)
    monkeypatch.delenv("ADLC_LAUNCH_EFFORT", raising=False)

    app_dir = tmp_path.parent / f"{tmp_path.name}-agy"
    app_dir.mkdir(exist_ok=True)
    db_path = app_dir / "conversation_summaries.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE conversation_summaries "
            "(conversation_id TEXT PRIMARY KEY, workspace_uris TEXT NOT NULL)"
        )

    def activate(conv_id: str, pid: int, content: str) -> Path:
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?)",
                (conv_id, json.dumps([tmp_path.resolve().as_uri()])),
            )
        tpath = (
            app_dir / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
        )
        tpath.parent.mkdir(parents=True, exist_ok=True)
        tpath.write_text(content, encoding="utf-8")
        monkeypatch.setenv("ANTIGRAVITY_APP_DATA_DIR", str(app_dir))
        monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", conv_id)
        monkeypatch.setenv(orca_cli.TERMINAL_HANDLE, f"term_{pid}")
        monkeypatch.setattr(
            worker_observation, "manual_identity", lambda _tool: (pid, SAVED_START)
        )
        monkeypatch.setattr(
            worker_observation,
            "_processes",
            lambda: {pid: (1, SAVED_START, "antigravity")},
        )
        return tpath

    valid_turn = (
        json.dumps(
            {
                "step_index": 0,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "model": "gemini-4-neon-xhigh",
            }
        )
        + "\n"
    )
    t_a = activate("40000000-0000-4000-8000-000000000001", 401, valid_turn)
    lead.resume(tmp_path, "demo")
    ws = state.load(tmp_path, "demo")
    instant = state.now()
    ws.state.update(
        risk="low",
        stage="specification",
        workflow={"route": "direct", "stops": "no-stops"},
    )
    ws.state["history"] = [
        {
            "seq": 1,
            "stage": "specification",
            "started": instant,
            "finished": instant,
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "xhigh",
            "base_commit": state.head(tmp_path),
            "verdict": "ready",
            "notes": "Spec.",
            "question_waits": "measured",
        }
    ]
    control.start(
        ws,
        "implement",
        "antigravity",
        instant,
        identity=runtime_identity.RuntimeIdentity("gemini-4-neon", "google", "xhigh"),
    )
    state.save(ws)
    assert lifecycle.open_run(state.load(tmp_path, "demo").state)["question_waits"] == "measured"

    # Attach a finished pending coding delegate to the open implement run.
    (tmp_path / ".gitignore").write_text(
        ".driver.json\n.lead.json\n.adlc-locks/\n.critic-*\n"
    )
    product = tmp_path / "product.py"
    product.write_text("before\n")
    ws = state.load(tmp_path, "demo")
    request_id = "child-ag-1"
    result_rel = f"{ws.prefix}/child-{request_id}.json"
    log_rel = f"{ws.prefix}/.critic-{request_id}.log"
    child = {
        "request_id": request_id,
        "role": "delegate",
        "stage": "implement",
        "phases": [],
        "run_seq": ws.state["execution"][-1]["seq"],
        "input_sha": state.head(tmp_path),
        "input_fingerprint": lead.fingerprint(ws),
        "files": ["product.py"],
        "selection": {"tool": "antigravity", "model": "gemini-4-neon", "effort": "high"},
        "result": result_rel,
        "report": "",
        "status": "pending",
        "started": instant,
        "accepted": None,
        "verification_runs": [],
    }
    runtime = lead.local(ws)
    runtime["children"] = {
        request_id: {
            "log": log_rel,
            "owner_id": runtime["owner_id"],
            "before": lead.input_files(ws, result=result_rel),
            "reviewed_tree": "",
            "index": "",
            "writer_children": [],
        }
    }
    lead.save_local(ws, runtime)
    ws.state["lead"]["children"].append(child)
    lead.checkpoint(ws)

    product.write_text("after\n")
    (tmp_path / log_rel).write_text("")
    critic_process.save(
        (tmp_path / log_rel).with_suffix(".process.json"),
        {
            "run_id": runtime["owner_id"],
            "request_id": request_id,
            "pid": 456,
            "pid_started": SAVED_START,
            "runner_pid": 455,
            "runner_started": SAVED_START,
            "notification_request": "notice",
        },
    )
    (tmp_path / log_rel).with_suffix(".exit").write_text("0")
    usage = collector._usage(
        policy.load(tmp_path),
        "antigravity",
        {"input_tokens": 100, "cached_input_tokens": 0, "output_tokens": 20, "reasoning_tokens": 0},
        "gemini-4-neon",
        "gemini-4-neon",
    )
    measured = {
        "identity": {
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "high",
        },
        "session": "40000000-0000-4000-8000-000000000099",
        "usage": usage,
    }
    monkeypatch.setattr(lead, "measured_child", lambda *a: copy.deepcopy(measured))
    monkeypatch.setattr(critic_process, "group_runs", lambda pid: False)
    lead.finalize_child(tmp_path, "demo", request_id)

    # Departing Lead A exits and its transcript becomes unreadable; Lead B resumes.
    t_a.write_text("{corrupt\n", encoding="utf-8")
    activate("40000000-0000-4000-8000-000000000002", 402, valid_turn)
    resumed = lead.resume(tmp_path, "demo")
    assert resumed["owner"]["session_digest"] == collector.session_digest(
        "antigravity", "40000000-0000-4000-8000-000000000002"
    )
    after_resume = state.load(tmp_path, "demo")
    open_row = lifecycle.open_run(after_resume.state)
    assert open_row is not None and open_row["question_waits"] == "unavailable"
    assert after_resume.state["lead"]["sessions"][0]["unmeasured_wait_seqs"] == [open_row["seq"]]

    # Refusal proof: while the delegate is still pending, changing the open run's
    # identity (stage) still fails closed without writing adlc.yml or timeline.md.
    before_bytes = pair(after_resume)
    bad = state.load(tmp_path, "demo")
    lifecycle.open_run(bad.state)["stage"] = "plan"
    with pytest.raises(state.StateError):
        state.save(bad)
    assert pair(state.load(tmp_path, "demo")) == before_bytes
    # Control: restoring only stage='implement' lets the same run save cleanly.
    lifecycle.open_run(bad.state)["stage"] = "implement"
    state.save(bad)

    # Replacement Lead B collects and accepts the finished pending delegate cleanly.
    collected = lead.child_command(tmp_path, "demo", request_id, "collect")
    assert collected["completion"] == "completed"
    accepted = lead.child_command(tmp_path, "demo", request_id, "accept")
    assert accepted["accepted"] is not None


@pytest.mark.parametrize("stage", ["code-review", "code-security-review"])
@pytest.mark.parametrize("setting", ["prerequisite", "readiness_command"])
def test_ad721_critic_launch_waits_for_the_test_prerequisite(
    feature: state.Workspace,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    setting: str,
) -> None:
    """AD-721. A critic started without test
    results and could only report that they were missing."""
    root = feature.root
    monkeypatch.delenv(verify.RECORDED_RUN_VARIABLE, raising=False)
    monkeypatch.setenv("PYTHONPATH", str(SRC_ROOT))
    python = root / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    python.chmod(0o755)
    write_fixture_test_map(
        root,
        smoke={"adlc": [], "application": []},
        config_overrides={
            "checks": {
                "commands": [],
                "pytest": {
                    "unit": {
                        "lock": "none",
                        setting: ["test", "-e", ".venv/service"],
                    }
                },
            }
        },
    )
    (root / ".gitignore").write_text(
        ".driver.json\n.lead.json\n.adlc-locks/\n.critic-*\n.venv/\n__pycache__/\n.pytest_cache/\n"
    )
    git = ["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    for ref in (
        ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
    ):
        subprocess.run([*git, *ref], check=True)
    module = root / "backend/tests/test_change.py"
    module.parent.mkdir(parents=True)
    module.write_text("def test_change():\n    assert False\n")

    feature.state["workflow"] = {"route": "direct", "stops": "no-stops"}
    feature.state["risk"] = "high"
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
            "base_commit": state.head(root),
            "verdict": "ready",
            "notes": "Bounded fixture.",
        }
    ]
    control.start(
        feature,
        stage,
        "claude-code",
        state.now(),
        identity=runtime_identity.RuntimeIdentity("unknown", "unknown", "unknown"),
    )
    state.save(feature)
    run = lifecycle.open_run(feature.state)
    assert run is not None

    started = []
    popen = subprocess.Popen

    def observed(argv: Any, *args: Any, **kwargs: Any) -> Any:
        if len(argv) > 1 and str(argv[1]) == str(Path(critic_process.__file__).resolve()):
            started.append(argv)
        return popen(argv, *args, **kwargs)

    monkeypatch.setattr(lead.subprocess, "Popen", observed)
    monkeypatch.setattr(verify, "run_with_wait", lambda ws: SimpleNamespace(passed=True, seq=1))
    monkeypatch.setattr(lead.quota, "read", lambda: lead.quota.Reading())
    monkeypatch.setattr(stage_selection, "is_installed", lambda *a: True)
    monkeypatch.setattr(stage_selection, "which", lambda *a: "/fixture/harness")
    monkeypatch.setattr(
        policy.Harness, "headless_argv", lambda *a: (sys.executable, "-c", "pass")
    )
    monkeypatch.setattr(
        lead.orca_cli, "Orca", lambda *a, **kw: SimpleNamespace(executable="/usr/bin/false")
    )

    with pytest.raises(state.StateError):
        lead.launch_child(root, feature.slug, role="critic")
    refused = state.load(root, feature.slug)
    assert not started and not refused.state["lead"]["children"]
    assert lifecycle.open_run(refused.state)["seq"] == run["seq"]

    # Control: only the service changes. The executed test fails, and its
    # failure is evidence for the critic, not a reason to refuse.
    (root / ".venv/service").touch()
    result = lead.launch_child(root, feature.slug, role="critic")
    assert started and result["request_id"]
    [child] = state.load(root, feature.slug).state["lead"]["children"]
    assert child["run_seq"] == run["seq"]
    runs, _ = verify._load_records(workspace.verification_path(root, feature.slug))
    assert [entry["result"] for entry in runs] == ["incomplete", "failed"]
    assert child["verification_runs"][-1] == runs[-1]["seq"]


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
    monkeypatch.setattr(collector, "registered_usage", lambda *a, **kw: {"usage": usage})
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
    extra = ws.root / "notes.md"
    extra.write_text("Keep this note.\n")
    lead.finalize_child(ws.root, ws.slug, "child-trial")
    collected = lead.child_command(ws.root, ws.slug, "child-trial", "collect")
    assert collected["state"] == "pending"
    assert collected["changed_paths"] == ["notes.md", "product.py"]
    extra.write_text("Keep the updated note.\n")
    lead.child_command(ws.root, ws.slug, "child-trial", "accept")
    accepted = state.load(ws.root, ws.slug).state["lead"]["children"][0]["failure"]
    assert accepted["contributed"] and accepted["producer"]["provider"] == "openai"
    assert extra.read_text() == "Keep the updated note.\n"
    assert not lead.pending(state.load(ws.root, ws.slug))["child_requests"]
    assert (ws.root / "product.py").read_text() == "after\n"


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

    # A restored session can switch releases after its old terminal closed
    # without sending a Stop event. The question and its answer stay intact.
    runtime = lead.local(feature)
    runtime["terminal"] = "new-terminal"
    lead.save_local(feature, runtime)
    path = operator_record.record_path(root, feature.slug)
    entry = {
        "terminal": "old-terminal",
        "session": "7f2c1a9e-3b54-4d86-9c1f-2a6e0b8d4f31",
        "harness": "codex",
        "role": "worker",
        "shown": "2026-12-14T03:05:00Z",
        "answered": "2026-12-14T03:06:00Z",
        "turn_ended": "",
    }
    digest = collector.session_digest("codex", entry["session"])
    feature.state["lead"]["owner"]["session_digest"] = digest
    _write_record(feature)
    monkeypatch.setattr(lead, "caller", lambda tool: (digest, 100, "start-a"))
    for question in (entry, {**entry, "answered": ""}):
        original = json.dumps({"entries": [question], "checks": {}, "wakes": []})
        path.write_text(original)
        assert switch_from_pin_a()["status"] == "synced"
        assert path.read_text() == original

    feature.state.update(status="closed", execution=[])
    _write_record(feature)
    path.write_text(json.dumps({"entries": [entry], "checks": {}, "wakes": []}))
    snapshot = path.read_bytes()
    install.update_local_state(root, active_pin="pin-a")
    assert install.activate_merged_lock_pin(root, slug=feature.slug)["status"] == "synced"
    assert install.read_local_state(root)["active_pin"] == "pin-b"
    assert path.read_bytes() == snapshot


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


@pytest.mark.parametrize("completed_child", ["critic"], indirect=True)
def test_changed_spec_keeps_the_attempt_without_approving_new_text(
    completed_child: tuple[state.Workspace, dict[str, Any]],
) -> None:
    """AD-722: importing an earlier approval must not approve a rewritten specification."""
    ws, _ = completed_child
    child = ws.state["lead"]["children"][0]
    original = (ws.root / child["report"]).read_bytes()
    (ws.directory / "spec.md").write_text("Send the message to every recipient.\n")
    outcome = lead.child_command(ws.root, ws.slug, child["request_id"], "accept")
    assert outcome["state"] == "failed"
    assert (ws.root / outcome["failure"]["archive"]).read_bytes() == original
    assert not lead.pending(state.load(ws.root, ws.slug))["child_requests"]


@pytest.mark.parametrize("completed_child", ["code-security-review"], indirect=True)
@pytest.mark.parametrize("verdict", ["do-not-ship", "security-approved"])
def test_captured_review_survives_another_commit_during_review(
    verdict: str,
    completed_child: tuple[state.Workspace, dict[str, Any]],
) -> None:
    """AD-722: a release commit left a completed critic pending and hid its objection."""
    ws, _ = completed_child
    child = ws.state["lead"]["children"][0]
    request = child["request_id"]
    verify._record(
        ws,
        verify.Report(
            checks=[verify.Check("records", "./adlc validate demo", returncode=0)],
            head=child["input_sha"],
            finished=state.now(),
            dirty=[],
        ),
    )
    reviewed = lead.local(ws)["children"][request]["reviewed_tree"]
    assert reviewed != "unknown"
    changed = ".adlc/lock" if verdict == "do-not-ship" else "product.py"
    _commit_concurrent_change(ws, changed)
    finding = (
        "### S28 — A retry drops records\n- Attacker: operator\n- Impact: data loss\n"
        "- Action: act\n- Risk: High\n- Scope revision: none\n- Proposed decision: fix now.\n"
        if verdict == "do-not-ship" else ""
    )
    (ws.root / child["report"]).write_text(f"## Findings\n{finding}\n## Verdict\n{verdict}\n")
    result = ws.root / child["result"]
    lead.finalize_child(ws.root, ws.slug, request)
    saved = result.read_bytes()

    collected = lead.child_command(ws.root, ws.slug, request, "collect")
    assert collected["review"]["verdict"] == verdict
    lead.child_command(ws.root, ws.slug, request, "accept")
    loaded = state.load(ws.root, ws.slug)
    entry = loaded.state["history"][-1]
    assert entry["reviewed_sha"] == child["input_sha"] != state.head(ws.root)
    assert entry["reviewed_tree"] == reviewed
    assert entry["verdict"] == verdict
    assert result.read_bytes() == saved
    assert not lead.pending(loaded)["child_requests"]
    if verdict == "do-not-ship":
        assert entry["findings"] == ["S1"]
        assert control._effective_next_stage(loaded).stage == "resolve"
    else:
        current = affected.tree_hash(ws.root, ws.slug)
        assert current not in (reviewed, "unknown")
        assert workflow_rules.uncovered_reviews(loaded.state, reviewed) == []
        assert workflow_rules.uncovered_reviews(loaded.state, current) == ["code-security-review"]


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


def test_unstructured_review_preserves_single_fallback_without_scraping_prose_bullets(
    feature: state.Workspace,
) -> None:
    """ADLC keep-list items 6 and 7: prose bullets outside
    structured finding headings never inflate into multiple phantom findings,
    while an unstructured report with objections or a negative/missing verdict
    still records one blocking fallback finding instead of a false pass."""
    child = dict(
        stage="code-review",
        phases=[],
        report="code-review.md",
        request_id="demo",
        input_sha=state.head(feature.root),
    )
    binding = dict(reviewed_tree="unknown", report_digest="a" * 64)
    clean_ship = (
        "## Request check\nMeets the request: yes\nDefects: none\n"
        "## Findings\nNone.\n\nCriterion notes:\n"
        "- Architecture: views call composables only.\n"
        "- Regression: callers updated.\n"
        "## Verdict\nship\n"
    )
    clean_entry = review_import.review_entry(feature, child, binding, clean_ship)
    assert clean_entry["verdict"] == "ship"
    assert clean_entry["findings"] == []

    # Structured finding alongside prose bullets in Findings and Verdict imports only F1.
    structured = (
        "## Findings\n"
        "- Summary bullet outside heading.\n"
        "### F1 — High — Missing error case\n"
        "- Scope revision: none\n"
        "## Verdict\nship with fixes\n"
        "- 1. Scope: unchanged.\n"
        "- Criterion note: defect is localized.\n"
    )
    first = review_import.review_entry(feature, child, binding, structured)
    assert first["findings"] == ["F1"]
    assert first["verdict"] == "ship with fixes"

    # Unstructured findings or bare negative verdict produce one blocking fallback finding.
    unmarked = "## Findings\n- Anonymous callers can read every order.\n"
    accepted = review_import.review_entry(feature, child, binding, unmarked, {"verdict": "ship"})
    assert accepted["verdict"] == "do not ship"
    assert accepted["findings"] == ["F1"]

    bare_reject = "## Verdict\ndo not ship\n- The export drops rows.\n- The preview counts duplicates.\n"
    rejected = review_import.review_entry(feature, {**child, "report": "bare.md"}, binding, bare_reject)
    assert rejected["verdict"] == "do not ship"
    assert len(rejected["finding_records"]) == 1


def test_prose_only_findings_on_clean_positive_review_produce_no_findings(
    feature: state.Workspace,
) -> None:
    """AD-713. Non-heading prose under `## Findings` (such as
    `No new security finding.` in `plan-security-review-4.md` or
    `No new finding.` in `code-review-2.md`) must not synthesize findings on a
    clean positive review."""
    base_child = dict(
        phases=[],
        request_id="demo-empty-findings",
        input_sha=state.head(feature.root),
    )
    binding = dict(reviewed_tree="unknown", report_digest="d" * 64)

    for stage, report, prose, verdict in (
        (
            "plan-security-review",
            "plan-security-review-4.md",
            "No new security finding.",
            "security-approved",
        ),
        (
            "code-review",
            "code-review-2.md",
            "No new finding.",
            "ship",
        ),
        (
            "spec-review",
            "spec-review-2.md",
            "All checks passed with no remaining issues.",
            "approve",
        ),
    ):
        text = (
            "## Request check\nMeets the request: yes\nDefects: none\n\n"
            f"## Findings\n\n{prose}\n\n"
            f"## Verdict\n\n{verdict}\n"
        )
        entry = review_import.review_entry(
            feature, {**base_child, "stage": stage, "report": report}, binding, text
        )
        assert entry["findings"] == []
        assert entry["finding_records"] == []
        assert entry["verdict"] == verdict
        assert "critic_verdict" not in entry

    # Qualified-positive verdict without a `### <ID>` heading still records one blocking fallback.
    qualified = (
        "## Request check\nMeets the request: yes\nDefects: none\n\n"
        "## Findings\n\nTighten the error path before merge.\n\n"
        "## Verdict\n\nship with fixes\n"
    )
    qualified_entry = review_import.review_entry(
        feature,
        {**base_child, "stage": "code-review", "report": "code-review-3.md"},
        binding,
        qualified,
    )
    assert qualified_entry["findings"] == ["F1"]
    assert qualified_entry["verdict"] == "do not ship"
    assert (
        qualified_entry["finding_records"][0]["title"]
        == "Tighten the error path before merge."
    )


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
