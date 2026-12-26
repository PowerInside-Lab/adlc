"""Run static checks during stages and record selected case evidence at final preparation.

Command output is streamed with a bounded failure tail.
Complete pytest identifiers and outcomes are recorded separately from that display limit.
Temporary requests and controller events are removed after validated evidence is recorded.
Static checks never open a test wait; explicit final work closes its wait even on interruption.
A debug run executes named or change-derived cases for a stage worker and records `scope: debug`, which no reader of final evidence accepts.
"""

from __future__ import annotations

import ast
import codecs
import concurrent.futures
import contextlib
import copy
import functools
import hashlib
import json
import os
import re
import selectors
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unicodedata
import urllib.request
import uuid
from collections import Counter, deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol, TextIO

import yaml

from adlc import (
    RECORDED_RUN_VARIABLE,
    affected,
    config,
    documents,
    events,
    heavy_run,
    kpi,
    lifecycle,
    linear,
    reach,
    resolve_repo_root,
    resources,
    state,
    timeline,
    workflow_rules,
    workspace,
)
from adlc.execution import phase_key
from adlc.state import StateError, Workspace

if TYPE_CHECKING:
    from adlc import regression


#: How much output survives a failed check. Enough to see the failure and its
#: assertion; far less than a suite's log, which is the thing this bound exists
#: to keep out of a stage's context.
MAX_TAIL_LINES = 40
MAX_TAIL_BYTES = 64 * 1024
#: The failed cases whose failure report the block prints. The section is
#: bounded as the tail is; the rest are in the local verification record.
MAX_PRINTED_FAILURES = 10
FAILURE_LABELS = {"crash", "case-frame", "test-definition"}
#: The read size. Fixed, so a command that writes megabytes without a newline
#: cannot make one read allocate megabytes.
CHUNK_BYTES = 8192
INACTIVITY_SECONDS = 600
MONITOR_SECONDS = 1.0
#: Minimum failed or erroring cases in one delivery suite execution sharing one
#: failure before ADLC skips the optional retry pass.
SHARED_FAILURE_THRESHOLD = 5
#: Maximum failed or erroring cases in one delivery suite execution eligible for
#: the optional flaky-case retry pass.
MAX_RETRY_CASES = 20
#: Wall-clock limit in seconds for one delivery retry invocation.
RETRY_WALL_SECONDS = 300
#: The stages whose unfiltered derived run takes the delivery check's required
#: selection: changed tests, smoke cases, and source audits.
REQUIRED_SELECTION_STAGES = ("implement", "code-review", "resolve")

#: Built-in record-validation check, always executed and exempt from
#: `records_only` skipping.
RECORDS_CHECK: tuple[str, tuple[str, ...]] = ("records", ("./adlc", "validate"))


def _records_command(root: Path, slug: str) -> tuple[str, ...]:
    """The record check, run by the release that runs this command.

    Forward `--use-lock-pin` so validation uses the same release as the parent.
    Read the entry marker on the thread that entered the command.
    """
    from adlc import runtime as command_runtime

    launcher, *arguments = RECORDS_CHECK[1]
    pin = ("--use-lock-pin",) if command_runtime.entered_with_lock_pin(root) else ()
    return (launcher, *pin, *arguments, slug, "--all")


#: Label used on synthetic skipped/blocked test-runner checks.
_TESTS_COMMAND = "pytest"

#: Why a document stage's verification records an application check as skipped.
DOCUMENT_ONLY_SKIP = "document-only stage"

#: Prefix for checks skipped because none of their configured input paths changed.
NO_INPUT_SKIP_PREFIX = "no input of "

#: Timeout in seconds for probing HTTP URLs on deferred checks.
BROWSER_ORIGIN_SECONDS = 10

#: Timeout in seconds for prerequisite commands (e.g. environment or browser checks).
BROWSER_PREREQUISITE_SECONDS = 60

#: The outcome words a pytest summary states, and the order the record names
#: them in.
COUNTED: tuple[str, ...] = (
    "passed",
    "failed",
    "skipped",
    "error",
    "errors",
    "deselected",
    "xfailed",
    "xpassed",
)

_SUMMARY = re.compile(r"(\d+)\s+(" + "|".join(COUNTED) + r")\b")
#: What makes a line the run's summary rather than prose that happens to say
#: "3 failed": pytest always ends the summary with its own duration.
_SUMMARY_LINE = re.compile(r"\bin\s+\d+(?:\.\d+)?s\b")
_DECISION = re.compile(r"^(test-selection|adlc-selection):\s*(.+)$")
#: A failed or erroring test in pytest's short summary: its node id only, so
#: the record stores no test output. Only the collection check takes its
#: identifiers from this line: an `ERROR` line of a module that fails at import
#: names a module that has no case, so no case event holds it.
_FAILED = re.compile(r"^(?:FAILED|ERROR) (\S+)")
#: The most failed-test identifiers one check keeps; the rest are counted.
MAX_FAILED_TESTS = 200

#: Environment variable carrying the per-invocation input JSON path for opted-in
#: project test-selection checks (`checks.commands[].selection: true`).
CHECK_INPUT_ENV = "ADLC_CHECK_INPUT"
PROJECT_SELECTION_REASONS: tuple[str, ...] = (
    "changed-tests",
    "changed-sources",
    "shared-input",
    "unknown-input",
    "full-requested",
    "context-unavailable",
)
PROJECT_SELECTION_SCOPES: tuple[str, ...] = ("focused", "full")
PROJECT_COMPLETED_STATUSES: tuple[str, ...] = ("passed", "failed", "skipped")
PROJECT_ALLOWED_CASE_STATUSES: tuple[str, ...] = (
    "passed",
    "failed",
    "skipped",
    "incomplete",
)
LOCAL_PATH_PLACEHOLDER = "[local-path-omitted]"
_PROFILE_WORD = (
    r"(?:\([^/\\\s\"'`,;:\)\]]*\)"
    r"|[^/\\\s\"'`,;:\)\]]"
    r"|['`](?=[^/\\\s\"'`,;:\)\]])"
    r"|\\(?:x[0-9A-Fa-f]{2}|u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8}))+"
)
_LOCAL_PATH_PATTERN = re.compile(
    rf"(?:(?<![A-Za-z0-9.])(?<!:/)(?:file://(?:localhost)?)?/(?:[A-Za-z0-9._-]+/)*"
    rf"(?:(?:(?<=/mnt/[A-Za-z]/)Users|(?-i:Users))/"
    rf"(?:{_PROFILE_WORD}(?:[ ]{_PROFILE_WORD})*(?=[/\"'`,;:\)\]]|$)|{_PROFILE_WORD})"
    rf"|(?:Users|home)/[^/\\\s\"'`,;:\)\]]+)"
    rf"[^\s\"'`,;:\)\]]*"
    rf"|(?<![A-Za-z0-9.])(?:file://(?:localhost)?/)?[A-Za-z]:[\\/]+Users[\\/]+"
    rf"(?:{_PROFILE_WORD}(?:[ ]{_PROFILE_WORD})*(?=[\\/\"'`,;:\)\]]|$)|{_PROFILE_WORD})"
    rf"[^\s\"'`,;:\)\]]*)",
    re.IGNORECASE,
)


@dataclass
class Check:
    """One command's result: the numbers, the decision, and a bounded tail."""

    name: str
    command: str
    returncode: int | None = 0
    skipped: str | None = None
    #: One entry per pytest summary the command printed. A multi-suite run
    #: can print more than one summary, and a single merged number would hide
    #: which suite ran what.
    summaries: list[dict[str, int]] = field(default_factory=list)
    decision: list[str] = field(default_factory=list)
    tail: list[str] = field(default_factory=list)
    #: The selected modules per suite, kept as data.
    selected_modules: dict[str, Any] = field(default_factory=dict)
    #: The command's elapsed seconds; None for a skipped check and for a run
    #: recorded before the field existed.
    seconds: int | None = None
    #: The node ids of the failed and erroring tests, at most
    #: `MAX_FAILED_TESTS`, and how many more failed beyond them. An execution
    #: check holds the identifiers of its case outcomes, so a worker can pass
    #: each one to `./adlc verify <slug> --debug`; any other check holds the
    #: identifier on pytest's printed short-summary line.
    failed_tests: list[str] = field(default_factory=list)
    failed_tests_more: int = 0
    stopped: str | None = None
    cleanup_seconds: float = 0.0
    #: The run that executed a carried frontend or browser check; None when
    #: this run executed it.
    origin_run: int | None = None
    #: Structured selection and execution evidence for checks configured with
    #: `selection: true`; None for ordinary checks.
    selection: dict[str, Any] | None = None
    #: Digest of the active check definition, verification policy, and runner
    #: environment variables for configured checks (including configured skips
    #: and prerequisite failures); None for built-in and historical checks.
    execution_fingerprint: str | None = None
    #: True when ADLC generated this entry (`records` validator, pytest runner
    #: `tests`/`collection`/`configuration`, suite `*-readiness` probes, and
    #: `prerequisite:*` checks) rather than executing a configured `checks.commands`
    #: item.
    generated: bool = False
    # Invocation-local boundary; not part of the check record.
    signal_events_limit: int | None = None
    # Invocation-local wall-clock stop marker; not part of the check record.
    wall_timed_out: bool = False

    @property
    def selection_valid(self) -> bool:
        return self.selection is None or self.selection.get("status") == "valid"

    @property
    def passed(self) -> bool:
        return self.returncode == 0 and self.stopped is None and self.selection_valid


@dataclass
class Report:
    """Everything the `verification-evidence` rule asks a stage to record."""

    checks: list[Check]
    head: str
    finished: str
    dirty: list[str]
    #: A reused run has no new wait row. Use the recorded start to compute
    #: duration and report it as unknown for older entries without a start.
    started: str = "unknown"
    #: The tested tree's identity before and after the run. Equal and not
    #: `unknown` means a complete run really tested one tree; a reuse compares
    #: against this pair, never against `head` plus the dirty list alone.
    tree_before: str = "unknown"
    tree_after: str = "unknown"
    selection_base: str = "unresolved"
    #: The merge-base commit used to compute required test scope against the
    #: actual merge target, before retaining completed case outcomes.
    selection_baseline: str = "unresolved"
    #: Which selector chose the application tests (`affected.PREDICTION`,
    #: `affected.MAP`, `affected.WHOLE`, or `affected.RULE`), and its backend
    #: and model or why the prediction was not used.
    selector: str = "unresolved"
    selector_detail: str = ""
    #: The test group (`adlc`, `application`, or `mixed`) and the application
    #: selection mode (`full` runs whole suites; `reach` runs the modules the
    #: changed files can reach) are independent facts of one run.
    test_group: str = "application"
    selection_mode: str = "reach"
    #: This run's own place in the local verification record, once recorded.
    seq: int | None = None
    #: Set only when this run is a reuse: the `seq` of the record it reused.
    reused_from: int | None = None
    #: Each suite's selected modules, or `ALL`; empty when no selection ran.
    selected_modules: dict[str, Any] = field(default_factory=dict)
    #: A note about the local verification record itself — malformed, wrong
    #: shape — printed in the block rather than silently discarded.
    record_warning: str | None = None
    #: The machine that ran the checks (`machine()`); a reuse carries its
    #: source's. Empty for a run recorded before the field existed.
    machine: dict[str, Any] = field(default_factory=dict)
    #: Whole seconds the test phase waited for the machine-wide heavy-run lock;
    #: includes an expired acquisition, even though no test started.
    #: A reuse or a check that needed no acquisition leaves it `None`.
    waited_seconds: int | None = None
    scope: str = "static"
    final_result: str | None = None
    suites: dict[str, Any] = field(default_factory=dict)
    #: A debug or base run's own `passed`, `failed`, or `incomplete`. It is a
    #: separate field, so such a report never states a `final_result` a
    #: final-evidence reader could accept.
    result: str | None = None
    #: The open stage run's stage and the phase the run is attributed to
    #: (`_attributed_phase`), for a debug or base run.
    stage: str | None = None
    phase: str | None = None
    #: The `seq` of the open stage run's row, for a debug or base run. Two
    #: implement runs can start in one second, so only this ties an entry to
    #: its run; the printed `run:` is the entry's own `seq`.
    stage_run: int | None = None
    #: A debug run's `-k` and `-m` narrow; a narrowed run covers part of its
    #: selection, so the implement finish check accepts it for nothing.
    keyword: str | None = None
    marker: str | None = None
    #: A named debug run with `--rerun` executed every selected case and
    #: retained no earlier outcome; `environment` holds the variables that
    #: `--env` set for its test processes. An outcome of a run with
    #: `environment` supplies no retention evidence and settles no delivery
    #: obligation, because a run without the variable did not repeat it.
    rerun: bool = False
    environment: dict[str, str] | None = None
    generated_records: str = ""
    feature_reader_modules: list[str] | None = None
    #: Whether a feature-selected run completed its whole required selection
    #: (`required_selection_complete`); `None` for a run that is not
    #: feature-selected.
    required_selection_complete: bool | None = None
    slug: str = ""
    #: A debug run's printed base proof of each failed case (`proof_lines`);
    #: printed only, never recorded.
    proof_lines: list[str] = field(default_factory=list)
    delivery_proof: dict[str, Any] | None = None
    admission: dict[str, Any] | None = None
    #: Digest of `regression.settings_text(root)` for debug runs, so whole-run
    #: review reuse verifies active policy equivalence.
    policy: str | None = None
    root: Path | None = None

    @property
    def passed(self) -> bool:
        if self.scope == "base":
            # A failure at the base is the proof the run exists to record, so
            # only a run that did not complete every named case fails.
            return self.result in ("passed", "failed")
        return all(
            check.passed or self.flaky_check(check) for check in self.checks
        ) and (
            self.scope == "static"
            or (self.result if self.scope == "debug" else self.final_result) == "passed"
        )

    def flaky_check(self, check: Check) -> bool:
        """Preserve the failed command exit and accept only its owned retries."""
        return bool(
            self.scope == "final"
            and self.one_tree
            and check.name == "tests"
            and check.returncode not in (None, 0)
            and check.stopped is None
            and check.failed_tests
            and any(
                check.command == command.get("command")
                and check.returncode == command.get("returncode")
                and set(check.failed_tests) <= set(command.get("failed", []))
                and len(command.get("failed", []))
                == len(check.failed_tests) + check.failed_tests_more
                and all(
                    case_outcome(node, suite["cases"].get(node, {}), root=self.root)
                    == "flaky"
                    for node in command["failed"]
                )
                for suite in self.suites.values()
                for command in suite.get("retry_commands", [])
            )
        )

    @property
    def one_tree(self) -> bool:
        """A complete run saw one tree from start to finish: the tree hash
        before the first command equals the hash after the last one, and
        neither is `unknown`.

        Equality alone is not enough: two `unknown` hashes are equal but prove
        nothing, so an unresolvable tree is never reusable either.
        """
        return self.tree_before == self.tree_after and self.tree_before != "unknown"


class _Tail:
    """A ring of the last lines, bounded by count and by bytes.

    The byte bound is the one that matters: a line count alone lets one
    pathological line hold the whole log in memory, which is exactly what this
    exists to prevent.
    """

    def __init__(self) -> None:
        self.lines: deque[str] = deque()
        self.size = 0  # encoded bytes, newline included, of every kept line

    def add(self, line: str) -> None:
        # Evict before appending, and count what the line costs on the wire:
        # a bound in characters lets a multibyte line hold several times the
        # stated bytes, and a deque that evicts on its own leaves `size` counting
        # lines it no longer holds.
        incoming = _byte_length(line)
        if incoming > MAX_TAIL_BYTES:
            # One line larger than the whole bound keeps its end, where a
            # summary or an assertion would be; the bound stays a bound.
            line = _last_bytes(line, MAX_TAIL_BYTES - 1)
            incoming = _byte_length(line)
        while self.lines and (
            len(self.lines) >= MAX_TAIL_LINES or self.size + incoming > MAX_TAIL_BYTES
        ):
            self.size -= _byte_length(self.lines.popleft())
        self.lines.append(line)
        self.size += incoming

    def take(self) -> list[str]:
        taken = list(self.lines)
        self.lines.clear()
        self.size = 0
        return taken


def _byte_length(line: str) -> int:
    return len(line.encode("utf-8")) + 1


def _last_bytes(text: str, limit: int) -> str:
    """The end of `text` that fits in `limit` encoded bytes."""
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    return encoded[-limit:].decode("utf-8", errors="ignore")


def _disable_git_fsmonitor(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a child environment with `core.fsmonitor=false` appended via
    `GIT_CONFIG_COUNT`, preserving any caller-supplied Git config entries.

    A host with `core.fsmonitor=true` spawns a detached `git fsmonitor--daemon`
    that inherits open stdout/stderr pipes from short-lived test/check
    subprocesses and holds them open until the inactivity timeout fires.
    """
    child = dict(os.environ if env is None else env)
    raw_count = child.get("GIT_CONFIG_COUNT", "").strip()
    try:
        count = int(raw_count) if raw_count else 0
    except ValueError:
        count = 0
    if count < 0:
        count = 0
    if (
        count > 0
        and child.get(f"GIT_CONFIG_KEY_{count - 1}") == "core.fsmonitor"
        and child.get(f"GIT_CONFIG_VALUE_{count - 1}") == "false"
    ):
        return child
    child[f"GIT_CONFIG_KEY_{count}"] = "core.fsmonitor"
    child[f"GIT_CONFIG_VALUE_{count}"] = "false"
    child["GIT_CONFIG_COUNT"] = str(count + 1)
    return child


def run_check(
    name: str,
    command: tuple[str, ...],
    cwd: Path,
    *,
    echo: TextIO | None = None,
    events_path: Path | None = None,
    suite: str = "",
    expected: list[str] | None = None,
    owned: bool = False,
    env: Mapping[str, str] | None = None,
    wall_seconds: float | None = None,
    operation: str | None = None,
    progress_stream: TextIO | None = None,
) -> Check:
    """Monitor output, recorded progress, process exit, and owned-child cleanup.

    A command with `events_path` runs as an owned process group; `owned` gives
    the same cleanup to a command that records no case event.
    """
    check = Check(name=name, command=" ".join(command))
    tail = _Tail()
    began = last_progress = time.monotonic()
    cleanup_began = None
    events = PytestCaseEvents(expected) if events_path is not None else None
    retry_total = (
        len(expected) if operation == "retry" and expected is not None else None
    )
    last_reported_done = 0

    def capture_events_limit() -> None:
        if events_path is not None and check.signal_events_limit is None:
            try:
                check.signal_events_limit = events_path.stat().st_size
            except OSError:
                check.signal_events_limit = 0

    def capture_stop() -> None:
        nonlocal cleanup_began
        cleanup_began = time.monotonic()
        capture_events_limit()

    def emit_retry_progress() -> tuple[int, int, int]:
        nonlocal last_reported_done
        if retry_total is None or events is None:
            return 0, 0, 0
        done, passed, failed = events.completed_summary()
        if done != last_reported_done:
            last_reported_done = done
            remaining = max(0, retry_total - done)
            if progress_stream is not None:
                progress_stream.write(
                    f"adlc: retry progress ({suite}): {done}/{retry_total} done, "
                    f"{remaining} remaining ({passed} passed, {failed} failed)\n"
                )
                progress_stream.flush()
        return done, passed, failed

    process = heavy_run.start(
        list(command),
        owned=events is not None or owned,
        on_signal=capture_stop,
        cwd=cwd,
        env=_disable_git_fsmonitor(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
    )
    if retry_total is not None and progress_stream is not None:
        progress_stream.write(
            f"adlc: retrying {retry_total} failed {suite} case(s) "
            f"(0/{retry_total} done, {retry_total} remaining)\n"
        )
        progress_stream.flush()
    pending = ""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    try:
        assert process.stdout is not None
        os.set_blocking(process.stdout.fileno(), False)
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            output_open = True
            while True:
                if events is not None and events_path is not None:
                    before = events.progress_count
                    events.read(events_path)
                    if events.progress_count != before:
                        last_progress = time.monotonic()
                done, _, _ = emit_retry_progress()
                now = time.monotonic()
                exited = heavy_run.poll_cleanup(process)
                if not output_open and exited:
                    break
                if heavy_run.stopping() and check.stopped is None:
                    check.stopped = "a termination signal stopped the recorded command"
                elif (
                    wall_seconds is not None
                    and check.stopped is None
                    and now - began >= wall_seconds
                ):
                    counts = (
                        f"; {done}/{retry_total} done, "
                        f"{max(0, retry_total - done)} remaining"
                        if retry_total is not None
                        else ""
                    )
                    check.stopped = (
                        f"{suite} {operation or name} stopped after {now - began:.0f} s "
                        f"(limit {wall_seconds:.0f} s){counts}"
                    )
                    check.wall_timed_out = True
                    capture_events_limit()
                elif (
                    events is not None
                    and check.stopped is None
                    and now - last_progress >= INACTIVITY_SECONDS
                ):
                    check.stopped = (
                        f"{suite} {name} stopped after {now - last_progress:.0f} s without valid test progress; "
                        f"last accepted event: {events.last_event or 'none'}"
                    )
                if check.stopped is not None:
                    heavy_run.stop(process)
                    exited = heavy_run.poll_cleanup(process)
                progress_op = (
                    "cleanup"
                    if check.stopped
                    else (
                        f"retry ({done}/{retry_total} done, "
                        f"{max(0, retry_total - done)} remaining)"
                        if retry_total is not None
                        else (operation or name)
                    )
                )
                heavy_run.update_progress(
                    suite,
                    progress_op,
                    now - last_progress,
                    events.last_event if events is not None else "",
                    now,
                    INACTIVITY_SECONDS if events is not None else None,
                )
                if exited and not output_open:
                    break
                timeout = MONITOR_SECONDS
                if events is not None and check.stopped is None:
                    timeout = min(
                        timeout, max(0, INACTIVITY_SECONDS - (now - last_progress))
                    )
                if wall_seconds is not None and check.stopped is None:
                    timeout = min(timeout, max(0, wall_seconds - (now - began)))
                for key, _ in selector.select(timeout):
                    try:
                        chunk = os.read(key.fd, CHUNK_BYTES)
                    except BlockingIOError:
                        continue
                    if events is None and chunk:
                        last_progress = time.monotonic()
                    pending += decoder.decode(chunk, final=not chunk)
                    if not chunk:
                        selector.unregister(process.stdout)
                        output_open = False
                    *complete, pending = pending.split("\n")
                    for line in complete:
                        _absorb(check, tail, line)
                        _echo(echo, line)
                    pending = _last_bytes(pending, MAX_TAIL_BYTES)
        if pending:
            _absorb(check, tail, pending)
            _echo(echo, pending)
    finally:
        if heavy_run.stopping():
            check.stopped = "a termination signal stopped the recorded command"
            check.wall_timed_out = False
        heavy_run.stop(process)
        while not heavy_run.poll_cleanup(process):
            time.sleep(heavy_run.POLL_SECONDS)
        if process.stdout is not None:
            process.stdout.close()
        check.returncode = process.wait()
        if events is not None and events_path is not None and check.stopped is None:
            events.read(events_path)
            emit_retry_progress()
        if retry_total is not None and progress_stream is not None and check.wall_timed_out:
            progress_stream.write(f"adlc: {check.stopped}\n")
            progress_stream.flush()
        ended = time.monotonic()
        check.cleanup_seconds = (
            max(0, ended - cleanup_began) if cleanup_began is not None else 0.0
        )
        check.seconds = round(ended - began - check.cleanup_seconds)
        heavy_run.clear_progress()
    if check.stopped:
        check.decision.append(check.stopped)
        tail.add(check.stopped)
        _echo(echo, check.stopped)
    if not check.passed:
        check.tail = tail.take()
    return check


def _echo(echo: TextIO | None, line: str) -> None:
    """Pass one line of a command's output on as it arrives."""
    if echo is not None:
        echo.write(line + "\n")
        echo.flush()


def _absorb(check: Check, tail: _Tail, line: str) -> None:
    """Parse the one line, then let it go."""
    tail.add(line)
    stripped = line.strip()
    if _DECISION.match(stripped):
        check.decision.append(stripped)
    failed = _FAILED.match(stripped)
    if failed:
        if len(check.failed_tests) < MAX_FAILED_TESTS:
            check.failed_tests.append(failed.group(1))
        else:
            check.failed_tests_more += 1
    if _SUMMARY_LINE.search(line):
        counted = {word: int(number) for number, word in _SUMMARY.findall(line)}
        if counted:
            check.summaries.append(counted)


def relevant_dirty(root: Path, slug: str) -> list[str]:
    """The uncommitted paths that change the tested implementation state.

    An inert path (`affected.is_inert`) is left out, as the result's identity
    (`affected.tree_hash`) leaves it out: no check can observe it.
    """
    dirty = uncommitted(root, slug)
    if not dirty:
        return []
    inert = affected.inert_checker(root)
    return [path for path in dirty if not inert(path)]


def uncommitted(root: Path, slug: str) -> list[str]:
    """Every uncommitted path outside the feature's selected workspace.

    The workspace holds stage protocol and reporting, so a change there
    cannot change what the tests see.
    """
    try:
        result = subprocess.run(
            # `-uall` lists every untracked file. Without it git collapses a
            # whole untracked directory into `docs/`, and a path inside the
            # feature's own workspace would then read as a relevant change.
            # `-z` separates entries with NUL and never quotes a path, so a
            # space, a quote, or a non-ASCII name arrives as written, and a
            # rename arrives as two entries — the destination, then the source
            # — instead of one `old -> new` line that reads as neither.
            ["git", "status", "--porcelain", "-z", "-uall"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return []  # not a directory this process can run git in
    if result.returncode != 0:
        return []
    try:
        excluded = f"{workspace.relative_workspace_dir(root, slug).as_posix()}/"
    except ValueError:
        excluded = ""
    paths: set[str] = set()
    entries = result.stdout.split("\0")
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) < 4:
            continue
        status, path = entry[:2], entry[3:]
        candidates = [path]
        if ("R" in status or "C" in status) and index < len(entries):
            # Both sides of a rename or copy change the tested tree: the
            # source is gone and the destination is new.
            candidates.append(entries[index])
            index += 1
        paths.update(
            c for c in candidates if c and (not excluded or not c.startswith(excluded))
        )
    return sorted(paths)


_DeliveryRequest = Callable[[Path, str, str, str, bool], tuple[affected.Decision, str]]
_delivery_request: ContextVar[_DeliveryRequest | None] = ContextVar(
    "delivery_request", default=None
)
#: Configured command checks carried from an earlier clean passing run
#: (`_covered_checks`), by name. Every selection in `run_with_wait`,
#: `run_for_merge`, and `run_debug_cases` reads it, so prerequisites, lock
#: admission, and starts agree.
_carried_checks: ContextVar[Mapping[str, Check]] = ContextVar(
    "carried_checks", default=MappingProxyType({})
)
#: Debug requests by check, including changes since a full pass or failed
#: delivery cases. Explicit full runs and delivery never use these overrides.
_full_pass_requests: ContextVar[Mapping[str, _CheckSelectionContext]] = ContextVar(
    "full_pass_requests", default=MappingProxyType({})
)


@contextlib.contextmanager
def delivery_selections() -> Iterator[None]:
    """Share classification and reader analysis for one preparation and its admission checks."""

    @functools.cache
    @config.selection_inputs()
    def classify(
        root: Path, slug: str, target: str, tree: str
    ) -> tuple[affected.Decision, str, affected.ReachResolution]:
        resolution = affected.ReachResolution(tree)
        try:
            decision, base = affected.decide(
                slug, root=root, target=target, deferred=resolution
            )
        except Exception as error:
            decision, base = _unresolved_request(error)
        return decision, base, resolution

    @functools.cache
    def select(
        root: Path, slug: str, target: str, tree: str, predict: bool
    ) -> tuple[affected.Decision, str]:
        decision, base, resolution = classify(root, slug, target, tree)
        if base == "unresolved":
            return decision, base
        return resolution.finish(root, slug, decision, predict=predict), base

    token = _delivery_request.set(select)
    try:
        yield
    finally:
        _delivery_request.reset(token)


def _request(
    slug: str,
    selection_mode: str,
    root: Path | None = None,
    target: str | None = None,
    predict: bool = True,
    *,
    tree: str | None = None,
) -> tuple[affected.Decision, str]:
    try:
        select = _delivery_request.get()
        if (
            select is not None
            and selection_mode == "reach"
            and root is not None
            and target is not None
        ):
            if tree is None:
                tree = affected.tree_hash(root, slug)
            if tree != "unknown":
                return select(root.resolve(), slug, target, tree, predict)
        return affected.decide(
            slug, mode=selection_mode, root=root, target=target, predict=predict
        )
    except Exception as error:
        return _unresolved_request(error)


def _unresolved_request(error: Exception) -> tuple[affected.Decision, str]:
    return (
        affected.Decision(
            (),
            f"unresolved inputs: {error}",
            test_group="mixed",
            suite_problems={
                suite: f"unresolved: {error}"
                for suite in ("adlc", "unit", "integration")
            },
        ),
        "unresolved",
    )


def _expand_env(root: Path, overrides: Mapping[str, str]) -> dict[str, str]:
    """Merge `overrides` into `os.environ`, expanding `{root}` to `root.resolve()`."""
    resolved = str(root.resolve())
    merged = dict(os.environ)
    for key, value in overrides.items():
        merged[key] = value.replace("{root}", resolved)
    return merged


def _path_matches_check(path: str, cfg_check: config.CheckConfig) -> bool:
    """True when `path` falls under `cfg_check.paths` and outside `exclude_paths`."""
    return affected.path_matches_check_inputs(
        path, cfg_check, include_invalidate_on=False
    )


def _suite_selection(root: Path, suite: str) -> str:
    """Configured selection mode for `suite` (`reach`, `changed-tests`, or `none`)."""
    suite_cfg = config.load_config(root).pytest_suites.get(suite)
    return (
        suite_cfg.selection
        if suite_cfg is not None
        else config.SUITE_SELECTION_REACH
    )


def _suite_uses_reach(root: Path, suite: str) -> bool:
    return _suite_selection(root, suite) == config.SUITE_SELECTION_REACH


def _suite_enabled(root: Path, suite: str) -> bool:
    return _suite_selection(root, suite) != "none"


def _check_selected(
    cfg_check: config.CheckConfig,
    decision: affected.Decision,
    *,
    selection_mode: str,
    selection_base: str = "",
    include_disabled: bool = False,
) -> bool:
    """True when `cfg_check` must run for `decision` under `selection_mode`."""
    if not cfg_check.enabled and not include_disabled:
        return False
    if cfg_check.name in _carried_checks.get():
        return False
    if (
        selection_mode == "full"
        or selection_base == "unresolved"
        or decision.baseline == "unresolved"
        or not cfg_check.paths
    ):
        return True
    return any(_path_matches_check(path, cfg_check) for path in decision.changed)


def deferred_check_names(root: Path) -> tuple[str, ...]:
    """Configured check names that defer when prerequisites are unsatisfied."""
    return tuple(
        c.name
        for c in config.load_config(root).checks
        if c.enabled and bool(c.requires)
    )


def final_check_names(
    root: Path, *, include_disabled: bool = False
) -> tuple[str, ...]:
    """Configured `scope: final` check names (enabled only by default)."""
    return tuple(
        c.name
        for c in config.load_config(root).checks
        if (c.enabled or include_disabled) and c.scope == "final"
    )


def _final_command_check_names(root: Path | None) -> tuple[str, ...]:
    """Configured final-scope command check names, plus historical browser names."""
    if root is None:
        return ("frontend-tests", *kpi.BROWSER_CHECKS)
    configured = tuple(
        c.name for c in config.load_config(root).checks if c.scope == "final"
    )
    return tuple(dict.fromkeys((*configured, *kpi.BROWSER_CHECKS)))


def _selected_final_checks(
    root: Path,
    decision: affected.Decision,
    selection_mode: str,
    *,
    selection_base: str = "",
    deferred: bool | None = None,
    include_disabled: bool = False,
) -> list[config.CheckConfig]:
    """Return selected final-scope `CheckConfig` entries, optionally filtered by
    `requires`."""
    selected: list[config.CheckConfig] = []
    for cfg_check in config.load_config(root).checks:
        if cfg_check.scope != "final":
            continue
        if deferred is not None and bool(cfg_check.requires) != deferred:
            continue
        if _check_selected(
            cfg_check,
            decision,
            selection_mode=selection_mode,
            selection_base=selection_base,
            include_disabled=include_disabled,
        ):
            selected.append(cfg_check)
    return selected


def _git_lines(root: Path, args: list[str], environment: dict[str, str]) -> list[str]:
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", *args],
        capture_output=True,
        text=True,
        check=False,
        env=_disable_git_fsmonitor(environment),
        timeout=BROWSER_PREREQUISITE_SECONDS,
    )
    if result.returncode != 0:
        raise ValueError(f"git rev-parse exited {result.returncode}")
    return result.stdout.splitlines()


def _checkout_is_primary(root: Path) -> str | None:
    """None when `root` is the primary checkout, else the reason it is not or
    cannot be told.

    Git's repository-local variables select a repository regardless of `-C`, so
    an inherited `GIT_DIR` of the primary checkout makes a worktree report
    `primary`: the discovery runs without the variables that
    `git rev-parse --local-env-vars` lists.
    """
    try:
        local = set(_git_lines(root, ["--local-env-vars"], dict(os.environ)))
        environment = {k: v for k, v in os.environ.items() if k not in local}
        lines = _git_lines(
            root, ["--absolute-git-dir", "--git-common-dir"], environment
        )
        if len(lines) != 2:
            return (
                f"git rev-parse printed {len(lines)} lines, so the checkout is unknown"
            )
        same = Path(lines[0]).resolve() == (root / lines[1]).resolve()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return f"the checkout could not be determined ({type(error).__name__})"
    return (
        None if same else "the checkout is a linked worktree, not the primary checkout"
    )


def _origin_answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=BROWSER_ORIGIN_SECONDS) as response:
            return 200 <= response.status < 300
    except (OSError, ValueError):
        return False


def _read_json_object(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _read_results_counts(path: Path) -> dict[str, int]:
    """Read structured pass/skip/fail counts from an optional JSON results file."""
    data = _read_json_object(path)
    cases = data.get("cases") if data is not None else None
    if not isinstance(cases, list):
        return {}
    counts: dict[str, int] = {}
    for case in cases:
        if not isinstance(case, dict):
            continue
        status = case.get("status")
        word = (
            "passed"
            if status == "passed"
            else "skipped" if status == "skipped" else "failed"
        )
        counts[word] = counts.get(word, 0) + 1
    return counts


@dataclass(frozen=True)
class _CheckSelectionContext:
    """Selection request context supplied to an opted-in command check."""

    mode: str
    baseline: str
    tree: str
    changed_paths: tuple[str, ...] | None
    #: The full run whose tree is `baseline`; None when the request describes
    #: the whole feature.
    full_run: int | None = None
    purpose: str | None = None
    repair_run: int | None = None
    failed_tests: tuple[str, ...] = ()

    @property
    def changed_paths_sha256(self) -> str | None:
        if self.mode != "changed" or self.changed_paths is None:
            return None
        payload = json.dumps(
            list(self.changed_paths), ensure_ascii=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


def _build_check_selection_context(
    decision: affected.Decision,
    *,
    selection_mode: str,
    selection_base: str = "",
    tree: str = "",
    root: Path | None = None,
    slug: str | None = None,
    purpose: str | None = None,
) -> _CheckSelectionContext:
    """Build the request context for opted-in checks from the selecting decision.

    When `root` and `slug` are given, excludes that feature's active and archived
    workspace directories from `changed_paths` (and `changed_paths_sha256`) so
    lifecycle record edits do not invalidate `focused` selections, while keeping
    all other repository-wide paths intact for `ADLC_CHECK_INPUT`.
    """
    decision_baseline = decision.baseline
    effective_base = selection_base or decision_baseline
    resolved_tree = tree or "unknown"
    if selection_mode == "full" or purpose == "delivery":
        return _CheckSelectionContext(
            mode="full",
            purpose=purpose,
            baseline=effective_base or "unresolved",
            tree=resolved_tree,
            changed_paths=None,
        )
    invalid_bases = {"", "unresolved", "unknown"}
    if (
        selection_base in invalid_bases
        or decision_baseline in invalid_bases
        or tree in ("", "unknown")
    ):
        unavailable_base = (
            "unresolved"
            if "unresolved" in (selection_base, decision_baseline)
            else (effective_base or "unresolved")
        )
        return _CheckSelectionContext(
            mode="unavailable",
            purpose=purpose,
            baseline=unavailable_base,
            tree=resolved_tree,
            changed_paths=None,
        )
    excluded: tuple[str, ...] = ()
    if root is not None and slug:
        try:
            excluded = (
                workspace.active_workspace_dir(root, slug).relative_to(root).as_posix(),
                workspace.archived_workspace_dir(root, slug).relative_to(root).as_posix(),
            )
        except ValueError:
            excluded = ()
    paths = tuple(
        sorted(
            {
                cleaned
                for path in decision.changed
                if (cleaned := path.removeprefix("./"))
                and not any(
                    cleaned == prefix or cleaned.startswith(prefix + "/")
                    for prefix in excluded
                )
            }
        )
    )
    return _CheckSelectionContext(
        mode="changed",
        purpose=purpose,
        baseline=effective_base,
        tree=resolved_tree,
        changed_paths=paths,
    )


def _validate_project_test_id(
    raw_id: Any, root: Path
) -> tuple[str, str | None] | None:
    """Validate raw `<repo-relative-posix-path>[::<case-name>]` before redaction."""
    if not isinstance(raw_id, str) or not raw_id:
        return None
    if any(
        unicodedata.category(ch) == "Cc" or ch in ("\u2028", "\u2029")
        for ch in raw_id
    ):
        return None
    if "::" in raw_id:
        path_part, case_name = raw_id.split("::", 1)
        if not case_name or not case_name.strip():
            return None
    else:
        path_part, case_name = raw_id, None
    if not path_part or path_part.startswith(("/", "\\", "~")) or "\\" in path_part:
        return None
    segments = path_part.split("/")
    if ":" in segments[0] or any(segment in ("", ".", "..") for segment in segments):
        return None
    resolved_root = root.resolve()
    try:
        candidate = (resolved_root / PurePosixPath(path_part)).resolve()
    except OSError:
        return None
    if candidate == resolved_root or not candidate.is_relative_to(resolved_root):
        return None
    return path_part, case_name


def _redact_project_identifier(
    path_part: str, case_name: str | None, root: Path
) -> str:
    """Single write point for project-reported test identifiers after validation.

    The validated repository-relative `<path_part>` receives secret-shape
    redaction only so repository directories such as `home/` or `users/` stay
    intact. Checkout-root and workstation home-directory scrubbing run on the
    `<case_name>` suffix after `::` only.
    """
    redacted_path = linear.redact_secret_shaped(path_part)
    if case_name is None:
        return redacted_path
    redacted_case = linear.redact_secret_shaped(case_name)
    resolved_root = root.resolve()
    root_variants = sorted(
        {
            variant
            for variant in (
                str(resolved_root),
                str(root),
                resolved_root.as_posix(),
                root.as_posix(),
            )
            if variant and variant not in ("/", "\\")
        },
        key=len,
        reverse=True,
    )
    for variant in root_variants:
        redacted_case = redacted_case.replace(variant, LOCAL_PATH_PLACEHOLDER)
    redacted_case = _LOCAL_PATH_PATTERN.sub(LOCAL_PATH_PLACEHOLDER, redacted_case)
    return f"{redacted_path}::{redacted_case}"


def _counts_from_cases(cases: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for case in cases:
        status = case.get("status")
        if status in PROJECT_COMPLETED_STATUSES:
            counts[status] = counts.get(status, 0) + 1
    return counts


def _project_selection_unrun(selection: Mapping[str, Any]) -> list[str]:
    """Derive unrun identifiers by subtracting completed case entries from `selected`."""
    selected = [str(item) for item in selection.get("selected") or []]
    completed = Counter(
        str(case.get("id", ""))
        for case in selection.get("cases") or []
        if isinstance(case, Mapping)
        and case.get("status") in PROJECT_COMPLETED_STATUSES
    )
    unrun: list[str] = []
    for item in selected:
        if completed[item] > 0:
            completed[item] -= 1
        else:
            unrun.append(item)
    return unrun


def _project_selection_summary(
    selection: Mapping[str, Any],
) -> tuple[list[str], int, int, int, int, list[str]]:
    """Return `(selected, ran, passed, failed, skipped, unrun)` for one selection record."""
    selected = [str(item) for item in selection.get("selected") or []]
    cases = [c for c in selection.get("cases") or [] if isinstance(c, Mapping)]
    counts = _counts_from_cases(cases)
    passed = counts.get("passed", 0)
    failed = counts.get("failed", 0)
    skipped = counts.get("skipped", 0)
    ran = passed + failed + skipped
    unrun = _project_selection_unrun(selection)
    return selected, ran, passed, failed, skipped, unrun


def _selection_scope_label(selection: Mapping[str, Any]) -> str:
    """The printed scope of one selection record; a focused result never reads
    as full coverage, and names the full run that its request starts from."""
    scope = str(selection.get("scope") or "")
    if scope != "focused":
        return scope
    full_run = selection.get("full_run")
    since = f"; changes since full run {full_run}" if full_run is not None else ""
    due = "; full suite due at delivery" if selection.get("purpose") == "before-delivery" else ""
    return f"focused (not full coverage{since}{due})"


def _format_selection_ids(items: Sequence[str], slug: str) -> str:
    shown = ", ".join(items[:MAX_PRINTED_FAILURES])
    extra = len(items) - MAX_PRINTED_FAILURES
    if extra > 0:
        location = (
            f"<git-common-dir>/adlc/verification/{slug}.yml"
            if slug
            else "the local verification record"
        )
        return f"{shown} and {extra} more — inspect {location}"
    return shown


def _pytest_id_sample(nodes: Sequence[str], root: Path) -> str:
    """Quote and redact only the display copy. Keep the exact IDs for selection."""
    shown = []
    for node in nodes[:MAX_PRINTED_FAILURES]:
        path, _, case = node.partition("::")
        shown.append(repr(_redact_project_identifier(path, case or None, root)))
    sample = ", ".join(shown)
    if len(nodes) > len(shown):
        sample += f" (+{len(nodes) - len(shown)} more)"
    if _byte_length(sample) > MAX_TAIL_BYTES:
        prefix = sample.encode()[: MAX_TAIL_BYTES - _byte_length("...")]
        return prefix.decode(errors="ignore") + "..."
    return sample


def _base_selection_record(
    context: _CheckSelectionContext,
    *,
    status: str,
    scope: str | None = None,
    reason: str | None = None,
    selected: list[str] | None = None,
    cases: list[dict[str, str]] | None = None,
    problem: str | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {"mode": context.mode}
    if context.purpose:
        record["purpose"] = context.purpose
    if context.repair_run is not None:
        record["repair_run"] = context.repair_run
    sha = context.changed_paths_sha256
    if sha is not None:
        record["changed_paths_sha256"] = sha
    if context.full_run is not None:
        record["full_run"] = context.full_run
    if scope is not None:
        record["scope"] = scope
    if reason is not None:
        record["reason"] = reason
    record["status"] = status
    record["selected"] = list(selected) if selected is not None else []
    record["cases"] = list(cases) if cases is not None else []
    if problem is not None:
        record["problem"] = problem
    return record


def _parse_project_selection_results(
    results_path: Path,
    root: Path,
    *,
    request_id: str,
    context: _CheckSelectionContext,
) -> tuple[dict[str, Any], dict[str, int], list[str], int]:
    """Validate an opted-in check's `results_json` on raw IDs, then redact once."""

    def refuse(
        status: str,
        problem: str,
        *,
        scope: str | None = None,
        reason: str | None = None,
        counts: dict[str, int] | None = None,
    ) -> tuple[dict[str, Any], dict[str, int], list[str], int]:
        return (
            _base_selection_record(
                context,
                status=status,
                scope=scope,
                reason=reason,
                problem=problem,
            ),
            dict(counts) if counts else {},
            [],
            0,
        )

    if not results_path.exists():
        return refuse("missing", "results_json is missing")
    data = _read_json_object(results_path)
    if data is None:
        return refuse("malformed", "results_json is malformed")
    version = data.get("version")
    raw_request_id = data.get("request_id")
    if (
        type(version) is not int
        or version != 1
        or not isinstance(raw_request_id, str)
        or not raw_request_id
    ):
        return refuse("malformed", "results_json is malformed")
    if raw_request_id != request_id:
        return refuse(
            "stale",
            "results_json request_id does not match this verification run",
        )
    raw_scope = data.get("scope")
    raw_reason = data.get("reason")
    raw_selected = data.get("selected")
    raw_cases = data.get("cases")
    fallback_counts = (
        _counts_from_cases([c for c in raw_cases if isinstance(c, dict)])
        if isinstance(raw_cases, list)
        else {}
    )
    valid_scope = (
        raw_scope
        if isinstance(raw_scope, str) and raw_scope in PROJECT_SELECTION_SCOPES
        else None
    )
    valid_reason = (
        raw_reason
        if isinstance(raw_reason, str) and raw_reason in PROJECT_SELECTION_REASONS
        else None
    )
    if (
        valid_scope is None
        or valid_reason is None
        or not isinstance(raw_selected, list)
        or not isinstance(raw_cases, list)
    ):
        return refuse(
            "malformed",
            "results_json is malformed",
            scope=valid_scope,
            reason=valid_reason,
            counts=fallback_counts,
        )
    parsed_selected: list[tuple[str, str, str | None]] = []
    seen_selected: set[str] = set()
    for item in raw_selected:
        parsed = _validate_project_test_id(item, root)
        if parsed is None or item in seen_selected:
            return refuse(
                "malformed",
                "results_json is malformed",
                scope=valid_scope,
                reason=valid_reason,
                counts=fallback_counts,
            )
        seen_selected.add(item)
        parsed_selected.append((item, parsed[0], parsed[1]))
    parsed_cases: list[tuple[str, str, str | None, str]] = []
    seen_cases: set[str] = set()
    for entry in raw_cases:
        if not isinstance(entry, dict):
            return refuse(
                "malformed",
                "results_json is malformed",
                scope=valid_scope,
                reason=valid_reason,
                counts=fallback_counts,
            )
        raw_id = entry.get("id")
        case_status = entry.get("status")
        parsed = _validate_project_test_id(raw_id, root)
        if (
            parsed is None
            or not isinstance(case_status, str)
            or case_status not in PROJECT_ALLOWED_CASE_STATUSES
            or raw_id in seen_cases
            or raw_id not in seen_selected
        ):
            return refuse(
                "malformed",
                "results_json is malformed",
                scope=valid_scope,
                reason=valid_reason,
                counts=fallback_counts,
            )
        seen_cases.add(raw_id)
        parsed_cases.append((raw_id, parsed[0], parsed[1], case_status))
    if not parsed_selected:
        return refuse(
            "empty",
            "selected test list is empty",
            scope=valid_scope,
            reason=valid_reason,
        )
    completed_raw = {
        raw_id
        for raw_id, _path_part, _case_name, case_status in parsed_cases
        if case_status in PROJECT_COMPLETED_STATUSES
    }
    raw_unrun_count = sum(
        1 for raw_id, _, _ in parsed_selected if raw_id not in completed_raw
    )
    redacted_selected = [
        _redact_project_identifier(path_part, case_name, root)
        for _raw_id, path_part, case_name in parsed_selected
    ]
    redacted_cases = [
        {
            "id": _redact_project_identifier(path_part, case_name, root),
            "status": case_status,
        }
        for _raw_id, path_part, case_name, case_status in parsed_cases
    ]
    counts = _counts_from_cases(redacted_cases)
    all_failed = [
        entry["id"] for entry in redacted_cases if entry["status"] == "failed"
    ]
    failed_tests = all_failed[:MAX_FAILED_TESTS]
    failed_tests_more = max(0, len(all_failed) - MAX_FAILED_TESTS)
    if context.mode in ("full", "unavailable") and valid_scope == "focused":
        status, problem = (
            "narrowed",
            "focused scope cannot satisfy full or unavailable request",
        )
    elif raw_unrun_count > 0:
        status, problem = (
            "incomplete",
            f"{raw_unrun_count} selected test(s) did not complete",
        )
    else:
        status, problem = "valid", None
    return (
        _base_selection_record(
            context,
            status=status,
            scope=valid_scope,
            reason=valid_reason,
            selected=redacted_selected,
            cases=redacted_cases,
            problem=problem,
        ),
        counts,
        failed_tests,
        failed_tests_more,
    )


def _missing_deferred_prerequisite(
    root: Path, cfg_check: config.CheckConfig
) -> str | None:
    """Return the first unsatisfied deferral condition for `cfg_check`, or None."""
    if cfg_check.requires.primary_checkout:
        not_primary = _checkout_is_primary(root)
        if not_primary:
            return not_primary
    if cfg_check.requires.urls:
        silent = [url for url in cfg_check.requires.urls if not _origin_answers(url)]
        if silent:
            return "no answer from " + ", ".join(silent)
    if cfg_check.requires.env:
        unset = [name for name in cfg_check.requires.env if not os.environ.get(name)]
        if unset:
            return ", ".join(unset) + " not set in the environment"
    return None


def _deferred_check_record(
    name: str,
    command: str,
    reason: str,
    started: Check | None = None,
    *,
    execution_fingerprint: str | None = None,
) -> Check:
    return Check(
        name,
        command,
        skipped=reason,
        decision=[f"{name} result: deferred — {reason}"],
        seconds=started.seconds if started else None,
        cleanup_seconds=started.cleanup_seconds if started else 0.0,
        execution_fingerprint=execution_fingerprint,
    )


def _redacted_check_record(
    name: str,
    check: Check,
    result: str,
    counts: dict[str, int],
    *,
    selection: dict[str, Any] | None = None,
    failed_tests: Sequence[str] = (),
    failed_tests_more: int = 0,
    execution_fingerprint: str | None = None,
    generated: bool = False,
) -> Check:
    """Record a check without stdout/stderr tail or raw decision lines.

    Non-opting checks keep `failed_tests` empty; opted-in selection checks pass
    redacted failed case identifiers parsed from validated `results_json`.
    """
    return Check(
        name,
        check.command,
        returncode=check.returncode,
        summaries=[counts] if counts else [],
        decision=[f"{name} result: {result}"],
        seconds=check.seconds,
        failed_tests=list(failed_tests),
        failed_tests_more=failed_tests_more,
        cleanup_seconds=check.cleanup_seconds,
        stopped=check.stopped,
        selection=selection,
        execution_fingerprint=execution_fingerprint,
        generated=generated or check.generated,
    )


def _run_configured_command_check(
    root: Path,
    cfg_check: config.CheckConfig,
    *,
    selection_context: _CheckSelectionContext,
    owned: bool = False,
    prerequisite_results: dict | None = None,
) -> Check:
    """Execute one configured `CheckConfig` command, honoring deferral,
    `results_json`, `selection`, and `redact_output`."""
    command_text = " ".join(cfg_check.command)
    execution_fingerprint = _check_execution_fingerprint(root, cfg_check)
    if bool(cfg_check.requires):
        missing = _missing_deferred_prerequisite(root, cfg_check)
        if missing:
            return _deferred_check_record(
                cfg_check.name,
                command_text,
                missing,
                execution_fingerprint=execution_fingerprint,
            )
    if cfg_check.prerequisite:
        results = prerequisite_results if prerequisite_results is not None else {}
        key = _prereq_key(cfg_check.prerequisite, _prerequisite_env(root))
        if key not in results:
            results.update(_run_prerequisites(root, [(cfg_check.prerequisite, _prerequisite_env(root))]))
        prerequisite = results.get(key)
        if prerequisite is not None and not prerequisite.passed:
            return Check(
                cfg_check.name,
                command_text,
                returncode=prerequisite.returncode or 1,
                execution_fingerprint=execution_fingerprint,
            )
    results_path = root / cfg_check.results_json if cfg_check.results_json else None
    if results_path is not None:
        results_path.unlink(missing_ok=True)
    if not cfg_check.selection:
        check = run_check(cfg_check.name, cfg_check.command, root, owned=owned)
        counts = _read_results_counts(results_path) if results_path is not None else {}
        if cfg_check.redact_output:
            return _redacted_check_record(
                cfg_check.name,
                check,
                "run" if check.passed else "failed",
                counts,
                execution_fingerprint=execution_fingerprint,
            )
        if counts and not check.summaries:
            check.summaries.append(counts)
        check.execution_fingerprint = execution_fingerprint
        return check
    context = selection_context
    if context.purpose == "before-delivery" and context.mode == "changed":
        context = _full_pass_requests.get().get(cfg_check.name, context)
    request_id = uuid.uuid4().hex
    payload: dict[str, Any] = {
        "version": 1,
        "request_id": request_id,
        "check": cfg_check.name,
        "mode": context.mode,
        "baseline": context.baseline,
        "tree": context.tree,
        "changed_paths": (
            list(context.changed_paths)
            if context.mode == "changed" and context.changed_paths is not None
            else None
        ),
    }
    if context.purpose:
        payload["purpose"] = context.purpose
    if context.failed_tests:
        payload["failed_tests"] = list(context.failed_tests)
    with tempfile.TemporaryDirectory(prefix="adlc-check-selection-") as temp_dir:
        input_path = Path(temp_dir) / "input.json"
        input_path.write_text(
            json.dumps(payload, indent=2) + "\n", encoding="utf-8"
        )
        child_env = {**os.environ, CHECK_INPUT_ENV: str(input_path)}
        check = run_check(
            cfg_check.name,
            cfg_check.command,
            root,
            owned=owned,
            env=child_env,
        )
    selection, counts, failed_tests, failed_tests_more = (
        _parse_project_selection_results(
            root / cfg_check.results_json,
            root,
            request_id=request_id,
            context=context,
        )
    )
    check.selection = selection
    check.failed_tests = failed_tests
    check.failed_tests_more = failed_tests_more
    if cfg_check.redact_output:
        return _redacted_check_record(
            cfg_check.name,
            check,
            "run" if check.passed else "failed",
            counts,
            selection=selection,
            failed_tests=failed_tests,
            failed_tests_more=failed_tests_more,
            execution_fingerprint=execution_fingerprint,
        )
    check.summaries = [counts] if counts else []
    check.execution_fingerprint = execution_fingerprint
    return check


def run_browser_suites(
    root: Path,
    decision: affected.Decision,
    selection_mode: str,
    *,
    owned: bool = False,
    prerequisite_results: dict | None = None,
    selection_base: str = "",
    tree: str = "",
    slug: str | None = None,
    deferred: bool | None = True,
    include_disabled: bool = False,
    purpose: str | None = None,
) -> list[Check]:
    """Run configured final-scope checks selected by `decision`."""
    context = _build_check_selection_context(
        decision,
        selection_mode=selection_mode,
        selection_base=selection_base or decision.baseline,
        purpose=purpose,
        tree=tree,
        root=root,
        slug=slug,
    )
    return _run_command_checks(
        root,
        _selected_final_checks(
            root,
            decision,
            selection_mode,
            deferred=deferred,
            include_disabled=include_disabled,
        ),
        owned=owned,
        prerequisite_results=prerequisite_results,
        selection_context=context,
    )


def _prerequisite_env(root: Path, suite: config.PytestSuiteConfig | None = None) -> dict[str, str]:
    python = suite.python if suite is not None else config.DEFAULT_PYTEST_PYTHON
    return {"VIRTUAL_ENV": str((root / python).parent.parent.absolute())}


def _run_command_checks(
    root: Path,
    checks: Sequence[config.CheckConfig],
    *,
    selection_context: _CheckSelectionContext,
    owned: bool = False,
    prerequisite_results: dict | None = None,
) -> list[Check]:
    prerequisites = prerequisite_results if prerequisite_results is not None else {}
    prerequisites.update(_run_prerequisites(root, [
        (check.prerequisite, _prerequisite_env(root))
        for check in checks
        if check.prerequisite
        and _prereq_key(check.prerequisite, _prerequisite_env(root)) not in prerequisites
        and _missing_deferred_prerequisite(root, check) is None
    ]))
    executed: list[Check] = []
    for check in checks:
        if heavy_run.stopping():
            executed.append(
                Check(
                    check.name,
                    " ".join(check.command),
                    returncode=None,
                    skipped="a termination signal stopped the run first",
                    stopped="a termination signal stopped the run first",
                )
            )
            continue
        try:
            executed.append(
                _run_configured_command_check(
                    root,
                    check,
                    owned=owned,
                    prerequisite_results=prerequisites,
                    selection_context=selection_context,
                )
            )
        except KeyboardInterrupt:
            if not heavy_run.stopping():
                raise
            executed.append(
                Check(
                    check.name,
                    " ".join(check.command),
                    returncode=None,
                    skipped="a termination signal stopped the run first",
                    stopped="a termination signal stopped the run first",
                )
            )
    return executed


def _prereq_key(
    command: tuple[str, ...], env_overrides: Mapping[str, str]
) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
    return (command, tuple(sorted(env_overrides.items())))


def _run_prerequisites(
    root: Path,
    specs: Sequence[tuple[tuple[str, ...], Mapping[str, str]]],
) -> dict[tuple[tuple[str, ...], tuple[tuple[str, str], ...]], Check]:
    """Run each distinct non-deferred prerequisite once per verification run."""
    results: dict[tuple[tuple[str, ...], tuple[tuple[str, str], ...]], Check] = {}
    for command, env_overrides in specs:
        if not command:
            continue
        key = _prereq_key(command, env_overrides)
        if key in results:
            continue
        if heavy_run.stopping():
            results[key] = Check(
                f"prerequisite:{command[-1]}",
                " ".join(command),
                returncode=None,
                skipped="a termination signal stopped the run first",
                stopped="a termination signal stopped the run first",
                generated=True,
            )
            continue
        merged_env = _expand_env(root, env_overrides)
        try:
            check = run_check(
                f"prerequisite:{command[-1]}", command, root, env=merged_env
            )
        except OSError:
            # A command that cannot start is a failed prerequisite; 127 is the
            # shell's exit code for a command that it does not find.
            check = Check(
                f"prerequisite:{command[-1]}", " ".join(command), returncode=127
            )
        except KeyboardInterrupt:
            if not heavy_run.stopping():
                raise
            results[key] = Check(
                f"prerequisite:{command[-1]}",
                " ".join(command),
                returncode=None,
                skipped="a termination signal stopped the run first",
                stopped="a termination signal stopped the run first",
                generated=True,
            )
            continue
        results[key] = _redacted_check_record(
            check.name, check, "run" if check.passed else "failed", {}, generated=True
        )
    return results


def _suite_readiness_problem(root: Path, suite: str) -> tuple[str, str, str] | None:
    """Run a pytest suite's configured `readiness_command`, returning
    `(command_text, detail, hint)` on failure or `None` when ready or unconfigured."""
    suite_cfg = config.load_config(root).pytest_suites.get(suite)
    if suite_cfg is None or not suite_cfg.readiness_command:
        return None
    try:
        python = suite_python(root, configured=suite_cfg.python)
    except StateError as error:
        return (shlex.join(suite_cfg.readiness_command), str(error), suite_cfg.readiness_hint)
    cmd = [
        python if token == "{python}" else token
        for token in suite_cfg.readiness_command
    ]
    try:
        probe = subprocess.run(
            cmd,
            cwd=root,
            env=_disable_git_fsmonitor(_expand_env(root, suite_cfg.env)),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return (shlex.join(cmd), str(error), suite_cfg.readiness_hint)
    if probe.returncode == 0:
        return None
    detail_lines = (probe.stderr or probe.stdout).strip().splitlines()
    detail = detail_lines[-1] if detail_lines else f"exit {probe.returncode}"
    return (shlex.join(cmd), detail, suite_cfg.readiness_hint)


@functools.cache
def machine() -> dict[str, Any]:
    """The host name and logical CPU count of this machine.

    Compare suite timings on the same machine. Hardware differences can
    look like a regression.
    """
    return {"host": socket.gethostname(), "logical_cpus": os.cpu_count()}


def describe_machine(described: dict[str, Any]) -> str:
    """One line for a recorded `machine`; `unknown` for a run without one."""
    if not described:
        return "unknown"
    parts = []
    if described.get("cpu"):
        parts.append(str(described["cpu"]))
    if described.get("physical_cores") is not None:
        parts.append(f"{described['physical_cores']} physical cores")
    if described.get("logical_cpus") is not None:
        parts.append(f"{described['logical_cpus']} logical CPUs")
    host = str(described.get("host", "unknown"))
    return f"{host} — {', '.join(parts)}" if parts else host


_delivery_admission: ContextVar[Callable[[], None] | None] = ContextVar(
    "delivery_admission", default=None
)


@contextlib.contextmanager
def delivery_admission(admit: Callable[[], None]) -> Iterator[None]:
    """Let the merge owner keep both resources from execution through push."""
    token = _delivery_admission.set(admit)
    try:
        yield
    finally:
        _delivery_admission.reset(token)


def admit_delivery() -> None:
    if admit := _delivery_admission.get():
        admit()


def delivery_identity(root: Path, slug: str) -> str:
    """Include local evidence and the reader map even on a fully reused pass."""
    def digest(path: Path) -> str | None:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None

    return _fingerprint({
        "tree": affected.tree_hash(root, slug),
        "environment": _normalized_execution_environment(root),
        "records": digest(_records_path(root, slug)),
        "readers": digest(reach.map_path(root)),
    })


class StalePreparation(Exception):
    """Admission observed changed inputs; release and prepare at a fresh position."""


def _preparation_identity(
    root: Path,
    slug: str,
    arguments: dict[str, Any],
    *,
    initial: bool = False,
) -> str:
    baseline = arguments["baseline"]
    if not arguments.get("cases") and (not initial or arguments["mode"] != "reach"):
        try:
            baseline = affected.selection_base(
                root, arguments.get("target"), feature=slug
            )
        except (ValueError, OSError, subprocess.SubprocessError):
            baseline = "unresolved"
    return _fingerprint(
        {
            "head": state.head(root),
            "tree": affected.tree_hash(root, slug),
            "selection_base": baseline,
            "settings": _execution_settings(root),
            "arguments": arguments,
        }
    )


class ExecutionRequired(Exception):
    """A selection with no case to execute found one that must execute."""


def _prepare_unchanged(
    root: Path,
    slug: str,
    decision: affected.Decision,
    runs: list[dict[str, Any]],
    mode: str,
    *,
    cases: dict[str, list[str]] | None = None,
    readers: dict[str, list[str]] | None = None,
    keyword: str | None = None,
    marker: str | None = None,
    retain_from: str = "final",
    delivery_shape: bool = False,
    target: str | None = None,
    records_snapshot: dict[str, str | None] | None = None,
    records_valid: Callable[[list[dict[str, Any]]], bool] | None = None,
) -> tuple[PreparedCases, Callable[[], bool]]:
    """Prepare the selected cases and return them with a check that the
    inputs of the preparation are unchanged since."""
    if records_snapshot is None:
        records_snapshot = {"digest": None}
        if slug and _records_path(root, slug).is_file():
            current, _ = _load_records(
                _records_path(root, slug), snapshot=records_snapshot
            )
            runs[:] = current
    arguments = {
        "decision": str(decision),
        "baseline": decision.baseline,
        "target": target,
        "mode": mode,
        "cases": cases,
        "readers": readers,
        "keyword": keyword,
        "marker": marker,
        "retain_from": retain_from,
        "delivery_shape": delivery_shape,
    }
    if _delivery_admission.get() or delivery_shape:
        heavy_run.report_step("comparing earlier test results", suite="verification")
    identity = _preparation_identity(root, slug, arguments, initial=True)
    prepared = prepare_selected_cases(
        root,
        slug,
        decision,
        runs,
        mode,
        retain_from=retain_from,
        delivery_shape=delivery_shape,
        cases=cases,
        readers=readers,
        keyword=keyword,
        marker=marker,
    )

    def unchanged() -> bool:
        if identity != _preparation_identity(root, slug, arguments):
            return False
        if not slug:
            return True
        path = _records_path(root, slug)
        with state.record_lock(workspace.workspace_dir(root, slug), shared=True):
            digest = (
                hashlib.sha256(path.read_bytes()).hexdigest()
                if path.is_file()
                else None
            )
            if digest == records_snapshot.get("digest"):
                return True
            if _delivery_admission.get():
                return False
            snapshot: dict[str, str | None] = {}
            current, _ = _load_records(path, snapshot=snapshot)
            if records_valid is not None and not records_valid(current):
                return False
            profiles = _retention_profiles(
                root, prepared, current, cases or {}, retain_from, delivery_shape
            )
            previous = prepared.retention_profiles
            if profiles.keys() != previous.keys() or any(
                not equivalent_execution_profiles(
                    previous[key], profile, key[1].split("::", 1)[0]
                )
                for key, profile in profiles.items()
            ):
                return False
            runs[:] = current
            # A new failure may add required subjects even when all previously
            # retained profiles are still equivalent.
            prepared.subjects = None
            records_snapshot.update(snapshot)
            return True

    return prepared, unchanged


class _NotReady(Exception):
    def __init__(self, check: Check):
        self.check = check


def prerequisite_stop(report: Report) -> Check | None:
    """The failed prerequisite or readiness check that stopped a run before its first test."""
    return next(
        (
            check
            for check in report.checks
            if check.generated
            and not check.passed
            and (
                check.name.startswith("prerequisite:")
                or check.name.endswith("-readiness")
            )
        ),
        None,
    )


def _readiness_check(root: Path, suite: str) -> Check | None:
    problem = _suite_readiness_problem(root, suite)
    if problem is None:
        return None
    command, _, hint = problem
    return Check(
        f"{suite}-readiness", command, returncode=1,
        tail=[f"The {suite} suite readiness check failed. " +
              (hint or "Restore the test prerequisite and repeat verification.")],
        generated=True,
    )


def _can_prove_all(prepared: PreparedCases) -> bool:
    """Avoid a trial collection when a named case has no possible proof.

    A module can collect no cases and a previous failure can disappear.
    Leave those to collection. Execution still collects and assesses every
    required case, including the cases with potential proof.
    """
    if prepared.subjects is None:
        return True
    required, prior_failures = prepared.subjects
    covered = {
        (suite, node.split("::", 1)[0]) for suite, node in prepared.retention_profiles
    }
    return all(
        (suite, subject.split("::", 1)[0]) in covered
        for suite, subjects in required.items()
        for subject in subjects
        if "::" in subject and subject not in prior_failures[suite]
    )


def _copy_prepared_for_proof(prepared: PreparedCases) -> PreparedCases:
    """Clone mutable preparation state while keeping the immutable `facts` cache."""
    return PreparedCases(
        decision=prepared.decision,
        scopes=copy.deepcopy(prepared.scopes),
        additions=copy.deepcopy(prepared.additions),
        settings=prepared.settings,
        tree=prepared.tree,
        facts=prepared.facts,
        prerequisite_results=dict(prepared.prerequisite_results),
        retained_result=prepared.retained_result,
        retention_profiles=dict(prepared.retention_profiles),
        selection=dict(prepared.selection),
        subjects=prepared.subjects,
    )


@contextlib.contextmanager
def _prepared_lock(
    root: Path,
    slug: str,
    command: str,
    decision: affected.Decision,
    runs: list[dict[str, Any]],
    mode: str,
    *,
    budget: heavy_run.AdmissionBudget,
    on_wait: Callable[[bool], None] | None = None,
    cases: dict[str, list[str]] | None = None,
    readers: dict[str, list[str]] | None = None,
    keyword: str | None = None,
    marker: str | None = None,
    retain_from: str = "final",
    delivery_shape: bool = False,
    expected_tree: str | None = None,
    target: str | None = None,
    records_snapshot: dict[str, str | None] | None = None,
    prerequisite_results: dict | None = None,
    records_valid: Callable[[list[dict[str, Any]]], bool] | None = None,
    prepared_state: tuple[PreparedCases, Callable[[], bool]] | None = None,
) -> Iterator[tuple[heavy_run.Waited | None, PreparedCases]]:
    if prepared_state is not None:
        prepared, unchanged = prepared_state
    else:
        prepared, unchanged = _prepare_unchanged(
            root,
            slug,
            decision,
            runs,
            mode,
            cases=cases,
            readers=readers,
            keyword=keyword,
            marker=marker,
            retain_from=retain_from,
            delivery_shape=delivery_shape,
            target=target,
            records_snapshot=records_snapshot,
            records_valid=records_valid,
        )
    if expected_tree is not None and prepared.tree != expected_tree or not unchanged():
        raise StalePreparation
    required = {suite: list(scope["modules"]) for suite, scope in prepared.scopes.items()}
    if prepared.settings is not None:
        prepared.subjects = _required_delivery_subjects(
            root, decision, prepared.scopes, prepared.additions,
            prepared.settings.source_audits, runs, retain_from,
            delivery_shape=delivery_shape, index=decision.index_for(root, prepared.tree),
        )
        required, _ = prepared.subjects
    final_checks = []
    if not cases and not keyword and not marker:
        final_checks = _selected_final_checks(root, decision, mode, deferred=False)
        if retain_from == "final":
            final_checks += _selected_final_checks(root, decision, mode, deferred=True)
    if (
        decision.baseline != "unresolved"
        and not any(required.values())
        and not any((cases or {}).values())
        and not any((readers or {}).values())
        and not final_checks
        and affected.python_independent_paths(decision.changed, root=root)
    ):
        admit_delivery()
        if not unchanged():
            raise StalePreparation
        yield None, prepared
        return
    if prerequisite_results is not None:
        prepared.prerequisite_results = prerequisite_results
    if (
        prepared.retention_profiles
        and (retain_from == "final" or final_checks)
        and _can_prove_all(prepared)
    ):
        # Reuse pytest proof only while unchanged() covers its exact inputs.
        # A command check may still need admission even if no cases must run.
        try:
            with _recorded_run(slug), heavy_run.owned_processes():
                proof = run_selected_cases(
                    root, slug, decision, runs, mode, prepared=_copy_prepared_for_proof(prepared),
                    retain_from=retain_from, delivery_shape=delivery_shape,
                    readers=readers, execute=False,
                )
        except ExecutionRequired:
            pass
        else:
            if proof[1] == "passed" and unchanged():
                prepared.retained_result = proof
                if not final_checks:
                    admit_delivery()
                    if not unchanged():
                        raise StalePreparation
                    yield None, prepared
                    return
    cfg = config.load_config(root)
    specs = []
    if prepared.retained_result is None:
        for suite, modules in required.items():
            if not modules:
                continue
            settings = cfg.pytest_suites.get(suite)
            if settings and settings.prerequisite:
                specs.append((settings.prerequisite, _prerequisite_env(root, settings)))
    for check in final_checks:
        if check.prerequisite and _missing_deferred_prerequisite(root, check) is None:
            specs.append((check.prerequisite, _prerequisite_env(root)))
    pending = [(cmd, env) for cmd, env in specs if _prereq_key(cmd, env) not in prepared.prerequisite_results]
    prepared.prerequisite_results.update(_run_prerequisites(root, pending))
    for cmd, env in specs:
        check = prepared.prerequisite_results[_prereq_key(cmd, env)]
        if not check.passed:
            raise _NotReady(check)
    if slug and prepared.retained_result is None:
        for suite, modules in required.items():
            if modules and (check := _readiness_check(root, suite)):
                raise _NotReady(check)
    # A suite or final check that states `lock: none` shares no machine resource
    # with another run, so a run that starts only such parts takes no lock. A
    # suite without settings, the internal `adlc` suite included, keeps the lock,
    # and so does a run that starts no part, as before the key existed. A
    # retained result starts no suite: only the final checks run.
    scoped = {suite: scope["modules"] for suite, scope in prepared.scopes.items()}
    starting = {
        suite
        for selection in (scoped, required, cases or {}, readers or {})
        for suite, selected in selection.items()
        if selected and prepared.retained_result is None
    }
    parts = [*map(cfg.pytest_suites.get, starting), *final_checks]
    needs_lock = not parts or any(
        part is None or part.lock == config.MACHINE_LOCK for part in parts
    )
    admit_delivery()
    with (
        heavy_run.held(command, slug, on_wait=on_wait, budget=budget)
        if needs_lock
        else heavy_run.owned_processes()
    ) as waited:
        if waited is not None:
            heavy_run.report_step("checking prepared inputs", suite="verification")
        if not unchanged():
            raise StalePreparation
        if waited is not None:
            heavy_run.report_step("starting selected checks", suite="verification")
        yield waited, prepared


def run_all(
    root: Path,
    slug: str,
    *,
    selection_mode: str = "reach",
    tree_before: str | None = None,
    selection_base: str = "unresolved",
    decision: affected.Decision | None = None,
    target: str | None = None,
    holder_command: str = "./adlc verify",
    scope: str = "static",
    runs: list[dict[str, Any]] | None = None,
    wait_workspace: Workspace | None = None,
    records_only: bool = False,
    acquisition_budget: heavy_run.AdmissionBudget | None = None,
    records_snapshot: dict[str, str | None] | None = None,
    records_valid: Callable[[list[dict[str, Any]]], bool] | None = None,
) -> Report:
    """Run cheap checks concurrently, then tests only when every check passes.

    The tests run under the machine-wide heavy-run lock (`heavy_run.held`),
    which `holder_command` names to a run that waits for it, unless every
    started suite and final check states `lock: none` (`_prepared_lock`); the
    static checks take no lock.

    `target` is the merge target commit the tests measure the change set
    against (`run_for_merge`); without one, the selector uses the default
    branch.

    `records_only` runs the `records` check and records every application
    check as skipped: a document stage changes no path they read.
    """
    acquisition_budget = acquisition_budget or heavy_run.AdmissionBudget()
    owned_waits = _OwnedWaits(wait_workspace) if wait_workspace else None
    cfg = config.load_config(root)
    started = acquisition_budget.requested
    tree_before = affected.tree_hash(root, slug) if tree_before is None else tree_before
    if decision is None:
        decision, selection_base = _request(
            slug,
            "full" if scope == "static" else selection_mode,
            root,
            target,
            predict=scope != "static",
        )
    # Build static check plan from `.adlc/config.yml` plus the built-in `records` check.
    static_configs = [c for c in cfg.checks if c.enabled and c.scope == "static"]
    selected_final_non_deferred = (
        _selected_final_checks(
            root,
            decision,
            selection_mode,
            selection_base=selection_base,
            deferred=False,
        )
        if scope == "final" and not records_only
        else []
    )
    selected_final_deferred = (
        _selected_final_checks(
            root,
            decision,
            selection_mode,
            selection_base=selection_base,
            deferred=True,
        )
        if scope == "final" and not records_only
        else []
    )
    # Collect deduplicated non-deferred prerequisites for runnable checks.
    prereq_specs: list[tuple[tuple[str, ...], Mapping[str, str]]] = []
    static_plan: list[tuple[str, tuple[str, ...] | None, str | None, config.CheckConfig | None]] = []
    for cfg_check in static_configs:
        if records_only:
            static_plan.append(
                (cfg_check.name, None, DOCUMENT_ONLY_SKIP, cfg_check)
            )
            continue
        if not _check_selected(
            cfg_check,
            decision,
            selection_mode=selection_mode,
            selection_base=selection_base,
        ):
            static_plan.append(
                (
                    cfg_check.name,
                    None,
                    f"{NO_INPUT_SKIP_PREFIX}{cfg_check.name} in the change set",
                    cfg_check,
                )
            )
            continue
        if cfg_check.prerequisite and _missing_deferred_prerequisite(root, cfg_check) is None:
            prereq_specs.append((cfg_check.prerequisite, _prerequisite_env(root)))
        static_plan.append((cfg_check.name, cfg_check.command, None, cfg_check))
    # Built-in `records` check is always included and exempt from `records_only`.
    static_plan.append((RECORDS_CHECK[0], _records_command(root, slug), None, None))

    prereq_results = _run_prerequisites(root, prereq_specs)
    checks: list[Check] = [
        check for check in prereq_results.values() if not check.passed
    ]

    tasks: list[tuple[str, tuple[str, ...] | None, str | None, config.CheckConfig | None]] = []
    for name, command, note, cfg_check in static_plan:
        if (
            command is not None
            and cfg_check is not None
            and cfg_check.prerequisite
            and not bool(cfg_check.requires)
        ):
            key = _prereq_key(cfg_check.prerequisite, _prerequisite_env(root))
            prereq_check = prereq_results.get(key)
            if prereq_check is not None and not prereq_check.passed:
                tasks.append(
                    (
                        name,
                        None,
                        f"{' '.join(cfg_check.prerequisite)} failed",
                        cfg_check,
                    )
                )
                continue
        tasks.append((name, command, note, cfg_check))

    static_selection_context = _build_check_selection_context(
        decision,
        selection_mode=selection_mode,
        selection_base=selection_base,
        tree=tree_before,
        root=root,
        slug=slug,
    )
    runnable_count = sum(1 for task in tasks if task[1] is not None)
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=max(runnable_count, 1)
    ) as pool:
        submitted: list[
            tuple[
                str,
                tuple[str, ...] | None,
                str | None,
                config.CheckConfig | None,
                concurrent.futures.Future[Check] | None,
            ]
        ] = []
        for name, command, note, cfg_check in tasks:
            if command is None:
                future = None
            elif cfg_check is not None:
                future = pool.submit(
                    _run_configured_command_check,
                    root,
                    cfg_check,
                    prerequisite_results=prereq_results,
                    selection_context=static_selection_context,
                )
            else:
                future = pool.submit(run_check, name, command, root)
            submitted.append((name, command, note, cfg_check, future))
        for name, _command, note, cfg_check, future in submitted:
            if future is None:
                skipped_cmd = (
                    " ".join(cfg_check.command)
                    if cfg_check is not None
                    else " ".join(RECORDS_CHECK[1])
                )
                checks.append(
                    Check(
                        name,
                        skipped_cmd,
                        skipped=note,
                        execution_fingerprint=(
                            _check_execution_fingerprint(root, cfg_check)
                            if cfg_check is not None
                            else None
                        ),
                        generated=cfg_check is None,
                    )
                )
                continue
            check = future.result()
            if cfg_check is None:
                check.generated = True
            if note:
                check.decision.append(note)
            checks.append(check)

    failed = next((check.command for check in checks if not check.passed), None)
    admission = None
    waited_seconds: int | None = None
    suites: dict[str, Any] = {}
    final_result = None
    if scope == "final":
        final_non_deferred_runnable: list[config.CheckConfig] = []
        final_skipped: list[Check] = []
        for cfg_check in selected_final_non_deferred:
            skip_reason = None
            if skip_reason is None and failed:
                skip_reason = f"{failed} failed"
            elif skip_reason is None and (
                selection_base == "unresolved" or decision.baseline == "unresolved"
            ):
                skip_reason = (
                    f"resolve the feature baseline and merge target before {cfg_check.name}"
                )
            elif skip_reason is None and tree_before == "unknown":
                skip_reason = f"resolve the input tree before {cfg_check.name}"
            if skip_reason is not None:
                final_skipped.append(
                    Check(
                        cfg_check.name,
                        " ".join(cfg_check.command),
                        returncode=None,
                        skipped=skip_reason,
                        execution_fingerprint=_check_execution_fingerprint(
                            root, cfg_check
                        ),
                    )
                )
            else:
                final_non_deferred_runnable.append(cfg_check)

        blocked = failed
        if blocked is None and (
            selection_base == "unresolved" or decision.baseline == "unresolved"
        ):
            blocked = "resolve the feature baseline and merge target before tests"
        if blocked is None and tree_before == "unknown":
            blocked = "resolve the input tree before tests"
        if blocked:
            checks.append(
                Check(
                    "tests",
                    _TESTS_COMMAND,
                    returncode=None,
                    skipped=f"{failed} failed" if failed else blocked,
                    generated=True,
                )
            )
            final_result = "incomplete"
        else:
            scopes = resolve_suite_scopes(root, decision, selection_mode)
            starts_tests = decision.baseline != "unresolved" and any(
                scope_val["modules"] for scope_val in scopes.values()
            )
            starts_tests = starts_tests or bool(
                final_non_deferred_runnable or selected_final_deferred
            )
            try:
                with (
                    _prepared_lock(
                        root,
                        slug,
                        holder_command,
                        decision,
                        runs or [],
                        selection_mode,
                        budget=acquisition_budget,
                        expected_tree=tree_before,
                        target=target,
                        records_snapshot=records_snapshot,
                        prerequisite_results=prereq_results,
                        records_valid=records_valid,
                        on_wait=(
                            owned_waits.queue if owned_waits and starts_tests else None
                        ),
                    ) as (waited, prepared),
                    _recorded_run(slug),
                ):
                    if owned_waits and starts_tests:
                        owned_waits.open()
                    prepared.prerequisite_results = prereq_results
                    suites, final_result, test_checks = run_selected_cases(
                        root,
                        slug,
                        decision,
                        runs or [],
                        selection_mode,
                        prepared=prepared,
                        frontend_tests=bool(final_non_deferred_runnable)
                        and selection_mode == "reach",
                        browser_tests=bool(selected_final_deferred)
                        and selection_mode == "reach",
                    )
                    if selection_mode == "full":
                        full_context = _build_check_selection_context(
                            decision,
                            selection_mode="full",
                            purpose="before-delivery",
                            selection_base=selection_base,
                            tree=tree_before,
                            root=root,
                            slug=slug,
                        )
                        command_checks = _run_command_checks(
                            root,
                            final_non_deferred_runnable,
                            prerequisite_results=prereq_results,
                            selection_context=full_context,
                        )
                        test_checks.extend(command_checks)
                        if any(not check.passed for check in command_checks):
                            final_result = "failed"
                        deferred_checks = run_browser_suites(
                            root,
                            decision,
                            "full",
                            purpose="before-delivery",
                            prerequisite_results=prereq_results,
                            selection_base=selection_base,
                            tree=tree_before,
                            slug=slug,
                        )
                        test_checks.extend(deferred_checks)
                        if any(not check.passed for check in deferred_checks):
                            final_result = "failed"
            except _NotReady as error:
                waited = None
                suites, final_result, test_checks = scopes, "incomplete", [error.check]
            except StalePreparation:
                if _delivery_admission.get():
                    raise
                # A carried result was proved for the tree before the change.
                _carried_checks.set({})
                return run_all(
                    root,
                    slug,
                    selection_mode=selection_mode,
                    target=target,
                    holder_command=holder_command,
                    scope=scope,
                    runs=_load_records(_records_path(root, slug))[0],
                    wait_workspace=wait_workspace,
                    records_only=records_only,
                    acquisition_budget=acquisition_budget,
                )
            except heavy_run.AcquisitionExpired as error:
                if _delivery_admission.get():
                    raise
                waited = error.waited
                suites, final_result, test_checks = _expired_selection(scopes, error)
            finally:
                if owned_waits:
                    owned_waits.close()
            waited_seconds = waited.seconds if waited is not None else None
            admission = waited.evidence() if waited is not None else None
            for check in test_checks:
                if check.generated and check.name == "tests":
                    check.decision.append(
                        f"queue: waited {waited.seconds} s for {waited.holder}"
                        if waited is not None and waited.holder
                        else "queue: no wait"
                    )
                    break
            checks.extend(test_checks)
        if final_skipped:
            checks.extend(final_skipped)
            if final_result != "failed":
                final_result = "incomplete"
    modules = next(
        (check.selected_modules for check in checks if check.selected_modules), {}
    )
    if suites and not modules:
        modules = {suite: value["modules"] for suite, value in suites.items()}
    return Report(
        checks=checks,
        slug=slug,
        head=state.head(root),
        started=started,
        finished=state.now(),
        dirty=relevant_dirty(root, slug),
        tree_before=tree_before,
        tree_after=affected.tree_hash(root, slug),
        selection_base=selection_base,
        selection_baseline=decision.baseline,
        selector=decision.selector,
        selector_detail=decision.selector_detail,
        test_group=decision.test_group,
        selection_mode=selection_mode,
        selected_modules=modules,
        machine=machine(),
        waited_seconds=waited_seconds,
        admission=admission,
        scope=scope,
        final_result=final_result,
        suites=suites,
        root=root,
    )


def _expired_selection(
    scopes: dict[str, Any], error: heavy_run.AcquisitionExpired
) -> tuple[dict[str, Any], str, list[Check]]:
    for scope in scopes.values():
        scope["reason"] = f"{scope['reason']}; {error}"
    return (
        scopes,
        "incomplete",
        [
            Check(
                "tests",
                _TESTS_COMMAND,
                returncode=1,
                decision=[str(error)],
                selected_modules={
                    suite: scope["modules"] for suite, scope in scopes.items()
                },
                stopped=str(error),
                generated=True,
            )
        ],
    )


def _tree_line(report: Report) -> str:
    if report.one_tree:
        return f"tree: {report.tree_after}"
    return (
        f"tree: changed during the run ({report.tree_before} → {report.tree_after}); "
        "not reusable"
    )


def _summary_line(report: Report) -> str:
    """The last line of the block: the run (or the reused run), its result, and
    for a feature-selected run its required-selection state.

    A critic that cuts the output with `tail` reads these from this line alone;
    without it the critic repeated the whole check to read them again.
    """
    if report.scope in ("debug", "base"):
        result = report.result
    elif report.final_result:
        result = report.final_result
    else:
        result = "passed" if report.passed else "failed"
    run = (
        f"reused: run {report.reused_from}"
        if report.reused_from is not None
        else f"run {report.seq}" if report.seq is not None else "run: not recorded"
    )
    line = f"  summary: {run} — result: {result}"
    if report.required_selection_complete is not None:
        line += "; required selection: " + (
            "complete" if report.required_selection_complete else "incomplete"
        )
    return line


def _execution_order_lines(evidence: dict[str, Any]) -> list[str]:
    """Each execution invocation of one suite of a forced debug run: its
    process, and for a serial process its cases in the order they started.

    An invocation without a recorded profile or a started case, such as one
    that stopped at collection or before its first case, prints nothing.
    """
    profiles = evidence.get("execution_profiles") or {}
    started = evidence.get("started") or {}
    lines: list[str] = []
    for invocation, request in (evidence.get("requests") or {}).items():
        profile = profiles.get(invocation)
        cases = sorted(
            (node for node in request.get("ids") or [] if node in started),
            key=lambda node: started[node],
        )
        if request.get("collect") or not profile or not cases:
            continue
        if profile.get("workers"):
            lines.append(f"parallel, {profile['workers']} pytest workers")
            continue
        lines.append("one process, serial, in this order:")
        lines += [f"{number}. {node}" for number, node in enumerate(cases, 1)]
    return lines


def render(report: Report) -> str:
    """The evidence block a stage copies into its operator note or review."""
    lines = ["Verification evidence", "", f"  scope: {report.scope}"]
    finished = kpi._instant(report.finished)
    if report.scope == "debug":
        lines += [
            f"  result: {report.result}",
            f"  stage: {report.stage}",
            f"  phase: {report.phase or 'none open'}",
            "  final tests: pending — a debug run is not final evidence",
        ]
    elif report.scope == "base":
        lines += [
            f"  result: {report.result}",
            f"  commit: {report.head}",
            f"  stage: {report.stage}",
            f"  phase: {report.phase or 'none open'}",
            "  final tests: pending — a base run records outcomes at the base "
            "commit and is not final evidence",
        ]
    elif report.final_result:
        lines.append(
            "  final tests: "
            + kpi.result_words(report.final_result, report.selection_mode)
        )
        lines += [f"    {line}" for line in kpi.deferred_lines(report.suites)]
        lines += [
            f"    {line}"
            for line in kpi.deferred_browser_lines(
                [_check_to_dict(check) for check in report.checks]
            )
        ]
    else:
        lines.append("  final tests: pending — static checks only")
    if report.seq is not None and report.reused_from is None:
        lines.append(f"  run: {report.seq}")
    if report.rerun:
        lines.append(
            "  fresh execution: requested with --rerun; no earlier outcome was copied"
        )
    if report.environment:
        lines.append(
            "  environment: "
            + ", ".join(f"{name}={value}" for name, value in report.environment.items())
        )
    if report.admission:
        admission = report.admission
        lines.append(f"  admission: registration {admission['registration']}")
        if admission.get("owned_seconds") is not None:
            lines.append(
                f"  ownership: {admission.get('owned_seconds')} s; cleanup {admission.get('cleanup_seconds')} s"
            )
        elif admission.get("nested"):
            lines.append("  ownership: held by outer merge")
    for suite, evidence in report.suites.items():
        results = evidence.get("cases", {})
        counts: dict[str, int] = {}
        retained_counts: dict[str, int] = {}
        for node, result in results.items():
            outcome = case_outcome(node, result, root=report.root)
            bucket = retained_counts if result.get("retained") else counts
            bucket[outcome] = bucket.get(outcome, 0) + 1
        lines.append(
            f"  {suite}: {evidence['status']} — new {counts}; retained {retained_counts}; "
            f"{len(evidence.get('pending', []))} pending; {len(results)} total"
        )
        if diagnostic := evidence.get("execution_diagnostic"):
            lines.append(f"    {diagnostic}")
        if report.rerun:
            lines += [f"    {line}" for line in _execution_order_lines(evidence)]
        attempts = [
            attempt
            for case in results.values()
            if not case.get("retained")
            for attempt in case.get("attempts", [])
        ]
        if attempts:
            lines.append(
                f"    failed-case attempts: {len(attempts)}; measured case seconds: {sum(a.get('seconds', 0) for a in attempts):.3f}"
            )
        if report.scope == "debug" and evidence.get("modules"):
            lines.append(
                f"    bound: {len(evidence['modules'])} module(s) — {evidence['reason']}"
            )
        if report.scope == "base":
            for node, case in evidence.get("cases", {}).items():
                lines.append(f"    {node}: {_base_outcome_words(case, report.seq)}")
    copied = sum(
        1
        for evidence in report.suites.values()
        for case in evidence.get("cases", {}).values()
        if case.get("retained")
    )
    if (
        report.scope == "debug"
        and report.selector == "named cases"
        and not report.rerun
        and copied
    ):
        lines.append(
            f"  copied: {copied} case outcome(s) from earlier runs; "
            "--rerun executes them again"
        )
    if report.required_selection_complete is not None:
        lines.append(
            "  required selection: "
            + ("complete" if report.required_selection_complete else "incomplete")
        )
    if _delivery_shaped(report.suites) or (
        report.scope == "debug"
        and report.stage == "resolve"
        and report.feature_reader_modules is not None
    ):
        incomplete = (
            report.result if report.scope == "debug" else report.final_result
        ) == "incomplete"
        covered_resolve = (
            report.scope == "debug"
            and report.stage == "resolve"
            and report.feature_reader_modules is not None
        )
        retry_stops = (
            _retry_stop_lines(report.suites) if report.scope == "final" else []
        )
        no_linear_flaky = (
            _no_linear_flaky_lines(report.suites) if report.scope == "final" else []
        )
        if retry_stops:
            lines += [f"  {line}" for line in retry_stops]
        if no_linear_flaky:
            lines += [f"  {line}" for line in no_linear_flaky]
        if incomplete:
            lines += [
                f"  {line}" for line in unfinished_delivery_work(report.suites, report.root)
            ]
        if (
            incomplete
            or retry_stops
            or no_linear_flaky
            or (covered_resolve and report.result == "failed")
        ):
            lines.append(
                "  next action: "
                + delivery_next_action(
                    report.slug,
                    report.suites,
                    report.feature_reader_modules,
                    report=report,
                )
            )
    if report.reused_from is not None:
        lines.append(
            f"  reused: run {report.reused_from}, finished {report.finished}, "
            f"tree {report.tree_after}"
        )
        lines.append("")
    deferred_names = set(kpi.BROWSER_CHECKS) | (
        set(deferred_check_names(report.root)) if report.root is not None else set()
    )
    for check in report.checks:
        if check.skipped:
            word = "deferred" if check.name in deferred_names else "skipped"
            lines.append(f"  {check.command}: {word} — {check.skipped}")
            continue
        if report.flaky_check(check):
            verdict = f"flaky pass with confirmed owner (original exit {check.returncode})"
        elif check.passed:
            sel_scope = (
                check.selection.get("scope")
                if isinstance(check.selection, dict)
                else None
            )
            verdict = (
                f"passed ({sel_scope})"
                if sel_scope in PROJECT_SELECTION_SCOPES
                else "passed"
            )
        elif check.returncode is None and check.stopped:
            verdict = f"incomplete ({check.stopped})"
        elif check.selection is not None and not check.selection_valid:
            sel_status = check.selection.get("status") or "invalid"
            verdict = f"FAILED (invalid selection: {sel_status}, exit {check.returncode})"
        else:
            verdict = f"FAILED (exit {check.returncode})"
        counted = "; ".join(
            ", ".join(f"{summary[word]} {word}" for word in COUNTED if word in summary)
            for summary in check.summaries
        )
        took = f" in {check.seconds} s" if check.seconds is not None else ""
        origin = (
            f"result of run {check.origin_run}, inputs unchanged"
            if check.passed and check.origin_run is not None
            else ""
        )
        details = "; ".join(part for part in (counted, origin) if part)
        lines.append(
            f"  {check.command}: {verdict}{f' — {details}' if details else ''}"
            + (took if check.summaries else "")
        )
        if check.selection is not None:
            sel = check.selection
            selected_ids, ran, passed_cnt, failed_cnt, skipped_cnt, unrun = (
                _project_selection_summary(sel)
            )
            sel_mode = str(sel.get("mode") or "unknown")
            sel_scope = sel.get("scope")
            sel_reason = sel.get("reason")
            header_parts = [f"mode {sel_mode}"]
            if sel_scope:
                header_parts.append(f"scope {_selection_scope_label(sel)}")
            if sel_reason:
                header_parts.append(f"reason {sel_reason}")
            lines.append(
                f"    selection: {', '.join(header_parts)}; "
                f"selected {len(selected_ids)}, ran {ran} "
                f"({passed_cnt} passed, {failed_cnt} failed, {skipped_cnt} skipped, {len(unrun)} unrun)"
            )
            problem = sel.get("problem")
            if problem:
                lines.append(f"    selection problem: {problem}")
            if unrun:
                lines.append(
                    f"    unrun tests: {_format_selection_ids(unrun, report.slug)}"
                )
            elif sel_scope == "focused" and selected_ids:
                lines.append(
                    f"    selected tests: {_format_selection_ids(selected_ids, report.slug)}"
                )
        for decision in check.decision:
            lines.append(f"    {decision}")
        failed = len(check.failed_tests) + check.failed_tests_more
        if failed:
            lines.append(f"    failed tests: {failed}")
    lines += [
        "",
        f"  finished (Toronto): {kpi._toronto(finished) if finished else report.finished}",
        f"  machine: {describe_machine(report.machine)}",
        f"  tested HEAD: {report.head}",
        f"  test group: {report.test_group}",
        f"  selection mode: {report.selection_mode}",
        f"  selection baseline: {report.selection_baseline}",
        f"  selector: {report.selector}"
        + (f" ({report.selector_detail})" if report.selector_detail else ""),
        "  relevant dirty paths: "
        + (", ".join(report.dirty) if report.dirty else "none"),
        f"  {_tree_line(report)}",
    ]
    if report.root is not None and not reach.map_path(report.root).is_file():
        lines.append("  warning: no reachability map; delivery requires every eligible unit module")
    if report.record_warning:
        lines.append(f"  {report.record_warning}")
    if not report.passed or report.scope == "base":
        # A base run passes with a failed case, whose report is its proof.
        lines += _failure_section(report)
    if report.proof_lines:
        lines += ["", "  base proof of each failed case:"]
        lines += [f"    {line}" for line in report.proof_lines]
    if not report.passed:
        lines.append("")
        for check in report.checks:
            if check.tail:
                lines.append(f"  last {len(check.tail)} line(s) of {check.command}:")
                lines += [f"    {line}" for line in check.tail]
    lines.append(_summary_line(report))
    return "\n".join(lines)


#: Printed label for each recorded location label, in the order of meaning:
#: where the exception was raised, the case's own frame, where the test is
#: defined.
_LOCATION_WORDS = {
    "crash": "crash",
    "case-frame": "case frame",
    "test-definition": "test defined at",
}


def failed_cases(suites: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """Each failed or erroring case as `(suite, node, case)`; a completed case
    record replaces the partial phase evidence of the same node."""
    return [
        (suite, node, result)
        for suite, evidence in suites.items()
        for node, result in {
            **evidence.get("failures", {}),
            **evidence.get("cases", {}),
        }.items()
        if result.get("outcome") in ("failed", "error")
    ]


def _unconfirmed_owner_errors(
    suites: Mapping[str, Any], *, root: Path | None = None
) -> list[tuple[str, str]]:
    """Each `(suite, detail)` for retry-passing cases with unconfirmed Linear owners."""
    found: list[tuple[str, str]] = []
    for suite, value in suites.items():
        if not isinstance(value, Mapping):
            continue
        seen: list[str] = []
        for node, case in value.get("cases", {}).items():
            if not (
                isinstance(case, Mapping)
                and retry_passed(node, case, root=root)
                and case_outcome(node, case, root=root) == "incomplete"
            ):
                continue
            detail = (
                str(case.get("owner_error") or "").strip()
                or "flaky-test owner publication is unconfirmed"
            )
            if detail not in seen:
                seen.append(detail)
        for detail in seen:
            found.append((str(suite), detail))
    return found


def _no_linear_flaky_lines(suites: Mapping[str, Any]) -> list[str]:
    """One summary line per suite where a retried test cannot claim a Linear owner."""
    lines: list[str] = []
    for suite, value in suites.items():
        if not isinstance(value, Mapping):
            continue
        nodes = [
            node
            for node, case in value.get("cases", {}).items()
            if isinstance(case, Mapping)
            and isinstance(case.get("owner"), Mapping)
            and case["owner"].get("status") == "no-linear"
        ]
        if nodes:
            lines.append(
                f"{suite}: intermittent test(s) passed on retry without a "
                f"configured Linear team to confirm a flaky owner "
                f"({', '.join(nodes)}); the check stays failed and the test "
                "needs a repair"
            )
    return lines


def _retry_stop_lines(
    suites: Mapping[str, Any], *, include_shared_detail: bool = False
) -> list[str]:
    """One summary line for each suite whose delivery retry pass was skipped or stopped."""
    lines: list[str] = []
    for suite, value in suites.items():
        stop = value.get("retry_stop") if isinstance(value, Mapping) else None
        if not isinstance(stop, Mapping):
            continue
        verb = "stopped" if stop.get("kind") == "time-limit" else "skipped"
        reason = str(stop.get("reason") or stop.get("kind") or "")
        if not reason:
            continue
        line = f"{suite} retry {verb}: {reason}"
        groups = stop.get("groups")
        if (
            include_shared_detail
            and stop.get("kind") == "shared-failure"
            and isinstance(groups, list)
            and groups
            and isinstance(groups[0], Mapping)
        ):
            first = groups[0]
            line += (
                f" — shared {first.get('phase', '')} failure across "
                f"{first.get('count', 0)} case(s) "
                f"(e.g. {first.get('sample', '')}): {first.get('first_line', '')}"
            )
        lines.append(line)
    return lines


def _append_phase_failure(
    lines: list[str], phase: str, failure: Mapping[str, Any]
) -> None:
    for label in _LOCATION_WORDS:
        for location in failure["locations"]:
            if location["label"] == label:
                lines.append(
                    f"    {_LOCATION_WORDS[label]}: "
                    f"{location['file']}:{location['line']}"
                )
    lines.append(f"    {phase} message:")
    lines += [f"      {line}" for line in failure["message"].splitlines()]
    if failure["truncated"]:
        lines.append("      (message cut at the recorder's bound)")


def _failure_section(report: Report) -> list[str]:
    """The failure report of each failed or erroring case, above the tail."""
    failed = failed_cases(report.suites)
    if not failed:
        return []
    shared_lines: list[str] = []
    covered_phases: set[tuple[str, str, str]] = set()
    if report.scope == "final":
        for suite, evidence in report.suites.items():
            suite_cases = {
                **evidence.get("failures", {}),
                **evidence.get("cases", {}),
            }
            suite_nodes = [
                node
                for node, res in suite_cases.items()
                if res.get("outcome") in ("failed", "error")
            ]
            for group in _shared_failure_groups(suite_cases, suite_nodes):
                phase = group["phase"]
                sample = group["sample"]
                shared_lines.append(
                    f"  shared failure ({suite}, {phase}, {group['count']} cases, e.g. {sample}):"
                )
                sample_failure = (
                    suite_cases.get(sample, {})
                    .get("phases", {})
                    .get(phase, {})
                    .get("failure")
                )
                if isinstance(sample_failure, Mapping):
                    _append_phase_failure(shared_lines, phase, sample_failure)
                else:
                    shared_lines.append(f"    {group['first_line']}")
                for node in group["nodes"]:
                    covered_phases.add((suite, node, phase))
    remaining_failed: list[tuple[str, str, dict[str, Any]]] = []
    for suite, node, result in failed:
        phases = result.get("phases") or {}
        failed_phases = [
            phase
            for phase in ("setup", "call", "teardown")
            if phases.get(phase, {}).get("outcome") == "failed"
            and not phases.get(phase, {}).get("xfail")
        ]
        if failed_phases and all(
            (suite, node, phase) in covered_phases for phase in failed_phases
        ):
            continue
        remaining_failed.append((suite, node, result))
    lines: list[str] = []
    if shared_lines:
        lines += ["", *shared_lines]
    if remaining_failed:
        lines += ["", "  failed cases:"]
        for suite, node, result in remaining_failed[:MAX_PRINTED_FAILURES]:
            partial = (
                " (unfinished phase evidence)"
                if node not in report.suites[suite].get("cases", {})
                else ""
            )
            lines.append(f"  {node} ({suite}): {result['outcome']}{partial}")
            reported = False
            for phase in ("setup", "call", "teardown"):
                if (suite, node, phase) in covered_phases:
                    continue
                failure = result.get("phases", {}).get(phase, {}).get("failure")
                if failure is None:
                    continue
                reported = True
                _append_phase_failure(lines, phase, failure)
            if not reported:
                lines.append("    no failure report was recorded")
        if len(remaining_failed) > MAX_PRINTED_FAILURES:
            lines.append(
                f"  {len(remaining_failed) - MAX_PRINTED_FAILURES} more failed case(s) "
                "in the local verification record"
            )
    return lines


def _records_path(root: Path, slug: str) -> Path:
    return workspace.verification_path(root, slug)


def _load_records(
    path: Path, *, snapshot: dict[str, str | None] | None = None
) -> tuple[list[dict[str, Any]], str | None]:
    """Every recorded run, oldest first, and a warning when the file exists but
    does not parse as one.

    A missing file is the ordinary case before the first run and needs no
    warning. A malformed one only disables reuse — it is never a reason to
    fail the checks — but silently discarding it would hide a corrupted
    record, so the caller prints the warning in the rendered block.
    """
    if snapshot is not None:
        snapshot["digest"] = None
    if not path.is_file():
        return [], None
    try:
        raw = path.read_bytes()
        if snapshot is not None:
            snapshot["digest"] = hashlib.sha256(raw).hexdigest()
        loaded = workspace.parse_verification(raw.decode("utf-8"))
    except yaml.YAMLError:
        return [], f"{path.name} does not parse; treated as no recorded run"
    if not isinstance(loaded, dict) or not isinstance(loaded.get("runs"), list):
        return (
            [],
            f"{path.name} is not the expected shape; treated as no recorded run",
        )
    runs = loaded["runs"]
    # The sequence is checked by type, not merely by presence: numbering the
    # next run and reading a reusable match both convert it, so a hand-written
    # `seq: first` would raise there instead of degrading here.
    if not all(
        isinstance(run, dict) and isinstance(run.get("seq"), int) for run in runs
    ):
        return (
            [],
            f"{path.name} holds a malformed run entry; treated as no recorded run",
        )
    return runs, None


def failed_delivery_runs(root: Path, slug: str) -> list[int]:
    """The run numbers of the failed delivery checks, oldest first: each
    `scope: final` run whose `passed` is false."""
    runs = kpi.read_verification_runs(root, slug)
    return [
        int(run["seq"])
        for run in runs
        if run.get("scope") == "final" and run.get("passed") is False
    ]


def _save_records(
    path: Path, runs: list[dict[str, Any]], *, text: str | None = None
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    workspace.write_text_atomically(path, _records_text(runs) if text is None else text)


class _MergeKey:
    """The library's merge tag, distinct from a literal `<<` evidence key."""


_MERGE_KEY = _MergeKey()


def _same_evidence_values(left: Any, right: Any) -> bool:
    """Compare proof values without equating YAML booleans and numbers."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        keys = {(type(key), key): key for key in left}
        other_keys = {(type(key), key): key for key in right}
        return keys.keys() == other_keys.keys() and all(
            _same_evidence_values(left[key], right[other_keys[token]])
            for token, key in keys.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _same_evidence_values(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, set):
        return {(type(v), v) for v in left} == {(type(v), v) for v in right}
    return left == right


def _reduced_records(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy runs, omitting unused case totals and retention explanations.

    Phase durations and retry-attempt totals remain execution proof.
    Unknown fields and malformed shapes remain available to their readers.
    """
    result = copy.deepcopy(runs)
    for index, run in enumerate(result):
        suites = run.get("suites")
        if not isinstance(suites, dict):
            continue
        projected = {}
        for name, suite in suites.items():
            if not isinstance(suite, dict) or not isinstance(suite.get("cases"), dict):
                projected[name] = suite
                continue
            projected[name] = {
                **suite,
                "cases": {
                    node: (
                        {
                            key: value
                            for key, value in case.items()
                            if key not in ("seconds", "validity")
                        }
                        if isinstance(case, dict)
                        else case
                    )
                    for node, case in suite["cases"].items()
                },
            }
        # Replace each path container: an alias outside cases keeps all values.
        result[index] = {**run, "suites": projected}
    return result


def _shared_records(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a disposable reference graph without changing caller evidence."""
    values: dict[Any, tuple[Any, int]] = {}

    def share(value: Any) -> tuple[Any, int]:
        if isinstance(value, dict):
            pairs = [(share(k), share(v)) for k, v in value.items()]
            key = (dict, tuple((k[1], v[1]) for k, v in pairs))
            result = {k[0]: v[0] for k, v in pairs}
        elif isinstance(value, list):
            items = [share(v) for v in value]
            key = (list, tuple(v[1] for v in items))
            result = [v[0] for v in items]
        elif isinstance(value, set):
            items = [share(v) for v in value]
            key = (set, frozenset(v[1] for v in items))
            result = {v[0] for v in items}
        else:
            key = (type(value), value)
            result = value
        if key not in values:
            values[key] = (result, len(values))
        return values[key]

    originals: dict[tuple[Any, str, str], dict[str, Any]] = {}
    output = []
    for run in runs:
        suites = {}
        if not isinstance(run.get("suites", {}), dict):
            output.append(run)
            continue
        for name, suite in run.get("suites", {}).items():
            if not isinstance(suite, dict) or not isinstance(
                suite.get("cases", {}), dict
            ):
                suites[name] = suite
                continue
            cases = {}
            for node, case in suite.get("cases", {}).items():
                if not isinstance(case, dict):
                    cases[node] = case
                    continue
                origin = case.get("origin_run")
                original = (
                    originals.get((origin, name, node))
                    if isinstance(origin, int)
                    else None
                )
                payload = {k: v for k, v in case.items() if k != "retained"}
                if case.get("retained") and original is not None:
                    _, token = share(payload)
                    _, original_token = share(
                        {k: v for k, v in original.items() if k != "retained"}
                    )
                    # A merge must not introduce an omitted reuse field.
                    if token == original_token and all(
                        key in case for key in original if key == "retained"
                    ):
                        shared_original, _ = share(original)
                        cases[node] = {
                            _MERGE_KEY: shared_original,
                            **{k: v for k, v in case.items() if k == "retained"},
                        }
                        continue
                cases[node] = case
                if not case.get("retained"):
                    originals[(run.get("seq"), name, node)] = case
            suites[name] = {**suite, "cases": cases} if "cases" in suite else suite
        output.append({**run, "suites": suites} if "suites" in run else run)
    return share({"runs": output})[0]


def _records_text(runs: list[dict[str, Any]]) -> str:
    class Dumper(getattr(yaml, "CSafeDumper", yaml.SafeDumper)):
        def ignore_aliases(self, data: Any) -> bool:
            if isinstance(data, str) and len(data) > 32:
                return False
            return super().ignore_aliases(data)

    Dumper.add_representer(
        _MergeKey,
        lambda dumper, value: dumper.represent_scalar("tag:yaml.org,2002:merge", "<<"),
    )
    return yaml.dump(
        _shared_records(_reduced_records(runs)),
        Dumper=Dumper,
        sort_keys=False,
        default_flow_style=None,
        width=1000000,
    )


def delivery_inputs(ws: Workspace) -> list[dict[str, Any]]:
    """Read the evidence before a delivery run, refusing malformed history."""
    runs, warning = _load_records(_records_path(ws.root, ws.slug))
    if warning:
        raise StateError(warning, "repair the evidence before preparing delivery")
    return runs


def delivery_outputs(
    ws: Workspace, before: list[dict[str, Any]], report: Report
) -> dict[str, str]:
    """Describe only the exact tracked outputs the delivery run's owners serialize.

    The caller compares the complete Git tree as well; workspace exclusion
    from tested trees must not authorize unrelated workspace edits. Local
    verification evidence is validated against `report.generated_records` but
    never committed to Git.
    """
    from adlc import timeline

    seq = _next_record_seq(before, ws.state)
    if report.seq != seq:
        raise StateError("the delivery run has no new evidence row", "prepare again")
    path = _records_path(ws.root, ws.slug)
    evidence = report.generated_records
    expected_rows = {"runs": _reduced_records([*before, _record_entry(report, seq)])}
    if (
        not evidence
        or not _same_evidence_values(
            workspace.parse_verification(evidence), expected_rows
        )
        or not path.is_file()
        or path.read_text(encoding="utf-8") != evidence
    ):
        raise StateError(
            "the delivery evidence differs from its run",
            "preserve the edit and repair the evidence",
        )
    expected_state = dict(ws.state)
    prior_seq = expected_state.get("last_verification_seq")
    if type(prior_seq) is not int or seq > prior_seq:
        expected_state["last_verification_seq"] = seq
    relative = ws.path.relative_to(ws.root).as_posix()
    return {
        relative: state.dumps(expected_state, state.header(ws.root)),
        (ws.directory / timeline.TIMELINE_FILE)
        .relative_to(ws.root)
        .as_posix(): timeline.render(
            expected_state,
            relative,
            kpi.collect(ws.root, expected_state, ws.path.parent),
        ),
    }


def _next_record_seq(
    runs: list[dict[str, Any]], record: dict[str, Any] | None = None
) -> int:
    local_max = max((int(run.get("seq") or 0) for run in runs), default=0)
    saved = record.get("last_verification_seq") if isinstance(record, dict) else None
    recorded_max = saved if type(saved) is int and saved > 0 else 0
    return max(local_max, recorded_max) + 1


def _check_to_dict(check: Check, *, measured: bool = True) -> dict[str, Any]:
    """One check's record; `measured` is False for a reuse, which ran no
    command and so has no seconds or failures of its own."""
    entry: dict[str, Any] = {
        "name": check.name,
        "command": check.command,
        "returncode": check.returncode,
        "skipped": check.skipped,
        "summaries": check.summaries,
        "decision": check.decision,
    }
    if check.origin_run is not None:
        entry["origin_run"] = check.origin_run
    if check.selection is not None:
        entry["selection"] = copy.deepcopy(check.selection)
    if check.execution_fingerprint is not None:
        entry["execution_fingerprint"] = check.execution_fingerprint
    if check.generated:
        entry["generated"] = True
    if check.stopped is not None:
        entry["stopped"] = check.stopped
    if measured and check.seconds is not None:
        entry["seconds"] = check.seconds
    if measured and check.cleanup_seconds:
        entry["cleanup_seconds"] = check.cleanup_seconds
    if measured and check.failed_tests:
        entry["failed_tests"] = check.failed_tests
        if check.failed_tests_more:
            entry["failed_tests_more"] = check.failed_tests_more
    return entry


def _check_from_dict(data: dict[str, Any]) -> Check:
    origin_run = data.get("origin_run")
    seconds = data.get("seconds")
    raw_selection = data.get("selection")
    raw_fingerprint = data.get("execution_fingerprint")
    return Check(
        name=str(data.get("name", "")),
        command=str(data.get("command", "")),
        returncode=(
            int(data["returncode"]) if data.get("returncode") is not None else None
        ),
        skipped=data.get("skipped"),
        stopped=data.get("stopped"),
        cleanup_seconds=float(data.get("cleanup_seconds") or 0),
        summaries=list(data.get("summaries") or []),
        decision=list(data.get("decision") or []),
        seconds=(
            seconds
            if isinstance(seconds, int) and not isinstance(seconds, bool)
            else None
        ),
        failed_tests=[str(test) for test in data.get("failed_tests") or []],
        failed_tests_more=int(data.get("failed_tests_more") or 0),
        origin_run=(
            origin_run
            if isinstance(origin_run, int) and not isinstance(origin_run, bool)
            else None
        ),
        selection=(
            copy.deepcopy(raw_selection) if isinstance(raw_selection, dict) else None
        ),
        execution_fingerprint=(
            raw_fingerprint
            if isinstance(raw_fingerprint, str) and raw_fingerprint
            else None
        ),
        generated=data.get("generated") is True,
    )


def _record_entry(report: Report, seq: int) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "seq": seq,
        "started": report.started,
        "finished": report.finished,
        "head": report.head,
        "tree_before": report.tree_before,
        "tree_after": report.tree_after,
        "selection_base": report.selection_base,
        "selection_baseline": report.selection_baseline,
        "selector": report.selector,
        "selector_detail": report.selector_detail,
        "test_group": report.test_group,
        "selection_mode": report.selection_mode,
        "passed": report.passed,
        "scope": report.scope,
        "checks": [
            _check_to_dict(
                check,
                measured=report.reused_from is None
                or report.delivery_proof is not None,
            )
            for check in report.checks
        ],
    }
    if report.scope in ("final", "debug", "base"):
        if report.scope == "final":
            entry["final_result"] = report.final_result
        else:
            if report.scope == "base":
                # The commit a proof is valid for; a base run's HEAD is the base.
                entry["commit"] = report.head
            entry.update(
                stage=report.stage,
                phase=report.phase,
                stage_run=report.stage_run,
                result=report.result,
            )
            if report.keyword:
                entry["keyword"] = report.keyword
            if report.marker:
                entry["marker"] = report.marker
            if report.rerun:
                entry["rerun"] = True
            if report.environment:
                entry["environment"] = dict(report.environment)
        entry["execution_profiles"] = {
            invocation: profile
            for suite in report.suites.values()
            for invocation, profile in suite.get("execution_profiles", {}).items()
        }
        entry["suites"] = {
            name: {
                key: value
                for key, value in suite.items()
                if key != "execution_profiles"
            }
            for name, suite in report.suites.items()
        }
        for suite in report.suites.values():
            for result in suite.get("cases", {}).values():
                if report.reused_from is None and not result.get("retained"):
                    result["origin_run"] = seq
                    result["origin_tree"] = (
                        report.tree_after if report.one_tree else "unknown"
                    )
    if report.admission is not None:
        entry["admission"] = report.admission
    if report.delivery_proof is not None:
        entry["delivery_proof"] = report.delivery_proof
    if report.policy is not None:
        entry["policy"] = report.policy
    if report.feature_reader_modules is not None:
        entry["feature_reader_modules"] = report.feature_reader_modules
    if report.required_selection_complete is not None:
        entry["required_selection_complete"] = report.required_selection_complete
    if report.machine:
        entry["machine"] = report.machine
    if report.waited_seconds is not None:
        entry["waited_seconds"] = report.waited_seconds
    if report.reused_from is not None:
        entry["reused_from"] = report.reused_from
    elif report.selected_modules:
        entry["selected_modules"] = report.selected_modules
    return entry


def _report_from_record(
    record: dict[str, Any],
    dirty: list[str],
    finished: str,
    *,
    slug: str = "",
    root: Path | None = None,
) -> Report:
    """The reused run's result, at the instant it was reused.

    `started` is deliberately not copied. A reuse runs no command, so charging
    it the source run's minutes would report work that never happened — and the
    same source can be reused many times, so the error compounds. Nor is the
    source's `finished`: the entry records its own instant, the moment the
    reuse was decided, so the record reads in the order it was written, and
    `reused_from` is the link to when the result it carries was proved.
    """
    generated_indices = _generated_check_indices(record)
    checks: list[Check] = []
    for index, raw_check in enumerate(record.get("checks") or []):
        if not isinstance(raw_check, dict):
            continue
        loaded = _check_from_dict(raw_check)
        if index in generated_indices:
            loaded.generated = True
        checks.append(loaded)
    for check in checks:
        # A reuse ran no command: no seconds and no failures of its own.
        check.seconds, check.failed_tests, check.failed_tests_more = None, [], 0
    suites = copy.deepcopy(record.get("suites") or {})
    for suite in suites.values():
        for value in suite.get("cases", {}).values():
            value["retained"] = True
    return Report(
        checks=checks,
        head=str(record.get("head", "unknown")),
        finished=finished,
        dirty=dirty,
        tree_before=str(record.get("tree_before", "unknown")),
        tree_after=str(record.get("tree_after", "unknown")),
        selection_base=str(record.get("selection_base", "unresolved")),
        selection_baseline=str(record.get("selection_baseline", "unresolved")),
        selector=str(record.get("selector", "unresolved")),
        selector_detail=str(record.get("selector_detail", "")),
        test_group=str(record["test_group"]),
        selection_mode=str(record["selection_mode"]),
        machine=dict(record.get("machine") or {}),
        scope=str(record.get("scope", "legacy")),
        slug=slug,
        final_result=record.get("final_result"),
        suites=suites,
        delivery_proof=copy.deepcopy(record.get("delivery_proof")),
        policy=(
            record.get("policy")
            if isinstance(record.get("policy"), str) and record.get("policy")
            else None
        ),
        root=root,
    )


def _case_outcomes(
    run: dict[str, Any], *, root: Path | None = None
) -> Iterator[tuple[str, str, str]]:
    """Each recorded case of `run` as (suite, node, outcome), a failure included."""
    for suite, value in (run.get("suites") or {}).items():
        cases = value.get("cases", {})
        for node, case in {**cases, **value.get("failures", {})}.items():
            yield suite, node, case_outcome(node, cases.get(node, case), root=root)


def _owed_delivery_failures(
    runs: list[dict[str, Any]], *, root: Path | None = None
) -> set[tuple[str, str]]:
    """The (suite, node) cases that a delivery check failed and no later run passed.

    A delivery check is a `final` run. Only its failure creates the obligation;
    a debug run only settles it, so a case that failed in a debug run alone
    keeps the selection rule of the stage that ran it. Only a pass settles it:
    a skipped or expected-failure result proves nothing about the failure.
    """
    owed: set[tuple[str, str]] = set()
    for run in runs:
        # A pass under a variable that `--env` set is no pass of the case
        # that the delivery check runs without it.
        if run.get("scope") not in ("debug", "final") or run.get("environment"):
            continue
        for suite, node, outcome in _case_outcomes(run, root=root):
            if outcome in ("passed", "xpassed", "flaky"):
                owed.discard((suite, node))
            elif outcome in ("failed", "error") and run.get("scope") == "final":
                owed.add((suite, node))
    return owed


def _superseded_by_failure(
    runs: list[dict[str, Any]],
    previous: dict[str, Any],
    *,
    root: Path | None = None,
) -> bool:
    """Whether a later delivery check failed a case that `previous` does not hold.

    A pass of an earlier tree stands for no merge candidate once a later check
    found a case that it never ran fail: the later failure is the newer fact.
    """
    held = {
        (suite, node)
        for suite, value in (previous.get("suites") or {}).items()
        for node in value.get("cases", {})
    }
    position = next(i for i, run in enumerate(runs) if run is previous)
    return any(
        outcome in ("failed", "error") and (suite, node) not in held
        for later in runs[position + 1 :]
        if later.get("scope") == "final"
        for suite, node, outcome in _case_outcomes(later, root=root)
    )


def _find_reusable(
    runs: list[dict[str, Any]],
    tree: str,
    base: str,
    test_group: str,
    selection_mode: str,
    root: Path | None = None,
    decision: affected.Decision | None = None,
) -> dict[str, Any] | None:
    """The latest recorded run this exact request can reuse, else `None`.

    Reusable means: it passed, it saw one tree from start to finish, that tree
    is the tree this request is about to test, and the selection base, the
    test group, selection mode, and current delivery policy match. Historical
    full results cannot supply a delivery policy proof.
    """
    if tree == "unknown" or base == "unresolved":
        return None
    accepted = {selection_mode}
    for run in reversed(runs):
        if (
            run.get("scope") == "final"
            and isinstance(run.get("suites"), dict)
            and has_complete_suite_results(run["suites"], root=root)
            # This early path has no current configured pytest proof. Current
            # collection and per-case retention establish environment equality.
            and not any(
                value.get("cases") for value in (run.get("suites") or {}).values()
            )
            and run.get("final_result") == "passed"
            and (
                selection_mode != "reach"
                or has_delivery_policy(run, root, decision=decision)
            )
            and run.get("passed") is True
            and not _superseded_by_failure(runs, run, root=root)
            and not any(
                c.get("name") in _final_command_check_names(root)
                for c in run.get("checks", [])
            )
            and run.get("tree_before") == run.get("tree_after")
            and run.get("tree_before") == tree
            and run.get("selection_base") == base
            and run.get("test_group") == test_group
            and run.get("selection_mode") in accepted
        ):
            return run
    return None


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _delivery_selection(
    root: Path, slug: str, decision: affected.Decision
) -> dict[str, Any]:
    excluded = workspace.relative_workspace_dir(root, slug).as_posix() + "/"
    return {
        "changed": sorted(
            p
            for p in decision.changed
            if not affected.is_inert(p, root=root) and not p.startswith(excluded)
        ),
        "group": decision.test_group,
        "scopes": {
            suite: {key: value[key] for key in ("status", "modules")}
            for suite, value in resolve_suite_scopes(root, decision, "reach").items()
        },
        "qualified_readers": sorted(decision.qualified_readers),
        "missing_map_units": (
            list(reach.missing_map_unit_modules(root))
            if _suite_uses_reach(root, "unit")
            else []
        ),
    }


def _same_delivery_selection(previous: Any, current: dict[str, Any]) -> bool:
    if not isinstance(previous, dict):
        return False
    readers = previous.get("qualified_readers", [])
    if not isinstance(readers, list) or not all(isinstance(m, str) for m in readers):
        return False
    return {**previous, "qualified_readers": readers, "missing_map_units": previous.get("missing_map_units", [])} == current


def _carried_check_environment(root: Path, check: Check) -> dict[str, Any] | None:
    """Read the verifiable environment facts for one configured deferred check.

    Returns `None` when the check failed, for non-deferred final checks (which
    always rerun), or when its external environment cannot be proved from
    prerequisite state.
    """
    if not check.passed or check.skipped is None:
        return None
    cfg_check = next(
        (
            c
            for c in config.load_config(root).checks
            if c.name == check.name and bool(c.requires)
        ),
        None,
    )
    if cfg_check is None:
        return None
    missing = _missing_deferred_prerequisite(root, cfg_check)
    if missing and missing == check.skipped:
        return {"status": "deferred", "skipped": missing}
    return None


@config.selection_inputs()
def _delivery_proof(
    root: Path, slug: str, target: str, report: Report, runs: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Bind requests, exact identities and audited inputs to this candidate."""
    from adlc import regression

    try:
        settings_body = regression.settings_text(root)
    except OSError:
        return None
    if not report.suites or not has_complete_suite_results(
        report.suites, root=root
    ):
        return None
    @functools.cache
    def origin_requests(sequence: int | None) -> dict[str, Any]:
        # Fingerprint a potentially long collection once per origin. Apply the
        # cached entries in case order to preserve precedence for shared keys.
        origin = next((r for r in runs if r.get("seq") == sequence), None)
        requests: dict[str, Any] = {}
        if origin is not None:
            for suite in origin.get("suites", {}).values():
                for invocation, request in suite.get("requests", {}).items():
                    profile = origin.get("execution_profiles", {}).get(invocation)
                    if valid_execution_profile(profile):
                        requests[_fingerprint(request)] = {
                            "request": request,
                            "profile": profile,
                        }
            for item in (origin.get("delivery_proof") or {}).get("invocations", []):
                requests[_fingerprint(item["request"])] = item
        return requests

    invocations: dict[str, Any] = {}
    for value in report.suites.values():
        for invocation, request in value.get("requests", {}).items():
            profile = value.get("execution_profiles", {}).get(invocation)
            if valid_execution_profile(profile):
                invocations[_fingerprint(request)] = {
                    "request": request,
                    "profile": profile,
                }
        for case in value.get("cases", {}).values():
            invocations.update(origin_requests(case.get("origin_run")))
    corpus = {
        node: _fingerprint(inputs) if inputs is not None else None
        for value in report.suites.values()
        for node in value.get("required_ids", [])
        if (inputs := affected.audit_inputs(root, node, report.tree_after)) is not None
    }
    final_check_names = _final_command_check_names(root)
    carried_environments = {
        check.name: environment
        for check in report.checks
        if check.name in final_check_names
        and not check.generated
        and (environment := _carried_check_environment(root, check)) is not None
    }
    proof: dict[str, Any] = {
        "version": 1,
        "candidate": report.head,
        "target": target,
        "tree": report.tree_after,
        "selection": _delivery_selection(
            root, slug, _request(slug, "reach", root, target, predict=False)[0]
        ),
        "policy": _fingerprint(settings_body),
        "invocations": list(invocations.values()),
        "corpora": corpus,
        "reason": "current collection and original execution inputs",
    }
    if carried_environments:
        proof["carried_environments"] = carried_environments
    return proof


def _configuration_probe(
    root: Path, slug: str, request: dict[str, Any]
) -> tuple[Check, dict[str, Any] | None]:
    """Run the configured recorder before collection, without a test lock."""
    with tempfile.TemporaryDirectory(prefix="adlc-configuration-") as directory:
        path, events = (
            Path(directory) / "request.json",
            Path(directory) / "events.jsonl",
        )
        payload = {
            **request,
            "root": str(root),
            "events": str(events),
            "invocation": "p1",
            "configure_only": True,
        }
        path.write_text(json.dumps(payload), encoding="utf-8")
        with _recorded_run(slug):
            built = _build_pytest_invocation(root, payload, path)
            if built is None:
                return (
                    Check("configuration", _TESTS_COMMAND, returncode=2, generated=True),
                    None,
                )
            command, child_env = built
            check = run_check(
                "configuration",
                command,
                root,
                events_path=events,
                suite=request["suite"],
                env=child_env,
            )
            check.generated = True
        evidence = read_pytest_case_events(events)
    if (
        check.passed
        and check.stopped is None
        and evidence["valid"]
        and evidence.get("configuration_complete") is True
        and (not evidence["session"] or evidence.get("exit") == 0)
        and not evidence["collected"]
        and not evidence["started"]
        and not evidence["cases"]
    ):
        return check, evidence.get("profile")
    return check, None


def _carried(check: Check, origin_seq: int) -> Check:
    """`check` as a later run carries it: the stored result without measured
    time or failures of its own, and the run that executed the command."""
    check.seconds = None
    check.cleanup_seconds = 0.0
    check.failed_tests = []
    check.failed_tests_more = 0
    if check.origin_run is None:
        check.origin_run = origin_seq
    return check


def _selection_covers(recorded: Any, context: _CheckSelectionContext) -> bool:
    """True when the recorded selection of a passed check proves `context`.

    A result that covered every test proves each request. A focused result
    proves only the request it answered: the same change set. A narrower
    selection cannot prove a broader one.

    Equal paths do not make two requests equal: a request since a full run
    describes smaller edits than a whole-feature request with the same paths.
    Two requests since the same full run need no digest, because the caller
    proves that no declared input changed after the recorded pass.
    """
    if not isinstance(recorded, dict) or recorded.get("status") != "valid":
        return False
    if recorded.get("scope") == "full":
        return True
    return (
        recorded.get("scope") == "focused"
        and context.mode == "changed"
        and recorded.get("repair_run") == context.repair_run
        and recorded.get("full_run") == context.full_run
        and (
            context.full_run is not None
            or recorded.get("changed_paths_sha256") == context.changed_paths_sha256
        )
    )


#: Run scopes eligible to execute or invalidate reusable configured command checks.
_CHECK_REUSE_SCOPES: tuple[str, ...] = ("static", "debug", "final")


def _is_input_skip(check: Check) -> bool:
    """True when `check` was skipped only because no input or code stage selected it."""
    return check.skipped is not None and (
        check.skipped.startswith(NO_INPUT_SKIP_PREFIX)
        or check.skipped == DOCUMENT_ONLY_SKIP
    )


def _policy_fingerprint(root: Path) -> str | None:
    """Digest active repository verification policy (`test-map.yml` and `config.yml`)."""
    from adlc import regression

    try:
        return _fingerprint(regression.settings_text(root))
    except OSError:
        return None


def _check_execution_fingerprint(
    root: Path, cfg_check: config.CheckConfig
) -> str | None:
    """Digest the check definition, active policy, and runner environment values
    that govern a configured command check."""
    policy_digest = _policy_fingerprint(root)
    if policy_digest is None:
        return None
    return _fingerprint(
        {
            "version": 1,
            "policy": policy_digest,
            "check": {
                "name": cfg_check.name,
                "command": list(cfg_check.command),
                "paths": list(cfg_check.paths),
                "exclude_paths": list(cfg_check.exclude_paths),
                "invalidate_on": list(cfg_check.invalidate_on),
                "scope": cfg_check.scope,
                "prerequisite": list(cfg_check.prerequisite),
                "requires": {
                    "primary_checkout": cfg_check.requires.primary_checkout,
                    "urls": list(cfg_check.requires.urls),
                    "env": list(cfg_check.requires.env),
                },
                "redact_output": cfg_check.redact_output,
                "results_json": cfg_check.results_json,
                "selection": cfg_check.selection,
            },
            "runner": {
                name: os.environ.get(name) for name in ("ENVIRONMENT", "DEBUG")
            },
        }
    )


def _check_record_failed_or_incomplete(
    check: Check, cfg_check: config.CheckConfig | None = None
) -> bool:
    """True when a non-input-skipped check record failed, stopped, skipped, or
    left selected cases unrun."""
    if _is_input_skip(check):
        return False
    if check.skipped is not None or not check.passed:
        return True
    selection = check.selection
    expects_selection = cfg_check.selection if cfg_check is not None else selection is not None
    if expects_selection:
        if not isinstance(selection, dict) or selection.get("status") != "valid":
            return True
        selected = selection.get("selected")
        if not isinstance(selected, list) or not selected:
            return True
        if _project_selection_unrun(selection):
            return True
        return any(
            isinstance(case, dict) and case.get("status") == "failed"
            for case in selection.get("cases") or []
        )
    return any(
        isinstance(summary, dict) and int(summary.get("failed") or 0) > 0
        for summary in check.summaries
    )


def _check_result_passed_cleanly(
    check: Check,
    cfg_check: config.CheckConfig,
    context: _CheckSelectionContext,
) -> bool:
    """True when an executed check passed with zero failed or unrun cases and
    selection coverage for `context`."""
    if check.skipped is not None or _check_record_failed_or_incomplete(
        check, cfg_check
    ):
        return False
    if cfg_check.selection:
        return _selection_covers(check.selection, context)
    return check.selection is None


def _eligible_check_reuse_run(run: Mapping[str, Any]) -> bool:
    """True when `run` is a `static`, `final`, or non-narrowed `debug` run
    that can supply or invalidate carried command checks."""
    scope = run.get("scope")
    if scope not in _CHECK_REUSE_SCOPES:
        return False
    if scope == "debug":
        return not (
            run.get("environment")
            or run.get("selector") == "named cases"
            or run.get("keyword")
            or run.get("marker")
        )
    return True


def _generated_check_indices(run: Mapping[str, Any]) -> frozenset[int]:
    """Indices of ADLC-generated check entries in `run['checks']`.

    Current runs stamp `generated: true` where generated entries are created.
    Pre-provenance historical runs are classified from run structure without
    comparing commands against today's `.adlc/config.yml`.
    """
    raw_checks = run.get("checks") or []
    if not isinstance(raw_checks, list):
        return frozenset()
    if any(isinstance(c, Mapping) and "generated" in c for c in raw_checks):
        return frozenset(
            idx
            for idx, c in enumerate(raw_checks)
            if isinstance(c, Mapping) and c.get("generated") is True
        )
    run_scope = run.get("scope")
    if run_scope == "debug" and (
        run.get("selector") == "named cases"
        or run.get("keyword")
        or run.get("marker")
    ):
        return frozenset(
            idx for idx, c in enumerate(raw_checks) if isinstance(c, Mapping)
        )
    generated: set[int] = set()
    seen_blocked_tests = False
    records_candidates: list[int] = []
    first_final_phase_idx: int | None = None
    for idx, entry in enumerate(raw_checks):
        if not isinstance(entry, Mapping):
            continue
        if (
            entry.get("execution_fingerprint") is not None
            or entry.get("origin_run") is not None
        ):
            continue
        name = entry.get("name")
        command = entry.get("command")
        if not isinstance(name, str) or not isinstance(command, str):
            continue
        skipped = entry.get("skipped")
        if isinstance(skipped, str) and (
            skipped.startswith(NO_INPUT_SKIP_PREFIX)
            or skipped == DOCUMENT_ONLY_SKIP
        ):
            continue
        returncode = entry.get("returncode")
        stopped = entry.get("stopped")
        decision = entry.get("decision")
        if run_scope == "final" and returncode is None and skipped is not None:
            if first_final_phase_idx is None:
                first_final_phase_idx = idx
        if name == RECORDS_CHECK[0]:
            if run_scope not in ("debug", "base") and skipped is None:
                records_candidates.append(idx)
            continue
        if name in ("tests", "collection", "configuration") and run_scope != "static":
            if " -m pytest -p adlc_pytest_plugin " in command and (
                skipped is None or stopped is not None
            ):
                generated.add(idx)
                if first_final_phase_idx is None:
                    first_final_phase_idx = idx
                continue
            if command == _TESTS_COMMAND:
                if (
                    type(returncode) is int
                    and returncode == 2
                    and skipped is None
                    and stopped is None
                ):
                    generated.add(idx)
                    if first_final_phase_idx is None:
                        first_final_phase_idx = idx
                    continue
                if name == "tests" and stopped is not None and (
                    returncode is None
                    or (type(returncode) is int and returncode == 1)
                ):
                    generated.add(idx)
                    if first_final_phase_idx is None:
                        first_final_phase_idx = idx
                    continue
                if (
                    name == "tests"
                    and returncode is None
                    and skipped is not None
                    and stopped is None
                    and not seen_blocked_tests
                ):
                    seen_blocked_tests = True
                    generated.add(idx)
                    if first_final_phase_idx is None:
                        first_final_phase_idx = idx
                    continue
        if (
            name.startswith("prerequisite:")
            and skipped is None
            and type(returncode) is int
            and returncode != 0
            and isinstance(decision, (list, tuple))
            and list(decision) == [f"{name} result: failed"]
            and not entry.get("summaries")
            and not entry.get("failed_tests")
        ):
            generated.add(idx)
            continue
        if (
            run_scope != "static"
            and name.endswith("-readiness")
            and name.removesuffix("-readiness") in SUITES
            and skipped is None
            and stopped is None
            and type(returncode) is int
            and returncode == 1
            and entry.get("seconds") is None
            and not decision
            and not entry.get("summaries")
        ):
            generated.add(idx)
            if first_final_phase_idx is None:
                first_final_phase_idx = idx
    if records_candidates:
        if (
            run_scope == "final"
            and len(records_candidates) >= 2
            and first_final_phase_idx is not None
            and records_candidates[-1] > first_final_phase_idx
        ):
            generated.add(records_candidates[0])
        else:
            generated.add(records_candidates[-1])
    return frozenset(generated)


def _configured_check_entries(run: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return non-generated check dicts recorded on `run`."""
    raw_checks = run.get("checks") or []
    if not isinstance(raw_checks, list):
        return []
    generated_indices = _generated_check_indices(run)
    return [
        entry
        for idx, entry in enumerate(raw_checks)
        if idx not in generated_indices and isinstance(entry, dict)
    ]


def _merge_carried_checks(
    checks: Sequence[Check],
    carried: Iterable[Check],
    *,
    preserve_executed: bool = False,
) -> list[Check]:
    """Merge carried check results into `checks` by `(name, command)` while
    leaving ADLC-generated check entries untouched."""
    executed = (
        {
            (check.name, check.command)
            for check in checks
            if check.skipped is None and not check.generated
        }
        if preserve_executed
        else set()
    )
    applied = [
        check for check in carried if (check.name, check.command) not in executed
    ]
    if not applied:
        return list(checks)
    replaced = {(check.name, check.command) for check in applied}
    return [
        check
        for check in checks
        if check.generated or (check.name, check.command) not in replaced
    ] + applied


def _requests_since_full_pass(
    root: Path,
    runs: list[dict[str, Any]],
    tree: str,
    decision: affected.Decision,
    slug: str,
    *,
    rerun: bool = False,
) -> dict[str, _CheckSelectionContext]:
    """Per-check debug requests after a full pass or a failed delivery.

    A check without an entry keeps the whole-feature request. A focused pass is
    passed over, so the changes accumulate until the next full pass. A failed or
    incomplete result ends the search: an older full pass must not hide it.
    """
    if tree == "unknown" or decision.baseline in ("", "unresolved", "unknown"):
        return {}
    requests: dict[str, _CheckSelectionContext] = {}
    for cfg_check in config.load_config(root).checks:
        if not (
            cfg_check.enabled and cfg_check.scope == "final" and cfg_check.selection
        ):
            continue
        full = _last_full_pass(runs, cfg_check)
        if full is None:
            repair = _failed_delivery_cases(runs, cfg_check)
            if repair:
                seq, failed = repair
                requests[cfg_check.name] = replace(
                    _build_check_selection_context(
                        decision,
                        selection_mode="reach",
                        selection_base=decision.baseline,
                        tree=tree,
                        root=root,
                        slug=slug,
                        purpose="before-delivery",
                    ),
                    repair_run=seq,
                    failed_tests=failed,
                )
            continue
        if rerun:
            continue
        run, check = full
        start = run.get("tree_after")
        if (
            check.command != " ".join(cfg_check.command)
            or check.execution_fingerprint is None
            or check.execution_fingerprint
            != _check_execution_fingerprint(root, cfg_check)
            or not isinstance(start, str)
            or run.get("tree_before") != start
            or not affected.is_tree(root, start)
        ):
            continue
        changed = affected.changed_since(root, start, tree)
        # A runtime dependency can affect every test, and a selector may ignore
        # a path outside `paths`. A selector also refuses or widens a request
        # without any path of its own.
        if any(
            affected._names(path, cfg_check.invalidate_on) for path in changed
        ) or not any(_path_matches_check(path, cfg_check) for path in changed):
            continue
        requests[cfg_check.name] = replace(
            _build_check_selection_context(
                replace(decision, baseline=start, changed=tuple(changed)),
                selection_mode="reach",
                purpose="before-delivery",
                selection_base=start,
                tree=tree,
                root=root,
                slug=slug,
            ),
            full_run=int(run["seq"]),
        )
    return requests


def _failed_delivery_cases(
    runs: list[dict[str, Any]], cfg_check: config.CheckConfig
) -> tuple[int, tuple[str, ...]] | None:
    """Include failures from other screens until a clean full execution.

    Use the complete redacted case list. The printed failed_tests list can
    omit cases and a copied result is not another attempt.
    """
    latest = None
    failed: set[str] = set()
    for run in reversed(runs):
        if not _eligible_check_reuse_run(run) or run.get("reused_from") is not None:
            continue
        for entry in _configured_check_entries(run):
            if entry.get("name") != cfg_check.name or entry.get("origin_run") is not None:
                continue
            check = _check_from_dict(entry)
            selection = check.selection or {}
            if check.command != " ".join(cfg_check.command):
                continue
            if (
                selection.get("scope") == "full"
                and run.get("tree_before") == run.get("tree_after")
                and run.get("tree_after") not in (None, "", "unknown")
                and not _check_record_failed_or_incomplete(check, cfg_check)
            ):
                return (latest, tuple(sorted(failed))) if latest is not None else None
            if run.get("scope") != "final" or selection.get("purpose") != "delivery":
                continue
            for case in selection.get("cases") or []:
                if isinstance(case, dict) and case.get("status") == "failed":
                    failed.add(case["id"])
                    if latest is None:
                        latest = run["seq"]
    return (latest, tuple(sorted(failed))) if latest is not None else None


def _last_full_pass(
    runs: list[dict[str, Any]], cfg_check: config.CheckConfig
) -> tuple[dict[str, Any], Check] | None:
    """The latest run that executed the full selection of `cfg_check` to a clean
    pass, or None when a later run of the check failed or was incomplete."""
    for run in reversed(runs):
        if not _eligible_check_reuse_run(run):
            continue
        for entry in _configured_check_entries(run):
            if entry.get("name") != cfg_check.name:
                continue
            check = _check_from_dict(entry)
            if _is_input_skip(check):
                continue
            if _check_record_failed_or_incomplete(check, cfg_check):
                return None
            if (
                check.origin_run is None
                and run.get("reused_from") is None
                and (check.selection or {}).get("scope") == "full"
            ):
                if run.get("tree_before") != run.get("tree_after"):
                    return None
                return run, check
    return None


def _covered_checks(
    root: Path,
    runs: list[dict[str, Any]],
    tree: str,
    decision: affected.Decision,
    *,
    slug: str | None = None,
    scopes: Sequence[str] = ("static", "final"),
    include_deferred: bool = True,
    delivery: bool = False,
    requests: Mapping[str, _CheckSelectionContext] = MappingProxyType({}),
) -> dict[str, Check]:
    """Configured checks whose latest clean passing execution still covers `tree`.

    Shared across `run_with_wait`, `run_for_merge`, and `run_debug_cases`
    (`implement`, `resolve`, and critic `--feature` runs without `--rerun` or
    `--env`). A check with nonempty `paths` selected by `decision` is covered when:
    - tracing from its latest non-input-skipped configured record across
      `static`, non-narrowed `debug` (without `environment`, `named cases`,
      `keyword`, or `marker`), and `final` runs follows any chained
      `origin_run` (or copied run `reused_from` when the check carries no
      explicit `origin_run`) back to one executing run on an unchanged known
      Git tree (`tree_before == tree_after`);
    - no later `static`, non-narrowed `debug`, or `final` run after the
      executing run recorded a failed, incomplete, or non-input-skipped
      result for that configured check;
    - the executing run passed cleanly (`_check_result_passed_cleanly`) with
      matching `command` and `execution_fingerprint` (retaining compatibility
      when a historical `final` record predates `execution_fingerprint`);
    - no path differing between the executing run's tested tree and `tree`
      matches the check's triggers (`paths` outside `exclude_paths`),
      `invalidate_on` (including inside `exclude_paths`), or `.adlc/config.yml`;
      and
    - `_selection_covers` holds when `selection: true`. Delivery requires
      full coverage for each selected final check.

    A check without `paths` states no inputs and is never covered. Every other
    doubt leaves the check out so it executes normally.
    """
    if tree == "unknown" or decision.baseline in ("", "unresolved", "unknown"):
        return {}
    context = _build_check_selection_context(
        decision,
        selection_mode="reach",
        selection_base=decision.baseline,
        tree=tree,
        root=root,
        slug=slug,
    )
    config_path = config.CONFIG_PATH.as_posix()
    index_by_seq = {
        run["seq"]: idx
        for idx, run in enumerate(runs)
        if isinstance(run, dict) and type(run.get("seq")) is int
    }
    changed_since: dict[str, list[str] | None] = {}
    covered: dict[str, Check] = {}
    for cfg_check in config.load_config(root).checks:
        if (
            not cfg_check.enabled
            or cfg_check.scope not in scopes
            or (not include_deferred and bool(cfg_check.requires))
        ):
            continue
        if not cfg_check.paths or not any(
            _path_matches_check(path, cfg_check) for path in decision.changed
        ):
            continue
        expected_fp = _check_execution_fingerprint(root, cfg_check)
        if expected_fp is None:
            continue
        expected_cmd = " ".join(cfg_check.command)
        source_index, source, record, result = next(
            (
                (idx, run, check, loaded)
                for idx in range(len(runs) - 1, -1, -1)
                for run in (runs[idx],)
                if isinstance(run, dict) and _eligible_check_reuse_run(run)
                for check in _configured_check_entries(run)
                if check.get("name") == cfg_check.name
                and not _is_input_skip(loaded := _check_from_dict(check))
            ),
            (-1, None, None, None),
        )
        if source is None or record is None or result is None:
            continue
        if result.skipped is not None or not result.passed:
            continue
        origin_index, origin, origin_record, origin_check = (
            source_index,
            source,
            record,
            result,
        )
        valid_chain = True
        while True:
            raw_origin = origin_record.get("origin_run")
            if raw_origin is not None:
                if type(raw_origin) is not int:
                    valid_chain = False
                    break
                next_seq = raw_origin
            else:
                raw_reused = origin.get("reused_from")
                if raw_reused is None:
                    break
                if type(raw_reused) is not int:
                    valid_chain = False
                    break
                next_seq = raw_reused
            next_index = index_by_seq.get(next_seq)
            if next_index is None or not (0 <= next_index < origin_index):
                valid_chain = False
                break
            next_run = runs[next_index]
            if not _eligible_check_reuse_run(next_run):
                valid_chain = False
                break
            next_record = next(
                (
                    c
                    for c in _configured_check_entries(next_run)
                    if c.get("name") == cfg_check.name
                ),
                None,
            )
            if next_record is None:
                valid_chain = False
                break
            next_check = _check_from_dict(next_record)
            if next_check.skipped is not None or not next_check.passed:
                valid_chain = False
                break
            origin_index, origin, origin_record, origin_check = (
                next_index,
                next_run,
                next_record,
                next_check,
            )
        if not valid_chain or type(origin.get("seq")) is not int:
            continue
        if any(
            isinstance(later, dict)
            and _eligible_check_reuse_run(later)
            and any(
                c.get("name") == cfg_check.name
                and _check_record_failed_or_incomplete(_check_from_dict(c), cfg_check)
                for c in _configured_check_entries(later)
            )
            for later in runs[origin_index + 1 :]
        ):
            continue
        origin_tree = origin.get("tree_after")
        if (
            not isinstance(origin_tree, str)
            or origin_tree == "unknown"
            or origin.get("tree_before") != origin_tree
        ):
            continue
        fingerprint_matches = origin_check.execution_fingerprint == expected_fp or (
            origin_check.execution_fingerprint is None
            and origin.get("scope") == "final"
        )
        request = requests.get(cfg_check.name, context)
        if delivery and cfg_check.scope == "final" and cfg_check.selection:
            request = replace(context, mode="full", changed_paths=None)
        # A whole-feature pass still covers the narrower delta, but never
        # a repair that also asks for failures from a different screen.
        acceptable = (request, context) if request.full_run is not None else (request,)
        if (
            origin_check.command != expected_cmd
            or not fingerprint_matches
            or not any(
                _check_result_passed_cleanly(origin_check, cfg_check, candidate)
                for candidate in acceptable
            )
        ):
            continue
        if origin_tree not in changed_since:
            if not affected.is_tree(root, origin_tree):
                changed_since[origin_tree] = None
            elif origin_tree == tree:
                changed_since[origin_tree] = []
            else:
                try:
                    changed_since[origin_tree] = affected.changed_since(
                        root, origin_tree, tree
                    )
                except (OSError, subprocess.SubprocessError):
                    changed_since[origin_tree] = None
        changed = changed_since[origin_tree]
        if (
            changed is None
            or config_path in changed
            or any(
                affected.path_matches_check_inputs(path, cfg_check)
                for path in changed
            )
        ):
            continue
        covered[cfg_check.name] = _carried(origin_check, int(origin["seq"]))
    return covered


def _reuse_delivery(
    ws: Workspace,
    target: str,
    tree: str,
    runs: list[dict[str, Any]],
    decision: affected.Decision,
) -> tuple[Report | None, list[dict[str, Any]]]:
    root, slug = ws.root, ws.slug
    started = state.now()
    probes: list[dict[str, Any]] = []
    if (
        tree == "unknown"
        or relevant_dirty(root, slug)
        or not any(r.get("delivery_proof") for r in runs)
    ):
        return None, probes
    if decision.baseline == "unresolved":
        return None, probes
    from adlc import regression

    selection = _delivery_selection(root, slug, decision)
    policy_digest = _fingerprint(regression.settings_text(root))
    final_check_names = _final_command_check_names(root)
    deferred_names = set(deferred_check_names(root)) | set(kpi.BROWSER_CHECKS)
    expected_carried = tuple(
        c.name for c in _selected_final_checks(root, decision, "reach")
    )
    for index in range(len(runs) - 1, -1, -1):
        previous = runs[index]
        proof = previous.get("delivery_proof")
        if not (
            previous.get("scope") == "final"
            and previous.get("passed") is True
            and previous.get("final_result") == "passed"
            and previous.get("tree_before") == previous.get("tree_after")
            and not _superseded_by_failure(runs, previous, root=root)
            and not any(
                later.get("scope") == "final"
                and (
                    (
                        later.get("tree_before") == later.get("tree_after") == tree
                        and later.get("passed") is False
                    )
                    or any(
                        c.get("name") in final_check_names
                        and not _check_from_dict(c).passed
                        for c in _configured_check_entries(later)
                    )
                )
                for later in runs[index + 1 :]
            )
            and isinstance(proof, dict)
            and proof.get("version") == 1
            and proof.get("tree") == tree
            and proof.get("tree") == previous.get("tree_after")
            and proof.get("target") == target
            and proof.get("candidate") == previous.get("head")
            and _same_delivery_selection(proof.get("selection"), selection)
            and proof.get("policy") == policy_digest
            and affected.is_tree(root, tree)
            and has_delivery_policy(
                previous, root, decision=decision, slug=slug, target=target
            )
        ):
            continue
        if (
            subprocess.run(
                [
                    "git",
                    "merge-base",
                    "--is-ancestor",
                    str(proof.get("candidate", "")),
                    "HEAD",
                ],
                cwd=root,
                capture_output=True,
                check=False,
            ).returncode
            != 0
        ):
            continue
        origin_seq = int(previous.get("reused_from") or previous["seq"])
        carried_checks: list[Check] = []
        valid_carried = True
        for raw_check in _configured_check_entries(previous):
            if raw_check.get("name") not in final_check_names:
                continue
            carried = _check_from_dict(raw_check)
            if not carried.passed or (
                carried.name not in deferred_names and carried.skipped is not None
            ):
                valid_carried = False
                break
            carried_checks.append(_carried(carried, origin_seq))
        if not valid_carried or not set(expected_carried) <= {
            check.name for check in carried_checks
        }:
            continue
        if carried_checks:
            saved_environments = proof.get("carried_environments")
            if not isinstance(saved_environments, dict):
                return None, probes
            for carried in carried_checks:
                saved_env = saved_environments.get(carried.name)
                if not isinstance(saved_env, dict) or (
                    _carried_check_environment(root, carried) != saved_env
                ):
                    return None, probes
        profiles: dict[str, Any] = {}
        executions: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        probe_checks: list[Check] = []
        invocations = proof.get("invocations")
        if not isinstance(invocations, list):
            continue
        if not invocations and not carried_checks:
            continue
        for item in invocations:
            if not isinstance(item, dict) or not valid_execution_profile(
                item.get("profile")
            ):
                return None, probes
            request = item.get("request")
            if not isinstance(request, dict) or not request.get("modules"):
                return None, probes
        if invocations and affected.tree_hash(root, slug) != tree:
            return None, probes
        settings = (
            _execution_settings(root) if invocations and _delivery_admission.get() else None
        )
        for item in invocations:
            request = item["request"]
            check, profile = _configuration_probe(root, slug, request)
            probes.append(_check_to_dict(check))
            probe_checks.append(check)
            if profile is None or not equivalent_execution_profiles(
                item.get("profile"), profile
            ):
                return None, probes
            key = _fingerprint(request)
            profiles[key] = profile
            if not request.get("collect"):
                ids = request.get("collected_ids") or []
                if not isinstance(ids, list) or not all(isinstance(n, str) for n in ids):
                    return None, probes
                for node in ids:
                    executions.setdefault(node, []).append((key, item["profile"]))
        if invocations and affected.tree_hash(root, slug) != tree:
            return None, probes
        facts = GitChangeFacts(root)
        retained: dict[str, dict[str, Any]] = {}
        valid = True
        origins = {run["seq"]: run for run in runs}
        with config.selection_inputs():
            for suite, value in previous["suites"].items():
                retained[suite] = {}
                for node, case in value.get("cases", {}).items():
                    origin = origins.get(case.get("origin_run"), {})
                    original_profile = origin.get("execution_profiles", {}).get(
                        case.get("invocation")
                    )
                    current_profile = next(
                        (
                            profiles[key]
                            for key, saved_profile in executions.get(node, ())
                            if equivalent_execution_profiles(
                                original_profile,
                                saved_profile,
                                node.split("::", 1)[0],
                            )
                        ),
                        None,
                    )
                    result = retain_completed_case(
                        facts,
                        suite,
                        node,
                        runs,
                        tree,
                        current_profile=current_profile,
                    )
                    if result is None:
                        valid = False
                        break
                    retained[suite][node] = result
                if not valid:
                    break
        if not valid or affected.tree_hash(root, slug) != tree:
            return None, probes
        report = _report_from_record(previous, [], state.now(), slug=slug, root=root)
        report.started = started
        report.head = state.head(root)
        report.tree_before = report.tree_after = tree
        report.selection_base = report.selection_baseline = target
        report.reused_from = origin_seq
        report.checks = [*probe_checks, *carried_checks]
        for suite, cases in retained.items():
            report.suites[suite]["cases"] = cases
        report.delivery_proof = {
            **proof,
            "candidate": report.head,
            "target": target,
            "tree": tree,
            "reason": "identical tree and target with unchanged selection, case inputs, audit corpora, configured profiles, and carried check environments",
            "probe_checks": probes,
        }
        if settings is not None:
            admit_delivery()
            if _execution_settings(root) != settings:
                raise StalePreparation
        report.finished = state.now()
        return report, probes
    return None, probes


def _apply_outer_admission(report: Report) -> None:
    """Propagate verified outer heavy-run admission into a newly recorded merge report."""
    if report.waited_seconds is not None:
        return
    outer = heavy_run.outer_waited()
    if outer is None:
        return
    report.waited_seconds = outer.seconds
    report.admission = outer.evidence()
    note = (
        f"queue: waited {outer.seconds} s for {outer.holder}"
        if outer.holder
        else "queue: no wait"
    )
    for check in report.checks:
        if not check.generated or check.name != "tests":
            continue
        for index, line in enumerate(check.decision):
            if line.startswith("queue: "):
                if outer.holder:
                    check.decision[index] = note
                break
        else:
            check.decision.append(note)
        break


def run_for_merge(ws: Workspace, target: str) -> Report:
    """Run the delivery check of the completed merge candidate against its
    actual target.

    Current collection establishes execution equivalence before case retention.
    A changed candidate reconstructs the required feature scope before retaining
    valid completed results from each original tested tree.
    A suite with no narrow answer is deferred to the batch run; only an
    unresolved baseline or target leaves the check incomplete.
    This runs after close, outside the lifecycle execution window.
    """
    root, slug = ws.root, ws.slug
    heavy_run.report_step("selecting tests and readers")
    tree = affected.tree_hash(root, slug)
    decision, base = _request(slug, "reach", root, target, predict=False, tree=tree)
    heavy_run.report_step("checking earlier verification evidence")
    records_path = _records_path(root, slug)
    records_snapshot: dict[str, str | None] = {}
    runs, warning = _load_records(records_path, snapshot=records_snapshot)
    try:
        carried = _covered_checks(root, runs, tree, decision, slug=slug, delivery=True)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ):
        carried = {}
    selected_static_with_paths = [
        cfg_check
        for cfg_check in config.load_config(root).checks
        if cfg_check.enabled
        and cfg_check.scope == "static"
        and cfg_check.paths
        and any(_path_matches_check(path, cfg_check) for path in decision.changed)
    ]
    static_checks_covered = all(
        cfg_check.name in carried for cfg_check in selected_static_with_paths
    )
    carried_static = (
        [carried[cfg_check.name] for cfg_check in selected_static_with_paths]
        if static_checks_covered
        else []
    )
    # Records without input proof use current collection and case retention.
    report: Report | None = None
    probes: list[dict[str, Any]] = []
    if static_checks_covered:
        try:
            report, probes = _reuse_delivery(ws, target, tree, runs, decision)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            SyntaxError,
            UnicodeError,
            subprocess.SubprocessError,
            tarfile.TarError,
        ):
            report, probes = None, []
        if report is not None:
            if carried_static:
                report.checks = _merge_carried_checks(report.checks, carried_static)
            admit_delivery()
            _apply_outer_admission(report)
            report.record_warning = warning
            _record(ws, report)
            return report
        current_decision, _ = _request(slug, "reach", root, target, predict=False)
        match = _find_reusable(
            runs, tree, base, decision.test_group, "reach", root, current_decision
        )
        if match is not None:
            report = _report_from_record(
                match, relevant_dirty(root, slug), state.now(), root=root
            )
            if carried_static:
                report.checks = _merge_carried_checks(report.checks, carried_static)
            admit_delivery()
            report.reused_from = int(match["seq"])
            report.record_warning = warning
            # Publication validates the latest row. An intervening unrelated
            # check must not send a valid zero-case reuse into a refresh loop.
            if _delivery_admission.get() and match is not runs[-1]:
                _apply_outer_admission(report)
                _record(ws, report)
            return report

    def _delivery_carried_valid(current: list[dict[str, Any]]) -> bool:
        updated = _covered_checks(root, current, tree, decision, slug=slug, delivery=True)
        if not all(name in updated for name in carried):
            return False
        for name in carried:
            carried[name] = updated[name]
        return True

    token = _carried_checks.set(carried)
    try:
        report = run_all(
            root,
            slug,
            selection_mode="reach",
            tree_before=tree,
            selection_base=base,
            decision=_request(slug, "reach", root, target)[0],
            target=target,
            holder_command="./adlc merge",
            scope="final",
            runs=runs,
            records_snapshot=records_snapshot,
            records_valid=_delivery_carried_valid if carried else None,
        )
        # Empty when a stale preparation started the run again on a new tree.
        carried = _carried_checks.get()
    finally:
        _carried_checks.reset(token)
    # The static plan records a check that it does not select as skipped; the
    # carried result replaces only that placeholder, never an executed result.
    report.checks = _merge_carried_checks(
        report.checks,
        carried.values(),
        preserve_executed=True,
    )
    admit_delivery()
    heavy_run.report_step("recording verification evidence")
    _apply_outer_admission(report)
    report.record_warning = warning
    if report.one_tree and report.final_result == "passed":
        report.delivery_proof = _delivery_proof(root, slug, target, report, runs)
        if report.delivery_proof is not None:
            report.delivery_proof["probe_checks"] = probes
    _record(ws, report)
    _publish_flaky_owners(ws, report)
    return report


def _replace_verification(ws: Workspace, report: Report) -> None:
    """Persist publication progress on its original measured run."""
    path = _records_path(ws.root, ws.slug)
    with workspace.path_lock(path):
        runs, warning = _load_records(path)
        if warning or report.seq is None:
            raise StateError(
                "cannot update the measured retry record",
                "repair the verification record before publication",
            )
        index = next(
            (i for i, run in enumerate(runs) if run["seq"] == report.seq), None
        )
        if index is None:
            raise StateError(
                "the measured retry run is missing",
                "repair the verification record before publication",
            )
        runs[index] = _record_entry(report, report.seq)
        report.generated_records = _records_text(runs)
        _save_records(path, runs, text=report.generated_records)
    _regenerate(ws)


def _publish_flaky_owners(ws: Workspace, report: Report) -> None:
    """Local attempts reach disk before any owner operation can leave the machine."""
    from adlc import linear

    pending = [
        (suite, node, case)
        for suite, value in report.suites.items()
        for node, case in value.get("cases", {}).items()
        if retry_passed(node, case, root=ws.root)
        and case_outcome(node, case, root=ws.root) != "flaky"
    ]
    if not pending or not report.one_tree:
        return
    has_linear = linear.has_scope(ws)
    runs, _ = _load_records(_records_path(ws.root, ws.slug))
    for suite, node, case in pending:
        if not has_linear:
            case["owner"] = {"status": "no-linear"}
            case["owner_error"] = (
                "no Linear team is configured to confirm a flaky-test owner; "
                "repair the intermittent test before merging"
            )
            _replace_verification(ws, report)
            continue
        if (
            isinstance(case.get("owner"), dict)
            and case["owner"].get("status") == "no-linear"
        ):
            case.pop("owner", None)
        origin = next((run for run in runs if run["seq"] == case.get("origin_run")), {})
        try:
            linear.confirm_flaky_owner(
                linear.client(),
                ws,
                suite=suite,
                node=node,
                case=case,
                run=origin.get("seq"),
                source=origin.get("head", ""),
                target=origin.get("selection_base", ""),
                save=lambda: _replace_verification(ws, report),
            )
            case.pop("owner_error", None)
        except StateError as error:
            cause = linear.redact_secret_shaped(str(error).strip())
            step = linear.redact_secret_shaped(error.next_action.strip())
            if cause and step:
                case["owner_error"] = f"{cause}; {step}"
            else:
                case["owner_error"] = (
                    cause or step or "flaky-test owner publication is not confirmed"
                )
        _replace_verification(ws, report)
    unresolved_failure = any(
        case_outcome(node, value.get("cases", {}).get(node, case), root=ws.root)
        in ("failed", "error")
        for value in report.suites.values()
        for node, case in {
            **value.get("failures", {}),
            **value.get("cases", {}),
        }.items()
    )
    final_check_names = _final_command_check_names(ws.root)
    unresolved_failure |= any(
        check.name in final_check_names and not check.passed
        for check in report.checks
    )
    report.final_result = (
        "failed"
        if unresolved_failure
        else (
            "passed"
            if has_complete_suite_results(report.suites, root=ws.root)
            else "incomplete"
        )
    )
    if report.final_result == "passed":
        report.delivery_proof = _delivery_proof(
            ws.root, ws.slug, report.selection_base, report, runs
        )
    _replace_verification(ws, report)


def _records_only(ws: Workspace) -> tuple[bool, str | None]:
    """Whether the open run's stage verifies the record alone, and why or why not.

    A document stage changes no code, so only the record check applies.
    An uncommitted path that an application check reads, or no open run to
    name the stage, selects applicable static checks: the stage name alone must
    not let changed code escape lint and type checks.
    """
    run = lifecycle.open_run(ws.state)
    if run is None:
        return False, "applicable static checks selected: no stage run is open"
    stage = run.get("stage")
    if stage not in workflow_rules.DOCUMENT_STAGES and stage != "resolve":
        return False, None
    for path in uncommitted(ws.root, ws.slug):
        if affected.is_static_check_input(path, root=ws.root):
            return (
                False,
                f"applicable static checks selected: the uncommitted change holds "
                f"{path}, which an application check reads",
            )
    return True, f"document-only stage {stage}: application checks skipped"


def run_with_wait(ws: Workspace, *, rerun: bool = False, full: bool = False) -> Report:
    """Run static checks (reusing covered declared-input passes unless `--rerun`),
    or an explicitly requested final whole-suite check.

    A static request starts no prediction, collection, tests, or test wait, and
    always executes the built-in `records` check.
    An explicit final request closes its wait even when a command is interrupted.
    """
    root, slug = ws.root, ws.slug
    regenerated = state.write_timeline(ws)
    tree_before = affected.tree_hash(root, slug)
    # Resolve the test group without consulting the application reachability map.
    decision, base = _request(slug, "full", root, predict=False)
    selection_mode = "full" if full else "reach"
    records_only, reason = (False, None) if full else _records_only(ws)
    runs, warning = _load_records(_records_path(root, slug))

    if full and not rerun:
        match = _find_reusable(
            runs, tree_before, base, decision.test_group, selection_mode
        )
        if match is not None:
            report = _report_from_record(
            match, relevant_dirty(root, slug), state.now(), root=root
        )
            report.reused_from = int(match["seq"])
            report.record_warning = warning
            _record(ws, report)
            return report

    def reusable(history: list[dict[str, Any]], tree: str) -> dict[str, Check]:
        try:
            return _covered_checks(
                root,
                history,
                tree,
                decision,
                slug=slug,
                scopes=("static",),
                include_deferred=False,
            )
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            return {}

    carried = {} if full or rerun or records_only else reusable(runs, tree_before)
    token = _carried_checks.set(carried)
    try:
        report = run_all(
            root,
            slug,
            selection_mode=selection_mode,
            tree_before=tree_before,
            selection_base=base,
            decision=decision,
            scope="final" if full else "static",
            runs=runs,
            wait_workspace=ws if full else None,
            records_only=records_only,
        )
    finally:
        _carried_checks.reset(token)

    pending = covered = carried
    if carried and not report.one_tree:
        # An edit can select a command that had no inputs at the start.
        decision, base = _request(slug, "full", root, predict=False)
        covered = reusable(runs, report.tree_after)
        selected = {
            cfg.name
            for cfg in config.load_config(root).checks
            if cfg.scope == "static"
            and _check_selected(
                cfg, decision, selection_mode="reach", selection_base=base
            )
        }
        pending = carried | {
            check.name: check
            for check in report.checks
            if not check.generated and _is_input_skip(check) and check.name in selected
        }

    def reconcile(latest: list[dict[str, Any]]) -> None:
        valid = covered if latest == runs else reusable(latest, report.tree_after)
        results = [
            valid[name]
            if name in valid
            else Check(
                name=name,
                command=previous.command,
                returncode=None,
                stopped="no current result for the selected inputs",
                execution_fingerprint=previous.execution_fingerprint,
            )
            for name, previous in pending.items()
        ]
        report.checks = _merge_carried_checks(
            report.checks, results, preserve_executed=True
        )

    for check in report.checks:
        if check.generated and check.name == RECORDS_CHECK[0]:
            if regenerated is not None:
                check.decision.append(
                    f"regenerated {regenerated.as_posix()} before the check"
                )
            if reason:
                check.decision.append(reason)
    report.record_warning = warning
    _record(ws, report, before_save=reconcile if carried else None)
    return report


#: The stages whose critics run the feature's selection with `--feature`.
FEATURE_TEST_STAGES = ("code-review", "code-security-review")


def _should_include_qualified_readers(
    ws: Workspace,
    run: dict[str, Any],
) -> bool:
    """Whether a `--feature` verification run owes whole-feature qualified content readers.

    Implementation and intermediate phase checks stay small. Qualified content
    readers join once at the last code review before acceptance (when no
    required phases remain pending or unreviewed outside the run) and in a
    resolve rerun covering that review.
    """
    stage = str(run.get("stage") or "")
    cov = workflow_rules.coverage(ws.state)
    if stage in FEATURE_TEST_STAGES:
        if cov.pending or cov.remediation_pending:
            return False
        run_phases = set(run.get("phases") or ())
        return not (set(cov.review_due.get(stage, ())) - run_phases)
    if stage == "resolve":
        if cov.pending or cov.remediation_pending:
            return False
        reviews = set(run.get("reviews") or ())
        covered = [
            entry
            for entry in workflow_rules.open_reviews(ws.state)
            if entry.get("review") in reviews
            and entry.get("stage") in FEATURE_TEST_STAGES
        ]
        if not covered:
            return False
        for review_stage in {str(e["stage"]) for e in covered}:
            covered_phases = {
                str(p)
                for e in covered
                if e.get("stage") == review_stage
                for p in (e.get("phases") or ())
            }
            if set(cov.review_due.get(review_stage, ())) - covered_phases:
                return False
        return True
    return False


@config.selection_inputs()
def _active_qualified_readers(
    root: Path, decision: affected.Decision, *, tree: str = "unknown"
) -> dict[str, list[str]]:
    """Non-slow qualified content readers in suites configured for `reach`."""
    by_suite: dict[str, list[str]] = {suite: [] for suite in SUITES}
    index = decision.index_for(root, tree)
    for module in decision.qualified_readers:
        if affected.is_slow_case(root, module, index=index):
            continue
        suite = _module_suite(module, root)
        if (
            _suite_selection(root, suite) == config.SUITE_SELECTION_REACH
            and module not in by_suite[suite]
        ):
            by_suite[suite].append(module)
    return by_suite


def _qualified_readers_covered(
    suites: Mapping[str, Any], decision: affected.Decision, root: Path
) -> bool:
    """True when `suites` collected every active qualified reader as a whole module."""
    for suite, modules in _active_qualified_readers(root, decision).items():
        if not modules:
            continue
        entry = suites.get(suite)
        if not isinstance(entry, Mapping):
            return False
        if entry.get("collection") != "complete":
            return False
        subjects = entry.get("required_subjects") or ()
        uncollected = set(_uncollected_modules(entry))
        for module in modules:
            if module not in subjects or module in uncollected:
                return False
    return True


def _with_qualified_readers(
    root: Path,
    decision: affected.Decision,
    *,
    workspace_prefix: str = "",
    source_facts: Callable[[bool], reach.SourceIndex] | None = None,
) -> affected.Decision:
    """Populate `decision.qualified_readers` for observable non-workspace paths."""
    relevant = [
        p
        for p in decision.changed
        if not (
            workspace_prefix
            and (p == workspace_prefix or p.startswith(workspace_prefix + "/"))
        )
    ]
    if not relevant:
        return decision
    computed = affected.qualified_readers(
        root, relevant, head=affected._head(root), source_facts=source_facts
    )
    if not computed:
        return decision
    return replace(
        decision,
        qualified_readers=tuple(
            dict.fromkeys([*decision.qualified_readers, *computed])
        ),
    )


def run_debug_cases(
    ws: Workspace,
    ids: list[str],
    keyword: str | None = None,
    marker: str | None = None,
    *,
    feature: bool = False,
    rerun: bool = False,
    environment: dict[str, str] | None = None,
    acquisition_budget: heavy_run.AdmissionBudget | None = None,
) -> Report | None:
    """Run a stage worker's named cases, or the cases its uncommitted change
    selects, and record them as one `scope: debug` entry.

    It runs no static check: the stage's own `./adlc verify` owns static checks,
    and a debug run would repeat them for each reproducer. It makes no
    prediction request either: the bounded reader rules already give the bound
    that retention trusts, and a request costs seconds on every run.

    Named selections reach pytest as its arguments at execution. Both kinds of
    run start at `HEAD`, the open run's last commit, and retain the earlier
    debug outcomes that the current tree leaves valid. A named list that spells
    every case of a module runs as the module's path does: the two forms of
    one selection behave the same. A derived run and a selection that holds a
    module entry run with the pytest workers under the heavy-run lock, because
    each can hold several modules, unless the proof pass below finds nothing to
    execute or every started suite and final check states `lock: none`
    (`_prepared_lock`); a selection of node IDs only takes no lock and runs serially, so
    one reproducer never waits behind a whole suite. Both lock-holding kinds
    execute every suite after a completed failure: a failed case is never retained,
    so a pre-existing failure in an earlier suite would otherwise leave the
    later suites unrun on every repeat, and the implement finish check needs
    the required selection completed (`phase_test_problems`). The eligible
    derived stage runs take delivery's required selection: changed tests,
    smoke cases, and source audits, and no other reader.

    Before such a run queues, a proof pass collects the selection outside the
    lock, which executes no case (`_prove_retained`). When every collected case
    has retained evidence, the inputs are unchanged after the pass, and no
    frontend check is selected, the run records its result without the lock, a
    queue wait, or a `waited_seconds`. Otherwise it queues, collects again, and
    decides as before, because the wait can change the tree or the record.

    With `feature`, a code critic runs the selection that the delivery check
    will run for the feature's own change since its last merge of the default
    branch, plus the whole test `ids` modules its search found reading the
    changed values (`_select_cases_of_feature`). An automatic review with no
    reader or observable change outside the workspace skips the missing-map
    fallback. Explicit reruns and resolve runs keep their required selection.

    A code critic's repeat of that run on the same tree, reader modules, and
    filters reuses an earlier `passed` run whose required selection was
    complete, when the ordinary case retention still holds for its cases
    (`_reusable_feature_run`): it starts no test case and records the reuse.
    The repeat only displays a result the earlier run proved. `rerun` and a
    `resolve` run do not use whole-run `--feature` reuse; configured command
    checks with nonempty `paths` still share declared-input reuse via
    `_covered_checks` across `implement`, `resolve`, and critic `--feature`
    runs whenever `--rerun` and `--env` are absent.

    With `rerun` and no `feature`, a named run is forced: it executes every
    selected case, retains no earlier outcome (`retain_from="none"`), and
    makes no proof pass, so a worker can prove an ordered or repeated sequence
    on a tree where the cases already passed. `environment` holds the
    variables that `--env` set for its test processes; the entry records
    `rerun` and `environment`. A `--feature` run keeps its own `rerun`
    meaning above.

    Returns `None`, after it printed the reason, when a derived selection has
    no case to run: nothing started, so nothing is recorded.
    """
    acquisition_budget = acquisition_budget or heavy_run.AdmissionBudget()
    root, slug = ws.root, ws.slug
    run = lifecycle.open_run(ws.state)
    if run is None:
        raise StateError(
            f"no stage run is open for {slug}: a debug run records the stage and "
            "phase of an open run and its test wait",
            "outside a stage run, start the cases with `.venv/bin/pytest <node-id>`",
        )
    if feature and run.get("stage") not in (*FEATURE_TEST_STAGES, "resolve"):
        raise StateError(
            f"--feature is the code critics' run; the open run is {run.get('stage')}",
            f"name the cases with `./adlc verify {slug} --debug <node-id>`",
        )
    phase = _attributed_phase(ws.state.get("execution") or [], run)
    if feature:
        heavy_run.report_step("loading verification evidence", suite="debug")
    started = acquisition_budget.requested
    head = state.head(root)
    tree_before = affected.tree_hash(root, slug)
    records_snapshot: dict[str, str | None] = {}
    runs, warning = _load_records(_records_path(root, slug), snapshot=records_snapshot)
    readers: dict[str, list[str]] = {}
    if feature:
        readers = _group_test_modules(root, ids)
        if run.get("stage") == "resolve":
            _resolve_feature_permission(ws, run, runs, readers)
        cases: dict[str, list[str]] = {}
        heavy_run.report_step("selecting tests and readers", suite="debug")
        with config.selection_inputs():
            source_index: list[reach.SourceIndex] = []
            decision = _select_cases_of_feature(root, slug, tree_before, source_index)
            if decision is not None and _should_include_qualified_readers(ws, run):
                decision = _with_qualified_readers(
                    root, decision, workspace_prefix=ws.prefix,
                    source_facts=_cached_source_facts(root, source_index),
                )
            if decision is not None and source_index:
                decision = replace(decision, indexed=(tree_before, source_index[0]))
    else:
        cases = _group_named_cases(root, ids, slug)
        decision = (
            _select_named_cases(cases, head)
            if cases
            else _select_cases_of_change(root, slug, tree_before)
        )
    if decision is None:
        return None
    forced = rerun and not feature
    retain_from = "none" if forced else "debug"
    current_policy = _policy_fingerprint(root)
    review_reuse_eligible = (
        feature
        and not rerun
        and not environment
        and run.get("stage") in FEATURE_TEST_STAGES
    )
    if (
        review_reuse_eligible
        and not readers
        and all(path.startswith(ws.prefix + "/") for path in decision.changed)
        and reach.missing_map_unit_modules(root)
    ):
        # A missing reach map expands even an empty selection to the whole
        # unit suite. The feature tree omits its own workspace, so files the
        # base already held there can still appear as deletions in the diff.
        events.warn(
            "tests-before-review",
            f"no change since {decision.baseline} outside inert paths and the feature workspace",
            f"Name additional checks with ./adlc verify {slug} --debug <node-id>.",
        )
        return None
    carried: dict[str, Check] = {}
    requests: dict[str, _CheckSelectionContext] = {}
    if not environment and not cases and not keyword and not marker:
        try:
            requests = _requests_since_full_pass(
                root, runs, tree_before, decision, slug, rerun=rerun
            )
            carried = {} if rerun else _covered_checks(
                root,
                runs,
                tree_before,
                decision,
                slug=slug,
                scopes=("final",),
                include_deferred=False,
                requests=requests,
            )
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            subprocess.SubprocessError,
        ):
            carried, requests = {}, {}
    if review_reuse_eligible:
        match = _reusable_feature_run(
            root,
            slug,
            runs,
            tree_before,
            decision,
            readers,
            keyword,
            marker,
            covered_checks=carried,
        )
        if match is not None:
            report = _report_from_record(
                match, relevant_dirty(root, slug), state.now(), slug=slug, root=root
            )
            report.reused_from = int(match.get("reused_from") or match["seq"])
            report.head = head
            report.record_warning = warning
            report.result = match["result"]
            report.stage = str(run.get("stage"))
            report.phase = phase
            report.stage_run = run.get("seq")
            report.keyword, report.marker = keyword, marker
            report.feature_reader_modules = list(match["feature_reader_modules"])
            report.required_selection_complete = True
            report.policy = current_policy
            for check in report.checks:
                carried_check = carried.get(check.name)
                if (
                    carried_check is not None
                    and not check.generated
                    and check.command == carried_check.command
                ):
                    check.origin_run = carried_check.origin_run
            _record(ws, report)
            return report
    reproducers = _names_cases_only(cases)
    required_only = (
        run.get("stage") in REQUIRED_SELECTION_STAGES
        and not cases
        and not keyword
        and not marker
    )
    partial = decision.selector == PARTIAL_SELECTOR
    delivery_shape = feature or (required_only and not partial)
    owned_waits = _OwnedWaits(ws)

    def finished(
        suites: dict[str, Any],
        result: str,
        checks: list[Check],
        waited: heavy_run.Waited | None,
    ) -> Report:
        if heavy_run.stopping():
            result = "incomplete"
        tree_after = affected.tree_hash(root, slug)
        if carried:
            if tree_after != tree_before:
                if result == "passed":
                    result = "incomplete"
            elif result in ("passed", "failed"):
                checks = _merge_carried_checks(
                    checks,
                    carried.values(),
                    preserve_executed=True,
                )
        report = Report(
            checks=checks,
            slug=slug,
            head=head,
            started=started,
            finished=state.now(),
            dirty=relevant_dirty(root, slug),
            tree_before=tree_before,
            tree_after=tree_after,
            selection_base=decision.baseline,
            selection_baseline=decision.baseline,
            selector=decision.selector,
            test_group=decision.test_group,
            selected_modules={
                suite: list(value["modules"]) for suite, value in suites.items()
            },
            record_warning=warning,
            machine=machine(),
            waited_seconds=waited.seconds if waited else None,
            admission=waited.evidence() if waited else None,
            scope="debug",
            selector_detail=decision.reason if partial else "",
            suites=suites,
            result=result,
            stage=str(run.get("stage")),
            phase=phase,
            stage_run=run.get("seq"),
            keyword=keyword,
            marker=marker,
            rerun=forced,
            environment=environment,
            feature_reader_modules=(
                sorted(module for modules in readers.values() for module in modules)
                if feature
                else None
            ),
            required_selection_complete=(
                False if partial else required_selection_complete(suites, root=root)
                if delivery_shape
                else None
            ),
            policy=current_policy,
            root=root,
        )
        if feature and report.stage in FEATURE_TEST_STAGES and result == "incomplete":
            # The critic reads the saved evidence without the Lead's repeat command.
            for scope in suites.values():
                if "execution_diagnostic" in scope:
                    reason = _unsuccessful_reason(report)
                    scope["execution_diagnostic"] += (
                        f" ADLC did not recommend a repeat because {reason}."
                        if reason
                        else " The Lead can repeat this interrupted run."
                    )
        _record(ws, report)
        report.proof_lines = proof_lines(
            root, slug, runs, report.suites, report.tree_after,
            review=report.stage in FEATURE_TEST_STAGES and feature,
        )
        return report

    def _check_evidence_holds(current: list[dict[str, Any]]) -> bool:
        if (
            _requests_since_full_pass(root, current, tree_before, decision, slug, rerun=rerun)
            != requests
        ):
            return False
        if rerun:
            return True
        updated = _covered_checks(
            root,
            current,
            tree_before,
            decision,
            slug=slug,
            scopes=("final",),
            include_deferred=False,
            requests=requests,
        )
        return updated.keys() == carried.keys() and all(
            updated[name].origin_run == check.origin_run
            for name, check in carried.items()
        )

    checks_valid = _check_evidence_holds if carried or requests else None

    def execute_debug() -> Report | None:
        # A derived or `--feature` run starts the frontend selection of its own
        # change set; a run of named cases or a narrowed run starts none, because
        # `-k` and `-m` are pytest expressions. A delivery-shaped run starts it
        # inside the delivery check, after the required cases.
        selected_final_checks = (
            _selected_final_checks(root, decision, "reach", deferred=False)
            if not cases and not keyword and not marker
            else []
        )
        frontend_tests = bool(selected_final_checks)
        suites = resolve_suite_scopes(root, decision, "reach")
        extra_readers = (
            _active_qualified_readers(root, decision, tree=tree_before) if delivery_shape else {}
        )
        for suite in SUITES:
            extra = [*readers.get(suite, ()), *extra_readers.get(suite, ())]
            if extra:
                suites[suite]["modules"] = list(
                    dict.fromkeys([*suites[suite]["modules"], *extra])
                )
        result, checks, waited = "incomplete", [], None
        reusable_preparation: list[tuple[PreparedCases, Callable[[], bool]]] = []
        try:
            if not reproducers and not frontend_tests and not forced:
                proof = _prove_retained(
                    ws,
                    decision,
                    runs,
                    records_snapshot,
                    cases=cases,
                    keyword=keyword,
                    marker=marker,
                    feature=delivery_shape,
                    readers=readers,
                    progress=suites,
                    records_valid=checks_valid,
                    prepared_out=reusable_preparation,
                )
                if proof is not None:
                    return finished(*proof, None)
            with (
                _recorded_run(slug),
                (
                    heavy_run.owned_processes()
                    if reproducers
                    else _prepared_lock(
                        root,
                        slug,
                        "./adlc verify --debug",
                        decision,
                        runs,
                        "reach",
                        budget=acquisition_budget,
                        on_wait=owned_waits.queue,
                        retain_from=retain_from,
                        cases=cases,
                        keyword=keyword,
                        marker=marker,
                        delivery_shape=delivery_shape,
                        readers=readers,
                        expected_tree=tree_before if carried or requests else None,
                        records_snapshot=records_snapshot,
                        records_valid=checks_valid,
                        prepared_state=(
                            reusable_preparation[0] if reusable_preparation else None
                        ),
                    )
                ) as acquired,
            ):
                waited, prepared = acquired if acquired is not None else (None, None)
                owned_waits.open()
                suites, result, checks = run_selected_cases(
                    root,
                    slug,
                    decision,
                    runs,
                    "reach",
                    retain_from=retain_from,
                    cases=cases,
                    keyword=keyword,
                    marker=marker,
                    continue_after_failure=not reproducers,
                    delivery_shape=delivery_shape,
                    readers=readers,
                    frontend_tests=frontend_tests and delivery_shape,
                    prepared=prepared,
                    environment=environment,
                )
                if frontend_tests and not delivery_shape:
                    debug_context = _build_check_selection_context(
                        decision,
                        selection_mode="reach",
                        purpose="before-delivery",
                        selection_base=decision.baseline,
                        tree=prepared.tree if prepared is not None else tree_before,
                        root=root,
                        slug=slug,
                    )
                    command_checks = _run_command_checks(
                        root,
                        selected_final_checks,
                        prerequisite_results=prepared.prerequisite_results if prepared else None,
                        selection_context=debug_context,
                    )
                    checks.extend(command_checks)
                    if any(not check.passed for check in command_checks):
                        result = "failed"
        except KeyboardInterrupt as error:
            if not heavy_run.stopping():
                raise
            if isinstance(error, heavy_run.AcquisitionStopped):
                waited = error.waited
            for scope in suites.values():
                if scope["modules"]:
                    scope["execution"] = "incomplete"
                    scope["pending"] = [
                        node for node in scope["ids"] if node not in scope["cases"]
                    ]
            checks = [
                Check(
                    "tests",
                    _TESTS_COMMAND,
                    returncode=None,
                    stopped="a termination signal stopped the run before execution",
                    generated=True,
                )
            ]
        except _NotReady as error:
            result, checks = "incomplete", [error.check]
        except StalePreparation:
            return None
        except heavy_run.AcquisitionExpired as error:
            waited = error.waited
            scopes = resolve_suite_scopes(root, decision, "reach")
            extra_readers = (
                _active_qualified_readers(root, decision) if delivery_shape else {}
            )
            for suite in SUITES:
                extra = [*readers.get(suite, ()), *extra_readers.get(suite, ())]
                if extra:
                    scopes[suite]["modules"] = list(
                        dict.fromkeys([*scopes[suite]["modules"], *extra])
                    )
            suites, result, checks = _expired_selection(scopes, error)
        finally:
            owned_waits.close()
        return finished(suites, result, checks, waited)

    token = _carried_checks.set(carried)
    requests_token = _full_pass_requests.set(requests)
    try:
        with heavy_run.owned_processes():
            outcome = execute_debug()
    finally:
        _full_pass_requests.reset(requests_token)
        _carried_checks.reset(token)
    if outcome is None:
        return run_debug_cases(
            ws,
            ids,
            keyword,
            marker,
            feature=feature,
            rerun=rerun,
            environment=environment,
            acquisition_budget=acquisition_budget,
        )
    return outcome


def _find_reusable_feature_run(
    runs: list[dict[str, Any]],
    tree: str,
    base: str,
    readers: dict[str, list[str]],
    keyword: str | None,
    marker: str | None,
    *,
    root: Path,
    policy: str,
) -> dict[str, Any] | None:
    """The latest `--feature` run of this exact request, when it passed with
    its whole required selection complete; else `None`.

    The request is the tree, the merge base, the reader modules, the active
    policy, and the keyword and marker filters: a narrower or wider filter
    selects other cases. The latest such run decides, so a later failure of the
    same request is never hidden by an older pass.
    """
    if tree == "unknown" or base in ("", "unresolved", "unknown"):
        return None
    wanted = sorted(module for modules in readers.values() for module in modules)
    for run in reversed(runs):
        if (
            run.get("scope") == "debug"
            and not run.get("environment")
            and run.get("feature_reader_modules") == wanted
            and (run.get("keyword") or None) == (keyword or None)
            and (run.get("marker") or None) == (marker or None)
            and run.get("selection_base") == base
            and run.get("tree_before") == run.get("tree_after") == tree
        ):
            # An entry of the earlier format passed with selected cases
            # omitted at a time limit: it is not complete, so it tests again.
            return (
                run
                if run.get("result") == "passed"
                and run.get("required_selection_complete") is True
                and run.get("policy") == policy
                and has_complete_suite_results(run.get("suites") or {}, root=root)
                and not _superseded_by_failure(runs, run, root=root)
                else None
            )
    return None


def _reusable_feature_run(
    root: Path,
    slug: str,
    runs: list[dict[str, Any]],
    tree: str,
    decision: affected.Decision,
    readers: dict[str, list[str]],
    keyword: str | None,
    marker: str | None,
    *,
    covered_checks: Mapping[str, Check],
) -> dict[str, Any] | None:
    """The earlier passed run of this request, only when active policy,
    configured final command checks, and ordinary case retention all hold.

    `decide_cases` applies the later-failure and unfinished-run rules and the
    comparison of the original execution profile with the current one. The
    current profile comes from the configuration probe, which starts no case
    (`_configuration_probe`), so a changed `.venv`, plugin, or pytest setting
    leaves a case pending and the request tests again.
    """
    policy_digest = _policy_fingerprint(root)
    if policy_digest is None:
        return None
    previous = _find_reusable_feature_run(
        runs,
        tree,
        decision.baseline,
        readers,
        keyword,
        marker,
        root=root,
        policy=policy_digest,
    )
    if previous is None:
        return None
    safe_audits = _safe_input_audits(root, decision)
    if not keyword and not marker:
        if not _audits_hold(previous, root, decision=decision):
            return None
        fixed_additions = affected.delivery_additions(decision.changed, root=root)
        prev_suites = previous.get("suites") or {}
        for suite, fixed_modules in fixed_additions.items():
            if not _suite_enabled(root, suite):
                continue
            suite_entry = prev_suites.get(suite, {})
            for module in fixed_modules:
                if affected.is_slow_case(root, module):
                    continue
                if module not in (
                    suite_entry.get("required_subjects") or ()
                ) or not any(
                    _is_case_of(node, module)
                    for node in (suite_entry.get("required_ids") or ())
                ):
                    return None
    else:
        required_safe_audits = (
            tuple(
                node
                for node in safe_audits
                if _suite_enabled(root, _module_suite(node.split("::", 1)[0], root))
            )
            if safe_audits
            else ()
        )
        if required_safe_audits and not _audit_cases_present(
            previous["suites"], required_safe_audits, root
        ):
            return None
    missing_map_units = (
        ()
        if safe_audits is not None or not _suite_uses_reach(root, "unit")
        else reach.missing_map_unit_modules(root)
    )
    if missing_map_units:
        unit_subjects = (
            (previous.get("suites") or {}).get("unit", {}).get("required_subjects")
            or []
        )
        if any(module not in unit_subjects for module in missing_map_units):
            return None
    if not _qualified_readers_covered(
        previous.get("suites") or {}, decision, root
    ):
        return None
    if not keyword and not marker:
        selected_checks = _selected_final_checks(
            root, decision, "reach", deferred=False
        )
        if selected_checks:
            previous_checks = {
                (c["name"], str(c.get("command", ""))): _check_from_dict(c)
                for c in _configured_check_entries(previous)
                if isinstance(c.get("name"), str)
            }
            for cfg_check in selected_checks:
                carried_check = covered_checks.get(cfg_check.name)
                prev_check = previous_checks.get(
                    (cfg_check.name, " ".join(cfg_check.command))
                )
                if carried_check is None or prev_check is None:
                    return None
                prev_origin = (
                    prev_check.origin_run
                    if prev_check.origin_run is not None
                    else int(previous["seq"])
                )
                if (
                    not prev_check.passed
                    or prev_check.skipped is not None
                    or prev_origin != carried_check.origin_run
                ):
                    return None
    collected: dict[str, SuiteCases] = {}
    for suite, value in previous["suites"].items():
        nodes = tuple(value.get("cases", {}))
        modules = sorted({node.split("::", 1)[0] for node in nodes})
        if not nodes:
            continue
        _, profile = _configuration_probe(
            root,
            slug,
            {
                "suite": suite,
                "modules": modules,
                "cases": None,
                "keyword": keyword,
                "marker": marker,
                "ids": None,
                "collect": True,
            },
        )
        if profile is None:
            return None
        collected[suite] = SuiteCases(nodes, True, dict.fromkeys(modules, profile))
    change = CaseChange(tree, "debug", decision, GitChangeFacts(root))
    pending = decide_cases(collected, runs, change).pending
    return None if any(pending.values()) else previous


def _prove_retained(
    ws: Workspace,
    decision: affected.Decision,
    runs: list[dict[str, Any]],
    records_snapshot: dict[str, str | None],
    *,
    cases: dict[str, list[str]],
    keyword: str | None,
    marker: str | None,
    feature: bool,
    readers: dict[str, list[str]],
    progress: dict[str, Any],
    records_valid: Callable[[list[dict[str, Any]]], bool] | None = None,
    prepared_out: list[tuple[PreparedCases, Callable[[], bool]]],
) -> tuple[dict[str, Any], str, list[Check]] | None:
    """Collect a queued debug selection outside the lock, and return its result
    only when it has no case to execute.

    `ExecutionRequired` stops the pass before any execution starts. Any other
    result, or a record or tree that changed during the pass, returns `None`:
    the caller queues with the prepared state still intact (rechecking
    `unchanged()` after admission) and decides as before. A pass that proves
    nothing records nothing.
    """
    root, slug = ws.root, ws.slug
    prepared, unchanged = _prepare_unchanged(
        root,
        slug,
        decision,
        runs,
        "reach",
        cases=cases,
        readers=readers,
        keyword=keyword,
        marker=marker,
        retain_from="debug",
        delivery_shape=feature,
        records_snapshot=records_snapshot,
        records_valid=records_valid,
    )
    if not prepared.retention_profiles and any(
        scope["modules"] for scope in prepared.scopes.values()
    ):
        prepared_out[:] = [(prepared, unchanged)]
        return None
    proof = _copy_prepared_for_proof(prepared)
    progress.update(proof.scopes)
    owned_waits = _OwnedWaits(ws)
    try:
        with _recorded_run(slug), heavy_run.owned_processes():
            owned_waits.open()
            try:
                suites, result, checks = run_selected_cases(
                    root,
                    slug,
                    decision,
                    runs,
                    "reach",
                    retain_from="debug",
                    cases=cases,
                    keyword=keyword,
                    marker=marker,
                    continue_after_failure=True,
                    delivery_shape=feature,
                    readers=readers,
                    prepared=proof,
                    execute=False,
                )
            finally:
                owned_waits.close()
    except ExecutionRequired:
        prepared_out[:] = [(prepared, unchanged)]
        return None
    if heavy_run.stopping():
        return suites, "incomplete", checks
    if (
        result != "passed"
        or any(
            scope["collection"] != "complete"
            or scope["execution"] != "complete"
            or scope["pending"]
            for scope in suites.values()
        )
    ):
        prepared_out[:] = [(prepared, unchanged)]
        return None
    if not unchanged():
        return None
    return suites, result, checks


def _attributed_phase(execution: list[Any], run: dict[str, Any]) -> str | None:
    """The phase that a debug or base entry of the open stage `run` records.

    An open phase row wins. Otherwise, inside an implement run, it is the
    phase that this run closed last: an implement phase runs its derived
    debug run after `phase end`, so an entry that recorded only an open phase
    recorded none. A phase row belongs to `run` when its `seq` is greater than
    the run row's; instants resolve to whole seconds and cannot separate two
    runs, so a phase that an earlier run closed is attributed to nothing.
    """
    rows = [
        row for row in execution if isinstance(row, dict) and row.get("kind") == "phase"
    ]
    opened = next((row for row in rows if row.get("ended") is None), None)
    if opened is not None:
        return opened.get("phase")
    run_seq = run.get("seq")
    if run.get("stage") != "implement" or type(run_seq) is not int:
        return None
    closed = [
        row for row in rows if type(row.get("seq")) is int and row["seq"] > run_seq
    ]
    return max(closed, key=lambda row: row["seq"]).get("phase") if closed else None


def _base_case_selection(ws: Workspace, ids: list[str]) -> dict[str, list[str]]:
    """Expand file arguments only from the latest debug run of this tree.

    The record is editable, so its nested evidence and every selected node
    must pass validation before a base checkout or test process can start.
    Explicit nodes need no preceding debug run.
    """
    root, slug = ws.root, ws.slug
    modules = [named for named in ids if "::" not in named]
    for named in modules:
        path = (root / named).resolve()
        if (
            Path(named).is_absolute()
            or not named.endswith(".py")
            or not path.is_relative_to(root.resolve())
            or not path.is_file()
        ):
            raise StateError(
                f"a base run proves named failed cases, and {named} names no case",
                f"run `./adlc verify {slug} --debug --base <node-id> ...` with each "
                "failed case as `<repository-relative module>.py::<name>`, or an "
                "existing ordinary-tier `.py` file with current debug failures",
            )
    selected = _group_named_cases(root, ids, slug)
    if not modules:
        return selected
    runs, warning = _load_records(_records_path(root, slug))
    latest = next(
        (entry for entry in reversed(runs) if entry.get("scope") == "debug"), {}
    )
    suites = latest.get("suites")
    tree = affected.tree_hash(root, slug)
    if (
        warning
        or not tree
        or tree == "unknown"
        or latest.get("tree_before") != tree
        or latest.get("tree_after") != tree
        or not isinstance(suites, dict)
        or not suites
        or any(
            not isinstance(evidence, dict)
            or not any(key in evidence for key in ("cases", "failures"))
            or any(
                not isinstance(evidence.get(key, {}), dict)
                or any(
                    not isinstance(node, str) or not isinstance(case, dict)
                    for node, case in evidence.get(key, {}).items()
                )
                for key in ("cases", "failures")
            )
            for evidence in suites.values()
        )
    ):
        raise StateError(
            "base module selection needs readable failures from the latest debug run on the current tree",
            "run the failing selection with --debug, or name its failed node IDs explicitly",
        )
    failures = [node for _, node, _ in failed_cases(suites)]
    expanded: list[str] = []
    for names in selected.values():
        for named in names:
            nodes = (
                [named]
                if "::" in named
                else [node for node in failures if node.split("::", 1)[0] == named]
            )
            if not nodes or any(
                not is_valid_node_id(node) or not node.partition("::")[2]
                for node in nodes
            ):
                raise StateError(
                    f"{named} has no valid failed cases in the latest current-tree debug run",
                    "name the failed node IDs explicitly or record current debug failures for this module",
                )
            expanded.extend(nodes)
    return _group_named_cases(root, expanded, slug)


def run_base_cases(ws: Workspace, ids: list[str]) -> Report:
    """Run named cases at the feature's base and record them as one
    `scope: base` entry, the proof that a failure existed before the feature.

    Later stages cite this run by number while the proof remains valid.

    The base is the merge base of `HEAD` with the default branch, the same
    base as the `--feature` selection, because a merge of the default branch
    moves the code the feature is compared with. The cases run in a detached
    copy of that commit in a temporary directory, with the feature checkout's
    `.venv`; the copy holds no local `.env` files, and it is removed after the
    run, also after a failed or interrupted one. Like a named debug run, the
    cases run serially and take no heavy-run lock.

    A failed case is the outcome the run exists to record, so only a run that
    did not complete every named case is unsuccessful. The entry retains no
    earlier outcome, and no debug retention and no reader of final evidence
    reads it: a failure at the base is evidence about the base only.
    """
    root, slug = ws.root, ws.slug
    owned_waits = _OwnedWaits(ws)
    run = lifecycle.open_run(ws.state)
    if run is None:
        raise StateError(
            f"no stage run is open for {slug}: a base run records the stage and "
            "phase of an open run and its test wait",
            "outside a stage run, run the case in a checkout of the base commit",
        )
    if not ids:
        raise StateError(
            "a base run proves named failures and derives no selection",
            f"run `./adlc verify {slug} --debug --base <node-id> ...` with the "
            "failed cases",
        )
    cases = _base_case_selection(ws, ids)
    phase = _attributed_phase(ws.state.get("execution") or [], run)
    try:
        base = affected.selection_base(root, feature=slug)
    except ValueError as error:
        raise StateError(
            f"the feature has no base: {error}",
            "fetch the default branch, then run the same command again",
        ) from None
    absent = [
        module
        for named in cases.values()
        for module in dict.fromkeys(node.split("::", 1)[0] for node in named)
        if subprocess.run(
            ["git", "cat-file", "-e", f"{base}:{module}"],
            cwd=root,
            capture_output=True,
            check=False,
        ).returncode
    ]
    if absent:
        raise StateError(
            f"{', '.join(absent)} does not exist at the base {base[:12]}, so no "
            "failure in it can be pre-existing; nothing is recorded",
            "repair the failure on the feature branch",
        )
    started = state.now()
    runs, warning = _load_records(_records_path(root, slug))
    temporary = Path(tempfile.mkdtemp(prefix="adlc-base-")).resolve()
    checkout = temporary / "checkout"
    try:
        added = subprocess.run(
            ["git", "worktree", "add", "--quiet", "--detach", str(checkout), base],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if added.returncode:
            raise StateError(
                f"git could not check out the base {base[:12]}: {added.stderr.strip()}",
                "repair the named git problem, then run the same command again",
            )
        tree_before = affected.tree_hash(checkout, slug)
        decision = _select_named_cases(cases, base)
        try:
            with (
                _environment(
                    **{
                        RECORDED_RUN_VARIABLE: slug,
                        # The copy has no `.venv`; the Makefile reads this one.
                        "VENV_BIN": str(root / ".venv/bin"),
                    }
                ),
                heavy_run.owned_processes(),
            ):
                owned_waits.open()
                suites, result, checks = run_selected_cases(
                    checkout,
                    slug,
                    decision,
                    [],
                    "reach",
                    retain_from="base",
                    cases=cases,
                )
        finally:
            owned_waits.close()
        tree_after = affected.tree_hash(checkout, slug)
    finally:
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(checkout)],
            cwd=root,
            capture_output=True,
            check=False,
        )
        shutil.rmtree(temporary, ignore_errors=True)
    report = Report(
        checks=checks,
        slug=slug,
        head=base,
        started=started,
        finished=state.now(),
        dirty=[],
        tree_before=tree_before,
        tree_after=tree_after,
        selection_base=base,
        selection_baseline=base,
        selector=decision.selector,
        test_group=decision.test_group,
        selected_modules={
            suite: list(value["modules"]) for suite, value in suites.items()
        },
        record_warning=warning,
        machine=machine(),
        scope="base",
        suites=suites,
        result=result,
        stage=str(run.get("stage")),
        phase=phase,
        stage_run=run.get("seq"),
        root=root,
    )
    _record(ws, report)
    return report


@dataclass(frozen=True)
class BaseProof:
    """The latest base run that recorded one case as completed (`base_proof`)."""

    seq: int
    commit: str
    case: dict[str, Any]
    valid: bool
    reason: str = ""


@dataclass(frozen=True)
class BaseInputScope:
    """Historical reader bounds shared by cases of one proof-to-base span."""

    paths: tuple[str, ...] = ()
    modules: frozenset[str] = frozenset()
    source_audits: frozenset[str] = frozenset()
    problem: str = ""


BaseInputScopes = dict[tuple[str, str, str], BaseInputScope]


@dataclass(frozen=True)
class ProofVerdict:
    """How a current failure compares with its base proof (`proof_verdict`)."""

    #: `matches`, `differs`, `passed-at-base`, `indeterminate`, `no-proof`,
    #: or `stale`.
    kind: str
    #: For `indeterminate`: `base` or `current`, the side whose failure report
    #: is missing, so the next command is the run that records it.
    side: str | None = None


#: One failed test phase: its name, the first line of its failure message, and
#: each recorded location as `(label, file, line)`.
PhaseFailure = tuple[str, str, tuple[tuple[str, str, int], ...]]

#: `moved(commit, file, line)`: the line of the tested tree that holds line
#: `line` of `file` at `commit`, or `None` when the change edited or removed
#: that line (`tested_lines`).
LineMap = Callable[[str, str, int], int | None]

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,(\d+))? @@", re.MULTILINE)
_BARE_EXCEPTION = re.compile(r"[\w.]+:?")
#: A pytest temporary directory, with the base path and the xdist worker
#: directory around its counter: `/tmp/pytest-of-user/pytest-1050/popen-gw2`.
_PYTEST_TMP = re.compile(
    r"(?:\S*/pytest-of-[^/\s]+/)?pytest-\d+(?:/popen-gw\d+)?|popen-gw\d+"
)
#: The counter that pytest appends to a truncated test name to keep the
#: per-test directory unique: `<pytest-tmp>/test_long_name_refu5/`.
_PYTEST_TMP_COUNTER = re.compile(r"(<pytest-tmp>/[^/\s]*?)\d+(?=/)")
#: A request id that an application generates for each request: `req_` and 12
#: random bytes in hex. An error body in an assertion message holds it, so two
#: runs of one failure show two ids.
_REQUEST_ID = re.compile(r"\breq_[0-9a-f]{24}\b")
#: The commit hash that `git commit` prints after the branch name, as in
#: `[demo 7f9f158] scope(demo): done`. A test that commits in a repository
#: shows a new hash in each run.
_COMMIT_HASH = re.compile(r"(\[[^\]\s]+ )[0-9a-f]{7,40}\]")
#: The name of the patch file that pre-commit writes when it stashes changes,
#: `patch<seconds>-<pid>`, as in `<cache>/pre-commit/patch1794539960-11070`.
_PRE_COMMIT_PATCH = re.compile(r"\bpatch\d+-\d+\b")
#: The dot padding that pre-commit prints between a hook name and its status
#: (`hook id....Skipped`). Pytest cuts a long assertion message to a fixed
#: length with `...`, so a patch name with one digit fewer leaves one more
#: padding dot visible (`3 de...Skipped` and `3 de....Skipped`). Only dots
#: before a status word are padding: dots in a compared value are not.
_HOOK_PADDING = re.compile(r"\.{3,}(?=(?:Passed|Failed|Skipped)\b)")


_PHASE_ORDER: Mapping[str, int] = MappingProxyType(
    {"setup": 0, "call": 1, "teardown": 2}
)


def _normalized_failure_line(failure: Mapping[str, Any]) -> str | None:
    """First normalized line of a recorded phase failure, or `None` when empty."""
    lines = str(failure.get("message") or "").splitlines()
    first = lines[0].strip() if lines else ""
    if not first:
        return None
    # A bare exception name, as `AssertionError:` before pytest's
    # `assert 2 == 0` when the assertion message is empty, identifies no
    # failure, so the next line is compared with it.
    if _BARE_EXCEPTION.fullmatch(first) and len(lines) > 1:
        first = f"{first} {lines[1].strip()}"
    first = _PYTEST_TMP_COUNTER.sub(r"\1", _PYTEST_TMP.sub("<pytest-tmp>", first))
    first = _REQUEST_ID.sub("<request-id>", first)
    first = _COMMIT_HASH.sub(r"\1<commit>]", first)
    first = _PRE_COMMIT_PATCH.sub("<patch>", first)
    return _HOOK_PADDING.sub("...", first)


def _shared_failure_groups(
    cases: Mapping[str, Mapping[str, Any]],
    nodes: Sequence[str],
    *,
    threshold: int = SHARED_FAILURE_THRESHOLD,
) -> list[dict[str, Any]]:
    """Failed phase groups shared by at least `threshold` cases, ignoring per-test locations."""
    grouped: dict[tuple[str, str, str], list[str]] = {}
    for node in nodes:
        case = cases.get(node)
        if not isinstance(case, Mapping) or case.get("outcome") not in (
            "failed",
            "error",
        ):
            continue
        phases = case.get("phases")
        if not isinstance(phases, Mapping):
            continue
        for phase in ("setup", "call", "teardown"):
            report = phases.get(phase)
            if (
                not isinstance(report, Mapping)
                or report.get("outcome") != "failed"
                or report.get("xfail")
            ):
                continue
            failure = report.get("failure")
            if not isinstance(failure, Mapping):
                continue
            first = _normalized_failure_line(failure)
            if not first:
                continue
            exc_type = str(failure.get("exception_type") or "")
            grouped.setdefault((phase, exc_type, first), []).append(node)
    shared = [
        {
            "phase": phase,
            "exception_type": exc_type,
            "first_line": first,
            "count": len(members),
            "sample": members[0],
            "nodes": members,
        }
        for (phase, exc_type, first), members in grouped.items()
        if len(members) >= threshold
    ]
    shared.sort(
        key=lambda item: (
            -item["count"],
            _PHASE_ORDER[item["phase"]],
            item["exception_type"],
            item["first_line"],
        )
    )
    return shared


def failure_signature(case: dict[str, Any]) -> tuple[PhaseFailure, ...] | None:
    """What identifies the failure of one case: each test phase that failed
    and was not an expected failure, in setup, call, teardown order, with the
    first line of its failure message (and the next line when the first only
    names the exception, with a pytest temporary directory and xdist worker
    name replaced by a placeholder, the counter of the next directory name
    removed, and a generated request id, a commit hash printed by `git
    commit`, and a pre-commit patch file name replaced by a placeholder, and the dot padding before a pre-commit hook status
    shortened to three) and every recorded location.

    Every failed phase counts, because a change that adds a teardown error to
    an unchanged call failure adds a failure of its own. The location lines
    separate two assertions in one file whose messages are equal. The whole
    message is not compared: its later lines can hold a checkout path or a
    pytest temporary-directory counter, which separate two runs of one
    failure. `None` when the case did not fail or error, or when a failed
    phase recorded no failure report or an empty message, so the failure
    cannot be compared.
    """
    if case.get("outcome") not in ("failed", "error"):
        return None
    failures: list[PhaseFailure] = []
    for phase in ("setup", "call", "teardown"):
        report = (case.get("phases") or {}).get(phase) or {}
        if report.get("outcome") != "failed" or report.get("xfail"):
            continue
        failure = report.get("failure") or {}
        first = _normalized_failure_line(failure)
        if not first:
            return None
        locations = tuple(
            (str(location["label"]), str(location["file"]), int(location["line"]))
            for location in failure.get("locations") or []
        )
        failures.append((phase, first, locations))
    return tuple(failures) or None


def tested_lines(root: Path, tree: str) -> LineMap:
    """Map a line of a file at a base commit to the same line in the tested
    `tree`, through the zero-context diff between them.

    A failure records the line numbers of the tree it ran on, so an edit
    above an unchanged failure moves its lines away from the base report. A
    line inside a changed or removed range maps to `None`, and so does every
    line when git cannot read the diff, for example of an `unknown` tree: the
    failure then does not match.
    """

    def moved(commit: str, file: str, line: int) -> int | None:
        result = subprocess.run(
            ["git", "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv"]
            + ["--no-color", "-U0", commit, tree, "--", file],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return None
        offset = 0
        for first, old_count, new_count in _HUNK.findall(result.stdout):
            # An omitted count in a hunk header is 1.
            start, removed = int(first), int(old_count or 1)
            added = int(new_count or 1)
            if removed and start <= line < start + removed:
                return None
            # A pure insertion (`-start,0`) follows line `start`.
            if (start + removed <= line) if removed else (start < line):
                offset += added - removed
        return line + offset

    return moved


def base_proof(
    runs: list[dict[str, Any]],
    suite: str,
    node: str,
    base: str | None,
    *,
    root: Path,
    input_scopes: BaseInputScopes | None = None,
) -> BaseProof | None:
    """Select the newest completed base result before assessing its inputs."""
    for run in reversed(runs):
        if run.get("scope") != "base":
            continue
        suites = run.get("suites") if isinstance(run.get("suites"), dict) else {}
        case = ((suites.get(suite) or {}).get("cases") or {}).get(node)
        if isinstance(case, dict):
            commit = str(run.get("commit") or "")
            reason = ""
            if base is None:
                reason = "the current base cannot be resolved"
            elif commit != base:
                reason = _base_input_problem(
                    root, suite, node, commit, base, input_scopes
                )
            return BaseProof(int(run["seq"]), commit, case, not reason, reason)
    return None


def _base_input_problem(
    root: Path,
    suite: str,
    node: str,
    commit: str,
    base: str,
    input_scopes: BaseInputScopes | None = None,
) -> str:
    """Apply the span's shared bounds and each case's audit and body checks."""
    scopes = input_scopes if input_scopes is not None else {}
    key = suite, commit, base
    if key not in scopes:
        scopes[key] = _base_input_scope(root, suite, commit, base)
    scope = scopes[key]
    if scope.problem:
        return scope.problem
    if any(_is_case_of(node, named) for named in scope.source_audits):
        return "source-audit inputs changed: " + ", ".join(scope.paths)
    try:
        if node.split("::", 1)[0] in scope.modules and select_changed_test_cases(
            root, [node], scope.paths, commit, end=base
        ):
            return "relevant inputs changed: " + ", ".join(scope.paths)
    except (OSError, ValueError, SyntaxError, UnicodeError) as error:
        return f"the proof's relevant inputs cannot be read: {error}"
    return ""


def _base_input_scope(root: Path, suite: str, commit: str, base: str) -> BaseInputScope:
    """Bound the proof-to-base span using those trees, never feature files."""
    if not all(affected.is_tree(root, tree) for tree in (commit, base)):
        return BaseInputScope(problem="the proof or current-base tree is unavailable")
    try:
        paths = _observable_changes(root, commit, base)
        if not paths:
            return BaseInputScope()
        owners = {
            config.CONFIG_PATH.as_posix(),
            config.TEST_MAP_PATH.as_posix(),
            "packages/adlc/src/adlc/verify.py",
            "packages/adlc/src/adlc/affected.py",
            "packages/adlc/src/adlc/reach.py",
            "packages/adlc/src/adlc/regression.py",
            "src/adlc/verify.py",
            "src/adlc/affected.py",
            "src/adlc/reach.py",
            "src/adlc/regression.py",
        }
        if changed := sorted(owners.intersection(paths)):
            return BaseInputScope(
                problem=f"proof-validity inputs changed: {', '.join(changed)}"
            )
        # No reader bound exists for the ADLC suite, so each path that reaches
        # it can change the proved case, as it ends a retained ADLC outcome.
        if suite == "adlc" and (
            reaching := [p for p in paths if affected.reaches_adlc_suite(p, root=root)]
        ):
            return BaseInputScope(problem=f"ADLC inputs changed: {', '.join(reaching)}")
        modules: set[str] = set()
        source_audits: set[str] = set()
        for tree in (commit, base):
            with _proof_tree(root, tree) as endpoint:
                from adlc import regression

                audits = regression.load(endpoint).source_audits
                source_audits.update(
                    node
                    for node in audits["all"]
                    if _module_suite(node.split("::", 1)[0], endpoint) == suite
                )
                if any(affected.reaches_adlc_suite(p, root=endpoint) for p in paths):
                    source_audits.update(
                        node
                        for node in audits["adlc"]
                        if _module_suite(node.split("::", 1)[0], endpoint) == suite
                    )
                if suite != "adlc":
                    # Application readers skip malformed sources. A partial
                    # index cannot establish an unchanged historical bound.
                    for path in reach._source_modules(endpoint):
                        ast.parse(
                            (endpoint / path).read_text(encoding="utf-8"),
                            filename=path,
                        )
                decision, _ = _bounded_readers_of_paths(endpoint, paths)
                scope = resolve_suite_scopes(
                    endpoint, decision, "reach", respect_config=False
                )[suite]
                if scope["status"] != "bounded":
                    return BaseInputScope(
                        problem=f"{scope['reason']} ({', '.join(paths)})"
                    )
                modules.update(scope["modules"])
        return BaseInputScope(
            tuple(paths), frozenset(modules), frozenset(source_audits)
        )
    except (
        OSError,
        ValueError,
        StateError,
        SyntaxError,
        UnicodeError,
        subprocess.SubprocessError,
        tarfile.TarError,
    ) as error:
        return BaseInputScope(
            problem=f"the proof's relevant inputs cannot be read: {error}"
        )


@contextlib.contextmanager
def _proof_tree(root: Path, tree: str) -> Iterator[Path]:
    """Supply historical files to the existing filesystem reader analysis."""
    with tempfile.TemporaryDirectory(prefix="adlc-proof-inputs-") as directory:
        endpoint = Path(directory)
        files = affected._git(root, "ls-tree", "-rz", "--name-only", tree)
        tm = config.load_test_map(root)
        py_prefixes = tuple(
            dict.fromkeys(
                [
                    *(f"{t.rstrip('/')}/" for t in tm.source_trees if t),
                    *(f"{t.rstrip('/')}/" for t in tm.test_trees if t),
                    *(f"{t.rstrip('/')}/" for t in tm.adlc_code_trees if t and not t.endswith(" ")),
                    "packages/adlc/",
                    "src/adlc/",
                ]
            )
        )
        inputs = [
            path
            for path in files
            if (path.endswith(".py") and path.startswith(py_prefixes))
            or path
            in (
                "conftest.py",
                config.CONFIG_PATH.as_posix(),
                config.TEST_MAP_PATH.as_posix(),
            )
        ]
        if not inputs:
            raise ValueError(f"tree {tree[:12]} has no reader-analysis inputs")
        with tempfile.TemporaryFile() as archive:
            subprocess.run(
                ["git", "archive", "--format=tar", tree, "--", *inputs],
                cwd=root,
                stdout=archive,
                stderr=subprocess.PIPE,
                check=True,
            )
            archive.seek(0)
            with tarfile.open(fileobj=archive) as contents:
                contents.extractall(endpoint, filter="data")
        try:
            recorded = reach.load(root)
        except reach.ReachError:
            recorded = None
        # A feature's later coverage cannot establish historical reader bounds.
        if recorded is not None and reach.map_inputs_unchanged(root, tree):
            target = reach.map_path(endpoint)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(reach.map_path(root), target)
        yield endpoint


def proof_verdict(
    case: dict[str, Any], proof: BaseProof | None, moved: LineMap
) -> ProofVerdict:
    """Compare a current failed or erroring case with its base proof.

    Only a valid proof of a base failure with a failure report can prove a
    pre-existing failure, and only an equal `failure_signature` matches it,
    after `moved` maps each base location line into the tested tree. An added
    or removed failed phase, a different failure in the same test phase or
    at another location, and a failure at a line the change edited are the
    change's own.
    """
    if proof is not None and not proof.valid:
        return ProofVerdict("stale")
    outcome = proof.case.get("outcome") if proof is not None else None
    if proof is None or outcome not in ("failed", "error", "passed"):
        return ProofVerdict("no-proof")
    if outcome == "passed":
        return ProofVerdict("passed-at-base")
    base = failure_signature(proof.case)
    if base is None:
        return ProofVerdict("indeterminate", "base")
    current = failure_signature(case)
    if current is None:
        return ProofVerdict("indeterminate", "current")
    at_tested_lines = tuple(
        (
            phase,
            message,
            tuple(
                (label, file, moved(proof.commit, file, line))
                for label, file, line in locations
            ),
        )
        for phase, message, locations in base
    )
    return ProofVerdict("matches" if current == at_tested_lines else "differs")


def proof_lines(
    root: Path,
    slug: str,
    runs: list[dict[str, Any]],
    suites: dict[str, Any],
    tree: str,
    *,
    review: bool = False,
) -> list[str]:
    """One label for each failed case of a debug run of `tree`: whether a
    valid base proof shows the same failure, with the next command when none
    does."""
    failed = failed_cases(suites)
    if not failed:
        return []
    base, unresolved = _current_base(root, slug)
    moved = tested_lines(root, tree)
    input_scopes: BaseInputScopes = {}
    lines: list[str] = []
    limit = len(failed) if review else MAX_PRINTED_FAILURES
    for suite, node, case in failed[:limit]:
        proof = base_proof(
            runs, suite, node, base, root=root, input_scopes=input_scopes
        )
        verdict = proof_verdict(case, proof, moved)
        lines += _proof_label(slug, suite, node, case, proof, verdict, base, unresolved)
    if len(failed) > limit:
        lines.append(f"{len(failed) - limit} more failed case(s)")
    return lines


def _current_base(root: Path, slug: str) -> tuple[str | None, str]:
    """The feature's current base, or `None` and the reason it cannot be
    resolved, which makes every proof stale."""
    try:
        return affected.selection_base(root, feature=slug), ""
    except ValueError as error:
        return None, str(error)


def _proof_label(
    slug: str,
    suite: str,
    node: str,
    case: dict[str, Any],
    proof: BaseProof | None,
    verdict: ProofVerdict,
    base: str | None,
    unresolved: str,
) -> list[str]:
    """The printed label of one failed case and its verdict, with both
    failure lines when the base run recorded a failure or a pass of it."""
    prove = f"prove it with `./adlc verify {slug} --debug --base {shlex.quote(node)}`"
    cited = f"base run {proof.seq} at {proof.commit[:12]}" if proof else ""
    if verdict.kind == "matches":
        label = f"pre-existing: it failed the same way in {cited}; cite that run"
    elif verdict.kind == "differs":
        label = (
            f"not pre-existing: it fails differently from {cited}, so the "
            "failure is this change's own"
        )
    elif verdict.kind == "passed-at-base":
        label = (
            f"not pre-existing: it passed in {cited}, so the failure is this "
            "change's own"
        )
    elif verdict.kind == "indeterminate" and verdict.side == "base":
        label = f"unproved: {cited} recorded no failure report for it; {prove}"
    elif verdict.kind == "indeterminate":
        label = (
            f"unproved: this run recorded no failure report for it, so it "
            f"cannot be compared with {cited}; run it again"
        )
    elif verdict.kind == "stale":
        moved = (
            (proof.reason if proof else "proof inputs are unavailable")
            if base
            else f"the current base cannot be resolved: {unresolved}"
        )
        label = f"unproved: {cited} is stale, because {moved}; {prove} again"
    else:
        recorded = (
            f"{cited} recorded it {proof.case.get('outcome')}, which proves no failure"
            if proof
            else "no base run recorded it"
        )
        label = f"unproved: {recorded}; {prove}"
    lines = [f"{node} ({suite}): {label}"]
    if proof is not None and verdict.kind in ("matches", "differs", "passed-at-base"):
        at_base = (
            "passed"
            if verdict.kind == "passed-at-base"
            else _signature_words(failure_signature(proof.case))
        )
        lines += [
            f"  base:    {at_base}",
            f"  current: {_signature_words(failure_signature(case))}",
        ]
    return lines


def _signature_words(signature: tuple[PhaseFailure, ...] | None) -> str:
    if signature is None:
        return "no failure report"
    return "; ".join(
        f"{phase}: {message}"
        + (
            " (" + ", ".join(f"{file}:{line}" for _, file, line in locations) + ")"
            if locations
            else ""
        )
        for phase, message, locations in signature
    )


def _base_outcome_words(case: dict[str, Any], seq: int | None) -> str:
    """What one case of a base run proves, for the printed block."""
    outcome = case.get("outcome")
    if outcome in ("failed", "error"):
        if failure_signature(case) is None:
            return (
                f"{outcome} at the base without a failure report, so it proves "
                "no pre-existing failure"
            )
        return f"{outcome} at the base; cite run {seq} as the proof of this failure"
    if outcome == "passed":
        return "passed at the base, so a current failure of it is the feature's own"
    return f"{outcome} at the base, which proves no pre-existing failure"


def _missing_evidence_citations(
    text: str, recorded_ids: Sequence[str] | None = None
) -> list[tuple[str, int]]:
    """Read each evidence finding and its run from the same block."""
    cited = []
    seen = set()
    # A run citation can be inside a subheading of the level-three finding.
    for match, body in documents.selected_blocks(
        text, recorded_ids, end_at=re.compile(r"^#{1,3}[ \t]+")
    ):
        identifier, title = match.groups()
        if identifier in seen:
            continue
        seen.add(identifier)
        if identifier.startswith("F") and "missing test evidence" in title.lower():
            block = "\n".join([title, *body])
            citation = re.search(r"\bVerification run: ([1-9][0-9]*)\b", block)
            cited.append((identifier, int(citation[1]) if citation else 0))
    return cited


def _is_feature_run_of_review(
    original: dict[str, Any] | None, stage: str, started: str, finished: str
) -> bool:
    """A feature-selected debug run of the review's stage, inside its interval."""
    return (
        original is not None
        and original.get("scope") == "debug"
        and original.get("stage") == stage
        and isinstance(original.get("feature_reader_modules"), list)
        and str(started)
        <= str(original.get("started", ""))
        <= str(original.get("finished", ""))
        <= str(finished)
    )


def _matched_base_failures(
    root: Path, runs: list[dict[str, Any]], suites: dict[str, Any],
    base: str | None, moved: LineMap, input_scopes: BaseInputScopes,
) -> dict[tuple[str, str], str]:
    """Map completed failures to their valid base citations for review and resolve."""
    matched = {}
    for suite, node, case in failed_cases(suites):
        if node not in (suites[suite].get("cases") or {}):
            continue
        proof = base_proof(runs, suite, node, base, root=root, input_scopes=input_scopes)
        if proof is not None and proof_verdict(case, proof, moved).kind == "matches":
            matched[suite, node] = (
                f"{node} ({suite}): matches base run {proof.seq} at {proof.commit[:12]}"
            )
    return matched


def review_check_gaps(run: dict[str, Any]) -> list[str]:
    """A pytest base proof cannot explain an interrupted suite or project check."""
    gaps = [
        f"{suite} execution" for suite, evidence in run.get("suites", {}).items()
        if evidence.get("execution") == "incomplete"
    ]
    return gaps + [
        check["name"] for check in run.get("checks", [])
        if check["name"] not in ("tests", "collection")
        and _check_record_failed_or_incomplete(_check_from_dict(check))
    ]


def review_base_proofs(
    ws: Workspace, runs: list[dict[str, Any]], run: dict[str, Any]
) -> list[str]:
    """Cite proofs only for a complete feature review with every failure explained."""
    if (
        run.get("scope") != "debug"
        or run.get("stage") not in FEATURE_TEST_STAGES
        or not isinstance(run.get("feature_reader_modules"), list)
        or run.get("result") != "failed"
        or run.get("required_selection_complete") is not True
        or review_check_gaps(run)
    ):
        return []
    suites = run.get("suites") or {}
    base, _ = _current_base(ws.root, ws.slug)
    moved = tested_lines(ws.root, run.get("tree_after") or "unknown")
    matched = _matched_base_failures(ws.root, runs, suites, base, moved, {})
    return list(matched.values()) if len(matched) == len(failed_cases(suites)) else []


def _link_review_runs(entry: dict[str, Any]) -> list[tuple[str, int]]:
    """A malformed report reference cannot erase the bound test obligation."""
    runs = entry.get("verification_runs", [])
    bound = {r["seq"] for r in runs}
    debug = [r for r in runs if r["scope"] == "debug"]
    required = [r["seq"] for r in debug if r["result"] != "passed"] or [r["seq"] for r in debug]
    cited = []
    for record in entry["finding_records"]:
        missing = "missing test evidence" in record["title"].lower()
        ids = record["evidence_runs"]
        valid = [n for n in ids if n in bound]
        if valid != ids or (missing and not set(required).intersection(valid)):
            events.warn("tests-before-review", f"Check {record['id']}'s verification citation.",
                        f"Check the assigned runs {sorted(bound)} before resolving this finding.")
            record["evidence_runs"] = list(dict.fromkeys([*valid, *required]))
        if missing:
            cited.extend((record["id"], n) for n in required or [0])
    return cited


def missing_evidence_citation_problems(
    ws: Workspace, path: str, stage: str, started: str, finished: str,
    *, imported: dict[str, Any] | None = None,
) -> list[str]:
    """Problems of a review report's `Missing test evidence` citations.

    A finding needs an unexplained failure or a gap in required evidence.
    A project command can exit zero while reporting a failed case.
    """
    if imported is not None:
        _link_review_runs(imported)
        return []
    if stage not in FEATURE_TEST_STAGES or not (ws.root / path).is_file():
        return []
    runs, _ = _load_records(_records_path(ws.root, ws.slug))
    text = (ws.root / path).read_text(encoding="utf-8")
    problems = []
    for finding, seq in _missing_evidence_citations(text):
        original = next((r for r in runs if r.get("seq") == seq), None)
        if not _is_feature_run_of_review(original, stage, started, finished):
            problems.append(
                f"{path}: {finding} must cite a feature-selected {stage} verification run "
                "inside this review as `Verification run: <n>`"
            )
        elif original is not None and review_base_proofs(ws, runs, original):
            problems.append(
                f"{path}: {finding} cites complete run {seq} with only proven base failures; "
                "record each failure and base run outside the findings"
            )
        elif original is not None and not (
            original.get("result") == "failed"
            or review_check_gaps(original)
            or (
                original.get("result") == "incomplete"
                and original.get("required_selection_complete") is not True
            )
        ):
            problems.append(
                f"{path}: {finding} cites verification run {seq}, which has result "
                f"{original.get('result')} and required_selection_complete "
                f"{original.get('required_selection_complete')}: a completed required "
                "selection is not missing test evidence; delete the finding, or cite "
                "a run with failures, incomplete selection or unfinished checks"
            )
    return problems


def _fallback_feature_reader_modules(ws: Workspace) -> list[str]:
    """Compute feature diff reader modules when local verification runs do not
    cover a cited review run (for example on a clone without local evidence)."""
    tree = affected.tree_hash(ws.root, ws.slug)
    decision = _select_cases_of_feature(ws.root, ws.slug, tree)
    if decision is None:
        return []
    scopes = resolve_suite_scopes(ws.root, decision, "reach")
    modules = [
        module
        for suite in SUITES
        for module in scopes.get(suite, {}).get("modules") or []
    ]
    return sorted(dict.fromkeys(modules))


def missing_evidence_requirements(
    ws: Workspace,
    reviews: list[str],
    runs: list[dict[str, Any]],
    *,
    citations: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Read cited feature runs only from covered open code reviews."""
    required = []
    known = {
        entry.get("review"): entry
        for entry in workflow_rules.open_reviews(ws.state)
        if entry.get("stage") in FEATURE_TEST_STAGES
    }
    run_seqs = [
        int(r["seq"]) for r in runs if isinstance(r, dict) and type(r.get("seq")) is int
    ]
    for path in reviews:
        entry = known.get(path)
        if entry is None:
            continue
        text = (ws.root / path).read_text(encoding="utf-8")
        findings = {
            finding.id: finding
            for finding in documents.review_findings(ws.root, ws.state, entry)
        }
        rows = documents.finding_decision_rows(
            text.split(documents.CONFIRMED_HEADING, 1)[-1]
            if documents.CONFIRMED_HEADING in text
            else ""
        )
        cited = (
            _link_review_runs(entry) if "finding_records" in entry
            else _missing_evidence_citations(text, entry.get("findings") or ())
        )
        for finding, seq in cited:
            decision = documents.closure_decision(
                ws.state, path, findings[finding], rows.get(finding), entry["stage"]
            )
            if decision:
                if citations is not None:
                    citations.append(
                        f"decision {decision} authorizes closing {finding} in {path} without a passed rerun"
                    )
                continue
            original = next((r for r in runs if r.get("seq") == seq), None)
            if original is None and ("finding_records" in entry or (seq > 0 and (not run_seqs or min(run_seqs) > seq))):
                required.append(
                    {
                        "seq": seq,
                        "feature_reader_modules": _fallback_feature_reader_modules(ws),
                    }
                )
                continue
            if original is None or not _is_feature_run_of_review(
                original, entry["stage"], entry["started"], entry["finished"]
            ):
                raise StateError(
                    "missing test evidence must cite a feature run of its review",
                    "correct the finding's Verification run citation from the local verification record",
                )
            required.append(original)
    return required


def _resolve_feature_permission(
    ws: Workspace,
    run: dict[str, Any],
    runs: list[dict[str, Any]],
    readers: dict[str, list[str]],
) -> None:
    required = missing_evidence_requirements(ws, run.get("reviews") or [], runs)
    original_readers = {
        module for original in required for module in original["feature_reader_modules"]
    }
    supplied = {module for modules in readers.values() for module in modules}
    if not required or supplied != original_readers:
        raise StateError(
            "--feature in resolve requires covered missing test evidence findings and the union of their original reader modules",
            "cover the cited code reviews and pass exactly the deduplicated union of feature_reader_modules for findings that still need a rerun, excluding findings with operator closure authorization (including an empty union)",
        )


def test_evidence_progress(ws: Workspace, reviews: list[str]) -> dict[str, Any] | None:
    """Read one partial pass's evidence without changing verification or authority."""
    progress: dict[str, Any] = dict(
        status="unavailable",
        resolve_pass=None,
        review_runs=None,
        verification_run=None,
        result=None,
        pending_cases=None,
        total_known=None,
        reason="no relevant verification attempt is available",
    )
    try:
        covered = [
            entry
            for entry in workflow_rules.open_reviews(ws.state)
            if entry.get("review") in reviews
        ]
        passes = {
            row["seq"]: row
            for entry in covered
            for row in entry.get("resolution", [])
            if row.get("outcome") == "partial"
        }
        if not passes:
            return None
        latest = passes[max(passes)]
        progress["resolve_pass"] = latest["seq"]
        runs, warning = _load_records(_records_path(ws.root, ws.slug))
        if warning:
            progress["reason"] = "verification evidence is unreadable or malformed"
            return progress
        originals = {
            path: missing_evidence_requirements(ws, [path], runs) for path in reviews
        }
        cited = [run for group in originals.values() for run in group]
        if not cited:
            return None
        if any(
            not all(isinstance(module, str) for module in run["feature_reader_modules"])
            for run in cited
        ):
            raise ValueError("invalid readers")
        readers = {module for run in cited for module in run["feature_reader_modules"]}
        progress["review_runs"] = {
            path: sorted({run["seq"] for run in group})
            for path, group in originals.items()
            if group
        }
        attempts = [
            run
            for run in runs
            if run.get("scope") == "debug"
            and run.get("stage") == "resolve"
            and isinstance(run.get("feature_reader_modules"), list)
            and set(run["feature_reader_modules"]) == readers
            and latest["started"]
            <= run.get("started", "")
            <= run.get("finished", "")
            <= latest["finished"]
        ]
        if not attempts:
            return progress
        attempt = max(attempts, key=lambda run: run["seq"])
        suites = attempt["suites"]
        if (
            type(attempt["seq"]) is not int
            or attempt["result"] not in ("passed", "failed", "incomplete")
            or not isinstance(suites, dict)
            or set(suites) != set(SUITES)
        ):
            raise ValueError("invalid attempt")
        pending = 0
        total_known = True
        for value in suites.values():
            if not isinstance(value, dict):
                raise ValueError("invalid suite")
            for key in ("pending", "missing_required"):
                if not isinstance(value[key], list) or not all(
                    isinstance(node, str) for node in value[key]
                ):
                    raise ValueError("invalid case list")
            if not all(is_valid_node_id(node) for node in value["pending"]):
                raise ValueError("invalid case identity")
            uncollected = value["uncollected"]
            if (
                not isinstance(uncollected, (list, dict))
                or not all(isinstance(module, str) for module in uncollected)
                or value["collection"] not in ("complete", "incomplete", "pending")
            ):
                raise ValueError("invalid collection evidence")
            pending += len(set(value["pending"]))
            total_known &= not (
                value["missing_required"]
                or _uncollected_modules(value)
                or value["collection"] != "complete"
            )
        tree = affected.tree_hash(ws.root, ws.slug)
        before, after = attempt.get("tree_before"), attempt.get("tree_after")
        current = (
            isinstance(before, str)
            and bool(before)
            and before != "unknown"
            and before == after == tree
        )
        progress.update(
            status="current" if current else "historical",
            verification_run=attempt["seq"],
            result=attempt["result"],
            pending_cases=pending,
            total_known=bool(total_known),
            reason=(
                "the tested tree matches the checkout"
                if current
                else "the tested tree is changed, unknown, or no longer matches the checkout"
            ),
        )
    except (OSError, StateError, ValueError, KeyError, TypeError, AttributeError):
        progress.update(
            status="unavailable",
            verification_run=None,
            result=None,
            pending_cases=None,
            total_known=None,
            reason="relevant verification evidence is unreadable or malformed",
        )
    return progress


def require_resolved_test_evidence(
    ws: Workspace, reviews: tuple[str, ...]
) -> list[str]:
    """Require complete current feature evidence and cite each proved failure."""
    runs, _ = _load_records(_records_path(ws.root, ws.slug))
    citations: list[str] = []
    required = missing_evidence_requirements(
        ws, list(reviews), runs, citations=citations
    )
    if not required:
        return list(dict.fromkeys(citations))
    supplied = _resolved_test_evidence(ws, required, runs)
    if supplied is None:
        raise StateError(
            f"missing test evidence from verification run {required[0]['seq']} remains open",
            "cite the rerun and record a partial resolve pass, or supply feature-selected evidence inside the current resolve with the original readers, a completed required selection, and valid base proof for every failure",
        )
    return list(dict.fromkeys([*citations, *supplied]))


def _resolved_test_evidence(
    ws: Workspace, required: list[dict[str, Any]], runs: list[dict[str, Any]]
) -> list[str] | None:
    """Assess the evidence shared by resolve closure and its next action."""
    run = lifecycle.open_run(ws.state)
    if run is None or run.get("stage") != "resolve":
        return None
    decision, _ = _request(ws.slug, "reach", ws.root, predict=False)
    tree = affected.tree_hash(ws.root, ws.slug)
    if tree != "unknown" and decision.baseline != "unresolved":
        # The feature run selects its audits from the observable changes
        # (`_select_cases_of_feature`), so its evidence owes those and no other.
        decision = replace(
            decision,
            changed=tuple(_observable_changes(ws.root, decision.baseline, tree)),
        )
    feature_decision: affected.Decision | None = None
    if tree != "unknown" and _should_include_qualified_readers(ws, run):
        selected = _select_cases_of_feature(ws.root, ws.slug, tree)
        if selected is not None:
            feature_decision = _with_qualified_readers(
                ws.root, selected, workspace_prefix=ws.prefix
            )
    readers = sorted(
        {
            module
            for original in required
            for module in original["feature_reader_modules"]
        }
    )
    base, _ = _current_base(ws.root, ws.slug)
    moved = tested_lines(ws.root, tree)
    input_scopes: BaseInputScopes = {}
    for candidate in reversed(runs):
        if not (
            candidate.get("scope") == "debug"
            and candidate.get("stage") == "resolve"
            and candidate.get("result") in ("passed", "failed")
            and isinstance(candidate.get("feature_reader_modules"), list)
            and sorted(candidate["feature_reader_modules"]) == readers
            and candidate.get("tree_before")
            == candidate.get("tree_after")
            == tree
            != "unknown"
            and str(candidate.get("started", "")) >= str((run or {}).get("started", ""))
        ):
            continue
        # An older pass on the same tree cannot clear a later project failure.
        if review_check_gaps(candidate):
            return None
        suites = candidate.get("suites") or {}
        matched = _matched_base_failures(ws.root, runs, suites, base, moved, input_scopes)
        if not (
            candidate.get("required_selection_complete") is True
            and all(
                (suite, node) in matched
                or case_outcome(node, case, root=ws.root) == "flaky"
                for suite, node, case in failed_cases(suites)
            )
            and _audits_hold(candidate, ws.root, decision=decision)
            and (
                feature_decision is None
                or _qualified_readers_covered(suites, feature_decision, ws.root)
            )
        ):
            continue
        return [
            *(
                f"verification run {candidate['seq']} supplies missing evidence from run {original['seq']}"
                for original in required
            ),
            *matched.values(),
        ]
    return None


def _tier_roots(root: Path | None = None) -> tuple[str, ...]:
    """The whole test tiers, which a debug selection never names: the repository
    root (the empty path), the two suite roots, and each application test tree."""
    tm = affected._test_map(root)
    return tuple(
        item
        for item in (
            "",
            affected.full_suite(root),
            *(tree.rstrip("/") for tree in tm.test_trees),
        )
        if item is not None
    )


#: A dotted module name, such as `backend.tests.test_health`.
DOTTED_MODULE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+")

#: The selection forms that `--debug` accepts, for each refusal to name.
SELECTION_FORMS = (
    "name a node ID `<repository-relative module>.py::<name>`, a "
    "repository-relative test module path, a dotted module name such as "
    "`backend.tests.test_health`, or a directory below a tier root"
)


def _group_named_cases(root: Path, ids: list[str], slug: str) -> dict[str, list[str]]:
    """The named selections by suite, each checked before any process starts.

    A selection is a node ID or a module entry: a test module path, a dotted
    module name, or a directory below a tier root, each held as the paths of
    its modules (`_selected_modules`).

    Resolve each module to the repository-relative path the case adapter
    uses. A leading `./` can otherwise change suite selection or prevent a
    match. Preserve everything after the module.

    Reject multiple node IDs in one argument because no collected case
    matches the combined text. Splitting on spaces can break a parameter ID.
    """
    repository = root.resolve()
    cases: dict[str, list[str]] = {}
    members: dict[str, list[str]] | None = None

    def suite_members() -> dict[str, list[str]]:
        nonlocal members
        if members is None:
            members = {
                suite: affected.suite_test_modules(root, suite)
                for suite in ("adlc", "unit", "integration")
            }
        return members

    for named in ids:
        if "::" not in named:
            for suite, module in _selected_modules(root, named, suite_members, slug):
                if module not in cases.setdefault(suite, []):
                    cases[suite].append(module)
            continue
        if not is_valid_node_id(named):
            raise StateError(
                f"{named!r} is not a node ID: its module part is no "
                "repository-relative `.py` path",
                SELECTION_FORMS,
            )
        parts = [part for part in named.split() if is_valid_node_id(part)]
        if len(parts) > 1:
            raise StateError(
                f"one argument holds {len(parts)} node IDs: {named!r}",
                "pass each node ID as its own argument; zsh does not split an "
                "unquoted `$VARIABLE`, so write the IDs out or use `${=VARIABLE}`",
            )
        written, qualifier = named.split("::", 1)
        resolved = (root / written).resolve()
        module = (
            resolved.relative_to(repository).as_posix()
            if resolved.is_relative_to(repository)
            else ""
        )
        if not module or reach.is_acceptance(module, root=root) or not resolved.is_file():
            raise StateError(
                f"{written} is not a module of an ordinary test tier in this checkout",
                "name a case of an existing module outside the acceptance tier",
            )
        suite = _module_suite(module, root)
        node = f"{module}::{qualifier}"
        if node not in cases.setdefault(suite, []):
            cases[suite].append(node)
    return cases


def _selected_modules(
    root: Path,
    named: str,
    members: Callable[[], dict[str, list[str]]],
    slug: str,
) -> list[tuple[str, str]]:
    """The suite and path of each test module that one module selection names.

    A dotted name becomes the path of its module, relative to the repository.
    A directory selects every test module below it. A directory that is or
    holds a whole tier is refused, because a debug run is bounded and the
    operator requests a whole tier. Explicit file paths resolve directly
    through `reach.is_test_module` without scanning every test tree.
    """
    repository = root.resolve()
    written = named
    if DOTTED_MODULE.fullmatch(named) and not named.endswith(".py"):
        written = named.replace(".", "/") + ".py"
    resolved = (root / written).resolve()
    found: list[tuple[str, str]] = []
    if resolved.is_relative_to(repository):
        relative = (
            ""
            if resolved == repository
            else resolved.relative_to(repository).as_posix()
        )
        if resolved.is_dir():
            tier_roots = _tier_roots(root)
            if relative in tier_roots or any(
                tier.startswith(relative + "/") for tier in tier_roots
            ):
                raise StateError(
                    f"{named} holds a whole test tier, which a debug run never selects",
                    "name its modules or a directory below the tier root; a "
                    "whole tier that the operator requests runs with "
                    f"`./adlc verify {slug} --full`",
                )
            found = [
                (suite, module)
                for suite, modules in members().items()
                for module in modules
                if module.startswith(relative + "/")
            ]
        elif resolved.is_file() and reach.is_test_module(relative, root=root):
            found = [(_module_suite(relative, root), relative)]
    if not found:
        raise StateError(
            f"{named} names no test module of an ordinary tier in this checkout",
            f"{SELECTION_FORMS}; the acceptance tier never runs in a selection",
        )
    return found


def _names_cases_only(cases: dict[str, list[str]]) -> bool:
    """True for a named selection that holds node IDs and no module entry."""
    return bool(cases) and all(
        "::" in named for names in cases.values() for named in names
    )


def _select_named_cases(cases: dict[str, list[str]], head: str) -> affected.Decision:
    """The selection that holds exactly the modules of the named cases."""
    modules = {
        suite: tuple(dict.fromkeys(node.split("::", 1)[0] for node in named))
        for suite, named in cases.items()
    }
    return affected.Decision(
        modules.get("integration", ()),
        "named cases",
        modules.get("unit", ()),
        unit_narrowed=True,
        integration_narrowed=True,
        test_group=(
            "application"
            if "adlc" not in modules
            else "adlc" if len(modules) == 1 else "mixed"
        ),
        baseline=head,
        selector="named cases",
        adlc_selection=modules.get("adlc", ()),
    )


def _group_test_modules(root: Path, paths: list[str]) -> dict[str, list[str]]:
    """The named whole test modules by suite, each checked before any process
    starts: a code critic names the readers its search of the changed values
    found, which no import map reaches."""
    repository = root.resolve()
    modules: dict[str, list[str]] = {}
    for named in paths:
        resolved = (root / named).resolve()
        module = (
            resolved.relative_to(repository).as_posix()
            if resolved.is_relative_to(repository)
            else ""
        )
        if (
            not module
            or "::" in named
            or not resolved.is_file()
            or not reach.is_test_module(module, root=root)
        ):
            raise StateError(
                f"{named} is not a test module of an ordinary tier in this checkout",
                "name each reader as its repository-relative test module path",
            )
        suite = _module_suite(module, root)
        if module not in modules.setdefault(suite, []):
            modules[suite].append(module)
    return modules


def _select_cases_of_feature(
    root: Path, slug: str, tree: str, source_index: list[reach.SourceIndex] | None = None
) -> affected.Decision | None:
    """The bounded selection for the feature's own change: from the merge base
    with the default branch to `tree`, so work that merges of the default
    branch brought in selects nothing. `run_selected_cases` gives it the
    delivery check's shape, so no suite is refused for lacking a bound."""
    if tree == "unknown":
        raise StateError(
            "the tested tree is unknown, so no change can be derived: this is "
            "not a checkout with a commit, or a git command failed",
            f"name the cases with `./adlc verify {slug} --debug <node-id>`",
        )
    base = _merge_base(root, slug)
    decision, paths = select_bounded_readers_of_change(
        root, base, tree, current_index=source_index
    )
    return replace(
        decision,
        baseline=base,
        changed=tuple(paths),
        selector=FEATURE_SELECTOR,
    )


#: The selector of a debug run derived from the change since `HEAD`, the one
#: run the implement finish check accepts (`phase_test_problems`).
CHANGE_SELECTOR = "tree diff and bounded readers"
PARTIAL_SELECTOR = "partial change with uncovered paths"
FEATURE_SELECTOR = "feature change and bounded readers"


@dataclass(frozen=True)
class ChangeSelection:
    """The bounded selection of the change since `HEAD`
    (`derive_change_selection`)."""

    #: `selected`; or why no case runs: `unknown-tree`, `empty` (no change
    #: outside inert paths, or no test module reads it), or `unbounded` (a
    #: suite has a path no reader rule bounds).
    kind: str
    decision: affected.Decision | None = None
    #: Each suite's modules of a `selected` decision.
    modules: dict[str, list[str]] = field(default_factory=dict)
    reason: str = ""


def _without_non_pytest_final_deferrals(
    decision: affected.Decision, root: Path
) -> affected.Decision:
    """The decision without pytest suites that only paths covered by a configured
    non-deferred final command check block."""
    final_checks = [
        c
        for c in config.load_config(root).checks
        if c.enabled and c.scope == "final" and not bool(c.requires) and c.paths
    ]
    if not final_checks:
        return decision
    problems = dict(decision.suite_problems or {})
    deferring = dict(decision.deferring_paths)
    narrowed = {
        "unit": decision.unit_narrowed,
        "integration": decision.integration_narrowed,
    }
    for suite, paths in decision.deferring_paths.items():
        if (
            suite in problems
            and paths
            and all(
                any(_path_matches_check(p, cfg_check) for cfg_check in final_checks)
                for p in paths
            )
        ):
            del problems[suite], deferring[suite]
            narrowed[suite] = True
    return replace(
        decision,
        suite_problems=problems or None,
        deferring_paths=deferring,
        unit_narrowed=narrowed["unit"],
        integration_narrowed=narrowed["integration"],
    )


def derive_change_selection(root: Path, base: str, tree: str) -> ChangeSelection:
    """The bounded selection for the change between `base`, the merge base with
    the default branch, and `tree`, which a derived debug run runs and the
    implement finish check requires; one derivation, so the check cannot
    require other cases than the run tested. It selects the ADLC test modules
    that the change holds: the batch run of the default branch owns the rest of
    the ADLC suite.

    The change since the merge base covers every phase of the feature, so the
    one run of an assignment tests the phases that ran none."""
    if tree == "unknown":
        return ChangeSelection(
            "unknown-tree",
            reason="the tested tree is unknown, so no change can be derived: this "
            "is not a checkout with a commit, or a git command failed",
        )
    decision, paths = select_bounded_readers_of_change(root, base, tree)
    if not paths:
        return ChangeSelection(
            "empty", reason=f"no change since {base} outside inert paths"
        )
    decision = _without_non_pytest_final_deferrals(
        replace(decision, baseline=base, changed=tuple(paths), selector=CHANGE_SELECTOR),
        root,
    )
    scopes = resolve_suite_scopes(root, decision, "reach")
    unbounded = [
        f"{suite}: {scope['status']}: {scope['reason']}"
        for suite, scope in scopes.items()
        if scope["status"] != "bounded"
    ]
    if unbounded:
        # Never expand an unknown bound to the suite directory. Keep concrete
        # modules that the same selection proved for the mapped inputs.
        modules = {
            suite: sorted(set(scope["modules"]) & set(affected.suite_test_modules(root, suite)))
            for suite, scope in scopes.items()
        }
        uncovered = sorted({p for values in decision.deferring_paths.values() for p in values})
        why = "Uncovered paths: " + ", ".join(uncovered or paths) + ". " + "; ".join(unbounded)
        if not any(modules.values()):
            return ChangeSelection("unbounded", reason=why)
        return ChangeSelection(
            "partial", replace(
                decision, selector=PARTIAL_SELECTOR, reason=why, suite_problems=None,
                adlc_selection=tuple(modules["adlc"]), unit_selection=tuple(modules["unit"]),
                selection=tuple(modules["integration"]), unit_narrowed=True, integration_narrowed=True,
            ), modules, why,
        )
    raw_scopes = (
        resolve_suite_scopes(root, decision, "reach", respect_config=False)
        if any(not _suite_uses_reach(root, s) for s in scopes)
        else scopes
    )
    has_audits = False
    if any(scope["modules"] for scope in raw_scopes.values()):
        from adlc import regression

        try:
            audit_settings = regression.load(root)
        except StateError:
            audit_settings = None
        if audit_settings is not None:
            safe_audits = _safe_input_audits(root, decision)
            candidates = list(
                audit_settings.source_audits["all"]
                if safe_audits is None
                else safe_audits
            )
            if decision.test_group in ("adlc", "mixed"):
                candidates += list(audit_settings.source_audits["adlc"])
            has_audits = any(
                _suite_enabled(root, _module_suite(node.split("::", 1)[0], root))
                for node in candidates
            )
    if (
        not any(scope["modules"] for scope in scopes.values())
        and not has_audits
        and not _selected_final_checks(root, decision, "reach", deferred=False)
    ):
        return ChangeSelection(
            "empty",
            reason=f"{decision.reason}; no test module reads the change since {base}",
        )
    # The run executes the changed test modules, the smoke set, and the source
    # audits. The changed test modules and the additions of the change set
    # differ from change to change, so the finish check compares those.
    fixed = affected.delivery_additions(decision.changed, root=root)
    selected_by_suite: dict[str, list[str]] = {}
    for suite in scopes:
        suite_selection = _suite_selection(root, suite)
        if suite_selection == "none":
            selected_by_suite[suite] = []
            continue
        changed_members = [
            path
            for path in decision.changed
            if path in set(affected.suite_test_modules(root, suite))
        ]
        extras = fixed.get(suite, ())
        selected_by_suite[suite] = [
            module
            for module in dict.fromkeys([*changed_members, *extras])
            if not affected.is_slow_case(root, module)
        ]
    return ChangeSelection("selected", decision, selected_by_suite)


def _merge_base(root: Path, slug: str) -> str:
    """The merge base of `HEAD` and the default branch, the start of the
    feature's own change."""
    try:
        return affected.selection_base(root, feature=slug)
    except ValueError as error:
        raise StateError(
            f"the feature's change has no base: {error}",
            "fetch the default branch, then run the same command again",
        ) from None


def _select_cases_of_change(
    root: Path, slug: str, tree: str
) -> affected.Decision | None:
    """The derived debug run's selection (`derive_change_selection`).

    Run any bounded modules and report the uncovered inputs separately.
    """
    base = "" if tree == "unknown" else _merge_base(root, slug)
    selection = derive_change_selection(root, base, tree)
    if selection.kind == "unknown-tree":
        raise StateError(
            selection.reason,
            f"name the cases with `./adlc verify {slug} --debug <node-id>`",
        )
    if selection.kind in {"unbounded", "empty", "partial"}:
        events.warn("tests-before-review", selection.reason,
                    f"Name additional checks with ./adlc verify {slug} --debug <node-id>.")
    return selection.decision


@dataclass(frozen=True)
class PhaseTestCheck:
    """What the completion of an implement phase reads from its test run
    (`phase_test_problems`)."""

    #: Why `finish` refuses; empty when it accepts.
    problems: list[str] = field(default_factory=list)
    next_command: str = ""
    #: The lines `finish` prints when it accepts.
    accepted: list[str] = field(default_factory=list)


def phase_run_owed_at(
    ws: Workspace, phases: list[str], assigned: list[str]
) -> str | None:
    """The later phase at which the derived run is owed, or `None` when the
    run completing `phases` owes it.

    One derived run covers the change since the merge base, so it tests every
    earlier phase that ran none. The run is owed at the last phase of the
    frozen inventory that has no `done` implement entry, and at the last phase
    of the saved driver assignment `assigned`; a record with neither owes it at
    every phase. A one-phase assignment therefore runs at each phase.
    """
    done = {
        phase
        for entry in ws.state.get("history") or []
        if isinstance(entry, dict)
        and entry.get("stage") == "implement"
        and entry.get("verdict") == "done"
        for phase in entry.get("phases") or []
    }
    remaining = [
        str(item["id"])
        for item in ws.state.get("phases") or []
        if isinstance(item, dict) and item.get("id") and item["id"] not in done
    ]
    owed = [
        last
        for last in (
            max(remaining, key=phase_key) if remaining else None,
            assigned[-1] if assigned else None,
        )
        if last
    ]
    if not owed or set(owed) & set(phases):
        return None
    return owed[-1]


def phase_test_problems(
    ws: Workspace,
    run: dict[str, Any],
    phases: list[str] | None = None,
    assigned: list[str] | None = None,
) -> PhaseTestCheck:
    """Whether the open implement `run` tested the feature's change with one
    derived debug run of the current tree with complete required evidence, when it completes the phase
    that owes the run (`phase_run_owed_at`).

    An implement assignment that ran no test left its broken test for a later
    stage, so the completion reads the latest change-derived debug entry of
    this run and of the phase it closed last (`_attributed_phase`), without a
    `-k` or `-m` narrow. That entry tested the current tree from the current
    `HEAD` and baseline, covered the test modules that the change holds now,
    and completed its required cases. Each failed case
    matches a valid base proof (`proof_verdict`). A later named or narrowed
    run is never that entry, so it cannot hide a failed or unfinished case.

    An empty selection and one without a bound require no run: the delivery
    check owns those suites. An unknown tree is refused, because no recorded
    run ever matches it, so no later stage owns that selection either. A phase
    before the one that owes the run is accepted with a note of where it is owed.
    """
    root, slug = ws.root, ws.slug
    derive = f"./adlc verify {slug} --debug"
    owed_at = (
        None
        if run.get("repair") is True
        else phase_run_owed_at(ws, phases or [], assigned or [])
    )
    if owed_at is not None:
        return PhaseTestCheck(
            accepted=[
                f"no derived test run is required at {', '.join(phases or [])}: "
                f"the run is owed at phase {owed_at}, and it tests the change "
                "of every earlier phase"
            ]
        )
    head = state.head(root)
    tree = affected.tree_hash(root, slug)
    try:
        base = "" if tree == "unknown" else affected.selection_base(root, feature=slug)
    except ValueError as error:
        return PhaseTestCheck(
            [f"the feature's change has no base: {error}"],
            "fetch the default branch, then run this completion again",
        )
    selection = derive_change_selection(root, base, tree)
    if selection.kind == "unknown-tree":
        return PhaseTestCheck(
            [f"{selection.reason}; no recorded run matches an unknown tree"],
            "run the stage in a checkout with a commit, or repair the git "
            f"command that failed, then run `{derive}`",
        )
    if selection.decision is None or selection.kind == "partial":
        return PhaseTestCheck(
            accepted=[
                f"no derived test run is required: {selection.reason}; the "
                "delivery check owns these suites"
            ]
        )
    phase = _attributed_phase(ws.state.get("execution") or [], run)
    of_phase = f"phase {phase}" if phase else "this implement run"
    runs, _ = _load_records(_records_path(root, slug))
    entry = next(
        (
            entry
            for entry in reversed(runs)
            if entry.get("scope") == "debug"
            and entry.get("stage_run") == run.get("seq")
            and entry.get("phase") == phase
            and entry.get("selector") == CHANGE_SELECTOR
            and not entry.get("keyword")
            and not entry.get("marker")
        ),
        None,
    )
    if entry is None:
        return PhaseTestCheck(
            [
                f"no change-derived debug run of {of_phase} is recorded; a named "
                "or narrowed run, and a run of another phase or implement run, "
                "covers no selection of this change"
            ],
            f"run `{derive}`, then run this completion again",
        )
    if (
        entry.get("required_selection_complete") is not None
        and entry.get("selection_base") != base
    ):
        return PhaseTestCheck(
            ["the bounded derived run used another feature baseline"],
            f"run `{derive}`, then run this completion again",
        )
    required_final_checks = (
        tuple(
            c.name
            for c in _selected_final_checks(
                root, selection.decision, "reach", deferred=False
            )
        )
        if selection.decision is not None
        else ()
    )
    coverage = _derived_coverage_problems(
        entry,
        head,
        tree,
        selection.modules,
        expected_final_checks=required_final_checks,
        root=root,
    )
    safe_audits = _safe_input_audits(root, selection.decision)
    required_safe_audits = (
        tuple(
            node
            for node in safe_audits
            if _suite_enabled(root, _module_suite(node.split("::", 1)[0], root))
        )
        if safe_audits
        else ()
    )
    if required_safe_audits and not _audit_cases_present(
        entry.get("suites") or {}, required_safe_audits, root
    ):
        coverage.append(f"derived debug run {entry['seq']} omitted required source audits")
    if coverage:
        return PhaseTestCheck(
            coverage, f"run `{derive}`, then run this completion again"
        )
    base, unresolved = _current_base(root, slug)
    moved = tested_lines(root, tree)
    accepted = [f"derived debug run {entry['seq']} tested the change of {of_phase}"]
    labels: list[list[str]] = []
    own: list[str] = []
    unproved: list[str] = []
    rerun = indeterminate = False
    input_scopes: BaseInputScopes = {}
    for suite, node, case in failed_cases(entry["suites"]):
        proof = base_proof(
            runs, suite, node, base, root=root, input_scopes=input_scopes
        )
        verdict = proof_verdict(case, proof, moved)
        label = _proof_label(slug, suite, node, case, proof, verdict, base, unresolved)
        if verdict.kind == "matches":
            accepted.append(label[0])
            continue
        labels.append(label)
        indeterminate = indeterminate or verdict.kind == "indeterminate"
        if verdict.kind in ("differs", "passed-at-base"):
            own.append(node)
        elif verdict.kind == "indeterminate" and verdict.side == "current":
            rerun = True
        else:
            unproved.append(node)
    if not labels:
        return PhaseTestCheck(accepted=accepted)
    problems = [
        f"derived debug run {entry['seq']} has failed cases that no valid base "
        "proof matches:",
        *(line for label in labels[:MAX_PRINTED_FAILURES] for line in label),
    ]
    if len(labels) > MAX_PRINTED_FAILURES:
        problems.append(
            f"{len(labels) - MAX_PRINTED_FAILURES} more such case(s) in run "
            f"{entry['seq']} of the local verification record"
        )
    if indeterminate:
        problems.append(
            "a failure whose message is empty records no failure report in any "
            "run: when the run named below records it without a report again, "
            "the case cannot be proved pre-existing, and the phase repairs it"
        )
    steps = ["repair each failure marked not pre-existing"] if own else []
    if unproved:
        steps.append(
            f"run `{derive} --base "
            + " ".join(shlex.quote(node) for node in unproved)
            + "`"
        )
    if own or rerun:
        steps.append(f"run `{derive}`")
    return PhaseTestCheck(
        problems, ", then ".join([*steps, "run this completion again"])
    )


def _derived_coverage_problems(
    entry: dict[str, Any],
    head: str,
    tree: str,
    modules: dict[str, list[str]],
    *,
    expected_final_checks: tuple[str, ...] = (),
    root: Path | None = None,
) -> list[str]:
    """Why a derived debug entry does not cover the current derived selection:
    another tree or `HEAD`, an `incomplete` result, other modules, a collected
    required case without a completed outcome, or a required final command
    check that did not pass."""
    seq = entry.get("seq")
    tested = str(entry.get("tree_after"))
    if entry.get("head") != head or not (entry.get("tree_before") == tested == tree):
        return [
            f"derived debug run {seq} tested tree {tested[:12]} from "
            f"{str(entry.get('head'))[:12]}, not the current tree {tree[:12]} "
            f"from {head[:12]}: the change moved after that run"
        ]
    if entry.get("result") not in ("passed", "failed"):
        return [
            f"derived debug run {seq} is {entry.get('result')}, so it proves no "
            "outcome of its selection"
        ]
    selected = entry.get("selected_modules") or {}
    bounded = entry.get("required_selection_complete") is not None
    selection_matches = (
        all(
            set(names) <= set(selected.get(suite) or [])
            for suite, names in modules.items()
        )
        if bounded
        else {suite: sorted(names) for suite, names in selected.items() if names}
        == {suite: sorted(names) for suite, names in modules.items() if names}
    )
    if not selection_matches:
        return [
            f"derived debug run {seq} selected other test modules than the "
            "change selects now"
        ]
    for check_name in expected_final_checks:
        check = next(
            (
                c
                for c in entry.get("checks") or []
                if isinstance(c, dict) and c.get("name") == check_name
            ),
            None,
        )
        if check is None:
            return [
                f"derived debug run {seq} did not run {check_name}, and the "
                "change selects it"
            ]
        loaded_check = _check_from_dict(check)
        if not loaded_check.passed:
            return [
                f"derived debug run {seq} has a failed {check_name} check "
                f"(exit {loaded_check.returncode}); the pre-existing proof of a "
                "base run covers pytest cases only"
            ]
    suites = entry.get("suites") if isinstance(entry.get("suites"), dict) else {}
    if bounded:
        if entry.get(
            "required_selection_complete"
        ) is not True or not required_selection_complete(suites, root=root):
            return [f"derived debug run {seq} has unfinished required cases"]
        observed_failures = {
            (suite, node) for suite, node, _case in failed_cases(suites)
        }
        if not has_complete_suite_results(
            suites, proved_failures=observed_failures, root=root
        ):
            return [f"derived debug run {seq} has incomplete case accounting"]
        return []
    missing: list[str] = []
    for suite, value in suites.items():
        if (
            value.get("collection") != "complete"
            or value.get("execution") != "complete"
        ):
            missing.append(
                f"{suite} (collection {value.get('collection')}, execution "
                f"{value.get('execution')})"
            )
            continue
        cases = value.get("cases") or {}
        missing += [
            node
            for node in value.get("ids") or []
            if (cases.get(node) or {}).get("outcome")
            not in (*COMPLETED_OUTCOMES, "failed", "error")
        ]
    if missing:
        more = len(missing) - MAX_PRINTED_FAILURES
        return [
            f"derived debug run {seq} has no completed outcome of "
            + ", ".join(missing[:MAX_PRINTED_FAILURES])
            + (f", and {more} more" if more > 0 else "")
        ]
    return []


def _recorded_run(slug: str) -> contextlib.AbstractContextManager[None]:
    """Mark every process the body starts as one a recording run started."""
    return _environment(**{RECORDED_RUN_VARIABLE: slug})


@contextlib.contextmanager
def _environment(**values: str) -> Iterator[None]:
    """Set each variable for every process the body starts.

    The earlier values return afterwards: a test of the recorder calls this
    inside a recorded pytest process, whose own mark its later tests inherit.
    """
    previous = {name: os.environ.get(name) for name in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _record(
    ws: Workspace,
    report: Report,
    *,
    before_save: Callable[[list[dict[str, Any]]], None] | None = None,
) -> None:
    """Append the run as the record's next entry and regenerate the timeline."""
    path = _records_path(ws.root, ws.slug)
    with state.record_lock(ws.directory):
        current = state.load(ws.root, ws.slug)
        item = timeline.check_locked(ws.root, current.path, current.state)
        found = timeline.check_problems(item)
    # Linked worktrees have separate timelines but append to the same file.
    with workspace.path_lock(path):
        runs, warning = _load_records(path)
        if before_save is not None:
            before_save(runs)
        if report.record_warning is None:
            report.record_warning = warning
        seq = _next_record_seq(runs, current.state)
        runs.append(_record_entry(report, seq))
        report.generated_records = _records_text(runs)
        _save_records(path, runs, text=report.generated_records)
        report.seq = seq
        if found:
            raise StateError(
                "refusing to record verification: " + "; ".join(found),
                "correct the record or report named above, then run `./adlc verify` again",
            )
    _regenerate(ws, last_verification_seq=seq)


def _regenerate(ws: Workspace, *, last_verification_seq: int | None = None) -> None:
    """Bring `adlc.yml` and the generated timeline up to the verification run
    just written.

    The timeline reports verification runs and the time they took, reading them
    from the local verification record, and `adlc.yml` persists
    `last_verification_seq` so run numbers stay monotonic across clones.
    """
    with _record_writer(ws):
        loaded = state.load(ws.root, ws.slug)
        if last_verification_seq is not None:
            prior = loaded.state.get("last_verification_seq")
            if type(prior) is not int or last_verification_seq > prior:
                loaded.state["last_verification_seq"] = last_verification_seq
        state.save(loaded)


@contextlib.contextmanager
def _record_writer(ws: Workspace) -> Iterator[None]:
    """Hold the lifecycle command lock from a reload to its save, and not
    around the checks, so a long check does not hold it. Without it, a
    command that saves between the reload and the save is erased, such as a
    spending reservation of `./adlc spend start`."""
    from adlc import coordination

    with coordination.coordination_lock(ws.directory / coordination.STATE_FILE):
        yield


@dataclass
class _OwnedWaits:
    ws: Workspace
    rows: dict[str, tuple[int, int]] = field(default_factory=dict)
    run_seq: int | None = field(init=False)

    def __post_init__(self) -> None:
        run = lifecycle.open_run(self.ws.state)
        self.run_seq = run["seq"] if run else None

    def open(self, reason: str = "tests") -> None:
        token = _open_wait(self.ws, reason=reason, run_seq=self.run_seq)
        if token is not None:
            self.rows[reason] = token

    def close(self, reason: str = "tests") -> None:
        _close_wait(self.ws, self.rows.pop(reason, None), reason=reason)

    def queue(self, waiting: bool) -> None:
        if waiting:
            self.open("queue")
        else:
            self.close("queue")


def _open_wait(
    ws: Workspace, *, reason: str = "tests", run_seq: int | None = None
) -> tuple[int, int] | None:
    """Open accounting for this invocation's current stage run."""
    with _record_writer(ws):
        current = state.load(ws.root, ws.slug)
        run = lifecycle.open_run(current.state)
        if run is None or run["seq"] != run_seq:
            return
        rows = current.state.setdefault("execution", [])
        if any(
            row.get("kind") == "system-wait" and row.get("ended") is None
            for row in rows
        ):
            return
        from adlc import coordination

        identity = coordination.queue_wait_identity(current, run) if reason in ("queue", "tests") else None
        seq = state.next_seq(current.state)
        rows.append(
            {
                "seq": seq,
                "kind": "system-wait",
                "started": state.now(),
                "ended": None,
                "reason": reason,
                **({"queue": identity} if identity else {}),
            }
        )
        state.save(current)
        return run["seq"], seq


def _close_wait(
    ws: Workspace, token: tuple[int, int] | None, *, reason: str = "tests"
) -> None:
    """End the tests wait on the record as it is on disk now.

    Reload before ending the wait so this write preserves any decisions
    or waits that another command recorded during verification.
    """
    if token is None:
        return
    run_seq, wait_seq = token
    with _record_writer(ws):
        current = state.load(ws.root, ws.slug)
        run = lifecycle.open_run(current.state)
        if run is None or run.get("seq") != run_seq:
            return
        open_waits = [
            row
            for row in current.state.get("execution") or []
            if row.get("kind") == "system-wait"
            and row.get("seq") == wait_seq
            and row.get("reason") == reason
            and row.get("ended") is None
        ]
        for row in open_waits:
            row["ended"] = state.now()
        if open_waits:
            state.save(current)


SUITES = ("adlc", "unit", "integration")
COMPLETED_OUTCOMES = {"passed", "skipped", "xfailed", "xpassed"}
#: The marker tiers a case request selects: `ordinary` deselects the opt-in
#: slow tier, and `slow` selects it alone, for the batch run's second
#: selection (`regression.run`).
CASE_TIERS = ("ordinary", "slow")


def marker_expression(marker: str | None, tier: str) -> str:
    """The `-m` expression of a request in `tier`. pytest keeps only the last
    `-m`, so a marker narrow joins the tier's expression instead of replacing
    it."""
    expression = "slow" if tier == "slow" else "not slow"
    return f"({marker}) and {expression}" if marker else expression


def retry_passed(
    node: str, case: dict[str, Any], *, root: Path | None = None
) -> bool:
    """Validate the two ordinary executions before considering an owner."""
    attempts = case.get("attempts")
    if not isinstance(attempts, list) or len(attempts) != 2:
        return False
    first, retry = attempts
    if (
        not isinstance(first, dict)
        or not isinstance(retry, dict)
        or not is_valid_node_id(node)
        or reach.is_acceptance(node.split("::", 1)[0], root=root)
        or case.get("retry_complete") is not True
        or first.get("outcome") not in ("failed", "error")
        or retry.get("outcome") != "passed"
        or first.get("tree") in (None, "unknown")
        or first.get("tree") != retry.get("tree")
        or first.get("invocation") == retry.get("invocation")
        or not all(isinstance(a.get("invocation"), str) for a in attempts)
        or not equivalent_execution_profiles(
            first.get("profile"), retry.get("profile"), node.split("::", 1)[0]
        )
    ):
        return False
    for attempt in attempts:
        phases = PytestCaseEvents([node])
        try:
            for phase, report in attempt.get("phases", {}).items():
                phases.accept({"kind": "phase", "id": node, "phase": phase, **report})
            measured = phases.result(allow_empty=True)["cases"].get(node, {})
            if measured.get("outcome") != attempt["outcome"] or measured.get(
                "seconds"
            ) != attempt.get("seconds"):
                return False
        except (ValueError, KeyError, TypeError, AttributeError):
            return False
    return failure_signature(first) is not None


def case_outcome(
    node: str, case: dict[str, Any], *, root: Path | None = None
) -> str:
    """One calculation owns the bounded flaky exception and unresolved attempts."""
    if "attempts" not in case:
        return str(case.get("outcome", "incomplete"))
    if not retry_passed(node, case, root=root):
        if case.get("retry_complete"):
            return "failed"
        if case.get("retry_stopped") == "time-limit":
            outcome = case.get("outcome")
            return str(outcome) if outcome in ("failed", "error") else "failed"
        return "incomplete"
    from adlc import config, linear

    owner = case.get("owner") or {}
    if not isinstance(owner, dict):
        return "incomplete"
    if owner.get("status") == "no-linear":
        return "failed"
    linear_cfg = (
        config.load_config(root).linear
        if root is not None
        else config.LinearConfig()
    )
    if (
        owner.get("status") != "confirmed"
        or not re.fullmatch(r"[a-f0-9]{64}", str(owner.get("defect", "")))
        or not re.fullmatch(r"[a-f0-9]{64}", str(owner.get("occurrence", "")))
        or not owner.get("workspace")
        or not owner.get("team")
        or not linear_cfg.accepts_project(owner.get("project"))
        or not re.fullmatch(r"[A-Z][A-Z0-9]*-\d+", str(owner.get("identifier", "")))
        or not str(owner.get("url", "")).startswith("https://linear.app/")
    ):
        return "incomplete"
    try:
        defect, occurrence, _ = linear.flaky_diagnostic(
            owner.get("suite"),
            node,
            case,
            owner.get("run"),
            owner.get("source"),
            owner.get("target"),
            root=root,
        )
        if (
            owner["defect"] != defect
            or owner["occurrence"] != occurrence
            or linear.identifier_of(owner["url"]) != owner["identifier"]
        ):
            return "incomplete"
    except (StateError, ValueError, TypeError):
        return "incomplete"
    return "flaky"


#: The suites whose smoke set a delivery check runs, by the change set's test
#: group. The integration suite has none.
SMOKE_SUITES: dict[str, tuple[str, ...]] = {
    "adlc": ("adlc",),
    "application": ("unit",),
    "mixed": ("adlc", "unit"),
}


def has_complete_suite_results(
    suites: dict[str, Any],
    *,
    proved_failures: frozenset[tuple[str, str]] | set[tuple[str, str]] = frozenset(),
    root: Path | None = None,
) -> bool:
    """Require a completed outcome for every selected case of every suite.

    A delivery-shaped entry also names its required subjects: each one is
    collected and none is missing. An entry of an earlier format that omitted
    selected cases at a time limit is not complete.
    """
    try:
        if set(suites) != set(SUITES):
            return False
        for suite, value in suites.items():
            if (
                value["status"] not in ("bounded", "deferred")
                or value["execution"] != "complete"
                or value["pending"]
                or not all(
                    is_valid_node_id(node)
                    and (
                        case_outcome(node, case, root=root)
                        in (*COMPLETED_OUTCOMES, "flaky")
                        or (
                            (suite, node) in proved_failures
                            and case["outcome"] in ("failed", "error")
                        )
                    )
                    for node, case in value["cases"].items()
                )
            ):
                return False
            ids, completed = set(value["ids"]), set(value["cases"])
            if not all(is_valid_node_id(node) for node in ids):
                return False
            if "required_subjects" not in value:
                if value["collection"] != "complete" or ids != completed:
                    return False
                continue
            if (
                value["missing_required"]
                or any(
                    (suite, node) not in proved_failures
                    and case_outcome(node, value["cases"].get(node, {}), root=root)
                    != "flaky"
                    for node in value["failures"]
                )
                or value["unfinished"]
                or set(value["started"]) - completed
                or value["uncollected"]
                or value["collection"] != "complete"
                or value.get("stopped") is not None
                or not set(value["required_ids"]) <= completed
                or ids != completed
            ):
                return False
        return True
    except (KeyError, TypeError, AttributeError):
        return False


def required_selection_complete(
    suites: dict[str, Any], *, root: Path | None = None
) -> bool:
    """Whether every required case of every suite has a recorded outcome.

    A malformed or missing key reads as incomplete.
    """
    try:
        if set(suites) != set(SUITES):
            return False
        for value in suites.values():
            required = set(value["required_ids"])
            if (
                value["missing_required"]
                or _uncollected_modules(value)
                or required & set(value["unfinished"])
                or required & set(value["pending"])
                or not all(
                    case_outcome(node, value["cases"].get(node, {}), root=root)
                    in (*COMPLETED_OUTCOMES, "failed", "error", "flaky")
                    for node in required
                )
            ):
                return False
        return True
    except (KeyError, TypeError, AttributeError):
        return False


def _delivery_shaped(suites: dict[str, Any]) -> bool:
    """Whether a run took the delivery check's required selection."""
    return any(
        isinstance(value, dict) and "required_subjects" in value
        for value in suites.values()
    )


def _uncollected_modules(value: dict[str, Any]) -> list[str]:
    """The required modules that a suite entry left uncollected.

    An entry of the earlier format maps each module to `required` or
    `optional`; only its required modules count.
    """
    uncollected = value.get("uncollected") or []
    if isinstance(uncollected, dict):
        return [module for module, kind in uncollected.items() if kind == "required"]
    return list(uncollected)


def _safe_input_audits(
    root: Path, decision: affected.Decision | None
) -> tuple[str, ...] | None:
    if decision is None or decision.baseline == "unresolved":
        return None
    return affected.safe_input_audits(decision.changed, root=root)


def _audit_cases_present(suites: dict, expected: Sequence[str], root: Path) -> bool:
    for named in expected:
        suite = suites.get(_module_suite(named.partition("::")[0], root), {})
        if named not in (suite.get("required_subjects") or ()) or not any(
            _is_case_of(node, named) for node in suite.get("required_ids") or ()
        ):
            return False
    return True


def _audits_hold(
    run: dict[str, Any], root: Path | None = None,
    *, decision: affected.Decision | None = None,
) -> bool:
    """The delivery shape and the source audits of a run's suites.

    Merge preparation and the closure of a covered resolve read the same
    check, so neither can accept a run the other refuses on it.
    """
    from adlc import regression

    resolved_root = root or affected.repository_root()
    try:
        settings = regression.load(resolved_root)
    except StateError:
        return False
    safe_audits = _safe_input_audits(resolved_root, decision)
    expected = list(settings.source_audits["all"] if safe_audits is None else safe_audits)
    if run.get("test_group") in ("adlc", "mixed"):
        expected += list(settings.source_audits["adlc"])
    expected = [
        node
        for node in expected
        if _suite_enabled(
            resolved_root, _module_suite(node.split("::", 1)[0], resolved_root)
        )
    ]
    suites = run.get("suites") or {}
    return (
        isinstance(suites, dict)
        and set(suites) == set(SUITES)
        and all(
            isinstance(value, dict) and "required_subjects" in value
            for value in suites.values()
        )
        and _audit_cases_present(suites, expected, resolved_root)
    )


def _has_full_project_checks(
    root: Path, decision: affected.Decision, run: dict[str, Any]
) -> bool:
    """A saved candidate must cover every applicable opted-in final command.

    A previous delivery can predate the full-suite rule, including when
    no Python cases ran. Preserve genuine prerequisite deferrals.
    """
    required = [
        check for check in _selected_final_checks(root, decision, "reach")
        if check.selection
    ]
    if not required:
        return True
    entries = {c.get("name"): c for c in _configured_check_entries(run)}
    for cfg in required:
        check = _check_from_dict(entries.get(cfg.name, {}))
        if not check.passed or check.command != " ".join(cfg.command):
            return False
        if check.skipped is not None:
            if _carried_check_environment(root, check) is not None:
                continue
            return False
        selection = check.selection or {}
        if (
            selection.get("scope") != "full"
            or not selection.get("selected")
            or _project_selection_unrun(selection)
        ):
            return False
    return True


def has_delivery_policy(
    run: dict[str, Any],
    root: Path | None = None,
    *,
    proved_failures: frozenset[tuple[str, str]] | set[tuple[str, str]] = frozenset(),
    decision: affected.Decision | None = None,
    slug: str | None = None,
    target: str | None = None,
) -> bool:
    """Final evidence proves current project checks, content obligations and audits."""
    if slug is not None and target is not None:
        if decision is None:
            decision, _ = _request(slug, "reach", root, target, predict=False)
        if decision.baseline == "unresolved":
            return False
    if decision is not None and isinstance(run.get("delivery_proof"), dict):
        selection = run["delivery_proof"].get("selection") or {}
        if not isinstance(selection, dict):
            return False
        saved = selection.get("qualified_readers", [])
        if (
            not isinstance(saved, list)
            or not all(isinstance(m, str) for m in saved)
            or saved != sorted(decision.qualified_readers)
        ):
            return False
    resolved_root = root or affected.repository_root()
    if decision is not None and not _has_full_project_checks(resolved_root, decision, run):
        return False
    safe_audits = _safe_input_audits(resolved_root, decision)
    missing_map_units = (
        ()
        if safe_audits is not None or not _suite_uses_reach(resolved_root, "unit")
        else reach.missing_map_unit_modules(resolved_root)
    )
    if missing_map_units:
        proof_selection = (run.get("delivery_proof") or {}).get("selection") or {}
        if run.get("delivery_proof") and proof_selection.get("missing_map_units") != list(missing_map_units):
            return False
        unit = (run.get("suites") or {}).get("unit", {})
        if any(
            module not in unit.get("required_subjects", [])
            or not any(_is_case_of(node, module) for node in unit.get("required_ids", []))
            for module in missing_map_units
        ):
            return False
    suites = run.get("suites") or {}
    fixed_additions = (
        affected.delivery_additions(decision.changed, root=resolved_root)
        if decision is not None
        else {}
    )
    return (
        _audits_hold(run, root, decision=decision)
        and all(
            module in value.get("required_subjects", [])
            and any(_is_case_of(node, module) for node in value.get("required_ids", []))
            for suite, fixed_modules in fixed_additions.items()
            if _suite_enabled(resolved_root, suite)
            for module in fixed_modules
            if not affected.is_slow_case(resolved_root, module)
            for value in [suites.get(suite, {})]
        )
        and all(
            module in value.get("required_subjects", [])
            and any(_is_case_of(node, module) for node in value.get("required_ids", []))
            for module in (decision.qualified_readers if decision is not None else ())
            if _suite_uses_reach(resolved_root, _module_suite(module, resolved_root))
            for value in [suites.get(_module_suite(module, root), {})]
        )
        and has_complete_suite_results(
            suites, proved_failures=proved_failures, root=root
        )
    )


def _module_suite(module: str, root: Path | None = None) -> str:
    tm = affected._test_map(root)
    return "integration" if tm.is_integration_module(module) else "unit"


def pytest_execution_diagnostics(suites: dict[str, Any]) -> list[str]:
    return [
        f"{suite}: {detail}"
        for suite, scope in suites.items()
        if (detail := scope.get("execution_diagnostic"))
    ]


def unfinished_delivery_work(
    suites: dict[str, Any], root: Path | None = None
) -> list[str]:
    """Name required subjects even when collection could not count their cases."""
    lines = []
    for suite, value in suites.items():
        completed = set(value.get("cases", {}))
        missing = sorted(set(value.get("required_ids", [])) - completed)
        missing += list(value.get("missing_required", []))
        missing += list(value.get("unfinished", []))
        if missing:
            sample = _pytest_id_sample(list(dict.fromkeys(missing)), root or Path.cwd())
            lines.append(f"{suite}: unfinished required or started cases: {sample}")
        unknown = _uncollected_modules(value)
        if unknown:
            lines.append(
                f"{suite}: required modules uncollected (case count unknown): {', '.join(unknown)}"
            )
    return lines


def delivery_next_action(
    slug: str,
    suites: dict[str, Any],
    readers: list[str] | None = None,
    *,
    report: Report | None = None,
) -> str:
    """Name the confirmation, the repair, or the repeat that the run needs."""
    report_root = report.root if report is not None else None
    unconfirmed = _unconfirmed_owner_errors(suites, root=report_root)
    if unconfirmed:
        details = "; ".join(dict.fromkeys(detail for _, detail in unconfirmed))
        retry_cmd = f"./adlc merge {slug}"
        if retry_cmd in details:
            return details
        return (
            f"{details}; then run `{retry_cmd}` to confirm the saved "
            "occurrence without repeating its completed retry"
        )
    if _no_linear_flaky_lines(suites) and (report is None or report.scope == "final"):
        return (
            "no Linear team is configured to confirm a flaky-test owner; "
            "repair the intermittent test on the feature branch (or on the "
            f"target branch if proved at base), then run `./adlc merge {slug}` again"
        )
    retry_stops = [
        value["retry_stop"]
        for value in suites.values()
        if isinstance(value, Mapping) and isinstance(value.get("retry_stop"), Mapping)
    ]
    if retry_stops and (report is None or report.scope == "final"):
        subject = (
            "the shared failure"
            if any(stop.get("kind") == "shared-failure" for stop in retry_stops)
            else "the failing tests"
        )
        return (
            f"repair {subject} on the feature branch (or on the target branch if proved at base), "
            f"then run `./adlc merge {slug}` again"
        )
    if (
        report is not None and report.stage == "resolve"
        and report.scope == "debug" and report.feature_reader_modules is not None
        and report.root is not None
    ):
        try:
            ws = state.load(report.root, slug)
            runs, _ = _load_records(_records_path(ws.root, slug))
            required = missing_evidence_requirements(
                ws, (lifecycle.open_run(ws.state) or {}).get("reviews") or [], runs
            )
            supplied = _resolved_test_evidence(ws, required, runs) if required else None
        except (StateError, OSError, ValueError):
            supplied = None
        if supplied is not None:
            return (
                "close the covered missing-test-evidence finding with "
                + "; ".join(supplied)
                + "; verification remains failed; final delivery still requires its own successful evidence"
            )
    repair = ""
    if report is not None and report.stage == "resolve":
        repair = "; record a partial resolve pass with the latest verification run and keep the finding open"
    elif report is not None and report.scope == "final":
        repair = "; repair the cause and prepare the delivery check again"
    if report is not None:
        reason = _unsuccessful_reason(report)
        if reason:
            return reason + repair
    command = (
        f"./adlc merge {slug}"
        if readers is None
        else shlex.join(["./adlc", "verify", slug, "--debug", "--feature", *readers])
    )
    return f"an interruption stopped the run; repeat `{command}`; valid completed cases are retained before unfinished required work runs"


def _unsuccessful_reason(report: Report) -> str | None:
    """The cause that a repeat of the same run cannot remove, or `None` when an
    interruption alone left required work unfinished."""
    result = report.result if report.scope == "debug" else report.final_result
    if result != "incomplete":
        return "verification failed"
    if not report.one_tree or not report.tree_before:
        return "the tested tree is unknown or changed during the attempt"
    if (
        report.selection_base in ("unknown", "unresolved", "")
        or set(report.suites) != set(SUITES)
        or any(
            value.get("status") not in ("bounded", "deferred")
            or value.get("missing_required")
            for value in report.suites.values()
        )
    ):
        return "the required selection is unresolved"
    if any(
        value.get("failures")
        or any(
            case.get("outcome") not in COMPLETED_OUTCOMES
            for case in value.get("cases", {}).values()
        )
        for value in report.suites.values()
    ):
        return "test or phase failures prevent continuation"
    deferred_names = set(kpi.BROWSER_CHECKS) | (
        set(deferred_check_names(report.root)) if report.root is not None else set()
    )
    if not report.checks or any(
        (
            check.skipped
            and check.name not in deferred_names
            and not check.skipped.startswith(NO_INPUT_SKIP_PREFIX)
            and check.skipped != DOCUMENT_ONLY_SKIP
        )
        or (not check.passed and not check.stopped)
        or check.failed_tests
        or check.failed_tests_more
        for check in report.checks
    ):
        return "an execution error prevents completion"
    if any(
        (value.get("stopped") or "").startswith("invalid pytest")
        for value in report.suites.values()
    ):
        return "invalid pytest evidence prevents completion"
    return None


def resolve_suite_scopes(
    root: Path,
    decision: affected.Decision,
    mode: str,
    *,
    respect_config: bool = True,
) -> dict[str, Any]:
    """Freeze one selection before collection or case-result subtraction."""
    selected = {
        "adlc": decision.adlc_selection,
        "unit": decision.unit_selection,
        "integration": decision.selection,
    }
    scopes: dict[str, Any] = {}
    integ_suite = affected.full_suite(root)
    for suite in SUITES:
        suite_selection = (
            _suite_selection(root, suite)
            if respect_config and mode != "full" and decision.selector != "named cases"
            else config.SUITE_SELECTION_REACH
        )
        if suite_selection == "none":
            scopes[suite] = {
                "status": "bounded",
                "reason": f"configured {suite} selection: none",
                "modules": [],
                "ids": [],
                "collection": "pending",
                "execution": "pending",
                "cases": {},
                "pending": [],
            }
            continue
        if suite_selection == "changed-tests":
            members = set(affected.suite_test_modules(root, suite))
            extras = affected.delivery_additions(decision.changed, root=root).get(
                suite, ()
            )
            changed_modules = [
                module
                for module in dict.fromkeys(
                    [
                        *(path for path in decision.changed if path in members),
                        *extras,
                    ]
                )
                if not affected.is_slow_case(root, module)
            ]
            scopes[suite] = {
                "status": "bounded",
                "reason": f"configured {suite} selection: changed-tests",
                "modules": changed_modules,
                "ids": [],
                "collection": "pending",
                "execution": "pending",
                "cases": {},
                "pending": [],
            }
            continue
        answer = selected[suite]
        whole = (
            (suite == "unit" and not decision.narrows_unit)
            or (suite == "integration" and bool(integ_suite) and answer == (integ_suite,))
        )
        problem = (decision.suite_problems or {}).get(suite)
        status = "bounded"
        reason = decision.reason
        if problem:
            status, _, reason = problem.partition(": ")
        elif whole and mode != "full":
            status, reason = (
                "unresolved",
                "the selector supplied no bounded module list",
            )
        modules = list(answer)
        if mode == "full" and (whole or problem):
            modules = affected.suite_test_modules(root, suite)
            status, reason = "bounded", "explicit whole-suite request"
        scopes[suite] = {
            "status": status,
            "reason": reason,
            "modules": modules,
            "ids": [],
            "collection": "pending",
            "execution": "pending",
            "cases": {},
            "pending": [],
        }
    return scopes


def select_changed_test_cases(
    root: Path,
    ids: list[str],
    changed: tuple[str, ...],
    start: str,
    refinements: dict[tuple[str, str], set[str] | None] | None = None,
    *,
    end: str | None = None,
) -> list[str]:
    """Refine isolated test edits; shared inputs keep their module reader bound."""
    inert = affected.inert_checker(root, include_invalidate_on=False)
    relevant = [path for path in changed if not inert(path)]
    if not relevant or not all(
        reach.is_test_module(path, root=root)
        for path in relevant
    ):
        return ids
    if refinements is None:
        refinements = {}
    for path in relevant:
        key = start, path
        if key not in refinements:
            refinements[key] = affected.find_isolated_test_edits(
                root, path, start, end=end
            )
    return [
        node
        for node in ids
        if (
            (start, module := node.split("::", 1)[0]) not in refinements
            or refinements[start, module] is None
            or node.split("::", 1)[1].split("[", 1)[0]
            in (refinements[start, module] or set())
        )
    ]


class PytestCaseEvents:
    """Validate each flushed event once for progress and for completed case evidence."""

    def __init__(self, expected: list[str] | None = None):
        self.expected = set(expected) if expected is not None else None
        self.data: dict[str, Any] = {
            "ids": [],
            "unnarrowed": [],
            "cases": {},
            "collected": False,
            "session": False,
            "valid": True,
            "started": {},
        }
        self.phases: dict[str, dict[str, Any]] = {}
        self.invalid_nodes: set[str] = set()
        self.progress_count = 0
        self.last_event = ""
        self.last_case_phase = ""
        self.offset = 0
        self.pending = b""
        self.collection_error = False

    def read(self, path: Path, *, limit: int | None = None) -> None:
        try:
            with path.open("rb") as stream:
                stream.seek(self.offset)
                chunk = (
                    stream.read()
                    if limit is None
                    else stream.read(max(0, limit - self.offset))
                )
                self.offset = stream.tell()
        except FileNotFoundError:
            return
        except OSError:
            self.data["valid"] = False
            return
        *lines, self.pending = (self.pending + chunk).split(b"\n")
        for line in lines:
            event: Any = None
            try:
                event = json.loads(line)
                self.accept(event)
            except (ValueError, KeyError, TypeError):
                self.data["valid"] = False
                if isinstance(event, dict) and is_valid_node_id(event.get("id")):
                    self.invalid_nodes.add(event["id"])

    def accept(self, event: Any) -> None:
        kind = event["kind"]
        if kind == "execution-profile":
            if (
                "profile" in self.data
                or self.data["session"]
                or not isinstance(event.get("invocation"), str)
                or re.fullmatch(r"p[1-9][0-9]*", event["invocation"]) is None
                or not valid_execution_profile(event.get("profile"))
            ):
                raise ValueError("invalid or repeated execution profile")
            self.data.update(profile=event["profile"], invocation=event["invocation"])
        elif kind == "collection":
            ids, unnarrowed = event["ids"], event.get("unnarrowed", [])
            for value in (ids, unnarrowed):
                if (
                    not isinstance(value, list)
                    or not all(is_valid_node_id(node) for node in value)
                    or len(set(value)) != len(value)
                ):
                    raise ValueError("invalid identifiers")
            if self.expected is not None and (actual := set(ids)) != self.expected:
                # A rejected worker collection is diagnostic data only. It must
                # never certify execution or count as valid recorder progress.
                self.data.setdefault(
                    "collection_mismatch",
                    (sorted(self.expected - actual), len(actual - self.expected)),
                )
                raise ValueError("unexpected collection identifiers")
            if self.data["collected"]:
                if self.data["ids"] != ids or self.data["unnarrowed"] != unnarrowed:
                    raise ValueError("different worker collections")
                return
            self.data.update(ids=ids, unnarrowed=unnarrowed, collected=True)
        elif kind == "configuration-complete":
            if (
                "profile" not in self.data
                or self.data.get("configuration_complete")
                or self.data["collected"]
                or self.data["started"]
                or self.data["session"]
            ):
                raise ValueError("invalid configuration completion")
            self.data["configuration_complete"] = True
        elif kind == "start":
            node, seconds = event["id"], event["seconds"]
            if (
                self.expected is None
                or node not in self.expected
                or node in self.data["started"]
                or node in self.phases
                or isinstance(seconds, bool)
                or not isinstance(seconds, (int, float))
                or not 0 <= seconds < float("inf")
                or self.data["session"]
            ):
                raise ValueError("invalid case start")
            self.data["started"][node] = seconds
        elif kind == "phase":
            node, phase, outcome = event["id"], event["phase"], event["outcome"]
            if "profile" in self.data and event.get("execution_verified") is not True:
                raise ValueError("case runtime does not match execution profile")
            if (
                not is_valid_node_id(node)
                or phase not in {"setup", "call", "teardown"}
                or outcome not in {"passed", "failed", "skipped"}
            ):
                raise ValueError("invalid phase")
            if (
                self.expected is None
                or node not in self.expected
                or phase in self.phases.get(node, {})
            ):
                raise ValueError("unexpected or repeated phase")
            seconds = event["seconds"]
            if (
                isinstance(seconds, bool)
                or not isinstance(seconds, (float, int))
                or not 0 <= seconds < float("inf")
                or not isinstance(event["xfail"], bool)
            ):
                raise ValueError("invalid phase data")
            report = {"outcome": outcome, "xfail": event["xfail"], "seconds": seconds}
            if "external_inputs_verified" in event:
                if type(event["external_inputs_verified"]) is not bool:
                    raise ValueError("invalid external input proof")
                if not event["external_inputs_verified"]:
                    report["external_inputs_verified"] = False
            if "failure" in event:
                if outcome != "failed" or not _valid_failure_report(event["failure"]):
                    raise ValueError("invalid failure report")
                report["failure"] = event["failure"]
            self.phases.setdefault(node, {})[phase] = report
        elif kind == "session":
            if self.data["session"] or type(event["exit"]) is not int:
                raise ValueError("invalid or repeated session")
            self.data.update(session=True, exit=event["exit"])
        elif kind == "collection-error":
            self.data["valid"] = False
            if self.collection_error:
                return
            self.collection_error = True
        else:
            raise ValueError("unknown event")
        self.progress_count += 1
        if kind == "phase":
            self.last_case_phase = f"{event['id']} {event['phase']}"
        self.last_event = self.last_case_phase if kind == "phase" else kind
        if kind != "phase" and self.last_case_phase:
            self.last_event += f"; last case phase: {self.last_case_phase}"

    @staticmethod
    def _case_outcome_from_phases(
        reports: Mapping[str, Mapping[str, Any]],
    ) -> str | None:
        setup, call, teardown = (
            reports.get(phase) for phase in ("setup", "call", "teardown")
        )
        if not setup or not teardown or (setup["outcome"] == "passed" and not call):
            return None
        if setup["outcome"] == "failed" or teardown["outcome"] == "failed":
            return "error"
        if setup["outcome"] == "skipped":
            return "xfailed" if setup["xfail"] else "skipped"
        if teardown["outcome"] == "skipped":
            return "xfailed" if teardown["xfail"] else "skipped"
        if call:
            return (
                ("xfailed" if call["outcome"] == "skipped" else "xpassed")
                if call["xfail"]
                else str(call["outcome"])
            )
        return None

    def completed_summary(self) -> tuple[int, int, int]:
        """Count completed, passed, and non-passing cases from accepted phase events."""
        done = passed = failed = 0
        for node, reports in self.phases.items():
            if node in self.invalid_nodes:
                continue
            outcome = self._case_outcome_from_phases(reports)
            if outcome is None:
                continue
            done += 1
            if outcome == "passed":
                passed += 1
            else:
                failed += 1
        return done, passed, failed

    def result(self, *, allow_empty: bool = False) -> dict[str, Any]:
        result = {**self.data, "cases": {}, "failures": {}}
        for node, reports in self.phases.items():
            if any(p["outcome"] == "failed" for p in reports.values()):
                result["failures"][node] = {
                    "outcome": (
                        "error"
                        if any(
                            p["outcome"] == "failed"
                            for phase, p in reports.items()
                            if phase != "call"
                        )
                        else "failed"
                    ),
                    "phases": reports,
                    "retained": False,
                }
        if self.pending or (not self.offset and not allow_empty):
            result["valid"] = False
        for node, reports in self.phases.items():
            if node in self.invalid_nodes:
                continue
            outcome = self._case_outcome_from_phases(reports)
            if outcome is None:
                continue
            result["cases"][node] = {
                "outcome": outcome,
                "seconds": sum(p["seconds"] for p in reports.values()),
                "phases": reports,
                "retained": False,
                **(
                    {"invocation": self.data["invocation"]}
                    if "invocation" in self.data
                    else {}
                ),
            }
        return result


def valid_execution_profile(profile: Any) -> bool:
    """Accept only the named runtime facts and digests the recorder owns."""
    if not isinstance(profile, dict) or set(profile) != {
        "runtime",
        "options",
        "configuration",
        "plugins",
        "workers",
        "mode",
        "distribution",
        "selection",
        "runner",
    }:
        return False
    runtime = profile["runtime"]
    if (
        not isinstance(runtime, dict)
        or set(runtime)
        != {"implementation", "version", "system", "architecture", "distributions"}
        or not all(isinstance(value, str) and value for value in runtime.values())
    ):
        return False
    if any(
        not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None
        for value in (
            runtime["distributions"],
            profile["options"],
            profile["configuration"],
        )
    ):
        return False
    return (
        type(profile["workers"]) is int
        and profile["workers"] >= 0
        and profile["mode"] == ("parallel" if profile["workers"] else "serial")
        and isinstance(profile["plugins"], list)
        and all(isinstance(plugin, str) and plugin for plugin in profile["plugins"])
        and isinstance(profile["distribution"], str)
        and bool(profile["distribution"])
        and isinstance(profile["selection"], dict)
        and set(profile["selection"]) == {"keyword", "marker"}
        and all(isinstance(value, str) for value in profile["selection"].values())
        and isinstance(profile["runner"], dict)
        and set(profile["runner"]) == {"ENVIRONMENT", "DEBUG"}
        and all(
            value is None or isinstance(value, str)
            for value in profile["runner"].values()
        )
    )


def _conftest_directory(plugin: str) -> str | None:
    """The directory whose tests a conftest plugin serves; None for other plugins.

    The recorder names a conftest by its repository path, or by its module name
    when the path is outside the root; `""` is the root conftest.
    """
    if plugin == "conftest.py" or plugin == "conftest":
        return ""
    if plugin.endswith("/conftest.py"):
        return plugin.removesuffix("/conftest.py")
    if plugin.endswith(".conftest"):
        return plugin.removesuffix(".conftest").replace(".", "/")
    return None


def _is_adlc_pytest_plugin(plugin: str) -> bool:
    """Whether `plugin` identifies ADLC's own standalone pytest plugin."""
    return plugin == "adlc_pytest_plugin" or plugin.startswith("adlc_pytest_plugin.")


def _plugins_for(plugins: list[str], module: str, conftests: bool) -> list[str]:
    """The plugins that can act on the cases of `module`.

    pytest loads a directory's conftest only when it collects that directory,
    so a run of one module lacks the conftest of an unrelated directory that a
    collection of the whole suite loaded. Without `conftests`, no conftest
    remains, the root conftest included, because a run of a sibling test tree
    loads neither and would confirm unrelated cases it did not run. ADLC's own
    standalone plugin is transport plumbing and is excluded unconditionally.
    """
    kept = []
    for plugin in plugins:
        if _is_adlc_pytest_plugin(plugin):
            continue
        directory = _conftest_directory(plugin)
        if directory is None:
            kept.append(plugin)
        elif conftests and (
            not directory or module == directory or module.startswith(directory + "/")
        ):
            kept.append(plugin)
    return sorted(kept)


#: The profile fields that record how a run was scheduled. A case computes
#: the same outcome in a serial and a parallel run, and a run of named cases is
#: serial while a run of modules is parallel, so without this rule a case that
#: passed in one mode ran again in the other. The comparison
#: keeps the interpreter, the installed distributions, the remaining options,
#: the configuration, the plugins, the selection, and the runner variables.
RUN_MODE_FIELDS = ("workers", "mode", "distribution")


def equivalent_execution_profiles(
    original: Any, current: Any, module: str = "", *, conftests: bool = True
) -> bool:
    """Whether two runs used equivalent settings, for the cases of `module`
    when it is named; the run mode is not a setting (`RUN_MODE_FIELDS`).

    A new execution confirms retained cases of modules that it did not run, so
    it cannot hold their directory conftests; that check passes
    `conftests=False`, and the comparison of a case's original run with the
    current collection keeps them.
    """
    if not (valid_execution_profile(original) and valid_execution_profile(current)):
        return False
    original = {k: v for k, v in original.items() if k not in RUN_MODE_FIELDS}
    current = {k: v for k, v in current.items() if k not in RUN_MODE_FIELDS}
    if not module:
        return {
            **original,
            "plugins": sorted(
                plugin
                for plugin in original["plugins"]
                if not _is_adlc_pytest_plugin(plugin)
            ),
        } == {
            **current,
            "plugins": sorted(
                plugin
                for plugin in current["plugins"]
                if not _is_adlc_pytest_plugin(plugin)
            ),
        }
    return {
        **original,
        "plugins": _plugins_for(original["plugins"], module, conftests),
    } == {**current, "plugins": _plugins_for(current["plugins"], module, conftests)}


def _discard_unproved_retention(
    scope: dict[str, Any], collected: dict[str, Any], executed: Any
) -> list[str]:
    """New execution must confirm the settings that certified retained cases.

    Returns the discarded cases, which the caller can collect and run again.
    """
    retained = [
        node
        for node, case in scope["cases"].items()
        if case.get("retained")
        and (module := node.split("::", 1)[0]) in collected
        and not equivalent_execution_profiles(
            collected[module], executed, module, conftests=False
        )
    ]
    for node in retained:
        del scope["cases"][node]
    return retained


def read_pytest_case_events(
    path: Path,
    expected: list[str] | None = None,
    *,
    allow_empty: bool = False,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read completed events; unfinished data cannot supply a passing result."""
    events = PytestCaseEvents(expected)
    events.read(path, limit=limit)
    return events.result(allow_empty=allow_empty)


def _valid_failure_report(failure: Any) -> bool:
    """A recorder report: bounded text and repository-relative locations only."""
    if not isinstance(failure, dict) or set(failure) - {"exception_type", "errno"} != {
        "message",
        "truncated",
        "locations",
    }:
        return False
    if "exception_type" in failure and (
        not isinstance(failure["exception_type"], str)
        or not re.fullmatch(
            r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", failure["exception_type"]
        )
    ):
        return False
    if "errno" in failure and type(failure["errno"]) is not int:
        return False
    message, locations = failure["message"], failure["locations"]
    if (
        not isinstance(message, str)
        or not message
        or "\x00" in message
        or len(message.splitlines()) > MAX_TAIL_LINES
        or len(message.encode("utf-8")) > MAX_TAIL_BYTES
        or not isinstance(failure["truncated"], bool)
        or not isinstance(locations, list)
        or len(locations) > len(FAILURE_LABELS)
    ):
        return False
    labels: set[str] = set()
    for location in locations:
        if not isinstance(location, dict) or set(location) != {"label", "file", "line"}:
            return False
        label, file, line = location["label"], location["file"], location["line"]
        if (
            label not in FAILURE_LABELS
            or label in labels
            or not isinstance(file, str)
            or not file
            or "\n" in file
            or "\x00" in file
            or Path(file).is_absolute()
            or ".." in Path(file).parts
            or not isinstance(line, int)
            or isinstance(line, bool)
            or line < 1
        ):
            return False
        labels.add(label)
    return True


def is_valid_node_id(node: Any) -> bool:
    if not isinstance(node, str) or "::" not in node or "\x00" in node or "\n" in node:
        return False
    module = Path(node.split("::", 1)[0])
    return (
        not module.is_absolute() and ".." not in module.parts and module.suffix == ".py"
    )


def _observable_changes(root: Path, start: str, tree: str) -> list[str]:
    inert = affected.inert_checker(root, include_invalidate_on=False)
    return [
        path
        for path in affected.changed_since(root, start, tree)
        if not inert(path)
    ]


def _cached_source_facts(
    endpoint: Path, cache: list[reach.SourceIndex]
) -> Callable[[bool], reach.SourceIndex]:
    def source_facts(direct_only: bool = False) -> reach.SourceIndex:
        if not cache or (not direct_only and not cache[0].complete):
            previous = cache[0] if cache else None
            cache[:] = [
                reach.source_index(
                    endpoint, direct_only=direct_only, previous=previous
                )
            ]
        return cache[0]

    return source_facts


def _endpoint_readers(
    endpoint: Path,
    paths: list[str],
    source_facts: Callable[[bool], reach.SourceIndex],
    *,
    adlc_only: bool = False,
) -> affected.Decision:
    return affected.resolve_bounded_selection(
        (
            affected.Decision(
                (),
                "ADLC evidence readers",
                (),
                test_group="adlc",
                changed=tuple(paths),
            )
            if adlc_only
            else affected.classify(paths, root=endpoint, source_facts=source_facts)
        ),
        paths,
        root=endpoint,
    )


def _bounded_readers_of_paths(
    root: Path,
    paths: list[str],
    start: str | None = None,
    *,
    adlc_only: bool = False,
    current_index: list[reach.SourceIndex] | None = None,
    current_decision: affected.Decision | None = None,
    prior_changed: Sequence[str] = (),
) -> tuple[affected.Decision, list[str]]:
    root_cache = current_index if current_index is not None else []
    root_source_facts = _cached_source_facts(root, root_cache)
    current = (
        current_decision
        if current_decision is not None
        else _endpoint_readers(root, paths, root_source_facts, adlc_only=adlc_only)
    )
    if start is None or not paths:
        return current, paths
    try:
        with _proof_tree(root, start) as endpoint:
            prior_cache: list[reach.SourceIndex] = []

            def prior_source_facts(direct_only: bool = False) -> reach.SourceIndex:
                if not prior_cache or (not direct_only and not prior_cache[0].complete):
                    base_index = root_source_facts(direct_only)
                    prior_cache[:] = [
                        reach.source_index(
                            endpoint,
                            direct_only=direct_only,
                            previous=base_index,
                            changed=prior_changed,
                        )
                    ]
                return prior_cache[0]

            prior = _endpoint_readers(
                endpoint, paths, prior_source_facts, adlc_only=adlc_only
            )
    except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError):
        return (
            replace(
                current,
                suite_problems={
                    suite: "unresolved: historical reader inputs are unavailable"
                    for suite in SUITES
                },
            ),
            paths,
        )
    return (
        replace(
            current,
            selection=tuple(sorted(set(current.selection) | set(prior.selection))),
            unit_selection=tuple(
                sorted(set(current.unit_selection) | set(prior.unit_selection))
            ),
            adlc_selection=tuple(
                sorted(set(current.adlc_selection) | set(prior.adlc_selection))
            ),
            unit_narrowed=current.narrows_unit and prior.narrows_unit,
            integration_narrowed=current.integration_narrowed
            and prior.integration_narrowed,
            suite_problems={
                **(current.suite_problems or {}),
                **(prior.suite_problems or {}),
            },
        ),
        paths,
    )


def select_bounded_readers_of_change(
    root: Path,
    start: str,
    tree: str,
    *,
    current_index: list[reach.SourceIndex] | None = None,
) -> tuple[affected.Decision, list[str]]:
    """The paths a check can observe that differ between `start` and `tree`,
    and the bounded reader selection for them."""
    return _bounded_readers_of_paths(
        root, _observable_changes(root, start, tree), current_index=current_index
    )


def _feature_base(
    root: Path, origin_run: dict[str, Any] | None, known_trees: dict[str, bool]
) -> str | None:
    """The selection base of the debug run that tested the case; `None` when
    that run is not a debug run with a known base."""
    if not origin_run or origin_run.get("scope") != "debug":
        return None
    base = origin_run.get("selection_base")
    if not isinstance(base, str) or base in ("unknown", "unresolved", ""):
        return None
    if base not in known_trees:
        known_trees[base] = affected.is_tree(root, base)
    return base if known_trees[base] else None


def _retention_change(
    root: Path,
    run: dict[str, Any],
    tree: str,
    invalidations: dict[
        str | tuple[str, str], tuple[affected.Decision, list[str], int]
    ],
    known_trees: dict[str, bool],
    *,
    scope: str,
    feature_change: affected.Decision | None,
    current_invalidations: dict[
        str | tuple[str, str], tuple[affected.Decision, list[str], int, tuple[str, ...]]
    ],
    current_source_index: list[reach.SourceIndex],
    adlc_only: bool = False,
    include_prior: bool = True,
) -> tuple[affected.Decision, list[str], int]:
    origin = run["tree_after"]
    base = (
        _feature_base(root, run, known_trees)
        if scope == "debug" and feature_change is not None
        else None
    )
    key = origin if base is None else (origin, base)
    if adlc_only:
        key = (origin, "adlc:" + (base or ""))
    if key in invalidations:
        return invalidations[key]
    if key in current_invalidations:
        current_decision, counted, uncounted, raw_changed = current_invalidations[key]
    else:
        raw_changed = tuple(affected.changed_since(root, origin, tree))
        inert = affected.inert_checker(root, include_invalidate_on=False)
        paths = [path for path in raw_changed if not inert(path)]
        counted = paths
        if base is not None and feature_change is not None:
            # The feature changed a path from its merge base to the
            # tested tree, or from the current merge base to the current tree.
            feature_paths = set(_observable_changes(root, base, origin)) | set(
                feature_change.changed
            )
            counted = [path for path in paths if path in feature_paths]
        uncounted = len(paths) - len(counted)
        current_decision, _ = _bounded_readers_of_paths(
            root,
            counted,
            adlc_only=adlc_only,
            current_index=current_source_index,
        )
        current_invalidations[key] = (
            current_decision,
            counted,
            uncounted,
            raw_changed,
        )
    if not include_prior or not counted:
        if not counted:
            invalidations[key] = (current_decision, counted, uncounted)
        return current_decision, counted, uncounted
    invalidations[key] = (
        *_bounded_readers_of_paths(
            root,
            counted,
            origin,
            adlc_only=adlc_only,
            current_index=current_source_index,
            current_decision=current_decision,
            prior_changed=raw_changed,
        ),
        uncounted,
    )
    decision, paths, uncounted = invalidations[key]
    return decision, paths, uncounted


class ChangeFacts(Protocol):
    """The working-tree questions that case retention asks.

    `GitChangeFacts` answers them from Git and the files of a checkout; a test
    answers each from data, so the record rules of `retain_completed_case` need
    no repository.
    """

    def is_tree(self, tree: str) -> bool:
        """True when the tested tree still exists."""

    def audit_inputs(self, node: str, tree: str) -> dict[str, str] | None:
        """The content and inventory inputs of a named source audit at `tree`."""

    def inventory_present(self, path: str) -> bool:
        """True when the file of an `inventory:` audit input exists now."""

    def retention_change(
        self,
        run: dict[str, Any],
        tree: str,
        *,
        scope: str,
        feature_change: affected.Decision | None,
        adlc_only: bool,
        include_prior: bool = True,
    ) -> tuple[affected.Decision, list[str], int]:
        """What changed from the tested tree of `run` to `tree`."""

    def source_audits(self) -> dict[str, tuple[str, ...]]:
        """The settings' named source audits."""

    def reads_change(
        self,
        suite: str,
        node: str,
        decision: affected.Decision,
        paths: tuple[str, ...],
        origin: str,
    ) -> bool:
        """True when `paths` reach `node`: its suite is not bounded, or a
        changed case of its bounded module reads them."""


@dataclass
class GitChangeFacts:
    """`ChangeFacts` over a checkout; the caches keep each question lazy and
    asked once per run."""

    root: Path
    invalidations: dict[
        str | tuple[str, str], tuple[affected.Decision, list[str], int]
    ] = field(default_factory=dict)
    current_invalidations: dict[
        str | tuple[str, str], tuple[affected.Decision, list[str], int, tuple[str, ...]]
    ] = field(default_factory=dict)
    current_source_index: list[reach.SourceIndex] = field(default_factory=list)
    known_trees: dict[str, bool] = field(default_factory=dict)
    refinements: dict[tuple[str, str], set[str] | None] = field(default_factory=dict)
    audit_cache: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def is_tree(self, tree: str) -> bool:
        if tree not in self.known_trees:
            self.known_trees[tree] = affected.is_tree(self.root, tree)
        return self.known_trees[tree]

    def audit_inputs(self, node: str, tree: str) -> dict[str, str] | None:
        return affected.audit_inputs(self.root, node, tree)

    def inventory_present(self, path: str) -> bool:
        return (self.root / path).is_file()

    def retention_change(
        self,
        run: dict[str, Any],
        tree: str,
        *,
        scope: str,
        feature_change: affected.Decision | None,
        adlc_only: bool,
        include_prior: bool = True,
    ) -> tuple[affected.Decision, list[str], int]:
        return _retention_change(
            self.root,
            run,
            tree,
            self.invalidations,
            self.known_trees,
            scope=scope,
            feature_change=feature_change,
            adlc_only=adlc_only,
            current_invalidations=self.current_invalidations,
            current_source_index=self.current_source_index,
            include_prior=include_prior,
        )

    def source_audits(self) -> dict[str, tuple[str, ...]]:
        if not self.audit_cache:
            # Settings validation inventories the suites. Keep that work once
            # per checked request instead of once per retained case.
            from adlc import regression

            self.audit_cache.update(regression.load(self.root).source_audits)
        return self.audit_cache

    def reads_change(
        self,
        suite: str,
        node: str,
        decision: affected.Decision,
        paths: tuple[str, ...],
        origin: str,
    ) -> bool:
        suite_scope = resolve_suite_scopes(
            self.root, decision, "reach", respect_config=False
        )[suite]
        if suite_scope["status"] != "bounded":
            return True
        module = node.split("::", 1)[0]
        return module in suite_scope["modules"] and node in select_changed_test_cases(
            self.root, [node], paths, origin, self.refinements
        )


def retain_completed_case(
    facts: ChangeFacts,
    suite: str,
    node: str,
    runs: list[dict[str, Any]],
    tree: str,
    scope: str = "final",
    feature_change: affected.Decision | None = None,
    current_profile: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Reassess each original tested tree, including passes from failed checks.

    Debug and final outcomes share the same original execution proof. Base
    outcomes never supply current execution evidence, and the scope `none` of
    a forced named debug run retains nothing. A run whose processes had a
    variable that `--env` set neither supplies nor blocks an outcome: a run
    without the variable did not repeat it.
    A `--debug --feature` run gives its `feature_change`: a case that an earlier
    feature run tested then loses its outcome only to a path that the feature
    changed, so work merged from the default branch does not count.
    """
    for run in reversed(runs):
        eligible = (
            scope not in ("base", "none")
            and run.get("scope") in ("debug", "final")
            and not run.get("environment")
        )
        if eligible:
            latest = run.get("suites", {}).get(suite, {})
            failure = latest.get("cases", {}).get(node) or latest.get(
                "failures", {}
            ).get(node)
            if (
                (
                    failure
                    and case_outcome(
                        node, failure, root=getattr(facts, "root", None)
                    )
                    in ("failed", "error", "incomplete")
                    and not (
                        scope == "final"
                        and run.get("scope") == "final"
                        and retry_passed(
                            node, failure, root=getattr(facts, "root", None)
                        )
                        and case_outcome(
                            node, failure, root=getattr(facts, "root", None)
                        )
                        == "incomplete"
                    )
                )
                or node in latest.get("unfinished", [])
                or (
                    node in latest.get("started", {})
                    and node not in latest.get("cases", {})
                )
            ):
                return None
        if (
            not eligible
            or run.get("tree_before") != run.get("tree_after")
            or run.get("tree_after") == "unknown"
        ):
            continue
        value = run.get("suites", {}).get(suite, {}).get("cases", {}).get(node)
        if not value:
            continue
        flaky = (
            scope == "final"
            and run.get("scope") == "final"
            and retry_passed(node, value, root=getattr(facts, "root", None))
            and case_outcome(node, value, root=getattr(facts, "root", None))
            in ("flaky", "incomplete")
        )
        if value.get("outcome") not in COMPLETED_OUTCOMES and not flaky:
            return None
        origin_run = next(
            (r for r in runs if r.get("seq") == value.get("origin_run")), None
        )
        invocation = value.get("invocation")
        if (
            not origin_run
            or origin_run.get("scope") not in ("debug", "final")
            or origin_run.get("environment")
            or not isinstance(invocation, str)
        ):
            return None
        original = (
            origin_run.get("suites", {}).get(suite, {}).get("cases", {}).get(node, {})
        )
        if flaky and (
            not retry_passed(node, original, root=getattr(facts, "root", None))
            or original.get("attempts") != value.get("attempts")
        ):
            return None
        profiles = origin_run.get("execution_profiles")
        if not isinstance(profiles, dict):
            return None
        profile = profiles.get(invocation)
        if (
            original.get("invocation") != invocation
            or original.get("outcome") != value.get("outcome")
            or original.get("retained")
            or original.get("origin_tree") != value.get("origin_tree")
            or origin_run.get("tree_before") != origin_run.get("tree_after")
            or origin_run.get("tree_after") != value.get("origin_tree")
            or node not in origin_run.get("suites", {}).get(suite, {}).get("ids", [])
            or not equivalent_execution_profiles(
                profile, current_profile, node.split("::", 1)[0]
            )
        ):
            return None
        phases = PytestCaseEvents([node])
        effective = (
            original["attempts"][-1]
            if flaky and retry_passed(node, original, root=getattr(facts, "root", None))
            else original
        )
        try:
            for phase, report in effective.get("phases", {}).items():
                if report.get("external_inputs_verified") is False:
                    return None
                phases.accept({"kind": "phase", "id": node, "phase": phase, **report})
        except (ValueError, KeyError, TypeError):
            return None
        if phases.result(allow_empty=True)["cases"].get(node, {}).get(
            "outcome"
        ) != effective.get("outcome"):
            return None
        origin = value.get("origin_tree", "unknown")
        if origin == "unknown" or tree == "unknown":
            continue
        if not facts.is_tree(origin):
            continue
        if origin != tree:
            current_decision, paths, _ = facts.retention_change(
                origin_run,
                tree,
                scope=scope,
                feature_change=feature_change,
                adlc_only=suite == "adlc",
                include_prior=False,
            )
            if paths:
                audits = facts.source_audits()
                shared = any(_is_case_of(node, named) for named in audits["all"])
                refusal = any(_is_case_of(node, named) for named in audits["adlc"])
                package_scans = affected._test_map(
                    getattr(facts, "root", None)
                ).package_scans
                if shared or refusal or node in package_scans:
                    before = facts.audit_inputs(node, origin)
                    after = facts.audit_inputs(node, tree)
                    if before is None or before != after:
                        return None
                    return {**value, "retained": True}
            if paths and facts.reads_change(
                suite, node, current_decision, tuple(paths), origin
            ):
                return None
            if paths:
                decision, paths, _ = facts.retention_change(
                    origin_run,
                    tree,
                    scope=scope,
                    feature_change=feature_change,
                    adlc_only=suite == "adlc",
                    include_prior=True,
                )
                if facts.reads_change(suite, node, decision, tuple(paths), origin):
                    return None
        return {**value, "retained": True}
    return None


@dataclass(frozen=True)
class SuiteCases:
    """The cases that collection found in one suite."""

    ids: tuple[str, ...]
    complete: bool
    profiles: Mapping[str, dict[str, Any] | None]  # collection profile per module


@dataclass(frozen=True)
class CaseChange:
    """The current tree and the change that earlier outcomes meet."""

    tree: str
    retain_from: str
    feature_change: affected.Decision | None
    facts: ChangeFacts


@dataclass(frozen=True)
class CaseDecision:
    """Per suite, the retained outcomes and the cases left to run; `waits` is
    true when a suite with complete collection has a case left to run."""

    retained: dict[str, dict[str, dict[str, Any]]]
    pending: dict[str, list[str]]
    waits: bool


@config.selection_inputs()
def decide_cases(
    collected: Mapping[str, SuiteCases],
    runs: list[dict[str, Any]],
    change: CaseChange,
) -> CaseDecision:
    """Decide what earlier records retain and what must run, from data alone.

    `retain_completed_case` owns every record rule; the change facts answer the
    questions about the working tree. This function starts no process.
    """
    retained: dict[str, dict[str, dict[str, Any]]] = {}
    pending: dict[str, list[str]] = {}
    for suite, cases in collected.items():
        retained[suite] = {}
        for node in cases.ids:
            outcome = retain_completed_case(
                change.facts,
                suite,
                node,
                runs,
                change.tree,
                scope=change.retain_from,
                feature_change=change.feature_change,
                current_profile=cases.profiles.get(node.split("::", 1)[0]),
            )
            if outcome:
                retained[suite][node] = outcome
        pending[suite] = [node for node in cases.ids if node not in retained[suite]]
    waits = any(cases.complete and pending[suite] for suite, cases in collected.items())
    return CaseDecision(retained, pending, waits)


def _is_case_of(node: str, named: str) -> bool:
    """True when collected `node` is the named case, a parameter case of the
    named function, or a method of the named class."""
    return node == named or node.startswith((named + "[", named + "::"))


@dataclass
class PreparedCases:
    decision: affected.Decision
    scopes: dict[str, Any]
    additions: dict[str, list[str]]
    settings: regression.Settings | None
    tree: str
    facts: GitChangeFacts
    prerequisite_results: dict = field(default_factory=dict)
    retained_result: tuple[dict[str, Any], str, list[Check]] | None = None
    retention_profiles: dict[tuple[str, str], dict[str, Any]] = field(
        default_factory=dict
    )
    selection: dict[str, str] = field(default_factory=dict)
    subjects: tuple[dict[str, list[str]], dict[str, set[str]]] | None = None


@config.selection_inputs()
def prepare_selected_cases(
    root: Path,
    slug: str,
    decision: affected.Decision,
    runs: list[dict[str, Any]],
    mode: str,
    *,
    retain_from: str = "final",
    delivery_shape: bool = False,
    cases: dict[str, list[str]] | None = None,
    readers: dict[str, list[str]] | None = None,
    keyword: str | None = None,
    marker: str | None = None,
    tier: str = "ordinary",
) -> PreparedCases:
    """Resolve scopes and prepare immutable reader comparisons before admission."""
    cases = cases or {}
    readers = readers or {}
    scopes = resolve_suite_scopes(root, decision, mode)
    if decision.baseline == "unresolved":
        for scope in scopes.values():
            scope.update(
                status="unresolved",
                reason="resolve the feature baseline and merge target before collection",
            )
    # The required modules of each suite in a delivery-shaped run.
    additions: dict[str, list[str]] = {}
    settings = None
    facts = GitChangeFacts(root)
    tree = affected.tree_hash(root, slug)
    index = decision.index_for(root, tree)
    if index is not None:
        facts.current_source_index.append(index)
    if (
        mode == "reach"
        and (retain_from == "final" or delivery_shape)
        and decision.baseline != "unresolved"
    ):
        # Imported at the call: `regression` imports this module for the
        # batch run.
        from adlc import regression

        settings = regression.load(root)
        safe_audits = _safe_input_audits(root, decision)
        # Retention must recognize every registered audit, including an
        # unrelated one that a previous failure makes mandatory again.
        facts.audit_cache.update(settings.source_audits)
        if safe_audits is not None:
            settings = replace(settings, source_audits={**settings.source_audits, "all": safe_audits})
        fixed = affected.delivery_additions(decision.changed, root=root)
        for suite, scope in scopes.items():
            members = set(affected.suite_test_modules(root, suite))
            suite_selection = _suite_selection(root, suite)
            if suite_selection == "none":
                additions[suite] = list(dict.fromkeys(readers.get(suite, ())))
                scope["modules"] = list(additions[suite])
                continue
            if suite_selection == "changed-tests":
                additions[suite] = list(
                    dict.fromkeys(
                        [
                            *(path for path in decision.changed if path in members),
                            *readers.get(suite, ()),
                            *fixed.get(suite, ()),
                        ]
                    )
                )
                scope["modules"] = list(additions[suite])
                continue
            smoke = (
                settings.smoke.get(suite, ())
                if safe_audits is None and suite in SMOKE_SUITES[decision.test_group]
                else ()
            )
            additions[suite] = list(
                dict.fromkeys(
                    [
                        *(path for path in decision.changed if path in members),
                        *readers.get(suite, ()),
                        *fixed.get(suite, ()),
                        *smoke,
                        *(reach.missing_map_unit_modules(root) if suite == "unit" and safe_audits is None else ()),
                    ]
                )
            )
            # The check runs required work only: no other reader of the
            # change joins the modules, whatever the selection names.
            if scope["status"] == "bounded":
                scope["modules"] = list(additions[suite])
            else:
                # A suite with a path no rule can answer for still runs its
                # required modules; the batch run owns its other readers.
                _defer(
                    scope,
                    f"{scope['status']}: {scope['reason']}",
                    _deferring_paths(decision, suite, scope["status"], root=root),
                    list(additions[suite]),
                )
            if retain_from == "final" or delivery_shape:
                # Readiness and retention preparation see the same required
                # reader modules the scheduler will require.
                scope["modules"] = list(
                    dict.fromkeys(
                        [
                            *scope["modules"],
                            *(
                                m
                                for m in decision.qualified_readers
                                if _module_suite(m, root) == suite
                                and not affected.is_slow_case(root, m, index=index)
                            ),
                        ]
                    )
                )
    # Share immutable-tree and module comparisons across cases, only for this run.
    prepared = PreparedCases(
        decision, scopes, additions, settings, tree, facts
    )
    prepared.selection = {
        "keyword": keyword or "",
        "marker": marker_expression(marker, tier),
    }
    prepared.retention_profiles = _retention_profiles(
        root, prepared, runs, cases, retain_from, delivery_shape
    )
    return prepared


def _retention_profiles(
    root: Path,
    prepared: PreparedCases,
    runs: list[dict[str, Any]],
    cases: dict[str, list[str]],
    retain_from: str,
    delivery_shape: bool,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Compare potentially reusable work through the ordinary retention assessor.

    Profiles remain conditional on current collection. A duplicate proof changes
    no pending work when its execution settings are equivalent. A run with
    `environment` is skipped as the assessor skips it, so it hides no earlier
    eligible pass.
    """
    profiles: dict[tuple[str, str], dict[str, Any]] = {}
    if retain_from in ("base", "none"):
        return profiles
    runtime = _runtime_profile_reader(root)()
    selected_modules = {
        module for scope in prepared.scopes.values() for module in scope["modules"]
    }
    if prepared.settings is not None:
        for nodes in prepared.settings.source_audits.values():
            for node in nodes:
                module = node.split("::", 1)[0]
                if _suite_enabled(root, _module_suite(module, root)):
                    selected_modules.add(module)
    by_sequence = {run.get("seq"): run for run in runs}
    visited: set[tuple[str, str]] = set()
    for run in reversed(runs):
        if run.get("scope") not in ("debug", "final") or run.get("environment"):
            continue
        for suite, value in run.get("suites", {}).items():
            for node, case in value.get("cases", {}).items():
                if (
                    node.split("::", 1)[0] not in selected_modules
                    or (suite, node) in visited
                ):
                    continue
                if cases.get(suite) and not any(
                    node.split("::", 1)[0] == named or _is_case_of(node, named)
                    for named in cases[suite]
                ):
                    continue
                visited.add((suite, node))
                original = by_sequence.get(case.get("origin_run"), {})
                profile = original.get("execution_profiles", {}).get(
                    case.get("invocation")
                )
                if (
                    not valid_execution_profile(profile)
                    or profile["runtime"] != runtime
                    or profile["selection"] != prepared.selection
                ):
                    continue
                # Warm the same assessment used after collection. No prepared
                # outcome certifies retention; current collection still does.
                retained = retain_completed_case(
                    prepared.facts,
                    suite,
                    node,
                    runs,
                    prepared.tree,
                    scope=retain_from,
                    feature_change=(
                        prepared.decision
                        if delivery_shape
                        or prepared.decision.selector == CHANGE_SELECTOR
                        else None
                    ),
                    current_profile=profile,
                )
                if retained is not None:
                    profiles[(suite, node)] = profile
    return profiles


def _pytest_configuration(root: Path, suite: str) -> Path | None:
    """The explicit override or nearest applicable configuration for each test tree."""
    cfg = config.load_config(root).pytest_suites.get(suite)
    if cfg is not None and cfg.config_file:
        return root / cfg.config_file
    tm = config.load_test_map(root)
    configurations: set[Path | None] = set()
    modules = [
        module for module in reach.application_test_modules(root)
        if tm.is_integration_module(module) == (suite == "integration")
    ]
    for module in modules:
        directory = (root / module).parent
        found = None
        while directory.is_relative_to(root):
            for name in ("pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg"):
                candidate = directory / name
                if not candidate.is_file():
                    continue
                text = candidate.read_text(encoding="utf-8")
                applicable = (
                    name in {"pytest.ini", ".pytest.ini"}
                    or (name == "pyproject.toml" and ("[tool.pytest.ini_options]" in text or "[tool.pytest]" in text))
                    or (name == "tox.ini" and "[pytest]" in text)
                    or (name == "setup.cfg" and "[tool:pytest]" in text)
                )
                if applicable:
                    found = candidate
                    break
            if found is not None or directory == root:
                break
            directory = directory.parent
        configurations.add(found)
    if len(configurations) > 1:
        raise StateError(
            f"the {suite} test trees use incompatible pytest configurations",
            f"set checks.pytest.{suite}.config_file to the intended configuration",
        )
    return next(iter(configurations), None)


def suite_python(root: Path, *, configured: str | None = None) -> str:
    """Return the checkout's suite Python (configured relative path, defaulting
    to `root/.venv/bin/python`).

    ADLC runs in its own `pyyaml`-only environment, so probing or executing
    product/suite tests through ADLC's `sys.executable` would either crash on
    missing test dependencies or fingerprint the wrong interpreter. Fail
    closed when the configured interpreter is absent or non-executable, checking
    `VENV_BIN/python` only when a disposable `--base` worktree explicitly
    points `VENV_BIN` at the owning checkout's `.venv/bin`.
    """
    rel = configured or config.DEFAULT_PYTEST_PYTHON
    python = root / rel
    if python.is_file() and os.access(python, os.X_OK):
        return str(python)
    venv_bin = os.environ.get("VENV_BIN", "").strip()
    if venv_bin:
        candidate = Path(venv_bin) / "python"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise StateError(
        f"the suite Python interpreter is missing or not executable: {python}",
        f"create the repository virtual environment at {rel} and run again",
    )


def _pytest_plugin_path(root: Path) -> Path:
    """Resolve `adlc_pytest_plugin.py`, preferring materialized share with bundled fallback."""
    materialized = (
        root
        / ".adlc"
        / "local"
        / "share"
        / "adlc"
        / "pytest_plugin"
        / "adlc_pytest_plugin.py"
    )
    if materialized.is_file():
        return materialized.resolve()
    try:
        return resources.pytest_plugin_path()
    except FileNotFoundError as error:
        raise StateError(
            str(error),
            "run `./adlc sync` to materialize .adlc/local/share/adlc/pytest_plugin/",
        ) from None


@functools.lru_cache(maxsize=8)
def _runtime_profile_for(python: str, plugin_path: str, cwd: str) -> dict[str, str]:
    """Read `runtime_profile()` from `adlc_pytest_plugin.py --runtime-profile` under `python`."""
    try:
        result = subprocess.run(
            [python, plugin_path, "--runtime-profile"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise StateError(
            f"failed to probe suite runtime profile with {python}: {error}",
            "verify that .venv/bin/python can execute adlc_pytest_plugin.py --runtime-profile",
        ) from None
    if result.returncode != 0 or not result.stdout.strip():
        detail = (result.stderr or result.stdout).strip()
        raise StateError(
            f"suite runtime profile probe failed (exit {result.returncode}): {detail}",
            "verify that .venv/bin/python can run adlc_pytest_plugin.py --runtime-profile",
        )
    try:
        parsed = json.loads(result.stdout.strip().splitlines()[-1])
    except ValueError as error:
        raise StateError(
            f"suite runtime profile probe returned invalid JSON: {error}",
            "verify adlc_pytest_plugin.py --runtime-profile prints valid JSON",
        ) from None
    if not isinstance(parsed, dict):
        raise StateError(
            "suite runtime profile probe returned a non-mapping value",
            "verify adlc_pytest_plugin.py --runtime-profile returns a JSON object",
        )
    return {str(k): str(v) for k, v in parsed.items()}


def _runtime_profile_reader(root: Path | None = None) -> Callable[[], dict[str, str]]:
    """Return a zero-arg callable that probes `runtime_profile()` under `suite_python(root)`."""
    checkout = resolve_repo_root() if root is None else root
    python = suite_python(checkout)
    plugin = _pytest_plugin_path(checkout)
    resolved_plugin = str(plugin.resolve())
    resolved_cwd = str(checkout.resolve())
    return lambda: _runtime_profile_for(python, resolved_plugin, resolved_cwd)


def _filter_pytest_plugins_env(value: str) -> str:
    kept = [
        part.strip()
        for part in value.split(",")
        if part.strip() and part.strip() != "adlc_pytest_plugin"
    ]
    return ",".join(kept)


def _filter_pytest_addopts_env(value: str) -> str:
    try:
        tokens = shlex.split(value)
    except ValueError:
        tokens = value.split()
    kept: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if (
            token == "-p"
            and index + 1 < len(tokens)
            and tokens[index + 1] == "adlc_pytest_plugin"
        ):
            index += 2
            continue
        if token in ("-padlc_pytest_plugin", "-p=adlc_pytest_plugin"):
            index += 1
            continue
        kept.append(token)
        index += 1
    return shlex.join(kept) if kept else ""


def _filter_pythonpath_env(value: str, plugin_dirs: set[Path]) -> str:
    kept: list[str] = []
    for entry in value.split(os.pathsep):
        if not entry:
            continue
        try:
            resolved = Path(entry).resolve()
        except OSError:
            resolved = None
        if resolved is not None and resolved in plugin_dirs:
            continue
        kept.append(entry)
    return os.pathsep.join(kept)


def _normalized_execution_environment(
    root: Path, environ: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Extract execution-relevant env vars with ADLC plugin attachment filtered out."""
    source = os.environ if environ is None else environ
    plugin_dirs = {
        (root / ".adlc" / "local" / "share" / "adlc" / "pytest_plugin").resolve(),
        _pytest_plugin_path(root).parent.resolve(),
    }
    normalized: dict[str, str] = {}
    for key in (
        "PYTEST_WORKERS",
        "PYTEST_EXTRA_ARGS",
        "CASE_WORKERS",
        "CASE_EXTRA_ARGS",
        "PYTEST_ADDOPTS",
        "PYTEST_PLUGINS",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD",
        "PYTEST_XDIST_AUTO_NUM_WORKERS",
        "PYTHONPATH",
        "PYTHONHASHSEED",
    ):
        if key not in source:
            continue
        value = source[key]
        if key == "PYTEST_PLUGINS":
            filtered = _filter_pytest_plugins_env(value)
            if filtered:
                normalized[key] = filtered
        elif key == "PYTEST_ADDOPTS":
            filtered = _filter_pytest_addopts_env(value)
            if filtered:
                normalized[key] = filtered
        elif key == "PYTHONPATH":
            filtered = _filter_pythonpath_env(value, plugin_dirs)
            if filtered:
                normalized[key] = filtered
        else:
            normalized[key] = value
    return normalized


def _execution_settings(root: Path) -> str:
    """Identify settings outside the source tree without starting pytest.

    The same process compares its settings before and after queuing.
    A host name can change during the wait without affecting execution.
    """
    python = suite_python(root)
    return _fingerprint(
        {
            "runtime": _runtime_profile_reader(root)(),
            "python": python,
            "environment": _normalized_execution_environment(root),
        }
    )


def run_selected_cases(
    root: Path,
    slug: str,
    decision: affected.Decision,
    runs: list[dict[str, Any]],
    mode: str,
    *,
    retain_from: str = "final",
    cases: dict[str, list[str]] | None = None,
    keyword: str | None = None,
    marker: str | None = None,
    tier: str = "ordinary",
    continue_after_failure: bool = False,
    echo: TextIO | None = None,
    delivery_shape: bool = False,
    readers: dict[str, list[str]] | None = None,
    frontend_tests: bool = False,
    browser_tests: bool = False,
    prepared: PreparedCases | None = None,
    execute: bool = True,
    environment: dict[str, str] | None = None,
    record_reach: bool = False,
) -> tuple[dict[str, Any], str, list[Check]]:
    """Collect the complete required selection before executing any selected case.

    `retain_from` is the scope of the earlier runs whose outcomes can be
    retained: `final`, `debug`, or `base` and `none`, which retain nothing. A
    debug run names `cases` per suite, node IDs and module paths,
    which pytest receives as its arguments in place of the modules and executes
    serially when they are node IDs only, and can narrow the selection with a
    `keyword` or `marker` expression. The narrow applies to
    collection and to execution alike, so the collected identifiers are the
    narrowed set and one execution check serves a debug run and a final run.
    The named cases execute in the written order: the cases of each named
    entry, in collection order, before the cases of the next entry.

    `tier` is `ordinary`, which deselects the opt-in slow tier, or `slow`,
    which selects that tier alone (`CASE_TIERS`).

    `environment` holds the variables that `--env` set; every request of the
    run carries them, so collection and execution see the same settings, and
    only the pytest process receives them (`_build_pytest_invocation`).

    A final run in the `reach` mode is the delivery check. Each suite runs its
    required selection to completion: the changed test modules, the smoke set
    of the regression settings, the named source audits, the qualified
    readers of changed content, and earlier failures. No other reader runs,
    and no time limit stops the run; unresolved paths and runner inputs keep
    their separate deferral reasons.

    The delivery check stops at the first suite whose collection or execution
    is unsuccessful, because one failure already blocks the delivery. The
    batch run (`regression.run`) sets `continue_after_failure`: every suite
    whose collection completed is executed, so one run names every failure it
    can reach, and a suite that is not executed stays incomplete.

    `echo` receives each suite command, named by its suite, and the command's
    output as it arrives (`run_check`).

    `delivery_shape` gives a debug run the delivery check's selection, and
    `readers` adds whole test modules to it per suite (`run_debug_cases`).

    With `execute` false the run collects and retains but starts no process
    that executes a case: the first invocation that would raises
    `ExecutionRequired` before it writes a request. A selection whose cases
    all have retained evidence then returns as it does with `execute` true.
    """
    cases = cases or {}
    readers = readers or {}
    prepared = prepared or prepare_selected_cases(
        root,
        slug,
        decision,
        runs,
        mode,
        retain_from=retain_from,
        delivery_shape=delivery_shape,
        cases=cases,
        readers=readers,
        keyword=keyword,
        marker=marker,
        tier=tier,
    )
    scopes, additions, settings, tree = (
        prepared.scopes,
        prepared.additions,
        prepared.settings,
        prepared.tree,
    )
    if prepared.retained_result is not None:
        suites, result, checks = prepared.retained_result
        retained_context = _build_check_selection_context(
            decision,
            selection_mode=mode,
            purpose="delivery" if retain_from == "final" else "before-delivery",
            selection_base=decision.baseline,
            tree=tree,
            root=root,
            slug=slug,
        )
        if frontend_tests:
            checks.extend(
                _run_command_checks(
                    root,
                    _selected_final_checks(root, decision, mode, deferred=False),
                    owned=True,
                    prerequisite_results=prepared.prerequisite_results,
                    selection_context=retained_context,
                )
            )
        if browser_tests and all(check.passed for check in checks):
            checks.extend(
                run_browser_suites(
                    root,
                    decision,
                    mode,
                    purpose=retained_context.purpose,
                    owned=True,
                    prerequisite_results=prepared.prerequisite_results,
                    selection_base=decision.baseline,
                    tree=tree,
                    slug=slug,
                )
            )
        return suites, result if all(check.passed for check in checks) else "failed", checks
    facts = prepared.facts
    refinements = facts.refinements
    checks: list[Check] = []
    reasons = [
        f"{suite}: {scope['status']}: {scope['reason']}"
        for suite, scope in scopes.items()
        if scope["status"] not in ("bounded", "deferred")
    ]
    if reasons:
        return (
            scopes,
            "incomplete",
            [
                Check(
                    "tests",
                    _TESTS_COMMAND,
                    returncode=None,
                    skipped="; ".join(reasons),
                    generated=True,
                )
            ],
        )
    # The stack may have stopped while the request waited for the lock.
    if slug and execute:
        for suite, scope in scopes.items():
            if scope["modules"] and (check := _readiness_check(root, suite)):
                return scopes, "incomplete", [check]
    with tempfile.TemporaryDirectory(prefix="adlc-cases-") as temporary:
        directory = Path(temporary)
        invocation_number = 0
        collection_profiles: dict[str, Any] = {}
        # Worker startup costs more than a handful of named cases.
        serial = _names_cases_only(cases)

        def invoke(
            suite: str,
            ids: list[str] | None,
            collect: bool,
            modules: list[str] | None = None,
            *,
            wall_seconds: float | None = None,
            operation: str | None = None,
            progress_stream: TextIO | None = None,
        ) -> tuple[Check, dict[str, Any]]:
            nonlocal invocation_number
            if not collect and not execute:
                raise ExecutionRequired
            invocation_number += 1
            request, events = directory / "request.json", directory / "events.jsonl"
            # Each invocation writes the request again, and a reader of the
            # directory must not meet the file empty.
            payload: dict[str, Any] = {
                "suite": suite,
                "invocation": f"p{invocation_number}",
                "root": str(root),
                "modules": (
                    modules if modules is not None else scopes[suite]["modules"]
                ),
                "cases": cases.get(suite),
                "keyword": keyword,
                "marker": marker,
                "tier": tier,
                "ids": ids,
                "collect": collect,
                "ordered": serial,
                "events": str(events),
                "environment": environment,
            }
            if record_reach and not collect:
                payload["record_reach"] = True
                payload["source_trees"] = list(config.load_test_map(root).source_trees)
            workspace.write_text_atomically(request, json.dumps(payload))
            built = _build_pytest_invocation(root, payload, request)
            if built is None:
                return (
                    Check(
                        "collection" if collect else "tests",
                        _TESTS_COMMAND,
                        returncode=2,
                        generated=True,
                    ),
                    read_pytest_case_events(events),
                )
            command, child_env = built
            name = "collection" if collect else "tests"
            # A command that never starts writes no events, and the earlier
            # suite's file must not read as its own.
            events.unlink(missing_ok=True)
            if echo is not None:
                echo.write(f"{suite} {name}: {' '.join(command)}\n")
                echo.flush()
            invocation_began = time.monotonic()
            try:
                check = run_check(
                    name,
                    command,
                    root,
                    echo=echo,
                    events_path=events,
                    suite=suite,
                    expected=ids,
                    env=child_env,
                    wall_seconds=wall_seconds,
                    operation=operation,
                    progress_stream=progress_stream,
                )
                check.generated = True
            except KeyboardInterrupt:
                if not heavy_run.stopping():
                    raise
                # After a termination signal `heavy_run.start` starts no
                # command: this suite stays unfinished, and the caller keeps
                # the outcomes of the earlier ones. The batch run records them.
                check = Check(
                    name,
                    " ".join(command),
                    returncode=None,
                    skipped="a termination signal stopped the run first",
                    stopped="a termination signal stopped the run first",
                    generated=True,
                )
            evidence = read_pytest_case_events(events, ids)
            if check.signal_events_limit is not None:
                prefix = read_pytest_case_events(
                    events, ids, limit=check.signal_events_limit
                )
                # Cleanup may reveal failures, but cannot complete a case that
                # was still active at the first handled signal.
                evidence["cases"] = prefix["cases"]
            if ids is not None:
                action = operation or "execution"
                if mismatch := evidence.get("collection_mismatch"):
                    missing, extra = mismatch
                    sample = (
                        f" Missing IDs: {_pytest_id_sample(missing, root)}." if missing else ""
                    )
                    scopes[suite]["execution_diagnostic"] = (
                        f"pytest {action} collection mismatch ({len(ids)} requested, "
                        f"{len(ids) - len(missing) + extra} collected, "
                        f"{len(missing)} missing, {extra} unexpected).{sample} "
                        "Compare collection in the execution modules with the original selection."
                    )
                elif evidence["collected"] and (check.stopped or not evidence["session"]):
                    scopes[suite]["execution_diagnostic"] = (
                        f"pytest {action} stopped after collection matched the request "
                        f"({len(ids)} collected)."
                    )
            scopes[suite].setdefault("requests", {})[f"p{invocation_number}"] = {
                "suite": suite,
                "modules": modules if modules is not None else scopes[suite]["modules"],
                "cases": cases.get(suite),
                "keyword": keyword,
                "marker": marker,
                "ids": ids,
                "collect": collect,
                "ordered": serial,
                "collected_ids": evidence["ids"],
                "elapsed_seconds": time.monotonic() - invocation_began,
                "complete": (
                    check.stopped is None
                    and evidence["valid"]
                    and evidence["session"]
                    and evidence.get("exit") in (0, 1, 5)
                ),
            }
            if evidence["valid"] and evidence.get("profile") is not None:
                scopes[suite].setdefault("execution_profiles", {})[
                    evidence["invocation"]
                ] = evidence["profile"]
            return check, evidence

        if settings is not None:
            return _run_delivery_cases(
                root,
                decision,
                scopes,
                additions,
                readers,
                prepared.subjects or _required_delivery_subjects(
                    root, decision, scopes, additions, settings.source_audits,
                    runs, retain_from, delivery_shape=True,
                ),
                runs,
                tree,
                retain_from,
                facts,
                decision if delivery_shape and retain_from == "debug" else None,
                invoke,
                checks,
                frontend_tests,
                slug,
                browser_tests,
                continue_after_failure,
                prepared.prerequisite_results,
            )

        collection_failed = False
        for suite, scope in scopes.items():
            if not scope["modules"]:
                scope.update(collection="complete", execution="complete")
                continue
            check, events = invoke(suite, None, True)
            checks.append(check)
            complete = (
                check.stopped is None
                and check.returncode in (0, 2, 5)
                and events["valid"]
                and events["collected"]
                and events["session"]
                and events.get("exit") in (0, 5)
            )
            scope["collection"] = "complete" if complete else "incomplete"
            collection_profiles[suite] = events.get("profile")
            # A named collection reads whole modules: keep the named cases, in
            # the order of the first named entry that each one matches.
            collected = [
                node
                for node in events["ids"]
                if suite not in cases
                or any(_is_case_of(node, named) for named in cases[suite])
            ]
            if suite in cases:
                collected.sort(
                    key=lambda node: next(
                        index
                        for index, named in enumerate(cases[suite])
                        if _is_case_of(node, named)
                    )
                )
            scope["ids"] = select_changed_test_cases(
                root, collected, decision.changed, decision.baseline, refinements
            )
            shared_modules = [
                path
                for path in decision.changed
                if path in scope["modules"]
                and reach.is_test_module(path, root=root)
                and affected.find_isolated_test_edits(root, path, decision.baseline)
                is None
            ]
            if shared_modules and scope["status"] == "bounded":
                scope["reason"] += (
                    "; isolated test bodies do not account for "
                    + ", ".join(shared_modules)
                    + ", so the collected module reader bound remains required"
                )
            scope["pending"] = list(scope["ids"])
            collection_failed |= not complete
            if check.stopped:
                scope["stopped"] = check.stopped
                return scopes, "incomplete", checks
        # A named case or a narrow that selects nothing would otherwise read as
        # a pass with no executed case.
        narrow = " ".join(
            f"{option} {shlex.quote(expression)}"
            for option, expression in (("-k", keyword), ("-m", marker))
            if expression
        )
        uncollected = [
            named
            for suite, names in cases.items()
            for named in names
            if not any(_is_case_of(node, named) for node in scopes[suite]["ids"])
        ]
        nothing_collected = ""
        if (
            narrow
            and not collection_failed
            and not any(scope["ids"] for scope in scopes.values())
        ):
            nothing_collected = (
                f"the narrow {narrow} leaves no case to execute or retain; it "
                "selects among the named or derived cases, and the slow tier "
                "stays excluded"
            )
        elif uncollected:
            nothing_collected = (
                f"pytest collected no case for {', '.join(uncollected)}; a slow "
                "or acceptance case is never collected, and a keyword or marker "
                "narrow can exclude a case"
            )
        if nothing_collected:
            checks.append(
                Check(
                    "tests",
                    _TESTS_COMMAND,
                    returncode=None,
                    skipped=nothing_collected,
                    generated=True,
                )
            )
        if (collection_failed and not continue_after_failure) or nothing_collected:
            return scopes, "incomplete", checks
        stopped = False
        for suite, scope in scopes.items():
            settled = decide_cases(
                {
                    suite: SuiteCases(
                        tuple(scope["ids"]),
                        scope["collection"] == "complete",
                        dict.fromkeys(
                            {node.split("::", 1)[0] for node in scope["ids"]},
                            collection_profiles.get(suite),
                        ),
                    )
                },
                runs,
                CaseChange(
                    tree,
                    retain_from,
                    (
                        decision
                        if retain_from == "debug"
                        and decision.selector == CHANGE_SELECTOR
                        else None
                    ),
                    facts,
                ),
            )
            scope["cases"].update(settled.retained[suite])
            pending = settled.pending[suite]
            scope["pending"] = pending
            if settled.waits and not execute:
                raise ExecutionRequired
            if pending and not stopped and scope["collection"] == "complete":
                check, events = invoke(suite, pending, False)
                # pytest prints a case below the suite configuration directory
                # with that directory twice, and `_FAILED` cuts a parameter
                # identifier at its first space, so the printed line is not the
                # identifier the case outcomes hold.
                failed_nodes = [
                    node
                    for node, case in events["cases"].items()
                    if case["outcome"] in ("failed", "error")
                ]
                check.failed_tests = failed_nodes[:MAX_FAILED_TESTS]
                check.failed_tests_more = len(failed_nodes) - len(check.failed_tests)
                checks.append(check)
                scope["cases"].update(events["cases"])
                scope.setdefault("failures", {}).update(events["failures"])
                scope.setdefault("started", {}).update(events["started"])
                scope.setdefault("unfinished", []).extend(
                    sorted(set(events["started"]) - set(events["cases"]))
                )
                profile_mismatch = bool(
                    _discard_unproved_retention(
                        scope,
                        dict.fromkeys(scope["modules"], collection_profiles.get(suite)),
                        events.get("profile"),
                    )
                )
                scope["pending"] = [
                    node for node in scope["ids"] if node not in scope["cases"]
                ]
                scope["execution"] = (
                    "complete"
                    if check.stopped is None
                    and not profile_mismatch
                    and events["valid"]
                    and events["session"]
                    and events.get("exit") in (0, 1, 5)
                    and ((check.returncode == 0) == (events.get("exit") == 0))
                    and set(events["ids"]) == set(pending)
                    and not scope["pending"]
                    else "incomplete"
                )
                if check.stopped:
                    scope["stopped"] = check.stopped
                stopped = bool(check.stopped) or (
                    not continue_after_failure
                    and (check.returncode != 0 or scope["execution"] != "complete")
                )
            elif not pending and scope["collection"] == "complete":
                scope["execution"] = "complete"
        incomplete = any(
            scope["collection"] != "complete" or scope["execution"] != "complete"
            for scope in scopes.values()
        )
        failed = any(
            case["outcome"] not in COMPLETED_OUTCOMES
            for scope in scopes.values()
            for case in scope["cases"].values()
        )
        result = "failed" if failed else "passed"
        if incomplete and not (failed and continue_after_failure):
            result = "incomplete"
        return scopes, result, checks


@config.selection_inputs()
def _required_delivery_subjects(
    root: Path,
    decision: affected.Decision,
    scopes: dict[str, Any],
    additions: dict[str, list[str]],
    audits: dict[str, tuple[str, ...]],
    runs: list[dict[str, Any]],
    retain_from: str = "final",
    *,
    delivery_shape: bool = False,
    index: reach.SourceIndex | None = None,
) -> tuple[dict[str, list[str]], dict[str, set[str]]]:
    required = {suite: list(additions[suite]) for suite in SUITES}
    if retain_from == "final" or delivery_shape:
        for module in decision.qualified_readers:
            suite = _module_suite(module, root)
            if _suite_selection(root, suite) == config.SUITE_SELECTION_REACH:
                required[suite].append(module)
    for node in audits["all"]:
        suite = _module_suite(node.split("::", 1)[0], root)
        if _suite_enabled(root, suite):
            required[suite].append(node)
    if decision.test_group in ("adlc", "mixed"):
        for node in audits["adlc"]:
            suite = _module_suite(node.split("::", 1)[0], root)
            if _suite_enabled(root, suite):
                required[suite].append(node)
    # The modules that the selection names. The check runs none of them for
    # that reason alone, but a case that failed in one of them stays required.
    named = {
        suite: (
            set(
                decision.adlc_selection
                if suite == "adlc"
                else decision.unit_selection
                if suite == "unit"
                else decision.selection
            )
            if _suite_selection(root, suite) == config.SUITE_SELECTION_REACH
            else set(scopes[suite]["modules"])
        )
        for suite in SUITES
    }
    # A latest observed failure stays required even when its module is not
    # required. Partial phase failures carry the same obligation.
    # A delivery check also owes every case that an earlier delivery check
    # failed, whatever the selection holds: a failed case left out of the next
    # selection let a merge pass with it failing.
    owed = _owed_delivery_failures(runs, root=root) if retain_from == "final" else set()
    seen: set[tuple[str, str]] = set()
    prior_failures: dict[str, set[str]] = {suite: set() for suite in SUITES}
    for run in reversed(runs):
        if (
            retain_from == "base"
            or run.get("scope") not in ("debug", "final")
            or run.get("environment")
        ):
            continue
        for suite, value in (run.get("suites") or {}).items():
            if suite not in scopes:
                continue
            for node, case in {
                **value.get("cases", {}),
                **value.get("failures", {}),
            }.items():
                key = suite, node
                if key in seen:
                    continue
                seen.add(key)
                selected = node.split("::", 1)[0] in named[suite] or any(
                    _is_case_of(node, subject) for subject in required[suite]
                )
                if key in owed or (
                    selected
                    and case_outcome(
                        node, value.get("cases", {}).get(node, case), root=root
                    )
                    in ("failed", "error", "incomplete")
                ):
                    if node not in required[suite]:
                        prior_failures[suite].add(node)
                        required[suite].append(node)
    # A slow-tier case never collects here, so it is never required: it runs
    # in the batch run (`regression.run`), or by hand with `-m slow`.
    for suite in SUITES:
        required[suite] = [
            node for node in required[suite] if not affected.is_slow_case(root, node, index=index)
        ]
        prior_failures[suite] = {
            node
            for node in prior_failures[suite]
            if not affected.is_slow_case(root, node, index=index)
        }
    return required, prior_failures


def _run_delivery_cases(
    root: Path,
    decision: affected.Decision,
    scopes: dict[str, Any],
    additions: dict[str, list[str]],
    readers: dict[str, list[str]],
    subjects_by_suite: tuple[dict[str, list[str]], dict[str, set[str]]],
    runs: list[dict[str, Any]],
    tree: str,
    retain_from: str,
    facts: GitChangeFacts,
    feature_change: affected.Decision | None,
    invoke: Callable[..., tuple[Check, dict[str, Any]]],
    checks: list[Check],
    frontend_tests: bool,
    slug: str = "",
    browser_tests: bool = False,
    continue_after_failure: bool = False,
    prerequisite_results: dict | None = None,
) -> tuple[dict[str, Any], str, list[Check]]:
    """Run the required work of each suite to completion.

    Collect and run the required subjects for each suite. At delivery, retry
    all failures from an execution together. An unfinished case means an
    interruption or an execution error.
    """
    refinements = facts.refinements
    required, prior_failures = subjects_by_suite
    for suite, scope in scopes.items():
        subjects = list(dict.fromkeys(required[suite]))
        scope["modules"] = sorted({subject.split("::", 1)[0] for subject in subjects})
        scope.update(
            required_subjects=subjects,
            required_ids=[],
            missing_required=[],
            unfinished=[],
            failures={},
            uncollected=list(scope["modules"]),
            started={},
            collection="complete",
            execution="complete",
        )
    collected: dict[tuple[str, str], list[str]] = {}
    collection_profiles: dict[tuple[str, str], Any] = {}
    blocked = False

    def collect(suite: str, modules: list[str]) -> bool:
        scope = scopes[suite]
        check, events = invoke(suite, None, True, modules)
        checks.append(check)
        complete = (
            check.stopped is None
            and check.returncode in (0, 2, 5)
            and events["valid"]
            and events["collected"]
            and events["session"]
            and events.get("exit") in (0, 5)
        )
        if not complete:
            scope.update(collection="incomplete", execution="incomplete")
            if check.stopped:
                scope["stopped"] = check.stopped
            valid_prefix = (
                events["valid"]
                and all(node.split("::", 1)[0] in modules for node in events["ids"])
                and not events["cases"]
                and not events["started"]
                and not events["failures"]
                and (not events["session"] or events.get("exit") in (0, 5))
            )
            if not valid_prefix:
                scope["stopped"] = "invalid pytest collection evidence"
            return False
        for module in modules:
            if module in scope["uncollected"]:
                scope["uncollected"].remove(module)
            collected[suite, module] = sorted(
                node for node in events["ids"] if node.split("::", 1)[0] == module
            )
            collection_profiles[suite, module] = events.get("profile")
        return True

    def execute_once(
        suite: str, ids: list[str], retain: bool
    ) -> tuple[bool, list[str]]:
        """Run the pending `ids` once; also return the retained cases that this
        execution's settings discarded."""
        scope = scopes[suite]
        if retain:
            unsettled = [node for node in ids if node not in scope["cases"]]
            scope["cases"].update(
                decide_cases(
                    {
                        suite: SuiteCases(
                            tuple(unsettled),
                            True,
                            {
                                module: collection_profiles.get((suite, module))
                                for module in {n.split("::", 1)[0] for n in unsettled}
                            },
                        )
                    },
                    runs,
                    CaseChange(tree, retain_from, feature_change, facts),
                ).retained[suite]
            )
        pending = sorted(node for node in ids if node not in scope["cases"])
        if not pending:
            return True, []
        modules = sorted({node.split("::", 1)[0] for node in pending})
        check, events = invoke(suite, pending, False, modules)
        checks.append(check)
        scope["cases"].update(events["cases"])
        suite_profiles = {
            module: profile
            for (collected_suite, module), profile in collection_profiles.items()
            if collected_suite == suite
        }
        discarded = _discard_unproved_retention(
            scope, suite_profiles, events.get("profile")
        )
        scope["failures"].update(events["failures"])
        scope["started"].update(events["started"])
        unfinished = set(events["started"]) - set(events["cases"])
        scope["unfinished"] += sorted(unfinished)
        failed_nodes = sorted(
            set(events["failures"])
            | {
                node
                for node, value in events["cases"].items()
                if value["outcome"] in ("failed", "error")
            }
        )
        check.failed_tests = failed_nodes[:MAX_FAILED_TESTS]
        check.failed_tests_more = len(failed_nodes) - len(check.failed_tests)
        remaining = set(pending) - set(events["cases"])
        valid_selection = (
            events["valid"]
            and events["collected"]
            and set(events["ids"]) == set(pending)
            and set(events["cases"]) <= set(events["started"])
        )
        session = (
            valid_selection
            and events["session"]
            and set(events["started"]) == set(events["cases"])
            and events.get("exit") in (0, 1, 5)
            and ((check.returncode == 0) == (events.get("exit") == 0))
        )
        complete = session and check.stopped is None and not remaining
        if (
            retain_from == "final"
            and complete
            and failed_nodes
            and check.returncode not in (None, 0)
            and events.get("exit") == 1
            and all(node in events["cases"] for node in failed_nodes)
            and tree != "unknown"
            and affected.tree_hash(root, slug) == tree
            and valid_execution_profile(events.get("profile"))
        ):
            shared = _shared_failure_groups(events["cases"], failed_nodes)
            if shared:
                top = shared[0]
                reason = (
                    f"{top['count']} failed cases share one {top['phase']} failure "
                    f"(threshold {SHARED_FAILURE_THRESHOLD})"
                )
                scope["retry_stop"] = {
                    "kind": "shared-failure",
                    "reason": reason,
                    "failed_count": len(failed_nodes),
                    "threshold": SHARED_FAILURE_THRESHOLD,
                    "groups": [
                        {
                            key: group[key]
                            for key in (
                                "phase",
                                "exception_type",
                                "first_line",
                                "count",
                                "sample",
                            )
                        }
                        for group in shared
                    ],
                }
                sys.stderr.write(f"adlc: {suite} retry skipped: {reason}\n")
                sys.stderr.flush()
                return False, discarded
            if len(failed_nodes) > MAX_RETRY_CASES:
                reason = (
                    f"{len(failed_nodes)} failed cases exceed the delivery retry "
                    f"limit of {MAX_RETRY_CASES}"
                )
                scope["retry_stop"] = {
                    "kind": "case-limit",
                    "reason": reason,
                    "failed_count": len(failed_nodes),
                    "limit": MAX_RETRY_CASES,
                }
                sys.stderr.write(f"adlc: {suite} retry skipped: {reason}\n")
                sys.stderr.flush()
                return False, discarded
            scope.setdefault("retry_commands", []).append(
                {
                    "command": check.command,
                    "returncode": check.returncode,
                    "failed": failed_nodes,
                }
            )
            retry_ids = set(failed_nodes)
            retry_modules = sorted({node.split("::", 1)[0] for node in failed_nodes})
            retry_check, retried = invoke(
                suite,
                failed_nodes,
                False,
                retry_modules,
                wall_seconds=RETRY_WALL_SECONDS,
                operation="retry",
                progress_stream=sys.stderr,
            )
            checks.append(retry_check)
            retry_failed = sorted(
                set(retried["failures"])
                | {
                    node
                    for node, value in retried["cases"].items()
                    if value["outcome"] in ("failed", "error")
                }
            )
            retry_check.failed_tests = retry_failed[:MAX_FAILED_TESTS]
            retry_check.failed_tests_more = len(retry_failed) - len(
                retry_check.failed_tests
            )
            retry_tree = affected.tree_hash(root, slug)
            retry_profile = retried.get("profile")
            bounded_timeout = (
                retry_check.wall_timed_out
                and not heavy_run.stopping()
                and retry_tree == tree
            )
            if bounded_timeout:
                done_nodes = [node for node in failed_nodes if node in retried["cases"]]
                done = len(done_nodes)
                remaining_retry = len(failed_nodes) - done
                retry_passed_count = sum(
                    1
                    for node in done_nodes
                    if retried["cases"][node].get("outcome") == "passed"
                )
                retry_failed_count = done - retry_passed_count
                scope["retry_stop"] = {
                    "kind": "time-limit",
                    "reason": (
                        f"retry pass reached the {RETRY_WALL_SECONDS} s limit "
                        f"({done}/{len(failed_nodes)} done, {remaining_retry} remaining)"
                    ),
                    "failed_count": len(failed_nodes),
                    "limit_seconds": RETRY_WALL_SECONDS,
                    "done": done,
                    "remaining": remaining_retry,
                    "passed": retry_passed_count,
                    "failed": retry_failed_count,
                }
            complete_retry = (
                not bounded_timeout
                and retry_check.stopped is None
                and retry_check.returncode is not None
                and retried["valid"]
                and retried["collected"]
                and retried["session"]
                and retried.get("exit") in (0, 1)
                and ((retry_check.returncode == 0) == (retried.get("exit") == 0))
                and set(retried["ids"]) == retry_ids
                and set(retried["cases"]) == set(retried["started"]) == retry_ids
                and retry_tree == tree
            )
            for node in failed_nodes:
                original = copy.deepcopy(events["cases"][node])
                case = scope["cases"][node]
                case["attempts"] = [
                    {**original, "tree": tree, "profile": events["profile"]}
                ]
                retry_case = retried["cases"].get(node)
                if retry_case:
                    case["attempts"].append(
                        {**retry_case, "tree": retry_tree, "profile": retry_profile}
                    )
                if bounded_timeout:
                    case["retry_complete"] = False
                    case["retry_stopped"] = "time-limit"
                    case["classification"] = "failed"
                    continue
                case["retry_complete"] = (
                    complete_retry
                    and equivalent_execution_profiles(
                        events["profile"], retry_profile, node.split("::", 1)[0]
                    )
                )
                case["classification"] = (
                    "flaky"
                    if retry_passed(node, case, root=root)
                    else ("failed" if case["retry_complete"] else "incomplete")
                )
                if not case["retry_complete"]:
                    scope.update(
                        execution="incomplete",
                        stopped=retry_check.stopped
                        or "incomplete failed-case retry evidence",
                    )
            if bounded_timeout:
                return False, discarded
            # Publication follows the durable local report, before delivery.
            return (
                all(
                    retry_passed(node, scope["cases"][node], root=root)
                    for node in failed_nodes
                ),
                discarded,
            )
        if not complete:
            scope["execution"] = "incomplete"
            if check.stopped:
                scope["stopped"] = check.stopped
            if not valid_selection or (events["session"] and not session):
                scope["stopped"] = "invalid pytest execution evidence"
        # Debug checks still need the other required cases after a
        # completed failure. Its completion owner checks every failure's base
        # proof; interrupted or invalid execution never continues here.
        return complete and (continue_after_failure or not failed_nodes), discarded

    def execute(suite: str, ids: list[str], retain: bool = True) -> bool:
        """Run `ids`, then collect and run again the retained cases whose proof
        the execution settings invalidated, without a retention lookup.

        Each repetition turns at least one retained case into a new one, so the
        repetition ends. A module returns to `uncollected` before collection,
        so an interrupted collection leaves its cases pending.
        """
        done, discarded = execute_once(suite, ids, retain)
        if not (done and discarded):
            return done
        scope = scopes[suite]
        modules = sorted({node.split("::", 1)[0] for node in discarded})
        scope["uncollected"] += [m for m in modules if m not in scope["uncollected"]]
        if not collect(suite, modules):
            return False
        # The new collection replaces these modules' membership: a case that it
        # no longer lists is neither requested nor pending.
        current = set(modules)

        def in_current(node: str) -> bool:
            return node.split("::", 1)[0] in current

        scope["required_ids"] = sorted(
            {
                *(node for node in scope["required_ids"] if not in_current(node)),
                *required_cases(suite, current),
            }
        )
        if scope["missing_required"]:
            return False
        scope["ids"] = list(scope["required_ids"])
        again = [node for node in scope["required_ids"] if in_current(node)]
        return not again or execute(suite, again, retain=False)

    always_whole_cache: dict[str, set[str]] = {}

    def required_cases(suite: str, only: set[str] | None = None) -> list[str]:
        """The required cases that the current collection lists for the
        required subjects of `suite`, or of the modules in `only`.

        A named subject that the collection no longer lists is missing, unless
        an earlier failure already accounts for it.
        """
        scope = scopes[suite]
        if suite not in always_whole_cache:
            # An isolated test edit can narrow only a module with no
            # independent requirement to run every case.
            always_whole_cache[suite] = (
                set(readers.get(suite, ()))
                | set(
                    affected.delivery_additions(decision.changed, root=root).get(
                        suite, ()
                    )
                )
                | (set(additions[suite]) - set(decision.changed))
            )
            if suite == "unit":
                always_whole_cache[suite].update(reach.missing_map_unit_modules(root))
            always_whole_cache[suite].update(decision.qualified_readers)
        always_whole = always_whole_cache[suite]
        found: list[str] = []
        for subject in list(scope["required_subjects"]):
            module = subject.split("::", 1)[0]
            if only is not None and module not in only:
                continue
            ids = collected.get((suite, module), [])
            matches = (
                ids
                if "::" not in subject
                else [node for node in ids if _is_case_of(node, subject)]
            )
            if (
                subject == module
                and subject not in always_whole
                and module in decision.changed
            ):
                # A source change requires the whole changed test module:
                # an unchanged case can expose a regression in the source.
                # Only isolated test-only changes can narrow that obligation.
                matches = select_changed_test_cases(
                    root, matches, decision.changed, decision.baseline, refinements
                )
                if refinements.get((decision.baseline, module)) is not None:
                    scope["required_subjects"].remove(subject)
                    scope["required_subjects"].extend(matches)
            if "::" in subject and not matches:
                if subject in prior_failures[suite]:
                    scope["required_subjects"] = [
                        name for name in scope["required_subjects"] if name != subject
                    ]
                elif subject not in scope["missing_required"]:
                    scope["missing_required"].append(subject)
            found += matches
        return found

    for suite, scope in scopes.items():
        modules = list(scope["modules"])
        if modules and not collect(suite, modules):
            blocked = True
            break
        scope["required_ids"] = sorted(set(required_cases(suite)))
        scope["ids"] = list(scope["required_ids"])
        if scope["missing_required"] or not execute(suite, scope["required_ids"]):
            blocked = True
            break
    delivery_context = _build_check_selection_context(
        decision,
        selection_mode="reach",
        purpose="delivery" if retain_from == "final" else "before-delivery",
        selection_base=decision.baseline,
        tree=tree,
        root=root,
        slug=slug,
    )
    if not blocked and frontend_tests:
        command_checks = _run_command_checks(
            root,
            _selected_final_checks(root, decision, "reach", deferred=False),
            owned=True,
            prerequisite_results=prerequisite_results,
            selection_context=delivery_context,
        )
        checks.extend(command_checks)
        blocked = any(not check.passed for check in command_checks)
    if not blocked and browser_tests:
        browser = run_browser_suites(
            root,
            decision,
            "reach",
            purpose=delivery_context.purpose,
            owned=True,
            prerequisite_results=prerequisite_results,
            selection_base=decision.baseline,
            tree=tree,
            slug=slug,
        )
        checks.extend(browser)
        blocked = any(not check.passed for check in browser)
    for scope in scopes.values():
        scope["pending"] = [node for node in scope["ids"] if node not in scope["cases"]]
        if scope["pending"] or scope["uncollected"] or scope["missing_required"]:
            scope["execution"] = "incomplete"
    failed = any(
        any(
            case_outcome(node, scope["cases"].get(node, case), root=root)
            in ("failed", "error")
            for node, case in {**scope["failures"], **scope["cases"]}.items()
        )
        for scope in scopes.values()
    )
    final_check_names = _final_command_check_names(root)
    failed |= any(
        check.name in final_check_names
        and not check.passed
        and check.skipped is None
        and check.stopped is None
        for check in checks
    )
    result = (
        "failed"
        if failed
        else (
            "passed"
            if not blocked and has_complete_suite_results(scopes, root=root)
            else "incomplete"
        )
    )
    return scopes, result, checks


def _defer(
    scope: dict[str, Any], reason: str, paths: list[str], modules: list[str]
) -> None:
    """Defer a suite to the batch run: it names why and which changed paths,
    and it runs only `modules`, its changed test modules and its smoke set."""
    scope.update(
        status="deferred",
        reason=reason,
        paths=paths[: affected.REPORTED_PATH_LIMIT],
        modules=modules,
    )


def _deferring_paths(
    decision: affected.Decision,
    suite: str,
    status: str,
    *,
    root: Path | None = None,
) -> list[str]:
    """The changed paths that deferred `suite`: the selector's own blocking
    paths, else every changed path the suite can observe."""
    named = decision.deferring_paths.get(suite)
    if named and status != "bounded":
        return list(named)
    if suite == "adlc":
        return [
            path
            for path in decision.changed
            if affected.reaches_adlc_suite(path, root=root)
        ]
    inert = affected.inert_checker(root, include_invalidate_on=False)
    return [
        path
        for path in decision.changed
        if not affected.is_adlc_only(path, root=root)
        and not inert(path)
    ]


def _build_pytest_invocation(
    root: Path, request: Mapping[str, Any], path: Path
) -> tuple[tuple[str, ...], dict[str, str]] | None:
    """Validate a frozen suite request and return `(command, child_env)` for
    direct pytest execution using `.adlc/config.yml` `checks.pytest` settings."""
    suite = request.get("suite")
    modules = request.get("modules")
    if suite not in SUITES or not isinstance(modules, list) or not modules:
        return None
    resolved_root = root.resolve()
    for module in modules:
        resolved = (root / module).resolve()
        if (
            not resolved.is_relative_to(resolved_root)
            or reach.is_acceptance(module, root=root)
            or not resolved.is_file()
        ):
            return None
    cases = request.get("cases") or []
    if not all(
        case in modules
        or (is_valid_node_id(case) and case.split("::", 1)[0] in modules)
        for case in cases
    ):
        return None
    environment = request.get("environment")
    if environment is None:
        environment = {}
    if not isinstance(environment, dict) or not all(
        isinstance(name, str) and isinstance(value, str)
        for name, value in environment.items()
    ):
        return None
    tier = request.get("tier", "ordinary")
    if tier not in CASE_TIERS:
        return None
    suite_cfg = config.load_config(root).pytest_suites.get(suite)
    try:
        python = suite_python(root, configured=suite_cfg.python if suite_cfg else None)
    except StateError:
        return None
    plugin_dir = str(_pytest_plugin_path(root).parent)
    command = [
        python,
        "-m",
        "pytest",
        "-p",
        "adlc_pytest_plugin",
    ]
    configuration = _pytest_configuration(root, suite)
    if configuration is not None:
        command += ["-c", str(configuration)]
    command += [
        "-n",
        ("0" if request.get("ordered") else os.environ.get("CASE_WORKERS", "auto")),
    ]
    command += [
        "--dist=loadfile" if request.get("record_reach") else "--dist=worksteal",
        *shlex.split(os.environ.get("CASE_EXTRA_ARGS", "")),
    ]
    command += [
        "-m",
        marker_expression(request.get("marker"), tier),
    ]
    for ignored in config.load_test_map(root).excluded_test_trees:
        command.append(f"--ignore={ignored}")
    # One argument each: pytest 9 counts a separate option value that names an
    # existing path when it chooses the root directory, and so the case IDs.
    command += [
        f"--case-request={path}",
        f"--case-events={request['events']}",
    ]
    if request.get("keyword"):
        command += ["-k", request["keyword"]]
    if request["collect"] or request.get("configure_only"):
        command.append("--collect-only")
    child_env = {
        **{
            name: value
            for name, value in os.environ.items()
            if name
            not in {
                "MAKEFLAGS",
                "MAKEOVERRIDES",
                "MAKELEVEL",
                "MFLAGS",
                "CASE_REQUEST",
            }
        },
        **(
            {
                key: value.replace("{root}", str(root.resolve()))
                for key, value in suite_cfg.env.items()
            }
            if suite_cfg is not None
            else {}
        ),
        "ADLC_REACH_RECORD": "0",
        **environment,
    }
    pythonpath_parts = [
        part for part in child_env.get("PYTHONPATH", "").split(os.pathsep) if part
    ]
    if plugin_dir not in pythonpath_parts:
        child_env["PYTHONPATH"] = os.pathsep.join([plugin_dir, *pythonpath_parts])
    child_env = _disable_git_fsmonitor(child_env)
    targets = modules if request["collect"] else cases or modules
    return tuple([*command, *targets]), child_env
