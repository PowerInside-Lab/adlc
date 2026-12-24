"""One typed wrapper over the Orca CLI, for every command the driver runs.

The driver speaks to Orca through subprocesses of `orca … --json`. Its
commands share one JSON contract — `ok`, `result`, `error`, and a receipt
that a failed start still returns with exit 1 — so one `_call` parses it and
every method returns a small frozen value the driver can read without touching
JSON again.

Two facts of the contract shape the error handling. A non-zero exit can carry
a full receipt (`state: outcome_unknown`, the Dispatch id, the residual
resources), and that receipt is what recovery reads; it is parsed before the
exit status is interpreted and never discarded. Orca progress lines on stderr
are not command errors; the wrapper preserves every other stderr line.

Every call is an argument list handed to `subprocess.run` without a shell. The
one value that reaches a shell — the text `terminal create --command` types
into the worker terminal — is composed by the driver with `shlex.join` and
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
from dataclasses import dataclass, field, replace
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

    @property
    def request_id(self) -> str:
        mutation = self.receipt.get("mutation")
        if isinstance(mutation, dict) and mutation.get("requestId"):
            return str(mutation["requestId"])
        return str(self.receipt.get("requestId") or "")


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


def in_orca_terminal(environ: Mapping[str, str] | None = None) -> str:
    """The calling terminal's handle, or an empty string outside Orca."""
    environment = os.environ if environ is None else environ
    value = environment.get(TERMINAL_HANDLE, "")
    return value if isinstance(value, str) else ""


def caller_worktree(environ: Mapping[str, str] | None = None) -> str:
    """The checkout path of the calling terminal's Orca worktree, or an empty
    string when the caller has no Orca worktree identity."""
    environment = os.environ if environ is None else environ
    value = environment.get(WORKTREE_ID, "")
    if not isinstance(value, str):
        return ""
    _repository, separator, path = value.partition("::")
    return path if separator else ""


def new_request_id() -> str:
    """A request identity the driver persists before a mutation, so a lost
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
    connected: bool = True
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


@dataclass(frozen=True)
class Wait:
    """One `terminal wait` answer: idle or not, and the reason it is not."""

    satisfied: bool
    blocked_reason: str = ""

    def __bool__(self) -> bool:
        return self.satisfied


@dataclass(frozen=True)
class Run:
    id: str
    objective: str = ""
    coordinator_handle: str = ""


@dataclass(frozen=True)
class Dispatch:
    """One supervised worker, as `worker-start`, `worker-show`, or
    `worker-list` reports it; `receipt` keeps the whole row."""

    dispatch_id: str
    run_id: str = ""
    task_id: str = ""
    state: str = ""
    stage: str = ""
    terminal: str = ""
    terminal_state: str = ""
    # The fleet verdict, and its reason when the verdict is `unverifiable`.
    liveness: str = ""
    liveness_reason: str = ""
    # The execution host's `worker-show` verdict for the Dispatch's exact
    # process; "" when Orca did not prove that the process is the worker's.
    host_liveness: str = ""
    request_id: str = ""
    receipt: dict[str, Any] = field(default_factory=dict)

    @property
    def started(self) -> bool:
        return self.state in ("ready", "running", "accepted")


@dataclass(frozen=True)
class Transcript:
    """Exact source metadata; message bodies are transient inspection input."""

    dispatch_id: str = ""
    source_identity: str = ""
    exact: bool = False
    complete: bool = False
    clipping: tuple[str, ...] = ()
    messages: tuple[dict[str, Any], ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class Message:
    id: str
    type: str
    subject: str = ""
    body: str = ""
    from_handle: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""

    @property
    def dispatch_id(self) -> str:
        return str(self.payload.get("dispatchId") or "")

    @property
    def outcome(self) -> str:
        return str(self.payload.get("outcome") or "")


@dataclass(frozen=True)
class Delivery:
    delivery_id: str
    messages: tuple[Message, ...]
    timed_out: bool = False
    run_id: str = ""
    # An incomplete consume response keeps its original request unresolved.
    lost: bool = False
    # The original mutation returned its saved consumed batch again.
    replayed: bool = False


@dataclass(frozen=True)
class Request:
    id: str
    status: str
    receipt: dict[str, Any] = field(default_factory=dict)
    method: str = ""


@dataclass(frozen=True)
class Agent:
    """One agent pane of a worktree, as `worktree ps` reports it."""

    state: str
    label: str = ""


@dataclass(frozen=True)
class Page:
    """One page of a listing and the cursor that continues it."""

    items: tuple[Any, ...]
    next_cursor: str = ""


# --- the client ------------------------------------------------------------------


class Orca:
    """The Orca CLI, one method per command the driver runs."""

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
                "install the Orca CLI or run the driver from an Orca terminal",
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

        `active` is whatever workspace the Orca window shows, so the driver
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

    def terminal_wait_idle(self, handle: str, timeout_ms: int) -> Wait:
        """Whether the terminal's agent reached an idle prompt, and why not.

        An agent that stops on its own start-up prompt — a workspace-trust
        question, for one — answers `satisfied: false` with a `blockedReason`
        and exit 1; that is an answer to read, not a failed command.
        """
        try:
            result = self._call(
                "terminal",
                "wait",
                "--terminal",
                handle,
                "--for",
                "tui-idle",
                "--timeout-ms",
                str(timeout_ms),
            )
        except OrcaError as error:
            if error.code == "timeout":
                return Wait(False, "timeout")
            wait = error.receipt.get("wait")
            if not isinstance(wait, dict):
                raise
            result = error.receipt
        wait = result.get("wait") if isinstance(result.get("wait"), dict) else result
        return Wait(
            bool(wait.get("satisfied", True)), str(wait.get("blockedReason") or "")
        )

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

    def worktree_ps(self, path: str) -> tuple[Agent, ...]:
        """The agents of the worktree at `path`; empty when Orca lists none.

        A worker's native question changes only its own agent state, and
        sends the driver no message, so this listing is how the driver sees
        that a worker waits for the operator.
        """
        result = self._call("worktree", "ps")
        for row in result.get("worktrees") or []:
            if isinstance(row, dict) and row.get("path") == path:
                return tuple(
                    _agent(item)
                    for item in row.get("agents") or []
                    if isinstance(item, dict)
                )
        return ()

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

    # -- runs --

    def run_create(self, objective: str, *, retry_request: str = "") -> Run:
        result = self._call(
            "orchestration",
            "run-create",
            "--objective",
            objective,
            *_retry(retry_request),
        )
        return _required_run(result.get("run"), "Run mutation")

    def run_use(self, run_id: str) -> Run:
        result = self._call("orchestration", "run-use", "--id", run_id)
        return _required_run(result.get("run"), "Run mutation")

    def run_current(self) -> Run | None:
        result = self._call("orchestration", "run-current")
        if "run" not in result:
            _invalid("run-current", "missing full Run record")
        if result["run"] is None:
            return None
        return _required_run(result["run"], "run-current")

    def run_list(self) -> tuple[Run, ...]:
        found: list[Run] = []
        cursor = ""
        seen: set[str] = set()
        while True:
            result = self._call(
                "orchestration",
                "run-list",
                *(("--cursor", cursor) if cursor else ()),
            )
            rows = result.get("runs")
            if not isinstance(rows, list) or "nextCursor" not in result:
                _invalid("run-list", "missing runs or terminal cursor evidence")
            found.extend(_required_run(row, "run-list") for row in rows)
            cursor = _cursor(result["nextCursor"], "run-list")
            if not cursor:
                return tuple(found)
            if cursor in seen:
                _invalid("run-list", "repeated cursor; inventory is incomplete")
            seen.add(cursor)

    # -- workers --

    def worker_start(
        self,
        spec: str,
        title: str,
        *,
        worktree: str,
        terminal: str = "",
        timeout_ms: int,
        agent: str = "",
        model: str = "",
        effort: str = "",
        task_id: str = "",
        retry_request: str = "",
        keep_open: bool = False,
    ) -> Dispatch:
        """A supervised worker in `worktree`, an exact Orca selector.

        Never `current`: Orca resolves it from the caller's environment, and a
        coordinator that Claude Code moved into a background job carries the
        environment of the terminal that started the background service.
        """
        if agent == "antigravity":
            model, effort = (f"{model}-{effort}" if effort else model), ""
        args = [
            "orchestration",
            "worker-start",
            *(("--task", task_id) if task_id else ("--spec", spec)),
            "--task-title",
            title,
            *(
                (
                    "--agent",
                    agent,
                    "--model",
                    model,
                    *(("--effort", effort) if effort else ()),
                )
                if agent
                else ("--terminal", terminal)
            ),
            "--worktree",
            worktree,
            "--timeout-ms",
            str(timeout_ms),
            *_retry(retry_request),
            *(("--keep-open",) if keep_open else ()),
        ]
        result = self._call(*args)
        if not all(
            isinstance(result.get(k), str) and result[k]
            for k in ("dispatchId", "taskId", "runId", "state")
        ) or not isinstance(result.get("effects"), list):
            _invalid("worker-start", "missing full start identity or effects", result)
        return _dispatch(result)

    def worker_show(self, dispatch_id: str) -> Dispatch:
        result = self._call("orchestration", "worker-show", "--dispatch", dispatch_id)
        if not all(
            isinstance(result.get(k), dict)
            for k in ("worker", "dispatch", "projection")
        ):
            _invalid("worker-show", "missing full worker evidence", result)
        if (
            result["dispatch"].get("id") != dispatch_id
            or not result["dispatch"].get("taskId")
            or not result["dispatch"].get("runId")
        ):
            _invalid(
                "worker-show", "mismatched or incomplete execution identity", result
            )
        # The fleet row and the execution host's observation sit beside the
        # worker row, not inside it.
        row = dict(result.get("worker") or result.get("dispatch") or result)
        # The worker-show response keeps Task ownership on the Dispatch and
        # fleet rows. Preserve it before normalizing the worker row, because
        # assignment-bound writers must compare that exact Task identity.
        row.setdefault(
            "terminalState",
            (result.get("projection", {}).get("resource") or {}).get("terminalState")
            or result.get("terminalState")
            or "",
        )
        row.setdefault("runId", result["dispatch"]["runId"])
        row.setdefault("dispatchId", result["dispatch"]["id"])
        row.setdefault(
            "taskId",
            (result.get("dispatch") or {}).get("taskId")
            or (result.get("projection") or {}).get("taskId")
            or "",
        )
        # Dispatch settlement can precede the worker snapshot update. Keep
        # that settlement separate from the agent's liveness evidence.
        status = (result.get("dispatch") or {}).get("status")
        if status in ("failed", "stopped"):
            row["state"] = status
        for key in ("projection", "observation"):
            if isinstance(result.get(key), dict):
                row[key] = result[key]
        shown = _dispatch(row)
        return replace(shown, receipt=result)

    def worker_read(self, dispatch_id: str) -> Transcript:
        result = self._call(
            "orchestration",
            "worker-read",
            "--dispatch",
            dispatch_id,
            "--source",
            "transcript",
            "--limit",
            "200",
        )
        transcript = result.get("transcript") or {}
        return Transcript(
            dispatch_id=str(result.get("dispatchId") or ""),
            source_identity=str(result.get("sourceIdentity") or ""),
            exact=result.get("sourceExact") is True
            and result.get("source") == "transcript",
            complete=result.get("contentComplete") is True,
            clipping=tuple(str(c) for c in result.get("clipping") or ()),
            messages=tuple(transcript.get("messages") or ()),
        )

    def worker_stop(self, dispatch_id: str) -> dict[str, Any]:
        """Stop the exact supervised Dispatch and retain its full receipt."""
        return self._call("orchestration", "worker-stop", "--dispatch", dispatch_id)

    def worker_abandon(self, dispatch_id: str, *, retry_request: str) -> dict[str, Any]:
        """Fence an exited Dispatch without inventing its outcome."""
        return self._call(
            "orchestration",
            "worker-abandon",
            "--dispatch",
            dispatch_id,
            *_retry(retry_request),
        )

    def worker_list(self, run_id: str, cursor: str = "") -> Page:
        result = self._call(
            "orchestration",
            "worker-list",
            "--run",
            run_id,
            *(("--cursor", cursor) if cursor else ()),
        )
        if result.get("partialHostErrors"):
            _invalid(
                "worker-list", "partial host inventory cannot establish absence", result
            )
        rows, page = result.get("workers"), result.get("page")
        if (
            not isinstance(rows, list)
            or not isinstance(page, dict)
            or type(page.get("hasMore")) is not bool
            or "nextCursor" not in page
        ):
            _invalid("worker-list", "missing workers or complete page evidence", result)
        cursor = _cursor(page["nextCursor"], "worker-list")
        if page["hasMore"] != bool(cursor):
            _invalid("worker-list", "contradictory hasMore and cursor", result)
        for row in rows:
            if (
                not isinstance(row, dict)
                or not row.get("dispatchId")
                or not row.get("taskId")
                or row.get("runId") != run_id
                or not isinstance(row.get("projection"), dict)
            ):
                _invalid(
                    "worker-list", "incomplete worker identity or projection", result
                )
        return Page(items=tuple(_dispatch(item) for item in rows), next_cursor=cursor)

    def worker_list_all(self, run_id: str) -> tuple[Dispatch, ...]:
        """Every Dispatch of the Run, from every page.

        A repeated cursor raises `incomplete_list`: the pages after it are
        unread, and a list that stops there would prove that no worker of a
        request exists when one does (`coordination._absent_start_proved`).
        """
        found: list[Dispatch] = []
        cursor = ""
        seen: set[str] = set()
        while True:
            page = self.worker_list(run_id, cursor)
            found.extend(page.items)
            cursor = page.next_cursor
            if not cursor:
                return tuple(found)
            if cursor in seen:
                raise OrcaError(
                    ("orchestration", "worker-list", "--run", run_id),
                    exit_code=0,
                    code="incomplete_list",
                    message=f"worker-list returned the cursor {cursor} again, "
                    "so the pages after it are unread",
                )
            seen.add(cursor)

    def worker_release(
        self, dispatch_id: str, *, retry_request: str = ""
    ) -> dict[str, Any]:
        """Keep the whole release answer, including uncertain cleanup actions."""
        return self._call(
            "orchestration",
            "worker-release",
            "--dispatch",
            dispatch_id,
            *_retry(retry_request),
        )

    def worker_retain(
        self, dispatch_id: str, *, retry_request: str = ""
    ) -> dict[str, Any]:
        """Keep an author's session until its object ends."""
        return self._call(
            "orchestration",
            "worker-retain",
            "--dispatch",
            dispatch_id,
            *_retry(retry_request),
        )

    def worker_message(
        self, dispatch_id: str, body: str, *, retry_request: str
    ) -> dict[str, Any]:
        """Deliver one report request to the exact dispatch, with durable replay."""
        return self._call(
            "orchestration",
            "send",
            "--to",
            f"dispatch:{dispatch_id}",
            "--subject",
            "Missing completion report",
            "--body",
            body,
            *_retry(retry_request),
        )

    def request_show(self, request_id: str) -> Request:
        """The request's own state and the receipt of the mutation it ran.

        Orca nests that receipt under `receipt`: for `worker-start`, the same
        Dispatch and Task ids the start answered, a failed start included.
        """
        result = self._call("orchestration", "request-show", "--request", request_id)
        if result.get("requestId") != request_id or result.get("state") not in (
            "completed",
            "pending",
            "absent",
        ):
            _invalid("request-show", "missing or mismatched request identity", result)
        receipt = result.get("receipt")
        if result["state"] == "completed" and not isinstance(receipt, dict):
            _invalid("request-show", "completed request has no receipt", result)
        return Request(
            id=request_id,
            status=result["state"],
            receipt=receipt or {},
            method=str(result.get("method") or ""),
        )

    # -- coordinator messages: one saved request, no wait or acknowledgement --

    def check(self, *, retry_request: str, run_id: str, terminal: str = "") -> Delivery:
        """Consume once under the caller and request saved by ADLC intake."""
        if not retry_request or not run_id:
            _invalid("check", "intake must save its request and Run before consuming")
        return self.decode_delivery(
            self._call(
                "orchestration",
                "check",
                "--run",
                run_id,
                *(("--terminal", terminal) if terminal else ()),
                *_retry(retry_request),
            ),
            run_id,
        )

    @staticmethod
    def decode_delivery(result: dict[str, Any], run_id: str) -> Delivery:
        rows = result.get("messages")
        if (
            result.get("runId") != run_id
            or not isinstance(rows, list)
            or type(result.get("count")) is not int
            or result["count"] != len(rows)
            or "deliveryId" not in result
            or any(
                type(result.get(k)) is not bool
                for k in ("timedOut", "cancelled", "connectionLost", "replayed")
            )
        ):
            _invalid("check", "incomplete or mismatched consume receipt", result)
        if rows and (
            not result.get("deliveryId")
            or result.get("deliveryAcknowledged") is not True
        ):
            _invalid("check", "batch has no committed consumption evidence", result)
        seen: set[str] = set()
        for row in rows:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("id"), str)
                or not row["id"]
                or row["id"] in seen
                or not isinstance(row.get("type"), str)
                or not row["type"]
                or any(
                    not isinstance(row.get(k), str)
                    for k in ("body", "subject", "from_handle")
                )
                or "payload" not in row
                or row["payload"] is not None
                and not isinstance(row["payload"], (str, dict))
            ):
                _invalid("check", "incomplete message or duplicate message id", result)
            seen.add(row["id"])
        return _delivery(result)

    def send_critic_exit(
        self,
        *,
        run_id: str,
        request_id: str,
        pid: int,
        pid_started: str,
        retry_request: str,
        terminal: str = "",
    ) -> str:
        """Send attention to the saved Run without settling or consuming work."""
        payload = {
            "runId": run_id,
            "requestId": request_id,
            "criticPid": pid,
            "criticStarted": pid_started,
        }
        args = (
            "orchestration",
            "send",
            "--to",
            terminal or f"run:{run_id}",
            "--type",
            "status",
            "--subject",
            "ADLC critic process exited",
            "--body",
            "Inspect the saved child process and collect its result; this notice grants no answer or approval."
            if terminal else "Inspect the saved critic process and committed completion.",
            "--payload",
            json.dumps(payload),
            *_retry(retry_request),
        )
        message = self._call(*args).get("message")
        found = str(message.get("id") or "") if isinstance(message, dict) else ""
        if not found:
            raise OrcaError(args, exit_code=0, code="unconfirmed")
        return found

    def send_answer_attention(
        self, *, run_id: str, terminal: str, answered: str
    ) -> str:
        """Wake the coordinator of the saved Run after the operator answered a
        worker's question, also when the worker's task is complete. The
        payload holds no text of the question or of the answer."""
        payload = {"runId": run_id, "terminal": terminal, "answered": answered}
        args = (
            "orchestration",
            "send",
            "--to",
            f"run:{run_id}",
            "--type",
            "status",
            "--subject",
            "ADLC operator answered a worker's question",
            "--body",
            "Read the next action with ./adlc orca plan.",
            "--payload",
            json.dumps(payload),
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
        `current`, for the reason `worker_start` states."""
        result = self._call("worktree", "set", "--worktree", worktree, "--linear-issue", issue)
        self._label_worktree(result.get("worktree") or {}, slug)

    def require_v3(self) -> None:
        """Recheck compatibility on a runtime reconnect; unrelated tools stay usable."""
        status = self._call("status")
        runtime = status.get("runtime")
        if not isinstance(runtime, dict) or not runtime.get("runtimeId"):
            raise StateError(
                "Orca runtime version evidence is unavailable",
                "coordinator: inspect `orca status --json`; preserve pending intake and use `./adlc orca reset <slug>` for recovery",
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
                    "coordinator: inspect `orca --version` and `orca status --json`; do not consume or assume compatibility",
                )
            versions.append(tuple(map(int, match.groups())))
        if min(versions) < (1, 4, 246):
            raise StateError(
                f"Orca CLI {cli}, connected runtime {app}; minimum 1.4.246",
                "operator (stop-or-resume): upgrade Orca to 1.4.246 or later and restart it before V3 coordination",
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
        if args[:2] in (
            ("orchestration", "worker-stop"),
            ("orchestration", "worker-abandon"),
            ("orchestration", "worker-release"),
            ("orchestration", "worker-retain"),
        ):
            expected = args[args.index("--dispatch") + 1]
            if (
                result.get("dispatchId") != expected
                or not isinstance(result.get("state"), str)
                or not result["state"]
            ):
                _invalid(args[1], "missing exact resource receipt identity", result)
            if args[1] in (
                "worker-stop",
                "worker-release",
                "worker-retain",
            ) and not isinstance(result.get("processAction"), str):
                _invalid(args[1], "missing full resource action evidence", result)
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
        connected=bool(data.get("connected", True)),
        pty_id=str(data.get("ptyId") or ""),
    )


def _agent(data: dict[str, Any]) -> Agent:
    return Agent(
        state=str(data.get("state") or ""),
        label=str(
            data.get("taskTitle")
            or data.get("displayName")
            or data.get("agentType")
            or ""
        ),
    )


def _run(data: dict[str, Any]) -> Run:
    return Run(
        id=str(data.get("id") or data.get("runId") or ""),
        objective=str(data.get("objective") or ""),
        coordinator_handle=str(data.get("coordinator_handle") or ""),
    )


def _dispatch(data: dict[str, Any]) -> Dispatch:
    projection = (
        data.get("projection") if isinstance(data.get("projection"), dict) else {}
    )
    liveness = (
        projection.get("liveness")
        if isinstance(projection.get("liveness"), dict)
        else {}
    )
    observation = (
        data.get("observation") if isinstance(data.get("observation"), dict) else {}
    )
    effects = data.get("effects") if isinstance(data.get("effects"), list) else []
    terminal = ""
    for effect in effects:
        if isinstance(effect, dict) and effect.get("kind") == "terminal":
            terminal = str(effect.get("id") or "")
    mutation = data.get("mutation") if isinstance(data.get("mutation"), dict) else {}
    return Dispatch(
        dispatch_id=str(data.get("dispatchId") or data.get("id") or ""),
        run_id=str(data.get("runId") or data.get("run_id") or ""),
        task_id=str(data.get("taskId") or data.get("task_id") or ""),
        state=str(data.get("state") or ""),
        stage=str(data.get("stage") or data.get("failedStage") or ""),
        terminal=terminal
        or str(data.get("terminal") or data.get("agentTerminalHandle") or ""),
        terminal_state=str(data.get("terminalState") or ""),
        liveness=str(liveness.get("verdict") or ""),
        liveness_reason=str(liveness.get("reason") or ""),
        host_liveness=(
            str(observation.get("status") or "")
            if observation.get("exactWorker") is True
            else ""
        ),
        request_id=str(mutation.get("requestId") or ""),
        receipt=data,
    )


def _message(data: dict[str, Any]) -> Message:
    raw = data.get("payload")
    payload: dict[str, Any] = {}
    if isinstance(raw, dict):
        payload = raw
    elif isinstance(raw, str) and raw:
        try:
            loaded = json.loads(raw)
            payload = loaded if isinstance(loaded, dict) else {}
        except json.JSONDecodeError:
            payload = {}
    return Message(
        id=str(data.get("id") or ""),
        type=str(data.get("type") or ""),
        subject=str(data.get("subject") or ""),
        body=str(data.get("body") or ""),
        from_handle=str(data.get("from_handle") or ""),
        payload=payload,
        created_at=str(data.get("created_at") or ""),
    )


def _delivery(data: dict[str, Any]) -> Delivery:
    return Delivery(
        delivery_id=str(data.get("deliveryId") or ""),
        messages=tuple(_message(item) for item in data.get("messages") or []),
        timed_out=bool(data.get("timedOut")),
        run_id=str(data.get("runId") or ""),
        lost=bool(data.get("connectionLost") or data.get("cancelled")),
        replayed=bool(data.get("replayed")),
    )


def _invalid(
    operation: str, message: str, receipt: dict[str, Any] | None = None
) -> Any:
    raise OrcaError(
        ("orchestration", operation),
        exit_code=0,
        code="invalid_evidence",
        message=message,
        receipt=receipt,
    )


def _required_run(value: Any, operation: str) -> Run:
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("id"), str)
        or not value["id"]
        or not isinstance(value.get("objective"), str)
    ):
        _invalid(operation, "missing full Run identity")
    return _run(value)


def _cursor(value: Any, operation: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or not value:
        _invalid(operation, "invalid pagination cursor")
    return value
