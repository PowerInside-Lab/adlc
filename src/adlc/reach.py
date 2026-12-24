"""Which test modules a change set can reach, from what a whole-tier run recorded.

The selector's allowlist (`affected.py`) answers one question — can this change set affect the
integration suite at all — and answers it for whole trees. Inside the
application source trees a tree-level rule cannot narrow further, and a static
import closure selects most of the suite when integration modules import the
application factory.

So the selection comes from what a whole-tier run *executed*. Every whole-tier
run records, per test module, the repository files its tests ran, and this
module turns a change set into the union of the modules that executed the
changed files.

**The map is a dependency record, not a result cache.** It holds no pass or
fail. It is consulted only to choose what to run, and the run itself is what
proves anything. The whole tier, which the operator runs on demand, consults
no coverage map. The configured `reverse_map` in `.adlc/test-map.yml` is a
rule, not a recording, and `affected` applies it in every selection mode.

**Every uncertainty defers what it can reach.** A missing or malformed map
raises, and a file the map does not know, a path outside every rule, or a
conftest leaves its own `Selection.unresolved` entry, because a selection that
is wrong in the skipping direction is the one failure this module must never
have. The other paths keep their readers. Only the inputs of `always_full` run
the whole tier.

A non-Python file no entry maps is searched for at selection time, as a new
Python file is: the modules that name it are its readers (`naming_modules`).
The whole tier runs only when no module names it. The proved-safe trees, which
`affected` decides without the map, use the same search plus the modules that
import a changed Python file (`reading_test_modules`).
"""

from __future__ import annotations

import ast
import gzip
import json
import os
import re
import subprocess
import zlib
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property, lru_cache
from pathlib import Path

from adlc import config, resolve_repo_root, state, workspace

#: Where a run leaves its recording, and where the merged map lives. Gitignored:
#: it is a local, per-checkout observation of a local run, and committing it
#: would put a file only the selector reads into every feature's diff.
CACHE_DIR = ".adlc-cache"
MAP_NAME = "reach.json"
SHARD_DIR_NAME = "reach.d"
#: Hidden Git ref on `origin` that shares the gzipped reachability map across
#: machines without touching feature diffs or branch history.
REMOTE_REACH_REF = "refs/adlc/reach"
ORIGIN_REACH_REF = "refs/adlc/origin/reach"
REMOTE_BLOB_NAME = "reach.json.gz"


def _test_map(root: Path | None = None) -> config.TestMapConfig:
    return config.load_test_map(root if root is not None else resolve_repo_root())


class ReachError(Exception):
    """The map cannot answer. Every raise means: run the whole tier."""


@dataclass(frozen=True)
class ReachMap:
    """One recording: which files each test module executed."""

    head: str
    recorded: str
    modules: dict[str, frozenset[str]]

    def executors(self, path: str) -> set[str]:
        """The test modules that executed `path`."""
        return {module for module, files in self.modules.items() if path in files}

    @cached_property
    def files(self) -> set[str]:
        """Every repository file any test module executed."""
        seen: set[str] = set()
        for files in self.modules.values():
            seen |= files
        return seen


@dataclass(frozen=True)
class Selection:
    """The modules to run, split by suite, with the sentence that explains it."""

    unit: tuple[str, ...]
    integration: tuple[str, ...]
    reason: str
    notes: tuple[str, ...] = field(default_factory=tuple)
    map_age_note: str = ""
    #: True when the map records no integration module: for that suite it is a
    #: missing bound, so execution remains incomplete and `integration` is empty.
    integration_unresolved: bool = False
    #: Each path no module list can answer for, with the suites it blocks and
    #: the selector's own reason. The other paths keep their readers.
    unresolved: dict[str, tuple[tuple[str, ...], str]] = field(default_factory=dict)


def map_path(root: Path) -> Path:
    return root / CACHE_DIR / MAP_NAME


def shard_dir(root: Path) -> Path:
    return root / CACHE_DIR / SHARD_DIR_NAME


def _commit_paths(root: Path, commit: str) -> set[str] | None:
    """Every tracked path in `commit`, or `None` when `commit` cannot be read from Git."""
    if not commit or not (root / ".git").exists():
        return None
    listed = _git_reach(
        root, "ls-tree", "-r", "--name-only", "-z", f"{commit}^{{tree}}"
    )
    if listed.returncode != 0:
        return None
    return {
        path
        for path in listed.stdout.decode("utf-8", errors="replace").split("\0")
        if path
    }


def commit_age_counts(
    root: Path, map_head: str, target_head: str
) -> tuple[int, int] | None:
    """Return `(ahead, behind)` commit counts between `map_head` and `target_head`,
    where `behind` counts commits reachable from `target_head` and not `map_head`,
    or `None` when either commit cannot be resolved in Git."""
    if not map_head or not target_head or not (root / ".git").exists():
        return None
    if map_head == target_head:
        return (0, 0)
    counted = _git_reach(
        root, "rev-list", "--left-right", "--count", f"{map_head}...{target_head}"
    )
    if counted.returncode != 0:
        return None
    parts = counted.stdout.decode("utf-8", errors="replace").strip().split()
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return None
    return (int(parts[0]), int(parts[1]))


def format_map_age(
    root: Path, map_head: str, target_head: str, *, target_label: str = ""
) -> str:
    """Human-readable commit distance from `map_head` to `target_head`."""
    if not target_head:
        return ""
    suffix = f" {target_label}" if target_label else ""
    counts = commit_age_counts(root, map_head, target_head)
    if counts is None:
        return "" if map_head == target_head else "commit age unknown"
    ahead, behind = counts
    if ahead == 0:
        return f"{behind} commit(s) behind{suffix}"
    return (
        f"{behind} commit(s) behind{suffix} "
        f"(not an ancestor; {ahead} map-only commit(s))"
    )


def _prune_missing_modules(
    root: Path, commit: str, modules: dict[str, frozenset[str]]
) -> dict[str, frozenset[str]]:
    """Drop modules absent from `commit` when `commit` resolves in Git."""
    present = _commit_paths(root, commit)
    if present is None:
        return modules
    return {
        module: files for module, files in modules.items() if module in present
    }


def status_summary(root: Path, target_head: str, target_label: str = "") -> str:
    """Read-only summary of the newest local or remote reachability map for `status`."""
    ok, exists, _ = _fetch_remote_reach(root)
    remote = _read_remote_ref(root, ORIGIN_REACH_REF) if ok and exists else None
    try:
        local = _read(root)
    except ReachError:
        local = None
    if remote is not None and local is not None:
        chosen = remote if _is_newer(remote, local) else local
    else:
        chosen = remote or local
    if chosen is None:
        return "none"
    age = format_map_age(root, chosen.head, target_head, target_label=target_label)
    head_text = chosen.head[:12] if chosen.head else "unknown"
    return (
        f"{head_text} ({chosen.recorded}, {len(chosen.modules)} module(s))"
        + (f"; {age}" if age else "")
    )


def merge_shards(root: Path, *, head: str = "") -> ReachMap | None:
    """Fold every worker's recording into the map and write it.

    A recording run leaves one shard per pytest worker and imports nothing from
    this package: application test bootstrap code must not read the ADLC trees, or
    the selector's ADLC-only narrowing — which rests on no application test reading
    them — would stop being true. Folding is this side's job, and it happens on
    the next read.

    Union by module: a run that executed only some modules refreshes those and
    leaves the rest, because an unrun module's recorded files are still what it
    executed the last time it ran. Modules absent from the recorded commit tree
    are removed.
    """
    shards = sorted(shard_dir(root).glob("*.json"))
    if not shards:
        return None

    modules: dict[str, set[str]] = {}
    try:
        existing = _read(root)
    except ReachError:
        existing = None
    if existing is not None:
        modules = {module: set(files) for module, files in existing.modules.items()}

    shard_head = ""
    for shard in shards:
        recorded = json.loads(shard.read_text(encoding="utf-8"))
        shard_head = recorded.get("head") or shard_head
        for module, files in recorded.get("modules", {}).items():
            modules.setdefault(module, set()).update(files)

    resolved_head = head or shard_head or (existing.head if existing is not None else "")
    frozen = _prune_missing_modules(
        root,
        resolved_head,
        {module: frozenset(files) for module, files in modules.items()},
    )
    merged = ReachMap(
        head=resolved_head,
        recorded=state.now(),
        modules=frozen,
    )
    write(root, merged)
    for shard in shards:
        shard.unlink()
    return merged


def _serialize_reach(reach: ReachMap) -> bytes:
    return json.dumps(
        {
            "head": reach.head,
            "recorded": reach.recorded,
            "modules": {
                module: sorted(files)
                for module, files in sorted(reach.modules.items())
            },
        },
        indent=1,
    ).encode("utf-8")


def _parse_reach_bytes(raw_bytes: bytes) -> ReachMap:
    try:
        raw = json.loads(raw_bytes.decode("utf-8"))
        if (
            not isinstance(raw, dict)
            or not isinstance(raw.get("head"), str)
            or not isinstance(raw.get("recorded"), str)
            or not isinstance(raw.get("modules"), dict)
        ):
            raise TypeError("expected head, recorded, and modules mapping")
        modules: dict[str, frozenset[str]] = {}
        for module, files in raw["modules"].items():
            if not isinstance(module, str) or not isinstance(files, list) or not all(
                isinstance(path, str) for path in files
            ):
                raise TypeError("modules must map string module names to string path lists")
            modules[module] = frozenset(files)
        return ReachMap(head=raw["head"], recorded=raw["recorded"], modules=modules)
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, AttributeError) as error:
        raise ReachError(f"the reachability map is malformed ({error})") from error


def write(root: Path, reach: ReachMap) -> None:
    target = map_path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    temporary.write_bytes(_serialize_reach(reach))
    os.replace(temporary, target)


def load(root: Path) -> ReachMap:
    """Read the map, folding in any recording a run left behind.

    Raises `ReachError` so the caller runs the whole tier.
    """
    merge_shards(root)
    return _read(root)


_map_parser: ContextVar[Callable[[bytes], ReachMap] | None] = ContextVar(
    "map_parser", default=None
)


@contextmanager
def share_reader_map() -> Iterator[None]:
    """Parse identical map bytes once across the per-path reader queries.

    Still read the file on each query so a folded shard or a replacement
    takes effect immediately. Keep only the current version for this pass.
    """
    token = _map_parser.set(lru_cache(maxsize=1)(_parse_reach_bytes))
    try:
        yield
    finally:
        _map_parser.reset(token)


def _read(root: Path) -> ReachMap:
    """Read the map file exactly as it is on disk."""
    target = map_path(root)
    if not target.exists():
        raise ReachError("no reachability map has been recorded yet")
    parse = _map_parser.get() or _parse_reach_bytes
    return parse(target.read_bytes())


def _recorded_instant(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _is_newer(candidate: ReachMap, baseline: ReachMap) -> bool:
    cand_dt = _recorded_instant(candidate.recorded)
    base_dt = _recorded_instant(baseline.recorded)
    if cand_dt is not None and base_dt is not None:
        return cand_dt > base_dt
    return candidate.recorded > baseline.recorded


def _git_reach(
    root: Path,
    *args: str,
    input_bytes: bytes | None = None,
    extra_env: dict[str, str] | None = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess[bytes]:
    cmd = ["git", "-C", str(root), *args]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", **(extra_env or {})}
    try:
        return subprocess.run(
            cmd,
            input=input_bytes,
            capture_output=True,
            env=env,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return subprocess.CompletedProcess(cmd, 128, b"", str(error).encode())


def _fetch_remote_reach(root: Path) -> tuple[bool, bool, str]:
    """Fetch `origin`'s `refs/adlc/reach` into `ORIGIN_REACH_REF`.

    Returns `(ok, exists, error_text)`:
    - `(True, True, "")`: ref fetched from origin.
    - `(True, False, "")`: origin is reachable and does not hold `refs/adlc/reach` yet.
    - `(False, False, error)`: origin could not be reached or fetch failed.
    """
    fetched = _git_reach(
        root,
        "fetch",
        "--no-tags",
        "--quiet",
        "origin",
        f"+{REMOTE_REACH_REF}:{ORIGIN_REACH_REF}",
    )
    if fetched.returncode == 0:
        return True, True, ""
    stderr = fetched.stderr.decode("utf-8", errors="replace").strip()
    if "couldn't find remote ref" in stderr.lower():
        return True, False, ""
    probe = _git_reach(root, "ls-remote", "--exit-code", "origin", REMOTE_REACH_REF)
    if probe.returncode == 2:
        return True, False, ""
    return False, False, stderr


def _read_remote_ref(root: Path, ref: str = ORIGIN_REACH_REF) -> ReachMap | None:
    shown = _git_reach(root, "show", f"{ref}:{REMOTE_BLOB_NAME}")
    if shown.returncode != 0:
        return None
    try:
        return _parse_reach_bytes(gzip.decompress(shown.stdout))
    except (OSError, EOFError, zlib.error, UnicodeDecodeError, ReachError):
        return None


def sync_from_origin(root: Path) -> bool:
    """Fetch `origin`'s shared reachability map and update local `.adlc-cache/reach.json`
    when absent, malformed, or older. Never raises when offline or when no remote ref exists."""
    ok, exists, _ = _fetch_remote_reach(root)
    if not ok or not exists:
        return False
    remote = _read_remote_ref(root, ORIGIN_REACH_REF)
    if remote is None:
        return False
    try:
        local = load(root)
    except ReachError:
        local = None
    if local is not None and not _is_newer(remote, local):
        return False
    write(root, remote)
    return True


def publish_remote(root: Path) -> str:
    """Publish the local reachability map to `origin`'s `refs/adlc/reach` as a
    fast-forward commit holding `reach.json.gz`. Returns the pushed commit SHA
    or `'unchanged'` when `origin` already holds identical module mappings."""
    local = load(root)
    ok, exists, fetch_error = _fetch_remote_reach(root)
    if not ok:
        raise ReachError(
            f"could not fetch {REMOTE_REACH_REF} from origin: {fetch_error}"
        )
    parent = ""
    remote: ReachMap | None = None
    if exists:
        parent_proc = _git_reach(
            root, "rev-parse", "--verify", "--quiet", ORIGIN_REACH_REF
        )
        if parent_proc.returncode == 0:
            parent = parent_proc.stdout.decode("utf-8", errors="replace").strip()
            remote = _read_remote_ref(root, ORIGIN_REACH_REF)
    remote_newer = remote is not None and _is_newer(remote, local)
    local_behind_remote = (
        remote is not None
        and (counts := commit_age_counts(root, remote.head, local.head)) is not None
        and counts[0] > 0
        and counts[1] == 0
    )
    merged_modules: dict[str, set[str]] = (
        {m: set(files) for m, files in remote.modules.items()}
        if remote is not None
        else {}
    )
    for module, files in local.modules.items():
        merged_modules.setdefault(module, set()).update(files)
    if remote is None:
        target_head = local.head
    elif remote_newer or local_behind_remote:
        target_head = remote.head or local.head
    else:
        target_head = local.head or remote.head
    merged_frozen = _prune_missing_modules(
        root,
        target_head,
        {m: frozenset(files) for m, files in merged_modules.items()},
    )
    if remote is not None and remote.head == target_head and remote.modules == merged_frozen:
        return "unchanged"
    to_publish = local
    if merged_frozen != local.modules or target_head != local.head or remote_newer:
        to_publish = ReachMap(
            head=target_head,
            recorded=state.now(),
            modules=merged_frozen,
        )
        write(root, to_publish)
    payload = gzip.compress(_serialize_reach(to_publish), mtime=0)
    blob_proc = _git_reach(root, "hash-object", "-w", "--stdin", input_bytes=payload)
    if blob_proc.returncode != 0:
        raise ReachError(
            f"could not store reachability blob: {blob_proc.stderr.decode('utf-8', errors='replace').strip()}"
        )
    blob_sha = blob_proc.stdout.decode("utf-8").strip()
    tree_input = f"100644 blob {blob_sha}\t{REMOTE_BLOB_NAME}\n".encode()
    tree_proc = _git_reach(root, "mktree", input_bytes=tree_input)
    if tree_proc.returncode != 0:
        raise ReachError(
            f"could not build reachability tree: {tree_proc.stderr.decode('utf-8', errors='replace').strip()}"
        )
    tree_sha = tree_proc.stdout.decode("utf-8").strip()
    commit_args = ["commit-tree", tree_sha]
    if parent:
        commit_args += ["-p", parent]
    commit_args += ["-m", f"adlc: update reachability map ({to_publish.head[:12]})"]
    commit_env = {
        "GIT_AUTHOR_NAME": "ADLC",
        "GIT_AUTHOR_EMAIL": "adlc@invalid",
        "GIT_COMMITTER_NAME": "ADLC",
        "GIT_COMMITTER_EMAIL": "adlc@invalid",
    }
    commit_proc = _git_reach(root, *commit_args, extra_env=commit_env)
    if commit_proc.returncode != 0:
        raise ReachError(
            f"could not commit reachability map: {commit_proc.stderr.decode('utf-8', errors='replace').strip()}"
        )
    commit_sha = commit_proc.stdout.decode("utf-8").strip()
    pushed = _git_reach(
        root,
        "push",
        "--quiet",
        "origin",
        f"{commit_sha}:{REMOTE_REACH_REF}",
        timeout=60,
    )
    if pushed.returncode != 0:
        raise ReachError(
            f"could not push {REMOTE_REACH_REF} to origin: {pushed.stderr.decode('utf-8', errors='replace').strip()}"
        )
    _git_reach(root, "update-ref", ORIGIN_REACH_REF, commit_sha)
    return commit_sha


def is_always_full(path: str, *, root: Path | None = None) -> bool:
    normalized = path.removeprefix("./")
    always_full = _test_map(root).always_full
    return any(
        normalized.startswith(entry) if entry.endswith("/") else normalized == entry for entry in always_full
    )


def reverse_entry(path: str, *, root: Path | None = None) -> config.ReverseMapEntry | None:
    """The exact path, then the longest containing tree, owns both entry fields."""
    normalized = path.removeprefix("./")
    entries = _test_map(root).reverse_map
    if normalized in entries:
        return entries[normalized]
    trees = [entry for entry in entries if entry.endswith("/") and normalized.startswith(entry)]
    return entries[max(trees, key=len)] if trees else None


def reverse_readers(path: str, *, root: Path | None = None) -> tuple[str, ...] | None:
    entry = reverse_entry(path, root=root)
    return entry.readers if entry is not None else None


def _in_trees(normalized: str, trees: Iterable[str]) -> bool:
    return any(
        normalized == tree.rstrip("/")
        or normalized.startswith(tree.rstrip("/") + "/")
        for tree in trees
    )


def is_excluded_test_tree(path: str, *, root: Path | None = None) -> bool:
    normalized = path.removeprefix("./")
    return _in_trees(normalized, _test_map(root).excluded_test_trees)


def is_acceptance(path: str, *, root: Path | None = None) -> bool:
    return is_excluded_test_tree(path, root=root)


def is_test_module(path: str, *, root: Path | None = None) -> bool:
    """True for a `test_*.py` module an application test command collects.

    A helper beside the tests is source code like any other: the modules that
    execute or import it are its readers. Excluded opt-in tiers are never
    collected by a selected run.
    """
    root = root if root is not None else resolve_repo_root()
    return _is_test_module(
        path, _test_map(root), config.load_config(root).pytest_direct_opt_ins.paths
    )


def _is_test_module(
    path: str, tm: config.TestMapConfig, opt_in_paths: Iterable[str]
) -> bool:
    normalized = path.removeprefix("./")
    return (
        bool(tm.test_trees)
        and _in_trees(normalized, tm.test_trees)
        and not _in_trees(normalized, tm.excluded_test_trees)
        and not _in_trees(normalized, opt_in_paths)
        and normalized.rsplit("/", 1)[-1].startswith("test_")
        and normalized.endswith(".py")
    )


def application_test_modules(root: Path) -> list[str]:
    """Every test module an application test command collects: the
    prediction's candidates when the map cannot name them."""
    tm = _test_map(root)
    if not tm.test_trees:
        return []
    opt_in_paths = config.load_config(root).pytest_direct_opt_ins.paths
    candidates = set()
    for tree in tm.test_trees:
        base = root / tree
        paths = [base] if base.is_file() else base.rglob("test_*.py") if base.is_dir() else []
        candidates.update(path.relative_to(root).as_posix() for path in paths)
    return sorted(
        module
        for module in candidates
        if not _in_trees(module, tm.excluded_test_trees)
        and not _in_trees(module, opt_in_paths)
        and module.rsplit("/", 1)[-1].startswith("test_")
        and module.endswith(".py")
    )


def missing_map_unit_modules(root: Path) -> tuple[str, ...]:
    """Eligible unit modules owed when no recorded reach map exists."""
    if map_path(root).is_file() or any(shard_dir(root).glob("*.json")):
        return ()
    tm = _test_map(root)
    from adlc import affected

    return tuple(
        module for module in application_test_modules(root)
        if not tm.is_integration_module(module) and not affected.is_slow_case(root, module)
    )


def direct_importers(
    root: Path, path: str, *, index: SourceIndex | None = None
) -> set[str]:
    """Repository modules whose source imports `path`, parsed at selection time.

    The fallback for a Python file the map has never seen — a file this change
    set adds. Every feature adds one, and running the whole tier for each would
    give the phase back to the ordinary case.
    """
    target = _module_name(path)
    if target is None:
        return set()
    if index is not None:
        return {
            module
            for module, imports in index.direct_imports.items()
            if target in imports
        }
    importers: set[str] = set()
    for candidate in _repository_modules(root):
        try:
            tree = ast.parse((root / candidate).read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
        if _imports(tree, target):
            importers.add(candidate)
    return importers


def _module_name(path: str) -> str | None:
    normalized = path.removeprefix("./")
    if not normalized.endswith(".py"):
        return None
    stem = normalized[: -len(".py")]
    parts = stem.split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts else None


def _repository_modules(root: Path) -> list[str]:
    modules: list[str] = []
    for tree in dict.fromkeys((*_test_map(root).source_trees, *_test_map(root).test_trees)):
        base = root / tree
        if not base.exists():
            continue
        for candidate in ([base] if base.is_file() else base.rglob("*.py")):
            modules.append(str(candidate.relative_to(root)))
    return modules


def _direct_imported_names(nodes: Iterable[ast.AST]) -> set[str]:
    """Names matched by the direct-import fallback, including its relative rule."""
    names: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names.add(module)
            names.update(f"{module}.{alias.name}" for alias in node.names)
    return names


def _imports(tree: ast.AST, target: str) -> bool:
    return target in _direct_imported_names(ast.walk(tree))


# --- The searches without a map ----------------------------------------------

#: Characters around a path in prose or code that are not part of the path.
_PUNCTUATION = "\"'`,;:()[]{}"
#: The calls that turn one string into a path segment: `Path("docs") / "x.md"`.
_PATH_CALLS = frozenset({"Path", "PurePath", "PurePosixPath"})


@dataclass(frozen=True)
class SourceIndex:
    """What each source module names and imports, read once per decision.

    Parsing every module under configured `source_trees` takes a few seconds,
    so a decision builds the index once, and only when a changed path needs it.
    `imports` holds every package prefix of each imported name, because
    importing `a.b.c` runs `a/__init__.py` and `a/b/__init__.py` too.
    """

    names: dict[str, frozenset[str]]
    imports: dict[str, frozenset[str]]
    direct_imports: dict[str, frozenset[str]] = field(default_factory=dict)
    trees: dict[str, ast.Module | None] = field(
        default_factory=dict, repr=False, compare=False
    )
    complete: bool = True
    root: Path | None = None

    @cached_property
    def test_modules(self) -> tuple[str, ...]:
        assert self.root is not None
        return self.tests_at(self.root)

    def tests_at(self, root: Path) -> tuple[str, ...]:
        tm = _test_map(root)
        opt_ins = config.load_config(root).pytest_direct_opt_ins.paths
        return tuple(path for path in self.names if _is_test_module(path, tm, opt_ins))

    @cached_property
    def tables(self) -> dict[str, str]:
        assert self.root is not None
        return known_tables(self.root, self)


@workspace.defer_cycle_collection()
def source_index(
    root: Path,
    *,
    direct_only: bool = False,
    previous: SourceIndex | None = None,
    changed: Collection[str] = (),
) -> SourceIndex:
    names: dict[str, frozenset[str]] = {}
    imports: dict[str, frozenset[str]] = {}
    direct_imports: dict[str, frozenset[str]] = {}
    sources = set() if direct_only else set(_source_modules(root))
    repository = set(_repository_modules(root))
    wanted = sources | repository
    invalidated = set(changed)
    reusable = (
        {
            relative: tree
            for relative, tree in previous.trees.items()
            if relative in wanted and relative not in invalidated
        }
        if previous is not None
        else {}
    )
    parsed: dict[str, ast.Module | None] = dict(reusable)
    for relative in sorted(wanted):
        if relative not in parsed:
            try:
                tree = ast.parse((root / relative).read_text(encoding="utf-8"))
                parsed[relative] = tree
            except (SyntaxError, UnicodeDecodeError, OSError):
                parsed[relative] = None
        tree = parsed[relative]
        if tree is None:
            continue
        can_reuse = previous is not None and relative in reusable
        need_direct = relative in repository and not (
            can_reuse and relative in previous.direct_imports
        )
        need_full = relative in sources and not (
            can_reuse
            and relative in previous.names
            and relative in previous.imports
        )
        nodes = list(ast.walk(tree)) if (need_full or need_direct) else []
        if relative in repository:
            direct_imports[relative] = (
                previous.direct_imports[relative]
                if can_reuse and relative in previous.direct_imports
                else frozenset(_direct_imported_names(nodes))
            )
        if relative not in sources:
            continue
        if not need_full:
            names[relative] = previous.names[relative]
            imports[relative] = previous.imports[relative]
            continue
        words, chains = _named_paths(nodes)
        names[relative] = frozenset(words | chains)
        imports[relative] = frozenset(
            prefix
            for name in _imported_names(nodes, relative)
            for prefix in _prefixes(name)
        )
    return SourceIndex(
        names=names,
        imports=imports,
        direct_imports=direct_imports,
        trees=parsed,
        complete=not direct_only,
        root=root,
    )


def _source_modules(root: Path) -> list[str]:
    tm = _test_map(root)
    modules: list[str] = []
    for tree in dict.fromkeys((*tm.source_trees, *tm.test_trees)):
        base = root / tree
        if not base.exists():
            continue
        for candidate in ([base] if base.is_file() else base.rglob("*.py")):
            relative = candidate.relative_to(root).as_posix()
            if not _in_trees(relative, tm.excluded_test_trees):
                modules.append(relative)
    if (root / "conftest.py").is_file():
        modules.append("conftest.py")
    return sorted(set(modules))


def _named_paths(nodes: list[ast.AST]) -> tuple[set[str], set[str]]:
    """The words and the joined runs of one walk's nodes, outermost first."""
    consumed: set[int] = set()
    for node in nodes:
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        ):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                consumed.add(id(first.value))
    chains: set[str] = set()
    for node in nodes:
        if not isinstance(node, ast.BinOp) or id(node) in consumed:
            continue
        if not isinstance(node.op, ast.Div):
            continue
        run: list[str] = []
        for operand in _chain(node, consumed):
            literal = _literal(operand)
            if literal is None:
                _add_run(run, chains)
                run = []
                continue
            consumed.add(id(literal))
            run.append(str(literal.value).strip("/"))
        _add_run(run, chains)
    words: set[str] = set()
    for node in nodes:
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in consumed
        ):
            for word in node.value.split():
                # A sentence may end on a path: "`docs/x.md`." names docs/x.md.
                word = word.strip(_PUNCTUATION).rstrip(".").strip(_PUNCTUATION)
                word = word.removeprefix("./")
                if word:
                    words.add(word)
    return words, chains


def _chain(node: ast.expr, consumed: set[int]) -> list[ast.expr]:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        consumed.add(id(node))
        return [*_chain(node.left, consumed), *_chain(node.right, consumed)]
    return [node]


def _literal(node: ast.expr) -> ast.Constant | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node
    if isinstance(node, ast.Call) and len(node.args) == 1 and not node.keywords:
        function = node.func
        called = (
            function.id
            if isinstance(function, ast.Name)
            else function.attr if isinstance(function, ast.Attribute) else ""
        )
        argument = node.args[0]
        if (
            called in _PATH_CALLS
            and isinstance(argument, ast.Constant)
            and isinstance(argument.value, str)
        ):
            return argument
    return None


def _add_run(run: list[str], names: set[str]) -> None:
    joined = "/".join(segment for segment in run if segment)
    if joined:
        names.add(joined)


def _imported_names(nodes: list[ast.AST], relative: str) -> set[str]:
    """Every module name `relative` imports, relative imports resolved."""
    module = _module_name(relative) or ""
    package = module if relative.endswith("__init__.py") else module.rpartition(".")[0]
    found: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".") if package else []
                parts = parts[: len(parts) - (node.level - 1)]
                source = ".".join([*parts, *([node.module] if node.module else [])])
            else:
                source = node.module or ""
            if source:
                found.add(source)
            found.update(
                f"{source}.{alias.name}" if source else alias.name
                for alias in node.names
                if alias.name != "*"
            )
    return found


def _prefixes(name: str) -> set[str]:
    parts = name.split(".")
    return {".".join(parts[:end]) for end in range(1, len(parts) + 1)}


def is_mention_only(
    module: str, path: str, *, root: Path | None = None
) -> bool:
    """True when `module` names `path` without reading it, by an exception
    `mention_only_root_file_references` states.

    Only mapped tree entries excuse descendants. An exact directory literal
    used to exclude files must not excuse a later read of a file inside it.
    """
    tm = _test_map(root)
    return any(
        reader == module
        and (
            path == entry
            or (
                entry in tm.reverse_map
                and entry.endswith("/")
                and path.startswith(entry)
            )
        )
        for reader, entry in tm.mention_only_root_file_references
    )


def naming_modules(
    index: SourceIndex, path: str, *, audit_cases: tuple[str, ...] = ()
) -> set[str]:
    """The source modules that name `path`, the non-Python analogue of
    `direct_importers`.

    A module names it by its repository path or by a path suffix that
    includes its file name — a test reads its fixtures relative to its own
    directory — or, for a Python file, by its dotted module name, which a
    `python -m` run states. A bare ancestor directory names nothing: a module
    that mentions a top-level package name does not read every file under it.
    """
    normalized = path.removeprefix("./")
    parts = normalized.split("/")
    wanted = {"/".join(parts[start:]) for start in range(len(parts))}
    dotted = _module_name(normalized)
    if dotted:
        wanted.add(dotted)
    matches = {
        module
        for module, names in index.names.items()
        if names & wanted and not is_mention_only(module, normalized, root=index.root)
    }
    # Ignore only the named cases' bodies. Other tests, shared inputs and
    # expressions evaluated at import time can still require ordinary coverage.
    for module in {case.partition("::")[0] for case in audit_cases} & matches:
        tree = index.trees[module]
        if tree is None:
            continue
        words, chains = _named_paths(list(_outside_audits(tree, module, audit_cases)))
        if not wanted & (words | chains):
            matches.remove(module)
    return matches


def _outside_audits(
    scope: ast.Module | ast.ClassDef, owner: str, cases: tuple[str, ...]
) -> Iterable[ast.AST]:
    yield scope
    for node in ast.iter_child_nodes(scope):
        if isinstance(node, ast.ClassDef):
            yield from _outside_audits(node, f"{owner}::{node.name}", cases)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and f"{owner}::{node.name}" in cases:
            for child in ast.iter_child_nodes(node):
                if child not in node.body:
                    yield from ast.walk(child)
        else:
            yield from ast.walk(node)


def importing_modules(index: SourceIndex, seeds: Iterable[str]) -> set[str]:
    """`seeds` and every indexed module that imports one of them, directly or
    through another module."""
    reached = set(seeds)
    names = {name for seed in reached if (name := _module_name(seed))}
    grew = True
    while grew:
        grew = False
        for module, imported in index.imports.items():
            if module in reached or not imported & names:
                continue
            reached.add(module)
            name = _module_name(module)
            if name:
                names.add(name)
            grew = True
    return reached


def is_session_start(path: str, *, root: Path | None = None) -> bool:
    """True for a file pytest loads before any test module, or one that can
    change any test at all: every test depends on it, so no module list — the
    map's, a search's, or a prediction's — can stand in for it.

    Every `conftest.py` counts beside the configured `always_full` list; an
    excluded opt-in tier's conftest does not, because no selected run loads an
    opt-in tier.
    """
    normalized = path.removeprefix("./")
    if is_excluded_test_tree(normalized, root=root):
        return False
    return normalized.rsplit("/", 1)[-1] == "conftest.py" or is_always_full(
        normalized, root=root
    )


def reading_test_modules(index: SourceIndex, path: str) -> tuple[str, ...] | None:
    """The test modules that read or import `path`, found without the map,
    or None when no module list can be named.

    The seeds are the modules that name the path and, for a Python file, the
    path itself; the answer is every test module among them or importing one
    of them. A conftest among those adds every test module under its own
    directory: pytest loads it for those modules and no others. An `always_full`
    file among them makes the answer None, because it reaches every test. So
    does an empty answer: a file read only by directory iteration names no
    reader, and selecting nothing would skip it.
    """
    normalized = path.removeprefix("./")
    seeds = naming_modules(index, normalized)
    if normalized.endswith(".py"):
        seeds.add(normalized)
    reached = importing_modules(index, seeds)
    if any(is_always_full(module, root=index.root) for module in reached):
        return None
    for conftest in [m for m in reached if is_session_start(m, root=index.root)]:
        directory = conftest.rsplit("/", 1)[0] + "/" if "/" in conftest else ""
        reached |= {
            m
            for m in index.imports
            if m.startswith(directory) and is_test_module(m, root=index.root)
        }
    return tuple(sorted(m for m in reached if is_test_module(m, root=index.root))) or None


@workspace.defer_cycle_collection()
def content_readers(
    index: SourceIndex, candidates: dict[str, Iterable[str]]
) -> tuple[str, ...]:
    """Qualify bounded candidates by the definitions their test bodies consume.

    Import closure supplies candidates, not proof of consumption. In particular,
    loading an import-time factory result must not traverse its construction:
    otherwise a health assertion consumes every input of application startup.
    """
    return _ContentReads(index).qualify(candidates)


class _ContentReads:
    def __init__(self, index: SourceIndex) -> None:
        self.modules: dict[str, ast.AST] = {}
        self.module_names: dict[ast.AST, str] = {}
        self.paths: dict[ast.AST, str] = {}
        self.parents: dict[ast.AST, ast.AST] = {}
        self.bindings: dict[tuple[ast.AST, str], list[ast.AST | str]] = {}
        adlc_test_prefixes = ("tests/",) if (index.root / "src/adlc").is_dir() else ()
        for path, tree in index.trees.items():
            if tree is None:
                continue
            name = _module_name(path)
            if path.startswith("packages/adlc/src/"):
                name = _module_name(path.removeprefix("packages/adlc/src/"))
            elif path.startswith("src/"):
                name = _module_name(path.removeprefix("src/"))
            elif path.startswith(adlc_test_prefixes):
                name = Path(path).stem
            if name:
                self.modules[name] = tree
                self.module_names[tree] = name
            self.paths[tree] = path
        for tree in self.paths:
            self._index(tree, tree)

    def _index(self, node: ast.AST, scope: ast.AST) -> None:
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
        ):
            if not isinstance(node, ast.Lambda):
                self.bindings.setdefault((scope, node.name), []).append(node)
            self.parents[node] = scope
            scope = node
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                for argument in ast.walk(node.args):
                    if isinstance(argument, ast.arg):
                        self.bindings[(scope, argument.arg)] = []
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            path = self.paths[self._module(scope)]
            module = self.module_names.get(self._module(scope), "")
            package = (
                module if path.endswith("__init__.py") else module.rpartition(".")[0]
            )
            for alias in node.names:
                if isinstance(node, ast.Import):
                    local = alias.asname or alias.name.split(".")[0]
                    imported = alias.name if alias.asname else local
                else:
                    prefix = node.module or ""
                    if node.level:
                        parts = package.split(".") if package else []
                        prefix = ".".join(
                            [
                                *parts[: len(parts) - node.level + 1],
                                *([prefix] if prefix else []),
                            ]
                        )
                    local = alias.asname or alias.name
                    imported = f"{prefix}.{alias.name}" if prefix else alias.name
                self.bindings.setdefault((scope, local), []).append(imported)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if node.value is not None:
                for target in targets:
                    if isinstance(target, ast.Name):
                        self.bindings.setdefault((scope, target.id), []).append(
                            node.value
                        )
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            self.bindings.setdefault((scope, node.id), [])
        for child in ast.iter_child_nodes(node):
            self._index(child, scope)

    def _module(self, scope: ast.AST) -> ast.AST:
        while scope in self.parents:
            scope = self.parents[scope]
        return scope

    def qualify(self, candidates: dict[str, Iterable[str]]) -> tuple[str, ...]:
        wanted = {path: set(modules) for path, modules in candidates.items()}
        selected: set[str] = set()
        for module in sorted(set().union(*wanted.values())):
            tree = next((t for t, path in self.paths.items() if path == module), None)
            if tree is None:
                continue
            self.found: set[str] = set()
            self.wanted = {
                path for path, modules in wanted.items() if module in modules
            }
            self.visited: set[tuple[ast.AST, str, tuple[str, ...], bool]] = set()
            self.active: set[tuple[ast.AST, str, bool]] = set()
            for node in ast.walk(tree):
                if isinstance(
                    node, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and node.name.startswith("test_"):
                    self._body(node)
                    if self.found:
                        break
            if self.found:
                selected.add(module)
        return tuple(sorted(selected))

    def _body(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for statement in node.body:
            self._visit(statement, node)

    def _binding(
        self, scope: ast.AST, name: str
    ) -> tuple[ast.AST, list[ast.AST | str]]:
        while (scope, name) not in self.bindings and scope in self.parents:
            scope = self.parents[scope]
        return scope, self.bindings.get((scope, name), [])

    def _resolve(
        self,
        scope: ast.AST,
        name: str,
        attributes: tuple[str, ...] = (),
        called: bool = False,
    ) -> None:
        if self.found:
            return
        scope, values = self._binding(scope, name)
        key = scope, name, attributes, called
        active = scope, name, called
        if key in self.visited or active in self.active:
            return
        self.visited.add(key)
        self.active.add(active)
        try:
            self._values(scope, values, attributes, called)
        finally:
            self.active.remove(active)

    def _values(
        self,
        scope: ast.AST,
        values: list[ast.AST | str],
        attributes: tuple[str, ...],
        called: bool,
    ) -> None:
        path = self.paths[self._module(scope)]
        if values and path in self.wanted:
            self.found.add(path)
        for value in values:
            if isinstance(value, str):
                dotted = ".".join((value, *attributes))
                parts = dotted.split(".")
                for end in range(len(parts), 0, -1):
                    tree = self.modules.get(".".join(parts[:end]))
                    if tree is None:
                        continue
                    if end < len(parts):
                        self._resolve(tree, parts[end], tuple(parts[end + 1 :]), called)
                    elif self.paths[tree] in self.wanted:
                        self.found.add(self.paths[tree])
                    break
            elif isinstance(value, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if called and not attributes:
                    self._body(value)
            elif isinstance(value, ast.Lambda):
                if called and not attributes:
                    self._visit(value.body, value)
            elif isinstance(value, ast.ClassDef):
                if attributes:
                    self._resolve(value, attributes[0], attributes[1:], called)
            elif isinstance(value, (ast.Name, ast.Attribute)):
                self._reference(value, scope, attributes, called)
            elif isinstance(value, ast.Call) and isinstance(scope, ast.Module):
                # Inspect direct content reads, but never enter the factory.
                pending: list[ast.AST] = [value]
                while pending:
                    child = pending.pop()
                    if isinstance(child, ast.Lambda):
                        continue
                    if isinstance(child, ast.Call):
                        self._read(child, scope)
                    pending.extend(ast.iter_child_nodes(child))
            else:
                self._visit(value, scope)

    def _reference(
        self,
        node: ast.expr,
        scope: ast.AST,
        attributes: tuple[str, ...] = (),
        called: bool = False,
    ) -> None:
        while isinstance(node, ast.Attribute):
            attributes = (node.attr, *attributes)
            node = node.value
        if isinstance(node, ast.Name):
            self._resolve(scope, node.id, attributes, called)
        elif isinstance(node, ast.Lambda):
            if called:
                self._visit(node.body, node)
        else:
            self._visit(node, scope)

    def _path_values(
        self,
        node: ast.AST,
        scope: ast.AST,
        seen: frozenset[tuple[ast.AST, str]] = frozenset(),
    ) -> set[str]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.Name):
            owner, values = self._binding(scope, node.id)
            if (owner, node.id) in seen:
                return set()
            resolved: set[str] = set()
            for value in values:
                if isinstance(value, str):
                    parts = value.split(".")
                    for end in range(len(parts) - 1, 0, -1):
                        module = self.modules.get(".".join(parts[:end]))
                        if module is not None and end == len(parts) - 1:
                            resolved.update(
                                self._path_values(
                                    ast.Name(id=parts[end], ctx=ast.Load()),
                                    module,
                                    seen | {(owner, node.id)},
                                )
                            )
                            break
                else:
                    resolved.update(
                        self._path_values(value, owner, seen | {(owner, node.id)})
                    )
            return resolved
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left = self._path_values(node.left, scope, seen) or {""}
            right = self._path_values(node.right, scope, seen)
            return {
                f"{a.rstrip('/')}/{b.lstrip('/')}".lstrip("/")
                for a in left
                for b in right
            }
        if isinstance(node, ast.Call) and node.args:
            name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else node.func.attr if isinstance(node.func, ast.Attribute) else ""
            )
            aliases = self._binding(scope, name)[1]
            if name in _PATH_CALLS or any(
                isinstance(v, str) and v.rsplit(".", 1)[-1] in _PATH_CALLS
                for v in aliases
            ):
                return self._path_values(node.args[0], scope, seen)
        return set()

    def _read(self, node: ast.Call, scope: ast.AST) -> None:
        subject = None
        if isinstance(node.func, ast.Attribute) and node.func.attr in {
            "read_text",
            "read_bytes",
            "open",
        }:
            subject = node.func.value
            position = 0
        elif isinstance(node.func, ast.Name) and node.func.id == "open" and node.args:
            subject = node.args[0]
            position = 1
        if subject is None:
            return
        if isinstance(node.func, ast.Name) or node.func.attr == "open":
            mode = (
                node.args[position]
                if len(node.args) > position
                else next((k.value for k in node.keywords if k.arg == "mode"), None)
            )
            if isinstance(mode, ast.Constant) and mode.value not in {"r", "rb", "rt"}:
                return
        for literal in self._path_values(subject, scope):
            for path in self.wanted:
                if path == literal.removeprefix("./") or path.endswith(
                    "/" + literal.lstrip("/")
                ):
                    self.found.add(path)

    def _visit(self, node: ast.AST, scope: ast.AST) -> None:
        if self.found:
            return
        if isinstance(
            node,
            (
                ast.FunctionDef,
                ast.AsyncFunctionDef,
                ast.ClassDef,
                ast.Lambda,
                ast.Import,
                ast.ImportFrom,
            ),
        ):
            return
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return
        if isinstance(node, ast.AnnAssign):
            if node.value is not None:
                self._visit(node.value, scope)
            return
        if isinstance(node, ast.Call):
            self._read(node, scope)
            self._reference(node.func, scope, called=True)
            for argument in [*node.args, *(keyword.value for keyword in node.keywords)]:
                self._visit(argument, scope)
        elif isinstance(node, (ast.Name, ast.Attribute)) and isinstance(
            node.ctx, ast.Load
        ):
            self._reference(node, scope)
        else:
            for child in ast.iter_child_nodes(node):
                self._visit(child, scope)


def known_tables(root: Path, index: SourceIndex) -> dict[str, str]:
    """Each table the ORM models name, with the model module that names it:
    the `__tablename__ = "<name>"` class assignments under configured `models`."""
    models_tree = _test_map(root).schema_trees.models
    if not models_tree or not (root / models_tree).is_dir():
        return {}
    tables: dict[str, str] = {}
    for candidate in sorted((root / models_tree).rglob("*.py")):
        relative = candidate.relative_to(root).as_posix()
        if relative in index.trees:
            tree = index.trees[relative]
        else:
            try:
                tree = ast.parse(candidate.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError, OSError):
                continue
        if tree is None:
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Name) and target.id == "__tablename__"
                    for target in node.targets
                )
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                tables[node.value.value] = relative
    return tables


def table_readers(
    root: Path, index: SourceIndex, source: str
) -> tuple[str, ...] | None:
    """The test modules that read the tables `source` names, or None when it
    names no known table.

    A table is named by any whole identifier word of `source`, so a table that
    only an `op.execute` statement mentions counts. A test module reads a table
    when its string literals name it, or when it imports the table's model
    module or a repository module that imports that model module. Imports are
    direct: the application factory imports every module, so a transitive
    closure would select every test.
    """
    tables = index.tables if index.root == root else known_tables(root, index)
    words = set(re.findall(r"[A-Za-z0-9_]+", source))
    named = [table for table in tables if table in words]
    if not named:
        return None
    readers: set[str] = set()
    repositories_tree = _test_map(root).schema_trees.repositories
    tests = index.test_modules if index.root == root else index.tests_at(root)
    for table in named:
        model = _module_name(tables[table])
        imported = {model}
        if repositories_tree:
            imported.update(
                name
                for module, imports in index.imports.items()
                if module.startswith(repositories_tree)
                and model in imports
                and (name := _module_name(module))
            )
        readers.update(
            module
            for module in tests
            if table in index.names[module] or index.imports[module] & imported
        )
    return tuple(sorted(readers))


def _named_readers(index: SourceIndex, path: str, reach: ReachMap) -> set[str]:
    """The test modules that read a non-Python `path` no entry maps.

    A test module that names it is a reader; another module that names it
    reads it for the tests that executed that module, per the map. Raises
    `ReachError` when no module names it, or when a namer is session-start
    code or unknown to the map.
    """
    namers = naming_modules(index, path)
    if not namers:
        raise ReachError(
            f"{path} is in neither the map nor the reverse map, and no module "
            "names it"
        )
    selected: set[str] = set()
    for namer in sorted(namers):
        if is_test_module(namer, root=index.root):
            selected.add(namer)
            continue
        if is_session_start(namer, root=index.root):
            raise ReachError(f"{path} is named by {namer}, which every test loads")
        executors = reach.executors(namer)
        if not executors:
            raise ReachError(
                f"{path} is named by {namer}, which the map has not seen run"
            )
        selected |= executors
    return selected


def _conftest_suites(path: str, *, root: Path | None = None) -> tuple[str, ...]:
    """The application suites whose test modules sit under a `conftest.py`."""
    integration_tree = _test_map(root).integration_tree
    if integration_tree and path.startswith(integration_tree):
        return ("integration",)
    if integration_tree and "/" in integration_tree:
        integration_top = integration_tree.split("/", 1)[0] + "/"
        if path != "conftest.py" and not path.startswith(integration_top):
            return ("unit",)
    return ("unit", "integration")


def map_inputs_unchanged(root: Path, revision: str) -> bool:
    """A saved coverage map can bound another revision only with unchanged readers.

    Content and membership of Python sources, runner inputs and dependency
    declarations can add readers that the old map never observed.
    """
    from adlc import affected

    try:
        recorded = load(root)
        result = subprocess.run(
            [
                "git",
                "diff",
                "--name-only",
                "--no-renames",
                "-z",
                recorded.head,
                revision,
                "--",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
        inert = affected.inert_checker(root, include_invalidate_on=False)
        return not any(
            (path.endswith(".py") and not inert(path))
            or path == "Makefile"
            or is_always_full(path, root=root)
            for path in result.stdout.split("\0")
            if path
        )
    except (ReachError, OSError, subprocess.SubprocessError):
        return False


def select(
    root: Path,
    changed: Iterable[str],
    *,
    head: str = "",
    source_facts: Callable[[bool], SourceIndex] | None = None,
) -> Selection:
    """The test modules a change set can reach.

    Each path resolves alone: a path no rule can answer for becomes an entry of
    `Selection.unresolved` with the suites it blocks, and the other paths keep
    their readers. Raises `ReachError` only when the map cannot be loaded or
    the change set is empty, because then no path has readers.
    """
    paths = [p.removeprefix("./") for p in changed if p]
    if not paths:
        raise ReachError("the change set is empty")

    tm = _test_map(root)
    reach = load(root)
    notes: list[str] = []
    map_age_note = ""
    if head and reach.head != head:
        age = format_map_age(root, reach.head, head)
        map_age_note = (
            f"the map was recorded at {reach.head[:12]} ({reach.recorded}"
            + (f", {age}" if age else "")
            + ")"
        )
        notes.append(map_age_note)

    known_files = reach.files
    selected: set[str] = set()
    unresolved: dict[str, tuple[tuple[str, ...], str]] = {}
    built: list[SourceIndex] = []

    def index(direct_only: bool = False) -> SourceIndex:
        if not built or (not direct_only and not built[0].complete):
            previous = built[0] if built else None
            built[:] = [
                (
                    source_facts(direct_only)
                    if source_facts
                    else source_index(root, direct_only=direct_only, previous=previous)
                )
            ]
        return built[0]

    for path in paths:
        # `resolve_bounded_selection` owns a path that requires the whole tier.
        if is_always_full(path, root=root):
            continue
        # An excluded opt-in tier with declared readers selects only its
        # declared readers: it must never join a parallel run itself.
        if is_excluded_test_tree(path, root=root):
            declared_excluded = reverse_readers(path, root=root)
            if declared_excluded is not None:
                selected.update(declared_excluded)
                continue
        if is_test_module(path, root=root):
            selected.add(path)
            selected |= reach.executors(path)
            continue
        directory = path.rsplit("/", 1)[0] + "/" if "/" in path else ""
        name = path.rsplit("/", 1)[-1]
        if name == "conftest.py":
            unresolved[path] = (
                _conftest_suites(path, root=root),
                f"every test under {directory} loads it; only the prediction "
                "narrows it",
            )
            continue
        if tm.schema_trees.migrations and path.startswith(tm.schema_trees.migrations):
            try:
                text = (root / path).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                text = ""
            readers = table_readers(root, index(), text)
            if readers is None:
                unresolved[path] = (("integration",), "names no known table")
            else:
                selected.update(readers)
                notes.append(
                    f"{path} is read by the {len(readers)} modules of its tables"
                )
            continue
        if (
            path.endswith(".py")
            and tm.test_trees
            and path.startswith(tm.test_trees)
        ):
            helper_readers = reading_test_modules(index(), path)
            if helper_readers is None:
                unresolved[path] = (
                    ("unit", "integration"),
                    "no bounded set of test modules reads it",
                )
            else:
                selected.update(helper_readers)
            continue
        if path.endswith(".py"):
            if (
                tm.schema_trees.models
                and path.startswith(tm.schema_trees.models)
                and (root / path).is_file()
            ):
                text = (root / path).read_text(encoding="utf-8")
                selected.update(table_readers(root, index(), text) or ())
            if path in known_files:
                selected |= reach.executors(path)
                continue
            declared = reverse_entry(path, root=root)
            if declared is not None and declared.declared_only:
                selected.update(declared.readers)
                continue
            importers = direct_importers(root, path, index=index(direct_only=True))
            if not importers:
                unresolved[path] = (
                    ("unit", "integration"),
                    f"{path} is not in the map and nothing imports it",
                )
                continue
            for importer in importers:
                if is_test_module(importer, root=root):
                    selected.add(importer)
                selected |= reach.executors(importer)
            notes.append(
                f"{path} is new to the map; its {len(importers)} direct "
                "importers stood in for it"
            )
            continue
        readers = reverse_readers(path, root=root)
        if readers is None:
            try:
                named = _named_readers(index(), path, reach)
            except ReachError as error:
                unresolved[path] = (("unit", "integration"), str(error))
                continue
            notes.append(f"{path} is read by the {len(named)} modules that name it")
            readers = tuple(named)
        selected.update(readers)

    # The map keeps a module until the next full run records again, so it can
    # name one the branch has since deleted; pytest refuses a missing path,
    # and a deleted module has no test left to run.
    gone = sorted(m for m in selected if not (root / m).is_file())
    if gone:
        selected.difference_update(gone)
        notes.append(
            f"{len(gone)} modules the map names no longer exist "
            f"({', '.join(gone[:3])})"
        )
    unit = tuple(sorted(m for m in selected if not tm.is_integration_module(m)))
    integration = tuple(sorted(m for m in selected if tm.is_integration_module(m)))
    reason = (
        f"the map selects {len(unit)} unit and {len(integration)} integration "
        f"modules for {len(paths)} changed paths"
    )
    # A map rebuilt by unit runs alone holds unit modules only, and would
    # otherwise select almost no integration test until integration tests
    # recorded again.
    integration_unresolved = bool(tm.integration_tree) and not any(
        m.startswith(tm.integration_tree) for m in reach.modules
    )
    if integration_unresolved:
        integration = ()
        notes.append(
            "the map records no integration module, so the integration selection "
            "is unresolved"
        )
    return Selection(
        unit=unit,
        integration=integration,
        reason=reason,
        notes=tuple(notes),
        map_age_note=map_age_note,
        integration_unresolved=integration_unresolved,
        unresolved=unresolved,
    )
