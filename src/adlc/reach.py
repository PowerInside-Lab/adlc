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
A Python file the map knows also takes the test modules that import it and the
users of a conftest fixture that imports it: the recording leaves out import time.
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
import symtable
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


def offered_names(index: SourceIndex, path: str) -> set[str]:
    """The names under which a module can import `path` or a part of it,
    including those that a package `__init__.py` re-exports from it."""
    names = set(_module_names(path, index.trees))
    packages = {m for m in index.direct_imports if m.endswith("/__init__.py")}
    grew = bool(names)
    while grew:
        grew = False
        # `from .problems import *` names the module, not what it takes.
        sources = names | {name.rpartition(".")[0] for name in names}
        for package in packages:
            if index.direct_imports[package] & sources:
                exported = _re_exported(index, package, names, path)
                grew = grew or not exported <= names
                names |= exported
    return names


def direct_importers(index: SourceIndex, names: set[str]) -> set[str]:
    """The modules whose source imports one of `names`.

    They stand in for a Python file the map has never seen, and join the
    recorded modules of one it has: the recording leaves out import time, so a
    test that uses only a constant or a dataclass of the file has no record.
    """
    return {
        module for module, imports in index.direct_imports.items() if imports & names
    }


def _re_exported(
    index: SourceIndex, package: str, names: set[str], path: str
) -> set[str]:
    """The names under which `package` offers what it imports from `names`,
    the names of the changed file `path` and of its parts: an import, or a
    module-level name for one (`PRICE = prices.PRICE`)."""
    exported: set[str] = set()
    aliases: list[tuple[str, str]] = []
    bindings = _bindings(index.trees[package])
    for bound, nodes in bindings.items():
        for node in nodes:
            if bound == "*":
                source = _import_source(node, package)
                exported |= {
                    name.rpartition(".")[2]
                    for name in names
                    if name.rpartition(".")[0] == source
                }
                if source in names and (tree := index.trees.get(path)):
                    exported |= _bindings(tree).keys() - {"*"}
                continue
            parts = [node]
            if isinstance(node, ast.Assign | ast.AnnAssign):
                value = node.value
                while isinstance(value, ast.Attribute):
                    value = value.value
                if not isinstance(value, ast.Name):
                    continue
                aliases.append((bound, value.id))
                parts = [*ast.walk(node.value), *bindings.get(value.id, ())]
            elif not isinstance(node, ast.Import | ast.ImportFrom):
                continue
            if _imported_names(parts, package) & names:
                exported.add(bound)
    while more := {name for name, source in aliases if source in exported} - exported:
        exported |= more
    return {
        f"{name}.{part}"
        for name in _module_names(package, index.trees)
        for part in exported
    }


def _name_wildcard_imports(tree: ast.Module, text: str) -> None:
    """Add to each `from x import *` the names that the module loads and does
    not bind, so every reader of the tree sees what the import can supply."""
    if "*" not in text:
        return
    # Python allows a wildcard import only at module level.
    wildcards = [
        node
        for node in _module_level(tree)
        if isinstance(node, ast.ImportFrom) and node.names[0].name == "*"
    ]
    if not wildcards:
        return
    module = symtable.symtable(text, "", "exec")
    bound = {
        symbol.get_name()
        for symbol in module.get_symbols()
        if symbol.is_assigned() or symbol.is_imported()
    }
    loaded: set[str] = set()
    scopes = [module]
    while scopes:
        scope = scopes.pop()
        scopes.extend(scope.get_children())
        loaded.update(
            symbol.get_name()
            for symbol in scope.get_symbols()
            if symbol.is_referenced() and (scope is module or symbol.is_global())
        )
    for node in wildcards:
        node.names.extend(ast.alias(name) for name in sorted(loaded - bound))


_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _module_level(tree: ast.Module | ast.ClassDef) -> Iterator[ast.AST]:
    """The statements of the module or class, also those inside a condition or
    a `try`."""
    pending: list[ast.AST] = list(tree.body)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.If | ast.Try | ast.With | ast.ExceptHandler):
            pending.extend(ast.iter_child_nodes(node))
        else:
            yield node


def _bindings(tree: ast.Module) -> dict[str, list[ast.AST]]:
    """What binds each module-level name; an import is split by name, and the
    key `*` holds the wildcard imports."""
    bound: dict[str, list[ast.AST]] = {}
    for node in _module_level(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            for alias in node.names:
                part = (
                    ast.Import([alias])
                    if isinstance(node, ast.Import)
                    else ast.ImportFrom(node.module, [alias], node.level)
                )
                name = alias.asname or alias.name.split(".")[0]
                bound.setdefault(name, []).append(part)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bound.setdefault(node.name, []).append(node)
        else:
            for child in ast.walk(node):
                if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                    bound.setdefault(child.id, []).append(node)
    return bound


def _module_name(path: str) -> str | None:
    normalized = path.removeprefix("./")
    if not normalized.endswith(".py"):
        return None
    stem = normalized[: -len(".py")]
    parts = stem.split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts else None


def _module_names(path: str, modules: Collection[str]) -> frozenset[str]:
    """The names `path` is imported by: from the repository root, and from the
    first directory above it without an `__init__.py`, which a `src` layout and
    pytest put on the import path."""
    parts = path.removeprefix("./").split("/")
    start = len(parts) - 1
    while start and "/".join((*parts[:start], "__init__.py")) in modules:
        start -= 1
    names = (_module_name(path), _module_name("/".join(parts[start:])))
    return frozenset(name for name in names if name)


def _repository_modules(root: Path) -> list[str]:
    modules: list[str] = []
    for tree in dict.fromkeys((*_test_map(root).source_trees, *_test_map(root).test_trees)):
        base = root / tree
        if not base.exists():
            continue
        for candidate in ([base] if base.is_file() else base.rglob("*.py")):
            modules.append(str(candidate.relative_to(root)))
    if (root / "conftest.py").is_file():
        modules.append("conftest.py")
    return modules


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
        return tuple(
            path
            for path, tree in self.trees.items()
            if tree is not None and _is_test_module(path, tm, opt_ins)
        )

    @cached_property
    def fixtures(self) -> _Fixtures:
        return _Fixtures(self)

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
    repository = set(_repository_modules(root))
    sources = set() if direct_only else set(_source_modules(root, repository))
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
                text = (root / relative).read_text(encoding="utf-8")
                tree = ast.parse(text)
                _name_wildcard_imports(tree, text)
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
        imported = frozenset(_imported_names(nodes, relative))
        if relative in repository:
            direct_imports[relative] = (
                previous.direct_imports[relative]
                if can_reuse and relative in previous.direct_imports
                else imported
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
            for name in imported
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


def _source_modules(root: Path, repository: Iterable[str]) -> list[str]:
    excluded = _test_map(root).excluded_test_trees
    return sorted(path for path in repository if not _in_trees(path, excluded))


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


def _import_source(node: ast.ImportFrom, relative: str) -> str:
    """The absolute name of the module that `node` imports from."""
    if not node.level:
        return node.module or ""
    package = (_module_name(relative) or "").split(".")
    if not relative.endswith("__init__.py"):
        package.pop()
    parts = package[: len(package) - (node.level - 1)]
    return ".".join([*filter(None, parts), *([node.module] if node.module else [])])


def _imported_names(nodes: Iterable[ast.AST], relative: str) -> set[str]:
    """Every module name `relative` imports, relative imports resolved, and
    each name it reads as an attribute of an import (`import shop; shop.PRICE`)."""
    found: set[str] = set()
    bound: dict[str, set[str]] = {}
    attributes: list[ast.Attribute] = []
    for node in nodes:
        if isinstance(node, ast.Attribute):
            attributes.append(node)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
                top = alias.name.split(".")[0]
                bound.setdefault(alias.asname or top, set()).add(
                    alias.name if alias.asname else top
                )
        elif isinstance(node, ast.ImportFrom):
            source = _import_source(node, relative)
            if source:
                found.add(source)
            for alias in node.names:
                if alias.name != "*":
                    name = f"{source}.{alias.name}" if source else alias.name
                    found.add(name)
                    bound.setdefault(alias.asname or alias.name, set()).add(name)
    for attribute in attributes:
        parts: list[str] = []
        value: ast.AST = attribute
        while isinstance(value, ast.Attribute):
            parts.append(value.attr)
            value = value.value
        if isinstance(value, ast.Name) and value.id in bound:
            path = ".".join(reversed(parts))
            found.update(f"{name}.{path}" for name in bound[value.id])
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
    names = {name for seed in reached for name in _module_names(seed, index.trees)}
    grew = True
    while grew:
        grew = False
        for module, imported in index.imports.items():
            if module in reached or not imported & names:
                continue
            reached.add(module)
            names |= _module_names(module, index.trees)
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
    of them. A conftest that imports one of those adds the modules that use its
    fixtures (`fixture_readers`); one that names the path adds every test module
    under its own directory: pytest loads it for those modules and no others.
    An `always_full` file among them makes the answer None, because it reaches
    every test. So does an empty answer: a file read only by directory
    iteration names no reader, and selecting nothing would skip it.
    """
    normalized = path.removeprefix("./")
    seeds = naming_modules(index, normalized)
    if normalized.endswith(".py"):
        seeds.add(normalized)
    reached = importing_modules(index, seeds)
    importing = {
        module
        for module in reached - seeds
        if module.rsplit("/", 1)[-1] == "conftest.py"
    }
    if any(is_always_full(module, root=index.root) for module in reached - importing):
        return None
    for conftest in reached - importing:
        if is_session_start(conftest, root=index.root):
            reached |= _tests_under(index, conftest)
    if importing:
        names = {
            name
            for module in reached
            for name in _module_names(module, index.trees)
        }
        users = helper_users(index, names)
        if users is None:
            return None
        reached |= users
    return tuple(sorted(m for m in reached if is_test_module(m, root=index.root))) or None


def _tests_under(index: SourceIndex, conftest: str) -> set[str]:
    directory = conftest.removesuffix("conftest.py")
    return {module for module in index.test_modules if module.startswith(directory)}


def helper_users(index: SourceIndex, names: set[str]) -> set[str] | None:
    """The test modules that reach `names`, code of a test tree, through a
    conftest; None when an `always_full` conftest runs it for every test."""
    users = fixture_readers(index, names, automatic=True)
    if users is None:
        return None
    for conftest in index.fixtures.conftests.values():
        if index.fixtures.runs_for_every_test(conftest, names):
            if is_always_full(conftest, root=index.root):
                return None
            users |= _tests_under(index, conftest)
    return users


def fixture_readers(
    index: SourceIndex, names: set[str], *, automatic: bool = False
) -> set[str] | None:
    """The test modules that use a fixture that reaches an import of `names`,
    through functions of the defining module and other fixtures.

    With `automatic`, an automatic fixture of a conftest counts as used by each
    test under it, and one of an `always_full` conftest makes the answer None.
    Without it such a fixture adds nothing: the caller has the map's record of
    what the tests executed, and one shared fixture would otherwise end the
    pass of every test in the directory.
    """
    fixtures = index.fixtures
    if not any(
        fixtures.uses(fixture)[0] & names
        for path, imported in index.direct_imports.items()
        if imported & names and index.trees[path] is not None
        for fixture in fixtures.defined(path)
    ):
        return set()
    reached: dict[tuple[tuple[str, ...], int, frozenset[str]], bool] = {}
    readers: set[str] = set()
    for module in index.test_modules:
        scope = fixtures.scope(module)
        requests = fixtures.requested_by_tests(module)
        if any(
            fixtures.reaches(scope, name, names, reached, supplied)
            for supplied, requested in requests.items()
            for name in requested
        ):
            readers.add(module)
        # A nearer conftest can replace what an outer automatic fixture
        # requests, so these are resolved for each module.
        for name in fixtures.automatic(scope) if automatic else ():
            if any(
                fixtures.reaches(scope, name, names, reached, supplied)
                for supplied in requests
            ):
                if any(
                    is_always_full(path, root=index.root)
                    and name in fixtures.automatic([path])
                    for path in scope
                ):
                    return None
                readers.add(module)
    return readers


def fixture_decorators(tree: ast.Module) -> set[str]:
    """The names by which a module can call pytest's `fixture` decorator."""
    return {"fixture"} | {
        alias.asname
        for node in _module_level(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name == "fixture" and alias.asname
    }


def fixture_of(
    function: ast.FunctionDef | ast.AsyncFunctionDef, decorators: set[str]
) -> tuple[str, bool] | None:
    """The explicit name of the fixture `function` defines, or "", and whether
    it is automatic; `decorators` are the names of `fixture_decorators`."""
    for decorator in function.decorator_list:
        call = decorator if isinstance(decorator, ast.Call) else None
        target = call.func if call else decorator
        if not (
            getattr(target, "attr", "") == "fixture"
            or getattr(target, "id", "") in decorators
        ):
            continue
        options = {k.arg: k.value for k in call.keywords} if call else {}
        name = getattr(options.get("name"), "value", None) or ""
        autouse = options.get("autouse")
        return name, autouse is not None and getattr(autouse, "value", True) is not False
    return None


@dataclass(frozen=True)
class _Fixture:
    path: str
    function: ast.FunctionDef | ast.AsyncFunctionDef
    automatic: bool


class _Fixtures:
    """Which fixture a request finds, by pytest's rule: the definition or import
    in the test module, then in each conftest from the nearest directory
    outwards. A fixture that requests its own name takes the next one out."""

    def __init__(self, index: SourceIndex) -> None:
        self.index = index
        self.conftests = {
            path.removesuffix("conftest.py"): path
            for path, tree in index.trees.items()
            if path.rsplit("/", 1)[-1] == "conftest.py"
            and tree is not None
            and not is_excluded_test_tree(path, root=index.root)
        }
        self.decorators = {
            path: fixture_decorators(tree)
            for path, tree in index.trees.items()
            if tree is not None
        }
        self.paths: dict[str, str] = {}
        for path in self.decorators:
            for name in _module_names(path, index.trees):
                self.paths.setdefault(name, path)
        self._bound: dict[str, dict[str, list[ast.AST]]] = {}
        self._offered: dict[str, dict[str, list[_Fixture]]] = {}
        self._closures: dict[int, list[ast.AST]] = {}
        self._uses: dict[int, tuple[set[str], set[str]]] = {}
        self._test_requests: dict[str, dict[frozenset[str], set[str]]] = {}

    def scope(self, module: str) -> tuple[str, ...]:
        """The files that supply fixtures to `module`, the nearest first."""
        parts = module.split("/")[:-1]
        directories = ("/".join((*parts[:n], "")) for n in range(len(parts), -1, -1))
        files = [module, *(self.conftests[d] for d in directories if d in self.conftests)]
        return tuple(path for path in dict.fromkeys(files) if self.offered(path))

    def bindings(self, path: str) -> dict[str, list[ast.AST]]:
        if path not in self._bound:
            self._bound[path] = _bindings(self.index.trees[path])
        return self._bound[path]

    def defined(self, path: str) -> Iterator[_Fixture]:
        """The fixtures that `path` itself defines at module level."""
        for node in _module_level(self.index.trees[path]):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                for _name, fixture in self._defined(path, node, set()):
                    yield fixture

    def offered(self, path: str) -> dict[str, list[_Fixture]]:
        """The fixtures that pytest registers for `path`, by their names; more
        than one for a name that the branches of a condition define."""
        if path not in self._offered:
            # Two modules can import from each other.
            offered = self._offered[path] = {}
            for symbol, nodes in self.bindings(path).items():
                for node in nodes:
                    if symbol == "*":
                        source = self.paths.get(_import_source(node, path))
                        for name, found in (
                            self.offered(source).items() if source else ()
                        ):
                            offered.setdefault(name, []).extend(found)
                        continue
                    for name, fixture in self._defined(path, node, set()):
                        offered.setdefault(name or symbol, []).append(fixture)
        return self._offered[path]

    def _defined(
        self, path: str, node: ast.AST, seen: set[int]
    ) -> list[tuple[str, _Fixture]]:
        """The explicit names and the definitions of the fixtures `node` binds."""
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            described = fixture_of(node, self.decorators[path])
            if described is None:
                return []
            return [(described[0], _Fixture(path, node, described[1]))]
        if id(node) in seen:
            return []
        seen.add(id(node))
        source, symbol = path, ""
        if isinstance(node, ast.ImportFrom):
            source = self.paths.get(_import_source(node, path), "")
            symbol = node.names[0].name
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Name):
            symbol = node.value.id
        return [
            found
            for origin in (self.bindings(source).get(symbol, ()) if source else ())
            for found in self._defined(source, origin, seen)
        ]

    def closure(self, path: str, start: ast.AST) -> list[ast.AST]:
        """The nodes of `start` and of each module-level definition it names."""
        if id(start) not in self._closures:
            nodes: list[ast.AST] = []
            seen = {id(start)}
            pending = [start]
            while pending:
                part = pending.pop()
                inner = list(ast.walk(part))
                nodes.extend(inner)
                arguments = getattr(part, "args", None)
                local = {
                    node.arg
                    # The `args` of a call are a list and bind no name.
                    for node in (
                        ast.walk(arguments)
                        if isinstance(arguments, ast.arguments)
                        else ()
                    )
                    if isinstance(node, ast.arg)
                }
                for node in inner:
                    if isinstance(node, ast.Name) and node.id not in local:
                        for origin in self.bindings(path).get(node.id, ()):
                            if id(origin) not in seen:
                                seen.add(id(origin))
                                pending.append(origin)
            self._closures[id(start)] = nodes
        return self._closures[id(start)]

    def uses(self, fixture: _Fixture) -> tuple[set[str], set[str]]:
        """The names a fixture imports, and the fixtures it requests."""
        key = id(fixture.function)
        if key not in self._uses:
            nodes = self.closure(fixture.path, fixture.function)
            self._uses[key] = (
                _imported_names(nodes, fixture.path),
                _parameters(fixture.function)
                | _looked_up(self.index.trees[fixture.path], nodes),
            )
        return self._uses[key]

    def reaches(
        self,
        scope: tuple[str, ...],
        name: str,
        names: set[str],
        reached: dict[tuple[tuple[str, ...], int, frozenset[str]], bool],
        supplied: frozenset[str],
        outside: int = 0,
    ) -> bool:
        """Whether the fixture that a request of `name` finds reaches `names`.
        A value that `parametrize` has `supplied` replaces the fixture for the
        test and for each fixture that it uses."""
        if name in supplied:
            return False
        if name == "*":
            # An automatic fixture runs without the request.
            return any(
                self.reaches(scope, other, names, reached, supplied)
                for path in scope
                for other in self.offered(path).keys() - self.automatic([path])
            )
        for level in range(outside, len(scope)):
            if found := self.offered(scope[level]).get(name):
                break
        else:
            return False
        for fixture in found:
            key = scope, id(fixture.function), supplied
            if key not in reached:
                reached[key] = False
                imported, requested = self.uses(fixture)
                reached[key] = bool(imported & names) or any(
                    self.reaches(
                        scope,
                        other,
                        names,
                        reached,
                        supplied,
                        level + 1 if other == name else 0,
                    )
                    for other in requested
                )
            if reached[key]:
                return True
        return False

    def automatic(self, scope: Iterable[str]) -> set[str]:
        return {
            name
            for path in scope
            for name, found in self.offered(path).items()
            if any(fixture.automatic for fixture in found)
        }

    def requested_by_tests(self, module: str) -> dict[frozenset[str], set[str]]:
        """What the tests of `module` request, and what runs for each of them,
        by the names to which `parametrize` gives a value.

        A test reaches a lookup through its marks, its body, the members of its
        class, and each module-level name that these use. A name that nothing
        applies or calls requests nothing."""
        if module in self._test_requests:
            return self._test_requests[module]
        tree = self.index.trees[module]
        requests: dict[frozenset[str], set[str]] = {}
        looks_up = any(
            isinstance(node, ast.Call) and _called(node) in _LOOKUPS
            for node in ast.walk(tree)
        )

        def looked_up(nodes: list[ast.AST]) -> set[str]:
            if not looks_up:
                return set()
            return _looked_up(
                tree, [part for node in nodes for part in self.closure(module, node)]
            )

        def add(marks: list[ast.AST], nodes: list[ast.AST], names: set[str]) -> None:
            supplied = _supplied(self._applied(module, marks))
            requested = names | looked_up([*marks, *nodes])
            requests.setdefault(supplied, set()).update(requested)

        module_marks: list[ast.AST] = []
        pending: list[tuple[ast.Module | ast.ClassDef, list[ast.AST]]] = [(tree, [])]
        while pending:
            group, outer = pending.pop()
            marks = [*outer, *getattr(group, "decorator_list", ())]
            members: list[ast.AST] = [*getattr(group, "bases", ())]
            classes, tests, assigned, names = [], [], [], set()
            for node in _module_level(group):
                if isinstance(node, ast.ClassDef):
                    classes.append(node)
                elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    if fixture_of(node, self.decorators[module]):
                        members.append(node)
                        names |= _parameters(node)
                    elif node.name.startswith("test"):
                        tests.append(node)
                    else:
                        members.append(node)
                elif "pytestmark" in _names(node):
                    marks.append(getattr(node, "value", None) or node)
                elif any(name.startswith(("test", "Test")) for name in _names(node, ast.Store)):
                    assigned.append(node)
                else:
                    members.append(node)
            if group is tree:
                # A test names the module-level definitions that it reaches.
                members, names, module_marks = [], set(), marks
            for test in tests:
                add(
                    [*marks, *test.decorator_list],
                    [test, *members],
                    names | _parameters(test),
                )
            for node in assigned:
                # `test_x = _check`: the test is a function that it reaches.
                reached = [
                    parameter
                    for part in self.closure(module, node)
                    if isinstance(part, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda)
                    for parameter in _parameters(part)
                ]
                add(marks, [node, *members], names.union(reached))
            if getattr(group, "bases", ()):
                # It can inherit tests that this module does not define.
                add(marks, members, names)
            pending.extend((node, marks) for node in classes)
        if not requests:
            add(module_marks, [], set())
        automatic = self.automatic([module])
        for requested in requests.values():
            requested |= automatic
        self._test_requests[module] = requests
        return requests

    def _applied(self, module: str, marks: list[ast.AST]) -> list[ast.AST]:
        """The expressions of `marks`, through a list and an assigned name."""
        applied = list(marks)
        for mark in applied:
            if isinstance(mark, ast.List | ast.Tuple):
                applied.extend(mark.elts)
            elif isinstance(mark, ast.Name):
                origins = self.bindings(module).get(mark.id, ())
                # An unpacked name holds only a part of the assigned value.
                if (
                    len(origins) == 1
                    and isinstance(origins[0], ast.Assign)
                    and all(isinstance(t, ast.Name) for t in origins[0].targets)
                    and origins[0].value not in applied
                ):
                    applied.append(origins[0].value)
        return applied

    def runs_for_every_test(self, conftest: str, names: set[str]) -> bool:
        """Whether a hook or module-level code of `conftest` reaches `names`."""
        for node in _module_level(self.index.trees[conftest]):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and (
                fixture_of(node, self.decorators[conftest])
                or not (node.name.startswith("pytest_") or node.decorator_list)
            ):
                continue
            if _imported_names(self.closure(conftest, node), conftest) & names:
                return True
        return False


def _parameters(function: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """The parameters that pytest fills: those without a default."""
    arguments = function.args
    named = arguments.args[: len(arguments.args) - len(arguments.defaults)]
    named += [
        argument
        for argument, default in zip(
            arguments.kwonlyargs, arguments.kw_defaults, strict=True
        )
        if default is None
    ]
    return {argument.arg for argument in named}


def _supplied(marks: Iterable[ast.AST]) -> frozenset[str]:
    """The names to which a `parametrize` among `marks` gives a value itself,
    and not through a fixture; none when the mark does not state it literally."""
    given: set[str] = set()
    for call in marks:
        if not isinstance(call, ast.Call) or _called(call) != "parametrize":
            continue
        positions = ("argnames", "argvalues", "indirect")
        options = dict(zip(positions, call.args, strict=False))
        options |= {keyword.arg: keyword.value for keyword in call.keywords}
        try:
            listed = ast.literal_eval(options["argnames"])
            indirect = ast.literal_eval(options.get("indirect", ast.Constant(False)))
            if isinstance(listed, str):
                listed = [name.strip() for name in listed.split(",")]
            if None not in options and indirect is not True:
                given |= set(listed) - set(indirect or ())
        except (KeyError, TypeError, ValueError):
            continue
    return frozenset(given)


def _texts(node: ast.AST | None) -> set[str]:
    return {
        part.value
        for part in (ast.walk(node) if node else ())
        if isinstance(part, ast.Constant) and isinstance(part.value, str)
    }


def _names(node: ast.AST, context: type = ast.expr_context) -> set[str]:
    return {
        part.id
        for part in ast.walk(node)
        if isinstance(part, ast.Name) and isinstance(part.ctx, context)
    }


def _called(call: ast.Call) -> str:
    return getattr(call.func, "attr", getattr(call.func, "id", ""))


_LOOKUPS = ("usefixtures", "getfixturevalue")


def _looked_up(tree: ast.Module, nodes: list[ast.AST]) -> set[str]:
    """The names that `nodes` pass to `usefixtures` and `getfixturevalue`. A
    name that the module does not state can be each of its strings."""
    found: set[str] = set()
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        if _called(node) == "usefixtures":
            passed = list(node.args)
        elif _called(node) == "getfixturevalue":
            passed = [*node.args, *(keyword.value for keyword in node.keywords)]
        else:
            continue
        for argument in passed:
            if isinstance(argument, ast.Constant):
                found |= _texts(argument)
                continue
            around = [
                function
                for function in ast.walk(tree)
                if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
                and any(inner is node for inner in ast.walk(function))
            ]
            scopes = [list(ast.walk(function)) for function in reversed(around)]
            module = [
                part
                for level in _module_level(tree)
                for part in (
                    [level] if isinstance(level, _DEFINITIONS) else ast.walk(level)
                )
            ]
            values = _strings(argument, [*scopes, module], frozenset())
            found |= _texts(tree) if values is None else values
    return found


def _strings(
    node: ast.AST, scopes: list[list[ast.AST]], seen: frozenset[tuple[str, int]]
) -> set[str] | None:
    """The strings that an expression can be, or hold as a collection; None
    when a part of it is not stated in the module, and `*`, any fixture, when
    it is built from parts that the module does not state. `scopes` holds the nodes of
    each scope that the expression can read, the innermost first."""
    if isinstance(node, ast.Constant):
        return _texts(node)
    if isinstance(node, ast.BinOp | ast.JoinedStr):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = _strings(node.left, scopes, seen)
            right = _strings(node.right, scopes, seen)
            if left is not None and right is not None and "*" not in left | right:
                # Two strings, or two collections of strings.
                return left | right | {a + b for a in left for b in right}
        return {"*"}
    if isinstance(node, ast.List | ast.Tuple | ast.Set):
        parts = node.elts
    elif isinstance(node, ast.IfExp):
        parts = [node.body, node.orelse]
    elif isinstance(node, ast.BoolOp):
        parts = node.values
    elif isinstance(node, ast.Starred | ast.NamedExpr):
        parts = [node.value]
    elif isinstance(node, ast.Name):
        parts = None
        for level, scope in enumerate(scopes):
            parts = _values_of(node.id, scope)
            if parts != []:
                scopes = scopes[level:]
                break
        if not parts:
            return None
        if (node.id, len(scopes)) in seen:
            return None
        seen = seen | {(node.id, len(scopes))}
    else:
        return None
    values: set[str] = set()
    for part in parts:
        found = _strings(part, scopes, seen)
        if found is None:
            return None
        values |= found
    return values


def _values_of(name: str, scope: list[ast.AST]) -> list[ast.AST] | None:
    """The expressions that bind `name` in `scope`, or None when something else
    binds it there, such as a parameter or an import."""
    stated: list[ast.AST] = []
    targets: set[int] = set()
    for node in scope:
        if isinstance(node, ast.Assign):
            bound, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value:
            bound, value = [node.target], node.value
        elif isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
            bound, value = [node.target], node.iter
        else:
            continue
        matching = {
            id(part)
            for target in bound
            for part in ast.walk(target)
            if isinstance(part, ast.Name) and part.id == name
        }
        if matching:
            targets |= matching
            stated.append(value)
    for node in scope:
        if (
            (isinstance(node, ast.arg) and node.arg == name)
            or (
                isinstance(node, ast.alias)
                and (node.asname or node.name.split(".")[0]) == name
            )
            or (isinstance(node, _DEFINITIONS) and node.name == name)
            or (
                isinstance(node, ast.Name)
                and node.id == name
                and isinstance(node.ctx, ast.Store)
                and id(node) not in targets
            )
        ):
            return None
    return stated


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
        for path, tree in index.trees.items():
            if tree is None:
                continue
            name = _module_name(path)
            if name:
                self.modules[name] = tree
                self.module_names[tree] = name
            self.paths[tree] = path
        for tree, path in self.paths.items():
            for name in _module_names(path, index.trees):
                self.modules.setdefault(name, tree)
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
        if (scope, name) not in self.bindings:
            values = [
                f"{wildcard.removesuffix('*')}{name}"
                for wildcard in self.bindings.get((scope, "*"), [])
            ]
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

    def importing_tests(path: str) -> set[str]:
        facts = index(direct_only=True)
        names = offered_names(facts, path)
        if is_test_module(path, root=root):
            users = helper_users(facts, names)
            if users is None:
                unresolved[path] = (
                    ("unit", "integration"),
                    "a conftest that every test loads runs its code",
                )
        else:
            users = fixture_readers(facts, names)
        return {
            importer
            for importer in direct_importers(facts, names)
            if is_test_module(importer, root=root)
        } | (users or set())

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
            selected |= {path, *reach.executors(path), *importing_tests(path)}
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
                selected |= reach.executors(path) | importing_tests(path)
                continue
            declared = reverse_entry(path, root=root)
            if declared is not None and declared.declared_only:
                selected.update(declared.readers)
                continue
            names = offered_names(index(direct_only=True), path)
            importers = direct_importers(index(direct_only=True), names)
            users = fixture_readers(index(direct_only=True), names) or set()
            if not users and all(m.endswith("conftest.py") for m in importers):
                unresolved[path] = (
                    ("unit", "integration"),
                    f"{path} is not in the map, and no module outside a conftest "
                    "imports it",
                )
                continue
            selected |= users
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
