"""The archive command moves one terminal record or changes nothing.

Each test uses a disposable Git repository.  This makes the committed-corpus
precondition real without letting a refusal or rollback touch this checkout's
live ADLC workspace.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from adlc import archive, kpi, lead, lifecycle, resources, state, timeline, workspace
from adlc.state import StateError

AUDIT = {
    "started": "2026-08-18T09:00:00Z",
    "finished": "2026-08-18T10:00:00Z",
    "tool": "codex",
    "model": "gpt-6-astra",
    "provider": "openai",
    "effort": "ultra",
    "base_commit": "abc1234",
}


@pytest.fixture
def repo(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> Path:
    (tmp_path / "docs" / "features").mkdir(parents=True)
    (tmp_path / "AGENTS.md").write_text("agent guide\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("repository\n", encoding="utf-8")
    clone_repository(git_template, tmp_path)
    return tmp_path


def _commit(root: Path) -> None:
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], cwd=root, check=True)


def _write_frozen(root: Path, slug: str) -> Path:
    directory = root / "docs" / "features" / slug
    directory.mkdir(parents=True)
    record: dict[str, Any] = {
        "slug": slug,
        "stage": "T8",
        "status": "closed",
        "created": "2026-08-01",
        "documents": {"plan": f"docs/features/{slug}/plan.md"},
        "schema": 2,
    }
    (directory / "adlc.yml").write_text(
        yaml.safe_dump(record, sort_keys=False), encoding="utf-8"
    )
    (directory / "plan.md").write_text("# Plan\n", encoding="utf-8")
    (directory / "timeline.md").write_text(
        f"Frozen from `docs/features/{slug}/adlc.yml`.\n", encoding="utf-8"
    )
    return directory


def _schema3(slug: str) -> dict[str, Any]:
    record: dict[str, Any] = yaml.safe_load(
        resources.read_reference("state-template.yml")
    )
    history = [
        {"seq": 1, "stage": "specification", **AUDIT, "verdict": "specified"},
        {"seq": 2, "stage": "close", **AUDIT, "verdict": "closed"},
    ]
    for entry in history:
        entry["notes"] = "n"
    record.update(
        slug=slug,
        title="Demo",
        risk="low",
        stage="close",
        status="closed",
        workflow={"reviews": "reviewed", "stops": "every-stop"},
        created="2026-08-18T08:00:00Z",
        updated="2026-08-18T11:00:00Z",
        base_commit="abc1234",
        documents={"feature_spec": f"docs/features/{slug}/spec.md"},
        history=history,
        decisions=[],
        open_questions=[],
        execution=[],
    )
    assert lifecycle.validate(record) == []
    return record


def _write_schema3(root: Path, slug: str) -> Path:
    directory = root / "docs" / "features" / slug
    directory.mkdir(parents=True)
    record = _schema3(slug)
    (directory / "adlc.yml").write_text(state.dumps(record), encoding="utf-8")
    (directory / "spec.md").write_text("# Scope\n", encoding="utf-8")
    (directory / "timeline.md").write_text(
        timeline.render(record, f"docs/features/{slug}/adlc.yml"), encoding="utf-8"
    )
    return directory


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and ".git" not in path.parts
    }


def test_archive_keeps_post_close_review_without_the_original_lead(repo: Path) -> None:
    source = _write_schema3(repo, "demo")
    _commit(repo)
    ws = state.load(repo, "demo")
    selection = {key: AUDIT[key] for key in ("tool", "model", "effort")}
    owner = {**selection, "provider": "openai", "id": "author", "session_digest": "a" * 16}
    ws.state.update(
        execution_mode="lead",
        lead={
            "selection": selection,
            "owner": owner,
            "sessions": [{**owner, "run_seqs": [], "phase_ids": []}],
            "children": [],
        },
    )
    report = source / "code-review.md"
    report.write_text("# Code review\n", encoding="utf-8")
    ws.state["history"].append(
        {
            **AUDIT,
            "seq": 3,
            "stage": "code-review",
            "phases": ["1"],
            "verdict": "ship",
            "notes": "Reviewed after close.",
            "review": report.relative_to(repo).as_posix(),
            "findings": [],
        }
    )
    ws.state["lead"]["checkpoint"] = lead.pending(ws)
    ws.path.write_text(state.dumps(ws.state), encoding="utf-8")
    _commit(repo)

    archive.run(repo, ["demo"], emit=lambda _: None)

    moved = yaml.safe_load((source.parent / "archive/demo/adlc.yml").read_text())
    assert moved["lead"] == ws.state["lead"]
    review = moved["history"][-1]
    assert review["verdict"] == "ship"
    assert review["review"] == "docs/features/archive/demo/code-review.md"


def test_archive_preserves_the_review_excerpt_while_moving_its_report(repo: Path) -> None:
    source = _write_frozen(repo, "demo")
    path = source / "adlc.yml"
    record = yaml.safe_load(path.read_text())
    report = "docs/features/demo/plan.md"
    excerpt = f"See {report} for the original decision."
    record["history"] = [{"finding_records": [{"excerpt": excerpt}]}]
    path.write_text(state.dumps(record))
    _commit(repo)

    archive.run(repo, ["demo"], emit=lambda _: None)

    moved = yaml.safe_load((source.parent / "archive/demo/adlc.yml").read_text())
    assert moved["documents"]["plan"] == "docs/features/archive/demo/plan.md"
    assert moved["history"] == record["history"]


def test_archive_keeps_counts_recorded_on_another_machine(repo: Path) -> None:
    source = _write_schema3(repo, "demo")
    record = state.load(repo, "demo").state
    inputs = kpi.collect(repo, record, source, verification_runs=[{"seq": 1}])
    before = timeline.render(record, "docs/features/demo/adlc.yml", inputs)
    (source / "timeline.md").write_text(before)
    _commit(repo)

    archive.run(repo, ["demo"], emit=lambda _: None)

    after = (source.parent / "archive/demo/timeline.md").read_text()
    assert after == before.replace("docs/features/demo/", "docs/features/archive/demo/")


def test_archiving_preserves_verification_counts_and_cleans_local(
    repo: Path,
) -> None:
    """ADLC keep-list item 2: archiving a terminal workspace with local
    verification storage preserves verification counts in moved `timeline.md`,
    keeps local storage intact on rollback, deletes local storage only after
    commit succeeds, and cleans leftover local storage on an already-archived
    rerun."""
    source = _write_schema3(repo, "demo")
    record = yaml.safe_load((source / "adlc.yml").read_text(encoding="utf-8"))
    evidence = "runs:\n  - seq: 1\n  - seq: 2\n    reused_from: 1\n"
    local = workspace.verification_path(repo, "demo")
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(evidence, encoding="utf-8")
    before = timeline.render(
        record, "docs/features/demo/adlc.yml", kpi.collect(repo, record, source)
    )
    (source / "timeline.md").write_text(before, encoding="utf-8")
    _commit(repo)

    # Rollback on write failure restores the tree and leaves local storage intact.
    before_tree = _snapshot(repo)
    with pytest.raises(StateError):
        archive.run(repo, ["demo"], inject_failure="writes", emit=lambda _line: None)
    assert _snapshot(repo) == before_tree
    assert local.is_file() and local.read_text(encoding="utf-8") == evidence

    # Successful archive preserves timeline counts and deletes local storage
    # after commit succeeds.
    archive.run(repo, ["demo"], emit=lambda _line: None)

    destination = repo / "docs" / "features" / "archive" / "demo"
    after = (destination / "timeline.md").read_text(encoding="utf-8")
    assert after == before.replace("docs/features/demo/", "docs/features/archive/demo/")
    assert not source.exists()
    assert not local.exists()

    # Already-archived rerun deletes any leftover local verification file.
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(evidence, encoding="utf-8")
    archive.run(repo, ["demo"], emit=lambda _line: None)
    assert not local.exists()


def test_an_open_schema3_interval_is_refused(repo: Path) -> None:
    """The record is otherwise terminal (closed, with a final close), so the
    open execution interval is the only reason for the refusal."""
    directory = _write_schema3(repo, "demo")
    record = yaml.safe_load((directory / "adlc.yml").read_text(encoding="utf-8"))
    record["execution"] = [
        {
            "seq": 3,
            "kind": "run",
            "stage": "specification",
            "tool": "codex",
            "started": "2026-08-18T12:00:00Z",
            "ended": None,
        }
    ]
    (directory / "adlc.yml").write_text(state.dumps(record), encoding="utf-8")
    _commit(repo)
    before = _snapshot(repo)

    with pytest.raises(StateError):
        archive.run(repo, ["demo"], emit=lambda _line: None)

    assert _snapshot(repo) == before


def test_an_existing_incomplete_destination_is_never_overwritten(repo: Path) -> None:
    destination = repo / "docs" / "features" / "archive" / "demo"
    destination.mkdir(parents=True)
    (destination / "adlc.yml").write_text("schema: 2\nstatus: active\n")
    _commit(repo)
    before = _snapshot(repo)

    with pytest.raises(StateError):
        archive.run(repo, ["demo"], emit=lambda _line: None)

    assert _snapshot(repo) == before


def test_a_dirty_target_is_refused_but_the_invoking_workspace_may_be_dirty(
    repo: Path,
) -> None:
    _write_frozen(repo, "demo")
    current = repo / "docs" / "features" / "current"
    current.mkdir()
    current_record = {
        "schema": 4,
        "slug": "current",
        "execution": [
            {
                "kind": "run",
                "stage": "implement",
                "started": "2026-08-18T12:00:00Z",
                "ended": None,
            }
        ],
    }
    (current / "adlc.yml").write_text(yaml.safe_dump(current_record))
    _commit(repo)
    (current / "adlc.yml").write_text(
        yaml.safe_dump({**current_record, "updated": "dirty"}), encoding="utf-8"
    )

    archive.run(repo, ["demo"], emit=lambda _line: None)
    assert (repo / "docs" / "features" / "archive" / "demo").is_dir()

    _commit(repo)
    target = _write_frozen(repo, "dirty")
    _commit(repo)
    (target / "plan.md").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(StateError):
        archive.run(repo, ["dirty"], emit=lambda _line: None)
    assert (target / "plan.md").read_text(encoding="utf-8") == "dirty\n"
    assert not (repo / "docs" / "features" / "archive" / "dirty").exists()


def test_a_deleted_citing_file_is_refused_as_dirty(repo: Path) -> None:
    _write_frozen(repo, "demo")
    citing = repo / "README.md"
    citing.write_text("See docs/features/demo/plan.md\n", encoding="utf-8")
    _commit(repo)
    citing.unlink()

    with pytest.raises(StateError):
        archive.run(repo, ["demo"], emit=lambda _line: None)
    assert not citing.exists()
    assert (repo / "docs" / "features" / "demo").is_dir()
    assert not (repo / "docs" / "features" / "archive" / "demo").exists()


def test_an_injected_failure_restores_every_original_byte(repo: Path) -> None:
    _write_frozen(repo, "demo")
    (repo / "README.md").write_text("docs/features/demo/plan.md\n", encoding="utf-8")
    _commit(repo)
    before = _snapshot(repo)

    with pytest.raises(StateError):
        archive.run(
            repo,
            ["demo"],
            emit=lambda _line: None,
            inject_failure="writes",
        )

    assert _snapshot(repo) == before
    assert not (repo / "docs" / "features" / "archive").exists()


def test_the_archive_commits_what_it_moved_and_nothing_else(repo: Path) -> None:
    """The moved record reaches a commit of its own: the operator only pushes.
    Unrelated work, staged or not, stays as it was."""
    _write_frozen(repo, "demo")
    _commit(repo)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True)
    (repo / "README.md").write_text("unrelated edit\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("staged edit\n", encoding="utf-8")
    subprocess.run(["git", "add", "AGENTS.md"], cwd=repo, check=True)

    archive.run(repo, ["demo"], emit=lambda _line: None)

    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert status == ["M  AGENTS.md", " M README.md"]
    committed = subprocess.check_output(
        ["git", "diff", "--name-only", base.strip(), "HEAD"], cwd=repo, text=True
    ).split()
    assert committed
    assert all(path.startswith("docs/features/") for path in committed)


def test_archive_keeps_an_operator_written_timeline(repo: Path) -> None:
    directory = _write_schema3(repo, "demo")
    report = directory / "timeline.md"
    report.write_text("operator text\n", encoding="utf-8")
    _commit(repo)
    before = _snapshot(repo)

    with pytest.raises(StateError):
        archive.run(repo, ["demo"], emit=lambda _line: None)

    assert _snapshot(repo) == before
    assert report.read_text(encoding="utf-8") == "operator text\n"


def test_archiving_preserves_the_hashed_acceptance_snapshot(repo: Path) -> None:
    source = _write_frozen(repo, "demo")
    record = yaml.safe_load((source / "adlc.yml").read_text())
    trial = {
        "revision": "abc",
        "parts": [
            {
                "id": "P1",
                "evidence": "def",
                "dependencies": {"docs/features/demo/plan.md": "123"},
            }
        ],
    }
    record["history"] = [{"trial": trial}]
    (source / "adlc.yml").write_text(yaml.safe_dump(record, sort_keys=False))
    _commit(repo)
    archive.run(repo, ["demo"], emit=lambda _line: None)
    moved = yaml.safe_load((repo / "docs/features/archive/demo/adlc.yml").read_text())
    assert moved["history"][0]["trial"] == trial
    assert moved["documents"]["plan"] == "docs/features/archive/demo/plan.md"
