"""The two Claude Code boundaries a lifecycle record can be written past.

Claude Code has two of them and they are independent. A file tool — `Edit`,
`Write`, `MultiEdit` — writes `adlc.yml` straight past `./adlc`, so the
write is never validated and the timeline beside it goes stale. A shell command
reaches the same file without passing the file-tool matcher at all, so no
matcher can see it.

`hook pre-tool-use` stops the first before it lands. `hook stop` catches what
got past it, by checking the records the ending session wrote last. Neither replaces
the other: a stop check cannot prevent the direct write, and a file matcher
cannot inspect an arbitrary shell command.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from _repo import PACKAGE_ROOT, SRC_ROOT
from adlc import control, install, state

SESSION_ID = "12345678-1234-1234-1234-123456789abc"

#: The import path for the `adlc` package.
SCRIPTS = SRC_ROOT


# --- the direct-write boundary ---------------------------------------------------


def _payload(tool: str, path: str) -> dict[str, Any]:
    return {"tool_name": tool, "tool_input": {"file_path": path}}


def test_every_file_tool_is_denied_on_every_protected_file() -> None:
    refused = {
        (tool, directory, name): control.hook_pre_tool_use(
            _payload(tool, f"{directory}/{name}"), PACKAGE_ROOT
        )
        for tool in sorted(control.DIRECT_WRITE_TOOLS)
        for name in sorted(control.PROTECTED_NAMES)
        for directory in ("docs/features/demo", "docs/features/archive/demo")
    }
    assert refused
    assert all(code == 2 for code, _message in refused.values()), refused


def test_the_same_file_is_recognised_however_it_is_spelled() -> None:
    """A matcher that compared the text would miss two of these three
    spellings, and all of them reach the same file."""
    spellings = {
        "a relative path": "docs/features/demo/adlc.yml",
        "an absolute path": str(PACKAGE_ROOT / "docs/features/demo/adlc.yml"),
        "a traversal": "docs/features/demo/../demo/adlc.yml",
        "a dotted prefix": "./docs/features/demo/adlc.yml",
    }
    denied = {
        case: control.hook_pre_tool_use(_payload("Write", given), PACKAGE_ROOT)[0]
        for case, given in spellings.items()
    }
    assert denied == dict.fromkeys(spellings, 2)


# --- the shell-bypass boundary ---------------------------------------------------


def _workspace(
    root: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> Path:
    clone_repository(git_template, root)
    ws = state.create(root, "demo", "2026-08-27T12:00:00Z")
    ws.state["risk"] = "low"
    ws.state["execution"].append(
        {
            "seq": 1,
            "kind": "run",
            "started": "2026-08-27T12:00:00Z",
            "ended": None,
            "stage": "specification",
            "tool": "claude-code",
        }
    )
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("CLAUDE_CODE_SESSION_ID", SESSION_ID)
        state.save(ws)
    return ws.path


def test_an_invalid_record_keeps_the_agent_working(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> None:
    """A shell command reaches the file without passing the file-tool matcher,
    so this is the boundary that catches it."""
    path = _workspace(tmp_path, git_template, clone_repository)
    assert control.hook_stop({"session_id": SESSION_ID}, tmp_path)[0] == 0
    parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
    parsed["workflow"] = {"reviews": "whenever", "stops": ""}
    path.write_text(yaml.safe_dump(parsed), encoding="utf-8")
    assert control.hook_stop({"session_id": SESSION_ID}, tmp_path)[0] == 2


def test_a_record_that_does_not_parse_blocks_the_stop(
    tmp_path: Path, git_template: Path, clone_repository: Callable[[Path, Path], None]
) -> None:
    path = _workspace(tmp_path, git_template, clone_repository)
    assert control.hook_stop({"session_id": SESSION_ID}, tmp_path)[0] == 0
    for text in (
        "schema: 4\nhistory: ['not a map']\n",
        "schema: 4\nhistory: [unclosed\n",
    ):
        path.write_text(text, encoding="utf-8")
        assert control.hook_stop({"session_id": SESSION_ID}, tmp_path)[0] == 2


# --- the entry point -------------------------------------------------------------


def _hook(
    event: str, payload: str, cwd: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "adlc", "hook", event],
        cwd=cwd,
        input=payload,
        capture_output=True,
        text=True,
        check=False,
        env={
            "ADLC_CHECKOUT_ROOT": str(cwd),
            "PYTHONPATH": str(SCRIPTS),
            "PATH": "/usr/bin:/bin",
        },
    )


def test_the_entry_point_denies_a_direct_write(tmp_path: Path) -> None:
    """The control: the same entry point allows a write to an unprotected
    file, so the exit 2 comes from the protected record, not from the start
    of the command."""
    (tmp_path / ".adlc").mkdir()
    allowed = _hook(
        "pre-tool-use",
        json.dumps(_payload("Write", "docs/features/demo/notes.md")),
        cwd=tmp_path,
    )
    assert allowed.returncode == 0
    result = _hook(
        "pre-tool-use",
        json.dumps(_payload("Write", "docs/features/demo/adlc.yml")),
        cwd=tmp_path,
    )
    assert result.returncode == 2


# --- the registration ------------------------------------------------------------


def _extract_anchored_args(command: str, launcher_token: str) -> list[str]:
    """Parse `if [ -x <launcher> ]; then [exec ]<launcher> <args>; fi` into `<args>`."""
    expected_prefix = f"if [ -x {launcher_token} ]; then "
    assert command.startswith(expected_prefix), command
    assert command.endswith("; fi"), command
    body = command.removeprefix(expected_prefix).removesuffix("; fi").strip()
    if body.startswith("exec "):
        body = body.removeprefix("exec ").strip()
    assert body.startswith(f"{launcher_token} "), command
    tail = body.removeprefix(f"{launcher_token} ").strip()
    # Strip shell telemetry suffix `>/dev/null 2>&1 || true` when present.
    tail = tail.removesuffix(">/dev/null 2>&1 || true").strip()
    return shlex.split(tail)


def test_the_matcher_covers_exactly_the_tools_the_hook_denies() -> None:
    """A tool in one and not the other is a boundary with no guard, or a guard
    with nothing behind it. Verifies checkout-anchored `if [ -x ... ]; then
    exec ...; fi` hooks and `"onFailure": "continue"` on `record-event` only."""
    hooks = install._default_claude_hooks()
    assert set(
        next(
            group
            for group in hooks["PreToolUse"]
            if group.get("matcher") not in (None, "AskUserQuestion")
        )["matcher"].split("|")
    ) == set(control.DIRECT_WRITE_TOOLS)

    launcher_token = '"$CLAUDE_PROJECT_DIR/.adlc/local/bin/adlc"'
    parser = control.build_parser()
    events = set()
    for event_name, groups in hooks.items():
        for group in groups:
            for handler in group["hooks"]:
                cmd = handler["command"]
                arguments = _extract_anchored_args(cmd, launcher_token)
                is_telemetry = arguments[:2] == ["hook", "record-event"]
                if is_telemetry:
                    assert handler.get("onFailure") == "continue", (event_name, handler)
                    assert "; then exec " not in cmd, cmd
                    assert ">/dev/null 2>&1 || true; fi" in cmd, cmd
                else:
                    assert "onFailure" not in handler, (event_name, handler)
                    assert f"; then exec {launcher_token} " in cmd, cmd
                    events.add(parser.parse_args(arguments).event)
    assert {"pre-tool-use", "stop", "operator-question", "operator-answer"} <= events

    coord_hooks = install._default_claude_coordinator_settings()["hooks"]
    for groups in coord_hooks.values():
        for group in groups:
            for handler in group["hooks"]:
                cmd = handler["command"]
                assert f"; then exec {launcher_token} " in cmd, cmd
                arguments = _extract_anchored_args(cmd, launcher_token)
                assert parser.parse_args(arguments).event.startswith("coordinator-")


def test_an_upgrade_replaces_the_adlc_hooks_and_keeps_the_project_hooks(
    tmp_path: Path,
) -> None:
    """ADLC keep-list item 7 (2026-12-06): the hook check missed the
    quoted launcher of ADLC's own commands, so `--update-hooks` appended a
    second set, and `stop`, `operator-answer`, and the event record ran twice."""
    launcher = '"$CLAUDE_PROJECT_DIR/.adlc/local/bin/adlc"'
    earlier = f'if [ -x {launcher} ]; then exec {launcher} hook stop; fi'
    project = "make format-check"
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(
        json.dumps(
            {
                "model": "opus",
                "hooks": {
                    "Stop": [
                        {"hooks": [{"type": "command", "command": earlier}]},
                        {"hooks": [{"type": "command", "command": project}]},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    install.merge_claude_settings(tmp_path)
    install.merge_claude_settings(tmp_path)
    merged = json.loads(settings.read_text(encoding="utf-8"))
    assert merged["model"] == "opus"
    assert merged["hooks"] == {
        **install._default_claude_hooks(),
        "Stop": [
            {"hooks": [{"type": "command", "command": project}]},
            *install._default_claude_hooks()["Stop"],
        ],
    }


def test_the_registered_commands_run_from_any_directory(tmp_path: Path) -> None:
    """ADLC keep-list item 2: checkout-anchored Claude hooks executed from
    `backend/` and `frontend/` subdirectories exit `2` on protected `adlc.yml`
    and `timeline.md` edits and `0` on unprotected files."""
    hooks = install._default_claude_hooks()
    pre_tool_cmd = next(
        group["hooks"][0]["command"]
        for group in hooks["PreToolUse"]
        if group.get("matcher") not in (None, "AskUserQuestion")
    )
    stop_cmd = hooks["Stop"][0]["hooks"][0]["command"]

    # Materialize a local `.adlc/local/bin/adlc` wrapper in a clean checkout dir
    # containing `backend/` and `frontend/` subdirectories.
    checkout = tmp_path / "checkout"
    (checkout / ".adlc" / "local" / "bin").mkdir(parents=True)
    (checkout / "backend").mkdir()
    (checkout / "frontend").mkdir()
    local_bin = checkout / ".adlc" / "local" / "bin" / "adlc"
    local_bin.write_text(
        "#!/bin/sh\n"
        f"export ADLC_CHECKOUT_ROOT={shlex.quote(str(checkout))}\n"
        f"export PYTHONPATH={shlex.quote(str(SCRIPTS))}\n"
        f'exec {shlex.quote(sys.executable)} -m adlc "$@"\n',
        encoding="utf-8",
    )
    local_bin.chmod(0o755)
    hook_env = {"CLAUDE_PROJECT_DIR": str(checkout), "PATH": "/usr/bin:/bin"}

    for subdir in (checkout / "backend", checkout / "frontend"):
        for protected in (
            "docs/features/demo/adlc.yml",
            "docs/features/demo/timeline.md",
        ):
            denied = subprocess.run(
                ["/bin/sh", "-c", pre_tool_cmd],
                cwd=subdir,
                input=json.dumps(_payload("Write", str(checkout / protected))),
                capture_output=True,
                text=True,
                check=False,
                env=hook_env,
            )
            assert denied.returncode == 2, (subdir, protected, denied.stderr)

        allowed = subprocess.run(
            ["/bin/sh", "-c", pre_tool_cmd],
            cwd=subdir,
            input=json.dumps(
                _payload("Write", str(checkout / "docs/features/demo/notes.md"))
            ),
            capture_output=True,
            text=True,
            check=False,
            env=hook_env,
        )
        assert allowed.returncode == 0, (subdir, allowed.stderr)

        stop_ok = subprocess.run(
            ["/bin/sh", "-c", stop_cmd],
            cwd=subdir,
            input=json.dumps({"stop_hook_active": True}),
            capture_output=True,
            text=True,
            check=False,
            env=hook_env,
        )
        assert stop_ok.returncode == 0, (subdir, stop_ok.stderr)


def test_codex_hook_argv_anchors_subdirectories_and_quotes_special_paths(
    tmp_path: Path,
) -> None:
    """ADLC keep-list item 2: `codex_hook_argv` rewrites portable `./adlc`
    commands to checkout-anchored `if [ -x <quoted> ]; then exec ...; fi`,
    quotes spaces and shell metacharacters safely, and blocks protected writes
    with exit `2` from `backend/` and `frontend/` while allowing unprotected
    writes with exit `0`."""
    import tomllib

    from adlc import coordination

    # Checkout path intentionally includes spaces and shell metacharacters.
    checkout = tmp_path / "repo with spaces & $pecial"
    (checkout / ".adlc" / "local" / "bin").mkdir(parents=True)
    (checkout / ".codex").mkdir(parents=True)
    (checkout / "backend").mkdir()
    (checkout / "frontend").mkdir()
    local_bin = checkout / ".adlc" / "local" / "bin" / "adlc"
    local_bin.write_text(
        "#!/bin/sh\n"
        f"export ADLC_CHECKOUT_ROOT={shlex.quote(str(checkout))}\n"
        f"export PYTHONPATH={shlex.quote(str(SCRIPTS))}\n"
        f'exec {shlex.quote(sys.executable)} -m adlc "$@"\n',
        encoding="utf-8",
    )
    local_bin.chmod(0o755)

    hooks_json = checkout / ".codex" / "adlc-worker.hooks.json"
    hooks_json.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Edit|Write|MultiEdit",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "./adlc hook pre-tool-use",
                                }
                            ],
                        },
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "./adlc hook record-event --tool codex >/dev/null 2>&1 || true",
                                }
                            ]
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    argv = coordination.codex_hook_argv(
        checkout, ("codex",), hooks_file=".codex/adlc-worker.hooks.json"
    )
    hooks_arg = next(arg for arg in argv if arg.startswith("hooks="))
    parsed = tomllib.loads(hooks_arg)
    pre_groups = parsed["hooks"]["PreToolUse"]
    guard_cmd = pre_groups[0]["hooks"][0]["command"]
    telemetry_cmd = pre_groups[1]["hooks"][0]["command"]

    quoted = shlex.quote(str(local_bin.resolve()))
    assert guard_cmd == f"if [ -x {quoted} ]; then exec {quoted} hook pre-tool-use; fi"
    assert (
        telemetry_cmd
        == f"if [ -x {quoted} ]; then {quoted} hook record-event --tool codex >/dev/null 2>&1 || true; fi"
    )

    for subdir in (checkout / "backend", checkout / "frontend"):
        for protected in (
            "docs/features/demo/adlc.yml",
            "docs/features/demo/timeline.md",
        ):
            denied = subprocess.run(
                ["/bin/sh", "-c", guard_cmd],
                cwd=subdir,
                input=json.dumps(_payload("Write", str(checkout / protected))),
                capture_output=True,
                text=True,
                check=False,
                env={"PATH": "/usr/bin:/bin"},
            )
            assert denied.returncode == 2, (subdir, protected, denied.stderr)

        allowed = subprocess.run(
            ["/bin/sh", "-c", guard_cmd],
            cwd=subdir,
            input=json.dumps(
                _payload("Write", str(checkout / "docs/features/demo/notes.md"))
            ),
            capture_output=True,
            text=True,
            check=False,
            env={"PATH": "/usr/bin:/bin"},
        )
        assert allowed.returncode == 0, (subdir, allowed.stderr)


def test_grok_coordinator_hooks_anchor_subdirectories_and_exit_zero_uninitialized(
    tmp_path: Path,
) -> None:
    """ADLC keep-list item 2 (S3): rendered Grok coordinator frontmatter quotes
    spaces and shell metacharacters in the checkout path, blocks direct
    `orca orchestration check` with exit `2` from `backend/` and `frontend/`,
    allows an ordinary shell command with exit `0`, and exits `0` when
    `.adlc/local/bin/adlc` is absent (uninitialized clone)."""
    from adlc import resources

    checkout = tmp_path / "repo with spaces & $pecial"
    (checkout / ".adlc" / "local" / "bin").mkdir(parents=True)
    (checkout / "backend").mkdir()
    (checkout / "frontend").mkdir()
    local_bin = checkout / ".adlc" / "local" / "bin" / "adlc"
    local_bin.write_text(
        "#!/bin/sh\n"
        f"export ADLC_CHECKOUT_ROOT={shlex.quote(str(checkout))}\n"
        f"export PYTHONPATH={shlex.quote(str(SCRIPTS))}\n"
        f'exec {shlex.quote(sys.executable)} -m adlc "$@"\n',
        encoding="utf-8",
    )
    local_bin.chmod(0o755)

    rendered = resources.render_coordinator("grok", checkout_root=checkout)
    assert rendered.startswith("---\n")
    frontmatter_text = rendered.split("---\n", 2)[1]
    frontmatter = yaml.safe_load(frontmatter_text)
    pre_shell_cmd = frontmatter["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    quoted = shlex.quote(str(local_bin.resolve()))
    assert pre_shell_cmd == (
        f"if [ -x {quoted} ]; then exec {quoted} hook coordinator-pre-shell --tool grok; fi"
    )

    blocked_payload = json.dumps(
        {
            "toolName": "run_terminal_command",
            "toolInput": {"command": "orca orchestration check --terminal term_1"},
        }
    )
    allowed_payload = json.dumps(
        {
            "toolName": "run_terminal_command",
            "toolInput": {"command": "echo ok"},
        }
    )
    for subdir in (checkout / "backend", checkout / "frontend"):
        denied = subprocess.run(
            ["/bin/sh", "-c", pre_shell_cmd],
            cwd=subdir,
            input=blocked_payload,
            capture_output=True,
            text=True,
            check=False,
            env={"PATH": "/usr/bin:/bin"},
        )
        assert denied.returncode == 2, (subdir, denied.stderr)

        allowed = subprocess.run(
            ["/bin/sh", "-c", pre_shell_cmd],
            cwd=subdir,
            input=allowed_payload,
            capture_output=True,
            text=True,
            check=False,
            env={"PATH": "/usr/bin:/bin"},
        )
        assert allowed.returncode == 0, (subdir, allowed.stderr)

    # Control: uninitialized checkout without `.adlc/local/bin/adlc` exits 0.
    local_bin.unlink()
    uninitialized = subprocess.run(
        ["/bin/sh", "-c", pre_shell_cmd],
        cwd=checkout / "backend",
        input=blocked_payload,
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin"},
    )
    assert uninitialized.returncode == 0, uninitialized.stderr
