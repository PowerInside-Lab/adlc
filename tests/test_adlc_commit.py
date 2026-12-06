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

from adlc import control, workspace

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
    _write(repo, "src/app.py", "print('two')\n")
    _write(repo, "src/new.py", "new = True\n")
    before = _git(repo, "rev-parse", "HEAD")

    assert _commit(repo, "--paths", "src/app.py", "src/new.py") == 0
    head = _git(repo, "rev-parse", "HEAD")
    assert _git(repo, "rev-parse", "HEAD~1") == before
    committed = set(_git(repo, "diff", "--name-only", f"{before}..{head}").splitlines())
    assert committed == {
        f"docs/features/{SLUG}/adlc.yml",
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
