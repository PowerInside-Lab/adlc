"""The remaining quota of each harness, read from Orca's account report.

`orca account list --json` answers `result.rateLimits`: one provider entry per
subscription, with the used percentage and the reset instant of each window.
A `Reading` keeps only what selection needs — the provider status, each
applicable window's used percentage and reset instant, and whether extra usage
is usable — because the same report holds the account's email address, its
account identifiers, and provider error text, and none of those may reach
ADLC's output or a committed record.

`references/model-policy.md`, section "Quota", states the rules: a harness and
model is at the cutoff when an active applicable window reaches its cutoff
(98% used, or the operator's cutoff of its pool) and, for the default, its
provider has no usable extra usage; a candidate without a reading never is,
unless the operator blocked its pool with a cutoff of 0. One command reads the
report once (`WorkerCoordinator.reading` in the driver), so a selection and
its re-validation judge the same numbers.

The operator's cutoffs are a fact of the operator's accounts, not of a
repository, so they live in the operator's configuration directory
(`cutoffs_path`), never in a committed file.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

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
#: The model group of each window that is not the whole subscription, which
#: names its pool in the operator's cutoffs (`claude-code:fable`).
_GROUPS = {
    "fableWeekly": "fable",
    "gemini-weekly": "gemini",
    "gemini-5h": "gemini",
    "3p-weekly": "claude",
    "3p-5h": "claude",
}
#: The pools an operator cutoff can name, most general first.
POOLS = (
    "all",
    *PROVIDERS,
    "claude-code:fable",
    "antigravity:gemini",
    "antigravity:claude",
)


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
    #: The operator's cutoff of each pool it names (`load_cutoffs`).
    cutoffs: Mapping[str, int] = field(default_factory=dict)

    def cutoff_of(self, tool: str, window: str) -> tuple[int, bool]:
        """The used percentage at which `window` of `tool` stops automatic
        selection, and whether the operator set it: the most specific pool
        the operator named, else the default."""
        group = _GROUPS.get(window, "")
        for pool in (f"{tool}:{group}" if group else "", tool, "all"):
            if pool in self.cutoffs:
                return self.cutoffs[pool], True
        return CUTOFF, False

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
        room = {pair: self.headroom(*pair) for pair in candidates}
        complete = all(value is not None for value in room.values())
        return sorted(
            candidates,
            key=lambda pair: (
                # A pool's room before its cutoff is shared by the work that
                # already runs on it: an idle pool with 9% left must not win
                # over one with 64% left and one active session.
                -(room[pair] or 0) / (self.load(*pair) + 1)
                if complete
                else self.load(*pair),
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
        return self._active_windows(tool, windows_of(tool, model))

    def _active_windows(self, tool: str, windows: Iterable[str]) -> dict[str, float]:
        entry = self.entries.get(tool)
        if entry is None or not entry.ok:
            return {}
        return {
            name: window.used
            for name in windows
            if (window := entry.windows.get(name)) is not None
            and (window.resets_at is None or window.resets_at > self.taken)
        }

    def remaining(self, tool: str, model: str) -> float | None:
        """100 minus the highest used percentage of the active applicable
        windows, or None when there is no reading."""
        active = self._active(tool, model)
        return 100 - max(active.values()) if active else None

    def headroom(self, tool: str, model: str) -> float | None:
        """The percentage left before the nearest cutoff of the active
        applicable windows, at least 0, or None when there is no reading."""
        active = self._active(tool, model)
        if not active:
            return None
        return max(
            0.0,
            min(self.cutoff_of(tool, name)[0] - used for name, used in active.items()),
        )

    def at_cutoff(self, tool: str, model: str) -> str:
        """The window that puts `model` on `tool` at the cutoff, such as
        `weekly 99% used`; empty when it is not at the cutoff.

        The default cutoff yields to usable extra usage; an operator's cutoff
        does not, and its 0 blocks the pool also without a reading."""
        return self._over(tool, windows_of(tool, model))

    def _over(self, tool: str, windows: tuple[str, ...]) -> str:
        for name in windows:
            if self.cutoff_of(tool, name) == (0, True):
                return f"{name} blocked by the operator"
        active = self._active_windows(tool, windows)
        extra = bool(active) and self.entries[tool].usable_extra
        over = [
            (used, name, cutoff, chosen)
            for name, used in active.items()
            for cutoff, chosen in (self.cutoff_of(tool, name),)
            if used >= cutoff and (chosen or not extra)
        ]
        if not over:
            return ""
        used, name, cutoff, chosen = max(over)
        return f"{name} {used:g}% used" + (
            f" (operator cutoff {cutoff}%)" if chosen else ""
        )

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

    def report(self) -> list[str]:
        """One line per pool for `./adlc quota`: each active window's used
        percentage and reset in Toronto, the cutoff and its source, the
        active assignments, and whether automatic selection skips the pool."""
        zone = ZoneInfo("America/Toronto")
        lines = []
        for pool, (tool, windows) in _REPORTED.items():
            entry = self.entries.get(tool)
            shown = [
                f"{name} {used:g}% used"
                + (
                    f" (resets {datetime.fromtimestamp(resets / 1000, zone):%b %d %H:%M})"
                    if (resets := entry.windows[name].resets_at) is not None
                    else ""
                )
                for name, used in self._active_windows(tool, windows).items()
                if entry
            ]
            cutoff, chosen = self.cutoff_of(tool, windows[-1])
            active = max(
                ((self.active or {}).get(f"{tool}:{name}", 0) for name in windows),
                default=0,
            )
            over = self._over(tool, windows)
            lines.append(
                f"{pool}: {', '.join(shown) or 'no reading'}; cutoff {cutoff}% "
                f"({'operator' if chosen else 'default'}); {active} active; "
                + (f"skipped ({over})" if over else "selectable")
            )
        return lines


#: The pools `Reading.report` prints, with the windows of each.
_REPORTED = {
    "codex": ("codex", ("session", "weekly")),
    "claude-code": ("claude-code", ("session", "weekly")),
    "claude-code:fable": ("claude-code", ("fableWeekly",)),
    "grok": ("grok", ("session", "weekly")),
    "antigravity:gemini": ("antigravity", _BUCKETS["gemini-"]),
    "antigravity:claude": ("antigravity", _BUCKETS["claude-"]),
}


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
    `QUOTA_SECONDS`, or answers without `rateLimits`; either one carries the
    operator's cutoffs, so a blocked pool stays blocked without a report."""
    cutoffs = load_cutoffs()
    try:
        limits = orca_cli.Orca(timeout=QUOTA_SECONDS).rate_limits()
    except (orca_cli.OrcaError, StateError, OSError):
        return Reading(cutoffs=cutoffs)
    return replace(parse(limits), cutoffs=cutoffs)


def cutoffs_path() -> Path:
    """The operator's quota cutoffs, beside the operator's other ADLC
    configuration (`spending.configured_budget`)."""
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "adlc" / "quota.yml"


def load_cutoffs() -> dict[str, int]:
    """The operator's cutoff of each pool; {} without the file.

    A file that cannot be read refuses: an operator's limit that is silently
    ignored would spend the pool it protects."""
    path = cutoffs_path()
    try:
        body = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        raise StateError(
            f"the operator quota cutoffs are unreadable: {path} ({error})",
            f"repair or delete {path}",
        ) from None
    cutoffs = (body or {}).get("cutoffs") if isinstance(body, dict) else None
    problems = (
        ["`cutoffs` must be a map"]
        if not isinstance(cutoffs, dict)
        else [
            f"`{pool}` is not one of {', '.join(POOLS)}"
            for pool in cutoffs
            if pool not in POOLS
        ]
        + [
            f"`{pool}` must be a whole percentage from 0 to 100"
            for pool, value in cutoffs.items()
            if type(value) is not int or not 0 <= value <= 100
        ]
    )
    if problems:
        raise StateError(
            f"the operator quota cutoffs in {path} are malformed: "
            + "; ".join(problems),
            f"repair or delete {path}",
        )
    return dict(cutoffs)


def save_cutoffs(cutoffs: Mapping[str, int]) -> Path:
    """Write the operator's cutoffs; the file is removed when none remains."""
    from adlc import workspace

    path = cutoffs_path()
    if not cutoffs:
        path.unlink(missing_ok=True)
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    workspace.write_text_atomically(
        path,
        "# The operator's quota cutoffs: written by `./adlc quota cutoff`.\n"
        + yaml.safe_dump(
            {"cutoffs": {pool: cutoffs[pool] for pool in POOLS if pool in cutoffs}},
            sort_keys=False,
        ),
    )
    return path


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
