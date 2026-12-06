"""The execution row accepts every phase identifier the plan accepts, and one
function reads the clock for the whole `adlc` package.

`test_adlc_case_results.py` reads the source of `CLOCK_CALLS` and
`test_the_observed_instant_has_one_owner` from this module to build its
package-scan fixture, so both stay here.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from _repo import SRC_ROOT
from adlc import execution

# --- the one clock reader --------------------------------------------------------


#: Calls that would make a rendered timeline depend on when it was rendered.
#: Parsing a stated instant with `datetime.strptime` is not one of them: it
#: reads the record, not the clock.
CLOCK_CALLS = frozenset({"now", "utcnow", "today", "time", "monotonic", "perf_counter"})

#: The `adlc` package source directory.
PACKAGE = SRC_ROOT / "adlc"


def test_the_observed_instant_has_one_owner() -> None:
    """One function reads the clock for the whole package.

    Two readers would let two commands in one run state two different instants
    for the same act, and the record could not say which one is the truth.
    The reader is in `clock.py`, not in `state.py`, because the hook recorder
    must not pay for the import of `state`.
    """
    readers: list[str] = []
    for path in sorted(PACKAGE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            callee = node.func
            if (
                isinstance(callee, ast.Attribute)
                and callee.attr in CLOCK_CALLS
                and isinstance(callee.value, ast.Name)
                and callee.value.id == "datetime"
            ):
                readers.append(f"{path.name}:{node.lineno}")
    assert len(readers) == 1, f"the clock is read in more than one place: {readers}"
    assert readers[0].startswith("clock.py:"), readers


# --- one grammar for a phase identifier ------------------------------------------


@pytest.mark.parametrize(
    "phase",
    [
        "ph13-shared-config-in-the-adlc-allowlist",  # 40 characters
        "ph1-" + "a" * 60,  # 64 characters: the record's token bound
    ],
)
def test_the_phase_row_accepts_every_identifier_the_plan_accepts(
    phase: str,
) -> None:
    """adlc-control-plane D22: `phase start` refused
    `ph13-shared-config-in-the-adlc-allowlist`, a 40-character identifier the
    plan and the brief had already accepted, because the row kept a bound of
    its own. The row now accepts every plan identifier up to the 64-character
    bound: it adds no problem that a short token does not."""

    def problems(value: str) -> list[str]:
        return execution.problems(_phase_state(value))

    assert problems(phase) == problems("1")


def _phase_state(phase: str) -> dict[str, Any]:
    """A record with an open implement run and one open phase row."""
    return {
        "schema": 4,
        "history": [{"seq": 1, "stage": "specification"}],
        "execution": [
            {
                "seq": 2,
                "kind": "run",
                "stage": "implement",
                "tool": "claude-code",
                "started": "2026-08-27T12:00:00Z",
                "ended": None,
            },
            {
                "seq": 3,
                "kind": "phase",
                "phase": phase,
                "started": "2026-08-27T12:01:00Z",
                "ended": None,
            },
        ],
    }


def test_claude_project_key_encodes_dots_spaces_and_separators(tmp_path: Path) -> None:
    """ADLC keep-list item 2: Claude Code session usage attribution must match
    `~/.claude/projects/<key>` for checkouts whose paths contain dots, spaces,
    or underscores, where `replace('/', '-')` produced the wrong directory."""
    from adlc import runtime_identity

    checkout = tmp_path / ".orca.work" / "my feature_dir"
    checkout.mkdir(parents=True)
    resolved = checkout.resolve()
    key = runtime_identity.claude_project_key(checkout)
    assert key != str(resolved).replace("/", "-")
    assert "." not in key and " " not in key and "_" not in key and "/" not in key
    expected_transcript = (
        tmp_path
        / ".claude"
        / "projects"
        / key
        / "12345678-1234-1234-1234-1234567890ab.jsonl"
    )
    assert (
        runtime_identity.claude_transcript(
            checkout,
            {"CLAUDE_CODE_SESSION_ID": "12345678-1234-1234-1234-1234567890ab"},
            home=tmp_path,
        )
        == expected_transcript
    )
