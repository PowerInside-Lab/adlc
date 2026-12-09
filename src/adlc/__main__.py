"""`python -m adlc` and the `adlc` console script — the entry point of the `./adlc` command.

The `./adlc` launcher at the repository root calls this through the repository
virtual environment with `.agents/skills/adlc/scripts` on `PYTHONPATH`, so the
command runs against the checked-out tooling and not against whatever `python`
happens to be first on the operator's path.

`hook record-event` and `hook pre-tool-use` decide before `adlc.control` is
imported: that import costs several times either hook's own start, and both run
for every tool call of every worker.
"""

from __future__ import annotations

import io
import json
import os
import sys


def _pre_tool_use() -> int | None:
    """The exit code of `hook pre-tool-use`, or `None` to leave it to `control.main`.

    Only a payload that is a JSON object is decided here. Every other outcome
    rewinds the copied standard input and returns `None`, so `control.main`
    reads the same bytes and gives the refusal text it owns; this function
    formats none of those refusals.
    """
    copy = None
    try:
        copy = io.TextIOWrapper(
            io.BytesIO(sys.stdin.buffer.read()),
            encoding=sys.stdin.encoding,
            errors=sys.stdin.errors,
        )
        sys.stdin = copy
        payload = json.loads(copy.read() or "{}")
        if isinstance(payload, dict):
            from adlc import hook_pre_tool_use, resolve_repo_root

            code, message = hook_pre_tool_use(payload, resolve_repo_root())
            if message:
                print(message, file=sys.stderr)
            return code
    except Exception:
        # `control.main` turns an error such as a `tool_input` that is a string
        # into its internal-error refusal, and only it owns that text.
        pass
    if copy is not None:
        copy.seek(0)
    return None


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    from adlc import resolve_repo_root, runtime

    root = resolve_repo_root(require_adlc=False)
    try:
        with runtime.command(root, lock_digest=os.environ.pop("_ADLC_LOCK_PIN", ""), arguments=arguments):
            return _dispatch(arguments)
    except runtime.RuntimeChanged as changed:
        runtime.reenter(changed.root, (["--use-lock-pin"] if changed.use_lock_pin else []) + arguments)
        return 1


def _dispatch(arguments: list[str]) -> int:
    if arguments[:2] == ["hook", "record-event"]:
        from adlc import events

        return events.main(arguments[2:])
    if arguments == ["hook", "pre-tool-use"]:
        code = _pre_tool_use()
        if code is not None:
            return code

    from adlc.control import main as control_main

    return control_main(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
