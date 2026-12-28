"""The bounds of the delivery check, and the batch run of the default branch.

Project configuration and the test map own the batch settings and smoke lists.

`./adlc regression run|status` owns the batch run: the full regression, the
slow tier included, at one commit of the default branch, after delivery.
`start_full_run` starts it through the batch script after a merge that the
operator answered with `go --full-run`.
Each attempt is one JSON line in the note of its commit on `NOTES_REF`, in the
order the attempts were written: a note is pinned to its commit, needs no
commit on the default branch, and reads with Git alone after a fetch. The
delivery prints these records to a worker that holds the operator's authority,
and anybody who can push to origin can write a note, so a record holds only
closed-vocabulary words, counts, hashes, instants, validated node IDs, and one
address. A note that holds anything else makes its commit's results
unreadable, never empty.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from adlc import (
    affected,
    clock,
    config,
    execution,
    heavy_run,
    reach,
    state,
    verify,
    workspace,
)
from adlc.state import StateError

REGRESSION_PATH = config.TEST_MAP_PATH.as_posix()

#: The suite each smoke list belongs to, by the key the file uses: the test
#: group word `application` names the unit suite.
SMOKE_SUITES: dict[str, str] = {"adlc": "adlc", "application": "unit"}


_NUMBERS = ("batch_features",)
#: The setting of the evening condition of `reminder`: an hour of the day.
_HOUR = "evening_hour"
#: The zone of the evening condition and of the date that the reminder prints:
#: the operator reads the merge question there.
REMINDER_ZONE = ZoneInfo("America/Toronto")

#: The attempt records, as this repository holds them: origin's records after
#: a publication, and the attempts no publication has delivered yet.
NOTES_REF = "refs/notes/adlc-regression"
#: Origin's records as the last fetch read them.
ORIGIN_NOTES_REF = "refs/notes/origin/adlc-regression"
#: The ref a publication builds its union on, so the local records change in
#: one step and a stopped command loses no record.
_PUBLISH_REF = "refs/notes/adlc-regression-publish"

#: The result words that conclude a commit: it never gets another attempt.
CONCLUDED = ("passed", "failed")
SUITE_STATES = ("finished", "unfinished")
#: Historical and configured deferred suite name pattern in Git notes.
_BROWSER_SUITE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")


def _final_suite_entries(root: Path) -> tuple[tuple[str, str], ...]:
    """`(configured_check_name, note_suite_name)` for each `scope: final` check,
    preserving distinct note keys that match `_BROWSER_SUITE_NAME`."""
    entries: list[tuple[str, str]] = []
    used: set[str] = set()
    for raw_name in verify.final_check_names(root, include_disabled=True):
        stripped = raw_name.removeprefix("browser-")
        candidate = re.sub(r"[^a-z0-9_-]+", "-", stripped.lower()).strip("-_") or "suite"
        if not candidate[0].isalnum():
            candidate = f"s-{candidate}"
        if candidate in used:
            full = re.sub(r"[^a-z0-9_-]+", "-", raw_name.lower()).strip("-_") or "suite"
            if not full[0].isalnum():
                full = f"s-{full}"
            candidate = full
        base = candidate
        suffix = 2
        while candidate in used:
            candidate = f"{base}-{suffix}"
            suffix += 1
        used.add(candidate)
        entries.append((raw_name, candidate))
    return tuple(entries)


def browser_suites(root: Path) -> tuple[str, ...]:
    """The configured `scope: final` command check suite note keys for `root`."""
    return tuple(suite_key for _, suite_key in _final_suite_entries(root))
#: A browser suite either started and ended (`finished`, with its counts) or
#: stopped on a prerequisite before it started (`not-run`, with its reason).
BROWSER_STATES = ("finished", "not-run")
#: A suite's count words: the recorder's case outcomes, and `pending` for a
#: collected case that has no outcome.
COUNT_WORDS = ("passed", "failed", "error", "skipped", "xfailed", "xpassed", "pending")
#: The suites of the opt-in slow tier: its ADLC cases and its integration
#: modules, which the batch run selects after the ordinary suites, each named
#: by the ordinary suite whose modules hold it. The tier has no unit case.
SLOW_SUITES = ("adlc-slow", "integration-slow")
#: The tiers an attempt recorded before `SLOW_SUITES` deselected by rule. The
#: notes ref still holds such records, which state that the slow tier did not
#: run; a later attempt names no tier here.
NOT_RUN = ("slow",)
_STATIC_EXCLUSION = "batch regression excludes static checks"
# Configured names need not be valid browser suite keys. Keep their spelling
# distinct without allowing line breaks or free-form text from a remote note.
_CHECK_NAME = re.compile(r"(?:[A-Za-z0-9._~-]|%[A-F0-9]{2})+")
#: Origin's records can move between the fetch and the push: two runs at
#: other commits can each publish once while this one publishes.
PUBLISH_TRIES = 3
#: The noted commits `status` lists, newest first.
STATUS_COMMITS = 10
#: The failed node IDs one printed line names; the record holds every one.
SHOWN_FAILURES = 20

_RECORD_KEYS = {
    "commit",
    "result",
    "started",
    "finished",
    "address",
    "suites",
    "not_run",
}
_SUITE_KEYS = {"state", "counts", "failed"}
#: An attempt recorded before browser coverage has no `browser` key, and the
#: notes ref still holds such lines for earlier commits of `main`.
_BROWSER_RECORD_KEY = "browser"
_BROWSER_KEYS = {"state", "counts", "reason"}
#: A reason is one line of the closed set of characters of ADLC's own deferral
#: texts and of the suite's fixed prerequisite texts: no credential, URL query,
#: or response body can fit a record through it.
_BROWSER_REASON = re.compile(r"[A-Za-z0-9 .,;:()/_'-]+")
#: A GitHub Actions run, or a host name.
_ADDRESS = re.compile(
    r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+"
    r"/actions/runs/[0-9]+|[A-Za-z0-9][A-Za-z0-9.-]{0,252}"
)


@dataclass(frozen=True)
class Settings:
    """The file's values, each checked by `load`."""

    #: The merges after the last concluded batch run that make `reminder`
    #: remind the operator of a due batch run.
    batch_features: int
    #: The hour in `REMINDER_ZONE` from which `reminder` also reminds the
    #: operator when the last concluded batch run finished on an earlier day.
    evening_hour: int
    #: The smoke modules by suite: `adlc` and `unit`.
    smoke: dict[str, tuple[str, ...]]
    source_audits: dict[str, tuple[str, ...]]


def settings_text(root: Path) -> str:
    """Return a deterministic text fingerprint of regression/test-map settings."""
    parts: list[str] = []
    for rel in (config.TEST_MAP_PATH, config.CONFIG_PATH):
        path = root / rel
        if path.is_file():
            parts.append(f"# {rel.as_posix()}\n" + path.read_text(encoding="utf-8"))
    if parts:
        return "\n".join(parts)
    return json.dumps({
        "batch_features": config.DEFAULT_BATCH_FEATURES,
        "evening_hour": config.DEFAULT_EVENING_HOUR,
    }, sort_keys=True)


def load(root: Path) -> Settings:
    """Load regression settings from `.adlc/config.yml` and `.adlc/test-map.yml`.

    A smoke module must be a test module of its suite in this checkout: a
    missing one would silently drop cases from every delivery check.
    """
    cfg = config.load_config(root)
    tm = config.load_test_map(root)
    batch_features = (
        cfg.regression.batch_features
        if cfg.regression is not None
        else config.DEFAULT_BATCH_FEATURES
    )
    evening_hour = (
        cfg.regression.evening_hour
        if cfg.regression is not None
        else config.DEFAULT_EVENING_HOUR
    )
    body = {
        "batch_features": batch_features,
        "evening_hour": evening_hour,
        "smoke": {
            "adlc": list(tm.smoke.get("adlc", ())),
            "application": list(tm.smoke.get("application", ())),
        },
        "source_audits": {
            "adlc": list(tm.source_audits.get("adlc", ())),
            "all": list(tm.source_audits.get("all", ())),
        },
    }
    problems = _problems(root, body)
    if problems:
        raise StateError(
            f"the regression settings {REGRESSION_PATH} are malformed: "
            + "; ".join(problems),
            f"repair {REGRESSION_PATH}",
        )
    return Settings(
        batch_features=batch_features,
        evening_hour=evening_hour,
        source_audits={
            key: tuple(nodes) for key, nodes in body["source_audits"].items()
        },
        smoke={SMOKE_SUITES[key]: tuple(body["smoke"][key]) for key in SMOKE_SUITES},
    )


def _problems(root: Path, body: Any) -> list[str]:
    """Every way the file can be wrong, each named by its field."""
    if not isinstance(body, dict):
        return ["the file is not a mapping"]
    expected = {*_NUMBERS, _HOUR, "smoke", "source_audits"}
    problems = [f"unknown field `{key}`" for key in body if key not in expected]
    problems += [f"missing field `{key}`" for key in sorted(expected - set(body))]
    for key in _NUMBERS:
        value = body.get(key)
        if key in body and (
            not isinstance(value, int) or isinstance(value, bool) or value < 1
        ):
            problems.append(f"`{key}` must be a positive integer, not {value!r}")
    hour = body.get(_HOUR)
    if _HOUR in body and (
        not isinstance(hour, int) or isinstance(hour, bool) or not 0 <= hour <= 23
    ):
        problems.append(f"`{_HOUR}` must be an hour from 0 to 23, not {hour!r}")
    audits = body.get("source_audits")
    if not isinstance(audits, dict) or set(audits) != {"adlc", "all"}:
        problems.append("`source_audits` must map exactly `adlc` and `all`")
    else:
        suite_members: dict[str, set[str]] = {}
        seen: set[str] = set()
        for key, nodes in audits.items():
            if not isinstance(nodes, list) or not all(
                isinstance(n, str) for n in nodes
            ):
                problems.append(f"`source_audits.{key}` must be a list of named cases")
                continue
            for node in nodes:
                module = node.split("::", 1)[0]
                suite = verify._module_suite(module, root)
                if suite not in suite_members:
                    suite_members[suite] = set(affected.suite_test_modules(root, suite))
                if (
                    not verify.is_valid_node_id(node)
                    or not re.fullmatch(
                        r"[^:]+::[A-Za-z_][A-Za-z_0-9]*(?:::[A-Za-z_][A-Za-z_0-9]*)*",
                        node,
                    )
                    or module not in suite_members[suite]
                    or not (root / module).resolve().is_relative_to(root.resolve())
                ):
                    problems.append(
                        f"`source_audits.{key}` names an invalid {suite} case: {node}"
                    )
                if node in seen:
                    problems.append(f"`source_audits` names a case twice: {node}")
                seen.add(node)
    smoke = body.get("smoke")
    if "smoke" not in body:
        return problems
    keys = tuple(SMOKE_SUITES)
    if not isinstance(smoke, dict) or set(smoke) != set(keys):
        return [
            *problems,
            "`smoke` must map exactly " + " and ".join(f"`{k}`" for k in keys),
        ]
    for key, suite in SMOKE_SUITES.items():
        modules = smoke[key]
        if not isinstance(modules, list) or not all(
            isinstance(module, str) for module in modules
        ):
            problems.append(f"`smoke.{key}` must be a list of module paths")
            continue
        members = set(affected.suite_test_modules(root, suite))
        problems += [
            f"`smoke.{key}` names {module}, which is not a test module of the "
            f"{suite} suite in this checkout"
            for module in modules
            if module not in members
        ]
        if len(set(modules)) != len(modules):
            problems.append(f"`smoke.{key}` names a module twice")
    return problems


# --- Attempt records ---------------------------------------------------------


@dataclass(frozen=True)
class SuiteResult:
    """One suite of one attempt."""

    #: `finished` when its collection and its execution completed, else
    #: `unfinished`: it did not start, did not complete, or the run stopped.
    state: str
    #: The cases by count word (`COUNT_WORDS`); a word with no case is absent.
    counts: dict[str, int]
    #: The node IDs of the failed and errored cases.
    failed: tuple[str, ...]


@dataclass(frozen=True)
class BrowserResult:
    """One browser suite of one attempt."""

    #: `finished` when the suite started and ended, whatever its outcome;
    #: `not-run` when a prerequisite stopped it before it started.
    state: str
    #: The cases by count word (`COUNT_WORDS`). A suite that ended non-zero
    #: with no failed case holds one `error`: the suite failed, not a case.
    counts: dict[str, int]
    #: Why a `not-run` suite stopped; empty for a `finished` suite.
    reason: str

    @property
    def failed(self) -> bool:
        return self.state == "finished" and bool(
            self.counts.get("failed") or self.counts.get("error")
        )


@dataclass(frozen=True)
class Attempt:
    """One start of a batch run at one commit, as its record states it."""

    commit: str
    result: str
    started: str
    finished: str
    #: The hosted run's address, or the host name of a run by hand.
    address: str
    #: The ordinary suites (`verify.SUITES`), then `SLOW_SUITES`, which an
    #: attempt recorded before them does not hold.
    suites: dict[str, SuiteResult]
    #: The tiers an older attempt deselected by rule (`NOT_RUN`); empty in an
    #: attempt that holds `SLOW_SUITES`.
    not_run: tuple[str, ...]
    #: The browser suites by name (`BROWSER_SUITES`, and `_GALLERY_SUITE` in an
    #: older attempt); None for an attempt recorded before browser coverage,
    #: which the notes ref still holds.
    browser: dict[str, BrowserResult] | None = None
    #: Configured commands that did not start, independent of the batch verdict.
    checks_not_run: dict[str, str] = field(default_factory=dict)

    @property
    def concluded(self) -> bool:
        return self.result in CONCLUDED

    @property
    def failed(self) -> list[str]:
        return [node for suite in self.suites.values() for node in suite.failed]

    @property
    def unfinished(self) -> list[str]:
        return [
            name for name, suite in self.suites.items() if suite.state != "finished"
        ]

    @property
    def browser_failed(self) -> list[str]:
        return [name for name, suite in (self.browser or {}).items() if suite.failed]

    @property
    def browser_not_run(self) -> list[str]:
        return [
            name
            for name, suite in (self.browser or {}).items()
            if suite.state != "finished"
        ]

    def line(self) -> str:
        """The record as its note holds it: one JSON object on one line."""
        extra = (
            {
                _BROWSER_RECORD_KEY: {
                    name: {
                        "state": suite.state,
                        "counts": suite.counts,
                        "reason": suite.reason,
                    }
                    for name, suite in self.browser.items()
                }
            }
            if self.browser is not None
            else {}
        )
        return json.dumps(
            {
                **extra,
                **({"checks_not_run": self.checks_not_run} if self.checks_not_run else {}),
                "commit": self.commit,
                "result": self.result,
                "started": self.started,
                "finished": self.finished,
                "address": self.address,
                "suites": {
                    name: {
                        "state": suite.state,
                        "counts": suite.counts,
                        "failed": list(suite.failed),
                    }
                    for name, suite in self.suites.items()
                },
                "not_run": list(self.not_run),
            },
            sort_keys=True,
            separators=(",", ":"),
        )


def result_word(
    suites: dict[str, SuiteResult],
    browser: dict[str, BrowserResult] | None = None,
) -> str:
    """The batch result word: a known failure first, so unfinished coverage
    never hides it, and `passed` only for complete coverage.

    A browser suite that started and failed is a failure. One that a
    prerequisite stopped is unfinished coverage, so it keeps the attempt from
    `passed` without concluding the commit. `browser` is None only for an
    attempt recorded before browser coverage.
    """
    results = (browser or {}).values()
    if any(suite.failed for suite in suites.values()) or any(
        suite.failed for suite in results
    ):
        return "failed"
    if any(suite.state != "finished" for suite in suites.values()) or any(
        suite.state != "finished" for suite in results
    ):
        return "incomplete"
    return "passed"


def _counts_valid(counts: object) -> bool:
    return isinstance(counts, dict) and all(
        word in COUNT_WORDS and type(count) is int and count > 0
        for word, count in counts.items()
    )


def _parse_browser(body: object) -> dict[str, BrowserResult]:
    """The browser/deferred suites of one record, retaining lenient reading of
    historical Git note keys (such as `visual` and `e2e`), or `ValueError`."""
    if not isinstance(body, dict) or not body:
        raise ValueError("not the browser suites")
    results: dict[str, BrowserResult] = {}
    for name, suite in body.items():
        if not isinstance(name, str) or not _BROWSER_SUITE_NAME.fullmatch(name):
            raise ValueError(f"not a browser suite: {name}")
        if not isinstance(suite, dict) or set(suite) != _BROWSER_KEYS:
            raise ValueError(f"not a browser suite: {name}")
        state, counts, reason = suite["state"], suite["counts"], suite["reason"]
        if (
            state not in BROWSER_STATES
            or not _counts_valid(counts)
            or not isinstance(reason, str)
            or (state == "finished" and reason)
            or (
                state == "not-run" and (counts or not _BROWSER_REASON.fullmatch(reason))
            )
        ):
            raise ValueError(f"not a browser suite: {name}")
        results[name] = BrowserResult(state, dict(counts), reason)
    return results


def parse_attempt(line: str, commit: str) -> Attempt:
    """The record one note line holds, or `ValueError` when it holds anything
    else: an unknown key, a word outside its vocabulary, an invalid node ID, a
    result word its suites contradict, or another commit."""
    data = json.loads(line)
    if not isinstance(data, dict) or set(data) - {
        _BROWSER_RECORD_KEY, "checks_not_run"
    } != _RECORD_KEYS:
        raise ValueError("not a record")
    browser = (
        _parse_browser(data[_BROWSER_RECORD_KEY])
        if _BROWSER_RECORD_KEY in data
        else None
    )
    checks_not_run = data.get("checks_not_run", {})
    reasons = {_STATIC_EXCLUSION}
    for suite in (browser or {}).values():
        if suite.state == "not-run":
            reasons.add(suite.reason)
        elif suite.failed:
            reasons.update((verify.PREREQUISITE_FAILURE, verify.COMMAND_START_FAILURE))
    if not isinstance(checks_not_run, dict) or any(
        not _CHECK_NAME.fullmatch(name) or not isinstance(reason, str) or reason not in reasons
        for name, reason in checks_not_run.items()
    ):
        raise ValueError("invalid checks not run")
    suites: dict[str, SuiteResult] = {}
    body = data["suites"]
    # An attempt recorded before the slow suites holds the ordinary ones only.
    if not isinstance(body, dict) or set(body) not in (
        set(verify.SUITES),
        {*verify.SUITES, *SLOW_SUITES},
    ):
        raise ValueError("not the batch suites")
    for name in (*verify.SUITES, *SLOW_SUITES):
        if name not in body:
            continue
        suite = body[name]
        if not isinstance(suite, dict) or set(suite) != _SUITE_KEYS:
            raise ValueError(f"not a suite: {name}")
        counts, failed = suite["counts"], suite["failed"]
        if (
            suite["state"] not in SUITE_STATES
            or not _counts_valid(counts)
            or not isinstance(failed, list)
            or not all(verify.is_valid_node_id(node) for node in failed)
            or len(set(failed)) != len(failed)
            or counts.get("failed", 0) + counts.get("error", 0) != len(failed)
        ):
            raise ValueError(f"not a suite: {name}")
        suites[name] = SuiteResult(suite["state"], dict(counts), tuple(failed))
    not_run = data["not_run"]
    if (
        data["commit"] != commit
        or data["result"] != result_word(suites, browser)
        or not all(
            isinstance(data[key], str) and execution.INSTANT.fullmatch(data[key])
            for key in ("started", "finished")
        )
        or not isinstance(data["address"], str)
        or not _ADDRESS.fullmatch(data["address"])
        or not isinstance(not_run, list)
        or not all(tier in NOT_RUN for tier in not_run)
        or len(set(not_run)) != len(not_run)
    ):
        raise ValueError("not a record")
    return Attempt(
        commit,
        data["result"],
        data["started"],
        data["finished"],
        data["address"],
        suites,
        tuple(not_run),
        browser,
        checks_not_run,
    )


def _attempts(text: str, commit: str) -> tuple[Attempt, ...]:
    """Every record of one note, or `ValueError` when one line is none."""
    lines = _lines(text)
    if not lines:
        raise ValueError("an empty note")
    return tuple(parse_attempt(line, commit) for line in lines)


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line]


def batch_result(attempts: Sequence[Attempt]) -> Attempt | None:
    """A commit's result: its concluded attempt, else its latest incomplete
    one. Two concluded attempts in one note are an overlap that publication
    did not settle; the earlier one is the result origin received first."""
    concluded = [attempt for attempt in attempts if attempt.concluded]
    if concluded:
        return concluded[0]
    return attempts[-1] if attempts else None


@dataclass(frozen=True)
class Records:
    """The attempts of one notes ref by commit, in the order written."""

    attempts: dict[str, tuple[Attempt, ...]]
    #: The noted commits whose note is no list of records: their results are
    #: unknown, never empty.
    unreadable: frozenset[str]


def read(root: Path, ref: str) -> Records:
    attempts: dict[str, tuple[Attempt, ...]] = {}
    unreadable: set[str] = set()
    for commit, text in _notes(root, ref).items():
        try:
            attempts[commit] = _attempts(text, commit)
        except (ValueError, KeyError, TypeError):
            unreadable.add(commit)
    return Records(attempts, frozenset(unreadable))


def _omissions(attempt: Attempt) -> list[str]:
    return [
        f"  {name}: not run — {reason}"
        for name, reason in sorted(attempt.checks_not_run.items())
    ]


def describe(attempt: Attempt) -> list[str]:
    """The printed record: hashes, words, counts, instants, the address, and
    validated node IDs, never test output."""
    lines = [
        f"{attempt.commit} {attempt.result}: {attempt.started} to "
        f"{attempt.finished} at {attempt.address}"
        + (f"; not run: {', '.join(attempt.not_run)}" if attempt.not_run else ""),
        *_omissions(attempt),
    ]
    for name, suite in attempt.suites.items():
        counts = ", ".join(
            f"{suite.counts[word]} {word}"
            for word in COUNT_WORDS
            if suite.counts.get(word)
        )
        lines.append(f"  {name}: {suite.state}" + (f" — {counts}" if counts else ""))
    for name, result in (attempt.browser or {}).items():
        counts = ", ".join(
            f"{result.counts[word]} {word}"
            for word in COUNT_WORDS
            if result.counts.get(word)
        )
        detail = counts or result.reason
        state = "failed" if result.failed else result.state
        lines.append(
            f"  browser {name}: {state}" + (f" — {detail}" if detail else "")
        )
    if attempt.failed:
        lines.append(f"  failed: {_shown(attempt.failed)}")
    return lines


def failure_line(attempt: Attempt) -> str:
    """The failed result of one commit in one line: its commit, its failed
    node IDs, and its unfinished suites."""
    return (
        f"{attempt.commit}: {len(attempt.failed)} failed case(s): "
        f"{_shown(attempt.failed)}"
        + (
            f"; failed browser suite(s): {', '.join(attempt.browser_failed)}"
            if attempt.browser_failed
            else ""
        )
        + (
            f"; unfinished: {', '.join(attempt.unfinished)}"
            if attempt.unfinished
            else ""
        )
        + (
            f"; browser not run: {', '.join(attempt.browser_not_run)}"
            if attempt.browser_not_run
            else ""
        )
    )


def _shown(nodes: list[str]) -> str:
    shown = ", ".join(nodes[:SHOWN_FAILURES])
    more = len(nodes) - SHOWN_FAILURES
    return shown + (f", and {more} more in the record" if more > 0 else "")


# --- Git -----------------------------------------------------------------------


def _git(
    root: Path, *args: str, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def _rev(root: Path, ref: str) -> str:
    result = _git(root, "rev-parse", "--verify", "--quiet", ref)
    return result.stdout.strip() if result.returncode == 0 else ""


def _failure(command: str, result: subprocess.CompletedProcess[str]) -> str:
    detail = (result.stderr or result.stdout).strip().splitlines()
    return f"`{command}` failed (exit {result.returncode})" + (
        f": {detail[-1]}" if detail else ""
    )


def _notes(root: Path, ref: str) -> dict[str, str]:
    """`{commit: note text}` of every note on `ref`; empty when `ref` is absent."""
    if not _rev(root, ref):
        return {}
    listed = _git(root, "notes", f"--ref={ref}", "list")
    if listed.returncode != 0:
        raise StateError(
            f"the batch records of {ref} cannot be listed: "
            + _failure("git notes list", listed),
            "run `git fsck`, repair the repository, then run the same command again",
        )
    pairs = [line.split() for line in listed.stdout.splitlines()]
    if not pairs:
        return {}
    # One process reads every note: the records grow by one note per batch run.
    batch = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=root,
        input="".join(f"{blob}\n" for blob, _ in pairs).encode(),
        capture_output=True,
        check=False,
    )
    notes: dict[str, str] = {}
    output, position = batch.stdout, 0
    try:
        for _, commit in pairs:
            end = output.index(b"\n", position)
            size = int(output[position:end].split()[2])
            notes[commit] = output[end + 1 : end + 1 + size].decode(
                "utf-8", errors="replace"
            )
            position = end + 1 + size + 1
    except (ValueError, IndexError) as error:
        raise StateError(
            f"the batch records of {ref} cannot be read: {error}",
            "run `git fsck`, repair the repository, then run the same command again",
        ) from None
    return notes


def _fetch(root: Path, refs: dict[str, str]) -> str:
    """Fetch each `{origin ref: local ref}` origin has; the problem when
    origin cannot be read, else "".

    `git ls-remote` says which refs exist first, because one absent ref fails a
    whole `git fetch`, and no record yet is an ordinary state. The local copy
    of a ref origin lacks is deleted, so it never stands for records origin
    does not hold.
    """
    listed = _git(root, "ls-remote", "origin", *refs)
    if listed.returncode != 0:
        return _failure("git ls-remote origin", listed)
    present = {line.split("\t", 1)[-1] for line in listed.stdout.splitlines()}
    wanted = [
        f"+{remote}:{local}" for remote, local in refs.items() if remote in present
    ]
    if wanted:
        fetched = _git(root, "fetch", "--quiet", "--no-tags", "origin", *wanted)
        if fetched.returncode != 0:
            return _failure("git fetch origin", fetched)
    for remote, local in refs.items():
        if remote not in present:
            _git(root, "update-ref", "-d", local)
    return ""


def _write_note(root: Path, ref: str, commit: str, lines: list[str]) -> None:
    """Make `lines` the note of `commit` on `ref`, byte for byte: `-C` takes a
    blob as it is, where `-m` and `-F` would clean the text up first."""
    blob = _git(
        root,
        "hash-object",
        "-w",
        "--stdin",
        stdin="".join(f"{line}\n" for line in lines),
    )
    written = (
        _git(
            root,
            "notes",
            f"--ref={ref}",
            "add",
            "--force",
            "-C",
            blob.stdout.strip(),
            commit,
        )
        if blob.returncode == 0
        else blob
    )
    if written.returncode != 0:
        raise StateError(
            f"the batch record of {commit} cannot be written to {ref}: "
            + _failure("git notes add", written),
            "set user.name and user.email for this repository, then run the "
            "same command again",
        )


# --- Publication ---------------------------------------------------------------


@dataclass
class Publication:
    """What one publication did."""

    #: True once origin's records were read, so the local records hold them.
    read: bool = False
    #: Why origin lacks a local record, or "" when it holds every one.
    problem: str = ""
    #: The local records this publication delivered to origin.
    published: int = 0
    #: Each local concluded attempt that origin's earlier concluded attempt of
    #: the same commit replaced, with that attempt.
    dropped: list[tuple[Attempt, Attempt]] = field(default_factory=list)

    def lines(self) -> list[str]:
        lines: list[str] = []
        for local, remote in self.dropped:
            lines += [
                f"regression: origin already holds a concluded attempt of "
                f"{remote.commit}, the commit's result, so this repository's own "
                "is not published"
                + (
                    f"; the result words differ ({remote.result} on origin, "
                    f"{local.result} here)"
                    if local.result != remote.result
                    else ""
                ),
                f"  origin's: {describe(remote)[0]}",
                f"  dropped: {describe(local)[0]}",
            ]
        if self.problem:
            lines.append(f"regression: the result is not published: {self.problem}")
        elif self.published:
            lines.append(
                f"regression: published {self.published} record(s) to origin's {NOTES_REF}"
            )
        return lines


def publish(root: Path) -> Publication:
    """Add every local record origin lacks to origin's records, and replace none.

    The local ref is rebuilt on the fetched one: each noted commit keeps
    origin's lines, then the local lines origin lacks, in the order they were
    written. The push is never forced, so when origin's records moved after
    the fetch, origin rejects it, and the publication fetches and builds again.
    """
    publication = Publication()
    for _ in range(PUBLISH_TRIES):
        problem = _fetch(root, {NOTES_REF: ORIGIN_NOTES_REF})
        if problem:
            publication.problem = problem
            return publication
        publication.read = True
        added, dropped = _rebuild(root)
        publication.dropped += dropped
        if not added:
            publication.problem = ""
            return publication
        pushed = _git(root, "push", "--quiet", "origin", f"{NOTES_REF}:{NOTES_REF}")
        if pushed.returncode == 0:
            publication.problem, publication.published = "", added
            return publication
        publication.problem = _failure(f"git push origin {NOTES_REF}", pushed)
    return publication


def _rebuild(root: Path) -> tuple[int, list[tuple[Attempt, Attempt]]]:
    """Rebuild the local records on origin's: the count of local lines origin
    lacks, and the local concluded attempts dropped for origin's.

    A commit has at most one concluded attempt, and the attempt origin received
    first is its result: a local one that arrives second is dropped.
    """
    origin, local = _notes(root, ORIGIN_NOTES_REF), _notes(root, NOTES_REF)
    notes: dict[str, list[str]] = {}
    added = 0
    dropped: list[tuple[Attempt, Attempt]] = []
    for commit, text in local.items():
        remote = _lines(origin.get(commit, ""))
        concluded = next(
            (a for line in remote if (a := _parsed(line, commit)) and a.concluded),
            None,
        )
        extra: list[str] = []
        for line in _lines(text):
            if line in remote or line in extra:
                continue
            attempt = _parsed(line, commit)
            if concluded and attempt and attempt.concluded:
                dropped.append((attempt, concluded))
                continue
            extra.append(line)
        if extra:
            notes[commit] = remote + extra
            added += len(extra)
    base, before = _rev(root, ORIGIN_NOTES_REF), _rev(root, NOTES_REF)
    if not base:
        # Origin holds no record: the local ref is published as it is.
        return added, dropped
    _git(root, "update-ref", _PUBLISH_REF, base)
    try:
        for commit, lines in notes.items():
            _write_note(root, _PUBLISH_REF, commit, lines)
        moved = _git(root, "update-ref", NOTES_REF, _rev(root, _PUBLISH_REF), before)
    finally:
        _git(root, "update-ref", "-d", _PUBLISH_REF)
    if moved.returncode != 0:
        raise StateError(
            f"the local {NOTES_REF} changed during the publication",
            "run the same command again",
        )
    return added, dropped


def _parsed(line: str, commit: str) -> Attempt | None:
    try:
        return parse_attempt(line, commit)
    except (ValueError, KeyError, TypeError):
        return None


# --- The default branch's history ----------------------------------------------


@dataclass(frozen=True)
class History:
    """The batch results among all ancestors of the selected head."""

    name: str
    #: The commit whose history this is: origin's head, or a delivery's target.
    head: str
    #: The newest commit's batch result that is `passed` or `failed`, the head
    #: included.
    last_tested: Attempt | None
    #: The newest `passed` batch result. A later failure does not replace it.
    last_passed: Attempt | None
    #: The first-parent commits and merges not reachable from the last tested
    #: commit; the whole first-parent history when there is none.
    commits_after: int
    features_after: int
    #: Up to `STATUS_COMMITS` noted commits, newest first; `None` for an
    #: unreadable note after the last passed commit.
    noted: tuple[tuple[str, tuple[Attempt, ...] | None], ...]
    #: True when only inert paths differ between the last tested commit and
    #: the head, so that result covers the head.
    covered: bool

    @property
    def open_failure(self) -> Attempt | None:
        """The last tested commit's result while it is `failed`."""
        failed = self.last_tested and self.last_tested.result == "failed"
        return self.last_tested if failed else None


def history(root: Path) -> tuple[History, Records]:
    """Fetch origin's default branch and records, and read the branch's
    ancestry from its head."""
    default = workspace.default_branch_head(root)
    if default is None:
        raise StateError(
            "the default branch cannot be resolved from refs/remotes/origin/HEAD",
            "run `git remote set-head origin --auto`, then the same command again",
        )
    name = default[0]
    _fetch_from_origin(
        root,
        {
            f"refs/heads/{name}": f"refs/remotes/origin/{name}",
            NOTES_REF: ORIGIN_NOTES_REF,
        },
    )
    head = _rev(root, f"refs/remotes/origin/{name}")
    if not head:
        raise StateError(
            f"origin has no branch {name}",
            "check the remote, then run the same command again",
        )
    return _walk(root, name, head)


def delivery_history(root: Path, name: str, target: str) -> History:
    """Fetch origin's records, and read all ancestors of `target`,
    origin's `name` as the delivery prepare fetched it.

    The walk starts at the delivery target, not at a head fetched later, so
    the open failure it finds is the one the merge approval acknowledges.
    """
    _fetch_from_origin(root, {NOTES_REF: ORIGIN_NOTES_REF})
    return _walk(root, name, target)[0]


def _fetch_from_origin(root: Path, refs: dict[str, str]) -> None:
    problem = _fetch(root, refs)
    if problem:
        raise StateError(
            f"origin's batch records cannot be read: {problem}",
            "check the remote and the credential, then run the same command again",
        )


def _walk(root: Path, name: str, head: str) -> tuple[History, Records]:
    """The batch results among all ancestors of `head`, read from
    origin's fetched records.

    An unreadable note on a commit newer than the last passed commit refuses:
    the results it hides could decide every answer, and an unread state is
    never "no result".
    """
    records = read(root, ORIGIN_NOTES_REF)
    walked = _git(root, "rev-list", "--date-order", head)
    if walked.returncode != 0:
        raise StateError(
            f"the history of origin/{name} cannot be read: "
            + _failure("git rev-list", walked),
            "run `git fetch origin`, then the same command again",
        )
    last_tested = last_passed = None
    noted: list[tuple[str, tuple[Attempt, ...] | None]] = []
    for commit in walked.stdout.splitlines():
        if commit in records.unreadable:
            if last_passed is None:
                raise StateError(
                    f"the batch records of {commit} on origin's {NOTES_REF} are "
                    "unreadable: its note holds a line that is no attempt record",
                    f"inspect it with `git notes --ref={ORIGIN_NOTES_REF} show "
                    f"{commit}`, repair or remove that note on origin, then run "
                    "the same command again",
                )
            if len(noted) < STATUS_COMMITS:
                noted.append((commit, None))
            continue
        attempts = records.attempts.get(commit, ())
        if attempts and len(noted) < STATUS_COMMITS:
            noted.append((commit, attempts))
        result = batch_result(attempts)
        if result and result.concluded:
            last_tested = last_tested or result
            last_passed = last_passed or (result if result.result == "passed" else None)
        if last_passed and len(noted) >= STATUS_COMMITS:
            break
    counted = _git(
        root,
        "rev-list",
        "--first-parent",
        "--parents",
        f"{last_tested.commit}..{head}" if last_tested else head,
    )
    if counted.returncode != 0:
        raise StateError(
            f"the commits after the last tested commit on origin/{name} cannot "
            "be counted: " + _failure("git rev-list", counted),
            "run `git fetch origin`, then the same command again",
        )
    commits = counted.stdout.splitlines()
    commits_after = len(commits)
    features_after = sum(len(line.split()) > 2 for line in commits)
    covered = False
    if last_tested and last_tested.commit != head:
        try:
            changed = affected.changed_since(root, last_tested.commit, head)
        except (OSError, subprocess.CalledProcessError) as error:
            raise StateError(
                f"the paths between {last_tested.commit} and {head} cannot be read: {error}",
                "run `git fetch origin`, then the same command again",
            ) from None
        covered = not [
            path for path in changed if not affected.is_inert(path, root=root)
        ]
    return (
        History(
            name,
            head,
            last_tested,
            last_passed,
            commits_after,
            features_after,
            tuple(noted),
            covered,
        ),
        records,
    )


def _head_line(found: History, records: Records) -> str:
    """The head and its result."""
    attempts = records.attempts.get(found.head, ())
    result = batch_result(attempts)
    if result and result.concluded:
        word = result.result
    elif found.covered:
        word = "covered by the last tested commit: only inert paths differ"
    else:
        word = "unverified"
    incomplete = sum(attempt.result == "incomplete" for attempt in attempts)
    return f"head: origin/{found.name} at {found.head} — {word}" + (
        f"; {incomplete} incomplete attempt(s)" if incomplete else ""
    )


def reminder(found: History, settings: Settings, now: datetime) -> str:
    """The reminder of a due batch run of `found.head`, in one sentence, or
    "" when none is due. The operator decides whether to start a batch run.
    The reminder neither starts a run nor blocks a merge.

    A run is due when the branch has no concluded run; when `batch_features`
    merges came after the last one; when the last one failed and a merge came
    after it, because only a passed run closes the open failure; or from
    `evening_hour` on, when the last one finished on an earlier day in
    `REMINDER_ZONE`, with no minimum count, because the merge that the
    question proposes is itself in no run. Every merge counts, also one that
    changes only inert paths.
    """
    last = found.last_tested
    if last is None:
        return f"{found.name} has no concluded full run"
    finished = (
        datetime.strptime(last.finished, execution.INSTANT_FORMAT)
        .replace(tzinfo=UTC)
        .astimezone(REMINDER_ZONE)
    )
    local = now.astimezone(REMINDER_ZONE)
    merges = found.features_after
    if not (
        merges >= settings.batch_features
        or (last.result == "failed" and merges >= 1)
        or (local.hour >= settings.evening_hour and finished.date() < local.date())
    ):
        return ""
    return (
        f"the last full run {last.result} on {finished.date().isoformat()}, "
        f"and {merges} merge(s) came after it"
    )


# --- The command ---------------------------------------------------------------


def status(root: Path) -> list[str]:
    """The batch results of origin's default branch, and the reminder of a due
    batch run while its head has no concluded attempt: a run at a concluded
    commit starts no test."""
    found, records = history(root)
    last, passed, failure = found.last_tested, found.last_passed, found.open_failure
    current = batch_result(records.attempts.get(found.head, ()))
    note = (
        ""
        if current and current.concluded
        else reminder(found, load(root), clock.utc_now())
    )
    lines = [
        "regression status",
        f"  {_head_line(found, records)}",
        (
            f"  last tested commit: {last.commit} {last.result}, finished "
            f"{last.finished}"
            + (f"; not run: {', '.join(last.not_run)}" if last.not_run else "")
            if last
            else "  last tested commit: none"
        ),
        *(["  " + line for line in _omissions(last)] if last else []),
        f"  last passed commit: {passed.commit if passed else 'none'}",
        f"  after the last tested commit: {found.commits_after} commit(s), "
        f"{found.features_after} delivered feature(s)"
        + ("" if last else " (no last tested commit: the whole history)"),
        f"  reachability map: {reach.status_summary(root, found.head, f'origin/{found.name}')}",
        f"  open failure: {failure_line(failure) if failure else 'none'}",
        *([f"  reminder: {note}"] if note else []),
        "  noted commits, newest first:" if found.noted else "  noted commits: none",
    ]
    for commit, attempts in found.noted:
        if attempts is None:
            lines.append(f"    {commit}: unreadable")
            continue
        result = batch_result(attempts)
        lines.append(
            f"    {commit}: {result.result if result else 'none'}, "
            f"{len(attempts)} attempt(s)"
        )
        for attempt in attempts:
            lines += [f"      {line}" for line in describe(attempt)]
    return lines


def run(root: Path) -> tuple[int, list[str]]:
    """Run the full regression at the checked-out commit, the ordinary suites
    and then the slow tier, record the attempt in its note, and publish it.

    Returns the exit status, 0 only for a `passed` result that origin holds,
    and the printed lines. A commit with a concluded attempt starts no test:
    the command publishes what origin lacks and reports that attempt.

    A termination signal stops the tests (`heavy_run.held`). The attempt is
    written locally before the lock's exit ends this process as the signal
    does. Remote publication runs only after the test lock is released.
    """
    commit = _clean_head(root)
    cfg = config.load_config(root)
    overrides = config.non_default_check_overrides(cfg)
    if overrides and (guarded_branch := _commit_requires_full_check_config(root, commit)):
        raise StateError(
            f"batch regression on {guarded_branch} requires full check configuration in "
            f"{config.CONFIG_PATH.as_posix()} (found {'; '.join(overrides)})",
            "restore `enabled: true` and `selection: reach` in `.adlc/config.yml` "
            "before running batch regression on this branch",
        )
    if (root / ".adlc" / "lock").is_file() and (
        root / ".adlc" / "bootstrap.py"
    ).is_file():
        from adlc import install

        bootstrap = install.load_bootstrap_module(root)
        try:
            lock = bootstrap.parse_lock(root / ".adlc" / "lock")
            bootstrap.validate_wrappers(root, lock)
        except bootstrap.BootstrapError as error:
            raise StateError(
                f"checkout lock/wrapper verification failed: {error}",
                "verify tracked `adlc`, `.adlc/bootstrap.py`, and `.adlc/lock` match before running regression",
            ) from None
    publication = publish(root)
    if not publication.read:
        raise StateError(
            f"origin's batch records cannot be read, so no test started: "
            f"{publication.problem}",
            "check the remote and the credential, then run the same command again",
        )
    current = _result(root, commit)
    if current and current.concluded:
        return _exit_status(current, publication), [
            *publication.lines(),
            *_publish_reach_lines(root),
            f"regression run: {commit} has a concluded attempt; no test started",
            *describe(current),
        ]
    problem = _test_server_problem(root)
    if problem:
        raise StateError(
            "the integration suite's test server does not answer, so no test "
            f"started: {problem}",
            "start it with `make dev-infra`, then run the same command again",
        )
    started = state.now()
    prepared = verify.prepare_selected_cases(
        root, "", _whole_suites(commit, root), [], "full"
    )
    try:
        with heavy_run.held("./adlc regression run"):
            # A delivery fast-forwards a clean local default branch, which can be
            # this checkout, while the run waits for the lock.
            moved = _clean_head(root)
            if moved != commit:
                raise StateError(
                    f"the checkout moved from {commit} to {moved} while the run waited "
                    "for the heavy-run lock, so no test started",
                    "run the same command again: it tests the checked-out commit",
                )
            tree = prepared.tree
            reach_problem = _reach_recorder_problem(root)
            record_reach = not reach_problem
            if record_reach:
                _fold_shards_safely(root)
            # The output of each suite goes to the log as it arrives: a run that
            # hangs is then found at its suite, where a log that held nothing until
            # the end showed only the time limit of the hosted job.
            scopes, _, checks = verify.run_selected_cases(
                root,
                "",
                _whole_suites(commit, root),
                [],
                "full",
                continue_after_failure=True,
                echo=sys.stdout,
                prepared=prepared,
                record_reach=record_reach,
            )
            slow, slow_checks = _run_slow_suites(
                root, commit, scopes, record_reach=record_reach
            )
            scopes |= slow
            checks += slow_checks
            checks_not_run = {
                check.name: _STATIC_EXCLUSION
                for check in cfg.checks
                if check.scope == "static"
            }
            browser = _run_browser_suites(
                root, commit, out_checks=checks, checks_not_run=checks_not_run
            )
            if (
                _rev(root, "HEAD") != commit
                or tree == "unknown"
                or affected.tree_hash(root, "") != tree
            ):
                for shard in reach.shard_dir(root).glob("*.json"):
                    shard.unlink(missing_ok=True)
                raise StateError(
                    f"no record names {commit}: the checkout changed during the tests, "
                    "or its tree cannot be read, so their outcomes belong to no one "
                    "known commit, and the commit stays unverified",
                    "run the same command again in a checkout that nothing changes "
                    "during the run",
                )
            attempt = _attempt(commit, started, state.now(), scopes, browser, checks_not_run)
            notes = _notes(root, NOTES_REF)
            _write_note(
                root,
                NOTES_REF,
                commit,
                [*_lines(notes.get(commit, "")), attempt.line()],
            )
            if record_reach:
                reach_problem = _fold_shards_safely(root, head=commit)
            lines = ["regression run", *describe(attempt)]
            if reach_problem:
                lines.append(f"regression: reachability map not recorded: {reach_problem}")
            # The log keeps what the record does not: the end of each unsuccessful
            # suite command's output.
            for check in checks:
                if not check.passed and check.tail:
                    lines.append(f"last {len(check.tail)} line(s) of {check.command}:")
                    lines += [f"  {line}" for line in check.tail]
            if heavy_run.stopping():
                # The lock's exit ends this process as the signal does, and the
                # caller never gets these lines.
                print("\n".join(lines), flush=True)
    except heavy_run.AcquisitionExpired as error:
        return 1, [f"regression run: {error}; no attempt started"]
    publication = publish(root)
    result = _result(root, commit) or attempt
    lines += publication.lines()
    lines += _publish_reach_lines(root)
    return _exit_status(result, publication), lines


def _publish_reach_lines(root: Path) -> list[str]:
    try:
        reach_commit = reach.publish_remote(root)
    except reach.ReachError as error:
        return [f"regression: reachability map not published: {error}"]
    if reach_commit == "unchanged":
        return []
    return [
        f"regression: published reachability map to origin's {reach.REMOTE_REACH_REF} ({reach_commit[:12]})"
    ]


def _reach_recorder_problem(root: Path) -> str:
    """Return why configured suite interpreters cannot run `sysmon` reach recording, or `""`."""
    if not config.load_test_map(root).source_trees:
        return ""
    cfg = config.load_config(root)
    checked: set[str] = set()
    probe_code = (
        "import coverage; "
        "c = coverage.Coverage(data_file=None, branch=False, config_file=False); "
        "c.set_option('run:core', 'sysmon')"
    )
    for suite in ("unit", "integration"):
        suite_cfg = cfg.pytest_suites.get(suite)
        try:
            python = verify.suite_python(
                root, configured=suite_cfg.python if suite_cfg else None
            )
        except StateError:
            continue
        if python in checked:
            continue
        checked.add(python)
        try:
            probe = subprocess.run(
                [python, "-c", probe_code],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            return f"{python}: {error}"
        if probe.returncode != 0:
            detail = (probe.stderr or probe.stdout).strip().splitlines()
            return f"{python}: {detail[-1] if detail else f'exit {probe.returncode}'}"
    return ""


def _fold_shards_safely(root: Path, *, head: str = "") -> str:
    """Fold pending reach shards without endangering the batch regression record."""
    try:
        reach.merge_shards(root, head=head)
    except (OSError, ValueError, TypeError, reach.ReachError) as error:
        for shard in reach.shard_dir(root).glob("*.json"):
            shard.unlink(missing_ok=True)
        return str(error)
    return ""


def _clean_head(root: Path) -> str:
    """The checked-out commit, or a refusal when the checkout has uncommitted
    changes: a record names one commit."""
    dirty = _git(root, "status", "--porcelain", "-uall").stdout.splitlines()
    if dirty:
        raise StateError(
            f"the checkout has {len(dirty)} uncommitted change(s), so a record "
            "would not name the tested commit",
            "commit or remove them, or run in a clean checkout of the commit",
        )
    return _rev(root, "HEAD")


def _result(root: Path, commit: str) -> Attempt | None:
    """The batch result of `commit` in the local records."""
    records = read(root, NOTES_REF)
    if commit in records.unreadable:
        raise StateError(
            f"the batch records of {commit} on {NOTES_REF} are unreadable: its "
            "note holds a line that is no attempt record",
            f"inspect it with `git notes --ref={NOTES_REF} show {commit}`, then "
            "repair or remove that note",
        )
    return batch_result(records.attempts.get(commit, ()))


def _exit_status(result: Attempt, publication: Publication) -> int:
    differs = any(
        local.result != remote.result
        for local, remote in publication.dropped
        if remote.commit == result.commit
    )
    unpublished = bool(publication.problem)
    return 0 if result.result == "passed" and not unpublished and not differs else 1


def _test_server_problem(root: Path) -> str:
    """Why the integration suite's configured readiness check failed, or "".

    Returns "" when no readiness command is configured for the integration suite.
    """
    problem = verify._suite_readiness_problem(root, "integration")
    return problem[1] if problem is not None else ""


def _whole_suites(commit: str, root: Path | None = None) -> affected.Decision:
    """The selection that `resolve_suite_scopes` widens to every module of
    every suite in the `full` mode."""
    integ = affected.full_suite(root)
    return affected.Decision(
        (integ,) if integ else (),
        "the batch run: every case of every suite",
        test_group="mixed",
        baseline=commit,
    )


def _run_slow_suites(
    root: Path,
    commit: str,
    ordinary: dict[str, Any],
    *,
    record_reach: bool = False,
) -> tuple[dict[str, Any], list[verify.Check]]:
    """Run the slow tier after the ordinary suites, as its own selection: the
    unit and integration suites with `-m slow`.

    Returns the scopes by `SLOW_SUITES` name, and the checks for the log. A
    termination signal or an inactivity stall in an ordinary suite starts no
    later suite, so the tier then does not start and both of its suites stay
    unfinished, with no count.
    """
    if heavy_run.stopping() or any(scope.get("stopped") for scope in ordinary.values()):
        return {
            name: {
                "collection": "pending",
                "execution": "pending",
                "ids": [],
                "cases": {},
            }
            for name in SLOW_SUITES
        }, []
    print("the slow tier: the cases marked slow", flush=True)
    decision = _whole_suites(commit, root)
    scopes, _, checks = verify.run_selected_cases(
        root,
        "",
        decision,
        [],
        "full",
        tier="slow",
        continue_after_failure=True,
        echo=sys.stdout,
        record_reach=record_reach,
    )
    # Keep the persisted batch schema: adlc-slow now carries the unit slow tier.
    return {"adlc-slow": scopes["unit"], "integration-slow": scopes["integration"]}, checks


def _commit_requires_full_check_config(root: Path, commit: str) -> str:
    """Return the default or protected branch name governing `commit`, or `""`
    when `commit` belongs only to a non-default, non-protected branch."""
    head_branch = _git(root, "symbolic-ref", "-q", "--short", "HEAD").stdout.strip()
    if head_branch and config.requires_full_check_config(root, head_branch):
        return head_branch
    default_head = workspace.default_branch_head(root)
    if default_head is None:
        return head_branch or "HEAD"
    guarded = dict.fromkeys((default_head[0], *config.load_config(root).protected_branches))
    for branch_name in guarded:
        for ref in (f"refs/remotes/origin/{branch_name}", f"refs/heads/{branch_name}"):
            if _git(root, "merge-base", "--is-ancestor", commit, ref).returncode == 0:
                return branch_name
    return ""


def _run_browser_suites(
    root: Path,
    commit: str,
    *,
    checks_not_run: dict[str, str],
    out_checks: list[verify.Check] | None = None,
) -> dict[str, BrowserResult] | None:
    """Run configured `scope: final` checks after pytest suites, or return
    None when none are configured."""
    entries = _final_suite_entries(root)
    if not entries:
        return None
    names = tuple(suite_key for _, suite_key in entries)
    if heavy_run.stopping():
        reason = "the run was stopped before the browser suites"
        checks_not_run.update((name, reason) for name, _ in entries)
        return {name: BrowserResult("not-run", {}, reason) for name in names}
    print(f"browser suites: {', '.join(names)}", flush=True)
    executed = verify.run_browser_suites(
        root,
        _whole_suites(commit, root),
        "full",
        owned=True,
        selection_base=commit,
        tree=affected.tree_hash(root, "", revision=commit),
        deferred=None,
        include_disabled=True,
    )
    if out_checks is not None:
        out_checks.extend(executed)
    checks = {check.name: check for check in executed}
    results = {}
    for raw_name, suite_key in entries:
        check = checks.get(raw_name)
        results[suite_key] = _browser_result(check)
        if check is None or check.skipped:
            checks_not_run[raw_name] = results[suite_key].reason
        elif check.start_failure:
            checks_not_run[raw_name] = check.start_failure
    return results


def _browser_result(check: verify.Check | None) -> BrowserResult:
    if check is None:
        return BrowserResult("not-run", {}, "the suite did not start")
    if check.skipped:
        # A configured prerequisite can include punctuation outside the note
        # vocabulary. Keep the attempt readable without copying that value.
        reason = " ".join(check.skipped.split())
        if not _BROWSER_REASON.fullmatch(reason):
            reason = "a required condition was not met"
        return BrowserResult("not-run", {}, reason)
    if check.stopped:
        return BrowserResult(
            "not-run", {}, "the run was stopped during the browser suites"
        )
    counts = {
        word: count
        for word in COUNT_WORDS
        if (count := sum(summary.get(word, 0) for summary in check.summaries)) > 0
    }
    if not check.passed and not counts.get("failed") and not counts.get("error"):
        counts["error"] = 1
    return BrowserResult("finished", counts, "")


def _attempt(
    commit: str,
    started: str,
    finished: str,
    scopes: dict[str, Any],
    browser: dict[str, BrowserResult] | None,
    checks_not_run: dict[str, str],
) -> Attempt:
    suites: dict[str, SuiteResult] = {}
    for name, scope in scopes.items():
        counts: dict[str, int] = {}
        for case in scope["cases"].values():
            counts[case["outcome"]] = counts.get(case["outcome"], 0) + 1
        pending = sum(node not in scope["cases"] for node in scope["ids"])
        if pending:
            counts["pending"] = pending
        suites[name] = SuiteResult(
            (
                "finished"
                if scope["collection"] == scope["execution"] == "complete"
                else "unfinished"
            ),
            counts,
            tuple(
                sorted(
                    node
                    for node, case in scope["cases"].items()
                    if case["outcome"] in ("failed", "error")
                )
            ),
        )
    return Attempt(
        commit,
        result_word(suites, browser),
        started,
        finished,
        _address(),
        suites,
        (),
        browser,
        {quote(name, safe=""): reason for name, reason in checks_not_run.items()},
    )


def _address() -> str:
    """The hosted run's address on the hosted runner, else the host name."""
    server, repository, run_id = (
        os.environ.get(name, "")
        for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID")
    )
    address = (
        f"{server}/{repository}/actions/runs/{run_id}"
        if server and repository and run_id
        else str(verify.machine()["host"])
    )
    return address if _ADDRESS.fullmatch(address) else "unknown"


# --- The start after a merge ----------------------------------------------------


def start_full_run(root: Path, commit: str) -> str:
    """Start the batch run of `commit`, which a merge just pushed, using
    `regression.runner_script` and `regression.log_directory` from `.adlc/config.yml`."""
    reg_cfg = config.load_config(root).regression
    if reg_cfg is None or not reg_cfg.runner_script or not reg_cfg.log_directory:
        return (
            "full run: did not start: regression.runner_script and "
            "regression.log_directory are not configured in .adlc/config.yml"
        )
    batch_script = reg_cfg.runner_script
    log_directory = reg_cfg.log_directory
    common = _git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common.returncode:
        return "full run: did not start: " + _failure("git rev-parse", common)
    script = _git(root, "show", f"{commit}:{batch_script}")
    if script.returncode:
        return "full run: did not start: " + _failure("git show", script)
    primary = Path(common.stdout.strip()).parent
    log = primary.parent / log_directory / f"{commit[:12]}.log"
    environment = {
        name: value
        for name, value in os.environ.items()
        if name != heavy_run.HOLDER_VARIABLE
    }
    try:
        log.parent.mkdir(exist_ok=True)
        with log.open("a", encoding="utf-8") as output:
            subprocess.Popen(
                ["bash", "-c", script.stdout, Path(batch_script).name, commit],
                cwd=primary,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                env=environment,
                start_new_session=True,
            )
    except OSError as error:
        return f"full run: did not start: {error}"
    return f"full run: started at {commit[:12]} in the dedicated clone; output: {log}"
