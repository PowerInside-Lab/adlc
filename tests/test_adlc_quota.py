"""The quota reader judges each harness and model by its own windows, never
skips a candidate without a reading, keeps no account identity, and reads
Orca once in one command.

AD-606 recorded heavy stages sent to harnesses with 1–2% of their quota left
while another had 95% or more. The reports below are invented; this module
is the one that the conftest fixture leaves on the real reader, which every
test here points at the fake `orca`.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from _coordination_double import SLUG, _adlc
from _orca_double import Fake

from adlc import (
    collector,
    control,
    coordination,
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
    shown = repr(reading) + reading.text(
        [("claude-code", "claude-opus-5-5"), ("codex", "gpt-6.1-sol")]
    )
    assert not any(secret in shown for secret in secrets)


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


def _plan_next(
    repo: Path, monkeypatch: pytest.MonkeyPatch, reading: quota.Reading
) -> None:
    """The fixture feature, approved, with the plan next on its automatic
    build Claude Code, and `reading` as every command's quota."""
    monkeypatch.setattr(quota, "read", lambda: reading)
    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0


@pytest.mark.parametrize(
    "provenance", ["automatic", "start --build", "runner override", "stage choice"]
)
def test_author_moves_off_an_automatic_harness_at_the_cutoff(
    repo: Path, monkeypatch: pytest.MonkeyPatch, provenance: str
) -> None:
    """AD-606: a heavy stage went to a harness with 1–2% left while another had
    95% or more. An automatic author at the cutoff launches on the harness
    with the most quota left, and the record keeps no exclusion; the
    operator's build, before or after the first `begin`, and an exact stage
    choice launch also at the cutoff."""
    _plan_next(repo, monkeypatch, _reading(claude=99, codex=12, gemini=55))
    ws = state.load(repo, SLUG)
    if provenance == "start --build":
        path = ws.directory / coordination.STATE_FILE
        saved = coordination.DriverState.load(path, SLUG, str(repo))
        saved.start = {"build": "claude-code", "build_source": "explicit --build"}
        saved.save(path)
    elif provenance == "runner override":
        control.set_runners(ws, state.now(), build="claude-code")
    elif provenance == "stage choice":
        control.set_runners(
            ws,
            state.now(),
            stage="plan",
            harness="claude-code",
            model="claude-opus-5-5",
            effort="xhigh",
        )
    state.save(ws)
    answer = coordination.next_assignment(repo, SLUG)
    assert answer["action"] == "start", answer
    moved = provenance == "automatic"
    assert answer["tool"] == ("codex" if moved else "claude-code")
    assert "codex 88% left" in answer["quota"]
    assert not state.load(repo, SLUG).state["runners"].get("excluded")


@pytest.mark.parametrize("codex", [98, 97])
def test_every_automatic_author_at_the_cutoff_holds(
    repo: Path, monkeypatch: pytest.MonkeyPatch, codex: float
) -> None:
    """AD-606: with every automatic build harness at the cutoff the driver
    selects no worker and holds with a `usage-limit` reason; the control step
    leaves one harness below the cutoff, and the plan starts on it."""
    _plan_next(repo, monkeypatch, _reading(claude=99, codex=codex, gemini=99))
    answer = coordination.next_assignment(repo, SLUG)
    if codex >= quota.CUTOFF:
        assert answer["action"] == "held"
        assert answer["reason"].startswith("usage-limit: ")
        assert "tool" not in answer
    else:
        assert (answer["action"], answer["tool"]) == ("start", "codex")


@pytest.mark.parametrize("worker", ["specification", "present", "delivery"])
def test_specification_presenter_and_delivery_move_off_the_cutoff(
    repo: Path, monkeypatch: pytest.MonkeyPatch, worker: str
) -> None:
    """AD-606: the specification keeps its assessed need on the harness it
    moves to, and the presenter and the delivery worker move the same way."""
    monkeypatch.setattr(quota, "read", lambda: _reading(claude=99, codex=12, gemini=55))
    table = policy.load(repo)
    ws = state.load(repo, SLUG)
    if worker == "specification":
        ws.state["runners"]["specification"] = {
            "tool": "claude-code",
            "model": "claude-fable-5-2",
            "effort": "high",
            "need": "substantial",
            "source": "assessment",
        }
        chosen = stage_selection.select_stage(
            table, ws.state, "specification", reading=quota.read()
        )
        assert chosen and (chosen.tool, chosen.need) == ("codex", "substantial")
        assert (
            chosen.model == table.specification_candidate("codex", "substantial").model
        )
        return
    chosen = stage_selection.selection_at(
        table,
        ws.state,
        worker,
        "light" if worker == "present" else "build",
        "claude-code",
        reading=quota.read(),
    )
    assert chosen and chosen.tool == "codex"
    assert (
        chosen.model
        == table.candidate("codex", chosen.stage_class, chosen.complexity).model
    )


def test_critic_independence_survives_the_quota_order(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AD-606: a critic goes to the independent reviewer with the most quota
    left, never to a reviewer of a producer's provider, and holds with a
    `usage-limit` reason when every independent reviewer is at the cutoff.
    Without a reading the least-used reviewer of today is chosen."""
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
    held = review(_reading(claude=1, codex=99, gemini=99, grok=10))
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
    assert (
        stage_selection.select_stage(
            table,
            ws.state,
            "spec-review",
            reading=reading,
            review_preference=preference,
        )
        is None
    )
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


def _harnesses_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every harness executable is found, so the start judges all three."""
    which = coordination.shutil.which
    commands = {h.command for h in policy.load(Path.cwd()).harnesses.values()}
    monkeypatch.setattr(
        coordination.shutil,
        "which",
        lambda command, *args, **kwargs: (
            command if command in commands else which(command, *args, **kwargs)
        ),
    )


@pytest.mark.parametrize(
    ("used", "chosen"),
    [
        ({"claude": 50, "codex": 12, "gemini": 55}, "codex"),
        ({"claude": 40, "codex": 40, "gemini": 40}, "claude-code"),
        ({"claude": 40, "codex": 99, "gemini": 40}, "claude-code"),
        ({"claude": 50, "codex": 12}, "claude-code"),
    ],
    ids=["most-left", "equal-least-used", "equal-policy-order", "no-reading"],
)
def test_start_build_prefers_the_most_remaining_quota(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    used: dict[str, float],
    chosen: str,
) -> None:
    """AD-606: a feature without `--build` starts on the build harness with
    the most quota left; equal quota goes to the least used of the last ten
    features, then to the policy order, and a harness without a reading
    restores the rotation of today."""
    _harnesses_installed(monkeypatch)
    # One earlier feature built on Codex, so the rotation alone avoids it.
    earlier = tmp_path / "docs/features/earlier/adlc.yml"
    earlier.parent.mkdir(parents=True)
    earlier.write_text(
        "slug: earlier\ncreated: '2026-12-01T00:00:00Z'\nrunners: {build: codex}\n"
    )
    limits = {
        "claude": {"status": "ok", "weekly": _window(used["claude"])},
        "codex": {"status": "ok", "weekly": _window(used["codex"])},
    }
    if "gemini" in used:
        limits["antigravity"] = {
            "status": "ok",
            "buckets": [_bucket("gemini-weekly", used["gemini"])],
        }
    tool, counts, reason, text = coordination.choose_start_build(
        tmp_path, "new-thing", policy.load(tmp_path), quota.parse(limits)
    )
    assert (tool, counts["codex"]) == (chosen, 1)
    assert ("most remaining quota" in reason) is ("gemini" in used)
    assert ("antigravity unavailable" in text) is ("gemini" not in used)


def test_a_start_reads_the_quota_once_and_records_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AD-606: the start reads Orca once for its build and its new
    coordinator, prints one quota line, and saves the quota of each build
    harness in the source that the start decision records."""
    from test_adlc_coordination import StartOrca, start_fixture

    reads: list[quota.Reading] = []
    reading = _reading(claude=99, codex=12, gemini=55)
    monkeypatch.setattr(quota, "read", lambda: reads.append(reading) or reading)
    _harnesses_installed(monkeypatch)
    fake = StartOrca(tmp_path)
    code, out = start_fixture(fake, title="New thing", description="Request.")
    assert code == 0
    assert len(reads) == 1
    assert len([line for line in out.splitlines() if " quota: " in line]) == 1
    saved = coordination.DriverState.load(
        fake.path / "docs/features/new-thing" / coordination.STATE_FILE,
        "new-thing",
        str(fake.path),
    )
    assert saved.start["build"] == "codex"
    for left in ("codex 88% left", "antigravity 45% left", "claude-code 1% left"):
        assert left in saved.start["build_source"]


@pytest.mark.parametrize(
    ("gemini_used", "expected_action"),
    [(99, "held"), (20, "start")],
    ids=["remaining-installed-at-cutoff", "remaining-installed-below-cutoff"],
)
def test_ad608_quota_fallback_skips_uninstalled_build_harnesses(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    gemini_used: float,
    expected_action: str,
) -> None:
    """ADLC keep-list items 3 and 5 (AD-608): when the automatic build harness
    hits the 98% cutoff and another policy build harness is uninstalled (and
    therefore absent from the quota report), automatic selection skips the
    uninstalled executable: holding when the remaining installed harness is also
    at the cutoff, and moving to the installed harness when it has quota."""
    monkeypatch.setattr(
        stage_selection,
        "which",
        lambda cmd: f"/fixture/bin/{cmd}" if cmd in ("claude", "agy") else None,
    )
    reading = quota.parse(
        {
            "claude": {"status": "ok", "weekly": _window(99), "extraUsage": DISABLED},
            "antigravity": {
                "status": "ok",
                "buckets": [
                    _bucket("gemini-weekly", gemini_used),
                    _bucket("gemini-5h", gemini_used),
                ],
            },
        }
    )
    _plan_next(repo, monkeypatch, reading)
    answer = coordination.next_assignment(repo, SLUG)
    assert answer["action"] == expected_action, answer
    if expected_action == "held":
        assert "tool" not in answer
    else:
        assert answer["tool"] == "antigravity"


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


def test_the_stronger_executor_uses_no_further_quota_window(repo: Path) -> None:
    """Keep-list 3: the selection judged the windows of the Opus cell only, so
    a promotion to Fable would spend a pool that the operator can have blocked."""
    table = policy.load(repo)
    for model, effort, stronger in (
        ("claude-opus-5-5", "medium", ("claude-opus-5-6", "medium")),
        ("claude-opus-5-6", "medium", ("claude-opus-5-6", "high")),
        ("claude-opus-5-6", "max", None),
    ):
        assert coordination._stronger(table, "claude-code", model, effort) == stronger


@pytest.mark.parametrize("blocked", [False, True])
def test_an_open_fable_session_yields_when_its_own_pool_is_blocked(
    repo: Path, monkeypatch: pytest.MonkeyPatch, blocked: bool
) -> None:
    """Keep-list 3: the resolve cell names Opus, whose windows are free, while
    the saved author's open session spends the Fable pool."""
    from test_adlc_coordination import context

    session = "0b0f7c1e-5d0a-4c57-9d6e-2f8f6f1c9a11"
    ctx = context(repo)
    monkeypatch.setattr(
        ctx,
        "_reading",
        quota.Reading(cutoffs={"claude-code:fable": 0} if blocked else {}),
    )
    monkeypatch.setattr(ctx, "open_author_terminal", lambda author: "term_author")
    monkeypatch.setattr(
        collector, "context_log", lambda *args, **kwargs: collector.ContextLog((), 0)
    )
    monkeypatch.setattr(
        collector, "context_check", lambda *args: {"decision": collector.CONTINUE}
    )
    monkeypatch.setattr(collector, "context_text", lambda check: "")
    ctx.driver.authors["plan"] = {
        "tool": "claude-code",
        "model": "claude-fable-5-2",
        "effort": "medium",
        "session": session,
        "terminal": "term_author",
    }
    chosen = stage_selection.Selection(
        stage="resolve",
        stage_class="build",
        tool="claude-code",
        model="claude-opus-5-6",
        effort="medium",
    )
    selected, _argv, terminal, _reason = ctx.author_launch(
        state.load(repo, SLUG), "plan", resolve=(chosen, "resolve-key")
    )
    assert (selected.model, terminal) == (
        ("claude-opus-5-6", "") if blocked else ("claude-fable-5-2", "term_author")
    )
