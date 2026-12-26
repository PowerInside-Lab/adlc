"""Resolve the effective identity of the current agent: model, provider, effort.

The agent passes only ``--tool``; the command measures the rest, in one order
for every harness: the current session's own evidence, then the values the
driver launched the worker with, then explicit arguments for a harness with
neither, then ``unknown``. The provider is never typed or guessed from the
harness: the policy attributes it from the effective model's family.

Codex exposes the current agent thread as ``CODEX_THREAD_ID``; its state
database records the model, provider, and reasoning effort for that exact
thread, with the thread's rollout as a fallback. Claude Code exposes
``CLAUDE_CODE_SESSION_ID`` and ``CLAUDE_EFFORT`` to the commands it runs, and
its transcript carries the model of every assistant turn. Antigravity exposes
``ANTIGRAVITY_CONVERSATION_ID`` and ``ANTIGRAVITY_APP_DATA_DIR``, indexes the
conversation's workspaces in ``conversation_summaries.db``, and writes the
``<model>-<effort>`` identifier of each non-canceled ``PLANNER_RESPONSE`` turn
into ``transcript.jsonl``. Grok records active terminal processes in
``active_sessions.json`` and stores each session's ``turn_started`` model and
``summary.json`` effort under ``sessions/<encoded-cwd>/<session-id>/``; ADLC
also passes ``ADLC_GROK_SESSION_ID`` when it launches Grok with an explicit
session identifier. These formats are undocumented, so each reader matches the
exact session and exact fields and otherwise fails closed to the next source.

This module does not use ``CODEX_SESSION_ID`` or a newest-file heuristic.
Both can select the root or a guardian instead of the agent that runs ADLC.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

from adlc import SESSION_ID, execution

UNKNOWN = "unknown"

@dataclass(frozen=True, slots=True)
class RuntimeIdentity:
    """The three effective runtime values that an ADLC run records."""

    model: str
    provider: str
    effort: str


_UNKNOWN_IDENTITY = RuntimeIdentity(UNKNOWN, UNKNOWN, UNKNOWN)

#: The variables a driven worker receives from the driver: the harness it was
#: launched as, and the model and effort of that launch. They are the fallback
#: after measurement, never a replacement for it.
LAUNCH_TOOL = "ADLC_LAUNCH_TOOL"
LAUNCH_MODEL = "ADLC_LAUNCH_MODEL"
LAUNCH_EFFORT = "ADLC_LAUNCH_EFFORT"
#: Set in a driven worker's environment: the Orca run the driver bound. Its
#: presence is what tells a completion that the driver makes the next hop.
DRIVER_RUN = "ADLC_DRIVER_RUN"
#: Set when ADLC launches Grok with an explicit `--session-id` or `--resume`.
GROK_SESSION = "ADLC_GROK_SESSION_ID"
#: Set by a headless runner so Grok's ancestor-PID walk stops before the
#: parent session that spawned it.
ANCESTOR_BOUNDARY_PID = "ADLC_ANCESTOR_BOUNDARY_PID"

@dataclass(frozen=True, slots=True)
class Resolved:
    """The identity a command records, and which source supplied it."""

    identity: RuntimeIdentity
    source: str


def resolve(
    repo_root: Path,
    tool: str,
    environ: Mapping[str, str] | None = None,
    *,
    explicit: RuntimeIdentity | None = None,
    codex_root: Path | None = None,
    home: Path | None = None,
    run: Mapping[str, Any] | None = None,
    stage: str = "",
) -> Resolved:
    """The effective identity for ``tool``, in the policy's resolver order.

    Each of ``model`` and ``effort`` takes the first source that supplies it:
    the session measurement, the driver's launch values, then the explicit
    arguments. The provider always comes from the policy's family mapping; a
    measured Codex provider that disagrees with it leaves ``unknown``.
    Completion can retain the matching open run only when no current source
    supplies identity; an unmapped model or provider conflict is not absence.
    """
    from adlc import policy

    environment = os.environ if environ is None else environ
    measured, measured_provider, measured_supplied = _measured(
        repo_root, tool, environment, codex_root=codex_root, home=home
    )
    if measured_supplied and measured == _UNKNOWN_IDENTITY:
        return Resolved(_UNKNOWN_IDENTITY, "unknown")
    launched = _launched(tool, environment)
    stated = explicit or _UNKNOWN_IDENTITY
    model, model_source = _first(
        (measured.model, "measured"),
        (launched.model, "launch"),
        (stated.model, "argument"),
    )
    try:
        table = policy.load(repo_root)
        harness = table.harness(tool)
        provider = table.provider_of(tool, model) if model != UNKNOWN else UNKNOWN
    except Exception:  # noqa: BLE001 - a missing policy leaves the provider unknown
        harness = None
        provider = UNKNOWN
    effort, effort_source = _first(
        (measured.effort, "measured"),
        (
            launched.effort
            if _compatible_effort_model(harness, model, launched.model)
            else UNKNOWN,
            "launch",
        ),
        (
            stated.effort
            if _compatible_effort_model(harness, model, stated.model)
            else UNKNOWN,
            "argument",
        ),
    )
    if (
        measured_provider != UNKNOWN
        and provider != UNKNOWN
        and measured_provider != provider
    ):
        provider = UNKNOWN
    sources = {model_source, effort_source} - {"unknown"}
    source = ", ".join(sorted(sources)) if sources else "unknown"
    supplied = (
        measured_supplied
        or explicit is not None
        or (
            environment.get(LAUNCH_TOOL) == tool
            and any(environment.get(key) for key in (LAUNCH_MODEL, LAUNCH_EFFORT))
        )
    )
    if (
        not supplied
        and run is not None
        and run.get("kind") == "run"
        and run.get("ended") is None
        and run.get("stage") == stage
        and run.get("tool") == tool
    ):
        return Resolved(
            RuntimeIdentity(
                _token_or_unknown(run.get("model"), execution.MODEL_TOKEN),
                _token_or_unknown(run.get("provider"), execution.SOURCE_TOKEN),
                _token_or_unknown(run.get("effort"), execution.MODEL_TOKEN),
            ),
            "run"
            if any(
                run.get(key) not in (None, UNKNOWN)
                for key in ("model", "provider", "effort")
            )
            else "unknown",
        )
    return Resolved(RuntimeIdentity(model, provider, effort), source)


def _first(*pairs: tuple[str, str]) -> tuple[str, str]:
    for value, source in pairs:
        if value != UNKNOWN:
            return value, source
    return UNKNOWN, "unknown"


def _compatible_effort_model(
    harness: Any, selected_model: str, fallback_model: str
) -> bool:
    """Whether a fallback source's effort applies to ``selected_model``."""
    if selected_model == UNKNOWN or fallback_model in (UNKNOWN, selected_model):
        return True
    if harness is None:
        return False
    family = harness.family_of(selected_model)
    return family is not None and family == harness.family_of(fallback_model)


def _measured(
    repo_root: Path,
    tool: str,
    environment: Mapping[str, str],
    *,
    codex_root: Path | None,
    home: Path | None,
) -> tuple[RuntimeIdentity, str, bool]:
    """The session's own evidence, and the provider it states when it does."""
    if tool == "codex":
        identity, supplied = resolve_codex_identity(repo_root, environment, codex_root)
        return identity, identity.provider, supplied
    if tool == "claude-code":
        identity = resolve_claude_code_identity(repo_root, environment, home)
        return identity, UNKNOWN, identity != _UNKNOWN_IDENTITY
    if tool == "antigravity":
        identity, supplied = resolve_antigravity_identity(repo_root, environment, home)
        return identity, UNKNOWN, supplied
    if tool == "grok":
        identity, supplied = resolve_grok_identity(repo_root, environment, home)
        return identity, UNKNOWN, supplied
    return _UNKNOWN_IDENTITY, UNKNOWN, False


def _launched(tool: str, environment: Mapping[str, str]) -> RuntimeIdentity:
    """The driver's launch values, only when they were launched for this tool."""
    if environment.get(LAUNCH_TOOL, "") != tool:
        return _UNKNOWN_IDENTITY
    return RuntimeIdentity(
        _token_or_unknown(environment.get(LAUNCH_MODEL), execution.MODEL_TOKEN),
        UNKNOWN,
        _token_or_unknown(environment.get(LAUNCH_EFFORT), execution.MODEL_TOKEN),
    )


def resolve_claude_code_identity(
    repo_root: Path,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> RuntimeIdentity:
    """The current Claude Code session's model and effort, or ``unknown``.

    The transcript is ``~/.claude/projects/<cwd slug>/<session id>.jsonl``;
    the model is the last assistant row of this exact session that is not a
    sidechain, and the effort is ``CLAUDE_EFFORT``. Every field is validated
    as a bounded token, and anything missing yields ``unknown`` for that value.
    """
    environment = os.environ if environ is None else environ
    effort = _token_or_unknown(environment.get("CLAUDE_EFFORT"), execution.MODEL_TOKEN)
    path = claude_transcript(repo_root, environment, home)
    if path is None:
        return RuntimeIdentity(UNKNOWN, UNKNOWN, effort)
    try:
        model = _last_assistant_model(path, environment["CLAUDE_CODE_SESSION_ID"])
    except (OSError, RuntimeError):
        model = UNKNOWN
    return RuntimeIdentity(model, UNKNOWN, effort)


def claude_project_key(repo_root: Path) -> str:
    """Encode a checkout path into Claude Code's `~/.claude/projects/<key>` name.

    Claude Code replaces every character outside ASCII alphanumerics and `-`
    (including `/`, `.`, spaces, `_`, `\\`, and `:`) with `-`.
    """
    return re.sub(r"[^A-Za-z0-9-]", "-", str(repo_root.resolve()))


def claude_transcript(
    repo_root: Path, environ: Mapping[str, str], home: Path | None = None
) -> Path | None:
    """The exact transcript of the current Claude Code session, or None.

    Named by the session's own `CLAUDE_CODE_SESSION_ID` under the project
    directory Claude Code derives from the working directory; never the newest
    file, which can be another session's.
    """
    session_id = environ.get("CLAUDE_CODE_SESSION_ID", "")
    if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
        return None
    try:
        base = (Path.home() if home is None else home).resolve()
        slug = claude_project_key(repo_root)
    except (OSError, RuntimeError):
        return None
    return base / ".claude" / "projects" / slug / f"{session_id}.jsonl"


def codex_rollout(
    repo_root: Path, environ: Mapping[str, str], codex_root: Path | None = None
) -> Path | None:
    """The exact rollout of the current Codex thread, or None.

    The same selection the identity reader makes: the `CODEX_THREAD_ID` row
    of the thread state, else the one rollout named by that id; anything
    ambiguous or conflicting is None.
    """
    thread_id = environ.get("CODEX_THREAD_ID", "")
    if not isinstance(thread_id, str) or not SESSION_ID.fullmatch(thread_id):
        return None
    try:
        repository = repo_root.resolve()
        codex = _codex_root(environ, codex_root)
    except (OSError, RuntimeError):
        return None
    database = _read_databases(codex, repository, thread_id)
    if database.conflict:
        return None
    candidates = _rollout_candidates(codex, thread_id, database.rollout_paths)
    return candidates[0] if len(candidates) == 1 else None


def _last_assistant_model(path: Path, session_id: str) -> str:
    if not path.is_file():
        return UNKNOWN
    model = UNKNOWN
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict) or record.get("type") != "assistant":
                    continue
                if record.get("sessionId") != session_id:
                    continue
                if record.get("isSidechain") is True:
                    continue
                message = record.get("message")
                if not isinstance(message, dict):
                    continue
                found = _token_or_unknown(message.get("model"), execution.MODEL_TOKEN)
                if found != UNKNOWN:
                    model = found
    except (OSError, UnicodeError):
        return UNKNOWN
    return model


_ANTIGRAVITY_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_ANTIGRAVITY_ANSWER_LINE = re.compile(r"^A\d+:(.*)$")
_ANTIGRAVITY_SKIPPED_ANSWERS = frozenset(
    {"user skipped", "user canceled", "user cancelled"}
)


def _verified_antigravity_transcript(
    repo_root: Path,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> tuple[Path | None, Path | None]:
    """Return the verified Antigravity transcript and resolved repository, or (None, None)."""
    environment = os.environ if environ is None else environ
    conversation_id = environment.get("ANTIGRAVITY_CONVERSATION_ID", "")
    if not isinstance(conversation_id, str) or not SESSION_ID.fullmatch(
        conversation_id
    ):
        return None, None

    try:
        repository = repo_root.resolve()
        app_root = _antigravity_root(environment, home)
    except (OSError, RuntimeError):
        return None, None

    live_process_allowed = (
        environ is None
        or environment.get("ANTIGRAVITY_CONVERSATION_ID")
        == os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
    )
    if not _antigravity_owns_workspace(
        app_root / "conversation_summaries.db",
        conversation_id,
        repository,
        live_process_allowed=live_process_allowed,
    ):
        return None, None

    transcript = _antigravity_transcript(app_root, conversation_id)
    if transcript is None:
        return None, None
    return transcript, repository


def resolve_antigravity_identity(
    repo_root: Path,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> tuple[RuntimeIdentity, bool]:
    """Return the current Antigravity identity and whether evidence was supplied.

    Antigravity indexes conversation workspaces in ``conversation_summaries.db``
    and appends ``PLANNER_RESPONSE`` steps with ``<model>-<effort>`` identifiers
    to ``brain/<conversation-id>/.system_generated/logs/transcript.jsonl``.
    Missing or workspace-mismatched conversations supply no evidence; malformed
    transcript lines in a matching conversation fail closed with ``supplied=True``.
    """
    transcript, repository = _verified_antigravity_transcript(repo_root, environ, home)
    if transcript is None or repository is None:
        return _UNKNOWN_IDENTITY, False
    return _parse_antigravity_transcript(transcript, repository)


def antigravity_question_waits(
    repo_root: Path,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> tuple[list[tuple[str, str]], bool]:
    """Return answered ``ask_question`` UTC ``(started, ended)`` intervals and readability.

    Returns ``([], False)`` whenever the current Antigravity session cannot be
    verified or its ``transcript.jsonl`` cannot be parsed cleanly, so callers
    report unavailable waits rather than zero. Never returns question or answer
    text.
    """
    transcript, _ = _verified_antigravity_transcript(repo_root, environ, home)
    if transcript is None:
        return [], False
    return _parse_antigravity_question_waits(transcript)


def _parse_antigravity_instant(raw: str) -> str | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC).strftime(execution.INSTANT_FORMAT)


def _parse_antigravity_question_result(
    content: Any,
) -> tuple[tuple[str, str] | None, bool]:
    if not isinstance(content, str):
        return None, False
    created_raw: str | None = None
    completed_raw: str | None = None
    answers: list[str] = []
    for line in content.splitlines():
        if created_raw is None and line.startswith("Created At:"):
            created_raw = line.partition(":")[2].strip()
        elif completed_raw is None and line.startswith("Completed At:"):
            completed_raw = line.partition(":")[2].strip()
        else:
            match = _ANTIGRAVITY_ANSWER_LINE.match(line)
            if match is not None:
                answers.append(match.group(1).strip())
    if created_raw is None or completed_raw is None or not answers:
        return None, False
    started = _parse_antigravity_instant(created_raw)
    ended = _parse_antigravity_instant(completed_raw)
    if started is None or ended is None or ended < started:
        return None, False
    if all(not ans or ans.lower() in _ANTIGRAVITY_SKIPPED_ANSWERS for ans in answers):
        return None, True
    return (started, ended), True


def _parse_antigravity_question_waits(
    path: Path,
) -> tuple[list[tuple[str, str]], bool]:
    seen_response = False
    waits: list[tuple[str, str]] = []
    pending_results: set[int] = set()
    step_index = 0
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if not line.strip():
                    continue
                record = json.loads(line)
                if not isinstance(record, dict):
                    return [], False
                if step_index in pending_results:
                    pending_results.discard(step_index)
                    if (
                        record.get("type") == "GENERIC"
                        and record.get("status") == "DONE"
                        and not record.get("error")
                    ):
                        interval, ok = _parse_antigravity_question_result(
                            record.get("content")
                        )
                        if not ok:
                            return [], False
                        if interval is not None:
                            waits.append(interval)
                if (
                    record.get("type") == "PLANNER_RESPONSE"
                    and record.get("source") == "MODEL"
                    and record.get("status") != "CANCELED"
                ):
                    seen_response = True
                    tool_calls = record.get("tool_calls")
                    if isinstance(tool_calls, list):
                        for pos, call in enumerate(tool_calls):
                            if (
                                isinstance(call, dict)
                                and call.get("name") == "ask_question"
                            ):
                                pending_results.add(step_index + 1 + pos)
                step_index += 1
    except (OSError, UnicodeError, json.JSONDecodeError):
        return [], False
    if not seen_response:
        return [], False
    return waits, True


def _antigravity_root(environment: Mapping[str, str], home: Path | None) -> Path:
    configured = environment.get("ANTIGRAVITY_APP_DATA_DIR", "")
    if isinstance(configured, str) and configured:
        return Path(configured).expanduser().resolve()
    base = (Path.home() if home is None else home).resolve()
    return (base / ".gemini" / "antigravity-cli").resolve()


def _process_cwd(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        pass
    try:
        proc = subprocess.run(
            ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    for line in proc.stdout.splitlines():
        if line.startswith("n") and len(line) > 1:
            return line[1:]
    return ""


def _antigravity_process_in_workspace(repo_root: Path) -> bool:
    from adlc import worker_observation

    pid, _ = worker_observation.manual_identity("antigravity")
    if not pid:
        return False
    cwd = _process_cwd(pid)
    return bool(cwd) and _same_workspace(cwd, repo_root)


def _antigravity_owns_workspace(
    database: Path,
    conversation_id: str,
    repo_root: Path,
    *,
    live_process_allowed: bool = False,
) -> bool:
    if not database.is_file():
        return False
    connection: sqlite3.Connection | None = None
    try:
        uri = f"{database.resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=1.0)
        connection.execute("PRAGMA query_only = ON")
        rows = connection.execute(
            "SELECT workspace_uris FROM conversation_summaries WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchall()
    except (OSError, RuntimeError, sqlite3.Error):
        return False
    finally:
        if connection is not None:
            connection.close()
    if any(_workspace_uris_match(raw_uris, repo_root) for (raw_uris,) in rows):
        return True
    if live_process_allowed and any(
        raw_uris is None
        or (isinstance(raw_uris, str) and raw_uris.strip() in ("", "[]"))
        for (raw_uris,) in rows
    ):
        return _antigravity_process_in_workspace(repo_root)
    return False


def _workspace_uris_match(raw_uris: Any, repo_root: Path) -> bool:
    if not isinstance(raw_uris, str) or not raw_uris:
        return False
    try:
        uris = json.loads(raw_uris)
    except json.JSONDecodeError:
        return False
    if not isinstance(uris, list):
        return False
    return any(_uri_matches_workspace(uri, repo_root) for uri in uris)


def _uri_matches_workspace(uri: Any, repo_root: Path) -> bool:
    if not isinstance(uri, str) or not uri:
        return False
    try:
        parsed = urlparse(uri)
    except ValueError:
        return False
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
        return False
    return _same_workspace(unquote(parsed.path), repo_root)


def _antigravity_transcript(app_root: Path, conversation_id: str) -> Path | None:
    try:
        brain_root = (app_root / "brain").resolve()
        current = brain_root
        for part in (
            conversation_id,
            ".system_generated",
            "logs",
            "transcript.jsonl",
        ):
            current = current / part
            if current.is_symlink():
                return None
        resolved = current.resolve()
        resolved.relative_to(brain_root / conversation_id)
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved if resolved.is_file() else None


def _parse_antigravity_transcript(
    path: Path, repo_root: Path
) -> tuple[RuntimeIdentity, bool]:
    seen_response = False
    latest_raw: Any = None
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if not line.strip():
                    continue
                record = json.loads(line)
                if not isinstance(record, dict):
                    return _UNKNOWN_IDENTITY, True
                if (
                    record.get("type") == "PLANNER_RESPONSE"
                    and record.get("source") == "MODEL"
                    and record.get("status") != "CANCELED"
                ):
                    seen_response = True
                    latest_raw = record.get("model")
    except (OSError, UnicodeError, json.JSONDecodeError):
        return _UNKNOWN_IDENTITY, True
    if not seen_response:
        return _UNKNOWN_IDENTITY, False
    model, effort = _split_antigravity_model(repo_root, latest_raw)
    return RuntimeIdentity(model, UNKNOWN, effort), True


def _split_antigravity_model(repo_root: Path, raw: Any) -> tuple[str, str]:
    from adlc import policy

    token = _token_or_unknown(raw, execution.MODEL_TOKEN)
    if token == UNKNOWN:
        return UNKNOWN, UNKNOWN
    try:
        harness = policy.load(repo_root).harness("antigravity")
    except Exception:  # noqa: BLE001 - policy load failure keeps unsplit token
        harness = None
    if harness is not None and harness.family_of(token) is not None:
        return token, UNKNOWN
    if "-" in token:
        base, suffix = token.rsplit("-", 1)
        efforts = (
            set(harness.efforts) | _ANTIGRAVITY_EFFORTS
            if harness is not None
            else _ANTIGRAVITY_EFFORTS
        )
        if base and suffix in efforts:
            return base, suffix
    return token, UNKNOWN


def resolve_grok_identity(
    repo_root: Path,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    *,
    pid: int | None = None,
) -> tuple[RuntimeIdentity, bool]:
    """Return the current Grok session identity and whether evidence was supplied.

    Uses ``ADLC_GROK_SESSION_ID`` when set, else matches the current process's
    ancestor PIDs against ``active_sessions.json`` for ``repo_root``. Reads the
    exact ``sessions/<encoded-cwd>/<session-id>/`` directory and fails closed on
    ambiguous active sessions, symlinked files, or malformed JSON.
    """
    environment = os.environ if environ is None else environ
    try:
        repository = repo_root.resolve()
        grok_root = _grok_root(environment, home)
    except (OSError, RuntimeError, ValueError):
        return _UNKNOWN_IDENTITY, False

    session_id, conflict = _resolve_grok_session_id(
        grok_root, repository, environment, pid=pid
    )
    if conflict:
        return _UNKNOWN_IDENTITY, True
    if not session_id:
        return _UNKNOWN_IDENTITY, False

    session_dir = _grok_session_dir(grok_root, repository, session_id)
    if session_dir is None:
        return _UNKNOWN_IDENTITY, False
    return _parse_grok_session(session_dir, repository, session_id)


def _grok_root(environment: Mapping[str, str], home: Path | None) -> Path:
    configured = environment.get("GROK_HOME", "")
    if isinstance(configured, str) and configured:
        return Path(configured).expanduser().resolve()
    base = (Path.home() if home is None else home).resolve()
    return (base / ".grok").resolve()


def _resolve_grok_session_id(
    grok_root: Path,
    repo_root: Path,
    environment: Mapping[str, str],
    *,
    pid: int | None = None,
) -> tuple[str, bool]:
    explicit_id = environment.get(GROK_SESSION, "")
    if isinstance(explicit_id, str) and explicit_id:
        return (explicit_id, False) if SESSION_ID.fullmatch(explicit_id) else ("", False)

    active_file = grok_root / "active_sessions.json"
    try:
        if active_file.is_symlink() or not active_file.is_file():
            return "", False
        active_file.resolve().relative_to(grok_root)
        entries = json.loads(active_file.read_text(encoding="utf-8"))
    except (OSError, RuntimeError, UnicodeError, ValueError):
        return "", False
    if not isinstance(entries, list):
        return "", False

    candidates: list[tuple[int, str]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        candidate_pid = item.get("pid")
        candidate_id = item.get("session_id")
        if (
            type(candidate_pid) is int
            and candidate_pid > 0
            and isinstance(candidate_id, str)
            and SESSION_ID.fullmatch(candidate_id)
            and _same_workspace(item.get("cwd"), repo_root)
        ):
            candidates.append((candidate_pid, candidate_id))
    if not candidates:
        return "", False

    raw_boundary = environment.get(ANCESTOR_BOUNDARY_PID, "")
    stop_at_pid = (
        int(raw_boundary)
        if isinstance(raw_boundary, str) and raw_boundary.isdigit()
        else 0
    )
    ancestors = _ancestor_pids(pid, stop_at_pid=stop_at_pid)
    matched = {cid for cpid, cid in candidates if cpid in ancestors}
    if len(matched) > 1:
        return "", True
    return (next(iter(matched)), False) if matched else ("", False)


def _ancestor_pids(start_pid: int | None = None, *, stop_at_pid: int = 0) -> set[int]:
    current = os.getpid() if start_pid is None else start_pid
    seen: set[int] = set()
    for _ in range(16):
        if (
            current <= 1
            or current in seen
            or (stop_at_pid > 0 and current == stop_at_pid)
        ):
            break
        seen.add(current)
        if start_pid is None and current == os.getpid():
            current = os.getppid()
            continue
        try:
            result = subprocess.run(
                ["ps", "-o", "ppid=", "-p", str(current)],
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            break
        raw = result.stdout.strip()
        if result.returncode != 0 or not raw.isdigit():
            break
        current = int(raw)
    return seen


def _grok_session_dir(
    grok_root: Path, repo_root: Path, session_id: str
) -> Path | None:
    try:
        sessions_root = (grok_root / "sessions").resolve()
        encoded_cwd = quote(str(repo_root), safe="")
        current = sessions_root
        for part in (encoded_cwd, session_id):
            current = current / part
            if current.is_symlink():
                return None
        resolved = current.resolve()
        resolved.relative_to(sessions_root / encoded_cwd)
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved if resolved.is_dir() else None


def _read_grok_json_object(session_dir: Path, name: str) -> tuple[dict[str, Any] | None, bool]:
    path = session_dir / name
    try:
        if path.is_symlink():
            return None, True
        if not path.exists():
            return None, False
        if not path.is_file():
            return None, True
        path.resolve().relative_to(session_dir)
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, RuntimeError, UnicodeError, ValueError):
        return None, True
    if not isinstance(parsed, dict):
        return None, True
    return parsed, False


def _parse_grok_session(
    session_dir: Path, repo_root: Path, session_id: str
) -> tuple[RuntimeIdentity, bool]:
    summary, bad_summary = _read_grok_json_object(session_dir, "summary.json")
    context, bad_context = _read_grok_json_object(session_dir, "prompt_context.json")
    if bad_summary or bad_context:
        return _UNKNOWN_IDENTITY, True

    checked_dirs = [
        value
        for value in (
            context.get("working_directory") if context else None,
            summary.get("git_root_dir") if summary else None,
        )
        if value is not None
    ]
    if not checked_dirs or not all(
        _same_workspace(directory, repo_root) for directory in checked_dirs
    ):
        return _UNKNOWN_IDENTITY, False

    events_path = session_dir / "events.jsonl"
    seen_turn = False
    turn_raw_model: Any = None
    try:
        if events_path.is_symlink():
            return _UNKNOWN_IDENTITY, True
        if events_path.exists():
            if not events_path.is_file():
                return _UNKNOWN_IDENTITY, True
            events_path.resolve().relative_to(session_dir)
            with events_path.open(encoding="utf-8") as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    record = json.loads(line)
                    if not isinstance(record, dict):
                        return _UNKNOWN_IDENTITY, True
                    if record.get("type") != "turn_started":
                        continue
                    recorded_id = record.get("session_id")
                    if recorded_id is not None and recorded_id != session_id:
                        return _UNKNOWN_IDENTITY, True
                    if record.get("session_relationship") in (None, "primary"):
                        seen_turn = True
                        turn_raw_model = record.get("model_id")
    except (OSError, RuntimeError, UnicodeError, ValueError):
        return _UNKNOWN_IDENTITY, True

    summary_has_identity = summary is not None and (
        "current_model_id" in summary or "reasoning_effort" in summary
    )
    if not seen_turn and not summary_has_identity:
        return _UNKNOWN_IDENTITY, False

    summary_model = (
        _token_or_unknown(summary.get("current_model_id"), execution.MODEL_TOKEN)
        if summary is not None
        else UNKNOWN
    )
    summary_effort = (
        _token_or_unknown(summary.get("reasoning_effort"), execution.MODEL_TOKEN)
        if summary is not None
        else UNKNOWN
    )
    if seen_turn:
        model = _token_or_unknown(turn_raw_model, execution.MODEL_TOKEN)
        if model == UNKNOWN:
            return _UNKNOWN_IDENTITY, True
        effort = summary_effort if summary_model in (UNKNOWN, model) else UNKNOWN
        return RuntimeIdentity(model, UNKNOWN, effort), True

    if summary_model == UNKNOWN:
        return _UNKNOWN_IDENTITY, True
    return RuntimeIdentity(summary_model, UNKNOWN, summary_effort), True


@dataclass(frozen=True, slots=True)
class _DatabaseEvidence:
    identity: RuntimeIdentity
    rollout_paths: tuple[Path, ...]
    conflict: bool = False


def resolve_codex_identity(
    repo_root: Path,
    environ: Mapping[str, str] | None = None,
    codex_root: Path | None = None,
) -> tuple[RuntimeIdentity, bool]:
    """Return the current Codex identity and whether evidence was supplied.

    The resolver fails closed.
    Missing, ambiguous, conflicting, or workspace-mismatched evidence does not
    become a guess and does not require a question to the user.
    """

    environment = os.environ if environ is None else environ
    thread_id = environment.get("CODEX_THREAD_ID", "")
    if not isinstance(thread_id, str) or not SESSION_ID.fullmatch(thread_id):
        return _UNKNOWN_IDENTITY, False

    try:
        repository = repo_root.resolve()
        codex = _codex_root(environment, codex_root)
    except (OSError, RuntimeError):
        return _UNKNOWN_IDENTITY, False

    database = _read_databases(codex, repository, thread_id)
    if database.conflict:
        return _UNKNOWN_IDENTITY, True
    if _complete(database.identity):
        return database.identity, True

    rollout, supplied = _read_exact_rollout(
        codex,
        repository,
        thread_id,
        database.rollout_paths,
    )
    return _merge(
        database.identity, rollout
    ), supplied or database.identity != _UNKNOWN_IDENTITY


def _codex_root(environment: Mapping[str, str], explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit.resolve()
    configured = environment.get("CODEX_HOME", "")
    if isinstance(configured, str) and configured:
        return Path(configured).expanduser().resolve()
    return (Path.home() / ".codex").resolve()


def _read_databases(
    codex_root: Path, repo_root: Path, thread_id: str
) -> _DatabaseEvidence:
    try:
        databases = sorted(codex_root.glob("state_*.sqlite"))
    except OSError:
        return _DatabaseEvidence(_UNKNOWN_IDENTITY, ())

    identities: list[RuntimeIdentity] = []
    rollout_paths: list[Path] = []
    for database in databases:
        rows = _query_thread(database, thread_id)
        for model, provider, effort, cwd, rollout_path in rows:
            if not _same_workspace(cwd, repo_root):
                continue
            identities.append(
                RuntimeIdentity(
                    _token_or_unknown(model, execution.MODEL_TOKEN),
                    _token_or_unknown(provider, execution.SOURCE_TOKEN),
                    _token_or_unknown(effort, execution.MODEL_TOKEN),
                )
            )
            if isinstance(rollout_path, str) and rollout_path:
                rollout_paths.append(Path(rollout_path))

    identity, conflict = _combine_identities(identities)
    return _DatabaseEvidence(identity, tuple(rollout_paths), conflict)


def _query_thread(database: Path, thread_id: str) -> list[tuple[Any, ...]]:
    connection: sqlite3.Connection | None = None
    try:
        uri = f"{database.resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=1.0)
        connection.execute("PRAGMA query_only = ON")
        return connection.execute(
            """
            SELECT model, model_provider, reasoning_effort, cwd, rollout_path
            FROM threads
            WHERE id = ?
            """,
            (thread_id,),
        ).fetchall()
    except (OSError, sqlite3.Error):
        return []
    finally:
        if connection is not None:
            connection.close()


def _read_exact_rollout(
    codex_root: Path,
    repo_root: Path,
    thread_id: str,
    recorded_paths: tuple[Path, ...],
) -> tuple[RuntimeIdentity, bool]:
    candidates = _rollout_candidates(codex_root, thread_id, recorded_paths)
    if len(candidates) != 1:
        return _UNKNOWN_IDENTITY, bool(candidates)
    return _parse_rollout(candidates[0], repo_root, thread_id)


def _rollout_candidates(
    codex_root: Path, thread_id: str, recorded_paths: tuple[Path, ...]
) -> tuple[Path, ...]:
    try:
        sessions = (codex_root / "sessions").resolve()
    except (OSError, RuntimeError):
        return ()

    exact_name = re.compile(rf"^rollout-.*-{re.escape(thread_id)}\.jsonl$")
    candidates: set[Path] = set()
    for recorded in recorded_paths:
        candidate = _safe_rollout(recorded, sessions, exact_name)
        if candidate is not None:
            candidates.add(candidate)

    if not candidates:
        try:
            discovered = sessions.glob(f"**/rollout-*-{thread_id}.jsonl")
            for path in discovered:
                candidate = _safe_rollout(path, sessions, exact_name)
                if candidate is not None:
                    candidates.add(candidate)
        except OSError:
            return ()
    return tuple(sorted(candidates))


def _safe_rollout(
    path: Path, sessions_root: Path, exact_name: re.Pattern[str]
) -> Path | None:
    if not path.is_absolute() or not exact_name.fullmatch(path.name):
        return None
    try:
        resolved = path.resolve()
        resolved.relative_to(sessions_root)
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved if resolved.is_file() else None


def _parse_rollout(
    path: Path, repo_root: Path, thread_id: str
) -> tuple[RuntimeIdentity, bool]:
    providers: set[str] = set()
    matched_session = False
    latest_context: dict[str, Any] | None = None
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                record = json.loads(line)
                if not isinstance(record, dict):
                    return _UNKNOWN_IDENTITY, matched_session
                payload = record.get("payload")
                if not isinstance(payload, dict):
                    continue
                if record.get("type") == "session_meta":
                    if payload.get("id") != thread_id:
                        continue
                    if not _same_workspace(payload.get("cwd"), repo_root):
                        continue
                    matched_session = True
                    provider = _token_or_unknown(
                        payload.get("model_provider"), execution.SOURCE_TOKEN
                    )
                    if provider != UNKNOWN:
                        providers.add(provider)
                elif record.get("type") == "turn_context" and _same_workspace(
                    payload.get("cwd"), repo_root
                ):
                    latest_context = payload
    except (OSError, UnicodeError, json.JSONDecodeError):
        return _UNKNOWN_IDENTITY, matched_session

    if not matched_session or latest_context is None or len(providers) > 1:
        return _UNKNOWN_IDENTITY, matched_session and bool(providers or latest_context)
    provider = next(iter(providers), UNKNOWN)
    context_provider = _token_or_unknown(
        latest_context.get("model_provider"), execution.SOURCE_TOKEN
    )
    if context_provider != UNKNOWN:
        if provider != UNKNOWN and provider != context_provider:
            return _UNKNOWN_IDENTITY, True
        provider = context_provider
    return RuntimeIdentity(
        _token_or_unknown(latest_context.get("model"), execution.MODEL_TOKEN),
        provider,
        _token_or_unknown(latest_context.get("effort"), execution.MODEL_TOKEN),
    ), True


def _same_workspace(value: Any, repo_root: Path) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        return Path(value).resolve() == repo_root
    except (OSError, RuntimeError, ValueError):
        return False


def _token_or_unknown(value: Any, pattern: re.Pattern[str]) -> str:
    """Keep only the bounded identifier tokens lifecycle records permit."""
    return value if isinstance(value, str) and pattern.fullmatch(value) else UNKNOWN


def _complete(identity: RuntimeIdentity) -> bool:
    return UNKNOWN not in (identity.model, identity.provider, identity.effort)


def _combine_identities(
    identities: list[RuntimeIdentity],
) -> tuple[RuntimeIdentity, bool]:
    if not identities:
        return _UNKNOWN_IDENTITY, False
    values = (
        {identity.model for identity in identities if identity.model != UNKNOWN},
        {identity.provider for identity in identities if identity.provider != UNKNOWN},
        {identity.effort for identity in identities if identity.effort != UNKNOWN},
    )
    if any(len(field) > 1 for field in values):
        return _UNKNOWN_IDENTITY, True
    return (
        RuntimeIdentity(
            next(iter(values[0]), UNKNOWN),
            next(iter(values[1]), UNKNOWN),
            next(iter(values[2]), UNKNOWN),
        ),
        False,
    )


def _merge(primary: RuntimeIdentity, fallback: RuntimeIdentity) -> RuntimeIdentity:
    merged: list[str] = []
    primary_values = (primary.model, primary.provider, primary.effort)
    fallback_values = (fallback.model, fallback.provider, fallback.effort)
    for first, second in zip(primary_values, fallback_values, strict=True):
        if first != UNKNOWN and second != UNKNOWN and first != second:
            return _UNKNOWN_IDENTITY
        merged.append(first if first != UNKNOWN else second)
    return RuntimeIdentity(*merged)
