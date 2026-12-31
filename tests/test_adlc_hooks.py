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
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from _lifecycle_double import LEAD_PROCESS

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
    exec ...; fi` hooks."""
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
    for groups in hooks.values():
        for group in groups:
            for handler in group["hooks"]:
                cmd = handler["command"]
                arguments = _extract_anchored_args(cmd, launcher_token)
                assert f"; then exec {launcher_token} " in cmd, cmd
                events.add(parser.parse_args(arguments).event)
    assert {"pre-tool-use", "stop", "operator-question", "operator-answer"} <= events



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


def test_an_upgrade_removes_the_retired_hooks_and_files(tmp_path: Path) -> None:
    """Keep-list 5 and 7 (AD-738): releases up to 0.2.55 registered a hook that
    this release does not have, so each session event would run a failing
    command. The upgrade keeps the project's own hook in the same event, and
    removes no file through a symbolic link."""
    launcher = '"$CLAUDE_PROJECT_DIR/.adlc/local/bin/adlc"'
    retired = {
        "type": "command",
        "command": f"if [ -x {launcher} ]; then exec {launcher} hook record-event; fi",
    }
    own = {"type": "command", "command": "make notify"}
    settings = tmp_path / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionEnd": [{"hooks": [retired]}],
                    "Notification": [{"hooks": [retired, own]}],
                }
            }
        ),
        encoding="utf-8",
    )
    outside = tmp_path / "outside.md"
    outside.write_text("the project's file\n", encoding="utf-8")
    files = [tmp_path / name for name in install.RETIRED_FILES]
    for path in files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")
    files[0].unlink()
    files[0].symlink_to(outside)
    before = settings.read_bytes()
    with pytest.raises(state.StateError):
        install._materialize_self_share(tmp_path)
    assert files[0].is_symlink() and all(path.is_file() for path in files)
    assert outside.read_text(encoding="utf-8") == "the project's file\n"
    assert settings.read_bytes() == before

    files[0].unlink()
    files[0].write_text("{}\n", encoding="utf-8")
    install._materialize_self_share(tmp_path)
    assert not any(path.exists() for path in files)
    assert json.loads(settings.read_text(encoding="utf-8"))["hooks"] == {
        "Notification": [{"hooks": [own]}],
        **install._default_claude_hooks(),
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

    from adlc import lead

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
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    argv = lead.codex_hook_argv(checkout, ("codex",))
    hooks_arg = next(arg for arg in argv if arg.startswith("hooks="))
    parsed = tomllib.loads(hooks_arg)
    pre_groups = parsed["hooks"]["PreToolUse"]
    guard_cmd = pre_groups[0]["hooks"][0]["command"]

    quoted = shlex.quote(str(local_bin.resolve()))
    assert guard_cmd == f"if [ -x {quoted} ]; then exec {quoted} hook pre-tool-use; fi"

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


@pytest.mark.parametrize("bare", [False, True], ids=["envelope", "bare"])
def test_ad594_codex_worker_stop_hook_opens_checked_question_at_turn_end(
    repo: Path, monkeypatch: pytest.MonkeyPatch, bare: bool
) -> None:
    """ADLC item 7 (AD-594, AD-745): the checked text fallback records the wait
    even when the presenter pipes the bare form as in the instruction trial."""
    from adlc import lead, operator_record

    (repo / ".codex").mkdir(exist_ok=True)
    (repo / ".codex" / "adlc-worker.hooks.json").write_text(
        json.dumps(install._default_codex_worker_hooks()), encoding="utf-8"
    )
    local_bin = repo / ".adlc" / "local" / "bin" / "adlc"
    local_bin.parent.mkdir(parents=True, exist_ok=True)
    local_bin.write_text(
        "#!/bin/sh\n"
        f"export ADLC_CHECKOUT_ROOT={shlex.quote(str(repo))}\n"
        f"export PYTHONPATH={shlex.quote(str(SCRIPTS))}\n"
        f'exec {shlex.quote(sys.executable)} -c {shlex.quote(LEAD_PROCESS)} "$@"\n',
        encoding="utf-8",
    )
    local_bin.chmod(0o755)

    import tomllib

    argv = lead.codex_hook_argv(repo, ("codex",))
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
    if bare:
        question_payload = json.dumps(json.loads(question_payload)["tool_input"])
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
    operator_record.answer(
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": SESSION_ID,
            "prompt": "ADLC",
        },
        repo,
        env,
    )
    assert not operator_record.pending(repo, "demo")


@pytest.mark.parametrize("channel", ["terminal", "orca", "input"])
def test_codex_panel_waits_through_sleep_limit_until_its_reply(
    repo: Path, monkeypatch: pytest.MonkeyPatch, channel: str
) -> None:
    """ADLC items 2 and 7 (AD-745): keep one wait across an interrupted night."""
    from datetime import UTC, datetime, timedelta

    from _lifecycle_double import SLUG, _adlc

    from adlc import operator_record

    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_panel")
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    marks = []
    monkeypatch.setattr(
        operator_record, "_refresh_views", lambda *a, waiting: marks.append(waiting)
    )
    hooks = install._default_codex_worker_hooks()["hooks"]
    now = datetime.now(UTC).replace(microsecond=0)
    monkeypatch.setattr(state, "now", lambda: now.strftime("%Y-%m-%dT%H:%M:%SZ"))

    def hook(event: str, **fields: object) -> int:
        (group,) = hooks[event]
        if "matcher" in group:
            assert re.search(group["matcher"], fields["tool_name"])
        payload = {"hook_event_name": event, "session_id": SESSION_ID, **fields}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        return _adlc(repo, *shlex.split(group["hooks"][0]["command"])[1:])

    def submit(call: str, answer: str) -> None:
        item = json.dumps(["request_user_input_async", call, 0], separators=(",", ":"))
        replies = json.dumps(
            [{"questionItemId": item, "question": title, "answer": answer}]
        )
        prompt = f"<send_user_message_question_reply>\n{replies}\n</send_user_message_question_reply>"
        assert hook("UserPromptSubmit", prompt=prompt) == 0

    title = "Draft\n\nMay I use the draft?"
    assert (
        _adlc(
            repo,
            "question",
            "add",
            SLUG,
            title,
            "--class",
            "product",
            "--default",
            "Keep the draft private",
        )
        == 0
    )
    question = {"title": title, "options": ["Use it", "No"]}
    panel = {
        "tool_name": "request_user_input_async",
        "tool_use_id": "call_panel",
        "tool_input": {"questions": [question]},
    }
    before = state.load(repo, SLUG).state
    invalid = {**panel, "tool_input": {"questions": [question, question]}}
    assert hook("PreToolUse", **invalid) == 2
    assert state.load(repo, SLUG).state == before
    assert hook("PreToolUse", **panel) == 0
    assert state.load(repo, SLUG).state["lead"]["checkpoint"]["question_ids"] == ["Q1"]
    assert not operator_record.pending(repo, SLUG)
    shown = state.now()
    assert hook("PostToolUse", **panel, tool_response='{"accepted":true}') == 0
    (entry,) = operator_record.pending(repo, SLUG)
    assert entry["shown"] == shown

    now += timedelta(hours=12)
    assert hook("UserPromptSubmit", prompt="How far along are you?") == 0
    assert hook("UserPromptSubmit", prompt="<task-notification>done") == 0
    assert hook("UserPromptSubmit", prompt="> A different question?\n\nYes") == 0
    assert hook("UserPromptSubmit", prompt="> Draft May I use the draft?\n\n ") == 0
    submit("call_panel", " ")
    (pending,) = operator_record.pending(repo, SLUG)
    assert pending["shown"] == shown
    # In the terminal a separate prompt can dismiss the interactive panel.
    panel["tool_use_id"] = "call_restored"
    assert hook("PreToolUse", **panel) == 0
    assert hook("PostToolUse", **panel, tool_response='{"accepted":true}') == 0
    submit("call_panel", "Use it")
    (restored,) = operator_record.pending(repo, SLUG)
    assert restored["shown"] == shown
    now += timedelta(minutes=20)
    answer = "Use it for the demo only."

    def reply() -> None:
        if channel == "terminal":
            submit("call_restored", answer)
        elif channel == "input":
            assert hook("UserPromptSubmit", prompt=answer) == 0
        else:
            assert (
                hook(
                    "UserPromptSubmit",
                    prompt=f"> Draft May I use the draft?\n\n{answer}",
                )
                == 0
            )

    monkeypatch.setenv("CODEX_THREAD_ID", SESSION_ID)
    replied = state.now()
    reply()
    assert bool(operator_record.pending(repo, SLUG)) == (channel == "input")
    if channel == "input":
        ws = state.load(repo, SLUG)
        assert operator_record.panel_reply(ws, by="default") is None
        with monkeypatch.context() as other:
            other.setenv("ORCA_TERMINAL_HANDLE", "term_other")
            assert operator_record.panel_reply(ws, by="user") is None
    now += timedelta(minutes=1)
    assert (
        _adlc(
            repo,
            "question",
            "answer",
            SLUG,
            "Q1",
            "--by",
            "user",
            "--decision",
            answer,
            "--default-accepted",
            "false",
        )
        == 0
    )
    assert not operator_record.pending(repo, SLUG)
    assert marks == [True, False]
    reply()
    ws = state.load(repo, SLUG)
    assert [
        d["decision"] for d in ws.state["decisions"] if "[Q1]" in d["question"]
    ] == [answer]
    assert operator_record.copy_to(ws) == []
    (wait,) = [r for r in ws.state["execution"] if r["kind"] == "human-wait"]
    assert (wait["started"], wait["ended"]) == (shown, replied)
    local = operator_record.record_path(repo, SLUG).read_text()
    assert title not in local and answer not in local

    if channel == "input":
        now += timedelta(hours=5)
        second = state.now()
        assert (
            _adlc(
                repo, "question", "add", SLUG, "Use a map?",
                "--class", "product", "--default", "No",
            )
            == 0
        )
        question["title"] = "Use a map?"
        panel["tool_use_id"] = "call_map"
        assert hook("PreToolUse", **panel) == 0
        assert hook("PostToolUse", **panel, tool_response='{"accepted":true}') == 0
        now += timedelta(minutes=5)
        submit("call_map", "No")
        assert (
            _adlc(
                repo, "question", "answer", SLUG, "Q2",
                "--by", "user", "--decision", "No", "--default-accepted", "true",
            )
            == 0
        )
        assert [
            (r["started"], r["ended"])
            for r in state.load(repo, SLUG).state["execution"]
            if r["kind"] == "human-wait"
        ] == [(shown, replied), (second, state.now())]


def test_ad595_same_second_answered_question_copies_once(repo: Path) -> None:
    """ADLC keep-list items 2 & 7 (AD-595): a same-second answered question
    (`shown == answered`), including one starting at the exact second an
    earlier wait ended, writes one zero-duration `human-wait` row, marks the
    entry copied, and appends no duplicate on later saves."""
    from _lifecycle_double import SLUG

    from adlc import operator_record

    ws = state.load(repo, SLUG)
    ws.state.setdefault("execution", []).append(
        {
            "seq": state.next_seq(ws.state),
            "kind": "human-wait",
            "started": "2026-11-13T15:00:00Z",
            "ended": "2026-11-13T15:00:05Z",
            "reason": "approval",
        }
    )
    state.save(ws)

    record = operator_record.record_path(repo, SLUG)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "terminal": "term_1",
                        "session": "12345678-1234-1234-1234-123456789abc",
                        "harness": "codex",
                        "reason": "question",
                        "shown": "2026-11-13T15:00:05Z",
                        "answered": "2026-11-13T15:00:05Z",
                        "copied": False,
                    }
                ],
                "checks": {},
            }
        ),
        encoding="utf-8",
    )

    ws = state.load(repo, SLUG)
    assert operator_record.copy_to(ws)
    state.save(ws)
    operator_record.mark_copied(ws)

    saved_entries = json.loads(record.read_text(encoding="utf-8"))["entries"]
    assert saved_entries[0]["copied"] is True

    ws = state.load(repo, SLUG)
    assert operator_record.copy_to(ws) == []
    waits = [
        row
        for row in ws.state["execution"]
        if row.get("kind") == "human-wait"
        and row.get("started") == "2026-11-13T15:00:05Z"
    ]
    assert len(waits) == 1
    assert waits[0]["ended"] == "2026-11-13T15:00:05Z"
