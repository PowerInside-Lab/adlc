"""Process observations: the one entry shape of the record and the saved state.

An observation states one process event when it occurs: a note in the
recording party's own words, or an event a command saw. The record's
`observations` list holds them, and the coordinator's gitignored state holds
the entries that wait for the next commit to copy them. One module owns the
kinds, the shape, and the append rule, so the two lists cannot accept
different entries, and the record validator can import it without the
coordination module.

A note is the recording party's own line. It holds no raw prompt, terminal
output, issue text, personal identifier, or secret, because the record is
committed and its notes are posted on the Linear issue (`p6-safe-metadata`).
A note has no length limit: the record keeps it whole, and each Linear
rendering shows at most `RENDER_LIMIT` code units of it. The note commands
join its lines and refuse secret-shaped text before any write.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from adlc import execution, workflow_rules

#: The kinds a party records as a one-line note.
NOTE_KINDS: tuple[str, ...] = (
    "blocked",
    "unclear",
    "repeated",
    "tool-failure",
    "test-failure",
    "feedback",
    "assessment",
    "delivery-repair",
)
#: What a `tool-failure` note can say it is about: an `./adlc` command, Orca,
#: a test or lint tool, Git, the environment (database, network, permission,
#: or sandbox), a search (the agent named a file or a path that does not
#: exist), or something else. A note with no stated subject has no `subject`
#: key, and nothing adds `other` to it.
TOOL_FAILURE = "tool-failure"
SUBJECTS: tuple[str, ...] = (
    "adlc",
    "orca",
    "test",
    "git",
    "environment",
    "search",
    "other",
)
SUBJECT_HELP = f"what a {TOOL_FAILURE} note is about: one of {', '.join(SUBJECTS)}"
#: The close procedure's note for one failed delivery check. Its note starts
#: with the run number and the repair kind in the form `REPAIR_NOTE` states,
#: so the retrospective joins the note to its verification run without
#: reading prose; it never infers a repair from a later pass.
DELIVERY_REPAIR = "delivery-repair"
REPAIR_KINDS: tuple[str, ...] = (
    "code repair",
    "test repair",
    "changed target",
    "retry after transient failure",
)
REPAIR_NOTE = re.compile(
    r"^run (?P<run>[1-9][0-9]*): (?P<repair>"
    + "|".join(REPAIR_KINDS)
    + r")(?:, commit (?P<commit>[0-9a-f]{7,40}))?: \S"
)
#: A typed repair note in any letter case and spacing, with or without its
#: run; `normalized_repair_note` stores it in the `REPAIR_NOTE` form.
_TYPED_REPAIR_NOTE = re.compile(
    r"^(?:run\s*(?P<run>[0-9]+)\s*:\s*)?(?P<repair>"
    + "|".join(r"\s+".join(kind.split()) for kind in REPAIR_KINDS)
    + r")(?:\s*,\s*commit\s+(?P<commit>[0-9a-f]{7,40}))?\s*:\s*(?P<words>\S.*)$",
    re.IGNORECASE,
)
REPAIR_FORM = "run <seq>: <repair>[, commit <sha>]: <your words>"
#: The kinds a command or a hook writes when it sees the event; they hold no
#: note. `recording-started` marks the instant from which a record that
#: predates the list records observations.
COMMAND_KINDS: tuple[str, ...] = (
    "held",
    "failed-report",
    "unknown-report",
    "retry",
    "lost-wait",
    "release-pending",
    "question",
    "orca-error",
    "delivery-attempt",
    "restart",
    "usage-limit",
    "recording-started",
    "recovery-owned",
    "recovery-started",
    "recovery-dropped",
    "start-hold",
    "removed-outside-adlc",
)
KINDS: tuple[str, ...] = (*NOTE_KINDS, *COMMAND_KINDS)
#: Historical note-free command observation kinds accepted only on closed records.
_RETIRED_COMMAND_KIND = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
#: One start's hold before its dispatch: `at` is the end instant, `since` the
#: first held answer, so `append` never merges two holds.
START_HOLD = "start-hold"
#: An assignment that a load of `.driver.json` found absent or changed with
#: no ADLC write to explain it; `at` is the detection, an upper bound.
REMOVED_OUTSIDE_ADLC = "removed-outside-adlc"
#: How a start hold ended: each is one ADLC write, or the detection of a
#: write outside ADLC.
HOLD_RESULTS: tuple[str, ...] = (
    "dispatched",
    "dropped",
    "reset",
    "absent-start-removed",
    "replaced",
    REMOVED_OUTSIDE_ADLC,
    "superseded",
)
#: A request identity: `orca_cli.new_request_id`, a UUID.
REQUEST = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
#: Who recorded the entry. `backfill` is a later reconstruction from a named
#: source, which the reader must be able to tell from an entry written when
#: the event occurred.
SOURCES: tuple[str, ...] = ("agent", "coordinator", "operator", "command", "backfill")
#: The keys every entry states, in their written order.
KEYS: tuple[str, ...] = ("at", "stage", "source", "tool", "kind", "count")
RECORDING_STARTED = "recording-started"
#: The keys a kind states beyond `KEYS`. `orca-error` carries the stable
#: error code of a failed Orca call, never its message, which can hold worker
#: text; the two driver-state kinds carry only closed values. A hand edit of
#: `.driver.json` can put any text in these keys, and the record is committed
#: and posted on Linear, so `entry_problems` checks each value.
EXTRA_KEYS: dict[str, tuple[str, ...]] = {
    "orca-error": ("code",),
    START_HOLD: ("request", "since", "result"),
    REMOVED_OUTSIDE_ADLC: ("request",),
}
CODE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
#: The most UTF-16 code units of one note that a Linear rendering shows. Orca
#: cuts a comment read at 19,999 characters, and one snapshot of a note made
#: only of backticks takes about three times this bound plus 220 units, since
#: its fence grows with the longest backtick run. With the comment head, one
#: snapshot then stays below `linear.LATE_COMMENT_LIMIT`.
RENDER_LIMIT = 4_000
SHORTENED = " … (shortened; the full note is in the repository record)"


def snapshot(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy pending notes and validate every field before publication.

    Saved entries can change after input validation. Do not expose validator
    messages here: they can contain the rejected value.
    """
    captured: list[dict[str, Any]] = []
    for entry in entries:
        if entry.get("copied") or not (
            "note" in entry or entry.get("kind") in NOTE_KINDS
        ):
            continue
        note = {key: value for key, value in entry.items() if key != "copied"}
        # `command` covers the fixed notes that an `./adlc` command recorded
        # for the coordinator before those notes named their caller.
        if entry_problems(note, "observation") or note.get("source") not in (
            "operator",
            "coordinator",
            "agent",
            "command",
        ):
            raise ValueError("a pending observation has invalid publication fields")
        captured.append(note)
    return captured


def snapshot_marker(slug: str, entry: dict[str, Any]) -> str:
    """Identify the complete immutable note, including its occurrence count."""
    encoded = json.dumps(
        {
            "slug": slug,
            **{key: value for key, value in entry.items() if key != "copied"},
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return f"<!-- adlc-observation:{hashlib.sha256(encoded).hexdigest()} -->"


def fenced_lines(lines: list[str]) -> list[str]:
    """Render text as data with a fence longer than any text-controlled run."""
    longest = max(
        (len(run) for line in lines for run in re.findall(r"`+", line)), default=0
    )
    fence = "`" * max(3, longest + 1)
    return [f"{fence}text", *(lines or ["none"]), fence]


def snapshot_lines(slug: str, entries: list[dict[str, Any]]) -> list[str]:
    """Place exact marker records outside inert note text."""
    lines = ["## Observation snapshots", ""]
    for entry in entries:
        lines += [
            snapshot_marker(slug, entry),
            *fenced_lines(
                [
                    f"{entry['at']} · {entry['stage']} · {entry['source']} {entry['tool']} · "
                    f"{kind_label(entry)} ×{entry['count']} · {rendered_note(entry['note'])}"
                ]
            ),
            "",
        ]
    return lines


def kind_label(entry: dict[str, Any]) -> str:
    """The kind of `entry` as a report shows it, with its subject if it has one.

    Only a valid subject is shown: a hand edit of `.driver.json` can put any
    text there, and the Linear comments show the label.
    """
    kind = str(entry.get("kind") or "")
    subject = entry.get("subject")
    return f"{kind} ({subject})" if not subject_problems(subject, kind) else kind


def utf16_units(text: str) -> int:
    """The length of `text` in UTF-16 code units, the unit of Orca's cut."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def rendered_note(text: str) -> str:
    """`text` as a Linear rendering shows it: whole when it fits
    `RENDER_LIMIT`, else its longest prefix that ends on a code-point
    boundary, followed by `SHORTENED`, within the limit."""
    if utf16_units(text) <= RENDER_LIMIT:
        return text
    kept = 2 * (RENDER_LIMIT - utf16_units(SHORTENED))
    # A cut inside a surrogate pair leaves half a pair, which the decoder drops.
    prefix = text.encode("utf-16-le", "surrogatepass")[:kept]
    return prefix.decode("utf-16-le", "ignore") + SHORTENED


def one_line(text: str) -> str:
    """The non-blank lines of `text`, stripped and joined with one space."""
    return " ".join(line.strip() for line in text.splitlines() if line.strip())


def noted_repair_runs(entries: list[dict[str, Any]]) -> set[int]:
    """The runs that a `delivery-repair` note of `entries` names."""
    return {
        int(matched["run"])
        for entry in entries
        if isinstance(entry, dict) and entry.get("kind") == DELIVERY_REPAIR
        if (matched := REPAIR_NOTE.match(str(entry.get("note") or "")))
    }


def normalized_repair_note(
    note: str, failed_runs: list[int], noted_runs: set[int]
) -> tuple[str, str]:
    """`note` in the `REPAIR_NOTE` form and `""`, or `""` and the problem.

    The repair kind and the commit are read in any letter case and spacing
    and stored in lowercase, because the retrospective joins the note to its
    run through `REPAIR_NOTE`. A note that names its run keeps it. Without
    one, the run is the one failed delivery check of `failed_runs` that no
    noted run names; with none or several, the problem names the form, and
    the runs when there are several. The problem never quotes the note.
    """
    matched = _TYPED_REPAIR_NOTE.match(note.strip())
    if matched is None:
        return "", (
            f"a {DELIVERY_REPAIR} note reads '{REPAIR_FORM}', with <repair> one of "
            + ", ".join(REPAIR_KINDS)
            + "; 'run <seq>: ' can be left out when exactly one failed delivery "
            "check has no repair note"
        )
    if matched["run"] is not None:
        run = int(matched["run"])
    else:
        open_runs = sorted(set(failed_runs) - noted_runs)
        if len(open_runs) != 1:
            if open_runs:
                found = (
                    f"{len(open_runs)} failed delivery checks have no repair note "
                    f"(runs {', '.join(map(str, open_runs))})"
                )
            elif failed_runs:
                found = "every failed delivery check already has a repair note"
            else:
                found = "no delivery check failed in the local verification record"
            return "", f"{found}; name the run as 'run <seq>: <repair>: <your words>'"
        run = open_runs[0]
    repair = " ".join(matched["repair"].lower().split())
    commit = f", commit {matched['commit'].lower()}" if matched["commit"] else ""
    return f"run {run}: {repair}{commit}: {matched['words']}", ""


def note_problems(value: Any, where: str = "note", kind: str = "") -> list[str]:
    """A note: one non-empty line; a `delivery-repair` note also starts in
    the `REPAIR_NOTE` form. The note commands join the lines of a typed note
    and store a repair note in that form before this check, which also
    checks every stored entry.

    The problem never quotes the note, because a caller can print it.
    """
    if not isinstance(value, str) or not value.strip():
        return [f"{where} must be a non-empty string"]
    if "\n" in value or "\r" in value:
        return [f"{where} must be one line"]
    if kind == DELIVERY_REPAIR and not REPAIR_NOTE.match(value):
        return [
            f"{where} of a {DELIVERY_REPAIR} note must read '{REPAIR_FORM}', "
            "with <repair> one of " + ", ".join(REPAIR_KINDS)
        ]
    return []


def subject_problems(subject: Any, kind: str, where: str = "--subject") -> list[str]:
    """A stated subject: one of `SUBJECTS`, on a `tool-failure` note only.

    The problem never quotes the subject, because a hand edit of
    `.driver.json` can put any text there.
    """
    if kind != TOOL_FAILURE:
        return [f"{where} belongs only to a {TOOL_FAILURE} note"]
    if subject not in SUBJECTS:
        return [f"{where} must be one of {', '.join(SUBJECTS)}"]
    return []


def entry_problems(
    entry: Any, where: str, *, allow_retired_command_kinds: bool = False
) -> list[str]:
    """Every way one entry breaks the shape; `[]` when it holds."""
    if not isinstance(entry, dict):
        return [f"{where} must be a mapping"]
    kind = entry.get("kind")
    retired_command = (
        allow_retired_command_kinds
        and kind not in KINDS
        and entry.get("source") == "command"
        and isinstance(kind, str)
        and bool(_RETIRED_COMMAND_KIND.fullmatch(kind))
    )
    keys = list(KEYS)
    if kind in NOTE_KINDS:
        keys.append("note")
    extra = EXTRA_KEYS.get(str(kind), ())
    keys.extend(extra)
    found = [f"{where} misses key {key!r}" for key in keys if key not in entry]
    # An unknown kind is one problem, reported below, not also a key problem.
    allowed = (
        set(keys)
        if kind in KINDS or retired_command
        else {*keys, "note", *(key for stated in EXTRA_KEYS.values() for key in stated)}
    )
    excluded = set() if retired_command else {"subject"}
    found.extend(
        f"{where} has key {key!r}, which a {kind!r} entry does not state"
        for key in sorted(set(entry) - allowed - excluded)
    )
    if "subject" in entry and kind in KINDS:
        found.extend(subject_problems(entry["subject"], kind, f"{where}.subject"))
    if "at" in entry:
        found.extend(execution._instant_problems(entry["at"], f"{where}.at"))
    if "stage" in entry and entry["stage"] not in workflow_rules.STAGE_IDS:
        found.append(f"{where}.stage {entry['stage']!r} is not a stage id")
    if "source" in entry and entry["source"] not in SOURCES:
        found.append(
            f"{where}.source must be one of {SOURCES}, got {entry['source']!r}"
        )
    if "tool" in entry and entry["tool"] not in execution.TOOLS:
        found.append(
            f"{where}.tool must be one of {execution.TOOLS}, got {entry['tool']!r}"
        )
    if kind not in KINDS and not retired_command:
        found.append(f"{where}.kind must be one of {KINDS}, got {kind!r}")
    count = entry.get("count")
    if "count" in entry and (type(count) is not int or count < 1):
        found.append(
            f"{where}.count must be a whole number of 1 or more, got {count!r}"
        )
    if "note" in entry and kind in NOTE_KINDS:
        found.extend(note_problems(entry["note"], f"{where}.note", kind))
    found.extend(extra_key_problems(entry, where, extra))
    return found


def extra_key_problems(
    entry: dict[str, Any], where: str, keys: tuple[str, ...]
) -> list[str]:
    """Every way the values of `keys` (of `EXTRA_KEYS`) that `entry` holds
    break their rule; `[]` when they hold.

    A request is never quoted, because a hand edit can put any text there.
    `since` must not be after the entry's `at`.
    """
    found: list[str] = []
    if "code" in keys and "code" in entry:
        code = entry["code"]
        if not isinstance(code, str) or not CODE.match(code):
            found.append(f"{where}.code must match {CODE.pattern}, got {code!r}")
    if "request" in keys and "request" in entry:
        request = entry["request"]
        if request != "" and not (isinstance(request, str) and REQUEST.match(request)):
            found.append(f"{where}.request must be empty or a request id (a UUID)")
    if "since" in keys and "since" in entry:
        since = entry["since"]
        problems = execution._instant_problems(since, f"{where}.since")
        found.extend(problems)
        at = entry.get("at")
        if not problems and execution._is_instant(at) and since > at:
            found.append(f"{where}.since must not be after {where}.at")
    if "result" in keys and "result" in entry and entry["result"] not in HOLD_RESULTS:
        found.append(f"{where}.result must be one of {HOLD_RESULTS}")
    return found


def problems(state: dict[str, Any]) -> list[str]:
    """The record's `observations` list; `[]` when it holds or is absent."""
    if "observations" not in state:
        return []
    entries = state["observations"]
    if not isinstance(entries, list):
        return ["observations must be a list"]
    found: list[str] = []
    allow_retired = state.get("status") == "closed"
    for index, entry in enumerate(entries):
        found.extend(
            entry_problems(
                entry,
                f"observations[{index}]",
                allow_retired_command_kinds=allow_retired,
            )
        )
    markers = [
        index
        for index, entry in enumerate(entries)
        if isinstance(entry, dict) and entry.get("kind") == RECORDING_STARTED
    ]
    if len(markers) > 1:
        found.append(f"observations holds {len(markers)} {RECORDING_STARTED} entries")
    if markers and markers[0] != 0:
        found.append(f"observations[{markers[0]}] {RECORDING_STARTED} must be first")
    return found


def append(entries: list[dict[str, Any]], entry: dict[str, Any]) -> dict[str, Any]:
    """Append `entry`, or count it on an equal last entry; return the entry kept.

    A party that polls one condition sees it many times; a repeat raises the
    count instead of adding an entry per poll. Equal means every key except
    the instant and the count.
    """
    last = entries[-1] if entries else None
    if last is not None and _identity(last) == _identity(entry):
        last["count"] = int(last.get("count") or 1) + int(entry.get("count") or 1)
        return last
    entries.append(entry)
    return entry


def add_to_record(
    state: dict[str, Any], entry: dict[str, Any], *, merge: bool = True
) -> None:
    """Append one entry to the record, starting the list when it is absent.

    A record that predates the list gets one `recording-started` entry at the
    first entry's instant, so a reader can tell "nothing happened" from
    "nothing was recorded" for the time before it. `merge=False` appends the
    entry unchanged: a copy from the saved state must find its own entries
    again by equality, which a raised count would defeat.
    """
    if "observations" not in state:
        state["observations"] = [
            {
                "at": entry["at"],
                "stage": entry["stage"],
                "source": "command",
                "tool": entry["tool"],
                "kind": RECORDING_STARTED,
                "count": 1,
            }
        ]
    if merge:
        append(state["observations"], entry)
    else:
        state["observations"].append(entry)


def _identity(entry: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(
        sorted(
            (key, value) for key, value in entry.items() if key not in ("at", "count")
        )
    )
