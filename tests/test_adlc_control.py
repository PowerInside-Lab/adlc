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
from _orca_double import Fake, _error, _step

from adlc import (
    affected,
    chooser,
    control,
    documents,
    install,
    lifecycle,
    merge,
    policy,
    runtime_identity,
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


def _read_linked(
    url: str,
    title: str,
    description: str,
    state: tuple[str, str] = ("Backlog", "backlog"),
) -> dict[str, Any]:
    """The worktree's issue as `orca linear issue --current --full` reads it."""
    identifier = url.split("/issue/")[1].split("/")[0]
    return _step(
        "linear",
        "issue",
        "--current",
        issue={
            **ISSUE,
            "identifier": identifier,
            "url": url,
            "title": title,
            "description": description,
            "state": {"name": state[0], "type": state[1]},
        },
        meta={"resolved": {"workspaceId": "ws1"}},
    )


def _link_named(repo: Path, orca_fake: Fake) -> None:
    """Link the record to a started issue that already names the feature, so
    the naming and the start move write nothing and the test's own scenario
    starts clean."""
    named = "ADLC feature: demo"
    orca_fake.play(
        _read_linked(FIRST_ISSUE, "Demo (demo)", named),
        _read_linked(FIRST_ISSUE, "Demo (demo)", named, ("In Progress", "started")),
    )
    assert run(repo, "link", "demo", FIRST_ISSUE) == 0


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


def test_a_credential_shaped_boundary_is_refused_before_any_write(
    repo: Path, orca_fake: Fake
) -> None:
    orca_fake.play(
        _step(
            "linear",
            "issue",
            "--current",
            issue=ISSUE,
            meta={"resolved": {"workspaceId": "ws1"}},
        ),
        _read_linked(FIRST_ISSUE, "Demo (demo)", "ADLC feature: demo"),
        _read_linked(
            FIRST_ISSUE,
            "Demo (demo)",
            "ADLC feature: demo",
            ("In Progress", "started"),
        ),
    )
    assert _begin_linked(repo) == 0
    begin_calls = [call[1] for call in orca_fake.calls()]
    write_spec(repo)
    before = read(repo)
    code = run(
        repo,
        "finish",
        "demo",
        "--verdict",
        "specified",
        "--notes",
        "Scoped.",
        "--risk",
        "low",
        "--boundary",
        "use lin_api_ABCDEFGHIJKLMNOPQRSTUVWX",
        *AUDIT_ARGUMENTS,
    )
    assert code == 1
    assert read(repo)["history"] == before["history"]
    assert [call[1] for call in orca_fake.calls()] == begin_calls == [
        "issue",
        "issue",
        "issue",
        "issue",
        "issue",
    ], "only the begin's five reads ran; the refused finish wrote nothing"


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


def test_a_credential_shaped_resolve_pass_summary_is_refused_before_any_write(
    repo: Path,
) -> None:
    """Every narrative field carries the same refusal as `--boundary` and
    `--summary`, the two that reach the Linear issue, so no field becomes the
    one a credential slips through."""
    _through_plan(repo)
    review = _with_open_review(repo)
    approve_owed(repo)
    assert run(repo, "begin", "resolve", "demo", *AUDIT_ARGUMENTS) == 0
    with (repo / review).open("a", encoding="utf-8") as file:
        file.write("\n## Confirmed finding decisions\n\n| F1 | Fix now | user |\n")
    before = read(repo)["history"]
    assert (
        run(
            repo,
            "resolve-pass",
            "demo",
            "--reviews",
            review,
            "--outcome",
            "all-closed",
            "--summary",
            "use lin_api_ABCDEFGHIJKLMNOPQRSTUVWX here",
            *AUDIT_ARGUMENTS,
        )
        == 1
    )
    assert read(repo)["history"] == before, "a refused pass wrote nothing"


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


def test_report_agent_cannot_answer_an_operator_scope_question(repo: Path) -> None:
    """Keep-list 2: an alias cannot close a reserved decision or change its record."""
    _through_plan(repo)
    earlier = "docs/features/demo/spec-review.md"
    (repo / earlier).write_text(
        "# spec-review\n\n## Findings\n\nNone.\n\n## Author fixes\n\n"
        "### F1 — Low — Example prose heading\n\n## Verdict\n\napprove\n",
        encoding="utf-8",
    )
    parsed = read(repo)
    parsed["history"].append(
        {
            "seq": state.next_seq(parsed),
            "stage": "spec-review",
            "started": parsed["created"],
            "finished": parsed["updated"],
            "tool": "codex",
            "model": "gpt-6-astra",
            "provider": "openai",
            "effort": "ultra",
            "base_commit": "abc1234",
            "verdict": "approve",
            "notes": "Clean review.",
            "review": earlier,
            "findings": [],
        }
    )
    workspace.state_path(repo, "demo").write_text(state.dumps(parsed), encoding="utf-8")
    review = _with_open_review(repo)
    assert run(repo, "workflow", "demo", "--stops", "no-stops") == 0
    approve_owed(repo)
    assert run(repo, "begin", "resolve", "demo", *AUDIT_ARGUMENTS) == 0
    path = repo / review
    text = path.read_text() + (
        "\n- Scope revision: addition.\n\n## Confirmed finding decisions\n\n"
        "| F1 | fix now | agent |\n"
    )
    path.write_text(text)
    record = workspace.state_path(repo, "demo")
    before = record.read_bytes()
    assert _resolve_pass(repo, review) == 1
    assert record.read_bytes() == before
    # Change only the condition that reserves an operator answer.
    path.write_text(text.replace("Scope revision: addition", "Scope revision: none"))
    assert _resolve_pass(repo, review) == 0
    closed = next(entry for entry in read(repo)["history"] if entry.get("review") == review)
    assert closed["resolution"][-1]["outcome"] == "all-closed"
    assert documents.finding_decision_rows(path.read_text().split(documents.CONFIRMED_HEADING)[1])["F1"].decided_by == "default"

    # A repeat report with a failed F1 closure and a copied F1 heading under Findings
    # cannot shadow the original report's `Scope revision: addition`.
    path.write_text(text)
    repeat = "docs/features/demo/plan-review-2.md"
    repeat_path = repo / repeat
    repeat_path.write_text(
        "# plan-review\n\n## Earlier finding checks\n\n"
        "| Finding | Report | Decision | Result | Evidence | Blocks | Scope |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        f"| F1 | {review} | fix now | remaining-defect | plan.md:1 still open | yes | plan |\n\n"
        "## Findings\n\n### F1 — Low — Repair summary\n\n"
        "- Basis: repair-regression\n- Evidence: Still open.\n\n"
        "## Verdict\n\nreject\n\n## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n"
        "| F1 | fix now | default |\n",
        encoding="utf-8",
    )
    parsed = read(repo)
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
            "notes": "Failed closure.",
            "review": repeat,
            "findings": [],
            "closure_findings": ["F1"],
        }
    )
    record.write_text(state.dumps(parsed), encoding="utf-8")
    assert run(repo, "begin", "resolve", "demo", *AUDIT_ARGUMENTS) == 0
    before_repeat = record.read_bytes()
    assert _resolve_pass(repo, repeat) == 1
    assert record.read_bytes() == before_repeat
    path.write_text(text.replace("Scope revision: addition", "Scope revision: none"))
    assert _resolve_pass(repo, repeat) == 0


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
    assert {"openai", "google"} <= set(
        stage_selection.producer_providers(record, "code-review", table=table)
    )
    selected = stage_selection.select_stage(table, record, "code-review")
    assert selected and table.provider_of(selected.tool, selected.model) not in (
        "google",
        "openai",
    )


def test_ad597_current_identity_and_run_isolation(repo: Path) -> None:
    """AD-597, keep-list 7: fallback cannot hide current evidence or borrow a run."""
    saved = dict(
        kind="run",
        ended=None,
        stage="implement",
        tool="antigravity",
        model="gemini-4-neon",
        provider="google",
        effort="high",
    )
    resolve = runtime_identity.resolve
    expected = runtime_identity.RuntimeIdentity("gemini-4-neon", "google", "high")
    assert (
        resolve(repo, "antigravity", {}, run=saved, stage="implement").identity
        == expected
    )
    current = {
        "ADLC_LAUNCH_TOOL": "antigravity",
        "ADLC_LAUNCH_MODEL": "claude-sonnet-5-5",
    }
    assert resolve(
        repo, "antigravity", current, run=saved, stage="implement"
    ).identity == runtime_identity.RuntimeIdentity(
        "claude-sonnet-5-5", "anthropic", "unknown"
    )
    current["ADLC_LAUNCH_MODEL"] = "unmapped-model"
    assert resolve(
        repo, "antigravity", current, run=saved, stage="implement"
    ).identity == runtime_identity.RuntimeIdentity(
        "unmapped-model", "unknown", "unknown"
    )
    for changed in (
        {"tool": "codex"},
        {"stage": "resolve"},
        {"kind": "abandoned"},
        {"ended": state.now()},
    ):
        assert (
            resolve(
                repo, "antigravity", {}, run={**saved, **changed}, stage="implement"
            ).identity.model
            == "unknown"
        )
    legacy = {
        k: v for k, v in saved.items() if k not in ("model", "provider", "effort")
    }
    assert resolve(
        repo, "antigravity", {}, run=legacy, stage="implement"
    ).identity == runtime_identity.RuntimeIdentity("unknown", "unknown", "unknown")


def test_run_identity_survives_continuation_and_validated_abandonment(
    repo: Path,
) -> None:
    """AD-597, keep-list 2: valid old and new run records survive transitions."""
    _reviewed_plan(repo)
    approve_owed(repo)
    assert run(repo, "begin", "implement", "demo", *AUDIT_ARGUMENTS) == 0
    ws = state.load(repo, "demo")
    opened = lifecycle.open_run(ws.state)
    assert opened is not None
    original = dict(opened)
    control.pause(ws, state.now())
    control.start(ws, "implement", "claude-code", state.now())
    assert lifecycle.open_run(ws.state) == original
    control.abandon_interrupted_run(ws)
    state.save(ws)
    assert {**original, "kind": "abandoned"} in state.load(repo, "demo").state[
        "execution"
    ]
    control.start(ws, "implement", "antigravity", state.now(), ("ph1-first-thing",))
    current = lifecycle.open_run(ws.state)
    assert current is not None and current["model"] == "unknown"
    for key in ("model", "provider", "effort"):
        current.pop(key)
    state.save(ws)
    assert lifecycle.open_run(state.load(repo, "demo").state) == current


@pytest.mark.parametrize("field", ["model", "provider", "effort"])
def test_invalid_run_identity_cannot_damage_record(repo: Path, field: str) -> None:
    """Keep-list 2: reject invalid metadata before writing, with a valid control."""
    open_scope(repo)
    ws = state.load(repo, "demo")
    before = ws.path.read_bytes()
    opened = lifecycle.open_run(ws.state)
    assert opened is not None
    opened[field] = "two words"
    with pytest.raises(StateError):
        state.save(ws)
    assert ws.path.read_bytes() == before
    opened[field] = "unknown"
    state.save(ws)
    assert lifecycle.open_run(state.load(repo, "demo").state)[field] == "unknown"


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


def test_a_risk_correction_to_high_replaces_an_automatic_no_stops_with_end_only(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A high-risk delivery keeps the merge approval: an unselected `no-stops`
    entry becomes `end-only`, and an automatic entry only gains stops, so a
    later correction below high leaves it."""
    _judging(
        monkeypatch,
        {("bookkeeping", "request"): "yes", ("bookkeeping", "specification"): "yes"},
    )
    open_scope(repo, stops_entry="")
    complete_scope(repo, "demo", confirmed=False, answer_check=False)
    assert read(repo)["workflow"] == {"route": "direct", "stops": "no-stops"}
    assert run(repo, "risk", "demo", "high") == 0
    assert read(repo)["workflow"] == {"route": "direct", "stops": "end-only"}
    assert run(repo, "workflow", "demo", "--reviews", "reviewed") == 0
    assert run(repo, "risk", "demo", "low") == 0
    assert read(repo)["workflow"] == {"route": "all-reviews", "stops": "end-only"}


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


@pytest.mark.parametrize("transition", ["classification", "correction", "later_finish"])
@pytest.mark.parametrize("source", ["calculated", "repository"])
@pytest.mark.parametrize(
    "preset,promoted", [("no-stops", "end-only"), ("start-only", "start-and-end")]
)
@pytest.mark.parametrize("explicit", [False, True])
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


@pytest.mark.parametrize("reviews", ["phased", ""])
def test_start_workflow_import_preserves_explicit_parts_and_later_corrections(
    repo: Path, reviews: str
) -> None:
    """Keep-list 2: startup imports user choices once and never replaces a correction."""
    from adlc import coordination, stops

    path = workspace.workspace_dir(repo, "demo") / coordination.STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = coordination.DriverState.load(path, "demo", str(repo))
    saved.start = {"stops": "no-stops", **({"reviews": reviews} if reviews else {})}
    saved.save(path)
    open_scope(repo, stops_entry="")
    record = read(repo)
    assert record["workflow"]["stops"] == "no-stops"
    assert ("route" in stops.explicit_parts(record)) is bool(reviews)
    if reviews:
        assert record["workflow"]["route"] == stops.normalize_route(reviews)
        decision = next(
            row
            for row in record["decisions"]
            if "explicit start --route" in row["decision"]
        )
        assert decision["decided_by"] == "user"
    else:
        assert not record["workflow"]["route"]
    ws = state.load(repo, "demo")
    before = list(ws.state["decisions"])
    assert control._import_start_selection(ws, "specification", state.now()) == []
    assert ws.state["decisions"] == before
    assert run(repo, "workflow", "demo", "--reviews", "reviewed") == 0
    ws = state.load(repo, "demo")
    assert control._import_start_selection(ws, "specification", state.now()) == []
    complete_scope(repo, "demo", confirmed=False, answer_check=False)
    assert read(repo)["workflow"] == {"route": "all-reviews", "stops": "no-stops"}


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


@pytest.mark.parametrize("preset", ["every-stop", "no-stops"])
@pytest.mark.parametrize("override", [None, ["Blocking"]])
def test_legacy_secured_finding_policy_survives_a_workflow_write(
    repo: Path, preset: str, override: list[str] | None
) -> None:
    """Keep-list 2: normal writes preserve old finding decisions and pending answers."""
    from adlc import stops

    open_scope(repo)
    ws = state.load(repo, "demo")
    ws.state["risk"] = "high"
    ws.state["workflow"] = {"reviews": "secured", "stops": preset}
    if override is not None:
        ws.state["stops"] = {"finding_decisions": {"ask_severity": override}}
    state.save(ws)
    assert (
        run(
            repo,
            "question",
            "add",
            "demo",
            "Keep the product choice?",
            "--class",
            "product",
            "--default",
            "keep",
        )
        == 0
    )
    before = read(repo)
    record_path = workspace.state_path(repo, "demo")
    original_bytes = record_path.read_bytes()
    stops.effective(state.load(repo, "demo").state)
    assert record_path.read_bytes() == original_bytes
    assert run(repo, "complexity", "demo", "complex") == 0
    assert read(repo)["workflow"] == before["workflow"]
    selected = "no-stops" if preset == "every-stop" else "every-stop"
    assert run(repo, "workflow", "demo", "--stops", selected) == 0
    after = read(repo)
    assert after["workflow"] == {"route": "all-reviews", "stops": selected}
    expected = override if override is not None else ([] if selected == "no-stops" else ["Blocking", "High", "Medium"])
    assert stops.effective(after).finding_decisions.ask_severity == tuple(expected)
    assert after["open_questions"] == before["open_questions"]
    assert after["history"] == before["history"]
    assert after["decisions"][: len(before["decisions"])] == before["decisions"]


def test_conflicting_route_keys_refuse_a_write_without_losing_the_record(
    repo: Path,
) -> None:
    """Keep-list 2: ambiguity never silently discards one saved choice."""
    open_scope(repo)
    ws = state.load(repo, "demo")
    before = ws.path.read_bytes()
    ws.state["workflow"] = {
        "reviews": "phased",
        "route": "direct",
        "stops": "every-stop",
    }
    with pytest.raises(StateError):
        state.save(ws)
    assert ws.path.read_bytes() == before
    ws.state["workflow"].pop("route")
    state.save(ws)
    assert state.load(repo, "demo").state["workflow"]["reviews"] == "phased"


@pytest.mark.parametrize(
    ("answers", "risk"),
    (
        ({("bookkeeping", "request"): "yes"}, "low"),
        (
            {
                ("bookkeeping", "request"): "yes",
                ("bookkeeping", "specification"): "yes",
            },
            "high",
        ),
    ),
    ids=("specification-not-bookkeeping", "high-risk"),
)
def test_a_start_yes_the_specification_contradicts_raises_the_stops(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    answers: dict[tuple[str, str], str],
    risk: str,
) -> None:
    """A request read as bookkeeping starts at `no-stops`, which delivers
    without the operator's merge answer. The specification's completion raises
    the entry when the finished specification is not bookkeeping, or when the
    risk is high."""
    _judging(monkeypatch, answers)
    open_scope(repo, stops_entry="")
    assert read(repo)["workflow"]["stops"] == "no-stops"
    write_spec(repo)
    assert (
        run(
            repo,
            "finish",
            "demo",
            "--verdict",
            "specified",
            "--notes",
            "n",
            "--risk",
            risk,
            *AUDIT_ARGUMENTS,
        )
        == 0
    )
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


def test_credential_shaped_operator_words_are_refused_before_any_write(
    repo: Path,
) -> None:
    """The operator's words become the code approval in the record, so they
    pass the narrative credential check before anything is written."""
    _code_reviewed(repo)
    path = "docs/features/demo/accept.md"
    _write(repo, path, _ACCEPTED)
    approve_owed(repo)
    assert run(repo, "begin", "next", "demo", *AUDIT_ARGUMENTS) == 0
    _trial_answered(repo)
    token = "lin_api_ABCDEFGHIJKLMNOPQRSTUVWX"
    _unchanged_after(
        repo,
        "finish",
        "demo",
        "--verdict",
        "accepted",
        "--notes",
        "n",
        "--review",
        path,
        "--end-trial",
        "--operator-words",
        f"accepted, key {token}",
        *AUDIT_ARGUMENTS,
    )
    assert token not in (repo / "docs/features/demo/adlc.yml").read_text()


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


@pytest.mark.parametrize("argument", ["--verdict", "--notes"])
def test_stage_progress_refuses_credential_shaped_fields_before_saving_or_posting(
    repo: Path, orca_fake: Fake, capsys: pytest.CaptureFixture[str], argument: str
) -> None:
    _through_plan(repo)
    approve_owed(repo)
    assert run(repo, "begin", "plan", "demo", *AUDIT_ARGUMENTS) == 0
    _link_named(repo, orca_fake)
    orca_fake.play()
    values = {"--verdict": "drafted", "--notes": "Ready."}
    secret = "lin_api_ABCDEFGHIJKLMNOPQRSTUVWX"
    values[argument] = secret
    _unchanged_after(
        repo,
        "finish",
        "demo",
        "--verdict",
        values["--verdict"],
        "--notes",
        values["--notes"],
        *AUDIT_ARGUMENTS,
    )
    assert secret not in capsys.readouterr().err
    assert orca_fake.calls() == []


# --- process notes (`./adlc observe`) ---------------------------------------------


def _observe(root: Path, kind: str, text: str, *extra: str) -> int:
    return run(root, "observe", "demo", "--kind", kind, "--note", text, *extra)


def test_a_credential_shaped_phase_note_is_refused_before_any_write(
    repo: Path, orca_fake: Fake, capsys: pytest.CaptureFixture[str]
) -> None:
    """`phase end --notes` writes the note into the committed record, so a
    credential-shaped note is refused before anything is written."""
    _reviewed_plan(repo)
    approve_owed(repo)
    assert run(repo, "begin", "implement", "demo", *AUDIT_ARGUMENTS) == 0
    phase = "ph1-first-thing"
    assert run(repo, "phase", "start", "demo", phase) == 0
    _link_named(repo, orca_fake)
    orca_fake.play()
    directory = workspace.state_path(repo, "demo").parent
    before = _contents(directory)
    capsys.readouterr()

    secret = "lin_api_ABCDEFGHIJKLMNOPQRSTUVWX"
    note = f"The {secret} trial passed."
    assert run(repo, "phase", "end", "demo", phase, "--notes", note) == 1
    assert secret not in capsys.readouterr().err
    assert _contents(directory) == before
    assert orca_fake.calls() == []


@pytest.mark.parametrize(
    "text",
    [
        "my key is lin_api_" + "a" * 24,
        "the first line is safe\nmy key is lin_api_" + "a" * 24,
    ],
)
def test_a_refused_note_leaves_the_record_unchanged(repo: Path, text: str) -> None:
    open_scope(repo)
    path = workspace.state_path(repo, "demo")
    before = path.read_bytes()
    assert _observe(repo, "blocked", text) == 1
    assert path.read_bytes() == before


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


def test_active_refuses_retired_command_kinds_and_tools_while_closed_accepts_note_free_retired_commands(
    repo: Path,
) -> None:
    """ADLC keep-list item 2: active records and write paths refuse retired
    command kinds and unlisted tools, while closed records accept note-free
    retired kebab-case command kinds (exact KEYS only) and refuse retired kinds
    carrying a note or subject; control steps verify valid entries pass."""
    from adlc import observations

    open_scope(repo)
    ws = state.load(repo, "demo")
    valid_command = {
        "at": "2026-12-05T20:00:00Z",
        "stage": "specification",
        "source": "command",
        "tool": "codex",
        "kind": "release-pending",
        "count": 1,
    }
    retired_command = {**valid_command, "kind": "retired-check"}

    # Control: valid command kind on active record passes.
    assert observations.problems({**ws.state, "observations": [valid_command]}) == []

    # Active record refuses retired command kind and unlisted tool.
    assert observations.problems({**ws.state, "observations": [retired_command]}) != []
    assert (
        observations.problems(
            {**ws.state, "observations": [{**valid_command, "tool": "retired-tool"}]}
        )
        != []
    )
    assert run(repo, "begin", "plan", "demo", "--tool", "retired-tool") != 0

    # Closed record accepts note-free retired kebab-case command kind with exact KEYS.
    closed_state = {**ws.state, "status": "closed"}
    assert (
        observations.problems({**closed_state, "observations": [retired_command]}) == []
    )

    # Closed record still refuses a retired kind with a note, subject, or non-command source.
    assert (
        observations.problems(
            {**closed_state, "observations": [{**retired_command, "note": "secret"}]}
        )
        != []
    )
    assert (
        observations.problems(
            {**closed_state, "observations": [{**retired_command, "subject": "orca"}]}
        )
        != []
    )
    assert (
        observations.problems(
            {
                **closed_state,
                "observations": [{**retired_command, "source": "agent"}],
            }
        )
        != []
    )


def test_grok_session_identity_resolves_explicit_and_ancestor_pid_and_fails_closed(
    repo: Path, tmp_path: Path
) -> None:
    """ADLC keep-list items 2 & 7: Grok live session files supply served model
    and effort through `ADLC_GROK_SESSION_ID` or `active_sessions.json`
    ancestor PIDs, and fail closed on workspace mismatch, symlinks, ambiguous
    active sessions, or corrupt JSON."""
    import os
    from urllib.parse import quote

    from adlc import coordination

    table = policy.load(repo)
    grok_home = tmp_path / "grok-home"
    session_id = "01a2548f-e2b0-7601-8cec-621edacd585f"
    second_id = "01a254b7-8a26-7f61-b34b-b4d65ec761fb"

    selection = stage_selection.Selection(
        stage="coordinator",
        tool="grok",
        model="grok-4.7",
        effort="high",
        stage_class="coordinator",
        reason="test",
    )
    launched_cmd = coordination.launch_text(
        table,
        selection,
        root=repo,
        argv=("grok", "--session-id", session_id, "-m", "grok-4.7"),
    )
    assert f"{runtime_identity.GROK_SESSION}={session_id}" in launched_cmd

    encoded_cwd = quote(str(repo.resolve()), safe="")
    sdir = grok_home / "sessions" / encoded_cwd / session_id
    sdir.mkdir(parents=True)
    (sdir / "prompt_context.json").write_text(
        json.dumps({"working_directory": str(repo.resolve())}),
        encoding="utf-8",
    )
    (sdir / "summary.json").write_text(
        json.dumps(
            {
                "current_model_id": "grok-4.7",
                "reasoning_effort": "xhigh",
                "git_root_dir": f"{repo.resolve()}/",
            }
        ),
        encoding="utf-8",
    )
    (sdir / "events.jsonl").write_text(
        json.dumps(
            {
                "type": "turn_started",
                "session_id": session_id,
                "model_id": "grok-4.7",
                "session_relationship": "primary",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    # 1. Explicit ADLC_GROK_SESSION_ID overrides stale launch effort (`low` -> `xhigh`).
    explicit_env = {
        "GROK_HOME": str(grok_home),
        runtime_identity.GROK_SESSION: session_id,
        runtime_identity.LAUNCH_TOOL: "grok",
        runtime_identity.LAUNCH_MODEL: "grok-4.7",
        runtime_identity.LAUNCH_EFFORT: "low",
    }
    resolved = runtime_identity.resolve(repo, "grok", explicit_env)
    assert resolved == runtime_identity.Resolved(
        runtime_identity.RuntimeIdentity("grok-4.7", "xai", "xhigh"),
        "measured",
    )

    # 2. Interactive session without ADLC_GROK_SESSION_ID resolves via active_sessions.json PID.
    (grok_home / "active_sessions.json").write_text(
        json.dumps(
            [
                {
                    "session_id": session_id,
                    "pid": os.getpid(),
                    "cwd": str(repo.resolve()),
                }
            ]
        ),
        encoding="utf-8",
    )
    interactive_env = {"GROK_HOME": str(grok_home)}
    assert runtime_identity.resolve(repo, "grok", interactive_env).identity == (
        runtime_identity.RuntimeIdentity("grok-4.7", "xai", "xhigh")
    )

    # 3. Foreign workspace supplies no evidence and permits saved run fallback.
    other_repo = tmp_path / "other-repo"
    other_repo.mkdir()
    saved = dict(
        kind="run",
        ended=None,
        stage="implement",
        tool="grok",
        model="grok-4.7",
        provider="xai",
        effort="medium",
    )
    assert runtime_identity.resolve(
        other_repo,
        "grok",
        {"GROK_HOME": str(grok_home), runtime_identity.GROK_SESSION: session_id},
        run=saved,
        stage="implement",
    ).identity == runtime_identity.RuntimeIdentity("grok-4.7", "xai", "medium")

    # 4. Ambiguous ancestor PIDs in active_sessions.json fail closed without borrowing launch or run.
    (grok_home / "active_sessions.json").write_text(
        json.dumps(
            [
                {"session_id": session_id, "pid": os.getpid(), "cwd": str(repo.resolve())},
                {"session_id": second_id, "pid": os.getpid(), "cwd": str(repo.resolve())},
            ]
        ),
        encoding="utf-8",
    )
    ambiguous_env = {
        "GROK_HOME": str(grok_home),
        runtime_identity.LAUNCH_TOOL: "grok",
        runtime_identity.LAUNCH_MODEL: "grok-4.7",
        runtime_identity.LAUNCH_EFFORT: "low",
    }
    assert runtime_identity.resolve(
        repo, "grok", ambiguous_env, run=saved, stage="implement"
    ).identity == runtime_identity.RuntimeIdentity("unknown", "unknown", "unknown")

    # 5. Corrupt events.jsonl fails closed even when launch metadata is present.
    (sdir / "events.jsonl").write_text("{corrupt\n", encoding="utf-8")
    assert runtime_identity.resolve(
        repo, "grok", explicit_env, run=saved, stage="implement"
    ).identity == runtime_identity.RuntimeIdentity("unknown", "unknown", "unknown")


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
