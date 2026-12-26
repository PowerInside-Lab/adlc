"""`Orca` refuses a worktree list whose rows name no identity."""

from __future__ import annotations

from pathlib import Path

import pytest
from _orca_double import Fake, _step

from adlc import orca_cli
from adlc.orca_cli import OrcaError


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    return Fake(tmp_path, monkeypatch)


def test_worktree_list_keeps_empty_branch_rows_and_refuses_missing_identity(
    fake: Fake,
) -> None:
    """Keep-list item 7 (v0.2.25 incident): an unrelated detached or stale
    checkout in `orca worktree list` reports `branch: ""` and must not block
    feature starts, while missing path/branch/isMainWorktree types still fail
    closed with `incomplete_identity`."""
    orca = fake.play(
        _step(
            "worktree",
            "list",
            worktrees=[
                {"path": "/tmp/stale-checkout", "branch": "", "isMainWorktree": True},
                {
                    "path": "/repo/feature-a",
                    "branch": "refs/heads/feature-a",
                    "isMainWorktree": False,
                },
            ],
        )
    )
    assert orca.worktree_list() == (
        orca_cli.ListedWorktree("/tmp/stale-checkout", "", True),
        orca_cli.ListedWorktree("/repo/feature-a", "feature-a", False),
    )

    for bad_row in (
        {"path": "relative/path", "branch": "main", "isMainWorktree": True},
        {"path": "/repo/main", "branch": None, "isMainWorktree": True},
        {"path": "/repo/main", "branch": "main", "isMainWorktree": "yes"},
    ):
        bad_orca = fake.play(_step("worktree", "list", worktrees=[bad_row]))
        with pytest.raises(OrcaError) as raised:
            bad_orca.worktree_list()
        assert raised.value.code == "incomplete_identity"
