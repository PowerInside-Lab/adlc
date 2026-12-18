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


def test_route_answers_and_done_when_respect_sibling_section_boundaries() -> None:
    """Keep-list item 6: relaxed headings and numbered lists do not borrow items
    from sibling sections."""
    assert stops.done_when_items("### Done when\n\n### Risks\n- Unrelated bullet.\n") == 0
    assert stops.done_when_items("### Done when\n1. Verified item.\n\n### Risks\n- Other.\n") == 1
    with pytest.raises(stops.StateError):
        stops.route_answers(
            "#### Route answers\n"
            "1. Changes a rule of the product: no.\n\n"
            "#### Other\n"
            "2. Contains a design decision: no.\n"
        )
    parsed = stops.route_answers(
        "#### Route answers\n"
        "1. Changes a rule of the product: no.\n"
        "2. Contains a design decision: yes -- explicit check provenance.\n"
    )
    assert parsed == {
        "product_rule": {"answer": False},
        "design_decision": {"answer": True, "named": "explicit check provenance"},
    }
