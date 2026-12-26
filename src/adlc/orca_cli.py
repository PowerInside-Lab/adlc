"""One typed wrapper over the Orca CLI, for every command ADLC runs.

ADLC speaks to Orca through subprocesses of `orca … --json`. Its
commands share one JSON contract — `ok`, `result`, `error`, and a receipt
that a failed start still returns with exit 1 — so one `_call` parses it and
every method returns a small frozen value ADLC can read without touching
JSON again.

Two facts of the contract shape the error handling. A non-zero exit can carry
a full receipt (`state: outcome_unknown`, the Dispatch id, the residual
resources), and that receipt is what recovery reads; it is parsed before the
exit status is interpreted and never discarded. Orca progress lines on stderr
are not command errors; the wrapper preserves every other stderr line.

Every call is an argument list handed to `subprocess.run` without a shell. The
one value that reaches a shell — the text `terminal create --command` types
into a new terminal — is composed by ADLC with `shlex.join` and
arrives here as one argument.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from adlc.state import StateError

#: The variable every Orca terminal exports; a chat session has none.
TERMINAL_HANDLE = "ORCA_TERMINAL_HANDLE"
#: The variable every Orca terminal exports with its worktree's id,
#: `<repo-id>::<checkout path>`.
WORKTREE_ID = "ORCA_WORKTREE_ID"


class OrcaError(Exception):
    """An Orca command that did not succeed, with everything recovery needs."""

    def __init__(
        self,
        command: tuple[str, ...],
        *,
        exit_code: int,
        code: str = "",
        message: str = "",
        stderr: str = "",
        receipt: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        self.command = command
        self.exit_code = exit_code
        self.code = code
        self.message = message
        self.stderr = stderr
        self.receipt = receipt or {}
        # The error's own structured fields, such as the `writeId` and
        # `nextSteps` an unconfirmed Linear write carries. Kept for the caller
        # that acts on them, and never rendered: they can hold a request body.
        self.data = data or {}
        super().__init__(self.describe())

    def describe(self) -> str:
        head = "orca " + " ".join(self.command[:2])
        parts = [f"{head} failed (exit {self.exit_code})"]
        if self.code or self.message:
            parts.append(f"{self.code}: {self.message}".strip(": "))
        for key in ("runId", "taskId", "dispatchId", "failedStage", "lastError"):
            if self.receipt.get(key):
                parts.append(f"{key}={self.receipt[key]}")
        residual = self.receipt.get("residualResources") or []
        if residual:
            parts.append(f"residual resources: {json.dumps(residual)}")
        for line in self.receipt.get("nextCommands") or []:
            parts.append(f"recovery: {line}")
        if self.stderr.strip():
            parts.append(self.stderr.strip())
        return "; ".join(parts)


class BrowserError(Exception):
    """A browser failure with no tool text or credential-bearing context."""

    def __init__(self, operation: str, code: str) -> None:
        self.operation = (
            operation
            if operation
            in {
                "reference",
                "inventory",
                "create",
                "close",
                "authority",
                "bind",
                "release",
            }
            else "reference"
        )
        self.code = (
            code
            if code
            in {
                "invalid-reference",
                "invalid-result",
                "tool-unavailable",
                "forbidden",
                "binding-exists",
                "page-missing",
                "origin-mismatch",
                "not-bound",
                "creation-uncertain",
                "close-uncertain",
            }
            else "invalid-result"
        )
        super().__init__(f"browser {self.operation}: {self.code}")


def browser_page_id(value: Any) -> str:
    """Accept only the canonical page UUID, so tool text cannot become an ID."""
    if isinstance(value, str):
        try:
            if str(uuid.UUID(value)) == value:
                return value
        except ValueError:
            pass
    raise BrowserError("reference", "invalid-reference")


def browser_origin(value: Any) -> str | None:
    """Reduce a live HTTP(S) URL to its origin without retaining its payload."""
    if (
        not isinstance(value, str)
        or any(
            character.isspace() or ord(character) < 32 or ord(character) == 127
            for character in value
        )
        or "\\" in value
    ):
        return None
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if parsed.scheme not in {"http", "https"} or not host or "@" in parsed.netloc:
            return None
        if ":" in host:
            host = f"[{ipaddress.IPv6Address(host).compressed}]"
        elif not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host):
            return None
        port = parsed.port
        suffix = (
            f":{port}"
            if port is not None and port != {"http": 80, "https": 443}[parsed.scheme]
            else ""
        )
        return f"{parsed.scheme}://{host}{suffix}"
    except ValueError:
        return None


@dataclass(frozen=True)
class BrowserPage:
    page_id: str
    origin: str | None


def in_orca_terminal() -> str:
    """The calling terminal's handle, or an empty string outside Orca."""
    return os.environ.get(TERMINAL_HANDLE, "")


def caller_worktree() -> str:
    """The checkout path of the calling terminal's Orca worktree, or an empty
    string when the caller has no Orca worktree identity."""
    _repository, separator, path = os.environ.get(WORKTREE_ID, "").partition("::")
    return path if separator else ""


def new_request_id() -> str:
    """A request identity ADLC persists before a mutation, so a lost
    response can be inspected or replayed instead of repeated."""
    return str(uuid.uuid4())


# --- values ----------------------------------------------------------------------


@dataclass(frozen=True)
class Terminal:
    handle: str
    tab_id: str = ""
    worktree_id: str = ""
    worktree_path: str = ""
    title: str = ""
    agent_identity: str = ""
    # Orca's `ptyId`: "" for a tab that Orca restored without a process.
    pty_id: str = ""


@dataclass(frozen=True)
class Worktree:
    """A created worktree: its `<repo-id>::<path>` id and its checkout path."""

    id: str
    path: str


@dataclass(frozen=True)
class ListedRepo:
    """One `repo list` row: its Orca id, path, display name, and remote identity."""

    id: str
    path: str
    display_name: str = ""
    canonical_key: str = ""
    remote_url: str = ""


@dataclass(frozen=True)
class ListedWorktree:
    """One `worktree list` row: its checkout path, its short branch name, and
    whether Orca marks it as the repository's primary checkout."""

    path: str
    branch: str
    is_main: bool
    id: str = ""
    repo_id: str = ""


# --- the client ------------------------------------------------------------------


class Orca:
    """The Orca CLI, one method per command ADLC runs."""

    def __init__(
        self,
        executable: str | Path | None = None,
        *,
        cwd: Path | None = None,
        environ: Mapping[str, str] | None = None,
        timeout: float | None = None,
        environment: str = "",
    ) -> None:
        found = str(executable) if executable else shutil.which("orca")
        if not found:
            raise StateError(
                "the `orca` command is not on PATH",
                "install the Orca CLI or run ADLC from an Orca terminal",
            )
        self.executable = found
        self.cwd = cwd
        self.environ = dict(environ) if environ is not None else None
        self.timeout = timeout
        self.environment = environment
        self.last_stderr = ""
        self._version_runtime = ""
        self._cli_version: str | None = None

    # -- exact worktree browser pages --

    def _browser_call(self, operation: str, *args: str) -> dict[str, Any]:
        code = ""
        try:
            return self._call(*args)
        except (OrcaError, StateError):
            code = "tool-unavailable"
        # Raise outside the handler: even a suppressed context can hold secrets.
        raise BrowserError(operation, code) from None

    def browser_pages(self, worktree: str) -> tuple[BrowserPage, ...]:
        result = self._browser_call("inventory", "tab", "list", "--worktree", worktree)
        rows = result.get("tabs")
        if not isinstance(rows, list):
            raise BrowserError("inventory", "invalid-result")
        pages: list[BrowserPage] = []
        for row in rows:
            if not isinstance(row, dict):
                raise BrowserError("inventory", "invalid-result")
            try:
                page_id = browser_page_id(row.get("browserPageId"))
            except BrowserError:
                page_id = ""
            if not page_id:
                raise BrowserError("inventory", "invalid-result")
            if any(page.page_id == page_id for page in pages):
                raise BrowserError("inventory", "invalid-result")
            pages.append(BrowserPage(page_id, browser_origin(row.get("url"))))
        return tuple(pages)

    def browser_create(self, worktree: str, origin: str) -> str:
        result = self._browser_call(
            "create", "tab", "create", "--worktree", worktree, "--url", origin + "/"
        )
        try:
            return browser_page_id(result.get("browserPageId"))
        except BrowserError:
            pass
        raise BrowserError("create", "invalid-result") from None

    def browser_close(self, worktree: str, page_id: str) -> None:
        self._browser_call(
            "close", "tab", "close", "--worktree", worktree, "--page", page_id
        )

    # -- accounts --

    def rate_limits(self) -> dict[str, Any]:
        """`rateLimits` of the account report, empty when it has none.

        The report also holds the account's email address and identifiers;
        only this mapping leaves the client.
        """
        limits = self._call("account", "list").get("rateLimits")
        return limits if isinstance(limits, dict) else {}

    # -- terminals --

    def terminal_create(
        self, command_text: str, title: str, *, worktree: str = "active"
    ) -> Terminal:
        """A terminal in `worktree` — an Orca selector such as `path:<dir>`.

        `active` is whatever workspace the Orca window shows, so ADLC
        always names its own checkout instead.
        """
        result = self._call(
            "terminal",
            "create",
            "--worktree",
            worktree,
            "--command",
            command_text,
            "--title",
            title,
        )
        return _terminal(result.get("terminal") or {})

    def terminal_rename(self, handle: str, title: str) -> None:
        """Set the tab title of terminal `handle`."""
        self._call("terminal", "rename", "--terminal", handle, "--title", title)

    def terminal_close(self, handle: str) -> None:
        self._call("terminal", "close", "--terminal", handle)

    def terminal_screen(self, handle: str) -> tuple[str, ...]:
        """The lines the terminal shows now, typed commands included."""
        result = self._call("terminal", "read", "--terminal", handle, "--screen")
        terminal = (
            result.get("terminal") if isinstance(result.get("terminal"), dict) else {}
        )
        return tuple(str(line) for line in terminal.get("tail") or [])

    def terminal_list(self) -> tuple[Terminal, ...]:
        result = self._call("terminal", "list")
        return tuple(_terminal(item) for item in result.get("terminals") or [])

    # -- worktrees --

    def worktree_create(
        self, name: str, *, linear_issue: str = "", base_branch: str = ""
    ) -> Worktree:
        """A new top-level worktree of this repository, shown in the Orca window.

        No `--agent`: Orca's launcher has no model or effort flag, so the
        caller opens the agent it needs with `terminal_create`.
        """
        link = ("--linear-issue", linear_issue) if linear_issue else ()
        base = ("--base-branch", base_branch) if base_branch else ()
        result = self._call(
            "worktree",
            "create",
            "--name",
            name,
            "--no-parent",
            *base,
            *link,
            "--activate",
        )
        data = (
            result.get("worktree") if isinstance(result.get("worktree"), dict) else {}
        )
        if linear_issue:
            self._label_worktree(data, name)
        return Worktree(id=str(data.get("id") or ""), path=str(data.get("path") or ""))

    def _label_worktree(self, row: dict[str, Any], slug: str) -> None:
        """Keep custom names. A label failure cannot undo a creation or link."""
        key = row.get("linkedLinearIssue")
        current = row.get("displayName") or ""
        if not key or not row.get("id") or row.get("isMainWorktree"):
            return
        label = f"{key} · {slug}"
        if current == label or not re.fullmatch(
            rf"(?:[A-Z][A-Z0-9]*-[0-9]+ · )?{re.escape(slug)}", current
        ):
            return
        try:
            self._call("worktree", "set", "--worktree", f"id:{row['id']}", "--display-name", label)
        except OrcaError:
            pass

    def label_linked_worktree(self, root: Path, slug: str) -> None:
        """The issue may already be linked when the feature starts."""
        try:
            result = self._call("worktree", "show", "--worktree", f"path:{root}")
        except OrcaError:
            return
        self._label_worktree(result.get("worktree") or {}, slug)

    def repo_list(self) -> tuple[ListedRepo, ...]:
        """The repositories Orca manages on the selected host."""
        rows = []
        for row in self._call("repo", "list").get("repos") or []:
            if not isinstance(row, dict):
                continue
            repo_id = row.get("id")
            path = row.get("path")
            if not (isinstance(repo_id, str) and repo_id and isinstance(path, str)):
                raise OrcaError(
                    ("repo", "list"),
                    exit_code=0,
                    code="incomplete_identity",
                    message=f"a listed repo lacks an id or path: {json.dumps(row)}",
                )
            remote = (
                row.get("gitRemoteIdentity")
                if isinstance(row.get("gitRemoteIdentity"), dict)
                else {}
            )
            rows.append(
                ListedRepo(
                    id=repo_id,
                    path=path,
                    display_name=str(row.get("displayName") or ""),
                    canonical_key=str(remote.get("canonicalKey") or ""),
                    remote_url=str(remote.get("remoteUrl") or ""),
                )
            )
        return tuple(rows)

    def worktree_list(self, *, repo: str = "") -> tuple[ListedWorktree, ...]:
        """The worktrees Orca manages, as `worktree list` reports them.

        A row without an absolute path, a string branch (which may be empty for
        a detached HEAD or an uninitialized checkout), and a boolean primary
        flag raises: a defaulted field would confirm a checkout Orca never
        named.
        """
        args: tuple[str, ...] = ("worktree", "list")
        if repo:
            args = (*args, "--repo", repo)
        payload = self._call(*args)
        if repo and payload.get("truncated") is True:
            raise OrcaError(
                ("worktree", "list"),
                exit_code=0,
                code="truncated_list",
                message="Orca truncated the worktree list for the repository",
            )
        rows = []
        for row in payload.get("worktrees") or []:
            path = row.get("path") if isinstance(row, dict) else None
            branch = row.get("branch") if isinstance(row, dict) else None
            is_main = row.get("isMainWorktree") if isinstance(row, dict) else None
            if not (
                isinstance(path, str)
                and Path(path).is_absolute()
                and isinstance(branch, str)
                and isinstance(is_main, bool)
            ):
                raise OrcaError(
                    ("worktree", "list"),
                    exit_code=0,
                    code="incomplete_identity",
                    message="a listed worktree lacks an absolute path, a branch, "
                    f"or a boolean isMainWorktree: {json.dumps(row)}",
                )
            row_id = row.get("id")
            repo_id = row.get("repoId")
            rows.append(
                ListedWorktree(
                    path,
                    branch.removeprefix("refs/heads/"),
                    is_main,
                    id=row_id if isinstance(row_id, str) else "",
                    repo_id=repo_id if isinstance(repo_id, str) else "",
                )
            )
        return tuple(rows)

    def worktree_remove(self, worktree: str) -> dict[str, Any]:
        """Remove an explicit worktree once with its archive hook and safe branch deletion."""
        return self._call(
            "worktree",
            "rm",
            "--worktree",
            worktree,
            "--run-hooks",
            "--delete-branch",
        )

    def worktree_set(
        self, *, worktree: str, comment: str, workspace_status: str
    ) -> None:
        """The card comment and board status of `worktree`, an exact Orca
        selector; never `current`, for the reason `worker_start` states."""
        self._call(
            "worktree",
            "set",
            "--worktree",
            worktree,
            "--comment",
            comment,
            "--workspace-status",
            workspace_status,
        )

    # -- the exit of a child process --

    def send_critic_exit(
        self,
        *,
        request_id: str,
        pid: int,
        pid_started: str,
        retry_request: str,
        terminal: str,
    ) -> str:
        """Tell the Lead's terminal that a child exited; the Lead collects the result."""
        payload = {
            "requestId": request_id,
            "criticPid": pid,
            "criticStarted": pid_started,
        }
        args = (
            "orchestration",
            "send",
            "--to",
            terminal,
            "--type",
            "status",
            "--subject",
            "ADLC critic process exited",
            "--body",
            "Inspect the saved child process and collect its result; this notice grants no answer or approval.",
            "--payload",
            json.dumps(payload),
            *_retry(retry_request),
        )
        message = self._call(*args).get("message")
        found = str(message.get("id") or "") if isinstance(message, dict) else ""
        if not found:
            raise OrcaError(args, exit_code=0, code="unconfirmed")
        return found

    # -- linear --

    def setup_repository(self) -> dict[str, Any]:
        """Read this worktree and its registered repository without changing either."""
        worktree = self._call("worktree", "current").get("worktree") or {}
        if self.cwd is not None and Path(worktree.get("path") or "").resolve() != self.cwd.resolve():
            raise StateError("Orca did not identify this checkout")
        repo_id = worktree.get("repoId")
        if not repo_id:
            raise StateError("Orca did not identify this repository")
        repo = self._call("repo", "show", "--repo", f"id:{repo_id}").get("repo") or {}
        return {"worktree": worktree, "repo": repo}

    def linear(self, *args: str, stdin: str | None = None) -> dict[str, Any]:
        """One `orca linear` command; `stdin` is a body read with `--body-file -`."""
        return self._call("linear", *args, stdin=stdin)

    def worktree_link(self, issue: str, *, worktree: str, slug: str) -> None:
        """Link `worktree`, an exact Orca selector, to one Linear issue; never
        `current`, which Orca resolves from the caller's environment."""
        result = self._call("worktree", "set", "--worktree", worktree, "--linear-issue", issue)
        self._label_worktree(result.get("worktree") or {}, slug)

    def require_v3(self) -> None:
        """Recheck compatibility on a runtime reconnect; unrelated tools stay usable."""
        status = self._call("status")
        runtime = status.get("runtime")
        if not isinstance(runtime, dict) or not runtime.get("runtimeId"):
            raise StateError(
                "Orca runtime version evidence is unavailable",
                "inspect `orca status --json`, then run the command again",
            )
        runtime_id = str(runtime["runtimeId"])
        if self._version_runtime == runtime_id:
            return
        try:
            answer = subprocess.run(
                (self.executable, "--version"),
                cwd=self.cwd,
                env=self.environ,
                capture_output=True,
                text=True,
                check=False,
                timeout=self.timeout,
            )
            self._cli_version = answer.stdout.strip() if answer.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            self._cli_version = ""
        cli, app = self._cli_version, runtime.get("appVersion")
        versions = []
        for value in (cli, app):
            match = (
                re.fullmatch(r"(?:v)?(\d+)\.(\d+)\.(\d+)", value)
                if isinstance(value, str)
                else None
            )
            if match is None:
                raise StateError(
                    "Orca CLI or runtime version is unreadable",
                    "inspect `orca --version` and `orca status --json`; do not assume compatibility",
                )
            versions.append(tuple(map(int, match.groups())))
        if min(versions) < (1, 4, 246):
            raise StateError(
                f"Orca CLI {cli}, connected runtime {app}; minimum 1.4.246",
                "operator (stop-or-resume): upgrade Orca to 1.4.246 or later and restart it before the child's exit notice",
                operator_item="stop-or-resume",
            )
        self._version_runtime = runtime_id

    # -- the one subprocess --

    def _call(self, *args: str, stdin: str | None = None) -> dict[str, Any]:
        if args and args[0] == "orchestration":
            self.require_v3()
            args = (*args, "--full")
        self.last_stderr = ""
        env_args = ("--environment", self.environment) if self.environment else ()
        command = (self.executable, *args, *env_args, "--json")
        try:
            completed = subprocess.run(
                command,
                cwd=self.cwd,
                env=self.environ,
                input=stdin,
                capture_output=True,
                text=True,
                check=False,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            raise OrcaError(args, exit_code=-1, code="observation_timeout") from None
        except OSError as error:
            raise OrcaError(
                args, exit_code=-1, message=str(error), stderr=""
            ) from error
        stderr = "\n".join(
            line for line in completed.stderr.splitlines() if not _is_keepalive(line)
        )
        self.last_stderr = stderr
        parsed = _parse(completed.stdout)
        if parsed is None:
            raise OrcaError(
                args,
                exit_code=completed.returncode,
                message="no JSON result",
                stderr=stderr or completed.stdout.strip(),
            )
        error = parsed.get("error") if isinstance(parsed.get("error"), dict) else {}
        result = parsed.get("result") if isinstance(parsed.get("result"), dict) else {}
        if parsed.get("ok") is not True or error:
            raise OrcaError(
                args,
                exit_code=completed.returncode,
                code=str(error.get("code") or ""),
                message=str(error.get("message") or ""),
                stderr=stderr,
                receipt=result,
                data=error.get("data") if isinstance(error.get("data"), dict) else {},
            )
        if completed.returncode != 0:
            # A failed start still answers with a receipt: the Dispatch it
            # created, the stage it failed at, the resources it left behind.
            raise OrcaError(
                args,
                exit_code=completed.returncode,
                code=str(result.get("state") or ""),
                message=str(result.get("lastError") or ""),
                stderr=stderr,
                receipt=result,
            )
        return result


def _retry(request_id: str) -> tuple[str, ...]:
    return ("--retry-request", request_id) if request_id else ()


def _is_keepalive(line: str) -> bool:
    stripped = line.strip()
    if not stripped.startswith("{"):
        return False
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return False
    return isinstance(parsed, dict) and bool(
        parsed.get("_keepalive") or parsed.get("_heartbeat")
    )


def _parse(stdout: str) -> dict[str, Any] | None:
    text = stdout.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _terminal(data: dict[str, Any]) -> Terminal:
    return Terminal(
        handle=str(data.get("handle") or ""),
        tab_id=str(data.get("tabId") or ""),
        worktree_id=str(data.get("worktreeId") or ""),
        worktree_path=str(data.get("worktreePath") or ""),
        title=str(data.get("title") or ""),
        agent_identity=str(data.get("agentIdentity") or ""),
        pty_id=str(data.get("ptyId") or ""),
    )

