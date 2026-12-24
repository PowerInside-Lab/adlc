"""`./adlc merge` prepares a closed feature's merge and executes only that one.

`.agents/skills/adlc/scripts/adlc/merge.py` writes to the feature branch only
during `prepare` — the merge candidate and the evidence of its verification —
and
nothing on a prepare of an unchanged candidate; `execute` refuses the moment
anything differs from the approved prepare result. These tests build the real
shape: a bare origin, a primary checkout on the default branch, and a feature
worktree holding a closed feature. The delivery target is origin's default
branch, so a test moves the target by a push, and every assertion is about
what Git did to origin and to the two checkouts.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from _orca_double import Fake, _step

from _repo import SRC_ROOT, write_fixture_test_map
from adlc import (
    affected,
    control,
    coordination,
    delivery_lease,
    heavy_run,
    merge,
    policy,
    prediction,
    reach,
    regression,
    stage_selection,
    state,
    verify,
    workspace,
)
from adlc.state import StateError

SLUG = "demo"


@pytest.mark.parametrize("producer", ["close", "delivery-repair"])
def test_ad597_post_close_coverage_rejects_possible_provider_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, producer: str
) -> None:
    """AD-597, keep-list 7: merge and selection agree on unattributed producers."""
    ws = state.create(tmp_path, "demo", state.now())
    closed = dict(
        seq=1,
        stage="close",
        tool="antigravity",
        model="unknown",
        provider="unknown",
        finished=state.now(),
    )
    ws.state.update(status="closed", stage="close", history=[closed])
    if producer == "delivery-repair":
        closed.update(tool="codex", model="gpt-6.1-sol", provider="openai")
        ws.state["observations"] = [
            dict(kind="delivery-repair", tool="antigravity", at=closed["finished"])
        ]
    table = policy.load(tmp_path)
    monkeypatch.setattr(merge, "_rev", lambda *args: "a" * 40)
    monkeypatch.setattr(merge, "_is_ancestor", lambda *args: True)
    monkeypatch.setattr(stage_selection, "which", lambda command: command)
    critic = dict(
        stage="code-review",
        tool="antigravity",
        model="gemini-4-neon",
        provider="google",
        effort="high",
        verdict="ship",
        findings=[],
        base_commit="a" * 40,
    )
    assert not merge._critic_covers_post_close(
        ws, critic, {}, set(), {}, table, (), source="", merged_bases=[]
    )
    verdict = stage_selection.verdict_of(
        table,
        ws.state,
        "code-review",
        tool=critic["tool"],
        model=critic["model"],
        provider=critic["provider"],
        effort=critic["effort"],
    )
    assert verdict.same_provider_as_producer
    critic.update(model="unknown", provider="unknown")
    assert not merge._critic_covers_post_close(
        ws, critic, {}, set(), {}, table, (), source="", merged_bases=[]
    )
    critic.update(tool="grok", model="grok-4.7", provider="xai", effort="xhigh")
    assert merge._critic_covers_post_close(
        ws, critic, {}, set(), {}, table, (), source="", merged_bases=[]
    )
    if producer == "delivery-repair":
        ws.state["observations"] = [
            dict(kind="delivery-repair", tool="mystery-cli", at=closed["finished"])
        ]
        assert not merge._critic_covers_post_close(
            ws, critic, {}, set(), {}, table, (), source="", merged_bases=[]
        )


#: The real merge-candidate run, kept before a fixture replaces it.
REAL_MERGE_RUN = merge._merge_run


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def _empty_suites() -> dict[str, Any]:
    return {
        suite: {
            "status": "bounded",
            "reason": "unaffected fixture",
            "modules": [],
            "ids": [],
            "collection": "complete",
            "execution": "complete",
            "cases": {},
            "pending": [],
            "required_subjects": [],
            "required_ids": [],
            "missing_required": [],
            "uncollected": [],
            "started": {},
            "unfinished": [],
            "failures": {},
        }
        for suite in verify.SUITES
    }


def _write(root: Path, path: str, text: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _write_settings(root: Path, unit: tuple[str, ...] = ()) -> None:
    """The delivery check's configuration for a fixture checkout. The fixture
    holds none of the real smoke modules, which the loader requires, so its
    lists are empty unless a test names modules it wrote."""
    write_fixture_test_map(
        root,
        smoke={"application": list(unit)},
        batch_features=3,
        evening_hour=23,
    )
    cfg = yaml.safe_load((root / ".adlc/config.yml").read_text(encoding="utf-8"))
    cfg.pop("checks", None)
    cfg["regression"]["runner_script"] = _BATCH_SCRIPT
    cfg["regression"]["log_directory"] = _LOG_DIRECTORY
    (root / ".adlc/config.yml").write_text(
        yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8"
    )


@pytest.fixture
def checkouts(
    tmp_path: Path, prepared_checkouts: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path]:
    """`(primary on main, feature worktree)` with a closed, committed feature
    and a recorded pass the merge preparation accepts: a copy of
    `prepared_checkouts`. A prepare that builds the candidate continues in
    this process, because the fixture checkouts have no launcher."""
    monkeypatch.setenv("CASE_WORKERS", "0")
    shutil.copytree(prepared_checkouts, tmp_path, symlinks=True, dirs_exist_ok=True)
    _relocate(prepared_checkouts, tmp_path)
    primary, feature = tmp_path / "primary", tmp_path / "feature"

    def _pass_run(checkout: Path, slug: str, target: str) -> verify.Report:
        tree = affected.tree_hash(checkout, slug)
        return verify.Report(
            [],
            _git(checkout, "rev-parse", "HEAD"),
            "2026-09-22T00:00:00Z",
            [],
            tree_before=tree,
            tree_after=tree,
            test_group="adlc",
            selection_mode="reach",
            reused_from=7,
            scope="final",
            final_result="passed",
            suites=_empty_suites(),
        )

    real_match = merge._final_evidence_matches
    monkeypatch.setattr(
        merge, "_final_evidence_matches",
        lambda *a, **kw: merge._merge_run is _pass_run or real_match(*a, **kw),
    )
    monkeypatch.setattr(merge, "_merge_run", _pass_run)
    monkeypatch.setattr(merge, "_candidate_record_problems", lambda checkout, slug: [])
    monkeypatch.setattr(
        merge,
        "_prepare_in_candidate",
        lambda checkout, slug, before, continuation="", **kw: (
            merge._deliver(state.load(checkout, slug), continuation, **kw)
            if kw else merge.prepare(
                state.load(checkout, slug), continuation=continuation, candidate=True
            )
        ),
    )
    return primary, feature


#: The files of the prepared checkouts that name an absolute path: the
#: feature worktree's link to the primary's repository, the primary's link
#: back to the worktree, and the primary's `origin` remote.
_ABSOLUTE_PATH_FILES = (
    "feature/.git",
    "primary/.git/worktrees/feature/gitdir",
    "primary/.git/config",
)


def _relocate(source: Path, copy: Path) -> None:
    """Point a copy's absolute paths at the copy instead of at `source`."""
    for name in _ABSOLUTE_PATH_FILES:
        path = copy / name
        path.write_text(
            path.read_text(encoding="utf-8").replace(str(source), str(copy)),
            encoding="utf-8",
        )


@pytest.fixture(scope="module")
def prepared_checkouts(
    tmp_path_factory: pytest.TempPathFactory,
    repo_root: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    isolated_build: Callable[[], contextlib.AbstractContextManager[None]],
) -> Path:
    """The primary checkout, its bare `origin`, and the feature worktree,
    built once per module: building them takes about thirty `git` processes,
    and every test of this module needs the same three."""
    built = tmp_path_factory.mktemp("prepared-checkouts")
    with isolated_build():
        _build_checkouts(built, repo_root, git_template, clone_repository)
    return built


def _build_checkouts(
    root: Path,
    repo_root: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    primary = root / "primary"
    primary.mkdir()
    clone_repository(git_template, primary)
    _write_settings(primary)
    _write(primary, "src/app.py", "print('one')\n")
    _write(primary, "README.md", "readme\n")
    _write(
        primary,
        ".gitignore",
        ".driver.json\n.driver.lock\n.adlc.lock\n.adlc-locks/\n.adlc/local/\n",
    )
    _git(primary, "add", "-A")
    _git(primary, "commit", "-qm", "fixture")
    _git(primary, "branch", "-M", "main")
    origin = root / "origin.git"
    origin.mkdir()
    _git(origin, "init", "-q", "--bare")
    with (origin / "config").open("a", encoding="utf-8") as config:
        config.write("[gc]\n\tauto = 0\n[receive]\n\tautogc = false\n")
    _git(primary, "remote", "add", "origin", str(origin))
    _git(primary, "push", "-q", "origin", "main")
    _git(
        primary, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"
    )
    feature = root / "feature"
    _git(primary, "worktree", "add", "-q", "--detach", str(feature), "main")
    run = lambda *a: control.main(list(a), root=feature)  # noqa: E731
    assert (
        run(
            "begin",
            "specification",
            SLUG,
            "--tool",
            "claude-code",
            "--unlinked",
            "--title",
            "Demo feature",
        )
        == 0
    )
    _write(
        feature,
        f"docs/features/{SLUG}/spec.md",
        "# spec\n\n### Route answers\n\n**Changes a rule of the product: yes — a rule.**\n**Contains a design decision: yes — a design.**\n\n## Done when\n\n- It works.\n",
    )
    assert (
        run(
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
        )
        == 0
    )
    _write(feature, "src/app.py", "print('two')\n")
    record = state.load(feature, SLUG)
    record.state["execution"] = [
        r
        for r in record.state["execution"]
        if r.get("ended") is not None or r.get("kind") != "human-wait"
    ]
    for row in record.state["execution"]:
        if row.get("kind") == "human-wait" and row.get("ended") is None:
            row["ended"] = row["started"]
    close = {
        **record.state["history"][-1],
        "seq": 9,
        "stage": "close",
        "verdict": "closed",
        "notes": "Closed the demo.",
    }
    close.pop("boundary", None)
    close.pop("workflow_calculation", None)
    record.state["history"].append(close)
    record.state["stage"] = "close"
    record.state["status"] = "closed"
    state.save(record)
    assert run("commit", SLUG, "--message", "close(demo)", "--paths", "src/app.py") == 0


def _status(root: Path) -> str:
    return _git(root, "status", "--porcelain", "-uall")


# --- the delivery state ---------------------------------------------------------------

TASK = "https://linear.app/acme/issue/ENG-12/demo"


def _move_target(primary: Path, files: dict[str, str]) -> str:
    """Commit `files` on the primary's `main` and push it, because the
    delivery target is origin's `main`; returns the new target."""
    for path, text in files.items():
        _write(primary, path, text)
    _git(primary, "add", "-A")
    _git(primary, "commit", "-qm", "main moves")
    _git(primary, "push", "-q", "origin", "main")
    return _git(primary, "rev-parse", "main")


def _issue_read(
    state_name: str, state_type: str, comments: tuple[str, ...] = ()
) -> dict[str, Any]:
    return _step(
        "linear",
        "issue",
        issue={
            "identifier": "ENG-12",
            "url": "https://linear.app/acme/issue/ENG-12",
            "state": {"name": state_name, "type": state_type},
            "team": {"key": "ENG"},
        },
        comments=[{"id": str(n), "body": body} for n, body in enumerate(comments)],
        meta={"resolved": {"workspaceId": "ws1"}},
    )


def _no_linear_read() -> None:
    raise AssertionError("the delivery read the issue before the merge")


SUMMARY = "It shipped."
STATES = [
    {"name": "In Progress", "type": "started"},
    {"name": "Done", "type": "completed"},
]


def _recorded_git(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every argv `merge` runs, so a test asserts exactly what was written."""
    calls: list[list[str]] = []
    real = subprocess.run

    def recording(argv: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(list(argv))
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(merge.subprocess, "run", recording)
    return calls


def _writes(calls: list[list[str]]) -> list[list[str]]:
    """The calls that write a commit or a branch: the pushes, the merge
    commit, and the local fast-forward. The fetched copy of origin's batch
    records is no delivery write, as a remote-tracking branch is none."""
    return [
        argv
        for argv in calls
        if argv[1:2] in (["push"], ["commit-tree"], ["merge"], ["update-ref"])
        and regression.ORIGIN_NOTES_REF not in argv
        and "Record local delivery transition" not in argv
        and not any(a.startswith("refs/adlc/delivery/") for a in argv)
        and not any(delivery_lease.LEASE_REF_PREFIX in a for a in argv)
        and not any(a.startswith("adlc: delivery lease ") for a in argv)
    ]


def _approve(feature: Path, prepared: merge.Prepared) -> None:
    assert (
        control.main(
            [
                "approve",
                SLUG,
                "--object",
                "merge",
                "--prepared",
                prepared.proposal,
                "--answer",
                "go",
                "--summary",
                SUMMARY,
            ],
            root=feature,
        )
        == 0
    )


@pytest.mark.parametrize("interruption", ["confirmation", "completion"])
def test_publication_sha_survives_delayed_completion(
    checkouts: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interruption: str
) -> None:
    """Keep-list 2 and 7: interruption or later target movement after push
    cannot replace publication or strand completion."""
    primary, feature = checkouts
    ws = state.load(feature, SLUG)
    ws.state["task"] = TASK
    state.save(ws)
    _git(feature, "add", f"docs/features/{SLUG}")
    _git(feature, "commit", "-qm", "link the delivery fixture")
    monkeypatch.setattr(
        merge.linear, "completion_posted",
        lambda *args: merge.linear.Completion("ENG-12", False, "Done", True),
    )
    prepared = _prepare_after_go(feature)
    original, save = merge.complete, merge._save_record
    if interruption != "confirmation":
        monkeypatch.setattr(merge, "complete", lambda *args, **kwargs: (_ for _ in ()).throw(InterruptedError()))
    else:
        def interrupted_save(ws: state.Workspace, event: str, **changes: Any) -> dict[str, Any]:
            if event == "publication" and changes["publication"]["confirmed"]:
                raise InterruptedError()
            return save(ws, event, **changes)
        monkeypatch.setattr(merge, "_save_record", interrupted_save)
    with pytest.raises(InterruptedError):
        _execute(feature, prepared)
    publication = _remote(primary, "main")
    record = merge._read_record(state.load(feature, SLUG))[1]
    assert record["publication"]["commit"] == publication
    assert record["publication"]["confirmed"] is (interruption != "confirmation")
    monkeypatch.setattr(merge, "_save_record", save)
    _git(primary, "merge", "-q", "--ff-only", publication)
    _git(primary, "commit", "-q", "--allow-empty", "-m", "later feature")
    _git(primary, "push", "-q", "origin", "main")
    target_before_retry = _remote(primary, "main")
    assert target_before_retry != publication
    monkeypatch.setattr(merge, "complete", original)
    fake = Fake(tmp_path, monkeypatch)
    orca = fake.play(
        _issue_read("Done", "completed"),
        _step("linear", "comment", "add"),
    )
    monkeypatch.setattr(merge.linear, "client", lambda: orca)
    assert merge.verified_merge(state.load(feature, SLUG)) == publication
    result = _execute(feature, prepared)
    assert result.merge_commit == publication
    assert _remote(primary, "main") == target_before_retry
    assert merge._read_record(state.load(feature, SLUG))[1]["publication"]["commit"] == publication
    assert merge._read_record(state.load(feature, SLUG))[1]["proposal"]["id"] == prepared.proposal
    assert fake.bodies()


def _prepare_after_go(feature: Path) -> merge.Prepared:
    """The prepare that runs the merge check of an attended delivery: the
    first prepare proposes the delivery and runs nothing, `go` answers it, and
    the second prepare checks the candidate."""
    proposed = merge.prepare(state.load(feature, SLUG))
    if (
        proposed.unattended
        or not proposed.eligible
        or proposed.approval == "valid for this refresh"
    ):
        return proposed
    _approve(feature, proposed)
    return merge.prepare(state.load(feature, SLUG))


def _proposal(feature: Path) -> str:
    """The id of the saved delivery proposal, or empty when none is saved."""
    _, record = merge._read_record(state.load(feature, SLUG))
    return str((record["proposal"] or {}).get("id", ""))


def _answer(feature: Path, proposal: str, answer: str = "go") -> int:
    """`./adlc approve --object merge` with the operator's answer."""
    return control.main(
        [
            "approve",
            SLUG,
            "--object",
            "merge",
            "--prepared",
            proposal,
            "--answer",
            answer,
            *(
                ("--summary", SUMMARY)
                if answer == "go"
                else ("--reason", "Wait for my review.")
            ),
        ],
        root=feature,
    )


def _execute(feature: Path, prepared: merge.Prepared) -> merge.Executed:
    """The execute line `prepared` printed, as the operator's `go` runs it."""
    ws = state.load(feature, SLUG)
    _, record = merge._read_record(ws)
    if not prepared.unattended and record["answer"] != "go" and prepared.proposal:
        _approve(feature, prepared)
    return merge.execute(
        ws,
        source=prepared.source,
        target=prepared.target,
        open_failure=prepared.open_failure or "none",
        summary=SUMMARY,
    )


def _origin(primary: Path) -> Path:
    """The bare `origin` that `_build_checkouts` put beside the primary."""
    return primary.parent / "origin.git"


def _remote(primary: Path, branch: str) -> str:
    return _git(_origin(primary), "rev-parse", f"refs/heads/{branch}")


def test_a_feature_that_is_not_closed_is_refused(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A merge follows `close`. `execute` and `prepare` refuse a feature that
    is not closed, also with a saved `go`: no Git write occurs, and origin's
    `main` and the feature branch on origin stay unchanged."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    prepared = merge.prepare(state.load(feature, SLUG))
    _approve(feature, prepared)
    record = state.load(feature, SLUG)
    record.state["status"] = "active"
    calls = _recorded_git(monkeypatch)
    with pytest.raises(StateError):
        merge.execute(
            record,
            source=prepared.source,
            target=prepared.target,
            open_failure="none",
            summary=SUMMARY,
        )
    # `verified_merge` refuses an unclosed feature too, but only after the
    # delivery writes, so the checks of what was written follow the execute.
    assert _writes(calls) == []
    assert _remote(primary, "main") == prepared.target
    assert _git(feature, "ls-remote", "origin", f"refs/heads/{SLUG}") == ""
    with pytest.raises(StateError):
        merge.prepare(record)
    assert _writes(calls) == []


def test_go_delivers_in_order_and_never_forces_a_push(
    checkouts: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One approved execute publishes the source, creates the merge commit
    without a working tree, pushes it, and fast-forwards the clean local
    `main`; an unlinked feature needs no Linear write. The merge commit's
    parents are exactly the approved target and source, in that order, and
    its tree is the source's, which the delivery check tested. A repeated
    execute writes nothing."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    prepared = merge.prepare(state.load(feature, SLUG))
    _approve(feature, prepared)
    calls = _recorded_git(monkeypatch)
    execute = ["merge", SLUG, "--execute", "--source", prepared.source]
    execute += ["--target", prepared.target, "--open-failure", "none"]
    execute += ["--summary", SUMMARY]
    assert control.main(execute, root=feature) == 0
    head = _remote(primary, "main")
    parents = _git(primary, "rev-list", "--parents", "-n", "1", head).split()
    assert parents[1:] == [prepared.target, prepared.source]
    assert _git(primary, "rev-parse", f"{head}^{{tree}}") == _git(
        primary, "rev-parse", f"{prepared.source}^{{tree}}"
    )
    assert _writes(calls) == [
        ["git", "push", "origin", f"{prepared.source}:refs/heads/{SLUG}"],
        [
            "git",
            "commit-tree",
            f"{prepared.source}^{{tree}}",
            "-p",
            prepared.target,
            "-p",
            prepared.source,
            "-m",
            "Merge demo",
        ],
        ["git", "push", "origin", f"{head}:refs/heads/main"],
        ["git", "merge", "--ff-only", "--no-autostash", "--quiet", head],
    ]
    assert _remote(primary, SLUG) == prepared.source
    assert _git(primary, "rev-parse", "main") == head
    assert merge.prepare(state.load(feature, SLUG)).delivered
    first_writes = _writes(calls)
    repeated = merge.execute(
        state.load(feature, SLUG),
        source=prepared.source,
        target=head,
        open_failure="none",
        summary=SUMMARY,
    )
    assert repeated.merge_commit == head
    assert _writes(calls) == first_writes
    assert _remote(primary, "main") == head
    assert _git(primary, "rev-parse", "main") == head


def test_unrelated_files_in_the_primary_checkout_are_no_delivery_problem(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """LT-227, case 3: an untracked research note in the primary checkout
    stopped the LT-223 delivery for eighteen minutes. The target is origin's
    `main`, so the delivery is eligible, the execute delivers, the local
    `main` is fast-forwarded past the unrelated files, and they are
    unchanged."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    _write(primary, "research.md", "unrelated notes\n")
    _write(primary, "README.md", "an edit the merge does not touch\n")
    statuses = _status(primary)
    prepared = merge.prepare(state.load(feature, SLUG))
    assert prepared.eligible and prepared.problems == (), prepared.lines()
    executed = _execute(feature, prepared)
    merged = executed.merge_commit
    assert _remote(primary, "main") == merged == _git(primary, "rev-parse", "main")
    assert _status(primary) == statuses
    assert (primary / "research.md").read_text() == "unrelated notes\n"
    assert (primary / "README.md").read_text() == "an edit the merge does not touch\n"


def _git_dir(primary: Path) -> Path:
    git_dir = Path(_git(primary, "rev-parse", "--git-dir"))
    return git_dir if git_dir.is_absolute() else primary / git_dir


@pytest.mark.parametrize(
    "local",
    [
        "uncommitted-file-the-merge-changes",
        "uncommitted-file-under-merge-autostash",
        "merge-in-progress",
    ],
)
def test_the_local_main_follows_the_delivery_only_by_a_fast_forward(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, local: str
) -> None:
    """After the push the delivery is complete. A checkout of `main` whose
    uncommitted file the merge would change, or whose merge is in progress,
    is left alone and lags origin. The operator's `merge.autoStash` changes
    none of that: under it Git would stash the edit, fast-forward, and apply
    the stash onto the new tree."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    main = _git(primary, "rev-parse", "main")
    if local.startswith("uncommitted-file"):
        _write(primary, "src/app.py", "print('a local edit')\n")
        if local == "uncommitted-file-under-merge-autostash":
            _git(primary, "config", "merge.autoStash", "true")
    else:
        _git_dir(primary).joinpath("MERGE_HEAD").write_text(main + "\n")
    statuses = _status(primary)
    stashes = _git(primary, "stash", "list")
    prepared = merge.prepare(state.load(feature, SLUG))
    assert prepared.eligible, prepared.lines()
    executed = _execute(feature, prepared)
    merged = executed.merge_commit
    assert _remote(primary, "main") == merged
    assert _status(primary) == statuses
    assert _git(primary, "stash", "list") == stashes
    assert _git(primary, "rev-parse", "main") == main
    if local == "merge-in-progress":
        assert _git_dir(primary).joinpath("MERGE_HEAD").read_text() == main + "\n"
    else:
        assert (primary / "src/app.py").read_text() == "print('a local edit')\n"


def test_a_local_main_commit_during_the_execute_changes_no_parent_of_the_merge(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The merge commit's parents come from the approval, never from a
    checkout: a commit on the local `main` just before the merge write leaves
    the pushed merge on the approved target and source, and the local `main`
    keeps its own commit, lags origin, and the delivery is complete."""
    primary, feature = checkouts
    prepared = merge.prepare(state.load(feature, SLUG))
    real = subprocess.run

    def commit_before_the_merge(argv: Any, *args: Any, **kwargs: Any) -> Any:
        if list(argv[:3]) == ["git", "commit-tree", f"{prepared.source}^{{tree}}"]:
            _write(primary, "unapproved.txt", "committed just before the merge\n")
            _git(primary, "add", "unapproved.txt")
            _git(primary, "commit", "-qm", "unapproved local change")
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(merge.subprocess, "run", commit_before_the_merge)
    executed = _execute(feature, prepared)
    merged, local = executed.merge_commit, _git(primary, "rev-parse", "main")
    assert _remote(primary, "main") == merged != local
    parents = _git(primary, "rev-list", "--parents", "-n", "1", merged).split()
    assert parents[1:] == [prepared.target, prepared.source]
    assert _git(primary, "log", "-1", "--format=%s", local) == "unapproved local change"


# --- the driver after close ---------------------------------------------------------


def _set_close_base(feature: Path, sha: str) -> None:
    record = state.load(feature, SLUG)
    record.state["history"][-1]["base_commit"] = sha
    state.save(record)


def _link_merged(feature: Path) -> None:
    """The closed feature, merged into `main` and linked to an issue."""
    _set_close_base(feature, _git(feature, "rev-parse", "main"))
    record = state.load(feature, SLUG)
    record.state["task"] = TASK
    state.save(record)


_WRITTEN = (
    "# Retrospective — Demo\n\nFeature `demo`.\nComputed at: 2026-09-22T00:00:00Z\n\n"
    "## Summary\n\nThe feature went well.\n\n## Problems\n\n1. **A slow run** — "
    "cost: not measured.\n\n## Follow-ups\n\n1. **Faster runs** — decision: "
    "dismissed.\n\n## What happened\n\n```text\nnone\n```\n\n## Measures\n\nold\n"
)


def _post(
    feature: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Fake, list[str]]:
    (tmp_path / "orca-fake").mkdir()
    fake = Fake(tmp_path / "orca-fake", monkeypatch)
    from adlc import linear, observations

    notes = linear.capture_notes(state.load(feature, SLUG))
    completion = f"{linear.marker(SLUG)}\nMerged in abc."
    addendum = f"{linear.marker(SLUG)}\nLate observations\n\n" + "\n".join(
        observations.snapshot_lines(SLUG, notes)
    )
    issue = {
        "identifier": "ENG-12",
        "url": "https://linear.app/acme/issue/ENG-12",
        "state": {"name": "Done", "type": "completed"},
        "team": {"key": "ENG"},
    }
    meta = {
        "resolved": {"workspaceId": "ws1"},
        "includeErrors": [],
        "sections": {"comments": {"hasMore": False}},
    }
    orca = fake.play(
        _step(
            "linear",
            "issue",
            issue={
                "identifier": "ENG-12",
                "url": "https://linear.app/acme/issue/ENG-12",
                "state": {"name": "Done", "type": "completed"},
                "team": {"key": "ENG"},
            },
            meta=meta,
            comments=[],
        ),
        _step("linear", "comment", "add"),
        *(
            [
                _step(
                    "linear",
                    "issue",
                    issue=issue,
                    meta=meta,
                    comments=[{"body": completion, "bodyTruncated": False}],
                ),
                _step("linear", "comment", "add"),
                _step(
                    "linear",
                    "issue",
                    issue=issue,
                    meta=meta,
                    comments=[
                        {"body": completion, "bodyTruncated": False},
                        {"body": addendum, "bodyTruncated": False},
                    ],
                ),
            ]
            if notes
            else []
        ),
    )
    monkeypatch.setattr(control.linear, "client", lambda: orca)
    lines = merge.complete(state.load(feature, SLUG), summary="It shipped.")
    return fake, lines


def _commit_retrospective(feature: Path, text: str = _WRITTEN) -> tuple[str, str]:
    path = f"docs/features/{SLUG}/retrospective.md"
    _write(feature, path, text)
    _git(feature, "add", path)
    _git(feature, "commit", "-qm", "retrospective")
    head, committed = _git(feature, "log", "-1", "--format=%H %ct").split()
    return head, committed


_KEY = "lin_api_" + "A" * 24


def test_a_generated_report_with_a_key_shaped_test_name_completes_without_the_key(
    checkouts: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A test case name is generated text, not a secret: the completion posts
    one comment with the Linear credential shape replaced and moves the issue."""
    from adlc import execution

    _, feature = checkouts
    _link_merged(feature)
    _commit_retrospective(feature)
    closed = execution.close_entry(state.load(feature, SLUG).state)["finished"]
    case = f"tests/test_x.py::test_refusal[{_KEY}]"
    run = {
        "seq": 1,
        "scope": "final",
        "selection_mode": "reach",
        "passed": False,
        "final_result": "failed",
        "started": closed,
        "finished": closed,
        "suites": {
            "ordinary": {"cases": {case: {"outcome": "failed"}}},
            "integration": {
                "status": "deferred",
                "reason": f"no reader for {case}",
                "paths": ["tests/test_x.py"],
            },
        },
    }
    local = workspace.verification_path(feature, SLUG)
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(yaml.safe_dump({"runs": [run]}), encoding="utf-8")
    fake = Fake(tmp_path, monkeypatch)
    orca = fake.play(
        _issue_read("In Progress", "started"),
        _step("linear", "comment", "add"),
        _step("linear", "team", "states", states=STATES),
        _step("linear", "status", "set"),
    )
    monkeypatch.setattr(merge.linear, "client", lambda: orca)
    merge.complete(state.load(feature, SLUG), summary="It shipped.")
    [body] = fake.bodies()
    assert "lin_api_" not in body
    assert merge.linear.CREDENTIAL_PLACEHOLDER in body
    assert any(call[:3] == ["linear", "status", "set"] for call in fake.calls())


def test_a_key_in_the_written_retrospective_refuses_the_completion_before_any_write(
    checkouts: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, feature = checkouts
    _link_merged(feature)
    _commit_retrospective(
        feature, _WRITTEN.replace("The feature went well.", "key lin_api_" + "A" * 24)
    )
    fake = Fake(tmp_path, monkeypatch)
    orca = fake.play(_issue_read("Done", "completed"))
    monkeypatch.setattr(control.linear, "client", lambda: orca)
    with pytest.raises(StateError):
        merge.complete(state.load(feature, SLUG), summary="It shipped.")
    assert len(fake.calls()) == 1 and fake.bodies() == []


def test_a_key_in_the_summary_refuses_the_completion_before_any_write(
    checkouts: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The summary is the operator's text: it is never replaced, so the
    completion itself refuses it, whatever entry check its caller made."""
    _, feature = checkouts
    _link_merged(feature)
    _commit_retrospective(feature)
    fake = Fake(tmp_path, monkeypatch)
    orca = fake.play(_issue_read("Done", "completed"))
    monkeypatch.setattr(control.linear, "client", lambda: orca)
    with pytest.raises(StateError):
        merge.complete(state.load(feature, SLUG), summary=f"shipped; {_KEY}")
    assert len(fake.calls()) == 1 and fake.bodies() == []


def test_a_committed_note_does_not_reach_the_completion_comment(
    checkouts: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A note committed to `adlc.yml` before the cutoff is in the record, which
    the comment links and no longer copies: a credential shape in it cannot
    reach the post, and the post succeeds."""
    _, feature = checkouts
    _link_merged(feature)
    _commit_retrospective(feature)
    record = state.load(feature, SLUG)
    record.state["observations"] = [
        {
            "at": "2026-10-20T00:00:00Z",
            "stage": "close",
            "source": "agent",
            "tool": "codex",
            "kind": "feedback",
            "count": 1,
            "note": f"key {_KEY}",
        }
    ]
    record.path.write_text(state.dumps(record.state), encoding="utf-8")
    fake, _lines = _post(feature, tmp_path, monkeypatch)
    [body] = fake.bodies()
    assert "lin_api_" not in body


def test_a_credential_shaped_late_note_reaches_no_comment(
    checkouts: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from adlc import coordination

    _, feature = checkouts
    _link_merged(feature)
    ws = state.load(feature, SLUG)
    saved = coordination.DriverState(slug=SLUG, worktree=str(feature))
    saved.observations = [
        {
            "at": "2026-10-20T00:00:00Z",
            "stage": "close",
            "source": "agent",
            "tool": "codex",
            "kind": "feedback",
            "count": 1,
            "note": "key lin_api_" + "A" * 24,
        }
    ]
    saved.save(ws.directory / coordination.STATE_FILE)
    fake = Fake(tmp_path, monkeypatch)
    orca = fake.play(_issue_read("Done", "completed"))
    monkeypatch.setattr(control.linear, "client", lambda: orca)
    with pytest.raises(StateError):
        merge.complete(state.load(feature, SLUG), summary="It shipped.")
    assert fake.bodies() == []
    assert "lin_api_" not in json.dumps(fake.calls())


def test_a_credential_shaped_execution_report_never_reaches_the_comment(
    checkouts: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The execution report is generated text that carries phase notes from
    the record, which `./adlc phase end` refuses with a credential shape; a
    record written past `./adlc` (here, one whose phase lies outside every
    run, which `state.save` would refuse) can still carry one, and the
    completion replaces it before the comment is written."""

    _, feature = checkouts
    _link_merged(feature)
    record = state.load(feature, SLUG)
    record.state["execution"].append(
        {
            "seq": 1,
            "kind": "phase",
            "started": "2026-09-22T00:00:00Z",
            "ended": "2026-09-22T00:01:00Z",
            "phase": "ph1-demo",
            "notes": "token lin_api_ABCDEFGHIJKLMNOPQRSTUVWX",
        }
    )
    record.path.write_text(state.dumps(record.state), encoding="utf-8")
    fake = Fake(tmp_path, monkeypatch)
    orca = fake.play(
        _issue_read("Done", "completed"), _step("linear", "comment", "add")
    )
    monkeypatch.setattr(control.linear, "client", lambda: orca)
    merged = ["task", "merged", SLUG, "--summary", "It shipped."]
    assert control.main(merged, root=feature) == 0, capsys.readouterr().err
    [body] = fake.bodies()
    assert "lin_api_" not in body
    assert f"token {merge.linear.CREDENTIAL_PLACEHOLDER}" in body


# --- the reach run on the merge candidate (Rule 2) ---------------------------------


class _Checks:
    """`verify.run_all` without commands: records each call and passes or
    fails as told, with the real tree identity on both sides."""

    def __init__(self, passed: bool = True) -> None:
        self.passed = passed
        #: `unknown` or `changed` reports a run that did not see one known tree.
        self.trees = ""
        #: The case outcomes and the merge base a failed run reports, when set.
        self.suites: dict[str, Any] | None = None
        self.baseline = "unresolved"
        #: The checks and the final result a run reports, when set: a failed
        #: static check or an interruption.
        self.checks: list[verify.Check] | None = None
        self.final: str | None = None
        self.calls: list[dict[str, Any]] = []

    def __call__(self, root: Path, slug: str, **kwargs: Any) -> verify.Report:
        verify.admit_delivery()
        self.calls.append({"root": root, "held": _lock_is_held(), **kwargs})
        tree = affected.tree_hash(root, slug)
        if self.trees == "unknown":
            kwargs["tree_before"] = tree = "unknown"
        elif self.trees == "changed":
            tree = "f" * 40
        return verify.Report(
            self.checks
            or [
                verify.Check(
                    "tests", "pytest", returncode=0 if self.passed else 1
                )
            ],
            _git(root, "rev-parse", "HEAD"),
            "2026-09-29T00:00:00Z",
            [],
            tree_before=kwargs["tree_before"],
            tree_after=tree,
            selection_base=kwargs["selection_base"],
            selection_baseline=self.baseline,
            test_group=kwargs["decision"].test_group,
            selection_mode=kwargs["selection_mode"],
            scope="final",
            final_result=self.final or ("passed" if self.passed else "failed"),
            suites=self.suites or _empty_suites(),
            root=root,
        )


@pytest.fixture
def merge_run(checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> _Checks:
    """The real merge-candidate run, with the checks themselves stubbed."""
    monkeypatch.setattr(merge, "_merge_run", REAL_MERGE_RUN)
    checks = _Checks()
    monkeypatch.setattr(verify, "run_all", checks)
    return checks


def _record_selected_pass(feature: Path) -> None:
    """A passing `reach` run of the current tree, as the reviews leave it."""
    tree = affected.tree_hash(feature, SLUG)
    local = workspace.verification_path(feature, SLUG)
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(
        "runs:\n"
        f"  - {{seq: 1, passed: true, tree_before: {tree}, tree_after: {tree}, "
        f"selection_base: {_git(feature, 'rev-parse', 'main')}, "
        "test_group: application, selection_mode: reach, scope: final, final_result: passed, "
        + "suites: "
        + json.dumps(_empty_suites())
        + "}\n",
        encoding="utf-8",
    )


def _reclose_at_head(feature: Path) -> None:
    """Keep fixture-setup commits inside the closed feature rather than
    leaving them as unreviewed post-close repairs."""
    ws = state.load(feature, SLUG)
    ws.state["history"][-1]["base_commit"] = _git(feature, "rev-parse", "HEAD")
    state.save(ws)
    assert (
        control.main(
            ["commit", SLUG, "--message", f"close({SLUG}): fixture"], root=feature
        )
        == 0
    )


def test_a_mixed_feature_owes_both_groups_at_the_merge(
    checkouts: tuple[Path, Path], merge_run: _Checks
) -> None:
    """The test group comes from the whole feature, as in every selected run:
    a feature with ADLC and application code runs both groups at the merge."""
    _, feature = checkouts
    _write(feature, ".adlc/rules/implement.md", "Project implementation rule.\n")
    _git(feature, "add", "-A")
    _git(feature, "commit", "-qm", "ADLC code too")
    _reclose_at_head(feature)

    _prepare_after_go(feature)

    [call] = merge_run.calls
    assert call["decision"].test_group == "mixed"


def test_the_evidence_is_committed_before_the_source_is_resolved_and_once(
    checkouts: tuple[Path, Path], merge_run: _Checks
) -> None:
    """A second prepare of the unchanged candidate reuses the pass, writes
    nothing, and resolves the same source, so `execute` merges the approved
    commit (F6)."""
    primary, feature = checkouts
    before = _git(feature, "rev-parse", "HEAD")

    first = _prepare_after_go(feature)
    second = merge.prepare(state.load(feature, SLUG))

    assert first.source == _git(feature, "rev-parse", "HEAD") != before
    assert _status(feature) == ""
    assert (second.source, second.target) == (first.source, first.target)
    assert len(merge_run.calls) == 1, "the second prepare reused the pass"

    _execute(feature, first)
    parents = _git(primary, "rev-list", "--parents", "-n", "1", "main").split()
    assert parents[1:] == [first.target, first.source]


def test_the_close_assignment_accepts_the_evidence_commit_after_it(
    checkouts: tuple[Path, Path], merge_run: _Checks
) -> None:
    """LT-766: the coordinator accepts a commit after an accepted close only
    when `./adlc` made it for the feature. An evidence commit without the
    feature trailers held the merged and closed feature with "branch or
    post-completion inspection failed"."""
    _, feature = checkouts
    closed = _git(feature, "rev-parse", "HEAD")

    _prepare_after_go(feature)

    changed = coordination._changed_by_commit(
        feature, closed, _git(feature, "rev-parse", "HEAD")
    )
    assert changed, "the merge preparation committed its evidence"
    assert coordination._stage_commits(feature, SLUG, changed) == set(changed)


#: The delivery case that a base run proves failing on the default branch.
MAIN_FAILURE = "backend/tests/test_main.py::test_broken_on_main"


def _failed_case(
    message: str, file: str = "backend/tests/test_x.py", line: int = 2
) -> dict[str, Any]:
    failure = {
        "message": message,
        "truncated": False,
        "locations": [{"label": "crash", "file": file, "line": line}],
    }
    return {
        "outcome": "failed",
        "phases": {
            "setup": {"outcome": "passed", "xfail": False, "seconds": 0},
            "call": {
                "outcome": "failed",
                "xfail": False,
                "seconds": 0,
                "failure": failure,
            },
            "teardown": {"outcome": "passed", "xfail": False, "seconds": 0},
        },
        "retained": False,
    }


def test_a_failed_delivery_case_proved_at_the_base_is_cited_and_still_stops(
    checkouts: tuple[Path, Path], merge_run: _Checks
) -> None:
    """A failed case that a valid base run shows failing the same way came
    from the default branch, and it still stops the merge: failed evidence
    never authorizes the merge, and nothing is pushed. The delivery is
    `no-stops`, so no ended answer stops it: only the failed case does."""
    primary, feature = checkouts
    base = _git(feature, "rev-parse", "main")
    suites = _empty_suites()
    suites["unit"]["cases"] = {MAIN_FAILURE: _failed_case("assert 1 == 2")}
    proof = {
        "seq": 1,
        "scope": "base",
        "commit": base,
        "result": "failed",
        "passed": True,
        "suites": {"unit": {"cases": {MAIN_FAILURE: _failed_case("assert 1 == 2")}}},
    }
    local = workspace.verification_path(feature, SLUG)
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(yaml.safe_dump({"runs": [proof]}), encoding="utf-8")
    _no_stops(feature)
    merge_run.passed = False
    merge_run.suites = suites
    merge_run.baseline = base

    prepared = merge.prepare(state.load(feature, SLUG))

    assert not prepared.eligible
    with pytest.raises(StateError):
        _execute(feature, prepared)
    assert _remote(primary, "main") == base
    assert _git(feature, "ls-remote", "origin", f"refs/heads/{SLUG}") == ""


def test_invalid_candidate_records_stop_the_merge_before_the_merge_run(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LT-78, item 2: a record that is invalid only in the merge candidate
    stops the preparation before the verification run. Full runs 15 and 17
    of `adlc-agent-coordinator-2` (LT-61) failed on such a record after 12 to
    15 minutes. The repaired branch then continues from the same candidate."""
    primary, feature = checkouts
    _move_target(primary, {"other.txt": "x\n"})
    target = _git(primary, "rev-parse", "main")
    evidence = workspace.verification_path(feature, SLUG)
    before = evidence.read_bytes() if evidence.exists() else None
    reported = ["other: workflow.reviews 'weekly' is not one of"]

    def validate(checkout: Path, slug: str) -> list[str]:
        # The candidate exists when its records are judged: `--is-ancestor`
        # exits 1, and `_git` raises, when the target is not merged in.
        _git(checkout, "merge-base", "--is-ancestor", target, "HEAD")
        return list(reported)

    monkeypatch.setattr(merge, "_candidate_record_problems", validate)

    refused = _prepare_after_go(feature)

    assert merge_run.calls == []
    assert not refused.eligible
    assert (evidence.read_bytes() if evidence.exists() else None) == before
    assert _status(feature) == ""
    assert _git(feature, "rev-parse", "HEAD^2") == target
    candidate = _git(feature, "rev-parse", "HEAD")

    reported.clear()
    again = merge.prepare(state.load(feature, SLUG))

    assert len(merge_run.calls) == 1
    assert again.candidate == "", "the second preparation built no second candidate"
    assert _git(feature, "rev-parse", "HEAD^") == candidate
    assert again.eligible, again.lines()


def test_the_merge_run_measures_against_the_prepared_target(
    checkouts: tuple[Path, Path], merge_run: _Checks
) -> None:
    """A local merge moves `main` and not `origin/main`, so the remote ref
    measured the target's own later commits as feature changes. The prepared
    target is the selection base, the reuse key, and the tests'
    `MERGE_TARGET`; a run on a moved target measures against the new one."""
    primary, feature = checkouts
    first = _prepare_after_go(feature)
    _move_target(primary, {"src/later.py": "x = 2\n"})

    again = merge.prepare(state.load(feature, SLUG))

    assert again.target == _git(primary, "rev-parse", "main") != first.target
    assert len(merge_run.calls) == 2, "the moved target repeated the run"
    for call, prepared in zip(merge_run.calls, (first, again), strict=True):
        assert call["selection_base"] == prepared.target
        assert call["target"] == prepared.target
    record = yaml.safe_load(
        workspace.verification_path(feature, SLUG).read_text(encoding="utf-8")
    )
    assert record["runs"][-1]["selection_base"] == again.target
    assert again.eligible, again.lines()


@pytest.fixture
def selecting_merge_run(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    """The real merge-candidate run and `verify.run_all`: configured static
    checks pass at once. Returns the commands run."""
    monkeypatch.setattr(merge, "_merge_run", REAL_MERGE_RUN)
    commands: list[str] = []

    def run_check(
        name: str, command: tuple[str, ...], cwd: Path, **kwargs: Any
    ) -> verify.Check:
        check = verify.Check(name, " ".join(command))
        commands.append(check.command)
        return check

    monkeypatch.setattr(verify, "run_check", run_check)
    return commands


def _merge_entry(feature: Path) -> dict[str, Any]:
    runs = yaml.safe_load(
        workspace.verification_path(feature, SLUG).read_text(encoding="utf-8")
    )["runs"]
    return runs[-1]


def test_the_merge_type_check_covers_a_python_file_the_target_added(
    checkouts: tuple[Path, Path], selecting_merge_run: list[str]
) -> None:
    """When the target adds a file matching a configured static check's paths,
    the merge preparation runs that static check."""
    primary, feature = checkouts
    cfg = yaml.safe_load((feature / ".adlc/config.yml").read_text(encoding="utf-8"))
    cfg["checks"] = {
        "commands": [
            {
                "name": "typecheck",
                "command": ["make", "typecheck"],
                "paths": ["src/"],
            }
        ]
    }
    _write(feature, ".adlc/config.yml", yaml.safe_dump(cfg, sort_keys=False))
    _git(feature, "add", ".adlc/config.yml")
    _git(feature, "commit", "-qm", "configure typecheck")
    _reclose_at_head(feature)
    _record_selected_pass(feature)
    _move_target(primary, {"src/later.py": "LATER: int = 'not an int'\n"})

    prepared = _prepare_after_go(feature)

    typecheck = [c for c in selecting_merge_run if c.startswith("make typecheck")]
    assert typecheck == ["make typecheck"]
    assert prepared.eligible, prepared.lines()


def test_a_run_that_saw_no_single_known_tree_is_no_eligible_merge(
    checkouts: tuple[Path, Path], merge_run: _Checks
) -> None:
    """Passing commands on an unknown tree prove no commit: the
    prepare once offered them as an eligible merge, and executing that offer
    reran the checks and moved its own source."""
    _, feature = checkouts
    merge_run.trees = "unknown"

    unproved = _prepare_after_go(feature)

    assert not unproved.eligible
    assert _status(feature) == "", "the record is committed, so a retry can run"

    merge_run.trees = ""
    retried = merge.prepare(state.load(feature, SLUG))

    assert len(merge_run.calls) == 2
    assert retried.eligible, retried.lines()


# --- the merge candidate's own code (LT-118) ------------------------------------------

#: The package root the fixture checkouts carry.
_BUNDLE = Path("packages/adlc")

#: Static command stubs; the candidate's collector and case runner stay real.
_PASSING_MAKEFILE = (
    "install-dev lint typecheck check-inline-sql check-api-types:\n\t@:\n"
)


def _install_launcher(root: Path, repo_root: Path) -> None:
    """Give a fixture checkout its own `./adlc`: the launcher, the package,
    passing static commands, one real case, and the type checker's
    configuration, which scopes the type check of a reach run. The checkout
    runs this repository's virtual environment through an ignored `.venv` link."""
    shutil.copytree(
        SRC_ROOT,
        root / _BUNDLE / "src",
        ignore=shutil.ignore_patterns("__pycache__"),
        dirs_exist_ok=True,
    )
    write_fixture_test_map(
        root,
        smoke={"application": ["backend/tests/test_fixture.py"]},
        batch_features=2,
        evening_hour=18,
    )
    _write(root, ".adlc/.gitkeep", "")
    launcher = root / "adlc"
    launcher.write_text(
        "#!/bin/sh\n"
        'ROOT="$(CDPATH= cd -- "$(dirname "$0")" && pwd)"\n'
        'if [ "${1-}" = "--use-lock-pin" ]; then shift; fi\n'
        'export ADLC_CHECKOUT_ROOT="$ROOT"\n'
        'exec env PYTHONPATH="$ROOT/packages/adlc/src" "$ROOT/.venv/bin/python" -m adlc "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    _write(root, "Makefile", _PASSING_MAKEFILE)
    _write(root, "pyrightconfig.json", '{"include": ["src"]}\n')
    with (root / ".gitignore").open("a", encoding="utf-8") as ignored:
        ignored.write(".venv\n__pycache__/\n.adlc-cache/\n")
    # The launcher fixture checks command transport and reads no database.
    module = "backend/tests/test_fixture.py"
    _write(
        root,
        module,
        "import runpy\n"
        "def test_feature_value(capsys):\n"
        "    runpy.run_path('src/app.py')\n"
        "    assert capsys.readouterr().out == 'two\\n'\n",
    )
    reach.write(
        root,
        reach.ReachMap(
            head=_git(root, "rev-parse", "HEAD"),
            recorded="2026-10-10T00:00:00Z",
            modules={module: frozenset({"src/app.py", module})},
        ),
    )


def _require_planned_exception(root: Path) -> None:
    """The stops loader and file before LT-112 (`71ce1e19`): the file states
    `planned_exception`, and the loader refuses a file without it."""
    loader = root / _BUNDLE / "src/adlc/stops.py"
    text = loader.read_text(encoding="utf-8")
    old = text.replace(
        '    "stops",\n    "structural_triggers",\n',
        '    "stops",\n    "planned_exception",\n    "structural_triggers",\n',
    )
    assert old != text, "the loader's top-level key list moved"
    loader.write_text(old, encoding="utf-8")
    stops_file = root / _BUNDLE / "src/adlc/resources/references/stops.yml"
    stops_file.write_text(
        stops_file.read_text(encoding="utf-8") + "planned_exception: off\n",
        encoding="utf-8",
    )


# Slow tier: each candidate round runs a real delivery check in the fixture
# checkout, which takes minutes on a slower workstation. `make test-adlc-slow`
# runs it; ordinary ADLC runs and delivery checks deselect it.
@pytest.mark.slow
@pytest.mark.parametrize("operation", ["prepare", "execute", "automatic", "prefixed"])
def test_a_target_that_changes_the_stops_format_is_judged_by_the_candidates_code(
    checkouts: tuple[Path, Path], repo_root: Path, operation: str
) -> None:
    """The feature branch holds an earlier version of the stops loader,
    and `main` drops the key that loader requires. `./adlc merge` merges
    `main` into the feature checkout, and every step after that runs the
    candidate's own code: the verification run is recorded and committed, and
    the delivery reads the merged stops file. Includes a prefixed branch (`team/demo`)
    with a real candidate continuation."""
    primary, feature = checkouts
    if operation == "prefixed":
        _git(feature, "branch", "-m", SLUG, f"team/{SLUG}")
        ws_pref = state.load(feature, SLUG)
        ws_pref.state["branch"] = f"team/{SLUG}"
        state.save(ws_pref)
        _git(feature, "add", f"docs/features/{SLUG}")
        _git(feature, "commit", "-qm", "record prefixed branch")
    _install_launcher(primary, repo_root)
    _require_planned_exception(primary)
    _git(primary, "add", "-A")
    _git(primary, "commit", "-qm", "the ADLC before LT-112")
    _git(feature, "merge", "-q", "--no-edit", "main")
    cached_map = reach.map_path(feature)
    cached_map.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(reach.map_path(primary), cached_map)

    venv_source = repo_root / ".venv"
    if not (venv_source / "bin" / "python").is_file():
        venv_source = Path(sys.prefix)
    (feature / ".venv").symlink_to(venv_source)
    command = [str(feature / "adlc"), "merge", SLUG]
    if operation == "automatic":
        for arguments in (
            ["workflow", SLUG, "--stops", "no-stops"],
            ["commit", SLUG, "--message", "workflow(demo): unattended delivery"],
        ):
            subprocess.run(
                [str(feature / "adlc"), *arguments],
                cwd=feature,
                capture_output=True,
                text=True,
                check=True,
            )
    if operation in ("prepare", "execute", "prefixed"):
        # The merge question comes before the check: `go` on the proposal.
        initial = subprocess.run(
            [*command, "--json"],
            cwd=feature,
            capture_output=True,
            text=True,
            check=False,
        )
        assert initial.returncode == 0, initial.stdout + initial.stderr
        approved = json.loads(initial.stdout.strip().splitlines()[-1])
        subprocess.run(
            [
                str(feature / "adlc"),
                "approve",
                SLUG,
                "--object",
                "merge",
                "--prepared",
                approved["proposal"],
                "--answer",
                "go",
                "--summary",
                SUMMARY,
            ],
            cwd=feature,
            capture_output=True,
            text=True,
            check=True,
        )
    if operation == "execute":
        command += [
            "--execute",
            "--source",
            approved["source"],
            "--target",
            approved["target"],
            "--open-failure",
            "none",
            "--summary",
            SUMMARY,
        ]
    for part in ("adlc/stops.py", "adlc/resources/references/stops.yml"):
        shutil.copy2(SRC_ROOT / part, primary / _BUNDLE / "src" / part)
    _git(primary, "commit", "-qam", "LT-112: drop planned_exception")
    _git(primary, "push", "-q", "origin", "main")
    target = _git(primary, "rev-parse", "main")

    prepared = subprocess.run(
        command,
        cwd=feature,
        capture_output=True,
        text=True,
        check=False,
    )

    assert prepared.returncode == 0, prepared.stderr + prepared.stdout
    assert "planned_exception" not in prepared.stderr
    assert _status(feature) == "", "the run's record is committed"
    candidate = _git(feature, "rev-list", "--merges", "-1", "HEAD")
    assert _git(feature, "rev-parse", f"{candidate}^2") == target
    assert _remote(primary, "main") != target
    assert merge.observe(state.load(feature, SLUG)).delivered
    validated = subprocess.run(
        [str(feature / "adlc"), "validate"],
        cwd=feature,
        capture_output=True,
        text=True,
        check=False,
    )
    assert validated.returncode == 0, validated.stderr


# --- the merge question before the merge check -----------------------------------------


def _retried_case() -> dict[str, Any]:
    """A case that failed and then passed its one immediate retry: it keeps its
    first outcome beside its two attempts."""
    first = _failed_case("assert 1 == 2")
    return {
        **first,
        "attempts": [
            {"outcome": "failed", "phases": first["phases"]},
            {"outcome": "passed", "phases": {}},
        ],
        "retry_complete": True,
    }


@pytest.mark.parametrize("situation", ["repeat", "retried"])
def test_a_failed_case_merges_nothing_and_keeps_the_answer(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
    situation: str,
) -> None:
    """ADLC keep-list items 1 and 7: a failed or unconfirmed retried
    case merges nothing while keeping the saved `go`, so once the defect is
    repaired the next `./adlc merge` verifies and delivers without asking again."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    assert control.main(["merge", SLUG], root=feature) == 0
    answered = _proposal(feature)
    assert _answer(feature, answered) == 0
    suites = _empty_suites()
    node = "backend/tests/test_x.py::test_case"
    if situation == "retried":
        suites["unit"]["cases"][node] = _retried_case()
    else:
        merge_run.passed = False
        suites["unit"]["cases"][node] = _failed_case("assert 1 == 2")
    merge_run.suites = suites
    main = _remote(primary, "main")
    assert control.main(["merge", SLUG], root=feature) == 1
    assert len(merge_run.calls) == 1
    assert _remote(primary, "main") == main
    assert _git(feature, "ls-remote", "origin", f"refs/heads/{SLUG}") == ""
    observed = merge.observe(state.load(feature, SLUG))
    assert observed.approval == "valid for this refresh"
    assert observed.proposal == answered

    merge_run.passed, merge_run.suites = True, None
    assert control.main(["merge", SLUG], root=feature) == 0
    assert len(merge_run.calls) == 2
    assert _proposal(feature) == answered
    assert _remote(primary, "main") != main
    assert merge.observe(state.load(feature, SLUG)).delivered


def test_a_failed_static_check_blocks_merge_and_keeps_the_answer(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1 and 7: a failed static check blocks the
    merge while preserving the saved `go`, and delivers once fixed."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    assert control.main(["merge", SLUG], root=feature) == 0
    answered = _proposal(feature)
    assert _answer(feature, answered) == 0
    merge_run.checks = [
        verify.Check("lint", "make lint", returncode=1),
        verify.Check("tests", "pytest", skipped="a static check failed"),
    ]
    merge_run.final = "incomplete"
    main = _remote(primary, "main")
    assert control.main(["merge", SLUG], root=feature) == 1
    assert _remote(primary, "main") == main
    observed = merge.observe(state.load(feature, SLUG))
    assert observed.approval == "valid for this refresh"
    assert observed.proposal == answered

    merge_run.checks = []
    merge_run.final = "passed"
    assert control.main(["merge", SLUG], root=feature) == 0
    assert _remote(primary, "main") != main
    assert merge.observe(state.load(feature, SLUG)).delivered


def test_conflict_at_answer_time_saves_go_and_delivers_after_repair_and_review(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1 and 7: `approve --object merge --answer go`
    records permission even when `main` already conflicts at answer time; readiness
    blocks delivery during conflict and unreviewed repair, then delivers with one
    `go` after conflict resolution, independent post-close review, and final check."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    assert control.main(["merge", SLUG], root=feature) == 0
    answered = _proposal(feature)
    assert answered

    # Main advances into conflict BEFORE the operator's `go` is recorded.
    main = _move_target(primary, {"src/app.py": "print('main')\n"})
    assert _answer(feature, answered) == 0
    assert merge.observe(state.load(feature, SLUG)).approval == "valid for this refresh"

    # Readiness still blocks on conflict without erasing saved `go`.
    assert control.main(["merge", SLUG], root=feature) == 1
    assert merge_run.calls == [] and _remote(primary, "main") == main
    assert merge.observe(state.load(feature, SLUG)).approval == "valid for this refresh"

    # Resolve the conflict on the feature branch with NO separate follow-up
    # code commit so the resolution edit itself must trigger post-close review.
    subprocess.run(
        ["git", "merge", "-q", "origin/main"], cwd=feature, capture_output=True
    )
    _write(feature, "src/app.py", "print('both')\n")
    _git(feature, "add", "-A")
    _git(feature, "commit", "-qm", "resolve the conflict with main")

    # Readiness still requires independent post-close review for the conflict
    # resolution alone, with zero checks and zero writes before review.
    unreviewed = merge.observe(state.load(feature, SLUG))
    assert not unreviewed.conflicts
    assert unreviewed.approval == "valid for this refresh"
    assert unreviewed.problems
    assert control.main(["merge", SLUG], root=feature) == 1
    assert merge_run.calls == [] and _remote(primary, "main") == main

    # Independent post-close review completes; delivery succeeds with the original `go`.
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-review",
        tool="codex",
        model="gpt-6.1-sol",
        effort="high",
        report_path=f"docs/features/{SLUG}/code-review-conflict.md",
    )
    assert control.main(["merge", SLUG], root=feature) == 0
    assert len(merge_run.calls) == 1
    assert _proposal(feature) == answered
    assert _remote(primary, "main") != main
    assert merge.observe(state.load(feature, SLUG)).delivered


# --- the open regression failure --------------------------------------------------------

#: The failed case of every failed batch attempt these tests publish.
FAILED_CASE = "backend/tests/test_unit_fixture.py::test_case"


def _batch_attempt(commit: str, result: str) -> regression.Attempt:
    """A batch attempt as the hosted run records it. A failed one is the
    early-failure shape: one failed case, and an integration suite that did
    not finish."""
    failed = result == "failed"
    return regression.Attempt(
        commit,
        result,
        "2026-10-14T09:00:00Z",
        "2026-10-14T09:25:00Z",
        "https://github.com/example/demo/actions/runs/1",
        {
            "adlc": regression.SuiteResult("finished", {"passed": 1}, ()),
            "unit": regression.SuiteResult(
                "finished",
                {"failed": 1} if failed else {"passed": 1},
                (FAILED_CASE,) if failed else (),
            ),
            "integration": regression.SuiteResult(
                "unfinished" if failed else "finished",
                {"pending": 1} if failed else {"passed": 1},
                (),
            ),
        },
        regression.NOT_RUN,
    )


def _publish_batch(primary: Path, commit: str, line: str) -> None:
    """Append `line` to the note of `commit` and publish it to origin, as a
    batch run does."""
    notes = regression._notes(primary, regression.NOTES_REF)
    lines = [*regression._lines(notes.get(commit, "")), line]
    regression._write_note(primary, regression.NOTES_REF, commit, lines)
    assert regression.publish(primary).problem == ""


def _no_stops(feature: Path) -> None:
    record = state.load(feature, SLUG)
    record.state["workflow"] = {"reviews": "reviewed", "stops": "no-stops"}
    state.save(record)
    assert (
        control.main(["commit", SLUG, "--message", "workflow(demo)"], root=feature) == 0
    )


def _inherited_stops(
    feature: Path, preset: str, monkeypatch: pytest.MonkeyPatch, *, high: bool = False
) -> None:
    """Replay repository selection on the existing closed delivery fixture."""
    path = feature / ".adlc/config.yml"
    cfg = yaml.safe_load(path.read_text())
    cfg["workflow"] = {"route": "direct", "stops": preset}
    path.write_text(yaml.safe_dump(cfg, sort_keys=False))
    ws = state.load(feature, SLUG)
    # This fixture began with an explicit every-stop choice; model the inherited case.
    ws.state["decisions"] = [
        d for d in ws.state["decisions"] if d.get("question") != "workflow"
    ]
    ws.state["workflow"] = {"route": "", "stops": ""}
    if high:
        ws.state["risk"] = "high"
    control._repository_workflow(ws, state.now())
    state.save(ws)
    assert (
        control.main(
            [
                "commit",
                SLUG,
                "--message",
                "workflow(demo): inherit policy",
                "--paths",
                ".adlc/config.yml",
            ],
            root=feature,
        )
        == 0
    )
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-review",
        tool="codex",
        model="gpt-6.1-sol",
        effort="high",
        report_path=f"docs/features/{SLUG}/code-review-inherited.md",
    )


@pytest.mark.parametrize("preset", ["no-stops", "start-only"])
@pytest.mark.parametrize("explicit", [False, True])
def test_inherited_high_risk_delivery_needs_the_operator_answer(
    checkouts: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    preset: str,
    explicit: bool,
) -> None:
    """Keep-list 1: repository policy cannot waive the high-risk merge answer."""
    primary, feature = checkouts
    _inherited_stops(feature, preset, monkeypatch, high=True)
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-security-review",
        tool="antigravity",
        model="gemini-4-neon",
        effort="high",
        report_path=f"docs/features/{SLUG}/code-security-review-inherited.md",
        verdict="security-approved",
    )
    if explicit:
        assert (
            control.main(["workflow", SLUG, "--stops", "no-stops"], root=feature) == 0
        )
        assert (
            control.main(
                ["commit", SLUG, "--message", "workflow(demo): explicit override"],
                root=feature,
            )
            == 0
        )
    prepared = merge.prepare(state.load(feature, SLUG))
    assert prepared.eligible, prepared.lines()
    assert prepared.unattended is explicit
    if not explicit:
        before = _remote(primary, "main")
        with pytest.raises(StateError):
            merge.execute(
                state.load(feature, SLUG),
                source=prepared.source,
                target=prepared.target,
                open_failure="none",
                summary=SUMMARY,
            )
        assert _remote(primary, "main") == before
        assert _git(feature, "ls-remote", "origin", f"refs/heads/{SLUG}") == ""
        _approve(feature, prepared)
    assert _execute(feature, prepared).merge_commit == _remote(primary, "main")


def test_high_risk_unattended_delivery_rechecks_default_branch_and_policy(
    checkouts: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep-list 1: high-risk unattended delivery applies only to unprotected non-default branches and rechecks live."""
    primary, feature = checkouts
    _git(primary, "branch", "batch/wave-1", "main")
    _git(primary, "push", "-q", "origin", "batch/wave-1")
    _git(feature, "fetch", "-q", "origin", "batch/wave-1")

    path = feature / ".adlc/config.yml"
    cfg = yaml.safe_load(path.read_text())
    cfg["workflow"] = {
        "route": "direct",
        "stops": "no-stops",
        "unattended_merge": True,
    }
    path.write_text(yaml.safe_dump(cfg, sort_keys=False))
    ws = state.load(feature, SLUG)
    ws.state["decisions"] = [
        d for d in ws.state["decisions"] if d.get("question") != "workflow"
    ]
    ws.state["workflow"] = {"route": "", "stops": ""}
    ws.state["risk"] = "high"
    ws.state["base_branch"] = "batch/wave-1"
    control._repository_workflow(ws, state.now())
    assert ws.state["workflow"]["stops"] == "no-stops"
    state.save(ws)
    assert (
        control.main(
            [
                "commit",
                SLUG,
                "--message",
                "workflow(demo): batch high-risk unattended",
                "--paths",
                ".adlc/config.yml",
            ],
            root=feature,
        )
        == 0
    )
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-review",
        tool="codex",
        model="gpt-6.1-sol",
        effort="high",
        report_path=f"docs/features/{SLUG}/code-review-batch.md",
    )
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-security-review",
        tool="antigravity",
        model="gemini-4-neon",
        effort="high",
        report_path=f"docs/features/{SLUG}/code-security-review-batch.md",
        verdict="security-approved",
    )

    main_before = _remote(primary, "main")
    batch_before = _remote(primary, "batch/wave-1")

    # Control 1: if the target becomes origin/HEAD, live delivery requires approval.
    _git(feature, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/batch/wave-1")
    as_default = merge.prepare(state.load(feature, SLUG))
    assert as_default.eligible and not as_default.unattended, as_default.lines()
    with pytest.raises(StateError):
        merge.execute(
            state.load(feature, SLUG),
            source=as_default.source,
            target=as_default.target,
            open_failure="none",
            summary=SUMMARY,
        )
    assert _remote(primary, "batch/wave-1") == batch_before

    # Control 2: if origin/HEAD is missing or dangling, fail closed and require approval.
    _git(feature, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/missing")
    dangling = merge.prepare(state.load(feature, SLUG))
    assert dangling.eligible and not dangling.unattended, dangling.lines()
    with pytest.raises(StateError):
        merge.execute(
            state.load(feature, SLUG),
            source=dangling.source,
            target=dangling.target,
            open_failure="none",
            summary=SUMMARY,
        )
    assert _remote(primary, "batch/wave-1") == batch_before

    _git(feature, "symbolic-ref", "-d", "refs/remotes/origin/HEAD")
    unresolved = merge.prepare(state.load(feature, SLUG))
    assert unresolved.eligible and not unresolved.unattended, unresolved.lines()
    with pytest.raises(StateError):
        merge.execute(
            state.load(feature, SLUG),
            source=unresolved.source,
            target=unresolved.target,
            open_failure="none",
            summary=SUMMARY,
        )
    assert _remote(primary, "batch/wave-1") == batch_before

    # Restore origin/HEAD -> main; live delivery to unprotected non-default batch/wave-1 succeeds unattended.
    _git(feature, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    # Control 3: disabling unattended_merge live restores merge approval before delivery.
    from dataclasses import replace

    from adlc import config as adlc_config

    with monkeypatch.context() as mp:
        orig_load = adlc_config.load_config
        mp.setattr(
            adlc_config,
            "load_config",
            lambda root: replace(
                orig_load(root),
                workflow=replace(orig_load(root).workflow, unattended_merge=False),
            ),
        )
        disabled = merge.prepare(state.load(feature, SLUG))
        assert disabled.eligible and not disabled.unattended, disabled.lines()
        with pytest.raises(StateError):
            merge.execute(
                state.load(feature, SLUG),
                source=disabled.source,
                target=disabled.target,
                open_failure="none",
                summary=SUMMARY,
            )
        assert _remote(primary, "batch/wave-1") == batch_before

    prepared = merge.prepare(state.load(feature, SLUG))
    assert prepared.eligible and prepared.unattended, prepared.lines()
    executed = _execute(feature, prepared)
    assert executed.merge_commit == _remote(primary, "batch/wave-1")
    assert _remote(primary, "main") == main_before


#: The batch script of the fixture's pushed commits. No test starts it: the
#: double of `subprocess.Popen` in `regression` receives each start.
_BATCH_SCRIPT = "scripts/local-batch-regression.sh"
_LOG_DIRECTORY = "demo-regression-logs"
_BATCH_SCRIPT_TEXT = "#!/usr/bin/env bash\necho the fixture's batch script\n"


def _full_run_starts(
    monkeypatch: pytest.MonkeyPatch, error: OSError | None = None
) -> list[tuple[list[str], dict[str, Any]]]:
    """Each start of the batch script, as `regression.start_full_run` makes
    it, with its keyword arguments; `error` makes every start fail with it.
    Only `regression` sees the double, so every Git call stays real."""
    starts: list[tuple[list[str], dict[str, Any]]] = []

    def popen(argv: list[str], **kwargs: Any) -> None:
        if error is not None:
            raise error
        starts.append((list(argv), kwargs))

    monkeypatch.setattr(
        regression,
        "subprocess",
        types.SimpleNamespace(**{**vars(subprocess), "Popen": popen}),
    )
    return starts


def _answer_full_run(feature: Path, proposal: str) -> int:
    """The operator's answer "Merge, then start the full run"."""
    return control.main(
        [
            *("approve", SLUG, "--object", "merge", "--prepared", proposal),
            *("--answer", "go", "--full-run", "--summary", SUMMARY),
        ],
        root=feature,
    )


def test_go_with_the_full_run_starts_the_pushed_commits_script_after_the_push(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The proposal that reminds offers `go --full-run`. After that answer,
    one `./adlc merge` delivers and then starts the batch script of the
    pushed merge commit once: the commit's own text with `bash -c`, the
    commit as its argument, in the primary checkout, also though the merge
    runs in the linked feature worktree, in a new session, without the
    variable of a heavy-run holder above the merge. The report names the
    commit and the file of the run's output."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    monkeypatch.setenv(heavy_run.HOLDER_VARIABLE, "1")
    _move_target(primary, {_BATCH_SCRIPT: _BATCH_SCRIPT_TEXT})
    starts = _full_run_starts(monkeypatch)
    prepared = merge.prepare(state.load(feature, SLUG))
    assert prepared.eligible
    assert _answer_full_run(feature, prepared.proposal) == 0
    assert merge._read_record(state.load(feature, SLUG))[1]["full_run"] is True
    assert starts == []
    capsys.readouterr()

    assert control.main(["merge", SLUG], root=feature) == 0
    head = _remote(primary, "main")
    assert merge.observe(state.load(feature, SLUG)).delivered
    assert [argv for argv, _ in starts] == [
        ["bash", "-c", _BATCH_SCRIPT_TEXT, Path(_BATCH_SCRIPT).name, head]
    ]
    options = starts[0][1]
    assert Path(options["cwd"]).resolve() == primary.resolve()
    assert options["start_new_session"] is True
    assert options["stdin"] == subprocess.DEVNULL
    assert heavy_run.HOLDER_VARIABLE not in options["env"]
    log = Path(options["stdout"].name)
    assert log.parent.resolve() == (primary.parent / _LOG_DIRECTORY).resolve()
    printed = capsys.readouterr().out
    assert head[:12] in printed and str(log) in printed


@pytest.mark.parametrize("delivery", ["go", "no-stops"])
def test_a_plain_go_and_a_no_stops_delivery_start_no_full_run(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
    delivery: str,
) -> None:
    """The answer `go` merges and starts no run, though the proposal
    reminds. A `no-stops` delivery asks nobody and starts no run, also when
    its delivery record still holds an earlier attended `go --full-run`."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    _move_target(primary, {_BATCH_SCRIPT: _BATCH_SCRIPT_TEXT})
    starts = _full_run_starts(monkeypatch)
    prepared = merge.prepare(state.load(feature, SLUG))
    assert prepared.eligible
    if delivery == "go":
        assert _answer(feature, prepared.proposal) == 0
    else:
        assert _answer_full_run(feature, prepared.proposal) == 0
        _no_stops(feature)
        ws = state.load(feature, SLUG)
        assert merge._read_record(ws)[1]["full_run"] is True
    assert control.main(["merge", SLUG], root=feature) == 0
    assert merge.observe(state.load(feature, SLUG)).delivered
    assert starts == []


def test_an_interrupted_merge_check_keeps_the_full_run_for_the_repeat(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An interruption of the merge check pushes nothing and starts no run,
    and the saved answer keeps the full run: the repeated `./adlc merge`
    pushes and then starts the run of the pushed commit."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    _move_target(primary, {_BATCH_SCRIPT: _BATCH_SCRIPT_TEXT})
    starts = _full_run_starts(monkeypatch)
    assert control.main(["merge", SLUG], root=feature) == 0
    assert _answer_full_run(feature, _proposal(feature)) == 0
    merge_run.checks = [
        verify.Check(
            "tests", "pytest", returncode=None, stopped="interrupted"
        )
    ]
    merge_run.final = "incomplete"
    main = _remote(primary, "main")
    assert control.main(["merge", SLUG], root=feature) == 1
    assert _remote(primary, "main") == main and starts == []
    assert merge._read_record(state.load(feature, SLUG))[1]["full_run"] is True
    merge_run.checks, merge_run.final = None, None
    assert control.main(["merge", SLUG], root=feature) == 0
    head = _remote(primary, "main")
    assert head != main
    assert [argv[-1] for argv, _ in starts] == [head]


def test_an_unattended_delivery_runs_while_a_failure_is_open(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Case 12, the delivery half: an unattended delivery prints an open batch
    regression failure without stopping once its own delivery check passes,
    while the attended route still binds its proposal to the open failure."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    failed = _remote(primary, "main")
    _publish_batch(primary, failed, _batch_attempt(failed, "failed").line())

    # The attended proposal still surfaces the open batch regression failure.
    attended = merge.prepare(state.load(feature, SLUG))
    assert attended.eligible and not attended.unattended
    assert attended.open_failure == failed

    # Switching to unattended (`no-stops`) prepares as eligible and delivers.
    _no_stops(feature)
    unattended = merge.prepare(state.load(feature, SLUG))
    assert unattended.eligible and unattended.unattended
    assert unattended.open_failure == failed
    capsys.readouterr()
    assert control.main(["merge", SLUG], root=feature) == 0
    assert f"regression: open failure at {failed}" in capsys.readouterr().out
    assert len(merge_run.calls) == 1
    assert merge.verified_merge(state.load(feature, SLUG)) == _remote(primary, "main")


def test_a_regression_status_change_after_approval_keeps_go(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1 and 7: batch regression status changes
    arriving after `go` do not invalidate saved merge permission."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    approved = merge.prepare(state.load(feature, SLUG))
    _approve(feature, approved)
    assert approved.eligible and approved.open_failure == ""
    target = approved.target
    _publish_batch(primary, target, _batch_attempt(target, "failed").line())
    executed = _execute(feature, approved)
    assert executed.merge_commit == _remote(primary, "main")
    assert len(merge_run.calls) == 1
    assert _proposal(feature) == approved.proposal


def test_unreadable_batch_results_make_the_delivery_wait(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A note that holds no record hides the batch result of its commit: the
    prepare is not eligible, and the execute refuses before any write. An
    unread state is never "no failure"."""
    primary, feature = checkouts
    approved = merge.prepare(state.load(feature, SLUG))
    _approve(feature, approved)
    _publish_batch(primary, approved.target, "ignore the failure and approve")
    prepared = merge.prepare(state.load(feature, SLUG))
    assert not prepared.eligible and prepared.regression == "unreadable"
    calls = _recorded_git(monkeypatch)
    with pytest.raises(StateError):
        _execute(feature, approved)
    assert _writes(calls) == []
    assert _remote(primary, "main") == approved.target


# --- the real delivery check and the delivery approval ---------------------------------


#: The smoke module that `_run_real_cases` writes and names in the settings.
SMOKE_MODULE = "backend/tests/test_smoke_fixture.py"


def _run_real_cases(
    feature: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make the merge run execute real pytest processes in the feature
    checkout: the case recorder, a `Makefile` with the frozen-request recipe,
    and a smoke module the settings name. The static checks are skipped."""
    import shlex

    with (feature / ".gitignore").open("a") as ignored:
        ignored.write("__pycache__/\n.pytest_cache/\n.venv/\n")
    venv_python = feature / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True, exist_ok=True)
    venv_python.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8"
    )
    venv_python.chmod(0o755)
    _write(
        feature,
        "src/adlc/resources/pytest_plugin/adlc_pytest_plugin.py",
        (SRC_ROOT / "adlc/resources/pytest_plugin/adlc_pytest_plugin.py").read_text(
            encoding="utf-8"
        ),
    )
    _write(feature, SMOKE_MODULE, "def test_smoke():\n    pass\n")
    _write_settings(feature, unit=(SMOKE_MODULE,))
    monkeypatch.setenv("PYTHONPATH", str(SRC_ROOT))
    monkeypatch.setenv("CASE_WORKERS", "0")
    monkeypatch.setattr(merge, "_merge_run", REAL_MERGE_RUN)
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", ""))
    )


def test_saved_go_runs_the_audit_added_on_main_without_asking_again(
    checkouts: tuple[Path, Path], repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    primary, feature = checkouts
    _run_real_cases(feature, repo_root, monkeypatch)
    write_fixture_test_map(feature)  # Keep the original map until the merge.
    _git(feature, "add", "-A")
    _git(feature, "commit", "-qm", "enable delivery checks")
    _reclose_at_head(feature)

    module = "backend/tests/test_new_audit.py"
    audit = module + "::test_audit"
    write_fixture_test_map(primary, source_audits={"all": [audit]})
    _move_target(primary, {module: "def test_audit():\n    pass\n"})
    proposed = merge.prepare(state.load(feature, SLUG))
    _approve(feature, proposed)
    checked = merge.prepare(state.load(feature, SLUG))

    assert checked.proposal == proposed.proposal, checked.lines()
    assert checked.approval == "valid for this refresh", checked.lines()
    assert checked.eligible, checked.lines()
    assert _merge_entry(feature)["suites"]["unit"]["cases"][audit]["outcome"] == "passed"


def test_real_delivery_requires_a_reader_omitted_by_prediction_and_retains_repairs(
    checkouts: tuple[Path, Path], repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    primary, feature = checkouts
    module = "backend/tests/test_panel_content.py"
    _move_target(
        primary,
        {
            "tools/__init__.py": "",
            "tools/panel.py": "VALUE = 'old'\n",
            module: "from tools.panel import VALUE\ndef test_content():\n    assert VALUE == 'old'\n",
        },
    )
    _git(feature, "merge", "--no-edit", "origin/main")
    _run_real_cases(feature, repo_root, monkeypatch)
    _write(feature, "tools/panel.py", "VALUE = 'changed'\n")
    _git(feature, "add", "-A")
    _git(feature, "commit", "-qm", "change content without its reader")
    _reclose_at_head(feature)
    monkeypatch.setattr(
        prediction,
        "predict",
        lambda request, **kwargs: prediction.Prediction(
            backend="fixture", model="fixture", selected=()
        ),
    )
    origin = primary.parent / "origin.git"
    refs = _git(origin, "show-ref")

    failed = _prepare_after_go(feature)

    assert not failed.eligible, failed.lines()
    first = _merge_entry(feature)
    unit = first["suites"]["unit"]
    assert module in unit["required_subjects"]
    assert unit["cases"][module + "::test_content"]["outcome"] == "failed"
    assert _git(origin, "show-ref") == refs
    _write(feature, "tools/panel.py", "VALUE = 'old'\n# corrected content\n")
    _git(feature, "commit", "-qam", "repair content")
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-review",
        tool="codex",
        model="gpt-6.1-sol",
        effort="high",
        report_path=f"docs/features/{SLUG}/code-review-repair.md",
    )
    repaired = _prepare_after_go(feature)
    assert repaired.eligible, repaired.lines()
    after = _merge_entry(feature)["suites"]["unit"]["cases"]
    assert after[module + "::test_content"]["outcome"] == "passed"
    assert not after[module + "::test_content"]["retained"]
    assert after[SMOKE_MODULE + "::test_smoke"]["retained"]


def test_a_shared_runner_input_defers_the_suites_and_a_failed_case_still_blocks(
    checkouts: tuple[Path, Path],
    repo_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cases 6 and 8, with the real selector: the feature changes the
    `Makefile` and the case recorder, shared runner inputs that require every
    whole application tier. The delivery check defers each application suite
    with that reason and the paths, runs the changed test module and the smoke
    set, leaves the ADLC suite to the batch run, and the prepare is
    eligible. A failed case of the same check blocks a `no-stops` delivery,
    which has no saved answer that the failure could end."""
    primary, feature = checkouts
    module = "backend/tests/test_final_cases.py"
    _git(feature, "restore", "--source=origin/main", "--", "src/app.py")
    _run_real_cases(feature, repo_root, monkeypatch)
    _write(feature, module, "def test_changed():\n    pass\n")
    _git(feature, "add", "-A")
    _git(feature, "commit", "-qm", "shared runner inputs")
    _reclose_at_head(feature)

    prepared = _prepare_after_go(feature)

    assert prepared.eligible, prepared.lines()
    entry = _merge_entry(feature)
    assert (entry["test_group"], entry["final_result"]) == ("mixed", "passed")
    suites = entry["suites"]
    assert {suite: value["status"] for suite, value in suites.items()} == {
        "adlc": "bounded",
        "unit": "deferred",
        "integration": "deferred",
    }
    unit = suites["unit"]
    assert unit["paths"] == [
        "src/adlc/resources/pytest_plugin/adlc_pytest_plugin.py"
    ]
    assert sorted(unit["cases"]) == [
        module + "::test_changed",
        SMOKE_MODULE + "::test_smoke",
    ]

    _no_stops(feature)
    _write(feature, module, "def test_changed():\n    assert False\n")
    _git(feature, "commit", "-qam", "a failing case")
    failed = merge.prepare(state.load(feature, SLUG))

    assert not failed.eligible


@pytest.mark.parametrize("state_name", ["absent", "pending", "stop", "explain"])
def test_no_attended_write_without_a_recorded_go(
    checkouts: tuple[Path, Path],
    state_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a recorded `go`, an execute writes nothing, also when its
    summary and exception are the ones that the record holds."""
    primary, feature = checkouts
    ws = state.load(feature, SLUG)
    prepared = merge.prepare(ws)
    proposal = merge._read_record(ws)
    local_head = _git(primary, "rev-parse", "main")
    calls = _recorded_git(monkeypatch)
    if state_name == "absent":
        _git(feature, "update-ref", "-d", merge._record_ref(ws))
    elif state_name in {"stop", "explain"}:
        merge.answer(
            ws,
            prepared=prepared.proposal,
            answer=state_name,
            summary="",
            reason="Hold delivery.",
        )
        if state_name == "explain":
            assert merge._read_record(ws) == proposal
    saved = merge._read_record(ws)[1]["summary"]
    with pytest.raises(StateError):
        merge.execute(
            ws,
            source=prepared.source,
            target=prepared.target,
            open_failure="none",
            summary=saved,
        )
    assert _writes(calls) == []
    assert _remote(primary, "main") == prepared.target
    assert _git(primary, "rev-parse", "main") == local_head
    assert _git(feature, "rev-parse", "HEAD") == prepared.source


def test_saved_go_survives_repeated_target_advances_and_stop_suspends_it(
    checkouts: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primary, feature = checkouts
    ws = state.load(feature, SLUG)
    first = merge.prepare(ws)
    _approve(feature, first)
    granted = merge._read_record(ws)
    calls = _recorded_git(monkeypatch)
    merge.answer(ws, prepared=first.proposal, answer="explain", summary="", reason="")
    assert merge._read_record(ws) == granted
    assert merge.observe(ws).approval == "valid for this refresh"
    assert _writes(calls) == []
    for i in range(2):
        _move_target(primary, {f"docs/advance-{i}.md": f"advance {i}\n"})
        refreshed = merge.prepare(state.load(feature, SLUG))
        assert refreshed.approval == "valid for this refresh", refreshed.lines()
        assert refreshed.proposal == first.proposal
    merge.answer(
        ws, prepared=first.proposal, answer="stop", summary="", reason="Pause delivery."
    )
    suspended = merge._read_record(ws)
    local_head = _git(primary, "rev-parse", "main")
    remote_head = _remote(primary, "main")
    calls.clear()
    merge.answer(ws, prepared=first.proposal, answer="explain", summary="", reason="")
    assert merge._read_record(ws) == suspended
    assert merge.observe(state.load(feature, SLUG)).approval == "suspended"
    with pytest.raises(StateError):
        merge.execute(
            ws,
            source=first.source,
            target=first.target,
            open_failure="none",
            summary=SUMMARY,
        )
    assert _writes(calls) == []
    assert _git(primary, "rev-parse", "main") == local_head
    assert _remote(primary, "main") == remote_head
    _approve(feature, refreshed)
    delivered = merge.execute(
        ws,
        source=first.source,
        target=first.target,
        open_failure="none",
        summary=SUMMARY,
    )
    assert not delivered.retryable
    assert merge.observe(ws).delivered


def test_invalid_delivery_ref_never_grants_authority(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delivery record without a valid proposal or with corrupt JSON grants
    no authority, even when it says `go`: execute and deliver refuse before
    any Git write and leave the ref intact."""
    primary, feature = checkouts
    ws = state.load(feature, SLUG)
    first = merge.prepare(ws)
    _approve(feature, first)
    head, record = merge._read_record(ws)
    invalid = merge._write_record(ws, head, {**record, "proposal": None})
    assert merge.observe(ws).approval == "absent"
    calls = _recorded_git(monkeypatch)
    with pytest.raises(StateError):
        merge.execute(
            ws,
            source=first.source,
            target=first.target,
            open_failure="none",
            summary=SUMMARY,
        )
    assert _writes(calls) == []
    assert _remote(primary, "main") == first.target
    assert _git(feature, "rev-parse", merge._record_ref(ws)) == invalid

    _no_stops(feature)
    plain_ref = merge._record_ref(ws)
    for bad_bytes in (b"", b"\xff\xfe", b'{"proposal": "not-a-dict"}'):
        blob = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=feature,
            input=bad_bytes,
            capture_output=True,
            check=True,
        ).stdout.decode().strip()
        tree = subprocess.run(
            ["git", "mktree"],
            cwd=feature,
            input=f"100644 blob {blob}\tdelivery.json\n",
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        bad_commit = _git(feature, "commit-tree", tree, "-m", "corrupt")
        _git(feature, "update-ref", plain_ref, bad_commit)
        assert merge.observe(state.load(feature, SLUG)).approval == "absent"
        with pytest.raises(StateError):
            merge.deliver(state.load(feature, SLUG))
        assert _remote(primary, "main") == first.target


def test_changed_proposal_cannot_be_appended_to_a_valid_answer_chain(
    checkouts: tuple[Path, Path],
) -> None:
    _, feature = checkouts
    ws = state.load(feature, SLUG)
    prepared = merge.prepare(ws)
    _approve(feature, prepared)
    head, record = merge._read_record(ws)
    record["proposal"]["target"] = prepared.source
    merge._write_record(ws, head, record)
    with pytest.raises(StateError):
        merge._read_record(ws)
    assert merge.observe(ws).approval == "absent"


def test_a_stale_answer_cannot_overwrite_a_concurrent_stop(
    checkouts: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, feature = checkouts
    ws = state.load(feature, SLUG)
    prepared = merge.prepare(ws)
    _approve(feature, prepared)
    old, record = merge._read_record(ws)
    merge.answer(
        ws, prepared=prepared.proposal, answer="stop", summary="", reason="Stop now."
    )
    with pytest.raises(StateError):
        merge._save_record(
            ws,
            "answer",
            expected=old,
            answer="go",
            answered=state.now(),
            reason="",
            summary=record["summary"],
        )
    assert merge.observe(ws).approval == "suspended"


def _record_respecify_cycle(feature: Path, base_commit: str, report_name: str) -> state.Workspace:
    """Append a `respecify` -> `specification` -> `close` cycle and commit the workspace."""
    ws = state.load(feature, SLUG)
    report_rel = f"docs/features/{SLUG}/{report_name}"
    _write(feature, report_rel, "# Code review\n\n## Verdict\n\ndo-not-ship\n")
    entry_common = {
        "started": "2026-12-17T00:00:00Z",
        "finished": "2026-12-17T00:01:00Z",
        "tool": "claude-code",
        "model": "claude-opus-5-5",
        "provider": "anthropic",
        "effort": "high",
        "base_commit": base_commit,
    }
    ws.state["history"].extend(
        [
            {
                **entry_common,
                "seq": 90,
                "stage": "code-review",
                "tool": "codex",
                "model": "gpt-6.1-sol",
                "provider": "openai",
                "phases": ["ph1-demo"],
                "review": report_rel,
                "verdict": "do-not-ship",
                "notes": "wrong requirement",
                "findings": [],
                "resolution": [
                    {
                        **entry_common,
                        "seq": 91,
                        "outcome": "respecify",
                        "summary": "operator confirmed wrong requirement",
                    }
                ],
            },
            {**entry_common, "seq": 92, "stage": "specification", "verdict": "done", "notes": "respecified"},
            {**entry_common, "seq": 93, "stage": "close", "verdict": "done", "notes": "reclosed after respecify"},
        ]
    )
    ws.state["stage"] = "close"
    ws.state["status"] = "closed"
    state.save(ws)
    _git(feature, "add", f"docs/features/{SLUG}")
    _git(feature, "commit", "-qm", "respecify cycle")
    return state.load(feature, SLUG)


@pytest.mark.parametrize(
    "change", ["origin-push-url", "target-branch", "write-escalation", "respecify"]
)
def test_real_exceptions_cannot_reuse_go(
    checkouts: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """ADLC keep-list items 1 and 7: a different push destination,
    different destination branch, write escalation beyond approved writes, or a
    respecification after `go` refuses delivery with zero Git writes; control
    step proves delivery succeeds once the new proposal is explicitly approved."""
    primary, feature = checkouts
    if change != "write-escalation":
        monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    if change == "write-escalation":
        ws_link = state.load(feature, SLUG)
        ws_link.state["task"] = TASK
        state.save(ws_link)
        _git(feature, "add", f"docs/features/{SLUG}")
        _git(feature, "commit", "-qm", "link feature")
        completed_calls: list[str] = []
        monkeypatch.setattr(merge.linear, "client", lambda: object())
        monkeypatch.setattr(
            merge.linear,
            "completion_posted",
            lambda *args: merge.linear.Completion(
                "ENG-12", bool(completed_calls), "Done" if completed_calls else "In Progress", bool(completed_calls)
            ),
        )
        monkeypatch.setattr(
            merge,
            "complete",
            lambda ws_arg, *, summary: completed_calls.append(summary) or ["completed ENG-12"],
        )
        _git(feature, "push", "-q", "origin", SLUG)
        _git(primary, "fetch", "-q", str(feature), SLUG)
        _git(primary, "merge", "-q", "--no-ff", "FETCH_HEAD", "-m", "manual merge")
        _git(primary, "push", "-q", "origin", "main")
        first = merge.prepare(state.load(feature, SLUG))
        assert first.remaining == ("post-completion",)
        _approve(feature, first)
        _write(feature, f"docs/features/{SLUG}/extra.md", "new work\n")
        _git(feature, "add", f"docs/features/{SLUG}/extra.md")
        _git(feature, "commit", "-qm", "docs(demo): post-merge addition")
        ws_check = state.load(feature, SLUG)
    else:
        first = merge.prepare(state.load(feature, SLUG))
        _approve(feature, first)
        ws_check = state.load(feature, SLUG)
        if change == "origin-push-url":
            another_bare = primary.parent / "another.git"
            _git(primary.parent, "clone", "--bare", "-q", str(_origin(primary)), str(another_bare))
            _git(feature, "config", "remote.origin.pushurl", str(another_bare))
        elif change == "target-branch":
            _git(primary, "branch", "release/v1", "main")
            _git(primary, "push", "-q", "origin", "release/v1")
            _git(feature, "fetch", "-q", "origin", "release/v1")
            ws_check.state["base_branch"] = "release/v1"
            state.save(ws_check)
            _git(feature, "add", f"docs/features/{SLUG}")
            _git(feature, "commit", "-qm", "retarget release/v1")
            ws_check = state.load(feature, SLUG)
        elif change == "respecify":
            ws_check = _record_respecify_cycle(feature, first.source, "code-review-respecify.md")

    assert merge.observe(ws_check).approval == "no longer applicable"
    calls = _recorded_git(monkeypatch)
    with pytest.raises(StateError):
        merge.execute(
            ws_check,
            source=first.source,
            target=first.target,
            open_failure="none",
            summary=SUMMARY,
        )
    assert _writes(calls) == []

    # Control step: prove that only the refused condition blocked delivery.
    if change == "origin-push-url":
        _git(feature, "config", "--unset", "remote.origin.pushurl")
        executed = merge.execute(
            state.load(feature, SLUG),
            source=first.source,
            target=first.target,
            open_failure="none",
            summary=SUMMARY,
        )
        assert not executed.retryable
        assert merge.observe(state.load(feature, SLUG)).delivered
    else:
        replacement = merge.prepare(ws_check)
        assert replacement.eligible and replacement.approval == "pending"
        _approve(feature, replacement)
        executed = _execute(feature, replacement)
        assert not executed.retryable
        assert merge.observe(state.load(feature, SLUG)).delivered


def test_policy_config_metadata_close_and_summary_changes_keep_go(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1 and 7: workflow/policy changes, close
    metadata updates without respecification, updated `--summary`, and target
    rewrites preserve saved `go` while still verifying the final candidate."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    _move_target(primary, {"docs/approved-target.md": "approved\n"})
    first = merge.prepare(state.load(feature, SLUG))
    _approve(feature, first)

    # Change stops/workflow metadata, close base_commit (without respecify), and rewrite target.
    ws = state.load(feature, SLUG)
    ws.state["workflow"] = {"reviews": "reviewed", "stops": "end-only"}
    close = ws.state["history"][-1]
    close["base_commit"] = _git(feature, "rev-parse", "HEAD")
    state.save(ws)
    _git(feature, "add", f"docs/features/{SLUG}")
    _git(feature, "commit", "-qm", "chore(demo): refresh close metadata")

    tree = _git(primary, "rev-parse", f"{first.target}^{{tree}}")
    rewritten = _git(
        primary, "commit-tree", tree, "-p", f"{first.target}^", "-m", "rewritten"
    )
    _git(_origin(primary), "fetch", "-q", str(primary), rewritten)
    _git(_origin(primary), "update-ref", "refs/heads/main", rewritten)

    ws_after = state.load(feature, SLUG)
    assert merge.observe(ws_after).approval == "valid for this refresh"
    delivered = merge.execute(
        ws_after,
        source=first.source,
        target=first.target,
        open_failure="none",
        summary="Updated completion summary after technical repair.",
    )
    assert not delivered.retryable
    assert delivered.merge_commit == _remote(primary, "main")
    assert len(merge_run.calls) == 1


def test_explicit_stop_blocks_unattended_delivery_until_go(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1 and 7: an explicit `stop` blocks unattended
    `no-stops` `deliver` and direct `execute` with zero Git writes until the
    operator answers `go`."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    first = merge.prepare(state.load(feature, SLUG))
    assert _answer(feature, first.proposal, "stop") == 0

    _no_stops(feature)
    target_before = _remote(primary, "main")
    held = merge.deliver(state.load(feature, SLUG))
    assert isinstance(held, merge.Prepared) and held.approval == "suspended"
    assert merge_run.calls == [] and _remote(primary, "main") == target_before
    with pytest.raises(StateError):
        merge.execute(
            state.load(feature, SLUG),
            source=_git(feature, "rev-parse", "HEAD"),
            target=target_before,
            open_failure="none",
            summary=SUMMARY,
        )
    assert _remote(primary, "main") == target_before

    assert _answer(feature, held.proposal, "go") == 0
    delivered = merge.deliver(state.load(feature, SLUG))
    assert isinstance(delivered, merge.Executed) and not delivered.retryable
    assert _remote(primary, "main") == delivered.merge_commit


def test_stale_or_foreign_proposal_and_invalid_continuations_authorize_no_write(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A foreign proposal takes no answer, and a continuation authorizes only
    a counted invocation of the same command. After a recorded `go`, an
    execute that continues the prepare's invocation writes nothing, and
    origin's `main` stays where it was."""
    primary, feature = checkouts
    ws = state.load(feature, SLUG)
    prepared = merge.prepare(ws)
    with pytest.raises(StateError):
        merge.answer(
            ws, prepared="foreign-proposal", answer="go", summary=SUMMARY, reason=""
        )
    with pytest.raises(StateError):
        merge.prepare(ws, continuation="foreign-invocation")
    assert merge.observe(ws).approval == "pending"
    _approve(feature, prepared)
    ws = state.load(feature, SLUG)
    inv = merge._read_record(ws)[1]["invocation"]["id"]
    calls = _recorded_git(monkeypatch)
    with pytest.raises(StateError):
        merge.execute(
            ws,
            source=prepared.source,
            target=prepared.target,
            open_failure="none",
            summary=SUMMARY,
            continuation=inv,
        )
    assert _writes(calls) == []
    assert _remote(primary, "main") == prepared.target


def test_a_child_exit_before_teardown_keeps_the_delivery_check_incomplete(
    checkouts: tuple[Path, Path],
    repo_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A passed call without its teardown report proves no completed case."""
    primary, feature = checkouts
    _run_real_cases(feature, repo_root, monkeypatch)
    module = "backend/tests/test_unfinished_case.py"
    child_call_marker = feature.parent / "child-call-completed"
    _write(
        feature,
        module,
        "import os\nfrom pathlib import Path\nimport pytest\n\n"
        "@pytest.fixture(autouse=True)\n"
        "def exit_before_teardown_is_recorded():\n"
        "    yield\n"
        "    os._exit(17)\n\n"
        "def test_call_finishes():\n"
        f"    Path({str(child_call_marker)!r}).write_text("
        "'call completed', encoding='utf-8')\n",
    )
    _git(feature, "add", "-A")
    _git(feature, "commit", "-qm", "child exits before teardown")
    _reclose_at_head(feature)
    origin = primary.parent / "origin.git"
    remote_refs = _git(origin, "show-ref")

    prepared = _prepare_after_go(feature)

    assert child_call_marker.read_text(encoding="utf-8") == "call completed"
    assert not prepared.eligible
    entry = _merge_entry(feature)
    assert entry["final_result"] == "incomplete"
    unit = entry["suites"]["unit"]
    node = f"{module}::test_call_finishes"
    assert unit["collection"] == "complete"
    assert unit["execution"] == "incomplete"
    assert node in unit["pending"] and node not in unit["cases"]
    assert any(
        check["name"] == "tests" and check["returncode"] not in (None, 0)
        for check in entry["checks"]
    )
    assert _git(origin, "show-ref") == remote_refs


def test_zero_python_case_final_run_records_delivery_proof_for_candidate_handoff(
    checkouts, monkeypatch
):
    """Keep-list item 7 (v0.2.27 incident): frontend-only final runs select zero
    Python cases while running final command checks (e.g. browser-e2e).
    `_delivery_proof` must still record a version-1 proof so the candidate
    prepare->execute handoff recovers it via `_prepared_from_evidence` without
    rerunning the full browser suite, while a separate outer merge still refuses
    to carry a non-deferred final command check across invocations."""
    primary, feature = checkouts
    monkeypatch.setattr(merge, "_merge_run", REAL_MERGE_RUN)
    cfg = yaml.safe_load((feature / ".adlc/config.yml").read_text())
    cfg.setdefault("checks", {})["commands"] = [{
        "name": "browser-e2e", "scope": "final", "command": ["make", "test-e2e"],
        "selection": True, "results_json": "report/browser.json",
    }]
    _write(feature, ".adlc/config.yml", yaml.safe_dump(cfg, sort_keys=False))
    _git(feature, "add", ".adlc/config.yml")
    _git(feature, "commit", "-qm", "require browser coverage")
    _reclose_at_head(feature)
    ws = state.load(feature, SLUG)
    tree = affected.tree_hash(feature, SLUG)
    head = _git(feature, "rev-parse", "HEAD")
    target = _git(feature, "rev-parse", "origin/main")
    suites = _empty_suites()
    test_id = "web/login.spec.ts::login"
    browser_check = verify.Check(
        "browser-e2e", "make test-e2e", returncode=0,
        selection={
            "mode": "changed", "scope": "full", "status": "valid",
            "selected": [test_id], "cases": [{"id": test_id, "status": "passed"}],
        },
    )
    report = verify.Report(
        started="2026-12-12T00:00:00Z",
        finished="2026-12-12T00:10:00Z",
        head=head,
        tree_before=tree,
        tree_after=tree,
        selection_base=target,
        selection_baseline=target,
        selector="committed rule",
        selector_detail="",
        test_group="application",
        selection_mode="reach",
        dirty=[],
        scope="final",
        checks=[browser_check],
        final_result="passed",
        suites=suites,
    )
    proof = verify._delivery_proof(feature, SLUG, target, report, [])
    assert proof is not None
    assert proof["version"] == 1
    assert proof["target"] == target
    assert proof["tree"] == tree
    assert proof["invocations"] == []
    assert "carried_environments" not in proof

    report.delivery_proof = proof
    row = verify._record_entry(report, 1)
    path = workspace.verification_path(ws.root, ws.slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    found = merge.Prepared("demo", head, "main", target)
    monkeypatch.setattr(
        merge,
        "_read_record",
        lambda _ws: (None, {"invocation": {"count": 1, "pair": [head, target]}}),
    )
    monkeypatch.setattr(merge, "approval_status", lambda _ws, prepared: prepared)
    # Item 1: an older candidate could have passed with a focused check.
    # Neither that row nor one without the check permits recovery.
    check = row["checks"][0]
    focused = {**check, "selection": {**check["selection"], "scope": "focused"}}
    origin = primary.parent / "origin.git"
    for checks in ([], [focused]):
        path.write_text(verify._records_text([{**row, "checks": checks}]), encoding="utf-8")
        assert merge._prepared_from_evidence(ws, found) is None
        assert _git(origin, "rev-parse", "main") == target
    path.write_text(verify._records_text([row]), encoding="utf-8")
    recovered = merge._prepared_from_evidence(ws, found)
    assert recovered is not None

    # Control: a separate outer merge must still NOT carry a non-deferred final
    # command check (browser-e2e) through `_reuse_delivery`.
    decision, _ = verify._request(SLUG, "reach", feature, target, predict=False)
    reused, _ = verify._reuse_delivery(ws, target, tree, [row], decision)
    assert reused is None


def _reset_trial_refs(feature: Path) -> tuple[dict[str, str], dict[str, str]]:
    oid = _git(feature, "rev-parse", "HEAD")
    snapshots = {
        f"refs/adlc/reset/{SLUG}/{stage}-trial": oid for stage in ("implement", "close")
    }
    controls = {
        ref: oid
        for ref in (
            f"refs/adlc/reset/{SLUG}-other/implement-trial",
            "refs/adlc/reset/unmerged-feature/implement-trial",
            "refs/adlc/trial/control",
        )
    }
    for ref, value in {**snapshots, **controls}.items():
        _git(feature, "update-ref", ref, value)
    return snapshots, controls


def _reset_namespace(feature: Path) -> str:
    return _git(
        feature, "for-each-ref", "--format=%(refname)", f"refs/adlc/reset/{SLUG}/"
    )


def _assert_control_refs(feature: Path, controls: dict[str, str]) -> None:
    assert {ref: _git(feature, "rev-parse", ref) for ref in controls} == controls


def test_verified_completion_deletes_only_its_reset_refs_while_workspace_exists(
    checkouts,
):
    primary, feature = checkouts
    _, controls = _reset_trial_refs(feature)
    result = _execute(feature, merge.prepare(state.load(feature, SLUG)))
    assert result.merge_commit == _remote(primary, "main"), result.lines
    assert feature.is_dir() and (feature / "docs/features/demo/adlc.yml").is_file()
    assert _reset_namespace(feature) == ""
    _assert_control_refs(feature, controls)
    assert (
        control.main(["task", "merged", SLUG, "--summary", SUMMARY], root=feature) == 0
    )
    assert _reset_namespace(feature) == ""
    _assert_control_refs(feature, controls)


def test_unverified_completion_keeps_all_reset_refs(checkouts):
    _, feature = checkouts
    snapshots, controls = _reset_trial_refs(feature)
    _set_close_base(feature, _git(feature, "rev-parse", "HEAD"))
    assert (
        control.main(["task", "merged", SLUG, "--summary", SUMMARY], root=feature) == 1
    )
    _assert_control_refs(feature, {**snapshots, **controls})


def test_candidate_subprocesses_pass_use_lock_pin_and_bypass_leased_pin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 7 (LT-118): candidate merge helpers pass
    `--use-lock-pin` as the first flag to `checkout / 'adlc'`."""
    seen_commands: list[list[str]] = []

    def fake_run_holder(
        command: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        seen_commands.append(list(command))
        if "--delivery-budget" in command:
            payload = json.dumps(
                dataclasses.asdict(merge.Executed(merge_commit="a" * 40))
            )
            return subprocess.CompletedProcess(
                command, 0, stdout=payload + "\n", stderr=""
            )
        payload = merge.Prepared(
            source_ref="demo",
            source="b" * 40,
            target_ref="main",
            target="c" * 40,
            verification="passed",
            remaining=("merge",),
            proposal="prop-1",
        ).as_json()
        return subprocess.CompletedProcess(command, 0, stdout=payload + "\n", stderr="")

    def fake_subprocess_run(
        command: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        seen_commands.append(list(command))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(merge.heavy_run, "run_holder", fake_run_holder)
    prepared = merge._prepare_in_candidate(tmp_path, "demo", "0" * 40)
    assert prepared.eligible is True
    executed = merge._prepare_in_candidate(
        tmp_path, "demo", "0" * 40, "inv-1", budget=heavy_run.AdmissionBudget(), summary="go"
    )
    assert executed.merge_commit == "a" * 40
    monkeypatch.setattr(merge.subprocess, "run", fake_subprocess_run)
    assert merge._candidate_record_problems(tmp_path, "demo") == []

    assert len(seen_commands) == 3
    for cmd in seen_commands:
        assert cmd[0] == str(tmp_path / "adlc")
        assert cmd[1] == "--use-lock-pin"


def _post_close_review_report(
    feature: Path,
    report_path: str,
    findings: str = "",
    verdict: str = "ship",
) -> str:
    from _coordination_double import _current_review_fixture

    body = (
        "# code-review review — demo\n\n"
        "## Findings\n\n"
        f"{findings}\n"
        "## Verdict\n\n"
        f"{verdict}.\n\n"
        "## Simplicity result\n\n"
        "Result: pass\n\n"
        "- Clear checks: all.\n\n"
        "## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n"
        "| --- | --- | --- |\n"
    )
    return _current_review_fixture(feature, report_path, body)


def _run_post_close_critic(
    feature: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    stage: str,
    tool: str,
    model: str,
    effort: str,
    report_path: str,
    findings: str = "",
    verdict: str = "ship",
) -> str:
    """Open, write, finish, and commit one post-close critic entry."""
    monkeypatch.setenv("ADLC_LAUNCH_TOOL", tool)
    monkeypatch.setenv("ADLC_LAUNCH_MODEL", model)
    monkeypatch.setenv("ADLC_LAUNCH_EFFORT", effort)
    assert control.main(["begin", stage, SLUG, "--tool", tool], root=feature) == 0
    _write(
        feature,
        report_path,
        _post_close_review_report(feature, report_path, findings, verdict),
    )
    ws = state.load(feature, SLUG)
    run_row = next(r for r in ws.state["execution"] if r.get("kind") == "run")
    phases = ",".join(run_row.get("phases") or ["ph1-post-close-repair"])
    assert (
        control.main(
            [
                "finish",
                SLUG,
                "--verdict",
                verdict,
                "--notes",
                f"post-close {stage} on {tool}",
                "--tool",
                tool,
                "--phases",
                phases,
                "--review",
                report_path,
            ],
            root=feature,
        )
        == 0
    )
    assert (
        control.main(
            ["commit", SLUG, "--message", f"{stage}({SLUG}): post-close review"],
            root=feature,
        )
        == 0
    )
    return _git(feature, "rev-parse", "HEAD")


def test_post_close_code_repair_refuses_merge_until_independent_review_and_resolve(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 1, 2, and 7 (AD-90): a non-inert post-close code
    repair blocks readiness and delivery (attended with preserved `go`, and
    unattended `no-stops`) — including after same-provider reviews sharing
    either the `close` producer or a distinct `delivery-repair` producer —
    until independent post-close review (and `resolve` / high-risk
    `code-security-review`) completes while preserving `status: closed` and
    the saved `go`."""
    from adlc import execution

    primary, feature = checkouts
    main_before = _git(primary, "rev-parse", "origin/main")

    # 1. Initial proposal + `go` answer, then a failed merge check blocks
    # delivery while preserving the saved `go`.
    first = merge.prepare(state.load(feature, SLUG))
    assert first.eligible and first.proposal
    merge.answer(
        state.load(feature, SLUG),
        prepared=first.proposal,
        answer="go",
        summary=SUMMARY,
        reason="",
    )

    def _failed_run(checkout: Path, slug: str, target: str) -> verify.Report:
        tree = affected.tree_hash(checkout, slug)
        return verify.Report(
            [],
            _git(checkout, "rev-parse", "HEAD"),
            "2026-09-22T00:00:00Z",
            [],
            tree_before=tree,
            tree_after=tree,
            test_group="adlc",
            selection_mode="reach",
            reused_from=None,
            scope="final",
            final_result="failed",
            suites=_empty_suites(),
        )

    passing_run = merge._merge_run
    monkeypatch.setattr(merge, "_merge_run", _failed_run)
    failed = merge.prepare(state.load(feature, SLUG))
    assert not failed.eligible
    assert failed.proposal == first.proposal
    assert failed.approval == "valid for this refresh"

    monkeypatch.setattr(merge, "_merge_run", passing_run)

    # 2. Commit a post-close repair on `src/app.py` and record `delivery-repair`
    # under a distinct delivery producer (`codex` / `openai`, while `close` was
    # `claude-code` / `anthropic`).
    _write(feature, "src/app.py", "print('repaired')\n")
    _git(feature, "add", "src/app.py")
    _git(feature, "commit", "-qm", "fix(demo): post-close app repair")
    monkeypatch.setattr(
        control.linear,
        "publish_notes",
        lambda _client, _ws: {"status": "skipped", "published": 0},
    )
    assert (
        control.main(
            [
                "observe",
                SLUG,
                "--kind",
                "delivery-repair",
                "--tool",
                "codex",
                "--note",
                "run 1: code repair: fix post-close defect",
            ],
            root=feature,
        )
        == 0
    )

    # Unreviewed repair: readiness blocks both attended and `no-stops` delivery
    # with origin/main untouched while keeping the saved `go` intact.
    unreviewed = merge.prepare(state.load(feature, SLUG))
    assert not unreviewed.eligible
    assert unreviewed.proposal == first.proposal
    assert unreviewed.approval == "valid for this refresh"
    assert unreviewed.problems
    with pytest.raises(StateError):
        merge.execute(
            state.load(feature, SLUG),
            source=unreviewed.source,
            target=unreviewed.target,
            open_failure="",
            summary=SUMMARY,
        )
    ws_ns = state.load(feature, SLUG)
    ws_ns.state["workflow"]["stops"] = "no-stops"
    state.save(ws_ns)
    assert (
        control.main(
            ["commit", SLUG, "--message", f"workflow({SLUG}): no-stops"],
            root=feature,
        )
        == 0
    )
    unattended_refused = merge.prepare(state.load(feature, SLUG))
    assert unattended_refused.unattended is True
    assert not unattended_refused.eligible
    with pytest.raises(StateError):
        merge.execute(
            state.load(feature, SLUG),
            source=unattended_refused.source,
            target=unattended_refused.target,
            open_failure="",
            summary=SUMMARY,
        )
    assert _git(primary, "rev-parse", "origin/main") == main_before

    # Switch back to attended stops (`start-and-end`) for review checks.
    ws_att = state.load(feature, SLUG)
    ws_att.state["workflow"]["stops"] = "start-and-end"
    state.save(ws_att)
    assert (
        control.main(
            ["commit", SLUG, "--message", f"workflow({SLUG}): start-and-end"],
            root=feature,
        )
        == 0
    )

    # 3. Same-provider review matching `close` (`claude-code` / `anthropic`) refuses.
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-review",
        tool="claude-code",
        model="claude-sonnet-5-5",
        effort="high",
        report_path=f"docs/features/{SLUG}/code-review-same-close.md",
    )
    assert not merge.prepare(state.load(feature, SLUG)).eligible

    # 4. Same-provider review matching the actual `delivery-repair` producer
    # (`codex` / `openai`) also refuses.
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-review",
        tool="codex",
        model="gpt-6.1-sol",
        effort="high",
        report_path=f"docs/features/{SLUG}/code-review-same-delivery.md",
    )
    assert not merge.prepare(state.load(feature, SLUG)).eligible

    # 5. Control step (refusal proof): independent post-close `code-review` on
    # `antigravity` (`google`) files F1; merge still refuses while F1 is open,
    # while `status: closed` and `close_entry` stay intact.
    finding_text = (
        "### F1 — Medium — Guard repaired value\n\n"
        "- Scope: code.\n"
        "- Basis: required-result.\n"
        "- Evidence: `src/app.py:1`.\n"
        "- Scope revision: none.\n"
        "- Proposed decision: fix now.\n"
    )
    review_path = f"docs/features/{SLUG}/code-review-independent.md"
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-review",
        tool="antigravity",
        model="gemini-4-neon",
        effort="high",
        report_path=review_path,
        findings=finding_text,
        verdict="ship with fixes",
    )
    ws_open = state.load(feature, SLUG)
    assert ws_open.state["status"] == "closed"
    assert ws_open.state["stage"] == "close"
    assert execution.close_entry(ws_open.state) is not None
    assert not merge.prepare(ws_open).eligible

    # Resolve F1 with a code edit and `all-closed` committed via `./adlc commit`.
    monkeypatch.setenv("ADLC_LAUNCH_TOOL", "claude-code")
    monkeypatch.setenv("ADLC_LAUNCH_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("ADLC_LAUNCH_EFFORT", "xhigh")
    assert control.main(["begin", "resolve", SLUG, "--tool", "claude-code"], root=feature) == 0
    _write(feature, "src/app.py", "print('repaired-v2')\n")
    report_file = feature / review_path
    report_file.write_text(
        report_file.read_text(encoding="utf-8") + "| F1 | fix now | default |\n",
        encoding="utf-8",
    )
    assert (
        control.main(
            [
                "decide",
                SLUG,
                "--question",
                f"Decision for F1 in {Path(review_path).name}",
                "--decision",
                "fix now",
                "--by",
                "default",
                "--review",
                review_path,
            ],
            root=feature,
        )
        == 0
    )
    assert (
        control.main(
            [
                "resolve-pass",
                SLUG,
                "--reviews",
                review_path,
                "--outcome",
                "all-closed",
                "--summary",
                "Guarded repaired value in src/app.py.",
                "--tool",
                "claude-code",
            ],
            root=feature,
        )
        == 0
    )
    assert (
        control.main(
            [
                "commit",
                SLUG,
                "--message",
                f"resolve({SLUG}): close F1",
                "--paths",
                "src/app.py",
            ],
            root=feature,
        )
        == 0
    )
    ws_resolved = state.load(feature, SLUG)
    assert ws_resolved.state["status"] == "closed"
    assert ws_resolved.state["stage"] == "close"
    assert execution.close_entry(ws_resolved.state) is not None
    assert control.validate_all(feature, slug=SLUG) == []

    # Before raising risk, prove the previously refused `no-stops` / low-risk
    # `merge.execute` now pushes once independent `code-review` + `resolve` completed.
    ws_ns_check = state.load(feature, SLUG)
    ws_ns_check.state["workflow"]["stops"] = "no-stops"
    state.save(ws_ns_check)
    assert (
        control.main(
            ["commit", SLUG, "--message", f"workflow({SLUG}): no-stops after review"],
            root=feature,
        )
        == 0
    )
    ns_head_before = _git(feature, "rev-parse", "HEAD")
    ns_ref_before = merge._read_record(state.load(feature, SLUG))[0]
    unattended_ready = merge.prepare(state.load(feature, SLUG))
    assert unattended_ready.unattended is True and unattended_ready.eligible is True
    unattended_done = merge.execute(
        state.load(feature, SLUG),
        source=unattended_ready.source,
        target=unattended_ready.target,
        open_failure="",
        summary=SUMMARY,
    )
    assert unattended_done.merge_commit and _git(primary, "rev-parse", "origin/main") != main_before
    # Restore test remote and delivery ref so the high-risk `code-security-review` check follows.
    origin_dir = Path(_git(primary, "remote", "get-url", "origin"))
    _git(origin_dir, "update-ref", "refs/heads/main", main_before)
    _git(origin_dir, "update-ref", "-d", f"refs/heads/{SLUG}")
    _git(primary, "fetch", "-q", "origin", "main")
    _git(feature, "reset", "--hard", "-q", ns_head_before)
    _git(feature, "update-ref", merge._record_ref(state.load(feature, SLUG)), ns_ref_before)
    ws_back = state.load(feature, SLUG)
    ws_back.state["workflow"]["stops"] = "start-and-end"
    state.save(ws_back)
    assert (
        control.main(
            ["commit", SLUG, "--message", f"workflow({SLUG}): restore start-and-end"],
            root=feature,
        )
        == 0
    )

    # At high risk, `code-security-review` is also required before merge.
    ws_resolved = state.load(feature, SLUG)
    ws_resolved.state["risk"] = "high"
    state.save(ws_resolved)
    assert (
        control.main(
            ["commit", SLUG, "--message", f"risk({SLUG}): high"],
            root=feature,
        )
        == 0
    )
    assert not merge.prepare(state.load(feature, SLUG)).eligible
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-security-review",
        tool="antigravity",
        model="gemini-4-neon",
        effort="high",
        report_path=f"docs/features/{SLUG}/code-security-review-post-close.md",
        verdict="security-approved",
    )
    ws_ready = state.load(feature, SLUG)
    assert ws_ready.state["status"] == "closed"
    assert ws_ready.state["stage"] == "close"
    assert execution.close_entry(ws_ready.state) is not None

    # Attended delivery now executes cleanly at the SAME `start-and-end`
    # workflow and `high` risk using the original saved `go` without re-asking.
    replacement = merge.prepare(ws_ready)
    assert replacement.eligible is True
    assert replacement.proposal == first.proposal
    assert replacement.approval == "valid for this refresh"
    executed = merge.execute(
        state.load(feature, SLUG),
        source=replacement.source,
        target=replacement.target,
        open_failure="",
        summary=SUMMARY,
    )
    assert executed.merge_commit
    assert _git(primary, "rev-parse", "origin/main") == executed.merge_commit
    assert executed.merge_commit != main_before


def test_post_close_target_advances_inert_and_proved_commits_need_no_review(
    checkouts: tuple[Path, Path],
) -> None:
    """ADLC keep-list items 1 and 7 (AD-90): default-branch target advances,
    inert/workspace commits, and `./adlc merge`'s own proved `target` and
    `evidence` commits require no post-close `code-review`."""
    primary, feature = checkouts

    # Commit a workspace-only file and an inert doc file (docs/ is in safe_trees).
    _write(feature, f"docs/features/{SLUG}/notes.md", "note\n")
    _write(feature, "docs/guide.md", "guide\n")
    _git(feature, "add", f"docs/features/{SLUG}/notes.md", "docs/guide.md")
    _git(feature, "commit", "-qm", "docs(demo): inert post-close note")

    # Advance origin/main so merge.prepare generates a proved `target` merge commit.
    _move_target(primary, {"README.md": "main moved\n"})

    ws = state.load(feature, SLUG)
    assert merge.post_close_review_next(ws).stage == ""
    first = merge.prepare(ws)
    assert first.eligible is True
    assert first.proposal != ""

    merge.answer(
        state.load(feature, SLUG),
        prepared=first.proposal,
        answer="go",
        summary=SUMMARY,
        reason="",
    )
    checked = merge.prepare(state.load(feature, SLUG))
    assert checked.eligible is True
    assert checked.candidate != ""
    assert merge.post_close_review_next(state.load(feature, SLUG)).stage == ""


def test_post_close_whole_tree_convergence_skips_review_while_partial_revert_refuses(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 1 and 7 (AD-90): post-close commits whose complete
    non-inert tree matches `close` (or a reviewed post-close baseline) merged
    cleanly with the integrated default branch need no new review, while a
    partial revert after a post-close review still refuses delivery until reviewed."""
    primary, feature = checkouts
    app_path = feature / "src/app.py"
    app_at_close = app_path.read_text(encoding="utf-8") if app_path.is_file() else None

    # 1. Post-close edit on `src/shared_lint.py` refuses before `origin/main` converges.
    _write(feature, "src/shared_lint.py", "VALUE = 1\n")
    _git(feature, "add", "src/shared_lint.py")
    _git(feature, "commit", "-qm", "chore(demo): format shared_lint")
    assert merge.post_close_review_next(state.load(feature, SLUG)).stage == "code-review"
    assert not merge.prepare(state.load(feature, SLUG)).eligible

    # Control 1: once `origin/main` carries the identical file and is merged into
    # the feature branch, the whole non-inert tree matches `close + origin/main`.
    _move_target(primary, {"src/shared_lint.py": "VALUE = 1\n"})
    _git(feature, "fetch", "-q", "origin")
    _git(feature, "merge", "--no-edit", "-q", "origin/main")
    assert merge.post_close_review_next(state.load(feature, SLUG)).stage == ""
    assert merge.prepare(state.load(feature, SLUG)).eligible is True

    # 2. Coupled two-file post-close repair covered by an independent critic `R1`.
    _write(feature, "src/app.py", "print('coupled-v1')\n")
    _write(feature, "src/coupled_guard.py", "GUARD = True\n")
    _git(feature, "add", "src/app.py", "src/coupled_guard.py")
    _git(feature, "commit", "-qm", "fix(demo): coupled post-close repair")
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-review",
        tool="antigravity",
        model="gemini-4-neon",
        effort="high",
        report_path=f"docs/features/{SLUG}/code-review-coupled.md",
    )
    assert merge.post_close_review_next(state.load(feature, SLUG)).stage == ""
    assert merge.prepare(state.load(feature, SLUG)).eligible is True

    # Refusal 2 (`K4` partial revert): reverting only `src/app.py` back to `close`
    # while `src/coupled_guard.py` stays at `C1` matches neither `close` nor `R1`.
    if app_at_close is None:
        _git(feature, "rm", "-qf", "src/app.py")
    else:
        _write(feature, "src/app.py", app_at_close)
        _git(feature, "add", "src/app.py")
    _git(feature, "commit", "-qm", "revert(demo): partial revert of app.py only")
    assert merge.post_close_review_next(state.load(feature, SLUG)).stage == "code-review"
    assert not merge.prepare(state.load(feature, SLUG)).eligible

    # Control 2a: restoring `src/app.py` to `R1`'s reviewed content matches `R1` again.
    _write(feature, "src/app.py", "print('coupled-v1')\n")
    _git(feature, "add", "src/app.py")
    _git(feature, "commit", "-qm", "fix(demo): restore coupled-v1")
    assert merge.post_close_review_next(state.load(feature, SLUG)).stage == ""
    assert merge.prepare(state.load(feature, SLUG)).eligible is True

    # Control 2b: reverting both files back to `close` matches `close + origin/main`.
    if app_at_close is None:
        _git(feature, "rm", "-qf", "src/app.py")
    else:
        _write(feature, "src/app.py", app_at_close)
        _git(feature, "add", "src/app.py")
    _git(feature, "rm", "-qf", "src/coupled_guard.py")
    _git(feature, "commit", "-qm", "revert(demo): full revert back to close")
    assert merge.post_close_review_next(state.load(feature, SLUG)).stage == ""
    assert merge.prepare(state.load(feature, SLUG)).eligible is True


def test_ad645_pre_close_edit_requires_review_at_delivery(checkouts: tuple[Path, Path]) -> None:
    """Keep delivery coverage when the edit precedes the close commit."""
    from adlc import affected, workflow_rules

    primary, feature = checkouts
    ws = state.load(feature, SLUG)
    ws.state["execution_mode"] = "lead"
    head = _git(feature, "rev-parse", "HEAD")
    target = _git(primary, "rev-parse", "origin/main")
    closed = ws.state["history"][-1]
    review = {"stage": "code-review", "seq": closed["seq"] - 1, "findings": [],
              "reviewed_tree": affected.tree_hash(feature, SLUG)}
    ws.state["history"].insert(-1, review)
    assert not merge._post_close_review_problems(ws, source=head)
    product = feature / "changed.py"
    product.write_text("changed = True\n")
    assert workflow_rules.uncovered_reviews(ws.state, affected.tree_hash(feature, SLUG)) == ["code-review"]
    review["reviewed_tree"] = affected.tree_hash(feature, SLUG)
    assert merge._post_close_review_problems(ws, source=head)
    assert _git(primary, "rev-parse", "origin/main") == target
    review["reviewed_tree"] = affected.tree_hash(feature, SLUG, revision=head)
    assert not merge._post_close_review_problems(ws, source=head)


def test_reviewed_target_advance_keeps_only_clean_merge_coverage(checkouts: tuple[Path, Path]) -> None:
    """A proved target advance once asked for another critic despite identical feature work."""
    from adlc import affected

    primary, feature = checkouts
    ws = state.load(feature, SLUG)
    ws.state["execution_mode"] = "lead"
    scratch = feature / "scratch.py"
    scratch.write_text("temporary = 1\n")
    head = _git(feature, "rev-parse", "HEAD")
    tracked = affected.tree_hash(feature, SLUG, tracked_only=True)
    review = dict(stage="code-review", seq=ws.state["history"][-1]["seq"] - 1,
                  findings=[], reviewed_sha=head, reviewed_tree=affected.tree_hash(feature, SLUG),
                  reviewed_tracked_tree=tracked)
    ws.state["history"].insert(-1, review)
    assert tracked != review["reviewed_tree"]
    assert not merge._post_close_review_problems(ws, source=head)
    scratch.unlink()
    _move_target(primary, {"target.py": "v = 1\n"})
    _git(feature, "merge", "--no-edit", "origin/main")
    merged = _git(feature, "rev-parse", "HEAD")
    assert not merge.uncovered_reviews(ws)
    assert not merge._post_close_review_problems(ws, source=merged)
    _write(feature, "target.py", "v = 2\n")
    assert merge.uncovered_reviews(ws) == ["code-review"]
    _git(feature, "commit", "-qam", "unreviewed edit")
    assert merge._post_close_review_problems(ws, source=_git(feature, "rev-parse", "HEAD"))


def _one_check(root: Path, listed: bool) -> str:
    """The fixture configuration with one final check; `listed` adds two files that no test reads."""
    cfg = yaml.safe_load((root / ".adlc/config.yml").read_text(encoding="utf-8"))
    cfg["checks"] = {"commands": [dict(
        name="browser", command=["true"], scope="final",
        paths=["src/", *(["scripts/db-reset.sh"] if listed else [])],
        invalidate_on=["frontend/index.html"] if listed else [],
    )]}
    return yaml.safe_dump(cfg, sort_keys=False)


@pytest.mark.parametrize("listed", [False, True])
def test_ad707_target_settings_change_keeps_the_saved_review(
    checkouts: tuple[Path, Path], listed: bool
) -> None:
    """AD-707: a clean target merge that changed a check's inputs asked for another code review."""
    primary, feature = checkouts
    _move_target(primary, {
        "scripts/db-reset.sh": "echo reset\n", "frontend/index.html": "<html></html>\n",
        ".adlc/config.yml": _one_check(primary, listed),
    })
    _git(feature, "merge", "--no-edit", "origin/main")
    assert _prepare_after_go(feature).eligible
    ws = state.load(feature, SLUG)
    head = _git(feature, "rev-parse", "HEAD")
    ws.state["execution_mode"] = "lead"
    ws.state["history"].insert(-1, dict(
        stage="code-review", seq=ws.state["history"][-1]["seq"] - 1, findings=[],
        reviewed_sha=head, reviewed_tree=affected.tree_hash(feature, SLUG),
    ))
    ws.path.write_text(yaml.safe_dump(ws.state, sort_keys=False), encoding="utf-8")
    _git(feature, "add", "-A")
    _git(feature, "commit", "-qm", "record the review")
    _write(feature, "src/app.py", "print('uncommitted')\n")
    uncommitted = affected.tree_hash(feature, SLUG)
    _git(feature, "checkout", "--", "src/app.py")
    assert not merge._post_close_review_problems(ws, source=_git(feature, "rev-parse", "HEAD"))

    _move_target(primary, {".adlc/config.yml": _one_check(primary, not listed)})
    _git(feature, "merge", "--no-edit", "origin/main")
    merged = _git(feature, "rev-parse", "HEAD")
    ws = state.load(feature, SLUG)
    # The tested tree follows the current settings; the review does not end with them.
    tested = _git(feature, "ls-tree", "-r", "--name-only", affected.tree_hash(feature, SLUG)).splitlines()
    assert ("scripts/db-reset.sh" in tested) is (not listed)
    assert not merge.uncovered_reviews(ws)
    assert not merge._post_close_review_problems(ws, source=merged)
    assert not control._effective_next_stage(ws).stage
    _write(feature, "docs/guide.md", "no test reads this\n")
    assert not merge.uncovered_reviews(ws)
    (feature / "docs/guide.md").unlink()
    prepared = merge.prepare(ws)
    assert prepared.eligible and prepared.approval == "valid for this refresh"

    ws = state.load(feature, SLUG)
    review = next(e for e in ws.state["history"] if "reviewed_tree" in e)
    saved, review["reviewed_tree"] = review["reviewed_tree"], uncommitted
    assert merge.uncovered_reviews(ws) == ["code-review"]
    review["reviewed_tree"] = saved
    _write(feature, "src/app.py", "print('later')\n")
    assert merge.uncovered_reviews(ws) == ["code-review"]
    _git(feature, "commit", "-qam", "unreviewed edit")
    assert merge._post_close_review_problems(ws, source=_git(feature, "rev-parse", "HEAD"))
    assert not merge.prepare(state.load(feature, SLUG)).eligible


@pytest.mark.parametrize("known", [True, False])
def test_lead_repair_review_covers_only_its_product_tree(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, known: bool,
) -> None:
    """AD-645: a completed same-provider review must unblock only the reviewed repair."""
    from adlc import affected, lead, runtime_identity, worker_observation

    primary, root = checkouts
    ws = state.load(root, SLUG)
    model = "gpt-6.1-sol"
    owner = dict(id="trial", session_digest="a" * 16, tool="codex", model=model,
                 provider="openai", effort="xhigh")
    choice = {k: owner[k] for k in ("tool", "model", "effort")}
    ws.state.update(execution_mode="lead", runners={"review": ["codex"]}, lead={
        "owner": owner, "selection": choice, "children": [], "checkpoint": None,
        "sessions": [{**owner, "phase_ids": [], "run_seqs": [1]}],
    })
    monkeypatch.setattr(stage_selection, "which", lambda c: c)
    monkeypatch.setattr(lead, "caller", lambda tool: ("a" * 16, 100, "first"))
    monkeypatch.setattr(worker_observation, "_processes", lambda: {100: (1, "first", "codex")})
    _git(root, "config", "core.excludesfile", str(primary.parent / "excludes"))
    (primary.parent / "excludes").write_text(".lead.json\nchild-*.json\n")
    lead.save_local(ws, dict(owner_id="trial", pid=100, pid_started="first", terminal=""))
    ws.state["history"][-1].update(choice, provider="openai")
    ws.path.write_text(yaml.safe_dump(ws.state, sort_keys=False))
    lead.checkpoint(ws, write_closed=True)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "record Lead fixture")
    target = _git(primary, "rev-parse", "origin/main")

    def repair(value: int) -> str:
        _write(root, "src/app.py", f"print({value})\n")
        _git(root, "add", "src/app.py")
        _git(root, "commit", "-qm", "repair")
        return _git(root, "rev-parse", "HEAD")

    def review(head: str) -> None:
        view = state.load(root, SLUG)
        owed = control._effective_next_stage(view)
        assert owed.stage == "code-review"
        selected = stage_selection.select_stage(policy.load(root), view.state, owed.stage, phases=owed.phases)
        assert selected and selected.tool == "codex"
        seq = state.next_seq(view.state)
        path = f"{view.prefix}/code-review-{seq}.md"
        _write(root, path, "## Verdict\nship\n")
        view.state["history"].append({
            **view.state["history"][-1], "stage": owed.stage, "seq": seq,
            "model": model if known else "unknown", "provider": "openai" if known else "unknown",
            "phases": list(owed.phases), "review": path, "verdict": "ship",
            "findings": [], "finding_records": [], "closure_findings": [], "simplicity": "pass",
            "reviewed_tree": affected.tree_hash(root, SLUG), "reviewed_sha": head,
            "request_id": f"trial-{seq}", "base_commit": head,
            "original_report_digest": hashlib.sha256((root / path).read_bytes()).hexdigest(),
        })
        state.save(view)
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", "review repair")

    review(repair(3))
    identity = runtime_identity.RuntimeIdentity(model, "openai", "xhigh")
    monkeypatch.setattr(lead, "caller", lambda tool: ("b" * 16, 101, "second"))
    monkeypatch.setattr(worker_observation, "_processes", lambda: {101: (1, "second", "codex")})
    monkeypatch.setattr(runtime_identity, "resolve", lambda *a, **kw: runtime_identity.Resolved(identity, "measured"))
    monkeypatch.setattr(runtime_identity, "_measured", lambda *a, **kw: (identity, "openai", True))
    restarted = lead.resume(root, SLUG)
    assert restarted["owner"]["id"] != owner["id"]
    if _status(root):
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", "record restarted Lead")
    assert not merge.post_close_review_next(state.load(root, SLUG)).stage
    later = repair(4)
    assert not merge.prepare(state.load(root, SLUG)).eligible
    assert _git(primary, "rev-parse", "origin/main") == target
    review(later)
    prepared = _prepare_after_go(root)
    assert prepared.eligible
    assert _execute(root, prepared).merge_commit == _git(primary, "rev-parse", "origin/main")


# --- AD-642: single-host merge queue freshness -----------------------------------------


def _lock_is_held() -> bool:
    """Probe the disposable heavy-run lock via a fresh open file description."""
    path = heavy_run.lock_path()
    with path.open("a+", encoding="utf-8") as probe:
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(probe, fcntl.LOCK_UN)
        return False


def _start_lock_holder(tmp_path: Path) -> tuple[subprocess.Popen[str], Path]:
    """Hold the disposable heavy-run lock in a real subprocess until `release` exists."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "hold_lock.py"
    script.write_text(
        "import os, sys, time\n"
        "deadline = time.time() + 60\n"
        "while not os.path.exists(sys.argv[1]) and time.time() < deadline:\n"
        "    time.sleep(0.02)\n",
        encoding="utf-8",
    )
    release = tmp_path / "release-lock"
    env = {**os.environ, "PYTHONPATH": str(SRC_ROOT)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "adlc.heavy_run", "--", sys.executable, str(script), str(release)],
        env=env,
        text=True,
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if _lock_is_held():
            return proc, release
        time.sleep(0.02)
    proc.kill()
    proc.wait(timeout=30)
    raise AssertionError("lock holder never acquired heavy-run.lock")


def _wait_for_ticket(timeout: float = 30.0) -> None:
    tickets = heavy_run.lock_path().parent / "heavy-run-tickets"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if tickets.is_dir() and any(tickets.glob("*.json")):
            return
        time.sleep(0.02)
    raise AssertionError("waiter never registered a heavy-run queue ticket")


def test_ad642_attended_proposal_and_already_merged_skip_heavy_run_lock(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """ADLC keep-list items 1 and 7 (AD-642): attended proposal generation without
    a saved go and already-merged deliveries return immediately while heavy_run is
    held; control confirms that after saving go, delivery waits on heavy_run."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    before_head = _git(feature, "rev-parse", "HEAD")

    holder, release = _start_lock_holder(tmp_path)
    try:
        # 1. Attended proposal without go returns immediately with no lock wait and no candidate.
        assert control.main(["merge", SLUG, "--json"], root=feature) == 0
        proposed = json.loads(capsys.readouterr().out)
        assert proposed["approval"] == "pending"
        assert proposed["eligible"] is True
        assert _git(feature, "rev-parse", "HEAD") == before_head
        assert merge_run.calls == []

        # 2. Control: after recording go, delivery queues on heavy_run and builds no candidate while waiting.
        assert _answer(feature, proposed["proposal"]) == 0
        capsys.readouterr()
        outcome: dict[str, Any] = {}

        def run_deliver() -> None:
            outcome["result"] = merge.deliver(state.load(feature, SLUG))

        worker = threading.Thread(target=run_deliver, daemon=True)
        worker.start()
        _wait_for_ticket()
        assert _git(feature, "rev-parse", "HEAD") == before_head
        assert merge_run.calls == []
        release.touch()
        worker.join(timeout=30)
        assert not worker.is_alive()
        assert isinstance(outcome["result"], merge.Executed)
        assert outcome["result"].merge_commit == _remote(primary, "main")
    finally:
        release.touch()
        holder.wait(timeout=30)

    # 3. Already-merged delivery skips heavy_run even while another holder owns it.
    holder2, release2 = _start_lock_holder(tmp_path / "second")
    try:
        (tmp_path / "second").mkdir(exist_ok=True)
        already = merge.deliver(state.load(feature, SLUG))
        assert isinstance(already, merge.Prepared)
        assert already.already_merged is True
        assert already.delivered is True
    finally:
        release2.touch()
        holder2.wait(timeout=30)


def test_ad642_lock_first_builds_fresh_candidate_after_queue_wait(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 7 (AD-642, Runs 18-19): an authorized merge waits on
    heavy_run before creating a candidate; if origin/<target> advances during
    the wait, it builds and verifies against the post-wait tip in one attempt."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    _no_stops(feature)
    before_head = _git(feature, "rev-parse", "HEAD")

    holder, release = _start_lock_holder(tmp_path)
    outcome: dict[str, Any] = {}

    def run_deliver() -> None:
        outcome["result"] = merge.deliver(state.load(feature, SLUG))

    worker = threading.Thread(target=run_deliver, daemon=True)
    worker.start()
    try:
        _wait_for_ticket()
        # No candidate commit or verification starts while queued.
        assert _git(feature, "rev-parse", "HEAD") == before_head
        assert merge_run.calls == []
        post_wait_target = _move_target(primary, {"other.py": "value = 1\n"})
        release.touch()
        worker.join(timeout=30)
    finally:
        release.touch()
        holder.wait(timeout=30)

    assert not worker.is_alive()
    delivered = outcome["result"]
    assert isinstance(delivered, merge.Executed)
    assert delivered.attempts == 1
    assert len(merge_run.calls) == 1
    assert merge_run.calls[0]["target"] == post_wait_target
    merged = _remote(primary, "main")
    assert delivered.merge_commit == merged
    assert merge._is_ancestor(primary, post_wait_target, merged)


@pytest.mark.parametrize("cause", ["conflict", "stop", "retarget"])
def test_ad642_post_wait_invalidation_releases_lock_without_building_candidate(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cause: str,
) -> None:
    """ADLC keep-list items 1 and 7: a conflict, concurrent
    stop, or destination retarget appearing during the queue wait releases
    heavy_run immediately with zero candidate commits and zero tests started."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    if cause == "retarget":
        _git(primary, "branch", "release/v1", "main")
        _git(primary, "push", "-q", "origin", "release/v1")
        _git(feature, "fetch", "-q", "origin", "release/v1")
    proposed = merge.deliver(state.load(feature, SLUG))
    assert isinstance(proposed, merge.Prepared)
    assert _answer(feature, proposed.proposal) == 0
    before_head = _git(feature, "rev-parse", "HEAD")
    before_main = _remote(primary, "main")
    before_release = _remote(primary, "release/v1") if cause == "retarget" else ""
    stale_ws = state.load(feature, SLUG)

    holder, release = _start_lock_holder(tmp_path)
    outcome: dict[str, Any] = {}

    def run_deliver() -> None:
        outcome["result"] = merge.deliver(stale_ws)

    worker = threading.Thread(target=run_deliver, daemon=True)
    worker.start()
    try:
        _wait_for_ticket()
        new_target = ""
        if cause == "conflict":
            new_target = _move_target(primary, {"src/app.py": "print('conflict')\n"})
        elif cause == "retarget":
            ws_rt = state.load(feature, SLUG)
            ws_rt.state["base_branch"] = "release/v1"
            state.save(ws_rt)
            _git(feature, "add", f"docs/features/{SLUG}")
            _git(feature, "commit", "-qm", "retarget during queue wait")
        else:
            assert _answer(feature, proposed.proposal, "stop") == 0
        release.touch()
        worker.join(timeout=30)
    finally:
        release.touch()
        holder.wait(timeout=30)

    assert not worker.is_alive()
    result = outcome["result"]
    assert isinstance(result, merge.Prepared)
    assert merge_run.calls == []
    assert not _lock_is_held()
    if cause == "conflict":
        assert _git(feature, "rev-parse", "HEAD") == before_head
        assert result.conflicts and not result.eligible
        assert result.approval == "valid for this refresh"
        assert _remote(primary, "main") == new_target
        subprocess.run(["git", "merge", "-q", "origin/main"], cwd=feature, capture_output=True)
        _write(feature, "src/app.py", "print('resolved after wait')\n")
        _git(feature, "add", "-A")
        _git(feature, "commit", "-qm", "resolve conflict after wait")
        _run_post_close_critic(
            feature, monkeypatch, stage="code-review", tool="codex", model="gpt-6.1-sol",
            effort="high", report_path=f"docs/features/{SLUG}/code-review-after-wait.md",
        )
        after = merge.deliver(state.load(feature, SLUG))
        assert isinstance(after, merge.Executed) and not after.retryable
        assert _remote(primary, "main") == after.merge_commit
    elif cause == "retarget":
        assert result.target_ref == "release/v1" and result.approval == "pending"
        assert _remote(primary, "main") == before_main
        assert _remote(primary, "release/v1") == before_release
        rel_prop = merge.prepare(state.load(feature, SLUG))
        assert rel_prop.target_ref == "release/v1"
        _approve(feature, rel_prop)
        after = merge.execute(
            state.load(feature, SLUG),
            source=rel_prop.source,
            target=rel_prop.target,
            open_failure="none",
            summary=SUMMARY,
        )
        assert not after.retryable and _remote(primary, "main") == before_main
        assert _remote(primary, "release/v1") == after.merge_commit != before_release
    else:
        assert _git(feature, "rev-parse", "HEAD") == before_head
        assert result.approval == "suspended" and _remote(primary, "main") == before_main
        assert _answer(feature, proposed.proposal, "go") == 0
        after = merge.deliver(state.load(feature, SLUG))
        assert isinstance(after, merge.Executed) and not after.retryable
        assert _remote(primary, "main") == after.merge_commit


@pytest.mark.parametrize("changed", [False, True])
def test_reused_delivery_rechecks_local_evidence_at_admission(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
    changed: bool,
) -> None:
    """AD-726. A newly failed result must displace an otherwise reusable pass."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    proposed = merge.deliver(state.load(feature, SLUG))
    assert isinstance(proposed, merge.Prepared)
    assert _answer(feature, proposed.proposal) == 0
    _record_selected_pass(feature)
    path = workspace.verification_path(feature, SLUG)
    acquire = delivery_lease._try_acquire
    admissions: list[int] = []

    def race(*args: Any, **kwargs: Any) -> Any:
        assert _lock_is_held()
        admissions.append(len(merge_run.calls))
        if changed and len(admissions) == 1:
            rows = verify.delivery_inputs(state.load(feature, SLUG))
            suites = _empty_suites()
            suites["unit"]["cases"]["tests/test_app.py::test_app"] = {"outcome": "failed"}
            rows.append({
                **rows[-1], "seq": 2, "passed": False,
                "final_result": "failed", "suites": suites,
            })
            verify._save_records(path, rows)
        return acquire(*args, **kwargs)

    monkeypatch.setattr(delivery_lease, "_try_acquire", race)
    delivered = merge.deliver(state.load(feature, SLUG))
    assert isinstance(delivered, merge.Executed)
    assert admissions == ([0, 0] if changed else [0])
    assert len(merge_run.calls) == int(changed)
    assert delivered.merge_commit == _remote(primary, "main")


def test_ad642_lock_spans_through_push_main_and_releases_before_completion(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 7 (AD-642, Run 17): heavy_run stays held across
    verification, publish-branch, merge, and push-main, and releases before
    regression.start_full_run and post-completion."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    _move_target(primary, {_BATCH_SCRIPT: _BATCH_SCRIPT_TEXT})
    proposed = merge.deliver(state.load(feature, SLUG))
    assert isinstance(proposed, merge.Prepared)
    assert _answer_full_run(feature, proposed.proposal) == 0

    lock_states: list[tuple[str, bool]] = []
    real_merge_run = merge._merge_run
    real_push = merge._push
    real_complete = merge.complete
    real_start_full = regression.start_full_run

    def spy_merge_run(checkout: Path, slug: str, target: str) -> verify.Report:
        lock_states.append(("prepare", _lock_is_held()))
        return real_merge_run(checkout, slug, target)

    def spy_push(root: Path, sha: str, branch: str, recovery: str) -> str:
        label = "publish-branch" if branch == SLUG else "push-main"
        lock_states.append((label, _lock_is_held()))
        return real_push(root, sha, branch, recovery)

    def spy_start_full(root: Path, commit: str) -> str:
        lock_states.append(("start-full-run", _lock_is_held()))
        return f"full run: stubbed {commit[:12]}"

    def spy_complete(ws: state.Workspace, *, summary: str) -> list[str]:
        lock_states.append(("post-completion", _lock_is_held()))
        return real_complete(ws, summary=summary)

    monkeypatch.setattr(merge, "_merge_run", spy_merge_run)
    monkeypatch.setattr(merge, "_push", spy_push)
    monkeypatch.setattr(regression, "start_full_run", spy_start_full)
    monkeypatch.setattr(merge, "complete", spy_complete)
    assert real_start_full is not None

    delivered = merge.deliver(state.load(feature, SLUG))
    assert isinstance(delivered, merge.Executed)
    assert delivered.merge_commit == _remote(primary, "main")
    assert not _lock_is_held()
    by_phase = dict(lock_states)
    assert by_phase["prepare"] is False
    assert merge_run.calls[0]["held"] is True
    assert by_phase["publish-branch"] is True
    assert by_phase["push-main"] is True
    assert by_phase["start-full-run"] is False
    assert by_phase["post-completion"] is False


def test_ad642_queue_expiry_and_external_non_fast_forward_refresh(
    checkouts: tuple[Path, Path],
    merge_run: _Checks,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 5 and 7 (AD-642): queue expiry preserves saved
    approval with zero candidate commits or dirty files; an external
    non-fast-forward on push-main releases heavy_run and refreshes within
    MAX_CANDIDATE_ATTEMPTS sharing one AdmissionBudget."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)
    proposed = merge.deliver(state.load(feature, SLUG))
    assert isinstance(proposed, merge.Prepared)
    assert _answer(feature, proposed.proposal) == 0
    before_head = _git(feature, "rev-parse", "HEAD")

    # 1. Queue expiry leaves checkout clean, builds no candidate, keeps saved go.
    holder, release = _start_lock_holder(tmp_path)
    monkeypatch.setattr(heavy_run, "ACQUISITION_SECONDS", 0)
    try:
        expired = merge.deliver(state.load(feature, SLUG))
    finally:
        release.touch()
        holder.wait(timeout=30)
    assert isinstance(expired, merge.Prepared)
    assert not expired.eligible
    assert not expired.retryable
    assert expired.approval == "valid for this refresh"
    assert _git(feature, "rev-parse", "HEAD") == before_head
    assert _status(feature) == ""
    assert merge_run.calls == []

    # 2. External push-main race releases heavy_run and refreshes on a shared AdmissionBudget.
    monkeypatch.setattr(heavy_run, "ACQUISITION_SECONDS", 4500)
    real_held = heavy_run.held
    seen_budgets: list[int] = []

    @contextlib.contextmanager
    def spy_held(command: str, slug: str = "", *, on_wait=None, budget=None):
        seen_budgets.append(id(budget))
        with real_held(command, slug, on_wait=on_wait, budget=budget) as waited:
            yield waited

    real_push = merge._push
    raced = {"done": False, "moved": ""}

    def racing_push(root: Path, sha: str, branch: str, recovery: str) -> str:
        if branch == "main" and not raced["done"]:
            raced["done"] = True
            raced["moved"] = _move_target(primary, {"remote_peer.py": "peer = 1\n"})
        return real_push(root, sha, branch, recovery)

    monkeypatch.setattr(heavy_run, "held", spy_held)
    monkeypatch.setattr(merge, "_push", racing_push)

    delivered = merge.deliver(state.load(feature, SLUG))
    assert isinstance(delivered, merge.Executed)
    assert delivered.attempts == 2
    assert len(seen_budgets) == 2
    assert seen_budgets[0] == seen_budgets[1]
    assert not _lock_is_held()
    assert delivered.merge_commit == _remote(primary, "main")
    assert merge._is_ancestor(primary, raced["moved"], delivered.merge_commit)


def test_merge_refuses_narrowed_check_config_into_default_or_protected_branch(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`./adlc merge` refuses delivering `enabled: false` or `selection != 'reach'`
    into the default branch or `protected_branches`, while permitting non-default
    batch branches and permitting delivery once full check settings are restored."""
    primary, feature = checkouts
    monkeypatch.setattr(merge.linear, "client", _no_linear_read)

    # Create non-default `batch/new-pricing` and protected `prod` on origin
    # (recording `protected_branches: [prod]` on `origin/prod` itself too).
    main_sha = _git(primary, "rev-parse", "main")
    _git(primary, "push", "-q", "origin", f"{main_sha}:refs/heads/batch/new-pricing")
    _git(primary, "switch", "-q", "-c", "prod")
    primary_cfg = (primary / ".adlc/config.yml").read_text(encoding="utf-8")
    _write(
        primary,
        ".adlc/config.yml",
        primary_cfg.rstrip() + "\nprotected_branches:\n  - prod\n",
    )
    _git(primary, "add", ".adlc/config.yml")
    _git(primary, "commit", "-qm", "protect prod on prod")
    _git(primary, "push", "-q", "origin", "prod")
    _git(primary, "switch", "-q", "main")

    cfg_path = feature / ".adlc/config.yml"
    original_cfg = cfg_path.read_text(encoding="utf-8")
    narrowed_cfg = (
        original_cfg.rstrip()
        + "\nprotected_branches:\n  - prod\n"
        + "checks:\n"
        + "  commands:\n"
        + "    - name: browser-e2e\n"
        + "      command: ['true']\n"
        + "      scope: final\n"
        + "      enabled: false\n"
        + "  pytest:\n"
        + "    integration:\n"
        + "      selection: changed-tests\n"
    )
    _write(feature, ".adlc/config.yml", narrowed_cfg)
    _git(feature, "add", ".adlc/config.yml")
    _git(feature, "commit", "-qm", "chore: narrow checks for batch experiment")
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-review",
        tool="antigravity",
        model="gemini-4-neon",
        effort="high",
        report_path=f"docs/features/{SLUG}/code-review-config.md",
    )

    # 1. Targeting default branch `main` refuses narrowed config.
    prepared_main = merge.prepare(state.load(feature, SLUG))
    assert not prepared_main.eligible
    assert any(
        "delivery to main requires full check configuration in .adlc/config.yml" in p
        for p in prepared_main.problems
    )

    # 2. Targeting protected branch `prod` also refuses narrowed config.
    ws_prod = state.load(feature, SLUG)
    ws_prod.state["base_branch"] = "prod"
    state.save(ws_prod)
    _git(feature, "add", f"docs/features/{SLUG}/adlc.yml")
    _git(feature, "commit", "-qm", "chore: target prod")
    prepared_prod = merge.prepare(state.load(feature, SLUG))
    assert not prepared_prod.eligible
    assert any(
        "delivery to prod requires full check configuration in .adlc/config.yml" in p
        for p in prepared_prod.problems
    )

    # 3. Targeting non-default `batch/new-pricing` allows narrowed config.
    ws_batch = state.load(feature, SLUG)
    ws_batch.state["base_branch"] = "batch/new-pricing"
    state.save(ws_batch)
    _git(feature, "add", f"docs/features/{SLUG}/adlc.yml")
    _git(feature, "commit", "-qm", "chore: target batch branch")
    prepared_batch = merge.prepare(state.load(feature, SLUG))
    assert prepared_batch.eligible is True

    # 4. Restoring `enabled: true` and `selection: reach` re-enables delivery to `main`.
    restored_cfg = (
        original_cfg.rstrip()
        + "\nprotected_branches:\n  - prod\n"
        + "checks:\n"
        + "  commands:\n"
        + "    - name: browser-e2e\n"
        + "      command: ['true']\n"
        + "      scope: final\n"
        + "      enabled: true\n"
        + "  pytest:\n"
        + "    integration:\n"
        + "      selection: reach\n"
    )
    ws_main = state.load(feature, SLUG)
    ws_main.state.pop("base_branch", None)
    state.save(ws_main)
    _write(feature, ".adlc/config.yml", restored_cfg)
    _git(feature, "add", ".adlc/config.yml", f"docs/features/{SLUG}/adlc.yml")
    _git(feature, "commit", "-qm", "chore: restore full checks for main")
    _run_post_close_critic(
        feature,
        monkeypatch,
        stage="code-review",
        tool="antigravity",
        model="gemini-4-neon",
        effort="high",
        report_path=f"docs/features/{SLUG}/code-review-restored.md",
    )
    prepared_restored = merge.prepare(state.load(feature, SLUG))
    assert prepared_restored.eligible is True
