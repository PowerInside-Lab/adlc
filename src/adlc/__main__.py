"""`python -m adlc` — the module entry point of the `./adlc` command.

The `./adlc` launcher at the repository root calls this through the repository
virtual environment with `.agents/skills/adlc/scripts` on `PYTHONPATH`, so the
command runs against the checked-out tooling and not against whatever `python`
happens to be first on the operator's path.

`hook record-event` runs before `adlc.control` is imported: that import costs
about 0.15 s against 0.03 s for the recorder, and the recorder runs twice for
every tool call of every worker.
"""

from __future__ import annotations

import sys

if __name__ == "__main__":
    if sys.argv[1:3] == ["hook", "record-event"]:
        from adlc import events

        raise SystemExit(events.main(sys.argv[3:]))

    from adlc.control import main

    raise SystemExit(main())
