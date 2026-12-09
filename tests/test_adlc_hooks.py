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

import io
import json
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

import adlc
from _repo import SRC_ROOT
from adlc import __main__ as adlc_main
from adlc import control, install, state

SESSION_ID = "12345678-1234-1234-1234-123456789abc"

#: The import path for the `adlc` package.
SCRIPTS = SRC_ROOT


@pytest.mark.parametrize("tool", ["codex", "claude-code"])
def test_doctor_discards_authentication_secrets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tool: str
) -> None:
    """ADLC item 4: authentication diagnostics must not enter saved setup evidence."""
    from adlc import doctor

    canary = "diagnostic-secret-canary"
    monkeypatch.setattr(doctor.shutil, "which", lambda command: command)
    output = (
        json.dumps({"loggedIn": True, "credential": canary})
        if tool == "claude-code"
        else ""
    )
    stderr = f"Logged in using ChatGPT\n{canary}" if tool == "codex" else canary
    monkeypatch.setattr(
        doctor.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, output, stderr),
    )
    result = doctor._harness_status(tool, tool, tmp_path)
    assert result["signed_in"] is True
    assert canary not in json.dumps(result)
    # The same successful statuses with no secret remain usable observations.
    output = json.dumps({"loggedIn": True}) if tool == "claude-code" else ""
    stderr = "Logged in using ChatGPT" if tool == "codex" else ""
    assert doctor._harness_status(tool, tool, tmp_path)["signed_in"] is True


# --- the direct-write boundary ---------------------------------------------------


def _payload(tool: str, path: str) -> dict[str, Any]:
    return {"tool_name": tool, "tool_input": {"file_path": path}}


def _decision(
    monkeypatch: pytest.MonkeyPatch, root: Path, stdin: bytes
) -> tuple[int, str]:
    """The exit code and standard error of `hook pre-tool-use` through the entry point."""
    monkeypatch.setenv("ADLC_CHECKOUT_ROOT", str(root))
    monkeypatch.setattr(
        sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin), encoding="utf-8")
    )
    stderr = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stderr)
    return adlc_main.main(["hook", "pre-tool-use"]), stderr.getvalue()


def _entry_payload(tool: str, path: str) -> bytes:
    return json.dumps(_payload(tool, path)).encode()


_PROTECTED_PATHS = [
    f"{directory}/{name}"
    for directory in ("docs/features/demo", "docs/features/archive/demo")
    for name in ("adlc.yml", "timeline.md")
]
_SPELLINGS = [
    lambda root, path: path,
    lambda root, path: str(root / path),
    lambda root, path: path.replace("/demo/", "/demo/../demo/"),
]


@pytest.mark.parametrize("tool", sorted(adlc.DIRECT_WRITE_TOOLS))
@pytest.mark.parametrize("path", _PROTECTED_PATHS)
@pytest.mark.parametrize("spell", _SPELLINGS)
def test_the_entry_point_refuses_each_direct_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, path: str, spell: Any
) -> None:
    """A file tool that writes a lifecycle record skips the validated writer
    and leaves the timeline stale, whichever way the path is spelled. The
    control is the same tool and spelling on a file of the same workspace that
    is no record."""
    (tmp_path / ".adlc").mkdir()
    sibling = path.rsplit("/", 1)[0] + "/notes.md"
    allowed, _ = _decision(
        monkeypatch, tmp_path, _entry_payload(tool, spell(tmp_path, sibling))
    )
    refused, _ = _decision(
        monkeypatch, tmp_path, _entry_payload(tool, spell(tmp_path, path))
    )
    assert (allowed, refused) == (0, 2)


def test_the_entry_point_refuses_a_link_to_a_lifecycle_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".adlc").mkdir()
    (tmp_path / "docs/features/demo").mkdir(parents=True)
    (tmp_path / "link.md").symlink_to(tmp_path / "docs/features/demo/adlc.yml")
    (tmp_path / "other.md").symlink_to(tmp_path / "docs/features/demo/notes.md")
    refused, _ = _decision(monkeypatch, tmp_path, _entry_payload("Edit", "link.md"))
    allowed, _ = _decision(monkeypatch, tmp_path, _entry_payload("Edit", "other.md"))
    assert (refused, allowed) == (2, 0)


@pytest.mark.parametrize(
    ("stdin", "expected", "valid"),
    [
        (b"not json", 2, _entry_payload("Edit", "notes.md")),
        (b"[]", 2, _entry_payload("Edit", "notes.md")),
        (b"{}", 2, _entry_payload("Edit", "notes.md")),
        (
            json.dumps({"tool_name": "Edit", "tool_input": {}}).encode(),
            2,
            _entry_payload("Edit", "notes.md"),
        ),
        (
            json.dumps({"tool_name": "Edit", "tool_input": "x"}).encode(),
            1,
            _entry_payload("Edit", "notes.md"),
        ),
    ],
)
def test_the_entry_point_refuses_a_payload_it_cannot_classify(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stdin: bytes,
    expected: int,
    valid: bytes,
) -> None:
    """A hook that fails open protects nothing: the write it could not
    classify is the one worth stopping. A `tool_input` that is no object is
    the base commit's internal-error refusal, exit 1, from `control.main`.
    The control is the valid payload of the same tool, which the hook allows."""
    (tmp_path / ".adlc").mkdir()
    allowed, _ = _decision(monkeypatch, tmp_path, valid)
    assert (allowed, _decision(monkeypatch, tmp_path, stdin)[0]) == (0, expected)


@pytest.mark.parametrize(
    "stdin",
    [
        _entry_payload("Edit", "docs/features/demo/notes.md"),
        _entry_payload("Edit", "docs/adlc.yml"),
        json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}).encode(),
    ],
)
def test_the_entry_point_allows_what_is_not_a_lifecycle_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdin: bytes
) -> None:
    """The control of the refusals above: the same entry point exits 0, so
    their exit 2 comes from the protected record and not from the start."""
    (tmp_path / ".adlc").mkdir()
    assert _decision(monkeypatch, tmp_path, stdin)[0] == 0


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
    ) == set(adlc.DIRECT_WRITE_TOOLS)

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
    shared_project = "make lint-check"
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(
        json.dumps(
            {
                "model": "opus",
                "hooks": {
                    "Stop": [
                        {"hooks": [{"type": "command", "command": earlier}]},
                        {
                            "matcher": "Bash",
                            "hooks": [
                                {"type": "command", "command": earlier},
                                {"type": "command", "command": shared_project},
                            ],
                        },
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
            {
                "matcher": "Bash",
                "hooks": [{"type": "command", "command": shared_project}],
            },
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


def test_ad596_help_and_empty_operator_question_keep_affected_unloaded(
    tmp_path: Path,
) -> None:
    """ADLC keep-list item 7 (AD-596): CLI `--help` and the early-rejected
    `hook operator-question` path do not import `adlc.affected`, `adlc.reach`,
    or `adlc.prediction`."""
    (tmp_path / ".adlc").mkdir()
    probe = (
        "import io, json, sys\n"
        "from adlc import __main__ as adlc_main\n"
        "argv = json.loads(sys.argv[1])\n"
        "stdin = sys.argv[2]\n"
        "sys.stdin = io.StringIO(stdin)\n"
        "try:\n"
        "    adlc_main.main(argv)\n"
        "except SystemExit:\n"
        "    pass\n"
        "heavy = [m for m in ('adlc.affected', 'adlc.reach', 'adlc.prediction') if m in sys.modules]\n"
        "assert not heavy, heavy\n"
    )
    env = {
        "ADLC_CHECKOUT_ROOT": str(tmp_path),
        "PYTHONPATH": str(SCRIPTS),
        "PATH": "/usr/bin:/bin",
    }
    for argv, payload in (
        (["--help"], ""),
        (
            ["hook", "operator-question", "--tool", "codex"],
            json.dumps({"tool_name": "request_user_input", "tool_input": {"questions": []}}),
        ),
    ):
        checked = subprocess.run(
            [sys.executable, "-c", probe, json.dumps(argv), payload],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert checked.returncode == 0, (argv, checked.stderr)


def test_ad594_codex_worker_stop_hook_opens_checked_question_at_turn_end(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 7 (AD-594): `.codex/adlc-worker.hooks.json` matches
    `_default_codex_worker_hooks()` (`operator-turn-end --tool codex`, timeout
    120), and a Codex worker turn ending with a checked question opens the
    shown-question record."""
    from adlc import coordination, operator_record

    checked_in = json.loads(
        (SCRIPTS.parent / ".codex" / "adlc-worker.hooks.json").read_text(
            encoding="utf-8"
        )
    )
    assert checked_in == install._default_codex_worker_hooks()

    (repo / ".codex").mkdir(exist_ok=True)
    (repo / ".codex" / "adlc-worker.hooks.json").write_text(
        json.dumps(checked_in), encoding="utf-8"
    )
    local_bin = repo / ".adlc" / "local" / "bin" / "adlc"
    local_bin.parent.mkdir(parents=True, exist_ok=True)
    local_bin.write_text(
        "#!/bin/sh\n"
        f"export ADLC_CHECKOUT_ROOT={shlex.quote(str(repo))}\n"
        f"export PYTHONPATH={shlex.quote(str(SCRIPTS))}\n"
        f'exec {shlex.quote(sys.executable)} -m adlc "$@"\n',
        encoding="utf-8",
    )
    local_bin.chmod(0o755)

    import tomllib

    argv = coordination.codex_hook_argv(
        repo, ("codex",), hooks_file=".codex/adlc-worker.hooks.json"
    )
    parsed = tomllib.loads(next(arg for arg in argv if arg.startswith("hooks=")))
    stop_cmd = parsed["hooks"]["Stop"][0]["hooks"][0]["command"]

    question_text = "Which destination should this trial use?"
    terminal = "term_codex_worker_1"
    monkeypatch.setattr(operator_record, "_retitle", lambda *a, **kw: None)
    env = {
        "ADLC_CHECKOUT_ROOT": str(repo),
        "PYTHONPATH": str(SCRIPTS),
        "ORCA_TERMINAL_HANDLE": terminal,
        "CODEX_THREAD_ID": SESSION_ID,
        "PATH": "/usr/bin:/bin",
    }
    git_checkout = subprocess.run(
        ["git", "-C", str(repo), "checkout", "-qb", "feature/demo"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert git_checkout.returncode == 0, git_checkout.stderr

    question_payload = json.dumps(
        {
            "tool_name": "request_user_input",
            "tool_input": {
                "questions": [
                    {
                        "header": "Destination",
                        "question": question_text,
                        "options": [
                            {
                                "label": "ADLC (Recommended)",
                                "description": "Use the ADLC team.",
                            },
                            {
                                "label": "Explain",
                                "description": "Ask what is unclear.",
                            },
                        ],
                    }
                ]
            },
        }
    )
    check_run = subprocess.run(
        [str(local_bin), "hook", "operator-question", "--tool", "codex"],
        cwd=repo,
        input=question_payload,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert check_run.returncode == 0, check_run.stderr

    stop_payload = json.dumps(
        {
            "hook_event_name": "Stop",
            "session_id": SESSION_ID,
            "last_assistant_message": f"Context.\n\n{question_text}",
        }
    )
    stop_run = subprocess.run(
        ["/bin/sh", "-c", stop_cmd],
        cwd=repo,
        input=stop_payload,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert stop_run.returncode == 0, stop_run.stderr

    saved = json.loads(
        operator_record.record_path(repo, "demo").read_text(encoding="utf-8")
    )
    assert len(saved["entries"]) == 1
    entry = saved["entries"][0]
    assert (entry["harness"], entry["terminal"], entry["session"]) == (
        "codex",
        terminal,
        SESSION_ID,
    )
    assert entry["shown"] and not entry["answered"]
