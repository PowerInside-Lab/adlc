"""The test selector (`adlc.affected`) is an allowlist, and every uncertainty
runs the whole suite.

The table below is the rule: every row states a change set and the selection
it must produce.

Three shapes of defect the code review found, each with its regression here:

* a Git path that the ingestion mangles or drops — real repositories,
  built in a temporary directory, not synthetic strings;
* a selection that escapes the integration tree — the declared selection this
  once guarded is gone, and `test_adlc_reach.py` guards the map that replaced
  it;
* a proved-safe-tree claim the drift check cannot actually see — an AST audit
  replaces the line grep that missed a path built on one line and read on the
  next.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import yaml

import adlc.affected as affected
from _repo import write_fixture_test_map
from adlc import config, prediction, reach, verify, workspace
from adlc.affected import (
    change_set,
    classify,
    is_adlc_code,
    is_adlc_only,
    is_safe,
    selection_base,
)

ADLC_TEST_SUITE = "tests/"
FULL_SUITE = "backend/tests/integration"


@pytest.mark.parametrize("condition", ["source", "test", "always-full", "declared-reader", "discovered-reader", "unknown", "unreadable", "rename-source"])
def test_python_exemption_requires_proven_absence_of_readers(
    tmp_path: Path, condition: str,
) -> None:
    """Keep-list 6: one unknown or Python input prevents an unrelated-check exemption."""
    declarations = {
        "safe_trees": ["web/", "backend/"],
        "safe_root_files": ["client.json", "requirements.txt"],
        "reverse_map": {"web/": [], "client.json": [], "backend/": [], "requirements.txt": []},
    }
    write_fixture_test_map(tmp_path, overrides=declarations)
    changed = ["web/app.js", "client.json"]
    assert affected.python_independent_paths(changed, root=tmp_path)
    if condition in ("source", "test", "always-full", "rename-source"):
        changed.append({
            "source": "backend/app.py", "test": "backend/tests/test_app.py",
            "always-full": "requirements.txt", "rename-source": "backend/old.py",
        }[condition])
    elif condition == "declared-reader":
        declarations["reverse_map"]["web/"] = ["backend/tests/test_app.py"]
        write_fixture_test_map(tmp_path, overrides=declarations)
    elif condition == "unknown":
        declarations["reverse_map"].pop("web/")
        write_fixture_test_map(tmp_path, overrides=declarations)
    else:
        reader = tmp_path / "backend/tests/test_app.py"
        reader.parent.mkdir(parents=True)
        reader.write_text("INPUT = 'web/app.js'\n" if condition == "discovered-reader" else "invalid syntax !\n")
    assert not affected.python_independent_paths(changed, root=tmp_path)

#: The unit module that reads the generated scenario catalog in fixture repos.
CATALOG_READERS = ("tools/cli_tests/test_catalog_docs.py",)

#: A feature document that a unit module reads: the frozen judge cases.
FEATURE_DOCUMENT = "docs/features/archive/demo-eval/evaluation/cases.json"
FEATURE_READER = "tools/persona_harness_tests/test_judge.py"


@pytest.fixture(scope="module")
def fixture_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("affected-fixture")
    write_fixture_test_map(root, config_overrides={
        "paths": {"decisions_dir": "docs/decisions"},
        "checks": {"commands": [{
            "name": "fixture-lint", "command": ["true"],
            "paths": ["frontend/", "backend/", "worker/", "tools/", "scripts/", "Makefile", "ruff.toml", "pyrightconfig.json", "version.txt"],
            "exclude_paths": ["scripts/db-reset.sh"],
        }]},
    })
    for rel, content in (
        ("tests/test_adlc_sample.py", "def test_sample():\n    pass\n"),
        ("tools/__init__.py", ""),
        ("tools/persona_harness/__init__.py", ""),
        ("tools/persona_harness/mailpit.py", "MAILPIT = True\n"),
        (
            "tools/persona_harness_tests/test_mailpit.py",
            "from tools.persona_harness import mailpit\ndef test_m():\n    assert mailpit.MAILPIT\n",
        ),
        ("tools/cli/templates/demo.json", "{}\n"),
    ):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root

#: The one integration module that reads `.gitignore` and `.dockerignore`.
BUILD_CONTEXT_INTEGRATION = "backend/tests/integration/test_docker_build_context.py"

#: The whole unit suite, in the tables below: no narrowing at all.
WHOLE_UNIT = None

#: (case, change set, expected selection). An empty selection means the
#: integration suite is skipped.
CLASSIFIER_TABLE: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("a worker path", ("worker/main.py",), (FULL_SUITE,)),
    ("the requirements file", ("requirements.txt",), (FULL_SUITE,)),
    ("the gitignore", (".gitignore",), (BUILD_CONTEXT_INTEGRATION,)),
    ("a non-ADLC test module", ("backend/tests/test_capabilities.py",), (FULL_SUITE,)),
    ("a deleted backend file", ("backend/services/gone.py",), (FULL_SUITE,)),
    ("an untracked backend file", ("backend/scratch.py",), (FULL_SUITE,)),
    ("an unknown top-level path", ("envs_files/api/api.Dockerfile",), (FULL_SUITE,)),
    ("a leading-dot-slash backend path", ("./backend/main.py",), (FULL_SUITE,)),
    # Git permits a leading space, and `strip()` turned these into hits.
    ("a leading-space root file", (" AGENTS.md",), (FULL_SUITE,)),
    ("a leading-space docs-like path", (" docs/not-the-docs-tree.py",), (FULL_SUITE,)),
    ("a leading-space tools-like path", (" tools/not-tools.py",), (FULL_SUITE,)),
)


@pytest.mark.parametrize(
    ("case", "changed", "expected"),
    CLASSIFIER_TABLE,
    ids=[row[0] for row in CLASSIFIER_TABLE],
)
def test_the_classifier_decides_each_change_set(
    fixture_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    changed: tuple[str, ...],
    expected: tuple[str, ...],
) -> None:
    monkeypatch.setenv("ADLC_CHECKOUT_ROOT", str(fixture_repo))
    decision = classify(changed)
    if expected == (FULL_SUITE,):
        assert decision.selection == (), case
        assert (
            decision.suite_problems and "integration" in decision.suite_problems
        ), case
    else:
        assert decision.selection == expected, case


#: (case, change set): a change set with a path outside the ADLC trees, or a
#: path that only looks like one, never takes the ADLC narrowing, so the whole
#: unit suite and the whole integration suite run.
ADLC_TABLE: tuple[tuple[str, tuple[str, ...]], ...] = (
    # A record beside backend code keeps the whole application selection; only
    # the test-group word changes (see `TEST_GROUP_TABLE`).
    ("a record mixed with backend", ("docs/features/x/plan.md", "backend/main.py")),
    (
        "ADLC code mixed with backend",
        ("src/adlc/affected.py", "backend/main.py"),
    ),
    ("ADLC mixed with the Makefile", ("Makefile", "docs/features/x/plan.md")),
    ("a leading-space ADLC-like path", (" docs/features/x/plan.md",)),
)


@pytest.mark.parametrize(
    ("case", "changed"),
    ADLC_TABLE,
    ids=[row[0] for row in ADLC_TABLE],
)
def test_an_adlc_change_beside_another_path_runs_the_whole_suites(
    fixture_repo: Path, case: str, changed: tuple[str, ...]
) -> None:
    """The narrowing applies to a change set entirely inside the ADLC trees
    and to nothing else: mixed and leading-space paths run the whole unit and
    integration suites."""
    decision = classify(changed, root=fixture_repo)
    assert decision.selection == (), case
    assert decision.suite_problems and "integration" in decision.suite_problems
    assert not decision.narrows_unit, case


#: (case, change set, expected test group). The test group decides which
#: suites run: `adlc` the ADLC suite alone, `application` the application
#: suites alone, `mixed` both. ADLC code beside application code selects both,
#: and a path that only looks like a record never leaves the application
#: suites out.
TEST_GROUP_TABLE: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        "the test selector beside backend",
        (".adlc/rules/implement.md", "backend/x.py"),
        "mixed",
    ),
    ("AGENTS.md beside backend", ("AGENTS.md", "backend/x.py"), "mixed"),
    (
        "the docs/features README beside backend",
        ("docs/features/README.md", "backend/x.py"),
        "mixed",
    ),
    (
        "the decision-log README beside backend",
        ("docs/decisions/README.md", "backend/x.py"),
        "mixed",
    ),
    (
        "the Makefile beside a workspace",
        ("Makefile", "docs/features/x/plan.md"),
        "mixed",
    ),
    ("backend alone", ("backend/x.py",), "application"),
    # Git permits a leading space; the path is then unknown, not a record.
    ("a leading-space record-like path", (" docs/features/x/plan.md",), "application"),
)


@pytest.mark.parametrize(
    ("case", "changed", "group"),
    TEST_GROUP_TABLE,
    ids=[row[0] for row in TEST_GROUP_TABLE],
)
def test_the_test_group_rule_decides_each_change_set(
    fixture_repo: Path, case: str, changed: tuple[str, ...], group: str
) -> None:
    decision = classify(changed, root=fixture_repo)
    assert decision.test_group == group, case
    if group == "application":
        assert ADLC_TEST_SUITE not in decision.unit_selection, case


def test_a_record_tree_is_inside_the_adlc_trees_but_not_the_code_trees(
    fixture_repo: Path,
) -> None:
    """The two predicates disagree on exactly the record trees: a record is
    ADLC-only, so the narrowing applies, and not ADLC code, so it does not
    select the suite. The contracts and the root files are both."""
    tm = config.load_test_map(fixture_repo)
    trees = (*tm.adlc_code_trees, *tm.adlc_record_trees)
    for tree in tm.adlc_record_trees:
        assert tree in trees
        assert is_adlc_only(f"{tree}x.md", root=fixture_repo) and not is_adlc_code(
            f"{tree}x.md", root=fixture_repo
        ), tree
    for tree in tm.adlc_code_trees:
        assert tree in trees
        assert is_adlc_only(tree, root=fixture_repo) and is_adlc_code(
            tree, root=fixture_repo
        ), tree
    for path in tm.adlc_code_files:
        assert is_adlc_only(path, root=fixture_repo) and is_adlc_code(
            path, root=fixture_repo
        ), path
        assert not is_adlc_code(f"{path}.bak", root=fixture_repo), path


#: (case, change set, expected unit selection, expected integration selection),
#: classified in full mode and in reach mode alike. Full mode bypasses the local
#: coverage map and nothing else: the ADLC trees, the proved-safe trees, and
#: the declared reverse map are committed rules that a test proves, and they
#: decide in every mode. The close of `adlc-clickup-delivery` ran 1,416
#: integration tests because one analysis document under `docs/` made the
#: test group mixed and the full-mode short circuit then fired before the
#: proved-safe check.
FULL_MODE_TABLE: tuple[
    tuple[str, tuple[str, ...], tuple[str, ...] | None, tuple[str, ...]], ...
] = (
    (
        "an ADLC feature beside one analysis document",
        (
            ".agents/skills/adlc/SKILL.md",
            "docs/features/x/adlc.yml",
            "docs/(analysis) ADLC operator handoffs.md",
        ),
        (),
        (),
    ),
    (
        "ADLC mixed with the scenario catalog",
        ("docs/features/x/plan.md", "docs/scenario-catalog.md"),
        CATALOG_READERS,
        (),
    ),
    # A proved-safe tree with no declared readers keeps the whole unit suite
    # when no repository is given to search; `test_a_proved_safe_python_path_
    # selects_the_modules_that_import_it` searches the real one.
    ("a tools helper", ("tools/slow_tier.py",), WHOLE_UNIT, ()),
    ("a backend path", ("backend/services/answers.py",), WHOLE_UNIT, (FULL_SUITE,)),
    (
        "a docs change mixed with backend",
        ("docs/x.md", "backend/main.py"),
        WHOLE_UNIT,
        (FULL_SUITE,),
    ),
    # A root file read only by its declared readers selects them in both
    # suites. One `.gitignore` edit sent every full-mode run of
    # `adlc-orca-driver` to the whole application suite.
    (
        "the gitignore beside an operations document",
        (".gitignore", "docs/operations/orca-ade.md"),
        (
            "backend/tests/test_dev_database_reset.py",
            "backend/tests/test_docker_build_context.py",
        ),
        (BUILD_CONTEXT_INTEGRATION,),
    ),
    (
        "the dockerignore",
        (".dockerignore",),
        ("backend/tests/test_docker_build_context.py",),
        (BUILD_CONTEXT_INTEGRATION,),
    ),
    (
        "the gitignore beside backend",
        (".gitignore", "backend/main.py"),
        WHOLE_UNIT,
        (FULL_SUITE,),
    ),
    ("the Makefile", ("Makefile",), WHOLE_UNIT, (FULL_SUITE,)),
    ("the version file", ("version.txt",), WHOLE_UNIT, (FULL_SUITE,)),
    ("an unknown root file", ("some-new-thing.yml",), WHOLE_UNIT, (FULL_SUITE,)),
)


@pytest.mark.parametrize(
    ("case", "changed", "unit", "integration"),
    FULL_MODE_TABLE,
    ids=[row[0] for row in FULL_MODE_TABLE],
)
def test_full_mode_bypasses_only_the_coverage_map(
    fixture_repo: Path,
    case: str,
    changed: tuple[str, ...],
    unit: tuple[str, ...] | None,
    integration: tuple[str, ...],
) -> None:
    for mode in ("full", "reach"):
        decision = classify(changed, mode=mode, root=fixture_repo)
        if mode == "reach" and integration == (FULL_SUITE,):
            assert decision.selection == ()
            assert decision.suite_problems and "integration" in decision.suite_problems
        else:
            assert decision.selection == integration, f"{case} ({mode})"
        if unit is None:
            assert not decision.narrows_unit, f"{case} ({mode})"
        else:
            assert decision.narrows_unit, f"{case} ({mode})"
            assert decision.unit_selection == unit, f"{case} ({mode})"


def test_a_leading_space_is_never_trimmed_away(fixture_repo: Path) -> None:
    """`" AGENTS.md"` is not `AGENTS.md`; a real file may carry that name."""
    for path in (" AGENTS.md", " docs/x.py", " .agents/skills/adlc/SKILL.md"):
        assert not is_safe(path, root=fixture_repo)


# --- Real repositories ------------------------------------------------


@pytest.fixture(scope="session")
def _selection_base_repository(
    tmp_path_factory: pytest.TempPathFactory,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> Path:
    """The fixed base commit every `temporary_repository` clones.

    Built once per session: the base commit (`docs/note.md`,
    `terraform/deploy.sh`) never varies, only the commits a test adds after it.
    """
    base = tmp_path_factory.mktemp("selection-base-repo")
    clone_repository(git_template, base)
    write_fixture_test_map(base, config_overrides={
        "paths": {"decisions_dir": "docs/decisions"},
        "checks": {"commands": [{
            "name": "fixture-lint", "command": ["true"],
            "paths": ["frontend/", "backend/", "worker/", "tools/", "scripts/", "Makefile", "ruff.toml", "pyrightconfig.json", "version.txt"],
            "exclude_paths": ["scripts/db-reset.sh"],
        }]},
    })
    (base / "docs").mkdir()
    (base / "terraform").mkdir()
    (base / "terraform" / "deploy.sh").write_text("echo deploy\n")
    (base / "docs" / "note.md").write_text("note\n")
    subprocess.run(["git", "add", "-A"], cwd=base, check=True, capture_output=True)
    # No background maintenance: it writes `.git/objects/maintenance.lock`
    # while each test copies this repository, and the copy fails on the lock
    # file that vanished mid-copy.
    subprocess.run(
        ["git", "-c", "maintenance.auto=false", "commit", "-q", "-m", "base"],
        cwd=base,
        check=True,
        capture_output=True,
    )
    return base


@pytest.fixture
def temporary_repository(
    tmp_path: Path,
    _selection_base_repository: Path,
    clone_repository: Callable[[Path, Path], None],
) -> Iterator[Path]:
    """A real Git repository, because rename detection is a Git behaviour.

    The synthetic-string table above cannot see it: Git decides on its own
    whether to report a rename as one path or two.
    """
    clone_repository(_selection_base_repository, tmp_path)
    yield tmp_path


def _base(root: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _set_default_branch(root: Path) -> None:
    _git(root, "update-ref", "refs/remotes/origin/main", "refs/heads/main")
    _git(root, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")


def _write_workspace(root: Path, slug: str, base: str) -> None:
    workspace = root / "docs" / "features" / slug
    workspace.mkdir(parents=True)
    (workspace / "adlc.yml").write_text(f"base_commit: {base}\n")


def test_a_rename_into_a_proved_safe_tree_still_reports_its_source(
    temporary_repository: Path,
) -> None:
    """Rename detection reports only the destination, so moving a triggering
    file into `docs/` looked like a diff inside the proved-safe trees only."""
    base = _base(temporary_repository)
    subprocess.run(
        ["git", "mv", "terraform/deploy.sh", "docs/deploy.sh"],
        cwd=temporary_repository,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "commit", "-q", "-m", "move"],
        cwd=temporary_repository,
        check=True,
        capture_output=True,
    )

    changed = change_set(temporary_repository, base)

    assert "terraform/deploy.sh" in changed
    decision = classify(changed, root=temporary_repository)
    assert decision.suite_problems and "integration" in (
        decision.suite_problems or {}
    )


def test_a_path_with_a_space_survives_ingestion(temporary_repository: Path) -> None:
    """Without `-z`, Git quotes such a name and the classifier reads a file that
    does not exist."""
    base = _base(temporary_repository)
    (temporary_repository / "a file.py").write_text("x = 1\n")

    changed = change_set(temporary_repository, base)

    assert "a file.py" in changed
    decision = classify(changed, root=temporary_repository)
    assert decision.suite_problems and "integration" in (
        decision.suite_problems or {}
    )


def test_an_unreachable_base_is_reported_not_swallowed(
    temporary_repository: Path,
) -> None:
    with pytest.raises(subprocess.CalledProcessError):
        change_set(temporary_repository, "0" * 40)


def test_dirty_paths_are_added_to_the_committed_change_set(
    temporary_repository: Path,
) -> None:
    root = temporary_repository
    _git(root, "branch", "-M", "main")
    _set_default_branch(root)
    base = selection_base(root)

    (root / "docs" / "note.md").write_text("staged\n")
    _git(root, "add", "docs/note.md")
    (root / "terraform" / "deploy.sh").write_text("echo unstaged\n")
    (root / "backend").mkdir()
    (root / "backend" / "untracked.py").write_text("UNTRACKED = True\n")

    changed = change_set(root, base)

    assert "docs/note.md" in changed
    assert "terraform/deploy.sh" in changed
    assert "backend/untracked.py" in changed


def test_decide_requires_a_valid_workspace_base_commit(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = temporary_repository
    _git(root, "branch", "-M", "main")
    _set_default_branch(root)
    _write_workspace(root, "gate", "1" * 40)
    monkeypatch.setattr(affected, "repository_root", lambda: root)

    with pytest.raises(subprocess.CalledProcessError):
        affected.decide("gate")


# --- The allowlist is a claim about the code --------------------------


#: (case, path, inert). The four cases the rule must tell apart: a research
#: note and another feature's record are read by no test; the workspace
#: README is ADLC code; the scenario catalog has a declared reader.
INERT_EXAMPLES: tuple[tuple[str, str, bool], ...] = (
    ("a research note", "docs/features/demo/test-time-analysis.md", True),
    ("another feature's record", "docs/features/other/adlc.yml", True),
    ("the workspace rules", "docs/features/README.md", False),
    ("a document with a declared reader", "docs/scenario-catalog.md", False),
    ("a read feature document", FEATURE_DOCUMENT, False),
    ("an unread document", "docs/x.md", True),
    ("a lint configuration", "ruff.toml", False),
    ("a linted script", "scripts/fetch_report.py", False),
    ("an unread script", "scripts/db-reset.sh", True),
    ("a path no entry maps", "tools/cli/templates/demo.json", False),
    ("application code", "backend/main.py", False),
    ("frontend source", "frontend/src/App.vue", False),
    ("frontend dependency lock", "frontend/pnpm-lock.yaml", False),
)


CSP_PATHS = (
    "terraform/modules/cdn/main.tf",
    "terraform/tests/cdn.tftest.hcl",
    "frontend/vite.config.ts",
    "frontend/index.html",
    "frontend/public/favicon.svg",
)


@pytest.mark.parametrize("mode", ["reach", "full"])
def test_csp_replay_preserves_the_other_changed_paths_readers(
    fixture_repo: Path, mode: str
) -> None:
    decision = classify(
        (*CSP_PATHS, "terraform/global-llm-set.sh", "frontend/.prettierrc.json"),
        mode=mode,
        root=fixture_repo,
    )
    assert decision.unit_selection == (
        "backend/tests/test_frontend_contract_generation.py",
        "backend/tests/test_terraform_deployment.py",
    )
    assert decision.selection == ()
    assert not decision.suite_problems


@pytest.mark.parametrize("mode", ["reach", "full"])
@pytest.mark.parametrize("tree", ["frontend", "terraform"])
def test_unknown_frontend_and_terraform_paths_keep_searched_and_unresolved_results(
    tmp_path: Path, mode: str, tree: str
) -> None:
    write_fixture_test_map(tmp_path)
    read = f"{tree}/new-input.json"
    unread = f"{tree}/unknown-input.json"
    tests = tmp_path / "backend/tests"
    tests.mkdir(parents=True)
    reader = "backend/tests/test_new_input.py"
    (tmp_path / reader).write_text(f"INPUT = {read!r}\n")
    integration = "backend/tests/integration/test_unrelated.py"
    (tmp_path / integration).parent.mkdir()
    (tmp_path / integration).write_text("")
    known_reader = "backend/tests/test_terraform_deployment.py"
    (tmp_path / known_reader).write_text("")
    reach.write(
        tmp_path,
        reach.ReachMap(head="a" * 40, recorded="", modules={integration: frozenset()}),
    )
    assert reach.reverse_readers(read, root=tmp_path) is None
    assert reach.reverse_readers(unread, root=tmp_path) is None

    searched = classify((read,), mode=mode, root=tmp_path)
    if tree == "terraform" and mode == "full":
        assert searched.selection == (FULL_SUITE,)
        assert not searched.narrows_unit
        return
    assert searched.unit_selection == (reader,)
    assert searched.narrows_unit
    assert not searched.suite_problems

    unresolved = classify(
        (read, unread, "terraform/staging_deploy-terraform.sh"),
        mode=mode,
        root=tmp_path,
    )
    assert unresolved.unit_selection == (reader, known_reader)
    assert unresolved.deferring_paths == (
        {"unit": (unread,)}
        if tree == "frontend"
        else {"unit": (unread,), "integration": (unread,)}
    )
    assert unresolved.suite_problems
    assert "unresolved:" in unresolved.suite_problems["unit"]


@pytest.mark.parametrize(
    ("case", "path", "inert"), INERT_EXAMPLES, ids=[row[0] for row in INERT_EXAMPLES]
)
def test_the_inert_rule_tells_the_cases_apart(
    fixture_repo: Path, case: str, path: str, inert: bool
) -> None:
    assert affected.is_inert(path, root=fixture_repo) is inert, case


@pytest.mark.parametrize("mode", ["reach", "full"])
@pytest.mark.parametrize("with_adlc_code", [False, True])
@pytest.mark.parametrize("prefix", ["", "./"])
def test_a_read_feature_document_selects_its_application_reader(
    fixture_repo: Path, mode: str, with_adlc_code: bool, prefix: str
) -> None:
    changed = [prefix + FEATURE_DOCUMENT]
    if with_adlc_code:
        changed.append(".adlc/rules/implement.md")
    decision = classify(changed, mode=mode, root=fixture_repo)

    assert not is_adlc_only(prefix + FEATURE_DOCUMENT, root=fixture_repo)
    assert decision.test_group == ("mixed" if with_adlc_code else "application")
    assert decision.narrows_unit and decision.integration_narrowed
    assert decision.unit_selection == (FEATURE_READER,)
    assert decision.selection == ()
    assert decision.adlc_selection == ()


@pytest.mark.parametrize("mode", ["reach", "full"])
def test_a_proved_safe_python_path_selects_the_modules_that_import_it(
    fixture_repo: Path, mode: str
) -> None:
    """`tools/persona_harness/mailpit.py` is inside a proved-safe tree, and a unit module
    imports it: an empty selection would skip that module, and the whole unit
    suite repays about 2,900 tests for it."""
    decision = classify(
        ("tools/persona_harness/mailpit.py",), root=fixture_repo, mode=mode
    )

    assert decision.narrows_unit
    assert "tools/persona_harness_tests/test_mailpit.py" in decision.unit_selection
    assert decision.selection == ()


def test_a_file_the_searches_cannot_place_keeps_the_whole_unit_suite(
    fixture_repo: Path,
) -> None:
    decision = classify(("tools/cli/templates/demo.json",), root=fixture_repo)

    assert not decision.narrows_unit


def test_an_inert_path_leaves_the_identity_and_every_other_path_stays(
    temporary_repository: Path,
) -> None:
    """Each example's edit changes the result's identity exactly when it is
    not inert: a note or another feature's record never makes a passing
    result stale, and the README, a read document, a lint configuration, and
    application code always do."""
    root = temporary_repository
    for _, path, _ in INERT_EXAMPLES:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("original\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "examples")
    before = affected.tree_hash(root, "demo")
    assert before != "unknown"

    for case, path, inert in INERT_EXAMPLES:
        (root / path).write_text(f"edited for {case}\n", encoding="utf-8")
        after = affected.tree_hash(root, "demo")
        assert (after == before) is inert, case
        before = after


def test_tree_hash_hoists_config_and_test_map_lookups_once_across_all_paths(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list item 7 (AD-638 / v0.2.26 incident): `affected.tree_hash` must
    resolve config and test-map declarations once rather than reloading them per
    repository path, while matching `is_inert` identically."""
    root = temporary_repository
    for _, path, _ in INERT_EXAMPLES:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("original\n", encoding="utf-8")
    for idx in range(40):
        extra = root / "docs" / "features" / f"extra-{idx}" / "note.md"
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text(f"note {idx}\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "many paths")

    checker = affected.inert_checker(root)
    for case, path, inert in INERT_EXAMPLES:
        assert checker(path) is inert, case
        assert checker(path) is affected.is_inert(path, root=root), case

    test_map_calls = 0
    real_load_test_map = config.load_test_map

    def _counting_load_test_map(path: Path) -> config.TestMapConfig:
        nonlocal test_map_calls
        test_map_calls += 1
        return real_load_test_map(path)

    monkeypatch.setattr(config, "load_test_map", _counting_load_test_map)
    hashed = affected.tree_hash(root, "demo")
    assert hashed != "unknown"
    assert test_map_calls == 1


# --- Required selection scope against the merge target -------------------


def _feature_with_a_passing_run(
    root: Path, monkeypatch: pytest.MonkeyPatch, *, tree: str | None = None
) -> str:
    """A feature branch whose earlier change (`backend/feature.py`) passed a
    recorded run. Returns the merge base."""
    _git(root, "branch", "-M", "main")
    _set_default_branch(root)
    base = _base(root)
    _write_workspace(root, "gate", base)
    (root / "backend").mkdir()
    (root / "backend" / "feature.py").write_text("FEATURE = 1\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "earlier phase")
    passed = tree or affected.tree_hash(root, "gate")
    record_path = workspace.verification_path(root, "gate")
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record_path.write_text(
        "runs:\n"
        f"  - {{seq: 1, passed: true, tree_before: {passed}, tree_after: {passed}}}\n"
    )
    monkeypatch.setattr(affected, "repository_root", lambda: root)
    return base


def test_a_passing_run_does_not_reduce_scope_against_the_merge_target(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = temporary_repository
    base = _feature_with_a_passing_run(root, monkeypatch)
    (root / "docs/scenario-catalog.md").write_text("catalog\n")
    decision, _ = affected.decide("gate")
    assert decision.baseline == base
    assert "backend/feature.py" in decision.changed
    assert "docs/scenario-catalog.md" in decision.changed
    assert decision.suite_problems, "a previous run never erases required feature scope"


def test_the_full_mode_measures_the_whole_feature_from_the_merge_base(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = temporary_repository
    base = _feature_with_a_passing_run(root, monkeypatch)
    (root / "docs" / "scenario-catalog.md").write_text("catalog\n")

    decision, _ = affected.decide("gate", mode="full")

    assert decision.selection == (FULL_SUITE,)
    assert decision.baseline == base


@pytest.mark.parametrize(
    "record",
    [
        "",
        "runs:\n  - {seq: 1, passed: false, tree_before: t, tree_after: t}\n",
        "runs: [",
        None,
    ],
    ids=["no record", "only a failed run", "a malformed record", "a pruned tree"],
)
def test_an_unusable_passing_run_keeps_scope_against_the_merge_target(
    temporary_repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    record: str | None,
) -> None:
    root = temporary_repository
    base = _feature_with_a_passing_run(root, monkeypatch, tree="f" * 40)
    if record is not None:
        record_path = workspace.verification_path(root, "gate")
        record_path.parent.mkdir(parents=True, exist_ok=True)
        record_path.write_text(record)
    decision, _ = affected.decide("gate")
    assert decision.baseline == base
    assert "backend/feature.py" in decision.changed
    assert decision.suite_problems


def test_a_rename_against_the_merge_target_reports_its_source(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The baseline diff takes `--no-renames` like `change_set`: moving a
    triggering file into `docs/` must not read as a documents-only change."""
    root = temporary_repository
    _feature_with_a_passing_run(root, monkeypatch)
    _git(root, "mv", "terraform/deploy.sh", "docs/deploy.sh")
    _git(root, "commit", "-q", "-m", "move")

    decision, _ = affected.decide("gate")

    assert "terraform/deploy.sh" in decision.changed
    assert decision.suite_problems and "integration" in decision.suite_problems


# --- Rule 1: the prediction picks the tests -------------------------------


class _Predictor:
    """A stubbed backend: records each request and answers as told."""

    def __init__(self, answer: prediction.Prediction | None = None) -> None:
        self.answer = answer
        self.requests: list[prediction.Request] = []

    def __call__(
        self, request: prediction.Request, *, root: Path | None = None
    ) -> prediction.Prediction:
        self.requests.append(request)
        if self.answer is not None:
            return self.answer
        run = tuple(c.module for c in request.candidates if "keep" in c.module)
        return prediction.Prediction(
            backend="claude-code", model="claude-sonnet-5-5", selected=run
        )


def _mapped_feature(root: Path, monkeypatch: pytest.MonkeyPatch) -> _Predictor:
    """A feature that changed one backend file, a map of three modules that
    executed it, and a stubbed prediction."""
    _git(root, "branch", "-M", "main")
    _set_default_branch(root)
    _write_workspace(root, "gate", _base(root))
    (root / "backend" / "tests" / "integration").mkdir(parents=True)
    modules = {
        "backend/tests/test_keep.py": "def test_kept():\n    pass\n",
        "backend/tests/test_drop.py": "def test_dropped():\n    pass\n",
        "backend/tests/integration/test_keep_db.py": (
            "class TestDb:\n    def test_row(self):\n        pass\n"
        ),
    }
    for module, source in modules.items():
        (root / module).write_text(source)
    (root / "backend" / "service.py").write_text("LIMIT = 1\n")
    # The map is a local cache, never a change: `.gitignore` would join the
    # change set, and Git's own exclude file does not.
    (root / ".git" / "info").mkdir(exist_ok=True)
    (root / ".git" / "info" / "exclude").write_text(".adlc-cache/\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "tests")
    reach.write(
        root,
        reach.ReachMap(
            head=_base(root),
            recorded="2026-09-29T00:00:00+00:00",
            modules={m: frozenset({"backend/service.py", m}) for m in modules},
        ),
    )
    (root / "backend" / "service.py").write_text("LIMIT = 2\n")
    predictor = _Predictor()
    monkeypatch.setattr(affected, "repository_root", lambda: root)
    monkeypatch.setattr(prediction, "predict", predictor)
    return predictor


def test_prediction_cannot_remove_an_established_reader_obligation(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = temporary_repository
    _mapped_feature(root, monkeypatch)
    reader = "backend/tests/test_drop.py"
    (root / reader).write_text(
        "from backend.service import LIMIT\ndef test_limit():\n    assert LIMIT\n"
    )
    predictor = _Predictor(
        prediction.Prediction(
            backend="claude-code", model="claude-sonnet-5-5", selected=()
        )
    )
    monkeypatch.setattr(prediction, "predict", predictor)
    decision, _ = affected.decide("gate")
    assert not decision.unit_selection
    assert decision.qualified_readers == (reader,)


def test_without_a_map_every_application_test_module_is_a_candidate(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    predictor = _mapped_feature(temporary_repository, monkeypatch)
    reach.map_path(temporary_repository).unlink()
    acceptance = temporary_repository / "backend" / "tests" / "acceptance"
    acceptance.mkdir()
    (acceptance / "test_paid.py").write_text("def test_paid():\n    pass\n")

    decision, _ = affected.decide("gate")

    [request] = predictor.requests
    assert [c.module for c in request.candidates] == [
        "backend/tests/integration/test_keep_db.py",
        "backend/tests/test_drop.py",
        "backend/tests/test_keep.py",
    ], "no acceptance module is ever a candidate"
    assert all(c.executed == () for c in request.candidates)
    assert decision.selector == affected.PREDICTION


@pytest.mark.parametrize(
    "case",
    [
        prediction.UNCONFIGURED,
        prediction.TIMEOUT,
        prediction.ERROR,
        prediction.OVERSIZED,
        prediction.MISSING,
        prediction.MALFORMED,
        prediction.UNKNOWN,
    ],
)
def test_every_unusable_prediction_falls_back_to_the_map(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    predictor = _mapped_feature(temporary_repository, monkeypatch)
    predictor.answer = prediction.Prediction(case=case, detail="the detail")

    decision, _ = affected.decide("gate")

    assert decision.selector == affected.MAP
    assert decision.unit_selection == (
        "backend/tests/test_drop.py",
        "backend/tests/test_keep.py",
    )


@pytest.mark.parametrize("mapped", [True, False], ids=["a map", "no map"])
def test_a_runner_or_dependency_input_runs_the_whole_tier_before_any_prediction(
    temporary_repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    mapped: bool,
) -> None:
    """No module list reflects a dependency change: it can break any test."""
    predictor = _mapped_feature(temporary_repository, monkeypatch)
    if not mapped:
        reach.map_path(temporary_repository).unlink()
    (temporary_repository / "requirements.txt").write_text("pytest\n")

    decision, _ = affected.decide("gate")

    assert predictor.requests == []
    assert decision.suite_problems
    for suite in ("unit", "integration"):
        assert decision.suite_problems[suite].startswith("whole-tier-required:")
        assert decision.deferring_paths[suite] == ("requirements.txt",)


@pytest.mark.parametrize("path", ["backend/conftest.py", "backend/tests/conftest.py"])
def test_an_application_conftest_with_an_unusable_prediction_defers_the_suites(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    predictor = _mapped_feature(temporary_repository, monkeypatch)
    predictor.answer = prediction.Prediction(case="unavailable", detail="down")
    target = temporary_repository / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("import os\n")

    decision, _ = affected.decide("gate")

    assert decision.suite_problems
    for suite in ("unit", "integration"):
        assert decision.suite_problems[suite].startswith("unresolved:")
        assert decision.deferring_paths[suite] == (path,)


def _committed_schema(root: Path, monkeypatch: pytest.MonkeyPatch) -> _Predictor:
    """A feature whose only change is yet to be written, on a repository with
    one table, its model, its repository, and the tests around them."""
    predictor = _mapped_feature(root, monkeypatch)
    predictor.answer = prediction.Prediction(case="unavailable", detail="down")
    (root / "backend" / "service.py").write_text("LIMIT = 1\n")
    files = {
        "backend/db/models/widget.py": (
            'class WidgetModel:\n    __tablename__ = "widget"\n'
        ),
        "backend/db/repositories/widgets.py": (
            "from backend.db.models.widget import WidgetModel\n"
        ),
        "backend/tests/test_names_widget.py": (
            'def test_table():\n    assert "widget"\n'
        ),
        "backend/tests/integration/test_widget_rows.py": (
            "from backend.db.repositories.widgets import WidgetModel\n"
            "def test_rows():\n    pass\n"
        ),
    }
    for relative, text in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "schema")
    return predictor


@pytest.mark.parametrize(
    "with_model", [False, True], ids=["migration", "and its model"]
)
def test_a_migration_that_names_a_table_selects_that_table_readers(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch, with_model: bool
) -> None:
    root = temporary_repository
    _committed_schema(root, monkeypatch)
    migration = root / "backend/alembic/versions/001_widget.py"
    migration.parent.mkdir(parents=True, exist_ok=True)
    migration.write_text('def upgrade():\n    op.execute("ALTER TABLE widget")\n')
    if with_model:
        (root / "backend/db/models/widget.py").write_text(
            'class WidgetModel:\n    __tablename__ = "widget"\n    size = 1\n'
        )

    decision, _ = affected.decide("gate")

    assert decision.suite_problems == {}
    assert "backend/tests/test_names_widget.py" in decision.unit_selection
    assert "backend/tests/integration/test_widget_rows.py" in decision.selection


def test_a_migration_that_names_no_known_table_defers_only_the_integration_suite(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = temporary_repository
    _committed_schema(root, monkeypatch)
    migration = root / "backend/alembic/versions/002_nothing.py"
    migration.parent.mkdir(parents=True, exist_ok=True)
    migration.write_text("def upgrade():\n    pass\n")

    decision, _ = affected.decide("gate")

    assert set(decision.suite_problems or {}) == {"integration"}
    problem = (decision.suite_problems or {})["integration"]
    assert problem.startswith("unresolved:")
    assert decision.deferring_paths == {
        "integration": ("backend/alembic/versions/002_nothing.py",)
    }
    assert affected.delivery_additions(decision.changed, root=root) == {
        "integration": (config.load_test_map(root).schema_trees.migration_check,)
    }


def test_a_makefile_change_selects_its_declared_readers_for_the_application(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = temporary_repository
    predictor = _mapped_feature(root, monkeypatch)
    predictor.answer = prediction.Prediction(case="unavailable", detail="down")
    (root / "backend" / "service.py").write_text("LIMIT = 1\n")
    readers = config.load_test_map(root).reverse_map["Makefile"].readers
    for reader in readers:
        (root / reader).write_text("def test_it():\n    pass\n")
    (root / "Makefile").write_text("test:\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "makefile")
    (root / "Makefile").write_text("test:\n\t@true\n")

    decision, _ = affected.decide("gate")

    assert set(readers) <= set(decision.unit_selection)
    assert not {"unit", "integration"} & set(decision.suite_problems or {})


def test_an_unmappable_path_defers_only_its_suite_and_keeps_the_other_readers(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = temporary_repository
    predictor = _mapped_feature(root, monkeypatch)
    predictor.answer = prediction.Prediction(case="unavailable", detail="down")
    unread = root / "tools/cli/__main__.py"
    unread.parent.mkdir(parents=True)
    unread.write_text("print(1)\n")

    decision, _ = affected.decide("gate")

    assert set(decision.suite_problems or {}) == {"unit"}
    assert (decision.suite_problems or {})["unit"].startswith("unresolved:")
    assert decision.deferring_paths == {"unit": ("tools/cli/__main__.py",)}
    assert decision.unit_selection == (
        "backend/tests/test_drop.py",
        "backend/tests/test_keep.py",
    )
    assert decision.selection == ("backend/tests/integration/test_keep_db.py",)


def test_a_map_without_integration_modules_runs_that_suite_whole(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The unit selection stands; the integration suite runs whole, and the
    prediction weighs its modules, never the tree as one candidate."""
    root = temporary_repository
    predictor = _mapped_feature(root, monkeypatch)
    unit = ("backend/tests/test_drop.py", "backend/tests/test_keep.py")
    reach.write(
        root,
        reach.ReachMap(
            head=_base(root),
            recorded="2026-09-29T00:00:00+00:00",
            modules={m: frozenset({"backend/service.py", m}) for m in unit},
        ),
    )
    predictor.answer = prediction.Prediction(case=prediction.UNCONFIGURED)

    decision, _ = affected.decide("gate")

    assert decision.unit_selection == unit
    assert decision.suite_problems and decision.suite_problems[
        "integration"
    ].startswith("unresolved:")
    [request] = predictor.requests
    assert {c.module for c in request.candidates} == {
        *unit,
        "backend/tests/integration/test_keep_db.py",
    }


def test_the_full_mode_never_predicts(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The full mode is the merge obligation: it never asks the model."""
    predictor = _mapped_feature(temporary_repository, monkeypatch)

    full, _ = affected.decide("gate", mode="full")

    assert predictor.requests == []
    assert full.selector == affected.RULE


def test_a_given_target_is_the_selection_base_whatever_the_remote_ref_says(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`./adlc merge` measures the candidate against the target it prepared:
    a local merge moved `main`, not `origin/main`."""
    root = temporary_repository
    _git(root, "branch", "-M", "main")
    _set_default_branch(root)
    _write_workspace(root, "gate", _base(root))
    (root / "docs" / "later.md").write_text("later\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "local main moves")
    target = _base(root)
    monkeypatch.setattr(affected, "repository_root", lambda: root)

    _, remote = affected.decide("gate", mode="full")
    _, prepared = affected.decide("gate", mode="full", target=target)

    assert remote != target
    assert prepared == target


def test_selected_branch_changes_cannot_drop_required_readers(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep-list 6: a main-only change cannot hide a feature's selected-target diff."""
    root = temporary_repository
    base = _feature_with_a_passing_run(root, monkeypatch)
    feature_tip = _base(root)
    _git(root, "update-ref", "refs/remotes/origin/main", feature_tip)
    _git(root, "update-ref", "refs/remotes/origin/batch/webui-v2", base)
    path = workspace.state_path(root, "gate")
    record = yaml.safe_load(path.read_text())
    record["base_branch"] = "batch/webui-v2"
    path.write_text(yaml.safe_dump(record))
    selected, baseline = affected.decide("gate")
    assert baseline == base
    assert "backend/feature.py" in selected.changed
    assert selected.suite_problems
    _, prepared = affected.decide("gate", target=feature_tip)
    assert prepared == feature_tip


# --- The ADLC suite's selection and the audit inputs ----------------------------

ADLC_KEEP = "tests/test_adlc_keep.py"
ADLC_DROP = "tests/test_adlc_drop.py"


def _adlc_sources(root: Path) -> None:
    """Two ADLC test modules and one changed ADLC code file."""
    tests = root / "tests"
    tests.mkdir(parents=True, exist_ok=True)
    (root / ADLC_KEEP).write_text("def test_kept():\n    pass\n")
    (root / ADLC_DROP).write_text("def test_dropped():\n    pass\n")
    package = root / "src" / "adlc"
    package.mkdir(parents=True, exist_ok=True)
    (package / "thing.py").write_text("LIMIT = 2\n")


def _helper_repository(root: Path) -> None:
    """Three ADLC tests: one imports a helper at module level, one imports it
    inside a function through another helper, one imports neither."""
    tests = root / "tests"
    tests.mkdir(parents=True, exist_ok=True)
    (tests / "_double.py").write_text("VALUE = 1\n")
    (tests / "_outer.py").write_text("from _double import VALUE\n")
    (tests / "test_adlc_direct.py").write_text(
        "from _double import VALUE\ndef test_a():\n    pass\n"
    )
    (tests / "test_adlc_through.py").write_text(
        "def test_b():\n    from _outer import VALUE\n"
    )
    (tests / "test_adlc_other.py").write_text("def test_c():\n    pass\n")


def test_an_adlc_helper_change_leaves_the_adlc_suite_bounded(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = temporary_repository
    predictor = _mapped_feature(root, monkeypatch)
    predictor.answer = prediction.Prediction(case=prediction.TIMEOUT)
    _helper_repository(root)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "ADLC helper tests")
    (root / "tests/_double.py").write_text("VALUE = 2\n")

    decision, _ = affected.decide("gate")

    assert "adlc" not in (decision.suite_problems or {})
    assert {
        "tests/test_adlc_direct.py",
        "tests/test_adlc_through.py",
    } <= set(decision.unit_selection)






@pytest.mark.parametrize(
    "path",
    [
        "src/adlc/resources/pytest_plugin/adlc_pytest_plugin.py",
        "src/adlc/resources/pytest_plugin/_adlc_pth_boot.py",
    ],
)
def test_shared_case_adapter_is_a_mixed_session_input(
    tmp_path: Path, path: str
) -> None:
    write_fixture_test_map(tmp_path)
    assert not affected.is_safe(path, root=tmp_path)
    assert affected.test_group_for([path], root=tmp_path) == "mixed"
    decision = affected.resolve_bounded_selection(
        affected.classify([path], root=tmp_path), [path], root=tmp_path
    )
    assert decision.suite_problems and set(decision.suite_problems) == {
        "unit",
        "integration",
    }
    assert all(
        problem.startswith("whole-tier-required:")
        for problem in decision.suite_problems.values()
    )


@pytest.mark.parametrize("mutation", ["content", "addition", "deletion", "rename"])
def test_audit_input_proof_distinguishes_content_and_membership(tmp_path: Path, mutation: str) -> None:
    """Keep-list item 6: a package scan pass cannot survive a change to its corpus."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    write_fixture_test_map(tmp_path)
    source = tmp_path / "src/adlc/example.py"
    source.parent.mkdir(parents=True)
    source.write_text("VALUE = 1\n")
    node = "tests/test_adlc_execution.py::test_the_observed_instant_has_one_owner"
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "base"], cwd=tmp_path, check=True)
    original = affected.tree_hash(tmp_path, "fixture")
    before = affected.audit_inputs(tmp_path, node, original)
    if mutation == "content":
        source.write_text("VALUE = 2\n")
    elif mutation == "addition":
        source.with_name("other.py").write_text("VALUE = 1\n")
    elif mutation == "deletion":
        source.unlink()
    else:
        source.rename(source.with_name("renamed.py"))
    assert before != affected.audit_inputs(tmp_path, node, affected.tree_hash(tmp_path, "fixture"))
    assert affected.audit_inputs(tmp_path, node.replace("test_the_observed_instant_has_one_owner", "test_unknown"), original) is None


def test_tree_hash_reads_relevant_bytes_even_when_size_and_timestamps_are_preserved(
    temporary_repository: Path,
) -> None:
    root = temporary_repository
    path = root / "same-stat.py"
    path.write_text("VALUE = 1\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "source")
    original = affected.tree_hash(root, "fixture")
    metadata = path.stat()
    path.write_text("VALUE = 2\n")
    os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
    assert affected.tree_hash(root, "fixture") not in (original, "unknown")


def test_tree_hash_keeps_tracked_ignored_and_literal_names_without_changing_the_index(
    temporary_repository: Path,
) -> None:
    root = temporary_repository
    (root / ".gitignore").write_text("ignored.py\nnew-ignored.py\n")
    (root / "ignored.py").write_text("VALUE = 1\n")
    _git(root, "add", "--force", "ignored.py")
    _git(root, "add", ".gitignore")
    _git(root, "commit", "-qm", "tracked ignored input")
    literal = root / ":literal*[name]\n.py"
    literal.write_text("VALUE = 1\n")
    index = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=root)
    original = affected.tree_hash(root, "fixture")
    (root / "new-ignored.py").write_text("VALUE = 7\n")
    assert affected.tree_hash(root, "fixture") == original
    (root / "ignored.py").write_text("VALUE = 2\n")
    changed = affected.tree_hash(root, "fixture")
    assert changed not in (original, "unknown")
    literal.unlink()
    assert affected.tree_hash(root, "fixture") not in (changed, "unknown")
    assert (
        subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=root) == index
    )


def _map_free_delivery_feature(
    root: Path, monkeypatch: pytest.MonkeyPatch, *, break_adapter: bool = False
) -> _Predictor:
    """A map-free repository reproducing AD-560 / LT-1049: a changed test
    helper read by a unit test, a changed backend module read by an integration
    test, and a startup-only health test."""
    _git(root, "branch", "-M", "main")
    write_fixture_test_map(
        root,
        config_overrides={
            "checks": {
                "pytest": {
                    "unit": {
                        "python": ".venv/bin/python",
                        "config_file": "pytest.ini",
                    },
                    "integration": {
                        "python": ".venv/bin/python",
                        "config_file": "pytest.ini",
                    },
                }
            }
        },
    )
    venv_python = root / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True, exist_ok=True)
    venv_python.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8"
    )
    venv_python.chmod(0o755)
    files = {
        ".gitignore": "__pycache__/\n.pytest_cache/\n.venv/\n",
        "pytest.ini": "[pytest]\npythonpath = .\n",
        "backend/__init__.py": "",
        "backend/services/__init__.py": "",
        "backend/services/accounts.py": "def quota() -> int:\n    return 5\n",
        "backend/main.py": (
            "from backend.services.accounts import quota\n"
            "def create_app():\n"
            '    return {"quota": quota()}\n'
            "app = create_app()\n"
            "def health():\n"
            '    return "ok"\n'
        ),
        "backend/tests/__init__.py": "",
        "backend/tests/integration/__init__.py": "",
        "backend/tests/integration/auth_surface.py": (
            'def token_header() -> str:\n    return "Bearer ok"\n'
        ),
        "backend/tests/test_public_ip_route_adapters.py": (
            "from backend.tests.integration.auth_surface import token_header\n"
            "def test_adapter():\n"
            '    assert token_header() == "Bearer ok"\n'
        ),
        "backend/tests/integration/test_accounts_api.py": (
            "from backend.services.accounts import quota\n"
            "def test_quota():\n"
            "    assert quota() == 5\n"
        ),
        "backend/tests/test_health.py": (
            "from backend.main import app, health\n"
            "def test_health():\n"
            '    assert health() == "ok" and app is not None\n'
        ),
    }
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    _set_default_branch(root)
    _write_workspace(root, "gate", _base(root))
    assert not reach.map_path(root).exists()
    (root / "backend/tests/integration/auth_surface.py").write_text(
        'def token_header() -> str:\n    return "Bearer broken"\n'
        if break_adapter
        else '# updated helper\ndef token_header() -> str:\n    return "Bearer ok"\n',
        encoding="utf-8",
    )
    (root / "backend/services/accounts.py").write_text(
        "# updated accounts\ndef quota() -> int:\n    return 5\n",
        encoding="utf-8",
    )
    predictor = _Predictor()
    monkeypatch.setattr(affected, "repository_root", lambda: root)
    monkeypatch.setattr(prediction, "predict", predictor)
    monkeypatch.setenv("CASE_WORKERS", "0")
    return predictor


def test_delivery_without_a_map_runs_bounded_readers_when_prediction_fails(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 1 and 7 (AD-560): without `.adlc-cache/reach.json`,
    delivery keeps `unit` and `integration` bounded via static readers when
    prediction fails or times out, and executes their content-reading tests."""
    root = temporary_repository
    predictor = _map_free_delivery_feature(root, monkeypatch, break_adapter=True)
    expected_unit = (
        "backend/tests/test_health.py",
        "backend/tests/test_public_ip_route_adapters.py",
    )
    expected_integration = ("backend/tests/integration/test_accounts_api.py",)
    expected_qualified = (
        "backend/tests/integration/test_accounts_api.py",
        "backend/tests/test_public_ip_route_adapters.py",
    )
    last_decision: affected.Decision | None = None
    for case, detail in (
        (prediction.ERROR, "claude exited 1"),
        (prediction.TIMEOUT, "60 s"),
        (prediction.UNCONFIGURED, ""),
        (prediction.UNKNOWN, "unknown module"),
    ):
        predictor.answer = prediction.Prediction(case=case, detail=detail)
        decision, _ = affected.decide("gate")
        last_decision = decision
        assert not ({"unit", "integration"} & set(decision.suite_problems or {}))
        assert decision.unit_narrowed and decision.integration_narrowed
        assert decision.unit_selection == expected_unit
        assert decision.selection == expected_integration
        assert decision.qualified_readers == expected_qualified
        prepared = verify.prepare_selected_cases(
            root, "gate", decision, [], "reach", retain_from="final"
        )
        assert prepared.scopes["unit"]["status"] == "bounded"
        assert prepared.scopes["integration"]["status"] == "bounded"
        assert set(prepared.scopes["unit"]["modules"]) == {
            "backend/tests/test_public_ip_route_adapters.py", "backend/tests/test_health.py"
        }
        assert prepared.scopes["integration"]["modules"] == [
            "backend/tests/integration/test_accounts_api.py"
        ]

    assert last_decision is not None
    fail_suites, fail_outcome, _ = verify.run_selected_cases(
        root, "gate", last_decision, [], "reach", retain_from="final"
    )
    assert fail_outcome == "failed"
    assert (
        fail_suites["unit"]["cases"][
            "backend/tests/test_public_ip_route_adapters.py::test_adapter"
        ]["outcome"]
        == "failed"
    )

    (root / "backend/tests/integration/auth_surface.py").write_text(
        '# repaired helper\ndef token_header() -> str:\n    return "Bearer ok"\n',
        encoding="utf-8",
    )
    pass_decision, _ = affected.decide("gate")
    pass_suites, pass_outcome, _ = verify.run_selected_cases(
        root, "gate", pass_decision, [], "reach", retain_from="final"
    )
    assert pass_outcome == "passed"
    assert (
        pass_suites["unit"]["cases"][
            "backend/tests/test_public_ip_route_adapters.py::test_adapter"
        ]["outcome"]
        == "passed"
    )
    assert (
        pass_suites["integration"]["cases"][
            "backend/tests/integration/test_accounts_api.py::test_quota"
        ]["outcome"]
        == "passed"
    )


def test_delivery_without_a_map_keeps_content_readers_when_prediction_succeeds(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 1 and 7 (AD-560): a usable prediction without
    `.adlc-cache/reach.json` cannot omit unit or integration content readers."""
    root = temporary_repository
    predictor = _map_free_delivery_feature(root, monkeypatch)
    expected_qualified = (
        "backend/tests/integration/test_accounts_api.py",
        "backend/tests/test_public_ip_route_adapters.py",
    )
    for selected in ((), ("backend/tests/test_health.py",)):
        predictor.answer = prediction.Prediction(
            backend="claude-code", model="claude-sonnet-5-5", selected=selected
        )
        decision, _ = affected.decide("gate")
        assert decision.selector == affected.PREDICTION
        assert decision.suite_problems == {}
        assert decision.qualified_readers == expected_qualified
        prepared = verify.prepare_selected_cases(
            root, "gate", decision, [], "reach", retain_from="final"
        )
        assert prepared.scopes["unit"]["status"] == "bounded"
        assert prepared.scopes["integration"]["status"] == "bounded"
        assert (
            "backend/tests/test_public_ip_route_adapters.py"
            in prepared.scopes["unit"]["modules"]
        )
        assert (
            "backend/tests/integration/test_accounts_api.py"
            in prepared.scopes["integration"]["modules"]
        )

    # End-to-end `parse_claude_code` filtering: drop one unknown path alongside a
    # valid candidate while keeping qualified content readers.
    unknown_path = "tools/dev_tests/test_dev_console_contract.py"
    mixed_stdout = json.dumps(
        {"structured_output": {"run": ["backend/tests/test_health.py", unknown_path]}}
    )
    monkeypatch.setattr(
        prediction,
        "predict",
        lambda request, *, root=None: prediction.parse_claude_code(
            request, mixed_stdout
        ),
    )
    filtered, _ = affected.decide("gate")
    assert filtered.selector == affected.PREDICTION
    assert filtered.unit_selection == ("backend/tests/test_health.py",)
    assert filtered.selection == ()
    assert unknown_path not in filtered.unit_selection
    assert unknown_path not in filtered.selection
    assert filtered.suite_problems == {}
    assert filtered.qualified_readers == expected_qualified
    filtered_prepared = verify.prepare_selected_cases(
        root, "gate", filtered, [], "reach", retain_from="final"
    )
    assert filtered_prepared.scopes["unit"]["status"] == "bounded"
    assert filtered_prepared.scopes["integration"]["status"] == "bounded"
    assert (
        "backend/tests/test_public_ip_route_adapters.py"
        in filtered_prepared.scopes["unit"]["modules"]
    )
    assert (
        "backend/tests/integration/test_accounts_api.py"
        in filtered_prepared.scopes["integration"]["modules"]
    )

    # All-unknown non-empty answer triggers `prediction.UNKNOWN` and falls back to
    # bounded static readers instead of treating it as an empty selection.
    unknown_only_stdout = json.dumps({"structured_output": {"run": [unknown_path]}})
    monkeypatch.setattr(
        prediction,
        "predict",
        lambda request, *, root=None: prediction.parse_claude_code(
            request, unknown_only_stdout
        ),
    )
    fallback, _ = affected.decide("gate")
    assert fallback.selector == affected.RULE
    assert fallback.suite_problems == {}
    assert fallback.unit_selection == (
        "backend/tests/test_health.py",
        "backend/tests/test_public_ip_route_adapters.py",
    )
    assert fallback.selection == ("backend/tests/integration/test_accounts_api.py",)
    assert fallback.qualified_readers == expected_qualified


def test_map_free_decide_keeps_unbounded_paths_and_historical_proofs_unresolved(
    temporary_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 1, 6, and 7 (AD-560): without `.adlc-cache/reach.json`,
    unbounded paths stay fail-closed and historical proof checks continue to
    reject source changes when `reach.map_inputs_unchanged` is False."""
    root = temporary_repository
    predictor = _map_free_delivery_feature(root, monkeypatch)
    predictor.answer = prediction.Prediction(case=prediction.ERROR, detail="exit 1")
    expected_unit = (
        "backend/tests/test_health.py",
        "backend/tests/test_public_ip_route_adapters.py",
    )
    expected_integration = ("backend/tests/integration/test_accounts_api.py",)
    expected_qualified = (
        "backend/tests/integration/test_accounts_api.py",
        "backend/tests/test_public_ip_route_adapters.py",
    )

    # 1. `always_full` requires whole tiers.
    req = root / "requirements.txt"
    req.write_text("pytest\n", encoding="utf-8")
    decision, _ = affected.decide("gate")
    assert decision.suite_problems
    for suite in ("unit", "integration"):
        assert decision.suite_problems[suite].startswith("whole-tier-required:")
        assert decision.deferring_paths[suite] == ("requirements.txt",)
    req.unlink()

    # 2. Integration `conftest.py` defers only `integration` while keeping bounded readers.
    conftest = root / "backend/tests/integration/conftest.py"
    conftest.write_text("import pytest\n", encoding="utf-8")
    decision, _ = affected.decide("gate")
    assert set(decision.suite_problems or {}) == {"integration"}
    assert (decision.suite_problems or {})["integration"].startswith("unresolved:")
    assert decision.deferring_paths == {
        "integration": ("backend/tests/integration/conftest.py",)
    }
    assert decision.unit_selection == expected_unit
    assert decision.selection == expected_integration
    assert decision.qualified_readers == expected_qualified
    conftest.unlink()

    # 3. Migration naming no known table defers only `integration`.
    migration = root / "backend/alembic/versions/001_unknown.py"
    migration.parent.mkdir(parents=True, exist_ok=True)
    migration.write_text("def upgrade():\n    pass\n", encoding="utf-8")
    decision, _ = affected.decide("gate")
    assert set(decision.suite_problems or {}) == {"integration"}
    assert (decision.suite_problems or {})["integration"].startswith("unresolved:")
    assert decision.deferring_paths == {
        "integration": ("backend/alembic/versions/001_unknown.py",)
    }
    assert decision.unit_selection == expected_unit
    assert decision.selection == expected_integration
    migration.unlink()

    # 4. Unreferenced source path defers both suites while preserving bounded readers.
    unreferenced = root / "backend/services/unreferenced.py"
    unreferenced.write_text("FLAG = True\n", encoding="utf-8")
    decision, _ = affected.decide("gate")
    assert set(decision.suite_problems or {}) == {"unit", "integration"}
    assert decision.deferring_paths == {
        "unit": ("backend/services/unreferenced.py",),
        "integration": ("backend/services/unreferenced.py",),
    }
    assert decision.unit_selection == expected_unit
    assert decision.selection == expected_integration
    assert decision.qualified_readers == expected_qualified
    prepared = verify.prepare_selected_cases(
        root, "gate", decision, [], "reach", retain_from="final"
    )
    assert prepared.scopes["unit"]["status"] == "deferred"
    assert prepared.scopes["integration"]["status"] == "deferred"
    assert (
        "backend/tests/test_public_ip_route_adapters.py"
        in prepared.scopes["unit"]["modules"]
    )
    assert (
        "backend/tests/integration/test_accounts_api.py"
        in prepared.scopes["integration"]["modules"]
    )
    unreferenced.unlink()

    # 5. Historical proof checks (`base_proof` and `retain_completed_case`) stay
    # fail-closed when `reach.map_inputs_unchanged` is False, even for a source
    # edit that `_static_reader_decision` bounds in `decide`.
    node = "backend/tests/test_public_ip_route_adapters.py::test_adapter"
    original_commit = _base(root)
    _git(root, "checkout", "--", "backend/tests/integration/auth_surface.py")
    _git(root, "checkout", "--", "backend/services/accounts.py")
    origin_tree = subprocess.check_output(
        ["git", "rev-parse", f"{original_commit}^{{tree}}"], cwd=root, text=True
    ).strip()

    # Refusal control: an inert file edit preserves both `base_proof` and
    # `retain_completed_case`, proving the fixtures are valid before the
    # historical source edit is tested.
    inert_doc = root / "docs/notes.md"
    inert_doc.parent.mkdir(parents=True, exist_ok=True)
    inert_doc.write_text("inert note\n", encoding="utf-8")
    _git(root, "add", "docs/notes.md")
    _git(root, "commit", "-q", "-m", "inert doc edit")
    inert_commit = _base(root)
    inert_tree = subprocess.check_output(
        ["git", "rev-parse", f"{inert_commit}^{{tree}}"], cwd=root, text=True
    ).strip()
    assert inert_tree != origin_tree

    passed_phase = {"outcome": "passed", "seconds": 0, "xfail": False}
    base_runs = [
        {
            "seq": 1,
            "scope": "base",
            "commit": original_commit,
            "result": "failed",
            "suites": {
                "unit": {
                    "cases": {
                        node: {
                            "outcome": "failed",
                            "phases": {
                                "setup": passed_phase,
                                "call": {
                                    "outcome": "failed",
                                    "seconds": 0,
                                    "xfail": False,
                                    "file": "backend/tests/test_public_ip_route_adapters.py",
                                    "line": 3,
                                    "message": "AssertionError",
                                },
                                "teardown": passed_phase,
                            },
                        }
                    },
                    "unfinished": [],
                }
            },
        }
    ]
    digest = "0" * 64
    profile = {
        "runtime": {
            "implementation": "CPython",
            "version": "3.12.0",
            "system": "Darwin",
            "architecture": "x86_64",
            "distributions": digest,
        },
        "options": digest,
        "configuration": digest,
        "plugins": ["adlc_pytest_plugin"],
        "workers": 0,
        "mode": "serial",
        "distribution": "worksteal",
        "selection": {"keyword": "", "marker": "not slow"},
        "runner": {"ENVIRONMENT": None, "DEBUG": None},
    }
    assert verify.valid_execution_profile(profile)
    retention_runs = [
        {
            "seq": 1,
            "scope": "final",
            "head": original_commit,
            "tree_before": origin_tree,
            "tree_after": origin_tree,
            "result": "passed",
            "execution_profiles": {"inv-1": profile},
            "suites": {
                "unit": {
                    "ids": [node],
                    "cases": {
                        node: {
                            "outcome": "passed",
                            "retained": False,
                            "origin_run": 1,
                            "origin_tree": origin_tree,
                            "invocation": "inv-1",
                            "phases": {
                                "setup": passed_phase,
                                "call": passed_phase,
                                "teardown": passed_phase,
                            },
                        }
                    },
                }
            },
        }
    ]
    inert_proof = verify.base_proof(base_runs, "unit", node, inert_commit, root=root)
    assert inert_proof is not None and inert_proof.valid is True
    inert_retained = verify.retain_completed_case(
        verify.GitChangeFacts(root),
        "unit",
        node,
        retention_runs,
        inert_tree,
        scope="final",
        current_profile=profile,
    )
    assert inert_retained is not None

    (root / "backend/services/accounts.py").write_text(
        "def quota() -> int:\n    return 6\n", encoding="utf-8"
    )
    _git(root, "add", "backend/services/accounts.py")
    _git(root, "commit", "-q", "-m", "historical source edit")
    current_commit = _base(root)
    current_tree = subprocess.check_output(
        ["git", "rev-parse", f"{current_commit}^{{tree}}"], cwd=root, text=True
    ).strip()
    assert not reach.map_inputs_unchanged(root, original_commit)
    proof = verify.base_proof(base_runs, "unit", node, current_commit, root=root)
    assert proof is not None and not proof.valid
    retained = verify.retain_completed_case(
        verify.GitChangeFacts(root),
        "unit",
        node,
        retention_runs,
        current_tree,
        scope="final",
        current_profile=profile,
    )
    assert retained is None


def test_invalidate_on_no_reader_path_stays_in_working_and_committed_trees(
    temporary_repository: Path,
) -> None:
    """ADLC keep-list items 1, 6, 7 (AD-676): a path declared in `invalidate_on`
    whose test map declares no readers (such as `.python-version`, or an
    explicit entry inside `exclude_paths`) stays in both working and committed
    `tree_hash` snapshots so delivery comparison sees changes to it."""
    root = temporary_repository
    write_fixture_test_map(
        root,
        overrides={
            "safe_trees": ["web/"],
            "safe_root_files": [".python-version", ".unrelated-empty"],
            "reverse_map": {
                "web/": [],
                ".python-version": [],
                ".unrelated-empty": [],
            },
        },
    )
    (root / ".adlc" / "config.yml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "checks": {
                    "commands": [
                        {
                            "name": "browser-e2e",
                            "command": ["echo", "e2e"],
                            "scope": "final",
                            "paths": ["web/"],
                            "exclude_paths": ["web/excluded/"],
                            "invalidate_on": [
                                ".python-version",
                                "web/excluded/runtime.json",
                            ],
                        }
                    ]
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    for rel, body in (
        (".python-version", "3.12.7\n"),
        (".unrelated-empty", "v1\n"),
        ("web/app.ts", "export const v = 1;\n"),
        ("web/excluded/runtime.json", '{"v": 1}\n'),
        ("web/excluded/other.json", '{"v": 1}\n'),
    ):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    base_sha = _base(root)
    _git(root, "update-ref", "refs/remotes/origin/main", base_sha)
    _git(root, "checkout", "-qb", "demo")
    ws_dir = root / "docs" / "features" / "demo"
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "adlc.yml").write_text(
        yaml.safe_dump(
            {"slug": "demo", "base_commit": base_sha, "base_branch": "main"},
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    checker = affected.inert_checker(root)
    for observed in (".python-version", "web/excluded/runtime.json", "web/app.ts"):
        assert not affected.is_inert(observed, root=root), observed
        assert not checker(observed), observed
    for ignored in (".unrelated-empty", "web/excluded/other.json"):
        assert affected.is_inert(ignored, root=root), ignored
        assert checker(ignored), ignored

    # Clean working and committed snapshots match identically.
    working_base = affected.tree_hash(root, "demo")
    committed_base = affected.tree_hash(root, "demo", revision=base_sha)
    assert working_base != "unknown"
    assert working_base == committed_base

    # Unrelated no-reader and excluded non-invalidate_on edits leave tree_hash unchanged.
    (root / ".unrelated-empty").write_text("v2\n", encoding="utf-8")
    (root / "web/excluded/other.json").write_text('{"v": 2}\n', encoding="utf-8")
    assert affected.tree_hash(root, "demo") == working_base
    (root / ".unrelated-empty").write_text("v1\n", encoding="utf-8")
    (root / "web/excluded/other.json").write_text('{"v": 1}\n', encoding="utf-8")

    # Uncommitted edit to `.python-version` changes working tree_hash immediately.
    (root / ".python-version").write_text("3.12.8\n", encoding="utf-8")
    working_dirty = affected.tree_hash(root, "demo")
    assert working_dirty != working_base
    assert affected.tree_hash(root, "demo", revision=base_sha) == committed_base
    assert affected.changed_since(root, committed_base, working_dirty) == [
        ".python-version"
    ]

    # Committed edit changes both working and committed snapshots identically.
    _git(root, "add", ".python-version")
    _git(root, "commit", "-q", "-m", "bump python version")
    head_py = _base(root)
    committed_py = affected.tree_hash(root, "demo", revision=head_py)
    assert committed_py == working_dirty
    assert affected.tree_hash(root, "demo") == committed_py
    assert affected.changed_since(root, committed_base, committed_py) == [
        ".python-version"
    ]

    # Excluded-but-explicit no-reader file also changes both working and committed snapshots.
    (root / "web/excluded/runtime.json").write_text('{"v": 2}\n', encoding="utf-8")
    working_excl = affected.tree_hash(root, "demo")
    assert working_excl != committed_py
    _git(root, "add", "web/excluded/runtime.json")
    _git(root, "commit", "-q", "-m", "bump excluded runtime dep")
    committed_excl = affected.tree_hash(root, "demo", revision=_base(root))
    assert committed_excl == working_excl
    assert affected.changed_since(root, committed_py, committed_excl) == [
        "web/excluded/runtime.json"
    ]


def test_exclude_paths_patterns_match_selection_invalidation_and_inertness(
    temporary_repository: Path,
) -> None:
    """ADLC keep-list items 1, 6, 7 (AD-689): glob patterns in `exclude_paths`
    exclude matching files at zero and nested depth without breaking single-segment
    `*`/`?`, literal paths with brackets or spaces, non-excluded source files, or
    `invalidate_on` precedence in selection, invalidation, and `tree_hash`."""
    check = config.CheckConfig(
        name="browser-e2e",
        command=("echo", "e2e"),
        scope="final",
        paths=("frontend/src/", "scripts/"),
        exclude_paths=(
            "frontend/src/**/*.test.ts",
            "frontend/src/*.spec.ts",
            "frontend/src/file?.mock.ts",
            "frontend/**/__tests__/",
            "frontend/src/generated/**",
            "frontend/src/routes/[id]/page.tsx",
            "scripts/db-reset.sh",
        ),
        invalidate_on=(
            "frontend/src/smoke.test.ts",
            "frontend/src/critical/",
        ),
    )

    # Zero-depth and nested `**` matches, single-segment `*`/`?`, directory globs,
    # trailing `**`, literal brackets/spaces, and literal files are excluded.
    for excluded in (
        "frontend/src/App.test.ts",
        "./frontend/src/App.test.ts",
        "frontend/src/components/Button.test.ts",
        "frontend/src/a/b/c/my flow.test.ts",
        "frontend/src/App.spec.ts",
        "frontend/src/file1.mock.ts",
        "frontend/src/__tests__/helper.ts",
        "frontend/src/deep/__tests__/sub/fixture.ts",
        "frontend/src/generated/client.ts",
        "frontend/src/generated/v2/types.ts",
        "frontend/src/routes/[id]/page.tsx",
        "scripts/db-reset.sh",
    ):
        assert not affected.path_matches_check_inputs(
            excluded, check, include_invalidate_on=False
        ), excluded
        assert not affected.path_matches_check_inputs(
            excluded, check, include_invalidate_on=True
        ), excluded

    # Non-excluded paths under `paths` still select and invalidate, including
    # nested files that single-segment `*` must not match and files at a
    # trailing `**` or trailing `/` directory name itself.
    for matched in (
        "frontend/src/App.tsx",
        "frontend/src/components/Button.tsx",
        "frontend/src/components/Button.spec.ts",
        "frontend/src/file12.mock.ts",
        "frontend/src/__tests__",
        "frontend/src/generated",
        "frontend/src/routes/i/page.tsx",
        "scripts/deploy.sh",
    ):
        assert affected.path_matches_check_inputs(
            matched, check, include_invalidate_on=False
        ), matched
        assert affected.path_matches_check_inputs(
            matched, check, include_invalidate_on=True
        ), matched

    # `invalidate_on` paths matching an exclusion pattern do not select on their
    # own (`include_invalidate_on=False`) but still invalidate (`True`).
    for inv_path in (
        "frontend/src/smoke.test.ts",
        "frontend/src/critical/checkout.test.ts",
    ):
        assert not affected.path_matches_check_inputs(
            inv_path, check, include_invalidate_on=False
        ), inv_path
        assert affected.path_matches_check_inputs(
            inv_path, check, include_invalidate_on=True
        ), inv_path

    # Tree hashing keeps `invalidate_on` paths matched by an exclusion pattern
    # observable while leaving non-`invalidate_on` excluded no-reader paths inert.
    root = temporary_repository
    write_fixture_test_map(
        root,
        overrides={
            "safe_trees": ["frontend/"],
            "reverse_map": {"frontend/": []},
        },
    )
    (root / ".adlc" / "config.yml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "checks": {
                    "commands": [
                        {
                            "name": "browser-e2e",
                            "command": ["echo", "e2e"],
                            "scope": "final",
                            "paths": ["frontend/src/"],
                            "exclude_paths": ["frontend/src/**/*.test.ts"],
                            "invalidate_on": ["frontend/src/smoke.test.ts"],
                        }
                    ]
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    for rel, body in (
        ("frontend/src/App.tsx", "export const v = 1;\n"),
        ("frontend/src/App.test.ts", "test('app', () => {});\n"),
        ("frontend/src/smoke.test.ts", "test('smoke', () => {});\n"),
    ):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "pattern base")
    base_sha = _base(root)
    _git(root, "update-ref", "refs/remotes/origin/main", base_sha)
    _git(root, "checkout", "-qb", "demo")
    ws_dir = root / "docs" / "features" / "demo"
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "adlc.yml").write_text(
        yaml.safe_dump(
            {"slug": "demo", "base_commit": base_sha, "base_branch": "main"},
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    checker = affected.inert_checker(root)
    assert not checker("frontend/src/App.tsx")
    assert not checker("frontend/src/smoke.test.ts")
    assert checker("frontend/src/App.test.ts")

    base_tree = affected.tree_hash(root, "demo")
    (root / "frontend/src/App.test.ts").write_text("test('app2', () => {});\n", encoding="utf-8")
    assert affected.tree_hash(root, "demo") == base_tree
    (root / "frontend/src/smoke.test.ts").write_text("test('smoke2', () => {});\n", encoding="utf-8")
    dirty_tree = affected.tree_hash(root, "demo")
    assert dirty_tree != base_tree
    assert affected.changed_since(root, base_tree, dirty_tree) == [
        "frontend/src/smoke.test.ts"
    ]


