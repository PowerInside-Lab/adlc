"""The resolve brief routes a security finding by its classified action.

A security finding's default decision is its classified action, never the
reviewer's free text (S2 of `password-reset-success-page`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from _repo import PACKAGE_ROOT
from adlc import brief
from adlc.state import Workspace

_AUDIT = {
    "started": "2026-08-18T09:00:00Z",
    "finished": "2026-08-18T10:00:00Z",
    "tool": "codex",
    "model": "gpt-6-astra",
    "provider": "openai",
    "effort": "ultra",
    "base_commit": "abc1234",
}


def _entry(seq: int, stage: str, **overrides: Any) -> dict[str, Any]:
    entry = {**_AUDIT, "seq": seq, "stage": stage, "verdict": "done", "notes": "n"}
    entry.update(overrides)
    return entry


def _ws(**overrides: Any) -> Workspace:
    state: dict[str, Any] = {
        "schema": 4,
        "slug": "demo",
        "title": "Demo",
        "risk": "low",
        "stage": "plan",
        "status": "active",
        "workflow": {"reviews": "reviewed", "stops": "every-stop"},
        "task": "",
        "documents": {
            "feature_spec": "docs/features/demo/spec.md",
            "spec": "",
            "plan": "docs/features/demo/plan.md",
            "operator_note": "",
            "threat_model": "",
        },
        "spec_amendments": [],
        "history": [],
        "runners": {"build": "claude-code"},
        "decisions": [],
        "open_questions": [],
        "execution": [],
    }
    state.update(overrides)
    return Workspace(
        root=PACKAGE_ROOT,
        slug="demo",
        path=PACKAGE_ROOT / "docs" / "features" / "demo" / "adlc.yml",
        state=state,
    )


def _render(ws: Workspace, stage: str, **overrides: Any) -> str:
    arguments: dict[str, Any] = {
        "tool": "claude-code",
        "model": "claude-opus-5-5",
        "provider": "anthropic",
        "effort": "max",
        "target": brief.resolve_target(ws, stage, ""),
        "completion": "./adlc finish demo",
    }
    arguments.update(overrides)
    return brief.render(ws.root, ws, stage, **arguments)


def test_a_resolve_brief_lists_a_security_finding_by_its_classified_action(
    tmp_path: Path,
) -> None:
    """A security finding's default decision is its classified action. The
    brief judged the reviewer's free text instead, so a "fix now" proposal for
    an `act` finding reached the operator, and S2 of
    `password-reset-success-page` was listed as the agent's only because
    "practical" contains "act"; `resolve-pass` then refused its row."""
    from adlc import documents, stops

    review = "docs/features/demo/code-security-review.md"
    (tmp_path / "docs" / "features" / "demo").mkdir(parents=True)
    (tmp_path / review).write_text(
        "### S1 — a title\n\n- Attacker: anyone.\n- Impact: data.\n"
        "- Action: act.\n- Proposed decision: fix now.\n",
        encoding="utf-8",
    )
    ws = _ws(
        history=[_entry(1, "code-security-review", review=review, findings=["S1"])]
    )
    ws.root = tmp_path
    block = _render(ws, "resolve").split("Finding decisions", 1)[1].split("Read:")[0]
    operators, yours = block.split("  Yours", 1)
    assert "S1" not in operators
    assert "S1" in yours

    table = "\n## Confirmed finding decisions\n\n| S1 | act: fix now | default |\n"
    with (tmp_path / review).open("a", encoding="utf-8") as file:
        file.write(table)
    workflow = stops.effective(ws.state)
    assert documents.resolution_problems(tmp_path, review, ["S1"], workflow) == []
