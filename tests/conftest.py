"""Fixtures for the test suite of the `adlc` package.

The suite lives beside the code it tests, inside the skill bundle, so the
skill carries its own proof. It imports `adlc` and the standard library and
nothing else: no backend module, no database, no network. That independence is
what lets the ordinary application checks skip it, and what lets this suite run
from a checkout that never installed the application.

This file replaces the two services the suite used to take from
`backend/tests/conftest.py`: the import path for the `adlc` package, and the
`repo_root` fixture.
"""

from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

import pytest

#: The package root directory (repository root in standalone checkouts,
#: or `packages/adlc/` when embedded).
BUNDLE_ROOT = Path(__file__).resolve().parent.parent

#: The package source directory (`<BUNDLE_ROOT>/src/`).
SCRIPTS = BUNDLE_ROOT / "src"


def _repository_root(start: Path) -> Path:
    """The working tree's root, found by the directory that holds `.git`,
    falling back to `BUNDLE_ROOT` in uninitialized snapshot directories.
    """
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return candidate
    return BUNDLE_ROOT


REPO_ROOT = _repository_root(BUNDLE_ROOT)

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Absolute path to the repository root."""
    return REPO_ROOT


@pytest.fixture(scope="session")
def git_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One initialised repository, built once per session (once per xdist
    worker) and cloned by `clone_repository` wherever a test needs "a
    repository", nothing more.

    `git init` is a subprocess: 50 to 100 ms each, and a whole run of this suite
    spawns hundreds of them just to get an empty repository under a test's
    `tmp_path`. `--template=<empty directory>` points git at a directory with
    no sample hooks, so there is nothing but `.git/` to copy.

    The configuration also turns off automatic maintenance: otherwise every
    commit, fetch, and merge starts one more `git maintenance run --auto`
    process, and on a machine where a process start costs about 45 ms the
    suite's thousands of commits pay that twice.
    """
    empty_template = tmp_path_factory.mktemp("git-template-empty")
    template = tmp_path_factory.mktemp("git-template-repo")
    subprocess.run(
        ["git", "init", "-q", f"--template={empty_template}"],
        cwd=template,
        check=True,
    )
    with (template / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write(GIT_TEST_CONFIG)
    return template


#: The repository configuration every fixture repository carries: the commit
#: identity, and no automatic maintenance, garbage collection, or monitor daemon.
GIT_TEST_CONFIG = """[user]
\temail = adlc@example.invalid
\tname = ADLC Test
[core]
\tfsmonitor = false
[gc]
\tauto = 0
[maintenance]
\tauto = false
[receive]
\tautogc = false
"""


@pytest.fixture(scope="session")
def clone_repository() -> Callable[[Path, Path], None]:
    """Copy a `git_template` repository into a destination directory.

    A fixture rather than a plain import: `conftest` is not a unique module
    name in this repository (`backend/conftest.py`, `backend/tests/conftest.py`,
    and the root `conftest.py` all share it), and pyright resolves a bare
    `from conftest import ...` against whichever one its own search order finds
    first, which proved not to be this one. Fixture injection asks pytest for
    this file's own fixture by the ordinary mechanism instead.
    """

    def _clone(template: Path, destination: Path) -> None:
        """`destination` may already exist and be empty, as pytest's
        `tmp_path` fixture creates it."""
        shutil.copytree(template, destination, dirs_exist_ok=True)

    return _clone


#: The session and launch variables `runtime_identity.resolve` reads, and the
#: Orca terminal handle a completion hands to the driver by. The suite runs
#: inside an agent session in an Orca terminal whose own values would otherwise
#: reach every fixture record and completion, so each test starts without them.
_IDENTITY_VARIABLES = (
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_EFFORT",
    "CODEX_THREAD_ID",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_APP_DATA_DIR",
    "GROK_HOME",
    "PYTEST_ADDOPTS",
    "ORCA_TERMINAL_HANDLE",
    "ORCA_WORKTREE_ID",
)


def _remove_ambient_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("ADLC_"):
            monkeypatch.delenv(name, raising=False)
    for name in _IDENTITY_VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_ambient_identity(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Each test then acts from an Orca terminal of its own checkout,
    `tmp_path`, because a dispatch refuses a caller from another worktree."""
    _remove_ambient_identity(monkeypatch)
    monkeypatch.setenv("ORCA_WORKTREE_ID", f"test-repo::{tmp_path}")
    monkeypatch.setenv("GROK_HOME", str(tmp_path / ".isolated-grok"))


def _remove_hook_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKIP", raising=False)


@pytest.fixture(autouse=True)
def _no_ambient_hook_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pre-commit framework skips each hook that `SKIP` names, and a real
    `git commit` in a fixture repository inherits the caller's environment.
    An operator shell can set `SKIP` to a list that contains `adlc-validate`,
    the hook that the commit tests install. Then the hook does not run: a
    commit that the hook must refuse succeeds, and the hook prints no report.
    Each test starts without `SKIP`, so the hooks that a test installs run."""
    _remove_hook_skip(monkeypatch)


#: The variables that configure the test-selection prediction. A test that
#: reaches `affected.decide` in the `reach` mode would otherwise send a real,
#: paid request with the workstation's key; the prediction's own module tests
#: pass an explicit environment instead.
_PREDICTION_VARIABLES = (
    "ADLC_PREDICTION_BACKEND",
    "ADLC_TYPESAFE_KEY",
)


def _turn_off_prediction(monkeypatch: pytest.MonkeyPatch, config_home: Path) -> None:
    for name in _PREDICTION_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    # `claude` on PATH makes the Claude Code backend the default, which would
    # spend the operator's subscription on every selector call a test makes.
    monkeypatch.setenv("ADLC_PREDICTION_BACKEND", "off")


@pytest.fixture(autouse=True)
def _no_prediction_call(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No key variable and the prediction off: the operator's own Claude Code
    login would configure a live backend, so `ADLC_PREDICTION_BACKEND` is
    `off`, for subprocesses too."""
    _turn_off_prediction(monkeypatch, tmp_path / "no-config")


@pytest.fixture(autouse=True)
def _no_chooser_call(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """A feature start proposes nothing unless a test supplies the proposal.

    `begin` and the specification's completion call the chooser for the
    complexity and the workflow judgments; these can reach installed
    harnesses and spend model usage. The
    chooser's own module tests `propose` against a fake executable instead.
    """
    if request.module.__name__ == "test_adlc_chooser":
        return
    _turn_off_chooser(monkeypatch)


def _turn_off_chooser(monkeypatch: pytest.MonkeyPatch) -> None:
    from adlc import chooser

    monkeypatch.setattr(
        chooser, "assess_request",
        lambda *args, **kwargs: chooser.Failure("the test suite makes no chooser call"),
    )
    monkeypatch.setattr(
        chooser,
        "propose",
        lambda *args, **kwargs: chooser.Failure("the test suite makes no chooser call"),
    )
    monkeypatch.setattr(
        chooser,
        "judge",
        lambda *args, **kwargs: chooser.Failure("the test suite makes no chooser call"),
    )


@pytest.fixture(autouse=True)
def _no_quota_call(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """No test starts `orca account list`: every selection reads no quota,
    so the policy order and the rotation apply. A test that needs a quota
    supplies its reading; the reader's own module tests it against the fake
    `orca`."""
    if request.module.__name__ == "test_adlc_quota":
        return
    _turn_off_quota(monkeypatch)


def _turn_off_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    from adlc import quota

    monkeypatch.setattr(quota, "read", quota.Reading)


@pytest.fixture(autouse=True)
def _no_package_install(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """An executed verification run installs nothing.

    `verify.run_all` runs `make install-dev` before its checks; a fixture
    repository has no `Makefile`, so every test that reaches it would stop
    there. The replacement exits 0 and prints nothing, which is what the
    install prints for a satisfied environment.
    """
    patch_suite_python = request.node.name not in {
        "test_suite_python_probes_and_runner_fail_closed_when_absent",
        "test_server_probe_uses_suite_python_and_fails_closed_when_absent",
    }
    _turn_off_package_install(monkeypatch, patch_suite_python=patch_suite_python)


def _turn_off_package_install(
    monkeypatch: pytest.MonkeyPatch, *, patch_suite_python: bool = True
) -> None:
    from adlc import verify

    if not patch_suite_python:
        return
    real_suite_python = verify.suite_python
    real_profile_reader = verify._runtime_profile_reader

    def _fixture_suite_python(root: Path, *, configured: str | None = None) -> str:
        rel = configured or ".venv/bin/python"
        if (root / rel).is_file():
            return real_suite_python(root, configured=configured)
        return sys.executable

    def _fixture_profile_reader(root: Path | None = None):
        checkout = verify.resolve_repo_root() if root is None else root
        if (checkout / ".venv" / "bin" / "python").is_file():
            return real_profile_reader(checkout)
        plugin = str(verify._pytest_plugin_path(checkout))
        cwd = str(checkout.resolve())
        python = _fixture_suite_python(checkout)
        return lambda: verify._runtime_profile_for(python, plugin, cwd)

    monkeypatch.setattr(verify, "suite_python", _fixture_suite_python)
    monkeypatch.setattr(verify, "_runtime_profile_reader", _fixture_profile_reader)


def _use_disposable_heavy_run_lock(
    monkeypatch: pytest.MonkeyPatch, directory: Path
) -> None:
    from adlc import heavy_run

    monkeypatch.setenv(heavy_run.DIRECTORY_VARIABLE, str(directory))
    monkeypatch.delenv(heavy_run.HOLDER_VARIABLE, raising=False)


@pytest.fixture(autouse=True)
def _disposable_heavy_run_lock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    _no_ambient_identity: None,
) -> None:
    """Every test takes a disposable machine-wide lock.

    The suite's xdist workers run tests of the runner and the recipes in
    parallel; on the operator's real lock they would queue behind each other and
    behind the operator's own runs. The variables are environment variables, not
    a patched function, so a subprocess a test starts (`./adlc verify`, `make`)
    takes the same disposable lock, and a holder variable inherited from an
    enclosing test run never makes a test's own lock look nested.
    The directory is outside `tmp_path`, which a test often makes its fixture
    repository: a lock file inside it would be an untracked file that changes
    the tested tree.
    """
    _use_disposable_heavy_run_lock(monkeypatch, tmp_path_factory.mktemp("heavy-run"))


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "orca_checkout_check: run the real first-begin worktree check "
        "against the fake `orca`",
    )


@pytest.fixture(autouse=True)
def _in_own_orca_worktree(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """A fixture repository passes the first-begin worktree check.

    No fixture repository is an Orca worktree, and the real check asks the
    `orca` on PATH, so every first begin in the suite would refuse. The tests
    of the check itself carry the `orca_checkout_check` marker and drive it
    with the fake `orca`.
    """
    if request.node.get_closest_marker("orca_checkout_check"):
        return
    _skip_orca_worktree_check(monkeypatch)


@pytest.fixture(autouse=True)
def _fixture_repo_yaml_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allow synthetic `tmp_path` test repositories to override `model-policy.yml`
    locally without reading working-tree files in production."""
    from adlc import policy, resources

    repo_resolved = REPO_ROOT.resolve()

    def _policy_text(root: Path) -> str:
        candidate = root / policy.POLICY_PATH
        if root.resolve() != repo_resolved and candidate.is_file():
            return candidate.read_text(encoding="utf-8")
        return resources.read_reference("model-policy.yml")

    monkeypatch.setattr(policy, "_read_policy_text", _policy_text)


@pytest.fixture(autouse=True)
def _no_hook_orca_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """The coordinator hooks open the `orca` on PATH (`coordination._hook_orca`),
    which would read the workstation's real Orca state. A test that needs Orca
    evidence in a hook supplies its fake; every other hook reads none."""
    from adlc import coordination

    monkeypatch.setattr(coordination, "_hook_orca", lambda root, timeout=10.0: None)


def _skip_orca_worktree_check(monkeypatch: pytest.MonkeyPatch) -> None:
    from adlc import control

    monkeypatch.setattr(control, "require_own_orca_worktree", lambda root, slug: None)


@pytest.fixture(scope="session")
def isolated_build(
    tmp_path_factory: pytest.TempPathFactory,
) -> Callable[[], contextlib.AbstractContextManager[None]]:
    """The isolation of the autouse fixtures above, for a fixture repository
    built once per module instead of once per test.

    A module-scoped fixture is set up before any test's own fixtures, so the
    autouse patches are not active while it runs; this context applies each of
    them for the build, so the prepared repository is the one a test would
    have built itself, whichever test of the module runs first.
    """

    @contextlib.contextmanager
    def _isolated() -> Iterator[None]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            _remove_ambient_identity(monkeypatch)
            _remove_hook_skip(monkeypatch)
            _turn_off_prediction(monkeypatch, tmp_path_factory.mktemp("no-config"))
            _turn_off_chooser(monkeypatch)
            _turn_off_quota(monkeypatch)
            _turn_off_package_install(monkeypatch)
            _skip_orca_worktree_check(monkeypatch)
            _use_disposable_heavy_run_lock(
                monkeypatch, tmp_path_factory.mktemp("heavy-run")
            )
            yield

    return _isolated


@pytest.fixture
def repo(
    tmp_path: Path,
    prepared_feature: Path,
    clone_repository: Callable[[Path, Path], None],
) -> Path:
    """A copy of `prepared_feature` under the test's own `tmp_path`."""
    clone_repository(prepared_feature, tmp_path)
    return tmp_path


@pytest.fixture(scope="module")
def prepared_feature(
    tmp_path_factory: pytest.TempPathFactory,
    repo_root: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    isolated_build: Callable[[], contextlib.AbstractContextManager[None]],
) -> Path:
    """A repository with one commit and a scoped, spec-reviewed feature whose
    approval is owed — the state the driver most often starts from.

    Built once per module and copied for each test by `repo`: building it
    takes about fifty `git` processes, and the coordination tests alone used
    to start almost four thousand of them for the same repository. The
    repository holds no absolute path, so a copy is the same repository.

    The chooser proposes nothing in this suite, so the specification's
    completion records `standard`, the default, and the calculation would give
    `start-and-end`; the fixture names `every-stop`, whose specification
    approval it owes. Its direction check is answered, so the values apply
    without a confirmation."""
    built = tmp_path_factory.mktemp("prepared-feature")
    with isolated_build():
        _build_feature(built, repo_root, git_template, clone_repository)
    return built


def _build_feature(
    root: Path,
    repo_root: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    from _coordination_double import REVIEW, SLUG, TITLE, _adlc, _git, _write

    from adlc import install

    clone_repository(git_template, root)
    # A Codex worker launch loads this file from the checkout.
    worker_hooks = ".codex/adlc-worker.hooks.json"
    _write(
        root,
        worker_hooks,
        json.dumps(install._default_codex_worker_hooks(), indent=2) + "\n",
    )
    _write(root, "src/app.py", "print('one')\n")
    _write(
        root,
        ".gitignore",
        ".driver.json\n.driver.lock\n.adlc.lock\n.adlc-locks/\n.critic-*.log\n.critic-*.exit\n.critic-*.process.json\n.critic-*.notification.json\n.critic-*.json.*.tmp\n"
        ".operator-question.json\n.operator-question.lock\n.operator-question.json.*.tmp\n",
    )
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "fixture")
    branch = _git(root, "symbolic-ref", "--short", "HEAD")
    _git(root, "update-ref", f"refs/remotes/origin/{branch}", f"refs/heads/{branch}")
    _git(
        root,
        "symbolic-ref",
        "refs/remotes/origin/HEAD",
        f"refs/remotes/origin/{branch}",
    )
    assert (
        _adlc(
            root,
            "begin",
            "specification",
            SLUG,
            "--tool",
            "claude-code",
            "--unlinked",
            "--title",
            TITLE,
        )
        == 0
    )
    from adlc import state

    saved = state.load(root, SLUG)
    saved.state["runners"] = {"build": "claude-code"}
    state.save(saved)
    assert _adlc(
        root, "workflow", SLUG, "--reviews", "reviewed", "--stops", "every-stop"
    ) == 0
    assert (
        _adlc(
            root,
            "decide",
            SLUG,
            "--question",
            "direction check: is the boundary as restated?",
            "--decision",
            "yes",
            "--by",
            "user",
            "--class",
            "product",
        )
        == 0
    )
    _write(
        root,
        f"docs/features/{SLUG}/spec.md",
        "# spec\n\n### Route answers\n\n**Changes a rule of the product: yes — a rule.**\n**Contains a design decision: yes — a design.**\n\n## Done when\n\n- It works.\n",
    )
    assert (
        _adlc(
            root,
            "finish",
            SLUG,
            "--verdict",
            "specified",
            "--notes",
            "Scoped.",
            "--risk",
            "low",
            "--tool",
            "claude-code",
            "--document",
            f"feature_spec=docs/features/{SLUG}/spec.md",
        )
        == 0
    )
    assert _adlc(root, "commit", SLUG, "--message", "scope(demo): scoped") == 0
    # The specification's critic runs before planning; the feature then waits
    # at the specification's approval, the state the driver starts from.
    assert _adlc(root, "begin", "spec-review", SLUG, "--tool", "codex") == 0
    _write(root, f"docs/features/{SLUG}/spec-review.md", REVIEW)
    assert (
        _adlc(
            root,
            "finish",
            SLUG,
            "--verdict",
            "approve",
            "--notes",
            "Approved.",
            "--tool",
            "codex",
            "--review",
            f"docs/features/{SLUG}/spec-review.md",
        )
        == 0
    )
    assert _adlc(root, "commit", SLUG, "--message", "spec-review(demo): approved") == 0


@pytest.fixture(autouse=True)
def _installed_reviewer_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reviewer selection must not depend on the workstation's installed CLIs."""
    from adlc import stage_selection

    monkeypatch.setattr(
        stage_selection, "which", lambda command: f"/fixture/bin/{command}"
    )


@pytest.fixture(autouse=True)
def _refuse_live_model_processes(
    monkeypatch: pytest.MonkeyPatch,
    _fake_model_executables: dict[Path, tuple[Path, str]],
) -> type[subprocess.Popen]:
    """A changed selector must not turn a deterministic fixture into a paid call."""
    popen = subprocess.Popen
    signature = inspect.signature(popen)
    providers = {"agy", "claude", "codex", "grok"}

    def require_registered_model_executable(
        command: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        cwd: str | bytes | os.PathLike[str] | os.PathLike[bytes] | None,
        env: Mapping[str, str] | Mapping[bytes, bytes] | None,
        *,
        required: bool = False,
    ) -> None:
        name = os.fsdecode(command)
        directory = Path(os.fsdecode(cwd or os.getcwd())).absolute()
        if os.path.dirname(name):
            locator = Path(os.path.abspath(directory / name))
        else:
            search = [directory / entry for entry in os.get_exec_path(env)]
            selected = shutil.which(name, path=os.pathsep.join(map(str, search)))
            locator = Path(os.path.abspath(selected)) if selected else None
        try:
            real = locator.resolve() if locator else None
        except OSError:
            real = None
        if not (
            required
            or Path(name).name in providers
            or (real and real.name in providers)
            or locator in _fake_model_executables
            or any(
                Path(name).name == registered.name or real == identity[0]
                for registered, identity in _fake_model_executables.items()
            )
        ):
            return
        try:
            if locator is None:
                raise FileNotFoundError(name)
            identity = (real, hashlib.sha256(locator.read_bytes()).hexdigest())
            if _fake_model_executables.get(locator) == identity:
                return
        except OSError:
            pass
        raise AssertionError(
            "ADLC fixtures cannot start a live model CLI; use a fake executable"
        )

    def start(argv, *args, **kwargs):
        call = signature.bind(argv, *args, **kwargs).arguments
        command = argv[0] if isinstance(argv, (list, tuple)) else argv
        effective = call.get("executable")
        if effective is None:
            effective = command
        display_requires_registration = Path(
            os.fsdecode(command)
        ).name in providers or any(
            Path(os.fsdecode(command)).name == path.name
            for path in _fake_model_executables
        )
        require_registered_model_executable(
            effective,
            call.get("cwd"),
            call.get("env"),
            required=display_requires_registration,
        )
        if (
            isinstance(argv, (list, tuple))
            and len(argv) > 2
            and Path(os.fsdecode(argv[1])).resolve()
            == (SCRIPTS / "adlc/critic_process.py").resolve()
        ):
            # A separate Python runner cannot inherit this process guard.
            # Inspect its exact child command before any runner starts.
            if "--" not in argv or argv.index("--") + 1 >= len(argv):
                raise AssertionError("ADLC fixtures require a critic child command")
            child = argv[argv.index("--") + 1]
            require_registered_model_executable(
                child,
                call.get("cwd"),
                call.get("env"),
                required=Path(os.fsdecode(child)).resolve()
                != Path(sys.executable).resolve(),
            )
        return popen(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", start)
    return popen


@pytest.fixture
def _fake_model_executables() -> dict[Path, tuple[Path, str]]:
    """A fake's permission belongs to one test and one completed file."""
    return {}


@pytest.fixture
def fake_model_executable(
    tmp_path: Path, _fake_model_executables: dict[Path, tuple[Path, str]]
) -> Callable[[Path, str], Path]:
    """Write a deterministic script and register its path and current bytes."""

    def create(path: Path, script: str) -> Path:
        path = Path(os.path.abspath(tmp_path / path))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(script, encoding="utf-8")
        path.chmod(0o755)
        _fake_model_executables[path] = (
            path.resolve(),
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        return path

    return create
