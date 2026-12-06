"""The ADLC package, which the root `./adlc` launcher runs.

A source comment states its rule, not the record the rule came from.
A comment in `src/adlc/` or an ADLC test module explains the invariant, the failure, or the bound it protects in its own words.
It does not stand a decision or finding code — `D12`, `F28`, `S3`, `V4` — in place of that reason: a reader who meets one cannot judge the rule without leaving the code, and the record they would find can later be superseded while the comment still points at it.
A comment may quote a finding heading or identify useful history when it also explains the local reason.
Review the meaning: matching a record code cannot establish whether it replaces that reason.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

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
