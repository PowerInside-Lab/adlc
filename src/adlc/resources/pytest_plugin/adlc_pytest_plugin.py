"""Standalone ADLC pytest plugin: case recorder, reachability recorder, and
worker direct-start delegator.

Runs inside the target repository's test virtual environment with zero `adlc`
or `yaml` imports. Running this file directly with `--runtime-profile` prints
interpreter and installed-distribution metadata as JSON using only the Python
standard library without importing `pytest`.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shlex
import subprocess
import sys
import time
import types
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

#: One failed case's diagnosis. Far below the 40-line and 64 KiB tail that
#: bounds a stage's context, so the printed section of several cases stays
#: small.
MAX_FAILURE_MESSAGE_LINES = 20
MAX_FAILURE_MESSAGE_BYTES = 4096

RECORDED_RUN_VARIABLE = "ADLC_RECORDED_RUN"
REACH_RECORD_VARIABLE = "ADLC_REACH_RECORD"
CLAUDE_SESSION_VARIABLE = "CLAUDE_CODE_SESSION_ID"
CODEX_SESSION_VARIABLE = "CODEX_THREAD_ID"
ORCA_TERMINAL_VARIABLE = "ORCA_TERMINAL_HANDLE"

#: Generic empty direct-start opt-in defaults used when `.adlc/local/state.json`
#: does not provide `pytest_direct_opt_ins`.
DEFAULT_DIRECT_OPT_INS: dict[str, tuple[str, ...]] = {
    "env_vars": (),
    "markers": (),
    "paths": (),
}

#: Generic empty source trees used when `.adlc/local/state.json` does not
#: provide `source_trees`.
DEFAULT_REACH_SOURCE_TREES: tuple[str, ...] = ()

#: The output options a delegated start drops: they change no selection and
#: no outcome, and the recorder owns its output. A short-flag group such as
#: `-xvs` holds the stop-on-failure flag `-x` as well.
OUTPUT_OPTIONS = re.compile(
    r"-[vqsx]+|-r[A-Za-z]+|--(?:verbose|quiet|no-header)|--(?:capture|tb)=\S+"
)
#: The stop-on-failure options a delegated start drops: a recorded run records
#: every selected case, and running more cases hides no failure.
STOP_OPTIONS = re.compile(r"-x|--exitfirst|--maxfail=[0-9]+")
#: The options above whose value can follow as the next argument.
VALUE_OPTIONS = ("--capture", "--tb", "--maxfail")


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def runtime_profile() -> dict[str, str]:
    """Read the interpreter that runs pytest, including installed packages."""
    distributions = []
    for distribution in importlib.metadata.distributions():
        metadata = distribution.metadata
        name = metadata["Name"]
        if name:
            distributions.append(
                (re.sub(r"[-_.]+", "-", name.lower()), metadata["Version"])
            )
    return {
        "implementation": platform.python_implementation(),
        "version": sys.version,
        "system": platform.platform(),
        "architecture": platform.machine(),
        "distributions": _digest(sorted(distributions)),
    }


def _cli_main(argv: Sequence[str]) -> int:
    if list(argv) == ["--runtime-profile"]:
        print(json.dumps(runtime_profile(), sort_keys=True))
        return 0
    sys.stderr.write("usage: adlc_pytest_plugin.py --runtime-profile\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli_main(sys.argv[1:]))


import pytest  # noqa: E402  # stdlib-only --runtime-profile probe exits above without importing pytest


@dataclass(frozen=True, slots=True)
class WorkerContext:
    """The facts that make a pytest process an agent session's."""

    variable: str
    branch: str
    slug: str
    stage: str
    root: Path
    adlc_bin: Path
    direct_opt_ins: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class DelegatedStart:
    """A worker's pytest start, read as the arguments of `./adlc verify --debug`."""

    selections: tuple[str, ...]
    #: `--keyword=<expression>` and `--marker=<expression>`, from `-k` and `-m`.
    narrows: tuple[str, ...]
    output: tuple[str, ...]
    stops: tuple[str, ...]
    unsupported: tuple[str, ...]

    def arguments(self, slug: str) -> list[str]:
        """The arguments of the equivalent `./adlc verify` call."""
        return ["verify", slug, "--debug", *self.selections, *self.narrows]


def _find_adlc_checkout(start: Path) -> tuple[Path, Path] | None:
    """Walk parent directories from `start` to find executable `.adlc/local/bin/adlc`."""
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for directory in (current, *current.parents):
        candidate = directory / ".adlc" / "local" / "bin" / "adlc"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return directory, candidate
    return None


def _find_reach_root(config: pytest.Config) -> Path:
    """Locate the checkout root for reachability recording."""
    starts = [
        Path(config.invocation_params.dir).resolve(),
        Path(config.rootpath).resolve(),
    ]
    for marker in (".adlc", ".git"):
        for start in starts:
            for directory in (start, *start.parents):
                if (directory / marker).exists():
                    return directory
    return Path(config.rootpath).resolve()


def _read_json_mapping(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _git_branch(root: Path) -> str | None:
    """Read the checked-out branch name from `.git/HEAD`, falling back to
    `git symbolic-ref` only when `.git/HEAD` holds Git's `reftable` sentinel
    (`ref: refs/heads/.invalid`).

    Returns `None` on a detached `HEAD` or unreadable Git metadata.
    An unresolved reftable sentinel raises before a worker can start pytest.
    """
    dot_git = root / ".git"
    if dot_git.is_file():
        try:
            text = dot_git.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if not text.startswith("gitdir:"):
            return None
        raw = text.removeprefix("gitdir:").strip()
        if not raw:
            return None
        git_dir = Path(raw)
        if not git_dir.is_absolute():
            git_dir = (root / git_dir).resolve()
    elif dot_git.is_dir():
        git_dir = dot_git
    else:
        return None
    head_file = git_dir / "HEAD"
    if not head_file.is_file():
        return None
    try:
        head = head_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    prefix = "ref: refs/heads/"
    if not head.startswith(prefix):
        return None
    branch = head.removeprefix(prefix).strip()
    if branch == ".invalid":
        clean_env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"}
        }
        try:
            result = subprocess.run(
                ["git", "--git-dir", str(git_dir), "symbolic-ref", "--quiet", "HEAD"],
                cwd=root,
                env=clean_env,
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            # Reftable keeps the sentinel for a detached HEAD too. Confirm
            # that state separately, so a failed branch lookup is no exemption.
            if result.returncode == 1 and not result.stdout.strip():
                detached = subprocess.run(
                    ["git", "--git-dir", str(git_dir), "rev-parse", "--symbolic-full-name", "HEAD"],
                    cwd=root,
                    env=clean_env,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=5,
                )
                if detached.returncode == 0 and detached.stdout.strip() == "HEAD":
                    return None
        except (OSError, subprocess.SubprocessError):
            result = None
        resolved = result.stdout.strip() if result is not None else ""
        if (
            result is None
            or result.returncode != 0
            or not resolved.startswith("refs/heads/")
            or not (name := resolved.removeprefix("refs/heads/"))
            or name == ".invalid"
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in name)
            or any(char in name for char in "~^:?*[\\")
            or ".." in name
            or "@{" in name
            or any(part.startswith(".") or part.endswith((".", ".lock")) or not part for part in name.split("/"))
        ):
            raise pytest.UsageError(
                "adlc: cannot resolve the worker's reftable branch; "
                "next (caller): run the selected tests through ./adlc verify"
            )
        branch = resolved.removeprefix("refs/heads/").strip()
    return branch or None


def _direct_opt_ins(state_data: Mapping[str, Any]) -> dict[str, tuple[str, ...]]:
    raw = state_data.get("pytest_direct_opt_ins")
    if not isinstance(raw, dict):
        return dict(DEFAULT_DIRECT_OPT_INS)
    resolved: dict[str, tuple[str, ...]] = {}
    for key, default in DEFAULT_DIRECT_OPT_INS.items():
        value = raw.get(key)
        if isinstance(value, list) and all(
            isinstance(item, str) and item.strip() for item in value
        ):
            resolved[key] = tuple(item.strip() for item in value)
        else:
            resolved[key] = default
    return resolved


def _source_trees(root: Path) -> tuple[str, ...]:
    state_data = _read_json_mapping(root / ".adlc" / "local" / "state.json") or {}
    raw = state_data.get("source_trees")
    if (
        isinstance(raw, list)
        and raw
        and all(isinstance(item, str) and item.strip() for item in raw)
    ):
        return tuple(item.strip() for item in raw)
    return DEFAULT_REACH_SOURCE_TREES


def worker_context(
    directory: Path, environment: Mapping[str, str]
) -> WorkerContext | None:
    """The worker context of a pytest process started in `directory`, or `None`.

    Reads only `.adlc/local/state.json`, `.git/HEAD`, and `.driver.json` in
    pure standard-library JSON with zero `adlc` or `yaml` imports.
    """
    claude_or_codex = next(
        (
            name
            for name in (CLAUDE_SESSION_VARIABLE, CODEX_SESSION_VARIABLE)
            if environment.get(name)
        ),
        None,
    )
    orca_terminal = environment.get(ORCA_TERMINAL_VARIABLE, "")
    if claude_or_codex is None and not orca_terminal:
        return None

    found = _find_adlc_checkout(directory)
    if found is None:
        return None
    root, adlc_bin = found

    state_data = _read_json_mapping(root / ".adlc" / "local" / "state.json")
    if state_data is None:
        return None
    slug = state_data.get("slug")
    state_branch = state_data.get("branch")
    open_stage = state_data.get("open_stage")
    open_tool = state_data.get("open_tool")
    features_dir = state_data.get("features_dir")
    if (
        not isinstance(slug, str)
        or not slug.strip()
        or not isinstance(state_branch, str)
        or not state_branch.strip()
        or not isinstance(open_stage, str)
        or not open_stage.strip()
    ):
        return None

    if open_tool == "antigravity":
        features_path = (
            root / features_dir.strip()
            if isinstance(features_dir, str) and features_dir.strip()
            else root / "docs" / "features"
        )
        driver_data = _read_json_mapping(features_path / slug / ".driver.json")
        assignment = (
            driver_data.get("assignment") if isinstance(driver_data, dict) else None
        )
        if (
            not isinstance(assignment, dict)
            or assignment.get("accepted")
            or assignment.get("tool") != "antigravity"
            or not orca_terminal
            or assignment.get("terminal") != orca_terminal
        ):
            return None
        variable = ORCA_TERMINAL_VARIABLE
    else:
        if claude_or_codex is None:
            return None
        variable = claude_or_codex

    branch = _git_branch(root)
    if not branch or branch != state_branch:
        return None

    return WorkerContext(
        variable=variable,
        branch=branch,
        slug=slug.strip(),
        stage=open_stage.strip(),
        root=root,
        adlc_bin=adlc_bin,
        direct_opt_ins=_direct_opt_ins(state_data),
    )


def _selections_within_opt_in_paths(
    config: pytest.Config, root: Path, opt_in_paths: Sequence[str]
) -> bool:
    """True when every selection of the start lies inside a direct-start opt-in tree."""
    if (
        not opt_in_paths
        or config.args_source != pytest.Config.ArgsSource.ARGS
        or not config.args
    ):
        return False
    tiers = [(root / rel_path).resolve() for rel_path in opt_in_paths]
    directory = Path(config.invocation_params.dir)
    return all(
        any(
            (directory / selection.split("::", 1)[0]).resolve().is_relative_to(tier)
            for tier in tiers
        )
        for selection in config.args
    )


def _matches_direct_opt_in(
    config: pytest.Config,
    context: WorkerContext,
    environment: Mapping[str, str],
) -> bool:
    env_vars = context.direct_opt_ins.get("env_vars", ())
    if any(environment.get(name, "").strip() == "1" for name in env_vars):
        return True
    markers = context.direct_opt_ins.get("markers", ())
    markexpr = str(config.getoption("markexpr", "") or "").strip()
    if markexpr == "slow" or (markexpr and markexpr in markers):
        return True
    paths = context.direct_opt_ins.get("paths", ())
    return _selections_within_opt_in_paths(config, context.root, paths)


def parse_start(
    arguments: Sequence[str],
    positional: Sequence[str],
    directory: Path,
    root: Path,
) -> DelegatedStart:
    """Read a pytest start's `arguments` under the delegation contract.

    `positional` holds the selections that pytest parsed; with none, the
    invocation `directory` is the selection. Each one becomes a
    repository-relative path, with its `::` qualifier kept. A name with no
    `/` that is no path in `directory` passes as written: it is a dotted
    module name, which `verify` resolves from the root. A selection that
    starts with `-` would read as an option of `verify`, so it is refused.
    `-k` and `-m` keep their last expression, as pytest does.
    """
    narrows: dict[str, str] = {}
    output: list[str] = []
    stops: list[str] = []
    unsupported: list[str] = []
    tokens = iter(arguments)
    for token in tokens:
        if token == "--":
            break
        if not token.startswith("-"):
            # A selection, which `positional` holds, or an option's value.
            continue
        if token in ("-k", "-m"):
            narrows[token] = next(tokens, "")
        elif token[:2] in ("-k", "-m") and not token.startswith("--"):
            narrows[token[:2]] = token[2:].removeprefix("=")
        elif token in VALUE_OPTIONS:
            written = f"{token}={next(tokens, '')}"
            (stops if STOP_OPTIONS.fullmatch(written) else output).append(written)
        elif STOP_OPTIONS.fullmatch(token):
            stops.append(token)
        elif OUTPUT_OPTIONS.fullmatch(token):
            if token.startswith("--") or "x" not in token:
                output.append(token)
            else:
                # A short-flag group: `-x` stops, the other flags are output.
                stops.append("-x")
                if rest := token[1:].replace("x", ""):
                    output.append("-" + rest)
        else:
            unsupported.append(token)
    selections: list[str] = []
    for written in positional or [str(directory)]:
        path, separator, qualifier = written.partition("::")
        candidate = directory / path
        selection = (
            written
            if not separator and "/" not in path and not candidate.exists()
            else os.path.relpath(candidate.resolve(), root.resolve())
            + separator
            + qualifier
        )
        (unsupported if selection.startswith("-") else selections).append(selection)
    return DelegatedStart(
        selections=tuple(selections),
        narrows=tuple(
            f"{option}={narrows[short]}"
            for short, option in (("-k", "--keyword"), ("-m", "--marker"))
            if narrows.get(short)
        ),
        output=tuple(output),
        stops=tuple(stops),
        unsupported=tuple(unsupported),
    )


def refusal_message(context: WorkerContext, start: DelegatedStart) -> str:
    """Format the refusal message without importing `adlc.state`."""
    verify = f"./adlc verify {context.slug}"
    rest = shlex.join(["./adlc", *start.arguments(context.slug)])
    opt_env = context.direct_opt_ins.get("env_vars", DEFAULT_DIRECT_OPT_INS["env_vars"])
    env_hint = (
        ", ".join(f"{name}=1" for name in opt_env)
        if opt_env
        else "the configured direct-start opt-in"
    )
    message = (
        f"this pytest start is refused, because {context.variable} is set, "
        f"the branch {context.branch} names the live workspace "
        f"{context.slug}, its {context.stage} run is open, and the recorded "
        f"run takes no {', '.join(start.unsupported)}"
    )
    action = (
        f"run the rest of the start with `{rest}`; a selection is a node "
        "ID, a test module path, a dotted module name, or a directory below "
        "a tier root, narrowed with -k or -m, and output and stop-on-failure "
        "options are dropped. A failure called pre-existing is proved once "
        f"at the base commit with `{verify} --debug --base <node-id> ...`, "
        "and later stages cite that run; a whole tier that the operator "
        f"requests runs with `{verify} --full`. The slow tier "
        "(`-m slow`), direct-start opt-in runs "
        f"({env_hint}), and the pytest processes "
        "of a recorded run start pytest unchanged"
    )
    return f"adlc: {message}\nadlc: next (caller): {action}"


def delegate(config: pytest.Config, context: WorkerContext) -> None:
    """Run the start as `.adlc/local/bin/adlc verify <slug> --debug ...` and
    end the session with its exit status, or refuse unsupported options before
    collection."""
    positional = (
        list(config.args) if config.args_source == pytest.Config.ArgsSource.ARGS else []
    )
    start = parse_start(
        config.invocation_params.args,
        positional,
        Path(config.invocation_params.dir),
        context.root,
    )
    if start.unsupported:
        raise pytest.UsageError(refusal_message(context, start))
    if start.output:
        print(
            f"adlc: dropped {', '.join(start.output)}: the recorded run owns its "
            "output",
            flush=True,
        )
    if start.stops:
        print(
            f"adlc: dropped {', '.join(start.stops)}: the recorded run executes "
            "every selected case",
            flush=True,
        )
    shown = shlex.join(["./adlc", *start.arguments(context.slug)])
    print(f"adlc: this pytest start runs as `{shown}`", flush=True)
    status = subprocess.run(
        [str(context.adlc_bin), *start.arguments(context.slug)],
        cwd=context.root,
        check=False,
    ).returncode
    pytest.exit(f"`{shown}` exited {status}", returncode=status)


def execution_profile(config: pytest.Config) -> dict[str, Any]:
    """Hash configured inputs without recording arbitrary option values."""
    transport = {
        "case_request",
        "case_events",
        "collectonly",
        "file_or_dir",
        "keyword",
        "markexpr",
        # Plugin attachment flags (`-p adlc_pytest_plugin` vs `PYTEST_PLUGINS`)
        # differ across worker and merge invocations; non-ADLC plugins remain
        # covered by `execution_profile["plugins"]`.
        "plugins",
    }
    # xdist's worker count and scheduling choose how cases are spread over
    # processes, not what a case computes; the digest leaves them out, so a
    # case that passed in a parallel run is not repeated in a serial one.
    transport |= {
        "numprocesses",
        "maxprocesses",
        "maxworkerrestart",
        "dist",
        "tx",
        "px",
        "distload",
        "loadscopereorder",
        "maxschedchunk",
        "testrunuid",
    }
    plugins = []
    for name, plugin in config.pluginmanager.list_name_plugin():
        # xdist registers this session and its reporter only for execution. Collection still
        # resolves its worker settings, but starts no worker process.
        if plugin is None or name in {"dsession", "terminaldistreporter"}:
            continue
        identity = (
            plugin.__name__
            if isinstance(plugin, types.ModuleType)
            else f"{type(plugin).__module__}.{type(plugin).__qualname__}"
        )
        # Each local WorkerController registers this transport hook while
        # starting its gateway. It selects xdist.remote, not test inputs.
        if identity == "xdist.workermanage.WorkerController.RemoteHook":
            continue
        # ADLC's own plugin and its registered recorder classes are transport
        # plumbing, not test inputs.
        if identity == "adlc_pytest_plugin" or identity.startswith(
            "adlc_pytest_plugin."
        ):
            continue
        if identity.endswith("conftest") or name.endswith("conftest.py"):
            identity = (
                Path(name).resolve().relative_to(config.rootpath).as_posix()
                if Path(name).resolve().is_relative_to(config.rootpath)
                else identity
            )
        plugins.append(identity)
    workers = len(config.getoption("tx", []) or [])
    # pytest 9 deprecates `config.inicfg` and offers no public list of the read values.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        configuration = dict(config.inicfg)
    return {
        "runtime": runtime_profile(),
        "options": _digest(
            {
                key: value
                for key, value in vars(config.option).items()
                if key not in transport
            }
        ),
        "configuration": _digest(configuration),
        "plugins": sorted(plugins),
        "workers": workers,
        "mode": "parallel" if workers else "serial",
        "distribution": str(config.getoption("dist", "no")) if workers else "no",
        "selection": {
            "keyword": config.getoption("keyword"),
            "marker": config.getoption("markexpr"),
        },
        "runner": {name: os.environ.get(name) for name in ("ENVIRONMENT", "DEBUG")},
    }


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--case-request", help="JSON file with the selected case identifiers"
    )
    parser.addoption("--case-events", help="JSONL file for controller reports")


def pytest_configure(config: pytest.Config) -> None:
    if RECORDED_RUN_VARIABLE not in os.environ:
        context = worker_context(Path(config.invocation_params.dir), os.environ)
        if context is not None and not _matches_direct_opt_in(
            config, context, os.environ
        ):
            delegate(config, context)

    request_data: dict[str, Any] | None = None
    request = config.getoption("case_request")
    events = config.getoption("case_events")
    if request and events:
        request_data = json.loads(Path(request).read_text(encoding="utf-8"))
        config.pluginmanager.register(
            PytestCaseRecorder(config, request_data, Path(events))
        )

    record_from_request = bool(request_data and request_data.get("record_reach"))
    if os.environ.get(REACH_RECORD_VARIABLE) == "1" or record_from_request:
        root = (
            Path(request_data["root"]).resolve()
            if record_from_request
            and request_data is not None
            and isinstance(request_data.get("root"), str)
            and request_data["root"]
            else _find_reach_root(config)
        )
        raw_trees = (
            request_data.get("source_trees")
            if record_from_request and request_data is not None
            else None
        )
        source_trees = (
            tuple(
                item.strip()
                for item in raw_trees
                if isinstance(item, str) and item.strip()
            )
            if isinstance(raw_trees, list) and raw_trees
            else _source_trees(root)
        )
        config.pluginmanager.register(ReachRecorder(root, source_trees))


class PytestCaseRecorder:
    """Filter collected cases on each worker; record reports on the controller."""

    def __init__(self, config: pytest.Config, request: dict[str, Any], path: Path):
        self.config = config
        self.request = request
        self.path = path
        self.repository = Path(request.get("root", Path.cwd())).resolve()
        self.controller = not hasattr(config, "workerinput")
        self.ids: list[str] | None = None
        self.deselected: list[str] = []
        self.profile: dict[str, Any] | None = None
        if self.controller:
            path.write_text("", encoding="utf-8")

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_sessionstart(self, session: pytest.Session) -> Any:
        yield
        self.profile = execution_profile(self.config)
        self.emit(
            kind="execution-profile",
            invocation=self.request.get("invocation", "p1"),
            profile=self.profile,
        )
        if self.request.get("configure_only"):
            self.emit(kind="configuration-complete")
            pytest.exit("delivery configuration recorded", returncode=0)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(
        self, item: pytest.Item, call: pytest.CallInfo[Any]
    ) -> Any:
        report = yield
        if report.failed and call.excinfo is not None:
            exception_type = type(call.excinfo.value)
            name = f"{exception_type.__module__}.{exception_type.__qualname__}"
            if re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", name):
                report.user_properties.append(("adlc_exception_type", name))
        if not self.controller and self.profile is not None:
            report.user_properties.append(
                ("adlc_case_runtime", self.profile["runtime"])
            )
        return report

    def emit(self, **event: Any) -> None:
        if self.controller:
            with self.path.open("a", encoding="utf-8") as output:
                output.write(json.dumps(event, ensure_ascii=True) + "\n")
                output.flush()

    def identifier(self, item: pytest.Item) -> str:
        """The repository-relative module and the qualifier of `item`."""
        module = item.path.resolve().relative_to(self.repository).as_posix()
        return module + "::" + item.nodeid.partition("::")[2]

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        # A collection that names cases also reports the cases a `-k` or `-m`
        # narrow removed, so the caller can compare a list with its whole
        # module. A slow case stays out: the ordinary tier never collects it.
        if self.request.get("ids") is None:
            self.deselected += [
                self.identifier(item)
                for item in items
                if item.get_closest_marker("slow") is None
            ]

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        for item in items:
            # pytest's public nodeid has no setter. Set its backing field at
            # collection so reports and xdist share one unambiguous identity:
            # files outside the configuration root can have an empty module id.
            # pytest 9.2 reads it from a structured `_id`, earlier pytest from
            # the string `_nodeid`.
            identifier = self.identifier(item)
            if hasattr(item, "_id"):
                item._id = type(item._id).parse(identifier)
            else:
                item._nodeid = identifier
        selected = self.request.get("ids")
        if selected is None:
            return
        order = {node: index for index, node in enumerate(selected)}
        selected = set(selected)
        removed = [item for item in items if item.nodeid not in selected]
        items[:] = [item for item in items if item.nodeid in selected]
        if self.request.get("ordered"):
            items.sort(key=lambda item: order[item.nodeid])
        if removed:
            self.config.hook.pytest_deselected(items=removed)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        if self.controller:
            self.ids = [item.nodeid for item in session.items]
            if self.request.get("cases"):
                self.emit(
                    kind="collection",
                    ids=self.ids,
                    unnarrowed=list(dict.fromkeys([*self.ids, *self.deselected])),
                )
            else:
                self.emit(kind="collection", ids=self.ids)

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, ids: list[str]) -> None:
        if self.ids is not None and self.ids != ids:
            self.emit(kind="collection-error")
        self.ids = list(ids)
        self.emit(kind="collection", ids=self.ids)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self.emit(kind="collection-error")

    def pytest_runtest_logstart(self, nodeid: str) -> None:
        self.emit(kind="start", id=nodeid, seconds=time.monotonic())

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        event: dict[str, Any] = {
            "kind": "phase",
            "id": report.nodeid,
            "phase": report.when,
            "outcome": report.outcome,
            "xfail": hasattr(report, "wasxfail"),
            "seconds": report.duration,
            "external_inputs_verified": dict(report.user_properties).get(
                "adlc_external_inputs_verified", True
            )
            is True,
            "execution_verified": bool(
                self.profile is not None
                and (
                    self.profile["mode"] == "serial"
                    or dict(report.user_properties).get("adlc_case_runtime")
                    == self.profile["runtime"]
                )
            ),
        }
        if report.failed:
            try:
                failure = self.failure_report(report)
            except Exception:
                # A diagnosis that cannot be read must not lose the outcome.
                failure = None
            if failure is not None:
                event["failure"] = failure
        self.emit(**event)

    def repository_path(self, path: str | Path) -> str | None:
        """The repository-relative path of `path`, or None outside the repository."""
        resolved = Path(path)
        if not resolved.is_absolute():
            resolved = Path.cwd() / resolved
        try:
            return resolved.resolve().relative_to(self.repository).as_posix()
        except ValueError:
            return None

    def failure_report(self, report: pytest.TestReport) -> dict[str, Any] | None:
        """The bounded message and repository-relative locations of a failure.

        Reads report attributes only. A missing crash representation falls back
        to the report text; a location pytest did not supply is not invented.
        """
        crash = getattr(report.longrepr, "reprcrash", None)
        traceback = getattr(report.longrepr, "reprtraceback", None)
        message = crash.message if crash is not None and crash.message else None
        message = (message or report.longreprtext).replace("\x00", "").strip()
        if not message:
            return None
        lines = message.splitlines()
        kept = "\n".join(lines[:MAX_FAILURE_MESSAGE_LINES])
        encoded = kept.encode("utf-8")
        text = encoded[:MAX_FAILURE_MESSAGE_BYTES].decode("utf-8", errors="ignore")
        truncated = len(lines) > MAX_FAILURE_MESSAGE_LINES or len(encoded) > len(
            text.encode("utf-8")
        )

        locations: list[dict[str, Any]] = []
        crash_file = self.repository_path(crash.path) if crash is not None else None
        if crash is not None and crash_file is not None:
            locations.append(
                {"label": "crash", "file": crash_file, "line": int(crash.lineno)}
            )
        case_file = report.nodeid.split("::", 1)[0]
        for entry in reversed(getattr(traceback, "reprentries", None) or []):
            location = getattr(entry, "reprfileloc", None)
            if location is None or self.repository_path(location.path) != case_file:
                continue
            frame = {
                "label": "case-frame",
                "file": case_file,
                "line": int(location.lineno),
            }
            if not locations or (frame["file"], frame["line"]) != (
                locations[0]["file"],
                locations[0]["line"],
            ):
                locations.append(frame)
            break
        if not locations and report.location is not None:
            definition = self.repository_path(
                Path(self.config.rootpath, report.location[0])
            )
            line = report.location[1]
            if definition is not None and isinstance(line, int) and line >= 0:
                locations.append(
                    {"label": "test-definition", "file": definition, "line": line + 1}
                )
        result: dict[str, Any] = {
            "message": text,
            "truncated": truncated,
            "locations": locations,
        }
        exception_type = dict(report.user_properties).get("adlc_exception_type")
        if isinstance(exception_type, str) and re.fullmatch(
            r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", exception_type
        ):
            result["exception_type"] = exception_type
        errno = re.search(r"\[Errno (-?\d+)\]", text)
        if errno:
            result["errno"] = int(errno[1])
        return result

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, exitstatus: int) -> None:
        self.emit(kind="session", exit=int(exitstatus))


def _head(root: Path) -> str:
    """The commit this recording describes, or the empty string."""
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip()


class ReachRecorder:
    """Accumulate, per test module, the repository files its tests executed.

    One coverage object per test module using `sysmon`. Collection and
    import-time execution stay outside every module's recording window by
    construction because recording starts at the first test's setup.
    """

    def __init__(self, root: Path, source_trees: Sequence[str]) -> None:
        self._root = root.resolve()
        self._source_paths = [
            str((self._root / tree).resolve())
            for tree in source_trees
            if (self._root / tree).exists()
        ]
        self._current: str | None = None
        self._coverage: Any = None
        self._modules: dict[str, set[str]] = {}

    def switch(self, module: str) -> None:
        if module == self._current:
            return
        self.stop()
        self._start(module)

    def _start(self, module: str) -> None:
        if not self._source_paths:
            return
        try:
            import coverage

            cov = coverage.Coverage(
                data_file=None,
                branch=False,
                config_file=False,
                source=self._source_paths,
            )
            cov.set_option("run:core", "sysmon")
            cov.start()
        except Exception:
            return

        self._current = module
        self._coverage = cov

    def stop(self) -> None:
        if self._coverage is None or self._current is None:
            return
        self._coverage.stop()
        data = self._coverage.get_data()
        # `source=` makes coverage add every unexecuted source file to the data
        # when `get_data()` runs, so a file with no recorded lines was never
        # executed.
        executed: set[str] = set()
        for name in data.measured_files():
            if not data.lines(name):
                continue
            resolved = Path(name).resolve()
            if resolved.is_relative_to(self._root):
                executed.add(resolved.relative_to(self._root).as_posix())
        self._modules.setdefault(self._current, set()).update(executed)
        self._coverage = None
        self._current = None

    def write(self, worker: str) -> None:
        """Write this process's reachability shard under `.adlc-cache/reach.d/`."""
        self.stop()
        if not self._modules:
            return
        shard_dir = self._root / ".adlc-cache" / "reach.d"
        shard_dir.mkdir(parents=True, exist_ok=True)
        # Sequential unit and integration runs reuse worker names; keep both
        # shards until `adlc.reach` folds them on its next read.
        (shard_dir / f"{worker}-{uuid4().hex}.json").write_text(
            json.dumps(
                {
                    "head": _head(self._root),
                    "modules": {
                        module: sorted(files) for module, files in self._modules.items()
                    },
                },
                indent=1,
            ),
            encoding="utf-8",
        )

    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        resolved = item.path.resolve()
        if resolved.is_relative_to(self._root):
            self.switch(resolved.relative_to(self._root).as_posix())

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        del session, exitstatus
        self.write(os.environ.get("PYTEST_XDIST_WORKER", "main"))
