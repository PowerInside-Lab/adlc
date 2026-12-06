"""Select required feature scope independently of retained case evidence.

Full mode is an explicit whole-suite request.
Reach mode preserves bounded prediction, reader, and map selections and reports
unknown bounds or known whole-tier requirements before pytest can start.
The required scope always begins at the actual merge target, never at a prior pass.
Case invalidation compares each original tested tree separately.
"""

from __future__ import annotations

import ast
import io
import os
import subprocess
import tempfile
import tokenize
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

from adlc import config, policy, prediction, reach, resolve_repo_root, workspace


def _test_map(root: Path | None = None) -> config.TestMapConfig:
    return config.load_test_map(root if root is not None else resolve_repo_root())


def full_suite(root: Path | None = None) -> str:
    """The configured integration suite path without a trailing slash."""
    return _test_map(root).integration_tree.rstrip("/")


def is_integration_module(path: str, *, root: Path | None = None) -> bool:
    """True when `path` lies inside the configured `integration_tree`."""
    return _test_map(root).is_integration_module(path)


def adlc_unit_modules(root: Path | None = None) -> tuple[str, ...]:
    """The configured ADLC test suite path as a one-element tuple, or empty."""
    suite = _test_map(root).adlc_test_suite.rstrip("/")
    return (suite,) if suite else ()


def _marks_slow(node: ast.expr) -> bool:
    """True when a decorator or `pytestmark` value names `pytest.mark.slow`."""
    if isinstance(node, ast.Call):
        return _marks_slow(node.func)
    if isinstance(node, (ast.List, ast.Tuple)):
        return any(_marks_slow(element) for element in node.elts)
    return isinstance(node, ast.Attribute) and node.attr == "slow"


def is_slow_case(root: Path, node: str) -> bool:
    """True when `node` is a test of the opt-in slow tier.

    Every case run of a feature deselects that tier with `-m "not slow"`, so a
    slow case never collects there; a delivery check that required it would
    stay incomplete at every attempt. The batch run (`regression.run`) runs
    the tier as its own selection, and `make test-adlc-slow` and
    `make test-slow` run it by hand.
    """
    module, _, case = node.partition("::")
    path = root / module
    if not path.is_file():
        return False
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return False
    return _is_slow_test(tree, case)


def _is_slow_test(tree: ast.Module | None, case: str) -> bool:
    if tree is None:
        return False
    function = case.split("[", 1)[0].split("::")[-1]
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "pytestmark"
            for target in statement.targets
        ):
            if _marks_slow(statement.value):
                return True
        if (
            isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
            and statement.name == function
        ):
            return any(_marks_slow(item) for item in statement.decorator_list)
    return False


#: Which selector chose a run's tests, as the record names it. A committed
#: rule decides first; in the `reach` mode the prediction then picks from the
#: map's candidates, and the map or the whole suite selects when it cannot.
RULE = "committed rule"
MAP = "reachability map"
WHOLE = "unresolved selection"
PREDICTION = "prediction"

#: How many triggering paths the report names before it summarizes the rest.
REPORTED_PATH_LIMIT = 5

#: Git records a remote repository's default branch through this symbolic ref.
#: Do not guess `main` or `master` when it is absent: an unresolved default
#: branch leaves required selection unresolved.
DEFAULT_BRANCH_POINTER = "refs/remotes/origin/HEAD"


@dataclass(frozen=True)
class Decision:
    """What to run, and the sentence that explains it.

    `unit_narrowed` exists because an empty selection had to mean two opposite
    things once the map arrived: "the whole suite" for a decision that does not
    narrow, and "nothing at all" for a map that legitimately selects no unit
    module. The flag says which.
    """

    selection: tuple[str, ...]
    reason: str
    #: The unit modules to run. Read it with `narrows_unit`, never with `bool`.
    unit_selection: tuple[str, ...] = ()
    #: True when `unit_selection` is the answer even if it is empty.
    unit_narrowed: bool = False
    #: True when `selection` is the answer even if it is empty.
    integration_narrowed: bool = False
    #: `adlc`, `application`, or `mixed`: which test suites the change set
    #: can reach at all, decided before any application narrowing.
    test_group: str = "application"
    #: Where the change set's diff started — a tree or a commit — and why.
    baseline: str = "unresolved"
    baseline_reason: str = ""
    #: Which selector chose (`RULE`, `MAP`, `WHOLE`, or `PREDICTION`), and
    #: its backend and model, or why the prediction was not used.
    selector: str = RULE
    selector_detail: str = ""
    #: The ADLC suite's selection: `ADLC_UNIT_MODULES` runs it whole, a module
    #: list runs those modules, and empty skips it. In the `reach` mode it is
    #: the list of `changed_adlc_test_modules`.
    adlc_selection: tuple[str, ...] = ()
    #: The change set the selection read, which the type check's scope reads
    #: too: every path added, changed, or deleted since the baseline.
    changed: tuple[str, ...] = ()
    #: A missing bound is distinct from a known whole-tier requirement.
    suite_problems: dict[str, str] | None = None
    #: The changed paths that block each suite named in `suite_problems`, so the
    #: report names the path and not every path the suite could observe.
    deferring_paths: dict[str, tuple[str, ...]] = field(default_factory=dict)
    qualified_readers: tuple[str, ...] = ()

    @property
    def narrows_unit(self) -> bool:
        return self.unit_narrowed or bool(self.unit_selection)


def is_safe(path: str, *, root: Path | None = None) -> bool:
    """True when a change to `path` provably cannot affect the integration suite.

    Deletion and untracked status are not special cases: a path classifies the
    same however it entered the change set, which is why the caller may hand
    over committed, staged, unstaged, and untracked paths as one set.
    """
    if not path:
        return False
    # `removeprefix`, never `lstrip`: `lstrip("./")` strips *characters*, so it
    # would turn `.agents/...` into `agents/...` and classify it as unknown.
    #
    # And **no `strip()`**: Git permits a leading space in a path name, so
    # trimming one turned a leading-space name into an allowlist hit.
    normalized = path.removeprefix("./")
    if not normalized:
        return False
    if normalized in PYTEST_PLUGIN_FILES:
        return False
    tm = _test_map(root)
    if normalized in tm.safe_root_files:
        return True
    return any(normalized.startswith(tree) for tree in tm.safe_trees)


def is_adlc_only(path: str, *, root: Path | None = None) -> bool:
    """True when only the ADLC test modules can observe a change to `path`:
    an ADLC code file, a code tree, or a record without an application reader.

    The same normalization discipline as `is_safe`: `removeprefix`, never
    `strip`, so a leading space stays the path's own character.
    """
    normalized = path.removeprefix("./")
    if not normalized:
        return False
    if reach.reverse_readers(normalized, root=root):
        return False
    tm = _test_map(root)
    if normalized in (
        config.CONFIG_PATH.as_posix(),
        config.TEST_MAP_PATH.as_posix(),
    ) or normalized in tm.adlc_code_files:
        return True
    return any(
        normalized.startswith(tree)
        for tree in (*tm.adlc_code_trees, *tm.adlc_record_trees)
    )


def is_adlc_code(path: str, *, root: Path | None = None) -> bool:
    """True when a change to `path` changes what the ADLC suite tests.

    An unread record is ADLC-only but not ADLC code; guidance READMEs inside
    record trees are both. Same normalization discipline as `is_safe`.
    """
    normalized = path.removeprefix("./")
    if not normalized:
        return False
    if normalized in (
        config.CONFIG_PATH.as_posix(),
        config.TEST_MAP_PATH.as_posix(),
    ):
        return True
    tm = _test_map(root)
    if normalized in tm.adlc_code_files:
        return True
    return any(normalized.startswith(tree) for tree in tm.adlc_code_trees)


def test_group_for(paths: Sequence[str], *, root: Path | None = None) -> str:
    """Select the test group before application test narrowing.

    `mixed` runs both suites: a shared test command or dependency can affect
    either, and an ADLC code path beside application code changes what the
    ADLC suite tests. `adlc` runs the ADLC suite alone when every path is
    ADLC-only, records included, because no other suite can observe such a
    change set. Otherwise the test group is `application`, and a record path
    beside application code does not change it: `./adlc` validated that record
    when it wrote it, and the suite that proves the `adlc` package
    cannot tell one workspace from another. An unknown input is handled by the
    caller's conservative fallback.
    """
    if any(p.removeprefix("./") in SHARED_FILES for p in paths):
        return "mixed"
    if paths and all(is_adlc_only(p, root=root) for p in paths):
        return "adlc"
    return "mixed" if any(is_adlc_code(p, root=root) for p in paths) else "application"


def _reach_decision(
    root: Path,
    changed: Sequence[str],
    head: str,
    source_facts: Callable[[bool], reach.SourceIndex] | None = None,
) -> tuple[Decision | None, str]:
    """The map's answer, or None and the reason when the map cannot give one.

    A path no rule can answer for blocks only the suites it can reach, and the
    other paths keep their readers. A missing or malformed map returns None.
    The caller reports unresolved selection unless a bounded rule can answer.
    """
    try:
        selection = reach.select(
            root,
            changed,
            head=head,
            **({"source_facts": source_facts} if source_facts else {}),
        )
    except reach.ReachError as error:
        return None, str(error)
    except (
        Exception
    ) as error:  # A selector error cannot authorize an unrequested suite.
        return None, f"the selector failed ({type(error).__name__}: {error})"
    reason = selection.reason
    if selection.notes:
        reason += "; " + "; ".join(selection.notes)
    problems: dict[str, list[str]] = {}
    deferring: dict[str, list[str]] = {}
    if selection.integration_unresolved:
        problems["integration"] = ["the map records no integration coverage"]
    for path, (suites, why) in selection.unresolved.items():
        for suite in suites:
            if is_safe(path, root=root) and suite != "unit":
                continue
            problems.setdefault(suite, []).append(f"{path}: {why}")
            deferring.setdefault(suite, []).append(path)
    return (
        Decision(
            selection=(
                () if selection.integration_unresolved else selection.integration
            ),
            reason=reason,
            unit_selection=selection.unit,
            unit_narrowed=True,
            integration_narrowed=not selection.integration_unresolved,
            suite_problems={
                suite: "unresolved: " + "; ".join(why)
                for suite, why in problems.items()
            },
            deferring_paths={suite: tuple(paths) for suite, paths in deferring.items()},
        ),
        "",
    )


def is_declared_reader_file(path: str, *, root: Path | None = None) -> bool:
    """True when only the declared test readers observe this file."""
    return path.removeprefix("./") in _test_map(root).declared_reader_files


def _names(path: str, inputs: tuple[str, ...]) -> bool:
    normalized = path.removeprefix("./")
    return any(
        normalized.startswith(entry) if entry.endswith("/") else normalized == entry
        for entry in inputs
    )


def _check_by_name(name: str, root: Path | None = None) -> config.CheckConfig | None:
    cfg = config.load_config(root if root is not None else resolve_repo_root())
    return next((c for c in cfg.checks if c.name == name), None)


def is_frontend_input(path: str, *, root: Path | None = None) -> bool:
    """True when a configured frontend check reads this path."""
    check = _check_by_name("frontend-lint", root=root)
    return bool(check and _names(path, check.paths) and not _names(path, check.exclude_paths))


def is_browser_input(suite: str, path: str, *, root: Path | None = None) -> bool:
    """True when the configured browser check `browser-<suite>` reads this path."""
    check = _check_by_name(f"browser-{suite}", root=root)
    return bool(check and _names(path, check.paths) and not _names(path, check.exclude_paths))


def is_api_types_input(path: str, *, root: Path | None = None) -> bool:
    """True when the configured `api-types` check reads this path."""
    check = _check_by_name("api-types", root=root)
    return bool(check and _names(path, check.paths) and not _names(path, check.exclude_paths))


def is_static_check_input(path: str, *, root: Path | None = None) -> bool:
    """True when a configured static check reads this path."""
    normalized = path.removeprefix("./")
    tm = _test_map(root)
    if _names(normalized, tm.static_check_files):
        return True
    return normalized.endswith(".py") and (
        normalized == "conftest.py"
        or normalized.startswith(tm.static_check_python_trees)
    )


def is_inert(path: str, *, root: Path | None = None) -> bool:
    """True when no check can observe a change to `path`: it is no suite's
    subject, it has no reader, and no static check reads it.

    The configured rules decide: ADLC code is the ADLC suite's subject; the
    reverse map's empty answer is proved by the absence of any application
    module that names the path; and the static-check inputs are listed. A path
    the reverse map does not name is never inert, because its readers are
    found only by a search. A lifecycle record is inert although
    `./adlc validate` reads it: validation runs at every commit, which no
    selected test run adds to.
    """
    normalized = path.removeprefix("./")
    if (
        not normalized
        or is_adlc_code(normalized, root=root)
        or is_static_check_input(normalized, root=root)
    ):
        return False
    return reach.reverse_readers(normalized, root=root) == ()


def _declared_readers_decision(
    application: Sequence[str],
    test_group: str,
    root: Path | None,
    source_facts: Callable[[bool], reach.SourceIndex] | None = None,
) -> Decision:
    """Run the readers the committed reverse map declares for every changed
    path, in each suite.

    The reverse map is a rule in code, kept exact by
    `test_the_reverse_map_names_every_reader`, so it decides in the `full`
    selection mode too. A declared proved-safe path contributes unit readers
    only, because the integration suite provably never opens it; an empty
    declared answer selects nothing.
    A proved-safe path the map does not name selects the test modules that
    name or import it (`reach.reading_test_modules`), whichever suite they
    are in. When those searches name none, the unit bound is unresolved: a file
    read only by directory iteration names no reader, and selecting nothing
    would skip it.
    """
    count = len(application)
    unit: set[str] = set()
    integration: set[str] = set()
    unread: list[str] = []
    index: reach.SourceIndex | None = None
    searched = False
    for path in application:
        declared = reach.reverse_readers(path, root=root)
        found = None
        if declared is None and root is not None:
            index = index or (
                source_facts(False) if source_facts else reach.source_index(root)
            )
            found = reach.reading_test_modules(index, path)
        if declared is None and found is None:
            unread.append(path)
            continue
        searched = searched or found is not None
        readers = declared if declared is not None else found or ()
        unit.update(r for r in readers if not is_integration_module(r, root=root))
        if found is not None or is_declared_reader_file(path, root=root):
            integration.update(r for r in readers if is_integration_module(r, root=root))
    scope = (
        "inside the proved-safe trees"
        if not integration
        else "proved-safe or read only by their declared readers"
    )
    selector = (
        "the reverse map and the reader searches select"
        if searched
        else "the reverse map selects"
    )
    named = ", ".join(unread)
    return Decision(
        tuple(sorted(integration)),
        f"all {count} changed paths are {scope}; {selector} "
        f"{len(unit)} unit and {len(integration)} integration modules"
        + (
            f"; {named} has no declared or found readers, so the unit suite "
            "has no known bound"
            if unread
            else ""
        ),
        tuple(sorted(unit)),
        unit_narrowed=not unread,
        integration_narrowed=True,
        test_group=test_group,
        suite_problems=(
            {"unit": f"unresolved: no declared or found readers for {named}"}
            if unread
            else None
        ),
        deferring_paths={"unit": tuple(unread)} if unread else {},
    )


def classify(
    paths: Iterable[str],
    *,
    root: Path | None = None,
    head: str = "",
    mode: str = "reach",
    source_facts: Callable[[bool], reach.SourceIndex] | None = None,
) -> Decision:
    """Select a test group, then the modules of each suite the selection mode
    requires. In the `reach` mode the ADLC suite runs the ADLC test modules
    that the change set holds (`changed_adlc_test_modules`). In the `full`
    mode it runs whole when ADLC code or a shared file changed, and is skipped
    otherwise."""
    changed = [p for p in paths if p]
    decision = _application_decision(
        changed, root=root, head=head, mode=mode, source_facts=source_facts
    )
    if mode == "reach":
        return replace(
            decision, adlc_selection=changed_adlc_test_modules(changed, root)
        )
    adlc = (
        adlc_unit_modules(root)
        if any(reaches_adlc_suite(p, root=root) for p in changed)
        else ()
    )
    return replace(decision, adlc_selection=adlc)


def changed_adlc_test_modules(
    changed: Iterable[str], root: Path | None = None
) -> tuple[str, ...]:
    """The ADLC test modules of a change set that the checkout holds."""
    suite = _test_map(root).adlc_test_suite.rstrip("/")
    if not suite:
        return ()
    prefix = f"{suite}/test_adlc_"
    return tuple(
        sorted(
            {
                normalized
                for path in changed
                if (normalized := path.removeprefix("./")).startswith(prefix)
                and normalized.endswith(".py")
                and "/" not in normalized.removeprefix(prefix)
                and (root is None or (root / normalized).is_file())
            }
        )
    )


#: Standalone pytest plugin resource files materialized into `.venv` and
#: loaded at pytest startup for every suite.
PYTEST_PLUGIN_FILES: frozenset[str] = frozenset(
    {
        "packages/adlc/src/adlc/resources/pytest_plugin/adlc_pytest_plugin.py",
        "packages/adlc/src/adlc/resources/pytest_plugin/_adlc_pth_boot.py",
        "src/adlc/resources/pytest_plugin/adlc_pytest_plugin.py",
        "src/adlc/resources/pytest_plugin/_adlc_pth_boot.py",
    }
)

#: Files both suites' commands read: a change can break either.
#: The standalone pytest plugin files are loaded at pytest startup for every
#: suite via `_adlc_pytest_plugin.pth` and `-p adlc_pytest_plugin`.
#: `test_standalone_pytest_plugin_loads_zero_adlc_or_yaml_and_is_a_startup_input`
#: verifies that importing them loads zero `adlc` or `yaml` modules and that
#: both `SHARED_FILES` and `reach.ALWAYS_FULL` track them.
SHARED_FILES: frozenset[str] = frozenset(
    {
        "Makefile",
        "requirements-dev.txt",
        "conftest.py",
        *PYTEST_PLUGIN_FILES,
    }
)


def reaches_adlc_suite(path: str, *, root: Path | None = None) -> bool:
    """True when a change to `path` can break an ADLC test: ADLC code, or a
    file both suites' commands read. A record never can; `./adlc validate`
    checks it at every commit."""
    return is_adlc_code(path, root=root) or path.removeprefix("./") in SHARED_FILES


def adlc_test_modules(root: Path) -> list[str]:
    """Every ADLC test module: the prediction's candidates for that suite."""
    suite = _test_map(root).adlc_test_suite.rstrip("/")
    if not suite or not (root / suite).is_dir():
        return []
    return sorted(
        path.relative_to(root).as_posix()
        for path in (root / suite).glob("test_adlc_*.py")
    )


def suite_test_modules(root: Path, suite: str) -> list[str]:
    """Every test module of one suite: `adlc`, `unit`, or `integration`."""
    if suite == "adlc":
        return adlc_test_modules(root)
    tm = _test_map(root)
    return [
        module
        for module in reach.application_test_modules(root)
        if tm.is_integration_module(module) == (suite == "integration")
    ]


def _application_decision(
    changed: Sequence[str],
    *,
    root: Path | None,
    head: str,
    mode: str,
    source_facts: Callable[[bool], reach.SourceIndex] | None = None,
) -> Decision:
    """The application suites' selection for `changed`."""
    test_group = test_group_for(changed, root=root)
    if test_group == "adlc":
        return Decision(
            (),
            f"all {len(changed)} changed paths are inside the ADLC trees; no "
            "application module runs",
            unit_narrowed=True,
            test_group=test_group,
        )
    application = [p for p in changed if not is_adlc_only(p, root=root)]
    if not application:
        return Decision(
            (), "the change set is empty", unit_narrowed=True, test_group=test_group
        )
    if all(
        is_safe(p, root=root) or is_declared_reader_file(p, root=root)
        for p in application
    ):
        return _declared_readers_decision(application, test_group, root, source_facts)
    # The `full` selection mode bypasses the local coverage map and nothing
    # else. The checks above are configured rules that a test proves; the map is
    # a gitignored file a person could edit.
    if mode == "full":
        suite_path = full_suite(root)
        return Decision(
            (suite_path,) if suite_path else (),
            "the full selection mode was requested; the whole application suite runs",
            test_group=test_group,
        )
    why = "no repository root"
    if root is not None:
        reached, why = _reach_decision(root, application, head, source_facts)
        if reached is not None:
            return replace(reached, test_group=test_group, selector=MAP)
        if all(reach.is_test_module(path, root=root) for path in application):
            readers: set[str] = set(application)
            index = source_facts(False) if source_facts else reach.source_index(root)
            for path in application:
                readers.update(reach.reading_test_modules(index, path) or ())
            tm = _test_map(root)
            return Decision(
                tuple(sorted(p for p in readers if tm.is_integration_module(p))),
                "changed test modules and their bounded importers",
                tuple(sorted(p for p in readers if not tm.is_integration_module(p))),
                unit_narrowed=True,
                integration_narrowed=True,
                test_group=test_group,
            )
    return Decision(
        (),
        f"the reachability map could not select ({why}); application selection "
        "is unresolved",
        test_group=test_group,
        selector=WHOLE,
        suite_problems={
            suite: f"unresolved: {why}" for suite in ("unit", "integration")
        },
    )


# --- Repository inputs -----------------------------------------------------


def _git(root: Path, *arguments: str) -> list[str]:
    """Run a Git command and return its NUL-delimited output.

    Every caller passes `-z`, and it must sit **before** any `--` pathspec
    separator or Git reads it as a pathspec. Without `-z`, Git quotes and
    escapes a path containing a space, a quote, or a non-ASCII byte, and the
    classifier then reads a name no file has.
    """
    result = subprocess.run(
        ["git", *arguments],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return [entry for entry in result.stdout.split("\0") if entry]


def repository_root() -> Path:
    """The working tree's own root, respecting `ADLC_CHECKOUT_ROOT` and worktrees."""
    return resolve_repo_root(require_adlc=False)


def base_commit(root: Path, slug: str) -> str:
    """The feature's provenance commit, read from its workspace state file."""
    try:
        state_path = workspace.state_path(root, slug)
    except ValueError as error:
        raise ValueError(str(error)) from error
    relative = state_path.relative_to(root).as_posix()
    if not state_path.is_file():
        raise FileNotFoundError(f"no workspace state at {relative}")
    loaded = yaml.safe_load(state_path.read_text())
    if not isinstance(loaded, dict):
        raise ValueError(f"{relative} is not a mapping")
    base = str(loaded.get("base_commit") or "").strip()
    if not base:
        raise ValueError(f"{relative} declares no base_commit")
    return base


def _require_commit(root: Path, revision: str) -> None:
    """Require `revision` to resolve to a commit in `root`."""
    subprocess.run(
        ["git", "cat-file", "-e", f"{revision}^{{commit}}"],
        cwd=root,
        capture_output=True,
        check=True,
    )


def default_branch(root: Path) -> str:
    """Return the remote-tracking ref for the repository's default branch.

    Git stores this fact as a symbolic ref. Guessing a conventional branch
    name would let a missing or stale repository setup silently omit changes.
    """
    try:
        result = subprocess.run(
            ["git", "symbolic-ref", "--quiet", DEFAULT_BRANCH_POINTER],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        raise ValueError(
            f"the default-branch pointer {DEFAULT_BRANCH_POINTER} does not resolve"
        ) from error
    branch = result.stdout.strip()
    if not branch:
        raise ValueError(
            f"the default-branch pointer {DEFAULT_BRANCH_POINTER} is empty"
        )
    return branch


def selection_base(root: Path, target: str | None = None, tip: str = "HEAD") -> str:
    """Return the merge base of `tip` (default `HEAD`) and the current default
    branch, or of `tip` and `target` when one is given.

    `./adlc merge` gives the target commit it prepared: a local merge moves
    the local default branch and not its remote-tracking ref, so the ref would
    measure the target's own earlier commits as feature changes, and a moved
    target would not change the reuse comparison.
    """
    branch = target or default_branch(root)
    try:
        result = subprocess.run(
            ["git", "merge-base", tip, branch],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        raise ValueError(
            f"{tip} and the default branch {branch} have no resolved merge base"
        ) from error
    base = result.stdout.strip()
    if not base:
        raise ValueError(
            f"{tip} and the default branch {branch} have no resolved merge base"
        )
    _require_commit(root, base)
    return base


def change_set(root: Path, base: str) -> list[str]:
    """Every changed path: committed, staged, unstaged, and untracked.

    Each category is explicit. This keeps dirty worktree paths in the decision
    even when their content cancels a committed or staged change. A path that
    appears in more than one category is reported once, so evidence counts
    paths rather than Git states.
    """
    _require_commit(root, base)
    # `--no-renames` on every diff: with rename detection on, Git reports only
    # the *destination* of a rename, so moving a `terraform/` file into
    # `docs/` read as a change set inside the proved-safe trees only.
    changed = [
        *_git(
            root,
            "diff",
            "--name-only",
            "--no-renames",
            "-z",
            base,
            "HEAD",
            "--",
        ),
        *_git(root, "diff", "--name-only", "--no-renames", "-z", "--cached", "--"),
        *_git(root, "diff", "--name-only", "--no-renames", "-z", "--"),
        *_git(root, "ls-files", "--others", "--exclude-standard", "-z"),
    ]
    return list(dict.fromkeys(changed))


# --- The tested tree's identity --------------------------------------------


def tree_hash(root: Path, slug: str) -> str:
    """The tested tree's identity: every tracked and untracked path except the
    feature's own selected workspace and the inert paths, committed and
    uncommitted alike.

    An inert path (`is_inert`) is read by no test and no static check, so an
    edit to it changes nothing a passing result proved; one plan or record
    edit used to make a result stale and cost a repeated full run. A path
    with a declared reader, ADLC code, and a static-check input stay in the
    tree, so an edit to one of them still makes a result stale.

    Computed against a throwaway index (`GIT_INDEX_FILE`), so the real index
    is never touched. `unknown` on any failure — outside a checkout, a
    repository with no commit yet, or any other git error — and `unknown`
    never matches a later hash, so a failed hash never wrongly reuses a
    recorded run.
    """
    try:
        excluded = workspace.relative_workspace_dir(root, slug).as_posix()
    except ValueError:
        excluded = None
    try:
        with tempfile.TemporaryDirectory() as scratch:
            env = {**os.environ, "GIT_INDEX_FILE": str(Path(scratch) / "index")}

            def git(*arguments: str, stdin: str | None = None) -> str:
                return subprocess.run(
                    ["git", *arguments],
                    cwd=root,
                    env=env,
                    input=stdin,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout

            git("read-tree", "HEAD")

            def present(path: str) -> bool:
                try:
                    (root / path).lstat()
                except FileNotFoundError:
                    return False
                return True

            # Find names before hashing content. Hashing the inert evidence
            # corpus and removing it afterward dominated measured ownership.
            # The fresh index still hashes every relevant byte, including an
            # edit that preserves size and timestamps; no stat cache certifies it.
            paths = list(
                dict.fromkeys(
                    path
                    for path in git(
                        "ls-files", "--cached", "--others", "--exclude-standard", "-z"
                    ).split("\0")
                    if path
                    and not is_inert(path, root=root)
                    and (
                        excluded is None
                        or not (path == excluded or path.startswith(excluded + "/"))
                    )
                    and present(path)
                )
            )
            git("read-tree", "--empty")
            if paths:
                # The inventory excludes ignored untracked files, but includes
                # tracked ignored files. Force only these literal known names.
                git(
                    "--literal-pathspecs",
                    "add",
                    "--force",
                    "--all",
                    "--pathspec-from-file=-",
                    "--pathspec-file-nul",
                    stdin="".join(path + "\0" for path in paths),
                )
            tree = git("write-tree").strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return tree or "unknown"


@dataclass(frozen=True)
class Baseline:
    """Where a selected run's diff starts: a tree or a commit, and why."""

    start: str
    reason: str


def is_tree(root: Path, tree: str) -> bool:
    return (
        subprocess.run(
            ["git", "cat-file", "-e", f"{tree}^{{tree}}"],
            cwd=root,
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def changed_since(root: Path, start: str, tree: str) -> list[str]:
    """Every path that differs between `start` and `tree`.

    The same `--name-only --no-renames -z` form as `change_set`: rename
    detection reports only a rename's destination, and the source must
    select too.
    """
    return _git(root, "diff", "--name-only", "--no-renames", "-z", start, tree, "--")


def audit_inputs(root: Path, node: str, tree: str) -> dict[str, str] | None:
    """Describe the named source audits' content and inventory inputs.

    The audit implementations scan these corpora rather than importing them.
    Unknown audits retain conservative invalidation; inventory audits compare
    names, so a content edit cannot manufacture an inventory change.
    """
    tm = _test_map(root)
    adlc_suite = tm.adlc_test_suite.rstrip("/")
    if node in tm.package_scans:
        entries = {}
        owners = {
            node.split("::", 1)[0],
            *(
                (f"{adlc_suite}/conftest.py", f"{adlc_suite}/_repo.py")
                if adlc_suite
                else ()
            ),
            "conftest.py",
            config.TEST_MAP_PATH.as_posix(),
        }
        scanned_trees = tm.package_scans[node]
        for entry in _git(root, "ls-tree", "-rz", tree):
            metadata, path = entry.split("\t", 1)
            if path in owners or (
                path.startswith(scanned_trees) and path.endswith(".py")
            ):
                entries[path] = metadata.split()[2]
        return entries
    name = node.split("::", 1)[-1].split("[", 1)[0]
    if name not in {
        "test_the_proved_safe_root_files_are_really_unread_by_the_integration_suite",
        "test_the_proved_safe_trees_are_really_unread_by_the_integration_suite",
        "test_the_adlc_trees_are_read_by_the_adlc_modules_only",
        "test_every_inert_path_is_no_subject_unread_and_unchecked",
        "test_the_reverse_map_names_every_reader",
        "test_no_application_module_imports_the_adlc_package",
        "test_the_pytest_bootstrap_inventory_is_exact",
        "test_every_proved_safe_root_file_exists_and_is_mapped",
        "test_every_declared_reader_still_exists",
        "test_the_static_check_inputs_follow_the_commands",
    }:
        return None
    declared_audits = (
        *tm.source_audits.get("all", ()),
        *tm.source_audits.get("adlc", ()),
    )
    in_declared_audits = any(
        node == named or node.startswith(f"{named}[") for named in declared_audits
    )
    module = (
        "test_adlc_reach.py"
        if name
        in {
            "test_the_reverse_map_names_every_reader",
            "test_every_declared_reader_still_exists",
        }
        else "test_adlc_affected.py"
    )
    in_adlc_suite = bool(adlc_suite) and node.split("::", 1)[0] == f"{adlc_suite}/{module}"
    if not in_declared_audits and not in_adlc_suite:
        return None
    entries = {}
    for entry in _git(root, "ls-tree", "-rz", tree):
        metadata, path = entry.split("\t", 1)
        entries[path] = metadata.split()[2]
    owners = {
        node.split("::", 1)[0],
        config.CONFIG_PATH.as_posix(),
        config.TEST_MAP_PATH.as_posix(),
        "packages/adlc/src/adlc/affected.py",
        "packages/adlc/src/adlc/reach.py",
        "packages/adlc/src/adlc/regression.py",
        "packages/adlc/src/adlc/resources/references/regression.yml",
        "src/adlc/affected.py",
        "src/adlc/reach.py",
        "src/adlc/regression.py",
        "src/adlc/resources/references/regression.yml",
        *(
            (f"{adlc_suite}/conftest.py", f"{adlc_suite}/_repo.py")
            if adlc_suite
            else ()
        ),
        "conftest.py",
    }
    excluded = tm.excluded_test_trees
    source_prefixes = tuple(f"{tree.rstrip('/')}/" for tree in tm.source_trees)
    python = {
        path
        for path in entries
        if path.endswith(".py")
        and not (excluded and path.startswith(excluded))
    }
    application = {
        path for path in python if source_prefixes and path.startswith(source_prefixes)
    }
    integration_top = (
        tm.integration_tree.split("/", 1)[0] + "/"
        if tm.integration_tree and "/" in tm.integration_tree
        else ""
    )
    bootstrap = {
        p
        for p in python
        if integration_top
        and p in {f"{integration_top}conftest.py", f"{integration_top}tests/conftest.py"}
    }
    content: set[str] = set()
    membership: set[str] = set()
    if name in {
        "test_the_proved_safe_root_files_are_really_unread_by_the_integration_suite",
        "test_the_proved_safe_trees_are_really_unread_by_the_integration_suite",
    }:
        content = (
            {p for p in python if p.startswith(tm.integration_tree)}
            if tm.integration_tree
            else set()
        ) | bootstrap
        membership = set(entries)
    elif name == "test_the_adlc_trees_are_read_by_the_adlc_modules_only":
        content = (
            {p for p in python if tm.test_trees and p.startswith(tm.test_trees)}
            | bootstrap
        )
        membership = set(entries)
    elif name in {
        "test_every_inert_path_is_no_subject_unread_and_unchecked",
        "test_the_reverse_map_names_every_reader",
    }:
        content = application
        membership = set(entries)
    elif name == "test_no_application_module_imports_the_adlc_package":
        extra_prefixes = (*tm.static_check_python_trees, *excluded)
        content = application | {
            p
            for p in entries
            if p.endswith(".py") and extra_prefixes and p.startswith(extra_prefixes)
        }
        membership = set(entries)
    elif name == "test_the_pytest_bootstrap_inventory_is_exact":
        membership = {
            p
            for p in python
            if integration_top
            and p.startswith(integration_top)
            and p.endswith("/conftest.py")
        }
    elif name in {
        "test_every_proved_safe_root_file_exists_and_is_mapped",
        "test_every_declared_reader_still_exists",
    }:
        required = (
            set(tm.safe_root_files)
            if name == "test_every_proved_safe_root_file_exists_and_is_mapped"
            else {reader for readers in tm.reverse_map.values() for reader in readers}
        )
        return {
            **{p: entries.get(p, "absent") for p in owners},
            **{
                f"inventory:{p}": "present" if p in entries else "absent"
                for p in required
            },
        }
    elif name == "test_the_static_check_inputs_follow_the_commands":
        content = {"Makefile", "pyrightconfig.json"}
    else:
        return None
    return {
        **{p: entries.get(p, "absent") for p in owners | content},
        **{f"inventory:{p}": "present" for p in membership},
    }


def delivery_additions(
    changed: Iterable[str], *, root: Path | None = None
) -> dict[str, tuple[str, ...]]:
    """The modules a delivery check runs per suite besides the selection:
    the configured migration check for any changed migration."""
    schema = _test_map(root).schema_trees
    if (
        schema.migrations
        and schema.migration_check
        and any(path.startswith(schema.migrations) for path in changed)
    ):
        return {"integration": (schema.migration_check,)}
    return {}


# --- Command line ----------------------------------------------------------


def decide(
    slug: str,
    *,
    mode: str = "reach",
    root: Path | None = None,
    target: str | None = None,
    predict: bool = True,
    deferred: ReachResolution | None = None,
) -> tuple[Decision, str]:
    """Resolve complete required scope against the actual target before retention.

    Prediction changes module selection, never the target, change set, or group.
    Static callers use full classification with prediction disabled to read
    only their applicable type-check scope.
    With deferred resolution the caller can apply prediction and suite bounds
    to the same classification when it knows which result it needs.
    """
    root = root or repository_root()
    provenance_base = base_commit(root, slug)
    _require_commit(root, provenance_base)
    base = selection_base(root, target)
    head = _head(root)
    baseline = Baseline(base, "the required scope against the merge target")
    resolution = deferred or ReachResolution(
        tree_hash(root, slug) if mode == "reach" and predict else "unknown"
    )
    changed = change_set(root, base)
    index: reach.SourceIndex | None = None

    def source_facts(direct_only: bool) -> reach.SourceIndex:
        nonlocal index
        if index is None or (not direct_only and not index.complete):
            index = reach.source_index(root, direct_only=direct_only, previous=index)
        return index

    decision = classify(
        changed, root=root, head=head, mode=mode, source_facts=source_facts
    )
    if mode == "reach":
        decision = replace(
            decision,
            qualified_readers=qualified_readers(
                root, changed, head=head, source_facts=source_facts
            ),
        )
    decision = replace(
        decision,
        baseline=baseline.start,
        baseline_reason=baseline.reason,
        changed=tuple(changed),
    )
    if mode == "reach":
        if index is not None and (predict or deferred is not None):
            candidates = set(decision.selection) | set(decision.unit_selection)
            resolution.test_names.update(
                {
                    path: prediction.test_names(tree) if tree is not None else ()
                    for path, tree in index.trees.items()
                    if path in candidates or reach.is_test_module(path, root=root)
                }
            )
        if deferred is None:
            decision = resolution.finish(root, slug, decision, predict=predict)
    return decision, base


@dataclass
class ReachResolution:
    """Keep test names for a later prediction without retaining the syntax trees."""

    tree: str
    test_names: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def finish(
        self, root: Path, slug: str, decision: Decision, *, predict: bool
    ) -> Decision:
        if predict:
            record = yaml.safe_load(workspace.state_path(root, slug).read_text())
            decision = _predicted(
                root,
                decision,
                decision.changed,
                decision.baseline,
                self.tree,
                excluded=policy.runners_of(record).excluded,
                test_names=self.test_names,
            )
        return resolve_bounded_selection(decision, decision.changed, root=root)


def qualified_readers(
    root: Path,
    changed: Sequence[str],
    *,
    head: str = "",
    source_facts: Callable[[bool], reach.SourceIndex] | None = None,
) -> tuple[str, ...]:
    """Establish reads inside each path's existing pre-prediction bound.

    An ADLC path has no qualified reader: a check runs the ADLC test modules
    that the change set holds (`changed_adlc_test_modules`).
    """
    index: reach.SourceIndex | None = None

    def facts(direct_only: bool) -> reach.SourceIndex:
        nonlocal index
        if source_facts:
            return source_facts(direct_only)
        if index is None or (not direct_only and not index.complete):
            index = reach.source_index(root, direct_only=direct_only, previous=index)
        return index

    candidates: dict[str, set[str]] = {}
    application = [
        p
        for p in changed
        if not is_adlc_only(p, root=root)
        and not is_inert(p, root=root)
        and not reach.is_session_start(p, root=root)
    ]
    suite_path = full_suite(root)
    for path in application:
        bound = _application_decision(
            [path], root=root, head=head, mode="reach", source_facts=facts
        )
        candidates[path] = set(bound.unit_selection) | (
            set(bound.selection) - ({suite_path} if suite_path else set())
        )
    if not any(candidates.values()):
        return ()
    index = facts(False)
    return tuple(
        module
        for module in reach.content_readers(index, candidates)
        if not _is_slow_test(index.trees[module], "")
    )


def _whole_tier_problem(paths: Sequence[str]) -> str:
    return (
        f"whole-tier-required: a change to {', '.join(paths)} can alter any "
        "test, and no module list reflects it"
    )


def resolve_bounded_selection(
    decision: Decision, changed: Sequence[str], *, root: Path | None = None
) -> Decision:
    """Preserve known bounds; report uncertainty before pytest can start.

    The ADLC selection has no reader bound to resolve. A module list stays as
    it is. The whole suite of an ADLC retention comparison stays unbounded, so
    each change that reaches the ADLC suite ends a retained ADLC outcome, and
    the changed ADLC test modules run again after it.
    """
    problems: dict[str, str] = dict(decision.suite_problems or {})
    deferring = dict(decision.deferring_paths)
    required = tuple(path for path in changed if reach.is_always_full(path, root=root))
    suite_path = full_suite(root)
    if required:
        for suite in ("unit", "integration"):
            problems[suite] = _whole_tier_problem(required)
            deferring[suite] = required
    else:
        if not decision.narrows_unit:
            problems.setdefault(
                "unit",
                "unresolved: no bounded unit reader selection; repair the map or prediction",
            )
        if suite_path and decision.selection == (suite_path,):
            problems["integration"] = (
                "unresolved: no bounded integration coverage; repair the map or prediction"
            )
    return replace(decision, suite_problems=problems, deferring_paths=deferring)


def find_isolated_test_edits(
    root: Path, path: str, start: str, *, end: str | None = None
) -> set[str] | None:
    """Qualified tests changed without any edit to shared module or class inputs."""
    previous = subprocess.run(
        ["git", "show", f"{start}:{path}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        current = (
            subprocess.run(
                ["git", "show", f"{end}:{path}"],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            if end is not None
            else (root / path).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None
    if previous.returncode:
        return None

    def split(
        text: str,
    ) -> tuple[tuple[tuple[int, str], ...], dict[str, str], list[tuple[int, int, str]]]:
        tree = ast.parse(text)
        lines = text.splitlines(keepends=True)
        sections: list[tuple[int, int, str]] = []
        fixture_names = {"fixture"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "pytest":
                fixture_names.update(
                    alias.asname or alias.name
                    for alias in node.names
                    if alias.name == "fixture"
                )

        def visit(nodes: list[ast.stmt], prefix: str = "") -> None:
            for node in nodes:
                if isinstance(node, ast.ClassDef):
                    visit(node.body, prefix + node.name + "::")
                elif isinstance(
                    node, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and node.name.startswith("test_"):
                    decorators = [
                        decorator.func if isinstance(decorator, ast.Call) else decorator
                        for decorator in node.decorator_list
                    ]
                    if any(
                        (
                            isinstance(decorator, ast.Name)
                            and decorator.id in fixture_names
                        )
                        or (
                            isinstance(decorator, ast.Attribute)
                            and decorator.attr == "fixture"
                        )
                        for decorator in decorators
                    ):
                        continue
                    begin = (
                        min([node.lineno, *(d.lineno for d in node.decorator_list)]) - 1
                    )
                    while begin > 0 and lines[begin - 1].lstrip().startswith("#"):
                        begin -= 1
                    sections.append(
                        (begin, node.end_lineno or node.lineno, prefix + node.name)
                    )

        visit(tree.body)
        outside: list[str] = []
        bodies: dict[str, str] = {}
        cursor = 0
        for begin, end, name in sorted(sections):
            outside.extend(lines[cursor:begin])
            bodies[name] = "".join(lines[begin:end])
            cursor = end
        outside.extend(lines[cursor:])
        # Adding or removing a test leaves blank lines beside it. They do not
        # change shared inputs; string contents and statement boundaries do.
        shared = tuple(
            (token.type, token.string)
            for token in tokenize.generate_tokens(
                io.StringIO("".join(outside)).readline
            )
            if token.type != tokenize.NL
        )
        return shared, bodies, sections

    try:
        old_shared, old, old_sections = split(previous.stdout)
        new_shared, new, new_sections = split(current)
    except (SyntaxError, tokenize.TokenError):
        return None
    if old_shared != new_shared:
        return None
    changed = {
        name for name in old.keys() | new.keys() if old.get(name) != new.get(name)
    }
    names = {name.rsplit("::", 1)[-1] for name in changed}
    for text, sections in ((previous.stdout, old_sections), (current, new_sections)):
        bounds = [(begin, end) for begin, end, name in sections if name in changed]
        for node in ast.walk(ast.parse(text)):
            line = getattr(node, "lineno", 0)
            if any(begin < line <= end for begin, end in bounds):
                continue
            # A collected test can also be a helper. References outside its
            # own body prevent case-only invalidation: another case can call
            # that test and fail while the edited test itself still passes.
            if (
                isinstance(node, ast.Name)
                and isinstance(node.ctx, ast.Load)
                and node.id in names
            ) or (
                isinstance(node, ast.Attribute)
                and isinstance(node.ctx, ast.Load)
                and node.attr in names
            ):
                return None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
                and len(node.args) > 1
            ):
                argument = node.args[1]
                if isinstance(argument, ast.Constant) and argument.value in names:
                    return None
    return changed


def _predicted(
    root: Path,
    decision: Decision,
    changed: Sequence[str],
    start: str,
    tree: str,
    *,
    excluded: tuple[str, ...],
    test_names: dict[str, tuple[str, ...]],
) -> Decision:
    """Rule 1: the prediction picks the modules to run in both suites, in one
    call, or, with no usable answer, the committed decision stands and says
    why.

    The application candidates are the modules the map or a committed reader
    rule selected, and every application test module when neither could; a path
    that requires the whole tier runs it instead, while a conftest or an
    unmappable path reaches the prediction through its suite problem. A rule that proves a whole
    suite unread stays proved: the prediction narrows only a named list. The ADLC candidates are
    every ADLC test module whenever the ADLC suite would run whole; a dependency
    or runner input runs it whole instead.
    Each candidate carries its test names and the changed files it executed
    per the map, when the map knows.
    """
    # Session-start code of each suite blocks only that suite: an application
    # test never loads the ADLC suite's conftest, nor an ADLC test the
    # backend's.
    suite_path = full_suite(root)
    named = decision.selector == RULE and (
        not suite_path or suite_path not in decision.selection
    )
    application_side = (
        decision.selector in (MAP, WHOLE)
        or (named and bool(decision.unit_selection or decision.selection))
        or any(
            suite in (decision.suite_problems or {})
            for suite in ("unit", "integration")
        )
    ) and not any(
        reach.is_always_full(path, root=root)
        for path in changed
        if not is_adlc_only(path, root=root)
    )
    modules: list[str] = []
    paths: list[str] = []
    if application_side:
        modules += (
            reach.application_test_modules(root)
            if decision.selector == WHOLE
            else [*decision.unit_selection, *decision.selection]
        )
        # A suite the map runs whole offers every one of its modules, never
        # the tree itself.
        tm = _test_map(root)
        if suite_path and suite_path in modules:
            modules.remove(suite_path)
            modules += [
                m
                for m in reach.application_test_modules(root)
                if tm.is_integration_module(m)
            ]
        for suite in ("unit", "integration"):
            if suite in (decision.suite_problems or {}):
                modules += [
                    m
                    for m in reach.application_test_modules(root)
                    if tm.is_integration_module(m) == (suite == "integration")
                ]
        paths += [path for path in changed if not is_adlc_only(path, root=root)]
    if not modules:
        return decision
    try:
        recorded: reach.ReachMap | None = reach.load(root)
    except reach.ReachError:
        recorded = None
    candidates = tuple(
        prediction.Candidate(
            module=module,
            tests=(
                test_names[module]
                if module in test_names
                else prediction.module_tests(root / module)
            ),
            executed=(
                tuple(sorted(set(paths) & set(recorded.modules.get(module, ()))))
                if recorded is not None
                else ()
            ),
        )
        for module in sorted(set(modules))
    )
    answer = prediction.predict(
        prediction.Request(
            diff=_diff_text(root, start, tree, sorted(set(paths))),
            candidates=candidates,
            excluded=excluded,
        ),
        root=root,
    )
    if not answer.usable:
        why = f"{answer.case}: {answer.detail}" if answer.detail else answer.case
        return replace(
            decision,
            reason=f"{decision.reason}; the prediction was not used ({why})",
            selector_detail=f"prediction not used: {why}",
        )
    tm = _test_map(root)
    unit = tuple(m for m in answer.selected if not tm.is_integration_module(m))
    integration = tuple(m for m in answer.selected if tm.is_integration_module(m))
    if application_side:
        decision = replace(
            decision,
            selection=integration,
            unit_selection=unit,
            unit_narrowed=True,
            integration_narrowed=True,
            suite_problems={
                suite: problem
                for suite, problem in (decision.suite_problems or {}).items()
                if suite == "adlc"
            },
        )
    return replace(
        decision,
        reason=(
            f"the prediction of {answer.backend} {answer.model} selects "
            f"{len(unit)} unit and {len(integration)} integration modules of "
            f"{len(candidates)} candidates"
        ),
        selector=PREDICTION,
        selector_detail=f"{answer.backend} {answer.model}",
    )


def _diff_text(root: Path, start: str, tree: str, paths: Sequence[str]) -> str:
    """The candidates' part of the change set as a patch: what the prediction
    reads."""
    if not paths:
        return ""
    new_side = tree if tree != "unknown" else "HEAD"
    return subprocess.run(
        ["git", "diff", "--no-renames", start, new_side, "--", *paths],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout


def _head(root: Path) -> str:
    """The current commit, or the empty string when it cannot be read.

    Only the freshness note uses it, so an unreadable HEAD costs a sentence,
    never a decision.
    """
    try:
        return _git(root, "rev-parse", "-z", "HEAD")[0]
    except (subprocess.CalledProcessError, IndexError, ValueError):
        return ""
