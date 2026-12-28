"""Phase verification completes required cases before optional readers expire."""

from __future__ import annotations

import copy
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_adlc_case_results import (
    _code_review_run,
    advance_default_branch,
    commit_all,
    debug,
    end_phase,
    entries,
    finish_phase,
    selection,
    write_test,
)
from test_adlc_case_results import (
    case_git as case_git,
)
from test_adlc_case_results import (
    case_repository as case_repository,
)
from test_adlc_case_results import (
    debug_workspace as debug_workspace,
)
from test_adlc_case_results import (
    delivery_clock as delivery_clock,
)
from test_adlc_case_results import (
    finish_workspace as finish_workspace,
)

from adlc import affected, state, verify


def _complete_entry() -> tuple[dict[str, Any], dict[str, list[str]]]:
    """A derived entry whose one required case passed."""
    module = "packages/adlc/tests/test_adlc_document_authors.py"
    required = module + "::test_author"
    empty = {
        "status": "bounded",
        "collection": "complete",
        "execution": "complete",
        "ids": [],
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
    suites = {suite: copy.deepcopy(empty) for suite in verify.SUITES}
    suites["adlc"].update(
        ids=[required],
        cases={required: {"outcome": "passed"}},
        required_subjects=[required],
        required_ids=[required],
        started={required: 1.0},
    )
    modules = {"adlc": [module], "unit": [], "integration": []}
    return (
        {
            "seq": 1,
            "head": "a" * 40,
            "tree_before": "b" * 40,
            "tree_after": "b" * 40,
            "result": "passed",
            "selected_modules": modules,
            "required_selection_complete": True,
            "suites": suites,
        },
        modules,
    )


@pytest.mark.parametrize("missing", ["case", "unfinished", "claim"])
def test_phase_coverage_requires_the_recorded_required_cases(missing: str) -> None:
    entry, modules = _complete_entry()
    assert verify._derived_coverage_problems(entry, "a" * 40, "b" * 40, modules) == []
    scope = entry["suites"]["adlc"]
    required = scope["required_ids"][0]
    if missing == "case":
        del scope["cases"][required]
    elif missing == "unfinished":
        scope["unfinished"].append(required)
    else:
        entry["required_selection_complete"] = False
    assert verify._derived_coverage_problems(entry, "a" * 40, "b" * 40, modules)


@pytest.mark.parametrize("changed", ["head", "tree", "selection", "stop"])
def test_phase_coverage_keeps_identity_selection_and_interruption_checks(
    changed: str,
) -> None:
    entry, modules = _complete_entry()
    if changed == "head":
        entry["head"] = "c" * 40
    elif changed == "tree":
        entry["tree_after"] = "c" * 40
    elif changed == "selection":
        entry["selected_modules"] = {"adlc": [], "unit": [], "integration": []}
    else:
        entry["suites"]["adlc"]["stopped"] = "operator interruption"
    assert verify._derived_coverage_problems(entry, "a" * 40, "b" * 40, modules)


@pytest.mark.parametrize("bounded", [True, False])
def test_phase_coverage_requires_an_outcome_for_every_selected_case(
    bounded: bool,
) -> None:
    """An entry that left a selected case without an outcome covers nothing:
    an entry of the earlier format did so at its time limit."""
    entry, modules = _complete_entry()
    scope = entry["suites"]["adlc"]
    scope["ids"].append(scope["required_ids"][0].split("::", 1)[0] + "::test_other")
    if not bounded:
        del entry["required_selection_complete"]
    assert verify._derived_coverage_problems(entry, "a" * 40, "b" * 40, modules)


@pytest.mark.parametrize("other_change", ["source", "helper", "shared"])
@pytest.mark.parametrize("interrupted", [False, True])
def test_changed_module_requirement_follows_the_complete_change_set(
    case_repository: Path, delivery_clock: Any, other_change: str, interrupted: bool
) -> None:
    root = case_repository
    original = (
        "import pytest\n"
        "def test_changed():\n    pass\n\n"
        "@pytest.mark.parametrize('value', [1, 2])\n"
        "def test_unchanged(value):\n    assert value\n"
    )
    module = write_test(root, original)
    source = "backend/domain/value.py"
    (root / source).parent.mkdir(parents=True, exist_ok=True)
    (root / source).write_text("VALUE = 0\n")
    commit_all(root)
    (root / module).write_text(original.replace("    pass", "    assert True", 1))
    paths = [module]
    if other_change in ("source", "helper"):
        path = {
            "source": source,
            "helper": "backend/tests/conftest.py",
        }[other_change]
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("VALUE = 1\n")
        paths.append(path)
    elif other_change == "shared":
        with (root / module).open("a") as stream:
            stream.write("\nSHARED_INPUT = 1\n")
    _, registry, _, costs = delivery_clock
    changed = module + "::test_changed"
    unchanged = [module + "::test_unchanged[1]", module + "::test_unchanged[2]"]
    registry[module] = [changed, *unchanged]
    if interrupted:
        costs[unchanged[0]] = 301
    suites, outcome, _ = verify.run_selected_cases(
        root,
        "fixture",
        selection(root, [module], changed=tuple(paths)),
        [],
        "reach",
        retain_from="debug",
        delivery_shape=True,
    )
    complete = not interrupted
    scope = suites["unit"]
    assert scope["required_subjects"] == [module]
    assert set(scope["required_ids"]) == {changed, *unchanged}
    assert outcome == ("passed" if complete else "incomplete")
    assert verify.required_selection_complete(suites) is complete
    assert verify.has_complete_suite_results(suites) is complete
    if interrupted:
        assert unchanged[0] in scope["unfinished"]


@pytest.mark.parametrize("caller", ["implement", "critic"])
@pytest.mark.parametrize("interrupted", [False, True])
def test_stage_commands_require_unchanged_cases_before_accepting_evidence(
    finish_workspace: state.Workspace,
    delivery_clock: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caller: str,
    interrupted: bool,
) -> None:
    ws = finish_workspace
    root = ws.root
    original = "def test_changed():\n    pass\n\ndef test_unchanged():\n    pass\n"
    module = write_test(root, original)
    source = "backend/domain/value.py"
    (root / source).parent.mkdir(parents=True, exist_ok=True)
    (root / source).write_text("VALUE = 0\n")
    if caller == "critic":
        ws = _code_review_run(ws)
    commit_all(root)
    advance_default_branch(root)
    decision = selection(
        root, [module], changed=(module, source), selector=verify.CHANGE_SELECTOR
    )
    (root / module).write_text(original.replace("    pass", "    assert True", 1))
    (root / source).write_text("VALUE = 1\n")
    _, registry, _, costs = delivery_clock
    changed, unchanged = module + "::test_changed", module + "::test_unchanged"
    registry[module] = [changed, unchanged]
    if interrupted:
        costs[unchanged] = 301
    monkeypatch.setattr(verify, "_select_cases_of_change", lambda *args: decision)
    monkeypatch.setattr(verify, "_select_cases_of_feature", lambda *args: decision)
    monkeypatch.setattr(
        verify,
        "derive_change_selection",
        lambda *args: verify.ChangeSelection("selected", decision, {"unit": [module]}),
    )
    if caller == "implement":
        end_phase(ws)
    status = debug(
        state.load(root, ws.slug), *(["--feature"] if caller == "critic" else [])
    )
    entry = entries(ws)[-1]
    assert status == (1 if interrupted else 0), capsys.readouterr().out
    assert entry["required_selection_complete"] is (not interrupted)
    assert set(entry["suites"]["unit"]["required_ids"]) == {changed, unchanged}
    if caller == "implement":
        assert finish_phase(state.load(root, ws.slug)) == (1 if interrupted else 0)
    else:
        report = ws.directory / "code-review.md"
        report.write_text(
            "### F1 — High — Missing test evidence\n\n"
            f"Verification run: {entry['seq']}\n"
        )
        problems = verify.missing_evidence_citation_problems(
            ws,
            report.relative_to(root).as_posix(),
            "code-review",
            entry["started"],
            entry["finished"],
        )
        assert bool(problems) is (not interrupted)


def test_a_feature_verification_that_a_test_kills_is_incomplete(
    debug_workspace: state.Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = _code_review_run(debug_workspace)
    root = ws.root
    monkeypatch.delenv(verify.RECORDED_RUN_VARIABLE, raising=False)
    write_test(
        root,
        "def test_failure():\n    import os\n    os._exit(3)\n",
        "test_failure.py",
    )
    (root / "backend/tests/integration").mkdir()
    write_test(root, "def test_later():\n    pass\n", "integration/test_later.py")
    commit_all(root)

    report = verify.run_debug_cases(ws, [], feature=True)

    assert report is not None
    assert report.result == "incomplete"
    assert report.required_selection_complete is False
    [entry] = entries(ws)
    assert not entry["suites"]["unit"]["cases"]
    assert not entry["suites"]["integration"]["cases"]


@pytest.mark.parametrize("shared_change", ["none", "string", "statement", "fixture"])
def test_test_body_selection_preserves_shared_values_and_statement_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shared_change: str
) -> None:
    path = "packages/adlc/tests/test_subject.py"
    shared = 'VALUE = "a  b"\nother = 1\nvalue = 1\n+other\n'
    # The name of a test, but a fixture: a change to it reaches other tests.
    fixture = (
        "if other:\n    from pytest import fixture as fx\n\n"
        "@fx\ndef test_data():\n    return 1\n"
    )
    old = (
        "# coding: utf-8\n"
        + shared
        + "\n"
        + fixture
        + "\n\ndef test_existing():\n    assert VALUE\n"
    )
    new = old + "\n\ndef test_added():\n    assert VALUE == 'a  b'\n"
    if shared_change == "string":
        new = new.replace('VALUE = "a  b"', 'VALUE = "a b"')
    elif shared_change == "statement":
        new = new.replace("value = 1\n+other", "value = 1 + other")
    elif shared_change == "fixture":
        new = new.replace("return 1", "return 2")
    current = tmp_path / path
    current.parent.mkdir(parents=True)
    current.write_text(new)
    monkeypatch.setattr(
        affected.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, stdout=old),
    )
    edits = affected.find_isolated_test_edits(tmp_path, path, "base")
    assert edits == ({"test_added"} if shared_change == "none" else None)
