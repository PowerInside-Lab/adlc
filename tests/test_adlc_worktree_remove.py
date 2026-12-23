"""Tests for `./adlc worktree remove <slug> [--environment <machine>]`.

Protects ADLC keep list item 7 (AD-711 / LT-1434: raw `orca worktree rm`
omitted `--run-hooks` and skipped archive cleanup) and item 5 (refusing to
remove a primary checkout, another project's worktree, or an unresolved or
ambiguous paired host target).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from _orca_double import Fake

from adlc import control, orca_cli


def _git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(
        ("git", *args),
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def _init_repo_with_worktree(
    tmp_path: Path, *, slug: str = "demo-feature", origin: str = "https://github.com/example/project.git"
) -> tuple[Path, Path]:
    primary = tmp_path / "project"
    primary.mkdir()
    _git(primary, "init", "-b", "main")
    _git(primary, "config", "user.name", "Test")
    _git(primary, "config", "user.email", "test@example.com")
    if origin:
        _git(primary, "remote", "add", "origin", origin)
    (primary / "README.md").write_text("hello\n", encoding="utf-8")
    _git(primary, "add", "README.md")
    _git(primary, "commit", "-m", "init")
    linked = tmp_path / "worktrees" / slug
    linked.parent.mkdir(parents=True, exist_ok=True)
    _git(primary, "worktree", "add", "-b", slug, str(linked), "main")
    return primary, linked


def _patch_orca(monkeypatch: pytest.MonkeyPatch, executable: Path) -> None:
    original_init = orca_cli.Orca.__init__

    def fake_init(
        self: orca_cli.Orca,
        exe: str | Path | None = None,
        **kwargs: Any,
    ) -> None:
        original_init(self, exe or executable, **kwargs)

    monkeypatch.setattr(orca_cli.Orca, "__init__", fake_init)


def test_local_worktree_remove_resolves_project_and_runs_hooks_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AD-711 / LT-1434: local removal from a linked worktree selects only the
    current project's feature worktree and runs `orca worktree rm --run-hooks
    --delete-branch --json` once, preserving Orca's verbatim outcome."""
    primary, linked = _init_repo_with_worktree(tmp_path)
    fake = Fake(tmp_path, monkeypatch)
    _patch_orca(monkeypatch, fake.executable)

    repo_id = "repo-current"
    wt_id = f"{repo_id}::{linked.resolve()}"
    orca_outcome = {
        "removed": True,
        "branchDeleted": False,
        "branchDeleteOutcome": "preserved",
        "archiveHook": {"ran": True},
    }
    fake.play(
        {
            "expect": ["repo", "list", "--environment", "local"],
            "result": {
                "repos": [
                    {
                        "id": "repo-other",
                        "path": str(tmp_path / "other"),
                        "displayName": "other",
                        "gitRemoteIdentity": {
                            "canonicalKey": "github.com/example/other",
                            "remoteUrl": "https://github.com/example/other.git",
                        },
                    },
                    {
                        "id": repo_id,
                        "path": str(primary.resolve()),
                        "displayName": "project",
                        "gitRemoteIdentity": {
                            "canonicalKey": "github.com/example/project",
                            "remoteUrl": "https://github.com/example/project.git",
                        },
                    },
                ]
            },
        },
        {
            "expect": [
                "worktree",
                "list",
                "--repo",
                f"id:{repo_id}",
                "--environment",
                "local",
            ],
            "result": {
                "truncated": False,
                "worktrees": [
                    {
                        "id": f"{repo_id}::{primary.resolve()}",
                        "repoId": repo_id,
                        "path": str(primary.resolve()),
                        "branch": "refs/heads/main",
                        "isMainWorktree": True,
                    },
                    {
                        "id": wt_id,
                        "repoId": repo_id,
                        "path": str(linked.resolve()),
                        "branch": "refs/heads/demo-feature",
                        "isMainWorktree": False,
                    },
                ],
            },
        },
        {
            "expect": [
                "worktree",
                "rm",
                "--worktree",
                f"id:{wt_id}",
                "--run-hooks",
                "--delete-branch",
                "--environment",
                "local",
            ],
            "result": orca_outcome,
        },
    )

    rc = control.main(["worktree", "remove", "demo-feature"], root=linked)
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["slug"] == "demo-feature"
    assert payload["environment"] == "local"
    assert payload["worktree"]["selector"] == f"id:{wt_id}"
    assert payload["result"] == orca_outcome

    calls = fake.calls()
    assert len(calls) == 3
    assert all("--environment" in call and "local" in call for call in calls)
    rm_call = calls[2]
    assert rm_call == [
        "worktree",
        "rm",
        "--worktree",
        f"id:{wt_id}",
        "--run-hooks",
        "--delete-branch",
        "--environment",
        "local",
        "--json",
    ]
    assert "--force" not in rm_call
    assert "--allow-failed-archive-hook" not in rm_call


def test_paired_environment_routes_all_calls_and_refuses_missing_or_ambiguous_remote(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AD-711: `--environment <machine>` routes every Orca call to that paired
    host and refuses unreachable, missing, or ambiguous remote targets without
    calling `worktree rm` or falling back to local; control step succeeds."""
    primary, _linked = _init_repo_with_worktree(tmp_path)
    fake = Fake(tmp_path, monkeypatch)
    _patch_orca(monkeypatch, fake.executable)

    # 1. Unreachable remote host: fails without calling worktree rm or local.
    fake.play(
        {
            "expect": ["repo", "list", "--environment", "paired-box"],
            "ok": False,
            "exit": 1,
            "error": {"code": "environment_unreachable", "message": "offline"},
        }
    )
    assert (
        control.main(
            ["worktree", "remove", "demo-feature", "--environment", "paired-box"],
            root=primary,
        )
        == 1
    )
    capsys.readouterr()
    assert fake.calls() == [["repo", "list", "--environment", "paired-box", "--json"]]

    # 2. Missing project on remote host (only another project exists): never removes.
    fake.play(
        {
            "expect": ["repo", "list", "--environment", "paired-box"],
            "result": {
                "repos": [
                    {
                        "id": "remote-other",
                        "path": "/remote/other",
                        "displayName": "other",
                        "gitRemoteIdentity": {
                            "canonicalKey": "github.com/example/other",
                            "remoteUrl": "https://github.com/example/other.git",
                        },
                    }
                ]
            },
        }
    )
    assert (
        control.main(
            ["worktree", "remove", "demo-feature", "--environment", "paired-box"],
            root=primary,
        )
        == 1
    )
    capsys.readouterr()
    assert len(fake.calls()) == 1

    # 2b. Ambiguous remote project (two repos with same origin): never removes.
    fake.play(
        {
            "expect": ["repo", "list", "--environment", "paired-box"],
            "result": {
                "repos": [
                    {
                        "id": "remote-repo-1",
                        "path": "/remote/checkouts/project-a",
                        "displayName": "project-a",
                        "gitRemoteIdentity": {
                            "canonicalKey": "github.com/Example/Project",
                            "remoteUrl": "git@github.com:Example/Project.git",
                        },
                    },
                    {
                        "id": "remote-repo-2",
                        "path": "/remote/checkouts/project-b",
                        "displayName": "project-b",
                        "gitRemoteIdentity": {
                            "canonicalKey": "github.com/example/project",
                            "remoteUrl": "https://github.com/example/project.git",
                        },
                    },
                ]
            },
        }
    )
    assert (
        control.main(
            ["worktree", "remove", "demo-feature", "--environment", "paired-box"],
            root=primary,
        )
        == 1
    )
    capsys.readouterr()
    assert len(fake.calls()) == 1
    assert all(call[:2] != ["worktree", "rm"] for call in fake.calls())

    # 3. Ambiguous remote worktree matches: refuses without calling worktree rm.
    fake.play(
        {
            "expect": ["repo", "list", "--environment", "paired-box"],
            "result": {
                "repos": [
                    {
                        "id": "remote-repo",
                        "path": "/remote/checkouts/project",
                        "displayName": "project",
                        "gitRemoteIdentity": {
                            "canonicalKey": "github.com/Example/Project",
                            "remoteUrl": "git@github.com:Example/Project.git",
                        },
                    }
                ]
            },
        },
        {
            "expect": [
                "worktree",
                "list",
                "--repo",
                "id:remote-repo",
                "--environment",
                "paired-box",
            ],
            "result": {
                "truncated": False,
                "worktrees": [
                    {
                        "id": "remote-repo::/remote/wt/a",
                        "repoId": "remote-repo",
                        "path": "/remote/wt/a",
                        "branch": "refs/heads/demo-feature",
                        "isMainWorktree": False,
                    },
                    {
                        "id": "remote-repo::/remote/wt/b",
                        "repoId": "remote-repo",
                        "path": "/remote/wt/b",
                        "branch": "refs/heads/feature/demo-feature",
                        "isMainWorktree": False,
                    },
                ],
            },
        },
    )
    assert (
        control.main(
            ["worktree", "remove", "demo-feature", "--environment", "paired-box"],
            root=primary,
        )
        == 1
    )
    capsys.readouterr()
    assert len(fake.calls()) == 2
    assert all(call[:2] != ["worktree", "rm"] for call in fake.calls())

    # Control step: unique remote project + worktree succeeds with `--environment`.
    remote_wt_id = "remote-repo::/remote/wt/demo-feature"
    fake.play(
        {
            "expect": ["repo", "list", "--environment", "paired-box"],
            "result": {
                "repos": [
                    {
                        "id": "remote-repo",
                        "path": "/remote/checkouts/project",
                        "displayName": "project",
                        "gitRemoteIdentity": {
                            "canonicalKey": "github.com/Example/Project",
                            "remoteUrl": "git@github.com:Example/Project.git",
                        },
                    }
                ]
            },
        },
        {
            "expect": [
                "worktree",
                "list",
                "--repo",
                "id:remote-repo",
                "--environment",
                "paired-box",
            ],
            "result": {
                "truncated": False,
                "worktrees": [
                    {
                        "id": remote_wt_id,
                        "repoId": "remote-repo",
                        "path": "/remote/wt/demo-feature",
                        "branch": "refs/heads/demo-feature",
                        "isMainWorktree": False,
                    }
                ],
            },
        },
        {
            "expect": [
                "worktree",
                "rm",
                "--worktree",
                f"id:{remote_wt_id}",
                "--run-hooks",
                "--delete-branch",
                "--environment",
                "paired-box",
            ],
            "result": {"removed": True, "branchDeleted": True},
        },
    )
    rc = control.main(
        ["worktree", "remove", "demo-feature", "--environment", "paired-box"],
        root=primary,
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["environment"] == "paired-box"
    assert payload["worktree"]["selector"] == f"id:{remote_wt_id}"
    assert payload["result"] == {"removed": True, "branchDeleted": True}
    calls = fake.calls()
    assert len(calls) == 3
    assert all("--environment" in call and "paired-box" in call for call in calls)


def test_hook_failure_propagates_diagnostics_and_never_retries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AD-711: on `worktree_archive_hook_failed`, exit non-zero, propagate the
    error code and diagnostic output, and never retry, force, or waive."""
    primary, linked = _init_repo_with_worktree(tmp_path)
    fake = Fake(tmp_path, monkeypatch)
    _patch_orca(monkeypatch, fake.executable)

    repo_id = "repo-current"
    wt_id = f"{repo_id}::{linked.resolve()}"
    fake.play(
        {
            "expect": ["repo", "list", "--environment", "local"],
            "result": {
                "repos": [
                    {
                        "id": repo_id,
                        "path": str(primary.resolve()),
                        "displayName": "project",
                    }
                ]
            },
        },
        {
            "expect": [
                "worktree",
                "list",
                "--repo",
                f"id:{repo_id}",
                "--environment",
                "local",
            ],
            "result": {
                "truncated": False,
                "worktrees": [
                    {
                        "id": wt_id,
                        "repoId": repo_id,
                        "path": str(linked.resolve()),
                        "branch": "refs/heads/demo-feature",
                        "isMainWorktree": False,
                    }
                ],
            },
        },
        {
            "expect": [
                "worktree",
                "rm",
                "--worktree",
                f"id:{wt_id}",
                "--run-hooks",
                "--delete-branch",
                "--environment",
                "local",
            ],
            "ok": False,
            "exit": 1,
            "error": {
                "code": "worktree_archive_hook_failed",
                "message": "archive hook exited 1: dropdb: database is being accessed by other users",
                "data": {
                    "worktreePath": str(linked.resolve()),
                    "outcome": "exited",
                    "exitCode": 1,
                    "output": "dropdb: database is being accessed by other users",
                },
            },
        },
    )

    rc = control.main(["worktree", "remove", "demo-feature"], root=primary)
    assert rc == 1
    captured = capsys.readouterr()
    assert "worktree_archive_hook_failed" in captured.err
    assert "dropdb: database is being accessed by other users" in captured.err
    rm_calls = [call for call in fake.calls() if call[:2] == ["worktree", "rm"]]
    assert len(rm_calls) == 1
    assert "--force" not in rm_calls[0]
    assert "--allow-failed-archive-hook" not in rm_calls[0]


def test_refuses_primary_checkout_and_blank_environment_with_control(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Refusal proof: blank `--environment` and a primary checkout on `<slug>`
    are both refused with no `worktree rm` call; changing only the protected
    condition succeeds."""
    primary, linked = _init_repo_with_worktree(tmp_path)
    fake = Fake(tmp_path, monkeypatch)
    _patch_orca(monkeypatch, fake.executable)

    # Blank --environment fails before any Orca call.
    fake.play()
    assert (
        control.main(
            ["worktree", "remove", "demo-feature", "--environment", "   "],
            root=primary,
        )
        == 1
    )
    capsys.readouterr()
    assert fake.calls() == []

    # Primary worktree on `<slug>` is refused without calling worktree rm.
    repo_id = "repo-current"
    fake.play(
        {
            "expect": ["repo", "list", "--environment", "local"],
            "result": {
                "repos": [
                    {
                        "id": repo_id,
                        "path": str(primary.resolve()),
                        "displayName": "project",
                    }
                ]
            },
        },
        {
            "expect": [
                "worktree",
                "list",
                "--repo",
                f"id:{repo_id}",
                "--environment",
                "local",
            ],
            "result": {
                "truncated": False,
                "worktrees": [
                    {
                        "id": f"{repo_id}::{primary.resolve()}",
                        "repoId": repo_id,
                        "path": str(primary.resolve()),
                        "branch": "refs/heads/demo-feature",
                        "isMainWorktree": True,
                    }
                ],
            },
        },
    )
    assert control.main(["worktree", "remove", "demo-feature"], root=primary) == 1
    capsys.readouterr()
    assert all(call[:2] != ["worktree", "rm"] for call in fake.calls())

    # Control step: non-primary worktree with valid local target succeeds.
    wt_id = f"{repo_id}::{linked.resolve()}"
    fake.play(
        {
            "expect": ["repo", "list", "--environment", "local"],
            "result": {
                "repos": [
                    {
                        "id": repo_id,
                        "path": str(primary.resolve()),
                        "displayName": "project",
                    }
                ]
            },
        },
        {
            "expect": [
                "worktree",
                "list",
                "--repo",
                f"id:{repo_id}",
                "--environment",
                "local",
            ],
            "result": {
                "truncated": False,
                "worktrees": [
                    {
                        "id": wt_id,
                        "repoId": repo_id,
                        "path": str(linked.resolve()),
                        "branch": "refs/heads/demo-feature",
                        "isMainWorktree": False,
                    }
                ],
            },
        },
        {
            "expect": [
                "worktree",
                "rm",
                "--worktree",
                f"id:{wt_id}",
                "--run-hooks",
                "--delete-branch",
                "--environment",
                "local",
            ],
            "result": {"removed": True},
        },
    )
    assert control.main(["worktree", "remove", "demo-feature"], root=primary) == 0
    capsys.readouterr()
