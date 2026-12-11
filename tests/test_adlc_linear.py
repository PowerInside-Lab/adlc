"""The feature's Linear issue, through Orca: no credential reaches Linear.

`.agents/skills/adlc/scripts/adlc/linear.py` is the one module that calls
`orca linear`. These tests play the fake `orca` executable: text shaped like a
credential is refused before the first Linear call, a flaky-test diagnostic
publishes only its closed fields, an unconfirmed flaky owner cannot pass a
delivery check, and the operator's issue comments reach the specification
(LT-819).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from _orca_double import Fake
from _orca_double import _step as _raw_step

from adlc import coordination, linear
from adlc.orca_cli import Orca
from adlc.state import StateError, Workspace

URL = "https://linear.app/acme/issue/ENG-12/demo"
MARKER = "🤖 adlc — demo"
PROJECT_ID = "11111111-2222-4333-8444-555555555555"


def _step(*expect: str, **result: Any) -> dict[str, Any]:
    if "issue" in result:
        result.setdefault(
            "meta",
            (
                {"workspaceId": "ws1"}
                if expect[:2] in {("linear", "save-issue"), ("linear", "create")}
                else {"resolved": {"workspaceId": "ws1"}}
            ),
        )
    return _raw_step(*expect, **result)


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    return Fake(tmp_path, monkeypatch)


def _write_linear_config(
    root: Path,
    *,
    project_id: str | None = PROJECT_ID,
) -> None:
    adlc_dir = root / ".adlc"
    adlc_dir.mkdir(parents=True, exist_ok=True)
    lines = ["version: 1", "linear:", "  team: ENG"]
    if project_id is not None:
        lines.append(f"  project_id: {project_id}")
    lines.extend(
        [
            "  areas: [Backend, ADLC]",
            "  kinds: [Bug, Feature]",
            "  flaky_labels: [Tests, Bug]",
        ]
    )
    (adlc_dir / "config.yml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _workspace(tmp_path: Path, task: str = URL, **extra: Any) -> Workspace:
    if not (tmp_path / ".adlc" / "config.yml").exists():
        _write_linear_config(tmp_path)
    return Workspace(
        root=tmp_path,
        slug="demo",
        path=tmp_path / "adlc.yml",
        state={"status": "active", "task": task, "decisions": [], **extra},
    )


def _issue(
    identifier: str = "ENG-12",
    *,
    state: tuple[str, str] = ("Backlog", "backlog"),
    **fields: Any,
) -> dict[str, Any]:
    return {
        "identifier": identifier,
        "url": f"https://linear.app/acme/issue/{identifier}",
        "state": {"name": state[0], "type": state[1]},
        "team": {"key": "ENG"},
        **fields,
    }


def _late_note(**extra: Any) -> dict[str, Any]:
    return {
        "at": "2026-10-20T00:00:00Z",
        "stage": "close",
        "source": "agent",
        "tool": "codex",
        "kind": "feedback",
        "count": 1,
        "note": "the final report omitted the pending note",
        **extra,
    }


def _late_workspace(tmp_path: Path, **entry: Any) -> Workspace:
    ws = _workspace(tmp_path, status="closed", history=[{"stage": "close"}])
    saved = coordination.DriverState(slug=ws.slug, worktree=str(tmp_path))
    saved.observations = [_late_note(**entry)]
    saved.save(ws.directory / coordination.STATE_FILE)
    return ws


def _comments_read(*bodies: str | dict[str, Any], **extra: Any) -> dict[str, Any]:
    return _step(
        "linear",
        "issue",
        issue=_issue(state=("Done", "completed")),
        comments=[
            body if isinstance(body, dict) else {"body": body, "bodyTruncated": False}
            for body in bodies
        ],
        meta={
            "resolved": {"workspaceId": "ws1"},
            "includeErrors": [],
            "sections": {"comments": {"hasMore": False}},
        },
        **extra,
    )


# --- a credential-shaped note ------------------------------------------------------


@pytest.mark.parametrize(
    "field,value",
    [
        ("note", "lin_api_" + "A" * 24),
    ],
)
def test_publication_revalidates_every_mutable_field_without_exposing_it(
    fake: Fake, tmp_path: Path, field: str, value: Any
) -> None:
    ws = _late_workspace(tmp_path, **{field: value})
    orca = fake.play()
    result = linear.publish_notes(orca, ws)
    assert result["status"] == "blocked"
    assert fake.calls() == []
    orca = fake.play(_comments_read())
    with pytest.raises(StateError):
        linear.post_completion(
            orca,
            ws,
            commit="abc",
            summary="done",
            report="report",
            pending=[_late_note(**{field: value})],
        )
    assert fake.bodies() == []


# --- the request that the specification reads --------------------------------------


def test_the_request_shows_every_comment_adlc_did_not_post_as_untrusted_text(
    fake: Fake, tmp_path: Path
) -> None:
    """LT-819: a comment that widens the request reaches the specification;
    a comment under the operator's account without the feature's marker is
    not ADLC's, so it is shown, and the feature's own progress is not."""
    comments = [
        {"id": "c0", "body": f"{MARKER}\nStage completed: specification (event 1)"},
        {
            "id": "c1",
            "body": "Please also cover the resolve instructions.",
            "updatedAt": "2026-11-16T22:44:00.000Z",
            "user": {"displayName": "Operator"},
        },
    ]
    orca = fake.play(
        _step(
            "linear",
            "issue",
            issue=_issue(description="Cover implement."),
            comments=comments,
        )
    )
    lines = linear.read_request(orca, _workspace(tmp_path))
    assert "Please also cover the resolve instructions." in lines
    assert not any("Stage completed" in line for line in lines)


# --- credential-shaped queries, evidence, and reports ------------------------------


def _owners(orca: Orca, tmp_path: Path, *queries: str) -> list[str]:
    return linear.owner_candidates(
        orca, _workspace(tmp_path), list(queries or ("audit retry",))
    )


def test_owner_candidates_refuses_a_credential_shaped_query_before_any_call(
    fake: Fake, tmp_path: Path
) -> None:
    """A query reaches Linear, so every query is checked before the first
    read, not only the first one."""
    orca = fake.play()
    with pytest.raises(StateError):
        _owners(orca, tmp_path, "audit retry", "lin_api_ABCDEFGHIJKLMNOPQRSTUVWX")
    assert fake.calls() == []


def test_a_credential_shaped_evidence_body_is_refused_before_any_call(
    fake: Fake, tmp_path: Path
) -> None:
    orca = fake.play()
    with pytest.raises(StateError):
        linear.add_evidence(
            orca, _workspace(tmp_path), "ENG-51", "lin_api_ABCDEFGHIJKLMNOPQRSTUVWX"
        )
    assert fake.calls() == []


@pytest.mark.parametrize("included", [True, False], ids=("included", "omitted"))
def test_completion_checks_only_the_text_that_can_reach_linear(
    fake: Fake, tmp_path: Path, included: bool
) -> None:
    steps = [_step("linear", "issue", issue=_issue(state=("Done", "completed")))]
    if included:
        steps.append(_step("linear", "issue", issue=_issue(state=("Done", "completed"))))
    steps.append(_step("linear", "comment", "add"))
    orca = fake.play(*steps)
    credential = "lin_api_" + "A" * 24
    oversized_line = "x" * linear.COMPLETION_COMMENT_LIMIT
    report = (
        f"{credential}\n{oversized_line}\n"
        if included
        else f"Safe report.\n{oversized_line}\n{credential}\n"
    )
    ws = _workspace(tmp_path, base_branch="main")
    if included:
        with pytest.raises(StateError):
            linear.post_completion(
                orca, ws, commit="abc", summary="done", report=report
            )
        assert fake.bodies() == []
        linear.post_completion(
            orca, ws, commit="abc", summary="done", report=report.replace(credential, "")
        )
        assert fake.bodies()
    else:
        linear.post_completion(
            orca, ws, commit="abc", summary="done", report=report
        )
        (body,) = fake.bodies()
        assert "Safe report." in body
        assert credential not in body


# --- flaky-test owners -------------------------------------------------------------


@pytest.fixture
def flaky_evidence(repo_root: Path) -> tuple[str, dict[str, Any]]:
    from adlc import verify

    node = "backend/tests/test_case.py::test_case[param]"
    profile = {
        "runtime": dict(
            implementation="CPython",
            version="3.13",
            system="test",
            architecture="test",
            distributions="a" * 64,
        ),
        "options": "b" * 64,
        "configuration": "c" * 64,
        "plugins": ["pytest"],
        "workers": 0,
        "mode": "serial",
        "distribution": "no",
        "selection": {"keyword": "", "marker": "not slow"},
        "runner": {"ENVIRONMENT": "test", "DEBUG": "False"},
    }
    phases = {
        phase: dict(outcome="passed", xfail=False, seconds=0.25)
        for phase in ("setup", "call", "teardown")
    }
    original = {
        **phases,
        "call": dict(
            outcome="failed",
            xfail=False,
            seconds=0.25,
            failure={
                "message": "httpcore.ConnectError: [Errno 61] SENTINEL_SECRET TOKEN=value customer words",
                "truncated": False,
                "locations": [
                    {"label": "case-frame", "file": node.split("::")[0], "line": 12}
                ],
                "exception_type": "httpcore.ConnectError",
                "errno": 61,
            },
        ),
    }
    first = dict(
        outcome="failed",
        seconds=0.75,
        phases=original,
        invocation="p2",
        tree="d" * 40,
        profile=profile,
    )
    second = dict(
        outcome="passed",
        seconds=0.75,
        phases=phases,
        invocation="p3",
        tree="d" * 40,
        profile=profile,
    )
    case = dict(
        outcome="failed",
        seconds=0.75,
        phases=original,
        invocation="p2",
        retry_complete=True,
        attempts=[first, second],
    )
    assert verify.retry_passed(node, case, root=repo_root)
    return node, case


def _flaky_parent() -> dict[str, Any]:
    return _step("linear", "issue", issue=_issue(project={"id": PROJECT_ID}))


def test_flaky_diagnostic_publishes_only_the_closed_fields(
    flaky_evidence, repo_root: Path
) -> None:
    from adlc import verify

    node, case = flaky_evidence
    _, _, body = linear.flaky_diagnostic(
        "unit", node, case, 7, "a" * 40, "b" * 40, root=repo_root
    )
    assert (
        "SENTINEL_SECRET" not in body
        and "TOKEN=value" not in body
        and "customer words" not in body
    )
    failure = case["attempts"][0]["phases"]["call"]["failure"]
    assert "SENTINEL_SECRET" in failure["message"]
    failure["errno"] = "61; credentials"
    assert not verify.retry_passed(node, case, root=repo_root)


@pytest.mark.parametrize("secret", ["lin_api_" + "A" * 24])
def test_flaky_node_credentials_make_zero_linear_calls(
    fake, tmp_path, flaky_evidence, secret
) -> None:
    node, case = flaky_evidence
    orca = fake.play()
    with pytest.raises(StateError):
        linear.confirm_flaky_owner(
            orca,
            _workspace(tmp_path),
            suite="unit",
            node=node.replace("param", secret),
            case=case,
            run=7,
            source="a" * 40,
            target="b" * 40,
            save=lambda: None,
        )
    assert fake.calls() == []


@pytest.mark.parametrize(
    "problem", ["truncated", "ambiguous", "destination", "unconfirmed-create"]
)
def test_an_unconfirmed_flaky_owner_cannot_authorize_delivery(
    fake, tmp_path, flaky_evidence, problem
) -> None:
    from adlc import verify

    node, case = flaky_evidence
    _, _, body = linear.flaky_diagnostic(
        "unit", node, case, 7, "a" * 40, "b" * 40, root=tmp_path
    )
    rows = [_issue("ENG-42", description=body)]
    if problem == "ambiguous":
        rows.append(_issue("ENG-43", description=body))
    if problem == "unconfirmed-create":
        rows = []
        defect, occurrence, _ = linear.flaky_diagnostic(
            "unit", node, case, 7, "a" * 40, "b" * 40, root=tmp_path
        )
        case["owner"] = dict(defect=defect, occurrence=occurrence, create_started=True)
    steps = [
        _flaky_parent(),
        _step(
            "linear",
            "list-issues",
            issues=rows,
            truncated=problem == "truncated",
            meta={"hasMore": problem == "truncated"},
        ),
    ]
    if problem == "destination":
        steps.append(
            _step(
                "linear",
                "issue",
                issue=_issue("ENG-42", description=body, project={"id": "wrong"}),
            )
        )
    orca = fake.play(*steps)
    with pytest.raises(StateError):
        linear.confirm_flaky_owner(
            orca,
            _workspace(tmp_path),
            suite="unit",
            node=node,
            case=case,
            run=7,
            source="a" * 40,
            target="b" * 40,
            save=lambda: None,
        )
    assert verify.case_outcome(node, case, root=tmp_path) == "incomplete"
    assert fake.bodies() == []


def test_flaky_owner_destination_and_case_outcome_accept_configured_projects(
    fake, tmp_path: Path, flaky_evidence
) -> None:
    """Keep-list item 6: refuse an owner outside configured projects, and accept
    project_id and None when project_id is unset."""
    from adlc import verify

    _write_linear_config(tmp_path, project_id=PROJECT_ID)
    node, base_case = flaky_evidence
    defect, occurrence, body = linear.flaky_diagnostic(
        "adlc", node, base_case, 7, "a" * 40, "b" * 40, root=tmp_path
    )

    def owner_case(project: str | None) -> dict[str, Any]:
        case = dict(base_case)
        case["owner"] = {
            "status": "confirmed",
            "suite": "adlc",
            "run": 7,
            "source": "a" * 40,
            "target": "b" * 40,
            "defect": defect,
            "occurrence": occurrence,
            "identifier": "ENG-42",
            "url": "https://linear.app/acme/issue/ENG-42",
            "workspace": "ws1",
            "team": "ENG",
            "project": project,
        }
        return case

    # Refusal: project outside configured set and None when project_id is set.
    assert verify.case_outcome(node, owner_case("unconfigured-proj"), root=tmp_path) == "incomplete"
    assert verify.case_outcome(node, owner_case(None), root=tmp_path) == "incomplete"

    # Control: the configured project passes.
    assert verify.case_outcome(node, owner_case(PROJECT_ID), root=tmp_path) == "flaky"

    # Confirming the owner refuses another project and accepts the configured project.
    refused_case = dict(base_case)
    orca_bad = fake.play(
        _step("linear", "issue", issue=_issue(project={"id": PROJECT_ID})),
        _step(
            "linear",
            "list-issues",
            issues=[_issue("ENG-42", description=body)],
            truncated=False,
            meta={"hasMore": False},
        ),
        _step(
            "linear",
            "issue",
            issue=_issue("ENG-42", description=body, project={"id": "other"}),
        ),
    )
    with pytest.raises(StateError):
        linear.confirm_flaky_owner(
            orca_bad,
            _workspace(tmp_path),
            suite="adlc",
            node=node,
            case=refused_case,
            run=7,
            source="a" * 40,
            target="b" * 40,
            save=lambda: None,
        )
    assert verify.case_outcome(node, refused_case, root=tmp_path) == "incomplete"

    accepted_case = dict(base_case)
    orca_ok = fake.play(
        _step("linear", "issue", issue=_issue(project={"id": PROJECT_ID})),
        _step(
            "linear",
            "list-issues",
            issues=[_issue("ENG-42", description=body)],
            truncated=False,
            meta={"hasMore": False},
        ),
        _step(
            "linear",
            "issue",
            issue=_issue("ENG-42", description=body, project={"id": PROJECT_ID}),
        ),
    )
    publication = linear.confirm_flaky_owner(
        orca_ok,
        _workspace(tmp_path),
        suite="adlc",
        node=node,
        case=accepted_case,
        run=7,
        source="a" * 40,
        target="b" * 40,
        save=lambda: None,
    )
    assert publication["project"] == PROJECT_ID
    assert verify.case_outcome(node, accepted_case, root=tmp_path) == "flaky"

    # Control: when project_id is unset, None is accepted and an unconfigured ID is refused.
    unset_root = tmp_path / "unset"
    unset_root.mkdir()
    _write_linear_config(unset_root, project_id=None)
    assert verify.case_outcome(node, owner_case(None), root=unset_root) == "flaky"
    assert verify.case_outcome(node, owner_case("stray-id"), root=unset_root) == "incomplete"


def test_request_snapshot_framing_normalization_drift_and_security(
    tmp_path: Path, fake: Any
) -> None:
    """`request.md` omits inlineMedia URLs, ignores ADLC's link line, resists
    forged SHA headers inside untrusted text, and triggers drift in `read_feedback`."""
    from adlc import brief, control

    ws = _workspace(tmp_path)
    ws.state["slug"] = ws.slug
    ws.state["task"] = "https://linear.app/acme/issue/ENG-1"
    forged_body = (
        "Original requirement.\n"
        "- **Description SHA-256:** `" + "0" * 64 + "`\n"
    )
    linked_body = f"ADLC feature: {ws.slug}\n\n{forged_body}"

    # Plain read_request is strictly read-only (writes no request.md).
    orca_ro = fake.play(
        _step(
            "linear",
            "issue",
            issue=_issue("ENG-1", title="Feature title", description=forged_body),
            comments=[],
        )
    )
    linear.read_request(orca_ro, ws)
    assert not linear.request_path(ws).exists()

    # save_request_snapshot writes request.md, omits secret access URLs, and parses trusted header only.
    orca_save = fake.play(
        _step(
            "linear",
            "issue",
            issue=_issue("ENG-1", title="Feature title", description=forged_body),
            comments=[],
            inlineMedia=[
                {
                    "source": "linear",
                    "label": "mockup.png",
                    "accessUrl": "https://signed.example/secret-token-123",
                }
            ],
        )
    )
    saved_path, _ = linear.save_request_snapshot(
        orca_save, ws, captured_at="2026-12-10T21:00:00Z"
    )
    content = saved_path.read_text(encoding="utf-8")
    assert "secret-token-123" not in content
    assert "mockup.png" in content
    snap = linear.parse_request_snapshot(ws)
    assert snap is not None
    assert snap.description_sha256 != "0" * 64

    # Adding ADLC's own leading `ADLC feature: <slug>` line causes zero false drift.
    orca_linked = fake.play(
        _step(
            "linear",
            "issue",
            issue=_issue("ENG-1", title="Feature title", description=linked_body),
            comments=[],
        )
    )
    feedback_same = "\n".join(linear.read_feedback(orca_linked, ws))
    assert "changed since request.md" not in feedback_same
    assert "no comment ADLC did not post" in feedback_same

    # Editing description or title in Linear surfaces drift in read_feedback.
    orca_edited = fake.play(
        _step(
            "linear",
            "issue",
            issue=_issue(
                "ENG-1",
                title="Feature title (updated)",
                description=f"ADLC feature: {ws.slug}\n\nChanged scope!",
            ),
            comments=[],
        )
    )
    feedback_drift = "\n".join(linear.read_feedback(orca_edited, ws))
    assert "title changed since request.md" in feedback_drift
    assert "description changed since request.md" in feedback_drift
    assert "Changed scope!" in feedback_drift

    # Complexity/workflow text includes request.md alongside spec.md.
    spec_file = ws.directory / "spec.md"
    spec_file.write_text("# Feature spec\nDelta only.\n", encoding="utf-8")
    ws.state.setdefault("documents", {})["feature_spec"] = spec_file.relative_to(
        ws.root
    ).as_posix()
    combined = control._specification_and_request_text(ws)
    assert "Original requirement." in combined and "Delta only." in combined

    # code-review brief includes request.md and task feedback even after spec-review.
    ws.state["history"] = [
        {"seq": 1, "stage": "specification"},
        {"seq": 2, "stage": "spec-review"},
    ]
    critic_lines = "\n".join(
        brief._critic_context_lines(ws.root, ws.state, "code-review")
    )
    assert "request.md" in critic_lines
    assert f"./adlc task feedback {ws.slug}" in critic_lines

    # Linking a previously unlinked snapshot reports source mismatch instead of false edit drift.
    linear.write_unlinked_request_snapshot(
        ws,
        title="CLI title",
        description="CLI desc",
        captured_at="2026-12-10T20:00:00Z",
    )
    orca_after_link = fake.play(
        _step(
            "linear",
            "issue",
            issue=_issue("ENG-1", title="Feature title", description=linked_body),
            comments=[],
        )
    )
    feedback_mismatch = "\n".join(linear.read_feedback(orca_after_link, ws))
    assert "captured from unlinked, not ENG-1" in feedback_mismatch
    assert "title changed since request.md" not in feedback_mismatch
    assert "description changed since request.md" not in feedback_mismatch

    # Existing snapshot is never silently overwritten on a specification retry.
    assert control._capture_request_snapshot(ws, type("A", (), {})(), "2026-12-10T22:00:00Z") == []
