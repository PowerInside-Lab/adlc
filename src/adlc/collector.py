"""The verified usage collector: the token counts of one run, measured.

An `agent` execution row carries the usage of one agent invocation, and only
this module states it: usage comes from the measured runtime boundary, so a
count a command argument declared would be a claim, not a measurement
(`SKILL.md`, "Record"; `references/record-protocol.md`, p7-agent-usage).

Each reader accepts only its own session's evidence, in `runtime_identity`'s
fail-closed style, and never selects a file by directory, time, or recency:

- Claude Code: the exact `CLAUDE_CODE_SESSION_ID` transcript, summing the
  session's own assistant turns inside the run's window, each API response
  once (the transcript writes one record per content block, all carrying that
  response's usage).
- Codex: the exact `CODEX_THREAD_ID` rollout, the difference of its cumulative
  token counts across the window.
- A headless critic whose session state is not readable in-session: its own
  stream log, read by the driver at acceptance. Grok and Antigravity supply
  terminal totals.

The same exact Claude Code and Codex logs state the context in use of each
model call, which the phase boundary's context check reads (`context_check`).

A source that cannot be verified yields None. Its run then has no row or a row
without `usage`, so absent usage stays visible as unavailable, never zero. A
measure one source does not state is None inside a row that others fill. The
record keeps counts, model tokens, the digest of the session identity, and the
saved start: no identity, no prompt, and no text.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from adlc import SESSION_ID, SESSION_VARIABLES, execution, policy, runtime_identity

#: One `usage` map of an agent row, keyed by `execution.USAGE_KEYS`.
Usage = dict[str, Any]


def session_usage(
    root: Path,
    tool: str,
    started: str,
    ended: str,
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    codex_root: Path | None = None,
) -> Usage | None:
    """This session's usage between two record instants, both included; None
    when the harness's own state cannot state it."""
    environment = os.environ if environ is None else environ
    if tool == "claude-code":
        path = runtime_identity.claude_transcript(root, environment, home)
        found = _claude_turns(path, environment, started, ended) if path else None
    elif tool == "codex":
        path = runtime_identity.codex_rollout(root, environment, codex_root)
        found = _codex_window(path, started, ended) if path else None
    else:
        found = None
    if found is None:
        return None
    counts, served = found
    return _usage(
        policy.load(root), tool, counts, served, _launched_model(tool, environment)
    )


NO_READER = "the harness has no critic log reader"
UNREADABLE_LOG = "the critic log cannot be read"
NO_RESULT = "the log holds no complete result"
NO_TOKEN_COUNT = "the log states no token count"
BROKEN_SUBSET = "the token counts break a subset rule"


def log_usage(root: Path, tool: str, log: Path) -> tuple[Usage | None, str]:
    """A headless critic's usage from its own stream log, with the reason when None.

    Only a harness whose session state `session_usage` cannot read has a log
    reader here: Claude Code and Codex rows are written in-session by the
    completion, and the log would state the same run a second time.
    The reason is one of the fixed constants above and is empty with usage:
    it is published as an observation, so it never carries log text.
    """
    reader = LOG_READERS.get(tool)
    if reader is None:
        return None, NO_READER
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, UNREADABLE_LOG
    found = reader(text)
    if found is None:
        return None, NO_RESULT
    counts, served, requested = found
    if all(counts.get(key) is None for key in execution.USAGE_MEASURES):
        return None, NO_TOKEN_COUNT
    usage = _usage(policy.load(root), tool, counts, served, requested)
    return (usage, "") if usage is not None else (None, BROKEN_SUBSET)


def stream_facts(tool: str, log: Path) -> tuple[int, str]:
    """What the Antigravity parser finds in a critic log beside its usage:
    the lines it ignored, and the session identity it proved, or ""."""
    if tool != "antigravity":
        return 0, ""
    try:
        found = antigravity_result(log.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return 0, ""
    return found.skipped, found.session


# --- the sources -----------------------------------------------------------------


def _is_claude_synthetic_message(
    record: Mapping[str, Any], message: Mapping[str, Any]
) -> bool:
    """True for Claude Code's local synthetic or explicit zero-token API error rows."""
    if message.get("model") == "<synthetic>":
        return True
    if record.get("isApiErrorMessage") is not True:
        return False
    usage = message.get("usage")
    if not isinstance(usage, Mapping):
        return False
    return all(
        _count(usage.get(key)) == 0
        for key in (
            "input_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
            "output_tokens",
        )
    )


def _claude_turns(
    path: Path, environ: Mapping[str, str], started: str, ended: str
) -> tuple[dict[str, int | None], str | None] | None:
    session = environ.get("CLAUDE_CODE_SESSION_ID", "")
    responses: dict[str, tuple[str, dict[str, Any]]] = {}
    for record in _json_lines(path):
        if record.get("type") != "assistant" or record.get("isSidechain") is True:
            continue
        if record.get("sessionId") != session:
            continue
        if not _inside(record.get("timestamp"), started, ended):
            continue
        message = record.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
            continue
        if _is_claude_synthetic_message(record, message):
            continue
        identifier = message.get("id")
        if isinstance(identifier, str):
            responses.setdefault(
                identifier, (str(message.get("model") or ""), message["usage"])
            )
    if not responses:
        return None
    usages = [usage for _model, usage in responses.values()]
    details = [usage.get("output_tokens_details") or {} for usage in usages]
    counts = {
        "input_tokens": _total(
            usages,
            lambda u: _sum_of(
                u,
                "input_tokens",
                "cache_creation_input_tokens",
                "cache_read_input_tokens",
            ),
        ),
        "cached_input_tokens": _total(
            usages, lambda u: _count(u.get("cache_read_input_tokens"))
        ),
        "output_tokens": _total(usages, lambda u: _count(u.get("output_tokens"))),
        "reasoning_tokens": _total(details, lambda d: _count(d.get("thinking_tokens"))),
        "model_api_seconds": None,
    }
    models = {model for model, _usage in responses.values()}
    return counts, (models.pop() if len(models) == 1 else None)


def _codex_window(
    path: Path, started: str, ended: str
) -> tuple[dict[str, int | None], str | None] | None:
    """The cumulative counts at the window's end minus those before its start.

    Each count event inside the window is attributed to the context in effect
    when it was written — a thread states its context when a turn starts,
    which can precede the run's `begin` — and the served model is stated only
    when one model produced every token the window added, as the Claude Code
    reader does; a context that produced no count names nothing.
    """
    before: dict[str, Any] | None = None
    last: dict[str, Any] | None = None
    context: str | None = None
    contributing: set[str | None] = set()
    for record in _json_lines(path):
        payload = record.get("payload")
        instant = _second(record.get("timestamp"))
        if not isinstance(payload, dict) or instant is None or instant > ended:
            continue
        if record.get("type") == "turn_context":
            model = payload.get("model")
            context = model if isinstance(model, str) else None
        if payload.get("type") != "token_count":
            continue
        info = payload.get("info")
        total = info.get("total_token_usage") if isinstance(info, dict) else None
        if not isinstance(total, dict):
            continue
        if instant < started:
            before = total
            continue
        if total != (last if last is not None else before):
            contributing.add(context)
        last = total
    if last is None:
        return None
    served = next(iter(contributing)) if len(contributing) == 1 else None
    keys = {
        "input_tokens": "input_tokens",
        "cached_input_tokens": "cached_input_tokens",
        "output_tokens": "output_tokens",
        "reasoning_tokens": "reasoning_output_tokens",
    }
    counts: dict[str, int | None] = {"model_api_seconds": None}
    for name, key in keys.items():
        end, start = _count(last.get(key)), _count((before or {}).get(key, 0))
        counts[name] = end - start if end is not None and start is not None else None
    return counts, served


def _stream_json_log(
    text: str,
) -> tuple[dict[str, int | None], str | None, str | None] | None:
    """The totals of a stream-json log's final `result` event."""
    requested: str | None = None
    result: dict[str, Any] | None = None
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            model = event.get("model")
            requested = model if isinstance(model, str) else requested
        elif event.get("type") == "result":
            result = event
    if result is None:
        return None
    usage = result.get("usage")
    if not isinstance(usage, dict):
        return dict.fromkeys(execution.USAGE_MEASURES), None, requested
    milliseconds = result.get("duration_api_ms")
    served_models = result.get("modelUsage")
    served = (
        next(iter(served_models))
        if isinstance(served_models, dict) and len(served_models) == 1
        else None
    )
    counts: dict[str, Any] = {
        "input_tokens": _sum_of(
            usage,
            "input_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
        ),
        "cached_input_tokens": _count(usage.get("cache_read_input_tokens")),
        "output_tokens": _count(usage.get("output_tokens")),
        "reasoning_tokens": None,
        "model_api_seconds": (
            round(milliseconds / 1000, 3) if _count(milliseconds) is not None else None
        ),
    }
    return counts, served, requested


def _json_events(text: str) -> tuple[list[tuple[str, Any]], int]:
    """The non-blank lines that parse as JSON, and the count of those that do not.

    A harness joins its child processes' stderr into the log, so a plain-text
    line can sit beside the structured events. It proves nothing: the events
    alone must still form a complete, successful stream.
    """
    events: list[tuple[str, Any]] = []
    skipped = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            events.append((line, json.loads(line)))
        except (json.JSONDecodeError, RecursionError):
            skipped += 1
    return events, skipped


@dataclass(frozen=True)
class AntigravityResult:
    """Completion evidence is independent of optional token measurements.

    Only a stream without an error proves `session`, the one identity that
    each of its events states."""

    error: str = ""
    requested: str | None = None
    counts: dict[str, int | None] | None = None
    skipped: int = 0
    session: str = ""


def antigravity_result(
    text: str, model: str = "", effort: str = ""
) -> AntigravityResult:
    """Check one print-mode conversation against the saved launch selection.

    Selected init metadata is requested identity. It proves no served model.
    Diagnostics cannot authorize lifecycle completion: only the structured
    events can, and a line that is not JSON is skipped and counted.
    """
    events, skipped = _json_events(text)
    return replace(_antigravity_events(events, model, effort), skipped=skipped)


def _antigravity_events(
    events: list[tuple[str, Any]], model: str, effort: str
) -> AntigravityResult:
    session = ""
    requested = None
    result = None
    terminal_line = ""
    pending_requests: set[int] = set()
    initialized = False
    for line, event in events:
        if not isinstance(event, dict):
            return AntigravityResult(error="Antigravity emitted a non-object event")
        kind = event.get("event")
        payload = event.get(kind) if isinstance(kind, str) else None
        if kind not in ("init", "step_update", "result") or not isinstance(
            payload, dict
        ):
            return AntigravityResult(
                error="Antigravity emitted an unsupported or malformed event"
            )
        identifier = payload.get("conversation_id", event.get("conversation_id"))
        if (
            not isinstance(identifier, str)
            or not identifier
            or (session and identifier != session)
        ):
            return AntigravityResult(
                error="Antigravity conversation identity is missing or conflicting"
            )
        if event.get("conversation_id", identifier) != identifier:
            return AntigravityResult(
                error="Antigravity envelope and payload conversation identities conflict"
            )
        session = identifier
        if result is not None:
            if line == terminal_line:
                continue
            return AntigravityResult(
                error="Antigravity emitted an event after its terminal result"
            )
        if kind == "init":
            if initialized:
                return AntigravityResult(
                    error="Antigravity emitted conflicting init events"
                )
            initialized = True
            requested = payload.get("model")
            if requested is not None:
                if not isinstance(
                    requested, str
                ) or not execution.MODEL_TOKEN.fullmatch(requested):
                    return AntigravityResult(
                        error="Antigravity reported a malformed requested model"
                    )
                if model and requested != f"{model}-{effort}":
                    return AntigravityResult(
                        error="Antigravity requested model/effort conflicts with the saved launch"
                    )
        elif not initialized:
            return AntigravityResult(
                error="Antigravity emitted no initial configuration"
            )
        elif kind == "result":
            if payload.get("status") != "SUCCESS" or payload.get("error"):
                return AntigravityResult(
                    error="Antigravity terminal result is not SUCCESS"
                )
            result = payload
            terminal_line = line
        else:
            step = payload.get("step_index")
            tool_info = payload.get("tool_info")
            tool_error = tool_info.get("error") if isinstance(tool_info, dict) else None
            if payload.get("state") == "WAITING_FOR_PERMISSION" or payload.get(
                "step_type"
            ) in (
                "ask_permission",
                "permission_request",
                "trust_request",
                "authentication_request",
            ):
                if type(step) is not int or step < 0:
                    return AntigravityResult(
                        error="Antigravity request identity is missing"
                    )
                pending_requests.add(step)
            if (
                type(step) is int
                and payload.get("state") == "DONE"
                and not payload.get("error")
                and not tool_error
            ):
                pending_requests.discard(step)
    if pending_requests:
        return AntigravityResult(
            error="Antigravity has an unanswered permission, trust, or authentication request"
        )
    if result is None:
        return AntigravityResult(error="Antigravity emitted no terminal result")
    usage = result.get("usage")
    if not isinstance(usage, dict):
        return AntigravityResult(
            requested=requested,
            counts=dict.fromkeys(execution.USAGE_MEASURES),
            session=session,
        )
    counts = {
        # Antigravity's `input_tokens` does not include its cache reads.
        "input_tokens": _sum_of(usage, "input_tokens", "cache_read_tokens"),
        "cached_input_tokens": _count(usage.get("cache_read_tokens")),
        "output_tokens": _count(usage.get("output_tokens")),
        "reasoning_tokens": _count(usage.get("thinking_tokens")),
        "model_api_seconds": None,
    }
    return AntigravityResult(requested=requested, counts=counts, session=session)


def _antigravity_log(
    text: str,
) -> tuple[dict[str, int | None], str | None, str | None] | None:
    result = antigravity_result(text)
    if result.error or result.counts is None:
        return None
    return result.counts, None, result.requested


#: The critic logs the driver reads, by harness. Their session usage is not
#: readable in-session, so each reader measures its own attributable events.
LOG_READERS: dict[
    str,
    Callable[[str], tuple[dict[str, int | None], str | None, str | None] | None],
] = {
    "grok": _stream_json_log,
    "antigravity": _antigravity_log,
}


# --- the row -----------------------------------------------------------------------


def own_session(tool: str, environ: Mapping[str, str] | None = None) -> str:
    """The session identity `session_usage` finds this session's log with."""
    environment = os.environ if environ is None else environ
    return environment.get(SESSION_VARIABLES.get(tool, ""), "")


def session_digest(tool: str, identity: str) -> str:
    """The digest of the identity of one `tool` session, "" when not known.

    It has no salt and hashes nothing but the identity, so a session has the
    same digest after a resume and on every computer. A Claude Code or Codex
    identity is a UUID: its letter case has no meaning, and its random bits
    are too many to find it from its digest by trial. Another harness has its
    own format, so its identity is hashed exactly as its stream states it: a
    change of letter case can join two sessions.
    Sixteen hexadecimal characters hold 64 bits: among 5,000 sessions, the
    probability that any two share a digest is below one in a billion. All
    records together held 4,201 agent rows on 2026-12-01.
    """
    if tool in SESSION_VARIABLES:
        if not SESSION_ID.fullmatch(identity):
            return ""
        identity = identity.lower()
    if not identity:
        return ""
    # A JSON string can hold half of a surrogate pair, which strict UTF-8 refuses.
    return hashlib.sha256(identity.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def append_row(
    record: dict[str, Any],
    *,
    started: str,
    ended: str,
    ref: str,
    source: str,
    usage: Usage | None,
    session: str = "",
    start: Mapping[str, str] | None = None,
) -> None:
    """Append one closed `agent` row; `usage` is left out when none was measured.

    The ref names the one run the row belongs to — `entry-<seq>`,
    `pass-<seq>`, or `wait-<seq>` for a presentation — so the timeline can
    attribute every row to exactly one run. `session` is the identity, and
    the row holds only its digest; `start` is the assignment's saved start
    (`coordination.Assignment.start_fact`).
    """
    from adlc import state  # `state` reaches the renderer, which reads rows

    digest = session_digest(source, session)
    record.setdefault("execution", []).append(
        {
            "seq": state.next_seq(record),
            "kind": "agent",
            "started": started,
            "ended": ended,
            "ref": ref,
            "source": source,
            **({"usage": usage} if usage is not None else {}),
            **({"session_digest": digest} if digest else {}),
            **(start or {}),
        }
    )


def append_coordinator_row(
    record: dict[str, Any],
    *,
    started: str,
    ended: str,
    ref: str,
    source: str,
    usage: Usage,
    effort: str = "",
    session: str = "",
) -> bool:
    """Replace a changed session total; report whether the record changed."""
    row = next(
        (
            r
            for r in record.get("execution") or []
            if r.get("kind") == "agent" and r.get("ref") == ref
        ),
        None,
    )
    if row is None:
        append_row(
            record,
            started=started,
            ended=ended,
            ref=ref,
            source=source,
            usage=usage,
            session=session,
        )
        if effort:
            record["execution"][-1]["effort"] = effort
        return True
    measured = dict(started=started, ended=ended, source=source, usage=usage)
    if effort:
        measured["effort"] = effort
    if digest := session_digest(source, session):
        measured["session_digest"] = digest
    if all(row.get(key) == value for key, value in measured.items()):
        return False
    row.update(measured)
    return True


def _usage(
    table: policy.Policy,
    tool: str,
    counts: Mapping[str, Any],
    served: str | None,
    requested: str | None,
) -> Usage | None:
    """The record's `usage` map, or None when the counts break a subset rule:
    a source whose cached share exceeds its input is not the source these
    readers were verified against."""
    served = _token(served)
    provider = table.provider_of(tool, served) if served else policy.UNKNOWN
    usage: Usage = {
        "provider": None if provider == policy.UNKNOWN else provider,
        "requested_model": _token(requested),
        "served_model": served,
        **{key: counts.get(key) for key in execution.USAGE_MEASURES},
    }
    for part, whole in execution.USAGE_SUBSETS:
        inner, outer = usage.get(part), usage.get(whole)
        if isinstance(inner, int) and isinstance(outer, int) and inner > outer:
            return None
    if all(usage[key] is None for key in execution.USAGE_MEASURES):
        return None
    return {key: usage[key] for key in execution.USAGE_KEYS}


def _launched_model(tool: str, environ: Mapping[str, str]) -> str | None:
    """The model the driver launched this worker with, when it launched this tool."""
    if environ.get(runtime_identity.LAUNCH_TOOL) != tool:
        return None
    return _token(environ.get(runtime_identity.LAUNCH_MODEL))


def _token(value: Any) -> str | None:
    if isinstance(value, str) and execution.MODEL_TOKEN.fullmatch(value):
        return value
    return None


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _sum_of(usage: Mapping[str, Any], *keys: str) -> int | None:
    values = [_count(usage.get(key)) for key in keys]
    return None if any(v is None for v in values) else sum(v for v in values if v)


def _total(items: list[Any], read: Callable[[Any], int | None]) -> int | None:
    """The sum over every item, or None when one of them cannot state it."""
    values = [read(item) for item in items]
    return None if any(v is None for v in values) else sum(v for v in values if v)


def _second(value: Any) -> str | None:
    """A transcript timestamp at the record's one-second resolution."""
    if not isinstance(value, str) or len(value) < 19:
        return None
    instant = value[:19] + "Z"
    return instant if execution.INSTANT.match(instant) else None


def _inside(value: Any, started: str, ended: str) -> bool:
    instant = _second(value)
    return instant is not None and started <= instant <= ended


def _json_lines(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict):
                    records.append(record)
    except (OSError, UnicodeError):
        return []
    return records


def transcript_usage(
    path: Path,
    session: str,
    *,
    table: policy.Policy,
    requested_model: str,
    counted: set[str] | None = None,
) -> dict[str, Any]:
    """Measure one exact session, counting each complete response id once.

    Whole-session totals include late lines and split content blocks without
    depending on collection times or a saved transcript position. `counted`
    holds the response ids an earlier session of the same coordinator
    already counted; they are left out, and this session's ids join it.
    """
    try:
        data = path.read_bytes()
    except OSError:
        return {"reason": "the registered session transcript is unavailable"}
    complete = data.rfind(b"\n") + 1
    responses: dict[str, tuple[str, dict[str, Any], str]] = {}
    for line in data[:complete].splitlines():
        try:
            entry = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue
        if entry.get("sessionId") != session or entry.get("isSidechain") is True:
            continue
        message = entry.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
            continue
        if _is_claude_synthetic_message(entry, message):
            continue
        identifier = message.get("id")
        instant = _second(entry.get("timestamp"))
        if not isinstance(identifier, str) or instant is None:
            continue
        if counted is not None and identifier in counted:
            continue
        responses.setdefault(
            identifier, (str(message.get("model") or ""), message["usage"], instant)
        )
    if counted is not None:
        counted.update(responses)
    result: dict[str, Any] = {}
    if not responses:
        return result
    usages = [u for _, u, _ in responses.values()]
    counts = {
        "input_tokens": _total(
            usages,
            lambda u: _sum_of(
                u,
                "input_tokens",
                "cache_creation_input_tokens",
                "cache_read_input_tokens",
            ),
        ),
        "cached_input_tokens": _total(
            usages, lambda u: _count(u.get("cache_read_input_tokens"))
        ),
        "output_tokens": _total(usages, lambda u: _count(u.get("output_tokens"))),
        "reasoning_tokens": _total(
            [u.get("output_tokens_details") or {} for u in usages],
            lambda d: _count(d.get("thinking_tokens")),
        ),
        "model_api_seconds": None,
    }
    models = {m for m, _, _ in responses.values()}
    instants = [t for _, _, t in responses.values()]
    result.update(
        usage=_usage(
            table,
            "claude-code",
            counts,
            next(iter(models)) if len(models) == 1 else None,
            requested_model,
        ),
        started=min(instants),
        ended=max(instants),
    )
    return result


def coordinator_usage(
    root: Path,
    session: dict[str, Any],
    *,
    table: policy.Policy,
    home: Path | None = None,
    counted: set[str] | None = None,
) -> dict[str, Any]:
    """Measure the registered actual session on its retained harness and model."""
    identifier = session.get("id")
    unavailable = {"reason": "the registered session usage is unavailable"}
    if not isinstance(identifier, str) or not SESSION_ID.fullmatch(identifier):
        return {"reason": "the native session has not registered its actual id"}
    tool = session.get("tool", "claude-code")
    requested = str(session.get("model") or "")
    if tool == "claude-code":
        path = runtime_identity.claude_transcript(
            root, {"CLAUDE_CODE_SESSION_ID": identifier}, home
        )
        assert path is not None
        measured = transcript_usage(
            path, identifier, table=table, requested_model=requested, counted=counted
        )
        return (
            measured
            if measured.get("usage") is not None or measured.get("reason")
            else unavailable
        )
    if tool == "codex":
        path = runtime_identity.codex_rollout(
            root, {"CODEX_THREAD_ID": identifier}, home / ".codex" if home else None
        )
        if path is None:
            return unavailable
        records = _json_lines(path)
        if not any(
            r.get("type") == "session_meta"
            and isinstance(r.get("payload"), dict)
            and r["payload"].get("id") == identifier
            for r in records
        ):
            return unavailable
        instants = [
            t for r in records if (t := _second(r.get("timestamp"))) is not None
        ]
        if not instants:
            return unavailable
        started, ended = min(instants), max(instants)
        found = _codex_window(path, started, ended)
        if found is None:
            return unavailable
        counts, served = found
    elif tool == "grok":
        try:
            result = subprocess.run(
                ["grok", "usage", identifier],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if result.returncode:
                return unavailable
            data = json.loads(result.stdout)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return unavailable
        if not isinstance(data, dict) or data.get("sessionId") != identifier:
            return unavailable
        totals = data.get("session")
        if not isinstance(totals, dict) or totals.get("usageIsIncomplete"):
            return unavailable
        counts = {
            "input_tokens": _count(totals.get("inputTokens")),
            "cached_input_tokens": _count(totals.get("cachedReadTokens")),
            "output_tokens": _count(totals.get("outputTokens")),
            "reasoning_tokens": _count(totals.get("reasoningTokens")),
            "model_api_seconds": None,
        }
        models = totals.get("modelUsage")
        served = (
            next(iter(models))
            if isinstance(models, dict) and len(models) == 1
            else None
        )
        ended = _second(data.get("updatedAt"))
        started = _second(session.get("started"))
        if started is None or ended is None or started > ended:
            return unavailable
    else:
        return unavailable
    usage = _usage(table, tool, counts, served, requested)
    return (
        dict(usage=usage, started=started, ended=ended)
        if usage is not None
        else unavailable
    )


# --- the context check at a phase boundary --------------------------------------

#: The decisions of a phase boundary (`references/implement.md`): this session
#: begins the next phase, or it reports and a new session takes the rest.
CONTINUE, HAND_OFF = execution.CONTEXT_DECISIONS


@dataclass(frozen=True)
class ContextLog:
    """The model calls of one session log and its context limit, counts only.

    Each call is its instant, its context in use (the input and output tokens
    of that one call), and its segment: the number of compactions before it.
    A call whose usage is zero is no model call.
    """

    calls: tuple[tuple[str, int, int], ...]
    limit: int | None


def context_log(
    root: Path,
    tool: str,
    environ: Mapping[str, str],
    *,
    home: Path | None = None,
    codex_root: Path | None = None,
) -> ContextLog | None:
    """The session log that `environ` names, read; None when no log file is
    located for it.

    The exact locators accept only a valid session id and never select the
    newest file. A located log that states no measurement reads as empty.
    """
    if tool == "claude-code":
        path = runtime_identity.claude_transcript(root, environ, home)
        if path is None or not path.is_file():
            return None
        harness = policy.load(root).harness(tool)
        return _claude_context(
            path,
            environ["CLAUDE_CODE_SESSION_ID"],
            harness.context_limit if harness else 0,
        )
    if tool == "codex":
        path = runtime_identity.codex_rollout(root, environ, codex_root)
        return _codex_context(path) if path is not None else None
    return None


def phase_windows(record: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The window of each done implement entry of `record`: its `started` to
    the end of its phase row, the part of its run that wrote the phase."""
    rows = [
        row
        for row in record.get("execution") or []
        if isinstance(row, dict)
        and row.get("kind") == "phase"
        and isinstance(row.get("ended"), str)
    ]
    windows: list[tuple[str, str]] = []
    for entry in record.get("history") or []:
        if (
            not isinstance(entry, dict)
            or entry.get("stage") != "implement"
            or entry.get("verdict") != "done"
        ):
            continue
        started, finished = entry.get("started"), entry.get("finished")
        if not isinstance(started, str) or not isinstance(finished, str):
            continue
        ends = [
            row["ended"]
            for row in rows
            if row.get("phase") in (entry.get("phases") or [])
            and started <= str(row.get("started") or "")
            and row["ended"] <= finished
        ]
        if ends:
            windows.append((started, max(ends)))
    return windows


def phase_growth(log: ContextLog, began: str, ended: str) -> int:
    """The context that the window from `began` to `ended` added: the sum over
    its segments of the highest context in use minus the first.

    The first segment starts at the context in use at `began`, the latest call
    before the window, and each later segment at the first call after its
    compaction; a window with no call in this log adds nothing. One start and
    one maximum would lose what a phase added after a compaction: 170,000 to
    200,000, a compaction, then 40,000 to 150,000 is a growth of 140,000, not
    30,000.
    """
    inside = [call for call in log.calls if began <= call[0] <= ended]
    if not inside:
        return 0
    before = [call for call in log.calls if call[0] < began]
    growth, segment, first, highest = 0, -1, 0, 0
    for _instant, context, number in (*before[-1:], *inside):
        if number != segment:
            growth += highest - first
            segment, first, highest = number, context, context
        highest = max(highest, context)
    return growth + highest - first


def context_check(
    log: ContextLog | None, windows: Iterable[tuple[str, str]]
) -> dict[str, Any]:
    """The boundary decision: continue when the latest context in use plus the
    largest growth of `windows` is at most the limit, else hand off.

    The largest measured phase estimates the next one. The check holds counts
    and a decision word only, because the record, the commit trailer, and the
    Linear comments that read them must never carry log text. A log that
    states no measurement continues: a hand-off without evidence only adds a
    session, and the harness still compacts as it does without the check.
    """
    if log is None or not log.calls or not log.limit:
        return dict(execution.CONTEXT_UNAVAILABLE)
    context = log.calls[-1][1]
    growth = max(
        (phase_growth(log, began, ended) for began, ended in windows), default=0
    )
    return {
        "decision": CONTINUE if context + growth <= log.limit else HAND_OFF,
        "context": context,
        "growth": growth,
        "limit": log.limit,
    }


def context_text(check: Mapping[str, Any]) -> str:
    """The counts of a context check, for a printed line."""
    if "measurement" in check:
        return "the session log states no measurement"
    relation = "<=" if check.get("decision") == CONTINUE else ">"
    return (
        f"context {check.get('context')} + largest phase growth "
        f"{check.get('growth')} {relation} limit {check.get('limit')}"
    )


def _claude_context(path: Path, session: str, configured: int) -> ContextLog:
    """Claude Code: each main-conversation response once by `message.id`, its
    context in use its input (with cache creation and cache reads) and output
    tokens; a `compact_boundary` starts a segment. The transcript states no
    window, so the limit is the latest automatic compaction point, else the
    harness's `context_limit`."""
    calls: list[tuple[str, int, int]] = []
    seen: set[str] = set()
    segment, limit = 0, configured
    for record in _json_lines(path):
        if record.get("sessionId") != session or record.get("isSidechain") is True:
            continue
        if (
            record.get("type") == "system"
            and record.get("subtype") == "compact_boundary"
        ):
            segment += 1
            metadata = record.get("compactMetadata")
            if isinstance(metadata, dict) and metadata.get("trigger") == "auto":
                limit = _count(metadata.get("preTokens")) or limit
            continue
        message = record.get("message")
        if record.get("type") != "assistant" or not isinstance(message, dict):
            continue
        if _is_claude_synthetic_message(record, message):
            continue
        usage, identifier = message.get("usage"), message.get("id")
        instant = _second(record.get("timestamp"))
        if (
            not isinstance(usage, dict)
            or not isinstance(identifier, str)
            or identifier in seen
            or instant is None
        ):
            continue
        context = _sum_of(
            usage,
            "input_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
            "output_tokens",
        )
        if context:
            seen.add(identifier)
            calls.append((instant, context, segment))
    return ContextLog(tuple(calls), limit or None)


def _codex_context(path: Path) -> ContextLog:
    """Codex: each `token_count` event's `last_token_usage`, its context in use
    the input and output tokens; a top-level `compacted` record starts a
    segment. The limit is 90% of the latest event's `model_context_window`,
    below the 93–94% at which Codex compacted."""
    calls: list[tuple[str, int, int]] = []
    segment, window = 0, 0
    for record in _json_lines(path):
        if record.get("type") == "compacted":
            segment += 1
            continue
        payload = record.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != "token_count":
            continue
        info = payload.get("info")
        if not isinstance(info, dict):
            continue
        window = _count(info.get("model_context_window")) or window
        last = info.get("last_token_usage")
        context = (
            _sum_of(last, "input_tokens", "output_tokens")
            if isinstance(last, dict)
            else None
        )
        instant = _second(record.get("timestamp"))
        if context and instant is not None:
            calls.append((instant, context, segment))
    return ContextLog(tuple(calls), window * 9 // 10 or None)
