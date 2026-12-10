"""A first begin that fast-forwards a feature branch that is only behind the
default branch keeps the operator's uncommitted work, or refuses and moves
nothing.

It runs real git against a temporary repository with commits and a
default-branch pointer, because a fixture without commits cannot create a
branch.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from adlc import workspace


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "adlc@example.invalid")
    _git(root, "config", "user.name", "ADLC Test")
    (root / "README.md").write_text("hello\n")
    _git(root, "add", "README.md")
    _git(root, "commit", "-q", "-m", "init")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(root, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    return root


def _commit_on_main(root: Path, name: str, text: str = "x\n") -> str:
    """Commit `name` on `main` and move the remote pointer with it."""
    current = _git(root, "symbolic-ref", "--short", "HEAD")
    _git(root, "switch", "-q", "main")
    (root / name).write_text(text)
    _git(root, "add", name)
    _git(root, "commit", "-q", "-m", f"add {name}")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    head = _git(root, "rev-parse", "HEAD")
    _git(root, "switch", "-q", current)
    return head


@pytest.fixture
def behind_repo(git_repo: Path) -> Path:
    """`demo`, which Orca created at the old head, checked out; `main` is one commit ahead."""
    _git(git_repo, "branch", "demo")
    _commit_on_main(git_repo, "new.txt")
    _git(git_repo, "switch", "-q", "demo")
    return git_repo


def test_a_branch_that_is_only_behind_is_fast_forwarded_and_unrelated_work_stays(
    behind_repo: Path,
) -> None:
    """The worker found no feature-only commit and asked for a fast-forward;
    unrelated uncommitted work is not in its way."""
    new = _git(behind_repo, "rev-parse", "main")
    (behind_repo / "README.md").write_text("edited\n")
    (behind_repo / "scratch.txt").write_text("untracked\n")

    workspace.prepare_branch(
        behind_repo, "demo", workspace_exists=False, base_recorded=False
    )

    assert _git(behind_repo, "rev-parse", "HEAD") == new
    assert (behind_repo / "README.md").read_text() == "edited\n"
    assert (behind_repo / "scratch.txt").read_text() == "untracked\n"


def test_a_fast_forward_that_would_overwrite_work_is_refused(
    git_repo: Path,
) -> None:
    _git(git_repo, "branch", "demo")
    _commit_on_main(git_repo, "README.md", "from main\n")
    _commit_on_main(git_repo, "added.txt", "from main\n")
    _git(git_repo, "switch", "-q", "demo")
    old = _git(git_repo, "rev-parse", "HEAD")
    (git_repo / "README.md").write_text("local edit\n")
    (git_repo / "added.txt").write_text("local untracked\n")

    with pytest.raises(ValueError):
        workspace.prepare_branch(
            git_repo, "demo", workspace_exists=False, base_recorded=False
        )

    assert _git(git_repo, "rev-parse", "HEAD") == old
    assert (git_repo / "README.md").read_text() == "local edit\n"
    assert (git_repo / "added.txt").read_text() == "local untracked\n"

    (git_repo / "README.md").write_text("hello\n")
    (git_repo / "added.txt").unlink()
    workspace.prepare_branch(git_repo, "demo", workspace_exists=False, base_recorded=False)
    assert _git(git_repo, "rev-parse", "HEAD") == _git(git_repo, "rev-parse", "refs/remotes/origin/main")


def test_configured_autostash_does_not_move_the_branch_over_a_conflicting_edit(
    git_repo: Path,
) -> None:
    """With `merge.autoStash`, git would stash the edit, advance, and leave
    conflict markers; the refusal holds, and no stash or marker appears."""
    _git(git_repo, "branch", "demo")
    _commit_on_main(git_repo, "README.md", "from main\n")
    _git(git_repo, "switch", "-q", "demo")
    _git(git_repo, "config", "merge.autoStash", "true")
    old = _git(git_repo, "rev-parse", "HEAD")
    (git_repo / "README.md").write_text("local edit\n")

    with pytest.raises(ValueError):
        workspace.prepare_branch(
            git_repo, "demo", workspace_exists=False, base_recorded=False
        )

    assert _git(git_repo, "rev-parse", "HEAD") == old
    assert _git(git_repo, "stash", "list") == ""
    assert (git_repo / "README.md").read_text() == "local edit\n"
    assert _git(git_repo, "diff", "--cached", "--name-only") == ""


def test_selected_branch_fast_forward_preserves_dirty_work(git_repo: Path) -> None:
    """Keep-list 5: selected-target preparation cannot overwrite local work."""
    _git(git_repo, "branch", "demo")
    target = _commit_on_main(git_repo, "README.md", "selected\n")
    _git(git_repo, "update-ref", "refs/remotes/origin/batch/webui-v2", target)
    _commit_on_main(git_repo, "main-only.txt")
    _git(git_repo, "switch", "-q", "demo")
    before = _git(git_repo, "rev-parse", "HEAD")
    (git_repo / "README.md").write_text("local\n")
    with pytest.raises(ValueError):
        workspace.prepare_branch(git_repo, "demo", workspace_exists=False, base_recorded=False, base_branch="batch/webui-v2")
    assert _git(git_repo, "rev-parse", "HEAD") == before
    assert (git_repo / "README.md").read_text() == "local\n"
    (git_repo / "README.md").write_text("hello\n")
    (git_repo / "scratch").write_text("keep\n")
    workspace.prepare_branch(git_repo, "demo", workspace_exists=False, base_recorded=False, base_branch="batch/webui-v2")
    assert _git(git_repo, "rev-parse", "HEAD") == target
    assert not (git_repo / "main-only.txt").exists()
    assert (git_repo / "scratch").read_text() == "keep\n"
