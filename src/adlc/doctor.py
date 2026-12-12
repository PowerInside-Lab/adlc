"""Read setup observations without authentication, provider calls, or local writes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

from adlc import config, install, orca_cli, policy, reach
from adlc.state import StateError


def _harness_status(tool: str, command: str, root: Path) -> dict[str, Any]:
    """Retain status only: authentication output can contain workstation secrets."""
    result: dict[str, Any] = {
        "available": bool(shutil.which(command)),
        "signed_in": None,
    }
    if not result["available"]:
        return result
    # Other installed harnesses expose no verified, noninteractive sign-in probe.
    argv = {
        "codex": ["login", "status"],
        "claude-code": ["auth", "status", "--json"],
    }.get(tool)
    if argv is None:
        return result
    try:
        probe = subprocess.run(
            [command, *argv],
            cwd=root,
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )
        if tool == "claude-code":
            value = json.loads(probe.stdout)
            status = value.get("loggedIn") if isinstance(value, dict) else None
            result["signed_in"] = (
                status if isinstance(status, bool) and probe.returncode == 0 else None
            )
        elif probe.returncode != 0:
            result["signed_in"] = False
        elif any(
            line.startswith(("Logged in using ChatGPT", "Logged in using an API key"))
            for line in (probe.stdout + "\n" + probe.stderr).splitlines()
        ):
            result["signed_in"] = True
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return result


def inspect_setup(root: Path, *, orca: Any = None) -> dict[str, Any]:
    """Separate observed programmatic checks from unverified person actions."""
    report: dict[str, Any] = {
        "completed": [],
        "unresolved": [],
        "warnings": [],
        "harnesses": {},
        "person_actions": [
            "Verify Orca Workspace Directory places worktrees outside the checkout.",
            "Verify Orca Branch Prefix is None and automatic branch renaming is off.",
            "Verify Orca Ask Before Deleting Workspaces is enabled.",
        ],
    }

    def check(name: str, passed: bool, detail: str) -> None:
        report["completed" if passed else "unresolved"].append(
            {"check": name, "detail": detail}
        )

    try:
        if not all(
            (root / ".adlc" / name).is_file() for name in ("config.yml", "test-map.yml")
        ) or config.retired_keys(root):
            raise StateError("current configuration is incomplete or retired")
        project = config.load_config(root)
        config.load_test_map(root)
        check("configuration", True, "Project configuration and test map are readable.")
    except (OSError, ValueError, StateError):
        project = None
        check("configuration", False, "Resolve the project configuration or test map.")

    try:
        lock_bytes = (root / ".adlc" / "lock").read_bytes()
        lock = dict(
            line.split("=", 1)
            for line in lock_bytes.decode().splitlines()
            if line and not line.startswith("#")
        )
        version = lock.get("version", "")
        valid_version = bool(
            re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+.][a-zA-Z0-9.-]+)?", version)
        )
        wrappers_match = all(
            hashlib.sha256((root / path).read_bytes()).hexdigest() == lock.get(key)
            for path, key in (
                ("adlc", "adlc_sha256"),
                (".adlc/bootstrap.py", "bootstrap_sha256"),
            )
        )
        materialized = (
            install.pin_stamp_path(root).read_text().strip()
            == hashlib.sha256(lock_bytes).hexdigest()
        )
        present = (
            install.local_bin_path(root).is_file()
            and os.access(install.local_bin_path(root), os.X_OK)
            and (install.local_share_dir(root) / "SKILL.md").is_file()
        )
        check(
            "installation",
            valid_version and wrappers_match and materialized and present,
            "Lock, wrappers, and materialized runtime agree."
            if valid_version and wrappers_match and materialized and present
            else "Synchronize the pinned runtime and verify its wrappers.",
        )
        if valid_version:
            report["lock_version"] = version
    except (OSError, ValueError):
        check(
            "installation",
            False,
            "Initialize or repair the lock and materialized runtime.",
        )

    try:
        install._validate_install_targets(root)
    except (OSError, ValueError, StateError, TypeError):
        check(
            "repository-settings",
            False,
            "Repair malformed or redirected repository settings.",
        )
    else:
        hooks = install._json_settings(root / ".claude" / "settings.json").get(
            "hooks", {}
        )
        claude = all(
            all(entry in hooks.get(event, []) for entry in entries)
            for event, entries in install._default_claude_hooks().items()
        )
        codex = all(
            install._json_settings(root / ".codex" / filename) == expected
            for filename, expected in (
                ("adlc-worker.hooks.json", install._default_codex_worker_hooks()),
                (
                    "adlc-coordinator.hooks.json",
                    install._default_codex_coordinator_hooks(),
                ),
            )
        )
        coordinator = (
            install._json_settings(root / ".claude" / "adlc-coordinator.settings.json")
            == install._default_claude_coordinator_settings()
        )
        check(
            "hooks",
            claude and codex and coordinator,
            "Managed harness hooks are installed."
            if claude and codex and coordinator
            else "Install the managed harness hooks.",
        )
        codex_path = root / ".codex" / "config.toml"
        settings = tomllib.loads(codex_path.read_text()) if codex_path.exists() else {}
        codex_config = (
            settings.get("include_collaboration_mode_instructions") is False
            and settings.get("features", {}).get("default_mode_request_user_input")
            is False
        )
        check(
            "codex-settings",
            codex_config,
            "Repository Codex settings are configured; a fresh trusted session must prove loading."
            if codex_config
            else "Install repository Codex dialog settings in .codex/config.toml.",
        )
        yaml = install._orca_settings(root)
        scripts = yaml.get("scripts", {})
        actions = all(
            any(
                line.strip() == f'"$ORCA_WORKTREE_PATH/adlc" worktree {name}'
                for line in scripts.get(name, "").splitlines()
            )
            for name in ("setup", "archive")
        )
        check(
            "orca-settings",
            actions and yaml.get("setupAgentStartupPolicy") == "wait-for-setup",
            "Repository setup and archive actions precede agent startup."
            if actions and yaml.get("setupAgentStartupPolicy") == "wait-for-setup"
            else "Install Orca setup/archive actions and wait-for-setup.",
        )

    rule_path = root / ".codex" / "rules" / "adlc.rules"
    report["optional_codex_rule"] = {
        "present": rule_path.is_file(),
        "decision": "unconsented",
    }
    try:
        answer = install.read_codex_rule_decision(root)
        report["optional_codex_rule"]["decision"] = answer.get(
            "decision", "unconsented"
        )
    except StateError:
        report["optional_codex_rule"]["decision"] = "unavailable-storage"
    # A missing or declined optional rule is not a required setup failure.

    try:
        table = policy.load(root)
        statuses = {
            tool: _harness_status(tool, harness.command, root)
            for tool, harness in table.harnesses.items()
        }
        report["harnesses"] = statuses
        signed = {
            tool for tool, status in statuses.items() if status["signed_in"] is True
        }
        covered = False
        fallback = False
        for author in table.build_harness:
            if author not in signed:
                continue
            builds = [
                (complexity, build)
                for complexity in policy.COMPLEXITY_ORDER
                if (build := table.candidate(author, "build", complexity))
            ]
            if builds and project and project.workflow.execution_mode == "lead" and all(
                any(critic in signed and table.harness(critic).headless and table.candidate(critic, "review", complexity)
                    for critic in table.reviewers) for complexity, _ in builds
            ):
                fallback = True
            if builds and all(
                any(
                    critic in signed
                    and (review := table.candidate(critic, "review", complexity))
                    and table.provider_of(critic, review.model)
                    != table.provider_of(author, build.model)
                    for critic in table.reviewers
                )
                for complexity, build in builds
            ):
                covered = True
        if fallback and not covered:
            report["warnings"].append("Lead critics can run in separate sessions. Sign in to a second provider for independent review.")
        check(
            "harness-coverage",
            covered or fallback,
            "A signed-in build harness has independent provider review coverage."
            if covered
            else "Lead can launch a separate critic session." if fallback
            else "Sign in to a build harness and an eligible critic on another provider.",
        )
        coordinator_tool = (project.coordinator.get("tool") if project else None) or (
            table.coordinator[0].tool if table.coordinator else ""
        )
        check(
            "coordinator",
            coordinator_tool in signed,
            "The configured coordinator has a verified sign-in status."
            if coordinator_tool in signed
            else "The configured coordinator sign-in is missing or cannot be checked.",
        )
    except (OSError, ValueError, StateError):
        check(
            "harness-policy",
            False,
            "Resolve the effective model policy before checking harness coverage.",
        )

    try:
        client = orca if orca is not None else orca_cli.Orca(cwd=root, timeout=15)
        observations = client.setup_repository()
        repository = observations.get("repo") or {}
        ref = repository.get("worktreeBaseRef")
        resolved = (
            subprocess.run(
                ["git", "rev-parse", "--verify", f"{ref}^{{commit}}"],
                cwd=root,
                capture_output=True,
                check=False,
            ).returncode
            == 0
            if ref
            else False
        )
        check(
            "orca-repository",
            bool(repository) and resolved,
            "Orca identifies this repository and its base ref resolves."
            if resolved
            else "Register the repository in Orca and select a resolvable base ref.",
        )
        if project is None or not project.linear.team:
            check(
                "linear",
                False,
                "Select the Linear team and destination after reading the connected choices.",
            )
        else:
            teams = (
                client.linear("team", "list", "--workspace", "all").get("teams") or []
            )
            team = next(
                (row for row in teams if row.get("key") == project.linear.team), {}
            )
            space = (team.get("workspace") or {}).get("id")
            if not space:
                check(
                    "linear",
                    False,
                    "The configured Linear team is not available from the connection.",
                )
            else:
                states = (
                    client.linear(
                        "team",
                        "states",
                        "--team",
                        project.linear.team,
                        "--workspace",
                        space,
                    ).get("states")
                    or []
                )
                started = (
                    [
                        row
                        for row in states
                        if row.get("name") == project.linear.started_state
                    ]
                    if project.linear.started_state
                    else [row for row in states if row.get("type") == "started"]
                )
                completed = (
                    [
                        row
                        for row in states
                        if row.get("name") == project.linear.completed_state
                    ]
                    if project.linear.completed_state
                    else [row for row in states if row.get("type") == "completed"]
                )
                destination = True
                if project.linear.project_id:
                    projects = (
                        client.linear("project", "list", "--workspace", space).get(
                            "projects"
                        )
                        or []
                    )
                    destination = any(
                        row.get("id") == project.linear.project_id for row in projects
                    )
                check(
                    "linear",
                    len(started) == 1 and len(completed) == 1 and destination,
                    "Connected Linear team, destination, and workflow states are available."
                    if len(started) == 1 and len(completed) == 1 and destination
                    else "Resolve the configured Linear destination or workflow states.",
                )
    except (
        OSError,
        ValueError,
        StateError,
        orca_cli.OrcaError,
        subprocess.SubprocessError,
        TypeError,
    ):
        check(
            "orca-connection",
            False,
            "Orca repository or Linear observations are unavailable; no connection was changed.",
        )

    try:
        if not reach._read(root).modules:
            raise ValueError("no recorded modules")
        report["completed"].append(
            {
                "check": "reach-map",
                "detail": "A recorded reach map is present; this is not test-pass evidence.",
            }
        )
    except (OSError, ValueError, reach.ReachError):
        report["warnings"].append(
            "Reach data is absent or unreadable; eligible unit tests remain required."
        )
    report["required_passed"] = not report["unresolved"]
    return report
