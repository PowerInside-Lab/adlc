"""ADLC installation, pin synchronization, assignment lease, and worktree commands.

Owns `.adlc/local/state.json`, `.adlc/local/bin/adlc`, `.adlc/local/share/adlc/`,
tracked 12-line `SKILL.md` stubs, managed `.gitignore` entries, and the CLI
commands `init`, `install`, `sync`, `upgrade`, `worktree setup`,
`worktree archive`, and `worktree remove`.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any

from adlc import git_common_dir, resources, workspace
from adlc.state import StateError

if TYPE_CHECKING:
    from adlc import orca_cli

#: Closed metadata fields persisted in gitignored `.adlc/local/state.json`.
STATE_FIELDS: tuple[str, ...] = (
    "slug",
    "branch",
    "features_dir",
    "assigned_terminal",
    "assigned_tool",
    "active_pin",
    "adlc_bin",
    "staged_pin",
    "open_stage",
    "open_tool",
    "pytest_direct_opt_ins",
    "source_trees",
)

#: Managed `.gitignore` markers and entries.
GITIGNORE_BEGIN = "# BEGIN ADLC"
GITIGNORE_END = "# END ADLC"
MANAGED_GITIGNORE_ENTRIES: tuple[str, ...] = (
    "# The gate's reachability map: a local observation of a local run.",
    ".adlc-cache/",
    "# The ADLC driver's own coordination state and its headless critics' output;",
    "# never a lifecycle record.",
    ".driver.json",
    ".driver.lock",
    ".lead.json",
    "/{features_dir}/*/child-*.json",
    ".lead.json.*.tmp",
    ".adlc.lock",
    ".adlc-locks/",
    ".critic-*.log",
    ".critic-*.exit",
    ".critic-*.process.json",
    ".critic-*.notification.json",
    ".critic-*.json.*.tmp",
    "# The temporary file of a record write before it replaces the record.",
    ".adlc.yml.*.tmp",
    ".timeline.md.*.tmp",
    "# Local pinned ADLC binaries, materialized share guides, state, and non-Git verification fallback.",
    ".adlc/local/",
    "# Materialized Claude Code local settings for ADLC pytest plugin attachment.",
    ".claude/settings.local.json",
    "# The record of a shown operator question, its lock, and its temporary file.",
    ".operator-question.json",
    ".operator-question.lock",
    ".operator-question.json.*.tmp",
)

#: Exact 12-line tracked stub written to both `.agents/skills/adlc/SKILL.md`
#: and `.claude/skills/adlc/SKILL.md`.
SKILL_STUB = """---
name: adlc
description: Run a requested ADLC feature stage (specification, spec-review, plan, plan-review, plan-security-review, implement, code-review, code-security-review, accept, resolve, close), continue a workspace with its next stage, or report status. Use for /adlc, named stages, or lifecycle work requests; exclude ordinary engineering without a lifecycle request.
---

# ADLC — Agent-Driven Development Lifecycle

Run `./adlc sync` if `.adlc/local/share/adlc/SKILL.md` is not materialized yet.
Read `.adlc/local/share/adlc/SKILL.md` for the full lifecycle workflow, rules, and stage index.
Read stage guides under `.adlc/local/share/adlc/references/` and templates under `.adlc/local/share/adlc/templates/`.
Read `.adlc/local/share/adlc/references/writing.md` for ADLC operator conversation and durable writing rules.
Invoke every lifecycle action through `./adlc`.
"""

STARTER_CONFIG_YML = """# Project configuration for ADLC.
# Edit paths, checks, Linear settings, and optional workflows for this repository.
version: 1

paths:
  # decisions_dir: docs/decisions
  specifications: []

# linear:
#   team: ENG
#   project_id: ""  # empty: no project
#   areas: []
#   kinds: []
#   flaky_labels: []

checks:
  commands: []
  pytest: {}

pytest_direct_opt_ins:
  env_vars: []
  markers: []
  paths: []

operator_note:
  required_lines: []
"""

STARTER_TEST_MAP_YML = """# Project test-selection map for ADLC.
# Declare source trees, test trees, safe trees, reverse-map readers, and smoke suites.
version: 1

source_trees: []
test_trees: []
excluded_test_trees: []
always_full: []
reverse_map: {}
safe_trees: []
safe_root_files: []
smoke:
  application: []
source_audits:
  all: []
"""


def local_dir(root: Path) -> Path:
    return root / ".adlc" / "local"


def local_state_path(root: Path) -> Path:
    return local_dir(root) / "state.json"


def local_bin_path(root: Path) -> Path:
    return local_dir(root) / "bin" / "adlc"


def local_share_dir(root: Path) -> Path:
    return local_dir(root) / "share" / "adlc"


def pin_stamp_path(root: Path) -> Path:
    return local_dir(root) / "pin-stamp"


def _validate_destination(root: Path, path: Path) -> Path:
    """Keep installer writes within their owner and reject symlink traversal."""
    base = root.resolve(strict=True)
    try:
        relative = path.absolute().relative_to(root.absolute())
        destination = base / relative
        destination.resolve().relative_to(base)
    except (OSError, ValueError, RuntimeError):
        raise StateError(f"installer destination escapes its owner: {path}") from None
    current = base
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            raise StateError(f"installer destination is a symlink: {current}")
    return destination


def _json_settings(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("expected a JSON object")
        return value
    except (OSError, ValueError):
        raise StateError(f"invalid JSON settings: {path}") from None


def _orca_settings(root: Path) -> dict[str, Any]:
    path = root / "orca.yaml"
    try:
        value = workspace.parse_yaml(path.read_text()) if path.exists() else {}
        if not isinstance(value, dict):
            raise ValueError("expected a YAML map")
        scripts = value.get("scripts", {})
        if not isinstance(scripts, dict) or any(
            not isinstance(scripts.get(name, ""), str) for name in ("setup", "archive")
        ):
            raise ValueError("expected setup and archive script strings")
        return value
    except (OSError, ValueError, workspace.yaml.YAMLError):
        raise StateError(f"invalid Orca settings: {path}") from None


def _codex_settings_text(root: Path) -> str:
    path = root / ".codex" / "config.toml"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    try:
        parsed = tomllib.loads(text)
        if not isinstance(parsed.get("features", {}), dict):
            raise ValueError("features must be a table")
    except ValueError:
        raise StateError(f"invalid Codex settings: {path}") from None
    expected = {
        **parsed,
        "include_collaboration_mode_instructions": False,
        "features": {**parsed.get("features", {}), "default_mode_request_user_input": False},
    }
    # These two scalar edits retain comments and all unrelated TOML values.
    for section, key in (
        ("", "include_collaboration_mode_instructions"),
        ("features", "default_mode_request_user_input"),
    ):
        current = parsed.get(section, {}) if section else parsed
        if current.get(key) is False:
            continue
        lines = text.splitlines(keepends=True)
        active = ""
        found = False
        for index, line in enumerate(lines):
            if line.lstrip().startswith("["):
                active = line.split("#", 1)[0].strip()
                active = active[1:-1].strip() if active.endswith("]") else active
            pattern = (
                key
                if active == section
                else (f"{section}.{key}" if section and active == "" else "")
            )
            if pattern and re.match(rf"^\s*{re.escape(pattern)}\s*=", line):
                prefix = line.split("=", 1)[0]
                comment = " #" + line.split("#", 1)[1].rstrip() if "#" in line else ""
                lines[index] = f"{prefix}= false{comment}\n"
                found = True
                break
        if not found:
            current = parsed.get(section, {}) if section else parsed
            if key in current:
                raise StateError(
                    f"unsupported Codex key representation: {section}.{key}"
                )
            if section and section not in parsed:
                text = text.rstrip() + f"\n\n[{section}]\n{key} = false\n"
                parsed = tomllib.loads(text)
                continue
            # An inline or quoted table needs a deliberate edit by the setup agent.
            if section and not any(line.split("#", 1)[0].strip() == f"[{section}]" for line in lines):
                raise StateError(f"unsupported Codex table representation: {section}")
            insert = (
                next(
                    (
                        i + 1
                        for i, line in enumerate(lines)
                        if line.split("#", 1)[0].strip() == f"[{section}]"
                    ),
                    0,
                )
                if section
                else 0
            )
            lines.insert(insert, f"{key} = false\n")
        text = "".join(lines)
        parsed = tomllib.loads(text)
    if parsed != expected:
        raise StateError(f"unsupported Codex settings representation: {path}")
    return text


#: Files that releases up to 0.2.55 installed. A later release deletes each one
#: that is still there.
RETIRED_FILES: tuple[str, ...] = (
    ".claude/adlc-coordinator.settings.json",
    ".claude/agents/adlc-coordinator.md",
    ".codex/adlc-coordinator.hooks.json",
)


def _validate_install_targets(root: Path) -> None:
    """Preflight every managed destination before an installer starts writing."""
    for name in (
        "orca.yaml",
        ".gitignore",
        "adlc",
        ".adlc",
        ".adlc-cache",
        ".adlc/bootstrap.py",
        ".adlc/lock",
        ".adlc/config.yml",
        ".adlc/test-map.yml",
        ".adlc/local/state.json",
        ".adlc/local/bin/adlc",
        ".adlc/local/pin-stamp",
        ".adlc/local/share/adlc",
        ".claude/settings.json",
        ".claude/settings.local.json",
        ".claude/skills/adlc/SKILL.md",
        ".agents/skills/adlc/SKILL.md",
        ".codex/config.toml",
        ".codex/rules/adlc.rules",
        ".codex/adlc-worker.hooks.json",
        *RETIRED_FILES,
    ):
        _validate_destination(root, root / name)
    if not (root / ".venv").is_symlink():
        for path in (root / ".venv" / "lib").glob("python*/site-packages"):
            _validate_destination(root, path / "_adlc_pytest_plugin.pth")
    for name in (
        ".adlc/local/state.json",
        ".claude/settings.json",
        ".claude/settings.local.json",
        ".codex/adlc-worker.hooks.json",
    ):
        _json_settings(root / name)
    for name in (".adlc/config.yml", ".adlc/test-map.yml"):
        path = root / name
        if path.exists():
            try:
                parsed = workspace.parse_yaml(path.read_text())
                if not isinstance(parsed, dict) and not (
                    name == ".adlc/test-map.yml" and parsed is None
                ):
                    raise ValueError("expected a YAML map")
            except (OSError, ValueError, workspace.yaml.YAMLError):
                raise StateError(f"invalid YAML settings: {path}") from None
    _orca_settings(root)
    _codex_settings_text(root)


def merge_repository_settings(root: Path) -> None:
    """Append managed actions after project prerequisites and preserve settings."""
    import yaml

    _validate_install_targets(root)
    settings = _orca_settings(root)
    changed = settings.get("setupAgentStartupPolicy") != "wait-for-setup"
    scripts = settings.setdefault("scripts", {})
    for name in ("setup", "archive"):
        action = f'"$ORCA_WORKTREE_PATH/adlc" worktree {name}'
        existing = scripts.get(name, "")
        if not any(line.strip() == action for line in existing.splitlines()):
            changed = True
            scripts[name] = (
                existing.rstrip() + ("\n" if existing else "") + action + "\n"
            )
    settings["setupAgentStartupPolicy"] = "wait-for-setup"
    if changed:
        class ScriptDumper(yaml.SafeDumper):
            pass

        def represent_string(dumper: Any, value: str) -> Any:
            return dumper.represent_scalar(
                "tag:yaml.org,2002:str", value, style="|" if "\n" in value else None
            )

        ScriptDumper.add_representer(str, represent_string)
        _atomic_write_text(
            root / "orca.yaml", yaml.dump(settings, Dumper=ScriptDumper, sort_keys=False)
        )
    codex_path = root / ".codex" / "config.toml"
    rendered = _codex_settings_text(root)
    if not codex_path.exists() or codex_path.read_text() != rendered:
        _atomic_write_text(codex_path, rendered)


_CODEX_RULE_BUNDLE = (
    'prefix_rule(pattern=["./adlc"], decision="allow")\n'
    'prefix_rule(pattern=["./adlc", "heavy-run"], decision="prompt")\n'
    'prefix_rule(pattern=["./adlc", "--use-lock-pin", "heavy-run"], decision="prompt")\n'
)

# These restrictions add no permission to the grant covered by the consent digest.
_SPEND_RUN_PROMPTS = (
    'prefix_rule(pattern=["./adlc", "spend", "run"], decision="prompt")\n'
    'prefix_rule(pattern=["./adlc", "--use-lock-pin", "spend", "run"], decision="prompt")\n'
)


def _codex_rule_decision_path(root: Path) -> tuple[Path, Path]:
    """Keep the answer in Codex's protected user directory, shared by worktrees."""
    try:
        if not (root / ".git").exists():
            raise ValueError("no Git metadata")
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in workspace._GIT_COMMON_DIR_ENV_STRIP
        }
        common = git_common_dir(root, env).resolve(strict=True)
        owner = Path.home().resolve(strict=True)
        repository_key = _sha256_bytes(str(common).encode())
        destination = owner / ".codex" / "adlc" / "consent" / f"{repository_key}.json"
        _validate_destination(owner, destination)
        return owner, destination
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, StateError):
        raise StateError(
            "optional Codex rule unavailable: consent storage is not protected"
        ) from None


def read_codex_rule_decision(root: Path) -> dict[str, str]:
    """Return only an eligible owner answer for the installer-owned rule digest."""
    _, path = _codex_rule_decision_path(root)
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if (
        not isinstance(value, dict)
        or value.get("decision") not in ("accepted", "declined")
        or value.get("digest") != _sha256_bytes(_CODEX_RULE_BUNDLE.encode())
        or not isinstance(value.get("answer_reference"), str)
        or not value["answer_reference"].strip()
    ):
        return {}
    return {key: value[key] for key in ("decision", "digest", "answer_reference")}


def record_codex_rule_decision(
    root: Path, decision: str, *, answer_reference: str
) -> None:
    """Persist a substantive owner answer; the caller supplies its session/time reference."""
    _, path = _codex_rule_decision_path(root)
    if decision not in {"accepted", "declined"} or not answer_reference.strip():
        raise StateError("a substantive owner answer and its reference are required")
    _atomic_write_text(
        path,
        json.dumps(
            {
                "decision": decision,
                "digest": _sha256_bytes(_CODEX_RULE_BUNDLE.encode()),
                "answer_reference": answer_reference,
            },
            sort_keys=True,
        )
        + "\n",
        mode=0o600,
    )


def _codex_rule_file(root: Path) -> tuple[Path, str | None]:
    path = _validate_destination(root, root / ".codex" / "rules" / "adlc.rules")
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise StateError("the optional Codex rule must be a regular file")
        return path, path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return path, None
    except (OSError, UnicodeError):
        raise StateError("cannot read the optional Codex rule", "check .codex/rules/adlc.rules") from None


def require_spend_run_prompts(root: Path, *, repair: bool = False) -> None:
    """An older ADLC allow rule would also allow the arbitrary command."""
    path, existing = _codex_rule_file(root)
    if existing is None or existing.startswith(_SPEND_RUN_PROMPTS):
        return
    if not repair:
        raise StateError(
            "the optional Codex rule lacks the spend run prompts at its start",
            "follow the prompt repair in references/setup.md and restart Codex",
        )
    _atomic_write_text(path, _SPEND_RUN_PROMPTS + existing)


def install_consented_codex_rule(root: Path) -> bool:
    """Install the grant and its prompt restrictions in one write after consent."""
    decision = read_codex_rule_decision(root)
    if decision.get("decision") != "accepted":
        return False
    path, existing = _codex_rule_file(root)
    existing = existing or ""
    if not existing.startswith(_SPEND_RUN_PROMPTS):
        existing = _SPEND_RUN_PROMPTS + existing
    present = {line.strip() for line in existing.splitlines()}
    missing = [line for line in _CODEX_RULE_BUNDLE.splitlines() if line not in present]
    if missing:
        existing = existing.rstrip() + "\n" + "\n".join(missing) + "\n"
    _atomic_write_text(path, existing)
    return True


def _atomic_write_text(path: Path, content: str, *, mode: int | None = None) -> None:
    _atomic_write_bytes(path, content.encode("utf-8"), mode=mode)


def _atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode: int | None = None
    if path.is_file() and not path.is_symlink():
        existing_mode = stat.S_IMODE(path.stat().st_mode)
        try:
            if path.read_bytes() == data and (mode is None or existing_mode == mode):
                return
        except OSError:
            pass
    effective_mode = mode if mode is not None else existing_mode
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.tmp-", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if effective_mode is not None:
            tmp_path.chmod(effective_mode)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def read_local_state(root: Path) -> dict[str, Any]:
    """Read `.adlc/local/state.json`, returning only allowed closed metadata fields."""
    path = local_state_path(root)
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {key: parsed[key] for key in STATE_FIELDS if key in parsed}


def write_local_state(root: Path, data: dict[str, Any]) -> dict[str, Any]:
    """Atomically persist closed metadata fields into `.adlc/local/state.json`."""
    _validate_destination(root, local_state_path(root))
    _json_settings(local_state_path(root))
    filtered: dict[str, Any] = {}
    for key in STATE_FIELDS:
        value = data.get(key)
        if value is not None and value != "":
            filtered[key] = value
    _atomic_write_text(
        local_state_path(root),
        json.dumps(filtered, indent=2, sort_keys=True) + "\n",
    )
    return filtered


def update_local_state(root: Path, **updates: Any) -> dict[str, Any]:
    """Merge `updates` into `.adlc/local/state.json`; `None` or `""` clears a key."""
    current = read_local_state(root)
    for key, value in updates.items():
        if key not in STATE_FIELDS:
            raise ValueError(f"unsupported local state field: {key!r}")
        if value is None or value == "":
            current.pop(key, None)
        else:
            current[key] = value
    return write_local_state(root, current)


def load_bootstrap_module(root: Path) -> Any:
    """Load the checkout's `.adlc/bootstrap.py` module directly."""
    bootstrap_path = root / ".adlc" / "bootstrap.py"
    if not bootstrap_path.is_file():
        raise StateError(
            f"missing bootstrap script: {bootstrap_path}",
            "run `adlc init` to initialize `.adlc/bootstrap.py`",
        )
    spec = importlib.util.spec_from_file_location("_adlc_bootstrap", bootstrap_path)
    if spec is None or spec.loader is None:
        raise StateError(
            f"cannot load bootstrap script: {bootstrap_path}",
            "restore `.adlc/bootstrap.py`",
        )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_bootstrap_bytes(bootstrap_bytes: bytes, directory: Path) -> Any:
    """Load a bootstrap module from `bootstrap_bytes` written into `directory`."""
    path = directory / "bootstrap.py"
    path.write_bytes(bootstrap_bytes)
    spec = importlib.util.spec_from_file_location("_adlc_target_bootstrap", path)
    if spec is None or spec.loader is None:
        raise StateError("cannot load the bundled bootstrap module")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


#: The ADLC wheel that a release requirements file pins, as `/adlc-<version>-py3-none-any.whl`.
_RELEASE_WHEEL_RE = re.compile(r"/adlc-([^/\s-]+)-py3-none-any\.whl")


def release_version_from_requirements(text: str) -> str:
    """Return the ADLC version that a release requirements file pins."""
    versions = set(_RELEASE_WHEEL_RE.findall(text))
    if len(versions) != 1:
        raise StateError(
            f"the requirements file names {len(versions)} ADLC wheel versions; expected one",
            "pass the requirements file of one ADLC release",
        )
    return versions.pop()


def _release_version(
    bootstrap_bytes: bytes, requirements_url: str, requirements_sha256: str
) -> str:
    """Download and verify the release requirements, and read the ADLC version from them."""
    with tempfile.TemporaryDirectory(prefix="adlc-release-version-") as tmp_dir:
        boot_mod = _load_bootstrap_bytes(bootstrap_bytes, Path(tmp_dir))
        try:
            data = boot_mod._download_release_requirements(
                requirements_url, requirements_sha256
            )
        except boot_mod.BootstrapError as error:
            raise StateError(
                str(error), "check the requirements URL and its SHA-256, then retry"
            ) from None
    return release_version_from_requirements(data.decode("utf-8"))


#: The public repository whose GitHub Releases publish ADLC.
RELEASE_REPOSITORY = "https://github.com/PowerInside-Lab/adlc"


def _release_requirements_url(version: str) -> str:
    return (
        f"{RELEASE_REPOSITORY}/releases/download/"
        f"v{version}/adlc-{version}-requirements.txt"
    )


def _fetch(url: str, *, head: bool = False) -> tuple[str, bytes]:
    """The final URL after redirects and the body of an HTTPS `url`."""
    request = urllib.request.Request(url, method="HEAD" if head else "GET")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            return response.geturl(), b"" if head else response.read()
    except (OSError, urllib.error.URLError) as error:
        raise StateError(
            f"cannot read {url}: {error}",
            "check the network and the version, or pass --requirements-url and "
            "--requirements-sha256 of the release",
        ) from None


def _latest_release_version() -> str:
    """The version of the latest release: GitHub redirects `releases/latest`
    to the page of its tag."""
    final, _ = _fetch(f"{RELEASE_REPOSITORY}/releases/latest", head=True)
    tag = final.rstrip("/").rsplit("/", 1)[-1]
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise StateError(
            f"cannot find the latest ADLC release at {final}",
            "pass --version <version> of the release",
        )
    return tag[1:]


def _published_sha256(requirements_url: str) -> str:
    """The digest that the release's `SHA256SUMS` states for its requirements
    file. The lock records it, so every later install takes the same bytes."""
    directory, _, name = requirements_url.rpartition("/")
    _, sums = _fetch(f"{directory}/SHA256SUMS")
    for line in sums.decode("utf-8", "replace").splitlines():
        digest, _, file_name = line.partition("  ")
        if file_name.strip() == name and re.fullmatch(r"[0-9a-f]{64}", digest):
            return digest
    raise StateError(
        f"the SHA256SUMS of the release names no digest for {name}",
        "pass --requirements-url and --requirements-sha256 of the release",
    )


def resolve_release(
    version: str, requirements_url: str, requirements_sha256: str
) -> tuple[str, str]:
    """The requirements URL and digest to pin: the explicit pair, else the
    release `version` (the latest when empty) with its published digest."""
    if requirements_url or requirements_sha256:
        if version:
            raise StateError(
                "--version cannot be combined with --requirements-url or --requirements-sha256",
                "pass either --version or the requirements URL and its digest",
            )
        if not (requirements_url and requirements_sha256):
            raise StateError(
                "--requirements-url and --requirements-sha256 go together",
                "pass both, or pass --version instead",
            )
        return requirements_url, requirements_sha256
    url = _release_requirements_url(version or _latest_release_version())
    return url, _published_sha256(url)


def _source_version(root: Path, subpath: str) -> str:
    """Read `[project].version` from the source package at `subpath`."""
    path = root / subpath / "pyproject.toml"
    try:
        version = tomllib.loads(path.read_text(encoding="utf-8"))["project"]["version"]
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
        version = None
    if not isinstance(version, str) or not version:
        raise StateError(
            f"cannot read `[project].version` from {path}",
            "pass the `--subpath` of the ADLC source package",
        )
    return version


def _wrapper_bytes() -> tuple[bytes, bytes]:
    adlc_bytes = resources.read_text("wrappers/adlc").encode("utf-8")
    bootstrap_bytes = resources.read_text("wrappers/bootstrap.py").encode("utf-8")
    return adlc_bytes, bootstrap_bytes


def _write_skill_stubs(root: Path) -> None:
    for skill_dir in (
        root / ".agents" / "skills" / "adlc",
        root / ".claude" / "skills" / "adlc",
    ):
        _validate_destination(root, skill_dir / "SKILL.md")
        skill_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(skill_dir / "SKILL.md", SKILL_STUB)


def update_gitignore(root: Path) -> None:
    """Idempotently manage the `# BEGIN ADLC` ... `# END ADLC` block in `.gitignore`."""
    path = root / ".gitignore"
    features = workspace.features_dir(root).as_posix()
    literal = re.sub(r"([*?\[\]\\])", r"\\\1", features)
    entries = (line.replace("{features_dir}", literal) for line in MANAGED_GITIGNORE_ENTRIES)
    block = "\n".join((GITIGNORE_BEGIN, *entries, GITIGNORE_END))
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    lines = existing.splitlines()
    if GITIGNORE_BEGIN in lines and GITIGNORE_END in lines:
        start = lines.index(GITIGNORE_BEGIN)
        end = lines.index(GITIGNORE_END, start)
        updated_lines = [*lines[:start], *block.splitlines(), *lines[end + 1 :]]
        updated = "\n".join(updated_lines) + "\n"
    else:
        sep = "\n\n" if existing and not existing.endswith("\n\n") else ""
        if existing and not existing.endswith("\n"):
            sep = "\n\n"
        elif existing.endswith("\n") and not existing.endswith("\n\n"):
            sep = "\n"
        updated = existing + sep + block + "\n"
    if updated != existing:
        _atomic_write_text(path, updated)


def _claude_hook_command(args: str) -> str:
    launcher = '"$CLAUDE_PROJECT_DIR/.adlc/local/bin/adlc"'
    return f"if [ -x {launcher} ]; then exec {launcher} {args}; fi"


def _default_claude_hooks() -> dict[str, Any]:
    return {
        "UserPromptSubmit": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": _claude_hook_command(
                            "hook operator-answer --tool claude-code"
                        ),
                    }
                ]
            }
        ],
        "PreToolUse": [
            {
                "matcher": "Edit|Write|MultiEdit",
                "hooks": [
                    {
                        "type": "command",
                        "command": _claude_hook_command("hook pre-tool-use"),
                        "timeout": 10,
                    }
                ],
            },
            {
                "matcher": "AskUserQuestion",
                "hooks": [
                    {
                        "type": "command",
                        "command": _claude_hook_command("hook operator-question"),
                        "timeout": 15,
                    }
                ],
            },
        ],
        "PostToolUse": [
            {
                "matcher": "AskUserQuestion",
                "hooks": [
                    {
                        "type": "command",
                        "command": _claude_hook_command(
                            "hook operator-answer --tool claude-code"
                        ),
                        "timeout": 15,
                    }
                ],
            },
        ],
        "Stop": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": _claude_hook_command("hook stop"),
                        "timeout": 120,
                    }
                ]
            }
        ],
    }


def _default_codex_worker_hooks() -> dict[str, Any]:
    panel = {
        "matcher": "^(message_user)?request_user_input_async$",
        "hooks": [
            {
                "type": "command",
                "command": "./adlc hook operator-question --tool codex",
                "timeout": 60,
            }
        ],
    }
    return {
        "hooks": {
            "PreToolUse": [panel],
            "PostToolUse": [panel],
            "UserPromptSubmit": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "./adlc hook operator-answer --tool codex",
                            "timeout": 60,
                        }
                    ]
                }
            ],
            "Stop": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "./adlc hook operator-turn-end --tool codex",
                            "timeout": 120,
                        },
                    ]
                }
            ],
        }
    }


#: An ADLC hook command: the launcher, quoted or not, followed by `hook`.
_ADLC_HOOK_COMMAND = re.compile(r"""(?:^|[\s/])adlc["']?\s+hook\s""")


def _is_adlc_hook_handler(item: Any) -> bool:
    return (
        isinstance(item, dict)
        and isinstance(item.get("command"), str)
        and _ADLC_HOOK_COMMAND.search(item["command"]) is not None
    )


def _strip_adlc_hooks_from_group(group: Any) -> Any | None:
    if not isinstance(group, dict):
        return group
    hooks = group.get("hooks")
    if not isinstance(hooks, list):
        return group
    remaining = [item for item in hooks if not _is_adlc_hook_handler(item)]
    if len(remaining) == len(hooks):
        return group
    if not remaining:
        return None
    return {**group, "hooks": remaining}


def merge_claude_settings(root: Path) -> None:
    """Merge ADLC hooks into `.claude/settings.json` preserving existing project settings."""
    path = root / ".claude" / "settings.json"
    _validate_destination(root, path)
    existing = _json_settings(path)
    hooks = existing.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
    managed = _default_claude_hooks()
    merged: dict[str, Any] = {}
    # Every event, because an older release also registered hooks in events
    # that this release does not use.
    for event in dict.fromkeys((*hooks, *managed)):
        current = hooks.get(event)
        if isinstance(current, list):
            kept = [
                group
                for item in current
                if (group := _strip_adlc_hooks_from_group(item)) is not None
            ]
            # An event that only ADLC used leaves with its last hook.
            if not (kept or event in managed or not current):
                continue
        else:
            kept = [] if event in managed else current
        merged[event] = [*kept, *managed[event]] if event in managed else kept
    updated = {**existing, "hooks": merged}
    if updated != existing:
        _atomic_write_text(path, json.dumps(updated, indent=2) + "\n")


def _write_hook_files(root: Path) -> None:
    _validate_install_targets(root)
    merge_claude_settings(root)
    path = root / ".codex" / "adlc-worker.hooks.json"
    if _json_settings(path) != _default_codex_worker_hooks():
        _atomic_write_text(
            path, json.dumps(_default_codex_worker_hooks(), indent=2) + "\n"
        )


def _compute_self_tree(root: Path, subpath: str) -> str:
    """Compute the Git tree OID of `subpath` from the index/HEAD (`git write-tree --prefix=`)."""
    result = subprocess.run(
        ["git", "rev-parse", "--verify", f"HEAD:{subpath}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    # Check if the index has staged changes inside subpath via write-tree --prefix.
    wt = subprocess.run(
        ["git", "write-tree", f"--prefix={subpath.rstrip('/')}/"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if wt.returncode == 0 and len(wt.stdout.strip()) == 40:
        return wt.stdout.strip()
    if result.returncode == 0 and len(result.stdout.strip()) == 40:
        return result.stdout.strip()
    raise StateError(
        f"cannot compute Git tree OID for {subpath!r}: {(wt.stderr or result.stderr).strip()}",
        f"ensure {subpath} is committed or staged in Git before running `--self`",
    )


def format_lock_content(
    *,
    mode: str,
    version: str,
    adlc_sha256: str,
    bootstrap_sha256: str,
    source: str = "",
    tree: str = "",
    requirements_url: str = "",
    requirements_sha256: str = "",
) -> str:
    if mode == "source":
        lines = [
            f"source={source}",
            f"tree={tree}",
            f"version={version}",
            f"adlc_sha256={adlc_sha256}",
            f"bootstrap_sha256={bootstrap_sha256}",
        ]
    else:
        lines = [
            f"version={version}",
            f"requirements_url={requirements_url}",
            f"requirements_sha256={requirements_sha256}",
            f"adlc_sha256={adlc_sha256}",
            f"bootstrap_sha256={bootstrap_sha256}",
        ]
    return "\n".join(lines) + "\n"


def _write_local_bin(root: Path, env_python: Path) -> None:
    quoted_python = shlex.quote(str(env_python))
    script = (
        "#!/bin/sh\n"
        "set -eu\n"
        'self_dir=$(cd "$(dirname "$0")" && pwd)\n'
        'root=$(cd "$self_dir/../../.." && pwd)\n'
        'export ADLC_CHECKOUT_ROOT="$root"\n'
        f'exec {quoted_python} -E -m adlc "$@"\n'
    )
    _atomic_write_text(local_bin_path(root), script, mode=0o755)


#: The hold of a Lead that has not exited. The verified Lead can switch its own
#: runtime between commands, so this reason does not hold its own request.
LEAD_HOLD = "Lead writer or child remains active or unresolved"


def lease_hold_reasons(root: Path, *, slug: str = "") -> list[str]:
    """Keep the runtime for work in progress. Question history does not
    identify a writer and stays in the checkout across release switches."""
    from adlc import driver_state

    local_state = read_local_state(root)
    feature_slug = slug or str(local_state.get("slug") or "")
    if not feature_slug:
        branch = (
            workspace._git(root, "symbolic-ref", "--quiet", "--short", "HEAD") or ""
        )
        if branch:
            feature_slug = workspace.slug_for_branch(root, branch)
    if not feature_slug:
        return []

    reasons: list[str] = []
    feature_dir = workspace.workspace_dir(root, feature_slug)
    driver_path = feature_dir / driver_state.STATE_FILE
    try:
        driver_state.DriverState.load(driver_path, feature_slug, str(root.resolve()))
    except Exception:
        reasons.append("unreadable driver record")

    state_file = feature_dir / workspace.STATE_FILE
    if state_file.is_file():
        try:
            from adlc import lifecycle
            from adlc import state as adlc_state

            ws = adlc_state.load(root, feature_slug)
            from adlc import lead

            if (
                lead.enabled(ws.state) or lead.has_control(ws)
            ) and lead.release_state(ws) != "exited":
                reasons.append(LEAD_HOLD)
            if lifecycle.open_run(ws.state):
                reasons.append("open stage run")
        except Exception:
            # Fail closed: an existing but unreadable stage record keeps the hold.
            reasons.append("unreadable stage record")

    return reasons


def is_lease_held(root: Path, *, slug: str = "") -> bool:
    """Whether an assignment lease currently pins `.adlc/local/bin/adlc` to `active_pin`."""
    local_state = read_local_state(root)
    if not local_state.get("active_pin"):
        return False
    return bool(lease_hold_reasons(root, slug=slug))


def _current_materialized_pin(root: Path) -> str:
    """Identify the pin name currently materialized in `.adlc/local/bin/adlc`, if any."""
    return _launcher_pin(local_bin_path(root))


def _launcher_pin(bin_file: Path) -> str:
    """The cached Python environment a standard ADLC launcher selects, if known."""
    if bin_file.is_file():
        try:
            text = bin_file.read_text(encoding="utf-8", errors="replace")
            for token in shlex.split(text):
                if "/adlc/envs/" in token and token.endswith("/bin/python"):
                    return Path(token).parent.parent.name
        except (OSError, ValueError):
            pass
    return ""


def _write_venv_pth(root: Path, plugin_dir: Path) -> list[Path]:
    """Attach local environments without modifying a linked shared environment."""
    if (root / ".venv").is_symlink():
        return []
    venv_lib = _validate_destination(root, root / ".venv" / "lib")
    if not venv_lib.is_dir():
        return []
    resolved_dir = plugin_dir.resolve()
    boot_file = resolved_dir / "_adlc_pth_boot.py"
    content = (
        f"{resolved_dir}\n"
        f"import os; os.path.isfile({str(boot_file)!r}) and __import__('_adlc_pth_boot').configure()\n"
    )
    written: list[Path] = []
    for site_packages in sorted(venv_lib.glob("python*/site-packages")):
        if not site_packages.is_dir():
            continue
        pth_path = site_packages / "_adlc_pytest_plugin.pth"
        _validate_destination(root, pth_path)
        _atomic_write_text(pth_path, content)
        written.append(pth_path)
    return written


def _merge_claude_local_settings(root: Path, plugin_dir: Path) -> Path:
    """Merge plugin attachment env keys into `.claude/settings.local.json`."""
    settings_path = root / ".claude" / "settings.local.json"
    _validate_destination(root, settings_path)
    data: dict[str, Any] = {}
    if settings_path.is_file():
        try:
            parsed = json.loads(settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise StateError(
                f"cannot parse {settings_path}: {error}",
                "fix or remove .claude/settings.local.json and rerun `./adlc sync`",
            ) from None
        if not isinstance(parsed, dict):
            raise StateError(
                f"expected JSON object in {settings_path}",
                "fix or remove .claude/settings.local.json and rerun `./adlc sync`",
            )
        data = dict(parsed)
    env = dict(data["env"]) if isinstance(data.get("env"), dict) else {}

    existing_plugins = [
        part.strip()
        for part in str(env.get("PYTEST_PLUGINS") or "").split(",")
        if part.strip()
    ]
    if "adlc_pytest_plugin" not in existing_plugins:
        existing_plugins.append("adlc_pytest_plugin")
    env["PYTEST_PLUGINS"] = ",".join(existing_plugins)

    resolved_dir = str(plugin_dir.resolve())
    existing_pythonpath = [
        part for part in str(env.get("PYTHONPATH") or "").split(os.pathsep) if part
    ]
    if resolved_dir not in existing_pythonpath:
        existing_pythonpath.insert(0, resolved_dir)
    env["PYTHONPATH"] = os.pathsep.join(existing_pythonpath)

    data["env"] = env
    _atomic_write_text(
        settings_path,
        json.dumps(data, indent=2, sort_keys=True) + "\n",
    )
    return settings_path


def _materialize_self_share(root: Path) -> None:
    """Materialize `.adlc/local/share/adlc/`, `.venv` `_adlc_pytest_plugin.pth`,
    and `.claude/settings.local.json` from this Python process's own bundled
    `adlc.resources`, and bring the managed project files to this release.

    An upgrade runs in the older release, which writes its own managed files
    first; only this step, in the new release, can replace them."""
    _write_hook_files(root)
    update_gitignore(root)
    for name in RETIRED_FILES:
        # Validated above: no part of the path is a symbolic link.
        path = root / name
        if path.is_file():
            path.unlink()
    resources.materialize_share(local_share_dir(root), checkout_root=root)
    plugin_dir = local_share_dir(root) / "pytest_plugin"
    if (plugin_dir / "adlc_pytest_plugin.py").is_file():
        _write_venv_pth(root, plugin_dir)
        _merge_claude_local_settings(root, plugin_dir)


def _same_python_environment(env_dir: Path) -> bool:
    """Compare virtual-environment prefixes without collapsing base-Python symlinks.

    Two uv environments normally symlink `bin/python` to the same base CPython
    binary while containing distinct installed `adlc` packages; collapsing
    symlinks via `env_python.resolve()` falsely treats Pin B as Pin A.
    """
    return env_dir.resolve() == Path(sys.prefix).resolve()


def materialize_for_env(
    root: Path, env_dir: Path, lock_bytes: bytes | None = None
) -> None:
    """Atomically materialize `.adlc/local/share/adlc/`, `.adlc/local/bin/adlc`, and
    `pin-stamp` for `env_dir` from `env_dir`'s own installed package.

    Resources are materialized BEFORE updating `.adlc/local/bin/adlc` and
    `pin-stamp`, and any target materialization error fails closed without
    falling back to the writer process's resources so executable and share
    never mix pins.
    """
    _validate_install_targets(root)
    env_python = env_dir / "bin" / "python"
    if not (env_python.is_file() and os.access(env_python, os.X_OK)):
        raise StateError(
            f"target ADLC environment Python is missing or not executable: {env_python}",
            "run `./adlc install` to rebuild the pinned environment",
        )
    if _same_python_environment(env_dir):
        _materialize_self_share(root)
    else:
        delegate_script = (
            "import importlib.resources, importlib.util, os, shutil, sys, tempfile\n"
            "from pathlib import Path\n"
            "root = Path(sys.argv[1])\n"
            "if importlib.util.find_spec('adlc.install') is not None:\n"
            "    from adlc import install\n"
            "    install._materialize_self_share(root)\n"
            "elif importlib.util.find_spec('adlc.resources') is not None:\n"
            "    share_dir = root / '.adlc' / 'local' / 'share' / 'adlc'\n"
            "    share_dir.parent.mkdir(parents=True, exist_ok=True)\n"
            "    staging = Path(tempfile.mkdtemp(prefix='.share-staging-', dir=share_dir.parent))\n"
            "    try:\n"
            "        def _copy(node, dst):\n"
            "            dst.mkdir(parents=True, exist_ok=True)\n"
            "            for child in node.iterdir():\n"
            "                if child.name == '__pycache__' or child.name.endswith('.pyc'):\n"
            "                    continue\n"
            "                target = dst / child.name\n"
            "                if child.is_dir():\n"
            "                    _copy(child, target)\n"
            "                else:\n"
            "                    target.write_bytes(child.read_bytes())\n"
            "        _copy(importlib.resources.files('adlc.resources'), staging)\n"
            "        backup = share_dir.parent / f'.share-old-{os.getpid()}'\n"
            "        if backup.exists():\n"
            "            shutil.rmtree(backup, ignore_errors=True)\n"
            "        if share_dir.exists():\n"
            "            os.replace(share_dir, backup)\n"
            "        os.replace(staging, share_dir)\n"
            "        if backup.exists():\n"
            "            shutil.rmtree(backup, ignore_errors=True)\n"
            "    except BaseException:\n"
            "        shutil.rmtree(staging, ignore_errors=True)\n"
            "        raise\n"
            "else:\n"
            "    raise SystemExit('target environment lacks adlc.install and adlc.resources')\n"
        )
        result = subprocess.run(
            [str(env_python), "-E", "-c", delegate_script, str(root.resolve())],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise StateError(
                f"failed to materialize ADLC resources from {env_dir} (exit {result.returncode}): {detail}",
                "repair the target pin package and rerun `./adlc sync`",
            )
    _write_local_bin(root, env_python)
    if lock_bytes is not None:
        _atomic_write_text(pin_stamp_path(root), _sha256_bytes(lock_bytes) + "\n")


def _resolve_pin_env_dir(root: Path, pin_name: str) -> Path | None:
    if not pin_name:
        return None
    bootstrap = load_bootstrap_module(root)
    candidate = Path(bootstrap.envs_dir()) / pin_name
    if (candidate / "bin" / "python").is_file() and (
        candidate / ".adlc-ready"
    ).is_file():
        return candidate
    return None


def release_lease_if_idle(
    root: Path, *, slug: str = ""
) -> dict[str, Any]:
    """Release the assignment lease when the checkout is idle.

    Atomically switches `.adlc/local/bin/adlc` and `.adlc/local/share/adlc/` to
    `staged_pin` (or `.adlc/lock` after a single-assignment `ADLC_BIN` override)
    and clears `active_pin`, `staged_pin`, `adlc_bin`, `assigned_terminal`, and
    `assigned_tool`.
    """
    local_state = read_local_state(root)
    active_pin = str(local_state.get("active_pin") or "")
    staged_pin = str(local_state.get("staged_pin") or "")
    adlc_bin = str(local_state.get("adlc_bin") or "")
    if not (active_pin or staged_pin or adlc_bin):
        return {"released": False, "reasons": []}

    reasons = lease_hold_reasons(root, slug=slug)
    if reasons:
        if staged_pin:
            staged_env = _resolve_pin_env_dir(root, staged_pin)
            if staged_env is not None:
                result = activate_pin_if_idle(root, staged_env, slug=slug)
                if result["status"] == "synced":
                    return {"released": False, "activated": True, "pin": staged_pin}
                reasons = result["reasons"]
        return {"released": False, "reasons": reasons, "active_pin": active_pin}

    switched_pin = ""
    lock_file = root / ".adlc" / "lock"
    if staged_pin:
        staged_env = _resolve_pin_env_dir(root, staged_pin)
        if staged_env is None and lock_file.is_file():
            staged_env = install_pin(root)
        if staged_env is not None:
            result = activate_pin_if_idle(root, staged_env, slug=slug)
            if result["status"] == "staged":
                return {"released": False, "reasons": result["reasons"]}
            switched_pin = staged_env.name
    elif adlc_bin and lock_file.is_file():
        target_env = install_pin(root)
        result = activate_pin_if_idle(root, target_env, slug=slug)
        if result["status"] == "staged":
            return {"released": False, "reasons": result["reasons"]}
        switched_pin = target_env.name

    update_local_state(
        root,
        active_pin=None,
        staged_pin=None,
        adlc_bin=None,
        assigned_terminal=None,
        assigned_tool=None,
    )
    return {"released": True, "pin": switched_pin}


def _open_run_fields(ws: Any | None) -> tuple[str | None, str | None]:
    if ws is None or getattr(ws, "archived", False):
        return None, None
    from adlc import lifecycle

    run = lifecycle.open_run(ws.state)
    if not isinstance(run, dict):
        return None, None
    stage = str(run.get("stage") or "").strip() or None
    tool = str(run.get("tool") or "").strip() or None
    return stage, tool


def _mirrored_config_fields(root: Path) -> dict[str, Any]:
    from adlc import config

    cfg = config.load_config(root)
    test_map = config.load_test_map(root)
    return {
        "features_dir": cfg.paths.features_dir.as_posix(),
        "pytest_direct_opt_ins": cfg.pytest_direct_opt_ins.as_dict(),
        "source_trees": list(test_map.source_trees),
    }


def sync_open_run_state(root: Path, ws: Any | None = None) -> dict[str, Any]:
    """Mirror open-run metadata and cached plugin defaults into `.adlc/local/state.json`."""
    if not (root / ".adlc").is_dir():
        return {}
    local_state = read_local_state(root)
    updates: dict[str, Any] = _mirrored_config_fields(root)
    if ws is not None:
        current_slug = str(local_state.get("slug") or "")
        head_branch = (
            workspace._git(root, "symbolic-ref", "--quiet", "--short", "HEAD") or ""
        )
        branch = str(ws.state.get("branch") or "").strip() or head_branch
        if (
            not current_slug
            or current_slug == ws.slug
            or (branch and branch == head_branch)
        ):
            open_stage, open_tool = _open_run_fields(ws)
            updates["slug"] = ws.slug
            if branch:
                updates["branch"] = branch
            updates["open_stage"] = open_stage
            updates["open_tool"] = open_tool
        return update_local_state(root, **updates)

    branch = workspace._git(root, "symbolic-ref", "--quiet", "--short", "HEAD") or ""
    slug = workspace.slug_for_branch(root, branch) if branch else ""
    if not slug:
        slug = str(local_state.get("slug") or "")
    if branch:
        updates["branch"] = branch
    if slug:
        updates["slug"] = slug
        record_path = workspace.workspace_dir(root, slug) / workspace.STATE_FILE
        if record_path.is_file():
            from adlc import state

            try:
                loaded = state.load(root, slug)
            except Exception:
                loaded = None
            if loaded is not None:
                open_stage, open_tool = _open_run_fields(loaded)
                updates["open_stage"] = open_stage
                updates["open_tool"] = open_tool
    return update_local_state(root, **updates)


def _activation_hold(
    root: Path, *, slug: str = "", requested: bool = False
) -> tuple[list[str], bool]:
    """The hold reasons, and whether the current Lead writer requested the switch.

    `requested` is true only for `./adlc sync`: a switch inside another
    command would change the release in a sequence that the Lead did not end.
    """
    from adlc import state

    local = read_local_state(root)
    slug = slug or str(local.get("slug") or "")
    if not slug and local.get("active_pin"):
        # A busy command also records the current launcher pin.
        # Once the lock is free, that pin alone does not identify a worker.
        if local["active_pin"] != _current_materialized_pin(root) or any(
            key == "adlc_bin" or key.startswith(("assigned_", "open_"))
            for key in local
        ):
            return ["worker identity is unavailable"], False
    try:
        if not slug:
            branch = (
                workspace._git(root, "symbolic-ref", "--quiet", "--short", "HEAD") or ""
            )
            if branch:
                slug = workspace.slug_for_branch(root, branch)
        if not slug:
            return [], False
        path = workspace.workspace_dir(root, slug)
        record = state.load(root, slug) if (path / workspace.STATE_FILE).is_file() else None
        if requested and record is not None:
            own = _lead_writer_hold_reasons(root, slug, record)
            if own is not None:
                return own, True
        return lease_hold_reasons(root, slug=slug), False
    except Exception:
        return ["worker or open-run observations are unavailable"], False


def _pin_stamp_matches(root: Path, lock_bytes: bytes) -> bool:
    """Whether `.adlc/local/pin-stamp` matches `lock_bytes`."""
    stamp = pin_stamp_path(root)
    return (
        stamp.is_file()
        and stamp.read_text(encoding="utf-8").strip() == _sha256_bytes(lock_bytes)
    )


def _apply_activated_pin(
    root: Path,
    env_dir: Path,
    *,
    lock_bytes: bytes,
    previous: dict[str, Any],
    keep_opaque_override: bool = False,
) -> dict[str, Any]:
    """Materialize `env_dir` into `.adlc/local/` and update the lease pin fields."""
    override = str(previous.get("adlc_bin") or "")
    override_pin = _launcher_pin(Path(override)) if override else ""
    keep_override = override_pin == env_dir.name or (
        keep_opaque_override and bool(override) and not override_pin
    )
    materialize_for_env(root, env_dir, lock_bytes=lock_bytes)
    update_local_state(
        root,
        active_pin=env_dir.name if previous.get("active_pin") else None,
        staged_pin=None,
        adlc_bin=override if keep_override else None,
    )
    return {"status": "synced", "pin": env_dir.name, "env": str(env_dir)}


def activate_pin_if_idle(
    root: Path, env_dir: Path, *, slug: str = "", requested: bool = False
) -> dict[str, Any]:
    """Switch only the runtime; retain the open run, questions, and worker ownership.

    `requested` marks the explicit request of `./adlc sync`, which the current
    Lead writer can make during its own open feature.
    """
    from adlc import runtime

    with runtime.activation(root) as acquired:
        reasons, lead_writer = (
            _activation_hold(root, slug=slug, requested=requested)
            if acquired
            else (["another command is executing"], False)
        )
        previous = read_local_state(root)
        override = str(previous.get("adlc_bin") or "")
        override_pin = _launcher_pin(Path(override)) if override else ""
        # The Lead writer's own switch replaces the override of its own session:
        # no command ends that hold while the Lead lives.
        if (
            override
            and not override_pin
            and not lead_writer
            and lease_hold_reasons(root, slug=slug)
        ):
            reasons.append("the active assignment override cannot be identified")
        if reasons:
            update_local_state(root, staged_pin=env_dir.name,
                               active_pin=previous.get("active_pin") or _current_materialized_pin(root) or None)
            return {"status": "staged", "staged_pin": env_dir.name, "reasons": reasons}
        return _apply_activated_pin(
            root,
            env_dir,
            lock_bytes=(root / ".adlc/lock").read_bytes(),
            previous=previous,
        )


def lock_differs_from_local(root: Path) -> bool:
    """Whether `.adlc/lock` differs from `.adlc/local/pin-stamp` or `active_pin`."""
    lock_file = root / ".adlc" / "lock"
    if not lock_file.is_file():
        return False
    if not _pin_stamp_matches(root, lock_file.read_bytes()):
        return True
    local_state = read_local_state(root)
    if local_state.get("staged_pin"):
        return True
    active_pin = str(local_state.get("active_pin") or "")
    current_pin = _current_materialized_pin(root)
    return bool(active_pin and current_pin and active_pin != current_pin)


def _lead_writer_hold_reasons(
    root: Path, slug: str, ws: Any
) -> list[str] | None:
    """What holds a release switch that the current Lead writer requests itself.

    `None` when the caller is not the current Lead writer of `ws`. The writer's
    own live session, open stage run, and questions do not hold its switch.
    The writer runs `./adlc sync` between its own commands, and the
    runtime lock already excludes every other command. A child loaded the old
    release, so its result belongs to that release and it holds the switch.
    """
    from adlc import lead

    if not lead.is_current_writer(ws):
        return None
    # Each child is named below, in place of the reason that covers them all.
    exempt = {LEAD_HOLD, "open stage run"}
    return [
        f"child {request_id} runs or its exit is not proved"
        for request_id in lead.unsettled_children(ws)
    ] + [
        reason
        for reason in lease_hold_reasons(root, slug=slug)
        if reason not in exempt
    ]


def _candidate_merge_hold_reasons(
    root: Path, *, slug: str, previous: dict[str, Any]
) -> list[str]:
    """The current Lead can activate the candidate pin when nothing else needs
    the old runtime."""
    leased_slug = str(previous.get("slug") or "")
    if previous.get("active_pin") and leased_slug and slug and leased_slug != slug:
        return [f"checkout lease belongs to {leased_slug}"]
    feature_slug = slug or leased_slug
    if not feature_slug:
        return ["worker identity is unavailable"] if previous.get("active_pin") else []
    reasons = lease_hold_reasons(root, slug=feature_slug)
    if not reasons:
        return []
    try:
        from adlc import lead
        from adlc import state as adlc_state

        exempt = lead.delivery_self_hold(adlc_state.load(root, feature_slug))
    except Exception:
        exempt = False
    return [reason for reason in reasons if not exempt or reason != LEAD_HOLD]


def activate_merged_lock_pin(root: Path, *, slug: str = "") -> dict[str, Any]:
    """Synchronize `.adlc/local/` and `slug`'s `close` lease pin to a merged `.adlc/lock`.

    Called inside `./adlc merge` on a built merge candidate after merging the
    default branch advances `.adlc/lock` (or when retrying `merge` on that built
    candidate). Exempts only the hold of `slug`'s own Lead while refusing any
    open stage or foreign feature lease.
    """
    _validate_install_targets(root)
    lock_file = root / ".adlc" / "lock"
    if not lock_file.is_file() or not lock_differs_from_local(root):
        return {"status": "current", "pin": _current_materialized_pin(root)}

    lock_bytes = lock_file.read_bytes()
    env_dir = install_pin(root)
    from adlc import runtime

    with runtime.activation(root) as acquired:
        if not acquired:
            raise StateError(
                "cannot activate the merged ADLC release while another command runs in this checkout",
                "wait for the concurrent ADLC command to finish and run `./adlc merge` again",
            )
        previous = read_local_state(root)
        reasons = _candidate_merge_hold_reasons(root, slug=slug, previous=previous)
        if reasons:
            raise StateError(
                "cannot activate the merged ADLC release while another stage holds this checkout: "
                + "; ".join(reasons),
                "finish or settle the active stage before running `./adlc merge`",
            )
        result = _apply_activated_pin(
            root,
            env_dir,
            lock_bytes=lock_bytes,
            previous=previous,
            keep_opaque_override=True,
        )
    sync_open_run_state(root)
    return result


def acquire_lease(
    root: Path,
    *,
    slug: str = "",
    branch: str = "",
    assigned_terminal: str = "",
    assigned_tool: str = "",
    adlc_bin: str = "",
    open_stage: str = "",
    open_tool: str = "",
) -> dict[str, Any]:
    """Acquire or refresh the `.adlc/local/state.json` assignment lease.

    Releases any finished earlier lease first (applying any `staged_pin` or
    clearing an expired one-assignment `ADLC_BIN` override) before recording
    the new assignment's metadata and `active_pin`.
    """
    mirrored = _mirrored_config_fields(root)
    release_lease_if_idle(root, slug=slug)
    local_state = read_local_state(root)

    active_pin = str(local_state.get("active_pin") or "")
    if not active_pin:
        active_pin = _current_materialized_pin(root)
    if not active_pin and (root / ".adlc" / "lock").is_file():
        try:
            env_dir = install_pin(root)
            active_pin = env_dir.name
        except StateError:
            active_pin = ""

    resolved_branch = branch or (
        workspace._git(root, "symbolic-ref", "--quiet", "--short", "HEAD") or ""
    )
    resolved_slug = slug or str(local_state.get("slug") or "")
    if not resolved_slug and resolved_branch:
        resolved_slug = workspace.slug_for_branch(root, resolved_branch)

    resolved_terminal = (
        assigned_terminal or os.environ.get("ORCA_TERMINAL_HANDLE", "").strip()
    )
    resolved_bin = adlc_bin or os.environ.get("ADLC_BIN", "").strip()
    if resolved_bin:
        candidate = Path(resolved_bin)
        if not (candidate.is_file() and os.access(candidate, os.X_OK)):
            raise StateError(
                f"ADLC_BIN is not an executable regular file: {candidate}",
                "point ADLC_BIN at an executable launcher or unset ADLC_BIN",
            )

    updates: dict[str, Any] = dict(mirrored)
    if resolved_slug:
        updates["slug"] = resolved_slug
    if resolved_branch:
        updates["branch"] = resolved_branch
    if resolved_terminal:
        updates["assigned_terminal"] = resolved_terminal
    if assigned_tool:
        updates["assigned_tool"] = assigned_tool
    if active_pin:
        updates["active_pin"] = active_pin
    if resolved_bin:
        updates["adlc_bin"] = resolved_bin
    if open_stage:
        updates["open_stage"] = open_stage
    if open_tool:
        updates["open_tool"] = open_tool
    elif open_stage and assigned_tool:
        updates["open_tool"] = assigned_tool
    elif not open_stage and resolved_slug:
        record_path = (
            workspace.workspace_dir(root, resolved_slug) / workspace.STATE_FILE
        )
        if record_path.is_file():
            from adlc import state

            try:
                loaded = state.load(root, resolved_slug)
            except Exception:
                loaded = None
            if loaded is not None:
                loaded_stage, loaded_tool = _open_run_fields(loaded)
                updates["open_stage"] = loaded_stage
                updates["open_tool"] = loaded_tool
    return update_local_state(root, **updates)


def install_pin(root: Path, lock_path: Path | None = None) -> Path:
    """Build and verify the pinned environment described by `.adlc/lock`."""
    _validate_install_targets(root)
    bootstrap = load_bootstrap_module(root)
    target_lock = lock_path or (root / ".adlc" / "lock")
    try:
        lock = bootstrap.parse_lock(target_lock)
        return Path(bootstrap.ensure_env(root, lock, validate_checkout_wrappers=True))
    except bootstrap.BootstrapError as error:
        raise StateError(
            str(error), "repair `.adlc/lock` or the tracked wrappers and try again"
        ) from None


def _staged_next_action(root: Path, requested: bool) -> str:
    """What the caller of a staged synchronization does next."""
    try:
        from adlc import lead
        from adlc import state as adlc_state

        slug = str(read_local_state(root).get("slug") or "")
        if not slug:
            branch = (
                workspace._git(root, "symbolic-ref", "--quiet", "--short", "HEAD") or ""
            )
            slug = workspace.slug_for_branch(root, branch) if branch else ""
        ws = adlc_state.load(root, slug) if slug else None
        if ws is not None and not requested and lead.is_current_writer(ws):
            return "run `./adlc sync`: only that command switches the release for the Lead"
        if (
            ws is not None
            and lead.enabled(ws.state)
            and not lead.is_current_writer(ws)
            and lead.release_state(ws) != "exited"
        ):
            return (
                f"run `./adlc sync` in the Lead session of {slug}: "
                "only its Lead switches the release while that session lives"
            )
    except Exception:
        pass
    return "wait for or collect what the reasons name, then run `./adlc sync` again"


def sync_checkout(
    root: Path, *, requested: bool = False
) -> dict[str, Any]:
    """Synchronize `.adlc/local/` to `.adlc/lock`, or stage Pin B when leased.

    `requested` is true only for `./adlc sync` itself. `init`, `upgrade`, and
    `worktree setup` also call this function; a switch inside `upgrade` would
    start that command again under the new release before it completed.
    """
    _validate_install_targets(root)
    lock_file = root / ".adlc" / "lock"
    if not lock_file.is_file():
        raise StateError(
            f"missing lock file: {lock_file}",
            "run `adlc init` to create `.adlc/lock`",
        )
    env_dir = install_pin(root)
    local_state = read_local_state(root)
    lock_bytes = lock_file.read_bytes()
    already_materialized = (
        _current_materialized_pin(root) == env_dir.name
        and _pin_stamp_matches(root, lock_bytes)
    )
    if not already_materialized:
        activated = activate_pin_if_idle(root, env_dir, requested=requested)
        if activated["status"] == "staged":
            return {
                **activated,
                "active_pin": local_state.get("active_pin", ""),
                "kept_pin": _current_materialized_pin(root),
                "next": _staged_next_action(root, requested),
            }
    elif requested:
        # Project rules and templates can change without a change to the pin.
        resources.materialize_share(local_share_dir(root), checkout_root=root)
    plugin_dir = local_share_dir(root) / "pytest_plugin"
    if (plugin_dir / "adlc_pytest_plugin.py").is_file():
        _write_venv_pth(root, plugin_dir)
    updates: dict[str, Any] = {}
    if local_state.get("staged_pin"):
        updates["staged_pin"] = None
    if local_state.get("active_pin") and not is_lease_held(root):
        updates["active_pin"] = None
        updates["adlc_bin"] = None
        updates["assigned_terminal"] = None
        updates["assigned_tool"] = None
    if updates:
        update_local_state(root, **updates)
    sync_open_run_state(root)
    from adlc import reach as reach_module

    reach_module.sync_from_origin(root)
    return {"status": "synced", "pin": env_dir.name, "env": str(env_dir)}


def _build_target_lock(
    root: Path,
    *,
    self_mode: bool,
    subpath: str,
    requirements_url: str,
    requirements_sha256: str,
    adlc_bytes: bytes,
    bootstrap_bytes: bytes,
) -> tuple[str, dict[str, str]]:
    adlc_sha = _sha256_bytes(adlc_bytes)
    boot_sha = _sha256_bytes(bootstrap_bytes)
    if self_mode:
        if requirements_url or requirements_sha256:
            raise StateError(
                "--self cannot be combined with --requirements-url or --requirements-sha256",
                "choose either --self or --requirements-url + --requirements-sha256",
            )
        if not subpath.strip("/"):
            raise StateError(
                "--self needs --subpath, the directory of the ADLC source package",
                "pass `--subpath <directory>` and run the command again",
            )
        version = _source_version(root, subpath)
        tree = _compute_self_tree(root, subpath)
        source = f"self:{subpath.strip('/')}"
        text = format_lock_content(
            mode="source",
            version=version,
            adlc_sha256=adlc_sha,
            bootstrap_sha256=boot_sha,
            source=source,
            tree=tree,
        )
        lock_dict = {
            "_mode": "source",
            "source": source,
            "tree": tree,
            "version": version,
            "adlc_sha256": adlc_sha,
            "bootstrap_sha256": boot_sha,
        }
        return text, lock_dict
    if not (requirements_url and requirements_sha256):
        raise StateError(
            "pass either --self or both --requirements-url and --requirements-sha256",
            "supply the target pin source and run the command again",
        )
    version = _release_version(bootstrap_bytes, requirements_url, requirements_sha256)
    text = format_lock_content(
        mode="release",
        version=version,
        adlc_sha256=adlc_sha,
        bootstrap_sha256=boot_sha,
        requirements_url=requirements_url,
        requirements_sha256=requirements_sha256,
    )
    lock_dict = {
        "_mode": "release",
        "version": version,
        "requirements_url": requirements_url,
        "requirements_sha256": requirements_sha256,
        "adlc_sha256": adlc_sha,
        "bootstrap_sha256": boot_sha,
    }
    return text, lock_dict


def init_checkout(
    root: Path,
    *,
    self_mode: bool = False,
    subpath: str = "",
    version: str = "",
    requirements_url: str = "",
    requirements_sha256: str = "",
) -> dict[str, Any]:
    """Initialize ADLC in a Git checkout: wrappers, lock, stubs, hooks, `.gitignore`, sync.

    Without a source, it pins the release of the running package."""
    _validate_install_targets(root)
    if not self_mode:
        explicit = bool(requirements_url or requirements_sha256)
        requirements_url, requirements_sha256 = resolve_release(
            version or ("" if explicit else importlib.metadata.version("adlc")),
            requirements_url,
            requirements_sha256,
        )
    adlc_bytes, bootstrap_bytes = _wrapper_bytes()
    lock_text, _lock_dict = _build_target_lock(
        root,
        self_mode=self_mode,
        subpath=subpath,
        requirements_url=requirements_url,
        requirements_sha256=requirements_sha256,
        adlc_bytes=adlc_bytes,
        bootstrap_bytes=bootstrap_bytes,
    )
    (root / ".adlc").mkdir(parents=True, exist_ok=True)
    _atomic_write_bytes(
        root / "adlc",
        adlc_bytes,
        mode=stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH,
    )
    _atomic_write_bytes(root / ".adlc" / "bootstrap.py", bootstrap_bytes, mode=0o755)
    _atomic_write_text(root / ".adlc" / "lock", lock_text)
    if not (root / ".adlc" / "config.yml").is_file():
        _atomic_write_text(root / ".adlc" / "config.yml", STARTER_CONFIG_YML)
    if not (root / ".adlc" / "test-map.yml").is_file():
        _atomic_write_text(root / ".adlc" / "test-map.yml", STARTER_TEST_MAP_YML)
    _write_skill_stubs(root)
    _write_hook_files(root)
    update_gitignore(root)
    merge_repository_settings(root)
    result = sync_checkout(root)
    return {
        "initialized": str(root),
        "sync": result,
        "setup_reference": ".adlc/local/share/adlc/references/setup.md",
    }


def upgrade_checkout(
    root: Path,
    *,
    self_mode: bool = False,
    subpath: str = "",
    version: str = "",
    requirements_url: str = "",
    requirements_sha256: str = "",
) -> dict[str, Any]:
    """Pre-build and verify target pin before updating wrappers, `.adlc/lock`,
    hooks, and `.gitignore`. Without a source, it pins the latest release."""
    _validate_install_targets(root)
    if not self_mode:
        requirements_url, requirements_sha256 = resolve_release(
            version, requirements_url, requirements_sha256
        )
    if self_mode:
        target_wrappers = root / subpath / "src" / "adlc" / "resources" / "wrappers"
        if (target_wrappers / "adlc").is_file() and (
            target_wrappers / "bootstrap.py"
        ).is_file():
            adlc_bytes = (target_wrappers / "adlc").read_bytes()
            bootstrap_bytes = (target_wrappers / "bootstrap.py").read_bytes()
        else:
            adlc_bytes, bootstrap_bytes = _wrapper_bytes()
    else:
        adlc_bytes, bootstrap_bytes = _wrapper_bytes()
    lock_text, _lock_dict = _build_target_lock(
        root,
        self_mode=self_mode,
        subpath=subpath,
        requirements_url=requirements_url,
        requirements_sha256=requirements_sha256,
        adlc_bytes=adlc_bytes,
        bootstrap_bytes=bootstrap_bytes,
    )
    # Pre-build and verify the target environment BEFORE mutating tracked files.
    with tempfile.TemporaryDirectory(prefix="adlc-upgrade-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        tmp_boot = tmp_path / "bootstrap.py"
        tmp_lock = tmp_path / "lock"
        tmp_boot.write_bytes(bootstrap_bytes)
        tmp_lock.write_text(lock_text, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("_adlc_upgrade_boot", tmp_boot)
        if spec is None or spec.loader is None:
            raise StateError("cannot load bundled bootstrap module for upgrade")
        boot_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(boot_mod)
        try:
            parsed = boot_mod.parse_lock(tmp_lock)
            env_dir = Path(
                boot_mod.ensure_env(root, parsed, validate_checkout_wrappers=False)
            )
        except boot_mod.BootstrapError as error:
            raise StateError(
                f"upgrade pre-build failed; checkout left unchanged: {error}",
                "repair the target package or URL and retry `./adlc upgrade`",
            ) from None

    _atomic_write_bytes(root / "adlc", adlc_bytes, mode=0o755)
    _atomic_write_bytes(root / ".adlc" / "bootstrap.py", bootstrap_bytes, mode=0o755)
    _atomic_write_text(root / ".adlc" / "lock", lock_text)
    _write_skill_stubs(root)
    # The hooks belong to the release; the project's own settings stay.
    _write_hook_files(root)
    update_gitignore(root)
    merge_repository_settings(root)
    sync_result = sync_checkout(root)
    return {"upgraded": env_dir.name, "sync": sync_result}


def worktree_setup(root: Path, primary_root: Path | None = None) -> dict[str, Any]:
    """Run ADLC worktree setup: copy `.adlc-cache` if absent, sync pin, record branch/slug."""
    _validate_install_targets(root)
    primary = primary_root
    if primary is None:
        env_primary = os.environ.get("ORCA_ROOT_PATH", "").strip()
        if env_primary:
            primary = Path(env_primary)
    copied_cache = False
    if primary is not None:
        source_cache = primary / ".adlc-cache"
        target_cache = root / ".adlc-cache"
        if source_cache.is_dir() and not target_cache.exists():
            shutil.copytree(source_cache, target_cache)
            copied_cache = True
    sync_result = sync_checkout(root)
    synced_state = sync_open_run_state(root)
    branch = str(synced_state.get("branch") or "")
    slug = str(synced_state.get("slug") or "")
    return {
        "copied_cache": copied_cache,
        "branch": branch,
        "slug": slug,
        "sync": sync_result,
    }


def worktree_archive(root: Path) -> dict[str, Any]:
    """Run ADLC worktree archive: resolve slug via state/branch and release browser page."""
    local_state = read_local_state(root)
    slug = str(local_state.get("slug") or "")
    if not slug:
        branch = (
            workspace._git(root, "symbolic-ref", "--quiet", "--short", "HEAD") or ""
        )
        if branch:
            slug = workspace.slug_for_branch(root, branch)
    if not slug:
        candidate = root.resolve().name
        if not workspace.slug_problems(candidate):
            slug = candidate
    released = False
    if slug and (workspace.workspace_dir(root, slug) / workspace.STATE_FILE).is_file():
        from adlc import browser

        result = browser.browser_command(root, slug, "release", cleanup=True)
        released = result.get("status") == "released"
    return {"slug": slug, "browser_released": released}


def _normalize_remote_key(raw: str) -> str:
    """Normalize a Git remote URL or Orca canonicalKey to `host/owner/repo` lowercase."""
    text = raw.strip()
    if not text:
        return ""
    if "://" in text:
        parsed = urllib.parse.urlsplit(text)
        host = (parsed.hostname or "").lower()
        path = parsed.path.strip("/")
    elif ":" in text and not text.startswith("/"):
        host_part, _, path_part = text.partition(":")
        host = host_part.rsplit("@", 1)[-1].lower()
        path = path_part.strip("/")
    else:
        host, _, path = text.partition("/")
        host = host.lower()
        path = path.strip("/")
    if not host or not path:
        return ""
    if path.lower().endswith(".git"):
        path = path[:-4]
    path = path.strip("/").lower()
    return f"{host}/{path}" if path else ""


def _local_primary_checkout(root: Path) -> Path:
    """Resolve the repository's primary checkout path from `root`."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in workspace._GIT_COMMON_DIR_ENV_STRIP
    }
    try:
        common = git_common_dir(root, env).resolve()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, StateError):
        return root.resolve()
    if common.name == ".git":
        return common.parent.resolve()
    return root.resolve()


def _local_origin_key(root: Path) -> str:
    """Normalized `origin` remote identity for `root`, or empty when absent."""
    url = workspace._git(root, "remote", "get-url", "origin") or ""
    return _normalize_remote_key(url)


def worktree_remove(
    root: Path,
    slug: str,
    *,
    environment: str = "",
    orca: orca_cli.Orca | None = None,
) -> dict[str, Any]:
    """Resolve a feature worktree in the current project and remove it once with hooks."""
    from adlc import orca_cli as orca_module

    problems = workspace.slug_problems(slug, root=root)
    if problems:
        raise StateError(
            problems[0],
            "pass a valid lowercase-kebab-case feature slug",
        )
    env = environment.strip()
    is_remote = bool(env and env != "local")
    host_label = env or "local"
    client = orca if orca is not None else orca_module.Orca(environment=host_label)

    primary_checkout = _local_primary_checkout(root)
    origin_key = _local_origin_key(root)
    if is_remote and not origin_key:
        raise StateError(
            f"cannot resolve the current project on paired environment {env!r}: "
            "this checkout has no recognizable `origin` remote",
            "configure `origin` in this checkout before targeting a paired Orca host",
        )

    try:
        repos = client.repo_list()
    except orca_module.OrcaError as error:
        raise StateError(
            f"failed to list Orca repositories on {host_label!r}: {error}",
            "verify the selected Orca host is reachable and retry; no local fallback was attempted",
        ) from error

    matched_repos = []
    if not is_remote:
        matched_repos = [
            repo
            for repo in repos
            if repo.path and Path(repo.path).resolve() == primary_checkout
        ]
    if not matched_repos and origin_key:
        matched_repos = [
            repo
            for repo in repos
            if origin_key
            in (
                _normalize_remote_key(repo.canonical_key),
                _normalize_remote_key(repo.remote_url),
            )
        ]

    if not matched_repos:
        raise StateError(
            f"current project is not registered in Orca on {host_label!r}",
            "register this repository on the selected Orca host and retry; no other checkout or host was selected",
        )
    if len(matched_repos) > 1:
        raise StateError(
            f"multiple Orca repositories match the current project on {host_label!r}",
            "resolve the duplicate repository registration on the selected Orca host and retry",
        )
    repo = matched_repos[0]

    try:
        listed = client.worktree_list(repo=f"id:{repo.id}")
    except orca_module.OrcaError as error:
        raise StateError(
            f"failed to list worktrees for {repo.display_name or repo.id} on {host_label!r}: {error}",
            "verify the selected Orca host is reachable and retry; no local fallback was attempted",
        ) from error

    branch_matches = [
        row
        for row in listed
        if (not row.repo_id or row.repo_id == repo.id)
        and (row.branch == slug or row.branch.endswith(f"/{slug}"))
    ]
    non_main_matches = [row for row in branch_matches if not row.is_main]
    if not non_main_matches:
        if branch_matches:
            raise StateError(
                f"branch {slug!r} on {host_label!r} is checked out in the primary worktree, not a feature worktree",
                "switch the primary checkout to another branch or verify the feature slug",
            )
        raise StateError(
            f"no non-primary Orca worktree found for {slug!r} in this project on {host_label!r}",
            "check `orca worktree list` on the selected host and verify the feature slug",
        )
    if len(non_main_matches) > 1:
        raise StateError(
            f"multiple non-primary Orca worktrees match {slug!r} in this project on {host_label!r}",
            "inspect `orca worktree list` on the selected host and remove the intended worktree explicitly",
        )

    target = non_main_matches[0]
    selector = f"id:{target.id}" if target.id else f"path:{target.path}"

    try:
        outcome = client.worktree_remove(selector)
    except orca_module.OrcaError as error:
        parts = [str(error)]
        if error.receipt:
            parts.append(json.dumps(error.receipt))
        next_steps = (
            error.data.get("nextSteps") if isinstance(error.data, dict) else None
        )
        if isinstance(next_steps, str) and next_steps.strip():
            parts.append(next_steps.strip())
        elif isinstance(next_steps, list):
            for step in next_steps:
                if isinstance(step, str) and step.strip():
                    parts.append(step.strip())
        detail = "; ".join(parts)
        if error.code == "worktree_archive_hook_failed":
            raise StateError(
                detail,
                "Orca kept the workspace after the archive hook failed (earlier hook steps may already have run); "
                "repair the cause and run the same command again, or pass `--allow-failed-archive-hook` to raw "
                "`orca worktree rm` only if the operator accepts the loss",
            ) from error
        raise StateError(
            detail,
            "inspect the Orca error above; no second removal, force flag, or host fallback was attempted",
        ) from error

    if client.last_stderr.strip():
        print(client.last_stderr.strip(), file=sys.stderr)

    return {
        "slug": slug,
        "environment": host_label,
        "worktree": {
            "selector": selector,
            "path": target.path,
            "branch": target.branch,
            "repo_id": repo.id,
        },
        "result": outcome,
    }
