"""Bundled guides, templates, and YAML policy.

Reading these assets through `importlib.resources` binds every pinned ADLC run
to its own package snapshot rather than whatever working-tree files happen to
sit in a checkout or temporary test directory.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from importlib import resources as importlib_resources
from importlib.resources.abc import Traversable
from pathlib import Path

#: Directories copied verbatim when materializing `.adlc/local/share/adlc/`.
_SHARE_SUBDIRS: tuple[str, ...] = ("references", "templates", "pytest_plugin")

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
