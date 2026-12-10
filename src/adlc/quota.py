"""The remaining quota of each harness, read from Orca's account report.

`orca account list --json` answers `result.rateLimits`: one provider entry per
subscription, with the used percentage and the reset instant of each window.
A `Reading` keeps only what selection needs — the provider status, each
applicable window's used percentage and reset instant, and whether extra usage
is usable — because the same report holds the account's email address, its
account identifiers, and provider error text, and none of those may reach
ADLC's output or a committed record.

`references/model-policy.md`, section "Quota", states the rules: a harness and
model is at the cutoff when an active applicable window reports 98% used or
more and its provider has no usable extra usage, and a candidate without a
reading never is. One command reads the report once (`WorkerCoordinator.reading`
in the driver), so a selection and its re-validation judge the same numbers.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from adlc import orca_cli
from adlc.state import StateError

#: The time limit of the report: about 14 times the 0.35 s it took on
#: 2026-12-08, so a hung `orca` delays a selection by at most this much.
QUOTA_SECONDS = 5.0
#: The used percentage at which a window stops automatic selection (AD-606).
CUTOFF = 98

#: The report's provider entry of each harness; a chooser such as `jev` has none.
PROVIDERS = {
    "claude-code": "claude",
    "codex": "codex",
    "antigravity": "antigravity",
    "grok": "grok",
}
#: Antigravity's buckets of each model group, by model prefix: its top-level
#: `session` and `weekly` repeat the Gemini buckets, so only buckets count.
_BUCKETS = {
    "gemini-": ("gemini-weekly", "gemini-5h"),
    "claude-": ("3p-weekly", "3p-5h"),
}
#: The top-level windows of the other providers.
_WINDOWS = ("session", "weekly", "fableWeekly")


def windows_of(tool: str, model: str) -> tuple[str, ...]:
    """The windows of the report that apply to `model` on `tool`."""
    if tool == "antigravity":
        return next(
            (names for prefix, names in _BUCKETS.items() if model.startswith(prefix)),
            (),
        )
    if tool not in PROVIDERS:
        return ()
    fable = tool == "claude-code" and model.startswith("claude-fable-")
    return ("session", "weekly", *(("fableWeekly",) if fable else ()))


@dataclass(frozen=True)
class Window:
    used: float
    #: Epoch milliseconds, or None when the report leaves it unset.
    resets_at: float | None


@dataclass(frozen=True)
class Entry:
    """One provider entry: its status, its windows, and its extra usage."""

    ok: bool
    windows: Mapping[str, Window]
    usable_extra: bool


@dataclass(frozen=True)
class Reading:
    """The report of one instant; an empty one is no reading for every harness."""

    entries: Mapping[str, Entry] = field(default_factory=dict)
    #: Epoch milliseconds of the read, which decides whether a window is active.
    taken: float = field(default_factory=lambda: time.time() * 1000)
    active: Mapping[str, int] | None = None

    def load(self, tool: str, model: str) -> int:
        return max(
            (
                (self.active or {}).get(f"{tool}:{window}", 0)
                for window in windows_of(tool, model)
            ),
            default=0,
        )

    def order(
        self,
        pairs: Iterable[tuple[str, str]],
        *,
        used: Mapping[str, int] | None = None,
        preferred: str = "",
    ) -> list[tuple[str, str]]:
        """Compare active work before the existing quota and rotation order.

        A missing reading keeps quota out of the comparison for every candidate;
        it supplies no guessed capacity. Stable sorting preserves policy ties.
        """
        candidates = list(pairs)
        left = {pair: self.remaining(*pair) for pair in candidates}
        complete = all(value is not None for value in left.values())
        return sorted(
            candidates,
            key=lambda pair: (
                self.load(*pair),
                -(left[pair] or 0) if complete else 0,
                pair[0] != preferred if preferred else False,
                (used or {}).get(pair[0], 0),
            ),
        )

    def facts(self, tool: str, model: str) -> dict[str, Any]:
        entry = self.entries.get(tool)
        return {
            "subscription": PROVIDERS.get(tool, tool),
            "model": model,
            "windows": {
                name: asdict(entry.windows[name])
                if entry and entry.ok and name in entry.windows
                else None
                for name in windows_of(tool, model)
            },
            "active_assignments": {
                name: (self.active or {}).get(f"{tool}:{name}", 0)
                for name in windows_of(tool, model)
            }
            if self.active is not None
            else None,
        }

    def _active(self, tool: str, model: str) -> dict[str, float]:
        """Used percentage by window, for the active applicable windows; empty
        when `model` on `tool` has no reading."""
        entry = self.entries.get(tool)
        if entry is None or not entry.ok:
            return {}
        return {
            name: window.used
            for name in windows_of(tool, model)
            if (window := entry.windows.get(name)) is not None
            and (window.resets_at is None or window.resets_at > self.taken)
        }

    def remaining(self, tool: str, model: str) -> float | None:
        """100 minus the highest used percentage of the active applicable
        windows, or None when there is no reading."""
        active = self._active(tool, model)
        return 100 - max(active.values()) if active else None

    def at_cutoff(self, tool: str, model: str) -> str:
        """The window that puts `model` on `tool` at the cutoff, such as
        `weekly 99% used`; empty when it is not at the cutoff."""
        active = self._active(tool, model)
        if not active or self.entries[tool].usable_extra:
            return ""
        name, used = max(active.items(), key=lambda item: item[1])
        return f"{name} {used:g}% used" if used >= CUTOFF else ""

    def text(self, pairs: Iterable[tuple[str, str]]) -> str:
        """One line naming the remaining quota of each harness and model."""
        parts: list[str] = []
        missing = False
        for tool, model in dict.fromkeys(pairs):
            left = self.remaining(tool, model)
            if left is None:
                missing = True
                parts.append(f"{tool} unavailable")
                continue
            over = self.at_cutoff(tool, model)
            parts.append(
                f"{tool} {left:g}% left" + (f" (at the cutoff: {over})" if over else "")
            )
        if all(part.endswith(" unavailable") for part in parts):
            return "quota: unavailable; the policy order and the rotation apply"
        suffix = "; the policy order and the rotation apply" if missing else ""
        return "quota: " + ", ".join(parts) + suffix


def with_active(root: Path, reading: Reading) -> Reading:
    from adlc import lead

    counts: dict[str, int] = {}
    for tool, model in lead.active_assignments(root):
        for window in windows_of(tool, model):
            key = f"{tool}:{window}"
            counts[key] = counts.get(key, 0) + 1
    return replace(reading, active=counts)


def read() -> Reading:
    """The report now, or no reading when `orca` is missing, fails, exceeds
    `QUOTA_SECONDS`, or answers without `rateLimits`."""
    try:
        limits = orca_cli.Orca(timeout=QUOTA_SECONDS).rate_limits()
    except (orca_cli.OrcaError, StateError, OSError):
        return Reading()
    return parse(limits)


def parse(limits: Mapping[str, Any]) -> Reading:
    """The fields of the terms from `rateLimits`; every other field is dropped."""
    entries: dict[str, Entry] = {}
    for tool, provider in PROVIDERS.items():
        raw = limits.get(provider)
        if not isinstance(raw, dict):
            continue
        if tool == "antigravity":
            known = {name for names in _BUCKETS.values() for name in names}
            sources = [
                (bucket.get("id"), bucket)
                for bucket in raw.get("buckets") or []
                if isinstance(bucket, dict)
            ]
        else:
            known = set(_WINDOWS)
            sources = [(name, raw.get(name)) for name in _WINDOWS]
        windows = {
            str(name): window
            for name, value in sources
            if name in known and (window := _window(value)) is not None
        }
        entries[tool] = Entry(
            raw.get("status") == "ok", windows, _usable_extra(raw.get("extraUsage"))
        )
    return Reading(entries)


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _window(value: Any) -> Window | None:
    if not isinstance(value, dict) or not _number(value.get("usedPercent")):
        return None
    resets = value.get("resetsAt")
    return Window(
        float(value["usedPercent"]), float(resets) if _number(resets) else None
    )


def _usable_extra(value: Any) -> bool:
    """Enabled, and unlimited, or spent below the cutoff, or with a positive
    balance; a missing, null, or boolean number counts as neither, because the
    live Codex entry omits `spentPercent` and the live Claude entry sets
    `balance` to null."""
    if not isinstance(value, dict) or value.get("enabled") is not True:
        return False
    spent, balance = value.get("spentPercent"), value.get("balance")
    return (
        value.get("unlimited") is True
        or (_number(spent) and spent < CUTOFF)
        or (_number(balance) and balance > 0)
    )
