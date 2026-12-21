"""Where a feature workspace's files are, and whether they are really there.

`lifecycle.py` beside this module answers "is this record valid?" from the
parsed state alone. This module answers the other half, which needs a filesystem: which file
a slug selects, whether every declared document sits at the one location the
workspace README states for it, and whether the repository actually holds it.

Two failures make this the place for a validator rather than a later test.
A slug arrives as a command argument and is joined to a path, so `../` or a
symlink can select a file outside the feature's own directory; the resolved
target is compared against the allowed location, which is the one comparison
those two cannot pass. And a declared document that exists only on one machine
is not a record: a retained check log was once declared as evidence while
`.gitignore` matched every `*.log`, so a new clone had the state file pointing
at nothing.

The rules here are prospective and location-only. Whether a repeated review's
filename suffix names the first phase it covered needs the plan's phase map,
which `documents.py` owns; a closed record written before that rule keeps the
filename it has.

Schema 1, 2, and 3 workspaces are frozen history and return no problems.
Lifecycle tooling never reads or writes them.
The explicit archive operation can relocate one and correct only its moved path
strings; it does not pass through this prospective workspace validator.
"""

from __future__ import annotations

import fcntl
import os
import re
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from adlc import config, git_common_dir, workflow_rules
from adlc.execution import is_live

#: A feature slug is a lowercase kebab word. It names a directory, a file stem,
#: and an operator note, so the grammar is the same one a path segment allows
#: and nothing more: no separator, no dot, no leading or trailing dash.
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
#: Long enough for every slug the project has used; short enough that the
#: composed paths stay inside a filesystem's own name limits.
SLUG_MAX_LENGTH = 64

FEATURES_DIR = config.DEFAULT_FEATURES_DIR
ARCHIVE_DIR = config.DEFAULT_FEATURES_DIR / "archive"
STATE_FILE = "adlc.yml"
OPERATOR_NOTE_FILE = "operator-note.md"
#: Fallback directory for non-Git roots (such as `tmp_path` unit tests) so they
#: never resolve upward into the host repository's `.git/adlc/verification/`.
LOCAL_VERIFICATION_DIR = Path(".adlc") / "local" / "verification"
#: Git environment overrides that must not redirect a checkout's common dir.
_GIT_COMMON_DIR_ENV_STRIP = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"}
)

#: The documents whose location the slug fixes exactly. `spec` is not one: a
#: specification is an authoritative document that exists before the feature and
#: is named where it lives.
PINNED_ARTIFACTS: dict[str, str] = {
    "feature_spec": "spec.md",
    "plan": "plan.md",
    "operator_note": OPERATOR_NOTE_FILE,
    "threat_model": "threat-model.md",
    "retrospective": "retrospective.md",
}

#: A declared value may carry a section pointer after the path, as in
#: "… .md §4.3 (line 745)". Only the path part names a file.
_PATH_PREFIX = re.compile(r"^(.*?\.(?:md|yml|yaml|txt|json))")


def features_dir(root: Path) -> Path:
    """Configured active feature workspaces directory relative to `root`."""
    return config.load_config(root).paths.features_dir


def archive_dir(root: Path) -> Path:
    """Configured terminal feature archive directory relative to `root`."""
    return config.load_config(root).paths.features_dir / "archive"


def decisions_dir(root: Path) -> Path | None:
    """Configured decision log directory relative to `root`, or None."""
    return config.load_config(root).paths.decisions_dir


def slug_problems(slug: Any, *, root: Path | None = None) -> list[str]:
    """Every way a slug is unusable as a path segment; [] when valid."""
    if not isinstance(slug, str) or not slug:
        return [f"slug {slug!r} is not a non-empty string"]
    if len(slug) > SLUG_MAX_LENGTH:
        return [f"slug {slug!r} is longer than {SLUG_MAX_LENGTH} characters"]
    if not SLUG.match(slug):
        return [f"slug {slug!r} is not lowercase-kebab-case"]
    archive = archive_dir(root) if root is not None else ARCHIVE_DIR
    if slug == archive.name:
        return [
            f"slug {slug!r} is reserved for terminal workspaces under "
            f"{archive.as_posix()}"
        ]
    return []


def active_workspace_dir(root: Path, slug: str) -> Path:
    """The active directory a valid slug names."""
    problems = slug_problems(slug, root=root)
    if problems:
        raise ValueError(problems[0])
    return root / features_dir(root) / slug


def archived_workspace_dir(root: Path, slug: str) -> Path:
    """The terminal directory a valid slug names."""
    problems = slug_problems(slug, root=root)
    if problems:
        raise ValueError(problems[0])
    return root / archive_dir(root) / slug


def existing_workspace_dirs(root: Path, slug: str) -> tuple[Path, ...]:
    """The active and archived directories that currently claim one slug."""
    candidates = (active_workspace_dir(root, slug), archived_workspace_dir(root, slug))
    return tuple(path for path in candidates if path.exists() or path.is_symlink())


def duplicate_workspace_problem(root: Path, slug: str) -> str | None:
    """The ambiguity when both locations claim a slug, else `None`."""
    found = existing_workspace_dirs(root, slug)
    if len(found) < 2:
        return None
    locations = " and ".join(path.relative_to(root).as_posix() for path in found)
    return f"workspace {slug!r} exists in both {locations}"


def workspace_dir(root: Path, slug: str) -> Path:
    """The unique existing directory, or the active location for a new slug.

    An active and an archived directory cannot share a slug because a command
    would then select a feature by lookup order rather than by what the operator
    named.
    """
    duplicate = duplicate_workspace_problem(root, slug)
    if duplicate:
        raise ValueError(duplicate)
    found = existing_workspace_dirs(root, slug)
    return found[0] if found else active_workspace_dir(root, slug)


def relative_workspace_dir(root: Path, slug: str) -> Path:
    """The selected workspace directory relative to the repository."""
    return workspace_dir(root, slug).relative_to(root)


def verification_path(root: Path, slug: str) -> Path:
    """Local verification evidence path shared across linked Git worktrees.

    Git checkouts and linked worktrees resolve to
    `<git common dir>/adlc/verification/<slug>.yml`, stripping Git environment
    overrides so a test or nested invocation cannot redirect writes into a host
    repository. Non-Git directories (where `(root / ".git")` does not exist)
    resolve to `<root>/.adlc/local/verification/<slug>.yml` so `tmp_path` tests
    never touch the host repository's `.git/`.
    """
    problems = slug_problems(slug)
    if problems:
        raise ValueError(problems[0])
    if (root / ".git").exists():
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in _GIT_COMMON_DIR_ENV_STRIP
        }
        try:
            return git_common_dir(root, env) / "adlc" / "verification" / f"{slug}.yml"
        except (OSError, subprocess.CalledProcessError):
            pass
    return root / LOCAL_VERIFICATION_DIR / f"{slug}.yml"


def parse_yaml(text: str) -> Any:
    """The data one YAML text states, read through libyaml when it is present.

    The pure-Python `SafeLoader` spent 56 of 58 profiled seconds of one
    `./adlc validate` run, which every commit repeats; `CSafeLoader` is its
    libyaml counterpart and constructs the same safe types. The fallback keeps
    the command working on an interpreter whose PyYAML wheel lacks libyaml.
    """
    return yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))


def read_yaml(path: Path) -> Any:
    """The data one YAML file states; see `parse_yaml`."""
    return parse_yaml(path.read_text(encoding="utf-8"))


def write_text_atomically(path: Path, text: str) -> None:
    """Write a record file that another process can read at the same time.

    Readers do not take the record lock. A write in place first makes the file
    empty, so such a reader can get an empty or a partial record. This function
    writes a temporary file in the same directory and moves it to `path` in one
    `os.replace` step, so a reader gets the old text or the new text.
    """
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def path_lock(path: Path) -> Iterator[None]:
    """Serialize read-modify-write updates on one shared file via `<path>.lock`."""
    lock = path.with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+", encoding="utf-8") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


@lru_cache(maxsize=2)
def _verification_value(text: str) -> Any:
    """Decode identical evidence once; callers receive detached values below."""
    return parse_yaml(text)


def parse_verification(text: str) -> Any:
    """Read safe YAML with independent mutable values at every occurrence.

    Verification aliases share stored proof, but editing one run must not
    change another run's proof. A recursive alias cannot describe that value.
    """
    active: set[int] = set()

    def detach(value: Any) -> Any:
        if not isinstance(value, (dict, list, set)):
            return value
        identity = id(value)
        if identity in active:
            raise yaml.YAMLError("recursive verification alias")
        active.add(identity)
        try:
            if isinstance(value, dict):
                return {key: detach(item) for key, item in value.items()}
            if isinstance(value, set):
                return {detach(item) for item in value}
            return [detach(item) for item in value]
        finally:
            active.remove(identity)

    return detach(_verification_value(text))


def read_verification(path: Path) -> Any:
    """Read verification evidence through its independent-value boundary."""
    return parse_verification(path.read_text(encoding="utf-8"))


def state_paths(root: Path) -> list[Path]:
    """Every active or archived state file, including frozen records."""
    active = (root / features_dir(root)).glob(f"*/{STATE_FILE}")
    archived = (root / archive_dir(root)).glob(f"*/{STATE_FILE}")
    return sorted((*active, *archived))


def state_path(root: Path, slug: str) -> Path:
    """The one state file a valid slug names. Raises `ValueError` on a bad slug."""
    return workspace_dir(root, slug) / STATE_FILE


def is_archived(root: Path, directory: Path) -> bool:
    """Whether `directory` is directly inside the terminal archive."""
    return directory.parent == root / archive_dir(root)


def validate_workspace(
    root: Path, workspace_path: Path, state: dict[str, Any]
) -> list[str]:
    """Every way a workspace's paths violate the location rules; [] when valid.

    `workspace_path` is the feature directory the state file was read from.
    """
    if not is_live(state):
        return []
    slug = state.get("slug")
    problems = slug_problems(slug)
    if problems:
        return problems
    assert isinstance(slug, str)

    root = root.resolve()
    problems.extend(location_problems(root, workspace_path, state))
    declared = _declared_paths(state.get("documents") or {}) + review_paths(state)
    problems.extend(_artifact_location_problems(root, workspace_path, state, slug))
    problems.extend(_review_location_problems(root, workspace_path, state, slug))
    problems.extend(_containment_problems(root, declared))
    problems.extend(_transfer_problems(root, state))
    if state.get("status") == "active":
        problems.extend(_existence_problems(root, declared))
        problems.extend(_ignored_problems(root, declared))
    return problems


def _transfer_problems(root: Path, state: dict[str, Any]) -> list[str]:
    """A transferred phase names a workspace that exists, else it points nowhere."""
    problems: list[str] = []
    for index, item in enumerate(state.get("phases") or []):
        if not isinstance(item, dict) or item.get("status") != "transferred":
            continue
        destination = item.get("destination")
        if not isinstance(destination, str) or not existing_workspace_dirs(
            root, destination
        ):
            problems.append(
                f"phases[{index}] destination {destination!r} is not an active or "
                "archived feature workspace"
            )
    return problems


def review_paths(state: dict[str, Any]) -> list[str]:
    """The review reports a schema-4 history declares."""

    return [
        str(entry["review"])
        for entry in state.get("history") or []
        if isinstance(entry, dict)
        and entry.get("stage") in workflow_rules.REVIEW_STAGES
        and entry.get("review")
    ]


def location_problems(
    root: Path, workspace_path: Path, state: dict[str, Any]
) -> list[str]:
    """The directory the state was read from is the directory the slug names.

    Two checks, because one does not cover the other. Comparing the resolved
    paths collapses `..` and catches a directory the slug does not name. It
    cannot catch a workspace directory that is itself a symlink out of the
    repository: both sides then resolve to the same place outside it, and the
    comparison passes while every write lands outside the record. The
    containment check is what closes that.
    """
    if not is_live(state):
        return []
    slug = state.get("slug")
    problems = slug_problems(slug)
    if problems:
        return problems
    assert isinstance(slug, str)

    duplicate = duplicate_workspace_problem(root, slug)
    if duplicate:
        problems.append(duplicate)

    features = features_dir(root)
    archive = archive_dir(root)
    active = (root / features / slug).resolve()
    archived = (root / archive / slug).resolve()
    actual = workspace_path.resolve()
    if actual not in (active, archived):
        problems.append(
            f"slug {slug!r} does not name the directory it was read from: "
            f"{actual} is neither {active} nor {archived}"
        )
    if not actual.is_relative_to(root):
        problems.append(f"workspace {actual} resolves outside the repository")
    if workspace_path.is_symlink():
        problems.append(f"workspace {workspace_path} is a symlink")
    if is_archived(root, workspace_path) and (root / archive).is_symlink():
        problems.append(f"archive {root / archive} is a symlink")
    if state.get("status") == "active" and is_archived(root, workspace_path):
        problems.append(
            f"active workspace {slug!r} is in {archive.as_posix()}; "
            "active workspaces use the active location"
        )
    return problems


def _artifact_location_problems(
    root: Path, workspace_path: Path, state: dict[str, Any], slug: str
) -> list[str]:
    """Each pinned document is empty or sits at exactly its one location."""
    problems: list[str] = []
    documents = state.get("documents") or {}
    if not isinstance(documents, dict):
        return ["documents must be a map"]
    try:
        prefix = workspace_path.relative_to(root).as_posix()
    except ValueError:
        prefix = (features_dir(root) / slug).as_posix()
    for key, filename in PINNED_ARTIFACTS.items():
        value = documents.get(key, "")
        if not value:
            continue
        if not isinstance(value, str):
            problems.append(f"documents.{key} must be a path")
            continue
        expected = f"{prefix}/{filename}"
        if value.strip() != expected:
            problems.append(f"documents.{key} is {value!r}, not {expected!r}")
    return problems


def _review_location_problems(
    root: Path, workspace_path: Path, state: dict[str, Any], slug: str
) -> list[str]:
    """A review pointer lives in the feature's own directory and names its stage.

    The filename carries the stage because the workspace holds one file per
    review and the reader has nothing else to tell them apart; a repeat adds a
    scope suffix after that stage id.
    """

    problems: list[str] = []
    try:
        prefix = f"{workspace_path.relative_to(root).as_posix()}/"
    except ValueError:
        prefix = f"{features_dir(root).as_posix()}/{slug}/"
    for entry in state.get("history") or []:
        if not isinstance(entry, dict):
            continue
        stage = entry.get("stage")
        if stage not in workflow_rules.REVIEW_STAGES:
            continue
        path = entry.get("review")
        if not isinstance(path, str) or not path:
            continue  # `lifecycle.validate` owns the missing pointer
        if not path.startswith(prefix):
            problems.append(f"review {path!r} is not in {prefix}")
            continue
        name = path[len(prefix) :]
        if "/" in name:
            problems.append(f"review {path!r} is not directly in {prefix}")
            continue
        if not name.endswith(".md"):
            problems.append(f"review {path!r} does not end in .md")
        if not (name == f"{stage}.md" or name.startswith(f"{stage}-")):
            problems.append(f"review {path!r} does not start with its stage {stage!r}")
    return problems


def _containment_problems(root: Path, declared: list[str]) -> list[str]:
    """Every declared path resolves inside the repository."""
    problems: list[str] = []
    for item in declared:
        target = (root / item).resolve()
        if not target.is_relative_to(root):
            problems.append(f"declared path {item!r} resolves outside the repository")
    return problems


def _existence_problems(root: Path, declared: list[str]) -> list[str]:
    return [
        f"declares missing {item}" for item in declared if not (root / item).exists()
    ]


def _ignored_problems(root: Path, declared: list[str]) -> list[str]:
    """A declared document `.gitignore` matches is lost on the next clone."""
    if not declared:
        return []
    result = subprocess.run(
        ["git", "check-ignore", "--stdin"],
        cwd=root,
        input="\n".join(declared),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in (0, 1):
        return []  # not a git checkout: existence is all that can be checked
    ignored = {line.strip() for line in result.stdout.splitlines() if line.strip()}
    return [
        f"declares {item}, which `.gitignore` ignores"
        for item in declared
        if item in ignored
    ]


def _declared_paths(value: Any) -> list[str]:
    """Every repository path an `documents` value names, however nested."""
    if isinstance(value, str):
        match = _PATH_PREFIX.match(value.strip())
        return [match.group(1)] if match else []
    if isinstance(value, list):
        return [path for item in value for path in _declared_paths(item)]
    if isinstance(value, dict):
        return [path for item in value.values() for path in _declared_paths(item)]
    return []


# --- the feature branch ------------------------------------------------------------

#: Git's record of the default branch. Guessing a conventional name would let a
#: stale setup silently cut a feature from the wrong base.
DEFAULT_BRANCH_POINTER = "refs/remotes/origin/HEAD"


def _recorded_branch(root: Path, slug: str, state: dict[str, Any] | None = None) -> str:
    """Persisted `branch` from `state` or the workspace `adlc.yml`, else `""`."""
    if state is not None:
        value = state.get("branch")
        return value.strip() if isinstance(value, str) and value.strip() else ""
    path = workspace_dir(root, slug) / STATE_FILE
    if not path.is_file():
        return ""
    try:
        parsed = read_yaml(path)
    except (OSError, yaml.YAMLError):
        return ""
    if not isinstance(parsed, dict):
        return ""
    value = parsed.get("branch")
    return value.strip() if isinstance(value, str) and value.strip() else ""


def slug_for_branch(root: Path, branch: str) -> str:
    """Resolve the active feature slug for `branch`.

    Prefer an active workspace whose `adlc.yml` explicitly persists `branch`,
    supporting user/team prefixes such as `dima/<slug>`, before falling back to
    `branch.removeprefix("feature/")`.
    """
    if not branch:
        return ""
    features_root = root / features_dir(root)
    archive_name = archive_dir(root).name
    if features_root.is_dir():
        for directory in sorted(features_root.iterdir()):
            if not directory.is_dir() or directory.name == archive_name:
                continue
            state_file = directory / STATE_FILE
            if not state_file.is_file():
                continue
            try:
                parsed = read_yaml(state_file)
            except (OSError, yaml.YAMLError):
                continue
            if (
                isinstance(parsed, dict)
                and parsed.get("branch") == branch
                and isinstance(parsed.get("slug"), str)
                and not slug_problems(parsed["slug"])
            ):
                return parsed["slug"]
    candidate = branch.removeprefix("feature/")
    if not slug_problems(candidate):
        return candidate
    return ""


def feature_branch(root: Path, slug: str, state: dict[str, Any] | None = None) -> str:
    """The feature's branch: persisted `branch` in `adlc.yml` when recorded,
    otherwise the plain `<slug>` or `feature/<slug>` for older features.

    Raises `ValueError` when both `feature/<slug>` and `<slug>` exist without a
    persisted `branch`, because either could hold the work.
    """
    recorded = _recorded_branch(root, slug, state)
    if recorded:
        return recorded
    legacy = f"feature/{slug}"
    if not branch_exists(root, legacy):
        return slug
    if branch_exists(root, slug):
        raise ValueError(
            f"both {legacy} and {slug} exist, so the feature's branch is ambiguous; "
            "delete the one that does not hold the feature's work (`git branch -d "
            "<branch>` deletes only a branch already merged)"
        )
    return legacy


def _git(root: Path, *args: str) -> str | None:
    """stdout of a git command, or `None` when it fails."""
    try:
        result = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, check=True
        )
    except (subprocess.CalledProcessError, OSError):
        return None
    return result.stdout.strip()


def branch_exists(root: Path, branch: str) -> bool:
    return (
        _git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
        is not None
    )


def default_branch_head(root: Path) -> tuple[str, str] | None:
    """The full symbolic remote-default name and its remote commit."""
    try:
        return selected_branch_head(root)
    except ValueError:
        return None


def normalize_branch(value: str) -> str:
    """Normalize the supported input prefixes and validate a Git branch name."""
    if not isinstance(value, str) or not value:
        raise ValueError("a base branch must be a nonempty string")
    name = (
        value.removeprefix("refs/heads/")
        if value.startswith("refs/heads/")
        else value.removeprefix("origin/")
    )
    return validate_branch(name)


def validate_branch(name: str) -> str:
    """Validate a literal saved branch name without interpreting input prefixes."""
    if not isinstance(name, str) or not name:
        raise ValueError("a branch name must be a nonempty string")
    checked = subprocess.run(
        ["git", "check-ref-format", "--branch", name],
        capture_output=True,
        text=True,
        check=False,
    )
    if checked.returncode or checked.stdout.strip() != name:
        raise ValueError(f"invalid branch name {name!r}")
    return name


def selected_branch_name(
    root: Path,
    feature: str | dict[str, Any] | None = None,
    *,
    explicit: str = "",
    new: bool = False,
) -> str:
    """The saved feature destination, or the configured choice for a new start.

    Empty historical choices retain origin/HEAD, irrespective of later config.
    """
    record = feature
    if isinstance(feature, str):
        path = state_path(root, feature)
        record = parse_yaml(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise ValueError(f"{path.name} is not a feature record")
    value = (record or {}).get("base_branch") or ""
    if new:
        value = normalize_branch(explicit) if explicit else config.load_config(root).base_branch
    if value:
        name = validate_branch(value)
    else:
        pointer = _git(root, "symbolic-ref", "--quiet", DEFAULT_BRANCH_POINTER)
        if not pointer or not pointer.startswith("refs/remotes/origin/"):
            raise ValueError(
                f"the default branch cannot be resolved from {DEFAULT_BRANCH_POINTER}"
            )
        name = validate_branch(pointer.removeprefix("refs/remotes/origin/"))
    if explicit and normalize_branch(explicit) != name:
        raise ValueError(
            f"the saved base branch {name} conflicts with {explicit}; retain the saved destination"
        )
    return name


def selected_branch_head(
    root: Path, feature: str | dict[str, Any] | None = None
) -> tuple[str, str]:
    """The selected origin branch and its commit; never a local branch head."""
    name = selected_branch_name(root, feature)
    sha = _git(root, "rev-parse", "--verify", f"refs/remotes/origin/{name}^{{commit}}")
    if not sha:
        raise ValueError(f"origin/{name} does not resolve to a commit")
    return name, sha


def prepare_branch(
    root: Path,
    slug: str,
    *,
    workspace_exists: bool,
    base_recorded: bool,
    recorded_branch: str = "",
    base_branch: str = "",
) -> list[str]:
    """Put the checkout on the feature's branch for a feature's first stage.

    A new feature uses its current prefixed branch (`<prefix>/<slug>`) when the
    checkout already sits on one, or the plain `<slug>` (`feature_branch`).
    Only `git switch -c` from a head equal to the selected branch's, or a plain
    `git switch` to the branch when the workspace already exists: never a stash,
    a reset, a checkout of paths, or a worktree, so uncommitted work travels
    with the switch and nothing is discarded. A first stage already on the
    branch — Orca creates `<slug>` or `<prefix>/<slug>` with the worktree —
    starts at the selected remote head, because that head becomes `base_commit`:
    a branch that is only behind it is fast-forwarded to the checked commit,
    and every other situation is a real conflict the operator resolves, and the
    refusal names it. A rerun whose workspace exists but whose record has no
    base (`base_recorded` is false) runs the same check.

    Returns the lines to report. Raises `ValueError` on a conflict.
    """
    current = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    if recorded_branch:
        branch = recorded_branch
    elif workspace_exists:
        branch = feature_branch(root, slug)
    else:
        branch, legacy = slug, f"feature/{slug}"
        if (
            current
            and current != legacy
            and current.endswith(f"/{slug}")
            and (
                (default_info := default_branch_head(root)) is None
                or current != default_info[0]
            )
        ):
            branch = current
        elif branch_exists(root, legacy):
            raise ValueError(
                f"branch {legacy} exists but no workspace does, and a new feature's "
                f"branch is {slug}; choose another slug, or delete {legacy} if it is "
                "abandoned"
            )
    if current == branch and workspace_exists and base_recorded:
        return [f"on {branch}"]
    if current != branch and branch_exists(root, branch):
        if not workspace_exists:
            raise ValueError(
                f"branch {branch} exists but no workspace does: Orca created it with "
                "the worktree, or a feature with that slug was started another way; "
                "switch to it and run the same command when it starts at the "
                "selected remote head, choose another slug, or delete the branch if "
                "it is abandoned"
            )
        if _git(root, "switch", branch) is None:
            raise ValueError(
                f"cannot switch to {branch}: resolve what `git switch {branch}` "
                "reports, then run the same command again"
            )
        return [f"switched to {branch}"]
    name, sha = selected_branch_head(root, {"base_branch": base_branch})
    head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD")
    if current == branch and head != sha:
        # Orca created the branch with the worktree, and it has moved since: a
        # switch to the default branch would only meet the branch-exists
        # refusal above, and in a linked worktree git refuses that switch.
        return _fast_forward(root, branch, name, sha, head)
    if head != sha:
        raise ValueError(
            f"HEAD is not at the head of {name}; a feature branch is cut from the "
            f"selected remote head only — run `git switch --detach {sha}` or say which base to use"
        )
    if current == branch:
        return [f"on {branch}, at the head of {name} ({sha[:7]})"]
    if _git(root, "switch", "-c", branch) is None:
        raise ValueError(
            f"cannot create {branch}: resolve what `git switch -c {branch}` "
            "reports, then run the same command again"
        )
    return [f"created {branch} from {name} at {sha[:7]}"]


def _fast_forward(
    root: Path, branch: str, name: str, sha: str, head: str | None
) -> list[str]:
    """Move `branch`, which Orca created with this worktree, to `sha` when it
    is only behind it; raises `ValueError` and changes nothing otherwise.

    The merge names the checked `sha`, never `name`, so a default branch that
    advances after the read moves the branch only to the commit that was proved.
    `--no-autostash` keeps a configured `merge.autoStash` from stashing the
    operator's edit and leaving conflict markers behind a success exit.
    """
    where = f"{branch}, which Orca created with this worktree, is at "
    at = f"{(head or 'no commit')[:7]}, not at the head of {name} ({sha[:7]})"
    ancestry = is_ancestor(root, head, sha) if head else None
    if ancestry is None:
        raise ValueError(
            f"{where}{at}, and git cannot say whether the branch is only behind "
            f"{name}; nothing changed. Run `git fetch origin {name}` and the same "
            "command again, or remove the worktree and its branch in Orca and "
            "start again"
        )
    if not ancestry:
        raise ValueError(
            f"{where}{at}, and a feature starts at the selected remote head; put the "
            f"branch back with `git reset --keep {sha}` when its commits are not "
            "wanted, or remove the worktree and its branch in Orca and start again"
        )
    try:
        result = subprocess.run(
            ["git", "merge", "--ff-only", "--no-autostash", sha],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as error:
        result = subprocess.CompletedProcess([], 1, "", str(error))
    if result.returncode != 0:
        raise ValueError(
            f"{where}{at}, and the fast-forward to {sha[:7]} would overwrite "
            f"uncommitted work; nothing changed. Git said: {result.stderr.strip()} "
            "Commit, move, or remove those files, then run the same command again"
        )
    return [f"fast-forwarded {branch} from {head[:7] if head else ''} to {sha[:7]}"]


def is_ancestor(root: Path, sha: str, branch: str) -> bool | None:
    """Whether `sha` is an ancestor of `branch`; `None` when git cannot answer.

    `merge-base --is-ancestor` exits 0 for yes and 1 for no; any other exit —
    an unknown commit, an unknown branch — is the unanswerable case, and the
    caller fails closed on it rather than reading it as no.
    """
    try:
        result = subprocess.run(
            ["git", "merge-base", "--is-ancestor", sha, branch],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    return None
