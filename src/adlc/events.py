"""The outcome and warnings of one CLI invocation, and its local diagnostics log."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from contextvars import ContextVar
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from adlc import clock, git_common_dir


@dataclass
class Operation:
    """One CLI invocation. Only codes and local hashes go into the shared log."""

    name: str
    slug: str
    request: str = ""
    stage: str = ""
    revision: str = ""
    outcome: str = ""
    reasons: list[str] = field(default_factory=list)
    warnings: list[dict[str, str]] = field(default_factory=list)

    def append(self, root: Path, status: int) -> None:
        if not self.slug or not (root / ".git").exists():
            return
        try:
            env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_COMMON_DIR")}
            path = git_common_dir(root, env) / "adlc/diagnostics/operations.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            outcome = self.outcome or (
                "refused" if status else "completed_with_warnings" if self.warnings else "completed"
            )

            def digest(*values: str) -> str:
                return hashlib.sha256("\0".join(values).encode()).hexdigest()[:16]

            row = {
                "timestamp": clock.utc_now().isoformat(),
                "version": version("adlc"),
                "feature": digest(self.slug),
                "request": digest(self.request) if self.request else "",
                "attempt": digest(self.slug, self.name, self.stage, self.revision),
                "stage": self.stage,
                "operation": self.name,
                "outcome": outcome,
                "reasons": list(dict.fromkeys(self.reasons)),
            }
            line = (json.dumps(row) + "\n").encode()
            if path.exists() and path.stat().st_size + len(line) > 2 * 1024 * 1024:
                path.replace(path.with_suffix(".jsonl.1"))
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
        except (OSError, subprocess.CalledProcessError, PackageNotFoundError, UnicodeError):
            # Local diagnostics supply no evidence or authority for a command.
            return


operation: ContextVar[Operation | None] = ContextVar("operation", default=None)


def record_reason(requirement: str, *, outcome: str = "") -> None:
    if current := operation.get():
        if requirement:
            current.reasons.append(requirement)
        if outcome:
            current.outcome = outcome


def warn(requirement: str, message: str, next_action: str) -> None:
    record_reason(requirement)
    warning = dict(requirement=requirement, message=message, next_action=next_action)
    if current := operation.get():
        if warning in current.warnings:
            return
        current.warnings.append(warning)
        if current.name.split()[0] in ("critic", "delegate", "lead", "child"):
            return
    print(f"adlc: warning [{requirement}]: {message} {next_action}", file=sys.stderr)


def json_result(result: dict[str, Any]) -> str:
    current = operation.get()
    return json.dumps({**result, "warnings": current.warnings if current else []}, indent=2)
