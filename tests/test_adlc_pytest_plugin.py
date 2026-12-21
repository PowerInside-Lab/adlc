"""Standalone `adlc_pytest_plugin.py`, `_adlc_pth_boot.py`, and checkout attachment tests.

Protects ADLC keep-list items 5 and 6: worker direct `pytest` starts delegate
or refuse cleanly without breaking open runs or operator Orca terminals;
`.venv` `.pth` and `.claude/settings.local.json` attach the standalone plugin
with zero `adlc` or `yaml` imports; `--runtime-profile` runs without importing
`pytest`; and `ReachRecorder` writes reachability shards under
`ADLC_REACH_RECORD=1`.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from adlc import install, resources, state


@pytest.fixture
def synced_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    git_template: Path, clone_repository: Callable[[Path, Path], None],
) -> Path:
    repo = tmp_path / "repo"
    clone_repository(git_template, repo)
    (repo / ".adlc").mkdir()
    lock = repo / ".adlc/lock"
    lock.write_text("version=0.1.0\n")
    install._materialize_self_share(repo)
    selected = tmp_path / "adlc/envs/selected"
    launcher = install.local_bin_path(repo)
    launcher.parent.mkdir(parents=True)
    launcher.write_text(f'#!/bin/sh\nexec {selected}/bin/python -m adlc "$@"\n')
    install.pin_stamp_path(repo).write_text(hashlib.sha256(lock.read_bytes()).hexdigest())
    monkeypatch.setattr(install, "install_pin", lambda root: selected)
    return repo


def test_explicit_sync_refreshes_project_overrides_on_the_same_pin(synced_checkout: Path) -> None:
    """AD-706: a successful sync left old project rules and templates in existing checkouts."""
    repo = synced_checkout
    share = install.local_share_dir(repo)
    rule = repo / ".adlc/rules/implement.md"
    template = repo / ".adlc/templates/review.md"
    rule.parent.mkdir()
    template.parent.mkdir()

    for revision in ("first", "second"):
        rule.write_text(f"Project rule {revision}.\n")
        template.write_text(f"Project template {revision}.\n")
        install.sync_checkout(repo, requested=True)
        assert (share / "references/implement.md").read_text() == resources.read_reference(rule.name, root=repo)
        assert (share / "templates/review.md").read_text() == template.read_text()

    rule.unlink()
    template.unlink()
    install.sync_checkout(repo, requested=True)
    assert (share / "references/implement.md").read_text() == resources.read_reference(rule.name)
    assert (share / "templates/review.md").read_text() == resources.read_template(template.name)


def test_sync_attaches_the_plugin_when_the_project_environment_is_created_later(
    synced_checkout: Path,
) -> None:
    """ADLC item 6: late environment creation must not omit the verification recorder.

    ADLC had been materialized before the project virtual environment existed.
    Record: docs/features/adlc-agent-driven-setup/evidence.md, ph4 incomplete setup.
    """
    repo = synced_checkout
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(repo / ".venv")],
                   check=True, capture_output=True)
    probe = [str(repo / ".venv/bin/python"), "-I", "-c",
             "import importlib.util; raise SystemExit(importlib.util.find_spec('adlc_pytest_plugin') is None)"]
    assert subprocess.run(probe, capture_output=True).returncode == 1
    assert install.sync_checkout(repo)["status"] == "synced"
    assert subprocess.run(probe, capture_output=True).returncode == 0


def _init_checkout(
    repo: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    *,
    branch: str = "demo-feature",
    open_stage: str | None = "implement",
    open_tool: str | None = "claude-code",
    driver_assignment: dict[str, Any] | None = None,
    direct_opt_ins: dict[str, list[str]] | None = None,
    source_trees: list[str] | None = None,
) -> tuple[Path, Path]:
    """Create a Git checkout with a fake `.adlc/local/bin/adlc` and `state.json`."""
    clone_repository(git_template, repo)
    subprocess.run(["git", "checkout", "-qb", branch], cwd=repo, check=True)
    (repo / ".adlc" / "local" / "bin").mkdir(parents=True, exist_ok=True)
    log_path = repo / "adlc-invocations.jsonl"
    adlc_bin = repo / ".adlc" / "local" / "bin" / "adlc"
    adlc_bin.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"with open({str(log_path)!r}, 'a', encoding='utf-8') as handle:\n"
        "    handle.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    adlc_bin.chmod(0o755)

    local_state: dict[str, Any] = {
        "slug": "demo-feature",
        "branch": branch,
        "features_dir": "docs/features",
    }
    if open_stage is not None:
        local_state["open_stage"] = open_stage
    if open_tool is not None:
        local_state["open_tool"] = open_tool
    if direct_opt_ins is not None:
        local_state["pytest_direct_opt_ins"] = direct_opt_ins
    if source_trees is not None:
        local_state["source_trees"] = source_trees
    (repo / ".adlc" / "local" / "state.json").write_text(
        json.dumps(local_state, indent=2) + "\n", encoding="utf-8"
    )
    if driver_assignment is not None:
        driver_path = repo / "docs" / "features" / "demo-feature" / ".driver.json"
        driver_path.parent.mkdir(parents=True, exist_ok=True)
        driver_path.write_text(
            json.dumps({"slug": "demo-feature", "assignment": driver_assignment}),
            encoding="utf-8",
        )
    test_file = repo / "backend" / "tests" / "test_sample.py"
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_text(
        "import pytest\n"
        "def test_fast():\n"
        "    assert True\n"
        "@pytest.mark.slow\n"
        "def test_slow_case():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "backend/tests/test_sample.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init test"], cwd=repo, check=True)
    return repo, log_path


def _run_pytest_with_plugin(
    cwd: Path,
    args: list[str],
    *,
    env_overrides: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    plugin_dir = str(resources.pytest_plugin_path().parent)
    env = {
        key: value
        for key, value in os.environ.items()
        if key
        not in {
            "ADLC_RECORDED_RUN",
            "ADLC_REACH_RECORD",
            "CLAUDE_CODE_SESSION_ID",
            "CODEX_THREAD_ID",
            "ORCA_TERMINAL_HANDLE",
            "RUN_ACCEPTANCE_TESTS",
            "RUN_VALIDATOR_EVALUATION",
            "PYTEST_PLUGINS",
            "PYTEST_ADDOPTS",
            "PYTHONPATH",
        }
    }
    env["PYTHONPATH"] = plugin_dir
    env["PYTEST_PLUGINS"] = "adlc_pytest_plugin"
    env.update(env_overrides)
    return subprocess.run(
        [sys.executable, "-m", "pytest", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _read_invocations(log_path: Path) -> list[list[str]]:
    if not log_path.is_file():
        return []
    return [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


@pytest.mark.parametrize(
    ("open_tool", "env_overrides", "driver_assignment"),
    [
        pytest.param(
            "claude-code",
            {"CLAUDE_CODE_SESSION_ID": "sess-claude-1"},
            None,
            id="claude-code",
        ),
        pytest.param(
            "codex",
            {"CODEX_THREAD_ID": "thread-codex-1"},
            None,
            id="codex",
        ),
        pytest.param(
            "antigravity",
            {"ORCA_TERMINAL_HANDLE": "term-ag-worker"},
            {
                "tool": "antigravity",
                "terminal": "term-ag-worker",
                "accepted": False,
            },
            id="antigravity",
        ),
    ],
)
def test_worker_delegation_across_harnesses_and_unsupported_option_refusal(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    open_tool: str,
    env_overrides: dict[str, str],
    driver_assignment: dict[str, Any] | None,
) -> None:
    """ADLC keep-list items 5, 6: Claude Code, Codex, and Antigravity worker
    starts walk parent directories to `.adlc/local/bin/adlc`, drop output and
    stop options, delegate cleanly, and refuse unsupported options before
    collection (with a control removing the unsupported option)."""
    repo, log_path = _init_checkout(
        tmp_path / "repo",
        git_template,
        clone_repository,
        open_tool=open_tool,
        driver_assignment=driver_assignment,
    )
    backend_dir = repo / "backend"

    # Refusal proof: unsupported option `--lf` fails with UsageError before
    # collection and never invokes `.adlc/local/bin/adlc`.
    refused = _run_pytest_with_plugin(
        backend_dir,
        ["--lf", "tests/test_sample.py::test_fast"],
        env_overrides=env_overrides,
    )
    assert refused.returncode == 4
    assert _read_invocations(log_path) == []

    # Control: removing `--lf` delegates cleanly while dropping `-xvs` and `-k` passes.
    delegated = _run_pytest_with_plugin(
        backend_dir,
        ["-xvs", "-k", "test_fast", "tests/test_sample.py::test_fast"],
        env_overrides=env_overrides,
    )
    assert delegated.returncode == 0, delegated.stderr
    assert _read_invocations(log_path) == [
        [
            "verify",
            "demo-feature",
            "--debug",
            "backend/tests/test_sample.py::test_fast",
            "--keyword=test_fast",
        ]
    ]


@pytest.mark.parametrize("resolution", ["nonzero", "timeout", "empty", "malformed", "sentinel"])
def test_ad620_reftable_uncertainty_refuses_before_collection(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    resolution: str,
) -> None:
    """AD-620, keep-list 7: failed reftable resolution cannot bypass the worker rule."""
    repo, log = _init_checkout(tmp_path / "repo", git_template, clone_repository)
    marker = repo / "test-body-ran"
    (repo / "backend/tests/test_sample.py").write_text(
        "from pathlib import Path\ndef test_fast():\n    Path('test-body-ran').touch()\n"
    )
    (repo / "conftest.py").write_text(
        "import os, subprocess\n"
        "original = subprocess.run\n"
        "def run(args, **kwargs):\n"
        "    if args[0] == 'git' and 'symbolic-ref' in args:\n"
        "        mode = os.environ['TRIAL_BRANCH']\n"
        "        if mode == 'timeout':\n"
        "            raise subprocess.TimeoutExpired(args, 5)\n"
        "        outputs = {'nonzero': '', 'empty': '', 'malformed': 'refs/heads/bad branch', 'sentinel': 'refs/heads/.invalid', 'active': 'refs/heads/demo-feature', 'other': 'refs/heads/other'}\n"
        "        return subprocess.CompletedProcess(args, 1 if mode == 'nonzero' else 0, outputs[mode], '')\n"
        "    return original(args, **kwargs)\n"
        "subprocess.run = run\n"
    )
    (repo / ".git/HEAD").write_text("ref: refs/heads/.invalid\n")
    args = ["backend/tests/test_sample.py::test_fast"]
    result = _run_pytest_with_plugin(
        repo, args, env_overrides={"CODEX_THREAD_ID": "worker", "TRIAL_BRANCH": resolution}
    )
    assert result.returncode == 4
    assert not marker.exists()
    assert not log.exists()
    # Control: resolving the same sentinel to the active branch delegates.
    result = _run_pytest_with_plugin(
        repo, args, env_overrides={"CODEX_THREAD_ID": "worker", "TRIAL_BRANCH": "active"}
    )
    assert result.returncode == 0, result.stderr
    assert _read_invocations(log)
    assert not marker.exists()
    log.unlink()
    result = _run_pytest_with_plugin(
        repo, args, env_overrides={"CODEX_THREAD_ID": "worker", "TRIAL_BRANCH": "other"}
    )
    assert result.returncode == 0, result.stderr
    assert marker.exists()
    assert not log.exists()
    marker.unlink()
    result = _run_pytest_with_plugin(
        repo, args, env_overrides={"ORCA_TERMINAL_HANDLE": "operator", "TRIAL_BRANCH": resolution}
    )
    assert result.returncode == 0, result.stderr
    assert marker.exists()
    assert not log.exists()


def test_operator_terminals_non_worker_states_and_opt_ins_run_pytest_directly(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """ADLC keep-list items 5, 6: operator Orca terminals, absent/closed runs,
    switched branches, detached HEAD, recorded runs, and direct-start opt-ins
    leave `pytest` untouched without invoking `.adlc/local/bin/adlc`."""
    # 1. Operator Orca terminal when open_tool is claude-code (not antigravity).
    repo1, log1 = _init_checkout(
        tmp_path / "op-orca",
        git_template,
        clone_repository,
        open_tool="claude-code",
    )
    res = _run_pytest_with_plugin(
        repo1 / "backend",
        ["tests/test_sample.py::test_fast"],
        env_overrides={"ORCA_TERMINAL_HANDLE": "term-operator"},
    )
    assert res.returncode == 0
    assert _read_invocations(log1) == []

    # 2. Operator Orca terminal when open_tool is antigravity but terminal differs or accepted.
    repo2, log2 = _init_checkout(
        tmp_path / "op-ag-other",
        git_template,
        clone_repository,
        open_tool="antigravity",
        driver_assignment={
            "tool": "antigravity",
            "terminal": "term-ag-worker",
            "accepted": False,
        },
    )
    res = _run_pytest_with_plugin(
        repo2 / "backend",
        ["tests/test_sample.py::test_fast"],
        env_overrides={"ORCA_TERMINAL_HANDLE": "term-operator"},
    )
    assert res.returncode == 0
    assert _read_invocations(log2) == []

    # 3. Closed/absent open_stage leaves pytest untouched even in Claude Code.
    repo3, log3 = _init_checkout(
        tmp_path / "closed-run",
        git_template,
        clone_repository,
        open_stage=None,
        open_tool=None,
    )
    res = _run_pytest_with_plugin(
        repo3 / "backend",
        ["tests/test_sample.py::test_fast"],
        env_overrides={"CLAUDE_CODE_SESSION_ID": "sess-1"},
    )
    assert res.returncode == 0
    assert _read_invocations(log3) == []

    # 4. Switched branch and detached HEAD leave pytest untouched.
    repo4, log4 = _init_checkout(
        tmp_path / "branch-mismatch",
        git_template,
        clone_repository,
    )
    subprocess.run(["git", "checkout", "-qb", "other-branch"], cwd=repo4, check=True)
    res = _run_pytest_with_plugin(
        repo4 / "backend",
        ["tests/test_sample.py::test_fast"],
        env_overrides={"CLAUDE_CODE_SESSION_ID": "sess-1"},
    )
    assert res.returncode == 0
    assert _read_invocations(log4) == []

    subprocess.run(["git", "checkout", "-q", "--detach", "HEAD"], cwd=repo4, check=True)
    res = _run_pytest_with_plugin(
        repo4 / "backend",
        ["tests/test_sample.py::test_fast"],
        env_overrides={"CLAUDE_CODE_SESSION_ID": "sess-1"},
    )
    assert res.returncode == 0
    assert _read_invocations(log4) == []

    # 5. ADLC_RECORDED_RUN and direct-start opt-ins (env vars, markers, paths, cached state.json).
    repo5, log5 = _init_checkout(
        tmp_path / "opt-ins",
        git_template,
        clone_repository,
        direct_opt_ins={
            "env_vars": [
                "RUN_ACCEPTANCE_TESTS",
                "RUN_VALIDATOR_EVALUATION",
                "CUSTOM_DIRECT_OPT_IN",
            ],
            "markers": [],
            "paths": ["tools/aws_emulator_tests"],
        },
    )
    emu = repo5 / "tools" / "aws_emulator_tests" / "test_emu.py"
    emu.parent.mkdir(parents=True, exist_ok=True)
    emu.write_text("def test_emu():\n    assert True\n", encoding="utf-8")

    for args, extra_env in (
        (
            ["backend/tests/test_sample.py::test_fast"],
            {"CLAUDE_CODE_SESSION_ID": "s", "ADLC_RECORDED_RUN": "demo-feature"},
        ),
        (
            ["backend/tests/test_sample.py::test_fast"],
            {"CLAUDE_CODE_SESSION_ID": "s", "RUN_ACCEPTANCE_TESTS": "1"},
        ),
        (
            ["backend/tests/test_sample.py::test_fast"],
            {"CLAUDE_CODE_SESSION_ID": "s", "RUN_VALIDATOR_EVALUATION": "1"},
        ),
        (
            ["backend/tests/test_sample.py::test_fast"],
            {"CLAUDE_CODE_SESSION_ID": "s", "CUSTOM_DIRECT_OPT_IN": "1"},
        ),
        (
            ["-m", "slow", "backend/tests/test_sample.py"],
            {"CLAUDE_CODE_SESSION_ID": "s"},
        ),
        (
            ["tools/aws_emulator_tests/test_emu.py"],
            {"CLAUDE_CODE_SESSION_ID": "s"},
        ),
    ):
        res = _run_pytest_with_plugin(repo5, args, env_overrides=extra_env)
        assert res.returncode == 0, res.stdout + res.stderr
    assert _read_invocations(log5) == []


def test_reach_recorder_writes_shards_for_configured_trees_only_when_enabled(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """ADLC keep-list item 6: `ADLC_REACH_RECORD=1` records executed files
    inside `source_trees` into `.adlc-cache/reach.d/`; control with
    `ADLC_REACH_RECORD=0` writes no shard."""
    repo, _ = _init_checkout(
        tmp_path / "reach-repo",
        git_template,
        clone_repository,
        open_stage=None,
        open_tool=None,
        source_trees=["custom_pkg"],
    )
    pkg = repo / "custom_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "logic.py").write_text("def compute():\n    return 42\n", encoding="utf-8")
    test_file = repo / "backend" / "tests" / "test_reach_case.py"
    test_file.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(repo)!r})\n"
        "from custom_pkg.logic import compute\n"
        "def test_compute():\n"
        "    assert compute() == 42\n",
        encoding="utf-8",
    )

    # Control: ADLC_REACH_RECORD=0 writes no shard.
    res_off = _run_pytest_with_plugin(
        repo,
        ["backend/tests/test_reach_case.py"],
        env_overrides={"ADLC_REACH_RECORD": "0"},
    )
    assert res_off.returncode == 0, res_off.stdout + res_off.stderr
    shard_dir = repo / ".adlc-cache" / "reach.d"
    assert not shard_dir.exists()

    # Enabled: ADLC_REACH_RECORD=1 records `custom_pkg/logic.py`.
    res_on = _run_pytest_with_plugin(
        repo,
        ["backend/tests/test_reach_case.py"],
        env_overrides={"ADLC_REACH_RECORD": "1"},
    )
    assert res_on.returncode == 0, res_on.stdout + res_on.stderr
    shards = list(shard_dir.glob("*.json"))
    assert len(shards) == 1
    payload = json.loads(shards[0].read_text(encoding="utf-8"))
    assert (
        "custom_pkg/logic.py" in payload["modules"]["backend/tests/test_reach_case.py"]
    )


def test_pth_boot_and_overwritten_pythonpath_subprocess_import_zero_adlc_or_yaml(
    tmp_path: Path,
) -> None:
    """ADLC keep-list item 6: `_adlc_pth_boot.configure()` mutates
    `PYTEST_PLUGINS` only for active triggers when `ADLC_RECORDED_RUN` is
    absent, and a subprocess that overwrites `PYTHONPATH` still resolves
    `adlc_pytest_plugin` via `.venv` `_adlc_pytest_plugin.pth` with zero `adlc`
    or `yaml` imports."""
    root = tmp_path / "checkout"
    site_packages = (
        root
        / ".venv"
        / "lib"
        / f"python{sys.version_info.major}.{sys.version_info.minor}"
        / "site-packages"
    )
    site_packages.mkdir(parents=True)
    install._materialize_self_share(root)

    pth_path = site_packages / "_adlc_pytest_plugin.pth"
    assert pth_path.is_file()
    lines = pth_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert Path(lines[0]) == (root / ".adlc/local/share/adlc/pytest_plugin").resolve()
    assert "_adlc_pth_boot" in lines[1]

    import sysconfig

    host_site_paths = list(
        dict.fromkeys(
            path
            for path in (
                sysconfig.get_paths().get("purelib"),
                sysconfig.get_paths().get("platlib"),
            )
            if path
        )
    )

    def _probe(extra_env: dict[str, str]) -> dict[str, Any]:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(tmp_path / "unrelated-only"),
            **extra_env,
        }
        code = (
            "import json, os, site, sys\n"
            f"sys.path.extend({host_site_paths!r})\n"
            f"site.addsitedir({str(site_packages)!r})\n"
            "import adlc_pytest_plugin\n"
            "loaded = sorted(name for name in sys.modules if name == 'adlc' or name.startswith('adlc.') or name == 'yaml' or name.startswith('yaml.'))\n"
            "print(json.dumps({'pytest_plugins': os.environ.get('PYTEST_PLUGINS'), 'plugin_file': adlc_pytest_plugin.__file__, 'loaded': loaded}))\n"
        )
        result = subprocess.run(
            [sys.executable, "-S", "-c", code],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(result.stdout.strip())

    # Plain shell: PYTEST_PLUGINS unchanged, plugin importable with zero adlc/yaml.
    plain = _probe({})
    assert plain["pytest_plugins"] is None
    assert plain["loaded"] == []
    assert (
        Path(plain["plugin_file"]).resolve()
        == (
            root / ".adlc/local/share/adlc/pytest_plugin/adlc_pytest_plugin.py"
        ).resolve()
    )

    # Recorded run: PYTEST_PLUGINS unchanged even with session variable set.
    recorded = _probe({"CLAUDE_CODE_SESSION_ID": "sess-1", "ADLC_RECORDED_RUN": "demo"})
    assert recorded["pytest_plugins"] is None

    # Active session or ADLC_REACH_RECORD=1 appends adlc_pytest_plugin.
    for trigger in (
        {"CLAUDE_CODE_SESSION_ID": "sess-1"},
        {"CODEX_THREAD_ID": "thread-1"},
        {"ORCA_TERMINAL_HANDLE": "term-1"},
        {"ADLC_REACH_RECORD": "1"},
    ):
        triggered = _probe({**trigger, "PYTEST_PLUGINS": "existing_plugin"})
        assert triggered["pytest_plugins"] == "existing_plugin,adlc_pytest_plugin"


def test_materialization_settings_merge_stdlib_runtime_profile_and_state_mirroring(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """ADLC keep-list item 6: `_materialize_self_share` writes the plugin,
    `.pth`, and merges `.claude/settings.local.json` while preserving existing
    keys; `--runtime-profile` prints valid JSON without importing `pytest`; and
    `state.save(ws)` mirrors and clears `open_stage`/`open_tool`."""
    repo = tmp_path / "repo"
    clone_repository(git_template, repo)
    (repo / ".adlc").mkdir()
    site_packages = repo / ".venv" / "lib" / "python3.13" / "site-packages"
    site_packages.mkdir(parents=True)

    settings_path = repo / ".claude" / "settings.local.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps(
            {
                "permissions": {"allow": ["Bash(make test)"]},
                "env": {"CUSTOM_VAR": "keep-me", "PYTEST_PLUGINS": "my_plugin"},
            }
        ),
        encoding="utf-8",
    )

    install._materialize_self_share(repo)
    plugin_dir = (repo / ".adlc/local/share/adlc/pytest_plugin").resolve()
    plugin_file = plugin_dir / "adlc_pytest_plugin.py"
    boot_file = plugin_dir / "_adlc_pth_boot.py"
    assert plugin_file.is_file()
    assert boot_file.is_file()
    assert (site_packages / "_adlc_pytest_plugin.pth").is_file()

    merged = json.loads(settings_path.read_text(encoding="utf-8"))
    assert merged["permissions"] == {"allow": ["Bash(make test)"]}
    assert merged["env"]["CUSTOM_VAR"] == "keep-me"
    assert merged["env"]["PYTEST_PLUGINS"] == "my_plugin,adlc_pytest_plugin"
    assert str(plugin_dir) in merged["env"]["PYTHONPATH"].split(os.pathsep)

    # `--runtime-profile` prints valid JSON without importing `pytest` (verified
    # by injecting a blocker for `pytest` on `sys.meta_path`).
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import runpy, sys\n"
            "class _BlockPytest:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'pytest' or name.startswith('pytest.'):\n"
            "            raise AssertionError('pytest must not be imported')\n"
            "        return None\n"
            "sys.meta_path.insert(0, _BlockPytest())\n"
            f"sys.argv = [{str(plugin_file)!r}, '--runtime-profile']\n"
            "try:\n"
            f"    runpy.run_path({str(plugin_file)!r}, run_name='__main__')\n"
            "except SystemExit as exc:\n"
            "    raise SystemExit(exc.code)\n",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr
    profile = json.loads(probe.stdout.strip())
    assert set(profile) == {
        "implementation",
        "version",
        "system",
        "architecture",
        "distributions",
    }

    # `state.save(ws)` mirrors and clears `open_stage` and `open_tool`.
    slug = "mirror-demo"
    subprocess.run(["git", "checkout", "-qb", slug], cwd=repo, check=True)
    ws = state.create(repo, slug, "2026-12-06T00:00:00Z")
    ws.state["branch"] = slug
    ws.state["risk"] = "low"
    ws.state["workflow"] = {"reviews": "direct", "stops": "every-stop"}
    ws.state["execution"].append(
        {
            "seq": 1,
            "kind": "run",
            "started": "2026-12-06T00:00:00Z",
            "ended": None,
            "stage": "specification",
            "tool": "antigravity",
        }
    )
    state.save(ws)
    mirrored = install.read_local_state(repo)
    assert mirrored["slug"] == slug
    assert mirrored["branch"] == slug
    assert mirrored["open_stage"] == "specification"
    assert mirrored["open_tool"] == "antigravity"
    assert mirrored["pytest_direct_opt_ins"] == {
        "env_vars": [],
        "markers": [],
        "paths": [],
    }
    assert mirrored["source_trees"] == []

    # Configured opt-ins and reach trees mirror from `.adlc/config.yml` and `.adlc/test-map.yml`.
    (repo / ".adlc" / "config.yml").write_text(
        "version: 1\n"
        "pytest_direct_opt_ins:\n"
        "  env_vars: [RUN_CUSTOM_SUITE]\n"
        "  markers: [slow]\n"
        "  paths: [tests/custom]\n",
        encoding="utf-8",
    )
    (repo / ".adlc" / "test-map.yml").write_text(
        "version: 1\nsource_trees: [app, lib]\n", encoding="utf-8"
    )
    state.save(ws)
    configured = install.read_local_state(repo)
    assert configured["pytest_direct_opt_ins"] == {
        "env_vars": ["RUN_CUSTOM_SUITE"],
        "markers": ["slow"],
        "paths": ["tests/custom"],
    }
    assert configured["source_trees"] == ["app", "lib"]

    # Closing the run clears `open_stage` and `open_tool`.
    ws.state["execution"] = []
    ws.state["history"].append(
        {
            "seq": 1,
            "stage": "specification",
            "started": "2026-12-06T00:00:00Z",
            "finished": "2026-12-06T00:05:00Z",
            "tool": "antigravity",
            "model": "gemini-4-neon",
            "provider": "google",
            "effort": "high",
            "base_commit": "0" * 40,
            "verdict": "done",
            "notes": "Closed run.",
        }
    )
    state.save(ws)
    cleared = install.read_local_state(repo)
    assert "open_stage" not in cleared
    assert "open_tool" not in cleared
