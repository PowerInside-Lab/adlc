"""Exact feature accounting and its operator, command-lock, and reset boundaries."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import threading
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from test_adlc_control import (
    _PLAN,
    _REVIEW_WITHOUT_FINDINGS,
    AUDIT_ARGUMENTS,
    _write,
    approve_owed,
    complete_scope,
    open_scope,
    read,
    run,
)
from test_adlc_control import measured_git_reads as measured_git_reads
from test_adlc_control import repo as repo

from adlc import commit, control, coordination, install, spending, state, workspace
from adlc.state import StateError

LOCAL = "http://127.0.0.1:8100"


@pytest.fixture(autouse=True)
def isolated_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def _config(text: str) -> None:
    path = Path(os.environ["XDG_CONFIG_HOME"]) / "adlc/budget.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _plan_reviewed(root: Path) -> None:
    open_scope(root)
    complete_scope(root)
    approve_owed(root)
    _write(root, "docs/features/demo/plan.md", _PLAN)
    assert run(root, "begin", "plan", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            root,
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
    _write(root, "docs/features/demo/plan-review.md", _REVIEW_WITHOUT_FINDINGS)
    assert run(root, "begin", "plan-review", "demo", *AUDIT_ARGUMENTS) == 0
    assert (
        run(
            root,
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
    approve_owed(root)


def _begin_implement(root: Path) -> None:
    _plan_reviewed(root)
    assert run(root, "begin", "implement", "demo", *AUDIT_ARGUMENTS) == 0


def _start(
    root: Path,
    item: str = "instant-audit",
    *,
    units: str = "28",
    calls: str = "0",
    kind: str = "acceptance",
    identity: list[str] | None = None,
    outside: str | None = None,
    basis: str = "Selected tool ceilings; the stop is the available dollars.",
) -> int:
    identity = (
        identity if identity is not None else ["--account", "acme", "--target", LOCAL]
    )
    return run(
        root,
        "spend",
        "start",
        "demo",
        "--item",
        item,
        "--kind",
        kind,
        "--basis",
        basis,
        "--units",
        units,
        "--calls",
        calls,
        *identity,
        *(["--outside-usd", outside] if outside is not None else []),
    )


def _paid(root: Path) -> list[dict[str, Any]]:
    return read(root).get("paid_runs") or []


def _record(root: Path) -> bytes:
    return workspace.state_path(root, "demo").read_bytes()


def _refused(
    capsys: pytest.CaptureFixture[str], root: Path, call: Any, actor: str
) -> str:
    before = _record(root)
    capsys.readouterr()
    assert call() == 1
    error = capsys.readouterr().err
    assert f"next ({actor})" in error, error
    assert _record(root) == before
    return error


def _question(root: Path) -> str:
    assert (
        run(
            root,
            "question",
            "add",
            "demo",
            "paid-run: Increase this feature by USD 3 for the requested run?",
            "--class",
            "product",
            "--default",
            "do not increase",
        )
        == 0
    )
    return read(root)["open_questions"][-1]["id"]


def _grant(
    root: Path,
    question: str,
    amount: str = "3",
    answer: str = "Yes, increase by USD 3.",
) -> int:
    return run(
        root,
        "spend",
        "authorize",
        "demo",
        "--question",
        question,
        "--additional-usd",
        amount,
        "--decision",
        answer,
        "--default-accepted",
        "false",
    )


def _restart(root: Path, *, replaces: bool = False) -> None:
    ws = state.load(root, "demo")
    old = copy.deepcopy(spending._open_run(ws.state))
    assert old
    control.abandon_interrupted_run(ws)
    ws.state["execution"].append(
        {
            **old,
            "seq": state.next_seq(ws.state),
            **({"replaces": old["seq"]} if replaces else {}),
        }
    )
    state.save(ws)


def test_budget_survives_stages_and_requires_only_the_exact_increase(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _begin_implement(repo)
    assert _start(repo) == 0
    assert run(repo, "spend", "end", "demo", "P1", "--usd", "30") == 0
    _restart(repo)
    ws = state.load(repo, "demo")
    spending._open_run(ws.state)["stage"] = "resolve"
    # The deterministic spending owner needs an eligible stage, not a live review.
    for item, spent in (("repair", "15"), ("next", "7")):
        assert spending.start(
            ws,
            state.now(),
            item_id=item,
            kind="instruction",
            basis="Metered model ceiling",
            units="0",
            calls="2",
            harness="test",
            model="test-model",
        )
        identifier = f"P{len(ws.state['paid_runs'])}"
        assert spending.end(
            ws, state.now(), identifier, units="0", calls="2", usd=spent
        )
    assert spending.totals(ws.state)["available"] == Decimal(-2)
    before = copy.deepcopy(ws.state)
    with pytest.raises(StateError) as error:
        spending.start(
            ws,
            state.now(),
            item_id="again",
            kind="instruction",
            basis="Metered model ceiling",
            units="0",
            calls="1",
            harness="test",
            model="test-model",
        )
    assert error.value.operator_item == "paid-run"
    assert ws.state == before
    # Restore the normal stage fixture before exercising the answer writer.
    spending._open_run(ws.state)["stage"] = "implement"
    state.save(ws)
    question = _question(repo)
    assert _grant(repo, question) == 0
    assert _start(repo) == 0
    assert _paid(repo)[-1]["reserved"]["usd"] == "1"
    assert spending.totals(read(repo))["available"] == 0
    _refused(capsys, repo, lambda: _grant(repo, question), "caller")


@pytest.mark.parametrize("answer", ["", "explain"])
def test_no_substantive_answer_keeps_the_question_and_budget(
    repo: Path, capsys: pytest.CaptureFixture[str], answer: str
) -> None:
    _begin_implement(repo)
    question = _question(repo)
    _refused(capsys, repo, lambda: _grant(repo, question, answer=answer), "caller")
    assert read(repo)["open_questions"][-1]["id"] == question
    assert spending.totals(read(repo))["grants"] == 0


def test_refusal_and_unrelated_question_grant_nothing(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _begin_implement(repo)
    question = _question(repo)
    assert (
        run(
            repo,
            "question",
            "answer",
            "demo",
            question,
            "--decision",
            "Do not increase.",
            "--by",
            "user",
            "--default-accepted",
            "true",
        )
        == 0
    )
    _refused(capsys, repo, lambda: _grant(repo, question), "caller")
    assert spending.totals(read(repo))["grants"] == 0
    assert (
        run(
            repo,
            "question",
            "add",
            "demo",
            "Choose the product name",
            "--class",
            "product",
            "--default",
            "keep it",
        )
        == 0
    )
    _refused(
        capsys,
        repo,
        lambda: _grant(repo, read(repo)["open_questions"][-1]["id"]),
        "caller",
    )


@pytest.mark.parametrize(
    "field,value",
    [("decided_by", "default"), ("class", "engineering-local"), ("stage", "plan")],
)
def test_invalid_grant_authority_is_rejected(
    repo: Path, field: str, value: str
) -> None:
    _begin_implement(repo)
    assert _grant(repo, _question(repo)) == 0
    record = read(repo)
    record["decisions"][-1][field] = value
    assert spending.record_problems(record)


def test_configuration_is_read_again_and_never_rewrites_historical_authority(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _begin_implement(repo)
    assert _start(repo) == 0
    assert run(repo, "spend", "end", "demo", "P1", "--usd", "30") == 0
    _config("feature_budget_usd = 0\n")
    _refused(capsys, repo, lambda: _start(repo), "operator, paid-run")
    assert spending.record_problems(read(repo)) == []
    _config("feature_budget_usd = 60.1\n")
    assert _start(repo) == 0
    assert _paid(repo)[-1]["reserved"]["usd"] == "30.1"
    assert spending.totals(read(repo))["available"] == 0
    _config("feature_budget_usd = 0.1\n")
    assert spending.configured_budget() == Decimal("0.1")
    assert spending.record_problems(read(repo)) == []


@pytest.mark.parametrize(
    "kind,identity",
    [
        ("instruction", ["--harness", "cli", "--model", "model", "--target", LOCAL]),
        ("proposal", ["--account", "acme", "--target", "https://remote.example"]),
    ],
)
def test_missing_mixed_and_remote_identities_are_refused(
    repo: Path, capsys: pytest.CaptureFixture[str], kind: str, identity: list[str]
) -> None:
    _begin_implement(repo)
    _refused(capsys, repo, lambda: _start(repo, kind=kind, identity=identity), "caller")


def test_stage_eligibility_does_not_expand_with_the_budget(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    open_scope(repo)
    _refused(capsys, repo, lambda: _start(repo), "caller")


def test_unknown_lower_bound_and_overrun_are_retained_without_clipping(
    repo: Path,
) -> None:
    _begin_implement(repo)
    assert _start(repo) == 0
    assert (
        run(
            repo,
            "spend",
            "end",
            "demo",
            "P1",
            "--usd",
            "25.123456",
            "--unknown",
            "usd",
            "--calls",
            "200",
            "--evidence",
            "private report and parent IDs",
        )
        == 0
    )
    assert spending.totals(read(repo))["accounted"] == Decimal("25.123456")
    assert _paid(repo)[0]["actual"]["calls"] == 200
    assert _start(repo) == 0
    assert run(repo, "spend", "end", "demo", "P2", "--usd", "30") == 0
    assert spending.totals(read(repo))["available"] == Decimal("-5.123456")
    assert spending.record_problems(read(repo)) == []


def test_later_stage_can_settle_an_earlier_open_reservation(repo: Path) -> None:
    _begin_implement(repo)
    assert _start(repo) == 0
    _restart(repo)
    assert spending.unended(read(repo)) == []
    assert spending.totals(read(repo))["available"] == 0
    assert run(repo, "spend", "end", "demo", "P1", "--usd", "12.000001") == 0
    assert spending.totals(read(repo))["available"] == Decimal("37.999999")
    assert run(repo, "spend", "end", "demo", "P1") == 1


def test_refused_requests_count_provider_charge(repo: Path) -> None:
    """Five requests that a provider refused cost what it charged, here zero.

    The baseline of `person-brand-kind` settled the same five at US$10, the
    greater of the reservation and the known cost.
    """
    _begin_implement(repo)
    assert _start(repo, units="5", calls="5") == 0
    assert run(repo, "spend", "end", "demo", "P1", "--calls", "5", "--usd", "0") == 0
    assert spending.totals(read(repo))["accounted"] == 0


def test_spending_closure_is_idempotent_and_keeps_referenced_ids_occupied(
    repo: Path,
) -> None:
    _begin_implement(repo)
    baseline = read(repo)
    assert _grant(repo, _question(repo)) == 0
    assert _start(repo) == 0
    snapshot = read(repo)
    restored = copy.deepcopy(baseline)
    spending.retain_spending(restored, snapshot)
    spending.retain_spending(restored, snapshot)
    assert restored["paid_runs"] == snapshot["paid_runs"]
    assert restored["decisions"] == snapshot["decisions"]
    assert spending.record_problems(restored) == []
    assert state.next_id(restored, "Q") == "Q2"
    assert state.next_id(restored, "D") != snapshot["decisions"][-1]["id"]
    assert spending.totals(restored)["available"] == 0


def test_secret_shaped_basis_is_refused(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _begin_implement(repo)
    _refused(capsys, repo, lambda: _start(repo, basis="lin_api_" + "a" * 48), "caller")


def _finish_implement(root: Path) -> int:
    assert run(root, "phase", "start", "demo", "ph1-first-thing") == 0
    assert run(root, "phase", "end", "demo", "ph1-first-thing") == 0
    finish = ["finish", "demo", "--verdict", "done", "--notes", "Built."]
    return run(root, *finish, "--phases", "ph1-first-thing", *AUDIT_ARGUMENTS)


def test_finish_refuses_an_unended_paid_run(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _begin_implement(repo)
    assert _start(repo) == 0
    capsys.readouterr()
    assert _finish_implement(repo) == 1
    assert "next (caller)" in capsys.readouterr().err
    assert next(r for r in read(repo)["execution"] if r["kind"] == "run")
    assert _paid(repo)[0]["ended"] is None


# --- the lock -----------------------------------------------------------------------


def test_decision_write_cannot_erase_a_spending_reservation(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A `decide` that loaded the record before a reservation saves only after
    `spend start` waited for it, so neither write erases the other."""
    _begin_implement(repo)
    loaded, release = threading.Event(), threading.Event()
    real_load = state.load
    results: list[int] = []

    def slow_load(root: Path, slug: str) -> state.Workspace:
        found = real_load(root, slug)
        if threading.current_thread() is writer:
            loaded.set()
            release.wait(10)
        return found

    monkeypatch.setattr(state, "load", slow_load)
    question = ["--question", "Which fixture Account?", "--decision", "acme"]
    writer = threading.Thread(
        target=lambda: results.append(
            run(repo, "decide", "demo", *question, "--by", "default")
        )
    )
    writer.start()
    try:
        assert loaded.wait(10)
        monkeypatch.setattr(coordination, "LOCK_WAIT_SECONDS", 0.2)
        _refused(capsys, repo, lambda: _start(repo), "caller")
    finally:
        release.set()
        writer.join()
    assert results == [0]
    assert _start(repo) == 0
    record = read(repo)
    assert record["decisions"][-1]["question"] == "Which fixture Account?"
    assert [p["id"] for p in record["paid_runs"]] == ["P1"]


@pytest.mark.parametrize("finished", [False, True], ids=["run-open", "run-finished"])
def test_a_stale_commit_snapshot_cannot_erase_a_spending_reservation(
    repo: Path, monkeypatch: pytest.MonkeyPatch, finished: bool
) -> None:
    """A commit whose caller loaded the record before a `begin` and a `spend
    start` reads the record again under the lock, so its observation copy
    keeps the reservation, or it refuses the open run and saves nothing."""
    _plan_reviewed(repo)
    stale = state.load(repo, "demo")
    assert run(repo, "begin", "implement", "demo", *AUDIT_ARGUMENTS) == 0
    assert _start(repo) == 0
    if finished:
        assert run(repo, "spend", "end", "demo", "P1") == 0
        assert _finish_implement(repo) == 0
    note = "the worker report named no commit"
    pending = {
        "at": state.now(),
        "stage": "implement",
        "source": "coordinator",
        "tool": "claude-code",
        "kind": "blocked",
        "count": 1,
        "note": note,
        "copied": False,
    }
    driver = workspace.workspace_dir(repo, "demo") / coordination.STATE_FILE
    body = {"slug": "demo", "worktree": str(repo), "observations": [pending]}
    driver.write_text(json.dumps(body), encoding="utf-8")

    def no_git(
        root: Path, selection: list[str], message: str, *, trailers: tuple[str, ...]
    ) -> commit.Result:
        # This repository has no commit; the save under test comes before it.
        return commit.Result(commit="c", parent="p", paths=tuple(selection))

    monkeypatch.setattr(commit, "commit_paths", no_git)
    if finished:
        commit.run(stale, paths=(), message="implement(demo): built")
        assert read(repo)["observations"][-1]["note"] == note
    else:
        before = _record(repo)
        with pytest.raises(StateError):
            commit.run(stale, paths=(), message="implement(demo): built")
        assert _record(repo) == before
    assert [p["id"] for p in read(repo)["paid_runs"]] == ["P1"]


def test_competing_reservations_cannot_spend_the_same_remainder(repo: Path) -> None:
    _begin_implement(repo)
    results: list[int] = []
    start = threading.Barrier(2)

    def reserve() -> None:
        start.wait(timeout=10)
        results.append(_start(repo))

    workers = [threading.Thread(target=reserve) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=15)
        assert not worker.is_alive()
    assert sorted(results) == [0, 1]
    assert spending.totals(read(repo))["accounted"] == 50


# --- the stop amount ------------------------------------------------------------------


def _configure_stop_file(root: Path, rel: str = ".dev-cli/spend-stop.json") -> None:
    _write(
        root,
        ".adlc/config.yml",
        f"version: 1\nspending:\n  stop_file: {rel}\n",
    )


def _stop_file(root: Path) -> Path:
    return root / ".dev-cli" / "spend-stop.json"


def test_stop_file_is_omitted_when_spending_is_unconfigured(repo: Path) -> None:
    """Keep-list item 3: without `spending.stop_file` configured, no stop file
    is created; control with `spending.stop_file` configured writes it."""
    _begin_implement(repo)
    assert _start(repo) == 0
    assert not _stop_file(repo).exists()
    assert run(repo, "spend", "end", "demo", "P1", "--usd", "1") == 0
    assert not _stop_file(repo).exists()

    # Control: configuring spending.stop_file writes and removes it on end.
    _configure_stop_file(repo)
    assert _start(repo, item="second") == 0
    assert _stop_file(repo).is_file()
    assert json.loads(_stop_file(repo).read_text())["paid_run"] == "P2"
    assert run(repo, "spend", "end", "demo", "P2", "--usd", "1") == 0
    assert not _stop_file(repo).exists()


def test_stop_file_follows_row(repo: Path) -> None:
    _configure_stop_file(repo)
    _begin_implement(repo)
    assert not _stop_file(repo).exists()
    assert _start(repo) == 0
    stop = json.loads(_stop_file(repo).read_text())
    row = _paid(repo)[0]
    assert (stop["paid_run"], stop["stop_usd"], stop["started"]) == (
        "P1",
        "50",
        row["started"],
    )
    assert run(repo, "spend", "end", "demo", "P1", "--usd", "1") == 0
    assert not _stop_file(repo).exists()
    instruction = ["--harness", "test-cli", "--model", "test-model"]
    assert _start(repo, kind="instruction", identity=instruction) == 0
    assert not _stop_file(repo).exists()


def test_end_leaves_the_stop_file_of_another_run(repo: Path) -> None:
    """The stack stop file can belong to another paid run; the end of P1 keeps
    that file, so the other run stays bounded by its budget."""
    _configure_stop_file(repo)
    _begin_implement(repo)
    assert _start(repo) == 0
    _stop_file(repo).write_text(json.dumps({"paid_run": "P9"}))
    assert run(repo, "spend", "end", "demo", "P1", "--usd", "1") == 0
    assert _stop_file(repo).exists()


def test_failed_save_keeps_the_stop_of_the_open_row(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_stop_file(repo)
    _begin_implement(repo)
    assert _start(repo) == 0

    def refuse(_ws: object) -> None:
        raise StateError("nothing was written", "repair the record")

    monkeypatch.setattr(state, "save", refuse)
    assert run(repo, "spend", "end", "demo", "P1", "--usd", "1") != 0
    monkeypatch.undo()
    assert _paid(repo)[0]["ended"] is None
    assert json.loads(_stop_file(repo).read_text())["paid_run"] == "P1"


def test_outside_ceilings_and_stack_share_fit_stop(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _configure_stop_file(repo)
    _config("feature_budget_usd = 10\n")
    _begin_implement(repo)
    identity = ["--account", "persona", "--target", LOCAL]
    _refused(
        capsys,
        repo,
        lambda: _start(repo, kind="persona", identity=identity, outside="11"),
        "caller",
    )
    assert _paid(repo) == [] and not _stop_file(repo).exists()
    assert _start(repo, kind="persona", identity=identity, outside="4") == 0
    stop = json.loads(_stop_file(repo).read_text())
    assert _paid(repo)[0]["reserved"]["usd"] == "10"
    assert (stop["stop_usd"], stop["outside_usd"], stop["run_stop_usd"]) == (
        "6",
        "4",
        "10",
    )


def test_external_paid_run_tracks_https_provider_without_stack_stop(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Direct paid calls to an external provider use `--kind external` with an
    https non-loopback `--target`, write no stack stop file, validate cleanly,
    and account actual spend against the feature budget."""
    _configure_stop_file(repo)
    _config("feature_budget_usd = 20\n")
    _begin_implement(repo)

    for bad in (
        ["--target", "http://api.example.com/v1"],
        ["--target", "https://localhost:8443/v1"],
        ["--target", "https://localhost./v1"],
        ["--target", "https://127.0.0.1/v1"],
        ["--target", "https://127.0.0.2/v1"],
        ["--target", "https://[::1]/v1"],
        ["--target", "https://user:pass@api.example.com/v1"],
        ["--target", "https://api.example.com/v1?key=1"],
        ["--target", "https://api.example.com:99999/v1"],
        ["--target", "https://api.example.com/v1", "--account", "acme"],
        ["--target", "https://api.example.com/v1", "--harness", "cli", "--model", "m"],
    ):
        _refused(
            capsys,
            repo,
            lambda b=bad: _start(repo, kind="external", identity=b),
            "caller",
        )
    assert _paid(repo) == [] and not _stop_file(repo).exists()

    target = "https://api.example.com/v1"
    assert _start(repo, item="supplier-pilot", kind="external", identity=["--target", target]) == 0
    assert not _stop_file(repo).exists()
    row = _paid(repo)[0]
    assert row["kind"] == "external" and row["target"] == target
    assert "account" not in row and "harness" not in row and "model" not in row
    assert spending.record_problems(read(repo)) == []
    assert target in "\n".join(spending.status_lines(read(repo)))

    # Ending an external run leaves an unrelated/unreadable stack stop file untouched.
    _stop_file(repo).parent.mkdir(parents=True, exist_ok=True)
    _stop_file(repo).write_text("not-json", encoding="utf-8")
    assert run(repo, "spend", "end", "demo", "P1", "--units", "3", "--calls", "9", "--usd", "1.25") == 0
    assert _stop_file(repo).is_file()
    assert spending.record_problems(read(repo)) == []
    totals = spending.totals(read(repo))
    assert str(totals["accounted"]) == "1.25" and str(totals["available"]) == "18.75"


def _persona_argv(*options: str) -> list[str]:
    # Record entry before reading the row so even a premature launch is visible.
    probe = """
import json, sys, yaml
from pathlib import Path
with Path("starts").open("a") as stream:
    print(json.dumps(sys.argv[1:]), file=stream)
row = yaml.safe_load(Path("docs/features/demo/adlc.yml").read_text())["paid_runs"][-1]
stop = json.loads(Path(".dev-cli/spend-stop.json").read_text())
assert row["ended"] is None and row["id"] == stop["paid_run"]
assert stop["stop_usd"] == "42" and row["reserved"]["usd"] == "50"
sys.exit(17)
"""
    return [
        "spend", "run", "demo", "--item", "guide-trial", "--kind", "persona",
        "--basis", "Local guide trial", "--units", "1", "--calls", "2",
        "--account", "acme", "--target", LOCAL, "--outside-usd", "8",
        "--harness", "assistant", "--model", "demo-model", *options,
        "--", sys.executable, "-c", probe, "a b", "", "--", "$(touch injected)",
    ]


def _persona_command(root: Path, *options: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "adlc", *_persona_argv(*options)],
        cwd=root, capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(Path(control.__file__).parents[1])},
    )


@pytest.fixture
def persona_repo(repo: Path) -> Path:
    _config("feature_budget_usd = 50")
    _configure_stop_file(repo)
    _begin_implement(repo)
    return repo


def test_persona_launch_requires_saved_admission(persona_repo: Path) -> None:
    """AD-658: LT-1190 and LT-1286 launched a guide after a refused start."""
    repo = persona_repo
    starts = repo / "starts"

    def refused(*options: str) -> None:
        result = _persona_command(repo, *options)
        assert result.returncode == 1, result.stderr
        assert not starts.exists()

    invalid = _persona_command(repo, "private-argument")
    assert invalid.returncode == 2 and "private-argument" not in invalid.stderr
    assert not starts.exists()
    refused("--item", "New-user persona michael/clear")
    refused("--target", "https://remote.example")
    refused("--account", "")
    refused("--model", "lin_api_" + "a" * 48)
    _config("feature_budget_usd = 0")
    refused()
    _config("feature_budget_usd = 50")
    _stop_file(repo).mkdir(parents=True)
    refused()
    _stop_file(repo).rmdir()

    result = _persona_command(repo)
    assert result.returncode == 17, result.stderr
    assert json.loads(starts.read_text()) == ["a b", "", "--", "$(touch injected)"]
    assert not (repo / "injected").exists()
    assert b"$(touch injected)" not in _record(repo)
    (row,) = _paid(repo)
    assert (row["harness"], row["model"]) == ("assistant", "demo-model")
    assert row["ended"] is None and row["actual"] is None


def test_spend_run_requires_both_codex_prompts(persona_repo: Path) -> None:
    """A broad ADLC allow must not authorize an arbitrary paid command."""
    repo = persona_repo
    rules = repo / ".codex/rules/adlc.rules"
    rules.parent.mkdir()
    rules.write_bytes(b"\xff")
    assert _persona_command(repo).returncode == 1
    rules.unlink()
    rules.symlink_to(repo / "absent")
    assert _persona_command(repo).returncode == 1
    rules.unlink()
    for incomplete in ("", *install._SPEND_RUN_PROMPTS.splitlines(keepends=True)):
        rules.write_text(incomplete + install._CODEX_RULE_BUNDLE)
        assert _persona_command(repo).returncode == 1
        assert not (repo / "starts").exists()
    assert not _paid(repo)
    install.require_spend_run_prompts(repo, repair=True)
    result = _persona_command(repo)
    assert result.returncode == 17, result.stderr


def test_spend_run_does_not_launch_after_partial_save(
    persona_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep item 3: even a late save error must prevent paid execution."""
    from adlc import lead

    repo = persona_repo

    def fail_after_writes(*args: Any) -> None:
        raise StateError("save failed after the reservation reached disk")

    with monkeypatch.context() as patch:
        patch.setattr(lead, "record_saved", fail_after_writes)
        patch.setattr(os, "execvpe", lambda *_: pytest.fail("started after save failure"))
        assert run(repo, *_persona_argv()) == 1
    assert _paid(repo)[0]["ended"] is None
    assert run(repo, "spend", "end", "demo", "P1", "--units", "0", "--calls", "0", "--usd", "0") == 0
    result = _persona_command(repo)
    assert result.returncode == 17, result.stderr
