"""Bundled guides, templates, YAML policy, and coordinator prompts.

Reading these assets through `importlib.resources` binds every pinned ADLC run
to its own package snapshot rather than whatever working-tree files happen to
sit in a checkout or temporary test directory.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import tempfile
from importlib import resources as importlib_resources
from importlib.resources.abc import Traversable
from pathlib import Path

#: Directories copied verbatim when materializing `.adlc/local/share/adlc/`.
_SHARE_SUBDIRS: tuple[str, ...] = ("references", "templates", "pytest_plugin")

#: Grok coordinator hook entries materialized into gitignored `grok.md`.
_GROK_HOOKS: tuple[tuple[str, str, str, int], ...] = (
    (
        "SessionStart",
        "",
        "hook coordinator-session-start --tool grok --hook-version 3",
        20,
    ),
    ("PreToolUse", "Bash", "hook coordinator-pre-shell --tool grok", 20),
    ("PostToolUse", "Bash", "hook coordinator-tool-failure --tool grok", 20),
    ("Stop", "", "hook coordinator-stop --tool grok", 120),
    ("PostToolUseFailure", "Bash", "hook coordinator-tool-failure --tool grok", 20),
)

_QUESTION_INSTRUCTIONS: dict[str, str] = {
    "claude-code": (
        "Ask the operator a coordination question only for an item of that list, "
        "with AskUserQuestion: its hook records the display and the answer, and "
        "your turn may end while it is open."
    ),
    "codex": (
        "Ask the operator a coordination question only for an item of that list: "
        "pipe it into `./adlc hook operator-question`, then end your turn with the "
        "checked question as one line of your final message; that turn end records "
        "the display, your turn may end while it is open, and the operator's reply "
        "closes it."
    ),
    "grok": (
        "Ask the operator a coordination question only for an item of that list, "
        "with the native question tool, or end your turn with the question as your "
        "last message.\n"
        "ADLC registers no question hook for Grok, so a Grok question has no record "
        "of a shown question: `plan` reports no wait for it, and the stop control "
        "still names a runnable action when one exists."
    ),
}

_HARNESS_NOTES: dict[str, str] = {
    "claude-code": "",
    "codex": (
        "\nNative form restoration has its own capability checks.\n"
        "A wake supplies no operator answer and proves no form restoration.\n"
    ),
    "grok": (
        "\nNative attention on Grok remains unverified; report missing runtime "
        "evidence through the saved intake recovery path.\n"
        "Native form restoration has its own capability checks.\n"
        "A wake supplies no operator answer and proves no form restoration.\n"
    ),
}

_HARNESS_FOOTERS: dict[str, str] = {
    "claude-code": "",
    "codex": "",
    "grok": (
        "\n\nGrok native wake behavior remains unverified.\n"
        "Its instruction-level intake rule is required; no verified Grok "
        "shell-hook enforcement is claimed."
    ),
}


def _root() -> Traversable:
    return importlib_resources.files(__name__)


def _resolve(relative: str) -> Traversable:
    node = _root()
    for part in Path(relative).parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError(f"resource path escapes bundle: {relative!r}")
        node = node.joinpath(part)
    return node


def _project_override(root: Path | None, subdir: str, name: str) -> Path | None:
    if root is None:
        return None
    parts = Path(name).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"resource path escapes project override: {name!r}")
    base = (root / ".adlc" / subdir).resolve()
    candidate = root / ".adlc" / subdir / name
    if not candidate.exists() or candidate.is_symlink() or not candidate.is_file():
        return None
    if not candidate.resolve().is_relative_to(base):
        raise ValueError(f"resource path escapes project override: {name!r}")
    return candidate


def _append_rule(base_text: str, extra_text: str) -> str:
    if not extra_text.strip():
        return base_text
    left = base_text.rstrip("\n")
    right = extra_text.lstrip("\n")
    combined = f"{left}\n\n{right}"
    return combined if combined.endswith("\n") else combined + "\n"


def read_text(relative: str) -> str:
    """Read a UTF-8 bundled resource relative to `adlc/resources/`."""
    return _resolve(relative).read_text(encoding="utf-8")


def read_reference(name: str, *, root: Path | None = None) -> str:
    """Read a UTF-8 file under `adlc/resources/references/`, appending
    `.adlc/rules/<name>` under `root` when present."""
    base_text = read_text(f"references/{name}")
    if name.endswith(".yml"):
        return base_text
    extra = _project_override(root, "rules", name)
    if extra is None:
        return base_text
    return _append_rule(base_text, extra.read_text(encoding="utf-8"))


def read_template(name: str, *, root: Path | None = None) -> str:
    """Read `.adlc/templates/<name>` under `root` when present, else the bundled
    template under `adlc/resources/templates/`."""
    override = _project_override(root, "templates", name)
    if override is not None:
        return override.read_text(encoding="utf-8")
    return read_text(f"templates/{name}")


def pytest_plugin_path() -> Path:
    """Return the filesystem path of the bundled `adlc_pytest_plugin.py`."""
    path = Path(str(_resolve("pytest_plugin/adlc_pytest_plugin.py")))
    if not path.is_file():
        raise FileNotFoundError(f"bundled pytest plugin is missing: {path}")
    return path.resolve()


def _grok_hook_command(checkout_root: Path | None, args: str) -> str:
    if checkout_root is None:
        return f"./adlc {args}"
    launcher = shlex.quote(
        str(checkout_root.resolve() / ".adlc" / "local" / "bin" / "adlc")
    )
    return f"if [ -x {launcher} ]; then exec {launcher} {args}; fi"


def _grok_frontmatter(checkout_root: Path | None) -> str:
    lines = [
        "---",
        "name: adlc-coordinator",
        "description: Drive one ADLC feature through its saved assignments and verified completions.",
        "hooks:",
    ]
    for event, matcher, args, timeout in _GROK_HOOKS:
        command = _grok_hook_command(checkout_root, args)
        lines.append(f"  {event}:")
        if matcher:
            lines.append(f"  - matcher: {matcher}")
            lines.append("    hooks:")
        else:
            lines.append("  - hooks:")
        lines.append("    - type: command")
        lines.append(f"      command: {json.dumps(command)}")
        lines.append(f"      timeout: {timeout}")
    lines.append("---")
    return "\n".join(lines)


def _standard_frontmatter() -> str:
    return "\n".join(
        (
            "---",
            "name: adlc-coordinator",
            "description: Drive one ADLC feature through its saved assignments and verified completions.",
            "---",
        )
    )


def render_coordinator(tool: str, checkout_root: Path | None = None) -> str:
    """Render the unified coordinator prompt for `claude-code`, `codex`, or `grok`."""
    if tool not in _QUESTION_INSTRUCTIONS:
        raise ValueError(f"unsupported coordinator harness: {tool!r}")
    template = read_text("coordinator/adlc-coordinator.md")
    frontmatter = (
        _grok_frontmatter(checkout_root) if tool == "grok" else _standard_frontmatter()
    )
    rendered = template.format(
        frontmatter=frontmatter,
        question_instruction=_QUESTION_INSTRUCTIONS[tool],
        harness_notes=_HARNESS_NOTES[tool],
        harness_footer=_HARNESS_FOOTERS[tool],
    )
    return rendered if rendered.endswith("\n") else rendered + "\n"


def _copy_tree(node: Traversable, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for child in node.iterdir():
        if child.name == "__pycache__" or child.name.endswith(".pyc"):
            continue
        target = destination / child.name
        if child.is_dir():
            _copy_tree(child, target)
        else:
            target.write_bytes(child.read_bytes())


def materialize_share(destination: Path, checkout_root: Path | None = None) -> None:
    """Atomically materialize `.adlc/local/share/adlc/` from bundled resources."""
    destination = destination.resolve()
    parent = destination.parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}.tmp-", dir=parent))
    backup: Path | None = None
    try:
        skill_text = read_text("SKILL.md")
        skill_extra = _project_override(checkout_root, "rules", "SKILL.md")
        if skill_extra is not None:
            skill_text = _append_rule(
                skill_text, skill_extra.read_text(encoding="utf-8")
            )
        (staging / "SKILL.md").write_text(skill_text, encoding="utf-8")
        for subdir in _SHARE_SUBDIRS:
            _copy_tree(_resolve(subdir), staging / subdir)
        if checkout_root is not None:
            rules_dir = checkout_root / ".adlc" / "rules"
            if rules_dir.is_dir() and not rules_dir.is_symlink():
                for child in sorted(rules_dir.iterdir()):
                    if (
                        child.name == "SKILL.md"
                        or child.suffix == ".yml"
                        or child.is_symlink()
                        or not child.is_file()
                    ):
                        continue
                    target = staging / "references" / child.name
                    if target.is_file():
                        target.write_text(
                            _append_rule(
                                target.read_text(encoding="utf-8"),
                                child.read_text(encoding="utf-8"),
                            ),
                            encoding="utf-8",
                        )
                    else:
                        target.write_bytes(child.read_bytes())
            templates_dir = checkout_root / ".adlc" / "templates"
            if templates_dir.is_dir() and not templates_dir.is_symlink():
                for child in sorted(templates_dir.iterdir()):
                    if child.is_symlink() or not child.is_file():
                        continue
                    (staging / "templates" / child.name).write_bytes(child.read_bytes())
        coordinator_dir = staging / "coordinator"
        coordinator_dir.mkdir(parents=True, exist_ok=True)
        for harness, filename in (
            ("claude-code", "claude-code.md"),
            ("codex", "codex.md"),
            ("grok", "grok.md"),
        ):
            (coordinator_dir / filename).write_text(
                render_coordinator(harness, checkout_root=checkout_root),
                encoding="utf-8",
            )
        if destination.exists():
            backup = Path(
                tempfile.mkdtemp(prefix=f".{destination.name}.old-", dir=parent)
            )
            os.rmdir(backup)
            os.replace(destination, backup)
        os.replace(staging, destination)
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
    except BaseException:
        if backup is not None and backup.exists() and not destination.exists():
            os.replace(backup, destination)
        shutil.rmtree(staging, ignore_errors=True)
        raise
