"""Reading and writing one feature's `adlc.yml`, and nothing else.

This is the one place a lifecycle record reaches disk. `save` is the single
validation boundary: it runs the pure lifecycle rules and the path-aware
workspace location rules on the *proposed* state, refuses to write when either
reports a problem, and regenerates the timelines in the same process. Hand
edits used to separate those three acts, and a state that failed one of them
was found later by a test, after the invalid file and its rendered timeline
were both already committed.

The writer emits one fixed form; it does not preserve comments. A round-trip library
would add a dependency to keep comments that the workspaces do not have: the
template's key comments are dropped by the first hand edit already, and no
reader depends on them. What the writer does keep is what a reader and a
validator depend on — the three-line header, the top-level key order, an
instant emitted as a quoted string of exactly the accepted spelling, and a long
sentence folded rather than run off the right edge.

The observed instant and the current `HEAD` also live here, because every
lifecycle record states both and neither may be guessed.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

import yaml

from adlc import (
    clock,
    documents,
    execution,
    kpi,
    lifecycle,
    resolve_repo_root,
    resources,
    timeline,
    workflow_rules,
    workspace,
)

#: The header every state file opens with: the template's own first lines, so
#: the file the writer produces and the file a human starts from say the same
#: thing. It tells a reader what the file is before they read a single key,
#: which matters because the file looks like data and is in fact the project's
#: process record.
HEADER_LINES = 3


def header(_root: Path) -> str:
    lines = resources.read_reference("state-template.yml").splitlines(keepends=True)
    return "".join(lines[:HEADER_LINES])


#: Where a written line wraps, and the length past which a sentence is folded
#: instead. A folded sentence stays one value and reads as prose; a wrapped
#: quoted string does not.
LINE_WIDTH = 88
FOLD_ABOVE = 72


#: The closed operator list of the `operator-decides` rule, by key. The rule
#: owns the list; this copy lets code name an item without reading guidance
#: text at run time.
OPERATOR_ITEMS: tuple[str, ...] = (
    "direction-check",
    "approval",
    "question",
    "finding-decision",
    "risk-acceptance",
    "acceptance",
    "merge",
    "stop-or-resume",
    "paid-run",
    "outside-service",
)


class StateError(Exception):
    """A refusal a command reports to its caller, not a traceback.

    `next_action` is the one thing the caller does next: a concrete command,
    or the input to correct before running the same command again. A refusal
    that only says what is wrong leaves the caller to work the way out from
    the rule, and a command that starts a lifecycle stage is the wrong place to
    make somebody do that.

    Every refusal carries one, because `DEFAULT_NEXT_ACTION` fills in when a
    raise site has nothing more specific to say. A site that knows the exact
    command states it.

    `operator_item` names the item of `OPERATOR_ITEMS` that the next action
    needs from the operator; without one, the caller acts.
    """

    def __init__(
        self, message: str, next_action: str = "", operator_item: str = "", *, requirement: str = ""
    ) -> None:
        super().__init__(message)
        self.next_action = next_action
        self.operator_item = operator_item
        self.requirement = requirement


#: What to do when the raise site names nothing better. It fits every refusal
#: this command can make, because a refusal happens before the write: the
#: record is unchanged, so correcting the input and running again is always
#: available.
DEFAULT_NEXT_ACTION = "correct the input above and run the command again"

#: The next action for a refusal that came out of the record's own validators.
VALIDATE_NEXT_ACTION = "run `./adlc validate` to see every problem in the record"


def unreadable_record(error: Exception) -> str:
    """Describe a record-read failure without its text, which can quote file values."""
    return (
        f"the record cannot be read ({type(error).__name__}); it does not parse "
        "as a schema-4 state file"
    )


def refusal(error: StateError) -> str:
    """One refusal, as its caller reads it, with its `next (<actor>):` line.

    One formatter so the wording has one owner: five modules refuse, and five
    spellings of the same sentence would drift apart with nothing to catch it.
    """
    item = error.operator_item
    actor = f"operator, {item}" if item else "caller"
    action = error.next_action or DEFAULT_NEXT_ACTION
    tag = f"[{error.requirement}] " if error.requirement else ""
    return f"adlc: {tag}{error}\nadlc: next ({actor}): {action}"


@dataclass
class Workspace:
    """One feature's state file, its directory, and the parsed record."""

    root: Path
    slug: str
    path: Path
    state: dict[str, Any]
    loaded_bytes: bytes = field(default=b"", repr=False, compare=False)

    @property
    def directory(self) -> Path:
        return self.path.parent

    @property
    def archived(self) -> bool:
        """Whether this is a terminal record in the archive tree."""
        return workspace.is_archived(self.root, self.directory)

    @property
    def prefix(self) -> str:
        """The selected workspace directory as a repository-relative path.

        Every document path a command allocates or a brief prints is built on
        this one value, so an archived workspace and an active one produce
        their own paths from the same rule.
        """
        return self.directory.relative_to(self.root).as_posix()


def repo_root() -> Path:
    """The active checkout root resolved from `ADLC_CHECKOUT_ROOT` or Git."""
    return resolve_repo_root()


def now() -> str:
    """The observed instant, in the one spelling the record accepts."""
    return clock.utc_now().strftime(execution.INSTANT_FORMAT)


def head(root: Path) -> str:
    """The current commit, or `unknown` outside a checkout."""
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def load(root: Path, slug: str) -> Workspace:
    """The workspace a slug names. Raises `StateError` when it cannot be read."""
    problems = workspace.slug_problems(slug)
    if problems:
        raise StateError(problems[0], "pass a slug that meets the rule above")
    try:
        path = workspace.state_path(root, slug)
    except ValueError as error:
        raise StateError(str(error), "name one existing workspace") from error
    if not path.is_file():
        raise StateError(
            f"no workspace at {path.relative_to(root)}",
            f"open the feature with `./adlc begin specification {slug} --tool <tool>`",
        )
    try:
        raw = path.read_bytes()
        state = workspace.parse_yaml(raw.decode("utf-8"))
        if isinstance(state, dict) and execution.is_live(state):
            # Parse the nested record at the read boundary. Ordinary validation
            # problems remain reportable by status; an unreadable structure
            # must fail here before a command starts work with it.
            lifecycle.validate(state, root=root)
    except (
        yaml.YAMLError,
        UnicodeError,
        AttributeError,
        TypeError,
        KeyError,
        ValueError,
    ) as error:
        raise StateError(unreadable_record(error), VALIDATE_NEXT_ACTION) from error
    if not isinstance(state, dict):
        raise StateError(
            f"{path.relative_to(root)} does not parse as a state file",
            VALIDATE_NEXT_ACTION,
        )
    if not execution.is_live(state):
        raise StateError(
            f"{path.relative_to(root)} declares schema {state.get('schema')!r}: "
            f"only schema {execution.SCHEMA} is live; schema 1, 2, and 3 workspaces "
            "are frozen history and are not written",
            "leave this record as it is; it is closed history",
        )
    from adlc import events

    op = events.operation.get()
    if op and op.slug == slug and not op.stage:
        run = lifecycle.open_run(state) or {}
        op.stage = run.get("stage") or state.get("stage", "")
        checkpoint = (state.get("lead") or {}).get("checkpoint") or {}
        op.revision = checkpoint.get("input_fingerprint") or state.get("base_commit", "")
    return Workspace(root=root, slug=slug, path=path, state=state, loaded_bytes=raw)


def create(root: Path, slug: str, instant: str) -> Workspace:
    """A new workspace seeded from the state template.

    The template is the seed rather than a literal here so one file states the
    starting record; a second copy would drift from it silently.

    An active directory with no record — a feature folder the operator made
    with its brief — is adopted with every file in it. Its `timeline.md` is
    the one exception: `save` overwrites only a generated one, and it runs
    after the startup's Linear step, so an operator-written one is refused here,
    before that step.
    """
    problems = workspace.slug_problems(slug)
    if problems:
        raise StateError(problems[0], "pass a slug that meets the rule above")
    try:
        found = workspace.existing_workspace_dirs(root, slug)
        directory = workspace.active_workspace_dir(root, slug)
    except ValueError as error:
        raise StateError(str(error), "pass a slug that names one location") from error
    path = directory / workspace.STATE_FILE
    adoptable = (
        found == (directory,)
        and directory.is_dir()
        and not directory.is_symlink()
        and not (path.exists() or path.is_symlink())
    )
    if found and not adoptable:
        locations = ", ".join(item.relative_to(root).as_posix() for item in found)
        raise StateError(
            f"workspace {slug!r} already exists at {locations}",
            f"continue it with `./adlc next {slug}`, or choose another slug",
        )
    destination = directory / timeline.TIMELINE_FILE
    item = timeline.classify_content(root, destination, "")
    if item.problems:
        raise StateError(
            "refusing to adopt: " + "; ".join(item.problems),
            "inspect and move aside or restore the file, then repeat the command",
        )
    state = yaml.safe_load(resources.read_reference("state-template.yml"))
    state.update(
        slug=slug,
        title="",
        created=instant,
        updated=instant,
        base_commit=head(root),
    )
    # The directory is made by `save`, not here: a first scope the startup
    # checks refuse must leave nothing behind, or the retry finds a workspace
    # that "already exists" and holds no record.
    return Workspace(root=root, slug=slug, path=path, state=state)


def problems(ws: Workspace) -> list[str]:
    """Everything wrong with the proposed state, from all three validators.

    The document half runs here too, because the record's links point into
    files: a phase identifier the plan no longer states, or a repeated review
    whose filename names the wrong phase, is a broken link the state file cannot
    detect on its own.
    """
    found = lifecycle.validate(ws.state, root=ws.root) + workspace.validate_workspace(
        ws.root, ws.directory, ws.state
    )
    if not execution.is_live(ws.state):
        return found
    declared = ws.state.get("documents") or {}
    plan = str(declared.get("plan") or "")
    if plan and (ws.state.get("status") == "active" or "phases" in ws.state):
        found += documents.plan_problems(ws.root, plan)
    note = str(declared.get("operator_note") or "")
    if note:
        found += documents.operator_note_problems(ws.root, note)
    found += documents.inventory_plan_problems(ws.root, ws.state)
    found += documents.phase_map_problems(ws.root, ws.state)
    found += documents.repeated_review_problems(ws.root, ws.state)
    for entry in ws.state.get("history") or []:
        if (
            isinstance(entry, dict)
            and entry.get("stage") in workflow_rules.REVIEW_STAGES
            and "finding_records" not in entry
        ):
            found += documents.section_problems(ws.root, str(entry.get("review") or ""))
            if (
                "closure_findings" in entry
                and (ws.root / str(entry.get("review") or "")).is_file()
            ):
                found += documents.review_closure_problems(
                    ws.root,
                    entry["review"],
                    ws.state,
                    entry["stage"],
                    tuple(entry.get("phases") or []),
                    entry["verdict"],
                    before_seq=entry["seq"],
                    recorded_closures=entry["closure_findings"],
                    recorded_simplicity=entry.get("simplicity"),
                    recorded_findings=entry.get("findings"),
                )
    return found


def record_lock_path(directory: Path) -> Path:
    """Keep lock identity outside feature files and stable across archiving."""
    # Resolve the parent only: a symlinked workspace keeps its own name.
    directory = directory.parent.resolve() / directory.name
    features = directory.parent
    if features.name == "archive":
        features = features.parent
    if features.name != "features" or features.parent.name != "docs":
        raise StateError(
            f"not a feature directory: {directory}", "select a feature workspace"
        )
    return features.parent.parent / ".adlc-locks" / f"{directory.name}.lock"


@contextmanager
def record_lock(directory: Path, *, shared: bool = False) -> Iterator[TextIO]:
    """Lock one record without creating files or directories in its workspace."""
    path = record_lock_path(directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as note:
        fcntl.flock(note.fileno(), fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        try:
            note.seek(0)
            yield note
        finally:
            fcntl.flock(note.fileno(), fcntl.LOCK_UN)


def save(ws: Workspace) -> None:
    """Write a validated record pair and its calling session under one lock."""
    if ws.archived:
        active_prefix = workspace.features_dir(ws.root).as_posix()
        raise StateError(
            f"refusing to write archived workspace {ws.slug!r}; move it back to "
            f"{active_prefix}/{ws.slug} before a lifecycle write",
            f"move the workspace to {active_prefix}/{ws.slug} "
            "and run the command again",
        )
    with record_lock(ws.directory) as note:
        from adlc import lead

        previous = lead.check_save(ws)
        _save_pair(ws)
        note.seek(0)
        note.truncate()
        json.dump(
            {
                "session_id": os.environ.get("CLAUDE_CODE_SESSION_ID")
                or os.environ.get("CODEX_THREAD_ID", ""),
                "instant": now(),
            },
            note,
        )
        note.flush()
        if previous is not None:
            lead.update_card(ws, previous=previous)
    if (ws.root / ".adlc").is_dir():
        from adlc import install

        install.sync_open_run_state(ws.root, ws)


def write_timeline(ws: Workspace) -> Path | None:
    """Refresh one valid active report without changing its record or writer note."""
    if ws.archived:
        return None
    with record_lock(ws.directory):
        current = load(ws.root, ws.slug)
        from adlc import lead

        lead.require_writer(current)
        item = timeline.check_locked(ws.root, current.path, current.state)
        if item is not None and item.status == "invalid":
            return None
        found = timeline.check_problems(item)
        if found:
            raise StateError(
                "refusing to refresh timeline: " + "; ".join(found),
                "inspect and move aside or restore the file, then repeat the command",
            )
        return (
            item.path
            if item is not None and item.status in ("stale", "missing")
            else None
        )


def check_timeline_destination(
    ws: Workspace, *, verification_runs: list[dict[str, Any]] | None = None
) -> None:
    """Protect the persisted active report before changing either member of a pair."""
    destination = ws.directory / timeline.TIMELINE_FILE
    persisted = workspace.read_yaml(ws.path) if ws.path.is_file() else None
    if isinstance(persisted, dict) and persisted.get("status") == "closed":
        if (destination.exists() or destination.is_symlink()) and not timeline.is_owned(
            destination
        ):
            raise StateError(
                f"{destination.relative_to(ws.root)}: not a generated timeline",
                "inspect and move aside or restore the file, then repeat the command",
            )
        return
    content = ""
    if isinstance(persisted, dict):
        content = timeline.render(
            persisted,
            ws.path.relative_to(ws.root).as_posix(),
            kpi.collect(
                ws.root, persisted, ws.directory, verification_runs=verification_runs
            ),
        )
    item = timeline.classify_content(ws.root, destination, content)
    if item.problems:
        raise StateError(
            "refusing to write timeline: " + "; ".join(item.problems),
            "inspect and move aside or restore the file, then repeat the command",
        )


def _save_pair(ws: Workspace) -> None:
    """Validate, write once, and regenerate the timelines.

    Raises `StateError` with every problem when the proposed state is invalid;
    nothing reaches disk in that case. The timeline is rendered and its
    destination checked *before* the state is written, for the same reason:
    a state on disk beside a timeline the generator could not write is the
    split this writer exists to prevent, and it must not be the outcome of a
    command that reported success.
    """
    found = problems(ws)
    if found:
        raise StateError(
            "refusing to write an invalid record:\n  " + "\n  ".join(found),
            "correct each problem above; nothing was written, so the record on "
            "disk is unchanged",
        )
    destination = ws.directory / timeline.TIMELINE_FILE
    verification_runs = kpi.read_verification_runs(ws.root, ws.slug)
    check_timeline_destination(ws, verification_runs=verification_runs)
    relative = ws.path.relative_to(ws.root).as_posix()
    rendered = timeline.render(
        ws.state,
        relative,
        kpi.collect(
            ws.root, ws.state, ws.path.parent, verification_runs=verification_runs
        ),
    )
    text = dumps(ws.state, header(ws.root))
    ws.path.parent.mkdir(parents=True, exist_ok=True)
    workspace.write_text_atomically(ws.path, text)
    ws.loaded_bytes = text.encode("utf-8")
    workspace.write_text_atomically(destination, rendered)
    from adlc import lead

    lead.record_saved(ws, {workspace.STATE_FILE: text, timeline.TIMELINE_FILE: rendered})


def dumps(state: dict[str, Any], header_text: str = "") -> str:
    """The one fixed text of a state file."""
    ordered = {key: state[key] for key in execution.TOP_LEVEL if key in state}
    ordered.update({k: v for k, v in state.items() if k not in ordered})
    body = yaml.dump(
        ordered,
        Dumper=_Dumper,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
        width=LINE_WIDTH,
    )
    return header_text + body


def next_seq(state: dict[str, Any]) -> int:
    """The next event number, across history entries, passes, and interval rows.

    One counter for all three, because a `seq` is what a reader uses to order
    events that live in different lists.
    """
    seqs = [0]
    for entry in state.get("history") or []:
        if isinstance(entry, dict):
            seqs.append(_int(entry.get("seq")))
            for result in entry.get("resolution") or []:
                if isinstance(result, dict):
                    seqs.append(_int(result.get("seq")))
    for row in state.get("execution") or []:
        if isinstance(row, dict):
            seqs.append(_int(row.get("seq")))
    # Finished run rows can be gone while paid evidence still refers to them.
    # A reset must not assign that identity to unrelated execution.
    seqs.extend(_int(row.get("run")) for row in state.get("paid_runs") or [])
    seqs.extend(
        _int(d.get("spending", {}).get("run"))
        for d in state.get("decisions") or []
        if isinstance(d, dict)
    )
    return max(seqs) + 1


def next_id(state: dict[str, Any], letter: str) -> str:
    """The next durable `D<n>`, `Q<n>`, or `A<n>` for this feature.

    A `D` scans the decisions and an `A` the declared amendments. A `Q` scans the
    open questions *and* the answered ones, which a decision anchors with a
    `[Q<n>]` prefix: an answered question keeps its number forever, because an
    external record may already address the event by it.
    """
    used = {0}
    if letter == "A":
        for amendment in state.get("spec_amendments") or []:
            if isinstance(amendment, dict):
                used.add(_numbered(amendment.get("id"), "A"))
    elif letter == "D":
        for decision in state.get("decisions") or []:
            if isinstance(decision, dict):
                used.add(_numbered(decision.get("id"), "D"))
    elif letter == "Q":
        for question in state.get("open_questions") or []:
            used.add(_numbered(_question_id(question), "Q"))
        for decision in state.get("decisions") or []:
            if isinstance(decision, dict):
                text = str(decision.get("question") or "")
                if text.startswith("["):
                    used.add(_numbered(text[1 : text.find("]")], "Q"))
    else:
        raise ValueError(f"unknown identifier letter {letter!r}")
    return f"{letter}{max(used) + 1}"


def _question_id(question: Any) -> Any:
    if isinstance(question, dict):
        return question.get("id")
    return question


def _numbered(value: Any, letter: str) -> int:
    text = str(value or "")
    if not text.startswith(letter) or not text[1:].isdigit():
        return 0
    return int(text[1:])


def _int(value: Any) -> int:
    return value if type(value) is int else 0


class _Dumper(yaml.SafeDumper):
    """The fixed-form writer's emitter."""

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        # Indent list items under their key. PyYAML's default puts a `- ` in the
        # key's own column, which reads as a new top-level key to anyone
        # scanning the file, and every workspace and the template are indented.
        return super().increase_indent(flow, False)


def _represent_str(dumper: yaml.SafeDumper, value: str) -> yaml.Node:
    """Instants and empty values stay quoted; a long sentence is folded.

    An instant must survive the round trip as a string: every unquoted spelling
    of one is a `datetime` to the loader, and the record accepts exactly one
    quoted spelling. Folding is limited to a sentence that folds back to itself
    — a folded scalar rejoins its lines with single spaces, so a value carrying
    a double space or an edge space is quoted instead.
    """
    tag = "tag:yaml.org,2002:str"
    if value == "" or execution.INSTANT.match(value):
        return dumper.represent_scalar(tag, value, style='"')
    foldable = (
        len(value) > FOLD_ABOVE
        and "\n" not in value
        and "  " not in value
        and value == value.strip()
    )
    if foldable:
        return dumper.represent_scalar(tag, value, style=">")
    return dumper.represent_scalar(tag, value)


_Dumper.add_representer(str, _represent_str)
