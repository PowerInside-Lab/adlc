"""`./adlc` keeps a credential out of the record and Linear, keeps the record
and the operator's files whole, and keeps the operator's approvals.

LT-1043 kept only the tests that protect an item of its keep list. Every test
here drives a throwaway repository, so the assertions are about the commands
and never about this repository's own live workspace. `test_adlc_acceptance.py`
and `test_adlc_spending.py` import the fixtures and helpers below.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from _coordination_double import _current_review_fixture
from _orca_double import Fake, _error

from adlc import (
    affected,
    chooser,
    control,
    documents,
    install,
    lifecycle,
    merge,
    policy,
    stage_selection,
    state,
    verify,
    workflow_rules,
    workspace,
)
from adlc.orca_cli import Orca
from adlc.state import StateError

AUDIT = {
    "--tool": "claude-code",
    "--model": "claude-opus-5-5",
    "--provider": "anthropic",
    "--effort": "max",
}
AUDIT_ARGUMENTS = [item for pair in AUDIT.items() for item in pair]
#: Read at import, before the `repo` fixture replaces it.
_REAL_DERIVATION = verify.derive_change_selection


@pytest.fixture(scope="session")
def measured_git_reads(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[str, list[str]]:
    """What the two git-backed reads answer for a fixture repository.

    They are this module's runtime. `state.head` shells out to `git rev-parse
    HEAD` on every create and every completion, and `workspace._ignored_problems`
    shells out to `git check-ignore` on every save, validate, and status: 558
    processes across the module, 73 of its 104 seconds. Every one of them asks
    git a question the fixture has already settled, because a repository with no
    commit has no HEAD and one with no `.gitignore` ignores nothing.

    So `repo` answers them directly. This fixture is what keeps that honest: it
    runs both helpers for real, once, against a repository built the same way,
    and the stub then returns what they actually said rather than what a test
    author assumed they would say. The git-backed behaviour has its own tests —
    `test_adlc_verify.py` for the dirty and rename reads, and
    `test_adlc_workspace_state.py` for `check-ignore`.
    """
    root = tmp_path_factory.mktemp("measured-git-reads")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return state.head(root), workspace._ignored_problems(
        root, ["docs/features/demo/plan.md"]
    )


@pytest.fixture
def repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    measured_git_reads: tuple[str, list[str]],
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> Path:
    """A repository with the skill references the commands read, and nothing else."""
    head, ignored = measured_git_reads
    assert head == "unknown", "a commit-less repository has no HEAD"
    assert ignored == [], "a repository with no .gitignore ignores nothing"
    monkeypatch.setattr(state, "head", lambda root: head)
    # Acceptance tree reads have separate real-Git coverage.
    monkeypatch.setattr(affected, "tree_hash", lambda root, slug: "a" * 40)
    # The implement finish check diffs the merge base with the default branch
    # and that tree, which this repository cannot; `test_adlc_case_results.py`
    # runs it in real ones.
    monkeypatch.setattr(affected, "selection_base", lambda root, target=None, **kwargs: "b" * 40)
    monkeypatch.setattr(workspace, "selected_branch_name", lambda root, feature=None, **kwargs: "main")
    monkeypatch.setattr(
        verify,
        "derive_change_selection",
        lambda root, head, tree: verify.ChangeSelection(
            "empty", reason="the fixture repository has no commit"
        ),
    )
    monkeypatch.setattr(workspace, "_ignored_problems", lambda root, declared: ignored)
    # Branch preparation is real git against a repository with commits and a
    # default-branch pointer; this fixture has neither, and `test_adlc_startup.py`
    # exercises the helper on a repository that does.
    monkeypatch.setattr(
        workspace,
        "prepare_branch",
        lambda root, slug, workspace_exists, base_recorded, recorded_branch="", base_branch="": [],
    )
    (tmp_path / "docs" / "features").mkdir(parents=True)
    # A Codex worker launch loads this file from the checkout.
    worker_hooks = Path(".codex/adlc-worker.hooks.json")
    (tmp_path / worker_hooks).parent.mkdir()
    (tmp_path / worker_hooks).write_text(
        json.dumps(install._default_codex_worker_hooks(), indent=2) + "\n",
        encoding="utf-8",
    )
    clone_repository(git_template, tmp_path)
    return tmp_path


def run(root: Path, *argv: str) -> int:
    if argv and argv[0] == "begin" and "--title" not in argv:
        existing = workspace.state_path(root, argv[2])
        record = yaml.safe_load(existing.read_text()) if existing.is_file() else {}
        if not record.get("title"):
            argv = (*argv, "--title", "Demo feature")
    return control.main(list(argv), root=root)


def read(root: Path, slug: str = "demo") -> dict[str, Any]:
    path = workspace.state_path(root, slug)
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def rows(root: Path, kind: str, slug: str = "demo") -> list[dict[str, Any]]:
    return [r for r in read(root, slug)["execution"] if r["kind"] == kind]


FIRST_ISSUE = "https://linear.app/acme/issue/ENG-12/demo"


def open_scope(
    root: Path, slug: str = "demo", *extra: str, stops_entry: str = "every-stop"
) -> None:
    """A first stage says how it relates to Linear; the helper's default is
    an unlinked feature, which is ordinary ADLC and makes no Orca call.

    The chooser answers nothing in this suite, so the calculation gives every
    new feature `start-and-end`; the helper names `every-stop`, the entry
    whose approvals most tests exercise, as the operator would with
    `./adlc workflow`. `stops_entry=""` keeps the calculated entry."""
    if "--unlinked" not in extra:
        extra = ("--unlinked", *extra)
    if "--title" not in extra:
        extra = ("--title", "Demo feature", *extra)
    approve_owed(root)
    assert run(root, "begin", "specification", slug, *AUDIT_ARGUMENTS, *extra) == 0
    if stops_entry and read(root, slug)["workflow"]["stops"] != stops_entry:
        assert run(root, "workflow", slug, "--stops", stops_entry) == 0
    write_spec(root, slug)


def answer_direction_check(root: Path, slug: str = "demo") -> None:
    """The direction check's one answer, as the specification author records it."""
    assert (
        run(
            root,
            "decide",
            slug,
            "--question",
            "direction check: is the boundary as restated?",
            "--decision",
            "yes, as restated",
            "--by",
            "user",
            "--class",
            "product",
        )
        == 0
    )


def confirm_scope(root: Path, slug: str = "demo") -> None:
    """The operator's one confirmation, when the completion owes it, after
    the direction check it owes."""
    record = read(root, slug)
    if control.confirmation_unanswered(record):
        if control.direction_check_owed(record):
            answer_direction_check(root, slug)
        assert run(root, "confirm", slug) == 0


def approve_owed(root: Path, slug: str = "demo") -> None:
    """The operator's `go` on the approval that the latest completion owes,
    as its presenting worker records it before the next stage begins."""
    if workspace.state_path(root, slug).is_file() and control.approval_owed(
        read(root, slug)
    ):
        assert run(root, "approve", slug, "--answer", "go") == 0


#: The two route answers "yes" and "yes", each naming its thing.
YES_YES = (
    "### Route answers\n\n"
    "**Changes a rule of the product: yes — a rule.**\n"
    "**Contains a design decision: yes — a design.**\n"
)


def write_spec(root: Path, slug: str = "demo") -> None:
    """The specification's document at its allocated path, as the stage
    writes it: the finish classifies the feature from that text and refuses
    without it."""
    spec = root / "docs" / "features" / slug / "spec.md"
    if not spec.exists():
        spec.write_text(
            "# Spec\n\nThe feature.\n\n" + YES_YES + "\n## Done when\n\n- It works.\n",
            encoding="utf-8",
        )


def complete_scope(
    root: Path,
    slug: str = "demo",
    *extra: str,
    confirmed: bool = True,
    answer_check: bool = True,
) -> None:
    """The specification's completion: its direction check's answer unless
    `answer_check` is False, the finish, and the operator's confirmation,
    when the completion opened one, unless `confirmed` is False."""
    write_spec(root, slug)
    if answer_check:
        answer_direction_check(root, slug)
    assert (
        run(
            root,
            "finish",
            slug,
            "--verdict",
            "specified",
            "--notes",
            "Scoped the feature.",
            "--risk",
            "low",
            *AUDIT_ARGUMENTS,
            *extra,
        )
        == 0
    )
    if confirmed:
        confirm_scope(root, slug)


# --- next, validate, and the one writer ------------------------------------


def test_the_writer_refuses_an_invalid_state_and_leaves_the_file_alone(
    repo: Path,
) -> None:
    open_scope(repo)
    path = repo / "docs" / "features" / "demo" / "adlc.yml"
    before = path.read_text(encoding="utf-8")
    ws = state.load(repo, "demo")
    ws.state["risk"] = "enormous"
    with pytest.raises(StateError):
        state.save(ws)
    assert path.read_text(encoding="utf-8") == before


def _with_open_review(root: Path, slug: str = "demo") -> str:
    """Give the workspace one review with an undecided finding.

    A review entry cannot be written by a command yet — `ph5-artifact-phase-
    validation` owns every review completion — so the record is seeded directly
    and the commands then run against it.
    """
    path = root / "docs" / "features" / slug / "adlc.yml"
    parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
    review = f"docs/features/{slug}/plan-review.md"
    (root / review).write_text(
        "# plan-review\n\n## Verdict\n\n**Reject.**\n\n"
        "## Simplicity result\n\nNothing to remove.\n\n"
        "### F1 — Blocking — one finding\n\nBody.\n\n"
        "- Proposed decision: fix now.\n",
        encoding="utf-8",
    )
    parsed["history"].append(
        {
            "seq": state.next_seq(parsed),
            "stage": "plan-review",
            "started": parsed["created"],
            "finished": parsed["updated"],
            "tool": "codex",
            "model": "gpt-6-astra",
            "provider": "openai",
            "effort": "ultra",
            "base_commit": "abc1234",
            "verdict": "reject",
            "notes": "One finding.",
            "review": review,
            "findings": ["F1"],
        }
    )
    parsed["stage"] = "plan-review"
    path.write_text(state.dumps(parsed), encoding="utf-8")
    return review


# --- the Linear issue through Orca (the fake `orca` executable) --------------------

ISSUE = {
    "identifier": "ENG-12",
    "url": FIRST_ISSUE,
    "state": {"name": "Backlog", "type": "backlog"},
    "team": {"key": "ENG"},
}


@pytest.fixture
def orca_fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    """The fake `orca`, installed as the client every Linear command uses."""
    directory = tmp_path.parent / f"{tmp_path.name}-orca"
    directory.mkdir()
    fake = Fake(directory, monkeypatch)
    orca = Orca(fake.executable)
    monkeypatch.setattr(control.linear, "client", lambda: orca)
    return fake


def _begin_linked(root: Path, *extra: str) -> int:
    return run(root, "begin", "specification", "demo", *AUDIT_ARGUMENTS, *extra)


def test_a_credential_shaped_description_is_refused_before_the_create(
    repo: Path, orca_fake: Fake
) -> None:
    orca_fake.play(
        _error("linear", "issue", "--current", code="linear_no_linked_issue")
    )
    assert (
        _begin_linked(
            repo,
            "--title",
            "Demo",
            "--description",
            "token lin_api_ABCDEFGHIJKLMNOPQRSTUVWX",
        )
        == 1
    )
    assert [call[:2] for call in orca_fake.calls()] == [["linear", "issue"]]
    assert orca_fake.bodies() == []


def test_a_credential_shaped_completion_summary_is_refused_before_any_call(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The summary is the completion comment's text, so the check runs before
    the merge completion, which posts it to Linear."""
    completed: list[str] = []

    def complete(ws: Any, *, summary: str) -> list[str]:
        completed.append(summary)
        return []

    monkeypatch.setattr(merge, "complete", complete)
    open_scope(repo)
    summary = "shipped; lin_api_ABCDEFGHIJKLMNOPQRSTUVWX"
    assert run(repo, "task", "merged", "demo", "--summary", summary) == 1
    assert completed == []


def _linked_scope(repo: Path) -> None:
    """An open feature whose record names the fixture's issue."""
    open_scope(repo)
    path = repo / "docs" / "features" / "demo" / "adlc.yml"
    parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
    parsed["task"] = FIRST_ISSUE
    path.write_text(state.dumps(parsed), encoding="utf-8")


def _follow_up(repo: Path, title: str, body: str) -> int:
    (repo / "body.md").write_text(body, encoding="utf-8")
    return run(
        repo,
        "task",
        "follow-up",
        "demo",
        "--title",
        title,
        "--body-file",
        str(repo / "body.md"),
        "--priority",
        "medium",
        "--area",
        "Backend",
        "--kind",
        "Bug",
    )


@pytest.mark.parametrize("field", ["title", "body"])
def test_a_credential_shaped_follow_up_is_refused_before_any_call(
    repo: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    """The title and the body become a Linear issue's text, so each is
    checked before any Orca call."""

    def no_call() -> None:
        raise AssertionError("a refused follow-up reached Orca")

    monkeypatch.setattr(control.linear, "client", no_call)
    _linked_scope(repo)
    secret = "token lin_api_ABCDEFGHIJKLMNOPQRSTUVWX"
    title, body = (secret, "The request.") if field == "title" else ("t", secret)
    assert _follow_up(repo, title, body) == 1


# --- a feature folder made before the first begin ----------------------------------


def _feature_folder(repo: Path, **files: str) -> Path:
    """`docs/features/demo/` as the operator makes it on main: a brief and
    other ordinary files, no record."""
    directory = repo / "docs" / "features" / "demo"
    for name, text in {"brief.md": "# Brief\n\nThe request.\n", **files}.items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return directory


def _contents(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def test_an_adopted_folder_keeps_every_ordinary_file(repo: Path) -> None:
    directory = _feature_folder(repo, **{"notes/sketch.md": "A sketch.\n"})
    before = _contents(directory)
    open_scope(repo)
    after = _contents(directory)
    assert {name: after[name] for name in before} == before


# --- document-bearing and review completions -------------------------------------


_PLAN = """# Plan

## ph1-first-thing — Do the first thing

Estimate: 30 min

### Requirement protected

Text.

### Scope

Text.

### Files

Text.

### Migrations

None.

### Tests and automated checks

Text.

### Definition of done

Text.

### Rollback

Text.

### Wire, acceptance, console, and security impact

Text.
"""


def _write(root: Path, relative: str, text: str) -> str:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_current_review_fixture(root, relative, text), encoding="utf-8")
    return relative


def _through_plan(repo: Path, plan: str = _PLAN) -> None:
    open_scope(repo)
    complete_scope(repo)
    _write(repo, "docs/features/demo/plan.md", plan)
    approve_owed(repo)
    assert run(repo, "begin", "plan", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "drafted",
            "--notes",
            "One phase.",
            "--document",
            "plan=docs/features/demo/plan.md",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )


_REVIEW_WITHOUT_FINDINGS = (
    "# review\n\n## Verdict\n\n**Approve.**\n\n"
    "## Simplicity result\n\nResult: pass\n\n"
    "Clear checks: necessity, safeguards, duplication, written rules — none.\n"
    "Nothing to remove.\n"
)


def _reviewed_plan(repo: Path) -> None:
    """Scope, plan, and a plan review with nothing to resolve: the state from
    which `implement` may begin."""
    _through_plan(repo)
    _write(repo, "docs/features/demo/plan-review.md", _REVIEW_WITHOUT_FINDINGS)
    approve_owed(repo)
    assert run(repo, "begin", "plan-review", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "approve",
            "--notes",
            "Clean.",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )


_PLAN_TWO = _PLAN + _PLAN.replace("# Plan\n\n", "").replace(
    "ph1-first-thing — Do the first thing", "ph2-second-thing — Do the second thing"
)


def _implemented(repo: Path, *phases: str, plan: str = _PLAN) -> None:
    """Scope, plan, plan review, and one implement run covering `phases`."""
    open_scope(repo)
    complete_scope(repo)
    _write(repo, "docs/features/demo/plan.md", plan)
    approve_owed(repo)
    assert run(repo, "begin", "plan", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "drafted",
            "--notes",
            "Planned.",
            "--document",
            "plan=docs/features/demo/plan.md",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )
    _write(repo, "docs/features/demo/plan-review.md", _REVIEW_WITHOUT_FINDINGS)
    approve_owed(repo)
    assert run(repo, "begin", "plan-review", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "approve",
            "--notes",
            "Clean.",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )
    approve_owed(repo)
    assert run(repo, "begin", "implement", "demo", *AUDIT_ARGUMENTS) == 0
    for phase in phases or ("ph1-first-thing",):
        assert run(repo, "phase", "start", "demo", phase) == 0
        assert run(repo, "phase", "end", "demo", phase) == 0
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "done",
            "--notes",
            "Built.",
            "--phases",
            ",".join(phases or ("ph1-first-thing",)),
            *AUDIT_ARGUMENTS,
        )
        == 0
    )


def _code_reviewed(repo: Path, report: str = _REVIEW_WITHOUT_FINDINGS) -> None:
    """`_implemented` plus a code review of its one phase, through `begin next`."""
    _implemented(repo)
    _write(repo, "docs/features/demo/code-review.md", report)
    approve_owed(repo)
    assert run(repo, "begin", "next", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "do not ship" if documents.read_findings(report) else "ship",
            "--notes",
            "Reviewed.",
            "--phases",
            "ph1-first-thing",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )


_ACCEPTED = (
    "# accept — demo\n\n## Trial\n\n"
    "| Part | What the feature promises | What the worker did and saw | What the operator inspects | Dependencies |\n"
    "| --- | --- | --- | --- | --- |\n"
    "| main-result | The feature works | The command showed the result | Inspect the result | * |\n\n## Findings\n\n"
    "## Verdict\n\naccepted.\n"
)


#: The operator's answer an accepted trial quotes; it is the code approval.
TRIAL_WORDS = ("--operator-words", "I tried it and it works.")


def _trial_answered(
    repo: Path,
    path: str = "docs/features/demo/accept.md",
    disposition: str = "accepted",
) -> None:
    """Record one simulated operator answer for this fixture's named part."""
    assert (
        run(
            repo,
            "wait",
            "open",
            "demo",
            "--kind",
            "human-wait",
            "--reason",
            "acceptance",
            "--part",
            "main-result",
            "--trial-report",
            path,
        )
        == 0
    )
    assert (
        run(
            repo,
            "wait",
            "close",
            "demo",
            "--kind",
            "human-wait",
            "--disposition",
            disposition,
            *TRIAL_WORDS,
        )
        == 0
    )


def _finish_accepted(repo: Path, path: str) -> int:
    _trial_answered(repo, path)
    return _finish(repo, "accepted", "--review", path)


def _accepted(repo: Path, path: str = "docs/features/demo/accept.md") -> None:
    """The operator's `accept`, derived by `begin next`, with no defect."""
    _write(repo, path, _ACCEPTED)
    approve_owed(repo)
    assert run(repo, "begin", "next", "demo", *AUDIT_ARGUMENTS) == 0
    assert [r["stage"] for r in rows(repo, "run")] == ["accept"]
    assert _finish_accepted(repo, path) == 0


def _unchanged_after(repo: Path, *argv: str) -> str:
    """Run a command that must refuse, and prove it wrote nothing."""
    path = repo / "docs" / "features" / "demo" / "adlc.yml"
    before = path.read_bytes()
    assert run(repo, *argv) == 1
    assert path.read_bytes() == before
    return before.decode("utf-8")


# --- persisted run targets and claims ---------------------------------------------


def _reviewed_plan_two(repo: Path) -> None:
    """Scope, a two-phase plan, and a plan review with no findings; nothing
    implemented."""
    open_scope(repo)
    complete_scope(repo)
    _write(repo, "docs/features/demo/plan.md", _PLAN_TWO)
    approve_owed(repo)
    assert run(repo, "begin", "plan", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "drafted",
            "--notes",
            "Planned.",
            "--document",
            "plan=docs/features/demo/plan.md",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )
    _write(repo, "docs/features/demo/plan-review.md", _REVIEW_WITHOUT_FINDINGS)
    approve_owed(repo)
    assert run(repo, "begin", "plan-review", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "approve",
            "--notes",
            "Clean.",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )


def _finish_implement(repo: Path, *phases: str, verdict: str = "done") -> int:
    return run(
        repo,
        "finish",
        "demo",
        "--verdict",
        verdict,
        "--notes",
        "Built.",
        "--phases",
        ",".join(phases),
        *AUDIT_ARGUMENTS,
    )


def test_only_a_done_implement_completion_requires_the_phase_test_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another verdict satisfies no obligation, so a worker still records a
    blocked phase; `done` of the last phase reads the test run, which an
    unknown tree never has."""
    _reviewed_plan_two(repo)
    approve_owed(repo)
    assert run(repo, "begin", "implement", "demo", *AUDIT_ARGUMENTS) == 0
    assert run(repo, "phase", "start", "demo", "ph2-second-thing") == 0
    assert run(repo, "phase", "end", "demo", "ph2-second-thing") == 0
    monkeypatch.setattr(affected, "tree_hash", lambda root, slug: "unknown")
    monkeypatch.setattr(verify, "derive_change_selection", _REAL_DERIVATION)

    assert _finish_implement(repo, "ph2-second-thing") == 1
    assert rows(repo, "run"), "the refused completion wrote nothing"
    assert not [e for e in read(repo)["history"] if e["stage"] == "implement"]

    assert _finish_implement(repo, "ph2-second-thing", verdict="blocked") == 0
    [entry] = [e for e in read(repo)["history"] if e["stage"] == "implement"]
    assert (entry["verdict"], entry["phases"]) == ("blocked", ["ph2-second-thing"])
    assert workflow_rules.coverage(read(repo)).implemented == ()


def _resolve_pass(repo: Path, *reviews: str) -> int:
    return run(
        repo,
        "resolve-pass",
        "demo",
        "--reviews",
        ",".join(reviews),
        "--outcome",
        "all-closed",
        "--summary",
        "Cancelled by decision.",
        *AUDIT_ARGUMENTS,
    )


def _finish(root: Path, verdict: str, *extra: str, **audit: str) -> int:
    arguments = {**AUDIT, **{f"--{k.replace('_', '-')}": v for k, v in audit.items()}}
    return run(
        root,
        "finish",
        "demo",
        "--verdict",
        verdict,
        "--notes",
        "n",
        *[item for pair in arguments.items() for item in pair],
        *extra,
    )


@pytest.mark.parametrize("repair", [False, True])
def test_ad597_finish_retains_launch_identity_and_selects_independent_critic(
    repo: Path, monkeypatch: pytest.MonkeyPatch, repair: bool
) -> None:
    """AD-597, keep-list 7: environment loss must not erase the producer."""
    _reviewed_plan(repo)
    approve_owed(repo)
    monkeypatch.setattr(stage_selection, "which", lambda command: command)
    with monkeypatch.context() as launch:
        launch.setenv("ADLC_LAUNCH_TOOL", "antigravity")
        launch.setenv("ADLC_LAUNCH_MODEL", "gemini-4-neon")
        launch.setenv("ADLC_LAUNCH_EFFORT", "high")
        assert (
            run(
                repo,
                "begin",
                "implement",
                "demo",
                "--tool",
                "antigravity",
                *(["--repair"] if repair else []),
            )
            == 0
        )
    opened = rows(repo, "run")[0]
    assert (opened["model"], opened["provider"], opened["effort"]) == (
        "gemini-4-neon",
        "google",
        "high",
    )
    phases = []
    if not repair:
        for action in ("start", "end"):
            assert run(repo, "phase", action, "demo", "ph1-first-thing") == 0
        phases = ["--phases", "ph1-first-thing"]
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--tool",
            "antigravity",
            "--verdict",
            "done",
            "--notes",
            "Identity retained.",
            *phases,
        )
        == 0
    )
    record = read(repo)
    entry = record["history"][-1]
    assert {key: entry[key] for key in ("model", "provider", "effort")} == {
        key: opened[key] for key in ("model", "provider", "effort")
    }
    assert not rows(repo, "run")
    table = policy.load(repo)
    selected = stage_selection.select_stage(table, record, "code-review")
    assert selected and table.provider_of(selected.tool, selected.model) != "google"


def test_ad597_resolve_retains_distinct_code_producer(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AD-597, keep-list 7: the resolve adds Google independently of OpenAI."""
    _code_reviewed(repo, _REVIEW_WITHOUT_FINDINGS + _FIXED_FINDING)
    ws = state.load(repo, "demo")
    implementation = next(e for e in ws.state["history"] if e["stage"] == "implement")
    implementation.update(
        tool="codex", model="gpt-6.1-sol", provider="openai", effort="high"
    )
    state.save(ws)
    approve_owed(repo)
    monkeypatch.setattr(stage_selection, "which", lambda command: command)
    with monkeypatch.context() as launch:
        launch.setenv("ADLC_LAUNCH_TOOL", "antigravity")
        launch.setenv("ADLC_LAUNCH_MODEL", "gemini-4-neon")
        launch.setenv("ADLC_LAUNCH_EFFORT", "high")
        assert run(repo, "begin", "resolve", "demo", "--tool", "antigravity") == 0
    opened = rows(repo, "run")[0]
    assert (
        run(
            repo,
            "resolve-pass",
            "demo",
            "--reviews",
            "docs/features/demo/code-review.md",
            "--outcome",
            "revised",
            "--summary",
            "Code repaired.",
            "--tool",
            "antigravity",
        )
        == 0
    )
    record = read(repo)
    result = record["history"][-1]["resolution"][-1]
    assert (result["model"], result["provider"], result["effort"]) == (
        opened["model"],
        "google",
        "high",
    )
    table = policy.load(repo)
    selected = stage_selection.select_stage(table, record, "code-review")
    assert selected and table.provider_of(selected.tool, selected.model) not in (
        "google",
        "openai",
    )


# --- one flow decision for every reader (ph3) --------------------------------------


def test_a_schema_three_record_is_frozen_history(repo: Path) -> None:
    """Validation and the rollup skip it; nothing converts or rewrites it.
    The feature archive holds committed records of this schema."""
    frozen = repo / "docs/features/old-feature/adlc.yml"
    frozen.parent.mkdir(parents=True)
    body = "schema: 3\nslug: old-feature\nresolve_timing: batch\nstatus: closed\n"
    frozen.write_text(body, encoding="utf-8")
    assert run(repo, "validate") == 0
    assert "old-feature" not in control.kpi_rollup(repo)
    assert run(repo, "status", "old-feature") == 1
    assert frozen.read_text(encoding="utf-8") == body


# --- the workflow calculation and the confirmation (cycle 2, ph2) ----------------------


def _judging(
    monkeypatch: pytest.MonkeyPatch,
    answers: dict[tuple[str, str], str],
) -> list[tuple[str, str]]:
    """The chooser answers each (judgment, subject) pair it is given and fails
    every other one. Returns the judgments it was asked, in order."""

    asked: list[tuple[str, str]] = []

    def judge(root: Path, name: str, text: str, *, subject: str, **_: Any) -> Any:
        asked.append((name, subject))
        value = answers.get((name, subject))
        if value is None:
            return chooser.Failure("no candidate in this test")
        return chooser.Proposal(value, f"{name} rule", "jev", "jev-1", "")

    monkeypatch.setattr(chooser, "judge", judge)
    return asked


@pytest.mark.parametrize(
    ("transition", "source", "preset", "promoted", "explicit"),
    [
        ("classification", "calculated", "no-stops", "end-only", False),
        ("correction", "repository", "no-stops", "end-only", True),
        ("later_finish", "calculated", "start-only", "start-and-end", False),
    ],
)
def test_high_risk_correction_preserves_merge_and_saved_answers(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    preset: str,
    promoted: str,
    explicit: bool,
    transition: str,
) -> None:
    """Keep-list 1 and 2: only a feature's operator can waive high-risk merge approval."""
    from adlc import stops

    expected_route = "plan" if transition == "later_finish" else "direct"
    cfg = {"version": 1, "workflow": {"route": expected_route, "unattended_merge": True}}
    if source == "repository":
        cfg["workflow"]["stops"] = preset
    path = repo / ".adlc/config.yml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(cfg))
    _judging(
        monkeypatch,
        {
            (name, subject): "yes"
            if name == "exact-request" and preset == "no-stops"
            else "no"
            for name in ("bookkeeping", "exact-request")
            for subject in ("request", "specification")
        },
    )
    open_scope(repo, stops_entry="")
    if transition in ("correction", "later_finish"):
        complete_scope(repo)
    ws = state.load(repo, "demo")
    assert ws.state["workflow"]["stops"] == preset
    if transition in ("correction", "later_finish"):
        ws.state["history"][0]["workflow_calculation"].pop("exact_request", None)
    state.save(ws)
    if explicit:
        assert run(repo, "workflow", "demo", "--stops", preset) == 0
    if transition == "later_finish":
        _write(repo, "docs/features/demo/plan.md", _PLAN)
        approve_owed(repo)
        assert run(repo, "begin", "plan", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            repo,
            "question",
            "add",
            "demo",
            "Retain the requested behavior?",
            "--class",
            "product",
            "--default",
            "retain",
        )
        == 0
    )
    before = read(repo)
    if transition == "correction":
        assert run(repo, "risk", "demo", "high") == 0
    elif transition == "later_finish":
        assert (
            run(
                repo,
                "finish",
                "demo",
                "--verdict",
                "drafted",
                "--notes",
                "One phase.",
                "--risk",
                "high",
                "--document",
                "plan=docs/features/demo/plan.md",
                *AUDIT_ARGUMENTS,
            )
            == 0
        )
    else:
        complete_scope(repo, "demo", "--risk", "high", confirmed=False)
    after = read(repo)
    assert after["workflow"]["stops"] == promoted
    assert "merge" in stops.effective(after).approvals
    assert "code-security-review" in stops.for_record(after).stages
    assert after["workflow"]["route"] == expected_route
    assert after["history"][:len(before["history"])] == before["history"]
    assert after["open_questions"] == before["open_questions"]
    # Control: the same explicit choice made after classification stays effective.
    assert run(repo, "workflow", "demo", "--stops", preset) == 0
    assert "merge" not in stops.effective(read(repo)).approvals
    assert run(repo, "design-decision", "demo", "the repository boundary") == 0
    assert read(repo)["workflow"]["route"] == expected_route
    # A weaker changed repository policy and a restart keep the existing obligations.
    cfg["workflow"]["stops"] = "no-stops"
    path.write_text(yaml.safe_dump(cfg))
    ws = state.load(repo, "demo")
    control._repository_workflow(ws, state.now())
    state.save(ws)
    assert read(repo)["workflow"]["stops"] == preset


def test_the_stops_part_never_loses_a_stop_at_the_completion(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start-time `start-and-end` stays even when the finished specification
    reads as bookkeeping, which alone calculates `no-stops`: after the
    specification an automatic entry only gains stops, so a later reading
    cannot remove the operator's merge answer."""
    _judging(monkeypatch, {("bookkeeping", "specification"): "yes"})
    open_scope(repo, stops_entry="")
    assert read(repo)["workflow"]["stops"] == "start-and-end"
    complete_scope(repo, confirmed=False)
    assert read(repo)["workflow"]["stops"] == "start-and-end"


# --- the accept stage (ph7) -------------------------------------------------------


def test_an_accepted_trial_needs_the_answered_wait_and_the_operators_words(
    repo: Path,
) -> None:
    """A two-button quiz answered in seconds was recorded as a review nobody
    gave: an accepted trial proves it waited and quotes the answer. The same
    finish is refused with no part inventory and with an open, unanswered part
    wait; a close without the operator's words is refused; the finish passes
    after the answered close."""
    _code_reviewed(repo)
    path = "docs/features/demo/accept.md"
    _write(repo, path, _ACCEPTED)
    approve_owed(repo)
    assert run(repo, "begin", "next", "demo", *AUDIT_ARGUMENTS) == 0
    finish = (
        "finish",
        "demo",
        "--verdict",
        "accepted",
        "--notes",
        "n",
        "--review",
        path,
        *AUDIT_ARGUMENTS,
    )
    _unchanged_after(repo, *finish)
    opened = (
        "wait",
        "open",
        "demo",
        "--kind",
        "human-wait",
        "--reason",
        "acceptance",
        "--part",
        "main-result",
        "--trial-report",
        path,
    )
    assert run(repo, *opened) == 0
    _unchanged_after(repo, *finish)
    close = ("wait", "close", "demo", "--kind", "human-wait", "--disposition")
    _unchanged_after(repo, *close, "accepted")
    assert run(repo, *close, "accepted", *TRIAL_WORDS) == 0
    assert run(repo, *finish) == 0


_FIXED_FINDING = (
    "\n## Findings\n\n### F1 — Low — A defect\n\nFix the defect.\n"
    "\n- Scope revision: none.\n- Proposed decision: fix now.\n\n"
    "## Confirmed finding decisions\n\n"
    "| Finding | Decision | Decided by |\n| --- | --- | --- |\n"
    "| F1 | fix now | default |\n"
)


def test_acceptance_defect_fixed_in_resolve_requires_a_new_trial(repo: Path) -> None:
    _code_reviewed(repo)
    path = "docs/features/demo/accept.md"
    _write(repo, path, _ACCEPTED.replace("accepted.", "defects.") + _FIXED_FINDING)
    approve_owed(repo)
    assert run(repo, "begin", "next", "demo", *AUDIT_ARGUMENTS) == 0
    _trial_answered(repo, path, "defects")
    assert _finish(repo, "defects", "--review", path) == 0
    approve_owed(repo)
    assert run(repo, "begin", "resolve", "demo", *AUDIT_ARGUMENTS) == 0
    assert _resolve_pass(repo, path) == 0
    assert workflow_rules.derive_next(read(repo)) == "accept"
    assert not [r for r in rows(repo, "approval-wait") if r.get("object") == "code"]
    _unchanged_after(repo, "begin", "close", "demo", *AUDIT_ARGUMENTS)
    _accepted(repo, "docs/features/demo/accept-2.md")
    approve_owed(repo)
    assert run(repo, "begin", "close", "demo", *AUDIT_ARGUMENTS) == 0


def test_a_refused_note_leaves_the_record_unchanged(repo: Path) -> None:
    open_scope(repo)
    path = workspace.state_path(repo, "demo")
    before = path.read_bytes()
    text = "my key is lin_api_" + "a" * 24
    assert run(repo, "observe", "demo", "--kind", "blocked", "--note", text) == 1
    assert path.read_bytes() == before
    assert run(repo, "observe", "demo", "--kind", "blocked", "--note", "safe note") == 0
    assert read(repo)["observations"][-1]["note"] == "safe note"


# --- an interrupted run and the verify options -------------------------------------


def test_abandon_interrupted_run_preserves_finished_work_and_every_human_wait(
    repo: Path,
) -> None:
    ws = state.create(repo, "demo", state.now())
    completed = {"kind": "phase", "phase": "ph1-first", "ended": "2026-10-09T12:00:00Z"}
    measured = {"kind": "agent", "stage": "implement"}
    human = {"kind": "human-wait", "reason": "question", "ended": None}
    run = {"kind": "run", "stage": "implement", "phases": ["ph2-second"], "ended": None}
    ws.state["execution"] = [
        run,
        completed,
        measured,
        human,
        {"kind": "phase", "phase": "ph2-second", "ended": None},
        {"kind": "system-wait", "ended": None},
        {"kind": "pause", "ended": None},
    ]
    assert control.abandon_interrupted_run(ws)
    assert run == {
        "kind": "abandoned",
        "stage": "implement",
        "phases": ["ph2-second"],
        "ended": None,
    }
    assert ws.state["execution"] == [run, completed, measured, human]
    assert control.abandon_interrupted_run(ws) == []


def test_a_credential_shaped_env_value_is_refused_before_any_check_starts(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The local verification record stores each `--env` value, so a credential
    typed there is refused before any check starts."""
    open_scope(repo)
    record = workspace.verification_path(repo, "demo")
    before = record.read_bytes() if record.is_file() else None
    for entry in ("run_with_wait", "run_debug_cases", "run_base_cases"):
        monkeypatch.setattr(
            verify, entry, lambda *args, **kwargs: pytest.fail("a check started")
        )
    token = "lin_api_" + "a" * 24
    arguments = ("--debug", "--rerun", "--env", f"TOKEN={token}", "a.py::test_a")
    assert run(repo, "verify", "demo", *arguments) == 1
    assert token not in capsys.readouterr().err
    assert (record.read_bytes() if record.is_file() else None) == before


def test_validate_all_preserves_valid_timeline_without_local_verification_and_refuses_tampering(
    repo: Path,
) -> None:
    """ADLC keep-list item 2: on a clone without local verification evidence,
    `./adlc validate --all` exits 0 and leaves committed valid `timeline.md`
    unmodified, while still refusing invalid `adlc.yml`, hand-edited
    `timeline.md`, and unowned/symlinked `timeline.md`
    (refusal proof: valid files exit 0)."""
    open_scope(repo)
    ws = state.load(repo, "demo")
    local = workspace.verification_path(repo, "demo")
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(
        "runs:\n  - seq: 1\n    scope: static\n    passed: true\n"
        "    checks:\n      - name: records\n        seconds: 4\n",
        encoding="utf-8",
    )
    state.save(ws)
    timeline_path = ws.directory / "timeline.md"
    committed_timeline = timeline_path.read_bytes()

    # Simulate a fresh clone with no local verification file.
    local.unlink()
    assert run(repo, "validate", "--all") == 0
    assert timeline_path.read_bytes() == committed_timeline

    # An explicit feature context still validates every record without damage.
    assert run(repo, "validate", "--all", "demo") == 0
    assert timeline_path.read_bytes() == committed_timeline

    # Hand-edited timeline is still refused.
    timeline_path.write_bytes(committed_timeline + b"\nhand edit\n")
    assert run(repo, "validate", "--all") == 1

    # Unowned / symlinked timeline is still refused.
    other = repo / "other.md"
    other.write_text("not owned\n", encoding="utf-8")
    timeline_path.unlink()
    timeline_path.symlink_to(other)
    assert run(repo, "validate", "--all") == 1
    timeline_path.unlink()
    timeline_path.write_bytes(committed_timeline)

    # Invalid `adlc.yml` is still refused.
    bad_state = ws.path.read_text(encoding="utf-8")
    ws.path.write_text(bad_state + "last_verification_seq: 0\n", encoding="utf-8")
    assert run(repo, "validate", "--all") == 1
    ws.path.write_text(bad_state, encoding="utf-8")
    assert run(repo, "validate", "--all") == 0


def test_ad205_risk_correction_records_review_during_open_resolve(
    repo: Path,
) -> None:
    """ADLC keep-list items 2 and 7 (AD-205): `./adlc risk` during an open
    resolve run attaches the current review to the risk decision so the record
    validates and saves without requiring an unsupported `--review` flag."""
    _through_plan(repo)
    review = _with_open_review(repo)
    approve_owed(repo)
    assert run(repo, "begin", "resolve", "demo", *AUDIT_ARGUMENTS) == 0
    assert run(repo, "risk", "demo", "medium") == 0

    reloaded = read(repo)
    assert reloaded["risk"] == "medium"
    assert reloaded["decisions"][-1]["stage"] == "resolve"
    assert reloaded["decisions"][-1]["review"] == review
    assert lifecycle.validate(reloaded) == []


@pytest.mark.parametrize(
    "verdict,seen",
    [
        ("failed", "Tue Dec 15 10:00:00 2026"),
        ("blocked", "Tue Dec 15 10:00:00 2026"),
        ("failed", "Tue Dec 15 15:00:00 2026"),
    ],
    ids=["failed", "blocked", "another-time-zone"],
)
def test_ad645_interrupted_verifier_preserves_both_wait_and_remaining_phases(
    repo: Path, monkeypatch: pytest.MonkeyPatch, verdict: str, seen: str
) -> None:
    """An active verifier still owns its wait when a phase stops early, also
    when the command reads the verifier's start in another time zone."""
    from adlc import worker_observation

    _reviewed_plan_two(repo)
    approve_owed(repo)
    assert run(repo, "begin", "implement", "demo", *AUDIT_ARGUMENTS) == 0
    phases = ("ph1-first-thing", "ph2-second-thing")
    ws = state.load(repo, "demo")
    active = rows(repo, "run")[-1]
    wait = {"kind": "system-wait", "seq": state.next_seq(ws.state), "started": state.now(),
            "ended": None, "reason": "queue",
            "queue": {"run_seq": active["seq"], "pid": 123,
                      "process_start": "Tue Dec 15 10:00:00 2026"}}
    ws.state["execution"].append(wait)
    state.save(ws)
    monkeypatch.setattr(worker_observation, "_processes", lambda: {123: (1, seen, "verify")})
    before = ws.path.read_bytes()
    assert _finish_implement(repo, *phases, verdict=verdict) == 1
    assert ws.path.read_bytes() == before
    monkeypatch.setattr(worker_observation, "_processes", lambda: {})
    assert _finish_implement(repo, *phases, verdict=verdict) == 0
    saved = next(r for r in rows(repo, "system-wait") if r["seq"] == wait["seq"])
    assert saved["ended"] and saved["started"] == wait["started"]
    assert not workflow_rules.coverage(read(repo)).implemented


def test_ad684_begin_implement_resolves_freshly_frozen_phases_after_respecify(
    repo: Path,
) -> None:
    """ADLC keep-list item 7 (AD-684): after `respecify` -> `specification` ->
    `plan`, default `begin implement` without `--target` resolves pending phases
    against the freshly frozen inventory instead of reading it as settled."""
    wrong_req_review = (
        "# code-review — demo\n\n## Findings\n\n"
        "### F1 — High — Wrong requirement\n\n"
        "- Scope revision: wrong-requirement\n"
        "- Proposed decision: fix now\n\n"
        "## Verdict\n\n**Do not ship.**\n"
    )
    _code_reviewed(repo, report=wrong_req_review)
    approve_owed(repo)
    assert run(repo, "begin", "resolve", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            repo,
            "question",
            "add",
            "demo",
            "Decision for F1 in docs/features/demo/code-review.md: wrong requirement",
            "--class",
            "product",
            "--default",
            "respecify",
        )
        == 0
    )
    req_question_id = read(repo)["open_questions"][-1]["id"]
    assert (
        run(
            repo,
            "question",
            "answer",
            "demo",
            req_question_id,
            "--decision",
            "Re-specify the requirement",
            "--by",
            "user",
            "--review",
            "docs/features/demo/code-review.md",
            "--default-accepted",
            "true",
        )
        == 0
    )
    decision_id = read(repo)["decisions"][-1]["id"]
    _write(
        repo,
        "docs/features/demo/code-review.md",
        wrong_req_review
        + "\n## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by | Notes |\n"
        "| --- | --- | --- | --- |\n"
        f"| F1 | respecify ({decision_id}) | user | Re-specify the requirement |\n",
    )
    assert (
        run(
            repo,
            "resolve-pass",
            "demo",
            "--reviews",
            "docs/features/demo/code-review.md",
            "--outcome",
            "respecify",
            "--summary",
            "Confirmed wrong requirement.",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )
    assert run(repo, "begin", "specification", "demo", *AUDIT_ARGUMENTS) == 0
    complete_scope(repo)
    new_plan = _PLAN_TWO.replace("ph1-first-thing", "ph1-rebuilt-thing").replace(
        "ph2-second-thing", "ph2-follow-on"
    )
    _write(repo, "docs/features/demo/plan.md", new_plan)
    approve_owed(repo)
    assert run(repo, "begin", "plan", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "drafted",
            "--notes",
            "Re-planned.",
            "--document",
            "plan=docs/features/demo/plan.md",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )
    _write(repo, "docs/features/demo/plan-review-2.md", _REVIEW_WITHOUT_FINDINGS)
    approve_owed(repo)
    assert run(repo, "begin", "plan-review", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "approve",
            "--notes",
            "Clean.",
            "--review",
            "docs/features/demo/plan-review-2.md",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )
    approve_owed(repo)

    # Before begin implement, the discarded cycle's inventory stays settled.
    assert lifecycle.settled_inventory(read(repo))

    # An independent refusal leaves the settled record unchanged on disk.
    assert (
        run(
            repo,
            "question",
            "add",
            "demo",
            "Confirm new behavior before implementation",
            "--class",
            "product",
            "--default",
            "proceed",
        )
        == 0
    )
    question_id = read(repo)["open_questions"][-1]["id"]
    before_refusal = (repo / "docs/features/demo/adlc.yml").read_bytes()
    assert run(repo, "begin", "implement", "demo", *AUDIT_ARGUMENTS) == 1
    assert (repo / "docs/features/demo/adlc.yml").read_bytes() == before_refusal
    assert lifecycle.settled_inventory(read(repo))
    assert (
        run(
            repo,
            "question",
            "answer",
            "demo",
            question_id,
            "--decision",
            "proceed",
            "--by",
            "user",
            "--default-accepted",
            "true",
        )
        == 0
    )

    # Default begin implement without --target freezes and derives both new phases.
    assert run(repo, "begin", "implement", "demo", *AUDIT_ARGUMENTS) == 0
    reloaded = read(repo)
    assert [p["id"] for p in reloaded["phases"]] == [
        "ph1-rebuilt-thing",
        "ph2-follow-on",
    ]
    assert rows(repo, "run")[-1]["phases"] == [
        "ph1-rebuilt-thing",
        "ph2-follow-on",
    ]
    assert not lifecycle.settled_inventory(reloaded)
    assert lifecycle.validate(reloaded) == []


def test_ad_733_unlinked_close_note_and_zero_linear_lifecycle(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep-list item 7 (AD-733): unlinked features without linear.team complete
    resolve, close, and merge completion with zero Linear calls and no unfiled
    follow-up note; configuring linear.team retains the note and close brief."""

    def no_linear() -> Any:
        raise AssertionError("unlinked feature without linear.team reached Linear")

    monkeypatch.setattr(control.linear, "client", no_linear)

    # Clear linear.team in fixture config to model a repository without Linear.
    cfg_path = repo / ".adlc" / "config.yml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = (
        yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if cfg_path.exists()
        else {"version": 1}
    )
    cfg.setdefault("linear", {})["team"] = ""
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    # Complete specification -> code-review (with one deferred finding) -> resolve -> close.
    open_scope(repo, stops_entry="no-stops")
    write_spec(repo)
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "done",
            "--notes",
            "Spec done.",
            "--risk",
            "low",
            "--document",
            "feature_spec=docs/features/demo/spec.md",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )
    assert run(repo, "workflow", "demo", "--route", "direct") == 0
    assert run(repo, "begin", "implement", "demo", *AUDIT_ARGUMENTS) == 0
    assert run(repo, "phase", "start", "demo", "ph1-work") == 0
    assert run(repo, "phase", "end", "demo", "ph1-work") == 0
    (repo / "docs/features/demo/operator-note.md").write_text(
        "# Operator note\n\nShipped.\n", encoding="utf-8"
    )
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "done",
            "--notes",
            "Implemented.",
            "--phases",
            "ph1-work",
            "--document",
            "operator_note=docs/features/demo/operator-note.md",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )
    assert run(repo, "begin", "code-review", "demo", *AUDIT_ARGUMENTS) == 0
    review_path = repo / "docs/features/demo/code-review.md"
    review_path.write_text(
        "## Review context\n\nObject: code\n\n"
        "## Request check\n\n"
        "Meets the request: yes\n"
        "Defects: F1 minor follow-up\n"
        "Can be removed: nothing\n\n"
        "## Findings\n\n"
        "### F1 — Low — Minor follow-up\n\n"
        "- Scope revision: none.\n"
        "- Proposed decision: defer.\n\n"
        "## Verdict\n\nship with fixes\n\n"
        "## Simplicity result\n\nResult: pass\n\n"
        "## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n"
        "| F1 | defer to retrospective Follow-ups | default |\n",
        encoding="utf-8",
    )
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "ship with fixes",
            "--notes",
            "One deferred low finding.",
            "--phases",
            "ph1-work",
            "--review",
            "docs/features/demo/code-review.md",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )
    assert run(repo, "begin", "resolve", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            repo,
            "resolve-pass",
            "demo",
            "--reviews",
            "docs/features/demo/code-review.md",
            "--outcome",
            "all-closed",
            "--summary",
            "Deferred F1 in retrospective Follow-ups.",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )

    # Close brief omits linear.md when no linear.team is configured.
    capsys.readouterr()
    assert run(repo, "begin", "close", "demo", *AUDIT_ARGUMENTS) == 0
    assert "linear.md" not in capsys.readouterr().out
    retro_path = repo / "docs/features/demo/retrospective.md"
    retro_path.write_text(
        "# Retrospective — Demo feature\n\n"
        "## Summary\n\n"
        "Clean run with one deferred item.\n\n"
        "## Follow-ups\n\n"
        "1. **Tidy helper later** — problem: 1; priority: low; area: Tooling; kind: Chore.\n",
        encoding="utf-8",
    )
    capsys.readouterr()
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "closed",
            "--notes",
            "Closed without Linear.",
            "--document",
            "retrospective=docs/features/demo/retrospective.md",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )
    closed_out = capsys.readouterr().out
    assert "unfiled follow-up items" not in closed_out

    # Merge completion on an unlinked feature makes zero Linear calls.
    monkeypatch.setattr(merge, "verified_merge", lambda _ws: "a" * 40)
    monkeypatch.setattr(merge, "_delete_reset_refs", lambda _ws: None)
    completed = merge.complete(state.load(repo, "demo"), summary="Shipped without Linear.")
    assert any("nothing to post" in line for line in completed)

    # Control: configuring linear.team includes linear.md in close brief and emits
    # the unfiled follow-up note for the same unlinked retrospective.
    cfg["linear"]["team"] = "AD"
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    ws_with_team = state.load(repo, "demo")
    assert control.linear.has_scope(ws_with_team)
    # Reopen a fresh close run to verify close brief and unfiled note fire.
    ws_with_team.state["status"] = "active"
    ws_with_team.state["stage"] = "code-review"
    ws_with_team.state["history"] = [
        entry for entry in ws_with_team.state["history"] if entry.get("stage") != "close"
    ]
    state.save(ws_with_team)
    capsys.readouterr()
    assert run(repo, "begin", "close", "demo", *AUDIT_ARGUMENTS) == 0
    assert "linear.md" in capsys.readouterr().out
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "closed",
            "--notes",
            "Closed with team configured.",
            "--document",
            "retrospective=docs/features/demo/retrospective.md",
            *AUDIT_ARGUMENTS,
        )
        == 0
    )
    assert "unfiled follow-up items (1)" in capsys.readouterr().out

