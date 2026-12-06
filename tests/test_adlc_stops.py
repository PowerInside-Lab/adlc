"""The stops calculation keeps the operator's merge answer.

`no-stops` delivers without the operator's merge answer, so the calculation
selects it only for a bookkeeping change below high risk.
"""

from __future__ import annotations

from typing import Any

import pytest

from adlc import stops


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"bookkeeping": True, "risk": "high"}, "start-and-end"),
        ({"exact_request": True}, "end-only"),
        ({"risk": "high", "exact_request": True}, "end-only"),
        ({}, "start-and-end"),
    ],
)
def test_stops_entries_read_no_amendment(extra: dict[str, Any], expected: str) -> None:
    assert stops.calculate_stops(stops.Facts(**extra))[0] == expected
