"""The tests of the check runner, `./adlc verify`.

LT-1043 keeps only the tests that protect an item of its keep list: a delivery
of an untested tree, a loss of a verification record, a provider call outside
the budget, a credential in a record, a removal of uncommitted work, and a
false pass.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import yaml

from _repo import REPO_ROOT, SRC_ROOT, write_fixture_test_map
from adlc import (
    affected,
    brief,
    config,
    control,
    heavy_run,
    lead,
    reach,
    regression,
    state,
    verify,
    workspace,
)
from adlc.state import StateError, Workspace


def _script(root: Path, name: str, body: str, exit_code: int = 0) -> tuple[str, ...]:
    """A command that writes what the test needs and exits how it says."""
    path = root / f"{name}.py"
    path.write_text(body + f"\nraise SystemExit({exit_code})\n", encoding="utf-8")
    return (sys.executable, str(path))


# --- the evidence block ----------------------------------------------------------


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


def _selected_without_python(
    root: Path, *args: Any, **kwargs: Any
) -> tuple[dict[str, Any], str, list[verify.Check]]:
    """Keep the Python scheduler out of command-transport tests."""
    checks = (
        [verify.run_check("frontend-tests", ("make", "test-frontend"), root)]
        if kwargs.get("frontend_tests")
        else []
    )
    return (
        _empty_suites(),
        "passed" if all(check.passed for check in checks) else "failed",
        checks,
    )


def _report(**overrides: Any) -> verify.Report:
    report = verify.Report(
        checks=[
            verify.Check(name="lint", command="make lint"),
            verify.Check(
                name="tests",
                command="pytest",
                summaries=[{"passed": 642}],
                decision=["test-selection: integration suite skipped"],
            ),
        ],
        head="abc1234",
        finished="2026-08-27T18:00:00Z",
        dirty=[],
    )
    for key, value in overrides.items():
        setattr(report, key, value)
    return report


@pytest.mark.parametrize("mixed", [False, True], ids=["alone", "with-backend"])
@pytest.mark.parametrize(
    "artifacts",
    [
        ("frontend/src/api/schema.d.ts",),
        ("frontend/src/test/openapi.json",),
        ("tools/cli/README.md",),
        (
            "frontend/src/api/schema.d.ts",
            "frontend/src/test/openapi.json",
            "tools/cli/README.md",
        ),
    ],
    ids=["types", "openapi", "console-readme", "together"],
)
def test_generated_contracts_keep_their_readers_beside_backend_changes(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    artifacts: tuple[str, ...],
    mixed: bool,
) -> None:
    """Safe-tree-only and mixed changes take different classifier branches.

    The real diff, map, classifier, and derived selector must preserve the
    backend readers and the README readers without inventing pytest readers
    of frontend artifacts. Frontend checks remain selected for those inputs.
    The change holds no test module, so the run owes none to the finish check.
    """
    clone_repository(git_template, tmp_path)
    write_fixture_test_map(
        tmp_path,
        config_overrides={
            "checks": {
                "commands": [
                    {
                        "name": "frontend-lint",
                        "command": ["true"],
                        "scope": "final",
                        "paths": ["frontend/"],
                    }
                ]
            }
        },
    )
    backend = "backend/services/contracts.py"
    unit = "backend/tests/test_contracts.py"
    integration = "backend/tests/integration/test_contracts.py"
    readme_readers = {
        "backend/tests/test_dev_database_reset.py",
        "tools/cli_tests/test_catalog_docs.py",
    }
    _write(
        tmp_path,
        {
            **dict.fromkeys((*artifacts, *readme_readers, unit, integration), "\n"),
            backend: "VALUE = 1\n",
            "frontend/package.json": "{}\n",
            ".gitignore": ".adlc-cache/\n.adlc-locks/\n",
        },
    )
    reach.write(
        tmp_path,
        reach.ReachMap(
            head="a" * 40,
            recorded="2026-11-12T00:00:00Z",
            modules={unit: frozenset({backend}), integration: frozenset({backend})},
        ),
    )
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "baseline"], cwd=tmp_path, check=True)
    base = state.head(tmp_path)
    paths = [*artifacts, *([backend] if mixed else [])]
    for path in paths:
        with (tmp_path / path).open("a", encoding="utf-8") as target:
            target.write("\n")

    selected = verify.derive_change_selection(
        tmp_path, base, affected.tree_hash(tmp_path, "demo")
    )

    assert selected.kind == "selected", selected.reason
    decision = selected.decision
    assert decision is not None
    expected_unit = readme_readers if "tools/cli/README.md" in artifacts else set()
    assert set(decision.unit_selection) == expected_unit | ({unit} if mixed else set())
    assert list(decision.selection) == ([integration] if mixed else [])
    assert not any(selected.modules.values())
    assert not decision.suite_problems and not decision.deferring_paths
    assert bool(
        verify._selected_final_checks(tmp_path, decision, "reach", deferred=False)
    ) is any(path.startswith("frontend/") for path in artifacts)


# --- the recorded wait -----------------------------------------------------------


def _workspace(
    tmp_path: Path,
    run_open: bool,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> Workspace:
    clone_repository(git_template, tmp_path)
    ws = state.create(tmp_path, "demo", "2026-08-27T12:00:00Z")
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
    if run_open:
        ws.state["execution"].append(
            {
                "seq": 2,
                "kind": "run",
                "started": "2026-08-27T12:00:00Z",
                "ended": None,
                "stage": "implement",
                "tool": "claude-code",
            }
        )
    state.save(ws)
    return ws


def _rows(ws: Workspace, kind: str) -> list[dict[str, Any]]:
    parsed = yaml.safe_load(ws.path.read_text(encoding="utf-8"))
    return [row for row in parsed["execution"] if row["kind"] == kind]


@pytest.mark.parametrize("outcome", ["returns", "raises"])
def test_a_record_write_during_the_checks_survives_them(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    outcome: str,
) -> None:
    """A close once lost four decisions and a wait row: they were written
    while the checks ran for minutes, and verify then saved the record it had
    loaded before the checks over them. The write here goes through the real
    `./adlc decide` path while the stubbed checks run."""
    ws = _workspace(
        tmp_path,
        run_open=True,
        git_template=git_template,
        clone_repository=clone_repository,
    )

    def decide_meanwhile(*a: Any, **k: Any) -> verify.Report:
        written = control.main(
            [
                "decide",
                "demo",
                "--question",
                "written while the checks ran",
                "--decision",
                "kept",
                "--by",
                "default",
            ],
            root=tmp_path,
        )
        assert written == 0
        if outcome == "raises":
            raise RuntimeError("the check runner died")
        return _report()

    monkeypatch.setattr(verify, "run_all", decide_meanwhile)
    if outcome == "raises":
        with pytest.raises(RuntimeError):
            verify.run_with_wait(ws, full=True)
    else:
        verify.run_with_wait(ws, full=True)
        assert len(_verification_runs(tmp_path)) == 1
    parsed = yaml.safe_load(ws.path.read_text(encoding="utf-8"))
    assert [d["question"] for d in parsed["decisions"]] == [
        "written while the checks ran"
    ]
    assert _rows(ws, "system-wait") == []


# --- both sides of a rename ------------------------------------------------------


def test_both_sides_of_a_rename_are_relevant_dirty(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> None:
    """A staged rename from the excluded workspace into the `adlc` package once
    read as no relevant change, and the runner then claimed a tested tree
    with no uncommitted edits."""
    clone_repository(git_template, tmp_path)
    source = tmp_path / "docs" / "features" / "demo" / "notes.md"
    source.parent.mkdir(parents=True)
    source.write_text("x\n" * 50, encoding="utf-8")
    (tmp_path / "backend").mkdir()
    spaced = tmp_path / "backend" / "with space.md"
    spaced.write_text("y\n", encoding="utf-8")
    unicode_path = tmp_path / "backend" / "naïve.md"
    unicode_path.write_text("z\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=tmp_path, check=True)
    (tmp_path / "src/adlc").mkdir(parents=True)
    subprocess.run(
        [
            "git",
            "mv",
            "docs/features/demo/notes.md",
            "src/adlc/notes.md",
        ],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(
        ["git", "mv", "backend/with space.md", "docs/features/demo/moved.md"],
        cwd=tmp_path,
        check=True,
    )
    unicode_path.write_text("changed\n", encoding="utf-8")
    assert verify.relevant_dirty(tmp_path, "demo") == [
        "backend/naïve.md",
        "backend/with space.md",
        "src/adlc/notes.md",
    ]


# --- the tested tree's identity ----------------------------------------------------


def _commit_repo(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> Path:
    """A committed repository with one feature workspace and one outside file,
    so a workspace edit and an outside edit can be told apart."""
    clone_repository(git_template, tmp_path)
    (tmp_path / "docs" / "features" / "demo").mkdir(parents=True)
    (tmp_path / "docs" / "features" / "demo" / "notes.md").write_text(
        "x\n", encoding="utf-8"
    )
    (tmp_path / "outside.py").write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-q", "-m", "base"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    return tmp_path


def _fake_tree_hash(root: Path, slug: str) -> str:
    """Hash fixture inputs without Git, excluding its metadata, advisory locks
    and the feature workspace.

    Generated locks do not change tested inputs.
    The real Git-backed hash has its own tests above.
    """
    excluded = root / "docs" / "features" / slug
    digest = hashlib.sha1()
    for path in sorted(root.rglob("*")):
        if (
            not path.is_file()
            or ".git" in path.parts
            or ".adlc-locks" in path.parts
            or (root / ".adlc" / "local") in path.parents
            or excluded in path.parents
        ):
            continue
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _write_checks_config(
    root: Path,
    commands: list[dict[str, Any]] | None = None,
    pytest_suites: dict[str, Any] | None = None,
) -> None:
    """Write `.adlc/config.yml` `checks` for a fixture repository."""
    cfg_path = root / ".adlc" / "config.yml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = (
        yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if cfg_path.is_file()
        else {"version": 1}
    ) or {"version": 1}
    checks_block: dict[str, Any] = {}
    if commands is not None:
        checks_block["commands"] = commands
    if pytest_suites is not None:
        checks_block["pytest"] = pytest_suites
    cfg["checks"] = checks_block
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")


@pytest.fixture
def cheap_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub `tree_hash` and `run_selected_cases` when a test checks `run_all`
    control flow rather than Git hashing or pytest execution."""

    def fixture_final(
        root: Path,
        slug: str,
        decision: affected.Decision,
        runs: list[dict[str, Any]],
        mode: str,
        **kwargs: Any,
    ) -> tuple[dict[str, Any], str, list[verify.Check]]:
        return _empty_suites(), "passed", []

    monkeypatch.setattr(verify, "run_selected_cases", fixture_final)
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", ""))
    )
    monkeypatch.setattr(affected, "tree_hash", _fake_tree_hash)
    monkeypatch.setattr(affected, "selection_base", lambda *args, **kwargs: "base")
    monkeypatch.setattr(
        affected,
        "decide",
        lambda slug, **kwargs: (
            affected.Decision((), "stubbed", baseline="base"),
            "base",
        ),
    )


def _write_delivery_settings(root: Path) -> None:
    write_fixture_test_map(root, batch_features=3, evening_hour=23)


def _python_independent_request(root: Path, git_template: Path, clone_repository):
    clone_repository(git_template, root)
    smoke = "backend/tests/test_smoke.py"
    audit = "backend/tests/test_audit.py::test_audit"
    write_fixture_test_map(
        root,
        smoke={"application": [smoke]},
        source_audits={"all": [audit]},
        overrides={
            "safe_trees": ["web/"], "safe_root_files": ["client.json"],
            "reverse_map": {"web/": [], "client.json": []},
        },
    )
    _write(root, {
        smoke: "def test_smoke():\n    pass\n",
        audit.split("::")[0]: "def test_audit():\n    pass\n",
        "web/app.js": "initial\n", "client.json": "{}\n",
        ".gitignore": ".adlc-locks/\n",
    })
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "independent request"], cwd=root, check=True)
    decision = affected.Decision(
        (), "configured independent inputs", unit_narrowed=True,
        integration_narrowed=True, baseline=state.head(root),
        changed=("web/app.js", "client.json"),
    )
    return decision, smoke, audit


@pytest.mark.parametrize("retain_from", ["debug", "final"])
def test_independent_selection_keeps_required_reader_and_failure_obligations(
    tmp_path: Path, git_template: Path, clone_repository,
    monkeypatch: pytest.MonkeyPatch, retain_from: str,
) -> None:
    """Keep-list 6: an empty Python pass never satisfies a reader or owed failure."""
    from dataclasses import replace

    decision, smoke, audit = _python_independent_request(tmp_path, git_template, clone_repository)
    admissions = []

    @contextlib.contextmanager
    def admitted(*args, **kwargs):
        admissions.append(True)
        yield heavy_run.Waited(0, "")

    monkeypatch.setattr(heavy_run, "held", admitted)
    with verify._prepared_lock(
        tmp_path, "fixture", "independent", decision, [], "reach",
        budget=heavy_run.AdmissionBudget(), retain_from=retain_from,
        delivery_shape=True, target=decision.baseline,
    ) as (waited, prepared):
        suites, result, checks = verify.run_selected_cases(
            tmp_path, "fixture", decision, [], "reach", retain_from=retain_from,
            delivery_shape=True, prepared=prepared,
        )
    assert waited is None and not admissions
    assert result == "passed" and not checks
    assert all(not scope["required_ids"] for scope in suites.values())
    assert verify.has_delivery_policy({"suites": suites, "test_group": "application"}, tmp_path, decision=decision)
    # A currently selected reader cannot use that empty evidence.
    reader = replace(decision, qualified_readers=(smoke,))
    assert not verify.has_delivery_policy({"suites": suites, "test_group": "application"}, tmp_path, decision=reader)
    runs = [{"scope": "final", "suites": {"unit": {"cases": {audit: {"outcome": "failed"}}}}}]
    with verify._prepared_lock(
        tmp_path, "fixture", "required failure", decision, runs, "reach",
        budget=heavy_run.AdmissionBudget(), retain_from="final",
        target=decision.baseline,
    ) as (waited, prepared):
        assert waited is not None
        required, _ = verify._required_delivery_subjects(
            tmp_path, decision, prepared.scopes, prepared.additions,
            prepared.settings.source_audits, runs,
        )
        assert audit in required["unit"]
    assert admissions


def test_audit_cases_require_all_readers_to_be_accounted_for(
    tmp_path: Path, git_template: Path, clone_repository,
) -> None:
    """Keep-list 6: a second reader must not lose coverage in an audit module."""
    from dataclasses import replace

    decision, smoke, audit = _python_independent_request(tmp_path, git_template, clone_repository)
    module = audit.partition("::")[0]
    second = module + "::test_second"
    unrelated = module + "::test_other"
    source = (
        "from pathlib import Path\n"
        "def test_audit():\n    Path('web/app.js').read_text()\n"
        "def test_second():\n    Path('client.json').read_text()\n"
        "def test_other():\n    pass\n"
    )
    (tmp_path / module).write_text(source)
    mapping = {
        "web/": {"readers": [module], "audit_cases": [audit]},
        "client.json": {"readers": [module], "audit_cases": [second, audit]},
    }
    write_fixture_test_map(
        tmp_path, smoke={"application": [smoke]}, source_audits={"all": [audit, second, unrelated]},
        overrides={"safe_trees": ["web/"], "safe_root_files": ["client.json", "unknown.json"], "reverse_map": mapping},
    )

    def required(*paths, readers=(), runs=()):
        current = replace(
            decision, changed=paths, unit_selection=(module,),
            qualified_readers=affected.qualified_readers(tmp_path, paths),
        )
        prepared = verify.prepare_selected_cases(
            tmp_path, "fixture", current, list(runs), "reach", readers={"unit": list(readers)}
        )
        subjects, _ = verify._required_delivery_subjects(
            tmp_path, current, prepared.scopes, prepared.additions, prepared.settings.source_audits,
            list(runs),
        )
        return subjects["unit"]

    assert required("web/app.js") == [audit]
    assert required(*decision.changed) == [audit, second]
    failed = {"scope": "final", "suites": {"unit": {"cases": {unrelated: {"outcome": "failed"}}}}}
    assert set(required("web/app.js", readers=[smoke], runs=[failed])) == {smoke, audit, unrelated}
    for path in ("backend/app.py", "unknown.json"):
        assert {smoke, audit, second, unrelated} <= set(required("web/app.js", path))
    (tmp_path / module).write_text(source + "def test_regular():\n    Path('web/app.js').read_text()\n")
    assert {module, smoke, audit, second, unrelated} <= set(required("web/app.js"))


@pytest.mark.parametrize("scope", ["static", "final"])
def test_independent_paths_execute_required_commands_and_preserve_failure(
    tmp_path: Path, git_template: Path, clone_repository,
    monkeypatch: pytest.MonkeyPatch, scope: str,
) -> None:
    """Keep-list 6: skipping Python work cannot turn a failed command into a pass."""
    decision, _, _ = _python_independent_request(tmp_path, git_template, clone_repository)
    monkeypatch.setattr(verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass")))
    admissions = []

    @contextlib.contextmanager
    def admitted(*args, **kwargs):
        admissions.append(True)
        yield heavy_run.Waited(0, "")

    monkeypatch.setattr(heavy_run, "held", admitted)
    for exit_code in (1, 0):
        _write_checks_config(tmp_path, [{
            "name": "web-check", "scope": scope, "paths": ["web/"],
            "command": [sys.executable, "-c", f"raise SystemExit({exit_code})"],
        }])
        report = verify.run_all(
            tmp_path, "fixture", scope="final", decision=decision,
            selection_base=decision.baseline, target=decision.baseline,
        )
        command = next(check for check in report.checks if check.name == "web-check")
        assert command.returncode == exit_code
        assert (report.final_result == "passed") is (exit_code == 0)
    assert bool(admissions) is (scope == "final")


def _verify_workspace(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    *,
    run_open: bool = True,
) -> Workspace:
    """A saved lifecycle workspace under a template repository, so
    `run_with_wait` has a real run to wait on; the tree is stubbed by
    `cheap_tree`, so no commit is needed."""
    ws = _workspace(tmp_path, run_open, git_template, clone_repository)
    with (tmp_path / ".gitignore").open("a") as ignored:
        ignored.write("\n.adlc-locks/\n")
    _write_delivery_settings(tmp_path)
    return ws


def test_the_hash_ignores_workspace_changes_and_sees_everything_else(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> None:
    repo = _commit_repo(tmp_path, git_template, clone_repository)
    baseline = affected.tree_hash(repo, "demo")
    assert baseline != "unknown"
    assert affected.tree_hash(repo, "demo") == baseline, "computing it twice is equal"

    (repo / "docs" / "features" / "demo" / "notes.md").write_text(
        "edited\n", encoding="utf-8"
    )
    (repo / "docs" / "features" / "demo" / "new-file.md").write_text(
        "new\n", encoding="utf-8"
    )
    assert (
        affected.tree_hash(repo, "demo") == baseline
    ), "a workspace change is invisible"

    (repo / "outside.py").write_text("tracked edit\n", encoding="utf-8")
    after_tracked_edit = affected.tree_hash(repo, "demo")
    assert after_tracked_edit != baseline, "a tracked edit outside it changes the hash"

    (repo / "untracked.py").write_text("new\n", encoding="utf-8")
    after_untracked = affected.tree_hash(repo, "demo")
    assert after_untracked != after_tracked_edit, "an untracked file changes it"

    (repo / "outside.py").unlink()
    after_deletion = affected.tree_hash(repo, "demo")
    assert after_deletion != after_untracked, "a deletion changes it"

    (repo / "untracked.py").rename(repo / "renamed.py")
    after_rename = affected.tree_hash(repo, "demo")
    assert after_rename != after_deletion, "a rename changes it"


def test_an_edit_while_a_check_is_blocked_yields_unequal_tree_hashes(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> None:
    """A hash taken only before the run proves what it started from, not what
    it tested: an edit while the five commands run must be caught, not missed
    by a single hash taken up front."""
    repo = _commit_repo(tmp_path, git_template, clone_repository)
    release = repo / "release"
    started = repo / "started"
    command = _script(
        repo,
        "blocked",
        "import time\n"
        "from pathlib import Path\n"
        f"started = Path({str(started)!r})\n"
        f"release = Path({str(release)!r})\n"
        "started.write_text('go')\n"
        "while not release.exists():\n"
        "    time.sleep(0.01)\n",
    )

    def edit_then_release() -> None:
        # Waits for the check process itself to report in, rather than a fixed
        # delay: `tree_before` is hashed before the check even launches, so any
        # wait long enough to survive contention on a busy runner would also
        # survive a race that only got lucky under load, and never fails loud.
        while not started.exists():
            time.sleep(0.01)
        (repo / "outside.py").write_text("changed mid-run\n", encoding="utf-8")
        release.write_text("go\n", encoding="utf-8")

    releaser = threading.Thread(target=edit_then_release)
    releaser.start()
    try:
        _write_checks_config(repo, [{"name": "lint", "command": list(command)}])
        with mock.patch.object(
            verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", ""))
        ):
            report = verify.run_all(repo, "demo")
    finally:
        releaser.join()

    assert not report.one_tree
    assert report.tree_before != report.tree_after


def _verification_runs(tmp_path: Path) -> list[dict[str, Any]]:
    return yaml.safe_load(
        workspace.verification_path(tmp_path, "demo").read_text(encoding="utf-8")
    )["runs"]


def test_overlapping_static_and_named_debug_runs_keep_distinct_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    cheap_tree: None,
) -> None:
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    records_path = workspace.verification_path(tmp_path, ws.slug)
    seeded = [verify._record_entry(_report(), seq) for seq in (3, 8)]
    verify._save_records(records_path, seeded)
    case_id = "backend/tests/test_overlap.py::test_debug_case"
    module = tmp_path / case_id.split("::")[0]
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text("def test_debug_case():\n    pass\n", encoding="utf-8")
    static_loaded = threading.Event()
    debug_loaded = threading.Event()
    release_static = threading.Event()
    reports: dict[str, verify.Report | None] = {}
    errors: list[BaseException] = []

    def static_checks(*args: Any, **kwargs: Any) -> verify.Report:
        assert kwargs["runs"] == seeded
        static_loaded.set()
        assert debug_loaded.wait(10), "debug did not load its execution snapshot"
        assert release_static.wait(10), "static result was not released"
        return _report(checks=[verify.Check("lint", "make lint", returncode=1)])

    def debug_cases(
        root: Path,
        slug: str,
        decision: affected.Decision,
        runs: list[dict[str, Any]],
        mode: str,
        **kwargs: Any,
    ) -> tuple[dict[str, Any], str, list[verify.Check]]:
        assert runs == seeded
        assert kwargs["cases"] == {"unit": [case_id]}
        debug_loaded.set()
        assert static_loaded.wait(10), "static did not load its execution snapshot"
        suites = _empty_suites()
        suites["unit"].update(
            modules=[case_id.split("::")[0]],
            ids=[case_id],
            cases={case_id: {"outcome": "passed", "retained": False}},
        )
        return (
            suites,
            "passed",
            [verify.Check("tests", "named debug case", summaries=[{"passed": 1}])],
        )

    monkeypatch.setattr(verify, "run_all", static_checks)
    monkeypatch.setattr(verify, "run_selected_cases", debug_cases)

    def run_worker(name: str, execute: Callable[[], verify.Report | None]) -> None:
        try:
            reports[name] = execute()
        except BaseException as error:
            errors.append(error)

    static_worker = threading.Thread(
        target=run_worker,
        args=("static", lambda: verify.run_with_wait(ws)),
        daemon=True,
    )
    debug_worker = threading.Thread(
        target=run_worker,
        args=("debug", lambda: verify.run_debug_cases(ws, [case_id])),
        daemon=True,
    )
    static_worker.start()
    debug_worker.start()
    try:
        assert static_loaded.wait(10), "static checks did not start"
        assert debug_loaded.wait(10), "debug checks did not start"
        debug_worker.join(10)
        assert not debug_worker.is_alive(), "debug did not record and return"
    finally:
        release_static.set()
        static_worker.join(10)
        debug_worker.join(10)
    assert not static_worker.is_alive(), "static did not record and return"
    assert not debug_worker.is_alive(), "debug did not return during cleanup"
    assert not errors, errors

    runs = _verification_runs(tmp_path)
    assert runs[: len(seeded)] == seeded
    assert len(runs) == len(seeded) + 2
    assert [entry["seq"] for entry in runs] == [3, 8, 9, 10]
    for name, entry, count in (("debug", runs[-2], 3), ("static", runs[-1], 4)):
        report = reports[name]
        assert report is not None
        assert report.seq == entry["seq"]
        assert report.scope == entry["scope"] == name
        assert report.passed == entry["passed"] == (name == "debug")
        assert yaml.safe_load(report.generated_records) == {"runs": runs[:count]}
    debug = reports["debug"]
    assert debug is not None
    assert runs[-2]["result"] == debug.result == "passed"
    assert debug.suites["unit"]["cases"][case_id]["origin_run"] == debug.seq == 9


def test_reuse_never_fires_on_a_failing_record(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    cheap_tree: None,
) -> None:
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    failing = _script(tmp_path, "bad", "print('boom')", exit_code=1)
    _write_checks_config(tmp_path, [{"name": "lint", "command": list(failing)}])
    first = verify.run_with_wait(ws, full=True)
    second = verify.run_with_wait(ws, full=True)
    assert not first.passed
    assert second.reused_from is None


def test_reuse_never_fires_on_a_different_selection_base(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    cheap_tree: None,
) -> None:
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    command = _script(tmp_path, "ok", "print('ok')")
    _write_checks_config(tmp_path, [{"name": "lint", "command": list(command)}])
    first = verify.run_with_wait(ws, full=True)
    with mock.patch.object(
        affected,
        "decide",
        return_value=(affected.Decision((), "changed base"), "other"),
    ):
        different_base = verify.run_with_wait(ws, full=True)
    assert different_base.reused_from is None
    assert first.reused_from is None


def test_reuse_never_fires_on_a_record_whose_tree_hashes_differ() -> None:
    """An edit landed mid-run and was then reverted, so the tree is again the
    one the run started from.

    Every other condition matches: the record is a passed final run with
    complete suites, and its selection base, test group, and mode are the
    request's. The record still proves nothing about one tree, because no
    single tree was under test from start to finish. The equal-hashes
    condition is the only thing that can reject it here, which is why the
    request asks for `tree_before`."""
    unequal = {**_delivery_run(1, True), "tree_before": "aaa", "tree_after": "bbb"}
    assert verify._find_reusable([unequal], "aaa", "base", "mixed", "full") is None
    assert verify._find_reusable([unequal], "bbb", "base", "mixed", "full") is None


def test_reuse_never_fires_on_an_unknown_hash() -> None:
    """Outside a checkout the hash is `unknown`, and `unknown` never matches —
    otherwise every run outside a checkout would "reuse" every other. Every
    other condition of the record matches the request."""
    unknown = {
        **_delivery_run(1, True),
        "tree_before": "unknown",
        "tree_after": "unknown",
    }
    assert verify._find_reusable([unknown], "unknown", "base", "mixed", "full") is None


# --- config-driven checks, prerequisites, deferral, redaction, and fsmonitor ------


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def test_built_in_records_check_runs_under_records_only_and_fails_on_invalid_record(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 4, 6: under `records_only=True`, the built-in
    `records` check (`./adlc validate`) still runs while configured application
    checks are skipped with `DOCUMENT_ONLY_SKIP`, and a failing `records` check
    fails the verification (control: valid record passes)."""
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    _write_checks_config(
        tmp_path,
        [
            {"name": "lint", "command": [sys.executable, "-c", "pass"]},
            {"name": "typecheck", "command": [sys.executable, "-c", "pass"]},
        ],
    )
    called: list[str] = []

    def fake_run_check(
        name: str, command: tuple[str, ...], cwd: Path, **kwargs: Any
    ) -> verify.Check:
        called.append(name)
        problems = control.validate_all(cwd) if name == "records" else []
        return verify.Check(name, " ".join(command), returncode=int(bool(problems)))

    monkeypatch.setattr(verify, "run_check", fake_run_check)
    decision = affected.Decision((), "docs", baseline="base", changed=("docs/a.md",))

    # Control: valid record passes, application checks skipped with DOCUMENT_ONLY_SKIP.
    passed = verify.run_all(
        tmp_path,
        ws.slug,
        decision=decision,
        selection_base="base",
        tree_before="t",
        records_only=True,
    )
    assert passed.passed
    assert called == ["records"]
    by_name = {c.name: c for c in passed.checks}
    assert by_name["records"].skipped is None and by_name["records"].passed
    assert by_name["lint"].skipped == verify.DOCUMENT_ONLY_SKIP
    assert by_name["typecheck"].skipped == verify.DOCUMENT_ONLY_SKIP

    # Refusal proof: corrupting the record fails the built-in `records` check.
    called.clear()
    ws.path.write_text(
        ws.path.read_text(encoding="utf-8").replace("risk: low", "risk: invalid"),
        encoding="utf-8",
    )
    failed = verify.run_all(
        tmp_path,
        ws.slug,
        decision=decision,
        selection_base="base",
        tree_before="t",
        records_only=True,
    )
    assert not failed.passed
    assert called == ["records"]
    failed_records = next(c for c in failed.checks if c.name == "records")
    assert failed_records.returncode == 1


def test_configured_check_named_records_cannot_be_masked_by_built_in_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cheap_tree: None
) -> None:
    """ADLC keep-list item 6: a configured static check named `records` that
    exits non-zero fails `run_all` even when the built-in `records` validator
    passes concurrently (control: both passing produces a passing report)."""
    fail_flag = tmp_path / "fail_configured_records"
    builtin_log = tmp_path / "builtin_records.log"
    configured_cmd = _script(
        tmp_path,
        "configured_records",
        "from pathlib import Path\n"
        f"if Path({str(fail_flag)!r}).exists():\n"
        "    raise SystemExit(7)\n",
    )
    builtin_cmd = _script(
        tmp_path,
        "builtin_records",
        f"with open({str(builtin_log)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write('ran\\n')\n",
    )
    _write_checks_config(
        tmp_path,
        [{"name": "records", "command": list(configured_cmd)}],
    )
    monkeypatch.setattr(verify, "RECORDS_CHECK", ("records", builtin_cmd))
    decision = affected.Decision((), "code", baseline="base", changed=("app.py",))

    # Failure case: configured `records` fails while built-in `records` passes.
    fail_flag.write_text("1", encoding="utf-8")
    failed = verify.run_all(
        tmp_path,
        "demo",
        decision=decision,
        selection_base="base",
        tree_before="t",
    )
    assert not failed.passed
    records_checks = [c for c in failed.checks if c.name == "records"]
    assert len(records_checks) == 2
    assert {c.returncode for c in records_checks} == {0, 7}
    assert len(builtin_log.read_text(encoding="utf-8").splitlines()) == 1

    # Control: when the configured `records` check also exits 0, both pass.
    fail_flag.unlink()
    passed = verify.run_all(
        tmp_path,
        "demo",
        decision=decision,
        selection_base="base",
        tree_before="t",
    )
    assert passed.passed
    control_checks = [c for c in passed.checks if c.name == "records"]
    assert len(control_checks) == 2
    assert all(c.passed and c.returncode == 0 for c in control_checks)
    assert len(builtin_log.read_text(encoding="utf-8").splitlines()) == 2


@pytest.mark.parametrize("conditional", [False, True])
def test_configured_prerequisite_deduplicates_expands_virtual_env_and_gates_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cheap_tree: None, conditional: bool
) -> None:
    """ADLC keep-list items 4, 6: a shared `prerequisite` runs once across
    multiple checks, derives the prerequisite environment (setting
    `VIRTUAL_ENV=<root>/.venv` even when a different `VIRTUAL_ENV` is active),
    and fails the run before dependent checks start on non-zero exit (control:
    passing prerequisite runs all dependent checks)."""
    prereq_log = tmp_path / "prereq.log"
    dep_log = tmp_path / "deps.log"
    fail_flag = tmp_path / "fail_prereq"
    prereq_cmd = _script(
        tmp_path,
        "prereq",
        "import os\n"
        "from pathlib import Path\n"
        f"with open({str(prereq_log)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write(os.environ.get('VIRTUAL_ENV', '') + '\\n')\n"
        f"if Path({str(fail_flag)!r}).exists():\n"
        "    raise SystemExit(1)\n",
    )
    dep1_cmd = _script(
        tmp_path,
        "dep1",
        f"open({str(dep_log)!r}, 'a', encoding='utf-8').write('dep1\\n')",
    )
    dep2_cmd = _script(
        tmp_path,
        "dep2",
        f"open({str(dep_log)!r}, 'a', encoding='utf-8').write('dep2\\n')",
    )
    _write_checks_config(
        tmp_path,
        [
            {
                "name": "dep1",
                "command": list(dep1_cmd),
                "paths": ["src/"],
                "prerequisite": list(prereq_cmd),
                "requires": {"env": ["PREREQ_AVAILABLE"]} if conditional else {},
            },
            {
                "name": "dep2",
                "command": list(dep2_cmd),
                "paths": ["src/"],
                "prerequisite": list(prereq_cmd),
                "requires": {"env": ["PREREQ_AVAILABLE"]} if conditional else {},
            },
        ],
    )
    monkeypatch.setenv("VIRTUAL_ENV", "/unrelated/active/venv")
    monkeypatch.setenv("PREREQ_AVAILABLE", "yes")
    decision = affected.Decision((), "src", baseline="base", changed=("src/app.py",))

    # Refusal proof: failing prerequisite stops both dependent checks from starting.
    fail_flag.write_text("1", encoding="utf-8")
    blocked = verify.run_all(
        tmp_path,
        "demo",
        decision=decision,
        selection_base="base",
        tree_before="t",
    )
    assert not blocked.passed
    assert not dep_log.exists()
    prereq_lines = prereq_log.read_text(encoding="utf-8").splitlines()
    assert prereq_lines == [str((tmp_path / ".venv").resolve())]
    dep_checks = {c.name: c for c in blocked.checks if c.name in ("dep1", "dep2")}
    assert all(not c.passed or c.skipped is not None for c in dep_checks.values())

    # Control: passing prerequisite runs once and both dependent checks run and pass.
    fail_flag.unlink()
    prereq_log.unlink()
    passed = verify.run_all(
        tmp_path,
        "demo",
        decision=decision,
        selection_base="base",
        tree_before="t",
    )
    assert passed.passed
    assert prereq_log.read_text(encoding="utf-8").splitlines() == [
        str((tmp_path / ".venv").resolve())
    ]
    assert set(dep_log.read_text(encoding="utf-8").splitlines()) == {"dep1", "dep2"}


@pytest.mark.parametrize(
    "missing_kind", ["primary", "url", "env"]
)
def test_deferred_check_defers_on_each_missing_condition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing_kind: str
) -> None:
    """Keep-list items 4 and 6: unmet requirements start neither process;
    the requirements-present control runs both without recording secrets."""
    prerequisite_log = tmp_path / "prerequisite"
    command_log = tmp_path / "command"
    prerequisite = _script(tmp_path, "prepare", f"open({str(prerequisite_log)!r}, 'w').write('started')")
    command = _script(tmp_path, "run", f"open({str(command_log)!r}, 'w').write('started')")
    _write_checks_config(tmp_path, [{
        "name": "browser-e2e", "command": list(command), "scope": "final",
        "paths": ["app/"], "prerequisite": list(prerequisite),
        "requires": {"primary_checkout": True, "urls": ["http://localhost:8100/health"],
                     "env": ["E2E_EMAIL", "E2E_PASSWORD"]},
        "redact_output": True,
    }])
    secret = "never-recorded-secret"
    monkeypatch.setenv("E2E_EMAIL", "user@example.test")
    monkeypatch.setenv("E2E_PASSWORD", secret)
    monkeypatch.setattr(verify, "_checkout_is_primary",
                        lambda root: "linked worktree" if missing_kind == "primary" else None)
    monkeypatch.setattr(verify, "_origin_answers", lambda url: missing_kind != "url")
    if missing_kind == "env":
        monkeypatch.delenv("E2E_EMAIL")
    decision = affected.Decision((), "app", baseline="base", changed=("app/x.ts",))
    [deferred] = verify.run_browser_suites(tmp_path, decision, "reach")
    assert deferred.passed and deferred.skipped is not None
    assert not prerequisite_log.exists() and not command_log.exists()
    assert secret not in json.dumps(verify._check_to_dict(deferred))

    monkeypatch.setenv("E2E_EMAIL", "user@example.test")
    monkeypatch.setattr(verify, "_checkout_is_primary", lambda root: None)
    monkeypatch.setattr(verify, "_origin_answers", lambda url: True)
    [passed] = verify.run_browser_suites(tmp_path, decision, "reach")
    assert passed.passed and passed.returncode == 0 and passed.skipped is None
    assert prerequisite_log.exists() and command_log.exists()
    assert secret not in json.dumps(verify._check_to_dict(passed))


def test_redact_output_strips_failure_tail_while_unredacted_check_retains_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 7: when all prerequisites are satisfied and the
    command fails, `redact_output=True` omits stdout/stderr tail and secrets
    from the stored check record while failing the check; control with
    `redact_output=False` retains the failure tail."""
    secret = "sentinel-password-7f3a"
    results = tmp_path / "report" / "results.json"
    cmd = _script(
        tmp_path,
        "e2e_fail",
        "import json, os, pathlib\n"
        f"print('secret=' + {secret!r})\n"
        "print('FAILED sentinel::case')\n"
        f"print('test-selection: leak ' + {secret!r})\n"
        f"p = pathlib.Path({str(results)!r})\n"
        "p.parent.mkdir(parents=True, exist_ok=True)\n"
        "p.write_text(json.dumps({'cases': [{'status': 'failed'}]}))\n",
        exit_code=1,
    )
    monkeypatch.setattr(verify, "_checkout_is_primary", lambda root: None)
    monkeypatch.setattr(verify, "_origin_answers", lambda url: True)
    monkeypatch.setenv("E2E_EMAIL", "u@example.test")
    monkeypatch.setenv("E2E_PASSWORD", secret)

    _write_checks_config(
        tmp_path,
        [
            {
                "name": "browser-e2e",
                "command": list(cmd),
                "scope": "final",
                "paths": ["app/"],
                "requires": {"primary_checkout": True, "urls": ["http://localhost:8100/health"], "env": ["E2E_EMAIL", "E2E_PASSWORD"]},
                "redact_output": True,
                "results_json": "report/results.json",
            }
        ],
    )
    decision = affected.Decision((), "app", baseline="base", changed=("app/x.ts",))
    [redacted] = verify.run_browser_suites(tmp_path, decision, "reach")
    assert redacted.returncode == 1 and not redacted.passed
    assert redacted.tail == [] and redacted.failed_tests == []
    assert redacted.summaries == [{"failed": 1}]
    saved = json.dumps(verify._check_to_dict(redacted))
    printed = verify.render(_report(checks=[redacted], scope="final", final_result="failed"))
    assert secret not in saved and secret not in printed
    assert "sentinel::case" not in saved and "sentinel::case" not in printed

    # Control: `redact_output=False` retains the failure tail.
    _write_checks_config(
        tmp_path,
        [
            {
                "name": "plain-e2e",
                "command": list(cmd),
                "scope": "final",
                "paths": ["app/"],
                "requires": {"env": ["E2E_EMAIL"]},
                "redact_output": False,
            }
        ],
    )
    [plain] = verify.run_browser_suites(tmp_path, decision, "reach")
    assert plain.returncode == 1 and not plain.passed
    assert any(secret in line for line in plain.tail)


def test_direct_pytest_execution_uses_configured_suite_and_cleaned_env_without_make(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 6: `run_selected_cases` invokes pytest directly with
    configured `python`, `config_file`, `excluded_test_trees`, and cleaned child env
    (`ADLC_REACH_RECORD=0`, stripped `MAKE*`/`CASE_REQUEST`) without a Make
    wrapper, and reports a failing test case as `failed`."""
    import shlex

    clone_repository(git_template, tmp_path)
    write_fixture_test_map(tmp_path)
    _write(
        tmp_path,
        {
            "custom_pytest.ini": "[pytest]\n",
            "backend/tests/acceptance/test_ignored.py": (
                "raise AssertionError('ignored path was collected')\n"
            ),
            "backend/tests/test_env_check.py": (
                "import os\n"
                "def test_env_clean():\n"
                "    assert os.environ.get('ADLC_REACH_RECORD') == '0'\n"
                "    assert os.environ.get('CUSTOM_SUITE_VAR') == 'from-config'\n"
                "    for key in ('MAKEFLAGS', 'MAKEOVERRIDES', 'MAKELEVEL', 'MFLAGS', 'CASE_REQUEST'):\n"
                "        assert key not in os.environ\n"
            ),
            "backend/tests/test_fail_control.py": (
                "def test_must_fail():\n    assert False\n"
            ),
            ".gitignore": "__pycache__/\n.pytest_cache/\n.venv/\n",
        },
    )
    _write_checks_config(
        tmp_path,
        pytest_suites={
            "unit": {
                "python": ".venv/bin/python",
                "config_file": "custom_pytest.ini",
                "env": {"CUSTOM_SUITE_VAR": "from-config"},
            }
        },
    )
    venv_python = tmp_path / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8"
    )
    venv_python.chmod(0o755)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=tmp_path, check=True)

    # Put a poison `make` on PATH to prove `make` is never invoked.
    poison_bin = tmp_path / "poison-bin"
    poison_bin.mkdir()
    poison_make = poison_bin / "make"
    poison_make.write_text(
        f"#!{sys.executable}\nraise SystemExit('make must not be invoked')\n",
        encoding="utf-8",
    )
    poison_make.chmod(0o755)
    monkeypatch.setenv("PATH", f"{poison_bin}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("MAKEFLAGS", "stale")
    monkeypatch.setenv("CASE_REQUEST", "/stale/request.json")
    monkeypatch.setenv("CASE_WORKERS", "0")

    ok_decision = affected.Decision(
        (),
        "unit",
        ("backend/tests/test_env_check.py",),
        unit_narrowed=True,
        baseline=state.head(tmp_path),
    )
    suites, outcome, checks = verify.run_selected_cases(
        tmp_path, "demo", ok_decision, [], "reach", retain_from="none"
    )
    assert outcome == "passed"
    assert suites["unit"]["cases"]["backend/tests/test_env_check.py::test_env_clean"][
        "outcome"
    ] == "passed"
    assert any(
        "-c" in c.command
        and "custom_pytest.ini" in c.command
        and "--ignore=backend/tests/acceptance" in c.command
        for c in checks
    )

    # Control: failing test case reports `failed` and never false-passes.
    fail_decision = affected.Decision(
        (),
        "unit",
        ("backend/tests/test_fail_control.py",),
        unit_narrowed=True,
        baseline=state.head(tmp_path),
    )
    fail_suites, fail_outcome, _ = verify.run_selected_cases(
        tmp_path, "demo", fail_decision, [], "reach", retain_from="none"
    )
    assert fail_outcome == "failed"
    assert fail_suites["unit"]["cases"][
        "backend/tests/test_fail_control.py::test_must_fail"
    ]["outcome"] == "failed"


def test_a_suite_configured_in_a_subdirectory_runs_its_cases_by_repository_path(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 7 (web-cancel-active-run, 2026-12-07): with
    the pytest configuration in `backend/`, pytest 9.2 names a case from
    `backend/` and ignored the plugin's renamed identity, so no requested
    case was selected and the verification stayed incomplete."""
    import shlex

    clone_repository(git_template, tmp_path)
    write_fixture_test_map(tmp_path)
    _write(
        tmp_path,
        {
            "backend/pyproject.toml": "[tool.pytest.ini_options]\n",
            "backend/tests/test_sub.py": "def test_case():\n    pass\n",
            ".gitignore": "__pycache__/\n.pytest_cache/\n.venv/\n",
        },
    )
    _write_checks_config(
        tmp_path, pytest_suites={"unit": {"config_file": "backend/pyproject.toml"}}
    )
    venv_python = tmp_path / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8"
    )
    venv_python.chmod(0o755)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=tmp_path, check=True)
    monkeypatch.setenv("CASE_WORKERS", "0")
    decision = affected.Decision(
        (),
        "unit",
        ("backend/tests/test_sub.py",),
        unit_narrowed=True,
        baseline=state.head(tmp_path),
    )
    suites, outcome, checks = verify.run_selected_cases(
        tmp_path, "demo", decision, [], "reach", retain_from="none"
    )
    assert outcome == "passed", (suites, [verify._check_to_dict(c) for c in checks])
    assert suites["unit"]["cases"]["backend/tests/test_sub.py::test_case"][
        "outcome"
    ] == "passed"


def test_run_check_disables_inherited_core_fsmonitor_while_preserving_git_config_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 6 (`LT-1098`): `run_check` appends
    `core.fsmonitor=false` via `GIT_CONFIG_COUNT` so a subprocess under a Git
    config with `core.fsmonitor=true` sees `false`, while preserving caller
    `GIT_CONFIG_COUNT` entries."""
    global_cfg = tmp_path / "gitconfig"
    global_cfg.write_text("[core]\n\tfsmonitor = true\n", encoding="utf-8")
    out_file = tmp_path / "probe.json"
    probe_cmd = _script(
        tmp_path,
        "probe_fsmonitor",
        "import json, subprocess\n"
        "from pathlib import Path\n"
        "fs = subprocess.check_output(['git', 'config', '--get', '--bool', 'core.fsmonitor'], text=True).strip()\n"
        "keep = subprocess.check_output(['git', 'config', '--get', 'adlc.preserved'], text=True).strip()\n"
        f"Path({str(out_file)!r}).write_text(json.dumps({{'fsmonitor': fs, 'preserved': keep}}))\n",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_cfg))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "adlc.preserved")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "yes-kept")

    check = verify.run_check("probe", probe_cmd, tmp_path)
    assert check.passed, check.tail
    observed = json.loads(out_file.read_text(encoding="utf-8"))
    assert observed == {"fsmonitor": "false", "preserved": "yes-kept"}


def test_a_browser_check_is_never_reused_as_delivery_evidence() -> None:
    run: dict[str, Any] = {
        "scope": "final",
        "final_result": "passed",
        "passed": True,
        "tree_before": "t",
        "tree_after": "t",
        "selection_base": "base",
        "test_group": "mixed",
        "selection_mode": "full",
        "suites": _empty_suites(),
        "checks": [],
    }
    assert verify._find_reusable([run], "t", "base", "mixed", "full") is not None
    for name in ("browser-visual", "browser-e2e"):
        with_browser = {**run, "checks": [{"name": name, "skipped": "deferred"}]}
        assert (
            verify._find_reusable([with_browser], "t", "base", "mixed", "full") is None
        )


def _delivery_run(
    seq: int, passed: bool, failed: tuple[str, ...] = ()
) -> dict[str, Any]:
    suites = _empty_suites()
    suites["unit"]["cases"] = {node: {"outcome": "failed"} for node in failed}
    return {
        "seq": seq,
        "scope": "final",
        "final_result": "passed" if passed else "failed",
        "passed": passed,
        "tree_before": "t",
        "tree_after": "t",
        "selection_base": "base",
        "test_group": "mixed",
        "selection_mode": "full",
        "suites": suites,
        "checks": [],
    }


def test_a_passed_delivery_check_is_no_evidence_after_a_later_one_failed_a_case() -> (
    None
):
    """A later check that failed a case the pass never ran supersedes the pass."""
    passed = _delivery_run(1, True)
    failed = _delivery_run(2, False, ("backend/tests/test_late.py::test_case",))
    assert verify._find_reusable([passed], "t", "base", "mixed", "full") is passed
    assert verify._find_reusable([passed, failed], "t", "base", "mixed", "full") is None
    assert verify._superseded_by_failure([passed, failed], passed)
    assert not verify._superseded_by_failure([failed, passed], passed)


@pytest.mark.parametrize("family", ["application", "mixed", "adlc"])
def test_reachable_record_never_satisfies_full_evidence(
    family: str, repo_root: Path
) -> None:
    record = {
        "passed": True,
        "scope": "final",
        "final_result": "passed",
        "suites": _empty_suites(),
        "tree_before": "tree",
        "tree_after": "tree",
        "selection_base": "base",
        "test_group": family,
        "selection_mode": "reach",
    }
    assert (
        verify._find_reusable([record], "tree", "base", family, "full", root=repo_root)
        is None
    )
    record["selection_mode"] = "full"
    assert (
        verify._find_reusable([record], "tree", "base", family, "reach", root=repo_root)
        is None
    )
    assert (
        verify._find_reusable(
            [record], "tree", "base", "different", "reach", root=repo_root
        )
        is None
    )
    assert (
        verify._find_reusable(
            [record], "tree", "unresolved", family, "reach", root=repo_root
        )
        is None
    )


def test_the_merge_run_selects_by_reach_and_reuses_a_selected_pass(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    cheap_tree: None,
) -> None:
    """Delivery uses the actual target and reach selection, then reuses a valid
    passing record without executing its checks again."""
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    requests: list[dict[str, Any]] = []

    def decide(slug: str, **kwargs: Any) -> tuple[affected.Decision, str]:
        requests.append(kwargs)
        group = "application"
        return affected.Decision((), "stubbed", test_group=group), "target"

    def checks(root: Path, slug: str, **kwargs: Any) -> verify.Report:
        return verify.Report(
            [],
            "head",
            "now",
            [],
            tree_before=kwargs["tree_before"],
            tree_after=kwargs["tree_before"],
            selection_base=kwargs["selection_base"],
            test_group=kwargs["decision"].test_group,
            selection_mode=kwargs["selection_mode"],
            scope=kwargs.get("scope", "static"),
            final_result="passed" if kwargs.get("scope") == "final" else None,
            suites=_empty_suites(),
        )

    with (
        mock.patch.object(affected, "decide", side_effect=decide),
        mock.patch.object(verify, "run_all", side_effect=checks) as run_all,
    ):
        first = verify.run_for_merge(ws, "target")
        again = verify.run_for_merge(ws, "target")

    [call] = run_all.call_args_list
    assert call.kwargs["selection_mode"] == "reach"
    assert call.kwargs["target"] == "target"
    assert {request["target"] for request in requests} == {"target"}
    [entry] = _verification_runs(tmp_path)
    assert (entry["selection_mode"], entry["test_group"]) == ("reach", "application")
    assert first.seq == entry["seq"]
    assert again.reused_from == entry["seq"]


def test_the_merge_run_does_not_reuse_a_pass_after_a_later_check_failed_a_case(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    cheap_tree: None,
) -> None:
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    late = "backend/tests/test_late.py::test_case"

    def checks(root: Path, slug: str, **kwargs: Any) -> verify.Report:
        return verify.Report(
            [],
            "head",
            "now",
            [],
            tree_before=kwargs["tree_before"],
            tree_after=kwargs["tree_before"],
            selection_base=kwargs["selection_base"],
            test_group=kwargs["decision"].test_group,
            selection_mode=kwargs["selection_mode"],
            scope="final",
            final_result="passed",
            suites=_empty_suites(),
        )

    decision = affected.Decision((), "stubbed", test_group="application")
    with (
        mock.patch.object(affected, "decide", return_value=(decision, "target")),
        mock.patch.object(verify, "run_all", side_effect=checks) as run_all,
    ):
        verify.run_for_merge(ws, "target")
        failed = checks(
            ws.root,
            ws.slug,
            tree_before="tree",
            selection_base="target",
            decision=decision,
            selection_mode="reach",
        )
        failed.final_result = "failed"
        failed.suites["unit"]["cases"] = {late: {"outcome": "failed"}}
        verify._record(ws, failed)
        verify.run_for_merge(ws, "target")
    assert run_all.call_count == 2, "the pass before the failure settled nothing"


def test_an_inert_edit_keeps_the_identity_and_the_result_reusable(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plan, a note, or another feature's record edited after a passing run
    leaves the tested tree as it was, so the next request reuses the result;
    a name Git would read as a pattern is still one literal path."""
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    write_fixture_test_map(tmp_path, batch_features=3, evening_hour=23)
    (tmp_path / ".gitignore").write_text(".adlc/local/\n.adlc-locks/\n", encoding="utf-8")
    for relative in (
        "docs/x.md",
        "docs/a [b]*.md",
        "docs/features/other/adlc.yml",
        "backend/main.py",
    ):
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=tmp_path, check=True)
    monkeypatch.setattr(
        affected,
        "decide",
        lambda slug, **kwargs: (affected.Decision((), "stubbed"), "base"),
    )

    def checks(root: Path, slug: str, **kwargs: Any) -> verify.Report:
        return verify.Report(
            [],
            "head",
            "now",
            verify.relevant_dirty(root, slug),
            tree_before=kwargs["tree_before"],
            tree_after=affected.tree_hash(root, slug),
            selection_base=kwargs["selection_base"],
            test_group="application",
            selection_mode=kwargs["selection_mode"],
            scope=kwargs.get("scope", "static"),
            final_result="passed" if kwargs.get("scope") == "final" else None,
            suites=_empty_suites(),
        )

    monkeypatch.setattr(verify, "run_all", checks)
    first = verify.run_with_wait(ws, full=True)
    for inert in ("docs/x.md", "docs/a [b]*.md", "docs/features/other/adlc.yml"):
        (tmp_path / inert).write_text("edited\n", encoding="utf-8")
    (tmp_path / "docs" / "new-note.md").write_text("new\n", encoding="utf-8")
    reused = verify.run_with_wait(ws, full=True)
    (tmp_path / "backend" / "main.py").write_text("edited\n", encoding="utf-8")
    executed = verify.run_with_wait(ws, full=True)

    assert first.one_tree and first.reused_from is None
    assert reused.reused_from == first.seq
    assert reused.dirty == []
    assert executed.reused_from is None
    assert executed.tree_after != first.tree_after
    assert executed.dirty == ["backend/main.py"]


# --- per-run evidence (cycle 2, ph5) -------------------------------------------------


def test_static_verification_starts_no_prediction_collection_tests_or_test_wait(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    cheap_tree: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A static run asks the selector for no prediction, which is a paid model
    call, and its record is never final evidence."""
    ws = _verify_workspace(tmp_path, git_template, clone_repository)

    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("ordinary verification started final test work")

    predicts: list[object] = []
    stubbed_decide = affected.decide

    def decide(slug: str, **kwargs: Any) -> tuple[affected.Decision, str]:
        predicts.append(kwargs.get("predict"))
        return stubbed_decide(slug, **kwargs)

    monkeypatch.setattr(verify, "run_selected_cases", forbidden)
    monkeypatch.setattr(regression, "_test_server_problem", forbidden)
    monkeypatch.setattr(verify, "_open_wait", forbidden)
    monkeypatch.setattr(affected, "decide", decide)
    command = _script(tmp_path, "static", "print('ok')")
    _write_checks_config(tmp_path, [{"name": "lint", "command": list(command)}])
    first = verify.run_with_wait(ws)
    second = verify.run_with_wait(ws)
    assert predicts and all(predict is False for predict in predicts)
    assert first.passed and second.passed
    assert first.scope == second.scope == "static"
    assert first.final_result is second.final_result is None
    assert second.reused_from is None
    assert _rows(state.load(tmp_path, "demo"), "system-wait") == []
    assert (
        verify._find_reusable(
            _verification_runs(tmp_path),
            first.tree_after,
            "base",
            "application",
            "reach",
        )
        is None
    )
    reusable = _delivery_run(1, True)
    assert verify._find_reusable([reusable], "t", "base", "mixed", "full") is not None
    static = {**reusable, "scope": "static"}
    assert verify._find_reusable([static], "t", "base", "mixed", "full") is None


# --- the owned timeline before the records check ---------------------------------


def _records_probe(seen: list[str]) -> Callable[..., verify.Check]:
    """A `run_check` whose `records` check saves what the real validator would
    report at call time, so a test reads what that check saw."""

    def probe(
        name: str, command: tuple[str, ...], cwd: Path, **kwargs: Any
    ) -> verify.Check:
        problems = control.validate_all(cwd)
        seen.extend(problems)
        return verify.Check(
            name=name, command=" ".join(command), returncode=int(bool(problems))
        )

    return probe


@pytest.mark.parametrize("shape", ["no-marker", "symlink"])
def test_an_unowned_timeline_stays_and_the_records_check_still_fails(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    cheap_tree: None,
    shape: str,
) -> None:
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    path = tmp_path / "docs" / "features" / "demo" / "timeline.md"
    path.unlink()
    if shape == "no-marker":
        path.write_text("mine\n", encoding="utf-8")
    else:
        (tmp_path / "elsewhere.md").write_text("mine\n", encoding="utf-8")
        path.symlink_to(tmp_path / "elsewhere.md")
    seen: list[str] = []
    with (
        mock.patch.object(verify, "run_check", _records_probe(seen)),
        pytest.raises(StateError),
    ):
        verify.run_with_wait(ws)
    assert path.is_symlink() == (shape == "symlink")
    assert path.read_text(encoding="utf-8") == "mine\n"
    assert seen == []
    assert not workspace.verification_path(tmp_path, ws.slug).exists()
    assert not ws.path.with_name("verification.yml").exists()


@pytest.mark.parametrize("cause", ["invalid-risk", "missing-plan"])
def test_an_invalid_record_leaves_its_timeline_and_the_records_check_fails(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    cheap_tree: None,
    cause: str,
) -> None:
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    directory = tmp_path / "docs" / "features" / "demo"
    timeline = directory / "timeline.md"
    timeline.write_text(
        timeline.read_text(encoding="utf-8") + "hand edit\n", encoding="utf-8"
    )
    record = directory / "adlc.yml"
    if cause == "invalid-risk":
        record.write_text(
            record.read_text(encoding="utf-8").replace("risk: low", "risk: bogus"),
            encoding="utf-8",
        )
    else:
        ws.state["documents"]["plan"] = "docs/features/demo/plan.md"
        record.write_text(state.dumps(ws.state), encoding="utf-8")
    before = (record.read_bytes(), timeline.read_bytes())
    seen: list[str] = []
    with (
        mock.patch.object(verify, "run_check", _records_probe(seen)),
        pytest.raises(StateError),
    ):
        verify.run_with_wait(ws)
    assert (record.read_bytes(), timeline.read_bytes()) == before
    assert seen
    (run,) = _verification_runs(tmp_path)
    assert run["passed"] is False
    (check,) = run["checks"]
    assert check["name"] == "records"
    assert check["returncode"] == 1


@pytest.mark.parametrize("delivery", [False, True])
def test_queue_expiry_records_numbered_no_start_evidence_for_full_and_delivery(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    cheap_tree: None,
    monkeypatch: pytest.MonkeyPatch,
    delivery: bool,
) -> None:
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    module = "backend/tests/test_wait.py"
    decision = affected.Decision(
        (),
        "bounded",
        (module,),
        unit_narrowed=True,
        integration_narrowed=True,
        baseline="base",
    )
    monkeypatch.setattr(affected, "decide", lambda *a, **k: (decision, "base"))
    monkeypatch.setattr(
        verify,
        "run_selected_cases",
        lambda *a, **k: pytest.fail("expired command started tests"),
    )
    if delivery:
        ws.state["execution"] = []
        state.save(ws)

    @contextlib.contextmanager
    def held(command, slug, *, on_wait=None, **kwargs):
        if on_wait:
            on_wait(True)
            assert (
                _rows(state.load(tmp_path, "demo"), "system-wait")[-1]["ended"] is None
            )
            on_wait(False)
        raise heavy_run.AcquisitionExpired(heavy_run.Waited(4500, "healthy blocker"))
        yield

    monkeypatch.setattr(heavy_run, "held", held)
    report = (
        verify.run_for_merge(ws, "target")
        if delivery
        else verify.run_with_wait(ws, full=True)
    )
    assert not report.passed and report.final_result == "incomplete"
    [entry] = _verification_runs(tmp_path)
    assert entry["seq"] == report.seq
    assert entry["waited_seconds"] == 4500
    assert module in entry["selected_modules"]["unit"]
    waits = _rows(state.load(tmp_path, "demo"), "system-wait")
    assert [r["reason"] for r in waits] == ([] if delivery else ["queue"])
    assert all(r["ended"] is not None for r in waits)


# --- stage-derived record-only verification -------------------------------------


def _verify_in_stage(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    stage: str | None,
    *,
    uncommitted: list[str] | None = None,
    full: bool = False,
) -> tuple[verify.Report, dict[str, Any]]:
    """`run_with_wait` in a run of `stage` (no run when `None`), with the
    checks themselves replaced: the report and the keywords `run_all` got."""
    ws = _verify_workspace(
        tmp_path, git_template, clone_repository, run_open=stage is not None
    )
    write_fixture_test_map(
        tmp_path,
        config_overrides={
            "checks": {
                "commands": [
                    {
                        "name": "lint",
                        "command": ["true"],
                        "paths": ["backend/", "frontend/"],
                    }
                ]
            }
        },
    )
    if stage is not None:
        ws.state["execution"][-1]["stage"] = stage
        state.save(ws)
    seen: dict[str, Any] = {}

    def fake_run_all(*args: Any, **kwargs: Any) -> verify.Report:
        seen.update(kwargs)
        return _report(checks=[verify.Check(name="records", command="./adlc validate")])

    monkeypatch.setattr(verify, "run_all", fake_run_all)
    monkeypatch.setattr(verify, "uncommitted", lambda root, slug: uncommitted or [])
    return verify.run_with_wait(ws, full=full), seen


@pytest.mark.parametrize(
    ("stage", "path"),
    [("plan", "backend/x.py"), ("resolve", "frontend/src/App.vue")],
)
def test_document_stage_with_an_application_path_runs_every_check(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    cheap_tree: None,
    stage: str,
    path: str,
) -> None:
    _, seen = _verify_in_stage(
        tmp_path,
        git_template,
        clone_repository,
        monkeypatch,
        stage,
        uncommitted=["docs/note.md", path],
    )
    assert seen["records_only"] is False


def test_ad_605_resolve_decision_follows_the_configured_check_paths(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 6, 7 (AD-605): AD-582 resolve passes changed code,
    verification called them document-only, and Ruff was skipped on a pass.
    A resolve pass that holds an uncommitted path under a configured check
    path runs every check; one that holds only documents stays records-only
    (control)."""
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    write_fixture_test_map(
        tmp_path,
        config_overrides={
            "checks": {
                "commands": [
                    {
                        "name": "ruff",
                        "command": ["true"],
                        "paths": ["src/", "tests/", "scripts/", "pyproject.toml"],
                    }
                ]
            }
        },
    )
    ws.state["execution"][-1]["stage"] = "resolve"
    state.save(ws)
    changed: list[str] = []
    monkeypatch.setattr(verify, "uncommitted", lambda root, slug: changed)

    changed[:] = ["docs/features/demo/spec.md", "README.md"]
    assert verify._records_only(ws)[0] is True
    for source in ("src/adlc/x.py", "tests/test_x.py", "pyproject.toml"):
        changed[:] = ["README.md", source]
        assert verify._records_only(ws)[0] is False, source


def test_verification_without_an_open_run_runs_every_check(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    cheap_tree: None,
) -> None:
    _, seen = _verify_in_stage(
        tmp_path, git_template, clone_repository, monkeypatch, None
    )
    assert seen["records_only"] is False


@pytest.mark.parametrize(
    "stage", ["implement", "code-review", "code-security-review", "close"]
)
def test_code_stage_verification_runs_every_check(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    cheap_tree: None,
    stage: str,
) -> None:
    _, seen = _verify_in_stage(
        tmp_path, git_template, clone_repository, monkeypatch, stage
    )
    assert seen["records_only"] is False


def test_full_verification_ignores_the_stage(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    cheap_tree: None,
) -> None:
    _, seen = _verify_in_stage(
        tmp_path, git_template, clone_repository, monkeypatch, "plan", full=True
    )
    assert seen["records_only"] is False


@pytest.mark.parametrize("cause", ["report-edit", "invalid-record"])
def test_verification_failure_bookkeeping_preserves_an_edit_found_during_checks(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    cheap_tree: None,
    cause: str,
) -> None:
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    path = ws.path.with_name("timeline.md")
    original_record = ws.path.read_bytes()
    original_timeline = path.read_bytes()
    edited = original_timeline + b"edit made during checks\n"
    invalid_record = original_record.replace(b"risk: low", b"risk: bogus")

    def edit_during_check(
        name: str, command: tuple[str, ...], cwd: Path, **kwargs: Any
    ) -> verify.Check:
        if cause == "report-edit":
            path.write_bytes(edited)
        else:
            ws.path.write_bytes(invalid_record)
        return verify.Check(name=name, command=" ".join(command), returncode=1)

    with (
        mock.patch.object(verify, "run_check", edit_during_check),
        pytest.raises(StateError),
    ):
        verify.run_with_wait(ws)
    assert path.read_bytes() == (
        edited if cause == "report-edit" else original_timeline
    )
    assert ws.path.read_bytes() == (
        original_record if cause == "report-edit" else invalid_record
    )
    (run,) = _verification_runs(tmp_path)
    assert run["passed"] is False
    (check,) = run["checks"]
    assert check["name"] == "records"
    assert check["returncode"] == 1


# --- the base proof of a failed case ---------------------------------------------

PROVED_BASE = "b" * 40
PROVED_NODE = "backend/tests/test_proved.py::test_case"


def _proof_phase(outcome: str = "passed", **report: Any) -> dict[str, Any]:
    return {"outcome": outcome, "xfail": False, "seconds": 0, **report}


def _proof_report(
    message: str, file: str | None = "backend/tests/test_proved.py", line: int = 3
) -> dict[str, Any]:
    return {
        "message": message,
        "truncated": False,
        "locations": [{"label": "crash", "file": file, "line": line}] if file else [],
    }


def _proved_failure(
    phase: str = "call", message: str | None = "assert 1 == 2", **report: Any
) -> dict[str, Any]:
    """A case whose `phase` failed, with a failure report unless `message` is
    `None`; later message lines vary as a temporary path does."""
    failed = _proof_phase(
        "failed",
        **(
            {"failure": _proof_report(message + "\n/tmp/pytest-418/x", **report)}
            if message is not None
            else {}
        ),
    )
    phases = {
        "setup": _proof_phase(),
        "call": _proof_phase(),
        "teardown": _proof_phase(),
    }
    phases[phase] = failed
    if phase == "setup":
        del phases["call"]
    return {
        "outcome": "failed" if phase == "call" else "error",
        "phases": phases,
        "retained": False,
    }


def _with_teardown_error(case: dict[str, Any]) -> dict[str, Any]:
    """`case` with an added teardown failure, as a broken fixture adds one
    after the unchanged call failure."""
    teardown = _proof_phase(
        "failed", failure=_proof_report("RuntimeError: teardown", line=9)
    )
    return {
        **case,
        "outcome": "error",
        "phases": {**case["phases"], "teardown": teardown},
    }


def _unmoved(commit: str, file: str, line: int) -> int | None:
    """The line map of a tested tree that holds every base line unmoved."""
    return line


def _proof_entry(
    case: dict[str, Any] | None,
    *,
    commit: str = PROVED_BASE,
    unfinished: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "seq": 4,
        "scope": "base",
        "commit": commit,
        "result": "failed",
        "suites": {
            "unit": {
                "cases": {PROVED_NODE: case} if case is not None else {},
                "unfinished": list(unfinished),
            }
        },
    }


def test_review_requires_complete_proof_for_every_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AD-717: reviewers repeatedly flagged a failure already proven on the base branch."""
    ws = state.create(tmp_path, "demo", "2026-08-27T12:00:00Z")
    monkeypatch.setattr(verify, "_current_base", lambda *_: (PROVED_BASE, ""))
    monkeypatch.setattr(verify, "tested_lines", lambda *_: _unmoved)
    base = _proof_entry(_proved_failure())
    run = {
        **_proof_entry(_proved_failure()), "seq": 5, "scope": "debug",
        "stage": "code-review", "feature_reader_modules": [],
        "required_selection_complete": True,
    }
    runs = [base, run]
    assert verify.review_base_proofs(ws, runs, run)
    assert not verify.review_base_proofs(ws, runs, {**run, "required_selection_complete": False})
    interrupted = {**run["suites"]["unit"], "execution": "incomplete"}
    assert not verify.review_base_proofs(ws, runs, {**run, "suites": {"unit": interrupted}})
    failed_check = {"name": "browser-e2e", "returncode": 1}
    assert not verify.review_base_proofs(ws, runs, {**run, "checks": [failed_check]})
    run["stage"] = "code-security-review"
    run["suites"]["unit"]["cases"]["second"] = _proved_failure("setup")
    assert not verify.review_base_proofs(ws, runs, run)
    base["suites"]["unit"]["cases"]["second"] = _proved_failure("setup")
    assert verify.review_base_proofs(ws, runs, run)


def _proof_kind(
    runs: list[dict[str, Any]], current: dict[str, Any]
) -> tuple[str, str | None]:
    from adlc import workspace

    runs = workspace.parse_verification(verify._records_text(runs))["runs"]
    proof = verify.base_proof(runs, "unit", PROVED_NODE, PROVED_BASE, root=REPO_ROOT)
    verdict = verify.proof_verdict(current, proof, _unmoved)
    return verdict.kind, verdict.side


@pytest.mark.parametrize(
    "current",
    [
        _proved_failure(message="assert 1 == 3"),
        _proved_failure("setup", message="RuntimeError: fixture"),
        _proved_failure(file="backend/tests/conftest.py"),
        _proved_failure(line=7),
        _with_teardown_error(_proved_failure()),
    ],
    ids=[
        "another-first-line",
        "setup-replaces-call",
        "another-file",
        "another-line-same-message",
        "added-teardown-error",
    ],
)
def test_a_different_failure_of_a_proved_node_differs(
    current: dict[str, Any],
) -> None:
    runs = [_proof_entry(_proved_failure())]

    assert _proof_kind(runs, current) == ("differs", None)


def test_a_different_message_keeps_its_signature_beside_a_temporary_directory() -> None:
    base = "CalledProcessError: /tmp/pytest-of-u/pytest-1050/work failed"
    now = "CalledProcessError: /tmp/pytest-of-u/pytest-1051/work timed out"

    assert verify.failure_signature(
        _proved_failure(message=base)
    ) != verify.failure_signature(_proved_failure(message=now))


def test_the_counter_of_a_truncated_test_directory_name_does_not_separate_two_runs() -> (
    None
):
    base = "FileNotFoundError: /tmp/pytest-of-u/pytest-1/test_unproved_termination_refu5/staging_manage.sh"
    now = "FileNotFoundError: /tmp/pytest-of-u/pytest-1/test_unproved_termination_refu0/staging_manage.sh"
    other = "FileNotFoundError: /tmp/pytest-of-u/pytest-1/test_unproved_termination_refu0/deploy.sh"

    assert verify.failure_signature(
        _proved_failure(message=base)
    ) == verify.failure_signature(_proved_failure(message=now))
    assert verify.failure_signature(
        _proved_failure(message=base)
    ) != verify.failure_signature(_proved_failure(message=other))


def test_a_generated_request_id_does_not_separate_two_runs() -> None:
    """Each request gets a new random id, and an error body in an assertion
    message holds it; another message beside the id still differs."""
    base = 'AssertionError: [\'403: {"retryable":false},"request_id":"req_2bbc5eb2dfbbfbe97d21018f"}\']'
    now = 'AssertionError: [\'403: {"retryable":false},"request_id":"req_b12b34c5a302c7fd459873b4"}\']'
    other = 'AssertionError: [\'404: {"retryable":false},"request_id":"req_b12b34c5a302c7fd459873b4"}\']'

    assert verify.failure_signature(
        _proved_failure(message=base)
    ) == verify.failure_signature(_proved_failure(message=now))
    assert verify.failure_signature(
        _proved_failure(message=base)
    ) != verify.failure_signature(_proved_failure(message=other))


_COMMIT_MESSAGE = (
    "AssertionError: assert 'stale' in 'regenerated timeline.md\\n"
    "[demo {commit}] scope(demo): done\\n 2 files changed\\n"
    "[INFO] Restored changes from /var/cache/pre-commit/{patch}.\\n'"
)


def _commit_failure(
    commit: str, patch: str = "patch1794539960-11070"
) -> dict[str, Any]:
    return _proved_failure(message=_COMMIT_MESSAGE.format(commit=commit, patch=patch))


def test_a_longer_run_of_hook_padding_from_a_cut_message_does_not_separate_two_runs() -> (
    None
):
    """Pytest cuts a long message to a fixed length, so a shorter patch name
    leaves one more dot of the hook's padding visible."""
    base = _proved_failure(message="assert x in 'a 3 de...Skipped\\n'")
    now = _proved_failure(message="assert x in 'a 3 de....Skipped\\n'")
    other = _proved_failure(message="assert x in 'a 3 de....Passed\\n'")

    assert verify.failure_signature(base) == verify.failure_signature(now)
    assert verify.failure_signature(base) != verify.failure_signature(other)


def test_a_different_run_of_dots_in_a_compared_value_still_separates_two_failures() -> (
    None
):
    base = _proved_failure(message="assert response == 'ok': actual='...'")
    now = _proved_failure(message="assert response == 'ok': actual='....'")

    assert _proof_kind([_proof_entry(base)], now) == ("differs", None)


def test_a_different_word_still_separates_two_runs_beside_a_hash_and_a_patch_name() -> (
    None
):
    base = _commit_failure("7f9f158", "patch1794539960-11070")
    other = _proved_failure(
        message=_COMMIT_MESSAGE.format(
            commit="bae8de4", patch="patch1794543472-95756"
        ).replace("done", "failed")
    )

    assert verify.failure_signature(base) != verify.failure_signature(other)


@pytest.mark.parametrize("reduced", [False, True])
def test_a_base_location_is_compared_at_its_line_in_the_tested_tree(
    reduced: bool,
) -> None:
    """An edit above an unchanged failure moves its line, and the map moves
    the base line with it; a line that the change edited matches nothing."""
    rows = [_proof_entry(_proved_failure())]
    if reduced:
        from adlc import workspace

        rows = workspace.parse_verification(verify._records_text(rows))["runs"]
    proof = verify.base_proof(
        rows,
        "unit",
        PROVED_NODE,
        PROVED_BASE,
        root=REPO_ROOT,
    )
    moved: list[tuple[str, str, int]] = []

    def two_lines_down(commit: str, file: str, line: int) -> int | None:
        moved.append((commit, file, line))
        return line + 2

    current = _proved_failure(line=5)
    assert verify.proof_verdict(current, proof, two_lines_down).kind == "matches"
    assert moved == [(PROVED_BASE, PROVED_MODULE, 3)]
    assert verify.proof_verdict(current, proof, _unmoved).kind == "differs"
    edited = verify.proof_verdict(current, proof, lambda commit, file, line: None)
    assert edited.kind == "differs"


def test_a_bare_exception_line_is_compared_with_the_line_after_it() -> None:
    """An assertion with an empty message starts its report with a bare
    `AssertionError:`; the explanation after it separates two failures of one
    assertion line."""
    bare = "AssertionError: \nassert 2 == 0"
    runs = [_proof_entry(_proved_failure(message=bare))]

    assert _proof_kind(runs, _proved_failure(message=bare)) == ("matches", None)
    changed = _proved_failure(message="AssertionError: \nassert 1 == 0")
    assert _proof_kind(runs, changed) == ("differs", None)


def test_the_tested_lines_follow_the_diff_from_the_base_commit(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> None:
    clone_repository(git_template, tmp_path)
    module, other = tmp_path / "test_moved.py", tmp_path / "test_other.py"
    module.write_text("".join(f"l{n}\n" for n in range(1, 7)), encoding="utf-8")
    other.write_text("a\nb\n", encoding="utf-8")

    def git(*arguments: str) -> str:
        return subprocess.run(
            ["git", *arguments],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("add", "-A")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    # Two lines above l1, an edit of l3, a removal of l5, and a line after l6.
    module.write_text("n1\nn2\nl1\nl2\nL3\nl4\nl6\nadded\n", encoding="utf-8")
    git("add", "-A")
    tree = git("write-tree")

    moved = verify.tested_lines(tmp_path, tree)

    assert [moved(base, "test_moved.py", line) for line in range(1, 7)] == [
        3,
        4,
        None,
        6,
        None,
        7,
    ]
    assert moved(base, "test_other.py", 2) == 2
    assert verify.tested_lines(tmp_path, "unknown")(base, "test_other.py", 2) is None


def test_a_missing_failure_report_is_indeterminate_and_names_the_missing_side() -> None:
    """No comparison is made without both reports, and the verdict names the
    side whose report is missing."""
    missing_base = [_proof_entry(_proved_failure(message=None))]
    assert _proof_kind(missing_base, _proved_failure()) == ("indeterminate", "base")
    assert _proof_kind(missing_base, _proved_failure(message=None)) == (
        "indeterminate",
        "base",
    )

    proved = [_proof_entry(_proved_failure())]
    empty = _proved_failure()
    empty["phases"]["call"]["failure"]["message"] = "  \n"
    for current in (_proved_failure(message=None), empty):
        assert _proof_kind(proved, current) == ("indeterminate", "current")


def test_a_base_pass_proves_the_failure_is_the_changes_own() -> None:
    runs = [_proof_entry({"outcome": "passed", "phases": {}, "retained": False})]

    assert _proof_kind(runs, _proved_failure()) == ("passed-at-base", None)


@pytest.mark.parametrize(
    "entry",
    [
        _proof_entry({"outcome": "skipped", "phases": {}, "retained": False}),
        _proof_entry({"outcome": "xfailed", "phases": {}, "retained": False}),
        _proof_entry({"outcome": "deselected", "phases": {}, "retained": False}),
        _proof_entry(None),
        _proof_entry(None, unfinished=(PROVED_NODE,)),
    ],
    ids=["skipped", "expected-failure", "deselected", "uncollected", "unfinished"],
)
def test_no_failure_at_the_base_proves_nothing(entry: dict[str, Any]) -> None:
    assert _proof_kind([entry], _proved_failure()) == ("no-proof", None)


def test_a_proof_of_another_base_commit_is_stale_and_accepted_for_nothing() -> None:
    runs = [_proof_entry(_proved_failure(), commit="a" * 40)]

    assert _proof_kind(runs, _proved_failure()) == ("stale", None)


# --- the implement finish check -------------------------------------------------

PROVED_MODULE = PROVED_NODE.split("::", 1)[0]
CHECKED_TREE = "c" * 40


def _phase_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    current: dict[str, Any],
    proofs: list[dict[str, Any]],
    **fields: Any,
) -> verify.PhaseTestCheck:
    """The finish check of an implement run (row 2) that closed one phase,
    over the `proofs` and one derived entry whose case is `current`; the
    derivation selects the proved module now, and `fields` changes the
    entry."""
    ws = _workspace(tmp_path, True, git_template, clone_repository)
    ws.state["execution"].append(
        {
            "seq": 3,
            "kind": "phase",
            "started": "2026-08-27T12:01:00Z",
            "ended": "2026-08-27T12:02:00Z",
            "phase": "ph1-repair",
        }
    )
    state.save(ws)
    selection = verify.ChangeSelection(
        "selected",
        affected.Decision((), "fixture", (PROVED_MODULE,)),
        {"unit": [PROVED_MODULE]},
    )
    monkeypatch.setattr(verify, "derive_change_selection", lambda *a: selection)
    monkeypatch.setattr(affected, "tree_hash", lambda root, slug: CHECKED_TREE)
    monkeypatch.setattr(affected, "selection_base", lambda root, **kwargs: PROVED_BASE)
    monkeypatch.setattr(verify, "tested_lines", lambda root, tree: _unmoved)
    derived = {
        "seq": 5,
        "scope": "debug",
        "stage": "implement",
        "phase": "ph1-repair",
        "stage_run": 2,
        "selector": verify.CHANGE_SELECTOR,
        "head": state.head(tmp_path),
        "tree_before": CHECKED_TREE,
        "tree_after": CHECKED_TREE,
        "result": "failed" if current["outcome"] in ("failed", "error") else "passed",
        "selected_modules": {"unit": [PROVED_MODULE], "adlc": []},
        "suites": {
            "unit": {
                "modules": [PROVED_MODULE],
                "ids": [PROVED_NODE],
                "collection": "complete",
                "execution": "complete",
                "pending": [],
                "cases": {PROVED_NODE: current},
            }
        },
        **fields,
    }
    records_path = workspace.verification_path(tmp_path, ws.slug)
    records_path.parent.mkdir(parents=True, exist_ok=True)
    records_path.write_text(
        yaml.safe_dump({"runs": [*proofs, derived]}), encoding="utf-8"
    )
    saved = state.load(tmp_path, "demo")
    run = next(row for row in saved.state["execution"] if row["kind"] == "run")
    return verify.phase_test_problems(saved, run)


@pytest.mark.parametrize(
    ("current", "proofs"),
    [
        (_proved_failure(), []),
        (_proved_failure(), [_proof_entry(_proved_failure(), commit="a" * 40)]),
        (_proved_failure(), [_proof_entry(_proved_failure(message=None))]),
        (_proved_failure(message=None), [_proof_entry(_proved_failure())]),
        (_proved_failure(message="assert 1 == 3"), [_proof_entry(_proved_failure())]),
        (
            _proved_failure(),
            [_proof_entry({"outcome": "passed", "phases": {}, "retained": False})],
        ),
    ],
    ids=[
        "no-proof",
        "stale",
        "base-without-report",
        "current-without-report",
        "differs",
        "passed-at-base",
    ],
)
def test_a_failure_without_a_matching_valid_proof_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    current: dict[str, Any],
    proofs: list[dict[str, Any]],
) -> None:
    checked = _phase_check(
        tmp_path, monkeypatch, git_template, clone_repository, current, proofs
    )

    assert checked.problems
    assert checked.accepted == []


@pytest.mark.parametrize(
    "fields",
    [
        {"head": "f" * 40},
        {"tree_after": "d" * 40},
        {"result": "incomplete"},
        {"selected_modules": {"unit": ["backend/tests/test_other.py"]}},
        {
            "suites": {
                "unit": {
                    "ids": [PROVED_NODE, PROVED_MODULE + "::test_other"],
                    "collection": "complete",
                    "execution": "complete",
                    "cases": {PROVED_NODE: _proved_failure()},
                }
            }
        },
        {
            "suites": {
                "unit": {
                    "ids": [],
                    "collection": "incomplete",
                    "execution": "not-started",
                    "cases": {},
                }
            }
        },
        {"keyword": "test_case"},
        {"marker": "slow"},
        {"selector": "named cases"},
    ],
    ids=[
        "other-head",
        "other-tree",
        "incomplete",
        "other-modules",
        "uncompleted-case",
        "uncollected-suite",
        "keyword",
        "marker",
        "named",
    ],
)
def test_a_derived_entry_that_does_not_cover_the_selection_accepts_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    fields: dict[str, Any],
) -> None:
    """A proof that would match the failure accepts nothing while the entry
    does not cover the current selection."""
    checked = _phase_check(
        tmp_path,
        monkeypatch,
        git_template,
        clone_repository,
        _proved_failure(),
        [_proof_entry(_proved_failure())],
        **fields,
    )

    assert checked.problems
    assert checked.accepted == []


def test_old_case_bearing_final_record_requires_current_environment_proof() -> None:
    """A passed final record that holds case outcomes is not reused by the
    early path, which has no current environment proof; every other condition
    of the record matches the request."""
    entry = _delivery_run(1, True)
    node = "backend/tests/test_cases.py::test_case"
    entry["suites"]["unit"].update(ids=[node], cases={node: {"outcome": "passed"}})
    assert verify._find_reusable([entry], "t", "base", "mixed", "full") is None


@pytest.mark.parametrize("omission", ["uncollected", "unfinished", "completed"])
def test_current_reader_obligation_rejects_a_historical_optional_pass(
    tmp_path: Path, omission: str
) -> None:
    _write_delivery_settings(tmp_path)
    suites = _empty_suites()
    module = "backend/tests/test_reader.py"
    node = module + "::test_content"
    value = suites["unit"]
    value["modules"] = [module]
    if omission == "uncollected":
        value.update(uncollected={module: "optional"}, omitted_modules=[module])
    else:
        value["ids"] = [node]
        if omission == "unfinished":
            value.update(
                omitted=[node],
                started={node: 1},
                unfinished=[node],
                stopped="delivery test deadline reached during tests",
            )
        else:
            value.update(
                cases={node: {"outcome": "passed"}},
                required_ids=[node],
                required_subjects=[module],
            )
    run = {
        "suites": suites,
        "test_group": "application",
    }
    decision = affected.Decision(
        (), "current bound", baseline="base", qualified_readers=(module,)
    )
    with mock.patch.object(verify, "_request", side_effect=AssertionError):
        assert verify.has_delivery_policy(
            run, tmp_path, decision=decision, slug="demo", target="target"
        ) is (omission == "completed")


@pytest.mark.parametrize(
    ("change", "valid"),
    [
        ("unrelated-test", True),
        ("other-body", True),
        ("same-body", False),
        ("fixture", False),
        ("runner", False),
        ("dependency", False),
        ("configuration", False),
        ("selection-owner", False),
        ("unknown-source", False),
    ],
)
def test_base_proof_reuse_checks_historical_inputs(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    change: str,
    valid: bool,
) -> None:
    clone_repository(git_template, tmp_path)
    write_fixture_test_map(tmp_path)

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout.strip()

    module = tmp_path / PROVED_NODE.split("::")[0]
    module.parent.mkdir(parents=True, exist_ok=True)
    source = "def test_case():\n    x = 1\n    assert x == 2\n\ndef test_other():\n    pass\n"
    module.write_text(source)
    git("add", "-A")
    git("commit", "-qm", "proof")
    original = git("rev-parse", "HEAD")
    paths = {
        "unrelated-test": "backend/tests/test_unrelated.py",
        "fixture": "backend/tests/conftest.py",
        "runner": "src/adlc/resources/pytest_plugin/adlc_pytest_plugin.py",
        "dependency": "requirements.txt",
        "configuration": "backend/pyproject.toml",
        "selection-owner": "src/adlc/reach.py",
        "unknown-source": "backend/unmapped.py",
    }
    if change in ("other-body", "same-body"):
        module.write_text(
            source.replace("    pass", "    assert True")
            if change == "other-body"
            else source.replace("x = 1", "x = 2")
        )
    else:
        changed = tmp_path / paths[change]
        changed.parent.mkdir(parents=True, exist_ok=True)
        changed.write_text(
            "def test_unrelated():\n    pass\n"
            if change == "unrelated-test"
            else "# changed\n"
        )
    git("add", "-A")
    git("commit", "-qm", "main moved")
    current_base = git("rev-parse", "HEAD")
    # A feature edit to the failed body must not contaminate historical analysis.
    module.write_text(source.replace("assert x == 2", "assert x == 3"))
    runs = [_proof_entry(_proved_failure(), commit=original)]
    proof = verify.base_proof(runs, "unit", PROVED_NODE, current_base, root=tmp_path)
    assert proof is not None and proof.valid is valid, proof
    assert proof.commit == original
    if not valid:
        assert proof.reason
    else:
        current = _proved_failure()
        current_proof = verify.base_proof(
            [_proof_entry(_proved_failure(), commit=current_base)],
            "unit",
            PROVED_NODE,
            current_base,
            root=tmp_path,
        )
        git("add", "-A")
        moved = verify.tested_lines(tmp_path, git("write-tree"))
        assert verify.proof_verdict(current, proof, moved) == verify.proof_verdict(
            current, current_proof, moved
        )
        assert verify.proof_verdict(current, proof, moved).kind == "differs"
    assert not verify.base_proof(
        runs, "unit", PROVED_NODE, "unknown", root=tmp_path
    ).valid
    unavailable = [_proof_entry(_proved_failure(), commit="f" * 40)]
    assert not verify.base_proof(
        unavailable, "unit", PROVED_NODE, current_base, root=tmp_path
    ).valid


def test_unreadable_historical_application_sources_cannot_authorize_proof(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> None:
    clone_repository(git_template, tmp_path)
    write_fixture_test_map(tmp_path)

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout.strip()

    module = tmp_path / PROVED_MODULE
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text("def test_case():\n    assert False\n")
    module.with_name("unreadable.py").write_text("def broken(\n")
    git("add", "-A")
    git("commit", "-qm", "proof with an unreadable reader-analysis input")
    commit = git("rev-parse", "HEAD")
    module.with_name("test_other.py").write_text("def test_other():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "unrelated main change")
    proof = verify.base_proof(
        [_proof_entry(_proved_failure(), commit=commit)],
        "unit",
        PROVED_NODE,
        git("rev-parse", "HEAD"),
        root=tmp_path,
    )
    assert proof is not None and not proof.valid


@pytest.mark.parametrize("outcome", ["passed", "different"])
def test_the_newest_base_result_blocks_an_older_matching_failure(outcome: str) -> None:
    older = _proof_entry(_proved_failure())
    newer = _proof_entry(_proved_failure(message="a new failure"))
    newer["seq"] = 5
    if outcome == "passed":
        newer["suites"]["unit"]["cases"][PROVED_NODE] = {"outcome": "passed"}
    assert _proof_kind([older, newer], _proved_failure())[0] == (
        "passed-at-base" if outcome == "passed" else "differs"
    )


def test_feature_reader_topology_cannot_hide_a_historical_input_change(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> None:
    clone_repository(git_template, tmp_path)
    write_fixture_test_map(tmp_path)

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout.strip()

    module = "tests/test_adlc_proved.py"
    path = tmp_path / module
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        'from pathlib import Path\nINPUT = "src/adlc/resources/references/proof-input.sh"\ndef test_case():\n    assert Path(INPUT).read_text() == "expected"\n'
    )
    other = path.with_name("test_adlc_other.py")
    other.write_text("def test_other():\n    pass\n")
    write_fixture_test_map(tmp_path, batch_features=3, evening_hour=23)
    (tmp_path / ".gitignore").write_text(".adlc/local/\n.adlc-locks/\n", encoding="utf-8")
    script = tmp_path / "src/adlc/resources/references/proof-input.sh"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("echo old\n")
    git("add", "-A")
    git("commit", "-qm", "proof")
    original = git("rev-parse", "HEAD")
    script.write_text("echo changed\n")
    git("add", "-A")
    git("commit", "-qm", "main input change")
    base = git("rev-parse", "HEAD")
    path.write_text("def test_case():\n    assert False\n")
    other.write_text(
        'INPUT = "src/adlc/resources/references/proof-input.sh"\ndef test_other():\n    pass\n'
    )
    node = module + "::test_case"
    entry = _proof_entry(None, commit=original)
    entry["suites"] = {"unit": {"cases": {node: _proved_failure()}}}
    proof = verify.base_proof([entry], "unit", node, base, root=tmp_path)
    assert proof is not None and not proof.valid


@pytest.mark.parametrize(
    "change",
    ["e2e-prerequisite", "e2e-live-run"],
)
def test_carried_check_environment_rejects_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    state_box: dict[str, str | None] = {
        "e2e_missing": "linked worktree",
    }
    invoked: list[Any] = []

    def fail_subprocess(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        invoked.append(cmd)
        raise AssertionError(f"unexpected subprocess call: {cmd!r}")

    _write_checks_config(
        tmp_path,
        [
            {
                "name": "browser-e2e",
                "command": ["make", "test-e2e"],
                "scope": "final",
                "requires": {"env": ["E2E_EMAIL"]},
                "redact_output": True,
            }
        ],
    )
    monkeypatch.setattr(verify.subprocess, "run", fail_subprocess)
    monkeypatch.setattr(
        verify,
        "_missing_deferred_prerequisite",
        lambda root, cfg_check: state_box["e2e_missing"],
    )

    frontend_check = verify.Check("frontend-tests", "make test-frontend", returncode=0)
    e2e_check = verify.Check(
        "browser-e2e",
        "make test-e2e",
        returncode=0,
        skipped=None if change == "e2e-live-run" else "linked worktree",
    )

    # `frontend-tests` never carries forward and never invokes `node --version`.
    assert verify._carried_check_environment(tmp_path, frontend_check) is None
    assert not invoked
    saved_e2e = verify._carried_check_environment(tmp_path, e2e_check)
    # An earlier gallery result proves no environment, so it is never carried.
    gallery = verify.Check("browser-visual", "make test-visual", returncode=0)
    assert verify._carried_check_environment(tmp_path, gallery) is None
    if change == "e2e-live-run":
        assert saved_e2e is None
        return
    assert saved_e2e is not None

    state_box["e2e_missing"] = None
    assert verify._carried_check_environment(tmp_path, e2e_check) != saved_e2e


def test_unprofiled_frontend_outcomes_require_current_checks() -> None:
    run = {
        "scope": "final",
        "passed": True,
        "final_result": "passed",
        "suites": _empty_suites(),
        "tree_before": "tree",
        "tree_after": "tree",
        "selection_base": "base",
        "test_group": "application",
        "selection_mode": "full",
        "checks": [{"name": "frontend-tests", "returncode": 0}],
    }
    assert verify._find_reusable([run], "tree", "base", "application", "full") is None


@pytest.mark.parametrize("use_python_yaml", [False, True])
def test_compact_evidence_keeps_independent_values_and_retry_facts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_python_yaml: bool
) -> None:
    import copy

    from adlc import workspace

    if use_python_yaml:
        monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
        monkeypatch.delattr(yaml, "CSafeDumper", raising=False)
    node = "backend/tests/test_a_long_module_name.py::test_case[value]"
    case = {
        "outcome": "flaky",
        "seconds": 1.25,
        "retained": False,
        "origin_run": 1,
        "origin_tree": "tree",
        "phases": {"call": {"outcome": "failed", "duration": 1.25}},
        "attempts": [
            {
                "outcome": "failed",
                "seconds": 1.25,
                "failure": {"message": "first failure"},
            },
            {"outcome": "passed", "seconds": 0.75},
        ],
        "owner": {"issue": "LT-99", "confirmed": True},
    }
    profile = {"plugins": ["pytest_fixture"], "config": {"args": ["-x"]}}
    original = {
        "seq": 1,
        "execution_profiles": {"p1": profile},
        "suites": {"unit": {"ids": [node], "cases": {node: case}}},
    }
    retained = copy.deepcopy(original)
    retained["seq"] = 2
    retained["suites"]["unit"]["cases"][node].update(
        retained=True, validity={"kind": "same-tree"}
    )
    runs = [original, retained, {**copy.deepcopy(retained), "seq": 3}]
    before = copy.deepcopy(runs)
    text = verify._records_text(runs)
    assert runs == before
    expected = copy.deepcopy(runs)
    for run in expected:
        for value in run["suites"]["unit"]["cases"].values():
            value.pop("seconds", None)
            value.pop("validity", None)
    assert yaml.load(text, Loader=yaml.SafeLoader) == {"runs": expected}
    loaded = workspace.parse_verification(text)["runs"]
    assert loaded == expected
    loaded[1]["suites"]["unit"]["cases"][node]["phases"]["call"]["duration"] = 99
    loaded[1]["suites"]["unit"]["ids"].append("new")
    loaded[1]["execution_profiles"]["p1"]["config"]["args"].append("-v")
    assert loaded[0] == expected[0]
    assert loaded[2] == expected[2]
    assert runs == before
    path = tmp_path / "verification.yml"
    path.write_text(yaml.safe_dump({"runs": runs}))
    assert verify._load_records(path) == (runs, None)
    verify._save_records(path, runs)
    assert path.read_text() == text
    assert verify._records_text(workspace.parse_verification(text)["runs"]) == text


def test_evidence_sharing_distinguishes_scalar_types_and_unproved_origins() -> None:
    from adlc import workspace

    runs = [
        {
            "seq": 1,
            "values": [{"x": True}, {"x": 1}, {"x": 1.0}],
            "suites": {
                "unit": {"cases": {"node": {"retained": True, "origin_run": 99}}}
            },
        }
    ]
    loaded = workspace.parse_verification(verify._records_text(runs))["runs"]
    assert [type(value["x"]) for value in loaded[0]["values"]] == [bool, int, float]
    assert loaded == runs
    with pytest.raises(yaml.YAMLError):
        workspace.parse_verification("runs: &runs [*runs]")


def test_unproved_or_malformed_case_fields_survive_the_writer() -> None:
    from adlc import workspace

    runs = [
        {
            "seq": 1,
            "suites": {
                "unit": {
                    "cases": {
                        "node": {"origin_run": [], "outcome": "unknown"},
                        "other": None,
                    }
                },
                "unknown": None,
            },
        },
        {"seq": 2, "suites": None},
    ]
    assert workspace.parse_verification(verify._records_text(runs)) == {"runs": runs}


def test_merge_does_not_introduce_an_original_reuse_field() -> None:
    from adlc import workspace

    runs = [
        {
            "seq": 1,
            "suites": {
                "unit": {
                    "cases": {
                        "node": {
                            "outcome": "passed",
                            "origin_run": 1,
                            "retained": False,
                        }
                    }
                }
            },
        },
        {
            "seq": 2,
            "suites": {
                "unit": {"cases": {"node": {"outcome": "passed", "origin_run": 1}}}
            },
        },
    ]
    text = verify._records_text(runs)
    assert workspace.parse_verification(text) == {"runs": runs}


def test_record_writes_detect_changed_generated_bytes(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> None:
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    report = _report()
    report.suites = {
        "unit": {
            "cases": {
                "backend/tests/test_case.py::test_case": {
                    "outcome": "passed",
                    "seconds": 2.0,
                    "validity": {"reason": "old"},
                    "phases": {"call": {"outcome": "passed", "seconds": 2.0}},
                }
            }
        }
    }
    before_ws = state.load(tmp_path, "demo")
    verify._record(ws, report)
    verify._replace_verification(ws, report)
    path = workspace.verification_path(tmp_path, "demo")
    assert path.read_text() == report.generated_records
    verify.delivery_outputs(before_ws, [], report)
    path.write_text(path.read_text() + "\n")
    with pytest.raises(StateError):
        verify.delivery_outputs(before_ws, [], report)


@pytest.mark.parametrize(
    ("tier", "marker", "expression"),
    [
        (None, None, "not slow"),
        ("ordinary", "smoke", "(smoke) and not slow"),
        ("slow", None, "slow"),
        ("slow", "smoke", "(smoke) and slow"),
        ("fast", None, None),
    ],
)
def test_a_request_tier_selects_or_excludes_the_slow_tier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tier: str | None,
    marker: str | None,
    expression: str | None,
) -> None:
    """A request without a tier excludes the slow tier, `slow` selects it
    alone for the batch run, and an unknown tier starts no pytest."""
    module = "backend/tests/test_ready.py"
    (tmp_path / module).parent.mkdir(parents=True)
    (tmp_path / module).write_text("def test_ready():\n    pass\n")
    request: dict[str, Any] = {
        "suite": "unit",
        "modules": [module],
        "collect": True,
        "events": str(tmp_path / "events.jsonl"),
        "marker": marker,
    }
    if tier is not None:
        request["tier"] = tier
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    built = verify._build_pytest_invocation(tmp_path.resolve(), request, path)
    if expression is None:
        assert built is None
        return
    assert built is not None
    command, _env = built
    markers = [command[at + 1] for at, word in enumerate(command) if word == "-m"]
    # pytest keeps the last `-m`; the first is `python -m pytest`.
    assert markers[-1] == expression


def _prepared_request_fixture(root: Path, git_template: Path, clone_repository):
    clone_repository(git_template, root)
    module = "backend/tests/test_ready.py"
    (root / module).parent.mkdir(parents=True)
    (root / module).write_text("def test_ready():\n    pass\n")
    (root / ".gitignore").write_text(".adlc-locks/\n")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "ready request"], cwd=root, check=True)
    decision = affected.Decision(
        (),
        "fixture",
        (module,),
        unit_narrowed=True,
        integration_narrowed=True,
        baseline=state.head(root),
    )
    return module, decision


@pytest.mark.parametrize(
    "when,mode",
    [
        ("before-preparation", "reach"),
        ("while-waiting", "reach"),
        ("while-waiting", "full"),
    ],
)
def test_a_changed_derived_selection_base_starts_no_work(
    tmp_path: Path,
    git_template: Path,
    clone_repository,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
    mode: str,
) -> None:
    _, decision = _prepared_request_fixture(tmp_path, git_template, clone_repository)
    subprocess.run(["git", "branch", "selection-target"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "commit", "--allow-empty", "-qm", "new target"],
        cwd=tmp_path,
        check=True,
    )
    admitted = []

    def move_target() -> None:
        subprocess.run(
            ["git", "update-ref", "refs/heads/selection-target", "HEAD"],
            cwd=tmp_path,
            check=True,
        )

    @contextlib.contextmanager
    def admission(*args, **kwargs):
        admitted.append(True)
        if when == "while-waiting":
            move_target()
        yield heavy_run.Waited(0, "")

    monkeypatch.setattr(heavy_run, "held", admission)
    if when == "before-preparation":
        move_target()
    with pytest.raises(verify.StalePreparation):
        with verify._prepared_lock(
            tmp_path,
            "fixture",
            "derived request",
            decision,
            [],
            mode,
            budget=heavy_run.AdmissionBudget(),
            retain_from="debug",
            target="selection-target",
        ):
            pytest.fail("a stale derived selection started work")
    assert bool(admitted) == (when == "while-waiting")


@pytest.mark.parametrize("change", ["source", "settings"])
def test_changed_prepared_inputs_start_no_command_after_admission(
    tmp_path: Path,
    git_template: Path,
    clone_repository,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    module, decision = _prepared_request_fixture(
        tmp_path, git_template, clone_repository
    )

    @contextlib.contextmanager
    def admitted(*args, **kwargs):
        if change == "source":
            (tmp_path / module).write_text("def test_ready():\n    assert False\n")
        else:
            monkeypatch.setenv("PYTEST_WORKERS", "17")
        yield heavy_run.Waited(1, "holder")

    monkeypatch.setattr(heavy_run, "held", admitted)
    with pytest.raises(verify.StalePreparation):
        with verify._prepared_lock(
            tmp_path,
            "fixture",
            "ready",
            decision,
            [],
            "reach",
            budget=heavy_run.AdmissionBudget(),
            retain_from="debug",
            cases={"unit": [module]},
        ):
            pytest.fail("stale work started")


def test_a_renamed_machine_keeps_the_prepared_work_at_admission(
    tmp_path: Path,
    git_template: Path,
    clone_repository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 7 (AD-652): macOS renamed the machine during a
    51-minute queue wait, and the run repeated its preparation at the back of
    the queue until its admission wait ended with no test executed."""
    module, decision = _prepared_request_fixture(
        tmp_path, git_template, clone_repository
    )
    monkeypatch.setattr("socket.gethostname", lambda: "MacBookPro")

    @contextlib.contextmanager
    def admitted(*args, **kwargs):
        monkeypatch.setattr("socket.gethostname", lambda: "DI-MacBookPro.local")
        yield heavy_run.Waited(1, "holder")

    monkeypatch.setattr(heavy_run, "held", admitted)
    with verify._prepared_lock(
        tmp_path,
        "fixture",
        "ready",
        decision,
        [],
        "reach",
        budget=heavy_run.AdmissionBudget(),
        retain_from="debug",
        cases={"unit": [module]},
    ) as (waited, _):
        assert waited is not None


def test_reduction_keeps_values_of_aliases_outside_case_mappings():
    from adlc import workspace

    case = {"seconds": 3.0, "validity": {"reason": "old"}, "outcome": "failed"}
    cases = {"node": case}
    suite = {"cases": cases, "failures": cases}
    run = {
        "seq": 1,
        "suites": {"unit": suite},
        "other_suite": suite,
        "other_case": case,
    }
    reduced = workspace.parse_verification(verify._records_text([run]))["runs"][0]
    assert reduced["suites"]["unit"]["cases"]["node"] == {"outcome": "failed"}
    assert reduced["suites"]["unit"]["failures"] == cases
    assert reduced["other_suite"] == suite and reduced["other_case"] == case
    assert case == {"seconds": 3.0, "validity": {"reason": "old"}, "outcome": "failed"}


def test_legacy_proof_with_an_already_required_reader_needs_current_collection(
    tmp_path: Path,
) -> None:
    _write_delivery_settings(tmp_path)
    module = "backend/tests/test_content.py"
    node = module + "::test_read"
    suites = _empty_suites()
    suites["unit"].update(
        modules=[module],
        ids=[node],
        required_subjects=[module],
        required_ids=[node],
        cases={node: {"outcome": "passed"}},
    )
    run = {
        "suites": suites,
        "delivery_proof": {"selection": {}},
        "test_group": "application",
    }
    decision = affected.Decision((), "current content", qualified_readers=(module,))
    assert not verify.has_delivery_policy(run, tmp_path, decision=decision)
    run["delivery_proof"]["selection"]["qualified_readers"] = [module]
    assert verify.has_delivery_policy(run, tmp_path, decision=decision)


def test_verification_path_isolates_non_git_roots_shares_worktrees_and_refuses_bad_slug(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """ADLC keep-list item 2: non-Git roots never write into the host `.git/`,
    linked worktrees share `<git common dir>/adlc/verification/<slug>.yml`, and
    invalid slugs are refused before joining a path (control: valid slug)."""
    non_git = tmp_path / "plain"
    non_git.mkdir()
    with monkeypatch.context() as env:
        env.setenv("GIT_DIR", str(git_template / ".git"))
        resolved_non_git = workspace.verification_path(non_git, "demo")
    assert resolved_non_git == non_git / ".adlc" / "local" / "verification" / "demo.yml"

    primary = tmp_path / "primary"
    primary.mkdir()
    clone_repository(git_template, primary)
    (primary / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=primary, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=primary, check=True)
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "worktree", "add", "-q", "-b", "demo", str(linked)],
        cwd=primary,
        check=True,
    )
    with monkeypatch.context() as env:
        env.setenv("GIT_DIR", str(git_template / ".git"))
        primary_path = workspace.verification_path(primary, "demo")
        linked_path = workspace.verification_path(linked, "demo")
    assert primary_path == linked_path
    assert (
        primary_path
        == primary.resolve() / ".git" / "adlc" / "verification" / "demo.yml"
    )

    with pytest.raises(ValueError):
        workspace.verification_path(primary, "../escape")
    assert not (primary.resolve() / ".git" / "adlc" / "escape.yml").exists()


def test_record_writes_local_storage_and_advances_last_verification_seq(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """ADLC keep-list item 2: `_record` writes only local storage, updates
    `last_verification_seq` in `adlc.yml`, and `_next_record_seq` advances past
    `last_verification_seq` even after local verification evidence is removed."""
    ws = _verify_workspace(tmp_path, git_template, clone_repository)
    first = _report()
    verify._record(ws, first)
    local_path = workspace.verification_path(tmp_path, ws.slug)
    assert first.seq == 1
    assert local_path.is_file()
    assert not (ws.directory / "verification.yml").exists()
    assert state.load(tmp_path, ws.slug).state["last_verification_seq"] == 1

    # Simulate a second clone with no local verification file: seq still advances.
    local_path.unlink()
    reloaded = state.load(tmp_path, ws.slug)
    assert verify._next_record_seq([], reloaded.state) == 2
    second = _report()
    verify._record(reloaded, second)
    assert second.seq == 2
    assert state.load(tmp_path, ws.slug).state["last_verification_seq"] == 2
    assert not (ws.directory / "verification.yml").exists()


def test_suite_python_probes_and_runner_fail_closed_when_absent(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 6: `suite_python(root)`, `_runtime_profile_reader`,
    `_execution_settings`, and the case runner invoke `root/.venv/bin/python`
    and fail closed when absent without falling back to `sys.executable`."""
    import shlex

    clone_repository(git_template, tmp_path)
    write_fixture_test_map(tmp_path)
    (tmp_path / "backend/tests").mkdir(parents=True)
    module = "backend/tests/test_suite_python.py"
    (tmp_path / module).write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    (tmp_path / ".gitignore").write_text(
        "__pycache__/\n.pytest_cache/\n.venv/\ninvocations.log\n", encoding="utf-8"
    )
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=tmp_path, check=True)

    log_path = tmp_path / "invocations.log"
    venv_python = tmp_path / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(log_path))}\n"
        f'exec {shlex.quote(sys.executable)} "$@"\n',
        encoding="utf-8",
    )
    venv_python.chmod(0o755)
    monkeypatch.delenv("VENV_BIN", raising=False)
    monkeypatch.setenv("PYTHONPATH", str(SRC_ROOT))
    monkeypatch.setenv("CASE_WORKERS", "0")
    verify._runtime_profile_for.cache_clear()

    # Valid control: suite_python, runtime profile, execution settings, and case runner
    # all execute through root/.venv/bin/python.
    assert verify.suite_python(tmp_path) == str(venv_python)
    profile = verify._runtime_profile_reader(tmp_path)()
    assert "distributions" in profile
    settings = verify._execution_settings(tmp_path)
    assert settings
    decision = affected.Decision(
        (), "unit fixture", (module,), unit_narrowed=True, baseline=state.head(tmp_path)
    )
    suites, outcome, checks = verify.run_selected_cases(
        tmp_path, "demo", decision, [], "reach", retain_from="none"
    )
    assert outcome == "passed", (suites, [verify._check_to_dict(c) for c in checks])
    assert suites["unit"]["cases"][f"{module}::test_ok"]["outcome"] == "passed"
    logged = log_path.read_text(encoding="utf-8").splitlines()
    assert any(
        "adlc_pytest_plugin.py" in line and "--runtime-profile" in line
        for line in logged
    )
    assert any("-m pytest -p adlc_pytest_plugin" in line for line in logged)

    # Refusal proof: removing root/.venv/bin/python fails closed everywhere with no
    # fallback to sys.executable.
    venv_python.unlink()
    verify._runtime_profile_for.cache_clear()
    with pytest.raises(StateError):
        verify.suite_python(tmp_path)
    with pytest.raises(StateError):
        verify._runtime_profile_reader(tmp_path)
    with pytest.raises(StateError):
        verify._execution_settings(tmp_path)
    log_count_before = len(log_path.read_text(encoding="utf-8").splitlines())
    failed_suites, failed_outcome, failed_checks = verify.run_selected_cases(
        tmp_path, "demo", decision, [], "reach", retain_from="none"
    )
    assert failed_outcome in ("failed", "incomplete")
    assert failed_suites["unit"]["collection"] != "complete"
    assert failed_suites["unit"]["cases"] == {}
    assert any(not check.passed for check in failed_checks)
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == log_count_before


def test_unit_source_audits_route_verify_and_invalidate_without_adlc_suite(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """ADLC keep-list item 6: consumer repositories route `source_audits.all` to `unit`,
    enforce them in `_audits_hold`, scope them in `_base_input_scope`, and
    invalidate retained results when an audited input changes (control:
    unknown corpus reruns conservatively)."""
    from adlc import regression

    clone_repository(git_template, tmp_path)
    audit_module = "backend/tests/test_map_audits.py"
    audit_node = f"{audit_module}::test_project_audit"
    write_fixture_test_map(
        tmp_path,
        source_audits={"adlc": [], "all": [audit_node]},
        config_overrides={
            "checks": {
                "pytest": {
                    "unit": {"python": ".venv/bin/python"},
                    "integration": {"python": ".venv/bin/python"},
                }
            }
        },
    )
    _write(
        tmp_path,
        {
            audit_module: "def test_project_audit():\n    pass\n",
            "backend/app.py": "VALUE = 1\n",
            "README.md": "initial\n",
        },
    )
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=tmp_path, check=True)
    commit_base = state.head(tmp_path)
    origin_tree = affected.tree_hash(tmp_path, "fixture")

    settings = regression.load(tmp_path)
    decision = affected.Decision((), "unit fixture", baseline=commit_base)
    scopes = {suite: {} for suite in verify.SUITES}
    additions = {suite: [] for suite in verify.SUITES}
    required, _ = verify._required_delivery_subjects(
        tmp_path, decision, scopes, additions, settings.source_audits, []
    )
    assert audit_node in required["unit"]
    assert required["adlc"] == []

    # Refusal proof: omitting the required unit audit fails `_audits_hold`;
    # control step with the audit in `suites["unit"]` passes with empty `adlc`.
    missing_run = {
        "test_group": "application",
        "suites": {
            "adlc": {"required_subjects": [], "required_ids": []},
            "unit": {"required_subjects": [], "required_ids": []},
            "integration": {"required_subjects": [], "required_ids": []},
        },
    }
    assert not verify._audits_hold(missing_run, root=tmp_path)
    holding_run = {
        "test_group": "application",
        "suites": {
            "adlc": {"required_subjects": [], "required_ids": []},
            "unit": {"required_subjects": [audit_node], "required_ids": [audit_node]},
            "integration": {"required_subjects": [], "required_ids": []},
        },
    }
    assert verify._audits_hold(holding_run, root=tmp_path)

    # Retention proof: an unknown corpus reruns conservatively the unit audit, while an edit
    # to a scanned application file invalidates it.
    profile = {
        "runtime": {
            "implementation": "CPython",
            "version": "3.13",
            "system": "fixture",
            "architecture": "fixture",
            "distributions": "a" * 64,
        },
        "options": "b" * 64,
        "configuration": "c" * 64,
        "plugins": ["pytest"],
        "workers": 0,
        "mode": "serial",
        "distribution": "no",
        "selection": {"keyword": "", "marker": "not slow"},
        "runner": {"ENVIRONMENT": "test", "DEBUG": "False"},
    }
    prior = {
        "seq": 1,
        "scope": "final",
        "tree_before": origin_tree,
        "tree_after": origin_tree,
        "execution_profiles": {"p1": profile},
        "suites": {
            "unit": {
                "ids": [audit_node],
                "cases": {
                    audit_node: {
                        "outcome": "passed",
                        "origin_tree": origin_tree,
                        "origin_run": 1,
                        "invocation": "p1",
                        "retained": False,
                        "phases": {
                            phase: {"outcome": "passed", "seconds": 0, "xfail": False}
                            for phase in ("setup", "call", "teardown")
                        },
                    }
                },
            }
        },
    }
    (tmp_path / "README.md").write_text("unrelated doc edit\n", encoding="utf-8")
    retained = verify.retain_completed_case(
        verify.GitChangeFacts(tmp_path),
        "unit",
        audit_node,
        [prior],
        affected.tree_hash(tmp_path, "fixture"),
        current_profile=profile,
    )
    assert retained is None

    (tmp_path / "backend/app.py").write_text("VALUE = 2\n", encoding="utf-8")
    invalidated = verify.retain_completed_case(
        verify.GitChangeFacts(tmp_path),
        "unit",
        audit_node,
        [prior],
        affected.tree_hash(tmp_path, "fixture"),
        current_profile=profile,
    )
    assert invalidated is None

    # Base proof scope: unit source_audits are tracked on non-adlc suites and
    # changing `.adlc/test-map.yml` invalidates historical proof scope.
    (tmp_path / "README.md").write_text("initial\n", encoding="utf-8")
    (tmp_path / "backend/app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "backend/tests/test_other.py").write_text(
        "def test_other():\n    pass\n", encoding="utf-8"
    )
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "other test"], cwd=tmp_path, check=True)
    scope = verify._base_input_scope(tmp_path, "unit", commit_base, state.head(tmp_path))
    assert not scope.problem
    assert audit_node in scope.source_audits


def _selection_check_config(
    command: tuple[str, ...],
    *,
    name: str = "browser-e2e",
    results_json: str = "report/results.json",
    redact_output: bool = False,
) -> config.CheckConfig:
    return config.CheckConfig(
        name=name,
        command=command,
        paths=("app/",),
        scope="final",
        redact_output=redact_output,
        results_json=results_json,
        selection=True,
    )


def _brief_text_for_check(tmp_path: Path, check: verify.Check) -> str:
    """Persist one verification run and render `brief.critic_evidence`."""
    ws_dir = tmp_path / "docs" / "features" / "demo"
    ws_dir.mkdir(parents=True, exist_ok=True)
    record_path = verify._records_path(tmp_path, "demo")
    record_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "seq": 1,
        "scope": "final",
        "result": "passed" if check.passed else "failed",
        "passed": check.passed,
        "checks": [verify._check_to_dict(check)],
        "suites": {},
    }
    record_path.write_text(
        yaml.safe_dump({"runs": [entry]}, sort_keys=False), encoding="utf-8"
    )
    ws = Workspace(slug="demo", root=tmp_path, path=ws_dir, state={})
    return "\n".join(brief.critic_evidence(ws, [1]))


def test_project_selection_refuses_invalid_subset_results_with_passing_controls(
    tmp_path: Path,
) -> None:
    """ADLC keep-list items 2, 6: every subset-evidence refusal fails `Check.passed`
    even on command exit 0, malformed results keep counts only, valid colliding
    redacted cases keep separate outcomes, and passing controls succeed."""
    results_rel = "report/results.json"
    results_path = tmp_path / results_rel
    seen_input = tmp_path / "seen_input.json"
    behavior_path = tmp_path / "behavior.json"
    script_cmd = _script(
        tmp_path,
        "sel_runner",
        "import json, os\n"
        "from pathlib import Path\n"
        "input_env = os.environ['ADLC_CHECK_INPUT']\n"
        "req = json.loads(Path(input_env).read_text(encoding='utf-8'))\n"
        f"Path({str(seen_input)!r}).write_text(json.dumps({{'env': input_env, 'req': req}}), encoding='utf-8')\n"
        f"cfg = json.loads(Path({str(behavior_path)!r}).read_text(encoding='utf-8'))\n"
        f"out = Path({str(results_path)!r})\n"
        "out.parent.mkdir(parents=True, exist_ok=True)\n"
        "if 'raw_text' in cfg:\n"
        "    out.write_text(cfg['raw_text'], encoding='utf-8')\n"
        "elif 'payload' in cfg:\n"
        "    payload = dict(cfg['payload'])\n"
        "    if payload.get('request_id') == '__MATCH__':\n"
        "        payload['request_id'] = req['request_id']\n"
        "    out.write_text(json.dumps(payload), encoding='utf-8')\n"
        "raise SystemExit(cfg.get('exit_code', 0))\n",
    )
    cfg_check = _selection_check_config(script_cmd, results_json=results_rel)
    changed_decision = affected.Decision(
        (),
        "app",
        baseline="base-sha",
        changed=("./app/b spec.ts", "app/a.ts", "app/b spec.ts", "docs/readme.md"),
    )
    changed_ctx = verify._build_check_selection_context(
        changed_decision,
        selection_mode="reach",
        selection_base="base-sha",
        tree="tree-sha",
    )
    full_ctx = verify._build_check_selection_context(
        changed_decision,
        selection_mode="full",
        selection_base="base-sha",
        tree="tree-sha",
    )
    unavailable_ctx = verify._build_check_selection_context(
        affected.Decision((), "unresolved", baseline="unresolved"),
        selection_mode="reach",
        selection_base="unresolved",
        tree="unknown",
    )

    def run_case(
        behavior: dict[str, Any], ctx: verify._CheckSelectionContext
    ) -> verify.Check:
        behavior_path.write_text(json.dumps(behavior), encoding="utf-8")
        return verify._run_configured_command_check(
            tmp_path, cfg_check, selection_context=ctx
        )

    # Refusal 1: missing results_json on exit 0.
    missing = run_case({}, changed_ctx)
    assert not missing.passed and missing.returncode == 0
    assert missing.selection is not None and missing.selection["status"] == "missing"
    assert missing.selection["selected"] == [] and missing.selection["cases"] == []
    assert missing.failed_tests == []

    # Verify ADLC_CHECK_INPUT was written outside checkout with unfiltered sorted paths.
    captured = json.loads(seen_input.read_text(encoding="utf-8"))
    assert not Path(captured["env"]).resolve().is_relative_to(tmp_path.resolve())
    assert captured["req"]["version"] == 1
    assert captured["req"]["check"] == "browser-e2e"
    assert captured["req"]["mode"] == "changed"
    assert captured["req"]["baseline"] == "base-sha"
    assert captured["req"]["tree"] == "tree-sha"
    assert captured["req"]["changed_paths"] == [
        "app/a.ts",
        "app/b spec.ts",
        "docs/readme.md",
    ]

    # Refusal 2: malformed payloads (invalid JSON, wrong version, bool version,
    # unknown reason, absolute path, file: URI with home or checkout root,
    # `..` traversal, duplicate selected ID, unexpected case ID, unknown status)
    # all fail exit 0 and keep counts only.
    abs_id = "/" + "Users" + "/alice/tests/a.spec.ts::case"
    file_uri_home_id = "file:" + "/" + "Users" + "/alice/repo/tests/a.spec.ts::case"
    file_uri_root_id = f"file:{tmp_path.resolve().as_posix()}/tests/a.spec.ts::case"
    malformed_cases: list[dict[str, Any]] = [
        {"raw_text": "{not-json"},
        {"payload": {"version": 2, "request_id": "__MATCH__", "scope": "focused", "reason": "changed-tests", "selected": ["app/a.ts::x"], "cases": [{"id": "app/a.ts::x", "status": "passed"}]}},
        {"payload": {"version": True, "request_id": "__MATCH__", "scope": "focused", "reason": "changed-tests", "selected": ["app/a.ts::x"], "cases": [{"id": "app/a.ts::x", "status": "passed"}]}},
        {"payload": {"version": 1, "request_id": "__MATCH__", "scope": "focused", "reason": "custom-reason", "selected": ["app/a.ts::x"], "cases": [{"id": "app/a.ts::x", "status": "passed"}]}},
        {"payload": {"version": 1, "request_id": "__MATCH__", "scope": "focused", "reason": "changed-tests", "selected": [abs_id], "cases": [{"id": abs_id, "status": "passed"}]}},
        {"payload": {"version": 1, "request_id": "__MATCH__", "scope": "focused", "reason": "changed-tests", "selected": [file_uri_home_id], "cases": [{"id": file_uri_home_id, "status": "passed"}]}},
        {"payload": {"version": 1, "request_id": "__MATCH__", "scope": "focused", "reason": "changed-tests", "selected": [file_uri_root_id], "cases": [{"id": file_uri_root_id, "status": "passed"}]}},
        {"payload": {"version": 1, "request_id": "__MATCH__", "scope": "focused", "reason": "changed-tests", "selected": ["../escape.spec.ts::x"], "cases": [{"id": "../escape.spec.ts::x", "status": "passed"}]}},
        {"payload": {"version": 1, "request_id": "__MATCH__", "scope": "focused", "reason": "changed-tests", "selected": ["app/a.ts::x", "app/a.ts::x"], "cases": [{"id": "app/a.ts::x", "status": "passed"}]}},
        {"payload": {"version": 1, "request_id": "__MATCH__", "scope": "focused", "reason": "changed-tests", "selected": ["app/a.ts::x"], "cases": [{"id": "app/a.ts::x", "status": "passed"}, {"id": "app/b.ts::y", "status": "passed"}]}},
        {"payload": {"version": 1, "request_id": "__MATCH__", "scope": "focused", "reason": "changed-tests", "selected": ["app/a.ts::x"], "cases": [{"id": "app/a.ts::x", "status": "errored"}]}},
    ]
    for idx, behavior in enumerate(malformed_cases):
        bad = run_case(behavior, changed_ctx)
        assert not bad.passed and bad.returncode == 0, f"malformed case {idx}"
        assert bad.selection is not None and bad.selection["status"] == "malformed"
        assert bad.selection["selected"] == [] and bad.selection["cases"] == []
        assert bad.failed_tests == []
    # Malformed identifier with matching request_id still preserves completed counts only.
    bad_id_counts = run_case(malformed_cases[4], changed_ctx)
    assert bad_id_counts.summaries == [{"passed": 1}]

    # Refusal 3: stale request_id fails exit 0 and stores no stale IDs or counts.
    stale = run_case(
        {
            "payload": {
                "version": 1,
                "request_id": "stale-from-earlier-run",
                "scope": "focused",
                "reason": "changed-tests",
                "selected": ["app/a.ts::x"],
                "cases": [{"id": "app/a.ts::x", "status": "passed"}],
            }
        },
        changed_ctx,
    )
    assert not stale.passed and stale.returncode == 0
    assert stale.selection is not None and stale.selection["status"] == "stale"
    assert stale.selection["selected"] == [] and stale.selection["cases"] == []
    assert stale.summaries == [] and stale.failed_tests == []

    # Refusal 4: empty selected list fails exit 0.
    empty = run_case(
        {
            "payload": {
                "version": 1,
                "request_id": "__MATCH__",
                "scope": "focused",
                "reason": "changed-tests",
                "selected": [],
                "cases": [],
            }
        },
        changed_ctx,
    )
    assert not empty.passed and empty.returncode == 0
    assert empty.selection is not None and empty.selection["status"] == "empty"

    # Refusal 5: narrowed focused scope on full and unavailable requests fails exit 0
    # while preserving valid redacted selected and case entries.
    for req_ctx in (full_ctx, unavailable_ctx):
        narrowed = run_case(
            {
                "payload": {
                    "version": 1,
                    "request_id": "__MATCH__",
                    "scope": "focused",
                    "reason": "changed-tests",
                    "selected": ["app/a.ts::x"],
                    "cases": [{"id": "app/a.ts::x", "status": "passed"}],
                }
            },
            req_ctx,
        )
        assert not narrowed.passed and narrowed.returncode == 0
        assert narrowed.selection is not None and narrowed.selection["status"] == "narrowed"
        assert narrowed.selection["selected"] == ["app/a.ts::x"]
        assert narrowed.selection["cases"] == [{"id": "app/a.ts::x", "status": "passed"}]

    # Refusal 6: incomplete (missing case or status == "incomplete") fails exit 0
    # and preserves valid case outcomes.
    for cases_list in (
        [{"id": "app/a.ts::first", "status": "passed"}],
        [
            {"id": "app/a.ts::first", "status": "passed"},
            {"id": "app/a.ts::second", "status": "incomplete"},
        ],
    ):
        incomplete = run_case(
            {
                "payload": {
                    "version": 1,
                    "request_id": "__MATCH__",
                    "scope": "focused",
                    "reason": "changed-tests",
                    "selected": ["app/a.ts::first", "app/a.ts::second"],
                    "cases": cases_list,
                }
            },
            changed_ctx,
        )
        assert not incomplete.passed and incomplete.returncode == 0
        assert incomplete.selection is not None and incomplete.selection["status"] == "incomplete"
        assert verify._project_selection_unrun(incomplete.selection) == ["app/a.ts::second"]
        assert incomplete.summaries == [{"passed": 1}]

    # Positive controls: focused/changed, full/full, and full/unavailable pass.
    focused_ok = run_case(
        {
            "payload": {
                "version": 1,
                "request_id": "__MATCH__",
                "scope": "focused",
                "reason": "changed-tests",
                "selected": ["app/b spec.ts::signs in"],
                "cases": [{"id": "app/b spec.ts::signs in", "status": "passed"}],
            }
        },
        changed_ctx,
    )
    assert focused_ok.passed
    assert focused_ok.selection is not None and focused_ok.selection["status"] == "valid"
    assert focused_ok.selection["changed_paths_sha256"] == changed_ctx.changed_paths_sha256

    for req_ctx, reason in (
        (full_ctx, "full-requested"),
        (unavailable_ctx, "context-unavailable"),
    ):
        full_ok = run_case(
            {
                "payload": {
                    "version": 1,
                    "request_id": "__MATCH__",
                    "scope": "full",
                    "reason": reason,
                    "selected": ["app/a.ts::one", "app/b spec.ts::two"],
                    "cases": [
                        {"id": "app/a.ts::one", "status": "passed"},
                        {"id": "app/b spec.ts::two", "status": "passed"},
                    ],
                }
            },
            req_ctx,
        )
        assert full_ok.passed
        assert full_ok.selection is not None and full_ok.selection["status"] == "valid"
        assert "changed_paths_sha256" not in full_ok.selection
        req_seen = json.loads(seen_input.read_text(encoding="utf-8"))["req"]
        assert req_seen["changed_paths"] is None

    # F15: two distinct raw cases whose redacted IDs collide stay valid and keep
    # both outcomes in order without collapsing or hiding the failed case.
    key_a = "lin_api_" + "A" * 24
    key_b = "lin_api_" + "B" * 24
    colliding = run_case(
        {
            "exit_code": 1,
            "payload": {
                "version": 1,
                "request_id": "__MATCH__",
                "scope": "focused",
                "reason": "changed-tests",
                "selected": [
                    f"app/auth.spec.ts::login[{key_a}]",
                    f"app/auth.spec.ts::login[{key_b}]",
                ],
                "cases": [
                    {"id": f"app/auth.spec.ts::login[{key_a}]", "status": "failed"},
                    {"id": f"app/auth.spec.ts::login[{key_b}]", "status": "passed"},
                ],
            },
        },
        changed_ctx,
    )
    assert not colliding.passed and colliding.returncode == 1
    assert colliding.selection is not None and colliding.selection["status"] == "valid"
    colliding_selected = colliding.selection["selected"]
    assert len(colliding_selected) == 2 and colliding_selected[0] == colliding_selected[1]
    assert colliding_selected[0].startswith("app/auth.spec.ts::login[")
    assert key_a not in colliding_selected[0] and key_b not in colliding_selected[0]
    assert colliding.selection["cases"] == [
        {"id": colliding_selected[0], "status": "failed"},
        {"id": colliding_selected[0], "status": "passed"},
    ]
    assert colliding.failed_tests == [colliding_selected[0]]
    assert colliding.summaries == [{"failed": 1, "passed": 1}]
    assert verify._project_selection_unrun(colliding.selection) == []

    # D14: exit status decides pass/fail when selection evidence is valid and
    # complete, while failed cases stay recorded.
    exit_zero_with_failed = run_case(
        {
            "exit_code": 0,
            "payload": {
                "version": 1,
                "request_id": "__MATCH__",
                "scope": "focused",
                "reason": "changed-tests",
                "selected": ["app/a.ts::x"],
                "cases": [{"id": "app/a.ts::x", "status": "failed"}],
            },
        },
        changed_ctx,
    )
    assert exit_zero_with_failed.passed
    assert exit_zero_with_failed.selection is not None
    assert exit_zero_with_failed.selection["status"] == "valid"
    assert exit_zero_with_failed.failed_tests == ["app/a.ts::x"]


def test_project_selection_redacts_secrets_and_local_paths_without_leaking_output_or_refusals(
    tmp_path: Path,
) -> None:
    """ADLC keep-list items 2, 4: opted-in `redact_output: true` strips raw output
    tail and stdout `FAILED`/`ERROR` tokens from `failed_tests` (S3), preserves
    repository-relative `home/` test paths while scrubbing secret shapes and local
    workstation paths from case names (F17), discards extra `results_json` keys,
    and never puts refused values into `selection.problem`, records, render, or brief (S2)."""
    results_rel = "report/results.json"
    results_path = tmp_path / results_rel
    linear_key = "lin_api_" + "9" * 24
    mac_path = "/" + "Users" + "/alice/work/app.ts"
    linux_path = "/" + "home" + "/bob/repo/app.ts"
    var_home_path = "/var" + "/" + "home" + "/dave/repo/app.ts"
    wsl_path = "/mnt/c" + "/" + "Users" + "/erin/AppData/x"
    wsl_four_word_path = "/mnt/c" + "/" + "Users" + "/Mary Ann De Vries/AppData/x"
    win_path = "C:" + "\\" + "Users" + "\\" + "Ana Maria da Silva\\AppData\\app.ts"
    win_bracketed_profile = "test_profile[" + "C:" + "\\" + "Users" + "\\" + "John Smith]"
    file_uri_case_path = "file://" + "/" + "Users" + "/frank/repo/app.ts"
    pytest_param_home = "test_cfg[default-" + "/" + "home" + "/carol/.config/app.yml]"
    go_subtest_home = "TestLoad/reads_" + "/" + "home" + "/carol/.config"
    pytest_param_win = "test_x[default-" + "C:" + "\\" + "Users" + "\\carol\\AppData\\x]"
    file_localhost_uri = "file://localhost" + "/" + "Users" + "/carol/x"
    file_localhost_win = "file://localhost/C:" + "/" + "Users" + "/carol/x"
    go_slash_home = "TestLoad/" + "/" + "home" + "/carol/.config/tool.toml"
    go_slash_users = "TestLoad/" + "/" + "Users" + "/carol/Library/x"
    pytest_escaped_win = (
        "test_cfg[win-accent-space-"
        + "C:"
        + "\\\\"
        + "Users"
        + "\\\\Jos\\xe9 Garc\\xeda\\\\AppData\\\\x.yml]"
    )
    pytest_escaped_wsl = (
        "test_cfg[wsl-accent-space-/mnt/c"
        + "/"
        + "Users"
        + "/Jos\\xe9 Garc\\xeda/x.yml]"
    )
    pytest_escaped_cjk = (
        "test_cfg[win-cjk-space-"
        + "C:"
        + "\\\\"
        + "Users"
        + "\\\\\\u5f20 \\u4f1f\\\\AppData\\\\x.yml]"
    )
    win_apostrophe = "C:" + "\\" + "Users" + "\\Sean O'Brien\\AppData\\x"
    win_paren_profile = "C:" + "\\" + "Users" + "\\Bob (Work) Turner\\AppData\\x"
    home_repo_path = "tests/e2e/" + "home" + "/landing.spec.ts"
    valid_raw_id = (
        f"{home_repo_path}::loads {linear_key} from {mac_path}, "
        f"{linux_path}, {var_home_path}, {wsl_path}, {wsl_four_word_path}, "
        f"{win_path}, {win_bracketed_profile}, {file_uri_case_path}, "
        f"{pytest_param_home}, {go_subtest_home}, {pytest_param_win}, "
        f"{file_localhost_uri}, {file_localhost_win}, {go_slash_home}, "
        f"{go_slash_users}, {pytest_escaped_win}, {pytest_escaped_wsl}, "
        f"{pytest_escaped_cjk}, {win_apostrophe}, {win_paren_profile}, "
        f"and {tmp_path}/secret.env"
    )
    stdout_failed_token = mac_path + "::stdout_leak_case"
    stdout_error_url = "https://e2e:secret-pw-99@staging.example.test/login"
    payload_path = tmp_path / "payload_mode.json"
    script_cmd = (sys.executable, "redacted_runner.py")
    (tmp_path / "redacted_runner.py").write_text(
        "import json, os\n"
        "from pathlib import Path\n"
        "req = json.loads(Path(os.environ['ADLC_CHECK_INPUT']).read_text(encoding='utf-8'))\n"
        f"print('FAILED ' + {stdout_failed_token!r})\n"
        f"print('ERROR ' + {stdout_error_url!r})\n"
        "print('raw-browser-output-sentinel')\n"
        f"cfg = json.loads(Path({str(payload_path)!r}).read_text(encoding='utf-8'))\n"
        "payload = dict(cfg['payload'])\n"
        "payload['request_id'] = req['request_id']\n"
        f"out = Path({str(results_path)!r})\n"
        "out.parent.mkdir(parents=True, exist_ok=True)\n"
        "out.write_text(json.dumps(payload), encoding='utf-8')\n"
        "raise SystemExit(cfg.get('exit_code', 1))\n",
        encoding="utf-8",
    )
    cfg_check = _selection_check_config(
        script_cmd, results_json=results_rel, redact_output=True
    )
    ctx = verify._CheckSelectionContext(
        mode="changed",
        baseline="base-sha",
        tree="tree-sha",
        changed_paths=(home_repo_path,),
    )

    payload_path.write_text(
        json.dumps(
            {
                "exit_code": 1,
                "payload": {
                    "version": 1,
                    "scope": "focused",
                    "reason": "changed-tests",
                    "selected": [valid_raw_id],
                    "cases": [{"id": valid_raw_id, "status": "failed"}],
                    "stdout": "extra-json-stdout-secret",
                    "trace": "extra-json-trace-secret",
                },
            }
        ),
        encoding="utf-8",
    )
    check = verify._run_configured_command_check(
        tmp_path, cfg_check, selection_context=ctx
    )
    assert not check.passed and check.returncode == 1
    assert check.tail == []
    assert check.selection is not None and check.selection["status"] == "valid"
    stored_id = check.selection["selected"][0]
    assert stored_id.startswith(f"{home_repo_path}::")
    assert check.failed_tests == [stored_id]

    serialized = json.dumps(verify._check_to_dict(check))
    rendered = verify.render(
        _report(checks=[check], scope="final", final_result="failed")
    )
    brief_text = _brief_text_for_check(tmp_path, check)
    for leak in (
        linear_key,
        mac_path,
        linux_path,
        var_home_path,
        wsl_path,
        wsl_four_word_path,
        win_path,
        file_uri_case_path,
        "alice",
        "bob",
        "carol",
        "dave",
        "erin",
        "frank",
        str(tmp_path),
        str(tmp_path.resolve()),
        stdout_failed_token,
        stdout_error_url,
        "secret-pw-99",
        "raw-browser-output-sentinel",
        "extra-json-stdout-secret",
        "extra-json-trace-secret",
    ):
        assert leak not in serialized
        assert leak not in rendered
        assert leak not in brief_text
    for name_word in (
        "Mary",
        "Ann",
        "De",
        "Vries",
        "Ana",
        "Maria",
        "Silva",
        "John",
        "Smith",
        "Garc",
        "Sean",
        "Brien",
        "Turner",
    ):
        word_re = re.compile(rf"\b{re.escape(name_word)}\b")
        assert not word_re.search(serialized)
        assert not word_re.search(rendered)
        assert not word_re.search(brief_text)
    for raw_fragment in ("\\u4f1f", "\\xe9", "\\xeda"):
        assert raw_fragment not in serialized
        assert raw_fragment not in rendered
        assert raw_fragment not in brief_text

    # S2: refused absolute identifier and unknown free-text reason never appear
    # in selection.problem, stored record, render, or critic brief.
    refused_abs = "/" + "Users" + "/eve/private/secret.spec.ts::boom"
    refused_reason = "free-text-reason-leak-sentinel"
    for bad_payload, secret_marker in (
        (
            {
                "version": 1,
                "scope": "focused",
                "reason": "changed-tests",
                "selected": [refused_abs],
                "cases": [{"id": refused_abs, "status": "failed"}],
            },
            refused_abs,
        ),
        (
            {
                "version": 1,
                "scope": "focused",
                "reason": refused_reason,
                "selected": ["tests/e2e/ok.spec.ts::case"],
                "cases": [{"id": "tests/e2e/ok.spec.ts::case", "status": "failed"}],
            },
            refused_reason,
        ),
    ):
        payload_path.write_text(
            json.dumps({"exit_code": 0, "payload": bad_payload}), encoding="utf-8"
        )
        refused = verify._run_configured_command_check(
            tmp_path, cfg_check, selection_context=ctx
        )
        assert not refused.passed and refused.failed_tests == []
        assert refused.selection is not None and refused.selection["status"] == "malformed"
        for sink in (
            json.dumps(verify._check_to_dict(refused)),
            verify.render(_report(checks=[refused], scope="final", final_result="failed")),
            _brief_text_for_check(tmp_path, refused),
        ):
            assert secret_marker not in sink
            assert stdout_failed_token not in sink
            assert stdout_error_url not in sink


def test_project_selection_round_trips_through_check_serialization() -> None:
    """ADLC keep-list item 2: `_check_to_dict` and `_check_from_dict` preserve
    `Check.selection` across measured and carried (`measured=False`) records
    without duplicating run-level revision fields, and preserve `Check.passed`."""
    selection = {
        "mode": "changed",
        "changed_paths_sha256": "a" * 64,
        "scope": "focused",
        "reason": "changed-tests",
        "status": "valid",
        "selected": ["tests/e2e/login spec.ts::signs in"],
        "cases": [{"id": "tests/e2e/login spec.ts::signs in", "status": "passed"}],
    }
    valid_check = verify.Check(
        name="browser-e2e",
        command="python scripts/run_tests.py",
        returncode=0,
        seconds=4,
        selection=selection,
    )
    for measured in (True, False):
        saved = verify._check_to_dict(valid_check, measured=measured)
        assert saved["selection"] == selection
        restored = verify._check_from_dict(saved)
        assert restored.selection == selection
        assert restored.passed

    invalid_check = verify.Check(
        name="browser-e2e",
        command="python scripts/run_tests.py",
        returncode=0,
        selection={
            "mode": "changed",
            "scope": "focused",
            "reason": "changed-tests",
            "status": "incomplete",
            "selected": ["tests/e2e/a.spec.ts::x"],
            "cases": [],
            "problem": "1 selected test(s) did not complete",
        },
    )
    restored_invalid = verify._check_from_dict(verify._check_to_dict(invalid_check))
    assert not restored_invalid.passed
    assert not restored_invalid.selection_valid

    legacy = verify._check_from_dict(
        {"name": "legacy", "command": "echo ok", "returncode": 0}
    )
    assert legacy.selection is None and legacy.passed


def _init_selection_git_fixture(
    root: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    *,
    commands: list[dict[str, Any]],
    pytest_suites: dict[str, Any] | None = None,
    test_map_overrides: dict[str, Any] | None = None,
    slug: str = "demo",
) -> Workspace:
    """Create a real Git repository fixture with opted-in configured checks and
    python-independent `web/` files so final checks run without spawning pytest."""
    clone_repository(git_template, root)
    _write_delivery_settings(root)
    write_fixture_test_map(
        root,
        batch_features=3,
        evening_hour=23,
        overrides={
            "safe_trees": ["web/"],
            "reverse_map": {"web/": []},
            **(test_map_overrides or {}),
        },
    )
    _write_checks_config(
        root,
        commands=commands,
        pytest_suites=(
            pytest_suites
            if pytest_suites is not None
            else {"unit": {"config_file": "pyproject.toml"}}
        ),
    )
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    (root / ".gitignore").write_text(
        ".adlc/local/\n.adlc-locks/\n.adlc-cache/\nreport/\nseen_input.json\nbehavior.json\n"
        "__pycache__/\n.pytest_cache/\n",
        encoding="utf-8",
    )
    (root / "web" / "tests").mkdir(parents=True, exist_ok=True)
    (root / "web" / "app.ts").write_text("export const x = 1;\n", encoding="utf-8")
    (root / "web" / "tests" / "login.spec.ts").write_text(
        "test('signs in', () => {});\n", encoding="utf-8"
    )
    subprocess.run(["git", "checkout", "-qB", "main"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "fixture base"], cwd=root, check=True)
    base_sha = state.head(root)
    subprocess.run(
        ["git", "update-ref", "refs/remotes/origin/main", base_sha],
        cwd=root,
        check=True,
    )
    subprocess.run(["git", "checkout", "-qb", slug], cwd=root, check=True)
    ws = state.create(root, slug, "2026-12-13T00:00:00Z")
    ws.state["base_commit"] = base_sha
    ws.state["base_branch"] = "main"
    ws.state["risk"] = "low"
    ws.state["workflow"] = {"reviews": "reviewed", "stops": "every-stop"}
    ws.state["history"].append(
        {
            "seq": 1,
            "stage": "specification",
            "started": "2026-12-13T00:00:00Z",
            "finished": "2026-12-13T00:05:00Z",
            "tool": "claude-code",
            "model": "claude-sonnet-5",
            "provider": "anthropic",
            "effort": "max",
            "base_commit": base_sha,
            "verdict": "specified",
            "notes": "fixture specification",
        }
    )
    ws.state["execution"].append(
        {
            "seq": 2,
            "kind": "run",
            "stage": "implement",
            "started": "2026-12-13T00:06:00Z",
            "ended": None,
            "tool": "claude-code",
        }
    )
    state.save(ws)
    return ws


def _write_selection_script(root: Path, filename: str = "run_sel.py") -> tuple[str, ...]:
    """Write a repo-relative Python check script controlled by `behavior.json`."""
    (root / filename).write_text(
        "import json, os\n"
        "from pathlib import Path\n"
        "req = json.loads(Path(os.environ['ADLC_CHECK_INPUT']).read_text(encoding='utf-8'))\n"
        "Path('seen_input.json').write_text(json.dumps(req), encoding='utf-8')\n"
        "cfg = json.loads(Path('behavior.json').read_text(encoding='utf-8'))\n"
        "out = Path('report/results.json')\n"
        "out.parent.mkdir(parents=True, exist_ok=True)\n"
        "if 'payload' in cfg:\n"
        "    payload = dict(cfg['payload'])\n"
        "    if payload.get('request_id') == '__MATCH__':\n"
        "        payload['request_id'] = req['request_id']\n"
        "    out.write_text(json.dumps(payload), encoding='utf-8')\n"
        "raise SystemExit(cfg.get('exit_code', 0))\n",
        encoding="utf-8",
    )
    return (sys.executable, filename)


def test_project_selection_merge_candidate_moved_base_and_refusals(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 6: `run_for_merge` passes the moved merge-candidate
    baseline and full request to opted-in final checks, fails with `final_result == 'failed'`
    on exit-0 incomplete/stale/empty evidence, and passes after repair."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    script_cmd = _write_selection_script(tmp_path)
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "web-e2e",
                "command": list(script_cmd),
                "scope": "final",
                "paths": ["web/"],
                "results_json": "report/results.json",
                "selection": True,
            }
        ],
    )
    original_base = ws.state["base_commit"]
    # Feature commit on `demo`.
    (tmp_path / "web" / "tests" / "login.spec.ts").write_text(
        "test('signs in', () => { /* feature edit */ });\n", encoding="utf-8"
    )
    subprocess.run(["git", "add", "web/tests/login.spec.ts"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "feature change"], cwd=tmp_path, check=True)
    # Advance `main` and merge it into `demo` so merge-base moves past `base_commit`.
    subprocess.run(["git", "checkout", "-q", "main"], cwd=tmp_path, check=True)
    (tmp_path / "web" / "other.ts").write_text("export const y = 2;\n", encoding="utf-8")
    subprocess.run(["git", "add", "web/other.ts"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "main advance"], cwd=tmp_path, check=True)
    moved_main = state.head(tmp_path)
    assert moved_main != original_base
    subprocess.run(["git", "checkout", "-q", "demo"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "merge", "-q", "--no-edit", "main"], cwd=tmp_path, check=True
    )

    # Refuse a complete but focused reply independently of malformed evidence.
    for refusal_payload in (
        {
            "version": 1,
            "request_id": "__MATCH__",
            "scope": "focused",
            "reason": "changed-tests",
            "selected": ["web/tests/login.spec.ts::signs in"],
            "cases": [{"id": "web/tests/login.spec.ts::signs in", "status": "passed"}],
        },
        {
            "version": 1,
            "request_id": "__MATCH__",
            "scope": "full",
            "reason": "changed-tests",
            "selected": ["web/tests/login.spec.ts::signs in", "web/tests/login.spec.ts::logs out"],
            "cases": [{"id": "web/tests/login.spec.ts::signs in", "status": "passed"}],
        },
        {
            "version": 1,
            "request_id": "stale-earlier-run",
            "scope": "full",
            "reason": "changed-tests",
            "selected": ["web/tests/login.spec.ts::signs in"],
            "cases": [{"id": "web/tests/login.spec.ts::signs in", "status": "passed"}],
        },
        {
            "version": 1,
            "request_id": "__MATCH__",
            "scope": "full",
            "reason": "changed-tests",
            "selected": [],
            "cases": [],
        },
    ):
        (tmp_path / "behavior.json").write_text(
            json.dumps({"exit_code": 0, "payload": refusal_payload}), encoding="utf-8"
        )
        refused = verify.run_for_merge(ws, target=moved_main)
        assert not refused.passed
        assert refused.final_result == "failed"
        if refusal_payload["scope"] == "focused":
            check = next(c for c in refused.checks if c.name == "web-e2e")
            assert check.selection and check.selection["status"] == "narrowed"
            assert refused.delivery_proof is None

    # Confirm the input carried the moved merge base and the full delivery request.
    seen = json.loads((tmp_path / "seen_input.json").read_text(encoding="utf-8"))
    assert seen["mode"] == "full" and seen["purpose"] == "delivery"
    assert seen["baseline"] == moved_main
    assert seen["tree"] == affected.tree_hash(tmp_path, "demo")
    assert seen["changed_paths"] is None

    # Positive control: valid full evidence passes delivery.
    (tmp_path / "behavior.json").write_text(
        json.dumps(
            {
                "exit_code": 0,
                "payload": {
                    "version": 1,
                    "request_id": "__MATCH__",
                    "scope": "full",
                    "reason": "changed-tests",
                    "selected": ["web/tests/login.spec.ts::signs in"],
                    "cases": [{"id": "web/tests/login.spec.ts::signs in", "status": "passed"}],
                },
            }
        ),
        encoding="utf-8",
    )
    passed = verify.run_for_merge(ws, target=moved_main)
    assert passed.passed
    assert passed.final_result == "passed"
    web_check = next(c for c in passed.checks if c.name == "web-e2e")
    assert web_check.selection is not None and web_check.selection["status"] == "valid"
    assert web_check.selection["scope"] == "full"
    assert web_check.selection["purpose"] == "delivery"


def test_project_selection_full_and_batch_regression_refuse_focused(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 6: explicit `--full` and `regression._run_browser_suites`
    request `mode == 'full'`, refuse `scope == 'focused'` on exit 0, and pass when
    the check returns `scope == 'full'`."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    monkeypatch.setenv("SEL_READY", "1")
    script_cmd = _write_selection_script(tmp_path)
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "browser-e2e",
                "command": list(script_cmd),
                "scope": "final",
                "paths": ["web/"],
                "requires": {"env": ["SEL_READY"]},
                "results_json": "report/results.json",
                "selection": True,
            }
        ],
    )
    (tmp_path / "web" / "app.ts").write_text("export const x = 2;\n", encoding="utf-8")
    subprocess.run(["git", "add", "web/app.ts"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "edit app"], cwd=tmp_path, check=True)
    head = state.head(tmp_path)

    focused_payload = {
        "version": 1,
        "request_id": "__MATCH__",
        "scope": "focused",
        "reason": "changed-sources",
        "selected": ["web/tests/login.spec.ts::signs in"],
        "cases": [{"id": "web/tests/login.spec.ts::signs in", "status": "passed"}],
    }
    full_payload = {
        "version": 1,
        "request_id": "__MATCH__",
        "scope": "full",
        "reason": "full-requested",
        "selected": [
            "web/tests/login.spec.ts::signs in",
            "web/tests/login.spec.ts::logs out",
        ],
        "cases": [
            {"id": "web/tests/login.spec.ts::signs in", "status": "passed"},
            {"id": "web/tests/login.spec.ts::logs out", "status": "passed"},
        ],
    }

    # Explicit `--full`: refuses focused, passes full.
    (tmp_path / "behavior.json").write_text(
        json.dumps({"exit_code": 0, "payload": focused_payload}), encoding="utf-8"
    )
    full_refused = verify.run_with_wait(ws, full=True)
    assert not full_refused.passed
    assert full_refused.final_result == "failed"
    seen_full = json.loads((tmp_path / "seen_input.json").read_text(encoding="utf-8"))
    assert seen_full["mode"] == "full"
    assert seen_full["purpose"] == "before-delivery"
    assert seen_full["changed_paths"] is None
    browser_refused = next(c for c in full_refused.checks if c.name == "browser-e2e")
    assert browser_refused.selection is not None
    assert browser_refused.selection["status"] == "narrowed"

    (tmp_path / "behavior.json").write_text(
        json.dumps({"exit_code": 0, "payload": full_payload}), encoding="utf-8"
    )
    full_passed = verify.run_with_wait(ws, full=True)
    assert full_passed.passed
    assert full_passed.final_result == "passed"

    # Batch regression `_run_browser_suites`: passes full mode/commit/tree,
    # refuses focused, passes full.
    (tmp_path / "behavior.json").write_text(
        json.dumps({"exit_code": 0, "payload": focused_payload}), encoding="utf-8"
    )
    reg_refused = regression._run_browser_suites(tmp_path, head, checks_not_run={})
    assert reg_refused is not None and reg_refused["e2e"].counts.get("error") == 1
    seen_reg = json.loads((tmp_path / "seen_input.json").read_text(encoding="utf-8"))
    assert seen_reg["mode"] == "full"
    assert "purpose" not in seen_reg
    assert seen_reg["baseline"] == head
    assert seen_reg["tree"] == affected.tree_hash(tmp_path, "", revision=head)
    assert seen_reg["changed_paths"] is None

    (tmp_path / "behavior.json").write_text(
        json.dumps({"exit_code": 0, "payload": full_payload}), encoding="utf-8"
    )
    reg_passed = regression._run_browser_suites(tmp_path, head, checks_not_run={})
    assert reg_passed is not None
    assert reg_passed["e2e"].counts == {"passed": 2}
    assert "error" not in reg_passed["e2e"].counts


def test_project_selection_derived_coverage_and_reuse_delivery(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 2, 6: `_derived_coverage_problems` refuses an
    exit-0 opted-in check with invalid selection (control passes after repair),
    and `_reuse_delivery` retains `Check.selection` on carried passed checks
    while never carrying an invalid selection."""
    # Part 1: `_derived_coverage_problems` refusal and positive control.
    base_entry: dict[str, Any] = {
        "seq": 4,
        "head": "abc123456789",
        "tree_before": "tree123456789",
        "tree_after": "tree123456789",
        "result": "passed",
        "selected_modules": {},
        "required_selection_complete": True,
        "suites": _empty_suites(),
        "checks": [
            {
                "name": "web-e2e",
                "command": "python run_sel.py",
                "returncode": 0,
                "skipped": None,
                "summaries": [{"passed": 1}],
                "decision": [],
                "selection": {
                    "mode": "changed",
                    "scope": "focused",
                    "reason": "changed-tests",
                    "status": "incomplete",
                    "selected": ["web/a.spec.ts::1", "web/a.spec.ts::2"],
                    "cases": [{"id": "web/a.spec.ts::1", "status": "passed"}],
                    "problem": "1 selected test(s) did not complete",
                },
            }
        ],
    }
    problems = verify._derived_coverage_problems(
        base_entry,
        "abc123456789",
        "tree123456789",
        {},
        expected_final_checks=("web-e2e",),
    )
    assert problems
    base_entry["checks"][0]["selection"] = {
        "mode": "changed",
        "scope": "focused",
        "reason": "changed-tests",
        "status": "valid",
        "selected": ["web/a.spec.ts::1"],
        "cases": [{"id": "web/a.spec.ts::1", "status": "passed"}],
    }
    assert (
        verify._derived_coverage_problems(
            base_entry,
            "abc123456789",
            "tree123456789",
            {},
            expected_final_checks=("web-e2e",),
        )
        == []
    )

    # Part 2: `_reuse_delivery` retains `selection` on carried passed check and
    # refuses to carry a check whose `selection.status != 'valid'`.
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    script_cmd = _write_selection_script(tmp_path)
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "web-e2e",
                "command": list(script_cmd),
                "scope": "final",
                "paths": ["web/"],
                "results_json": "report/results.json",
                "selection": True,
            }
        ],
    )
    (tmp_path / "web" / "tests" / "login.spec.ts").write_text(
        "test('signs in', () => { /* changed */ });\n", encoding="utf-8"
    )
    subprocess.run(["git", "add", "web/tests/login.spec.ts"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "change test"], cwd=tmp_path, check=True)
    target = ws.state["base_commit"]
    (tmp_path / "behavior.json").write_text(
        json.dumps(
            {
                "exit_code": 0,
                "payload": {
                    "version": 1,
                    "request_id": "__MATCH__",
                    "scope": "full",
                    "reason": "changed-tests",
                    "selected": ["web/tests/login.spec.ts::signs in"],
                    "cases": [
                        {"id": "web/tests/login.spec.ts::signs in", "status": "passed"}
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        verify,
        "_carried_check_environment",
        lambda _root, check: {"status": "verified"} if check.passed else None,
    )
    first = verify.run_for_merge(ws, target=target)
    assert first.passed
    runs, _ = verify._load_records(verify._records_path(tmp_path, "demo"))
    decision, _base = affected.decide("demo", root=tmp_path, target=target, predict=False)
    tree = affected.tree_hash(tmp_path, "demo")
    reused, _probes = verify._reuse_delivery(ws, target, tree, runs, decision)
    assert reused is not None and reused.passed
    carried = next(c for c in reused.checks if c.name == "web-e2e")
    assert carried.origin_run == first.seq
    assert carried.selection is not None
    assert carried.selection["scope"] == "full"
    assert carried.selection["status"] == "valid"
    assert verify._check_to_dict(carried, measured=False)["selection"] == carried.selection

    # Tampered invalid selection on an exit-0 check must never be carried.
    bad_runs = json.loads(json.dumps(runs))
    for entry in bad_runs:
        for chk in entry.get("checks") or []:
            if chk.get("name") == "web-e2e":
                chk["selection"]["status"] = "incomplete"
                chk["selection"]["problem"] = "1 selected test(s) did not complete"
    refused_reuse, _ = verify._reuse_delivery(ws, target, tree, bad_runs, decision)
    assert refused_reuse is None


def test_project_selection_end_to_end_redaction_to_record_render_and_brief(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 4: secrets, raw browser output, stdout `FAILED`/`ERROR`
    tokens, and local workstation paths never appear in `verification.yml`,
    `verify.render`, or `brief.critic_evidence` while stored redacted identifiers
    reach each sink."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    linear_key = "lin_api_" + "Z" * 24
    mac_path = "/" + "Users" + "/alice/private/browser.ts"
    stdout_failed = mac_path + "::stdout_only_failure"
    stdout_error = "https://e2e:top-secret-pw@staging.example.test/auth"
    home_repo_path = "web/tests/" + "home" + "/landing.spec.ts"
    raw_id_1 = f"{home_repo_path}::uses {linear_key} at {mac_path}"
    raw_id_2 = f"{home_repo_path}::second case"
    (tmp_path / "e2e_redacted.py").write_text(
        "import json, os\n"
        "from pathlib import Path\n"
        "req = json.loads(Path(os.environ['ADLC_CHECK_INPUT']).read_text(encoding='utf-8'))\n"
        f"print('FAILED ' + {stdout_failed!r})\n"
        f"print('ERROR ' + {stdout_error!r})\n"
        "print('raw-browser-dom-dump-secret')\n"
        "cfg = json.loads(Path('behavior.json').read_text(encoding='utf-8'))\n"
        "payload = dict(cfg['payload'])\n"
        "payload['request_id'] = req['request_id']\n"
        "out = Path('report/results.json')\n"
        "out.parent.mkdir(parents=True, exist_ok=True)\n"
        "out.write_text(json.dumps(payload), encoding='utf-8')\n"
        "raise SystemExit(cfg.get('exit_code', 0))\n",
        encoding="utf-8",
    )
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "browser-e2e",
                "command": [sys.executable, "e2e_redacted.py"],
                "scope": "static",
                "paths": ["web/"],
                "redact_output": True,
                "results_json": "report/results.json",
                "selection": True,
            }
        ],
    )
    (tmp_path / "web" / "app.ts").write_text("export const x = 9;\n", encoding="utf-8")
    # Run 1: incomplete subset on exit 0 with secrets in stdout, extra JSON, and case name.
    (tmp_path / "behavior.json").write_text(
        json.dumps(
            {
                "exit_code": 0,
                "payload": {
                    "version": 1,
                    "scope": "focused",
                    "reason": "changed-tests",
                    "selected": [raw_id_1, raw_id_2],
                    "cases": [{"id": raw_id_1, "status": "passed"}],
                    "raw_log": "extra-raw-log-secret",
                },
            }
        ),
        encoding="utf-8",
    )
    report = verify.run_all(tmp_path, "demo", scope="static")
    verify._record(ws, report)
    assert not report.passed

    record_text = verify._records_path(tmp_path, "demo").read_text(encoding="utf-8")
    rendered = verify.render(report)
    brief_text = "\n".join(brief.critic_evidence(ws, [report.seq]))

    # Positive controls: each sink carries the redacted stored identifiers.
    browser_check = next(c for c in report.checks if c.name == "browser-e2e")
    assert browser_check.selection is not None
    stored_selected = browser_check.selection["selected"]
    assert stored_selected[0].startswith(f"{home_repo_path}::")
    assert stored_selected[0] in record_text
    assert stored_selected[1] in rendered
    assert stored_selected[1] in brief_text

    for sink in (record_text, rendered, brief_text):
        for leak in (
            linear_key,
            mac_path,
            stdout_failed,
            stdout_error,
            "top-secret-pw",
            "raw-browser-dom-dump-secret",
            "extra-raw-log-secret",
        ):
            assert leak not in sink


# --- a delivery check carries a covered configured check (AD-541) ----------------

_COVERED_INPUTS = [
    "web/src/",
    "web/generated/schema.d.ts",
    "web/server/",
    "web/seed/data.json",
]


def _write_start_counter(root: Path) -> None:
    """Write a tracked command that adds one line to the ignored file
    `report/starts-<argument>` at each start and exits 1 when
    `report/fail-<argument>` exists."""
    (root / "count_start.py").write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "report = Path('report')\n"
        "report.mkdir(exist_ok=True)\n"
        "with (report / ('starts-' + sys.argv[1])).open('a', encoding='utf-8') as lines:\n"
        "    lines.write('start\\n')\n"
        "if (report / ('fail-' + sys.argv[1])).exists():\n"
        "    raise SystemExit(1)\n",
        encoding="utf-8",
    )
    _write(
        root,
        {
            "web/src/app.ts": "export const app = 1;\n",
            "web/generated/schema.d.ts": "export type Schema = 1;\n",
            "web/server/routes.txt": "GET /\n",
            "web/server/tests/note.txt": "note\n",
            "web/seed/data.json": "{}\n",
        },
    )


def _counting(name: str) -> list[str]:
    return [sys.executable, "count_start.py", name]


def _starts(root: Path, name: str) -> int:
    path = root / "report" / f"starts-{name}"
    return len(path.read_text(encoding="utf-8").splitlines()) if path.is_file() else 0


def _commit_change(root: Path, path: str, text: str, message: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", path], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", message], cwd=root, check=True)


def _advance_target_and_merge(
    root: Path,
    path: str,
    content: str = "changed on the target\n",
    *,
    update_origin: bool = False,
) -> str:
    """Commit a change of `path` on `main`, optionally advance `origin/main`,
    merge it into `demo`, and return the new target commit."""
    subprocess.run(["git", "checkout", "-q", "main"], cwd=root, check=True)
    _commit_change(root, path, content, "target advance")
    target = state.head(root)
    if update_origin:
        subprocess.run(
            ["git", "update-ref", "refs/remotes/origin/main", target], cwd=root, check=True
        )
    subprocess.run(["git", "checkout", "-q", "demo"], cwd=root, check=True)
    subprocess.run(["git", "merge", "-q", "--no-edit", "main"], cwd=root, check=True)
    return target


def test_delivery_check_carries_covered_command_checks_after_unrelated_target_advance(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 6 (AD-541): after the target advances on a path
    that no configured check declares, the next delivery check starts neither
    the commands nor their prerequisites, and each record names the run that
    executed its command."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    _write_start_counter(tmp_path)
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "web-lint",
                "command": _counting("lint"),
                "paths": ["web/src/"],
                "prerequisite": _counting("lint-prerequisite"),
            },
            {
                "name": "web-e2e",
                "command": _counting("e2e"),
                "scope": "final",
                "paths": list(_COVERED_INPUTS),
                "prerequisite": _counting("e2e-prerequisite"),
            },
            # A declared path is part of the tested tree, so the target's
            # change of it gives the second delivery check another tree.
            {"name": "web-docs", "command": _counting("docs"), "paths": ["web/docs/"]},
        ],
    )
    _commit_change(tmp_path, "web/src/app.ts", "export const app = 2;\n", "feature")
    names = ("lint", "lint-prerequisite", "e2e", "e2e-prerequisite")

    first = verify.run_for_merge(ws, target=ws.state["base_commit"])
    assert first.passed
    assert [_starts(tmp_path, name) for name in names] == [1, 1, 1, 1]

    target = _advance_target_and_merge(tmp_path, "web/docs/guide.md")
    second = verify.run_for_merge(ws, target=target)

    assert second.passed and second.final_result == "passed"
    assert second.tree_after != first.tree_after
    assert [_starts(tmp_path, name) for name in names] == [1, 1, 1, 1]
    assert _starts(tmp_path, "docs") == 0
    carried = {c.name: c for c in second.checks if c.name in ("web-lint", "web-e2e")}
    assert {name: c.origin_run for name, c in carried.items()} == {
        "web-lint": first.seq,
        "web-e2e": first.seq,
    }
    assert all(c.passed and c.skipped is None for c in carried.values())
    stored = _verification_runs(tmp_path)[-1]
    assert stored["seq"] == second.seq
    assert {
        c["name"]: (c["origin_run"], "seconds" in c)
        for c in stored["checks"]
        if c["name"] in carried
    } == {"web-lint": (first.seq, False), "web-e2e": (first.seq, False)}


@pytest.mark.parametrize(
    ("changed_on_target", "starts"),
    [
        ("web/src/other.ts", 2),
        ("web/generated/schema.d.ts", 2),
        ("web/server/routes.txt", 2),
        ("web/seed/data.json", 2),
        ("web/server/tests/note.txt", 1),
    ],
    ids=["declared-directory", "generated-api-types", "backend", "seed-data", "excluded"],
)
def test_delivery_check_starts_a_command_check_again_for_each_changed_input(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    changed_on_target: str,
    starts: int,
) -> None:
    """ADLC keep-list items 1, 6 (AD-541): a change of each kind of declared
    input between the two tested trees starts the command again; a change under
    `exclude_paths` does not."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    _write_start_counter(tmp_path)
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "web-e2e",
                "command": _counting("e2e"),
                "scope": "final",
                "paths": list(_COVERED_INPUTS),
                "exclude_paths": ["web/server/tests/"],
            },
            # Its declared path keeps the excluded file in the tested tree.
            {
                "name": "server-tests",
                "command": _counting("server-tests"),
                "paths": ["web/server/tests/"],
            },
        ],
    )
    _commit_change(tmp_path, "web/src/app.ts", "export const app = 2;\n", "feature")
    first = verify.run_for_merge(ws, target=ws.state["base_commit"])
    assert first.passed and _starts(tmp_path, "e2e") == 1

    target = _advance_target_and_merge(tmp_path, changed_on_target)
    second = verify.run_for_merge(ws, target=target)

    assert second.passed
    assert second.tree_after != first.tree_after
    assert _starts(tmp_path, "e2e") == starts
    check = next(c for c in second.checks if c.name == "web-e2e")
    assert check.origin_run == (first.seq if starts == 1 else None)


def test_delivery_check_carries_no_check_that_the_change_set_does_not_select(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 2, 6 (AD-541): a check that only `--full` started
    stays unselected in the delivery check. A carried pass of it would report
    a check that this delivery does not owe, and would put a final check into
    the run, so the next delivery check of the same tree could not reuse it."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    _write_start_counter(tmp_path)
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {"name": "web-lint", "command": _counting("lint"), "paths": ["web/src/"]},
            {"name": "web-docs", "command": _counting("docs"), "paths": ["web/docs/"]},
            {
                "name": "server-e2e",
                "command": _counting("e2e"),
                "scope": "final",
                "paths": ["web/server/"],
            },
        ],
    )
    _commit_change(tmp_path, "web/src/app.ts", "export const app = 2;\n", "feature")
    names = ("lint", "docs", "e2e")

    full = verify.run_with_wait(ws, full=True)
    assert full.passed
    assert [_starts(tmp_path, name) for name in names] == [1, 1, 1]

    first = verify.run_for_merge(ws, target=ws.state["base_commit"])
    assert first.passed and first.reused_from is None
    assert [_starts(tmp_path, name) for name in names] == [1, 1, 1]
    by_name = {check.name: check for check in first.checks}
    # Control: the selected check takes the result of the full run.
    assert by_name["web-lint"].origin_run == full.seq
    assert by_name["web-docs"].skipped is not None
    assert "server-e2e" not in by_name

    second = verify.run_for_merge(ws, target=ws.state["base_commit"])
    assert second.reused_from == first.seq
    assert [_starts(tmp_path, name) for name in names] == [1, 1, 1]


def test_delivery_check_traces_copied_full_run_reused_from_and_refuses_intervening_failure(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 6: a copied `--full` run (`reused_from`
    without check-level `origin_run`) traces back to the executing `--full` run
    for clean reuse and cannot conceal an intervening failing static run on the
    same tree; malformed or unresolvable `reused_from` links refuse coverage."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    _write_start_counter(tmp_path)
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "web-lint",
                "command": _counting("lint"),
                "paths": ["web/src/"],
            },
        ],
    )
    _commit_change(tmp_path, "web/src/app.ts", "export const app = 2;\n", "feature")

    # 1. Clean control: repeated `--full` copies run 1 (`reused_from == full1.seq`
    #    with no check-level `origin_run`); delivery traces back to executing `full1.seq`.
    full1 = verify.run_with_wait(ws, full=True)
    assert full1.passed and full1.reused_from is None
    assert _starts(tmp_path, "lint") == 1

    full2 = verify.run_with_wait(ws, full=True)
    assert full2.passed and full2.reused_from == full1.seq
    assert _starts(tmp_path, "lint") == 1
    assert next(c for c in full2.checks if c.name == "web-lint").origin_run is None

    clean_merge = verify.run_for_merge(ws, target=ws.state["base_commit"])
    assert clean_merge.passed and clean_merge.reused_from is None
    assert _starts(tmp_path, "lint") == 1
    assert (
        next(c for c in clean_merge.checks if c.name == "web-lint").origin_run
        == full1.seq
    )

    # 2. Failure case: `--full` passes, a static `web-lint` fails on the same tree,
    #    then a repeated `--full` copies the first pass (`reused_from == full3.seq`).
    #    Delivery traces through `reused_from`, sees the intervening failure, and
    #    starts `web-lint` fresh.
    _commit_change(tmp_path, "web/src/app.ts", "export const app = 3;\n", "edit 2")
    full3 = verify.run_with_wait(ws, full=True)
    assert full3.passed and full3.reused_from is None
    assert _starts(tmp_path, "lint") == 2

    fail_flag = tmp_path / "report" / "fail-lint"
    fail_flag.write_text("1", encoding="utf-8")
    failed_static = verify.run_with_wait(ws, rerun=True)
    assert not failed_static.passed and failed_static.scope == "static"
    assert failed_static.tree_before == failed_static.tree_after == full3.tree_after
    assert _starts(tmp_path, "lint") == 3
    fail_flag.unlink()

    full4 = verify.run_with_wait(ws, full=True)
    assert full4.passed and full4.reused_from == full3.seq
    assert _starts(tmp_path, "lint") == 3
    assert next(c for c in full4.checks if c.name == "web-lint").origin_run is None

    after_fail_merge = verify.run_for_merge(ws, target=ws.state["base_commit"])
    assert after_fail_merge.passed and after_fail_merge.reused_from is None
    assert _starts(tmp_path, "lint") == 4
    assert (
        next(c for c in after_fail_merge.checks if c.name == "web-lint").origin_run
        is None
    )

    # 3. Unresolvable or malformed `reused_from` on a copied run refuses coverage.
    runs, tree, decision = _delivery_facts(tmp_path, ws.state["base_commit"])
    for bad_reused in (999, "corrupt"):
        broken = json.loads(json.dumps(runs))
        copied = json.loads(json.dumps(broken[-1]))
        copied["seq"] = broken[-1]["seq"] + 1
        copied["reused_from"] = bad_reused
        for check in copied["checks"]:
            check.pop("origin_run", None)
        assert (
            verify._covered_checks(
                tmp_path, [*broken, copied], tree, decision, slug="demo"
            )
            == {}
        )


def _delivery_facts(root: Path, target: str) -> tuple[list[dict[str, Any]], str, affected.Decision]:
    runs, _ = verify._load_records(verify._records_path(root, "demo"))
    decision, _base = affected.decide("demo", root=root, target=target, predict=False)
    return runs, affected.tree_hash(root, "demo"), decision


@pytest.mark.parametrize(("scope", "covered"), [("focused", False), ("full", True)])
def test_delivery_check_compares_the_entry_and_the_selection(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
    covered: bool,
) -> None:
    """ADLC keep-list item 6 (AD-541): a focused result proves only its own
    change set, a result that covered every test proves each request, and a
    changed `.adlc/config.yml` proves no entry."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    command = _write_selection_script(tmp_path)
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "web-e2e",
                "command": list(command),
                "scope": "final",
                "paths": ["web/tests/"],
                "results_json": "report/results.json",
                "selection": True,
            }
        ],
    )
    _commit_change(
        tmp_path, "web/tests/login.spec.ts", "test('signs in', () => 1);\n", "feature"
    )
    case = "web/tests/login.spec.ts::signs in"
    (tmp_path / "behavior.json").write_text(
        json.dumps(
            {
                "exit_code": 0,
                "payload": {
                    "version": 1,
                    "request_id": "__MATCH__",
                    "scope": scope,
                    "reason": "changed-tests" if scope == "focused" else "shared-input",
                    "selected": [case],
                    "cases": [{"id": case, "status": "passed"}],
                },
            }
        ),
        encoding="utf-8",
    )
    target = ws.state["base_commit"]
    # Run once: `_build_check_selection_context` excludes the feature's own
    # workspace (`timeline.md`), so `same_request` is covered immediately.
    early = verify.run_debug_cases(ws, [])
    assert early is not None and early.passed

    same_request = verify._covered_checks(
        tmp_path, *_delivery_facts(tmp_path, target), slug="demo"
    )
    assert "web-e2e" in same_request, "the same tree and change set are covered"

    _commit_change(tmp_path, "web/other.ts", "export const y = 2;\n", "second change")
    runs, tree, decision = _delivery_facts(tmp_path, target)
    assert (
        "web-e2e" in verify._covered_checks(tmp_path, runs, tree, decision, slug="demo")
    ) is covered

    recorded = next(
        c["selection"] for c in runs[-1]["checks"] if c["name"] == "web-e2e"
    )
    every_test = verify._CheckSelectionContext("full", target, tree, None)
    assert verify._selection_covers(recorded, every_test) is covered

    config_path = tmp_path / ".adlc" / "config.yml"
    _commit_change(
        tmp_path,
        ".adlc/config.yml",
        config_path.read_text(encoding="utf-8") + "# another entry changed\n",
        "configuration change",
    )
    assert (
        verify._covered_checks(tmp_path, *_delivery_facts(tmp_path, target), slug="demo")
        == {}
    )


@pytest.mark.parametrize(
    "damage",
    [
        lambda run, check: check.update(returncode=1),
        lambda run, check: check.update(skipped="no answer from the server"),
        lambda run, check: check.update(stopped="interrupted"),
        lambda run, check: run.update(tree_before="0" * 40),
        lambda run, check: run.update(tree_before="f" * 40, tree_after="f" * 40),
        lambda run, check: run.update(tree_before="unknown", tree_after="unknown"),
        lambda run, check: run.pop("tree_after"),
    ],
    ids=[
        "failed",
        "skipped-or-deferred",
        "stopped",
        "tree-changed-during-run",
        "tree-is-no-object",
        "tree-unknown",
        "record-lacks-the-tree",
    ],
)
def test_only_an_executed_pass_on_one_tree_is_carried(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    damage: Callable[[dict[str, Any], dict[str, Any]], Any],
) -> None:
    """ADLC keep-list item 6 (AD-541): the latest final result of a check is
    carried only when its command ran to a pass on one known tree; every other
    record leaves the check to run, without an error."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    _write_start_counter(tmp_path)
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "web-e2e",
                "command": _counting("e2e"),
                "scope": "final",
                "paths": list(_COVERED_INPUTS),
            }
        ],
    )
    _commit_change(tmp_path, "web/src/app.ts", "export const app = 2;\n", "feature")
    target = ws.state["base_commit"]
    assert verify.run_for_merge(ws, target=target).passed
    runs, tree, decision = _delivery_facts(tmp_path, target)
    assert "web-e2e" in verify._covered_checks(tmp_path, runs, tree, decision)

    damaged = json.loads(json.dumps(runs))
    latest = damaged[-1]
    damage(latest, next(c for c in latest["checks"] if c["name"] == "web-e2e"))

    assert verify._covered_checks(tmp_path, damaged, tree, decision) == {}


def test_record_check_keeps_lock_pin_of_its_parent(tmp_path: Path) -> None:
    """Items 6 and 7, AD-637: `./adlc --use-lock-pin verify` started its record
    check without the option, so the release of the checkout judged records
    that the release of the lock accepts."""
    from adlc import runtime

    (tmp_path / ".adlc/local").mkdir(parents=True)
    lock = tmp_path / ".adlc/lock"
    lock.write_text("version=0.1.1\n")
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    with runtime.command(tmp_path, lock_digest=digest):
        assert verify._records_command(tmp_path, "demo") == (
            "./adlc", "--use-lock-pin", "validate", "demo", "--all",
        )
    # Control: a parent that entered without the option keeps the plain command.
    with runtime.command(tmp_path):
        assert verify._records_command(tmp_path, "demo") == (
            "./adlc", "validate", "demo", "--all",
        )


def _init_invalidate_on_fixture(
    root: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    *,
    commands: list[dict[str, Any]],
) -> Workspace:
    """Create a real Git fixture with `web/`, `backend/`, and `.python-version`
    declared python-independent so delivery command checks run end-to-end."""
    ws = _init_selection_git_fixture(
        root,
        git_template,
        clone_repository,
        commands=commands,
    )
    write_fixture_test_map(
        root,
        batch_features=3,
        evening_hour=23,
        overrides={
            "safe_trees": ["web/", "backend/"],
            "safe_root_files": [".python-version", ".unrelated-empty"],
            "reverse_map": {
                "web/": [],
                "backend/": [],
                ".python-version": [],
                ".unrelated-empty": [],
            },
        },
    )
    _write(
        root,
        {
            "web/src/app.ts": "export const app = 1;\n",
            "web/excluded/runtime.json": '{"v": 1}\n',
            "web/excluded/other.json": '{"v": 1}\n',
            "web/docs/guide.md": "guide v1\n",
            "backend/api.py": "API = 1\n",
            "backend/runtime.py": "RUNTIME = 1\n",
            ".python-version": "3.12.7\n",
            ".unrelated-empty": "v1\n",
        },
    )
    subprocess.run(["git", "checkout", "-q", "main"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "invalidate_on fixture"], cwd=root, check=True)
    base_sha = state.head(root)
    subprocess.run(
        ["git", "update-ref", "refs/remotes/origin/main", base_sha],
        cwd=root,
        check=True,
    )
    subprocess.run(["git", "checkout", "-q", "demo"], cwd=root, check=True)
    subprocess.run(["git", "merge", "-q", "--no-edit", "main"], cwd=root, check=True)
    ws.state["base_commit"] = base_sha
    ws.state["history"][0]["base_commit"] = base_sha
    state.save(ws)
    return ws


def test_delivery_reuse_invalidate_on_real_git_fixture(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 6, 7 (AD-676): delivery reuses unaffected checks
    and invalidates checks on changed `invalidate_on` paths — including inside
    `exclude_paths`, no-reader files, moves out of declared directories, and
    deletions — while preserving command/prerequisite start counts, `origin_run`,
    and independent check reuse."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    _write_start_counter(tmp_path)
    ws = _init_invalidate_on_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "web-lint",
                "command": _counting("lint"),
                "paths": ["web/src/"],
                "prerequisite": _counting("lint-prereq"),
            },
            {
                "name": "web-e2e",
                "command": _counting("e2e"),
                "scope": "final",
                "paths": ["web/"],
                "exclude_paths": ["web/excluded/", "web/docs/"],
                "invalidate_on": [
                    "backend/",
                    "web/excluded/runtime.json",
                    ".python-version",
                ],
                "prerequisite": _counting("e2e-prereq"),
            },
            {"name": "web-docs", "command": _counting("docs"), "paths": ["web/docs/"]},
        ],
    )
    _commit_change(tmp_path, "web/src/app.ts", "export const app = 2;\n", "feature edit")
    names = ("lint", "lint-prereq", "e2e", "e2e-prereq")

    # 1. Initial delivery run executes both checks and their prerequisites once.
    first = verify.run_for_merge(ws, target=ws.state["base_commit"])
    assert first.passed
    assert [_starts(tmp_path, n) for n in names] == [1, 1, 1, 1]

    # 2. Unrelated target advance carries both checks with origin_run == first.seq.
    target = _advance_target_and_merge(tmp_path, "web/docs/guide.md")
    second = verify.run_for_merge(ws, target=target)
    assert second.passed and second.tree_after != first.tree_after
    assert [_starts(tmp_path, n) for n in names] == [1, 1, 1, 1]
    assert _starts(tmp_path, "docs") == 0
    assert {
        c.name: c.origin_run
        for c in second.checks
        if c.name in ("web-lint", "web-e2e")
    } == {"web-lint": first.seq, "web-e2e": first.seq}

    # 3. Excluded path NOT in `invalidate_on` still reuses and preserves first.seq.
    target = _advance_target_and_merge(tmp_path, "web/excluded/other.json")
    third = verify.run_for_merge(ws, target=target)
    assert third.passed
    assert [_starts(tmp_path, n) for n in names] == [1, 1, 1, 1]
    assert {
        c.name: c.origin_run
        for c in third.checks
        if c.name in ("web-lint", "web-e2e")
    } == {"web-lint": first.seq, "web-e2e": first.seq}

    # 4. Changed runtime dependency invalidates web-e2e while keeping web-lint carried.
    target = _advance_target_and_merge(tmp_path, "backend/api.py")
    fourth = verify.run_for_merge(ws, target=target)
    assert fourth.passed
    assert [_starts(tmp_path, n) for n in names] == [1, 1, 2, 2]
    by_name = {c.name: c for c in fourth.checks}
    assert by_name["web-lint"].origin_run == first.seq
    assert by_name["web-e2e"].origin_run is None

    # 5. Excluded-but-explicit `invalidate_on` path still prevents reuse.
    target = _advance_target_and_merge(tmp_path, "web/excluded/runtime.json")
    fifth = verify.run_for_merge(ws, target=target)
    assert fifth.passed and fifth.tree_after != fourth.tree_after
    assert [_starts(tmp_path, n) for n in names] == [1, 1, 3, 3]
    by_name = {c.name: c for c in fifth.checks}
    assert by_name["web-lint"].origin_run == first.seq
    assert by_name["web-e2e"].origin_run is None

    # 6. Changed no-reader dependency (`.python-version`) invalidates web-e2e.
    target = _advance_target_and_merge(tmp_path, ".python-version")
    sixth = verify.run_for_merge(ws, target=target)
    assert sixth.passed and sixth.tree_after != fifth.tree_after
    assert [_starts(tmp_path, n) for n in names] == [1, 1, 4, 4]
    by_name = {c.name: c for c in sixth.checks}
    assert by_name["web-lint"].origin_run == first.seq
    assert by_name["web-e2e"].origin_run is None

    # 7. Move out of declared `invalidate_on` directory invalidates web-e2e (both sides).
    subprocess.run(["git", "checkout", "-q", "main"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "mv", "backend/runtime.py", "web/docs/runtime.py"],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(["git", "commit", "-qm", "move out of backend"], cwd=tmp_path, check=True)
    target = state.head(tmp_path)
    subprocess.run(["git", "checkout", "-q", "demo"], cwd=tmp_path, check=True)
    subprocess.run(["git", "merge", "-q", "--no-edit", "main"], cwd=tmp_path, check=True)
    seventh = verify.run_for_merge(ws, target=target)
    assert seventh.passed
    assert [_starts(tmp_path, n) for n in names] == [1, 1, 5, 5]
    by_name = {c.name: c for c in seventh.checks}
    assert by_name["web-lint"].origin_run == first.seq
    assert by_name["web-e2e"].origin_run is None

    # 8. Deletion inside `invalidate_on` directory invalidates web-e2e.
    subprocess.run(["git", "checkout", "-q", "main"], cwd=tmp_path, check=True)
    subprocess.run(["git", "rm", "-q", "backend/api.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "delete backend file"], cwd=tmp_path, check=True)
    target = state.head(tmp_path)
    subprocess.run(["git", "checkout", "-q", "demo"], cwd=tmp_path, check=True)
    subprocess.run(["git", "merge", "-q", "--no-edit", "main"], cwd=tmp_path, check=True)
    eighth = verify.run_for_merge(ws, target=target)
    assert eighth.passed
    assert [_starts(tmp_path, n) for n in names] == [1, 1, 6, 6]
    by_name = {c.name: c for c in eighth.checks}
    assert by_name["web-lint"].origin_run == first.seq
    assert by_name["web-e2e"].origin_run is None


def test_invalidate_on_preserves_selection_request_and_regression_detection(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 6, 7 (AD-676): invalidating a `selection: true`
    check preserves the feature's `ADLC_CHECK_INPUT` request on rerun, refuses
    reuse after a no-reader `invalidate_on` change, and prevents
    `regression.history` from marking `main` covered after that change."""
    from adlc import regression

    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    monkeypatch.setenv("SEL_READY", "1")
    script_cmd = _write_selection_script(tmp_path)
    ws = _init_invalidate_on_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "browser-e2e",
                "command": list(script_cmd),
                "scope": "final",
                "paths": ["web/tests/"],
                "invalidate_on": ["backend/", ".python-version"],
                "requires": {"env": ["SEL_READY"]},
                "results_json": "report/results.json",
                "selection": True,
            },
            {"name": "web-docs", "command": ["echo", "docs"], "paths": ["web/docs/"]},
        ],
    )
    _commit_change(
        tmp_path,
        "web/tests/login.spec.ts",
        "test('signs in', () => 2);\n",
        "feature spec",
    )
    case = "web/tests/login.spec.ts::signs in"
    full_payload = {
        "version": 1,
        "request_id": "__MATCH__",
        "scope": "full",
        "reason": "changed-tests",
        "selected": [case],
        "cases": [{"id": case, "status": "passed"}],
    }
    (tmp_path / "behavior.json").write_text(
        json.dumps({"exit_code": 0, "payload": full_payload}), encoding="utf-8"
    )

    # The first run writes the workspace timeline and lock; run twice so the
    # baseline change set is already settled before comparing rerun inputs.
    assert verify.run_for_merge(ws, target=ws.state["base_commit"]).passed
    first = verify.run_for_merge(ws, target=ws.state["base_commit"])
    assert first.passed
    first_input = json.loads((tmp_path / "seen_input.json").read_text(encoding="utf-8"))
    assert first_input["mode"] == "full" and first_input["changed_paths"] is None

    # Target change to `invalidate_on` reruns with the feature's preserved request.
    target = _advance_target_and_merge(tmp_path, "backend/api.py")
    second = verify.run_for_merge(ws, target=target)
    assert second.passed
    second_check = next(c for c in second.checks if c.name == "browser-e2e")
    assert second_check.origin_run is None
    second_input = json.loads((tmp_path / "seen_input.json").read_text(encoding="utf-8"))
    assert second_input["mode"] == "full"
    assert second_input["baseline"] == target
    assert second_input["changed_paths"] == first_input["changed_paths"]

    # Unrelated target advance carries second.seq (control for `.python-version` refusal).
    target = _advance_target_and_merge(tmp_path, "web/docs/guide.md")
    third = verify.run_for_merge(ws, target=target)
    assert third.passed
    third_check = next(c for c in third.checks if c.name == "browser-e2e")
    assert third_check.origin_run == second.seq

    target = _advance_target_and_merge(tmp_path, ".python-version")
    assert verify._covered_checks(tmp_path, *_delivery_facts(tmp_path, target)) == {}

    # `regression.history` treats an unrelated no-reader file on main as covered,
    # and a no-reader `invalidate_on` file (`.python-version`) as not covered.
    subprocess.run(["git", "checkout", "-q", "main"], cwd=tmp_path, check=True)
    tested_main = state.head(tmp_path)
    note_line = regression.Attempt(
        commit=tested_main,
        result="passed",
        started="2026-12-14T00:00:00Z",
        finished="2026-12-14T00:01:00Z",
        address="test-machine",
        suites={
            suite: regression.SuiteResult("finished", {"passed": 1}, ())
            for suite in verify.SUITES
        },
        not_run=(),
    ).line()
    subprocess.run(
        [
            "git",
            "notes",
            f"--ref={regression.ORIGIN_NOTES_REF}",
            "add",
            "-f",
            "-m",
            note_line,
            tested_main,
        ],
        cwd=tmp_path,
        check=True,
    )
    monkeypatch.setattr(regression, "_fetch_from_origin", lambda *_a, **_kw: None)
    _commit_change(tmp_path, ".unrelated-empty", "v2\n", "inert main")
    inert_main = state.head(tmp_path)
    subprocess.run(
        ["git", "update-ref", "refs/remotes/origin/main", inert_main],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(
        ["git", "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
        cwd=tmp_path,
        check=True,
    )
    found_inert, _ = regression.history(tmp_path)
    assert found_inert.covered is True

    _commit_change(tmp_path, ".python-version", "3.12.9\n", "runtime main")
    runtime_main = state.head(tmp_path)
    subprocess.run(
        ["git", "update-ref", "refs/remotes/origin/main", runtime_main],
        cwd=tmp_path,
        check=True,
    )
    found_runtime, _ = regression.history(tmp_path)
    assert found_runtime.covered is False


# --- review verification check reuse (AD-650) -----------------------------------


def _write_counting_selection_script(
    root: Path, counter_name: str = "browser", filename: str = "run_browser_sel.py"
) -> tuple[str, ...]:
    """Write a `selection: true` check script that counts starts in `report/starts-<name>`."""
    (root / filename).write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        f"out_count = Path('report') / 'starts-{counter_name}'\n"
        "out_count.parent.mkdir(parents=True, exist_ok=True)\n"
        "with out_count.open('a', encoding='utf-8') as fh:\n"
        "    fh.write('start\\n')\n"
        "req = json.loads(Path(os.environ['ADLC_CHECK_INPUT']).read_text(encoding='utf-8'))\n"
        "Path('seen_input.json').write_text(json.dumps(req), encoding='utf-8')\n"
        "cfg = json.loads(Path('behavior.json').read_text(encoding='utf-8'))\n"
        "out = Path('report/results.json')\n"
        "out.parent.mkdir(parents=True, exist_ok=True)\n"
        "if 'payload' in cfg:\n"
        "    payload = dict(cfg['payload'])\n"
        "    if payload.get('request_id') == '__MATCH__':\n"
        "        payload['request_id'] = req['request_id']\n"
        "    out.write_text(json.dumps(payload), encoding='utf-8')\n"
        "raise SystemExit(cfg.get('exit_code', 0))\n",
        encoding="utf-8",
    )
    return (sys.executable, filename)


def _set_open_stage(ws: Workspace, stage: str, run_seq: int) -> Workspace:
    """Switch the fixture's single open execution run to `(stage, run_seq)`."""
    current = state.load(ws.root, ws.slug)
    current.state["execution"] = [
        {
            "seq": run_seq,
            "kind": "run",
            "stage": stage,
            "started": "2026-12-15T00:00:00Z",
            "ended": None,
            "tool": "antigravity",
        }
    ]
    state.save(current)
    return state.load(ws.root, ws.slug)


def _spy_heavy_run_held(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Count every `heavy_run.held` lock entry while running the real context manager."""
    entries: list[str] = []
    real_held = heavy_run.held

    @contextlib.contextmanager
    def tracked(command: str, slug: str, **kwargs: Any):
        entries.append(command)
        with real_held(command, slug, **kwargs) as waited:
            yield waited

    monkeypatch.setattr(heavy_run, "held", tracked)
    return entries


def _init_review_reuse_fixture(
    root: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    *,
    with_python: bool = True,
    unit_lock: str = "machine",
    browser_scope: str = "focused",
) -> tuple[Workspace, dict[str, Any]]:
    """Build a real Git fixture with `browser-e2e` (`scope: final`, `selection: true`,
    `lock: machine`) and optional real pytest unit modules."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("DEBUG", raising=False)
    clone_repository(git_template, root)
    _write_start_counter(root)
    browser_cmd = _write_counting_selection_script(root, "browser")
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    (root / ".gitignore").write_text(
        ".adlc/local/\n.adlc-locks/\n.adlc-cache/\nreport/\nseen_input.json\nbehavior.json\n"
        "__pycache__/\n.pytest_cache/\n",
        encoding="utf-8",
    )
    (root / "web" / "tests").mkdir(parents=True, exist_ok=True)
    (root / "web" / "app.ts").write_text("export const x = 1;\n", encoding="utf-8")
    (root / "web" / "tests" / "login.spec.ts").write_text(
        "test('signs in', () => {});\n", encoding="utf-8"
    )
    (root / "backend").mkdir(parents=True, exist_ok=True)
    (root / "backend" / "api.py").write_text("API_V = 1\n", encoding="utf-8")
    (root / ".python-version").write_text("3.12.8\n", encoding="utf-8")
    (root / "web" / "docs").mkdir(parents=True, exist_ok=True)
    (root / "web" / "docs" / "guide.md").write_text("guide\n", encoding="utf-8")

    overrides: dict[str, Any] = {
        "safe_trees": ["web/"],
        "safe_root_files": [".python-version"],
        "reverse_map": {"web/": [], ".python-version": [], "backend/api.py": []},
    }
    if with_python:
        unit_dir = root / "backend" / "tests" / "unit"
        unit_dir.mkdir(parents=True, exist_ok=True)
        (unit_dir / "test_app.py").write_text(
            "def test_ok():\n    assert True\n", encoding="utf-8"
        )
        (unit_dir / "test_extra.py").write_text(
            "def test_extra_reader():\n    assert True\n", encoding="utf-8"
        )
        overrides.update(
            {
                "test_trees": ["backend/tests/"],
                "source_trees": ["backend/"],
            }
        )
        overrides["reverse_map"]["backend/api.py"] = [
            "backend/tests/unit/test_app.py"
        ]
    write_fixture_test_map(root, batch_features=3, evening_hour=23, overrides=overrides)
    _write_checks_config(
        root,
        commands=[
            {
                "name": "browser-e2e",
                "command": list(browser_cmd),
                "scope": "final",
                "paths": ["web/"],
                "exclude_paths": ["web/docs/"],
                "invalidate_on": ["backend/api.py", ".python-version"],
                "prerequisite": _counting("browser-prereq"),
                "results_json": "report/results.json",
                "selection": True,
                "lock": "machine",
            },
            {
                "name": "web-docs",
                "command": _counting("docs"),
                "paths": ["web/docs/"],
            },
        ],
        pytest_suites={
            "unit": {"config_file": "pyproject.toml", "lock": unit_lock}
        },
    )
    subprocess.run(["git", "checkout", "-qB", "main"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "fixture base"], cwd=root, check=True)
    base_sha = state.head(root)
    for argv in (
        ["update-ref", "refs/remotes/origin/main", base_sha],
        ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
    ):
        subprocess.run(["git", *argv], cwd=root, check=True)
    subprocess.run(["git", "checkout", "-qb", "demo"], cwd=root, check=True)
    ws = state.create(root, "demo", "2026-12-15T00:00:00Z")
    ws.state["base_commit"] = base_sha
    ws.state["base_branch"] = "main"
    ws.state["risk"] = "low"
    ws.state["workflow"] = {"route": "plan", "stops": "no-stops"}
    ws.state["history"].append(
        {
            "seq": 1,
            "stage": "specification",
            "started": "2026-12-15T00:00:00Z",
            "finished": "2026-12-15T00:01:00Z",
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "high",
            "base_commit": base_sha,
            "verdict": "complete",
            "notes": "fixture specification",
        }
    )
    ws.state["execution"] = [
        {
            "seq": 2,
            "kind": "run",
            "stage": "implement",
            "started": "2026-12-15T00:02:00Z",
            "ended": None,
            "tool": "antigravity",
        }
    ]
    state.save(ws)
    ws = state.load(root, "demo")
    # Seed a current reach map so missing-map fallback does not expand unrelated modules.
    reach.write(
        root,
        reach.ReachMap(
            head=base_sha,
            recorded="2026-12-15T00:00:00Z",
            modules=(
                {"backend/tests/unit/test_app.py": frozenset({"backend/api.py"})}
                if with_python
                else {}
            ),
        ),
    )
    case = "web/tests/login.spec.ts::signs in"
    behavior = {
        "exit_code": 0,
        "payload": {
            "version": 1,
            "request_id": "__MATCH__",
            "scope": browser_scope,
            "reason": "changed-tests" if browser_scope == "focused" else "shared-input",
            "selected": [case],
            "cases": [{"id": case, "status": "passed"}],
        },
    }
    (root / "behavior.json").write_text(json.dumps(behavior), encoding="utf-8")
    _commit_change(root, "web/app.ts", "export const x = 2;\n", "feature web edit")
    if with_python:
        _commit_change(
            root,
            "backend/tests/unit/test_app.py",
            "def test_ok():\n    assert 1 + 1 == 2\n",
            "feature python test edit",
        )
    return state.load(root, "demo"), behavior


def _write_worker_session_state(root: Path, slug: str, stage: str) -> None:
    """Materialize `.adlc/local/bin/adlc` and `.adlc/local/state.json` so
    `adlc_pytest_plugin.py` enforces worker-session direct-pytest checks."""
    adlc_bin = root / ".adlc" / "local" / "bin" / "adlc"
    adlc_bin.parent.mkdir(parents=True, exist_ok=True)
    adlc_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    adlc_bin.chmod(0o755)
    (root / ".adlc" / "local" / "state.json").write_text(
        json.dumps(
            {
                "slug": slug,
                "branch": slug,
                "open_stage": stage,
                "open_tool": "codex",
                "features_dir": "docs/features",
            }
        ),
        encoding="utf-8",
    )


def test_review_retry_reuses_feature_browser_pass_without_queue_or_rerun(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 6, 7 (AD-650, LT-1181): retrying critic launch on an
    unchanged tree inside a worker session after a passing `--feature` run
    reuses that run without re-queuing, re-collecting, or re-executing
    `browser-e2e`, and preserves traceable critic evidence."""
    from adlc import lead

    ws, _ = _init_review_reuse_fixture(tmp_path, git_template, clone_repository, monkeypatch)
    ws = _set_open_stage(ws, "code-review", 26)
    _write_worker_session_state(tmp_path, "demo", "code-review")
    monkeypatch.setenv("CODEX_THREAD_ID", "lt-1181-worker-thread")
    held_calls = _spy_heavy_run_held(monkeypatch)

    first = verify.run_debug_cases(ws, [], feature=True)
    assert first is not None and first.passed and first.result == "passed"
    assert first.required_selection_complete is True
    assert first.reused_from is None
    assert _starts(tmp_path, "browser") == 1
    assert _starts(tmp_path, "browser-prereq") == 1
    assert len(held_calls) == 1

    # Simulate retry after failed launch in the same open code-review run.
    retry = verify.run_debug_cases(state.load(tmp_path, "demo"), [], feature=True)
    assert retry is not None and retry.passed and retry.result == "passed"
    assert retry.required_selection_complete is True
    assert retry.reused_from == first.seq
    assert retry.waited_seconds is None
    assert _starts(tmp_path, "browser") == 1
    assert _starts(tmp_path, "browser-prereq") == 1
    assert len(held_calls) == 1
    retry_browser = next(c for c in retry.checks if c.name == "browser-e2e")
    assert retry_browser.origin_run == first.seq
    assert retry_browser.seconds is None
    assert retry_browser.selection is not None and retry_browser.selection["status"] == "valid"

    # A second critic stage on the same tree also reuses without chaining `reused_from`.
    sec_ws = _set_open_stage(ws, "code-security-review", 27)
    _write_worker_session_state(tmp_path, "demo", "code-security-review")
    sec = verify.run_debug_cases(sec_ws, [], feature=True)
    assert sec is not None and sec.passed and sec.reused_from == first.seq
    assert _starts(tmp_path, "browser") == 1
    assert _starts(tmp_path, "browser-prereq") == 1
    assert len(held_calls) == 1
    sec_browser = next(c for c in sec.checks if c.name == "browser-e2e")
    assert sec_browser.origin_run == first.seq

    # Bound critic evidence and review-evidence verification accept the reused runs.
    child_review = {
        "stage": "code-review",
        "run_seq": 26,
        "verification_runs": [retry.seq],
    }
    evidence = lead.check_review_evidence(state.load(tmp_path, "demo"), child_review, "ship")
    assert evidence == [{"seq": retry.seq, "scope": "debug", "result": "passed"}]
    rendered_brief = "\n".join(brief.critic_evidence(state.load(tmp_path, "demo"), [retry.seq]))
    assert "browser-e2e" in rendered_brief
    assert "selected=1" in rendered_brief


def test_author_to_critic_transition_reuses_browser_for_implement_resolve_and_differing_python(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 6, 7 (AD-650, LT-1342, LT-1307): critic launch after
    `implement` or `resolve` carries equivalent passing `browser-e2e` evidence
    with 0 redundant browser starts or queue entries for covered work, while
    running outstanding Python cases normally and keeping `resolve` unskipped."""
    from adlc import lead

    ws, _ = _init_review_reuse_fixture(
        tmp_path, git_template, clone_repository, monkeypatch, unit_lock="none"
    )
    held_calls = _spy_heavy_run_held(monkeypatch)

    # 1. Implement runs Python + browser-e2e (browser uses `lock: machine`, so 1 queue entry).
    impl = verify.run_debug_cases(ws, [], feature=False)
    assert impl is not None and impl.passed and impl.result == "passed"
    assert _starts(tmp_path, "browser") == 1
    assert _starts(tmp_path, "browser-prereq") == 1
    assert len(held_calls) == 1

    # 2. First code-review launch on unchanged tree: Python retained, browser carried -> 0 starts, 0 queue.
    review_ws = _set_open_stage(ws, "code-review", 2)
    review = verify.run_debug_cases(review_ws, [], feature=True)
    assert review is not None and review.passed and review.result == "passed"
    assert review.required_selection_complete is True
    assert review.reused_from is None
    assert review.waited_seconds is None
    assert _starts(tmp_path, "browser") == 1
    assert _starts(tmp_path, "browser-prereq") == 1
    assert len(held_calls) == 1
    review_browser = next(c for c in review.checks if c.name == "browser-e2e")
    assert review_browser.origin_run == impl.seq
    assert review_browser.seconds is None
    assert review_browser.selection is not None and review_browser.selection["status"] == "valid"

    evidence = lead.check_review_evidence(
        review_ws, {"stage": "code-review", "run_seq": 2, "verification_runs": [review.seq]}, "ship"
    )
    assert evidence == [{"seq": review.seq, "scope": "debug", "result": "passed"}]
    brief_text = "\n".join(brief.critic_evidence(review_ws, [review.seq]))
    assert "browser-e2e" in brief_text and "selected=1" in brief_text

    # 3. Differing Python selection: critic adds an unrun reader module; Python executes, browser stays carried.
    extra = "backend/tests/unit/test_extra.py"
    review_extra = verify.run_debug_cases(review_ws, [extra], feature=True)
    assert review_extra is not None and review_extra.passed and review_extra.result == "passed"
    assert _starts(tmp_path, "browser") == 1
    assert _starts(tmp_path, "browser-prereq") == 1
    assert len(held_calls) == 1  # unit has lock: none and browser-e2e was carried
    extra_case = review_extra.suites["unit"]["cases"][f"{extra}::test_extra_reader"]
    assert extra_case["outcome"] == "passed" and not extra_case.get("retained")
    extra_browser = next(c for c in review_extra.checks if c.name == "browser-e2e")
    assert extra_browser.origin_run == impl.seq

    # 4. Resolve edits web code and executes browser-e2e; repeating resolve
    #    without `--rerun` carries that pass, while `--rerun` forces execution.
    resolve_ws = _set_open_stage(ws, "resolve", 3)
    _commit_change(tmp_path, "web/app.ts", "export const x = 3;\n", "resolve fix")
    res_first = verify.run_debug_cases(resolve_ws, [], feature=False)
    assert res_first is not None and res_first.passed
    assert _starts(tmp_path, "browser") == 2
    assert len(held_calls) == 2

    res_second = verify.run_debug_cases(resolve_ws, [], feature=False)
    assert res_second is not None and res_second.passed
    assert _starts(tmp_path, "browser") == 2
    assert len(held_calls) == 2
    res_second_browser = next(c for c in res_second.checks if c.name == "browser-e2e")
    assert res_second_browser.origin_run == res_first.seq

    res_forced = verify.run_debug_cases(resolve_ws, [], feature=False, rerun=True)
    assert res_forced is not None and res_forced.passed
    assert _starts(tmp_path, "browser") == 3
    assert len(held_calls) == 3

    # 5. Next code-review after resolve carries resolve's latest browser pass without queuing.
    review2_ws = _set_open_stage(ws, "code-review", 4)
    review2 = verify.run_debug_cases(review2_ws, [], feature=True)
    assert review2 is not None and review2.passed and review2.result == "passed"
    assert _starts(tmp_path, "browser") == 3
    assert len(held_calls) == 3
    review2_browser = next(c for c in review2.checks if c.name == "browser-e2e")
    assert review2_browser.origin_run == res_forced.seq


def test_review_check_reuse_for_zero_python_change_without_queue(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 6, 7 (AD-650): a python-independent web change
    reuses `browser-e2e` across author-to-critic and critic retry with 0
    redundant browser starts and 0 queue entries."""
    ws, _ = _init_review_reuse_fixture(
        tmp_path, git_template, clone_repository, monkeypatch, with_python=False
    )
    held_calls = _spy_heavy_run_held(monkeypatch)

    impl = verify.run_debug_cases(ws, [], feature=False)
    assert impl is not None and impl.passed
    assert _starts(tmp_path, "browser") == 1
    assert len(held_calls) == 1

    review_ws = _set_open_stage(ws, "code-review", 2)
    review = verify.run_debug_cases(review_ws, [], feature=True)
    assert review is not None and review.passed and review.required_selection_complete is True
    assert _starts(tmp_path, "browser") == 1
    assert _starts(tmp_path, "browser-prereq") == 1
    assert len(held_calls) == 1
    assert next(c for c in review.checks if c.name == "browser-e2e").origin_run == impl.seq

    retry = verify.run_debug_cases(review_ws, [], feature=True)
    assert retry is not None and retry.passed and retry.reused_from == review.seq
    assert _starts(tmp_path, "browser") == 1
    assert len(held_calls) == 1
    assert next(c for c in retry.checks if c.name == "browser-e2e").origin_run == impl.seq


@pytest.mark.parametrize(
    "condition",
    [
        "missing_fingerprint",
        "missing_policy",
        "paths_changed",
        "invalidate_on_changed",
        "no_reader_invalidate_on_changed",
        "config_changed",
        "test_map_changed",
        "source_tree_drift",
        "baseline_changed",
        "prior_failed",
        "prior_skipped",
        "prior_stopped",
        "selection_invalid",
        "selection_failed_case",
        "selection_mismatched_focused",
        "later_check_failure",
        "later_final_python_failure",
        "env_changed",
        "caller_env_override",
        "source_env_override",
        "explicit_rerun",
    ],
)
def test_review_check_reuse_refuses_stale_failed_partial_or_incompatible_evidence(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    condition: str,
) -> None:
    """ADLC keep-list item 6 (AD-650 refusal proof): after confirming reuse
    succeeds on the unchanged control state, every stale, failed, partial,
    incompatible, environment-changed, or explicit-rerun condition forces
    re-execution rather than a false pass."""
    ws, _ = _init_review_reuse_fixture(tmp_path, git_template, clone_repository, monkeypatch)
    review_ws = _set_open_stage(ws, "code-review", 2)

    first = verify.run_debug_cases(review_ws, [], feature=True)
    assert first is not None and first.passed
    assert _starts(tmp_path, "browser") == 1

    # Positive control: unchanged state reuses run 1 with 0 new browser starts.
    control_run = verify.run_debug_cases(review_ws, [], feature=True)
    assert control_run is not None and control_run.reused_from == first.seq
    assert _starts(tmp_path, "browser") == 1

    records_path = verify._records_path(tmp_path, "demo")
    runs, _ = verify._load_records(records_path)
    rerun_flag = False
    call_env: dict[str, str] | None = None
    expect_browser_rerun = True

    if condition == "missing_fingerprint":
        for entry in runs:
            for check in entry.get("checks") or []:
                check.pop("execution_fingerprint", None)
        verify._save_records(records_path, runs)
    elif condition == "missing_policy":
        for entry in runs:
            entry.pop("policy", None)
        verify._save_records(records_path, runs)
        # Whole-run reuse must refuse, while per-check `execution_fingerprint` still holds.
        expect_browser_rerun = False
    elif condition == "paths_changed":
        _commit_change(tmp_path, "web/app.ts", "export const x = 99;\n", "edit web")
    elif condition == "invalidate_on_changed":
        _commit_change(tmp_path, "backend/api.py", "API_V = 2\n", "edit api")
    elif condition == "no_reader_invalidate_on_changed":
        _commit_change(tmp_path, ".python-version", "3.12.9\n", "edit python version")
    elif condition == "config_changed":
        cfg = tmp_path / ".adlc" / "config.yml"
        _commit_change(
            tmp_path,
            ".adlc/config.yml",
            cfg.read_text(encoding="utf-8") + "# changed\n",
            "edit config",
        )
    elif condition == "test_map_changed":
        tmap = tmp_path / ".adlc" / "test-map.yml"
        _commit_change(
            tmp_path,
            ".adlc/test-map.yml",
            tmap.read_text(encoding="utf-8") + "# changed\n",
            "edit test-map",
        )
    elif condition == "source_tree_drift":
        for entry in runs:
            entry["tree_before"] = "0" * 40
        verify._save_records(records_path, runs)
    elif condition == "baseline_changed":
        _advance_target_and_merge(tmp_path, "web/docs/guide.md")
    elif condition == "prior_failed":
        for entry in runs:
            for check in entry.get("checks") or []:
                if check.get("name") == "browser-e2e":
                    check["returncode"] = 1
        verify._save_records(records_path, runs)
    elif condition == "prior_skipped":
        for entry in runs:
            for check in entry.get("checks") or []:
                if check.get("name") == "browser-e2e":
                    check["skipped"] = "deferred"
        verify._save_records(records_path, runs)
    elif condition == "prior_stopped":
        for entry in runs:
            for check in entry.get("checks") or []:
                if check.get("name") == "browser-e2e":
                    check["stopped"] = "interrupted"
        verify._save_records(records_path, runs)
    elif condition == "selection_invalid":
        for entry in runs:
            for check in entry.get("checks") or []:
                if check.get("name") == "browser-e2e":
                    check["selection"]["status"] = "incomplete"
        verify._save_records(records_path, runs)
    elif condition == "selection_failed_case":
        for entry in runs:
            for check in entry.get("checks") or []:
                if check.get("name") == "browser-e2e":
                    check["selection"]["cases"][0]["status"] = "failed"
        verify._save_records(records_path, runs)
    elif condition == "selection_mismatched_focused":
        for entry in runs:
            for check in entry.get("checks") or []:
                if check.get("name") == "browser-e2e":
                    check["selection"]["changed_paths_sha256"] = "0" * 64
        verify._save_records(records_path, runs)
    elif condition == "later_check_failure":
        later = json.loads(json.dumps(runs[0]))
        later["seq"] = runs[-1]["seq"] + 1
        later["feature_reader_modules"] = None
        later["passed"] = False
        later["result"] = "failed"
        for check in later["checks"]:
            if check.get("name") == "browser-e2e":
                check["returncode"] = 1
        verify._save_records(records_path, [*runs, later])
    elif condition == "later_final_python_failure":
        later = json.loads(json.dumps(runs[0]))
        later["seq"] = runs[-1]["seq"] + 1
        later["scope"] = "final"
        later["final_result"] = "failed"
        later["passed"] = False
        later["checks"] = []
        later["suites"]["unit"]["cases"]["backend/tests/unit/test_extra.py::test_extra_reader"] = {
            "outcome": "failed",
            "origin_run": later["seq"],
            "origin_tree": later["tree_after"],
        }
        verify._save_records(records_path, [*runs, later])
        expect_browser_rerun = False
    elif condition == "env_changed":
        monkeypatch.setenv("ENVIRONMENT", "staging")
    elif condition == "caller_env_override":
        call_env = {"ADLC_REVIEW_TEST": "1"}
    elif condition == "source_env_override":
        for entry in runs:
            entry["environment"] = {"ADLC_REVIEW_TEST": "1"}
        verify._save_records(records_path, runs)
    elif condition == "explicit_rerun":
        rerun_flag = True

    after = verify.run_debug_cases(
        state.load(tmp_path, "demo"),
        [],
        feature=True,
        rerun=rerun_flag,
        environment=call_env,
    )
    assert after is not None and after.reused_from is None
    if expect_browser_rerun:
        assert _starts(tmp_path, "browser") == 2
        browser_check = next(c for c in after.checks if c.name == "browser-e2e")
        assert browser_check.origin_run is None
    else:
        assert _starts(tmp_path, "browser") == 1


def test_concurrent_record_write_during_wait_keeps_delivery_carry_and_rechecks_review(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 6 (AD-650 F2): a concurrent static verification write
    during delivery queue wait must not drop delivery's carried `browser-e2e`
    check, while a concurrent failing `browser-e2e` write during review wait
    must invalidate review's carried check and execute it."""
    ws, _ = _init_review_reuse_fixture(
        tmp_path,
        git_template,
        clone_repository,
        monkeypatch,
        with_python=True,
        browser_scope="full",
    )
    first_merge = verify.run_for_merge(ws, target=ws.state["base_commit"])
    assert first_merge.passed and first_merge.final_result == "passed"
    assert _starts(tmp_path, "browser") == 1

    # Edit only an unrelated Python unit test so delivery carries `browser-e2e`
    # while still entering `heavy_run.held` to run the changed Python test.
    _commit_change(
        tmp_path,
        "backend/tests/unit/test_app.py",
        "def test_ok():\n    assert 2 + 2 == 4\n",
        "edit unrelated python test",
    )
    real_held = heavy_run.held
    delivery_injected = False

    @contextlib.contextmanager
    def held_with_static_write(command: str, slug: str, **kwargs: Any):
        nonlocal delivery_injected
        if not delivery_injected:
            delivery_injected = True
            static_report = verify.run_with_wait(state.load(tmp_path, "demo"))
            assert static_report.passed
        with real_held(command, slug, **kwargs) as waited:
            yield waited

    monkeypatch.setattr(heavy_run, "held", held_with_static_write)
    second_merge = verify.run_for_merge(
        state.load(tmp_path, "demo"), target=ws.state["base_commit"]
    )
    assert delivery_injected
    assert second_merge.passed and second_merge.final_result == "passed"
    assert _starts(tmp_path, "browser") == 1
    carried_merge = next(c for c in second_merge.checks if c.name == "browser-e2e")
    assert carried_merge.origin_run == first_merge.seq

    # Now verify the review path invalidates its carried check when a concurrent
    # failing `browser-e2e` record lands during wait.
    monkeypatch.setattr(heavy_run, "held", real_held)
    _commit_change(tmp_path, "web/app.ts", "export const x = 5;\n", "edit web for review")
    author_run = verify.run_debug_cases(state.load(tmp_path, "demo"), [], feature=False)
    assert author_run is not None and author_run.passed
    assert _starts(tmp_path, "browser") == 2

    review_ws = _set_open_stage(state.load(tmp_path, "demo"), "code-review", 3)
    records_path = verify._records_path(tmp_path, "demo")
    review_injected = False

    @contextlib.contextmanager
    def held_with_failing_browser_write(command: str, slug: str, **kwargs: Any):
        nonlocal review_injected
        if not review_injected:
            review_injected = True
            runs, _ = verify._load_records(records_path)
            failing = json.loads(json.dumps(runs[-1]))
            failing["seq"] = runs[-1]["seq"] + 1
            failing["passed"] = False
            failing["result"] = "failed"
            for check in failing.get("checks") or []:
                if check.get("name") == "browser-e2e":
                    check["returncode"] = 1
            verify._save_records(records_path, [*runs, failing])
        with real_held(command, slug, **kwargs) as waited:
            yield waited

    monkeypatch.setattr(heavy_run, "held", held_with_failing_browser_write)
    review_run = verify.run_debug_cases(
        review_ws, ["backend/tests/unit/test_extra.py"], feature=True
    )
    assert review_injected
    assert review_run is not None and review_run.passed
    assert _starts(tmp_path, "browser") == 3
    review_browser = next(c for c in review_run.checks if c.name == "browser-e2e")
    assert review_browser.origin_run is None


def test_exclude_paths_pattern_skips_check_and_preserves_invalidate_on_precedence(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 6, 7 (AD-689): configuring an exclusion pattern
    such as `frontend/src/**/*.test.ts` skips the check when only matching test
    files change, selects it when any non-excluded file changes, preserves
    `invalidate_on` and rename invalidation across carried delivery results, and
    refuses invalid exclusion patterns before starting any command."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    _write_start_counter(tmp_path)
    commands = [
        {
            "name": "frontend-tests",
            "command": _counting("unit"),
            "paths": ["frontend/src/"],
        },
        {
            "name": "browser-e2e",
            "command": _counting("e2e"),
            "scope": "final",
            "paths": ["frontend/src/"],
            "exclude_paths": ["frontend/src/**/*.test.ts"],
            "invalidate_on": ["frontend/src/smoke.test.ts"],
        },
    ]
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=commands,
    )
    write_fixture_test_map(
        tmp_path,
        batch_features=3,
        evening_hour=23,
        overrides={
            "safe_trees": ["frontend/"],
            "reverse_map": {"frontend/": []},
        },
    )
    _write(
        tmp_path,
        {
            "frontend/src/App.tsx": "export const app = 1;\n",
            "frontend/src/App.test.ts": "test('app', () => {});\n",
            "frontend/src/smoke.test.ts": "test('smoke', () => {});\n",
            "frontend/src/components/Button.test.ts": "test('button', () => {});\n",
            "frontend/src/components/Card.test.ts": "test('card', () => {});\n",
            "frontend/src/components/Other.test.ts": "test('other', () => {});\n",
            "frontend/src/features/chat/Panel.test.ts": "test('panel', () => {});\n",
            "frontend/src/features/chat/List.test.ts": "test('list', () => {});\n",
            "frontend/src/features/nav/Menu.test.ts": "test('menu', () => {});\n",
            "frontend/src/helper.test.ts": "test('helper', () => {});\n",
        },
    )
    subprocess.run(["git", "checkout", "-q", "main"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", ".adlc/test-map.yml", "frontend"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "commit", "-qm", "frontend pattern fixture"], cwd=tmp_path, check=True
    )
    base_sha = state.head(tmp_path)
    subprocess.run(
        ["git", "update-ref", "refs/remotes/origin/main", base_sha],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(["git", "checkout", "-q", "demo"], cwd=tmp_path, check=True)
    subprocess.run(["git", "merge", "-q", "--no-edit", "main"], cwd=tmp_path, check=True)
    ws.state["base_commit"] = base_sha
    ws.state["history"][0]["base_commit"] = base_sha
    state.save(ws)

    # 1. Editing six colocated `frontend/src/**/*.test.ts` files (including
    #    zero-depth `App.test.ts`) skips `browser-e2e` while running `frontend-tests`.
    edited_tests = (
        "frontend/src/App.test.ts",
        "frontend/src/components/Button.test.ts",
        "frontend/src/components/Card.test.ts",
        "frontend/src/features/chat/Panel.test.ts",
        "frontend/src/features/chat/List.test.ts",
        "frontend/src/features/nav/Menu.test.ts",
    )
    for rel in edited_tests:
        (tmp_path / rel).write_text(f"// updated {rel}\n", encoding="utf-8")
    subprocess.run(["git", "add", *edited_tests], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "colocated test edits"], cwd=tmp_path, check=True)

    first = verify.run_for_merge(ws, target=base_sha)
    assert first.passed
    assert _starts(tmp_path, "unit") == 1
    assert _starts(tmp_path, "e2e") == 0
    assert all(c.name != "browser-e2e" for c in first.checks)

    # 2. Editing a non-excluded file under `frontend/src/` alongside the excluded
    #    test files selects and runs `browser-e2e`.
    _commit_change(tmp_path, "frontend/src/App.tsx", "export const app = 2;\n", "app edit")
    second = verify.run_for_merge(ws, target=base_sha)
    assert second.passed
    assert _starts(tmp_path, "unit") == 2
    assert _starts(tmp_path, "e2e") == 1
    e2e_second = next(c for c in second.checks if c.name == "browser-e2e")
    assert e2e_second.origin_run is None

    # 3. Target advance editing only an excluded `*.test.ts` file preserves the
    #    carried `browser-e2e` pass (`origin_run == second.seq`) while rerunning
    #    `frontend-tests` (which does not exclude `*.test.ts`).
    target = _advance_target_and_merge(tmp_path, "frontend/src/components/Other.test.ts")
    third = verify.run_for_merge(ws, target=target)
    assert third.passed and third.tree_after != second.tree_after
    assert _starts(tmp_path, "unit") == 3
    assert _starts(tmp_path, "e2e") == 1
    e2e_third = next(c for c in third.checks if c.name == "browser-e2e")
    assert e2e_third.origin_run == second.seq

    # 4. Target advance editing `frontend/src/smoke.test.ts` (matched by both
    #    `exclude_paths` pattern and `invalidate_on`) invalidates reuse and reruns.
    target = _advance_target_and_merge(tmp_path, "frontend/src/smoke.test.ts")
    fourth = verify.run_for_merge(ws, target=target)
    assert fourth.passed and fourth.tree_after != third.tree_after
    assert _starts(tmp_path, "e2e") == 2
    e2e_fourth = next(c for c in fourth.checks if c.name == "browser-e2e")
    assert e2e_fourth.origin_run is None

    # 5. Target advance renaming an excluded `*.test.ts` file to a non-excluded
    #    `*.ts` file invalidates reuse and reruns `browser-e2e`.
    subprocess.run(["git", "checkout", "-q", "main"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "mv", "frontend/src/helper.test.ts", "frontend/src/helper.ts"],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(["git", "commit", "-qm", "rename excluded to source"], cwd=tmp_path, check=True)
    target = state.head(tmp_path)
    subprocess.run(["git", "checkout", "-q", "demo"], cwd=tmp_path, check=True)
    subprocess.run(["git", "merge", "-q", "--no-edit", "main"], cwd=tmp_path, check=True)
    fifth = verify.run_for_merge(ws, target=target)
    assert fifth.passed
    assert _starts(tmp_path, "e2e") == 3
    e2e_fifth = next(c for c in fifth.checks if c.name == "browser-e2e")
    assert e2e_fifth.origin_run is None

    # 6. Invalid or escaping exclusion pattern refuses before starting any check;
    #    restoring the valid config runs cleanly (refusal proof).
    config_path = tmp_path / ".adlc" / "config.yml"
    valid_config_text = config_path.read_text(encoding="utf-8")
    unit_before = _starts(tmp_path, "unit")
    e2e_before = _starts(tmp_path, "e2e")
    for bad_pattern in ("frontend/src/**.test.ts", "../**/*.test.ts"):
        config_path.write_text(
            valid_config_text.replace("frontend/src/**/*.test.ts", bad_pattern),
            encoding="utf-8",
        )
        with pytest.raises(StateError):
            verify.run_for_merge(ws, target=target)
    assert _starts(tmp_path, "unit") == unit_before
    assert _starts(tmp_path, "e2e") == e2e_before

    config_path.write_text(valid_config_text, encoding="utf-8")
    control = verify.run_for_merge(ws, target=target)
    assert control.passed


# --- unified configured check reuse and explicit provenance --------------------


def _close_workspace(root: Path, slug: str) -> None:
    """Close `slug` in its active workspace with a valid close history entry and commit."""
    ws = state.load(root, slug)
    next_seq = max((int(e.get("seq", 0)) for e in ws.state["history"]), default=0) + 1
    ws.state["execution"] = [
        row for row in ws.state.get("execution") or [] if row.get("kind") != "run"
    ]
    ws.state["history"].append(
        {
            "seq": next_seq,
            "stage": "close",
            "started": "2026-12-15T00:10:00Z",
            "finished": "2026-12-15T00:11:00Z",
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "high",
            "base_commit": state.head(root),
            "verdict": "closed",
            "notes": "fixture close",
        }
    )
    ws.state["stage"] = "close"
    ws.state["status"] = "closed"
    state.save(ws)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", f"close {slug}"], cwd=root, check=True)


def test_unified_check_reuse_static_close_pass_covers_merge_and_handles_skips(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 6, 7: a `static` pass on `close` covers
    `scope: static` checks with nonempty `paths` in `run_for_merge` without
    re-running commands, prerequisites, or taking the machine lock; ignores
    intervening document-only or no-input skips; and re-executes on empty
    `paths`, missing static fingerprint, runner environment changes, non-input
    skips, temporary `scope` edits with intervening failures, or input edits."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", tuple(_counting("builtin-records")))
    )
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("DEBUG", raising=False)
    _write_start_counter(tmp_path)
    held_calls = _spy_heavy_run_held(monkeypatch)
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "web-lint",
                "command": _counting("lint"),
                "paths": ["web/src/"],
                "prerequisite": _counting("lint-prereq"),
            },
            {
                "name": "always-check",
                "command": _counting("always"),
                "paths": [],
            },
        ],
    )
    _commit_change(tmp_path, "web/src/app.ts", "export const app = 2;\n", "feature edit")

    # 1. Close static verification runs checks once; document-only and no-input skips do not shadow it.
    close_static = verify.run_with_wait(_set_open_stage(ws, "close", 1))
    assert close_static.passed and close_static.scope == "static"
    assert _starts(tmp_path, "lint") == 1
    assert _starts(tmp_path, "lint-prereq") == 1
    assert _starts(tmp_path, "always") == 1
    assert len(held_calls) == 0

    doc_static = verify.run_with_wait(_set_open_stage(close_static and ws, "accept", 2))
    assert next(c for c in doc_static.checks if c.name == "web-lint").skipped == verify.DOCUMENT_ONLY_SKIP

    records_path = verify._records_path(tmp_path, "demo")
    runs_before_merge, _ = verify._load_records(records_path)
    no_input_skip = json.loads(json.dumps(runs_before_merge[-1]))
    no_input_skip["seq"] = runs_before_merge[-1]["seq"] + 1
    for check in no_input_skip["checks"]:
        if check.get("name") == "web-lint":
            check["skipped"] = f"{verify.NO_INPUT_SKIP_PREFIX}web-lint in the change set"
            check["returncode"] = None
    verify._save_records(records_path, [*runs_before_merge, no_input_skip])

    # Refusal proof: missing `execution_fingerprint` on a `static` record refuses reuse.
    runs_no_fp, tree_now, decision_now = _delivery_facts(tmp_path, ws.state["base_commit"])
    stripped_static = json.loads(json.dumps(runs_no_fp))
    for check in stripped_static[0]["checks"]:
        if check.get("name") == "web-lint":
            check.pop("execution_fingerprint", None)
    assert verify._covered_checks(tmp_path, stripped_static, tree_now, decision_now, slug="demo") == {}

    # 2. Advancing `origin/main` on an unrelated file carries `web-lint` with 0 restarts/queue entries;
    #    unchanged repeat reuses whole run.
    target = _advance_target_and_merge(
        tmp_path, "unrelated/notes.txt", "note\n", update_origin=True
    )
    first_merge = verify.run_for_merge(state.load(tmp_path, "demo"), target=target)
    assert first_merge.passed and first_merge.final_result == "passed"
    assert _starts(tmp_path, "lint") == 1 and _starts(tmp_path, "lint-prereq") == 1
    assert _starts(tmp_path, "always") == 2 and len(held_calls) == 0
    assert next(c for c in first_merge.checks if c.name == "web-lint").origin_run == close_static.seq

    repeated_merge = verify.run_for_merge(state.load(tmp_path, "demo"), target=target)
    assert repeated_merge.passed and repeated_merge.reused_from == first_merge.seq
    assert _starts(tmp_path, "lint") == 1

    # 3. Refusal proofs: runner `DEBUG` change, non-input skip, trigger edit, and
    #    temporary `scope` change-and-restore with intervening failure each force execution.
    monkeypatch.setenv("DEBUG", "1")
    after_debug_env = verify.run_for_merge(state.load(tmp_path, "demo"), target=target)
    assert after_debug_env.passed and after_debug_env.reused_from is None
    assert _starts(tmp_path, "lint") == 2

    runs, _ = verify._load_records(records_path)
    prereq_skip = json.loads(json.dumps(runs[0]))
    prereq_skip["seq"] = runs[-1]["seq"] + 1
    prereq_skip["passed"] = False
    for check in prereq_skip["checks"]:
        if check.get("name") == "web-lint":
            check["skipped"] = "uv sync failed"
            check["returncode"] = None
    verify._save_records(records_path, [*runs, prereq_skip])
    after_skip = verify.run_for_merge(state.load(tmp_path, "demo"), target=target)
    assert after_skip.passed and _starts(tmp_path, "lint") == 3

    _commit_change(tmp_path, "web/src/app.ts", "export const app = 3;\n", "trigger edit")
    after_edit = verify.run_for_merge(state.load(tmp_path, "demo"), target=target)
    assert after_edit.passed and _starts(tmp_path, "lint") == 4

    # Temporary scope edit (`static` -> `final` -> `static` failure -> restore `final`) refuses stale carry.
    cfg_path = tmp_path / ".adlc" / "config.yml"
    final_cfg = cfg_path.read_text(encoding="utf-8") + "    scope: final\n"
    _write_checks_config(
        tmp_path,
        commands=[{"name": "web-lint", "command": _counting("lint"), "scope": "final", "paths": ["web/src/"]}],
    )
    final_cfg = cfg_path.read_text(encoding="utf-8")
    impl_ws = _set_open_stage(state.load(tmp_path, "demo"), "implement", 3)
    debug_pass = verify.run_debug_cases(impl_ws, [], feature=False)
    assert debug_pass is not None and debug_pass.passed and _starts(tmp_path, "lint") == 5
    cfg_path.write_text(final_cfg.replace("scope: final", "scope: static", 1), encoding="utf-8")
    fail_lint = tmp_path / "report" / "fail-lint"
    fail_lint.write_text("1", encoding="utf-8")
    assert not verify.run_with_wait(state.load(tmp_path, "demo")).passed
    assert _starts(tmp_path, "lint") == 6
    cfg_path.write_text(final_cfg, encoding="utf-8")
    after_restore = verify.run_debug_cases(state.load(tmp_path, "demo"), [], feature=False)
    assert after_restore is not None and not after_restore.passed
    assert _starts(tmp_path, "lint") == 7


def test_unified_check_reuse_debug_full_carries_across_resolve_review_merge_and_chains_origin(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 6, 7: a `debug` pass for a `scope: final`
    `selection: true` (`scope: full`) check carries across unrelated Python test
    and doc edits in derived `resolve`, `code-review`, and `run_for_merge` after
    closing the active workspace and advancing `origin/main` on an excluded path,
    with 0 additional browser starts or queue entries, tracing multi-hop
    `origin_run` to the executing run and refusing intervening non-passing runs
    or malformed `origin_run`."""
    ws, _ = _init_review_reuse_fixture(
        tmp_path,
        git_template,
        clone_repository,
        monkeypatch,
        with_python=True,
        unit_lock="none",
        browser_scope="full",
    )
    held_calls = _spy_heavy_run_held(monkeypatch)

    impl = verify.run_debug_cases(ws, [], feature=False)
    assert impl is not None and impl.passed
    assert _starts(tmp_path, "browser") == 1 and _starts(tmp_path, "browser-prereq") == 1
    assert len(held_calls) == 1

    resolve_ws = _set_open_stage(ws, "resolve", 2)
    _commit_change(
        tmp_path,
        "backend/tests/unit/test_extra.py",
        "def test_extra_reader():\n    assert 1 + 1 == 2\n",
        "unrelated python test edit",
    )
    res_py = verify.run_debug_cases(resolve_ws, [], feature=False)
    assert res_py is not None and res_py.passed and _starts(tmp_path, "browser") == 1
    assert len(held_calls) == 1
    assert next(c for c in res_py.checks if c.name == "browser-e2e").origin_run == impl.seq

    _commit_change(tmp_path, "unrelated/notes.md", "doc note\n", "unrelated doc edit")
    res_doc = verify.run_debug_cases(resolve_ws, [], feature=False)
    assert res_doc is not None and res_doc.passed and _starts(tmp_path, "browser") == 1

    review = verify.run_debug_cases(_set_open_stage(resolve_ws, "code-review", 3), [], feature=True)
    assert review is not None and review.passed and _starts(tmp_path, "browser") == 1
    assert next(c for c in review.checks if c.name == "browser-e2e").origin_run == impl.seq

    target = _advance_target_and_merge(
        tmp_path, "web/docs/guide.md", "updated guide\n", update_origin=True
    )
    _close_workspace(tmp_path, "demo")
    merged = verify.run_for_merge(state.load(tmp_path, "demo"), target=target)
    assert merged.passed and merged.final_result == "passed"
    assert _starts(tmp_path, "browser") == 1 and len(held_calls) == 1
    assert next(c for c in merged.checks if c.name == "browser-e2e").origin_run == impl.seq

    runs, tree, decision = _delivery_facts(tmp_path, target)
    hop1 = json.loads(json.dumps(runs[-1]))
    hop1["seq"] = runs[-1]["seq"] + 1
    for c in hop1["checks"]:
        if c.get("name") == "browser-e2e":
            c["origin_run"] = impl.seq
    hop2 = json.loads(json.dumps(hop1))
    hop2["seq"] = hop1["seq"] + 1
    for c in hop2["checks"]:
        if c.get("name") == "browser-e2e":
            c["origin_run"] = hop1["seq"]
    two_hop = [*runs, hop1, hop2]
    assert verify._covered_checks(tmp_path, two_hop, tree, decision, slug="demo")["browser-e2e"].origin_run == impl.seq

    intervening_fail = json.loads(json.dumps(hop1))
    intervening_fail["seq"] = hop1["seq"] + 1
    intervening_fail["passed"] = False
    for c in intervening_fail["checks"]:
        if c.get("name") == "browser-e2e":
            c["returncode"] = 1
            c.pop("origin_run", None)
    hop2_after_fail = {**json.loads(json.dumps(hop2)), "seq": intervening_fail["seq"] + 1}
    assert (
        verify._covered_checks(
            tmp_path, [*runs, hop1, intervening_fail, hop2_after_fail], tree, decision, slug="demo"
        )
        == {}
    )

    malformed = json.loads(json.dumps(two_hop))
    for c in malformed[-1]["checks"]:
        if c.get("name") == "browser-e2e":
            c["origin_run"] = "corrupt"
    assert verify._covered_checks(tmp_path, malformed, tree, decision, slug="demo") == {}


def test_unified_check_reuse_workspace_exclusion_focused_historical_final_and_concurrent_fail(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 6, 7: `_build_check_selection_context`
    excludes active and archived `<features_dir>/<slug>/` paths without altering
    repository-wide non-workspace `ADLC_CHECK_INPUT`, keeping `focused` reuse
    valid for early checks but requiring a full execution for delivery; historical `final` records
    without `execution_fingerprint` remain compatible while `debug`/`static`
    without fingerprint refuse; a concurrent failing check during delivery
    queue wait invalidates carry and executes the check."""
    ws, behavior = _init_review_reuse_fixture(
        tmp_path,
        git_template,
        clone_repository,
        monkeypatch,
        with_python=True,
        browser_scope="focused",
    )

    sample_decision = affected.Decision(
        (),
        "sample",
        baseline="base-sha",
        changed=(
            "docs/features/demo/operator-note.md",
            "docs/features/archive/demo/retrospective.md",
            "docs/features/other/spec.md",
            "web/app.ts",
            "unrelated/file.txt",
        ),
    )
    ctx = verify._build_check_selection_context(
        sample_decision,
        selection_mode="reach",
        selection_base="base-sha",
        tree="tree-sha",
        root=tmp_path,
        slug="demo",
    )
    assert ctx.changed_paths == (
        "docs/features/other/spec.md",
        "unrelated/file.txt",
        "web/app.ts",
    )

    impl = verify.run_debug_cases(ws, [], feature=False)
    assert impl is not None and impl.passed and _starts(tmp_path, "browser") == 1
    first_input = json.loads((tmp_path / "seen_input.json").read_text(encoding="utf-8"))
    assert all(not p.startswith("docs/features/demo/") for p in first_input["changed_paths"])

    _commit_change(tmp_path, "docs/features/demo/operator-note.md", "# Note\n", "operator note")
    _commit_change(tmp_path, "docs/features/demo/retrospective.md", "# Retro\n", "retro")
    target = _advance_target_and_merge(
        tmp_path, "web/docs/guide.md", "excluded target\n", update_origin=True
    )
    repeat = verify.run_debug_cases(state.load(tmp_path, "demo"), [])
    assert repeat and repeat.passed and _starts(tmp_path, "browser") == 1
    _close_workspace(tmp_path, "demo")
    _select_scope(tmp_path, behavior, "full")

    merged = verify.run_for_merge(state.load(tmp_path, "demo"), target=target)
    assert merged.passed and _starts(tmp_path, "browser") == 2
    assert next(c for c in merged.checks if c.name == "browser-e2e").origin_run is None

    _commit_change(tmp_path, "unrelated/extra.txt", "extra\n", "non-workspace edit")
    merged_after_extra = verify.run_for_merge(state.load(tmp_path, "demo"), target=target)
    assert merged_after_extra.passed and _starts(tmp_path, "browser") == 2

    runs, tree, decision = _delivery_facts(tmp_path, target)
    legacy_final = json.loads(json.dumps(runs[:-1]))
    for c in legacy_final[-1]["checks"]:
        if c.get("name") == "browser-e2e":
            c.pop("execution_fingerprint", None)
    assert (
        verify._covered_checks(tmp_path, legacy_final, tree, decision, slug="demo")["browser-e2e"].origin_run
        == legacy_final[-1]["seq"]
    )
    legacy_debug = json.loads(json.dumps(legacy_final))
    legacy_debug[-1]["scope"] = "debug"
    assert verify._covered_checks(tmp_path, legacy_debug, tree, decision, slug="demo") == {}

    _commit_change(
        tmp_path,
        "backend/tests/unit/test_app.py",
        "def test_ok():\n    assert 3 == 3\n",
        "trigger python test for delivery wait",
    )
    records_path = verify._records_path(tmp_path, "demo")
    real_held = heavy_run.held
    injected = False

    @contextlib.contextmanager
    def held_with_concurrent_browser_fail(command: str, slug: str, **kwargs: Any):
        nonlocal injected
        if not injected:
            injected = True
            cur, _ = verify._load_records(records_path)
            failing = json.loads(json.dumps(cur[-1]))
            failing["seq"] = cur[-1]["seq"] + 1
            failing["passed"] = False
            failing["final_result"] = "failed"
            for c in failing.get("checks") or []:
                if c.get("name") == "browser-e2e":
                    c["returncode"] = 1
                    c.pop("origin_run", None)
            verify._save_records(records_path, [*cur, failing])
        with real_held(command, slug, **kwargs) as waited:
            yield waited

    monkeypatch.setattr(heavy_run, "held", held_with_concurrent_browser_fail)
    after_wait = verify.run_for_merge(state.load(tmp_path, "demo"), target=target)
    assert injected and after_wait.passed and _starts(tmp_path, "browser") == 3


def _select_scope(root: Path, behavior: dict[str, Any], scope: str) -> None:
    """Make the next browser check of the fixture answer with `scope`."""
    payload = {
        **behavior["payload"],
        "scope": scope,
        "reason": "shared-input" if scope == "full" else "changed-sources",
    }
    (root / "behavior.json").write_text(
        json.dumps({**behavior, "payload": payload}), encoding="utf-8"
    )


def _seen_request(root: Path) -> dict[str, Any]:
    return json.loads((root / "seen_input.json").read_text(encoding="utf-8"))


def test_exit_zero_focused_failure_stays_open_until_the_check_passes(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep list 6: exit zero passes the command but cannot clear a failed case."""
    ws, behavior = _init_review_reuse_fixture(
        tmp_path, git_template, clone_repository, monkeypatch, with_python=False
    )
    review = _set_open_stage(ws, "code-review", 3)
    case = behavior["payload"]["cases"][0]
    case["status"] = "failed"
    _select_scope(tmp_path, behavior, "focused")
    result = verify.run_debug_cases(review, [], feature=True)
    assert result and result.passed and result.required_selection_complete
    path = verify._records_path(tmp_path, "demo")
    [original], _ = verify._load_records(path)
    report = ws.directory / "code-review.md"
    report.write_text(
        f"### F1 — High — Missing test evidence\n\nVerification run: {original['seq']}\n"
    )
    assert not verify.missing_evidence_citation_problems(
        review, report.relative_to(tmp_path).as_posix(), "code-review",
        original["started"], original["finished"],
    )
    child = {"verification_runs": [original["seq"]], "stage": "code-review"}
    [bound] = lead.check_review_evidence(review, child, "ship")
    assert bound["result"] == "failed"

    resolve = _set_open_stage(ws, "resolve", 4)
    # Supply the review's reader obligation without manufacturing a lifecycle history.
    monkeypatch.setattr(verify, "missing_evidence_requirements", lambda *a, **kw: [original])
    for outcome in ("failed", "passed", "failed"):
        case["status"] = outcome
        _select_scope(tmp_path, behavior, "focused")
        rerun = verify.run_debug_cases(resolve, [], feature=True, rerun=True)
        assert rerun and rerun.passed
        if outcome == "failed":
            before = path.read_text(encoding="utf-8")
            with pytest.raises(StateError):
                verify.require_resolved_test_evidence(resolve, ())
            assert path.read_text(encoding="utf-8") == before
            runs, _ = verify._load_records(path)
            assert verify._resolved_test_evidence(resolve, [original], runs) == (
                None,
                ["browser-e2e"],
            )
        else:
            assert verify.require_resolved_test_evidence(resolve, ())


def test_resolve_check_gaps_stay_open_and_identify_the_gap(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep list 6, 7 (AD-723): base-proved pytest failures cannot close a
    finding when a selected project check fails or a suite stops before project
    checks run; both the refusal and the report name the gap, while a complete
    passing rerun with base proof closes it."""
    ws, behavior = _init_review_reuse_fixture(
        tmp_path, git_template, clone_repository, monkeypatch, with_python=True
    )
    subprocess.run(["git", "checkout", "-q", "main"], cwd=tmp_path, check=True)
    _commit_change(
        tmp_path,
        "backend/tests/unit/test_app.py",
        "def test_ok():\n    assert False\n",
        "pre-existing unit failure on main",
    )
    new_base = state.head(tmp_path)
    subprocess.run(
        ["git", "update-ref", "refs/remotes/origin/main", new_base],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(["git", "checkout", "-q", "demo"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "merge", "-q", "--no-edit", "-X", "theirs", "main"],
        cwd=tmp_path,
        check=True,
    )
    _commit_change(tmp_path, "backend/api.py", "API_V = 2\n", "touch backend api")
    ws = state.load(tmp_path, "demo")
    ws.state["base_commit"] = new_base
    state.save(ws)

    review = _set_open_stage(ws, "code-review", 3)
    base_report = verify.run_base_cases(
        review, ["backend/tests/unit/test_app.py::test_ok"]
    )
    assert base_report is not None and base_report.result == "failed"

    behavior["exit_code"] = 1
    behavior["payload"]["cases"][0]["status"] = "failed"
    _select_scope(tmp_path, behavior, "focused")
    review_run = verify.run_debug_cases(
        review, ["backend/tests/unit/test_app.py"], feature=True
    )
    assert review_run is not None and review_run.result == "failed"
    records_path = verify._records_path(tmp_path, "demo")
    runs, _ = verify._load_records(records_path)
    original = runs[-1]

    resolve = _set_open_stage(ws, "resolve", 4)
    monkeypatch.setattr(
        verify, "missing_evidence_requirements", lambda *a, **kw: [original]
    )

    # Case 2: selected project check fails while pytest failure matches base proof.
    rerun_project_fail = verify.run_debug_cases(
        resolve, ["backend/tests/unit/test_app.py"], feature=True, rerun=True
    )
    assert rerun_project_fail is not None and rerun_project_fail.result == "failed"
    before = records_path.read_text(encoding="utf-8")
    with pytest.raises(StateError):
        verify.require_resolved_test_evidence(resolve, ())
    assert records_path.read_text(encoding="utf-8") == before
    runs, _ = verify._load_records(records_path)
    assert verify._resolved_test_evidence(resolve, [original], runs) == (
        None,
        ["browser-e2e"],
    )

    # Case 3 (control): complete rerun with all selected checks passed and base proof closes it.
    behavior["exit_code"] = 0
    behavior["payload"]["cases"][0]["status"] = "passed"
    _select_scope(tmp_path, behavior, "focused")
    rerun_complete = verify.run_debug_cases(
        resolve, ["backend/tests/unit/test_app.py"], feature=True, rerun=True
    )
    assert rerun_complete is not None and rerun_complete.result == "failed"
    cited = verify.require_resolved_test_evidence(resolve, ())
    assert any(f"run {rerun_complete.seq}" in item for item in cited)
    assert any(f"base run {base_report.seq}" in item for item in cited)

    # Case 1: suite shutdown breaks before project checks run (all pytest outcomes recorded).
    complete_runs, _ = verify._load_records(records_path)
    interrupted = json.loads(json.dumps(complete_runs[-1]))
    interrupted["seq"] = complete_runs[-1]["seq"] + 1
    interrupted["suites"]["unit"]["execution"] = "incomplete"
    interrupted["checks"] = [
        c for c in interrupted["checks"] if c.get("name") != "browser-e2e"
    ]
    verify._save_records(records_path, [*complete_runs, interrupted])
    before = records_path.read_text(encoding="utf-8")
    with pytest.raises(StateError):
        verify.require_resolved_test_evidence(resolve, ())
    assert records_path.read_text(encoding="utf-8") == before
    runs, _ = verify._load_records(records_path)
    assert verify._resolved_test_evidence(resolve, [original], runs) == (
        None,
        ["unit execution"],
    )

    # Incomplete interruption without failures placed directly after the accepted control.
    interrupted_clean = json.loads(json.dumps(interrupted))
    interrupted_clean["result"] = "incomplete"
    interrupted_clean["required_selection_complete"] = False
    interrupted_clean["suites"]["unit"]["cases"] = {}
    interrupted_clean["suites"]["unit"]["failures"] = {}
    interrupted_clean["suites"]["unit"]["pending"] = [
        "backend/tests/unit/test_app.py::test_ok"
    ]
    verify._save_records(records_path, [*complete_runs, interrupted_clean])
    before = records_path.read_text(encoding="utf-8")
    with pytest.raises(StateError):
        verify.require_resolved_test_evidence(resolve, ())
    assert records_path.read_text(encoding="utf-8") == before
    runs, _ = verify._load_records(records_path)
    assert verify._resolved_test_evidence(resolve, [original], runs) == (
        None,
        ["unit execution"],
    )


def test_failed_delivery_supplies_cases_to_focused_repair_then_requires_full_pass(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC items 1, 4, 6, 7 (AD-727): a shared edit can focus even after
    failure. A repair includes failures on other screens without revealing
    secrets or giving a focused run credit for the next delivery."""
    ws, behavior = _init_review_reuse_fixture(
        tmp_path, git_template, clone_repository, monkeypatch, with_python=False
    )
    target = ws.state["base_commit"]
    _commit_change(tmp_path, "web/theme/styles.css", "a {}\n", "shared style")
    payload = behavior["payload"]
    payload["reason"] = "shared-input"
    payload["cases"][0]["status"] = "failed"
    path = tmp_path / "behavior.json"
    path.write_text(json.dumps({**behavior, "exit_code": 1}), encoding="utf-8")
    early = verify.run_debug_cases(ws, [])
    assert early is not None and not early.passed
    payload["cases"][0]["status"] = "passed"
    path.write_text(json.dumps(behavior), encoding="utf-8")
    review = verify.run_debug_cases(_set_open_stage(ws, "code-review", 3), [], feature=True)
    assert review and review.passed
    request = _seen_request(tmp_path)
    assert request["mode"] == "changed" and request["purpose"] == "before-delivery"
    assert "web/theme/styles.css" in request["changed_paths"]
    assert "failed_tests" not in request
    focused = next(c for c in review.checks if c.name == "browser-e2e")
    assert focused.selection and focused.selection["scope"] == "focused"
    assert focused.selection["purpose"] == "before-delivery"

    key = "lin_api_" + "Z" * 24
    failed = "web/tests/login.spec.ts::session " + key
    delivery = {
        **payload, "scope": "full", "reason": "full-requested",
        "selected": [failed], "cases": [{"id": failed, "status": "failed"}],
    }
    path.write_text(json.dumps({"payload": delivery, "exit_code": 1}), encoding="utf-8")
    first = verify.run_for_merge(ws, target)
    assert not first.passed and _seen_request(tmp_path)["purpose"] == "delivery"
    browser = next(c for c in first.checks if c.name == "browser-e2e")
    assert browser.failed_tests and key not in browser.failed_tests[0]

    _commit_change(tmp_path, "web/settings.ts", "export const x = 1;\n", "repair")
    payload["selected"].append(failed)
    payload["cases"].append({"id": failed, "status": "passed"})
    path.write_text(json.dumps(behavior), encoding="utf-8")
    repair = verify.run_debug_cases(_set_open_stage(ws, "resolve", 4), [])
    assert repair and repair.passed
    request = _seen_request(tmp_path)
    assert request["failed_tests"] == browser.failed_tests
    assert "web/settings.ts" in request["changed_paths"]
    assert request["mode"] == "changed" and request["purpose"] == "before-delivery"
    _select_scope(tmp_path, behavior, "full")
    retry = verify.run_for_merge(ws, target)
    assert retry.passed and _starts(tmp_path, "browser") == 5
    assert _seen_request(tmp_path)["purpose"] == "delivery"
    assert _seen_request(tmp_path)["mode"] == "full"
    assert verify.run_for_merge(ws, target).passed and _starts(tmp_path, "browser") == 5


def test_repeated_debug_check_requests_changes_since_last_full_pass(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 6: a repeated check describes every edit since the
    last full pass, and its focused result never satisfies delivery."""
    ws, behavior = _init_review_reuse_fixture(
        tmp_path,
        git_template,
        clone_repository,
        monkeypatch,
        with_python=False,
        browser_scope="full",
    )
    _commit_change(tmp_path, "web/shared.css", "a {}\n", "shared edit")
    full = verify.run_debug_cases(ws, [])
    assert full is not None and full.passed
    whole = _seen_request(tmp_path)
    assert whole["baseline"] == ws.state["base_commit"]
    assert whole["changed_paths"] == ["web/app.ts", "web/shared.css"]

    _select_scope(tmp_path, behavior, "focused")
    _commit_change(tmp_path, "web/app.ts", "export const x = 3;\n", "first edit")
    first = verify.run_debug_cases(state.load(tmp_path, "demo"), [])
    assert first is not None and first.passed
    assert _seen_request(tmp_path)["changed_paths"] == ["web/app.ts"]

    # The focused pass supplies no baseline, so the critic's run holds both edits.
    _commit_change(tmp_path, "web/shared.css", "b {}\n", "second edit")
    review_ws = _set_open_stage(ws, "code-review", 3)
    second = verify.run_debug_cases(review_ws, [], feature=True)
    assert second is not None and second.passed
    request = _seen_request(tmp_path)
    assert request["baseline"] == full.tree_after
    assert request["changed_paths"] == whole["changed_paths"]
    assert _starts(tmp_path, "browser") == 3
    checked = next(c for c in second.checks if c.name == "browser-e2e")
    assert checked.selection is not None and checked.selection["full_run"] == full.seq

    # Unchanged inputs carry the focused result, also after an unrelated edit.
    _commit_change(tmp_path, "web/docs/guide.md", "new guide text\n", "excluded edit")
    repeat = verify.run_debug_cases(state.load(tmp_path, "demo"), [], feature=True)
    assert repeat is not None and repeat.passed
    assert _starts(tmp_path, "browser") == 3
    carried = next(c for c in repeat.checks if c.name == "browser-e2e")
    assert carried.origin_run == second.seq

    subprocess.run(
        ["git", "revert", "--no-edit", "HEAD"],
        cwd=tmp_path, check=True, capture_output=True,
    )
    _select_scope(tmp_path, behavior, "full")
    merged = verify.run_for_merge(
        state.load(tmp_path, "demo"), target=ws.state["base_commit"]
    )
    assert merged.passed and _starts(tmp_path, "browser") == 4
    delivery = _seen_request(tmp_path)
    assert delivery["baseline"] == ws.state["base_commit"]
    assert delivery["mode"] == "full" and delivery["changed_paths"] is None


@pytest.mark.parametrize(
    "condition",
    [
        "later_failure",
        "invalidate_on_changed",
        "config_changed",
        "tree_lost",
        "only_focused",
        "explicit_rerun",
    ],
)
def test_repeated_debug_check_keeps_whole_feature_request(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    condition: str,
) -> None:
    """ADLC keep-list items 6, 7 (AD-719): a failure after the last full pass, or
    a full pass that proves nothing about the current inputs, keeps the
    whole-feature request. In the recorded case a failure outside the selected
    files would have disappeared behind the older full pass."""
    ws, behavior = _init_review_reuse_fixture(
        tmp_path,
        git_template,
        clone_repository,
        monkeypatch,
        with_python=False,
        browser_scope="full",
    )
    _commit_change(tmp_path, "web/shared.css", "a {}\n", "shared edit")
    full = verify.run_debug_cases(ws, [])
    assert full is not None and full.passed
    _select_scope(tmp_path, behavior, "focused")
    _commit_change(tmp_path, "web/app.ts", "export const x = 3;\n", "edit")

    # Control: the same records and the same edit permit the narrower request.
    records_path = verify._records_path(tmp_path, "demo")
    runs, _ = verify._load_records(records_path)
    decision, _base = affected.decide("demo", root=tmp_path, predict=False)
    tree = affected.tree_hash(tmp_path, "demo")
    control = verify._requests_since_full_pass(tmp_path, runs, tree, decision, "demo")
    assert control["browser-e2e"].changed_paths == ("web/app.ts",)

    if condition == "later_failure":
        later = json.loads(json.dumps(runs[-1]))
        later.update(seq=runs[-1]["seq"] + 1, passed=False, result="failed")
        for check in later["checks"]:
            if check.get("name") == "browser-e2e":
                check["returncode"] = 1
        verify._save_records(records_path, [*runs, later])
    elif condition == "invalidate_on_changed":
        _commit_change(tmp_path, "backend/api.py", "API_V = 2\n", "runtime edit")
    elif condition == "config_changed":
        cfg = tmp_path / ".adlc" / "config.yml"
        _commit_change(
            tmp_path,
            ".adlc/config.yml",
            cfg.read_text(encoding="utf-8") + "# changed\n",
            "edit config",
        )
    elif condition == "tree_lost":
        for entry in runs:
            entry.update(tree_before="0" * 40, tree_after="0" * 40)
        verify._save_records(records_path, runs)
    elif condition == "only_focused":
        for entry in runs:
            for check in entry["checks"]:
                if check.get("name") == "browser-e2e":
                    check["selection"]["scope"] = "focused"
        verify._save_records(records_path, runs)

    after = verify.run_debug_cases(
        _set_open_stage(ws, "code-review", 3),
        [],
        feature=True,
        rerun=condition == "explicit_rerun",
    )
    assert after is not None and _starts(tmp_path, "browser") == 2
    request = _seen_request(tmp_path)
    assert request["baseline"] == ws.state["base_commit"]
    assert {"web/app.ts", "web/shared.css"} <= set(request["changed_paths"])
    checked = next(c for c in after.checks if c.name == "browser-e2e")
    assert checked.selection is not None and "full_run" not in checked.selection


def test_unified_check_reuse_delivery_proof_static_invalidation_and_wait_origin_refresh(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 6, 7: `_reuse_delivery` preserves
    selected static check origins and refuses whole-run reuse when a later
    static run fails that check; during a delivery queue wait, a concurrent
    static failure followed by a fresh passing static run refreshes carried
    `origin_run` to the fresh passing run so subsequent runs reuse it cleanly."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", (sys.executable, "-c", "pass"))
    )
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("DEBUG", raising=False)
    _write_start_counter(tmp_path)
    unit_dir = tmp_path / "backend" / "tests" / "unit"
    unit_dir.mkdir(parents=True, exist_ok=True)
    (unit_dir / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[{"name": "web-docs", "command": _counting("docs"), "paths": ["web/"]}],
        pytest_suites={"unit": {"config_file": "pyproject.toml", "lock": "machine"}},
        test_map_overrides={"test_trees": ["backend/tests/"], "source_trees": ["backend/"]},
    )
    base_sha = ws.state["base_commit"]
    subprocess.run(
        ["git", "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
        cwd=tmp_path,
        check=True,
    )
    reach.write(tmp_path, reach.ReachMap(head=base_sha, recorded="2026-12-15T00:00:00Z", modules={}))
    _commit_change(tmp_path, "web/app.ts", "export const x = 2;\n", "web change")
    _commit_change(
        tmp_path,
        "backend/tests/unit/test_app.py",
        "def test_ok():\n    assert 1 + 1 == 2\n",
        "python test change",
    )

    close_static = verify.run_with_wait(_set_open_stage(ws, "close", 1))
    assert close_static.passed and _starts(tmp_path, "docs") == 1
    _close_workspace(tmp_path, "demo")
    first_merge = verify.run_for_merge(state.load(tmp_path, "demo"), target=base_sha)
    assert first_merge.passed and first_merge.delivery_proof is not None
    assert _starts(tmp_path, "docs") == 1
    assert next(c for c in first_merge.checks if c.name == "web-docs").origin_run == close_static.seq

    reused_merge = verify.run_for_merge(state.load(tmp_path, "demo"), target=base_sha)
    assert reused_merge.passed and reused_merge.reused_from == first_merge.seq
    assert _starts(tmp_path, "docs") == 1
    assert next(c for c in reused_merge.checks if c.name == "web-docs").origin_run == close_static.seq

    # Refusal proof: later failing static run for `web-docs` bypasses `_reuse_delivery`.
    records_path = verify._records_path(tmp_path, "demo")
    runs, _ = verify._load_records(records_path)
    failed_static = json.loads(json.dumps(runs[0]))
    failed_static["seq"] = runs[-1]["seq"] + 1
    failed_static["passed"] = False
    for check in failed_static["checks"]:
        if check.get("name") == "web-docs":
            check["returncode"] = 1
            check.pop("origin_run", None)
    verify._save_records(records_path, [*runs, failed_static])
    after_static_fail = verify.run_for_merge(state.load(tmp_path, "demo"), target=base_sha)
    assert after_static_fail.passed and after_static_fail.reused_from is None
    assert _starts(tmp_path, "docs") == 2

    # Queue-wait origin refresh: concurrent static fail -> pass refreshes `origin_run`.
    _commit_change(
        tmp_path,
        "backend/tests/unit/test_app.py",
        "def test_ok():\n    assert 2 + 2 == 4\n",
        "trigger python wait",
    )
    real_held = heavy_run.held
    fresh_pass_seq: int | None = None

    @contextlib.contextmanager
    def held_with_fail_then_pass(command: str, slug: str, **kwargs: Any):
        nonlocal fresh_pass_seq
        if fresh_pass_seq is None:
            cur, _ = verify._load_records(records_path)
            cur_tree = affected.tree_hash(tmp_path, "demo")
            fail_run = {
                **json.loads(json.dumps(cur[0])),
                "seq": cur[-1]["seq"] + 1,
                "tree_before": cur_tree,
                "tree_after": cur_tree,
                "passed": False,
            }
            for check in fail_run["checks"]:
                if check.get("name") == "web-docs":
                    check["returncode"] = 1
                    check.pop("origin_run", None)
            pass_run = {
                **json.loads(json.dumps(fail_run)),
                "seq": fail_run["seq"] + 1,
                "passed": True,
            }
            for check in pass_run["checks"]:
                if check.get("name") == "web-docs":
                    check["returncode"] = 0
                    check["skipped"] = None
            fresh_pass_seq = pass_run["seq"]
            verify._save_records(records_path, [*cur, fail_run, pass_run])
        with real_held(command, slug, **kwargs) as waited:
            yield waited

    monkeypatch.setattr(heavy_run, "held", held_with_fail_then_pass)
    after_wait = verify.run_for_merge(state.load(tmp_path, "demo"), target=base_sha)
    assert fresh_pass_seq is not None and after_wait.passed and _starts(tmp_path, "docs") == 2
    assert next(c for c in after_wait.checks if c.name == "web-docs").origin_run == fresh_pass_seq


def test_explicit_check_provenance_separates_generated_and_configured_checks(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list items 1, 6, 7: ADLC-generated check
    entries stamp `generated: true` at creation and stay separate from
    configured `checks.commands` entries even with identical names/commands and
    temporary `readiness_command` / `prerequisite` debug edits (closing F8),
    while pre-provenance historical records keep single blocked `tests` skips
    generated and treat dual null-code `--full` `tests` skips and plugin-shaped
    configured skips as invalidating configured outcomes (closing F7)."""
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("DEBUG", raising=False)
    _write_start_counter(tmp_path)
    unit_dir = tmp_path / "backend" / "tests" / "unit"
    unit_dir.mkdir(parents=True, exist_ok=True)
    (unit_dir / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    fake_bin = tmp_path / "report" / "fake-bin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    fake_pytest = fake_bin / "pytest"
    fake_pytest.write_text(
        f"#!{sys.executable}\n"
        "from pathlib import Path\n"
        "with (Path('report') / 'starts-cfg-tests').open('a', encoding='utf-8') as fh:\n"
        "    fh.write('start\\n')\n",
        encoding="utf-8",
    )
    fake_pytest.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr(verify, "RECORDS_CHECK", ("records", tuple(_counting("records-cmd"))))
    identical_records_cmd = list(verify._records_command(tmp_path, "demo"))
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "records",
                "command": identical_records_cmd,
                "scope": "final",
                "paths": ["web/"],
                "prerequisite": _counting("final-prereq"),
            },
            {
                "name": "tests",
                "command": ["pytest"],
                "scope": "final",
                "paths": ["web/"],
                "prerequisite": _counting("tests-prereq"),
            },
            {
                "name": "unit-readiness",
                "command": _counting("cfg-readiness"),
                "scope": "static",
                "paths": ["web/"],
            },
            {
                "name": "prerequisite:suite-prereq",
                "command": _counting("cfg-prereq-check"),
                "scope": "static",
                "paths": ["web/"],
            },
        ],
        pytest_suites={
            "unit": {
                "config_file": "pyproject.toml",
                "readiness_command": _counting("suite-readiness"),
                "prerequisite": _counting("suite-prereq"),
            }
        },
    )
    _commit_change(tmp_path, "web/src/app.ts", "export const app = 2;\n", "web edit")

    # 1. Close passes static `unit-readiness` and `prerequisite:suite-prereq` (`generated=False`)
    #    alongside built-in `records` (`generated=True`).
    close_static = verify.run_with_wait(_set_open_stage(ws, "close", 1))
    assert close_static.passed
    assert any(c.name == "records" and c.generated for c in close_static.checks)
    assert all(not c.generated for c in close_static.checks if c.name != "records")

    # 2. Named debug runs with empty keyword selection AND temporary `readiness_command` /
    #    `prerequisite` edits followed by byte-for-byte `.adlc/config.yml` restore (F8)
    #    record `generated: true` probes and never invalidate static passes.
    resolve_ws = _set_open_stage(ws, "resolve", 2)
    empty_debug = verify.run_debug_cases(
        resolve_ws, ["backend/tests/unit/test_app.py"], keyword="no_such_case", feature=False
    )
    assert empty_debug is not None and any(c.name == "tests" and c.generated for c in empty_debug.checks)

    cfg_path = tmp_path / ".adlc" / "config.yml"
    original_cfg = cfg_path.read_text(encoding="utf-8")
    cfg_path.write_text(
        original_cfg.replace("suite-readiness", "alt-readiness"), encoding="utf-8"
    )
    (tmp_path / "report" / "fail-alt-readiness").write_text("1", encoding="utf-8")
    bad_readiness = verify.run_debug_cases(
        resolve_ws, ["backend/tests/unit/test_app.py"], feature=False
    )
    assert bad_readiness is not None and any(
        c.name == "unit-readiness" and c.generated for c in bad_readiness.checks
    )
    (tmp_path / "report" / "fail-alt-readiness").unlink()

    cfg_path.write_text(
        original_cfg.replace("suite-prereq", "alt-prereq"), encoding="utf-8"
    )
    # Use a temporary prerequisite sharing the last argument (`suite-prereq`) with a different prefix.
    alt_cfg = yaml.safe_load(original_cfg)
    alt_cfg["checks"]["pytest"]["unit"]["prerequisite"] = [
        sys.executable,
        "./count_start.py",
        "suite-prereq",
    ]
    cfg_path.write_text(yaml.safe_dump(alt_cfg, sort_keys=False), encoding="utf-8")
    (tmp_path / "report" / "fail-suite-prereq").write_text("1", encoding="utf-8")
    bad_prereq = verify.run_debug_cases(
        resolve_ws, ["backend/tests/unit/test_app.py"], feature=False
    )
    assert bad_prereq is not None and any(
        c.name == "prerequisite:suite-prereq" and c.generated for c in bad_prereq.checks
    )
    (tmp_path / "report" / "fail-suite-prereq").unlink()
    cfg_path.write_text(original_cfg, encoding="utf-8")

    # 3. Delivery executes final `records` and `tests` once while carrying static
    #    `unit-readiness` and `prerequisite:suite-prereq` from `close_static`;
    #    advancing `origin/main` carries all four configured checks while built-in `records` runs.
    target = ws.state["base_commit"]
    first_delivery = verify.run_for_merge(state.load(tmp_path, "demo"), target=target)
    assert first_delivery.passed
    assert _starts(tmp_path, "cfg-readiness") == 1 and _starts(tmp_path, "cfg-prereq-check") == 1
    assert _starts(tmp_path, "cfg-tests") == 1 and _starts(tmp_path, "final-prereq") == 1
    assert [c.generated for c in first_delivery.checks if c.name == "records"] == [True, False]

    advanced_target = _advance_target_and_merge(
        tmp_path, "unrelated/notes.txt", "note\n", update_origin=True
    )
    carried_delivery = verify.run_for_merge(state.load(tmp_path, "demo"), target=advanced_target)
    assert carried_delivery.passed
    assert _starts(tmp_path, "cfg-tests") == 1 and _starts(tmp_path, "final-prereq") == 1
    assert (
        next(c for c in carried_delivery.checks if c.name == "records" and not c.generated).origin_run
        == first_delivery.seq
    )
    assert (
        next(c for c in carried_delivery.checks if c.name == "tests" and not c.generated).origin_run
        == first_delivery.seq
    )

    # 4. Pre-provenance historical compatibility + F7 refusal proofs:
    #    - Control: legacy clean `final` bare `pytest` pass + single blocked `tests` entry keeps `origin_run`.
    #    - Refusal 1 (F7 dual null-code `--full` `tests` skip): second null-code `tests` entry invalidates pass.
    #    - Refusal 2 (F7 plugin-substring configured skip): plugin-shaped configured skip invalidates pass.
    runs, tree, decision = _delivery_facts(tmp_path, advanced_target)
    legacy_pass = {
        **json.loads(json.dumps(runs[-1])),
        "seq": runs[-1]["seq"] + 1,
        "checks": [
            {
                "name": "tests",
                "command": "pytest",
                "returncode": 0,
                "skipped": None,
                "seconds": 1,
                "summaries": [],
                "decision": [],
            }
        ],
    }
    single_blocked = {
        **json.loads(json.dumps(legacy_pass)),
        "seq": legacy_pass["seq"] + 1,
        "selection_mode": "full",
        "passed": False,
        "final_result": "incomplete",
        "checks": [
            {
                "name": "tests",
                "command": "pytest",
                "returncode": None,
                "skipped": "ruff failed",
                "summaries": [],
                "decision": [],
            }
        ],
    }
    assert (
        verify._covered_checks(
            tmp_path, [*runs, legacy_pass, single_blocked], tree, decision, slug="demo"
        )["tests"].origin_run
        == legacy_pass["seq"]
    )

    dual_null_full_skip = {
        **json.loads(json.dumps(single_blocked)),
        "checks": [single_blocked["checks"][0], dict(single_blocked["checks"][0])],
    }
    assert "tests" not in verify._covered_checks(
        tmp_path, [*runs, legacy_pass, dual_null_full_skip], tree, decision, slug="demo"
    )

    records_path = verify._records_path(tmp_path, "demo")
    verify._save_records(records_path, [*runs, legacy_pass, dual_null_full_skip])
    reexecuted = verify.run_for_merge(state.load(tmp_path, "demo"), target=advanced_target)
    assert reexecuted.passed and _starts(tmp_path, "cfg-tests") == 2
    assert (
        next(c for c in reexecuted.checks if c.name == "tests" and not c.generated).origin_run
        is None
    )

    # Refusal proof (F8 configured failure control): failing configured `unit-readiness` forces rerun.
    (tmp_path / "report" / "fail-cfg-readiness").write_text("1", encoding="utf-8")
    assert not verify.run_with_wait(
        _set_open_stage(state.load(tmp_path, "demo"), "close", 3), rerun=True
    ).passed
    (tmp_path / "report" / "fail-cfg-readiness").unlink()
    after_cfg_fail = verify.run_for_merge(state.load(tmp_path, "demo"), target=advanced_target)
    assert after_cfg_fail.passed and _starts(tmp_path, "cfg-readiness") == 3

    # Plugin-substring configured prerequisite skip in a pre-provenance `--full` run stays configured.
    plugin_cmd = [sys.executable, "-m", "pytest", "-p", "adlc_pytest_plugin", "--version"]
    _write_checks_config(
        tmp_path,
        commands=[{"name": "tests", "command": plugin_cmd, "scope": "static", "paths": ["web/"]}],
    )
    plugin_static_pass = verify.run_with_wait(_set_open_stage(state.load(tmp_path, "demo"), "close", 4))
    assert plugin_static_pass.passed
    plugin_runs, plugin_tree, plugin_decision = _delivery_facts(tmp_path, advanced_target)
    assert (
        verify._covered_checks(tmp_path, plugin_runs, plugin_tree, plugin_decision, slug="demo")["tests"].origin_run
        == plugin_static_pass.seq
    )
    plugin_full_skip = {
        **json.loads(json.dumps(plugin_runs[-1])),
        "seq": plugin_runs[-1]["seq"] + 1,
        "scope": "final",
        "passed": False,
        "checks": [
            {
                "name": "tests",
                "command": " ".join(plugin_cmd),
                "returncode": 0,
                "skipped": "prereq failed",
                "summaries": [],
                "decision": [],
            }
        ],
    }
    assert "tests" not in verify._covered_checks(
        tmp_path, [*plugin_runs, plugin_full_skip], plugin_tree, plugin_decision, slug="demo"
    )


def test_disabled_command_check_is_skipped_everywhere(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`enabled: false` skips a configured static or final check in verification
    and avoids acquiring the heavy-run lock while keeping its path declarations."""
    ws, _ = _init_review_reuse_fixture(
        tmp_path, git_template, clone_repository, monkeypatch, unit_lock="none"
    )
    target = subprocess.check_output(
        ["git", "rev-parse", "main"], cwd=tmp_path, text=True
    ).strip()
    cfg_path = tmp_path / ".adlc" / "config.yml"
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    for entry in raw["checks"]["commands"]:
        if entry["name"] == "browser-e2e":
            entry["enabled"] = False
    raw["checks"]["commands"].append(
        {
            "name": "disabled-static",
            "command": [sys.executable, "-c", "raise SystemExit(1)"],
            "scope": "static",
            "enabled": False,
            "paths": ["web/"],
        }
    )
    cfg_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    subprocess.run(["git", "add", ".adlc/config.yml"], cwd=tmp_path, check=True)
    _commit_change(tmp_path, "web/app.ts", "export const x = 9;\n", "web edit")
    held_calls = _spy_heavy_run_held(monkeypatch)

    assert not affected.is_static_check_input("web/app.ts", root=tmp_path)

    static_report = verify.run_with_wait(ws)
    assert static_report.passed
    assert all(c.name != "disabled-static" for c in static_report.checks)

    debug_report = verify.run_debug_cases(ws, [], feature=False)
    assert debug_report is not None and debug_report.passed
    assert all(c.name != "browser-e2e" for c in debug_report.checks)
    assert _starts(tmp_path, "browser") == 0
    assert len(held_calls) == 0

    merge_report = verify.run_for_merge(ws, target=target)
    assert merge_report.passed
    assert all(c.name not in ("browser-e2e", "disabled-static") for c in merge_report.checks)
    assert _starts(tmp_path, "browser") == 0


def test_pytest_suite_selection_changed_tests_and_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`checks.pytest.<suite>.selection: changed-tests` limits automatic and
    delivery selection to changed test modules of that suite without falling
    back to the whole suite or adding smoke/qualified readers, preserves full
    reach invalidation for retention, and keeps `--full` whole-suite; `none`
    skips the suite outside explicit named runs and `--full`."""
    (tmp_path / ".adlc").mkdir()
    (tmp_path / "backend" / "services").mkdir(parents=True)
    (tmp_path / "backend" / "tests" / "integration").mkdir(parents=True)
    (tmp_path / "backend" / "services" / "billing.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "backend" / "tests" / "test_unit.py").write_text("def test_u(): pass\n", encoding="utf-8")
    (tmp_path / "backend" / "tests" / "integration" / "test_changed.py").write_text(
        "def test_c(): pass\n", encoding="utf-8"
    )
    (tmp_path / "backend" / "tests" / "integration" / "test_other.py").write_text(
        "def test_o(): pass\n", encoding="utf-8"
    )
    (tmp_path / "backend" / "tests" / "integration" / "test_migrations.py").write_text(
        "def test_mig(): pass\n", encoding="utf-8"
    )
    (tmp_path / "backend" / "tests" / "integration" / "test_audit.py").write_text(
        "def test_integ_audit(): pass\n", encoding="utf-8"
    )
    (tmp_path / ".adlc" / "test-map.yml").write_text(
        "version: 1\n"
        "source_trees: [backend/]\n"
        "test_trees: [backend/tests/]\n"
        "integration_tree: backend/tests/integration/\n"
        "schema_trees:\n"
        "  migrations: backend/alembic/versions/\n"
        "  migration_check: backend/tests/integration/test_migrations.py\n"
        "smoke:\n"
        "  application: [backend/tests/test_unit.py]\n"
        "source_audits:\n"
        "  all:\n"
        "    - backend/tests/integration/test_audit.py::test_integ_audit\n",
        encoding="utf-8",
    )

    def _write_cfg(integration_selection: str) -> None:
        (tmp_path / ".adlc" / "config.yml").write_text(
            "version: 1\n"
            "checks:\n"
            "  pytest:\n"
            "    unit:\n"
            "      lock: none\n"
            "    integration:\n"
            f"      selection: {integration_selection}\n",
            encoding="utf-8",
        )

    decision_with_test = affected.Decision(
        selection=("backend/tests/integration",),
        reason="uncovered backend/services/billing.py",
        test_group="application",
        changed=(
            "backend/services/billing.py",
            "backend/tests/integration/test_changed.py",
        ),
        baseline="abc123",
        unit_selection=("backend/tests/test_unit.py",),
        unit_narrowed=True,
        integration_narrowed=False,
        suite_problems={"integration": "unresolved: backend/services/billing.py"},
        qualified_readers=("backend/tests/integration/test_other.py",),
    )

    _write_cfg("changed-tests")
    scopes = verify.resolve_suite_scopes(tmp_path, decision_with_test, "reach")
    assert scopes["integration"]["status"] == "bounded"
    assert scopes["integration"]["modules"] == ["backend/tests/integration/test_changed.py"]

    # Retention check still ignores suite selection override so a source edit
    # invalidates an earlier pass of the changed integration test.
    raw_scopes = verify.resolve_suite_scopes(
        tmp_path, decision_with_test, "reach", respect_config=False
    )
    assert raw_scopes["integration"]["status"] == "unresolved"

    # Explicit `--full` expands integration to all modules.
    full_scopes = verify.resolve_suite_scopes(tmp_path, decision_with_test, "full")
    assert set(full_scopes["integration"]["modules"]) == {
        "backend/tests/integration/test_changed.py",
        "backend/tests/integration/test_other.py",
        "backend/tests/integration/test_migrations.py",
        "backend/tests/integration/test_audit.py",
    }

    # Delivery preparation and required subjects skip smoke and qualified readers,
    # while keeping configured source_audits and migration delivery_additions.
    monkeypatch.setattr(affected, "tree_hash", lambda _r, _s=None: "tree1")
    prepared = verify.prepare_selected_cases(
        tmp_path, "demo", decision_with_test, [], "reach", retain_from="final"
    )
    assert prepared.scopes["integration"]["status"] == "bounded"
    assert prepared.scopes["integration"]["modules"] == [
        "backend/tests/integration/test_changed.py"
    ]
    assert prepared.additions["integration"] == [
        "backend/tests/integration/test_changed.py"
    ]
    assert prepared.settings is not None
    required, _ = verify._required_delivery_subjects(
        tmp_path,
        decision_with_test,
        prepared.scopes,
        prepared.additions,
        prepared.settings.source_audits,
        [],
        "final",
    )
    assert required["integration"] == [
        "backend/tests/integration/test_changed.py",
        "backend/tests/integration/test_audit.py::test_integ_audit",
    ]

    # Source-only change selects 0 integration tests and stays bounded, while
    # a migration change under `schema_trees.migrations` still selects `migration_check`.
    from dataclasses import replace

    source_only = replace(decision_with_test, changed=("backend/services/billing.py",))
    scopes_empty = verify.resolve_suite_scopes(tmp_path, source_only, "reach")
    assert scopes_empty["integration"]["status"] == "bounded"
    assert scopes_empty["integration"]["modules"] == []

    migration_change = replace(
        decision_with_test,
        changed=("backend/alembic/versions/0001_init.py",),
    )
    scopes_mig = verify.resolve_suite_scopes(tmp_path, migration_change, "reach")
    assert scopes_mig["integration"]["modules"] == [
        "backend/tests/integration/test_migrations.py"
    ]
    prepared_mig = verify.prepare_selected_cases(
        tmp_path, "demo", migration_change, [], "reach", retain_from="final"
    )
    assert prepared_mig.additions["integration"] == [
        "backend/tests/integration/test_migrations.py"
    ]

    # `selection: none` skips changed integration test modules, migration_check, and
    # source_audits outside `--full`, while explicit named runs and `--feature` readers execute.
    _write_cfg("none")
    scopes_none = verify.resolve_suite_scopes(tmp_path, decision_with_test, "reach")
    assert scopes_none["integration"]["status"] == "bounded"
    assert scopes_none["integration"]["modules"] == []
    scopes_none_mig = verify.resolve_suite_scopes(tmp_path, migration_change, "reach")
    assert scopes_none_mig["integration"]["modules"] == []
    full_none = verify.resolve_suite_scopes(tmp_path, decision_with_test, "full")
    assert len(full_none["integration"]["modules"]) == 4
    named_decision = verify._select_named_cases(
        {"integration": ["backend/tests/integration/test_other.py"]}, "abc123"
    )
    for mode_name in ("changed-tests", "none"):
        _write_cfg(mode_name)
        named_scopes = verify.resolve_suite_scopes(tmp_path, named_decision, "reach")
        assert named_scopes["integration"]["modules"] == [
            "backend/tests/integration/test_other.py"
        ]
    prepared_reader = verify.prepare_selected_cases(
        tmp_path,
        "demo",
        decision_with_test,
        [],
        "reach",
        retain_from="debug",
        delivery_shape=True,
        readers={"integration": ["backend/tests/integration/test_other.py"]},
    )
    assert prepared_reader.scopes["integration"]["modules"] == [
        "backend/tests/integration/test_other.py"
    ]
    # Unresolved delivery failures stay owed even under `selection: none`.
    owed_node = "backend/tests/integration/test_other.py::test_o"
    owed_runs = [
        {
            "seq": 1,
            "scope": "final",
            "suites": {"integration": {"cases": {owed_node: {"outcome": "failed"}}}},
        }
    ]
    owed_required, _ = verify._required_delivery_subjects(
        tmp_path,
        decision_with_test,
        verify.resolve_suite_scopes(tmp_path, decision_with_test, "reach"),
        {s: [] for s in verify.SUITES},
        {"all": (), "adlc": ()},
        owed_runs,
        "final",
    )
    assert owed_required["integration"] == [owed_node]

    # Delivery policy accepts final evidence when `integration` uses `changed-tests`
    # and deliberately omits `qualified_readers` from `integration`.
    _write_cfg("changed-tests")
    passing_phases = {
        "setup": {"outcome": "passed", "xfail": False, "seconds": 0.0},
        "call": {"outcome": "passed", "xfail": False, "seconds": 0.0},
        "teardown": {"outcome": "passed", "xfail": False, "seconds": 0.0},
    }
    passing_run = {
        "seq": 1,
        "test_group": "application",
        "suites": {
            "adlc": {
                "status": "bounded",
                "collection": "complete",
                "execution": "complete",
                "modules": [],
                "ids": [],
                "required_ids": [],
                "required_subjects": [],
                "missing_required": [],
                "uncollected": [],
                "unfinished": [],
                "pending": [],
                "failures": {},
                "started": {},
                "cases": {},
            },
            "unit": {
                "status": "bounded",
                "collection": "complete",
                "execution": "complete",
                "modules": ["backend/tests/test_unit.py"],
                "ids": ["backend/tests/test_unit.py::test_u"],
                "required_ids": ["backend/tests/test_unit.py::test_u"],
                "required_subjects": ["backend/tests/test_unit.py"],
                "missing_required": [],
                "uncollected": [],
                "unfinished": [],
                "pending": [],
                "failures": {},
                "started": {},
                "cases": {
                    "backend/tests/test_unit.py::test_u": {
                        "outcome": "passed",
                        "phases": passing_phases,
                    }
                },
            },
            "integration": {
                "status": "bounded",
                "collection": "complete",
                "execution": "complete",
                "modules": [
                    "backend/tests/integration/test_changed.py",
                    "backend/tests/integration/test_audit.py",
                ],
                "ids": [
                    "backend/tests/integration/test_changed.py::test_c",
                    "backend/tests/integration/test_audit.py::test_integ_audit",
                ],
                "required_ids": [
                    "backend/tests/integration/test_changed.py::test_c",
                    "backend/tests/integration/test_audit.py::test_integ_audit",
                ],
                "required_subjects": [
                    "backend/tests/integration/test_changed.py",
                    "backend/tests/integration/test_audit.py::test_integ_audit",
                ],
                "missing_required": [],
                "uncollected": [],
                "unfinished": [],
                "pending": [],
                "failures": {},
                "started": {},
                "cases": {
                    "backend/tests/integration/test_changed.py::test_c": {
                        "outcome": "passed",
                        "phases": passing_phases,
                    },
                    "backend/tests/integration/test_audit.py::test_integ_audit": {
                        "outcome": "passed",
                        "phases": passing_phases,
                    },
                },
            },
        },
    }
    assert verify.has_delivery_policy(passing_run, tmp_path, decision=decision_with_test)
    # Omitting `schema_trees.migration_check` on a migration edit fails delivery policy
    # under `changed-tests` and passes only under `selection: none`.
    assert not verify.has_delivery_policy(passing_run, tmp_path, decision=migration_change)
    # Under `changed-tests`, omitting the integration source audit fails delivery policy,
    # whereas `selection: none` does not require it.
    import copy

    run_without_audit = copy.deepcopy(passing_run)
    integ_no_audit = run_without_audit["suites"]["integration"]
    integ_no_audit["modules"] = ["backend/tests/integration/test_changed.py"]
    integ_no_audit["ids"] = ["backend/tests/integration/test_changed.py::test_c"]
    integ_no_audit["required_ids"] = ["backend/tests/integration/test_changed.py::test_c"]
    integ_no_audit["required_subjects"] = ["backend/tests/integration/test_changed.py"]
    integ_no_audit["cases"].pop(
        "backend/tests/integration/test_audit.py::test_integ_audit"
    )
    assert not verify.has_delivery_policy(
        run_without_audit, tmp_path, decision=decision_with_test
    )
    _write_cfg("none")
    assert verify.has_delivery_policy(
        run_without_audit, tmp_path, decision=decision_with_test
    )
    assert verify.has_delivery_policy(
        run_without_audit, tmp_path, decision=migration_change
    )
    _write_cfg("reach")
    assert not verify.has_delivery_policy(passing_run, tmp_path, decision=decision_with_test)

    # Disabled deferred checks are excluded from `deferred_check_names` and default
    # `final_check_names`, while `include_disabled=True` retains them for batch regression.
    (tmp_path / ".adlc" / "config.yml").write_text(
        "version: 1\n"
        "checks:\n"
        "  commands:\n"
        "    - name: browser-e2e\n"
        "      command: [echo, ok]\n"
        "      scope: final\n"
        "      enabled: false\n"
        "      requires:\n"
        "        urls: [http://localhost:8100/health]\n",
        encoding="utf-8",
    )
    assert verify.deferred_check_names(tmp_path) == ()
    assert verify.final_check_names(tmp_path) == ()
    assert verify.final_check_names(tmp_path, include_disabled=True) == ("browser-e2e",)


def test_run_with_wait_reuses_declared_input_static_checks_and_honors_invalidation(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AD-701, items 6 and 7. Only a covered command can skip execution."""
    monkeypatch.setattr(
        verify, "RECORDS_CHECK", ("records", tuple(_counting("records")))
    )
    monkeypatch.delenv("DEBUG", raising=False)
    _write_start_counter(tmp_path)
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {
                "name": "web-lint",
                "command": _counting("lint"),
                "paths": ["web/src/"],
                "invalidate_on": ["web/tsconfig.json"],
                "prerequisite": _counting("lint-prereq"),
            },
            {"name": "always", "command": _counting("always"), "paths": []},
        ],
    )
    _commit_change(
        tmp_path, "web/src/app.ts", "export const app = 2;\n", "feature edit"
    )

    def run(*, rerun: bool = False) -> verify.Report:
        return verify.run_with_wait(state.load(tmp_path, ws.slug), rerun=rerun)

    def lint(report: verify.Report) -> verify.Check:
        return next(c for c in report.checks if c.name == "web-lint")

    first = run()
    assert first.passed
    (ws.directory / "notes.md").write_text("record update\n")
    _commit_change(tmp_path, "unrelated/readme.txt", "hello\n", "unrelated edit")
    second = run()
    assert second.passed and lint(second).origin_run == first.seq
    assert lint(second).seconds is None
    assert _starts(tmp_path, "lint") == _starts(tmp_path, "lint-prereq") == 1
    assert _starts(tmp_path, "always") == _starts(tmp_path, "records") == 2

    forced = run(rerun=True)
    assert forced.passed and lint(forced).origin_run is None
    assert _starts(tmp_path, "lint") == _starts(tmp_path, "lint-prereq") == 2
    assert lint(run()).origin_run == forced.seq

    def expect_execution() -> None:
        starts = _starts(tmp_path, "lint")
        current = run()
        assert current.passed and lint(current).origin_run is None
        assert _starts(tmp_path, "lint") == starts + 1

    _commit_change(tmp_path, "web/tsconfig.json", '{"strict": true}\n', "config edit")
    expect_execution()
    monkeypatch.setenv("DEBUG", "1")
    expect_execution()
    with (tmp_path / ".adlc/config.yml").open("a") as stream:
        stream.write("\n# updated\n")
    expect_execution()
    _commit_change(tmp_path, "web/src/app.ts", "export const app = 3;\n", "input edit")
    expect_execution()

    # A forced failure arrives after selection and before the pending run saves.
    run_all = verify.run_all
    for failure in ("fail-lint", "fail-lint-prereq"):
        marker = tmp_path / "report" / failure

        def overlap(*args: Any, marker: Path = marker, **kwargs: Any) -> verify.Report:
            report = run_all(*args, **kwargs)
            monkeypatch.setattr(verify, "run_all", run_all)
            marker.touch()
            assert not run(rerun=True).passed
            marker.unlink()
            return report

        monkeypatch.setattr(verify, "run_all", overlap)
        pending = run()
        assert not pending.passed and lint(pending).origin_run is None
        assert not _verification_runs(tmp_path)[-1]["passed"]
        expect_execution()


@pytest.mark.parametrize("backend_selected", [True, False])
def test_static_edit_during_reuse_preserves_only_covered_results(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
    backend_selected: bool,
) -> None:
    """AD-701, items 6 and 7. The edit can also select a new command."""
    _write_start_counter(tmp_path)
    records = _script(
        tmp_path,
        "edit_during_records",
        "from pathlib import Path\n"
        "if Path('report/edit').exists():\n"
        "    Path('backend.py').write_text('value = 2')",
    )
    monkeypatch.setattr(verify, "RECORDS_CHECK", ("records", records))
    ws = _init_selection_git_fixture(
        tmp_path,
        git_template,
        clone_repository,
        commands=[
            {"name": "web", "command": _counting("web"), "paths": ["web/src/"]},
            {
                "name": "backend",
                "command": _counting("backend"),
                "paths": ["backend.py"],
            },
        ],
    )
    _commit_change(tmp_path, "web/src/app.ts", "export const app = 2;\n", "web edit")
    if backend_selected:
        _commit_change(tmp_path, "backend.py", "value = 1", "backend edit")
    first = verify.run_with_wait(ws)
    assert first.passed
    (tmp_path / "report/edit").touch()
    changed = verify.run_with_wait(state.load(tmp_path, ws.slug))
    assert not changed.one_tree and not changed.passed
    saved = _verification_runs(tmp_path)[-1]
    assert not saved["passed"]
    checks = {c["name"]: c for c in saved["checks"]}
    assert checks["web"]["origin_run"] == first.seq
    if backend_selected:
        assert checks["backend"]["returncode"] is None
        assert checks["backend"].get("origin_run") is None
    assert verify.run_with_wait(state.load(tmp_path, ws.slug)).passed
    assert _starts(tmp_path, "web") == 1
    assert _starts(tmp_path, "backend") == (2 if backend_selected else 1)


def test_linked_worktrees_keep_both_verification_results(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """Item 2. Both worktrees append to the same verification history."""
    from concurrent.futures import ThreadPoolExecutor

    primary, linked = tmp_path / "primary", tmp_path / "linked"
    primary.mkdir()
    ws = _verify_workspace(primary, git_template, clone_repository)
    subprocess.run(["git", "add", "-A"], cwd=primary, check=True)
    subprocess.run(["git", "commit", "-qm", "feature"], cwd=primary, check=True)
    subprocess.run(
        ["git", "worktree", "add", "-q", "--detach", str(linked)],
        cwd=primary,
        check=True,
    )
    other = state.load(linked, ws.slug)
    passed = _report()
    failed = _report(checks=[verify.Check("lint", "make lint", returncode=1)])
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(verify._record, other, failed)
        verify._record(ws, passed)
        writer.result()
    assert passed.seq != failed.seq
    assert {r["seq"]: r["passed"] for r in _verification_runs(primary)} == {
        passed.seq: True,
        failed.seq: False,
    }
