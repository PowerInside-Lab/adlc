"""The test side of the fake `orca` executable (`_orca_fake.py`).

`Fake` writes a scenario, points the executable at it, and reads back the
argument lists and the bodies Orca received, so a test asserts exactly what the
command sent without a real Orca.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from adlc.orca_cli import Orca

FAKE = Path(__file__).with_name("_orca_fake.py")


class Fake:
    """Writes a scenario, points the fake at it, and reads back the calls."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.scenario = tmp_path / "scenario.json"
        self.log = tmp_path / "calls.log"
        self.executable = tmp_path / "orca"
        self.executable.write_text(
            f"#!/bin/sh\nexec {os.environ.get('PYTHON', 'python3')} " f'{FAKE} "$@"\n'
        )
        self.executable.chmod(self.executable.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setenv("ORCA_FAKE_SCENARIO", str(self.scenario))
        monkeypatch.setenv("ORCA_FAKE_LOG", str(self.log))

    def play(self, *steps: dict[str, Any]) -> Orca:
        self.scenario.write_text(json.dumps(list(steps)))
        cursor = Path(str(self.scenario) + ".cursor")
        if cursor.exists():
            cursor.unlink()
        for log in (self.log, Path(str(self.log) + ".stdin")):
            if log.exists():
                log.unlink()
        return Orca(self.executable)

    def calls(self, *, include_preflight: bool = False) -> list[list[str]]:
        if not self.log.exists():
            return []
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        return (
            calls
            if include_preflight
            else [
                call
                for call in calls
                if call not in (["status", "--json"], ["--version"])
            ]
        )

    def bodies(self) -> list[str]:
        path = Path(str(self.log) + ".stdin")
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]


def _step(*expect: str, **result: Any) -> dict[str, Any]:
    """Build a full V3 success record; malformed/concise cases use raw steps."""
    operation = expect[:2]
    if operation == ("orchestration", "worker-show"):
        worker = result.get("worker")
        if not isinstance(worker, dict):
            worker = {
                "dispatchId": result.get("dispatchId", "__called_dispatch__"),
                "agentTerminalHandle": result.get("agentTerminalHandle", ""),
                "state": result.get("state", ""),
                "stage": result.get("stage", ""),
            }
            result["worker"] = worker
        dispatch = result.setdefault("dispatch", {})
        dispatch.setdefault("id", worker.get("dispatchId", "__called_dispatch__"))
        dispatch.setdefault(
            "taskId", (result.get("projection") or {}).get("taskId", "task_fixture")
        )
        dispatch.setdefault(
            "runId", (result.get("projection") or {}).get("runId", "run_fixture")
        )
        result.setdefault("projection", {})
    elif operation == ("orchestration", "worker-start"):
        result.setdefault("runId", "run_fixture")
        result.setdefault("taskId", "task_fixture")
        result.setdefault("effects", [])
        result.setdefault("state", "ready")
    elif operation == ("orchestration", "run-list"):
        result.setdefault("nextCursor", None)
    elif operation == ("orchestration", "worker-list"):
        for row in result.get("workers") or []:
            row.setdefault("taskId", "task_fixture")
            row.setdefault("runId", "__called_run__")
            row.setdefault("projection", {})
        page = result.setdefault("page", {"hasMore": False, "nextCursor": None})
        page.setdefault("hasMore", bool(page.get("nextCursor")))
        page.setdefault("nextCursor", None)
        if page.get("nextCursor") == "":
            page["nextCursor"] = None
    if operation in (
        ("orchestration", "worker-stop"),
        ("orchestration", "worker-retain"),
        ("orchestration", "worker-release"),
    ):
        result.setdefault("dispatchId", "__called_dispatch__")
        result.setdefault("processAction", "none")
        if operation[1] != "worker-stop":
            result.setdefault("archive", None)
    return {
        "expect": list(expect),
        "result": result,
        "bind_request_id": operation == ("orchestration", "request-show"),
    }


def _error(*expect: str, code: str, **data: Any) -> dict[str, Any]:
    """A step Orca answers with an error, carrying `error.data` when given."""
    error: dict[str, Any] = {"code": code, "message": code}
    if data:
        error["data"] = data
    return {"expect": list(expect), "ok": False, "error": error, "exit": 1}
