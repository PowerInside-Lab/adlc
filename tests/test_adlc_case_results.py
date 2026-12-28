"""Real pytest processes prove collection, case repair, and incomplete evidence.

The debug-run tests at the end start the same processes through
`./adlc verify <slug> --debug` in a repository with a saved workspace and an
open stage run, and read the entry and the wait row the command wrote.
"""

from __future__ import annotations

import ast
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
import yaml
from _lifecycle_double import LEAD_CALLER, lead_session, move_lead, own_feature

from _repo import PACKAGE_ROOT, REPO_ROOT, SRC_ROOT, write_fixture_test_map
from adlc import (
    affected,
    brief,
    config,
    control,
    documents,
    heavy_run,
    kpi,
    lifecycle,
    linear,
    policy,
    reach,
    regression,
    resources,
    state,
    verify,
    workspace,
)
from adlc.state import StateError, Workspace


@pytest.mark.parametrize("test_map", ["missing", "empty", "configured"])
def test_missing_reach_map_executes_eligible_units_and_rejects_a_narrowed_pass(
    case_repository: Path, test_map: str
) -> None:
    """Keep-list items 3 and 6; setup audit section 6: an absent map must
    expose a failing unit without starting excluded or opt-in tests."""
    root = case_repository
    passing = "project/test_pass.py"
    failing = "project/test_fail.py"
    files = {
        passing: "def test_pass():\n    pass\n",
        failing: "from pathlib import Path\ndef test_fail():\n    Path('execution.log').touch()\n    assert False\n",
        "paid/test_paid.py": "raise AssertionError('paid module was imported')\n",
        "project/test_slow.py": "import pytest\npytestmark = pytest.mark.slow\ndef test_slow():\n    raise AssertionError('opt-in case ran')\n",
        "docs/features/old/test_record.py": "raise AssertionError('record was imported')\n",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    with (root / ".gitignore").open("a") as output:
        output.write("execution.log\n")
    cfg_path = root / ".adlc/config.yml"
    cfg = yaml.safe_load(cfg_path.read_text())
    cfg["pytest_direct_opt_ins"] = {"paths": ["paid/"]}
    cfg_path.write_text(yaml.safe_dump(cfg))
    mapping = root / ".adlc/test-map.yml"
    if test_map == "missing":
        mapping.unlink()
    elif test_map == "empty":
        mapping.write_text("")
    else:
        mapping.write_text(yaml.safe_dump({
            "version": 1, "test_trees": ["project/", "paid/"],
            "excluded_test_trees": ["paid/"],
        }))
    commit_all(root)
    reach.write(root, reach.ReachMap(head=state.head(root), recorded="", modules={passing: frozenset()}))
    decision = selection(root, [passing])
    old_selection = verify._delivery_selection(root, "fixture", decision)
    suites, result, checks = verify.run_selected_cases(root, "fixture", decision, [], "reach")
    assert result == "passed", [check.tail for check in checks]
    prior = record(root, suites, 1, result)
    assert failing not in suites["unit"]["required_subjects"]

    reach.map_path(root).unlink()
    assert not verify.has_delivery_policy(prior, root=root, decision=decision)
    assert not verify._same_delivery_selection(old_selection, verify._delivery_selection(root, "fixture", decision))
    suites, result, checks = verify.run_selected_cases(root, "fixture", decision, [prior], "reach")
    assert result == "failed", [check.tail for check in checks]
    assert (root / "execution.log").exists()
    assert suites["unit"]["cases"][failing + "::test_fail"]["outcome"] == "failed"
    assert not suites["integration"]["cases"]
    assert not suites["adlc"]["cases"]

    (root / failing).write_text("def test_fail():\n    pass\n")
    suites, result, checks = verify.run_selected_cases(root, "fixture", decision, [], "reach")
    assert result == "passed", [check.tail for check in checks]
    assert {passing, failing} <= set(suites["unit"]["required_subjects"])
    assert suites["unit"]["cases"][failing + "::test_fail"]["outcome"] == "passed"


@pytest.fixture(scope="module")
def case_git(
    tmp_path_factory: pytest.TempPathFactory,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> Path:
    """Each case owns a copy of the same prepared initial Git history."""
    built = tmp_path_factory.mktemp("case-git")
    clone_repository(git_template, built)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "--allow-empty",
            "-qm",
            "base",
        ],
        cwd=built,
        check=True,
    )
    return built


@pytest.fixture
def case_repository(
    tmp_path: Path,
    repo_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_git: Path,
    clone_repository: Callable[[Path, Path], None],
) -> Path:
    # These miniature integration modules exercise the recorder without a DB.
    monkeypatch.setattr(regression, "_test_server_problem", lambda root: "")
    clone_repository(case_git, tmp_path)
    (tmp_path / "tools").mkdir()
    import shlex

    (tmp_path / ".venv/bin").mkdir(parents=True)
    venv_python = tmp_path / ".venv/bin/python"
    venv_python.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8"
    )
    venv_python.chmod(0o755)
    (tmp_path / ".gitignore").write_text(
        "__pycache__/\n.pytest_cache/\n.adlc-locks/\n.venv/\n.adlc-cache/\n"
        ".driver.json\n.driver.lock\n.lead.json\n"
    )
    (tmp_path / "backend/tests").mkdir(parents=True, exist_ok=True)
    write_settings(tmp_path)
    spare = tmp_path / "tests/test_adlc_unselected.py"
    spare.parent.mkdir(parents=True, exist_ok=True)
    spare.write_text("def test_unselected():\n    pass\n")
    reach.write(tmp_path, reach.ReachMap(head="", recorded="", modules={"backend/tests/integration/test_previous.py": frozenset()}))
    monkeypatch.setenv("PYTHONPATH", str(SRC_ROOT))
    monkeypatch.setenv("CASE_WORKERS", "0")
    return tmp_path


def write_settings(
    root: Path,
    unit: tuple[str, ...] = (),
    adlc: tuple[str, ...] = (),
) -> None:
    """The delivery check's configuration of a fixture repository; its smoke
    lists are empty unless a test names modules it wrote."""
    write_fixture_test_map(
        root,
        smoke={
            "adlc": list(adlc),
            "application": list(unit),
        },
        batch_features=3,
        evening_hour=23,
    )


def write_test(root: Path, text: str, name: str = "test_cases.py") -> str:
    module = "backend/tests/" + name
    (root / module).write_text(text, encoding="utf-8")
    return module


def selection(root: Path, modules: list[str], **kwargs: Any) -> affected.Decision:
    """A decision whose modules a final run requires: a delivery check runs
    required work only, so the fixture names each module a qualified reader
    unless the test states the change set."""
    if "changed" not in kwargs:
        kwargs.setdefault("qualified_readers", tuple(modules))
    return affected.Decision(
        (),
        "fixture module bound",
        tuple(modules),
        unit_narrowed=True,
        integration_narrowed=True,
        baseline=subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True
        ).strip(),
        **kwargs,
    )


def record(
    root: Path, suites: dict[str, Any], seq: int, outcome: str
) -> dict[str, Any]:
    tree = affected.tree_hash(root, "fixture")
    report = verify.Report(
        [],
        "head",
        "finished",
        [],
        tree_before=tree,
        tree_after=tree,
        scope="final",
        final_result=outcome,
        suites=suites,
    )
    entry = verify._record_entry(report, seq)
    return workspace.parse_verification(verify._records_text([entry]))["runs"][0]


def profile_fixture() -> dict[str, Any]:
    return {
        "runtime": {
            "implementation": "CPython",
            "version": "3.13",
            "system": "fixture",
            "architecture": "fixture",
            "distributions": "a" * 64,
        },
        "options": "b" * 64,
        "configuration": "c" * 64,
        "plugins": ["pytest", "fixture_plugin"],
        "workers": 0,
        "mode": "serial",
        "distribution": "no",
        "selection": {"keyword": "", "marker": "not slow"},
        "runner": {"ENVIRONMENT": "test", "DEBUG": "False"},
    }


def prove_fixture_run(run: dict[str, Any], seq: int = 1) -> dict[str, Any]:
    """Provide explicit original execution evidence for synthetic tree tests."""
    run["seq"] = seq
    run["execution_profiles"] = {"p1": profile_fixture()}
    for suite in run["suites"].values():
        suite["ids"] = list(suite["cases"])
        for case in suite["cases"].values():
            case.update(
                origin_run=seq,
                invocation="p1",
                retained=False,
                phases={
                    phase: {"outcome": "passed", "seconds": 0, "xfail": False}
                    for phase in ("setup", "call", "teardown")
                },
            )
    return run


def test_complete_outcomes_include_setup_teardown_skip_and_xfail(
    case_repository: Path,
) -> None:
    root = case_repository
    module = write_test(
        root,
        """import pytest
@pytest.fixture
def setup_error():
    assert False
@pytest.fixture
def teardown_error():
    yield
    assert False
def test_setup(setup_error):
    pass
def test_teardown(teardown_error):
    pass
@pytest.mark.skip(reason="fixture")
def test_skip():
    pass
@pytest.mark.xfail(reason="fixture")
def test_xfail():
    assert False
@pytest.mark.xfail(reason="fixture")
def test_xpass():
    pass
""",
    )
    suites, outcome, _ = verify.run_selected_cases(
        root, "fixture", selection(root, [module]), [], "reach"
    )
    assert outcome == "failed"
    assert {
        node.rsplit("::", 1)[1]: value["outcome"]
        for node, value in suites["unit"]["cases"].items()
    } == {
        "test_setup": "error",
        "test_teardown": "error",
        "test_skip": "skipped",
        "test_xfail": "xfailed",
        "test_xpass": "xpassed",
    }


def test_exit_first_keeps_unfinished_cases_pending(
    case_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CASE_EXTRA_ARGS", "-x")
    root = case_repository
    module = write_test(
        root, "def test_first():\n    assert False\ndef test_later():\n    pass\n"
    )
    suites, outcome, _ = verify.run_selected_cases(
        root, "fixture", selection(root, [module]), [], "reach"
    )
    assert outcome == "failed"
    assert suites["unit"]["cases"][module + "::test_first"]["outcome"] == "failed"
    assert suites["unit"]["pending"] == [module + "::test_later"]


def test_collection_failure_starts_no_execution(case_repository: Path) -> None:
    root = case_repository
    good = write_test(root, "def test_pass():\n    pass\n")
    bad = write_test(root, "syntax ???", "test_broken.py")
    suites, outcome, checks = verify.run_selected_cases(
        root, "fixture", selection(root, [good, bad]), [], "reach"
    )
    assert outcome == "incomplete"
    assert all(check.name == "collection" for check in checks)
    assert suites["unit"]["cases"] == {}


def test_an_unresolved_baseline_stops_the_delivery_check_before_collection(
    case_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R3: no suite is deferred for an unresolved baseline or target; the
    check starts no pytest process and is incomplete."""
    root = case_repository
    module = write_test(root, "def test_pass():\n    pass\n")
    monkeypatch.setattr(
        verify, "run_check", lambda *args, **kwargs: pytest.fail("pytest started")
    )
    suites, outcome, checks = verify.run_selected_cases(
        root,
        "fixture",
        replace(selection(root, [module]), baseline="unresolved"),
        [],
        "reach",
    )
    assert outcome == "incomplete"
    assert {scope["status"] for scope in suites.values()} == {"unresolved"}
    assert checks[0].skipped


@pytest.mark.parametrize(
    ("problem", "deferring", "paths"),
    [
        (
            "unresolved: no reader bound for backend/app.py",
            (),
            ["backend/app.py", "conftest.py", "backend/tests/test_changed.py"],
        ),
        (
            "whole-tier-required: shared runner or session input changed",
            ("conftest.py",),
            ["conftest.py"],
        ),
    ],
)
def test_a_suite_with_no_bound_is_deferred_to_its_changed_tests_and_smoke_set(
    case_repository: Path,
    problem: str,
    deferring: tuple[str, ...],
    paths: list[str],
) -> None:
    """R2, cases 6 and 7: the delivery check does not stop. The suite runs its
    changed test modules and its smoke set, names the selector's reason and
    the paths that triggered it, and counts as complete evidence; an
    unchanged module outside both sets never runs."""
    root = case_repository
    smoke = write_test(root, "def test_smoke():\n    pass\n", "test_smoke.py")
    changed = write_test(root, "def test_changed():\n    pass\n", "test_changed.py")
    write_test(root, "def test_other():\n    pass\n", "test_other.py")
    write_settings(root, unit=(smoke,))
    decision = selection(
        root,
        [],
        suite_problems={"unit": problem},
        deferring_paths={"unit": deferring} if deferring else {},
        changed=("backend/app.py", "conftest.py", changed),
    )
    suites, outcome, checks = verify.run_selected_cases(
        root, "fixture", decision, [], "reach"
    )
    assert outcome == "passed", [check.tail for check in checks]
    unit = suites["unit"]
    assert (unit["status"], unit["reason"], unit["paths"]) == (
        "deferred",
        problem,
        paths,
    )
    assert sorted(unit["cases"]) == [
        changed + "::test_changed",
        smoke + "::test_smoke",
    ]
    assert verify.has_complete_suite_results(suites)


def test_an_application_change_runs_the_inventory_tests_in_its_unit_smoke_set(
    case_repository: Path,
) -> None:
    """LT-97: an application change runs configured unit smoke modules so
    whole-application inventory checks are never skipped by bounded selection."""
    inventory = write_test(
        case_repository, "def test_inventory():\n    pass\n", "test_inventory.py"
    )
    write_settings(case_repository, unit=(inventory,))
    smoke = regression.load(case_repository).smoke["unit"]

    assert inventory in smoke
    assert (
        affected.test_group_for(["backend/api/admin.py"], root=case_repository)
        == "application"
    )
    assert "unit" in verify.SMOKE_SUITES["application"]
    assert (case_repository / inventory).is_file()


@pytest.mark.parametrize("deferred", [False, True], ids=["bounded", "deferred"])
def test_a_migration_always_runs_the_platform_harness_check(
    case_repository: Path, deferred: bool
) -> None:
    """The check of the migration chain runs whatever the selection, the
    prediction leaves out."""
    root = case_repository
    (root / "backend/tests/integration").mkdir()
    harness = config.load_test_map(root).schema_trees.migration_check
    (root / harness).write_text("def test_chain():\n    pass\n", encoding="utf-8")
    smoke = write_test(root, "def test_smoke():\n    pass\n", "test_smoke.py")
    write_settings(root, unit=(smoke,))
    decision = selection(
        root,
        [],
        changed=("backend/alembic/versions/001_x.py",),
        **(
            {
                "suite_problems": {"integration": "unresolved: names no known table"},
                "deferring_paths": {
                    "integration": ("backend/alembic/versions/001_x.py",)
                },
            }
            if deferred
            else {}
        ),
    )

    suites, outcome, _ = verify.run_selected_cases(
        root, "fixture", decision, [], "reach"
    )

    assert outcome == "passed"
    assert list(suites["integration"]["cases"]) == [harness + "::test_chain"]
    assert suites["integration"]["status"] == ("deferred" if deferred else "bounded")


def test_a_failed_case_of_a_deferred_suite_fails_the_delivery_check(
    case_repository: Path,
) -> None:
    """R3, case 8: a deferred suite still blocks on its own failed case."""
    root = case_repository
    changed = write_test(root, "def test_changed():\n    assert False\n")
    decision = selection(
        root,
        [],
        suite_problems={"unit": "whole-tier-required: shared input"},
        changed=(changed,),
    )
    suites, outcome, checks = verify.run_selected_cases(
        root, "fixture", decision, [], "reach"
    )
    assert outcome == "failed"
    assert suites["unit"]["status"] == "deferred"
    assert checks[-1].failed_tests == [changed + "::test_changed"]




def test_partial_events_and_unexpected_ids_do_not_fabricate_passes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events"
    node = "backend/tests/test_fixture.py::test_one"
    events = [
        {
            "kind": "phase",
            "id": node,
            "phase": phase,
            "outcome": "passed",
            "xfail": False,
            "seconds": 0.1,
        }
        for phase in ("setup", "call")
    ]
    path.write_text("".join(json.dumps(event) + "\n" for event in events) + '{"kind":')
    assert verify.read_pytest_case_events(path, [node])["cases"] == {}
    assert not verify.read_pytest_case_events(path, [node])["valid"]
    path.write_text(
        "".join(
            json.dumps(event) + "\n"
            for event in [*events, {**events[0], "phase": "teardown"}]
        )
    )
    assert (
        verify.read_pytest_case_events(path, [node])["cases"][node]["outcome"]
        == "passed"
    )
    assert not verify.read_pytest_case_events(path, [node])["session"]
    assert not verify.read_pytest_case_events(path, ["other.py::test_other"])["valid"]


def test_killed_child_preserves_completed_cases_and_unfinished_obligations(
    case_repository: Path,
) -> None:
    root = case_repository
    module = write_test(
        root,
        "import os\ndef test_completed():\n    pass\ndef test_killed():\n    os._exit(7)\n",
    )
    suites, outcome, _ = verify.run_selected_cases(
        root, "fixture", selection(root, [module]), [], "reach"
    )
    assert outcome == "incomplete"
    assert suites["unit"]["cases"][module + "::test_completed"]["outcome"] == "passed"
    assert suites["unit"]["pending"] == [module + "::test_killed"]


@pytest.mark.parametrize(
    "changed",
    [
        "src/adlc/resources/pytest_plugin/adlc_pytest_plugin.py",
        "src/adlc/resources/pytest_plugin/_adlc_pth_boot.py",
    ],
)
def test_an_edit_to_a_module_the_pytest_startup_loads_retains_no_application_pass(
    case_repository: Path, changed: str
) -> None:
    """The process of an application case loads the standalone pytest plugin
    before the case runs. An edit to a plugin resource file can break the case,
    so its earlier pass is not retained."""
    root = case_repository
    (root / changed).parent.mkdir(parents=True, exist_ok=True)
    (root / changed).write_text("FIRST = 1\n", encoding="utf-8")
    origin = affected.tree_hash(root, "fixture")
    node = "backend/tests/test_cases.py::test_stable"
    prior = {
        "scope": "final",
        "tree_before": origin,
        "tree_after": origin,
        "suites": {
            "unit": {"cases": {node: {"outcome": "passed", "origin_tree": origin}}}
        },
    }
    prove_fixture_run(prior)
    (root / changed).write_text("SECOND = 2\n", encoding="utf-8")
    tree = affected.tree_hash(root, "fixture")
    assert origin != tree
    retained = verify.retain_completed_case(
        verify.GitChangeFacts(root),
        "unit",
        node,
        [prior],
        tree,
        current_profile=profile_fixture(),
    )
    assert retained is None


STARTUP_MODULE = "src/adlc/resources/pytest_plugin/adlc_pytest_plugin.py"
STARTUP_NODE = "backend/tests/test_cases.py::test_stable"


def startup_tree(root: Path, text: str) -> str:
    """The tree after the pytest startup module, which reaches every
    application case, holds `text`."""
    (root / STARTUP_MODULE).parent.mkdir(parents=True, exist_ok=True)
    (root / STARTUP_MODULE).write_text(text, encoding="utf-8")
    return affected.tree_hash(root, "fixture")


def feature_prior(origin: str, base: str) -> dict[str, Any]:
    """A `--debug --feature` run that passed the case on `origin`, whose merge
    base was `base`."""
    prior: dict[str, Any] = {
        "seq": 1,
        "scope": "debug",
        "tree_before": origin,
        "tree_after": origin,
        "selection_base": base,
        "suites": {
            "unit": {
                "cases": {
                    STARTUP_NODE: {
                        "outcome": "passed",
                        "origin_run": 1,
                        "origin_tree": origin,
                    }
                }
            }
        },
        "feature_reader_modules": [],
    }
    return prove_fixture_run(prior)


def retain_for_feature(
    root: Path,
    prior: dict[str, Any],
    tree: str,
    changed: tuple[str, ...] = (),
    feature: bool = True,
    scope: str = "debug",
) -> dict[str, Any] | None:
    return verify.retain_completed_case(
        verify.GitChangeFacts(root),
        "unit",
        STARTUP_NODE,
        [prior],
        tree,
        scope=scope,
        feature_change=selection(root, [], changed=changed) if feature else None,
        current_profile=profile_fixture(),
    )


def test_a_delivery_check_retains_no_case_that_a_default_branch_change_reaches(
    case_repository: Path,
) -> None:
    """A debug feature run discounts a change that only the default branch
    made; the delivery check does not, so it tests the merged tree's case."""
    root = case_repository
    origin = startup_tree(root, "FIRST = 1\n")
    prior = feature_prior(origin, origin)
    tree = startup_tree(root, "SECOND = 2\n")
    assert retain_for_feature(root, prior, tree, feature=False) is None
    assert retain_for_feature(root, prior, tree, scope="final") is None
    assert retain_for_feature(root, prior, tree, scope="debug") is not None


def test_a_merge_of_main_that_changes_a_path_the_feature_changed_discards_the_case(
    case_repository: Path,
) -> None:
    root = case_repository
    origin = startup_tree(root, "FIRST = 1\n")
    prior = feature_prior(origin, origin)
    tree = startup_tree(root, "SECOND = 2\n")
    assert retain_for_feature(root, prior, tree, changed=(STARTUP_MODULE,)) is None


def test_a_feature_change_at_the_earlier_tested_tree_still_discards_the_case(
    case_repository: Path,
) -> None:
    """The feature changed the path from its merge base to the tested tree, and
    only the default branch changed it again afterwards."""
    root = case_repository
    base = startup_tree(root, "ZERO = 0\n")
    origin = startup_tree(root, "FIRST = 1\n")
    prior = feature_prior(origin, base)
    tree = startup_tree(root, "SECOND = 2\n")
    assert retain_for_feature(root, prior, tree) is None


def test_a_change_to_adlc_code_ends_each_retained_adlc_pass(
    case_repository: Path,
) -> None:
    """No reader bound exists for the ADLC suite, so a change to ADLC code
    ends the pass of each ADLC test module, whatever its import distance. A
    feature check then runs the changed ADLC test modules again."""
    root = case_repository
    scripts, tests = "src/adlc/", "tests/"
    sources = {
        scripts + "near.py": "VALUE = 1\n",
        scripts + "bridge.py": "from adlc.near import VALUE\ndef test_case():\n    assert VALUE\n",
        scripts + "outer.py": "from adlc.bridge import VALUE\ndef test_case():\n    assert VALUE\n",
        tests + "test_adlc_direct.py": "from adlc.near import VALUE\ndef test_case():\n    assert VALUE\n",
        tests + "test_adlc_bridge.py": "from adlc.bridge import VALUE\ndef test_case():\n    assert VALUE\n",
        tests + "test_adlc_outer.py": "from adlc.outer import VALUE\ndef test_case():\n    assert VALUE\n",
    }
    for path, text in sources.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    origin = affected.tree_hash(root, "fixture")
    nodes = {
        distance: f"{tests}test_adlc_{name}.py::test_case"
        for distance, name in enumerate(("direct", "bridge", "outer"))
    }
    prior = prove_fixture_run(
        {
            "scope": "debug",
            "tree_before": origin,
            "tree_after": origin,
            "selection_base": origin,
            "suites": {
                "unit": {
                    "cases": {
                        node: {"outcome": "passed", "origin_tree": origin}
                        for node in nodes.values()
                    }
                }
            },
        }
    )
    (root / (scripts + "near.py")).write_text("VALUE = 2\n")
    tree = affected.tree_hash(root, "fixture")
    kept = {
        distance: verify.retain_completed_case(
            verify.GitChangeFacts(root),
            "unit",
            node,
            [prior],
            tree,
            scope="debug",
            current_profile=profile_fixture(),
        )
        is not None
        for distance, node in nodes.items()
    }
    assert kept == {0: False, 1: False, 2: False}




# --- the case decision on data ------------------------------------------------------
# `verify.decide_cases` decides from saved runs, collected ids, and change facts what
# earlier outcomes are retained, what must run, and whether the run waits. These
# cases give it dictionaries: no repository, no pytest, no process.

ORIGIN = "a" * 40
NOW = "b" * 40
DATA_MODULE = "backend/tests/test_cases.py"
OTHER_MODULE = "backend/tests/test_other.py"
CURRENT = object()  # the profile that the saved runs used


@dataclass
class DataFacts:
    """`verify.ChangeFacts` answered from dictionaries.

    `changed` are the paths that differ from the tested tree, `reached` the
    cases they reach, and `unbounded` says that the suite has no reader bound,
    so every change reaches every case. `calls` keeps what the decision asked.
    """

    trees: set[str] = field(default_factory=lambda: {ORIGIN})
    changed: tuple[str, ...] = ()
    reached: set[str] = field(default_factory=set)
    unbounded: bool = False
    calls: list[dict[str, Any]] = field(default_factory=list)
    root: Path = REPO_ROOT

    def is_tree(self, tree: str) -> bool:
        return tree in self.trees

    def audit_inputs(self, node: str, tree: str) -> dict[str, str] | None:
        return {}

    def inventory_present(self, path: str) -> bool:
        return False

    def retention_change(
        self,
        run: dict[str, Any],
        tree: str,
        *,
        scope: str,
        feature_change: affected.Decision | None,
        adlc_only: bool,
        include_prior: bool = True,
    ) -> tuple[affected.Decision, list[str], int]:
        self.calls.append(
            {
                "scope": scope,
                "feature_change": feature_change,
                "include_prior": include_prior,
            }
        )
        return affected.Decision((), "data"), list(self.changed), 0

    def source_audits(self) -> dict[str, tuple[str, ...]]:
        return {"all": (), "adlc": ()}

    def reads_change(
        self,
        suite: str,
        node: str,
        decision: affected.Decision,
        paths: tuple[str, ...],
        origin: str,
    ) -> bool:
        return self.unbounded or node in self.reached


def case_ids(*names: str, module: str = DATA_MODULE) -> list[str]:
    return [f"{module}::{name}" for name in names]


def data_run(
    seq: int,
    cases: dict[str, str],
    *,
    scope: str = "final",
    tree: str = ORIGIN,
    **suite: Any,
) -> dict[str, Any]:
    """A saved run of the unit suite on `tree`; `cases` maps a case id to its
    outcome, and `suite` adds `failures` or `unfinished`."""
    return prove_fixture_run(
        {
            "scope": scope,
            "tree_before": tree,
            "tree_after": tree,
            "suites": {
                "unit": {
                    "cases": {
                        node: {"outcome": outcome, "origin_tree": tree}
                        for node, outcome in cases.items()
                    },
                    **suite,
                }
            },
        },
        seq,
    )


def decide(
    ids: list[str],
    runs: list[dict[str, Any]],
    facts: DataFacts | None = None,
    *,
    tree: str = ORIGIN,
    scope: str = "final",
    profile: Any = CURRENT,
    complete: bool = True,
    feature: affected.Decision | None = None,
) -> verify.CaseDecision:
    """What the recorder keeps and runs for the unit suite `ids`."""
    if profile is CURRENT:
        profile = profile_fixture()
    collected = verify.SuiteCases(
        tuple(ids), complete, {node.split("::", 1)[0]: profile for node in ids}
    )
    change = verify.CaseChange(tree, scope, feature, facts or DataFacts())
    return verify.decide_cases({"unit": collected}, runs, change)


def test_a_module_with_no_saved_run_is_pending_and_the_selection_waits() -> None:
    kept = case_ids("test_one", "test_two")
    new = case_ids("test_one", "test_two", module=OTHER_MODULE)
    runs = [data_run(1, dict.fromkeys(kept, "passed"))]
    decision = decide([*kept, *new], runs)
    assert sorted(decision.retained["unit"]) == kept
    assert decision.pending["unit"] == new
    assert decision.waits


@pytest.mark.parametrize(
    "change",
    ["new-case", "edited-case", "execution-setting", "failed", "unfinished"],
)
def test_a_case_that_the_records_do_not_keep_is_pending_and_the_selection_waits(
    change: str,
) -> None:
    one, two, three = case_ids("test_one", "test_two", "test_three")
    runs = [data_run(1, {one: "passed", two: "passed"})]
    ids, facts, tree, profile = [one, two], DataFacts(), ORIGIN, CURRENT
    expected = [one]
    if change == "new-case":
        ids, expected = [one, two, three], [three]
    elif change == "edited-case":
        facts, tree = DataFacts(changed=(DATA_MODULE,), reached={one}), NOW
    elif change == "execution-setting":
        profile, expected = {**profile_fixture(), "options": "e" * 64}, [one, two]
    elif change == "failed":
        runs.append(data_run(2, {}, failures={one: {"outcome": "failed"}}))
    else:
        runs.append(data_run(2, {}, unfinished=[one]))
    decision = decide(ids, runs, facts, tree=tree, profile=profile)
    assert decision.pending["unit"] == expected
    assert sorted(decision.retained["unit"]) == sorted(set(ids) - set(expected))
    assert decision.waits


def test_after_a_repair_only_the_edited_new_and_failed_cases_are_pending() -> None:
    kept, edited, failed, new = case_ids(
        "test_kept", "test_edited", "test_failed", "test_new"
    )
    [smoke] = case_ids("test_smoke", module=OTHER_MODULE)
    runs = [
        data_run(
            1, {kept: "passed", edited: "passed", failed: "failed", smoke: "passed"}
        )
    ]
    facts = DataFacts(changed=(DATA_MODULE,), reached={edited})
    decision = decide([kept, edited, failed, new, smoke], runs, facts, tree=NOW)
    assert decision.pending["unit"] == [edited, failed, new]
    assert {
        node: case["origin_run"] for node, case in decision.retained["unit"].items()
    } == {kept: 1, smoke: 1}


def test_renamed_and_new_ids_are_pending_and_a_stable_id_is_retained() -> None:
    old = case_ids("test_parameters[1]", "test_parameters[2]", "test_stable")
    renamed = case_ids("test_renamed[2]", "test_renamed[3]")
    [stable] = case_ids("test_stable")
    runs = [data_run(1, dict.fromkeys(old, "passed"))]
    facts = DataFacts(changed=(DATA_MODULE,), reached=set(renamed))
    decision = decide([*renamed, stable], runs, facts, tree=NOW)
    assert decision.pending["unit"] == renamed
    assert list(decision.retained["unit"]) == [stable]


@pytest.mark.parametrize(
    ("recorded", "asked", "profile"),
    [
        pytest.param("debug", "final", None, id="no-current-profile"),
        pytest.param("base", "debug", CURRENT, id="base-by-debug"),
        pytest.param("base", "final", CURRENT, id="base-by-final"),
        pytest.param("debug", "base", CURRENT, id="debug-by-base"),
    ],
)
def test_no_selection_retains_a_base_pass_or_a_pass_without_a_current_profile(
    recorded: str, asked: str, profile: Any
) -> None:
    [node] = case_ids("test_passes")
    runs = [data_run(1, {node: "passed"}, scope=recorded)]
    decision = decide([node], runs, scope=asked, profile=profile)
    assert node not in decision.retained["unit"]
    assert node in decision.pending["unit"]


@pytest.mark.parametrize(
    "scopes", [("debug", "debug"), ("final", "final"), ("debug", "final")]
)
def test_a_case_keeps_its_original_profile_across_three_hops(
    scopes: tuple[str, str],
) -> None:
    nodes = case_ids("test_case[1]", "test_case[2]")
    original = data_run(1, dict.fromkeys(nodes, "passed"), scope=scopes[0])
    runs = [original]
    for seq in (2, 3):
        decision = decide(nodes, runs, scope=scopes[1])
        assert not decision.pending["unit"] and not decision.waits
        for node, case in decision.retained["unit"].items():
            assert case["retained"] and case["origin_run"] == 1
            assert (
                case["invocation"]
                == original["suites"]["unit"]["cases"][node]["invocation"]
            )
        runs.append(
            {
                "seq": seq,
                "scope": scopes[1],
                "tree_before": ORIGIN,
                "tree_after": ORIGIN,
                "suites": {"unit": {"cases": decision.retained["unit"]}},
            }
        )
    del original["execution_profiles"]
    decision = decide(nodes, runs)
    assert decision.pending["unit"] == nodes and decision.waits
    assert not decision.retained["unit"]


@pytest.mark.parametrize("source_scope", ["debug", "final"])
def test_an_abrupt_partial_run_keeps_its_completed_case_and_not_the_unfinished_one(
    source_scope: str,
) -> None:
    done, stopped = case_ids("test_a", "test_b")
    run = data_run(1, {done: "passed"}, scope=source_scope, unfinished=[stopped])
    facts = DataFacts(changed=(DATA_MODULE,), reached={stopped})
    decision = decide([done, stopped], [run], facts, tree=NOW)
    assert list(decision.retained["unit"]) == [done]
    assert decision.retained["unit"][done]["invocation"] in run["execution_profiles"]
    assert decision.pending["unit"] == [stopped] and decision.waits


# The questions that a checkout answers, with no process: which cases an edit
# reaches, from the files of a fixture repository and its Git history.


def reached_cases(root: Path, module: str, origin: str, nodes: list[str]) -> list[str]:
    facts = verify.GitChangeFacts(root)
    decision = selection(root, [module], changed=(module,))
    return [
        node
        for node in nodes
        if facts.reads_change("unit", node, decision, (module,), origin)
    ]


def test_delivery_keeps_the_whole_qualified_reader_after_an_isolated_edit(
    case_repository: Path,
) -> None:
    root = case_repository
    source = "def test_edited():\n    assert 1 > 0\n\ndef test_other():\n    pass\n"
    reader = write_test(root, source, "test_reader.py")
    ordinary = write_test(root, source, "test_ordinary.py")
    commit_all(root)
    decision = selection(
        root,
        [reader, ordinary],
        changed=(reader, ordinary),
        qualified_readers=(reader,),
    )
    for module in (reader, ordinary):
        (root / module).write_text(source.replace("1 > 0", "1 >= 0"))

    suites, result, _ = verify.run_selected_cases(
        root, "fixture", decision, [], "reach"
    )

    assert result == "passed"
    assert {
        node
        for node, case in suites["unit"]["cases"].items()
        if case["outcome"] == "passed"
    } == {reader + "::test_edited", reader + "::test_other", ordinary + "::test_edited"}
    assert verify.has_delivery_policy(
        {"suites": suites, "test_group": decision.test_group},
        root,
        decision=decision,
    )


@pytest.mark.parametrize(
    ("source", "edit"),
    [
        pytest.param(
            "def helper():\n    return True\ndef test_one():\n    assert helper()\n"
            "def test_two():\n    assert helper()\n",
            "return True",
            id="shared-helper",
        ),
        pytest.param(
            "def test_changed():\n    return True\n\n"
            "def test_reader():\n    assert test_changed()\n",
            "return True",
            id="test-called-by-another",
        ),
    ],
)
def test_an_edit_that_other_cases_call_reaches_each_of_them(
    case_repository: Path, source: str, edit: str
) -> None:
    root = case_repository
    module = write_test(root, source)
    origin = affected.tree_hash(root, "fixture")
    write_test(root, source.replace(edit, "return False"))
    nodes = [
        f"{module}::{name}"
        for name in ("test_one", "test_two", "test_changed", "test_reader")
        if f"def {name}(" in source
    ]
    assert reached_cases(root, module, origin, nodes) == nodes


def test_a_suite_with_a_whole_tier_problem_reads_every_change(
    case_repository: Path,
) -> None:
    root = case_repository
    module = write_test(root, "def test_changed():\n    pass\n", "test_changed.py")
    origin = affected.tree_hash(root, "fixture")
    problem = "whole-tier-required: shared runner or session input changed"
    decision = selection(
        root, [], suite_problems={"unit": problem}, changed=("conftest.py", module)
    )
    assert verify.GitChangeFacts(root).reads_change(
        "unit", module + "::test_changed", decision, ("backend/app.py",), origin
    )


# --- the recorder's debug mode ------------------------------------------------------

SLUG = "demo"
PHASE = "ph1-repair"


def commit_all(root: Path) -> None:
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        cwd=root,
        check=True,
    )


@pytest.fixture
def debug_workspace(
    case_repository: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> Workspace:
    """A case repository whose commit holds the runner files and a saved
    workspace with an open `implement` run and an open phase.

    A derived debug run reads the change since the merge base with the default
    branch, so everything the builders wrote is committed and the default
    branch points at that commit: an untracked `Makefile` would be a changed
    shared input in every test.
    """
    root = case_repository
    # The outer module's workers must not override this fixture's serial
    # default. Cases that check parallel execution select their workers below.
    monkeypatch.setenv("CASE_WORKERS", "0")
    lead_session(monkeypatch)
    own_feature(root)
    ws = state.load(root, SLUG)
    ws.state["created"] = "2026-08-27T12:00:00Z"
    ws.state["risk"] = "low"
    ws.state["workflow"] = {"reviews": "reviewed", "stops": "every-stop"}
    ws.state["history"].append(
        {
            "seq": 1,
            "stage": "specification",
            "started": "2026-08-27T12:00:00Z",
            "finished": "2026-08-27T12:05:00Z",
            "tool": "claude-code",
            "model": "claude-sonnet-5",
            "provider": "anthropic",
            "effort": "max",
            "base_commit": "abc1234",
            "verdict": "specified",
            "notes": "n",
        }
    )
    ws.state["execution"] += [
        {
            "seq": 2,
            "kind": "run",
            "started": "2026-08-27T12:10:00Z",
            "ended": None,
            "stage": "implement",
            "tool": "claude-code",
        },
        {
            "seq": 3,
            "kind": "phase",
            "started": "2026-08-27T12:11:00Z",
            "ended": None,
            "phase": PHASE,
        },
    ]
    state.save(ws)
    commit_all(root)
    advance_default_branch(root)
    return ws


def advance_default_branch(root: Path) -> None:
    """Point the default branch at `HEAD`: the feature's change starts here."""
    for argv in (
        ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
    ):
        subprocess.run(["git", *argv], cwd=root, check=True)


def debug(ws: Workspace, *arguments: str) -> int:
    """`./adlc verify <slug> --debug ...`, with the record read from disk."""
    return control.main(["verify", SLUG, "--debug", *arguments], root=ws.root)


def entries(ws: Workspace) -> list[dict[str, Any]]:
    path = workspace.verification_path(ws.root, ws.slug)
    if not path.is_file():
        return []
    return yaml.safe_load(path.read_text(encoding="utf-8"))["runs"]


def wait_rows(ws: Workspace) -> list[dict[str, Any]]:
    record = yaml.safe_load(ws.path.read_text(encoding="utf-8"))
    return [row for row in record["execution"] if row["kind"] == "system-wait"]


def executed(entry: dict[str, Any], suite: str = "unit") -> list[str]:
    return [
        node
        for node, case in entry["suites"][suite]["cases"].items()
        if not case["retained"]
    ]


def retained(entry: dict[str, Any], suite: str = "unit") -> dict[str, bool]:
    """Each case whose original execution was retained."""
    return {
        node: case["retained"]
        for node, case in entry["suites"][suite]["cases"].items()
        if case["retained"]
    }


@pytest.mark.parametrize("mode", ["named", "derived", "feature", "full"])
def test_unavailable_database_records_no_integration_collection(
    debug_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    ws = debug_workspace
    _watch_processes(monkeypatch)
    integration = ws.root / "backend/tests/integration/test_database_fixture.py"
    integration.parent.mkdir(parents=True)
    integration.write_text("raise AssertionError('integration collection started')\n")
    unit = write_test(ws.root, "def test_unit():\n    pass\n")
    monkeypatch.setattr(
        verify,
        "_suite_readiness_problem",
        lambda root, suite: (
            ("probe", "unavailable SENTINEL_SECRET", "start test db")
            if suite == "integration"
            else None
        ),
    )
    if mode == "full":
        # Keep the real final recorder and stub only the built-in records command.
        monkeypatch.setattr(
            verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", ""))
        )
        code = control.main(["verify", SLUG, "--full"], root=ws.root)
    else:
        arguments = []
        if mode == "named":
            arguments = [unit, integration.relative_to(ws.root).as_posix()]
        elif mode == "feature":
            ws = _code_review_run(ws)
            arguments = ["--feature"]
        code = debug(ws, *arguments)
    captured = capsys.readouterr()
    assert code != 0, captured.out + captured.err
    [entry] = entries(ws)
    assert entry.get("result", entry.get("final_result")) == "incomplete"
    integration_scope = entry["suites"]["integration"]
    assert integration_scope["modules"] == [integration.relative_to(ws.root).as_posix()]
    assert integration_scope["collection"] == "pending"
    assert integration_scope["execution"] == "pending"
    assert integration_scope["cases"] == {}
    assert not any(
        check["name"] in {"collection", "tests"} for check in entry["checks"]
    )
    assert "SENTINEL_SECRET" not in captured.out + captured.err
    assert all(row["ended"] is not None for row in wait_rows(ws))


def test_a_named_case_that_pytest_does_not_collect_is_incomplete(
    debug_workspace: Workspace,
) -> None:
    ws = debug_workspace
    module = write_test(ws.root, "def test_present():\n    pass\n")
    absent = module + "::test_absent"
    assert debug(ws, absent) == 1
    [entry] = entries(ws)
    assert (entry["result"], entry["passed"]) == ("incomplete", False)
    assert entry["suites"]["unit"]["cases"] == {}


THREE_CASES = (
    "def test_first():\n    pass\n\n"
    "def test_second():\n    pass\n\n"
    "def test_third():\n    pass\n"
)


def committed_module(ws: Workspace) -> tuple[str, list[str]]:
    """A committed module and the node ID of each of its functions."""
    module = write_test(ws.root, THREE_CASES)
    commit_all(ws.root)
    return module, [
        f"{module}::{name}" for name in ("test_first", "test_second", "test_third")
    ]


def test_env_records_only_the_named_variables(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record is committed, so it holds the variables the command named
    and nothing else of the process environment."""
    ws = debug_workspace
    monkeypatch.setenv("ADLC_OUTER_PROBE", "outer-value")
    module = write_test(
        ws.root,
        "import os\n\n"
        "def test_reads():\n"
        "    assert os.environ['ADLC_PROBE'] == 'one'\n",
        "test_reads.py",
    )
    commit_all(ws.root)
    assert debug(ws, "--rerun", "--env", "ADLC_PROBE=one", module + "::test_reads") == 0
    [entry] = entries(ws)
    assert entry["result"] == "passed"
    assert entry["environment"] == {"ADLC_PROBE": "one"}
    assert "ADLC_PROBE" not in os.environ, "only the test processes get it"
    text = workspace.verification_path(ws.root, ws.slug).read_text(encoding="utf-8")
    assert "ADLC_OUTER_PROBE" not in text and "outer-value" not in text


def test_an_env_outcome_is_not_retained_by_a_run_without_it(
    debug_workspace: Workspace,
) -> None:
    ws = debug_workspace
    _, [first, *_] = committed_module(ws)
    assert debug(ws, "--rerun", "--env", "ADLC_PROBE=one", first) == 0
    assert debug(ws, first) == 0
    assert debug(ws, "--rerun", first) == 0
    assert debug(ws, first) == 0
    with_variable, plain, forced, repeat = entries(ws)
    assert with_variable["environment"] == {"ADLC_PROBE": "one"}
    assert executed(plain) == [first] and retained(plain) == {}
    assert retained(repeat) == {first: True}
    assert repeat["suites"]["unit"]["cases"][first]["origin_run"] == forced["seq"]


PARAMETER_CASES = (
    "import pytest\n"
    "@pytest.mark.parametrize('name', ['one', 'two', 'three'])\n"
    "def test_parameter(name):\n"
    "    assert name != {failing!r}\n"
)


def test_a_narrow_that_matches_no_case_is_incomplete(
    debug_workspace: Workspace,
) -> None:
    ws = debug_workspace
    write_test(ws.root, PARAMETER_CASES.format(failing=""))
    # The derived selection names no case, so the check of uncollected named
    # cases cannot stop the run: only the narrow leaves it empty.
    assert debug(ws, "-k", "four") == 1
    [entry] = entries(ws)
    assert entry["result"] == "incomplete"
    assert all(
        check["name"] != "tests" or check["skipped"] for check in entry["checks"]
    )


def test_no_reader_of_final_evidence_accepts_a_debug_pass(
    debug_workspace: Workspace,
) -> None:
    ws = debug_workspace
    module = write_test(ws.root, "def test_passes():\n    pass\n")
    node = module + "::test_passes"
    assert debug(ws, node) == 0
    runs = entries(ws)
    [entry] = runs
    tree = affected.tree_hash(ws.root, SLUG)
    assert (entry["passed"], entry["tree_before"], entry["tree_after"]) == (
        True,
        tree,
        tree,
    )

    assert (
        verify._find_reusable(
            runs, tree, entry["selection_base"], entry["test_group"], "reach"
        )
        is None
    )
    # That no base outcome is retained is checked on data
    # (`test_no_selection_retains_a_base_pass_or_a_pass_without_a_current_profile`).

    whole_feature = affected.Decision((), "the whole feature", test_group="application")
    with (
        mock.patch.object(affected, "decide", return_value=(whole_feature, "target")),
        mock.patch.object(verify, "run_all", return_value=_static_report()),
    ):
        verify.run_for_merge(state.load(ws.root, SLUG), "target")

    saved = state.load(ws.root, SLUG)
    measured = kpi.compute(saved.state, kpi.collect(ws.root, saved.state, ws.directory))
    assert (measured.verification_runs_executed, measured.test_time) == (0, None)


def _static_report() -> verify.Report:
    return verify.Report([], "head", "now", [])


def _code_review_run(ws: Workspace) -> Workspace:
    """The fixture's open run as a code critic's: a review has no phase row."""
    record = state.load(ws.root, SLUG)
    record.state["execution"] = [
        {**row, "stage": "code-review"} if row["kind"] == "run" else row
        for row in record.state["execution"]
        if row["kind"] != "phase"
    ]
    state.save(record)
    return state.load(ws.root, SLUG)


def test_ad670_workspace_only_review_without_a_reach_map_runs_only_if_asked(
    debug_workspace: Workspace,
) -> None:
    """AD-670: a critic ran the whole unit suite on a change to its workspace."""
    ws = _code_review_run(debug_workspace)
    reader = write_test(ws.root, "def test_reader():\n    pass\n")
    commit_all(ws.root)
    advance_default_branch(ws.root)
    (ws.directory / "spec.md").write_text("Clarify the plan.\n")
    commit_all(ws.root)
    reach.map_path(ws.root).unlink()

    assert verify.run_debug_cases(ws, [], feature=True) is None
    assert not entries(ws)
    verify.run_debug_cases(ws, [reader], feature=True)
    assert reader + "::test_reader" in executed(entries(ws)[-1])

    write_test(ws.root, "def test_reader():\n    assert False\n")
    result = verify.run_debug_cases(ws, [], feature=True)
    assert result is not None and result.result == "failed"


def test_review_identifies_a_case_missing_from_execution_collection(
    debug_workspace: Workspace,
) -> None:
    """Verification run 17 lost one parameter even though pytest exited zero."""
    ws = _code_review_run(debug_workspace)
    source = """import sys
import pytest

values = ["kept", "missing"]
{omit}

@pytest.mark.parametrize("value", values)
def test_parameter(value):
    pass
"""
    omit = 'if "--collect-only" not in sys.argv:\n    values.remove("missing")'
    module = write_test(ws.root, source.format(omit=omit))
    missing = module + "::test_parameter[missing]"
    report = verify.run_debug_cases(ws, [], feature=True)
    assert report is not None and report.result == "incomplete"
    [run] = entries(ws)
    assert [c["returncode"] for c in run["checks"] if c["name"] == "tests"] == [0]
    assert run["required_selection_complete"] is False
    unit = run["suites"]["unit"]
    assert unit["pending"] == [missing]
    assert set(unit["cases"]) == {module + "::test_parameter[kept]"}
    assert missing in unit["execution_diagnostic"]
    assert missing in verify.render(report)
    assert missing in "\n".join(brief.critic_evidence(ws, [run["seq"]]))

    write_test(ws.root, source.format(omit=""))
    complete = verify.run_debug_cases(ws, [], feature=True)
    assert complete is not None and complete.result == "passed"
    assert complete.required_selection_complete
    assert "execution_diagnostic" not in complete.suites["unit"]


def test_a_failed_feature_unit_case_does_not_leave_a_required_integration_reader_uncollected(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = debug_workspace
    root = ws.root
    monkeypatch.setenv("CODEX_THREAD_ID", "critic-thread")
    monkeypatch.delenv(verify.RECORDED_RUN_VARIABLE, raising=False)
    integration = root / "backend/tests/integration/test_reader.py"
    integration.parent.mkdir(parents=True)
    integration.write_text("def test_reads_value():\n    pass\n", encoding="utf-8")
    reader = integration.relative_to(root).as_posix()
    commit_all(root)
    advance_default_branch(root)
    failed = write_test(root, "def test_broken():\n    assert False\n")
    ws = _code_review_run(ws)
    commit_all(root)

    report = verify.run_debug_cases(ws, [reader], feature=True)

    assert report is not None and report.result == "failed"
    [entry] = entries(ws)
    assert (
        entry["suites"]["unit"]["cases"][failed + "::test_broken"]["outcome"]
        == "failed"
    )
    assert reader + "::test_reads_value" in executed(entry, "integration")
    assert report.required_selection_complete is True


def _critic_with_a_change(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> tuple[Workspace, str]:
    """A code critic's workspace with one changed test and one named reader."""
    root = ws.root
    monkeypatch.setenv("CODEX_THREAD_ID", "critic-thread")
    monkeypatch.delenv(verify.RECORDED_RUN_VARIABLE, raising=False)
    reader = write_test(root, "def test_reads_value():\n    pass\n", "test_reader.py")
    commit_all(root)
    for argv in (
        ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
    ):
        subprocess.run(["git", *argv], cwd=root, check=True)
    write_test(root, "def test_new():\n    pass\n", "test_new.py")
    return _code_review_run(ws), reader


@pytest.mark.parametrize(
    "change", ["a-changed-path", "other-readers", "failed", "incomplete"]
)
def test_a_critic_run_tests_again_when_the_earlier_run_does_not_prove_the_request(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from contextlib import contextmanager

    ws, reader = _critic_with_a_change(debug_workspace, monkeypatch)

    @contextmanager
    def expired(command, slug, *, on_wait, **kwargs):
        on_wait(True)
        on_wait(False)
        raise heavy_run.AcquisitionExpired(heavy_run.Waited(4500, "progress current"))
        yield

    if change == "failed":
        write_test(ws.root, "def test_new():\n    assert False\n", "test_new.py")
    if change == "incomplete":
        with monkeypatch.context() as patch:
            patch.setattr(heavy_run, "held", expired)
            first = verify.run_debug_cases(ws, [reader], feature=True)
        assert first is not None and first.result == "incomplete"
    else:
        # With `other-readers` the earlier run never ran the reader module
        # that the later request names.
        named = [] if change == "other-readers" else [reader]
        first = verify.run_debug_cases(ws, named, feature=True)
        assert first is not None
        assert first.result == ("failed" if change == "failed" else "passed")
    if change == "a-changed-path":
        write_test(ws.root, "def test_other():\n    pass\n", "test_other.py")

    second = verify.run_debug_cases(ws, [reader], feature=True)

    assert second is not None and second.reused_from is None
    assert entries(ws)[-1].get("reused_from") is None
    assert len(entries(ws)) == 2


def test_a_narrowed_critic_pass_is_not_reused_for_the_unfiltered_request(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, reader = _critic_with_a_change(debug_workspace, monkeypatch)
    # The changed test fails, and only the unfiltered request selects it.
    write_test(ws.root, "def test_new():\n    assert False\n", "test_new.py")
    narrowed = verify.run_debug_cases(ws, [reader], "test_reads_value", feature=True)
    assert narrowed is not None and narrowed.result == "passed"

    unfiltered = verify.run_debug_cases(ws, [reader], feature=True)

    assert unfiltered is not None and unfiltered.reused_from is None
    assert unfiltered.result == "failed"


def test_a_later_failed_case_of_the_selection_bars_the_reuse_of_the_older_pass(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, reader = _critic_with_a_change(debug_workspace, monkeypatch)
    first = verify.run_debug_cases(ws, [reader], feature=True)
    assert first is not None and first.result == "passed"
    # A named reproducer of one of its cases failed afterwards on the same tree.
    path = workspace.verification_path(ws.root, ws.slug)
    runs, _ = verify._load_records(path)
    named = copy.deepcopy(runs[-1])
    named["seq"] = runs[-1]["seq"] + 1
    named["feature_reader_modules"] = None
    named["result"] = "failed"
    node = reader + "::test_reads_value"
    named["suites"]["unit"]["cases"][node].update(
        outcome="failed", origin_run=named["seq"]
    )
    verify._save_records(path, [*runs, named])

    second = verify.run_debug_cases(ws, [reader], feature=True)

    assert second is not None and second.reused_from is None


def test_a_critic_run_tests_again_when_the_execution_settings_changed(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, reader = _critic_with_a_change(debug_workspace, monkeypatch)
    first = verify.run_debug_cases(ws, [reader], feature=True)
    assert first is not None and first.result == "passed"
    # The tree and the reader list are unchanged; only a pytest option differs.
    monkeypatch.setenv("PYTEST_ADDOPTS", "-v")

    second = verify.run_debug_cases(ws, [reader], feature=True)

    assert second is not None and second.reused_from is None
    assert second.result == "passed"


# --- the base run -------------------------------------------------------------------

#: A module of the base commit: one failing case, one passing case that reports
#: where it ran, a case no base run names, and a module of exactly two cases.
BASE_CASES = """import os
from pathlib import Path
def test_fails():
    assert 1 == 2
def test_passes():
    Path(os.environ["BASE_PROBE"]).write_text(str(Path.cwd()))
    assert not Path("backend/.env").exists()
    assert os.environ["ADLC_RECORDED_RUN"] == "demo"
    assert "ADLC_HEAVY_RUN_HOLDER" not in os.environ
def test_unnamed():
    pass
"""


def _base_commit(root: Path) -> str:
    """Commit the base modules as the default branch, then a feature commit on
    top, so the merge base is an earlier commit than `HEAD`."""
    write_test(root, BASE_CASES, "test_base.py")
    write_test(
        root, "def test_one():\n    pass\ndef test_two():\n    pass\n", "test_pair.py"
    )
    commit_all(root)
    for argv in (
        ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
    ):
        subprocess.run(["git", *argv], cwd=root, check=True)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True)
    (root / "feature.py").write_text("VALUE = 1\n", encoding="utf-8")
    commit_all(root)
    return base.strip()


@pytest.fixture
def base_copies(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every temporary directory a base run made for its copy."""
    made: list[Path] = []
    real = tempfile.mkdtemp

    def mkdtemp(*args: Any, **kwargs: Any) -> str:
        path = real(*args, **kwargs)
        if Path(path).name.startswith("adlc-base-"):
            made.append(Path(path))
        return path

    monkeypatch.setattr(tempfile, "mkdtemp", mkdtemp)
    return made


def test_a_base_run_refuses_a_new_module_and_a_missing_node_id_before_any_process(
    debug_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    base_copies: list[Path],
) -> None:
    ws = debug_workspace
    _base_commit(ws.root)
    new = write_test(ws.root, "def test_new():\n    assert False\n", "test_new.py")
    commit_all(ws.root)
    monkeypatch.setattr(
        verify, "run_check", lambda *args, **kwargs: pytest.fail("a process started")
    )

    with pytest.raises(StateError):
        verify.run_base_cases(state.load(ws.root, SLUG), [new + "::test_new"])
    assert debug(ws, "--base") == 1
    assert entries(ws) == [] and base_copies == []


def test_no_retention_and_no_reader_of_final_evidence_accepts_a_base_entry(
    debug_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """A base outcome is evidence about the base only: it is never retained,
    never reused, never a prior failure of a delivery check, and a base pass
    with a real tree is no known static state."""
    ws = debug_workspace
    root = ws.root
    monkeypatch.delenv(verify.RECORDED_RUN_VARIABLE, raising=False)
    monkeypatch.setenv("BASE_PROBE", str(tmp_path_factory.mktemp("probe") / "cwd"))
    _base_commit(root)
    current = affected.tree_hash(root, SLUG)
    static = {
        "seq": 1,
        "scope": "static",
        "passed": True,
        "tree_before": current,
        "tree_after": current,
        "checks": [],
    }
    record_path = workspace.verification_path(ws.root, ws.slug)
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record_path.write_text(yaml.safe_dump({"runs": [static]}), encoding="utf-8")
    module = "backend/tests/test_base.py"
    fails, passes = module + "::test_fails", module + "::test_passes"
    assert debug(ws, "--base", fails, passes) == 0
    runs = entries(ws)
    entry = runs[-1]
    tree = entry["tree_after"]
    assert entry["tree_before"] == tree != current and affected.is_tree(root, tree)

    # That no scope retains a base outcome is checked on data
    # (`test_no_selection_retains_a_base_pass_or_a_pass_without_a_current_profile`).
    assert (
        verify._find_reusable(
            runs, tree, entry["selection_base"], "application", "reach"
        )
        is None
    )

    other = write_test(root, "def test_other():\n    pass\n", "test_other.py")
    suites, outcome, _ = verify.run_selected_cases(
        root, SLUG, selection(root, [other]), runs, "reach"
    )
    assert outcome == "passed"
    assert fails not in suites["unit"]["required_subjects"]
    assert fails not in suites["unit"]["cases"]

    whole_feature = affected.Decision((), "the whole feature", test_group="application")
    with (
        mock.patch.object(affected, "decide", return_value=(whole_feature, "target")),
        mock.patch.object(verify, "run_all", return_value=_static_report()),
    ):
        verify.run_for_merge(state.load(root, SLUG), "target")

    saved = state.load(root, SLUG)
    measured = kpi.compute(saved.state, kpi.collect(root, saved.state, ws.directory))
    assert measured.verification_runs_executed == 0
    assert measured.debugging["implement"].runs == 1


# --- the implement finish check -------------------------------------------------


def end_phase(ws: Workspace) -> None:
    assert control.main(["phase", "end", SLUG, PHASE], root=ws.root) == 0


@pytest.fixture
def finish_workspace(debug_workspace: Workspace, repo_root: Path) -> Workspace:
    """`debug_workspace` in a workflow without a plan review, so only the test
    check can refuse an implement completion. The fixture's own delivery
    settings stay."""
    del repo_root
    ws = debug_workspace
    ws.state["workflow"] = {"reviews": "direct", "stops": "every-stop"}
    state.save(ws)
    commit_all(ws.root)
    advance_default_branch(ws.root)
    return ws


def finish_phase(ws: Workspace, verdict: str = "done") -> int:
    """`./adlc finish` of the fixture's implement run for its one phase."""
    return control.main(
        [
            "finish",
            SLUG,
            "--verdict",
            verdict,
            "--notes",
            "Built.",
            "--phases",
            PHASE,
            "--tool",
            "claude-code",
            "--model",
            "claude-opus-5-5",
            "--effort",
            "max",
        ],
        root=ws.root,
    )


def rewrite_last_entry(ws: Workspace, **fields: Any) -> None:
    path = workspace.verification_path(ws.root, ws.slug)
    record = yaml.safe_load(path.read_text(encoding="utf-8"))
    record["runs"][-1].update(fields)
    path.write_text(yaml.safe_dump(record, sort_keys=False), encoding="utf-8")


def implemented(ws: Workspace) -> list[dict[str, Any]]:
    saved = state.load(ws.root, SLUG)
    return [entry for entry in saved.state["history"] if entry["stage"] == "implement"]


@pytest.mark.parametrize(
    "fields",
    [{"phase": "ph0-other"}, {"stage_run": 1}],
    ids=["another-phase", "an-earlier-implement-run"],
)
def test_a_derived_entry_of_another_phase_or_run_satisfies_nothing(
    finish_workspace: Workspace,
    fields: dict[str, Any],
) -> None:
    ws = finish_workspace
    write_test(ws.root, "def test_a():\n    pass\n")
    end_phase(ws)
    assert debug(ws) == 0
    rewrite_last_entry(ws, **fields)

    assert finish_phase(ws) == 1
    assert implemented(ws) == []


def test_a_named_or_narrowed_run_of_one_changed_case_satisfies_nothing(
    finish_workspace: Workspace,
) -> None:
    ws = finish_workspace
    # pytest's `-k` also matches parent names, which hold this test's name.
    module = write_test(
        ws.root, "def test_alpha():\n    pass\ndef test_beta():\n    pass\n"
    )
    end_phase(ws)
    assert debug(ws, module + "::test_alpha") == 0
    assert finish_phase(ws) == 1

    assert debug(ws, "-k", "alpha") == 0
    narrowed = entries(ws)[-1]
    assert (narrowed["selector"], narrowed["keyword"]) == (
        verify.CHANGE_SELECTOR,
        "alpha",
    )
    assert list(narrowed["suites"]["unit"]["cases"]) == [module + "::test_alpha"]
    assert finish_phase(ws) == 1
    assert implemented(ws) == []


def test_a_later_named_pass_does_not_hide_a_failed_derived_case(
    finish_workspace: Workspace,
) -> None:
    ws = finish_workspace
    module = write_test(
        ws.root, "def test_a():\n    pass\ndef test_b():\n    assert False\n"
    )
    end_phase(ws)
    assert debug(ws) == 1
    assert debug(ws, module + "::test_a") == 0

    assert finish_phase(ws) == 1
    assert implemented(ws) == []


def test_an_incomplete_derived_run_or_one_of_an_earlier_tree_completes_no_phase(
    finish_workspace: Workspace,
) -> None:
    ws = finish_workspace
    killed = "import os\ndef test_completed():\n    pass\ndef test_killed():\n    os._exit(7)\n"
    write_test(ws.root, killed)
    end_phase(ws)
    assert debug(ws) == 1
    assert entries(ws)[-1]["result"] == "incomplete"
    assert finish_phase(ws) == 1

    write_test(ws.root, "def test_completed():\n    pass\n")
    assert debug(ws) == 0
    write_test(ws.root, "def test_completed():\n    assert True\n")
    assert finish_phase(ws) == 1
    assert implemented(ws) == []


def freeze_phases(ws: Workspace, *phases: str) -> None:
    ws.state["phases"] = [{"id": phase, "status": "required"} for phase in phases]
    state.save(ws)
    commit_all(ws.root)
    advance_default_branch(ws.root)


def test_the_last_phase_of_the_inventory_owes_the_derived_run(
    finish_workspace: Workspace,
) -> None:
    ws = finish_workspace
    freeze_phases(ws, PHASE)
    write_test(ws.root, "def test_a():\n    pass\n")
    end_phase(ws)

    assert finish_phase(ws) == 1
    assert implemented(ws) == []


def test_an_unknown_tree_completes_no_phase(
    finish_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = finish_workspace
    end_phase(ws)
    monkeypatch.setattr(affected, "tree_hash", lambda root, slug: "unknown")

    assert finish_phase(ws) == 1
    assert implemented(ws) == []


def test_a_new_teardown_error_beside_a_proved_call_failure_refuses_the_phase(
    finish_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The phase breaks a fixture's teardown under a call failure that the
    base run proves. The unchanged call failure moved one line down and still
    matches, but the added teardown error is the phase's own, so `finish`
    refuses the whole case."""
    ws = finish_workspace
    monkeypatch.delenv(verify.RECORDED_RUN_VARIABLE, raising=False)
    cases = (
        "import pytest\n@pytest.fixture\ndef resource():\n    yield\n{teardown}"
        "def test_fails(resource):\n    assert 1 == 2\n"
    )
    module = write_test(ws.root, cases.format(teardown=""), "test_proved.py")
    _base_commit(ws.root)
    advance_default_branch(ws.root)
    broken = cases.format(teardown="    raise RuntimeError('broken teardown')\n")
    write_test(ws.root, broken, "test_proved.py")
    fails = module + "::test_fails"
    end_phase(ws)
    assert debug(ws) == 1
    assert debug(ws, "--base", fails) == 0
    derived, proof = entries(ws)
    assert proof["suites"]["unit"]["cases"][fails]["outcome"] == "failed"
    assert verify.failure_signature(derived["suites"]["unit"]["cases"][fails]) == (
        ("call", "assert 1 == 2", (("crash", module, 7),)),
        ("teardown", "RuntimeError: broken teardown", (("crash", module, 5),)),
    )

    assert finish_phase(ws) == 1
    assert implemented(ws) == []


def _advance_monitor_clock_after_flag(
    monkeypatch: pytest.MonkeyPatch, flag: Path
) -> None:
    """The case's flag advances the deadline clock; no short real timeout is needed."""
    monotonic = time.monotonic
    advanced = 0

    def clock() -> float:
        nonlocal advanced
        if flag.exists():
            advanced += verify.INACTIVITY_SECONDS + 1
        return monotonic() + advanced

    monkeypatch.setattr(
        verify, "time", SimpleNamespace(monotonic=clock, sleep=time.sleep)
    )


@pytest.mark.parametrize("failed", [False], ids=["completed-pass"])
def test_named_debug_stall_preserves_completed_cases_and_unfinished_evidence(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    ws = debug_workspace
    flag = ws.root / "case-stalled"
    module = write_test(
        ws.root,
        f"def test_completed():\n    assert {not failed!r}\n"
        "def test_stalled():\n"
        "    import time\n    from pathlib import Path\n"
        f"    Path({str(flag)!r}).touch()\n    time.sleep(120)\n"
        "def test_unnamed():\n    pass\n",
    )
    _advance_monitor_clock_after_flag(monkeypatch, flag)
    monkeypatch.setattr(
        heavy_run,
        "held",
        lambda *args, **kwargs: pytest.fail("named debug took the heavy lock"),
    )
    assert debug(ws, module + "::test_completed", module + "::test_stalled") == 1
    [entry] = entries(ws)
    assert entry["result"] == "incomplete"
    suite = entry["suites"]["unit"]
    assert suite["cases"][module + "::test_completed"]["outcome"] == (
        "failed" if failed else "passed"
    )
    assert suite["pending"] == [module + "::test_stalled"]
    assert suite["execution"] == "incomplete"
    assert suite["stopped"]
    assert entry["checks"][-1]["stopped"]
    assert not heavy_run._children


def _proof_workspace(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch, form: str
) -> Workspace:
    monkeypatch.setenv("CODEX_THREAD_ID", "critic-thread")
    monkeypatch.delenv(verify.RECORDED_RUN_VARIABLE, raising=False)
    return _code_review_run(ws) if form == "feature" else ws


def _proof_modules(form: str) -> tuple[str, str]:
    directory = "domain/" if form == "directory" else ""
    return (
        f"backend/tests/{directory}test_retained.py",
        f"backend/tests/{directory}test_other.py",
    )


def _write_module(root: Path, module: str, text: str | None = None) -> None:
    (root / module).parent.mkdir(parents=True, exist_ok=True)
    (root / module).write_text(
        text or "def test_one():\n    pass\ndef test_two():\n    pass\n"
    )


def _debug_form(ws: Workspace, form: str, modules: list[str]) -> int:
    if form == "derived":
        return debug(ws)
    if form == "feature":
        return debug(ws, "--feature")
    if form == "directory":
        return debug(ws, "backend/tests/domain")
    if form == "dotted":
        return debug(ws, *(m.removesuffix(".py").replace("/", ".") for m in modules))
    return debug(ws, *modules)


def _watch_processes(
    monkeypatch: pytest.MonkeyPatch, *, contended: bool = False
) -> list[str]:
    """The order of the check names that started and of the lock entries.

    With `contended` the lock is a stand-in that records its queue wait."""
    from contextlib import contextmanager

    log: list[str] = []
    real = verify.run_check

    def spy(name: str, *args: Any, **kwargs: Any) -> Any:
        log.append(name)
        return real(name, *args, **kwargs)

    @contextmanager
    def held(command: str, slug: str, *, on_wait: Any, **kwargs: Any) -> Any:
        log.append("held")
        on_wait(True)
        on_wait(False)
        yield heavy_run.Waited(0, "healthy holder")

    def refused(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("the lock was taken")

    monkeypatch.setattr(verify, "run_check", spy)
    monkeypatch.setattr(heavy_run, "held", held if contended else refused)
    return log


def _executed(ws: Workspace) -> list[str]:
    return sorted(executed(entries(ws)[-1]))


def _append_outcome(ws: Workspace, node: str, outcome: str) -> None:
    """A later record entry of `node` that is failed, or has no outcome."""
    path = workspace.verification_path(ws.root, ws.slug)
    runs, _ = verify._load_records(path)
    latest = copy.deepcopy(runs[-1])
    latest["seq"] = runs[-1]["seq"] + 1
    scope = latest["suites"]["unit"]
    scope["cases"][node]["origin_run"] = latest["seq"]
    if outcome == "failed":
        scope["cases"][node]["outcome"] = "failed"
    else:
        del scope["cases"][node]
        scope["unfinished"] = [node]
    verify._save_records(path, [*runs, latest])


@pytest.mark.parametrize("what", ["tree", "record"])
def test_a_record_or_tree_change_during_the_proof_pass_queues(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    ws = _proof_workspace(debug_workspace, monkeypatch, "module")
    module, _ = _proof_modules("module")
    _write_module(ws.root, module)
    commit_all(ws.root)
    assert _debug_form(ws, "module", [module]) == 0
    one = module + "::test_one"
    real = verify.run_selected_cases

    def changing(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        if kwargs.get("execute") is False:
            if what == "tree":
                _write_module(
                    ws.root,
                    module,
                    "def test_one():\n    assert True\ndef test_two():\n    pass\n",
                )
            else:
                _append_outcome(ws, one, "failed")
        return found

    monkeypatch.setattr(verify, "run_selected_cases", changing)
    log = _watch_processes(monkeypatch, contended=True)
    assert _debug_form(ws, "module", [module]) == 0

    assert log.count("held") == 1, log
    assert one in _executed(ws)


def _missing_evidence_resolve(ws: Workspace, original: dict[str, Any]) -> Workspace:
    record = state.load(ws.root, SLUG)
    record.state["execution"] = [
        r for r in record.state["execution"] if r["kind"] not in ("run", "phase")
    ]
    path = f"{record.prefix}/code-review.md"
    (ws.root / path).write_text(
        "# Review\n\n## Findings\n\n### F1 — High — Missing test evidence\n\n"
        f"Verification run: {original['seq']}\n\n"
        "Proposed decision: Fix by rerunning the original feature readers.\n\n"
        "## Confirmed finding decisions\n\n| Finding | Decision | Decided by |\n"
        "| --- | --- | --- |\n| F1 | Fix now | default |\n"
        "\n## Verdict\n\ndo not ship\n\n## Simplicity result\n\nResult: pass\n"
    )
    record.state["history"].append(
        {
            "seq": state.next_seq(record.state),
            "stage": "code-review",
            "phases": [PHASE],
            "started": original["started"],
            "finished": original["finished"],
            "tool": "codex",
            "model": "gpt-6.1-sol",
            "provider": "openai",
            "effort": "high",
            "base_commit": state.head(ws.root),
            "verdict": "do not ship",
            "notes": "Missing test evidence.",
            "review": path,
            "findings": ["F1"],
            "simplicity": "pass",
        }
    )
    record.state["stage"] = "code-review"
    record.state["workflow"]["stops"] = "start-and-end"
    control.start(record, "resolve", "claude-code", state.now(), reviews=(path,))
    state.save(record)
    return state.load(ws.root, SLUG)


def _mixed_repair_repository(
    ws: Workspace, reverse_map: dict[str, Any] | None = None
) -> tuple[Path, str]:
    """A review whose default branch holds `web/page.ts`, outside the safe
    trees, and the module that the test map declares as its only reader."""
    from adlc import policy

    root = ws.root
    (root / policy.POLICY_PATH).parent.mkdir(parents=True, exist_ok=True)
    (root / policy.POLICY_PATH).write_text(
        resources.read_reference("model-policy.yml"), encoding="utf-8"
    )
    page = root / "web/page.ts"
    page.parent.mkdir()
    page.write_text("initial\n")
    reader = write_test(root, "def test_page():\n    pass\n", "test_page.py")
    write_fixture_test_map(
        root,
        overrides={
            "reverse_map": {
                "web/page.ts": {"readers": [reader], "declared_only": True},
                **(reverse_map or {}),
            }
        },
    )
    assert not affected.is_safe("web/page.ts", root=root)
    return page, reader


def test_ad710_a_resolve_rerun_keeps_the_passes_that_a_mixed_repair_cannot_reach(
    debug_workspace: Workspace,
) -> None:
    """Keep-list 6 and 7 (AD-710): one failed case and a repair of a Python test
    beside a frontend file ran all 6,854 cases again. The production edit at the
    end is the control: without a historical map it still keeps no pass."""
    ws = _code_review_run(debug_workspace)
    root = ws.root
    page, page_reader = _mixed_repair_repository(ws)
    service = root / "backend/service.py"
    service.write_text("VALUE = 1\n")
    service_reader = write_test(
        root,
        "from backend.service import VALUE\ndef test_service():\n    assert VALUE\n",
        "test_service.py",
    )
    commit_all(root)
    advance_default_branch(root)
    # The feature changes Python source after the map was recorded, so the map
    # bounds the current tree and no earlier one.
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True)
    reach.write(
        root,
        reach.ReachMap(
            head=head.strip(),
            recorded="",
            modules={
                service_reader: frozenset({"backend/service.py"}),
                "backend/tests/integration/test_previous.py": frozenset(),
            },
        ),
    )
    service.write_text("VALUE = 2\n")
    changed = write_test(
        root, "def test_flaky():\n    assert False\n", "test_changed.py"
    )
    readers = [page_reader, service_reader]
    first = verify.run_debug_cases(ws, readers, feature=True)
    assert first is not None and first.result == "failed"
    [original] = entries(ws)
    assert len(executed(original)) == 3

    ws = _missing_evidence_resolve(ws, original)
    write_test(
        root,
        "def test_flaky():\n    pass\ndef test_added():\n    pass\n",
        "test_changed.py",
    )
    page.write_text("repaired\n")
    rerun = verify.run_debug_cases(ws, readers, feature=True)

    assert rerun is not None and rerun.result == "passed"
    assert rerun.required_selection_complete is True
    entry = entries(ws)[-1]
    assert sorted(executed(entry)) == [
        changed + "::test_added",
        changed + "::test_flaky",
        page_reader + "::test_page",
    ]
    assert list(retained(entry)) == [service_reader + "::test_service"]

    service.write_text("VALUE = 3\n")
    production = verify.run_debug_cases(ws, readers, feature=True)
    assert production is not None and production.result == "passed"
    assert retained(entries(ws)[-1]) == {}


@pytest.mark.parametrize("hidden", ["declared-test-module", "root-conftest-import"])
def test_ad710_a_mixed_repair_runs_the_case_that_its_test_module_breaks(
    debug_workspace: Workspace, hidden: str
) -> None:
    """Keep-list 6 (AD-710): without a map, the reader search stopped at the
    declared readers of a changed test module, or took a module that the root
    `conftest.py` imports as one that nothing reads, and kept a pass that the
    repair had broken."""
    ws = _code_review_run(debug_workspace)
    root = ws.root
    module = "backend/tests/test_changed.py"
    declared = {module: ["backend/tests/test_page.py"]}
    page, page_reader = _mixed_repair_repository(
        ws, declared if hidden == "declared-test-module" else None
    )
    text = (
        "VALUE = 1\ndef test_flaky():\n    assert {flaky}\n"
        "def test_second():\n    assert {second}\n"
    )
    readers = [page_reader]
    broken = module + "::test_second"
    if hidden == "root-conftest-import":
        write_test(root, text.format(flaky=True, second=True), "test_changed.py")
        (root / "conftest.py").write_text(
            "import pytest\nfrom backend.tests.test_changed import VALUE\n"
            "@pytest.fixture\ndef value():\n    return VALUE\n"
        )
        consumer = write_test(
            root, "def test_consumer(value):\n    assert value == 1\n", "test_uses.py"
        )
        readers.append(consumer)
        broken = consumer + "::test_consumer"
    commit_all(root)
    advance_default_branch(root)
    reach.map_path(root).unlink()
    write_test(root, text.format(flaky=False, second=True), "test_changed.py")
    first = verify.run_debug_cases(ws, readers, feature=True)
    assert first is not None and first.result == "failed"
    [original] = entries(ws)
    assert original["suites"]["unit"]["cases"][broken]["outcome"] == "passed"

    ws = _missing_evidence_resolve(ws, original)
    repaired = text.format(flaky=True, second=hidden != "declared-test-module")
    if hidden == "root-conftest-import":
        repaired = repaired.replace("VALUE = 1", "VALUE = 2")
    write_test(root, repaired, "test_changed.py")
    page.write_text("repaired\n")
    rerun = verify.run_debug_cases(ws, readers, feature=True)

    assert rerun is not None and rerun.result == "failed"
    case = entries(ws)[-1]["suites"]["unit"]["cases"][broken]
    assert (case["outcome"], case["retained"]) == ("failed", False)


# `passed` is the control: the same resolve closes the finding with a passed rerun.
@pytest.mark.parametrize("rerun", ["passed", "failed", "incomplete"])
def test_a_failed_or_incomplete_resolve_rerun_leaves_missing_evidence_open(
    debug_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    rerun: str,
    repo_root: Path,
) -> None:
    """A resolve of a missing-test-evidence finding reruns the original feature
    readers, and only a passed rerun closes the finding."""
    from contextlib import contextmanager

    from adlc import policy

    ws = _code_review_run(debug_workspace)
    policy_path = policy.POLICY_PATH
    (ws.root / policy_path).parent.mkdir(parents=True, exist_ok=True)
    (ws.root / policy_path).write_text(
        resources.read_reference("model-policy.yml"), encoding="utf-8"
    )
    reader = write_test(ws.root, "def test_reader():\n    pass\n", "test_reader.py")
    commit_all(ws.root)
    for argv in (
        ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
    ):
        subprocess.run(["git", *argv], cwd=ws.root, check=True)
    write_test(ws.root, "def test_new():\n    pass\n", "test_new.py")

    @contextmanager
    def expired(command, slug, *, on_wait, **kwargs):
        on_wait(True)
        on_wait(False)
        raise heavy_run.AcquisitionExpired(heavy_run.Waited(4500, "progress current"))
        yield

    with monkeypatch.context() as patch:
        patch.setattr(heavy_run, "held", expired)
        report = verify.run_debug_cases(ws, [reader], feature=True)
    assert report is not None and not report.passed
    [original] = entries(ws)
    assert original["result"] == "incomplete"
    assert original["required_selection_complete"] is False
    assert original["feature_reader_modules"] == [reader]
    ws = _missing_evidence_resolve(ws, original)
    with monkeypatch.context() as patch:
        patch.setattr(
            verify,
            "run_check",
            lambda *a, **k: pytest.fail("refused resolve started a process"),
        )
        with pytest.raises(StateError):
            verify.run_debug_cases(ws, [], feature=True)
    if rerun == "failed":
        write_test(ws.root, "def test_new():\n    assert False\n", "test_new.py")
    if rerun == "incomplete":
        monkeypatch.setattr(heavy_run, "held", expired)
    result = verify.run_debug_cases(ws, [reader], feature=True)
    assert result is not None and result.result == rerun
    entry = entries(ws)[-1]
    assert entry.get("reused_from") is None, "a covered resolve rerun always tests"
    # A failed required case still has a recorded outcome; only the expired queue leaves none.
    assert entry["required_selection_complete"] is (rerun != "incomplete")
    assert entry["feature_reader_modules"] == original["feature_reader_modules"]
    reviews = tuple(
        lifecycle_run["reviews"]
        for lifecycle_run in ws.state["execution"]
        if lifecycle_run["kind"] == "run"
    )[0]
    if rerun == "passed":
        verify.require_resolved_test_evidence(state.load(ws.root, SLUG), tuple(reviews))
    else:
        with pytest.raises(StateError):
            verify.require_resolved_test_evidence(
                state.load(ws.root, SLUG), tuple(reviews)
            )
    assert len(entries(ws)) == 2


def _record_missing_review(ws: Workspace, readers: list[str]) -> dict[str, Any]:
    """A cited critic attempt; resolve commands supply the replacement evidence."""
    report = verify.Report(
        checks=[],
        head=state.head(ws.root),
        dirty=[],
        started=state.now(),
        finished=state.now(),
        scope="debug",
        stage="code-review",
        result="incomplete",
        feature_reader_modules=readers,
    )
    verify._record(ws, report)
    return entries(ws)[-1]


#: A review that the resolve run of `_missing_evidence_resolve` does not cover.
OTHER_REVIEW = "docs/features/demo/code-security-review.md"


def _closure_resolve(ws: Workspace) -> tuple[Workspace, dict[str, Any], str]:
    """An open resolve run whose one covered review holds F1, a missing-evidence
    finding that cites a failed code-review feature run."""
    ws = _code_review_run(ws)
    original = _record_missing_review(ws, [])
    ws = _missing_evidence_resolve(ws, original)
    [review] = lifecycle.open_run(ws.state)["reviews"]
    return ws, original, review


def _answer_closure(
    ws: Workspace,
    question: str,
    *,
    words: str,
    accepted: bool,
    review: str,
    by: str = "user",
) -> None:
    """Ask one question with its default and record the answer, as the
    resolve instruction does."""
    control.add_question(
        ws,
        question,
        klass="engineering-structural",
        default="Close the finding without a passed rerun.",
    )
    control.answer_question(
        ws,
        state.now(),
        ws.state["open_questions"][-1]["id"],
        decision=words,
        by=by,
        review=review,
        default_accepted=accepted,
    )


def _assert_requirement_open(
    ws: Workspace, original: dict[str, Any], review: str
) -> None:
    assert verify.missing_evidence_requirements(ws, [review], entries(ws)) == [original]
    with pytest.raises(StateError):
        verify.require_resolved_test_evidence(ws, (review,))


@pytest.mark.parametrize(
    "shape",
    [
        "refusal",
        "postponement",
        "no-default-accepted",
        "acceptance-then-refusal",
        "default-answer",
        "other-finding",
        "other-review",
        "unrelated-decision",
        "open-question",
        "marker-line",
    ],
)
def test_a_closure_answer_that_does_not_accept_keeps_the_requirement(
    debug_workspace: Workspace, shape: str
) -> None:
    """Only the latest user acceptance of this finding's closure question for
    this review removes the rerun requirement; an answer is not an acceptance,
    and any agent can write review text or a default."""
    ws, original, review = _closure_resolve(debug_workspace)
    closure = documents.closure_question("F1", review)
    if shape == "refusal":
        _answer_closure(
            ws,
            closure,
            words="No. Keep F1 open until its rerun passes.",
            accepted=False,
            review=review,
        )
    elif shape == "postponement":
        _answer_closure(
            ws,
            closure,
            words="Not today; ask me again after the fixture repair lands.",
            accepted=False,
            review=review,
        )
    elif shape == "no-default-accepted":
        control.decide(
            ws,
            state.now(),
            question=closure,
            decision="Close it.",
            by="user",
            klass="engineering-structural",
            review=review,
        )
    elif shape == "acceptance-then-refusal":
        _answer_closure(
            ws, closure, words="Yes, close it.", accepted=True, review=review
        )
        _answer_closure(
            ws,
            closure,
            words="I changed my mind: rerun it first.",
            accepted=False,
            review=review,
        )
    elif shape == "default-answer":
        _answer_closure(
            ws, closure, words="Close it.", accepted=True, review=review, by="default"
        )
    elif shape == "other-finding":
        _answer_closure(
            ws,
            documents.closure_question("F2", review),
            words="Yes, close F2.",
            accepted=True,
            review=review,
        )
    elif shape == "other-review":
        # The question text names this review; the decision served another.
        control.decide(
            ws,
            state.now(),
            question=closure,
            decision="Yes, close it.",
            by="user",
            klass="engineering-structural",
            review=OTHER_REVIEW,
            default="Close the finding without a passed rerun.",
            default_accepted=True,
        )
    elif shape == "unrelated-decision":
        _answer_closure(
            ws,
            f"Decision for F1 in {review}",
            words="Fix it now.",
            accepted=True,
            review=review,
        )
    elif shape == "open-question":
        control.add_question(
            ws,
            closure,
            klass="engineering-structural",
            default="Close the finding without a passed rerun.",
        )
    else:
        path = ws.root / review
        path.write_text(
            path.read_text().replace(
                "Proposed decision:",
                'Operator closure: "Close this finding without more tests." '
                "(2026-10-28).\n\nProposed decision:",
            )
        )
    _assert_requirement_open(ws, original, review)


def test_a_resolve_rerun_of_a_subset_of_the_reader_union_is_refused(
    debug_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two covered reviews cite feature runs of different reader modules, so
    the resolve rerun must run their union: a subset would leave a cited
    reader module untested. The union itself is the control."""
    ws = _code_review_run(debug_workspace)
    readers = [write_test(ws.root, "", f"test_reader_{n}.py") for n in range(3)]
    original = _record_missing_review(ws, readers[:2])
    other = _record_missing_review(ws, readers[1:3])
    ws = _missing_evidence_resolve(ws, original)
    entry = ws.state["history"][-1]
    path = f"{ws.prefix}/code-review-extra.md"
    (ws.root / path).write_text(
        (ws.root / entry["review"])
        .read_text()
        .replace("F1", "F2")
        .replace(
            f"Verification run: {original['seq']}", f"Verification run: {other['seq']}"
        )
    )
    ws.state["history"].append(
        {
            **entry,
            "seq": state.next_seq(ws.state),
            "review": path,
            "findings": ["F2"],
            "started": other["started"],
            "finished": other["finished"],
        }
    )
    lifecycle.open_run(ws.state)["reviews"].append(path)
    state.save(ws)
    monkeypatch.setattr(verify, "_select_cases_of_feature", lambda *args: None)
    monkeypatch.setattr(
        verify,
        "run_check",
        lambda *a, **k: pytest.fail("a refused request started a process"),
    )
    assert verify.run_debug_cases(ws, readers, feature=True) is None
    with pytest.raises(StateError):
        verify.run_debug_cases(ws, readers[:2], feature=True)


def _required_suites(**unit: Any) -> dict[str, Any]:
    """Three suites that completed their required case, with `unit` overrides."""
    node = "tests/test_a.py::test_a"
    base = {
        "required_ids": [node],
        "cases": {node: {"outcome": "passed"}},
        "missing_required": [],
        "uncollected": [],
        "unfinished": [],
        "pending": [],
    }
    return {
        suite: {**base, **(unit if suite == "unit" else {})} for suite in verify.SUITES
    }


@pytest.mark.parametrize(
    ("override", "complete"),
    [
        # The control: without an override every required case has an outcome.
        ({}, True),
        ({"uncollected": {"tests/test_a.py": "required"}}, False),
        ({"uncollected": ["tests/test_a.py"]}, False),
        ({"missing_required": ["tests/test_a.py::test_a"]}, False),
        ({"pending": ["tests/test_a.py::test_a"]}, False),
        ({"unfinished": ["tests/test_a.py::test_a"]}, False),
        ({"cases": {}}, False),
        ({"cases": {"tests/test_a.py::test_a": {"outcome": "interrupted"}}}, False),
        ({"required_ids": None}, False),
    ],
)
def test_required_selection_completes_when_every_required_case_has_an_outcome(
    override: dict[str, Any], complete: bool
) -> None:
    assert verify.required_selection_complete(_required_suites(**override)) is complete
    assert verify.required_selection_complete({}) is False


def test_three_real_queued_review_commands_keep_their_runs(
    debug_workspace: Workspace, tmp_path: Path
) -> None:
    ws = _code_review_run(debug_workspace)
    write_test(ws.root, "def test_reader():\n    pass\n", "test_reader.py")
    commit_all(ws.root)
    for argv in (
        ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
    ):
        subprocess.run(["git", *argv], cwd=ws.root, check=True)
    write_test(ws.root, "def test_new():\n    pass\n", "test_new.py")
    isolated = tmp_path.parent / (tmp_path.name + "-reviews")
    isolated.mkdir()
    release, ready = isolated / "release", isolated / "holder-ready"
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys,time\nfrom pathlib import Path\nfrom adlc import heavy_run\n"
            "release,ready=map(Path,sys.argv[1:])\n"
            "with heavy_run.held('isolated holder'):\n"
            " ready.touch()\n while not release.exists(): time.sleep(0.05)\n",
            str(release),
            str(ready),
        ],
        env=dict(os.environ),
    )
    workers: list[tuple[Path, int, subprocess.Popen[str]]] = []
    try:
        deadline = time.monotonic() + 60
        while (
            not ready.exists() and holder.poll() is None and time.monotonic() < deadline
        ):
            time.sleep(0.05)
        assert ready.exists(), "isolated holder did not acquire"
        for number in range(3):
            root = isolated / str(number)
            shutil.copytree(ws.root, root)
            move_lead(root)
            record = state.load(root, SLUG)
            run = next(row for row in record.state["execution"] if row["kind"] == "run")
            worker = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    LEAD_CALLER
                    + "import sys; from pathlib import Path; from adlc import control; "
                    "raise SystemExit(control.main(['verify','demo','--debug','--feature'],root=Path(sys.argv[1])))",
                    str(root),
                ],
                env={
                    **os.environ,
                    "VENV_BIN": str(Path(sys.executable).parent),
                },
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            workers.append((root, run["seq"], worker))
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            rows = [state.load(root, SLUG).state["execution"] for root, _, _ in workers]
            if all(
                any(
                    row.get("reason") == "queue" and row.get("ended") is None
                    for row in record_rows
                )
                for record_rows in rows
            ):
                break
            assert all(worker.poll() is None for _, _, worker in workers)
            time.sleep(0.05)
        for _, _, worker in workers:
            assert worker.poll() is None
        release.touch()
        assert holder.wait(timeout=60) == 0
        for root, run_seq, worker in workers:
            output, error = worker.communicate(timeout=60)
            assert worker.returncode == 0, (output, error)
            current = state.load(root, SLUG)
            assert lifecycle.open_run(current.state)["seq"] == run_seq
            waits = [
                row
                for row in current.state["execution"]
                if row["kind"] == "system-wait"
            ]
            reasons = [row["reason"] for row in waits]
            # A fresh checkout has no retained outcomes to prove before admission.
            assert "queue" in reasons
            assert "tests" in reasons[reasons.index("queue") + 1 :]
            assert all(row["ended"] is not None for row in waits)
    finally:
        release.touch()
        holder.wait(timeout=60)
        for _, _, worker in workers:
            if worker.poll() is None:
                worker.terminate()
            worker.communicate(timeout=60)


def test_named_debug_pass_cannot_close_missing_feature_evidence_with_no_readers(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager

    ws = _code_review_run(debug_workspace)
    for argv in (
        ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
    ):
        subprocess.run(["git", *argv], cwd=ws.root, check=True)
    module = write_test(ws.root, "def test_new():\n    pass\n", "test_new.py")

    @contextmanager
    def expired(command, slug, *, on_wait, **kwargs):
        on_wait(True)
        on_wait(False)
        raise heavy_run.AcquisitionExpired(heavy_run.Waited(4500, "healthy holder"))
        yield

    with monkeypatch.context() as patch:
        patch.setattr(heavy_run, "held", expired)
        verify.run_debug_cases(ws, [], feature=True)
    [original] = entries(ws)
    assert original["feature_reader_modules"] == []
    ws = _missing_evidence_resolve(ws, original)
    report = verify.run_debug_cases(ws, [module + "::test_new"])
    assert report is not None and report.passed
    reviews = next(
        row["reviews"] for row in ws.state["execution"] if row["kind"] == "run"
    )
    with pytest.raises(StateError):
        verify.require_resolved_test_evidence(state.load(ws.root, SLUG), tuple(reviews))
    # The control: a feature rerun with the original readers on the same tree
    # closes the finding, so only the kind of run decided the refusal.
    rerun = verify.run_debug_cases(state.load(ws.root, SLUG), [], feature=True)
    assert rerun is not None and rerun.passed
    verify.require_resolved_test_evidence(state.load(ws.root, SLUG), tuple(reviews))


@pytest.fixture
def delivery_clock(
    case_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[float], dict[str, list[str]], list[dict[str, Any]], dict[str, Any]]:
    """Use recorder events and a controlled command clock at the runner boundary.

    A command whose cost moves the clock past 300 is interrupted there, as a
    termination signal interrupts a real one."""
    interrupted = "a termination signal stopped the recorded command"
    clock = [0.0]
    registry: dict[str, list[str]] = {}
    calls: list[dict[str, Any]] = []
    costs: dict[str, Any] = {}
    monkeypatch.setattr(verify.time, "monotonic", lambda: clock[0])
    real_run = verify.run_selected_cases

    def fresh_clock(*args: Any, **kwargs: Any) -> Any:
        # Each pass starts its own clock at its first command, so the proof
        # pass's collection does not move the locked pass toward its stop.
        clock[0] = 0.0
        return real_run(*args, **kwargs)

    monkeypatch.setattr(verify, "run_selected_cases", fresh_clock)

    def command(
        name: str, argv: tuple[str, ...], cwd: Path, **kwargs: Any
    ) -> verify.Check:
        if name == "frontend-tests":
            calls.append({"frontend": True})
            clock[0] += costs.get("frontend", 1)
            return verify.Check(name, " ".join(argv))
        option = next(arg for arg in argv if arg.startswith("--case-request="))
        request = json.loads(Path(option.partition("=")[2]).read_text())
        calls.append(request)
        nodes = request["ids"]
        found = (
            sorted(node for module in request["modules"] for node in registry[module])
            if nodes is None
            else nodes
        )
        events: list[dict[str, Any]] = [
            {
                "kind": "execution-profile",
                "invocation": request["invocation"],
                "profile": profile_fixture(),
            },
            {"kind": "collection", "ids": found},
        ]
        if costs.get("parallel") and not request.get("ordered"):
            events[0]["profile"].update(
                workers=2, mode="parallel", distribution="worksteal"
            )
        stopped = None
        if not request["collect"] and costs.get("startup_node") in found:
            clock[0] = 300
            events = events[: costs.get("startup_events", 0)]
            stopped = interrupted
        elif request["collect"]:
            clock[0] += costs.get("collection", 1)
            if clock[0] > 300:
                stopped = interrupted
        else:
            for node in found:
                events.append({"kind": "start", "id": node, "seconds": clock[0]})
                cost = costs.get(node, 1)
                clock[0] += cost
                if clock[0] > 300:
                    clock[0] = 300
                    stopped = interrupted
                    phases = ("setup", "call", "teardown")
                    completed = phases.index(costs.get("interrupted_phase", "setup"))
                    if costs.get("failed_phase") == "teardown":
                        completed = 3
                    events.extend(
                        {
                            "kind": "phase",
                            "id": node,
                            "phase": phase,
                            "outcome": (
                                "failed"
                                if costs.get("failed_phase") == phase
                                else "passed"
                            ),
                            "seconds": 1,
                            "xfail": False,
                        }
                        for phase in phases[:completed]
                    )
                    break
                events.extend(
                    {
                        "kind": "phase",
                        "id": node,
                        "phase": phase,
                        "outcome": "passed",
                        "seconds": cost / 3,
                        "xfail": False,
                    }
                    for phase in ("setup", "call", "teardown")
                )
        for event in events:
            if event["kind"] == "phase":
                event["execution_verified"] = True
        if stopped is None:
            events.append({"kind": "session", "exit": 0})
        Path(request["events"]).write_text(
            "".join(json.dumps(e) + "\n" for e in events)
        )
        if stopped:
            clock[0] += 2
        return verify.Check(
            name,
            " ".join(argv),
            returncode=-15 if stopped else 0,
            stopped=stopped,
            cleanup_seconds=2 if stopped else 0,
        )

    monkeypatch.setattr(verify, "run_check", command)
    return clock, registry, calls, costs


def _package_clock_reader(root: Path, repo_root: Path) -> tuple[str, str]:
    """Run the repository's clock-owner assertion against a miniature package."""
    module = "tests/test_adlc_execution.py"
    source = (PACKAGE_ROOT / "tests" / "test_adlc_execution.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    names = {"CLOCK_CALLS", "test_the_observed_instant_has_one_owner"}
    parts = [
        ast.get_source_segment(source, node)
        for node in tree.body
        if (isinstance(node, ast.FunctionDef) and node.name in names)
        or (
            isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id in names
                for target in node.targets
            )
        )
    ]
    package = root / "src/adlc"
    package.mkdir(parents=True, exist_ok=True)
    (package / "clock.py").write_text(
        "from datetime import datetime\ninstant = datetime.now()\n"
    )
    (package / "events.py").write_text("VALUE = 1\n")
    (root / module).write_text(
        "import ast\nfrom pathlib import Path\n"
        + f"PACKAGE = Path({str(package)!r})\n"
        + "\n\n".join(part for part in parts if part)
    )
    return module, module + "::test_the_observed_instant_has_one_owner"


@pytest.mark.parametrize("mutation", ["addition", "content", "unrelated"])
def test_package_scan_retention_observes_package_content_and_membership(
    case_repository: Path, repo_root: Path, mutation: str
) -> None:
    root = case_repository
    _, node = _package_clock_reader(root, repo_root)
    origin = affected.tree_hash(root, "fixture")
    prior = {
        "scope": "final",
        "tree_before": origin,
        "tree_after": origin,
        "suites": {
            "adlc": {"cases": {node: {"outcome": "passed", "origin_tree": origin}}}
        },
    }
    prove_fixture_run(prior)
    if mutation == "unrelated":
        write_test(root, "def test_other():\n    pass\n", "test_other.py")
    else:
        name = "new_module.py" if mutation == "addition" else "events.py"
        (root / "src/adlc" / name).write_text("VALUE = 2\n")
    current = affected.tree_hash(root, "fixture")
    retained_case = verify.retain_completed_case(
        verify.GitChangeFacts(root),
        "adlc",
        node,
        [prior],
        current,
        current_profile=profile_fixture(),
    )
    assert bool(retained_case) is (mutation == "unrelated")


def test_a_failed_frontend_command_fails_the_run_after_the_required_cases(
    case_repository: Path,
    delivery_clock: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = case_repository
    cfg = yaml.safe_load((root / ".adlc/config.yml").read_text(encoding="utf-8"))
    cfg["checks"] = {
        "commands": [
            {
                "name": "frontend-tests",
                "command": ["make", "test-frontend"],
                "scope": "final",
            }
        ]
    }
    (root / ".adlc/config.yml").write_text(
        yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8"
    )
    _, registry, calls, _ = delivery_clock
    optional = write_test(root, "")
    registry[optional] = [optional + "::test_required"]
    command = verify.run_check

    def fail_frontend(*args: Any, **kwargs: Any) -> verify.Check:
        check = command(*args, **kwargs)
        if check.name == "frontend-tests":
            check.returncode = 1
        return check

    monkeypatch.setattr(verify, "run_check", fail_frontend)
    suites, outcome, _ = verify.run_selected_cases(
        root,
        "fixture",
        selection(root, [optional]),
        [],
        "reach",
        frontend_tests=True,
    )
    assert outcome == "failed"
    assert calls[-1] == {"frontend": True}
    assert suites["unit"]["execution"] == "complete"


@pytest.mark.parametrize("interruption", ["tests", "collection"])
@pytest.mark.parametrize(
    "problem",
    [
        "signal",
        "crash",
        "inactivity",
        "malformed",
        "truncated",
        "late-start",
        "missing-collection",
        "wrong-ids",
    ],
)
def test_an_interrupted_required_run_is_incomplete_whatever_its_events(
    case_repository: Path,
    delivery_clock: Any,
    monkeypatch: pytest.MonkeyPatch,
    interruption: str,
    problem: str,
) -> None:
    root = case_repository
    _, registry, _, costs = delivery_clock
    module = write_test(root, "")
    node = module + "::test_case"
    registry[module] = [node]
    costs["collection" if interruption == "collection" else node] = 301
    command = verify.run_check

    def interrupt(*args: Any, **kwargs: Any) -> verify.Check:
        check = command(*args, **kwargs)
        if check.stopped:
            if problem in ("signal", "crash", "inactivity"):
                check.stopped = {
                    "signal": "a termination signal stopped the recorded command",
                    "crash": None,
                    "inactivity": "unit tests stopped after 600 s without valid test progress",
                }[problem]
            else:
                path = kwargs["events_path"]
                events = [json.loads(line) for line in path.read_text().splitlines()]
                if problem == "malformed":
                    events.append({"kind": "unknown"})
                elif problem == "late-start":
                    events.append({"kind": "start", "id": node, "seconds": 300})
                elif problem == "missing-collection":
                    events = [e for e in events if e["kind"] != "collection"]
                    if interruption == "collection":
                        events.append({"kind": "session", "exit": 2})
                elif problem == "wrong-ids":
                    collection = next(
                        event for event in events if event["kind"] == "collection"
                    )
                    collection["ids"] = ["backend/tests/test_other.py::test_case"]
                path.write_text(
                    "".join(json.dumps(e) + "\n" for e in events)
                    + ('{"kind":' if problem == "truncated" else "")
                )
        return check

    monkeypatch.setattr(verify, "run_check", interrupt)
    suites, outcome, _ = verify.run_selected_cases(
        root,
        "fixture",
        selection(root, [module]),
        [],
        "reach",
    )
    assert outcome == "incomplete"
    assert not verify.has_complete_suite_results(suites)


@pytest.mark.parametrize("phase", ["setup", "call", "teardown"])
def test_a_partial_failed_phase_remains_blocking_evidence(
    tmp_path: Path, phase: str
) -> None:
    path = tmp_path / "events"
    node = "backend/tests/test_case.py::test_case"
    path.write_text(
        "\n".join(
            json.dumps(event)
            for event in [
                {"kind": "collection", "ids": [node]},
                {"kind": "start", "id": node, "seconds": 0},
                {
                    "kind": "phase",
                    "id": node,
                    "phase": phase,
                    "outcome": "failed",
                    "xfail": False,
                    "seconds": 1,
                },
            ]
        )
        + "\n"
    )
    events = verify.read_pytest_case_events(path, [node])
    assert node in events["failures"]
    assert not events["cases"]
    assert node in events["started"]


@pytest.mark.parametrize("missing", [False, True])
def test_named_audit_membership_is_required_without_promoting_its_module(
    case_repository: Path, delivery_clock: Any, missing: bool
) -> None:
    root = case_repository
    _, registry, _, _ = delivery_clock
    module = "tests/test_adlc_audit.py"
    (root / module).write_text("def test_audit():\n    pass\n")
    node = module + "::test_audit"
    registry[module] = [module + "::test_unrelated"] + ([] if missing else [node])
    path = root / regression.REGRESSION_PATH
    body = yaml.safe_load(path.read_text())
    body["source_audits"]["all"] = [node]
    path.write_text(yaml.safe_dump(body))
    suites, result, _ = verify.run_selected_cases(
        root, "fixture", selection(root, []), [], "reach"
    )
    assert result == ("incomplete" if missing else "passed")
    assert suites["unit"]["required_subjects"] == [node]
    assert suites["unit"]["ids"] == ([] if missing else [node])
    assert suites["unit"]["missing_required"] == ([node] if missing else [])


def test_directory_audit_is_required_on_each_changed_input(debug_workspace: Workspace) -> None:
    """Keep-list 6: a changed dependency must invalidate the directory audit's pass."""
    ws = debug_workspace
    root = ws.root
    module = write_test(
        root,
        "from pathlib import Path\n"
        "def test_scan():\n"
        "    for source in Path('web').rglob('*.ts'):\n"
        "        assert 'missing_helper' not in source.read_text()\n"
        "def test_unrelated():\n    assert False\n",
    )
    scan = module + "::test_scan"
    other = module + "::test_unrelated"
    smoke = write_test(root, "def test_smoke():\n    assert False\n", "test_smoke.py")
    source = root / "web/page.ts"
    source.parent.mkdir()
    source.write_text("initial\n")
    write_fixture_test_map(
        root, smoke={"application": [smoke]}, source_audits={"all": [scan, other]},
        overrides={
            "safe_trees": ["web/"],
            "reverse_map": {"web/": {
                "readers": [module], "declared_only": True, "audit_cases": [scan],
            }},
        },
    )
    commit_all(root)
    advance_default_branch(root)
    source.write_text("first edit\n")
    assert debug(ws) == 0
    [entry] = entries(ws)
    assert executed(entry) == [scan]
    run = lifecycle.open_run(ws.state)
    assert not verify.phase_test_problems(ws, run).problems
    decision = selection(root, [module], changed=("web/page.ts",))
    assert verify.has_delivery_policy(entry, root, decision=decision)
    missing = copy.deepcopy(entry)
    unit = missing["suites"]["unit"]
    unit.update(required_subjects=[], required_ids=[], ids=[], cases={}, started=[])
    assert verify.has_complete_suite_results(missing["suites"], root=root)
    assert not verify.has_delivery_policy(missing, root, decision=decision)
    rewrite_last_entry(ws, suites=missing["suites"])
    assert verify.phase_test_problems(ws, run).problems
    rewrite_last_entry(ws, suites=entry["suites"])

    # The fixture tracks local stage changes. Include the review stage in
    # its baseline so the same input is the only change on each retry.
    source.write_text("initial\n")
    review = _code_review_run(ws)
    commit_all(root)
    advance_default_branch(root)
    source.write_text("first edit\n")
    first = verify.run_debug_cases(review, [], feature=True)
    retry = verify.run_debug_cases(review, [], feature=True)
    assert first and first.passed and retry and retry.reused_from == first.seq
    rewrite_last_entry(ws, suites=missing["suites"])
    repaired = verify.run_debug_cases(review, [], feature=True)
    assert repaired and repaired.reused_from is None
    assert repaired.suites["unit"]["required_ids"] == [scan]

    passing_runs = entries(ws)
    source.write_text("import missing_helper\n")
    changed = verify.run_debug_cases(review, [], feature=True)
    assert changed and changed.result == "failed"
    assert executed(entries(ws)[-1]) == [scan]
    decision = selection(root, [module], changed=("web/page.ts",))
    suites, result, _ = verify.run_selected_cases(root, SLUG, decision, passing_runs, "reach")
    assert result == "failed"
    assert suites["unit"]["required_ids"] == [scan]
    assert suites["unit"]["cases"][scan]["outcome"] == "failed"


def test_ad712_an_inert_document_adds_no_audit_to_resolve_closure(
    debug_workspace: Workspace,
) -> None:
    """Keep-list 7 (AD-712): an inert document whose name a test module holds
    made closure require every audit, so a complete run of the applicable one
    was refused."""
    root = debug_workspace.root
    module = write_test(
        root,
        "def test_scan():\n    pass\n"
        "def test_unrelated():\n    assert not 'README.md'\n",
    )
    scan = module + "::test_scan"
    source = root / "web/page.ts"
    source.parent.mkdir()
    source.write_text("initial\n")
    write_fixture_test_map(
        root,
        source_audits={"all": [scan, module + "::test_unrelated"]},
        overrides={
            "safe_trees": ["docs/", "web/"],
            "reverse_map": {
                "web/": {
                    "readers": [module], "declared_only": True, "audit_cases": [scan],
                },
                "docs/": [],
            },
        },
    )
    ws, _, review = _closure_resolve(debug_workspace)
    # The fixture tracks local stage changes, so the baseline includes them.
    commit_all(root)
    advance_default_branch(root)
    source.write_text("edited\n")
    inert = {f"{ws.prefix}/operator-note.md", "docs/reviews/README.md"}
    for path in inert:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("What shipped.\n")
        assert affected.is_inert(path, root=root)
    assert set(affected.change_set(root, affected.selection_base(root))) == {
        *inert, "web/page.ts",
    }

    rerun = verify.run_debug_cases(ws, [], feature=True)
    assert rerun is not None and rerun.result == "passed"
    entry = entries(ws)[-1]
    assert executed(entry) == [scan]
    assert verify.require_resolved_test_evidence(ws, (review,))

    # Refusals, each beside the acceptance above as its control: the
    # applicable audit is absent, and a runtime input changed after the run.
    suites = copy.deepcopy(entry["suites"])
    suites["unit"].update(
        required_subjects=[], required_ids=[], ids=[], cases={}, started=[]
    )
    rewrite_last_entry(ws, suites=suites)
    with pytest.raises(StateError):
        verify.require_resolved_test_evidence(ws, (review,))
    rewrite_last_entry(ws, suites=entry["suites"])
    (root / "backend/runtime.py").write_text("VALUE = 1\n")
    with pytest.raises(StateError):
        verify.require_resolved_test_evidence(ws, (review,))


def test_source_corpus_changes_invalidate_audits_but_retain_other_valid_cases(
    case_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = case_repository
    audit = "tests/test_adlc_audit.py"
    (root / audit).write_text("def test_audit():\n    pass\n")
    path = root / regression.REGRESSION_PATH
    body = yaml.safe_load(path.read_text())
    node = audit + "::test_audit"
    body["source_audits"]["all"] = [node]
    path.write_text(yaml.safe_dump(body))
    module = write_test(root, "def test_stable():\n    pass\n")
    stable = module + "::test_stable"
    original = affected.tree_hash(root, "fixture")
    prior = {
        "scope": "final",
        "tree_before": original,
        "tree_after": original,
        "suites": {
            "adlc": {"cases": {node: {"outcome": "passed", "origin_tree": original}}},
            "unit": {"cases": {stable: {"outcome": "passed", "origin_tree": original}}},
        },
    }
    prove_fixture_run(prior)
    write_test(root, "def test_source():\n    pass\n", "test_source.py")
    current = affected.tree_hash(root, "fixture")
    monkeypatch.setattr(
        verify,
        "select_bounded_readers_of_change",
        lambda *a: (selection(root, []), ["backend/tests/test_source.py"]),
    )
    assert (
        verify.retain_completed_case(
            verify.GitChangeFacts(root),
            "adlc",
            node,
            [prior],
            current,
            current_profile=profile_fixture(),
        )
        is None
    )
    assert verify.retain_completed_case(
        verify.GitChangeFacts(root),
        "unit",
        stable,
        [prior],
        current,
        current_profile=profile_fixture(),
    )
    assert verify.retain_completed_case(
        verify.GitChangeFacts(root),
        "adlc",
        node,
        [prior],
        original,
        current_profile=profile_fixture(),
    )


def _failed_in(scope: str, node: str, tree: str = "earlier tree") -> dict[str, Any]:
    return {
        "scope": scope,
        "tree_before": tree,
        "tree_after": tree,
        "suites": {"unit": {"cases": {node: {"outcome": "failed"}}}},
    }


def _passed_in(scope: str, node: str) -> dict[str, Any]:
    run = _failed_in(scope, node)
    run["suites"]["unit"]["cases"][node]["outcome"] = "passed"
    return run


def _with_variable(run: dict[str, Any]) -> dict[str, Any]:
    run["environment"] = {"ADLC_PROBE": "one"}
    return run


def _delivery_subjects(
    root: Path, runs: list[dict[str, Any]], retain_from: str, *modules: str
) -> tuple[dict[str, list[str]], dict[str, set[str]]]:
    return verify._required_delivery_subjects(
        root,
        affected.Decision((), "fixture", modules, unit_narrowed=True),
        {suite: {"modules": []} for suite in verify.SUITES},
        {suite: [] for suite in verify.SUITES},
        {"all": (), "adlc": ()},
        runs,
        retain_from,
    )


def test_an_env_pass_settles_no_owed_delivery_failure(tmp_path: Path) -> None:
    """A delivery check runs the case without the variable, so a pass under
    it is no pass of that case."""
    node = "backend/tests/test_failed.py::test_owed"
    failed = _failed_in("final", node)
    assert verify._owed_delivery_failures([failed, _passed_in("debug", node)]) == set()
    runs = [failed, _with_variable(_passed_in("debug", node))]
    assert verify._owed_delivery_failures(runs) == {("unit", node)}
    required, _ = _delivery_subjects(tmp_path, runs, "final")
    assert node in required["unit"]


def test_an_env_run_neither_hides_nor_adds_a_prior_failure(tmp_path: Path) -> None:
    module = "backend/tests/test_cases.py"
    hidden, added = module + "::test_hidden", module + "::test_added"
    newer = _with_variable(_passed_in("debug", hidden))
    newer["suites"]["unit"]["cases"][added] = {"outcome": "failed"}
    _, prior = _delivery_subjects(
        tmp_path, [_failed_in("debug", hidden), newer], "debug", module
    )
    assert prior["unit"] == {hidden}


def test_an_env_origin_supplies_no_retention(case_repository: Path) -> None:
    """A plain entry that retained a case from a run with a variable passes
    on an outcome that never ran without it."""
    root = case_repository
    module = write_test(root, "def test_case():\n    pass\n")
    node = module + "::test_case"
    tree = affected.tree_hash(root, "fixture")
    origin = prove_fixture_run(
        {
            "scope": "debug",
            "tree_before": tree,
            "tree_after": tree,
            "suites": {
                "unit": {"cases": {node: {"outcome": "passed", "origin_tree": tree}}}
            },
        }
    )
    copied = copy.deepcopy(origin)
    copied["seq"] = 2
    copied["suites"]["unit"]["cases"][node]["retained"] = True

    def retained_case() -> dict[str, Any] | None:
        return verify.retain_completed_case(
            verify.GitChangeFacts(root),
            "unit",
            node,
            [origin, copied],
            tree,
            scope="debug",
            current_profile=profile_fixture(),
        )

    assert retained_case() is not None
    _with_variable(origin)
    assert retained_case() is None


@pytest.mark.parametrize("tree", ["the same tree", "another tree"])
def test_a_case_that_a_delivery_check_failed_is_required_by_the_next_one(
    case_repository: Path, delivery_clock: Any, tree: str
) -> None:
    """The next check omits the failed case's module: it runs the case, and
    only the case, whatever tree it tests."""
    root = case_repository
    cfg = yaml.safe_load((root / ".adlc/config.yml").read_text(encoding="utf-8"))
    cfg["checks"] = {
        "commands": [
            {
                "name": "frontend-tests",
                "command": ["make", "test-frontend"],
                "scope": "final",
            }
        ]
    }
    (root / ".adlc/config.yml").write_text(
        yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8"
    )
    _, registry, calls, _ = delivery_clock
    failed = write_test(root, "", "test_failed.py")
    chosen = write_test(root, "", "test_chosen.py")
    node, sibling = failed + "::test_owed", failed + "::test_sibling"
    registry[failed] = [node, sibling]
    registry[chosen] = [chosen + "::test_case"]
    current = affected.tree_hash(root, "fixture")
    prior = _failed_in("final", node, current if tree == "the same tree" else "other")
    suites, outcome, _ = verify.run_selected_cases(
        root, "fixture", selection(root, [chosen]), [prior], "reach"
    )
    scope = suites["unit"]
    assert outcome == "passed"
    assert node in scope["required_subjects"]
    assert scope["cases"][node]["outcome"] == "passed"
    assert sibling not in scope["required_subjects"]
    assert sibling not in scope["cases"]
    assert [sibling] not in [call["ids"] for call in calls]


@pytest.mark.parametrize("outcome", ["skipped", "xfailed"])
@pytest.mark.parametrize("scope", ["debug", "final"])
def test_a_later_skip_or_expected_failure_does_not_settle_a_delivery_failure(
    case_repository: Path, delivery_clock: Any, scope: str, outcome: str
) -> None:
    """A skipped case did not pass: the next check still runs it."""
    root = case_repository
    _, registry, _, _ = delivery_clock
    failed = write_test(root, "", "test_failed.py")
    chosen = write_test(root, "", "test_chosen.py")
    node = failed + "::test_owed"
    registry[failed] = [node]
    registry[chosen] = [chosen + "::test_case"]
    later = _passed_in(scope, node)
    later["suites"]["unit"]["cases"][node]["outcome"] = outcome
    suites, result, _ = verify.run_selected_cases(
        root,
        "fixture",
        selection(root, [chosen]),
        [_failed_in("final", node), later],
        "reach",
    )
    assert result == "passed"
    assert node in suites["unit"]["required_subjects"]
    assert suites["unit"]["cases"][node]["outcome"] == "passed"


@pytest.mark.parametrize(
    "change",
    [
        "distributions",
        "implementation",
        "version",
        "system",
        "architecture",
        "options",
        "configuration",
        "plugins",
        "keyword",
        "marker",
        "runner",
        "parameter",
    ],
)
@pytest.mark.parametrize(
    "scopes", [("debug", "debug"), ("final", "final"), ("debug", "final")]
)
def test_execution_equivalence_rejects_changed_inputs(
    case_repository: Path, change: str, scopes: tuple[str, str]
) -> None:
    root = case_repository
    tree = affected.tree_hash(root, "fixture")
    node = "backend/tests/test_cases.py::test_case[exact parameter]"
    prior = prove_fixture_run(
        {
            "scope": scopes[0],
            "tree_before": tree,
            "tree_after": tree,
            "suites": {
                "unit": {"cases": {node: {"outcome": "passed", "origin_tree": tree}}}
            },
        }
    )
    current = profile_fixture()
    if change in current["runtime"]:
        current["runtime"][change] = (
            "e" * 64 if change == "distributions" else "different"
        )
    elif change in ("options", "configuration", "plugins"):
        current[change] = "e" * 64
    elif change in ("keyword", "marker"):
        current["selection"][change] = "different"
    elif change == "runner":
        current["runner"]["DEBUG"] = "True"
    elif change == "parameter":
        node = node.replace("exact parameter", "other parameter")
    assert (
        verify.retain_completed_case(
            verify.GitChangeFacts(root),
            "unit",
            node,
            [prior],
            tree,
            scope=scopes[1],
            current_profile=current,
        )
        is None
    )


@pytest.mark.parametrize("later_scope", ["debug", "final"])
@pytest.mark.parametrize("later_outcome", ["failed", "partial", "unfinished"])
def test_later_cross_scope_execution_blocks_an_older_pass(
    case_repository: Path, later_scope: str, later_outcome: str
) -> None:
    root = case_repository
    tree = affected.tree_hash(root, "fixture")
    node = "backend/tests/test_cases.py::test_case"
    prior = prove_fixture_run(
        {
            "scope": "final" if later_scope == "debug" else "debug",
            "tree_before": tree,
            "tree_after": tree,
            "suites": {
                "unit": {"cases": {node: {"outcome": "passed", "origin_tree": tree}}}
            },
        }
    )
    suite: dict[str, Any] = {"cases": {}}
    if later_outcome == "failed":
        suite["cases"][node] = {"outcome": "failed"}
    elif later_outcome == "partial":
        suite["failures"] = {node: {"outcome": "error"}}
    else:
        suite["started"] = {node: 1}
    later = {"scope": later_scope, "suites": {"unit": suite}}
    assert (
        verify.retain_completed_case(
            verify.GitChangeFacts(root),
            "unit",
            node,
            [prior, later],
            tree,
            current_profile=profile_fixture(),
        )
        is None
    )


def change_execution_profile(monkeypatch: pytest.MonkeyPatch, **changes: Any) -> None:
    """Every execution reports settings that differ from its collection's."""
    read = verify.read_pytest_case_events

    def changed(
        path: Path, expected: list[str] | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        events = read(path, expected, **kwargs)
        if expected is not None:
            events["profile"].update(changes)
        return events

    monkeypatch.setattr(verify, "read_pytest_case_events", changed)


def test_profile_disagreement_collects_again_and_runs_the_discarded_cases(
    case_repository: Path, delivery_clock: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = case_repository
    clock, registry, calls, _ = delivery_clock
    module = write_test(root, "")
    first, new = module + "::test_first", module + "::test_new"
    registry[module] = [first]
    write_settings(root, unit=(module,))
    decision = selection(root, [module])
    suites, outcome, _ = verify.run_selected_cases(
        root, "fixture", decision, [], "reach"
    )
    original = record(root, suites, 1, outcome)
    clock[0] = 0
    calls.clear()
    registry[module].append(new)
    change_execution_profile(monkeypatch, options="f" * 64)
    suites, outcome, _ = verify.run_selected_cases(
        root, "fixture", decision, [original], "reach"
    )
    suite = suites["unit"]
    assert outcome == "passed"
    assert not suite["pending"] and "stopped" not in suite
    assert not suite["cases"][first].get("retained")
    assert suite["cases"][first]["invocation"] != suite["cases"][new]["invocation"]
    assert [(call["collect"], call["ids"]) for call in calls] == [
        (True, None),
        (False, [new]),
        (True, None),
        (False, [first]),
    ]
    entry = record(root, suites, 2, outcome)
    case = entry["suites"]["unit"]["cases"][new]
    assert entry["execution_profiles"][case["invocation"]]["options"] == "f" * 64


@pytest.mark.parametrize("interrupted", [False, True])
def test_recollection_runs_the_current_membership_of_a_required_module(
    case_repository: Path,
    delivery_clock: Any,
    monkeypatch: pytest.MonkeyPatch,
    interrupted: bool,
) -> None:
    """Settings that change what a module collects must not leave the run asking
    for a case the module no longer lists, nor drop a case that it lists new."""
    root = case_repository
    clock, registry, calls, costs = delivery_clock
    module = write_test(root, "")
    old, other = module + "::test_value[old]", module + "::test_other"
    extra, new = module + "::test_extra", module + "::test_value[new]"
    registry[module] = [old, other]
    write_settings(root, unit=(module,))
    decision = selection(root, [module])
    suites, outcome, _ = verify.run_selected_cases(
        root, "fixture", decision, [], "reach"
    )
    original = record(root, suites, 1, outcome)
    clock[0] = 0
    calls.clear()
    registry[module].append(extra)
    change_execution_profile(monkeypatch, options="f" * 64)
    run_check = verify.run_check

    def membership_changes(*args: Any, **kwargs: Any) -> verify.Check:
        check = run_check(*args, **kwargs)
        if any(not call.get("collect", True) for call in calls):
            registry[module] = [other, extra, new]
        return check

    monkeypatch.setattr(verify, "run_check", membership_changes)
    if interrupted:
        costs[new] = 301
    suites, outcome, _ = verify.run_selected_cases(
        root, "fixture", decision, [original], "reach"
    )
    suite = suites["unit"]
    requested = [node for call in calls if not call["collect"] for node in call["ids"]]
    assert old not in requested and old not in suite["ids"]
    assert old not in suite["cases"] and old not in suite["pending"]
    assert set(suite["required_ids"]) == {other, extra, new}
    if interrupted:
        assert outcome == "incomplete"
        assert new in suite["pending"]
        assert not verify.required_selection_complete(suites)
    else:
        assert outcome == "passed"
        assert not suite["pending"] and "stopped" not in suite
        assert set(suite["cases"]) == {other, extra, new}
        assert not any(case.get("retained") for case in suite["cases"].values())
        assert verify.required_selection_complete(suites)


def test_later_debug_failure_becomes_required_delivery_work(
    case_repository: Path, delivery_clock: Any
) -> None:
    root = case_repository
    _, registry, _, _ = delivery_clock
    module = write_test(root, "")
    node = module + "::test_case"
    registry[module] = [node]
    prior = {
        "scope": "debug",
        "suites": {"unit": {"failures": {node: {"outcome": "failed"}}}},
    }
    suites, outcome, _ = verify.run_selected_cases(
        root,
        "fixture",
        selection(root, [module], qualified_readers=()),
        [prior],
        "reach",
    )
    assert outcome == "passed"
    assert suites["unit"]["required_subjects"] == [node]


def test_fixture_with_unproved_external_input_forces_execution(
    case_repository: Path,
) -> None:
    root = case_repository
    module = write_test(
        root,
        "def test_external(request):\n    request.node.user_properties.append(('adlc_external_inputs_verified', False))\n",
    )
    write_settings(root, unit=(module,))
    decision = selection(root, [module])
    first, outcome, _ = verify.run_selected_cases(
        root, "fixture", decision, [], "reach"
    )
    assert outcome == "passed"
    original = record(root, first, 1, outcome)
    second, outcome, checks = verify.run_selected_cases(
        root, "fixture", decision, [original], "reach"
    )
    assert outcome == "passed" and any(c.name == "tests" for c in checks)
    assert not second["unit"]["cases"][module + "::test_external"]["retained"]


@pytest.mark.parametrize("input_change", ["plugin", "configuration"])
def test_real_plugin_or_configured_option_change_prevents_retention(
    case_repository: Path, monkeypatch: pytest.MonkeyPatch, input_change: str
) -> None:
    root = case_repository
    (root / "conftest.py").write_text(
        "import os, types\ndef pytest_configure(config):\n"
        "    if os.environ.get('PROFILE_INPUT'):\n"
        "        if os.environ.get('PROFILE_KIND') == 'plugin':\n"
        "            config.pluginmanager.register(types.ModuleType('fixture_extra_plugin'), 'fixture_extra_plugin')\n"
        "        else:\n"
        "            config.option.fixture_configured_value = True\n"
    )
    monkeypatch.setenv("PROFILE_KIND", input_change)
    module = write_test(root, "def test_case():\n    pass\n")
    write_settings(root, unit=(module,))
    decision = selection(root, [module])
    first, outcome, _ = verify.run_selected_cases(
        root, "fixture", decision, [], "reach"
    )
    assert outcome == "passed"
    original = record(root, first, 1, outcome)
    monkeypatch.setenv("PROFILE_INPUT", "changed")
    second, outcome, _ = verify.run_selected_cases(
        root, "fixture", decision, [original], "reach"
    )
    assert outcome == "passed"
    assert not second["unit"]["cases"][module + "::test_case"]["retained"]


def test_installed_distribution_fingerprint_changes_with_the_installed_version(
    monkeypatch: pytest.MonkeyPatch,
    repo_root: Path,
) -> None:
    import importlib.metadata
    import runpy

    from adlc import resources

    runtime_profile = runpy.run_path(str(resources.pytest_plugin_path()))[
        "runtime_profile"
    ]

    def fingerprint(name: str, version: str) -> str:
        distribution = SimpleNamespace(metadata={"Name": name, "Version": version})
        monkeypatch.setattr(
            importlib.metadata,
            "distributions",
            lambda: [distribution],
        )
        return runtime_profile()["distributions"]

    assert fingerprint("example-package", "2.0") != fingerprint(
        "example-package", "1.0"
    )


@pytest.mark.parametrize(
    ("unmatched_failure", "base_change"),
    [
        pytest.param(False, "same-base", id="proved-control"),
        pytest.param(True, "same-base", id="unmatched-failure"),
        pytest.param(False, "relevant", id="relevant-base-change"),
    ],
)
def test_only_base_proved_failures_close_missing_feature_evidence(
    debug_workspace: Workspace,
    repo_root: Path,
    unmatched_failure: bool,
    base_change: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed feature run closes a missing-evidence finding only when a base
    run of the current base proves each failure. The control case has the same
    setup with every failure proved, and it closes the finding."""
    ws = _code_review_run(debug_workspace)
    policy_file = ws.root / policy.POLICY_PATH
    policy_file.parent.mkdir(parents=True, exist_ok=True)
    policy_file.write_text(
        resources.read_reference("model-policy.yml"), encoding="utf-8"
    )
    source = "\n".join(
        f"def test_failure_{index}():\n    assert 1 == 2\n" for index in range(10)
    )
    reader = write_test(ws.root, source, "test_proved.py")
    audit = write_test(ws.root, "def test_audit():\n    pass\n", "test_audit.py") + "::test_audit"
    audit_path = ws.root / regression.REGRESSION_PATH
    audit_config = yaml.safe_load(audit_path.read_text())
    audit_config["source_audits"]["all"] = [audit]
    audit_path.write_text(yaml.safe_dump(audit_config))
    map_path = ws.root / ".adlc/test-map.yml"
    mapping = yaml.safe_load(map_path.read_text())
    mapping["safe_trees"] = ["frontend/"]
    mapping.setdefault("reverse_map", {})["frontend/view.ts"] = []
    map_path.write_text(yaml.safe_dump(mapping))
    commit_all(ws.root)
    for args in (
        ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
    ):
        subprocess.run(["git", *args], cwd=ws.root, check=True)
    nodes = [reader + f"::test_failure_{index}" for index in range(10)]
    assert debug(ws, "--base", *nodes) == 0
    proof_entry = entries(ws)[-1]
    if base_change == "relevant":
        write_test(ws.root, "SHARED_INPUT = True\n\n" + source, "test_proved.py")
        commit_all(ws.root)
        subprocess.run(
            ["git", "update-ref", "refs/remotes/origin/main", "HEAD"],
            cwd=ws.root,
            check=True,
        )
    current_base = affected.selection_base(ws.root)
    assert (current_base == proof_entry["commit"]) == (base_change == "same-base")
    original = _record_missing_review(ws, [reader])
    other = _record_missing_review(ws, [reader])
    ws = _missing_evidence_resolve(ws, original)
    entry = ws.state["history"][-1]
    path = f"{ws.prefix}/code-review-extra.md"
    (ws.root / path).write_text(
        (ws.root / entry["review"])
        .read_text()
        .replace("F1", "F2")
        .replace(
            f"Verification run: {original['seq']}", f"Verification run: {other['seq']}"
        )
    )
    ws.state["history"].append(
        {
            **entry,
            "seq": state.next_seq(ws.state),
            "review": path,
            "findings": ["F2"],
            "started": other["started"],
            "finished": other["finished"],
        }
    )
    lifecycle.open_run(ws.state)["reviews"].append(path)
    state.save(ws)
    reviews = tuple(lifecycle.open_run(ws.state)["reviews"])
    write_test(ws.root, "def test_new():\n    pass\n", "test_new.py")
    if unmatched_failure:
        write_test(ws.root, "def test_new():\n    assert False\n", "test_new.py")
    assert debug(ws, "--feature", reader) == 1
    assert entries(ws)[-1]["result"] == "failed"
    current = state.load(ws.root, SLUG)
    if unmatched_failure or base_change == "relevant":
        with pytest.raises(StateError):
            verify.require_resolved_test_evidence(current, reviews)
    else:
        verify.require_resolved_test_evidence(current, reviews)
        # AD-620: a current Python-independent selection excludes global audits.
        from copy import deepcopy
        from dataclasses import replace

        runs = entries(ws)
        decision, detail = verify._request(SLUG, "reach", ws.root, predict=False)
        independent = replace(decision, changed=("frontend/view.ts",))
        assert affected.python_independent_paths(independent.changed, root=ws.root)
        evidence_path = verify._records_path(ws.root, SLUG)
        before = (current.path.read_bytes(), evidence_path.read_bytes())
        for condition in ("independent", "dependent", "unknown", "earlier", "readers", "unknown-tree", "changed-tree", "incomplete"):
            trial = deepcopy(runs)
            candidate = trial[-1]
            suite = candidate["suites"]["unit"]
            suite["required_subjects"] = [n for n in suite["required_subjects"] if n != audit]
            suite["required_ids"] = [n for n in suite["required_ids"] if n != audit]
            selected = independent
            if condition == "dependent":
                selected = replace(independent, changed=("backend/app.py",))
            elif condition == "unknown":
                selected = replace(independent, baseline="unresolved")
            elif condition == "earlier":
                candidate["started"] = "2000-01-01T00:00:00Z"
            elif condition == "readers":
                candidate["feature_reader_modules"] = []
            elif condition == "unknown-tree":
                candidate["tree_before"] = candidate["tree_after"] = "unknown"
            elif condition == "changed-tree":
                candidate["tree_after"] = "changed"
            elif condition == "incomplete":
                candidate["required_selection_complete"] = False
            with monkeypatch.context() as patch:
                patch.setattr(verify, "_load_records", lambda path, trial=trial: (trial, None))
                patch.setattr(verify, "_request", lambda *a, selected=selected, **k: (selected, detail))
                patch.setattr(verify, "_observable_changes", lambda *a, selected=selected: list(selected.changed))
                if condition == "independent":
                    verify.require_resolved_test_evidence(current, reviews)
                else:
                    with pytest.raises(StateError):
                        verify.require_resolved_test_evidence(current, reviews)
            assert (current.path.read_bytes(), evidence_path.read_bytes()) == before
        # Control: restoring the applicable audits admits Python-dependent evidence.
        verify.require_resolved_test_evidence(current, reviews)


def test_a_directory_conftest_counts_only_for_the_cases_below_it() -> None:
    """A collection of the whole unit suite loads the console's conftest, and a
    run of backend modules does not; delivery run 30 of
    `sentry-logging-beside-primary-log-sink` stopped on that difference."""
    collection = profile_fixture()
    collection["plugins"] = sorted(
        ["pytest", "tests/conftest.py", "tools.cli_tests.conftest"]
    )
    execution = {**collection, "plugins": ["pytest", "tests/conftest.py"]}
    backend = "backend/tests/test_capabilities.py"
    console = "tools/cli_tests/test_client.py"
    assert not verify.equivalent_execution_profiles(collection, execution)
    assert verify.equivalent_execution_profiles(collection, execution, backend)
    # The console case needs its own conftest when its original run and the
    # current collection are compared.
    assert not verify.equivalent_execution_profiles(collection, execution, console)
    # A new execution that ran no console module confirms only the settings
    # outside directory conftests.
    assert verify.equivalent_execution_profiles(
        collection, execution, console, conftests=False
    )
    # Any other difference still breaks equivalence.
    changed = {**execution, "options": "d" * 64}
    assert not verify.equivalent_execution_profiles(
        collection, changed, backend, conftests=False
    )
    other = {**execution, "plugins": ["pytest", "tests/conftest.py", "extra_plugin"]}
    assert not verify.equivalent_execution_profiles(
        collection, other, console, conftests=False
    )


def test_a_tools_run_confirms_backend_cases_without_the_startup_conftests() -> None:
    """Run 9 of `one-name-for-the-ai-assistant` stopped with `execution
    settings differ from collection proof`: its last invocation ran a `tools/`
    module, which loads neither the backend conftests nor the plugin they
    register, and it confirmed retained backend cases."""
    collection = profile_fixture()
    collection["plugins"] = sorted(
        [
            "pytest",
            "adlc_pytest_plugin",
            "adlc_pytest_plugin.PytestCaseRecorder",
            "conftest.py",
            "tests/conftest.py",
        ]
    )
    execution = {
        **collection,
        "plugins": ["pytest", "tools.persona_harness_tests.conftest"],
    }
    backend = "backend/tests/test_payment_pages.py"
    assert verify.equivalent_execution_profiles(
        collection, execution, backend, conftests=False
    )
    # The case's own original run still needs the conftests it ran under.
    assert not verify.equivalent_execution_profiles(collection, execution, backend)
    # A plugin outside the conftests still breaks equivalence.
    other = {**execution, "plugins": [*execution["plugins"], "extra_plugin"]}
    assert not verify.equivalent_execution_profiles(
        collection, other, backend, conftests=False
    )


def test_retention_digest_normalization_ignores_only_adlc_plugin_attachment(
    tmp_path: Path,
) -> None:
    """ADLC keep-list item 6: differing `adlc_pytest_plugin` attachment across
    sessions (`PYTEST_PLUGINS`, `PYTEST_ADDOPTS`, `PYTHONPATH`, `-p`) yields
    equivalent execution settings and profiles, while non-ADLC plugins or flags
    still invalidate equivalence."""
    from adlc import resources

    plugin_dir = str(resources.pytest_plugin_path().parent)
    materialized_dir = str(
        (tmp_path / ".adlc/local/share/adlc/pytest_plugin").resolve()
    )
    base_env = verify._normalized_execution_environment(tmp_path, {})
    attached_env = verify._normalized_execution_environment(
        tmp_path,
        {
            "PYTEST_PLUGINS": "adlc_pytest_plugin",
            "PYTEST_ADDOPTS": "-p adlc_pytest_plugin -padlc_pytest_plugin -p=adlc_pytest_plugin",
            "PYTHONPATH": os.pathsep.join([plugin_dir, materialized_dir]),
        },
    )
    assert attached_env == base_env

    # Controls: unrelated plugins, addopts, or PYTHONPATH entries stay fingerprinted.
    assert verify._normalized_execution_environment(
        tmp_path, {"PYTEST_PLUGINS": "adlc_pytest_plugin,other_plugin"}
    ) == {"PYTEST_PLUGINS": "other_plugin"}
    assert verify._normalized_execution_environment(
        tmp_path,
        {"PYTEST_ADDOPTS": "-p adlc_pytest_plugin -p other_plugin --strict-markers"},
    ) == {"PYTEST_ADDOPTS": "-p other_plugin --strict-markers"}
    assert verify._normalized_execution_environment(
        tmp_path, {"PYTHONPATH": os.pathsep.join([plugin_dir, "/custom/lib"])}
    ) == {"PYTHONPATH": "/custom/lib"}

    # Execution profiles exclude `adlc_pytest_plugin` and `adlc_pytest_plugin.*`
    # while keeping unrelated plugins.
    p_attached = profile_fixture()
    p_attached["plugins"] = [
        "pytest",
        "adlc_pytest_plugin",
        "adlc_pytest_plugin.PytestCaseRecorder",
        "fixture_plugin",
    ]
    p_clean = profile_fixture()
    assert verify.equivalent_execution_profiles(p_attached, p_clean)
    p_extra = {**p_clean, "plugins": [*p_clean["plugins"], "third_party_plugin"]}
    assert not verify.equivalent_execution_profiles(p_attached, p_extra)


@pytest.mark.parametrize("phase", ["call", "setup", "teardown"])
def test_delivery_retries_only_the_failed_case_with_the_original_configuration(
    case_repository: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    root = case_repository
    counter = root.parent / (root.name + "-attempts")
    monkeypatch.setenv("RETRY_COUNTER", str(counter))
    text = (
        "import os\nfrom pathlib import Path\nimport pytest\n"
        "def record(name):\n"
        "    path = Path(os.environ['RETRY_COUNTER'])\n"
        "    previous = path.read_text() if path.exists() else ''\n"
        "    with path.open('a') as output:\n        output.write(name + '\\n')\n"
        "    return previous.count(name)\n"
        "@pytest.fixture\ndef flaky():\n"
        + (
            "    assert record('flaky') > 0, 'temporary setup failure'\n"
            if phase == "setup"
            else ""
        )
        + "    yield\n"
        + (
            "    assert record('flaky') > 0, 'temporary teardown failure'\n"
            if phase == "teardown"
            else ""
        )
        + "def test_flaky(flaky):\n"
        + (
            "    assert record('flaky') > 0, 'temporary call failure'\n"
            if phase == "call"
            else "    pass\n"
        )
        + "def test_neighbor():\n    record('neighbor')\n"
    )
    module = write_test(root, text)
    tree = affected.tree_hash(root, "fixture")
    suites, outcome, checks = verify.run_selected_cases(
        root, "fixture", selection(root, [module], changed=(module,)), [], "reach"
    )
    node = module + "::test_flaky"
    case = suites["unit"]["cases"][node]
    assert counter.read_text().splitlines().count("flaky") == 2
    assert counter.read_text().splitlines().count("neighbor") == 1
    assert outcome == "incomplete"
    assert verify.retry_passed(node, case, root=root)
    assert verify.case_outcome(node, case, root=root) == "incomplete"
    assert [a["outcome"] for a in case["attempts"]] == [
        "failed" if phase == "call" else "error",
        "passed",
    ]
    assert {a["profile"]["mode"] for a in case["attempts"]} == {"serial"}
    assert {a["tree"] for a in case["attempts"]} == {tree}
    original = next(c for c in checks if c.failed_tests)
    assert original.returncode != 0 and original.failed_tests == [node]
    assert not verify.has_complete_suite_results(suites, root=root)
    defect, occurrence, _ = linear.flaky_diagnostic(
        "unit", node, case, 1, "a" * 40, "b" * 40, root=root
    )
    (root / ".adlc").mkdir(parents=True, exist_ok=True)
    (root / ".adlc" / "config.yml").write_text(
        "version: 1\nlinear:\n  project_id: proj-default\n", encoding="utf-8"
    )
    case["owner"] = dict(
        status="confirmed",
        suite="unit",
        run=1,
        source="a" * 40,
        target="b" * 40,
        defect=defect,
        occurrence=occurrence,
        identifier="ENG-42",
        url="https://linear.app/acme/issue/ENG-42",
        workspace="ws1",
        team="ENG",
        project="proj-default",
    )
    report = verify.Report(
        checks,
        "a" * 40,
        "now",
        [],
        tree_before=tree,
        tree_after=tree,
        scope="final",
        final_result="passed",
        suites=suites,
        root=root,
    )
    assert verify.has_complete_suite_results(suites, root=root)
    assert report.passed
    saved = verify._record_entry(report, 1)
    retained = verify.retain_completed_case(
        verify.GitChangeFacts(root),
        "unit",
        node,
        [saved],
        tree,
        current_profile=case["attempts"][1]["profile"],
    )
    assert retained is not None and retained["retained"]
    later = copy.deepcopy(saved)
    later["seq"] = 2
    later["suites"]["unit"]["cases"][node] = case["attempts"][0]
    assert (
        verify.retain_completed_case(
            verify.GitChangeFacts(root),
            "unit",
            node,
            [saved, later],
            tree,
            current_profile=case["attempts"][1]["profile"],
        )
        is None
    )
    if phase == "call":
        (root / module).write_text(
            text.replace(
                "def test_flaky(flaky):\n",
                "def test_flaky(flaky):\n    assert 2 == 2\n",
            )
        )
        changed = affected.tree_hash(root, "fixture")
        assert (
            verify.retain_completed_case(
                verify.GitChangeFacts(root),
                "unit",
                node,
                [saved],
                changed,
                current_profile=case["attempts"][1]["profile"],
            )
            is None
        )
        fresh, outcome, _ = verify.run_selected_cases(
            root,
            "fixture",
            selection(root, [module], changed=(module,)),
            [saved],
            "reach",
        )
        assert outcome == "passed"
        assert not fresh["unit"]["cases"][node]["retained"]
        assert "attempts" not in fresh["unit"]["cases"][node]


@pytest.mark.parametrize("retry", ["fail", "skip", "xfail", "xpass"])
def test_a_retry_without_an_ordinary_pass_still_blocks_delivery(
    case_repository: Path, monkeypatch: pytest.MonkeyPatch, retry: str
) -> None:
    root = case_repository
    counter = root.parent / (root.name + "-retry")
    monkeypatch.setenv("RETRY_COUNTER", str(counter))
    action = {
        "fail": "assert False",
        "skip": "pytest.skip('skip')",
        "xfail": "pytest.xfail('expected')",
        "xpass": "request.node.add_marker(pytest.mark.xfail)",
    }[retry]
    module = write_test(
        root,
        "import os\nfrom pathlib import Path\nimport pytest\ndef test_flaky(request):\n    path = Path(os.environ['RETRY_COUNTER'])\n    if not path.exists():\n        path.touch()\n        assert False, 'first failure'\n    "
        + action
        + "\n",
    )
    suites, outcome, _ = verify.run_selected_cases(
        root, "fixture", selection(root, [module]), [], "reach"
    )
    assert outcome == "failed"
    case = suites["unit"]["cases"][module + "::test_flaky"]
    assert len(case["attempts"]) == 2
    assert not verify.retry_passed(module + "::test_flaky", case, root=root)
    assert not verify.has_complete_suite_results(suites, root=root)


@pytest.mark.parametrize(
    "defect", ["identity", "runtime", "missing-phase", "cleanup", "tree"]
)
def test_retry_uncertainty_preserves_attempts_and_leaves_delivery_incomplete(
    case_repository: Path, monkeypatch: pytest.MonkeyPatch, defect: str
) -> None:
    root = case_repository
    counter = root.parent / (root.name + "-state")
    monkeypatch.setenv("RETRY_COUNTER", str(counter))
    module = write_test(
        root,
        "import os\nfrom pathlib import Path\nimport pytest\n"
        "@pytest.mark.parametrize('name', ['first', 'second'])\n"
        "def test_flaky(name):\n"
        "    path = Path(os.environ['RETRY_COUNTER']).with_suffix('.' + name)\n"
        "    if not path.exists():\n"
        "        path.touch()\n"
        "        assert False, 'temporary'\n",
    )
    run_check = verify.run_check
    executions = []

    def uncertain(name, command, cwd, **kwargs):
        check = run_check(name, command, cwd, **kwargs)
        if name != "tests":
            return check
        executions.append(check)
        path = kwargs["events_path"]
        if len(executions) == 2:
            rows = [json.loads(row) for row in path.read_text().splitlines()]
            if defect == "identity":
                for row in rows:
                    if row["kind"] == "collection":
                        row["ids"] = []
            elif defect == "runtime":
                rows[0]["profile"]["runtime"]["version"] = "changed"
            elif defect == "missing-phase":
                rows = [
                    row
                    for row in rows
                    if not (
                        row["kind"] == "phase"
                        and row["phase"] == "teardown"
                        and row["id"] == module + "::test_flaky[second]"
                    )
                ]
            elif defect == "cleanup":
                check.stopped = "cleanup uncertainty"
            elif defect == "tree":
                (root / "changed.py").write_text("changed = True\n")
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return check

    monkeypatch.setattr(verify, "run_check", uncertain)
    suites, outcome, _ = verify.run_selected_cases(
        root, "fixture", selection(root, [module], changed=(module,)), [], "reach"
    )
    assert outcome == "incomplete"
    assert len(executions) == 2
    for name in ("first", "second"):
        node = f"{module}::test_flaky[{name}]"
        case = suites["unit"]["cases"][node]
        assert case["attempts"][0]["outcome"] == "failed"
        assert not verify.retry_passed(node, case, root=root)
    assert not verify.has_complete_suite_results(suites, root=root)


def test_retry_requests_cannot_start_paid_acceptance_cases(
    case_repository, monkeypatch
):
    root = case_repository
    (root / "backend/tests/acceptance").mkdir()
    module = write_test(
        root,
        "def test_paid():\n    raise AssertionError('paid body ran')\n",
        "acceptance/test_paid.py",
    )
    path = root / "request.json"
    payload = {"suite": "unit", "modules": [module], "ids": [module + "::test_paid"]}
    path.write_text(json.dumps(payload))
    assert verify._build_pytest_invocation(root, payload, path) is None


def test_real_connection_failure_records_safe_type_and_errno_without_publishing_text(
    case_repository, monkeypatch
):
    root = case_repository
    counter = root.parent / (root.name + "-connection")
    monkeypatch.setenv("RETRY_COUNTER", str(counter))
    module = write_test(
        root,
        "import os\nfrom pathlib import Path\ndef test_flaky():\n    path = Path(os.environ['RETRY_COUNTER'])\n    if not path.exists():\n        path.touch()\n        raise ConnectionRefusedError(61, 'SENTINEL_CREDENTIAL TOKEN=value customer text')\n",
    )
    suites, outcome, _ = verify.run_selected_cases(
        root, "fixture", selection(root, [module]), [], "reach"
    )
    node = module + "::test_flaky"
    case = suites["unit"]["cases"][node]
    assert outcome == "incomplete" and verify.retry_passed(node, case, root=root)
    failure = case["attempts"][0]["phases"]["call"]["failure"]
    assert failure["exception_type"] == "builtins.ConnectionRefusedError"
    assert failure["errno"] == 61 and "SENTINEL_CREDENTIAL" in failure["message"]
    _, _, body = linear.flaky_diagnostic(
        "unit", node, case, 1, "a" * 40, "b" * 40, root=root
    )
    facts = json.loads(body.split("\n", 2)[2])
    assert (
        facts["exception_type"] == "builtins.ConnectionRefusedError"
        and facts["errno"] == 61
    )
    assert not any(
        text in body for text in ("SENTINEL_CREDENTIAL", "TOKEN=value", "customer text")
    )


def test_delivery_batches_failed_cases_and_blocks_a_repeated_failure(
    case_repository, monkeypatch
):
    root = case_repository
    counter = root.parent / (root.name + "-mixed")
    monkeypatch.setenv("RETRY_COUNTER", str(counter))
    module = write_test(
        root,
        "import os\nfrom pathlib import Path\ndef test_flaky():\n"
        "    path = Path(os.environ['RETRY_COUNTER'])\n"
        "    if not path.exists():\n"
        "        path.touch()\n"
        "        assert False, 'temporary'\n"
        "def test_stable():\n    pass\n",
    )
    other = write_test(
        root, "def test_broken():\n    assert False, 'persistent'\n", "test_other.py"
    )
    flaky_id = module + "::test_flaky"
    broken_id = other + "::test_broken"
    suites, outcome, checks = verify.run_selected_cases(
        root, "fixture", selection(root, [module, other]), [], "reach"
    )
    scope = suites["unit"]
    flaky = scope["cases"][flaky_id]
    broken = scope["cases"][broken_id]
    assert outcome == "failed"
    assert len([check for check in checks if check.name == "tests"]) == 2
    retry = flaky["attempts"][1]["invocation"]
    assert broken["attempts"][1]["invocation"] == retry
    assert scope["requests"][retry]["ids"] == sorted([flaky_id, broken_id])
    assert verify.retry_passed(flaky_id, flaky, root=root)
    assert [a["outcome"] for a in broken["attempts"]] == ["failed", "failed"]
    assert not verify.has_complete_suite_results(suites, root=root)


def test_late_old_evidence_retains_in_a_fresh_clone_without_producer_cache(
    case_repository: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = case_repository
    module = write_test(root, "def test_stable():\n    pass\n")
    node = module + "::test_stable"

    def git(*args: str) -> str:
        return subprocess.check_output(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                *args,
            ],
            cwd=root,
            text=True,
        ).strip()

    git("add", "-A")
    git("commit", "-qm", "source inputs")
    origin = affected.tree_hash(root, "fixture")
    assert origin == git("rev-parse", "HEAD^{tree}")
    prior = prove_fixture_run(
        {
            "seq": 1,
            "scope": "debug",
            "started": "2026-11-01T12:00:00Z",
            "finished": "2026-11-01T12:00:01Z",
            "tree_before": origin,
            "tree_after": origin,
            "suites": {
                "unit": {"cases": {node: {"outcome": "passed", "origin_tree": origin}}}
            },
        }
    )
    reused = copy.deepcopy(prior)
    reused["seq"] = 2
    reused["suites"]["unit"]["cases"][node].update(
        retained=True, validity={"reason": "same inputs"}
    )
    rows = [prior, reused]
    path = workspace.verification_path(root, "fixture")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"runs": rows}, sort_keys=False))
    old, warning = verify._load_records(path)
    assert warning is None and old == rows
    verify._save_records(path, rows)
    loaded, warning = verify._load_records(path)
    assert warning is None and loaded == verify._reduced_records(old)
    monkeypatch.setattr(
        verify, "run_check", lambda *a, **k: pytest.fail("test started")
    )
    decisions = [
        verify.retain_completed_case(
            verify.GitChangeFacts(root),
            "unit",
            node,
            evidence,
            origin,
            scope="debug",
            current_profile=profile_fixture(),
        )
        for evidence in (old, loaded)
    ]
    assert all(value is not None for value in decisions)
    assert [
        {key: item for key, item in value.items() if key not in ("seconds", "validity")}
        for value in decisions
        if value is not None
    ][0] == decisions[1]
    record_state = yaml.safe_load(resources.read_reference("state-template.yml"))
    assert kpi.compute(record_state, kpi.Inputs(verification_runs=old)) == kpi.compute(
        record_state, kpi.Inputs(verification_runs=loaded)
    )


@pytest.mark.parametrize("reduced", [False, True])
# `None` is the control: the proved original run is retained in either form.
@pytest.mark.parametrize(
    "defect", [None, "unfinished", "failure", "profile", "tree", "phase"]
)
def test_retention_reassesses_original_proof_in_either_record_form(
    case_repository, reduced, defect
):
    root = case_repository
    module = write_test(root, "def test_stable():\n    pass\n")
    node = module + "::test_stable"
    origin = affected.tree_hash(root, "fixture")
    prior = prove_fixture_run(
        {
            "seq": 1,
            "scope": "debug",
            "tree_before": origin,
            "tree_after": origin,
            "suites": {
                "unit": {"cases": {node: {"outcome": "passed", "origin_tree": origin}}}
            },
        }
    )
    case = prior["suites"]["unit"]["cases"][node]
    case.update(seconds=3.0, validity={"reason": "must not authorize retention"})
    runs = [prior]
    if defect == "unfinished":
        runs.append(
            {"seq": 2, "scope": "debug", "suites": {"unit": {"unfinished": [node]}}}
        )
    elif defect == "failure":
        runs.append(
            {
                "seq": 2,
                "scope": "debug",
                "suites": {"unit": {"failures": {node: {"outcome": "failed"}}}},
            }
        )
    elif defect == "profile":
        prior.pop("execution_profiles")
    elif defect == "tree":
        prior["tree_after"] = "unknown"
    elif defect == "phase":
        case["phases"].pop("teardown")
    if reduced:
        runs = workspace.parse_verification(verify._records_text(runs))["runs"]
    result = verify.retain_completed_case(
        verify.GitChangeFacts(root),
        "unit",
        node,
        runs,
        origin,
        scope="debug",
        current_profile=profile_fixture(),
    )
    assert (result is not None) is (defect is None)
    if result:
        assert result["retained"] and result["origin_run"] == 1


# --- the frontend unit selection in debug runs ---------------------------------------


def _frontend_change(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """A feature that changes one frontend source file and nothing else, with a
    fake Vitest: the listing selects one file and the check records its command."""
    root = ws.root
    (root / "frontend/src").mkdir(parents=True)
    (root / "frontend/src/App.test.ts").write_text("// test\n", encoding="utf-8")
    write_settings(root)
    tm = yaml.safe_load((root / ".adlc/test-map.yml").read_text(encoding="utf-8"))
    tm["safe_trees"] = ["docs/", "frontend/"]
    (root / ".adlc/test-map.yml").write_text(
        yaml.safe_dump(tm, sort_keys=False), encoding="utf-8"
    )
    cfg = yaml.safe_load((root / ".adlc/config.yml").read_text(encoding="utf-8"))
    cfg["checks"] = {
        "commands": [
            {
                "name": "frontend-tests",
                "command": ["make", "test-frontend"],
                "scope": "final",
                "paths": ["frontend/"],
            }
        ]
    }
    (root / ".adlc/config.yml").write_text(
        yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8"
    )
    commit_all(root)
    advance_default_branch(root)
    (root / "frontend/src/view.ts").write_text("export {}\n", encoding="utf-8")
    commit_all(root)
    started: list[tuple] = []
    actual = verify.run_check

    def check(name: str, command: tuple[str, ...], *args: Any, **kwargs: Any) -> Any:
        if name != "frontend-tests":
            return actual(name, command, *args, **kwargs)
        started.append(command)
        return verify.Check(name, " ".join(command), returncode=started_exit[0])

    started_exit = [0]
    started.append(started_exit)  # type: ignore[arg-type]
    monkeypatch.setattr(verify, "run_check", check)
    return started


@pytest.mark.parametrize("feature", [False, True])
@pytest.mark.parametrize("command_exit", [0, 1])
def test_a_derived_or_feature_run_of_a_frontend_only_change_runs_the_selection(
    debug_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    feature: bool,
    command_exit: int,
) -> None:
    """The derived run no longer returns early for a change that no pytest
    case reads: it records the configured final check in the same run, and a
    failed check makes the run failed."""
    ws = debug_workspace
    monkeypatch.delenv(verify.RECORDED_RUN_VARIABLE, raising=False)
    started = _frontend_change(ws, monkeypatch)
    started[0][0] = command_exit  # type: ignore[index]
    if feature:
        ws = _code_review_run(ws)
    report = verify.run_debug_cases(ws, [], feature=feature)
    assert report is not None, "the run was skipped as empty"
    assert started[1:] == [("make", "test-frontend")]
    [entry] = entries(ws)
    assert entry["result"] == ("passed" if command_exit == 0 else "failed")
    check = next(c for c in entry["checks"] if c["name"] == "frontend-tests")
    assert check["returncode"] == command_exit


def test_the_phase_finish_check_requires_the_frontend_run_of_a_frontend_change(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A change that only a frontend input carries is no longer an empty
    selection: the finish check asks for the derived run, and a failed
    frontend check is no case that a base proof can excuse."""
    ws = debug_workspace
    monkeypatch.delenv(verify.RECORDED_RUN_VARIABLE, raising=False)
    started = _frontend_change(ws, monkeypatch)
    run = next(row for row in ws.state["execution"] if row["kind"] == "run")
    before = verify.phase_test_problems(ws, run)
    assert before.problems
    started[0][0] = 1  # type: ignore[index]
    assert verify.run_debug_cases(ws, []) is not None
    failed = verify.phase_test_problems(state.load(ws.root, SLUG), run)
    assert failed.problems
    started[0][0] = 0
    assert verify.run_debug_cases(ws, []) is not None
    passed = verify.phase_test_problems(state.load(ws.root, SLUG), run)
    assert passed.problems == []


def test_missing_evidence_requirements_falls_back_on_clone_without_cited_run(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 6: on a clone without the cited review run (both
    before resolve writes any local run and after a later resolve run with
    `min(seq) > cited_seq`), `missing_evidence_requirements` computes feature
    diff reader modules instead of refusing, while still refusing `seq == 0`
    and local-run mismatches (refusal proof: control with matching run or
    eligible fallback succeeds)."""
    ws, original, review = _closure_resolve(debug_workspace)
    cited_seq = int(original["seq"])
    local_runs = entries(ws)

    # Control: matching local run succeeds.
    assert verify.missing_evidence_requirements(ws, [review], local_runs) == [original]

    expected_fallback = ["backend/tests/test_fallback_reader.py"]
    monkeypatch.setattr(
        verify,
        "_fallback_feature_reader_modules",
        lambda _ws: list(expected_fallback),
    )

    # Empty local runs (fresh clone before resolve).
    assert verify.missing_evidence_requirements(ws, [review], []) == [
        {"seq": cited_seq, "feature_reader_modules": expected_fallback}
    ]

    # Post-resolve local runs where every local seq exceeds the cited review seq.
    later_runs = [{"seq": cited_seq + 1, "scope": "debug", "stage": "resolve"}]
    assert verify.missing_evidence_requirements(ws, [review], later_runs) == [
        {"seq": cited_seq, "feature_reader_modules": expected_fallback}
    ]

    # Refusal: local runs cover a lower/equal seq without matching the cited run.
    with pytest.raises(StateError):
        verify.missing_evidence_requirements(
            ws, [review], [{"seq": cited_seq, "scope": "static", "stage": "implement"}]
        )
    if cited_seq > 1:
        with pytest.raises(StateError):
            verify.missing_evidence_requirements(
                ws, [review], [{"seq": cited_seq - 1, "scope": "static"}]
            )

    # Refusal: `seq == 0` is never eligible for fallback.
    review_path = ws.root / review
    review_path.write_text(
        review_path.read_text(encoding="utf-8").replace(
            f"Verification run: {cited_seq}", "Verification run: 0"
        ),
        encoding="utf-8",
    )
    with pytest.raises(StateError):
        verify.missing_evidence_requirements(ws, [review], [])


def test_ad645_partial_run_keeps_mapped_outcomes_without_full_credit(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A passing mapped case cannot cover an unrelated change without readers."""
    ws = debug_workspace
    module = write_test(ws.root, "def test_price():\n    pass\n")
    unknown = "backend/unmapped.py"
    (ws.root / unknown).write_text("flag = True\n")
    _watch_processes(monkeypatch, contended=True)
    assert debug(ws) == 0
    [entry] = entries(ws)
    assert executed(entry) == [module + "::test_price"]
    assert entry["required_selection_complete"] is False
    (ws.root / module).unlink()
    assert debug(ws) == 0
    assert entries(ws) == [entry]


def test_ad645_stack_lost_in_queue_cannot_produce_pass(
    debug_workspace: Workspace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stack available at admission can disappear before execution."""
    ws = debug_workspace
    module = write_test(ws.root, "def test_price():\n    pass\n")
    log = _watch_processes(monkeypatch, contended=True)
    monkeypatch.setattr(verify, "_suite_readiness_problem", lambda root, suite:
                        ("probe", "offline", "") if "held" in log else None)
    assert debug(ws, module) == 1
    [entry] = entries(ws)
    assert not executed(entry) and entry["result"] == "incomplete"
    monkeypatch.setattr(verify, "_suite_readiness_problem", lambda *args: None)
    assert debug(ws, module) == 0
    assert _executed(ws) == [module + "::test_price"]


def test_delivery_skips_retry_and_reports_shared_failure_once(
    case_repository: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 6 and 7 (AD-590): 5+ shared failures across modules
    skip delivery retry, stay failed, and report the shared error once; 4 still retry."""
    root = case_repository
    monkeypatch.setenv("CASE_WORKERS", "0")
    fixture_code = (
        "import pytest\n"
        "@pytest.fixture\n"
        "def broken_db():\n"
        "    exec(\"raise RuntimeError(\\\"Multiple head revisions for 'example@head'\\\")\")\n"
    )
    mod_a = write_test(
        root,
        fixture_code
        + "def test_s1(broken_db): pass\n"
        + "def test_s2(broken_db): pass\n"
        + "def test_s3(broken_db): pass\n",
        "test_shared_a.py",
    )
    mod_b = write_test(
        root,
        fixture_code
        + "def test_s4(broken_db): pass\n"
        + "def test_s5(broken_db): pass\n"
        + "def test_other_call():\n"
        + "    assert False, 'distinct failure'\n",
        "test_shared_b.py",
    )
    suites, outcome, checks = verify.run_selected_cases(
        root, "fixture", selection(root, [mod_a, mod_b]), [], "reach"
    )
    assert outcome == "failed"
    assert len([c for c in checks if c.name == "tests"]) == 1
    assert not verify.has_complete_suite_results(suites, root=root)
    stop = suites["unit"]["retry_stop"]
    assert stop["kind"] == "shared-failure"
    assert stop["failed_count"] == 6
    assert stop["groups"][0]["phase"] == "setup"
    assert stop["groups"][0]["count"] == 5
    report = verify.Report(
        checks=checks,
        slug="fixture",
        head="a" * 40,
        started="2026-12-16T00:00:00Z",
        finished="2026-12-16T00:00:01Z",
        dirty=[],
        tree_before="t" * 40,
        tree_after="t" * 40,
        selection_base="b" * 40,
        selection_baseline="b" * 40,
        selector="committed rule",
        selector_detail="",
        test_group="application",
        selection_mode="reach",
        scope="final",
        final_result=outcome,
        suites=suites,
        root=root,
    )
    failure_block = "\n".join(verify._failure_section(report))
    assert failure_block.count("Multiple head revisions for 'example@head'") == 1
    assert f"{mod_b}::test_other_call" in failure_block
    rendered = verify.render(report)
    assert "./adlc merge fixture" in rendered

    # Control: 4 shared failures stay below threshold 5 and run the retry pass.
    mod_four = write_test(
        root,
        fixture_code
        + "def test_c1(broken_db): pass\n"
        + "def test_c2(broken_db): pass\n"
        + "def test_c3(broken_db): pass\n"
        + "def test_c4(broken_db): pass\n",
        "test_four_shared.py",
    )
    four_suites, four_outcome, four_checks = verify.run_selected_cases(
        root, "fixture", selection(root, [mod_four]), [], "reach"
    )
    assert four_outcome == "failed"
    assert len([c for c in four_checks if c.name == "tests"]) == 2
    assert "retry_stop" not in four_suites["unit"]

    # Shared call and teardown failures (>= 5) also skip retry.
    mod_call = write_test(
        root,
        "\n".join(
            f"def test_call_{i}():\n    raise ValueError('same call error')"
            for i in range(5)
        )
        + "\n",
        "test_shared_call.py",
    )
    call_suites, call_outcome, call_checks = verify.run_selected_cases(
        root, "fixture", selection(root, [mod_call]), [], "reach"
    )
    assert call_outcome == "failed"
    assert len([c for c in call_checks if c.name == "tests"]) == 1
    assert call_suites["unit"]["retry_stop"]["groups"][0]["phase"] == "call"

    mod_td = write_test(
        root,
        "import pytest\n"
        "@pytest.fixture\n"
        "def bad_td():\n"
        "    yield\n"
        "    raise RuntimeError('same teardown error')\n"
        + "\n".join(f"def test_td_{i}(bad_td): pass" for i in range(5))
        + "\n",
        "test_shared_td.py",
    )
    td_suites, td_outcome, td_checks = verify.run_selected_cases(
        root, "fixture", selection(root, [mod_td]), [], "reach"
    )
    assert td_outcome == "failed"
    assert len([c for c in td_checks if c.name == "tests"]) == 1
    assert td_suites["unit"]["retry_stop"]["groups"][0]["phase"] == "teardown"


def test_delivery_skips_retry_above_case_limit(
    case_repository: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 6 and 7 (AD-590): more than 20 distinct failures
    skip delivery retry and leave the run failed."""
    root = case_repository
    monkeypatch.setenv("CASE_WORKERS", "0")
    mod = write_test(
        root,
        "\n".join(
            f"def test_unique_{i}():\n    assert False, 'unique failure {i}'"
            for i in range(verify.MAX_RETRY_CASES + 1)
        )
        + "\n",
        "test_many_distinct.py",
    )
    suites, outcome, checks = verify.run_selected_cases(
        root, "fixture", selection(root, [mod]), [], "reach"
    )
    assert outcome == "failed"
    assert len([c for c in checks if c.name == "tests"]) == 1
    assert not verify.has_complete_suite_results(suites, root=root)
    stop = suites["unit"]["retry_stop"]
    assert stop["kind"] == "case-limit"
    assert stop["failed_count"] == verify.MAX_RETRY_CASES + 1


def test_delivery_stops_slow_retry_at_wall_limit_and_stays_failed(
    case_repository: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 6 and 7 (AD-590): a slow delivery retry stops
    at the wall-clock bound, stays failed (not incomplete), and grants no flaky
    pass even to a case that passed on retry before the limit."""
    root = case_repository
    monkeypatch.setenv("CASE_WORKERS", "0")
    monkeypatch.setattr(verify, "RETRY_WALL_SECONDS", 5)
    marker_fast = root.parent / (root.name + "-fast")
    marker_slow = root.parent / (root.name + "-slow")
    monkeypatch.setenv("FAST_MARKER", str(marker_fast))
    monkeypatch.setenv("SLOW_MARKER", str(marker_slow))
    mod = write_test(
        root,
        "import os, time\n"
        "from pathlib import Path\n"
        "def test_a_fast_flaky():\n"
        "    p = Path(os.environ['FAST_MARKER'])\n"
        "    if not p.exists():\n"
        "        p.touch()\n"
        "        assert False, 'fast first fail'\n"
        "def test_b_slow_retry():\n"
        "    p = Path(os.environ['SLOW_MARKER'])\n"
        "    if not p.exists():\n"
        "        p.touch()\n"
        "        assert False, 'slow first fail'\n"
        "    time.sleep(20)\n"
        "    assert False, 'slow second fail'\n",
        "test_wall_limit.py",
    )
    fast_id = f"{mod}::test_a_fast_flaky"
    slow_id = f"{mod}::test_b_slow_retry"
    suites, outcome, checks = verify.run_selected_cases(
        root, "fixture", selection(root, [mod]), [], "reach"
    )
    scope = suites["unit"]
    assert outcome == "failed"
    assert len([c for c in checks if c.name == "tests"]) == 2
    assert scope["execution"] == "complete"
    assert scope.get("stopped") is None
    assert not verify.has_complete_suite_results(suites, root=root)
    stop = scope["retry_stop"]
    assert stop["kind"] == "time-limit"
    assert stop["failed_count"] == 2
    assert stop["done"] == 1
    assert stop["remaining"] == 1
    fast_case = scope["cases"][fast_id]
    assert len(fast_case["attempts"]) == 2
    assert fast_case["attempts"][1]["outcome"] == "passed"
    for node in (fast_id, slow_id):
        case = scope["cases"][node]
        assert case["retry_stopped"] == "time-limit"
        assert not verify.retry_passed(node, case, root=root)
        assert verify.case_outcome(node, case, root=root) == "failed"


def _setup_content_reader_repo(
    ws: Workspace, *, with_map: bool = True
) -> tuple[Path, str, str, str]:
    """Create a source file read by both unit and integration content-reader tests."""
    root = ws.root
    (root / "backend").mkdir(parents=True, exist_ok=True)
    (root / "backend/__init__.py").write_text("", encoding="utf-8")
    source = "backend/inventory.py"
    (root / source).write_text("TOOLS = ('alpha',)\n", encoding="utf-8")
    unit_reader = write_test(
        root,
        "from backend.inventory import TOOLS\n\n"
        "def test_reads_inventory():\n"
        "    assert 'beta' not in TOOLS\n\n"
        "def test_unchanged():\n"
        "    assert True\n",
        "test_inventory_reader.py",
    )
    integration_path = root / "backend/tests/integration/test_mcp_inventory.py"
    integration_path.parent.mkdir(parents=True, exist_ok=True)
    integration_path.write_text(
        "from backend.inventory import TOOLS\n\n"
        "def test_mcp_reads_inventory():\n"
        "    assert 'beta' not in TOOLS\n",
        encoding="utf-8",
    )
    integration_reader = integration_path.relative_to(root).as_posix()
    smoke = write_test(root, "def test_smoke():\n    assert True\n", "test_smoke.py")
    with (root / ".gitignore").open("a", encoding="utf-8") as ignore:
        ignore.write(".adlc/local/\n")
    subprocess.run(
        ["git", "rm", "-rf", "--cached", "--ignore-unmatch", ".adlc/local"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    write_settings(root, unit=(smoke,))
    commit_all(root)
    advance_default_branch(root)
    if with_map:
        reach.write(
            root,
            reach.ReachMap(
                head=state.head(root),
                recorded="",
                modules={
                    unit_reader: frozenset({source}),
                    integration_reader: frozenset({source}),
                    smoke: frozenset(),
                },
            ),
        )
    elif reach.map_path(root).exists():
        reach.map_path(root).unlink()
    return root, source, unit_reader, integration_reader


def _set_open_stage_run(
    ws: Workspace,
    stage: str,
    *,
    phases: list[str] | None = None,
    reviews: list[str] | None = None,
) -> Workspace:
    record = state.load(ws.root, ws.slug)
    record.state["execution"] = [
        row for row in record.state["execution"] if row["kind"] not in ("run", "phase")
    ]
    run_row: dict[str, Any] = {
        "seq": state.next_seq(record.state),
        "kind": "run",
        "started": state.now(),
        "ended": None,
        "stage": stage,
        "tool": "codex" if stage in verify.FEATURE_TEST_STAGES else "claude-code",
    }
    if phases is not None:
        run_row["phases"] = list(phases)
    if reviews is not None:
        run_row["reviews"] = list(reviews)
    record.state["execution"].append(run_row)
    state.save(record)
    return state.load(ws.root, ws.slug)


@pytest.mark.parametrize("with_map", [True, False])
def test_ad559_last_code_review_runs_qualified_content_readers_and_catches_failure(
    debug_workspace: Workspace, with_map: bool
) -> None:
    """ADLC keep-list items 6 and 7 (AD-559): intermediate implement and
    intermediate code reviews omit qualified content readers, while the last
    code review before acceptance catches broken content readers (with or
    without a reach map) and supplies retainable passes to security review and
    merge delivery."""
    root, source, unit_reader, integration_reader = _setup_content_reader_repo(
        debug_workspace, with_map=with_map
    )
    ws = state.load(root, SLUG)
    ws.state["risk"] = "high"
    ws.state["decisions"].append(
        {
            "id": "D1",
            "at": "2026-08-27T12:06:00Z",
            "stage": "plan",
            "review": "",
            "question": "risk acceptance: skip plan-security-review",
            "decision": "Fixture skips plan security review.",
            "decided_by": "user",
            "class": "security",
            "promoted": "",
        }
    )
    ws.state["phases"] = [
        {"id": "ph1-core", "status": "required", "estimate_minutes": 10},
        {"id": "ph2-finish", "status": "required", "estimate_minutes": 10},
    ]
    ws.state["history"].append(
        {
            "seq": state.next_seq(ws.state),
            "stage": "implement",
            "phases": ["ph1-core"],
            "started": "2026-08-27T12:12:00Z",
            "finished": "2026-08-27T12:15:00Z",
            "tool": "claude-code",
            "model": "claude-sonnet-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": state.head(root),
            "verdict": "done",
            "notes": "ph1",
        }
    )
    ws.state["stage"] = "implement"
    state.save(ws)

    # Break both content readers via the source file; add a passing changed test.
    (root / source).write_text("TOOLS = ('alpha', 'beta')\n", encoding="utf-8")
    changed_test = write_test(root, "def test_changed():\n    assert True\n", "test_changed.py")

    # 1. Implement derived debug run stays small and omits qualified readers.
    impl_ws = _set_open_stage_run(ws, "implement", phases=["ph2-finish"])
    impl_report = verify.run_debug_cases(impl_ws, [], feature=False)
    if with_map:
        assert impl_report is not None and impl_report.result == "passed"
        assert unit_reader not in impl_report.suites["unit"]["required_subjects"]
        assert integration_reader not in impl_report.suites["integration"]["required_subjects"]
    else:
        # Without a reach map, implement skips unbounded paths instead of running qualified readers.
        assert impl_report is None or (
            integration_reader not in impl_report.suites["integration"]["cases"]
        )

    # 2. Intermediate code-review while ph2-finish is still pending omits qualified readers.
    inter_ws = _set_open_stage_run(ws, "code-review", phases=["ph1-core"])
    inter_report = verify.run_debug_cases(inter_ws, [], feature=True)
    assert inter_report is not None
    assert integration_reader not in inter_report.suites["integration"]["required_subjects"]
    if with_map:
        assert inter_report.result == "passed"
        assert unit_reader not in inter_report.suites["unit"]["required_subjects"]

    # 3. Even after ph2-finish is implemented, a partial code-review leaving ph2-finish due omits them.
    ws = state.load(root, SLUG)
    ws.state["history"].append(
        {
            "seq": state.next_seq(ws.state),
            "stage": "implement",
            "phases": ["ph2-finish"],
            "started": "2026-08-27T12:16:00Z",
            "finished": "2026-08-27T12:18:00Z",
            "tool": "claude-code",
            "model": "claude-sonnet-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": state.head(root),
            "verdict": "done",
            "notes": "ph2",
        }
    )
    state.save(ws)
    partial_review_ws = _set_open_stage_run(ws, "code-review", phases=["ph1-core"])
    partial_review = verify.run_debug_cases(partial_review_ws, [], feature=True)
    assert partial_review is not None
    assert integration_reader not in partial_review.suites["integration"]["required_subjects"]

    # 4. Final code-review covering all due phases executes qualified readers and catches both failures.
    final_review_ws = _set_open_stage_run(
        ws, "code-review", phases=["ph1-core", "ph2-finish"]
    )
    failed_review = verify.run_debug_cases(final_review_ws, [], feature=True)
    assert failed_review is not None and failed_review.result == "failed"
    assert failed_review.required_selection_complete is True
    assert unit_reader in failed_review.suites["unit"]["required_subjects"]
    assert integration_reader in failed_review.suites["integration"]["required_subjects"]
    assert (
        failed_review.suites["unit"]["cases"][unit_reader + "::test_reads_inventory"]["outcome"]
        == "failed"
    )
    assert (
        failed_review.suites["integration"]["cases"][
            integration_reader + "::test_mcp_reads_inventory"
        ]["outcome"]
        == "failed"
    )

    # 5. Repair the source so the readers pass; final code-review passes, security review reuses it,
    #    and merge delivery retains the passing cases until target inputs change.
    (root / source).write_text("TOOLS = ('alpha', 'gamma')\n", encoding="utf-8")
    repaired_review = verify.run_debug_cases(final_review_ws, [], feature=True)
    assert repaired_review is not None and repaired_review.result == "passed"
    assert repaired_review.reused_from is None
    assert unit_reader in repaired_review.suites["unit"]["required_subjects"]
    assert integration_reader in repaired_review.suites["integration"]["required_subjects"]

    sec_ws = _set_open_stage_run(
        ws, "code-security-review", phases=["ph1-core", "ph2-finish"]
    )
    sec_report = verify.run_debug_cases(sec_ws, [], feature=True)
    assert sec_report is not None and sec_report.result == "passed"
    assert sec_report.reused_from == repaired_review.seq

    commit_all(root)
    if with_map:
        reach.write(
            root,
            reach.ReachMap(
                head=state.head(root),
                recorded="",
                modules={
                    unit_reader: frozenset({source}),
                    integration_reader: frozenset({source}),
                    changed_test: frozenset({changed_test}),
                    "backend/tests/test_smoke.py": frozenset(),
                },
            ),
        )
    delivery_decision, _ = affected.decide(SLUG, mode="reach", root=root, predict=False)
    prior_runs = entries(ws)
    delivery_suites, delivery_result, _ = verify.run_selected_cases(
        root, SLUG, delivery_decision, prior_runs, "reach", retain_from="final"
    )
    assert delivery_result == "passed"
    assert (
        delivery_suites["unit"]["cases"][unit_reader + "::test_reads_inventory"]["retained"]
        is True
    )
    assert (
        delivery_suites["integration"]["cases"][
            integration_reader + "::test_mcp_reads_inventory"
        ]["retained"]
        is True
    )

    # Moving inputs invalidates retained delivery outcomes.
    (root / source).write_text("TOOLS = ('alpha', 'delta')\n", encoding="utf-8")
    delivery_decision2, _ = affected.decide(SLUG, mode="reach", root=root, predict=False)
    delivery_suites2, delivery_result2, _ = verify.run_selected_cases(
        root, SLUG, delivery_decision2, prior_runs, "reach", retain_from="final"
    )
    assert delivery_result2 == "passed"
    assert (
        delivery_suites2["unit"]["cases"][unit_reader + "::test_reads_inventory"]["retained"]
        is False
    )
    assert (
        delivery_suites2["integration"]["cases"][
            integration_reader + "::test_mcp_reads_inventory"
        ]["retained"]
        is False
    )


@pytest.mark.parametrize(
    ("source", "files", "test"),
    [
        (
            "backend/problems.py",
            {},
            "from backend.problems import CODE\n\n"
            "def test_reads():\n    assert CODE == 'no_prompts'\n",
        ),
        (
            "backend/tests/test_shared.py",
            {},
            "from test_shared import CODE\n\n"
            "def test_reads():\n    assert CODE == 'no_prompts'\n",
        ),
        (
            "backend/problems.py",
            {
                "backend/__init__.py": "from .problems import *\nOTHER = 1\n",
                "backend/tests/test_unrelated.py": "from backend import *\n\n"
                "def test_reads():\n    assert OTHER == 1\n",
            },
            "from backend import *\n\ndef _same(CODE):\n    return CODE\n\n"
            "def test_reads():\n    assert CODE == 'no_prompts'\n",
        ),
        (
            "backend/problems.py",
            {
                "backend/__init__.py": "from . import problems\n"
                "CODE = problems.CODE\nLEGACY_CODE = CODE\nOTHER = 1\n",
                "backend/tests/test_unrelated.py": "import backend as api\n\n"
                "def test_reads():\n    assert api.OTHER == 1\n",
            },
            "import backend as api\n\n"
            "def test_reads():\n    assert api.LEGACY_CODE == 'no_prompts'\n",
        ),
        (
            "backend/tests/_double.py",
            {
                "backend/tests/conftest.py": "import os\nimport pytest\n\n"
                "if os.getenv('CI'):\n    CI = True\ntry:\n"
                "    @pytest.fixture\n    def code():\n"
                "        from _double import CODE\n        return CODE\n"
                "finally:\n    pass\n"
            },
            "def test_reads(code):\n    assert code == 'no_prompts'\n",
        ),
        (
            "backend/problems.py",
            {
                "backend/tests/conftest.py": "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n    fx = None\n"
                "else:\n    from pytest import fixture as fx\n\n"
                "    @fx\n    def code():\n"
                "        from backend.problems import CODE\n        return CODE\n"
            },
            "from http import client as code\n\n"
            "target = 'co' + 'de'\nLOOKUPS = ('tmp_path', target)\n\n"
            "def test_reads(request):\n"
            "    for target in LOOKUPS:\n"
            "        value = request.getfixturevalue(argname=target)\n"
            "    assert value == 'no_prompts'\n",
        ),
        (
            "backend/problems.py",
            {
                "backend/tests/conftest.py": "import pytest\n\n"
                "@pytest.fixture\ndef code(request):\n"
                "    from backend.problems import CODE\n"
                "    request.module.value = CODE\n"
            },
            "import pytest\n\n"
            "def _requires_code():\n    return pytest.mark.usefixtures('code')\n\n"
            "pytestmark = _requires_code()\nvalue = None\n\n"
            "def test_reads():\n    assert value == 'no_prompts'\n",
        ),
    ],
    ids=[
        "import",
        "import of a test module",
        "wildcard import of a package",
        "attribute of a package",
        "helper through a fixture",
        "product file through a fixture under a condition",
        "product file through a mark that a helper builds",
    ],
)
def test_a_changed_module_ends_the_pass_of_a_test_that_the_map_does_not_connect(
    debug_workspace: Workspace, source: str, files: dict[str, str], test: str
) -> None:
    """AD-418: the map knew the changed file and the test but not the import,
    so a named check reported the earlier pass of a test that now failed.
    The unrelated test only shares a name with the fixture or the package."""
    root = debug_workspace.root
    (root / "backend/__init__.py").write_text("")
    (root / source).write_text("CODE = 'no_prompts'\n")
    reader = write_test(root, test, "test_reader.py")
    unrelated = write_test(
        root,
        "def _same(code):\n    return code\n\n"
        "def test_reads():\n    assert _same(1) == 1\n",
        "test_unrelated.py",
    )
    for path, text in files.items():
        (root / path).write_text(text)
    commit_all(root)
    advance_default_branch(root)
    reach.write(
        root,
        reach.ReachMap(
            head=state.head(root),
            recorded="",
            modules={
                reader: frozenset(),
                unrelated: frozenset(),
                "backend/tests/test_recorded.py": frozenset({source}),
            },
        ),
    )
    ws = _set_open_stage_run(debug_workspace, "implement")
    named = [reader, unrelated]
    first = verify.run_debug_cases(ws, named)
    assert first is not None and first.result == "passed"

    (root / source).write_text("CODE = 'wrong'\n")
    second = verify.run_debug_cases(ws, named)

    assert second is not None and second.result == "failed"
    cases = second.suites["unit"]["cases"]
    assert cases[f"{reader}::test_reads"]["outcome"] == "failed"
    assert cases[f"{unrelated}::test_reads"]["retained"] is True
    # The last code review runs what `qualified_readers` names.
    assert affected.qualified_readers(root, [source]) == (reader,)


def test_ad559_review_reuse_and_resolve_closure_reject_missing_qualified_readers(
    debug_workspace: Workspace,
) -> None:
    """ADLC keep-list items 6 and 7 (AD-559): review reuse and resolve closure
    refuse earlier passes that omitted current qualified readers, whole-module
    rules protect isolated edits in qualified readers, and covered resolve
    reruns run current qualified readers without listing them on the CLI."""
    root, source, unit_reader, integration_reader = _setup_content_reader_repo(
        debug_workspace, with_map=True
    )
    ws = state.load(root, SLUG)
    ws.state["phases"] = [
        {"id": "ph1-core", "status": "required", "estimate_minutes": 10},
        {"id": "ph2-finish", "status": "required", "estimate_minutes": 10},
    ]
    ws.state["history"].append(
        {
            "seq": state.next_seq(ws.state),
            "stage": "implement",
            "phases": ["ph1-core"],
            "started": "2026-08-27T12:12:00Z",
            "finished": "2026-08-27T12:15:00Z",
            "tool": "claude-code",
            "model": "claude-sonnet-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": state.head(root),
            "verdict": "done",
            "notes": "ph1",
        }
    )
    ws.state["stage"] = "implement"
    state.save(ws)

    # Edit source without breaking tests so the intermediate review passes without qualified readers.
    (root / source).write_text("TOOLS = ('alpha', 'ok')\n", encoding="utf-8")
    inter_ws = _set_open_stage_run(ws, "code-review", phases=["ph1-core"])
    inter_pass = verify.run_debug_cases(inter_ws, [], feature=True)
    assert inter_pass is not None and inter_pass.result == "passed"
    assert unit_reader not in inter_pass.suites["unit"]["required_subjects"]

    # Now mark ph2-finish done on the exact same tree; final code-review MUST NOT reuse inter_pass.
    ws = state.load(root, SLUG)
    ws.state["history"].append(
        {
            "seq": state.next_seq(ws.state),
            "stage": "implement",
            "phases": ["ph2-finish"],
            "started": "2026-08-27T12:16:00Z",
            "finished": "2026-08-27T12:18:00Z",
            "tool": "claude-code",
            "model": "claude-sonnet-5",
            "provider": "anthropic",
            "effort": "high",
            "base_commit": state.head(root),
            "verdict": "done",
            "notes": "ph2",
        }
    )
    state.save(ws)
    final_ws = _set_open_stage_run(ws, "code-review", phases=["ph1-core", "ph2-finish"])
    fresh = verify.run_debug_cases(final_ws, [], feature=True)
    assert fresh is not None and fresh.result == "passed"
    assert fresh.reused_from is None
    assert unit_reader in fresh.suites["unit"]["required_subjects"]
    assert integration_reader in fresh.suites["integration"]["required_subjects"]

    # Control: repeating final code-review on the same tree reuses the covered run.
    reused = verify.run_debug_cases(final_ws, [], feature=True)
    assert reused is not None and reused.reused_from == fresh.seq

    # Whole-module rule on delivery-shaped debug run: an isolated test edit to a
    # qualified reader still runs every case of that module.
    isolated_source = (root / unit_reader).read_text(encoding="utf-8")
    (root / unit_reader).write_text(
        isolated_source.replace("assert 'beta' not in TOOLS", "assert 'beta' != TOOLS[0]"),
        encoding="utf-8",
    )
    isolated_decision = selection(
        root, [unit_reader], changed=(unit_reader,), qualified_readers=(unit_reader,)
    )
    iso_suites, iso_result, _ = verify.run_selected_cases(
        root, SLUG, isolated_decision, [], "reach", retain_from="debug", delivery_shape=True
    )
    assert iso_result == "passed"
    assert {
        unit_reader + "::test_reads_inventory",
        unit_reader + "::test_unchanged",
    } <= set(iso_suites["unit"]["cases"])
    (root / unit_reader).write_text(isolated_source, encoding="utf-8")

    # Resolve closure refusal and positive control: break source so final review fails,
    # open Missing test evidence resolve, reject an uncovered resolve run, then accept real rerun.
    (root / source).write_text("TOOLS = ('alpha', 'beta')\n", encoding="utf-8")
    failed = verify.run_debug_cases(final_ws, [], feature=True)
    assert failed is not None and failed.result == "failed"
    original_entry = entries(final_ws)[-1]
    assert original_entry["feature_reader_modules"] == []

    # Build resolve covering both phases on code-review.md.
    resolve_ws = _missing_evidence_resolve(final_ws, original_entry)
    for entry in resolve_ws.state["history"]:
        if entry.get("stage") == "code-review":
            entry["phases"] = ["ph1-core", "ph2-finish"]
    state.save(resolve_ws)
    resolve_ws = state.load(root, SLUG)
    review_path = f"{resolve_ws.prefix}/code-review.md"

    # Repair source and run the real resolve `--debug --feature` with empty CLI reader list.
    (root / source).write_text("TOOLS = ('alpha', 'fixed')\n", encoding="utf-8")
    rerun = verify.run_debug_cases(resolve_ws, [], feature=True)
    assert rerun is not None and rerun.result == "passed"
    assert rerun.feature_reader_modules == []
    assert unit_reader in rerun.suites["unit"]["required_subjects"]
    assert integration_reader in rerun.suites["integration"]["required_subjects"]

    # Refusal: drop only the qualified reader modules from required_subjects on that passing rerun.
    path = workspace.verification_path(root, SLUG)
    saved_runs, _ = verify._load_records(path)
    original_unit_subjects = list(saved_runs[-1]["suites"]["unit"]["required_subjects"])
    original_integration_subjects = list(
        saved_runs[-1]["suites"]["integration"]["required_subjects"]
    )
    saved_runs[-1]["suites"]["unit"]["required_subjects"] = [
        subject for subject in original_unit_subjects if subject != unit_reader
    ]
    saved_runs[-1]["suites"]["integration"]["required_subjects"] = [
        subject
        for subject in original_integration_subjects
        if subject != integration_reader
    ]
    verify._save_records(path, saved_runs)
    with pytest.raises(StateError):
        verify.require_resolved_test_evidence(resolve_ws, (review_path,))

    # Control: restoring the exact same rerun unchanged closes Missing test evidence.
    saved_runs[-1]["suites"]["unit"]["required_subjects"] = original_unit_subjects
    saved_runs[-1]["suites"]["integration"]["required_subjects"] = (
        original_integration_subjects
    )
    verify._save_records(path, saved_runs)
    cited = verify.require_resolved_test_evidence(resolve_ws, (review_path,))
    assert any(f"verification run {rerun.seq}" in line for line in cited)


def test_ad559_qualified_readers_do_not_repeat_browser_or_covered_command_checks(
    debug_workspace: Workspace,
) -> None:
    """ADLC keep-list items 6 and 7 (AD-559): expanding Python selection with
    qualified content readers at final code review does not trigger deferred
    browser checks or repeat an already-covered non-deferred final command check."""
    root, source, unit_reader, _integration_reader = _setup_content_reader_repo(
        debug_workspace, with_map=True
    )
    frontend_log = root.parent / (root.name + "-frontend.log")
    browser_log = root.parent / (root.name + "-browser.log")
    cfg_path = root / ".adlc/config.yml"
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    cfg.setdefault("checks", {})["commands"] = [
        {
            "name": "frontend-build",
            "scope": "final",
            "paths": ["web/"],
            "command": [
                sys.executable,
                "-c",
                f"from pathlib import Path; Path({str(frontend_log)!r}).open('a').write('run\\n')",
            ],
        },
        {
            "name": "browser-e2e",
            "scope": "final",
            "paths": ["web/"],
            "requires": {"primary_checkout": True},
            "command": [
                sys.executable,
                "-c",
                f"from pathlib import Path; Path({str(browser_log)!r}).open('a').write('run\\n')",
            ],
        },
    ]
    cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    (root / "web").mkdir(exist_ok=True)
    (root / "web/app.js").write_text("export const v = 1;\n", encoding="utf-8")
    commit_all(root)
    advance_default_branch(root)
    reach.write(
        root,
        reach.ReachMap(
            head=state.head(root),
            recorded="",
            modules={
                unit_reader: frozenset({source}),
                "backend/tests/test_smoke.py": frozenset(),
            },
        ),
    )

    # Edit both web/app.js (triggers frontend-build + browser-e2e) and backend/inventory.py (qualified reader).
    (root / "web/app.js").write_text("export const v = 2;\n", encoding="utf-8")
    (root / source).write_text("TOOLS = ('alpha', 'ok')\n", encoding="utf-8")

    # Implement derived run executes frontend-build once, skips deferred browser-e2e, omits unit_reader.
    impl_ws = _set_open_stage_run(debug_workspace, "implement")
    impl_report = verify.run_debug_cases(impl_ws, [], feature=False)
    assert impl_report is not None and impl_report.result == "passed"
    assert frontend_log.read_text(encoding="utf-8").splitlines() == ["run"]
    assert not browser_log.exists()
    assert unit_reader not in impl_report.suites["unit"]["required_subjects"]

    # Final code-review adds unit_reader without repeating frontend-build or running browser-e2e.
    review_ws = _set_open_stage_run(debug_workspace, "code-review")
    review_report = verify.run_debug_cases(review_ws, [], feature=True)
    assert review_report is not None and review_report.result == "passed"
    assert unit_reader in review_report.suites["unit"]["required_subjects"]
    assert frontend_log.read_text(encoding="utf-8").splitlines() == ["run"]
    assert not browser_log.exists()
    carried_build = [c for c in review_report.checks if c.name == "frontend-build"]
    assert carried_build and carried_build[0].origin_run == impl_report.seq


def test_debug_module_prepares_once_and_skips_proof_tree_when_current_invalidates(
    debug_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AD-715. A named module `--debug` run
    prepares once instead of repeating preparation after `_prove_retained`,
    skips historical `_proof_tree` extraction when the current checkout already
    invalidates the cases, resolves explicit `.py` module paths without scanning
    every test tree, and still skips the heavy-run lock when all cases retain."""
    root = debug_workspace.root
    helper = "backend/feature_helper.py"
    module = "backend/tests/test_module_start.py"
    (root / helper).write_text("VALUE = 1\n", encoding="utf-8")
    (root / module).write_text(
        "from backend import feature_helper\n\n"
        "def test_alpha():\n"
        "    assert feature_helper.VALUE >= 1\n\n"
        "def test_beta():\n"
        "    assert feature_helper.VALUE >= 1\n",
        encoding="utf-8",
    )
    commit_all(root)
    advance_default_branch(root)
    reach.write(
        root,
        reach.ReachMap(
            head=state.head(root),
            recorded="",
            modules={module: frozenset({helper})},
        ),
    )

    # Seed two distinct historical origin_trees in the verification record.
    ws = _set_open_stage_run(debug_workspace, "implement")
    first = verify.run_debug_cases(ws, [f"{module}::test_alpha"])
    assert first is not None and first.result == "passed"
    (root / helper).write_text("VALUE = 2\n", encoding="utf-8")
    second = verify.run_debug_cases(ws, [f"{module}::test_beta"])
    assert second is not None and second.result == "passed"

    # Edit helper again so both historical origin_trees differ from current tree.
    (root / helper).write_text("VALUE = 3\n", encoding="utf-8")

    prepare_calls = 0
    real_prepare = verify._prepare_unchanged

    def count_prepare(*args, **kwargs):
        nonlocal prepare_calls
        prepare_calls += 1
        return real_prepare(*args, **kwargs)

    proof_tree_calls = 0
    real_proof_tree = verify._proof_tree

    def count_proof_tree(*args, **kwargs):
        nonlocal proof_tree_calls
        proof_tree_calls += 1
        return real_proof_tree(*args, **kwargs)

    suite_scan_calls = 0
    real_suite_modules = affected.suite_test_modules

    def count_suite_modules(*args, **kwargs):
        nonlocal suite_scan_calls
        suite_scan_calls += 1
        return real_suite_modules(*args, **kwargs)

    monkeypatch.setattr(affected, "suite_test_modules", count_suite_modules)
    assert verify._group_named_cases(root, [module], SLUG) == {"unit": [module]}
    assert suite_scan_calls == 0

    monkeypatch.setattr(verify, "_prepare_unchanged", count_prepare)
    monkeypatch.setattr(verify, "_proof_tree", count_proof_tree)

    report = verify.run_debug_cases(ws, [module])
    assert report is not None and report.result == "passed"
    assert sorted(report.suites["unit"]["cases"]) == [
        f"{module}::test_alpha",
        f"{module}::test_beta",
    ]
    assert all(
        not case.get("retained") for case in report.suites["unit"]["cases"].values()
    )
    assert prepare_calls == 1
    assert proof_tree_calls == 0

    # A repeat on the unchanged tree retains every case without acquiring the lock.
    held_calls = 0
    real_held = heavy_run.held

    def count_held(*args, **kwargs):
        nonlocal held_calls
        held_calls += 1
        return real_held(*args, **kwargs)

    monkeypatch.setattr(heavy_run, "held", count_held)
    prepare_calls = 0
    repeated = verify.run_debug_cases(ws, [module])
    assert repeated is not None and repeated.result == "passed"
    assert all(
        case.get("retained") for case in repeated.suites["unit"]["cases"].values()
    )
    assert prepare_calls == 1
    assert held_calls == 0


def test_incremental_historical_source_index_matches_full_scan_and_invalidates_removed_reader(
    debug_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AD-715 (false-pass protection): incremental historical `source_index`
    reuses the cached current-checkout index across multiple `origin_tree`s,
    matches a full historical scan across added/modified/deleted files, and
    still invalidates a case whose historical tree imported a changed file."""
    root = debug_workspace.root
    target = "backend/tests/test_hist_target.py"
    other = "backend/hist_other.py"
    deleted_later = "backend/hist_deleted.py"
    mod_reader = "backend/tests/test_hist_reader.py"
    mod_other = "backend/tests/test_hist_other.py"
    (root / target).write_text("X = 1\n\ndef test_target():\n    assert X >= 1\n", encoding="utf-8")
    (root / other).write_text("Y = 1\n", encoding="utf-8")
    (root / deleted_later).write_text("Z = 1\n", encoding="utf-8")
    # The current tree has a map, which finds direct importers only. The import
    # goes through a second module, so only the historical tree connects it.
    (root / "backend/tests/hist_middle.py").write_text(
        "from backend.tests import test_hist_target\n", encoding="utf-8"
    )
    (root / mod_reader).write_text(
        "from backend.tests import hist_middle\n\n"
        "def test_reads_target():\n"
        "    assert hist_middle.test_hist_target.X >= 1\n",
        encoding="utf-8",
    )
    (root / mod_other).write_text(
        "from backend import hist_other\n\n"
        "def test_reads_other():\n"
        "    assert hist_other.Y >= 1\n",
        encoding="utf-8",
    )
    commit_all(root)
    advance_default_branch(root)
    map_head = state.head(root)
    # Advance origin_tree past map_head so map_inputs_unchanged(root, origin_tree) is False.
    (root / other).write_text("Y = 2\n", encoding="utf-8")
    commit_all(root)
    origin_tree = affected.tree_hash(root, SLUG)

    ws = _set_open_stage_run(debug_workspace, "implement")
    first = verify.run_debug_cases(ws, [mod_reader])
    assert first is not None and first.result == "passed"

    # Mutate files in current tree: edit target, delete deleted_later, add a new file.
    (root / target).write_text("X = 2\n\ndef test_target():\n    assert X >= 1\n", encoding="utf-8")
    (root / deleted_later).unlink()
    added = root / "backend/hist_added.py"
    added.write_text("W = 1\n", encoding="utf-8")

    # Verify incremental source_index matches a full scan of origin_tree across
    # modified, deleted, and newly added files.
    mixed_tree = affected.tree_hash(root, SLUG)
    changed_paths = affected.changed_since(root, origin_tree, mixed_tree)
    root_index = reach.source_index(root, direct_only=False)
    with verify._proof_tree(root, origin_tree) as endpoint:
        incremental = reach.source_index(
            endpoint, direct_only=False, previous=root_index, changed=changed_paths
        )
        fresh = reach.source_index(endpoint, direct_only=False)
        assert incremental.names == fresh.names
        assert incremental.imports == fresh.imports
        assert incremental.direct_imports == fresh.direct_imports
        assert set(incremental.trees) == set(fresh.trees)
        assert incremental.root == endpoint

    # Restore deleted_later and remove added so only `target` changed; write a map
    # recorded at map_head that omits mod_reader for `target`, forcing historical
    # analysis of `origin_tree` (which has no map) to catch `mod_reader`'s import.
    added.unlink()
    (root / deleted_later).write_text("Z = 1\n", encoding="utf-8")
    reach.write(
        root,
        reach.ReachMap(
            head=map_head,
            recorded="",
            modules={
                target: frozenset({target}),
                mod_reader: frozenset(),
                mod_other: frozenset({target, other}),
            },
        ),
    )
    current_tree = affected.tree_hash(root, SLUG)

    # Verify retention catches the historical import and re-runs mod_reader,
    # while building the current checkout's source_index once and deriving
    # the historical endpoint incrementally from it.
    si_calls: list[tuple[Path, bool]] = []
    real_si = reach.source_index

    def spy_si(r: Path, *args, **kwargs):
        si_calls.append((r, kwargs.get("previous") is not None))
        return real_si(r, *args, **kwargs)

    monkeypatch.setattr(reach, "source_index", spy_si)
    runs, _ = verify._load_records(verify._records_path(root, SLUG))
    facts = verify.GitChangeFacts(root)
    profile = runs[-1]["execution_profiles"][
        runs[-1]["suites"]["unit"]["cases"][f"{mod_reader}::test_reads_target"][
            "invocation"
        ]
    ]
    retained = verify.retain_completed_case(
        facts,
        "unit",
        f"{mod_reader}::test_reads_target",
        runs,
        current_tree,
        scope="debug",
        current_profile=profile,
    )
    assert retained is None
    # A second build for the checkout extends the first, which parsed its files.
    assert sum(1 for r, has_prev in si_calls if r == root and not has_prev) == 1
    assert any(r != root and has_prev for r, has_prev in si_calls)


def test_ad_733_delivery_flaky_case_without_linear_stays_failed_and_with_team_confirms_owner(
    case_repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep-list items 6 and 7 (AD-733): a delivery flaky test on an unlinked
    feature without linear.team makes zero Linear calls, stays failed, is not
    retained, and advises repair rather than linking; with linear.team configured
    it confirms a parentless owner and passes."""
    from _orca_double import Fake
    from _orca_double import _step as raw_step

    from adlc import merge

    root = case_repository
    counter = root.parent / (root.name + "-ad733-flaky")
    monkeypatch.setenv("RETRY_COUNTER", str(counter))
    module = write_test(
        root,
        "import os\nfrom pathlib import Path\ndef test_flaky():\n"
        "    path = Path(os.environ['RETRY_COUNTER'])\n"
        "    if not path.exists():\n"
        "        path.touch()\n"
        "        assert False, 'intermittent failure'\n",
    )
    node = f"{module}::test_flaky"

    def git(*args: str) -> str:
        return subprocess.check_output(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                *args,
            ],
            cwd=root,
            text=True,
        ).strip()

    git("add", "-A")
    git("commit", "-qm", "add intermittent test")
    base = git("rev-parse", "HEAD~1")

    # Save an unlinked closed workspace with no linear.team configured.
    adlc_bin = root / "adlc"
    adlc_bin.write_text(
        f"#!/bin/sh\nPYTHONPATH={SRC_ROOT} exec {sys.executable} -m adlc.control \"$@\"\n",
        encoding="utf-8",
    )
    adlc_bin.chmod(0o755)
    cfg_path = root / ".adlc" / "config.yml"
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    cfg["linear"] = {"team": ""}
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    ws_dir = root / "docs" / "features" / "fixture"
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "spec.md").write_text("# Feature spec\n", encoding="utf-8")
    (ws_dir / "retrospective.md").write_text("# Retrospective\n\n## Summary\n\nDone.\n", encoding="utf-8")
    record = yaml.safe_load(resources.read_reference("state-template.yml"))
    record.update(
        slug="fixture",
        title="Fixture",
        status="closed",
        stage="close",
        risk="low",
        complexity="trivial",
        task="",
        branch="fixture",
        base_commit=base,
        workflow={"stops": "no-stops", "route": "direct"},
        created="2026-12-25T00:00:00Z",
        updated="2026-12-25T00:00:00Z",
        documents={
            "feature_spec": "docs/features/fixture/spec.md",
            "spec": "",
            "plan": "",
            "operator_note": "",
            "threat_model": "",
            "retrospective": "docs/features/fixture/retrospective.md",
        },
        history=[
            {
                "seq": 1,
                "stage": "specification",
                "started": "2026-12-25T00:00:00Z",
                "finished": "2026-12-25T00:01:00Z",
                "tool": "codex",
                "model": "gpt-6.2-sol",
                "provider": "openai",
                "effort": "medium",
                "base_commit": base,
                "verdict": "done",
                "notes": "Spec done.",
            },
            {
                "seq": 2,
                "stage": "close",
                "started": "2026-12-25T00:02:00Z",
                "finished": "2026-12-25T00:03:00Z",
                "tool": "codex",
                "model": "gpt-6.2-sol",
                "provider": "openai",
                "effort": "medium",
                "base_commit": git("rev-parse", "HEAD"),
                "verdict": "closed",
                "notes": "Closed.",
            },
        ],
        decisions=[
            {
                "id": "D1",
                "at": "2026-12-25T00:00:00Z",
                "stage": "specification",
                "review": "",
                "question": linear.ISSUE_QUESTION,
                "decision": linear.ISSUE_DECLINED,
                "decided_by": "user",
                "class": "product",
                "promoted": "",
            }
        ],
    )
    ws = Workspace(root=root, slug="fixture", path=ws_dir / "adlc.yml", state=record)
    state.save(ws)
    git("add", "-A")
    git("commit", "-qm", "commit unlinked workspace")

    # Part A: no linear.team -> zero Linear calls, check stays failed, not retained.
    def no_linear() -> Any:
        raise AssertionError("no-Linear flaky delivery must make zero Linear calls")

    monkeypatch.setattr(linear, "client", no_linear)
    report_no_linear = verify.run_for_merge(ws, base)
    case = report_no_linear.suites["unit"]["cases"][node]
    assert report_no_linear.final_result == "failed"
    assert not report_no_linear.passed
    assert verify.case_outcome(node, case, root=root) == "failed"
    assert case.get("owner") == {"status": "no-linear"}
    next_msg = verify.delivery_next_action(
        "fixture", report_no_linear.suites, report=report_no_linear
    )
    assert "repair" in next_msg and "./adlc link" not in next_msg
    assert "owner publication is unconfirmed" not in next_msg
    assert not any(
        "owner publication is unconfirmed" in line
        for line in merge._incomplete_causes(report_no_linear)
    )
    runs_after, _ = verify._load_records(verify._records_path(root, "fixture"))
    problems = merge._failed_delivery_problems(root, runs_after, report_no_linear)
    assert any("repair" in line for line in problems)
    profile = runs_after[-1]["execution_profiles"][case["invocation"]]
    assert (
        verify.retain_completed_case(
            verify.GitChangeFacts(root),
            "unit",
            node,
            runs_after,
            report_no_linear.tree_after,
            scope="final",
            current_profile=profile,
        )
        is None
    )

    # Part B1: configured linear.team missing from connected workspaces stays
    # unconfirmed, saves no owner, and surfaces the real cause and next step.
    project_id = "11111111-2222-4333-8444-555555555555"
    cfg["linear"] = {
        "team": "ENG",
        "project_id": project_id,
        "flaky_labels": ["Tests", "Bug"],
    }
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "configure linear.team")
    if counter.exists():
        counter.unlink()

    fake = Fake(tmp_path, monkeypatch)
    orca_missing_team = fake.play(
        raw_step(
            "linear",
            "team",
            "list",
            teams=[{"key": "OPS", "workspace": {"id": "ws2"}}],
        )
    )
    monkeypatch.setattr(linear, "client", lambda: orca_missing_team)
    report_missing = verify.run_for_merge(state.load(root, "fixture"), base)
    case_missing = report_missing.suites["unit"]["cases"][node]
    assert report_missing.final_result == "incomplete"
    assert not report_missing.passed
    assert verify.case_outcome(node, case_missing, root=root) == "incomplete"
    assert "identifier" not in (case_missing.get("owner") or {})
    assert len(fake.calls()) == 1
    missing_next = verify.delivery_next_action(
        "fixture", report_missing.suites, report=report_missing
    )
    assert "ENG" in missing_next and ".adlc/config.yml" in missing_next
    assert any(
        "ENG" in line and ".adlc/config.yml" in line
        for line in merge._incomplete_causes(report_missing)
    )

    # Part B2 (control): configured linear.team present among two teams confirms
    # a parentless owner and passes delivery.
    runs_after, _ = verify._load_records(verify._records_path(root, "fixture"))
    if counter.exists():
        counter.unlink()
    two_teams = [
        {"key": "ENG", "workspace": {"id": "ws1"}},
        {"key": "OPS", "workspace": {"id": "ws2"}},
    ]

    def _run_with_confirm() -> verify.Report:
        # Wrap confirm_flaky_owner's Orca client with dynamic read-back using Fake.
        # Note: Part B1 retained its measured retry attempts, so Part B2 resumes
        # owner confirmation on the same origin run without re-running pytest.
        real_confirm = linear.confirm_flaky_owner

        def confirm_with_fake(orca_unused, ws_arg, **kwargs):
            _, _, body = linear.flaky_diagnostic(
                kwargs["suite"],
                kwargs["node"],
                kwargs["case"],
                kwargs["run"],
                kwargs["source"],
                kwargs["target"],
                root=ws_arg.root,
            )
            issue = {
                "identifier": "ENG-88",
                "url": "https://linear.app/acme/issue/ENG-88",
                "state": {"name": "Backlog", "type": "backlog"},
                "team": {"key": "ENG"},
                "description": body,
                "project": {"id": project_id},
            }
            orca = fake.play(
                raw_step("linear", "team", "list", teams=two_teams),
                raw_step(
                    "linear",
                    "list-issues",
                    issues=[],
                    truncated=False,
                    meta={"hasMore": False},
                ),
                raw_step(
                    "linear",
                    "save-issue",
                    issue=issue,
                    meta={"workspaceId": "ws1"},
                ),
                raw_step(
                    "linear",
                    "issue",
                    issue=issue,
                    meta={"resolved": {"workspaceId": "ws1"}},
                ),
            )
            return real_confirm(orca, ws_arg, **kwargs)

        monkeypatch.setattr(linear, "confirm_flaky_owner", confirm_with_fake)
        monkeypatch.setattr(linear, "client", lambda: None)
        return verify.run_for_merge(state.load(root, "fixture"), base)

    report_with_team = _run_with_confirm()
    case_with_team = report_with_team.suites["unit"]["cases"][node]
    assert report_with_team.final_result == "passed"
    assert report_with_team.passed
    assert verify.case_outcome(node, case_with_team, root=root) == "flaky"
    assert case_with_team["owner"]["identifier"] == "ENG-88"
    save_call = fake.calls()[2]
    assert "--parent-id" not in save_call
    assert "--team" in save_call and save_call[save_call.index("--team") + 1] == "ENG"

