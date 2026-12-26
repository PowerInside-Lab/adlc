"""The quota reader judges each harness and model by its own windows, never
skips a candidate without a reading, keeps no account identity, and reads
Orca once in one command.

AD-606 recorded heavy stages sent to harnesses with 1–2% of their quota left
while another had 95% or more. The reports below are invented; this module
is the one that the conftest fixture leaves on the real reader, which the
tests here point at the fake `orca`.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from _lifecycle_double import SLUG
from _orca_double import Fake

from adlc import (
    lead,
    policy,
    quota,
    stage_selection,
    state,
)

#: A reset instant in the year 2100 and one in 1970, in epoch milliseconds.
FUTURE = 4_102_444_800_000
PAST = 1_000

DISABLED = {"enabled": False, "spentPercent": 100, "balance": None}


def _window(used: float, resets: int | None = FUTURE) -> dict[str, Any]:
    return {"usedPercent": used, "windowMinutes": 10080, "resetsAt": resets}


def _bucket(name: str, used: float) -> dict[str, Any]:
    return {"id": name, "group": name.split("-")[0], **_window(used)}


@pytest.mark.parametrize(
    ("entry", "tool", "model", "at_cutoff"),
    [
        ({"weekly": _window(97)}, "claude-code", "claude-opus-5-5", False),
        ({"weekly": _window(98)}, "claude-code", "claude-opus-5-5", True),
        ({"weekly": _window(98, PAST)}, "claude-code", "claude-opus-5-5", False),
        (
            {"weekly": _window(98), "extraUsage": {"enabled": True, "balance": 5}},
            "codex",
            "gpt-6.1-sol",
            False,
        ),
        (
            {"weekly": _window(98), "extraUsage": {"enabled": True, "unlimited": True}},
            "codex",
            "gpt-6.1-sol",
            False,
        ),
        (
            {
                "weekly": _window(98),
                "extraUsage": {"enabled": True, "spentPercent": 50},
            },
            "codex",
            "gpt-6.1-sol",
            False,
        ),
        (
            {"weekly": _window(98), "extraUsage": DISABLED},
            "claude-code",
            "claude-opus-5-5",
            True,
        ),
        (
            {"weekly": _window(98), "extraUsage": {"enabled": True, "balance": None}},
            "codex",
            "gpt-6.1-sol",
            True,
        ),
        (
            {"weekly": _window(50), "fableWeekly": _window(99), "extraUsage": DISABLED},
            "claude-code",
            "claude-fable-5-2",
            True,
        ),
        (
            {"weekly": _window(50), "fableWeekly": _window(99), "extraUsage": DISABLED},
            "claude-code",
            "claude-opus-5-5",
            False,
        ),
        (
            {"buckets": [_bucket("gemini-weekly", 99), _bucket("3p-weekly", 10)]},
            "antigravity",
            "gemini-4-neon",
            True,
        ),
        (
            {"buckets": [_bucket("gemini-weekly", 99), _bucket("3p-weekly", 10)]},
            "antigravity",
            "claude-opus-5-5",
            False,
        ),
    ],
    ids=[
        "97-selected",
        "98-skipped",
        "98-past-reset",
        "98-positive-balance",
        "98-unlimited",
        "98-spent-50",
        "98-live-claude-values",
        "98-enabled-without-numbers",
        "fable-window-for-fable",
        "fable-window-not-for-opus",
        "gemini-buckets-for-gemini",
        "3p-buckets-for-claude",
    ],
)
def test_quota_cutoff_follows_the_window_of_each_model(
    entry: dict[str, Any], tool: str, model: str, at_cutoff: bool
) -> None:
    """AD-606: the cutoff is 98% used of an active window that applies to the
    model, unless the provider's extra usage is usable."""
    provider = quota.PROVIDERS[tool]
    reading = quota.parse({provider: {"status": "ok", **entry}})
    assert bool(reading.at_cutoff(tool, model)) is at_cutoff


def _on_path(directory: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    """The fake `orca` as the one on PATH, which the reader starts."""
    fake = Fake(directory, monkeypatch)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")
    return fake


def _account_list(limits: dict[str, Any] | None, **step: Any) -> dict[str, Any]:
    result = {} if limits is None else {"rateLimits": limits}
    return {"expect": ["account", "list"], "result": result, **step}


@pytest.mark.parametrize(
    "failure", ["error", "timeout", "no-rate-limits", "unavailable"]
)
def test_quota_missing_reading_is_never_at_the_cutoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """AD-606: a failed, slow, or empty report, and a provider whose status is
    not `ok`, give no reading, which never skips a candidate; a reading at the
    cutoff in the same report still does."""
    fake = _on_path(tmp_path, monkeypatch)
    limits = {
        "claude": {"status": "unavailable", "weekly": _window(99)},
        "codex": {"status": "ok", "weekly": _window(99)},
    }
    if failure == "error":
        fake.play(
            {**_account_list(limits), "ok": False, "error": {"code": "x"}, "exit": 1}
        )
    elif failure == "no-rate-limits":
        fake.play(_account_list(None))
    elif failure == "unavailable":
        fake.play(_account_list(limits))
    args = ["account", "list", "--json"]
    if failure == "timeout":
        # AD-678 and AD-679: a short deadline could kill the fake before it logged the call.
        timeout = subprocess.TimeoutExpired("orca", quota.QUOTA_SECONDS)
        with patch("subprocess.run", side_effect=timeout) as run:
            reading = quota.read()
        run.assert_called_once()
        assert list(run.call_args.args[0]) == [str(fake.executable), *args]
        assert run.call_args.kwargs["timeout"] > 0
    else:
        reading = quota.read()
        assert fake.calls() == [args]
    assert reading.at_cutoff("claude-code", "claude-opus-5-5") == ""
    assert reading.remaining("claude-code", "claude-opus-5-5") is None
    assert bool(reading.at_cutoff("codex", "gpt-6.1-sol")) is (failure == "unavailable")


def test_quota_reading_keeps_no_account_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report holds the account's address, identifiers, and provider
    error text beside the numbers; none of them reaches the reading or its
    line, which ADLC prints and records."""
    fake = _on_path(tmp_path, monkeypatch)
    secrets = ("user@example.test", "acct_invented_0001", "invented provider failure")
    limits = {
        "claude": {
            "status": "ok",
            "weekly": _window(99),
            "accountId": secrets[1],
            "usageMetadata": {"email": secrets[0]},
            "error": secrets[2],
        },
        "codex": {"status": "unavailable", "error": secrets[2]},
    }
    fake.play(
        {
            "expect": ["account", "list"],
            "result": {"rateLimits": limits, "claude": {"email": secrets[0]}},
        }
    )
    reading = quota.read()
    assert reading.at_cutoff("claude-code", "claude-opus-5-5")
    assert not any(secret in repr(reading) for secret in secrets)


def _reading(
    claude: float, codex: float, gemini: float, grok: float = 50
) -> quota.Reading:
    """Each provider's weekly window used to the given percentage; Claude's
    extra usage is disabled, as on 2026-12-08."""
    buckets = [
        _bucket(name, gemini) for name in ("gemini-weekly", "gemini-5h", "3p-weekly")
    ]
    return quota.parse(
        {
            "claude": {
                "status": "ok",
                "weekly": _window(claude),
                "extraUsage": DISABLED,
            },
            "codex": {"status": "ok", "weekly": _window(codex)},
            "antigravity": {"status": "ok", "buckets": buckets},
            "grok": {"status": "ok", "weekly": _window(grok)},
        }
    )


def test_critic_independence_survives_the_quota_order(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AD-606: a critic goes to the independent reviewer with the most quota
    left. A reviewer of a producer's provider is only the last choice and is
    not independent, and the selection holds with a `usage-limit` reason when
    every reviewer is at the cutoff. Without a reading the least-used reviewer of today is chosen."""
    table = policy.load(repo)
    ws = state.load(repo, SLUG)

    # The specification of the fixture is Claude Code's; Codex reviewed it.
    def review(reading: quota.Reading | None) -> str:
        chosen = stage_selection.select_stage(
            table, ws.state, "spec-review", reading=reading
        )
        if chosen is None:
            return stage_selection.selection_hold_reason(
                table, ws.state, "spec-review", reading=reading
            )
        return chosen.tool

    assert review(None) == "antigravity"
    # Claude Code has the most left but shares the producer's provider; Codex
    # has more left than the least-used Antigravity, while Grok is outside the
    # automatic reviewer pool unless explicitly selected.
    assert review(_reading(claude=1, codex=50, gemini=60, grok=10)) == "codex"
    held = review(_reading(claude=99, codex=99, gemini=99, grok=10))
    assert held.startswith("usage-limit: ")
    # The control step: only Codex is below the cutoff, and it is chosen.
    assert review(_reading(claude=1, codex=97, gemini=99, grok=10)) == "codex"
    # Explicit manual selection still admits Grok.
    explicit_state = {**ws.state, "runners": {"review": ["grok"]}}
    explicit_grok = stage_selection.select_stage(
        table, explicit_state, "spec-review", reading=_reading(claude=1, codex=99, gemini=99, grok=10)
    )
    assert explicit_grok is not None and explicit_grok.tool == "grok" and explicit_grok.independent
    # A repository model preference cannot make its actual provider independent.
    preference = {
        "tool": "antigravity",
        "model": "claude-sonnet-5-5",
        "effort": "medium",
    }
    reading = _reading(claude=1, codex=99, gemini=1, grok=98)
    before = ws.path.read_bytes()
    dependent = stage_selection.select_stage(
        table,
        ws.state,
        "spec-review",
        reading=reading,
        review_preference=preference,
    )
    assert dependent is not None and not dependent.independent
    assert ws.path.read_bytes() == before
    # Only independent Codex capacity changes in the permitted control.
    selected = stage_selection.select_stage(
        table,
        ws.state,
        "spec-review",
        reading=_reading(claude=1, codex=97, gemini=1, grok=98),
        review_preference=preference,
    )
    assert selected is not None and selected.tool == "codex" and selected.independent


def _pools(**used: float) -> dict[str, Any]:
    """Every pool's weekly window used to the given percentage; `gemini` and
    `third_party` are Antigravity's two buckets."""
    return {
        "claude": {"status": "ok", "weekly": _window(used["claude"]), "extraUsage": DISABLED},
        "codex": {"status": "ok", "weekly": _window(used["codex"])},
        "grok": {"status": "ok", "weekly": _window(used["grok"])},
        "antigravity": {
            "status": "ok",
            "buckets": [
                _bucket("gemini-weekly", used["gemini"]),
                _bucket("3p-weekly", used["third_party"]),
            ],
        },
    }


@pytest.mark.parametrize(
    ("cutoffs", "limits", "gemini_selected"),
    [
        ({}, True, True),
        ({"antigravity:gemini": 30}, True, False),
        ({"antigravity:gemini": 0}, False, False),
        ({}, False, True),
    ],
    ids=["control", "operator-cutoff", "block-without-reading", "control-without-reading"],
)
def test_ad634_an_operator_cutoff_keeps_every_lead_role_off_its_pool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cutoffs: dict[str, int],
    limits: bool,
    gemini_selected: bool,
) -> None:
    """ADLC keep-list items 3 and 7 (AD-634): the operator stopped automatic
    use of the Antigravity Gemini pool with 9% left, and ADLC 0.2.6 still
    chose it. With the operator's cutoff no Lead author, delegate, or critic
    runs a Gemini model, and Antigravity takes its third-party Claude route
    while that pool has a reading below its cutoff; a cutoff of 0 blocks the
    pool also without a reading. The controls change only the cutoff."""
    monkeypatch.setattr(stage_selection, "which", lambda command: f"/bin/{command}")
    reading = replace(
        quota.parse(
            _pools(claude=90, codex=90, grok=90, gemini=60, third_party=10)
            if limits
            else {}
        ),
        cutoffs=cutoffs,
    )
    table = policy.load(tmp_path)
    pairing = lead.select_pairing(tmp_path, {"slug": "demo"}, "ordinary", reading)
    roles = [pairing[role] for role in ("author", "delegate", "critic") if pairing[role]]
    providers = [table.provider_of(role["tool"], role["model"]) for role in roles]
    assert ("google" in providers) is gemini_selected, pairing
    if cutoffs.get("antigravity:gemini") == 30:
        assert pairing["author"] == {
            "tool": "antigravity",
            "model": "claude-sonnet-5-5",
            "effort": "high",
        }


def test_ad634_room_per_active_assignment_ranks_before_an_idle_spent_pool() -> None:
    """ADLC keep-list item 7 (AD-634): an idle pool with 9% left ranked before
    a pool with 64% left and one active session. Room before the cutoff,
    shared by the active assignments, now ranks first; without a complete
    reading, active work still ranks first."""
    reading = replace(
        quota.parse(_pools(claude=81, codex=36, grok=38, gemini=91, third_party=10)),
        active={"codex:weekly": 1},
    )
    pairs = [("antigravity", "gemini-4-neon"), ("codex", "gpt-6.1-sol")]
    assert reading.order(pairs)[0] == ("codex", "gpt-6.1-sol")
    partial = replace(quota.Reading(), active={"codex:weekly": 1})
    assert partial.order(pairs)[0] == ("antigravity", "gemini-4-neon")


def test_ad634_unreadable_operator_cutoffs_refuse_the_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 3 (AD-634): an operator's cutoff that is silently
    ignored would spend the pool it protects, so a malformed file refuses
    every quota reading; the control with a valid file reads it."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    path = quota.cutoffs_path()
    path.parent.mkdir(parents=True)
    path.write_text("cutoffs:\n  antigravity:gemni: 0\n", encoding="utf-8")
    with pytest.raises(state.StateError):
        quota.read()
    path.write_text("cutoffs:\n  antigravity:gemini: 0\n", encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path / "no-orca"))
    assert quota.read().at_cutoff("antigravity", "gemini-4-neon")

