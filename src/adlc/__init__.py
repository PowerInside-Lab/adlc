"""The ADLC package, which the root `./adlc` launcher runs.

A source comment states its rule, not the record the rule came from.
A comment in `src/adlc/` or an ADLC test module explains the invariant, the failure, or the bound it protects in its own words.
It does not stand a decision or finding code — `D12`, `F28`, `S3`, `V4` — in place of that reason: a reader who meets one cannot judge the rule without leaving the code, and the record they would find can later be superseded while the comment still points at it.
A comment may quote a finding heading or identify useful history when it also explains the local reason.
Review the meaning: matching a record code cannot establish whether it replaces that reason.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: Environment variable set by checkout-anchored launchers to identify the
#: repository checkout regardless of where the installed ADLC package lives.
CHECKOUT_ROOT_VARIABLE = "ADLC_CHECKOUT_ROOT"


def resolve_repo_root(start: Path | None = None, *, require_adlc: bool = True) -> Path:
    """Resolve the active Git checkout root without package-relative hops.

    Installed environments sit outside the repository under the user state
    directory, so counting parent directories from `__file__` points at the
    cache instead of the checkout. `ADLC_CHECKOUT_ROOT` takes precedence when
    set; otherwise Git locates the enclosing working tree. Checkouts without a
    `.adlc/` directory are refused unless `require_adlc=False` (used by `init`).
    """
    configured = os.environ.get(CHECKOUT_ROOT_VARIABLE, "").strip()
    if configured:
        root = Path(configured).resolve()
    else:
        cwd = (start or Path.cwd()).resolve()
        root = None
        if not os.environ.get("GIT_DIR") and not os.environ.get("GIT_WORK_TREE"):
            for candidate in (cwd, *cwd.parents):
                if (candidate / ".git").exists():
                    root = candidate
                    break
        if root is None:
            import subprocess

            try:
                result = subprocess.run(
                    ["git", "rev-parse", "--show-toplevel"],
                    cwd=cwd,
                    capture_output=True,
                    text=True,
                    check=False,
                )
            except OSError as error:
                raise RuntimeError(
                    f"cannot locate git checkout above {cwd}: {error}"
                ) from None
            if result.returncode != 0 or not result.stdout.strip():
                raise RuntimeError(f"not inside a git checkout: {cwd}")
            root = Path(result.stdout.strip()).resolve()
    if require_adlc and not (root / ".adlc").is_dir():
        raise RuntimeError(
            f"checkout {root} is not initialized for ADLC (missing .adlc/); "
            "run `adlc init` first"
        )
    return root


#: The one shape of a harness session or thread id, a UUID. A session id
#: names a file in the hook-event directory, so nothing else may reach a path.
SESSION_ID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def git_common_dir(root: Path, environ: Mapping[str, str]) -> Path:
    """The Git common directory of the checkout at `root`, as Git prints it.

    An ordinary clone (`.git` is a directory) and a linked worktree (`.git` is
    a file naming a directory that holds `commondir`) are read from the file
    system, so a hook start spends no Git process: that process cost more than
    the rest of a recorded line. `GIT_DIR` or `GIT_COMMON_DIR` in `environ`
    redirects Git to another repository, and any other layout is not one this
    function can read, so Git answers those. Git prints the resolved path, so
    this resolves symbolic links too. Raises what a failed Git start raises.
    """
    if not (environ.get("GIT_DIR") or environ.get("GIT_COMMON_DIR")):
        git = root / ".git"
        if git.is_file():
            first = git.read_text(errors="replace").partition("\n")[0]
            if first.startswith("gitdir:"):
                git = root / first[len("gitdir:") :].strip()
        if git.is_dir():
            commondir = git / "commondir"
            if commondir.is_file():
                return (git / commondir.read_text().strip()).resolve()
            return git.resolve()
    import subprocess

    return Path(
        subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "rev-parse",
                "--path-format=absolute",
                "--git-common-dir",
            ],
            env=dict(environ),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )


#: The variable each harness sets to its own session id in every command it
#: starts. A harness not named here has no verified source, so its worker
#: reports no session, a restart starts a new author worker instead of resuming
#: one, and `adlc_pytest_plugin` cannot tell its pytest start from an
#: operator's.
SESSION_VARIABLES: dict[str, str] = {
    "claude-code": "CLAUDE_CODE_SESSION_ID",
    "codex": "CODEX_THREAD_ID",
}
#: Holds the feature slug in the environment of every pytest process a recording
#: run starts, and of every process those start. A hand-started pytest process
#: with `--case-request` writes no record, so the request option alone cannot
#: tell the two apart. The recorder sets it and `adlc_pytest_plugin` reads it.
RECORDED_RUN_VARIABLE = "ADLC_RECORDED_RUN"


#: The file tools that can write a lifecycle record straight past the control
#: plane. A write through one of them skips validation and leaves the timeline
#: stale, which the next check reports as a defect somebody then repairs by hand.
DIRECT_WRITE_TOOLS: frozenset[str] = frozenset({"Edit", "Write", "MultiEdit"})

#: The two generated-or-validated files of a workspace. Everything else in
#: an active or archived feature workspace is prose an agent writes directly.
PROTECTED_NAMES: frozenset[str] = frozenset({"adlc.yml", "timeline.md"})

#: What the deny message says. It names the command that does the write, so the
#: agent's next act is the right one rather than a second attempt.
DENY_MESSAGE = (
    "This file is written by `./adlc`. Use `./adlc` — `begin`, `finish`, "
    "`resolve-pass`, `decide`, `phase`, `wait`, `question`, `amend` — "
    "which validates the record, writes it once, and regenerates the timeline "
    "together. `./adlc validate` checks the result."
)


def hook_pre_tool_use(payload: dict[str, Any], root: Path) -> tuple[int, str]:
    """Deny a direct write to a lifecycle record. Returns `(exit code, message)`.

    Exit 2 is how a Claude Code hook denies a tool call, and the message reaches
    the agent. Anything this hook cannot understand also denies, because a hook
    that fails open protects nothing: the write it could not classify is exactly
    the one worth stopping.

    It lives in the package root so `python -m adlc hook pre-tool-use` decides
    before `adlc.control` loads, which costs several times this decision.
    """
    tool = payload.get("tool_name")
    if not isinstance(tool, str):
        return 2, "adlc hook: the payload states no tool_name."
    if tool not in DIRECT_WRITE_TOOLS:
        return 0, ""
    given = (payload.get("tool_input") or {}).get("file_path")
    if not isinstance(given, str) or not given:
        return 2, f"adlc hook: {tool} states no file_path."
    if _is_protected(given, root):
        return 2, DENY_MESSAGE
    return 0, ""


def _is_protected(given: str, root: Path) -> bool:
    """Whether a path names a lifecycle record, however it was written.

    The path is resolved before it is compared: `..` and a relative path both
    reach the same file as the absolute one, and a matcher that compared the
    text would miss two of the three spellings. Only a protected name loads the
    project configuration that locates the workspaces.
    """
    candidate = Path(given)
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    if resolved.name not in PROTECTED_NAMES:
        return False
    from adlc import workspace

    features = (root / workspace.features_dir(root)).resolve()
    archive = (root / workspace.archive_dir(root)).resolve()
    return resolved.parent.parent in (features, archive)
