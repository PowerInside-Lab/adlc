"""The document checks of `adlc.documents` that real features ran into.

Each test names the issue or the feature record where the check failed: a
reopened workspace that could not plan its second cycle, a plan that called an
existing test module new so that a whole-file write removed its tests, and the
review report forms that the notes of named features show were refused.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from adlc import documents, lifecycle, workflow_rules

# --- plans and phase identity ----------------------------------------------------

_PHASE_BODY = "\n".join(f"{section}\n\nText.\n" for section in documents.PHASE_SECTIONS)


def _plan(*phases: str) -> str:
    return "# Plan\n\n" + "\n".join(
        f"## {phase} — Title\n\n{_PHASE_BODY}" for phase in phases
    )


def _write_plan(root: Path, *phases: str) -> str:
    path = root / "docs" / "features" / "demo"
    path.mkdir(parents=True, exist_ok=True)
    (path / "plan.md").write_text(_plan(*phases), encoding="utf-8")
    return "docs/features/demo/plan.md"


def _state(root: Path, **overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "schema": 4,
        "slug": "demo",
        "documents": {"plan": "docs/features/demo/plan.md"},
        "history": [],
        "execution": [],
    }
    state.update(overrides)
    return state


def test_a_reopened_records_new_plan_replaces_the_closed_cycles_bindings(
    tmp_path: Path,
) -> None:
    """adlc-model-and-effort-tuning D56: the first re-specified workspace could
    not plan its second cycle: the
    settled inventory had to equal the new plan's headings, and the closed
    cycle's history links had to resolve there, so every shape of a
    second-cycle plan was refused. A close audits its own cycle's obligations,
    so only the rows past it bind the current plan document."""
    _write_plan(tmp_path, "ph1-new-direction")
    state = _state(
        tmp_path,
        phases=[{"id": "ph1-old-thing", "status": "required"}],
        history=[
            {"seq": 4, "stage": "implement", "phases": ["ph1-old-thing"]},
            {"seq": 6, "stage": "close"},
            {"seq": 7, "stage": "specification"},
        ],
        execution=[{"seq": 3, "kind": "phase", "phase": "ph1-old-thing"}],
    )
    assert lifecycle.settled_inventory(state)
    assert documents.inventory_plan_problems(tmp_path, state) == []
    assert documents.phase_map_problems(tmp_path, state) == []


# --- the phase file lists --------------------------------------------------------

_FILE_LIST_PLAN = """# Plan

## ph1-guide-pages — Sub-pages

Estimate: 10 min

### Scope

`Page.references` holds the sub-pages, a `PageReference` names its parent,
and `render_page` raises `ValueError` for an unknown name; `Existing` stays.

### Files

- New: `src/app.py`, `./src/fresh.py`,
  `tests/test_app.py`
- Edited: `src/pages.py` — `ReferencePage`, `Page.references`; `Makefile`.

### Tests

- New: `src/other.py`, outside the Files, is not a file list.
"""


def test_the_plan_file_check_refuses_a_tracked_new_file(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """LT-151: a plan called a test module with ten tests new, the whole-file
    write removed them, and the next verification run passed, because a
    removed test cannot fail."""
    clone_repository(git_template, tmp_path)
    for name, text in {
        "src/app.py": "class Existing:\n    pass\n",
        "tests/test_app.py": "def test_one():\n    pass\n",
        "src/other.py": "",
        "src/pages.py": "class Page:\n    pass\n",
        "Makefile": "",
    }.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    plan = "docs/features/demo/plan.md"
    (tmp_path / plan).parent.mkdir(parents=True)
    (tmp_path / plan).write_text(_FILE_LIST_PLAN, encoding="utf-8")
    assert not documents.plan_file_check(tmp_path, plan, ()).refused

    subprocess.run(["git", "add", "src", "tests", "Makefile"], cwd=tmp_path, check=True)

    assert documents.plan_file_check(tmp_path, plan, ()).refused
    assert (tmp_path / plan).read_text(encoding="utf-8") == _FILE_LIST_PLAN


# --- the 22 forms that the notes name -------------------------------------------

_REVIEW = """# code-review — demo

## Verdict

**Approve.**

## Simplicity result

Result: fail

- One-implementation abstractions: K1.
- Redundancy: none.

## Findings

### F1 — Blocking — the writer skips its validator

Body.

- Proposed decision: fix now.

### S1 — act — the token is logged in full

- Attacker: anyone.
- Impact: data.
- Action: act.
- Proposed decision: fix now.

Body.

### K1 — Medium — the registry has one implementation

Body.

- Proposed decision: fix now.
"""


def _closure_record(root: Path) -> dict[str, Any]:
    """A record whose plan review found F1, and the report that found it."""
    (root / "prior.md").write_text(
        "## Findings\n\n"
        "### F1 — High — omitted result\n\n- Proposed decision: fix now\n\n"
        "## Confirmed finding decisions\n\n| Finding | Decision | Decided by |\n"
        "| --- | --- | --- |\n| F1 | fix now | default |\n"
    )
    return {
        "workflow": {"reviews": "reviewed", "stops": "no-stops"},
        "history": [
            {
                "seq": 1,
                "stage": "plan-review",
                "review": "prior.md",
                "findings": ["F1"],
                "phases": ["ph1-part"],
                "resolution": [{"seq": 2, "outcome": "revised"}],
            }
        ],
    }


_CLOSURE_REPORT = """## Review context

Object: plan

| Scope | Round | Examination |
| --- | --- | --- |
| plan | 2 | returning |

New requirements: none
Prior reports: prior.md
Resolve references: 2
Affected older closures: none

## Earlier finding checks

| Finding | Report | Decision | Result | Evidence | Blocks | Scope |
| --- | --- | --- | --- | --- | --- | --- |
| F1 | prior.md | fix now | verified-fix | plan.md:7 current algorithm | no | plan |

## Findings

## Author fixes

None.

## Verdict

approve

## Simplicity result

Result: pass
"""

_DECIDED_BY_FORMS = {
    "project-reporting-time-zone@2026-10-11": "user (D18)",
    "project-reporting-time-zone@2026-10-12": "user (D18, D19)",
    "squash-alembic-migrations@2026-10-11": "user; D7",
    "sign-up-draft-preview-page@2026-10-21-a": "user (D16)",
    "sign-up-draft-preview-page@2026-10-21-b": "user, D17",
    "tool-call-log-and-onboarding-measurement@2026-10-21-a": "user plus D32",
    "tool-call-log-and-onboarding-measurement@2026-10-21-b": "`user` (D31)",
    "trial-framing-and-activation-after-payment@2026-10-21": "**user** (D5)",
    "setup-proposal-brand-names@2026-10-23": "user — D9",
    "web-application-foundation-and-sign-in@2026-10-24": "user (D12).",
    "web-application-foundation-and-sign-in@2026-10-25": "User (D13)",
    "one-name-for-the-ai-assistant@2026-11-05": "user, confirmed at resolve",
    "account-team-members@2026-11-06": "user D14",
}


def _decisions_review(finding_cell: str = "F1", decider: str = "user") -> str:
    return (
        "## Findings\n\n"
        "### F1 — High — x\n\n- Scope revision: none.\n- Proposed decision: fix now.\n\n"
        "## Confirmed finding decisions\n\n| Finding | Decision | Decided by |\n"
        f"| --- | --- | --- |\n| {finding_cell} | fix now | {decider} |\n"
    )


def _resolution(tmp_path: Path, text: str) -> list[str]:
    (tmp_path / "r.md").write_text(text, encoding="utf-8")
    return documents.resolution_problems(tmp_path, "r.md", ["F1"])


@pytest.mark.parametrize("decider", _DECIDED_BY_FORMS.values(), ids=_DECIDED_BY_FORMS)
def test_a_report_in_a_form_that_a_note_names_is_recorded_decided_by_cell(
    tmp_path: Path, decider: str
) -> None:
    text = _decisions_review(decider=decider)
    assert _resolution(tmp_path, text) == []
    rows = documents.finding_decision_rows(text.split(documents.CONFIRMED_HEADING)[1])
    assert rows["F1"].decided_by == "user"


def test_a_report_in_a_form_that_a_note_names_is_recorded_finding_cell(
    tmp_path: Path,
) -> None:
    """adlc-rigid-constraint-audit, 2026-10-29: the cell holds the id and its title."""
    assert _resolution(tmp_path, _decisions_review(finding_cell="F1 — the title")) == []


@pytest.mark.parametrize("decider", ["agent", "**Agent** (D9)"])
def test_report_agent_attribution_has_only_default_authority(tmp_path: Path, decider: str) -> None:
    """Keep-list 2: the input alias never becomes a third stored decider."""
    text = _decisions_review(decider=decider)
    assert _resolution(tmp_path, text) == []
    row = documents.finding_decision_rows(text.split(documents.CONFIRMED_HEADING)[1])["F1"]
    assert row.decided_by == "default"
    assert row.decider_cell == decider


@pytest.mark.parametrize(
    "class_line",
    [
        "Class: engineering-structural, because it adds a make target.",
        "Class: engineering-structural; the change adds a command",
        "Class: `product` (D3)",
        "Class: **product** — the rule changes",
    ],
    ids=(
        "adlc-delivery-selection-never-defers-by-size@2026-10-27",
        "adlc-hung-test-run-ends-and-lock-wait-names-holder@2026-10-27",
        "adlc-operator-decision-closes-finding@2026-10-29",
        "adlc-regenerate-stale-timeline@2026-10-29",
    ),
)
def test_a_report_in_a_form_that_a_note_names_is_recorded_class_line(
    class_line: str,
) -> None:
    text = _REVIEW.replace(
        "### F1 — Blocking — the writer skips its validator\n\nBody.\n",
        f"### F1 — Blocking — the writer skips its validator\n\n- {class_line}\n"
        "- Scope revision: none.\n",
    )
    findings = documents.read_findings(text)
    assert findings[0].klass in documents.STATED_CLASSES
    assert documents.finding_problems(findings, {"F": 0, "S": 0, "K": 0}) == []


@pytest.mark.parametrize("evidence", [
    "Probe records ``Overview dark | `/overview` `` instead of ``| Overview dark | `/overview` | pass 4/5 |``.",
    "Probe omits the ``| API | `/api/report` | 200 |`` row under `### Verification`.",
])
def test_earlier_check_keeps_quoted_table_rows_in_evidence(evidence: str) -> None:
    """AD-708: quoting a table row reopened a verified finding at import."""
    report = _CLOSURE_REPORT.replace("plan.md:7 current algorithm", evidence)
    assert documents.closure_rows(report) == [
        ["F1", "prior.md", "fix now", "verified-fix", evidence, "no", "plan"]
    ]


def test_a_report_in_a_form_that_a_note_names_is_recorded_check_row(
    tmp_path: Path,
) -> None:
    """business-plan-change, 2026-11-12: copied cells and a reason after each value."""
    record = _closure_record(tmp_path)
    text = _CLOSURE_REPORT.replace(
        "| F1 | prior.md | fix now | verified-fix | plan.md:7 current algorithm | no | plan |",
        "| F1 | | | verified-fix, the plan now states it | plan.md:7 | no, nothing remains | |",
    )
    (tmp_path / "current.md").write_text(text)
    assert (
        documents.review_closure_problems(
            tmp_path, "current.md", record, "plan-review", (), "approve"
        )
        == []
    )


def test_a_report_in_a_form_that_a_note_names_is_recorded_finding_scope(
    tmp_path: Path,
) -> None:
    """emails-to-member-who-acts, 2026-11-09: the finding names no Scope in a review of one scope."""
    (tmp_path / "current.md").write_text(
        "## Findings\n\n### F1 — Medium — gap\n\n- Scope revision: none\n"
        "- Proposed decision: fix now.\n\n## Verdict\n\nship with fixes\n"
    )
    assert (
        documents.review_closure_problems(
            tmp_path,
            "current.md",
            {"history": []},
            "code-review",
            ("ph1-a",),
            "ship with fixes",
        )
        == []
    )


def test_a_report_in_a_form_that_a_note_names_is_recorded_without_a_verdict_section(
    tmp_path: Path,
) -> None:
    """web-application-foundation-and-sign-in, 2026-10-24: no `## Verdict` section."""
    (tmp_path / "current.md").write_text(
        "## Findings\n\n### F1 — Medium — gap\n\n- Scope revision: none\n"
        "- Proposed decision: fix now.\n"
    )
    assert (
        documents.review_closure_problems(
            tmp_path,
            "current.md",
            {"history": []},
            "plan-review",
            (),
            "approve with changes",
        )
        == []
    )


def test_a_report_in_a_form_that_a_note_names_is_recorded_without_a_findings_heading(
    tmp_path: Path,
) -> None:
    """adlc-route-unfinishable-findings, 2026-11-13: the findings follow no `## Findings` heading."""
    (tmp_path / "current.md").write_text(
        "## Verdict\n\napprove with changes\n\n### F1 — Medium — gap\n\n"
        "- Scope revision: none\n- Proposed decision: fix now.\n"
    )
    assert (
        documents.review_closure_problems(
            tmp_path,
            "current.md",
            {"history": []},
            "plan-review",
            (),
            "approve with changes",
        )
        == []
    )


def test_security_review_allows_nonblocking_remaining_defect_for_ordinary_findings(
    tmp_path: Path,
) -> None:
    """Keep-list item 7: a security review running right after an ordinary review
    records unresolved non-`act` findings as `remaining-defect` with `Blocks: no`,
    while security `act` findings and ordinary reviews still require `Blocks: yes`."""
    (tmp_path / "prior.md").write_text(
        "## Findings\n\n"
        "### S1 — Auth gap\n\n"
        "- Attacker: anyone\n"
        "- Impact: data\n"
        "- Action: act\n"
        "- Risk: High\n"
        "- Scope revision: none\n"
        "- Proposed decision: fix now.\n\n"
        "### F3 — High — Missing check\n\n"
        "- Scope revision: none\n"
        "- Proposed decision: fix now.\n\n"
        "## Verdict\n\nreject\n\n"
        "## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n",
        encoding="utf-8",
    )
    record = {
        "history": [
            {
                "seq": 1,
                "stage": "plan-review",
                "verdict": "reject",
                "review": "prior.md",
                "findings": ["S1", "F3"],
                "closure_findings": [],
            }
        ]
    }
    report = (
        "## Review context\n\nObject: plan\n\n"
        "## Earlier finding checks\n\n"
        "| Finding | Report | Decision | Result | Evidence | Blocks | Scope |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| S1 | prior.md | none | remaining-defect | still open | yes | plan |\n"
        "| F3 | prior.md | none | remaining-defect | still open | no | plan |\n\n"
        "## Verdict\n\nrework required\n\n"
        "## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n"
    )
    (tmp_path / "sec.md").write_text(report, encoding="utf-8")
    assert (
        documents.review_closure_problems(
            tmp_path, "sec.md", record, "plan-security-review", (), "rework required"
        )
        == []
    )
    assert documents.closure_findings(report) == ["S1", "F3"]
    # Control 1: an `act` security finding marked nonblocking still fails.
    (tmp_path / "sec-bad.md").write_text(
        report.replace("| yes | plan |", "| no | plan |"), encoding="utf-8"
    )
    assert documents.review_closure_problems(
        tmp_path, "sec-bad.md", record, "plan-security-review", (), "rework required"
    )
    # Control 2: an ordinary review still requires `Blocks: yes` for `remaining-defect`.
    (tmp_path / "ord-bad.md").write_text(
        report.replace("rework required", "reject"), encoding="utf-8"
    )
    assert documents.review_closure_problems(
        tmp_path, "ord-bad.md", record, "plan-review", (), "reject"
    )


def test_code_security_review_may_check_earlier_plan_security_findings(
    tmp_path: Path,
) -> None:
    """Keep-list item 7 (v0.2.21 incident): a code-security-review checking earlier
    plan-security-review closures (`S2`, `S3`) must resolve those IDs across objects
    while still rejecting unknown IDs and deferred-as-verified claims."""
    (tmp_path / "plan-security-review.md").write_text(
        "## Findings\n\n"
        "### S2 — Formula prefix\n\n"
        "- Attacker: anyone\n"
        "- Impact: sheet injection\n"
        "- Action: act\n"
        "- Risk: High\n"
        "- Scope revision: none\n"
        "- Proposed decision: fix now.\n\n"
        "### S3 — Private cache header\n\n"
        "- Attacker: shared cache\n"
        "- Impact: leak\n"
        "- Action: attend\n"
        "- Risk: Medium\n"
        "- Scope revision: none\n"
        "- Proposed decision: defer.\n\n"
        "## Verdict\n\nrework required\n\n"
        "## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n"
        "| S2 | act: fix now | default |\n"
        "| S3 | defer until follow-up | operator |\n",
        encoding="utf-8",
    )
    record = {
        "history": [
            {
                "seq": 4,
                "stage": "spec-review",
                "verdict": "reject",
                "review": "spec-review.md",
                "findings": ["S1"],
                "closure_findings": [],
            },
            {
                "seq": 10,
                "stage": "plan-security-review",
                "verdict": "rework required",
                "review": "plan-security-review.md",
                "findings": ["S2", "S3"],
                "closure_findings": [],
            },
        ]
    }
    report = (
        "## Review context\n\nObject: code\n\n"
        "## Earlier finding checks\n\n"
        "| Finding | Report | Decision | Result | Evidence | Blocks | Scope |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| S2 | plan-security-review.md | act: fix now | verified-fix | export_files.py:35 | no | ph1 |\n"
        "| S3 | plan-security-review.md | defer until follow-up | retained-decision | unchanged | no | ph1 |\n\n"
        "## Verdict\n\nsecurity-approved\n\n"
        "## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n"
    )
    (tmp_path / "code-security-review.md").write_text(report, encoding="utf-8")
    assert (
        documents.review_closure_problems(
            tmp_path,
            "code-security-review.md",
            record,
            "code-security-review",
            ("ph1",),
            "security-approved",
        )
        == []
    )
    # Cross-object blocking closure in history is accepted by lifecycle validation.
    from adlc import lifecycle

    failing_history = [
        *record["history"],
        {
            "seq": 37,
            "stage": "code-security-review",
            "verdict": "must-fix",
            "review": "code-security-review.md",
            "phases": ["ph1"],
            "findings": [],
            "closure_findings": ["S2"],
        },
    ]
    assert lifecycle._finding_id_problems({"history": failing_history}, failing_history) == []
    # Control 1: deferred plan-security finding still cannot be marked verified-fix.
    (tmp_path / "code-sec-bad-defer.md").write_text(
        report.replace("| retained-decision |", "| verified-fix |"), encoding="utf-8"
    )
    assert any(
        "non-fix decision" in p
        for p in documents.review_closure_problems(
            tmp_path,
            "code-sec-bad-defer.md",
            record,
            "code-security-review",
            ("ph1",),
            "security-approved",
        )
    )
    # Control 2: fabricated finding ID is still rejected.
    (tmp_path / "code-sec-unknown.md").write_text(
        report.replace("| S2 |", "| S99 |"), encoding="utf-8"
    )
    assert any(
        "S99: unknown original finding" in p
        for p in documents.review_closure_problems(
            tmp_path,
            "code-sec-unknown.md",
            record,
            "code-security-review",
            ("ph1",),
            "security-approved",
        )
    )
    # Control 3: intervening review without Confirmed finding decisions cannot mask a
    # prior deferred decision, and a later resolution (seq >= before_seq) does not
    # retroactively invalidate an earlier verified-fix.
    (tmp_path / "code-review-no-decisions.md").write_text(
        "## Earlier finding checks\n\n"
        "| Finding | Report | Decision | Result | Evidence | Blocks | Scope |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| S3 | plan-security-review.md | fix now | remaining-defect | still open | yes | ph1 |\n",
        encoding="utf-8",
    )
    intervening_record = {
        "history": [
            *record["history"],
            {
                "seq": 35,
                "stage": "code-review",
                "verdict": "do not ship",
                "review": "code-review-no-decisions.md",
                "phases": ["ph1"],
                "findings": [],
                "closure_findings": ["S3"],
            },
        ]
    }
    assert any(
        "non-fix decision" in p
        for p in documents.review_closure_problems(
            tmp_path,
            "code-sec-bad-defer.md",
            intervening_record,
            "code-security-review",
            ("ph1",),
            "security-approved",
            before_seq=37,
        )
    )
    (tmp_path / "code-review-later-defer.md").write_text(
        "## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n"
        "| S2 | defer later | operator |\n",
        encoding="utf-8",
    )
    later_resolution_record = {
        "history": [
            *record["history"],
            {
                "seq": 35,
                "stage": "code-review",
                "verdict": "do not ship",
                "review": "code-review-later-defer.md",
                "phases": ["ph1"],
                "findings": [],
                "closure_findings": ["S2"],
                "resolution": [{"seq": 38, "outcome": "all-closed"}],
            },
        ]
    }
    assert (
        documents.review_closure_problems(
            tmp_path,
            "code-security-review.md",
            later_resolution_record,
            "code-security-review",
            ("ph1",),
            "security-approved",
            before_seq=37,
        )
        == []
    )
    # Control 4: a security review recording a nonblocking ordinary K closure with
    # simplicity='pass' passes lifecycle validation, while an own K finding still fails.
    assert (
        lifecycle._simplicity_problems(
            {
                "stage": "code-security-review",
                "findings": [],
                "closure_findings": ["K1"],
                "simplicity": "pass",
            },
            "history[1]",
        )
        == []
    )
    assert lifecycle._simplicity_problems(
        {
            "stage": "code-security-review",
            "findings": ["K2"],
            "closure_findings": [],
            "simplicity": "pass",
        },
        "history[1]",
    )
    # Control 5: a blocking K closure with recorded simplicity='pass' is rejected by
    # review_closure_problems (matching derived_simplicity).
    (tmp_path / "plan-k.md").write_text(
        "## Findings\n\n### K1 — High — Overdesign\n\n- Scope revision: none\n- Proposed decision: fix now.\n",
        encoding="utf-8",
    )
    (tmp_path / "sec-blocking-k.md").write_text(
        "## Earlier finding checks\n\n"
        "| Finding | Report | Decision | Result | Evidence | Blocks | Scope |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| K1 | plan-k.md | fix now | remaining-defect | still overdesigned | yes | ph1 |\n\n"
        "## Verdict\n\nsecurity-approved\n",
        encoding="utf-8",
    )
    k_record = {
        "history": [
            {
                "seq": 8,
                "stage": "plan-review",
                "verdict": "reject",
                "review": "plan-k.md",
                "findings": ["K1"],
                "closure_findings": [],
            }
        ]
    }
    assert any(
        "differs from derived 'fail'" in p
        for p in documents.review_closure_problems(
            tmp_path,
            "sec-blocking-k.md",
            k_record,
            "code-security-review",
            ("ph1",),
            "security-approved",
            before_seq=37,
            recorded_closures=["K1"],
            recorded_simplicity="pass",
        )
    )


def test_unphased_direct_route_code_review_uses_code_scope_across_rounds(
    tmp_path: Path,
) -> None:
    """Keep-list item 7 (v0.2.24 incident): direct-route (unphased) code reviews
    have phases=(); review_context must expose single scope 'code' across round 1
    and repeat rounds so findings are accepted and repeat-round closure/evidence
    rules still apply, while multi-phase reviews still enforce explicit Scope."""
    r1_report = (
        "# code-review review — demo\n\n"
        "## Review context\n\nObject: code\n\n"
        "## Earlier finding checks\n\nNone.\n\n"
        "## Findings\n\n"
        "### F1 — High — Wrong state\n\n"
        "- Scope: code.\n"
        "- Basis: required-result.\n"
        "- Evidence: counterexample.\n"
        "- Scope revision: none.\n"
        "- Proposed decision: fix now.\n\n"
        "## Verdict\n\ndo not ship\n\n"
        "## Simplicity result\n\nResult: pass\n\n"
        "## Confirmed finding decisions\n\n"
        "| Finding | Decision | Decided by |\n| --- | --- | --- |\n"
        "| F1 | fix now | agent |\n"
    )
    (tmp_path / "code-review.md").write_text(r1_report, encoding="utf-8")
    r1_record = {
        "history": [
            {
                "seq": 8,
                "stage": "implement",
                "phases": [],
                "verdict": "done",
            }
        ]
    }
    ctx1 = workflow_rules.review_context(r1_record, "code-review", ())
    assert ctx1.rounds == {"code": 1}
    assert ctx1.previous == ()
    assert (
        documents.review_closure_problems(
            tmp_path,
            "code-review.md",
            r1_record,
            "code-review",
            (),
            "do not ship",
        )
        == []
    )

    # Round 2 after a revised resolve pass must see round 2 and prior report.
    r2_record = {
        "history": [
            *r1_record["history"],
            {
                "seq": 9,
                "stage": "code-review",
                "phases": [],
                "verdict": "do not ship",
                "review": "code-review.md",
                "findings": ["F1"],
                "closure_findings": [],
                "resolution": [{"seq": 10, "outcome": "revised"}],
            },
        ]
    }
    ctx2 = workflow_rules.review_context(r2_record, "code-review", ())
    assert ctx2.rounds == {"code": 2}
    assert [e["seq"] for e in ctx2.previous] == [9]
    # AD-656: in Lead mode, an all-closed resolve pass that triggers a returning
    # review advances the round consistently for both live briefs and historical
    # revalidation, whereas a non-closing partial pass does not and legacy
    # coordinator records keep revised-only advancement.
    all_closed_lead = {
        "execution_mode": "lead",
        "history": [
            *r1_record["history"],
            {
                **r2_record["history"][-1],
                "resolution": [{"seq": 10, "outcome": "all-closed"}],
            },
            {
                "seq": 11,
                "stage": "code-review",
                "phases": [],
                "verdict": "do not ship",
                "review": "code-review-2.md",
                "findings": ["F2"],
                "closure_findings": [],
                "resolution": [{"seq": 12, "outcome": "all-closed"}],
            },
        ],
    }
    ctx_ac2 = workflow_rules.review_context(all_closed_lead, "code-review", (), before_seq=11)
    assert ctx_ac2.rounds == {"code": 2}
    assert [e["seq"] for e in ctx_ac2.previous] == [9]
    ctx_ac3 = workflow_rules.review_context(all_closed_lead, "code-review", ())
    assert ctx_ac3.rounds == {"code": 3}
    assert [e["seq"] for e in ctx_ac3.previous] == [11]
    assert workflow_rules.review_context(
        all_closed_lead, "code-review", (), before_seq=13
    ).rounds == {"code": 3}
    legacy_all_closed = {
        "history": all_closed_lead["history"][:2],
    }
    assert workflow_rules.review_context(legacy_all_closed, "code-review", ()).rounds == {
        "code": 1
    }
    partial_lead = {
        "execution_mode": "lead",
        "history": [
            *r1_record["history"],
            {
                **r2_record["history"][-1],
                "resolution": [{"seq": 10, "outcome": "partial"}],
            },
        ],
    }
    assert workflow_rules.review_context(partial_lead, "code-review", ()).rounds == {
        "code": 1
    }
    # kpi.py passes ("code",) for unphased code records.
    assert (
        workflow_rules.review_context(r2_record, "code-review", ("code",)).rounds
        == {"code": 2}
    )

    # Round 2 report missing Basis/Evidence on a repeat-scope finding fails closed.
    r2_missing_basis = (
        "## Earlier finding checks\n\n"
        "| Finding | Report | Decision | Result | Evidence | Blocks | Scope |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| F1 | code-review.md | fix now | verified-fix | fixed | no | code |\n\n"
        "## Findings\n\n"
        "### F2 — Medium — Still broken\n\n"
        "- Scope: code.\n"
        "- Scope revision: none.\n"
        "- Proposed decision: fix now.\n\n"
        "## Verdict\n\ndo not ship\n"
    )
    (tmp_path / "code-review-2.md").write_text(r2_missing_basis, encoding="utf-8")
    assert any(
        "repeat scope needs Basis" in p
        for p in documents.review_closure_problems(
            tmp_path,
            "code-review-2.md",
            r2_record,
            "code-review",
            (),
            "do not ship",
        )
    )

    # Round 2 report with closure check + Basis/Evidence passes.
    r2_ok = r2_missing_basis.replace(
        "- Scope: code.\n",
        "- Scope: code.\n- Basis: required-result.\n- Evidence: still broken on reload.\n",
    )
    (tmp_path / "code-review-2-ok.md").write_text(r2_ok, encoding="utf-8")
    assert (
        documents.review_closure_problems(
            tmp_path,
            "code-review-2-ok.md",
            r2_record,
            "code-review",
            (),
            "do not ship",
        )
        == []
    )

    # Control: multi-phase code review still requires an explicit listed Scope.
    assert any(
        "F1: state a reviewed Scope" in p
        for p in documents.review_closure_problems(
            tmp_path,
            "code-review.md",
            r1_record,
            "code-review",
            ("ph1", "ph2"),
            "do not ship",
        )
    )

    # Control: mixed history with earlier phased code reviews does not advance
    # an unphased review to round 2 or pull phased findings into its previous set.
    mixed_record = {
        "history": [
            {
                "seq": 1,
                "stage": "code-review",
                "phases": ["ph1-a"],
                "findings": ["F1"],
                "resolution": [{"seq": 2, "outcome": "revised"}],
            },
            {
                "seq": 3,
                "stage": "code-review",
                "phases": ["ph1-a"],
                "findings": [],
            },
        ]
    }
    mixed_ctx = workflow_rules.review_context(mixed_record, "code-review", ())
    assert mixed_ctx.rounds == {"code": 1}
    assert mixed_ctx.previous == ()
    assert mixed_ctx.older == ()


def test_review_closure_allows_process_observation_and_plain_bullets_in_author_fixes(
    tmp_path: Path,
) -> None:
    """Keep-list item 7: `## Author fixes` is prose read by later authors and
    never parsed by ADLC; critics also place process observations in the bound
    report, so non-`Fix:`/`Note:` bullets must not reject a completed review."""
    report = (
        "# Code review\n\n"
        "## Review context\n\n"
        "| Scope | Round | Status |\n"
        "| --- | --- | --- |\n"
        "| code | 1 | new |\n\n"
        "## Earlier finding checks\n\n"
        "None.\n\n"
        "## Findings\n\n"
        "### F1 — Medium — Missing error guard\n\n"
        "- Scope revision: none.\n"
        "- Proposed decision: fix now.\n\n"
        "## Author fixes\n\n"
        "- Note: Receiver: close; minor follow-up without extra labels.\n\n"
        "Process observations for the Lead to record:\n\n"
        "- The brief mentioned `./adlc verify --debug` while the assignment forbade ADLC commands.\n\n"
        "## Verdict\n\n"
        "ship with fixes\n\n"
        "## Simplicity result\n\n"
        "Result: pass\n"
    )
    (tmp_path / "code-review.md").write_text(report, encoding="utf-8")
    assert (
        documents.review_closure_problems(
            tmp_path,
            "code-review.md",
            {"history": []},
            "code-review",
            (),
            "ship with fixes",
        )
        == []
    )

    # Finding-field extraction stops at the next heading, so an `- Evidence:` or
    # `- Scope:` bullet under `## Author fixes` cannot satisfy the last finding.
    r2_record = {
        "history": [
            {
                "seq": 1,
                "stage": "code-review",
                "phases": [],
                "verdict": "do not ship",
                "review": "code-review.md",
                "findings": ["F1"],
                "closure_findings": [],
                "resolution": [{"seq": 2, "outcome": "revised"}],
            }
        ]
    }
    leaked = (
        "# Code review\n\n"
        "## Review context\n\n"
        "| Scope | Round | Status |\n"
        "| --- | --- | --- |\n"
        "| code | 2 | returning |\n\n"
        "## Earlier finding checks\n\n"
        "| Finding | Report | Decision | Result | Evidence | Blocks | Scope |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| F1 | code-review.md | fix now | verified-fix | fixed in commit | no | code |\n\n"
        "## Findings\n\n"
        "### F2 — Medium — Missing evidence on repeat round\n\n"
        "- Scope: code.\n"
        "- Basis: required-result.\n"
        "- Scope revision: none.\n"
        "- Proposed decision: fix now.\n\n"
        "## Author fixes\n\n"
        "- Evidence: unrelated process observation bullet.\n"
        "- Scope: ph1.\n\n"
        "## Verdict\n\n"
        "do not ship\n\n"
        "## Simplicity result\n\n"
        "Result: pass\n"
    )
    (tmp_path / "code-review-2.md").write_text(leaked, encoding="utf-8")
    assert any(
        "F2: repeat scope needs Basis" in p
        for p in documents.review_closure_problems(
            tmp_path,
            "code-review-2.md",
            r2_record,
            "code-review",
            (),
            "do not ship",
        )
    )
    assert any(
        "F2: state a reviewed Scope" in p
        for p in documents.review_closure_problems(
            tmp_path,
            "code-review-2.md",
            {"history": []},
            "code-review",
            ("ph1", "ph2"),
            "do not ship",
        )
    )


def test_bound_answer_accepts_colon_explanation_suffix() -> None:
    """AD-667: a bound finding question formatted with ': <what is needed>' must
    satisfy _has_bound_answer without matching a different review or finding ID."""
    review = "docs/features/demo/code-review.md"
    record = {
        "open_questions": [],
        "decisions": [
            {
                "id": "D10",
                "class": "product",
                "decided_by": "user",
                "review": review,
                "question": f"[Q1] Decision for F1 in {review}: keep archived scope or widen",
                "decision": "Keep archived scope.",
            }
        ],
    }
    assert documents._has_bound_answer(record, review, "F1", "defer — D10 | user", "product")
    multiline = {
        **record,
        "decisions": [
            {
                **record["decisions"][0],
                "question": f"[Q1] Decision for F1 in {review}:\nkeep archived scope\nor widen",
            }
        ],
    }
    assert documents._has_bound_answer(multiline, review, "F1", "defer — D10 | user", "product")
    assert not documents._has_bound_answer(record, review, "F10", "defer — D10 | user", "product")
    assert not documents._has_bound_answer(
        record, "docs/features/demo/code-review-2.md", "F1", "defer — D10 | user", "product"
    )
    bad_suffix = {
        **record,
        "decisions": [
            {
                **record["decisions"][0],
                "question": f"[Q1] Decision for F1 in {review}-extra",
            }
        ],
    }
    assert not documents._has_bound_answer(bad_suffix, review, "F1", "defer — D10 | user", "product")
