"""The one clock read of the `adlc` package.

`state.now` spells the instant for the record, and the hook recorder
(`events.py`) spells it for its event lines. Both take the instant from
`utc_now`, so two commands of one run cannot read two clocks for the same act.

This module imports only `datetime`: the recorder runs twice for every tool
call of every worker, and importing `state` would cost about 0.07 s against
0.01 s for the recorder.
"""

from __future__ import annotations

from datetime import UTC, datetime


def utc_now() -> datetime:
    """The current instant, in UTC."""
    return datetime.now(UTC)
