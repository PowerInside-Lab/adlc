"""Append `adlc_pytest_plugin` to `PYTEST_PLUGINS` for triggered `.venv` starts.

Invoked from `<venv>/lib/python*/site-packages/_adlc_pytest_plugin.pth` on Python
startup. Uses only `os` so plain operator invocations and recorded runs pay
nearly zero startup cost and leave `PYTEST_PLUGINS` untouched.
"""

from __future__ import annotations

import os

_PLUGIN_NAME = "adlc_pytest_plugin"
_TRIGGER_VARIABLES = (
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_THREAD_ID",
    "ORCA_TERMINAL_HANDLE",
)


def configure() -> None:
    """Attach `adlc_pytest_plugin` to `PYTEST_PLUGINS` when a trigger is active.

    Recorded ADLC runs set `ADLC_RECORDED_RUN` and pass `-p adlc_pytest_plugin`
    explicitly; leaving `PYTEST_PLUGINS` unchanged keeps subprocesses and plain
    operator shells free of unnecessary plugin autoloading.
    """
    if "ADLC_RECORDED_RUN" in os.environ:
        return
    if not (
        any(os.environ.get(name) for name in _TRIGGER_VARIABLES)
        or os.environ.get("ADLC_REACH_RECORD") == "1"
    ):
        return
    existing = os.environ.get("PYTEST_PLUGINS", "")
    plugins = [part.strip() for part in existing.split(",") if part.strip()]
    if _PLUGIN_NAME not in plugins:
        plugins.append(_PLUGIN_NAME)
        os.environ["PYTEST_PLUGINS"] = ",".join(plugins)
