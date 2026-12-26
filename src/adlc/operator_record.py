"""The record of a shown operator question: the one statement that the
operator has a pending decision.

ADLC waits for the operator only for a question that an agent showed and that
has no answer. The hooks of the agent's harness write that fact here, because
only they see the display and the answer:

- Claude Code: `hook operator-question` opens an entry at an `AskUserQuestion`
  call that passes the structure check, and `hook operator-answer` closes it
  at the dialog's answer or at the operator's next message in that terminal.
- Codex has no question tool. The structure check saves a digest of the
  checked question, and the entry opens when the turn ends with that question
  as one line of its last message. A check alone opens nothing, because it
  runs before the question is on the screen, and an interrupted turn shows
  none.

The file is `<features_dir>/<slug>/.operator-question.json`, ignored by Git. It
has its own lock, because a hook must not wait for the coordination lock,
which `plan` holds while it reads Orca. An entry holds the terminal, the
session, the harness, the role, the decision the lifecycle record expects
(`reason`), and the instants of the display, the answer, the end of the
answering turn, and Orca's proof that the agent exited. It holds no text of the
question or of the answer, because the text of a worker must not reach the
coordinator through `plan`.

An entry closes at the operator's answer or at a proved exit of its agent,
because no answer can return to an agent that is gone. Only the coordinator
reads Orca, and only for its current assignment, so the reader that has the
proof saves it on the entry: after a reset or another assignment, and in the
stop and display hooks, which read no Orca agent, the entry stays closed.

When a worker's entry closes, the closing hook sends one status message to the
feature's Run, also when the worker's Orca task is complete; the first turn end
that the stop control lets end after the answer sends it once more, because
the worker records the answer in that turn and the coordinator acts after it.
Each send follows the event line and the saved record that it depends on.

A release of the operator's hold that an author records sends the same message,
and saves one turn-end wake in `wakes` (the terminal, the sessions, and the
release instant), which the first allowed turn end of that terminal and
session sends once more and removes: while the releasing turn is open, the
coordinator holds the start that the release permits. A wake is no entry of a
question, so no reader counts it as an operator wait.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

from adlc import SESSION_ID, SESSION_VARIABLES, events, orca_cli, state, workspace
from adlc.state import StateError

RECORD_FILE = ".operator-question.json"
LOCK_FILE = ".operator-question.lock"

#: The question tools whose checked call this record follows.
CLAUDE_QUESTION_TOOL = "AskUserQuestion"
CODEX_QUESTION_TOOL = "request_user_input"

#: The starts of a prompt that Orca or the harness submits, not the operator:
#: the dispatch preamble, the harness's task notification, and its feedback
#: after a blocked stop. Every other Orca delivery starts with `You have <n>
#: orchestration message` (`automated_prompt`).
AUTOMATED_STARTS = (
    "You are working inside Orca",
    "<task-notification>",
    "Stop hook feedback:",
)

#: The characters a line of a Codex message can put around its question:
#: white space and Markdown emphasis.
LINE_FRAME = " \t*_"

#: Hook events that show a turn opened or continued after an earlier `Stop`,
#: including an answering `UserPromptSubmit` or `PostToolUse` that shares the
#: UTC second of an earlier turn's `Stop`.
TURN_ACTIVITY_EVENTS = frozenset({"UserPromptSubmit", "PreToolUse", "PostToolUse"})

#: Failures that a record hook prints and survives: the record, Git, and Orca.
#: A hook never blocks a prompt or a stop for them, because the tab and the wake
#: are views of the record, and a lost event line proves nothing.
HOOK_FAILURES = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    subprocess.SubprocessError,
    StateError,
    orca_cli.OrcaError,
)


def _report(step: str, error: BaseException) -> None:
    print(f"adlc operator record: {step} failed: {error}", file=sys.stderr)


def _instant() -> str:
    return state.now()


def _valid_session(value: Any) -> bool:
    return isinstance(value, str) and bool(SESSION_ID.fullmatch(value))


def _slug(root: Path) -> str:
    """The feature of the checkout's branch, or "" without a workspace."""
    from adlc import coordination

    slug = coordination._branch_slug(root)
    if not slug or not workspace.workspace_dir(root, slug).is_dir():
        return ""
    return slug


def record_path(root: Path, slug: str) -> Path:
    return workspace.workspace_dir(root, slug) / RECORD_FILE


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"entries": [], "checks": {}, "wakes": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("entries"), list)
        or not isinstance(data.get("checks"), dict)
        or not isinstance(data.setdefault("wakes", []), list)
    ):
        raise ValueError(f"{path} is not an operator question record")
    return data


def _write(path: Path, data: dict[str, Any]) -> None:
    """Replace the record atomically, as `DriverState.save` does."""
    temporary = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f"{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = stream.name
            stream.write(json.dumps(data, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary:
            Path(temporary).unlink(missing_ok=True)


@contextlib.contextmanager
def _changing(root: Path, slug: str) -> Iterator[dict[str, Any]]:
    """The record under its own lock; a change is saved when the block ends."""
    from adlc import coordination

    directory = workspace.workspace_dir(root, slug)
    lock = directory / LOCK_FILE
    with lock.open("a+", encoding="utf-8") as stream:
        coordination._take_lock(
            stream, lock, wait_seconds=coordination.HOOK_LOCK_SECONDS
        )
        try:
            stream.seek(0)
            stream.truncate()
            stream.write(f"{os.getpid()}\n")
            stream.flush()
            path = directory / RECORD_FILE
            data = _read(path)
            before = json.dumps(data, sort_keys=True)
            yield data
            if json.dumps(data, sort_keys=True) != before:
                _write(path, data)
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _driver_value(root: Path, slug: str, read: Callable[[dict[str, Any]], Any]) -> Any:
    """One value of the saved driver state, read without its lock; `None`
    when the file is absent or does not hold it."""
    from adlc import coordination

    path = workspace.workspace_dir(root, slug) / coordination.STATE_FILE
    try:
        return read(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _role(root: Path, slug: str, session: str) -> str:
    """`coordinator` for a session the driver registered as the feature's
    coordinator, else `worker`."""
    sessions = _driver_value(root, slug, lambda d: d["coordinator"]["sessions"])
    if isinstance(sessions, list) and any(
        isinstance(s, dict) and s.get("id") == session for s in sessions if session
    ):
        return "coordinator"
    return "worker"


def _reason(root: Path, slug: str) -> str:
    """The decision the lifecycle record expects at the display."""
    from adlc import control

    try:
        return control.owed_decision(state.load(root, slug).state)
    except Exception as error:  # noqa: BLE001 - a hook reads any record
        _report("reading the expected decision", error)
        return "question"


def _normalized(text: str) -> str:
    return " ".join(text.strip(LINE_FRAME).split())


def _digest(text: str) -> str:
    return hashlib.sha256(_normalized(text).encode()).hexdigest()


def _holds(message: Any, digest: str) -> bool:
    """Whether one line of a Codex turn's last message is the checked question."""
    if not isinstance(message, str):
        return False
    return any(_digest(line) == digest for line in message.splitlines())


def automated_prompt(prompt: str) -> bool:
    """Whether Orca, ADLC, or the harness submitted this prompt."""
    text = prompt.lstrip()
    first = text.split("\n", 1)[0]
    return (
        text.startswith(AUTOMATED_STARTS)
        or (first.startswith("You have ") and "orchestration message" in first)
        or events.TASK_MARK in prompt
    )


def _answers(payload: Mapping[str, Any]) -> bool:
    """Whether a `PostToolUse` of the question tool returns an answer."""
    given = payload.get("tool_input")
    response = payload.get("tool_response")
    return any(
        isinstance(source, dict)
        and isinstance(source.get("answers"), dict)
        and bool(source["answers"])
        for source in (given, response)
    )


def _is_open(entry: Mapping[str, Any]) -> bool:
    return not entry.get("answered") and not entry.get("exited")


def _open(
    data: dict[str, Any],
    *,
    terminal: str,
    session: str,
    harness: str,
    role: str,
    reason: str,
) -> bool:
    """Add the entry of a shown question; `False` when this terminal and
    session already have an open one, which a repeated display keeps."""
    if any(
        _is_open(e) and e.get("terminal") == terminal and e.get("session") == session
        for e in data["entries"]
    ):
        return False
    data["entries"].append(
        {
            "terminal": terminal,
            "session": session,
            "harness": harness,
            "role": role,
            "reason": reason,
            "shown": _instant(),
            "answered": "",
            "turn_ended": "",
            "exited": "",
            "copied": False,
        }
    )
    return True


def _client(root: Path, orca: Any) -> Any:
    if orca is not None:
        return orca
    from adlc import coordination

    found = coordination._hook_orca(root)
    if found is None:
        raise StateError("the `orca` command is unavailable", "start it from Orca")
    return found


def _refresh_views(root: Path, slug: str, orca: Any, terminal: str, *, waiting: bool) -> None:
    """Refresh after the question record commits, including on a Codex turn end."""
    from adlc import lead

    _retitle(root, orca, terminal, waiting=waiting)
    try:
        if (workspace.workspace_dir(root, slug) / lead.LOCAL_FILE).is_file():
            with state.record_lock(workspace.workspace_dir(root, slug)):
                ws = state.load(root, slug)
                if lead.enabled(ws.state) and lead.local(ws).get("terminal") == terminal:
                    lead.update_card(ws, orca=orca)
    except HOOK_FAILURES as error:
        _report("updating the worktree card", error)


def _retitle(root: Path, orca: Any, terminal: str, *, waiting: bool) -> None:
    """Add or remove the waiting mark of the terminal's own tab. A failure is
    printed: the tab is a view, and the record stays the truth."""
    from adlc import coordination

    mark = coordination.WAITING_MARK
    try:
        client = _client(root, orca)
        found = next((t for t in client.terminal_list() if t.handle == terminal), None)
        if found is None:
            raise StateError(f"Orca lists no terminal {terminal}", "")
        if waiting and not found.title.endswith(mark):
            client.terminal_rename(terminal, found.title + mark)
        elif not waiting and found.title.endswith(mark):
            client.terminal_rename(terminal, found.title.removesuffix(mark))
    except HOOK_FAILURES as error:
        _report(f"retitling the tab of {terminal}", error)


def _attend(root: Path, slug: str, orca: Any, entry: Mapping[str, Any]) -> None:
    """Send the answer attention of a worker's entry to the feature's Run."""
    run_id = _driver_value(root, slug, lambda d: d["run_id"])
    if not isinstance(run_id, str) or not run_id:
        return
    try:
        _client(root, orca).send_answer_attention(
            run_id=run_id,
            terminal=str(entry["terminal"]),
            answered=str(entry["answered"]),
        )
    except HOOK_FAILURES as error:
        _report("sending the answer attention", error)


def release_wake(
    root: Path,
    slug: str,
    released: str,
    environ: Mapping[str, str] | None = None,
    orca: Any = None,
) -> None:
    """Wake the coordinator after an author released the operator's hold: at
    once, and once more at the end of the releasing turn when the command runs
    in a harness session, because that turn is the operator's and holds the
    start while it is open. A failure is printed and keeps the release."""
    environ = os.environ if environ is None else environ
    terminal = environ.get(orca_cli.TERMINAL_HANDLE) or ""
    if not terminal:
        return
    wake: dict[str, Any] = {"terminal": terminal, "answered": released}
    # A harness started inside another one inherits its session variable, so
    # the wake accepts each session that the environment names.
    sessions = [
        environ[name]
        for name in SESSION_VARIABLES.values()
        if _valid_session(environ.get(name))
    ]
    if sessions:
        try:
            with _changing(root, slug) as data:
                data["wakes"].append({**wake, "sessions": sessions})
        except HOOK_FAILURES as error:
            _report("saving the turn-end wake of the release", error)
    _attend(root, slug, orca, wake)


def _identity(
    payload: Mapping[str, Any], environ: Mapping[str, str]
) -> tuple[str, str]:
    """The terminal and the session of a hook payload; empty values when one
    is missing, so the hook writes nothing."""
    terminal = environ.get(orca_cli.TERMINAL_HANDLE) or ""
    session = payload.get("session_id")
    if not terminal or not _valid_session(session):
        return "", ""
    return terminal, str(session)


def display(
    payload: Mapping[str, Any],
    root: Path,
    environ: Mapping[str, str] | None = None,
    orca: Any = None,
) -> str:
    """Record a question that passed the structure check. Returns the refusal
    of a coordinator's display, else "".

    A Claude `PreToolUse` of `AskUserQuestion` opens the entry. A Codex
    `request_user_input` payload, which the agent pipes in by hand, saves the
    digest of its question for the turn end. A coordinator shows no question
    while another terminal's question is open, because the operator would
    then hold two questions for one wait."""
    environ = os.environ if environ is None else environ
    tool = payload.get("tool_name")
    if tool == CLAUDE_QUESTION_TOOL:
        if payload.get("hook_event_name") != "PreToolUse":
            return ""
        session = payload.get("session_id")
        if not _valid_session(session):
            return ""
        harness = "claude-code"
    elif tool == CODEX_QUESTION_TOOL:
        # The agent's shell runs the check, so the session is its thread.
        session = environ.get(SESSION_VARIABLES["codex"]) or ""
        harness = "codex"
    else:
        return ""
    terminal = environ.get(orca_cli.TERMINAL_HANDLE) or ""
    try:
        slug = _slug(root) if terminal else ""
        if not slug:
            return ""
        role = _role(root, slug, str(session))
        with _changing(root, slug) as data:
            if role == "coordinator":
                other = next(
                    (
                        e
                        for e in data["entries"]
                        if _is_open(e) and e.get("terminal") != terminal
                    ),
                    None,
                )
                if other is not None:
                    return (
                        f"the worker in terminal {other.get('terminal')} waits for the "
                        "operator's answer; a coordinator shows no question while a "
                        "worker's question is open: end your turn and ask nothing "
                        "about it, because its answer wakes you"
                    )
            if harness == "codex":
                question = payload["tool_input"]["questions"][0]["question"]
                data["checks"][terminal] = {
                    "digest": _digest(question),
                    "at": _instant(),
                }
                return ""
            opened = _open(
                data,
                terminal=terminal,
                session=str(session),
                harness=harness,
                role=role,
                reason=_reason(root, slug),
            )
    except HOOK_FAILURES as error:
        _report("recording the shown question", error)
        return ""
    if opened:
        _refresh_views(root, slug, orca, terminal, waiting=True)
    return ""


def _close(
    root: Path,
    slug: str,
    terminal: str,
    session: str,
    orca: Any,
) -> None:
    """Close the open entry of this terminal and session with the answer."""
    closed: dict[str, Any] = {}
    with _changing(root, slug) as data:
        for entry in data["entries"]:
            if (
                _is_open(entry)
                and entry.get("terminal") == terminal
                and entry.get("session") == session
            ):
                entry["answered"] = _instant()
                closed = dict(entry)
    if not closed:
        return
    _refresh_views(root, slug, orca, terminal, waiting=False)
    if closed.get("role") == "worker":
        _attend(root, slug, orca, closed)


def answer(
    payload: Mapping[str, Any],
    harness: str,
    root: Path,
    environ: Mapping[str, str] | None = None,
    orca: Any = None,
) -> None:
    """`hook operator-answer`: close the open entry at the operator's answer.

    On `UserPromptSubmit` it first appends the event line, whoever wrote the
    prompt, because it replaces the separate recorder of that event. It prints
    nothing on standard output, which Claude Code adds to the agent's context,
    and it never blocks the prompt."""
    environ = os.environ if environ is None else environ
    event = payload.get("hook_event_name")
    if event == "UserPromptSubmit":
        try:
            events.record(payload, harness, root, environ)
        except HOOK_FAILURES as error:
            _report("recording the prompt event", error)
        prompt = payload.get("prompt")
        if not isinstance(prompt, str) or automated_prompt(prompt):
            return
    elif event == "PostToolUse":
        if payload.get("tool_name") != CLAUDE_QUESTION_TOOL or not _answers(payload):
            return
    else:
        return
    terminal, session = _identity(payload, environ)
    try:
        slug = _slug(root) if terminal else ""
        if slug:
            _close(root, slug, terminal, session, orca)
    except HOOK_FAILURES as error:
        _report("recording the operator's answer", error)


def turn_end(
    payload: Mapping[str, Any],
    harness: str,
    root: Path,
    stop_allowed: bool,
    environ: Mapping[str, str] | None = None,
    orca: Any = None,
) -> None:
    """The record's step at a `Stop`: when the stop control lets the turn end,
    append the `Stop` event line, save `turn_ended` on each closed worker entry
    of this terminal and session before any Orca attention runs, and send the
    turn-end attention for those entries and saved release wakes.
    On Codex, also open a checked question entry whose question ends the turn.

    A blocked stop writes no `Stop` event line and leaves `turn_ended` empty
    until an allowed stop lets the turn end."""
    environ = os.environ if environ is None else environ
    if stop_allowed:
        try:
            events.record(payload, harness, root, environ)
        except HOOK_FAILURES as error:
            _report("recording the stop event", error)
    terminal, session = _identity(payload, environ)
    opened = False
    ended: list[dict[str, Any]] = []
    try:
        slug = _slug(root) if terminal else ""
        if not slug:
            return
        with _changing(root, slug) as data:
            if harness == "codex":
                check = data["checks"].pop(terminal, None)
                if isinstance(check, dict) and _holds(
                    payload.get("last_assistant_message"), str(check.get("digest"))
                ):
                    opened = _open(
                        data,
                        terminal=terminal,
                        session=session,
                        harness=harness,
                        role=_role(root, slug, session),
                        reason=_reason(root, slug),
                    )
            if stop_allowed:
                for entry in data["entries"]:
                    if (
                        entry.get("role") == "worker"
                        and entry.get("terminal") == terminal
                        and entry.get("session") == session
                        and entry.get("answered")
                        and not entry.get("turn_ended")
                    ):
                        entry["turn_ended"] = _instant()
                        ended.append(dict(entry))
                waiting: list[dict[str, Any]] = []
                for wake in data["wakes"]:
                    mine = wake.get("terminal") == terminal and session in (
                        wake.get("sessions") or ()
                    )
                    (ended if mine else waiting).append(wake)
                data["wakes"] = waiting
    except HOOK_FAILURES as error:
        _report("recording the turn end", error)
        return
    if opened:
        _refresh_views(root, slug, orca, terminal, waiting=True)
    for entry in ended:
        _attend(root, slug, orca, entry)


def _read_entries(root: Path, slug: str) -> list[dict[str, Any]]:
    """The saved entries; none for a checkout without the feature workspace."""
    if not slug or not workspace.workspace_dir(root, slug).is_dir():
        return []
    return [dict(e) for e in _read(record_path(root, slug))["entries"]]


def never_exited(terminal: str) -> bool:
    """The exit proof of a reader that reads no Orca agent."""
    return False


def _close_exited(root: Path, slug: str, terminal: str, orca: Any) -> None:
    """Save Orca's proof that the agent of `terminal` exited on its open
    entries, and remove the tab's waiting mark. A failed save is printed: the
    reader still counts the entry closed, and its next proof saves it."""
    closed = False
    try:
        with _changing(root, slug) as data:
            for entry in data["entries"]:
                if _is_open(entry) and entry.get("terminal") == terminal:
                    entry["exited"] = _instant()
                    closed = True
    except HOOK_FAILURES as error:
        _report(f"saving the exit of the agent in {terminal}", error)
        return
    if closed:
        _refresh_views(root, slug, orca, terminal, waiting=False)


def pending(
    root: Path, slug: str, exited: Callable[[str], bool], orca: Any = None
) -> list[dict[str, Any]]:
    """The entries of shown questions with no answer: the one statement that
    the operator has a pending decision. An entry whose agent `exited` proves
    gone is closed and saved so, because no answer can return to it."""
    entries = [e for e in _read_entries(root, slug) if _is_open(e)]
    gone = {
        terminal
        for terminal in {str(e.get("terminal") or "") for e in entries}
        if terminal and exited(terminal)
    }
    for terminal in sorted(gone):
        _close_exited(root, slug, terminal, orca)
    return [e for e in entries if str(e.get("terminal") or "") not in gone]


def _stopped_after_answer(root: Path, entry: Mapping[str, Any]) -> bool:
    """Whether the session's hook event log holds an allowed `Stop` for
    `entry`'s session, terminal, and worktree after `answered`.

    A `Stop` in a strictly later UTC second than `answered` ends the answering
    turn permanently; a `Stop` in the same whole UTC second as `answered` ends
    it unless same-second `UserPromptSubmit` or `PreToolUse`/`PostToolUse`
    activity shows that `Stop` belonged to the preceding turn."""
    answered = entry.get("answered")
    terminal = entry.get("terminal")
    session = entry.get("session")
    if (
        not isinstance(answered, str)
        or not answered
        or not isinstance(terminal, str)
        or not terminal
        or not _valid_session(session)
    ):
        return False
    try:
        since = events.instant(answered)
        path = events._event_directory(root) / f"{session}.jsonl"
        if not path.is_file():
            return False
        resolved_root = root.resolve()
        rows: list[tuple[Any, dict[str, Any]]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    continue
                at = events.instant(row["at"])
                worktree = row.get("worktree")
                here = (
                    isinstance(worktree, str)
                    and bool(worktree)
                    and Path(worktree).resolve() == resolved_root
                )
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
            if (
                at >= since
                and here
                and row.get("session") == session
                and row.get("terminal") == terminal
            ):
                rows.append((at, row))
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    rows.sort(key=lambda item: item[0])
    same_second_end = (
        since + timedelta(seconds=1) if since.microsecond == 0 else since
    )
    ended = False
    for at, row in rows:
        event = row.get("event")
        if event == "Stop":
            if at >= same_second_end:
                return True
            ended = True
        elif ended:
            if event == "UserPromptSubmit" and at >= same_second_end:
                return True
            if event in TURN_ACTIVITY_EVENTS:
                ended = False
    return ended


def _turn_ended(root: Path, entry: Mapping[str, Any]) -> bool:
    """Whether an answered entry's turn ended, either saved on the entry or
    recorded by an allowed `Stop` event in the session's hook event log."""
    if entry.get("turn_ended"):
        return True
    return _stopped_after_answer(root, entry)


def answered_unended(
    root: Path, slug: str, terminal: str, exited: Callable[[str], bool]
) -> bool:
    """Whether the worker in `terminal` has an answered question whose
    answering turn has not ended yet: the worker still records the answer, so
    the coordinator acts after the turn-end attention. An allowed `Stop` event
    after the answer or a proved exit ends it."""
    return any(
        e.get("role") == "worker"
        and e.get("terminal") == terminal
        and e.get("answered")
        and not e.get("exited")
        and not _turn_ended(root, e)
        for e in _read_entries(root, slug)
    ) and not exited(terminal)


def _covered(rows: list[dict[str, Any]], entry: Mapping[str, Any]) -> bool:
    """Whether a `human-wait` row overlaps the entry's display-to-answer
    interval: that row is this stop."""
    started, ended = str(entry["shown"]), str(entry["answered"])
    if started == ended:
        return any(
            row.get("kind") == "human-wait"
            and str(row.get("started")) <= started
            and (
                row.get("ended") is None
                or started < str(row["ended"])
                or str(row.get("started")) == str(row["ended"]) == started
            )
            for row in rows
        )
    return any(
        row.get("kind") == "human-wait"
        and str(row.get("started")) < ended
        and (row.get("ended") is None or started < str(row["ended"]))
        for row in rows
    )


def _feature_start(record: Mapping[str, Any]) -> str:
    """Earliest recorded run start of this feature, else its creation instant."""
    from adlc import execution

    history = [e for e in record.get("history") or [] if isinstance(e, dict)]
    rows = [r for r in record.get("execution") or [] if isinstance(r, dict)]
    starts = [
        str(r["started"])
        for _, _, r in execution.lifecycle_records(history)
        if execution._is_instant(r.get("started"))
    ]
    starts += [
        str(r["started"])
        for r in rows
        if r.get("kind") in execution.RUN_KINDS and execution._is_instant(r.get("started"))
    ]
    if starts:
        return min(starts)
    created = record.get("created")
    return str(created) if execution._is_instant(created) else ""


def _has_prior_unmeasured_handover(record: Mapping[str, Any], run_seq: Any) -> bool:
    """Whether an earlier departed Antigravity Lead session left unmeasured coverage for `run_seq`."""
    if type(run_seq) is not int:
        return False
    lead_state = record.get("lead")
    if not isinstance(lead_state, Mapping):
        return False
    sessions = lead_state.get("sessions")
    if not isinstance(sessions, list) or len(sessions) < 2:
        return False
    return any(
        isinstance(session, Mapping)
        and run_seq in (session.get("unmeasured_wait_seqs") or ())
        for session in sessions[:-1]
    )


def _antigravity_session_digest(
    ws: Any, environ: Mapping[str, str] | None = None
) -> str:
    """Return the caller's 16-hex Antigravity session digest when identifiable."""
    from adlc import SESSION_ID, collector, lead

    environment = os.environ if environ is None else environ
    conv_id = (environment.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
    if conv_id and SESSION_ID.fullmatch(conv_id):
        return collector.session_digest("antigravity", conv_id)
    if environ is None and lead.enabled(ws.state):
        owner = (ws.state.get("lead") or {}).get("owner") or {}
        if owner.get("tool") == "antigravity":
            return str(owner.get("session_digest") or "")
    return ""


def _current_antigravity_lead_session(ws: Any) -> dict[str, Any] | None:
    """Return the active Lead session row when it belongs to Antigravity."""
    from adlc import lead

    if not lead.enabled(ws.state):
        return None
    sessions = (ws.state.get("lead") or {}).get("sessions") or []
    if (
        sessions
        and isinstance(sessions[-1], dict)
        and sessions[-1].get("tool") == "antigravity"
    ):
        return sessions[-1]
    return None


def _between_stage_decision_windows(
    record: Mapping[str, Any],
) -> list[tuple[str, str, str]]:
    """Return `(window_start, window_end, reason)` for saved confirmation/approval decisions."""
    from adlc import control, execution

    history = [e for e in record.get("history") or [] if isinstance(e, dict)]
    completed = [
        (label, str(item["finished"]))
        for _, label, item in execution.lifecycle_records(history)
        if execution._is_instant(item.get("finished"))
    ]
    feature_start = _feature_start(record)
    windows: list[tuple[str, str, str]] = []
    for decision in record.get("decisions") or []:
        if not isinstance(decision, Mapping) or decision.get("decided_by") != "user":
            continue
        at = decision.get("at")
        if not execution._is_instant(at):
            continue
        at_str = str(at)
        question = str(decision.get("question") or "")
        meta = decision.get("question_waits")
        meta_reason = (
            str(meta.get("reason") or "") if isinstance(meta, Mapping) else ""
        )
        if question.startswith(control.CONFIRMATION_QUESTION) or meta_reason == "confirmation":
            reason = "confirmation"
            prev_finishes = [
                fin for label, fin in completed if label == "specification" and fin <= at_str
            ]
        elif (
            question.startswith("approval: ")
            and " after " in question
            and "; next: " in question
        ) or meta_reason == "approval":
            reason = "approval"
            prev_finishes = [fin for _, fin in completed if fin <= at_str]
        else:
            continue
        start_bound = max(prev_finishes) if prev_finishes else feature_start
        windows.append((start_bound, at_str, reason))
    return windows


def _reason_for_interval(
    record: Mapping[str, Any],
    started: str,
    ended: str,
    default_reason: str,
    windows: list[tuple[str, str, str]],
) -> str:
    """Return `question` inside stage runs, else match saved confirmation/approval decisions."""
    from adlc import execution, lifecycle

    history = [e for e in record.get("history") or [] if isinstance(e, dict)]
    for _, _, item in execution.lifecycle_records(history):
        r_start, r_end = item.get("started"), item.get("finished")
        if (
            execution._is_instant(r_start)
            and execution._is_instant(r_end)
            and str(r_start) <= started < str(r_end)
        ):
            return "question"
    open_run = lifecycle.open_run(dict(record))
    if (
        open_run is not None
        and execution._is_instant(open_run.get("started"))
        and str(open_run["started"]) <= started
    ):
        return "question"
    for win_start, win_end, win_reason in windows:
        if (not win_start or win_start <= started) and ended <= win_end:
            return win_reason
    return default_reason


def _is_antigravity_author(
    ws: Any,
    *,
    tool: str = "",
    stage: str = "",
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Whether the current non-critic operation is authored by Antigravity."""
    from adlc import (
        execution,
        lead,
        lifecycle,
        runtime_identity,
        workflow_rules,
    )

    if stage in workflow_rules.CRITIC_STAGES:
        return False
    if tool:
        return tool == "antigravity"
    open_run = lifecycle.open_run(ws.state)
    if open_run is not None and open_run.get("stage") in workflow_rules.CRITIC_STAGES:
        return False
    if lead.enabled(ws.state):
        owner_tool = str(
            ((ws.state.get("lead") or {}).get("owner") or {}).get("tool") or ""
        )
        if owner_tool:
            return owner_tool == "antigravity"
    environment = os.environ if environ is None else environ
    terminal = environment.get(orca_cli.TERMINAL_HANDLE) or ""
    if terminal:
        assigned = _driver_value(ws.root, ws.slug, lambda d: d.get("assignment"))
        if (
            isinstance(assigned, Mapping)
            and not assigned.get("accepted")
            and assigned.get("terminal") == terminal
            and assigned.get("tool")
        ):
            return (
                assigned.get("stage") not in workflow_rules.CRITIC_STAGES
                and assigned.get("tool") == "antigravity"
            )
    if open_run is not None:
        return open_run.get("tool") == "antigravity"
    launch_tool = environment.get(runtime_identity.LAUNCH_TOOL, "")
    if launch_tool:
        return launch_tool == "antigravity"
    if (
        environment.get("CLAUDE_CODE_SESSION_ID")
        or environment.get("CODEX_THREAD_ID")
        or environment.get(runtime_identity.GROK_SESSION)
    ):
        return False
    if environment.get("ANTIGRAVITY_CONVERSATION_ID"):
        return True
    history = [e for e in ws.state.get("history") or [] if isinstance(e, dict)]
    non_critic = [
        record
        for _, label, record in execution.lifecycle_records(history)
        if label not in workflow_rules.CRITIC_STAGES
    ]
    return bool(non_critic) and non_critic[-1].get("tool") == "antigravity"


def antigravity_wait_availability(
    root: Path,
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> str:
    """Return `measured` when the current Antigravity transcript is readable, else `unavailable`."""
    from adlc import runtime_identity

    _, readable = runtime_identity.antigravity_question_waits(
        root, environ=environ, home=home
    )
    return "measured" if readable else "unavailable"


def sync_antigravity_waits(
    ws: Any,
    *,
    reason: str = "",
    tool: str = "",
    stage: str = "",
    decision: dict[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> tuple[list[str], str]:
    """Copy answered Antigravity transcript waits and return `(applied, status)`.

    `status` is `""` when the operation is not an Antigravity author run or a
    closed feature has no open post-close run, `"measured"` when the verified
    transcript parsed cleanly with no unrecovered prior-session gap on an open
    run, or `"unavailable"` when the transcript could not be read or an earlier
    Lead session left an unrecovered gap.
    """
    from adlc import control, execution, lifecycle, runtime_identity, workflow_rules

    if not _is_antigravity_author(ws, tool=tool, stage=stage, environ=environ):
        return [], ""
    is_closed = ws.state.get("status") == "closed"
    open_run = lifecycle.open_run(ws.state)
    if is_closed and open_run is None:
        return [], ""
    closed_entry = execution.close_entry(ws.state) if is_closed else None

    current_digest = _antigravity_session_digest(ws, environ)
    waits, readable = runtime_identity.antigravity_question_waits(
        ws.root, environ=environ, home=home
    )
    open_antigravity = (
        open_run is not None
        and open_run.get("tool") == "antigravity"
        and open_run.get("stage") not in workflow_rules.CRITIC_STAGES
    )
    expected = reason or control.owed_decision(ws.state)
    current_session = _current_antigravity_lead_session(ws)
    if not readable:
        if open_run is not None:
            if open_antigravity:
                open_run["question_waits"] = "unavailable"
            elif current_session is not None and type(open_run.get("seq")) is int:
                unmeasured = current_session.setdefault("unmeasured_wait_seqs", [])
                if open_run["seq"] not in unmeasured:
                    unmeasured.append(open_run["seq"])
        if decision is not None and (open_run is None or current_session is None):
            decision["question_waits"] = {
                "status": "unavailable",
                "reason": expected,
                **({"session_digest": current_digest} if current_digest else {}),
            }
        return [], "unavailable"

    rows = ws.state.setdefault("execution", [])
    if is_closed and open_run is not None:
        start_floor = max(
            str(open_run.get("started") or ""),
            str((closed_entry or {}).get("finished") or ""),
        )
    else:
        start_floor = _feature_start(ws.state)
    decision_windows = (
        [] if is_closed else _between_stage_decision_windows(ws.state)
    )
    written = 0
    for started, ended in waits:
        if start_floor and started < start_floor:
            continue
        if _covered(rows, {"shown": started, "answered": ended}):
            continue
        rows.append(
            {
                "seq": state.next_seq(ws.state),
                "kind": "human-wait",
                "started": started,
                "ended": ended,
                "reason": _reason_for_interval(
                    ws.state, started, ended, expected, decision_windows
                ),
            }
        )
        written += 1

    resolve_reviews = (
        set(open_run.get("reviews") or ())
        if open_run is not None and open_run.get("reviews")
        else {
            str(entry["review"])
            for entry in workflow_rules.open_reviews(ws.state)
            if isinstance(entry, Mapping) and entry.get("review")
        }
    )

    def _in_open_post_close_run(item: Mapping[str, Any]) -> bool:
        at = item.get("at")
        return bool(
            open_run is not None
            and execution._is_instant(at)
            and str(at) >= start_floor
            and item.get("stage") == open_run.get("stage")
            and (
                open_run.get("stage") != "resolve"
                or item.get("review") in resolve_reviews
            )
        )

    if current_digest:
        for item in ws.state.get("decisions") or []:
            if not isinstance(item, dict):
                continue
            meta = item.get("question_waits")
            if not (
                isinstance(meta, dict)
                and meta.get("status") == "unavailable"
                and meta.get("session_digest") == current_digest
            ):
                continue
            if is_closed and not _in_open_post_close_run(item):
                continue
            item.pop("question_waits", None)

    if (
        open_run is not None
        and current_session is not None
        and (
            not current_digest
            or current_session.get("session_digest") == current_digest
        )
    ):
        unmeasured = current_session.get("unmeasured_wait_seqs")
        if isinstance(unmeasured, list) and open_run.get("seq") in unmeasured:
            unmeasured.remove(open_run["seq"])
            if not unmeasured:
                current_session.pop("unmeasured_wait_seqs", None)

    unresolved_open_decision = (
        open_run is not None
        and execution._is_instant(open_run.get("started"))
        and any(
            isinstance(item, dict)
            and isinstance(item.get("question_waits"), dict)
            and item["question_waits"].get("status") == "unavailable"
            and execution._is_instant(item.get("at"))
            and str(item["at"]) >= str(open_run["started"])
            and (not is_closed or _in_open_post_close_run(item))
            for item in ws.state.get("decisions") or []
        )
    )
    prior_gap = open_run is not None and (
        _has_prior_unmeasured_handover(ws.state, open_run.get("seq"))
        or unresolved_open_decision
    )
    status = "unavailable" if prior_gap else "measured"
    if open_antigravity and open_run is not None:
        open_run["question_waits"] = status
    applied = (
        [f"recorded {written} operator wait(s) from Antigravity transcript"]
        if written
        else []
    )
    return applied, status


def copy_to(
    ws: Any,
    *,
    reason: str = "",
    tool: str = "",
    stage: str = "",
    decision: dict[str, Any] | None = None,
    include_antigravity: bool = True,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> list[str]:
    """Write each answered entry that the lifecycle record has not copied as
    one closed `human-wait` row: the operator waited from the display to the
    answer, for the decision the entry names. An entry whose interval a
    `human-wait` row already covers writes no row, because that row is this
    stop: an acceptance part row, or an earlier copy. An entry closed by its
    agent's exit writes no row, because the operator gave no answer. The
    caller saves the record and then runs `mark_copied`, so a refused save
    copies the entry at the next write."""
    rows = ws.state.setdefault("execution", [])
    written = 0
    for entry in _read_entries(ws.root, ws.slug):
        if not entry.get("answered") or entry.get("copied") or _covered(rows, entry):
            continue
        rows.append(
            {
                "seq": state.next_seq(ws.state),
                "kind": "human-wait",
                "started": str(entry["shown"]),
                "ended": str(entry["answered"]),
                "reason": str(entry.get("reason") or "question"),
            }
        )
        written += 1
    applied = (
        [f"recorded {written} operator wait(s) of shown questions"] if written else []
    )
    if include_antigravity:
        ag_applied, _ = sync_antigravity_waits(
            ws,
            reason=reason,
            tool=tool,
            stage=stage,
            decision=decision,
            environ=environ,
            home=home,
        )
        applied += ag_applied
    return applied


def mark_copied(ws: Any) -> None:
    """Mark each answered entry that the saved lifecycle record covers, after
    the save, so no entry is marked for a row that was not saved."""
    if not any(
        e.get("answered") and not e.get("copied")
        for e in _read_entries(ws.root, ws.slug)
    ):
        return
    rows = ws.state.get("execution") or []
    with _changing(ws.root, ws.slug) as data:
        for entry in data["entries"]:
            if (
                entry.get("answered")
                and not entry.get("copied")
                and _covered(rows, entry)
            ):
                entry["copied"] = True
