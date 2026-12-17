"""Runtime exclusion, idle activation, settlement, and one-assignment ADLC_BIN.

Protects ADLC keep-list items 2 and 5: active or unproved writers keep their runtime,
while proved idle open runs retain their records and work across activation.
Settlement preserves unresolved questions and clears ownership only at its boundary.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_adlc_bootstrap_pin as boot_fixtures

from adlc import (
    coordination,
    events,
    install,
    operator_record,
    policy,
    runtime,
    state,
    worker_observation,
)


def test_runtime_lock_keeps_activation_out_of_a_live_command(tmp_path: Path) -> None:
    """ADLC items 2 and 5: another command cannot replace a live command's runtime."""
    from _repo import SRC_ROOT

    (tmp_path / ".adlc").mkdir()
    (tmp_path / ".adlc/lock").write_text("version=0.1.0\n")
    launcher = tmp_path / ".adlc/local/bin/adlc"
    launcher.parent.mkdir(parents=True)
    launcher.write_text('#!/bin/sh\nexec /state/adlc/envs/pin-a/bin/python -m adlc "$@"\n')
    env = {**os.environ, "PYTHONPATH": str(SRC_ROOT)}
    code = (
        "from pathlib import Path\nfrom adlc import runtime\nimport sys\n"
        "with runtime.command(Path(sys.argv[1])):\n"
        " print('held', flush=True)\n sys.stdin.readline()\n"
    )
    child = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout is not None and child.stdout.readline().strip() == "held"
        work = tmp_path / "work"
        work.write_text("uncommitted work")
        result = install.activate_pin_if_idle(tmp_path, tmp_path / "pin-b")
        assert result["status"] == "staged"
        assert install.read_local_state(tmp_path)["active_pin"] == "pin-a"
        assert work.read_text() == "uncommitted work"
        with runtime.command(tmp_path):
            with runtime.activation(tmp_path) as acquired:
                assert acquired is False
        assert child.stdin is not None
        child.stdin.write("release\n")
        child.stdin.flush()
        assert child.wait(timeout=10) == 0
        # Only the live command changed: this process releases its own shared
        # side before requesting exclusive ownership, including nested entry.
        with runtime.command(tmp_path):
            with runtime.activation(tmp_path) as acquired:
                assert acquired is False
        with runtime.command(tmp_path, arguments=["sync"]), runtime.command(tmp_path):
            with runtime.activation(tmp_path) as acquired:
                assert acquired is True
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)


def test_waiting_old_executable_cannot_dispatch_after_activation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADLC item 2: a wrapper selection made before activation cannot write afterward."""
    (tmp_path / ".adlc/local/bin").mkdir(parents=True)
    (tmp_path / ".adlc/lock").write_text("version=0.1.1\n")
    install.write_local_state(tmp_path, {"active_pin": "pin-b"})
    monkeypatch.setattr(sys, "prefix", "/state/adlc/envs/pin-a")
    wrote = tmp_path / "dispatched"
    with pytest.raises(runtime.RuntimeChanged):
        with runtime.command(tmp_path):
            wrote.write_text("old command")
    assert not wrote.exists()
    monkeypatch.setattr(sys, "prefix", "/state/adlc/envs/pin-b")
    with runtime.command(tmp_path):
        wrote.write_text("new command")
    assert wrote.read_text() == "new command"
    override = tmp_path / "override"
    override.write_text('#!/bin/sh\nexec /state/adlc/envs/pin-a/bin/python -m adlc "$@"\n')
    install.update_local_state(tmp_path, adlc_bin=str(override))
    monkeypatch.setattr(sys, "prefix", "/state/adlc/envs/pin-a")
    with runtime.command(tmp_path):
        wrote.write_text("authorized assignment override")
    assert wrote.read_text() == "authorized assignment override"


def test_explicit_adlc_bin_cached_release_dispatches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC item 7, AD-637 comment 9ae8e182: an explicit `ADLC_BIN` that named
    a cached release other than `active_pin` was discarded, and the command
    ran the release of the checkout with no message."""
    (tmp_path / ".adlc/local/bin").mkdir(parents=True)
    (tmp_path / ".adlc/lock").write_text("version=0.1.1\n")
    install.write_local_state(tmp_path, {"active_pin": "pin-a"})
    monkeypatch.setattr(sys, "prefix", "/state/adlc/envs/pin-b")
    launchers = {}
    for pin in ("pin-b", "pin-c"):
        launchers[pin] = tmp_path / f"{pin}-adlc"
        launchers[pin].write_text(f"#!/state/adlc/envs/{pin}/bin/python\n")
    wrote = tmp_path / "dispatched"
    # Control: a process that `ADLC_BIN` does not name still cannot dispatch.
    monkeypatch.setenv("ADLC_BIN", str(launchers["pin-c"]))
    with pytest.raises(runtime.RuntimeChanged):
        with runtime.command(tmp_path):
            wrote.write_text("another release")
    assert not wrote.exists()
    monkeypatch.setenv("ADLC_BIN", str(launchers["pin-b"]))
    with runtime.command(tmp_path):
        wrote.write_text("explicit release")
    assert wrote.read_text() == "explicit release"


@pytest.mark.parametrize("staged", [False, True])
def test_bootstrap_can_sync_a_checkout_before_its_launcher_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, staged: bool,
) -> None:
    """ADLC item 5: bootstrap preserves the previous runtime while activation is staged.

    Record: docs/features/adlc-agent-driven-setup/evidence.md, ph4 startup.
    The bootstrap child must enter the verified pin before materialization.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("trial_bootstrap", boot_fixtures.BOOTSTRAP_SRC)
    assert spec is not None and spec.loader is not None
    bootstrap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bootstrap)
    root = tmp_path / "checkout"
    boot_fixtures._install_wrappers(root)
    boot_fixtures._write_source_lock(root, "a" * 40)
    selected = tmp_path / "adlc/envs/selected"
    previous = tmp_path / "adlc/envs/previous"
    (previous / "bin").mkdir(parents=True)
    (previous / "bin/python").write_text("previous interpreter")
    (previous / ".adlc-ready").touch()
    monkeypatch.setattr(sys, "prefix", str(selected))
    monkeypatch.setattr(bootstrap, "ensure_env", lambda *args, **kwargs: selected)
    monkeypatch.setattr(bootstrap, "envs_dir", lambda: selected.parent)
    dispatched = []
    monkeypatch.setattr(bootstrap, "_exec_python", lambda env, *args, **kwargs: dispatched.append(env) or 0)

    def sync_child(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert argv == [str(selected / "bin/python"), "-E", "-m", "adlc", "sync"]
        with runtime.command(root, lock_digest=kwargs["env"].get("_ADLC_LOCK_PIN", ""),
                             arguments=["sync"]):
            (root / "synced").write_text("selected pin entered before materialization")
            if staged:
                install.update_local_state(root, active_pin=previous.name,
                                           staged_pin=selected.name)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(bootstrap.subprocess, "run", sync_child)
    assert bootstrap._cmd_run(["--root", str(root), "--", "worktree", "setup"]) == 0
    assert (root / "synced").is_file()
    assert dispatched == [previous if staged else selected]


def test_direct_adlc_sync_enters_target_pin_without_reentry_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 7 (v0.1.9 `./adlc sync` wrapper re-entry incident):
    direct `./adlc sync` after `.adlc/lock` advances passes `_ADLC_LOCK_PIN`
    and bypasses an older `active_pin` or materialized `.adlc/local/bin/adlc`
    so `runtime.command` enters the target pin instead of looping on
    `RuntimeChanged`, and `init` on an existing lock can acquire activation."""
    import hashlib
    import importlib.util

    spec = importlib.util.spec_from_file_location("trial_bootstrap_sync", boot_fixtures.BOOTSTRAP_SRC)
    assert spec is not None and spec.loader is not None
    bootstrap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bootstrap)

    root = tmp_path / "checkout"
    boot_fixtures._install_wrappers(root)
    boot_fixtures._write_source_lock(root, "a" * 40)
    selected = tmp_path / "adlc/envs/selected"
    previous = tmp_path / "adlc/envs/previous"
    for env_dir in (selected, previous):
        (env_dir / "bin").mkdir(parents=True)
        (env_dir / "bin/python").write_text("#!/bin/sh\n")
        (env_dir / ".adlc-ready").touch()

    # Stale `.adlc/local/bin/adlc` pointing at `previous`, new `.adlc/lock` pointing at `selected`.
    launcher = root / ".adlc/local/bin/adlc"
    launcher.parent.mkdir(parents=True)
    launcher.write_text(f'#!/bin/sh\nexec "{previous / "bin/python"}" -E -m adlc "$@"\n')
    launcher.chmod(0o755)
    (root / ".adlc/local/share/adlc").mkdir(parents=True)
    (root / ".adlc/local/share/adlc/SKILL.md").write_text("# stub\n")
    (root / ".adlc/local/pin-stamp").write_text("old-lock-digest\n")
    boot_fixtures._write_source_lock(root, "b" * 40)
    expected_lock_digest = hashlib.sha256((root / ".adlc/lock").read_bytes()).hexdigest()

    monkeypatch.setattr(sys, "prefix", str(selected))
    monkeypatch.setattr(bootstrap, "ensure_env", lambda *args, **kwargs: selected)
    monkeypatch.setattr(bootstrap, "envs_dir", lambda: selected.parent)

    entered: list[tuple[Path, str]] = []

    def fake_exec_python(
        env_dir: Path, checkout: Path, args: list[str], *, use_lock_pin: bool = False
    ) -> int:
        lock_digest = (
            hashlib.sha256((checkout / ".adlc/lock").read_bytes()).hexdigest()
            if use_lock_pin
            else ""
        )
        with runtime.command(checkout, lock_digest=lock_digest, arguments=args):
            entered.append((env_dir, lock_digest))
        return 0

    monkeypatch.setattr(bootstrap, "_exec_python", fake_exec_python)

    # 1. No `active_pin`: `./adlc sync` enters `selected` with `_ADLC_LOCK_PIN` (no RuntimeChanged).
    assert bootstrap._cmd_run(["--root", str(root), "--", "sync"]) == 0
    assert entered == [(selected, expected_lock_digest)]

    # 2. `active_pin` set to `previous`: `./adlc sync` still enters `selected` with `_ADLC_LOCK_PIN`,
    # while an ordinary command (`status`) keeps running `previous`.
    entered.clear()
    install.write_local_state(root, {"active_pin": previous.name})
    assert bootstrap._cmd_run(["--root", str(root), "--", "sync"]) == 0
    assert entered == [(selected, expected_lock_digest)]

    # Verify the shell wrapper `adlc` also routes `sync` to `bootstrap.py` when `active_pin` is set,
    # while routing `status` to `local_bin`.
    marker = tmp_path / "local-bin-called"
    launcher.write_text(f'#!/bin/sh\nprintf "%s" "$1" > "{marker}"\n')
    launcher.chmod(0o755)
    subprocess.run([str(root / "adlc"), "status"], cwd=root, check=True)
    assert marker.read_text() == "status"
    marker.unlink()
    fake_uv = tmp_path / "bin"
    fake_uv.mkdir()
    uv_called = tmp_path / "uv-called"
    (fake_uv / "uv").write_text(f'#!/bin/sh\nprintf "%s" "$*" > "{uv_called}"\n')
    (fake_uv / "uv").chmod(0o755)
    subprocess.run(
        [str(root / "adlc"), "sync"],
        cwd=root,
        env={**os.environ, "PATH": f"{fake_uv}:{os.environ.get('PATH', '')}"},
        check=True,
    )
    assert not marker.exists()
    assert uv_called.read_text().endswith(" -- sync")

    # 3. `init` on a checkout that already has `.adlc/lock` enters without
    # `RuntimeChanged`, releases its own shared lock for `activation`, and
    # revalidates cleanly once `selected` is materialized.
    with runtime.command(root, arguments=["init"]):
        with runtime.activation(root) as acquired:
            assert acquired is True
            install.write_local_state(root, {})
            launcher.write_text(
                f'#!/bin/sh\nexec "{selected / "bin/python"}" -E -m adlc "$@"\n'
            )


def _setup_two_pin_repo(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    index_url: str,
    wheelhouse: Path,
) -> tuple[Path, str, str]:
    """Create a Git repo with Pin A (`tree_a`) committed first and Pin B (`tree_b`)
    committed second, leaving `.adlc/lock` pointing at Pin A."""
    repo = tmp_path / "repo"
    tree_a = boot_fixtures._create_source_package_repo(
        repo,
        git_template,
        clone_repository,
        wheelhouse,
        marker_value="pin-A",
        index_url=index_url,
    )
    # Create a second tree OID for Pin B without updating `.adlc/lock` yet.
    (repo / "packages/adlc/src/adlc/resources/marker.yml").write_text(
        "marker: pin-B\n", encoding="utf-8"
    )
    boot_fixtures._git(repo, "add", "packages/adlc")
    boot_fixtures._git(repo, "commit", "-qm", "pin B package")
    tree_b = boot_fixtures._git(repo, "rev-parse", "HEAD:packages/adlc")
    assert tree_a != tree_b
    return repo, tree_a, tree_b


def _run_adlc(repo: Path, env: dict[str, str], *args: str) -> dict[str, Any]:
    result = subprocess.run(
        [str(repo / "adlc"), *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip())


def test_detached_sync_recovers_after_a_busy_command(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AD-675: a temporary lock conflict must not invent a permanent worker lease."""
    wheelhouse, _, _ = boot_fixtures._make_offline_wheelhouse(tmp_path)
    with boot_fixtures._simple_index_server(wheelhouse) as index_url:
        repo, _, tree_b = _setup_two_pin_repo(
            tmp_path, git_template, clone_repository, index_url, wheelhouse
        )
        boot_fixtures._git(repo, "checkout", "--detach", "-q")
        env = boot_fixtures._offline_uv_env(
            tmp_path / "state", index_url=index_url, uv_cache=tmp_path / "cache"
        )
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        pin_a = install.sync_checkout(repo)["pin"]
        boot_fixtures._write_source_lock(repo, tree_b)
        with runtime.command(repo):
            staged = install.sync_checkout(repo, requested=True)
            assert staged["status"] == "staged"
            assert install._current_materialized_pin(repo) == pin_a

        # An assigned terminal without a feature still has an unknown owner.
        install.update_local_state(repo, assigned_terminal="term-worker")
        assert install.sync_checkout(repo, requested=True)["status"] == "staged"
        assert install._current_materialized_pin(repo) == pin_a
        install.update_local_state(repo, assigned_terminal=None)
        retry = install.sync_checkout(repo, requested=True)
        assert retry["status"] == "synced"
        assert install._current_materialized_pin(repo) == staged["staged_pin"] != pin_a
        local = install.read_local_state(repo)
        assert not local.get("active_pin") and not local.get("staged_pin")


def test_idle_manual_run_adopts_pin_b_without_losing_work(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC items 2 and 5: ended manual turns switch pins without resetting their open run."""
    wheelhouse, _, _ = boot_fixtures._make_offline_wheelhouse(tmp_path)
    with boot_fixtures._simple_index_server(wheelhouse) as index_url:
        repo, _, tree_b = _setup_two_pin_repo(tmp_path, git_template, clone_repository, index_url, wheelhouse)
        env = boot_fixtures._offline_uv_env(tmp_path / "state", index_url=index_url, uv_cache=tmp_path / "cache")
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        assert install.sync_checkout(repo)["status"] == "synced"
        ws = state.create(repo, "manual-run", "2026-12-01T00:00:00Z")
        ws.state["risk"] = "low"
        ws.state["workflow"] = {"reviews": "direct", "stops": "no-stops"}
        ws.state["execution"].append({"seq": 1, "kind": "run", "started": "2026-12-01T00:00:00Z",
                                      "ended": None, "stage": "specification", "tool": "claude-code"})
        state.save(ws)
        install.acquire_lease(repo, slug=ws.slug, assigned_tool="claude-code")
        session = "12345678-1234-1234-1234-123456789abc"
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)
        monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term-manual")
        monkeypatch.setattr(worker_observation, "manual_identity", lambda tool: (400, "original"))
        monkeypatch.setattr(worker_observation, "_processes", lambda: {400: (1, "original", "claude")})
        install.remember_manual_run(repo, ws, "claude-code")
        work = repo / "unfinished.py"
        work.write_text("uncommitted work")
        question = operator_record.record_path(repo, ws.slug)
        question.write_text(json.dumps({"entries": [{"session": session, "terminal": "term-manual",
                            "harness": "claude-code", "shown": "2026-12-01T00:00:01Z", "answered": ""}],
                            "checks": {}, "wakes": []}))
        before = ws.path.read_bytes(), work.read_bytes(), question.read_bytes()
        boot_fixtures._write_source_lock(repo, tree_b)
        assert install.sync_checkout(repo)["status"] == "staged"
        for name in ("UserPromptSubmit", "PreToolUse"):
            events.record({"hook_event_name": name, "session_id": session,
                           "prompt": "manual work", "tool_name": "Bash"}, "claude-code", repo,
                          {"ORCA_TERMINAL_HANDLE": "term-manual"})
        assert install.sync_checkout(repo)["status"] == "staged"
        events.record({"hook_event_name": "Stop", "session_id": session}, "claude-code", repo,
                      {"ORCA_TERMINAL_HANDLE": "term-manual"})
        assert install.sync_checkout(repo)["status"] == "synced"
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-B"
        assert (ws.path.read_bytes(), work.read_bytes(), question.read_bytes()) == before
        local = install.read_local_state(repo)
        assert local["manual_session"] == session and local["manual_run_seq"] == 1
        assert local["active_pin"] and not local.get("staged_pin")


def test_assignment_lease_holds_across_operator_question_and_switches_at_next_boundary(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 5: an open `.operator-question.json` wait under Pin A
    causes `sync` to stage Pin B without altering `.adlc/local/`; a Pin A
    coordinator stays valid across transition (never `unobserved`); `hook
    operator-answer` keeps Pin A through the answering turn; and releasing once
    idle atomically switches to Pin B."""
    wheelhouse, _, _ = boot_fixtures._make_offline_wheelhouse(tmp_path)
    xdg_state = tmp_path / "xdg-state"
    uv_cache = tmp_path / "uv-cache"

    with boot_fixtures._simple_index_server(wheelhouse) as index_url:
        repo, _tree_a, tree_b = _setup_two_pin_repo(
            tmp_path, git_template, clone_repository, index_url, wheelhouse
        )
        env = boot_fixtures._offline_uv_env(
            xdg_state, index_url=index_url, uv_cache=uv_cache
        )
        for key, value in env.items():
            monkeypatch.setenv(key, value)

        # Materialize Pin A and acquire lease for an open stage run + operator question.
        synced_a = install.sync_checkout(repo)
        assert synced_a["status"] == "synced"
        pin_a = synced_a["pin"]
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"

        slug = "demo"
        boot_fixtures._git(repo, "checkout", "-qb", slug)
        ws = state.create(repo, slug, "2026-12-04T10:00:00Z")
        ws.state["risk"] = "low"
        ws.state["workflow"] = {"reviews": "direct", "stops": "every-stop"}
        ws.state["execution"].append(
            {
                "seq": 1,
                "kind": "run",
                "started": "2026-12-04T10:00:00Z",
                "ended": None,
                "stage": "specification",
                "tool": "claude-code",
            }
        )
        state.save(ws)
        install.acquire_lease(
            repo,
            slug=slug,
            assigned_terminal="term-worker-1",
            assigned_tool="claude-code",
        )
        # Open an unanswered `.operator-question.json` entry under Pin A.
        worker_session = "22222222-2222-2222-2222-222222222222"
        q_path = operator_record.record_path(repo, slug)
        q_path.parent.mkdir(parents=True, exist_ok=True)
        q_path.write_text(
            json.dumps(
                {
                    "entries": [
                        {
                            "role": "worker",
                            "terminal": "term-worker-1",
                            "session": worker_session,
                            "shown": "2026-12-04T10:01:00Z",
                            "answered": "",
                            "turn_ended": "",
                        }
                    ],
                    "checks": {},
                    "wakes": [],
                }
            ),
            encoding="utf-8",
        )

        # Advance `.adlc/lock` to Pin B and run `sync`: must pre-build Pin B and
        # record `staged_pin` without altering `.adlc/local/bin/adlc`.
        boot_fixtures._write_source_lock(repo, tree_b)
        staged = install.sync_checkout(repo)
        assert staged["status"] == "staged"
        assert staged["active_pin"] == pin_a
        pin_b = staged["staged_pin"]
        assert pin_b != pin_a
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"

        # Pin A coordinator tolerance across transition: pre-transition Grok
        # `--agent .grok/agents/adlc-coordinator.md` stays `loaded` / `observed`,
        # never `unobserved`.
        table = policy.load(repo)
        grok_session = {
            "id": "11111111-1111-1111-1111-111111111111",
            "tool": "grok",
            "registered": True,
            "hook_version": coordination.COORDINATOR_HOOK_VERSION,
        }
        fake_processes = {
            os.getppid(): (100, "2026-12-04T10:00:00Z", "python -m adlc"),
            100: (
                1,
                "2026-12-04T10:00:00Z",
                "grok --agent .grok/agents/adlc-coordinator.md "
                "--session-id 11111111-1111-1111-1111-111111111111",
            ),
        }
        assert (
            worker_observation.coordinator_hooks(
                fake_processes, grok_session, table, ancestry=True
            )
            == "loaded"
        )
        driver = coordination.DriverState(
            slug=slug,
            worktree=str(repo.resolve()),
            coordinator={"terminal": "term-coord", "sessions": [grok_session]},
        )
        caller_state = coordination._caller_state(
            driver,
            repo,
            {"ORCA_TERMINAL_HANDLE": "term-coord", "ORCA_WORKTREE_ID": f"r::{repo}"},
            fake_processes,
            table,
        )
        assert caller_state == "observed"

        # Operator answers (`hook operator-answer`): lease stays held through the
        # answering turn so both hook and completion commands run under Pin A.
        operator_record.answer(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "AskUserQuestion",
                "tool_response": {"answers": {"q": "go"}},
                "session_id": worker_session,
            },
            "claude-code",
            repo,
            environ={"ORCA_TERMINAL_HANDLE": "term-worker-1"},
        )
        answered_record = json.loads(q_path.read_text(encoding="utf-8"))
        assert answered_record["entries"][0]["answered"]
        # Even if the stage run finishes before turn_end, answering turn holds Pin A.
        ws.state["execution"] = []
        ws.state["history"].append(
            {
                "seq": 1,
                "stage": "specification",
                "started": "2026-12-04T10:00:00Z",
                "finished": "2026-12-04T10:02:00Z",
                "tool": "claude-code",
                "model": "claude-sonnet-5-5",
                "provider": "anthropic",
                "effort": "high",
                "base_commit": "0" * 40,
                "verdict": "done",
                "notes": "Spec written.",
            }
        )
        state.save(ws)
        still_held = install.release_lease_if_idle(repo, slug=slug)
        assert still_held["released"] is False
        assert "answering turn in progress" in still_held["reasons"]
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"

        # Answering turn finishes (`turn_ended` set): lease now releases atomically
        # to Pin B and clears `staged_pin`.
        entries = json.loads(q_path.read_text(encoding="utf-8"))
        entries["entries"][0]["turn_ended"] = "2026-12-04T10:02:30Z"
        q_path.write_text(json.dumps(entries), encoding="utf-8")

        released = install.release_lease_if_idle(repo, slug=slug)
        assert released["released"] is True
        assert released["pin"] == pin_b
        local_state = install.read_local_state(repo)
        assert not local_state.get("active_pin")
        assert not local_state.get("staged_pin")
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-B"


def test_antigravity_agent_wait_and_unknown_wait_hold_lease_until_closed_or_exited(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 5: an Antigravity author's active or unknown Orca
    `observation.agentWait` holds `active_pin` until terminal closure, proved
    exit, or explicit `agentWait: None`."""
    wheelhouse, _, _ = boot_fixtures._make_offline_wheelhouse(tmp_path)
    xdg_state = tmp_path / "xdg-state"
    uv_cache = tmp_path / "uv-cache"

    class _FakeOrca:
        def __init__(self) -> None:
            self.receipt: dict[str, Any] = {
                "observation": {"agentWait": {"kind": "question"}}
            }
            self.open_terminals: list[str] = ["term-ag-1"]

        def worker_show(self, dispatch_id: str) -> Any:
            return SimpleNamespace(
                receipt=self.receipt,
                liveness="live",
                host_liveness="live",
                liveness_reason="",
            )

        def terminal_list(self) -> list[Any]:
            return [SimpleNamespace(handle=h) for h in self.open_terminals]

    with boot_fixtures._simple_index_server(wheelhouse) as index_url:
        repo, _tree_a, tree_b = _setup_two_pin_repo(
            tmp_path, git_template, clone_repository, index_url, wheelhouse
        )
        env = boot_fixtures._offline_uv_env(
            xdg_state, index_url=index_url, uv_cache=uv_cache
        )
        for key, value in env.items():
            monkeypatch.setenv(key, value)

        synced_a = install.sync_checkout(repo)
        pin_a = synced_a["pin"]
        slug = "ag-demo"
        driver_path = repo / "docs" / "features" / slug / ".driver.json"
        driver_path.parent.mkdir(parents=True, exist_ok=True)
        driver_path.write_text(
            json.dumps(
                {
                    "slug": slug,
                    "assignment": {
                        "stage": "specification",
                        "dispatch_id": "ctx_ag_1",
                        "terminal": "term-ag-1",
                        "tool": "antigravity",
                        "accepted": True,
                    },
                }
            ),
            encoding="utf-8",
        )
        fake_orca = _FakeOrca()
        install.acquire_lease(
            repo,
            slug=slug,
            assigned_terminal="term-ag-1",
            assigned_tool="antigravity",
            orca=fake_orca,
        )

        # Stage Pin B while Orca reports active Antigravity agentWait.
        boot_fixtures._write_source_lock(repo, tree_b)
        staged = install.sync_checkout(repo, orca=fake_orca)
        assert staged["status"] == "staged"
        assert staged["active_pin"] == pin_a
        pin_b = staged["staged_pin"]

        # Unknown wait (no `agentWait` key in observation, terminal still open):
        # still holds Pin A!
        fake_orca.receipt = {"observation": {}}
        held_unknown = install.release_lease_if_idle(repo, slug=slug, orca=fake_orca)
        assert held_unknown["released"] is False
        assert held_unknown["reasons"]
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"

        # Terminal closure releases the hold and switches atomically to Pin B.
        fake_orca.open_terminals = []
        released = install.release_lease_if_idle(repo, slug=slug, orca=fake_orca)
        assert released["released"] is True
        assert released["pin"] == pin_b
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-B"


def test_one_assignment_adlc_bin_override_returns_to_lock_on_release(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 5: a one-assignment `ADLC_BIN` override serves that
    assignment and returns to `.adlc/lock` once the lease releases."""
    wheelhouse, _, _ = boot_fixtures._make_offline_wheelhouse(tmp_path)
    xdg_state = tmp_path / "xdg-state"
    uv_cache = tmp_path / "uv-cache"

    with boot_fixtures._simple_index_server(wheelhouse) as index_url:
        repo, _tree_a, _tree_b = _setup_two_pin_repo(
            tmp_path, git_template, clone_repository, index_url, wheelhouse
        )
        env = boot_fixtures._offline_uv_env(
            xdg_state, index_url=index_url, uv_cache=uv_cache
        )
        for key, value in env.items():
            monkeypatch.setenv(key, value)

        synced_a = install.sync_checkout(repo)
        assert synced_a["status"] == "synced"

        custom_bin = tmp_path / "custom-adlc"
        custom_bin.write_text(
            '#!/bin/sh\necho \'{"marker": "custom-adlc-bin"}\'\n',
            encoding="utf-8",
        )
        custom_bin.chmod(0o755)

        slug = "bin-demo"
        ws = state.create(repo, slug, "2026-12-04T11:00:00Z")
        ws.state["risk"] = "low"
        ws.state["workflow"] = {"reviews": "direct", "stops": "every-stop"}
        ws.state["execution"].append(
            {
                "seq": 1,
                "kind": "run",
                "started": "2026-12-04T11:00:00Z",
                "ended": None,
                "stage": "specification",
                "tool": "claude-code",
            }
        )
        state.save(ws)
        install.acquire_lease(
            repo,
            slug=slug,
            assigned_tool="claude-code",
            adlc_bin=str(custom_bin),
        )

        # While the leased assignment is active, `./adlc` dispatches to `adlc_bin`.
        assert _run_adlc(repo, env, "status")["marker"] == "custom-adlc-bin"

        # Finish the run and release lease: `adlc_bin` clears and `./adlc` returns to `.adlc/lock`.
        ws.state["execution"] = []
        ws.state["history"].append(
            {
                "seq": 1,
                "stage": "specification",
                "started": "2026-12-04T11:00:00Z",
                "finished": "2026-12-04T11:05:00Z",
                "tool": "claude-code",
                "model": "claude-sonnet-5-5",
                "provider": "anthropic",
                "effort": "high",
                "base_commit": "0" * 40,
                "verdict": "done",
                "notes": "Spec written.",
            }
        )
        state.save(ws)
        released = install.release_lease_if_idle(repo, slug=slug)
        assert released["released"] is True
        assert not install.read_local_state(repo).get("adlc_bin")
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"


def test_command_paths_wire_default_orca_client_and_unreadable_record_holds_lease(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 5 (F10): real CLI/command paths (`sync`, `upgrade`,
    `coordination.plan`, and `finish`/`begin` lease checks) construct the Orca
    client by default so an active Antigravity `agentWait` holds Pin A without
    requiring `orca=` injection, and an existing unreadable `adlc.yml` keeps
    the hold instead of dropping it."""
    from adlc import control, orca_cli

    wheelhouse, _, _ = boot_fixtures._make_offline_wheelhouse(tmp_path)
    xdg_state = tmp_path / "xdg-state"
    uv_cache = tmp_path / "uv-cache"

    class _FakeOrca:
        receipt: dict[str, Any] = {"observation": {"agentWait": {"kind": "question"}}}
        open_terminals: list[str] = ["term-ag-cmd"]
        calls: int = 0

        def worker_show(self, dispatch_id: str) -> Any:
            type(self).calls += 1
            return SimpleNamespace(
                receipt=type(self).receipt,
                liveness="live",
                host_liveness="live",
                liveness_reason="",
            )

        def terminal_list(self) -> list[Any]:
            return [SimpleNamespace(handle=h) for h in type(self).open_terminals]

    monkeypatch.setattr(orca_cli, "Orca", _FakeOrca)

    with boot_fixtures._simple_index_server(wheelhouse) as index_url:
        repo, _tree_a, tree_b = _setup_two_pin_repo(
            tmp_path, git_template, clone_repository, index_url, wheelhouse
        )
        env = boot_fixtures._offline_uv_env(
            xdg_state, index_url=index_url, uv_cache=uv_cache
        )
        for key, value in env.items():
            monkeypatch.setenv(key, value)

        assert control.main(["sync"], root=repo) == 0
        pin_a = install.read_local_state(repo)
        assert not pin_a.get("active_pin")
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"

        slug = "ag-cmd"
        boot_fixtures._git(repo, "checkout", "-qb", slug)
        ws = state.create(repo, slug, "2026-12-04T12:00:00Z")
        ws.state["risk"] = "low"
        ws.state["workflow"] = {"reviews": "direct", "stops": "every-stop"}
        ws.state["history"].append(
            {
                "seq": 1,
                "stage": "specification",
                "started": "2026-12-04T12:00:00Z",
                "finished": "2026-12-04T12:02:00Z",
                "tool": "antigravity",
                "model": "gemini-4-neon",
                "provider": "google",
                "effort": "high",
                "base_commit": "0" * 40,
                "verdict": "done",
                "notes": "Spec written.",
            }
        )
        state.save(ws)
        driver_path = repo / "docs" / "features" / slug / ".driver.json"
        driver_path.write_text(
            json.dumps(
                {
                    "slug": slug,
                    "assignment": {
                        "stage": "specification",
                        "dispatch_id": "ctx_ag_cmd",
                        "terminal": "term-ag-cmd",
                        "tool": "antigravity",
                        "accepted": True,
                    },
                }
            ),
            encoding="utf-8",
        )
        # Accepted Antigravity assignment, no open `adlc.yml` run, no `.operator-question.json`.
        install.acquire_lease(
            repo,
            slug=slug,
            assigned_terminal="term-ag-cmd",
            assigned_tool="antigravity",
        )

        # `control.main(["upgrade", "--self", ...])` must stage Pin B rather than switching.
        assert control.main(["upgrade", "--self", "--subpath", "packages/adlc"], root=repo) == 0
        assert _FakeOrca.calls >= 1
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"
        after_upgrade = install.read_local_state(repo)
        assert after_upgrade.get("staged_pin")
        assert after_upgrade.get("active_pin") != after_upgrade.get("staged_pin")

        # `control.main(["sync"])` must keep Pin A materialized while `agentWait` holds.
        assert control.main(["sync"], root=repo) == 0
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"

        # `coordination.plan` must also keep the lease held while `agentWait` is active.
        try:
            coordination.plan(repo, slug)
        except Exception:
            pass
        assert install.read_local_state(repo).get("active_pin")
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"

        # `release_lease_if_idle` with default `orca=None` (used by `finish` / `begin`) holds too.
        held = install.release_lease_if_idle(repo, slug=slug)
        assert held["released"] is False
        assert held["reasons"]

        # Corrupting existing `adlc.yml` must fail closed and keep the hold even after
        # Antigravity wait clears.
        _FakeOrca.receipt = {"observation": {"agentWait": None}}
        valid_yaml = ws.path.read_text(encoding="utf-8")
        ws.path.write_text("schema: [unclosed\n", encoding="utf-8")
        unreadable_held = install.release_lease_if_idle(repo, slug=slug)
        assert unreadable_held["released"] is False
        assert unreadable_held["reasons"]
        assert control.main(["sync"], root=repo) == 0
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"

        # Control: once `adlc.yml` is readable again and `agentWait` is cleared,
        # `sync` / `release_lease_if_idle` switches atomically to Pin B.
        ws.path.write_text(valid_yaml, encoding="utf-8")
        released = install.release_lease_if_idle(repo, slug=slug)
        assert released["released"] is True
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-B"
        assert tree_b


def test_materialize_for_env_updates_share_across_shared_base_python_and_fails_closed(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 5 (S2): switching between two pins whose venv
    `bin/python` symlinks resolve to the same base CPython binary still
    materializes `.adlc/local/share/adlc/` from the target pin's installed
    resources, and a target materialization failure fails closed without
    updating `.adlc/local/bin/adlc`, `.adlc/local/share/adlc/`, or `pin-stamp`."""
    wheelhouse, _, _ = boot_fixtures._make_offline_wheelhouse(tmp_path)
    xdg_state = tmp_path / "xdg-state"
    uv_cache = tmp_path / "uv-cache"

    with boot_fixtures._simple_index_server(wheelhouse) as index_url:
        repo, _tree_a, tree_b = _setup_two_pin_repo(
            tmp_path, git_template, clone_repository, index_url, wheelhouse
        )
        env = boot_fixtures._offline_uv_env(
            xdg_state, index_url=index_url, uv_cache=uv_cache
        )
        for key, value in env.items():
            monkeypatch.setenv(key, value)

        synced_a = install.sync_checkout(repo)
        assert synced_a["status"] == "synced"
        env_a = Path(synced_a["env"])
        share_marker = repo / ".adlc" / "local" / "share" / "adlc" / "marker.yml"
        assert share_marker.read_text(encoding="utf-8") == "marker: pin-A\n"

        # Build Pin B into a second uv env sharing the same base Python binary.
        boot_fixtures._write_source_lock(repo, tree_b)
        synced_b = install.sync_checkout(repo)
        assert synced_b["status"] == "synced"
        env_b = Path(synced_b["env"])
        assert env_a != env_b
        assert (env_a / "bin" / "python").resolve() == (
            env_b / "bin" / "python"
        ).resolve()
        assert share_marker.read_text(encoding="utf-8") == "marker: pin-B\n"

        # Negative / fail-closed proof: a failing target env raises `StateError`
        # and leaves `.adlc/local/bin/adlc`, `.adlc/local/share/adlc/`, and
        # `pin-stamp` untouched on Pin B.
        before_bin = install.local_bin_path(repo).read_text(encoding="utf-8")
        before_stamp = install.pin_stamp_path(repo).read_text(encoding="utf-8")
        broken_env = tmp_path / "broken-env"
        broken_python = broken_env / "bin" / "python"
        broken_python.parent.mkdir(parents=True)
        broken_python.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        broken_python.chmod(0o755)
        with pytest.raises(state.StateError):
            install.materialize_for_env(repo, broken_env)
        assert install.local_bin_path(repo).read_text(encoding="utf-8") == before_bin
        assert install.pin_stamp_path(repo).read_text(encoding="utf-8") == before_stamp
        assert share_marker.read_text(encoding="utf-8") == "marker: pin-B\n"


def test_release_lease_switching_to_pin_b_materializes_pytest_plugin_pth_and_settings(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC keep-list item 6: releasing an assignment lease onto a Pin B that
    bundles `adlc_pytest_plugin` materializes `pytest_plugin/`, `.venv`
    `_adlc_pytest_plugin.pth`, and `.claude/settings.local.json`."""
    import shutil

    from _repo import SRC_ROOT

    wheelhouse, _, _ = boot_fixtures._make_offline_wheelhouse(tmp_path)
    # This target executes the installer, whose preflight parses project YAML.
    import yaml

    yaml_root = Path(yaml.__file__).parent
    yaml_files = {
        f"yaml/{path.name}": path.read_text(encoding="utf-8")
        for path in yaml_root.glob("*.py")
    }
    yaml_files["yaml/__init__.py"] += "\nVERSION = __version__\n"
    boot_fixtures._build_wheel(wheelhouse, "pyyaml", "6.0.2", yaml_files)
    xdg_state = tmp_path / "xdg-state"
    uv_cache = tmp_path / "uv-cache"

    with boot_fixtures._simple_index_server(wheelhouse) as index_url:
        repo = tmp_path / "repo-plugin"
        boot_fixtures._create_source_package_repo(
            repo,
            git_template,
            clone_repository,
            wheelhouse,
            marker_value="pin-A",
            index_url=index_url,
        )
        site_packages = repo / ".venv" / "lib" / "python3.13" / "site-packages"
        site_packages.mkdir(parents=True)

        env = boot_fixtures._offline_uv_env(
            xdg_state, index_url=index_url, uv_cache=uv_cache
        )
        for key, value in env.items():
            monkeypatch.setenv(key, value)

        # Materialize Pin A (no standalone pytest plugin yet) and acquire a lease.
        synced_a = install.sync_checkout(repo)
        assert synced_a["status"] == "synced"
        assert not (site_packages / "_adlc_pytest_plugin.pth").exists()
        assert not (repo / ".claude" / "settings.local.json").exists()

        slug = "plugin-switch"
        boot_fixtures._git(repo, "checkout", "-qb", slug)
        ws = state.create(repo, slug, "2026-12-06T00:00:00Z")
        ws.state["risk"] = "low"
        ws.state["workflow"] = {"reviews": "direct", "stops": "every-stop"}
        ws.state["execution"].append(
            {
                "seq": 1,
                "kind": "run",
                "started": "2026-12-06T00:00:00Z",
                "ended": None,
                "stage": "specification",
                "tool": "claude-code",
            }
        )
        state.save(ws)
        install.acquire_lease(
            repo,
            slug=slug,
            assigned_terminal="term-worker-plugin",
            assigned_tool="claude-code",
        )

        # Build Pin B with real `install.py` and `resources/` (plus lightweight
        # `state`/`workspace` stubs for the offline stub `yaml` wheel).
        pkg_src = repo / "packages" / "adlc" / "src" / "adlc"
        shutil.rmtree(pkg_src)
        pkg_src.mkdir(parents=True)
        shutil.copy2(SRC_ROOT / "adlc" / "__init__.py", pkg_src / "__init__.py")
        (pkg_src / "state.py").write_text(
            "class StateError(Exception):\n    pass\n", encoding="utf-8"
        )
        (pkg_src / "workspace.py").write_text(
            "from pathlib import Path\nimport yaml\n"
            "parse_yaml = yaml.safe_load\nFEATURES_DIR = Path('docs/features')\n",
            encoding="utf-8",
        )
        shutil.copy2(
            SRC_ROOT / "adlc" / "install.py",
            pkg_src / "install.py",
        )
        shutil.copytree(
            SRC_ROOT / "adlc" / "resources",
            pkg_src / "resources",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        boot_fixtures._git(repo, "add", "packages/adlc")
        boot_fixtures._git(repo, "commit", "-qm", "pin B with standalone pytest plugin")
        tree_b = boot_fixtures._git(repo, "rev-parse", "HEAD:packages/adlc")
        boot_fixtures._write_source_lock(repo, tree_b)

        # While leased, sync stages Pin B without materializing the plugin yet.
        staged = install.sync_checkout(repo)
        assert staged["status"] == "staged"
        assert not (site_packages / "_adlc_pytest_plugin.pth").exists()

        # Close the open run and release the lease: Pin B materializes plugin, `.pth`, and settings.
        ws.state["execution"] = []
        ws.state["history"].append(
            {
                "seq": 1,
                "stage": "specification",
                "started": "2026-12-06T00:00:00Z",
                "finished": "2026-12-06T00:05:00Z",
                "tool": "claude-code",
                "model": "claude-sonnet-5-5",
                "provider": "anthropic",
                "effort": "high",
                "base_commit": "0" * 40,
                "verdict": "done",
                "notes": "Closed run.",
            }
        )
        state.save(ws)
        released = install.release_lease_if_idle(repo, slug=slug)
        assert released["released"] is True
        assert (
            repo / ".adlc/local/share/adlc/pytest_plugin/adlc_pytest_plugin.py"
        ).is_file()
        assert (
            repo / ".adlc/local/share/adlc/pytest_plugin/_adlc_pth_boot.py"
        ).is_file()
        pth_lines = (
            (site_packages / "_adlc_pytest_plugin.pth")
            .read_text(encoding="utf-8")
            .splitlines()
        )
        assert len(pth_lines) == 2
        settings = json.loads(
            (repo / ".claude" / "settings.local.json").read_text(encoding="utf-8")
        )
        assert "adlc_pytest_plugin" in settings["env"]["PYTEST_PLUGINS"]


def test_merge_activates_merged_lock_pin_only_for_built_candidate_across_parent_lock(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADLC item 5: non-candidate `merge` (including a foreign slug argument)
    preserves an active non-`close` worker's leased runtime when a newer pin is
    staged and activates once that worker is idle, while a built merge candidate
    re-enters `--use-lock-pin` before loading config and activates Pin B through
    `merge._prepare_in_candidate`'s `runtime.suspended` handoff."""
    import hashlib

    from _repo import SRC_ROOT
    from adlc import control, heavy_run
    from adlc import merge as merge_operation
    from adlc.state import Workspace

    wheelhouse, _, _ = boot_fixtures._make_offline_wheelhouse(tmp_path)
    xdg_state = tmp_path / "xdg-state"
    uv_cache = tmp_path / "uv-cache"
    ag_observation: dict[str, Any] = {}

    class _FakeOrca:
        def worker_show(self, dispatch_id: str) -> Any:
            return SimpleNamespace(
                receipt={"observation": ag_observation},
                liveness="unverifiable",
                host_liveness="unverifiable",
                liveness_reason="",
            )

        def terminal_list(self) -> list[Any]:
            return [SimpleNamespace(handle="term-ag-worker")]

    with boot_fixtures._simple_index_server(wheelhouse) as index_url:
        repo, tree_a, tree_b = _setup_two_pin_repo(
            tmp_path, git_template, clone_repository, index_url, wheelhouse
        )
        env = boot_fixtures._offline_uv_env(
            xdg_state, index_url=index_url, uv_cache=uv_cache
        )
        for key, value in env.items():
            monkeypatch.setenv(key, value)

        synced_a = install.sync_checkout(repo)
        pin_a = synced_a["pin"]
        slug = "close-upgrade"
        driver_path = repo / "docs" / "features" / slug / ".driver.json"
        driver_path.parent.mkdir(parents=True, exist_ok=True)

        def write_driver(stage: str, *, accepted: bool = False) -> None:
            driver_path.write_text(
                json.dumps(
                    {
                        "slug": slug,
                        "assignment": {
                            "stage": stage,
                            "dispatch_id": "ctx_worker_1",
                            "terminal": "term-ag-worker",
                            "tool": "antigravity",
                            "accepted": accepted,
                        },
                    }
                ),
                encoding="utf-8",
            )

        # 1) Refusal / non-candidate protection (P1 & P2-A): while an `implement`
        #    worker holds Pin A and Pin B is staged, `./adlc merge` (for `slug` or
        #    a foreign slug) must not switch `.adlc/local/` or `active_pin`.
        write_driver("implement", accepted=False)
        fake_orca = _FakeOrca()
        monkeypatch.setattr(install, "_optional_orca_client", lambda: fake_orca)
        install.acquire_lease(
            repo,
            slug=slug,
            assigned_terminal="term-ag-worker",
            assigned_tool="antigravity",
            orca=fake_orca,
        )
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"

        boot_fixtures._write_source_lock(repo, tree_b)
        pin_b_digest = hashlib.sha256((repo / ".adlc/lock").read_bytes()).hexdigest()

        staged = install.sync_checkout(repo, orca=fake_orca)
        assert staged["status"] == "staged"
        pin_b = staged["staged_pin"]
        assert pin_b != pin_a

        for target_slug in ("foreign-slug", slug):
            with runtime.command(repo, arguments=["merge", target_slug]):
                assert control.main(["merge", target_slug], root=repo) == 1
            during_impl = install.read_local_state(repo)
            assert during_impl["active_pin"] == pin_a
            assert during_impl["staged_pin"] == pin_b
            assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"

        with pytest.raises(state.StateError):
            install.activate_merged_lock_pin(repo, slug=slug)
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"

        # Same-input control: once `implement` is accepted and idle (`agentWait: None`),
        # the identical non-candidate `merge` command activates Pin B.
        write_driver("implement", accepted=True)
        ag_observation["agentWait"] = None
        with runtime.command(repo, arguments=["merge", "foreign-slug"]):
            assert control.main(["merge", "foreign-slug"], root=repo) == 1
        assert install.read_local_state(repo)["active_pin"] == pin_b
        assert not install.read_local_state(repo).get("staged_pin")
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-B"

        # Reset checkout back to Pin A under an unaccepted `close` lease for step 2.
        ag_observation.clear()
        boot_fixtures._write_source_lock(repo, tree_a)
        install.write_local_state(repo, {})
        assert install.sync_checkout(repo, orca=fake_orca)["pin"] == pin_a
        write_driver("close", accepted=False)
        install.acquire_lease(
            repo,
            slug=slug,
            assigned_terminal="term-ag-worker",
            assigned_tool="antigravity",
            orca=fake_orca,
        )
        boot_fixtures._write_source_lock(repo, tree_b)
        assert install.sync_checkout(repo, orca=fake_orca)["status"] == "staged"
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"
        before_sha = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        # Commit Pin B's `.adlc/lock` into a real merge commit (`candidate_sha`)
        # so its `.adlc/lock` differs from `before_sha` just like `_merge_target`.
        subprocess.run(["git", "-C", str(repo), "add", ".adlc/lock"], check=True)
        pin_b_tree = subprocess.run(
            ["git", "-C", str(repo), "write-tree"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        target_sha = subprocess.run(
            ["git", "-C", str(repo), "commit-tree", pin_b_tree, "-m", "target pin-B"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        ws_stub = Workspace(root=repo, slug=slug, path=repo, state={})
        candidate_sha = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "commit-tree",
                pin_b_tree,
                "-p",
                before_sha,
                "-p",
                target_sha,
                "-m",
                "Merge main into the feature: the merge candidate",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        subprocess.run(
            ["git", "-C", str(repo), "update-ref", "HEAD", candidate_sha],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(repo), "reset", "--quiet", "HEAD"],
            check=True,
        )
        # F6: interruption immediately after Git merges the new pin (an outer
        # delivery invocation exists, but `_record_candidate` has not run yet)
        # still detects the built candidate while blocking foreign slugs.
        merge_operation._invocation(ws_stub, "", "prepare")
        assert merge_operation.has_built_candidate(repo, slug) is True
        assert merge_operation.has_built_candidate(repo, "foreign-slug") is False

        # Entering `merge` on Pin A without `--use-lock-pin` raises
        # `RuntimeChanged(use_lock_pin=True)` before loading a Pin B `.adlc/config.yml`,
        # even when no `candidate` marker was written yet.
        config_path = repo / ".adlc" / "config.yml"
        original_config = (
            config_path.read_text(encoding="utf-8") if config_path.is_file() else None
        )
        config_path.write_text("version: 1\nfuture_pin_b_key: true\n", encoding="utf-8")
        with runtime.command(repo, arguments=["merge", slug]):
            with pytest.raises(runtime.RuntimeChanged) as reenter_exc:
                control.main(["merge", slug], root=repo)
        assert reenter_exc.value.use_lock_pin is True

        # Legacy 0.2.38/0.2.39 record control: a saved `proofs` target entry (with
        # no `candidate` key) also reports `has_built_candidate == True`.
        legacy_slug = "legacy-upgrade"
        legacy_ws = Workspace(root=repo, slug=legacy_slug, path=repo, state={})
        start_legacy = {
            "version": 1,
            "slug": legacy_slug,
            "event": "start",
            "proposal": None,
            "answer": "pending",
            "answered": "",
            "reason": "",
            "summary": "",
            "full_run": False,
            "proofs": [],
            "intent": None,
            "invocation": None,
        }
        h_legacy = merge_operation._write_record(legacy_ws, "", start_legacy)
        intent_legacy = {
            "kind": "target",
            "parent": before_sha,
            "target": target_sha,
            "tree": pin_b_tree,
        }
        h_legacy = merge_operation._write_record(
            legacy_ws, h_legacy, {**start_legacy, "event": "intent", "intent": intent_legacy}
        )
        merge_operation._write_record(
            legacy_ws,
            h_legacy,
            {
                **start_legacy,
                "event": "seal",
                "intent": None,
                "proofs": [{**intent_legacy, "commit": candidate_sha}],
            },
        )
        # Foreign lease still blocks `legacy_slug` while `slug`'s lease is active.
        assert merge_operation.has_built_candidate(repo, legacy_slug) is False
        saved_local = install.read_local_state(repo)
        install.write_local_state(repo, {**saved_local, "slug": legacy_slug})
        assert merge_operation.has_built_candidate(repo, legacy_slug) is True
        install.write_local_state(repo, saved_local)

        # Also verify explicit `_record_candidate` marker works as expected.
        merge_operation._record_candidate(ws_stub, candidate_sha)
        assert merge_operation.has_built_candidate(repo, slug) is True
        if original_config is None:
            config_path.unlink()
        else:
            config_path.write_text(original_config, encoding="utf-8")

        # 3) Real two-process `runtime.lock` proof through `control.main` and
        #    `merge._prepare_in_candidate`:
        child_code = (
            "import sys\n"
            "from pathlib import Path\n"
            "from adlc import control, install, merge, runtime\n"
            "root = Path(sys.argv[1])\n"
            "digest = sys.argv[2]\n"
            "slug = sys.argv[3]\n"
            "expected_pin = sys.argv[4]\n"
            "argv = ['merge', slug, '--json', '--attempt-counted']\n"
            "with runtime.command(root, lock_digest=digest, arguments=argv):\n"
            "    rc = control.main(argv, root=root)\n"
            "if install.read_local_state(root).get('active_pin') != expected_pin:\n"
            "    raise SystemExit(rc or 1)\n"
            "prepared = merge.Prepared(\n"
            "    source_ref=slug,\n"
            "    source='a' * 40,\n"
            "    target_ref='main',\n"
            "    target='b' * 40,\n"
            "    remaining=('merge',),\n"
            "    verification='passed',\n"
            ")\n"
            "sys.stdout.write(prepared.as_json() + '\\n')\n"
        )
        child_env = {**os.environ, **env, "PYTHONPATH": str(SRC_ROOT)}

        # Refusal: while an outer `merge` holds `LOCK_SH` without `_prepare_in_candidate`,
        # the child's `control.main` cannot acquire `LOCK_EX` and Pin A stays active.
        with runtime.command(repo, arguments=["merge", slug]):
            blocked = subprocess.run(
                [sys.executable, "-c", child_code, str(repo), pin_b_digest, slug, pin_b],
                capture_output=True,
                text=True,
                env=child_env,
                check=False,
            )
        assert blocked.returncode != 0
        assert install.read_local_state(repo)["active_pin"] == pin_a
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-A"

        # Control: `merge._prepare_in_candidate` suspends the outer `LOCK_SH`,
        # allowing the child's `control.main` branch to activate Pin B.
        def run_child_holder(
            _command: list[str],
            *,
            cwd: Path,
            stdout: Any,
            stderr: Any,
            text: bool,
        ) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, "-c", child_code, str(cwd), pin_b_digest, slug, pin_b],
                cwd=cwd,
                stdout=stdout,
                stderr=stderr,
                text=text,
                env=child_env,
                check=False,
            )

        monkeypatch.setattr(heavy_run, "run_holder", run_child_holder)
        with runtime.command(repo, arguments=["merge", slug]):
            prepared = merge_operation._prepare_in_candidate(repo, slug, before_sha, "")
        assert prepared.eligible is True

        after_merge = install.read_local_state(repo)
        assert after_merge["active_pin"] == pin_b
        assert not after_merge.get("staged_pin")
        assert after_merge["assigned_terminal"] == "term-ag-worker"
        assert _run_adlc(repo, env, "status")["marker"] == "marker: pin-B"
