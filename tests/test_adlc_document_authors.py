"""A document resolve reaches the author's open terminal instead of resuming
its session in a second one.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from test_adlc_coordination import (
    FIXTURE_SESSION,
    SLUG,
    _calls,
    _write,
    launched_context,
)

from adlc import coordination, orca_cli, state, workflow_rules


def _author_resolve(
    repo: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    session: str = FIXTURE_SESSION,
    log: bool = True,
    owner: str = "specification",
    derive: bool = False,
) -> coordination.WorkerCoordinator:
    """An object review with one fix, whose resolve is next, and its author's
    saved Claude Code session; `log` places the fixture transcript, whose
    latest call holds 150,000 tokens of a 200,000 limit, under `home`."""
    FIXTURES = Path(__file__).parent / "fixtures"

    ctx = launched_context(repo)
    review_stage = {
        "code": "code-review",
        "specification": "spec-review",
        "plan": "plan-review",
    }[owner]
    review = (
        f"docs/features/demo/{review_stage}{'-return' if owner != 'code' else ''}.md"
    )
    _write(
        repo,
        review,
        f"# {review_stage} review — demo\n\n## Findings\n\n"
        "### F1 — High — A wrong branch\n\nx.\n\n- Proposed decision: fix now.\n\n"
        "## Verdict\n\nfix.\n\n## Simplicity result\n\nResult: pass\n",
    )
    ws = state.load(repo, SLUG)
    ws.state["history"].append(
        {
            "seq": state.next_seq(ws.state),
            "stage": review_stage,
            "started": "2026-09-27T11:00:00Z",
            "finished": "2026-09-27T11:30:00Z",
            "tool": "codex",
            "model": "gpt-6.1-sol",
            "provider": "openai",
            "effort": "high",
            "base_commit": "abc1234",
            "verdict": "fix",
            "notes": "n",
            **({"phases": ["ph1-first"]} if owner == "code" else {}),
            "review": review,
            "findings": ["F1"],
        }
    )
    ws.state["stage"] = review_stage
    state.save(ws)
    if not derive:
        monkeypatch.setattr(
            workflow_rules,
            "derive_next_stage",
            lambda record: workflow_rules.NextStage(
                stage="resolve", text=f"resolve ({review})", reviews=(review,)
            ),
        )
    ctx.driver.authors[owner] = {
        "terminal": "term_implement",
        "tool": "claude-code",
        "model": "claude-fable-5-1",
        "effort": "low",
        "session": session,
    }
    ctx.driver.save(ctx.state_path)
    monkeypatch.setenv("HOME", str(home))
    if log:
        from adlc import runtime_identity

        transcript = (
            home
            / ".claude/projects"
            / runtime_identity.claude_project_key(repo)
            / f"{session}.jsonl"
        )
        transcript.parent.mkdir(parents=True)
        shutil.copyfile(FIXTURES / "claude-context-compaction.jsonl", transcript)
    return ctx


@pytest.mark.parametrize("meets", [True, False])
@pytest.mark.parametrize("owner", ["specification", "plan"])
def test_a_document_resolve_continues_in_the_open_implementation_terminal(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, meets: bool, owner: str
) -> None:
    """The incident of 2026-11-04 (decision 181; LT-544, a recurrence of
    LT-349): the author agent still ran in its
    terminal, ADLC resumed the same Codex session in a second terminal, and
    Codex refused to open one conversation twice, so four resolves never
    started. While that agent runs, the document resolve goes to its terminal at
    the author's own model and effort, once per resolve. A session below the
    resolve's cell takes no work, and the new worker does not resume it."""
    ctx = _author_resolve(repo, tmp_path / "home", monkeypatch, owner=owner)
    planned = coordination.next_assignment(repo, SLUG, context=ctx)
    if meets:
        ctx.driver.authors[owner].update(
            model=planned["model"], effort=planned["effort"]
        )
        ctx.driver.save(ctx.state_path)
    ctx.orca.terminals["term_implement"] = orca_cli.Terminal(
        "term_implement",
        title="implement | Demo feature | claude-code",
        agent_identity="claude",
    )
    before = len(_calls(ctx, "worker_start"))
    assert coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)["action"] == (
        "await"
    )
    assigned = ctx.driver.assignment
    assert assigned is not None and assigned.stage == "resolve"
    starts = _calls(ctx, "worker_start")[before:]
    assert len(starts) == 1 and "--resume" not in assigned.launch
    if meets:
        assert assigned.terminal == "term_implement"
        assert starts[0][3] == "term_implement" and not starts[0][5]
        assert (assigned.model, assigned.effort) == (
            planned["model"],
            planned["effort"],
        )
        assert ctx.driver.authors[owner]["resumed_for"] == (
            coordination._resolve_key(
                tuple(planned["reviews"]), planned["record_position"]
            )
        )
    else:
        assert assigned.terminal != "term_implement"
        assert starts[0][3] != "term_implement"
        assert "resumed_for" not in ctx.driver.authors[owner]
