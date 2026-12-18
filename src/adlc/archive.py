"""Move terminal ADLC workspaces into their one permanent archive location.

The operation plans every move and text rewrite before it changes the working
tree.  This is necessary because a repository-wide citation rewrite can touch
files far from the selected workspace, and a failure after only one move would
leave the lifecycle record in two different shapes.

The destination must not exist and the source record must be terminal.  An
overwrite or a move of live work can destroy a lifecycle record that a commit
revert cannot restore after the source is gone.  After a successful move, the
old location stays empty.  It has no symlink, stub, or fallback lookup, because
two paths for one record make the selected record depend on lookup order.
"""

from __future__ import annotations

import fcntl
import os
import re
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import yaml

from adlc import (
    commit,
    config,
    execution,
    kpi,
    lifecycle,
    state,
    timeline,
    verify,
    workspace,
)
from adlc.state import StateError, Workspace


def _provenance_exclusions(
    root: Path,
) -> tuple[config.ProvenanceExclusionConfig, ...]:
    return config.load_config(root).provenance_exclusions

_MARKDOWN_LINK = re.compile(
    r"(?P<prefix>!?\[[^\]\n]*\]\()"
    r"(?P<destination><[^>\n]+>|(?:[^()\s]|\([^()\n]*\))+)"
    r"(?P<suffix>[^)]*)\)"
)
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


@dataclass(frozen=True)
class ArchiveItem:
    """One selected source, its destination, and its plain YAML record."""

    slug: str
    source: Path
    destination: Path
    record: dict[str, Any]
    already_archived: bool = False

    @property
    def live(self) -> bool:
        return execution.is_live(self.record)


@dataclass
class ArchivePlan:
    """The complete in-memory result that may be applied as one operation."""

    items: tuple[ArchiveItem, ...]
    tracked: tuple[Path, ...]
    final_bytes: dict[Path, bytes]
    originals: dict[Path, bytes]
    changed_paths: set[Path]


def run(
    root: Path,
    slugs: Iterable[str],
    *,
    emit: Callable[[str], None] = print,
    inject_failure: str = "",
) -> list[str]:
    """Archive all `slugs`, or leave the working tree unchanged.

    `inject_failure` is a unit-test seam.  Production callers leave it empty.
    The accepted value `writes` names the completed mutation step.
    """
    root = root.resolve()
    selected = tuple(slugs)
    plan = _preflight(root, selected)
    moving = tuple(item for item in plan.items if not item.already_archived)
    lines = [
        (
            f"adlc: archive preflight: {len(plan.items)} selected, "
            f"{len(moving)} to move, {len(plan.items) - len(moving)} already archived"
        )
    ]
    for exclusion in _provenance_exclusions(root):
        lines.append(
            "adlc: provenance exclusion: "
            f"{exclusion.paths[0].as_posix()} — {exclusion.reason}"
        )
    for item in plan.items:
        outcome = "already complete" if item.already_archived else "to be moved"
        lines.append(
            f"adlc: {item.slug}: {outcome} at "
            f"{item.destination.relative_to(root).as_posix()}"
        )
    lines.append(
        f"adlc: archive preflight: {len(plan.tracked)} tracked paths scanned; "
        f"{len(plan.changed_paths)} changed paths planned"
    )
    for line in lines:
        emit(line)

    if not moving:
        commit_lines = _commit(root, plan, selected)
        _delete_local_verification(root, plan.items)
        done = [
            "adlc: archive complete: all selected workspaces were already archived",
            *commit_lines,
        ]
        for line in done:
            emit(line)
        return [*lines, *done]

    archive_dir = workspace.archive_dir(root)
    features_dir = workspace.features_dir(root)
    created_archive = not (root / archive_dir).exists()
    workspace_moves: list[tuple[Path, Path]] = []
    try:
        (root / archive_dir).mkdir(parents=True, exist_ok=True)
        for item in moving:
            item.source.rename(item.destination)
            workspace_moves.append((item.source, item.destination))

        for relative, content in plan.final_bytes.items():
            target = root / relative
            if target.read_bytes() != content:
                target.write_bytes(content)
        _fail_if_requested(inject_failure, "writes")

        _post_move_problems(root, plan)
    except Exception as error:
        rollback_error = _rollback(
            root,
            plan,
            workspace_moves=workspace_moves,
            remove_archive=created_archive,
        )
        if rollback_error is not None:
            raise StateError(
                f"archive failed ({error}); rollback also failed ({rollback_error})",
                "neither the move nor its rollback completed: restore each path that "
                f"`git status -- {features_dir.as_posix()}` lists as changed with `git restore "
                "--source=HEAD --staged --worktree -- <path>`, remove the partial "
                "archive directories it lists as untracked, then run the same "
                "command again",
            ) from error
        if isinstance(error, StateError):
            raise
        raise StateError(
            f"archive failed and was rolled back: {error}",
            "the tree is unchanged; correct the cause above and run archive again",
        ) from error

    done = [
        f"adlc: archived {item.slug} at "
        f"{item.destination.relative_to(root).as_posix()}; validation passed"
        for item in moving
    ]
    done.append(
        f"adlc: archive complete: {len(moving)} moved; "
        f"{len(plan.changed_paths)} changed paths"
    )
    done += _commit(root, plan, selected)
    _delete_local_verification(root, plan.items)
    for line in done:
        emit(line)
    return [*lines, *done]


def _delete_local_verification(root: Path, items: tuple[ArchiveItem, ...]) -> None:
    """Delete local verification storage after the archive commit succeeds."""
    for item in items:
        workspace.verification_path(root, item.slug).unlink(missing_ok=True)


def _commit(root: Path, plan: ArchivePlan, slugs: tuple[str, ...]) -> list[str]:
    """Commit exactly the paths the archive moved or rewrote.

    A moved record left uncommitted was a step the operator had to remember,
    and the path limit leaves every other change as it was. An archive whose
    paths are already committed commits nothing, so a rerun after a refused
    commit hook finishes the commit.
    """
    directories = tuple(
        directory.relative_to(root)
        for item in plan.items
        for directory in (item.source, item.destination)
    )
    selection = {
        path.as_posix()
        for path in plan.changed_paths
        if not any(path.is_relative_to(directory) for directory in directories)
    }
    for item in plan.items:
        selection.add(item.source.relative_to(root).as_posix())
        selection.add(item.destination.relative_to(root).as_posix())
    names = ",".join(sorted(set(slugs)))
    result = commit.commit_paths(
        root,
        sorted(selection),
        f"archive({names}): move the terminal records to "
        f"{workspace.archive_dir(root).as_posix()}/",
    )
    return [f"adlc: {line}" for line in result.lines()]


def _preflight(root: Path, slugs: tuple[str, ...]) -> ArchivePlan:
    """Return the complete operation, or one refusal with all found problems."""
    problems: list[str] = []
    if not slugs:
        raise StateError(
            "archive needs at least one feature slug",
            "pass one or more slugs: `./adlc archive <slug> [<slug> ...]`",
        )
    duplicates = sorted({slug for slug in slugs if slugs.count(slug) > 1})
    if duplicates:
        problems.append(f"duplicate archive slugs: {', '.join(duplicates)}")

    archive_dir = workspace.archive_dir(root)
    archive_root = root / archive_dir
    if archive_root.is_symlink():
        problems.append(f"archive {archive_dir.as_posix()} is a symlink")
    items: list[ArchiveItem] = []
    for slug in dict.fromkeys(slugs):
        try:
            items.append(_preflight_item(root, slug))
        except StateError as error:
            problems.append(f"{slug}: {error}")
    if problems:
        raise StateError(
            "archive preflight failed:\n  " + "\n  ".join(problems),
            "correct each problem above; no record was moved",
        )

    moving = tuple(item for item in items if not item.already_archived)
    if not moving:
        recovered = _uncommitted_citation_rewrites(root, tuple(items))
        return ArchivePlan(tuple(items), (), {}, {}, recovered)

    tracked = _tracked_paths(root)
    tracked_set = set(tracked)
    moved_files: dict[Path, Path] = {}
    originals: dict[Path, bytes] = {}
    for item in moving:
        for path in sorted(item.source.rglob("*")):
            if path.is_symlink():
                problems.append(f"{path.relative_to(root).as_posix()} is a symlink")
                continue
            if not path.is_file():
                continue
            relative = path.relative_to(root)
            if path.name == ".adlc.lock" and relative not in tracked_set:
                with path.open("r") as lock:
                    try:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError as error:
                        raise StateError(
                            f"{relative} is locked", "wait for its writer to finish"
                        ) from error
                    if path.stat().st_size == 0:
                        continue
            if relative not in tracked_set:
                problems.append(f"{relative.as_posix()} is not tracked")
            destination = item.destination / path.relative_to(item.source)
            moved_files[relative] = destination.relative_to(root)
            originals[relative] = path.read_bytes()

    needles = _replacement_pairs(root, moving)
    citation_files: set[Path] = set()
    for relative in tracked:
        path = root / relative
        if not path.exists() or path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        matching = [old for old, _new in needles if old.encode() in data]
        if not matching:
            continue
        if b"\0" in data:
            problems.append(
                f"tracked binary {relative.as_posix()} contains an archive locator"
            )
            continue
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            problems.append(
                f"tracked file {relative.as_posix()} contains an archive locator "
                "but is not UTF-8 text"
            )
            continue
        citation_files.add(relative)
        originals.setdefault(relative, data)

    for exclusion in _provenance_exclusions(root):
        current = next(
            (path for path in exclusion.paths if (root / path).is_file()), None
        )
        if current is None:
            continue
        try:
            text = (root / current).read_text(encoding="utf-8")
            _protected_ranges(root, current, text)
        except (OSError, UnicodeDecodeError, StateError) as error:
            problems.append(str(error))

    caller = _invoking_slug(root)
    dirty = verify.uncommitted(root, caller)
    touched = set(moved_files) | citation_files | _deleted_citation_files(root, needles)
    source_prefixes = tuple(
        f"{item.source.relative_to(root).as_posix()}/" for item in moving
    )
    dirty_touched = sorted(
        path
        for path in dirty
        if Path(path) in touched or path.startswith(source_prefixes)
    )
    if dirty_touched:
        problems.append(
            "paths the archive operation will move or rewrite are dirty: "
            + ", ".join(dirty_touched)
        )
    if problems:
        raise StateError(
            "archive preflight failed:\n  " + "\n  ".join(problems),
            "correct each problem above; no record was moved",
        )

    final_bytes: dict[Path, bytes] = {}
    changed_paths: set[Path] = set()
    for old_relative, original in originals.items():
        new_relative = moved_files.get(old_relative, old_relative)
        content = original
        needs_text = old_relative in citation_files or old_relative.suffix == ".md"
        if needs_text:
            try:
                text = original.decode("utf-8")
            except UnicodeDecodeError as error:
                raise StateError(
                    f"moved Markdown file {old_relative.as_posix()} is not UTF-8",
                    "re-encode the file as UTF-8",
                ) from error
            text = _transform_text(
                root,
                old_relative,
                new_relative,
                text,
                moving,
                needles,
            )
            content = text.encode("utf-8")
        final_bytes[new_relative] = content
        if old_relative != new_relative:
            changed_paths.update((old_relative, new_relative))
        elif content != original:
            changed_paths.add(new_relative)

    # A different checkout may have only the committed timeline. In that case
    # keep its measurements and the relocated links already in final_bytes.
    for item in moving:
        if not item.live:
            continue
        source_report = item.source / timeline.TIMELINE_FILE
        if not timeline.is_owned(source_report):
            raise StateError(
                f"{source_report.relative_to(root)} is not an owned generated timeline",
                "inspect and move aside or restore the file, then repeat the command",
            )
        if not kpi.has_verification_file(root, item.slug):
            continue
        state_relative = (item.destination / workspace.STATE_FILE).relative_to(root)
        record = yaml.safe_load(final_bytes[state_relative])
        rendered = timeline.render(
            record,
            state_relative.as_posix(),
            kpi.collect(root, item.record, item.source),
        )
        report_relative = (item.destination / timeline.TIMELINE_FILE).relative_to(root)
        final_bytes[report_relative] = _transform_text(
            root,
            source_report.relative_to(root),
            report_relative,
            rendered,
            moving,
            needles,
        ).encode("utf-8")

    transformed_problems = _transformed_state_problems(root, moving, final_bytes)
    link_problems = _moved_link_problems(root, moving, final_bytes, originals)
    residual = _residual_problems(root, moving, needles, moved_files, final_bytes)
    if transformed_problems or link_problems or residual:
        raise StateError(
            "archive preflight failed:\n  "
            + "\n  ".join((*transformed_problems, *link_problems, *residual)),
            "correct each problem above; the move was preflighted, not applied",
        )
    return ArchivePlan(
        tuple(items),
        tracked,
        final_bytes,
        originals,
        changed_paths,
    )


def _uncommitted_citation_rewrites(
    root: Path, items: tuple[ArchiveItem, ...]
) -> set[Path]:
    """Recover exact external rewrites after a move whose commit failed."""
    changed = subprocess.run(
        ["git", "diff", "HEAD", "--name-only", "-z"],
        cwd=root,
        capture_output=True,
        check=True,
    )
    pairs = _replacement_pairs(root, items)
    recovered: set[Path] = set()
    for name in changed.stdout.decode("utf-8").split("\0"):
        if not name:
            continue
        relative = Path(name)
        path = root / relative
        if not path.is_file() or any(
            path.is_relative_to(item.destination) for item in items
        ):
            continue
        previous = subprocess.run(
            ["git", "show", f"HEAD:{name}"], cwd=root, capture_output=True, check=False
        )
        if previous.returncode or not any(
            old.encode() in previous.stdout for old, _ in pairs
        ):
            continue
        try:
            original = previous.stdout.decode("utf-8")
            expected = _transform_text(
                root, relative, relative, original, items, pairs
            ).encode("utf-8")
        except UnicodeDecodeError:
            continue
        if expected == path.read_bytes() and expected != previous.stdout:
            recovered.add(relative)
    return recovered


def _preflight_item(root: Path, slug: str) -> ArchiveItem:
    slug_errors = workspace.slug_problems(slug)
    if slug_errors:
        raise StateError(
            slug_errors[0],
            "pass a slug that meets the rule above",
        )
    source = workspace.active_workspace_dir(root, slug)
    destination = workspace.archived_workspace_dir(root, slug)
    source_present = source.exists() or source.is_symlink()
    destination_present = destination.exists() or destination.is_symlink()
    if source_present and destination_present:
        raise StateError(
            "active and archived locations both exist; lookup order cannot select "
            "the lifecycle record",
            "delete or merge one of the two locations, so one slug names one record",
        )
    if not source_present and not destination_present:
        raise StateError(
            "no active source or complete archived destination exists",
            "name a slug with an active workspace, or one already archived completely",
        )
    if destination_present:
        record = _read_record(root, destination)
        found = _archived_completion_problems(root, slug, destination, record)
        if found:
            raise StateError(
                "archive destination exists but is not a complete archived record: "
                + "; ".join(found),
                "complete the archived record, or remove it and archive the active one",
            )
        return ArchiveItem(slug, source, destination, record, True)

    _regular_contained_directory(root, source, "active workspace")
    _safe_destination(root, destination)
    record = _read_record(root, source)
    found = _terminal_problems(record, root=root)
    if found:
        raise StateError(
            "; ".join(found),
            "complete the archived record, or archive the active workspace instead",
        )
    declared_slug = record.get("slug")
    if declared_slug not in (None, slug):
        raise StateError(
            f"state declares slug {declared_slug!r}, not selected slug {slug!r}",
            "correct `slug:` in the state file, or select the slug it declares",
        )

    local_note = source / workspace.OPERATOR_NOTE_FILE
    local_present = local_note.exists() or local_note.is_symlink()
    if local_present and (local_note.is_symlink() or not local_note.is_file()):
        raise StateError(
            "workspace-local operator note is not a regular file",
            "replace it with a regular file, or remove it",
        )
    return ArchiveItem(slug, source, destination, record)


def _read_record(root: Path, directory: Path) -> dict[str, Any]:
    path = directory / workspace.STATE_FILE
    if path.is_symlink() or not path.is_file():
        raise StateError(
            f"{path.relative_to(root).as_posix()} is not a regular file",
            "replace it with a regular file, or remove it",
        )
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise StateError(
            f"cannot read {path.relative_to(root).as_posix()} as plain YAML: {error}",
            "correct the file so it parses as plain YAML",
        ) from error
    if not isinstance(value, dict):
        raise StateError(
            f"{path.relative_to(root).as_posix()} is not a YAML map",
            "correct the file so it parses as a YAML map",
        )
    return value


def _terminal_problems(
    record: dict[str, Any], *, root: Path | None = None
) -> list[str]:
    """Prove terminal state using the rules of the record's own schema."""
    if execution.is_live(record):
        problems = lifecycle.validate(record, root=root)
        if record.get("status") != "closed" or (
            execution.close_entry(record) is None and not execution.is_dropped_scope(record)
        ):
            problems.append(
                "schema-4 record is not terminal: it needs a close or a "
                "dropped scope with status closed"
            )
        open_rows = [
            index
            for index, row in enumerate(record.get("execution") or [])
            if isinstance(row, dict)
            and row.get("ended") is None
            and row.get("kind") != "abandoned"
        ]
        if open_rows:
            problems.append(
                "schema-4 record has open execution intervals at "
                + ", ".join(str(index) for index in open_rows)
            )
        return problems
    if record.get("schema") not in (None, 1, 2, 3):
        return [f"unsupported frozen schema {record.get('schema')!r}"]
    if record.get("status") != "closed":
        return [
            "frozen schema-1, schema-2, or schema-3 record does not have status closed"
        ]
    return []


def _archived_completion_problems(
    root: Path, slug: str, destination: Path, record: dict[str, Any]
) -> list[str]:
    problems = _terminal_problems(record, root=root)
    try:
        _regular_contained_directory(root, destination, "archive destination")
    except StateError as error:
        problems.append(str(error))
    if execution.is_live(record):
        ws = Workspace(root, slug, destination / workspace.STATE_FILE, record)
        problems.extend(state.problems(ws))
    return problems


def _regular_contained_directory(root: Path, path: Path, label: str) -> None:
    if path.is_symlink() or not path.is_dir():
        raise StateError(
            f"{label} {path.relative_to(root)} is not a regular directory",
            "replace it with a regular directory",
        )
    if not path.resolve().is_relative_to(root):
        raise StateError(
            f"{label} {path.relative_to(root)} resolves outside the repository",
            "move the workspace inside this checkout",
        )
    for parent in (path, *path.parents):
        if parent == root.parent:
            break
        if parent.is_symlink():
            raise StateError(
                f"{label} crosses symlink {parent}",
                "replace the symlink with a real directory",
            )
        if parent == root:
            break


def _safe_destination(root: Path, destination: Path) -> None:
    if destination.exists() or destination.is_symlink():
        raise StateError(
            "archive destination already exists; the command never overwrites a record",
            "remove or rename the existing archived record first",
        )
    archive_dir = workspace.archive_dir(root)
    archive_root = root / archive_dir
    if archive_root.is_symlink():
        raise StateError(
            f"archive {archive_dir.as_posix()} is a symlink",
            "replace the archive directory with a real directory",
        )
    if not destination.resolve().is_relative_to(root):
        raise StateError(
            "archive destination resolves outside the repository",
            "replace the archive directory so it resolves inside this checkout",
        )
    cursor = destination.parent
    while cursor != root:
        if cursor.exists() and cursor.is_symlink():
            raise StateError(
                f"archive destination crosses symlink {cursor}",
                "replace the symlink with a real directory",
            )
        cursor = cursor.parent


def _deleted_citation_files(
    root: Path, needles: tuple[tuple[str, str], ...]
) -> set[Path]:
    """Committed files that cite a moving workspace but are missing from the tree.

    The citation scan reads the working tree, so a citing file deleted without a
    commit never joins the rewrite set, and the dirty refusal never sees it. The
    deletion is dirty, and a commit revert restores the file with its old locator.
    Reading the committed content closes the gap: such a path counts as touched,
    so it is refused like any other dirty path the operation would rewrite.
    """
    result = subprocess.run(
        ["git", "ls-tree", "-r", "-z", "--name-only", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise StateError(
            "git ls-tree failed; archive needs a committed baseline",
            "commit the workspace first; archive rewrites paths against a committed tree",
        )
    deleted: set[Path] = set()
    for value in result.stdout.split("\0"):
        if not value or (root / value).is_file():
            continue
        shown = subprocess.run(
            ["git", "show", f"HEAD:{value}"],
            cwd=root,
            capture_output=True,
            check=False,
        )
        if shown.returncode != 0:
            raise StateError(
                f"git show failed for committed {value}",
                "commit the workspace first; archive reads its committed baseline",
            )
        if any(old.encode() in shown.stdout for old, _new in needles):
            deleted.add(Path(value))
    return deleted


def _tracked_paths(root: Path) -> tuple[Path, ...]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise StateError(
            "git ls-files failed; archive needs a tracked baseline",
            "run this inside a git checkout with the workspace tracked",
        )
    return tuple(sorted(Path(value) for value in result.stdout.split("\0") if value))


def _invoking_slug(root: Path) -> str:
    """The one active schema-4 workspace with an open stage run, if there is one."""
    found: list[str] = []
    for path in (root / workspace.features_dir(root)).glob(f"*/{workspace.STATE_FILE}"):
        try:
            record = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if isinstance(record, dict) and execution.is_live(record):
            if lifecycle.open_run(record) is not None:
                found.append(path.parent.name)
    return found[0] if len(found) == 1 else ""


def _replacement_pairs(
    root: Path, items: tuple[ArchiveItem, ...]
) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    for item in items:
        old_prefix = f"{item.source.relative_to(root).as_posix()}/"
        new_prefix = f"{item.destination.relative_to(root).as_posix()}/"
        pairs.append((old_prefix, new_prefix))
    return tuple(sorted(pairs, key=lambda pair: len(pair[0]), reverse=True))


def _protected_ranges(
    root: Path, relative: Path, text: str
) -> tuple[tuple[int, int], ...]:
    ranges: list[tuple[int, int]] = []
    for exclusion in _provenance_exclusions(root):
        if relative not in exclusion.paths:
            continue
        start = text.find(exclusion.start)
        if start < 0:
            raise StateError(
                f"provenance exclusion start is missing in {relative.as_posix()}",
                "restore the provenance exclusion markers, or remove both",
            )
        if exclusion.end == "\n":
            finish = text.find("\n", start)
            finish = len(text) if finish < 0 else finish + 1
        else:
            finish = text.find(exclusion.end, start + len(exclusion.start))
            if finish < 0:
                raise StateError(
                    f"provenance exclusion end is missing in {relative.as_posix()}",
                    "restore the provenance exclusion markers, or remove both",
                )
        ranges.append((start, finish))
    if relative.name == workspace.STATE_FILE:
        # Dependency keys in frozen acceptance parts describe the tested tree.
        # They are hashed evidence, not live document locators.
        node = yaml.compose(text)

        def visit(value: yaml.Node) -> None:
            if isinstance(value, yaml.MappingNode):
                for key, child in value.value:
                    if key.value == "excerpt" and isinstance(child, yaml.ScalarNode):
                        # A quoted review is historical evidence, not a live link.
                        ranges.append((child.start_mark.index, child.end_mark.index))
                    elif key.value == "trial" and isinstance(child, yaml.MappingNode):
                        for trial_key, trial_value in child.value:
                            if trial_key.value == "parts":
                                ranges.append(
                                    (
                                        trial_value.start_mark.index,
                                        trial_value.end_mark.index,
                                    )
                                )
                    else:
                        visit(child)
            elif isinstance(value, yaml.SequenceNode):
                for child in value.value:
                    visit(child)

        if node is not None:
            visit(node)
    return tuple(sorted(ranges))


def _transform_text(
    root: Path,
    old_relative: Path,
    new_relative: Path,
    text: str,
    items: tuple[ArchiveItem, ...],
    replacements: tuple[tuple[str, str], ...],
) -> str:
    ranges = _protected_ranges(root, old_relative, text)

    def transform(part: str) -> str:
        if old_relative.suffix == ".md" and old_relative != new_relative:
            part = _rewrite_markdown_links(
                root, old_relative, new_relative, part, items
            )
        for old, new in replacements:
            part = part.replace(old, new)
        return part

    if not ranges:
        return transform(text)
    pieces: list[str] = []
    cursor = 0
    for start, finish in ranges:
        pieces.append(transform(text[cursor:start]))
        pieces.append(text[start:finish])
        cursor = finish
    pieces.append(transform(text[cursor:]))
    return "".join(pieces)


def _rewrite_markdown_links(
    root: Path,
    old_relative: Path,
    new_relative: Path,
    text: str,
    items: tuple[ArchiveItem, ...],
) -> str:
    old_path = root / old_relative
    new_path = root / new_relative
    code_ranges = _markdown_code_ranges(text)

    def replace(match: re.Match[str]) -> str:
        if _inside_ranges(match.start(), code_ranges):
            return match.group(0)
        wrapped = match.group("destination")
        angle = wrapped.startswith("<") and wrapped.endswith(">")
        raw = wrapped[1:-1] if angle else wrapped
        if not raw or raw.startswith(("#", "/")) or _SCHEME.match(raw):
            return match.group(0)
        path_text, marker, fragment = raw.partition("#")
        target = _resolve_old_link(root, old_path, path_text)
        if target is None:
            target = (old_path.parent / unquote(path_text)).resolve()
        final_target = _relocate_target(target, items)
        relative = Path(os.path.relpath(final_target, new_path.parent)).as_posix()
        value = quote(relative, safe="/.-_~") + (f"#{fragment}" if marker else "")
        if angle:
            value = f"<{value}>"
        return match.group("prefix") + value + match.group("suffix") + ")"

    return _MARKDOWN_LINK.sub(replace, text)


def _markdown_code_ranges(text: str) -> tuple[tuple[int, int], ...]:
    """Ranges where Markdown link syntax is example text, not a real link."""
    ranges: list[tuple[int, int]] = []
    fence = ""
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        marker = (
            "```"
            if stripped.startswith("```")
            else "~~~" if stripped.startswith("~~~") else ""
        )
        if fence:
            ranges.append((offset, offset + len(line)))
            if marker == fence:
                fence = ""
        elif marker:
            fence = marker
            ranges.append((offset, offset + len(line)))
        else:
            index = 0
            while index < len(line):
                start = line.find("`", index)
                if start < 0:
                    break
                width = 1
                while start + width < len(line) and line[start + width] == "`":
                    width += 1
                end = line.find("`" * width, start + width)
                if end < 0:
                    break
                ranges.append((offset + start, offset + end + width))
                index = end + width
        offset += len(line)
    return tuple(ranges)


def _inside_ranges(position: int, ranges: tuple[tuple[int, int], ...]) -> bool:
    return any(start <= position < finish for start, finish in ranges)


def _resolve_old_link(root: Path, old_path: Path, target: str) -> Path | None:
    target = unquote(target)
    candidates = [(old_path.parent / target).resolve(), (root / target).resolve()]
    for candidate in candidates:
        if candidate.is_relative_to(root) and candidate.exists():
            return candidate
    return None


def _relocate_target(target: Path, items: tuple[ArchiveItem, ...]) -> Path:
    for item in items:
        if target.is_relative_to(item.source):
            return item.destination / target.relative_to(item.source)
    return target


def _transformed_state_problems(
    root: Path,
    items: tuple[ArchiveItem, ...],
    final_bytes: dict[Path, bytes],
) -> list[str]:
    problems: list[str] = []
    for item in items:
        relative = (item.destination / workspace.STATE_FILE).relative_to(root)
        try:
            record = yaml.safe_load(final_bytes[relative].decode("utf-8"))
        except (KeyError, UnicodeDecodeError, yaml.YAMLError) as error:
            problems.append(f"{item.slug}: transformed state is unreadable: {error}")
            continue
        if not isinstance(record, dict):
            problems.append(f"{item.slug}: transformed state is not a YAML map")
            continue
        if execution.is_live(record):
            found = lifecycle.validate(record, root=root) + workspace.validate_workspace(
                root, item.destination, record
            )
            problems.extend(f"{item.slug}: {problem}" for problem in found)
        else:
            problems.extend(
                f"{item.slug}: {problem}"
                for problem in _terminal_problems(record, root=root)
            )
    return problems


def _moved_link_problems(
    root: Path,
    items: tuple[ArchiveItem, ...],
    final_bytes: dict[Path, bytes],
    originals: dict[Path, bytes],
) -> list[str]:
    problems: list[str] = []
    for relative, content in final_bytes.items():
        if relative.suffix != ".md" or not any(
            (root / relative).is_relative_to(item.destination) for item in items
        ):
            continue
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"{relative.as_posix()} is not UTF-8 Markdown")
            continue
        code_ranges = _markdown_code_ranges(text)
        old_relative = relative
        for item in items:
            if (root / relative).is_relative_to(item.destination):
                old_relative = (
                    item.source / (root / relative).relative_to(item.destination)
                ).relative_to(root)
                break
        old_text = originals.get(old_relative, b"").decode("utf-8")
        old_links = list(_MARKDOWN_LINK.finditer(old_text))
        for index, match in enumerate(_MARKDOWN_LINK.finditer(text)):
            if _inside_ranges(match.start(), code_ranges):
                continue
            wrapped = match.group("destination")
            raw = wrapped[1:-1] if wrapped.startswith("<") else wrapped
            if not raw or raw.startswith(("#", "/")) or _SCHEME.match(raw):
                continue
            if index < len(old_links):
                old_raw = old_links[index].group("destination").strip("<>")
                old_target = _resolve_old_link(
                    root, root / old_relative, old_raw.partition("#")[0]
                )
                # Existing broken links are historical defects, not introduced
                # by archiving. Check all links that resolved before the move.
                if old_target is None:
                    continue
            target_text = raw.partition("#")[0]
            target = ((root / relative).parent / unquote(target_text)).resolve()
            if not target.is_relative_to(root) or not _final_target_exists(
                target, items
            ):
                line = text.count("\n", 0, match.start()) + 1
                problems.append(
                    f"{relative.as_posix()}:{line} has unresolved local link {raw!r}"
                )
    return problems


def _final_target_exists(target: Path, items: tuple[ArchiveItem, ...]) -> bool:
    if target.exists():
        return True
    for item in items:
        if target.is_relative_to(item.destination):
            return (item.source / target.relative_to(item.destination)).exists()
    return False


def _residual_problems(
    root: Path,
    items: tuple[ArchiveItem, ...],
    replacements: tuple[tuple[str, str], ...],
    moved_files: dict[Path, Path],
    final_bytes: dict[Path, bytes],
) -> list[str]:
    problems: list[str] = []
    reverse = {new: old for old, new in moved_files.items()}
    for relative, content in final_bytes.items():
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            continue
        ranges = _protected_ranges(root, reverse.get(relative, relative), text)
        cursor = 0
        visible: list[str] = []
        for start, finish in ranges:
            visible.append(text[cursor:start])
            cursor = finish
        visible.append(text[cursor:])
        joined = "".join(visible)
        for old, _new in replacements:
            if old in joined:
                problems.append(f"{relative.as_posix()} retains old locator {old!r}")
    return problems


def _post_move_problems(root: Path, plan: ArchivePlan) -> None:
    problems: list[str] = []
    moving = tuple(item for item in plan.items if not item.already_archived)
    for item in moving:
        if item.source.exists() or item.source.is_symlink():
            problems.append(
                f"old location {item.source.relative_to(root).as_posix()} still exists"
            )
        record = _read_record(root, item.destination)
        if execution.is_live(record):
            ws = Workspace(
                root,
                item.slug,
                item.destination / workspace.STATE_FILE,
                record,
            )
            problems.extend(f"{item.slug}: {problem}" for problem in state.problems(ws))
        else:
            problems.extend(
                f"{item.slug}: {problem}"
                for problem in _terminal_problems(record, root=root)
            )
    problems.extend(
        _moved_link_problems(root, moving, plan.final_bytes, plan.originals)
    )
    for relative, expected in plan.final_bytes.items():
        path = root / relative
        if not path.is_file() or path.read_bytes() != expected:
            problems.append(
                f"{relative.as_posix()} does not match the preflight result"
            )
    if problems:
        raise StateError(
            "post-move validation failed:\n  " + "\n  ".join(problems),
            "correct each problem above; the move was rolled back",
        )


def _rollback(
    root: Path,
    plan: ArchivePlan,
    *,
    workspace_moves: list[tuple[Path, Path]],
    remove_archive: bool,
) -> Exception | None:
    try:
        for source, destination in reversed(workspace_moves):
            if destination.exists() and not source.exists():
                destination.rename(source)
        for relative, content in plan.originals.items():
            path = root / relative
            if path.parent.is_dir() and (
                not path.is_file() or path.read_bytes() != content
            ):
                path.write_bytes(content)
        archive_root = root / workspace.archive_dir(root)
        if remove_archive and archive_root.is_dir() and not any(archive_root.iterdir()):
            archive_root.rmdir()
    except Exception as error:  # pragma: no cover - a second filesystem failure
        return error
    return None


def _fail_if_requested(selected: str, completed: str) -> None:
    if selected == completed:
        raise RuntimeError(f"injected failure after {completed}")
