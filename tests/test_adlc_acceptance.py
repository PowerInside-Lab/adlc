"""A part answer cannot approve another part or a changed trial."""

from __future__ import annotations

import copy
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from test_adlc_control import (
    _ACCEPTED,
    _FIXED_FINDING,
    AUDIT_ARGUMENTS,
    _code_reviewed,
    _finish,
    _resolve_pass,
    _write,
    approve_owed,
    read,
    rows,
    run,
)
from test_adlc_control import committed_template as committed_template
from test_adlc_control import measured_git_reads as measured_git_reads
from test_adlc_control import repo as repo

from adlc import (
    acceptance,
    affected,
    lifecycle,
    workflow_rules,
)
from adlc.state import StateError

#: Read at import, before the `repo` fixture replaces it with a constant.
_REAL_TREE_HASH = affected.tree_hash

REPORT = "docs/features/demo/accept.md"
WORDS = "I tried this part and accept its result."
TWO_PARTS = _ACCEPTED.replace(
    "main-result | The feature works",
    "first-result | The first result works",
).replace(
    "\n\n## Findings",
    "\n| second-result | The second result works | The second command succeeded | Inspect the second result | * |\n\n## Findings",
)


def _start(root: Path, text: str = TWO_PARTS) -> None:
    _code_reviewed(root)
    _write(root, REPORT, text)
    approve_owed(root)
    assert run(root, "begin", "accept", "demo", *AUDIT_ARGUMENTS) == 0


def _open(root: Path, part: str, *extra: str) -> int:
    return run(
        root,
        "wait",
        "open",
        "demo",
        "--kind",
        "human-wait",
        "--reason",
        "acceptance",
        "--part",
        part,
        "--trial-report",
        REPORT,
        *extra,
    )


def _answer(
    root: Path, disposition: str = "accepted", words: str = WORDS, *extra: str
) -> int:
    return run(
        root,
        "wait",
        "close",
        "demo",
        "--kind",
        "human-wait",
        "--disposition",
        disposition,
        "--operator-words",
        words,
        *extra,
    )


def _both(root: Path, report: str = REPORT) -> None:
    for part in ("first-result", "second-result"):
        assert _open(root, part, "--trial-report", report) == 0
        assert _answer(root) == 0


@pytest.mark.parametrize(
    "words",
    [
        "",
        "explain",
        "Explain.",
        "still trying",
        "timeout",
        "cancelled",
        "comment",
        "more time",
        "Can you explain?",
        "Report a defect",
        "  REPORT A DEFECT!...  ",
    ],
)
def test_non_verdict_input_and_generic_close_leave_the_wait_open(
    repo: Path, words: str
) -> None:
    _start(repo)
    assert _open(repo, "first-result") == 0
    before = (repo / "docs/features/demo/adlc.yml").read_bytes()
    assert _answer(repo, words=words) == 1
    assert run(repo, "wait", "close", "demo", "--kind", "human-wait") == 1
    assert (repo / "docs/features/demo/adlc.yml").read_bytes() == before


@pytest.mark.parametrize("change", ["duplicate-id", "empty"])
def test_inventory_refuses_missing_or_duplicate_parts(repo: Path, change: str) -> None:
    text = TWO_PARTS
    if change == "duplicate-id":
        text = text.replace("second-result", "first-result")
    else:
        text = "\n".join(
            line
            for line in text.splitlines()
            if not line.startswith(("| first-result", "| second-result"))
        )
    _start(repo, text)
    # An empty inventory has no part to open, so its trial is frozen without
    # --part; a part wait of a duplicate ID is the first use of the inventory.
    if change == "duplicate-id":
        assert _open(repo, "first-result") == 1
    else:
        assert _freeze(repo, REPORT) == 1
    assert "trial" not in rows(repo, "run")[0]


def test_freezing_prevents_silent_inventory_and_evidence_changes(repo: Path) -> None:
    _start(repo)
    assert _open(repo, "first-result") == 0
    revision = rows(repo, "run")[0]["trial"]["revision"]
    assert _answer(repo) == 0
    _write(
        repo,
        REPORT,
        TWO_PARTS
        + "\n## Part verdicts\n\nFirst part accepted.\n\n## Trial log\n\nCreated sandbox.\n",
    )
    assert _open(repo, "second-result") == 0
    assert rows(repo, "run")[0]["trial"]["revision"] == revision
    _write(
        repo,
        REPORT,
        TWO_PARTS.replace("The second command succeeded", "A changed result"),
    )
    assert _answer(repo) == 1
    assert _finish(repo, "accepted", "--review", REPORT) == 1
    _write(
        repo,
        REPORT,
        TWO_PARTS.replace(
            "| second-result | The second result works | The second command succeeded | Inspect the second result | * |\n",
            "",
        ),
    )
    assert _answer(repo) == 1


def test_defects_need_bound_answers_and_findings(repo: Path) -> None:
    _start(repo)
    assert _open(repo, "first-result") == 0
    assert (
        _answer(repo, "defects", "This part has defects; the result is missing.") == 0
    )
    assert _open(repo, "second-result") == 0
    assert _answer(repo) == 0
    assert _finish(repo, "defects", "--review", REPORT) == 1
    _write(repo, REPORT, TWO_PARTS + _FIXED_FINDING)
    assert _finish(repo, "accepted", "--review", REPORT) == 1
    assert _finish(repo, "defects", "--review", REPORT) == 0
    assert not any(
        d["question"] == "approval: approve the code by the accept trial"
        for d in read(repo)["decisions"]
    )
    assert workflow_rules.derive_next(read(repo)) == "resolve (accept)"


def test_explicit_end_requires_overall_result_and_acknowledgements(repo: Path) -> None:
    _start(repo)
    assert _open(repo, "first-result") == 0
    assert (
        _answer(
            repo,
            "not tried",
            "I did not try this part because the paid run was declined.",
        )
        == 1
    )
    assert (
        _answer(
            repo,
            "not tried",
            "I did not try this part because the paid run was declined.",
            "--reason",
            "The local service is unavailable",
        )
        == 0
    )
    assert _open(repo, "second-result") == 0
    assert (
        _answer(repo, "ended by the operator", "I end the trial before this part.") == 0
    )
    assert _finish(repo, "accepted", "--review", REPORT) == 1
    # The next two refused steps each lack one input of the step that succeeds:
    # first the operator words, then the acknowledgement of the untried part.
    assert (
        _finish(
            repo, "accepted", "--review", REPORT, "--end-trial", "--acknowledge-untried"
        )
        == 1
    )
    words = "I end the trial and accept overall, acknowledging the untried parts."
    assert (
        _finish(
            repo,
            "accepted",
            "--review",
            REPORT,
            "--end-trial",
            "--operator-words",
            words,
        )
        == 1
    )
    assert (
        _finish(
            repo,
            "accepted",
            "--review",
            REPORT,
            "--end-trial",
            "--operator-words",
            words,
            "--acknowledge-untried",
        )
        == 0
    )
    parsed = read(repo)
    end_id = parsed["history"][-1]["trial_end"]
    assert (
        next(d for d in parsed["decisions"] if d["id"] == end_id)["decision"] == words
    )


def test_explicit_acceptance_retains_findings_and_the_resolution_requirement(
    repo: Path,
) -> None:
    """An ended trial with a defects answer and a finding is accepted only when
    the operator also acknowledges the defects; the finding stays and needs a
    resolve before close."""
    _start(repo, TWO_PARTS + _FIXED_FINDING)
    assert _open(repo, "first-result") == 0
    assert (
        _answer(repo, "defects", "I found defects in this part; the output is missing.")
        == 0
    )
    assert _open(repo, "second-result") == 0
    assert (
        _answer(
            repo, "ended by the operator", "I end the trial before the second part."
        )
        == 0
    )
    args = (
        "--review",
        REPORT,
        "--end-trial",
        "--operator-words",
        "I end and accept overall despite the untried part and the unresolved defect.",
        "--acknowledge-untried",
    )
    assert _finish(repo, "accepted", *args) == 1
    assert _finish(repo, "accepted", *args, "--acknowledge-defects") == 0
    assert read(repo)["history"][-1]["findings"] == ["F1"]
    assert workflow_rules.derive_next_stage(read(repo)).stage == "resolve"
    assert lifecycle.crossing_problems(read(repo), "close")


def test_report_only_and_historical_waits_cannot_complete_a_new_trial(
    repo: Path,
) -> None:
    _start(repo)
    assert _finish(repo, "accepted", "--review", REPORT, "--operator-words", WORDS) == 1
    assert _finish(repo, "defects", "--review", REPORT) == 1
    assert _open(repo, "second-result") == 1
    assert _open(repo, "first-result") == 0
    before = (repo / "docs/features/demo/adlc.yml").read_bytes()
    assert run(repo, "begin", "accept", "demo", *AUDIT_ARGUMENTS) == 1
    assert (repo / "docs/features/demo/adlc.yml").read_bytes() == before
    assert rows(repo, "human-wait")[-1]["ended"] is None
    assert _answer(repo) == 0
    assert _open(repo, "second-result") == 0


@pytest.fixture
def tree_repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "one.py").write_text("one = 1\n")
    (tmp_path / "two.py").write_text("two = 2\n")
    (tmp_path / "docs/features/demo").mkdir(parents=True)
    (tmp_path / REPORT).write_text(
        TWO_PARTS.replace("| * |", "| one.py |", 1).replace("| * |", "| two.py |", 1)
    )
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Trial",
            "-c",
            "user.email=trial@example.test",
            "commit",
            "-qm",
            "trial",
        ],
        cwd=tmp_path,
        check=True,
    )
    return tmp_path


def _record() -> dict[str, Any]:
    return {"slug": "demo", "execution": [], "history": [], "decisions": []}


def _bound(
    record: dict[str, Any], trial: dict[str, Any], part: str, seq: int
) -> dict[str, Any]:
    binding = {"part": part, "revision": trial["revision"]}
    record["execution"].append(
        {
            "seq": seq,
            "kind": "human-wait",
            "reason": "acceptance",
            "started": "2026-10-24T12:00:00Z",
            "ended": "2026-10-24T12:01:00Z",
            "acceptance": binding,
        }
    )
    answer = {
        "id": f"D{seq}",
        "at": "2026-10-24T12:01:00Z",
        "stage": "accept",
        "decided_by": "user",
        "class": "product",
        "decision": WORDS,
        "acceptance": {**binding, "wait": seq, "disposition": "accepted"},
    }
    record["decisions"].append(answer)
    return answer


def test_remediation_keeps_the_original_dependency_list(tree_repo: Path) -> None:
    record = _record()
    first_run = {"seq": 1}
    old = acceptance.prepare(tree_repo, record, first_run, REPORT)
    original = _bound(record, old, "first-result", 2)
    _bound(record, old, "second-result", 3)
    record["history"].append({"trial": old, "stage": "accept"})
    (tree_repo / "two.py").write_text("two = 20\n")
    replacement = {"seq": 4}
    reason = ("first-result=one.py and the first command output are unchanged",)
    report = (tree_repo / REPORT).read_text()
    _write(tree_repo, RERUN, report.replace("one.py", "two.py"))
    with pytest.raises(StateError):
        acceptance.prepare(tree_repo, record, replacement, RERUN, reason)
    assert "trial" not in replacement
    _write(tree_repo, RERUN, report)
    new = acceptance.prepare(tree_repo, record, replacement, RERUN, reason)
    assert new["revision"] != old["revision"]
    assert new["parts"][0]["retained"]["decision"] == original["id"]
    assert acceptance.next_part(record, new) == "second-result"
    with pytest.raises(StateError):
        acceptance.completion(record, new, "accepted", [])
    _bound(record, new, "second-result", 5)
    acceptance.completion(record, new, "accepted", [])


@pytest.mark.parametrize("change", ["shared", "promise"])
def test_retention_checks_promise_and_uncertain_coverage_and_survives_restart(
    feature_repo: Path, change: str
) -> None:
    _commit(feature_repo, **{"shared.py": "first = 1\nsecond = 2\n"})
    declarations = {
        "first-result": "shared.py",
        "second-result": "shared.py",
        "unknown-result": "*",
    }
    report = _rows(tuple(declarations))
    for part, dependencies in declarations.items():
        report = report.replace(
            f"Inspect {part} | * |", f"Inspect {part} | {dependencies} |"
        )
    _write(feature_repo, REPORT, report)
    record = _record()
    old = acceptance.prepare(feature_repo, record, {"seq": 1}, REPORT)
    original = {
        part: _bound(record, old, part, seq)
        for seq, part in enumerate(declarations, start=2)
    }
    original["second-result"]["decision"] = "The second result has the reported defect."
    original["second-result"]["acceptance"]["disposition"] = "defects"
    preserved = copy.deepcopy(original)
    record["history"].append({"trial": old, "stage": "accept"})
    blocked = "first-result" if change == "promise" else "unknown-result"
    request = (f"{blocked}=The promise and the feature files are unchanged",)
    _write(feature_repo, FEATURE_RERUN, report)
    control = acceptance.prepare(
        feature_repo, record, {"seq": 5}, FEATURE_RERUN, request
    )
    assert any(p["id"] == blocked and p.get("retained") for p in control["parts"])
    if change == "promise":
        report = report.replace(
            "promise of first-result", "changed promise of first-result"
        )
    else:
        (feature_repo / "shared.py").write_text("first = 3\nsecond = 2\n")
    _write(feature_repo, FEATURE_RERUN, report)
    new_run = {"seq": 5}
    with pytest.raises(StateError):
        acceptance.prepare(feature_repo, record, new_run, FEATURE_RERUN, request)
    assert "trial" not in new_run
    retain = ("second-result=The second value is still 2 and its defect remains.",)
    reopened = {"first-result", blocked}
    if change == "promise":
        retain += ("unknown-result=The feature files and this promise match.",)
    new = acceptance.prepare(feature_repo, record, new_run, FEATURE_RERUN, retain)
    record["execution"].append({**new_run, "kind": "abandoned", "stage": "accept"})
    restarted = acceptance.prepare(feature_repo, record, {"seq": 6}, FEATURE_RERUN)
    assert restarted["parts"][1]["retained"] == new["parts"][1]["retained"]
    assert acceptance.next_part(record, restarted) == "first-result"
    with pytest.raises(StateError):
        acceptance.completion(record, restarted, "accepted", [])
    for seq, part in enumerate(declarations, start=7):
        if part in reopened:
            _bound(record, restarted, part, seq)
    checked = {
        d["acceptance"]["part"]: d for d in acceptance.answers(record, restarted)
    }
    assert not acceptance.next_part(record, restarted)
    for part in declarations:
        assert original[part] == preserved[part]
        if part not in reopened:
            assert checked[part] == preserved[part]
        else:
            assert checked[part]["acceptance"]["revision"] == restarted["revision"]


def test_a_bounded_declaration_after_repair_cannot_supply_earlier_proof(
    feature_repo: Path,
) -> None:
    _write(feature_repo, REPORT, _rows(("first-result", "second-result")))
    record = _record()
    old = acceptance.prepare(feature_repo, record, {"seq": 1}, REPORT)
    _bound(record, old, "first-result", 2)
    record["history"].append({"trial": old, "stage": "accept"})
    (feature_repo / "shared.py").write_text("repaired = True\n")
    _write(
        feature_repo,
        FEATURE_RERUN,
        _rows(("first-result", "second-result")).replace("| * |", "| shared.py |", 1),
    )
    with pytest.raises(StateError):
        acceptance.prepare(
            feature_repo,
            record,
            {"seq": 3},
            FEATURE_RERUN,
            ("first-result=The new list is bounded",),
        )
    assert old["parts"][0]["dependencies"] == {}


@pytest.mark.parametrize("change", ["implementation", "evidence"])
def test_restarted_trial_reopens_answers_when_the_revision_changes(
    tree_repo: Path, change: str
) -> None:
    record = _record()
    first_run = {"seq": 1}
    old = acceptance.prepare(tree_repo, record, first_run, REPORT)
    _bound(record, old, "first-result", 2)
    record["execution"].append({**first_run, "kind": "abandoned", "stage": "accept"})
    if change == "implementation":
        (tree_repo / "one.py").write_text("one = 10\n")
    else:
        path = tree_repo / REPORT
        path.write_text(
            path.read_text().replace(
                "The command showed the result", "A changed result"
            )
        )
    new = acceptance.prepare(tree_repo, record, {"seq": 3}, REPORT)
    assert new["revision"] != old["revision"]
    assert acceptance.next_part(record, new) == "first-result"


@pytest.mark.parametrize(
    "disposition", ["defects", "not tried", "ended by the operator"]
)
def test_unchanged_retained_verdict_keeps_its_original_disposition(
    tree_repo: Path, disposition: str
) -> None:
    record = _record()
    old = acceptance.prepare(tree_repo, record, {"seq": 1}, REPORT)
    original = _bound(record, old, "first-result", 2)
    original["acceptance"]["disposition"] = disposition
    if disposition == "not tried":
        original["acceptance"]["reason"] = "Paid run declined"
    record["history"].append({"seq": 3, "trial": old, "stage": "accept"})
    (tree_repo / "two.py").write_text("two = 3\n")
    new = acceptance.prepare(
        tree_repo,
        record,
        {"seq": 4},
        REPORT,
        ("first-result=one.py and its trial evidence are unchanged",),
    )
    _bound(record, new, "second-result", 5)
    assert (
        acceptance.answers(record, new)[0]["acceptance"]["disposition"] == disposition
    )
    with pytest.raises(StateError):
        acceptance.completion(record, new, "accepted", [])


def _real_tree(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hash the fixture's real files: an empty base commit gives `read-tree
    HEAD` a tree, and every later file is an uncommitted change the hash
    includes.

    A real checkout ignores the record locks (`.adlc-locks/`), whose writer
    note holds the instant of each save; this fixture has no `.gitignore`, so
    without the exclusion two saves in different seconds changed the hashed
    tree and failed the test by timing alone."""
    exclude = root / ".git/info/exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a", encoding="utf-8") as stream:
        stream.write(".adlc-locks/\n")
    subprocess.run(
        ["git", "commit", "-q", "--allow-empty", "-m", "base"], cwd=root, check=True
    )
    monkeypatch.setattr(affected, "tree_hash", _REAL_TREE_HASH)


def _accepted_with_a_deferred_finding(root: Path) -> None:
    """An explicitly ended, accepted trial that filed a finding, then an open
    resolve cycle whose only decision defers that finding."""
    _start(root, TWO_PARTS + _FIXED_FINDING)
    _both(root)
    assert (
        _finish(
            root,
            "accepted",
            "--review",
            REPORT,
            "--end-trial",
            "--operator-words",
            "I end the trial and accept overall despite the unresolved defect.",
            "--acknowledge-defects",
        )
        == 0
    )
    assert workflow_rules.derive_next(read(root)) == "resolve (accept)"
    assert run(root, "begin", "resolve", "demo", *AUDIT_ARGUMENTS) == 0
    report = root / REPORT
    report.write_text(
        report.read_text().replace(
            "| F1 | fix now | default |", "| F1 | defer to a follow-up issue | user |"
        )
    )


def test_a_pass_that_changes_the_tree_requires_a_new_accept(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _real_tree(repo, monkeypatch)
    _accepted_with_a_deferred_finding(repo)
    _write(repo, "app.py", "repaired = True\n")
    assert _resolve_pass(repo, REPORT) == 0
    parsed = read(repo)
    entry = parsed["history"][-1]
    assert acceptance.HASH.fullmatch(entry["resolution"][-1]["tree"])
    assert entry["resolution"][-1]["tree"] != entry["trial"]["implementation"]["tree"]
    assert workflow_rules.derive_next_stage(parsed).stage == "accept"
    assert lifecycle.crossing_problems(parsed, "close")


def test_a_pass_without_or_with_unknown_tree_counts_as_code_work(repo: Path) -> None:
    _accepted_with_a_deferred_finding(repo)
    assert _resolve_pass(repo, REPORT) == 0
    parsed = read(repo)
    deferral = parsed["history"][-1]["resolution"][-1]
    assert workflow_rules.acceptance_satisfied(parsed)
    del deferral["tree"]
    assert workflow_rules.derive_next_stage(parsed).stage == "accept"
    deferral["tree"] = "unknown"
    assert workflow_rules.derive_next_stage(parsed).stage == "accept"
    deferral["outcome"] = "record"
    assert workflow_rules.acceptance_satisfied(parsed)


RERUN = "docs/features/demo/accept-2.md"
RETAIN_BOTH = (
    "--retain-part",
    "first-result=The first row and the implementation tree are unchanged",
    "--retain-part",
    "second-result=The second row and the implementation tree are unchanged",
)
END_WORDS = "I end the trial and accept overall, acknowledging the untried part and the open defect."


def _freeze(root: Path, report: str, *extra: str) -> int:
    """`wait open` for an acceptance trial without `--part`."""
    return run(
        root,
        "wait",
        "open",
        "demo",
        "--kind",
        "human-wait",
        "--reason",
        "acceptance",
        "--trial-report",
        report,
        *extra,
    )


def _record_bytes(root: Path) -> bytes:
    return (root / "docs/features/demo/adlc.yml").read_bytes()


def test_shared_file_edit_keeps_only_explicitly_retained_answers(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repair to the email left both screens unchanged in the same file."""
    _real_tree(repo, monkeypatch)
    source = (
        "def email(): return 'Subject', 'Body'\n"
        "def report(rows): return [n for n in rows if n > 0]\n"
        "def offer(): return 'Buy', 'Request'\n"
    )
    _write(repo, "shared.py", source)
    report = _rows(("email", "report", "offer")).replace("| * |", "| shared.py |")
    _start(repo, report.replace("accepted.", "defects.") + _FIXED_FINDING)
    assert _open(repo, "email") == 0
    assert _answer(repo, "defects", "Please rewrite the subject and body.") == 0
    for part in ("report", "offer"):
        assert _open(repo, part) == 0
        assert _answer(repo) == 0
    assert _finish(repo, "defects", "--review", REPORT) == 0
    original = read(repo)
    first = original["history"][-1]["trial"]
    answers = acceptance.answers(original, first)

    approve_owed(repo)
    assert run(repo, "begin", "resolve", "demo", *AUDIT_ARGUMENTS) == 0
    revised = source.replace("'Subject', 'Body'", "'Notice', 'View the report'")
    _write(repo, "shared.py", revised)
    assert _resolve_pass(repo, REPORT) == 0
    _write(repo, RERUN, report)
    approve_owed(repo)
    assert run(repo, "begin", "accept", "demo", *AUDIT_ARGUMENTS) == 0
    reasons = (
        "Only email text changed. The same positive rows pass the report filter.",
        "The offer does not read email text. Both actions still match.",
    )
    retain = (
        "--retain-part",
        f"report={reasons[0]}",
        "--retain-part",
        f"offer={reasons[1]}",
    )
    assert _open(repo, "email", "--trial-report", RERUN, *retain) == 0
    assert _answer(repo) == 0
    assert _finish(repo, "accepted", "--review", RERUN) == 0
    saved = read(repo)
    second = saved["history"][-1]["trial"]
    assert not acceptance.record_problems(saved)
    assert saved["history"][-2]["trial"] == first
    checked = acceptance.answers(saved, second)
    assert checked[0]["acceptance"]["revision"] == second["revision"]
    assert checked[1:] == answers[1:]
    for old, new, reason in zip(
        first["parts"][1:], second["parts"][1:], reasons, strict=True
    ):
        assert new["dependencies"]["shared.py"] != old["dependencies"]["shared.py"]
        assert new["retained"]["reason"] == reason

    # The same sample rows can still appear after a filter change. The Lead
    # requests retention for the other two parts and presents the report.
    _write(repo, "shared.py", revised.replace("n > 0", "n >= 0"))
    trial = acceptance.prepare(
        repo,
        saved,
        {"seq": saved["history"][-1]["seq"] + 1},
        RERUN,
        (
            "email=The filter does not affect the notice text.",
            "offer=Neither offer action depends on the filter.",
        ),
    )
    assert acceptance.next_part(saved, trial) == "report"
    assert trial["parts"][2]["retained"]["decision"] == answers[2]["id"]


def _ended_trial_then_rerun(root: Path, rerun_report: str) -> None:
    """An accepted trial the operator ended explicitly, with its first part
    not tried and one finding; a resolve pass that defers the finding; then
    a rerun accept whose report keeps both Trial rows unchanged."""
    _start(root, TWO_PARTS + _FIXED_FINDING)
    assert _open(root, "first-result") == 0
    assert (
        _answer(
            root,
            "not tried",
            "I did not try this part because the paid run was declined.",
            "--reason",
            "Paid run declined",
        )
        == 0
    )
    assert _open(root, "second-result") == 0
    assert _answer(root) == 0
    assert (
        _finish(
            root,
            "accepted",
            "--review",
            REPORT,
            "--end-trial",
            "--operator-words",
            END_WORDS,
            "--acknowledge-untried",
            "--acknowledge-defects",
        )
        == 0
    )
    assert run(root, "begin", "resolve", "demo", *AUDIT_ARGUMENTS) == 0
    report = root / REPORT
    report.write_text(
        report.read_text().replace(
            "| F1 | fix now | default |", "| F1 | defer to a follow-up issue | user |"
        )
    )
    assert _resolve_pass(root, REPORT) == 0
    _write(root, RERUN, rerun_report)
    approve_owed(root)
    assert run(root, "begin", "accept", "demo", *AUDIT_ARGUMENTS) == 0


def test_a_retained_end_with_a_new_finding_requires_a_new_operator_end(
    repo: Path,
) -> None:
    _ended_trial_then_rerun(repo, TWO_PARTS + _FIXED_FINDING.replace("F1", "F2"))
    assert _freeze(repo, RERUN, *RETAIN_BOTH) == 0
    before = _record_bytes(repo)
    assert _finish(repo, "accepted", "--review", RERUN) == 1
    assert _record_bytes(repo) == before


def test_a_retained_end_needs_the_same_earlier_answers(repo: Path) -> None:
    _ended_trial_then_rerun(repo, TWO_PARTS)
    assert _freeze(repo, RERUN, *RETAIN_BOTH) == 0
    assert _finish(repo, "accepted", "--review", RERUN) == 0
    third_report = "docs/features/demo/accept-3.md"
    _write(repo, third_report, TWO_PARTS)
    approve_owed(repo)
    assert run(repo, "begin", "accept", "demo", *AUDIT_ARGUMENTS) == 0
    assert _freeze(repo, third_report, *RETAIN_BOTH[:2]) == 1
    assert (
        _open(repo, "second-result", "--trial-report", third_report, *RETAIN_BOTH[:2])
        == 0
    )
    assert _answer(repo) == 0
    before = _record_bytes(repo)
    assert _finish(repo, "accepted", "--review", third_report) == 1
    assert _record_bytes(repo) == before


# --- An answered part keeps its answer against the feature's own changes ---

FEATURE_RERUN = "docs/features/demo/accept-2.md"
NINE = tuple(f"part-{n}" for n in range(1, 10))


def _rows(parts: tuple[str, ...], evidence: str = "The worker saw it") -> str:
    lines = "".join(
        f"| {part} | The promise of {part} | {evidence} of {part} | "
        f"Inspect {part} | * |\n"
        for part in parts
    )
    return (
        "# accept\n\n## Trial\n\n"
        "| Part | What the feature promises | What the worker did and saw | "
        "What the operator inspects | Dependencies |\n| --- | --- | --- | --- | --- |\n"
        f"{lines}\n## Verdict\n\naccepted.\n"
    )


def _git(root: Path, *arguments: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Trial",
            "-c",
            "user.email=trial@example.test",
            *arguments,
        ],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _commit(root: Path, **files: str) -> None:
    for name, text in files.items():
        path = root / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")


def _merge_main(root: Path, **files: str) -> None:
    """Commit on the default branch, move its remote ref, merge it in.

    Uncommitted work waits in the throwaway repository's stash meanwhile and
    comes back after the merge, so a trial frozen on it stays as it was.
    """
    dirty = subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True
    ).stdout.strip()
    if dirty:
        _git(root, "stash", "push", "-q", "--include-untracked")
    _git(root, "switch", "-q", "main")
    _commit(root, **files)
    _git(root, "update-ref", "refs/remotes/origin/main", "main")
    _git(root, "switch", "-q", "demo")
    _git(root, "merge", "-q", "--no-edit", "main")
    if dirty:
        _git(root, "stash", "pop", "-q")


@pytest.fixture
def feature_repo(tmp_path: Path) -> Path:
    """A default branch and a feature branch that changed `shared.py`."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _commit(
        tmp_path,
        shared_py="first = 1\nmiddle = 0\nmiddle2 = 0\nmiddle3 = 0\nlast = 1\n",
        main_py="main = 1\n",
        docs__features__demo__notes_md="notes\n",
    )
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", "main")
    _git(
        tmp_path, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"
    )
    _git(tmp_path, "switch", "-q", "-c", "demo")
    _commit(
        tmp_path,
        shared_py="first = 2\nmiddle = 0\nmiddle2 = 0\nmiddle3 = 0\nlast = 1\n",
    )
    (tmp_path / REPORT).write_text(_rows(NINE))
    return tmp_path


def _answered_nine(root: Path) -> dict[str, Any]:
    record = _record()
    old = acceptance.prepare(root, record, {"seq": 1}, REPORT)
    for number, part in enumerate(NINE, start=2):
        _bound(record, old, part, number)
    record["history"].append({"trial": old, "stage": "accept"})
    return record


def _rerun(
    root: Path, record: dict[str, Any], text: str | None = None
) -> dict[str, Any]:
    """Prepare the next trial, retaining every part; refused when one cannot stay."""
    (root / FEATURE_RERUN).write_text(text or _rows(NINE))
    return acceptance.prepare(
        root,
        record,
        {"seq": 20},
        FEATURE_RERUN,
        tuple(
            f"{part}=The promise and the feature files are unchanged" for part in NINE
        ),
    )


@pytest.mark.parametrize("path", ["shared_py", "added_py"])
def test_a_new_feature_change_to_any_feature_path_reopens_the_parts(
    feature_repo: Path, path: str
) -> None:
    """`shared.py` was changed by the feature before; `added.py` was not."""
    record = _answered_nine(feature_repo)
    _rerun(feature_repo, record)
    text = (
        "first = 3\nmiddle = 0\nmiddle2 = 0\nmiddle3 = 0\nlast = 1\n"
        if path == "shared_py"
        else "added = 1\n"
    )
    _commit(feature_repo, **{path: text})
    with pytest.raises(StateError):
        _rerun(feature_repo, record)
    trial = acceptance.prepare(feature_repo, record, {"seq": 21}, FEATURE_RERUN)
    assert acceptance.next_part(record, trial) == "part-1"


def test_a_merge_that_changes_a_feature_path_reopens_the_parts(
    feature_repo: Path,
) -> None:
    record = _answered_nine(feature_repo)
    _rerun(feature_repo, record)
    _merge_main(
        feature_repo,
        shared_py="first = 1\nmiddle = 0\nmiddle2 = 0\nmiddle3 = 0\nlast = 9\n",
    )
    with pytest.raises(StateError):
        _rerun(feature_repo, record)


def _listed_check(listed: bool) -> str:
    """Settings with one check; `listed` adds two files that no test reads."""
    return yaml.safe_dump({"version": 1, "checks": {"commands": [dict(
        name="browser", command=["true"], scope="final",
        paths=["shared_py", *(["boot.sh"] if listed else [])],
        invalidate_on=["runtime.txt"] if listed else [],
    )]}})


@pytest.mark.parametrize("listed", [False, True])
def test_ad707_target_settings_change_keeps_the_answers(
    feature_repo: Path, listed: bool
) -> None:
    """AD-707: a clean target merge that changed a check's inputs lost the whole-feature answers."""
    _merge_main(feature_repo, **{
        ".adlc__config.yml": _listed_check(listed),
        ".adlc__test-map.yml": "version: 1\nreverse_map:\n  boot.sh: []\n  runtime.txt: []\n",
        "boot.sh": "echo one\n", "runtime.txt": "3.13\n",
    })
    _commit(feature_repo, **{"boot.sh": "echo two\n"})
    record = _answered_nine(feature_repo)
    _merge_main(feature_repo, **{".adlc__config.yml": _listed_check(not listed)})
    trial = _rerun(feature_repo, record)
    assert all(part.get("retained") for part in trial["parts"])
    _commit(feature_repo, shared_py="first = 3\nmiddle = 0\nmiddle2 = 0\nmiddle3 = 0\nlast = 1\n")
    run, before = {"seq": 21}, copy.deepcopy(record)
    with pytest.raises(StateError):
        acceptance.prepare(
            feature_repo, record, run, FEATURE_RERUN,
            tuple(f"{part}=The promise and the feature files are unchanged" for part in NINE),
        )
    assert "trial" not in run and record == before


def test_an_uncommitted_change_to_a_feature_path_reopens_the_parts(
    feature_repo: Path,
) -> None:
    record = _answered_nine(feature_repo)
    _rerun(feature_repo, record)
    (feature_repo / "shared_py").write_text("first = 7\n")
    with pytest.raises(StateError):
        _rerun(feature_repo, record)


DIRTY_SHARED = "first = 99\nmiddle = 0\nmiddle2 = 0\nmiddle3 = 0\nlast = 1\n"


def _dirty(root: Path, kind: str) -> None:
    """Leave the feature file uncommitted: changed from HEAD, or untracked."""
    if kind == "changed":
        (root / "shared_py").write_text(DIRTY_SHARED)
    else:
        (root / "added_py").write_text("added = 1\n")


def _clean(root: Path, kind: str) -> None:
    if kind == "changed":
        _git(root, "checkout", "--", "shared_py")
    else:
        (root / "added_py").unlink()


@pytest.mark.parametrize("kind", ["changed", "untracked"])
def test_a_frozen_uncommitted_change_that_goes_back_to_head_reopens_the_parts(
    feature_repo: Path, kind: str
) -> None:
    _dirty(feature_repo, kind)
    record = _answered_nine(feature_repo)
    _rerun(feature_repo, record)
    _clean(feature_repo, kind)
    with pytest.raises(StateError):
        _rerun(feature_repo, record)


def test_a_missing_saved_tree_keeps_no_answer(feature_repo: Path) -> None:
    record = _answered_nine(feature_repo)
    _merge_main(feature_repo, main_py="main = 2\n")
    _rerun(feature_repo, record)
    record["history"][0]["trial"]["implementation"]["tree"] = "1" * 40
    with pytest.raises(StateError):
        _rerun(feature_repo, record)


def test_an_earlier_report_changed_after_its_freeze_keeps_no_answer(
    feature_repo: Path,
) -> None:
    record = _answered_nine(feature_repo)
    _merge_main(feature_repo, main_py="main = 2\n")
    _rerun(feature_repo, record, _rows(NINE, evidence="Reworded"))
    (feature_repo / REPORT).write_text(_rows(NINE, evidence="Edited afterwards"))
    with pytest.raises(StateError):
        _rerun(feature_repo, record, _rows(NINE, evidence="Reworded"))
