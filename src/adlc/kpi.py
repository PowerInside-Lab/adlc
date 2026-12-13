"""What one feature cost, computed from the record and nothing else.

Four groups answer four questions a reader actually has. **Operator load**: how
often the lifecycle stopped for a person, and for what. **Time**: where the wall
clock went. **Throughput**: what the feature produced. **Models**: what ran it.

Every number comes from the workspace's own files — `adlc.yml`, the review
documents, and the feature's local verification record — so there is no second store to disagree with the
record, and every view (the CLI, the timeline, and the operator note)
renders this one calculation.

**Unknown is a value.** A decision written before the class existed, a
verification run from before it recorded when it started, a review report that has
moved: each reports `unknown` rather than zero. Zero would read as a measured
absence, and the difference between "nothing happened" and "the record cannot
say" is the whole reason to measure at all.

The number worth watching is the **override rate**: of the questions the agent
asked with a proposed default, how often the operator's answer differed. Near
zero means the class asks too much and a trigger should move; a local decision a
later review reopens means a trigger is missing. Without it, a question policy
can only be judged by reading transcripts — which is how the load this feature
removes was found in the first place.

The **rejected-finding rate** reads the other direction: of the findings a
review report decided and attributed, the share deferred or rejected rather
than fixed. It is grouped by review stage and by the reviewer's provider,
because a high share names either a review that reports what the feature does
not need or a reviewer whose findings do not survive reading.
"""

from __future__ import annotations

import re
import statistics
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from adlc import execution, workflow_rules, workspace

#: What a value says when the record cannot answer.
UNKNOWN = "unknown"

#: What a passed delivery check states beside its result word. A final run in
#: the `reach` mode ran the short checks of the change, and the full regression
#: of the default branch is a later batch run; no reader may count it as a
#: full pass.
DELIVERY_PASSED = "short checks passed; full regression pending"
FULL_REGRESSION_PENDING = "full regression pending"


def regression_words(result: str | None, selection_mode: str | None) -> str:
    """What a final run states about the full regression beside its result
    word; empty for a whole-suite run and for a run with no result."""
    if selection_mode != "reach" or not result:
        return ""
    return DELIVERY_PASSED if result == "passed" else FULL_REGRESSION_PENDING


def result_words(result: str | None, selection_mode: str | None) -> str:
    """A final run's result word with its `regression_words`."""
    words = regression_words(result, selection_mode)
    return (result or UNKNOWN) + (f" — {words}" if words else "")


#: The browser suites as recorded check names: the gallery suite, which only
#: records of older code hold, and the live-stack suite. A browser check is
#: `deferred` when the record holds its `skipped` reason.
BROWSER_CHECKS: tuple[str, ...] = ("browser-visual", "browser-e2e")


def deferred_browser_lines(checks: Any) -> list[str]:
    """One line for each deferred browser suite of a final run, from the run's
    recorded checks: the suite and its reason. A record written before the
    browser suites were recorded holds none."""
    if not isinstance(checks, list):
        return []
    return [
        f"{check['name']}: deferred — {check['skipped']}"
        for check in checks
        if isinstance(check, dict)
        and check.get("name") in BROWSER_CHECKS
        and isinstance(check.get("skipped"), str)
    ]


def deferred_lines(suites: Any) -> list[str]:
    """One line for each deferred suite of a final run: its reason and the
    changed paths that deferred it. A record written before suites could be
    deferred holds none."""
    if not isinstance(suites, dict):
        return []
    lines = []
    for suite, value in suites.items():
        if not isinstance(value, dict) or value.get("status") != "deferred":
            continue
        paths = value.get("paths") or []
        lines.append(
            f"{suite}: deferred — {value.get('reason', UNKNOWN)}"
            + (f" ({', '.join(str(path) for path in paths)})" if paths else "")
        )
    return lines


#: The decision an answered question became. `control.answer_question` anchors
#: it with the question's id, and that anchor is the durable identity: the
#: question row itself is deleted at the answer, and a default is optional, so
#: neither the open list nor the acceptance flag can count what was asked.
_ANSWERED = re.compile(r"^\[Q[1-9][0-9]*\]")


@dataclass(frozen=True)
class Rate:
    """A counted share of an eligible total, and what it reads when nothing is.

    The two rates it serves name their own eligibility. The override rate's
    `total` is the decisions that carry a stated default, because only those
    can be overridden. The rejected-finding rate's `total` is the findings a
    review report decided and attributed. A group with no eligible member has
    no rate, and says so rather than reading zero.
    """

    total: int = 0
    counted: int = 0

    @property
    def value(self) -> float | None:
        return None if not self.total else self.counted / self.total

    def __str__(self) -> str:
        if self.value is None:
            return UNKNOWN
        return f"{self.counted}/{self.total} ({self.value:.0%})"


@dataclass(frozen=True)
class DebugStage:
    """The debugging runs one stage recorded: its workers' reproducers.

    They are counted apart from final verification, because a debug run is
    not evidence for a merge and its cost belongs to the stage that ran it.
    """

    runs: int = 0
    #: The cases the runs executed, by outcome; a retained case ran in an
    #: earlier run and is counted there.
    outcomes: dict[str, int] = field(default_factory=dict)
    retained: int = 0
    #: The collection and test commands' own seconds, summed: two commands
    #: that overlapped count twice, so this is not wall time.
    command_seconds: int = 0
    #: The seconds the runs waited for the heavy-run lock. A named run takes
    #: no lock and adds nothing.
    lock_wait_seconds: int = 0


@dataclass(frozen=True)
class AfterClose:
    """What the record holds after the close entry, outside every total.

    The execution window ends at close, so the final verification of the
    merge candidate and the wait for the merge approval are in no total.
    """

    #: The executed final verification runs that started at or after close.
    final_runs: tuple[int, ...] = ()
    #: Each of those runs' result word with its `regression_words`, and its
    #: `deferred_lines`, in the order of `final_runs`.
    final_results: tuple[tuple[str, tuple[str, ...]], ...] = ()
    final_wall_seconds: int = 0
    #: None when no such run states a test command's seconds.
    final_test_seconds: int | None = None
    final_lock_wait_seconds: int = 0
    #: The seconds of each `human-wait` row with `reason: approval` that
    #: started at or after close and has ended; an open wait has no interval
    #: yet.
    approval_waits: tuple[int, ...] = ()


@dataclass(frozen=True)
class Kpi:
    """One feature's measured cost, in the four groups a reader asks about."""

    slug: str
    ongoing: bool
    #: The two events that bound `elapsed` and its parts, in words.
    window: str = ""
    stops: dict[str, int] = field(default_factory=dict)
    questions_by_class: dict[str, int] = field(default_factory=dict)
    decisions_by_decider: dict[str, int] = field(default_factory=dict)
    decisions_by_class: dict[str, int] = field(default_factory=dict)
    override: dict[str, Rate] = field(default_factory=dict)
    #: The deferred-or-rejected share of the findings a review report decided
    #: and attributed, by review stage and by the reviewer's provider, plus the
    #: feature's own share over the same findings.
    rejected_by_stage: dict[str, Rate] = field(default_factory=dict)
    rejected_by_provider: dict[str, Rate] = field(default_factory=dict)
    rejected: Rate = field(default_factory=Rate)
    human_wait: int = 0
    elapsed: int = 0
    active: int = 0
    system_wait: int = 0
    paused: int = 0
    unclassified: int = 0
    test_time: int | None = None
    #: Verification runs that ran commands but whose interval the record
    #: cannot state; a total that omits them is a subtotal, and the renderer
    #: says so.
    test_time_unknown: int = 0
    #: The seconds the test commands themselves took, summed over the executed
    #: runs that state them: the static checks and the selection are not in
    #: it, and a run whose static check failed ran no test. None when no
    #: executed run states one.
    test_seconds: int | None = None
    #: The debugging runs by the stage that ran them, in record order.
    debugging: dict[str, DebugStage] = field(default_factory=dict)
    #: None while the record has no close entry.
    after_close: AfterClose | None = None
    stages: dict[str, int] = field(default_factory=dict)
    resolve_passes: int = 0
    #: Object passes, shared by both critics, rather than critic entries.
    specification_rounds: int = 0
    review_rounds: dict[str, ReviewRounds] = field(default_factory=dict)
    #: Defects the operator found at `accept`, against the findings the code's
    #: critics filed: what the reviews missed that trying the feature caught.
    accept_defects: int = 0
    code_critic_findings: int = 0
    findings: dict[str, int] = field(default_factory=dict)
    severities: dict[str, int] = field(default_factory=dict)
    verification_runs_executed: int = 0
    verification_runs_reused: int = 0
    phases: int = 0
    models: dict[str, int] = field(default_factory=dict)
    #: The model-policy audit `close` performs, counted over the stage runs
    #: and the resolve passes: `met` the policy, `deviated` from it (below its
    #: cell, or a review on the producer's provider), or `unknown` when the
    #: record or the policy table cannot classify the run.
    policy: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Inputs:
    """The workspace files the calculation needs beyond the state itself.

    They travel as data rather than as a path the renderer opens, because the
    same calculation serves an active workspace, an archived one, and an
    in-memory fixture — and a renderer that reached for the filesystem could
    not serve the third.
    """

    verification_runs: list[dict[str, Any]] = field(default_factory=list)
    review_text: dict[str, str] = field(default_factory=dict)
    #: The loaded model policy; `None` when the policy file could not be read,
    #: which leaves every run's policy verdict unknown.
    candidates: Any = None


def _read_runs_from_path(record_path: Path) -> list[dict[str, Any]]:
    if not record_path.is_file():
        return []
    try:
        parsed = workspace.read_verification(record_path) or {}
    except (OSError, yaml.YAMLError):
        return []
    runs = parsed.get("runs") if isinstance(parsed, dict) else None
    return [run for run in (runs or []) if isinstance(run, dict)]


def has_verification_file(root: Path, slug: str) -> bool:
    """Whether local verification evidence exists on disk."""
    try:
        return workspace.verification_path(root, slug).is_file()
    except ValueError:
        return False


def read_verification_runs(root: Path, slug: str) -> list[dict[str, Any]]:
    """Read a feature's verification rows, tolerating missing or malformed YAML."""
    try:
        return _read_runs_from_path(workspace.verification_path(root, slug))
    except ValueError:
        return []


def review_texts(
    root: Path, state: dict[str, Any], workspace_dir: Path
) -> dict[str, str]:
    """Each review report's text, by the path its history entry records.

    An archived feature's record can still name the active location, so a path
    that no longer exists is read from the workspace the record sits in.
    """
    review_text: dict[str, str] = {}
    for entry in state.get("history") or []:
        path = entry.get("review") if isinstance(entry, dict) else None
        if not path:
            continue
        file = root / str(path)
        if not file.is_file() and f"/{state.get('slug')}/" in str(path):
            suffix = str(path).split(f"/{state.get('slug')}/", 1)[1]
            file = workspace_dir / suffix
        if file.is_file():
            review_text[str(path)] = file.read_text(encoding="utf-8")
    return review_text


def collect(
    root: Path,
    state: dict[str, Any],
    workspace_dir: Path,
    *,
    verification_runs: list[dict[str, Any]] | None = None,
) -> Inputs:
    """Read state-dependent facts with optionally already loaded evidence."""
    if verification_runs is None:
        slug = str(state.get("slug") or workspace_dir.name)
        verification_runs = read_verification_runs(root, slug)
    review_text = review_texts(root, state, workspace_dir)
    # Imported here for the same reason as `brief`: `policy` reaches `state`.
    from adlc import policy
    from adlc.state import StateError

    try:
        candidates: Any = policy.load(root)
    except StateError:
        candidates = None
    return Inputs(
        verification_runs=verification_runs,
        review_text=review_text,
        candidates=candidates,
    )


def compute(state: dict[str, Any], inputs: Inputs | None = None) -> Kpi:
    """The four groups, from the state and whatever the workspace could supply."""
    inputs = inputs or Inputs()
    summary = execution.summarize(state)
    decisions = [d for d in state.get("decisions") or [] if isinstance(d, dict)]
    questions = [q for q in state.get("open_questions") or [] if isinstance(q, dict)]
    history = [e for e in state.get("history") or [] if isinstance(e, dict)]

    stops: Counter[str] = Counter()
    for wait in summary.waits if summary else []:
        if wait.kind == "human-wait":
            stops[wait.reason] += wait.count

    # A question counts where it was asked, whether or not it is still open:
    # the answered ones live on as decisions carrying the class they were
    # asked under, and a count of only the open ones would fall as the feature
    # progressed. The answer is found by the question's id, which every answer
    # carries: the acceptance flag is the override rate's input, and a question
    # asked without a default has none.
    asked: Counter[str] = Counter(str(q.get("class") or UNKNOWN) for q in questions)
    for decision in decisions:
        if _ANSWERED.match(str(decision.get("question") or "")):
            asked[str(decision.get("class") or UNKNOWN)] += 1

    override: dict[str, Rate] = {}
    for decision in decisions:
        if "default_accepted" not in decision:
            continue
        klass = str(decision.get("class") or UNKNOWN)
        current = override.get(klass, Rate())
        override[klass] = Rate(
            total=current.total + 1,
            counted=current.counted + (0 if decision.get("default_accepted") else 1),
        )

    findings: Counter[str] = Counter()
    severities: Counter[str] = Counter()
    rejected_by_stage: dict[str, Rate] = {}
    rejected_by_provider: dict[str, Rate] = {}
    rejected_total = Rate()
    # Imported here, not at module scope: `timeline` imports this module, and
    # `documents` reaches `lifecycle`, which reaches `timeline` again.
    from adlc import documents
    from adlc.stops import is_deferred_or_rejected

    # The recorded ids are the inventory; the review report supplies each one's
    # severity. A finding whose review report has moved, or whose heading the
    # review report no longer states, is counted as unknown rather than dropped, so
    # the severity table always sums to the kind table. A security finding
    # carries no severity word: its classified action is what it states, and
    # counting it as unknown would say the record cannot tell, which it can.
    for entry in history:
        review = inputs.review_text.get(str(entry.get("review") or ""), "")
        stated = {finding.id: finding for finding in documents.entry_findings(entry, review)}
        # Only the confirmed section. A proposed decision the reviewer wrote is
        # not one the cycle took, and timeline generation can render a report
        # the resolve pass has not validated yet, so a row that states no
        # decision or no recognized decider is not yet a measurable one.
        confirmed = (
            documents.finding_decision_rows(
                review.split(documents.CONFIRMED_HEADING, 1)[1]
            )
            if documents.CONFIRMED_HEADING in review
            else {}
        )
        for identifier in entry.get("findings") or []:
            findings[str(identifier)[:1]] += 1
            finding = stated.get(str(identifier))
            if finding is None:
                severities[UNKNOWN] += 1
            elif finding.is_security:
                severities[finding.action or UNKNOWN] += 1
            else:
                severities[finding.severity or UNKNOWN] += 1
            row = confirmed.get(str(identifier))
            if row is None or not row.decision:
                continue
            if row.decided_by not in documents.DECIDERS:
                continue
            drop = is_deferred_or_rejected(row.decision)
            rejected_total = _counted(rejected_total, drop)
            stage = str(entry.get("stage") or UNKNOWN)
            rejected_by_stage[stage] = _counted(
                rejected_by_stage.get(stage, Rate()), drop
            )
            provider = str(entry.get("provider") or UNKNOWN)
            rejected_by_provider[provider] = _counted(
                rejected_by_provider.get(provider, Rate()), drop
            )

    # A debug or base run is a stage worker's reproducer, never final
    # verification.
    executed = [
        r
        for r in inputs.verification_runs
        if r.get("scope") not in ("static", "debug", "base")
        and r.get("reused_from") is None
    ]
    reused = [r for r in inputs.verification_runs if r.get("reused_from") is not None]
    test_time, test_time_unknown = _test_time(executed)
    test_seconds = _test_seconds(executed)

    models: Counter[str] = Counter()
    for declared in summary.declared if summary else []:
        models[f"{declared.provider}/{declared.model}"] += declared.runs

    policy: Counter[str] = Counter()
    for entry in history:
        policy[_policy_verdict(inputs.candidates, state, entry)] += 1
    for result, reviews in resolve_passes(history):
        policy[
            _policy_verdict(
                inputs.candidates,
                state,
                {**result, "stage": "resolve"},
                target=",".join(reviews),
                review_text=inputs.review_text,
                as_of=(int(result.get("seq") or 0), str(result.get("started") or "")),
            )
        ] += 1

    from adlc import stops as stop_file

    lifecycle_flow = stop_file.flow()
    code = lifecycle_flow.object_of(workflow_rules.ACCEPT)
    rounds = object_review_rounds(state)

    return Kpi(
        slug=str(state.get("slug") or ""),
        ongoing=bool(summary.ongoing) if summary else True,
        window=execution.window_label(summary),
        stops=dict(sorted(stops.items())),
        questions_by_class=dict(sorted(asked.items())),
        decisions_by_decider=dict(
            sorted(Counter(str(d.get("decided_by")) for d in decisions).items())
        ),
        decisions_by_class=dict(
            sorted(Counter(str(d.get("class") or UNKNOWN) for d in decisions).items())
        ),
        override=dict(sorted(override.items())),
        rejected_by_stage=dict(sorted(rejected_by_stage.items())),
        rejected_by_provider=dict(sorted(rejected_by_provider.items())),
        rejected=rejected_total,
        human_wait=summary.split.human_wait if summary else 0,
        elapsed=summary.split.elapsed if summary else 0,
        active=summary.split.active if summary else 0,
        system_wait=summary.split.system_wait if summary else 0,
        paused=summary.split.paused if summary else 0,
        unclassified=summary.split.unclassified if summary else 0,
        test_time=test_time,
        test_seconds=test_seconds,
        test_time_unknown=test_time_unknown,
        debugging=_debugging(inputs.verification_runs),
        after_close=_after_close(state, executed),
        stages=dict(sorted(Counter(str(e.get("stage")) for e in history).items())),
        resolve_passes=sum(len(e.get("resolution") or []) for e in history),
        specification_rounds=rounds["specification"].maximum or 0,
        review_rounds=rounds,
        accept_defects=sum(
            len(e.get("findings") or [])
            for e in history
            if e.get("stage") == workflow_rules.ACCEPT
        ),
        code_critic_findings=sum(
            len(e.get("findings") or [])
            for e in history
            if e.get("stage") in lifecycle_flow.critics.get(code, ())
        ),
        findings=dict(sorted(findings.items())),
        severities=dict(sorted(severities.items())),
        verification_runs_executed=len(executed),
        verification_runs_reused=len(reused),
        phases=len(state.get("phases") or []),
        models=dict(sorted(models.items())),
        policy=dict(sorted(policy.items())),
    )


def _counted(rate: Rate, counted: bool) -> Rate:
    """One more eligible member, counted or not."""
    return Rate(total=rate.total + 1, counted=rate.counted + (1 if counted else 0))


def _test_time(executed: list[dict[str, Any]]) -> tuple[int | None, int]:
    """The seconds the verification runs that ran commands spent, and how many
    of them could not say.

    A run's elapsed time is the whole entry: the cheap checks run concurrently
    and the tests follow, so one interval covers what the run actually cost. A
    run recorded before the start instant existed contributes nothing and is
    not counted as zero; it is counted as unknown, so a total over the runs
    that can say is reported as the subtotal it is, and when none can say the
    answer is unknown rather than a sum of the ones that happen to be new.
    """
    current = [run for run in executed if run.get("scope") == "final"]
    legacy = [run for run in executed if run.get("scope") is None]
    known = [
        run
        for run in legacy
        if str(run.get("started", UNKNOWN)) not in (UNKNOWN, "") and run.get("finished")
    ]
    unknown = len(legacy) - len(known)
    measured = _test_seconds(current)
    if not known and measured is None:
        return (0 if current else None), unknown
    return (
        sum(
            execution._seconds(str(run["started"]), str(run["finished"]))
            for run in known
        )
        + (measured or 0),
        unknown,
    )


def _test_seconds(executed: list[dict[str, Any]]) -> int | None:
    """The test commands' own seconds over the executed runs that state them."""
    stated = [
        seconds for run in executed for seconds in _command_seconds(run, ("tests",))
    ]
    return sum(stated) if stated else None


def _command_seconds(run: dict[str, Any], names: tuple[str, ...]) -> list[int]:
    """The seconds of one run's checks with these names, where stated."""
    return [
        check["seconds"]
        for check in run.get("checks") or []
        if isinstance(check, dict)
        and check.get("name") in names
        and isinstance(check.get("seconds"), int)
    ]


def _debugging(runs: list[dict[str, Any]]) -> dict[str, DebugStage]:
    """The `scope: debug` and `scope: base` entries, summed by the stage each
    one records: both are a stage worker's test time."""
    found: dict[str, DebugStage] = {}
    for run in runs:
        if run.get("scope") not in ("debug", "base"):
            continue
        stage = str(run.get("stage") or UNKNOWN)
        cases = [
            case
            for suite in (run.get("suites") or {}).values()
            if isinstance(suite, dict)
            for case in (suite.get("cases") or {}).values()
            if isinstance(case, dict)
        ]
        retained = sum(1 for case in cases if case.get("retained"))
        outcomes = Counter(
            str(case.get("outcome") or UNKNOWN)
            for case in cases
            if not case.get("retained")
        )
        current = found.get(stage, DebugStage())
        waited = run.get("waited_seconds")
        found[stage] = DebugStage(
            runs=current.runs + 1,
            outcomes=dict(sorted((Counter(current.outcomes) + outcomes).items())),
            retained=current.retained + retained,
            command_seconds=current.command_seconds
            + sum(_command_seconds(run, ("collection", "tests"))),
            lock_wait_seconds=current.lock_wait_seconds
            + (waited if isinstance(waited, int) else 0),
        )
    return found


def _after_close(
    state: dict[str, Any], executed: list[dict[str, Any]]
) -> AfterClose | None:
    """The final runs and the approval waits at or after the close entry."""
    close = execution.close_entry(state)
    closed_at = close.get("finished") if close else None
    if not execution._is_instant(closed_at):
        return None

    def after(span: dict[str, Any], end: str) -> bool:
        started, ended = span.get("started"), span.get(end)
        return (
            execution._is_instant(started)
            and execution._is_instant(ended)
            and started >= closed_at
        )

    runs = [run for run in executed if after(run, "finished")]
    waits = [
        row
        for row in state.get("execution") or []
        if isinstance(row, dict)
        and row.get("kind") == "human-wait"
        and row.get("reason") == "approval"
        and after(row, "ended")
    ]
    return AfterClose(
        final_runs=tuple(int(run.get("seq") or 0) for run in runs),
        final_results=tuple(
            (
                result_words(run.get("final_result"), run.get("selection_mode")),
                tuple(
                    [
                        *deferred_lines(run.get("suites")),
                        *deferred_browser_lines(run.get("checks")),
                    ]
                ),
            )
            for run in runs
        ),
        final_wall_seconds=sum(
            execution._seconds(run["started"], run["finished"]) for run in runs
        ),
        final_test_seconds=_test_seconds(runs),
        final_lock_wait_seconds=sum(
            run["waited_seconds"]
            for run in runs
            if isinstance(run.get("waited_seconds"), int)
        ),
        approval_waits=tuple(
            execution._seconds(row["started"], row["ended"]) for row in waits
        ),
    )


def resolve_passes(
    history: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], tuple[str, ...]]]:
    """Each resolve pass once, with the review reports it covered.

    A pass that covered several reviews is copied under each with one `seq`,
    so it is counted once, and its covered reviews are the entries that hold
    that `seq`.
    """
    passes: dict[int, tuple[dict[str, Any], list[str]]] = {}
    for entry in history:
        for result in entry.get("resolution") or []:
            if not isinstance(result, dict):
                continue
            seq = int(result.get("seq") or 0)
            passes.setdefault(seq, (result, []))[1].append(
                str(entry.get("review") or "")
            )
    return [(result, tuple(reviews)) for _, (result, reviews) in sorted(passes.items())]


def _policy_verdict(
    candidates: Any,
    state: dict[str, Any],
    entry: dict[str, Any],
    *,
    target: str = "",
    review_text: dict[str, str] | None = None,
    as_of: tuple[int, str] | None = None,
) -> str:
    """One run against the model policy: `met`, `deviated`, or `unknown`.

    The same reading `close` audits — the run met its cell, and a review ran
    on a provider other than the producer's — counted from the audit keys
    every entry and pass carries. A resolve pass is read at the class the
    resolve classifier gives its covered reviews, from their report text. A run
    the policy cannot classify, or one read without the policy table, is
    unknown: the record cannot say it deviated, and cannot say it did not.
    """
    from adlc import stage_selection

    if candidates is None:
        return UNKNOWN
    verdict = stage_selection.verdict_of(
        candidates,
        state,
        str(entry.get("stage") or ""),
        tool=str(entry.get("tool") or ""),
        model=str(entry.get("model") or ""),
        effort=str(entry.get("effort") or ""),
        provider=str(entry.get("provider") or ""),
        phases=tuple(str(p) for p in entry.get("phases") or ()),
        target=target,
        review_text=review_text,
        as_of=as_of,
    )
    if not verdict.classifiable:
        return UNKNOWN
    return "met" if verdict.matches_policy else "deviated"


REVIEW_CONVERGENCE_FEATURE = "adlc-reviews-converge"


@dataclass(frozen=True)
class ReviewRounds:
    """Completed passes and the scopes still awaiting their required review."""

    status: str
    phases: dict[str, int | None] = field(default_factory=dict)
    unfinished: tuple[str, ...] = ()

    @property
    def maximum(self) -> int | None:
        values = [value for value in self.phases.values() if value is not None]
        return max(values) if values else None

    def words(self) -> str:
        if self.status in {"not applicable", UNKNOWN}:
            return self.status
        detail = ", ".join(
            f"{key}: {value or 'unfinished'}" for key, value in self.phases.items()
        )
        pending = (
            f"; unfinished: {', '.join(self.unfinished)}" if self.unfinished else ""
        )
        return f"{self.maximum or 'unfinished'} ({self.status}; {detail}{pending})"


def object_review_rounds(record: dict[str, Any]) -> dict[str, ReviewRounds]:
    """Summarize the shared history derivation at each actual critic completion."""
    from adlc import stops
    from adlc.state import StateError

    history = [
        entry for entry in record.get("history") or [] if isinstance(entry, dict)
    ]
    try:
        flow = stops.for_record(record)
    except StateError:
        # Status remains readable when validation refuses the workflow.
        return {
            name: ReviewRounds(UNKNOWN) for name in ("specification", "plan", "code")
        }
    result: dict[str, ReviewRounds] = {}
    for name in ("specification", "plan", "code"):
        critics = tuple(
            stage for stage in flow.flow.critics[name] if stage in flow.stages
        )
        if not critics:
            result[name] = ReviewRounds("not applicable")
            continue
        entries = [entry for entry in history if entry.get("stage") in critics]
        coverage = workflow_rules.coverage(record) if name == "code" else None
        scopes = (
            tuple(
                dict.fromkeys(
                    [
                        *(coverage.required if coverage else ()),
                        *(
                            str(phase)
                            for entry in entries
                            for phase in entry.get("phases") or []
                        ),
                    ]
                )
            )
            if name == "code"
            else (name,)
        )
        # Older unphased code records still describe one code object.
        scopes = scopes or (name,)
        rounds: dict[str, int | None] = {}
        unfinished = []
        for scope in scopes:
            applicable = [
                entry
                for entry in entries
                if name != "code" or not entry.get("phases") or scope in entry["phases"]
            ]
            values = [
                workflow_rules.review_context(
                    record,
                    entry["stage"],
                    (scope,) if name == "code" else (),
                    before_seq=entry["seq"],
                ).rounds[scope]
                for entry in applicable
                if type(entry.get("seq")) is int
            ]
            rounds[scope] = max(values) if values else None
            latest = {
                stage: next(
                    (
                        entry
                        for entry in reversed(applicable)
                        if entry.get("stage") == stage
                    ),
                    None,
                )
                for stage in critics
            }
            pending = not values or any(
                entry is None or workflow_rules.is_open(entry)
                for entry in latest.values()
            )
            revisions = [
                row.get("seq", 0)
                for entry in applicable
                for row in entry.get("resolution") or []
                if row.get("outcome") == "revised"
            ]
            pending |= bool(revisions) and any(
                entry is None or entry.get("seq", 0) < max(revisions)
                for entry in latest.values()
            )
            if coverage:
                pending |= scope in coverage.pending or any(
                    scope in due for due in coverage.review_due.values()
                )
            if pending:
                unfinished.append(scope)
        result[name] = ReviewRounds(
            "unfinished" if unfinished else "completed", rounds, tuple(unfinished)
        )
    return result


def _instant(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo else None
    except ValueError:
        return None


def _toronto(value: datetime) -> str:
    return value.astimezone(ZoneInfo("America/Toronto")).strftime(
        "%Y-%m-%d %H:%M:%S %Z (%z)"
    )


def _comparison_git(root: Path, *args: str) -> str | None:
    result = subprocess.run(
        ["git", *args], cwd=root, text=True, capture_output=True, check=False
    )
    return result.stdout.strip() if result.returncode == 0 else None


def convergence_boundary(root: Path) -> tuple[str, datetime | None, str]:
    """Read the committed, published first observation; never infer a boundary."""
    try:
        directory = workspace.workspace_dir(root, REVIEW_CONVERGENCE_FEATURE)
        path = directory / "delivery.yml"
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        parsed = workspace.parse_yaml(text)
        commit = (
            parsed.get("merge_commit")
            if isinstance(parsed, dict) and set(parsed) == {"merge_commit"}
            else None
        )
        if not isinstance(commit, str) or not re.fullmatch(
            r"[0-9a-f]{40}|[0-9a-f]{64}", commit
        ):
            return "", None, f"invalid boundary artifact: {relative}"
        committed = _comparison_git(root, "show", f"HEAD:{relative}")
        if (
            committed != text.strip()
            or _comparison_git(root, "status", "--porcelain", "--", relative) != ""
        ):
            return commit, None, f"boundary artifact is uncommitted: {relative}"
        name = workspace.selected_branch_name(root, REVIEW_CONVERGENCE_FEATURE)
        remote = f"refs/remotes/origin/{name}"
        if (
            not remote
            or _comparison_git(root, "show", f"{remote}:{relative}") != committed
            or not workspace.is_ancestor(root, commit, remote)
        ):
            return (
                commit,
                None,
                f"boundary artifact is unpublished or conflicting: {relative}",
            )
        instant = _instant(
            _comparison_git(root, "show", "-s", "--format=%cI", f"{commit}^{{commit}}")
        )
        return (
            commit,
            instant,
            "" if instant else f"boundary commit is unavailable: {commit}",
        )
    except (OSError, UnicodeError, ValueError, yaml.YAMLError) as error:
        return "", None, f"boundary pending: {error}"


@dataclass(frozen=True)
class ConvergenceMember:
    slug: str
    source: str
    risk: str
    status: str
    start: datetime | None
    close: datetime | None
    code_finished: datetime | None
    qualifies: bool | None
    rounds: dict[str, ReviewRounds]
    counts: dict[str, int | None]
    problems: tuple[str, ...] = ()
    raw_counts: dict[str, int] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        return (
            self.rounds["code"].status == "completed"
            and all(rounds.status != "unfinished" for rounds in self.rounds.values())
            and all(value is not None for value in self.counts.values())
            and not self.problems
        )


def _specification_workflow(
    record: dict[str, Any], specification: dict[str, Any]
) -> dict[str, Any] | None:
    """Undo later recorded workflow changes to recover the specification's choice."""
    from adlc import stops
    from adlc.state import StateError

    chosen = dict(record.get("workflow") or {})
    finished = _instant(specification.get("finished"))
    if finished is None:
        return None
    for decision in reversed(record.get("decisions") or []):
        at = _instant(decision.get("at"))
        if decision.get("question") != "workflow" or at is None or at <= finished:
            continue
        for part in ("route", "reviews", "stops"):
            match = re.search(
                rf"(?:^|;\s*){part} ([\w-]+|\(unset\)) -> ([\w-]+)",
                str(decision.get("decision") or ""),
            )
            if match:
                if part in ("route", "reviews"):
                    chosen.pop("route", None)
                    chosen.pop("reviews", None)
                chosen[part] = "" if match[1] == "(unset)" else match[1]
    try:
        stops.load(*stops.selected({"workflow": chosen}))
    except StateError:
        return None
    return {**record, "workflow": chosen}


def convergence_member(
    record: dict[str, Any], source: str, inputs: Inputs
) -> ConvergenceMember:
    """One source's eligibility and raw originating code findings, including gaps."""
    from adlc import documents, stops

    history = [
        entry for entry in record.get("history") or [] if isinstance(entry, dict)
    ]
    specifications = [
        entry for entry in history if entry.get("stage") == "specification"
    ]
    starts = [_instant(entry.get("started")) for entry in specifications]
    starts += [
        _instant(entry.get("started"))
        for entry in record.get("execution") or []
        if entry.get("kind") == "run" and entry.get("stage") == "specification"
    ]
    start = min((value for value in starts if value is not None), default=None)
    completed = specifications[0] if specifications else None
    selected = _specification_workflow(record, completed) if completed else None
    qualifies = "code-review" in stops.for_record(selected).stages if selected else None
    rounds = object_review_rounds(record)
    counts: dict[str, int | None] = {
        "High": 0,
        "Blocking": 0,
        "security act": 0,
        "general act": 0,
        "general attend": 0,
        "general track-with-trigger": 0,
        "general track": 0,
    }
    problems = []
    raw_counts = {key: 0 for key in counts}
    seen: set[str] = set()
    code_instants = []
    for entry in history:
        stage = entry.get("stage")
        if stage not in {"code-review", "code-security-review"}:
            continue
        instant = _instant(entry.get("finished"))
        if instant:
            code_instants.append(instant)
        path = str(entry.get("review") or "")
        text = inputs.review_text.get(path)
        affected = (
            ("security act",)
            if stage == "code-security-review"
            else tuple(key for key in counts if key != "security act")
        )
        if text is None and "finding_records" not in entry:
            problems.append(f"missing report: {path or 'unknown path'}")
            for key in affected:
                counts[key] = None
            continue
        findings = {finding.id: finding for finding in documents.entry_findings(entry, text)}
        for identifier in entry.get("findings") or []:
            if identifier in seen:
                continue
            seen.add(identifier)
            finding = findings.get(identifier)
            if (
                finding is None
                or (
                    finding.is_security
                    and (
                        finding.action not in documents.ACTIONS
                        or finding.attacker not in documents.ATTACKERS
                        or finding.impact not in documents.IMPACTS
                    )
                )
                or (
                    not finding.is_security
                    and finding.severity not in {"High", "Blocking", "Medium", "Low"}
                )
            ):
                problems.append(f"unknown classification: {identifier} in {path}")
                for key in affected:
                    counts[key] = None
                continue
            key = (
                (
                    "security act"
                    if stage == "code-security-review"
                    else f"general {finding.action}"
                )
                if finding.is_security
                else finding.severity
            )
            if key in counts and (
                stage == "code-review"
                or (finding.is_security and finding.action == "act")
            ):
                raw_counts[key] += 1
                if counts[key] is not None:
                    counts[key] += 1
    if rounds["code"].status != "completed":
        counts = {key: None for key in counts}
    close = execution.close_entry(record)
    return ConvergenceMember(
        str(record.get("slug") or Path(source).parent.name),
        source,
        str(record.get("risk") or UNKNOWN),
        str(record.get("status") or UNKNOWN),
        start,
        _instant(close.get("finished")) if close else None,
        max(code_instants, default=None),
        qualifies,
        rounds,
        counts,
        tuple(problems),
        raw_counts,
    )


@dataclass(frozen=True)
class ReviewConvergence:
    commit: str = ""
    boundary: datetime | None = None
    baseline: tuple[ConvergenceMember, ...] = ()
    cohort: tuple[ConvergenceMember, ...] = ()
    problems: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return (
            self.boundary is not None
            and not self.problems
            and len(self.baseline) == 10
            and len(self.cohort) == 10
            and all(member.complete for member in (*self.baseline, *self.cohort))
        )


def compare_review_convergence(
    members: list[ConvergenceMember],
    *,
    commit: str,
    boundary: datetime | None,
    problems: tuple[str, ...] = (),
) -> ReviewConvergence:
    if boundary is None:
        return ReviewConvergence(commit=commit, problems=problems)
    baseline = sorted(
        (
            member
            for member in members
            if member.status == "closed"
            and member.close
            and member.code_finished
            and member.close < boundary
            and member.code_finished < boundary
            and member.rounds["code"].status == "completed"
        ),
        key=lambda member: (-member.close.timestamp(), member.slug),
    )[:10]
    cohort = sorted(
        (
            member
            for member in members
            if member.start and member.start > boundary and member.qualifies
        ),
        key=lambda member: (member.start, member.slug),
    )[:10]
    unknown = tuple(
        f"specification eligibility pending: {member.source}"
        for member in members
        if member.start
        and member.start > boundary
        and member.qualifies is None
        and (len(cohort) < 10 or member.start <= cohort[-1].start)
    )
    return ReviewConvergence(
        commit, boundary, tuple(baseline), tuple(cohort), (*problems, *unknown)
    )


def collect_review_convergence(root: Path) -> ReviewConvergence:
    """Read every source, disclosing unreadable evidence instead of omitting it."""
    from adlc.state import StateError

    commit, boundary, problem = convergence_boundary(root)
    if boundary is None:
        return ReviewConvergence(commit=commit, problems=(problem,))
    members, problems = [], []
    slugs: set[str] = set()
    for path in workspace.state_paths(root):
        source = path.relative_to(root).as_posix()
        try:
            record = workspace.parse_yaml(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict) or not isinstance(
                record.get("history"), list
            ):
                raise ValueError("missing feature history")
            slug = str(record.get("slug") or path.parent.name)
            if slug in slugs:
                raise ValueError(f"conflicting workspace for {slug}")
            slugs.add(slug)
            members.append(
                convergence_member(
                    record,
                    source,
                    collect(root, record, path.parent, verification_runs=[]),
                )
            )
        except (
            OSError,
            UnicodeError,
            ValueError,
            TypeError,
            KeyError,
            yaml.YAMLError,
            StateError,
        ) as error:
            problems.append(f"unavailable record: {source}: {error}")
    return compare_review_convergence(
        members, commit=commit, boundary=boundary, problems=tuple(problems)
    )


def review_convergence_lines(comparison: ReviewConvergence) -> list[str]:
    """The KPI command and this feature's retrospective share this report."""
    lines = [
        "## Review convergence",
        "",
        f"Result: {'complete' if comparison.complete else 'incomplete'}.",
        f"Boundary: {comparison.commit or 'pending'}; {_toronto(comparison.boundary) if comparison.boundary else 'pending'}.",
        "",
        "Observational comparison; this does not establish causation.",
        "",
    ]
    for label, members in (
        ("Baseline", comparison.baseline),
        ("Comparison", comparison.cohort),
    ):
        complete = sum(member.complete for member in members)
        lines += [
            f"### {label}",
            "",
            f"Members: {len(members)}/10; complete code-review evidence: {complete}/{len(members)}.",
            "",
            "| Feature / source | Risk / status | Start / close (Toronto) | Specification rounds | Plan rounds | Code rounds | Raw findings |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for member in members:
            counts = ", ".join(
                f"{key}: {value if value is not None else str(member.raw_counts.get(key, 0)) + ' + unknown'}"
                for key, value in member.counts.items()
            )
            lines.append(
                f"| [{member.slug}]({member.source}) | {member.risk} / {member.status} | {_toronto(member.start) if member.start else UNKNOWN} / {_toronto(member.close) if member.close else 'unfinished'} | {member.rounds['specification'].words()} | {member.rounds['plan'].words()} | {member.rounds['code'].words()} | {counts} |"
            )
            lines.extend(f"Evidence pending: {problem}." for problem in member.problems)
        lines += [
            "",
            f"Totals ({'complete' if complete == 10 else 'partial'}; code-reviewed denominator {complete}/{len(members)}): "
            + ", ".join(
                f"{key}: {sum(member.raw_counts.get(key, member.counts[key] or 0) for member in members)}{' + unknown' if any(member.counts[key] is None for member in members) else ''}"
                for key in (
                    "High",
                    "Blocking",
                    "security act",
                    "general act",
                    "general attend",
                    "general track-with-trigger",
                    "general track",
                )
            ),
            "",
        ]
        for name in ("specification", "plan", "code"):
            applicable = [
                member.rounds[name]
                for member in members
                if member.rounds[name].status != "not applicable"
            ]
            values = [
                rounds.maximum
                for rounds in applicable
                if rounds.status == "completed" and rounds.maximum is not None
            ]
            lines.append(
                f"{name} rounds: median {statistics.median(values) if values else UNKNOWN}; maximum {max(values) if values else UNKNOWN}; completed denominator {len(values)}/{len(applicable)} applicable ({'partial' if len(values) != len(applicable) or len(members) < 10 else 'complete'})."
            )
        lines.append("")
    if comparison.complete:
        before = sum(member.counts["High"] or 0 for member in comparison.baseline)
        after = sum(member.counts["High"] or 0 for member in comparison.cohort)
        lines.append(
            f"High-finding criterion: {'met' if after <= before else 'not met'} ({after} <= {before})."
        )
    else:
        lines.append(
            "High-finding criterion: pending; ten usable baseline features and ten comparison members with complete code-review evidence are required."
        )
    lines.extend(f"Evidence pending: {problem}." for problem in comparison.problems)
    return lines
