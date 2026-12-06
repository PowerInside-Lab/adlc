"""The test selection never skips the suite that a change reaches."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from _repo import write_fixture_test_map
from adlc import affected


@pytest.mark.parametrize(
    "paths,group",
    [
        (["packages/adlc/src/adlc/verify.py"], "adlc"),
        (["backend/services/trackers.py"], "application"),
        (
            [
                "backend/services/trackers.py",
                "packages/adlc/src/adlc/verify.py",
            ],
            "mixed",
        ),
        (["Makefile"], "mixed"),
        (["requirements-dev.txt"], "mixed"),
    ],
)
def test_full_mode_selects_the_group_without_reading_reachability(
    paths: list[str], group: str, tmp_path: Path
) -> None:
    write_fixture_test_map(tmp_path)
    with mock.patch.object(
        affected.reach, "select", side_effect=AssertionError("full mode read map")
    ):
        decision = affected.classify(paths, root=tmp_path, mode="full")
    assert decision.test_group == group
