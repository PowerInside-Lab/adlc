"""`./adlc retrospective` keeps a key out of the Linear completion comment and
reads the same facts from a compacted verification record.

The Linear completion comment carries the entries after the cutoff, so a key
that a hand edit put into the local coordinator state must never reach it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from adlc import retrospective, state

SLUG = "demo"


def _driver(repo: Path, *entries: dict[str, Any], **extra: Any) -> None:
    path = repo / "docs" / "features" / SLUG / ".driver.json"
    body = {"slug": SLUG, "worktree": str(repo), "observations": list(entries), **extra}
    path.write_text(json.dumps(body), encoding="utf-8")


def _render(repo: Path) -> str:
    return retrospective.render(state.load(repo, SLUG))


#: A request identity in the form `orca_cli.new_request_id` writes.
HELD = "0f8e2b4c-1d3a-4e5f-8a9b-0c1d2e3f4a5b"


def _hold(since: str, at: str, **extra: Any) -> dict[str, Any]:
    return {
        "at": at,
        "stage": "plan",
        "source": "command",
        "tool": "claude-code",
        "kind": "start-hold",
        "count": 1,
        "request": HELD,
        "since": since,
        "result": "dispatched",
        **extra,
    }


@pytest.mark.parametrize(
    "hold",
    [
        {
            "stage": "plan",
            "request": "lin_api_SECRETVALUE1234",
            "since": "2026-10-26T20:00:00Z",
        },
        {
            "stage": "lin_api_SECRETVALUE1234",
            "request": "",
            "since": "2026-10-26T20:00:00Z",
        },
        "lin_api_SECRETVALUE1234",
    ],
    ids=["key-in-request", "key-in-stage", "key-as-hold"],
)
def test_an_edited_open_hold_is_not_rendered(
    repo: Path, monkeypatch: pytest.MonkeyPatch, hold: Any
) -> None:
    """`.driver.json` is local state a hand edit can change, and the Linear
    completion comment carries this block: an open hold or a pending entry
    that `entry_problems` refuses shows as not available, never its text."""
    edited = _hold(
        "2026-10-26T14:00:00Z",
        "2026-10-26T14:05:00Z",
        request="lin_api_SECRETVALUE1234",
        copied=False,
    )
    _driver(repo, edited, start_hold=hold)
    monkeypatch.setattr(state, "now", lambda: "2026-10-26T20:30:00Z")
    text = _render(repo)
    cutoff = "\n".join(retrospective.after_cutoff(state.load(repo, SLUG), []))
    assert "lin_api" not in text and "lin_api" not in cutoff


def test_compaction_preserves_the_complete_retrospective(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from adlc import verify, workspace

    monkeypatch.setattr(state, "now", lambda: "2026-11-01T12:00:00Z")
    local = workspace.verification_path(repo, "demo")
    local.parent.mkdir(parents=True, exist_ok=True)
    runs = [
        {
            "seq": 1,
            "scope": "debug",
            "stage": "implement",
            "checks": [{"name": "tests", "seconds": 12}],
            "suites": {
                "unit": {
                    "status": "bounded",
                    "pending": ["t.py::test_pending"],
                    "cases": {
                        "t.py::test_failed": {
                            "outcome": "failed",
                            "seconds": 12,
                            "validity": {"reason": "old"},
                        }
                    },
                }
            },
        }
    ]
    local.write_text(yaml.safe_dump({"runs": runs}))
    before = _render(repo)
    local.write_text(verify._records_text(runs))
    assert _render(repo) == before
