"""A feature start keeps the saved request and the operator's terminals, and
refuses before any write.

It runs real git against a temporary repository with commits and a
default-branch pointer, because a fixture without commits cannot create a
branch.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from _lifecycle_double import (
    StartOrca,
    claim_lead,
    lead_session,
    own_feature,
    start_fixture,
)

from adlc import control, driver_state, lifecycle, orca_cli, startup, state


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


#: A blocker title that would run commands if any part of it reached a shell.
HOSTILE_TITLE = "$(touch pwned); `id` && rm -rf ~"


def _blocked_issue(fake: StartOrca) -> None:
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


def _driver_file(fake: StartOrca) -> Path:
    return fake.path / "docs/features/new-thing/.driver.json"


def test_startup_checks_the_materialized_runner_without_project_pyyaml(tmp_path: Path) -> None:
    """ADLC item 7: ph4 startup waited after successful external-runtime setup.

    Record: docs/features/adlc-agent-driven-setup/evidence.md, ph4 startup.
    The project used pytest and coverage without a PyYAML dependency.
    """
    assert not startup._environment_ready(tmp_path)
    launcher = tmp_path / ".adlc/local/bin/adlc"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)
    assert startup._environment_ready(tmp_path)
    launcher.write_text("#!/bin/sh\nexit 1\n")
    assert not startup._environment_ready(tmp_path)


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
        or not driver_state.DriverState.load(
            state_file, "new-thing", str(fake.path)
        ).start
    )

    reason = "LT-7 renames a field this feature does not read"
    code, text = start_fixture(fake, linear_issue="LT-9", despite_blockers=reason)
    assert code == 0
    saved = driver_state.DriverState.load(state_file, "new-thing", str(fake.path))
    assert saved.start["linear_issue"] == "LT-9"
    assert saved.start["despite_blockers"] == reason
    assert start_fixture(fake)[0] == 0
    assert start_fixture(fake, linear_issue="LT-9")[0] == 0


def test_a_start_keeps_a_shell_that_shows_the_operators_work(tmp_path: Path) -> None:
    """A start closes the shells that Orca opened with the worktree only when
    they show no one's work, so a shell the operator used stays open."""
    fake = StartOrca(tmp_path)
    fake.worktree_create("new-thing")
    fake.screens["term_first"] = ["operator ran a command", "operator %"]
    assert start_fixture(fake, title="New thing", description="Request.")[0] == 0
    assert "term_first" in fake.terminals
    assert "term_setup" not in fake.terminals


def test_conflicting_resume_keeps_saved_branch_and_initial_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 2: a new option cannot replace the saved feature identity."""
    fake = StartOrca(tmp_path)
    _git(fake.source, "checkout", "-q", "-b", "prod")
    _git(fake.source, "push", "-q", "origin", "prod")
    _git(fake.source, "checkout", "-q", "main")
    _git(fake.source, "commit", "-q", "--allow-empty", "-m", "main-ahead")
    _git(fake.source, "push", "-q", "origin", "main")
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
    request = driver_state.DriverState.load(_driver_file(fake), "new-thing", str(fake.path)).start
    terminal = next(reversed(fake.terminals))
    monkeypatch.setenv(orca_cli.TERMINAL_HANDLE, terminal)
    lead_session(monkeypatch)
    claim_lead(fake.path, "new-thing")
    record = state.load(fake.path, "new-thing")
    before = record.path.read_bytes(), _driver_file(fake).read_bytes(), _git(fake.path, "rev-parse", "HEAD")
    with pytest.raises(state.StateError):
        start_fixture(fake, base_branch="batch/webui-v2")
    assert (record.path.read_bytes(), _driver_file(fake).read_bytes(), _git(fake.path, "rev-parse", "HEAD")) == before
    assert start_fixture(fake, base_branch="origin/prod")[0] == 0
    saved = state.load(fake.path, "new-thing").state
    assert saved["base_branch"] == "prod"
    assert saved["base_commit"] == request["base_commit"]


def test_a_first_begin_needs_no_local_start_request(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep-list 2 (AD-738): Git ignores `.driver.json`. Without it, the first
    begin of a claimed feature uses the branch and commit of the record. A
    request that states another destination still opens nothing."""
    clone_repository(git_template, tmp_path)
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "start")
    lead_session(monkeypatch)
    own_feature(tmp_path, base_branch="main")
    driver = tmp_path / "docs/features/demo" / driver_state.STATE_FILE
    saved = json.loads(driver.read_text(encoding="utf-8"))
    begin = ["begin", "specification", "demo", "--tool", "claude-code", "--unlinked"]
    for key, other in (("base_branch", "release"), ("base_commit", "0" * 40)):
        start = {**saved["start"], key: other}
        driver.write_text(json.dumps({**saved, "start": start}), encoding="utf-8")
        assert control.main(begin, root=tmp_path) == 1
        assert lifecycle.open_run(state.load(tmp_path, "demo").state) is None
    driver.unlink()
    assert control.main(begin, root=tmp_path) == 0
    assert lifecycle.open_run(state.load(tmp_path, "demo").state)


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
        start_fixture(fake, title="New thing", description="Request.", build="codex")
    assert path.read_bytes() == before
    assert not _driver_file(fake).exists()
    assert not any(call[0] in ("worktree_create", "terminal_create") for call in fake.calls)
    path.write_text(yaml.safe_dump({"version": 1, "workflow": {"route": "direct", "stops": "no-stops"}}))
    assert start_fixture(fake, title="New thing", description="Request.", build="codex")[0] == 0
    saved = driver_state.DriverState.load(_driver_file(fake), "new-thing", str(fake.path))
    temporary = startup._feature_record(fake.path, "new-thing", saved.start).state
    assert temporary["workflow"] == {"route": "direct", "stops": "no-stops"}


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
    saved = driver_state.DriverState.load(
        _driver_file(fake), "new-thing", str(fake.path)
    )
    assert (saved.start["route"], saved.start["stops"]) == ("phased", "no-stops")
    temporary: dict[str, Any] = {}
    startup.apply_start_selection(temporary, saved.start)
    assert temporary["workflow"] == {"route": "phased", "stops": "no-stops"}
    temporary["workflow"]["route"] = "reviewed"
    startup.apply_start_selection(temporary, saved.start)
    assert temporary["workflow"] == {"route": "reviewed", "stops": "no-stops"}
    assert start_fixture(fake, route="direct", stops_entry="every-stop")[0] == 0
    resumed = driver_state.DriverState.load(
        _driver_file(fake), "new-thing", str(fake.path)
    )
    assert resumed.start == saved.start


@pytest.mark.parametrize("reviews", ["unknown-entry", "secured"])
def test_invalid_start_reviews_accept_no_request_and_start_no_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reviews: str
) -> None:
    """Keep-list 2: refuse invalid workflow before storing it, with a valid control."""
    fake = StartOrca(tmp_path)
    if reviews == "secured":
        start_fixture(fake, title="New thing", description="Request.")
        monkeypatch.setenv(orca_cli.TERMINAL_HANDLE, next(reversed(fake.terminals)))
        lead_session(monkeypatch)
        claim_lead(fake.path, "new-thing")
        record = state.load(fake.path, "new-thing")
        record.state["risk"] = "low"
        state.save(record)
        before = record.path.read_bytes(), _driver_file(fake).read_bytes()
        fake.calls.clear()
    with pytest.raises(state.StateError):
        start_fixture(fake, title="New thing", description="Request.", route=reviews)
    assert not any(
        call[0] in ("worktree_create", "terminal_create") for call in fake.calls
    )
    if reviews == "secured":
        assert (record.path.read_bytes(), _driver_file(fake).read_bytes()) == before
        record.state["risk"] = "high"
        state.save(record)
        assert start_fixture(fake, route="secured")[0] == 0
    else:
        assert not _driver_file(fake).exists()
        assert (
            start_fixture(
                fake, title="New thing", description="Request.", route="phased"
            )[0]
            == 0
        )
        assert (
            driver_state.DriverState.load(
                _driver_file(fake), "new-thing", str(fake.path)
            ).start["route"]
            == "phased"
        )
        assert any(call[0] == "terminal_create" for call in fake.calls)
