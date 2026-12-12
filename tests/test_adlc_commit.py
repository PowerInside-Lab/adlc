"""`./adlc commit` commits the completed stage's work, and nothing else.

`.agents/skills/adlc/scripts/adlc/commit.py` is path-limited: it commits the
working-tree content of the feature workspace and the named paths, and leaves
every other index entry and working-tree byte as it found them. These tests
drive real git in a throwaway repository, because the property under test is
what git does with an index somebody else already staged.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from adlc import control, coordination, orca_cli, state, workflow_rules, workspace

SLUG = "demo"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def _write(root: Path, path: str, text: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(
    tmp_path: Path,
    prepared_repo: Path,
    clone_repository: Callable[[Path, Path], None],
) -> Path:
    """A copy of `prepared_repo` under the test's own `tmp_path`."""
    clone_repository(prepared_repo, tmp_path)
    return tmp_path


@pytest.fixture(scope="module")
def prepared_repo(
    tmp_path_factory: pytest.TempPathFactory,
    repo_root: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    isolated_build: Callable[[], contextlib.AbstractContextManager[None]],
) -> Path:
    """A repository with one commit, the skill references, and a scoped,
    finished feature whose run is closed, built once per module."""
    built = tmp_path_factory.mktemp("prepared-repo")
    with isolated_build():
        _build_repo(built, repo_root, git_template, clone_repository)
    return built


def _build_repo(
    root: Path,
    repo_root: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    clone_repository(git_template, root)
    _write(root, "src/app.py", "print('one')\n")
    _write(root, "src/other.py", "x = 1\n")
    _write(root, "README.md", "readme\n")
    _write(root, ".gitignore", ".driver.json\n.driver.lock\n.adlc.lock\n.adlc-locks/\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "fixture")
    branch = _git(root, "symbolic-ref", "--short", "HEAD")
    _git(root, "update-ref", f"refs/remotes/origin/{branch}", f"refs/heads/{branch}")
    _git(
        root,
        "symbolic-ref",
        "refs/remotes/origin/HEAD",
        f"refs/remotes/origin/{branch}",
    )
    assert (
        control.main(
            [
                "begin",
                "specification",
                SLUG,
                "--tool",
                "claude-code",
                "--unlinked",
                "--title",
                "Demo feature",
            ],
            root=root,
        )
        == 0
    )
    _write(
        root,
        f"docs/features/{SLUG}/spec.md",
        "# spec\n\n### Route answers\n\n**Changes a rule of the product: yes — a rule.**\n**Contains a design decision: yes — a design.**\n\n## Done when\n\n- It works.\n",
    )
    assert (
        control.main(
            [
                "finish",
                SLUG,
                "--verdict",
                "specified",
                "--notes",
                "n",
                "--risk",
                "low",
                "--tool",
                "claude-code",
                "--document",
                f"feature_spec=docs/features/{SLUG}/spec.md",
            ],
            root=root,
        )
        == 0
    )


def _commit(root: Path, *extra: str, message: str = "scope(demo): done") -> int:
    return control.main(["commit", SLUG, "--message", message, *extra], root=root)


def _status(root: Path) -> dict[str, str]:
    output = subprocess.run(
        ["git", "status", "--porcelain", "-z", "-uall"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {item[3:]: item[:2] for item in output.split("\0") if len(item) > 3}


def test_the_commit_takes_the_workspace_and_named_paths_and_nothing_else(
    repo: Path,
) -> None:
    """A pre-staged unrelated file, an unrelated file with both staged and
    unstaged edits, and an untracked unrelated file all survive untouched."""
    _write(repo, "src/other.py", "x = 2\n")
    _git(repo, "add", "src/other.py")
    _write(repo, "src/other.py", "x = 3\n")
    _write(repo, "README.md", "staged only\n")
    _git(repo, "add", "README.md")
    _write(repo, "notes.txt", "untracked\n")
    private = f"docs/features/{SLUG}/child-local.json"
    _write(repo, private, "{}\n")
    _git(repo, "add", "-f", private)
    _write(repo, f"docs/features/{SLUG}/.lead.json.tmp", "{}\n")
    _write(repo, "src/app.py", "print('two')\n")
    _write(repo, "src/new.py", "new = True\n")
    before = _git(repo, "rev-parse", "HEAD")

    assert _commit(repo, "--paths", "src/app.py", "src/new.py") == 0
    head = _git(repo, "rev-parse", "HEAD")
    assert _git(repo, "rev-parse", "HEAD~1") == before
    committed = set(_git(repo, "diff", "--name-only", f"{before}..{head}").splitlines())
    assert committed == {
        f"docs/features/{SLUG}/adlc.yml",
        f"docs/features/{SLUG}/request.md",
        f"docs/features/{SLUG}/spec.md",
        f"docs/features/{SLUG}/timeline.md",
        "src/app.py",
        "src/new.py",
    }
    assert _git(repo, "log", "-1", "--format=%s") == "scope(demo): done"
    # The trailers name the feature, its stage, and the selection, so the
    # driver's completion check accounts for the commit's paths (LT-159).
    assert _git(repo, "log", "-1", "--format=%(trailers:only,unfold)").splitlines() == [
        f"ADLC-Feature: {SLUG}",
        "ADLC-Stage: specification",
        "ADLC-Paths: "
        + json.dumps([f"docs/features/{SLUG}", "src/app.py", "src/new.py"]),
    ]
    assert _git(repo, "diff", "--cached", "--name-only", "--", private) == private
    _git(repo, "restore", "--staged", private)
    (repo / private).unlink()
    (repo / f"docs/features/{SLUG}/.lead.json.tmp").unlink()
    status = _status(repo)
    assert status["src/other.py"] == "MM"
    assert status["README.md"] == "M "
    assert status["notes.txt"] == "??"
    assert _git(repo, "show", ":src/other.py") == "x = 2"
    assert (repo / "src/other.py").read_text() == "x = 3\n"
    assert (repo / "README.md").read_text() == "staged only\n"


def test_a_paths_value_naming_no_path_and_no_change_is_refused_before_a_commit(
    repo: Path,
) -> None:
    """LT-150: workers passed every path as one shell word: the value named one
    path with spaces, and the commit took only the workspace and left the
    stage's code uncommitted. A deleted file still names a change."""
    _write(repo, "src/app.py", "print('two')\n")
    _write(repo, "src/new.py", "new = True\n")
    (repo / "src/other.py").unlink()
    before = _git(repo, "rev-parse", "HEAD")
    uncommitted = _status(repo)

    assert _commit(repo, "--paths", "src/app.py src/new.py", "src/other.py") == 1
    assert _git(repo, "rev-parse", "HEAD") == before
    assert _status(repo) == uncommitted

    assert _commit(repo, "--paths", "src/app.py", "src/gone.py") == 1
    assert _git(repo, "rev-parse", "HEAD") == before
    assert _status(repo) == uncommitted

    assert _commit(repo, "--paths", "src/app.py", "src/new.py", "src/other.py") == 0
    committed = _git(repo, "diff", "--name-only", f"{before}..HEAD").splitlines()
    assert {"src/app.py", "src/new.py", "src/other.py"} <= set(committed)
    assert _status(repo) == {}


def test_a_selected_file_with_staged_content_the_tree_dropped_is_refused(
    repo: Path,
) -> None:
    _write(repo, "src/app.py", "print('staged')\n")
    _git(repo, "add", "src/app.py")
    _write(repo, "src/app.py", "print('tree')\n")
    before = _git(repo, "rev-parse", "HEAD")
    assert _commit(repo, "--paths", "src/app.py") == 1
    assert _git(repo, "rev-parse", "HEAD") == before
    assert _git(repo, "show", ":src/app.py") == "print('staged')"
    assert (repo / "src/app.py").read_text() == "print('tree')\n"


def test_a_process_note_reaches_the_committed_record(repo: Path) -> None:
    """A note is durable only once committed: the worktree that holds the
    uncommitted record can be removed before close reads it."""
    note = "the brief named a template that does not exist"
    assert (
        control.main(["observe", SLUG, "--kind", "blocked", "--note", note], root=repo)
        == 0
    )
    assert _commit(repo) == 0
    state_path = workspace.state_path(repo, SLUG).relative_to(repo).as_posix()
    parsed: dict[str, Any] = yaml.safe_load(_git(repo, "show", f"HEAD:{state_path}"))
    assert parsed["observations"][-1]["note"] == note
    assert parsed["observations"][-1]["stage"] == "specification"


# --- the copy of the coordinator's pending observations ---------------------------


def _pending(root: Path, *entries: dict[str, Any]) -> Path:
    """A coordinator state with `entries` waiting for the copy."""
    _write(root, ".gitignore", ".adlc.lock\n.adlc-locks/\n.driver.json\n.driver.lock\n")
    _git(root, "add", ".gitignore")
    _git(root, "commit", "-qm", "ignore the coordinator state")
    path = root / "docs" / "features" / SLUG / ".driver.json"
    body = {
        "slug": SLUG,
        "worktree": str(root),
        "observations": [{**entry, "copied": False} for entry in entries],
    }
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def _entry(kind: str = "held", **extra: Any) -> dict[str, Any]:
    return {
        "at": "2026-10-05T12:00:00Z",
        "stage": "specification",
        "source": "command",
        "tool": "claude-code",
        "kind": kind,
        "count": 1,
        **extra,
    }


NOTE = _entry("blocked", source="coordinator", note="the worker report named no commit")


def _committed(root: Path) -> dict[str, Any]:
    state_path = workspace.state_path(root, SLUG).relative_to(root).as_posix()
    return yaml.safe_load(_git(root, "show", f"HEAD:{state_path}"))


def test_the_commit_copies_the_pending_observations_once(repo: Path) -> None:
    path = _pending(repo, _entry(), NOTE)
    assert _commit(repo) == 0
    committed = _committed(repo)["observations"]
    assert [e["kind"] for e in committed] == ["held", "blocked"]
    assert committed[1]["note"] == NOTE["note"]
    saved = json.loads(path.read_text(encoding="utf-8"))["observations"]
    assert [e["copied"] for e in saved] == [True, True]
    head = _git(repo, "rev-parse", "HEAD")
    assert _commit(repo, message="scope(demo): again") == 0
    assert _git(repo, "rev-parse", "HEAD") == head, "nothing new to copy"
    path.unlink()
    record = yaml.safe_load(workspace.state_path(repo, SLUG).read_text())
    assert [e["kind"] for e in record["observations"]] == ["held", "blocked"]


def test_a_pending_entry_the_record_refuses_stops_the_commit(repo: Path) -> None:
    """A pending note that holds a Linear key never reaches the committed record."""
    path = _pending(repo, {**NOTE, "note": "token lin_api_" + "a" * 24})
    record_path = workspace.state_path(repo, SLUG)
    before = (record_path.read_bytes(), path.read_bytes())
    head = _git(repo, "rev-parse", "HEAD")
    assert _commit(repo) == 1
    assert (record_path.read_bytes(), path.read_bytes()) == before
    assert _git(repo, "rev-parse", "HEAD") == head


def _trailers_map(root: Path, ref: str = "HEAD") -> dict[str, str]:
    lines = _git(root, "log", "-1", "--format=%(trailers:only,unfold)", ref).splitlines()
    found: dict[str, str] = {}
    for line in lines:
        if ": " in line:
            key, value = line.split(": ", 1)
            found[key] = value
    return found


def _patch_worker_orca(
    monkeypatch: pytest.MonkeyPatch,
    dispatch_id: str,
    task_id: str,
    terminal: str,
) -> Any:
    cards: list[tuple[str, str]] = []

    class _FakeOrca:
        def __init__(self) -> None:
            self.cards = cards

        def worker_show(self, dispatch: str) -> orca_cli.Dispatch:
            assert dispatch == dispatch_id
            return orca_cli.Dispatch(
                dispatch_id,
                task_id=task_id,
                terminal=terminal,
                state="running",
            )

        def terminal_info(self, handle: str) -> dict[str, Any]:
            return {"handle": handle}

        def worktree_set(self, *args: Any, **kwargs: Any) -> None:
            cards.append((args, kwargs))

        def worker_release(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"ok": True}

    fake = _FakeOrca()
    monkeypatch.setattr(orca_cli, "Orca", lambda: fake)
    return fake


def _clear_confirmation(repo: Path, reviews: str) -> None:
    ws = state.load(repo, SLUG)
    ws.state["workflow"] = {"reviews": reviews, "stops": "no-stops"}
    ws.state["runners"] = {"build": "claude-code"}
    ws.state["history"][0].pop("confirmation", None)
    state.save(ws)


def test_failed_multi_phase_implement_commits_evidence_and_keeps_phase_pending(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 2, 5, and 7 (AD-405): a failed phase in a
    multi-phase assignment commits selected evidence with completion trailers,
    leaves unrelated edits intact, opens no stop-or-resume hold, and lets a
    subsequent implement run complete the pending phase."""
    assert _commit(repo) == 0
    _clear_confirmation(repo, "planned")
    assert control.main(["begin", "plan", SLUG, "--tool", "claude-code"], root=repo) == 0
    _write(
        repo,
        f"docs/features/{SLUG}/plan.md",
        "# Plan\n\n## ph1-a — First\n\nEstimate: 5 min\n\n### Scope\n\n- Edit `src/app.py`.\n\n### Files\n\n- Edited: `src/app.py`\n\n### Tests\n\n- None.\n\n## ph2-b — Second\n\nEstimate: 5 min\n\n### Scope\n\n- Edit `src/app.py`.\n\n### Files\n\n- Edited: `src/app.py`\n\n### Tests\n\n- None.\n\n## Simplicity proof\n\nSimplicity proof: no complexity-bearing additions.\n",
    )
    assert (
        control.main(
            [
                "finish",
                SLUG,
                "--verdict",
                "done",
                "--notes",
                "plan ready",
                "--tool",
                "claude-code",
                "--document",
                f"plan=docs/features/{SLUG}/plan.md",
            ],
            root=repo,
        )
        == 0
    )
    assert _commit(repo, message="plan(demo): plan") == 0
    assert (
        control.main(["begin", "plan-review", SLUG, "--tool", "codex"], root=repo) == 0
    )
    _write(
        repo,
        f"docs/features/{SLUG}/plan-review.md",
        "# plan-review — demo\n\n## Review context\n\nObject: plan\n\n"
        "| Scope | Round | Examination |\n| --- | --- | --- |\n"
        "| plan | 1 | first |\n\nNew requirements: none\nPrior reports: none\n"
        "Resolve references: none\nAffected older closures: none\n\n"
        "## Earlier finding checks\n\nNone.\n\n## Request check\n\n"
        "Meets the request: yes\n\nDefects: none.\nCan be removed: nothing.\n\n"
        "## Findings\n\nNone.\n\n## Verdict\n\napprove\n\n"
        "## Simplicity result\n\nResult: pass\n",
    )
    assert (
        control.main(
            [
                "finish",
                SLUG,
                "--verdict",
                "approve",
                "--notes",
                "approved",
                "--tool",
                "codex",
                "--review",
                f"docs/features/{SLUG}/plan-review.md",
            ],
            root=repo,
        )
        == 0
    )
    assert _commit(repo, message="plan-review(demo): approve") == 0

    # Stage an unrelated file and make an unstaged unrelated edit before
    # dispatch so they represent pre-existing unrelated work in the tree.
    _write(repo, "src/other.py", "x = 99\n")
    _git(repo, "add", "src/other.py")
    _write(repo, "README.md", "unstaged\n")

    head_before = _git(repo, "rev-parse", "HEAD")
    pos = coordination._record_position(state.load(repo, SLUG).state)
    assign = coordination.Assignment(
        stage="implement",
        phases=["ph1-a", "ph2-b"],
        record_position=pos,
        tool="claude-code",
        head=head_before,
        task_id="task_fail_1",
        dispatch_id="ctx_fail_1",
        terminal="term_fail_1",
        step="dispatched",
        dirt=coordination.WorkerCoordinator(repo, SLUG, orca=None).dirt(),
    )
    driver = coordination.DriverState(
        slug=SLUG, worktree=str(repo), run_id="run_fail_1", assignment=assign
    )
    driver.save(repo / "docs" / "features" / SLUG / coordination.STATE_FILE)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_fail_1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess_fail_1")
    fake_orca = _patch_worker_orca(
        monkeypatch, "ctx_fail_1", "task_fail_1", "term_fail_1"
    )

    assert (
        control.main(
            [
                "begin",
                "implement",
                SLUG,
                "--tool",
                "claude-code",
                "--target",
                "ph1-a",
            ],
            root=repo,
        )
        == 0
    )
    assert control.main(["phase", "start", SLUG, "ph1-a"], root=repo) == 0
    _write(repo, "src/evidence.log", "failure trace\n")
    _write(repo, f"docs/features/{SLUG}/operator-note.md", "# Operator note\n")
    assert control.main(["phase", "end", SLUG, "ph1-a"], root=repo) == 0
    assert (
        control.main(
            [
                "finish",
                SLUG,
                "--verdict",
                "failed",
                "--notes",
                "checks failed; diagnostic evidence committed",
                "--tool",
                "claude-code",
                "--document",
                f"operator_note=docs/features/{SLUG}/operator-note.md",
                "--phases",
                "ph1-a",
            ],
            root=repo,
        )
        == 0
    )

    assert (
        _commit(
            repo,
            "--paths",
            "src/evidence.log",
            message="implement(demo): failed ph1-a evidence",
        )
        == 0
    )
    head_failed = _git(repo, "rev-parse", "HEAD")
    committed = set(
        _git(repo, "diff", "--name-only", f"{head_before}..{head_failed}").splitlines()
    )
    assert "src/evidence.log" in committed
    assert f"docs/features/{SLUG}/adlc.yml" in committed
    assert "src/other.py" not in committed
    assert "README.md" not in committed

    trailers = _trailers_map(repo, head_failed)
    assert trailers["ADLC-Feature"] == SLUG
    assert trailers["ADLC-Stage"] == "implement"
    assert json.loads(trailers["ADLC-Paths"]) == [
        f"docs/features/{SLUG}",
        "src/evidence.log",
    ]
    proof = json.loads(trailers["ADLC-Completion"])
    loaded = state.load(repo, SLUG)
    failed_entry = loaded.state["history"][-1]
    assert failed_entry["verdict"] == "failed"
    assert proof["entry"] == failed_entry["seq"]
    assert (proof["task"], proof["dispatch"], proof["terminal"], proof["session"]) == (
        "task_fail_1",
        "ctx_fail_1",
        "term_fail_1",
        "sess_fail_1",
    )

    status = _status(repo)
    assert status["src/other.py"] == "M "
    assert status["README.md"] == " M"
    assert _git(repo, "show", ":src/other.py") == "x = 99"
    assert (repo / "README.md").read_text() == "unstaged\n"

    # Multi-phase next step stops the assignment instead of starting ph2-b.
    next_step = coordination.next_phase_step(loaded)
    assert len(next_step) == 1
    assert "ph2-b" not in next_step[0]

    # Even with report_outcome="failed", coordination routes a recorded failed
    # completion to verify, accepts it, and derives implement with no hold.
    saved_driver = coordination.DriverState.load(
        repo / "docs" / "features" / SLUG / coordination.STATE_FILE, SLUG, str(repo)
    )
    assert saved_driver.assignment is not None
    saved_driver.assignment.report = f"commit: {head_failed}"
    saved_driver.assignment.report_outcome = "failed"
    saved_driver.save(repo / "docs" / "features" / SLUG / coordination.STATE_FILE)

    verify_plan = coordination.next_assignment(repo, SLUG)
    assert verify_plan["action"] == "verify"

    ctx = coordination.WorkerCoordinator(repo, SLUG, orca=fake_orca)
    assert ctx.driver.assignment is not None
    ctx._accept_completion_evidence(loaded, ctx.driver.assignment)
    assert ctx.driver.assignment.accepted
    after_plan = coordination.next_assignment(
        repo, SLUG, preconditions=lambda: fake_orca
    )
    assert after_plan["action"] == "start"
    assert after_plan.get("operator_item", "") == ""
    assert after_plan["stage"] == "implement"
    assert after_plan["phases"] == ["ph1-a", "ph2-b"]

    # Complete the pending phase on top of the committed evidence.
    assert (
        control.main(
            [
                "begin",
                "implement",
                SLUG,
                "--tool",
                "claude-code",
                "--target",
                "ph1-a",
            ],
            root=repo,
        )
        == 0
    )
    assert control.main(["phase", "start", SLUG, "ph1-a"], root=repo) == 0
    _write(repo, "src/app.py", "print('fixed')\n")
    assert control.main(["phase", "end", SLUG, "ph1-a"], root=repo) == 0
    assert (
        control.main(
            [
                "finish",
                SLUG,
                "--verdict",
                "done",
                "--notes",
                "ph1-a completed on top of evidence",
                "--tool",
                "claude-code",
                "--document",
                f"operator_note=docs/features/{SLUG}/operator-note.md",
                "--phases",
                "ph1-a",
            ],
            root=repo,
        )
        == 0
    )
    cov = workflow_rules.coverage(state.load(repo, SLUG).state)
    assert cov.implemented == ("ph1-a",)
    assert cov.pending == ("ph2-b",)
    assert (repo / "src/evidence.log").read_text() == "failure trace\n"


def test_failed_unplanned_direct_implement_commits_evidence_and_resumes_by_target(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 2, 5, and 7 (AD-405): on an unplanned direct-route
    feature, a failed implement run commits selected evidence with trailers,
    keeps the phase pending, opens no hold, and resumes via explicit --target."""
    assert _commit(repo) == 0
    _clear_confirmation(repo, "direct")
    assert _commit(repo, message="specification(demo): direct workflow") == 0

    _write(repo, "src/other.py", "x = 77\n")
    _git(repo, "add", "src/other.py")

    head_before = _git(repo, "rev-parse", "HEAD")
    pos = coordination._record_position(state.load(repo, SLUG).state)
    assign = coordination.Assignment(
        stage="implement",
        phases=[],
        record_position=pos,
        tool="claude-code",
        head=head_before,
        task_id="task_dir_1",
        dispatch_id="ctx_dir_1",
        terminal="term_dir_1",
        step="dispatched",
        dirt=coordination.WorkerCoordinator(repo, SLUG, orca=None).dirt(),
    )
    driver = coordination.DriverState(
        slug=SLUG, worktree=str(repo), run_id="run_dir_1", assignment=assign
    )
    driver.save(repo / "docs" / "features" / SLUG / coordination.STATE_FILE)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_dir_1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess_dir_1")
    _patch_worker_orca(monkeypatch, "ctx_dir_1", "task_dir_1", "term_dir_1")

    assert (
        control.main(["begin", "implement", SLUG, "--tool", "claude-code"], root=repo)
        == 0
    )
    assert control.main(["phase", "start", SLUG, "ph1-work"], root=repo) == 0
    _write(repo, "src/diag.txt", "diagnostic output\n")
    _write(repo, f"docs/features/{SLUG}/operator-note.md", "# Operator note\n")
    assert control.main(["phase", "end", SLUG, "ph1-work"], root=repo) == 0
    assert (
        control.main(
            [
                "finish",
                SLUG,
                "--verdict",
                "failed",
                "--notes",
                "direct phase failed with evidence",
                "--tool",
                "claude-code",
                "--document",
                f"operator_note=docs/features/{SLUG}/operator-note.md",
                "--phases",
                "ph1-work",
            ],
            root=repo,
        )
        == 0
    )
    assert (
        _commit(
            repo,
            "--paths",
            "src/diag.txt",
            message="implement(demo): failed direct evidence",
        )
        == 0
    )
    head_failed = _git(repo, "rev-parse", "HEAD")
    trailers = _trailers_map(repo, head_failed)
    assert trailers["ADLC-Feature"] == SLUG
    assert trailers["ADLC-Stage"] == "implement"
    assert json.loads(trailers["ADLC-Paths"]) == [
        f"docs/features/{SLUG}",
        "src/diag.txt",
    ]
    assert json.loads(trailers["ADLC-Completion"])["dispatch"] == "ctx_dir_1"
    assert _status(repo)["src/other.py"] == "M "

    loaded = state.load(repo, SLUG)
    cov = workflow_rules.coverage(loaded.state)
    assert cov.pending == ("ph1-work",)
    assert cov.implemented == ()
    assert workflow_rules.derive_next_stage(loaded.state).stage == "implement"

    # Explicit --target completes the pending unplanned phase on top of the
    # committed diagnostic file.
    assert (
        control.main(
            [
                "begin",
                "implement",
                SLUG,
                "--tool",
                "claude-code",
                "--target",
                "ph1-work",
            ],
            root=repo,
        )
        == 0
    )
    assert control.main(["phase", "start", SLUG, "ph1-work"], root=repo) == 0
    _write(repo, "src/app.py", "print('done')\n")
    assert control.main(["phase", "end", SLUG, "ph1-work"], root=repo) == 0
    assert (
        control.main(
            [
                "finish",
                SLUG,
                "--verdict",
                "done",
                "--notes",
                "completed direct phase",
                "--tool",
                "claude-code",
                "--document",
                f"operator_note=docs/features/{SLUG}/operator-note.md",
                "--phases",
                "ph1-work",
            ],
            root=repo,
        )
        == 0
    )
    done_cov = workflow_rules.coverage(state.load(repo, SLUG).state)
    assert done_cov.pending == ()
    assert done_cov.implemented == ("ph1-work",)
    assert done_cov.review_due == {"code-review": ("ph1-work",)}
    assert (repo / "src/diag.txt").read_text() == "diagnostic output\n"
