"""Which commits of a feature branch changed which paths, without the commits that
a merge of the target branch brought in."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from adlc import commit, workspace


class Stop(Exception):
    """A Git fact that could not be proved; the message says why.

    `next_action` names the step that repairs it; `operator_item` names the item
    of `state.OPERATOR_ITEMS` that the step needs from the operator.
    """

    def __init__(
        self, message: str, next_action: str = "", operator_item: str = ""
    ) -> None:
        super().__init__(message)
        self.next_action = next_action
        self.operator_item = operator_item


def _under(path: str, named: str) -> bool:
    named = named.rstrip("/")
    return path == named or path.startswith(named + "/")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Decode Git bytes without changing carriage returns in file names."""
    env = None
    if args and args[0] == "grep":
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("GIT_LITERAL_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_GLOB_PATHSPECS")
        }
    result = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, check=False, env=env
    )
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        result.stdout.decode("utf-8", errors="surrogateescape"),
        result.stderr.decode("utf-8", errors="surrogateescape"),
    )


#: Git's refusals when another Git process of the same repository holds a
#: lock: a fetch writes the commit graph and the remote-tracking refs.
_GIT_LOCK_REFUSALS = (".lock': File exists", "but expected")


def _retry_locked(
    run: Callable[[], subprocess.CompletedProcess[str]],
) -> subprocess.CompletedProcess[str]:
    """`run`, repeated after 1, 2, and 4 seconds while Git refuses it only
    for a lock that another Git process of the repository holds.

    Concurrent fetches can contend for the commit-graph lock.
    Return other failures, such as network errors, immediately."""
    result = run()
    for delay in (1, 2, 4):
        if not result.returncode or not any(
            refusal in result.stderr for refusal in _GIT_LOCK_REFUSALS
        ):
            break
        time.sleep(delay)
        result = run()
    return result


def _is_ancestor(root: Path, commit: str, head: str) -> bool:
    return _git(root, "merge-base", "--is-ancestor", commit, head).returncode == 0


def _first_parent_range(root: Path, base: str, head: str) -> list[str]:
    """Commits on `head`'s first-parent line strictly after `base`, oldest first.

    Returns an empty list when `base` is not on `head`'s first-parent line
    (including `base == head` or a rebased branch), so commits from an older
    default-branch base are never mistaken for commits authored after dispatch.
    """
    base_oid = _git(
        root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"
    ).stdout.strip()
    if not base_oid:
        return []
    listed = _git(root, "rev-list", "--first-parent", "--parents", f"{base}..{head}")
    if listed.returncode:
        raise Stop("Git could not read the worker's first-parent history")
    lines = [line.split() for line in listed.stdout.splitlines() if line.strip()]
    if not lines or len(lines[-1]) < 2 or lines[-1][1] != base_oid:
        return []
    return [parts[0] for parts in reversed(lines)]


def _pre_delivery_ref(root: Path, ref: str, commits: list[str]) -> str | None:
    """The commit on `ref`'s first-parent line before `ref` merged `commits`.

    When a delivered feature is merged into the default branch (a two-parent
    merge with the default branch as parent 1 and the feature as parent 2),
    every commit of `commits` becomes reachable from `ref`. Excluding `ref`
    directly hides the worker's completion commits and changed paths. Walking
    `ref`'s first-parent line across the merge that absorbed the first
    non-first-parent commit of `commits` stops at the default-branch tip right
    before delivery, keeping prior default-branch history excluded while
    retaining the delivered worker commits. Commits that already sit on `ref`'s
    first-parent line (such as a fast-forward of the feature onto `main` before
    committing) remain excluded.
    """
    ref_oid = _git(
        root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"
    ).stdout.strip()
    if not ref_oid:
        return ref
    on_first_parent: set[str] = set()
    for target in commits:
        if target in on_first_parent:
            continue
        if not _is_ancestor(root, target, ref_oid):
            break
        listed = _git(
            root, "rev-list", "--ancestry-path", "--parents", f"{target}..{ref_oid}"
        )
        if listed.returncode:
            raise Stop("Git could not read default-branch merge ancestry")
        ancestry: dict[str, list[str]] = {}
        for line in listed.stdout.splitlines():
            parts = line.split()
            if parts:
                ancestry[parts[0]] = parts[1:]
        current = ref_oid
        visited: list[str] = []
        while current in ancestry:
            visited.append(current)
            parents = ancestry[current]
            current = parents[0] if parents else ""
        if current == target:
            on_first_parent.update(visited)
            on_first_parent.add(target)
            continue
        return current or None
    return ref


def _target_branch_exclusions(
    root: Path, base: str, head: str, *, feature: str | dict[str, Any] | None = None
) -> list[str]:
    """Default-branch refs to exclude when inspecting `base..head`.

    For each default-branch ref that has already merged commits of `base..head`
    via a non-first-parent merge, substitute the first parent before that merge
    so delivered worker commits and their completion trailers stay visible.
    """
    refs = _target_branch_refs(root, feature)
    commits = _first_parent_range(root, base, head)
    if not commits:
        return refs
    resolved = [
        bound
        for ref in refs
        if (bound := _pre_delivery_ref(root, ref, commits)) is not None
    ]
    return list(dict.fromkeys(resolved))


def _changed_by_commit(
    root: Path, base: str, head: str, *, refs: list[str] | None = None
) -> dict[str, set[str]]:
    """Each of the worker's commits and the paths it changed, excluding
    commits already on the default branch prior to delivering `base..head`.

    A two-parent merge counts only what differs from Git's own re-merge of
    its parents: a conflict resolution or an edit made in the merge is the
    worker's, and a path that a merge of the default branch brought in
    unchanged is not, even when the feature changed it before dispatch. Git
    skips that diff for an octopus merge, so one keeps the combined diff,
    which lists every path that differs from each parent. An entry that the
    re-merge moved aside counts as its conflicted path; see `_conflict_path`.
    NUL separators preserve punctuation and line breaks in a literal file
    name. Rename detection stays disabled because it can hide a moved file's
    source.
    """
    exclude_refs = _target_branch_exclusions(root, base, head) if refs is None else refs
    exclude_args = ["--not", *exclude_refs] if exclude_refs else []
    changed: dict[str, set[str]] = {}
    for merge_diff in (
        ("--remerge-diff", "--max-parents=2"),
        ("-c", "--min-parents=3"),
    ):
        result = _git(
            root,
            "log",
            "-z",
            "--format=%x01%H",
            "--name-only",
            "--no-renames",
            *merge_diff,
            f"{base}..{head}",
            *exclude_args,
        )
        if result.returncode:
            raise Stop("Git could not read the worker's changed paths")
        paths: set[str] = set()
        first = False
        for item in result.stdout.split("\0"):
            if COMMIT_HEADER.fullmatch(item):
                paths = changed.setdefault(item[len(COMMIT_MARK) :], set())
                first = True
                continue
            # Git puts one line break between a commit's header and its
            # first path.
            if first and item.startswith("\n"):
                item = item[1:]
            first = False
            if item:
                paths.add(item)
    if not any(REMERGE_ASIDE.search(p) for paths in changed.values() for p in paths):
        return changed
    merges = _git(
        root,
        "rev-list",
        "--parents",
        "--min-parents=2",
        "--max-parents=2",
        f"{base}..{head}",
        *exclude_args,
    )
    if merges.returncode:
        raise Stop("Git could not read the worker's merge parents")
    parents = {oid for line in merges.stdout.splitlines() for oid in line.split()[1:]}
    return {
        oid: {_conflict_path(path, parents) for path in paths}
        for oid, paths in changed.items()
    }


def _stage_commits(root: Path, slug: str, changed: dict[str, set[str]]) -> set[str]:
    """The commits of `changed` that `./adlc commit` made for this feature.

    Such a commit names the feature and its selection in trailers
    (`commit.FEATURE_TRAILER`, `commit.PATHS_TRAILER`), and it changes only
    paths under that selection. A commit whose changes leave the selection,
    such as one amended after the command, is an ordinary commit, so the
    report still accounts for its paths. A merge is never one: the command
    refuses to run while a merge is in progress.
    """
    if not changed:
        return set()
    result = _git(
        root,
        "log",
        "-z",
        "--no-walk=unsorted",
        "--no-merges",
        "--format=%H%x00"
        f"%(trailers:key={commit.FEATURE_TRAILER},valueonly,unfold)%x00"
        f"%(trailers:key={commit.PATHS_TRAILER},valueonly,unfold)",
        *changed,
    )
    if result.returncode:
        raise Stop("Git could not read the trailers of the worker's commits")
    items = result.stdout.split("\0")
    found: set[str] = set()
    for at in range(0, len(items) - 2, 3):
        oid, feature, selected = items[at : at + 3]
        if feature.strip() != slug:
            continue
        try:
            selection = json.loads(selected)
        except json.JSONDecodeError:
            continue
        if not isinstance(selection, list) or not all(
            isinstance(path, str) and path for path in selection
        ):
            continue
        if all(
            any(_under(path, named) for named in selection) for path in changed[oid]
        ):
            found.add(oid)
    return found


def _target_branch_refs(
    root: Path, feature: str | dict[str, Any] | None = None
) -> list[str]:
    """The selected target's refs that exist: its history is not the worker's."""
    try:
        name, _ = workspace.selected_branch_head(root, feature)
    except ValueError as error:
        raise Stop(str(error)) from None
    refs = [f"refs/remotes/origin/{name}"]
    if workspace.branch_exists(root, name):
        refs.append(f"refs/heads/{name}")
    return refs


#: The prefix of each commit header in `_changed_by_commit`'s log (`%x01`);
#: no path Git reports is this control character and an object id alone.
COMMIT_MARK = "\x01"
COMMIT_HEADER = re.compile(re.escape(COMMIT_MARK) + r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
#: How Git's re-merge renames an entry it moves aside in a file/directory or a
#: type conflict: `<path>~<abbreviated parent> (<subject>)`, with every `/` of
#: the label flattened. No tree holds that name.
REMERGE_ASIDE = re.compile(r"~([0-9a-f]{4,64}) \(")


def _conflict_path(path: str, parents: set[str]) -> str:
    """The conflicted path of an entry the re-merge moved aside, else `path`.

    Only a suffix that names a parent of a merge in the range is a re-merge
    label, so a literal `~` in a file name stays.
    """
    for match in reversed(list(REMERGE_ASIDE.finditer(path))):
        if any(oid.startswith(match.group(1)) for oid in parents):
            return path[: match.start()]
    return path
