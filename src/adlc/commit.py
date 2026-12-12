"""`./adlc commit`: the one operation that commits a completed stage's work.

Every completed stage commits its feature work before a successor runs, in a
manual session and under the driver alike, so the record and the code it
describes reach the branch together and the driver can check a committed
result instead of a report of one.

The commit is path-limited on purpose. `git add` followed by an unrestricted
`git commit` commits the whole index, including files somebody else staged
before the command ran; a diagnostic reproduced exactly that. `git commit
--only -- <files>` commits the working-tree content of the named files and
leaves every other index entry and working-tree byte as it found them, which
is what "leave unrelated work intact" means in Git's own terms.

The selection is the feature workspace plus the paths the caller names,
expanded to the literal changed files inside them. A selected file whose
index differs from both HEAD and the working tree commits its working tree
when that tree still holds every line the index adds over HEAD; otherwise it
is refused until the caller reconciles it: `--only` would commit the working
tree and silently drop the staged-only lines, and path selection is not
permission to lose content. Line containment decides, not `git apply -R
--check`: a staged hunk with no trailing context must match at the end of the
file, so that check refuses a working tree that only appended to it.

The commit names the feature, its stage, and the selection in Git trailers,
so the driver's completion check accounts for every path the commit changed,
deletions and renames included, and the worker's report names only the paths
of its other commits. After a phase commit of a multi-phase implement
assignment it prints the worker's next step from the phase's context check.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from adlc import lifecycle, state, timeline, workspace
from adlc.state import StateError, Workspace

#: The trailers of a commit that `./adlc commit` made: the feature's slug, the
#: record's stage, and the selection as one JSON array of repository paths.
FEATURE_TRAILER = "ADLC-Feature"
STAGE_TRAILER = "ADLC-Stage"
PATHS_TRAILER = "ADLC-Paths"
#: The completing worker's entry, ownership, and harness session, on each
#: completion commit (`coordination.completion_trailers`).
COMPLETION_TRAILER = "ADLC-Completion"


@dataclass(frozen=True)
class Result:
    """What the command did, for the human line and the driver's check."""

    commit: str
    parent: str
    paths: tuple[str, ...]
    unchanged: bool = False
    #: The worker's next step after a phase commit of a multi-phase
    #: implement assignment (`coordination.next_phase_step`).
    next_step: tuple[str, ...] = ()

    def lines(self) -> list[str]:
        if self.unchanged:
            return ["nothing to commit: the selected content already equals HEAD"]
        return [
            f"committed {self.commit} (parent {self.parent})",
            *(f"  {path}" for path in self.paths),
            *self.next_step,
        ]

    def as_json(self) -> str:
        return json.dumps(
            {
                "commit": self.commit,
                "parent": self.parent,
                "paths": list(self.paths),
                "unchanged": self.unchanged,
            }
        )


@dataclass(frozen=True)
class _Entry:
    status: str
    path: str
    extra: tuple[str, ...] = field(default_factory=tuple)


def run(
    ws: Workspace,
    *,
    paths: tuple[str, ...],
    message: str,
    copy_pending_observations: bool = True,
) -> Result:
    """Commit the feature workspace and the named paths, and nothing else.

    The record is read again under the coordination lock, because the
    observation copy saves it: the caller's `ws` can predate a `begin` or a
    `spend start` that another command saved since, and saving that older
    snapshot would erase the write, such as a spending reservation. `git
    commit` runs after the lock is released: its hooks run the lint, type, and
    record checks, and every locked command of the feature would wait for them.
    The delivery-boundary artifact passes `copy_pending_observations=False`
    because late observations stay outside the closed execution record.
    """
    if not message.strip():
        raise StateError(
            "a completion commit states its message",
            "run the same command with --message '<stage>(<slug>): <what shipped>'",
        )
    # Imported here: `coordination` imports this module.
    from adlc import coordination

    with coordination.coordination_lock(ws.directory / coordination.STATE_FILE):
        ws = state.load(ws.root, ws.slug)
        from adlc import lead

        lead.require_writer(ws)
        if lifecycle.open_run(ws.state) is not None:
            raise StateError(
                "a run is open: a completion commit closes a completed stage, and "
                "this one has not finished",
                f"run `./adlc finish {ws.slug} …` or `./adlc resolve-pass {ws.slug} "
                "…` first",
            )
        selection = _selection(ws, paths)
        check_staged_content(ws.root, selection)
        selected_records = []
        for path in workspace.state_paths(ws.root):
            report = path.with_name(timeline.TIMELINE_FILE).relative_to(ws.root)
            if any(
                report == Path(selected) or Path(selected) in report.parents
                for selected in selection
            ):
                selected_records.append(path)
        # Keep a fully staged generated report fully staged after refresh.
        # Otherwise the later guard treats its replaced digest as lost staged
        # text. Partial staging still uses the unchanged preservation check.
        fully_staged_reports = []
        for path in selected_records:
            report = (
                path.with_name(timeline.TIMELINE_FILE).relative_to(ws.root).as_posix()
            )
            if (
                _git(
                    ws.root,
                    "--literal-pathspecs",
                    "diff",
                    "--quiet",
                    "--",
                    report,
                    check=False,
                ).returncode
                == 0
                and _git(
                    ws.root,
                    "--literal-pathspecs",
                    "diff",
                    "--cached",
                    "--quiet",
                    "--",
                    report,
                    check=False,
                ).returncode
                == 1
            ):
                fully_staged_reports.append(report)
        if copy_pending_observations:
            coordination.copy_observations(ws)
        for path in selected_records:
            state.write_timeline(state.load(ws.root, path.parent.name))
        for report in fully_staged_reports:
            if (
                _git(
                    ws.root,
                    "--literal-pathspecs",
                    "diff",
                    "--quiet",
                    "--",
                    report,
                    check=False,
                ).returncode
                == 1
            ):
                _git(ws.root, "--literal-pathspecs", "add", "--", report)
        trailers = (
            *feature_trailers(ws, selection),
            *(lead.completion_trailers(ws) if lead.enabled(ws.state)
              else coordination.completion_trailers(ws)),
        )
        next_step = coordination.next_phase_step(ws)
    result = commit_paths(ws.root, selection, message, trailers=trailers)
    return replace(result, next_step=next_step)


def feature_trailers(ws: Workspace, selection: list[str]) -> tuple[str, str, str]:
    """The trailers that prove `./adlc` committed `selection` for the feature.

    The coordinator accepts a commit after a completion only with them, so
    each commit that ADLC makes on a feature branch carries them.
    """
    return (
        f"{FEATURE_TRAILER}: {ws.slug}",
        f"{STAGE_TRAILER}: {ws.state.get('stage') or 'none'}",
        f"{PATHS_TRAILER}: {json.dumps(selection)}",
    )


def commit_paths(
    root: Path,
    selection: list[str],
    message: str,
    *,
    trailers: tuple[str, ...] = (),
) -> Result:
    """Commit the changed files under `selection`, and nothing else.

    The shared half of `run`, which `./adlc archive` also uses for the paths
    its move changed: a moved record left uncommitted is a step the operator
    must remember, and an unrestricted commit would take their staged work.
    """
    head = _git(root, "rev-parse", "--verify", "HEAD", check=False)
    if head.returncode != 0:
        raise StateError(
            "the repository has no commit yet",
            "make the first commit with `git commit`, then run the same command again",
        )
    parent = head.stdout.strip()
    if (
        _git(root, "rev-parse", "--verify", "-q", "MERGE_HEAD", check=False).returncode
        == 0
    ):
        raise StateError(
            "a merge is in progress",
            "finish or abort the merge, then run the same command again",
        )
    entries = _changed(root, selection)
    if any("U" in e.status for e in entries):
        raise StateError(
            "a selected path has an unresolved merge conflict: "
            + ", ".join(e.path for e in entries if "U" in e.status),
            "resolve the conflict, then run the same command again",
        )
    check_staged_content(root, selection)
    files: list[str] = []
    for entry in entries:
        files.append(entry.path)
        files.extend(entry.extra)
    files = sorted(set(files))
    if not files:
        return Result(commit=parent, parent=parent, paths=(), unchanged=True)
    untracked = [e.path for e in entries if e.status == "??"]
    if untracked:
        _git(
            root,
            "--literal-pathspecs",
            "add",
            "--intent-to-add",
            "--pathspec-from-file=-",
            "--pathspec-file-nul",
            input_text="\0".join(untracked) + "\0",
        )
    committed = subprocess.run(
        [
            "git",
            "--literal-pathspecs",
            "commit",
            "--only",
            "-m",
            message,
            *(f"--trailer={trailer}" for trailer in trailers),
            "--pathspec-from-file=-",
            "--pathspec-file-nul",
        ],
        input="\0".join(files) + "\0",
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if committed.returncode != 0:
        raise StateError(
            "git commit failed (exit "
            f"{committed.returncode}); the selected files stay in the working tree "
            "for the retry:\n" + (committed.stdout + committed.stderr).strip(),
            "correct what the hook or git reported, then run the same command again",
        )
    for output in (committed.stdout, committed.stderr):
        if output:
            print(output, end="", file=sys.stderr)
    new_head = _git(root, "rev-parse", "HEAD").stdout.strip()
    if new_head == parent:
        return Result(commit=parent, parent=parent, paths=(), unchanged=True)
    drift = _changed(root, selection)
    if drift:
        raise StateError(
            f"committed {new_head}, but a selected file still differs from it: "
            + ", ".join(sorted({e.path for e in drift})),
            "review the remaining change (a hook may have edited it), verify, and "
            "run the same command again",
        )
    return Result(commit=new_head, parent=parent, paths=tuple(files))


def check_staged_content(root: Path, selection: list[str]) -> None:
    """Refuse loss of selected staged bytes before any ADLC or Git write."""
    entries = _changed(root, selection)
    stale = [
        e.path
        for e in entries
        if e.status[0] in "MARC"
        and e.status[1] in "MD"
        and _drops_staged_lines(root, e.path)
    ]
    if stale:
        raise StateError(
            "a selected file has staged content its working tree no longer "
            "holds: " + ", ".join(stale) + "; committing it would drop those "
            "staged hunks",
            "run `git add -- <path>` to take the working tree, or restore the "
            "staged content, then run the same command again",
        )


def _selection(ws: Workspace, paths: tuple[str, ...]) -> list[str]:
    """The pathspecs, repository-relative.

    A path outside the tree is refused, and so is a value that names no
    existing path and no change: several paths passed as one shell word name
    one path with spaces, and the commit would take only the workspace.
    A deleted file names a change, so it stays a selection.
    """
    root = ws.root.resolve()
    selected = [workspace.relative_workspace_dir(ws.root, ws.slug).as_posix()]
    absent: list[str] = []
    for raw in paths:
        candidate = Path(raw)
        absolute = (
            candidate if candidate.is_absolute() else root / candidate
        ).resolve()
        try:
            relative = absolute.relative_to(root)
        except ValueError as error:
            raise StateError(
                f"path {raw!r} is outside the repository",
                "pass repository-relative paths",
            ) from error
        if relative == Path("."):
            raise StateError(
                "the repository root is not a selection: name the changed paths",
                "pass the files or directories this stage changed",
            )
        selected.append(relative.as_posix())
        if not absolute.exists() and not _changed(root, [relative.as_posix()]):
            absent.append(raw)
    if absent:
        raise StateError(
            "--paths names no existing path and no change: "
            + ", ".join(repr(raw) for raw in absent),
            _paths_correction(paths, absent),
        )
    return sorted(set(selected))


def _paths_correction(paths: tuple[str, ...], absent: list[str]) -> str:
    """The next action for refused `--paths` values; a refused value with
    whitespace in it is most likely several paths in one shell word."""
    if not any(character.isspace() for raw in absent for character in raw):
        return (
            "name each file or directory this stage changed, and a deleted file "
            "by its old path"
        )
    words = [
        word for raw in paths for word in (raw.split() if raw in absent else [raw])
    ]
    return f"pass one argument per path: `--paths {shlex.join(words)}`"


def _changed(root: Path, selection: list[str]) -> list[_Entry]:
    output = _git(
        root,
        "--literal-pathspecs",
        "status",
        "--porcelain",
        "-z",
        "-uall",
        "--",
        *selection,
    ).stdout
    features = workspace.features_dir(root)

    def private(name: str) -> bool:
        path = Path(name)
        return path.parent.parent == features and (
            path.name.startswith((".lead.json", ".driver.json", ".operator-question.json"))
            or path.match("child-*.json")
        )

    return [entry for entry in _entries(output)
            if not any(private(name) for name in (entry.path, *entry.extra))]


def _drops_staged_lines(root: Path, path: str) -> bool:
    """True when a line the index adds over HEAD is missing from the tree."""
    head = Counter(_blob_lines(root, f"HEAD:{path}"))
    index = Counter(_blob_lines(root, f":{path}"))
    file = root / path
    tree = Counter(file.read_bytes().splitlines() if file.is_file() else [])
    return any(
        tree[line] < count for line, count in index.items() if count > head[line]
    )


def _blob_lines(root: Path, revision: str) -> list[bytes]:
    """The lines of one blob; none when the revision has no such file."""
    shown = subprocess.run(
        ["git", "cat-file", "blob", revision],
        cwd=root,
        capture_output=True,
        check=False,
    )
    return shown.stdout.splitlines() if shown.returncode == 0 else []


def _entries(output: str) -> list[_Entry]:
    entries: list[_Entry] = []
    items = output.split("\0")
    index = 0
    while index < len(items):
        item = items[index]
        index += 1
        if len(item) < 4:
            continue
        status, path = item[:2], item[3:]
        extra: tuple[str, ...] = ()
        if ("R" in status or "C" in status) and index < len(items):
            extra = (items[index],)
            index += 1
        entries.append(_Entry(status=status, path=path, extra=extra))
    return entries


def _git(
    root: Path, *args: str, check: bool = True, input_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        input=input_text,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and result.returncode != 0:
        raise StateError(
            f"git {' '.join(args[:2])} failed: {result.stderr.strip()}",
            "inspect the repository state, then run the same command again",
        )
    return result
