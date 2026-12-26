"""The schema-4 execution record: its validation and its statistics.

A schema-4 feature workspace in the active or terminal archive tree
states an instant on every lifecycle record — `created`,
`updated`, `history[].started` and `finished`, `resolution[].started` and
`finished`, `decisions[].at` — and carries one `execution` list of interval rows
for the spans that are not completed lifecycle records: implementation phases,
human waits, system waits, pauses, interrupted runs, and agent invocations with
their usage.

`problems` is the shape check: the top-level key set, the instant
spelling, every row and `usage` map, and the rules that tie rows together — an
open phase, system wait, or pause exists only inside a run in progress, and a
phase lies inside an `implement` run. `summarize` derives the statistics the
generated timeline renders. Neither reads a clock: an open interval ends at the
latest instant the file itself states, so a rendered timeline does not change
until the record changes (`./adlc timeline --check` depends on that).

Execution metadata uses closed vocabularies and bounded identifiers.
Acceptance snapshots also carry declared report paths, dependency file paths,
content fingerprints, and unchanged-evidence reasons.
Operator words stay in ordinary decisions; no snapshot stores trial output. The validator enforces
shape and size; it cannot tell a model name from a secret, so the writer of a
row is responsible for what the row says (`p6-safe-metadata`, stated in
`references/record-protocol.md`).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TypeGuard

SCHEMA = 4

USAGE_LIMIT_QUESTION = (
    "How should the Claude usage limit on Dispatch {dispatch_id} be repaired?"
)
#: The questions of the stage reset's decisions (`coordination.reset_stage`);
#: the target is the stage and its phases or reviews. The record holds the
#: attempt chain in them, so a new coordinator session counts the same chain.
RESET_QUESTION = "stage reset: {target}"
RESET_EXHAUSTED_QUESTION = "stage reset exhausted: {target}"
RESET_RESUME_QUESTION = "stage reset resume: {target}"


def _first_stage(state: dict[str, Any]) -> str:
    """The stage that opens this record's workflow; "" when its workflow cannot
    load, which the lifecycle validator reports on its own."""
    from adlc import stops
    from adlc.state import StateError

    try:
        return stops.for_record(state).first_stage()
    except StateError:
        return ""


#: Code critics permitted after a terminal `close` entry without reopening
#: the closed feature.
POST_CLOSE_STAGES: frozenset[str] = frozenset({"code-review", "code-security-review"})


def close_entry(state: dict[str, Any]) -> dict[str, Any] | None:
    """The terminal `close` entry: the latest `close` entry when only post-close
    code critics follow it and no resolution pass on or after it ended `respecify`."""
    history = [e for e in state.get("history") or [] if isinstance(e, dict)]
    if not history:
        return None
    for index in range(len(history) - 1, -1, -1):
        entry = history[index]
        stage = entry.get("stage")
        if stage == "close":
            later = history[index + 1 :]
            if not all(e.get("stage") in POST_CLOSE_STAGES for e in later):
                return None
            close_seq = entry.get("seq")
            if any(
                isinstance(result, dict)
                and result.get("outcome") == "respecify"
                and (
                    after in later
                    or (
                        type(close_seq) is int
                        and type(result.get("seq")) is int
                        and result["seq"] >= close_seq
                    )
                )
                for after in history
                for result in after.get("resolution") or []
            ):
                return None
            return entry
        if stage not in POST_CLOSE_STAGES:
            return None
    return None


def is_live(state: Any) -> bool:
    """Whether a parsed state declares exactly the live `schema: 4`.

    The integer four and nothing else: `4.0`, `"4"`, and a boolean all compare
    equal to an integer in Python, and a version discriminator must not
    coerce. Every other schema is frozen history the tooling never reads.
    """
    declared = state.get("schema") if isinstance(state, dict) else None
    return type(declared) is int and declared == SCHEMA


#: The only accepted instant spelling: quoted `date -u +%FT%TZ` output. PyYAML
#: folds every unquoted spelling into one `datetime`, so an unquoted value is
#: rejected rather than reformatted. The regular expression fixes the
#: spelling; `strptime` then rejects a month 13 or a February 30.
INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
INSTANT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

TOP_LEVEL: tuple[str, ...] = (
    "schema",
    "slug",
    "branch",
    "title",
    "risk",
    "stage",
    "status",
    "workflow",
    "stops",
    "runners",
    "execution_mode",
    "lead",
    "complexity",
    "created",
    "updated",
    "base_commit",
    "base_branch",
    "task",
    "documents",
    "spec_amendments",
    "phases",
    "history",
    "decisions",
    "open_questions",
    "observations",
    "execution",
    "paid_runs",
    "last_verification_seq",
)
#: The inventory is prospective. A schema-4 record created before the freeze
#: mechanism remains valid until its next implementation or close initializes it.
#: `stops` and `runners` are per-feature overrides of the shipped stop file
#: and the shared model policy, present only on a feature that took one, so
#: every record written before them stays valid. `complexity` is absent on
#: every record written before it existed; absent or `""` reads as `complex`.
#: `observations` is absent on a record written before the list existed; its
#: first observation adds the list with the instant recording started.
#: `paid_runs` is absent on a record written before paid-run accounting;
#: `adlc.spending` validates it.
#: `last_verification_seq` is absent until a feature records a verification run
#: under local verification storage, so run numbering stays monotonic across
#: clones that lack local verification evidence.
OPTIONAL_TOP_LEVEL: frozenset[str] = frozenset(
    {
        "branch",
        "base_branch",
        "phases",
        "stops",
        "runners",
        "execution_mode",
        "lead",
        "complexity",
        "observations",
        "paid_runs",
        "last_verification_seq",
    }
)
#: A feature's declared complexity, weakest first. The model policy selects
#: one candidate cell per stage class and complexity; `adlc.policy` reads it.
COMPLEXITIES: tuple[str, ...] = ("trivial", "standard", "complex")

#: The instants a lifecycle record states. A history entry and a resolve pass
#: bracket their run; a decision states the one moment it was taken.
RUN_INSTANTS = ("started", "finished")
DECISION_INSTANT = "at"

KINDS: tuple[str, ...] = (
    "run",
    "abandoned",
    "phase",
    "human-wait",
    "system-wait",
    "pause",
    "agent",
)
#: Kinds that stand for a stage run: `run` is the placeholder for one in
#: progress, `abandoned` the trace an interrupted one leaves behind.
RUN_KINDS = frozenset({"run", "abandoned"})
#: Kinds that exist only inside a run in progress: an open one needs an open
#: `run` row, which is how an interrupted run's leftovers are caught.
RUN_SCOPED_KINDS = frozenset({"phase", "system-wait", "pause"})
#: Kinds whose row states an interval somebody must close. `abandoned` is not
#: one: its `ended` is `null` by rule, because the real end is unknown.
OPENABLE_KINDS = frozenset({"run", "phase", "human-wait", "system-wait", "pause"})
WAIT_KINDS = ("human-wait", "system-wait")
REASONS: dict[str, tuple[str, ...]] = {
    # `model-switch` is separate from `approval` because the two ask for
    # different things and one of them is temporary: an approval spends the
    # operator's judgement, while a switch spends only their hands, because no
    # agent can change the model it runs on. When orchestration removes that
    # limit it removes this reason and nothing else, and the count says so.
    # `confirmation` is the one stop after the specification where the
    # operator confirms the complexity and the workflow; it is separate from
    # `approval` because it approves settings, not an object. `hold` is the
    # operator's own hold of the feature, in which nothing waits for an
    # approval; only its release writes the row.
    "human-wait": (
        "approval",
        "confirmation",
        "finding-decisions",
        "question",
        "model-switch",
        "acceptance",
        "hold",
    ),
    # `precondition` is a phase that waits for its branch or issue
    # precondition before its worker starts: the operator is not its actor.
    "system-wait": ("tests", "provider", "quota", "timer", "tool", "queue", "precondition", "other"),
}
#: The tool that ran a stage. On a `run` row it is the way back into that
#: tool's session history when the run is later abandoned (`p1-start`).
TOOLS: tuple[str, ...] = (
    "claude-code",
    "codex",
    "grok",
    "antigravity",
)

#: Per-run question-wait measurement status for Antigravity author runs.
QUESTION_WAITS_VALUES: tuple[str, ...] = ("measured", "unavailable")


def question_waits_problems(
    value: Any, *, stage: Any, tool: Any, where: str
) -> list[str]:
    """Validate optional `question_waits` on non-critic Antigravity records."""
    from adlc import workflow_rules

    found: list[str] = []
    if value not in QUESTION_WAITS_VALUES:
        found.append(f"{where} must be one of {QUESTION_WAITS_VALUES}, got {value!r}")
    if tool != "antigravity":
        found.append(f"{where} belongs only to antigravity runs")
    if stage in workflow_rules.CRITIC_STAGES:
        found.append(f"{where} does not belong to a critic stage")
    return found


#: Every key a row of each kind states. Optional fields are listed separately below;
#: no key outside these tuples and their optional tuples exists.
ROW_KEYS: dict[str, tuple[str, ...]] = {
    "run": ("seq", "kind", "started", "ended", "stage", "tool"),
    "abandoned": ("seq", "kind", "started", "ended", "stage", "tool"),
    "phase": ("seq", "kind", "started", "ended", "phase"),
    "human-wait": ("seq", "kind", "started", "ended", "reason"),
    "system-wait": ("seq", "kind", "started", "ended", "reason"),
    "pause": ("seq", "kind", "started", "ended"),
    "agent": ("seq", "kind", "started", "ended", "ref", "source"),
}
OPTIONAL_ROW_KEYS: dict[str, tuple[str, ...]] = {
    # `replaces` is the `seq` of the interrupted row a coordinator replacement
    # continues, so both rows share current-stage completion obligations;
    # a plain restart or a reset writes none.
    # `context_check` is the decision `phase end` made at a boundary inside an
    # implement assignment (`CONTEXT_DECISIONS`), kept for `finish`.
    "run": (
        "phases",
        "trial",
        "reviews",
        "replaces",
        "context_check",
        "repair",
        "model",
        "provider",
        "effort",
        "question_waits",
    ),
    "abandoned": (
        "phases",
        "trial",
        "reviews",
        "replaces",
        "context_check",
        "repair",
        "model",
        "provider",
        "effort",
        "question_waits",
    ),
    "human-wait": ("acceptance",),
    # `session_digest` names the harness session of the row without its
    # identity (`collector.session_digest`), so two rows with one digest are
    # one session. `session_start` states where the coordinator launched a
    # resolve or a presentation, and `new_session_reason` why that was a new
    # worker.
    "agent": (
        "usage",
        "effort",
        "session_digest",
        "session_start",
        "new_session_reason",
    ),
    # One sentence on what the phase delivered, kept on the row itself so the
    # timeline reads it from the record and not from a second store.
    "phase": ("notes",),
    "system-wait": ("queue",),
}
#: How a resolve or a presentation got its context: in the author's open
#: terminal, in the author's saved session in a new terminal, or in a new
#: worker.
SESSION_STARTS: tuple[str, ...] = ("continued", "resumed", "new")
#: Why the coordinator started a new worker. Each word is set at the branch
#: that makes the decision, never read from printed text.
NEW_SESSION_REASONS: tuple[str, ...] = (
    "insufficient-context",
    "missing-session-identity",
    "invalid-session-identity",
    "missing-exact-log",
    "unsupported-resume",
    "no-single-reviewed-object",
    "already-attempted-continuation",
    "excluded-harness",
    "selected-harness-mismatch",
    "ineligible-open-model-or-effort",
    "no-saved-author",
    "interrupted-worker-replaced",
)
#: The first 64 bits of a SHA-256 digest, in hexadecimal.
SESSION_DIGEST = re.compile(r"^[0-9a-f]{16}$")


def session_problems(row: dict[str, Any], where: str) -> list[str]:
    """The session fields of an agent row. A refused value is not echoed,
    because it can be the session identity that the record must not hold."""
    found: list[str] = []
    if "session_digest" in row and not (
        isinstance(row["session_digest"], str)
        and SESSION_DIGEST.fullmatch(row["session_digest"])
    ):
        found.append(f"{where}.session_digest must match {SESSION_DIGEST.pattern}")
    if "session_start" in row and row["session_start"] not in SESSION_STARTS:
        found.append(f"{where}.session_start must be one of {SESSION_STARTS}")
    if (
        "new_session_reason" in row
        and row["new_session_reason"] not in NEW_SESSION_REASONS
    ):
        found.append(f"{where}.new_session_reason must be one of {NEW_SESSION_REASONS}")
    if (row.get("session_start") == "new") != ("new_session_reason" in row):
        found.append(
            f"{where}.new_session_reason belongs to session_start 'new', which "
            "requires it"
        )
    return found


#: The context check of a phase boundary (`collector.context_check`), on an
#: implement run row, its history entry, and its commit trailer: a decision
#: with three token counts, or `continue` with the measurement unavailable.
#: Fixed words and integers only, because the record and the Linear comments
#: that read it must never carry the session-log text the check reads.
CONTEXT_DECISIONS: tuple[str, ...] = ("continue", "hand-off")
CONTEXT_COUNTS: tuple[str, ...] = ("context", "growth", "limit")
CONTEXT_UNAVAILABLE: dict[str, str] = {
    "decision": "continue",
    "measurement": "unavailable",
}


def context_check_problems(value: Any, where: str) -> list[str]:
    """A context check is one of the two shapes above; the value is not
    echoed, so a refused value cannot print text into a terminal or log."""
    if value == CONTEXT_UNAVAILABLE:
        return []
    if (
        isinstance(value, dict)
        and set(value) == {"decision", *CONTEXT_COUNTS}
        and value["decision"] in CONTEXT_DECISIONS
        and all(type(value[key]) is int and value[key] >= 0 for key in CONTEXT_COUNTS)
    ):
        return []
    return [
        f"{where} must be a decision of {list(CONTEXT_DECISIONS)} with the "
        f"non-negative integer counts {list(CONTEXT_COUNTS)}, or "
        f"{CONTEXT_UNAVAILABLE}"
    ]


#: The stages whose run row carries the phase target it resolved at `begin`: a
#: completion claims only phases the run set out to cover, and the record can
#: change during the run, so the target is persisted rather than recomputed.
PHASED_RUN_STAGES = frozenset({"implement", "code-review", "code-security-review"})

#: A plan phase identifier: `ph<number>-<meaningful-kebab-name>` or the
#: remediation form `ph<number>r-<meaningful-kebab-name>`, no leading zero,
#: at most 64 characters. Share the grammar across the plan, phase targets
#: and execution rows so a valid plan ID also works at phase start. The
#: length bound leaves room for the rest of the review filename.
PHASE_ID = re.compile(
    r"^(?=.{1,64}$)ph(?P<number>[1-9][0-9]*)(?P<remediation>r?)" r"(?:-[a-z0-9]+)+$"
)
#: The short bounded token of a frozen record's phase (`"1"`, `"B4a"`); a live
#: plan uses `PHASE_ID`.
PHASE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
REF_TOKEN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
SOURCE_TOKEN = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
#: A model id may carry an org prefix (`openai/gpt-5`) and dots (`claude-opus-5-5`),
#: so `/` and `.` are legal inside it — but never first, which keeps an absolute
#: path and a relative dotted path out of the record. The bound is shape
#: and size only: it does not inspect meaning (`p6-safe-metadata`).
MODEL_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")


def phase_key(phase: str) -> tuple[int, int, int, str]:
    """Sort plan phase identifiers by number, remediation position, and text.

    A remediation phase follows its numbered parent. Frozen short tokens and
    malformed values sort after well-formed plan phase identifiers without
    interpretation.
    """
    match = PHASE_ID.fullmatch(phase)
    if match is None:
        return (1, 0, 0, phase)
    return (
        0,
        int(match.group("number")),
        int(bool(match.group("remediation"))),
        phase,
    )


USAGE_KEYS: tuple[str, ...] = (
    "provider",
    "requested_model",
    "served_model",
    "model_api_seconds",
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_tokens",
)
USAGE_TOKENS: dict[str, re.Pattern[str]] = {
    "provider": SOURCE_TOKEN,
    "requested_model": MODEL_TOKEN,
    "served_model": MODEL_TOKEN,
}
USAGE_COUNTS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_tokens",
)
#: The measured usage fields, in the order the report shows them.
USAGE_MEASURES = ("model_api_seconds", *USAGE_COUNTS)
#: Subset form: the cached share is inside the input total, the reasoning share
#: inside the output total, so the renderer never adds across categories.
USAGE_SUBSETS = (
    ("cached_input_tokens", "input_tokens"),
    ("reasoning_tokens", "output_tokens"),
)


# --- validation ---------------------------------------------------------


def problems(state: Any) -> list[str]:
    """Every way a parsed schema-4 state breaks its shape; `[]` when valid.

    Covers the top level and the instants, the `execution` rows and the
    rules between them, their `usage` maps, the allowlist that keeps
    every string a vocabulary word or a bounded token, and the two forms
    that bound a feature's execution window (`terminal_problems`). The
    remaining lifecycle rules that schema 2 already stated — audit keys, review
    keys, batch-pass copies, `seq` order, an open review at a stage start,
    decision shape, review report paths — are checked by the workspace-state
    test suite under the new key names. Every
    check reports and moves on: a missing field never stops the diagnostics
    that follow it.
    """
    if not isinstance(state, dict):
        return ["state must be a mapping"]
    found: list[str] = []
    found.extend(_top_level_problems(state))
    found.extend(_history_instant_problems(state))
    found.extend(_decision_instant_problems(state))
    found.extend(_row_problems(state))
    found.extend(terminal_problems(state))
    return found


# --- the window's two ends -------------------------------------------------


def terminal_problems(state: Any) -> list[str]:
    """How a feature's record may begin and end; `[]` when both hold.

    `summarize` and the generated timeline read the first and last lifecycle
    record to bound the execution window, so a record that contradicts its own
    ends renders a false report. Both rules therefore belong to the production
    validator that `./adlc timeline` runs, not to a test helper: a rule the
    unit suite owns alone lets the mandatory regeneration publish a timeline
    the suite would reject.

    Checked:

    - empty `history` is legal while the feature's first run, the
      specification, is open, because that run can ask its
      first question before the completion writes any entry, so the record is
      legally empty from the moment the run opens until then; a usage-limit
      switch can also seed an untitled record before that run or retain its
      abandoned first attempt, with its cause decision, exclusion, and command
      observation, so the replacement claims no completed specification; a
      stage reset of the first specification does the same with its reset or
      exhaustion decision, on any harness, and writes no observation;
    - `status: closed` needs a `close` entry or the one closed form that writes
      none, a dropped scope;
    - a dropped scope closes the feature, so it leaves no open row behind.
      Without this the timeline reports a complete feature while a wait is
      still open.
    """
    if not isinstance(state, dict):
        return []
    found: list[str] = []
    history = [e for e in state.get("history") or [] if isinstance(e, dict)]
    rows = [r for r in state.get("execution") or [] if isinstance(r, dict)]
    if not history:
        questions = [
            str(d.get("question") or "")
            for d in state.get("decisions") or []
            if isinstance(d, dict)
            and d.get("class") == "engineering-local"
            and d.get("decided_by") == "agent"
        ]
        usage_limit = any(
            re.fullmatch(
                re.escape(USAGE_LIMIT_QUESTION).replace(
                    re.escape("{dispatch_id}"), r"[a-zA-Z0-9_-]+"
                ),
                question,
            )
            for question in questions
        ) and any(
            o.get("kind") == "usage-limit"
            and o.get("stage") == "specification"
            and o.get("source") == "command"
            for o in state.get("observations") or []
            if isinstance(o, dict)
        )
        reset = any(
            question
            in (
                RESET_QUESTION.format(target="specification"),
                RESET_EXHAUSTED_QUESTION.format(target="specification"),
            )
            for question in questions
        )
        abandoned = {
            str(r.get("tool") or "")
            for r in rows
            if r.get("kind") == "abandoned" and r.get("stage") == "specification"
        }
        retained = not any(r.get("kind") == "run" for r in rows)
        seeded = (
            state.get("status") == "active"
            and state.get("stage") == "specification"
            and (
                (state.get("title") == "" and not rows and (usage_limit or reset))
                or (retained and bool(abandoned) and (usage_limit or reset))
                or (not rows and state.get("execution_mode") == "lead" and bool(state.get("lead")))
            )
        )
        opened = [r for r in rows if r.get("kind") == "run" and r.get("ended") is None]
        if not seeded and (
            len(opened) != 1 or opened[0].get("stage") != _first_stage(state)
        ):
            found.append(
                "history is empty without the feature's first run open "
                "(the first stage writes the first entry)"
            )
        return found
    dropped = is_dropped_scope(state)
    if state.get("status") == "closed" and not dropped:
        if not any(e.get("stage") == "close" for e in history):
            found.append(
                "status is closed but history has no close entry "
                "and is not a dropped scope"
            )
    if dropped:
        for index, row in enumerate(rows):
            if row.get("kind") in OPENABLE_KINDS and row.get("ended") is None:
                found.append(
                    f"execution[{index}] an open {row.get('kind')} row outlives "
                    "the dropped scope that closed the feature"
                )
    return found


def _top_level_problems(state: dict[str, Any]) -> list[str]:
    found: list[str] = []
    if "execution_mode" in state or "lead" in state:
        from adlc import lead

        found.extend(lead.record_problems(state))
    if "base_branch" in state and state["base_branch"] != "":
        from adlc.workspace import validate_branch

        try:
            validate_branch(state["base_branch"])
        except ValueError as error:
            found.append(str(error))
    for key in TOP_LEVEL:
        if key in OPTIONAL_TOP_LEVEL:
            continue
        if key not in state:
            found.append(f"missing top-level key {key}")
    for key in sorted(set(state) - set(TOP_LEVEL)):
        found.append(f"unknown top-level key {key!r}")
    if not is_live(state):
        found.append(f"schema must be {SCHEMA}")
    for key in ("created", "updated"):
        if key in state:
            found.extend(_instant_problems(state[key], key))
    if "task" in state:
        found.extend(_task_problems(state["task"]))
    if "complexity" in state and state["complexity"] not in ("", *COMPLEXITIES):
        found.append(
            f'complexity must be "" or one of {COMPLEXITIES}, '
            f"got {state['complexity']!r}"
        )
    if "branch" in state:
        branch = state["branch"]
        if (
            not isinstance(branch, str)
            or "\n" in branch
            or "\r" in branch
            or any(ch.isspace() for ch in branch)
            or ".." in branch
            or branch.startswith("/")
            or branch.endswith("/")
        ):
            found.append(
                f"branch must be a valid git branch name or '', got {branch!r}"
            )
    if "last_verification_seq" in state:
        seq = state["last_verification_seq"]
        if type(seq) is not int or seq < 1:
            found.append(
                f"last_verification_seq must be a positive integer, got {seq!r}"
            )
    return found


def _task_problems(value: Any) -> list[str]:
    """The feature's Linear issue: empty, or one issue URL in the accepted form.

    The timeline renders it as a link and every Linear write compares it with
    the worktree's link, so any other form is a mis-target.
    """
    from adlc import linear

    if value == "":
        return []
    if not isinstance(value, str) or not linear.URL.match(value):
        return [
            'task must be "" or https://linear.app/<workspace>/issue/<KEY-n>, '
            f"got {value!r}"
        ]
    return []


def _instant_problems(value: Any, where: str) -> list[str]:
    """One instant: a quoted `YYYY-MM-DDTHH:MM:SSZ` string that names a real
    UTC second."""
    if not isinstance(value, str) or not INSTANT.match(value):
        return [f"{where} must be a quoted instant YYYY-MM-DDTHH:MM:SSZ, got {value!r}"]
    if not _is_instant(value):
        return [f"{where} is not a real UTC instant: {value!r}"]
    return []


def _is_instant(value: Any) -> TypeGuard[str]:
    if not isinstance(value, str) or not INSTANT.match(value):
        return False
    try:
        datetime.strptime(value, INSTANT_FORMAT)
    except ValueError:
        return False
    return True


def _history_instant_problems(state: dict[str, Any]) -> list[str]:
    found: list[str] = []
    history = state.get("history")
    if not isinstance(history, list):
        return found if "history" not in state else ["history must be a list"]
    for index, entry in enumerate(history):
        if not isinstance(entry, dict):
            found.append(f"history[{index}] must be a mapping")
            continue
        found.extend(_span_problems(entry, f"history[{index}]"))
        passes = entry.get("resolution")
        if passes is None:
            continue
        if not isinstance(passes, list):
            found.append(f"history[{index}].resolution must be a list")
            continue
        for pindex, result in enumerate(passes):
            where = f"history[{index}].resolution[{pindex}]"
            if not isinstance(result, dict):
                found.append(f"{where} must be a mapping")
                continue
            found.extend(_span_problems(result, where))
    return found


def _span_problems(record: dict[str, Any], where: str) -> list[str]:
    """A lifecycle record brackets its run: `started`, `finished`, in order."""
    found: list[str] = []
    for key in RUN_INSTANTS:
        if key not in record:
            found.append(f"{where} missing {key}")
        else:
            found.extend(_instant_problems(record[key], f"{where}.{key}"))
    if "date" in record:
        found.append(
            f"{where} date does not exist in schema {SCHEMA} (started/finished)"
        )
    started, finished = record.get("started"), record.get("finished")
    if _is_instant(started) and _is_instant(finished) and started > finished:
        found.append(f"{where} started is after finished")
    return found


def _decision_instant_problems(state: dict[str, Any]) -> list[str]:
    found: list[str] = []
    decisions = state.get("decisions")
    if not isinstance(decisions, list):
        return found if "decisions" not in state else ["decisions must be a list"]
    for index, decision in enumerate(decisions):
        where = f"decisions[{index}]"
        if not isinstance(decision, dict):
            found.append(f"{where} must be a mapping")
            continue
        if "date" in decision:
            found.append(f"{where} date does not exist in schema {SCHEMA} (at)")
        if DECISION_INSTANT not in decision:
            found.append(f"{where} missing {DECISION_INSTANT}")
            continue
        found.extend(
            _instant_problems(decision[DECISION_INSTANT], f"{where}.{DECISION_INSTANT}")
        )
    return found


def _row_problems(state: dict[str, Any]) -> list[str]:
    rows = state.get("execution")
    if "execution" not in state:
        return []
    if not isinstance(rows, list):
        return ["execution must be a list of interval rows"]
    found: list[str] = []
    last_seq = 0
    open_kinds: set[str] = set()
    open_agents: set[str] = set()
    refs: set[str] = set()
    sound: list[tuple[int, dict[str, Any]]] = []  # rows whose own shape held
    for index, row in enumerate(rows):
        where = f"execution[{index}]"
        if not isinstance(row, dict):
            found.append(f"{where} must be a mapping")
            continue
        seq = row.get("seq")
        if type(seq) is not int:
            found.append(f"{where} missing integer seq")
        elif seq <= last_seq:
            found.append(f"{where} seq {seq} is not increasing")
        else:
            last_seq = seq
        kind = row.get("kind")
        if kind not in KINDS:
            found.append(f"{where} kind {kind!r} is not one of {KINDS}")
            continue
        before = len(found)
        found.extend(_row_key_problems(row, kind, where))
        found.extend(_row_value_problems(row, kind, where))
        if _is_open(row):
            found.extend(_open_row_problems(row, kind, where, open_kinds, open_agents))
        if kind == "agent":
            ref = row.get("ref")
            if isinstance(ref, str):
                if ref in refs:
                    found.append(f"{where} ref {ref!r} is used by another agent row")
                refs.add(ref)
        if len(found) == before:
            sound.append((index, row))
    found.extend(_row_lifecycle_problems(state, sound))
    return found


def _row_key_problems(row: dict[str, Any], kind: str, where: str) -> list[str]:
    required = ROW_KEYS[kind]
    allowed = set(required) | set(OPTIONAL_ROW_KEYS.get(kind, ()))
    found = [f"{where} missing {key}" for key in required if key not in row]
    found += [
        f"{where} key {key!r} does not belong to a {kind} row"
        for key in sorted(set(row) - allowed)
    ]
    return found


def _row_value_problems(row: dict[str, Any], kind: str, where: str) -> list[str]:
    found: list[str] = []
    started, ended = row.get("started"), row.get("ended")
    if "started" in row:
        found.extend(_instant_problems(started, f"{where}.started"))
    if "ended" in row and ended is not None:
        found.extend(_instant_problems(ended, f"{where}.ended"))
        if _is_instant(started) and _is_instant(ended) and started > ended:
            found.append(f"{where} ended is before started")
    if kind == "abandoned" and ended is not None:
        found.append(f"{where} an abandoned run has no end (ended: null)")
    if kind in RUN_KINDS:
        for key, pattern in (
            ("model", MODEL_TOKEN),
            ("provider", SOURCE_TOKEN),
            ("effort", MODEL_TOKEN),
        ):
            if key in row:
                found.extend(_token_problems(row[key], pattern, f"{where}.{key}"))
        stage = row.get("stage")
        if stage not in stage_values():
            found.append(f"{where} stage {stage!r} is not a stage id")
        tool = row.get("tool")
        if tool not in TOOLS:
            found.append(f"{where} tool {tool!r} is not one of {TOOLS}")
        if "phases" in row:
            found.extend(_run_phases_problems(row["phases"], stage, f"{where}.phases"))
        if "reviews" in row and (
            stage != "resolve"
            or not isinstance(row["reviews"], list)
            or not row["reviews"]
            or not all(isinstance(path, str) and path for path in row["reviews"])
        ):
            found.append(
                f"{where}.reviews must name the covered reviews of a resolve run"
            )
        if "replaces" in row and (
            type(row["replaces"]) is not int
            or type(row.get("seq")) is not int
            or not 0 < row["replaces"] < row["seq"]
        ):
            found.append(f"{where}.replaces must name an earlier row's seq")
        if "repair" in row:
            if stage != "implement" or row["repair"] is not True:
                found.append(
                    f"{where}.repair must be true and belongs only to an implement run"
                )
            if "phases" in row:
                found.append(
                    f"{where}.phases does not belong to a repair implement run"
                )
        if "context_check" in row:
            if stage != "implement":
                found.append(f"{where}.context_check belongs only to an implement run")
            found.extend(
                context_check_problems(row["context_check"], f"{where}.context_check")
            )
        if "question_waits" in row:
            found.extend(
                question_waits_problems(
                    row["question_waits"],
                    stage=stage,
                    tool=tool,
                    where=f"{where}.question_waits",
                )
            )
    if "queue" in row:
        found.extend(_queue_problems(row, where))
    if kind == "phase":
        found.extend(_phase_problems(row.get("phase"), f"{where}.phase"))
        if "notes" in row:
            found.extend(one_line_problems(row["notes"], f"{where}.notes"))
    if kind in REASONS:
        reason = row.get("reason")
        if reason not in REASONS[kind]:
            found.append(f"{where} reason {reason!r} is not one of {REASONS[kind]}")
    if kind == "agent":
        found.extend(_token_problems(row.get("ref"), REF_TOKEN, f"{where}.ref"))
        found.extend(
            _token_problems(row.get("source"), SOURCE_TOKEN, f"{where}.source")
        )
        if "effort" in row:
            found.extend(_token_problems(row["effort"], MODEL_TOKEN, f"{where}.effort"))
        if "usage" in row:
            found.extend(_usage_problems(row["usage"], f"{where}.usage"))
        found.extend(session_problems(row, where))
    return found


def _queue_problems(row: dict[str, Any], where: str) -> list[str]:
    value = row["queue"]
    required = {"run_seq", "pid", "process_start"}
    assignment = {"task_id", "dispatch_id", "terminal", "request_id"}
    if row.get("kind") != "system-wait" or row.get("reason") not in ("queue", "tests"):
        return [f"{where}.queue belongs only to a verification wait"]
    if not isinstance(value, dict) or set(value) not in (
        required,
        required | assignment,
    ):
        return [
            f"{where}.queue needs run_seq, pid, process_start and the complete optional assignment identity"
        ]
    found = []
    for key in ("run_seq", "pid"):
        if type(value[key]) is not int or value[key] <= 0:
            found.append(f"{where}.queue.{key} must be a positive integer")
    found.extend(
        one_line_problems(value["process_start"], f"{where}.queue.process_start")
    )
    for key in assignment & set(value):
        if (
            not isinstance(value[key], str)
            or len(value[key]) > 160
            or "\n" in value[key]
        ):
            found.append(f"{where}.queue.{key} must be a bounded identity string")
    return found


def _run_phases_problems(value: Any, stage: Any, where: str) -> list[str]:
    """The phase target a run row carries: a non-empty list on a phased stage."""
    if stage not in PHASED_RUN_STAGES:
        return [f"{where} belongs only to a run of {sorted(PHASED_RUN_STAGES)}"]
    if not isinstance(value, list) or not value:
        return [f"{where} must be a non-empty list of phase identifiers"]
    found: list[str] = []
    for index, phase in enumerate(value):
        found.extend(_phase_problems(phase, f"{where}[{index}]"))
    return found


def one_line_problems(value: Any, where: str) -> list[str]:
    """A narrative field: one non-empty line of prose."""
    if not isinstance(value, str) or not value.strip():
        return [f"{where} must be a non-empty string"]
    if "\n" in value:
        return [f"{where} must be one line"]
    return []


def _phase_problems(value: Any, where: str) -> list[str]:
    """A plan phase identifier, or a frozen record's short token."""
    if isinstance(value, str) and (PHASE_ID.match(value) or PHASE_TOKEN.match(value)):
        return []
    return [
        f"{where} must be a plan phase identifier ({PHASE_ID.pattern}) or a "
        f"short token ({PHASE_TOKEN.pattern}), got {value!r}"
    ]


def _token_problems(value: Any, pattern: re.Pattern[str], where: str) -> list[str]:
    """a bounded identifier token, so a sentence or a command cannot fit."""
    if isinstance(value, str) and pattern.match(value):
        return []
    return [f"{where} must match {pattern.pattern}, got {value!r}"]


def _open_row_problems(
    row: dict[str, Any],
    kind: str,
    where: str,
    open_kinds: set[str],
    open_agents: set[str],
) -> list[str]:
    """At most one open row per kind; for `agent`, one per `ref`."""
    if kind == "agent":
        ref = str(row.get("ref"))
        if ref in open_agents:
            return [f"{where} a second open agent row shares ref {ref!r}"]
        open_agents.add(ref)
        return []
    if kind == "abandoned":
        return []  # an abandoned run is a closed fact, not an open interval
    if kind in open_kinds:
        return [f"{where} a second open {kind} row is open at the same time"]
    open_kinds.add(kind)
    return []


def _row_lifecycle_problems(
    state: dict[str, Any], rows: list[tuple[int, dict[str, Any]]]
) -> list[str]:
    """The rules between rows, checked on the rows whose own shape held.

    An open `phase`, `system-wait`, or `pause` belongs to a run in progress,
    so it needs an open `run` row: after an interruption the leftovers of the
    abandoned run are caught here, not at close. Every `phase` row lies
    inside one `implement` run — a completed entry, the run in progress, or an
    abandoned attempt — and an open phase inside the run in progress.
    """
    found: list[str] = []
    open_run = next(
        (r for _, r in rows if r["kind"] == "run" and r["ended"] is None), None
    )
    implement_spans = _implement_spans(state, [r for _, r in rows])
    for index, row in rows:
        where = f"execution[{index}]"
        kind, started, ended = row["kind"], row["started"], row["ended"]
        if kind in RUN_SCOPED_KINDS and ended is None and open_run is None:
            found.append(f"{where} an open {kind} row needs a run in progress")
        if "queue" in row:
            owner = next(
                (
                    r
                    for _, r in rows
                    if r["seq"] == row["queue"]["run_seq"] and r["kind"] in RUN_KINDS
                ),
                None,
            )
            if row["queue"]["run_seq"] >= row["seq"] or (
                ended is None
                and (
                    owner is not open_run or owner is None or owner["started"] > started
                )
            ):
                found.append(f"{where}.queue must belong to its identified run")
        if "replaces" in row and not any(
            r["seq"] == row["replaces"]
            and r["kind"] == "abandoned"
            and r.get("stage") == row.get("stage")
            for _, r in rows
        ):
            found.append(
                f"{where}.replaces must name an abandoned row of the same stage"
            )
        if kind != "phase":
            continue
        if ended is None:
            inside = (
                open_run is not None
                and open_run.get("stage") == "implement"
                and str(open_run["started"]) <= started
            )
            if not inside:
                found.append(
                    f"{where} an open phase row needs an implement run in progress"
                )
        elif not any(
            s <= started and (f is None or ended <= f) for s, f in implement_spans
        ):
            found.append(f"{where} phase row lies outside every implement run")
    return found


def _implement_spans(
    state: dict[str, Any], rows: list[dict[str, Any]]
) -> list[tuple[str, str | None]]:
    """Every span an `implement` phase may lie in: completed entries (bounded),
    the run in progress and abandoned attempts (open-ended)."""
    spans: list[tuple[str, str | None]] = []
    for entry in state.get("history") or []:
        if (
            isinstance(entry, dict)
            and entry.get("stage") == "implement"
            and _has_span(entry)
        ):
            spans.append((str(entry["started"]), str(entry["finished"])))
    for row in rows:
        if row["kind"] in RUN_KINDS and row.get("stage") == "implement":
            spans.append((str(row["started"]), None))
    return spans


def _usage_problems(usage: Any, where: str) -> list[str]:
    if not isinstance(usage, dict):
        return [f"{where} must be a mapping"]
    found = [f"{where} missing {key}" for key in USAGE_KEYS if key not in usage]
    found += [
        f"{where} unknown key {key!r}" for key in sorted(set(usage) - set(USAGE_KEYS))
    ]
    for key, pattern in USAGE_TOKENS.items():
        value = usage.get(key)
        if key in usage and value is not None:
            found.extend(_token_problems(value, pattern, f"{where}.{key}"))
    seconds = usage.get("model_api_seconds")
    if (
        "model_api_seconds" in usage
        and seconds is not None
        and not _is_seconds(seconds)
    ):
        found.append(
            f"{where}.model_api_seconds must be a finite number >= 0, got {seconds!r}"
        )
    for key in USAGE_COUNTS:
        value = usage.get(key)
        if key in usage and value is not None and not _is_count(value):
            found.append(f"{where}.{key} must be an integer >= 0, got {value!r}")
    for part, whole in USAGE_SUBSETS:
        inner, outer = usage.get(part), usage.get(whole)
        if _is_count(inner) and _is_count(outer) and inner > outer:
            found.append(f"{where}.{part} {inner} exceeds {whole} {outer}")
    return found


def _is_count(value: Any) -> TypeGuard[int]:
    """An integer count. A Boolean is an `int` in Python and is never a count."""
    return type(value) is int and value >= 0


def _is_seconds(value: Any) -> TypeGuard[float]:
    if type(value) is bool or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and value >= 0


def stage_values() -> frozenset[str]:
    """Stage ids a `run` or `abandoned` row may name.

    `resolve` is included: a resolve cycle is a run of `resolve` even though it
    is never a `stage` value in the history. The local import preserves the
    initialization boundary with the workflow rules.
    """

    from adlc import workflow_rules

    return frozenset(workflow_rules.STAGE_IDS) | workflow_rules.RETIRED_STAGE_IDS


# --- statistics -----------------------------------------------------------------


@dataclass(frozen=True)
class Split:
    """Where the seconds of one window went, each second counted exactly once.

    Priority: paused, then human wait, then system wait, then in a run, then
    unclassified. `elapsed` equals the sum of the other five when human waits
    are measured; `human_wait` is `None` when any non-critic run in the window
    could not measure operator question waits (Grok, an unreadable Antigravity
    transcript, or an older unmeasured Antigravity record), while `active` and
    `unclassified` still reflect recorded intervals. `tests` is the wall time
    during which a recorded test command ran (`reason: tests`), reported per
    stage on the user's request; it is inside `system_wait`, not beside it. It
    is `None` when no such row overlaps the window: a zero read as a measured
    absence, and a test command that the recorder did not start is not in the
    record.
    """

    elapsed: int = 0
    paused: int = 0
    human_wait: int | None = 0
    system_wait: int = 0
    tests: int | None = None
    active: int = 0
    unclassified: int = 0


@dataclass(frozen=True)
class Run:
    """One completed lifecycle record — a history entry or a resolve pass."""

    seq: int
    label: str
    started: str
    finished: str
    split: Split


@dataclass(frozen=True)
class OpenRun:
    """A run in progress (`run`) or one that was interrupted (`abandoned`).

    A run in progress has a split "so far"; an abandoned run has none,
    because its end is unknown and nothing about it is counted.
    """

    kind: str
    stage: str
    tool: str
    started: str
    split: Split | None = None


@dataclass(frozen=True)
class Phase:
    """One implementation phase, with the active seconds it took."""

    phase: str
    started: str
    ended: str | None
    elapsed: int
    active: int
    notes: str = ""


@dataclass(frozen=True)
class Wait:
    """One wait bucket: how many waits of this kind and reason, and how long.

    `total` is attributed time — clipped to the feature window and counted by
    the same priority as the headline — so the buckets of one kind add up to
    the headline's number for that kind.
    """

    kind: str
    reason: str
    count: int
    total: int
    open_since: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DeclaredModel:
    """The model-policy audit trail, counted: which model ran how many runs."""

    tool: str
    provider: str
    model: str
    effort: str
    runs: int


@dataclass(frozen=True)
class Total:
    """One summed usage field and how many of the group's calls reported it.

    `value` is `None` when no call reported the field: unavailable, never
    zero. `reported` below the group's call count marks a partial sum.
    """

    value: float | int | None
    reported: int


@dataclass(frozen=True)
class AgentUsage:
    """Runtime usage for one (source, provider, requested model, served model)."""

    source: str
    provider: str | None
    requested_model: str | None
    served_model: str | None
    calls: int
    totals: dict[str, Total]  # keyed by USAGE_MEASURES


@dataclass(frozen=True)
class Summary:
    """Everything the generated timeline states about one feature's execution."""

    window_start: str
    window_end: str
    ongoing: bool  # the feature is not closed: every total is "so far"
    dropped: bool  # the window ends at a do-not-build decision, not at a close
    split: Split
    runs: list[Run]
    open_runs: list[OpenRun]
    phases: list[Phase]
    phase_other: int  # implement active seconds inside no phase row
    waits: list[Wait]
    declared: list[DeclaredModel]
    agent_calls: int  # agent rows inside the window
    agent_closed: int  # of which closed, the only ones with a measured span
    agent_wall: int | None  # the union of the closed agent spans; None without one
    agent_effort: int | None  # their sum, which exceeds the wall when they overlap
    usage: list[AgentUsage]


def lifecycle_records(
    history: list[dict[str, Any]],
) -> list[tuple[int, str, dict[str, Any]]]:
    """Every lifecycle record once, in `seq` order: `(seq, label, record)`.

    History entries are labelled by stage and resolve passes `resolve`. The
    copies of one batch pass share a `seq` and fold to one record, so every
    consumer counts a batch pass once.
    """
    found: dict[int, tuple[str, dict[str, Any]]] = {}
    for entry in history:
        if not isinstance(entry, dict):
            continue
        seq = entry.get("seq")
        if type(seq) is int:
            found.setdefault(seq, (str(entry.get("stage")), entry))
        for result in entry.get("resolution") or []:
            pseq = result.get("seq") if isinstance(result, dict) else None
            if type(pseq) is int:
                found.setdefault(pseq, ("resolve", result))
    return [(seq, *found[seq]) for seq in sorted(found)]


def is_dropped_scope(state: Any) -> bool:
    """Whether the state is the one closed form that writes no `close` entry: a
    scope that ended in a confirmed do-not-build decision.

    Exactly this shape and no other — `status: closed`, and the last history
    entry a `scope` with `verdict: dropped` — so an ordinary unfinished feature
    can never claim the exception.
    """
    if not isinstance(state, dict) or state.get("status") != "closed":
        return False
    history = [e for e in state.get("history") or [] if isinstance(e, dict)]
    if not history:
        return False
    last = history[-1]
    return last.get("stage") == "specification" and last.get("verdict") == "dropped"


def _terminal_entry(
    state: dict[str, Any], history: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The entry that ends the execution window, or `None` while it is open.

    Two forms end a feature: the `close` entry of a completed lifecycle, and a
    dropped scope, whose window ends at the do-not-build decision instead of
    running on as "so far".

    The dropped scope is tested first because it is the last history entry by
    definition: a feature that closed, was scoped again, and was then dropped
    ends at that drop, not at the earlier close.
    """
    if is_dropped_scope(state) and _has_span(history[-1]):
        return history[-1]  # the last entry, so later than any earlier close
    closed = [e for e in history if e.get("stage") == "close" and _has_span(e)]
    if closed:
        return closed[-1]
    return None


def summarize(state: dict[str, Any]) -> Summary | None:
    """The execution statistics of one schema-4 state, or `None` before the
    first run has even started.

    Reads no clock: the window ends at the entry that ends the feature — the
    `close` entry, or a dropped scope — and at the latest instant the file
    states otherwise, so an open interval is clipped to the record rather than
    to now. A run in progress counts as
    active so far; an abandoned run counts as nothing, because its end
    is unknown.
    """
    history = [e for e in state.get("history") or [] if isinstance(e, dict)]
    rows = [r for r in state.get("execution") or [] if isinstance(r, dict)]
    records = [
        (s, label, r) for s, label, r in lifecycle_records(history) if _has_span(r)
    ]
    open_run = next(
        (r for r in rows if r.get("kind") == "run" and r.get("ended") is None), None
    )
    starts = [str(r["started"]) for _, _, r in records]
    if open_run is not None and _is_instant(open_run.get("started")):
        starts.append(str(open_run["started"]))
    if not starts:
        return None
    start = min(starts)
    terminal = _terminal_entry(state, history)
    ongoing = terminal is None
    dropped = terminal is not None and terminal.get("stage") != "close"
    end = str(terminal["finished"]) if terminal else _latest_instant(state)
    end = max(end, start)

    spans = _Spans(rows)
    unmeasured_seqs = _lead_unmeasured_seqs(state)
    runs = [
        Run(
            seq,
            label,
            str(r["started"]),
            str(r["finished"]),
            spans.split(
                str(r["started"]),
                str(r["finished"]),
                human_wait_measured=_question_waits_measured(
                    r, stage=label, unmeasured_seqs=unmeasured_seqs
                ),
            ),
        )
        for seq, label, r in records
    ]
    in_run = [(r.started, r.finished) for r in runs]
    open_runs = _open_runs(rows, spans, end, unmeasured_seqs=unmeasured_seqs)
    in_run += [(o.started, end) for o in open_runs if o.kind == "run"]
    terminal_seq = (
        int(terminal["seq"])
        if terminal is not None and type(terminal.get("seq")) is int
        else None
    )
    decisions = [d for d in state.get("decisions") or [] if isinstance(d, dict)]
    unmeasured_decision = any(
        isinstance(d.get("question_waits"), dict)
        and d["question_waits"].get("status") == "unavailable"
        and _is_instant(d.get("at"))
        and (ongoing or str(d["at"]) <= end)
        for d in decisions
    )
    human_wait_measured = (
        not unmeasured_decision
        and all(
            _question_waits_measured(r, stage=label, unmeasured_seqs=unmeasured_seqs)
            for seq, label, r in records
            if ongoing
            or str(r["started"]) < end
            or (
                str(r["started"]) == end
                and (terminal_seq is None or seq <= terminal_seq)
            )
        )
        and all(
            _question_waits_measured(
                row,
                stage=str(row.get("stage") or ""),
                unmeasured_seqs=unmeasured_seqs,
            )
            for row in rows
            if row.get("kind") == "run"
            and row.get("ended") is None
            and _is_instant(row.get("started"))
            and (ongoing or str(row["started"]) < end)
        )
    )
    agent_rows = [
        r for r in rows if r.get("kind") == "agent" and _intersects(r, start, end)
    ]
    closed_agents = [
        (str(r["started"]), str(r["ended"]))
        for r in agent_rows
        if isinstance(r.get("ended"), str)
        and not str(r.get("ref") or "").startswith("coordinator-")
    ]
    clipped_agents = _clip(closed_agents, [(start, end)])
    return Summary(
        window_start=start,
        window_end=end,
        ongoing=ongoing,
        dropped=dropped,
        split=spans.split(
            start, end, in_run, human_wait_measured=human_wait_measured
        ),
        runs=runs,
        open_runs=open_runs,
        phases=_phases(rows, spans, in_run, end),
        phase_other=_phase_other(rows, history, open_run, spans, in_run, end),
        waits=_waits(rows, spans, start, end),
        declared=_declared(history),
        agent_calls=len(agent_rows),
        agent_closed=sum(isinstance(r.get("ended"), str) for r in agent_rows),
        agent_wall=_union_seconds(clipped_agents) if closed_agents else None,
        agent_effort=(
            sum(_seconds(s, e) for s, e in clipped_agents) if closed_agents else None
        ),
        usage=_usage(agent_rows),
    )


def window_label(summary: Summary | None) -> str:
    """The two events that bound every total of `summary`, in words.

    Each report prints this beside its total. A total with no stated end read
    as the whole cost of a feature, and the time after close, which holds the
    final verification and the merge, is outside the window.
    """
    if summary is None:
        return "no run is recorded yet"
    if summary.ongoing:
        return "first run start to the latest recorded instant, so far"
    return f"first run start to {'the scope drop' if summary.dropped else 'close'}"


def format_duration(seconds: int | float) -> str:
    """`[Nd ]H:MM:SS` — the shape a reader can compare at a glance."""
    total = int(seconds)
    sign = "-" if total < 0 else ""
    total = abs(total)
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, second = divmod(rest, 60)
    stamp = f"{hours}:{minutes:02d}:{second:02d}"
    return f"{sign}{days}d {stamp}" if days else f"{sign}{stamp}"


# --- the clipping helper ---------------------------------------------------------


class _Spans:
    """The wait, pause, and run intervals of one record, in the form clipping reads.

    One instance answers every window the report asks about — the whole
    feature, one history entry, one pass, one phase — so nested and overlapping
    waits are counted once and `active` can never go negative.
    """

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._by_kind: dict[str, list[tuple[str, str | None]]] = {k: [] for k in KINDS}
        self._tests: list[tuple[str, str | None]] = []
        for row in rows:
            kind = str(row.get("kind"))
            if kind in self._by_kind and _is_instant(row.get("started")):
                ended = row.get("ended")
                span = (row["started"], ended if _is_instant(ended) else None)
                self._by_kind[kind].append(span)
                if kind == "system-wait" and row.get("reason") == "tests":
                    self._tests.append(span)

    def intervals(self, kind: str, end: str) -> list[tuple[str, str]]:
        """The closed intervals of one kind, an open row clipped to `end`."""
        return _closed(self._by_kind[kind], end)

    def test_intervals(self, end: str) -> list[tuple[str, str]]:
        """The system waits that were test runs, an open one clipped to `end`."""
        return _closed(self._tests, end)

    def split(
        self,
        start: str,
        end: str,
        runs: list[tuple[str, str]] | None = None,
        *,
        human_wait_measured: bool = True,
    ) -> Split:
        """Where the seconds of `[start, end]` went, by the priority order.

        `runs` names the intervals that count as "in a run"; `None` means the
        whole window is one (the window *is* a run).
        """
        window = [(start, end)]
        elapsed = _union_seconds(window)
        paused = _clipped(self.intervals("pause", end), window)
        taken = list(paused)
        human = _clipped(self.intervals("human-wait", end), window, taken)
        taken += human
        system = _clipped(self.intervals("system-wait", end), window, taken)
        recorded_tests = _clip(self.test_intervals(end), window)
        tests = _subtract(recorded_tests, taken)  # a share of system
        taken += system
        in_run = window if runs is None else _clip(runs, window)
        active = _clipped(in_run, window, taken)
        human_seconds = _union_seconds(human)
        counted = (
            _union_seconds(paused)
            + human_seconds
            + _union_seconds(system)
            + _union_seconds(active)
        )
        return Split(
            elapsed=elapsed,
            paused=_union_seconds(paused),
            human_wait=human_seconds if human_wait_measured else None,
            system_wait=_union_seconds(system),
            tests=_union_seconds(tests) if recorded_tests else None,
            active=_union_seconds(active),
            unclassified=elapsed - counted,
        )


def _lead_unmeasured_seqs(state: dict[str, Any]) -> set[int]:
    """Sequence references whose departing Antigravity Lead session left unmeasured waits."""
    lead_state = state.get("lead")
    if not isinstance(lead_state, dict):
        return set()
    seqs: set[int] = set()
    for session in lead_state.get("sessions") or []:
        if not isinstance(session, dict):
            continue
        for seq in session.get("unmeasured_wait_seqs") or []:
            if type(seq) is int:
                seqs.add(seq)
    return seqs


def _question_waits_measured(
    record: dict[str, Any],
    *,
    stage: str,
    unmeasured_seqs: set[int] | None = None,
) -> bool:
    """Whether ADLC could measure operator question waits for this run."""
    from adlc import workflow_rules

    if stage in workflow_rules.CRITIC_STAGES:
        return True
    seq = record.get("seq")
    if unmeasured_seqs and type(seq) is int and seq in unmeasured_seqs:
        return False
    tool = record.get("tool")
    if tool in ("claude-code", "codex"):
        return True
    if tool == "antigravity":
        return record.get("question_waits") == "measured"
    return False


def _closed(spans: list[tuple[str, str | None]], end: str) -> list[tuple[str, str]]:
    return [(s, e if e is not None else max(s, end)) for s, e in spans]


def _clipped(
    intervals: list[tuple[str, str]],
    window: list[tuple[str, str]],
    taken: list[tuple[str, str]] | None = None,
) -> list[tuple[str, str]]:
    """`intervals` inside `window` and outside everything already counted."""
    inside = _clip(intervals, window)
    return _subtract(inside, taken or [])


# --- interval arithmetic (instants compare as strings; the spelling is fixed) ----


def _seconds(start: str, end: str) -> int:
    return max(0, _epoch(end) - _epoch(start))


def _epoch(instant: str) -> int:
    """Seconds since 1970 for a validated `YYYY-MM-DDTHH:MM:SSZ` string.

    Deterministic: it parses the value and reads no clock.
    """
    parsed = datetime.strptime(instant, INSTANT_FORMAT).replace(tzinfo=UTC)
    return int(parsed.timestamp())


def _instant(epoch: int) -> str:
    """The inverse of `_epoch`: an epoch second back to the one spelling."""
    return datetime.fromtimestamp(epoch, UTC).strftime(INSTANT_FORMAT)


def _normalize(intervals: list[tuple[str, str]]) -> list[tuple[int, int]]:
    """Non-empty epoch intervals, sorted and merged, so a union counts once."""
    spans = sorted(
        (_epoch(s), _epoch(e)) for s, e in intervals if _epoch(e) > _epoch(s)
    )
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _union_seconds(intervals: list[tuple[str, str]]) -> int:
    return sum(end - start for start, end in _normalize(intervals))


def _clip(
    intervals: list[tuple[str, str]], window: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for start, end in intervals:
        for wstart, wend in window:
            low, high = max(start, wstart), min(end, wend)
            if low < high:
                out.append((low, high))
    return out


def _subtract(
    intervals: list[tuple[str, str]], taken: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """`intervals` minus `taken`, as instants, so the caller can clip again."""
    if not taken:
        return intervals
    holes = _normalize(taken)
    out: list[tuple[str, str]] = []
    for start, end in _normalize(intervals):
        cursor = start
        for hole_start, hole_end in holes:
            if hole_end <= cursor or hole_start >= end:
                continue
            if hole_start > cursor:
                out.append((_instant(cursor), _instant(min(hole_start, end))))
            cursor = max(cursor, hole_end)
            if cursor >= end:
                break
        if cursor < end:
            out.append((_instant(cursor), _instant(end)))
    return out


def _merged(intervals: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The same intervals, overlaps folded away, so summing them counts once."""
    return [(_instant(s), _instant(e)) for s, e in _normalize(intervals)]


# --- the report parts -------------------------------------------------------------


def _latest_instant(state: dict[str, Any]) -> str:
    """The last moment the record itself states — the end of an open window."""
    found = [str(state.get("updated") or "")]
    for entry in state.get("history") or []:
        if not isinstance(entry, dict):
            continue
        found += [str(entry.get(k) or "") for k in RUN_INSTANTS]
        for result in entry.get("resolution") or []:
            if isinstance(result, dict):
                found += [str(result.get(k) or "") for k in RUN_INSTANTS]
    for decision in state.get("decisions") or []:
        if isinstance(decision, dict):
            found.append(str(decision.get(DECISION_INSTANT) or ""))
    for row in state.get("execution") or []:
        if isinstance(row, dict):
            found += [str(row.get("started") or ""), str(row.get("ended") or "")]
    return max((f for f in found if _is_instant(f)), default="")


def _has_span(record: dict[str, Any]) -> bool:
    return all(_is_instant(record.get(k)) for k in RUN_INSTANTS)


def _intersects(row: dict[str, Any], start: str, end: str) -> bool:
    """Whether a row's span overlaps the feature window."""
    started, ended = row.get("started"), row.get("ended")
    if not _is_instant(started) or started >= end:
        return False
    return ended is None or not _is_instant(ended) or ended > start


def _open_runs(
    rows: list[dict[str, Any]],
    spans: _Spans,
    end: str,
    *,
    unmeasured_seqs: set[int] | None = None,
) -> list[OpenRun]:
    """Runs with no completing record: one in progress, or interrupted ones.

    A run in progress is measured so far — from its start to the latest
    instant the record states. An abandoned run is listed, never
    counted: its end is unknown.
    """
    found: list[OpenRun] = []
    for row in rows:
        if row.get("kind") not in RUN_KINDS or not _is_instant(row.get("started")):
            continue
        started = str(row["started"])
        split = (
            spans.split(
                started,
                max(started, end),
                human_wait_measured=_question_waits_measured(
                    row,
                    stage=str(row.get("stage") or ""),
                    unmeasured_seqs=unmeasured_seqs,
                ),
            )
            if row["kind"] == "run"
            else None
        )
        found.append(
            OpenRun(
                str(row["kind"]),
                str(row.get("stage")),
                str(row.get("tool")),
                started,
                split,
            )
        )
    return found


def _phases(
    rows: list[dict[str, Any]], spans: _Spans, in_run: list[tuple[str, str]], end: str
) -> list[Phase]:
    """One row per implementation phase, with the active seconds inside it.

    A phase lies inside an implement run by validation; its active seconds are
    the in-run seconds of its span, so a phase of an abandoned attempt shows
    its measured length and no active time, like the attempt itself.
    """
    found: list[Phase] = []
    for row in rows:
        if row.get("kind") != "phase" or not _is_instant(row.get("started")):
            continue
        started = str(row["started"])
        ended = row.get("ended")
        stop = str(ended) if _is_instant(ended) else max(started, end)
        found.append(
            Phase(
                phase=str(row.get("phase")),
                started=started,
                ended=str(ended) if _is_instant(ended) else None,
                elapsed=_seconds(started, stop),
                active=spans.split(started, stop, in_run).active,
                notes=str(row.get("notes") or ""),
            )
        )
    return found


def _phase_other(
    rows: list[dict[str, Any]],
    history: list[dict[str, Any]],
    open_run: dict[str, Any] | None,
    spans: _Spans,
    in_run: list[tuple[str, str]],
    end: str,
) -> int:
    """Active `implement` seconds no phase row claims — the split's remainder."""
    windows = [
        (str(e["started"]), str(e["finished"]))
        for e in history
        if e.get("stage") == "implement" and _has_span(e)
    ]
    if (
        open_run is not None
        and open_run.get("stage") == "implement"
        and _is_instant(open_run.get("started"))
    ):
        windows.append((str(open_run["started"]), max(str(open_run["started"]), end)))
    if not windows:
        return 0
    total = sum(spans.split(s, e, in_run).active for s, e in windows)
    claimed = _merged(_clip(_phase_spans(rows, end), windows))
    return total - sum(spans.split(s, e, in_run).active for s, e in claimed)


def _phase_spans(rows: list[dict[str, Any]], end: str) -> list[tuple[str, str]]:
    return [
        (
            str(r["started"]),
            (
                str(r["ended"])
                if _is_instant(r.get("ended"))
                else max(str(r["started"]), end)
            ),
        )
        for r in rows
        if r.get("kind") == "phase" and _is_instant(r.get("started"))
    ]


def _waits(
    rows: list[dict[str, Any]], spans: _Spans, start: str, end: str
) -> list[Wait]:
    """One bucket per (kind, reason), attributed like the headline.

    Rows are clipped to the feature window. Within a kind, each row in `seq`
    order gets the seconds no earlier row and no higher-priority category
    already took — a pause beats a human wait, both beat a system wait — so
    the buckets of one kind add up to the headline's figure for that kind.
    """
    window = [(start, end)]
    taken_by_kind = {
        "human-wait": _clip(spans.intervals("pause", end), window),
        "system-wait": _clip(
            spans.intervals("pause", end) + spans.intervals("human-wait", end), window
        ),
    }
    buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
    totals: dict[tuple[str, str], int] = {}
    for row in rows:
        kind = str(row.get("kind"))
        if kind not in WAIT_KINDS or not _intersects(row, start, end):
            continue
        key = (kind, str(row.get("reason")))
        buckets.setdefault(key, []).append(row)
        ended = row.get("ended")
        stop = str(ended) if _is_instant(ended) else max(str(row["started"]), end)
        inside = _clip([(str(row["started"]), stop)], window)
        totals[key] = totals.get(key, 0) + _union_seconds(
            _subtract(inside, taken_by_kind[kind])
        )
        taken_by_kind[kind] = taken_by_kind[kind] + inside
    found: list[Wait] = []
    for (kind, reason), group in sorted(buckets.items()):
        open_since = [str(r["started"]) for r in group if r.get("ended") is None]
        found.append(Wait(kind, reason, len(group), totals[(kind, reason)], open_since))
    return found


def _declared(history: list[dict[str, Any]]) -> list[DeclaredModel]:
    """The model-policy audit trail as a table; a batch pass counts once."""
    counted: dict[tuple[str, str, str, str], int] = {}
    for _, _, record in lifecycle_records(history):
        key = (
            str(record.get("tool") or ""),
            str(record.get("provider") or ""),
            str(record.get("model") or ""),
            str(record.get("effort") or ""),
        )
        if any(key):
            counted[key] = counted.get(key, 0) + 1
    return [
        DeclaredModel(tool, provider, model, effort, runs)
        for (tool, provider, model, effort), runs in sorted(counted.items())
    ]


def _usage(rows: list[dict[str, Any]]) -> list[AgentUsage]:
    """Runtime usage grouped by source, provider, and the two model names.

    Every field carries its own coverage: a `Total` with the calls that
    reported it, so a sum over two of three calls is shown as partial and a
    field nobody reported stays unavailable, never zero: a zero would say a
    call cost nothing.
    """
    groups: dict[
        tuple[str, str | None, str | None, str | None], list[dict[str, Any]]
    ] = {}
    for row in rows:
        declared = row.get("usage")
        usage: dict[str, Any] = declared if isinstance(declared, dict) else {}
        key = (
            str(row.get("source")),
            _text(usage.get("provider")),
            _text(usage.get("requested_model")),
            _text(usage.get("served_model")),
        )
        groups.setdefault(key, []).append(usage)
    found: list[AgentUsage] = []
    for key, usages in sorted(
        groups.items(), key=lambda item: tuple(str(k) for k in item[0])
    ):
        totals = {name: _total(usages, name) for name in USAGE_MEASURES}
        found.append(AgentUsage(key[0], key[1], key[2], key[3], len(usages), totals))
    return found


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _total(usages: list[dict[str, Any]], key: str) -> Total:
    accept = _is_seconds if key == "model_api_seconds" else _is_count
    values = [u[key] for u in usages if accept(u.get(key))]
    return Total(sum(values) if values else None, len(values))


def _is_open(row: dict[str, Any]) -> bool:
    return "ended" in row and row["ended"] is None
