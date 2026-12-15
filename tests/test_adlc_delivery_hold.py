"""Delivery-hold tests protecting ADLC keep-list items 1, 4, and 7 (AD-643).

Prevents closed unattended features from bypassing external multi-machine
delivery slot holds, prevents secret-shaped reason text from being written,
and proves fail-closed behavior on malformed hold files.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from adlc import (
    affected,
    control,
    coordination,
    delivery_hold,
    heavy_run,
    install,
    lead,
    merge,
    orca_cli,
    state,
    stops,
    verify,
)
from adlc.state import StateError
from tests._coordination_double import FakeOrca
from tests._repo import write_fixture_test_map


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def _init_repo_with_worktree(tmp_path: Path, slug: str = "demo") -> tuple[Path, Path]:
    """Create a primary Git repository with an origin bare remote and a linked worktree."""
    primary = tmp_path / "primary"
    primary.mkdir(parents=True, exist_ok=True)
    _git(primary, "init", "-q", "-b", "main")
    _git(primary, "config", "user.name", "ADLC Test")
    _git(primary, "config", "user.email", "adlc@example.invalid")
    (primary / ".gitignore").write_text(".driver.json\n.driver.lock\n.lead.json\n", encoding="utf-8")
    (primary / "README.md").write_text("seed\n", encoding="utf-8")
    _git(primary, "add", ".gitignore", "README.md")
    _git(primary, "commit", "-q", "-m", "init")
    origin = tmp_path / "origin.git"
    _git(primary, "init", "-q", "--bare", str(origin))
    _git(primary, "remote", "add", "origin", str(origin))
    _git(primary, "push", "-q", "origin", "main")
    _git(primary, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

    worktree = tmp_path / slug
    _git(primary, "worktree", "add", "-q", "-b", slug, str(worktree), "origin/main")
    return primary, worktree


class _StartOrca(FakeOrca):
    """Minimal real-Git Orca double for `coordination.start_feature`."""

    def __init__(self, parent: Path, slug: str = "demo") -> None:
        super().__init__()
        self.slug = slug
        self.source = parent / "start-primary"
        self.path = parent / slug
        self.source.mkdir()
        _git(self.source, "init", "-q", "-b", "main")
        _git(self.source, "config", "user.name", "ADLC Test")
        _git(self.source, "config", "user.email", "adlc@example.invalid")
        _git(self.source, "commit", "-q", "--allow-empty", "-m", "start")
        origin = parent / "start-origin.git"
        _git(self.source, "init", "-q", "--bare", str(origin))
        _git(self.source, "remote", "add", "origin", str(origin))
        _git(self.source, "push", "-q", "origin", "main")
        _git(
            self.source,
            "symbolic-ref",
            "refs/remotes/origin/HEAD",
            "refs/remotes/origin/main",
        )
        self.created = False

    def worktree_list(self) -> tuple[orca_cli.ListedWorktree, ...]:
        self.calls.append(("worktree_list",))
        return (
            (orca_cli.ListedWorktree(str(self.path), self.slug, False),)
            if self.created
            else ()
        )

    def worktree_create(
        self, name: str, *, linear_issue: str = "", base_branch: str = ""
    ) -> orca_cli.Worktree:
        created = super().worktree_create(
            name, linear_issue=linear_issue, base_branch=base_branch
        )
        _git(
            self.source,
            "worktree",
            "add",
            "-q",
            "-b",
            name,
            str(self.path),
            base_branch or "origin/main",
        )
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
                self.terminals[handle] = replace(
                    terminal, worktree_path=str(self.path)
                )
        return orca_cli.Worktree(f"repo1::{self.path}", str(self.path))

    def terminal_create(
        self, text: str, title: str, *, worktree: str = "active"
    ) -> orca_cli.Terminal:
        terminal = super().terminal_create(text, title, worktree=worktree)
        terminal = replace(terminal, worktree_path=str(self.path))
        self.terminals[terminal.handle] = terminal
        return terminal


def test_delivery_hold_persists_across_worktrees_and_leaves_git_clean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep-list item 7 (AD-643): an external manager can attach and release a
    hold from the primary checkout, the linked feature worktree observes it
    immediately, repeated operations are idempotent, and Git stays clean."""
    primary, feature_wt = _init_repo_with_worktree(tmp_path)

    assert (
        control.main(
            ["delivery-hold", "demo", "--reason", "waiting for LT-1254 slot", "--json"],
            root=primary,
        )
        == 0
    )
    attached = json.loads(capsys.readouterr().out)
    assert attached["active"] is True
    assert attached["changed"] is True
    assert attached["reason"] == "waiting for LT-1254 slot"
    assert attached["since"]

    observed = delivery_hold.read(feature_wt, "demo")
    assert observed is not None
    assert observed["active"] is True
    assert observed["reason"] == "waiting for LT-1254 slot"
    assert observed["since"] == attached["since"]

    # Delivery holds stay in shared Git runtime storage outside tracked files.
    assert _git(primary, "status", "--porcelain") == ""
    assert _git(feature_wt, "status", "--porcelain") == ""

    # Repeating with the same reason is idempotent and retains `since`.
    assert (
        control.main(
            ["delivery-hold", "demo", "--reason", "waiting for LT-1254 slot", "--json"],
            root=feature_wt,
        )
        == 0
    )
    repeated = json.loads(capsys.readouterr().out)
    assert repeated["changed"] is False
    assert repeated["since"] == attached["since"]

    # Bare re-attach without a reason is idempotent and preserves existing reason and `since`.
    assert control.main(["delivery-hold", "demo", "--json"], root=primary) == 0
    bare = json.loads(capsys.readouterr().out)
    assert bare["changed"] is False
    assert bare["since"] == attached["since"]
    assert bare["reason"] == "waiting for LT-1254 slot"

    # Updating the reason preserves original `since`.
    assert (
        control.main(
            ["delivery-hold", "demo", "--reason", "waiting for slot 2", "--json"],
            root=primary,
        )
        == 0
    )
    updated = json.loads(capsys.readouterr().out)
    assert updated["changed"] is True
    assert updated["since"] == attached["since"]
    assert updated["reason"] == "waiting for slot 2"

    # Release clears the hold across worktrees and repeats idempotently.
    assert control.main(["delivery-hold", "demo", "--release", "--json"], root=primary) == 0
    released = json.loads(capsys.readouterr().out)
    assert released["active"] is False
    assert released["changed"] is True
    assert delivery_hold.read(feature_wt, "demo") is None

    assert (
        control.main(["delivery-hold", "demo", "--release", "--json"], root=feature_wt)
        == 0
    )
    released_again = json.loads(capsys.readouterr().out)
    assert released_again["active"] is False
    assert released_again["changed"] is False


def test_delivery_hold_refuses_secret_shaped_reason_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep-list item 4 with refusal proof: secret-shaped reason text is refused
    before writing any hold file, while clean reason text succeeds."""
    primary, _ = _init_repo_with_worktree(tmp_path)
    secret = "lin_api_" + "A" * 40

    assert (
        control.main(["delivery-hold", "demo", "--reason", secret], root=primary) == 1
    )
    capsys.readouterr()
    assert not delivery_hold.hold_path(primary, "demo").exists()

    # Control step: changing only the secret-shaped reason succeeds.
    assert (
        control.main(["delivery-hold", "demo", "--reason", "slot busy"], root=primary)
        == 0
    )
    capsys.readouterr()
    assert delivery_hold.read(primary, "demo") is not None


def test_delivery_hold_fails_closed_on_malformed_record_and_release_recovers(
    tmp_path: Path,
) -> None:
    """Keep-list item 7 (AD-643) with refusal proof: a corrupt hold file fails
    closed instead of reading as unheld, while `--release` clears it cleanly."""
    primary, feature_wt = _init_repo_with_worktree(tmp_path)
    path = delivery_hold.hold_path(primary, "demo")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not valid json", encoding="utf-8")

    with pytest.raises(StateError):
        delivery_hold.read(feature_wt, "demo")
    with pytest.raises(StateError):
        delivery_hold.acquire(primary, "demo", reason="retry")
    assert path.exists()

    # Control step: releasing removes the corrupt record and clean writes succeed.
    assert delivery_hold.release(primary, "demo") is True
    assert delivery_hold.read(feature_wt, "demo") is None
    record, changed = delivery_hold.acquire(primary, "demo", reason="slot 1")
    assert changed is True
    assert delivery_hold.read(feature_wt, "demo") == record


def test_orca_start_hold_delivery_persists_survives_resume_and_refuses_orphan_reason(
    tmp_path: Path,
) -> None:
    """Keep-list item 7 (AD-643) with refusal proof: `--hold-delivery-reason`
    without `--hold-delivery` or secret-shaped reason writes no hold, whereas
    `--hold-delivery` persists across worktrees and survives resume without it."""
    fake = _StartOrca(tmp_path, slug="demo")

    def run_start(**kwargs: Any) -> tuple[int, str]:
        out = io.StringIO()
        code = coordination.start_feature(
            fake.source,
            "demo",
            orca=fake,
            execution_mode="coordinator",
            build="codex",
            out=out,
            sleep=lambda _: None,
            environment_ready=lambda _: True,
            **kwargs,
        )
        return code, out.getvalue()

    with pytest.raises(StateError):
        run_start(
            title="Demo",
            description="Request.",
            hold_delivery=False,
            hold_delivery_reason="waiting for LT-1254",
        )
    assert delivery_hold.read(fake.source, "demo") is None

    with pytest.raises(StateError):
        run_start(
            title="Demo",
            description="Request.",
            hold_delivery=True,
            hold_delivery_reason="lin_api_" + "B" * 40,
        )
    assert delivery_hold.read(fake.source, "demo") is None

    # Control step: valid `--hold-delivery` creates worktree and persists hold.
    code, _ = run_start(
        title="Demo",
        description="Request.",
        hold_delivery=True,
        hold_delivery_reason="waiting for LT-1254",
    )
    assert code == 0
    initial = delivery_hold.read(fake.path, "demo")
    assert initial is not None
    assert initial["reason"] == "waiting for LT-1254"

    # Resuming after terminal loss without `--hold-delivery` preserves the active hold.
    for handle in list(fake.terminals):
        fake.terminal_close(handle)
    code_resume, _ = run_start()
    assert code_resume == 0
    after_resume = delivery_hold.read(fake.path, "demo")
    assert after_resume == initial


def _empty_suites() -> dict[str, dict[str, Any]]:
    return {
        name: {
            "mode": "bounded",
            "new": {},
            "retained": {},
            "pending": 0,
            "total": 0,
            "deferred": False,
        }
        for name in ("adlc", "unit", "integration")
    }


def _setup_closed_feature(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    slug: str = "demo",
    stops_entry: str = "no-stops",
    unattended_merge: bool = True,
    lead_mode: bool = True,
) -> tuple[Path, Path]:
    """Create a real bare origin, primary checkout, and linked worktree holding a closed feature."""
    primary, feature_wt = _init_repo_with_worktree(tmp_path, slug=slug)
    write_fixture_test_map(
        primary,
        config_overrides={"workflow": {"unattended_merge": unattended_merge}},
    )
    cfg_path = primary / ".adlc/config.yml"
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    cfg.pop("checks", None)
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    _git(primary, "add", ".adlc")
    _git(primary, "commit", "-q", "-m", "configure adlc")
    _git(primary, "push", "-q", "origin", "main")
    _git(feature_wt, "reset", "--hard", "origin/main")
    base_sha = _git(feature_wt, "rev-parse", "HEAD")

    (feature_wt / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(feature_wt, "add", "app.py")
    _git(feature_wt, "commit", "-q", "-m", "implement feature")
    code_sha = _git(feature_wt, "rev-parse", "HEAD")
    code_tree = affected.tree_hash(feature_wt, slug)

    ws = state.create(feature_wt, slug, "2026-12-15T10:00:00Z")
    ws.state.update(
        branch=slug,
        title="Demo feature",
        risk="low",
        stage="close",
        status="closed",
        complexity="standard",
        base_commit=base_sha,
        base_branch="main",
        workflow={"route": "direct", "stops": stops_entry},
        history=[
            {
                "seq": 1,
                "stage": "specification",
                "tool": "antigravity",
                "model": "gemini-4-neon",
                "provider": "google",
                "effort": "high",
                "started": "2026-12-15T10:00:00Z",
                "finished": "2026-12-15T10:05:00Z",
                "verdict": "complete",
                "notes": "spec",
            },
            {
                "seq": 2,
                "stage": "implement",
                "tool": "antigravity",
                "model": "gemini-4-neon",
                "provider": "google",
                "effort": "high",
                "started": "2026-12-15T10:05:00Z",
                "finished": "2026-12-15T10:10:00Z",
                "verdict": "done",
                "notes": "impl",
            },
            {
                "seq": 3,
                "stage": "code-review",
                "tool": "codex",
                "model": "gpt-6.3-astra",
                "provider": "openai",
                "effort": "high",
                "started": "2026-12-15T10:10:00Z",
                "finished": "2026-12-15T10:12:00Z",
                "verdict": "ship",
                "notes": "ok",
                "reviewed_sha": code_sha,
                "reviewed_tree": code_tree,
                "review": f"docs/features/{slug}/code-review.md",
                "findings": [],
            },
            {
                "seq": 4,
                "stage": "close",
                "tool": "antigravity",
                "model": "gemini-4-neon",
                "provider": "google",
                "effort": "high",
                "started": "2026-12-15T10:12:00Z",
                "finished": "2026-12-15T10:15:00Z",
                "verdict": "closed",
                "notes": "closed",
                "base_commit": code_sha,
            },
        ],
    )
    ws.directory.mkdir(parents=True, exist_ok=True)
    retro = ws.directory / "retrospective.md"
    retro.write_text("# Retrospective\n\n## Summary\n\nDone.\n", encoding="utf-8")
    (ws.directory / "code-review.md").write_text(
        "# Code review\n\n## Findings\n\nNone.\n\n## Verdict\n\nship\n",
        encoding="utf-8",
    )
    ws.state["documents"]["retrospective"] = f"docs/features/{slug}/retrospective.md"
    if lead_mode:
        owner = {
            "id": "owner-1",
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "xhigh",
            "session_digest": "0123456789abcdef",
        }
        ws.state["execution_mode"] = "lead"
        ws.state["lead"] = {
            "selection": {
                "tool": "antigravity",
                "model": "gemini-4-neon",
                "effort": "xhigh",
            },
            "owner": owner,
            "sessions": [{**owner, "run_seqs": [1, 2, 4], "phase_ids": []}],
            "children": [],
            "checkpoint": {
                "head": code_sha,
                "input_fingerprint": "0" * 64,
                "pending_action": "complete the existing delivery procedure",
                "next_command": f"./adlc merge {slug}",
                "run_seq": None,
                "question_ids": [],
                "wait_seqs": [],
                "child_requests": [],
            },
        }
    ws.path.write_text(yaml.safe_dump(ws.state, sort_keys=False), encoding="utf-8")
    _git(feature_wt, "add", f"docs/features/{slug}")
    _git(feature_wt, "commit", "-q", "-m", "close feature")

    monkeypatch.setattr(
        merge,
        "_merge_run",
        lambda checkout, s, target: verify.Report(
            [],
            _git(checkout, "rev-parse", "HEAD"),
            "2026-12-15T10:20:00Z",
            [],
            tree_before=affected.tree_hash(checkout, s),
            tree_after=affected.tree_hash(checkout, s),
            test_group="adlc",
            selection_mode="reach",
            reused_from=7,
            scope="final",
            final_result="passed",
            suites=_empty_suites(),
        ),
    )
    monkeypatch.setattr(merge, "_candidate_record_problems", lambda checkout, s: [])
    monkeypatch.setattr(verify, "has_delivery_policy", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        merge,
        "_prepare_in_candidate",
        lambda checkout, s, before, continuation="": merge.prepare(
            state.load(checkout, s),
            continuation=continuation,
            operation=merge._read_record(state.load(checkout, s))[1]["invocation"][
                "operation"
            ],
        ),
    )
    monkeypatch.setattr(
        merge,
        "_execute_in_candidate",
        lambda w, prepared, invocation, summary, failure, *, stop_after_push=False: merge.execute(
            w,
            source=prepared.source,
            target=prepared.target,
            open_failure=failure,
            summary=summary,
            continuation=invocation,
            candidate=True,
            stop_after_push=stop_after_push,
        ),
    )
    return primary, feature_wt


def test_closed_unattended_lead_pauses_before_merge_without_operator_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list items 1 and 7 (AD-643, comment e4f7f034) with control step:
    a closed unattended Lead pauses before `./adlc merge` while delivery is
    held, opens no operator wait, keeps the 8-key checkpoint schema valid,
    still derives owed post-close reviews, and resumes merge on release."""
    primary, feature_wt = _setup_closed_feature(
        tmp_path, monkeypatch, stops_entry="no-stops", unattended_merge=True, lead_mode=True
    )
    delivery_hold.acquire(primary, "demo", reason="waiting for LT-1254 slot")

    ws = state.load(feature_wt, "demo")
    snap = lead.pending(ws)
    assert snap["next_command"] == ""
    assert snap["pending_action"]

    # Saved checkpoint keeps the exact 8-key schema validated by `lead.record_problems`.
    ws.state["lead"]["checkpoint"] = snap
    assert lead.record_problems(ws.state) == []

    # Lead status exposes `delivery_hold` cleanly without opening any operator wait.
    lead_info = lead.status(feature_wt, "demo")
    assert lead_info["delivery_hold"] is not None
    assert lead_info["delivery_hold"]["reason"] == "waiting for LT-1254 slot"
    assert lead_info["next"]["next_command"] == ""
    assert not any(
        row.get("kind") == "human-wait" for row in ws.state.get("execution") or []
    )
    assert not (ws.directory / ".operator-question.json").exists()
    assert stops.MERGE not in stops.effective(ws.state, root=feature_wt).approvals

    # Worktree card updates on hold and release through `update_card` without an operator wait.
    card_calls: list[tuple[str, str]] = []

    class _CardOrca:
        def worktree_set(
            self,
            *,
            worktree: str,
            comment: str = "",
            workspace_status: str = "",
        ) -> None:
            card_calls.append((comment, workspace_status))

    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term-lead")
    lead.update_card(ws, orca=_CardOrca())

    # Control step: releasing the hold restores `./adlc merge demo` immediately.
    assert delivery_hold.release(primary, "demo") is True
    lead.update_card(state.load(feature_wt, "demo"), previous=ws.state, orca=_CardOrca())
    assert len(card_calls) == 2
    assert card_calls[0][0] != card_calls[1][0]
    assert card_calls[0][1] == "in-progress"
    released_info = lead.status(feature_wt, "demo")
    assert released_info["delivery_hold"] is None
    assert released_info["next"]["next_command"] == "./adlc merge demo"

    # Re-holding while a post-close code commit owes review still derives the review first.
    delivery_hold.acquire(primary, "demo", reason="slot busy")
    (feature_wt / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    _git(feature_wt, "add", "app.py")
    _git(feature_wt, "commit", "-q", "-m", "post-close repair")
    ws_repair = state.load(feature_wt, "demo")
    repair_snap = lead.pending(ws_repair)
    assert repair_snap["next_command"] == "./adlc critic launch demo"


def test_merge_refuses_while_delivery_held_without_heavy_run_or_losing_saved_go(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Keep-list items 1 and 7 (AD-643) with refusal proof: `./adlc merge`
    (unattended, attended with saved `go`, and standalone `--execute`) refuses
    before acquiring `heavy_run`, building a candidate, or pushing, preserves
    saved `go`, and succeeds once the hold is released."""
    # Part 1: unattended no-stops delivery held then released.
    primary, feature_wt = _setup_closed_feature(
        tmp_path / "unattended",
        monkeypatch,
        stops_entry="no-stops",
        unattended_merge=True,
        lead_mode=False,
    )
    delivery_hold.acquire(primary, "demo", reason="waiting for LT-1254 slot")
    before_head = _git(feature_wt, "rev-parse", "HEAD")
    before_origin = _git(primary, "rev-parse", "origin/main")

    lock_entered = False
    merge_runs = 0
    real_held = heavy_run.held
    real_merge_run = merge._merge_run

    @contextlib.contextmanager
    def spy_held(*args: Any, **kwargs: Any) -> Iterator[Any]:
        nonlocal lock_entered
        lock_entered = True
        with real_held(*args, **kwargs) as waited:
            yield waited

    def spy_merge_run(*args: Any, **kwargs: Any) -> verify.Report:
        nonlocal merge_runs
        merge_runs += 1
        return real_merge_run(*args, **kwargs)

    monkeypatch.setattr(heavy_run, "held", spy_held)
    monkeypatch.setattr(merge, "_merge_run", spy_merge_run)

    # CLI returns non-zero with requirement `delivery-authorized` (even if reason
    # mentions "review"), zero lock acquisition, zero candidate commits, zero pushes.
    delivery_hold.acquire(primary, "demo", reason="waiting for review slot on host B")
    assert control.main(["merge", "demo", "--json"], root=feature_wt) == 1
    refusal_payload = json.loads(capsys.readouterr().out)
    assert refusal_payload["requirement"] == "delivery-authorized"
    assert lock_entered is False
    assert merge_runs == 0
    assert _git(feature_wt, "rev-parse", "HEAD") == before_head
    assert _git(primary, "rev-parse", "origin/main") == before_origin
    assert _git(feature_wt, "status", "--porcelain") == ""

    # Standalone `--execute` also refuses before acquiring `heavy_run` or pushing.
    with pytest.raises(StateError):
        merge.execute(
            state.load(feature_wt, "demo"),
            source=before_head,
            target=before_origin,
            open_failure="none",
            summary="Done.",
        )
    assert lock_entered is False
    assert _git(primary, "rev-parse", "origin/main") == before_origin

    # Control step for standalone `merge.execute`: releasing the hold lets the
    # exact same call enter `heavy_run` and push `origin/main`.
    assert delivery_hold.release(primary, "demo") is True
    delivered = merge.execute(
        state.load(feature_wt, "demo"),
        source=before_head,
        target=before_origin,
        open_failure="none",
        summary="Done.",
    )
    assert isinstance(delivered, merge.Executed)
    assert lock_entered is True
    assert delivered.merge_commit == _git(primary, "rev-parse", "origin/main")

    # Part 2: attended delivery with saved `go` preserves the approval while held.
    primary2, feature_wt2 = _setup_closed_feature(
        tmp_path / "attended",
        monkeypatch,
        stops_entry="end-only",
        unattended_merge=False,
        lead_mode=False,
    )
    ws2 = state.load(feature_wt2, "demo")
    proposed = merge.deliver(ws2)
    assert isinstance(proposed, merge.Prepared)
    assert proposed.eligible
    merge.answer(
        ws2,
        prepared=proposed.proposal,
        answer="go",
        summary="Ship demo.",
        reason="",
    )
    delivery_hold.acquire(primary2, "demo", reason="wave slot")
    lock_entered = False
    monkeypatch.setattr(heavy_run, "held", spy_held)

    blocked = merge.deliver(state.load(feature_wt2, "demo"))
    assert isinstance(blocked, merge.Prepared)
    assert not blocked.eligible
    assert lock_entered is False
    assert merge._read_record(state.load(feature_wt2, "demo"))[1]["answer"] == "go"

    # Releasing delivers using the preserved `go` grant with no second proposal.
    assert delivery_hold.release(primary2, "demo") is True
    delivered2 = merge.deliver(state.load(feature_wt2, "demo"))
    assert isinstance(delivered2, merge.Executed)
    assert delivered2.merge_commit == _git(primary2, "rev-parse", "origin/main")


def test_already_merged_feature_completes_even_with_active_delivery_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list item 7 (AD-643): an active delivery hold blocks target-pushing
    delivery only; a feature already on `origin/main` still finishes without
    acquiring `heavy_run`."""
    primary, feature_wt = _setup_closed_feature(
        tmp_path,
        monkeypatch,
        stops_entry="no-stops",
        unattended_merge=True,
        lead_mode=False,
    )
    # Deliver once to put the feature commit onto origin/main, then attach hold.
    first = merge.deliver(state.load(feature_wt, "demo"))
    assert isinstance(first, merge.Executed)
    delivery_hold.acquire(primary, "demo", reason="another feature holds slot")

    lock_entered = False

    @contextlib.contextmanager
    def forbid_held(*args: Any, **kwargs: Any) -> Iterator[Any]:
        nonlocal lock_entered
        lock_entered = True
        yield heavy_run.Waited(0, "")

    monkeypatch.setattr(heavy_run, "held", forbid_held)
    second = merge.deliver(state.load(feature_wt, "demo"))
    assert isinstance(second, merge.Prepared)
    assert second.already_merged is True
    assert second.delivered is True
    assert second.problems == ()
    assert lock_entered is False


def test_delivery_hold_attached_during_heavy_run_wait_releases_lock_without_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list items 1 and 7 (AD-643): attaching a delivery hold while a merge
    waits on local `heavy_run` is detected on post-wait re-validation, releases
    `heavy_run` immediately, builds zero candidate commits, and runs zero tests."""
    primary, feature_wt = _setup_closed_feature(
        tmp_path,
        monkeypatch,
        stops_entry="no-stops",
        unattended_merge=True,
        lead_mode=False,
    )
    before_head = _git(feature_wt, "rev-parse", "HEAD")
    before_origin = _git(primary, "rev-parse", "origin/main")
    lock_events: list[str] = []
    merge_runs = 0
    real_merge_run = merge._merge_run

    @contextlib.contextmanager
    def attach_hold_on_acquire(*args: Any, **kwargs: Any) -> Iterator[Any]:
        lock_events.append("entered")
        delivery_hold.acquire(primary, "demo", reason="attached during queue wait")
        try:
            yield heavy_run.Waited(1, "other-holder")
        finally:
            lock_events.append("exited")

    def spy_merge_run(*args: Any, **kwargs: Any) -> verify.Report:
        nonlocal merge_runs
        merge_runs += 1
        return real_merge_run(*args, **kwargs)

    monkeypatch.setattr(heavy_run, "held", attach_hold_on_acquire)
    monkeypatch.setattr(merge, "_merge_run", spy_merge_run)

    result = merge.deliver(state.load(feature_wt, "demo"))
    assert isinstance(result, merge.Prepared)
    assert not result.eligible
    assert lock_events == ["entered", "exited"]
    assert merge_runs == 0
    assert _git(feature_wt, "rev-parse", "HEAD") == before_head
    assert _git(primary, "rev-parse", "origin/main") == before_origin
    assert _git(feature_wt, "status", "--porcelain") == ""


def test_coordinator_deliver_launch_refuses_while_delivery_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list items 1 and 7 (AD-643) with refusal proof: coordinator
    `_save_delivery` (`./adlc orca launch --deliver`) refuses with no operator
    wait while held and saves no assignment; releasing lets it succeed."""
    primary, feature_wt = _setup_closed_feature(
        tmp_path,
        monkeypatch,
        stops_entry="no-stops",
        unattended_merge=True,
        lead_mode=False,
    )
    fake = FakeOrca()
    ctx = coordination.WorkerCoordinator(
        root=feature_wt,
        slug="demo",
        orca=fake,
    )
    delivery_hold.acquire(primary, "demo", reason="waiting for slot")

    with pytest.raises(coordination.Stop) as refused:
        coordination._save_delivery(ctx)
    assert refused.value.operator_item == ""
    assert "--release" not in refused.value.next_action
    assert ctx.driver.assignment is None
    assert fake.calls == []

    # Coordinator close acceptance and `orca plan` keep close accepted and held
    # without sending the worker or coordinator back to `./adlc merge` or `--deliver`.
    close_assignment = coordination.Assignment(
        stage="close",
        step="dispatched",
        terminal="term-close",
        dispatch_id="disp-1",
        report={"outcome": "succeeded"},
    )
    ws = state.load(feature_wt, "demo")
    delivery_status = ctx._require_delivery(ws, close_assignment, settled=False)
    assert delivery_status["status"] == "unfinished"
    planned = coordination.plan(feature_wt, "demo", delivery=merge.observe)
    assert planned["action"] == "held"
    assert not planned.get("operator_item")
    assert "./adlc merge" not in str(planned.get("next") or "")
    assert "--deliver" not in str(planned.get("next") or "")
    assert "--release" not in str(planned.get("next") or "")

    # Control step: releasing the hold lets `_save_delivery` save the assignment.
    assert delivery_hold.release(primary, "demo") is True
    monkeypatch.setattr(coordination, "_refuse_a_foreign_caller", lambda _: None)
    coordination._save_delivery(ctx)
    assert ctx.driver.assignment is not None
    assert ctx.driver.assignment.phases == [coordination.DELIVERY]


def test_close_finish_reports_active_delivery_hold_in_terminal_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list item 7 (AD-643): finishing `close` while a delivery hold is
    active reports the hold immediately in the terminal finish output and omits
    it once released."""
    primary, feature_wt = _setup_closed_feature(
        tmp_path,
        monkeypatch,
        stops_entry="no-stops",
        unattended_merge=True,
        lead_mode=False,
    )
    ws = state.load(feature_wt, "demo")
    ws.state["status"] = "active"
    ws.state["stage"] = "close"
    ws.state["history"] = [e for e in ws.state["history"] if e["stage"] != "close"]
    ws.state["execution"] = [
        {
            "seq": 5,
            "kind": "run",
            "started": "2026-12-15T10:12:00Z",
            "ended": None,
            "stage": "close",
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "high",
        }
    ]
    ws.path.write_text(yaml.safe_dump(ws.state, sort_keys=False), encoding="utf-8")

    delivery_hold.acquire(primary, "demo", reason="waiting for slot")
    ws_held = state.load(feature_wt, "demo")
    applied_held = control.finish(
        ws_held,
        "2026-12-15T10:15:00Z",
        tool="antigravity",
        model="gemini-4-neon",
        provider="google",
        effort="high",
        verdict="closed",
        notes="Closed demo.",
    )
    assert any(line.startswith("delivery hold:") for line in applied_held)
    assert not any("--release" in line for line in applied_held)

    # Control step: without a hold, no delivery-hold line is emitted at close finish.
    assert delivery_hold.release(primary, "demo") is True
    ws_unheld = state.load(feature_wt, "demo")
    applied_unheld = control.finish(
        ws_unheld,
        "2026-12-15T10:15:00Z",
        tool="antigravity",
        model="gemini-4-neon",
        provider="google",
        effort="high",
        verdict="closed",
        notes="Closed demo.",
    )
    assert not any(line.startswith("delivery hold:") for line in applied_unheld)
