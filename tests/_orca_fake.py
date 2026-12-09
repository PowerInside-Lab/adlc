#!/usr/bin/env python3
"""A fake `orca` executable: the one test double for the driver's Orca calls.

It plays a scenario file (`ORCA_FAKE_SCENARIO`): a JSON list of steps, each
`{"expect": [argv prefix], "result": {...}}` with optional `"ok": false`,
`"error": {...}`, `"exit": n`, `"stderr": "..."`, `"sleep": seconds` waited
before the answer, and `"repeat": true` for a
step that answers every matching call until the next expected one arrives.
Every call is appended to `ORCA_FAKE_LOG` as one JSON line, so a test asserts
the exact argument list Orca received; a body read with `--body-file -` is
appended to `ORCA_FAKE_LOG.stdin` the same way. A call that does not match the next
step exits 3 with the call text, which fails the test at the divergence.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def main() -> int:
    argv = sys.argv[1:]
    log = os.environ.get("ORCA_FAKE_LOG", "")
    if log:
        with Path(log).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(argv) + "\n")
    if "--body-file" in argv and argv[argv.index("--body-file") + 1 :][:1] == ["-"]:
        body = sys.stdin.read()
        if log:
            with Path(log + ".stdin").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(body) + "\n")
    scenario_path = os.environ.get("ORCA_FAKE_SCENARIO", "")
    if not scenario_path:
        print(
            json.dumps(
                {"ok": False, "error": {"code": "fake", "message": "no scenario"}}
            )
        )
        return 3
    path = Path(scenario_path)
    steps = json.loads(path.read_text(encoding="utf-8"))
    cursor_path = Path(scenario_path + ".cursor")
    cursor = int(cursor_path.read_text()) if cursor_path.exists() else 0
    called = [a for a in argv if a != "--json"]

    def matches(step: dict) -> bool:
        expect = step.get("expect") or []
        return called[: len(expect)] == expect

    if called in (["status"], ["--version"]) and not (
        cursor < len(steps) and matches(steps[cursor])
    ):
        if called == ["--version"]:
            print("1.4.246")
        else:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "result": {
                            "runtime": {
                                "runtimeId": "runtime_fixture",
                                "appVersion": "1.4.246",
                            }
                        },
                    }
                )
            )
        return 0
    step = None
    if cursor < len(steps) and matches(steps[cursor]):
        step = steps[cursor]
        if not step.get("repeat"):
            cursor += 1
    elif cursor > 0 and steps[cursor - 1].get("repeat") and matches(steps[cursor - 1]):
        step = steps[cursor - 1]
    if step is None:
        expected = steps[cursor].get("expect") if cursor < len(steps) else "nothing"
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "unexpected-call",
                        "message": f"fake orca: got {called!r}, expected {expected!r}",
                    },
                }
            )
        )
        return 3
    cursor_path.write_text(str(cursor))
    if step.get("sleep"):
        time.sleep(float(step["sleep"]))
    if step.get("stderr"):
        print(step["stderr"], file=sys.stderr)
    if step.get("raw") is not None:
        sys.stdout.write(step["raw"])
    else:
        result = step.get("result", {})
        if (
            isinstance(result.get("dispatch"), dict)
            and result["dispatch"].get("id") == "__called_dispatch__"
        ):
            result["dispatch"]["id"] = called[called.index("--dispatch") + 1]
        if result.get("dispatchId") == "__called_dispatch__":
            result["dispatchId"] = called[called.index("--dispatch") + 1]
        for row in result.get("workers") or []:
            if row.get("runId") == "__called_run__":
                row["runId"] = called[called.index("--run") + 1]
        if step.get("bind_request_id") and "requestId" not in result:
            result["requestId"] = called[called.index("--request") + 1]
        body = {"ok": step.get("ok", True), "result": result}
        if step.get("error"):
            body["error"] = step["error"]
        print(json.dumps(body))
    return int(step.get("exit", 0))


if __name__ == "__main__":
    sys.exit(main())
