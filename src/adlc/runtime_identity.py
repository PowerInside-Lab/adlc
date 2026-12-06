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
its transcript carries the model of every assistant turn; both are
undocumented, so that reader matches the exact session and the exact fields and
otherwise fails closed to the next source.

This module does not use ``CODEX_SESSION_ID`` or a newest-file heuristic.
Both can select the root or a guardian instead of the agent that runs ADLC.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from adlc import execution

UNKNOWN = "unknown"

_THREAD_ID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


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

_SESSION_ID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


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
) -> Resolved:
    """The effective identity for ``tool``, in the policy's resolver order.

    Each of ``model`` and ``effort`` takes the first source that supplies it:
    the session measurement, the driver's launch values, then the explicit
    arguments. The provider always comes from the policy's family mapping; a
    measured Codex provider that disagrees with it leaves ``unknown``.
    """
    from adlc import policy

    environment = os.environ if environ is None else environ
    measured, measured_provider = _measured(
        repo_root, tool, environment, codex_root=codex_root, home=home
    )
    launched = _launched(tool, environment)
    stated = explicit or _UNKNOWN_IDENTITY
    model, model_source = _first(
        (measured.model, "measured"),
        (launched.model, "launch"),
        (stated.model, "argument"),
    )
    effort, effort_source = _first(
        (measured.effort, "measured"),
        (launched.effort, "launch"),
        (stated.effort, "argument"),
    )
    try:
        table = policy.load(repo_root)
        provider = table.provider_of(tool, model) if model != UNKNOWN else UNKNOWN
    except Exception:  # noqa: BLE001 - a missing policy leaves the provider unknown
        provider = UNKNOWN
    if (
        measured_provider != UNKNOWN
        and provider != UNKNOWN
        and measured_provider != provider
    ):
        provider = UNKNOWN
    sources = {model_source, effort_source} - {"unknown"}
    source = ", ".join(sorted(sources)) if sources else "unknown"
    return Resolved(RuntimeIdentity(model, provider, effort), source)


def _first(*pairs: tuple[str, str]) -> tuple[str, str]:
    for value, source in pairs:
        if value != UNKNOWN:
            return value, source
    return UNKNOWN, "unknown"


def _measured(
    repo_root: Path,
    tool: str,
    environment: Mapping[str, str],
    *,
    codex_root: Path | None,
    home: Path | None,
) -> tuple[RuntimeIdentity, str]:
    """The session's own evidence, and the provider it states when it does."""
    if tool == "codex":
        identity = resolve_codex_identity(repo_root, environment, codex_root)
        return identity, identity.provider
    if tool == "claude-code":
        return resolve_claude_code_identity(repo_root, environment, home), UNKNOWN
    return _UNKNOWN_IDENTITY, UNKNOWN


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
    if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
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
    if not isinstance(thread_id, str) or not _THREAD_ID.fullmatch(thread_id):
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


@dataclass(frozen=True, slots=True)
class _DatabaseEvidence:
    identity: RuntimeIdentity
    rollout_paths: tuple[Path, ...]
    conflict: bool = False


def resolve_codex_identity(
    repo_root: Path,
    environ: Mapping[str, str] | None = None,
    codex_root: Path | None = None,
) -> RuntimeIdentity:
    """Return the current Codex identity, or honest ``unknown`` values.

    The resolver fails closed.
    Missing, ambiguous, conflicting, or workspace-mismatched evidence does not
    become a guess and does not require a question to the user.
    """

    environment = os.environ if environ is None else environ
    thread_id = environment.get("CODEX_THREAD_ID", "")
    if not isinstance(thread_id, str) or not _THREAD_ID.fullmatch(thread_id):
        return _UNKNOWN_IDENTITY

    try:
        repository = repo_root.resolve()
        codex = _codex_root(environment, codex_root)
    except (OSError, RuntimeError):
        return _UNKNOWN_IDENTITY

    database = _read_databases(codex, repository, thread_id)
    if database.conflict:
        return _UNKNOWN_IDENTITY
    if _complete(database.identity):
        return database.identity

    rollout = _read_exact_rollout(
        codex,
        repository,
        thread_id,
        database.rollout_paths,
    )
    return _merge(database.identity, rollout)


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
) -> RuntimeIdentity:
    candidates = _rollout_candidates(codex_root, thread_id, recorded_paths)
    if len(candidates) != 1:
        return _UNKNOWN_IDENTITY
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


def _parse_rollout(path: Path, repo_root: Path, thread_id: str) -> RuntimeIdentity:
    providers: set[str] = set()
    matched_session = False
    latest_context: dict[str, Any] | None = None
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                record = json.loads(line)
                if not isinstance(record, dict):
                    return _UNKNOWN_IDENTITY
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
        return _UNKNOWN_IDENTITY

    if not matched_session or latest_context is None or len(providers) > 1:
        return _UNKNOWN_IDENTITY
    provider = next(iter(providers), UNKNOWN)
    context_provider = _token_or_unknown(
        latest_context.get("model_provider"), execution.SOURCE_TOKEN
    )
    if context_provider != UNKNOWN:
        if provider != UNKNOWN and provider != context_provider:
            return _UNKNOWN_IDENTITY
        provider = context_provider
    return RuntimeIdentity(
        _token_or_unknown(latest_context.get("model"), execution.MODEL_TOKEN),
        provider,
        _token_or_unknown(latest_context.get("effort"), execution.MODEL_TOKEN),
    )


def _same_workspace(value: Any, repo_root: Path) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        return Path(value).resolve() == repo_root
    except (OSError, RuntimeError):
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
