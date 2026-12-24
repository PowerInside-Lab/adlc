"""Project configuration and test-map loader for `.adlc/config.yml` and `.adlc/test-map.yml`.

Each repository owns its paths, verification checks, Linear routing, optional
workflows, and test-selection tables in these two YAML files. This module is
the single parser and validator for both files; when a file is absent, callers
receive strictly generic defaults with no repository-specific values.
"""

from __future__ import annotations

import stat
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

CONFIG_PATH = Path(".adlc") / "config.yml"
TEST_MAP_PATH = Path(".adlc") / "test-map.yml"

DEFAULT_FEATURES_DIR = Path("docs/features")
DEFAULT_PYTEST_PYTHON = ".venv/bin/python"
DEFAULT_BATCH_FEATURES = 30
DEFAULT_EVENING_HOUR = 23
PYTEST_PLUGIN_FILES: frozenset[str] = frozenset(
    {
        "src/adlc/resources/pytest_plugin/adlc_pytest_plugin.py",
        "src/adlc/resources/pytest_plugin/_adlc_pth_boot.py",
    }
)

_VALID_CHECK_SCOPES = frozenset({"static", "final"})

#: The values of `lock` on a pytest suite and a command check: `machine` is the
#: machine-wide heavy-run lock, and `none` states that the suite or check
#: shares no machine resource with another run.
MACHINE_LOCK = "machine"
_VALID_LOCKS = (MACHINE_LOCK, "none")

#: The values of `selection` on a pytest suite: `reach` uses the reachability
#: map and delivery reader rules, `changed-tests` runs only changed or added
#: test modules of that suite, and `none` skips that suite outside explicit
#: named runs, `--full`, and batch regression.
SUITE_SELECTION_REACH = "reach"
_VALID_SUITE_SELECTIONS = (SUITE_SELECTION_REACH, "changed-tests", "none")

_CONFIG_TOP_KEYS = frozenset(
    {
        "version",
        "paths",
        "linear",
        "checks",
        "pytest_direct_opt_ins",
        "prediction",
        "operator_note",
        "brief",
        "provenance_exclusions",
        "spending",
        "browser",
        "regression",
        "coordinator",
        "lead",
        "workflow",
        "base_branch",
        "protected_branches",
    }
)

_TEST_MAP_TOP_KEYS = frozenset(
    {
        "version",
        "source_trees",
        "test_trees",
        "integration_tree",
        "excluded_test_trees",
        "reach_source_trees",
        "schema_trees",
        "always_full",
        "reverse_map",
        "mention_only_root_file_references",
        "safe_trees",
        "safe_root_files",
        "declared_reader_files",
        "static_check_files",
        "static_check_python_trees",
        "adlc_code_trees",
        "adlc_record_trees",
        "adlc_code_files",
        "adlc_test_suite",
        "package_scans",
        "smoke",
        "source_audits",
    }
)


@dataclass(frozen=True)
class PathsConfig:
    features_dir: Path = DEFAULT_FEATURES_DIR
    decisions_dir: Path | None = None
    specifications: tuple[str, ...] = ()


@dataclass(frozen=True)
class LinearConfig:
    team: str = ""
    project_id: str | None = None
    started_state: str = ""
    completed_state: str = ""
    areas: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    flaky_labels: tuple[str, ...] = ()

    def accepts_project(self, project: str | None) -> bool:
        return (project or None) == self.project_id


@dataclass(frozen=True)
class CheckRequirements:
    primary_checkout: bool = False
    urls: tuple[str, ...] = ()
    env: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.primary_checkout or self.urls or self.env)


@dataclass(frozen=True)
class CheckConfig:
    name: str
    command: tuple[str, ...]
    paths: tuple[str, ...] = ()
    exclude_paths: tuple[str, ...] = ()
    invalidate_on: tuple[str, ...] = ()
    scope: str = "static"
    prerequisite: tuple[str, ...] = ()
    requires: CheckRequirements = field(default_factory=CheckRequirements)
    redact_output: bool = False
    results_json: str = ""
    selection: bool = False
    lock: str = MACHINE_LOCK
    enabled: bool = True


@dataclass(frozen=True)
class PytestSuiteConfig:
    name: str
    python: str = DEFAULT_PYTEST_PYTHON
    config_file: str = ""
    prerequisite: tuple[str, ...] = ()
    readiness_command: tuple[str, ...] = ()
    readiness_hint: str = ""
    env: dict[str, str] = field(default_factory=dict)
    lock: str = MACHINE_LOCK
    selection: str = SUITE_SELECTION_REACH


@dataclass(frozen=True)
class PytestDirectOptIns:
    env_vars: tuple[str, ...] = ()
    markers: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, list[str]]:
        return {
            "env_vars": list(self.env_vars),
            "markers": list(self.markers),
            "paths": list(self.paths),
        }


@dataclass(frozen=True)
class BriefConditionalRead:
    paths: tuple[str, ...]
    skill: str
    catalog: str = ""
    owner_table_prefix: tuple[str, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class ProvenanceExclusionConfig:
    paths: tuple[Path, ...]
    start: str
    end: str
    reason: str


@dataclass(frozen=True)
class SpendingConfig:
    stop_file: Path | None = None


@dataclass(frozen=True)
class RegressionConfig:
    runner_script: str = ""
    log_directory: str = ""
    batch_features: int = DEFAULT_BATCH_FEATURES
    evening_hour: int = DEFAULT_EVENING_HOUR


@dataclass(frozen=True)
class WorkflowConfig:
    route: str = ""
    stops: str = ""
    unattended_merge: bool = False
    execution_mode: str = "lead"


@dataclass(frozen=True)
class ProjectConfig:
    base_branch: str = ""
    protected_branches: tuple[str, ...] = ("prod", "production")
    workflow: WorkflowConfig = field(default_factory=WorkflowConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    linear: LinearConfig = field(default_factory=LinearConfig)
    checks: tuple[CheckConfig, ...] = ()
    pytest_suites: dict[str, PytestSuiteConfig] = field(default_factory=dict)
    pytest_direct_opt_ins: PytestDirectOptIns = field(
        default_factory=PytestDirectOptIns
    )
    operator_note_required_lines: tuple[str, ...] = ()
    brief_conditional_reads: tuple[BriefConditionalRead, ...] = ()
    provenance_exclusions: tuple[ProvenanceExclusionConfig, ...] = ()
    spending: SpendingConfig | None = None
    browser: bool = False
    regression: RegressionConfig | None = None
    #: The project's coordinator choice: `tool`, and optional `model` and
    #: `effort`; empty when absent.
    coordinator: dict[str, str] = field(default_factory=dict)
    lead: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class SchemaTreesConfig:
    migrations: str = ""
    models: str = ""
    repositories: str = ""
    migration_check: str = ""


@dataclass(frozen=True)
class ReverseMapEntry:
    readers: tuple[str, ...] = ()
    declared_only: bool = False
    audit_cases: tuple[str, ...] = ()


@dataclass(frozen=True)
class TestMapConfig:
    source_trees: tuple[str, ...] = ()
    test_trees: tuple[str, ...] = ()
    integration_tree: str = ""
    excluded_test_trees: tuple[str, ...] = ()
    schema_trees: SchemaTreesConfig = field(default_factory=SchemaTreesConfig)
    always_full: tuple[str, ...] = ()
    reverse_map: dict[str, ReverseMapEntry] = field(default_factory=dict)
    mention_only_root_file_references: tuple[tuple[str, str], ...] = ()
    safe_trees: tuple[str, ...] = ()
    safe_root_files: tuple[str, ...] = ()
    adlc_code_trees: tuple[str, ...] = ()
    adlc_code_files: tuple[str, ...] = ()
    adlc_record_trees: tuple[str, ...] = ()
    package_scans: dict[str, tuple[str, ...]] = field(default_factory=dict)
    smoke: dict[str, tuple[str, ...]] = field(default_factory=dict)
    source_audits: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def is_integration_module(self, path: str) -> bool:
        """True when `path` lies inside the configured `integration_tree`."""
        prefix = self.integration_tree.rstrip("/")
        return bool(prefix) and path.removeprefix("./").startswith(prefix + "/")


def _fail(source: str, message: str) -> Exception:
    from adlc.state import StateError

    return StateError(
        f"{source}: {message}",
        f"repair {source} and run the command again",
    )


def _parse_yaml_mapping(
    text: str, source: str, allowed_keys: frozenset[str]
) -> dict[str, Any]:
    try:
        data = yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except yaml.YAMLError as error:
        raise _fail(source, f"invalid YAML: {error}") from None
    if source == TEST_MAP_PATH.as_posix() and (data is None or data == {}):
        return {"version": 1}
    if not isinstance(data, dict):
        raise _fail(source, "expected a YAML mapping at the top level")
    version = data.get("version")
    if type(version) is not int or version != 1:
        raise _fail(source, f"`version` must be integer 1, got {version!r}")
    unknown = sorted(set(data) - allowed_keys)
    if unknown:
        raise _fail(source, f"unknown top-level key(s): {', '.join(unknown)}")
    return data


def _require_mapping(value: Any, source: str, field_name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _fail(source, f"`{field_name}` must be a mapping")
    return value


def _require_string(
    value: Any, source: str, field_name: str, *, allow_empty: bool = False
) -> str:
    if not isinstance(value, str):
        raise _fail(source, f"`{field_name}` must be a string")
    if not allow_empty and not value.strip():
        raise _fail(source, f"`{field_name}` must be a non-empty string")
    return value


def _require_bool(value: Any, source: str, field_name: str) -> bool:
    if type(value) is not bool:
        raise _fail(source, f"`{field_name}` must be a boolean")
    return value


def _require_string_list(
    value: Any, source: str, field_name: str, *, allow_empty: bool = True
) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise _fail(source, f"`{field_name}` must be a list of strings")
    items = tuple(
        _require_string(entry, source, f"{field_name}[{index}]")
        for index, entry in enumerate(value)
    )
    if not allow_empty and not items:
        raise _fail(source, f"`{field_name}` must not be empty")
    return items


def _require_string_map(value: Any, source: str, field_name: str) -> dict[str, str]:
    raw = _require_mapping(value, source, field_name)
    result: dict[str, str] = {}
    for key, item in raw.items():
        k = _require_string(key, source, f"{field_name} key")
        v = _require_string(item, source, f"{field_name}.{k}")
        result[k] = v
    return result


def _validate_rel_path(
    value: Any,
    source: str,
    field_name: str,
    *,
    root: Path | None = None,
    strip_trailing_slash: bool = False,
    check_symlink_escape: bool = False,
    allow_trailing_space: bool = False,
) -> str:
    text = _require_string(value, source, field_name)
    bad_ws = (text != text.lstrip()) if allow_trailing_space else (text != text.strip())
    if bad_ws or "\x00" in text or "\\" in text:
        raise _fail(
            source, f"`{field_name}` must be a clean repository-relative path: {text!r}"
        )
    if text.startswith("/") or Path(text).is_absolute():
        raise _fail(
            source, f"`{field_name}` must be repository-relative, not absolute: {text!r}"
        )
    cleaned = text.rstrip("/") if strip_trailing_slash else text
    posix = PurePosixPath(cleaned)
    parts = posix.parts
    if not parts or any(part in ("..", "") for part in parts) or parts == (".",):
        raise _fail(
            source,
            f"`{field_name}` escapes or is invalid relative to repository root: {text!r}",
        )
    if ":" in parts[0]:
        raise _fail(
            source, f"`{field_name}` must be a relative path without a drive: {text!r}"
        )
    if check_symlink_escape and root is not None:
        resolved_root = root.resolve()
        candidate = (resolved_root / posix.as_posix()).resolve()
        if not candidate.is_relative_to(resolved_root):
            raise _fail(
                source, f"`{field_name}` resolves outside the repository root: {text!r}"
            )
    return posix.as_posix() + ("/" if text.endswith("/") and not strip_trailing_slash else "")


def _validate_rel_path_list(
    value: Any,
    source: str,
    field_name: str,
    *,
    root: Path | None = None,
    strip_trailing_slash: bool = False,
    allow_trailing_space: bool = False,
) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise _fail(source, f"`{field_name}` must be a list of relative paths")
    return tuple(
        _validate_rel_path(
            entry,
            source,
            f"{field_name}[{index}]",
            root=root,
            strip_trailing_slash=strip_trailing_slash,
            allow_trailing_space=allow_trailing_space,
        )
        for index, entry in enumerate(value)
    )


def _validate_exclude_pattern(value: Any, source: str, field_name: str) -> str:
    """Validate one `checks.commands[].exclude_paths` entry.

    Entries support literal repository-relative paths, trailing-slash directory
    prefixes, and glob patterns using `*`, `?`, and full-segment `**`. Raw
    slash-split segments are checked before normalization so empty (`//`) and
    dot (`.`, `..`) segments cannot slip through, and unsupported negation
    (`!`) or brace syntax (`{...}`) refuses instead of silently mis-matching.
    """
    text = _require_string(value, source, field_name)
    if text != text.strip() or "\x00" in text or "\\" in text:
        raise _fail(
            source,
            f"`{field_name}` must be a clean repository-relative path pattern: {text!r}",
        )
    if text.startswith("/") or Path(text).is_absolute():
        raise _fail(
            source,
            f"`{field_name}` must be repository-relative, not absolute: {text!r}",
        )
    if text.startswith("!"):
        raise _fail(
            source,
            f"`{field_name}` does not support `!` negation patterns: {text!r}",
        )
    if "{" in text or "}" in text:
        raise _fail(
            source,
            f"`{field_name}` does not support `{{...}}` brace expansion: {text!r}",
        )
    body = text[:-1] if text.endswith("/") else text
    segments = body.split("/")
    if not body or any(segment in ("", ".", "..") for segment in segments):
        raise _fail(
            source,
            f"`{field_name}` escapes or is invalid relative to repository root: {text!r}",
        )
    if ":" in segments[0]:
        raise _fail(
            source,
            f"`{field_name}` must be a relative path pattern without a drive: {text!r}",
        )
    if any("**" in segment and segment != "**" for segment in segments):
        raise _fail(
            source,
            f"`{field_name}` may use `**` only as a complete path segment: {text!r}",
        )
    return text


def _validate_exclude_pattern_list(
    value: Any, source: str, field_name: str
) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise _fail(source, f"`{field_name}` must be a list of relative path patterns")
    return tuple(
        _validate_exclude_pattern(entry, source, f"{field_name}[{index}]")
        for index, entry in enumerate(value)
    )


def _parse_paths(raw: Any, source: str, root: Path | None) -> PathsConfig:
    if raw is None:
        return PathsConfig()
    data = _require_mapping(raw, source, "paths")
    allowed = {
        "features_dir",
        "archive_dir",
        "decisions_dir",
        "agent_instructions",
        "specifications",
    }
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _fail(source, f"unknown `paths` key(s): {', '.join(unknown)}")
    features = (
        Path(
            _validate_rel_path(
                data["features_dir"],
                source,
                "paths.features_dir",
                root=root,
                strip_trailing_slash=True,
                check_symlink_escape=True,
            )
        )
        if "features_dir" in data and data["features_dir"] is not None
        else DEFAULT_FEATURES_DIR
    )
    decisions: Path | None = None
    if data.get("decisions_dir") is not None:
        decisions = Path(
            _validate_rel_path(
                data["decisions_dir"],
                source,
                "paths.decisions_dir",
                root=root,
                strip_trailing_slash=True,
                check_symlink_escape=True,
            )
        )
    specifications = (
        _require_string_list(data["specifications"], source, "paths.specifications")
        if "specifications" in data and data["specifications"] is not None
        else ()
    )
    return PathsConfig(
        features_dir=features,
        decisions_dir=decisions,
        specifications=specifications,
    )


def _parse_linear(raw: Any, source: str) -> LinearConfig:
    if raw is None:
        return LinearConfig()
    data = _require_mapping(raw, source, "linear")
    allowed = {
        "team",
        "project_id",
        "area_projects",
        "suite_projects",
        "started_state",
        "completed_state",
        "areas",
        "kinds",
        "flaky_labels",
    }
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _fail(source, f"unknown `linear` key(s): {', '.join(unknown)}")
    team = (
        _require_string(data["team"], source, "linear.team", allow_empty=True)
        if "team" in data and data["team"] is not None
        else ""
    )
    # An empty `project_id` is no project, as an absent one.
    project_id = (
        _require_string(
            data["project_id"], source, "linear.project_id", allow_empty=True
        ).strip()
        or None
        if data.get("project_id") is not None
        else None
    )
    started_state = (
        _require_string(
            data["started_state"], source, "linear.started_state", allow_empty=True
        )
        if data.get("started_state") is not None
        else ""
    )
    completed_state = (
        _require_string(
            data["completed_state"], source, "linear.completed_state", allow_empty=True
        )
        if data.get("completed_state") is not None
        else ""
    )
    areas = (
        _require_string_list(data["areas"], source, "linear.areas")
        if data.get("areas") is not None
        else ()
    )
    kinds = (
        _require_string_list(data["kinds"], source, "linear.kinds")
        if data.get("kinds") is not None
        else ()
    )
    flaky_labels = (
        _require_string_list(data["flaky_labels"], source, "linear.flaky_labels")
        if data.get("flaky_labels") is not None
        else ()
    )
    return LinearConfig(
        team=team,
        project_id=project_id,
        started_state=started_state,
        completed_state=completed_state,
        areas=areas,
        kinds=kinds,
        flaky_labels=flaky_labels,
    )


def _parse_lock(data: dict[str, Any], source: str, field_name: str) -> str:
    lock = data.get("lock")
    if lock is None:
        return MACHINE_LOCK
    if not isinstance(lock, str) or lock not in _VALID_LOCKS:
        raise _fail(
            source,
            f"`{field_name}.lock` must be one of {list(_VALID_LOCKS)}, got {lock!r}",
        )
    return lock


def _parse_suite_selection(data: dict[str, Any], source: str, field_name: str) -> str:
    selection = data.get("selection")
    if selection is None:
        return SUITE_SELECTION_REACH
    if not isinstance(selection, str) or selection not in _VALID_SUITE_SELECTIONS:
        raise _fail(
            source,
            f"`{field_name}.selection` must be one of {list(_VALID_SUITE_SELECTIONS)}, got {selection!r}",
        )
    return selection


def _parse_check_item(
    raw: Any, source: str, index: int, root: Path | None
) -> CheckConfig:
    field_name = f"checks.commands[{index}]"
    data = _require_mapping(raw, source, field_name)
    allowed = {
        "name",
        "command",
        "paths",
        "exclude_paths",
        "invalidate_on",
        "scope",
        "prerequisite",
        "prerequisite_env",
        "defer_on_missing_prerequisite",
        "require_primary_checkout",
        "required_urls",
        "required_env",
        "requires",
        "redact_output",
        "results_json",
        "selection",
        "lock",
        "enabled",
    }
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _fail(source, f"unknown `{field_name}` key(s): {', '.join(unknown)}")
    name = _require_string(data.get("name"), source, f"{field_name}.name")
    command = _require_string_list(
        data.get("command"), source, f"{field_name}.command", allow_empty=False
    )
    paths = (
        _validate_rel_path_list(
            data["paths"], source, f"{field_name}.paths", root=root
        )
        if data.get("paths") is not None
        else ()
    )
    exclude_paths = (
        _validate_exclude_pattern_list(
            data["exclude_paths"], source, f"{field_name}.exclude_paths"
        )
        if data.get("exclude_paths") is not None
        else ()
    )
    invalidate_on = (
        _validate_rel_path_list(
            data["invalidate_on"], source, f"{field_name}.invalidate_on", root=root
        )
        if data.get("invalidate_on") is not None
        else ()
    )
    if invalidate_on and not paths:
        raise _fail(
            source,
            f"`{field_name}.invalidate_on` requires non-empty `{field_name}.paths`",
        )
    scope = (
        _require_string(data["scope"], source, f"{field_name}.scope")
        if data.get("scope") is not None
        else "static"
    )
    if scope not in _VALID_CHECK_SCOPES:
        raise _fail(
            source,
            f"`{field_name}.scope` must be one of {sorted(_VALID_CHECK_SCOPES)}, got {scope!r}",
        )
    prerequisite = (
        _require_string_list(
            data["prerequisite"], source, f"{field_name}.prerequisite", allow_empty=False
        )
        if data.get("prerequisite") is not None
        else ()
    )
    requirements = _require_mapping(data.get("requires", {}), source, f"{field_name}.requires")
    unknown_requires = set(requirements) - {"primary_checkout", "urls", "env"}
    if unknown_requires:
        raise _fail(source, f"unknown requires key(s): {', '.join(sorted(unknown_requires))}")
    primary_checkout = _require_bool(
        requirements.get("primary_checkout", False), source, f"{field_name}.requires.primary_checkout"
    )
    urls = _require_string_list(requirements.get("urls", []), source, f"{field_name}.requires.urls")
    for url in urls:
        if not url.startswith(("http://", "https://")):
            raise _fail(source, f"{field_name}.requires.urls must contain http or https URLs")
    required_env = _require_string_list(requirements.get("env", []), source, f"{field_name}.requires.env")
    redact_output = (
        _require_bool(data["redact_output"], source, f"{field_name}.redact_output")
        if "redact_output" in data
        else False
    )
    results_json = (
        _validate_rel_path(
            data["results_json"],
            source,
            f"{field_name}.results_json",
            root=root,
            strip_trailing_slash=True,
            check_symlink_escape=True,
        )
        if data.get("results_json") is not None
        else ""
    )
    selection = (
        _require_bool(data["selection"], source, f"{field_name}.selection")
        if "selection" in data
        else False
    )
    if selection and not results_json:
        raise _fail(
            source,
            f"`{field_name}.selection: true` requires `{field_name}.results_json`",
        )
    enabled = (
        _require_bool(data["enabled"], source, f"{field_name}.enabled")
        if "enabled" in data
        else True
    )
    return CheckConfig(
        name=name,
        command=command,
        paths=paths,
        exclude_paths=exclude_paths,
        invalidate_on=invalidate_on,
        scope=scope,
        prerequisite=prerequisite,
        requires=CheckRequirements(primary_checkout, urls, required_env),
        redact_output=redact_output,
        results_json=results_json,
        selection=selection,
        lock=_parse_lock(data, source, field_name),
        enabled=enabled,
    )


def _parse_pytest_suite(
    name: str, raw: Any, source: str, root: Path | None
) -> PytestSuiteConfig:
    field_name = f"checks.pytest.{name}"
    data = _require_mapping(raw, source, field_name)
    allowed = {
        "python",
        "config_file",
        "ignore_paths",
        "prerequisite",
        "prerequisite_env",
        "readiness_command",
        "readiness_hint",
        "env",
        "lock",
        "selection",
    }
    # `paths` is retired (`retired_keys`).
    unknown = sorted(set(data) - allowed - {"paths"})
    if unknown:
        raise _fail(source, f"unknown `{field_name}` key(s): {', '.join(unknown)}")
    python = (
        _validate_rel_path(
            data["python"],
            source,
            f"{field_name}.python",
            root=root,
            strip_trailing_slash=True,
        )
        if data.get("python") is not None
        else DEFAULT_PYTEST_PYTHON
    )
    config_file = (
        _validate_rel_path(
            data["config_file"],
            source,
            f"{field_name}.config_file",
            root=root,
            strip_trailing_slash=True,
        )
        if data.get("config_file") is not None
        else ""
    )
    prerequisite = (
        _require_string_list(
            data["prerequisite"], source, f"{field_name}.prerequisite", allow_empty=False
        )
        if data.get("prerequisite") is not None
        else ()
    )
    readiness_command = (
        _require_string_list(
            data["readiness_command"],
            source,
            f"{field_name}.readiness_command",
            allow_empty=False,
        )
        if data.get("readiness_command") is not None
        else ()
    )
    readiness_hint = (
        _require_string(
            data["readiness_hint"],
            source,
            f"{field_name}.readiness_hint",
            allow_empty=True,
        )
        if data.get("readiness_hint") is not None
        else ""
    )
    env = (
        _require_string_map(data["env"], source, f"{field_name}.env")
        if data.get("env") is not None
        else {}
    )
    return PytestSuiteConfig(
        name=name,
        python=python,
        config_file=config_file,
        prerequisite=prerequisite,
        readiness_command=readiness_command,
        readiness_hint=readiness_hint,
        env=env,
        lock=_parse_lock(data, source, field_name),
        selection=_parse_suite_selection(data, source, field_name),
    )


def _parse_checks(
    raw: Any, source: str, root: Path | None
) -> tuple[tuple[CheckConfig, ...], dict[str, PytestSuiteConfig]]:
    if raw is None:
        return (), {}
    data = _require_mapping(raw, source, "checks")
    allowed = {"commands", "pytest"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _fail(source, f"unknown `checks` key(s): {', '.join(unknown)}")
    commands_raw = data.get("commands")
    commands: list[CheckConfig] = []
    if commands_raw is not None:
        if not isinstance(commands_raw, list):
            raise _fail(source, "`checks.commands` must be a list")
        seen_names: set[str] = set()
        for index, entry in enumerate(commands_raw):
            item = _parse_check_item(entry, source, index, root)
            if item.name in seen_names:
                raise _fail(source, f"duplicate check name {item.name!r} in `checks.commands`")
            seen_names.add(item.name)
            commands.append(item)
    pytest_raw = data.get("pytest")
    suites: dict[str, PytestSuiteConfig] = {}
    if pytest_raw is not None:
        mapping = _require_mapping(pytest_raw, source, "checks.pytest")
        for suite_name, suite_entry in mapping.items():
            key = _require_string(suite_name, source, "checks.pytest key")
            if key == "adlc":
                # Earlier release snapshots can retain the retired separate suite.
                continue
            if key not in {"unit", "integration"}:
                raise _fail(source, f"checks.pytest suite must be unit or integration: {key!r}")
            suites[key] = _parse_pytest_suite(key, suite_entry, source, root)
    return tuple(commands), suites


def _parse_pytest_direct_opt_ins(
    raw: Any, source: str, root: Path | None
) -> PytestDirectOptIns:
    if raw is None:
        return PytestDirectOptIns()
    data = _require_mapping(raw, source, "pytest_direct_opt_ins")
    allowed = {"env_vars", "markers", "paths"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _fail(
            source, f"unknown `pytest_direct_opt_ins` key(s): {', '.join(unknown)}"
        )
    env_vars = (
        _require_string_list(data["env_vars"], source, "pytest_direct_opt_ins.env_vars")
        if data.get("env_vars") is not None
        else ()
    )
    markers = (
        _require_string_list(data["markers"], source, "pytest_direct_opt_ins.markers")
        if data.get("markers") is not None
        else ()
    )
    paths = (
        _validate_rel_path_list(
            data["paths"],
            source,
            "pytest_direct_opt_ins.paths",
            root=root,
            strip_trailing_slash=True,
        )
        if data.get("paths") is not None
        else ()
    )
    return PytestDirectOptIns(env_vars=env_vars, markers=markers, paths=paths)


def _parse_brief_conditional_reads(
    raw: Any, source: str, root: Path | None
) -> tuple[BriefConditionalRead, ...]:
    if raw is None:
        return ()
    data = _require_mapping(raw, source, "brief")
    allowed = {"conditional_reads"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _fail(source, f"unknown `brief` key(s): {', '.join(unknown)}")
    entries = data.get("conditional_reads")
    if entries is None:
        return ()
    if not isinstance(entries, list):
        raise _fail(source, "`brief.conditional_reads` must be a list")
    items: list[BriefConditionalRead] = []
    for index, entry in enumerate(entries):
        field_name = f"brief.conditional_reads[{index}]"
        item = _require_mapping(entry, source, field_name)
        item_allowed = {"paths", "skill", "catalog", "owner_table_prefix", "reason"}
        item_unknown = sorted(set(item) - item_allowed)
        if item_unknown:
            raise _fail(
                source, f"unknown `{field_name}` key(s): {', '.join(item_unknown)}"
            )
        paths = _validate_rel_path_list(
            item.get("paths"), source, f"{field_name}.paths", root=root
        )
        if not paths:
            raise _fail(source, f"`{field_name}.paths` must not be empty")
        skill = _validate_rel_path(
            item.get("skill"),
            source,
            f"{field_name}.skill",
            root=root,
            strip_trailing_slash=True,
        )
        catalog = (
            _validate_rel_path(
                item["catalog"],
                source,
                f"{field_name}.catalog",
                root=root,
                strip_trailing_slash=True,
            )
            if item.get("catalog") is not None
            else ""
        )
        prefix_raw = item.get("owner_table_prefix")
        prefixes: tuple[str, ...]
        if prefix_raw is None:
            prefixes = ()
        elif isinstance(prefix_raw, str):
            prefixes = (
                _validate_rel_path(
                    prefix_raw, source, f"{field_name}.owner_table_prefix", root=root
                ),
            )
        else:
            prefixes = _validate_rel_path_list(
                prefix_raw, source, f"{field_name}.owner_table_prefix", root=root
            )
        reason = (
            _require_string(
                item["reason"], source, f"{field_name}.reason", allow_empty=True
            )
            if item.get("reason") is not None
            else ""
        )
        items.append(
            BriefConditionalRead(
                paths=paths,
                skill=skill,
                catalog=catalog,
                owner_table_prefix=prefixes,
                reason=reason,
            )
        )
    return tuple(items)


def _parse_provenance_exclusions(
    raw: Any, source: str, root: Path | None
) -> tuple[ProvenanceExclusionConfig, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise _fail(source, "`provenance_exclusions` must be a list")
    items: list[ProvenanceExclusionConfig] = []
    for index, entry in enumerate(raw):
        field_name = f"provenance_exclusions[{index}]"
        data = _require_mapping(entry, source, field_name)
        allowed = {"paths", "start", "end", "reason"}
        unknown = sorted(set(data) - allowed)
        if unknown:
            raise _fail(source, f"unknown `{field_name}` key(s): {', '.join(unknown)}")
        raw_paths = _validate_rel_path_list(
            data.get("paths"),
            source,
            f"{field_name}.paths",
            root=root,
            strip_trailing_slash=True,
        )
        if not raw_paths:
            raise _fail(source, f"`{field_name}.paths` must not be empty")
        start = _require_string(data.get("start"), source, f"{field_name}.start")
        end_raw = data.get("end")
        if not isinstance(end_raw, str) or not end_raw:
            raise _fail(source, f"`{field_name}.end` must be a non-empty string")
        reason = _require_string(data.get("reason"), source, f"{field_name}.reason")
        items.append(
            ProvenanceExclusionConfig(
                paths=tuple(Path(path) for path in raw_paths),
                start=start,
                end=end_raw,
                reason=reason,
            )
        )
    return tuple(items)


def _parse_spending(raw: Any, source: str, root: Path | None) -> SpendingConfig | None:
    if raw is None:
        return None
    data = _require_mapping(raw, source, "spending")
    allowed = {"stop_file"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _fail(source, f"unknown `spending` key(s): {', '.join(unknown)}")
    stop_file: Path | None = None
    if data.get("stop_file") is not None:
        stop_file = Path(
            _validate_rel_path(
                data["stop_file"],
                source,
                "spending.stop_file",
                root=root,
                strip_trailing_slash=True,
                check_symlink_escape=True,
            )
        )
    return SpendingConfig(stop_file=stop_file)


def _parse_browser(raw: Any, source: str) -> bool:
    if raw is None:
        return False
    if isinstance(raw, dict):
        # Historical snapshots retain the mapping; current validation retires it.
        data = _require_mapping(raw, source, "browser")
        unknown = set(data) - {"enabled", "google_authorization_timeout_seconds"}
        if unknown:
            raise _fail(source, f"unknown browser key(s): {', '.join(sorted(unknown))}")
        return _require_bool(data.get("enabled", True), source, "browser.enabled")
    return _require_bool(raw, source, "browser")


def _parse_regression(
    raw: Any, source: str, root: Path | None
) -> RegressionConfig | None:
    if raw is None:
        return None
    data = _require_mapping(raw, source, "regression")
    allowed = {"runner_script", "log_directory", "batch_features", "evening_hour"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _fail(source, f"unknown `regression` key(s): {', '.join(unknown)}")
    runner_script = (
        _validate_rel_path(
            data["runner_script"],
            source,
            "regression.runner_script",
            root=root,
            strip_trailing_slash=True,
        )
        if data.get("runner_script") is not None
        else ""
    )
    log_directory = (
        _require_string(data["log_directory"], source, "regression.log_directory")
        if data.get("log_directory") is not None
        else ""
    )
    if log_directory and (
        "/" in log_directory
        or "\\" in log_directory
        or log_directory in (".", "..")
    ):
        raise _fail(
            source,
            f"`regression.log_directory` must be a single directory name: {log_directory!r}",
        )
    batch_features = data.get("batch_features", DEFAULT_BATCH_FEATURES)
    if type(batch_features) is not int or batch_features < 1:
        raise _fail(source, "`regression.batch_features` must be a positive integer")
    evening_hour = data.get("evening_hour", DEFAULT_EVENING_HOUR)
    if type(evening_hour) is not int or not 0 <= evening_hour <= 23:
        raise _fail(source, "`regression.evening_hour` must be an integer 0..23")
    return RegressionConfig(
        runner_script=runner_script,
        log_directory=log_directory,
        batch_features=batch_features,
        evening_hour=evening_hour,
    )


def _parse_coordinator(raw: Any, source: str) -> dict[str, str]:
    """The shape alone: a later release's policy can refuse a value that the
    release of an earlier commit allowed, and a verification also parses the
    configuration of an earlier commit (the rule of `retired_keys`), so
    `./adlc validate` and the coordinator start check the policy."""
    if raw is None:
        return {}
    data = _require_string_map(raw, source, "coordinator")
    unknown = sorted(set(data) - {"tool", "model", "effort"})
    if unknown:
        raise _fail(source, f"unknown `coordinator` key(s): {', '.join(unknown)}")
    if "tool" not in data:
        raise _fail(source, "`coordinator.tool` must name the coordinator harness")
    return data


def _parse_lead(raw: Any, source: str) -> dict[str, dict[str, str]]:
    data = _require_mapping(raw, source, "lead")
    for key in data:
        _require_string(key, source, "lead role")
    unknown = sorted(set(data) - {"author", "delegate", "critic"})
    if unknown:
        raise _fail(source, f"unknown `lead` role(s): {', '.join(unknown)}")
    result = {}
    for role, value in data.items():
        fields = _require_string_map(value, source, f"lead.{role}")
        if "tool" not in fields or set(fields) - {"tool", "model", "effort"}:
            raise _fail(source, f"lead.{role} requires tool and optional model/effort")
        result[role] = fields
    return result


def _parse_workflow(raw: Any, source: str) -> WorkflowConfig:
    from adlc import stops

    data = _require_mapping(raw, source, "workflow")
    unknown = sorted(
        set(data) - {"route", "stops", "unattended_merge", "execution_mode"}
    )
    if unknown:
        raise _fail(source, f"unknown `workflow` key(s): {', '.join(unknown)}")
    selected: dict[str, Any] = {}
    if "execution_mode" in data:
        mode = _require_string(
            data["execution_mode"], source, "workflow.execution_mode"
        )
        if mode not in ("lead", "coordinator"):
            raise _fail(source, "workflow.execution_mode must be lead or coordinator")
        selected["execution_mode"] = mode
    for part in ("route", "stops"):
        if part not in data:
            continue
        value = _require_string(data[part], source, f"workflow.{part}")
        canonical = stops.normalize_route(value) if part == "route" else value
        if canonical not in stops.names(part):
            raise _fail(source, f"workflow.{part} {value!r} is not a supported entry")
        selected[part] = value
    if "unattended_merge" in data:
        selected["unattended_merge"] = _require_bool(
            data["unattended_merge"], source, "workflow.unattended_merge"
        )
    return WorkflowConfig(**selected)


@lru_cache(maxsize=16)
def _parse_config_text(text: str, root_str: str) -> ProjectConfig:
    source = CONFIG_PATH.as_posix()
    root = Path(root_str) if root_str else None
    data = _parse_yaml_mapping(text, source, _CONFIG_TOP_KEYS)
    from adlc.workspace import normalize_branch

    try:
        base_branch = (
            normalize_branch(
                _require_string(data["base_branch"], source, "base_branch")
            )
            if "base_branch" in data
            else ""
        )
        protected_branches = (
            tuple(
                normalize_branch(value)
                for value in _require_string_list(
                    data["protected_branches"], source, "protected_branches"
                )
            )
            if "protected_branches" in data
            else ("prod", "production")
        )
    except ValueError as error:
        raise _fail(source, str(error)) from None
    paths = _parse_paths(data.get("paths"), source, root)
    linear = _parse_linear(data.get("linear"), source)
    checks, pytest_suites = _parse_checks(data.get("checks"), source, root)
    direct_opt_ins = _parse_pytest_direct_opt_ins(
        data.get("pytest_direct_opt_ins"), source, root
    )
    operator_note_raw = data.get("operator_note")
    operator_note_required_lines: tuple[str, ...] = ()
    if operator_note_raw is not None:
        note_map = _require_mapping(operator_note_raw, source, "operator_note")
        unknown_note = sorted(set(note_map) - {"required_lines"})
        if unknown_note:
            raise _fail(
                source, f"unknown `operator_note` key(s): {', '.join(unknown_note)}"
            )
        if note_map.get("required_lines") is not None:
            operator_note_required_lines = _require_string_list(
                note_map["required_lines"], source, "operator_note.required_lines"
            )
    brief_reads = _parse_brief_conditional_reads(data.get("brief"), source, root)
    provenance = _parse_provenance_exclusions(
        data.get("provenance_exclusions"), source, root
    )
    spending = _parse_spending(data.get("spending"), source, root)
    browser = _parse_browser(data.get("browser"), source)
    regression = _parse_regression(data.get("regression"), source, root)
    coordinator = _parse_coordinator(data.get("coordinator"), source)
    workflow = (
        _parse_workflow(data["workflow"], source)
        if "workflow" in data
        else WorkflowConfig()
    )
    return ProjectConfig(
        base_branch=base_branch,
        protected_branches=protected_branches,
        workflow=workflow,
        paths=paths,
        linear=linear,
        checks=checks,
        pytest_suites=pytest_suites,
        pytest_direct_opt_ins=direct_opt_ins,
        operator_note_required_lines=operator_note_required_lines,
        brief_conditional_reads=brief_reads,
        provenance_exclusions=provenance,
        spending=spending,
        browser=browser,
        regression=regression,
        coordinator=coordinator,
        lead=_parse_lead(data["lead"], source) if "lead" in data else {},
    )


def parse_config_text(text: str) -> ProjectConfig:
    """Parse `.adlc/config.yml` YAML text without filesystem checks."""
    return _parse_config_text(text, "")


def non_default_check_overrides(cfg: ProjectConfig) -> list[str]:
    """Configured check overrides (`enabled: false` or `selection != 'reach'`)
    that narrow verification below full repository coverage."""
    overrides: list[str] = []
    for check in cfg.checks:
        if not check.enabled:
            overrides.append(f"checks.commands[{check.name}].enabled is false")
    for suite_name, suite_cfg in sorted(cfg.pytest_suites.items()):
        if suite_cfg.selection != SUITE_SELECTION_REACH:
            overrides.append(
                f"checks.pytest.{suite_name}.selection is {suite_cfg.selection!r}"
            )
    return overrides


def requires_full_check_config(root: Path, branch: str) -> bool:
    """True when `branch` is a protected branch or the repository's default
    branch (`origin/HEAD`), or when the default branch cannot be resolved."""
    from adlc import workspace

    cfg = load_config(root)
    try:
        normalized = workspace.normalize_branch(branch) if branch else ""
    except ValueError:
        return True
    if not normalized or normalized in cfg.protected_branches:
        return True
    default_head = workspace.default_branch_head(root)
    if default_head is None:
        return True
    return normalized == default_head[0]


_CONFIG_STAT_CACHE: dict[tuple[str, int, int, int, int], ProjectConfig] = {}
_TEST_MAP_STAT_CACHE: dict[tuple[str, int, int, int, int], TestMapConfig] = {}


def _stat_regular_file(path: Path, source: str) -> tuple[int, int, int, int] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise _fail(source, f"cannot stat file: {error}") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise _fail(source, "must be a regular non-symlink file")
    return (info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_ino)


@dataclass
class _SelectionInputs:
    configs: dict[Path, ProjectConfig] = field(default_factory=dict)
    maps: dict[Path, TestMapConfig] = field(default_factory=dict)


_inputs: ContextVar[_SelectionInputs | None] = ContextVar("selection_inputs", default=None)


@contextmanager
def selection_inputs() -> Iterator[None]:
    """Derive inputs once per checkout during one read-only selection pass.

    Historical checkouts have their own roots. End the pass before waiting,
    executing a command or checking for changed inputs.
    """
    token = _inputs.set(_SelectionInputs())
    try:
        yield
    finally:
        _inputs.reset(token)


def load_config(root: Path) -> ProjectConfig:
    """Load and validate `.adlc/config.yml` under `root`, or return generic defaults."""
    inputs = _inputs.get()
    if inputs is None:
        return _load_config(root)
    if root not in inputs.configs:
        inputs.configs[root] = _load_config(root)
    return inputs.configs[root]


def _load_config(root: Path) -> ProjectConfig:
    resolved = root.resolve()
    path = resolved / CONFIG_PATH
    sig = _stat_regular_file(path, CONFIG_PATH.as_posix())
    if sig is None:
        return ProjectConfig()
    key = (str(resolved), *sig)
    cached = _CONFIG_STAT_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise _fail(CONFIG_PATH.as_posix(), f"cannot read file: {error}") from None
    parsed = _parse_config_text(text, str(resolved))
    if len(_CONFIG_STAT_CACHE) >= 64:
        _CONFIG_STAT_CACHE.clear()
    _CONFIG_STAT_CACHE[key] = parsed
    return parsed


def _parse_schema_trees(
    raw: Any, source: str, root: Path | None
) -> SchemaTreesConfig:
    if raw is None:
        return SchemaTreesConfig()
    data = _require_mapping(raw, source, "schema_trees")
    allowed = {"migrations", "models", "repositories", "migration_check"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _fail(source, f"unknown `schema_trees` key(s): {', '.join(unknown)}")
    return SchemaTreesConfig(
        migrations=(
            _validate_rel_path(
                data["migrations"], source, "schema_trees.migrations", root=root
            )
            if data.get("migrations") is not None
            else ""
        ),
        models=(
            _validate_rel_path(data["models"], source, "schema_trees.models", root=root)
            if data.get("models") is not None
            else ""
        ),
        repositories=(
            _validate_rel_path(
                data["repositories"], source, "schema_trees.repositories", root=root
            )
            if data.get("repositories") is not None
            else ""
        ),
        migration_check=(
            _validate_rel_path(
                data["migration_check"],
                source,
                "schema_trees.migration_check",
                root=root,
                strip_trailing_slash=True,
            )
            if data.get("migration_check") is not None
            else ""
        ),
    )


def _known_smoke(raw: Any, source: str) -> Any:
    """Ignore retired lists in historical snapshots; validate current keys."""
    if isinstance(raw, dict):
        raw = {key: value for key, value in raw.items() if key not in {"frontend", "adlc"}}
    unknown = sorted(set(raw) - {"application"}) if isinstance(raw, dict) else []
    if unknown:
        raise _fail(source, f"unknown `smoke` key(s): {', '.join(map(str, unknown))}")
    return raw


def _parse_path_list_map(
    raw: Any,
    source: str,
    field_name: str,
    *,
    root: Path | None,
    validate_keys_as_paths: bool = False,
    validate_values_as_paths: bool = True,
) -> dict[str, tuple[str, ...]]:
    if raw is None:
        return {}
    mapping = _require_mapping(raw, source, field_name)
    result: dict[str, tuple[str, ...]] = {}
    for key, value in mapping.items():
        clean_key = (
            _validate_rel_path(key, source, f"{field_name} key", root=root)
            if validate_keys_as_paths
            else _require_string(key, source, f"{field_name} key")
        )
        if validate_values_as_paths:
            result[clean_key] = _validate_rel_path_list(
                value, source, f"{field_name}.{clean_key}", root=root
            )
        else:
            result[clean_key] = _require_string_list(
                value, source, f"{field_name}.{clean_key}"
            )
    return result


def _parse_mention_only_refs(
    raw: Any, source: str, root: Path | None
) -> tuple[tuple[str, str], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise _fail(
            source, "`mention_only_root_file_references` must be a list of 2-item pairs"
        )
    items: list[tuple[str, str]] = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, list) or len(entry) != 2:
            raise _fail(
                source,
                f"`mention_only_root_file_references[{index}]` must be a 2-item list [path, reference]",
            )
        reader = _validate_rel_path(
            entry[0],
            source,
            f"mention_only_root_file_references[{index}][0]",
            root=root,
            strip_trailing_slash=True,
        )
        target = _require_string(
            entry[1], source, f"mention_only_root_file_references[{index}][1]"
        )
        items.append((reader, target))
    return tuple(items)


def _parse_reverse_map(raw: Any, source: str, root: Path | None) -> dict[str, ReverseMapEntry]:
    if raw is None:
        return {}
    result = {}
    for key, value in _require_mapping(raw, source, "reverse_map").items():
        path = _validate_rel_path(key, source, "reverse_map key", root=root)
        marked = False
        cases = ()
        if isinstance(value, dict):
            if set(value) - {"readers", "declared_only", "audit_cases"}:
                raise _fail(source, f"unknown reverse_map entry key for {path}")
            cases = _require_string_list(value.get("audit_cases", []), source, f"reverse_map.{path}.audit_cases")
            marked = _require_bool(value.get("declared_only", False), source, f"reverse_map.{path}.declared_only")
            value = value.get("readers", [])
        readers = _validate_rel_path_list(value, source, f"reverse_map.{path}", root=root)
        if any(case.split("::", 1)[0] not in readers for case in cases):
            raise _fail(source, f"reverse_map.{path}.audit_cases must name declared readers")
        result[path] = ReverseMapEntry(readers, marked, cases)
    return result


@lru_cache(maxsize=16)
def _parse_test_map_text(text: str, root_str: str) -> TestMapConfig:
    source = TEST_MAP_PATH.as_posix()
    root = Path(root_str) if root_str else None
    data = _parse_yaml_mapping(text, source, _TEST_MAP_TOP_KEYS)
    audits = data.get("source_audits")
    if isinstance(audits, dict):
        audits = {key: value for key, value in audits.items() if key != "adlc"}
    parsed = TestMapConfig(
        source_trees=(
            _validate_rel_path_list(
                data["source_trees"], source, "source_trees", root=root
            )
            if data.get("source_trees") is not None
            else ()
        ),
        test_trees=(
            _validate_rel_path_list(data["test_trees"], source, "test_trees", root=root)
            if data.get("test_trees") is not None
            else ()
        ),
        integration_tree=(
            _validate_rel_path(
                data["integration_tree"], source, "integration_tree", root=root
            )
            if data.get("integration_tree") is not None
            else ""
        ),
        excluded_test_trees=(
            _validate_rel_path_list(
                data["excluded_test_trees"], source, "excluded_test_trees", root=root
            )
            if data.get("excluded_test_trees") is not None
            else ()
        ),
        schema_trees=_parse_schema_trees(data.get("schema_trees"), source, root),
        always_full=(
            _validate_rel_path_list(
                data["always_full"], source, "always_full", root=root
            )
            if data.get("always_full") is not None
            else ()
        ),
        reverse_map=_parse_reverse_map(data.get("reverse_map"), source, root),
        mention_only_root_file_references=_parse_mention_only_refs(
            data.get("mention_only_root_file_references"), source, root
        ),
        safe_trees=(
            _validate_rel_path_list(data["safe_trees"], source, "safe_trees", root=root)
            if data.get("safe_trees") is not None
            else ()
        ),
        safe_root_files=(
            _validate_rel_path_list(
                data["safe_root_files"],
                source,
                "safe_root_files",
                root=root,
                strip_trailing_slash=True,
            )
            if data.get("safe_root_files") is not None
            else ()
        ),
        adlc_code_trees=(
            _validate_rel_path_list(
                data["adlc_code_trees"],
                source,
                "adlc_code_trees",
                root=root,
                allow_trailing_space=True,
            )
            if data.get("adlc_code_trees") is not None
            else ()
        ),
        adlc_code_files=(
            _validate_rel_path_list(
                data["adlc_code_files"],
                source,
                "adlc_code_files",
                root=root,
                strip_trailing_slash=True,
            )
            if data.get("adlc_code_files") is not None
            else ()
        ),
        smoke=_parse_path_list_map(
            _known_smoke(data.get("smoke"), source),
            source,
            "smoke",
            root=root,
            validate_keys_as_paths=False,
            validate_values_as_paths=True,
        ),
        source_audits=_parse_path_list_map(
            audits,
            source,
            "source_audits",
            root=root,
            validate_keys_as_paths=False,
            validate_values_as_paths=False,
        ),
    )
    for path, entry in parsed.reverse_map.items():
        if not set(entry.audit_cases).issubset(parsed.source_audits.get("all", ())):
            raise _fail(source, f"reverse_map.{path}.audit_cases must name cases in source_audits.all")
    return parsed


def retired_keys(root: Path) -> list[str]:
    """The keys of the checkout's configuration that ADLC no longer reads.

    Every parse ignores them, because a verification also reads the files of
    an earlier commit, which keeps them; `./adlc validate` refuses them in the
    checkout, so its owner deletes them."""
    found: list[str] = []
    data = _raw_mapping(root / CONFIG_PATH)
    def removed(mapping: Any, keys: dict[str, str], prefix: str, source: Path = CONFIG_PATH) -> None:
        if not isinstance(mapping, dict):
            return
        for key, replacement in keys.items():
            if key in mapping:
                found.append(f"{source.as_posix()}: {prefix}{key} is retired; {replacement}")

    removed(data, {"prediction": "use automatic selection or ADLC_PREDICTION_BACKEND"}, "")
    removed(data.get("paths"), {
        "archive_dir": "move existing archives to <features_dir>/archive",
        "agent_instructions": "AGENTS.md and CLAUDE.md are derived",
    }, "paths.")
    removed(data.get("linear"), {
        "area_projects": "use linear.project_id", "suite_projects": "use linear.project_id",
    }, "linear.")
    removed(data.get("browser"), {
        "enabled": "use browser: true", "google_authorization_timeout_seconds": "use the built-in timeout",
    }, "browser.")
    checks = data.get("checks")
    if isinstance(checks, dict):
        commands = checks.get("commands", [])
        for index, command in enumerate(commands if isinstance(commands, list) else []):
            removed(command, {
                "prerequisite_env": "VIRTUAL_ENV is derived",
                "defer_on_missing_prerequisite": "use requires",
                "require_primary_checkout": "use requires.primary_checkout",
                "required_urls": "use requires.urls", "required_env": "use requires.env",
            }, f"checks.commands[{index}].")
        suites = checks.get("pytest")
        removed(suites, {"adlc": "include internal tests in checks.pytest.unit"}, "checks.pytest.")
        for name, suite in (suites or {}).items() if isinstance(suites, dict) else ():
            removed(suite, {
                "prerequisite_env": "VIRTUAL_ENV is derived from the suite interpreter",
                "ignore_paths": "use excluded_test_trees in .adlc/test-map.yml",
            }, f"checks.pytest.{name}.")
    test_map = _raw_mapping(root / TEST_MAP_PATH)
    removed(test_map, {
        "reach_source_trees": "use source_trees", "declared_reader_files": "mark reverse_map entries with declared_only",
        "static_check_files": "use checks.commands[].paths", "static_check_python_trees": "use checks.commands[].paths",
        "package_scans": "ADLC package scans are derived in its own repository", "adlc_record_trees": "record trees follow configured workspace paths", "adlc_test_suite": "ADLC internal tests run in the unit suite",
    }, "", TEST_MAP_PATH)
    for section in ("smoke", "source_audits"):
        removed(test_map.get(section), {"adlc": "use application for smoke or all for source_audits"}, section + ".", TEST_MAP_PATH)
    suites = checks.get("pytest") if isinstance(checks, dict) else None
    for name, suite in (suites or {}).items() if isinstance(suites, dict) else ():
        if isinstance(suite, dict) and "paths" in suite:
            found.append(
                f"{CONFIG_PATH.as_posix()}: `checks.pytest.{name}.paths` is no longer "
                "read, because ADLC passes the selected tests to pytest; delete the key"
            )
    smoke = test_map.get("smoke")
    if isinstance(smoke, dict) and smoke.get("frontend") not in (None, []):
        found.append(
            f"{TEST_MAP_PATH.as_posix()}: `smoke.frontend` is no longer read; delete "
            "it, and run the frontend tests with an entry of `checks.commands` in "
            f"`{CONFIG_PATH.as_posix()}`"
        )
    return found


def _raw_mapping(path: Path) -> dict[Any, Any]:
    """The YAML mapping of `path`; `{}` for a missing file or another shape,
    which the full parse reports."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def load_test_map(root: Path) -> TestMapConfig:
    inputs = _inputs.get()
    if inputs is None:
        return _load_test_map(root)
    if root not in inputs.maps:
        inputs.maps[root] = _load_test_map(root)
    return inputs.maps[root]


def _load_test_map(root: Path) -> TestMapConfig:
    """Load declarations and derive repository inputs from the current checkout."""
    from dataclasses import replace

    resolved = root.resolve()
    path = resolved / TEST_MAP_PATH
    sig = _stat_regular_file(path, TEST_MAP_PATH.as_posix())
    if sig is None:
        parsed = TestMapConfig()
    else:
        key = (str(resolved), *sig)
        parsed = _TEST_MAP_STAT_CACHE.get(key)
        if parsed is None:
            try:
                text = path.read_text(encoding="utf-8")
            except OSError as error:
                raise _fail(TEST_MAP_PATH.as_posix(), f"cannot read file: {error}") from None
            parsed = _parse_test_map_text(text, str(resolved))
            if len(_TEST_MAP_STAT_CACHE) >= 64:
                _TEST_MAP_STAT_CACHE.clear()
            _TEST_MAP_STAT_CACHE[key] = parsed
    if parsed.test_trees:
        return _derive_inputs(resolved, parsed)
    result = subprocess.run(["git", "ls-files", "-z"], cwd=resolved, capture_output=True, text=True, check=False)
    paths = load_config(resolved).paths
    excluded = [paths.features_dir.as_posix() + "/"]
    if paths.decisions_dir:
        excluded.append(paths.decisions_dir.as_posix() + "/")
    candidates = sorted({
        path for path in result.stdout.split("\0")
        if Path(path).name.startswith("test_") and path.endswith(".py")
        and not any(path.startswith(tree.rstrip("/") + "/") for tree in (*excluded, *parsed.excluded_test_trees))
    })
    # Exact module paths prevent discovery from sweeping unrelated opt-in directories.
    return _derive_inputs(resolved, replace(parsed, test_trees=tuple(candidates)))


def _derive_inputs(root: Path, declarations: TestMapConfig) -> TestMapConfig:
    """The installed paths and shared pytest inputs, with project additions."""
    from dataclasses import replace

    cfg = load_config(root)
    records = [cfg.paths.features_dir.as_posix().rstrip("/") + "/"]
    if cfg.paths.decisions_dir:
        records.append(cfg.paths.decisions_dir.as_posix().rstrip("/") + "/")
    code_trees = (".adlc/", ".agents/skills/adlc/", ".claude/skills/adlc/")
    code_files = (
        "adlc", "AGENTS.md", "CLAUDE.md",
        *(tree + "README.md" for tree in records),
        ".claude/adlc-coordinator.settings.json",
        ".codex/adlc-worker.hooks.json", ".codex/adlc-coordinator.hooks.json",
        ".codex/rules/adlc.rules",
    )
    always = {
        "pyproject.toml", "pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg",
        "uv.lock", "poetry.lock", "Pipfile.lock", "requirements.txt",
        "requirements-dev.txt", "conftest.py",
        *PYTEST_PLUGIN_FILES,
    }
    for tree in declarations.test_trees:
        current = root / tree
        if not current.is_dir():
            current = current.parent
        while current.is_relative_to(root):
            prefix = current.relative_to(root)
            for name in ("pyproject.toml", "pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg"):
                always.add((prefix / name).as_posix())
                if (current / name).is_file():
                    always.add((prefix / "conftest.py").as_posix())
            if current == root:
                break
            current = current.parent
    always.update(suite.config_file for suite in cfg.pytest_suites.values() if suite.config_file)
    return replace(
        declarations,
        adlc_code_trees=tuple(dict.fromkeys((*code_trees, *declarations.adlc_code_trees))),
        adlc_code_files=tuple(dict.fromkeys((*code_files, *declarations.adlc_code_files))),
        adlc_record_trees=tuple(records),
        safe_trees=tuple(dict.fromkeys((*code_trees, ".claude/", ".codex/", *records, *declarations.safe_trees))),
        safe_root_files=tuple(dict.fromkeys((*code_files, "orca.yaml", *declarations.safe_root_files))),
        always_full=tuple(sorted(always | set(declarations.always_full))),
        package_scans=(
            {"tests/test_adlc_execution.py::test_the_observed_instant_has_one_owner": ("src/adlc/",)}
            if (root / "src/adlc").is_dir() else {}
        ),
    )
