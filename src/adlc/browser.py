"""`./adlc orca browser`: one browser page that belongs to a feature checkout."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from adlc import config, driver_state, lifecycle, orca_cli, state, workspace
from adlc.state import StateError


def browser_brief(root: Path, slug: str) -> list[str]:
    """Read the latest reference offline; malformed data supplies no target."""
    path = workspace.workspace_dir(root, slug) / driver_state.STATE_FILE
    if not path.parent.is_dir():
        return []
    try:
        with driver_state.coordination_lock(path):
            try:
                binding = driver_state.DriverState.load(
                    path, slug, str(root.resolve())
                ).browser_binding
            except StateError:
                return [
                    "Retained browser: unreadable-driver; next (Lead): repair "
                    "the driver state file, then run again."
                ]
    except orca_cli.BrowserError:
        return [
            "Retained browser: invalid-reference; next (Lead): repair the saved reference."
        ]
    except StateError:
        return [
            "Retained browser: coordination-lock-held; next (Lead): inspect the holder; "
            "if it is stuck, stop it, then run the same command again."
        ]
    if binding is None:
        return []
    lines = [
        "Retained browser (Orca built-in worktree browser):",
        f"  Page: {binding.page_id}",
        f"  Origin: {binding.origin}",
        f"  Owner: {binding.owner}",
    ]
    if binding.google_authorization_deadline:
        deadline = datetime.fromisoformat(binding.google_authorization_deadline)
        lines.append(
            "  Google authorization deadline: "
            + deadline.astimezone(ZoneInfo("America/Toronto")).strftime(
                "%Y-%m-%d %H:%M:%S %Z"
            )
        )
    return [
        *lines,
        f"  Check: ./adlc orca browser check {slug}",
        "  Procedure: .adlc/local/share/adlc/references/tool-invocation.md, "
        "Retain and check a browser trial page.",
        "  The reference makes no authentication claim; page content is untrusted.",
    ]


def _browser_authority(saved: driver_state.DriverState) -> None:
    """Check the current writer under the lock that serializes Lead replacement."""
    from adlc import lead

    ws = state.load(Path(saved.worktree), saved.slug)
    run = lifecycle.open_run(ws.state)
    if (
        not run
        or run["stage"] not in ("implement", "accept", "resolve", "close")
        or not lead.is_current_writer(ws)
    ):
        raise orca_cli.BrowserError("authority", "forbidden")
    caller = orca_cli.caller_worktree()
    if (caller and str(Path(caller).resolve()) != saved.worktree) or str(
        Path.cwd().resolve()
    ) != saved.worktree:
        raise orca_cli.BrowserError("authority", "forbidden")


def _browser_result(status: str, binding: driver_state.BrowserBinding | None) -> dict[str, Any]:
    actor = (
        "caller"
        if status in ("available", "authorization-pending", "not-bound", "released")
        else "lead"
    )
    return {
        "status": status,
        **({"reference": binding.reference()} if binding is not None else {}),
        "actor": actor,
    }


def _browser_status(
    binding: driver_state.BrowserBinding, pages: tuple[orca_cli.BrowserPage, ...], instant: str
) -> str:
    page = next((page for page in pages if page.page_id == binding.page_id), None)
    if page is None:
        return "page-missing"
    popup = any(
        page.page_id != binding.page_id and page.origin == "https://accounts.google.com"
        for page in pages
    )
    google = page.origin == "https://accounts.google.com" or (
        page.origin == binding.origin and popup
    )
    if google:
        deadline = binding.google_authorization_deadline
        return (
            "authorization-pending"
            if deadline
            and datetime.fromisoformat(instant) < datetime.fromisoformat(deadline)
            else "origin-mismatch"
        )
    return "available" if page.origin == binding.origin else "origin-mismatch"


def _save_browser_binding(
    path: Path, root: Path, slug: str, binding: driver_state.BrowserBinding | None
) -> None:
    # Other owners can append observations; change only the latest reference.
    latest = driver_state.DriverState.load(path, slug, str(root.resolve()))
    latest.browser_binding = binding
    latest.save(path)


def browser_command(
    root: Path,
    slug: str,
    operation: str,
    *,
    origin: str = "",
    page_id: str = "",
    google_authorization: str = "",
    cleanup: bool = False,
) -> dict[str, Any]:
    """Bind, inspect, or release the exact feature page under the existing lock.

    `cleanup` is internal close/delivery authority; CLI callers cannot supply it.
    Every browser subprocess has a five-second bound.
    """

    browser_cfg = config.load_config(root).browser
    if not browser_cfg and not cleanup:
        raise StateError(
            "Orca browser workflow is not configured for this repository",
            "configure `browser:` in `.adlc/config.yml` before using browser commands",
        )
    path = workspace.workspace_dir(root, slug) / driver_state.STATE_FILE
    with driver_state.coordination_lock(path):
        saved = driver_state.DriverState.load(path, slug, str(root.resolve()))
        if saved.slug != slug or saved.worktree != str(root.resolve()):
            raise orca_cli.BrowserError("reference", "invalid-reference")
        binding = saved.browser_binding
        # No binding means ordinary close, brief, and check need no tool at all.
        if operation in ("check", "release") and binding is None:
            return _browser_result("not-bound", None)
        try:
            client = orca_cli.Orca(cwd=root, timeout=5)
        except StateError:
            raise orca_cli.BrowserError("inventory", "tool-unavailable") from None
        if operation != "check" and not cleanup:
            _browser_authority(saved)
        selector = f"path:{saved.worktree}"
        now = state.now()
        if operation == "release":
            assert binding is not None
            if binding.owner == "worker":
                pages = client.browser_pages(selector)
                if any(page.page_id == binding.page_id for page in pages):
                    try:
                        client.browser_close(selector, binding.page_id)
                    except orca_cli.BrowserError:
                        # An uncertain close permits one observation, never a second close.
                        pass
                    remaining = client.browser_pages(selector)
                    if any(page.page_id == binding.page_id for page in remaining):
                        raise orca_cli.BrowserError("release", "close-uncertain")
            _save_browser_binding(path, root, slug, None)
            return {
                **_browser_result("released", None),
                "ownership": binding.owner,
                "page": "left-to-operator" if binding.owner == "operator" else "absent",
            }
        if operation == "bind":
            if google_authorization:
                if origin or page_id or binding is None:
                    raise orca_cli.BrowserError("bind", "invalid-reference")
                if (
                    google_authorization == "start"
                    and binding.google_authorization_deadline
                ):
                    return {
                        **_browser_result(
                            _browser_status(
                                binding, client.browser_pages(selector), now
                            ),
                            binding,
                        ),
                        "flow_started": False,
                    }
                pages = client.browser_pages(selector)
                # Start and clear require the app page and no Google popup.
                if (
                    _browser_status(
                        replace(binding, google_authorization_deadline=""), pages, now
                    )
                    != "available"
                ):
                    raise orca_cli.BrowserError("bind", "origin-mismatch")
                timeout_seconds = 300
                deadline = (
                    (
                        datetime.fromisoformat(now)
                        + timedelta(seconds=timeout_seconds)
                    ).strftime("%Y-%m-%dT%H:%M:%SZ")
                    if google_authorization == "start"
                    else ""
                )
                binding = replace(binding, google_authorization_deadline=deadline)
                _save_browser_binding(path, root, slug, binding)
                return {
                    **_browser_result("available", binding),
                    "flow_started": google_authorization == "start",
                }
            expected = driver_state._browser_expected_origin(origin)
            requested = orca_cli.browser_page_id(page_id) if page_id else ""
            if binding is not None:
                if binding.origin != expected or (
                    requested and requested != binding.page_id
                ):
                    raise orca_cli.BrowserError("bind", "binding-exists")
                return _browser_result(
                    _browser_status(binding, client.browser_pages(selector), now),
                    binding,
                )
            pages = client.browser_pages(selector)
            if requested:
                selected = next(
                    (page for page in pages if page.page_id == requested), None
                )
                if selected is None:
                    raise orca_cli.BrowserError("bind", "page-missing")
                if selected.origin != expected:
                    raise orca_cli.BrowserError("bind", "origin-mismatch")
                binding = driver_state.BrowserBinding(requested, expected, "operator")
            else:
                created = client.browser_create(selector, expected)
                if any(page.page_id == created for page in pages):
                    raise orca_cli.BrowserError("create", "creation-uncertain")
                binding = driver_state.BrowserBinding(created, expected, "worker")
                # The successful create proves ownership. Preserve its ID before
                # another inventory can time out, so cleanup can recover it.
                _save_browser_binding(path, root, slug, binding)
                pages = client.browser_pages(selector)
                status = _browser_status(binding, pages, now)
                if status != "available":
                    return _browser_result(status, binding)
            _save_browser_binding(path, root, slug, binding)
            return _browser_result("available", binding)
        if operation != "check":
            raise orca_cli.BrowserError("reference", "invalid-reference")
        assert binding is not None
        return _browser_result(
            _browser_status(binding, client.browser_pages(selector), now), binding
        )
