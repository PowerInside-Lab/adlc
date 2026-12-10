"""A feature workspace's record stays whole, holds no free text, and points
only at documents a new clone will have.

`adlc.yml` is the committed record. These tests check that the validator
refuses a record that lost its first history entry or holds a sentence, a
command, an address, or a path where a token belongs; that every committed
record in this repository is valid and declares only documents that exist and
are not ignored; and that the state writer never writes an archived record or
picks one of two copies of a workspace.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from _repo import REPO_ROOT
from adlc import execution, lifecycle, resources, state, workflow_rules, workspace

WORKSPACES = workspace.state_paths(REPO_ROOT)


def _state(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text())


def _is_live(state: dict[str, Any]) -> bool:
    """The tooling's own discriminator: `3.0`, `"3"`, and `True` are not 3."""
    return execution.is_live(state)


@pytest.mark.parametrize("choice", [None, "", "batch/webui-v2", "origin/nested"])
def test_base_identity_survives_record_save(tmp_path: Path, choice: str | None) -> None:
    """Keep-list 2: optional branch identity and initial provenance survive writes."""
    ws = state.create(tmp_path, "demo", state.now())
    ws.state["execution"].append(dict(seq=1, kind="run", stage="specification", tool="codex", started=state.now(), ended=None))
    if choice is None:
        ws.state.pop("base_branch", None)
    else:
        ws.state["base_branch"] = choice
    ws.state["base_commit"] = "a" * 40
    state.save(ws)
    loaded = state.load(tmp_path, "demo")
    assert loaded.state.get("base_branch") == choice
    assert loaded.state["base_commit"] == "a" * 40


#: The workspaces this module validates. A closed schema-1 or schema-2 record is
#: frozen history: it is skipped here exactly as the renderer skips it.
SCHEMA3_WORKSPACES = [p for p in WORKSPACES if _is_live(_state(p))]


def schema3_problems(state: dict[str, Any]) -> list[str]:
    """The production validator, called the way a writer calls it."""
    return lifecycle.validate(state)


@pytest.mark.skipif(not SCHEMA3_WORKSPACES, reason="no schema-3 workspaces yet")
def test_schema3_state_file_is_valid() -> None:
    offenders: list[str] = []
    for path in SCHEMA3_WORKSPACES:
        name = path.parent.name
        state = _state(path)
        offenders += [f"{name}: {problem}" for problem in schema3_problems(state)]
        if state["slug"] != name:
            offenders.append(f"{name}: slug is {state['slug']!r}")
        offenders += [
            f"{name}: open review {entry['stage']} names a missing review report"
            for entry in workflow_rules.open_reviews(state)
            if not (REPO_ROOT / entry["review"]).is_file()
        ]
    assert offenders == []


# --- schema-3 fixtures (the rules are proven with or without a real workspace) ----

_AUDIT = {
    "started": "2026-08-18T09:00:00Z",
    "finished": "2026-08-18T10:00:00Z",
    "tool": "codex",
    "model": "gpt-6-astra",
    "provider": "openai",
    "effort": "ultra",
    "base_commit": "abc1234",
}

_USAGE = {
    "provider": "openai",
    "requested_model": "gpt-6-astra",
    "served_model": "gpt-6-astra",
    "model_api_seconds": 12.5,
    "input_tokens": 100,
    "cached_input_tokens": 40,
    "output_tokens": 50,
    "reasoning_tokens": 20,
}

def _valid_state() -> dict[str, Any]:
    """A valid schema-3 state seeded from the parsed state template:
    only the scope-time placeholders and the event lists are replaced, so the
    fixture cannot drift from the template."""
    state: dict[str, Any] = yaml.safe_load(
        resources.read_reference("state-template.yml")
    )
    shared_pass = {
        **_AUDIT,
        "seq": 5,
        "outcome": "all-closed",
        "summary": "both closed",
    }
    state.update(
        slug="demo",
        title="Demo",
        risk="high",
        workflow={"reviews": "reviewed", "stops": "every-stop"},
        stage="plan-security-review",
        created="2026-08-18T08:00:00Z",
        updated="2026-08-18T11:00:00Z",
        base_commit="abc1234",
        documents={"feature_spec": "docs/features/demo/spec.md"},
        history=[
            {
                "seq": 1,
                "stage": "specification",
                **_AUDIT,
                "verdict": "scoped",
                "notes": "n",
            },
            {"seq": 2, "stage": "plan", **_AUDIT, "verdict": "done", "notes": "n"},
            {
                "seq": 3,
                "stage": "plan-review",
                **_AUDIT,
                "verdict": "reject",
                "notes": "n",
                "review": "docs/features/demo/plan-review.md",
                "findings": ["F1"],
                "resolution": [
                    dict(shared_pass),
                    {**_AUDIT, "seq": 6, "outcome": "record", "summary": "tidied"},
                ],
            },
            {
                "seq": 4,
                "stage": "plan-security-review",
                **_AUDIT,
                "verdict": "approved",
                "notes": "n",
                "review": "docs/features/demo/plan-security-review.md",
                "findings": [],
                "resolution": [dict(shared_pass)],
            },
        ],
        decisions=[
            {
                "id": "D1",
                "at": "2026-08-18T09:30:00Z",
                "stage": "resolve",
                "review": "docs/features/demo/plan-review.md",
                "question": "q",
                "decision": "d",
                "decided_by": "user",
                "promoted": "",
            }
        ],
        execution=[
            {
                "seq": 1,
                "kind": "human-wait",
                "started": "2026-08-18T09:10:00Z",
                "ended": "2026-08-18T09:20:00Z",
                "reason": "finding-decisions",
            },
            {
                "seq": 2,
                "kind": "system-wait",
                "started": "2026-08-18T09:20:00Z",
                "ended": "2026-08-18T09:25:00Z",
                "reason": "tests",
            },
            {
                "seq": 3,
                "kind": "pause",
                "started": "2026-08-18T09:40:00Z",
                "ended": "2026-08-18T09:45:00Z",
            },
            {
                "seq": 4,
                "kind": "abandoned",
                "started": "2026-08-18T08:30:00Z",
                "ended": None,
                "stage": "specification",
                "tool": "codex",
            },
            {
                "seq": 5,
                "kind": "agent",
                "started": "2026-08-18T09:01:00Z",
                "ended": "2026-08-18T09:03:00Z",
                "ref": "a1",
                "source": "codex",
                "usage": dict(_USAGE),
            },
            {
                "seq": 6,
                "kind": "run",
                "started": "2026-08-18T10:30:00Z",
                "ended": None,
                "stage": "implement",
                "tool": "claude-code",
            },
            {
                "seq": 7,
                "kind": "phase",
                "started": "2026-08-18T10:35:00Z",
                "ended": "2026-08-18T10:50:00Z",
                "phase": "1",
            },
            {
                "seq": 8,
                "kind": "phase",
                "started": "2026-08-18T10:50:00Z",
                "ended": None,
                "phase": "2",
            },
        ],
    )
    return state


def _mutated(mutate: Any) -> list[str]:
    state = copy.deepcopy(_valid_state())
    mutate(state)
    return schema3_problems(state)


def _row(state: dict[str, Any], kind: str) -> dict[str, Any]:
    return next(r for r in state["execution"] if r["kind"] == kind)


#: A value that is not a bounded token: a sentence, a command, a path, an
#: address. The record holds identifiers, never content, so a validator that
#: accepted one of these would let a secret or a command into a committed file.
FREE_TEXT = (
    "the reviewer asked for a second opinion",
    "rm -rf / --no-preserve-root",
    "dima@example.com",
    "/tmp/example-repo/backend/main.py",
    "a" * 200,
)


#: Every execution-row key that holds a bounded token or a vocabulary word.
FREE_TEXT_PLACES = (
    ("phase", "phase"),
    ("agent", "ref"),
    ("agent", "source"),
    ("abandoned", "stage"),
    ("abandoned", "tool"),
    ("human-wait", "reason"),
)


def test_no_execution_key_accepts_free_text() -> None:
    """The content allowlist: no key holds a sentence, a command,
    an address, a path, or an unbounded string, in any row of any kind."""
    accepted = [
        f"{kind}.{key} accepted {text!r}"
        for kind, key in FREE_TEXT_PLACES
        for text in FREE_TEXT
        if not _mutated(lambda s, k=kind, n=key, t=text: _row(s, k).update({n: t}))
    ]
    assert accepted == []


def test_usage_keys_reject_free_text() -> None:
    for key in ("provider", "requested_model", "served_model"):
        for text in FREE_TEXT:
            problems = _mutated(
                lambda s, k=key, t=text: _row(s, "agent")["usage"].update({k: t})
            )
            assert problems, f"usage.{key} accepted {text!r}"
    for key in ("model_api_seconds", *execution.USAGE_COUNTS):
        for text in FREE_TEXT:
            problems = _mutated(
                lambda s, k=key, t=text: _row(s, "agent")["usage"].update({k: t})
            )
            assert problems, f"usage.{key} accepted {text!r}"


def _first_scope_state(**overrides: Any) -> dict[str, Any]:
    """The record a first specification holds before its completion: no
    history yet, one open `specification` run."""
    state = _valid_state()
    state.update(
        stage="specification",
        history=[],
        decisions=[],
        execution=[
            {
                "seq": 1,
                "kind": "run",
                "stage": "specification",
                "tool": "claude-code",
                "started": "2026-08-18T09:00:00Z",
                "ended": None,
            }
        ],
    )
    state.update(overrides)
    return state


def test_empty_history_needs_exactly_that_open_scope_run() -> None:
    """The exception is the open run, not the empty list: without it, a lost
    first entry would validate."""
    assert schema3_problems(_first_scope_state()) == []

    no_run = _first_scope_state(execution=[])
    assert schema3_problems(no_run)

    other_stage = _first_scope_state()
    other_stage["execution"][0]["stage"] = "plan"
    assert schema3_problems(other_stage)

    finished_run = _first_scope_state()
    finished_run["execution"][0]["ended"] = "2026-08-18T09:30:00Z"
    assert schema3_problems(finished_run)


# --- the workspace's paths (.agents/skills/adlc/scripts/adlc/workspace.py) ----------------------------


@pytest.mark.skipif(not WORKSPACES, reason="no feature workspaces yet")
def test_every_workspace_declares_paths_that_are_really_there() -> None:
    """A declared document that only exists on one machine is not a record.

    `t4-make-check.log` was declared as retained evidence while `.gitignore`
    matched every `*.log`, so a new clone lost it. The production validator
    now owns that rule, along with the locations each document must sit at;
    this runs it over the repository's own workspaces.
    """
    offenders = [
        f"{path.parent.name}: {problem}"
        for path in WORKSPACES
        for problem in workspace.validate_workspace(
            REPO_ROOT, path.parent, _state(path)
        )
    ]
    assert offenders == []


def _workspace(root: Path, slug: str = "demo") -> dict[str, Any]:
    """One valid workspace on disk, with every file its state declares."""
    features = root / "docs" / "features" / slug
    features.mkdir(parents=True)
    for name in (
        "spec.md",
        "plan.md",
        "operator-note.md",
        "plan-review.md",
        "plan-security-review.md",
    ):
        (features / name).write_text("x\n", encoding="utf-8")
    state = _valid_state()
    state["slug"] = slug
    state["status"] = "active"
    state["documents"] = {
        "feature_spec": f"docs/features/{slug}/spec.md",
        "spec": "",
        "plan": f"docs/features/{slug}/plan.md",
        "operator_note": f"docs/features/{slug}/operator-note.md",
        "threat_model": "",
    }
    for entry in state["history"]:
        if entry.get("review"):
            entry["review"] = f"docs/features/{slug}/{entry['stage']}.md"
    (features / "adlc.yml").write_text(yaml.safe_dump(state), encoding="utf-8")
    return state


def test_duplicate_active_and_archived_locations_are_refused_before_lookup(
    tmp_path: Path,
) -> None:
    _workspace(tmp_path)
    archived = tmp_path / "docs" / "features" / "archive" / "demo"
    archived.mkdir(parents=True)

    with pytest.raises(ValueError):
        workspace.state_path(tmp_path, "demo")


@pytest.mark.parametrize("workflow", [
    {"reviews": "planned", "stops": "every-stop"},
    {"route": "plan-reviewed", "stops": "every-stop"},
])
def test_an_archived_workspace_is_read_only_to_the_state_writer(tmp_path: Path, workflow: dict[str, str]) -> None:
    """The record is valid, so only the archive guard can refuse the write."""
    dropped = _first_scope_state(
        status="closed",
        history=[
            {
                "seq": 1,
                "stage": "specification",
                **_AUDIT,
                "verdict": "dropped",
                "notes": "n",
            }
        ],
        execution=[],
        documents={"feature_spec": "docs/features/archive/demo/spec.md"},
    )
    dropped["workflow"] = workflow
    directory = tmp_path / "docs" / "features" / "archive" / "demo"
    directory.mkdir(parents=True)
    (directory / "spec.md").write_text("x\n", encoding="utf-8")
    (directory / "adlc.yml").write_text(yaml.safe_dump(dropped), encoding="utf-8")
    loaded = state.load(tmp_path, "demo")
    assert loaded.archived
    assert state.problems(loaded) == []

    before = {path.name: path.read_bytes() for path in directory.iterdir()}
    with pytest.raises(state.StateError):
        state.save(loaded)
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before


def test_a_declared_document_that_is_missing_is_refused(tmp_path: Path) -> None:
    state = _workspace(tmp_path)
    directory = tmp_path / "docs" / "features" / "demo"
    assert workspace.validate_workspace(tmp_path, directory, state) == []
    (directory / "plan.md").unlink()
    assert workspace.validate_workspace(tmp_path, directory, state)


def test_an_untracked_document_is_legal_and_an_ignored_one_is_not(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> None:
    """Tracked is not the rule; reachable from a new clone is.

    A file `git add` has not seen yet is ordinary work in progress. A file
    `.gitignore` matches never reaches the next clone, so the state file would
    point at nothing.
    """
    clone_repository(git_template, tmp_path)
    state = _workspace(tmp_path)
    directory = tmp_path / "docs" / "features" / "demo"
    assert workspace.validate_workspace(tmp_path, directory, state) == []

    (tmp_path / ".gitignore").write_text(
        "docs/features/demo/plan.md\n", encoding="utf-8"
    )
    assert workspace.validate_workspace(tmp_path, directory, state)


@pytest.mark.parametrize("bad_value", [0, -1, True, False, "1", 1.5, None])
def test_last_verification_seq_refuses_non_positive_or_non_int_values(
    bad_value: Any,
) -> None:
    """ADLC keep-list item 2: `last_verification_seq` accepts only positive
    integers (refusal proof: control with integer `1` passes cleanly)."""
    valid = _valid_state()
    valid["last_verification_seq"] = 1
    assert execution.problems(valid) == []

    invalid = copy.deepcopy(valid)
    invalid["last_verification_seq"] = bad_value
    assert execution.problems(invalid)


def test_prefixed_branch_persists_in_adlc_yml_and_resolves_workspace(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> None:
    """ADLC keep-list item 2: a feature started on a prefixed branch (`dima/demo`)
    persists `branch` in `adlc.yml` and resolves the workspace and feature branch
    without misaddressing records."""
    import subprocess

    from adlc import control, coordination

    clone_repository(git_template, tmp_path)

    def _git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout.strip()

    (tmp_path / "README.md").write_text("base\n", encoding="utf-8")
    _git("add", "README.md")
    _git("commit", "-qm", "base")
    _git("branch", "-M", "main")
    sha = _git("rev-parse", "HEAD")
    _git("update-ref", "refs/remotes/origin/main", sha)
    _git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    _git("switch", "-c", "dima/demo")

    assert (
        control.main(
            [
                "begin",
                "specification",
                "demo",
                "--title",
                "Demo feature",
                "--tool",
                "codex",
                "--unlinked",
            ],
            root=tmp_path,
        )
        == 0
    )

    ws = state.load(tmp_path, "demo")
    assert ws.state["branch"] == "dima/demo"
    assert state.problems(ws) == []
    assert workspace.feature_branch(tmp_path, "demo", ws.state) == "dima/demo"
    assert workspace.feature_branch(tmp_path, "demo") == "dima/demo"
    assert workspace.slug_for_branch(tmp_path, "dima/demo") == "demo"
    assert coordination._branch_slug(tmp_path) == "demo"


def test_repair_implement_schema_preserves_stage_and_refuses_invalid_values() -> None:
    """ADLC keep-list item 2 (AD-90): `repair: True` validates on `implement`
    rows and entries without overwriting `stage`, refuses `close` while a
    failed repair remains pending, and refuses non-boolean values or non-implement
    usage, with passing control records."""
    record = copy.deepcopy(_valid_state())
    record["stage"] = "plan"
    record["status"] = "active"
    record["workflow"] = {"reviews": "planned", "stops": "no-stops"}
    record["phases"] = [{"id": "ph1-work", "status": "required"}]
    record["decisions"] = []
    record["execution"] = []
    record["history"] = [
        {
            "seq": 1,
            "stage": "specification",
            "started": "2026-08-18T09:00:00Z",
            "finished": "2026-08-18T09:10:00Z",
            "tool": "codex",
            "model": "gpt-6.1-sol",
            "provider": "openai",
            "effort": "high",
            "base_commit": "abc1234",
            "verdict": "ready",
            "notes": "spec",
        },
        {
            "seq": 2,
            "stage": "plan",
            "started": "2026-08-18T09:10:00Z",
            "finished": "2026-08-18T09:20:00Z",
            "tool": "codex",
            "model": "gpt-6.1-sol",
            "provider": "openai",
            "effort": "high",
            "base_commit": "abc1234",
            "verdict": "done",
            "notes": "plan",
        },
        {
            "seq": 3,
            "stage": "implement",
            "repair": True,
            "tree": "a" * 40,
            "started": "2026-08-18T09:20:00Z",
            "finished": "2026-08-18T09:25:00Z",
            "tool": "claude-code",
            "model": "claude-sonnet-5-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": "abc1234",
            "verdict": "done",
            "notes": "post-acceptance repair after plan",
        },
    ]
    assert lifecycle.validate(record) == []

    # Open repair run row validates without `phases`, refuses non-boolean or non-implement.
    with_run = copy.deepcopy(record)
    with_run["execution"] = [
        {
            "seq": 4,
            "kind": "run",
            "started": "2026-08-18T09:30:00Z",
            "ended": None,
            "stage": "implement",
            "tool": "claude-code",
            "repair": True,
        }
    ]
    assert lifecycle.validate(with_run) == []

    for bad_repair in ("yes", 1, False):
        bad_row = copy.deepcopy(with_run)
        bad_row["execution"][0]["repair"] = bad_repair
        assert lifecycle.validate(bad_row)

        bad_entry = copy.deepcopy(record)
        bad_entry["history"][-1]["repair"] = bad_repair
        assert lifecycle.validate(bad_entry)

    non_impl_row = copy.deepcopy(with_run)
    non_impl_row["execution"][0]["stage"] = "plan"
    assert lifecycle.validate(non_impl_row)

    non_impl_entry = copy.deepcopy(record)
    non_impl_entry["history"][1]["repair"] = True
    assert lifecycle.validate(non_impl_entry)

    repair_with_phases = copy.deepcopy(record)
    repair_with_phases["history"][-1]["phases"] = ["ph1-work"]
    assert lifecycle.validate(repair_with_phases)

    # Refusal + control proof: close refuses while a failed repair is pending;
    # completing the repair with done and closing code-review passes.
    closed_pending = copy.deepcopy(record)
    closed_pending["risk"] = "low"
    closed_pending["stage"] = "close"
    closed_pending["status"] = "closed"
    closed_pending["history"] = [
        record["history"][0],
        record["history"][1],
        {
            "seq": 3,
            "stage": "plan-review",
            "started": "2026-08-18T09:20:00Z",
            "finished": "2026-08-18T09:22:00Z",
            "tool": "claude-code",
            "model": "claude-opus-5-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": "abc1234",
            "verdict": "approve",
            "notes": "ok",
            "review": "docs/features/demo/plan-review.md",
            "findings": [],
            "simplicity": "pass",
        },
        {
            "seq": 4,
            "stage": "implement",
            "phases": ["ph1-work"],
            "started": "2026-08-18T09:22:00Z",
            "finished": "2026-08-18T09:25:00Z",
            "tool": "claude-code",
            "model": "claude-sonnet-5-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": "abc1234",
            "verdict": "done",
            "notes": "implemented",
        },
        {
            "seq": 5,
            "stage": "implement",
            "repair": True,
            "tree": "b" * 40,
            "started": "2026-08-18T09:26:00Z",
            "finished": "2026-08-18T09:28:00Z",
            "tool": "claude-code",
            "model": "claude-sonnet-5-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": "abc1234",
            "verdict": "failed",
            "notes": "repair failed",
        },
        {
            "seq": 6,
            "stage": "close",
            "started": "2026-08-18T09:30:00Z",
            "finished": "2026-08-18T09:32:00Z",
            "tool": "claude-code",
            "model": "claude-sonnet-5-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": "abc1234",
            "verdict": "closed",
            "notes": "closed",
        },
    ]
    assert lifecycle.validate(closed_pending)

    closed_repaired = copy.deepcopy(closed_pending)
    closed_repaired["history"].pop()
    closed_repaired["history"].extend(
        [
            {
                "seq": 6,
                "stage": "implement",
                "repair": True,
                "tree": "c" * 40,
                "started": "2026-08-18T09:30:00Z",
                "finished": "2026-08-18T09:32:00Z",
                "tool": "claude-code",
                "model": "claude-sonnet-5-5",
                "provider": "anthropic",
                "effort": "high",
                "base_commit": "abc1234",
                "verdict": "done",
                "notes": "repair done",
            },
            {
                "seq": 7,
                "stage": "code-review",
                "phases": ["ph1-work"],
                "started": "2026-08-18T09:33:00Z",
                "finished": "2026-08-18T09:35:00Z",
                "tool": "codex",
                "model": "gpt-6.1-sol",
                "provider": "openai",
                "effort": "high",
                "base_commit": "abc1234",
                "verdict": "ship",
                "notes": "reviewed",
                "review": "docs/features/demo/code-review.md",
                "findings": [],
                "simplicity": "pass",
            },
            {
                "seq": 8,
                "stage": "close",
                "started": "2026-08-18T09:36:00Z",
                "finished": "2026-08-18T09:38:00Z",
                "tool": "claude-code",
                "model": "claude-sonnet-5-5",
                "provider": "anthropic",
                "effort": "high",
                "base_commit": "abc1234",
                "verdict": "closed",
                "notes": "closed",
            },
        ]
    )
    assert lifecycle.validate(closed_repaired) == []
