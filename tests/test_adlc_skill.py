"""The `adlc` package locates the active Git checkout via `ADLC_CHECKOUT_ROOT`
or Git and requires `.adlc/` unless `require_adlc=False`."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest


def test_the_adlc_package_resolves_the_repository_root(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`resolve_repo_root` locates the active Git checkout via `ADLC_CHECKOUT_ROOT`
    or Git rather than package-relative parent directory hops."""
    from adlc import resolve_repo_root

    clone_repository(git_template, tmp_path)
    (tmp_path / ".adlc").mkdir()
    nested = tmp_path / "src" / "pkg"
    nested.mkdir(parents=True)
    assert resolve_repo_root(nested) == tmp_path.resolve()

    monkeypatch.setenv("ADLC_CHECKOUT_ROOT", str(tmp_path))
    assert resolve_repo_root() == tmp_path.resolve()


def test_resolve_repo_root_requires_adlc_directory(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """ADLC keep-list item 2: `resolve_repo_root` refuses a Git checkout
    without `.adlc/` while resolving the same checkout once `.adlc/` exists."""
    from adlc import resolve_repo_root

    clone_repository(git_template, tmp_path)
    with pytest.raises(RuntimeError):
        resolve_repo_root(tmp_path)

    (tmp_path / ".adlc").mkdir()
    assert resolve_repo_root(tmp_path) == tmp_path.resolve()
